# -*- coding: utf-8 -*-
"""login_probe.py —— 六个桌面 AI 客户端的自动登录态探测(只读, 不打印/不保存凭据)。

只读取本机客户端已经落盘的登录凭据元数据(不读取/不返回 token 明文、不联网):
  · WorkBuddy : ~/.workbuddy/auth/workbuddy-desktop.info (账号 + auth 过期时间)
  · CodeBuddy : %LOCALAPPDATA%/CodeBuddyExtension/Data/Public/auth/*codebuddy*.info
  · Trae CN   : ~/.trae-cn/trae-jwt-token (JWT exp, 仅解码 payload 的 exp)
  · 千问办公  : %APPDATA%/QwenWorkCN/auth-v2.dat / auth.dat (加密凭据存在且非空)
  · 豆包      : %LOCALAPPDATA%/Doubao/User Data/Default/Network/Cookies
                (只查 cookie 名/长度/过期时间, 不解密 value)
  · 豆包工作  : %LOCALAPPDATA%/DoubaoWork/User Data/Default/Network/Cookies
                (同上, 只查 cookie 元数据)

返回三态:
  confirmed —— 有有效登录凭据(未过期/可续期)
  required  —— 凭据明确过期/被清空(需要重新登录)
  unknown   —— 没有凭据或无法判断(不臆造结果)
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

_CHROME_EPOCH_OFFSET = 11644473600  # 1601-01-01 -> 1970-01-01 seconds


def _home() -> Path:
    return Path.home()


def _appdata_roots() -> list[Path]:
    out = []
    raw = os.environ.get("APPDATA")
    if raw:
        out.append(Path(raw))
    fallback = _home() / "AppData" / "Roaming"
    if fallback not in out:
        out.append(fallback)
    return out


def _localappdata_roots() -> list[Path]:
    out = []
    raw = os.environ.get("LOCALAPPDATA")
    if raw:
        out.append(Path(raw))
    fallback = _home() / "AppData" / "Local"
    if fallback not in out:
        out.append(fallback)
    return out


def _epoch_s(v) -> float:
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    if f <= 0:
        return 0.0
    if f > 1e11:  # milliseconds
        f /= 1000.0
    return f


def _probe_auth_info(path: Path) -> str:
    try:
        if not path.is_file():
            return "unknown"
        d = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return "unknown"
    if not isinstance(d, dict):
        return "unknown"
    auth = d.get("auth") if isinstance(d.get("auth"), dict) else {}
    acc = d.get("account") if isinstance(d.get("account"), dict) else {}
    has_account = bool(acc.get("uid") or acc.get("nickname") or acc.get("uin"))
    has_token = bool(auth.get("accessToken") or auth.get("access_token")
                     or auth.get("refreshToken") or auth.get("refresh_token"))
    if not has_account and not has_token:
        return "unknown"
    if acc.get("lastLogin") is False and not has_token:
        return "required"
    now = time.time()
    access_exp = _epoch_s(auth.get("expiresAt") or auth.get("expires_at"))
    refresh_exp = _epoch_s(auth.get("refreshExpiresAt")
                           or auth.get("refresh_expires_at"))
    if has_token:
        # refresh token 过期才需要重新登录; access token 过期但 refresh 有效
        # 仍算已登录(客户端会自动续期)。
        if refresh_exp and refresh_exp < now - 60:
            return "required"
        if access_exp and access_exp < now - 60 and not refresh_exp:
            return "required"
        if has_account or has_token:
            return "confirmed"
    return "unknown"


def _probe_workbuddy() -> str:
    paths = [_home() / ".workbuddy" / "auth" / "workbuddy-desktop.info"]
    for root in _localappdata_roots():
        p = (root / "CodeBuddyExtension" / "Data" / "Public" / "auth"
             / "workbuddy-desktop.info")
        if p not in paths:
            paths.append(p)
    saw_file = False
    for p in paths:
        if not p.is_file():
            continue
        saw_file = True
        st = _probe_auth_info(p)
        if st != "unknown":
            return st
    return "unknown" if saw_file else "required"


def _probe_workbuddy_ai() -> str:
    """国际版登录态元数据（只读过期时间/是否含账号，不输出凭据内容）。"""
    p = _home() / ".workbuddy-ai" / "auth" / "workbuddy-desktop-ai.info"
    if not p.is_file():
        return "required"
    st = _probe_auth_info(p)
    return st if st != "unknown" else "unknown"


def _probe_codebuddy() -> str:
    files = []
    for root in _localappdata_roots():
        adir = root / "CodeBuddyExtension" / "Data" / "Public" / "auth"
        try:
            files.extend(
                p for p in adir.glob("*.info")
                if not p.name.endswith(".observation.json")
                and ("codebuddy" in p.name.lower()
                     or "genie-ide" in p.name.lower()))
        except Exception:
            continue
    if not files:
        return "required"
    files.sort(key=lambda p: p.stat().st_mtime if p.is_file() else 0,
               reverse=True)
    for p in files:
        st = _probe_auth_info(p)
        if st != "unknown":
            return st
    return "unknown"


def _probe_trae() -> str:
    p = _home() / ".trae-cn" / "trae-jwt-token"
    try:
        if not p.is_file():
            return "required"
        tok = p.read_text(encoding="utf-8", errors="ignore").strip()
        if not tok:
            return "required"
        if tok.lower().startswith("bearer "):
            tok = tok[7:].strip()
        parts = tok.split(".")
        if len(parts) < 2:
            return "unknown"
        pad = "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + pad))
        exp = payload.get("exp") if isinstance(payload, dict) else None
        if isinstance(exp, (int, float)):
            return "required" if exp < time.time() - 60 else "confirmed"
        return "unknown"
    except Exception:
        return "unknown"


def _probe_qwenwork() -> str:
    for root in _appdata_roots():
        adir = root / "QwenWorkCN"
        for name in ("auth-v2.dat", "auth.dat"):
            try:
                p = adir / name
                if p.is_file() and p.stat().st_size > 64:
                    return "confirmed"
            except OSError:
                continue
    return "required"


def _probe_doubao_app(app_dir: str = "Doubao") -> str:
    try:
        import sqlite3
    except Exception:
        return "unknown"
    db = None
    for root in _localappdata_roots():
        cand = (root / app_dir / "User Data" / "Default"
                / "Network" / "Cookies")
        if cand.is_file():
            db = cand
            break
    if db is None:
        return "required"
    rows = []
    read_ok = False
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        try:
            uri = "file:" + db.resolve().as_posix() + suffix
            con = sqlite3.connect(uri, uri=True, timeout=1.5)
            try:
                rows = con.execute(
                    "select host_key, name, length(encrypted_value), "
                    "expires_utc from cookies "
                    "where lower(host_key) like '%doubao%'"
                ).fetchall()
            finally:
                con.close()
            read_ok = True
            break
        except Exception:
            rows = []
            continue
    if not read_ok:
        return "unknown"
    if not rows:
        return "required"
    names = {"sessionid", "sessionid_ss", "sid_tt", "sid_guard"}
    now_chrome = int((time.time() + _CHROME_EPOCH_OFFSET) * 1_000_000)
    for _host, name, elen, exp in rows:
        if str(name).lower() not in names:
            continue
        try:
            elen = int(elen or 0)
            exp = int(exp or 0)
        except (TypeError, ValueError):
            continue
        if elen > 0 and (exp == 0 or exp > now_chrome):
            return "confirmed"
    return "required"


def _probe_doubao() -> str:
    return _probe_doubao_app("Doubao")


def _probe_doubaowork() -> str:
    return _probe_doubao_app("DoubaoWork")


def _cdp_eval(port: int, js: str, picker, timeout: float = 1.4):
    """通过本机 CDP 只读执行 DOM/存储状态检查(失败返回 None)。"""
    try:
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=0.8)
        try:
            conn.request("GET", "/json/list")
            raw = conn.getresponse().read()
        finally:
            conn.close()
        pages = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    targets = [p for p in pages
               if p.get("webSocketDebuggerUrl") and p.get("type") in ("page", "other")
               and picker(p)]
    if not targets:
        return None

    async def _go():
        import websockets
        for t in targets[:3]:
            try:
                async with websockets.connect(
                        t["webSocketDebuggerUrl"], open_timeout=0.8,
                        close_timeout=0.2, max_size=2 * 1024 * 1024) as ws:
                    await ws.send(json.dumps({
                        "id": 1, "method": "Runtime.evaluate",
                        "params": {"expression": js, "returnByValue": True},
                    }))
                    while True:
                        m = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.9))
                        if m.get("id") == 1:
                            return ((m.get("result") or {}).get("result")
                                    or {}).get("value")
            except Exception:
                continue
        return None

    try:
        import asyncio
        val = asyncio.run(asyncio.wait_for(_go(), timeout=timeout))
        return json.loads(val) if isinstance(val, str) else None
    except Exception:
        return None


def _probe_workbuddy_live() -> str:
    js = r"""
(() => {
  const ss = sessionStorage || {};
  const hasAuth = !!(ss.getItem('agents_user_auth_action_logged_in_uid')
                     || (ss.getItem('workbuddy.auth.observation.v1') || '').length > 0);
  const btns = [...document.querySelectorAll('button,a,[role=button]')]
    .map(b => (b.innerText || b.getAttribute('aria-label') || '').trim());
  const loginBtn = btns.some(t => /^(登录|立即登录|扫码登录)$/.test(t));
  return JSON.stringify({hasAuth, loginBtn});
})()
"""
    info = _cdp_eval(9222, js, lambda p: "workbuddy" in (p.get("url") or "").lower()
                     or "workbuddy" in (p.get("title") or "").lower())
    if not isinstance(info, dict):
        return "unknown"
    if info.get("loginBtn") and not info.get("hasAuth"):
        return "required"
    if info.get("hasAuth"):
        return "confirmed"
    return "unknown"


def _probe_doubao_live() -> str:
    js = r"""
(() => {
  const g = k => { try { return localStorage.getItem(k) || '' } catch (e) { return '' } };
  const has = g('flow_web_has_login');
  const hasUid = !!g('flow_tea_user_id');
  const btns = [...document.querySelectorAll('button,a,[role=button]')]
    .map(b => (b.innerText || b.getAttribute('aria-label') || '').trim());
  const loginBtn = btns.some(t => /^(登录|立即登录|扫码登录|手机号登录)$/.test(t));
  const body = (document.body && document.body.innerText || '').slice(0, 4000);
  const loginText = /扫码登录|手机号登录|验证码登录/.test(body);
  return JSON.stringify({has, hasUid, loginBtn, loginText});
})()
"""
    info = _cdp_eval(9227, js, lambda p: (p.get("type") == "page")
                     and ("doubao-chat" in (p.get("url") or "")
                          or "doubao-launcher" in (p.get("url") or "")))
    if not isinstance(info, dict):
        return "unknown"
    if info.get("has") == "true" and info.get("hasUid"):
        return "confirmed"
    if info.get("has") == "false" or (info.get("loginBtn")
                                      or info.get("loginText")) and not info.get("hasUid"):
        return "required"
    return "unknown"


def detect_login(agent: str, running: bool = False) -> str:
    """返回 confirmed / required / unknown; 任何异常都降级为 unknown。"""
    try:
        if agent == "workbuddy":
            if running:
                live = _probe_workbuddy_live()
                if live != "unknown":
                    return live
            return _probe_workbuddy()
        if agent == "workbuddy-ai":
            return _probe_workbuddy_ai()
        if agent == "codebuddy":
            return _probe_codebuddy()
        if agent == "trae":
            return _probe_trae()
        if agent == "qwenwork":
            return _probe_qwenwork()
        if agent == "doubao":
            if running:
                live = _probe_doubao_live()
                if live != "unknown":
                    return live
            return _probe_doubao()
        if agent == "doubaowork":
            return _probe_doubaowork()
    except Exception:
        return "unknown"
    return "unknown"
