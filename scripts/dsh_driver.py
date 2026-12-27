# -*- coding: utf-8 -*-
"""dsh_driver.py —— DeepSeek Harness(DSH) 执行体驱动(2026-12-17)。

接入方式: 本机已装的 DeepSeek Harness 客户端自带 headless CLI
(`DeepSeek Harness.exe` 作为 Electron 的 Node 载体运行 `@deepseek-ai/dsh`):
  · 每次任务调用 `--profile headless --json -` 从 stdin 喂任务, 解析 NDJSON
    的 `session`/`final` 事件, 返回最终文本;
  · 首轮结束后记住 sessionId, 跟进/续接用 `--session-id` 在同一会话继续;
  · 通过 `--patch` 叠加一份 BotCabin 自己维护的临时补丁(仅启用已保存凭据
    读取, 不改用户 DSH profile 配置);
  · 所有子进程带 CREATE_NO_WINDOW, 并由 Toolhelp 快照探测进程, 不弹终端。
边界: 不替用户登录 DSH、不写 DSH 凭证; 模型由 DSH 自己配置, 不强行切档。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

_EXE_NAMES = ("DeepSeek Harness.exe", "DeepSeek-Harness.exe",
              "DeepSeekHarness.exe")
_BIN_REL = ("dsh/node_modules/@deepseek-ai/dsh/lib/bin.js")
_BIN_IN_ASAR = "app.asar/" + _BIN_REL
_PATCH_TEXT = (
    "- id: credentials\n"
    "  disabled: false\n"
    "- id: authorization\n"
    "  disabled: false\n"
    "- id: deepseek-account\n"
    "  disabled: false\n"
)
_PATCH_NAME = "dsh_headless_patch.yml"

_last_session_id = ""
_last_lock = threading.Lock()
_run_lock = threading.Lock()
_exe_cache = {"ts": 0.0, "exe": ""}
_models_cache = {"path": "", "mtime": 0.0, "rows": []}
_selected = {"provider": "", "model": "", "effort": ""}
_EFFORT_ALIASES = {"低": "low", "中": "medium", "高": "high",
                   "超高": "xhigh", "极高": "xhigh", "最高": "max",
                   "none": "off", "关闭": "off"}
_EFFORT_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_PI_AI_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
# 不在源码登记开发者本机的逐模型实测档位；推理档只来自用户本机 DSH
# 已安装目录/profile/Magpie 缓存声明（见 list_models）。
VERIFIED_MODEL_EFFORTS: dict = {}


class DshError(RuntimeError):
    pass


def _clean_exe(raw: str) -> str:
    s = str(raw or "").strip().strip('"')
    if not s:
        return ""
    s = os.path.expandvars(s)
    s = re.sub(r",\s*-?\d+\s*$", "", s).strip().strip('"')
    return s


def _exe_from_dir(path: Path) -> str:
    if not path.is_dir():
        return ""
    direct = path / "DeepSeek Harness.exe"
    if direct.is_file():
        return str(direct)
    try:
        for root, dirs, files in os.walk(str(path)):
            try:
                depth = len(Path(root).relative_to(path).parts)
            except ValueError:
                depth = 0
            if depth >= 2:
                dirs[:] = []
            for fn in files:
                if fn.lower() in ("deepseek harness.exe",
                                  "deepseek-harness.exe",
                                  "deepseekharness.exe"):
                    return str(Path(root) / fn)
    except OSError:
        return ""
    return ""


def _registry_candidates() -> list[str]:
    out = []
    try:
        import winreg
    except Exception:
        return out
    roots = [
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, sub in roots:
        try:
            k = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        try:
            for i in range(winreg.QueryInfoKey(k)[0]):
                try:
                    s = winreg.OpenKey(k, winreg.EnumKey(k, i))
                except OSError:
                    continue
                try:
                    def val(name):
                        try:
                            return str(winreg.QueryValueEx(s, name)[0] or "")
                        except OSError:
                            return ""
                    name = val("DisplayName")
                    if "deepseek harness" not in name.lower():
                        continue
                    for raw in (val("DisplayIcon"), val("InstallLocation")):
                        clean = _clean_exe(raw)
                        if not clean:
                            continue
                        p = Path(clean)
                        if p.is_file() and p.suffix.lower() == ".exe":
                            out.append(str(p))
                        for cand in (p, p.parent):
                            exe = _exe_from_dir(cand)
                            if exe:
                                out.append(exe)
                finally:
                    try:
                        winreg.CloseKey(s)
                    except OSError:
                        pass
        finally:
            try:
                winreg.CloseKey(k)
            except OSError:
                pass
    return out


def _find_exe(force: bool = False) -> str:
    now = time.time()
    if not force and _exe_cache["exe"] and now - _exe_cache["ts"] < 30:
        if Path(_exe_cache["exe"]).is_file():
            return _exe_cache["exe"]
    cands = []
    env = os.environ.get("BOTCABIN_DSH_EXE", "").strip().strip('"')
    if env:
        cands.append(env)
    cands.extend(_registry_candidates())
    roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
        Path.home() / "AppData" / "Local" / "Programs",
    ]
    for raw in os.environ.get("BOTCABIN_AGENT_DIRS", "").split(os.pathsep):
        if raw.strip():
            roots.append(Path(raw.strip()))
    for root in roots:
        if not root.is_dir():
            continue
        for name in ("DeepSeek Harness", "deepseek-harness", "DeepSeekHarness"):
            cands.append(str(root / name / "DeepSeek Harness.exe"))
        try:
            for d in root.iterdir():
                if d.is_dir() and ("deepseek harness" in d.name.lower()
                                   or "deepseek-harness" in d.name.lower()):
                    exe = _exe_from_dir(d)
                    if exe:
                        cands.append(exe)
        except OSError:
            continue
    for c in cands:
        p = Path(c)
        if p.is_file() and p.suffix.lower() == ".exe" and p.stat().st_size > 1024 * 1024:
            _exe_cache["ts"] = now
            _exe_cache["exe"] = str(p)
            return str(p)
    return ""


def _workspace() -> Path:
    try:
        import task_queue
        base = Path(task_queue.DATA_DIR) / "dsh_workspace"
    except Exception:
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) \
            / "BotCabin" / "data" / "dsh_workspace"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _desktop_profile_patch() -> Path:
    home = os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")
    return Path(home) / "profiles" / "desktop" / "cordis.patch.yml"


def _extract_profile_blocks(text: str,
                            wanted: tuple[str, ...]) -> dict[str, str]:
    """从 desktop profile 的 YAML 列表里摘出指定 id 的条目块。

    只做行级切块(不解析 !!js 自定义标签): desktop 里配置的 provider
    (例如 opencode-go / magpie) 与默认模型, 需要镜像给 headless profile,
    否则 headless 默认走 deepseek-official 会报缺 DEEPSEEK_API_KEY。
    """
    blocks: dict[str, str] = {}
    cur_id = ""
    cur: list[str] = []

    def flush():
        nonlocal cur, cur_id
        if cur_id and cur_id in wanted:
            body = "\n".join(cur).rstrip()
            if body:
                blocks[cur_id] = body
        cur = []
        cur_id = ""

    try:
        lines = (text or "").splitlines()
    except Exception:
        return blocks
    for line in lines:
        if line.startswith("- "):
            flush()
            cur = [line]
            m = re.match(r"^-\s+id:\s*([A-Za-z0-9_.-]+)", line)
            cur_id = m.group(1) if m else ""
        elif cur:
            cur.append(line)
    flush()
    return blocks


def _profile_text() -> str:
    try:
        p = _desktop_profile_patch()
        if p.is_file():
            return p.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        pass
    return ""


def _split_scalar(v: str) -> str:
    s = str(v or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1]
    return s.strip()


# ---------------------------------------------------------------------------
# Installed pi-ai catalog (DSH built-in model source) + Magpie cache reuse
# ---------------------------------------------------------------------------
_pi_catalog_cache = {"dir": "", "sig": None, "rows": {}, "providers": set()}


def _pi_ai_data_dir() -> Path | None:
    """Locate the installed pi-ai provider catalog shipped with DSH."""
    exe = _find_exe()
    if not exe:
        return None
    base = Path(exe).resolve().parent
    cands = [
        base / "resources" / "app" / "dsh" / "node_modules"
        / "@earendil-works" / "pi-ai" / "dist" / "providers" / "data",
        base / "resources" / "app.asar.unpacked" / "dsh" / "node_modules"
        / "@earendil-works" / "pi-ai" / "dist" / "providers" / "data",
    ]
    try:
        for p in (base / "resources").glob(
                "*/dsh/node_modules/@earendil-works/pi-ai/dist/providers/data"):
            if p not in cands:
                cands.append(p)
    except Exception:
        pass
    for c in cands:
        if c.is_dir() and (c / ".manifest.json").is_file():
            return c
    return None


def _pi_ai_thinking_levels(model: dict) -> list[str]:
    """Mirror pi-ai getSupportedThinkingLevels for a built-in catalog model."""
    if not model.get("reasoning"):
        return []
    tlm = model.get("thinkingLevelMap")
    tlm = tlm if isinstance(tlm, dict) else {}
    out: list[str] = []
    for lvl in _PI_AI_LEVELS:
        if lvl in tlm:
            if tlm.get(lvl) is None:
                continue
            out.append(lvl)
        elif lvl in ("xhigh", "max"):
            # pi-ai: absent means unsupported for extended levels
            continue
        else:
            out.append(lvl)
    return out


def _load_pi_ai_catalog(force: bool = False) -> dict[tuple[str, str], dict]:
    """Read installed pi-ai data/*.json (provider defaults for DSH routes)."""
    d = _pi_ai_data_dir()
    if not d:
        return {}
    try:
        st = (d / ".manifest.json").stat()
        sig = (str(d), st.st_mtime_ns, st.st_size)
    except OSError:
        sig = (str(d), 0, 0)
    with _last_lock:
        if not force and _pi_catalog_cache["dir"] == str(d) \
                and _pi_catalog_cache["sig"] == sig:
            return dict(_pi_catalog_cache["rows"])
    rows: dict[tuple[str, str], dict] = {}
    providers: set[str] = set()
    for f in sorted(d.glob("*.json")):
        if f.name.startswith("."):
            continue
        pname = f.stem
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        for _api, models in doc.items():
            if not isinstance(models, dict):
                continue
            for _key, m in models.items():
                if not isinstance(m, dict) or m.get("type") != "chat":
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid:
                    continue
                prov = str(m.get("provider") or pname).strip() or pname
                providers.add(prov)
                inp = m.get("input") if isinstance(m.get("input"), list) else []
                inp = [str(x).strip().lower() for x in inp if str(x).strip()]
                try:
                    ctx = int(m.get("contextWindow") or 0)
                    mo = int(m.get("maxTokens") or 0)
                except (TypeError, ValueError):
                    ctx, mo = 0, 0
                efforts = _pi_ai_thinking_levels(m)
                rows[(prov, mid)] = {
                    "provider": prov,
                    "id": mid,
                    "name": str(m.get("name") or mid).strip() or mid,
                    "context": ctx,
                    "max_tokens": mo,
                    "input": inp,
                    "efforts": efforts,
                    "efforts_disabled": False,
                    "efforts_declared": False,
                    "efforts_source": "pi_ai_catalog" if efforts else "",
                    "free": False,
                    "catalog": "pi_ai",
                }
    with _last_lock:
        _pi_catalog_cache.update({
            "dir": str(d), "sig": sig,
            "rows": dict(rows), "providers": set(providers),
        })
    return rows


def _parse_profile_route_names(text: str) -> list[str]:
    """Names of every provider route under llm-pi-ai.config.providers (even without models:)."""
    block = (_extract_profile_blocks(text, ("llm-pi-ai",)).get("llm-pi-ai") or "")
    if not block:
        return []
    out: list[str] = []
    providers_indent = None
    for raw in block.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        ind = len(raw) - len(raw.lstrip(" "))
        s = _strip_yaml_comment(raw.strip())
        if not s:
            continue
        if s == "providers:":
            providers_indent = ind
            continue
        if providers_indent is None:
            continue
        if ind == providers_indent + 2 and s.endswith(":") and not s.startswith("-"):
            name = _split_scalar(s[:-1]).strip()
            if name and name not in out:
                out.append(name)
    return out


def _parse_model_overrides(text: str) -> dict[str, dict[str, dict]]:
    """Parse llm-pi-ai providers.<route>.modelOverrides entries (field overrides)."""
    block = (_extract_profile_blocks(text, ("llm-pi-ai",)).get("llm-pi-ai") or "")
    out: dict[str, dict[str, dict]] = {}
    if not block:
        return out
    providers_indent = None
    prov_indent = None
    cur_prov = ""
    in_ov = False
    ov_indent = None
    cur_id = ""
    cur: dict | None = None
    cur_indent = 0
    input_indent = None
    eff_indent = None

    def flush():
        nonlocal cur, cur_id
        if cur is not None and cur_id:
            out.setdefault(cur_prov, {})[cur_id] = cur
        cur = None
        cur_id = ""

    for raw in block.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        ind = len(raw) - len(raw.lstrip(" "))
        s = _strip_yaml_comment(raw.strip())
        if not s:
            continue
        if s == "providers:":
            providers_indent = ind
            continue
        if providers_indent is None:
            continue
        if ind == providers_indent + 2 and s.endswith(":") and not s.startswith("-"):
            flush()
            cur_prov = _split_scalar(s[:-1]).strip()
            in_ov = False
            prov_indent = ind
            continue
        if not cur_prov:
            continue
        if ind == prov_indent + 2 and s == "modelOverrides:":
            flush()
            in_ov = True
            ov_indent = ind
            input_indent = None
            eff_indent = None
            continue
        if not in_ov:
            continue
        if ind <= (ov_indent if ov_indent is not None else -1):
            flush()
            in_ov = False
            continue
        if cur is None:
            if ind == (ov_indent or 0) + 2 and s.endswith(":") and not s.startswith("-"):
                cur_id = _split_scalar(s[:-1]).strip()
                cur = {"_input_declared": False, "_effort_fields": {},
                       "_efforts_declared": False}
                cur_indent = ind
                input_indent = None
                eff_indent = None
            continue
        if ind < cur_indent + 2:
            continue
        if input_indent is not None and ind > input_indent and s.startswith("- "):
            cur.setdefault("input", []).append(_split_scalar(s[2:]))
            continue
        if eff_indent is not None and ind > eff_indent and ":" in s:
            key = _split_scalar(s.split(":", 1)[0])
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", key):
                cur["_effort_fields"][key] = _split_scalar(s.split(":", 1)[1])
                cur["_efforts_declared"] = True
            continue
        if input_indent is not None and ind <= input_indent:
            input_indent = None
        if eff_indent is not None and ind <= eff_indent:
            eff_indent = None
        if s.startswith("name:"):
            cur["name"] = _split_scalar(s.split(":", 1)[1])
        elif s.startswith("contextWindow:"):
            try:
                cur["context"] = int(_split_scalar(s.split(":", 1)[1]))
            except ValueError:
                pass
        elif s.startswith("maxTokens:"):
            try:
                cur["max_tokens"] = int(_split_scalar(s.split(":", 1)[1]))
            except ValueError:
                pass
        elif s.startswith("input:"):
            val = s.split(":", 1)[1].strip()
            if val.startswith("[") and val.endswith("]"):
                cur["input"] = [_split_scalar(x) for x in val[1:-1].split(",")
                                if _split_scalar(x)]
            elif val and val not in ("[]", "null", "~"):
                cur["input"] = [_split_scalar(val)]
            else:
                cur["input"] = []
                input_indent = ind
            cur["_input_declared"] = True
        elif s.startswith("reasoningEfforts:"):
            val = s.split(":", 1)[1].strip()
            cur["_efforts_declared"] = True
            if val.lower() in ("false", "null", "~", "[]"):
                cur["efforts_disabled"] = True
                cur["efforts"] = []
            else:
                cur["efforts_disabled"] = False
                cur["efforts"] = []
                eff_indent = ind
        elif s.startswith("maxTokensField:") or s.startswith("api:"):
            continue
    flush()
    return out


def _strip_yaml_comment(s: str) -> str:
    """去掉字符串外的 YAML 行尾 # 注释（保留引号内的 # 与值）。"""
    in_s = False
    q = ""
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if in_s:
            if c == "\\" and i + 1 < n and q == '"':
                i += 2
                continue
            if c == q:
                in_s = False
            i += 1
            continue
        if c in ("'", '"'):
            in_s = True
            q = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
        i += 1
    return s.rstrip()


def _parse_provider_models(text: str) -> list[dict]:
    """从 desktop profile 的 llm-pi-ai 块读取 provider 模型配置(只读)。

    不解析整份 YAML(可能有 !!js 自定义标签), 按 2 空格缩进的列表结构做行级提取;
    返回 [{provider, id, name, context, max_tokens, input, efforts, free}]。
    """
    blocks = _extract_profile_blocks(text, ("llm-pi-ai",))
    block = blocks.get("llm-pi-ai") or ""
    if not block:
        return []
    rows: list[dict] = []
    lines = block.splitlines()
    providers_indent = None
    prov_indent = None
    models_indent = None
    cur_prov = ""
    cur: dict | None = None
    in_models = False
    attr_indent = None

    def flush_model():
        nonlocal cur
        if cur and cur.get("id"):
            cur.setdefault("name", cur["id"])
            cur.setdefault("input", [])
            cur.setdefault("efforts", [])
            rows.append(cur)
        cur = None

    for raw in lines:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        ind = len(raw) - len(raw.lstrip(" "))
        s = _strip_yaml_comment(raw.strip())
        if not s:
            continue
        if s == "providers:":
            providers_indent = ind
            continue
        if providers_indent is None:
            continue
        # provider 标题行: providers 下一级且以冒号结尾
        if ind == providers_indent + 2 and s.endswith(":") and not s.startswith("-"):
            flush_model()
            cur_prov = _split_scalar(s[:-1])
            in_models = False
            models_indent = None
            prov_indent = ind
            continue
        if not cur_prov:
            continue
        if ind == prov_indent + 2 and s == "models:":
            in_models = True
            models_indent = ind
            attr_indent = None
            continue
        if not in_models:
            continue
        if ind <= models_indent and not s.startswith("- "):
            in_models = False
            continue
        if s.startswith("- id:") and ind <= models_indent + 4:
            flush_model()
            cur = {"provider": cur_prov,
                   "id": _split_scalar(s.split(":", 1)[1]),
                   "input": [], "efforts": [],
                   "_name_declared": False,
                   "_input_declared": False,
                   "_efforts_declared": False}
            attr_indent = ind + 2
            continue
        if cur is None:
            continue
        if ind < attr_indent:
            continue
        if s.startswith("name:"):
            cur["name"] = _split_scalar(s.split(":", 1)[1])
            cur["_name_declared"] = True
        elif s.startswith("id:") and "id" not in cur:
            cur["id"] = _split_scalar(s.split(":", 1)[1])
        elif s.startswith("contextWindow:"):
            try:
                cur["context"] = int(_split_scalar(s.split(":", 1)[1]))
            except ValueError:
                cur["context"] = 0
        elif s.startswith("maxTokens:"):
            try:
                cur["max_tokens"] = int(_split_scalar(s.split(":", 1)[1]))
            except ValueError:
                cur["max_tokens"] = 0
        elif s.startswith("input:"):
            val = s.split(":", 1)[1].strip()
            cur["_input_declared"] = True
            if val.startswith("[") and val.endswith("]"):
                cur["input"] = [_split_scalar(x) for x in val[1:-1].split(",")
                                if _split_scalar(x)]
            elif val and val not in ("[]", "null", "~"):
                cur["input"] = [_split_scalar(val)]
            else:
                cur["input"] = []
                cur["_input_indent"] = ind
        elif s.startswith("reasoningEfforts:"):
            val = s.split(":", 1)[1].strip()
            cur["_efforts_declared"] = True
            if val.lower() in ("false", "null", "~", "[]"):
                cur["efforts"] = []
                cur["efforts_disabled"] = True
            else:
                cur["efforts"] = []
                cur["efforts_disabled"] = False
                cur["_eff_indent"] = ind
        elif cur.get("_input_indent") and ind > cur["_input_indent"] \
                and s.startswith("- "):
            cur.setdefault("input", []).append(_split_scalar(s[2:]))
        elif cur.get("_eff_indent") and ind > cur["_eff_indent"] and ":" in s:
            key = _split_scalar(s.split(":", 1)[0])
            if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", key):
                cur.setdefault("efforts", []).append(key)
        elif ind <= attr_indent and not s.startswith("- "):
            # 下一个字段/层级: 清掉临时缩进锚点
            cur.pop("_input_indent", None)
            cur.pop("_eff_indent", None)
    flush_model()
    for r in rows:
        r.pop("_input_indent", None)
        r.pop("_eff_indent", None)
        r["input"] = list(r.get("input") or [])
        r["efforts"] = list(r.get("efforts") or [])
        r["efforts_disabled"] = bool(r.get("efforts_disabled"))
        r["free"] = ("free" in str(r.get("id") or "").lower()
                     or "free" in str(r.get("name") or "").lower())
    return rows


def invalidate_models() -> None:
    """清空 profile 模型缓存（升级/配置同步后强制重读）。"""
    with _last_lock:
        _models_cache["path"] = ""
        _models_cache["mtime"] = 0.0
        _models_cache["rows"] = []
        _pi_catalog_cache.update({"dir": "", "sig": None, "rows": {}, "providers": set()})


def version(timeout: float = 5.0) -> str:
    """DSH CLI 版本（短超时；失败返回空串）。"""
    exe = _find_exe()
    if not exe:
        return ""
    try:
        p = subprocess.run(
            [exe, _cli_bin(exe), "--version"], capture_output=True, text=True,
            timeout=max(1.0, float(timeout)), env=_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (p.stdout or p.stderr or "").strip()
        m = re.search(r"(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)", out)
        return m.group(1) if m else out.splitlines()[0][:40]
    except Exception:
        return ""


def _merge_dsh_profile_row(profile: dict | None, base: dict | None) -> dict:
    """Apply DSH catalog/profile overlay rules to one model row.

    Profile fields override the installed pi-ai catalog field by field; an
    omitted reasoningEfforts inherits the catalog's thinkingLevelMap; false
    disables reasoning; a declared dict replaces the catalog levels.
    """
    p = profile or {}
    b = base or {}
    prov = str(p.get("provider") or b.get("provider") or "")
    mid = str(p.get("id") or b.get("id") or "")
    row: dict = {
        "provider": prov,
        "id": mid,
        "name": (p.get("name") if p.get("_name_declared") else "") or b.get("name") or mid,
        "context": b.get("context") if b.get("context") is not None else 0,
        "input": list(b.get("input") or []),
        "efforts": list(b.get("efforts") or []),
        "efforts_disabled": bool(p.get("efforts_disabled")),
        "efforts_declared": bool(p.get("_efforts_declared")),
    }
    if b.get("max_tokens") is not None:
        row["max_tokens"] = b.get("max_tokens")
    if "context" in p and p.get("context") is not None:
        row["context"] = int(p.get("context") or 0)
    if "max_tokens" in p and p.get("max_tokens") is not None:
        row["max_tokens"] = int(p.get("max_tokens") or 0)
    if p.get("_input_declared"):
        row["input"] = list(p.get("input") or [])
    elif not b and "input" in p:
        row["input"] = list(p.get("input") or [])
    if row["efforts_disabled"]:
        row["efforts"] = []
    elif p.get("_efforts_declared"):
        row["efforts"] = list(p.get("efforts") or [])
    elif not b:
        row["efforts"] = list(p.get("efforts") or [])
    if row["efforts_declared"] or row["efforts_disabled"]:
        row["efforts_source"] = "dsh_profile"
    elif row["efforts"]:
        row["efforts_source"] = "pi_ai_catalog" if b else ""
    else:
        row["efforts_source"] = ""
    row["free"] = bool(
        ("free" in str(mid).lower()) or ("free" in str(row["name"]).lower())
        or b.get("free") or p.get("free"))
    row["catalog"] = "pi_ai" if b else "profile"
    # Preserve profile's explicit reasoning flags for model_catalog note logic.
    if b and not row["efforts_declared"] and not row["efforts_disabled"]:
        row["product_note"] = "DSH 内置目录（pi-ai）"
    return row


def _deepseek_official_defaults() -> list[dict]:
    """DSH's always-mounted official DeepSeek route defaults (deepseek-official)."""
    return [
        {"provider": "deepseek-official", "id": "deepseek-flash",
         "name": "DeepSeek-V4.1-Flash", "context": 1048576,
         "max_tokens": 256000, "input": ["text", "image"],
         "efforts": [], "efforts_disabled": False,
         "efforts_declared": False, "efforts_source": "",
         "free": False, "catalog": "dsh_official"},
        {"provider": "deepseek-official", "id": "deepseek-v4-pro",
         "name": "DeepSeek-V4-Pro", "context": 1048576,
         "max_tokens": 256000, "input": ["text"],
         "efforts": [], "efforts_disabled": False,
         "efforts_declared": False, "efforts_source": "",
         "free": False, "catalog": "dsh_official"},
    ]


def list_models(force: bool = False) -> list[dict]:
    """列出 DSH 可用模型: 内置 pi-ai 目录 + profile 覆盖 + 官方 DeepSeek 默认模型。

    Sources (all read-only, no per-model probing):
      - installed `@earendil-works/pi-ai/dist/providers/data/*.json` catalog
      - desktop profile `llm-pi-ai.providers` (explicit models / modelOverrides /
        routes with no models list inherit the full installed catalog)
      - DSH's always-mounted `deepseek-official` defaults
      - Magpie's cached plugin-providers.json for metadata gaps on the magpie route
    """
    p = _desktop_profile_patch()
    try:
        path = str(p)
        mtime = p.stat().st_mtime if p.is_file() else 0.0
    except Exception:
        path, mtime = "", 0.0
    with _last_lock:
        if (not force and _models_cache["path"] == path
                and _models_cache["mtime"] == mtime):
            return [dict(r) for r in _models_cache["rows"]]
    # 未安装 DSH 且没有本机 profile 时，不向用户展示开发者机器的默认模型。
    if not mtime and not _find_exe():
        with _last_lock:
            _models_cache["path"] = path
            _models_cache["mtime"] = mtime
            _models_cache["rows"] = []
        return []
    text = _profile_text() if mtime else ""
    profile_rows = _parse_provider_models(text) if text else []
    route_names = _parse_profile_route_names(text) if text else []
    overrides = _parse_model_overrides(text) if text else {}
    catalog = _load_pi_ai_catalog(force=force)
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    explicit_providers: set[str] = set()
    for pr in profile_rows:
        prov = str(pr.get("provider") or "")
        mid = str(pr.get("id") or "")
        if not prov or not mid:
            continue
        explicit_providers.add(prov)
        base = catalog.get((prov, mid))
        out.append(_merge_dsh_profile_row(pr, base))
        seen.add((prov, mid))
    # Routes with no explicit models list inherit the full installed catalog.
    for prov in route_names:
        if prov in explicit_providers:
            continue
        prov_overrides = overrides.get(prov) or {}
        for (bp, bid), base in catalog.items():
            if bp != prov or (prov, bid) in seen:
                continue
            ov = prov_overrides.get(bid)
            if ov:
                # Override entries use the same field semantics as profile entries.
                prof_like = {"provider": prov, "id": bid,
                             "_name_declared": "name" in ov,
                             "name": ov.get("name", ""),
                             "_input_declared": bool(ov.get("_input_declared")),
                             "input": ov.get("input") or [],
                             "context": ov.get("context"),
                             "max_tokens": ov.get("max_tokens"),
                             "_efforts_declared": bool(ov.get("_efforts_declared")),
                             "efforts": list((ov.get("_effort_fields") or {}).keys()),
                             "efforts_disabled": bool(ov.get("efforts_disabled"))}
                out.append(_merge_dsh_profile_row(prof_like, base))
            else:
                out.append(_merge_dsh_profile_row(None, base))
            seen.add((prov, bid))
    # Always-mounted official DeepSeek route defaults (unless profile replaces them).
    for base in _deepseek_official_defaults():
        key = (base["provider"], base["id"])
        if key not in seen:
            out.append(dict(base))
            seen.add(key)
    # Reuse Magpie cache for missing metadata on the magpie route (best effort).
    try:
        import model_discovery
        mag_idx = model_discovery.magpie_model_index(force=force)
    except Exception:
        mag_idx = {}
    if mag_idx:
        for r in out:
            if r.get("provider") != "magpie":
                continue
            m = mag_idx.get(str(r.get("id") or ""))
            if not m:
                continue
            if not r.get("context") and m.get("context"):
                r["context"] = m["context"]
            if not r.get("max_tokens") and m.get("max_output"):
                r["max_tokens"] = m["max_output"]
            if not r.get("input") and m.get("input"):
                r["input"] = list(m["input"])
            if not r.get("efforts") and not r.get("efforts_disabled") and m.get("efforts"):
                r["efforts"] = list(m["efforts"])
                r["efforts_source"] = "magpie_cache"
            if not r.get("name") or r.get("name") == r.get("id"):
                r["name"] = m.get("name") or r.get("name")
    for r in out:
        for k in ("_name_declared", "_input_declared", "_efforts_declared"):
            r.pop(k, None)
    try:
        with _last_lock:
            _models_cache["path"] = path
            _models_cache["mtime"] = mtime
            _models_cache["rows"] = [dict(r) for r in out]
    except Exception:
        pass
    return out


def profile_default_model() -> dict:
    """读取 desktop profile 的 agent-default-model 配置(只读)。"""
    blocks = _extract_profile_blocks(_profile_text(),
                                     ("agent-default-model",))
    block = blocks.get("agent-default-model") or ""
    out: dict = {}
    for raw in block.splitlines():
        s = raw.strip()
        for key in ("provider", "model", "reasoningEffort"):
            if s.startswith(key + ":"):
                out[key] = _split_scalar(s.split(":", 1)[1])
    return out


def resolve_model(name: str) -> dict | None:
    """解析 provider/model 或裸 model id → profile 模型行; 找不到返回 None。"""
    s = str(name or "").strip()
    if not s:
        return None
    rows = list_models()
    # 1) 完整 provider/model（provider 名不含 '/'，model id 可含 '/'）
    for r in rows:
        if "%s/%s" % (r["provider"], r["id"]) == s:
            return r
    # 2) provider 显式前缀
    if "/" in s:
        prov, rest = s.split("/", 1)
        for r in rows:
            if r["provider"] == prov and r["id"] == rest:
                return r
    # 3) 裸 id / model id 本身带 '/'
    low = s.lower()
    hits = [r for r in rows if str(r["id"]).lower() == low]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise DshError("模型 %s 在多个 provider 下存在，请用 provider/model 指定" % s)
    hits = [r for r in rows if str(r["name"]).lower() == low]
    if len(hits) == 1:
        return hits[0]
    return None


def _norm_effort(level: str) -> str:
    s = str(level or "").strip().lower()
    s = _EFFORT_ALIASES.get(level, _EFFORT_ALIASES.get(s, s))
    if s not in _EFFORT_LEVELS:
        raise DshError("DSH 不认识的推理档位: %s" % level)
    return s


def _model_efforts(row: dict | None) -> list[str]:
    if not row:
        return []
    return [str(x).strip().lower() for x in (row.get("efforts") or []) if x]


def effective_efforts(row: dict | None) -> list[str]:
    """模型可用的推理档只取用户本机目录/profile/Magpie 声明，不兜底本机实测表。"""
    if (row or {}).get("efforts_disabled"):
        return []
    eff = _model_efforts(row)
    if eff:
        # Normalize the pi-ai "off" level to DSH's canonical "off" spelling.
        return ["off" if str(x).lower() in ("none", "off") else str(x).lower()
                for x in eff]
    return []


def _yaml_str(v: str) -> str:
    """安全写 YAML 标量: 只接受保守字符集, 统一用 JSON 双引号形式。"""
    s = str(v or "")
    if not re.fullmatch(r"[A-Za-z0-9_.:/#-]{1,120}", s):
        raise DshError("非法的 DSH 配置值: %r" % s[:60])
    return json.dumps(s)


def _override_block(provider: str, model: str, effort: str = "") -> str:
    lines = ["- id: agent-default-model", "  config:",
             "    provider: " + _yaml_str(provider),
             "    model: " + _yaml_str(model)]
    if effort:
        lines.append("    reasoningEffort: " + _yaml_str(effort))
    return "\n".join(lines)


def _patch_text(model: str | None = None,
                effort: str | None = None) -> str:
    """BotCabin 的 headless 补丁: 开本地凭据 + 镜像 desktop provider/默认模型。

    model/effort 非空时在末尾追加 agent-default-model 覆盖项(只作用于本次
    headless 子进程的 --patch, 不改用户 desktop profile)。
    """
    parts = [_PATCH_TEXT.rstrip("\n")]
    text = _profile_text()
    if text:
        try:
            blocks = _extract_profile_blocks(
                text, ("agent-default-model", "llm-pi-ai"))
            for key in ("agent-default-model", "llm-pi-ai"):
                if blocks.get(key):
                    parts.append(blocks[key])
        except Exception:
            pass
    override_provider = override_model = override_effort = ""
    try:
        if model:
            row = resolve_model(model)
            if not row:
                raise DshError("DSH 未找到模型: %s" % model)
            override_provider = str(row["provider"])
            override_model = str(row["id"])
            # 显式换模型且未传 effort 时不继承旧模型的全局档位，避免错配/误报
            same_sel = (_selected["provider"] == override_provider
                        and _selected["model"] == override_model)
            eff = effort if effort else (
                (_selected.get("effort") or "") if same_sel else "")
        elif _selected["provider"] and _selected["model"]:
            override_provider = _selected["provider"]
            override_model = _selected["model"]
            eff = effort if effort else (_selected.get("effort") or "")
        else:
            eff = effort if effort else (_selected.get("effort") or "")
        if eff:
            eff = _norm_effort(eff)
            override_effort = eff
        if not (override_provider and override_model) and eff:
            dflt = profile_default_model()
            if dflt.get("provider") and dflt.get("model"):
                override_provider = dflt["provider"]
                override_model = dflt["model"]
        if not override_provider and not override_model and eff:
            raise DshError("DSH 没有可覆盖的模型配置")
        if override_provider and override_model:
            effort_from_profile = False
            if not override_effort:
                dflt = profile_default_model()
                if (dflt.get("provider") == override_provider
                        and dflt.get("model") == override_model
                        and dflt.get("reasoningEffort")):
                    override_effort = _norm_effort(dflt["reasoningEffort"])
                    effort_from_profile = True
            # 用户在 DSH profile 里显式设置的默认档位按原配置沿用；只有
            # BotCabin 显式请求/选择档位时才按该模型声明的原生档位校验。
            if override_effort and not effort_from_profile:
                row = resolve_model("%s/%s" % (override_provider, override_model))
                allowed = effective_efforts(row)
                if row is not None and not allowed:
                    raise DshError("模型 %s 未声明可用推理档" % row.get("id"))
                if allowed and override_effort not in allowed:
                    raise DshError("模型 %s 不支持推理档 %s（可选：%s）"
                                   % (row.get("id") if row else "",
                                      override_effort, "/".join(allowed)))
            parts.append(_override_block(override_provider, override_model,
                                         override_effort))
    except DshError:
        raise
    except Exception:
        # 读取不到 profile 时仍保持原有补丁行为
        pass
    return "\n".join(parts) + "\n"


def _patch_file(workspace: Path, model: str | None = None,
                effort: str | None = None) -> Path:
    p = workspace.parent / _PATCH_NAME
    try:
        text = _patch_text(model=model, effort=effort)
    except DshError:
        raise
    except Exception:
        return p
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.is_file() or p.read_text(encoding="utf-8") != text:
            p.write_text(text, encoding="utf-8")
    except Exception:
        pass
    return p


def _unique_patch_copy(workspace: Path, src: Path) -> Path:
    """每次 headless 调用独立 patch 文件，避免桥/relay 多进程并发覆盖同一文件。"""
    try:
        text = src.read_text(encoding="utf-8")
        parent = workspace.parent
        p = parent / ("%s.%d.%d.%d.yml" % (
            _PATCH_NAME[:-4], os.getpid(), threading.get_ident(),
            time.time_ns()))
        parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p
    except Exception:
        return src


def visibility() -> dict:
    """执行体运行状态(只读 Toolhelp 快照,不弹黑框)。

    DSH 是可 headless 调用的 CLI 执行体: `installed` 只要找到客户端/CLI 入口
    即为真, 不要求桌面窗口正在运行; `running` 仍只表示桌面进程在跑。
    """
    running = False
    installed = False
    try:
        from winproc import proc_running
        for name in _EXE_NAMES:
            if proc_running(name):
                running = True
                break
    except Exception:
        running = False
    try:
        installed = bool(_find_exe())
    except Exception:
        installed = False
    return {"running": running, "cdp": False, "visible": running,
            "installed": bool(installed or running)}


def ensure() -> str:
    """启动 DeepSeek Harness 桌面客户端(已运行则不重复拉起)。"""
    if visibility().get("running"):
        return "already-running"
    exe = _find_exe()
    if not exe:
        raise DshError("未找到 DeepSeek Harness 安装")
    try:
        import ctypes
        r = ctypes.windll.shell32.ShellExecuteW(
            None, "open", exe, None, None, 1)
        if r <= 32:
            raise DshError("启动 DeepSeek Harness 失败 rc=%s" % r)
    except DshError:
        raise
    except Exception as e:
        raise DshError("启动 DeepSeek Harness 失败: %s" % str(e)[:120])
    deadline = time.time() + 20
    while time.time() < deadline:
        time.sleep(0.5)
        if visibility().get("running"):
            return "started"
    return "launched"


def stop() -> bool:
    """结束 DeepSeek Harness 进程(含由 BotCabin 启动的 headless 进程)。"""
    try:
        from winproc import kill_image
        n = 0
        for name in _EXE_NAMES:
            n += kill_image(name)
        return n > 0
    except Exception:
        return False


def _cli_bin(exe: str) -> str:
    root = Path(exe).resolve().parent
    res = root / "resources"
    # 2026-12-18 新版 DSH 把 Electron 包从 app.asar 改成解包的 resources/app/
    # (app.asar 已 purge 成 .bak)；旧驱动只拼 app.asar 虚拟路径 → MODULE_NOT_FOUND。
    # 优先真磁盘 app/，其次 unpacked，最后兼容仍有 app.asar 的旧版。
    for cand in (res / "app" / _BIN_REL,
                 res / "app.asar.unpacked" / _BIN_REL):
        if cand.is_file():
            return str(cand)
    if (res / "app.asar").is_file():
        return str(res / _BIN_IN_ASAR)
    return str(res / _BIN_IN_ASAR)


def _build_argv(exe: str, patch: Path, session_id: str = "") -> list[str]:
    argv = [str(exe), _cli_bin(str(exe)), "--profile", "headless",
            "--patch", str(patch)]
    if session_id:
        argv += ["--session-id", session_id]
    argv += ["--approval-policy", "never", "--json", "-"]
    return argv


def _env() -> dict:
    env = dict(os.environ)
    env["ELECTRON_RUN_AS_NODE"] = "1"
    return env


def _friendly_error(code: str, msg: str) -> str:
    text = str(msg or "")
    low = text.lower()
    if (str(code or "").upper() == "MISSING_CREDENTIAL"
            or "missing_credential" in low
            or "no api key" in low or "credentials" in low and "no" in low):
        return ("DeepSeek Harness 还没有可用的模型凭据：请先打开 DeepSeek Harness "
                "登录 DeepSeek 账号或配置模型后再试")
    return "DeepSeek Harness: " + (text or str(code) or "任务执行失败")


def _parse_events(stdout: str) -> tuple[str, str]:
    """解析 --json NDJSON, 返回 (final_text, session_id)。失败抛 DshError。"""
    final = None
    session_id = ""
    error_ev = None
    for raw in (stdout or "").splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        typ = str(ev.get("type") or "")
        if typ == "session" and ev.get("sessionId"):
            session_id = str(ev.get("sessionId") or "")
        elif typ == "final":
            final = ev
        elif typ == "error":
            error_ev = ev
    if isinstance(final, dict):
        reason = final.get("reason") if isinstance(final.get("reason"), dict) else {}
        sid = str(final.get("sessionId") or session_id)
        if reason.get("kind") == "error" or reason.get("error"):
            err = reason.get("error") if isinstance(reason.get("error"), dict) else {}
            raise DshError(_friendly_error(
                str(err.get("code") or ""),
                str(err.get("message") or err.get("code") or "任务执行失败")))
        text = str(final.get("text") or "").strip()
        return (text or "DeepSeek Harness 已完成（没有文本回复）"), sid
    if isinstance(error_ev, dict):
        err = error_ev.get("error") if isinstance(error_ev.get("error"), dict) else error_ev
        raise DshError(_friendly_error(
            str(err.get("code") or ""),
            str(err.get("message") or error_ev.get("message") or "任务执行失败")))
    return "", session_id


def _run_headless(text: str, timeout: float, session_id: str = "",
                  model: str | None = None, effort: str | None = None,
                  cwd: str | Path | None = None) -> str:
    exe = _find_exe()
    if not exe:
        raise DshError("未找到 DeepSeek Harness 安装")
    if cwd is not None and str(cwd).strip():
        run_cwd = Path(cwd)
        if not run_cwd.is_dir():
            raise DshError("配置缺失或不完整: 指定的隔离工作目录不存在")
    else:
        run_cwd = _workspace()
    workspace = _workspace()
    with _run_lock:
        patch = _patch_file(workspace, model=model, effort=effort)
        run_patch = _unique_patch_copy(workspace, patch)
        # 记住本轮选择: 跟进续接(--session-id)沿用同一模型/推理档, 新任务由
        # new_session() 清空后重新选择。
        try:
            rsel = resolve_model(model) if model else None
            dflt = {} if rsel else profile_default_model()
            with _last_lock:
                if rsel:
                    _selected["provider"] = str(rsel["provider"])
                    _selected["model"] = str(rsel["id"])
                elif dflt.get("provider") and dflt.get("model"):
                    _selected["provider"] = dflt["provider"]
                    _selected["model"] = dflt["model"]
                if effort:
                    _selected["effort"] = _norm_effort(effort)
        except Exception:
            pass
        argv = _build_argv(exe, run_patch, session_id)
        nw = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            argv, cwd=str(run_cwd), env=_env(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=nw,
        )
        try:
            out, err = proc.communicate(input=str(text or "").encode("utf-8"),
                                        timeout=max(5.0, float(timeout)))
        except subprocess.TimeoutExpired:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=15, creationflags=nw)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise DshError("DeepSeek Harness 执行超时(%ss)" % int(timeout))
        except Exception as e:
            try:
                proc.kill()
            except Exception:
                pass
            raise DshError("DeepSeek Harness 启动失败: %s" % str(e)[:160])
        finally:
            if run_patch != patch:
                try:
                    run_patch.unlink()
                except Exception:
                    pass
        stdout = (out or b"").decode("utf-8", "replace")
        stderr = (err or b"").decode("utf-8", "replace").strip()
        try:
            final_text, sid = _parse_events(stdout)
        except DshError:
            raise
        if sid:
            global _last_session_id
            with _last_lock:
                _last_session_id = sid
        if final_text:
            return final_text
        # 无 final 事件: 从 stderr 提炼可读诊断
        low = (stderr + "\n" + stdout).lower()
        if "missing_credential" in low or "no api key" in low:
            raise DshError(_friendly_error("MISSING_CREDENTIAL", stderr or stdout))
        line = ""
        for raw in reversed(stderr.splitlines()):
            if raw.strip():
                line = raw.strip()
                break
        if not line:
            line = (stdout.strip().splitlines() or ["没有返回结果"])[-1]
        raise DshError("DeepSeek Harness 没有返回最终结果: %s" % line[:240])


def new_session() -> None:
    global _last_session_id
    with _last_lock:
        _last_session_id = ""
        _selected["provider"] = ""
        _selected["model"] = ""
        _selected["effort"] = ""


def send_and_collect(text: str, timeout: float = 300,
                     model: str | None = None,
                     effort: str | None = None,
                     cwd: str | Path | None = None) -> str:
    """发送一条新任务(新 DSH headless 会话), 返回最终回复文本。"""
    new_session()
    return _run_headless(text, timeout, "", model=model, effort=effort, cwd=cwd)


def send_and_collect_follow_up(text: str, timeout: float = 300,
                               model: str | None = None,
                               effort: str | None = None,
                               session_id: str | None = None,
                               allow_global_fallback: bool = True,
                               cwd: str | Path | None = None) -> str:
    """跟进: 续接指定/上次 sessionId 的 DSH 会话。

    allow_global_fallback=False 时，任务没有保存 session_id 就不回退到进程
    全局最后会话（避免桥重启/对比轮后串到别的任务会话）。
    """
    with _last_lock:
        sid = str(session_id or (
            _last_session_id if allow_global_fallback else "") or "")
    return _run_headless(text, timeout, sid, model=model, effort=effort, cwd=cwd)


def last_session_id() -> str:
    with _last_lock:
        return str(_last_session_id or "")


def select_model(name: str) -> str:
    """选择本轮 DSH 模型(按 profile 校验; 通过 --patch 临时覆盖, 不改用户配置)。"""
    if not str(name or "").strip():
        with _last_lock:
            _selected["provider"] = ""
            _selected["model"] = ""
            _selected["effort"] = ""
        return "auto"
    row = resolve_model(name)
    if not row:
        raise DshError("DSH profile 中没有模型: %s" % name)
    with _last_lock:
        _selected["provider"] = str(row["provider"])
        _selected["model"] = str(row["id"])
    return "configured:%s/%s" % (row["provider"], row["id"])


def select_effort(level: str) -> str:
    """选择本轮推理强度(DSH reasoningEffort; 通过 --patch 临时覆盖)。"""
    eff = _norm_effort(level)
    with _last_lock:
        prov = _selected["provider"]
        mid = _selected["model"]
    row = None
    if prov and mid:
        row = resolve_model("%s/%s" % (prov, mid))
    if row is None:
        dflt = profile_default_model()
        if dflt.get("provider") and dflt.get("model"):
            row = resolve_model("%s/%s" % (dflt["provider"], dflt["model"]))
    allowed = effective_efforts(row)
    if row is not None and not allowed:
        raise DshError("模型 %s 未声明可用推理档" % row.get("id"))
    if allowed and eff not in allowed:
        raise DshError("模型 %s 不支持推理档 %s（可选：%s）"
                       % (row.get("id") if row else "", level,
                          "/".join(allowed)))
    with _last_lock:
        _selected["effort"] = eff
    return "configured:effort=%s" % eff


def select_thinking_level(level: str, model: str | None = None) -> dict:
    r = select_effort(level)
    return {"model": model or "", "thinking": {"current": str(level),
                                               "changed": True, "result": r}}

