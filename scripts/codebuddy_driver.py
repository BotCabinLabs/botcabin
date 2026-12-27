# -*- coding: utf-8 -*-
"""codebuddy_driver.py —— CodeBuddy IDE 桌面驱动(v1:CDP 驱动第二个执行体)。

原理(全链验证):
  CodeBuddy IDE(VSCode fork/Electron)以 --remote-debugging-port 启动后,
  聊天面板在 webview iframe 的内层 frame(shell→frames[0])里。
  驱动流程:定位 shell target → 钻 frames[0] → 聚焦编辑器 → insertText
  → Enter 发送 → 轮询消息容器读回复。

与 WB 驱动(cdp_driver)的差异:
  - 端口 9223(WB 用 9222,两者可并存)
  - 聊天 DOM 在内层 frame,不在主文档
  - 发送用回车键(面板层叠,坐标点击不可靠)
  - 回复读取:轮询消息容器的最后一个非用户气泡(≠基线 → 新回复)
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import threading
import time
from pathlib import Path

from cdp_driver import _spawn_detached, _dbg  # 复用:脱离启动/日志
import result_judge

CB_PORT = 9223
CB_HOST = "127.0.0.1"  # 唯一允许的 CDP 地址(本机回环,常量)
CB_EXE_NAMES = ("CodeBuddy.exe", "CodeBuddy CN.exe")  # 国际版/国内版
CB_EXE_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/CodeBuddy" / "CodeBuddy.exe",
    Path.home() / "AppData/Local/Programs/CodeBuddy CN" / "CodeBuddy CN.exe",
    Path.home() / "AppData/Local/Programs/CodeBuddy CN" / "CodeBuddy.exe",
    Path(os.environ.get("ProgramFiles", "")) / "CodeBuddy CN" / "CodeBuddy CN.exe",
    Path(os.environ.get("ProgramFiles", "")) / "CodeBuddy CN" / "CodeBuddy.exe",
    Path(os.environ.get("ProgramFiles(x86)", "")) / "CodeBuddy CN" / "CodeBuddy.exe",
]
POLL_TIMEOUT = 180
# 控制面 stop() 置位；正在轮询的回合据此走 TurnJudge stopped 分支（B3-01）
_STOP_REQUEST = threading.Event()

# 回复净化(2026-11-29): chatMessageBox 容器里混着 UI 统计行,剥离后只留正文
import re as _re_mod

_STATS_LINE_RE = _re_mod.compile(
    r"^(TOKEN\s*(使用情况)?.*|输入 tokens.*|输出 tokens.*|缓存输入.*|"
    r"复制请求ID.*|回复统计.*|积分消耗.*|积分[:：]?.*|耗时[:：]?.*|"
    r"深度思考$|Agent 消息.*|消息 \d+.*|"
    r"模型$|Hy4\s*flash$|\d+\s*ms$|查看全部.*|展开.*|收起$|\d[\d,]*\s*tokens?$|"
    # 2026-12-13: assistantMessage 里的状态行与相对时间
    r"已完成(\s*\d+(\.\d+)?\s*s)?$|已处理(\s*\d+(\.\d+)?\s*s)?$|"
    r"等待您的回答\.{0,3}$|思考中$|生成中$|正在生成.*|"
    r"\d+\s*(秒|分钟|小时|天)前$|刚刚$|CodeBuddy$|\d{1,2}:\d{2}$)",
    _re_mod.IGNORECASE)


def _clean_reply(val: str) -> str:
    """剥离消息容器里的 UI 统计行,只留对话正文。

    「积分:/Tokens:」标签被 _STATS_LINE_RE 去掉后，其数值行还在下一行；
    用 drop_next 状态把紧随其后的纯数字/千分位值一并丢掉。
    2026-12-13: drop_next 只在**带冒号或 Tokens/积分/耗时**的标签行上开启 ——
    否则「已完成 5s」后面的正文若是纯数字（回复「24」）会被当成统计值丢掉。
    """
    if not val:
        return val
    kept = []
    drop_next = False
    for ln in val.splitlines():
        t = ln.strip()
        if not t:
            kept.append("")        # 保留段落分隔(回复里的空行)
            continue
        if _STATS_LINE_RE.match(t):
            drop_next = bool(_re_mod.search(r"[:：]|Tokens|积分|耗时|tokens", t,
                                            _re_mod.IGNORECASE))
            continue
        if drop_next and _re_mod.match(r"^[\d,]+(\.\d+)?$", t):
            drop_next = False
            continue
        drop_next = False
        kept.append(ln)
    out = "\n".join(kept).strip()
    # 剥离后可能留下连续空行, 折叠成最多一个空行
    return _re_mod.sub(r"\n{3,}", "\n\n", out)
_cb_lock = threading.Lock()


def _http_list() -> list:
    conn = http.client.HTTPConnection(CB_HOST, CB_PORT, timeout=5)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8"))
    conn.close()
    return pages


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(CB_HOST, CB_PORT, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


# 过渡/错误文案(轮询时跳过):服务端错误提示等,不是正常回复
# 过渡/错误文案(轮询时跳过)。v1.3.1 (2026-12-01 C1/C3 187s 实锤修复):
# 「已完成」移出 —— 它是任务完成后的**常驻徽章**(timeline 内持续显示),
# 不是过渡 toast; 留在表里会让每轮采集都判瞬态 → prev 永远重置 →
# 超时空收集(C2 偶发成功 = 那次 UI 恰未显示徽章)。
_TRANSIENT = ("准备中", "思考中", "加载中",
              "等待模型响应", "正在生成", "生成中", "正在思考",
              "停止生成", "服务出现异常", "request illegal", "11140")

# 工具步骤期间的进度头(2026-12-14 实测): 「已处理 8s / 检查目标目录是否存在」
# 是过程行, 不是回复正文 —— 旧逻辑把它当最终回复, 任务被假判完成。
_RUNNING_HEAD_RE = _re_mod.compile(r"(?m)^\s*已处理\s*\d+(\.\d+)?\s*s?\s*$")


def _is_transient(val: str) -> bool:
    """文本本身是否仍是过渡态(过渡词 / 工具步骤进度头)。"""
    v = val or ""
    return any(t2 in v for t2 in _TRANSIENT) or bool(_RUNNING_HEAD_RE.search(v))


def _dbg_cb(msg: str) -> None:
    _dbg(msg)


# ---------- 进程/可执行发现 ----------

def _proc_image_path(name: str):
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.c_size_t(ctypes.sizeof(arr)),
                               ctypes.byref(cb)):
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


def cb_running() -> bool:
    return any(_proc_image_path(n) for n in CB_EXE_NAMES)


def _cb_exe_from_uninstall(display: str, values: dict):
    """从卸载条目(显示名 + DisplayIcon/InstallLocation)取 CodeBuddy 主程序。
    2026-12-21: Inno 安装的 CodeBuddy CN 条目可能没有 DisplayName, 只有
    DisplayIcon/InstallLocation 指向 CodeBuddy CN.exe —— 不能再只看 DisplayName。
    """
    joined = " ".join([str(display or "")] + [str(v or "") for v in values.values()]).lower()
    if "codebuddy" not in joined:
        return None
    for vname in ("DisplayIcon", "InstallLocation"):
        v = values.get(vname)
        if not v:
            continue
        raw = str(v).split(",")[0].strip().strip('"').strip()
        if not raw:
            continue
        cand = Path(raw)
        if cand.suffix.lower() == ".exe" and cand.exists():
            return cand
        if cand.is_dir():
            for cname in CB_EXE_NAMES:
                c2 = cand / cname
                if c2.exists():
                    return c2
    return None


def _find_cb_exe():
    """CodeBuddy 可执行文件发现:进程路径 → 注册表卸载条目 → 常见路径兜底。"""
    for name in CB_EXE_NAMES:
        p = _proc_image_path(name)
        if p:
            return Path(p)
    try:
        import agent_discovery
        hit = agent_discovery.find_exe("codebuddy")
        if hit:
            return Path(hit)
    except Exception:
        pass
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
                            try:
                                display = winreg.QueryValueEx(sk, "DisplayName")[0] or ""
                            except OSError:
                                display = ""
                            vals = {}
                            for vname in ("DisplayIcon", "InstallLocation"):
                                try:
                                    vals[vname] = winreg.QueryValueEx(sk, vname)[0] or ""
                                except OSError:
                                    pass
                            hit = _cb_exe_from_uninstall(display, vals)
                            if hit is not None:
                                return hit
                    except OSError:
                        continue
    # 便携版/自定义目录:扫盘根浅层找 */CodeBuddy/CodeBuddy.exe
    import os
    for drive in ("C:\\", "D:\\", "E:\\"):
        if not os.path.isdir(drive):
            continue
        try:
            for d in os.listdir(drive):
                cand = os.path.join(drive, d, "CodeBuddy.exe")
                if os.path.isfile(cand):
                    return Path(cand)
                sub = os.path.join(drive, d, "CodeBuddy")
                if os.path.isdir(sub):
                    cand2 = os.path.join(sub, "CodeBuddy.exe")
                    if os.path.isfile(cand2):
                        return Path(cand2)
        except OSError:
            continue
    for c in CB_EXE_CANDIDATES:
        if c.exists():
            return c
    return None


def _kill_cb() -> None:
    import subprocess
    for name in CB_EXE_NAMES:
        subprocess.run(["taskkill", "/IM", name, "/F"],
                       capture_output=True, text=True, shell=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _bring_to_front(activate: bool = True) -> None:
    """把 CodeBuddy 主窗口带到前台；activate=False 仅无激活恢复最小化窗口。"""
    import ctypes
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.c_size_t(ctypes.sizeof(arr)),
                               ctypes.byref(cb)):
        return
    pids = set()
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
                if "codebuddy" in buf.value.lower():
                    pids.add(pid)
        finally:
            k32.CloseHandle(h)
    if not pids:
        return

    proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    hit = []

    def _cb(hwnd, _lp):
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            title = ctypes.create_unicode_buffer(128)
            user32.GetWindowTextW(hwnd, title, 128)
            hit.append((hwnd, bool(title.value.strip())))
        return 1

    user32.EnumWindows(proto(_cb), 0)
    titled = [h for h, t in hit if t]
    hwnds = titled or [h for h, _ in hit]
    if not hwnds:
        return
    hwnd = hwnds[0]
    if user32.GetForegroundWindow() == hwnd:
        return
    if not activate:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE: 只显示不抢键盘焦点
            time.sleep(0.4)
        return
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    time.sleep(0.2)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.3)


async def _dismiss_trust_dialog() -> None:
    """VSCode 工作区信任弹窗自动点「是」(如出现)。"""
    import websockets

    pages = _http_list()
    page = next((p for p in pages
                 if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
    if not page:
        return
    try:
        async with websockets.connect(page["webSocketDebuggerUrl"],
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": """
                    (() => {
                      const btn = [...document.querySelectorAll('button')]
                        .find(b => (b.textContent || '').trim() === '是'
                                || (b.textContent || '').trim().toLowerCase() === 'yes');
                      if (btn && btn.offsetParent !== null) { btn.click(); return 'clicked'; }
                      return 'none';
                    })()
                """,
                "returnByValue": True}}))
    except Exception:
        pass


def _run_dismiss_trust_dialog() -> None:
    """在同步/异步两种调用栈下都安全地执行信任弹窗处理。

    ensure_cb() 既可能从普通同步路径调用, 也可能从 send_and_collect 的
    事件循环里调用; 直接 asyncio.run 在后者会抛 RuntimeError, 且已创建的
    协程不会被 await(出现 "coroutine ... was never awaited")。
    """
    coro = _dismiss_trust_dialog()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    loop.create_task(coro)


def ensure_cb() -> str:
    """保证 CodeBuddy 以调试口运行；默认不抢前台焦点。"""
    if cdp_alive():
        _bring_to_front(activate=False)
        return "cdp-ready"
    exe = _find_cb_exe()
    if not exe:
        raise RuntimeError("未找到 CodeBuddy 可执行文件(请确认已安装 CodeBuddy)")
    if cb_running():
        _dbg_cb("cb running without cdp -> restart")
        _kill_cb()
        time.sleep(3)
    argv = [str(exe), "--remote-debugging-port=%d" % CB_PORT]
    own_sid = 0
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
            launched = _launch_in_user_session(exe, argv[1:])
        except Exception:
            launched = False
    if not launched:
        _spawn_detached(argv)
    _dbg_cb("cb launch user-session=%s" % launched)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            _bring_to_front(activate=False)
            try:
                _run_dismiss_trust_dialog()
            except Exception:
                pass
            return "restarted-with-cdp"
    raise RuntimeError("CodeBuddy 启动后调试端口未就绪(等待超时)")


# ---------- CDP 交互 ----------

def _cb_model_match(text: str, name: str) -> bool:
    """CodeBuddy 模型名边界匹配：Hy4 不能命中 Hy4 flash。"""
    c = text or ""
    n = name or ""
    if not n:
        return False
    i = c.lower().find(n.lower())
    while i >= 0:
        rest = c[i + len(n):]
        if (not rest or rest[0].isspace() or rest[0].isdigit()
                or "\u4e00" <= rest[0] <= "\u9fff"):
            return True
        i = c.lower().find(n.lower(), i + 1)
    return False


async def _find_chat_target():
    """从 /json/list 里找聊天面板所在的 shell iframe。

    判据:钻入 frames[0] 后 document 里有 contenteditable(聊天输入框)。
    必须在调用方的 event loop 内运行(send_and_collect 已在 loop 中,
    嵌套 asyncio.run 会抛 RuntimeError)。
    """
    import websockets

    pages = _http_list()
    iframes = [p for p in pages
               if p.get("type") == "iframe" and p.get("webSocketDebuggerUrl")]

    async def probe(ws_url: str) -> bool:
        try:
            async with websockets.connect(ws_url, max_size=10 * 1024 * 1024) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                          "params": {"expression": """
                (() => {
                  try { return !!window.frames[0].document.querySelector('[contenteditable=true]'); }
                  catch (e) { return false; }
                })()
            """, "returnByValue": True}}))
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                    if m.get("id") == 1:
                        v = ((m.get("result") or {}).get("result") or {}).get("value")
                        return v is True
        except Exception:
            return False

    for f in iframes:
        if await probe(f["webSocketDebuggerUrl"]):
            return f
    return None


async def _open_chat_view() -> bool:
    """聊天侧栏被关(欢迎页空状态)时,点面板头部的 CodeBuddy 切换图标恢复。

    只点一次(图标是 toggle,重复点会再次关闭);点击后轮询 chat target 就绪。
    """
    import websockets

    pages = _http_list()
    page = next((p for p in pages
                 if p.get("type") == "page" and p.get("webSocketDebuggerUrl")), None)
    if not page:
        return False
    try:
        async with websockets.connect(page["webSocketDebuggerUrl"],
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": """
                    (() => {
                      const vis = x => { const r = x.getBoundingClientRect();
                          return r.width > 0 && r.height > 0; };
                      let b = [...document.querySelectorAll('[aria-label]')]
                        .find(x => {
                          const a = (x.getAttribute('aria-label') || '').trim();
                          return (a === 'CodeBuddy' || a === 'Chat' || a === '聊天')
                                 && vis(x);
                        });
                      if (!b) {
                        // 欢迎页空状态(2026-11-29 实测): 文字按钮「打开 Agents」
                        b = [...document.querySelectorAll('button, a, div[role=button], span')]
                          .filter(vis)
                          .find(x => {
                            const t = (x.innerText || '').trim();
                            return t === '打开 Agents' || t === 'Agents'
                                || t === '打开聊天' || t === 'New Chat';
                          });
                      }
                      if (!b) return null;
                      const r = b.getBoundingClientRect();
                      return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
                    })()
                """,
                "returnByValue": True}}))
            raw = None
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == 1:
                    raw = ((m.get("result") or {}).get("result") or {}).get("value")
                    break
            if not raw:
                return False
            p = json.loads(raw)
            await ws.send(json.dumps({"id": 2, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mousePressed", "x": p["x"],
                                                 "y": p["y"], "button": "left",
                                                 "clickCount": 1}}))
            await ws.send(json.dumps({"id": 3, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mouseReleased", "x": p["x"],
                                                 "y": p["y"], "button": "left",
                                                 "clickCount": 1}}))
    except Exception:
        return False
    # 等 chat target 就绪
    deadline = time.time() + 14
    while time.time() < deadline:
        await asyncio.sleep(1.5)
        if await _find_chat_target():
            return True
    return False


# 可见性判定(2026-12-12 视觉复核发现): CodeBuddy 是**多标签聊天** —— 每个标签页的
# composer / 消息列表 / 模型芯片 / 模式按钮都留在 DOM 里, 非活动标签只是被祖先
# 节点的 visibility:hidden 藏起来; 元素自身 offsetParent 非空、rect 也有宽高。
# 只看 offsetParent / rect 会选中别的标签页里的元素: 文本插进了可见编辑器,
# Enter 却派发给隐藏编辑器, 新对话里永远发不出去(实测「发送未生效」)。
# 所有取元素的 JS 都必须经过 shown(): 逐级查祖先的 visibility / display。
_VIS_JS = r"""
  const shown = e => {
    if (!e || !e.offsetParent) return false;
    for (let a = e; a && a !== d.body; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (s.visibility === 'hidden' || s.display === 'none') return false;
    }
    const r = e.getBoundingClientRect();
    return r.width > 2 && r.height > 2;
  };
  const shownAll = sel => [...d.querySelectorAll(sel)].filter(shown);
"""


def _doc_js(body: str) -> str:
    """生成在内层聊天文档(d)上执行、带可见性过滤的 JS 表达式。"""
    return "(() => {const d = window.frames[0].document;" + _VIS_JS + body + "})()"


_BASE_JS = _doc_js(r"""
  const boxes = shownAll('[class*="chatMessageBox"]');
  const last = boxes.length ? (boxes[boxes.length - 1].innerText || '').trim() : '';
  return JSON.stringify({last, count: boxes.length});
""")

_FOCUS_JS = _doc_js(r"""
  const ed = shownAll('[contenteditable=true]')[0];
  if (!ed) return 'none';
  ed.focus();
  return 'ok';
""")

# 聚焦 + 全选: 内层窗口的选区(这段 JS 跑在外层 shell 上, window.getSelection()
# 操作的是 shell 自己的选区, 必须用 window.frames[0])
_SELECT_ALL_JS = _doc_js(r"""
  try {
    const w = window.frames[0];
    const ed = shownAll('[contenteditable=true]')[0];
    if (!ed) return 'none';
    ed.focus();
    const s = w.getSelection(); const r = d.createRange();
    r.selectNodeContents(ed); s.removeAllRanges(); s.addRange(r);
    return 'ok';
  } catch (e) { return 'err:' + String(e).slice(0, 60); }
""")

_ENTER_JS = _doc_js(r"""
  try {
    const ed = shownAll('[contenteditable=true]')[0];
    if (!ed) return 'no-ed';
    const o = {key: 'Enter', code: 'Enter', keyCode: 13, which: 13,
               bubbles: true, cancelable: true};
    ed.dispatchEvent(new KeyboardEvent('keydown', o));
    ed.dispatchEvent(new KeyboardEvent('keyup', o));
    return 'ok';
  } catch (e) { return 'err:' + String(e).slice(0, 60); }
""")

# 发送图标在 webview 内层(aria「发送 · Enter」), 不是 button; 坐标是内层 frame 的
_SEND_PT_JS = _doc_js(r"""
  const b = shownAll('[aria-label^="发送"]')[0];
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
""")

_COUNT_JS = _doc_js("return shownAll('[class*=\"message\"]').length;")

# ---- 「等你回答」卡片(2026-12-14 实机 DOM: question-floating-module_*) ----
# CodeBuddy 提问时把输入框整块换成这张卡: 问题 + 编号选项 + 自定义回答输入框。
# 卡在的时候常规输入框发不了(「未找到 CodeBuddy 输入框」), 选项也不在正文流里
# —— 不认这张卡, 就既采不到选择题、也答不上去。
_ASK_JS = _doc_js(r"""
  const cards = shownAll('[class*="question-floating-module_questionFloating"]');
  if (!cards.length) return JSON.stringify({present: false, options: [], text: ''});
  const card = cards[cards.length - 1];
  const opts = [...card.querySelectorAll('[class*="question-floating-module_optionItem"]')]
    .map(e => (e.querySelector('[class*="question-floating-module_optionText"]') || e).innerText || '')
    .map(s => s.trim()).filter(Boolean);
  return JSON.stringify({present: true, options: opts.slice(0, 8),
                         text: (card.innerText || '').trim().slice(0, 800)});
""")

# 卡片上某个元素的点击坐标: __IDX__ > 0 = 第几个选项, 0 = 发送(自定义回答)按钮
_ASK_RECT_JS = _doc_js(r"""
  const cards = shownAll('[class*="question-floating-module_questionFloating"]');
  if (!cards.length) return null;
  const card = cards[cards.length - 1];
  let el = null;
  if (__IDX__ > 0) {
    el = [...card.querySelectorAll('[class*="question-floating-module_optionItem"]')][__IDX__ - 1];
  } else {
    const bs = shownAll('[class*="question-floating-module_primaryBtn"]');
    el = bs[0] || card.querySelector('[class*="question-floating-module_primaryBtn"]');
  }
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
""")

_ASK_TYPE_JS = _doc_js(r"""
  const cards = shownAll('[class*="question-floating-module_questionFloating"]');
  if (!cards.length) return 'none';
  const ta = cards[cards.length - 1].querySelector('[class*="question-floating-module_customInput"]');
  if (!ta) return 'none';
  ta.focus();
  return 'ok';
""")

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9, "十": 10}


def ask_option_index(text: str, options: list) -> int:
    """回答文本指向第几个选项(1 起); 对不上返回 0(按自定义回答发送)。"""
    t = (text or "").strip()
    if not t or not options:
        return 0
    tl = t.lower()
    best = (0, 0)
    for i, o in enumerate(options, 1):
        core = _re_mod.sub(r"^\d+[.、)）]?\s*", "", str(o)).strip()
        if len(core) >= 2 and core.lower() in tl and len(core) > best[1]:
            best = (i, len(core))
    if best[0]:
        return best[0]
    m = _re_mod.search(r"第\s*([0-9一二三四五六七八九十]+)\s*(?:个|项|方案|选项)?", tl)
    if m:
        g = m.group(1)
        n = int(g) if g.isdigit() else _CN_DIGITS.get(g, 0)
        if 1 <= n <= len(options):
            return n
    # 「2」「选 2」「继续之前的任务:2」这类纯序号回答
    m = _re_mod.search(r"(?:^|[:：\s])(\d{1,2})\s*$", t) or \
        _re_mod.fullmatch(r"(?:选|选择|用|要)?\s*(\d{1,2})\s*[号项]?", t)
    if m and 1 <= int(m.group(1)) <= len(options):
        return int(m.group(1))
    return 0


def _compose_ask(val: str, ask: dict) -> str:
    """把「等你回答」卡片并进回复文本, 让分叉检测看得见这道题和选项。"""
    opts = [str(o).strip() for o in (ask.get("options") or []) if str(o).strip()]
    skip = set(opts)
    qlines = []
    for ln in (ask.get("text") or "").splitlines():
        s = ln.strip()
        if not s or s in skip or _re_mod.fullmatch(r"\d{1,2}", s) \
                or s.startswith("输入自定义回答"):
            continue
        qlines.append(s)
    question = " ".join(qlines)[:200] or "执行体在等你回答"
    out = [val.strip()] if (val or "").strip() else []
    out.append("【等待你的回答】" + question)
    if opts:
        out.append("请选择：")
        out.extend("%d. %s" % (i, o) for i, o in enumerate(opts, 1))
    return "\n".join(out)


async def _ask_state(ev) -> dict:
    try:
        return json.loads(await ev(_ASK_JS) or "{}")
    except Exception:
        return {}


async def _trusted_click(call, pt_json) -> None:
    """CDP 可信鼠标点击: 移动 → 按下 → 松开(三步都要, 2026-12-14 实测)。

    不先 mouseMoved 直接按下/松开, 卡片上的选项进不了选中态、发送按钮也不响应。
    """
    q = json.loads(pt_json)
    x, y = q["x"], q["y"]
    await call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
    await asyncio.sleep(0.12)
    await call("Input.dispatchMouseEvent",
               {"type": "mousePressed", "x": x, "y": y,
                "button": "left", "clickCount": 1})
    await asyncio.sleep(0.08)
    await call("Input.dispatchMouseEvent",
               {"type": "mouseReleased", "x": x, "y": y,
                "button": "left", "clickCount": 1})


async def _answer_ask(call, ev, text: str, ask: dict) -> None:
    """回答「等你回答」卡片: 文本指向某个选项就选它, 否则作为自定义回答填写。

    这个卡片的交互(2026-12-14 逐事件实测): 点选项行只是**选中**(class 多出
    selected, 发送按钮由 disabled 变为可点), 还要再点右下角的发送按钮才提交。
    全程走 CDP 可信鼠标事件(框架校验 isTrusted)。
    """
    opts = [str(o) for o in (ask.get("options") or [])]
    idx = ask_option_index(text, opts)
    if idx:
        pt = await ev(_ASK_RECT_JS.replace("__IDX__", str(idx)))
        if not pt:
            raise RuntimeError("CodeBuddy 等待你回答的卡片里找不到第 %d 个选项" % idx)
        _dbg_cb("ask card: select option %d" % idx)
        await _trusted_click(call, pt)
        for _ in range(4):            # 有的卡点选项即提交
            await asyncio.sleep(0.4)
            if not (await _ask_state(ev)).get("present"):
                return
    else:
        if await ev(_ASK_TYPE_JS) != "ok":
            raise RuntimeError("CodeBuddy 等待你回答的卡片没有自定义回答输入框")
        await call("Input.insertText", {"text": text})
        await asyncio.sleep(0.4)
        _dbg_cb("ask card: custom answer (%d chars)" % len(text))
    pt = await ev(_ASK_RECT_JS.replace("__IDX__", "0"))
    if not pt:
        raise RuntimeError("CodeBuddy 等待你回答的卡片找不到发送按钮")
    _dbg_cb("ask card: press send")
    await _trusted_click(call, pt)
    for _ in range(12):
        await asyncio.sleep(0.5)
        if not (await _ask_state(ev)).get("present"):
            return
    raise RuntimeError("CodeBuddy 等待你回答的卡片没有响应(回答没有生效)")


def _sent_js(marker_json: str) -> str:
    return _doc_js(r"""
      try {
        const m = __SENT__;
        if (shownAll('[class*="userMessage"], [class*="user-bubble"]')
            .some(e => (e.innerText || '').includes(m))) return 'ok';
        const body = d.body.innerText || '';
        const i = body.lastIndexOf(m);
        if (i < 0) return 'none';
        return /(CodeBuddy|已处理|已完成|深度思考)/.test(body.slice(i)) ? 'ok' : 'none';
      } catch (e) { return 'err'; }
    """).replace("__SENT__", marker_json)


# 轮询取「最后一个可见消息容器」的全文。容器类名随版本变, 回退到可见的
# message/response/answer 系列, 再回退到内层 body 尾部(天然无侧栏污染)。
_POLL_JS = r"""
  (() => {
    const grab = (d) => {
      const shown = e => {
        if (!e.offsetParent) return false;
        for (let a = e; a && a !== d.body; a = a.parentElement) {
          const s = getComputedStyle(a);
          if (s.visibility === 'hidden' || s.display === 'none') return false;
        }
        return true;
      };
      // 执行体仍在产出: 输入框上的「停止生成」按钮可见
      // (send-button-module_stopConfirm_*; 2026-12-14 实测: 工具步骤期间一直在,
      // 正文出完才消失 —— 比文本里的过渡词可靠)。
      // 2026-12-19 实机: 不能粗匹配 class*="stop" —— 模型参数浮层里的滑杆刻度
      // discrete-slider-module_stops_* 也会命中，导致永远 running 直到超时；
      // 只认真实停止按钮（stopConfirm/stopGenerate 类或含“停止”的 aria-label）。
      const running = [...d.querySelectorAll(
          '[class*="stopConfirm" i],[class*="stopGenerate" i],'
          + '[aria-label*="停止"],[aria-label*="stop" i]')]
        .some(e => shown(e) && (
          /stopConfirm|stopGenerate/i.test(String(e.className || '')) ||
          /停止|stop/i.test((e.getAttribute('aria-label') || '') + ' '
                            + (e.textContent || '').slice(0, 40))));
      // ① 最准: 最后一个 AI 正文容器(assistantTextContent)里的 markdown 块。
      //    2026-12-13 实测: [class*="chatMessageBox"] 是**整个虚拟列表**, 直接取
      //    它的 innerText 会把提问/时间/「已完成 5s」/积分/相对时间全带出来
      //    (回复 24 变成「只回答… 08:11 CodeBuddy 已完成 5s 24 积分: 0 Tokens…」)。
      //    同时返回 AI 正文的**条数**: 两次答案相同时靠它判断"来了新回复"
      //    (只比文本会把重复答案当成没变化而超时)。
      const ats = [...d.querySelectorAll('[class*="assistantTextContent"]')].filter(shown);
      if (ats.length) {
        const last = ats[ats.length - 1];
        const mds = [...last.querySelectorAll('.cb-markdown')].filter(shown);
        const t = mds.length
          ? mds.map(e => (e.innerText || '').trim()).filter(Boolean).join('\n').trim()
          : (last.innerText || '').trim();
        return {n: ats.length, text: t, run: running};
      }
      const as = [...d.querySelectorAll('[class*="assistantMessage"]')].filter(shown);
      if (as.length) {
        return {n: as.length, text: (as[as.length - 1].innerText || '').trim(),
                run: running};
      }
      const boxes = [...d.querySelectorAll('[class*="chatMessageBox"]')].filter(shown);
      if (boxes.length) {
        return {n: boxes.length, text: (boxes[boxes.length - 1].innerText || '').trim(),
                run: running};
      }
      const msgs = [...d.querySelectorAll('[class*="message"], [class*="response"], [class*="answer"]')]
        .filter(e => shown(e) && (e.innerText||'').trim().length > 0);
      if (msgs.length) {
        return {n: msgs.length, text: (msgs[msgs.length - 1].innerText || '').trim(),
                run: running};
      }
      return {n: 0, text: '', run: running};
    };
    try {
      const docs = [];
      try { docs.push(window.frames[0].document); } catch (e) {}
      for (let i = 0; i < window.frames.length; i++) {
        try { docs.push(window.frames[i].document); } catch (e) {}
      }
      docs.push(document);
      // 先在所有文档里找「执行体仍在产出」的信号, 再按原顺序取文本: 聊天帧
      // 还在跑但正文为空时, 不能落到别的帧把旧文本当成新回复。
      let runAny = false;
      const vals = docs.map(d => {
        const v = grab(d);
        runAny = runAny || !!v.run;
        return v;
      });
      const hit = vals.find(v => v.text);
      if (hit) return JSON.stringify({n: hit.n, text: hit.text, run: runAny});
      return JSON.stringify({n: 0, run: runAny,
        text: (document.body ? document.body.innerText : '').slice(-800)});
    } catch (e) { return JSON.stringify({n: 0, text: '', run: false}); }
  })()
"""


# 页面级阻塞提示(2026-12-20 实机): CodeBuddy 积分/额度耗尽时, 对话里只插一条提示
# 文案("您账户下可用的积分额度已耗尽，升级会员继续完成任务"), 不进 assistantTextContent
# 容器 —— 轮询只盯"最后一条消息容器"会一直等回复, 直到 450s 超时判成普通超时。
# 每轮顺手扫可见文档, 命中即快速失败, 上层 classify 为 QUOTA_EXHAUSTED。
_NOTICE_JS = """
  (() => {
    try {
      const pats = ["账户下可用的积分额度已耗尽", "积分额度已耗尽", "升级会员继续完成任务",
                    "升级套餐继续完成", "今日免费次数已用完", "积分不足，请充值"];
      const docs = [];
      for (let i = 0; i < window.frames.length; i++) {
        try { docs.push(window.frames[i].document); } catch (e) {}
      }
      docs.push(document);
      for (const d of docs) {
        const t = (d.body && d.body.innerText) || "";
        for (const p of pats) {
          const i = t.indexOf(p);
          if (i >= 0) {
            const seg = t.slice(Math.max(0, i - 30), i + p.length + 30);
            const line = (seg.split(/\\n+/).find(x => x.indexOf(p) >= 0) || p).trim();
            return line.slice(0, 120);
          }
        }
      }
    } catch (e) {}
    return "";
  })()
"""


def _cb_turn_snapshot(val: str, running: bool, *, waiting: bool = False,
                      error: str = "") -> dict:
    """CodeBuddy DOM 观测 -> TurnJudge 快照（B3-01 T3）。

    任意正文都可能是正常答案，因此调用方的 TurnJudge 关闭候选失败标记检查，
    错误只通过页面级提示字段（error）与等待卡片（waiting）进入判定。
    """
    running = bool(running)
    return {
        "streaming": running,
        "waiting": bool(waiting),
        "error": str(error or ""),
        "final": "",
        "candidate_text": "" if running else str(val or ""),
        "aborted": False,
        "timed_out": False,
    }


def _poll_verdict(val: str, n_now: int, running: bool, prev: str,
                  fresh_seen: bool, baseline: str, base_n: int,
                  prompt_head: str, text: str) -> tuple[str, bool]:
    """一轮采集结果的判定(纯函数, 可离线测试)。返回 (动作, fresh_seen)。

    动作:
      "wait"  —— 执行体仍在产出 / 过渡态 / 还是旧内容 / 只有提问: 候选作废;
      "again" —— 像是回复, 留到下一轮比对(连续两轮不变才算完成);
      "done"  —— 与上一轮完全相同, 才是最终回复。
    """
    if n_now > base_n:
        # 两次答案相同(例如连着问 1+1)时只比文本会把新回复当成没变化,
        # 所以条数也要看。
        fresh_seen = True
    if running or not val or _is_transient(val):
        return "wait", fresh_seen
    if baseline and val == baseline and not fresh_seen:
        return "wait", fresh_seen       # 画面没动,仍是发送前旧内容
    stripped = val.strip()
    # 只拒绝"几乎就是提问本身"的候选。答案常常紧跟在提问后面, 长提问
    # (3.6k 字) 下回显+短答案总长可能只比提问多几十字 —— 用 +80 的
    # 余量会把它误判成提问(实测长文题空回复)。
    # 2026-12-20 实机: 原始前缀比对会被 DOM 渲染打败 —— 回显把换行渲染成空行
    # (「[原任务上下文]\n原任务：…」→「[原任务上下文]\n\n原任务：…」),
    # startswith 失败 → 把提问回显当回复, 十几秒就把任务标 done(回复=提问)。
    # 归一化空白后再比前缀与长度。
    _sq = lambda s: _re_mod.sub(r"\s+", "", s or "")
    if prompt_head and _sq(stripped).startswith(_sq(prompt_head)) \
            and len(_sq(stripped)) < len(_sq(text)) + 16:
        return "wait", fresh_seen       # 只有提问, 回答还没出来
    if val == prev:
        return "done", fresh_seen
    return "again", fresh_seen


async def _cb_send_and_collect_async(text: str, timeout: float,
                                     prefilled: bool = False,
                                     keep_attachments: bool = False) -> str:
    import websockets

    _STOP_REQUEST.clear()
    target = await _find_chat_target()
    if not target:
        await _open_chat_view()
        target = await _find_chat_target()
    if not target:
        raise RuntimeError("未找到 CodeBuddy 聊天面板(自动恢复失败)")

    async with websockets.connect(target["webSocketDebuggerUrl"],
                                  max_size=30 * 1024 * 1024) as ws:
        # 2026-12-19 免焦点渲染保活: 后台被遮挡时页面 visibilityState=hidden,
        # 用 CDP 焦点模拟让页面保持可见可渲染(不抢 OS 前台/焦点).
        try:
            await ws.send(json.dumps({
                "id": 0, "method": "Emulation.setFocusEmulationEnabled",
                "params": {"enabled": True}}))
            while True:
                _fm = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
                if _fm.get("id") == 0:
                    break
        except Exception:
            pass
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            await ws.send(json.dumps({"id": eid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == eid:
                    return m.get("result") or {}

        async def ev(expr):
            r = await call("Runtime.evaluate", {"expression": expr,
                                                "returnByValue": True})
            if "exceptionDetails" in r:
                raise RuntimeError(
                    (r["exceptionDetails"].get("exception") or {}).get("description", "")[:200])
            return (r.get("result") or {}).get("value")

        # 0) 默认不碰 OS 焦点：正常后台可见窗口直接走 CDP；
        #    仅页面被最小化/隐藏时无激活恢复窗口后再激活页面。
        try:
            vis_cb = await ev("document.visibilityState")
        except Exception:
            vis_cb = "visible"
        if vis_cb != "visible":
            _bring_to_front(activate=False)
            await asyncio.sleep(0.5)
            try:
                await call("Page.bringToFront")
            except Exception:
                pass
            await asyncio.sleep(0.4)
        try:
            base = json.loads(await ev(_BASE_JS) or "{}")
        except (ValueError, TypeError):
            base = {"count": 0, "last": ""}
        baseline = base.get("last", "")
        base_count = int(base.get("count", 0) or 0)
        # 发送前的 AI 正文条数: 轮询时"条数增加"才算新回复(两次答案相同也能识别)
        base_assist_n = 0
        try:
            _b0 = json.loads(await ev(_POLL_JS) or "{}")
            base_assist_n = int(_b0.get("n") or 0)
        except Exception:
            base_assist_n = 0

        async def _send_normal() -> None:
            """常规输入框发送(步骤 1–4)。"""

            # 1) 聚焦可见的编辑器。**带附件时不能全选** —— 附件 chip 就在编辑器里,
            #    全选后 insertText 会把 chip 一起替换掉, 模型那边就"没有附件"
            #    (2026-12-12 实测: 附件框显示正常, 模型却回「未检测到附件文件」)。
            #    不带附件时全选是为了覆盖残留草稿(多标签下第一个 contenteditable
            #    属于别的标签, 必须用 shown 判定)。
            pick = await ev(_FOCUS_JS if keep_attachments else _SELECT_ALL_JS)
            if pick != "ok":
                raise RuntimeError("未找到 CodeBuddy 输入框(聊天面板可能未打开)")

            # 2) 输入(prefilled=True 时技能/文本已由调用方写入, 只负责发送)
            if not prefilled:
                await call("Input.insertText", {"text": text})
                await asyncio.sleep(0.4)

            # 3) 发送多级策略(前一级自检失败才走下一级):
            #    ① 可见编辑器上的 JS keydown Enter  ② CDP Enter
            #    ③ 可见发送图标上的可信鼠标点击(webview 内层, frame 坐标)
            pt = await ev(_SEND_PT_JS)

            async def try_send(method: str) -> str:
                if method == "js-enter":
                    return await ev(_ENTER_JS)
                if method == "cdp-enter":
                    for typ in ("keyDown", "keyUp"):
                        await call("Input.dispatchKeyEvent",
                                   {"type": typ, "key": "Enter", "code": "Enter",
                                    "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
                    return "ok"
                if method == "click-send":
                    if not pt:
                        return "no-btn"
                    await _trusted_click(call, pt)
                    return "ok"
                return "unknown"

            # 2026-12-19 实机: 多行推进文本的前 24 字可能包含换行，UI 会把
            # 换行渲染成空行，导致发送自检找不到标记、误判“发送未生效”并重试；
            # 用第一个非空行做标记（无换行，稳定出现在用户气泡里）。
            _head = next((ln.strip() for ln in (text or "").splitlines()
                          if ln.strip()), (text or "").strip())
            sent_js = _sent_js(json.dumps(_head[:24]))
            sent = "no"
            for method in ("js-enter", "cdp-enter", "click-send"):
                await try_send(method)
                await asyncio.sleep(1.5)
                sent = await ev(sent_js)
                _dbg_cb("send via %s -> %s" % (method, sent))
                if sent == "ok":
                    break
            if sent != "ok":
                raise RuntimeError("CodeBuddy 发送未生效(三级发送均无效)")

            # 4) 发送自检: 可见消息容器数应增加(用户气泡入列)
            count_now = int(await ev(_COUNT_JS) or 0)
            if count_now <= base_count:
                await asyncio.sleep(2.5)
                count_now = int(await ev(_COUNT_JS) or 0)
                if count_now <= base_count:
                    raise RuntimeError(
                        "CodeBuddy 发送未生效(消息容器未增加,可能未登录或界面拦截)")

        # 「等你回答」卡片在: 这一条文本就是回答它(点选项 / 自定义回答), 不走
        # 常规输入框 —— 卡在的时候常规输入框根本发不出去。
        _ask = await _ask_state(ev)
        if _ask.get("present"):
            await _answer_ask(call, ev, text, _ask)
        else:
            await _send_normal()

        # 5) 轮询 AI 回复: 最后一个可见消息容器的全文(可能是整个会话容器,
        #    旧文本会前缀混入)。新回复判定: val != 发送前基线 且 非过渡态,
        #    稳定×2 才返回; 命中后剥离基线前缀, 只留新增部分。
        #    2026-12-13: 新对话里"最后一个容器"可能只是**用户提问本身**(回答
        #    还没渲染), 一次稳定就返回会把提问当回复(长文题实测)。纯提问候选
        #    直接丢弃, 继续等。
        prompt_head = (text or "").strip()[:24]
        deadline = time.time() + timeout
        prev = ""
        fresh_seen = False    # AI 正文条数已超过发送前: 确实来了新回复
        last_candidate = ""
        last_seen_text = ""   # 流式中最后看到的非空正文（超时时作为部分结果）
        # B3-01 T3: 与 Trae 共用 TurnJudge 判定终态；2 次稳定语义由
        # stable_threshold=1（第 2 次相同观测即 done）承载。
        judge = result_judge.TurnJudge(waiting_threshold=1, stable_threshold=1,
                                       check_candidate_markers=False)
        try:
            import desk_lock as _dl_w
            _wait_cm = _dl_w.wait_scope()
        except Exception:
            import contextlib as _cl_w
            _wait_cm = _cl_w.nullcontext()
        with _wait_cm:
            while time.time() < deadline:
                await asyncio.sleep(4)
                if _STOP_REQUEST.is_set():
                    jr = judge.observe({"aborted": True, "streaming": False,
                                        "candidate_text": last_candidate})
                    if jr.get("status") == "stopped":
                        err = RuntimeError("用户已停止当前回合")
                        err.partial_text = jr.get("text") or ""
                        err.stopped = True
                        raise err
                raw = await ev(_POLL_JS)
                try:
                    pv = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except Exception:
                    pv = {"n": 0, "text": str(raw or "")}
                val = (pv.get("text") or "").strip()
                if val and not _is_transient(val):
                    last_seen_text = val
                if not pv.get("run"):
                    # 执行体停下提问: 「等你回答」卡片在 = 这一轮到此为止, 把题目和
                    # 选项并进回复交给分叉策略(不等"连续两轮稳定", 卡片本身就是终态)。
                    ask = await _ask_state(ev)
                    if ask.get("present"):
                        jr = judge.observe(
                            _cb_turn_snapshot(val, False, waiting=True))
                        if jr.get("status") == "waiting_user":
                            return _clean_reply(_compose_ask(val, ask))
                    # 页面级阻塞提示(额度/积分耗尽等): 等下去只会白等到超时, 立即失败
                    _notice = ""
                    try:
                        _notice = await ev(_NOTICE_JS) or ""
                    except Exception:
                        _notice = ""
                    if _notice:
                        jr = judge.observe(
                            _cb_turn_snapshot("", False, error=_notice))
                        if jr.get("status") == "failed":
                            raise RuntimeError(
                                "CodeBuddy 积分额度不足(页面提示): %s" % _notice)
                # 2026-12-14: 必须等「停止生成」按钮消失且文本连续两轮不变才算完成。
                # 一轮回答会分多段渲染(「我先检查一下」→ 工具步骤 → 最终回复), 旧逻辑
                # "条数一增加就返回"会把中间一段当成最终回复, 执行体后面的提问就丢了。
                action, fresh_seen = _poll_verdict(
                    val, int(pv.get("n") or 0), bool(pv.get("run")), prev,
                    fresh_seen, baseline, base_assist_n, prompt_head, text)
                if action != "wait" and val:
                    last_candidate = val
                jr = judge.observe(_cb_turn_snapshot(
                    val if action != "wait" else "", bool(pv.get("run"))))
                if action == "done" and jr.get("status") == "done":
                    if baseline and val.startswith(baseline):
                        val = val[len(baseline):].strip() or val
                    return _clean_reply(val)
                prev = val if action == "again" else ""
        # 2026-12-18 实机: 复杂 skill 任务 194s 才落盘，180s 超时旧实现返回空串，
        # 上层把空回复当 done（任务假成功）；改为明确抛出超时，让任务落 failed。
        partial_src = last_candidate or last_seen_text
        if partial_src and baseline and partial_src.startswith(baseline):
            partial_src = partial_src[len(baseline):].strip() or partial_src
        jr = result_judge.timeout_result(partial_src)
        partial = jr.get("text") or "" if jr.get("status") == "uncertain" else ""
        if partial:
            raise result_judge.PartialTimeout(
                "CodeBuddy 回复超时(%.0fs)，仅采集到部分正文" % timeout,
                partial_text=partial, error_code=jr.get("error_code") or "TIMEOUT",
                uncertain=True)
        raise TimeoutError(
            "CodeBuddy 回复超时(%.0fs)，未拿到最终回复" % timeout)


async def _select_model_async(name_prefix: str) -> str:
    """展开模型选择器,匹配免费/低价档并点击。

    所有 DOM 查询走 window.frames[0].document(聊天面板在内层 iframe)。
    选项匹配:① 含 0.00x → ② 全名前缀。
    """
    import websockets

    target = await _find_chat_target()
    if not target:
        await _open_chat_view()
        target = await _find_chat_target()
    if not target:
        raise RuntimeError("未找到 CodeBuddy 聊天面板(自动恢复失败)")

    async with websockets.connect(target["webSocketDebuggerUrl"],
                                  max_size=10 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            await ws.send(json.dumps({"id": eid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == eid:
                    return m.get("result") or {}

        # 找模型选择器按钮(宽匹配:class/aria/模型名/倍率,rect 判可见,frame 兜底)
        # 先 ESC 清场：模型面板打开时触发器会被遮住
        await call("Input.dispatchKeyEvent",
                   {"type": "keyDown", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await call("Input.dispatchKeyEvent",
                   {"type": "keyUp", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.4)
        rect_raw = await call("Runtime.evaluate", {"expression": """
            (() => {
              // 多标签聊天: 隐藏标签的芯片也留在 DOM 里, 必须挑可见的那个
              const shown = (doc, e) => {
                if (!e.offsetParent) return false;
                for (let a = e; a && a !== doc.body; a = a.parentElement) {
                  const s = getComputedStyle(a);
                  if (s.visibility === 'hidden' || s.display === 'none') return false;
                }
                const r = e.getBoundingClientRect();
                return r.width > 2 && r.height > 2;
              };
              const tryDoc = (doc) => {
                const byClass = [...doc.querySelectorAll('[class*="model-select-module_trigger"]')]
                  .filter(e => shown(doc, e))[0];
                if (byClass) {
                  const r = byClass.getBoundingClientRect();
                  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                         cur: byClass.getAttribute('aria-label') || '',
                                         txt: (byClass.textContent || '').trim().slice(0, 30)});
                }
                const b = [...doc.querySelectorAll('button, [role="combobox"]')]
                  .find(x => {
                    if (!shown(doc, x)) return false;
                    const a = (x.getAttribute('aria-label') || '').toLowerCase();
                    const txt = (x.textContent || '').toLowerCase();
                    return a.includes('model') || a.includes('模型')
                      || txt.includes('hy4') || txt.includes('0.15x')
                      || txt.includes('0.03x') || txt.includes('0.00x')
                      || /(minimax|deepseek|glm|kimi|qwen|mimo|step)/.test(txt);
                  });
                if (!b) return null;
                const r = b.getBoundingClientRect();
                return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                       cur: b.getAttribute('aria-label') || '',
                                       txt: (b.textContent || '').trim().slice(0, 30)});
              };
              let hit = tryDoc(document);
              if (!hit) {
                for (let i = 0; i < window.frames.length && !hit; i++) {
                  try { hit = tryDoc(window.frames[i].document); } catch (e) {}
                }
              }
              return hit;
            })()
        """, "returnByValue": True})
        raw = (rect_raw.get("result") or {}).get("value")
        if not raw:
            raise RuntimeError("未找到模型选择器按钮")
        p = json.loads(raw)
        current = p.get("cur", "") + " " + p.get("txt", "")
        # 已是目标档 → 不用切
        if _readback_matches(current, name_prefix):
            return "already:" + current.strip()
        if ("0.00x" in current
                and any(k in name_prefix.lower() for k in ("free", "免费", "0.00"))):
            return "already:" + current

        # 点击展开下拉(先 ESC 清场,防旧下拉盖住按钮)
        await call("Input.dispatchKeyEvent",
                   {"type": "keyDown", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await call("Input.dispatchKeyEvent",
                   {"type": "keyUp", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.4)
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})
        await asyncio.sleep(1.5)

        # 枚举选项:叶子节点匹配 0.00x,fixed portal 的 offsetParent 为 null,
        # 所以可见性用 rect 尺寸判断(不用 offsetParent),扫描含全部子 frame
        result = await call("Runtime.evaluate", {"expression": """
            (() => {
              const NAME = __NAME__;
              const scan = (doc) => {
                const all = [...doc.querySelectorAll('*')].filter(e => !e.children.length);
                // 只在弹出的下拉/面板里找，避免点到聊天历史里的同名模型标签
                const panelLeaves = all.filter(e => e.closest(
                  '[role=option],[role=menuitem],[role=listbox],[class*="dropdown"],[class*="popover"]'));
                const leaves = panelLeaves.length ? panelLeaves : all;
                const cands = leaves.map(e => {
                  const t = (e.textContent || '').trim();
                  if (!t.startsWith(NAME)) return null;
                  const r = e.getBoundingClientRect();
                  if (r.width <= 0 || r.height <= 0) return null;
                  const rest = t.slice(NAME.length);
                  if (rest.startsWith('.')) return null;
                  let score = 9;
                  if (!rest) score = 1;
                  else if (/^\\s*\\d/.test(rest)) score = 2;
                  else if (/^\\s*[\\u4e00-\\u9fff]/.test(rest)) score = 3;
                  else if (/^\\s/.test(rest)) score = 8; // 另一个模型名的前缀
                  return score < 9 ? {e, score} : null;
                }).filter(Boolean);
                if (cands.length) {
                  cands.sort((a, b) => a.score - b.score);
                  const byName = cands[0].e;
                  const r = byName.getBoundingClientRect();
                  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                         label: (byName.textContent || '').trim().slice(0, 40)});
                }
                // 只有显式要免费档时才按 0.00x 兜底，否则会永远选 Hy4 flash
                const wantFree = /free|免费|0[.]00/i.test(NAME);
                const byPrice = wantFree ? leaves.find(e => {
                  const t = (e.textContent || '').trim();
                  if (!/0[.]00x/.test(t)) return false;
                  const r = e.getBoundingClientRect();
                  return r.width > 0 && r.height > 0;
                }) : null;
                if (byPrice) {
                  const r = byPrice.getBoundingClientRect();
                  return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2,
                                         label: (byPrice.textContent || '').trim().slice(0, 40)});
                }
                return null;
              };
              let hit = scan(document);
              if (!hit) {
                for (let i = 0; i < window.frames.length && !hit; i++) {
                  try { hit = scan(window.frames[i].document); } catch (e) {}
                }
              }
              return hit;
            })()
        """.replace("__NAME__", json.dumps(name_prefix)), "returnByValue": True})
        raw2 = (result.get("result") or {}).get("value")
        if not raw2:
            raise RuntimeError("模型下拉里没有匹配 " + name_prefix + " 的选项")
        p2 = json.loads(raw2)

        # 点击选项：优先 DOM click 到 modelItem 行（叶子/mouse 点击在 2026-12
        # 版本不会触发切换）；DOM 失败再退回真实鼠标。
        # 2026-12-21 实机: 不能按"整帧第一个同名叶子"找 —— 聊天帧里旧回复的模型芯片
        # (cb-turn-model-chip__name)、别处触发器都可能写着同一个 "Hy4 flash", 排在
        # 下拉项前面; 点到它们不会报错、芯片却仍是旧模型(切免费档失败 readback=GLM-5.4)。
        # 用上面 scan 给的下拉项坐标就近认叶子, 且只点带 modelItem 的行。
        clicked = await call("Runtime.evaluate", {
            "expression": """
            (() => {
              const NAME = __NAME__;
              const X = __X__, Y = __Y__;
              const docs = [];
              for (let i = 0; i < window.frames.length; i++) {
                try { docs.push(window.frames[i].document); } catch (e) {}
              }
              docs.push(document);
              let el = null;
              for (const d of docs) {
                if (el) break;
                for (const e of d.querySelectorAll('*')) {
                  if (e.children.length) continue;
                  if ((e.textContent || '').trim() !== NAME) continue;
                  const r = e.getBoundingClientRect();
                  if (r.width <= 0 || r.height <= 0) continue;
                  if (Math.abs((r.x + r.width / 2) - X) > 8
                      || Math.abs((r.y + r.height / 2) - Y) > 8) continue;
                  el = e; break;
                }
              }
              if (!el) return 'none';
              const row = el.closest('[class*="modelItem"]');
              if (!row) return 'none';
              row.click();
              return 'clicked';
            })()
            """.replace("__NAME__", json.dumps(p2["label"]))
               .replace("__X__", repr(float(p2["x"])))
               .replace("__Y__", repr(float(p2["y"]))),
            "returnByValue": True})
        if ((clicked.get("result") or {}).get("value") != "clicked"):
            await call("Input.dispatchMouseEvent",
                       {"type": "mousePressed", "x": p2["x"], "y": p2["y"],
                        "button": "left", "clickCount": 1})
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseReleased", "x": p2["x"], "y": p2["y"],
                        "button": "left", "clickCount": 1})
        await asyncio.sleep(2.0)
        # 关掉可能仍展开的面板，避免下一次 select_model 找不到触发器
        await call("Input.dispatchKeyEvent",
                   {"type": "keyDown", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        await call("Input.dispatchKeyEvent",
                   {"type": "keyUp", "key": "Escape", "code": "Escape",
                    "windowsVirtualKeyCode": 27})
        # 回读：确认**可见**的模型触发器已显示目标模型，避免“点了但没生效”。
        # 芯片是 React 状态，点击后面板关掉才刷新，实测有 ~2-4s 延迟：单次读取
        # 会把「上一步选的模型」当成这次的结果(2026-12-12 实测 5/17 误判)。
        readback = ""
        for _ in range(8):
            await asyncio.sleep(1.0)
            rb = await call("Runtime.evaluate", {
                "expression": _doc_js(r"""
                  const b = shownAll('.model-select-module_trigger_pptam,[role=combobox],[class*="model-select"] button');
                  return b.length ? (b[b.length-1].innerText||'').trim() : '';
                """),
                "returnByValue": True})
            readback = ((rb.get("result") or {}).get("value") or "")
            if readback and _readback_matches(readback, name_prefix):
                return "verified:" + readback
        if readback:
            return "selected:%s;readback:%s" % (p2["label"], readback)
        return "selected:" + p2["label"]


def select_model(name_prefix: str = "Hy4Free") -> str:
    """对外:自动选择免费/低价模型档。同步入口。"""
    ensure_cb()
    return asyncio.run(_select_model_async(name_prefix))


# =====================================================================
# 产品档位: 上下文 / 思考强度 (2026-12-13 实读并实现)
#
# 入口: 模型面板里 hover 模型行 → 弹出信息层, 里面是「上下文」「思考强度」
# 两个 input[type=range](离散档, min..max, aria-valuetext = 档位文案)。
#
# 两个实测到的产品行为, 必须写进调用方的心智模型:
#   1. 改某个模型的档位 = **顺带把这个模型设为当前模型**(实测: 只改滑杆值,
#      芯片就从 Hy4 flash 变成 GLM-5.3)。所以切档位前要先想清楚用哪个模型。
#   2. 滑杆值必须用原生 setter 改(React 受控组件); **不能发方向键**——
#      CodeBuddy 的模型下拉会监听方向键做选项导航, 会把模型切走(实测踩过)。
# =====================================================================
# hover 用 **JS 派发 pointerover** 代替真实鼠标: 合成事件 0.5s 内就能把滑杆层打出来,
# 而 CDP 鼠标事件在窗口不在前台时被节流到 ~5s/个(2026-12-13 实测)。
# 真实鼠标保留作回退。
_CB_ROW_POINTER_JS = _doc_js(r"""
  const T = %s;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const low = s => norm(s).replace(/[^0-9a-z\u4e00-\u9fff]/gi, '').toLowerCase();
  const it = [...d.querySelectorAll('div,li,button,[role=option]')]
    .filter(e => shown(e) && !e.closest('[class*="inputBottom"]')
              && low(e.innerText).startsWith(T) && norm(e.innerText).length < 60)
    .sort((a, b) => norm(a.innerText).length - norm(b.innerText).length)[0];
  if (!it) return '"none"';
  it.scrollIntoView({block: 'center', behavior: 'instant'});
  const r = it.getBoundingClientRect();
  const mk = () => new d.defaultView.PointerEvent('pointerover',
    {bubbles: true, cancelable: true, view: d.defaultView,
     clientX: Math.round(r.x + r.width / 2), clientY: Math.round(r.y + r.height / 2),
     pointerType: 'mouse', pointerId: 1, isPrimary: true});
  it.dispatchEvent(mk());
  let p = it.parentElement;
  for (let i = 0; i < 3 && p; i++, p = p.parentElement) p.dispatchEvent(mk());
  return JSON.stringify({x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2), text: norm(it.innerText)});
""")

_CB_ROW_JS = _doc_js(r"""
  const T = %s;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  // 与 Python 侧的 key 用同一套归一化(去掉所有非字母数字中文):
  // 只去连字符/空格会留下点号('GLM-5.3' → 'glm5.3'), 而 key 是 'glm53', 前缀对不上
  const low = s => norm(s).replace(/[^0-9a-z\u4e00-\u9fff]/gi, '').toLowerCase();
  const c = [...d.querySelectorAll('div,li,button,[role=option]')]
    .filter(e => shown(e) && !e.closest('[class*="inputBottom"]')
              && low(e.innerText).startsWith(T) && norm(e.innerText).length < 60);
  if (!c.length) return '"none"';
  c.sort((a, b) => norm(a.innerText).length - norm(b.innerText).length);
  const it = c[0];
  // 只滚面板自己的列表容器: scrollIntoView 会把行滚到「视口中央」,
  // 而 CodeBuddy 的视口中央常落在输入框下方, hover 直接落空(2026-12-13 实测)
  let box = it.parentElement;
  while (box && box !== d.body) {
    const cs = getComputedStyle(box);
    if (/(auto|scroll)/.test(cs.overflowY) && box.scrollHeight > box.clientHeight + 4) break;
    box = box.parentElement;
  }
  if (box && box !== d.body) {
    const br = box.getBoundingClientRect(), r = it.getBoundingClientRect();
    if (r.top < br.top + 10 || r.bottom > br.bottom - 10) {
      box.scrollTop += (r.top + r.height / 2) - (br.top + br.height / 2);
    }
  }
  return JSON.stringify({text: norm(it.innerText), scrolled: !!(box && box !== d.body)});
""")

_CB_ROW_RECT_JS = _doc_js(r"""
  const T = %s;
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const low = s => norm(s).replace(/[^0-9a-z\u4e00-\u9fff]/gi, '').toLowerCase();
  const c = [...d.querySelectorAll('div,li,button,[role=option]')]
    .filter(e => shown(e) && !e.closest('[class*="inputBottom"]')
              && low(e.innerText).startsWith(T) && norm(e.innerText).length < 60);
  if (!c.length) return '"none"';
  c.sort((a, b) => norm(a.innerText).length - norm(b.innerText).length);
  const it = c[0], r = it.getBoundingClientRect();
  const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
  const hit = d.elementFromPoint(cx, cy);
  // 严格: 鼠标下面必须就是行或行的子元素(被输入框盖住时 hover 不会触发)
  return JSON.stringify({x: Math.round(cx), y: Math.round(cy), text: norm(it.innerText),
                         hit: !!hit && (hit === it || it.contains(hit)),
                         cover: hit ? String(hit.className || hit.tagName).slice(0, 60) : null});
""")

_CB_TRIG_JS = _doc_js(r"""
  const b = shownAll('[class*="model-select-module_trigger"]')[0];
  if (!b) return null;
  const r = b.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
                         text: (b.innerText || '').trim().slice(0, 40)});
""")

_CB_SLIDERS_JS = _doc_js(r"""
  const out = [];
  for (const name of ['上下文', '思考强度']) {
    const el = shownAll('[aria-label="' + name + '"]')[0];
    if (!el) { out.push({name, missing: true}); continue; }
    out.push({name, tag: el.tagName.toLowerCase(), type: el.type,
              min: el.min, max: el.max, value: el.value,
              vtext: el.getAttribute('aria-valuetext'),
              panel_open: shownAll('[class*="model-select-module_trigger"]').length > 0});
  }
  return JSON.stringify(out);
""")

# hover 层的整段文案: 没有滑杆的项(产品只给固定档)只能从这里读当前值。
# 例: Hy4 flash 的层里是「思考强度 High」但没有可调控件(2026-12-13 实测)。
_CB_LAYER_TEXT_JS = _doc_js(r"""
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const holders = shownAll('[class*="model-select-module"]')
    .filter(e => /上下文|思考强度/.test(norm(e.innerText)) && norm(e.innerText).length < 1200)
    .filter(e => e.getBoundingClientRect().width > 200);
  if (!holders.length) return '""';
  holders.sort((a, b) => norm(a.innerText).length - norm(b.innerText).length);
  return JSON.stringify(norm(holders[0].innerText));
""")

# JS 原生 setter: 不产生任何鼠标/键盘事件, 不会触发下拉的选项导航
_CB_SET_JS = _doc_js(r"""
  const name = %s, want = %s;
  const el = shownAll('[aria-label="' + name + '"]')[0];
  if (!el) return '"missing"';
  const win = d.defaultView;
  const desc = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'value');
  const before = el.value;
  if (desc && desc.set) desc.set.call(el, want); else el.value = want;
  el.dispatchEvent(new win.Event('input', {bubbles: true}));
  el.dispatchEvent(new win.Event('change', {bubbles: true}));
  return JSON.stringify({before, after: el.value});
""")

_CB_PANEL_ROWS_JS = _doc_js(r"""
  return JSON.stringify([...d.querySelectorAll('div,li,button,[role=option]')]
    .filter(e => shown(e) && /\d+(\.\d+)?\s*[x×]/.test((e.innerText || ''))).length);
""")

_CB_KIND_LABEL = {"context": "上下文", "thinking": "思考强度"}


async def _cb_esc(call, times: int = 1) -> None:
    for _ in range(times):
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.35)


async def _cb_panel_open(call, ev) -> dict:
    """确保 CodeBuddy 模型面板开着。返回芯片 {x, y, text}。

    先数一次行, 有行就直接用, 没行立刻点芯片再轮询(先空等再点会白花十几秒)。
    """
    await _cb_esc(call, 2)
    trig = json.loads(await ev(_CB_TRIG_JS) or "null")
    if not trig:
        raise RuntimeError("未找到 CodeBuddy 模型芯片")
    if json.loads(await ev(_CB_PANEL_ROWS_JS) or "0"):
        return trig
    for attempt in range(3):
        for typ in ("mousePressed", "mouseReleased"):
            await call("Input.dispatchMouseEvent",
                       {"type": typ, "x": trig["x"], "y": trig["y"],
                        "button": "left", "clickCount": 1})
        for _ in range(20):
            await asyncio.sleep(0.4)
            if json.loads(await ev(_CB_PANEL_ROWS_JS) or "0"):
                return trig
        _dbg_cb("打开模型面板 第%d次" % (attempt + 1))
    raise RuntimeError("CodeBuddy 模型面板打不开(点了 3 次芯片)")


async def _cb_hover_row(call, ev, key: str, timeout: float = 20.0) -> tuple:
    """移开 → 行滚到中央(先滚, 等一帧, 再取坐标) → 移到行上 → 等 hover 层出现。

    返回 (行坐标, 滑杆列表, 层文案)。滑杆允许部分缺失: 有些模型只有「上下文」
    可调、「思考强度」是固定值(层里只有文本), 那也算层出来了。
    """
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        # 先试 JS pointerover(0.5s 级, 不受鼠标节流影响)
        row = json.loads(await ev(_CB_ROW_POINTER_JS % json.dumps(key)) or '"none"')
        if isinstance(row, dict) and "x" in row:
            last = row
            for _ in range(12):
                await asyncio.sleep(0.15)
                sl = json.loads(await ev(_CB_SLIDERS_JS) or "[]")
                text = str(json.loads(await ev(_CB_LAYER_TEXT_JS) or '""'))
                has_any = bool(sl) and any(not s.get("missing") for s in sl)
                if has_any or ("思考强度" in text or "上下文" in text):
                    return row, sl, text
        # 回退: 真实鼠标(移开 → 滚到位 → 移到行上)
        await call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 5, "y": 5})
        await asyncio.sleep(0.3)
        scrolled = json.loads(await ev(_CB_ROW_JS % json.dumps(key)) or '"none"')
        if not isinstance(scrolled, dict):
            continue
        await asyncio.sleep(0.45)
        row = json.loads(await ev(_CB_ROW_RECT_JS % json.dumps(key)) or '"none"')
        if not isinstance(row, dict) or "x" not in row:
            continue
        last = row
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseMoved", "x": row["x"], "y": row["y"]})
        t0 = time.time()
        while time.time() - t0 < 8.0:
            sl = json.loads(await ev(_CB_SLIDERS_JS) or "[]")
            text = str(json.loads(await ev(_CB_LAYER_TEXT_JS) or '""'))
            has_any = bool(sl) and any(not s.get("missing") for s in sl)
            if has_any or ("思考强度" in text or "上下文" in text):
                return row, sl, text
            await asyncio.sleep(0.8)
        _dbg_cb("hover 层没出来, 行=%s" % json.dumps(row, ensure_ascii=False))
    return last, None, ""


async def _product_op_async(model: str | None, kind: str | None, target: str | None,
                            timeout: float = 60.0) -> dict:
    """读/切 CodeBuddy 的产品档位。

    注意: 改档位会把该模型设为当前模型(产品行为, 见本节注释)。
    """
    import websockets

    ensure_cb()
    target_page = await _find_chat_target()
    if not target_page:
        await _open_chat_view()
        target_page = await _find_chat_target()
    if not target_page:
        raise RuntimeError("未找到 CodeBuddy 聊天面板(自动恢复失败)")

    async with websockets.connect(target_page["webSocketDebuggerUrl"],
                                  max_size=10 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method, "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == eid[0]:
                    if m.get("error"):
                        raise RuntimeError("CDP %s: %s" % (method, m["error"].get("message")))
                    return m.get("result") or {}

        async def ev(js):
            r = await call("Runtime.evaluate", {"expression": js, "returnByValue": True})
            if "exceptionDetails" in r:
                desc = (r["exceptionDetails"].get("exception") or {}).get("description", "")
                raise RuntimeError("JS 异常: %s" % desc[:160])
            return (r.get("result") or {}).get("value")

        trig = await _cb_panel_open(call, ev)
        name = model
        if not name:
            name = str(trig.get("text") or "").strip()
        if not name:
            raise RuntimeError("读不到模型名(芯片=%r)" % trig.get("text"))
        key = _re_mod.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", name.lower())

        row, sliders, layer_text = None, None, ""
        for _round in range(2):
            row, sliders, layer_text = await _cb_hover_row(call, ev, key, timeout=timeout / 2)
            if sliders is not None:
                break
            await _cb_esc(call, 2)
            trig = await _cb_panel_open(call, ev)
        if sliders is None:
            await _cb_esc(call, 2)
            raise RuntimeError("%s 的信息层没出来" % name)

        out: dict = {"model": name, "chip_before": trig.get("text")}
        kinds = [kind] if kind else ["context", "thinking"]
        for k in kinds:
            label = _CB_KIND_LABEL[k]
            s = next((x for x in sliders if x["name"] == label), None)
            if not s or s.get("missing"):
                # 产品对这个模型不给可调控件: 层里可能只有一个固定值(Hy4 系「思考强度 High」)
                fixed = None
                m = _re_mod.search(label + r"\s*([A-Za-z\u4e00-\u9fff][\w\u4e00-\u9fff.-]{0,12})",
                                   layer_text or "")
                if m:
                    fixed = m.group(1)
                out[k] = {"supported": False, "fixed": fixed,
                          "reason": ("产品对这个模型只给固定档「%s」, 没有可调控件" % fixed)
                          if fixed else "该模型的信息层里没有「%s」滑杆" % label}
                continue
            lo, hi = int(float(s["min"])), int(float(s["max"]))
            # 档位文案按 index 顺序: 依次取每个位置上的 aria-valuetext 太慢,
            # 这里用「当前值 + 文案」推出顺序列表(名称来自 model_catalog 的实读结果)
            levels = None
            try:
                import model_catalog as _mc
                info = _mc.model_info("codebuddy", name)
                if info:
                    levels = list(info.get("context_tiers" if k == "context"
                                           else "thinking_levels") or [])
            except Exception:
                levels = None
            rec = {"supported": True, "min": lo, "max": hi,
                   "current": s.get("vtext"), "current_index": int(float(s["value"])),
                   "levels": levels}
            if target is not None:
                if levels and target in levels:
                    idx = levels.index(target)
                else:
                    idx = None
                if idx is None or idx > hi:
                    rec["err"] = ("「%s」没有 %r 这一档" % (label, target)
                                  + ("(可选: %s)" % levels if levels else ""))
                else:
                    r = json.loads(await ev(_CB_SET_JS % (json.dumps(label), json.dumps(str(idx))))
                                   or "null")
                    await asyncio.sleep(1.0)
                    now = json.loads(await ev(_CB_SLIDERS_JS) or "[]")
                    n = next((x for x in now if x["name"] == label), None)
                    rec["target"] = target
                    rec["target_index"] = idx
                    rec["current"] = (n or {}).get("vtext")
                    rec["changed"] = bool(n) and int(float(n["value"])) == idx \
                        and n.get("vtext") == target
                    if not rec["changed"]:
                        rec["err"] = "设到索引 %d 后回读是 %r" % (
                            idx, (n or {}).get("vtext"))
            out[k] = rec
        await call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 5, "y": 5})
        await _cb_esc(call, 2)
        trig2 = json.loads(await ev(_CB_TRIG_JS) or "null")
        out["chip_after"] = (trig2 or {}).get("text")
        # 产品行为: 改过档位后当前模型变成被改的那个
        out["model_now"] = (trig2 or {}).get("text")
        return out


def product_params(model: str | None = None) -> dict:
    """读 CodeBuddy 当前(或指定)模型的上下文档位 / 思考强度。"""
    return asyncio.run(_product_op_async(model, None, None))


def select_context_tier(level: str, model: str | None = None) -> dict:
    """切上下文档位(如 '600K')。**注意**: CodeBuddy 里改档位会把这个模型设为当前模型。"""
    return asyncio.run(_product_op_async(model, "context", level))


def select_thinking_level(level: str, model: str | None = None) -> dict:
    """切思考强度(如 'High')。**注意**: 改档位会把这个模型设为当前模型。"""
    return asyncio.run(_product_op_async(model, "thinking", level))


def _readback_matches(readback: str, name: str) -> bool:
    """芯片回读是否就是目标模型: 归一化后做**带边界**的包含判断。

    归一化去掉空格与标点(GLM-5.4 与 GLM 5.4 同串); 'GLM-5.3' 不能命中
    'GLM-5.3-Flash'(命中点后一个字符必须是结尾或非字母数字); 'Hy4Free'
    是免费档别名, 芯片上显示 'Hy4 flash'。
    """
    norm = lambda s: _re_mod.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (s or "").lower())
    key = norm({"hy4free": "hy4 flash"}.get((name or "").lower(), name))
    if not key:
        return False
    # 芯片上常跟着价格倍率(「DeepSeek V4.1 Flash 0.11x」): 先去掉倍率, 否则
    # 归一化后目标名后面接着价格数字, 会被边界检查判成"另一个模型名"
    chip = _re_mod.sub(r"\d+(?:\.\d+)?\s*[xX]\b", " ", readback or "")
    c = norm(chip)
    i = c.find(key)
    while i >= 0:
        rest = c[i + len(key):]
        if not rest or not rest[0].isalnum():
            return True
        i = c.find(key, i + 1)
    return False


_NEW_CHAT_JS = r"""
  (() => {
    const vis = e => { const r = e.getBoundingClientRect();
      return r.width > 5 && r.height > 5; };
    const b = [...document.querySelectorAll('[aria-label]')].filter(e => vis(e)
      && (e.getAttribute('aria-label') || '').startsWith('创建新对话'))[0];
    if (!b) return null;
    const r = b.getBoundingClientRect();
    return JSON.stringify({x: r.x + r.width / 2, y: r.y + r.height / 2});
  })()
"""

# 当前活动标签的状态: 标题 / 可见的用户消息数 / 可见编辑器里的草稿
# (编辑器是 Slate: 占位文案是 [data-slate-placeholder] 节点, 零宽节点是
#  data-slate-zero-width; 草稿 = 去掉这两类节点后的 textContent)
_TAB_STATE_JS = _doc_js(r"""
  try {
    const tab = shownAll('[class*="cb-tab-strip__tab--active"]')[0];
    const ed = shownAll('[contenteditable=true]')[0];
    let draft = null;
    if (ed) {
      const c = ed.cloneNode(true);
      c.querySelectorAll('[data-slate-placeholder],[data-slate-zero-width]')
        .forEach(n => n.remove());
      draft = (c.textContent || '').replace(/[\u200b\ufeff]/g, '').trim();
    }
    return JSON.stringify({
      tab: tab ? (tab.innerText || '').trim() : '',
      users: shownAll('[class*="userMessageText"]').length,
      draft: draft});
  } catch (e) { return '{"tab":"?","users":-1,"draft":null}'; }
""")

# 清空可见编辑器的草稿: 内层窗口的选区 + execCommand('delete')。注意选区和
# execCommand 都必须用**内层** window/document(这段 JS 跑在外层 shell 上,
# 直接写 window.getSelection() / document.execCommand 操作的是 shell 自己)。
_CLEAR_DRAFT_JS = _doc_js(r"""
  try {
    const w = window.frames[0];
    const ed = shownAll('[contenteditable=true]')[0];
    if (!ed) return 'none';
    ed.focus();
    const s = w.getSelection(); const r = d.createRange();
    r.selectNodeContents(ed); s.removeAllRanges(); s.addRange(r);
    const ok = d.execCommand('delete');
    return ok ? 'ok' : 'noop';
  } catch (e) { return 'err:' + String(e).slice(0, 60); }
""")


async def _cb_tab_state() -> dict:
    import websockets
    target = await _find_chat_target()
    if not target:
        return {"tab": "", "users": -1, "draft": None}
    async with websockets.connect(target["webSocketDebuggerUrl"],
                                  open_timeout=10, max_size=10 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                  "params": {"expression": _TAB_STATE_JS,
                                             "returnByValue": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if m.get("id") == 1:
                v = ((m.get("result") or {}).get("result") or {}).get("value")
                try:
                    return json.loads(v) if isinstance(v, str) else {}
                except ValueError:
                    return {}


def _tab_is_blank(st: dict) -> bool:
    """活动标签是不是「全新的空对话」: 没有用户消息, 且标签还叫 New Chat。"""
    return (st.get("users") == 0
            and (st.get("tab") or "") in ("", "New Chat", "新对话"))


async def _cb_new_chat_async() -> bool:
    import websockets
    pages = _http_list()
    page = next((p for p in pages if p.get("type") == "page"
                 and p.get("webSocketDebuggerUrl")), None)
    if not page:
        return False
    async with websockets.connect(page["webSocketDebuggerUrl"],
                                  open_timeout=10, max_size=10 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            await ws.send(json.dumps({"id": eid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == eid:
                    return m.get("result") or {}

        r = await call("Runtime.evaluate", {"expression": _NEW_CHAT_JS,
                                             "returnByValue": True})
        raw = (r.get("result") or {}).get("value")
        if not raw:
            return False
        p = json.loads(raw)
        for typ in ("mousePressed", "mouseReleased"):
            await call("Input.dispatchMouseEvent",
                       {"type": typ, "x": p["x"], "y": p["y"],
                        "button": "left", "clickCount": 1})
    return True


def current_tab_state() -> dict:
    """对外只读: 当前活动标签 {tab, users, draft}; 读不到返回空字典。"""
    try:
        return asyncio.run(_cb_tab_state())
    except Exception:
        return {}


async def _cb_clear_draft_async() -> bool:
    import websockets
    target = await _find_chat_target()
    if not target:
        return False
    async with websockets.connect(target["webSocketDebuggerUrl"],
                                  open_timeout=10, max_size=10 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            await ws.send(json.dumps({"id": eid, "method": method,
                                      "params": params or {}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == eid:
                    return m.get("result") or {}

        async def ev(expr):
            r = await call("Runtime.evaluate", {"expression": expr,
                                                "returnByValue": True})
            return (r.get("result") or {}).get("value")

        if await ev(_FOCUS_JS) != "ok":
            return False
        await asyncio.sleep(0.2)
        await ev(_CLEAR_DRAFT_JS)
        await asyncio.sleep(0.5)
        st = json.loads(await ev(_TAB_STATE_JS) or "{}")
        if st.get("draft", "x") == "":
            return True
        # execCommand 没清掉 → 再试 CDP 按键(Ctrl+A / Backspace)
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "a", "code": "KeyA",
                        "windowsVirtualKeyCode": 65, "modifiers": 2})
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Backspace", "code": "Backspace",
                        "windowsVirtualKeyCode": 8})
        await asyncio.sleep(0.4)
        st = json.loads(await ev(_TAB_STATE_JS) or "{}")
        return st.get("draft", "x") == ""


def clear_draft() -> bool:
    """清空活动标签编辑器里的草稿文本(发送失败/中断后的残留)。"""
    try:
        return bool(asyncio.run(_cb_clear_draft_async()))
    except Exception:
        return False


def new_chat() -> bool:
    """点面板头部「创建新对话」开全新会话(任务隔离)。

    2026-12-12 实测: 此前每个任务都接在同一个对话后面, 单轮上下文涨到 10 万
    tokens(每轮都把整段历史重发), 还会把任务发进用户正在用的对话。新任务从
    空对话开始; 要续接同一会话用 follow_up。点完以「活动标签是空白新对话」
    (没有用户消息、标签还叫 New Chat) 为准, 没生效就重试一次。
    """
    try:
        for _ in range(2):
            if not asyncio.run(_cb_new_chat_async()):
                return False
            time.sleep(2.5)
            if _tab_is_blank(asyncio.run(_cb_tab_state())):
                return True
    except Exception:
        return False
    return False


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT,
                     prefilled: bool = False,
                     keep_attachments: bool = False) -> str:
    """对外:投递任务并等待 CodeBuddy 完成,返回回复文本。同步入口。

    v1.0.2:首启/重启后聊天面板(webview 内层 frame)渲染较慢,实测会出现
    "未找到 CodeBuddy 聊天面板"的时序性误报 —— 面板类错误等待 8 秒重试,
    最多 4 次;其余错误照常抛出。
    keep_attachments(2026-12-12): 编辑器里已有附件 chip 时不要全选, 否则
    insertText 会把 chip 一起替换掉, 附件等于没挂。"""
    with _cb_lock:
        last = None
        for attempt in range(1, 5):
            try:
                ensure_cb()
                return asyncio.run(_cb_send_and_collect_async(
                    text, timeout, prefilled=prefilled,
                    keep_attachments=keep_attachments))
            except Exception as e:
                last = e
                msg = str(e)
                if ("聊天面板" in msg or "chat" in msg.lower()) and attempt < 4:
                    _dbg_cb(f"chat panel not ready (attempt {attempt}/4), wait 8s retry")
                    time.sleep(8)
                    continue
                raise
        raise last  # pragma: no cover(循环内必 return 或 raise)


def stop() -> bool:
    """点聊天 UI 的停止控件终止当前回合。

    2026-12-12 实测: CodeBuddy 的停止控件是 **DIV**, 不是 <button> ——
    `aria-label="点击停止 · 连按两次 Esc"`(图标里写着 Esc), 生成开始后约 1-2s
    出现。旧实现只扫 <button> 且要求 aria 恰好是「停止」, 所以永远返回 False。
    现在扫 button/[role=button]/[aria-label], 按「包含 停止/stop/abort」匹配,
    并排除尺寸异常的滑块刻度(discrete-slider stops)。
    """
    import websockets

    STOP_JS = (
        "(function(){"
        "const vis=e=>{const r=e.getBoundingClientRect();"
        "return r.width>8&&r.height>8&&r.width<80&&r.height<80;};"
        "const hit=e=>{const a=(e.getAttribute('aria-label')||'');"
        "const t=(e.innerText||'').trim();"
        "if(!/\\u505c\\u6b62|stop|abort/i.test(a+' '+t))return false;"
        "if(/slider/i.test(String(e.className||'')))return false;"
        "return true;};"
        "const scan=(d)=>{try{const b=[...d.querySelectorAll("
        "'button,[role=button],[aria-label]')]"
        ".filter(e=>vis(e)&&hit(e))[0];"
        "if(!b)return null;const r=b.getBoundingClientRect();"
        "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2,"
        "label:(b.getAttribute('aria-label')||'').slice(0,40)});}"
        "catch(e){return null;}};"
        "let hit1=scan(document);"
        "if(!hit1){try{for(let i=0;i<window.frames.length&&!hit1;i++){"
        "hit1=scan(window.frames[i].document);}}catch(e){}}"
        "return hit1;})()"
    )

    async def _go():
        target = await _find_chat_target()
        page = target.get("webSocketDebuggerUrl") if target else None
        if not page:
            pages = _http_list()
            for pp in pages:
                if pp.get("type") == "page" and pp.get("webSocketDebuggerUrl"):
                    page = pp["webSocketDebuggerUrl"]
                    break
        if not page:
            return False
        async with websockets.connect(page, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                      "params": {"expression": STOP_JS,
                                                 "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == 1:
                    res = (m.get("result") or {}).get("result", {})
                    pt = res.get("value")
                    break
            if not pt:
                return False
            p = json.loads(pt)
            await ws.send(json.dumps({"id": 2, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mousePressed",
                                                 "x": p["x"], "y": p["y"],
                                                 "button": "left",
                                                 "clickCount": 1}}))
            await ws.send(json.dumps({"id": 3, "method": "Input.dispatchMouseEvent",
                                      "params": {"type": "mouseReleased",
                                                 "x": p["x"], "y": p["y"],
                                                 "button": "left",
                                                 "clickCount": 1}}))
            _STOP_REQUEST.set()
            return True

    try:
        return asyncio.run(_go())
    except Exception:
        return False
