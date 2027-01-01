# -*- coding: utf-8 -*-
"""agent_adapter.py —— 多执行体标准化可插拔适配层（2026-12-10 起）。

设计目标
--------
各执行体的 UI/驱动差异很大，但产品层只应该看到一套能力：
文本、模型、推理档、附件、技能、MCP、模式、权限、停止、签到、额度。

本模块提供：
  AgentAdapter        统一协议（capabilities/send/select_model/select_effort/
                      attach/list_skills/invoke_skill/stop/checkin/quota）
  AdapterRegistry     按 agent 名取适配器
  CapabilityUnsupported  明确“该端没有此能力”，不静默假成功

驱动层（workbuddy/codebuddy/trae/doubao）保持原样；适配器只做
能力收敛与 UI 编排，避免重写五套发送/采集逻辑。
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import action_guard
import model_catalog
import skill_catalog


def _skills_block(agent: str, method: str, **extra) -> dict:
    """由 skill_catalog 生成 skills 能力段。

    count / examples / items 同源, 能力表不会再和真实 `/` 菜单漂移
    (2026-12-12 之前各执行体的技能名是手写的: 豆包写了「地图/即梦/Archify」
    而菜单里根本没有, Trae 写 60 实际 53 技能 + 8 插件 + 4 命令)。
    """
    items = skill_catalog.items_for(agent)
    block = {"supported": True, "count": len(items), "method": method,
             "invoke": True,
             "source": "slash_menu:" + skill_catalog.COLLECTED,
             "examples": [x["name"] for x in items[:9]],
             "items": items}
    block.update(extra)
    return block


class CapabilityUnsupported(RuntimeError):
    def __init__(self, agent: str, capability: str, reason: str = ""):
        self.agent = agent
        self.capability = capability
        self.reason = reason
        super().__init__("%s 不支持 %s%s" % (agent, capability,
                                             (": " + reason) if reason else ""))


# ---------------------------------------------------------------- CDP helpers
async def _ws_eval(ws, expr: str, timeout: float = 30.0):
    """在已连接的 ws 上执行 JS 并取 value。

    必须有超时: 渲染进程忙/挂起时 recv 会永远等下去(2026-12-12 实测附件阶段
    卡死 5 分钟), 上层就一直拿不到结果。
    """
    eid = int(time.time() * 1000) % 1000000
    await ws.send(json.dumps({"id": eid, "method": "Runtime.evaluate",
                              "params": {"expression": expr,
                                         "returnByValue": True,
                                         "awaitPromise": True}}))
    while True:
        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
        if m.get("id") == eid:
            r = m.get("result") or {}
            if "exceptionDetails" in r:
                raise RuntimeError(
                    (r["exceptionDetails"].get("exception") or {}
                     ).get("description", "JS error")[:200])
            return (r.get("result") or {}).get("value")


async def _ws_call(ws, method: str, params: dict | None = None,
                   timeout: float = 15.0):
    """发送一条 CDP 方法并等待对应 id 的响应(用于 Input 等非 JS 命令)。"""
    eid = int(time.time() * 1000) % 1000000
    await ws.send(json.dumps({"id": eid, "method": method,
                              "params": params or {}}))
    while True:
        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout))
        if m.get("id") == eid:
            if m.get("error"):
                raise RuntimeError(str(m["error"])[:200])
            return m.get("result") or {}


async def _ws_click(ws, x, y):
    for typ in ("mousePressed", "mouseReleased"):
        await ws.send(json.dumps({
            "id": int(time.time() * 1000) % 1000000,
            "method": "Input.dispatchMouseEvent",
            "params": {"type": typ, "x": int(x), "y": int(y),
                       "button": "left", "clickCount": 1}}))
        # 不等回复，CDP 按序处理
    await asyncio.sleep(0.2)


async def _ws_drag_attach(ws, path: str, rect: dict, before: int) -> bool:
    """CDP 拖拽本地文件到已定位的输入区并校验附件回显(不碰 OS 焦点)。"""
    import os
    p = Path(os.path.abspath(str(path)))
    if not p.is_file():
        return False
    data = {
        "items": [{"mimeType": "text/plain", "data": p.name}],
        "files": [str(p)],
        "dragOperationsMask": 1,
    }
    try:
        for typ in ("dragEnter", "dragOver", "drop"):
            await _ws_call(ws, "Input.dispatchDragEvent",
                           {"type": typ, "x": int(rect["x"]),
                            "y": int(rect["y"]), "data": data})
            await asyncio.sleep(0.12)
    except Exception:
        return False
    return await action_guard.wait_attachment_visible(
        ws, _ws_eval, str(p), before=before, timeout=6.0, interval=0.4)


async def _ws_attach_rect(ws, rect_js: str) -> dict | None:
    """读取输入区视口中心坐标(JSON 字符串/对象均可)。"""
    try:
        raw = await _ws_eval(ws, rect_js)
        if not raw:
            return None
        d = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(d, dict) and d.get("x") is not None and d.get("y") is not None:
            return d
    except Exception:
        pass
    return None


async def _agent_attachment_via_cdp(ws, path: str, before: int,
                                    rect_js: str, tries: int = 2) -> bool:
    for _ in range(max(1, tries)):
        rect = await _ws_attach_rect(ws, rect_js)
        if rect and await _ws_drag_attach(ws, path, rect, before):
            return True
        await asyncio.sleep(0.5)
    return False


async def _ws_click_leaf(ws, text: str, doc_expr: str = "document",
                         exact: bool = True, timeout: float = 4.0) -> bool:
    """点击文档/内层 frame 中文本匹配的**可见**叶子元素。

    可见性必须逐级查祖先(visibility/display): CodeBuddy 是多标签聊天, 隐藏标签
    的按钮也在 DOM 里、offsetParent 与 rect 都正常; 只看 rect 会点到隐藏标签的
    按钮 —— 菜单看似"点开了", 实际什么都没发生(2026-12-12 实测附件阶段)。
    """
    expr = """
    (() => {
      const NAME = %s;
      const EXACT = %s;
      const vis = e => {
        if (!e.offsetParent) return false;
        const d = e.ownerDocument;
        for (let a = e; a && a !== d.body; a = a.parentElement) {
          const s = d.defaultView.getComputedStyle(a);
          if (s.visibility === 'hidden' || s.display === 'none') return false;
        }
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      const scan = (d) => {
        const els = [...d.querySelectorAll('button,[role="button"],[role="menuitem"],[role="option"],div,span,li,a')]
          .filter(vis)
          .filter(e => {
            const t = (e.textContent || '').trim();
            const a = (e.getAttribute('aria-label') || '').trim();
            const hay = t || a;
            if (!hay || hay.length > 120) return false;
            return EXACT ? (t === NAME || a === NAME)
                         : (t.includes(NAME) || a.includes(NAME));
          });
        if (!els.length) return null;
        const e = els[els.length - 1];
        const r = e.getBoundingClientRect();
        return JSON.stringify({x: Math.round(r.x + r.width / 2),
                               y: Math.round(r.y + r.height / 2),
                               text: (e.textContent || '').trim().slice(0, 80)});
      };
      const d0 = %s;
      let hit = null;
      try { hit = scan(d0); } catch (e) {}
      if (!hit) {
        try {
          for (let i = 0; i < window.frames.length && !hit; i++) {
            try { hit = scan(window.frames[i].document); } catch (e) {}
          }
        } catch (e) {}
      }
      return hit;
    })()
    """ % (json.dumps(text), "true" if exact else "false", doc_expr)
    deadline = time.time() + timeout
    while time.time() < deadline:
        raw = await _ws_eval(ws, expr)
        if raw:
            p = json.loads(raw)
            await _ws_click(ws, p["x"], p["y"])
            return True
        await asyncio.sleep(0.3)
    return False


async def _ws_insert(ws, text: str):
    await ws.send(json.dumps({
        "id": int(time.time() * 1000) % 1000000,
        "method": "Input.insertText", "params": {"text": text}}))
    await asyncio.sleep(0.2)


async def _ws_key(ws, key: str, code: str, vk: int, times: int = 1):
    for _ in range(times):
        for typ in ("keyDown", "keyUp"):
            await ws.send(json.dumps({
                "id": int(time.time() * 1000) % 1000000,
                "method": "Input.dispatchKeyEvent",
                "params": {"type": typ, "key": key, "code": code,
                           "windowsVirtualKeyCode": vk,
                           "nativeVirtualKeyCode": vk}}))
        await asyncio.sleep(0.15)


async def _ws_type(ws, text: str, gap: float = 0.08):
    """逐字符**真实按键**输入(带 text 的 keyDown)。

    斜杠/技能菜单只认按键事件: `Input.insertText` / execCommand 只会落成
    纯文本, 不触发菜单插件。非 ASCII(中文技能名)用 IME 提交式 vk=229。
    """
    for ch in text:
        if ch == "/":
            key, code, vk = "/", "Slash", 191
        elif ch == " ":
            key, code, vk = " ", "Space", 32
        elif ch.isascii() and ch.isalnum():
            key, code, vk = ch, "Key" + ch.upper() if ch.isalpha() else "Digit" + ch, ord(ch.upper())
        else:
            key, code, vk = ch, "", 229 if not ch.isascii() else 0
        for typ in ("keyDown", "keyUp"):
            params = {"type": typ, "key": key, "code": code,
                      "windowsVirtualKeyCode": vk}
            if typ == "keyDown":
                params["text"] = ch
            await ws.send(json.dumps({"id": int(time.time() * 1000) % 1000000,
                                      "method": "Input.dispatchKeyEvent",
                                      "params": params}))
        await asyncio.sleep(gap)


async def _ws_click_text(ws, text: str, timeout: float = 4.0) -> bool:
    """点击**任意标签**里文本精确等于 text 的可见叶子(CDP 真鼠标)。

    `_ws_click_leaf` 只扫 button/div/span/li/a 等固定标签; Trae 的「上传附件」
    菜单项叶子不在其中(2026-12-12 实测: 菜单已弹出却报 not found)。
    """
    expr = """
    (() => {
      const NAME = %s;
      const vis = e => {
        if (!e.offsetParent) return false;
        const d = e.ownerDocument;
        for (let a = e; a && a !== d.body; a = a.parentElement) {
          const s = d.defaultView.getComputedStyle(a);
          if (s.visibility === 'hidden' || s.display === 'none') return false;
        }
        const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0;
      };
      const els = [...document.querySelectorAll('*')].filter(e => vis(e)
        && !e.children.length && (e.textContent || '').trim() === NAME);
      const b = els[els.length - 1];
      if (!b) return null;
      const r = b.getBoundingClientRect();
      return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
    })()
    """ % json.dumps(text)
    deadline = time.time() + timeout
    while time.time() < deadline:
        raw = await _ws_eval(ws, expr)
        if raw:
            p = json.loads(raw)
            await _ws_click(ws, p["x"], p["y"])
            return True
        await asyncio.sleep(0.3)
    return False


async def _ws_click_selector(ws, selector: str, timeout: float = 4.0) -> bool:
    expr = """
    (() => {
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const all = [...document.querySelectorAll(%s)].filter(vis);
      const b = all[all.length - 1];
      if (!b) return null;
      const r = b.getBoundingClientRect();
      return JSON.stringify({x: Math.round(r.x + r.width / 2),
                             y: Math.round(r.y + r.height / 2)});
    })()
    """ % json.dumps(selector)
    deadline = time.time() + timeout
    while time.time() < deadline:
        raw = await _ws_eval(ws, expr)
        if raw:
            p = json.loads(raw)
            await _ws_click(ws, p["x"], p["y"])
            return True
        await asyncio.sleep(0.3)
    return False


async def _ws_dom_click_leaf(ws, text: str, timeout: float = 4.0) -> bool:
    """在文档里找精确文本叶子，scrollIntoView 后 DOM click（长列表用）。"""
    expr = """
    (() => {
      const NAME = %s;
      const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const els = [...document.querySelectorAll('*')].filter(vis)
        .filter(e => !e.children.length && (e.textContent || '').trim() === NAME);
      const b = els[els.length - 1];
      if (!b) return 'none';
      b.scrollIntoView({block: 'center'});
      b.click();
      return 'clicked';
    })()
    """ % json.dumps(text)
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = await _ws_eval(ws, expr)
        if r == "clicked":
            return True
        await asyncio.sleep(0.3)
    return False


def _attach_native(paths, image: str) -> dict:
    import native_dialog
    return native_dialog.attach_files(paths, image=image, timeout=12.0)


def _looks_meta(line: str) -> bool:
    """像 UI 统计行(模型名/积分/Tokens), 不像答案的一句: 短, 且没有句末标点。"""
    x = line.strip()
    return 0 < len(x) <= 40 and not x.endswith(("。", "！", "？", "：", "”",
                                                  ".", "!", "?"))


_NO_WS = re.compile(r"\s+")


def _orig_index(s: str, n: int) -> int:
    """s 去掉空白后的第 n 个字符, 在原串里的下标(用来保留答案的原始排版)。"""
    cnt = 0
    for i, ch in enumerate(s):
        if not ch.isspace():
            if cnt == n:
                return i
            cnt += 1
    return len(s)


def strip_echo(reply: str, task_text: str = "") -> str:
    """去掉回复里**整段回显的提问**, 只留其后的答案。

    2026-12-13 实测: CodeBuddy 新对话的采集容器是「提问全文 + 答案」。长提问
    (3600 字)下 clean_reply 按开头锚点切完, 返回的"回复"里仍带着几乎整段提问
    —— 找针题的针就在提问里, 模型什么都没答也会被判成"找到了针"。
    判定: 去空白后, 提问的头 20 字和尾 20 字都出现在回复里, 且相距不超过提问
    长度的量级, 就认定是回显, 按尾部切。短提问(<64 字)与认不出的不动。
    """
    s = (reply or "").strip()
    t = (task_text or "").strip()
    tn = _NO_WS.sub("", t)
    if len(tn) < 64 or not s:
        return s
    head, tail = tn[:20], tn[-20:]
    sn = _NO_WS.sub("", s)
    span = int(len(tn) * 1.3) + 400
    # 2026-12-19 实机修正: 若提问末尾带固定输出模板（如 CODE_1=WB85-83\nSTAGE=1），
    # 助手遵照格式回复时也会以相同模板结尾。旧逻辑用 sn.rfind(tail) 命中了助手回复
    # 末尾，一刀切完返回空串 ""。这里先找提问回显段（遇助手分隔符即止），且绝不接受
    # 切完为空串的 cut。
    asst_marks = ("WorkBuddy", "CodeBuddy", "TRAE", "豆包", "已完成", "思考过程")
    hi = sn.rfind(head)
    while hi >= 0:
        # 只在 hi 之后、且尚未越过助手正文分隔符的窗口内找提问尾 tail
        win_end = len(sn)
        for mk in asst_marks:
            mp = sn.find(mk, hi + len(head))
            if mp >= 0:
                win_end = min(win_end, mp)
        # 也限制时间戳（如 11:54）之后的助手正文不参与回显匹配
        m_ts = re.search(r"\n\d{1,2}:\d{2}\n", s[_orig_index(s, hi + len(head)):])
        if m_ts:
            ts_sn = len(_NO_WS.sub("", s[:_orig_index(s, hi + len(head)) + m_ts.start()]))
            win_end = min(win_end, ts_sn)
        search_end = min(win_end, hi + len(head) + span)
        ti = sn.rfind(tail, hi + len(head), search_end)
        while ti >= 0:
            cut = _orig_index(s, ti + len(tail))
            if s[cut:].strip():
                return s[cut:].lstrip("\n")
            ti = sn.rfind(tail, hi + len(head), ti)
        hi = sn.rfind(head, 0, hi)     # 这一处头离尾太远(可能是更早的一轮), 往前找
    return s


def clean_reply(reply: str, task_text: str = "") -> str:
    """把各端回复尾部裁剪成“本次新增答案”。

    各端采集会带回旧消息、时间戳、状态行、模型名和推荐问题；这里按任务
    文本锚点切出新增段，再剔除首尾噪声。只做展示清理，不改任务状态。
    """
    s = (reply or "").strip()
    if not s:
        return s
    # 尾部噪声：消耗/免责声明/首页提示
    for marker in ("\n共消耗", "\n已消耗", "\n内容由 AI 生成",
                   "\n今天帮你做些什么", "\n默认权限", "\n@ 添加上下文",
                   "\nAI can make mistakes", "\nGive feedback"):
        idx = s.rfind(marker)
        if idx > 0:
            s = s[:idx]
    t = (task_text or "").strip()
    # 整段回显的提问先整段去掉(只切开头 48 字会把长提问留在回复里)
    s = strip_echo(s, t)
    # 以本次任务文本为锚，取最后一次出现之后的内容
    if t:
        for probe in (t[:48], t[:24], t[:12]):
            if not probe:
                continue
            idx = s.rfind(probe)
            if idx >= 0:
                s = s[idx + len(probe):]
                break
    tn = _NO_WS.sub("", t)

    def _is_prompt_line(x: str) -> bool:
        xn = _NO_WS.sub("", x)
        # 只清掉较长的任务指令回显行；卡片问句/选项往往很短且本身就在任务原文
        # 里出现，不能被误删（否则 WorkBuddy 确认卡会被清空成空回复）。
        return bool(len(xn) >= 16 and tn and xn in tn)

    lines = [x.rstrip() for x in s.splitlines()]
    # 复杂任务首轮(2026-12-18 实机): 长提示词回显可能缺开头，strip_echo 的
    # 头尾匹配失效；逐行去掉仍属于任务原文的行，直到真正的助手正文。
    while lines:
        x = lines[0].strip()
        if (not x
                or x in ("WorkBuddy", "WorkBuddy AI", "CodeBuddy", "TRAE",
                         "豆包", "思考过程", "Task interrupted")
                or re.match(r"^\d{1,2}:\d{2}$", x)
                or re.match(r"^(已完成|任务耗时|已读取|共消耗|已消耗|Tokens?:)", x)
                or re.match(r"^(?:Processed|Completed)\s+\d+(?:\.\d+)?\s*(?:s|sec)?$",
                            x, re.I)
                or x.startswith("\ufeff")
                or _is_prompt_line(x)):
            lines.pop(0)
            continue
        break
    s = "\n".join(lines)
    # CodeBuddy 指标块：积分:/Tokens: 之后都是 UI 统计，不是答案
    for i, ln in enumerate(lines):
        if ln.strip() in ("积分:", "Tokens:") or ln.strip().startswith("Tokens:"):
            lines = lines[:i]
            break
    # CodeBuddy 消息尾部的元信息：相对时间行(刚刚 / N 分钟前)后面跟着模型名等
    # 统计(实测 'SKILL-OK / 刚刚 / Xiaomi MiMo-V2.6-Pro')。只看末尾几行, 且
    # 时间行之后必须全是短统计行; 正常答案里出现「刚刚」不会被截。
    for i in range(len(lines) - 1, max(-1, len(lines) - 6), -1):
        if (re.match(r"^(刚刚|\d+\s*(分钟|小时|天)前)$", lines[i].strip())
                and all(_looks_meta(x) for x in lines[i + 1:])):
            lines = lines[:i]
            break
    while lines:
        x = lines[0].strip()
        if (not x
                or x in ("WorkBuddy", "WorkBuddy AI", "CodeBuddy", "TRAE",
                         "豆包", "思考过程", "Task interrupted")
                or re.match(r"^\d{1,2}:\d{2}$", x)
                or re.match(r"^(已完成|任务耗时|已读取|共消耗|Tokens?:)", x)
                or re.match(r"^(?:Processed|Completed)\s+\d+(?:\.\d+)?\s*(?:s|sec)?$",
                            x, re.I)
                or x.startswith("\ufeff")):
            lines.pop(0)
            continue
        break
    # 去掉尾部孤立的时间/状态行
    while lines:
        x = lines[-1].strip()
        if (not x or re.match(r"^\d{1,2}:\d{2}$", x)
                or re.match(r"^\d+(\.\d+)?%$", x)
                or re.match(r"^(已完成|任务耗时|共消耗|已消耗)", x)
                or re.match(r"^(?:Processed|Completed)\s+\d+(?:\.\d+)?\s*(?:s|sec)?$",
                            x, re.I)
                or x == "Task interrupted"):
            lines.pop()
            continue
        break
    # WorkBuddy 产物预览卡尾部（2026-12-18 skill 实测）:
    # skill_demo.docx / 本地 · 5.3 KB / 分享 / 查看所有产物 (1)
    # 属于界面卡片，不是模型回复正文。
    for i in range(len(lines) - 1, max(-1, len(lines) - 8), -1):
        if ("查看所有产物" in lines[i]
                or re.match(r"^\s*本地\s*·", lines[i])):
            j = i
            while j > 0 and lines[j - 1].strip() and \
                    not lines[j - 1].strip().endswith(("。", "！", "？", "：", ":")):
                j -= 1
            lines = lines[:j]
            while lines and not lines[-1].strip():
                lines.pop()
            break
    return "\n".join(lines).strip()


_REGISTRY_FILE = Path(__file__).resolve().parent / "agent_registry.json"
_REGISTRY_CACHE: dict | None = None
_REGISTRY_CACHE_KEY: tuple | None = None
_REGISTRY_CACHE_LOCK = threading.Lock()


def invalidate_registry_cache() -> None:
    """清空注册表默认模型缓存（供配置写入/agent_router 联动调用）。"""
    global _REGISTRY_CACHE, _REGISTRY_CACHE_KEY
    with _REGISTRY_CACHE_LOCK:
        _REGISTRY_CACHE = None
        _REGISTRY_CACHE_KEY = None


def registry_default_model(agent: str) -> str | None:
    """注册表里该执行体的低成本档(models.tiers.simple[0])。

    普通任务(调用方没点名模型)一律落到低价档 —— 这是产品既定原则:
    2026-12-12 实测, Trae 的芯片停在 MiniMax-M4 Max(最贵档), 回归/日常任务
    默认全用它, 当天就把账号积分跑光了。适配器在 model=None 时用它兜底;
    显式指定模型仍然优先。
    E7/A3: 缓存按 (path, mtime_ns, size) 自动失效；设 _REGISTRY_CACHE=None 仍强制重读。
    """
    global _REGISTRY_CACHE, _REGISTRY_CACHE_KEY
    if not agent:
        return None
    p = Path(_REGISTRY_FILE)
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(p), 0, 0)
    with _REGISTRY_CACHE_LOCK:
        if _REGISTRY_CACHE is None or _REGISTRY_CACHE_KEY != key:
            try:
                _REGISTRY_CACHE = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                _REGISTRY_CACHE = {}
            _REGISTRY_CACHE_KEY = key
    reg = (_REGISTRY_CACHE or {}).get(agent) or {}
    tiers = (reg.get("models") or {}).get("tiers") or {}
    chain = tiers.get("simple") or []
    return chain[0] if chain else None


# ---------------------------------------------------------------- base adapter
class AgentAdapter:
    name = ""
    label = ""
    image = ""            # 原生对话框属主进程名
    driver = None         # module

    # 产品档位里**本驱动已经能读能切**的部分(2026-12-13 起逐个实机验证):
    #   context = 上下文档位; thinking = 思考强度; max = Max 模式
    # 默认全 False —— 产品里有不等于我们支持, 没实现就不声明。
    TIER_CONTROLS: dict = {"context": False, "thinking": False, "max": False}
    TIER_READ = False     # 能不能读当前档位(与切换分开, 读通常先支持)

    # ---- 子类覆盖的能力段 ----
    def _reasoning(self) -> dict:
        return {"mode": "none", "levels": [], "note": ""}

    def _attachments(self) -> dict:
        return {"supported": False, "kinds": [], "method": ""}

    def _skills(self) -> dict:
        return {"supported": False, "count": 0, "method": "", "examples": []}

    def _mcp(self) -> dict:
        return {"supported": False, "method": "", "servers": []}

    def _modes(self) -> list[str]:
        return []

    def _permissions(self) -> list[str]:
        return []

    def _blocked(self) -> dict | None:
        return None

    def capabilities(self) -> dict:
        models = [m["id"] for m in model_catalog.catalog_for(self.name)]
        details = self._model_details()
        meta = model_catalog.catalog_meta(self.name)
        # beta.4 M6: 执行体级来源摘要（group/label 稳定，多源合并为 mixed）
        src = model_catalog.source_for_catalog(
            self.name, details, str(meta.get("source") or ""))
        return {
            "agent": self.name,
            "label": self.label,
            "text": True,
            "follow_up": True,
            "stop": True,
            "models": models,
            "models_detail": details,
            "model_selection": bool(models),
            "reasoning": self._reasoning(),
            "attachments": self._attachments(),
            "skills": self._skills(),
            "mcp": self._mcp(),
            "modes": self._modes(),
            "permissions": self._permissions(),
            "checkin": self._checkin_supported(),
            "quota": self._quota_supported(),
            "blocked": self._blocked(),
            # 输入框上限与实测上下文边界(2026-12-13 实测, 登记在 registry 的 limits)
            "limits": model_catalog.agent_limits(self.name),
            # 产品档位控制能力: 哪些能读、哪些能切(2026-12-13 实机验证后声明)
            "tier_controls": {
                "read": bool(self.TIER_READ),
                "switch": dict(self.TIER_CONTROLS),
                "note": self._tier_note(),
            },
            "catalog_meta": meta,
            **src,
        }

    def _tier_note(self) -> str:
        if not (self.TIER_READ or any(self.TIER_CONTROLS.values())):
            return "BotCabin 还不能读/切这个执行体的产品档位"
        parts = []
        if self.TIER_READ:
            parts.append("可读当前档位")
        got = [k for k, v in self.TIER_CONTROLS.items() if v]
        if got:
            parts.append("可切 " + "/".join(
                {"context": "上下文档位", "thinking": "思考强度",
                 "max": "Max"}[k] for k in got))
        return ", ".join(parts)

    _EFFORT_LABELS = {"none": "不思考", "off": "关闭", "minimal": "最低",
                      "low": "低", "medium": "中", "high": "高",
                      "auto": "自动", "ultra": "极高", "max": "最高",
                      "xhigh": "超高"}

    def _model_details(self) -> list[dict]:
        """逐模型能力档案：模型名/推理模式/可用档位/来源/阻塞/上下文与模态。"""
        rmode = self._reasoning().get("mode", "none")
        out = []
        for m in model_catalog.catalog_for(self.name):
            mode = rmode
            if self.name in ("doubao", "doubaowork") and m["id"] == "自动":
                mode = "auto"
            levels = list(m.get("efforts") or []) if mode == "independent" else []
            # 逐模型真实能力：执行体级声明 independent，但该模型没有任何可用档
            # (DSH profile 未声明 / OpenCode 无 variant) 时，该模型如实标 none。
            if mode == "independent" and not levels:
                mode = "none"
            blocked = model_catalog.model_blocked(self.name, m)
            p = model_catalog.model_params(m)
            src_group, src_label = model_catalog.source_group_for(self.name, m)
            out.append({
                "id": m["id"],
                "display": m["display"],
                # beta.4 M6: 每条模型带来源分组，控制台按来源分组展示
                "source_group": src_group,
                "source_label": src_label,
                # 主数据是产品内实际提供的(上下文档位/默认档/Max/思考强度档, 在
                # 客户端界面里读出); 厂商 API 文档的数字只是旁证。界面实际能发多长
                # 还受 agent 级 limits.input_chars 约束。
                **p,
                "credits": m.get("credits") or "",
                "free": bool(m.get("free")),
                "note": m.get("note") or "",
                "reasoning": {
                    "mode": mode,
                    "levels": levels,
                    "labels": [self._EFFORT_LABELS.get(x, x) for x in levels],
                    "tiers": (self._reasoning().get("levels") or [])
                             if mode == "model_tier" else [],
                    "source": "ui_probe_2026-12-10",
                    # 「产品里有」和「我们支持切换」是两回事: CodeBuddy/Trae 的
                    # 思考强度产品里有, BotCabin 还没实现切换 —— 如实分开写。
                    # read=True 且 levels 为空 = 读过了, 产品就是不给这个模型思考强度。
                    "product": {"levels": p["thinking_levels"],
                                "source": p["thinking_source"],
                                "read": p["thinking_read"],
                                "driven": mode == "independent"},
                },
                "attachments": bool(self._attachments().get("supported")),
                "skills": bool(self._skills().get("invoke")),
                "mcp": bool(self._mcp().get("supported")),
                "tool_calls": None,
                "capability_scope": "agent-level unless reasoning/blocked differ",
                "blocked": blocked,
            })
        return out

    def _checkin_supported(self) -> bool:
        return False

    def _quota_supported(self) -> bool:
        return False

    # ---- 统一动作 ----
    def ensure(self) -> str:
        raise NotImplementedError

    def select_model(self, name: str) -> str:
        if not name:
            return "auto"
        fn = getattr(self.driver, "select_model", None)
        if not fn:
            raise CapabilityUnsupported(self.name, "select_model")
        return fn(name)

    def select_effort(self, level: str) -> str:
        raise CapabilityUnsupported(
            self.name, "select_effort",
            self._reasoning().get("note") or "无独立推理档")

    def attach(self, paths: list[str]) -> dict:
        raise CapabilityUnsupported(self.name, "attachments")

    def list_skills(self) -> list[dict]:
        s = self._skills()
        items = s.get("items")
        if items:
            return [dict(x) for x in items]
        return [{"name": x} for x in s.get("examples", [])]

    def skill_info(self, name: str) -> dict | None:
        """按名字查技能条目(名称/描述/参数提示/风险标签); 没有目录时返回 None。"""
        n = (name or "").strip().lstrip("/")
        if not n:
            return None
        for x in self._skills().get("items") or []:
            if x.get("name") == n:
                return dict(x)
        return None

    def invoke_skill(self, name: str, text: str = "") -> str:
        return self.send(text, skill=name)

    def set_mode(self, mode: str) -> str:
        raise CapabilityUnsupported(self.name, "mode")

    def new_chat(self) -> bool:
        """开一个全新的空会话(任务隔离)。驱动没有入口时抛 CapabilityUnsupported。"""
        fn = getattr(self.driver, "new_chat", None) or getattr(
            self.driver, "new_task", None)
        if not fn:
            raise CapabilityUnsupported(self.name, "new_chat")
        return bool(fn())

    def apply_task_tiers(self, model: str | None, tiers: dict | None) -> list:
        """在**新会话/选模型之后**应用任务级产品档位(2026-12-14)。

        与 agent_router._apply_tiers 同一套回读判据: 任何一项没切过去都抛错,
        绝不静默用默认档发送。返回已应用的项, 供台账记录。
        """
        if not tiers:
            return []
        ct = str(tiers.get("context_tier") or "").strip() or None
        tl = str(tiers.get("thinking_level") or "").strip() or None
        mm = tiers.get("max_mode")
        if mm is not None and not isinstance(mm, bool):
            mm = str(mm).lower() in ("1", "true", "on", "yes")
        if not (ct or tl or mm is not None):
            return []
        ctl = ((self.capabilities() or {}).get("tier_controls") or {}).get(
            "switch") or {}
        drv = self.driver
        applied = []
        if ct:
            if not ctl.get("context"):
                raise RuntimeError("%s 不支持切上下文档位" % self.name)
            r = drv.select_context_tier(ct, model)
            rec = (r or {}).get("context") or {}
            if not rec.get("changed"):
                fixed = str(rec.get("fixed") or "")
                if fixed and fixed.lower() == ct.lower():
                    applied.append({"kind": "context", "level": ct,
                                    "fixed": fixed})
                else:
                    raise RuntimeError(rec.get("err") or "上下文没切过去")
            else:
                applied.append({"kind": "context", "level": ct})
        if tl:
            if not ctl.get("thinking"):
                raise RuntimeError("%s 不支持切思考强度" % self.name)
            fn = getattr(drv, "select_thinking_level", None) \
                or getattr(drv, "select_effort", None)
            if fn is None:
                raise RuntimeError("%s 驱动没有切思考强度的方法" % self.name)
            if getattr(fn, "__name__", "") == "select_effort":
                r = fn(tl)
            else:
                r = fn(tl, model)
            if isinstance(r, str):
                applied.append({"kind": "thinking", "level": tl,
                                "raw": r[:80]})
            else:
                rec = (r or {}).get("thinking") or {}
                if not rec.get("changed"):
                    fixed = str(rec.get("fixed") or "")
                    if fixed and fixed.lower() == tl.lower():
                        applied.append({"kind": "thinking", "level": tl,
                                        "fixed": fixed})
                    else:
                        raise RuntimeError(rec.get("err") or "思考强度没切过去")
                else:
                    applied.append({"kind": "thinking", "level": tl})
        if mm is not None:
            if not ctl.get("max"):
                raise RuntimeError("%s 不支持 Max 开关" % self.name)
            r = drv.set_max_mode(bool(mm), model)
            rec = (r or {}).get("max") or {}
            if not rec.get("changed") and not rec.get("note"):
                raise RuntimeError(rec.get("err") or "Max 没切过去")
            applied.append({"kind": "max", "on": bool(mm)})
        return applied

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 180.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        """派发一条任务并返回回复。

        会话语义(五端统一, 2026-12-12): follow_up=False 是**新任务** —— 在全新的
        空会话里发, 不接在用户或其他任务的会话后面; follow_up=True 是**跟进** ——
        在当前会话里续发, 模型能看到上一轮上下文。
        tiers(2026-12-14): 任务级产品档位; 在新建会话/选完模型之后应用。
        """
        self.ensure()
        explicit_model = model is not None
        if mode:
            self.set_mode(mode)
        if follow_up:
            return clean_reply(self._send_follow_up(text, timeout), text)
        # 新任务一律从空会话开始(驱动有入口时): 接在旧会话后面会让上下文越滚
        # 越大 —— 2026-12-12 实测 CodeBuddy 单轮上下文因此涨到 10 万 tokens。
        # 测试桩(无 _send_text 的裸基类)跳过 UI 步骤。
        is_stub = type(self)._send_text is AgentAdapter._send_text
        if not is_stub:
            try:
                self.new_chat()
            except CapabilityUnsupported:
                pass
            time.sleep(1.0)
        # 普通任务默认用注册表里的低成本档(见 registry_default_model)
        model = model or registry_default_model(self.name)
        if model:
            try:
                r = self.select_model(model)
                # 用户显式点名模型: 未回读验证就不发
                if explicit_model and isinstance(r, str) and \
                        r.startswith("selected:"):
                    raise RuntimeError("%s 模型切换未验证(%s), 已拒绝投递"
                                       % (self.name, r[:120]))
            except CapabilityUnsupported:
                raise
            except Exception:
                if explicit_model:
                    raise
                # 自动档切换失败不阻断：由驱动自行回读/报错
                pass
        if effort:
            try:
                eff = model_catalog.resolve_effort(self.name, model, effort) or effort
                self.select_effort(eff)
            except CapabilityUnsupported:
                raise
            except Exception:
                pass
        # 档位必须在新会话/模型选择之后应用, 否则会被新会话重置
        self.apply_task_tiers(model, tiers)
        if attachments:
            r = self.attach(attachments)
            if not r.get("ok"):
                raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
            time.sleep(self._attach_wait())
        if skill:
            if self._skills().get("invoke") is False:
                raise CapabilityUnsupported(
                    self.name, "skills",
                    "技能菜单可见，但自动调用入口尚未接通")
            text = self._apply_skill(skill, text)
        if is_stub:
            return "ANSWER"
        return clean_reply(self._send_text(text, timeout), text)

    def _send_follow_up(self, text: str, timeout: float) -> str:
        """在当前会话续发。默认实现适用于「本来就发在当前会话里」的驱动。"""
        return self._send_text(text, timeout)

    def _attach_wait(self) -> float:
        """附件挂载后等待 UI 稳定/上传完成（秒）。"""
        return 1.5

    def _apply_skill(self, skill: str, text: str) -> str:
        name = (skill or "").strip()
        if not name:
            return text
        if name.startswith("/"):
            return (name + " " + text).strip()
        return ("/" + name + " " + text).strip()

    def _send_text(self, text: str, timeout: float) -> str:
        raise NotImplementedError

    def stop(self) -> bool:
        fn = getattr(self.driver, "stop", None)
        if fn:
            return bool(fn())
        raise CapabilityUnsupported(self.name, "stop")

    def checkin(self) -> dict:
        raise CapabilityUnsupported(self.name, "checkin")

    def quota(self) -> dict:
        raise CapabilityUnsupported(self.name, "quota")


# ---------------------------------------------------------------- WorkBuddy
class WorkBuddyAdapter(AgentAdapter):
    name = "workbuddy"
    label = "WorkBuddy"
    image = "WorkBuddy-app.exe"
    # 2026-12-13 实机验证: 信息卡上的「上下文窗口 ›」「思考强度 ›」能读能切
    TIER_READ = True
    TIER_CONTROLS = {"context": True, "thinking": True, "max": False}

    def __init__(self):
        import cdp_driver
        self.driver = cdp_driver

    def _reasoning(self):
        return {"mode": "model_tier", "levels": ["low", "medium", "high"],
                "note": "快速/均衡/极致是模型档位；无独立思考强度控件"}

    def _attachments(self):
        # 2026-12-13 实机: 同一入口附加 PNG, Hy4 flash 正确读出图里的数字 →
        # 图片不是"模型声明支持", 而是**客户端入口确实能吃图**, 才在这里声明。
        return {"supported": True, "kinds": ["file", "image"],
                "method": "cdp_drag+native_dialog_fallback",
                "note": "CDP 拖拽免焦点优先; 仅目标已在前台时才用原生对话框兜底"}

    def _skills(self):
        # 2026-12-12 实采 `/` 菜单: 技能 26 + 指令 4(/compact /loop 两个表格指令)
        return _skills_block(self.name, "slash_picker",
                             note="键入 /技能名 → 回车选中标签 → 任务正文即参数")

    def _mcp(self):
        return {"supported": True, "method": "connector_menu", "servers": [],
                "invoke": False,
                "note": "MCP/连接器设置入口可见；按安全边界不自动改第三方配置"}

    def _modes(self):
        return []

    def _permissions(self):
        return ["默认权限", "允许完全访问"]

    def _checkin_supported(self):
        return True

    def _quota_supported(self):
        return False

    def select_effort(self, level: str) -> str:
        return self.driver.select_effort(level)

    def ensure(self):
        if self.driver.cdp_alive(timeout=2.0):
            return "cdp-ready"
        return self.driver.ensure_wb()

    def _send_text(self, text, timeout):
        return self.driver.deliver_and_collect(text, timeout=timeout)

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 180.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        """WB 附件必须在「不新建任务」的当前会话发送，否则新任务清空附件。"""
        self.ensure()
        if follow_up:
            return clean_reply(self._send_follow_up(text, timeout), text)
        self._last_prompt = text
        # 普通任务默认走低价档(与 router 的 simple 档一致: Hy4 flash)。
        # 注册表里 WB 没有 models.tiers(别名更复杂, 由 router 的 _pick_wb_model
        # 处理), 这里给适配器直调(探针/控制台)一个同款兜底。
        model = model or registry_default_model(self.name) or "Hy4 flash"
        if skill:
            return self._send_with_skill(text, skill, timeout, attachments,
                                         model, effort, tiers)
        if attachments:
            # 先开新会话，再挂附件；挂上后不能再新建任务（会清空附件）。
            # 否则复用旧会话会撞上同文本去重，附件永远发不出去。
            try:
                self.driver.new_chat()
            except Exception:
                pass
            time.sleep(1.5)
            # 模型必须在**进了新会话之后**再切: WB 每个新会话默认套回
            # MiniMax-M4(0.35x), 在旧会话输入框上切的低价档带不过来
            # (2026-12-12 视觉复核: 一条「回复暗号」消耗 ♢4.32)。
            self._select_in_session(model, effort)
            self.apply_task_tiers(model, tiers)
            r = self.attach(attachments)
            if not r.get("ok"):
                raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
            time.sleep(self._attach_wait())
            # follow_up=True: 不新建任务，保留刚挂上的附件。
            # 不走 deliver_and_collect 的会话标题守卫（当前会话可能无标题），
            # 直接在当前会话投递并做尾部增量采集。
            async def _run():
                with self.driver._cdp_lock:
                    snap = await self.driver._deliver_async(
                        text, follow_up=True, preserve_attachments=True)
                return await self.driver._poll_tail_async(snap, timeout)

            reply = asyncio.run(_run())
            # 2026-12-20 实机(S1): 附件路径绕开 deliver_and_collect, 首轮结束后
            # 从不记会话句柄; 路由层兜底读"侧栏最新卡片"时新会话卡还没进侧栏,
            # 把上一个会话的标题记成了本任务句柄 → 之后切回原任务打开的是别的
            # 会话。附件任务与纯文本任务一样在首轮回复后记句柄。
            try:
                self.driver.capture_session_title()
            except Exception:
                pass
            return clean_reply(reply, text)
        # 纯文本: 模型切换交给 driver —— 在它新建的会话内、输入文本之前执行。
        # 任务级档位则要先由自己开新会话+选模型, 再切档, 最后让 driver 跳过新建。
        if tiers:
            if not self.driver.new_chat():
                raise RuntimeError("无法进入全新会话, 已拒绝投递")
            self._select_in_session(model, effort)
            self.apply_task_tiers(model, tiers)
            return clean_reply(self.driver.deliver_and_collect(
                text, timeout=timeout, model_pref=None, skip_new_task=True), text)
        return clean_reply(self.driver.deliver_and_collect(
            text, timeout=timeout, model_pref=model), text)

    def _select_in_session(self, model: str | None, effort: str | None) -> None:
        """在当前(刚新建的)会话里选档位与模型; 档位与具体模型互斥, 模型优先。"""
        if effort:
            self.select_effort(effort)
        if model:
            self.select_model(model)

    def _send_with_skill(self, text: str, skill: str, timeout: float,
                         attachments: list[str] | None = None,
                         model: str | None = None,
                         effort: str | None = None,
                         tiers: dict | None = None) -> str:
        """WB 斜杠技能：输入 /skill → Enter 选中 → 输入任务 → Enter 发送。"""
        name = skill.strip().lstrip("/")
        try:
            self.driver.new_chat()
        except Exception:
            pass
        time.sleep(1.5)
        # 新会话默认是 MiniMax-M4: 进了新会话再切低价档(见 send 的说明)
        self._select_in_session(model, effort)
        self.apply_task_tiers(model, tiers)
        if attachments:
            r = self.attach(attachments)
            if not r.get("ok"):
                raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
            time.sleep(self._attach_wait())

        async def _run():
            import websockets
            url = await self.driver._page()
            async with websockets.connect(url, open_timeout=10,
                                          max_size=20 * 1024 * 1024) as ws:
                # 聚焦；无附件时清空草稿；有附件时不能全选/退格，否则删 chip
                await _ws_eval(ws, """
                  (() => {
                    const eds=[...document.querySelectorAll('div[contenteditable="true"]')]
                      .filter(e=>e.offsetParent!==null)
                      .sort((a,b)=>b.getBoundingClientRect().top-a.getBoundingClientRect().top);
                    const ed=eds[0]; if(!ed) return 'none';
                    ed.focus();
                    if(!%s){
                      const sel=window.getSelection(); const r=document.createRange();
                      r.selectNodeContents(ed); sel.removeAllRanges(); sel.addRange(r);
                    }
                    return 'ok';
                  })()
                """ % ("true" if attachments else "false"))
                if not attachments:
                    await _ws_key(ws, "Backspace", "Backspace", 8)
                await asyncio.sleep(0.3)
                await _ws_insert(ws, "/" + name)
                await asyncio.sleep(1.0)
                await _ws_key(ws, "Enter", "Enter", 13)
                await asyncio.sleep(1.0)
                await _ws_insert(ws, " " + text)
                await asyncio.sleep(0.4)
                baseline = await self.driver._chat_tail_async()
                await _ws_key(ws, "Enter", "Enter", 13)
            # 技能 chip 会先出现在聊天列；「已完成」出现后再等渲染稳定，
            # 避免只采到 chip/用户消息。
            # 2026-12-18 实机: 之前用 `"已完成" in tail[idx:]` 判完成，
            # 任务正文表格里出现「已完成/Alice」时发送当秒就误判完成，采到的是
            # 工具步骤中间的思考文案；必须认状态行「已完成 46s」。
            deadline = time.time() + timeout
            saw_done = False
            anchor = text.strip()[:12]
            done_re = re.compile(r"已完成\s*\d+(?:\.\d+)?\s*s")
            while time.time() < deadline:
                await asyncio.sleep(4)
                tail = await self.driver._chat_tail_async()
                idx = tail.rfind(anchor) if anchor else -1
                if idx >= 0 and done_re.search(tail[idx:]):
                    saw_done = True
                    break
            if saw_done:
                await asyncio.sleep(8)
            raw = await self.driver._chat_tail_async()
            if saw_done and re.search(r"已处理\s*\d+|深度思考中|查看文件、|运行校验：", raw):
                # 状态刚出现时正文可能仍停在工具步骤；再等一轮最终文案。
                await asyncio.sleep(4)
                raw = await self.driver._chat_tail_async()
            return raw

        raw = asyncio.run(_run())
        self._last_raw_tail = raw
        # 2026-12-18 实机: skill 路径绕开 deliver_and_collect, 旧会话柄仍留在
        # _LAST_ACTIVE_TITLE, 任务会被记成上一个任务的 session_title。完成时
        # 刷新当前会话标题，保证后续 follow_up 定向到本 skill 任务会话。
        try:
            self.driver.capture_session_title()
        except Exception:
            pass
        return clean_reply(raw, text)

    def attach(self, paths):
        return asyncio.run(self._attach_async(paths))

    def _attach_wait(self) -> float:
        # WB 附件 chip 出现后仍在上传，需等云端处理完成再发送
        return 6.0

    def _send_follow_up(self, text: str, timeout: float) -> str:
        """在刚派发过的那个会话里续发: 以「上一条提示词」为内容标记校验会话
        归属(见 cdp_driver._ensure_session), 校验不过会拒绝盲发并抛错。"""
        marker = (getattr(self, "_last_prompt", "") or "").strip()[:16]
        kw = {}
        rid = getattr(self.driver, "last_session_id", lambda: "")() or ""
        if rid:
            kw["resume_id"] = rid
        return self.driver.deliver_and_collect(
            text, timeout=timeout, follow_up=True,
            resume_title=self.driver.last_session_title(),
            resume_marker=marker, **kw)

    async def _attach_async(self, paths):
        import websockets
        url = await self.driver._page()
        rect_js = r"""
          (() => {
            const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
              .filter(e => e.offsetParent !== null);
            if (!eds.length) return null;
            eds.sort((a, b) => {
              const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
              return rb.width * rb.height - ra.width * ra.height;
            });
            const r = eds[0].getBoundingClientRect();
            return JSON.stringify({x: Math.round(r.x + r.width / 2),
                                   y: Math.round(r.y + r.height / 2)});
          })()
        """
        results = []
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            for p in paths:
                last_fail = {"path": p, "error": "attach not attempted"}
                attached_ok = False
                before_visible = await action_guard.dom_attachment_count(
                    ws, _ws_eval, p)
                # 1) CDP 拖拽优先: 不打开原生对话框、不抢焦点(2026-12-19 实测)
                if await _agent_attachment_via_cdp(ws, p, before_visible, rect_js):
                    results.append({"path": p, "name": Path(p).name,
                                    "via": "cdp_drag"})
                    await asyncio.sleep(0.8)
                    continue
                # 2) 原生对话框兜底: 仅当用户本来就在使用 WorkBuddy 时才允许,
                #    不在前台时拒绝为附件抢焦点
                if not action_guard.foreground_is_image(("workbuddy",)):
                    return {"ok": False, "attached": results,
                            "failed": [{"path": p,
                                        "error": "CDP 拖拽附件未回显; 目标不在前台，已拒绝抢焦点开原生对话框"}]}
                for attempt in range(3):
                    await _ws_key(ws, "Escape", "Escape", 27, times=2)
                    await asyncio.sleep(0.3)
                    if attempt > 0:
                        try:
                            self.driver.ensure_wb(activate=True)
                        except Exception:
                            pass
                        await asyncio.sleep(0.5)
                    ok = await _ws_click_selector(ws, ".cr-add-menu__trigger", 5)
                    if not ok:
                        last_fail = {"path": p, "error": "add menu trigger not found"}
                        continue
                    await asyncio.sleep(0.6)
                    if not await _ws_click_leaf(ws, "添加文件", timeout=3):
                        last_fail = {"path": p, "error": "添加文件 not found"}
                        continue
                    await asyncio.sleep(0.7)
                    if not await _ws_click_leaf(ws, "本地文件", timeout=3):
                        last_fail = {"path": p, "error": "本地文件 not found"}
                        continue
                    r = _attach_native([p], self.image)
                    if r.get("ok"):
                        seen = await action_guard.wait_attachment_visible(
                            ws, _ws_eval, p, before=before_visible,
                            timeout=5.0, interval=0.5)
                        if seen:
                            attached_ok = True
                            results.extend(r.get("attached") or [])
                            break
                        last_fail = {"path": p,
                                     "error": "附件没有出现在输入框(回显校验失败)"}
                        await asyncio.sleep(0.8)
                        continue
                    failures = r.get("failed") or [{"path": p, "error": r}]
                    last_fail = failures[0] if isinstance(failures, list) and failures else last_fail
                    await asyncio.sleep(1.0)
                if not attached_ok:
                    return {"ok": False, "attached": results,
                            "failed": [last_fail]}
                await asyncio.sleep(0.8)
        return {"ok": True, "attached": results, "failed": []}

    def checkin(self):
        import workbuddy_api
        return workbuddy_api.checkin()

    def stop(self):
        return bool(self.driver.stop_wb())


class WorkBuddyAIAdapter(WorkBuddyAdapter):
    """WorkBuddy AI 国际版：独立客户端/独立 profile/独立端口(9224)。

    共用 UI 驱动代码但通过 workbuddy_ai_driver 加载隔离模块实例；
    国际版账号/签到体系独立且未确认每日签到，不继承国内 billing 签到。
    """
    name = "workbuddy-ai"
    label = "WorkBuddy AI"
    image = "WorkBuddyAI-app.exe"

    def __init__(self):
        import workbuddy_ai_driver
        self.driver = workbuddy_ai_driver

    def _checkin_supported(self):
        return False

    def checkin(self):
        raise CapabilityUnsupported(self.name, "checkin",
                                    "国际版签到入口未确认，不自动执行")


# ---------------------------------------------------------------- CodeBuddy
class CodeBuddyAdapter(AgentAdapter):
    name = "codebuddy"
    label = "CodeBuddy"
    image = "CodeBuddy CN.exe"
    # 2026-12-13 实机验证: hover 层里的「上下文」「思考强度」滑杆能读能切。
    # 注意产品行为: 改某个模型的档位会把它设为当前模型。
    TIER_READ = True
    TIER_CONTROLS = {"context": True, "thinking": True, "max": False}

    def __init__(self):
        import codebuddy_driver
        self.driver = codebuddy_driver

    def _reasoning(self):
        return {"mode": "none", "levels": [],
                "note": "无独立思考强度；标准/计划/仅回答/PTC 是工作模式"}

    def _attachments(self):
        # 2026-12-13 实机: 同一入口附加 PNG, Hy4 flash 正确读出图里的数字
        return {"supported": True, "kinds": ["file", "folder", "image"],
                "method": "cdp_drag+native_dialog_fallback",
                "note": "CDP 拖拽免焦点优先; 仅目标已在前台时才用原生对话框兜底"}

    def _skills(self):
        # 2026-12-12 实采 `/` 菜单: Skills 9 + 内置指令 9 + Commands 9
        return _skills_block(self.name, "slash_picker",
                             note="键入 / → 显示更多 Skills → 点技能名 → 任务正文即参数")

    def _mcp(self):
        return {"supported": True, "method": "mcp_menu", "servers": [],
                "invoke": False,
                "note": "MCP 设置入口可见；按安全边界不自动改第三方配置"}

    def _modes(self):
        return ["标准", "计划", "仅回答", "PTC", "创建智能体"]

    def _permissions(self):
        return ["默认权限"]

    def _quota_supported(self):
        return False

    def capabilities(self):
        c = super().capabilities()
        # 2026-12-12 实测(暗号两轮): 新对话里记住暗号, follow_up 续发能答出来。
        # 此前标 false 的理由「驱动没有会话续接入口」不成立 —— 驱动本来就发在
        # 当前面板里, 续发即跟进。新任务则先点「创建新对话」隔离。
        # 注意: CodeBuddy 自带跨对话记忆, 「请记住…」类内容在新对话里也可能被想起。
        c["follow_up"] = True
        return c

    def ensure(self):
        if self.driver.cdp_alive(timeout=2.0):
            return "cdp-ready"
        return self.driver.ensure_cb()

    def _select_skill(self, skill: str, text: str) -> str:
        return asyncio.run(self._select_skill_async(
            skill.strip().lstrip("/"), text))

    async def _select_skill_async(self, name: str, text: str) -> str:
        """CodeBuddy 斜杠技能：输入 / → 展开 Skills → 点技能名 → 写入任务文本。

        之后由 driver.send_and_collect(prefilled=True) 只发送、不再清空 composer。
        """
        import websockets
        target = await self.driver._find_chat_target()
        if not target:
            await self.driver._open_chat_view()
            target = await self.driver._find_chat_target()
        if not target:
            raise RuntimeError("CodeBuddy 聊天面板未找到")
        async with websockets.connect(target["webSocketDebuggerUrl"],
                                      open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            eid = 0

            async def call(method, params=None):
                nonlocal eid
                eid += 1
                await ws.send(json.dumps({"id": eid, "method": method,
                                          "params": params or {}}))
                while True:
                    m = json.loads(await ws.recv())
                    if m.get("id") == eid:
                        return m.get("result") or {}

            async def ev(expr):
                r = await call("Runtime.evaluate", {"expression": expr,
                                                    "returnByValue": True})
                return (r.get("result") or {}).get("value")

            # 聚焦 + 清空。必须挑**可见**的编辑器: CodeBuddy 是多标签聊天, DOM 里
            # 第一个 contenteditable 属于别的标签(祖先 visibility:hidden)。
            await ev("""
              (() => {
                const d=window.frames[0].document;
                const shown=e=>{ if(!e.offsetParent) return false;
                  for(let a=e;a&&a!==d.body;a=a.parentElement){const s=getComputedStyle(a);
                    if(s.visibility==='hidden'||s.display==='none') return false;}
                  const r=e.getBoundingClientRect(); return r.width>2&&r.height>2; };
                const ed=[...d.querySelectorAll('[contenteditable=true]')].filter(shown)[0];
                if(!ed) return 'none'; ed.focus();
                // 选区与 execCommand 必须用内层窗口(这段 JS 跑在外层 shell 上)
                const w=window.frames[0];
                const s=w.getSelection(); const r=d.createRange();
                r.selectNodeContents(ed); s.removeAllRanges(); s.addRange(r);
                d.execCommand('delete');
                return 'ok';
              })()
            """)
            await asyncio.sleep(0.3)
            await call("Input.insertText", {"text": "/"})
            await asyncio.sleep(1.2)

            def leaf_expr(target):
                return """
                (() => {
                  const d=window.frames[0].document;
                  const vis=e=>{
                    if(!e.offsetParent) return false;
                    for(let a=e;a&&a!==d.body;a=a.parentElement){
                      const s=getComputedStyle(a);
                      if(s.visibility==='hidden'||s.display==='none') return false;}
                    const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};
                  const el=[...d.querySelectorAll('*')].filter(vis)
                    .find(e=>!e.children.length && (e.textContent||'').trim()===%s);
                  if(!el) return null;
                  el.scrollIntoView({block:'center'});
                  const r=el.getBoundingClientRect();
                  return JSON.stringify({x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});
                })()
                """ % json.dumps(target)

            pt = await ev(leaf_expr(name))
            if not pt:
                more = await ev(leaf_expr("显示更多 Skills"))
                if more:
                    p = json.loads(more)
                    for typ in ("mousePressed", "mouseReleased"):
                        await call("Input.dispatchMouseEvent",
                                   {"type": typ, "x": p["x"], "y": p["y"],
                                    "button": "left", "clickCount": 1})
                    await asyncio.sleep(1.2)
                    pt = await ev(leaf_expr(name))
            if not pt:
                raise RuntimeError("CodeBuddy 技能菜单没有 " + name)
            p = json.loads(pt)
            for typ in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": typ, "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
            await asyncio.sleep(0.8)
            await call("Input.insertText", {"text": " " + text})
            await asyncio.sleep(0.4)
            return "selected:" + name

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 300.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        if follow_up:
            # CodeBuddy 的驱动本来就发在当前面板: 续发即跟进, 上一轮上下文都在
            self.ensure()
            return clean_reply(self._send_follow_up(text, timeout), text)
        if skill:
            self.ensure()
            self.new_chat()
            time.sleep(1.0)
            if model:
                r = self.select_model(model)
                if isinstance(r, str) and r.startswith("selected:"):
                    raise RuntimeError("CodeBuddy 模型切换未验证(%s), 已拒绝投递"
                                       % r[:120])
            self.apply_task_tiers(model, tiers)
            self._select_skill(skill, text)
            if attachments:
                r = self.attach(attachments)
                if not r.get("ok"):
                    raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
                time.sleep(self._attach_wait())
            return clean_reply(self.driver.send_and_collect(
                text, timeout=timeout, prefilled=True), text)
        if attachments:
            # 带附件: 新对话 → 选模型 → 挂附件 → 发送时**不全选**(否则附件 chip
            # 会被 insertText 覆盖掉, 模型那边就是"没有附件")
            self.ensure()
            self.new_chat()
            time.sleep(1.0)
            model = model or registry_default_model(self.name) or "Hy4Free"
            r = self.select_model(model)
            if isinstance(r, str) and r.startswith("selected:"):
                raise RuntimeError("CodeBuddy 模型切换未验证(%s), 已拒绝投递"
                                   % r[:120])
            self.apply_task_tiers(model, tiers)
            r = self.attach(attachments)
            if not r.get("ok"):
                raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
            time.sleep(self._attach_wait())
            return clean_reply(self.driver.send_and_collect(
                text, timeout=timeout, keep_attachments=True), text)
        return super().send(text, model=model, effort=effort,
                            attachments=None, skill=None, mode=mode,
                            timeout=timeout, tiers=tiers)

    def _send_text(self, text, timeout):
        return self.driver.send_and_collect(text, timeout=timeout)

    def attach(self, paths):
        return asyncio.run(self._attach_async(paths))

    async def _attach_async(self, paths):
        import websockets
        target = await self.driver._find_chat_target()
        if not target:
            await self.driver._open_chat_view()
            target = await self.driver._find_chat_target()
        if not target:
            return {"ok": False, "attached": [],
                    "failed": [{"error": "chat panel not found"}]}
        rect_js = self.driver._doc_js(r"""
          const ed = shownAll('[contenteditable=true]')[0];
          if (!ed) return null;
          const r = ed.getBoundingClientRect();
          return JSON.stringify({x: Math.round(r.x + r.width / 2),
                                 y: Math.round(r.y + r.height / 2)});
        """)
        results = []
        async with websockets.connect(target["webSocketDebuggerUrl"],
                                      max_size=10 * 1024 * 1024) as ws:
            for p in paths:
                attached_ok = False
                last_fail = {"path": p, "error": "attach not attempted"}
                before_visible = await action_guard.dom_attachment_count(
                    ws, _ws_eval, p)
                # 1) CDP 拖拽优先: 不开原生对话框/不抢焦点(2026-12-19 实测)
                if await _agent_attachment_via_cdp(ws, p, before_visible, rect_js):
                    results.append({"path": p, "name": Path(p).name,
                                    "via": "cdp_drag"})
                    await asyncio.sleep(1.0)
                    continue
                # 2) 原生对话框兜底: 仅当用户本来就在使用 CodeBuddy
                if not action_guard.foreground_is_image(("codebuddy",)):
                    return {"ok": False, "attached": results,
                            "failed": [{"path": p,
                                        "error": "CDP 拖拽附件未回显; 目标不在前台，已拒绝抢焦点开原生对话框"}]}
                for attempt in range(3):
                    await _ws_key(ws, "Escape", "Escape", 27, times=2)
                    await asyncio.sleep(0.3)
                    if attempt > 0:
                        try:
                            self.driver.ensure_cb()
                        except Exception:
                            pass
                        await asyncio.sleep(0.5)
                    ok = await _ws_click_leaf(ws, "上传文件或更多操作",
                                              doc_expr="window.frames[0].document",
                                              exact=False, timeout=4)
                    if not ok:
                        ok = await _ws_click_leaf(ws, "上传文件或更多操作",
                                                  exact=False, timeout=2)
                    if not ok:
                        last_fail = {"path": p, "error": "upload button not found"}
                        continue
                    await asyncio.sleep(0.5)
                    if not await _ws_click_leaf(ws, "添加上下文",
                                                doc_expr="window.frames[0].document",
                                                timeout=3):
                        last_fail = {"path": p, "error": "添加上下文 not found"}
                        continue
                    await asyncio.sleep(0.5)
                    if not await _ws_click_leaf(ws, "添加本地文件",
                                                doc_expr="window.frames[0].document",
                                                timeout=3):
                        last_fail = {"path": p, "error": "添加本地文件 not found"}
                        continue
                    r = _attach_native([p], self.image)
                    if r.get("ok"):
                        seen = await action_guard.wait_attachment_visible(
                            ws, _ws_eval, p, before=before_visible,
                            timeout=5.0, interval=0.5)
                        if seen:
                            attached_ok = True
                            results.extend(r.get("attached") or [])
                            break
                        last_fail = {"path": p,
                                     "error": "附件没有出现在输入框(回显校验失败)"}
                        await asyncio.sleep(0.8)
                        continue
                    failures = r.get("failed") or [{"path": p, "error": r}]
                    last_fail = failures[0] if isinstance(failures, list) and failures else last_fail
                    await asyncio.sleep(1.0)
                if not attached_ok:
                    return {"ok": False, "attached": results,
                            "failed": [last_fail]}
                await asyncio.sleep(1.0)
        return {"ok": True, "attached": results, "failed": []}

    def set_mode(self, mode: str) -> str:
        return asyncio.run(self._set_mode_async(mode))

    async def _set_mode_async(self, mode):
        import websockets
        target = await self.driver._find_chat_target()
        if not target:
            raise CapabilityUnsupported(self.name, "mode", "chat panel not found")
        async with websockets.connect(target["webSocketDebuggerUrl"],
                                      max_size=10 * 1024 * 1024) as ws:
            # 当前模式按钮: **可见**的按钮文本 ∈ modes(多标签下隐藏标签的按钮也在 DOM 里)
            raw = await _ws_eval(ws, self.driver._doc_js(r"""
              const modes = ["标准","计划","仅回答","PTC","创建智能体"];
              const b = shownAll('button').find(e => modes.includes((e.textContent||'').trim()));
              if (!b) return null;
              const r = b.getBoundingClientRect();
              return JSON.stringify({x: Math.round(r.x+r.width/2), y: Math.round(r.y+r.height/2),
                                     cur: (b.textContent||'').trim()});
            """))
            if not raw:
                raise CapabilityUnsupported(self.name, "mode", "mode button not found")
            p = json.loads(raw)
            if p["cur"] == mode:
                return "already:" + mode
            await _ws_click(ws, p["x"], p["y"])
            await asyncio.sleep(0.8)
            if not await _ws_click_leaf(ws, mode,
                                        doc_expr="window.frames[0].document",
                                        timeout=3):
                raise RuntimeError("CodeBuddy 模式菜单没有 " + mode)
            await asyncio.sleep(0.8)
            # 回读: 模式按钮上的文字必须已经是目标模式(点了不等于切了)
            rb = await _ws_eval(ws, self.driver._doc_js(r"""
              const b = shownAll('button').find(e => ["标准","计划","仅回答","PTC","创建智能体"]
                .includes((e.textContent||'').trim()));
              return b ? (b.textContent||'').trim() : '';
            """))
            if rb != mode:
                raise RuntimeError("CodeBuddy 模式切换未生效(仍是 %s)" % (rb or "未知"))
            return "verified:" + mode


# ---------------------------------------------------------------- Trae
class TraeAdapter(AgentAdapter):
    name = "trae"
    label = "Trae"
    image = "Trae CN.exe"
    # 2026-12-13 实机验证: hover 层里的「思考强度」单选与「切换 Max」能读能切
    TIER_READ = True
    TIER_CONTROLS = {"context": False, "thinking": True, "max": True}

    def __init__(self):
        import trae_driver
        self.driver = trae_driver

    def _reasoning(self):
        return {"mode": "none", "levels": [],
                "note": "无独立思考强度；芯片 Max 是模型徽标，不是档位"}

    def _attachments(self):
        return {"supported": True, "kinds": ["file", "feishu_doc"],
                "method": "cdp_drag+native_dialog_fallback",
                "note": "CDP 拖拽免焦点优先; 仅目标已在前台时才用原生对话框兜底"}

    def _skills(self):
        # 2026-12-12 实采 `/` 弹层: 插件 8 + 命令 4(Side Chat/Spec/Plan/Goal) + 技能 53
        return _skills_block(self.name, "slash_picker",
                             note="键入 /技能名 过滤弹层 → 真鼠标点条目 → 任务正文即参数")

    def _mcp(self):
        return {"supported": True, "method": "settings_mcp", "servers": [],
                "invoke": False,
                "note": "MCP 设置入口可见；按安全边界不自动改第三方配置"}

    def _modes(self):
        # Trae 有 IDE / SOLO 两种窗口形态, 以及 Agent 侧入口(2026-12-20 实机)。
        return ["IDE", "SOLO", "Agent"]

    def set_mode(self, mode: str) -> str:
        return self.driver.set_mode(mode)

    def _permissions(self):
        return ["手动审批", "自动审批", "完全访问", "自定义"]

    def _checkin_supported(self):
        return True

    def _quota_supported(self):
        return True

    def ensure(self):
        if self.driver.cdp_alive(timeout=2.0):
            return "cdp-ready"
        return self.driver.ensure_trae()

    def _send_text(self, text, timeout):
        return self.driver.send_and_collect(text, timeout=timeout)

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 180.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        self.ensure()
        if mode:
            # 失败即抛出: 不允许模式切换异常被吞后按旧模式继续发送
            self.set_mode(mode)
        if follow_up:
            # 跟进不点「新任务」: SOLO 的输入框就在当前会话底部, 续发即带上下文
            self.driver.ensure_visible()
            return clean_reply(self.driver.send_and_collect(
                text, timeout=timeout), text)
        # 窗口最小化/被遮挡时 Trae 不重绘: 附件菜单、技能菜单都点不开, 必须先还原
        self.driver.ensure_visible()
        # 新任务开干净会话(2026-12-12 实测 SOLO/IDE 均可正常收集)。跟进走
        # router.follow_up → driver.send_and_collect, 不经过这里, 仍在原会话续发。
        # IDE 模式没有「新任务」入口时返回 False, 沿用当前会话。
        try:
            self.driver.new_task()
            time.sleep(1.2)
        except Exception:
            pass
        # 普通任务默认用低成本档(注册表 tiers.simple); 显式 model 优先。
        # 2026-12-12 实测教训: 芯片停在 MiniMax-M4 Max 时, 所有回归任务都在用
        # 最贵档, 当天把积分跑光 —— 而 Trae 注册表的 simple/medium/complex
        # 都配置为 Seed-Code(0.06x)。
        model = model or registry_default_model(self.name)
        if model:
            self.select_model(model)
        self.apply_task_tiers(model, tiers)
        if attachments:
            # 原生文件对话框要收系统级键盘输入: 先把 Trae 窗口激活到前台,
            # 对话框才会自然成为前台窗口(否则 native_dialog 会拒绝输入)
            try:
                self.driver._restore_window(activate=True)
                time.sleep(0.4)
            except Exception:
                pass
            r = self.attach(attachments)
            if not r.get("ok"):
                raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
            time.sleep(self._attach_wait())
        if skill:
            self._select_skill(skill)
            raw = self.driver.send_and_collect(text, timeout=timeout,
                                               skill_chip=True)
        else:
            raw = self.driver.send_and_collect(text, timeout=timeout)
        if attachments:
            # 附件必须随消息一起发出去; 还留在输入框 = 这次发送没带上它们
            left = self.chips_left()
            if left > 0:
                raise RuntimeError("附件没有随消息发出, 仍有 %d 个留在输入框" % left)
        return clean_reply(raw, text)

    def _select_skill(self, skill: str) -> str:
        return asyncio.run(self._select_skill_async(skill.strip().lstrip("/")))

    # Trae 编辑器技能标签: data-skill-mention(2026-12-12 实测 DOM)
    _SKILL_CHIP_JS = ("document.querySelectorAll('.chat-input-v2-input-box-editable "
                      "[data-skill-mention]').length")
    _SKILL_ITEM_JS = """
    (() => {
      const NAME = %s;
      const vis = e => { const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0; };
      const items = [...document.querySelectorAll('.popup-menu-item')].filter(vis)
        .filter(it => { const t = it.querySelector('.popup-menu-item__title');
                        return t && (t.textContent || '').trim() === NAME; });
      if (!items.length) return null;
      const it = items[0];
      it.scrollIntoView({block: 'center'});
      const r = it.getBoundingClientRect();
      return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                             text: (it.innerText || '').replace(/\\s+/g, ' ').slice(0, 80)});
    })()
    """

    async def _select_skill_async(self, name: str) -> str:
        """Trae 斜杠技能: 键入 /<技能名> → 真鼠标点弹层条目 → 校验技能标签。

        2026-12-12 修正: 旧实现只键入 "/" 再对文本叶子做 DOM click —— 65 项的
        滚动列表里点不中, 技能根本没被选中, 发出去的是 "/ + 任务文本"的纯文本
        (面板实测: 用户消息是 "/只回答数字…"), 模型照常回答所以旧探针误判 PASS。
        """
        import websockets
        url = await self.driver._page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            await _ws_key(ws, "Escape", "Escape", 27, times=2)
            await asyncio.sleep(0.3)
            # 真实点击编辑器，否则 Ctrl+A 不会落到 Lexical 选区
            raw = await _ws_eval(ws, """
              (() => {
                const ed=document.querySelector('.chat-input-v2-input-box-editable');
                if(!ed) return null;
                const r=ed.getBoundingClientRect();
                return JSON.stringify({x:Math.round(r.x+r.width/2),
                  y:Math.round(r.y+r.height/2)});
              })()
            """)
            if not raw:
                raise CapabilityUnsupported(self.name, "skills",
                                            "chat editor not found")
            p = json.loads(raw)
            await _ws_click(ws, p["x"], p["y"])
            await asyncio.sleep(0.2)
            # Ctrl+A / Backspace 清空残留文本和旧标签
            await ws.send(json.dumps({
                "id": int(time.time() * 1000) % 1000000,
                "method": "Input.dispatchKeyEvent",
                "params": {"type": "keyDown", "modifiers": 2, "key": "a",
                           "code": "KeyA", "windowsVirtualKeyCode": 65}}))
            await ws.send(json.dumps({
                "id": int(time.time() * 1000) % 1000000 + 1,
                "method": "Input.dispatchKeyEvent",
                "params": {"type": "keyUp", "modifiers": 2, "key": "a",
                           "code": "KeyA", "windowsVirtualKeyCode": 65}}))
            await _ws_key(ws, "Backspace", "Backspace", 8)
            await asyncio.sleep(0.3)
            # 键入 /<技能名>: 菜单按前缀过滤, 目标条目会排到最前
            await _ws_type(ws, "/" + name)
            item = None
            for _ in range(10):
                await asyncio.sleep(0.4)
                got = await _ws_eval(ws, self._SKILL_ITEM_JS % json.dumps(name))
                if got:
                    item = json.loads(got)
                    break
            if not item:
                await self._clear_trae_draft(ws, p)
                raise RuntimeError("Trae 技能菜单没有 " + name)
            await _ws_click(ws, item["x"], item["y"])
            await asyncio.sleep(0.9)
            chips = await _ws_eval(ws, self._SKILL_CHIP_JS)
            if int(chips or 0) < 1:
                await self._clear_trae_draft(ws, p)
                raise RuntimeError("Trae 技能标签未插入(%s)" % name)
            return "selected:" + name

    @staticmethod
    async def _clear_trae_draft(ws, p: dict) -> None:
        await _ws_click(ws, p["x"], p["y"])
        await asyncio.sleep(0.2)
        for _ in range(24):
            await _ws_key(ws, "Backspace", "Backspace", 8, times=1)
            await asyncio.sleep(0.02)
        await _ws_key(ws, "Escape", "Escape", 27)

    def attach(self, paths):
        return asyncio.run(self._attach_async(paths))

    def _attach_wait(self) -> float:
        return 3.0

    # 输入框里的附件芯片(2026-12-12 实测 DOM): 名称叶子 + 「移除文件」按钮
    _CHIPS_JS = ("document.querySelectorAll("
                 "'.chat-input-v2-file-upload-item-name').length")
    _REMOVE_JS = r"""
      (() => {
        const vis = e => { const r = e.getBoundingClientRect();
          return r.width > 0 && r.height > 0; };
        const b = [...document.querySelectorAll('[aria-label="移除文件"]')].filter(vis);
        if (!b.length) return null;
        const r = b[b.length - 1].getBoundingClientRect();
        return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
      })()
    """

    @staticmethod
    async def _clear_chips(ws) -> int:
        """清掉输入框里残留的附件芯片, 返回清掉的个数(它们不属于本次任务)。"""
        n = 0
        while n < 8:
            raw = await _ws_eval(ws, TraeAdapter._REMOVE_JS)
            if not raw:
                break
            p = json.loads(raw)
            await _ws_click(ws, p["x"], p["y"])
            await asyncio.sleep(0.25)
            n += 1
        return n

    @staticmethod
    async def _chip_count(ws) -> int:
        return int(await _ws_eval(ws, TraeAdapter._CHIPS_JS) or 0)

    async def _attach_async(self, paths):
        import websockets
        url = await self.driver._page_url()
        rect_js = r"""
          (() => {
            const ed = document.querySelector('.chat-input-v2-input-box-editable');
            if (!ed || ed.offsetParent === null) return null;
            const r = ed.getBoundingClientRect();
            return JSON.stringify({x: Math.round(r.x + r.width / 2),
                                   y: Math.round(r.y + r.height / 2)});
          })()
        """
        results = []
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            await _ws_key(ws, "Escape", "Escape", 27, times=2)
            await asyncio.sleep(0.3)
            leftovers = await self._clear_chips(ws)
            if leftovers:
                await asyncio.sleep(0.4)
            base = 0  # 进入时已清场: 期望芯片数从 0 开始累加
            for p in paths:
                attached_ok = False
                last_fail = {"path": p, "error": "attach not attempted"}
                before_visible = await action_guard.dom_attachment_count(
                    ws, _ws_eval, p)
                # 1) CDP 拖拽优先: 不开原生文件对话框/不抢焦点(2026-12-20 实测)
                if await _agent_attachment_via_cdp(ws, p, before_visible, rect_js):
                    want = base + len(results) + 1
                    got = 0
                    for _ in range(8):
                        await asyncio.sleep(0.4)
                        got = await self._chip_count(ws)
                        if got >= want:
                            break
                    if got >= want:
                        results.append({"path": p, "name": Path(p).name,
                                        "via": "cdp_drag"})
                        attached_ok = True
                    else:
                        last_fail = {"path": p,
                                     "error": "CDP 拖拽后芯片数未增加(期望 %d, 实际 %d)"
                                              % (want, got)}
                if attached_ok:
                    await asyncio.sleep(0.4)
                    continue
                # 2) 原生对话框兜底: 仅当用户本来就在使用 Trae
                if not action_guard.foreground_is_image(("trae",)):
                    return {"ok": False, "attached": results,
                            "failed": [{"path": p,
                                        "error": "CDP 拖拽附件未回显; 目标不在前台，已拒绝抢焦点开原生对话框"}]}
                # 打开「+ → 上传附件」。两个实测坑:
                # ① 上一轮的原生对话框关闭后菜单可能还开着, 再点触发器会把菜单收起;
                # ② 对话框刚关闭时窗口正在重新拿焦点, 紧接着的那次点击会被吃掉。
                # 所以: 先看菜单项在不在 → 不在再点触发器 → 失败则等一下重试。
                clicked = False
                for attempt in range(3):
                    if await _ws_click_text(ws, "上传附件", timeout=0.6):
                        clicked = True
                        break
                    if not await _ws_eval(ws, "document.hasFocus()"):
                        self.driver._restore_window(activate=True)
                        await asyncio.sleep(0.5)
                    # 入口按 aria-label 精确定位; 「上传附件」用任意标签匹配
                    # (旧 _ws_click_leaf 扫不到该叶子, 菜单开着也报 not found)
                    if not await _ws_click_selector(
                            ws, 'button[aria-label="添加文件及更多"]', timeout=2):
                        return {"ok": False, "attached": results,
                                "failed": [{"path": p,
                                            "error": "attach trigger not found"}]}
                    await asyncio.sleep(0.7)
                    if await _ws_click_text(ws, "上传附件", timeout=1.5):
                        clicked = True
                        break
                    await asyncio.sleep(0.8)
                if not clicked:
                    return {"ok": False, "attached": results,
                            "failed": [{"path": p, "error": "上传附件 not found"}]}
                r = _attach_native([p], self.image)
                if not r.get("ok"):
                    return {"ok": False, "attached": results,
                            "failed": r.get("failed") or [{"path": p, "error": r}]}
                # 等芯片真正出现在输入框(对话框关闭 ≠ 上传成功)
                want = base + len(results) + 1
                got = 0
                for _ in range(16):
                    await asyncio.sleep(0.5)
                    got = await self._chip_count(ws)
                    if got >= want:
                        break
                if got < want:
                    return {"ok": False, "attached": results,
                            "failed": [{"path": p,
                                        "error": "附件没有出现在输入框(芯片数 %d)" % got}]}
                results.extend(r.get("attached") or [])
                await asyncio.sleep(0.6)  # 让窗口从对话框切换回来稳定一下
        return {"ok": True, "attached": results, "failed": []}

    @staticmethod
    def chips_left() -> int:
        """输入框里残留的附件芯片数(发送后应为 0)。"""
        import websockets

        async def _go():
            url = __import__("trae_driver")._page_url()
            async with websockets.connect(await url, open_timeout=10,
                                          max_size=10 * 1024 * 1024) as ws:
                return await TraeAdapter._chip_count(ws)

        try:
            return int(asyncio.run(_go()))
        except Exception:
            return -1

    def checkin(self):
        return self.driver.checkin()

    def quota(self):
        try:
            return self.driver.credits_status()
        except Exception as e:
            return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- Doubao
class DoubaoAdapter(AgentAdapter):
    name = "doubao"
    label = "豆包"
    image = "Doubao.exe"
    # 豆包的「推理强度」是产品面板上的独立菜单, BotCabin 早就能切能回读
    TIER_READ = True
    TIER_CONTROLS = {"context": False, "thinking": True, "max": False}

    def __init__(self):
        import doubao_driver
        self.driver = doubao_driver

    def _reasoning(self):
        return {"mode": "independent",
                "levels": ["low", "medium", "high", "ultra", "max"],
                "note": "独立五档：低/中/高/极高/最高"}

    def _attachments(self):
        return {"supported": True, "kinds": ["file", "image", "folder"],
                "method": "cdp_drag+native_dialog_fallback",
                "note": "CDP 拖拽免焦点优先; 仅目标已在前台时才用原生对话框兜底"}

    def _skills(self):
        # 2026-12-12 实采「更多技能」面板: 快捷功能 4 + 技能 35(菜单标 38,
        # 滚动采集到 36, 去重后 35) + 常用 PDF 在技能组内
        return _skills_block(self.name, "slash_picker",
                             note="真实按键键入 /技能名 → 点建议行插入标签 → 任务正文即参数")

    def _mcp(self):
        return {"supported": False, "method": "插件体系未标 MCP", "servers": []}

    def _modes(self):
        # 2026-12-19: 支持「对话 / 工作」两种页面模式。
        # 「对话」适合简单问答(无模型芯片/技能/附件/思考档)；
        # 「工作」适合文件/代码/技能/模型选择等复杂任务。
        return ["对话", "工作"]

    _MODE_ALIASES = {
        "chat": "对话", "对话": "对话", "simple": "对话", "简单": "对话",
        "work": "工作", "工作": "工作", "complex": "工作", "复杂": "工作",
    }
    _COMPLEX_MARKERS = re.compile(
        r"文件|目录|文件夹|桌面|保存|写入|创建|修改|删除|代码|脚本|程序|项目|"
        r"仓库|测试|运行|执行|命令|终端|附件|上传|技能|表格|excel|word|ppt|"
        r"pdf|文档|报告|分析|对比|多步|步骤|然后|依次|批量|整理|归档|网页|"
        r"浏览器|搜索|联网|工具", re.I)
    # “不要调用工具/不用联网”是简单任务的约束，不应把 工具/联网 当成复杂信号
    _NEGATED_MARKER_RE = re.compile(
        r"(?:不要|不用|别|禁止|请勿|勿|不能|无需|不需要|无须)\s*"
        r"(?:调用|使用|借助|通过|打开|查)?\s*(?:任何)?\s*"
        r"(?:外部)?(?:工具|函数|脚本|程序|命令|终端|联网|网络|搜索|浏览器|网页)"
        r"(?:调用|操作)?", re.I)

    @classmethod
    def recommend_mode(cls, text: str, *, attachments=None, skill=None,
                       effort=None, model=None, tiers=None) -> str:
        """按任务特征推荐豆包模式：简单文本 → 对话；复杂/带资产 → 工作。"""
        if attachments or skill or effort or model or tiers:
            return "工作"
        t = str(text or "").strip()
        scan = cls._NEGATED_MARKER_RE.sub("", t).strip()
        if len(scan) <= 90 and not cls._COMPLEX_MARKERS.search(scan):
            return "对话"
        return "工作"

    def _permissions(self):
        return ["按需确认"]

    def _checkin_supported(self):
        return True

    def capabilities(self):
        c = super().capabilities()
        # 2026-12-12 新版 UI 复核(截图为准): 生成期间工作页 composer 右下只有
        # 麦克风，没有停止控件；对话页有那个圆钮，但任务跑在工作页。所以
        # **任务执行页上没有可用的停止入口**，如实标 false。
        c["stop"] = False
        c["stop_reason"] = ("新版豆包「工作」页生成期间无停止控件(右下角是麦克风);"
                            "「对话」页的圆钮只在聊天页可用")
        return c

    def _quota_supported(self):
        return False

    def ensure(self):
        if self.driver.cdp_alive(timeout=2.0):
            return "cdp-ready"
        return self.driver.ensure_doubao()

    def _fg_keys(self):
        return ("doubao",)

    def _driver_page_mode(self):
        """读当前豆包页面真实模式；无探针的最小测试驱动返回 None 跳过校验。"""
        fn = getattr(self.driver, "page_mode", None)
        if callable(fn):
            try:
                return str(fn() or "unknown")
            except Exception:
                return "unknown"
        fn2 = getattr(self.driver, "_on_work_page", None)
        if callable(fn2):
            try:
                return "work" if fn2() else "dialogue"
            except Exception:
                return "unknown"
        return None

    def _send_text(self, text, timeout):
        return self.driver.send_and_collect(text, timeout=timeout)

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 180.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        self.ensure()
        raw_mode = str(mode or "").strip()
        norm_mode = ""
        if raw_mode.lower() in ("auto", "自动", "自适应"):
            norm_mode = self.recommend_mode(
                text, attachments=attachments, skill=skill, effort=effort,
                model=model, tiers=tiers)
        elif raw_mode:
            norm_mode = self._MODE_ALIASES.get(raw_mode.lower(), raw_mode)
            if norm_mode not in ("对话", "工作"):
                raise CapabilityUnsupported(self.name, "mode",
                                            "不支持的豆包模式: %s" % raw_mode[:40])
        if follow_up:
            # 豆包续聊: 保留任务当前页面模式，不强制切工作页/不新建任务
            return clean_reply(self._send_follow_up(text, timeout,
                                                    mode=norm_mode or None), text)
        if not norm_mode:
            norm_mode = "工作"  # 兼容既有默认工作页行为
        if norm_mode == "对话":
            if attachments or skill or effort or tiers or model is not None:
                raise CapabilityUnsupported(
                    self.name, "mode",
                    "豆包「对话」模式不支持附件/技能/思考强度/模型选择，请改用「工作」模式")
            last_page = None
            for _attempt in range(3):
                try:
                    self.set_mode("对话")
                except Exception:
                    pass
                chat_new = getattr(self.driver, "new_chat_dialogue", None)
                if chat_new:
                    try:
                        chat_new()
                    except Exception:
                        pass
                time.sleep(0.8)
                last_page = self._driver_page_mode()
                if last_page in (None, "dialogue"):
                    break
                time.sleep(0.6)
            if last_page not in (None, "dialogue"):
                raise RuntimeError(
                    "豆包对话页切换未生效(当前页面=%s)，已拒绝发送" % last_page)
            return clean_reply(self.driver.send_and_collect(
                text, timeout=timeout, keep_mode="对话"), text)
        if raw_mode:
            try:
                self.set_mode("工作")
            except Exception:
                pass
        # 新任务从空对话开始(2026-12-12 之前所有任务都接在同一个对话里,
        # 上下文越滚越大; 入口不可用时沿用当前对话, 不阻断)
        last_work_page = None
        for _attempt in range(3):
            try:
                self.new_chat()
            except CapabilityUnsupported:
                pass
            time.sleep(0.8)
            last_work_page = self._driver_page_mode()
            if last_work_page in (None, "work"):
                break
            time.sleep(0.6)
        if last_work_page == "dialogue":
            raise RuntimeError("豆包工作页切换未生效(当前仍为对话页)，已拒绝发送")
        # 普通任务默认低价档(注册表 tiers.simple[0]); 显式 model 优先。
        # 豆包的新对话不会沿用上一轮的模型芯片, 所以必须在进了新对话之后切。
        model = model or registry_default_model(self.name)
        if model:
            self.select_model(model)
        if effort:
            eff = model_catalog.resolve_effort(self.name, model, effort) or effort
            self.select_effort(eff)
        self.apply_task_tiers(model, tiers)
        if attachments:
            r = self.attach(attachments)
            if not r.get("ok"):
                raise RuntimeError("附件上传失败: %s" % (r.get("failed") or r))
            time.sleep(self._attach_wait())
        if skill:
            # 2026-12-12 修正: 旧写法把 "/PDF xxx" 当纯文本塞进去, 不弹建议行也
            # 不插技能标签, 是假调用。真调用由 driver 用真实按键走斜杠菜单。
            return clean_reply(self.driver.send_and_collect(
                text, timeout=timeout, skill=skill), text)
        return clean_reply(self.driver.send_and_collect(text, timeout=timeout), text)

    def _send_follow_up(self, text: str, timeout: float,
                        mode: str | None = None) -> str:
        """在当前对话里续发(豆包的输入框就在同一对话底部)。"""
        fn = getattr(self.driver, "send_and_collect_follow_up", None)
        if fn:
            try:
                return fn(text, timeout=timeout, mode=mode)
            except TypeError:
                return fn(text, timeout=timeout)
        return self.driver.send_and_collect(text, timeout=timeout)

    def new_chat(self) -> bool:
        return self.driver.new_chat()

    def select_effort(self, level: str) -> str:
        # 豆包是唯一有**独立**推理档的执行体(低/中/高/极高/最高), 走模型面板
        # 底部的「推理强度」二级菜单, 与模型选择互不干扰。
        return self.driver.select_effort(level)

    def attach(self, paths):
        return asyncio.run(self._attach_async(paths))

    async def _attach_async(self, paths):
        import websockets
        url = self.driver._chat_url()
        rect_js = r"""
          (() => {
            const eds = [...document.querySelectorAll('.tiptap.ProseMirror, div[contenteditable="true"]')]
              .filter(e => e.offsetParent !== null);
            if (!eds.length) return null;
            eds.sort((a, b) => {
              const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
              return rb.width * rb.height - ra.width * ra.height;
            });
            const r = eds[0].getBoundingClientRect();
            return JSON.stringify({x: Math.round(r.x + r.width / 2),
                                   y: Math.round(r.y + r.height / 2)});
          })()
        """
        results = []
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            for p in paths:
                before_visible = await action_guard.dom_attachment_count(
                    ws, _ws_eval, p)
                # 1) CDP 拖拽优先: 不开原生文件对话框、不抢焦点(2026-12-19 实测)
                if await _agent_attachment_via_cdp(ws, p, before_visible, rect_js):
                    results.append({"path": p, "name": Path(p).name,
                                    "via": "cdp_drag"})
                    await asyncio.sleep(0.8)
                    continue
                # 2) 原生对话框兜底: 仅当用户本来就在使用豆包
                if not action_guard.foreground_is_image(self._fg_keys()):
                    return {"ok": False, "attached": results,
                            "failed": [{"path": p,
                                        "error": "CDP 拖拽附件未回显; 目标不在前台，已拒绝抢焦点开原生对话框"}]}
                await _ws_key(ws, "Escape", "Escape", 27, times=2)
                await asyncio.sleep(0.3)
                attached_ok = False
                last_fail = {"path": p, "error": "attach not attempted"}
                for attempt in range(3):
                    if attempt > 0:
                        try:
                            self.driver.ensure_doubao()
                        except Exception:
                            pass
                        await asyncio.sleep(0.5)
                    ok = await _ws_click_selector(ws, '[data-testid="upload_file_button"]', 4)
                    if not ok:
                        last_fail = {"path": p, "error": "upload button not found"}
                        continue
                    await asyncio.sleep(0.8)
                    if not await _ws_click_leaf(ws, "上传文件或图片", timeout=3):
                        last_fail = {"path": p, "error": "上传文件或图片 not found"}
                        continue
                    r = _attach_native([p], self.image)
                    if r.get("ok"):
                        seen = await action_guard.wait_attachment_visible(
                            ws, _ws_eval, p, before=before_visible,
                            timeout=5.0, interval=0.5)
                        if seen:
                            attached_ok = True
                            results.extend(r.get("attached") or [])
                            break
                        last_fail = {"path": p,
                                     "error": "附件没有出现在输入框(回显校验失败)"}
                        await asyncio.sleep(0.8)
                        continue
                    failures = r.get("failed") or [{"path": p, "error": r}]
                    last_fail = failures[0] if isinstance(failures, list) and failures else last_fail
                    await asyncio.sleep(1.0)
                if not attached_ok:
                    return {"ok": False, "attached": results,
                            "failed": [last_fail]}
                await asyncio.sleep(1.0)
        return {"ok": True, "attached": results, "failed": []}

    def set_mode(self, mode: str) -> str:
        fn = getattr(self.driver, "set_mode", None)
        if fn:
            return fn(mode)
        return asyncio.run(self._set_mode_async(mode))

    async def _set_mode_async(self, mode):
        """切「工作 / 对话」。2026-12-12 新版 UI: 首屏一个 对话|工作 分段控件。

        判据用**功能信号**: 工作页 composer 右下有模型芯片, 对话页没有。
        """
        import websockets
        expected_chip = mode == "工作"
        for attempt in range(2):
            async with websockets.connect(self.driver._chat_url(),
                                          open_timeout=10,
                                          max_size=20 * 1024 * 1024) as ws:
                raw = await _ws_eval(ws, """
                  (() => {
                    const NAME = %s;
                    const vis = e => { const r = e.getBoundingClientRect();
                      return r.width > 8 && r.height > 8; };
                    const all = [...document.querySelectorAll('button,[role=radio],[role=tab],div,span')]
                      .filter(e => vis(e) && (e.innerText || '').trim() === NAME);
                    if (!all.length) return null;
                    all.sort((a, b) => {
                      const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                      return ra.width * ra.height - rb.width * rb.height; });
                    const e = all[0]; const r = e.getBoundingClientRect();
                    return JSON.stringify({x: Math.round(r.x + r.width / 2),
                                           y: Math.round(r.y + r.height / 2)});
                  })()
                """ % json.dumps(mode))
                if not raw:
                    # 控件找不到时先看页面特征: 已经是对应页面就算 already
                    chip_now = str(await _ws_eval(
                        ws, self.driver._CHIP_TEXT_SHORT_JS) or "")
                    if bool(chip_now.strip()) == expected_chip:
                        return "already:" + mode
                    raise CapabilityUnsupported(self.name, "mode",
                                                "找不到豆包「%s」模式入口" % mode)
                p = json.loads(raw)
                await _ws_click(ws, p["x"], p["y"])
            await asyncio.sleep(1.8)
            chip = ""
            async with websockets.connect(self.driver._chat_url(),
                                          open_timeout=10,
                                          max_size=20 * 1024 * 1024) as ws:
                chip = str(await _ws_eval(ws, self.driver._CHIP_TEXT_SHORT_JS) or "")
            if bool(chip.strip()) == expected_chip:
                return "verified:" + mode
        raise RuntimeError("豆包模式切换未生效(仍不满足 %s 的页面特征)" % mode)

    def checkin(self):
        return self.driver.checkin()


# ---------------------------------------------------------------- 豆包工作
class DoubaoWorkAdapter(DoubaoAdapter):
    """豆包工作(DoubaoWork.exe, CDP 9229)；复用豆包驱动的 profile 门面。

    与豆包桌面版共享同一套模型面板/推理强度/技能 UI；通过
    doubaowork_driver 的 contextvar profile 隔离访问 9229 与
    doubaowork-chat/chat 页面，不复制发送/采集代码。
    """

    name = "doubaowork"
    label = "豆包工作"
    image = "DoubaoWork.exe"

    # 2027-01-01 实测: 豆包工作客户端没有豆包桌面版的「对话」页(侧栏只有
    # 新工作任务/创作/工作台/插件·技能/资料库/定时任务), 一律按「工作」页投递。
    _MODE_ALIASES = {
        "chat": "工作", "对话": "工作", "simple": "工作", "简单": "工作",
        "work": "工作", "工作": "工作", "complex": "工作", "复杂": "工作",
    }

    @classmethod
    def recommend_mode(cls, text, *, attachments=None, skill=None,
                       effort=None, model=None, tiers=None):
        return "工作"

    def _modes(self):
        return ["工作"]

    def __init__(self):
        import doubaowork_driver
        self.driver = doubaowork_driver

    def _fg_keys(self):
        return ("doubaowork",)

    def _skills(self):
        # 豆包工作与豆包桌面版同一套技能面板(UI 实见「技能」入口)；目录复用豆包采集。
        return _skills_block(
            "doubao", "slash_picker",
            note="豆包工作与豆包桌面版同一套技能菜单；键入 / 过滤后选择")

    def _checkin_supported(self):
        return True

    def _quota_supported(self):
        return False


# ---------------------------------------------------------------- DeepSeek Harness
class DeepSeekHarnessAdapter(AgentAdapter):
    """DeepSeek Harness headless CLI 适配器（模型/推理档通过临时 --patch 覆盖）。

    模型与推理档来自 desktop profile 的 provider/models 与 agent-default-model；
    每个任务通过独立的 --patch 覆盖，不改用户 profile 文件。
    """

    name = "deepseek-harness"
    label = "DeepSeek Harness"
    image = ""
    TIER_READ = False
    TIER_CONTROLS = {"context": False, "thinking": False, "max": False}

    def __init__(self):
        import dsh_driver
        self.driver = dsh_driver

    def _reasoning(self):
        rows = []
        try:
            rows = self.driver.list_models()
        except Exception:
            rows = []
        found = set()
        for r in rows:
            try:
                effs = self.driver.effective_efforts(r)
            except Exception:
                effs = (r.get("efforts") or [])
            for e in effs:
                found.add(str(e).lower())
        levels = [x for x in ("off", "minimal", "low", "medium", "high", "xhigh", "max")
                  if x in found]
        if not levels:
            return {"mode": "none", "levels": [],
                    "note": "DSH profile 未声明可用的推理档；模型仍可选择"}
        return {
            "mode": "independent", "levels": levels,
            "note": "DSH 按模型声明的 reasoningEffort；随本次任务写入临时 --patch，不改 desktop profile",
        }

    def _attachments(self):
        return {"supported": False, "kinds": [], "method": "",
                "note": "DSH headless CLI 无附件参数；请在任务文本中给出本机路径"}

    def _skills(self):
        return {"supported": False, "count": 0, "method": "",
                "examples": [], "invoke": False,
                "note": "DSH headless CLI 未暴露技能菜单"}

    def _mcp(self):
        return {"supported": False, "method": "", "servers": [],
                "note": "DSH headless CLI 未接通 MCP 控制"}

    def _modes(self):
        return []

    def _permissions(self):
        return []

    def _tier_note(self):
        return "模型与推理档写入本次 headless 补丁（--patch），不改用户 DSH 配置"

    def ensure(self):
        if not self.driver._find_exe():
            raise RuntimeError("未找到 DeepSeek Harness 安装")
        return "cli-ready"

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 180.0, follow_up: bool = False,
             tiers: dict | None = None, cwd: str | Path | None = None) -> str:
        if attachments:
            raise CapabilityUnsupported(self.name, "attachments",
                                        "DSH headless CLI 无附件参数")
        if skill:
            raise CapabilityUnsupported(self.name, "skills",
                                        "DSH headless CLI 未暴露技能菜单")
        if mode:
            raise CapabilityUnsupported(self.name, "mode",
                                        "DSH headless CLI 无模式切换")
        if tiers:
            # 声明不支持的产品档位必须显式拒绝，绝不静默忽略
            try:
                self.apply_task_tiers(model, tiers)
            except RuntimeError as e:
                raise CapabilityUnsupported(self.name, "tiers", str(e))
        self.ensure()
        if follow_up:
            return clean_reply(self.driver.send_and_collect_follow_up(
                text, timeout=timeout, model=model, effort=effort, cwd=cwd), text)
        return clean_reply(self.driver.send_and_collect(
            text, timeout=timeout, model=model, effort=effort, cwd=cwd), text)


# ---------------------------------------------------------------- OpenCode
class OpenCodeAdapter(AgentAdapter):
    """OpenCode CLI 适配器（`run --format json --model provider/model[#variant]`）。

    模型目录与推理档来自用户本机 OpenCode 配置/CLI 动态发现；未指定模型时
    不传 --model，沿用 OpenCode 自身默认模型。
    """

    name = "opencode"
    label = "OpenCode"
    image = ""
    TIER_READ = False
    TIER_CONTROLS = {"context": False, "thinking": False, "max": False}

    def __init__(self):
        import opencode_driver
        self.driver = opencode_driver

    def _reasoning(self):
        found = set()
        for m in model_catalog.catalog_for(self.name):
            for e in (m.get("efforts") or []):
                found.add(str(e).lower())
        levels = [x for x in ("off", "none", "minimal", "low", "medium",
                              "high", "xhigh", "max") if x in found]
        if not levels:
            return {"mode": "none", "levels": [],
                    "note": "OpenCode CLI 无推理强度档位参数；用模型选择切换能力"}
        return {"mode": "independent", "levels": levels,
                "note": "OpenCode 通过 --model provider/model#variant 传推理档；逐模型可用档见模型详情"}

    def _attachments(self):
        return {"supported": False, "kinds": [], "method": "",
                "note": "当前适配层尚未转发 --file 附件"}

    def _skills(self):
        # OpenCode 原生技能（SKILL.md / skills 配置）；只读发现，执行由 OpenCode 宿主完成
        try:
            import opencode_compat
            return opencode_compat.skills_for_capability()
        except Exception:
            return {"supported": True, "count": 0, "method": "prompt_mention",
                    "examples": [], "invoke": True, "items": [],
                    "note": "OpenCode 技能发现暂不可用；在提示词中使用 @skill-id 仍由 OpenCode 解析"}

    def _mcp(self):
        # MCP 由 OpenCode 原生配置加载（v1 mcp / v2 mcp.servers）；BotCabin 只读展示
        try:
            import opencode_compat
            return opencode_compat.mcp_for_capability()
        except Exception:
            return {"supported": True, "method": "opencode_config", "servers": [],
                    "invoke": True,
                    "note": "MCP 服务器由 OpenCode 自身配置加载；BotCabin 只读展示名称与状态"}

    def _modes(self):
        return []

    def _permissions(self):
        return []

    def _tier_note(self):
        return "模型通过 --model 传入；无上下文/推理强度产品档位"

    def ensure(self):
        if not self.driver._oc_exe():
            raise RuntimeError("未找到可执行文件 opencode CLI(https://opencode.ai 安装)")
        return "cli-ready"

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 180.0, follow_up: bool = False,
             tiers: dict | None = None, cwd: str | Path | None = None) -> str:
        if attachments:
            raise CapabilityUnsupported(self.name, "attachments",
                                        "当前适配层尚未转发 --file 附件")
        if mode:
            raise CapabilityUnsupported(self.name, "mode",
                                        "OpenCode CLI 无模式切换")
        if skill:
            # OpenCode 原生技能通过提示词 @skill-id 显式加载（模型也会按描述自动调用）
            sk = str(skill).strip().lstrip("@")
            if sk:
                text = "@%s %s" % (sk, text or "")
                text = text.strip()
        if tiers:
            try:
                self.apply_task_tiers(model, tiers)
            except RuntimeError as e:
                raise CapabilityUnsupported(self.name, "tiers", str(e))
        self.ensure()
        catalog_ids = {m["id"] for m in model_catalog.catalog_for(self.name)}
        base_model = model
        eff_req = str(effort or "").strip().lower() or None
        if base_model and "#" in base_model:
            base_part, var_part = base_model.split("#", 1)
            base_model = base_part
            var_part = var_part.strip().lower()
            if eff_req and eff_req != var_part:
                raise CapabilityUnsupported(
                    self.name, "reasoning",
                    "模型串里的 variant 与推理档不一致: %s vs %s"
                    % (var_part, eff_req))
            eff_req = eff_req or var_part
        if base_model and base_model not in catalog_ids:
            raise CapabilityUnsupported(
                self.name, "model",
                "OpenCode 模型不在目录中: %s（新增模型请先补模型目录/校验）"
                % base_model)
        send_model = base_model
        if eff_req:
            base_model = base_model or self.driver._default_model()
            if not base_model:
                raise CapabilityUnsupported(
                    self.name, "reasoning",
                    "OpenCode 选择推理档前需要先指定模型")
            if base_model not in catalog_ids:
                raise CapabilityUnsupported(
                    self.name, "model",
                    "OpenCode 默认模型不在目录中: %s" % base_model)
            allowed = model_catalog.efforts_for(self.name, base_model)
            if not allowed:
                raise CapabilityUnsupported(
                    self.name, "reasoning",
                    "模型 %s 没有可用的推理档（variant）" % base_model)
            if eff_req not in allowed:
                raise CapabilityUnsupported(
                    self.name, "reasoning",
                    "模型 %s 不支持推理档 %s（可选：%s）"
                    % (base_model, eff_req, "/".join(allowed)))
            send_model = "%s#%s" % (base_model, eff_req)
        # 空模型显式复位，避免上一轮 select_model 的全局值串到自动任务；
        # 跟进未指定模型时保留上一轮模型（会话延续），不误复位到默认档。
        if send_model or not follow_up:
            try:
                self.driver.select_model(send_model or "")
            except Exception:
                pass
        if follow_up:
            return clean_reply(self.driver.send_and_collect_follow_up(
                text, timeout=timeout, model=send_model, cwd=cwd), text)
        return clean_reply(self.driver.send_and_collect(
            text, timeout=timeout, model=send_model, cwd=cwd), text)


# ---------------------------------------------------------------- QwenWork
class QwenWorkAdapter(AgentAdapter):
    """QwenWorkCN 已登录客户端 GUI 适配（窗口坐标 + 剪贴板）。

    已实测：文本任务发送/回复、任务完成态、GUI 任务列表。
    附件/技能/模型选择/积分还在同一窗口上继续补。
    """
    name = "qwenwork"
    label = "QwenWork"
    image = "QwenWorkCN.exe"
    TIER_READ = True
    TIER_CONTROLS = {"context": False, "thinking": True, "max": False}

    def __init__(self):
        import qwenwork_gui_driver
        self.driver = qwenwork_gui_driver

    def _reasoning(self):
        return {"mode": "independent",
                "levels": ["low", "auto", "high"],
                "note": "QwenWork 2.7.1 实测：指定模型悬浮出思考强度 低/自动/高；"
                        "标准/高级/Ling-3.1-Flash 无思考强度控件"}

    def _attachments(self):
        return {"supported": True, "kinds": ["file", "folder"],
                "method": "GUI + 选择文件/文件夹 (native dialog)"}

    def _skills(self):
        # 2026-12-12 实采 GUI「+ → 技能」菜单(可用技能 7)
        return _skills_block(self.name, "GUI + → 技能 (OCR 按名定位行)",
                             note="+ → 技能 → 按名定位行点击(OCR) → 发送前核对芯片、"
                                  "发送后核对消息标签；任务正文即参数。"
                                  "需要内置 Pillow 截图与系统 OCR 中文语言包")

    def _mcp(self):
        return {"supported": True,
                "method": "GUI 连接器 (STDIO/SSE/Streamable HTTP/API Key)",
                "servers": [], "invoke": True, "add": True,
                "note": "已实测添加 BotCabin(stdio) 并调用 agent_list；测试后已删除该连接器，客户端恢复干净"}

    def _modes(self):
        return []

    def _permissions(self):
        return ["自动批准"]

    def _blocked(self):
        # 未打开客户端是正常的「已安装未打开」状态(可自动拉起), 不是能力阻塞;
        # 只有窗口存在但状态异常才报告, 避免下拉/能力表显示驱动原文错误。
        try:
            if not self.driver.window_alive():
                return None
            self.driver.status()
            return None
        except Exception as e:
            return {"code": "client_unavailable", "reason": str(e)[:160]}

    def ensure(self):
        return self.driver.ensure_qwenwork()

    # 目录是唯一来源(scripts/model_catalog.QWENWORK_MODELS: 上下文/模态取厂商口径);
    # 这里的三元组沿用旧习惯(模型名, 显示名, 界面上的计费档文案)
    _GUI_MODELS = [(m["id"], m["display"], m["credits"])
                   for m in model_catalog.QWENWORK_MODELS]

    def capabilities(self):
        c = super().capabilities()
        c["models"] = [m[0] for m in self._GUI_MODELS]
        c["model_selection"] = True
        # 上下文/最大输出/模态来自目录(厂商口径); 计费档文案与推理档沿用 GUI 实测
        by_id = {m["id"]: m for m in c["models_detail"]}
        c["models_detail"] = []
        for mid, disp, credits in self._GUI_MODELS:
            d = dict(by_id.get(mid) or {"id": mid})
            if not d.get("source_group"):
                d["source_group"], d["source_label"] = \
                    model_catalog.source_group_for(self.name, {"id": mid})
            levels = list(d.get("thinking_levels") or [])
            rmode = "independent" if levels else "none"
            d.update({
                "display": disp, "credits": credits, "free": mid == "标准",
                "note": "GUI 实测模型菜单；CDP 定位/回读芯片（2026-12-23 2.7.1 复核 16 项）",
                "reasoning": {
                    "mode": rmode, "levels": levels,
                    "labels": [self._EFFORT_LABELS.get(x, x) for x in levels],
                    "tiers": ["标准", "高级"],
                    "source": "GUI 模型菜单/思考强度子菜单 2026-12-23",
                    "product": {"levels": levels,
                                "source": d.get("thinking_source") or "",
                                "read": bool(d.get("thinking_read")),
                                "driven": bool(levels)}},
                "attachments": True, "skills": True, "mcp": True,
                "tool_calls": None,
                "capability_scope": "agent-level", "blocked": None})
            c["models_detail"].append(d)
        # 2026-12-12 实测(暗号两轮): 不新建任务、在当前任务底部的输入框续发,
        # 上一轮记住的暗号能答出来。此前标 false 的理由「每次派发都新建任务」
        # 只对普通任务成立, 跟进走 follow_up=True。
        c["follow_up"] = True
        return c

    def select_model(self, name: str) -> str:
        return self.driver.select_model(name)

    def _send_text(self, text: str, timeout: float) -> str:
        return self.driver.send_and_collect(text, timeout=timeout)

    def attach(self, paths):
        # 独立 attach 只挂到当前草稿；派发时由 send 统一处理
        try:
            self.driver._attach_files([str(Path(p).resolve()) for p in paths])
            return {"ok": True, "attached": [str(Path(p).resolve()) for p in paths],
                    "failed": []}
        except Exception as e:
            return {"ok": False, "attached": [],
                    "failed": [{"error": str(e)[:160]}]}

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 300.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        self.ensure()
        tl = None
        if tiers:
            if tiers.get("context_tier"):
                raise RuntimeError("qwenwork 不支持切上下文档位")
            if tiers.get("max_mode") is not None:
                raise RuntimeError("qwenwork 不支持 Max 开关")
            tl = str(tiers.get("thinking_level") or "").strip() or None
        if follow_up:
            # 不新建任务, 在当前任务的输入框里续发; 上一轮内容模型都看得到
            # 2026-12-23: model/thinking_level 透传到驱动, 续发可在底部 composer 切
            return self.driver.send_and_collect(
                text, timeout=timeout, follow_up=True,
                model=model, thinking_level=tl)
        # 普通任务默认用低价档: 「标准」是会员限免的自动档(见 registry tiers)
        explicit_model = model is not None
        model = model or registry_default_model(self.name)
        return self.driver.send_and_collect(
            text, timeout=timeout, attachments=attachments, model=model,
            skill=skill, strict_model=explicit_model, thinking_level=tl)

    def list_skills(self):
        # 目录条目为准; 驱动里没有对应菜单行的条目(GUI 坐标表)不对外暴露
        try:
            live = set(self.driver.list_skills())
        except Exception:
            live = None
        return [x for x in super().list_skills()
                if live is None or x.get("name") in live]

    def _quota_supported(self):
        return True

    def quota(self):
        return self.driver.quota()

    def list_mcp(self):
        return []


class QwenWorkCliAdapter(AgentAdapter):
    """QwenWork 自带 qoderclicn.exe（Qoder CLI CN）适配。"""
    name = "qwenwork-cli"
    label = "QwenWork CLI"
    image = ""

    def __init__(self):
        import qwenwork_driver
        self.driver = qwenwork_driver

    def _reasoning(self):
        return {"mode": "unknown", "levels": [],
                "note": "CLI 暴露 --reasoning-effort / --thinking(auto/adaptive/enabled/disabled)；逐模型档位待登录后枚举"}

    def _attachments(self):
        return {"supported": True, "kinds": ["file"],
                "method": "cli --attachment"}

    def _skills(self):
        return {"supported": True, "count": 8, "method": "cli_skills",
                "invoke": False,
                "note": "skills list 可用；调用需登录后实测",
                "examples": ["archify", "check", "health", "hunt", "learn",
                             "read", "think", "write"]}

    def _mcp(self):
        return {"supported": True, "method": "cli_mcp", "servers": [],
                "invoke": False, "note": "mcp list 可读；调用需登录后实测"}

    def _modes(self):
        return []

    def _permissions(self):
        return ["default", "accept_edits", "dont_ask", "auto"]

    def _blocked(self):
        try:
            st = self.driver.status()
        except Exception as e:
            return {"code": "cli_unavailable", "reason": str(e)[:160]}
        if not st.get("logged_in"):
            return {"code": "login_required",
                    "reason": "qoderclicn status = Not logged in；需一次设备授权"}
        return None

    def ensure(self):
        st = self.driver.status()
        if not st.get("logged_in"):
            raise CapabilityUnsupported(self.name, "login",
                                        "qoderclicn 未登录，请先 qoderclicn login")
        return "logged-in"

    def capabilities(self):
        c = super().capabilities()
        try:
            st = self.driver.status()
        except Exception as e:
            # 干净机器未安装 QwenWork: CLI 适配器仍要能返回能力表(标记不可用),
            # 不能因缺少 qoderclicn.exe 让整个 all_capabilities() 抛错(CI 实测)。
            st = {"logged_in": False, "error": str(e)[:160]}
        c["logged_in"] = bool(st.get("logged_in"))
        if st.get("logged_in"):
            try:
                ms = self.driver.list_models()
                c["models"] = [m["id"] for m in ms]
                c["model_selection"] = bool(ms)
                c["models_detail"] = [
                    # 上下文/模态: 目录里有同名模型就取厂商口径, 没有就保持未知
                    dict({"id": m["id"], "display": m["id"], "credits": "",
                          "free": False, "note": m.get("note", ""),
                          "source_group": "product_catalog",
                          "source_label": model_catalog.SOURCE_GROUPS["product_catalog"],
                          "reasoning": {"mode": "unknown", "levels": [],
                                        "labels": [], "tiers": [],
                                        "source": "cli --list-models (档位待枚举)"},
                          "attachments": True, "skills": True, "mcp": True,
                          "tool_calls": None,
                          "capability_scope": "agent-level",
                          "blocked": None},
                         **model_catalog.model_params(model_catalog.model_info(
                             "qwenwork", m["id"])))
                    for m in ms
                ]
                c.update(model_catalog.source_for_catalog(
                    self.name, c["models_detail"], "product_catalog"))
            except Exception as e:
                c["models"] = []
                c["models_detail"] = []
                c["models_error"] = str(e)[:160]
        else:
            c["models"] = []
            c["models_detail"] = []
        c["blocked"] = self._blocked()
        c["model_selection"] = False
        c["stop"] = False
        c["follow_up"] = False
        c["follow_up_reason"] = "CLI 适配层尚未保存/续接 session_id"
        return c

    def attach(self, paths):
        bad = [p for p in paths if not Path(p).is_file()]
        if bad:
            return {"ok": False, "attached": [],
                    "failed": [{"path": p, "error": "file not found"} for p in bad]}
        return {"ok": True, "attached": [str(Path(p).resolve()) for p in paths],
                "failed": []}

    def send(self, text: str, *, model: str | None = None,
             effort: str | None = None, attachments: list[str] | None = None,
             skill: str | None = None, mode: str | None = None,
             timeout: float = 300.0, follow_up: bool = False,
             tiers: dict | None = None) -> str:
        st = self.driver.status()
        if not st.get("logged_in"):
            raise CapabilityUnsupported(self.name, "login",
                                        "qoderclicn 未登录，请先 qoderclicn login")
        if skill:
            text = self._apply_skill(skill, text)
        return self.driver.send_and_collect(
            text, model=model, reasoning=effort,
            attachments=attachments, timeout=timeout)

    def list_skills(self):
        try:
            return self.driver.list_skills()
        except Exception:
            return []

    def list_mcp(self):
        try:
            return self.driver.list_mcp()
        except Exception:
            return []

    def checkin(self):
        raise CapabilityUnsupported(self.name, "checkin")

    def quota(self):
        raise CapabilityUnsupported(self.name, "quota")


# ---------------------------------------------------------------- registry
_ADAPTERS = {
    "workbuddy": WorkBuddyAdapter,
    "workbuddy-ai": WorkBuddyAIAdapter,
    "codebuddy": CodeBuddyAdapter,
    "trae": TraeAdapter,
    "doubao": DoubaoAdapter,
    "doubaowork": DoubaoWorkAdapter,
    "deepseek-harness": DeepSeekHarnessAdapter,
    "opencode": OpenCodeAdapter,
    "qwenwork": QwenWorkAdapter,
    "qwenwork-cli": QwenWorkCliAdapter,
}
_CACHE: dict[str, AgentAdapter] = {}


def get_adapter(agent: str) -> AgentAdapter:
    a = (agent or "").strip().lower()
    if a not in _ADAPTERS:
        raise CapabilityUnsupported(a or "unknown", "adapter",
                                    "未注册的执行体")
    if a not in _CACHE:
        _CACHE[a] = _ADAPTERS[a]()
    return _CACHE[a]


def all_capabilities() -> dict:
    out = {}
    for name in ("workbuddy", "workbuddy-ai", "codebuddy", "trae", "doubao",
                 "doubaowork", "qwenwork", "deepseek-harness", "opencode"):
        try:
            out[name] = get_adapter(name).capabilities()
        except Exception as e:
            out[name] = {"agent": name, "error": str(e)}
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(all_capabilities(), ensure_ascii=False, indent=2))
