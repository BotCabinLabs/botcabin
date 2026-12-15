# -*- coding: utf-8 -*-
"""verify_install.py —— 安装自检(装完/排障时回答"到底装好了没")。

与 selfcheck(运行期体检)不同: 本脚本只验证**安装产物与系统注册项**:
  Python/依赖、控制台构建产物、数据目录可写、配置/配对状态、开机自启键、
  控制台服务可达、relay 状态、首次扫描缓存、桌面快捷方式、内置运行时。

用法:
  python scripts/verify_install.py            # 自检当前安装
  python scripts/verify_install.py --wait 10  # 等服务起来再查(安装器用)
  --root <目录>                                # 指定安装根(默认本脚本上级)
级别: PASS / WARN(可继续但建议处理) / FAIL(安装不完整)。
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8877


def _read_json(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def _run_key_values() -> dict:
    try:
        import winreg
        out = {}
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Run")
        with k:
            for name in ("botcabin", "botcabin-console",
                         "xiaozhi-bridge", "xiaozhi-bridge-console"):
                try:
                    out[name] = winreg.QueryValueEx(k, name)[0]
                except FileNotFoundError:
                    pass
        return out
    except OSError:
        return {}


def _http_status(timeout: float = 3.0):
    try:
        conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
        conn.request("GET", "/api/status")
        r = conn.getresponse()
        body = r.read().decode("utf-8", "replace")
        conn.close()
        return r.status, _read_json_str(body)
    except Exception as e:
        return None, {"err": str(e)[:120]}


def _read_json_str(s: str):
    try:
        return json.loads(s)
    except Exception:
        return {}


def _desktop() -> Path:
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion"
                           r"\Explorer\User Shell Folders")
        with k:
            v = winreg.QueryValueEx(k, "Desktop")[0]
        p = Path(os.path.expandvars(v))
        if p.is_dir():
            return p
    except OSError:
        pass
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"


def run_checks(root: Path, wait_s: float = 0.0,
               allow_no_service: bool = False) -> list[dict]:
    checks: list[dict] = []

    def add(level, name, detail="", hint=""):
        checks.append({"level": level, "name": name,
                       "detail": str(detail)[:200], "hint": hint})

    # 1) Python 与依赖
    v = sys.version_info
    add("PASS" if v >= (3, 10) else "FAIL", "Python 版本",
        "%d.%d.%d" % (v[0], v[1], v[2]),
        "需要 3.10+;离线包用户请用包内 runtime")
    try:
        import websockets
        add("PASS", "websockets 依赖", getattr(websockets, "__version__", "?"))
    except Exception as e:
        add("FAIL", "websockets 依赖", e, "重新安装或 pip install websockets==12.0")

    # 2) 安装产物
    idx = root / "console" / "dist" / "index.html"
    add("PASS" if idx.is_file() else "FAIL", "控制台构建产物",
        str(idx), "缺少 console/dist:重新解压完整包或 npm run build")
    assets = root / "console" / "dist" / "assets"
    n_assets = len(list(assets.glob("*"))) if assets.is_dir() else 0
    add("PASS" if n_assets else "FAIL", "控制台静态资源", "%d 个文件" % n_assets)
    for must in ("scripts/configure_token.py", "scripts/relay.py",
                 "scripts/agent_router.py", "scripts/mcp_server.py"):
        p = root / must
        add("PASS" if p.is_file() else "FAIL", "核心文件 " + must, str(p))

    # 3) 数据目录可写
    try:
        d = root / "data"
        d.mkdir(parents=True, exist_ok=True)
        probe = d / "_install_probe.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("PASS", "数据目录可写", str(d))
    except OSError as e:
        add("FAIL", "数据目录可写", e, "检查目录权限/杀软拦截")

    # 4) 配置状态(无设备 = 无配置也合法)
    cfg = _read_json(root / "config.json", {}) or {}
    has_ep = bool((cfg.get("tunnel_url") or "").strip()
                  or (cfg.get("mcp_endpoint") or "").strip())
    if has_ep:
        add("PASS", "接入配置", "已配置接入点")
    else:
        add("WARN", "接入配置",
            "未配置(没有小智设备时正常;控制台/MCP 入口可用)",
            "要语音入口:设置页配对或填接入点")

    # 5) 开机自启(必须指向本次安装目录, 否则是别的安装残留)
    rk = _run_key_values()
    def _points_here(name: str) -> bool:
        return str(root).lower() in str(rk.get(name) or "").lower()
    if "botcabin-console" not in rk and "xiaozhi-bridge-console" not in rk:
        add("WARN", "开机自启(控制台/签到)", "未注册",
            "可在控制台「设置」开启")
    elif _points_here("botcabin-console") or _points_here("xiaozhi-bridge-console"):
        add("PASS", "开机自启(控制台/签到)", "已注册且指向本安装")
    else:
        add("WARN", "开机自启(控制台/签到)", "已注册但指向其他安装目录",
            "重跑本目录的安装器覆盖自启项")
    if has_ep:
        if "botcabin" not in rk and "xiaozhi-bridge" not in rk:
            add("WARN", "开机自启(语音守护)", "未注册")
        elif _points_here("botcabin") or _points_here("xiaozhi-bridge"):
            add("PASS", "开机自启(语音守护)", "已注册且指向本安装")
        else:
            add("WARN", "开机自启(语音守护)", "已注册但指向其他安装目录")
    else:
        add("WARN", "开机自启(语音守护)", "无接入点,未注册属正常")

    # 6) 控制台服务可达(可等待); 并确认 8877 跑的就是本安装
    st, body = None, {}
    deadline = time.time() + max(0.0, wait_s)
    while True:
        st, body = _http_status()
        if st == 200 or time.time() >= deadline:
            break
        time.sleep(1)
    if st == 200 and isinstance(body, dict):
        add("PASS", "控制台服务", "GET /api/status 200")
        live_root = str(body.get("install_dir") or "")
        try:
            same = Path(live_root).resolve() == root.resolve()
        except Exception:
            same = False
        if live_root and not same:
            add("WARN", "控制台实例归属",
                "127.0.0.1:8877 运行的是另一个安装: %s" % live_root,
                "多份安装请停掉旧的,或用其自己的端口/快捷方式")
        else:
            add("PASS", "控制台实例归属", "8877 正是本安装")
        add("PASS" if body.get("mcp_server") else "WARN",
            "MCP 入口路径", body.get("mcp_server") or "未提供")
        if body.get("autostart"):
            a = body["autostart"]
            add("PASS" if (a.get("console") or a.get("relay")) else "WARN",
                "自启状态(服务端读取)",
                "relay=%s console=%s" % (a.get("relay"), a.get("console")))
    else:
        if allow_no_service:
            add("WARN", "控制台服务",
                "未启动(验收模式: --no-launch)",
                "正式安装会启动服务;此处跳过可达性判定")
        else:
            add("FAIL", "控制台服务", "127.0.0.1:%d 不可达" % PORT,
                "双击桌面「打开控制台」,或查看 data/bridge.log")

    # 7) relay 状态
    status = _read_json(root / "data" / "status.json", {}) or {}
    fresh = time.time() - float(status.get("updated_ts") or 0) < 120
    if has_ep:
        if status.get("connected") and fresh:
            add("PASS", "语音守护连接", "已连接")
        else:
            add("WARN", "语音守护连接", "未连接",
                "设置页点「启动语音入口」,或双击「启动 BotCabin 守护」")
    else:
        add("WARN", "语音守护连接", "无接入点, 未运行属正常")

    # 8) 首次扫描缓存
    scan = _read_json(root / "data" / "agent_scan_cache.json", {}) or {}
    ts = float(scan.get("ts") or 0)
    if ts and (time.time() - ts) < 8 * 86400:
        add("PASS", "本机 AI 应用扫描",
            "发现 %d 个候选(缓存 %s)" % (
                len(scan.get("candidates") or []),
                time.strftime("%m-%d %H:%M", time.localtime(ts))))
    else:
        add("WARN", "本机 AI 应用扫描", "无缓存或已过期",
            "打开控制台「插件中心」点一次扫描")

    # 9) 桌面快捷方式
    desk = _desktop()
    lnk = desk / "打开控制台.lnk"
    old = desk / "配置小智接入点.lnk"
    add("PASS" if (lnk.exists() or old.exists()) else "WARN",
        "桌面快捷方式", str(lnk if lnk.exists() else old),
        "重跑安装器可重建")

    # 10) 内置运行时(离线包)
    rt = root / "runtime" / "python.exe"
    add("PASS" if rt.is_file() else "WARN", "内置 Python 运行时",
        str(rt) if rt.is_file() else "未使用内置运行时(依赖系统 Python)",
        "离线完整包自带 runtime,不依赖系统环境")
    return checks


def summarize(checks: list[dict]) -> dict:
    return {
        "pass": sum(1 for c in checks if c["level"] == "PASS"),
        "warn": sum(1 for c in checks if c["level"] == "WARN"),
        "fail": sum(1 for c in checks if c["level"] == "FAIL"),
        "checks": checks,
    }


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    ap.add_argument("--wait", type=float, default=0.0)
    ap.add_argument("--allow-no-service", action="store_true",
                    help="验收模式: 不把未启动的控制台服务判为 FAIL")
    args = ap.parse_args()
    root = Path(args.root).resolve() if args.root else \
        Path(__file__).resolve().parent.parent
    checks = run_checks(root, wait_s=args.wait,
                        allow_no_service=args.allow_no_service)
    for c in checks:
        print("[%s] %s %s" % (c["level"], c["name"], c["detail"]))
        if c["hint"] and c["level"] != "PASS":
            print("       → " + c["hint"])
    s = summarize(checks)
    print("\n== 安装自检: PASS %d / WARN %d / FAIL %d =="
          % (s["pass"], s["warn"], s["fail"]))
    raise SystemExit(1 if s["fail"] else 0)


if __name__ == "__main__":
    main()
