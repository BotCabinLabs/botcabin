# -*- coding: utf-8 -*-
"""desktop_shell.py —— BotCabin 客户端壳(Phase 1, 2026-12-14)。

优先 pywebview(WebView2) 原生窗口; 不可用时回退 Edge/Chrome --app。
  · 单实例; 先确保本机桥在跑(内置运行时优先);
  · 1120x720 原生窗口, 加载本地控制台(?client=1);
  · 托盘: 打开控制台 / 检查更新 / 状态 / 退出(只停自己拉起的桥);
  · 关窗驻留(2026-12-31): 点 × 默认隐藏到托盘而不是退出 —— 桥与签到/周期调度
    继续在后台跑; 托盘右键「退出」才真正退出。第二次启动 EXE 会把驻留的窗口唤回。
"""
from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

# GUI 进程里不要再弹子进程黑框(检查/修复/拉起执行体)
if os.name == "nt" and not getattr(subprocess, "_bc_no_window", False):
    _BasePopen = subprocess.Popen

    class _NoWindowPopen(_BasePopen):
        def __init__(self, *args, **kwargs):
            kwargs["creationflags"] = int(kwargs.get("creationflags") or 0) | 0x08000000
            super().__init__(*args, **kwargs)

    subprocess.Popen = _NoWindowPopen
    subprocess._bc_no_window = True

ROOT = Path(__file__).resolve().parent.parent
TRAY_QUEUE_FILE = ROOT / "data" / "tray_notify.jsonl"
PORT = int(os.environ.get("BOTCABIN_SHELL_PORT") or 8877)
URL = "http://127.0.0.1:%d/console/?client=1" % PORT
WIN_W, WIN_H = 1120, 720

EDGE_CANDIDATES = [
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    / "Google" / "Chrome" / "Application" / "chrome.exe",
]

_MUTEX: list = []
_SIGNALLED: list = []


def _signal_show() -> None:
    """让已在跑的壳(多半正缩在托盘)把窗口唤回前台。"""
    try:
        import shell_prefs
        shell_prefs.push_cmd("show")
    except Exception:
        pass


def _mutex_name() -> str:
    """单实例锁名。默认 Local\\BotCabinDesktopShell; 隔离探针/测试可用
    BOTCABIN_SHELL_MUTEX 换名, 避免与用户正在运行的客户端抢锁。"""
    return (os.environ.get("BOTCABIN_SHELL_MUTEX") or "").strip() \
        or "Local\\BotCabinDesktopShell"


def _mutex() -> bool:
    """单实例锁。更新重启时新壳可能比旧壳早几百毫秒启动: 等旧壳释放,
    而不是直接退出(否则旧壳退出后就没壳了 —— 2026-12-15 实测)。
    旧壳若是关窗后驻留托盘(2026-12-31): 第一次撞锁就写「唤回窗口」命令,
    不让二次启动的用户干等 15 秒才看到窗口。"""
    kernel32 = ctypes.windll.kernel32
    deadline = time.time() + 15.0
    while True:
        h = kernel32.CreateMutexW(None, False, _mutex_name())
        if not h:
            return True
        if kernel32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
            _MUTEX.append(h)
            return True
        try:
            kernel32.CloseHandle(h)
        except Exception:
            pass
        if not _SIGNALLED:
            _SIGNALLED.append(1)
            _signal_show()
        if time.time() >= deadline:
            return False
        time.sleep(0.3)


def bridge_alive(timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _bridge_http_json(method: str, path: str, payload: dict | None = None,
                      timeout: float = 2.0) -> dict | None:
    """访问本机桥的固定端点（只认 127.0.0.1 与 /api/ 路径，不跟随重定向）。"""
    if not path.startswith("/api/") or "://" in path:
        return None
    try:
        import http.client
        import json as _json
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
        headers = {}
        body = None
        if method != "GET":
            body = _json.dumps(payload or {}).encode("utf-8")
            headers = {"Content-Type": "application/json",
                       "X-Requested-With": "xiaozhi-local"}
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        if resp.status != 200:
            return None
        data = _json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _effective_root() -> Path:
    """数据根：默认与壳同根；继承旧桥的数据根时以环境变量为准。"""
    env = (os.environ.get("XIAOZHI_BRIDGE_ROOT") or "").strip()
    return Path(env) if env else ROOT


def _local_code_stamp() -> str:
    """按正在运行的脚本+控制台资源算指纹（不带 root 参数，桥与壳口径一致）。"""
    try:
        import build_stamp
        return build_stamp.code_stamp()
    except Exception:
        return ""


def _old_bridge_root() -> str:
    """识别旧桥的数据根：优先 /api/bridge-info，老桥则看进程命令行里的脚本位置。"""
    info = _bridge_http_json("GET", "/api/bridge-info", timeout=1.5) or {}
    root = str(info.get("root") or "").strip()
    if root and Path(root).is_dir():
        return root
    import re
    for pid in _port_pids_win():
        cmd = _pid_cmdline_win(pid) or ""
        m = re.search(r'"([^"]*[\\/]configure_token\.py)"', cmd)
        if not m:
            continue
        p = Path(m.group(1))
        if p.is_file() and p.parent.parent.is_dir():
            return str(p.parent.parent)
    return ""


def _inherit_bridge_root() -> str:
    """沿用已在跑的旧桥的数据根（如源码模式）：否则换桥瞬间任务历史/配置会
    「消失」（两套根目录数据不同）。仅当未显式指定根且旧根有效时生效。"""
    if (os.environ.get("XIAOZHI_BRIDGE_ROOT") or "").strip():
        return ""
    old = _old_bridge_root()
    if old and Path(old).resolve() != ROOT.resolve():
        os.environ["XIAOZHI_BRIDGE_ROOT"] = old
        return old
    return ""


def _busy_task_ids() -> list:
    """当前仍在跑的任务（读 task_state.json，不启动任务模块也无副作用）。"""
    try:
        import json as _json
        p = _effective_root() / "data" / "task_state.json"
        data = _json.loads(p.read_text(encoding="utf-8"))
        tasks = data.get("tasks") if isinstance(data, dict) else {}
        vals = tasks.values() if isinstance(tasks, dict) else (tasks or [])
        busy = {"running", "dispatching", "queued", "pending"}
        return [str(t.get("task_id") or "") for t in vals
                if isinstance(t, dict) and str(t.get("status") or "") in busy]
    except Exception:
        return []


def _port_pids_win() -> list:
    """用 netstat 找出监听 127.0.0.1:PORT 的 PID（只读，不杀进程）。"""
    try:
        r = subprocess.run(["netstat", "-ano", "-p", "tcp"],
                           capture_output=True, text=True, encoding="gbk",
                           errors="replace", timeout=8)
    except Exception:
        return []
    out = []
    needle = "127.0.0.1:%d" % PORT
    for line in (r.stdout or "").splitlines():
        parts = line.split()
        if (len(parts) >= 5 and parts[0].upper() == "TCP"
                and parts[1] == needle and "LISTENING" in line.upper()):
            try:
                out.append(int(parts[-1]))
            except ValueError:
                pass
    return out


def _pid_cmdline_win(pid: int) -> str:
    """只读查询进程命令行：确认要停的确实是 BotCabin 自己的桥。"""
    try:
        ps = ("(Get-CimInstance Win32_Process -Filter 'ProcessId=%d')"
              ".CommandLine" % int(pid))
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=15)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _stop_stale_bridge() -> bool:
    """停掉旧代码的桥。新桥有 /api/bridge/shutdown；老桥没这端点时按端口 PID
    结束，但仅限命令行里带 configure_token / --bridge 的本机桥进程（不碰其它应用）。"""
    info = _bridge_http_json("GET", "/api/bridge-info", timeout=1.5)
    if info is not None:
        _bridge_http_json("POST", "/api/bridge/shutdown", {}, timeout=3.0)
    else:
        for pid in _port_pids_win():
            cmd = (_pid_cmdline_win(pid) or "").lower()
            if "configure_token" in cmd or "--bridge" in cmd:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, text=True, shell=False,
                               timeout=15)
    deadline = time.time() + 8.0
    while time.time() < deadline:
        if not bridge_alive(timeout=0.3):
            return True
        time.sleep(0.25)
    return not bridge_alive(timeout=0.3)


def ensure_fresh_bridge(bridge_state: dict) -> subprocess.Popen | None:
    """确保 8877 上跑的是与当前代码一致的桥（时序上旧桥反而被新壳复用，
    新功能全部不生效）。旧桥且空闲时立即替换；有任务在跑时不动它，标记
    stale_busy 由后台线程等空闲后再换。"""
    if not bridge_alive():
        bridge_state["own"] = start_bridge()
        return bridge_state.get("own")
    inherited = _inherit_bridge_root()
    if inherited:
        bridge_state["inherited_root"] = inherited
    want = _local_code_stamp()
    info = _bridge_http_json("GET", "/api/bridge-info", timeout=1.5)
    if info is None:
        stale = True  # 没有 bridge-info 的桥一定是旧版本
    else:
        stale = bool(want) and str(info.get("stamp") or "") != want
    if not stale:
        return None
    busy = _busy_task_ids()
    if busy:
        bridge_state["stale_busy"] = True
        return None
    bridge_state["replacing"] = True
    try:
        _stop_stale_bridge()
        bridge_state["own"] = start_bridge()
        now = _bridge_http_json("GET", "/api/bridge-info", timeout=1.5) or {}
        if want and str(now.get("stamp") or "") == want:
            bridge_state["replaced"] = True
        return bridge_state.get("own")
    finally:
        bridge_state["replacing"] = False


def _replace_bridge_when_idle(bridge_state: dict, on_done=None,
                              poll: float = 5.0) -> None:
    """有任务在跑时不重启桥；任务空了再自动换新桥（避免中途杀任务）。"""
    def _loop():
        for _ in range(720):  # 最多等 1 小时
            time.sleep(poll)
            if bridge_state.get("quitting"):
                return
            if _busy_task_ids():
                continue
            want = _local_code_stamp()
            bridge_state["replacing"] = True
            try:
                _stop_stale_bridge()
                bridge_state["own"] = start_bridge()
                now = _bridge_http_json("GET", "/api/bridge-info", timeout=1.5) or {}
                if want and str(now.get("stamp") or "") == want:
                    bridge_state["replaced"] = True
                    bridge_state["stale_busy"] = False
                    try:
                        if on_done:
                            on_done()
                    except Exception:
                        pass
                return
            finally:
                bridge_state["replacing"] = False
    threading.Thread(target=_loop, daemon=True, name="bridge-refresh").start()


def _pythonw() -> str:
    rt = ROOT / "runtime" / "pythonw.exe"
    if rt.is_file():
        return str(rt)
    exe = Path(sys.executable)
    cand = exe.with_name("pythonw.exe")
    return str(cand if cand.is_file() else exe)


def start_bridge() -> subprocess.Popen | None:
    if bridge_alive():
        return None
    script = ROOT / "scripts" / "configure_token.py"
    if getattr(sys, "frozen", False):
        # 单文件 exe: 用自身 + --bridge 起桥(launcher 里分流)
        cmd = [sys.executable, "--bridge", "--no-browser", "--port", str(PORT)]
    else:
        cmd = [_pythonw(), str(script), "--no-browser", "--port", str(PORT)]
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    p = subprocess.Popen(
        cmd, cwd=str(ROOT), creationflags=flags,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL)
    for _ in range(40):
        time.sleep(0.25)
        if bridge_alive():
            break
    return p


def _tray_image():
    from PIL import Image, ImageDraw
    mark = ROOT / "assets" / "mark-128.png"
    if mark.is_file():
        try:
            return Image.open(mark).convert("RGBA")
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([5, 5, 59, 59], radius=15, fill=(184, 115, 51, 255))
    d.rectangle([20, 20, 44, 44], fill=(255, 250, 240, 255))
    return img


def _edge_fallback() -> bool:
    for exe in EDGE_CANDIDATES:
        if exe.is_file():
            profile = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                       / "BotCabin" / "shell-profile")
            profile.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([str(exe), "--app=" + URL,
                              "--window-size=%d,%d" % (WIN_W, WIN_H),
                              "--user-data-dir=" + str(profile)], close_fds=True)
            return True
    return False


def check_update() -> str:
    """托盘「检查更新」: 优先问本机桥(与设置页同一条链), 失败再看本地清单。"""
    try:
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=8)
        conn.request("GET", "/api/update/check")
        raw = conn.getresponse().read()
        conn.close()
        import json
        j = json.loads(raw.decode("utf-8"))
        if j.get("has_update"):
            return "发现新版本 %s（设置 → 软件更新）" % j.get("latest", "?")
        return j.get("message") or "已是最新版本"
    except Exception:
        pass
    import json
    p = ROOT / "update" / "manifest.json"
    if not p.is_file():
        return "尚未配置更新源"
    try:
        import brand
        m = json.loads(p.read_text(encoding="utf-8-sig"))
        cur = brand.version()
        return ("发现新版本 " + m.get("version", "?")) \
            if m.get("version") and m.get("version") != cur else "已是最新版本"
    except Exception as e:
        return "更新清单读取失败: %s" % str(e)[:60]


def _should_hide_to_tray(resident: bool, is_quitting: bool) -> bool:
    """点 × 时是否应隐藏到托盘（取消关闭）：驻留开启且当前不在退出流程中。"""
    return bool(resident) and not is_quitting


def _is_tray_launch(argv=None) -> bool:
    """开机自启(`--tray`): 静默启动到托盘，不弹窗口。"""
    args = list(sys.argv[1:] if argv is None else argv)
    return "--tray" in args or "--hidden" in args


def _system_shutting_down() -> bool:
    """Windows 正在关机/注销(SM_SHUTTINGDOWN)时不能拦截关窗, 否则会被系统
    标记成「阻止关机的程序」; 桥与调度随会话一起结束即可。"""
    try:
        return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))
    except Exception:
        return False


def main() -> int:
    tray_mode = _is_tray_launch()
    if not _mutex():
        # 已有壳在跑(多半正缩在托盘): _mutex 已发「唤回窗口」命令, 这里静默退出
        return 0
    bridge_state: dict = {}
    own_bridge = ensure_fresh_bridge(bridge_state)
    if bridge_state.get("replaced"):
        try:
            import logging
            logging.info("stale bridge replaced with fresh code")
        except Exception:
            pass

    window = None
    quitting = threading.Event()
    try:
        import webview
        window = webview.create_window("BotCabin", URL, width=WIN_W,
                                       height=WIN_H, min_size=(900, 600),
                                       hidden=tray_mode)
    except Exception:
        window = None

    def _reload_page_after_bridge_refresh():
        try:
            if window is not None:
                window.load_url(URL)
        except Exception:
            pass

    if bridge_state.get("stale_busy"):
        try:
            import logging
            logging.info("stale bridge has active tasks; waiting idle to replace")
        except Exception:
            pass
        _replace_bridge_when_idle(bridge_state,
                                  on_done=_reload_page_after_bridge_refresh)

    def _show_window() -> None:
        """把窗口显示并还原到前台(托盘「打开控制台」/ 第二次启动 都走这里)。"""
        if window is None:
            _edge_fallback()
            return
        try:
            window.show()
            window.restore()
        except Exception:
            pass

    hidden_hinted = threading.Event()

    def _tray_hint_when_ready(tray_ref: list) -> None:
        """缩到托盘后只提示一次: 告诉用户程序仍在后台、怎么唤回、怎么退出。"""
        icon = None
        for _ in range(50):  # 托盘线程可能还没起来, 最多等 10s
            if tray_ref:
                icon = tray_ref[0]
                break
            time.sleep(0.2)
        if icon is None:
            return
        for _ in range(5):
            try:
                icon.notify("BotCabin 已缩到托盘，仍在后台运行；双击托盘图标打开，右键「退出」可完全退出。",
                            "BotCabin")
                return
            except Exception:
                time.sleep(0.5)

    def _on_closing():
        """点 × : 默认隐藏到托盘并取消关闭; 用户在设置里关掉「关窗驻留」、
        正在退出、或系统正在关机/注销时才放行。"""
        if _system_shutting_down():
            return True
        try:
            import shell_prefs
            resident = shell_prefs.close_to_tray()
        except Exception:
            resident = True
        if not _should_hide_to_tray(resident, quitting.is_set()):
            return True
        try:
            window.hide()
        except Exception:
            return True
        if not hidden_hinted.is_set():
            hidden_hinted.set()
            threading.Thread(target=_tray_hint_when_ready, args=(tray_ref,),
                             daemon=True, name="tray-hint").start()
        return False

    tray_ref: list = []
    if window is not None:
        try:
            window.events.closing += _on_closing
        except Exception:
            pass

    def quit_app(icon=None):
        quitting.set()
        bridge_state["quitting"] = True
        try:
            if window is not None:
                window.destroy()
        except Exception:
            pass
        try:
            if icon is not None:
                icon.stop()
        except Exception:
            pass
        _own = bridge_state.get("own")
        if _own is not None:
            _own.terminate()

    # 桥由本壳拉起时, 桥退出(更新替换/异常)后本壳也退出 —— 否则旧壳占着
    # 单实例锁, 更新器拉起的新壳进不来, 控制台会失联(2026-12-15 实测)。
    def _bridge_guard():
        time.sleep(4)
        misses = 0
        while not quitting.is_set():
            if bridge_state.get("replacing"):
                misses = 0
                time.sleep(0.4)
                continue
            if bridge_alive(timeout=0.5):
                misses = 0
            else:
                misses += 1
                if misses >= 2:
                    try:
                        import logging
                        logging.info("bridge lost; exiting shell for update/restart")
                    except Exception:
                        pass
                    quitting.set()
                    try:
                        if window is not None:
                            window.destroy()
                    except Exception:
                        pass
                    try:
                        _own_g = bridge_state.get("own")
                        if _own_g is not None:
                            _own_g.terminate()
                    except Exception:
                        pass
                    time.sleep(0.3)
                    import os as _os
                    _os._exit(0)
            time.sleep(0.4)

    threading.Thread(target=_bridge_guard, daemon=True,
                     name="bridge-guard").start()

    def start_tray():
        try:
            import pystray
        except Exception:
            return

        def act_open(icon, item):
            _show_window()

        def act_update(icon, item):
            try:
                icon.notify(check_update(), "BotCabin 更新")
            except Exception:
                pass

        def act_status(icon, item):
            icon.title = "BotCabin · 桥" + ("在线" if bridge_alive() else "离线")

        icon = pystray.Icon(
            "BotCabin", _tray_image(), "BotCabin · 桥在线",
            menu=pystray.Menu(
                pystray.MenuItem("打开控制台", act_open, default=True),
                pystray.MenuItem("检查更新", act_update),
                pystray.MenuItem("状态", act_status),
                pystray.MenuItem("退出", lambda i, it: quit_app(i)),
            ))
        tray_ref.append(icon)
        # 任务完成/失败/需处理: 桥写 data/tray_notify.jsonl, 这里轮询弹托盘气泡
        def _tray_notify_loop(icon):
            import tray_notify
            q = _effective_root() / "data" / "tray_notify.jsonl"
            # 启动前积压的旧通知不再弹(避免一开壳爆一串历史)；之后用 (ts,id)
            # 游标读取新记录，队列轮换/截断不会把旧通知整批重放。
            try:
                cursor = tray_notify.latest_key(q)
            except Exception:
                cursor = None
            while True:
                time.sleep(2.0)
                try:
                    records, cursor = tray_notify.read_new(q, cursor)
                    if not records:
                        continue
                    # 一次最多弹最近 5 条，避免积压后刷屏；展示前再做一次脱敏，
                    # 兼容旧格式队列里残留的历史路径/正文。
                    for rec in records[-5:]:
                        msg = tray_notify.sanitize_message(
                            rec.get("message") or "")
                        title = tray_notify.sanitize_message(
                            rec.get("title") or "BotCabin", 60)
                        icon.notify(msg, title or "BotCabin")
                except Exception:
                    continue

        threading.Thread(target=_tray_notify_loop, args=(icon,),
                         daemon=True, name="tray-notify").start()
        icon.run()

    threading.Thread(target=start_tray, daemon=True, name="tray").start()

    # 第二次启动 EXE 写入的「唤回窗口」命令: 轮询队列文件(先看 mtime, 空闲时零解析)
    def _cmd_loop():
        try:
            import shell_prefs
        except Exception:
            return
        cursor = time.time()
        last_mtime = 0.0
        while not quitting.is_set():
            time.sleep(1.0)
            try:
                q = shell_prefs.CMD_QUEUE
                try:
                    mt = q.stat().st_mtime
                except OSError:
                    continue
                if mt == last_mtime:
                    continue
                last_mtime = mt
                cmds = shell_prefs.read_cmds(cursor)
                if not cmds:
                    continue
                cursor = max(c["ts"] for c in cmds)
                shell_prefs.prune_cmds(cursor)
                if any(c["cmd"] == "show" for c in cmds):
                    _show_window()
            except Exception:
                continue

    threading.Thread(target=_cmd_loop, daemon=True, name="shell-cmd").start()

    if window is not None:
        try:
            webview.start()
        except Exception as e:
            # 某些会话(如 VM/PowerShell Direct 的非交互身份)WebView2 起不来,
            # 退回 Edge app 窗口, 但桥和托盘继续跑, 不让进程直接退出。
            try:
                import logging
                logging.exception("webview failed: %s", e)
            except Exception:
                pass
            if tray_mode:
                # 自启静默模式: 不弹 Edge 窗口, 托盘与桥继续跑; 用户点托盘再开
                while not quitting.is_set():
                    time.sleep(0.5)
            elif _edge_fallback():
                try:
                    while True:
                        time.sleep(3600)
                except KeyboardInterrupt:
                    pass
        finally:
            quit_app()
    else:
        if tray_mode:
            while not quitting.is_set():
                time.sleep(0.5)
            return 0
        if not _edge_fallback():
            print("未找到 WebView2/Edge/Chrome")
            return 2
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            quit_app()
    return 0


if __name__ == "__main__":
    sys.exit(main())
