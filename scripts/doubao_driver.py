# -*- coding: utf-8 -*-
"""doubao_driver.py —— 豆包桌面版驱动(v1:CDP 9227,ProseMirror 聊天界面)。

实测(2026-11-25):
  - 豆包桌面版 = Chromium 147 内核(--remote-debugging-port=9227 可用)
  - 主聊天页 target: doubao://doubao-chat/chat
  - 输入框: .tiptap.ProseMirror(contenteditable,placeholder「发消息或创建任务...」)
  - 模型选择器: 输入区右下「豆包 2.1 Lite / 低」按钮
  - 有「本地电脑」Agent 开关 + 「按需确认」审批模式(可调用本机文件与工具)

注入方式: ProseMirror 对 Input.insertText 不敏感(实测只进 1 字符),
改用 execCommand('insertText') + 兜底直接派发 beforeinput/input 事件。

安全边界:固定 127.0.0.1:9227;只投任务文本、只收结论文本。
"""
import asyncio
import ctypes
import ctypes.wintypes as _wt
import http.client
import json
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from cdp_driver import _dbg  # 复用:调试日志
import result_judge

_POINT = _wt.POINT
# 控制面 stop() 置位；收款轮询据此走 TurnJudge stopped 分支（B3-01）。
# 豆包 / 豆包工作按 profile 隔离，避免一个应用的停止事件串到另一个在跑回合。
_STOP_REQUESTS: dict[str, threading.Event] = {
    "doubao": threading.Event(), "doubaowork": threading.Event(),
}


def _stop_event() -> threading.Event:
    return _STOP_REQUESTS.setdefault(_pf().key, threading.Event())


@dataclass(frozen=True)
class DoubaoProfile:
    """豆包系应用的产品身份(端口/进程/页面/注册表标记)。2026-12-21 SQ-27。"""
    key: str
    label: str
    host: str
    port: int
    process_image: str
    exe_names: tuple
    app_exe_rel: str
    exe_candidates: tuple
    page_marks: tuple
    launcher_marks: tuple
    page_excludes: tuple
    registry_marks: tuple
    registry_excludes: tuple
    checkin: bool = True


DOUBAO_PROFILE = DoubaoProfile(
    key="doubao", label="豆包", host="127.0.0.1", port=9227,
    process_image="Doubao.exe", exe_names=("Doubao.exe",),
    app_exe_rel="app/Doubao.exe",
    exe_candidates=(
        Path.home() / "AppData/Local/Doubao" / "Doubao.exe",
        Path.home() / "AppData/Local/Programs/Doubao" / "Doubao.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Doubao" / "Doubao.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Doubao" / "Doubao.exe",
    ),
    page_marks=("doubao-chat/chat",),
    launcher_marks=("doubao-launcher/chat",),
    page_excludes=("skills", "background", "cross-site"),
    registry_marks=("doubao", "豆包"),
    registry_excludes=("doubaowork", "豆包工作", "doubao work"),
)

DOUBAOWORK_PROFILE = DoubaoProfile(
    key="doubaowork", label="豆包工作", host="127.0.0.1", port=9229,
    process_image="DoubaoWork.exe", exe_names=("DoubaoWork.exe",),
    app_exe_rel="app/DoubaoWork.exe",
    exe_candidates=(
        Path.home() / "AppData/Local/DoubaoWork" / "DoubaoWork.exe",
        Path.home() / "AppData/Local/Programs/DoubaoWork" / "DoubaoWork.exe",
        Path(os.environ.get("ProgramFiles", "")) / "DoubaoWork" / "DoubaoWork.exe",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "DoubaoWork" / "DoubaoWork.exe",
    ),
    page_marks=("doubaowork-chat/chat",),
    launcher_marks=("doubaowork-launcher/chat",),
    page_excludes=("skills", "background", "cross-site"),
    registry_marks=("doubaowork", "doubao work", "豆包工作"),
    registry_excludes=(),
    checkin=True,
)

_ACTIVE_PROFILE: ContextVar[DoubaoProfile] = ContextVar(
    "doubao_profile", default=DOUBAO_PROFILE)


@contextmanager
def profile_scope(profile: DoubaoProfile):
    """在一个上下文内切换豆包系 profile(线程/协程隔离, 不改模块全局)。"""
    token = _ACTIVE_PROFILE.set(profile)
    try:
        yield profile
    finally:
        _ACTIVE_PROFILE.reset(token)


def _pf() -> DoubaoProfile:
    return _ACTIVE_PROFILE.get()


DOUBAO_PORT = DOUBAO_PROFILE.port
DOUBAO_HOST = DOUBAO_PROFILE.host
DOUBAO_EXE_CANDIDATES = list(DOUBAO_PROFILE.exe_candidates)
POLL_TIMEOUT = 180
_doubao_lock = threading.Lock()

# 免费/最低档(实测显示「豆包 2.1 Lite / 低」)
DOUBAO_CHEAPEST = "Lite"

# 自动点掉的对话框(信任/授权/确认)
_CONFIRM_JS = (
    "(function(){const kws=['\u786e\u8ba4','\u5141\u8bb8','\u6279\u51c6','\u4fe1\u4efb',"
    "'trust','confirm','allow','authorize'];"
    "const btns=document.querySelectorAll('button,[role=button]');"
    "for(const b of btns){const r=b.getBoundingClientRect();"
    "if(r.width<5||r.height<5)continue;"
    "const t=(b.innerText||'').trim();if(!t||t.length>40)continue;"
    "const tl=t.toLowerCase();"
    "if(kws.some(function(k){return tl.indexOf(k)>=0;})){b.click();return 'clicked:'+t;}}"
    "return 'none';})()"
)

_FIND_INPUT_JS = """
    (() => {
      const vis = e => e.offsetParent !== null;
      const eds = [...document.querySelectorAll('.tiptap.ProseMirror, div[contenteditable="true"]')]
        .filter(vis);
      if (!eds.length) return null;
      eds.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width);
      const e = eds[0];
      const r = e.getBoundingClientRect();
      if (r.width < 50 || r.height < 10) return null;
      return JSON.stringify({x: Math.round(r.x + r.width / 2),
                             y: Math.round(r.y + r.height / 2),
                             w: Math.round(r.width), h: Math.round(r.height)});
    })()
"""

# ---------------- 斜杠技能(2026-12-12 实证) ----------------
# 豆包输入框的斜杠菜单只认**真实按键事件**(CDP Input.dispatchKeyEvent 带 text);
# execCommand('insertText') / Input.insertText 只会落成纯文本 "/PDF xxx":
# 不弹建议行、不插技能标签。此前「技能 PASS」只是模型照文本回了 SKILL-OK,
# 是假能力。真调用 = 逐字符键入 /<技能名> → 点建议行 → 编辑器出现
# data-input-skill-mention="true" 的 mention 节点 → 再写任务文本 → 发送。
# 中文技能名(云文档/表格…)用 vk=229 + text 同样触发(实测)。
_SKILL_POPUP_ROW_JS = r"""
    (() => {
      const vis = e => { const r = e.getBoundingClientRect();
        return r.width > 0 && r.height > 0; };
      const ed = document.querySelector('.tiptap.ProseMirror');
      if (!ed) return null;
      const er = ed.getBoundingClientRect();
      const name = __NAME__;
      const leaf = [...document.querySelectorAll('*')].find(e => vis(e)
        && !e.children.length && !ed.contains(e)
        && (e.textContent || '').trim() === name
        && e.getBoundingClientRect().y > er.y - 130
        && e.getBoundingClientRect().y < er.y);
      if (!leaf) return null;
      let row = leaf;
      for (let i = 0; i < 4 && row.parentElement; i++) {
        row = row.parentElement;
        if (row.getBoundingClientRect().width > 600) break;
      }
      const r = row.getBoundingClientRect();
      return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                             text: (row.innerText || '').slice(0, 60)});
    })()
"""

_EDITOR_EMPTY_JS = r"""
    (() => {
      const ed = document.querySelector('.tiptap.ProseMirror');
      return ed ? (ed.innerText || '').trim() : null;
    })()
"""

_SKILL_CHIP_COUNT_JS = r"""
    (() => document.querySelectorAll(
      '.tiptap.ProseMirror [data-input-skill-mention="true"],'
      + ' .tiptap.ProseMirror .node-mention').length)()
"""

_CLEAR_EDITOR_JS = r"""
    (() => {
      const ed = document.querySelector('.tiptap.ProseMirror');
      if (!ed) return 0;
      const s = window.getSelection(); const r = document.createRange();
      r.selectNodeContents(ed); s.removeAllRanges(); s.addRange(r);
      return 1;
    })()
"""


async def _key(call, key: str, code: str, vk: int, text: str = "") -> None:
    for typ in ("keyDown", "keyUp"):
        params = {"type": typ, "key": key, "code": code,
                  "windowsVirtualKeyCode": vk}
        if typ == "keyDown" and text:
            params["text"] = text
        await call("Input.dispatchKeyEvent", params)


async def _clear_editor(call) -> None:
    await call("Runtime.evaluate", {"expression": _CLEAR_EDITOR_JS,
                                    "returnByValue": True})
    await asyncio.sleep(0.2)
    for _ in range(6):
        await _key(call, "Backspace", "Backspace", 8)
        await asyncio.sleep(0.08)


async def _select_skill_async(call, name: str) -> str:
    """在空草稿里键入 /<技能名> 并点中建议行, 返回 selected:<name>。"""
    name = (name or "").strip().lstrip("/")
    if not name:
        raise RuntimeError("skill 不能为空")
    await _key(call, "Escape", "Escape", 27)
    await asyncio.sleep(0.3)
    box = await call("Runtime.evaluate", {"expression": _FIND_INPUT_JS,
                                           "returnByValue": True})
    if not box:
        raise RuntimeError("豆包输入框未就绪")
    pt = json.loads(box)
    for ev in ("mousePressed", "mouseReleased"):
        await call("Input.dispatchMouseEvent",
                   {"type": ev, "x": pt["x"], "y": pt["y"],
                    "button": "left", "clickCount": 1})
    await asyncio.sleep(0.4)
    left = await call("Runtime.evaluate", {"expression": _EDITOR_EMPTY_JS,
                                            "returnByValue": True})
    if left:
        raise RuntimeError("豆包输入框有残留草稿, 不能插入技能: %s" % left[:40])
    for ch in "/" + name:
        if ch == "/":
            await _key(call, "/", "Slash", 191, "/")
        elif ch.isascii():
            await _key(call, ch, "Key" + ch.upper(), ord(ch.upper()), ch)
        else:
            # 中文等非 ASCII 字符: IME 提交式按键(vk=229 + text)
            await _key(call, ch, "", 229, ch)
        await asyncio.sleep(0.08)
    row = None
    for _ in range(10):
        await asyncio.sleep(0.5)
        raw = await call("Runtime.evaluate", {
            "expression": _SKILL_POPUP_ROW_JS.replace("__NAME__", json.dumps(name)),
            "returnByValue": True})
        if raw:
            row = json.loads(raw)
            break
    if not row:
        await _clear_editor(call)
        await _key(call, "Escape", "Escape", 27)
        raise RuntimeError("豆包斜杠菜单没有技能「%s」(请用「更多技能」里的名称)" % name)
    for ev in ("mousePressed", "mouseReleased"):
        await call("Input.dispatchMouseEvent",
                   {"type": ev, "x": row["x"], "y": row["y"],
                    "button": "left", "clickCount": 1})
    await asyncio.sleep(0.8)
    chips = await call("Runtime.evaluate", {"expression": _SKILL_CHIP_COUNT_JS,
                                            "returnByValue": True})
    if not chips:
        await _clear_editor(call)
        raise RuntimeError("豆包技能标签未插入(%s)" % name)
    _dbg_doubao("skill chip inserted: %s (%s)" % (name, (row.get("text") or "")[:30]))
    return "selected:" + name


def _dbg_doubao(msg: str) -> None:
    _dbg(msg)


def _proc_image_path(name: str):
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb)):
        return None
    for i in range(cb.value // ctypes.sizeof(ctypes.c_ulong)):
        pid = arr[i]
        if not pid:
            continue
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                if buf.value.lower().endswith("\\" + name.lower()):
                    return buf.value
        finally:
            k32.CloseHandle(h)
    return None


def doubao_running() -> bool:
    return bool(_proc_image_path(_pf().process_image))


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(_pf().host, _pf().port, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


def _find_doubao_exe():
    prof = _pf()
    for name in (prof.process_image,):
        p = _proc_image_path(name)
        if p:
            return Path(p)
    # 注册表卸载项: 兼容非标准安装盘/目录(DisplayIcon 常指向 icon.ico
    # 或 app\Doubao.exe; InstallLocation 可能为空)。
    roots = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for base in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
                try:
                    key = winreg.OpenKey(hive, base)
                except OSError:
                    continue
                with key:
                    i = 0
                    while True:
                        try:
                            sub = winreg.EnumKey(key, i)
                            i += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(key, sub) as sk:
                                display = str(
                                    (winreg.QueryValueEx(sk, "DisplayName")[0] or ""))
                                for vname in ("InstallLocation", "DisplayIcon"):
                                    try:
                                        v = str(
                                            (winreg.QueryValueEx(sk, vname)[0] or "")).strip()
                                    except OSError:
                                        continue
                                    raw = v.strip('"').split(",")[0]
                                    low = raw.lower()
                                    text = low + " " + display.lower()
                                    if any(x in text for x in prof.registry_excludes):
                                        continue
                                    if not any(x in text for x in prof.registry_marks):
                                        continue
                                    cand = Path(raw)
                                    root = cand if cand.is_dir() else cand.parent
                                    if root not in roots:
                                        roots.append(root)
                        except OSError:
                            continue
    except Exception:
        pass
    exe_cands = []
    for root in roots:
        for rel in (prof.app_exe_rel,) + tuple(prof.exe_names):
            p = root / rel
            if p.is_file() and p not in exe_cands:
                exe_cands.append(p)
    cands = (DOUBAO_EXE_CANDIDATES if prof.key == DOUBAO_PROFILE.key
             else prof.exe_candidates)
    for c in cands:
        if c.exists() and c not in exe_cands:
            exe_cands.append(c)
    if not exe_cands:
        return None
    try:
        import agent_discovery
        best = agent_discovery.pick_latest_exe(exe_cands)
        if best:
            return best
    except Exception:
        pass
    return exe_cands[0]


def _shell_launch(exe: Path, params: str) -> None:
    """ShellExecuteW 分离启动(不经 shell)。"""
    import ctypes
    r = ctypes.windll.shell32.ShellExecuteW(None, "open", str(exe), params, None, 1)
    if r <= 32:
        raise RuntimeError("ShellExecute failed rc=%s" % r)


def _launch_doubao(exe: Path) -> None:
    params = "--remote-debugging-port=%d" % _pf().port
    own_sid = 1
    try:
        import ctypes
        sid = ctypes.c_ulong()
        ctypes.windll.kernel32.ProcessIdToSessionId(
            ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(sid))
        own_sid = int(sid.value)
    except Exception:
        pass
    launched = False
    if own_sid == 0:
        try:
            from cdp_driver import _launch_in_user_session
            launched = bool(_launch_in_user_session(exe, [params]))
        except Exception:
            launched = False
    if not launched:
        _shell_launch(exe, params)
    _dbg_doubao("doubao launch")


def _kill_doubao() -> None:
    import subprocess
    subprocess.run(["taskkill", "/IM", _pf().process_image, "/F"],
                   capture_output=True, text=True, shell=False,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def ensure_doubao() -> str:
    """保证豆包以调试口运行且窗口存在(需重启才能带上 CDP 参数)。

    僵尸态防护(2026-11-25 实测):窗口被关但 Electron 进程未退时 CDP 仍存活,
    必须连窗口一起校验,否则后续真鼠标操作全部落空。
    2026-12-19: 单次探测超时会误杀健康应用并重启(新窗会自然抢前台,用户看到
    豆包突然弹出来); 运行中的进程改为短轮询 ~7s, 确认真的不可用才重启。
    """
    def _probe():
        _c = cdp_alive(timeout=2.0)
        _h = _find_main_hwnd()
        # 2026-12-20: CDP 通道可用即视为可执行。窗口被托盘隐藏/短暂不可见时
        # 以前会误判 zombie → 杀进程重启（新窗抢前台且丢当前任务）；现在
        # 全链路走 CDP + 页面焦点模拟，不再以可见窗口为硬前置。
        return bool(_c), _c, _h

    _ok, _c, _h = _probe()
    if _ok:
        return "cdp-ready"
    if doubao_running():
        for _i in range(8):
            time.sleep(1.5)
            _ok, _c, _h = _probe()
            if _ok:
                return "cdp-ready"
            _dbg_doubao("doubao ensure retry %d: cdp=%s hwnd=%s"
                        % (_i + 1, _c, bool(_h)))
        _dbg_doubao("doubao running without cdp/window after retry -> restart")
        _kill_doubao()
        time.sleep(4)
    exe = _find_doubao_exe()
    if not exe:
        raise RuntimeError("未找到豆包可执行文件(请确认已安装豆包桌面版)")
    _launch_doubao(exe)
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive() and _find_main_hwnd():
            time.sleep(4)  # 等页面渲染
            return "cdp-ready"
    raise RuntimeError("豆包调试口未能启动")


def restart_minimized() -> str:
    """重启客户端并以最小化 + 调试口启动（仅用于用户显式允许自动重启的自动签到）。

    先结束当前进程，再 SW_SHOWMINNOACTIVE 拉起 `--remote-debugging-port`；
    等到 CDP 可用且主窗口存在后返回 cdp-ready。不会替用户点登录/授权弹窗。
    """
    import ctypes
    prof = _pf()
    _kill_doubao()
    time.sleep(3.0)
    exe = _find_doubao_exe()
    if not exe:
        raise RuntimeError("未找到豆包可执行文件")
    params = "--remote-debugging-port=%d" % int(prof.port)
    rc = ctypes.windll.shell32.ShellExecuteW(
        None, "open", str(exe), params, None, 7)
    if rc <= 32:
        raise RuntimeError("launch_shell_rc=%s" % rc)
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive() and _find_main_hwnd():
            time.sleep(4)
            return "cdp-ready"
    raise RuntimeError("豆包调试口未能启动")


def _chat_url():
    prof = _pf()
    conn = http.client.HTTPConnection(prof.host, prof.port, timeout=6)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8", "replace"))
    conn.close()
    for p in pages:
        u = p.get("url") or ""
        if p.get("type") == "page" \
                and any(m in u for m in prof.page_marks) \
                and "skills" not in u:
            return p["webSocketDebuggerUrl"]
    for p in pages:
        u = p.get("url") or ""
        if p.get("type") == "page" \
                and any(m in u for m in prof.launcher_marks):
            return p["webSocketDebuggerUrl"]
    for p in pages:
        u = p.get("url") or ""
        if p.get("type") == "page" and prof.key in u \
                and not any(x in u for x in prof.page_excludes):
            return p["webSocketDebuggerUrl"]
    raise RuntimeError("%s无可驱动页面" % prof.label)


async def _doubao_focus_emulate(ws) -> None:
    """让被遮挡的后台豆包页保持可见/可渲染(CDP 焦点模拟, 不抢 OS 前台)."""
    try:
        await ws.send(json.dumps({
            "id": 0, "method": "Emulation.setFocusEmulationEnabled",
            "params": {"enabled": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            if m.get("id") == 0:
                break
    except Exception:
        pass


def _doubao_turn_snapshot(text: str, *, streaming: bool = False,
                          error: str = "", final: str = "",
                          aborted: bool = False) -> dict:
    """豆包轮询观测 -> TurnJudge 快照（B3-01 T3）。"""
    return {
        "streaming": bool(streaming),
        "waiting": False,
        "error": str(error or ""),
        "final": str(final or ""),
        "candidate_text": "" if streaming else str(text or ""),
        "aborted": bool(aborted),
        "timed_out": False,
    }


async def _doubao_send_async(text: str, timeout: float,
                             skill: str | None = None) -> str:
    import websockets
    _stop_event().clear()
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        await _doubao_focus_emulate(ws)
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 20
            while asyncio.get_event_loop().time() < dl:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                except asyncio.TimeoutError:
                    return None
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")
            return None

        # 1) 等输入框
        pt = None
        for _ in range(12):
            box = await call("Runtime.evaluate", {"expression": _FIND_INPUT_JS,
                                                  "returnByValue": True})
            if box:
                pt = json.loads(box)
                break
            try:
                await call("Runtime.evaluate", {"expression": _CONFIRM_JS,
                                                "returnByValue": True})
            except Exception:
                pass
            await asyncio.sleep(2)
        if not pt:
            raise RuntimeError("豆包输入框未就绪")

        # 1.5) 斜杠技能: 先插入技能标签, 任务文本接在标签后面
        if skill:
            await _select_skill_async(call, skill)

        # 2) 发送前快照
        pre = str(await call("Runtime.evaluate", {
            "expression": "document.body.innerText", "returnByValue": True}) or "")
        marker = text.strip()[:20]

        # 3) 聚焦 + 注入(ProseMirror 用 execCommand)
        #    技能场景不能再点输入框中间(可能把光标点到标签前面), 直接在标签后写入
        if not skill:
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": pt["x"], "y": pt["y"],
                            "button": "left", "clickCount": 1})
            await asyncio.sleep(0.6)
        inj = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const ed = document.querySelector('.tiptap.ProseMirror')
                          || document.querySelector('div[contenteditable="true"]');
                  if (!ed) return 'no-editor';
                  ed.focus();
                  const ok = document.execCommand('insertText', false, __TEXT__);
                  return ok ? 'exec-ok' : 'exec-fail';
                })()
            """.replace("__TEXT__", json.dumps(text)), "returnByValue": True})
        _dbg_doubao("inject: %s" % inj)
        await asyncio.sleep(0.8)
        got = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const ed = document.querySelector('.tiptap.ProseMirror')
                          || document.querySelector('div[contenteditable="true"]');
                  return ed ? (ed.innerText || '').trim().length : -1;
                })()
            """, "returnByValue": True})
        if not got or int(got) < 3:
            if skill:
                # 兜底会整段改写段落文本, 把刚插的技能标签抹掉 —— 技能场景禁止
                raise RuntimeError("豆包技能后写入任务文本失败(标签在, 文本未落框)")
            # 兜底:直接改 DOM 再派发 input 事件
            await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const ed = document.querySelector('.tiptap.ProseMirror')
                              || document.querySelector('div[contenteditable="true"]');
                      if (!ed) return 'no-editor';
                      ed.focus();
                      const p = ed.querySelector('p') || ed;
                      p.textContent = __TEXT__;
                      ed.dispatchEvent(new InputEvent('input', {bubbles: true,
                                                                data: __TEXT__,
                                                                inputType: 'insertText'}));
                      return 'dom-set';
                    })()
                """.replace("__TEXT__", json.dumps(text)), "returnByValue": True})
            await asyncio.sleep(0.8)
            if skill:
                chips = await call("Runtime.evaluate", {
                    "expression": _SKILL_CHIP_COUNT_JS, "returnByValue": True})
                if not chips:
                    raise RuntimeError("豆包技能标签在写入文本后丢失")

        # 发送前抓取 fiber 基线(必须在发送之前: 豆包 1~3 秒极快回复若发送后
        # 才抓基线, 会把新回复当旧消息 → 只能等 45s same-answer 边角, 期间
        # 桥已判完成/UI 仍在生成, 下个任务 new_chat 会踩在运行中任务上)。
        FIBER_READ = """
            (() => {
              const els = [...document.querySelectorAll('[data-testid=receive_message]')];
              if (!els.length) return JSON.stringify({none: 1, count: 0});
              const el = els[els.length - 1];
              const k = Object.keys(el).find(k => k.startsWith('__reactFiber'));
              if (!k) return JSON.stringify({noFiber: 1, count: els.length});
              let f = el[k], found = null;
              for (let i = 0; f && i < 40; i++) {
                const p = f.memoizedProps;
                if (p && p.message && p.message.message_id
                    && p.message.content_blocks_v2) { found = p.message; break; }
                f = f.return;
              }
              if (!found) return JSON.stringify({noMsg: 1, count: els.length});
              const blocks = found.content_blocks_v2 || [];
              const think = new Set(blocks.filter(b => b.block_type === 10040)
                                        .map(b => b.block_id));
              let text = '';
              for (const b of blocks) {
                if (b.block_type === 10000 && !think.has(b.parent_id)) {
                  let c = b.content;
                  if (typeof c === 'string') {
                    try { c = JSON.parse(c); } catch (e) {}
                  }
                  if (c && c.text_block && typeof c.text_block.text === 'string')
                    text += c.text_block.text;
                  else if (c && typeof c.text === 'string') text += c.text;
                  else if (typeof c === 'string') text += c;
                  else text += JSON.stringify(c || '').slice(0, 400);
                }
              }
              const ext = found.ext || {};
              return JSON.stringify({text: text, mid: found.message_id,
                count: els.length,
                finished: ext.is_finish === '1' ||
                  !!(found.final_status && found.final_status.session)});
            })()
        """
        try:
            fv0 = await call("Runtime.evaluate", {"expression": FIBER_READ,
                                                  "returnByValue": True})
            fd0 = json.loads(fv0 or "{}")
            pre_mid = fd0.get("mid") or ""
            pre_text = fd0.get("text") or ""
            pre_count = int(fd0.get("count") or 0)
        except Exception:
            pre_mid = pre_text = ""
            pre_count = 0

        # 4) 发送(回车)
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

        # 5) 发送生效校验(编辑器清空 + 正文变化)
        sent = False
        for stage in (1, 2, 3):
            await asyncio.sleep(3)
            st = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const ed = document.querySelector('.tiptap.ProseMirror')
                              || document.querySelector('div[contenteditable="true"]');
                      const edText = ed ? (ed.innerText || '') : '';
                      const body = document.body.innerText || '';
                      return JSON.stringify({editorLen: edText.trim().length,
                                             bodyHas: body.includes(__MARK__),
                                             changed: body !== __PRE__});
                    })()
                """.replace("__MARK__", json.dumps(marker)).replace("__PRE__", json.dumps(pre)),
                "returnByValue": True})
            try:
                d = json.loads(st or "{}")
            except Exception:
                d = {}
            if d.get("editorLen", 1) == 0 and (d.get("bodyHas") or d.get("changed")):
                sent = True
                _dbg_doubao("send verified at stage-%d" % stage)
                break
            if stage == 2:
                # 升级:点发送按钮
                await call("Runtime.evaluate", {
                    "expression":
                        "(()=>{const b=[...document.querySelectorAll('button')]"
                        ".find(x=>{const a=(x.getAttribute('aria-label')||'')+(x.title||'');"
                        "return (/send|\\u53d1\\u9001/i.test(a))&&x.offsetParent!==null;});"
                        "if(b){b.click();return 'clicked';}return 'none';})()",
                    "returnByValue": True})
        if not sent:
            raise RuntimeError("豆包发送未生效(编辑器未清空或正文无变化)")

        # 6) 轮询回复(两级收集, 2026-11-30 自 magpie-community/doubao-work 移植):
        #    ① React fiber 直读 [data-testid=receive_message] 的
        #      content_blocks_v2(block_type 10000=文本/10040=思考,
        #      ext.is_finish=完成)——流式可靠,不受虚拟化影响;
        #    ② 兜底: body innerText 尾部+稳定判停(旧版本容器)。
        #    额度耗尽识别(「本月额度已用完」→429 语义, 含重置时间)。
        pre_tail = pre[-600:]
        busy_marks = ("\u6b63\u5728\u8c03\u5ea6\u8d44\u6e90", "\u6013\u4e2d",
                      "\u6b63\u5728\u6013\u8003", "\u751f\u6210\u4e2d")
        sent_at = time.time()
        deadline = time.time() + timeout
        best = ""
        last_len = -1
        stable = 0
        finished_ok = False
        judge = result_judge.TurnJudge(waiting_threshold=1, stable_threshold=3,
                                       check_candidate_markers=False)
        try:
            import desk_lock as _dl_w
            _wait_cm = _dl_w.wait_scope()
        except Exception:
            import contextlib as _cl_w
            _wait_cm = _cl_w.nullcontext()
        with _wait_cm:
            while time.time() < deadline:
                await asyncio.sleep(1.5)
                if _stop_event().is_set():
                    jr = judge.observe({"aborted": True, "streaming": False,
                                        "candidate_text": best})
                    if jr.get("status") == "stopped":
                        err = RuntimeError("豆包本轮已被手动终止输出")
                        err.stopped = True
                        err.partial_text = jr.get("text") or ""
                        raise err
                # ① fiber 直读(magpie doubao-work 移植): 必须看到**本轮新助手消息**
                #    (新 mid 或 receive_message 数量增加)才验 finished; 旧消息即使
                #    finished=true 也不能当本轮回复, 否则会在豆包仍生成时提前返回,
                #    下个任务 new_chat 就踩在仍在运行的任务上(S1/现场所见)。
                import os as _os
                try:
                    fv = await call("Runtime.evaluate", {"expression": FIBER_READ,
                                                         "returnByValue": True})
                    fd = json.loads(fv or "{}")
                except Exception:
                    fd = {}
                if fd.get("text") is not None and not fd.get("noMsg"):
                    txt = fd["text"]
                    if "额度已用完" in txt:
                        jr = judge.observe({
                            "streaming": False,
                            "error": "豆包额度已用完(订阅配额耗尽, 429 语义, 按北京时间重置)"})
                        if jr.get("status") == "failed":
                            raise RuntimeError(
                                "豆包额度已用完(订阅配额耗尽, 429 语义, 按北京时间重置)")
                    mid_now = fd.get("mid") or ""
                    count_now = int(fd.get("count") or 0)
                    new_msg = bool((mid_now and mid_now != pre_mid)
                                   or (count_now > pre_count))
                    elapsed = time.time() - sent_at
                    if new_msg and txt.strip() and fd.get("finished") \
                            and elapsed > 1.0:
                        jr = judge.observe(_doubao_turn_snapshot(
                            "", final=txt, streaming=False))
                        if jr.get("status") == "done":
                            best = jr.get("text") or txt
                            finished_ok = True
                            _dbg_doubao(
                                "fiber collect: %d chars (finished, new-message)"
                                % len(best))
                            break
                    if new_msg and txt.strip():
                        best = txt  # 流式中,持续刷新
                        judge.observe(_doubao_turn_snapshot(txt, streaming=True))
                    if _os.environ.get("DB_POLL_DEBUG"):
                        print("[poll] fiber len=%d fin=%s new=%s mid=%s count=%d elapsed=%.0f"
                              % (len(txt), fd.get("finished"), new_msg,
                                 mid_now[-8:], count_now, elapsed), flush=True)
                    continue
                # ② 兜底: innerText 尾部+稳定判停(旧版本)
                try:
                    await call("Runtime.evaluate", {"expression": _CONFIRM_JS,
                                                    "returnByValue": True})
                except Exception:
                    pass
                tail = str(await call("Runtime.evaluate", {
                    "expression": "document.body.innerText.slice(-800)",
                    "returnByValue": True}) or "")
                if _os.environ.get("DB_POLL_DEBUG"):
                    print("[poll] fallback tail=%d best=%d stable=%d"
                          % (len(tail), len(best), stable), flush=True)
                busy = any(b in tail for b in busy_marks)
                cand_tail = tail if (tail and tail != pre_tail) else ""
                if cand_tail and len(cand_tail) > len(best):
                    best = cand_tail
                jr = judge.observe(_doubao_turn_snapshot(
                    cand_tail, streaming=busy))
                if len(tail) == last_len and busy:
                    stable = 0  # 排队/思考期长度不变≠完成
                elif len(tail) == last_len:
                    stable += 1
                else:
                    stable = 0
                last_len = len(tail)
                if jr.get("status") == "done" and best and best != pre_tail \
                        and time.time() - sent_at > 15:
                    best = jr.get("text") or best
                    finished_ok = True
                    break
        if not finished_ok:
            jr = result_judge.timeout_result(best)
            if jr.get("status") == "uncertain" and (jr.get("text") or best):
                raise result_judge.PartialTimeout(
                    "豆包在 %ss 内未完成，仅采集到部分正文" % int(timeout),
                    partial_text=jr.get("text") or best,
                    error_code=jr.get("error_code") or "TIMEOUT",
                    uncertain=True)
            raise TimeoutError("豆包在 %ss 内未采集到回复" % int(timeout))
        low = best.lower()
        for mark in ("out of credits", "not enough credits", "额度不足",
                     "余额不足", "额度已用完"):
            if mark in low:
                raise RuntimeError("豆包额度不足(%s)" % mark)
        return best


_MODE_PROBE_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const R = e => e.getBoundingClientRect();
  // 2027-01-01: 工作页空任务时输入区/模型芯片在页面中部(不在底部), 不能
  // 再用底部位置过滤芯片; 芯片在对话页不存在, 是工作页的可靠特征。
  const inMsg = e => !!e.closest('[data-testid="receive_message"], [data-testid="send_message"], [class*="md-box-root"], [class*="message-list"]');
  const chips = [...document.querySelectorAll('button')].filter(e => {
    if (!vis(e) || inMsg(e)) return false;
    const t = (e.innerText || '').trim();
    const r = R(e);
    return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen|MiniMax|Step|MiMo)\s*[A-Za-z]?\s*[\d]/.test(t)
      && t.length < 40 && r.width > 40 && r.width < 400
      && r.height > 14 && r.height < 80
      && r.x > window.innerWidth * 0.2;
  });
  // 对话页输入区有「对话 / 快速 / 专家」按钮(空对话页可能在中部); 工作页
  // 没有这类按钮。只认主区域(x 不落在侧栏)避免误命中侧栏项。
  const dialogue = [...document.querySelectorAll('button')].some(e => {
    if (!vis(e)) return false;
    const t = (e.innerText || '').trim();
    const r = R(e);
    return ['对话', '快速', '专家'].includes(t)
      && r.x > window.innerWidth * 0.2
      && r.y > window.innerHeight * 0.3
      && r.width > 20 && r.width < 220 && r.height > 14 && r.height < 80;
  });
  return JSON.stringify({chip: chips.length > 0, dialogue: dialogue});
})()
"""


async def _probe_mode_async() -> str:
    import websockets
    async with websockets.connect(_chat_url(), open_timeout=8,
                                  max_size=10 * 1024 * 1024) as ws:
        await _doubao_focus_emulate(ws)
        await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                  "params": {"expression": _MODE_PROBE_JS,
                                             "returnByValue": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=8))
            if m.get("id") == 1:
                raw = ((m.get("result") or {}).get("result") or {}).get("value")
                try:
                    d = json.loads(raw or "{}")
                except Exception:
                    d = {}
                if d.get("chip"):
                    return "work"
                if d.get("dialogue"):
                    return "dialogue"
                return "unknown"


def page_mode() -> str:
    """当前豆包页面模式: work / dialogue / unknown（按真实页面特征回读）。"""
    try:
        return asyncio.run(_probe_mode_async())
    except Exception as e:
        _dbg_doubao("page_mode probe failed: %s" % str(e)[:80])
        return "unknown"


def _on_work_page() -> bool:
    return page_mode() == "work"


def ensure_work_page() -> bool:
    """确保停在「工作」页(有模型芯片); 不在就点「新工作任务」切过去。"""
    if _on_work_page():
        return True
    _dbg_doubao("不在工作页(对话页没有模型芯片), 切到新工作任务")
    ok = new_chat()
    for _ in range(6):
        if _on_work_page():
            return True
        time.sleep(1.0)
    _dbg_doubao("切工作页失败(ok=%s)" % ok)
    return _on_work_page()


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT,
                     skill: str | None = None,
                     keep_mode: str | None = None) -> str:
    """对外:投递任务并等待豆包回复。同步入口。

    skill: 先用斜杠菜单插入技能标签(真实按键), 再把 text 作为技能参数发送。
    keep_mode="对话": 保持在对话页发送，不强制切工作页(简单问答用)。
    """
    with _doubao_lock:
        ensure_doubao()
        # 用户可能停在「对话」页(没有模型芯片): 普通工作任务先切回工作页再投递
        if keep_mode != "对话":
            ensure_work_page()
        return asyncio.run(_doubao_send_async(text, timeout, skill=skill))


def send_and_collect_follow_up(text: str, timeout: float = POLL_TIMEOUT,
                               mode: str | None = None) -> str:
    """续聊(同一任务/同一页面): 保留任务所用模式，不新建对话框/不强制工作页。"""
    with _doubao_lock:
        ensure_doubao()
        if mode in ("对话", "工作"):
            want_mode = "work" if mode == "工作" else "dialogue"
            cur = "unknown"
            for _attempt in range(4):
                cur = page_mode()
                if cur == want_mode:
                    break
                time.sleep(0.6)
            if cur != want_mode:
                # 绝不能为了“对齐模式”点新对话/新工作任务: 那会新建会话,
                # 把同任务跟进拆成新任务; 直接拒绝盲发。
                raise RuntimeError(
                    "豆包当前不在「%s」模式页(实际=%s)，已拒绝续发以免新建任务"
                    % (mode, cur))
        return asyncio.run(_doubao_send_async(text, timeout))


# ---------------- 模型选择(v2,2026-11-25 真鼠标方案调通) ----------------
# 面板实测(输入框上方;点击芯片「模型名/低」弹出,行尾是计费倍率):
#   自动(小额免费) / 豆包 2.1 Lite(0.01x 限时优惠) / 豆包 2.1 Pro(0.65x,需订阅)
#   / DeepSeek V4.1 Flash(0.01x 限时优惠) / GLM 5.4(0.80x) / Qwen 4 Max(0.47x)
#   / Kimi K3.1 Pro(0.95x) / Kimi K3.1 Pro 高速(1.44x) / Kimi K3(1.48x)
#   / GLM 5.3(0.80x) / GLM 5.3 Flash(0.08x)
# 关键结论(逐条视觉截图验证):
#   1) React 校验 isTrusted:CDP 合成点击/JS click 点面板行全部无效,只有
#      SendInput 真鼠标生效(点 Pro 行即弹「升级豆包订阅」,证明事件到达)。
#   2) 坐标换算:physical = (window.screenX/Y + outer-inner 边框修正 + 视口xy) × dpr
#      (ClientToScreen 返回窗口原点而非视口原点,差一根标题栏高度,勿用)。
#   3) 芯片点击开面板需窗口前台;加面板探测(存在 0.xx 倍率行)+ 3 次重试。
#   4) 验证:点选后读回芯片文本(DOM),并配合截图目检。
DOUBAO_MODELS = {
    "auto": "\u81ea\u52a8",
    "\u81ea\u52a8": "\u81ea\u52a8",
    "lite": "\u8c46\u5305 2.1 Lite",
    "pro": "\u8c46\u5305 2.1 Pro",
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "ds flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "ds pro": "DeepSeek V4 Pro",
    "glm-5.4": "GLM 5.4",
    "glm-5.3": "GLM 5.3",
    "glm-5.3-flash": "GLM 5.3 Flash",
    "qwen-4-max": "Qwen 4 Max",
    "qwen4-max": "Qwen 4 Max",
    "qwen-3.8-max": "Qwen 3.8 Max",
    "qwen-3.8-flash": "Qwen 3.8 Flash",
    "kimi": "Kimi K3.1 Pro",
    "kimi-k3.1-pro": "Kimi K3.1 Pro",
    "kimi-k3.1-pro-highspeed": "Kimi K3.1 Pro \u9ad8\u901f",
    "kimi k3.1 pro \u9ad8\u901f": "Kimi K3.1 Pro \u9ad8\u901f",
    "kimi-k3": "Kimi K3",
    "minimax-m4": "MiniMax M4",
    "minimax": "MiniMax M4",
    "step-5": "Step 5",
    "step 5": "Step 5",
    "step": "Step 5",
    "mimo-v2.6-pro": "MiMo V2.6 Pro",
    "mimo-v2.6-flash": "MiMo V2.6 Flash",
    "mimo": "MiMo V2.6 Pro",
}

# 档位链(按性价比排序;切换失败/需订阅自动落到下一个):
#   simple → Lite 最省;medium → DS Flash(代码/推理强,当前 0.01x 促销);
#   complex → Qwen 4 Max(0.47x 综合强)→ Kimi(0.95x)→ DS Flash 兜底(免费可用)
DOUBAO_TIERS = {
    "simple": ["\u8c46\u5305 2.1 Lite", "DeepSeek V4.1 Flash"],
    "medium": ["DeepSeek V4.1 Flash", "GLM 5.3 Flash", "\u8c46\u5305 2.1 Lite"],
    "complex": ["Qwen 4 Max", "Kimi K3.1 Pro", "DeepSeek V4.1 Flash"],
}

_SUBSCRIBE_MARK = "\u5347\u7ea7\u8c46\u5305\u8ba2\u9605"  # 「升级豆包订阅」弹窗

_WIN_METRICS_JS = ("JSON.stringify({sx: window.screenX, sy: window.screenY,"
                   "ow: window.outerWidth, oh: window.outerHeight,"
                   "iw: window.innerWidth, ih: window.innerHeight,"
                   "dpr: window.devicePixelRatio})")

_CHIP_TEXT_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  // 2027-01-01: 不再限定视口下方 35%(豆包工作空任务页的模型芯片在页面中部);
  // 改为排除消息容器/侧栏, 仍只认输入区的模型芯片按钮(面板行是 div 不是 button)。
  const inMsg = e => !!e.closest('[data-testid="receive_message"], [data-testid="send_message"], [class*="md-box-root"], [class*="message-list"]');
  const hits = [...document.querySelectorAll('button')].filter(e => {
    if (!vis(e) || inMsg(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen|MiniMax|Step|MiMo)\s*[A-Za-z]?\s*[\d]/.test(t)
        && t.length < 40 && r.width > 40 && r.width < 400
        && r.height > 14 && r.height < 80
        && r.x > window.innerWidth * 0.2;
  });
  if (!hits.length) return '';
  hits.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width);
  return (hits[0].innerText || '').trim().replace(/\n/g, ' ');
})()
"""

_CHIP_XY_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  // 2027-01-01: 与 _CHIP_TEXT_JS 同步, 不限定底部, 排除消息容器/侧栏。
  const inMsg = e => !!e.closest('[data-testid="receive_message"], [data-testid="send_message"], [class*="md-box-root"], [class*="message-list"]');
  const hits = [...document.querySelectorAll('button')].filter(e => {
    if (!vis(e) || inMsg(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen|MiniMax|Step|MiMo)\s*[A-Za-z]?\s*[\d]/.test(t)
        && t.length < 40 && r.width > 40 && r.width < 400
        && r.height > 14 && r.height < 80
        && r.x > window.innerWidth * 0.2;
  });
  if (!hits.length) return null;
  hits.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
  const e = hits[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({text: (e.innerText || '').trim().replace(/\n/g, ' '),
                         x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2)});
})()
"""

_PANEL_OPEN_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const rows = [...document.querySelectorAll('div')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 150 || r.width > 600 || r.height < 20 || r.height > 90) return false;
    return /\d\.\d{1,2}x/.test((e.innerText || '').trim());
  });
  return rows.length > 0;
})()
"""

_FIND_ROW_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const NAME = __NAME__;
  const pick = (sel) => [...document.querySelectorAll(sel)].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 150 || r.width > 600 || r.height < 20 || r.height > 90) return false;
    const t = (e.innerText || '').trim().replace(/\s+/g, ' ');
    if (t === NAME) return true;
    if (!t.startsWith(NAME)) return false;
    const next = t.slice(NAME.length, NAME.length + 1);
    if (!next || !/\s/.test(next)) return false;
    const rest = t.slice(NAME.length).trim();
    // 允许价格/活动后缀（如 0.95x / 1214 更新 0.01x / 限时优惠），
    // 拒绝模型名继续后缀（Kimi K3.1 Pro 高速 / GLM 5.3 Flash）。
    return /^[\d¥$]/.test(rest)
        || /^(?:限时|免费|小额|升级|订阅|锁定|带锁|内测|专属|特惠|优惠|默认)/.test(rest);
  });
  // 优先可点击的 menuitem 外层；div 回落（旧版面板无 role）
  let rows = pick('[role="menuitem"]');
  if (!rows.length) rows = pick('div');
  if (!rows.length) return null;
  // 新版面板里同一行有多层容器(外层高度 30、内层 30): 取**最小**的那层,
  // 取最大会把整列容器当行, 中心点落到别的行/空白, 点了不生效(2026-12-12 实测)
  rows.sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    return (ra.height * ra.width) - (rb.height * rb.width);
  });
  const e = rows[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({vp_x: Math.round(r.x + r.width / 2),
                         vp_y: Math.round(r.y + r.height / 2),
                         text: (e.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 45)});
})()
"""

_CHIP_CLICK_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const inMsg = e => !!e.closest('[data-testid="receive_message"], [data-testid="send_message"], [class*="md-box-root"], [class*="message-list"]');
  const hits = [...document.querySelectorAll('button')].filter(e => {
    if (!vis(e) || inMsg(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen|MiniMax|Step|MiMo)\s*[A-Za-z]?\s*[\d]/.test(t)
        && t.length < 40 && r.width > 40 && r.width < 400
        && r.height > 14 && r.height < 80
        && r.x > window.innerWidth * 0.2;
  });
  if (!hits.length) return 'none';
  hits.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width);
  hits[0].click();
  return 'clicked';
})()
"""

_CLICK_ROW_JS = r"""
(() => {
  const vis = e => e.offsetParent !== null;
  const NAME = __NAME__;
  const rows = [...document.querySelectorAll('div,[role=menuitem]')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 150 || r.width > 600 || r.height < 20 || r.height > 90) return false;
    const t = (e.innerText || '').trim().replace(/\s+/g, ' ');
    if (t === NAME) return true;
    if (!t.startsWith(NAME)) return false;
    const next = t.slice(NAME.length, NAME.length + 1);
    if (!next || !/\s/.test(next)) return false;
    const rest = t.slice(NAME.length).trim();
    return /^[\d¥$]/.test(rest)
        || /^(?:限时|免费|小额|升级|订阅|锁定|带锁|内测|专属|特惠|优惠|默认)/.test(rest);
  });
  if (!rows.length) return 'none';
  rows.sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    return ra.height * ra.width - rb.height * rb.width;
  });
  rows[0].click();
  return 'clicked';
})()
"""

# 推理强度(2026-12-05, 2027-01-01 改版适配):
# 豆包/豆包工作改版后, 模型面板不再直接列出「推理强度」行, 而是 hover 模型行
# 弹「信息卡」, 卡内「推理强度 最高 ›」再 hover 展开二级菜单 低/中/高/极高/最高
# (部分模型另有一档「自动」) —— 模型之外的独立维度(用户点名要求可控)。
# 面板里当前模型行(滚动到可见); 名字后只允许价格/活动后缀, 拒绝子模型名后缀。
_EFFORT_MODEL_ROW_JS = r"""
(() => {
  const NAME = __NAME__;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => e.offsetParent !== null;
  const rows = [...document.querySelectorAll('[role=menuitem]')].filter(e => {
    if (!vis(e)) return false;
    const t = norm(e.innerText);
    if (t === NAME) return true;
    if (!t.startsWith(NAME)) return false;
    const rest = t.slice(NAME.length).trim();
    return /^[\d¥$]/.test(rest)
        || /^(?:限时|免费|小额|升级|订阅|锁定|带锁|内测|专属|特惠|优惠|默认)/.test(rest);
  });
  if (!rows.length) return JSON.stringify(null);
  rows.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
  const el = rows[0];
  el.scrollIntoView({block: 'nearest', inline: 'nearest'});
  const r = el.getBoundingClientRect();
  return JSON.stringify({text: norm(el.innerText), x: Math.round(r.x), y: Math.round(r.y),
                         w: Math.round(r.width), h: Math.round(r.height)});
})()
"""

# hover 模型行后的信息卡: 最小可见「推理强度」行 + 卡片容器矩形。
_EFFORT_CARD_JS = r"""
(() => {
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => e.offsetParent !== null;
  const rows = [...document.querySelectorAll('[role=menuitem]')].filter(e => {
    if (!vis(e)) return false;
    const t = norm(e.innerText);
    return /^推理强度/.test(t) && t.length < 40;
  });
  if (!rows.length) return JSON.stringify(null);
  rows.sort((a, b) => {
    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    return ra.width * ra.height - rb.width * rb.height;
  });
  const er = rows[0];
  let card = er;
  for (let d = 0; d < 8 && card.parentElement; d++) {
    card = card.parentElement;
    const r = card.getBoundingClientRect();
    const t = norm(card.innerText);
    if (r.width >= 180 && r.width <= 460 && r.height >= 80 && r.height <= 420
        && t.includes('推理强度')) break;
  }
  const cr = card.getBoundingClientRect();
  const rr = er.getBoundingClientRect();
  return JSON.stringify({
    card: {x: Math.round(cr.x), y: Math.round(cr.y), w: Math.round(cr.width), h: Math.round(cr.height)},
    effort: {text: norm(er.innerText), x: Math.round(rr.x), y: Math.round(rr.y),
             w: Math.round(rr.width), h: Math.round(rr.height)}
  });
})()
"""

# 二级菜单档位项: role=menuitem 且宽<220(主面板模型行宽 290、含「自动」行, 不会误命中)。
_EFFORT_OPT_JS = r"""
(() => {
  const LEVEL = __LEVEL__;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => e.offsetParent !== null;
  const items = [...document.querySelectorAll('[role=menuitem]')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    return norm(e.innerText) === LEVEL && r.width > 30 && r.width < 220
        && r.height > 16 && r.height < 70;
  });
  if (!items.length) return JSON.stringify(null);
  const r = items[0].getBoundingClientRect();
  return JSON.stringify({text: LEVEL, x: Math.round(r.x), y: Math.round(r.y),
                         w: Math.round(r.width), h: Math.round(r.height)});
})()
"""

# 元素级点击档位项(后台生效, 不动真实光标; 子菜单覆盖在主面板上方, 不能用坐标真点击)。
_EFFORT_OPT_CLICK_JS = r"""
(() => {
  const LEVEL = __LEVEL__;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => e.offsetParent !== null;
  const items = [...document.querySelectorAll('[role=menuitem]')].filter(e => {
    if (!vis(e)) return false;
    const r = e.getBoundingClientRect();
    return norm(e.innerText) === LEVEL && r.width > 30 && r.width < 220
        && r.height > 16 && r.height < 70;
  });
  if (!items.length) return JSON.stringify({ok: false, err: 'no-option'});
  items[0].click();
  return JSON.stringify({ok: true, level: LEVEL});
})()
"""


def _find_main_hwnd():
    """豆包主窗口句柄(最大可见窗口);Win32 EnumWindows。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    result = []

    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return True
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return True
            img = buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
            if img != _pf().process_image.lower():
                return True
        finally:
            kernel32.CloseHandle(h)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w, hh = r.right - r.left, r.bottom - r.top
        if w > 200 and hh > 200:
            result.append((hwnd, w * hh))
        return True

    user32.EnumWindows(enumproc(cb), 0)
    if not result:
        return None
    result.sort(key=lambda t: t[1], reverse=True)
    return result[0][0]


def _ensure_fg(hwnd) -> None:
    """把豆包主窗置于前台后才允许真实鼠标；失败必须抛错，绝不误点他窗。"""
    import ctypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if user32.GetForegroundWindow() == hwnd:
        return
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.45)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.35)
    if user32.GetForegroundWindow() == hwnd:
        return
    # 前台锁：把当前线程挂到当前前台线程与目标线程各一次（正确方向）
    cur = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tg_tid = user32.GetWindowThreadProcessId(hwnd, None)
    attached = []
    try:
        for tid in (fg_tid, tg_tid):
            if tid and tid != cur:
                if user32.AttachThreadInput(cur, tid, True):
                    attached.append(tid)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.3)
    finally:
        for tid in attached:
            try:
                user32.AttachThreadInput(cur, tid, False)
            except Exception:
                pass
    time.sleep(0.35)
    if user32.GetForegroundWindow() != hwnd:
        raise RuntimeError(
            "检测到用户操作：豆包窗口未能置前；已中止真实鼠标操作，避免误点其他窗口")


def _phys(mm: dict, vx, vy):
    """视口 CSS 坐标 → 物理屏幕坐标(边框修正 × dpr)。"""
    border = (mm["ow"] - mm["iw"]) / 2.0
    return (int((mm["sx"] + border + vx) * mm["dpr"]),
            int((mm["sy"] + (mm["oh"] - mm["ih"] - border) + vy) * mm["dpr"]))


def _real_click(px, py) -> None:
    """SendInput 级真实点击(mouse_event);React 只认 isTrusted 事件。"""
    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(px), int(py))
    time.sleep(0.4)
    ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.12)
    ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP


def _verify_key(name: str) -> str:
    """芯片读回验证用的判别词(豆包系模型同姓,取档位词)。"""
    if "Lite" in name:
        return "Lite"
    if name.endswith("Pro") and name.startswith("\u8c46\u5305"):
        return "Pro"
    return name.split()[0]


def _model_in_chip(chip: str, name: str) -> bool:
    """模型全名边界匹配：Kimi K3 不能命中 Kimi K3.1 Pro；
    Kimi K3.1 Pro 也不能命中 Kimi K3.1 Pro 高速（芯片后缀只允许思考强度/自动）。"""
    c = chip or ""
    n = name or ""
    if not n:
        return False
    i = c.lower().find(n.lower())
    while i >= 0:
        rest = c[i + len(n):].strip()
        if not rest or rest in ("低", "中", "高", "极高", "最高", "自动"):
            return True
        i = c.lower().find(n.lower(), i + 1)
    return False


def _resolve_doubao_model(name: str) -> str:
    key = (name or "").strip().lower()
    if key in DOUBAO_MODELS:
        return DOUBAO_MODELS[key]
    # 面板全名精确匹配（大小写不敏感）
    for full in set(DOUBAO_MODELS.values()):
        if key == full.lower():
            return full
    # 前缀匹配必须带边界，避免 Kimi K3 命中 Kimi K3.1 Pro
    for full in sorted(set(DOUBAO_MODELS.values()), key=len):
        f = full.lower()
        if f.startswith(key):
            rest = f[len(key):]
            if not rest or rest[0].isspace() or rest[0] in ".-":
                return full
    return name  # 允许直接传面板全名


def _named_doubao_model(text: str) -> str | None:
    """用户点名豆包模型(别名 → 面板全名);与 router 别名风格一致。"""
    t = (text or "").lower()
    if any(v in t for v in ("deepseek flash", "ds flash", "v4.1")):
        return "DeepSeek V4.1 Flash"
    if any(v in t for v in ("glm flash", "glm5.3 flash")):
        return "GLM 5.3 Flash"
    if ("qwen" in t) or ("\u901a\u4e49" in text):
        return "Qwen 4 Max"
    if "kimi" in t:
        return "Kimi K3.1 Pro"
    if "minimax" in t or "m4" in t:
        return "MiniMax M4"
    if "mimo" in t:
        return "MiMo V2.6 Flash" if "flash" in t else "MiMo V2.6 Pro"
    if "step" in t:
        return "Step 5"
    if any(v in t for v in ("glm5.4", "glm 5.4")):
        return "GLM 5.4"
    if any(v in t for v in ("glm", "glm5.3")):
        return "GLM 5.3"
    if ("\u514d\u8d39" in text) or ("lite" in t):
        return "\u8c46\u5305 2.1 Lite"
    if ("pro" in t) and ("\u8c46\u5305" in text or "doubao" in t):
        return "\u8c46\u5305 2.1 Pro"
    return None


def model_chain_for(text: str, complexity: str = "simple") -> list:
    """豆包模型档位链:点名优先,否则按复杂度档,含兜底顺序。"""
    named = _named_doubao_model(text)
    if named:
        chain = [named]
        for m in DOUBAO_TIERS.get(complexity, DOUBAO_TIERS["simple"]):
            if m not in chain:
                chain.append(m)
        return chain
    return list(DOUBAO_TIERS.get(complexity, DOUBAO_TIERS["simple"]))


async def _switch_model_async(full_name: str) -> str:
    """CDP-first 切换豆包模型; 成功返回 "verified:<芯片文本>"。

    2026-12-19 实测: CDP Input.dispatchMouseEvent 可后台点开模型面板, 元素级
    `.click()` 可后台点中模型行。真实鼠标只在目标窗口**已在前台**时兜底,
    绝不再为切模型抢用户焦点。
    """
    import websockets
    hwnd = _find_main_hwnd()
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        await _doubao_focus_emulate(ws)
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                except asyncio.TimeoutError:
                    return None
                if m.get("id") == eid[0]:
                    return (m.get("result") or {}).get("result", {}).get("value")
            return None

        async def ev(expr):
            return await call("Runtime.evaluate",
                              {"expression": expr, "returnByValue": True})

        async def cdp_click(vx, vy, settle: float = 0.12):
            for typ in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": typ, "x": float(vx), "y": float(vy),
                            "button": "left", "clickCount": 1})
                await asyncio.sleep(settle)

        def fg_is_target() -> bool:
            try:
                import ctypes
                return bool(hwnd) and int(ctypes.windll.user32.GetForegroundWindow()) == int(hwnd)
            except Exception:
                return False

        mm = json.loads(await ev(_WIN_METRICS_JS) or "{}")
        if not mm.get("ow"):
            mm = {}

        async def esc_panel():
            """Escape 关面板/子菜单,保证每次尝试都从干净状态开始(实测教训:
            面板开着时芯片点击点落在面板内部,toggle 行为混沌还会误选模型行)。"""
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent",
                           {"type": typ, "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
            await asyncio.sleep(0.8)

        # 已是目标档 → 直接返回
        cur = await ev(_CHIP_TEXT_JS)
        if cur and _model_in_chip(str(cur), full_name):
            _dbg_doubao("model already %s" % cur)
            return "already:%s" % cur

        await esc_panel()

        # 1) CDP 点芯片开面板(无 OS 焦点输入); 刚新建任务时芯片延迟渲染,轮询等
        xy = None
        for _ in range(8):
            xy = await ev(_CHIP_XY_JS)
            if xy:
                break
            await asyncio.sleep(1.5)
        if not xy:
            raise RuntimeError("未找到豆包模型选择器芯片")
        c0 = json.loads(xy)
        opened = False
        for attempt in range(3):
            await esc_panel()
            # 刷新芯片坐标(布局可能随加载变化)
            fresh_xy = await ev(_CHIP_XY_JS)
            if fresh_xy:
                try:
                    c0 = json.loads(fresh_xy)
                except Exception:
                    pass
            await cdp_click(c0["x"], c0["y"])
            await asyncio.sleep(1.8)
            if await ev(_PANEL_OPEN_JS) is True:
                opened = True
                _dbg_doubao("panel open via cdp (attempt %d)" % (attempt + 1))
                break
            # JS 元素级 click 兜底(仍不碰 OS 焦点)
            try:
                if await ev(_CHIP_CLICK_JS) == "clicked":
                    await asyncio.sleep(1.8)
                    if await ev(_PANEL_OPEN_JS) is True:
                        opened = True
                        _dbg_doubao("panel open via js (attempt %d)" % (attempt + 1))
                        break
            except Exception:
                pass
            # 真实鼠标兜底: 仅当豆包本来就是前台(用户正在用),绝不抢焦点
            if fg_is_target() and mm.get("ow"):
                px, py = _phys(mm, c0["x"], c0["y"])
                await esc_panel()
                _real_click(px, py)
                await asyncio.sleep(2.2)
                if await ev(_PANEL_OPEN_JS) is True:
                    opened = True
                    _dbg_doubao("panel open via real click (attempt %d)" % (attempt + 1))
                    break
            await asyncio.sleep(1.0)
        if not opened:
            raise RuntimeError("豆包模型面板未能打开(后台 CDP 重试 3 次; 未抢前台)")

        # 等面板行渲染稳定
        await asyncio.sleep(0.6)

        # 2) 找目标行(视口坐标)
        row = None
        for _ in range(4):
            row = await ev(_FIND_ROW_JS.replace("__NAME__", json.dumps(full_name)))
            if row:
                break
            await asyncio.sleep(0.5)
        if not row:
            await esc_panel()
            raise RuntimeError("豆包模型列表里没有 %s" % full_name)
        rd = json.loads(row)

        # 3) 点行: 元素级 click 后台生效(2026-12-19 实测);
        #    没生效再试 CDP 鼠标点行, 最后仅在前台时真实鼠标兜底
        res = await ev(_CLICK_ROW_JS.replace("__NAME__", json.dumps(full_name)))
        await asyncio.sleep(2.0)
        chip_now = str(await ev(_CHIP_TEXT_JS) or "")
        if res != "clicked" or not _model_in_chip(chip_now, full_name):
            await cdp_click(rd["vp_x"], rd["vp_y"])
            await asyncio.sleep(1.8)
            chip_now = str(await ev(_CHIP_TEXT_JS) or "")
        if not _model_in_chip(chip_now, full_name) and fg_is_target() and mm.get("ow"):
            rpx, rpy = _phys(mm, rd["vp_x"], rd["vp_y"])
            _real_click(rpx, rpy)
            await asyncio.sleep(2.5)  # 兜底: 真实鼠标点行中心(旧版面板)

        # 4) 订阅墙检测(点选需订阅模型会弹「升级豆包订阅」)
        body = str(await call("Runtime.evaluate", {
            "expression": "(document.body.innerText||'').includes(%s)"
                          % json.dumps(_SUBSCRIBE_MARK), "returnByValue": True}) or "")
        if body == "True":
            await esc_panel()
            raise RuntimeError("%s 需升级豆包订阅(当前账号不可用)" % full_name)

        # 5) 读回芯片验证(最多 4 次)
        txt = ""
        for _ in range(4):
            chk = await ev(_CHIP_TEXT_JS)
            txt = str(chk or "")
            if _model_in_chip(txt, full_name):
                _dbg_doubao("model VERIFIED: %s (clicked %s)" % (txt, rd["text"]))
                return "verified:" + txt
            await asyncio.sleep(1)
        await esc_panel()
        raise RuntimeError("豆包模型切换未生效(仍为 %s)" % (txt or "未知"))


def select_model(name: str = DOUBAO_CHEAPEST) -> str:
    """对外:切换豆包模型档。支持别名(lite/pro/ds flash/kimi/qwen/glm...)
    或面板全名;需订阅的档位抛 RuntimeError(含「订阅」字样)。"""
    with _doubao_lock:
        ensure_doubao()
        return asyncio.run(_switch_model_async(_resolve_doubao_model(name)))


def select_model_chain(text: str, complexity: str = "simple") -> str | None:
    """对外:按点名/复杂度依次尝试档位链,返回实际生效的模型全名。

    全部失败返回 None(不抛,不阻断投递——豆包保持当前档也能干活)。
    按上下文择模(2026-12-13): 装不下这段文本的档位(超过实测失败点/模型上下文)
    直接跳过不去点 —— 比如 40 万字时 Lite 实测答非所问, 顺延到链内下一个。
    """
    chain = model_chain_for(text, complexity)
    try:
        import model_catalog
        chain = model_catalog.order_by_fit("doubao", chain, text) or chain
    except Exception:
        pass
    last_err = ""
    for m in chain:
        try:
            r = select_model(m)
            _dbg_doubao("chain -> %s (%s)" % (m, r))
            return m
        except Exception as e:
            last_err = str(e)
            _dbg_doubao("chain skip %s: %s" % (m, e))
            continue
    _dbg_doubao("chain all failed: %s" % last_err)
    return None


# ---------------- 推理强度(2026-12-05, M-7; 2027-01-01 信息卡改版) ----------------
# 信息卡内「推理强度 ›」二级菜单 低/中/高/极高/最高(部分模型多一档 自动)
# —— 模型之外的独立维度(用户点名要可控)。
_EFFORT_LEVELS = {"auto": "自动", "low": "低", "medium": "中", "high": "高",
                  "ultra": "极高", "max": "最高"}
_EFFORT_SUFFIXES = ("自动", "低", "中", "高", "极高", "最高")


def _effort_chip_parts(chip: str) -> tuple:
    """芯片文本 → (模型名, 当前档位中文); 档位后缀只认最后一词。"""
    parts = [p for p in (chip or "").split() if p]
    if len(parts) >= 2 and parts[-1] in _EFFORT_SUFFIXES:
        return " ".join(parts[:-1]), parts[-1]
    return " ".join(parts), None


async def _select_effort_async(effort: str) -> str:
    """CDP-first 切豆包推理强度档; 成功返回 "verified:<芯片文本>"。
    面板用 CDP 打开, 档位用元素级 PointerEvent 点击(不移动真实光标/不抢焦点)。"""
    import websockets
    level = _EFFORT_LEVELS.get((effort or "").lower())
    if not level:
        raise RuntimeError("不支持的推理强度档: %s(可选 auto/low/medium/high/ultra/max)"
                           % effort)
    _t0 = time.monotonic()
    hwnd = _find_main_hwnd()
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        await _doubao_focus_emulate(ws)
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                try:
                    m = json.loads(await asyncio.wait_for(ws.recv(),
                                                          timeout=10))
                except asyncio.TimeoutError:
                    return None
                if m.get("id") == eid[0]:
                    return (m.get("result") or {}).get("result", {}).get("value")
            return None

        async def ev(expr, await_promise: bool = False):
            return await call("Runtime.evaluate",
                              {"expression": expr, "returnByValue": True,
                               "awaitPromise": await_promise})

        async def cdp_click(vx, vy, settle: float = 0.12):
            for typ in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": typ, "x": float(vx), "y": float(vy),
                            "button": "left", "clickCount": 1})
                await asyncio.sleep(settle)

        async def mouse_move(vx, vy):
            """CDP 视口鼠标移动(只触发页内 hover, 不移动系统光标/不抢焦点)。"""
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseMoved", "x": float(vx), "y": float(vy)})

        async def move_steps(x0, y0, x1, y1, steps=6, dt=0.03):
            for i in range(1, steps + 1):
                await mouse_move(x0 + (x1 - x0) * i / steps,
                                 y0 + (y1 - y0) * i / steps)
                await asyncio.sleep(dt)

        def fg_is_target() -> bool:
            try:
                import ctypes
                return bool(hwnd) and int(ctypes.windll.user32.GetForegroundWindow()) == int(hwnd)
            except Exception:
                return False

        mm = json.loads(await ev(_WIN_METRICS_JS) or "{}")
        if not mm.get("ow"):
            mm = {}

        async def esc_panel():
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent",
                           {"type": typ, "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
            await asyncio.sleep(0.8)

        await esc_panel()

        # 1) CDP 点芯片开模型面板(不抢焦点; 芯片晚到时轮询)
        xy = None
        for _ in range(8):
            xy = await ev(_CHIP_XY_JS)
            if xy:
                break
            await asyncio.sleep(1.5)
        if not xy:
            raise RuntimeError("未找到豆包模型选择器芯片")
        c0 = json.loads(xy)
        opened = False
        for attempt in range(3):
            await esc_panel()
            fresh_xy = await ev(_CHIP_XY_JS)
            if fresh_xy:
                try:
                    c0 = json.loads(fresh_xy)
                except Exception:
                    pass
            await cdp_click(c0["x"], c0["y"])
            await asyncio.sleep(1.8)
            if await ev(_PANEL_OPEN_JS) is True:
                opened = True
                break
            try:
                if await ev(_CHIP_CLICK_JS) == "clicked":
                    await asyncio.sleep(1.8)
                    if await ev(_PANEL_OPEN_JS) is True:
                        opened = True
                        break
            except Exception:
                pass
            if fg_is_target() and mm.get("ow"):
                px, py = _phys(mm, c0["x"], c0["y"])
                await esc_panel()
                _real_click(px, py)
                await asyncio.sleep(2.2)
                if await ev(_PANEL_OPEN_JS) is True:
                    opened = True
                    break
            await asyncio.sleep(1.0)
        if not opened:
            raise RuntimeError("豆包模型面板未能打开(后台 CDP 重试 3 次; 未抢前台)")
        await asyncio.sleep(0.6)
        _dbg_doubao("effort[%s] panel ready (%.1fs)"
                    % (level, time.monotonic() - _t0))

        # 2) 2027-01-01 改版: 「推理强度」在 hover 模型行弹出的信息卡里。
        #    先读芯片拿当前模型名(去档位后缀), 再在面板里定位该模型行。
        chip_now = ""
        for _ in range(3):
            chip_now = str(await ev(_CHIP_TEXT_JS) or "")
            if chip_now:
                break
            await asyncio.sleep(0.5)
        model_name, cur_chip = _effort_chip_parts(chip_now)
        if cur_chip == level:
            await esc_panel()
            _dbg_doubao("effort already %s" % chip_now)
            return "already:%s" % chip_now
        if not model_name or model_name == "自动":
            await esc_panel()
            raise RuntimeError("当前为自动路由模型, 没有可切换的推理强度档")

        last_err = ""
        for attempt in range(2):
            if attempt:
                # 第二次尝试: 重开面板，从干净状态开始
                await esc_panel()
                for _ in range(3):
                    await esc_panel()
                    fresh_xy = await ev(_CHIP_XY_JS)
                    if not fresh_xy:
                        continue
                    try:
                        c0 = json.loads(fresh_xy)
                    except Exception:
                        continue
                    await cdp_click(c0["x"], c0["y"])
                    await asyncio.sleep(1.8)
                    if await ev(_PANEL_OPEN_JS) is True:
                        break
                    try:
                        if await ev(_CHIP_CLICK_JS) == "clicked":
                            await asyncio.sleep(1.8)
                            if await ev(_PANEL_OPEN_JS) is True:
                                break
                    except Exception:
                        pass
                    await asyncio.sleep(0.8)
                if await ev(_PANEL_OPEN_JS) is not True:
                    raise RuntimeError("豆包模型面板未能打开(后台 CDP 重试 3 次; 未抢前台)")
                await asyncio.sleep(0.6)

            # 面板里找当前模型行(必要时滚动到可见)
            row = None
            for _ in range(4):
                raw = await ev(_EFFORT_MODEL_ROW_JS.replace(
                    "__NAME__", json.dumps(model_name)))
                if raw:
                    row = json.loads(raw)
                    break
                await asyncio.sleep(0.5)
            if not row:
                await esc_panel()
                last_err = "豆包模型列表里找不到当前模型 %s" % model_name
                continue
            await asyncio.sleep(0.25)
            raw = await ev(_EFFORT_MODEL_ROW_JS.replace(
                "__NAME__", json.dumps(model_name)))
            if raw:
                row = json.loads(raw)
            rx, ry = row["x"] + row["w"] / 2.0, row["y"] + row["h"] / 2.0

            # 3) hover 当前模型行 → 等信息卡(悬停意图延迟 ~0.8s;
            #    挪到位后保持静止轮询, 反复微移会重置计时)
            card = None
            for _hover in range(3):
                await mouse_move(rx - 9, ry)
                await asyncio.sleep(0.12)
                await mouse_move(rx, ry)
                for _ in range(12):
                    await asyncio.sleep(0.3)
                    raw = await ev(_EFFORT_CARD_JS)
                    if raw:
                        card = json.loads(raw)
                        break
                if card:
                    break
            if not card:
                await esc_panel()
                last_err = "模型面板里没有「推理强度」项"
                continue
            effort_txt = str((card.get("effort") or {}).get("text") or "")
            _dbg_doubao("effort[%s] card %s attempt=%d (%.1fs)"
                        % (level, effort_txt or "-", attempt + 1,
                           time.monotonic() - _t0))
            cur_txt = effort_txt.split()[-1] if effort_txt.split() else ""
            if cur_txt == level:
                await esc_panel()
                _dbg_doubao("effort already %s" % effort_txt)
                return "already:%s" % effort_txt

            # 4) 真实指针(CDP) 沿信息卡右缘移入「推理强度」行 → 展开二级菜单。
            #    卡在面板左侧紧邻; 先同行水平移出面板, 再沿卡片右缘竖移到该行,
            #    最后左移入行 —— 不经过其它模型行(否则信息卡会切到别的模型)。
            c, e = card["card"], card["effort"]
            ex = e["x"] + e["w"] - 24
            ey = e["y"] + e["h"] / 2.0
            if c["x"] + c["w"] <= row["x"] + 8:
                hinge = min(c["x"] + c["w"] - 2, row["x"] - 4)
            else:
                hinge = max(c["x"] + 2, row["x"] + row["w"] + 4)
            ok_path = False
            for _path in range(2):
                # 分步移动(实测: 单次跳跃会直接丢卡/不展开子菜单):
                # 同一行左移到卡片右缘 → 沿右缘竖移到目标行 → 左移入行。
                await mouse_move(rx - 9, ry)
                await asyncio.sleep(0.1)
                await move_steps(rx - 9, ry, hinge, ry, 5, 0.03)
                await asyncio.sleep(0.1)
                if not await ev(_EFFORT_CARD_JS):
                    _dbg_doubao("effort[%s] card lost at hinge (%.1fs)"
                                % (level, time.monotonic() - _t0))
                    await mouse_move(rx, ry)
                    await asyncio.sleep(1.4)
                    continue
                if abs(ey - ry) > 1:
                    steps = max(3, int(abs(ey - ry) / 12) + 1)
                    await move_steps(hinge, ry, hinge, ey, steps, 0.02)
                await move_steps(hinge, ey, ex, ey, 6, 0.03)
                ok_path = True
                break
            if not ok_path:
                await esc_panel()
                last_err = "推理强度信息卡未能保持展开"
                continue

            # 5) 等二级菜单出现 → 元素级点击目标档位(后台生效; 子菜单覆盖在
            #    主面板上方, 坐标真点击若子菜单已收会误选下面的模型行)。
            opt = None
            for _ in range(8):
                await asyncio.sleep(0.25)
                raw = await ev(_EFFORT_OPT_JS.replace(
                    "__LEVEL__", json.dumps(level)))
                if raw:
                    opt = json.loads(raw)
                    break
            _dbg_doubao("effort[%s] option=%s (%.1fs)"
                        % (level, bool(opt), time.monotonic() - _t0))
            if not opt:
                await esc_panel()
                last_err = "推理强度里没有「%s」档(菜单未展开或当前模型不支持)" % level
                continue
            cr = await ev(_EFFORT_OPT_CLICK_JS.replace(
                "__LEVEL__", json.dumps(level)))
            cr_d = cr if isinstance(cr, dict) else json.loads(cr or "{}")
            _dbg_doubao("effort[%s] clicked %s (%.1fs)"
                        % (level, cr_d, time.monotonic() - _t0))
            await asyncio.sleep(1.6)
            await esc_panel()
            if await ev(_PANEL_OPEN_JS) is True:
                await esc_panel()

            # 6) 回读芯片验证(芯片末词 = 档位名)
            txt = ""
            for _ in range(6):
                txt = str(await ev(_CHIP_TEXT_JS) or "")
                _m, _lv = _effort_chip_parts(txt)
                if _lv == level:
                    _dbg_doubao("effort VERIFIED: %s (%s)" % (txt, level))
                    return "verified:" + txt
                await asyncio.sleep(1.0)
            last_err = "豆包推理强度切换未生效(芯片仍为 %s, 点击 %s)" % (
                txt or "未知", cr_d)
        raise RuntimeError(last_err or "豆包推理强度切换未生效")


_EFFORT_ZH = {"auto": "自动", "low": "低", "medium": "中", "high": "高",
              "ultra": "极高", "max": "最高"}
_EFFORT_EN = {v: k for k, v in _EFFORT_ZH.items()}


def _read_chip_text() -> str:
    """读输入区模型芯片文本(形如「豆包 2.1 Lite 高」); 读不到返回空串。"""
    async def _go():
        import websockets
        url = _chat_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps(
                {"id": 1, "method": "Runtime.evaluate",
                 "params": {"expression": _CHIP_TEXT_JS,
                            "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if m.get("id") == 1:
                    res = (m.get("result") or {}).get("result") or {}
                    return str(res.get("value") or "")
    try:
        return asyncio.run(_go()).strip()
    except Exception:
        return ""


def product_params(model: str | None = None) -> dict:
    """读豆包当前模型 + 推理强度(2026-12-13 补齐)。

    豆包的「思考强度」就是芯片后缀(低/中/高/极高/最高); 上下文与 Max 不支持。
    """
    with _doubao_lock:
        ensure_doubao()
        chip = _read_chip_text()
    parts = [p for p in chip.split() if p]
    cur = parts[-1] if parts and parts[-1] in _EFFORT_EN else None
    name = " ".join(parts[:-1]) if cur else chip
    return {"model": model or name or chip,
            "chip": chip,
            "context": {"supported": False},
            "thinking": {"supported": True, "current": cur,
                         "levels": list(_EFFORT_ZH.values())},
            "max": {"supported": False}}


def select_thinking_level(level: str, model: str | None = None) -> dict:
    """切豆包推理强度(接受中文档位「低/中/高/极高/最高」)。"""
    zh = (level or "").strip()
    en = _EFFORT_EN.get(zh)
    if not en:
        # 兼容调用方直接传英文档位
        en = zh.lower() if zh.lower() in _EFFORT_ZH else None
        zh = _EFFORT_ZH.get(en or "", zh)
    if not en:
        raise RuntimeError("豆包不认识的推理档位: %s" % level)
    res = select_effort(en)
    return {"model": model or "", "thinking": {"current": zh,
                                               "changed": True,
                                               "result": res}}


def select_effort(effort: str = "medium") -> str:
    """对外:切换豆包推理强度(low/medium/high/ultra/max → 低/中/高/极高/最高)。
    同步入口;失败抛 RuntimeError。"""
    with _doubao_lock:
        ensure_doubao()
        return asyncio.run(_select_effort_async(effort))


# ---------------- 新任务(任务隔离, 2026-12-12) ----------------
# 新版豆包把「对话」和「工作」分成两套页面:
#   · 对话页(新对话/普通聊天): 右下角只有「快速/专家」, **没有模型芯片**;
#   · 工作页(新工作任务): 保留完整模型列表 + 推理强度(本轮实测可切换)。
# 所以新任务必须点「新工作任务」, 否则切不了模型(2026-12-12 实测: 点新对话后
# 所有 select_model 都报「未找到模型选择器芯片」)。
_NEW_CHAT_ITEM_JS = r"""
  (() => {
    const vis = e => { const r = e.getBoundingClientRect();
      return r.width > 20 && r.height > 10; };
    const pick = (prefix) => [...document.querySelectorAll('[class*="sidebar_nav_item"]')]
      .filter(e => vis(e) && (e.innerText || '').trim().startsWith(prefix));
    const els = pick('新工作任务').length ? pick('新工作任务') : pick('新对话');
    if (!els.length) return null;
    const r = els[0].getBoundingClientRect();
    return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                           text: (els[0].innerText || '').trim().slice(0, 12)});
  })()
"""

_NEW_CHAT_DIALOGUE_ITEM_JS = r"""
  (() => {
    const vis = e => { const r = e.getBoundingClientRect();
      return r.width > 20 && r.height > 10; };
    const els = [...document.querySelectorAll('[class*="sidebar_nav_item"]')]
      .filter(e => vis(e) && (e.innerText || '').trim().startsWith('新对话'));
    const fallback = els.length ? els : [...document.querySelectorAll('[class*="sidebar_nav_item"]')]
      .filter(e => vis(e) && (e.innerText || '').trim().startsWith('新工作任务'));
    if (!fallback.length) return null;
    const r = fallback[0].getBoundingClientRect();
    return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                           text: (fallback[0].innerText || '').trim().slice(0, 12)});
  })()
"""

_CHIP_TEXT_SHORT_JS = r"""
  (() => {
    const vis = e => e.offsetParent !== null;
    const inMsg = e => !!e.closest('[data-testid="receive_message"], [data-testid="send_message"], [class*="md-box-root"], [class*="message-list"]');
    const hits = [...document.querySelectorAll('button')].filter(e => {
      if (!vis(e) || inMsg(e)) return false;
      const t = (e.innerText || '').trim();
      const r = e.getBoundingClientRect();
      return /(\u8c46\u5305|DeepSeek|GLM|Kimi|Qwen|MiniMax|Step|MiMo)\s*[A-Za-z]?\s*[\d]/.test(t)
          && t.length < 40 && r.width > 40 && r.width < 400
          && r.height > 14 && r.height < 80
          && r.x > window.innerWidth * 0.2;
    });
    return hits.length ? (hits[0].innerText || '').trim().replace(/\n/g, ' ') : '';
  })()
"""

_CHAT_STATE_JS = ("JSON.stringify({href: location.href,"
                  " msgs: document.querySelectorAll('.md-box-root').length,"
                  " chip: " + _CHIP_TEXT_SHORT_JS + "})")


async def _new_chat_async(kind: str = "work") -> bool:
    import websockets
    url = _chat_url()
    item_js = _NEW_CHAT_ITEM_JS if kind != "dialogue" else _NEW_CHAT_DIALOGUE_ITEM_JS
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        await _doubao_focus_emulate(ws)
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == eid[0]:
                    return (m.get("result") or {}).get("result", {}).get("value")

        async def ev(expr):
            return await call("Runtime.evaluate",
                              {"expression": expr, "returnByValue": True})

        before = json.loads(await ev(_CHAT_STATE_JS) or "{}")

        async def find_item():
            # 应用刚重启/页面加载中时侧栏还没渲染，不能一次拿不到就放弃
            for _ in range(15):
                try:
                    xy = await ev(item_js)
                except Exception:
                    xy = None
                if xy:
                    return json.loads(xy)
                await asyncio.sleep(0.8)
            return None

        for _ in range(3):
            p = await find_item()
            if not p:
                return False
            for typ in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": typ, "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
            await asyncio.sleep(1.8)

            async def fresh() -> bool:
                after = json.loads(await ev(_CHAT_STATE_JS) or "{}")
                try:
                    mp = json.loads(await ev(_MODE_PROBE_JS) or "{}")
                except Exception:
                    mp = {}
                # 新任务页判据: 没有消息 + 真实页面特征（工作页有模型芯片；
                # 对话页有底部「对话/快速」按钮且无芯片）。加载中的空白页两者皆无，
                # 必须等真正就绪，避免把加载态误判成切换成功。
                if kind == "dialogue":
                    return bool(mp.get("dialogue")) and not bool(mp.get("chip")) \
                        and after.get("msgs") == 0
                return bool(mp.get("chip") or after.get("chip")) \
                    and after.get("msgs") == 0

            if await fresh():
                return True
            # CDP 点击没生效 → JS 元素级点击兜底(仍不碰焦点)
            try:
                await ev("(()=>{const e=document.elementFromPoint(%d,%d);"
                         "if(!e)return 'none';e.click();return 'clicked';})()"
                         % (int(p["x"]), int(p["y"])))
                await asyncio.sleep(1.8)
                if await fresh():
                    return True
            except Exception:
                pass
            # 真实鼠标只作最后兜底, 且仅当豆包本来就在前台(绝不抢焦点)
            hwnd = _find_main_hwnd()
            if not hwnd:
                continue
            try:
                import ctypes
                if int(ctypes.windll.user32.GetForegroundWindow()) != int(hwnd):
                    continue
            except Exception:
                continue
            mm = json.loads(await ev(_WIN_METRICS_JS) or "{}")
            if not mm.get("ow"):
                continue
            px, py = _phys(mm, p["x"], p["y"])
            _real_click(px, py)
            await asyncio.sleep(1.8)
            if await fresh():
                return True
        return False


def new_chat() -> bool:
    """开一个全新的工作页任务(带模型芯片), 用于任务隔离。

    点「新工作任务」而不是「新对话」: 新对话是聊天页, 没有模型选择器。
    判据 = 页面没有消息 且 模型芯片已出现。
    """
    try:
        return bool(asyncio.run(_new_chat_async("work")))
    except Exception as e:
        _dbg_doubao("new_chat failed: %s" % str(e)[:100])
        return False


def new_chat_dialogue() -> bool:
    """开一个全新的「对话」页聊天(无模型芯片, 适合简单问答)。"""
    try:
        return bool(asyncio.run(_new_chat_async("dialogue")))
    except Exception as e:
        _dbg_doubao("new_chat_dialogue failed: %s" % str(e)[:100])
        return False


def set_mode(mode: str) -> str:
    """切换豆包「对话 / 工作」页面模式（功能信号回读校验）。"""
    raw = str(mode or "").strip()
    norm = {"chat": "对话", "对话": "对话", "simple": "对话", "简单": "对话",
            "work": "工作", "工作": "工作", "complex": "工作", "复杂": "工作",
            "auto": "工作", "自动": "工作"}.get(raw.lower(), raw)
    if norm not in ("对话", "工作"):
        raise RuntimeError("豆包模式只支持 对话/工作: %s" % raw[:40])

    async def _go():
        import websockets
        want = "work" if norm == "工作" else "dialogue"
        last = "unknown"
        for _attempt in range(4):
            try:
                last = await _probe_mode_async()
            except Exception:
                last = "unknown"
            if last == want:
                return "already:" + norm
            # 2026-12-19 实机: 豆包刚重启/页面加载中时 probe 是 unknown，不能把
            # “无芯片”误判为对话页；必须点导航项并等真实页面特征就绪后再复核。
            try:
                ok = await _new_chat_async(want)
            except Exception:
                ok = False
            if ok:
                await asyncio.sleep(0.6)
                try:
                    last = await _probe_mode_async()
                except Exception:
                    last = "unknown"
                if last == want:
                    return "verified:" + norm
            await asyncio.sleep(0.8)
        raise RuntimeError(
            "豆包模式切换未生效(仍不满足 %s 的页面特征; 实际=%s)" % (norm, last))

    return asyncio.run(_go())


# ---------------- 每日签到(接口型) ----------------
# 2026-12-29：按 Magpie 豆包工作插件（magpie-community/plugins packages/doubao-work）
# 的无状态请求策略重写（只借页面内 fetch + 公共 query 逻辑；不建独立 profile、
# 不读取/保存 cookie 或 token）：
#   1) 等页面自己发出带 runtime_version 的 /alice/ 请求（最多 15s；冷启动通常 ~6s）；
#   2) 只复制它的公共 query，删掉 msToken / a_bogus（旧签名与请求绑定，复用易报 710010702）；
#   3) 先读 /alice/ug/campaign/v3/detail/ 的 daily_signin 任务状态，未签才按一次
#      /alice/ug/campaign/landing/checkin（body '{}'）；
#   4) 无 daily_signin 时再走 landing/get + landing/checkin 兜底；
#   5) 710010702 视为“请求/query 未被识别（可稍后重试）”，不误判为账号无入口。
_CHECKIN_JS = r"""
  (async () => {
    const sleep = ms => new Promise(r => setTimeout(r, ms));
    const ownQuery = () => {
      const urls = performance.getEntriesByType('resource').map(e => e.name)
        .filter(u => u.startsWith('https://www.doubao.com/') && u.includes('?'));
      const own = u => /[?&]device_id=/.test(u) && /[?&]aid=/.test(u) && /[?&]runtime_version=/.test(u);
      const found = urls.filter(u => u.includes('/alice/') && own(u)).pop() || urls.filter(own).pop() || '';
      if (!found) return '';
      const q = new URL(found).searchParams;
      q.delete('msToken');
      q.delete('a_bogus');
      return String(q);
    };
    let query = ownQuery();
    const waitUntil = Date.now() + 15000;
    while (!query && Date.now() < waitUntil) {
      await sleep(300);
      query = ownQuery();
    }
    if (!query) {
      return JSON.stringify({
        ok: false, err: 'not_checked_all_queries', code: 710010702,
        msg: 'query_not_ready', own_query_ready: false, tries: [],
        strategy: 'own_query_detail'
      });
    }
    const post = async (path, body) => {
      const ac = new AbortController();
      const tid = setTimeout(() => ac.abort(), 6000);
      try {
        const r = await fetch('https://www.doubao.com' + path + '?' + query, {
          method: 'POST', credentials: 'include',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body || {}), signal: ac.signal
        });
        const text = await r.text();
        let j = null;
        try { j = JSON.parse(text); } catch (e) {}
        return { status: r.status, body: j };
      } catch (e) {
        return { error: String(e && e.message || e).slice(0, 100) };
      } finally {
        clearTimeout(tid);
      }
    };
    const okCode = res => {
      const c = res && res.body ? res.body.code : undefined;
      return c === 0 || c === '0' || c === 200 || c === '200';
    };
    const failure = (res, stage) => {
      if (!res) return { ok: false, err: 'empty', stage, via: 'api_quiet' };
      if (res.error)
        return { ok: false, err: 'network_error:' + res.error, stage, via: 'api_quiet' };
      if (res.status === 401 || res.status === 403)
        return { ok: false, err: 'login_required', stage, via: 'api_quiet' };
      const b = res.body;
      if (!b || typeof b !== 'object')
        return { ok: false, err: 'bad_json', http: res.status, stage, via: 'api_quiet' };
      if (!okCode(res)) {
        const c = Number(b.code);
        const msg = String(b.msg || b.message || '').slice(0, 100);
        if (c === 710010702) return {
          ok: false, err: 'not_checked_all_queries', code: 710010702,
          msg: msg || '系统错误', stage, via: 'api_quiet', strategy: 'own_query_detail'
        };
        return {
          ok: false, err: 'server_code_' + c + (msg ? ':' + msg : ''),
          code: c, msg, stage, via: 'api_quiet', strategy: 'own_query_detail'
        };
      }
      return null;
    };
    // 1) App 自己的 每日签到 (daily_signin) 任务状态
    const detail = await post('/alice/ug/campaign/v3/detail/', {
      campaign_group_code: 'pc_incentive_task_mvp_v3'
    });
    const detailBad = failure(detail, 'detail');
    if (detailBad) return JSON.stringify(detailBad);
    const tasks = Array.isArray(detail.body.data && detail.body.data.tasks)
      ? detail.body.data.tasks : [];
    const task = tasks.find(t => t && t.campaign_code === 'daily_signin');
    const signin = task && task.daily_checkin && typeof task.daily_checkin === 'object'
      ? task.daily_checkin : null;
    if (signin) {
      const streak = Number(signin.continuous_days) > 0 ? Number(signin.continuous_days) : 0;
      const rewObj = signin.reward && typeof signin.reward === 'object' ? signin.reward : {};
      const reward = Number(rewObj.reward_amount) > 0 ? Number(rewObj.reward_amount) : 0;
      if (signin.checked_in_today) {
        const out = {
          ok: true, already: true, via: 'api_quiet', strategy: 'own_query_detail',
          stage: 'detail', source: 'daily_signin'
        };
        if (streak > 0) out.streak = streak;
        if (reward > 0) { out.reward = reward; out.credit = reward; }
        if (signin.last_checkin_date) out.date = signin.last_checkin_date;
        out.note = '今日已签到';
        return JSON.stringify(out);
      }
      // 2026-12-29 实测：写签到接口必须带 App 现场生成的新鲜 a_bogus/msToken
      // （页面公共 query 剥掉签名后 detail 可读、但 checkin 会 710010702）。
      // 这里不自行 POST，返回信号让调用方点 App 自己的「立即签到」按钮，
      // 由 App 的 JS 生成签名后发请求。
      return JSON.stringify({
        ok: false, err: 'need_signed_click', need_signed_click: true,
        checked_in_today: false,
        stage: 'detail', source: 'daily_signin', via: 'api_quiet',
        strategy: 'own_query_detail',
        ...(streak > 0 ? { streak } : {}),
        ...(reward > 0 ? { reward, credit: reward } : {})
      });
    }

    // 2) 成长活动落地页兜底 (豆包探索计划)
    const land = await post('/alice/ug/campaign/landing/get', {});
    const landBad = failure(land, 'landing_get');
    if (landBad) return JSON.stringify(landBad);
    const ld = (land.body.data && typeof land.body.data === 'object') ? land.body.data : {};
    const chosen = Number(ld.chosen_type);
    if (chosen === 2) {
      return JSON.stringify({
        ok: true, already: true, via: 'api_quiet', strategy: 'own_query_detail',
        stage: 'landing_get', source: 'landing_done'
      });
    }
    let hasOffer = false;
    if (chosen === 1) {
      const btns = (ld.main_page_info && Array.isArray(ld.main_page_info.buttons))
        ? ld.main_page_info.buttons : [];
      hasOffer = btns.some(b => b && Number(b.button_type) === 2);
    } else if (chosen === 3) {
      const cards = Array.isArray(ld.landing_cards) ? ld.landing_cards : [];
      hasOffer = cards.some(c => c && Array.isArray(c.buttons)
        && c.buttons.some(b => b && Number(b.interaction_type) === 2));
    }
    if (!hasOffer) {
      // 旧行为兼容：无签到任务/入口时不当失败反复告警；带 inactive 标记便于排查。
      return JSON.stringify({
        ok: true, already: true, inactive: true, source: 'no_card',
        note: '豆包今天没有给这个账号签到入口', stage: 'landing_get',
        via: 'api_quiet', strategy: 'own_query_detail'
      });
    }
    return JSON.stringify({
      ok: false, err: 'need_signed_click', need_signed_click: true,
      checked_in_today: false,
      stage: 'landing_get', source: 'landing', via: 'api_quiet',
      strategy: 'own_query_detail'
    });
  })()
"""


def _annotate_server_code(res: dict) -> dict:
    """签到接口全部尝试返回同一服务端 code 时，把 code 提到顶层便于 UI/台账识别。"""
    if not isinstance(res, dict) or res.get("ok"):
        return res
    tries = res.get("tries")
    if not isinstance(tries, list) or not tries:
        return res
    codes = []
    for t in tries:
        if isinstance(t, dict) and t.get("code") is not None:
            try:
                codes.append(int(t["code"]))
            except (TypeError, ValueError):
                pass
    if codes and len(set(codes)) == 1 and res.get("code") is None:
        res["code"] = codes[0]
        if not res.get("msg"):
            res["msg"] = "系统错误" if codes[0] == 710010702 else "server_error"
    return res


async def _checkin_async() -> dict:
    import websockets
    url = _chat_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            mid = eid[0]
            await ws.send(json.dumps({"id": mid, "method": method,
                                      "params": params or {}}))
            while True:
                # JS 最多等 15s 页面自有 query + 2 次 6s 请求，给足 45s 余量。
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=45))
                if m.get("id") == mid:
                    return m

        # Magpie 式 own-query 等待在 _CHECKIN_JS 内部完成（performance 里出现带
        # runtime_version 的 /alice/ 请求后再发请求；不再这里先等 /alice/ 条数）。
        r = await call("Runtime.evaluate", {"expression": _CHECKIN_JS,
                                            "returnByValue": True,
                                            "awaitPromise": True})
        res = (r.get("result") or {}).get("result", {})
        raw = res.get("value")
        try:
            res = json.loads(raw) if raw else {"ok": False, "err": "empty"}
        except (ValueError, TypeError):
            return {"ok": False, "err": "bad_json", "raw": str(raw)[:200]}
        return _annotate_server_code(res)


def _checkin_api_only() -> dict:
    """纯接口型签到(不触碰窗口/焦点); 定时签到使用。"""
    try:
        r = asyncio.run(_checkin_async())
    except Exception as exc:
        r = {"ok": False, "err": "checkin_exc:%s" % exc}
    r["via"] = r.get("via") or "api_quiet"
    return r


def checkin(quiet: bool = False) -> dict:
    """豆包每日签到(真点击优先, 接口型兜底)。返回
    {ok, already, date, streak, reward} / {ok:False, err}。

    2026-12-13 顺序调整: 先走 UI 真点击。接口型复用 performance 里的旧
    a_bogus, 服务端一直按 710010702 拒绝 —— 每次白打 5 个失败请求, 还可能
    触发风控; 真点击让 App 用自己的新签名发请求, 与用户手动点击同一条链路
    (2026-12-13 trace: 点击后 0.3s 服务端返回 code=710010702「系统错误」,
    App 弹「签到失败，请稍后重试」—— 这时的失败是上游的, 不是自动化的)。
    只有窗口层面点不了(找不到窗口/置前失败/被遮挡/按钮不在/点击没反应)才
    退回接口型; 服务端已对真请求给出明确拒绝码时不再追加请求。

    quiet=True(定时签到): 不置前窗口、不点 UI, 只走接口型, 避免抢用户焦点。
    """
    with _doubao_lock:
        if quiet:
            # 定时签到: 客户端没开/CDP 不可用就不拉起(拉起会弹窗抢焦点), 只记录未运行。
            # 2026-12-28: 最小化到托盘但 CDP 仍可用时允许后台接口/无前台签到
            # （豆包工作隐藏窗口实测 cdp_alive=True、_find_main_hwnd=None 被旧守卫
            # 误判成 not_running_quiet）；不调 ensure_doubao，也不置前窗口。
            if not cdp_alive():
                return {"ok": False, "err": "not_running_quiet", "via": "api_quiet"}
        else:
            ensure_doubao()
        if quiet:
            r = _checkin_api_only()
            err_txt = str(r.get("err") or r.get("error") or "").lower()
            # 2026-12-29 实测：detail 读取用公共 query（去签名）可通；写签到必须
            # 由 App 自己生成新鲜 a_bogus/msToken。因此 detail 显示未签时，
            # 改点 App 自己的「立即签到」按钮（CDP 后台点击，不抢前台），
            # 由页面 JS 签名并发出 landing/checkin，再解析服务端响应。
            if (not r.get("ok")) and r.get("need_signed_click"):
                try:
                    import doubao_ui_checkin
                    ui = asyncio.run(doubao_ui_checkin.run_async(
                        _chat_url(), process_image=_pf().process_image,
                        allow_foreground=False))
                    if isinstance(ui, dict):
                        ui["api_first"] = r
                        ui["signed_click"] = True
                        if ui.get("ok") or ui.get("err") or ui.get("code") not in (None, 0):
                            for _k in ("streak", "reward", "credit", "date"):
                                if ui.get(_k) is None and r.get(_k) is not None:
                                    ui[_k] = r[_k]
                            ui.setdefault("via", "ui_click")
                            _dbg_doubao("checkin(quiet) need_signed_click -> ui %s" % ui)
                            return ui
                        r["ui_fallback"] = ui
                except Exception as exc:
                    r["ui_fallback_err"] = str(exc)[:100]
                _dbg_doubao("checkin(quiet) need_signed_click failed -> %s" % r)
                return r
            # 2026-12-27: 安静接口复用页面旧 query/a_bogus 失败(710010702/未查到)时，
            # 改用 CDP 后台可信点击走 App 自己的新签名请求（不置前/不抢焦点）。
            # 页面对真请求给出明确服务端 code 时以页面结果为准。
            # 2026-12-29: Magpie 式 own_query_detail 读取失败后不再追加 UI 点击，
            # 避免 710010702 时再多打一次请求（控制请求频率/风控面）。
            legacy_fallback = r.get("strategy") != "own_query_detail"
            if legacy_fallback and (not r.get("ok")) and any(m in err_txt for m in (
                    "not_checked_all_queries", "get_fail_all_queries",
                    "no_alice_entries", "710010702", "bad_json", "empty")):
                try:
                    import doubao_ui_checkin
                    ui = asyncio.run(doubao_ui_checkin.run_async(
                        _chat_url(), process_image=_pf().process_image,
                        allow_foreground=False))
                    if isinstance(ui, dict) and (
                            ui.get("ok") or ui.get("code") not in (None, 0)):
                        ui.setdefault("via", ui.get("via") or "cdp_click")
                        ui["api_first"] = r
                        _dbg_doubao("checkin(quiet) api_failed -> ui %s" % ui)
                        return ui
                    if isinstance(ui, dict):
                        r["ui_fallback"] = ui
                except Exception as exc:
                    r["ui_fallback_err"] = str(exc)[:100]
            _dbg_doubao("checkin(quiet) -> %s" % r)
            return r
        ui = None
        try:
            import doubao_ui_checkin
            ui = asyncio.run(doubao_ui_checkin.run_async(
                _chat_url(), process_image=_pf().process_image))
        except Exception as exc:
            ui = {"ok": False, "err": "ui_exc:%s" % str(exc)[:100]}
            _dbg_doubao("ui first exc: %s" % str(exc)[:80])
        if ui.get("ok"):
            r = ui
            r.setdefault("via", "ui_click")
        elif ui.get("code") not in (None, 0):
            r = ui          # 服务端对真请求的明确拒绝码(code 是唯一结论依据)
        else:
            try:
                r = asyncio.run(_checkin_async())
            except Exception as exc:
                r = {"ok": False, "err": "checkin_exc:%s" % exc}
            # 窗口层面没点成的原因留在结果里: 即使接口型兜底成功, 也方便发现
            # 点击链路坏了(置前失败/被遮挡), 而不是被成功结果盖住。
            r["ui_first"] = ui
        _dbg_doubao("checkin -> %s" % r)
        return r


def visibility() -> dict:
    """运行/CDP/窗口可见性(配置页执行体卡数据源,v2.3)。"""
    import winproc
    exe = _pf().process_image
    running = winproc.proc_running(exe)
    alive = cdp_alive(timeout=0.8)
    visible = bool(winproc.find_window(exe)) if (running or alive) else False
    return {"running": running or alive, "cdp": alive, "visible": visible}


def stop() -> bool:
    """点输入框右侧的停止按钮终止当前回合。

    2026-12-12 实测(截图+DOM 对照): 豆包的停止按钮是**同一个圆钮的状态切换** ——
    空闲时图标是发送箭头(path 以 M20 9... 开头), 生成时换成圆环方块
    (path 以 M12 0.5... 开头); 没有 aria-label, class 也不变。只认 aria「停止」
    的旧实现永远找不到它。

    必须用**真实鼠标**点击(CDP/合成事件不会触发), 并且先把窗口置前、校验点击点
    属于豆包 —— 否则点到上层窗口, 看起来"点了没反应"。
    返回 True=确认从生成态切回空闲(停止生效); False=当前没有可停止的回合或点击
    未生效。
    """
    import websockets

    # 输入框右侧的圆钮 + 状态信号(占位文案与正文长度用于交叉校验)
    BTN_JS = (
        "(function(){"
        "const vis=e=>{const r=e.getBoundingClientRect();"
        "return r.width>0&&r.height>0;};"
        "const eds=[...document.querySelectorAll("
        "'[contenteditable=\"true\"],textarea')].filter(vis);"
        "const ed=eds.sort((a,b)=>b.getBoundingClientRect().y-"
        "a.getBoundingClientRect().y)[0];"
        "if(!ed)return JSON.stringify({err:'no-editor'});"
        "const er=ed.getBoundingClientRect();"
        "const cands=[...document.querySelectorAll('div,button,[role=button]')]"
        ".filter(vis).filter(e=>{const r=e.getBoundingClientRect();"
        "return r.width>=26&&r.width<=44&&r.height>=26&&r.height<=44"
        "&&r.x>innerWidth*0.85&&r.y>er.y-80&&r.y<er.y+er.height+80;});"
        "const b=cands.sort((a,b)=>b.getBoundingClientRect().x-"
        "a.getBoundingClientRect().x)[0];"
        "if(!b)return JSON.stringify({err:'no-button'});"
        "const r=b.getBoundingClientRect();"
        "const svg=b.querySelector('svg');"
        "const p=svg?svg.querySelector('path'):null;"
        "return JSON.stringify({x:r.x,y:r.y,w:r.width,h:r.height,"
        "path:(p?p.getAttribute('d'):'')||''});})()"
    )

    async def _read(call, eid):
        raw = await call(BTN_JS, eid)
        try:
            return json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            return {}

    def _is_stop_icon(d: dict) -> bool:
        # 圆环方块: path 从圆心画起(M12 0.5C18.35…); 发送箭头从 M20 9 画起
        p = (d.get("path") or "").strip()
        return p.startswith("M12 0.5") or "C18.35" in p[:40]

    async def _go():
        url = _chat_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await _doubao_focus_emulate(ws)
            eid = [0]

            async def rpc(method, params=None):
                eid[0] += 1
                cid = eid[0]
                await ws.send(json.dumps({"id": cid, "method": method,
                                          "params": params or {}}))
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                    if m.get("id") == cid:
                        return m.get("result") or {}

            async def call(expr, _mid=None):
                res = await rpc("Runtime.evaluate",
                                {"expression": expr, "returnByValue": True})
                return (res.get("result") or {}).get("value")

            async def cdp_click(vx, vy):
                for typ in ("mousePressed", "mouseReleased"):
                    await rpc("Input.dispatchMouseEvent",
                              {"type": typ, "x": float(vx), "y": float(vy),
                               "button": "left", "clickCount": 1})
                    await asyncio.sleep(0.12)

            async def wait_stopped():
                for _ in range(6):
                    await asyncio.sleep(0.8)
                    now = await _read(call, 3)
                    if not now or now.get("err") or not _is_stop_icon(now):
                        return True
                return False

            info = await _read(call, 1)
            if not info or info.get("err") or not _is_stop_icon(info):
                return False  # 不在生成态(按钮还是发送箭头)

            # 1) CDP 鼠标点击停止钮: 不算 OS 焦点, 后台即可生效优先走这条
            await cdp_click(info["x"] + info["w"] / 2,
                            info["y"] + info["h"] / 2)
            if await wait_stopped():
                _stop_event().set()
                return True
            now = await _read(call, 4)
            if not now or now.get("err") or not _is_stop_icon(now):
                _stop_event().set()
                return True

            # 2) 真实鼠标兜底: 仅当豆包本来就是前台(绝不抢焦点)
            hwnd = _find_main_hwnd()
            if not hwnd:
                return False
            try:
                if int(ctypes.windll.user32.GetForegroundWindow()) != int(hwnd):
                    _dbg_doubao("stop: target not foreground; skip real click")
                    return False
            except Exception:
                return False
            m = await call(
                "JSON.stringify({sx:window.screenX,sy:window.screenY,"
                "ow:outerWidth,oh:outerHeight,iw:innerWidth,ih:innerHeight,"
                "dpr:devicePixelRatio})", 2)
            try:
                mm = json.loads(m or "{}")
            except (ValueError, TypeError):
                return False
            border = (mm.get("ow", 0) - mm.get("iw", 0)) / 2.0
            px = int(mm["sx"] + border + info["x"] + info["w"] / 2)
            py = int(mm["sy"] + (mm["oh"] - mm["ih"] - border)
                     + info["y"] + info["h"] / 2)
            hit = ctypes.windll.user32.WindowFromPoint(_POINT(px, py))
            if int(ctypes.windll.user32.GetAncestor(hit, 2)) != int(hwnd):
                _dbg_doubao("stop: point occluded, abort")
                return False

            u = ctypes.windll.user32
            u.SetCursorPos(px, py)
            time.sleep(0.25)
            u.mouse_event(2, 0, 0, 0, 0)
            time.sleep(0.12)
            u.mouse_event(4, 0, 0, 0, 0)
            if await wait_stopped():
                _stop_event().set()
                return True
            return False

    try:
        return asyncio.run(_go())
    except Exception:
        return False
