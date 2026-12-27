# -*- coding: utf-8 -*-
"""model_router.py —— beta.4 E6/B4-29 模型优先 Phase 1（实验开关，默认关闭）。

边界（与 MODEL-FIRST-ROUTING-2026-12-23 §8 / E6 SPEC 一致）：
- 默认关闭：只有环境变量 BOTCABIN_MODEL_FIRST_EXPERIMENT 明确开启时才工作；
- 只处理 route_mode=model；未开启时显式 model 路由直接拒绝，不静默改走 agent-first；
- 显式 agent（参数或 @agent）优先，不自动改派到别的执行体；
- 只接受同一 canonical 模型（严格 canonical/alias 匹配）；不跨模型、不跨服务商 fallback；
- 硬过滤：执行体不可用/停用/忙碌、模型 blocked、账号 known_block/429 冷却、
  缺少必需思考档/上下文档位/附件能力；
- 评分确定性：免费优先 > 不忙碌 > ready > agent 名 > native id；记录可解释 reason；
- 纯函数 select/resolve 可注入 caps/roster/health_lookup 便于离线测试；
  不返回本机路径/密钥/正文。
"""
from __future__ import annotations

import json
import os

import model_registry

FLAG_ENV = "BOTCABIN_MODEL_FIRST_EXPERIMENT"
_TRUE = {"1", "true", "on", "yes"}


def experiment_enabled() -> bool:
    v = str(os.environ.get(FLAG_ENV, "")).strip().lower()
    return v in _TRUE


def status_json() -> str:
    return json.dumps({
        "ok": True,
        "enabled": experiment_enabled(),
        "flag": FLAG_ENV,
        "default": False,
        "scope": "route_mode=model only; explicit agent wins; no cross-model fallback",
        "message": ("模型优先实验已开启（仅 route_mode=model；显式执行体仍优先，不跨模型 fallback）"
                    if experiment_enabled() else "模型优先实验默认关闭"),
    }, ensure_ascii=False)


def _low(v) -> str:
    return str(v or "").strip().lower()


def _roster_map(roster) -> dict:
    out: dict = {}
    if isinstance(roster, dict):
        for a in roster.get("agents") or []:
            if isinstance(a, dict) and a.get("name"):
                out[str(a["name"])] = a
    return out


def _health_lookup(agent: str, native: str, health_lookup=None):
    if health_lookup is not None:
        try:
            return health_lookup(agent, native) or None
        except Exception:
            return None
    try:
        import agent_errors as ae
        blk = ae.known_block(agent, ttl_s=600.0)
        if blk:
            return {"kind": "blocked", "code": str(blk.get("code") or "BLOCKED")}
        rc = ae.rate_cooldown(agent, native)
        if rc:
            return {"kind": "rate_cooldown", "code": "RATE_LIMITED"}
    except Exception:
        pass
    return None


def _supports(binding: dict, payload: dict) -> tuple[bool, str]:
    req_level = str(payload.get("thinking_level") or "").strip()
    if req_level:
        levels = [_low(x) for x in (binding.get("thinking_levels") or [])]
        if not levels or _low(req_level) not in levels:
            return False, "thinking_level_unsupported"
    req_ctx = str(payload.get("context_tier") or "").strip()
    if req_ctx:
        tiers = [_low(x) for x in (binding.get("context_tiers") or [])]
        if not tiers or _low(req_ctx) not in tiers:
            return False, "context_tier_unsupported"
    if payload.get("max_mode") is True:
        # Phase 0 登记表尚未收 max_mode 能力位：不伪造支持，需用户显式关闭实验或换模型
        return False, "max_mode_unverified"
    return True, ""


def _find_model(models: list, ref: str):
    key = model_registry.norm_key(ref)
    if not key:
        return None
    for m in models:
        if str(m.get("id") or "") == key:
            return m
        for a in m.get("aliases") or []:
            if model_registry.norm_key(a) == key:
                return m
    return None


def resolve(payload, *, caps=None, roster=None, registry=None,
            health_lookup=None) -> dict:
    """解析模型优先请求；返回 resolved_agent/resolved_model/decision_reason 或 error。"""
    p = payload if isinstance(payload, dict) else {}
    if _low(p.get("route_mode")) != "model":
        return {"ok": False, "code": "ROUTE_MODE_NOT_MODEL",
                "message": "模型优先只处理 route_mode=model"}
    if not experiment_enabled():
        return {"ok": False, "code": "MODEL_FIRST_DISABLED",
                "message": "模型优先实验默认关闭（%s=1 才启用）" % FLAG_ENV}
    ref = str(p.get("model_ref") or p.get("model") or "").strip()
    if not ref:
        return {"ok": False, "code": "MODEL_REF_REQUIRED",
                "message": "模型优先需要指定 model_ref"}
    if caps is None:
        try:
            import agent_adapter as _aa
            caps = _aa.all_capabilities() or {}
        except Exception:
            caps = {}
    if registry is None:
        registry = model_registry.build_registry(caps)
    model = _find_model(registry.get("models") or [], ref)
    if not model:
        return {"ok": False, "code": "MODEL_UNAVAILABLE",
                "message": "本机目录里没有该模型（不跨模型/跨服务商自动 fallback）",
                "requested_model": ref}
    explicit_agent = str(p.get("agent") or "").strip()
    if roster is None:
        try:
            import agent_roster
            rmap = _roster_map(agent_roster.snapshot())
        except Exception:
            rmap = {}
    else:
        rmap = _roster_map(roster)
    candidates = []
    rejected = []
    for b in model.get("bindings") or []:
        if not isinstance(b, dict):
            continue
        agent = str(b.get("agent") or "").strip()
        if not agent:
            continue
        if explicit_agent and agent != explicit_agent:
            continue
        if b.get("blocked"):
            rejected.append({"agent": agent, "reason": "model_blocked"})
            continue
        r = rmap.get(agent)
        if r is not None:
            if (r.get("installed") is False or r.get("enabled") is False
                    or str(r.get("phase") or "") in ("missing", "disabled")):
                rejected.append({"agent": agent, "reason": "agent_unavailable"})
                continue
            if r.get("busy"):
                rejected.append({"agent": agent, "reason": "busy"})
                continue
        elif rmap:
            rejected.append({"agent": agent, "reason": "not_in_roster"})
            continue
        ok_sup, why = _supports(b, p)
        if not ok_sup:
            rejected.append({"agent": agent, "reason": why})
            continue
        if p.get("attachments"):
            cap = (caps or {}).get(agent) if isinstance(caps, dict) else None
            att = cap.get("attachments") if isinstance(cap, dict) else None
            if isinstance(att, dict) and att.get("supported") is False:
                rejected.append({"agent": agent, "reason": "attachments_unsupported"})
                continue
        native = str(b.get("native_model_id") or "")
        h = _health_lookup(agent, native, health_lookup)
        if h:
            rejected.append({"agent": agent,
                             "reason": str(h.get("kind") or "health_block")})
            continue
        candidates.append(b)
    if not candidates:
        return {
            "ok": False,
            "code": "MODEL_AGENT_UNAVAILABLE" if explicit_agent else "MODEL_UNAVAILABLE",
            "message": ("显式指定的执行体不支持该模型或当前不可用"
                        if explicit_agent else
                        "没有满足条件的可用执行体（不跨模型/跨服务商自动 fallback）"),
            "requested_model": str(model.get("display") or ref),
            "rejected": rejected[:12],
        }

    def score(b):
        agent = str(b.get("agent") or "")
        r = rmap.get(agent) or {}
        return (
            0 if b.get("free") else 1,
            0 if not r.get("busy") else 1,
            0 if str(r.get("phase") or "") == "ready" else 1,
            agent,
            str(b.get("native_model_id") or ""),
        )

    candidates.sort(key=score)
    best = candidates[0]
    agent = str(best.get("agent") or "")
    native = str(best.get("native_model_id") or "")
    reasons = []
    if best.get("free"):
        reasons.append("free")
    rbest = rmap.get(agent) or {}
    if not rbest.get("busy"):
        reasons.append("not_busy")
    if str(rbest.get("phase") or "") == "ready":
        reasons.append("ready")
    if len(candidates) > 1:
        reasons.append("healthy_candidate")
    if explicit_agent:
        reasons.append("explicit_agent")
    if not reasons:
        reasons.append("healthy_fallback")
    return {
        "ok": True,
        "enabled": True,
        "route_mode": "model",
        "requested_model": str(model.get("display") or ref),
        "canonical_id": str(model.get("id") or ""),
        "model_family": str(model.get("family") or "unknown"),
        "resolved_agent": agent,
        "resolved_model": native,
        "binding": {
            "agent": agent,
            "native_model_id": native,
            "source_group": str(best.get("source_group") or "other"),
            "source_label": str(best.get("source_label") or ""),
            "free": bool(best.get("free")),
            "context": best.get("context") or 0,
        },
        "decision_reason": "+".join(reasons),
        "candidate_count": len(candidates),
        "candidates": [
            {"agent": str(c.get("agent") or ""),
             "native_model_id": str(c.get("native_model_id") or ""),
             "free": bool(c.get("free"))}
            for c in candidates
        ],
        "rejected": rejected[:12],
        "fallback": False,
    }
