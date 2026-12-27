# -*- coding: utf-8 -*-
"""magpie_compat.py —— Magpie 插件/发现元数据的**可选**只读兼容桥（2026-12-26）。

定位更正（重要）：
  · **不是基线依赖**：目标机器没有 Magpie 时，BotCabin 通过 `opencode_compat.py` 直接
    发现 OpenCode 原生插件/SKILL/MCP/provider，并通过 OpenCode 宿主运行它们；
    Magpie 社区插件本身是 OpenCode 1.x/2.x 插件，无需 Magpie 也能由 OpenCode 使用。
  · 本模块仅作为**可选增强**：当本机恰好存在 Magpie 且其归一化缓存（12 providers/199 models）
    比 OpenCode 当前可见信息更全时，可作为 provider/model 元数据补全来源（不执行插件、
    不读取登录态）。机器无 Magpie 时所有调用返回空结构，调用方必须无感降级。

学到 Magpie 的“精髓”后，BotCabin 不照搬它的运行时（Bun/JS 插件 + 宿主 OAuth 托管），
而是直接复用它对第三方生态最有价值的三样“公开元数据”：
  1. plugin-providers.json：provider 插件自描述并经宿主归一化后的 provider/model 目录
     （id/name/spec/npm/api/methods/options/models，含 12 providers / 199 models 级别）；
  2. plugin-loaded.json / plugins.json：已装插件 spec 与其 provides（provider ids）；
  3. plugin-updates.json / migrations.json：版本迁移记录（只保留包名与版本，绝不读账号）。

安全/隐私红线：
  · 不读取 plugin-auth.json，不触碰 accounts/accountId/token/apiKey 等任何凭据字段；
  · 所有返回结构按白名单重建，绝不把本机绝对路径带入返回值；
  · 只做元数据读取与声明式转换，不执行 Magpie/OpenCode 插件 JS，不发起网络请求。

用途：
  · tools/magpie_to_botcabin.py：把本机 Magpie provider 元数据转成 BotCabin 声明式
    catalog 插件 JSON（供社区插件 v2/S1+ 使用），外部作者/用户迁移零代码；
  · 后续 API/UI 可调用 detect()/discover_for_agent() 只读展示“来自 Magpie 的来源”。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

MAX_PROVIDERS = 64
MAX_MODELS_PER_PROVIDER = 512
MAX_TEXT = 160
_SAFE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,40}$")
_SCHEME_HOST_RE = re.compile(r"^https?://[^\s]+$")

# BotCabin 执行体 id → Magpie provider id（覆盖同源头部产品；只读元数据映射）
AGENT_PROVIDER_MAP = {
    "workbuddy": "workbuddy",
    "workbuddy-ai": "workbuddy-ai",
    "trae": "trae-cn",
    "qwenwork": "qwenwork",
}


def config_dir(magpie_root: str | Path | None = None) -> Path:
    if magpie_root:
        return Path(magpie_root)
    base = os.environ.get("MAGPIE_CONFIG_DIR", "").strip()
    if base:
        return Path(base)
    return Path.home() / ".config" / "magpie"


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _text(v, limit: int = MAX_TEXT) -> str:
    if not isinstance(v, str):
        return ""
    s = re.sub(r"\s+", " ", v).strip()
    return s[:limit]


def _int(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _num(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return None


def _public_url(v) -> str:
    s = _text(v, 300)
    if not _SCHEME_HOST_RE.match(s):
        return ""
    # 去掉 query/fragment，避免把可能存在的临时签名参数带出去
    return s.split("?", 1)[0].split("#", 1)[0][:300]


def _clean_model(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    mid = _text(raw.get("id"), 120)
    if not mid:
        return None
    limit = raw.get("limit") if isinstance(raw.get("limit"), dict) else {}
    ctx = _int(raw.get("context") or limit.get("context"))
    out = _int(raw.get("output") or limit.get("output"))
    variants = raw.get("variants") if isinstance(raw.get("variants"), list) else []
    efforts = []
    for v in variants:
        s = _text(v, 24).lower()
        if s and re.fullmatch(r"[a-z][a-z0-9_-]{0,20}", s) and s not in efforts:
            efforts.append(s)
    inputs = raw.get("inputs") or raw.get("input") or []
    if isinstance(inputs, str):
        inputs = [inputs]
    inp = []
    for x in inputs if isinstance(inputs, list) else []:
        s = _text(x, 20).lower()
        if s and s not in inp:
            inp.append(s)
    image_flag = raw.get("image")
    vision = True if image_flag is True or "image" in inp else (
        False if image_flag is False or inp else None)
    free = bool(raw.get("free"))
    rate = _num(raw.get("rate"))
    rate_was = _num(raw.get("rateWas", raw.get("rate_was")))
    return {
        "id": mid,
        "display": _text(raw.get("name"), 120) or mid,
        "context": ctx,
        "max_output": out or None,
        "thinking_levels": efforts,
        "inputs": inp,
        "vision": vision,
        "reasoning": bool(raw.get("reasoning")) or bool(efforts),
        "free": free,
        "rate": rate,
        "rate_was": rate_was,
        "provider_model_id": _text(raw.get("apiId"), 120) or mid,
        "npm": _text(raw.get("npm"), 80),
    }


def _clean_method(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    mtype = _text(raw.get("type"), 24).lower()
    label = _text(raw.get("label"), 120)
    if not mtype and not label:
        return None
    return {"type": mtype or "unknown", "label": label}


def _clean_option(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    key = _text(raw.get("key"), 60)
    if not key:
        return None
    return {
        "key": key,
        "label": _text(raw.get("label"), 120),
        "description": _text(raw.get("description"), 240),
        "default": raw.get("default") if isinstance(raw.get("default"), (bool, int, float, str)) else None,
    }


def _clean_provider(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    pid = _text(raw.get("id"), 60).lower()
    if not pid or not _SAFE_ID_RE.match(pid):
        return None
    models = []
    raw_models = raw.get("models") if isinstance(raw.get("models"), list) else []
    for m in raw_models[:MAX_MODELS_PER_PROVIDER]:
        cm = _clean_model(m) if isinstance(m, dict) else None
        if cm:
            models.append(cm)
    methods = []
    for m in raw.get("methods") if isinstance(raw.get("methods"), list) else []:
        cm = _clean_method(m)
        if cm and cm not in methods:
            methods.append(cm)
    options = []
    for o in raw.get("options") if isinstance(raw.get("options"), list) else []:
        co = _clean_option(o)
        if co:
            options.append(co)
    return {
        "id": pid,
        "name": _text(raw.get("name"), 80) or pid,
        "spec": _text(raw.get("spec"), 120),
        "npm": _text(raw.get("npm"), 80),
        "api": _public_url(raw.get("api")),
        "methods": methods,
        "options": options,
        "usage": bool(raw.get("usage")),
        "checkin": bool(raw.get("checkin")),
        "signed_in": bool(raw.get("signedIn")),
        "auth_type": _text(raw.get("authType"), 24),
        "model_count": len(models),
        "models": models,
    }


def read_plugin_providers(magpie_root: str | Path | None = None) -> list[dict]:
    """只读 plugin-providers.json，返回白名单重建后的 provider 列表（无凭据/无路径）。"""
    root = config_dir(magpie_root)
    doc = _read_json(root / "plugin-providers.json")
    if not isinstance(doc, list):
        return []
    out = []
    for raw in doc[:MAX_PROVIDERS]:
        cp = _clean_provider(raw) if isinstance(raw, dict) else None
        if cp:
            out.append(cp)
    return out


def read_installed_plugins(magpie_root: str | Path | None = None) -> dict:
    """已装插件/版本迁移元数据摘要；绝不读取 plugin-auth.json 或账号字段。"""
    root = config_dir(magpie_root)
    specs_doc = _read_json(root / "plugins.json")
    specs = []
    if isinstance(specs_doc, dict):
        for it in specs_doc.get("plugins") or []:
            if isinstance(it, dict):
                spec = _text(it.get("spec") or it.get("name"), 120)
                if spec and spec not in specs:
                    specs.append(spec)
            elif isinstance(it, str):
                spec = _text(it, 120)
                if spec and spec not in specs:
                    specs.append(spec)
    loaded = []
    loaded_doc = _read_json(root / "plugin-loaded.json")
    if isinstance(loaded_doc, dict):
        for it in loaded_doc.get("plugins") or []:
            if not isinstance(it, dict):
                continue
            spec = _text(it.get("spec"), 120)
            provides = []
            for p in it.get("provides") or []:
                s = _text(p, 60).lower()
                if s and s not in provides:
                    provides.append(s)
            if spec or provides:
                loaded.append({"spec": spec, "provides": provides})
    updates = []
    upd_doc = _read_json(root / "plugin-updates.json")
    if isinstance(upd_doc, dict):
        for it in upd_doc.get("updated") or []:
            if not isinstance(it, dict):
                continue
            pkg = _text(it.get("package"), 120)
            if not pkg:
                continue
            updates.append({
                "package": pkg,
                "from": _text(it.get("from"), 40),
                "to": _text(it.get("to"), 40),
                "at": _text(it.get("at"), 40),
            })
    migrations = {}
    mig_doc = _read_json(root / "migrations.json")
    if isinstance(mig_doc, dict):
        for pid, ent in list(mig_doc.items())[:MAX_PROVIDERS]:
            if not isinstance(ent, dict):
                continue
            key = _text(pid, 60).lower()
            if not key or not _SAFE_ID_RE.match(key):
                continue
            migrations[key] = {
                "state": _text(ent.get("state"), 24),
                "package": _text(ent.get("package"), 120),
            }
    return {
        "available": bool(specs or loaded),
        "specs": specs[:MAX_PROVIDERS],
        "loaded": loaded[:MAX_PROVIDERS],
        "updates": updates[-30:],
        "migrations": migrations,
    }


def detect(magpie_root: str | Path | None = None) -> dict:
    """面向 UI/诊断的只读摘要：不暴露任何本机路径或凭据。"""
    root = config_dir(magpie_root)
    providers = read_plugin_providers(root)
    installed = read_installed_plugins(root)
    total_models = sum(p.get("model_count") or len(p.get("models") or []) for p in providers)
    return {
        "available": bool(providers or installed.get("available")),
        "providers": len(providers),
        "models": total_models,
        "plugin_count": len(installed.get("loaded") or []),
        "signed_in": [p["id"] for p in providers if p.get("signed_in")],
        "mapped_agents": {a: p for a, p in AGENT_PROVIDER_MAP.items()
                          if any(x["id"] == p for x in providers)},
        "plugins": installed.get("loaded") or [],
        "updates": installed.get("updates") or [],
    }


def discover_for_agent(agent: str, magpie_root: str | Path | None = None) -> dict | None:
    pid = AGENT_PROVIDER_MAP.get((agent or "").strip().lower())
    if not pid:
        return None
    for prov in read_plugin_providers(magpie_root):
        if prov["id"] == pid:
            return prov
    return None


def to_plugin_document(provider: dict | str,
                       magpie_root: str | Path | None = None) -> dict | None:
    """把 Magpie provider 元数据转换为 BotCabin 声明式 catalog 插件（schema v2 形状）。

    · 只含元数据/模型描述/带标签的登录方式说明；无凭据、无账号、无本机路径；
    · 不包含可执行代码；认证仍由 Magpie/OpenCode 侧完成，BotCabin 不代登录；
    · 输出可直接作为 S1+ 声明式 catalog 插件样例/导入产物。
    """
    if isinstance(provider, str):
        prov = next((x for x in read_plugin_providers(magpie_root)
                     if x["id"] == provider.strip().lower()), None)
    else:
        prov = _clean_provider(provider if isinstance(provider, dict) else {})
    if not prov:
        return None
    pid = prov["id"]
    safe_id = "magpie-" + re.sub(r"[^a-z0-9_\-]", "-", pid).strip("-")
    safe_id = safe_id[:31].rstrip("-") or "magpie-provider"
    models = []
    for m in prov.get("models") or []:
        models.append({
            "id": m["id"],
            "display": m["display"],
            "context": m["context"],
            "max_output": m["max_output"],
            "thinking_levels": list(m.get("thinking_levels") or []),
            "vision": m.get("vision"),
            "reasoning": bool(m.get("reasoning")),
            "free": bool(m.get("free")),
            "rate": m.get("rate"),
            "source_group": "magpie_cache",
            "provider_model_id": m.get("provider_model_id") or m["id"],
        })
    return {
        "schema_version": 2,
        "id": safe_id,
        "name": "Magpie · %s" % (prov.get("name") or pid),
        "version": "1.0.0",
        "type": "catalog",
        "description": "从本机 Magpie 插件元数据导入的只读模型目录（不含凭据，不执行插件代码）。",
        "source": {
            "kind": "magpie-provider",
            "provider": pid,
            "spec": prov.get("spec") or "",
            "adapter": "magpie_compat/read-only",
        },
        "provides": {"provider": pid, "models": len(models)},
        "auth": {
            "host_managed_by": "magpie",
            "methods": [m.get("label") or m.get("type") for m in prov.get("methods") or []],
            "note": "BotCabin 不读取/不保存 Magpie 登录令牌，也不代登录；实际调用由 Magpie/OpenCode 侧完成。",
        },
        "ui_options": prov.get("options") or [],
        "models": models,
        "permissions": [],
        "notes": "由 tools/magpie_to_botcabin.py 生成；外部迁移零代码；如来源变更可重新导入覆盖。",
    }


def to_plugin_documents(magpie_root: str | Path | None = None) -> list[dict]:
    out = []
    for prov in read_plugin_providers(magpie_root):
        doc = to_plugin_document(prov)
        if doc:
            out.append(doc)
    return out
