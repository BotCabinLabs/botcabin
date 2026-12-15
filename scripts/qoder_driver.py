# -*- coding: utf-8 -*-
r"""qoder_driver.py —— Qoder 桌面端驱动(v1:复用 Trae 驱动已验证模板)。

状态: 预置。Qoder 0.5.17 已装(~/AppData/Local/Programs/Qoder),
CDP 9226 可用,但应用停在登录墙(Log in immediately),聊天 UI 需登录后才加载。
⇒ 用户扫码登录后,本驱动即可用(将 registry enabled 置 true 再验证)。

原理(与 trae_driver v1.1.1 同构,实测结论复用):
  Qoder(Electron,VSCode fork)以 --remote-debugging-port=9226 启动后,
  输入框 selector 需登录后在 workbench 页探测(v1 用通用输入框探测器);
  发送 = CDP Input.insertText(可信文本) + Input.dispatchKeyEvent(可信回车);
  回复 = 轮询 document.body.innerText 尾部(15s 无增长判停)。

复用 Trae 实测结论:
  1) 带工作区启动(沙箱类限制规避): 固定 ~/QoderWorkspace + ws_flag 状态机;
  2) 输入框就绪等待(登录墙/信任对话框会挡 UI);
  3) target 选择偏好 vscode-file://(排除安装器/更新空页;Qoder 用 qoder-app://,
     两类都接受,排除 file:///");
  4) 自动确认点击(关键词: 确认/允许/批准/信任/trust/allow)。

安全边界:固定 127.0.0.1:9226;只投任务文本、只收结论文本。
"""
import asyncio
import http.client
import json
import threading
import time
from pathlib import Path

from cdp_driver import _dbg  # 复用:调试日志

QODER_PORT = 9226
QODER_HOST = "127.0.0.1"
QODER_EXE_NAMES = ("Qoder.exe",)  # 注意排除 QoderWork.exe(错误产品)
QODER_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/Qoder" / "Qoder.exe",
]
POLL_TIMEOUT = 180
_qoder_lock = threading.Lock()

# 固定工作区(沙箱/信任规避,与 Trae 同策略)
QODER_WORKSPACE = Path.home() / "QoderWorkspace"
WS_FLAG = Path(__file__).resolve().parent.parent / "data" / "qoder_ws_flag.json"

# 输入框探测器(宿主机实测:Qoder 聊天输入 = .loop-rich-editor 富文本 DIV;
# 保留通用选择器族兜底,优先命中最具体的)
_FIND_JS = (
    "(function(){function deep(root,sel){let e=root.querySelector(sel);if(e)return e;"
    "const all=root.querySelectorAll('*');for(const s of all){if(s.shadowRoot){e=deep(s.shadowRoot,sel);if(e)return e;}}return null;}"
    "const sels=['.loop-rich-editor','.chat-input-v2-input-box-editable','textarea',"
    "'[contenteditable=\"true\"]','div[role=\"textbox\"]','input[type=\"text\"]'];"
    "let hit=null,sel=null;"
    "for(const s of sels){hit=deep(document,s);"
    "if(hit&&hit.getBoundingClientRect().width>10&&hit.getBoundingClientRect().height>10){sel=s;break;}"
    "hit=null;}"
    "if(!hit)return 'null';"
    "const r=hit.getBoundingClientRect();"
    "return JSON.stringify({sel:sel,tag:hit.tagName,"
    "x:Math.round(r.x+r.width/2),y:Math.round(r.y+r.height/2)});})()"
)

# 自动确认点击
_CONFIRM_JS = (
    "(function(){const kws=['\u786e\u8ba4','\u5141\u8bb8','\u6279\u51c6','\u4fe1\u4efb',"
    "'trust','confirm','allow','authorize'];"
    "const btns=document.querySelectorAll('button,[role=button],.monaco-button,div[class*=button]');"
    "for(const b of btns){const r=b.getBoundingClientRect();"
    "if(r.width<5||r.height<5)continue;"
    "const t=(b.innerText||'').trim();if(!t||t.length>40)continue;"
    "const tl=t.toLowerCase();"
    "if(kws.some(function(k){return tl.indexOf(k)>=0;})){b.click();return 'clicked:'+t;}}"
    "return 'none';})()"
)

# ---- v1.2(2026-12-05 实测): Qoder 发送三处修正 ----
# 1) "新的任务"按钮实际文本为"新的任务 Ctrl+N", 且可点击元素是祖先 <a>;
# 2) .loop-rich-editor 对 CDP Input.insertText 不生效(文字不进入编辑器模型,
#    发送按钮保持禁用) → 改用 execCommand('insertText'), 实测可写入;
# 3) 模型/额度失效时发送按钮永久禁用, 旧逻辑只报"发送未生效"误导 → 提前
#    识别"模型已失效/当前不可用/积分不足"并给人话错误。
_NEW_TASK_JS = r"""
(() => {
  const vis = e => { const r=e.getBoundingClientRect();
    return e.offsetParent!==null && r.width>2 && r.height>2; };
  const cands=[...document.querySelectorAll('a,button,[role=button],div,span')]
    .filter(e => { if(!vis(e)) return false;
      const t=(e.innerText||'').trim().replace(/\s+/g,' ');
      return /新的任务|新建任务|New Task/i.test(t) && t.length<45
             && e.getBoundingClientRect().width<420;
    });
  if(!cands.length) return 'none';
  cands.sort((a,b)=>a.getBoundingClientRect().width-b.getBoundingClientRect().width);
  const el=cands[0].closest('a,button,[role=button]')||cands[0];
  const r=el.getBoundingClientRect();
  return JSON.stringify({x:Math.round(r.x+r.width/2),
                         y:Math.round(r.y+r.height/2),tag:el.tagName});
})()
"""

_DRAFT_JS = ("(() => { const m=location.href.match(/[?&]draft=([^&]+)/);"
             "return m ? m[1] : ''; })()")

_EDITOR_TEXT_JS = ("(() => { const ed=document.querySelector('.loop-rich-editor');"
                   "return ed ? (ed.innerText||'') : null; })()")

_MODEL_BAD_JS = (r"(() => { const t=document.body.innerText||'';"
                 r"return /模型已失效|模型当前不可用|切换模型后继续|积分不足|"
                 r"额度不足|credits?\s*(exhausted|insufficient)|out of credits/i"
                 r".test(t); })()")

_CLEAR_JS = ("(() => { const ed=document.querySelector('.loop-rich-editor');"
             "if(!ed) return false; ed.focus();"
             "document.execCommand('selectAll', false, null);"
             "document.execCommand('delete', false, null); return true; })()")

_INSERT_JS = ("(() => { const ed=document.querySelector('.loop-rich-editor');"
              "if(!ed) return -1; ed.focus();"
              "document.execCommand('insertText', false, __TEXT__);"
              "return (ed.innerText||'').length; })()")

_HAS_JS = ("(() => { const ed=document.querySelector('.loop-rich-editor');"
           "return ed ? (ed.innerText||'').includes(__MARK__) : false; })()")

_SEND_BTN_JS = r"""
(() => {
  const vis=e=>e.offsetParent!==null;
  for (const e of document.querySelectorAll('button,[role=button]')) {
    if(!vis(e)) continue;
    const t=((e.innerText||'')+' '+(e.getAttribute('aria-label')||'')).trim();
    if (/发送|send/i.test(t)) {
      const r=e.getBoundingClientRect();
      return JSON.stringify({disabled:!!e.disabled,
        x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2),
        t:t.slice(0,30)});
    }
  }
  return 'none';
})()
"""


def _dbg_qoder(msg: str) -> None:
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


def qoder_running() -> bool:
    return any(_proc_image_path(n) for n in QODER_EXE_NAMES)


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(QODER_HOST, QODER_PORT, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


def _find_qoder_exe():
    # 版本目录优先(2026-11-29 实锤: 根目录安装被坏更新毁掉——混合版本,
    # 服务依赖注入失败 rc=1 即退;.qoder-versions 旧版完整可用)。
    # 通用化: 对每个能找到的安装根(注册表 InstallLocation/常见路径),
    # 先试 <根>\.qoder-versions\<从新到旧>\Qoder.exe,再退回根 exe。
    # 已知坏版本黑名单(实测 crash, 新版发布后可清理):
    _BAD_QODER_VERSIONS = {"0.5.18",
                           # 2026-12-04 全量回归实测: staging 半成品版
                           # ShellExecuteW rc=5(拒绝启动), 149MB 残缺包
                           "0.6.2.staging-e6decc25-1a51-4003-b75c-bf0cbeb448f8"}
    # staging 前缀一律跳过(更新器残留的半成品, 不因换 hash 再犯)
    _STAGING_PREFIX = "0.6.2.staging"
    roots = []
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
                            display = (winreg.QueryValueEx(sk, "DisplayName")[0] or "")
                            if "qoder" not in display.lower():
                                continue
                            for vname in ("InstallLocation", "DisplayIcon"):
                                try:
                                    v = (winreg.QueryValueEx(sk, vname)[0] or "").strip()
                                except OSError:
                                    continue
                                cand = Path(v.strip('"').split(",")[0])
                                root = cand if cand.is_dir() else cand.parent
                                if root not in roots:
                                    roots.append(root)
                    except OSError:
                        continue
    for c in QODER_CANDIDATES:
        if c.exists():
            roots.append(c.parent)

    def _pick_from(root: Path) -> Path | None:
        vdir = root / ".qoder-versions"
        if vdir.is_dir():
            try:
                vers = sorted((d for d in vdir.iterdir() if d.is_dir()),
                              key=lambda d: [int(x) for x in d.name.split(".")
                                             if x.isdigit()] or [0],
                              reverse=True)
            except Exception:
                vers = []
            for d in vers:  # 从新到旧逐个验证(新版本可能同坏)
                if d.name in _BAD_QODER_VERSIONS \
                        or ".staging" in d.name.lower():
                    continue  # 已知坏版本/staging 半成品(rc=5 拒启)
                e = d / "Qoder.exe"
                if e.exists():
                    return e
        e = root / "Qoder.exe"
        return e if e.exists() else None

    for root in roots:
        e = _pick_from(root)
        if e:
            return e
    for name in QODER_EXE_NAMES:
        p = _proc_image_path(name)
        if p:
            return Path(p)
    for c in QODER_CANDIDATES:
        if c.exists():
            return c
    return None


def _kill_qoder() -> None:
    import subprocess
    subprocess.run(["taskkill", "/IM", "Qoder.exe", "/F"],
                   capture_output=True, text=True, shell=False)


def _shell_launch(exe: Path, params: str) -> None:
    """ShellExecuteW 分离启动(Windows 原生,不经 shell,无命令拼接)。"""
    import ctypes
    r = ctypes.windll.shell32.ShellExecuteW(None, "open", str(exe), params, None, 1)
    if r <= 32:
        raise RuntimeError("ShellExecute failed rc=%s" % r)


def _launch_qoder(exe: Path):
    """带固定工作区启动。

    v1.1.1 自包含:session 0 守护里走 schtasks /IT 转交(cdp_driver 辅助);
    用户会话里 ShellExecuteW 原生分离启动(与 trae_driver 同方案)。"""
    try:
        QODER_WORKSPACE.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    params = '--remote-debugging-port=%d "%s"' % (QODER_PORT, QODER_WORKSPACE)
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
            launched = bool(_launch_in_user_session(exe, [
                "--remote-debugging-port=%d" % QODER_PORT, str(QODER_WORKSPACE)]))
        except Exception:
            launched = False
    if not launched:
        _shell_launch(exe, params)
    _dbg_qoder("qoder launch ws=%s" % QODER_WORKSPACE)


def _ws_ready() -> bool:
    try:
        data = json.loads(WS_FLAG.read_text(encoding="utf-8"))
        return data.get("workspace") == str(QODER_WORKSPACE)
    except Exception:
        return False


def _mark_ws() -> None:
    try:
        WS_FLAG.parent.mkdir(parents=True, exist_ok=True)
        WS_FLAG.write_text(json.dumps({"workspace": str(QODER_WORKSPACE)},
                                      ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def ensure_qoder() -> str:
    """保证 Qoder 以调试口+固定工作区运行。"""
    if cdp_alive() and _ws_ready():
        return "cdp-ready"
    exe = _find_qoder_exe()
    if not exe:
        raise RuntimeError("未找到 Qoder 可执行文件(请确认已安装 Qoder)")
    if qoder_running():
        _dbg_qoder("qoder running (cdp=%s ws_flag=%s) -> restart with workspace"
                   % (cdp_alive(), _ws_ready()))
        _kill_qoder()
        time.sleep(3)
    _launch_qoder(exe)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            _mark_ws()
            return "cdp-ready"
    raise RuntimeError("Qoder 调试口未能启动")


async def _page_url():
    conn = http.client.HTTPConnection(QODER_HOST, QODER_PORT, timeout=5)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8"))
    conn.close()
    cands = [p for p in pages if p.get("type") == "page"
             and p.get("webSocketDebuggerUrl") and (p.get("url") or "").strip()]
    if not cands:
        raise RuntimeError("Qoder 无可驱动页面")
    # 优先 workbench 主窗口(实测 qoder-app://...workbenchScope=primary);
    # 排除空白页/登录独立页/安装器(v1.1.1:空 URL 页会让 ws.recv 挂死)
    for p in cands:
        u = p.get("url") or ""
        if "workbenchScope=primary" in u:
            return p["webSocketDebuggerUrl"]
    for pref in ("vscode-file://", "qoder-app://"):
        for p in cands:
            if (p.get("url") or "").startswith(pref) and "first-launch" not in (p.get("url") or ""):
                return p["webSocketDebuggerUrl"]
    return cands[0]["webSocketDebuggerUrl"]


async def _qoder_send_async(text: str, timeout: float) -> str:
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 20
            while asyncio.get_event_loop().time() < dl:
                m = json.loads(await asyncio.wait_for(
                    ws.recv(), timeout=max(dl - asyncio.get_event_loop().time(), 0.1)))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")

        # 等待聊天输入框就绪(登录墙/信任对话框会挡 UI;宿主机实测 .loop-rich-editor)
        ready = False
        for _ in range(12):
            rv = await call("Runtime.evaluate", {
                "expression": _FIND_JS, "returnByValue": True})
            if isinstance(rv, str) and rv.startswith("{"):
                ready = True
                break
            try:
                await call("Runtime.evaluate",
                           {"expression": _CONFIRM_JS, "returnByValue": True})
            except Exception:
                pass
            await asyncio.sleep(3)
        if not ready:
            raise RuntimeError("Qoder 聊天输入框未就绪(可能停在登录墙/信任对话框,请先登录 Qoder)")

        # 0) 新建任务(v1.2): "新的任务 Ctrl+N" 必须用 CDP 可信鼠标点击
        #    (DOM .click() 不触发路由, 2026-12-05 实测); 以 draft id 变化判定
        #    是否真的开了新会话 —— 没开则取消, 避免把任务插进用户正在跑的会话。
        before_draft = str(await call("Runtime.evaluate", {
            "expression": _DRAFT_JS, "returnByValue": True}) or "")
        nt = await call("Runtime.evaluate", {
            "expression": _NEW_TASK_JS, "returnByValue": True})
        _dbg_qoder("new task target: %s (draft=%s)" % (nt, before_draft[:12]))
        if not nt or nt == "none":
            raise RuntimeError("Qoder 未找到「新的任务」按钮(UI 版本变化?)")
        npos = json.loads(nt)
        for ev in ("mousePressed", "mouseReleased"):
            await call("Input.dispatchMouseEvent",
                       {"type": ev, "x": npos["x"], "y": npos["y"],
                        "button": "left", "clickCount": 1})
        await asyncio.sleep(2.5)
        after_draft = str(await call("Runtime.evaluate", {
            "expression": _DRAFT_JS, "returnByValue": True}) or "")
        if before_draft and after_draft and before_draft == after_draft:
            raise RuntimeError(
                "Qoder 未能新建任务(当前会话未切换,为避免插错会话已取消;"
                "请确认 Qoder 空闲或手动新建任务)")
        _dbg_qoder("new draft: %s" % after_draft[:12])

        # 模型/额度失效快速判定(2026-12-05): 此时发送按钮永久禁用, 提前给人话错误
        try:
            bad = bool(await call("Runtime.evaluate", {
                "expression": _MODEL_BAD_JS, "returnByValue": True}))
        except Exception:
            bad = False
        if bad:
            await call("Runtime.evaluate", {
                "expression": _CLEAR_JS, "returnByValue": True})
            raise RuntimeError(
                "Qoder 模型已失效/不可用(账号态): 请在 Qoder 内切换可用模型后重试")

        # 聚焦输入框(真实点击)
        box = await call("Runtime.evaluate", {
            "expression": _FIND_JS, "returnByValue": True})
        pt = json.loads(box)
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": pt["x"], "y": pt["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": pt["x"], "y": pt["y"],
                    "button": "left", "clickCount": 1})
        await asyncio.sleep(0.5)
        pre = str(await call("Runtime.evaluate", {
            "expression": "document.body.innerText", "returnByValue": True}) or "")
        pre_tail = pre[-600:]
        marker = text.strip()[:20]

        # 输入: execCommand 优先(Input.insertText 对 .loop-rich-editor 不生效)
        await call("Runtime.evaluate", {
            "expression": _INSERT_JS.replace("__TEXT__", json.dumps(text)),
            "returnByValue": True})
        await asyncio.sleep(0.5)
        has = bool(await call("Runtime.evaluate", {
            "expression": _HAS_JS.replace("__MARK__", json.dumps(marker)),
            "returnByValue": True}))
        if not has:
            # 兜底: CDP 可信插入
            await call("Input.insertText", {"text": text})
            await asyncio.sleep(0.5)
            has = bool(await call("Runtime.evaluate", {
                "expression": _HAS_JS.replace("__MARK__", json.dumps(marker)),
                "returnByValue": True}))
        if not has:
            await call("Runtime.evaluate", {
                "expression": _CLEAR_JS, "returnByValue": True})
            raise RuntimeError("Qoder 输入未生效(编辑器拒绝写入;可能 UI 版本变化)")

        # 发送: 优先点发送按钮(Enter 在新版可能只换行); 按钮禁用则给人话原因
        btn = await call("Runtime.evaluate", {
            "expression": _SEND_BTN_JS, "returnByValue": True})
        if btn and btn != "none":
            b = json.loads(btn)
            if b.get("disabled"):
                try:
                    bad2 = bool(await call("Runtime.evaluate", {
                        "expression": _MODEL_BAD_JS, "returnByValue": True}))
                except Exception:
                    bad2 = False
                # 模型芯片可能单独显示「模型已失效」，body.innerText 不一定命中。
                try:
                    chip = await call("Runtime.evaluate", {
                        "expression": _CHIP_JS, "returnByValue": True})
                    chip_text = (json.loads(chip).get("text", "")
                                 if chip else "")
                    if "模型已失效" in chip_text or "不可用" in chip_text:
                        bad2 = True
                except Exception:
                    pass
                await call("Runtime.evaluate", {
                    "expression": _CLEAR_JS, "returnByValue": True})
                raise RuntimeError(
                    "Qoder 发送按钮禁用: "
                    + ("模型已失效/额度不足(账号态)"
                       if bad2 else "输入未被识别或会话忙碌"))
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": b["x"], "y": b["y"],
                            "button": "left", "clickCount": 1})
        # 回车兜底(按钮点击后仍可用)
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
        # 发送生效校验:正文出现 marker 且编辑器已清空
        sent = False
        for _ in range(5):
            await asyncio.sleep(4)
            st = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const M = __MARK__;
                      const ed = document.querySelector('.loop-rich-editor');
                      const edText = ed ? (ed.innerText || '') : '';
                      return JSON.stringify({bodyHas: (document.body.innerText || '').includes(M),
                                             editorHas: edText.includes(M)});
                    })()
                """.replace("__MARK__", json.dumps(marker)),
                "returnByValue": True})
            try:
                d = json.loads(st or "{}")
            except Exception:
                d = {}
            if d.get("bodyHas") and not d.get("editorHas"):
                sent = True
                break
        if not sent:
            # 清掉滞留文本, 避免污染用户下一次输入
            await call("Runtime.evaluate", {
                "expression": _CLEAR_JS, "returnByValue": True})
            raise RuntimeError("Qoder 发送未生效(已清空滞留文本;"
                              "可能模型/账号态或发送键变化)")
        # 轮询回复:自动确认 + 文本稳定判停(必须与发送前不同)
        deadline = time.time() + timeout
        best = ""
        last_len = -1
        stable = 0
        while time.time() < deadline:
            await asyncio.sleep(5)
            try:
                await call("Runtime.evaluate",
                           {"expression": _CONFIRM_JS, "returnByValue": True})
            except Exception:
                pass
            tail = str(await call("Runtime.evaluate", {
                "expression": "document.body.innerText.slice(-600)",
                "returnByValue": True}) or "")
            if len(tail) > len(best):
                best = tail
            if len(tail) == last_len:
                stable += 1
            else:
                stable = 0
            last_len = len(tail)
            if stable >= 3 and best and best != pre_tail:
                break
        return best


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT) -> str:
    """对外:投递任务并等待 Qoder 完成,返回回复文本。同步入口。"""
    with _qoder_lock:
        ensure_qoder()
        return asyncio.run(_qoder_send_async(text, timeout))


# ---------------- 模型选择(v1.1.3) ----------------
# 实测 Qoder 模型下拉(2026-12-04 更新): 档位制改为 Auto 0.3x / 极致 2.0x
# / 快速 0.6x / 经济 0.1x / Sonus 8.0x / Cantus 4.0x / Qwen4-Max 0.4x。
# 旧免费档 "HungerG Free 0.0x" 已下线(2026-11-24 记录作废)。
# 经济 0.1x = 当前最省档。
QODER_FREE = "经济"

_CHIP_JS = """
(() => {
  const vis = e => e.offsetParent !== null;
  const brand = /^(HungerG|Sonus|Cantus|Auto|极致|快速|经济|Claude|GPT|Qwen|DeepSeek|GLM|Kimi|MiniMax|Step-|MiMo|Doubao)/;
  const hits = [...document.querySelectorAll('div,button,span')].filter(e => {
    if (!vis(e)) return false;
    const t = (e.innerText || '').trim();
    const r = e.getBoundingClientRect();
    // 2026-12-04: 账号态模型失效时芯片文本变「模型已失效」, 同一控件
    const ok = brand.test(t) || t === '模型已失效'
        || /^模型已失效/.test(t);
    return t && t.length < 40 && r.y > 500 && ok
        && r.width > 30 && r.width < 400 && r.height < 70;
  });
  if (!hits.length) return null;
  hits.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
  const e = hits[0];
  const r = e.getBoundingClientRect();
  return JSON.stringify({text: (e.innerText || '').trim(),
                         x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2)});
})()
"""


async def _select_model_async(name: str) -> str:
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            await ws.send(json.dumps({"id": eid[0], "method": method,
                                      "params": params or {}}))
            dl = asyncio.get_event_loop().time() + 15
            while asyncio.get_event_loop().time() < dl:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
                if m.get("id") == eid[0]:
                    res = (m.get("result") or {}).get("result", {})
                    if res.get("subtype") == "error":
                        raise RuntimeError(str(res.get("description"))[:150])
                    return res.get("value")
            return None

        async def click_at(x, y):
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": x, "y": y, "button": "left", "clickCount": 1})

        chip = await call("Runtime.evaluate", {"expression": _CHIP_JS, "returnByValue": True})
        if not chip:
            raise RuntimeError("未找到 Qoder 模型芯片")
        c0 = json.loads(chip)
        if name.lower() in c0["text"].lower():
            _dbg_qoder("model already " + c0["text"])
            return "already:" + c0["text"]

        await click_at(c0["x"], c0["y"])
        await asyncio.sleep(1.6)

        target = await call("Runtime.evaluate", {
            "expression": """
                (() => {
                  const vis = e => e.offsetParent !== null;
                  const NAME = __NAME__;
                  const rows = [...document.querySelectorAll('div,li,[role=option]')].filter(e => {
                    if (!vis(e)) return false;
                    const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (!t || t.length > 90) return false;
                    const r = e.getBoundingClientRect();
                    return r.width > 80 && r.height > 16 && t.startsWith(NAME);
                  });
                  if (!rows.length) return null;
                  rows.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
                  const e = rows[0];
                  const r = e.getBoundingClientRect();
                  return JSON.stringify({label: (e.innerText || '').trim().slice(0, 40),
                                         x: Math.round(r.x + r.width / 2),
                                         y: Math.round(r.y + r.height / 2)});
                })()
            """.replace("__NAME__", json.dumps(name)), "returnByValue": True})
        if not target:
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent", {"type": typ, "key": "Escape",
                                                      "code": "Escape",
                                                      "windowsVirtualKeyCode": 27})
            raise RuntimeError("Qoder 模型下拉里没有 %s" % name)
        tgt = json.loads(target)
        await click_at(tgt["x"], tgt["y"])
        await asyncio.sleep(1.2)

        # v1.1.2 修正:下拉可能仍展开,选项行"HungerG"比芯片更窄会被误读为芯片。
        # 先 Escape 关掉下拉,再回读;匹配放宽为前 8 字符(排除倍率/价格后缀差异)。
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent", {"type": typ, "key": "Escape",
                                                  "code": "Escape",
                                                  "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.6)
        key = name.split()[0][:8].lower()
        for _ in range(4):
            chk = await call("Runtime.evaluate", {"expression": _CHIP_JS, "returnByValue": True})
            txt = (json.loads(chk).get("text", "") if chk else "")
            if key in txt.lower():
                _dbg_qoder("model VERIFIED: %s (clicked %s)" % (txt, tgt["label"]))
                return "verified:" + txt
            await asyncio.sleep(1)
        raise RuntimeError("Qoder 模型切换未生效(芯片仍为 %s)" % txt)


def select_model(name: str = QODER_FREE) -> str:
    """对外:切换 Qoder 模型(默认经济档 0.1x, 2026-12-04 档位制)。同步入口。"""
    with _qoder_lock:
        ensure_qoder()
        return asyncio.run(_select_model_async(name))

def visibility() -> dict:
    """运行/CDP/窗口可见性(配置页执行体卡数据源,v2.3)。"""
    import winproc
    exe = "Qoder.exe"
    running = winproc.proc_running(exe)
    alive = cdp_alive(timeout=0.8)
    visible = bool(winproc.find_window(exe)) if (running or alive) else False
    return {"running": running or alive, "cdp": alive, "visible": visible}


def stop() -> bool:
    """点聊天 UI 的「停止」按钮终止当前回合(控制面 stop 驱动半边)。

    返回 True=找到并点击;False=无运行中回合。
    """
    import websockets

    STOP_JS = (
        "(function(){"
        "const b=[...document.querySelectorAll('button')]"
        ".filter(e=>e.offsetParent!==null)"
        ".find(x=>{const a=(x.getAttribute('aria-label')||'').toLowerCase();"
        "const t=(x.innerText||'').trim();"
        "return a==='\u505c\u6b62'||a==='stop'||t==='\u505c\u6b62'"
        "||(/stop/i.test(a)&&a.length<12);});"
        "if(!b)return null;"
        "const r=b.getBoundingClientRect();"
        "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2});})()"
    )

    async def _go():
        url = await _page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            async def call(method, params=None):
                await ws.send(json.dumps({"id": 1, "method": method,
                                          "params": params or {}}))
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                    if m.get("id") == 1:
                        res = (m.get("result") or {}).get("result", {})
                        return res.get("value")

            pt = await call("Runtime.evaluate",
                            {"expression": STOP_JS, "returnByValue": True})
            if not pt:
                return False
            p = json.loads(pt)
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
            return True

    try:
        return asyncio.run(_go())
    except Exception:
        return False
