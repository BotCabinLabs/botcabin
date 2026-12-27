# -*- coding: utf-8 -*-
"""agent_scan.py —— 系统 AI 应用一键扫描(插排机制的用户入口 v2.2,2026-11-26)。

扫描本机已安装的 AI 应用(注册表卸载项 + 程序目录 + Electron 特征),
对每个候选生成可导入的 manifest:
  - 已内置的执行体(WB/CB/Trae/豆包等)→ 标记 builtin,前端跳过;
  - 已知应用(签名库里有验证过模板的,如豆包)→ 用实战验证过的选择器模板;
  - 未知 Electron 应用 → 通用模板(多候选输入框选择器,导入后可试, marked unverified)。

安全/噪音控制: 排除浏览器/系统组件/本工具自身;未知应用必须命中 AI 关键词。
"""
from __future__ import annotations

import json
import os
import re
import winreg
from pathlib import Path

# 内置执行体(扫描到 = 已接入,不用再导)
BUILTIN = {
    # 国际版放前面：_match_builtin 按插入顺序做子串匹配，"WorkBuddy AI"
    # 不能被泛化的 "workbuddy" 抢走。
    "workbuddy-ai": ["workbuddy-ai", "workbuddy ai", "workbuddyai"],
    "workbuddy": ["workbuddy"],
    "codebuddy": ["codebuddy", "code buddy"],
    "trae": ["trae"],
    "doubao": ["豆包", "doubao"],
    "deepseek-harness": ["deepseek harness", "deepseek-harness"],
    "opencode": ["opencode"],
}

# 浏览器/系统/自身 —— 不当执行体
EXCLUDE = [
    "chrome", "edge", "brave", "firefox", "opera", "vivaldi", "360", "qq浏览器",
    "zcode", "visual studio code", "vscode", "windows", "microsoft edge",
    "python", "node", "git", "wpsoffice", "dingtalk", "wechat", "微信", "qq",
    "baidu", "netdisk", "百度网盘", "steam", "epic", "nvidia", "realtek",
]

# 已知应用签名库:验证过模板的直接给真选择器;其余只给识别
KNOWN = {
    "豆包": {
        "slug": "doubao-like",
        "real_mouse": True,
        "template": {
            "input_selector": ".tiptap.ProseMirror, div[contenteditable=true]",
            "chip": {"text_pattern": "(\\u8c46\\u5305|DeepSeek|GLM|Kimi|Qwen)\\s*[A-Za-z]?\\s*\\d",
                     "max_text_len": 40},
            "panel": {"multiplier_pattern": "\\d\\.\\d{1,2}x"},
            "subscribe_wall_text": "\\u5347\\u7ea7\\u8c46\\u5305\\u8ba2\\u9605",
        },
        "models_tiers": {
            "simple": ["\\u8c46\\u5305 2.1 Lite", "DeepSeek V4.1 Flash"],
            "medium": ["DeepSeek V4.1 Flash", "GLM 5.3 Flash"],
            "complex": ["Qwen 4 Max", "Kimi K3.1 Pro", "DeepSeek V4.1 Flash"],
        },
        "verified": True,
    },
}

# 未知应用的 AI 关键词: ASCII 用词边界(防 email 命中 ai 这类误报),中文用子串
AI_KEYWORDS_EN = [
    "ai", "gpt", "chat", "chatbot", "assistant", "copilot", "bot",
    "kimi", "qwen", "glm", "deepseek", "claude", "gemini",
    "cherry", "chatbox", "chatwise", "anythingllm", "lm studio",
    "ollama", "openwebui", "msty", "jan", "buddy", "trae",
]
AI_KEYWORDS_ZH = ["通义", "文心", "讯飞", "智谱", "豆包", "包", "智", "言",
                  "思", "问", "答", "秘", "灵"]

# 更新包/运行库/安装器噪音(直接跳过)
NOISE_PAT = re.compile(
    r"^(update|security|hotfix|kb\d|redistributable|runtime|setup|installer"
    r"|driver|sdk|tools?)\b", re.IGNORECASE)


def _is_ai_candidate(display: str, electron: bool) -> bool:
    t = display.lower()
    for kw in AI_KEYWORDS_EN:
        if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(kw), t):
            return True
    if any(kw in display for kw in AI_KEYWORDS_ZH):
        return True
    return bool(electron)  # Electron 应用也列出来,让用户自己挑


def _clean_icon_path(raw: str) -> str:
    """DisplayIcon 清洗: 带引号/逗号索引/环境变量/尾部逗号都兼容。"""
    import os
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
        s = s.split(",")[0].strip()
    s = re.sub(r",\s*-?\d+\s*$", "", s).strip().strip('" ')
    return s


def _reg_display_icons() -> list:
    """注册表卸载项 → [{display, exe, location, icon}] (64/32 位 + 每用户视角)。"""
    out = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, path in roots:
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with key:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(key, i)
                    i += 1
                except OSError:
                    break
                try:
                    with winreg.OpenKey(key, sub) as k:
                        def val(n, default=""):
                            try:
                                v, _ = winreg.QueryValueEx(k, n)
                                return v if isinstance(v, str) else default
                            except OSError:
                                return default
                        display = (val("DisplayName") or "").strip()
                        if not display:
                            continue
                        icon = _clean_icon_path(val("DisplayIcon"))
                        location = os.path.expandvars(
                            val("InstallLocation").strip().strip('" '))
                        exe = (icon if icon.lower().endswith(".exe")
                               and Path(icon).exists() else "")
                        out.append({"display": display, "exe": exe,
                                    "location": location, "icon": icon,
                                    "src": "reg"})
                except OSError:
                    continue
    return out


def _program_dir_exes() -> list:
    """常见安装目录下的顶层应用 exe(带 Electron 特征优先)。"""
    out = []
    import os
    raw_bases = [
        (os.environ.get("LOCALAPPDATA", ""), "Programs"),
        (os.environ.get("ProgramFiles", ""), ""),
        (os.environ.get("ProgramFiles(x86)", ""), ""),
        (os.environ.get("ProgramW6432", ""), ""),
    ]
    bases, seen = [], set()
    for raw, sub in raw_bases:
        raw = (raw or "").strip()
        if not raw:
            continue
        base = Path(raw) / sub if sub else Path(raw)
        key = str(base).lower()
        if key in seen:
            continue
        seen.add(key)
        bases.append(base)
    for base in bases:
        if not base.is_dir():
            continue
        try:
            for d in base.iterdir():
                if not d.is_dir():
                    continue
                # 目录名同名 exe 或唯一主 exe
                exe = d / (d.name + ".exe")
                if not exe.exists():
                    exes = [x for x in d.glob("*.exe")
                            if not x.name.lower().startswith(("unins", "setup", "crash"))]
                    exe = exes[0] if len(exes) == 1 else None
                if not exe:
                    continue
                electron = (d / "resources" / "app.asar").exists()
                out.append({"display": d.name, "exe": str(exe),
                            "location": str(d), "src": "dir",
                            "electron": electron})
        except OSError:
            continue
    return out


def _is_excluded(display: str, exe: str) -> bool:
    t = (display + " " + exe).lower()
    return any(x in t for x in EXCLUDE)


def _slugify(display: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", display.lower()).strip("-")
    return s or "agent"


_DOUBAO_WORK_MARKS = ("doubaowork", "doubao work", "豆包工作")


def _is_doubao_work_name(display: str) -> bool:
    """豆包工作是独立应用, 不能套用豆包的 builtin/known 模板(2026-12-21)。"""
    t = display.lower()
    return any(m in t for m in _DOUBAO_WORK_MARKS)


def _match_builtin(display: str) -> str | None:
    if _is_doubao_work_name(display):
        return None
    t = display.lower()
    for name, kws in BUILTIN.items():
        if any(kw.lower() in t for kw in kws):
            return name
    return None


def _match_known(display: str) -> dict | None:
    if _is_doubao_work_name(display):
        return None
    for kw, sig in KNOWN.items():
        if kw.lower() in display.lower():
            return sig
    return None


def scan_installed(extra_exes: list | None = None) -> dict:
    """扫描本机 AI 应用 → {candidates: [...], builtin: [...]}。

    candidate: {name(slug), display, exe, known, verified, manifest}
    """
    seen = set()
    builtin_hits = {}
    candidates = []

    def port_for(idx: int) -> int:
        # 9230 起按序号分配(装的时候由 install 端再校验占用,不冲突即可)
        return 9230 + (idx % 40)

    raw = _reg_display_icons() + _program_dir_exes()
    pidx = 0
    slugs = set()
    for item in raw:
        display = (item.get("display") or "").strip()
        exe = item.get("exe") or ""
        loc = item.get("location") or ""
        key = (display.lower(), exe.lower() or loc.lower())
        if key in seen or not display:
            continue
        seen.add(key)
        if _is_excluded(display, exe or loc):
            continue
        if NOISE_PAT.match(display):
            continue  # 更新包/运行库/安装器噪音
        bi = _match_builtin(display)
        if bi:
            builtin_hits.setdefault(bi, display)
            continue
        sig = _match_known(display)
        electron = bool(item.get("electron"))
        if not sig and not _is_ai_candidate(display, electron):
            continue
        if not exe and not electron:
            continue  # 没有可启动 exe 的注册表残留不当候选
        slug = _slugify(display)[:32].strip("-")
        if not slug or slug in slugs:
            continue
        # update 后缀重复项(同一应用的 -update-xxx 变体)跳过
        if any(s.startswith(slug.split("-update")[0]) and s != slug for s in slugs):
            continue
        slugs.add(slug)
        port = port_for(pidx)
        pidx += 1
        cdp = {
            "port": port,
            "process_name": Path(exe).name if exe else "",
            "exe_candidates": [exe] if exe else [],
            "page_url_pattern": "",
            "input_selector": ".tiptap.ProseMirror, div[contenteditable=true], textarea",
            "send_mode": "enter",
            "real_mouse": bool(sig and sig.get("real_mouse")),
        }
        manifest = {
            "name": slug,
            "driver": "generic_cdp",
            "enabled": True,
            "timeout": 180,
            "description": "%s(一键扫描导入%s)" % (display,
                                                   ",已验证模板" if sig else ",未验证模板"),
            "match": {"en": [slug], "zh": [display]},
            "cdp": cdp,
            "models": {},
        }
        if sig and sig.get("template"):
            cdp.update(sig["template"])
        if sig and sig.get("models_tiers"):
            manifest["models"] = {"tiers": sig["models_tiers"]}
        candidates.append({
            "name": slug,
            "display": display,
            "exe": exe or loc,
            "known": bool(sig),
            "verified": bool(sig and sig.get("verified")),
            "electron": electron,
            "manifest": manifest,
        })

    # 追加用户手点 exe 的候选(前端"扫不到?手动指定 exe")
    for exe in extra_exes or []:
        p = Path(exe)
        if p.exists() and not _is_excluded(p.stem, exe):
            slug = _slugify(p.stem)
            candidates.append({
                "name": slug, "display": p.stem, "exe": str(p),
                "known": False, "verified": False, "electron": False,
                "manifest": {
                    "name": slug, "driver": "generic_cdp", "enabled": True,
                    "timeout": 180,
                    "description": "%s(手动指定导入,未验证)" % p.stem,
                    "match": {"en": [slug], "zh": [p.stem]},
                    "cdp": {"port": port_for(pidx), "process_name": p.name,
                            "exe_candidates": [str(p)], "page_url_pattern": "",
                            "input_selector": ".tiptap.ProseMirror, div[contenteditable=true], textarea",
                            "send_mode": "enter", "real_mouse": False},
                    "models": {},
                },
            })
            pidx += 1

    builtin_list = [{"name": k, "display": v} for k, v in sorted(builtin_hits.items())]
    return {"candidates": candidates, "builtin": builtin_list}
