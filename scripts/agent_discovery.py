# -*- coding: utf-8 -*-
r"""agent_discovery.py —— 首次配置: 在本机找已装的 5 个执行体(2026-12-14)。

背景: 之前只看 Program Files / LocalAppData\Programs, 但部分用户会安装到
自定义目录, 注册表显示名也不带中文 → 被误判"未安装"。
本模块从注册表卸载项 + 常见安装目录发现 exe, 只读, 不启动。
"""
from __future__ import annotations

import json
import os
import winreg
from pathlib import Path

ALIASES = {
    "workbuddy": ("workbuddy",),
    "codebuddy": ("codebuddy", "codebuddy cn"),
    "trae": ("trae",),
    "doubao": ("doubao", "豆包"),
    "qwenwork": ("qwenwork", "qwenworkcn", "千问办公", "qoderwork"),
}

ROOTS = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
]
for _raw in os.environ.get("BOTCABIN_AGENT_DIRS", "").split(os.pathsep):
    if _raw.strip():
        ROOTS.append(Path(_raw.strip()))


def _which_agent(text: str) -> str | None:
    t = (text or "").lower()
    for agent, aliases in ALIASES.items():
        if any(a.lower() in t for a in aliases):
            return agent
    return None


def _exe_in(loc: str, keys: tuple[str, ...]) -> str | None:
    base = Path(loc)
    if not base.is_dir():
        return None
    cands = []
    for p in base.glob("*.exe"):
        if any(k in p.name.lower() for k in keys) and not _bad_exe(p.name):
            cands.append(p)
    # 版本子目录(如 QwenWorkCN\2.5.2-...\QwenWorkCN.exe)
    for sub in base.iterdir():
        if sub.is_dir():
            for p in sub.glob("*.exe"):
                if any(k in p.name.lower() for k in keys) and not _bad_exe(p.name):
                    cands.append(p)
    if not cands:
        return None
    cands.sort(key=lambda p: (0 if p.parent == base else 1, -p.stat().st_size))
    return str(cands[0])


def _bad_exe(name: str) -> bool:
    n = name.lower()
    return any(x in n for x in ("unins", "uninstall", "update", "crash", "helper"))


def _uninstall_entries() -> list[dict]:
    out = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for h, p in roots:
        try:
            k = winreg.OpenKey(h, p)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(k)[0]):
            try:
                s = winreg.OpenKey(k, winreg.EnumKey(k, i))
                d = str(winreg.QueryValueEx(s, "DisplayName")[0])
                loc = str(winreg.QueryValueEx(s, "InstallLocation")[0]) \
                    if True else ""
                icon = str(winreg.QueryValueEx(s, "DisplayIcon")[0]) \
                    if True else ""
                out.append({"name": d, "loc": loc, "icon": icon})
            except OSError:
                continue
    return out


def discover() -> dict:
    """返回 {agent: {exe, version, source}}; 找不到的 agent 不出现。"""
    found: dict = {}
    for e in _uninstall_entries():
        agent = _which_agent(e["name"] + " " + e["loc"])
        if not agent or agent in found:
            continue
        keys = ALIASES[agent]
        exe = ""
        for raw in (e["icon"], e["loc"]):
            if raw and raw.lower().endswith(".exe") and Path(raw).is_file():
                exe = raw.strip('"')
                break
        if not exe and e["loc"]:
            exe = _exe_in(e["loc"], keys) or ""
        if exe:
            found[agent] = {"exe": exe, "version": _ver(exe),
                            "source": "registry"}
    # 注册表没写 InstallLocation 的, 再扫常见目录
    for agent, keys in ALIASES.items():
        if agent in found:
            continue
        for root in ROOTS:
            if not root.is_dir():
                continue
            for d in root.iterdir():
                if not d.is_dir() or not any(k in d.name.lower() for k in keys):
                    continue
                exe = _exe_in(str(d), keys)
                if exe:
                    found[agent] = {"exe": exe, "version": _ver(exe),
                                    "source": str(d)}
                    break
            if agent in found:
                break
    return found


def _ver(exe: str) -> str:
    # 不引入 pywin32: 从路径里的 x.y.z 猜版本, 读不到就空
    import re
    m = re.search(r"(\d+\.\d+\.\d+)", exe or "")
    return m.group(1) if m else ""


def find_exe(agent: str) -> str | None:
    return (discover().get(agent) or {}).get("exe")


if __name__ == "__main__":
    print(json.dumps(discover(), ensure_ascii=False, indent=1))
