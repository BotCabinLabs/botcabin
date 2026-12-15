# -*- coding: utf-8 -*-
"""agent_probe.py — 执行体在线验收探针（本地 UI/CLI，不发外网）。

与 tools/agent_capability_audit.py 的分工：
  audit  = 离线契约：capabilities/models_detail/registry 结构
  probe  = 在线实测：真正发任务、挂附件、调技能、选模型、读积分

默认只跑 status,text，用于日常快速回归；发布前跑 --full。

用法：
  python tools/agent_probe.py --quick
  python tools/agent_probe.py --agents workbuddy,doubao --stages status,text,attachment,skill
  python tools/agent_probe.py --agents all --full
  python tools/agent_probe.py --agents qwenwork --stages status,text,attachment,skill
  python tools/agent_probe.py --dry-run --full

报告写入 data/capability_runs/<时间>/probe.json + probe.md
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_adapter  # noqa: E402

try:  # 视觉旁证: 截图 + 系统 OCR; 缺 Pillow/OCR 时降级为“未校验”
    import agent_vision  # noqa: E402
except Exception:  # pragma: no cover - 取决于运行环境
    agent_vision = None

DEFAULT_AGENTS = ["workbuddy", "codebuddy", "trae", "doubao", "qwenwork"]
ALL_STAGES = ["status", "text", "attachment", "attachment2", "image",
              "skill",
              "code", "long", "followup", "stop", "models", "effort",
              "mode", "quota"]


def _vision(agent: str, run_dir: Path, tag: str, texts, timeout: float = 25.0) -> dict:
    """阶段视觉旁证: 截图 + OCR 检查 texts 是否出现在画面上。

    返回 {shot, ocr, hit, miss}; 截图/OCR 不可用时 ocr=None(必须按“未校验”读),
    绝不把“没看到”当成“没有”。

    硬超时: PrintWindow 在窗口忙碌/无响应时会一直阻塞(2026-12-12 实测卡死
    20 分钟), 所以整个截图+OCR 放到守护线程里跑, 超时就标未校验继续。
    """
    if agent_vision is None:
        return {"shot": None, "ocr": None, "hit": [], "miss": list(texts),
                "note": "agent_vision 不可用"}
    box = {}

    def _go():
        try:
            box["r"] = agent_vision.look(
                agent, list(texts), save_dir=str(run_dir / "shots"),
                tag="%s_%s.png" % (agent, tag))
        except Exception as e:
            box["e"] = "%s: %s" % (type(e).__name__, str(e)[:120])

    th = threading.Thread(target=_go, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        return {"shot": None, "ocr": None, "hit": [], "miss": list(texts),
                "note": "截图超时(%.0fs), 未校验" % timeout}
    if "e" in box:
        return {"shot": None, "ocr": None, "hit": [], "miss": list(texts),
                "note": box["e"]}
    r = box.get("r") or {"shot": None, "ocr": None, "hit": [], "miss": list(texts)}
    r["note"] = "" if r.get("ocr") else "截图或 OCR 不可用, 未校验"
    return r


def _load_cfg() -> dict:
    p = ROOT / "tests" / "fixtures" / "agent_probes.json"
    return json.loads(p.read_text(encoding="utf-8"))


def _norm_text(text: str) -> str:
    """统一模型常替换的 Unicode 连字符/全角符号，避免探针假阴性。"""
    s = text or ""
    for ch in ("\u2010", "\u2011", "\u2012", "\u2013", "\u2014",
               "\u2015", "\u2212", "\uff0d"):
        s = s.replace(ch, "-")
    s = s.replace("\uff1a", ":").replace("\uff0b", "+")
    return s


def _match(text: str, expect: str | None) -> bool:
    if not expect:
        return bool((text or "").strip())
    return re.search(expect, _norm_text(text), re.I | re.S) is not None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _dbg(msg: str) -> None:
    if os.environ.get("BOTCABIN_PROBE_DEBUG"):
        print("[probe] %s" % msg, flush=True)


def _run_status(ad, caps: dict, cfg: dict, timeout: float) -> dict:
    t0 = time.time()
    try:
        state = ad.ensure()
        return {"status": "pass" if not caps.get("blocked") else "blocked",
                "duration_s": round(time.time() - t0, 2),
                "detail": {"ensure": state, "blocked": caps.get("blocked")}}
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def _run_text(ad, agent: str, caps: dict, cfg: dict, run_dir: Path,
              timeout: float) -> dict:
    spec = cfg.get("text") or {}
    # 每次用随机算术，避免旧会话里恰好有 12 导致假阳性/旧尾巴误判
    a, b = secrets.randbelow(79) + 11, secrets.randbelow(79) + 11
    prompt = "只回答数字 %d+%d，不要解释" % (a, b)
    expect = r"\b%d\b" % (a + b)
    t0 = time.time()
    try:
        reply = ad.send(prompt, timeout=timeout)
        ok = _match(reply, expect)
        out = {"status": "pass" if ok else "fail",
               "duration_s": round(time.time() - t0, 2),
               "request": prompt, "expect": expect,
               "reply": (reply or "")[:1200],
               "error": "" if ok else "回复未匹配 %s" % expect}
        out["vision"] = _vision(agent, run_dir, "text", [str(a + b), prompt[:12]])
        return out
    except Exception as e:
        out = {"status": "fail", "duration_s": round(time.time() - t0, 2),
               "request": prompt, "expect": expect,
               "error": "%s: %s" % (type(e).__name__, e),
               "traceback": traceback.format_exc()[-2000:]}
        out["vision"] = _vision(agent, run_dir, "text_fail", [str(a + b)])
        return out


def _marker_hit(reply: str, marker: str) -> str:
    """附件标记命中级别: "full"=整串都在; "suffix"=只有唯一随机后缀在; ""=没有。

    2026-12-12 实测豆包读了附件却把 BC-DOUBAO-ACB571A7 简写成 ACB571A7: 8 位
    随机十六进制只可能来自附件, 说明"附件内容送达模型"这件事是成立的, 只是
    模型改写了输出。这种情况如实记 suffix, 不冒充整串命中。
    """
    if _match(reply, re.escape(marker)):
        return "full"
    tail = marker.rsplit("-", 1)[-1]
    if len(tail) >= 6 and re.search(re.escape(tail), _norm_text(reply or ""), re.I):
        return "suffix"
    return ""


def _write_canary(path: Path, marker: str) -> None:
    # 带上「验证码:」字样: 只放一串编码时, 有的模型会把它当标签+正文而只回后半段
    path.write_text("验证码: %s\n" % marker, encoding="utf-8")


def _run_attachment(ad, agent: str, caps: dict, cfg: dict, run_dir: Path,
                    timeout: float) -> dict:
    if not (caps.get("attachments") or {}).get("supported"):
        return {"status": "skip", "reason": "attachments.supported=false"}
    marker = "BC-%s-%s" % (agent.upper(), uuid.uuid4().hex[:8].upper())
    p = run_dir / "canaries" / ("attach_%s.txt" % agent)
    p.parent.mkdir(parents=True, exist_ok=True)
    _write_canary(p, marker)
    prompt = (cfg.get("attachment") or {}).get(
        "prompt", "只回答附件文件中的验证码，不要解释")
    t0 = time.time()
    try:
        reply = ad.send(prompt, attachments=[str(p.resolve())], timeout=timeout)
        hit = _marker_hit(reply, marker)
        ok = bool(hit)
        out = {"status": "pass" if ok else "fail",
               "duration_s": round(time.time() - t0, 2),
               "request": prompt, "attachment": str(p),
               "marker": marker, "match": hit or "none",
               "reply": (reply or "")[:1200],
               "error": "" if ok else "回复未包含附件标记"}
        out["vision"] = _vision(agent, run_dir, "attachment", [marker])
        return out
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "request": prompt, "attachment": str(p), "marker": marker,
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def _run_attachment2(ad, agent: str, caps: dict, cfg: dict, run_dir: Path,
                     timeout: float) -> dict:
    """双附件：两个文件各带唯一标记，回复必须同时包含两个。"""
    if not (caps.get("attachments") or {}).get("supported"):
        return {"status": "skip", "reason": "attachments.supported=false"}
    spec = (cfg.get("agents") or {}).get(agent) or {}
    if spec.get("attachment2") is False:
        return {"status": "skip",
                "reason": "双附件未稳定（单附件已 PASS），需人工复核"}
    m1 = "BC-%s-A-%s" % (agent.upper(), uuid.uuid4().hex[:6].upper())
    m2 = "BC-%s-B-%s" % (agent.upper(), uuid.uuid4().hex[:6].upper())
    d = run_dir / "canaries"
    d.mkdir(parents=True, exist_ok=True)
    p1, p2 = d / ("multi1_%s.txt" % agent), d / ("multi2_%s.txt" % agent)
    _write_canary(p1, m1)
    _write_canary(p2, m2)
    prompt = "只按 M1+M2 格式回答两个附件中的验证码，不要解释"
    t0 = time.time()
    try:
        reply = ad.send(prompt, attachments=[str(p1.resolve()), str(p2.resolve())],
                        timeout=timeout)
        h1, h2 = _marker_hit(reply, m1), _marker_hit(reply, m2)
        ok = bool(h1 and h2)
        match = "+".join(x or "none" for x in (h1, h2))
        return {"status": "pass" if ok else "fail",
                "duration_s": round(time.time() - t0, 2),
                "request": prompt, "attachments": [str(p1), str(p2)],
                "markers": [m1, m2], "match": match,
                "reply": (reply or "")[:1200],
                "error": "" if ok else "回复未同时包含两个附件标记"}
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "request": prompt, "attachments": [str(p1), str(p2)],
                "markers": [m1, m2],
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


# 技能「真调用」证据(2026-12-12): 发出的那条消息里带技能标签, 而不是把
# "/技能名" 当纯文本发出去。教训: Trae/豆包旧实现就是纯文本, 模型照常回答,
# 「非空回复」判据把它们误判成 PASS。
# 判据 = 最新一条用户消息(含本次提示词)里有该技能的标签。不用"总数增加"——
# CodeBuddy 的消息列表是窗口化的, 新消息进来旧消息被移除, 计数会不变。
# qwenwork 是纯 GUI(无 DOM): 没有可查的 DOM 标签, 由驱动发出后读消息文本里的
# 标签行(last_skill_evidence)给出 True/False; 读不到时如实标 unverified。
_SKILL_SEEN_JS = {
    "trae": """
      (() => {const n=%s,m=%s;
        const us=[...document.querySelectorAll('.turn__user-message')];
        const u=us[us.length-1];if(!u)return false;
        if(m&&!(u.innerText||'').includes(m))return false;
        return [...u.querySelectorAll('[data-skill-mention]')]
          .some(e=>(e.textContent||'').trim()===n);})()
    """,
    "doubao": """
      (() => {const n=%s,m=%s;
        const ms=[...document.querySelectorAll('.md-box-root')]
          .filter(e=>!m||(e.innerText||'').includes(m));
        const u=ms[ms.length-1];if(!u)return false;
        return [...u.querySelectorAll('button')]
          .some(b=>(b.innerText||'').trim()===n);})()
    """,
    "workbuddy": """
      (() => {const n=%s,m=%s;
        const tags=[...document.querySelectorAll('[class*="_skillTag"]')]
          .filter(e=>(e.textContent||'').trim()===n);
        const tag=tags[tags.length-1];if(!tag)return false;
        if(!m)return true;let b=tag;
        for(let i=0;i<7&&b.parentElement;i++){b=b.parentElement;
          if((b.innerText||'').includes(m))return true;}
        return false;})()
    """,
    "codebuddy": """
      (() => {const n='/'+%s,m=%s;const d0=window.frames[0].document;
        const us=[...d0.querySelectorAll('[class*="message-timeline-module_userMessageText"]')];
        const u=us[us.length-1];if(!u)return false;
        if(m&&!(u.innerText||'').includes(m))return false;
        return [...u.querySelectorAll('[class*="reference-tag-module_tag"]')]
          .some(e=>(e.textContent||'').trim()===n);})()
    """,
}


def _skill_chip_seen(agent: str, name: str, marker: str):
    """最新一条用户消息里是否有该技能的标签; 没有检查器的执行体返回 None。"""
    if agent == "qwenwork":
        # 纯 GUI(无 DOM): 驱动发出后从消息文本里读「提示词上一行的标签名」
        try:
            import qwenwork_gui_driver
            tag = qwenwork_gui_driver.last_skill_evidence().get("post")
            return None if tag is None else (tag.strip().lstrip("/") == name)
        except Exception as e:
            _dbg("skill chip check(qwenwork) failed: %s" % str(e)[:80])
            return None
    js_tpl = _SKILL_SEEN_JS.get(agent)
    if not js_tpl:
        return None
    expr = js_tpl % (json.dumps(name, ensure_ascii=False),
                     json.dumps(marker or "", ensure_ascii=False))

    async def _go():
        import websockets
        from agent_adapter import _ws_eval
        if agent == "trae":
            import trae_driver
            url = await trae_driver._page_url()
        elif agent == "workbuddy":
            import cdp_driver
            url = await cdp_driver._page()
        elif agent == "doubao":
            import doubao_driver
            url = doubao_driver._chat_url()
        else:
            import codebuddy_driver
            t = await codebuddy_driver._find_chat_target()
            url = (t or {}).get("webSocketDebuggerUrl")
        if not url:
            return None
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            v = await _ws_eval(ws, expr)
            return bool(v) if isinstance(v, bool) else None

    try:
        return asyncio.run(_go())
    except Exception as e:
        _dbg("skill chip check(%s) failed: %s" % (agent, str(e)[:80]))
        return None


def _run_image(ad, agent: str, caps: dict, run_dir: Path,
               timeout: float) -> dict:
    """图片附件: 画一个数字 7 的 PNG, 要求只回答数字。

    模型 `vision: true` 不算数 —— 必须是**客户端附件入口**真把图送到模型。
    2026-12-13 实测: WB/CB 通过; Trae 图片没出现在输入框, 不声明。
    """
    kinds = (caps.get("attachments") or {}).get("kinds") or []
    if "image" not in kinds:
        return {"status": "skip", "reason": "attachments.kinds 不含 image"}
    d = run_dir / "canaries"
    d.mkdir(parents=True, exist_ok=True)
    png = d / ("vision_%s.png" % agent)
    try:
        from PIL import Image, ImageDraw
        im = Image.new("RGB", (480, 240), "white")
        d0 = ImageDraw.Draw(im)
        d0.line([(150, 40), (340, 40)], fill="black", width=28)
        d0.line([(340, 40), (225, 205)], fill="black", width=28)
        im.save(png)
    except Exception as e:
        return {"status": "fail", "error": "生成图片失败: %s" % str(e)[:120]}
    prompt = "图片里画的是什么数字？只回答数字，不要解释"
    t0 = time.time()
    try:
        reply = ad.send(prompt, attachments=[str(png.resolve())],
                        timeout=timeout)
        ok = "7" in _norm_text(reply or "")
        return {"status": "pass" if ok else "fail",
                "duration_s": round(time.time() - t0, 2),
                "request": prompt, "attachment": str(png),
                "reply": (reply or "")[:400],
                "error": "" if ok else "回复里没有读对数字 7"}
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "request": prompt, "attachment": str(png),
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def _run_skill(ad, agent: str, caps: dict, cfg: dict, run_dir: Path,
               timeout: float) -> dict:
    skills = caps.get("skills") or {}
    if not skills.get("supported"):
        return {"status": "skip", "reason": "skills.supported=false"}
    if not skills.get("invoke"):
        return {"status": "skip", "reason": "skills.invoke=false（仅菜单可见）"}
    spec = ((cfg.get("agents") or {}).get(agent) or {}).get("skill")
    if not spec:
        return {"status": "skip", "reason": "未配置该执行体的技能探针"}
    name = spec.get("name")
    if not name:
        return {"status": "skip", "reason": "技能名为空"}
    prompt = spec.get("prompt") or (cfg.get("skill") or {}).get(
        "prompt", "只回答 SKILL-OK，不要解释")
    mode = spec.get("mode", "smoke")
    expect = spec.get("expect") or (cfg.get("skill") or {}).get("expect")
    t0 = time.time()
    skill_name = name.strip().lstrip("/")
    try:
        reply = ad.send(prompt, skill=name, timeout=timeout)
        seen = _skill_chip_seen(agent, skill_name, prompt.strip()[:12])
        chip = "unverified" if seen is None else ("tagged" if seen else "missing")
        if mode == "exact":
            ok = _match(reply, expect or "SKILL-OK")
        else:
            ok = bool((reply or "").strip())
        err = "" if ok else "技能调用后回复为空/未匹配"
        if chip == "missing":
            ok = False
            err = ("最新一条消息里没有「%s」的技能标签: 技能未被真正选中, "
                   "大概率是当纯文本发出去了" % skill_name) if not err else err
        return {"status": "pass" if ok else "fail",
                "duration_s": round(time.time() - t0, 2),
                "skill": name, "mode": mode, "request": prompt,
                "expect": expect if mode == "exact" else "(非空回复)",
                "chip": chip,
                "reply": (reply or "")[:1200],
                "vision": _vision(agent, run_dir, "skill", [skill_name]),
                "error": err}
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "skill": name, "mode": mode, "request": prompt,
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def _run_code(ad, agent: str, caps: dict, run_dir: Path, timeout: float) -> dict:
    """代码保真: 要求输出带缩进的 Python 代码, 校验缩进与关键行没被采集吃掉。

    2026-12-10 实测: WB/Trae 的采集会丢缩进(行首空格被 innerText 规整掉),
    代码块拿到手不可直接运行。这里给出 4 空格缩进的小函数, 要求回复里保留
    缩进(至少 2 行行首空格完整)且同时含 return 语句。
    """
    prompt = ("用 Python 写一个函数 merge_intervals(intervals)，合并重叠或相邻"
              "（start <= last_end + 1）的区间，返回列表。只输出一个 ```python "
              "代码块，不要解释。缩进用 4 个空格。")
    t0 = time.time()
    try:
        reply = ad.send(prompt, timeout=timeout)
        text = reply or ""
        body = text
        m = re.search(r"```(?:python)?\s*(.+?)```", text, re.S)
        if m:
            body = m.group(1)
        lines = [ln for ln in body.splitlines() if ln.strip()]
        indented = [ln for ln in lines if ln.startswith("    ")]
        has_def = re.search(r"\bdef\s+merge_intervals\s*\(", body) is not None
        has_ret = "return" in body
        ok = has_def and has_ret and len(indented) >= 2
        err = ""
        if not has_def:
            err = "回复里没有 def merge_intervals"
        elif not has_ret:
            err = "回复里没有 return"
        elif len(indented) < 2:
            err = "缩进丢失(只有 %d 行保留 4 空格缩进)" % len(indented)
        out = {"status": "pass" if ok else "fail",
               "duration_s": round(time.time() - t0, 2),
               "request": prompt,
               "code_lines": len(lines), "indented_lines": len(indented),
               "reply": text[:1600], "error": err}
        out["vision"] = _vision(agent, run_dir, "code", ["merge_intervals"])
        return out
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "request": prompt,
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def _run_long(ad, agent: str, caps: dict, run_dir: Path, timeout: float) -> dict:
    """长输出: 要求 1200 字以上正文, 校验长度与结尾标记都在(采集不截断)。"""
    tail = "完稿标记：LONG-OK"
    prompt = ("不要调用任何工具、不要创建文件。写一段约 1200 字的中文说明，介绍"
              "TCP 拥塞控制从 Tahoe 到 BBR 的演进，最后单独一行写「%s」。" % tail)
    t0 = time.time()
    try:
        reply = ad.send(prompt, timeout=timeout)
        text = (reply or "").strip()
        n = len(re.sub(r"\s", "", text))
        ok = n >= 600 and "LONG-OK" in text
        err = ""
        if n < 600:
            err = "正文只有 %d 字(要求约 1200), 采集可能截断" % n
        elif "LONG-OK" not in text:
            err = "结尾标记 LONG-OK 丢失, 采集被截断"
        out = {"status": "pass" if ok else "fail",
               "duration_s": round(time.time() - t0, 2),
               "request": prompt, "chars": n,
               "tail_seen": "LONG-OK" in text,
               "reply_tail": text[-300:], "error": err}
        out["vision"] = _vision(agent, run_dir, "long", ["LONG-OK"])
        return out
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "request": prompt,
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def _run_followup(ad, agent: str, caps: dict, run_dir: Path,
                  timeout: float) -> dict:
    """跟进: 新任务里记住暗号 → follow_up 续问 → 必须答出暗号。"""
    if not caps.get("follow_up"):
        return {"status": "skip", "reason": "capabilities.follow_up=false"}
    code = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789")
                   for _ in range(6))
    t0 = time.time()
    try:
        r1 = ad.send("请记住这个暗号：%s。只回复两个字：好的" % code,
                     timeout=timeout)
        r2 = ad.send("我刚才让你记住的暗号是什么？只回复暗号本身，不要解释",
                     timeout=timeout, follow_up=True)
        ok = code in (r2 or "")
        out = {"status": "pass" if ok else "fail",
               "duration_s": round(time.time() - t0, 2),
               "code": code, "first_reply": (r1 or "")[:200],
               "reply": (r2 or "")[:400],
               "error": "" if ok else "跟进里答不出上一轮的暗号(上下文断了)"}
        out["vision"] = _vision(agent, run_dir, "followup", [code])
        return out
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


# 每端都有的两档: 低 / 高。豆包逐模型档位不同(Lite 只有低中高、GLM 低高最高、
# Qwen 低高极高), 用 max 会在只支持低中高的模型上报 noOpt(假失败)。
_EFFORT_CYCLE = ("low", "high")


def _run_effort(ad, agent: str, caps: dict, run_dir: Path,
                timeout: float) -> dict:
    """推理档: 独立档的执行体逐档切换并回读芯片/按钮。"""
    r = caps.get("reasoning") or {}
    if r.get("mode") != "independent":
        return {"status": "skip",
                "reason": "reasoning.mode=%s, 无独立推理档" % r.get("mode")}
    rows = []
    t0 = time.time()
    for lvl in _EFFORT_CYCLE:
        try:
            txt = str(ad.select_effort(lvl) or "")
            rows.append({"level": lvl, "result": txt[:200],
                         "status": "pass" if txt.startswith(
                             ("verified:", "already:")) else "unverified"})
        except Exception as e:
            rows.append({"level": lvl, "status": "fail",
                         "error": "%s: %s" % (type(e).__name__, e)})
    status = ("fail" if any(x["status"] == "fail" for x in rows)
              else "unverified" if any(x["status"] == "unverified" for x in rows)
              else "pass")
    return {"status": status, "duration_s": round(time.time() - t0, 2),
            "rows": rows,
            "vision": _vision(agent, run_dir, "effort", [_EFFORT_CYCLE[-1]]),
            "note": "档位名 → 该端 UI 文案(豆包: 低/最高)"}


def _run_mode(ad, agent: str, caps: dict, run_dir: Path, timeout: float) -> dict:
    """工作模式: 切到某个非默认模式再切回默认, 每次都要回读。"""
    modes = list(caps.get("modes") or [])
    if not modes:
        return {"status": "skip", "reason": "capabilities.modes=[]"}
    # 选一个非默认模式试切(第一个通常是默认)
    target = modes[1] if len(modes) > 1 else modes[0]
    back = modes[0]
    rows = []
    t0 = time.time()
    for m in (target, back):
        try:
            txt = str(ad.set_mode(m) or "")
            rows.append({"mode": m, "result": txt[:200],
                         "status": "pass" if txt.startswith(
                             ("verified:", "already:", "selected:")) else "unverified"})
        except Exception as e:
            rows.append({"mode": m, "status": "fail",
                         "error": "%s: %s" % (type(e).__name__, e)})
    status = ("fail" if any(x["status"] == "fail" for x in rows)
              else "unverified" if any(x["status"] == "unverified" for x in rows)
              else "pass")
    return {"status": status, "duration_s": round(time.time() - t0, 2),
            "rows": rows,
            "vision": _vision(agent, run_dir, "mode", [back])}


def _run_models(ad, agent: str, caps: dict, run_dir: Path, timeout: float,
                limit: int = 0) -> dict:
    models = list(caps.get("models") or [])
    detail = {m.get("id"): m for m in (caps.get("models_detail") or [])}
    if limit:
        models = models[:limit]
    rows = []
    t0 = time.time()
    for mid in models:
        d = detail.get(mid) or {}
        if d.get("blocked"):
            rows.append({"model": mid, "status": "blocked",
                         "reason": d["blocked"].get("reason", "")})
            continue
        try:
            r = ad.select_model(mid)
            txt = str(r or "")
            # 回读证据: verified/already = 芯片上真的是这个模型; selected/裸名
            # = 点了但没能回读, 只能算“已调用”, 不能算“已切换”
            ok = txt.startswith(("verified:", "already:"))
            rows.append({"model": mid, "status": "pass" if ok else "unverified",
                         "result": txt[:300]})
        except Exception as e:
            rows.append({"model": mid, "status": "fail",
                         "error": "%s: %s" % (type(e).__name__, e)})
    failed = [r for r in rows if r["status"] == "fail"]
    unverified = [r for r in rows if r["status"] == "unverified"]
    if failed:
        status = "fail"
    elif unverified:
        status = "unverified"
    else:
        status = "pass"
    return {"status": status,
            "duration_s": round(time.time() - t0, 2),
            "total": len(rows), "failed": len(failed),
            "unverified": len(unverified),
            "rows": rows,
            "vision": _vision(agent, run_dir, "models",
                              [rows[-1]["model"]] if rows else []),
            "note": "回读 verified/already 才算切换成功; selected 只代表点击过"}


def _run_stop(ad, agent: str, caps: dict, cfg: dict, run_dir: Path,
              timeout: float) -> dict:
    if not caps.get("stop"):
        return {"status": "skip", "reason": "capabilities.stop=false"}
    spec = (cfg.get("agents") or {}).get(agent) or {}
    if spec.get("stop") is False:
        return {"status": "skip",
                "reason": "停止按钮/选择器未稳定，需人工复核（当前不自动判定）"}
    # 必须是「只用文字回答」的长输出: 2026-12-12 实测, 在 Agent 模式(自动审批)
    # 下数到 100000 会被执行体写成一个文件落到用户工作区里(副作用), 或者被
    # 执行体反问怎么交付而卡住, 几十秒就结束, 根本停不到。这里明确禁止工具/
    # 文件/命令; 用自然的短文而不是重复同一行(重复输出会触发平台的循环检测,
    # 自己就把任务打断了)。
    prompt = ("不要调用任何工具，不要创建或修改任何文件，不要执行任何命令。"
              "请直接输出正文，写一篇约 1500 字的短文，介绍 HTTP 协议从 0.9 到 "
              "HTTP/3 的发展历史。")
    state = {"done": False, "reply": "", "error": ""}

    def worker():
        try:
            state["reply"] = ad.send(prompt, timeout=timeout)
        except Exception as e:
            state["error"] = "%s: %s" % (type(e).__name__, e)
        finally:
            state["done"] = True

    t0 = time.time()
    th = threading.Thread(target=worker, daemon=True)
    th.start()
    time.sleep(5.0)
    if state["done"]:
        # 模型拒答/秒回: 没有可停的东西, 不能当成「停止成功」
        return {"status": "skip", "duration_s": round(time.time() - t0, 2),
                "reason": "任务在调用停止前就已结束(模型拒绝或秒回), 无法验证停止",
                "reply": state["reply"][:400], "error": state["error"]}
    stopped = False
    attempts = 0
    # 停止按钮不同应用出现时机不同（WB 可能要等会话开始执行后才有），
    # 最多重试 5 次，每次间隔 2 秒。
    for attempts in range(1, 6):
        try:
            stopped = bool(ad.stop())
        except Exception as e:
            return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                    "attempts": attempts,
                    "error": "%s: %s" % (type(e).__name__, e)}
        if stopped:
            break
        time.sleep(2.0)
    th.join(20.0)
    finished = bool(state["done"])
    # 判据 = stop() 成功 **且** 任务随后真的结束: 数到 100000 不可能在
    # 这几十秒内自然完成, 所以「很快结束」只可能是被停掉。只看 stop() 返回值
    # 会把「点了按钮但生成没停」误判成 PASS。
    err = state["error"]
    if stopped and not finished:
        err = err or "stop() 返回成功, 但任务在 20s 内没有结束: 停止可能未生效"
    elif stopped and finished:
        err = ""  # 被停掉后驱动报「未采集到完整回复」属正常
    return {"status": "pass" if (stopped and finished) else "fail",
            "duration_s": round(time.time() - t0, 2),
            "stop_returned": stopped, "attempts": attempts,
            "task_finished_after_stop": finished,
            "reply": (state["reply"] or "")[:800],
            "vision": _vision(agent, run_dir, "stop", []),
            "error": err}


def _run_quota(ad, caps: dict) -> dict:
    if not caps.get("quota"):
        return {"status": "skip", "reason": "capabilities.quota=false"}
    t0 = time.time()
    try:
        q = ad.quota()
        return {"status": "pass" if q.get("ok", True) else "fail",
                "duration_s": round(time.time() - t0, 2), "quota": q}
    except Exception as e:
        return {"status": "fail", "duration_s": round(time.time() - t0, 2),
                "error": "%s: %s" % (type(e).__name__, e),
                "traceback": traceback.format_exc()[-2000:]}


def run_agent(agent: str, stages: list[str], cfg: dict, run_dir: Path,
              timeout: float, model_limit: int) -> dict:
    t0 = time.time()
    out = {"agent": agent, "stages": {}, "started": _now()}
    try:
        ad = agent_adapter.get_adapter(agent)
        caps = ad.capabilities()
    except Exception as e:
        out.update({"status": "fail", "error": "%s: %s" % (type(e).__name__, e),
                    "traceback": traceback.format_exc()[-3000:],
                    "duration_s": round(time.time() - t0, 2)})
        return out
    out["capabilities"] = {
        "models": len(caps.get("models") or []),
        "reasoning": (caps.get("reasoning") or {}).get("mode"),
        "attachments": (caps.get("attachments") or {}).get("supported"),
        "skills": (caps.get("skills") or {}).get("invoke"),
        "mcp": (caps.get("mcp") or {}).get("supported"),
        "blocked": caps.get("blocked"),
    }
    blocked = caps.get("blocked")
    for st in stages:
        if st == "status":
            r = _run_status(ad, caps, cfg, timeout)
        elif st == "text":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_text(ad, agent, caps, cfg, run_dir,
                                           timeout))
        elif st == "attachment":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_attachment(ad, agent, caps, cfg, run_dir,
                                                 timeout))
        elif st == "attachment2":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_attachment2(ad, agent, caps, cfg, run_dir,
                                                  timeout))
        elif st == "image":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_image(ad, agent, caps, run_dir, timeout))
        elif st == "skill":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_skill(ad, agent, caps, cfg, run_dir,
                                            timeout))
        elif st == "code":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_code(ad, agent, caps, run_dir, timeout))
        elif st == "long":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_long(ad, agent, caps, run_dir, timeout))
        elif st == "followup":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_followup(ad, agent, caps, run_dir,
                                               timeout))
        elif st == "effort":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_effort(ad, agent, caps, run_dir, timeout))
        elif st == "mode":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_mode(ad, agent, caps, run_dir, timeout))
        elif st == "models":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_models(ad, agent, caps, run_dir, timeout,
                                             model_limit))
        elif st == "stop":
            r = ({"status": "blocked", "reason": "执行体当前 blocked",
                  "blocked": blocked}
                 if blocked else _run_stop(ad, agent, caps, cfg, run_dir,
                                           timeout))
        elif st == "quota":
            r = _run_quota(ad, caps)
        else:
            r = {"status": "skip", "reason": "未知 stage %s" % st}
        out["stages"][st] = r
        print("  %-12s %-10s %s" % (st, r.get("status"),
                                    (r.get("error") or r.get("reason") or "")[:100]),
              flush=True)
    # 整体状态：fail 优先；blocked/skip 不算失败；status=blocked 但其余 skip 记 blocked
    statuses = [v.get("status") for v in out["stages"].values()]
    if "fail" in statuses:
        out["status"] = "fail"
    elif "pass" in statuses:
        out["status"] = "pass"
    elif "blocked" in statuses:
        out["status"] = "blocked"
    else:
        out["status"] = "skip"
    out["duration_s"] = round(time.time() - t0, 2)
    out["ended"] = _now()
    return out


def render_markdown(report: dict) -> str:
    cols = [c for c in ALL_STAGES if c in report["stages"]]
    lines = [
        "# 执行体在线验收报告",
        "",
        "- 时间：%s" % report["stamp"],
        "- 范围：本地 UI/CLI 实测；不访问外网",
        "- 阶段：%s" % ", ".join(report["stages"]),
        "- 视觉旁证：每个阶段都留截图（`shots/`）并用系统 OCR 核对；"
        "`unverified` = 截不到/OCR 不可用，不等于没有",
        "",
        "| agent | 总状态 | " + " | ".join(cols) + " | blocked |",
        "|---" * (len(cols) + 3) + "|",
    ]
    for a in report["agents"]:
        s = a.get("stages") or {}
        c = a.get("capabilities") or {}

        def cell(k):
            v = s.get(k) or {}
            st = v.get("status", "—")
            # 技能列带上「真调用」证据: tagged=消息里有技能标签,
            # unverified=纯 GUI 无法读 DOM, missing=没有标签(已判 fail)
            if k == "skill" and v.get("chip"):
                st += "(%s)" % v["chip"]
            if k in ("models", "effort", "mode") and v.get("unverified"):
                st += "(回读%d)" % v["unverified"]
            if k == "long" and v.get("chars"):
                st += "(%d字)" % v["chars"]
            if k == "code" and v.get("indented_lines"):
                st += "(缩进%d)" % v["indented_lines"]
            vis = v.get("vision") or {}
            if vis.get("ocr") and vis.get("miss"):
                st += "[视觉未见]"
            elif vis.get("ocr") is None and k != "status":
                st += "[未视觉]"
            return st

        lines.append("| %s | %s | %s | %s |" % (
            a["agent"], a.get("status"),
            " | ".join(cell(k) for k in cols),
            (c.get("blocked") or "")))
    lines += ["", "## 明细", ""]
    for a in report["agents"]:
        lines.append("### %s" % a["agent"])
        if a.get("error"):
            lines.append("- ERROR: %s" % a["error"])
        for st, r in (a.get("stages") or {}).items():
            extra = r.get("error") or r.get("reason") or ""
            reply = (r.get("reply") or "").replace("\n", " ")[:180]
            lines.append("- %s: %s %s" % (st, r.get("status"), extra))
            if st == "skill" and r.get("chip"):
                lines.append("  - 技能标签: %s" % r["chip"])
            vis = r.get("vision") or {}
            if vis:
                lines.append("  - 视觉: ocr=%s hit=%s miss=%s shot=%s %s" % (
                    vis.get("ocr"), vis.get("hit") or [], vis.get("miss") or [],
                    (vis.get("shot") or "").replace("\\", "/")[-40:],
                    vis.get("note") or ""))
            if reply:
                lines.append("  - reply: `%s`" % reply)
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    cfg = _load_cfg()
    ap = argparse.ArgumentParser()
    ap.add_argument("--agents", default=",".join(DEFAULT_AGENTS),
                    help="逗号分隔；all 表示默认活跃名单")
    ap.add_argument("--stages", default="status,text",
                    help="逗号分隔：status,text,attachment,skill,stop,models,quota")
    ap.add_argument("--quick", action="store_true", help="等价 --stages status,text")
    ap.add_argument("--full", action="store_true",
                    help="等价 --stages status,text,attachment,skill,stop,models,quota")
    ap.add_argument("--timeout", type=float, default=240.0)
    ap.add_argument("--model-limit", type=int, default=0,
                    help="models stage 只测前 N 个；0=全部")
    ap.add_argument("--out", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.quick:
        args.stages = "status,text"
    if args.full:
        args.stages = ",".join(ALL_STAGES)
    stages = [x.strip() for x in args.stages.split(",") if x.strip()]
    bad = [x for x in stages if x not in ALL_STAGES]
    if bad:
        print("未知 stage: %s" % ", ".join(bad), file=sys.stderr)
        return 2
    names = (DEFAULT_AGENTS if args.agents.strip().lower() == "all"
             else [x.strip() for x in args.agents.split(",") if x.strip()])

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = Path(args.out) if args.out else (
        ROOT / "data" / "capability_runs" / stamp)
    outdir.mkdir(parents=True, exist_ok=True)
    report = {"stamp": stamp, "agents": [], "stages": stages,
              "timeout_s": args.timeout, "mode": "dry-run" if args.dry_run else "live"}

    print("执行体在线验收：%s" % ", ".join(names), flush=True)
    print("阶段：%s%s" % (", ".join(stages),
                        "（dry-run，不发任务）" if args.dry_run else ""), flush=True)
    if args.dry_run:
        for n in names:
            try:
                c = agent_adapter.get_adapter(n).capabilities()
                report["agents"].append({
                    "agent": n, "status": "plan",
                    "capabilities": {
                        "models": len(c.get("models") or []),
                        "reasoning": (c.get("reasoning") or {}).get("mode"),
                        "attachments": (c.get("attachments") or {}).get("supported"),
                        "skills": (c.get("skills") or {}).get("invoke"),
                        "mcp": (c.get("mcp") or {}).get("supported"),
                        "blocked": c.get("blocked"),
                    },
                    "stages": {st: {"status": "plan"} for st in stages},
                })
            except Exception as e:
                report["agents"].append({"agent": n, "status": "fail",
                                         "error": str(e), "stages": {}})
    else:
        for n in names:
            print("\n[%s]" % n, flush=True)
            report["agents"].append(run_agent(n, stages, cfg, outdir,
                                              args.timeout, args.model_limit))

    (outdir / "probe.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = render_markdown(report)
    (outdir / "probe.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print("\n报告: %s" % outdir)

    if any(a.get("status") == "fail" for a in report["agents"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
