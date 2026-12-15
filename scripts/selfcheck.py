# -*- coding: utf-8 -*-
"""selfcheck.py —— BotCabin 一键体检库(纯只读,零风险)。

三个表面共用同一套检查:
  1. 设置页 /api/selfcheck(渲染待办清单+红绿灯)
  2. CLI: python selfcheck.py          (人类可读)
  3. CLI: python selfcheck.py --json   (Agent 可读——WB 装完自查用)

原则:扫描纯只读(文件/注册表/进程表),每项给 状态+证据+能否页面修复;
平台项(信任)与重装项如实标注"不可自动"。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import task_queue  # noqa: E402

HOME = Path(os.path.expanduser("~"))
TARGET = Path(os.environ.get("BOTCABIN_ROOT")
              or os.environ.get("XIAOZHI_BRIDGE_ROOT")
              or (HOME / "botcabin"))
# 兼容旧版安装目录(升级迁移前)
if not TARGET.exists() and (HOME / "xiaozhi-bridge").exists() \
        and not os.environ.get("BOTCABIN_ROOT"):
    TARGET = HOME / "xiaozhi-bridge"
DATA = TARGET / "data"
STATUS_FILE = DATA / "status.json"
INBOX = DATA / "inbox.json"
RUN_KEYS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


def _real_desktop() -> Path:
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEYS, 0, winreg.KEY_READ)
        with k:
            v, _ = winreg.QueryValueEx(k, "Desktop")
        p = Path(os.path.expandvars(v))
        if p.is_dir():
            return p
    except OSError:
        pass
    d = HOME / "Desktop"
    return d if d.is_dir() else Path.home() / "Desktop"


def _status() -> dict:
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _fresh(st: dict, sec: int = 120) -> bool:
    try:
        return time.time() - st.get("updated_ts", 0) < sec
    except Exception:
        return False


def _relay_alive() -> bool:
    """锁探测:守护启动时持有 data/relay.lock;锁被占=有活进程,能锁上=无进程。
    比 status 新鲜度准确(强制杀进程后状态残留最长 ~2 分钟仍'新鲜')。"""
    import msvcrt
    lock_path = DATA / "relay.lock"
    if not lock_path.exists():
        return False
    try:
        fh = open(lock_path, "a+b")
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            return False  # 能锁上 = 没有活进程
        except OSError:
            return True   # 锁被占 = 守护活着
        finally:
            fh.close()
    except OSError:
        return False


def run_checks() -> list[dict]:
    items: list[dict] = []
    st = _status()

    def add(key, name, ok, detail, fixable, sev="core"):
        items.append({"key": key, "name": name, "ok": bool(ok),
                      "detail": str(detail)[:220], "fixable": bool(fixable),
                      "sev": sev, "ts": int(time.time())})

    # 0 Python 环境(一切的前提)
    v = f"{sys.version_info.major}.{sys.version_info.minor}"
    good = sys.version_info >= (3, 10)
    add("python", "Python 环境", good,
        f"Python {v}" + ("" if good else " —— 版本过低,需 3.10+;可让 WorkBuddy 执行: "
                         "winget install -e --id Python.Python.3.12"),
        False)

    # 1 部署
    relay = TARGET / "scripts" / "relay.py"
    add("deploy", "程序部署", relay.is_file(),
        str(TARGET) if relay.is_file() else "未安装——对设备说「帮我安装 WorkBuddy」", False)

    # 2 依赖
    try:
        import websockets  # noqa: F401
        add("deps", "运行依赖", True, "websockets 已安装", False)
    except Exception as e:
        add("deps", "运行依赖", False, str(e)[:80], False)

    # 3 配对
    cfg = {}
    try:
        cfg = json.loads((TARGET / "config.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    tun = (cfg.get("tunnel_url") or "").strip()
    ep = (cfg.get("mcp_endpoint") or "").strip()
    add("pair", "配对", bool(tun or ep),
        (tun or ep)[:60] or "未配对——对设备说「配对」拿码,或在下方填码", False)

    # 4 守护: 只有「已配对小智设备」时 relay 守护才必需。
    #   2026-12-13: 纯控制台/MCP 用户不需要 relay, 以前一律报红叉并提示
    #   「双击桌面启动 BotCabin 守护」(那个 bat 并不存在), 属于误导。
    fresh = _fresh(st, 120)
    if not (tun or ep):
        add("daemon", "设备守护", True,
            "未启用（当前用控制台 / MCP 入口，不需要设备守护；"
            "要用小智设备时在设置页配对后启动）", False)
    else:
        add("daemon", "设备守护", fresh,
            "运行中" if fresh else "未运行——设置页点「启动守护」", True)

    # 5 隧道: 同样只在配对后才需要
    if not (tun or ep):
        add("tunnel", "设备隧道", True,
            "未启用（控制台 / MCP 入口不需要隧道）", False)
    else:
        add("tunnel", "设备隧道", bool(st.get("connected")) and fresh,
            "已连上小智云端接口" if st.get("connected") and fresh else "未连接", False)

    # 8 登录自启(HKCU Run 键,由用户在配置页勾选「开机自动启动」写入)
    run_ok = False
    run_detail = "未设置——重启后需手动启动守护(设置页勾选「开机自动启动」即可)"
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                           winreg.KEY_READ)
        with k:
            hit = None
            for name in ("botcabin", "xiaozhi-bridge"):
                try:
                    winreg.QueryValueEx(k, name)
                    hit = name
                    break
                except FileNotFoundError:
                    pass
            if not hit:
                raise FileNotFoundError("no autostart key")
        run_ok = True
        run_detail = "已设置(重启后自动运行守护)"
    except FileNotFoundError:
        pass
    except OSError as e:
        run_detail = f"查询失败:{e}"[:100]
    add("autostart", "开机自启", run_ok, run_detail, True)

    # 9 桌面入口
    entry_new = _real_desktop() / "启动 BotCabin 守护.bat"
    entry_old = _real_desktop() / "启动小智守护.bat"
    entry = entry_new if entry_new.is_file() else entry_old
    add("desktop_entry", "桌面启动入口", entry.is_file(),
        str(entry) if entry.is_file() else "未创建", True)

    # 11 队列
    try:
        json.loads(INBOX.read_text(encoding="utf-8"))
        add("queue", "任务队列", True, "正常", False)
    except Exception as e:
        add("queue", "任务队列", not os.path.exists(INBOX),
            "空(正常)" if not os.path.exists(INBOX) else f"损坏:{e}", True)

    return items


def summary(items: list[dict]) -> dict:
    core = [i for i in items if i["sev"] == "core"]
    broken = [i["key"] for i in core if not i["ok"]]
    return {"total": len(items), "passed": len(core) - len(broken),
            "broken": broken, "all_ok": not broken}


def repair(key: str) -> dict:
    """体检分项修复:只做本地文件/配置类;平台项(信任)与重装项返回指引。"""
    import shutil
    import subprocess  # 函数级引入:daemon 分支共用

    if key == "connector":
        # v1 体系不再随包分发连接器执行件;本项仅在旧版安装体检时可能出现。
        return {"ok": False,
                "detail": "新版已移除连接器执行件;如需清理旧登记,运行 scripts\\uninstall.py"}

    if key == "desktop_entry":
        # 桌面启动入口修复:只放守护启动脚本(纯文件)。
        # autostart(开机自启)不属于可"一键修复"项:写 HKCU Run 键是持久化动作,
        # 只能由用户在配置页勾选「开机自动启动」完成。
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = pyw if pyw.exists() else Path(sys.executable)
        bat = TARGET / "启动 BotCabin 守护.bat"
        bat.write_text("@echo off\r\n" +
                       f'start "" "{exe}" "{TARGET / "scripts" / "relay.py"}"\r\n', encoding="utf-8")
        spot = _real_desktop()
        spot.mkdir(parents=True, exist_ok=True)
        shutil.copy2(bat, spot / "启动 BotCabin 守护.bat")
        return {"ok": True, "detail": "已创建:" + str(spot)}

    if key == "daemon":
        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = pyw if pyw.exists() else Path(sys.executable)
        subprocess.Popen([str(exe), str(TARGET / "scripts" / "relay.py")],
                         cwd=str(TARGET),
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        time.sleep(3)
        st = DATA / "status.json"
        try:
            d = json.loads(st.read_text(encoding="utf-8"))
            alive = time.time() - d.get("updated_ts", 0) < 30
        except Exception:
            alive = False
        return {"ok": alive,
                "detail": "守护已启动" if alive else "已尝试启动(若未运行请双击桌面「启动 BotCabin 守护」)"}

    if key == "queue":
        if INBOX.exists():
            shutil.copy2(INBOX, INBOX.with_suffix(".corrupt.bak"))
            INBOX.unlink()
        return {"ok": True, "detail": "队列已重置(原文件已备份)"}

    return {"ok": False, "detail": f"项目 {key} 不可自动修复——按页面指引操作"}


def _human(items: list[dict]) -> str:
    lines = []
    for i in items:
        mark = "✅" if i["ok"] else ("🟡" if i["sev"] == "opt" else "❌")
        fix = "  [可在设置页修复]" if i["fixable"] and not i["ok"] else ""
        lines.append(f"{mark} {i['name']}: {i['detail']}{fix}")
    return "\n".join(lines)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    its = run_checks()
    if "--json" in sys.argv:
        print(json.dumps({"items": its, "summary": summary(its)},
                         ensure_ascii=False, indent=1))
    else:
        print(_human(its))
        s = summary(its)
        core_n = len([i for i in its if i["sev"] == "core"])
        print(f"\n核心项 {s['passed']}/{core_n} 通过"
              + ("" if s["all_ok"] else "；未通过: " + ",".join(s["broken"])))
