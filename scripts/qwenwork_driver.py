# -*- coding: utf-8 -*-
"""qwenwork_driver.py —— QwenWork 自带 Qoder CLI 适配（2026-12-11）。

QwenWork 2.5.2 安装包内自带：
  resources\\bin\\qoderclicn.exe   Qoder CLI CN 1.1.75
  resources\\bin\\qwenwork.exe     QwenWork 工具/云端能力

为什么不用 GUI/CDP：
  - CLI 支持 -p 无头、--list-models、--reasoning-effort、--thinking、
    --attachment、mcp、skills、plugins，稳定性远高于 Electron UI；
  - GUI 保留给办公场景（文档/PPT/数据分析）后续单独适配。

本模块只负责“进程边界 + 输出解析”，不做网络请求。
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

_CREATE_NO_WINDOW = 0x08000000
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class QwenWorkError(RuntimeError):
    pass


class QwenWorkLoginRequired(QwenWorkError):
    pass


class QwenWorkTimeout(QwenWorkError):
    pass


def _install_roots() -> list[Path]:
    """QwenWork 安装根目录：环境变量/常见目录 + 注册表卸载项（可装在自定义盘）。"""
    roots: list[Path] = []
    env_home = os.environ.get("QWENWORK_HOME", "").strip()
    if env_home:
        roots.append(Path(env_home))
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        roots.extend([Path(local) / "Programs" / "QwenWorkCN",
                      Path(local) / "QwenWorkCN"])
    for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_key, "").strip()
        if base:
            roots.append(Path(base) / "QwenWorkCN")
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    key = winreg.OpenKey(
                        hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                        0, winreg.KEY_READ | view)
                except OSError:
                    continue
                with key:
                    for i in range(256):
                        try:
                            sub = winreg.EnumKey(key, i)
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(key, sub) as sk:
                                vals = {}
                                for val in ("DisplayName", "InstallLocation",
                                            "DisplayIcon", "UninstallString"):
                                    try:
                                        vals[val] = str(winreg.QueryValueEx(sk, val)[0] or "")
                                    except OSError:
                                        vals[val] = ""
                                blob = " ".join(vals.values()).lower()
                                if "qwenwork" not in blob and "qoder" not in blob:
                                    continue
                                for val in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                    raw = vals.get(val) or ""
                                    raw = raw.strip().strip('"').split(",")[0].strip('"')
                                    if not raw:
                                        continue
                                    p = Path(raw)
                                    if p.suffix.lower() in (".exe", ".ico", ".cmd", ".bat"):
                                        p = p.parent
                                    roots.append(p)
                        except OSError:
                            continue
    except Exception:
        pass
    out, seen = [], set()
    for r in roots:
        try:
            if not r or not r.is_dir():
                continue
            k = str(r).lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(r)
        except OSError:
            continue
    return out


def _candidate_exes() -> list[Path]:
    out: list[Path] = []
    env = os.environ.get("QWENWORK_CLI", "").strip()
    if env:
        out.append(Path(env))
    for root in _install_roots():
        # 版本目录 + 根目录都试（2.7.x 起 CLI 在 <版本>/resources/bin/）
        out.extend(root.glob("*/resources/bin/qoderclicn.exe"))
        out.extend(root.glob("resources/bin/qoderclicn.exe"))
        out.extend(root.glob("*/resources/bin/qoderclicn-legacy.exe"))
        out.extend(root.glob("resources/bin/qoderclicn-legacy.exe"))
    # 按修改时间从新到旧
    uniq = []
    for p in out:
        if p.is_file() and p not in uniq:
            uniq.append(p)
    uniq.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return uniq


def cli_path() -> Path:
    found = _candidate_exes()
    if not found:
        raise QwenWorkError("未找到 qoderclicn.exe（QwenWork 是否安装？）")
    return found[0]


def _clean(s: str) -> str:
    return _ANSI.sub("", (s or "").replace("\r", "")).strip()


def _run(args: list[str], timeout: float = 180.0,
         cwd: str | Path | None = None,
         raise_on_login: bool = True) -> tuple[int, str, str]:
    exe = str(cli_path())
    cmd = [exe] + [str(a) for a in args]
    try:
        p = subprocess.run(
            cmd, cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout,
            creationflags=_CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        # run() 已 kill 主进程；子进程树兜底清理
        try:
            if getattr(e, "pid", None):
                subprocess.run(["taskkill", "/PID", str(e.pid), "/T", "/F"],
                               capture_output=True, timeout=15,
                               creationflags=_CREATE_NO_WINDOW)
        except Exception:
            pass
        raise QwenWorkTimeout("QwenWork CLI 超时(%ss)" % timeout)
    except FileNotFoundError as e:
        raise QwenWorkError("QwenWork CLI 不可执行: %s" % e)
    out, err = _clean(p.stdout), _clean(p.stderr)
    low = (out + "\n" + err).lower()
    if raise_on_login and ("not logged in" in low or "please login" in low
                           or "authentication failed" in low):
        raise QwenWorkLoginRequired("QwenWork CLI 未登录，请先执行 qoderclicn login")
    return p.returncode, out, err


def version() -> str:
    _, out, _ = _run(["--version"], timeout=20)
    return out.strip()


def status() -> dict:
    code, out, err = _run(["status"], timeout=30, raise_on_login=False)
    text = out or err
    logged = "not logged in" not in text.lower() and "account:" in text.lower()
    account = ""
    for line in text.splitlines():
        if line.lower().startswith("account:"):
            account = line.split(":", 1)[1].strip()
    return {"ok": True, "logged_in": logged, "account": account,
            "version": version(), "raw": text[:800], "returncode": code}


def parse_list_models(text: str) -> list[dict]:
    """解析 qoderclicn --list-models 文本（纯函数，便于单测）。"""
    models = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # 常见形态：模型名  倍率/说明；或 "name - desc"
        m = re.match(r"^([A-Za-z0-9._:/\-]+(?:\s+[A-Za-z0-9._:/\-]+)*?)(?:\s{2,}|\s+-\s+|\t)(.*)$",
                     line)
        if m:
            models.append({"id": m.group(1).strip(), "note": m.group(2).strip()})
        else:
            models.append({"id": line, "note": ""})
    return models


def list_models() -> list[dict]:
    """--list-models 输出逐行解析；格式随版本变化时保留 raw。"""
    _, out, err = _run(["--list-models"], timeout=60)
    return parse_list_models(out or err)


def send_and_collect(prompt: str, *, model: str | None = None,
                     reasoning: str | None = None,
                     thinking: str | None = None,
                     thinking_budget: int | None = None,
                     attachments: list[str] | None = None,
                     cwd: str | Path | None = None,
                     permission_mode: str | None = None,
                     session_id: str | None = None,
                     output_format: str | None = None,
                     timeout: float = 180.0) -> str:
    if not (prompt or "").strip():
        raise QwenWorkError("prompt 不能为空")
    args: list[str] = ["-p"]
    if model:
        args += ["-m", model]
    if reasoning:
        args += ["--reasoning-effort", reasoning]
    if thinking:
        args += ["--thinking", thinking]
    if thinking_budget:
        args += ["--thinking-budget", str(int(thinking_budget))]
    if permission_mode:
        args += ["--permission-mode", permission_mode]
    if session_id:
        args += ["--session-id", session_id]
    if output_format:
        args += ["-o", output_format]
    for p in attachments or []:
        pp = Path(p)
        if not pp.is_file():
            raise QwenWorkError("附件不存在: %s" % p)
        args += ["--attachment", str(pp.resolve())]
    args.append(prompt)
    _, out, err = _run(args, timeout=timeout, cwd=cwd)
    if not (out or "").strip() and err:
        raise QwenWorkError("QwenWork CLI 失败: " + err[:400])
    return (out or "").strip()


def list_skills(all_skills: bool = False) -> list[dict]:
    args = ["skills", "list"]
    if all_skills:
        args.append("--all")
    _, out, _ = _run(args, timeout=60)
    items = []
    cur = None
    for raw in out.splitlines():
        line = raw.rstrip()
        m = re.match(r"^(\S.*?)\s+\[(Enabled|Disabled)\]\s*$", line)
        if m:
            cur = {"name": m.group(1).strip(), "enabled": m.group(2) == "Enabled",
                   "description": "", "location": ""}
            items.append(cur)
            continue
        if cur is None:
            continue
        t = line.strip()
        if t.startswith("Description:"):
            cur["description"] = t.split(":", 1)[1].strip()
        elif t.startswith("Location:"):
            cur["location"] = t.split(":", 1)[1].strip()
    return items


def list_mcp() -> list[dict]:
    _, out, _ = _run(["mcp", "list"], timeout=30)
    if "no mcp servers configured" in out.lower():
        return []
    items = []
    for line in out.splitlines():
        t = line.strip()
        if not t:
            continue
        items.append({"raw": t})
    return items


def list_sessions() -> str:
    _, out, _ = _run(["--list-sessions"], timeout=30)
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("cli:", cli_path())
    print("status:", status())
    try:
        print("models:", list_models())
    except Exception as e:
        print("models error:", type(e).__name__, e)
    print("skills:", len(list_skills()))
    print("mcp:", list_mcp())
