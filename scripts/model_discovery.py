# -*- coding: utf-8 -*-
"""model_discovery.py —— 本地配置/CLI 驱动的模型自动发现（2026-12-22）。

目标：模型清单不再只能靠人工逐个抓取写死；用户在本机 OpenCode / DSH 配置里
新增/调整模型后，BotCabin 自动适配：
  · OpenCode: 读取 OPENCODE_CONFIG_DIR / OPENCODE_CONFIG / ~/.config/opencode
    下的 opencode.json(c) 与 OPENCODE_CONFIG_CONTENT，合并 `opencode models
    --standalone` 的实时列表；只提取模型元数据（不读取/不输出密钥字段）。
  · DeepSeek Harness: 由 dsh_driver 读取 desktop profile（mtime 变化自动刷新）。
能力不伪造：只暴露配置里声明或已验证的推理档；其余字段未知就留空/注明来源。
所有结果按「可执行文件 + 配置文件 mtime/size」签名缓存，升级/改配置自动失效。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

_CACHE: dict = {}
_CACHE_LOCK = __import__("threading").Lock()
_TTL_OPENCODE = 60.0
# E7/A2: 动态发现失败结果负缓存（默认 60s），避免 3s 轮询反复触发最长 30s 的 CLI；
# 成功/非失败结果不进 _NEG_CACHE。invalidate() 同时清理正缓存与负缓存。
_TTL_NEGATIVE = 60.0
_NEG_CACHE: dict = {}

_PROVIDER_LABELS = {
    "opencode": "OpenCode",
    "openrouter": "OpenRouter",
    "byteplus": "BytePlus",
    "volcengine": "Volcengine",
}


def invalidate(agent: str | None = None) -> None:
    with _CACHE_LOCK:
        if agent is None:
            _CACHE.clear()
            _NEG_CACHE.clear()
        else:
            key = (agent or "").lower()
            _CACHE.pop(key, None)
            _NEG_CACHE.pop(key, None)
            if key == "qwenwork":
                _CACHE.pop("qwenwork_discover", None)


def _copy_payload(payload: dict) -> dict:
    """缓存返回副本（列表浅拷贝+行浅拷贝），避免调用方修改污染缓存。"""
    out = dict(payload)
    if isinstance(out.get("models"), list):
        out["models"] = [dict(r) if isinstance(r, dict) else r
                         for r in out["models"]]
    if isinstance(out.get("warnings"), list):
        out["warnings"] = list(out["warnings"])
    return out


def _strip_jsonc(text: str) -> str:
    """去掉 JSONC 的 // 与 /* */ 注释及尾逗号（字符串内的内容保持不变）。"""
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
            j = text.find("\n", i + 2)
            i = n if j < 0 else j
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    cleaned = "".join(out)
    # 尾逗号（字符串外）：状态机扫描，字符串内的 ", }" / ", ]" 原样保留
    out2 = []
    i, n = 0, len(cleaned)
    in_str = False
    quote = ""
    while i < n:
        c = cleaned[i]
        if in_str:
            out2.append(c)
            if c == "\\" and i + 1 < n:
                out2.append(cleaned[i + 1])
                i += 2
                continue
            if c == quote:
                in_str = False
            i += 1
            continue
        if c in ('"', "'"):
            in_str = True
            quote = c
            out2.append(c)
            i += 1
            continue
        if c == ",":
            j = i + 1
            while j < n and cleaned[j] in " \t\r\n":
                j += 1
            if j < n and cleaned[j] in "}]":
                i += 1
                continue
        out2.append(c)
        i += 1
    return "".join(out2)


def _opencode_config_paths() -> list[Path]:
    """OpenCode 配置路径：OpenCode 原生全局/项目/祖先/.opencode + BotCabin 工作区。"""
    paths: list[Path] = []

    def add_file(p: str | Path | None):
        if not p:
            return
        try:
            pp = Path(str(p)).expanduser()
        except Exception:
            return
        if pp.is_file() and pp.suffix.lower() in (".json", ".jsonc"):
            try:
                key = str(pp.resolve())
            except OSError:
                key = str(pp)
            if key not in {str(x.resolve()) for x in paths if x.exists()}:
                paths.append(pp)

    try:
        import task_queue
        workspace = Path(task_queue.DATA_DIR) / "opencode_workspace"
    except Exception:
        workspace = None

    # 1) OpenCode 原生发现（全局 + 项目祖先 opencode.json(c) + .opencode/opencode.json(c)）
    try:
        import opencode_compat
        for _scope, p in opencode_compat.config_paths(cwd=Path.cwd()):
            add_file(p)
    except Exception:
        for env_key in ("OPENCODE_CONFIG",):
            add_file(os.environ.get(env_key, ""))
        dirs = []
        if os.environ.get("OPENCODE_CONFIG_DIR"):
            dirs.append(Path(os.environ["OPENCODE_CONFIG_DIR"]))
        dirs.append(Path.home() / ".config" / "opencode")
        try:
            dirs.append(Path.cwd())
        except Exception:
            pass
        for d in dirs:
            for name in ("opencode.json", "opencode.jsonc"):
                add_file(d / name)
    # 2) BotCabin 自己的 OpenCode 工作区配置（若有）
    if workspace is not None:
        for base in (workspace, workspace / ".opencode"):
            for name in ("opencode.json", "opencode.jsonc"):
                add_file(base / name)
    return paths


def _model_meta_from_obj(pname: str, mid: str, m: dict) -> dict:
    m = m if isinstance(m, dict) else {}
    full = "%s/%s" % (pname, mid)
    lim = m.get("limit") if isinstance(m.get("limit"), dict) else {}
    try:
        context = int(lim.get("context") or m.get("contextWindow") or m.get("context") or 0)
    except Exception:
        context = 0
    try:
        max_out = int(lim.get("output") or m.get("maxTokens") or m.get("max_output") or 0)
    except Exception:
        max_out = 0
    display = str(m.get("name") or "").strip() or mid
    variants = m.get("variants") if isinstance(m.get("variants"), dict) else {}
    efforts = []
    for k in variants:
        ks = str(k).strip().lower()
        if ks and re.fullmatch(r"[a-z][a-z0-9_-]{0,20}", ks):
            efforts.append(ks)
    inp = m.get("input") if isinstance(m.get("input"), list) else []
    if not inp and isinstance(m.get("modalities"), dict):
        inp = m["modalities"].get("input") if isinstance(
            m["modalities"].get("input"), list) else []
    vision = True if "image" in [str(x).lower() for x in inp] else None
    note_bits = ["OpenCode 本机配置"]
    if efforts:
        note_bits.append("配置声明 variants: " + "/".join(efforts))
    return {
        "id": full,
        "provider": pname,
        "model": mid,
        "display": display,
        "context": context,
        "max_output": max_out or None,
        "vision": vision,
        "efforts": efforts,
        "free": bool(m.get("free")) if isinstance(m.get("free"), bool) else False,
        "metadata_known": bool(context or max_out or efforts or display != mid),
        "source": "opencode_config",
        "note": " · ".join(note_bits),
    }


def _parse_opencode_config(text: str, errors: list | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        doc = json.loads(_strip_jsonc(text))
    except Exception as e:
        if errors is not None:
            errors.append(str(e)[:80])
        return out
    if not isinstance(doc, dict):
        return out
    provs = doc.get("provider")
    if not isinstance(provs, dict) or not provs:
        provs = doc.get("providers")
    if not isinstance(provs, dict):
        return out
    for pname, p in provs.items():
        if not isinstance(p, dict):
            continue
        models = p.get("models")
        if not isinstance(models, dict):
            continue
        for mid, m in models.items():
            # OpenCode/OpenRouter 模型 id 允许含 "/"（如 anthropic/claude-3.5-sonnet）
            if not isinstance(mid, str) or not mid.strip():
                continue
            pn = str(pname).strip()
            if not pn or "/" in pn:
                continue
            row = _model_meta_from_obj(pn, mid.strip(), m)
            out[row["id"]] = row
    return out


def _config_signature(paths: list[Path]) -> tuple:
    sig = []
    for p in paths:
        try:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    # OPENCODE_CONFIG_CONTENT 直接内容（仅本地内存 hash，不落盘/不打印）
    content = os.environ.get("OPENCODE_CONFIG_CONTENT", "")
    if content:
        sig.append(("OPENCODE_CONFIG_CONTENT",
                    hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()))
    return tuple(sig)


def _exe_signature() -> tuple:
    try:
        import opencode_driver as oc
        exe = oc._oc_exe() or ""
    except Exception:
        exe = ""
    try:
        st = Path(exe).stat() if exe else None
        return (exe, st.st_mtime_ns if st else 0, st.st_size if st else 0)
    except OSError:
        return (exe, 0, 0)


def _modelsdev_efforts(m: dict) -> list[str]:
    """Extract declared reasoning effort values from a models.dev model entry."""
    out: list[str] = []
    opts = m.get("reasoning_options")
    if isinstance(opts, list):
        for o in opts:
            if not isinstance(o, dict) or o.get("type") != "effort":
                continue
            vals = o.get("values")
            if not isinstance(vals, list):
                continue
            for v in vals:
                s = str(v or "").strip().lower()
                if s and re.fullmatch(r"[a-z][a-z0-9_-]{0,20}", s) and s not in out:
                    out.append(s)
    return out


def _opencode_db_path() -> Path:
    return Path.home() / ".local" / "share" / "opencode" / "opencode.db"


def _models_dev_cache_rows(force: bool = False) -> dict[str, dict]:
    """Read OpenCode's cached models.dev catalog from its SQLite kv (read-only).

    This is fallback metadata for OpenCode versions where `api model.list`
    is unavailable: the same catalog OpenCode itself uses. Only whitelisted
    public model fields are extracted; credentials/options are never read.
    """
    db = _opencode_db_path()
    try:
        st = db.stat()
        sig = (str(db), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _CACHE_LOCK:
        ent = _CACHE.get("modelsdev_sqlite")
        if not force and ent and ent.get("sig") == sig:
            return dict(ent.get("rows") or {})
    rows: dict[str, dict] = {}
    try:
        import sqlite3
        conn = sqlite3.connect("file:" + db.as_posix() + "?mode=ro", uri=True)
        try:
            vals = dict(conn.execute(
                "select key,value from kv where key in "
                "('models-dev:catalog','models-dev:v7:catalog')").fetchall())
        finally:
            conn.close()
        body = None
        raw = vals.get("models-dev:catalog")
        if raw:
            try:
                doc = json.loads(raw)
                body = doc.get("body") if isinstance(doc, dict) else None
                if isinstance(body, str):
                    doc = json.loads(body)
                provs = doc if isinstance(doc, dict) else {}
                if isinstance(provs.get("providers"), dict):
                    provs = provs["providers"]
            except Exception:
                provs = {}
        else:
            provs = {}
        if not provs and vals.get("models-dev:v7:catalog"):
            try:
                import base64
                import gzip
                v7 = json.loads(vals["models-dev:v7:catalog"])
                base = v7.get("base") if isinstance(v7, dict) else None
                if isinstance(base, str) and base:
                    doc = json.loads(gzip.decompress(base64.b64decode(base)).decode("utf-8"))
                    provs = doc if isinstance(doc, dict) else {}
                    if isinstance(provs.get("providers"), dict):
                        provs = provs["providers"]
            except Exception:
                provs = {}
        if isinstance(provs, dict):
            for pname, p in provs.items():
                if not isinstance(p, dict):
                    continue
                pn = str(p.get("id") or pname or "").strip()
                models = p.get("models")
                if not pn or not isinstance(models, dict):
                    continue
                for mid, m in models.items():
                    if not isinstance(mid, str) or not isinstance(m, dict):
                        continue
                    full = "%s/%s" % (pn, mid.strip())
                    lim = m.get("limit") if isinstance(m.get("limit"), dict) else {}
                    mods = m.get("modalities") if isinstance(m.get("modalities"), dict) else {}
                    inp = mods.get("input") if isinstance(mods.get("input"), list) else []
                    inp = [str(x).strip().lower() for x in inp if str(x).strip()]
                    efforts = _modelsdev_efforts(m)
                    try:
                        ctx = int(lim.get("context") or 0)
                        mo = int(lim.get("output") or 0)
                    except (TypeError, ValueError):
                        ctx, mo = 0, 0
                    rows[full] = {
                        "id": full, "provider": pn, "model": mid.strip(),
                        "display": str(m.get("name") or mid).strip() or mid,
                        "context": ctx, "max_output": mo or None,
                        "input": inp,
                        "vision": True if "image" in inp else (False if inp else None),
                        "efforts": efforts,
                        "reasoning": bool(m.get("reasoning")) or bool(efforts),
                        "free": bool(m.get("cost") and all(
                            float((m.get("cost") or {}).get(k) or 0) == 0
                            for k in ("input", "output")) and "-free" in mid.lower()) or "-free" in mid.lower(),
                        "status": str(m.get("status") or "active"),
                        "enabled": True,
                        "metadata_known": bool(ctx or mo or inp or efforts),
                        "source": "opencode_models_dev_cache",
                        "note": "OpenCode models.dev 本地缓存",
                    }
    except Exception:
        rows = {}
    with _CACHE_LOCK:
        _CACHE["modelsdev_sqlite"] = {"sig": sig, "rows": dict(rows)}
    return rows


def _merge_opencode_rows(ids: list[str], cfg_models: dict[str, dict],
                         extra_meta: dict[str, dict] | None = None) -> list[dict]:
    """把 CLI models 列表 + 配置模型 + models.dev 缓存合并成规范行。"""
    extra_meta = extra_meta or {}
    rows = []
    seen = set()
    for raw in ids:
        mid = str(raw or "").strip()
        if not mid or "/" not in mid or mid in seen:
            continue
        seen.add(mid)
        prov, _, mname = mid.partition("/")
        if mid in cfg_models:
            r = dict(cfg_models[mid])
            r["source"] = "opencode_config+cli"
            rows.append(r)
            continue
        if mid in extra_meta:
            r = dict(extra_meta[mid])
            r["source"] = "opencode_models_dev_cache+cli"
            rows.append(r)
            continue
        rows.append({
            "id": mid,
            "provider": prov,
            "model": mname,
            "display": mname,
            "context": 0,
            "max_output": None,
            "vision": None,
            "efforts": [],
            "free": False,
            "metadata_known": False,
            "source": "opencode_models_cli",
            "note": "OpenCode 本机 models 列表（参数未声明）",
        })
    for mid, r in cfg_models.items():
        if mid not in seen:
            seen.add(mid)
            rows.append(dict(r))
    # extra_meta（models.dev 本地缓存）只作 ids/cfg_models 的元数据补充（见上方 mid in extra_meta
    # 分支），不得把 models.dev 全量上万第三方模型无差别倒进用户目录：否则 model.list 超时
    # 回退时列表会从 ~400 个暴涨到上万模型（>10MB 响应），且违背 M6“只展示本机配置/CLI 结果”。
    # 友好显示：非 opencode provider 附 provider 名称，避免同名混淆
    for r in rows:
        prov = r.get("provider") or ""
        label = _PROVIDER_LABELS.get(prov, prov)
        if r.get("source") == "opencode_models_cli" or (prov and prov != "opencode"):
            if label and label.lower() not in str(r.get("display") or "").lower():
                r["display"] = "%s · %s" % (r.get("display") or r.get("model"), label)
    rows.sort(key=lambda x: (0 if x.get("provider") == "opencode" else 1,
                             str(x.get("provider") or ""),
                             str(x.get("id") or "")))
    return rows


def _merge_rich_rows(rich: list[dict], cfg_models: dict[str, dict]) -> list[dict]:
    """Merge model.list rich rows with extra config-declared models not loaded by CLI."""
    rows: list[dict] = []
    seen = set()
    for raw in rich:
        if not isinstance(raw, dict):
            continue
        mid = str(raw.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        r = dict(raw)
        cfg = cfg_models.get(mid)
        if cfg:
            # Keep CLI-computed metadata; only fill fields the source left empty.
            for k in ("display", "context", "max_output", "vision"):
                if not r.get(k) and cfg.get(k):
                    r[k] = cfg[k]
            if not r.get("efforts") and cfg.get("efforts"):
                r["efforts"] = list(cfg["efforts"])
            if cfg.get("source", "").startswith("opencode_config"):
                r["note"] = (r.get("note") or "") + " · 本机配置覆盖"
        rows.append(r)
    for mid, cfg in cfg_models.items():
        if mid not in seen:
            seen.add(mid)
            rows.append(dict(cfg))
    for r in rows:
        prov = r.get("provider") or ""
        label = _PROVIDER_LABELS.get(prov, prov)
        if prov and prov != "opencode":
            if label and label.lower() not in str(r.get("display") or "").lower():
                r["display"] = "%s · %s" % (r.get("display") or r.get("model"), label)
    rows.sort(key=lambda x: (0 if x.get("provider") == "opencode" else 1,
                             str(x.get("provider") or ""),
                             str(x.get("id") or "")))
    return rows


def discover_opencode(force: bool = False, now: float | None = None) -> dict:
    """自动发现 OpenCode 本机模型（model.list 富元数据 + 配置 + models.dev 缓存）。

    失败结果（无任何模型且有 warnings）进模块级负缓存 _NEG_CACHE（默认 60s），
    避免 3s 轮询反复触发最长 30s 的 CLI；成功/非失败结果走正缓存，不进负缓存。
    now 可注入便于测试 TTL 边界；force=True 跳过缓存立即重试。
    """
    paths = _opencode_config_paths()
    sig = ("opencode", _config_signature(paths), _exe_signature())
    now_ts = float(now if now is not None else time.time())
    with _CACHE_LOCK:
        if not force:
            neg = _NEG_CACHE.get("opencode")
            if neg and neg.get("sig") == sig \
                    and 0 <= now_ts - float(neg.get("ts") or 0) < _TTL_NEGATIVE:
                return _copy_payload(neg["payload"])
            ent = _CACHE.get("opencode")
            if ent and ent.get("sig") == sig \
                    and 0 <= now_ts - float(ent.get("ts") or 0) < _TTL_OPENCODE:
                return _copy_payload(ent["payload"])
    cfg_models: dict[str, dict] = {}
    warnings: list[str] = []
    for p in paths:
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="replace")
            errs: list = []
            for k, v in _parse_opencode_config(txt, errs).items():
                if k not in cfg_models or v.get("metadata_known"):
                    cfg_models[k] = v
            if errs:
                warnings.append("配置 %s 解析失败: %s" % (p.name, errs[0][:60]))
        except Exception as e:
            warnings.append("读取 %s 失败: %s" % (p.name, str(e)[:60]))
    content = os.environ.get("OPENCODE_CONFIG_CONTENT", "")
    if content:
        try:
            errs = []
            for k, v in _parse_opencode_config(content, errs).items():
                cfg_models[k] = v
            if errs:
                warnings.append("OPENCODE_CONFIG_CONTENT 解析失败: %s" % errs[0][:60])
        except Exception as e:
            warnings.append("OPENCODE_CONFIG_CONTENT 解析失败: %s" % str(e)[:60])

    rich: list[dict] = []
    rich_err = ""
    try:
        import opencode_driver as oc
        rich = oc.list_models_rich(timeout=30.0)
    except Exception as e:
        rich_err = str(e)[:120]
    source = ""
    if rich:
        rows = _merge_rich_rows(rich, cfg_models)
        source = ("opencode_model_list+config" if any(
            str(r.get("source") or "").startswith("opencode_config") for r in rows)
            else "opencode_model_list")
    else:
        if rich_err:
            warnings.append("OpenCode model.list 不可用，回退 models 列表: %s" % rich_err)
        ids: list[str] = []
        try:
            import opencode_driver as oc
            ids = oc.list_models_standalone(timeout=20.0)
        except Exception as e:
            warnings.append("opencode models --standalone 不可用: %s" % str(e)[:100])
        cache_rows = _models_dev_cache_rows(force=force)
        rows = _merge_opencode_rows(ids, cfg_models, cache_rows)
        if rows and any(r.get("source", "").startswith("opencode_models_dev_cache")
                        for r in rows):
            source = "opencode_models_dev_cache+cli" if ids else "opencode_models_dev_cache+config"
        elif ids:
            source = "opencode_cli+config"
        elif cfg_models:
            source = "opencode_config"
        else:
            source = "opencode_static_fallback"
    payload = {
        "agent": "opencode",
        "models": rows,
        "source": source,
        "dynamic": True,
        "config_files": [str(p) for p in paths],
        "warnings": warnings,
        "refreshed_ts": now_ts,
        "signature": str(sig)[:200],
    }
    with _CACHE_LOCK:
        if not rows and warnings:
            _CACHE.pop("opencode", None)
            _NEG_CACHE["opencode"] = {"sig": sig, "ts": now_ts,
                                      "payload": payload}
        else:
            _NEG_CACHE.pop("opencode", None)
            _CACHE["opencode"] = {"sig": sig, "ts": now_ts,
                                  "payload": payload}
    return _copy_payload(payload)


def _magpie_plugin_providers_path() -> Path:
    base = os.environ.get("MAGPIE_CONFIG_DIR", "").strip()
    root = Path(base) if base else (Path.home() / ".config" / "magpie")
    return root / "plugin-providers.json"


def magpie_model_index(force: bool = False) -> dict[str, dict]:
    """Reuse Magpie's cached provider/model catalog (plugin-providers.json).

    Magpie owns the provider plugins and normalizes their model metadata into
    this local file. We only read whitelisted metadata fields (no keys/tokens).
    Key is `<magpie-provider>/<model-id>` (matches DSH magpie route ids).
    """
    p = _magpie_plugin_providers_path()
    try:
        st = p.stat()
        sig = (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    with _CACHE_LOCK:
        ent = _CACHE.get("magpie_plugin")
        if not force and ent and ent.get("sig") == sig:
            return dict(ent.get("rows") or {})
    rows: dict[str, dict] = {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, list):
            doc = []
        for prov in doc:
            if not isinstance(prov, dict):
                continue
            pid = str(prov.get("id") or "").strip()
            models = prov.get("models")
            if not pid or not isinstance(models, list):
                continue
            for m in models:
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid:
                    continue
                full = "%s/%s" % (pid, mid)
                variants = m.get("variants") if isinstance(m.get("variants"), list) else []
                efforts = []
                for v in variants:
                    s = str(v or "").strip().lower()
                    if s and re.fullmatch(r"[a-z][a-z0-9_-]{0,20}", s) and s not in efforts:
                        efforts.append(s)
                try:
                    ctx = int(m.get("context") or 0)
                except (TypeError, ValueError):
                    ctx = 0
                try:
                    mo = int(m.get("output") or 0)
                except (TypeError, ValueError):
                    mo = 0
                inputs = m.get("inputs") if isinstance(m.get("inputs"), list) else []
                inp = [str(x).strip().lower() for x in inputs if str(x).strip()]
                if m.get("image") is True and "image" not in inp:
                    inp.append("image")
                rows[full] = {
                    "id": full,
                    "provider": pid,
                    "model": mid,
                    "display": str(m.get("name") or mid).strip() or mid,
                    "context": ctx,
                    "max_output": mo or None,
                    "input": inp,
                    "vision": True if "image" in inp else (False if inp else None),
                    "efforts": efforts,
                    "reasoning": bool(m.get("reasoning")) or bool(efforts),
                    "free": bool(m.get("free")),
                    "metadata_known": bool(ctx or mo or inp or efforts),
                    "source": "magpie_plugin_cache",
                    "note": "Magpie 本机模型缓存",
                }
    except Exception:
        rows = {}
    with _CACHE_LOCK:
        _CACHE["magpie_plugin"] = {"sig": sig, "rows": dict(rows)}
    return rows


_QWENWORK_TTL = 600.0
_QWENWORK_NEG_TTL = 900.0


_QWENWORK_BG = {"in_flight": False, "last_try": 0.0}


def _qwenwork_refresh_sync(now_ts: float) -> dict:
    try:
        import qwenwork_driver
        rows = qwenwork_driver.list_models()
        out = []
        for r in rows or []:
            mid = str((r or {}).get("id") or "").strip()
            if not mid:
                continue
            out.append({"id": mid, "display": mid,
                        "note": str((r or {}).get("note") or "")[:120],
                        "source": "qwenwork_cli"})
        payload = {"agent": "qwenwork", "models": out, "source": "qwenwork_cli",
                   "dynamic": True, "warnings": [], "refreshed_ts": now_ts}
        ttl = _QWENWORK_TTL
    except Exception as e:
        payload = {"agent": "qwenwork", "models": [],
                   "source": "qwenwork_cli_unavailable", "dynamic": True,
                   "warnings": [str(e)[:120] or "Qoder CLI 不可用"],
                   "refreshed_ts": now_ts}
        ttl = _QWENWORK_NEG_TTL
    with _CACHE_LOCK:
        _CACHE["qwenwork_discover"] = {"ts": now_ts, "ttl": ttl,
                                       "payload": payload}
    return _copy_payload(payload)


def discover_qwenwork(force: bool = False, now: float | None = None) -> dict:
    """QwenWork 自带 CLI（qoderclicn --list-models）原生模型清单。

    仅当 CLI 已登录时返回模型；未安装/未登录时返回空列表 + warning，
    调用方自动回退静态产品目录（不阻塞、不自动登录、不保存任何凭据）。
    非 force 调用不阻塞请求线程：缓存过期时后台刷新，本次先用旧缓存/静态目录。
    """
    now_ts = float(now if now is not None else time.time())
    with _CACHE_LOCK:
        ent = _CACHE.get("qwenwork_discover")
        if not force and ent and 0 <= now_ts - float(ent.get("ts") or 0) < float(ent.get("ttl") or _QWENWORK_TTL):
            return _copy_payload(ent["payload"])
    if force:
        return _qwenwork_refresh_sync(now_ts)
    with _CACHE_LOCK:
        if not _QWENWORK_BG["in_flight"] and now_ts - float(_QWENWORK_BG["last_try"]) > 5.0:
            _QWENWORK_BG["in_flight"] = True
            _QWENWORK_BG["last_try"] = now_ts

            def _bg():
                try:
                    _qwenwork_refresh_sync(time.time())
                finally:
                    with _CACHE_LOCK:
                        _QWENWORK_BG["in_flight"] = False

            __import__("threading").Thread(target=_bg, daemon=True).start()
        ent = _CACHE.get("qwenwork_discover")
        if ent:
            return _copy_payload(ent["payload"])
    return {"agent": "qwenwork", "models": [], "source": "qwenwork_cli_pending",
            "dynamic": False, "warnings": [], "refreshed_ts": now_ts}


def discover_models(agent: str, force: bool = False,
                    now: float | None = None) -> dict:
    a = (agent or "").lower()
    now_ts = float(now if now is not None else time.time())
    if a == "opencode":
        return discover_opencode(force=force, now=now_ts)
    if a == "qwenwork":
        return discover_qwenwork(force=force, now=now_ts)
    if a == "deepseek-harness":
        # DSH 的解析/缓存由 dsh_driver 负责（profile mtime 自动刷新）；
        # 此处对失败（异常/warnings）结果加模块级负缓存（默认 60s），成功不进负缓存。
        p = None
        try:
            import dsh_driver
            p = dsh_driver._desktop_profile_patch()
            st = p.stat() if p and p.is_file() else None
            sig = (str(p) if p else "", st.st_mtime_ns if st else 0,
                   st.st_size if st else 0)
        except Exception:
            sig = ("", 0, 0)
        with _CACHE_LOCK:
            if not force:
                neg = _NEG_CACHE.get(a)
                if neg and neg.get("sig") == sig \
                        and 0 <= now_ts - float(neg.get("ts") or 0) < _TTL_NEGATIVE:
                    return _copy_payload(neg["payload"])
        try:
            import dsh_driver
            rows = dsh_driver.list_models(force=force)
        except Exception as e:
            payload = {"agent": a, "models": [], "source": "dsh_profile",
                       "dynamic": True, "config_files": [],
                       "warnings": [str(e)[:100] or "DSH 模型发现失败"],
                       "refreshed_ts": now_ts}
            with _CACHE_LOCK:
                _NEG_CACHE[a] = {"sig": sig, "ts": now_ts,
                                 "payload": payload}
            return _copy_payload(payload)
        p_ok = p is not None and p.is_file()
        payload = {
            "agent": a, "models": rows or [], "source": "dsh_profile",
            "dynamic": True, "config_files": [str(p)] if p_ok else [],
            "warnings": [], "refreshed_ts": now_ts,
        }
        with _CACHE_LOCK:
            _NEG_CACHE.pop(a, None)
        return _copy_payload(payload)
    return {"agent": a, "models": [], "source": "static", "dynamic": False,
            "warnings": [], "refreshed_ts": now_ts}
