# -*- coding: utf-8 -*-
"""desktop_shell.py —— BotCabin 客户端壳(Phase 1, 2026-12-14)。

优先 pywebview(WebView2) 原生窗口; 不可用时回退 Edge/Chrome --app。
  · 单实例; 先确保本机桥在跑(内置运行时优先);
  · 1120x720 原生窗口, 加载本地控制台(?client=1);
  · 托盘: 打开控制台 / 检查更新 / 状态 / 退出(只停自己拉起的桥)。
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
PORT = 8877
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


def _mutex() -> bool:
    """单实例锁。更新重启时新壳可能比旧壳早几百毫秒启动: 等旧壳释放,
    而不是直接退出(否则旧壳退出后就没壳了 —— 2026-12-15 实测)。"""
    kernel32 = ctypes.windll.kernel32
    deadline = time.time() + 15.0
    while True:
        h = kernel32.CreateMutexW(None, False, "Local\\BotCabinDesktopShell")
        if not h:
            return True
        if kernel32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
            _MUTEX.append(h)
            return True
        try:
            kernel32.CloseHandle(h)
        except Exception:
            pass
        if time.time() >= deadline:
            return False
        time.sleep(0.3)


def bridge_alive(timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=timeout):
            return True
    except OSError:
        return False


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


def main() -> int:
    if not _mutex():
        return 0
    own_bridge = start_bridge()

    window = None
    quitting = threading.Event()
    try:
        import webview
        window = webview.create_window("BotCabin", URL, width=WIN_W,
                                       height=WIN_H, min_size=(900, 600))
    except Exception:
        window = None

    def quit_app(icon=None):
        quitting.set()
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
        if own_bridge is not None:
            own_bridge.terminate()

    # 桥由本壳拉起时, 桥退出(更新替换/异常)后本壳也退出 —— 否则旧壳占着
    # 单实例锁, 更新器拉起的新壳进不来, 控制台会失联(2026-12-15 实测)。
    def _bridge_guard():
        time.sleep(4)
        misses = 0
        while not quitting.is_set():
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
                        if own_bridge is not None:
                            own_bridge.terminate()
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
            try:
                if window is not None:
                    window.show()
                else:
                    _edge_fallback()
            except Exception:
                pass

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
        # 任务完成/失败/需处理: 桥写 data/tray_notify.jsonl, 这里轮询弹托盘气泡
        def _tray_notify_loop(icon):
            import json
            q = TRAY_QUEUE_FILE
            # 从文件末尾开始: 启动前积压的旧通知不再弹(避免一开壳爆一串历史)
            try:
                pos = q.stat().st_size if q.is_file() else 0
            except Exception:
                pos = 0
            while True:
                time.sleep(2.0)
                try:
                    if not q.is_file():
                        continue
                    size = q.stat().st_size
                    if size < pos:          # 文件被轮换/截断
                        pos = 0
                    if size == pos:
                        continue
                    with open(q, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        chunk = f.read()
                        pos = f.tell()
                    for line in chunk.splitlines()[-5:]:
                        try:
                            rec = json.loads(line)
                        except Exception:
                            continue
                        icon.notify(rec.get("message") or "",
                                    rec.get("title") or "BotCabin")
                except Exception:
                    continue

        threading.Thread(target=_tray_notify_loop, args=(icon,),
                         daemon=True, name="tray-notify").start()
        icon.run()

    threading.Thread(target=start_tray, daemon=True, name="tray").start()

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
            if _edge_fallback():
                try:
                    while True:
                        time.sleep(3600)
                except KeyboardInterrupt:
                    pass
        finally:
            quit_app()
    else:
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
