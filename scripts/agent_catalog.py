# -*- coding: utf-8 -*-
"""agent_catalog.py —— 本机 Agent 自动发现 + 支持/适配目录(2026-12-17)。

设计目标:
  · 不依赖 AI：单程序按内置支持表(stdout 无窗口)扫描注册表/安装目录/PATH/
    配置目录/npm 全局，报告「已安装且已支持 / 已列入观察表 / 未知候选」；
  · 支持表(agent_catalog.json)随包发布，也可从官网 HTTPS 拉取更新并缓存
    (仅元数据/检测规则，不下载也不执行任何远程代码)；
  · 云端更新受 https + 域名白名单 + 禁重定向 + 大小/结构校验保护，缓存损坏
    自动回退内置表；
  · 扫描只读、不启动任何应用、不弹控制台。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

CATALOG_FILE = Path(__file__).resolve().with_name("agent_catalog.json")
REMOTE_URL = "https://botcabin.si/agent-catalog.json"
MAX_REMOTE_BYTES = 256 * 1024
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{1,48}$")
_KINDS = {"gui", "cli", "plugin"}
_STATUSES = {"supported", "watchlist"}
_LIST_FIELDS = ("commands", "aliases", "process_names", "install_dirs",
                "registry_keywords", "dirs_home", "npm_packages")
# task_queue 不可用时的兜底数据目录(模块常量, 离线沙盒才能重定向)
_FALLBACK_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _data_dir() -> Path:
    try:
        import task_queue
        return Path(task_queue.DATA_DIR)
    except Exception:
        return _FALLBACK_DATA_DIR


def _cache_file() -> Path:
    return _data_dir() / "agent_catalog_cache.json"


def _clean_list(v) -> list[str]:
    if not isinstance(v, list):
        return []
    out = []
    for x in v:
        if not isinstance(x, str):
            continue
        s = x.strip()
        if not s or len(s) > 120 or ".." in s or s.startswith(("/", "\\")):
            continue
        if not s:
            continue
        out.append(s)
    return out[:40]


def _validate_catalog(obj) -> dict:
    if not isinstance(obj, dict):
        raise ValueError("agent catalog 必须是 JSON 对象")
    try:
        version = int(obj.get("version") or 0)
    except (TypeError, ValueError):
        version = 0
    if version < 1:
        raise ValueError("agent catalog 缺少合法 version")
    raw_items = obj.get("items")
    if not isinstance(raw_items, list) or len(raw_items) > 200:
        raise ValueError("agent catalog items 非法")
    items = []
    seen = set()
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        aid = str(raw.get("id") or "").strip().lower()
        if not _ID_RE.match(aid) or aid in seen:
            continue
        name = str(raw.get("name") or aid).strip()[:80]
        kind = str(raw.get("kind") or "cli").lower()
        if kind not in _KINDS:
            kind = "cli"
        status = str(raw.get("status") or "watchlist").lower()
        if status not in _STATUSES:
            status = "watchlist"
        item = {
            "id": aid,
            "name": name,
            "kind": kind,
            "status": status,
            "mode": str(raw.get("mode") or ("builtin" if status == "supported" else "watchlist"))[:24],
            "driver": str(raw.get("driver") or "")[:64],
            "plugin": str(raw.get("plugin") or "")[:80],
            "notes": str(raw.get("notes") or "")[:300],
        }
        for key in _LIST_FIELDS:
            item[key] = _clean_list(raw.get(key))
        seen.add(aid)
        items.append(item)
    return {
        "version": version,
        "updated_at": str(obj.get("updated_at") or "")[:40],
        "items": items,
    }


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _merge_cloud(base: dict, cloud: dict) -> dict:
    """云端表只能补检测元数据/观察项，不能把未知项提升为 supported 或改驱动。

    supported 状态与 driver/plugin 只能由随包内置表 + 真实驱动代码决定；
    即使云端表/缓存被篡改，最多多出 watchlist 条目或检测提示，不能被
    用来激活任意插件/驱动。
    """
    bmap = {it["id"]: it for it in base.get("items") or []}
    merged = []
    for cit in cloud.get("items") or []:
        it = dict(cit)
        bit = bmap.get(it["id"])
        if bit:
            # 保留本地已支持项的状态/驱动字段；云端可更新说明/检测规则
            for key in ("status", "mode", "driver", "plugin"):
                it[key] = bit.get(key, "")
            if not it.get("name"):
                it["name"] = bit.get("name", it["id"])
        else:
            # 云端新增项只能是观察/识别规则，不能自带可执行驱动
            it["status"] = "watchlist"
            it["mode"] = "watchlist"
            it["driver"] = ""
            it["plugin"] = ""
        merged.append(it)
    # 内置已支持但云端未列出的条目仍保留，避免云端错误删除
    seen = {it["id"] for it in merged}
    for bid, bit in bmap.items():
        if bid not in seen and bit.get("status") == "supported":
            merged.append(bit)
    return {"version": cloud.get("version", base.get("version", 1)),
            "updated_at": cloud.get("updated_at") or base.get("updated_at", ""),
            "items": merged, "source": "cloud-cache"}


def load_catalog(use_cache: bool = True) -> dict:
    """内置表 + 校验通过的云端缓存；缓存版本不高于内置时用内置。"""
    try:
        base = _validate_catalog(_read_json(CATALOG_FILE))
        base["source"] = "bundled"
    except Exception:
        base = {"version": 1, "updated_at": "", "items": [], "source": "bundled"}
    if use_cache:
        cached = _read_json(_cache_file())
        if cached is not None:
            try:
                c = _validate_catalog(cached)
                if c["version"] > base["version"]:
                    return _merge_cloud(base, c)
            except Exception:
                pass
    return base


def _env_dir(name: str, fallback: str = "") -> Path | None:
    raw = (os.environ.get(name) or fallback or "").strip()
    return Path(raw) if raw else None


def _program_roots() -> list[Path]:
    """常见程序安装根目录；兼容 32/64 位视图、缺省环境变量与自定义目录。"""
    roots: list[Path] = []
    for name, fb in (("ProgramW6432", ""),
                     ("ProgramFiles", r"C:\Program Files"),
                     ("ProgramFiles(x86)", r"C:\Program Files (x86)")):
        p = _env_dir(name, fb)
        if p:
            roots.append(p)
    local = _env_dir("LOCALAPPDATA")
    if local:
        roots.append(local / "Programs")
        # 部分应用直接装在 LOCALAPPDATA\<名称> 而非 Programs 下
        roots.append(local)
    for raw in os.environ.get("BOTCABIN_AGENT_DIRS", "").split(os.pathsep):
        if raw.strip():
            roots.append(Path(raw.strip()))
    out, seen = [], set()
    for p in roots:
        try:
            key = str(p.resolve()).lower()
        except Exception:
            key = str(p).lower()
        if key in seen or not p.is_dir():
            continue
        seen.add(key)
        out.append(p)
    return out


def _npm_roots() -> list[Path]:
    """npm / pnpm 全局 node_modules 根（不依赖固定 pnpm 版本号）。"""
    roots: list[Path] = []
    appdata = _env_dir("APPDATA")
    if appdata:
        roots.append(appdata / "npm" / "node_modules")
    local = _env_dir("LOCALAPPDATA")
    if local:
        global_root = local / "pnpm" / "global"
        try:
            for child in global_root.iterdir():
                if child.is_dir():
                    roots.append(child / "node_modules")
        except OSError:
            pass
        roots.append(global_root / "5" / "node_modules")
    pnpm_home = _env_dir("PNPM_HOME")
    if pnpm_home:
        roots.append(pnpm_home / "node_modules")
        try:
            for child in pnpm_home.iterdir():
                if child.is_dir():
                    roots.append(child / "node_modules")
        except OSError:
            pass
    prefix = _env_dir("NPM_CONFIG_PREFIX")
    if prefix:
        roots.append(prefix / "node_modules")
    out, seen = [], set()
    for p in roots:
        key = str(p).lower()
        if key in seen or not p.is_dir():
            continue
        seen.add(key)
        out.append(p)
    return out


def _which_command(cmd: str) -> str | None:
    """定位命令；显式兜底 PATHEXT，避免精简 Windows 环境缺该变量时漏掉 .cmd/.bat。"""
    try:
        w = shutil.which(cmd)
    except Exception:
        w = None
    if w:
        return w
    if not cmd or os.path.isabs(cmd):
        return None
    exts = [e.strip().lower() for e in
            (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";")
            if e.strip()]
    if any(cmd.lower().endswith(e) for e in exts):
        return None
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        d = d.strip().strip('"')
        if not d:
            continue
        for ext in exts:
            p = Path(d) / (cmd + ext)
            try:
                if p.is_file():
                    return str(p)
            except OSError:
                continue
    return None


def _registry_entries() -> list[dict]:
    try:
        import agent_scan
        return agent_scan._reg_display_icons() or []
    except Exception:
        return []


def _match_reg(item: dict, entries: list[dict]) -> tuple[bool, str]:
    keys = [x.lower() for x in
            [item.get("id", ""), item.get("name", "")]
            + list(item.get("aliases") or [])
            + list(item.get("registry_keywords") or [])
            if x]
    item_id = str(item.get("id") or "").lower()
    for e in entries:
        disp = str(e.get("display") or "").lower()
        if not disp:
            continue
        hay = " ".join(str(e.get(k) or "") for k in
                       ("display", "location", "exe", "icon")).lower()
        is_ai = ("workbuddy ai" in hay or "workbuddyai" in hay)
        if item_id == "workbuddy" and is_ai:
            continue
        if item_id == "workbuddy-ai" and not is_ai:
            continue
        if any(k and (k in disp or k in hay) for k in keys):
            path = str(e.get("exe") or e.get("location") or "")
            if not path:
                icon = str(e.get("icon") or "")
                path = icon if icon.lower().endswith(".exe") else ""
            return True, path
    return False, ""


def scan_installed(catalog: dict | None = None) -> dict:
    """只读扫描本机已安装/已配置的 Agent（不启动程序、不弹窗口）。"""
    cat = catalog if isinstance(catalog, dict) else load_catalog()
    entries = _registry_entries()
    roots = _program_roots()
    npm_roots = _npm_roots()
    home = Path(os.environ.get("USERPROFILE") or str(Path.home()))
    installed = []
    for item in cat.get("items") or []:
        hits: list[str] = []
        paths: list[str] = []
        for cmd in item.get("commands") or []:
            w = _which_command(cmd)
            if w:
                hits.append("command:" + cmd)
                paths.append(w)
        for rel in item.get("dirs_home") or []:
            p = home / rel
            if p.is_dir():
                hits.append("config:" + rel)
                paths.append(str(p))
        for pkg in item.get("npm_packages") or []:
            for nroot in npm_roots:
                p = nroot / Path(*pkg.split("/"))
                if p.is_dir():
                    hits.append("npm:" + pkg)
                    paths.append(str(p))
                    break
        for dname in item.get("install_dirs") or []:
            for root in roots:
                p = root / dname
                if p.is_dir():
                    hits.append("install:" + dname)
                    paths.append(str(p))
                    break
        hit_reg, reg_path = _match_reg(item, entries)
        if hit_reg:
            hits.append("registry")
            if reg_path:
                paths.append(reg_path)
        if not hits:
            continue
        installed.append({
            "id": item["id"],
            "name": item["name"],
            "kind": item["kind"],
            "status": item["status"],
            "mode": item.get("mode") or "",
            "driver": item.get("driver") or "",
            "plugin": item.get("plugin") or "",
            "notes": item.get("notes") or "",
            "installed": True,
            "hits": hits,
            "path": paths[0] if paths else "",
            "paths": paths[:5],
        })
    # 未知候选：沿用 agent_scan 的通用扫描，但不把已入表的重复算进来
    unknown = []
    try:
        import agent_scan
        known_names = set()
        for it in cat.get("items") or []:
            known_names.add(str(it.get("name") or "").lower())
            for a in it.get("aliases") or []:
                known_names.add(str(a).lower())
        raw = agent_scan.scan_installed() or {}
        for c in raw.get("candidates") or []:
            disp = str(c.get("display") or "").lower()
            if any(k and k in disp for k in known_names):
                continue
            unknown.append({
                "name": c.get("name"), "display": c.get("display"),
                "exe": c.get("exe"), "electron": bool(c.get("electron")),
            })
    except Exception:
        unknown = []
    supported_n = sum(1 for x in installed if x["status"] == "supported")
    return {
        "ok": True,
        "version": cat.get("version"),
        "updated_at": cat.get("updated_at"),
        "source": cat.get("source", "bundled"),
        "installed": installed,
        "supported_n": supported_n,
        "watchlist_n": len(installed) - supported_n,
        "unknown_candidates": unknown[:20],
        "ts": time.time(),
    }


def refresh_remote(url: str = REMOTE_URL, timeout: float = 6.0) -> dict:
    """从官网拉取支持表(仅元数据)并缓存；失败保留旧缓存/内置表。"""
    try:
        import updater
        safe_url = updater.validate_download_url(url)
        req = urllib.request.Request(safe_url, headers={
            "User-Agent": "BotCabin-AgentCatalog/1.0",
            "Accept": "application/json",
        })
        opener = updater._reject_redirect()
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_REMOTE_BYTES + 1)
        if len(raw) > MAX_REMOTE_BYTES:
            raise ValueError("agent catalog 过大")
        data = _validate_catalog(json.loads(raw.decode("utf-8-sig")))
        cache = _cache_file()
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name(cache.name + ".tmp%d" % os.getpid())
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, cache)
        return {"ok": True, "version": data["version"],
                "count": len(data["items"]), "message": "支持表已更新"}
    except Exception as e:
        return {"ok": False, "message": str(e)[:160]}


def catalog_json() -> str:
    try:
        return json.dumps(scan_installed(), ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "installed": [],
                           "message": str(e)[:160]}, ensure_ascii=False)
