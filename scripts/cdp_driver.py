# -*- coding: utf-8 -*-
"""cdp_driver.py —— WorkBuddy 桌面端驱动(v0.9 路由器的第一个执行体)。

原理(已在本机全链验证):
  WB 以 --remote-debugging-port 启动后,本机进程可经 CDP(调试协议)
  完全驱动其界面:定位输入框 → 模拟键盘输入任务 → 点击发送 → 轮询回复。
  对 WB 而言,这些输入与用户本人打字无异——零注入、零数据库写入、零信任依赖。

职责边界:
  - 只投任务文本、只收结果文本;不进入 WB 的存储/配置/自动化体系;
  - WB 生命周期由本驱动管理(未运行则带调试口启动);
  - 单并发:WB 单会话,同一时刻只投一条任务(路由层保证)。

安全边界:
  - CDP HTTP 请求使用固定常量 host/port(127.0.0.1:9222)与白名单路径,
    不存在由外部输入构造的请求目标;
  - 进程操作仅限固定可执行文件名 WorkBuddyAI.exe,参数列表调用。
依赖:websockets(桥既有依赖,零新增);http.client/JSON 标准库。
"""
from __future__ import annotations

import asyncio
import ctypes
import http.client
import json
import os
import re
import time
from pathlib import Path
import threading
import weakref

CDP_PORT = 9222
# 国内版/国际版共用同一套 UI 驱动代码，由 workbuddy_ai_driver 在本模块加载后
# 覆写以下模块级配置（隔离模块实例，CDP 端口/进程名/会话状态互不串线）。
AGENT_NAME = "workbuddy"
DISCOVERY_KEY = "workbuddy"
LAUNCH_ENV_PORT = False

import agent_fork  # noqa: E402  (FR-C11 分叉检测/自动应答)
import result_judge  # noqa: E402  (B3-01 统一回合判定)

# 分叉等待词(模块级: 忙碌预检豁免/守望者/应答闸共用)
_FORK_WAIT_MARKS = ("等待你的回答", "你希望我怎么处理",
                    "请选择", "等你下一步指令")
CDP_HOST = "127.0.0.1"  # 唯一允许的 CDP 地址(本机回环,常量)
CDP_PATH_VERSION = "/json/version"
CDP_PATH_LIST = "/json/list"
CDP_ALLOWED_PATHS = (CDP_PATH_VERSION, CDP_PATH_LIST)
# WB 可执行名:新版(独立发行)为 WorkBuddy-app.exe / WorkBuddy.exe,
# 旧版为 WorkBuddyAI.exe; 2026-12-13 实测还有带空格的 "WorkBuddy AI.exe"。
# 2026-12-16: 新版实际运行进程名是 WorkBuddy-app.exe, 之前只认 WorkBuddy.exe
# 导致「运行中/窗口可见/会话」全部误判为 false。
WB_EXE_NAMES = ("WorkBuddy-app.exe", "WorkBuddy.exe", "WorkBuddyAI.exe",
                "WorkBuddy AI.exe")
# 兜底候选:仅在"进程发现"与"注册表发现"都落空时使用(常见默认安装位)
WB_EXE_CANDIDATES = [
    Path.home() / "AppData/Local/Programs/WorkBuddy" / "WorkBuddy.exe",
    Path.home() / "AppData/Local/Programs/WorkBuddyAI" / "WorkBuddyAI.exe",
]
POLL_TIMEOUT = 180  # 单任务回复等待上限(秒)
# JSONL 旁路观测配置（turn_observer）：默认读取 ~/.workbuddy/projects；
# 独立模块实例（如 WorkBuddy AI 国际版）可覆写为各自目录或设 False 禁用。
JSONL_OBSERVER_ENABLED = True
JSONL_ROOT_DIR = ""  # 空字符串表示用 turn_observer 默认推断
_LAST_TURN_EVIDENCE: dict = {}  # 最近一次采集的证据等级元数据（供上层审计）
_cdp_lock = threading.Lock()  # 同一时刻只允许一个 CDP 操作
# 停止信号: stop_wb 点停止后置位，正在等待回复的 _poll_* 线程立即退出并释放
# desk_lock；下一次 deliver_and_collect 开始时清空（2026-12-19 实机：停止后旧
# 线程占锁导致下一条任务一直卡 dispatching）。
_STOP_REQUEST = threading.Event()
_MAX_RETRY = 0  # B4-38/M2: 驱动层不盲重试；由路由层安全重试闸统一控制(最多 1 次)
# WB 界面里的过渡/占位文案(不是任务回复):轮询时跳过,等真实内容
TRANSIENT_MARKS = ("已完成", "准备中", "正在启动", "加载中", "思考中",
                   "请稍候", "正在输入", "运行环境",
                   "Preparing runtime environment", "Preparing runtime",
                   "Setting things up", "Loading", "Thinking...",
                   "Generating...")


def _is_transient_reply(text: str) -> bool:
    """短加载占位(text 含「已完成/思考中」等)才过滤。

    2026-12-18 实机: 完整回复正文里出现“任务已完成”也被当成占位永远丢弃，
    任务 24s 就做完却卡在 running 直到超时。只对短占位串判定。
    """
    s = (text or "").strip()
    if not s:
        return False
    if len(s) <= 80 and any(m in s for m in TRANSIENT_MARKS):
        return True
    # 2026-12-18 实机: 工具执行期间 WorkBuddy 的状态头是「已处理 Ns」，
    # 完成后的状态头是「已完成 Ns」；带「已处理 Ns」状态头，或正文仍停在
    # 「深度思考中/正在生成」结尾，都不能当最终回复（只认明确进度特征，
    # 避免误伤最终回答里正常提到这些词的文本）。
    if re.search(r"(?m)^\s*已处理\s*\d+", s):
        return True
    # 国际版英文界面状态头（Processed/Completed 1s / Preparing runtime...）
    if re.search(r"(?im)^\s*(?:Processed|Completed)\s+\d+(?:\.\d+)?\s*(?:s|sec(?:onds?)?)?\s*$", s):
        return True
    if s.rstrip().endswith(("深度思考中", "正在思考", "正在生成",
                            "Preparing runtime environment...", "Thinking...",
                            "Generating...")):
        return True
    return False


# 隔离测试/预览环境通过 XIAOZHI_BRIDGE_ROOT 指定独立根目录时，日志写到隔离目录，
# 避免门禁/测试进程污染仓库真实 data/bridge.log。
_LOG_BASE = os.environ.get("XIAOZHI_BRIDGE_ROOT", "").strip()
LOG_FILE = (Path(_LOG_BASE) / "data" / "bridge.log") if _LOG_BASE \
    else (Path(__file__).resolve().parent.parent / "data" / "bridge.log")


def _dbg(msg: str) -> None:
    """CDP 驱动调试日志:追加到 data/bridge.log(与 relay 同文件,失败静默)。

    LOG_FILE 是模块级变量: 离线测试环境(tools/interaction_bug_hunter._IsolatedEnv)
    把它改到临时目录, 测试日志不再混进真实运行日志。
    """
    try:
        log = LOG_FILE
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as f:
            f.write("[%s] [cdp] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _http_json(path: str, timeout: float = 5.0):
    """CDP HTTP 端点请求:host/port 为常量,path 限白名单,无动态目标。"""
    if path not in CDP_ALLOWED_PATHS:
        raise ValueError("CDP path 不在白名单")
    conn = http.client.HTTPConnection(CDP_HOST, CDP_PORT, timeout=timeout)
    try:
        conn.request("GET", path)
        return json.loads(conn.getresponse().read().decode("utf-8"))
    finally:
        conn.close()


def cdp_alive(timeout: float = 4.0) -> bool:
    """调试端口是否就绪。"""
    try:
        return bool(_http_json(CDP_PATH_VERSION, timeout=timeout))
    except Exception:
        return False


def _proc_image_path(name: str) -> str | None:
    """按进程名取运行中进程的 exe 完整路径(ctypes 纯调用,零外部依赖)。"""
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb)):
        return None
    count = cb.value // ctypes.sizeof(ctypes.c_ulong)
    for i in range(count):
        h = k32.OpenProcess(0x1000, False, arr[i])  # PROCESS_QUERY_LIMITED_INFORMATION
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


def _find_wb_exe() -> Path | None:
    """定位 WB 可执行文件(三层发现,WB 升级换名/换位置都能跟):
    ① 运行中进程的真实路径(最准:装在哪都能拿到) →
    ② 注册表卸载条目(DisplayIcon/InstallLocation,覆盖一切正规安装) →
    ③ 已知路径兜底。"""
    for name in WB_EXE_NAMES:
        p = _proc_image_path(name)
        if p:
            return Path(p)
    try:
        import agent_discovery
        hit = agent_discovery.find_exe(DISCOVERY_KEY)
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
                            low = display.lower()
                            if "workbuddy" not in low:
                                continue
                            _is_ai = ("workbuddy ai" in low or "workbuddyai" in low)
                            if DISCOVERY_KEY == "workbuddy-ai" and not _is_ai:
                                continue
                            if DISCOVERY_KEY == "workbuddy" and _is_ai:
                                continue
                            for vname in ("DisplayIcon", "InstallLocation"):
                                try:
                                    v = winreg.QueryValueEx(sk, vname)[0] or ""
                                except OSError:
                                    continue
                                cand = Path(v.strip('"').split(",")[0])
                                if cand.suffix.lower() == ".exe" and cand.exists():
                                    return cand
                                if cand.is_dir():
                                    for name in WB_EXE_NAMES:
                                        e = cand / name
                                        if e.exists():
                                            return e
                    except OSError:
                        continue
    for c in WB_EXE_CANDIDATES:
        if c.exists():
            return c
    return None


def wb_running() -> bool:
    return any(_proc_image_path(n) for n in WB_EXE_NAMES)


def _kill_wb() -> None:
    """结束全部 WB 进程(新旧 exe 名都覆盖)。"""
    import subprocess
    for name in WB_EXE_NAMES:
        subprocess.run(["taskkill", "/IM", name, "/F"],
                       capture_output=True, text=True, shell=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _find_wb_hwnd() -> int:
    """枚举顶层窗口,按属主进程的 exe 名匹配 WB 主窗口(标题无关)。
    Electron 应用清一色 Chrome_WidgetWin_1 窗口类,标题也随版本改,
    只有"窗口属主进程是谁"是稳定的。返回主窗口句柄(优先有标题的),没有则 0。"""
    import ctypes
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    wanted = {n.lower() for n in WB_EXE_NAMES}
    hits = []  # (hwnd, has_title)

    proto = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)

    def _owner_is_wb(hwnd) -> bool:
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = ctypes.c_ulong(512)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return False
            return buf.value.rsplit("\\", 1)[-1].lower() in wanted
        finally:
            k32.CloseHandle(h)

    def _cb(hwnd, _lparam):
        if _owner_is_wb(hwnd):
            title = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, title, 64)
            hits.append((hwnd, bool(title.value.strip())))
        return 1  # 继续枚举

    user32.EnumWindows(proto(_cb), 0)
    if not hits:
        return 0
    titled = [h for h, t in hits if t]
    return (titled or [h for h, _ in hits])[0]


def _has_wb_window() -> bool:
    """WB 主窗口是否存在(含最小化;托盘真退出则 False)。"""
    return bool(_find_wb_hwnd())


def _wait_page_ready(timeout: float = 20.0) -> None:
    """等 WB 页面渲染完成。

    ensure_wb 重启 WB 后页面有一个加载窗口期:此刻 markdown 容器尚未渲染,
    基线查询会读到空串 → poll 把上一任务的旧回复误判为新回复(基线≠旧文本)。
    故 CDP 就绪后再等 readyState=complete + 渲染沉降,才允许进入投递。"""
    import asyncio

    async def _wait() -> None:
        import websockets
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                url = await _page()
                async with websockets.connect(url, max_size=1024 * 1024) as ws:
                    r = await _cdp_call(ws, 1, "Runtime.evaluate", {
                        "expression": "document.readyState",
                        "returnByValue": True})
                    if (r.get("result") or {}).get("value") == "complete":
                        await asyncio.sleep(2.5)  # 会话内容渲染沉降
                        return
            except Exception:
                pass
            time.sleep(1.5)

    asyncio.run(_wait())


def ensure_wb(activate: bool = False) -> str:
    """保证 WB 以调试口运行、页面渲染完成; 默认不抢前台(仅显式 L2 交互传 True)。"""
    import subprocess
    if cdp_alive():
        if _has_wb_window():
            if activate:
                _bring_to_front()
            else:
                _bring_to_front(activate=False)
            _wait_page_ready()
            return "cdp-ready"
        # 有调试口但主窗口不在(托盘退出/被关):渲染进程随即挂起,输入与轮询都不可靠 → 重启
        _kill_wb()
        time.sleep(3)
    exe = _find_wb_exe()
    if not exe:
        raise RuntimeError("未找到 WorkBuddy 可执行文件(请确认已安装 WorkBuddy)")
    if wb_running():
        # 在跑但没开调试口:必须重启才能开通道
        _kill_wb()
        time.sleep(3)
    env = None
    if LAUNCH_ENV_PORT:
        env = dict(os.environ)
        env["WORKBUDDY_REMOTE_DEBUGGING_PORT"] = str(CDP_PORT)
    subprocess.Popen([str(exe), f"--remote-debugging-port={CDP_PORT}"],
                     shell=False, env=env)
    deadline = time.time() + 40
    while time.time() < deadline:
        time.sleep(2)
        if cdp_alive():
            if activate:
                _bring_to_front()
            else:
                _bring_to_front(activate=False)
            _wait_page_ready()
            return "restarted-with-cdp"
    raise RuntimeError("WorkBuddy 启动后调试端口未就绪(等待超时)")


_FOCUS_EMULATED: "weakref.WeakSet" = weakref.WeakSet()


async def _cdp_focus_emulation(ws, timeout: float = 5.0) -> None:
    """免焦点让隐藏页继续渲染: 仅在 CDP 层模拟焦点/可见性, 不抢 OS 前台。

    2026-12-19 实测: WB 窗口被其他窗口覆盖时 document.visibilityState=hidden,
    虚拟消息列表/定时器被冻结 → 后台切回长会话或读新回复时 DOM 不更新、
    follow_up 轮询空转到 900s。Emulation.setFocusEmulationEnabled(true)
    把 visibilityState 变为 visible 且前台窗口/焦点监控完全不变。
    该 override 随 websocket 断开失效, 所以每条连接首次调用时自动补一次。
    """
    try:
        need = ws not in _FOCUS_EMULATED
    except Exception:
        need = True
    if not need:
        return
    try:
        _FOCUS_EMULATED.add(ws)
    except Exception:
        pass
    try:
        await ws.send(json.dumps({
            "id": 0, "method": "Emulation.setFocusEmulationEnabled",
            "params": {"enabled": True}}))
        while True:
            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
            msg = json.loads(raw)
            if msg.get("id") == 0:
                break
    except Exception:
        pass


async def _cdp_call(ws, eid: int, method: str, params: dict | None = None,
                    timeout: float = 30.0) -> dict:
    """发一条 CDP 命令并等对应 id 的响应。

    必须有超时: 渲染进程忙/切模型面板卡住时, 无超时的 recv 会永远等下去
    (2026-12-12 实测 models 阶段卡死 20 分钟, 其它阶段全被拖住)。
    """
    if method != "Emulation.setFocusEmulationEnabled":
        await _cdp_focus_emulation(ws, timeout=min(5.0, timeout))
    payload = json.dumps({"id": eid, "method": method, "params": params or {}})
    await ws.send(payload)
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        msg = json.loads(raw)
        if msg.get("id") == eid:
            return msg.get("result") or {}


async def _page():
    pages = _http_json(CDP_PATH_LIST)
    page = next((p for p in pages
                 if p.get("type") == "page"
                 and (("WorkBuddy" in (p.get("title") or ""))
                      or "renderer/index.html" in (p.get("url") or ""))), None)
    if not page:
        raise RuntimeError("WorkBuddy 主页面未找到(应用可能未完成启动)")
    return page["webSocketDebuggerUrl"]




def _bring_to_front(activate: bool = True):
    """把 WB 主窗口带到前台（仅显式 L2 操作）；activate=False 只无激活恢复。"""
    hwnd = _find_wb_hwnd()
    if hwnd:
        if ctypes.windll.user32.GetForegroundWindow() == hwnd:
            return
        if not activate:
            if ctypes.windll.user32.IsIconic(hwnd):
                ctypes.windll.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                time.sleep(0.4)
            return
        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.2)
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        time.sleep(0.3)


# 读取最后一条消息文本(deliver 取基线与 poll 读结果共用同一查询)。
# 策略:对每个消息容器(message/turn,嵌套时外层列表也会命中)分别计算正文
# (innerText 逐行剔除发件人名/状态徽章/时间戳/加载占位),取最后一个非空 body。
# 嵌套结构下最后一个非空 body 即最内层的回复正文;叶子块方案在不同 UI 版本下不稳定。
# 回复读齐(deliver 取发送前快照数组,poll 找快照之外的新回复)。
# 快照架构:等值比较单基线太脆——WB 重启竞态/渲染空窗时基线可能为空,旧回复
# 就会被当成新回复。改为:发送前收集全部回复体正文做快照数组;poll 从最新往
# 回找「不在快照里的正文」。占位:__SENT__(任务原文前 24 字,过滤用户气泡行)。
# 聊天主列过滤(v1.1.2):侧栏任务预览卡也用 markdown 类,曾把别的任务的预览
# 文本误当回复(实测:吧唧延迟任务的预览被当成主页任务结论)。以输入框为锚:
# 只认与聊天输入框同列、位于其上方的元素。
_REPLY_BODY_ARRAY_JS = """
    (() => {
      const SENT = __SENT__;
      // 模型芯片噪声(T02 实测): 模型切换后芯片文本("Hy4 flash"/"自动")混进
      // 回复容器,短数字回复被顶掉。按模型名特征整行剔除。
      const MODEL_CHIP_RE = /(deepseek|kimi|glm[-\\s]?\\d|豆包\\s?\\d|doubao|minimax|qwen|hy\\s?\\d|mistral|gemini|claude|gpt[-\\s]?\\d|\\bflash\\b|\\blite\\b)/i;
      const clean = s => (s || '').split('\\n').map(x => {
        const t = x.trim();
        if (!((t.length > 1) || /^\\d+$/.test(t))) return '';
        if (t === '自动'
            || (SENT && t.includes(SENT))
            || MODEL_CHIP_RE.test(t)
            || /^(已完成|准备中|思考中|进行中|正在)/.test(t)
            || /^(?:Processed|Completed)\\s+\\d+(?:\\.\\d+)?\\s*(?:s|sec)?$/i.test(t)
            || /^(?:Preparing runtime environment|Preparing runtime|Setting things up|Loading|Thinking|Generating)(?:\\.\\.\\.)?$/i.test(t)
            || /^(WorkBuddy AI|WorkBuddy|You|用户|助手)$/.test(t)
            || /^\\d{1,2}:\\d{2}$/.test(t)
            || /^\\d+(\\.\\d+)?\\s*(s|秒|分|分钟)$/.test(t)) return '';
        return x.replace(/[ \\t]+$/, '');
      }).filter(x => x !== '').join('\\n');
      const inputEl = [...document.querySelectorAll('div[contenteditable="true"]')]
        .filter(e => e.offsetParent !== null)
        .sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top)[0];
      const ir = inputEl ? inputEl.getBoundingClientRect() : null;
      const inChat = el => {
        if (!ir) return true;
        const r = el.getBoundingClientRect();
        if (r.width < 80 || r.height < 8) return false;
        return r.right > ir.left - 40 && r.bottom <= ir.top + 30;
      };
      const bodies = [];
      const mds = [...document.querySelectorAll('[class*="markdown"]')].filter(inChat);
      for (let i = mds.length - 1; i >= 0; i--) {
        const b = clean(mds[i].innerText);
        if (b) bodies.push(b);
      }
      if (!bodies.length) {
        const turns = [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
          .filter(e => !/self/i.test((e.className || '').toString())).filter(inChat);
        for (const e of turns) {
          const b = clean(e.innerText);
          if (b) bodies.push(b);
        }
      }
      return bodies;
    })()
"""


def _reply_query(marker_json: str = '""', snapshot_json: str = "") -> str:
    """回复查询双形态:
    deliver(不带 snapshot_json)→ 返回全部回复体数组(发送前快照, 底部在前);
    poll(带 marker+snapshot_json)→ 返回快照外的新回复块(自上而下拼接)。

    2026-12-29 实测 WorkBuddy 5.13.2: 一轮 agent 执行会拆成多个 markdown 块
    (如先输出「我先探索仓库结构…」, 再输出工具结果和最终总结)。旧实现只取
    第一条不在 OLD 里的块(即最旧的一块), 导致最终回复永远停在开头进度句,
    2 次稳定后就被当成 done。这里收集本轮全部新块并去掉被后续块包含的前缀。
    """
    inner = _REPLY_BODY_ARRAY_JS.replace("__SENT__", marker_json)
    if not snapshot_json:
        return inner
    return ("((arr) => { const OLD = " + snapshot_json + ";"
            " const fresh = []; for (const b of arr) { if (OLD.indexOf(b) === -1) fresh.unshift(b); }"
            " const keep = []; for (const b of fresh) { if (!keep.some(k => k.includes(b))) keep.push(b); }"
            " return keep.filter(b => !keep.some(o => o !== b && b.includes(o))).join('\\n\\n'); })("
            + inner + ")")


_WB_RATE_RE = re.compile(r"\d+(?:\.\d+)?\s*[x×]", re.I)


def _wb_model_match(text: str, name: str) -> bool:
    """WB 模型名边界匹配：Kimi-K3 不能命中 Kimi-K3.1-Pro，Hy4 不能命中 Hy4 flash。

    档位名可以带倍率(select_effort 传 '快速0.15x')，而芯片回读只有
    'Select model: 快速' —— 2026-12-13 实测因此把**成功的切换误判成失败**，
    所以匹配前两边都去掉倍率。
    """
    c = _WB_RATE_RE.sub(" ", text or "").lower()
    n = _WB_RATE_RE.sub(" ", name or "").lower().strip()
    if not n:
        return False
    if _wb_match_core(c, n):
        return True
    if n.endswith("free") and len(n) > 4:
        # 免费档别名: 面板里叫 'Hy4 flash', 芯片回读也是它 —— 付费的 'Hy4' 不算数
        return _wb_match_core(c, n[:-4] + " flash")
    return False


def _wb_match_core(c: str, n: str) -> bool:
    i = c.find(n)
    while i >= 0:
        rest = c[i + len(n):]
        # 名字后面必须是结尾 / 倍率数字 / 中文标签 / 空格后接非字母;
        # 空格后接字母就是另一个模型(Hy4 flash 不是 Hy4)。
        ok = (not rest or rest[0].isdigit() or "\u4e00" <= rest[0] <= "\u9fff"
              or (rest[0].isspace() and (len(rest) == 1 or not rest[1].isalpha())))
        if ok:
            return True
        i = c.find(n, i + 1)
    return False


async def _select_model_inline(call, ev, name_prefix: str) -> str:
    """在**当前 ws 会话内**选模型(必须在「新建任务」之后、输入文本之前调用——
    新任务会把模型重置回默认档,先切后建等于白切,实测教训 v1.1.2)。

    实现用 JS 直点 DOM(btn.click()/option.click()),不用 CDP 坐标点击——
    实测坐标点击对 WB 的 dropdown 完全无效(attempt did not stick),而 DOM
    click 一次到位。点击后回读 aria-label 硬验证,不验证=不知道真假。"""
    get_cur = """
        (() => {
          const b = [...document.querySelectorAll('button')]
            .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                     || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                     && x.offsetParent !== null);
          if (!b) return null;
          return JSON.stringify({ cur: b.getAttribute('aria-label') });
        })()
    """
    js_click = """
        (async () => {
          const sleep = ms => new Promise(r => setTimeout(r, ms));
          const findBtn = () => [...document.querySelectorAll('button')]
            .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                     || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                     && x.offsetParent !== null);
          const btn = findBtn();
          if (!btn) return JSON.stringify({err: 'no-selector'});
          btn.click();
          const before = btn.getAttribute('aria-label') || '';
          // 下拉渲染等待(隐藏/后台窗口定时器会被节流, 固定 sleep 不可靠)
          const pickItems = () => [...document.querySelectorAll(
            '.cr-model-selector__item, [role="option"], [role="menuitem"], [class*="dropdown"] li, [class*="popover"] li')]
            .filter(e => e.offsetParent !== null && (e.textContent || '').trim());
          let items = [];
          for (let i = 0; i < 8; i++) {
            await sleep(350);
            items = pickItems();
            if (items.some(e => /cr-model-selector__item/.test(String(e.className)))) break;
          }
          if (!items.length) items = pickItems();
          const NAME = __NAME__;
          const base = NAME.replace(/free$/i, '');
          // v1.1.3: 当前 WB 版本下拉项 = .cr-model-selector__item(无 role=option);
          // 裸 li 兜底会把会话聊天消息当选项点错(WB 校准任务实测),故精确类优先,
          // 旧结构选择器次之,裸 li 已移除。
          // 名字后面只认结尾 / 空格后的非字母 / 数字 / 中文: 空格后接字母是别的模型
          const edge = rest => !rest || (/^[\\s\\d\\u4e00-\\u9fff]/.test(rest)
                                         && !/^\\s+[A-Za-z]/.test(rest));
          const wantFree = /free|\\u514d\\u8d39/i.test(NAME);
          // 2027-01-01: 面板模型名大小写与目录/注册表不一致(DeepSeek↔Deepseek),
          // 统一小写比较, 边界规则不变。
          const low = s => String(s || '').toLowerCase();
          const match = (t, n) => low(t).startsWith(low(n)) && edge(t.slice(n.length));
          const byName = items.find(e => match(e.textContent.trim(), NAME));
          // 'Hy4Free': 只认 '基础名 … 0.00x' 那一行, 绝不落到付费的同名模型
          const byFree = (wantFree && base !== NAME) ? items.find(e => {
            const t = e.textContent.trim();
            return match(t, base) && /0\\.00x/.test(t);
          }) : null;
          const byBase = (base !== NAME && !wantFree) ? items.find(e => {
            const t = e.textContent.trim();
            return match(t, base);
          }) : null;
          const hit = byName || byFree || byBase;
          if (!hit) return JSON.stringify({err: 'no-option', n: items.length,
                                           seen: items.map(e => (e.textContent || '').trim().slice(0, 24)).slice(0, 12)});
          const label = hit.textContent.trim().slice(0, 40);
          hit.click();
          // 回读等待:aria-label 更新有延迟; 只等它变化, 是否匹配交给 Python 的
          // _wb_model_match 判(避免 Hy4Free 误认付费的 Hy4 已选中)
          let cur = before;
          for (let i = 0; i < 8; i++) {
            await sleep(500);
            const b2 = findBtn();
            cur = b2 ? (b2.getAttribute('aria-label') || '') : '';
            if (cur && cur !== before) break;
          }
          return JSON.stringify({clicked: label, after: cur});
        })()
    """.replace("__NAME__", json.dumps(name_prefix))

    # 就绪等待:新建任务刚点完时选择器可能还没渲染(v1.1.2 实测 1 次未找到)
    p = None
    for _ in range(10):
        rect = await ev(get_cur)
        if rect:
            p = json.loads(rect)
            break
        await asyncio.sleep(1)
    if not p:
        raise RuntimeError("未找到模型选择器(新建任务后 10s 内未渲染)")
    current = p.get("cur", "")
    if _wb_model_match(current, name_prefix):
        _dbg("model already " + current)
        return "already:" + current

    last = ""
    for attempt in (1, 2):
        # call 返回的是 CDP 原始响应 {result:{value}}; 这里统一用 ev 取 value,
        # 并把 JS 异常变成可见的 err(2027-01-01: 之前 json.loads(dict) 永远失败,
        # 每次切模型都被判成「did not stick」)。
        try:
            raw = await ev(js_click)
        except Exception as exc:
            _dbg("model js-click err(%d): %s" % (attempt, str(exc)[:120]))
            last = "模型切换未生效(DOM 点击后 aria-label 未变化): " + name_prefix
            await asyncio.sleep(1.5)
            continue
        try:
            d = json.loads(raw or "{}")
        except Exception:
            d = {}
        if d.get("err"):
            _dbg("model js-click err(%d): %s" % (attempt, d.get("err")))
            last = "模型下拉里没有匹配 %s 的选项" % name_prefix
            await asyncio.sleep(1.5)
            continue
        after = str(d.get("after") or "")
        if _wb_model_match(after, name_prefix):
            _dbg("model VERIFIED(in-session): %s" % after)
            return "verified:" + after
        _dbg("model js-click attempt %d did not stick (after=%s clicked=%s)"
             % (attempt, after[:40], str(d.get("clicked") or "")[:40]))
        last = "模型切换未生效(DOM 点击后 aria-label 未变化): " + name_prefix
        await asyncio.sleep(1.5)
    raise RuntimeError(last or ("模型切换未生效(DOM 点击后 aria-label 未变化): "
                                + name_prefix))


# WB 工作中检测:代理还在跑任务时(工具执行/生成中),输入区会出现停止按钮或
# 加载指示;据此区分「中间叙述」与「最终结论」,避免提前截断(v1.1.2 实测教训:
# WB 中途 narrate 停顿 10s 即被误认为结论,真结论 5 分钟后才出)。
_WORKING_JS = """
    (() => {
      const stop = [...document.querySelectorAll('button,[role=button]')].find(e => {
        const s = ((e.getAttribute('aria-label') || '') + ' ' + (e.title || '') + ' '
                   + (e.textContent || '')).trim();
        return /^(停止|stop|中断|终止)/i.test(s) && e.offsetParent !== null;
      });
      const loading = [...document.querySelectorAll(
        '[class*="loading"],[class*="streaming"],[class*="thinking"],[class*="running"]')]
        .some(e => e.offsetParent !== null);
      return JSON.stringify({ stop: !!stop, loading: loading });
    })()
"""


async def _deliver_async(text: str, model_pref: str | None = None,
                         follow_up: bool = False,
                         preserve_attachments: bool = False,
                         strict_model: bool = False,
                         skip_new_task: bool = False) -> list:
    """投递任务文本;返回发送前的回复快照数组(poll 据此只认新回复)。

    model_pref 非空时,在「新建任务」之后、输入文本之前,于同一会话内切模型
    (顺序不可颠倒:新建任务会重置模型档位)。
    follow_up=True: 跳过「新建任务」,在**当前会话**续发——Run-to-Done 跟进
    (v1.1.0):不重置上下文,前序产出继续可用。
    preserve_attachments=True: 输入前不按 Ctrl+A（会连同附件芯片一起选中并
    被 insertText 覆盖掉），用于附件已挂好、只需补任务文本的场景。"""
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True, "awaitPromise": True})
            if "exceptionDetails" in r:
                raise RuntimeError(r["exceptionDetails"]["exception"]
                                   .get("description", "")[:200])
            return r.get("result", {}).get("value")

        # 0) 默认不碰 OS 焦点：后台可见窗口直接走 CDP；仅页面被最小化/隐藏时
        #    做无激活恢复，再交给 CDP 激活页面渲染。
        try:
            vis0 = await ev("document.visibilityState")
        except Exception:
            vis0 = "visible"
        if vis0 != "visible":
            _bring_to_front(activate=False)
            await asyncio.sleep(0.6)
            try:
                await call("Page.bringToFront")
            except Exception:
                pass
            await asyncio.sleep(0.4)

        # 0.2) 忙碌感知(v3.0, 2026-11-28 三实验修正): WB 是多任务并行+
        # 同会话消息排队模型——运行中投新任务不打断(实验A: 计时继续)、
        # 注入消息被排队吸收回合后执行(实验B: "实验B注入成功"落盘)、
        # 并行新会话发送完全可靠(实验C)。旧版"忙碌等 600s"是过度保守,
        # 曾造成矩阵卡死与假失败。此处只记录,不再等待/拒绝。
        try:
            wj0 = await ev(_WORKING_JS)
            w0 = json.loads(wj0 or "{}")
            if w0.get("stop") or w0.get("loading"):
                _dbg("WB busy (a task is running) — dispatching in parallel "
                     "(WB supports concurrent tasks)")
        except Exception:
            pass

        # 0.4) 每次投递都先「新建任务」——命令进全新会话,不与旧任务上下文串线。
        # follow_up 模式跳过本步(Run-to-Done:同会话续发,上下文延续)。
        # 新会话验证(2026-11-28 实测教训): 点击会**静默失败**(任务发进旧会话,
        # 收集到旧分叉文本,分叉应答误射)。判定: 新会话聊天列 0 个 markdown 容器;
        # 不新则换法重开(JS 点击 → Ctrl+Alt+N → 坐标点击),3 次仍不新则如实报错。
        if follow_up:
            _dbg("follow_up: skip new-task, continue current session")
        elif skip_new_task:
            # 调用方已同步开好新会话并完成模型/档位设置(任务级档位路径),
            # 这里不再开新会话, 否则会把刚设好的模型与档位重置。
            _dbg("skip_new_task: session prepared by caller")
        else:
            fresh = False
            for try_i in range(3):
                newt = await ev("""
                (() => {
                  const hit = [...document.querySelectorAll('button, a, [role=button], [title], span')]
                    .filter(e => e.offsetParent !== null)
                    .find(e => {
                      const s = ((e.textContent || '') + ' ' + (e.title || '')).trim();
                      return s === '新建任务' || s === '新的任务' || s === '新对话'
                          || s === '新建对话' || s === 'New Task' || s === '新任务';
                    });
                  if (!hit) return 'no-btn';
                  hit.click();
                  return 'clicked';
                })()
            """)
                await asyncio.sleep(1.8)
                if newt != "clicked":
                    # 兜底: 快捷键 Ctrl+Alt+N(WB 侧栏标注的 New Task 快捷键)
                    _dbg("new-task button not found, trying Ctrl+Alt+N")
                for typ in ("keyDown", "keyUp"):
                    await call("Input.dispatchKeyEvent",
                               {"type": typ, "modifiers": 3, "key": "n", "code": "KeyN",
                                "windowsVirtualKeyCode": 78, "nativeVirtualKeyCode": 78})
                await asyncio.sleep(1.8)
                mds_n = await ev("""
                    (() => {
                      const mds = [...document.querySelectorAll('[class*="markdown"]')]
                        .filter(e => e.offsetParent !== null);
                      const eds = [...document.querySelectorAll(
                          'div[contenteditable="true"]')]
                        .filter(e => e.offsetParent !== null);
                      return JSON.stringify({ mds: mds.length, eds: eds.length });
                    })()
                """)
                try:
                    cnt = json.loads(mds_n or "{}")
                except Exception:
                    cnt = {}
                if cnt.get("eds") and not cnt.get("mds"):
                    fresh = True
                    break
                _dbg("new-task attempt %d not fresh (mds=%s eds=%s), retry"
                     % (try_i + 1, cnt.get("mds"), cnt.get("eds")))
            if not fresh:
                raise RuntimeError(
                    "无法进入全新会话(新建任务点击未生效),拒绝投递——防止串进旧会话")

        # 0.42) 新会话就绪等待(v1.1.2):编辑器出现才算就绪(固定 sleep 会撞上
        # 渲染空窗,实测 01:18:52 模型选择器未找到即此因)。
        ready = False
        for _ in range(10):
            rv = await ev("!![...document.querySelectorAll('div[contenteditable=\"true\"]')]"
                          ".filter(e => e.offsetParent !== null).length")
            if rv is True:
                ready = True
                break
            await asyncio.sleep(1)
        if not ready:
            _dbg("new-task editor not ready after 10s (proceeding anyway)")

        # 0.44) 模型选择器就绪等待(2026-12-19 冷启动实测): 新任务编辑器先渲染、
        # 模型芯片晚 1-3 秒出现; 冷启动首单若立刻 select_model 会报
        # 「未找到模型选择器」。等 aria-label=Select model/选择模型 出现再切。
        if model_pref:
            sel_ready = False
            for _ in range(12):
                try:
                    sel_ready = bool(await ev("""
                      [...document.querySelectorAll('button')].some(b =>
                        b.offsetParent !== null &&
                        ((b.getAttribute('aria-label') || '').startsWith('Select model') ||
                         (b.getAttribute('aria-label') || '').startsWith('选择模型')))
                    """))
                except Exception:
                    sel_ready = False
                if sel_ready:
                    break
                await asyncio.sleep(0.8)
            if not sel_ready:
                _dbg("model selector not ready after 9.6s, trying anyway")

        # 0.45) 同会话内切模型(必须在新建任务之后:新任务会把模型重置回默认档)。
        if model_pref:
            try:
                await _select_model_inline(call, ev, model_pref)
            except Exception as sel_err:
                # 用户显式点名模型时必须失败, 不能静默用旧模型发出去
                if strict_model:
                    raise RuntimeError(
                        "WorkBuddy 模型没切过去(%s), 已拒绝投递: %s"
                        % (model_pref, str(sel_err)[:120]))
                _dbg("model select FAILED (keep current): %s" % str(sel_err)[:100])

        # 0.5) 快照:发送前的全部回复体,poll 只认不在快照里的新回复。
        # 首读可能撞上渲染器刚唤醒的空窗(evaluate 返回 None)→ 重试三次。
        # follow_up(v1.1.0):改用**页面尾部文本基线**——WB 对话 UI 会把旧消息
        # 虚拟化(markdown 容器只剩旧回复、新回复不在容器里,实测 fu4),
        # 容器查询不可靠;body.innerText 尾部增量实证可靠(诊断 trace)。
        if follow_up:
            snapshot = None
            for _ in range(4):
                # 聊天列域基线(与 _poll_tail_async 同域,body 基线会混入侧栏预览)
                snapshot = await ev(_CHAT_TAIL_JS)
                if snapshot:
                    break
                await asyncio.sleep(2)
            snapshot = str(snapshot or "")
        else:
            snapshot = None
            for _ in range(4):
                snapshot = await ev(_reply_query())
                if isinstance(snapshot, list) and snapshot:
                    break
                await asyncio.sleep(2)
            if not isinstance(snapshot, list):
                snapshot = []

        # 0.6) 防重复投递:重试路径里消息可能已发过(对话里已有同文本气泡),
        #      此时直接复用,不再输入/点击(否则 WB 会把同一任务执行两遍)。
        # 2026-12-18 实机修正: follow_up 禁重试,且跟进文本常是上一轮消息的
        # 子串(如「刚才的答案…」出现在「继续之前的任务:刚才的答案…」里),
        # 按整页包含判断会误跳过真实跟进 → 只有首次投递才做去重。
        if not follow_up:
            marker_json = json.dumps(text.strip()[:24])
            already = await ev("""
                (() => {
                  const m = __SENT__;
                  return [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
                    .some(e => (e.innerText || '').includes(m)) ? 'yes' : 'no';
                })()
            """.replace("__SENT__", marker_json))
            if already == "yes":
                _dbg("dedup: 任务已在对话中,跳过投递")
                return snapshot

        # 1) 聚焦可见编辑器
        pick = await ev("""
            (() => {
              const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
                .filter(e => e.offsetParent !== null);
              eds.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
              window.__xzbTarget = eds[0] || null;
              if (window.__xzbTarget) window.__xzbTarget.focus();
              return window.__xzbTarget ? 'ok' : 'none';
            })()
        """)
        if pick != "ok":
            # 用户可能在逛 WB 的市场/设置等视图:自动点「新建任务」回聊天视图再找一次
            _dbg("editor not found, navigating back via 新建任务")
            nav = await ev("""
                (() => {
                  const hit = [...document.querySelectorAll('button, a, [role=button], [title], span')]
                    .filter(e => e.offsetParent !== null)
                    .find(e => {
                      const s = ((e.textContent || '') + ' ' + (e.title || '')).trim();
                      return s === '新建任务' || s === '新对话' || s === '新建对话'
                          || s === '新的任务' || s === '新任务'
                          || s === 'New Task' || s === 'New task' || s === 'New chat';
                    });
                  if (!hit) return 'no-btn';
                  hit.click();
                  return 'clicked';
                })()
            """)
            await asyncio.sleep(1.5)
            if nav != "clicked":
                raise RuntimeError("未找到 WorkBuddy 输入框,且侧栏无「新建任务」入口")
            pick = await ev("""
                (() => {
                  const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
                    .filter(e => e.offsetParent !== null);
                  eds.sort((a, b) => b.getBoundingClientRect().top - a.getBoundingClientRect().top);
                  window.__xzbTarget = eds[0] || null;
                  if (window.__xzbTarget) window.__xzbTarget.focus();
                  return window.__xzbTarget ? 'ok' : 'none';
                })()
            """)
            if pick != "ok":
                raise RuntimeError("回聊天视图后仍未找到输入框")

        # 2) 键盘管线:Ctrl+A 全选 → 输入覆盖(富文本框架安全路径)
        #    有附件 chip 时不能 Ctrl+A：会把 chip 一起选中并被文本覆盖。
        if preserve_attachments:
            await call("Input.insertText", {"text": text})
        else:
            await call("Input.dispatchKeyEvent",
                       {"type": "keyDown", "modifiers": 2, "key": "a", "code": "KeyA",
                        "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65})
            await call("Input.dispatchKeyEvent",
                       {"type": "keyUp", "modifiers": 2, "key": "a", "code": "KeyA",
                        "windowsVirtualKeyCode": 65, "nativeVirtualKeyCode": 65})
            await call("Input.insertText", {"text": text})
        await asyncio.sleep(0.4)

        # 2026-12-19 实机: WorkBuddy 旧会话切回后，用户气泡 DOM 可能把长文本
        # 拆成多个 span/p，按「单个叶子节点包含 marker」检查会假阴性，导致
        # 实际已发送却报“发送未生效”并反复重试。增加“插入前在编辑器、发送后
        # 编辑器已清空”的确定性旁证，同时用首行做 marker 避开换行/空白差异。
        marker = next((ln.strip() for ln in text.splitlines() if ln.strip()),
                      text.strip())[:24]
        marker_json = json.dumps(marker)
        bubble_js = ("""
            (() => {
              const m = __SENT__;
              const hit = [...document.querySelectorAll('div,span,p')]
                .some(d => d.children.length === 0
                       && d.textContent.includes(m)
                       && d.closest('[class*="message"], [class*="turn"]'));
              return hit ? 'ok' : 'none';
            })()
        """).replace("__SENT__", marker_json)
        editor_js = ("""
            (() => {
              const m = __SENT__;
              return [...document.querySelectorAll('div[contenteditable="true"]')]
                .filter(e => e.offsetParent !== null)
                .some(e => (e.innerText || '').includes(m));
            })()
        """).replace("__SENT__", marker_json)
        in_editor = bool(await ev(editor_js))

        # 3) 点「发送」按钮
        pt = await ev("""
            (() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => (x.getAttribute('aria-label') === '发送'
                            || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                           && x.offsetParent !== null);
              if (!b) return null;
              const r = b.getBoundingClientRect();
              return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
            })()
        """)
        if not pt:
            raise RuntimeError("未找到发送按钮")
        p = json.loads(pt)
        await call("Input.dispatchMouseEvent",
                   {"type": "mousePressed", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})
        await call("Input.dispatchMouseEvent",
                   {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                    "button": "left", "clickCount": 1})

        # 4) 发送生效自检:1.5 秒后页面上必须出现含任务文本的消息气泡，
        #    或发送前确实在编辑器里的文本已被清空（发送成功旁证）。
        #    (受限账号/按钮禁用/焦点丢失/悬浮提示遮挡时点击无效果,早失败好过让用户干等超时)
        await asyncio.sleep(1.5)

        async def check_sent():
            if await ev(bubble_js) == "ok":
                return "ok"
            if in_editor and not await ev(editor_js):
                return "ok"
            return "none"

        sent = await check_sent()
        if sent != "ok":
            _dbg("send check failed at stage-1, escalating")
            # 4.5) 三级递进重发(前一级自检失败才走下一级,不会重复发送):
            #   ① 回车键(编辑器已聚焦,WB 明示 Enter 发送 —— 人类主路径,无坐标依赖);
            #   ② 重新取按钮坐标再点(界面可能已布局完成,悬浮提示已消失);
            #   ③ 按钮 .click()(确定性最高,覆盖一切坐标被遮挡的场景)。
            #   编辑器文本全程保留,任何一级成功即出现气泡 → 自检过 → 停。
            await call("Input.dispatchKeyEvent",
                       {"type": "keyDown", "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
            await call("Input.dispatchKeyEvent",
                       {"type": "keyUp", "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
            await asyncio.sleep(1.5)
            sent = await check_sent()
        if sent != "ok":
            pt2 = await ev("""
                (() => {
                  const b = [...document.querySelectorAll('button')]
                    .find(x => (x.getAttribute('aria-label') === '发送'
                                || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                               && x.offsetParent !== null);
                  if (!b) return null;
                  const r = b.getBoundingClientRect();
                  return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
                })()
            """)
            if pt2:
                p2 = json.loads(pt2)
                await call("Input.dispatchMouseEvent",
                           {"type": "mousePressed", "x": p2["x"], "y": p2["y"],
                            "button": "left", "clickCount": 1})
                await call("Input.dispatchMouseEvent",
                           {"type": "mouseReleased", "x": p2["x"], "y": p2["y"],
                            "button": "left", "clickCount": 1})
            await asyncio.sleep(1.5)
            sent = await check_sent()
        if sent != "ok":
            js_click = await ev("""
                (() => {
                  const b = [...document.querySelectorAll('button')]
                    .find(x => (x.getAttribute('aria-label') === '发送'
                                || (x.getAttribute('aria-label') || '').toLowerCase() === 'send')
                               && x.offsetParent !== null);
                  if (!b) return 'none';
                  b.click();
                  return 'ok';
                })()
            """)
            await asyncio.sleep(1.5)
            sent = await check_sent()
        if sent != "ok":
            raise RuntimeError("发送未生效(回车/坐标点击/按钮点击三级均无效,账号受限或界面拦截)")
        return snapshot


def _wb_turn_snapshot(val: str, working: bool, *, waiting: bool = False,
                      error: str = "", aborted: bool = False) -> dict:
    """WorkBuddy 观测 -> TurnJudge 快照（B3-01 T3）。

    候选正文可能是任意正常答案，调用方关闭候选失败标记检查；错误/等待只由
    结构化字段进入判定，避免把答案里的 "insufficient" 等词误判为失败。
    """
    return {
        "streaming": bool(working),
        "waiting": bool(waiting),
        "error": str(error or ""),
        "final": "",
        "candidate_text": str(val or ""),
        "aborted": bool(aborted),
        "timed_out": False,
    }


async def _poll_reply_async(sent_marker: str, timeout: float,
                            snapshot: list | None = None,
                            require_marker: bool = False,
                            prompt_text: str = "") -> str:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0
        deadline = time.time() + timeout
        marker_json = json.dumps(sent_marker)
        # 排除:任务原文行(用户气泡)+ 发送前快照内的旧回复
        expr = _reply_query(marker_json, json.dumps(snapshot or []))
        marker_check_js = (
            "(() => document.body.innerText.includes(" + marker_json + "))()"
        )
        # beta.5 地基：只读 JSONL 会话事件旁路观测（E2 级证据），DOM 降级为 E4 兜底。
        # 仅当显式传入完整 prompt_text 且模块开启时启用；单测/禁用时不影响原行为。
        obs = None
        last_jo: dict = {}
        obs_last_tick = 0.0
        if JSONL_OBSERVER_ENABLED and prompt_text and not os.environ.get("BOTCABIN_OFFLINE_TEST"):
            try:
                import pathlib as _pl
                import turn_observer as _to
                root_arg = _pl.Path(JSONL_ROOT_DIR) if JSONL_ROOT_DIR else None
                obs = _to.JsonlTurnObserver(
                    prompt_text, root_dir=root_arg,
                    started_ts_ms=int((time.time() - 2) * 1000))
            except Exception:
                obs = None
        _dbg("jsonl observer active=%s" % bool(obs))
        marker_seen_once = False
        prev = ""   # 上一次候选(稳定性判定:连续两次一致才采纳)
        stable_since = 0.0  # 候选文本连续一致的起点
        card_prev, card_since = "", 0.0
        judge = result_judge.TurnJudge(waiting_threshold=1, stable_threshold=1,
                                       check_candidate_markers=False)
        while time.time() < deadline:
            if _STOP_REQUEST.is_set():
                jr = judge.observe(_wb_turn_snapshot(prev, False, aborted=True))
                if jr.get("status") == "stopped":
                    raise RuntimeError("用户已停止当前回合")
            # 2026-12-20 免焦点复查: 旧实现每 6 轮(~30s)调用 Page.bringToFront
            # 以“唤醒渲染”; 但新任务路径同样由 _cdp_call 自动开启 focus emulation,
            # 后台页面可见性已由 CDP 维持, 该调用只会在任务运行期间抢/激活窗口。
            eid += 1
            r = await _cdp_call(ws, eid, "Runtime.evaluate", {
                "expression": expr, "returnByValue": True})
            val = (r.get("result") or {}).get("value") or ""

            if require_marker:
                eid += 1
                rm = await _cdp_call(ws, eid, "Runtime.evaluate", {
                    "expression": marker_check_js, "returnByValue": True})
                has_marker = bool((rm.get("result") or {}).get("value"))
                if has_marker:
                    marker_seen_once = True
                elif not marker_seen_once:
                    # 当前视图不是本轮任务会话（例如还停在旧会话或新卡片未进侧栏）：
                    # 绝不采旧会话回复冒充本任务完成，继续等正确会话可见。
                    prev = ""
                    stable_since = 0.0
                    await asyncio.sleep(3)
                    continue

            # 2026-12-18 实机: WorkBuddy 的 AskUserQuestion 选项卡是浮层,
            # 不会作为 markdown 回复出现；旧实现一直等到 900s 超时。
            # 稳定看到选项卡就把它作为本轮回复交给上层 fork 策略处置。
            card = ""
            try:
                eid += 1
                rc = await _cdp_call(ws, eid, "Runtime.evaluate", {
                    "expression": _FLOATING_CARD_JS, "returnByValue": True})
                card = str((rc.get("result") or {}).get("value") or "").strip()
            except Exception:
                card = ""
            if card and agent_fork.detect(card).get("state") in (
                    "asking_choice", "asking_confirmation",
                    "asking_clarification"):
                if card == card_prev and time.time() - card_since >= 2:
                    jr = judge.observe(_wb_turn_snapshot("", False, waiting=True))
                    if jr.get("status") == "waiting_user":
                        _dbg("poll: floating card detected (%d chars)" % len(card))
                        return card
                if card != card_prev:
                    card_prev, card_since = card, time.time()
            else:
                card_prev = ""

            # 工作中检测(v1.1.2):代理还在跑(停止按钮/加载指示在)时,
            # 即使文本两次一致也只是中途叙述停顿,不算结论 —— 继续等。
            working = False
            eid += 1
            r2 = await _cdp_call(ws, eid, "Runtime.evaluate", {
                "expression": _WORKING_JS, "returnByValue": True})
            try:
                wj = json.loads((r2.get("result") or {}).get("value") or "{}")
                working = bool(wj.get("stop") or wj.get("loading"))
            except Exception:
                working = False

            # JSONL 旁路证据每 2 秒读一次（只读本地文件，0 token）。
            # 高等级终态（E2 stopReason=end_turn / cancelled）一旦落定立即裁决返回；
            # 若 JSONL 显示仍有未核销工具在跑，否决 DOM 文本稳定的猜测。
            if obs is not None and time.time() - obs_last_tick >= 2.0:
                obs_last_tick = time.time()
                try:
                    last_jo = obs.poll()
                except Exception:
                    last_jo = {}
                j_status = last_jo.get("status")
                if j_status == "done" and last_jo.get("text"):
                    _dbg("poll: JSONL E2 terminal done (%d chars, session=%s)" % (
                        len(last_jo["text"]), (last_jo.get("session_id") or "")[:8]))
                    global _LAST_TURN_EVIDENCE
                    _LAST_TURN_EVIDENCE = {
                        "evidence": last_jo.get("evidence") or "E2_session_jsonl_terminal",
                        "confidence": last_jo.get("confidence") or "high",
                        "stop_reason": last_jo.get("stop_reason") or "end_turn",
                        "session_id": last_jo.get("session_id") or "",
                    }
                    return last_jo["text"]
                if j_status == "cancelled":
                    _dbg("poll: JSONL terminal cancelled -> raise stopped")
                    raise RuntimeError("用户已停止当前回合")

            # 快照外的候选(即本任务新回复):文本需连续稳定(默认 2 次),
            # 且代理不在工作中,才采纳;否则继续等真结论。
            candidate_ok = bool(val and not _is_transient_reply(val))
            # JSONL 证明仍有工具未跑完，或刚发生过文件事件尚未静止：DOM 再稳也不提前收
            if obs is not None and last_jo.get("status") == "running" \
                    and int(last_jo.get("pending_tools") or 0) > 0:
                working = True
            jr = judge.observe(_wb_turn_snapshot(
                val if candidate_ok else "", working))
            if candidate_ok:
                if val == prev and not working:
                    # 2026-12-18 实机: 复杂 skill 任务完成标志与最终文案/文件落盘
                    # 有 2-3 秒错位（done 时回复还停在“将 HTML 转换为 DOCX”，
                    # 3 秒后才补上 DOCX-DONE 并落盘）；完成后再宽限读一次。
                    if jr.get("status") != "done":
                        await asyncio.sleep(5)
                        continue
                    await asyncio.sleep(3.5)
                    eid += 1
                    try:
                        r3 = await _cdp_call(ws, eid, "Runtime.evaluate", {
                            "expression": expr, "returnByValue": True})
                        val2 = (r3.get("result") or {}).get("value") or ""
                        if val2 and not _is_transient_reply(val2) \
                                and len(val2) >= len(val):
                            val = val2
                    except Exception:
                        pass
                    return val
                if val == prev:
                    if not stable_since:
                        stable_since = time.time()
                    # 2026-12-29 根因修复: 代理仍在工作(working=True)时即使文本稳定
                    # 超过 90s 也绝不返回中间叙述(旧逻辑导致任务在「我先探索…」就被
                    # 标成 done)。继续轮询到 working=False 或超时; 超时走下方
                    # PartialTimeout/uncertain, 由任务层如实标记待确认, 不冒充完成。
                else:
                    stable_since = time.time()
                prev = val
            elif val:
                # 瞬态文案 → 重置候选
                prev = ""
                stable_since = 0.0
            # else: val 为空 = 后台标签被冻结/虚拟化,DOM 瞬时不可读(v1.1.0 实测:
            # 此前把空值当重置,稳定性永远清零,后台窗口的回复永远采不到)
            # → 保持 prev 与 stable计时,等下次唤醒(约 30s 一次 bringToFront)再读。
            await asyncio.sleep(5)
        # 超时兜底前最后查一次 JSONL：若 App 已写入 end_turn 只是前端尚未渲染，用 E2 正文。
        if obs is not None:
            try:
                last_jo = obs.poll()
                if last_jo.get("status") == "done" and last_jo.get("text"):
                    _dbg("timeout rescue via JSONL E2 terminal (%d chars)" % len(last_jo["text"]))
                    _LAST_TURN_EVIDENCE = {
                        "evidence": last_jo.get("evidence") or "E2_session_jsonl_terminal",
                        "confidence": last_jo.get("confidence") or "high",
                        "stop_reason": last_jo.get("stop_reason") or "end_turn",
                        "session_id": last_jo.get("session_id") or "",
                    }
                    return last_jo["text"]
            except Exception:
                pass
        # 超时兜底:有新鲜部分正文则进入 uncertain（由任务层确认），不再当普通成功回复。
        jr = result_judge.timeout_result(prev)
        if jr.get("status") == "uncertain" and jr.get("text"):
            raise result_judge.PartialTimeout(
                "WorkBuddy 在 %ss 内未完成，仅采集到部分正文" % int(timeout),
                partial_text=jr["text"],
                error_code=jr.get("error_code") or "TIMEOUT",
                uncertain=True)
        fresh_val = ""
        try:
            if require_marker and not marker_seen_once:
                return ""
            async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws2:
                r = await _cdp_call(ws2, 1, "Runtime.evaluate", {
                    "expression": expr, "returnByValue": True})
                val = (r.get("result") or {}).get("value") or ""
                if val and not _is_transient_reply(val):
                    fresh_val = val
        except Exception:
            pass
        if fresh_val:
            raise result_judge.PartialTimeout(
                "WorkBuddy 在 %ss 内未完成，仅采集到部分正文" % int(timeout),
                partial_text=fresh_val, error_code="TIMEOUT", uncertain=True)
    return ""



# ---------- v0.9.2:投递可靠性修复 ----------
# 窗口识别按类名枚举(标题 WorkBuddy/WorkBuddy AI 双版本兼容)·
# 挂起唤醒(Page.bringToFront)· 过渡文案过滤 · 基线排除旧回复 ·
# 发送生效自检 · 防重复投递

# ---------- v0.9.1:选择器(双语)与自检 ----------

# 关键控件的 aria-label 支持中英双语(WB 界面语言可切换)
SEL_SEND = '[aria-label="发送"], [aria-label="Send"]'
SEL_MODEL_PREFIX = 'Select model'
SEL_MODEL_PREFIX_ZH = '选择模型'

# 启动自检:五个关键操作点(缺哪个报哪个,不静默失败)
SELF_CHECK_POINTS = {
    "editor": 'div[contenteditable="true"]',
    "send_button": 'button[aria-label="发送"], button[aria-label="Send"]',
    "model_selector": '[aria-label^="Select model"], [aria-label^="选择模型"]',
    "reply_area": '[class*="markdown"], [class*="message"], [class*="turn"]',
    "permission": '[class*="permission"], [aria-label*="允许"]',
}

_CHECK_JS = """
    (() => {
      const out = {};
      for (const [k, sel] of Object.entries(__POINTS__)) {
        out[k] = [...document.querySelectorAll(sel)]
          .some(e => e.offsetParent !== null);
      }
      return out;
    })()
"""


async def _self_check_async(ws) -> dict:
    """五点自检:编辑器/发送/模型选择器/回复区/权限控件,逐点报告在位状态。"""
    eid = 0
    points_json = json.dumps(SELF_CHECK_POINTS)
    eid += 1
    r = await _cdp_call(ws, eid, "Runtime.evaluate", {
        "expression": _CHECK_JS.replace("__POINTS__", points_json),
        "returnByValue": True})
    return (r.get("result") or {}).get("value") or {}


def self_check() -> dict:
    """对外:返回 {"editor": bool, "send_button": bool, ...} 任一 False 即 UI 改版信号。"""
    ensure_wb()

    async def run():
        import websockets
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            return await _self_check_async(ws)
    return asyncio.run(run())


async def _select_model_async(name_prefix: str) -> str:
    """展开模型选择器,匹配免费/低价档选项并点击。返回所选模型名或抛错。

    选项文本随版本变化:旧版 'Hy4Free now0.00x',新版 'Hy4 限时免费 0.00x'。
    匹配顺序:① 全名前缀 → ② 含 0.00x(免费价标识,跨命名稳定) →
    ③ 去掉 Free 后缀的前缀(如 'Hy4')。"""
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True, "awaitPromise": True})
            if "exceptionDetails" in r:
                raise RuntimeError(r["exceptionDetails"]["exception"]
                                   .get("description", "")[:200])
            return r.get("result", {}).get("value")

        async def click_at(x, y):
            await call("Input.dispatchMouseEvent",
                       {"type": "mousePressed", "x": x, "y": y,
                        "button": "left", "clickCount": 1})
            await call("Input.dispatchMouseEvent",
                       {"type": "mouseReleased", "x": x, "y": y,
                        "button": "left", "clickCount": 1})

        # 展开选择器（先 ESC 清掉可能残留的模型面板，否则点击会关掉它）
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.5)
        # 展开选择器（冷启动/新会话刚渲染时芯片可能晚 1-3s 出现，等待至多 15s）
        rect = None
        for _ in range(15):
            rect = await ev("""
                (() => {
                  const b = [...document.querySelectorAll('button')]
                    .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                             || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                             && x.offsetParent !== null);
                  if (!b) return null;
                  const r = b.getBoundingClientRect();
                  return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2,
                                          cur: b.getAttribute('aria-label') });
                })()
            """)
            if rect:
                break
            await asyncio.sleep(1.0)
        if not rect:
            raise RuntimeError("未找到模型选择器")
        p = json.loads(rect)
        current = p.get("cur", "")
        if _wb_model_match(current, name_prefix):
            _dbg("model already " + current)
            return "already:" + current
        await click_at(p["x"], p["y"])
        await asyncio.sleep(2.5)

        # 枚举选项并 DOM click（坐标点击在长列表/滚动容器里不稳定）
        target_res = await call("Runtime.evaluate", {
            "expression": """
            (async () => {
              const sleep = ms => new Promise(r => setTimeout(r, ms));
              const items = [...document.querySelectorAll(
                '.cr-model-selector__item, [role="option"], [role="menuitem"], [class*="dropdown"] li, [class*="popover"] li, li')]
                .filter(e => e.offsetParent !== null && (e.textContent || '').trim());
              const NAME = __NAME__;
              const base = NAME.replace(/free$/i, '');
              const txt = e => e.textContent.trim();
              const low = s => String(s || '').toLowerCase();
              const startsCi = (t, n) => low(t).startsWith(low(n));
              // 名字后面只认结尾 / 空格后的非字母 / 数字 / 中文: 空格后接字母是别的模型
              const boundary = (t, n) => {
                const rest = t.slice(n.length);
                return !rest || (/^[\\s\\d\\u4e00-\\u9fff]/.test(rest)
                                 && !/^\\s+[A-Za-z]/.test(rest));
              };
              const byName = items.find(e => startsCi(txt(e), NAME)
                                        && boundary(txt(e), NAME));
              // 'Hy4Free' 这类免费档名: 面板里是 'Hy4 flash 限免 0.00x' —— 只认带基础名
              // 且 0.00x 的那一行; 免费行不在时宁可不选, 也绝不落到付费的同名模型
              const wantFree = /free|\\u514d\\u8d39|0[.]00/i.test(NAME);
              const byFree = (wantFree && base !== NAME)
                ? items.find(e => startsCi(txt(e), base) && /0\\.00x/.test(txt(e)))
                : null;
              const byBase = (base !== NAME && !wantFree)
                ? items.find(e => startsCi(txt(e), base) && boundary(txt(e), base))
                : null;
              const hit = byName || byFree || byBase;
              if (!hit) return null;
              hit.click();
              await sleep(1200);
              const b = [...document.querySelectorAll('button')]
                .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                         || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                         && x.offsetParent !== null);
              return JSON.stringify({label: txt(hit).slice(0, 40),
                                     after: b ? (b.getAttribute('aria-label') || '') : ''});
            })()
            """.replace("__NAME__", json.dumps(name_prefix)),
            "returnByValue": True, "awaitPromise": True})
        target = (target_res.get("result") or {}).get("value")
        if not target:
            raise RuntimeError(f"模型下拉里没有匹配 {name_prefix} 的选项")
        p2 = json.loads(target)
        # 关掉面板后再回读，避免面板展开时 aria-label 仍是旧值
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.6)
        # 回读 aria-label，避免“点了但没切”
        chk = await ev("""
            (() => {
              const b = [...document.querySelectorAll('button')]
                .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                         || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                         && x.offsetParent !== null);
              return b ? (b.getAttribute('aria-label') || '') : '';
            })()
        """)
        if not _wb_model_match(str(chk or ""), name_prefix):
            raise RuntimeError("模型切换未生效(芯片仍为 %s)" % (chk or "未知"))
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27})
        _dbg("model selected: " + p2["label"])
        # 上面已用芯片 aria-label 回读校验过(不符直接抛错), 所以这里是 verified
        return "verified:" + p2["label"]


def select_model(name_prefix: str) -> str:
    """对外:自动选择模型档(如 'Hy4Free'、'Deepseek')。同步入口。"""
    # WorkBuddy 面板里是 MiniMax-M4（无空格）；用户口语常写 MiniMax M4。
    name_prefix = str(name_prefix or "").replace("MiniMax M4", "MiniMax-M4")
    if not cdp_alive(timeout=2.0):
        ensure_wb()
    return asyncio.run(_select_model_async(name_prefix))


def select_effort(effort: str = "medium") -> str:
    """WorkBuddy 三档是**模型档位**，不是独立推理强度。

    选“极致1.00x”会把当前具体模型（如 MiniMax-M4）切走；目前 UI 没有
    “M4 + 最高思考”这种组合。此函数仅用于选择自动档位。
    """
    tiers = {
        "low": ("快速0.15x", "Fast 0.15x", "Fast"),
        "medium": ("均衡0.50x", "Balanced 0.50x", "Balanced"),
        "high": ("极致1.00x", "Ultra 1.00x", "Ultra"),
        "ultra": ("极致1.00x", "Ultra 1.00x", "Ultra"),
        "max": ("极致1.00x", "Ultra 1.00x", "Ultra"),
    }
    cands = tiers.get((effort or "").lower())
    if not cands:
        raise RuntimeError("不支持的 WorkBuddy 推理档: %s" % effort)
    last = None
    for tier in cands:
        try:
            return select_model(tier)
        except Exception as e:
            last = e
    raise last


# =====================================================================
# 产品档位: 上下文档位 / 思考强度 (2026-12-13 实读并实现)
#
# 入口在**模型选择器的信息卡**上(官方文档《模型配置》写的也是这里):
#   点模型芯片 → 悬浮模型行 → 信息卡 →「上下文窗口 ›」「思考强度 ›」两个子菜单
# 另有输入框的「上下文用量圆环」→ 面板底部「上下文长度」单选(也能切, 这里不做,
# 因为要有消息的会话才有圆环, 信息卡在空白新任务里也能用)。
#
# 产品行为(官方文档): 档位只对当前任务生效, 换模型/新建任务恢复该模型默认档;
# 档位越高单轮积分消耗越大。所以「切高档」要显式指定, 绝不自动升档。
# =====================================================================
_WB_DOM = ("const d=document; const vis=e=>!!e.offsetParent;"
           "const norm=s=>(s||'').replace(/\\s+/g,' ').trim();"
           "const low=s=>norm(s).replace(/[-\\s]/g,'').toLowerCase();")

# 行定位 + 只滚面板自己的列表容器(scrollIntoView 会把整页一起滚, 面板跟着漂)
_WB_ROW_JS = ("(() => {" + _WB_DOM + """
  const T = %s;
  const c = [...d.querySelectorAll('.cr-model-selector__item')]
    .filter(e => vis(e) && low(e.innerText).startsWith(T))
    .sort((a, b) => norm(a.innerText).length - norm(b.innerText).length);
  if (!c.length) return '"none"';
  const it = c[0];
  let box = it.parentElement;
  while (box && box !== d.body) {
    const cs = getComputedStyle(box);
    if (/(auto|scroll)/.test(cs.overflowY) && box.scrollHeight > box.clientHeight + 4) break;
    box = box.parentElement;
  }
  if (box && box !== d.body) {
    const br = box.getBoundingClientRect(), r = it.getBoundingClientRect();
    if (r.top < br.top + 24 || r.bottom > br.bottom - 24) {
      box.scrollTop += (r.top + r.height / 2) - (br.top + br.height / 2);
    }
  }
  const r = it.getBoundingClientRect();
  return JSON.stringify({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
                         text: norm(it.innerText)});
})()""")

# 信息卡上的两个入口(思考强度 / 上下文窗口): 文案 + 当前值 + 坐标
_WB_CARD_JS = ("(() => {" + _WB_DOM + """
  const card = [...d.querySelectorAll('.cr-model-selector__sub-menu')].filter(vis)[0];
  if (!card) return 'null';
  return JSON.stringify([...card.querySelectorAll('.cr-model-selector__sub-menu-action')]
    .filter(vis).map(e => {
      const r = e.getBoundingClientRect();
      return {label: norm((e.querySelector('.cr-model-selector__sub-menu-action-label') || {}).innerText),
              value: norm((e.querySelector('.cr-model-selector__sub-menu-action-value') || {}).innerText),
              x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};}));
})()""")

# 二级菜单: 标题 + 各档(带 active 标记) + 坐标(供点选)
_WB_SUB_JS = ("(() => {" + _WB_DOM + """
  return JSON.stringify([...d.querySelectorAll('.cr-model-selector__sub-panel')].filter(vis).map(p => ({
    header: norm((p.querySelector('.cr-model-selector__sub-panel-section-label') || {}).innerText),
    items: [...p.querySelectorAll('.cr-model-selector__sub-panel-item')].filter(vis).map(e => {
      const r = e.getBoundingClientRect();
      const cs = getComputedStyle(e);
      return {t: norm(e.innerText), active: /--active/.test(String(e.className)),
              disabled: /disabled/.test(String(e.className)) || cs.pointerEvents === 'none',
              x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2)};})})));
})()""")

_WB_PANEL_OPEN_JS = ("(() => JSON.stringify([...document.querySelectorAll("
                     "'.cr-model-selector__item')].filter(e => e.offsetParent).length))()")

# hover 用 **JS 派发 pointerover** 代替真实鼠标: WorkBuddy 的行监听的是 pointer 事件,
# 合成事件 0.2s 内就能把信息卡打出来; 而 CDP 鼠标事件在窗口不在前台时被节流到
# ~5s/个(2026-12-13 实测), 一次切档要 15~60s。合成事件把整条链压到 3s。
# 真实鼠标仍保留作回退(万一产品改版不认合成事件)。
_WB_POINTER_JS = ("(() => {" + _WB_DOM + r"""
  const T = %s;
  const it = [...d.querySelectorAll('.cr-model-selector__item')]
    .filter(e => vis(e) && low(e.innerText).startsWith(T))
    .sort((a, b) => norm(a.innerText).length - norm(b.innerText).length)[0];
  if (!it) return '"none"';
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
})()""")

# 展开信息卡上的某个入口(同样是 pointerover)
_WB_OPEN_ENTRY_JS = ("(() => {" + _WB_DOM + r"""
  const want = %s;
  const card = [...d.querySelectorAll('.cr-model-selector__sub-menu')].filter(vis)[0];
  if (!card) return '"no-card"';
  const a = [...card.querySelectorAll('.cr-model-selector__sub-menu-action')].filter(vis)
    .find(e => norm(e.innerText).startsWith(want));
  if (!a) return '"no-entry"';
  const r = a.getBoundingClientRect();
  const mk = () => new d.defaultView.PointerEvent('pointerover',
    {bubbles: true, cancelable: true, view: d.defaultView,
     clientX: Math.round(r.x + r.width / 2), clientY: Math.round(r.y + r.height / 2),
     pointerType: 'mouse', pointerId: 1, isPrimary: true});
  a.dispatchEvent(mk());
  let p = a.parentElement;
  for (let i = 0; i < 3 && p; i++, p = p.parentElement) p.dispatchEvent(mk());
  return '"ok"';
})()""")

# 点二级菜单里的某一档: DOM click + 完整指针序列(React 有的组件监听 mousedown 而不是 click)
_WB_CLICK_ITEM_JS = ("(() => {" + _WB_DOM + r"""
  const want = %s;
  for (const p of [...d.querySelectorAll('.cr-model-selector__sub-panel')].filter(vis)) {
    const it = [...p.querySelectorAll('.cr-model-selector__sub-panel-item')].filter(vis)
      .find(e => norm(e.innerText) === want);
    if (!it) continue;
    const r = it.getBoundingClientRect();
    const xy = {clientX: Math.round(r.x + r.width / 2), clientY: Math.round(r.y + r.height / 2)};
    for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
      const isP = /^pointer/.test(t);
      const C = isP ? d.defaultView.PointerEvent : d.defaultView.MouseEvent;
      it.dispatchEvent(new C(t, Object.assign({bubbles: true, cancelable: true,
        view: d.defaultView, button: 0, buttons: isP ? 1 : 0}, xy,
        isP ? {pointerType: 'mouse', pointerId: 1, isPrimary: true} : {})));
    }
    return JSON.stringify({clicked: want});
  }
  return '"not-found"';
})()""")

# 模型芯片(触发器): 与 _select_model_async 里同一套选择器
_WB_CHIP_JS = """
    (() => {
      const b = [...document.querySelectorAll('button')]
        .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                 || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                 && x.offsetParent !== null);
      if (!b) return null;
      const r = b.getBoundingClientRect();
      return JSON.stringify({x: Math.round(r.x + r.width / 2),
                             y: Math.round(r.y + r.height / 2),
                             text: b.getAttribute('aria-label') || ''});
    })()
"""

_WB_KIND_LABEL = {
    "context": ("上下文窗口", "Context Window", "Context window", "Context length"),
    "thinking": ("思考强度", "Reasoning effort", "Thinking effort",
                 "Thinking intensity"),
}
_WB_LEVEL_ALIASES = {
    "低": "Low", "中": "Medium", "高": "High", "超高": "X-High",
    "极致": "Max", "标准": "Standard",
}


async def _wb_esc(call, times: int = 1) -> None:
    for _ in range(times):
        for typ in ("keyDown", "keyUp"):
            await call("Input.dispatchKeyEvent",
                       {"type": typ, "key": "Escape", "code": "Escape",
                        "windowsVirtualKeyCode": 27})
        await asyncio.sleep(0.35)


async def _wb_move(call, x, y) -> None:
    await call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})


async def _wb_click(call, x, y) -> None:
    for typ in ("mousePressed", "mouseReleased"):
        await call("Input.dispatchMouseEvent",
                   {"type": typ, "x": x, "y": y, "button": "left", "clickCount": 1})


async def _wb_panel_open(call, ev, chip_name: str = "") -> dict:
    """确保模型面板开着。返回芯片 {text, x, y}。

    上一次操作可能把面板留在展开状态: 先数一次行, 有行就直接用, 没行**立刻**点芯片
    再轮询(先空等再点会白花十几秒 —— 2026-12-13 实测)。
    """
    await _wb_esc(call, 2)
    chip = json.loads(await ev(_WB_CHIP_JS) or "null")
    if not chip:
        raise RuntimeError("未找到模型选择器芯片")
    if json.loads(await ev(_WB_PANEL_OPEN_JS) or "0"):
        return chip
    dom_click = """
        (() => {
          const b = [...document.querySelectorAll('button')]
            .find(x => ((x.getAttribute('aria-label') || '').startsWith('Select model')
                     || (x.getAttribute('aria-label') || '').startsWith('选择模型'))
                     && x.offsetParent !== null);
          if (!b) return 'none';
          b.click();
          return 'ok';
        })()
    """
    for attempt in range(3):
        # 已经打开就别再点（避免第二次点击把刚开的面板又关掉）
        if json.loads(await ev(_WB_PANEL_OPEN_JS) or "0"):
            return chip
        # 后台/被遮挡时 CDP 鼠标可能被节流或点不开；先 DOM click（实测稳定），
        # 再回退 CDP 可信鼠标（2026-12-22 B3-04 实机）。
        if attempt in (0, 1):
            await ev(dom_click)
        else:
            await _wb_click(call, chip["x"], chip["y"])
        for _ in range(20):
            await asyncio.sleep(0.4)
            if json.loads(await ev(_WB_PANEL_OPEN_JS) or "0"):
                return chip
        _dbg("打开模型面板 第%d次" % (attempt + 1))
    raise RuntimeError("模型面板打不开(点了 3 次芯片)")


async def _wb_hover_card(call, ev, key: str, timeout: float = 12.0) -> tuple:
    """行滚到位 → JS pointerover 派发 → 等信息卡。返回 (行坐标, 卡片入口列表)。

    先用合成 pointerover(0.2s 级); 拿不到再把真实鼠标当回退(窗口不在前台时慢)。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        rc = json.loads(await ev(_WB_POINTER_JS % json.dumps(key)) or '"none"')
        if not isinstance(rc, dict):
            await asyncio.sleep(0.4)
            continue
        for _ in range(10):
            await asyncio.sleep(0.15)
            card = json.loads(await ev(_WB_CARD_JS) or "null")
            if card:
                return rc, card
        break
    # 回退: 真实鼠标(移开 → 回来 → 停住)
    deadline = time.time() + timeout
    while time.time() < deadline:
        await _wb_move(call, 5, 5)
        rc = json.loads(await ev(_WB_ROW_JS % json.dumps(key)) or '"none"')
        if rc == "none":
            await asyncio.sleep(0.4)
            continue
        await _wb_move(call, rc["x"], rc["y"])
        t0 = time.time()
        while time.time() - t0 < 8.0:
            card = json.loads(await ev(_WB_CARD_JS) or "null")
            if card:
                return rc, card
            await asyncio.sleep(0.6)
    return None, None


async def _wb_hover_entry(call, ev, entry: dict, timeout: float = 10.0) -> list | None:
    """展开信息卡上的某个入口(JS pointerover 优先, 真实鼠标回退)。"""
    label = entry["label"]
    for _ in range(2):
        r = await ev(_WB_OPEN_ENTRY_JS % json.dumps(label))
        if r != '"ok"':
            break
        for _ in range(10):
            await asyncio.sleep(0.15)
            for p in json.loads(await ev(_WB_SUB_JS) or "[]"):
                if p.get("header") == label:
                    return p
    await _wb_move(call, entry["x"], entry["y"])
    deadline = time.time() + timeout
    while time.time() < deadline:
        await asyncio.sleep(0.6)
        for p in json.loads(await ev(_WB_SUB_JS) or "[]"):
            if p.get("header") == label:
                return p
    return None


async def _product_op_async(model: str | None, kind: str | None, target: str | None,
                            timeout: float = 45.0) -> dict:
    """读/切产品档位。

    model   模型名(归一化前缀); None = 芯片上当前那个模型
    kind    "context" | "thinking" | None(只读时两栏都读)
    target  要切到的档位标签; None = 只读
    返回 {"model":..., "chip":..., "context": {...}, "thinking": {...}, "changed": ...}
    """
    import websockets

    if not cdp_alive(timeout=2.0):
        ensure_wb()
    url = await _page()
    async with websockets.connect(url, open_timeout=10, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            return await _cdp_call(ws, eid[0], method, params)

        async def ev(js):
            r = await call("Runtime.evaluate", {"expression": js, "returnByValue": True})
            if "exceptionDetails" in r:
                desc = (r["exceptionDetails"].get("exception") or {}).get("description", "")
                raise RuntimeError("JS 异常: %s" % desc[:160])
            return (r.get("result") or {}).get("value")

        # 面板开着却 hover 不出卡片时, ESC 可能关不掉(实测收尾行数仍 19):
        # 所以「开面板 + 拿卡片」当成一个整体重试, 拿不到就强制关面板再来。
        chip = await _wb_panel_open(call, ev)
        chip_text = str(chip.get("text") or "")
        name = model or re.sub(r"^(Select model|选择模型)\s*[:：]\s*", "", chip_text).strip()
        if not name:
            raise RuntimeError("读不到当前模型名(芯片文案=%r)" % chip_text)
        key = re.sub(r"[-\s]", "", name).lower()

        rc, card = None, None
        for _round in range(3):
            rc, card = await _wb_hover_card(call, ev, key, timeout=20.0)
            if card:
                break
            _dbg("%s 的信息卡没出来, 第%d次重开面板" % (name, _round + 1))
            await _wb_esc(call, 3)
            if json.loads(await ev(_WB_PANEL_OPEN_JS) or "0"):
                await _wb_click(call, chip["x"], chip["y"])   # 还开着就点芯片关掉
                await asyncio.sleep(1.0)
            chip = await _wb_panel_open(call, ev)
        if not card:
            await _wb_esc(call, 3)
            raise RuntimeError("%s 的信息卡没出来(鼠标在行上停不住或面板被遮挡)" % name)

        out: dict = {"model": name, "chip": chip_text, "actions": card}
        kinds = [kind] if kind else ["context", "thinking"]
        changed = None

        def _find_entry(entries, k):
            labels = _WB_KIND_LABEL[k]
            for cand in labels:
                e = next((a for a in entries
                          if a.get("label") == cand
                          or str(a.get("label") or "").startswith(cand)), None)
                if e:
                    return e
            return None

        for k in kinds:
            label_spec = _WB_KIND_LABEL[k]
            entry = _find_entry(card, k)
            label = entry["label"] if entry else label_spec[0]
            if not entry:
                out[k] = {"supported": False,
                          "reason": "该模型的信息卡上没有「%s」入口" % label}
                continue
            # 换入口前先确认卡片还在(卡片会自己收起)
            card_now = json.loads(await ev(_WB_CARD_JS) or "null")
            if not card_now:
                rc, card = await _wb_hover_card(call, ev, key, timeout=15.0)
                if not card:
                    out[k] = {"err": "信息卡在切换入口前收起了"}
                    continue
                entry = _find_entry(card, k) or next(
                    (a for a in card if a["label"] == label), entry)
                label = entry["label"]
            panel = await _wb_hover_entry(call, ev, entry)
            if not panel:
                out[k] = {"err": "「%s」的二级菜单没展开" % label}
                continue
            levels = [i["t"] for i in panel["items"]]
            cur = next((i["t"] for i in panel["items"] if i["active"]), None)
            rec = {"supported": True, "levels": levels, "current": cur,
                   "target": None, "changed": False}
            if target is not None:
                want = target
                if want not in levels:
                    alt = _WB_LEVEL_ALIASES.get(target)
                    if alt and alt in levels:
                        want = alt
                if want not in levels:
                    rec["err"] = "「%s」没有 %r 这一档(可选: %s)" % (label, target, levels)
                else:
                    item = next(i for i in panel["items"] if i["t"] == want)
                    # DOM 事件切档(不走鼠标节流), 不行再回退坐标点击
                    clicked = await ev(_WB_CLICK_ITEM_JS % json.dumps(want))
                    if clicked != json.dumps({"clicked": want}):
                        await _wb_click(call, item["x"], item["y"])
                    # 回读: 重新 hover 到该入口, 看 active 是不是目标档
                    ok = False
                    for _ in range(12):
                        await asyncio.sleep(0.5)
                        card2 = json.loads(await ev(_WB_CARD_JS) or "null")
                        if not card2:
                            rc, card2 = await _wb_hover_card(call, ev, key, timeout=10.0)
                            if not card2:
                                continue
                        e2 = _find_entry(card2, k)
                        if not e2:
                            continue
                        panel2 = await _wb_hover_entry(call, ev, e2, timeout=6.0)
                        if not panel2:
                            continue
                        cur2 = next((i["t"] for i in panel2["items"] if i["active"]), None)
                        if cur2 == want:
                            ok = True
                            rec["current"] = cur2
                            rec["changed"] = True
                            rec["levels"] = [i["t"] for i in panel2["items"]]
                            break
                    rec["target"] = target
                    if not ok:
                        rec["err"] = "点了 %r 但回读没切过去" % target
                    changed = (k, target, ok, rec.get("err"))
            out[k] = rec
        await _wb_move(call, 5, 5)
        await _wb_esc(call, 3)
        if json.loads(await ev(_WB_PANEL_OPEN_JS) or "0"):
            # ESC 关不掉(焦点在二级菜单里时会这样): 点芯片收起
            await _wb_click(call, chip["x"], chip["y"])
            await asyncio.sleep(0.8)
        chip2 = json.loads(await ev(_WB_CHIP_JS) or "null")
        out["chip_after"] = (chip2 or {}).get("text")
        out["panel_closed"] = not json.loads(await ev(_WB_PANEL_OPEN_JS) or "0")
        out["_changed"] = changed
        return out


def product_params(model: str | None = None) -> dict:
    """读当前(或指定)模型的产品档位: 上下文档位 / 思考强度, 含各档与当前档。"""
    return asyncio.run(_product_op_async(model, None, None))


def select_context_tier(level: str, model: str | None = None) -> dict:
    """切到指定上下文档位(如 '600K'), 回读验证。切高档单轮更费积分。"""
    return asyncio.run(_product_op_async(model, "context", level))


def select_thinking_level(level: str, model: str | None = None) -> dict:
    """切到指定思考强度(如 '高'), 回读验证。"""
    return asyncio.run(_product_op_async(model, "thinking", level))


# ---------- FR-C05 会话柄 + FR-C11 收集域修正 ----------
# 教训(T05 实测 2026-11-28): body.innerText 尾部包含**侧栏会话预览**,跟进轮询
# 收到的是别的会话的分叉文本(184 字符"test_spec.py 不符");且 WB 完成任务后常
# 自动回 HOME,跟进注入落进 HOME 编辑器=新开会话("追加 core-done…"独立会话)。
# 两修: ① 收集/基线/忙碌检查统一用**聊天列尾部**(编辑器+最后 markdown 的公共
# 祖先,天然剔除侧栏); ② follow_up 前按标题定向激活会话+内容验证,失败如实拒发。
_CHAT_TAIL_JS = """
    (async () => {
      // 2026-12-19 实机修复: WorkBuddy 用虚拟消息列表
      // div.cr-message-list.cr-message-list--virtual-anchored。旧实现从
      // markdown 节点向上找可滚动祖先经常找不到(消息框被 portal/虚拟层包住),
      // 只读到当前已渲染的旧窗口 → 切回长会话/发送新消息后 tail 永不变化,
      // follow_up 轮询一直等到 900s 超时(实际消息与回复都在页面底部)。
      // 滚动后必须等虚拟列表挂载最新行再读, 否则同步 innerText 仍是旧窗口。
      const sleep = ms => new Promise(r => setTimeout(r, ms));
      const vis = e => e && e.offsetParent !== null;
      const isScrollable = e => {
        const cs = getComputedStyle(e);
        if (!(cs.overflowY === 'auto' || cs.overflowY === 'scroll')) return false;
        const r = e.getBoundingClientRect();
        return r.height > 100 && r.width > 200 && e.scrollHeight > e.clientHeight + 5;
      };
      const byArea = (a, b) => {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        return rb.width * rb.height - ra.width * ra.height;
      };
      const pick = () => {
        // 必须同时是 overflow auto/scroll 且真的可滚动; 仅按 class 会选中
        // cr-message-list__content(overflow visible / 高度 2639) —— scrollTop
        // 无效, 虚拟列表窗口不动, tail 永远读旧内容(S1 turn4 根因)。
        let sc = [...document.querySelectorAll(
            '[class*="message-list"], [class*="messageList"]')]
          .filter(vis)
          .filter(isScrollable)
          .sort(byArea)[0] || null;
        if (sc) return sc;
        sc = [...document.querySelectorAll('div')]
          .filter(vis)
          .filter(isScrollable)
          .sort(byArea)[0] || null;
        if (sc) return sc;
        // 空会话/极短会话尚无可滚动溢出: 取 overflow 为 auto/scroll 的消息列表
        return [...document.querySelectorAll(
            '[class*="message-list"], [class*="messageList"]')]
          .filter(vis)
          .filter(e => {
            const cs = getComputedStyle(e);
            return cs.overflowY === 'auto' || cs.overflowY === 'scroll';
          })
          .sort(byArea)[0] || null;
      };
      const sc = pick();
      if (sc) {
        // 分多次滚动+派发 scroll 事件: 后台/覆盖窗口刚恢复可见时虚拟列表
        // 的挂载可能慢一拍, 且 scrollTop 已是底部时重设不触发 scroll。
        for (let i = 0; i < 3; i++) {
          try { sc.scrollTop = sc.scrollHeight; } catch (e) {}
          try { sc.dispatchEvent(new Event('scroll')); } catch (e) {}
          await sleep(450);
        }
        return String(sc.innerText || '').slice(-1500);
      }
      const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
        .filter(e => e.offsetParent !== null);
      const ed = eds.sort((a, b) =>
        b.getBoundingClientRect().top - a.getBoundingClientRect().top)[0];
      const mds = [...document.querySelectorAll('[class*="markdown"]')]
        .filter(e => e.offsetParent !== null);
      let col = null;
      if (ed && mds.length) {
        let a = ed, guard = 0;
        while (a && guard++ < 30) {
          if (a.contains(mds[mds.length - 1])) break;
          a = a.parentElement;
        }
        col = a || null;
      }
      if (!col) col = mds[mds.length - 1] || ed || null;
      return ((col && col.innerText) || '').slice(-1500);
    })()
"""

# 活动会话标题: 会话视图取侧栏高亮项;HOME 视图取最新项(列表新→旧)。
# WB 会自动改名会话("创建 core_test.txt 文件并输出内容"),标题只在交付时
# 立即捕获,跟随期用它定向。
_ACTIVE_TITLE_JS = """
    (() => {
      const it = [...document.querySelectorAll('.conversation-item')]
        .filter(e => e.offsetParent !== null);
      if (!it.length) return '';
      const act = it.find(e =>
        /active|selected/i.test((e.className || '').toString()));
      const pick = act || it[0];
      return ((pick.innerText || '').split('\\n')[0] || '').trim();
    })()
"""


# 最后一条(最靠近输入框的)消息的结尾文本——分叉强信号判定用。
# 真分叉: 卡片"等待你的回答/选项"在最后一条消息末尾;
# 任务运行中: 新内容流在后面,旧回合的"等你下一步指令"被顶出末尾。
_LAST_MSG_FORK_JS = """
    (() => {
      const msgs = [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
        .filter(e => e.offsetParent !== null)
        .filter(e => (e.getBoundingClientRect().width || 0) > 80);
      if (!msgs.length) return '';
      const last = msgs[msgs.length - 1];
      return ((last.innerText || '') || '').slice(-300);
    })()
"""

# WB 选择卡浮动层文本(T18 实测: 卡是 questionFloating 浮层,不在聊天
# 滚动容器里——聊天列尾部永远看不到卡,守望者必须单独采集)
_FLOATING_CARD_JS = """
    (() => {
      const c = [...document.querySelectorAll('[class*="questionFloating"]')]
        .filter(e => e.offsetParent !== null)[0];
      if (c) return (c.innerText || '').slice(-600);
      // 兜底: 通用浮层卡(其他执行器形态),含问号或编号选项才认
      const cands = [...document.querySelectorAll('[class*="float"], [class*="popover"], [class*="modal"]')]
        .filter(e => e.offsetParent !== null)
        .filter(e => /追问|选项|请回答|待回答/.test(e.innerText || ''));
      return cands.length ? (cands[0].innerText || '').slice(-600) : '';
    })()
"""


def _session_js_for(title_json: str, conv_id_json: str = "null") -> str:
    """定位侧栏会话项,返回其中心坐标(供 CDP 真鼠标点击——JS .click()
    实测无效,T05 定向探针 2026-11-28)。找不到返回 null。

    优先按稳定会话 id 精确匹配; 没给 id 再按标题(首个匹配 = 最新的一条)。
    """
    return """
    (() => {
      const ID = %s, T = %s;
      const items = [...document.querySelectorAll('.conversation-item')]
        .filter(e => e.offsetParent !== null);
      const byId = ID && items.find(
          e => e.getAttribute('data-conversation-id') === ID);
      const it = byId || (T && items.find(
          e => ((e.innerText || '').split('\\n')[0] || '').trim() === T));
      if (!it) return null;
      const r = it.getBoundingClientRect();
      return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2,
                              by: byId ? 'id' : 'title' });
    })()
    """ % (conv_id_json, title_json)


def last_session_title() -> str:
    return _LAST_ACTIVE_TITLE


_LAST_ACTIVE_TITLE = ""
_TITLE_BEFORE_NEW_CHAT = ""
# 2026-12-20 实机(WorkBuddy 5.13.2): 侧栏会话项带稳定的 data-conversation-id。
# 标题会被自动改名、不同任务还可能重名, 会话句柄以 id 为准; 标题只作展示与兜底。
_LAST_SESSION_ID = ""
_IDS_BEFORE_NEW_CHAT: set = set()

# v2.6 (2026-12-01): 新建会话能力 —— 任务隔离用。
# 事故防线(用户指正): 新任务/测试不得接在当前活动会话上(可能是用户
# 的会话); 有并行任务时先 new_chat() 开全新会话再投递。
_NEW_CHAT_JS = """
  (() => {
    const LABELS = ['新建任务', '新的任务', '新对话', '新建对话', '新任务',
                    'New Task', 'New task', 'New chat'];
    const isNewTask = s => {
      const t = (s || '').trim();
      return LABELS.some(x => t === x || t.includes(x));
    };
    const btns = [...document.querySelectorAll('button')]
      .filter(b => {
        const r = b.getBoundingClientRect();
        const label = (b.innerText || '').trim()
                      || (b.getAttribute('aria-label') || '').trim();
        // 5.13.2: 侧栏左侧「新建任务」是会话列表 tab(role=tab, 宽 255)，
        // 真正的动作按钮是分组栏的 24px 图标按钮(aria-label=新建任务)；
        // 旧选择器只读 innerText 会误点 tab，导致 new_chat 校验失败拒投。
        return isNewTask(label) && b.getAttribute('role') !== 'tab'
               && r.x < 400 && r.width > 5 && r.y < 720;
      })
      .sort((a, b) => a.getBoundingClientRect().width
                    - b.getBoundingClientRect().width);
    // 取最窄的(按钮本身, 非容器)
    const btn = btns[0];
    if (!btn) return JSON.stringify({found: false});
    const r = btn.getBoundingClientRect();
    return JSON.stringify({found: true,
                           x: r.x + r.width / 2, y: r.y + r.height / 2});
  })()
"""


def new_chat() -> bool:
    """点侧栏「新建任务」开全新会话, 并清空本会话柄(后续 capture 重建)。

    用于: ①新任务投递前隔离(不接在用户/其他任务的会话上);
         ②测试任务每条独立会话。返回是否成功点击。
    v2.7: 点击后**验证**活动会话标题确已清空(新会话无标题) —— 点击
    无效(遮挡/焦点丢失)时返回 False, 调用方必须拒投。"""

    global _LAST_ACTIVE_TITLE, _TITLE_BEFORE_NEW_CHAT, _IDS_BEFORE_NEW_CHAT

    async def _go():
        import websockets
        url = await _page()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            eid = 0

            async def call(method, params=None):
                nonlocal eid
                eid += 1
                return await _cdp_call(ws, eid, method, params)

            # 2026-12-20 免焦点复查: 不再无条件 Page.bringToFront。_cdp_call 首次
            # 调用已开启 focus emulation(CDP 层可见), 点击仍可命中, 不激活 OS 窗口。
            raw = await call("Runtime.evaluate",
                             {"expression": _NEW_CHAT_JS,
                              "returnByValue": True})
            # _cdp_call 返回 {"result": {"type","value"}}(CDP 响应内层)
            raw_v = (raw.get("result") or {}).get("value") \
                if isinstance(raw, dict) else raw
            pt = json.loads(raw_v or "{}")
            if not pt.get("found"):
                # 2027-01-01: 侧栏按钮未渲染/选择器未命中时用 WB 自带快捷键
                # Ctrl+Alt+N 兜底(与投递路径一致), 不再直接判失败。
                _dbg("new_chat: button not found, trying Ctrl+Alt+N")
                for typ in ("keyDown", "keyUp"):
                    await call("Input.dispatchKeyEvent",
                               {"type": typ, "modifiers": 3, "key": "n",
                                "code": "KeyN", "windowsVirtualKeyCode": 78,
                                "nativeVirtualKeyCode": 78})
                return True
            for ev in ("mousePressed", "mouseReleased"):
                await call("Input.dispatchMouseEvent",
                           {"type": ev, "x": pt["x"], "y": pt["y"],
                            "button": "left", "clickCount": 1})
            return True

    # 新建会话前的侧栏快照: 稍后按 id 差集认出"这次新建的那个会话"(读失败 = 无快照)
    _IDS_BEFORE_NEW_CHAT = set()
    try:
        _IDS_BEFORE_NEW_CHAT = {
            i for i, _t in (asyncio.run(_conv_list_async()) or []) if i}
    except Exception:
        _IDS_BEFORE_NEW_CHAT = set()
    try:
        ok = bool(asyncio.run(_go()))
        if not ok:
            return False
        # v2.7 验证(2026-12-13 修正): 以「停在新任务首页」为准(欢迎标题可见且没有
        # 消息气泡)。旧判据是"活动标题为空" —— 但 _ACTIVE_TITLE_JS 在首页会回退
        # 成最新一条历史会话(WB 5.12.3 侧栏项没有 active/selected 类), 只要侧栏
        # 里有历史会话, new_chat() 就永远返回 False(实测), 调用方却只能拒投。
        # 2027-01-01: 欢迎文案随版本变化, 另补「可见编辑器且无 markdown 消息」
        # 判据(与投递路径一致), 并给点击/快捷键留渲染等待。
        ready = False
        for _ in range(8):
            time.sleep(0.6)
            if asyncio.run(_new_task_ready_async()):
                ready = True
                break
        if not ready:
            # 重试一次
            ok2 = bool(asyncio.run(_go()))
            if not ok2:
                return False
            for _ in range(8):
                time.sleep(0.6)
                if asyncio.run(_new_task_ready_async()):
                    ready = True
                    break
            if not ready:
                return False
        # 新建前侧栏最上面那个会话的标题(读得到就用实况, 读不到退回上次记的句柄):
        # 之后"最新卡片"只要还等于它, 就说明新会话卡尚未进侧栏。
        _TITLE_BEFORE_NEW_CHAT = _LAST_ACTIVE_TITLE
        try:
            _now = str(asyncio.run(_latest_session_title_async()) or "")
            if _now:
                _TITLE_BEFORE_NEW_CHAT = _now
        except Exception:
            pass
        _LAST_ACTIVE_TITLE = ""   # 新会话无标题, 柄重建由 capture 完成
        return True
    except Exception:
        return False


def activity_state() -> dict:
    """读取 WB 当前活动状态(桥自动感知用户手动活动, v2.8)。

    数据源全部 UI 可读, 无需用户报告:
      - 活动会话标题(桥记录的柄 vs 未知 → 用户手动会话?)
      - 停止按钮是否可见(可见 = 有回合在跑 —— 不管是谁的)
    返回 {title, has_title, stop_visible, is_bridge_session}。
    """
    JS = """
      (() => {
        const stop = [...document.querySelectorAll('button')]
          .find(b => { const r = b.getBoundingClientRect();
                       if (r.width < 5) return false;
                       const a = (b.getAttribute('aria-label') || '');
                       const t = (b.innerText || '').trim();
                       return a === '\\u505c\\u6b62' || a === 'stop'
                           || t === '\\u505c\\u6b62'
                           || (/stop/i.test(a) && a.length < 12); });
        return JSON.stringify({stop_visible: !!stop});
      })()
    """

    async def _go():
        import websockets
        url = await _page()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": JS, "returnByValue": True})
            raw = (r.get("result") or {}).get("value")
            return json.loads(raw or "{}")

    try:
        st = asyncio.run(_go()) or {}
        # 活动标题复用既有的侧栏活动会话读取(_ACTIVE_TITLE_JS)
        title = str(asyncio.run(_capture_title_async()) or "")
        bridge = bool(title) and title == _LAST_ACTIVE_TITLE
        return {"title": title, "has_title": bool(title),
                "stop_visible": bool(st.get("stop_visible")),
                "is_bridge_session": bridge}
    except Exception as e:
        return {"title": "", "has_title": False, "stop_visible": False,
                "is_bridge_session": False, "error": str(e)[:80]}


# 侧栏会话项清单: 每个可见项的 (data-conversation-id, 首行标题), 新 → 旧。
_CONV_LIST_JS = """
    (() => JSON.stringify([...document.querySelectorAll('.conversation-item')]
      .filter(e => e.offsetParent !== null)
      .map(e => [e.getAttribute('data-conversation-id') || '',
                 ((e.innerText || '').split('\\n')[0] || '').trim()])))()
"""


async def _conv_list_async() -> list:
    """可见侧栏会话项 [[id, title], ...]; 读失败返回 [](调用方按"无快照"处理)。"""
    import websockets
    try:
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": _CONV_LIST_JS,
                                 "returnByValue": True})
            out = json.loads(r.get("result", {}).get("value") or "[]")
            return out if isinstance(out, list) else []
    except Exception:
        return []


def last_session_id() -> str:
    return _LAST_SESSION_ID


def _remember_handle(conv_id: str, title: str) -> None:
    global _LAST_ACTIVE_TITLE, _LAST_SESSION_ID
    _LAST_SESSION_ID = conv_id or ""
    _LAST_ACTIVE_TITLE = title or ""


def capture_session_title(timeout: float = 12.0) -> str:
    """首轮回复后记会话句柄(返回会话标题; 认不出返回 ""), 供跟进定向。

    2026-12-20 实机(S1 附件任务): 新会话卡片迟迟没进侧栏, 标题判据超时后把
    「上一个会话的标题」当句柄写回任务; 之后切回原任务打开的是别的会话, 防串扰
    闸门拒发, 4 次重试全空 → 任务终态失败。现在:
      · 句柄以"新建会话前后的侧栏 id 差集"为准 —— 恰好 1 个新 id 即认定(稳定,
        不受自动改名/重名影响); 多于 1 个不猜;
      · 没有前置快照时才退回标题判据, 且标题必须确实不再是新建前的那个会话;
      · 认不出来就不记(返回 ""), 绝不把已知是旧会话的标题写回任务。
    只读侧栏, 不点击。
    """
    global _LAST_ACTIVE_TITLE, _LAST_SESSION_ID
    deadline = time.time() + max(1.0, float(timeout))
    saw_page = False     # 页面读得到(哪怕侧栏为空/标题为空); 完全读不到就不干等
    while True:
        items = asyncio.run(_conv_list_async()) or []
        ids = {i for i, _t in items if i}
        new = ids - _IDS_BEFORE_NEW_CHAT
        if _IDS_BEFORE_NEW_CHAT and len(new) == 1:
            cid = next(iter(new))
            _remember_handle(
                cid, next((t for i, t in items if i == cid), ""))
            return _LAST_ACTIVE_TITLE
        if not _IDS_BEFORE_NEW_CHAT:
            try:
                last = str(asyncio.run(_capture_title_async()) or "")
                saw_page = True
            except Exception:
                last = ""
            if not (last and last != _TITLE_BEFORE_NEW_CHAT):
                try:
                    last = str(asyncio.run(_latest_session_title_async()) or "")
                    saw_page = True
                except Exception:
                    last = ""
            if last and last != _TITLE_BEFORE_NEW_CHAT:
                same = [i for i, t in items if t == last and i]
                _remember_handle(same[0] if len(same) == 1 else "", last)
                return last
        if time.time() >= deadline or not (items or saw_page):
            break
        time.sleep(0.5)
    _remember_handle("", "")
    return ""


# 新任务首页视图判定(2026-12-13 实测 WB 5.12.3): 侧栏会话项在首页和会话视图下
# 都没有 active/selected 类, 所以上面这段在首页会回退成"最新一条历史会话"。
# 能区分两种视图的是欢迎标题(首页有「WorkBuddy，…」, 打开会话后消失)和
# 消息气泡数量(首页 1 个容器级命中, 会话视图里是 9+)。
_HOME_VIEW_JS = """
    (() => {
      const vis = e => e.offsetParent !== null;
      const welcome = [...document.querySelectorAll('h1,h2,div,span')]
        .some(e => vis(e) && e.children.length <= 2
                 && /^WorkBuddy[，,]/.test((e.innerText || '').trim()));
      const bubbles = [...document.querySelectorAll('[class*="message"], [class*="turn"]')]
        .filter(e => vis(e) && e.getBoundingClientRect().width > 80);
      return JSON.stringify({welcome: welcome, bubbles: bubbles.length});
    })()
"""


_FRESH_TASK_JS = """
    (() => {
      const mds = [...document.querySelectorAll('[class*="markdown"]')]
        .filter(e => e.offsetParent !== null).length;
      const eds = [...document.querySelectorAll('div[contenteditable="true"]')]
        .filter(e => e.offsetParent !== null).length;
      return JSON.stringify({mds: mds, eds: eds});
    })()
"""


async def _fresh_new_task_async() -> bool:
    """是否停在一个全新空任务视图(编辑器可见且没有 markdown 消息)。"""
    import websockets
    try:
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": _FRESH_TASK_JS, "returnByValue": True})
            v = json.loads(str(r.get("result", {}).get("value") or "{}"))
        return bool(v.get("eds")) and not bool(v.get("mds"))
    except Exception:
        return False


async def _new_task_ready_async() -> bool:
    """新建任务后是否已进入空会话视图(首页欢迎或空编辑器任一成立即可)。"""
    return bool(await _home_view_async()) or bool(await _fresh_new_task_async())


async def _home_view_async() -> bool:
    """WB 是否停在新任务首页(= 没有打开任何会话)。读不到一律按 False。"""
    import websockets
    try:
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": _HOME_VIEW_JS, "returnByValue": True})
            v = json.loads(str(r.get("result", {}).get("value") or "{}"))
        bubbles = v.get("bubbles")
        return bool(v.get("welcome")) and int(99 if bubbles is None else bubbles) <= 2
    except Exception:
        return False


async def _capture_title_async() -> str:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _ACTIVE_TITLE_JS, "returnByValue": True})
        return str(r.get("result", {}).get("value") or "")


async def _chat_tail_async() -> str:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _CHAT_TAIL_JS, "returnByValue": True, "awaitPromise": True})
        return str(r.get("result", {}).get("value") or "")


async def _latest_session_title_async() -> str:
    """读侧栏最新会话卡片的标题(v2.8, 源码指导)。

    WB 投递后新建的任务会话是侧栏最新卡片; 投递可能发生在后台
    (auto-switch 未触发, 用户会话开着) —— 采集若读活动会话尾部,
    会采到用户会话上下文(v2 二次串扰实锤)。此函数给出新任务会话
    的标题, 供 open_session_by_title 定向切换。"""
    JS = """
      (() => {
        const card = document.querySelector('[class*="cb-agent-card"]');
        if (!card) return '';
        const lines = (card.innerText || '').split('\\n').map(s => s.trim())
          .filter(Boolean);
        return lines[0] || '';
      })()
    """
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": JS, "returnByValue": True})
        return str(r.get("result", {}).get("value") or "")


def open_session_by_title(title: str, conv_id: str = "") -> bool:
    """定向激活指定会话(优先按稳定会话 id, 其次按标题; CDP 真鼠标点击侧栏项)。"""
    try:
        return asyncio.run(_open_session_async(title, conv_id))
    except Exception as e:
        _dbg("open_session_by_title error: %s" % str(e)[:120])
        return False


async def _open_session_async(title: str, conv_id: str = "") -> bool:
    import websockets
    title_json = json.dumps(title or "")
    conv_json = json.dumps(conv_id) if conv_id else "null"
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _session_js_for(title_json, conv_json),
                             "returnByValue": True})
        pt = r.get("result", {}).get("value")
        if not pt:
            return False
        p = json.loads(pt)
        await _cdp_call(ws, 2, "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await _cdp_call(ws, 3, "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await asyncio.sleep(1.5)
        r2 = await _cdp_call(ws, 4, "Runtime.evaluate",
                             {"expression": _CHAT_TAIL_JS, "returnByValue": True, "awaitPromise": True})
        tail = str(r2.get("result", {}).get("value") or "")
        _dbg("open_session[%s] tail %d chars" % (title[:16], len(tail)))
        return bool(tail)


async def _ensure_session_async(title: str, marker: str,
                                conv_id: str = "") -> None:
    """单连接完成：确认/切换目标会话 + 等标记出现在虚拟列表尾部。

    2026-12-19 实机: 旧实现每次 _chat_tail_async 重开 websocket; 页面被遮挡时
    focus 模拟随连接断开立即失效, 虚拟列表来不及渲染底部就被隐藏 → 8s 轮询
    一直读到旧窗口并误报 SESSION_MISMATCH。保持一个连接可见并在其上轮询,
    首次打开旧会话也能在数秒内看到原任务标记。

    2026-12-20: 优先按稳定会话 id 定位(标题会被自动改名/可能重名); 侧栏里按 id
    找不到再退回标题。验证以内容为准, 这一点不变。
    """
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = [0]

        async def call(method, params=None):
            eid[0] += 1
            return await _cdp_call(ws, eid[0], method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True,
                            "awaitPromise": True})
            return r.get("result", {}).get("value")

        tail = str(await ev(_CHAT_TAIL_JS) or "")
        if marker and marker in tail:
            _dbg("ensure_session: already in target session (content match)")
            return
        if not conv_id and not title:
            raise RuntimeError("跟进目标会话未记录(标题为空),拒绝盲发")
        raw = None
        if conv_id:
            raw = await ev(_session_js_for(json.dumps(title or ""),
                                           json.dumps(conv_id)))
        if not raw and title:
            raw = await ev(_session_js_for(json.dumps(title)))
        if not raw:
            raise RuntimeError("侧栏未找到会话「%s」,拒绝盲发"
                               % (title or conv_id)[:20])
        p = json.loads(raw)
        by_id = bool(conv_id) and p.get("by") == "id"
        for typ in ("mousePressed", "mouseReleased"):
            await call("Input.dispatchMouseEvent",
                       {"type": typ, "x": p["x"], "y": p["y"],
                        "button": "left", "clickCount": 1})
        _dbg("open_session[%s] clicked" % (title or conv_id)[:16])
        deadline = time.time() + 12.0
        while True:
            await asyncio.sleep(0.5)
            tail = str(await ev(_CHAT_TAIL_JS) or "")
            if not marker or marker in tail:
                break
            if time.time() >= deadline:
                _dbg("open_session[%s] tail %d chars"
                     % ((title or conv_id)[:16], len(tail)))
                raise RuntimeError("会话「%s」已打开但不含原任务内容,拒绝盲发"
                                   % (title or conv_id)[:20])
        _dbg("ensure_session: switched to session「%s」"
             % (title or conv_id)[:20])
        if by_id:
            _remember_handle(conv_id, title or "")
        elif title:
            # 按 id 没找到、靠标题切回成功: 标题唯一对应某个会话项时把稳定 id 记下
            try:
                items = json.loads(await ev(_CONV_LIST_JS) or "[]") or []
                same = [i for i, t in items if t == title and i]
                _remember_handle(same[0] if len(same) == 1 else "", title)
            except Exception:
                _remember_handle("", title)


def _ensure_session(title: str, marker: str, conv_id: str = "") -> None:
    """follow_up 前确保处于目标任务会话;失败抛错(绝不盲发)。

    验证以内容为准(会话列尾部含原任务标记);会话 id/标题点击只是定向手段。
    """
    asyncio.run(_ensure_session_async(title, marker, conv_id))


_FOLLOWUP_NOISE_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|WorkBuddy AI|WorkBuddy|已完成(?:\s*\d+(?:\.\d+)?\s*(?:s|秒))?|"
    r"(?:Processed|Completed)\s+\d+(?:\.\d+)?\s*(?:s|sec)?|"
    r"已消耗|默认权限|已停止|正在处理|运行中|"
    r"涉及路径\s*[:：].*|内容由 AI 生成.*)$", re.I)


def _clean_follow_up_reply(segment: str, sent_text: str = "") -> str:
    """从跟进轮次的 UI 尾部增量里取助手正文。

    实机样本(2026-12-18): follow_up 后聊天列 tail = 用户新消息 + 时间/WorkBuddy/
    已完成N秒 + 助手回答 + “已消耗/模型名/时间” + UI 推荐chip/页脚。
    只保留助手正文，避免把旧轮次和界面文字写进 last_reply / 对话流。
    2026-12-19: 多行追问在 UI 里被拆成空行，锚点只匹配到首行时，剩余追问
    正文（如格式占位行）也会混进回复；先按追问原文逐行跳过，再剥 UI 噪声。
    2026-12-20: 改为按顺序消费询问原文剩余行——此前用 set 跳过，会把与提示词
    示例完全相同的真实回复（如 STAGE=I2 / TURNS_OK=1）当回声吞掉，
    导致 follow_up 轮询永远等不到结果。
    """
    s = (segment or "").replace("\ufeff", "")
    # 页脚起点: 允许与正文之间隔着空行(旧实现按 "\n已消耗" 匹配会漏掉空行形态)
    raw_lines = [x.rstrip() for x in s.splitlines()]
    cut = len(raw_lines)
    for i, raw in enumerate(raw_lines):
        t = raw.strip()
        if (t.startswith("已消耗") or t.startswith("今天帮你做些什么")
                or t.startswith("@ 添加上下文") or t.startswith("内容由 AI 生成")
                or t.startswith("AI can make mistakes")
                or t.startswith("Give feedback")
                or t == "默认权限"):
            cut = i
            break
    raw_lines = raw_lines[:cut]

    prompt_lines = [x.strip() for x in (sent_text or "").splitlines() if x.strip()]
    first_nonempty = next((x.strip() for x in raw_lines if x.strip()), "")
    if prompt_lines and first_nonempty == prompt_lines[0]:
        pi = 0  # segment 含首行(直接清洗整段)
    else:
        pi = 1  # 锚点已去掉首行(正常 _extract 路径)
    started = False
    out = []
    for raw in raw_lines:
        t = raw.strip()
        if not started:
            if not t:
                continue
            if pi < len(prompt_lines) and t == prompt_lines[pi]:
                pi += 1
                continue
            if _FOLLOWUP_NOISE_RE.match(t) or _WB_RATE_RE.fullmatch(t) or \
                    re.match(r"^(DeepSeek|GLM|Kimi|Hy4|Doubao)", t, re.I):
                continue
            started = True
            out.append(raw)
        else:
            out.append(raw)
    return "\n".join(out).strip()


def _extract_follow_up_reply(baseline: str, tail: str,
                             sent_text: str = "") -> str:
    """从聊天列尾部全文里提取本轮回复(不再返回整段历史/页脚)。"""
    if not tail or tail == baseline:
        return ""
    seg = ""
    start = -1
    full = (sent_text or "").strip()
    if full:
        j = tail.rfind(full)
        if j >= 0:
            seg = tail[j + len(full):]
            start = j
    if start < 0 and full:
        key = full.splitlines()[0][:24]
        j = tail.rfind(key)
        if j >= 0:
            seg = tail[j + len(key):]
            nl = seg.find("\n")
            if nl >= 0:
                seg = seg[nl + 1:]
            start = j
    if start < 0:
        n = min(len(baseline), len(tail))
        i = 0
        while i < n and baseline[i] == tail[i]:
            i += 1
        seg = tail[i:]
    return _clean_follow_up_reply(seg, full)


async def _poll_tail_async(baseline: str, timeout: float,
                           sent_text: str = "") -> str:
    """follow_up 回复收集(v1.1.0):聊天列尾部文本增量,不依赖容器 class。

    依据(实测诊断):WB 对话 UI 会虚拟化旧消息——markdown 容器里只剩旧回复,
    新回复不在容器里;聊天列尾部永远包含最新回复(v1.1.4 起改聊天列域,
    剔除侧栏会话预览串扰——body 尾部曾混入别的会话的分叉文本,T05 教训)。
    判定:尾部文本 ≠ 基线 且 连续两轮一致(约 6s)且非瞬态文案 → 采纳。
    2026-12-18 实机修正: 旧实现返回整段 tail(含上一轮/状态栏/页脚), 本轮改为
    以发送文本为锚只提取新助手正文。"""
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True, "awaitPromise": True})
            if "exceptionDetails" in r:
                raise RuntimeError(r["exceptionDetails"]["exception"]
                                   .get("description", "")[:200])
            return r.get("result", {}).get("value")

        deadline = time.time() + timeout
        prev_clean = ""
        stable_since = 0.0
        last_tail = ""
        card_prev, card_since = "", 0.0
        wake = 0
        # 完成语义(v1.1.0 实测):WB 完成一回合必说「等你下一步指令」类收尾——
        # 比稳定判定更快更准的 done 信号
        done_marks = ("等你下一步指令", "等你指令", "等待你的下一步")
        judge = result_judge.TurnJudge(waiting_threshold=1, stable_threshold=1,
                                       check_candidate_markers=False)
        while time.time() < deadline:
            if _STOP_REQUEST.is_set():
                jr = judge.observe(
                    _wb_turn_snapshot(prev_clean, False, aborted=True))
                if jr.get("status") == "stopped":
                    raise RuntimeError("用户已停止当前回合")
            wake += 1
            # 2026-12-19 免焦点: 不再调用 Page.bringToFront 抢前台/激活页面;
            # CDP 读写本身在后台窗口可用(虚拟列表由 _CHAT_TAIL_JS 滚到底)。
            await asyncio.sleep(5)
            # 选项卡浮层可能在跟进中再次出现；同样作为等待用户的分叉回复。
            try:
                card = str(await ev(_FLOATING_CARD_JS) or "").strip()
            except Exception:
                card = ""
            if card and agent_fork.detect(card).get("state") in (
                    "asking_choice", "asking_confirmation",
                    "asking_clarification"):
                if card == card_prev and time.time() - card_since >= 2:
                    jr = judge.observe(_wb_turn_snapshot("", False, waiting=True))
                    if jr.get("status") == "waiting_user":
                        _dbg("poll_tail: floating card detected (%d chars)" % len(card))
                        return card
                if card != card_prev:
                    card_prev, card_since = card, time.time()
            else:
                card_prev = ""
            tail = str(await ev(_CHAT_TAIL_JS) or "")
            if tail:
                last_tail = tail
            if not tail or tail == baseline:
                continue
            # 2026-12-20 实机: tail 里可能混着会变的时间/建议 chip，整段相等
            # 很难稳定；改为比较“提取后的回复正文”是否稳定，才是真正的完成。
            clean = _extract_follow_up_reply(baseline, tail, sent_text)
            jr = judge.observe(_wb_turn_snapshot(clean, False))
            if clean:
                if clean == prev_clean:
                    if not stable_since:
                        stable_since = time.time()
                    if (time.time() - stable_since >= 5
                            and jr.get("status") == "done") \
                            or any(m in tail for m in done_marks):
                        return clean
                else:
                    prev_clean = clean
                    stable_since = time.time()
                if any(m in tail for m in done_marks):
                    return clean  # 完成语义命中,立即采纳
            else:
                prev_clean = ""
                stable_since = 0.0
        jr = result_judge.timeout_result(prev_clean)
        partial = (jr.get("text") or ""
                   if jr.get("status") == "uncertain" else "")
        if not partial:
            partial = _extract_follow_up_reply(baseline, last_tail, sent_text)
        if partial:
            raise result_judge.PartialTimeout(
                "WorkBuddy 在 %ss 内未完成，仅采集到部分正文" % int(timeout),
                partial_text=partial, error_code="TIMEOUT", uncertain=True)
        return ""


# ---------- FR-C11: Agent 分叉自动应答 ----------
# WB 执行中会停下来提问(选路径/要确认/要澄清),编排层自动应答,
# 不让任务卡死在等人工。设计文档: docs/FR-C11-AGENT-FORK-DESIGN.md
_MAX_FORK_ROUNDS = 3  # 单次投递内自动应答轮数上限(防循环)

# 完成语防护: 回复里带这些词说明任务已推进/已完成,"请确认"只是礼貌收尾,
# 不能当分叉去注入应答(误注入会打断已完成任务、污染会话)。
_DONE_HINTS = ("已完成", "已经完成", "已创建", "已修改", "已删除", "已写入",
               "已追加", "已保存", "任务完成", "已生成", "已提取", "已更新")


# 分叉 UI 的可点按钮词(确认类分叉)
_CONFIRM_BTN_WORDS = ("确认执行", "确认", "确定", "是", "继续", "同意", "执行",
                      "跳过")

# 分叉 UI 无编辑器时,答案靠点选项——文本改用 CDP 真鼠标点击
_FORK_OPTION_JS = """
    (() => {
      const T = __OPT__;
      const vis = e => e.offsetParent !== null;
      const norm = s => (s || '').replace(/^\\s*[\\d①②③④⑤⑥⑦⑧⑨⑩]+[.、)）)?？?]*\\s*/, '')
        .trim();
      const cands = [...document.querySelectorAll('button, div, span, li, a')]
        .filter(vis)
        .filter(e => e.children.length <= 2);
      // 精确匹配(去序号后全文相等),取最小元素防误中容器
      let best = null, bestLen = 1e9;
      for (const e of cands) {
        const t = norm(e.innerText);
        if (t && t === T && e.innerText.length < bestLen) {
          best = e; bestLen = e.innerText.length;
        }
      }
      if (!best) return null;
      const r = best.getBoundingClientRect();
      return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
    })()
"""


def _click_fork_option(option_text: str) -> bool:
    """在分叉 UI 上点击指定选项(CDP 真鼠标)。找不到返回 False。"""
    try:
        return _run_coro(_click_fork_option_async(option_text))
    except Exception as e:
        _dbg("click_fork_option error: %s" % str(e)[:120])
        return False


async def _click_fork_option_async(option_text: str) -> bool:
    import websockets
    expr = _FORK_OPTION_JS.replace("__OPT__", json.dumps(option_text))
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": expr, "returnByValue": True, "awaitPromise": True})
        pt = r.get("result", {}).get("value")
        if not pt:
            return False
        p = json.loads(pt)
        await _cdp_call(ws, 2, "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await _cdp_call(ws, 3, "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                         "button": "left", "clickCount": 1})
        await asyncio.sleep(1.2)
        return True


def _pick_click_option(fork: dict, auto: str) -> str | None:
    """为点选分叉挑目标选项。

    优先级: ① auto 里含某选项核心词(策略 0 命中,如"就是 test_spec.py")
            ② auto 带路径 + 意图选项(提供/路径/指定)——点它再补发路径
            ③ auto 说新建 + 新建类选项
    """
    opts = fork.get("options") or []

    def core(o: str) -> str:
        return re.sub(r"^(就是|直接|改为?|用)\s*", "", o).strip()

    for o in opts:
        c = core(o)
        if c and c in (auto or ""):
            return o
    if re.search(r"[A-Za-z]:[\\/]", auto or ""):
        for o in opts:
            if any(k in o for k in ("提供", "路径", "指定")):
                return o
    if any(k in (auto or "") for k in ("新建", "当前工作区", "current")):
        for o in opts:
            if any(k in o for k in ("新建", "创建", "当前工作区", "current")):
                return o
    return None


async def _wb_busy_async() -> bool:
    """快速忙碌探测(供分叉轮发送前自检): stop/loading 可见且非分叉等待态。

    分叉等待态用强信号判定(最后一条消息结尾含等待词/尾部末 250 字),
    防止旧回合的"等你下一步指令"造成假豁免 → 注入停掉运行中的任务。
    """
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        r = await _cdp_call(ws, 1, "Runtime.evaluate",
                            {"expression": _WORKING_JS, "returnByValue": True})
        try:
            w = json.loads(r.get("result", {}).get("value") or "{}")
            busy = bool(w.get("stop") or w.get("loading"))
        except Exception:
            busy = False
        if not busy:
            return False
        r2 = await _cdp_call(ws, 2, "Runtime.evaluate",
                             {"expression": _FLOATING_CARD_JS,
                              "returnByValue": True})
        if str(r2.get("result", {}).get("value") or "").strip():
            return False  # 选择卡浮层存在 = 真分叉等待态,可安全作答
        r3 = await _cdp_call(ws, 3, "Runtime.evaluate",
                             {"expression": _LAST_MSG_FORK_JS,
                              "returnByValue": True})
        last_msg = str(r3.get("result", {}).get("value") or "")
        if last_msg and any(m in last_msg for m in _FORK_WAIT_MARKS):
            return False  # 真分叉等待态,可安全作答
        r4 = await _cdp_call(ws, 4, "Runtime.evaluate",
                             {"expression": _CHAT_TAIL_JS, "returnByValue": True, "awaitPromise": True})
        tail = str(r4.get("result", {}).get("value") or "")
        if tail and any(m in tail[-250:] for m in _FORK_WAIT_MARKS):
            return False
        return True


def _run_coro(coro_or_val):
    """自适应协程运行器: 传入协程→同步上下文用 asyncio.run,已在事件循环内
    (守望者协程调用链)丢独立线程跑;传入非协程(同步结果/测试替身)原样返回。"""
    if not asyncio.iscoroutine(coro_or_val):
        return coro_or_val
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_or_val)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(asyncio.run, coro_or_val).result()


def _try_send_fork_answer(fork: dict, auto: str) -> bool:
    """把分叉答案送进 WB: 点选项优先(分叉 UI 实测无编辑器),编辑器路径兜底。

    强信号闸(2026-11-28 用户任务被停事故): 非真分叉等待态绝不点击/注入
    ——WB 收到新输入(含选项点击)就会停掉运行中的回合。探测失败也拒发。
    """
    try:
        if _run_coro(_wb_busy_async()):
            _dbg("fork answer blocked: WB turn running (not at a fork)")
            return False
    except Exception:
        _dbg("fork answer gate probe failed; abort to be safe")
        return False
    state = fork.get("state")
    try:
        # 守望者无任务上下文时对选择卡的默认作答: 点 WB 原生「跳过」
        # (WB 自己的"无偏好"控件,让 agent 按默认理解继续——最保守的解卡)
        if (auto or "").strip() == "跳过" and _run_coro(_click_fork_option("跳过")):
            _dbg("fork answered via native skip")
            return True
        if state == "asking_choice":
            opt = _pick_click_option(fork, auto)
            if not opt:
                # 2026-12-18 实机修正: 映射不到具体选项时绝不兜底点第一个
                # (任务原文列举选项时旧逻辑会误点“我来提供内容”)。
                _dbg("fork answer auto not mappable to option: %s" % (auto or "")[:80])
                return False
            if opt and _run_coro(_click_fork_option(opt)):
                _dbg("fork answer via option click: %s" % opt[:24])
                # 只有选项确实在要“路径”且 auto 里带真实路径时才补发文本；
                # “我来提供内容”需要用户内容，不能把 auto 指令当正文发。
                if any(k in opt for k in ("路径", "文件位置", "目录位置",
                                          "指定路径")) \
                        and re.search(r"[A-Za-z]:[\\/]", auto or ""):
                    try:
                        with _cdp_lock:
                            ensure_wb()
                            _run_coro(_deliver_async(auto, follow_up=True))
                        _dbg("fork path follow-up text sent")
                    except Exception as e:
                        _dbg("fork path text send failed: %s" % str(e)[:100])
                return True
        if state == "asking_confirmation":
            for w in _CONFIRM_BTN_WORDS:
                if _run_coro(_click_fork_option(w)):
                    _dbg("fork answer via confirm click: %s" % w)
                    return True
        # 澄清类/点选失败 → 编辑器路径(分叉视图无编辑器时如实失败);
        # 忙碌已在顶部强信号闸拦截
        with _cdp_lock:
            ensure_wb()
            _run_coro(_deliver_async(auto, follow_up=True))
        return True
    except Exception as e:
        _dbg("fork answer send failed: %s" % str(e)[:130])
        return False


def answer_fork_choice(fork: dict, option_text: str,
                       timeout: float = 180.0, task_text: str = "") -> dict:
    """用户从 BotCabin 侧选择卡片选项: 点击选项并收集后续回复。

    2026-12-18 实机: WorkBuddy 选项卡浮层视图不能按普通文本跟进，
    必须点真实选项；本函数供 agent_router.follow_up 在 fork_pending 时调用。
    """
    try:
        baseline = asyncio.run(_chat_tail_async())
    except Exception:
        baseline = ""
    auto = "选「%s」" % option_text
    if not _try_send_fork_answer(fork, auto):
        return {"ok": False, "speak": "选择卡选项未能点击: %s" % option_text[:40]}
    try:
        reply = asyncio.run(_poll_tail_async(baseline, timeout, ""))
    except Exception as e:
        return {"ok": False, "speak": "选择卡后续收集失败:%s" % str(e)[:160]}
    if not reply:
        return {"ok": False, "speak": "选择卡已点击但未收集到后续回复"}
    if task_text:
        try:
            import agent_adapter as _aa
            cleaned = _aa.clean_reply(reply, task_text)
            if cleaned:
                reply = cleaned
        except Exception:
            pass
    return {"ok": True, "speak": reply}


def _handle_forks(reply: str, task_text: str, timeout: float) -> str:
    """FR-C11: 检测 agent 分叉状态并自动应答,续收直到正常完成/等待指令。

    循环: detect → auto_respond → 点选项或编辑器续发 → 再收集;
    最多 _MAX_FORK_ROUNDS 轮。无法自动应答(操作不在白名单/无答案)
    时如实返回当前回复(任务转人工)。
    """
    for rnd in range(1, _MAX_FORK_ROUNDS + 1):
        fork = agent_fork.detect(reply)
        if fork["state"] in ("normal", "awaiting_input"):
            return reply
        # 完成语防护: 分叉词与完成语共存时以完成语优先(礼貌收尾≠提问)
        if any(h in reply for h in _DONE_HINTS):
            _dbg("fork-like wording but completion hints present, skip auto-respond")
            return reply
        auto = agent_fork.auto_respond(fork, task_text=task_text)
        if not auto:
            _dbg("fork[%s] detected but no auto-answer, needs human" % fork["state"])
            return reply
        _dbg("fork[%s] round %d (reply=%.60r) -> auto: %s"
             % (fork["state"], rnd, reply, auto[:50]))
        try:
            # 2026-12-19 实机修正: 必须在点击选项“之前”采集 baseline！
            # 旧逻辑在点击之后才采 baseline，快回复直接落进 baseline 导致
            # _poll_tail_async 挂死到 900s 超时并占住桌面锁。
            baseline = asyncio.run(_chat_tail_async())
        except Exception:
            baseline = ""
        if not _try_send_fork_answer(fork, auto):
            agent_fork.record_case(reply, fork.get("state"), auto,
                                   "unhandled", source="dispatch")
            return reply
        try:
            fork_timeout = min(float(timeout or 180.0), 180.0)
            reply2 = asyncio.run(_poll_tail_async(baseline, fork_timeout, auto))
        except Exception as e:
            _dbg("fork auto-respond poll failed: %s" % str(e)[:120])
            agent_fork.record_case(reply, fork.get("state"), auto,
                                   "answered", source="dispatch")
            return reply
        if not reply2:
            _dbg("fork auto-respond collected nothing new; keep previous reply")
            agent_fork.record_case(reply, fork.get("state"), auto,
                                   "answered", source="dispatch")
            return reply
        # 结果学习(FR-C11-L): 应答后任务推进=resolved;原样再问=re_asked
        outcome = "re_asked" if reply2 == reply else (
            "resolved" if agent_fork.detect(reply2)["state"]
            in ("normal", "awaiting_input") else "answered")
        agent_fork.record_case(reply, fork.get("state"), auto,
                               outcome, source="dispatch")
        # reply2 == reply(WB 原样再问)→ 视为未生效,重试到轮数上限
        reply = reply2
    _dbg("fork rounds exhausted (%d), return last reply" % _MAX_FORK_ROUNDS)
    return reply


# ---------- FR-C11-L 分叉守望者(常驻学习循环,宿主线程定时调用) ----------
# 缺口实证(T18 2026-11-28): 桥只在自家投递的收集瞬间处理分叉;WB 后来才弹
# 的选择卡没人看,任务卡死 1h10m。守望者每轮: 强信号确认分叉等待 → 检测
# (基础+学习模式) → 有任务上下文按策略应答,无上下文点原生「跳过」→ 结果
# 回写案例库;未识别文本落 unhandled 案例供蒸馏。
_watch_last = 0.0
_watch_err_last = ("", 0.0)


async def _watch_once(task_text: str = "") -> dict:
    import websockets
    url = await _page()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        eid = 0

        async def call(method, params=None):
            nonlocal eid
            eid += 1
            return await _cdp_call(ws, eid, method, params)

        async def ev(expr):
            r = await call("Runtime.evaluate",
                           {"expression": expr, "returnByValue": True, "awaitPromise": True})
            return r.get("result", {}).get("value")

        wj = await ev(_WORKING_JS)
        try:
            w = json.loads(wj or "{}")
            stop_visible = bool(w.get("stop") or w.get("loading"))
        except Exception:
            stop_visible = False
        last = str(await ev(_LAST_MSG_FORK_JS) or "")
        tail = str(await ev(_CHAT_TAIL_JS) or "")
        card = str(await ev(_FLOATING_CARD_JS) or "")
        card_wait = (card.strip() != "") \
            or (last and any(m in last for m in _FORK_WAIT_MARKS)) \
            or (tail and any(m in tail[-250:] for m in _FORK_WAIT_MARKS))
        if not card_wait:
            return {"action": "none", "reason": "not_at_fork"}

        # detect 输入合并三源: 最后一条消息 + 聊天列尾 + 选择卡浮层
        # (卡是浮层,不在聊天容器里;卡文本才带"1/2"卡头与选项)
        fork_text = (last or "") + "\n" + (tail or "") + "\n" + (card or "")

        fork = agent_fork.detect(fork_text)
        if fork["state"] in ("normal", "awaiting_input"):
            return {"action": "none", "reason": "state=%s" % fork["state"]}

        # 应答策略: 有任务上下文走策略;无上下文 → 选择卡点原生「跳过」
        auto = agent_fork.auto_respond(fork, task_text=task_text)
        if not auto:
            if fork["state"] == "asking_choice":
                auto = "跳过"
            else:
                agent_fork.record_case(fork_text, fork["state"], None,
                                       "unhandled", source="watch")
                return {"action": "none", "reason": "no_auto_answer"}

        # 复用点选/编辑器发送(顶部强信号闸保证只在真分叉等待态动手)
        # 2026-12-18: _watch_once 本身在事件循环内, _try_send_fork_answer 内部
        # 还会再起 asyncio.run/Run-to-Done; 放线程里跑避免嵌套事件循环报错。
        if not await asyncio.to_thread(_try_send_fork_answer, fork, auto):
            agent_fork.record_case(fork_text, fork["state"], auto,
                                   "unhandled", source="watch")
            return {"action": "blocked", "state": fork["state"]}

        baseline = str(await ev(_CHAT_TAIL_JS) or "")
        reply2 = await _poll_tail_async(baseline, 90.0, auto)
        outcome = "resolved" if (reply2 and agent_fork.detect(reply2)["state"]
                                 in ("normal", "awaiting_input")) else "answered"
        agent_fork.record_case(fork_text, fork.get("state"), auto,
                               outcome, source="watch")
        return {"action": "answered", "state": fork["state"], "answer": auto[:50],
                "outcome": outcome}


def fork_watch_cycle(task_text: str = "", min_interval: float = 45.0) -> dict:
    """守望一轮;宿主(relay/config 页)线程定时调用。连续调用有间隔保护。"""
    global _watch_last
    if time.time() - _watch_last < min_interval:
        return {"action": "skip", "reason": "interval"}
    _watch_last = time.time()
    # 用户正在被问(2026-12-14): 有任务停在「等你选择」时, 守望者不许点「跳过」
    # 把卡片收掉 —— 那张卡就是留给用户选的。
    if not task_text:
        try:
            import task_state
            t = task_state.open_task_for_agent(AGENT_NAME)
            if t and t.get("fork_pending") \
                    and t.get("status") == task_state.AWAITING_INPUT:
                return {"action": "skip", "reason": "awaiting_user_choice"}
        except Exception:
            pass
    try:
        out = asyncio.run(_watch_once(task_text))
        _dbg("fork_watch: %s" % json.dumps(out, ensure_ascii=False)[:160])
        return out
    except Exception as e:
        # 同一个错误(典型: WorkBuddy 没开, 端口拒连)1 小时内只记一次(2026-12-26 由 10
        # 分钟放宽: 客户端整天没开时每 10 分钟刷一条纯噪声日志)
        global _watch_err_last
        msg = str(e)[:120]
        if msg != _watch_err_last[0] or time.time() - _watch_err_last[1] > 3600:
            _dbg("fork_watch error: %s" % msg)
            _watch_err_last = (msg, time.time())
        return {"action": "error", "reason": msg}


def _wait_new_card_title(timeout: float = 8.0) -> str:
    """等侧栏最新卡片不再是新建前的那个会话(新会话卡进侧栏有滞后); 等不到返回 ""。"""
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        try:
            latest = str(asyncio.run(_latest_session_title_async()) or "")
        except Exception:
            latest = ""
        if latest and latest != _TITLE_BEFORE_NEW_CHAT:
            return latest
        if time.time() >= deadline:
            return ""
        time.sleep(0.5)


def deliver_and_collect(text: str, timeout: float = POLL_TIMEOUT,
                        model_pref: str | None = None,
                        follow_up: bool = False,
                        task_text: str = "",
                        resume_title: str = "",
                        resume_marker: str = "",
                        strict_model: bool = False,
                        skip_new_task: bool = False,
                        resume_id: str = "") -> str:
    """投递任务并等待 WB 完成,返回最后一条回复文本。

    同步入口(agent_router 调用);内部走 asyncio + websockets。
    带重试(最多 _MAX_RETRY 次):WB 窗口未就绪/按钮未响应时自动重拉。
    sent_marker 取任务文本前 24 字符,用于在回复区过滤掉用户消息本身。
    model_pref 非空时在同一新会话内切模型(在新建任务之后执行)。
    follow_up=True: Run-to-Done 跟进——不新建任务,在当前会话续发(v1.1.0)。
    task_text: 原始任务文本(FR-C11 分叉自动应答用它提取路径答案;空则用 text)。
    resume_title/resume_marker: FR-C05 会话柄——跟进前按标题定向激活会话,
      并验证聊天列含原任务内容;失败抛错拒绝盲发(实测:盲发会落进 HOME
      编辑器开新会话,或落进遗留分叉会话,T05 两次教训)。
    resume_id: 侧栏会话项的稳定 id(data-conversation-id), 定向时优先于标题
      (2026-12-20: 标题会被自动改名、不同任务可能重名)。
    """
    global _LAST_TURN_EVIDENCE
    _LAST_TURN_EVIDENCE = {}
    marker = text.strip()[:24]
    last_err = None
    max_retry = 0 if follow_up else _MAX_RETRY  # follow_up 禁重试:重发会造成重复跟进
    _STOP_REQUEST.clear()
    for attempt in range(1 + max_retry):
        try:
            with _cdp_lock:
                ensure_wb()
                if follow_up:
                    _ensure_session(resume_title, resume_marker, resume_id)
                snapshot = asyncio.run(_deliver_async(text, model_pref=model_pref,
                                                      follow_up=follow_up,
                                                      strict_model=strict_model,
                                                      skip_new_task=skip_new_task))
            _dbg("snapshot size=%d" % len(snapshot))
            if not follow_up:
                # 2026-12-29 会话误定向根因修复（WB 5.13.2）:
                # WB 侧栏同时有「最近」组与「分组」组，querySelector('cb-agent-card')
                # 取到的第一个卡片可能是「最近」组 2 天前的旧会话（例如「仅回复OK」），
                # 导致切去旧会话采回旧回复 "OK" 并在 30s 内误标 done。
                # 新规则：
                #  ① 若当前视图已经包含本轮 marker 用户气泡，直接在当前会话采集，不切换；
                #  ② 否则只按「新建前后侧栏 id 差集」认新会话，并验证打开后的聊天列含 marker；
                #  ③ 认不出就不切（_poll_reply_async(require_marker=True) 会拒绝采无 marker 的会话）。
                switched = False
                try:
                    cur_tail = str(asyncio.run(_chat_tail_async()) or "")
                    if text.strip()[:18] in cur_tail or marker in cur_tail:
                        switched = True
                        _dbg("current view already has sent marker; collect in place")
                except Exception:
                    pass
                if not switched:
                    try:
                        items = asyncio.run(_conv_list_async()) or []
                        ids = {i for i, _t in items if i}
                        new_ids = list(ids - (_IDS_BEFORE_NEW_CHAT or set()))
                        candidates = [(i, t) for i, t in items if i in new_ids]
                    except Exception:
                        candidates = []
                    mkey = text.strip()[:16]
                    for cid, ttitle in candidates[:3]:
                        if open_session_by_title(ttitle, cid):
                            tail_now = ""
                            try:
                                tail_now = str(asyncio.run(_chat_tail_async()) or "")
                            except Exception:
                                tail_now = ""
                            if mkey in tail_now or marker in tail_now:
                                _dbg("switched to NEW session by id diff: %s (%s)" % (ttitle[:24], cid[:8]))
                                switched = True
                                break
                    if not switched:
                        # 兼容旧结构：仅在标题与新建前不同才尝试按标题打开，且必须含 marker 才采集
                        latest = asyncio.run(_latest_session_title_async())
                        if latest and latest != _TITLE_BEFORE_NEW_CHAT:
                            open_session_by_title(latest)
            try:
                import desk_lock as _dl_w
                _wait_cm = _dl_w.wait_scope()
            except Exception:
                import contextlib as _cl_w
                _wait_cm = _cl_w.nullcontext()
            with _wait_cm:
                if follow_up:
                    # Run-to-Done(v1.1.0):聊天列文本增量收集(虚拟化免疫+侧栏隔离)
                    reply = asyncio.run(_poll_tail_async(snapshot, timeout, text))
                else:
                    reply = asyncio.run(_poll_reply_async(
                        marker, timeout, snapshot, require_marker=True,
                        prompt_text=text))
            if follow_up:
                if reply:
                    _dbg("reply(tail) (%d chars)" % len(reply))
                    return _handle_forks(reply, task_text or text, timeout)
                last_err = "WB 未在时限内返回结果(跟进)"
            else:
                if reply:
                    _dbg("reply (%d chars)" % len(reply))
                    try:
                        capture_session_title()  # FR-C05: 记会话柄,供跟进定向
                    except Exception:
                        pass
                    return _handle_forks(reply, task_text or text, timeout)
                last_err = "WB 未在时限内返回结果"
        except Exception as e:
            if isinstance(e, result_judge.PartialTimeout):
                # 已收到部分正文：不重试（避免重复发送），交给任务层确认
                raise
            last_err = str(e)
            _dbg("attempt %d error: %s" % (attempt + 1, last_err[:120]))
            if _STOP_REQUEST.is_set():
                raise RuntimeError("用户已停止当前回合")
        if attempt < _MAX_RETRY and not _STOP_REQUEST.is_set():
            time.sleep(3)
    raise RuntimeError(f"CDP 投递失败(含重试): {last_err}")


# ---------- v1.1.3 VM å…¼å®¹å— ----------
# VM ç‰ˆ cdp_driver ç‹¬æœ‰ã€è€Œ VM çš„ codebuddy_driver/trae_driver/agent_router ä¼š
# import çš„ç¬¦å·;å®¿ä¸»ç‰ˆç¼ºå¤±ä¼šå¯¼è‡´æŽ¨é€åŽ VM ç«¯ ImportErrorã€‚è‡ªåŒ…å«å®žçŽ°å¦‚ä¸‹ã€‚

def _own_session_id() -> int:
    import ctypes
    sid = ctypes.c_ulong()
    try:
        ctypes.windll.kernel32.ProcessIdToSessionId(
            ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(sid))
        return int(sid.value)
    except Exception:
        return 0


def _enum_session_pids(image_names):
    """æžšä¸¾å±žäºŽæŒ‡å®šæ˜ åƒåçš„è¿›ç¨‹,è¿"å›ž [(pid, session_id)]ã€‚"""
    import ctypes
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    arr = (ctypes.c_ulong * 4096)()
    cb = ctypes.c_ulong()
    if not psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb)):
        return []
    out = []
    names = tuple(n.lower() for n in image_names)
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
                img = buf.value.rsplit(chr(92), 1)[-1].lower()
                if img in names:
                    s = ctypes.c_ulong()
                    k32.ProcessIdToSessionId(pid, ctypes.byref(s))
                    out.append((pid, int(s.value)))
        finally:
            k32.CloseHandle(h)
    return out


_WB_IMAGE_NAMES = ("workbuddy-app.exe", "workbuddy.exe", "workbuddy ai.exe")


def _wb_sessions() -> set:
    return {s for _, s in _enum_session_pids(_WB_IMAGE_NAMES)}


def _user_session_pid():
    """æ‰¾äº¤äº'ä¼šè¯(explorer.exe)çš„ pid;æ²¡æœ‰è¿"å›ž Noneã€‚"""
    for pid, s in _enum_session_pids(("explorer.exe",)):
        if s != 0:
            return pid
    return None


def _spawn_detached(argv: list) -> None:
    """åˆ†ç¦»å¯åŠ¨(å‚æ•°åˆ—è¡¨,ä¸ç» shell)ã€‚"""
    import subprocess
    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(argv, shell=False, creationflags=flags, close_fds=True)


def _launch_in_user_session(exe, args: list) -> bool:
    """session 0 å®ˆæŠ¤é‡ŒæŠŠ GUI åº"ç"¨å¯åŠ¨åˆ°ç"¨æˆ·äº¤äº'ä¼šè¯(schtasks XML /IT)ã€‚"""
    import subprocess
    import tempfile
    import uuid

    if _own_session_id() != 0:
        return False
    if not _user_session_pid():
        return False
    task = "XzbWbLaunch_" + uuid.uuid4().hex[:8]
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <Principals><Principal id="Author">'
        '<LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>'
        '</Principal></Principals>\n'
        '  <Actions Context="Author"><Exec>'
        '<Command>' + str(exe) + '</Command>'
        '<Arguments>' + " ".join(args) + '</Arguments>'
        '</Exec></Actions>\n'
        '</Task>'
    )
    tmp = Path(tempfile.gettempdir()) / (task + ".xml")
    tmp.write_text(xml, encoding="utf-16")
    try:
        _nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run(["schtasks", "/Create", "/TN", task, "/XML", str(tmp), "/F"],
                           capture_output=True, text=True, timeout=30, shell=False,
                           creationflags=_nw)
        if r.returncode != 0:
            _dbg("schtasks create failed: " + (r.stderr or r.stdout or "")[:120])
            return False
        r2 = subprocess.run(["schtasks", "/Run", "/TN", task],
                            capture_output=True, text=True, timeout=30, shell=False,
                            creationflags=_nw)
        ok = r2.returncode == 0
        time.sleep(4)
        try:
            subprocess.run(["schtasks", "/Delete", "/TN", task, "/F"],
                           capture_output=True, text=True, timeout=20, shell=False,
                           creationflags=_nw)
        except Exception:
            pass
        return ok
    except Exception as e:
        _dbg("user-session launch exception: " + str(e)[:120])
        return False
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass


def wb_visibility() -> dict:
    """WB 可见性(运行中/在哪些会话)。visible=True 表示有窗口在交互会话。"""
    sess = _wb_sessions()
    return {
        "running": bool(sess),
        "sessions": sorted(sess),
        "visible": any(s != 0 for s in sess),
        "cdp": cdp_alive(timeout=0.8),
        "bridge_session": _own_session_id(),
    }


def stop_wb() -> bool:
    """点 WB 的「停止」按钮终止当前回合(控制面 stop 的驱动半边)。

    返回 True=找到了停止按钮并点击;False=当前没有运行中的回合。
    """
    STOP_JS = """
        (() => {
          const b = [...document.querySelectorAll('button')]
            .filter(e => e.offsetParent !== null)
            .find(x => {
              const a = (x.getAttribute('aria-label') || '').toLowerCase();
              const t = (x.innerText || '').trim();
              return a === '停止' || a === 'stop' || t === '停止'
                  || /stop/i.test(a) && a.length < 12;
            });
          if (!b) return null;
          const r = b.getBoundingClientRect();
          return JSON.stringify({ x: r.x + r.width / 2, y: r.y + r.height / 2 });
        })()
    """

    async def _go():
        import websockets
        url = await _page()
        async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
            r = await _cdp_call(ws, 1, "Runtime.evaluate",
                                {"expression": STOP_JS, "returnByValue": True})
            pt = r.get("result", {}).get("value")
            if not pt:
                return False
            p = json.loads(pt)
            await _cdp_call(ws, 2, "Input.dispatchMouseEvent",
                            {"type": "mousePressed", "x": p["x"], "y": p["y"],
                             "button": "left", "clickCount": 1})
            await _cdp_call(ws, 3, "Input.dispatchMouseEvent",
                            {"type": "mouseReleased", "x": p["x"], "y": p["y"],
                             "button": "left", "clickCount": 1})
            return True

    try:
        _STOP_REQUEST.set()
        if not cdp_alive():
            return False
        ensure_wb(activate=False)
        return _run_coro(_go())
    except Exception as e:
        _dbg("stop_wb error: %s" % str(e)[:120])
        return False
