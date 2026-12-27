# -*- coding: utf-8 -*-
"""model_registry.py —— beta.4 E6/B4-28 只读规范模型登记表（Phase 0）。

从各执行体 capabilities().models_detail 聚合 canonical 模型与 binding：
- 同名（归一化后）跨执行体归并为同一 canonical；
- 每个 binding 保留自己的原生模型 id、来源分组、能力差异（上下文/思考档/免费/阻塞）；
- 只读；不改变现有 agent-first 路由；不返回本机路径/密钥。
Phase 1（模型优先自动选执行体）默认关闭，另见 BETA4-SPEC-E6。
"""
from __future__ import annotations

import re
import time

_RE_NORM = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


def norm_key(display: str) -> str:
    return _RE_NORM.sub("", str(display or "").lower())


def model_family(display: str) -> str:
    s = str(display or "").lower()
    for token, fam in (
        ("deepseek", "deepseek"), ("glm", "glm"), ("qwen", "qwen"),
        ("千问", "qwen"), ("通义", "qwen"),
        ("kimi", "kimi"), ("minimax", "minimax"), ("space-bunny", "minimax"),
        ("doubao", "doubao"), ("豆包", "doubao"), ("seed", "doubao"),
        ("hy4", "tencent"), ("混元", "tencent"),
        ("step", "stepfun"), ("ling", "ant"), ("mimo", "xiaomi"),
        ("claude", "anthropic"), ("gpt", "openai"), ("gemini", "google"),
        ("llama", "meta"), ("grok", "xai"),
    ):
        if token in s:
            return fam
    return "unknown"


def build_registry(caps: dict | None = None) -> dict:
    """由 capabilities 构建规范模型 + binding 列表（纯内存，无 IO 路径）。"""
    if caps is None:
        import agent_adapter
        caps = agent_adapter.all_capabilities()
    models: dict[str, dict] = {}
    agents = []
    total_bindings = 0
    for agent in sorted((caps or {}).keys()):
        cap = caps.get(agent)
        if not isinstance(cap, dict):
            continue
        agents.append(agent)
        for row in cap.get("models_detail") or []:
            if not isinstance(row, dict):
                continue
            native = str(row.get("id") or "").strip()
            display = str(row.get("display") or native).strip()
            if not native or not display:
                continue
            key = norm_key(display)
            if not key:
                continue
            ent = models.get(key)
            if ent is None:
                ent = {
                    "id": key,
                    "display": display,
                    "family": model_family(display),
                    "aliases": [display],
                    "bindings": [],
                }
                models[key] = ent
            elif display not in ent["aliases"]:
                ent["aliases"].append(display)
            try:
                ctx = int(row.get("context") or 0)
            except (TypeError, ValueError):
                ctx = 0
            ent["bindings"].append({
                "agent": agent,
                "native_model_id": native,
                "source_group": row.get("source_group") or "other",
                "source_label": row.get("source_label") or "其他来源",
                "free": bool(row.get("free")),
                "blocked": bool(row.get("blocked")),
                "context": ctx,
                "context_tiers": list(row.get("context_tiers") or []),
                "thinking_levels": list(row.get("thinking_levels") or []),
                "credits": str(row.get("credits") or ""),
            })
            total_bindings += 1
    out = []
    for ent in models.values():
        ent["bindings"].sort(key=lambda b: (b["agent"], b["native_model_id"]))
        ent["agent_count"] = len({b["agent"] for b in ent["bindings"]})
        ent["multi_agent"] = ent["agent_count"] > 1
        out.append(ent)
    out.sort(key=lambda x: (x["display"].lower(), x["id"]))
    shared = sum(1 for x in out if x["multi_agent"])
    return {
        "ok": True,
        "models": out,
        "summary": {
            "canonical_count": len(out),
            "binding_count": total_bindings,
            "shared_count": shared,
            "unique_count": len(out) - shared,
            "agent_count": len(agents),
        },
        "generated_ts": time.time(),
    }


def registry_json() -> str:
    import json
    try:
        d = build_registry()
        return json.dumps(d, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "models": [],
                           "summary": {}, "message": str(e)[:160]},
                          ensure_ascii=False)
