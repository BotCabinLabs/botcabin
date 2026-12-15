# -*- coding: utf-8 -*-
"""netaddr.py — 公网双地址自动回退(共享模块)

主地址 = 包内 store.url 的域名;备用地址 = 写死常量。
每次操作都先试主(封锁解除自动回),连接 3 秒不通或请求 5 秒无响应即切备。

安全:仅 http/https;连接前 DNS 解析并校验全部 IP 为公网
(阻断 localhost/环回/私有/保留地址与 DNS rebinding);响应重定向限制在同域白名单。
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

# 备用商店地址不在公开源码里写死；可由环境变量或本机私有配置提供。
# 本机私有文件（不入库）：store.backup 或 data/store.backup
def _backup_host() -> str:
    host = os.environ.get("BOTCABIN_BACKUP_HOST", "").strip()
    if host:
        return host
    root = Path(__file__).resolve().parent.parent
    for name in ("store.backup", Path("data") / "store.backup"):
        p = root / name
        try:
            host = p.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if host:
            return host
    return ""

BACKUP_HOST = _backup_host()
CONNECT_TIMEOUT = 3   # 连接 3 秒不通
RESP_TIMEOUT = 5      # 请求 5 秒无响应

_PRIVATE_MARKS = ("localhost", "127.", "10.", "192.168.", "169.254.",
                  "172.16.", "172.17.", "172.18.", "172.19.", "172.2",
                  "172.30.", "172.31.", "0.", "[::1]", "internal")


def host_of(store_url: str) -> str:
    """https://<primary-store-host> -> <primary-store-host>。"""
    s = (store_url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        return urlsplit(s).hostname or ""
    except Exception:
        return ""


def candidates(primary_host: str) -> list:
    """主→备去重;主缺席(未配 store.url)时只用备。"""
    out = []
    if primary_host and primary_host != BACKUP_HOST:
        out.append(primary_host)
    out.append(BACKUP_HOST)
    return out


def _is_public_host(host: str) -> bool:
    low = (host or "").lower()
    return bool(low) and not any(low.startswith(m) for m in _PRIVATE_MARKS)


def _assert_public_ips(host: str) -> None:
    """DNS 解析并校验全部 IP 为公网(阻断内网/环回/链路本地/DNS rebinding)。"""
    infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    ips = [ipaddress.ip_address(sa[0]) for _, _, _, _, sa in infos]
    if not ips:
        raise OSError(f"dns resolve empty: {host}")
    bad = [str(ip) for ip in ips if not ip.is_global]
    if bad:
        raise OSError(f"non-public ip for {host}: {','.join(bad)}")


def host_alive(host: str, port: int = 443, timeout: float = CONNECT_TIMEOUT) -> bool:
    """连接探活:解析校验公网后,TCP 连 3 秒不通即判死。"""
    if not _is_public_host(host):
        return False
    try:
        _assert_public_ips(host)
    except OSError:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wss_candidates(tunnel_url: str) -> list:
    """主 wss + 备 wss(同路径同 token,仅换域名)。

    wss://<primary-store-host>/bridge/<tok>
      → [同 URL, wss://<backup-store-host>/bridge/<tok>]
    非隧道形态(如 /mcp 接入点)原样单元素返回。
    """
    try:
        parts = urlsplit(tunnel_url)
        host = (parts.hostname or "").lower()
        if not host or parts.scheme not in ("wss", "ws"):
            return [tunnel_url]
        backup = tunnel_url.replace(host, BACKUP_HOST, 1)
        out = [tunnel_url]
        if backup != tunnel_url:
            out.append(backup)
        return out
    except Exception:
        return [tunnel_url]


def post_json_failover(primary_store: str, path: str, payload: dict,
                       user_agent: str = "", timeout: int = RESP_TIMEOUT):
    """POST {path} 到主/备两地址,谁先通用谁。返回 (store_used, resp_dict)。

    primary_store 形如 https://<primary-store-host>(来自 store.url);
    主地址每次都先试——备用成功后下次仍先试主(封锁解除自动回)。
    """
    primary_host = host_of(primary_store)
    last_err = None
    for host in candidates(primary_host):
        if not _is_public_host(host):
            last_err = OSError(f"non-public host rejected: {host}")
            continue
        try:
            if not host_alive(host, timeout=CONNECT_TIMEOUT):
                raise OSError(f"connect {host} timeout {CONNECT_TIMEOUT}s")
            url = f"https://{host}{path}"
            headers = {"Content-Type": "application/json"}
            if user_agent:
                headers["User-Agent"] = user_agent
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers, method="POST")
            op = urllib.request.build_opener()  # 默认重定向处理
            with op.open(req, timeout=timeout) as resp:
                used = host_of(resp.geturl())
                if used not in candidates(primary_host):
                    raise OSError(f"redirect to non-allowlist host: {used}")
                return f"https://{host}", json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("all hosts failed")


def get_binary_failover(primary_store: str, path: str,
                        user_agent: str = "", timeout: int = 90):
    """GET {path} 到主/备两地址取二进制(升级包下载用),姿态与 POST 版一致。

    返回 (store_used, bytes);重定向限制在主/备白名单内。"""
    primary_host = host_of(primary_store)
    last_err = None
    for host in candidates(primary_host):
        if not _is_public_host(host):
            last_err = OSError(f"non-public host rejected: {host}")
            continue
        try:
            if not host_alive(host, timeout=CONNECT_TIMEOUT):
                raise OSError(f"connect {host} timeout {CONNECT_TIMEOUT}s")
            url = f"https://{host}{path}"
            headers = {"User-Agent": user_agent} if user_agent else {}
            req = urllib.request.Request(url, headers=headers, method="GET")
            op = urllib.request.build_opener()
            with op.open(req, timeout=timeout) as resp:
                used = host_of(resp.geturl())
                if used not in candidates(primary_host):
                    raise OSError(f"redirect to non-allowlist host: {used}")
                return f"https://{host}", resp.read()
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("all hosts failed")
