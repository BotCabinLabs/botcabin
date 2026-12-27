# -*- coding: utf-8 -*-
"""opencode_compat.py —— OpenCode 原生扩展（插件/技能/MCP/provider）只读发现层（2026-12-26）。

设计目标（回应“不僵硬移植 Magpie”）：
  · **OpenCode 是第一等扩展宿主**，不需要目标机器安装 Magpie：
    直接按 OpenCode 公开契约读取配置与目录（兼容 OpenCode 1.x 与 2.x 字段）：
      - 配置：~/.config/opencode/opencode.json(c)、OPENCODE_CONFIG、
        OPENCODE_CONFIG_DIR、OPENCODE_CONFIG_CONTENT、项目及祖先目录
        opencode.json(c) / .opencode/opencode.json(c)
      - 插件：plugins（v2）/ plugin（v1）数组、~/.config/opencode/plugins、
        项目 .opencode/plugins；npm spec 或本地目录；只读 package.json/exports 元数据，
        **绝不执行插件 JS/TS 代码**
      - 技能：~/.config/opencode/skills、~/.claude/skills、~/.agents/skills、
        项目 .opencode/skills/.claude/skills/.agents/skills、配置 skills 数组；
        解析 SKILL.md frontmatter（name/description/autoinvoke/disable）
      - MCP：v2 `mcp.servers` 与 v1 `mcp` map；只返回名称/类型/程序名/参数个数/
        环境变量名/远程 host；**绝不读取或返回 env/header 值**
      - provider：配置 provider/providers 的 provider id 与 model id（不读 options/密钥）
  · **Magpie 仅是可选增强**：本模块不 import magpie_compat，不读 ~/.config/magpie；
    目标机器无 Magpie 时 OpenCode 原生扩展照常发现、能力照常工作。

安全/隐私：
  · 绝不读取 auth.json / service.json / 任何凭据；
  · 所有返回结构白名单重建，无绝对路径、无 env/header 值、无 token/账号；
  · 只读、零网络、零外部依赖。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

_CACHE: dict = {}
_CACHE_TTL = 5.0
_MAX_FILES = 400
_MAX_MD_BYTES = 64 * 1024
_MAX_SKILLS = 200
_MAX_PLUGINS = 100
_MAX_MCP = 100
_MAX_MODELS_PER_PROVIDER = 80

_HIDDEN_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv"}
_PLUGIN_FILE_EXTS = {".js", ".ts", ".mjs", ".cjs", ".mts", ".cts", ".tsx", ".jsx"}
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,79}$")


# ------------------------------------------------------------------ paths / config

def config_dir(home: Path | None = None, config_dir_override: str | Path | None = None) -> Path:
    if config_dir_override:
        return Path(config_dir_override).expanduser()
    env = os.environ.get("OPENCODE_CONFIG_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if base:
        return Path(base).expanduser() / "opencode"
    h = Path(home) if home else Path.home()
    return h / ".config" / "opencode"


def _read_text(path: Path, limit: int | None = None) -> str | None:
    try:
        if limit and path.stat().st_size > limit:
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def _strip_jsonc(text: str) -> str:
    """Strip // and /* */ comments + trailing commas outside strings (JSONC)."""
    out = []
    i, n = 0, len(text or "")
    in_str = False
    quote = ""
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                in_str = False
            i += 1
            continue
        if c in ('"', "'"):
            in_str = True
            quote = c
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            if j < 0:
                break
            out.append("\n")
            i = j + 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            if j < 0:
                break
            out.append(" ")
            i = j + 2
            continue
        out.append(c)
        i += 1
    s = "".join(out)
    # remove trailing commas before } or ]
    s = re.sub(r",(\s*[}\]])", r"\1", s)
    return s


def _read_jsonc(path: Path) -> dict | None:
    txt = _read_text(path, limit=512 * 1024)
    if txt is None:
        return None
    try:
        doc = json.loads(_strip_jsonc(txt))
    except Exception:
        return None
    return doc if isinstance(doc, dict) else None


def _ancestors(cwd: str | Path, project_root: str | Path | None = None) -> list[Path]:
    """Ancestors farthest→closest; stop at project_root when supplied (for project scans)."""
    try:
        cur = Path(cwd).expanduser().resolve()
    except OSError:
        cur = Path(cwd).expanduser()
    stop = None
    if project_root:
        try:
            stop = Path(project_root).expanduser().resolve()
        except OSError:
            stop = None
    out: list[Path] = []
    while True:
        out.append(cur)
        if stop is not None and cur == stop:
            break
        if cur.parent == cur:
            break
        cur = cur.parent
    return list(reversed(out))


def config_paths(cwd: str | Path | None = None, home: Path | None = None,
                 config_dir_override: str | Path | None = None,
                 project_root: str | Path | None = None) -> list[tuple[str, Path]]:
    """Low→high precedence config documents: [(scope_label, path), ...]."""
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()

    def add(scope: str, p: Path):
        try:
            k = os.path.normcase(str(p.resolve()))
        except OSError:
            k = os.path.normcase(str(p))
        if k in seen or not p.is_file() or p.suffix.lower() not in (".json", ".jsonc"):
            return
        seen.add(k)
        out.append((scope, p))

    cdir = config_dir(home=home, config_dir_override=config_dir_override)
    for name in ("opencode.json", "opencode.jsonc"):
        add("global", cdir / name)
    env_cfg = os.environ.get("OPENCODE_CONFIG", "").strip()
    if env_cfg:
        add("env", Path(env_cfg).expanduser())
    if cwd:
        ancestors = _ancestors(cwd, project_root)
        # farther ancestors first (low → high), same as OpenCode merge order
        for base in ancestors:
            for name in ("opencode.json", "opencode.jsonc"):
                add("project", base / name)
        for base in ancestors:
            for name in ("opencode.json", "opencode.jsonc"):
                add("project-dotopencode", base / ".opencode" / name)
    return out


def _config_documents(cwd: str | Path | None = None, home: Path | None = None,
                      config_dir_override: str | Path | None = None,
                      project_root: str | Path | None = None) -> list[tuple[str, dict]]:
    docs: list[tuple[str, dict]] = []
    content = os.environ.get("OPENCODE_CONFIG_CONTENT", "").strip()
    if content:
        try:
            doc = json.loads(_strip_jsonc(content))
            if isinstance(doc, dict):
                docs.append(("env-content", doc))
        except Exception:
            pass
    for scope, path in config_paths(cwd=cwd, home=home,
                                    config_dir_override=config_dir_override,
                                    project_root=project_root):
        doc = _read_jsonc(path)
        if doc is not None:
            docs.append((scope, doc))
    return docs


# ------------------------------------------------------------------ sanitizers

def _safe_text(v, limit: int = 160) -> str:
    if not isinstance(v, str):
        return ""
    return re.sub(r"\s+", " ", v).strip()[:limit]


def _safe_name(v, limit: int = 80) -> str:
    s = _safe_text(v, limit)
    return s if s and re.match(r"^[A-Za-z0-9][A-Za-z0-9_.\-/ :@]*$", s) else ""


def _host_only(url) -> str:
    s = _safe_text(url, 300)
    m = re.match(r"^(https?)://([^/\s?#]+)", s, re.I)
    if not m:
        return ""
    host = m.group(2).rsplit("@", 1)[-1]
    return m.group(1).lower() + "://" + host[:120]


def _basename_program(cmd) -> str:
    first = ""
    if isinstance(cmd, list) and cmd:
        first = str(cmd[0] or "")
    elif isinstance(cmd, str):
        first = cmd
    first = first.strip().strip('"').replace("\\", "/")
    name = first.rsplit("/", 1)[-1]
    return _safe_text(name, 60)


# ------------------------------------------------------------------ plugins

def _npm_package_from_spec(spec: str) -> str:
    s = _safe_text(spec, 160)
    if not s or _is_local_spec(s) or s.startswith(("git+", "github:", "git@")):
        return ""
    if s.startswith("@"):
        parts = s.split("@")
        # @scope/name@version -> ['', 'scope/name', 'version'] or ['', 'scope/name']
        return ("@" + parts[1]) if len(parts) >= 2 and "/" in parts[1] else ""
    return s.split("@", 1)[0]


def _is_local_spec(spec: str) -> bool:
    s = (spec or "").strip()
    return bool(s and (s.startswith((".", "/", "~", "file:")) or re.match(r"^[A-Za-z]:[\\/]", s)))


def _resolve_local_spec(spec: str, base_dirs: list[Path]) -> Path | None:
    s = str(spec or "").strip()
    if s.startswith("file://"):
        s = s[7:]
    try:
        p = Path(s).expanduser()
    except Exception:
        return None
    cands = [p] if p.is_absolute() else [b / p for b in base_dirs]
    for c in cands:
        try:
            if c.is_dir():
                return c
        except OSError:
            continue
    return None


def _package_meta(pkg_dir: Path) -> dict:
    info = {"package_name": "", "version": "", "parts": [], "keywords": []}
    try:
        doc = _read_jsonc(pkg_dir / "package.json")
    except Exception:
        doc = None
    if not isinstance(doc, dict):
        return info
    info["package_name"] = _safe_text(doc.get("name"), 120)
    info["version"] = _safe_text(doc.get("version"), 40)
    kw = doc.get("keywords") if isinstance(doc.get("keywords"), list) else []
    info["keywords"] = [_safe_text(x, 32).lower() for x in kw
                        if isinstance(x, str) and _safe_text(x, 32)][:12]
    exp = doc.get("exports")
    parts = []
    if isinstance(exp, dict):
        keymap = {".": "server", "./server": "server", "./tui": "tui",
                  "./gui-experimental": "gui", "./gui": "gui", "./rpc": "rpc"}
        for k in exp.keys():
            kk = str(k)
            if kk in keymap:
                parts.append(keymap[kk])
    if not parts:
        # bare-filename fallback documented by OpenCode
        for cand, part in (("server", "server"), ("index", "server"),
                           ("tui", "tui"), ("plugin.toml", "gui")):
            for ext in ("", ".ts", ".tsx", ".js", ".mjs"):
                if (pkg_dir / (cand + ext)).is_file():
                    parts.append(part)
                    break
    info["parts"] = sorted(set(parts))
    return info


def _resolve_npm_package_dir(pkg_name: str, base_dirs: list[Path]) -> Path | None:
    if not pkg_name or "/" in pkg_name.replace("@", "", 1) and not pkg_name.startswith("@"):
        return None
    rel = Path(*pkg_name.split("/"))
    for b in base_dirs:
        for nm in (b / "node_modules" / rel,):
            try:
                if nm.is_dir():
                    return nm
            except OSError:
                continue
    return None


def _plugin_entry(spec: str, scope: str, base_dirs: list[Path],
                  kind_hint: str = "config") -> dict | None:
    raw = _safe_text(spec, 200)
    if not raw or raw.startswith("-") or raw == "*":
        return None
    # tuple/list form [spec, options] is handled by caller before here
    local = _is_local_spec(raw)
    entry = {
        "id": "",
        "spec": "",
        "source_scope": scope,
        "host": "opencode",
        "kind": "plugin",
        "local": local,
        "installed": False,
        "package_name": "",
        "version": "",
        "parts": [],
        "entry": kind_hint,
    }
    if local:
        d = _resolve_local_spec(raw, base_dirs)
        if d:
            meta = _package_meta(d)
            pid = meta["package_name"] or d.name or "local-plugin"
            entry.update({
                "id": _safe_text(pid, 100),
                "spec": "local:" + _safe_text(pid, 100),
                "installed": True,
                "package_name": meta["package_name"],
                "version": meta["version"],
                "parts": meta["parts"],
            })
            return entry
        name = Path(raw.replace("file://", "")).name or "local-plugin"
        entry.update({"id": _safe_text(name, 100), "spec": "local:" + _safe_text(name, 100)})
        return entry
    pkg = _npm_package_from_spec(raw)
    if not pkg:
        return None
    entry["spec"] = _safe_text(raw, 160)
    entry["id"] = _safe_text(pkg, 100)
    entry["package_name"] = _safe_text(pkg, 120)
    pdir = _resolve_npm_package_dir(pkg, base_dirs)
    if pdir:
        meta = _package_meta(pdir)
        entry["installed"] = True
        entry["version"] = meta["version"] or entry["version"]
        entry["parts"] = meta["parts"]
    return entry


def _auto_plugin_dirs(cwd: str | Path | None, home: Path | None,
                      cdir: Path,
                      project_root: str | Path | None = None) -> list[tuple[str, Path]]:
    dirs: list[tuple[str, Path]] = []
    d = cdir / "plugins"
    if d.is_dir():
        dirs.append(("global", d))
    if cwd:
        for base in _ancestors(cwd, project_root):
            d = base / ".opencode" / "plugins"
            if d.is_dir():
                dirs.append(("project", d))
    return dirs


def _scan_plugin_dir(d: Path, scope: str) -> list[dict]:
    out = []
    try:
        children = sorted(d.iterdir(), key=lambda x: x.name.lower())
    except OSError:
        return out
    for c in children[:_MAX_PLUGINS]:
        if c.name.startswith(".") or c.name in _HIDDEN_DIRS:
            continue
        if c.is_file() and c.suffix.lower() in _PLUGIN_FILE_EXTS:
            stem = c.stem
            if not stem:
                continue
            out.append({
                "id": _safe_text(stem, 100), "spec": "local:" + _safe_text(stem, 100),
                "source_scope": scope, "host": "opencode", "kind": "plugin",
                "local": True, "installed": True, "package_name": "",
                "version": "", "parts": ["server"], "entry": "auto-dir",
            })
        elif c.is_dir():
            meta = _package_meta(c)
            pid = meta["package_name"] or c.name
            out.append({
                "id": _safe_text(pid, 100), "spec": "local:" + _safe_text(pid, 100),
                "source_scope": scope, "host": "opencode", "kind": "plugin",
                "local": True, "installed": True, "package_name": meta["package_name"],
                "version": meta["version"], "parts": meta["parts"], "entry": "auto-dir",
            })
    return out


def discover_plugins(cwd: str | Path | None = None, home: Path | None = None,
                     config_dir_override: str | Path | None = None,
                     docs: list[tuple[str, dict]] | None = None,
                     project_root: str | Path | None = None) -> list[dict]:
    cdir = config_dir(home=home, config_dir_override=config_dir_override)
    paths = config_paths(cwd=cwd, home=home, config_dir_override=config_dir_override,
                         project_root=project_root)
    if docs is None:
        docs = _config_documents(cwd=cwd, home=home,
                                 config_dir_override=config_dir_override,
                                 project_root=project_root)
    # OpenCode resolves relative plugin paths against the config file that contains them
    base_dirs = [cdir] + [p.parent for _scope, p in paths]
    if cwd:
        try:
            base_dirs.append(Path(cwd).expanduser().resolve())
            base_dirs.append(Path(cwd).expanduser().resolve() / ".opencode")
        except OSError:
            pass
    entries: dict[str, dict] = {}
    order = []
    for scope, doc in docs:
        arr = doc.get("plugins")
        if not isinstance(arr, list):
            arr = doc.get("plugin") if isinstance(doc.get("plugin"), list) else []
        for it in arr:
            spec = ""
            options_keys = []
            if isinstance(it, str):
                spec = it
            elif isinstance(it, dict):
                spec = str(it.get("package") or "")
                if isinstance(it.get("options"), dict):
                    options_keys = sorted(str(k) for k in it["options"].keys())[:12]
            elif isinstance(it, list) and it and isinstance(it[0], str):
                spec = it[0]
                if len(it) > 1 and isinstance(it[1], dict):
                    options_keys = sorted(str(k) for k in it[1].keys())[:12]
            e = _plugin_entry(spec, scope, base_dirs, kind_hint="config")
            if not e:
                continue
            if options_keys:
                e["option_keys"] = options_keys
            kid = e["id"] or e["spec"]
            if kid not in entries:
                order.append(kid)
            entries[kid] = e
    for scope, d in _auto_plugin_dirs(cwd, home, cdir, project_root=project_root):
        for e in _scan_plugin_dir(d, scope):
            kid = e["id"] or e["spec"]
            if kid not in entries:
                order.append(kid)
                entries[kid] = e
    return [entries[k] for k in order[:_MAX_PLUGINS]]


# ------------------------------------------------------------------ skills

def _skill_id(path: Path, root: Path) -> str:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return path.stem
    if path.name.lower() == "skill.md":
        return path.parent.name
    return path.stem


def _parse_skill_frontmatter(path: Path) -> dict | None:
    txt = _read_text(path, limit=_MAX_MD_BYTES)
    if txt is None:
        return None
    meta: dict = {"name": "", "description": "", "autoinvoke": True}
    m = re.match(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", txt, re.S)
    if not m:
        return None
    block = m.group(1)
    in_meta = False
    for raw_line in block.splitlines():
        line = raw_line.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")):
            in_meta = line.strip().lower() == "metadata:"
        stripped = line.strip()
        if stripped.startswith("name:") and not in_meta:
            meta["name"] = _safe_text(stripped.split(":", 1)[1].strip().strip('"\''), 100)
        elif stripped.startswith("description:") and not in_meta:
            meta["description"] = _safe_text(
                stripped.split(":", 1)[1].strip().strip('"\''), 240)
        elif stripped.startswith("disable-model-invocation:"):
            meta["autoinvoke"] = stripped.split(":", 1)[1].strip().lower() not in ("true", "1", "yes")
        elif stripped.startswith("opencode/autoinvoke:"):
            meta["autoinvoke"] = stripped.split(":", 1)[1].strip().lower() not in ("false", "0", "no")
    return meta


def _scan_skill_root(root: Path, scope: str) -> list[dict]:
    out = []
    try:
        if not root.is_dir():
            return out
    except OSError:
        return out
    scanned = 0
    try:
        walker = os.walk(str(root))
    except OSError:
        return out
    for dirpath, dirs, files in walker:
        base = Path(dirpath)
        try:
            rel_depth = len(base.relative_to(root).parts)
        except ValueError:
            rel_depth = 0
        dirs[:] = sorted([d for d in dirs if not d.startswith(".") and d not in _HIDDEN_DIRS])
        if rel_depth >= 6:
            dirs[:] = []
        for fn in sorted(files):
            low = fn.lower()
            if not low.endswith(".md"):
                continue
            if scanned >= _MAX_FILES or len(out) >= _MAX_SKILLS:
                return out
            p = base / fn
            fm = _parse_skill_frontmatter(p)
            scanned += 1
            if not fm:
                continue
            sid = _skill_id(p, root)
            desc = fm["description"]
            out.append({
                "id": _safe_text(sid, 100),
                "name": _safe_text(fm["name"] or sid, 100),
                "description": desc,
                "auto_invoke": bool(fm["autoinvoke"]),
                "hidden": not bool(fm["autoinvoke"]),
                "usable": bool(desc),
                "source_scope": scope,
                "kind": "skill",
            })
        # A directory with SKILL.md counts as one skill; do not search deeper inside it
        # (its references/*.md belong to the skill, they are not standalone skills).
        if any(fn.lower() == "skill.md" for fn in files):
            dirs[:] = []
    return out


def _skill_root_dirs(cwd: str | Path | None, home: Path | None, cdir: Path,
                     explicit_entries: list[dict],
                     project_root: str | Path | None = None) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    h = Path(home) if home else Path.home()
    # global compatibility dirs (low → high)
    roots.append(("global-claude", h / ".claude" / "skills"))
    roots.append(("global-agents", h / ".agents" / "skills"))
    roots.append(("global-opencode", cdir / "skills"))
    if cwd:
        try:
            hres = h.resolve()
        except OSError:
            hres = h
        for base in _ancestors(cwd, project_root):
            try:
                bres = base.resolve()
            except OSError:
                bres = base
            if bres != hres:
                # home compatibility dirs already covered by global scans; don't
                # relabel them as project scope when cwd lives under home
                roots.append(("project-claude", base / ".claude" / "skills"))
                roots.append(("project-agents", base / ".agents" / "skills"))
            roots.append(("project-opencode", base / ".opencode" / "skills"))
    for ent in explicit_entries:
        if ent.get("remote"):
            continue
        roots.append((ent["scope"], ent["path"]))
    return roots


def discover_skills(cwd: str | Path | None = None, home: Path | None = None,
                    config_dir_override: str | Path | None = None,
                    docs: list[tuple[str, dict]] | None = None,
                    project_root: str | Path | None = None) -> list[dict]:
    cdir = config_dir(home=home, config_dir_override=config_dir_override)
    if docs is None:
        docs = _config_documents(cwd=cwd, home=home,
                                 config_dir_override=config_dir_override,
                                 project_root=project_root)
    explicit_dirs: list[dict] = []
    remote: list[dict] = []
    for scope, doc in docs:
        arr = doc.get("skills")
        if not isinstance(arr, list):
            continue
        for raw in arr:
            if not isinstance(raw, str) or not raw.strip():
                continue
            s = raw.strip()
            if s.startswith(("http://", "https://")):
                host = _host_only(s)
                if host:
                    remote.append({"id": "remote:" + host, "kind": "skill-catalog",
                                   "source_scope": scope, "remote": True,
                                   "url_host": host})
                continue
            p = Path(os.path.expanduser(s))
            if not p.is_absolute():
                base = Path(cwd).expanduser() if cwd else cdir
                p = base / p
            explicit_dirs.append({"scope": scope, "path": p})
    merged: dict[str, dict] = {}
    order: list[str] = []
    for scope, root in _skill_root_dirs(cwd, home, cdir, explicit_dirs,
                                        project_root=project_root):
        for item in _scan_skill_root(root, scope):
            sid = item["id"]
            if not sid:
                continue
            if sid not in merged:
                order.append(sid)
                merged[sid] = item
            else:
                # Higher precedence (later source) replaces but keeps order.
                merged[sid] = item
    out = [merged[k] for k in order[:_MAX_SKILLS]]
    for r in remote[:_MAX_SKILLS]:
        if r["id"] not in merged:
            out.append(r)
    return out


# ------------------------------------------------------------------ MCP

def _sanitize_mcp(name: str, raw: dict, scope: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    typ = str(raw.get("type") or "").strip().lower()
    if typ not in ("local", "remote"):
        return None
    disabled = bool(raw.get("disabled"))
    if "enabled" in raw and raw.get("enabled") is False:
        disabled = True
    out = {
        "name": _safe_text(name, 80),
        "type": typ,
        "disabled": disabled,
        "enabled": not disabled,
        "source_scope": scope,
    }
    if typ == "local":
        cmd = raw.get("command")
        out["program"] = _basename_program(cmd)
        out["arg_count"] = max(0, len(cmd) - 1) if isinstance(cmd, list) else 0
        env = raw.get("environment")
        out["env_keys"] = sorted(
            [_safe_text(k, 48) for k in env.keys() if _safe_text(k, 48)])[:20] if isinstance(env, dict) else []
        out["cwd_configured"] = bool(raw.get("cwd"))
    else:
        out["url_host"] = _host_only(raw.get("url"))
        header_s = raw.get("headers")
        out["header_keys"] = sorted(
            [_safe_text(k, 48) for k in header_s.keys() if _safe_text(k, 48)])[:20] if isinstance(header_s, dict) else []
        oauth = raw.get("oauth")
        out["oauth"] = False if oauth is False else (True if isinstance(oauth, dict) or oauth is True else None)
    if isinstance(raw.get("timeout"), (int, float)):
        out["timeout_ms"] = int(raw["timeout"])
    return out


def discover_mcp(cwd: str | Path | None = None, home: Path | None = None,
                 config_dir_override: str | Path | None = None,
                 docs: list[tuple[str, dict]] | None = None,
                 project_root: str | Path | None = None) -> list[dict]:
    if docs is None:
        docs = _config_documents(cwd=cwd, home=home,
                                 config_dir_override=config_dir_override,
                                 project_root=project_root)
    merged: dict[str, dict] = {}
    order: list[str] = []
    for scope, doc in docs:
        m = doc.get("mcp")
        if not isinstance(m, dict):
            continue
        servers = None
        if isinstance(m.get("servers"), dict):
            servers = m.get("servers")
        elif any(isinstance(v, dict) and str(v.get("type") or "").lower() in ("local", "remote")
                 for v in m.values()):
            # OpenCode 1.x: mcp: {name: {type, ...}}
            servers = {k: v for k, v in m.items()
                       if isinstance(v, dict) and str(v.get("type") or "").lower() in ("local", "remote")}
        if not isinstance(servers, dict):
            continue
        for name, raw in servers.items():
            if not isinstance(raw, dict):
                continue
            safe = _sanitize_mcp(str(name), raw, scope)
            if not safe or not safe["name"]:
                continue
            if safe["name"] not in merged:
                order.append(safe["name"])
            merged[safe["name"]] = safe
    return [merged[k] for k in order[:_MAX_MCP]]


# ------------------------------------------------------------------ providers / agents

def _safe_id_list(seq, limit: int = _MAX_MODELS_PER_PROVIDER) -> list[str]:
    out = []
    if isinstance(seq, dict):
        seq = list(seq.keys())
    if not isinstance(seq, list):
        return out
    for x in seq[:limit * 4]:
        s = _safe_text(x, 100)
        if re.match(r"^[A-Za-z0-9][A-Za-z0-9_.\-/:@+]{0,119}$", s):
            out.append(s)
        if len(out) >= limit:
            break
    return out


def discover_providers(cwd: str | Path | None = None, home: Path | None = None,
                       config_dir_override: str | Path | None = None,
                       docs: list[tuple[str, dict]] | None = None,
                       project_root: str | Path | None = None) -> dict:
    if docs is None:
        docs = _config_documents(cwd=cwd, home=home,
                                 config_dir_override=config_dir_override,
                                 project_root=project_root)
    merged: dict[str, dict] = {}
    order: list[str] = []
    disabled: set[str] = set()
    enabled_only: list[str] = []
    for scope, doc in docs:
        provs = None
        if isinstance(doc.get("providers"), dict):
            provs = doc.get("providers")
        elif isinstance(doc.get("provider"), dict):
            provs = doc.get("provider")
        if isinstance(provs, dict):
            for pname, p in provs.items():
                pid = _safe_text(pname, 80)
                if not pid or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$", pid):
                    continue
                models = _safe_id_list((p or {}).get("models") if isinstance(p, dict) else [])
                if pid not in merged:
                    order.append(pid)
                merged[pid] = {
                    "id": pid,
                    "model_ids": models,
                    "model_count": len(models),
                    "source_scope": scope,
                }
        for k in ("disabled_providers",):
            arr = doc.get(k)
            if isinstance(arr, list):
                for x in arr:
                    s = _safe_text(x, 80)
                    if s:
                        disabled.add(s)
        arr = doc.get("enabled_providers")
        if isinstance(arr, list):
            enabled_only = [_safe_text(x, 80) for x in arr if _safe_text(x, 80)]
    return {
        "providers": [merged[k] for k in order],
        "disabled_providers": sorted(disabled),
        "enabled_providers": enabled_only,
    }


def _discover_named_maps(docs: list[tuple[str, dict]], keys: tuple[str, ...]) -> list[str]:
    merged: dict[str, dict] = {}
    for scope, doc in docs:
        for key in keys:
            m = doc.get(key)
            if not isinstance(m, dict):
                continue
            for name in m.keys():
                s = _safe_text(name, 80)
                if s and re.match(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]{0,63}$", s):
                    merged[s] = {"name": s, "source_scope": scope}
    return [merged[k]["name"] for k in sorted(merged.keys())]


# ------------------------------------------------------------------ public API

def inventory(cwd: str | Path | None = None, home: Path | None = None,
              config_dir_override: str | Path | None = None,
              force: bool = False,
              project_root: str | Path | None = None) -> dict:
    """Sanitized OpenCode-native extension inventory (read-only, no Magpie needed)."""
    key = (str(cwd or ""), str(home or ""), str(config_dir_override or ""),
           str(project_root or ""),
           os.environ.get("OPENCODE_CONFIG", ""),
           os.environ.get("OPENCODE_CONFIG_DIR", ""),
           os.environ.get("XDG_CONFIG_HOME", ""))
    now = time.time()
    if not force:
        ent = _CACHE.get(key)
        if ent and now - ent["ts"] < _CACHE_TTL:
            return ent["data"]
    docs = _config_documents(cwd=cwd, home=home,
                             config_dir_override=config_dir_override,
                             project_root=project_root)
    cdir = config_dir(home=home, config_dir_override=config_dir_override)
    plugins = discover_plugins(cwd=cwd, home=home,
                               config_dir_override=config_dir_override, docs=docs,
                               project_root=project_root)
    skills = discover_skills(cwd=cwd, home=home,
                             config_dir_override=config_dir_override, docs=docs,
                             project_root=project_root)
    mcp = discover_mcp(cwd=cwd, home=home,
                       config_dir_override=config_dir_override, docs=docs,
                       project_root=project_root)
    prov = discover_providers(cwd=cwd, home=home,
                              config_dir_override=config_dir_override, docs=docs,
                              project_root=project_root)
    agents = _discover_named_maps(docs, ("agent", "agents"))
    commands = _discover_named_maps(docs, ("command", "commands"))
    data = {
        "host": "opencode",
        "available": bool(docs or plugins or skills or mcp or prov["providers"]),
        "config_scopes": sorted({scope for scope, _d in docs}),
        "plugins": plugins,
        "skills": [x for x in skills if x.get("kind") == "skill"],
        "skill_catalogs": [x for x in skills if x.get("remote")],
        "mcp_servers": mcp,
        "providers": prov["providers"],
        "disabled_providers": prov["disabled_providers"],
        "enabled_providers": prov["enabled_providers"],
        "agents": agents,
        "commands": commands,
        "counts": {
            "plugins": len(plugins),
            "skills": len([x for x in skills if x.get("kind") == "skill"]),
            "mcp_servers": len(mcp),
            "providers": len(prov["providers"]),
            "agents": len(agents),
            "commands": len(commands),
        },
        "source": "opencode_native",
    }
    _CACHE[key] = {"ts": now, "data": data}
    return data


def invalidate() -> None:
    _CACHE.clear()


def skills_for_capability(cwd: str | Path | None = None, home: Path | None = None,
                          project_root: str | Path | None = None) -> dict:
    """Shape for AgentAdapter._skills() — no UI execution required beyond @skill-id."""
    inv = inventory(cwd=cwd, home=home, project_root=project_root)
    items = []
    for s in inv.get("skills") or []:
        if not s.get("usable"):
            continue
        items.append({
            "name": s["id"],
            "label": s.get("name") or s["id"],
            "desc": s.get("description") or "",
            "kind": "skill",
            "args": "任务正文（自然语言要求）",
            "tags": [],
        })
    names = [x["name"] for x in items]
    return {
        "supported": True,
        "count": len(items),
        "method": "prompt_mention",
        "examples": names[:6],
        "invoke": True,
        "items": items,
        "note": "OpenCode 原生技能（全局/兼容目录/配置）；在提示词中用 @skill-id 显式加载，模型也会按描述自动调用",
    }


def mcp_for_capability(cwd: str | Path | None = None, home: Path | None = None,
                       project_root: str | Path | None = None) -> dict:
    inv = inventory(cwd=cwd, home=home, project_root=project_root)
    servers = [{"name": s["name"], "type": s["type"],
                "enabled": s.get("enabled", True),
                "source_scope": s.get("source_scope") or ""}
               for s in inv.get("mcp_servers") or []]
    return {
        "supported": True,
        "method": "opencode_config",
        "servers": servers,
        "invoke": True,
        "note": "MCP 服务器由 OpenCode 自身配置加载（v1 mcp / v2 mcp.servers）；BotCabin 只读展示名称与状态",
    }
