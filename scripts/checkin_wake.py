# -*- coding: utf-8 -*-
"""checkin_wake.py —— 每日签到自动唤醒（beta.4 工程需求切片）。

目标：用户已安装且已登录、但客户端当前未运行时，定时签到不再直接放弃；
在安静模式下最小化拉起客户端 → 等待就绪 → 走签到的无 LLM 专用通道 → 记录结果。

安全边界：
  · 只在“已安装 + 登录态 confirmed + 当前未运行”时拉起；不拉起未登录应用，
    绝不点击登录/授权/权限弹窗；已运行但无 CDP 的应用不杀/不重启（避免丢用户现场）。
  · 拉起用 SW_SHOWMINNOACTIVE（7）：最小化、不抢前台焦点；全程占桌面锁。
  · 只调用 ui_checkin(quiet=True) 的专用 API/IPC/后台 CDP 路径，不走前台 UI 点击。
  · 启动后应用保留运行（最小化/后台），不强行 taskkill；后续任务可直接复用。
  · 不读取/记录凭据；结果只保留通道、奖励、错误摘要。
"""
from __future__ import annotations

import importlib
import subprocess
import time
from pathlib import Path

WAKE_AGENTS = ("workbuddy", "trae", "doubao", "doubaowork")
SW_SHOWMINNOACTIVE = 7


class WakeError(RuntimeError):
    """唤醒前置/启动失败（reason 进入 checkin_log 便于排查）。"""


def _module(agent: str):
    if agent == "workbuddy":
        return importlib.import_module("cdp_driver")
    if agent == "trae":
        return importlib.import_module("trae_driver")
    if agent == "doubao":
        return importlib.import_module("doubao_driver")
    if agent == "doubaowork":
        return importlib.import_module("doubaowork_driver")
    raise WakeError("unsupported_agent")


def _find_exe(agent: str) -> Path | None:
    try:
        mod = _module(agent)
        if agent == "workbuddy":
            return mod._find_wb_exe()
        if agent == "trae":
            return mod._find_trae_exe()
        return mod._find_doubao_exe()
    except Exception:
        return None


def _running(agent: str) -> bool:
    try:
        mod = _module(agent)
        if agent == "workbuddy":
            return bool(mod.wb_running())
        if agent == "trae":
            return bool(mod.trae_running())
        return bool(mod.doubao_running())
    except Exception:
        return False


def _login_state(agent: str) -> str:
    try:
        import login_probe
        return str(login_probe.detect_login(agent) or "unknown")
    except Exception:
        return "unknown"


def _quiet_checkin(agent: str) -> dict:
    try:
        import ui_checkin
        r = ui_checkin.ui_checkin(agent, quiet=True)
        return r if isinstance(r, dict) else {"ok": False, "error": "bad_checkin_result"}
    except Exception as e:
        return {"ok": False, "error": "checkin_exc:%s" % str(e)[:120]}


def _shell_exec_minimized(exe: Path, params: str) -> None:
    """ShellExecuteW + SW_SHOWMINNOACTIVE：新窗口最小化且不抢焦点。"""
    import ctypes
    rc = ctypes.windll.shell32.ShellExecuteW(
        None, "open", str(exe), params, None, SW_SHOWMINNOACTIVE)
    if rc <= 32:
        raise WakeError("launch_shell_rc=%s" % rc)


def _launch_minimized(agent: str) -> None:
    exe = _find_exe(agent)
    if not exe:
        raise WakeError("not_installed")
    if agent == "workbuddy":
        mod = _module(agent)
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
        si.wShowWindow = SW_SHOWMINNOACTIVE
        subprocess.Popen(
            [str(exe), "--remote-debugging-port=%d" % mod.CDP_PORT],
            shell=False, startupinfo=si, close_fds=True)
        return
    if agent == "trae":
        mod = _module(agent)
        try:
            mod.TRAE_WORKSPACE.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        params = '--remote-debugging-port=%d "%s"' % (
            mod.TRADE_PORT, mod.TRAE_WORKSPACE)
        _shell_exec_minimized(exe, params)
        return
    mod = _module(agent)
    port = getattr(mod, "DOUBAO_PORT", None)
    if port is None:
        try:
            port = mod._pf().port
        except Exception:
            port = None
    if port is None:
        raise WakeError("no_cdp_port")
    _shell_exec_minimized(exe, "--remote-debugging-port=%d" % int(port))


def _wait_ready(agent: str, timeout: float = 35.0) -> bool:
    """等客户端就绪（仅只读探测；不置前/不点击）；就绪返回 True。"""
    deadline = time.time() + max(1.0, float(timeout))
    mod = _module(agent)
    while time.time() < deadline:
        try:
            cdp = bool(mod.cdp_alive())
            if cdp:
                if agent == "workbuddy":
                    if mod._has_wb_window():
                        try:
                            mod._wait_page_ready()
                        except Exception:
                            pass
                        return True
                elif agent == "trae":
                    if mod._wait_page_ready(15.0):
                        try:
                            mod._mark_ws()
                        except Exception:
                            pass
                        return True
                else:
                    if mod._find_main_hwnd():
                        time.sleep(4.0)
                        return True
        except Exception:
            pass
        time.sleep(2.0)
    return False


def _reload_page(agent: str) -> None:
    """后台 CDP 重载当前页（仅用于刚被我们拉起的豆包系，刷新 /alice/ 签名 query）。"""
    if agent not in ("doubao", "doubaowork"):
        return
    import asyncio
    import json as _json
    import websockets
    mod = _module(agent)

    async def _go():
        url = mod._chat_url()
        async with websockets.connect(url, open_timeout=10,
                                      max_size=10 * 1024 * 1024) as ws:
            await ws.send(_json.dumps({"id": 1, "method": "Page.reload",
                                       "params": {"ignoreCache": True}}))
            try:
                await asyncio.wait_for(ws.recv(), timeout=5)
            except Exception:
                pass

    asyncio.run(_go())


_DOUBAO_RETRY_MARKERS = (
    "no_alice_entries", "get_fail_all_queries", "not_checked_all_queries",
    "not_checked", "empty", "710010702", "bad_json")


def wake_and_checkin(agent: str, wait_timeout: float = 35.0) -> dict:
    """尝试先安静签到；未运行且已安装+登录确认时最小化拉起后再签。

    返回 dict；新增字段 woke/launched/wake_seconds/skip_reason。
    """
    t0 = time.time()
    agent = str(agent or "").strip().lower()
    if agent not in WAKE_AGENTS:
        return {"ok": False, "error": "unsupported_agent", "woke": False, "launched": False}

    # 1) 先走现有安静通道（WorkBuddy billing 等无需窗口也能成功）
    first = _quiet_checkin(agent)
    if first.get("ok"):
        first.setdefault("woke", False)
        first.setdefault("launched", False)
        return first
    # 只有“未运行/安静通道不支持”才进入拉起流程；其他错误（网络/解析/驱动异常等）
    # 原样返回，不能因为 quiet 失败就贸然拉起客户端。
    _first_err = str(first.get("error") or first.get("err")
                     or first.get("reason") or "").lower()
    if not any(m in _first_err for m in ("not_running", "quiet_unsupported")):
        out = dict(first)
        out.setdefault("woke", False)
        out.setdefault("launched", False)
        out.setdefault("skip_reason", "first_error_not_wakeable")
        return out

    # 2) 已运行但不具备 CDP/页面：不杀不重启（避免丢用户当前工作）
    if _running(agent):
        out = dict(first)
        out.update({"woke": False, "launched": False, "skip_reason": "already_running"})
        out.setdefault("error", "running_not_ready")
        return out

    # 3) 未安装/未登录确认：不拉起，绝不把用户带到登录弹窗
    if not _find_exe(agent):
        return {"ok": False, "error": "not_installed", "woke": False,
                "launched": False, "detail": first}
    login_state = _login_state(agent)
    if login_state != "confirmed":
        return {"ok": False, "error": "login_required" if login_state == "required"
                else "login_unknown", "login_state": login_state,
                "woke": False, "launched": False, "detail": first}

    # 4) 最小化拉起 → 等就绪 → 再走安静签到
    try:
        _launch_minimized(agent)
    except Exception as e:
        return {"ok": False, "error": "launch_failed: %s" % str(e)[:120],
                "woke": False, "launched": False, "detail": first}
    if not _wait_ready(agent, timeout=wait_timeout):
        return {"ok": False, "error": "launch_not_ready", "woke": False,
                "launched": True, "launch_left_running": True, "detail": first}
    second = _quiet_checkin(agent)
    second = dict(second) if isinstance(second, dict) else {
        "ok": False, "error": "bad_checkin_result"}
    second.update({"woke": True, "launched": True,
                   "wake_seconds": round(time.time() - t0, 1)})
    # 豆包系刚冷启动时 /alice/ 签名 query 可能还没生成/已过期：
    # 仅对“我们刚拉起”的窗口做一次后台刷新页面 + 重试（不置前、不点 UI）。
    if (not second.get("ok")) and agent in ("doubao", "doubaowork"):
        err_txt = str(second.get("err") or second.get("error") or "").lower()
        if any(mk in err_txt for mk in _DOUBAO_RETRY_MARKERS):
            try:
                _reload_page(agent)
                time.sleep(4.0)
                retry = _quiet_checkin(agent)
                retry = dict(retry) if isinstance(retry, dict) else {
                    "ok": False, "error": "bad_checkin_result"}
                retry.update({"woke": True, "launched": True,
                              "wake_reloaded": True,
                              "wake_seconds": round(time.time() - t0, 1)})
                if retry.get("ok"):
                    return retry
                second["reload_retry_error"] = retry.get("err") or retry.get("error")
            except Exception as e:
                second["reload_retry_error"] = str(e)[:120]
    if not second.get("ok"):
        second.setdefault("error", second.get("err") or first.get("error")
                          or first.get("err") or "checkin_failed_after_wake")
        second["launch_left_running"] = True
    return second
