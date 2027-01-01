# -*- coding: utf-8 -*-
"""updater.py —— 客户端更新: 检查 + 下载 + 校验 + 替换(2026-12-14 Phase 2)。

安全链(每一环缺一不可):
  · 清单与安装包固定走 https + 域名白名单(botcabin.si);
  · 解析出的 IP 拒绝环回/私有/保留/链路本地/组播;
  · 禁止重定向(避免 302 到未校验地址);
  · 下载必带 64 位十六进制 sha256, 流式边下边算, 对不上就丢弃;
  · 可选 Authenticode 签名校验(清单给 signer 指纹时强制);
  · 替换前对落盘文件再做一次 SHA256(TOCTOU 防护), 失败即回滚;
  · 从不运行未通过校验的文件 —— 校验先于任何执行。
清单字段: version / url / sha256 / notes / min_version / signer(可选, 证书指纹)。
替换只支持单文件发行版(运行中的 EXE 可改名不可删); 源码运行版请手动更新。
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_MANIFEST = "https://botcabin.si/update/windows.json"
ALLOWED_HOSTS = {"botcabin.si", "www.botcabin.si"}
MAX_BYTES = 64 * 1024                    # 清单大小上限
DOWNLOAD_MAX_BYTES = 200 * 1024 * 1024   # 安装包默认上限
MIN_EXE_BYTES = 1024 * 1024              # 待安装 EXE 至少 1MB
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class UpdateError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise UpdateError("更新地址不允许重定向: %s" % str(newurl)[:120])


def _reject_redirect():
    return urllib.request.build_opener(_NoRedirect)


def _proxy_url_for(host: str) -> str:
    """返回会用于该主机的系统/环境 HTTP(S) 代理地址; 没有则返回空串。

    代理存在时 urllib 直连代理并把域名交给代理解析, 本地 getaddrinfo() 只是
    代理软件(Clash/Mihomo fake-ip 常返回 198.18.x.x)的结果, 不是真实目标地址。
    """
    try:
        proxies = urllib.request.getproxies() or {}
        if not proxies:
            return ""
        if urllib.request.proxy_bypass(host):
            return ""
        for key in ("https", "all", "http"):
            val = str(proxies.get(key) or "").strip()
            if val:
                return val
    except Exception:
        return ""
    return ""


def validate_download_url(url: str) -> str:
    """只允许 https + 白名单域名; 直连时拒绝内网/环回/保留地址(清单与安装包共用)。

    走用户配置的 HTTP(S) 代理时跳过本地 DNS 地址校验(代理侧解析), 避免
    Clash/Mihomo fake-ip(198.18.0.0/15)把正常更新误判成内网地址。
    """
    p = urlparse(url or "")
    if p.scheme != "https":
        raise UpdateError("更新地址必须是 https")
    host = (p.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        raise UpdateError("更新地址不在白名单: %s" % host)
    if _proxy_url_for(host):
        return url
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError as e:
        raise UpdateError("域名解析失败: %s" % e)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_reserved
                or ip.is_link_local or ip.is_multicast or ip.is_unspecified):
            raise UpdateError("更新地址解析到内网/保留地址: %s" % ip)
    return url


# 兼容旧名(语义与 validate_download_url 完全一致, 2026-12-14 合并)
validate_manifest_url = validate_download_url


def _ver_tuple(v: str) -> tuple:
    return tuple(int(x) for x in "".join(
        c if c.isdigit() else "." for c in (v or "")).split(".") if x)


def _current_exe_sha256() -> str:
    """当前运行的单文件 EXE 的 SHA256；源码/非冻结运行返回空串。

    同版本热修（版本号仍是 beta.5，只修订内容）靠它识别：官网清单的
    sha256 与正在运行的 EXE 不同 → 视为有更新，可走同一套下载/校验/替换。
    """
    if not getattr(sys, "frozen", False):
        return ""
    try:
        exe = Path(sys.executable)
        if not exe.is_file():
            return ""
        h = hashlib.sha256()
        with open(exe, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def check(url: str = DEFAULT_MANIFEST, current: str | None = None,
          timeout: float = 8.0) -> dict:
    if not current:
        try:
            import brand
            current = brand.version() or "0.0.0"
        except Exception:
            current = "0.0.0"
    url = validate_download_url(url)
    req = urllib.request.Request(url, headers={
        "User-Agent": "BotCabin-Updater/1.0",
        "Accept": "application/json",
    })
    try:
        with _reject_redirect().open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES + 1)
    except UpdateError:
        raise
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # 官方站点还没发布更新清单(首发前就是这样): 这是"更新通道未开放",
            # 不是故障 —— 如实告诉用户, 不当成报错。
            return {"current": current, "latest": current, "has_update": False,
                    "url": "", "sha256": "", "notes": "",
                    "signer": "", "manifest": "missing",
                    "message": "更新服务尚未开放：官方站点还没有发布更新清单，"
                               "当前请使用手动下载的新版本。"}
        raise UpdateError("更新清单请求失败: HTTP %s" % e.code)
    except urllib.error.URLError as e:
        raise UpdateError("更新清单请求失败: %s" % str(e)[:120])
    if len(raw) > MAX_BYTES:
        raise UpdateError("更新清单过大")
    try:
        m = json.loads(raw.decode("utf-8-sig"))
    except Exception as e:
        raise UpdateError("更新清单不是合法 JSON: %s" % str(e)[:80])
    latest = str(m.get("version") or "")
    if not latest:
        raise UpdateError("更新清单缺少 version")
    m_sha = str(m.get("sha256") or "").strip()
    has = _ver_tuple(latest) > _ver_tuple(current)
    # 同版本热修: 版本号相同但清单 sha256 与当前 EXE 不同 → 也算有更新
    # (2027-01-01: 否则同版本修订永远提示「已是最新」，热修只能手动换包)。
    same_version_hotfix = False
    if not has and latest == current and _SHA256_RE.match(m_sha):
        cur_sha = _current_exe_sha256()
        if cur_sha and cur_sha.lower() != m_sha.lower():
            has = True
            same_version_hotfix = True
    # 可选强制下发: 官网清单可写 "force": true, 客户端后台检查到有更新时
    # 展示不可跳过的更新弹窗; 仍走同一套 HTTPS/白名单/SHA256 校验链。
    force = bool(m.get("force") is True and has)
    return {"current": current, "latest": latest, "has_update": has,
            "same_version": same_version_hotfix,
            "force": force,
            "url": str(m.get("url") or ""),
            "sha256": m_sha,
            "notes": str(m.get("notes") or ""),
            "signer": str(m.get("signer") or ""),
            "message": ("需要更新到 " + latest) if force else (
                ("发现同版本修订 " + latest) if same_version_hotfix else (
                    ("发现新版本 " + latest) if has else "已是最新版本"))}


# ---------------------------------------------------------------- 下载 ----
def download(url: str, expected_sha256: str, dest_path,
             max_bytes: int = DOWNLOAD_MAX_BYTES, timeout: float = 60.0,
             progress_cb=None) -> Path:
    """下载安装包到 dest_path: 流式边下边算 SHA256, 通过后原子落盘。

    任何失败都会删除 .part 临时文件并抛 UpdateError; 校验不通过的文件
    永远不会被放到目标路径, 更不会被运行。
    """
    validate_download_url(url)
    if not _SHA256_RE.match(expected_sha256 or ""):
        raise UpdateError("更新清单缺少有效的 sha256")
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(str(dest) + ".part")
    digest = hashlib.sha256()
    received = 0
    total = None
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "BotCabin-Updater/1.0",
            "Accept": "application/octet-stream",
        })
        with _reject_redirect().open(req, timeout=timeout) as resp:
            cl = resp.headers.get("Content-Length")
            try:
                total = int(cl) if cl else None
            except (TypeError, ValueError):
                total = None
            with open(part, "wb") as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > max_bytes:
                        raise UpdateError("安装包超过大小上限(%d MB)" %
                                          (max_bytes // (1024 * 1024)))
                    digest.update(chunk)
                    f.write(chunk)
                    if progress_cb:
                        try:
                            progress_cb(received, total)
                        except Exception:
                            pass  # 进度回调失败不影响下载
        if (total is not None and received != total) or received == 0:
            raise UpdateError("下载不完整(%d 字节)" % received)
        if digest.hexdigest().lower() != expected_sha256.strip().lower():
            raise UpdateError("下载校验失败: SHA256 不匹配")
        os.replace(part, dest)  # 同目录原子替换
        return dest
    except UpdateError:
        _quiet_unlink(part)
        raise
    except urllib.error.URLError as e:
        _quiet_unlink(part)
        raise UpdateError("下载失败: %s" % str(e)[:120])
    except OSError as e:
        _quiet_unlink(part)
        raise UpdateError("下载写入失败: %s" % str(e)[:120])


def _quiet_unlink(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


# ------------------------------------------------------------- 签名校验 ----
def verify_signature(path, thumbprint: str = None) -> dict:
    """可选 Authenticode 校验(仅 Windows + 提供 thumbprint 时强制)。

    无 thumbprint → 返回 {"checked": False}: 此时完整性由
    "TLS + 白名单域名 + 强制 SHA256" 保证(没有签名也不降级下载,
    只是少一道发行者身份证明)。
    """
    if not thumbprint:
        return {"checked": False}
    exe = str(path)
    if not os.path.exists(exe):
        raise UpdateError("待校验文件不存在")
    # 单引号内的 ' 需成对转义; PowerShell 不接受其它注入面
    ps_path = str(exe).replace("'", "''")
    cmdline = (
        "powershell -NoProfile -NonInteractive -Command "
        "(Get-AuthenticodeSignature -LiteralPath '%s' | "
        "ConvertTo-Json -Depth 3)" % ps_path)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(
            cmdline, capture_output=True, timeout=30,
            creationflags=flags if os.name == "nt" else 0)
        text = out.stdout.decode("utf-8", "replace")
    except FileNotFoundError:
        raise UpdateError("签名校验不可用(找不到 PowerShell)")
    except subprocess.TimeoutExpired:
        raise UpdateError("签名校验超时")
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except (ValueError, IndexError):
        raise UpdateError("签名校验输出无法解析")
    status = str(data.get("Status") or "")
    cert = data.get("SignerCertificate") or {}
    got = str(cert.get("Thumbprint") or "")
    want = re.sub(r"\s+", "", thumbprint or "").lower()
    if status != "Valid":
        raise UpdateError("签名校验未通过: %s" % (status or "未知状态"))
    if re.sub(r"\s+", "", got).lower() != want:
        raise UpdateError("签名证书指纹不匹配")
    return {"checked": True, "status": status, "thumbprint": got}


# --------------------------------------------------------------- 替换 ----
def plan_apply(staged_path) -> Path:
    """替换目标: 仅单文件冻结版支持; 并预检 staged 文件。"""
    if not getattr(sys, "frozen", False):
        raise UpdateError("自动替换仅支持单文件版；源码/安装包版请手动更新")
    p = Path(staged_path)
    if not p.is_file() or p.stat().st_size <= MIN_EXE_BYTES:
        raise UpdateError("待安装文件无效(过小或缺失)")
    with open(p, "rb") as f:
        if f.read(2) != b"MZ":
            raise UpdateError("待安装文件不是 Windows 可执行文件")
    return Path(sys.executable)


def _bat_escape(s: str) -> str:
    return s.replace("%", "%%")


def _upd_log(data_dir, msg: str) -> None:
    """更新重启排障日志(写在同一数据目录)。"""
    try:
        with open(str(Path(data_dir) / "update_debug.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _write_relaunch_cmd(exe: Path, old: Path) -> Path:
    """把"等几秒 → 拉起新 EXE → 删旧文件 → 自删"写成 cmd(放 DATA_DIR)。

    等 ~8s 用 `ping -n 9 127.0.0.1`: detached cmd 没有控制台, `timeout /t`
    会因 "Input redirection is not supported" 立即失败(不走等待)。
    2026-12-15: 3s 太短 —— 旧桥退出后旧壳还要 ~2.4s 才释放单实例锁,
    新壳在锁释放前启动会直接退出, 控制台失联。给旧壳留足退出时间。
    """
    import task_queue
    if getattr(sys, "frozen", False):
        # 单文件 EXE 的 _MEIPASS/data 只是临时解压目录(经 junction 指向持久目录);
        # 旧桥退出后临时目录会被清掉, 重启脚本若放在那里会在 ping 等待期间消失,
        # 新 EXE 永远起不来(2026-12-15 实测)。冻结模式直接写持久目录。
        data_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "BotCabin" / "data"
    else:
        data_dir = Path(task_queue.DATA_DIR)
    data_dir.mkdir(parents=True, exist_ok=True)
    cmd = data_dir / ("update_relaunch_%d.cmd" % os.getpid())
    # 用系统 ANSI 代码页写: cmd 按本地代码页读批处理, UTF-8 的中文路径会乱码
    # 重置打包运行环境变量: 否则新 EXE 可能继承旧临时目录路径, 启动时报错。
    cmd.write_text(
        "@echo off\r\n"
        "set PYINSTALLER_RESET_ENVIRONMENT=1\r\n"
        "ping -n 9 127.0.0.1 >nul\r\n"
        "start \"\" \"%s\"\r\n"
        "del \"%s\" >nul 2>&1\r\n"
        "del \"%%~f0\" >nul 2>&1\r\n" % (_bat_escape(str(exe)),
                                         _bat_escape(str(old))),
        encoding="mbcs", errors="replace")
    _upd_log(data_dir, "write relaunch cmd=%s exe=%s old=%s" % (cmd, exe, old))
    return cmd


def _launch_detached(cmd_path: Path) -> None:
    """脱离当前进程跑 cmd(无控制台窗口; 参考 telemetry._restart_relay_after_update)。

    cwd 必须指向持久目录: 桥进程的 cwd 是单文件 EXE 的临时解压目录,
    桥退出后该目录被删, 继承它的 cmd 可能在启动新 EXE 前就失效。
    """
    flags = 0
    if hasattr(subprocess, "DETACHED_PROCESS"):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    cwd = str(Path(cmd_path).resolve().parent)
    p = subprocess.Popen(["cmd", "/c", str(cmd_path)],
                         cwd=cwd, creationflags=flags, close_fds=True)
    _upd_log(cwd, "launch cmd=%s cwd=%s pid=%s" % (cmd_path, cwd, p.pid))


def _schedule_exit(delay: float = 1.5) -> None:
    """给 HTTP 响应留 1.5s 发送窗口, 之后无条件退出(进程由脚本重新拉起)。"""
    t = threading.Timer(delay, os._exit, args=(0,))
    t.daemon = True
    t.start()


def apply_update(staged_path, expected_sha256: str) -> Path:
    """对 staged 文件再验一次 SHA256, 然后换掉运行中的 EXE 并安排重启。

    运行中的 EXE 锁内容但允许改名: 先改名腾位(.old-<pid>), 复制失败则
    改回(回滚); 重启编排失败不吞 —— 直接抛, 旧文件仍在原位可用。
    """
    target = plan_apply(staged_path)
    if not _SHA256_RE.match(expected_sha256 or ""):
        raise UpdateError("更新清单缺少有效的 sha256")
    staged = Path(staged_path)
    digest = hashlib.sha256()
    with open(staged, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest().lower() != expected_sha256.strip().lower():
        raise UpdateError("安装前校验失败: SHA256 不匹配")  # TOCTOU 防护

    old = target.with_name(target.name + ".old-%d" % os.getpid())
    _quiet_unlink(old)  # 同 pid 残留(几乎不可能)先清掉
    try:
        os.replace(target, old)
    except OSError as e:
        raise UpdateError("无法移动当前程序(可能被占用): %s" % str(e)[:80])
    try:
        shutil.copyfile(staged, target)
    except Exception as e:
        try:
            os.replace(old, target)  # 回滚: 旧版回到原位
        except OSError:
            pass
        raise UpdateError("复制新版本失败, 已回滚: %s" % str(e)[:80])
    try:
        cmd = _write_relaunch_cmd(target, old)
        _launch_detached(cmd)
    except Exception as e:
        raise UpdateError("重启编排失败(新版已就位, 可手动启动): %s" % str(e)[:80])
    _schedule_exit(1.5)
    return target


def cleanup_old() -> int:
    """启动时清理上次更新残留的 .old-* 文件(被占用的留给下次; 非冻结跳过)。"""
    if not getattr(sys, "frozen", False):
        return 0
    exe = Path(sys.executable)
    n = 0
    try:
        for p in exe.parent.glob(exe.name + "*.old-*"):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass  # 上次替换刚失败/新进程还在收尾: 留给下次启动
    except Exception:
        pass
    return n


# ------------------------------------------------------------ 任务状态 ----
_lock = threading.RLock()  # 可重入: start_download 持锁时还要调 status()
_state = {
    "state": "idle",       # idle | downloading | ready | failed | applying
    "received": 0,
    "total": None,
    "message": "",
    "staged": "",
    "latest": "",
    "current": "",
    "signer_checked": False,
    "sha256": "",          # 内部字段: install() 安装前再验一次用, 不对外
    "error": "",
}


def _reset_state_locked() -> None:
    """归零任务状态(调用方须已持锁; 供测试与 start_download 复用)。"""
    for k, v in (("state", "idle"), ("received", 0), ("total", None),
                 ("message", ""), ("staged", ""), ("latest", ""),
                 ("current", ""), ("signer_checked", False),
                 ("sha256", "")):
        _state[k] = v


def reset_state() -> None:
    """测试/进程重启时归零任务状态(非对外接口)。"""
    with _lock:
        _reset_state_locked()


def status() -> dict:
    with _lock:
        st = {k: _state[k] for k in
              ("state", "received", "total", "message", "staged", "latest",
               "current", "signer_checked")}
        st["ok"] = True
        return st


def _set_state(**kw) -> None:
    with _lock:
        _state.update(kw)


def _download_worker(info: dict) -> None:
    try:
        import task_queue
        latest = str(info.get("latest") or "update")
        dest = Path(task_queue.DATA_DIR) / "updates" / ("BotCabin-%s.exe" % latest)
        _set_state(message="正在下载 " + latest)
        download(str(info.get("url") or ""), str(info.get("sha256") or ""),
                 dest, progress_cb=lambda rec, tot: _set_state(
                     received=rec, total=tot))
        signer = str(info.get("signer") or "")
        signer_checked = False
        if signer:
            verify_signature(dest, signer)
            signer_checked = True
        _set_state(state="ready", staged=str(dest), latest=latest,
                   message="下载完成, 可以安装", signer_checked=signer_checked)
    except Exception as e:
        _set_state(state="failed", message=str(e)[:200])


def start_download(info: dict) -> dict:
    """后台线程开始下载 check() 返回的更新; 已有任务在跑则原样返回状态。

    URL/sha256 先就地校验(失败直接抛, 不改变状态), 通过后才起线程。
    """
    with _lock:
        if _state["state"] in ("downloading", "applying"):
            return status()  # 同一把 RLock, 重入安全
        url = str(info.get("url") or "")
        sha = str(info.get("sha256") or "")
        validate_download_url(url)
        if not _SHA256_RE.match(sha):
            raise UpdateError("更新清单缺少有效的 sha256")
        _reset_state_locked()
        _state.update(latest=str(info.get("latest") or ""),
                      current=str(info.get("current") or ""),
                      sha256=sha, state="downloading", message="开始下载")
    threading.Thread(target=_download_worker, args=(dict(info),),
                     daemon=True, name="botcabin-update-download").start()
    return status()


def install() -> dict:
    """把 ready 的更新替换到当前 EXE(apply_update), 成功后进程 ~1.5s 内退出。"""
    with _lock:
        if _state["state"] != "ready":
            raise UpdateError("当前没有可安装的更新")
        staged = _state["staged"]
        sha = _state["sha256"]
        _state["state"] = "applying"
        _state["message"] = "正在替换程序, 马上自动重启"
    try:
        apply_update(staged, sha)
    except Exception as e:
        _set_state(state="failed", message=str(e)[:200])
        raise
    _set_state(message="替换完成, 程序即将重启")
    return status()
