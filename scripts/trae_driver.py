# -*- coding: utf-8 -*-
"""trae_driver.py —— Trae CN 桌面端驱动(v1.1.1:工作区启动 + 自动确认 + 稳定判停)。

原理(实测):
  Trae CN(字节,VSCode fork)以 --remote-debugging-port=9225 启动后,
  聊天输入框 = 主文档 .chat-input-v2-input-box-editable(contenteditable div);
  发送 = CDP Input.insertText(可信文本) + Input.dispatchKeyEvent(可信回车);
  回复 = 轮询 document.body.innerText 尾部(文本稳定后返回)。

v1.1.1 关键修复(实测结论):
  1) 沙箱限制: Trae agent 默认 filesystem.default=read_only,工作区外写入被拒。
     必须带工作区目录启动(exe --remote-debugging-port=9225 <ws>)。
     驱动固定使用 ~/TraeWorkspace;ws_flag(data/trae_ws_flag.json)记录
     "当前调试实例是否由本驱动带工作区启动",不是则重启补工作区。
  2) 首启引导/信任对话框: 轮询期间自动点击 确认/允许/信任/Trust 类按钮。
  3) 回复判停: 旧逻辑 len>200 立即返回(页面文本天然超 200);
     改为 连续 3 次(15s)尾部长度无增长 且 已有回复 时返回。

与 CodeBuddy 驱动的差异:
  - 端口 9225(独立,可与 CB 9223 并存)
  - 聊天在主文档(无内层 frame)
  - 输入用 CDP Input.insertText(JS execCommand 不被 ProseMirror 接受)

安全边界:固定 127.0.0.1:9225;只投任务文本、只收结论文本。
"""
import asyncio
import http.client
import json
import re
import threading
import time
from pathlib import Path

from cdp_driver import _dbg  # 复用:调试日志
import result_judge  # beta.3 B3-01: 统一结果判定

TRADE_PORT = 9225
TRADE_HOST = "127.0.0.1"
TRADE_EXE_NAMES = ("Trae CN.exe", "Trae.exe")
TRADE_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/Trae CN" / "Trae CN.exe",
    Path.home() / "AppData/Local/Programs/Trae" / "Trae.exe",
]
POLL_TIMEOUT = 180
_trae_lock = threading.Lock()

# v1.1.1: 固定工作区(沙箱放行写入的前提)
TRAE_WORKSPACE = Path.home() / "TraeWorkspace"
WS_FLAG = Path(__file__).resolve().parent.parent / "data" / "trae_ws_flag.json"

# 轮询期间自动点掉的对话框(信任/授权/确认)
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

# v1.2.0 聊天域尾部(2026-11-29): 从输入框向上找聊天面板(高>400)取尾部,
# 隔离设置面板/侧栏文本污染(body 尾部曾被"账号/用量管理/每日签到"占满)。
_CHAT_PANEL_TAIL_JS = (
    # v1.3.0 (2026-12-01 C1 实锤修复): 面板 tail 含输入区工具栏
    # ("@ 添加上下文，/ 使用命令和技能"/时间戳), 短回复时 marker 段
    # 尾部全是它。改为只拼「输入区容器之前」的兄弟节点(=消息列表);
    # 结构变化时回退旧行为, 不致空收集。
    "(function(){"
    "const ed=document.querySelector('.chat-input-v2-input-box-editable');"
    "let p=ed;while(p&&p.parentElement){p=p.parentElement;"
    "const r=p.getBoundingClientRect();if(r.height>400)break;}"
    "if(!(p&&p.getBoundingClientRect().height>400))"
    "return (document.body.innerText||'').slice(-600);"
    "let ib=ed;while(ib&&ib.parentElement!==p)ib=ib.parentElement;"
    "if(!ib)return (p.innerText||'').slice(-900);"
    "let acc='';"
    "for(const c of p.children){if(c===ib)break;acc+=(c.innerText||'')+'\\n';}"
    "if(!acc.trim())return (p.innerText||'').slice(-900);"
    "return acc.slice(-900);})()"
)

# 本轮全文(2026-12-12): 回复一长(几百字以上), 900 字的尾部窗口里就看不到任务
# 回显, 旧判停条件「marker in tail」永远不成立 —— 实测让 Trae 写 1500 字短文,
# 回复完整输出了却等满 150s 报「未采集到回复」。这里从最后一条用户消息起取到
# 消息列表末尾: 克隆 Range 内容后自己序列化(克隆节点没渲染, innerText 会退化成
# 不带换行的 textContent), 不改动页面 DOM。
_TURN_TEXT_JS = (
    "(function(){"
    "const ed=document.querySelector('.chat-input-v2-input-box-editable');"
    "let p=ed;while(p&&p.parentElement){p=p.parentElement;"
    "const r=p.getBoundingClientRect();if(r.height>400)break;}"
    "if(!(p&&p.getBoundingClientRect().height>400))return '';"
    "let ib=ed;while(ib&&ib.parentElement!==p)ib=ib.parentElement;"
    "if(!ib)return '';"
    "let list=null;for(const c of p.children){if(c===ib)break;list=c;}"
    "if(!list)return '';"
    "const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};"
    "const us=[...list.querySelectorAll('.turn__user-message')].filter(vis);"
    "if(!us.length)return '';"
    "const BL=/^(DIV|P|LI|UL|OL|PRE|H[1-6]|BLOCKQUOTE|TR|TABLE|SECTION)$/"
    ";const ser=n=>{if(n.nodeType===3)return n.data;if(n.nodeType!==1)return '';"
    "if(n.tagName==='BR')return '\\n';let s='';"
    "for(const c of n.childNodes)s+=ser(c);"
    "return BL.test(n.tagName)?'\\n'+s+'\\n':s;};"
    "let rg;try{rg=document.createRange();"
    "rg.setStartBefore(us[us.length-1]);rg.setEndAfter(list);}catch(e){return '';}"
    "const holder=document.createElement('div');"
    "holder.appendChild(rg.cloneContents());"
    "return ser(holder).replace(/\\n{3,}/g,'\\n\\n').slice(-60000);})()"
)

# 回合状态(2026-12-12): 面板尾部 + 本轮全文 + 是否仍在流式生成。判停必须看它,
# 否则「思考过程」阶段的任务回显会被当成稳定结论提前返回。
# 流式判定三选一: streaming/generating 类名、带 aria-label 的停止按钮、以及
# 发送按钮里的停止图标 —— SOLO 模式下发送按钮会换成停止图标
# (svg.chat-input-v2-send-button-stop-icon), 既没有 aria-label 也不改按钮类名。
_STOP_ICON_SEL = "svg.chat-input-v2-send-button-stop-icon"
_TURN_STATE_JS = (
    "(function(){const tail=" + _CHAT_PANEL_TAIL_JS + ";"
    "const turn=" + _TURN_TEXT_JS + ";"
    "const ed=document.querySelector('.chat-input-v2-input-box-editable');"
    "let p=ed;while(p&&p.parentElement){p=p.parentElement;"
    "if(p.getBoundingClientRect().height>400)break;}"
    "const scope=(p&&p.getBoundingClientRect().height>400)?p:document;"
    "const vis=e=>{const r=e.getBoundingClientRect();"
    "return r.width>0&&r.height>0;};"
    "let streaming=false;"
    "try{streaming=[...scope.querySelectorAll("
    "'[class*=\"streaming\"],[class*=\"generating\"]')].some(vis)"
    "||[...scope.querySelectorAll('button')].some(b=>vis(b)&&"
    "/^(\\u505c\\u6b62|stop)$/i.test((b.getAttribute('aria-label')||'').trim()))"
    "||[...scope.querySelectorAll(" + json.dumps(_STOP_ICON_SEL) + ")].some(vis);"
    "}catch(e){}"
    # SOLO 模式: 任务结束时有一张「完成卡」, 最终答案就在它的 markdown 正文里
    # (.core-finish-card .markdown-renderer)。直接取它 = 不带思考过程、工具卡片
    # 和「推荐追问」(推荐追问是完成卡的兄弟容器, 之前会混进回复最后一行)。
    "let final='';let waiting=false;"
    "try{const turns=[...scope.querySelectorAll('.turn')].filter(vis);"
    "const lt=turns[turns.length-1];"
    "if(lt){for(const e of lt.querySelectorAll('.core-finish-card .markdown-renderer')){"
    "if(vis(e))final+=(e.innerText||'')+'\\n';}}"
    "waiting=!![...scope.querySelectorAll('textarea[class*=\"otherTextarea\"]')]"
    ".some(vis)||(!final&&/\\u7b49\\u5f85\\u4f60\\u7684\\u56de\\u590d/.test((scope.innerText||'').slice(-400)));"
    "}catch(e){}"
    # 手动终止(2026-12-13 实测): 点停止后 SOLO 不出完成卡, 本轮状态条变成
    # 「手动终止输出」(.latest-assistant-bar .status-text), 停止图标与流式类名
    # 同时消失。只认最后一个 turn, 历史里的终止标记不会误伤跟进轮。
    "let aborted=false;let error='';let lt2=null;"
    "try{const ts=[...scope.querySelectorAll('.turn')].filter(vis);"
    "lt2=ts[ts.length-1];"
    "if(lt2){aborted=[...lt2.querySelectorAll('.latest-assistant-bar .status-text')]"
    ".some(e=>vis(e)&&/\\u624b\\u52a8\\u7ec8\\u6b62|\\u5df2\\u7ec8\\u6b62|\\u7ec8\\u6b62\\u8f93\\u51fa"
    "|stopped|aborted/i.test(e.innerText||''));}}catch(e){}"
    # 上游报错卡(2026-12-13 实测): 输入超过模型上下文时本轮不出正文, 只有一张
    # 「上下文长度已超过最大限制。 (4026)」红条(.core-error-card), 状态条变
    # 「异常打断」。旧循环不认识它, 干等到超时(实测白等 420s)。
    "try{if(lt2){const ec=[...lt2.querySelectorAll('.core-error-card')].filter(vis);"
    "if(ec.length){error=(ec[ec.length-1].innerText||'').trim().replace(/\\s+/g,' ').slice(0,140);}"
    "}}catch(e){}"
    "return JSON.stringify({tail:tail,turn:turn,final:final,"
    "waiting:waiting,streaming:streaming,aborted:aborted,error:error});})()"
)

# v1.2.1 段落净化 / v1.3.0 补输入框工具栏中文变体与时间戳行(2026-12-01 C1 实锤)
_UI_NOISE = ("TRAE", "Thought", "思考过程", "Generated by AI", "Auto",
             "Manual Approval", "Ready for Update", "Restart to Update",
             "Agent", "Seed-Code", "DeepSeek", "Kimi", "GLM", "Qwen",
             "MiniMax", "豆包", "@ for context", "自动审批", "IDE",
             "@ 添加上下文", "添加上下文", "使用命令和技能",
             "/ 使用命令和技能", "使用命令和技能 ", "手动终止输出", "异常打断",
             "复制请求信息")
_TS_RE = re.compile(r"^\d{1,2}:\d{2}$")
_PCT_RE = re.compile(r"^\d{1,3}\s*%$")


def _clean_segment(seg: str, marker: str) -> str:
    """锚定段净化: 去掉任务回显行与 UI 噪声行, 只留 TRAE 的回复正文。

    进度行是「2%」这种带百分号的; 纯数字行(如回答 12)是正文, 不能丢
    (旧写法 ``t.replace("%", "").isdigit()`` 会把数字答案一起丢掉)。
    """
    lines = []
    seg_lines = (seg or "").splitlines()
    for n, ln in enumerate(seg_lines):
        t = ln.strip()
        # 段首是任务回显行: 可能带技能标签前缀("pdf 只回答…"), 整行去掉
        echo = bool(marker) and marker in t if n == 0 else (
            bool(marker) and t.startswith(marker[:16]))
        if not t or t in _UI_NOISE or _TS_RE.match(t) or _PCT_RE.match(t) \
                or echo:
            continue
        # 工具栏组合行("@ 添加上下文，/ 使用命令和技能"可能粘成一整行)
        if "添加上下文" in t and "使用命令" in t:
            continue
        # 保留行首缩进(代码块); 只用 stripped 做噪声判定
        lines.append(ln.rstrip())
    return "\n".join(lines).strip()


def _anchor_segment(tail: str, marker: str) -> str:
    """从面板尾部截出「本轮任务回显 → 回复结束」的锚定段。

    2026-12-12 实测(SOLO 模式根因): SOLO 在每轮回复末尾会把任务原文再渲染
    一次(任务卡片回显), 旧逻辑 rfind(marker) 正好锚到答案**后面**, 取到的只有
    回显 —— 这才是「SOLO 收不到回复」的原因(IDE 模式没有尾部回显所以正常)。

    做法: 枚举所有「行首」的 marker 位置, 相邻两处之间算一段, 取**最后一个
    去噪后还有正文**的段。尾部卡片回显后面没有正文, 会被自然跳过; 历史里有
    相同任务原文时也能落到最新一轮。
    """
    if not marker:
        return tail or ""
    # 回显行可能是「任务原文」「pdf 任务原文」(技能标签同格)或「/任务原文」
    # (未选中技能的残留斜杠) —— 行首允许标签名/斜杠前缀。
    pos = [i for i in range(len(tail))
           if tail.startswith(marker, i)
           and (i == 0 or tail[i - 1] in "\n/ \t\u200b"
                or (tail[i - 1] == "\n" ))]
    if not pos:
        return ""
    bounds = pos + [len(tail)]
    segs = [tail[bounds[i]:bounds[i + 1]] for i in range(len(pos))]
    for seg in reversed(segs):
        if _clean_segment(seg, marker):
            return seg
    return segs[-1]


def _dbg_trae(msg: str) -> None:
    _dbg(msg)


def _model_text_match(text: str, name: str) -> bool:
    """模型名边界匹配：GLM-5.3-Flash 不能命中 GLM-5.3-FlashX。"""
    a = (text or "").lower().replace(" ", "")
    b = (name or "").lower().replace(" ", "")
    if not b:
        return False
    i = a.find(b)
    while i >= 0:
        rest = a[i + len(b):]
        if (not rest or rest[0].isspace()
                or "\u4e00" <= rest[0] <= "\u9fff"
                or rest.lower().startswith("max")):  # 芯片 MiniMax-M4 + Max 徽标
            return True
        i = a.find(b, i + 1)
    return False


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


def trae_running() -> bool:
    return any(_proc_image_path(n) for n in TRADE_EXE_NAMES)


def cdp_alive(timeout: float = 4.0) -> bool:
    try:
        conn = http.client.HTTPConnection(TRADE_HOST, TRADE_PORT, timeout=timeout)
        conn.request("GET", "/json/version")
        conn.getresponse().read()
        conn.close()
        return True
    except Exception:
        return False


def _find_trae_exe():
    for name in TRADE_EXE_NAMES:
        p = _proc_image_path(name)
        if p:
            return Path(p)
    try:
        import agent_discovery
        hit = agent_discovery.find_exe("trae")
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
                            display = (winreg.QueryValueEx(sk, "DisplayName")[0] or "")
                            if "trae" not in display.lower():
                                continue
                            for vname in ("DisplayIcon", "InstallLocation"):
                                try:
                                    v = (winreg.QueryValueEx(sk, vname)[0] or "").strip()
                                except OSError:
                                    continue
                                cand = Path(v.strip('"').split(",")[0])
                                if cand.suffix.lower() == ".exe" and cand.exists():
                                    return cand
                                if cand.is_dir():
                                    for name in TRADE_EXE_NAMES:
                                        e = cand / name
                                        if e.exists():
                                            return e
                    except OSError:
                        continue
    for c in TRADE_CANDIDATES:
        if c.exists():
            return c
    return None


def _kill_trae() -> None:
    import subprocess
    for name in TRADE_EXE_NAMES:
        subprocess.run(["taskkill", "/IM", name, "/F"],
                       capture_output=True, text=True, shell=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _shell_launch(exe: Path, params: str) -> None:
    """ShellExecuteW 分离启动(Windows 原生,不经 shell,无命令拼接)。"""
    import ctypes
    r = ctypes.windll.shell32.ShellExecuteW(None, "open", str(exe), params, None, 1)  # SW_SHOWNORMAL
    if r <= 32:
        raise RuntimeError("ShellExecute failed rc=%s" % r)


def _launch_trae(exe: Path):
    """带固定工作区启动(沙箱只放行工作区内写入的前提)。

    v1.1.3 自包含:session 0 守护里走 schtasks /IT 转交(cdp_driver 辅助);
    用户会话里 ShellExecuteW 原生分离启动。"""
    try:
        TRAE_WORKSPACE.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    params = '--remote-debugging-port=%d "%s"' % (TRADE_PORT, TRAE_WORKSPACE)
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
                "--remote-debugging-port=%d" % TRADE_PORT, str(TRAE_WORKSPACE)]))
        except Exception:
            launched = False
    if not launched:
        _shell_launch(exe, params)
    _dbg_trae("trae launch ws=%s" % TRAE_WORKSPACE)


def _ws_ready() -> bool:
    """当前 9225 实例是否由本驱动带工作区启动过。"""
    try:
        data = json.loads(WS_FLAG.read_text(encoding="utf-8"))
        return data.get("workspace") == str(TRAE_WORKSPACE)
    except Exception:
        return False


def _mark_ws() -> None:
    try:
        WS_FLAG.parent.mkdir(parents=True, exist_ok=True)
        WS_FLAG.write_text(json.dumps({"workspace": str(TRAE_WORKSPACE)},
                                      ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def ensure_trae() -> str:
    """保证 Trae 以调试口+固定工作区运行。"""
    if cdp_alive() and _ws_ready():
        return "cdp-ready"
    exe = _find_trae_exe()
    if not exe:
        raise RuntimeError("未找到 Trae 可执行文件(请确认已安装 Trae)")
    if trae_running():
        _dbg_trae("trae running (cdp=%s ws_flag=%s) -> restart with workspace"
                  % (cdp_alive(), _ws_ready()))
        _kill_trae()
        time.sleep(3)
    _launch_trae(exe)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            _mark_ws()
            return "cdp-ready"
    raise RuntimeError("Trae 调试口未能启动")


async def _page_url():
    conn = http.client.HTTPConnection(TRADE_HOST, TRADE_PORT, timeout=5)
    conn.request("GET", "/json/list")
    pages = json.loads(conn.getresponse().read().decode("utf-8"))
    conn.close()
    cands = [p for p in pages if p.get("type") == "page"
             and p.get("webSocketDebuggerUrl")]
    if not cands:
        raise RuntimeError("Trae 无可驱动页面")
    # 优先 workbench 主窗口(vscode-file://),排除安装器/更新页(file:///)
    for p in cands:
        if (p.get("url") or "").startswith("vscode-file://"):
            return p["webSocketDebuggerUrl"]
    return cands[0]["webSocketDebuggerUrl"]


def _wait_page_ready(timeout_s: float = 45.0) -> bool:
    """等 workbench 页面注册(冷启动竞态: CDP 端口先起, 页面晚 ~20s)。

    自主签到没有 verify_claims 那样的外层重试, 必须在驱动内等待,
    否则会以「Trae 无可驱动页面」误判失败并回落聊天派发。
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            asyncio.run(_page_url())
            return True
        except Exception:
            time.sleep(3)
    return False


_EDITOR_TEXT_JS = (
    "(()=>{const ed=document.querySelector('.chat-input-v2-input-box-editable');"
    "return ed?(ed.innerText||'').replace(/\\ufeff/g,''):'';})()"
)


async def _editor_text(call) -> str:
    """输入框里的文字(不含附件芯片; 去掉编辑器自带的 BOM 字符)。"""
    return str(await call("Runtime.evaluate", {
        "expression": _EDITOR_TEXT_JS, "returnByValue": True}) or "")


async def _trae_focus_emulate(ws) -> None:
    """CDP 焦点模拟保活(整数 id 0): 后台遮挡时页面保持 visible/可渲染, 不抢 OS 前台。"""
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


def _trae_turn_snapshot(sd: dict, cand: str) -> dict:
    """把 _TURN_STATE_JS 观测映射为 result_judge.TurnJudge 快照(beta.3 B3-01)。"""
    sd = sd if isinstance(sd, dict) else {}
    final = str(sd.get("final") or "").strip()
    return {
        "streaming": bool(sd.get("streaming")),
        "waiting": bool(sd.get("waiting")),
        "error": str(sd.get("error") or ""),
        "final": final,
        "candidate_text": "" if final else (cand or ""),
        "aborted": bool(sd.get("aborted")),
        "timed_out": False,
    }


async def _trae_send_async(text: str, timeout: float,
                           skill_chip: bool = False) -> str:
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        await _trae_focus_emulate(ws)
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

        # 窗口可见性守卫: 最小化/被遮挡时页面不重绘, 之后所有 DOM 读写都是旧快照
        vstate = await _ensure_visible_async(call)
        if vstate == "hidden":
            raise RuntimeError("Trae 窗口不可见(最小化/被遮挡), 页面不刷新; "
                               "请还原 Trae 窗口后重试")
        if vstate != "visible":
            _dbg("trae window was hidden -> %s" % vstate)

        # 等待聊天输入框就绪(首启信任对话框/工作区加载会挡住 UI)
        # 视图恢复(2026-11-29 实测): 停在设置页时收集到的是设置文本而非回复。
        # 检测设置页特征 → Escape 退出 → 再等聊天框。
        ready = False
        for _ in range(12):
            rv = await call("Runtime.evaluate", {
                "expression":
                    "!!document.querySelector('.chat-input-v2-input-box-editable')",
                "returnByValue": True})
            if rv is True:
                ready = True
                break
            try:
                settings_hit = await call("Runtime.evaluate", {
                    "expression":
                        "/(系统代理|默认打开方式|导入后将覆盖)/.test("
                        "document.body.innerText||'')",
                    "returnByValue": True})
                if settings_hit is True:
                    # 设置页是编辑器 Tab(VSCode 系): Ctrl+W 关 Tab 回聊天;
                    # Escape 对编辑器 Tab 无效(实测)。
                    for mod in (2,):  # Ctrl
                        for typ in ("keyDown", "keyUp"):
                            await call("Input.dispatchKeyEvent",
                                       {"type": typ, "modifiers": mod,
                                        "key": "w", "code": "KeyW",
                                        "windowsVirtualKeyCode": 87})
                    _dbg("trae settings view detected -> Ctrl+W close tab")
            except Exception:
                pass
            try:
                await call("Runtime.evaluate",
                           {"expression": _CONFIRM_JS, "returnByValue": True})
            except Exception:
                pass
            await asyncio.sleep(3)
        if not ready:
            raise RuntimeError("Trae 聊天输入框未就绪(可能停在信任/引导对话框)")

        # 注:Trae 不用快捷键新建任务 —— 实测 Ctrl+Alt+N 会把视图切到设置面板
        # (v1.1.7 撤回)。任务送达即用当前会话,回复用"与发送前不同"作防护。

        # 聚焦输入框(真实点击)
        box = await call("Runtime.evaluate", {
            "expression":
                "(()=>{const e=document.querySelector('.chat-input-v2-input-box-editable');"
                "const r=e.getBoundingClientRect();"
                "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2})})()",
            "returnByValue": True})
        pt = json.loads(box)
        if skill_chip:
            # 技能标签已由 Adapter 插在编辑器最前面: 不能再用鼠标点编辑器中间
            # (会把光标点到标签前), 只把光标放到末尾并保持焦点。
            await call("Runtime.evaluate", {"expression": """
                (() => {
                  const ed=document.querySelector('.chat-input-v2-input-box-editable');
                  if(!ed) return 'none';
                  ed.focus();
                  const sel=window.getSelection(); const r=document.createRange();
                  r.selectNodeContents(ed); r.collapse(false);
                  sel.removeAllRanges(); sel.addRange(r);
                  return 'ok';
                })()
            """, "returnByValue": True})
        else:
            await call("Input.dispatchMouseEvent",
                       {"type": "mousePressed", "x": pt["x"], "y": pt["y"],
                        "button": "left", "clickCount": 1})
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseReleased", "x": pt["x"], "y": pt["y"],
                        "button": "left", "clickCount": 1})
        await asyncio.sleep(0.5)

        # 残留草稿清理(2026-12-12 实测): SOLO 任务被「向用户提问」打断后, 原提示词
        # 会回到输入框; 不清掉就会接到下一条任务前面一起发出去。附件芯片在编辑器
        # 之外(编辑器为空时芯片仍在), 所以只在编辑器里有文字时才全选删除。
        if not skill_chip:
            left = await _editor_text(call)
            if left.strip():
                _dbg_trae("trae composer has leftover draft (%d chars) -> clear"
                          % len(left))
                for typ in ("keyDown", "keyUp"):
                    await call("Input.dispatchKeyEvent",
                               {"type": typ, "key": "a", "code": "KeyA",
                                "modifiers": 2, "windowsVirtualKeyCode": 65,
                                "nativeVirtualKeyCode": 65})
                for typ in ("keyDown", "keyUp"):
                    await call("Input.dispatchKeyEvent",
                               {"type": typ, "key": "Backspace", "code": "Backspace",
                                "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8})
                await asyncio.sleep(0.3)
                if (await _editor_text(call)).strip():
                    raise RuntimeError(
                        "Trae 输入框里的残留草稿无法清空, 已中止"
                        "(避免把旧草稿和新任务一起发出)")

        # v1.1.5 发送前快照(实测教训:不校验发送就会把旧会话尾巴当结论)
        # v1.2.0: 与收集同域(聊天面板尾部),基线/收集域一致才可比
        pre = str(await call("Runtime.evaluate", {
            "expression": _CHAT_PANEL_TAIL_JS, "returnByValue": True}) or "")
        # 发送校验用的是 body 文本, 快照也必须是 body 文本(2026-12-12 修复:
        # 旧代码拿面板尾部当 body 快照, 两者永不相等 → bodyChanged 恒真,
        # 插入失败/编辑器为空时也会被判成"已发送")
        pre_body = str(await call("Runtime.evaluate", {
            "expression": "document.body.innerText", "returnByValue": True}) or "")
        marker = text.strip()[:20]

        # 可信文本插入 + 落框校验(没落框就重插一次, 不带着空编辑器去按回车)
        await call("Input.insertText", {"text": text})
        await asyncio.sleep(0.5)

        async def editor_has_marker():
            # 只取首行比对: 多行文本在编辑器里是多个段落, innerText 的换行数
            # 与原文不同, 用含换行的 marker 比对会误判并导致重复插入。
            probe = (text.strip().splitlines() or [""])[0][:20]
            v = await call("Runtime.evaluate", {
                "expression":
                    "(()=>{const ed=document.querySelector("
                    "'.chat-input-v2-input-box-editable');"
                    "return ed?(ed.innerText||'').includes(%s):false;})()"
                    % json.dumps(probe),
                "returnByValue": True})
            return v is True

        if not await editor_has_marker():
            await call("Input.insertText", {"text": text})
            await asyncio.sleep(0.5)
        if skill_chip:
            n = await call("Runtime.evaluate", {
                "expression": ("document.querySelectorAll("
                               "'.chat-input-v2-input-box-editable "
                               "[data-skill-mention]').length"),
                "returnByValue": True})
            if int(n or 0) < 1:
                raise RuntimeError("Trae 技能标签在写入任务文本后丢失")

        async def try_send():
            for typ in ("keyDown", "keyUp"):
                await call("Input.dispatchKeyEvent",
                           {"type": typ, "key": "Enter", "code": "Enter",
                            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

        # 发送生效校验(三级):回车 → 发送按钮 → 再回车。
        # v1.1.8 修正:编辑器清空可能早于首次采样(实测任务已执行却判"未生效")。
        # 判据改为「编辑器已空 且 (正文含 marker 或 正文相对发送前有变化)」;
        # 编辑器空 = 文字已提交(无论气泡是否渲染出 marker)。
        sent = False
        await try_send()
        for stage in (1, 2, 3):
            await asyncio.sleep(3)
            st = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const M = __MARK__;
                      const ed = document.querySelector('.chat-input-v2-input-box-editable');
                      const edText = ed ? (ed.innerText || '') : '';
                      const body = document.body.innerText || '';
                      return JSON.stringify({
                        bodyHas: body.includes(M),
                        editorHas: edText.includes(M),
                        editorLen: edText.trim().length,
                        bodyChanged: body !== __PRE__
                      });
                    })()
                """.replace("__MARK__", json.dumps(marker)).replace("__PRE__", json.dumps(pre_body)),
                "returnByValue": True})
            try:
                d = json.loads(st or "{}")
            except Exception:
                d = {}
            # 提交成功:编辑器不含 marker(文字已发出) 且 (正文命中 marker 或正文已变化)
            if not d.get("editorHas") and (d.get("bodyHas") or d.get("bodyChanged")):
                sent = True
                _dbg_trae("send verified at stage-%d (editor=%s bodyHas=%s changed=%s)"
                          % (stage, d.get("editorLen"), d.get("bodyHas"), d.get("bodyChanged")))
                break
            if stage == 1:
                # 升级:点发送按钮(双语 aria-label / 邻近输入框的按钮)
                await call("Runtime.evaluate", {
                    "expression":
                        "(()=>{const b=[...document.querySelectorAll('button')]"
                        ".find(x=>{const a=(x.getAttribute('aria-label')||'');"
                        "return (/send|\\u53d1\\u9001/i.test(a))&&x.offsetParent!==null;});"
                        "if(b){b.click();return 'clicked';}return 'none';})()",
                    "returnByValue": True})
            elif stage == 2:
                await try_send()
        if not sent:
            raise RuntimeError("Trae 发送未生效(回车/发送按钮均无效,输入框未提交)")

        # 轮询回复:自动确认 + 正文稳定判停。只认与发送前不同的内容
        # (旧历史列表文本恒定,曾被误当结论返回)。
        # v1.2.1 聊天域收集(2026-11-29): body 尾部会被设置面板/侧栏文本占满
        # (实测 ok=True 但回复里全是"账号/用量管理/每日签到")。从输入框向上
        # 找聊天面板(h>400)取其尾部;找不到面板时退回 body 尾部。
        deadline = time.time() + timeout
        best = ""
        last_cand = ""
        judge = result_judge.TurnJudge(waiting_threshold=2, stable_threshold=3,
                                       check_candidate_markers=False)
        finished_ok = False
        try:
            import desk_lock as _dl_w
            _wait_cm = _dl_w.wait_scope()
        except Exception:
            import contextlib as _cl_w
            _wait_cm = _cl_w.nullcontext()
        with _wait_cm:
            while time.time() < deadline:
                await asyncio.sleep(5)
                try:
                    await call("Runtime.evaluate",
                               {"expression": _CONFIRM_JS, "returnByValue": True})
                except Exception:
                    pass
                raw = str(await call("Runtime.evaluate", {
                    "expression": _TURN_STATE_JS, "returnByValue": True}) or "")
                try:
                    sd = json.loads(raw) if raw else {}
                except (ValueError, TypeError):
                    sd = {}
                tail = str(sd.get("tail") or "")
                streaming = bool(sd.get("streaming"))
                # 锚定用本轮全文(长回复时 900 字尾部里已经没有任务回显)
                turn = str(sd.get("turn") or "") or tail
                final = str(sd.get("final") or "").strip()
                if final:
                    # 完成卡正文: 已是最终答案, 不需要再按任务回显锚定/去噪
                    cand = final
                else:
                    # 锚定本次任务的回显位置(见 _anchor_segment); 对该段正文判稳定。
                    seg = _anchor_segment(turn, marker)
                    # 候选必须是去噪后的**正文**(避免把回显/思考过程当结论)。
                    cand = _clean_segment(seg, marker)
                # beta.3 B3-01: 统一经由 result_judge 判定(等待提问/错误/手动终止/
                # 完成卡/稳定正文/超时) — 不再在驱动内散落多套字符串判断。
                res = judge.observe(_trae_turn_snapshot(sd, cand))
                status = res.get("status")
                if status == "waiting_user":
                    err = RuntimeError(
                        "Trae 正在等你回答它的提问(ask-user), 本轮无法自动完成; "
                        "请到 Trae 面板回答或结束后重试")
                    err.waiting_user = True
                    err.error_code = "ASK_USER"
                    raise err
                if status == "failed":
                    if sd.get("error") and not streaming:
                        raise RuntimeError("Trae 本轮报错, 任务未执行: %s"
                                           % str(sd.get("error"))[:140])
                    # 候选正文内的异常标记: 交由下方统一的异常标记检查抛错,
                    # 保持既有错误文案与错误码分类。
                    best = res.get("text") or cand
                    finished_ok = True
                    break
                if status == "stopped":
                    if res.get("text"):
                        best = res.get("text")
                        finished_ok = True
                        break
                    raise RuntimeError("Trae 本轮已被手动终止输出, 没有生成正文")
                if status == "done":
                    best = res.get("text") or cand
                    finished_ok = True
                    break
                if cand:
                    last_cand = cand
                # 保留旧流式兜底: 正文 8 次(40s)不变也接受(防止流式标记迟迟不消失)。
                if (streaming and cand and judge.stable_count >= 8):
                    best = cand
                    finished_ok = True
                    break
        if not finished_ok:
            cand_last = best or last_cand or judge.last_candidate
            jr = result_judge.timeout_result(cand_last)
            if jr.get("status") == "uncertain" and (jr.get("text") or cand_last):
                raise result_judge.PartialTimeout(
                    "Trae 在 %ss 内未完成，仅采集到部分正文" % int(timeout),
                    partial_text=jr.get("text") or cand_last,
                    error_code=jr.get("error_code") or "TIMEOUT",
                    uncertain=True)
            if not cand_last:
                raise RuntimeError("Trae 在 %ss 内未采集到回复(任务可能已提交, "
                                   "请在 Trae 面板核对)" % int(timeout))
            best = cand_last
        # v1.1.4: 异常识别 —— 只对**锚定段**判定(2026-11-29 教训: 历史里的旧失败
        # 文本会污染全量判定)。已移除裸 insufficient 关键词：正常英文回答里也可能
        # 出现该词，不能把普通正文误判为失败（B3-01 评审 P1）。
        low = best.lower()
        for mark in ("out of credits", "not enough credits",
                     "abnormally stopped",
                     # 2026-12-12 实测: 平台检测到模型循环会中断请求; 积分不够时
                     # 完成卡里是一整段会员升级广告 —— 这些都是失败状态, 不能
                     # 当成任务回复返回
                     "请求已被中断", "积分不足", "异常打断"):
            if mark in low:
                raise RuntimeError("Trae 本轮回复含异常标记(%s),任务未执行" % mark)
        # 注: 不做"设置页文本"纯度检查——设置面板文本常驻 body 尾部(分屏),
        # 聊天正常时也会命中(2026-11-29 误伤实测)。视图正确性由发送校验
        # (编辑器已提交)+ ready 阶段的 Ctrl+W 恢复保证。
        return best


def send_and_collect(text: str, timeout: float = POLL_TIMEOUT,
                     skill_chip: bool = False) -> str:
    """对外:投递任务并等待 Trae 完成,返回回复文本。同步入口。

    skill_chip=True: 编辑器里已经插好技能标签(由 Adapter 的斜杠菜单流程插入),
    本次只把 text 接在标签后面发送, 不再点击编辑器、不校验标签为空。
    """
    with _trae_lock:
        ensure_trae()
        return asyncio.run(_trae_send_async(text, timeout, skill_chip=skill_chip))


# ---------------- 模型选择(v1.1.6) ----------------
# 实测 Trae CN 模型下拉(2026-11-24,倍率):
#   Seed-Code 0.06x(专属补贴,最便宜) / DeepSeek-V4.1-Flash 0.06x(闲时)
#   / MiMo-V2.6-Flash 0.06x / Seed-2.1-Turbo 0.20x / GLM-5.3-Flash 0.08x
#   / Qwen3.8-Flash 0.08x / MiniMax-M3.1-Flash 0.09x / Seed-2.1-Pro 0.80x ...
# 注: Trae 无 0.00x 免费档,最便宜即 0.06x 补贴档。
TRAE_CHEAPEST = "Seed-Code"


async def _select_model_async(name: str) -> str:
    """点开聊天下方模型芯片 → 选目标模型 → 回读芯片文本验证。"""
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        await _trae_focus_emulate(ws)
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

        # 0) ESC 清场：上一次下拉可能仍展开，直接点芯片会把它关掉
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent", {"type": typ, "key": "Escape",
                                                  "code": "Escape",
                                                  "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.4)
        # 1) 找模型芯片(v1.1.9:用实测确认的精确类名 icd-model-select-trigger,
        #    兜底才用品牌词扫描 —— 之前按 y 坐标+品牌猜,会点到工具栏容器)
        # 冷启动/新任务刚渲染时芯片可能晚出现，轮询至多 15s 避免误报 MODEL_SWITCH_FAIL。
        chip = None
        for _ in range(15):
            chip = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const vis = e => e.offsetParent !== null;
                      let e = document.querySelector('button.icd-model-select-trigger');
                      if (!e || !vis(e)) {
                        const brand = /^(Seed-|Sonus|DeepSeek|GLM-|Kimi|Doubao|Qwen|MiMo|MiniMax|Step-)/i;
                        const hits = [...document.querySelectorAll('button,div,span')].filter(x => {
                          if (!vis(x)) return false;
                          const t = (x.innerText || '').trim();
                          const r = x.getBoundingClientRect();
                          return t && t.length < 40 && r.y > 400 && brand.test(t)
                              && r.width > 30 && r.width < 400 && r.height > 12 && r.height < 70;
                        });
                        hits.sort((a, b) => b.getBoundingClientRect().y - a.getBoundingClientRect().y);
                        e = hits[0];
                      }
                      if (!e) return null;
                      const r = e.getBoundingClientRect();
                      return JSON.stringify({text: (e.innerText || '').trim(),
                                             x: Math.round(r.x + r.width / 2),
                                             y: Math.round(r.y + r.height / 2)});
                    })()
                """, "returnByValue": True})
            if chip:
                break
            await asyncio.sleep(1.0)
        if not chip:
            raise RuntimeError("未找到 Trae 模型芯片")
        c0 = json.loads(chip)
        if _model_text_match(c0["text"], name):
            _dbg_trae("model already " + c0["text"])
            return "already:" + c0["text"]

        await click_at(c0["x"], c0["y"])
        await asyncio.sleep(1.6)

        # 2) 在展开的下拉里找目标选项(文本以目标名开头,含倍率的整行)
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
                  // 先要“模型名 + 空格/换行/倍率”的边界匹配，避免
                  // GLM-5.3-Flash 误选 GLM-5.3-FlashX
                  const exact = rows.filter(e => {
                    const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                    return t === NAME || t.startsWith(NAME + ' ')
                        || t.startsWith(NAME + '\\n');
                  });
                  const pool = exact.length ? exact : rows;
                  pool.sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width);
                  const e = pool[0];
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
            raise RuntimeError("Trae 模型下拉里没有 %s" % name)
        tgt = json.loads(target)
        # 优先 DOM click（下拉可能滚动，坐标会点到窗口外）；失败再回退坐标
        clicked = await call("Runtime.evaluate", {"expression": """
            (() => {
              const vis = e => e.offsetParent !== null;
              const NAME = __NAME__;
              const rows = [...document.querySelectorAll('[role=option]')].filter(vis)
                .filter(e => {
                  const t = (e.innerText || '').trim().replace(/\\s+/g, ' ');
                  if (!t.startsWith(NAME)) return false;
                  const after = t.slice(NAME.length, NAME.length + 1);
                  return !after || after === ' ' || /\\d/.test(after);
                });
              const e = rows[0];
              if (!e) return 'none';
              e.scrollIntoView({block: 'center'});
              e.click();
              return 'clicked';
            })()
        """.replace("__NAME__", json.dumps(name)), "returnByValue": True})
        if clicked != "clicked":
            await click_at(tgt["x"], tgt["y"])
        await asyncio.sleep(1.2)

        # 3) 回读芯片验证(精确类名,兜底品牌扫描)
        for _ in range(5):
            chk = await call("Runtime.evaluate", {
                "expression": """
                    (() => {
                      const vis = e => e.offsetParent !== null;
                      const b = document.querySelector('button.icd-model-select-trigger');
                      if (b && vis(b)) return (b.innerText || '').trim();
                      const brand = /^(Seed-|Sonus|DeepSeek|GLM-|Kimi|Doubao|Qwen|MiMo|MiniMax|Step-)/i;
                      const hits = [...document.querySelectorAll('button,div,span')].filter(x => {
                        if (!vis(x)) return false;
                        const t = (x.innerText || '').trim();
                        const r = x.getBoundingClientRect();
                        return t && t.length < 40 && r.y > 400 && brand.test(t)
                            && r.width > 30 && r.width < 400 && r.height < 70;
                      });
                      if (!hits.length) return '';
                      hits.sort((a, b2) => b2.getBoundingClientRect().y - a.getBoundingClientRect().y);
                      return (hits[0].innerText || '').trim();
                    })()
                """, "returnByValue": True})
            if chk and _model_text_match(str(chk), name):
                _dbg_trae("model VERIFIED: %s (clicked %s)" % (chk, tgt["label"]))
                return "verified:" + str(chk)
            await asyncio.sleep(1)
        raise RuntimeError("Trae 模型切换未生效(芯片仍为 %s)" % chk)


def select_model(name: str = TRAE_CHEAPEST) -> str:
    """对外:切换 Trae 模型(默认最便宜的 Seed-Code 0.06x)。同步入口。"""
    with _trae_lock:
        ensure_trae()
        return asyncio.run(_select_model_async(name))


# =====================================================================
# 产品档位: 思考强度 / Max 模式 (2026-12-13 实读并实现)
#
# 入口: hover 模型行 → 信息层里有
#   「思考强度」radiogroup(轻/高/极高, 逐模型不同; 部分模型没有这一栏)
#   「更大上下文（ Max ）」开关(开启后窗口扩到 1M, 更费积分)
# 官方文档《TRAE 内置模型》写明: 轻=快速问答 / 高=常规编码 / 极高=复杂逻辑推理,
# 强度越高耗时与积分消耗越大。
# =====================================================================
_TRAE_VIS = "const vis=e=>!!e.offsetParent;"

_TRAE_ROW_JS = ("(() => {" + _TRAE_VIS + r"""
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const low = s => norm(s).replace(/[^0-9a-z\u4e00-\u9fff]/gi, '').toLowerCase();
  const T = %s;
  // 行容器实测类名: icube-model-select-portal-model-item-wrapper; 兜底 [role=option]
  const cand = [...document.querySelectorAll(
      '[class*="model-item-wrapper"], [role=option]')].filter(vis);
  const c = cand.filter(e => low(e.innerText).startsWith(T) && norm(e.innerText).length < 60);
  if (!c.length) return '"none"';
  c.sort((a, b) => norm(a.innerText).length - norm(b.innerText).length);
  const it = c[0];
  let box = it.parentElement;
  while (box && box !== document.body) {
    const cs = getComputedStyle(box);
    if (/(auto|scroll)/.test(cs.overflowY) && box.scrollHeight > box.clientHeight + 4) break;
    box = box.parentElement;
  }
  if (box && box !== document.body) {
    const br = box.getBoundingClientRect(), r = it.getBoundingClientRect();
    if (r.top < br.top + 10 || r.bottom > br.bottom - 10) {
      box.scrollTop += (r.top + r.height / 2) - (br.top + br.height / 2);
    }
  }
  const r = it.getBoundingClientRect();
  const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
  const hit = document.elementFromPoint(cx, cy);
  return JSON.stringify({x: Math.round(cx), y: Math.round(cy), text: norm(it.innerText),
                         hit: !!hit && (hit === it || it.contains(hit)),
                         cover: hit ? String(hit.className || hit.tagName).slice(0, 60) : null});
})()""")

# hover 层: 思考强度档位(带选中标记) + Max 开关(排除顶部的 Auto 开关)
_TRAE_LAYER_JS = ("(() => {" + _TRAE_VIS + r"""
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const groups = [...document.querySelectorAll('[role=radiogroup][aria-label="思考强度"]')].filter(vis);
  const g = groups[0];
  const radios = g ? [...g.querySelectorAll('[role=radio]')].filter(vis).map(e => {
    const r = e.getBoundingClientRect();
    const t = norm(e.innerText) || norm(e.getAttribute('aria-label'));
    return {t, checked: e.getAttribute('aria-checked') === 'true',
            x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};
  }) : [];
  const sw = [...document.querySelectorAll('[role=switch],input[type=checkbox]')]
    .filter(e => (e.getAttribute('aria-label') || '') !== 'Auto')
    .map(e => {
      // Max 开关是**视觉隐藏的 input**(0x0), 真正能点的是它的父级 label/track:
      // 小到点不中的时候取最近一个够大的祖先当点击目标(2026-12-13 实测)
      let box = e.getBoundingClientRect();
      if (box.width < 4 || box.height < 4) {
        let p = e.parentElement;
        for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
          const pr = p.getBoundingClientRect();
          if (pr.width >= 16 && pr.height >= 10) { box = pr; break; }
        }
      }
      return {label: e.getAttribute('aria-label') || '',
              checked: !!e.checked || e.getAttribute('aria-checked') === 'true',
              x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2),
              w: Math.round(box.width)};});
  const mx = [...document.querySelectorAll('[aria-label="切换 Max"], [aria-label*="Max"]')].filter(vis)
    .map(e => { const r = e.getBoundingClientRect();
      return {label: e.getAttribute('aria-label') || '', checked: !!e.checked
                || e.getAttribute('aria-checked') === 'true',
              x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};});
  return JSON.stringify({thinking: {levels: radios.map(o => o.t),
                                    current: (radios.find(o => o.checked) || {}).t || null,
                                    radios},
                         max: (mx[0] || sw[0] || null),
                         max_label: (mx[0] || {}).label || '',
                         has_thinking: !!g});
})()""")

# hover 用 **JS 派发 pointerover** 代替真实鼠标(0.2s 级, 绕过鼠标事件节流);
# 真实鼠标保留作回退。点 radio / Max 也用 DOM 事件。
_TRAE_POINTER_JS = ("(() => {" + _TRAE_VIS + r"""
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const low = s => norm(s).replace(/[^0-9a-z\u4e00-\u9fff]/gi, '').toLowerCase();
  const T = %s;
  const it = [...document.querySelectorAll('[class*="model-item-wrapper"], [role=option]')]
    .filter(vis).filter(e => low(e.innerText).startsWith(T) && norm(e.innerText).length < 60)
    .sort((a, b) => norm(a.innerText).length - norm(b.innerText).length)[0];
  if (!it) return '"none"';
  it.scrollIntoView({block: 'center', behavior: 'instant'});
  const r = it.getBoundingClientRect();
  const mk = () => new PointerEvent('pointerover',
    {bubbles: true, cancelable: true, view: document.defaultView,
     clientX: Math.round(r.x + r.width / 2), clientY: Math.round(r.y + r.height / 2),
     pointerType: 'mouse', pointerId: 1, isPrimary: true});
  it.dispatchEvent(mk());
  let p = it.parentElement;
  for (let i = 0; i < 3 && p; i++, p = p.parentElement) p.dispatchEvent(mk());
  return JSON.stringify({x: Math.round(r.x + r.width / 2),
                         y: Math.round(r.y + r.height / 2), text: norm(it.innerText)});
})()""")

_TRAE_DOM_CLICK_JS = ("(() => {" + _TRAE_VIS + r"""
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();
  const mode = %s, want = %s;
  const fire = (el) => {
    const r = el.getBoundingClientRect();
    const xy = {clientX: Math.round(r.x + r.width / 2), clientY: Math.round(r.y + r.height / 2)};
    for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
      const isP = /^pointer/.test(t);
      const C = isP ? PointerEvent : MouseEvent;
      el.dispatchEvent(new C(t, Object.assign({bubbles: true, cancelable: true,
        view: document.defaultView, button: 0, buttons: isP ? 1 : 0}, xy,
        isP ? {pointerType: 'mouse', pointerId: 1, isPrimary: true} : {})));
    }
  };
  if (mode === 'thinking') {
    const g = [...document.querySelectorAll('[role=radiogroup][aria-label="思考强度"]')].filter(vis)[0];
    if (!g) return '"no-group"';
    const it = [...g.querySelectorAll('[role=radio]')].filter(vis)
      .find(e => norm(e.innerText) === want || e.getAttribute('aria-label') === want);
    if (!it) return '"no-radio"';
    fire(it);
    return JSON.stringify({clicked: want});
  }
  // Max 开关: 视觉隐藏的 input, 点它的父级 label
  const sw = [...document.querySelectorAll('[role=switch],input[type=checkbox]')]
    .filter(e => (e.getAttribute('aria-label') || '') !== 'Auto')[0];
  if (!sw) return '"no-switch"';
  let target = sw, box = sw.getBoundingClientRect();
  if (box.width < 4 || box.height < 4) {
    let p = sw.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const pr = p.getBoundingClientRect();
      if (pr.width >= 16 && pr.height >= 10) { target = p; break; }
    }
  }
  fire(target);
  return '"max-clicked"';
})()""")

_TRAE_CHIP_JS = r"""
  (() => {
    const vis = e => e.offsetParent !== null;
    const b = document.querySelector('button.icd-model-select-trigger');
    if (!b || !vis(b)) return null;
    const r = b.getBoundingClientRect();
    return JSON.stringify({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
                           text: (b.innerText || '').trim().slice(0, 40)});
  })()
"""


def _trae_restricted_text(text: str) -> bool:
    """Trae 当前方案受限/带锁的模型不会渲染档位浮层。

    2026-12-13 实测: GLM-5.4 的产品说明是「带锁, 没显示档位 …(当前账号是
    免费方案)」, hover 层永远不来 —— 这时报"hover 信息层没出来"会让人以为
    窗口/焦点坏了，要如实说是模型带锁、客户端不提供浮层。
    """
    t = (text or "").lower()
    return any(k in t for k in ("受限", "restricted", "带锁", "locked",
                                "没显示档位", "不显示档位"))


def _trae_locked_note(model: str | None) -> str:
    """查目录里该模型的产品说明; 带锁/受限就返回说明, 否则空串。"""
    if not model:
        return ""
    try:
        import model_catalog
        for row in model_catalog.catalog_for("trae"):
            if model in (row.get("id"), row.get("display")):
                note = row.get("product_note") or ""
                return note if _trae_restricted_text(note) else ""
    except Exception:
        pass
    return ""


async def _trae_product_op_async(model: str | None, kind: str | None, target,
                                 timeout: float = 60.0) -> dict:
    """读/切 Trae 的产品档位。

    kind: "thinking" | "max" | None(只读时两样都读)
    target: thinking 是档位标签(如 '高'); max 是 True/False
    """
    import websockets

    ensure_trae()
    url = await _page_url()

    async def run():
        # 带锁/受限的模型客户端不渲染档位浮层, 提前如实报, 不白等 60 秒
        locked = _trae_locked_note(model)
        if locked:
            raise RuntimeError(
                "%s 在当前 Trae 方案里带锁/受限：%s；客户端不显示档位浮层，"
                "换一个可用模型再读" % (model, locked))
        async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
            await _trae_focus_emulate(ws)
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

            async def ev(js):
                r = await call("Runtime.evaluate", {"expression": js, "returnByValue": True})
                return r

            async def mm(x, y):
                await call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})

            async def click_at(x, y):
                for typ in ("mousePressed", "mouseReleased"):
                    await call("Input.dispatchMouseEvent",
                               {"type": typ, "x": x, "y": y, "button": "left",
                                "clickCount": 1})

            # 1) 打开模型面板(已经在开着的状态就别再点, 点了会关)
            for _ in range(2):
                await call("Input.dispatchKeyEvent",
                           {"type": "keyDown", "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
                await call("Input.dispatchKeyEvent",
                           {"type": "keyUp", "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
                await asyncio.sleep(0.4)
            chip = json.loads(await ev(_TRAE_CHIP_JS) or "null")
            if not chip:
                # 窗口最小化/后台时读不到芯片: 先把窗口拉到前台再试一次
                try:
                    ensure_visible()
                except Exception:
                    pass
                await asyncio.sleep(1.5)
                chip = json.loads(await ev(_TRAE_CHIP_JS) or "null")
            if not chip:
                raise RuntimeError(
                    "未找到 Trae 模型芯片——请确认 Trae 已打开在对话页"
                    "（最小化/后台窗口读不到 chip）")
            name = model or str(chip.get("text") or "").strip()
            key = "".join(c for c in name.lower() if c.isalnum() or '\u4e00' <= c <= '\u9fff')

            opened = False
            for attempt in range(3):
                n = json.loads(await ev("(() => {const vis=e=>!!e.offsetParent;"
                                        "return JSON.stringify([...document.querySelectorAll('[role=option]')]"
                                        ".filter(vis).length);})()") or "0")
                if n:
                    opened = True
                    break
                await click_at(chip["x"], chip["y"])
                for _ in range(20):
                    await asyncio.sleep(0.4)
                    n = json.loads(await ev("(() => {const vis=e=>!!e.offsetParent;"
                                           "return JSON.stringify([...document.querySelectorAll('[role=option]')]"
                                           ".filter(vis).length);})()") or "0")
                    if n:
                        opened = True
                        break
                if opened:
                    break
                _dbg_trae("打开模型面板 第%d次" % (attempt + 1))
            if not opened:
                raise RuntimeError("Trae 模型面板打不开")

            # 2) hover 目标行, 等 hover 层(JS pointerover 优先, 真实鼠标回退)
            row, layer = None, None
            deadline = time.time() + timeout
            while time.time() < deadline:
                row = json.loads(await ev(_TRAE_POINTER_JS % json.dumps(key)) or '"none"')
                if isinstance(row, dict) and _trae_restricted_text(row.get("text")):
                    raise RuntimeError(
                        "%s 在当前 Trae 方案里受限（restricted），客户端不提供"
                        "档位浮层；换一个可用模型再读" % name)
                if isinstance(row, dict) and "x" in row:
                    for _ in range(12):
                        await asyncio.sleep(0.15)
                        lay = json.loads(await ev(_TRAE_LAYER_JS) or "null")
                        if lay and (lay.get("has_thinking") or lay.get("max")):
                            layer = lay
                            break
                    if layer:
                        break
                await mm(5, 5)
                await asyncio.sleep(0.3)
                row = json.loads(await ev(_TRAE_ROW_JS % json.dumps(key)) or '"none"')
                if not isinstance(row, dict) or "x" not in row:
                    continue
                if _trae_restricted_text(row.get("text")):
                    raise RuntimeError(
                        "%s 在当前 Trae 方案里受限（restricted），客户端不提供"
                        "档位浮层；换一个可用模型再读" % name)
                await mm(row["x"], row["y"])
                t0 = time.time()
                while time.time() - t0 < 5.0:
                    lay = json.loads(await ev(_TRAE_LAYER_JS) or "null")
                    if lay and (lay.get("has_thinking") or lay.get("max")):
                        layer = lay
                        break
                    await asyncio.sleep(0.6)
                if layer:
                    break
            if not layer:
                raise RuntimeError("%s 的 hover 信息层没出来" % name)

            out: dict = {"model": name, "chip_before": chip.get("text"),
                         "thinking": {"supported": bool(layer["has_thinking"]),
                                      "levels": layer["thinking"]["levels"],
                                      "current": layer["thinking"]["current"]},
                         "max": {"supported": bool(layer["max"]),
                                 "current": bool((layer["max"] or {}).get("checked"))}}
            if not layer["has_thinking"]:
                out["thinking"]["reason"] = "该模型的信息层里没有「思考强度」"
            if not layer["max"]:
                out["max"]["reason"] = "该模型的信息层里没有 Max 开关"

            kinds = [kind] if kind else []
            for k in kinds:
                if k == "thinking":
                    rec = out["thinking"]
                    if not rec["supported"]:
                        rec["err"] = "该模型没有思考强度可选"
                        continue
                    if target not in rec["levels"]:
                        rec["err"] = "「思考强度」没有 %r 这一档(可选: %s)" % (target, rec["levels"])
                        continue
                    radio = next(o for o in layer["thinking"]["radios"] if o["t"] == target)
                    # DOM 事件点 radio(不走鼠标节流); 失败再回退坐标点击
                    hit = await ev(_TRAE_DOM_CLICK_JS % (json.dumps("thinking"),
                                                         json.dumps(target)))
                    if hit in ('"no-group"', '"no-radio"'):
                        await click_at(radio["x"], radio["y"])
                    ok = False
                    for _ in range(14):
                        await asyncio.sleep(0.5)
                        lay2 = json.loads(await ev(_TRAE_LAYER_JS) or "null")
                        if lay2 and lay2.get("thinking", {}).get("current") == target:
                            ok = True
                            rec["current"] = target
                            rec["levels"] = lay2["thinking"]["levels"]
                            break
                    rec["target"] = target
                    rec["changed"] = ok
                    if not ok:
                        rec["err"] = "点了 %r 但回读没切过去" % target
                elif k == "max":
                    rec = out["max"]
                    if not rec["supported"]:
                        rec["err"] = "该模型没有 Max 开关"
                        continue
                    want = bool(target)
                    if rec["current"] == want:
                        rec["target"] = want
                        rec["changed"] = False
                        rec["note"] = "已经是目标状态"
                        continue
                    m = layer["max"]
                    hit = await ev(_TRAE_DOM_CLICK_JS % (json.dumps("max"), json.dumps("")))
                    if hit in ('"no-switch"',):
                        await click_at(m["x"], m["y"])
                    ok = False
                    for _ in range(14):
                        await asyncio.sleep(0.5)
                        lay2 = json.loads(await ev(_TRAE_LAYER_JS) or "null")
                        if lay2 and lay2.get("max") is not None \
                                and bool(lay2["max"].get("checked")) == want:
                            ok = True
                            rec["current"] = want
                            break
                    rec["target"] = want
                    rec["changed"] = ok
                    if not ok:
                        rec["err"] = "点了 Max 开关但回读没变"
            await mm(5, 5)
            for _ in range(2):
                await call("Input.dispatchKeyEvent",
                           {"type": "keyDown", "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
                await call("Input.dispatchKeyEvent",
                           {"type": "keyUp", "key": "Escape", "code": "Escape",
                            "windowsVirtualKeyCode": 27})
                await asyncio.sleep(0.4)
            chip2 = json.loads(await ev(_TRAE_CHIP_JS) or "null")
            out["chip_after"] = (chip2 or {}).get("text")
            return out

    with _trae_lock:
        return await run()


def product_params(model: str | None = None) -> dict:
    """读 Trae 当前(或指定)模型的思考强度档位 与 Max 开关状态。"""
    return asyncio.run(_trae_product_op_async(model, None, None))


def select_thinking_level(level: str, model: str | None = None) -> dict:
    """切 Trae 思考强度('轻' / '高' / '极高')。"""
    return asyncio.run(_trae_product_op_async(model, "thinking", level))


def set_max_mode(on: bool, model: str | None = None) -> dict:
    """开/关 Trae 的 Max 模式(开启后上下文窗口扩到 1M, 更费积分)。"""
    return asyncio.run(_trae_product_op_async(model, "max", bool(on)))


_CHIP_TEXT_JS = r"""
  (() => {
    const vis = e => e.offsetParent !== null;
    const b = document.querySelector('button.icd-model-select-trigger');
    if (b && vis(b)) return (b.innerText || '').trim();
    const brand = /^(Seed-|Sonus|DeepSeek|GLM-|Kimi|Doubao|Qwen|MiMo|MiniMax|Step-)/i;
    const hits = [...document.querySelectorAll('button,div,span')].filter(x => {
      if (!vis(x)) return false;
      const t = (x.innerText || '').trim();
      const r = x.getBoundingClientRect();
      return t && t.length < 40 && r.y > 400 && brand.test(t)
          && r.width > 30 && r.width < 400 && r.height > 12 && r.height < 70;
    });
    if (!hits.length) return '';
    hits.sort((a, b2) => b2.getBoundingClientRect().y - a.getBoundingClientRect().y);
    return (hits[0].innerText || '').trim();
  })()
"""


def current_model() -> str:
    """读当前模型芯片文本(切换失败时如实记录实际档; 读不到返回空串)。"""
    async def _go():
        import websockets
        url = await _page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            await ws.send(json.dumps(
                {"id": 1, "method": "Runtime.evaluate",
                 "params": {"expression": _CHIP_TEXT_JS,
                            "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                if m.get("id") == 1:
                    res = (m.get("result") or {}).get("result", {})
                    return res.get("value") or ""
    try:
        return asyncio.run(_go()).strip()
    except Exception:
        return ""


# ---------------- 每日签到(头像菜单 win32 真点击) ----------------
# 2026-12-01 实测协议(全流程截图验证, Credits 564→664):
#   聊天派发不可用 —— Trae agent 以账号安全为由拒绝代签;
#   入口: 顶栏头像(.icube-user-profile-wrapper) → 下拉菜单 → 「签到」按钮;
#   头像菜单是独立 BrowserWindow(CDP 不可见), 必须系统级真鼠标点击;
#   签到按钮视口坐标 = (头像x - 21, 162)(菜单固定布局, 2026-12-01 实测);
#   验证: 顶栏 Credits aria-label 余额变化(+100)。
_WIN_METRICS_JS = ("JSON.stringify({ax:(function(){var e=document.querySelector"
                   "('.icube-user-profile-wrapper');if(!e)return null;"
                   "var r=e.getBoundingClientRect();return r.x+r.width/2;})(),"
                   "sx: window.screenX, sy: window.screenY,"
                   "ow: window.outerWidth, oh: window.outerHeight,"
                   "iw: window.innerWidth, ih: window.innerHeight,"
                   "dpr: window.devicePixelRatio})")

_CREDITS_JS = ("JSON.stringify({credits: Number((document.querySelector"
               "('.icube-titlebar-cn-free-upgrade-button')"
               "?.getAttribute('aria-label')||'').replace(/[^\\d.]/g,''))||null})")


def _find_trae_hwnd():
    """Trae 主窗口句柄(最大可见窗口, 进程 exe 含 trae)。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    enumproc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    best = [None, 0]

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
            if "trae" not in buf.value.lower():
                return True
        finally:
            kernel32.CloseHandle(h)
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best[1]:
            best[0], best[1] = hwnd, area
        return True

    user32.EnumWindows(enumproc(cb), 0)
    return best[0]


def _restore_window(activate: bool = False) -> None:
    """还原最小化的 Trae 窗口。默认不抢焦点(SW_SHOWNOACTIVATE + Z 序上移);
    activate=True 时再还原并前置(WB/CodeBuddy 的 _bring_to_front 同款)。"""
    import ctypes
    hwnd = _find_trae_hwnd()
    if not hwnd:
        return
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        time.sleep(0.6)
    # HWND_TOP + SWP_NOSIZE|SWP_NOMOVE|SWP_NOACTIVATE
    user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
    if activate:
        if user32.GetForegroundWindow() != hwnd:
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)


async def _page_visible(call) -> bool:
    v = await call("Runtime.evaluate",
                   {"expression": "document.visibilityState",
                    "returnByValue": True})
    return v != "hidden"


async def _ensure_visible_async(call) -> str:
    """保证 Trae 页面可见, 返回 visible/restored/foreground/hidden。

    2026-12-12 实测根因: 窗口最小化(或被完全遮挡)时 visibilityState='hidden',
    Trae 前端停止重绘 —— 任务实际已提交并完成, 但输入框/消息列表/任务列表的
    DOM 全程是旧快照, 表现为「发送未生效」「SOLO 收不到回复」「附件菜单点不开」。
    2026-12-19 修复: 优先 CDP Emulation.setFocusEmulationEnabled 让后台隐藏页
    恢复 visible(不抢 OS 前台/不置顶); 仅当模拟无效时才还原/前置窗口。
    """
    try:
        await call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        await asyncio.sleep(0.15)
    except Exception:
        pass
    if await _page_visible(call):
        return "visible"
    _restore_window(activate=False)
    for _ in range(8):
        await asyncio.sleep(0.4)
        if await _page_visible(call):
            return "restored"
    _restore_window(activate=True)  # 仍被完全遮挡: 前置
    for _ in range(8):
        await asyncio.sleep(0.4)
        if await _page_visible(call):
            return "foreground"
    return "hidden"


def ensure_visible() -> str:
    """同步入口: attach/skill/model 等点击 DOM 之前调用(不可在事件循环内调用)。"""
    import websockets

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
                        return ((m.get("result") or {}).get("result") or {}).get("value")

            return await _ensure_visible_async(call)

    try:
        return str(asyncio.run(_go()))
    except Exception as exc:
        return "error:%s" % str(exc)[:80]


def _phys_screen(m, vx, vy):
    """视口 CSS 坐标 → 物理屏幕坐标(边框修正 × dpr, 同 doubao 套路)。"""
    border = (m["ow"] - m["iw"]) / 2.0
    return (int((m["sx"] + border + vx) * m["dpr"]),
            int((m["sy"] + (m["oh"] - m["ih"] - border) + vy) * m["dpr"]))


def _win_click(px, py) -> None:
    """系统级真点击(SetCursorPos + mouse_event);独立窗口菜单只认这个。"""
    import ctypes
    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(px), int(py))
    time.sleep(0.4)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    time.sleep(0.12)
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    time.sleep(0.3)


def _locate_button_near(px, py, half_w=55, half_h=32):
    """在预期点附近搜索签到按钮色块的真实中心(跨分辨率校准层)。

    菜单相对头像有 ±10px 级漂移(2026-12-01 三窗口尺寸实测), 固定偏移
    不可靠。检测规则: 按钮是与深色菜单背景差异>40 的圆角色块
    (亮态「签到」近白 / 灰态「已签到」中灰, 两者都认)。
    返回物理坐标或 None。
    """
    try:
        from PIL import ImageGrab
    except Exception:
        # 无 Pillow: 像素定位层不可用, 交回估算点/放弃(IPC 主通道不受影响)
        return None
    shot = ImageGrab.grab().convert("L")
    x0, y0 = int(px - half_w), int(py - half_h)
    x1, y1 = int(px + half_w), int(py + half_h)
    region = shot.crop((x0, y0, x1, y1))
    w, h = region.size
    pxs = region.load()
    # 背景色 = 区域四角中值(菜单深底)
    corners = [pxs[3, 3], pxs[w - 4, 3], pxs[3, h - 4], pxs[w - 4, h - 4]]
    bg = sorted(corners)[1]
    xs, ys, n = 0, 0, 0
    for yy in range(h):
        for xx in range(w):
            if abs(pxs[xx, yy] - bg) > 40:
                xs += xx
                ys += yy
                n += 1
    if n < 200:  # 按钮至少应有几百个差异像素
        return None
    # 防误判: 色块占比过高(整片区域都是异色=没开菜单/盖了别的窗)
    if n > (w * h) * 0.55:
        return None
    return (x0 + xs / n, y0 + ys / n)


# ---------------- 原生 IPC 签到(v2.10, 2026-12-05) ----------------
# Trae 新版把签到收进主进程 IPC(2026-12 实测, 旧版头像点击路径的
# 积分芯片已被 UI 更新隐藏: .icube-titlebar-cn-free-upgrade-button
# 带 hidden 类, aria-label 为空, _CREDITS_JS 恒为 null)。
# 主窗口/沙箱窗口均暴露 window.vscode.ipcRenderer, 可直接 invoke:
#   fetchCheckinCreditsStatus → {status:200, data:{checked_in, credits,
#                                extra_credits, enable, ...}}
#   claimCheckinCredits       → {status:200, data:{code:0,...},
#                                beijingDayKey}
# 优点: 服务端状态镜像, 不依赖像素/余额读数, claim 幂等。
_IPC_STATUS = "vscode:sandbox::main-invoke-fetchCheckinCreditsStatus"
_IPC_CLAIM = "vscode:sandbox::main-invoke-claimCheckinCredits"

_IPC_JS = """(async () => {
  try {
    const r = await window.vscode.ipcRenderer.invoke('%s');
    return JSON.stringify({ok: true, r});
  } catch (e) {
    return JSON.stringify({ok: false, err: String(e).slice(0, 200)});
  }
})()"""


async def _ipc_status_async() -> dict:
    """只读: IPC 查积分状态(不做签到动作); 失败返回 {}。"""
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=10 * 1024 * 1024) as ws:
        await ws.send(json.dumps(
            {"id": 1, "method": "Runtime.evaluate",
             "params": {"expression": _IPC_JS % _IPC_STATUS,
                        "returnByValue": True, "awaitPromise": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
            if m.get("id") == 1:
                res = (m.get("result") or {}).get("result", {})
                try:
                    j = json.loads(res.get("value") or "{}")
                except (ValueError, TypeError):
                    return {}
                r = j.get("r") or {}
                if j.get("ok") and r.get("status") == 200:
                    return r.get("data") or {}
                return {}


def credits_status() -> dict:
    """对外只读: Trae 积分余额/签到状态 {credits, checked_in, ...};
    Trae 未运行或 IPC 不可用返回 {}(调用方优雅降级)。"""
    try:
        return asyncio.run(_ipc_status_async())
    except Exception:
        return {}


async def _ipc_checkin_async() -> dict:
    import websockets
    url = await _page_url()
    async with websockets.connect(url, open_timeout=10,
                                  max_size=10 * 1024 * 1024) as ws:
        eid = [0]

        async def ev(expr):
            eid[0] += 1
            mid = eid[0]
            await ws.send(json.dumps(
                {"id": mid, "method": "Runtime.evaluate",
                 "params": {"expression": expr, "returnByValue": True,
                            "awaitPromise": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
                if m.get("id") == mid:
                    res = (m.get("result") or {}).get("result", {})
                    return res.get("value")

        async def ipc(channel):
            raw = await ev(_IPC_JS % channel)
            try:
                j = json.loads(raw or "{}")
            except (ValueError, TypeError):
                return {"ok": False, "err": "bad_json"}
            if not j.get("ok"):
                return {"ok": False, "err": j.get("err") or "ipc_error"}
            r = j.get("r") or {}
            if r.get("status") != 200:
                return {"ok": False, "err": "ipc_status_%s" % r.get("status")}
            return {"ok": True, "r": r}

        st = await ipc(_IPC_STATUS)
        if not st.get("ok"):
            return {"ok": False, "err": "ipc_unavailable:%s" % st.get("err")}
        data = (st["r"].get("data") or {})
        day = st["r"].get("beijingDayKey") or data.get("beijing_day_key")
        if data.get("checked_in") is True or data.get("did_checked_in") is True:
            return {"ok": True, "already": True, "via": "ipc",
                    "credits": data.get("credits"),
                    "reward": data.get("extra_credits"),
                    "day": day, "source": "ipc_status"}
        # 未签: 调 claim(幂等), 再查一次状态确认
        cl = await ipc(_IPC_CLAIM)
        if not cl.get("ok"):
            return {"ok": False, "err": "ipc_claim:%s" % cl.get("err")}
        day = cl["r"].get("beijingDayKey") or day
        code = (cl["r"].get("data") or {}).get("code")
        if code not in (0, None):
            return {"ok": False, "err": "ipc_claim_code_%s" % code}
        st2 = await ipc(_IPC_STATUS)
        if st2.get("ok"):
            d2 = st2["r"].get("data") or {}
            day = st2["r"].get("beijingDayKey") or day
            if d2.get("checked_in") is True or d2.get("did_checked_in") is True:
                return {"ok": True, "already": False, "via": "ipc",
                        "credits": d2.get("credits"),
                        "reward": d2.get("extra_credits"),
                        "day": day, "source": "ipc_claim"}
        return {"ok": False, "err": "ipc_claim_unconfirmed"}


async def _checkin_async() -> dict:
    import ctypes
    import websockets
    url = await _page_url()

    async def read_metrics_credits():
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                      "params": {"expression": _CREDITS_JS,
                                                 "returnByValue": True}}))
            while True:
                m = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                if m.get("id") == 1:
                    raw = (m.get("result") or {}).get("result", {}).get("value")
                    return json.loads(raw or "{}")

    before = (await read_metrics_credits()).get("credits")

    async with websockets.connect(url, open_timeout=10,
                                  max_size=10 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                                  "params": {"expression": _WIN_METRICS_JS,
                                             "returnByValue": True}}))
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
            if m.get("id") == 1:
                raw = (m.get("result") or {}).get("result", {}).get("value")
                break
    mm = json.loads(raw or "{}")
    if not mm.get("ax"):
        return {"ok": False, "err": "no_avatar"}
    if not before:
        return {"ok": False, "err": "no_credits_readout"}

    hwnd = _find_trae_hwnd()
    if not hwnd:
        return {"ok": False, "err": "no_window"}
    user32 = ctypes.windll.user32
    if user32.GetForegroundWindow() != hwnd:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
            time.sleep(1)
        user32.SetForegroundWindow(hwnd)
        time.sleep(1.2)

    # 清场: Esc 关掉残留面板(用量管理/消息中心等, 2026-12-01 跨尺寸实验
    # 教训 —— 面板开着会挡按钮区域并吃掉头像点击焦点)

    async def esc_clear():
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            for mid, t in ((99, "keyDown"), (100, "keyUp")):
                await ws.send(json.dumps(
                    {"id": mid, "method": "Input.dispatchKeyEvent",
                     "params": {"type": t, "key": "Escape", "code": "Escape",
                                "windowsVirtualKeyCode": 27}}))
        await asyncio.sleep(1.2)

    # 整轮重试(2026-12-01 跨尺寸实验: 菜单弹出不稳于面板/焦点干扰,
    # 定位层本身跨尺寸稳定 —— 校准恒定 drift(-17,+3)):
    #   Esc 清场 → 真点头像 → 偏移估位+局部搜索校准 → 命中即点
    apx, apy = _phys_screen(mm, mm["ax"], 20)
    est_x, est_y = _phys_screen(mm, mm["ax"] - 21, 162)
    target = None
    for round_i in range(3):
        if round_i:
            await esc_clear()
        _win_click(apx, apy)
        time.sleep(1.8)
        for _ in range(2):
            target = _locate_button_near(est_x, est_y)
            if target:
                break
            time.sleep(0.8)
        if target:
            break
    if not target:
        user32.SetCursorPos(est_x, est_y - 200)
        time.sleep(0.3)
        return {"ok": False,
                "err": "button_not_located(菜单未弹出或布局漂移超界, 已试3轮)"}
    _win_click(*target)
    time.sleep(3)

    after = (await read_metrics_credits()).get("credits")
    if after is None:
        return {"ok": False, "err": "no_credits_after"}
    if before is not None and after > before:
        return {"ok": True, "already": False, "reward": int(after - before),
                "credits": after}
    # 余额未变: 可能今天已签过(菜单按钮为已签态, 点了无害)
    return {"ok": True, "already": True, "credits": after,
            "note": "credits_unchanged"}


def checkin(quiet: bool = False) -> dict:
    """Trae 每日签到: 原生 IPC 优先(v2.10), 旧版头像菜单点击兜底。返回
    {ok, already, reward, credits, via, day} / {ok:False, err}。
    quiet=True(定时签到): 只走 IPC, 不点头像菜单(置前会抢用户焦点)。"""
    with _trae_lock:
        if quiet and not (cdp_alive() and _ws_ready()):
            # 定时签到: 客户端没开就不拉起(拉起会弹窗抢焦点)
            return {"ok": False, "err": "not_running_quiet"}
        ensure_trae()
        if not _wait_page_ready():
            return {"ok": False, "err": "trae_page_not_ready(45s)"}
        try:
            r = asyncio.run(_ipc_checkin_async())
        except Exception as exc:
            r = {"ok": False, "err": "ipc_exc:%s" % exc}
        if not r.get("ok") and not quiet:
            _dbg_trae("ipc checkin unavailable (%s) -> avatar fallback"
                      % str(r.get("err"))[:80])
            try:
                r2 = asyncio.run(_checkin_async())
                if r2.get("ok"):
                    r2["via"] = "avatar_click"
                    r = r2
                else:
                    r["ui_fallback"] = r2
            except Exception as exc2:
                r["ui_fallback"] = {"ok": False, "err": str(exc2)[:120]}
        _dbg_trae("checkin -> %s" % r)
        return r


def visibility() -> dict:
    """运行/CDP/窗口可见性(配置页执行体卡数据源,v2.3)。"""
    import winproc
    exe = "Trae CN.exe"
    running = winproc.proc_running(exe)
    alive = cdp_alive(timeout=0.8)
    visible = bool(winproc.find_window(exe)) if (running or alive) else False
    return {"running": running or alive, "cdp": alive, "visible": visible}


def set_mode(mode: str) -> str:
    """切换 Trae 窗口形态: IDE / SOLO / Agent(打开 Agent 侧入口)。

    2026-12-20 实机观察: 标题栏 `.icube-mode-tab-item-ide/solo` 是窗口形态切换;
    `v2-agent-entry-btn` 是 Agent 入口。这里只通过 CDP 点击并返回 clicked，
    不谎称已验证激活态（Trae 的 active class 不稳定，需产品后续提供可判定信号）。
    """
    key = (mode or "").strip().lower()
    sel = {"ide": ".icube-mode-tab-item-ide",
           "solo": ".icube-mode-tab-item-solo",
           "agent": ".v2-agent-entry-btn"}.get(key)
    if not sel:
        raise RuntimeError("Trae 不支持的窗口形态: %s(可选 IDE/SOLO/Agent)" % mode)

    async def _go():
        import websockets
        url = await _page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            await _trae_focus_emulate(ws)
            eid = [0]

            async def call(method, params=None):
                eid[0] += 1
                await ws.send(json.dumps({"id": eid[0], "method": method,
                                          "params": params or {}}))
                while True:
                    m = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
                    if m.get("id") == eid[0]:
                        return m.get("result") or {}

            async def ev(expr):
                r = await call("Runtime.evaluate",
                               {"expression": expr, "returnByValue": True})
                return (r.get("result") or {}).get("value")

            exists = await ev("!!document.querySelector(%s)" % json.dumps(sel))
            if not exists:
                raise RuntimeError("Trae 模式入口不存在: %s" % sel)
            await ev("(()=>{const e=document.querySelector(%s);"
                     "if(!e)return 'none';e.click();return 'clicked';})()"
                     % json.dumps(sel))
            await asyncio.sleep(1.2)
            return "clicked:" + mode

    with _trae_lock:
        ensure_trae()
        return asyncio.run(_go())


def new_task() -> bool:
    """点击左侧「新任务」，确保每次正常派发从空白会话开始。"""
    import websockets

    async def _go():
        url = await _page_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            async def call(method, params=None):
                await ws.send(json.dumps({"id": 1, "method": method,
                                          "params": params or {}}))
                while True:
                    m = json.loads(await ws.recv())
                    if m.get("id") == 1:
                        return m.get("result") or {}

            r = await call("Runtime.evaluate", {"expression": """
                (() => {
                  const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};
                  const el=[...document.querySelectorAll('*')].filter(vis)
                    .find(e=>!e.children.length && (e.textContent||'').trim()==='新任务');
                  if(!el) return 'none';
                  (el.closest('[class*="new-task-content"]') || el).click();
                  return 'clicked';
                })()
            """, "returnByValue": True})
            return ((r.get("result") or {}).get("value") == "clicked")

    try:
        return bool(asyncio.run(_go()))
    except Exception:
        return False


def stop() -> bool:
    """点聊天 UI 的「停止」按钮终止当前回合(控制面 stop 驱动半边)。

    返回 True=找到并点击;False=无运行中回合。
    """
    import websockets

    # 两种停止控件(2026-12-12 实测): IDE 模式是带 aria-label 的「停止」按钮;
    # SOLO 模式是发送按钮在生成期间换成的停止图标 —— 没有 aria-label, 按钮类名
    # 也不变, 只能靠里面 svg 的类名认。旧实现只认前者, SOLO 下永远返回 False。
    STOP_JS = (
        "(function(){"
        "const vis=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0;};"
        "const b=[...document.querySelectorAll('button')]"
        ".filter(e=>e.offsetParent!==null)"
        ".find(x=>{const a=(x.getAttribute('aria-label')||'').toLowerCase();"
        "const t=(x.innerText||'').trim();"
        "return a==='\u505c\u6b62'||a==='stop'||t==='\u505c\u6b62'"
        "||(/stop/i.test(a)&&a.length<12);});"
        "const ic=[...document.querySelectorAll(%s)].filter(vis)[0];"
        "if(!b&&!ic)return null;"
        "const r=(b||ic.closest('button')||ic).getBoundingClientRect();"
        "return JSON.stringify({x:r.x+r.width/2,y:r.y+r.height/2});})()"
    ) % json.dumps(_STOP_ICON_SEL)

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

            await _ensure_visible_async(call)
            pt = await call("Runtime.evaluate",
                            {"expression": STOP_JS, "returnByValue": True})
            if not pt:
                return False
            p = json.loads(pt)
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": p["x"], "y": p["y"],
                            "button": "left", "clickCount": 1})
            # 点了不等于停了: 停止控件消失才算停掉, 否则如实返回 False
            await asyncio.sleep(1.0)
            for _ in range(5):
                left = await call("Runtime.evaluate",
                                  {"expression": STOP_JS, "returnByValue": True})
                if not left:
                    return True
                await asyncio.sleep(0.8)
            return False

    try:
        return asyncio.run(_go())
    except Exception:
        return False
