# -*- coding: utf-8 -*-
r"""agent_discovery.py —— 首次配置: 在本机找已装的 5 个执行体。

背景: 之前只看 Program Files / LocalAppData\Programs, 但部分用户会安装到
自定义目录, 注册表显示名也不带中文 → 被误判"未安装"。
本模块从注册表卸载项(DisplayIcon/InstallLocation) + 常见安装目录发现 exe,
只读, 不启动。

2026-12-16 修复:
  · 注册表 DisplayIcon 常见 "路径\App.exe,0" 或 "路径\icon.ico";
    以前只认 endswith(".exe") 且忽略 InstallLocation 为空的条目, 导致
    自定义目录安装的 WorkBuddy / 豆包 / 千问办公 全部漏检。
  · 注册表图标指向目录时用图标父目录扫描; 安装包内多级版本目录
    (如 QwenWorkCN\2.5.2-...\QwenWorkCN.exe) 递归最多 3 层。
"""
from __future__ import annotations

import json
import os
import re
import winreg
from pathlib import Path

ALIASES = {
    # 国际版必须排在 workbuddy 前，且别名更长(workbuddyai/workbuddy ai)，
    # 否则国际版路径/显示名会被泛化的 "workbuddy" 抢走。
    "workbuddy-ai": ("workbuddy-ai", "workbuddy ai", "workbuddyai"),
    "workbuddy": ("workbuddy",),
    "codebuddy": ("codebuddy", "codebuddy cn"),
    "trae": ("trae",),
    # 2026-12-21: 豆包工作(DoubaoWork) 是独立应用, 必须排在通用 豆包/doubao 前,
    # 否则 _which_agent 会把「豆包工作」误判成 doubao 并解析到错误的 exe。
    "doubaowork": ("doubaowork", "doubao work", "豆包工作"),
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

_BAD_EXE_MARKS = ("unins", "uninstall", "update", "crash", "helper",
                  "repair", "elevator", "share-target")


def _which_agent(text: str) -> str | None:
    """按别名匹配执行体；更长别名优先（豆包工作 > 豆包），并列取先注册者。"""
    t = (text or "").lower()
    best = None
    best_score = 0
    order = {a: i for i, a in enumerate(ALIASES)}
    for agent, aliases in ALIASES.items():
        for a in aliases:
            al = (a or "").lower()
            if not al or al not in t:
                continue
            score = len(al)
            if score > best_score or (score == best_score and best is not None
                                      and order[agent] < order[best]):
                best, best_score = agent, score
    return best


def _which_agent_entry(e: dict) -> str | None:
    """注册表条目归类：安装路径/图标命中的权重高于显示名。

    实测(2026-12-22): 卸载项名为「WorkBuddy Code CN (User)」、路径/图标为
    CodeBuddy CN.exe；只看显示名会先命中 WorkBuddy 导致 CodeBuddy 丢失/错配。
    """
    path_text = " ".join((str(e.get("loc") or ""),
                          str(e.get("icon") or ""))).lower()
    name_text = str(e.get("name") or "").lower()
    order = {a: i for i, a in enumerate(ALIASES)}
    best, best_score = None, 0
    for agent, aliases in ALIASES.items():
        for a in aliases:
            al = (a or "").lower()
            if not al:
                continue
            if al in path_text:
                score = 2 + len(al)
            elif al in name_text:
                score = 1 + len(al)
            else:
                continue
            if score > best_score or (score == best_score and best is not None
                                      and order[agent] < order[best]):
                best, best_score = agent, score
    return best


def _clean_path(raw: str) -> str:
    """注册表路径清洗: 去引号、去图标索引 ",0"/",-1"、展开环境变量。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = os.path.expandvars(s)
    if s.startswith('"'):
        end = s.find('"', 1)
        if end > 0:
            s = s[1:end]
        else:
            s = s.strip('"')
    else:
        s = re.sub(r",\s*-?\d+\s*$", "", s).strip()
    return s.strip().strip('"').strip()


def _bad_exe(name: str) -> bool:
    n = name.lower()
    return any(x in n for x in _BAD_EXE_MARKS)


def _exe_in(loc: str, keys: tuple[str, ...], agent: str = "") -> str | None:
    base = Path(_clean_path(loc))
    if not base.is_dir():
        return None
    cands = []
    try:
        for root, dirs, files in os.walk(str(base)):
            try:
                rel = Path(root).relative_to(base)
                depth = len(rel.parts)
            except ValueError:
                depth = 0
            if depth >= 3:
                dirs[:] = []
            # 跳过明显的非安装入口目录, 避免大目录遍历
            dirs[:] = [d for d in dirs
                       if d.lower() not in ("node_modules", "__pycache__",
                                            "locales", "share-target")]
            for fn in files:
                low = fn.lower()
                if not low.endswith(".exe"):
                    continue
                if not any(k in low for k in keys):
                    continue
                # 豆包(doubao) 不能吞掉同目录/子目录的豆包工作(DoubaoWork) exe
                if agent == "doubao" and any(
                        x in low or x in fn
                        for x in ("doubaowork", "doubao work", "豆包工作")):
                    continue
                if _bad_exe(fn):
                    continue
                p = Path(root) / fn
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                cands.append((_ver_tuple(_ver(str(p))), depth, -size, p))
    except OSError:
        return None
    if not cands:
        return None

    # 2026-12-20: 同目录多版本并存 (如 QwenWorkCN\2.5.2-... 与 2.6.2-...) 时必须
    # 选最新版本。旧实现只按 (深度, 大小, 路径) 排序, 两版 exe 同大小时按字典序
    # 永远选中 2.5.2, 用户手动升级到 2.6.2 后 BotCabin 仍拉起老版本。
    def _sort_key(c):
        ver, depth, neg_size, p = c
        has = 1 if ver else 0
        # 版本优先(降序); 无版本时退回 (深度, 大小, 路径)
        return (-has, tuple(-x for x in ver), depth, neg_size, str(p).lower())

    cands.sort(key=_sort_key)
    return str(cands[0][3])


def _read_value(key, name: str) -> str:
    try:
        v = winreg.QueryValueEx(key, name)[0]
        return str(v or "")
    except OSError:
        return ""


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
            except OSError:
                continue
            try:
                d = _read_value(s, "DisplayName")
                loc = _read_value(s, "InstallLocation")
                icon = _read_value(s, "DisplayIcon")
                # 2026-12-21: 没有 DisplayName 但有图标/目录的条目不再直接跳过
                # (KI-30 同款: Inno 卸载项可能缺 DisplayName); 全空才跳过。
                if not (d or loc or icon):
                    continue
                out.append({
                    "name": d,
                    "loc": loc,
                    "icon": icon,
                })
            finally:
                try:
                    winreg.CloseKey(s)
                except OSError:
                    pass
    return out


def _exe_from_entry(e: dict, keys: tuple[str, ...], agent: str = "") -> str:
    # 优先 DisplayIcon 直接指向的 exe; 否则从 DisplayIcon / InstallLocation
    # 的目录扫描(兼容 icon.ico 与多级版本目录)
    for raw in (e.get("icon", ""), e.get("loc", "")):
        clean = _clean_path(raw)
        if not clean:
            continue
        p = Path(clean)
        if p.is_file() and p.suffix.lower() == ".exe" and not _bad_exe(p.name):
            if agent == "doubao" and any(
                    x in p.name.lower() for x in ("doubaowork", "doubao work")):
                continue
            return str(p)
        root = p if p.is_dir() else p.parent
        if root.is_dir():
            exe = _exe_in(str(root), keys, agent=agent)
            if exe:
                return exe
    return ""


def _pick_latest_candidate(cands: list[dict]) -> dict | None:
    """多个候选 exe 时选最新版本；版本相同按文件 mtime/size/路径稳定决胜。"""
    if not cands:
        return None

    def key(c):
        ver = _ver_tuple(c.get("version") or "")
        try:
            st = Path(c["exe"]).stat()
            mt, size = st.st_mtime, st.st_size
        except OSError:
            mt, size = 0.0, 0
        return (1 if ver else 0, ver, mt, size,
                str(c.get("source") or ""), str(c.get("exe") or "").lower())

    # 有版本号优先，再比版本号；避免老版本目录/陈旧注册表条目抢先
    return sorted(cands, key=key, reverse=True)[0]


def discover() -> dict:
    """返回 {agent: {exe, version, source}}; 找不到的 agent 不出现。

    2026-12-22: 同一执行体可能同时存在多个注册表条目/目录（升级残留、旧版
    版本目录）；不再「先命中先返回」，而是收集全部候选后选版本最高的 exe。
    """
    buckets: dict[str, list[dict]] = {}
    seen_exe: set[str] = set()

    def add(agent: str, exe: str, version: str, source: str):
        if not agent or not exe:
            return
        k = (agent, str(Path(exe)).lower())
        if k in seen_exe:
            return
        seen_exe.add(k)
        buckets.setdefault(agent, []).append({
            "exe": exe, "version": version, "source": source,
        })

    for e in _uninstall_entries():
        agent = _which_agent_entry(e)
        if not agent:
            continue
        keys = ALIASES[agent]
        exe = _exe_from_entry(e, keys, agent=agent)
        if exe:
            add(agent, exe, _ver(exe) or _ver(e["name"]), "registry")
    # 注册表没登记/无图标/需要与多版本目录比较的，都扫常见目录
    for agent, keys in ALIASES.items():
        for root in ROOTS:
            if not root.is_dir():
                continue
            try:
                entries = list(root.iterdir())
            except OSError:
                continue
            for d in entries:
                if not d.is_dir():
                    continue
                # 目录归属按最长别名判断: DoubaoWork 目录只属于 doubaowork，
                # 不能因为 "doubao" 是子串又扫进 doubao。
                if _which_agent(d.name) != agent:
                    continue
                exe = _exe_in(str(d), keys, agent=agent)
                if exe:
                    add(agent, exe, _ver(exe), str(d))
    found: dict = {}
    for agent, cands in buckets.items():
        best = _pick_latest_candidate(cands)
        if best:
            found[agent] = best
    return found


def _file_version(exe: str) -> str:
    """读取 EXE 的 Windows 文件版本(ctypes, 不引入 pywin32)。"""
    try:
        import ctypes
        import ctypes.wintypes as wt

        class _VS(ctypes.Structure):
            _fields_ = [("dwSignature", wt.DWORD),
                        ("dwStrucVersion", wt.DWORD),
                        ("dwFileVersionMS", wt.DWORD),
                        ("dwFileVersionLS", wt.DWORD),
                        ("dwProductVersionMS", wt.DWORD),
                        ("dwProductVersionLS", wt.DWORD),
                        ("dwFileFlagsMask", wt.DWORD),
                        ("dwFileFlags", wt.DWORD),
                        ("dwFileOS", wt.DWORD),
                        ("dwFileType", wt.DWORD),
                        ("dwFileSubtype", wt.DWORD),
                        ("dwFileDateMS", wt.DWORD),
                        ("dwFileDateLS", wt.DWORD)]

        ver = ctypes.windll.version
        size = ver.GetFileVersionInfoSizeW(str(exe), None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(str(exe), 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = wt.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr),
                                  ctypes.byref(length)):
            return ""
        info = ctypes.cast(ptr, ctypes.POINTER(_VS)).contents
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        parts = [(ms >> 16) & 0xffff, ms & 0xffff,
                 (ls >> 16) & 0xffff, ls & 0xffff]
        while len(parts) > 3 and parts[-1] in (0, 65535):
            parts.pop()
        if not any(parts):
            return ""
        return ".".join(str(x) for x in parts)
    except Exception:
        return ""


def _ver(exe: str) -> str:
    # 优先读文件版本(五端统一, 如 1.122.1 / 2.3.51190 / 2.40.20),
    # 读不到再从路径里的 x.y.z 猜版本
    got = _file_version(exe)
    if got:
        return got
    m = re.search(r"(\d+\.\d+\.\d+)", exe or "")
    return m.group(1) if m else ""


def _ver_tuple(v: str) -> tuple[int, ...]:
    """版本字符串 -> 可比较的 4 段整数元组; 解析不到返回空元组。"""
    nums = [int(x) for x in re.findall(r"\d+", v or "")][:4]
    if not nums:
        return ()
    return tuple(nums + [0] * (4 - len(nums)))


def find_exe(agent: str) -> str | None:
    return (discover().get(agent) or {}).get("exe")


def pick_latest_exe(paths) -> Path | None:
    """从若干本地 exe 路径中选版本最新者（用于驱动升级后取最新安装）。"""
    cands = []
    for raw in paths or []:
        try:
            p = Path(str(raw))
            if p.is_file():
                cands.append({"exe": str(p), "version": _ver(str(p)),
                              "source": ""})
        except OSError:
            continue
    best = _pick_latest_candidate(cands)
    return Path(best["exe"]) if best else None


if __name__ == "__main__":
    print(json.dumps(discover(), ensure_ascii=False, indent=1))
