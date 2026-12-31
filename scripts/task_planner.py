# -*- coding: utf-8 -*-
"""task_planner.py —— beta.5 核心 1：可接管的任务计划（Lead 式规划/执行分离）。

设计约束：
  · 复杂任务才需要计划；简单请求保持单执行体直达，不经过这里；
  · 计划严格 2–4 步，用户确认（可编辑步骤/执行体）后才执行；
  · 每步经标准 m2_api.dispatch 闸门（隐私防火墙/安全闸/预算），有界单步超时；
  · 失败立即停止，不自动重试；有 approval_after 的步骤执行后停在 waiting_approval；
  · 全部步骤完成后停在 waiting_human 交人验收，只有人调用 accept 才算 done。
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
_LOCK = threading.RLock()
MAX_STEPS = 4
MIN_STEPS = 2
MAX_PLANS = 80
MAX_CUSTOM_TEMPLATES = 30
STEP_WAIT_TIMEOUT_S = 600.0
# NF-01(2026-12-28): 有界并行 DAG-lite；同批最多 2 步同时执行，失败即停。
MAX_PARALLEL_STEPS = 2
_GOAL_MAX = 4000
_FIELD_MAX = 600

BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "research_compare": {
        "id": "research_compare",
        "name": "调研对比",
        "description": "先梳理事实与选项，再做对比表和推荐结论（2 步）。",
        "steps": [
            {"title": "调研与要点整理", "role": "research",
             "instruction": "围绕目标收集关键事实、可选方案与证据，输出结构化调研笔记；区分事实、假设与待确认项。",
             "acceptance": "包含关键事实、选项与待确认项"},
            {"title": "对比与建议", "role": "review",
             "instruction": "基于上一步调研笔记，输出对比维度、方案优劣、推荐结论与风险提示。",
             "acceptance": "有明确对比维度、推荐结论和风险提示",
             "depends_on": ["s1"]},
        ],
        "builtin": True,
    },
    "document_deliver": {
        "id": "document_deliver",
        "name": "文档/周报",
        "description": "起草文档或周报，再由另一执行体做独立审校（2 步）。",
        "steps": [
            {"title": "起草初稿", "role": "draft",
             "instruction": "根据目标撰写完整初稿，结构清晰、信息可直接使用，不编造未提供的事实。",
             "acceptance": "初稿结构完整、可直接阅读"},
            {"title": "审校与修订建议", "role": "review",
             "instruction": "独立审校上一步初稿，检查事实、逻辑、遗漏和措辞，列出具体可执行的修改点，并给出修订后的关键段落。",
             "acceptance": "列出具体审校意见并给出关键修订段落",
             "depends_on": ["s1"]},
        ],
        "builtin": True,
    },
    "code_change": {
        "id": "code_change",
        "name": "代码改造",
        "description": "先分析改动范围，再实现并由独立审查者复核（3 步，含人工确认节点）。",
        "steps": [
            {"title": "分析范围与方案", "role": "research",
             "instruction": "阅读相关代码，明确改动范围、风险点、验证方式；输出简明实施计划，不修改文件。",
             "acceptance": "明确文件范围、风险与验证方式"},
            {"title": "实现改动", "role": "implement",
             "instruction": "按上一步方案实施代码改动，保持既有行为兼容，并运行必要的验证。",
             "acceptance": "改动完成且验证通过",
             "depends_on": ["s1"], "approval_after": True},
            {"title": "独立审查", "role": "review",
             "instruction": "独立审查上一步产出，重点看逻辑漏洞、边界条件、回归风险与遗漏测试；首行给出 VERDICT: APPROVE 或 VERDICT: REVISE。",
             "acceptance": "给出明确审查结论与可执行问题清单",
             "depends_on": ["s2"], "blind_review": True},
        ],
        "builtin": True,
    },
    "data_organize": {
        "id": "data_organize",
        "name": "资料整理",
        "description": "把杂乱资料整理成结构化结果并复核遗漏（2 步）。",
        "steps": [
            {"title": "归类与结构化", "role": "research",
             "instruction": "读取/梳理输入资料，按清晰维度归类、去重并生成结构化结果；不确定项单独列出。",
             "acceptance": "结构清晰、去重并标注不确定项"},
            {"title": "复核遗漏", "role": "review",
             "instruction": "独立复核上一步整理结果，检查遗漏、矛盾和格式问题，给出修正清单。",
             "acceptance": "给出具体遗漏/矛盾清单",
             "depends_on": ["s1"]},
        ],
        "builtin": True,
    },
    "decision_review": {
        "id": "decision_review",
        "name": "决策评估",
        "description": "先给方案与理由，再由独立执行体从风险与反方角度挑战（2 步）。",
        "steps": [
            {"title": "方案与理由", "role": "draft",
             "instruction": "针对目标给出候选方案、关键假设、支持理由与代价。",
             "acceptance": "有候选方案、假设与代价"},
            {"title": "风险与反方意见", "role": "review",
             "instruction": "以反方/风控视角挑战上一步方案，列出最大风险、失败条件与需要补充的信息。",
             "acceptance": "列出主要风险、失败条件和待补信息",
             "depends_on": ["s1"], "blind_review": True},
        ],
        "builtin": True,
    },
    "meeting_followup": {
        "id": "meeting_followup",
        "name": "会议跟进",
        "description": "从纪要提取行动项，再复核责任人与时间（2 步）。",
        "steps": [
            {"title": "提取行动项", "role": "research",
             "instruction": "从输入材料/目标中提取明确的行动项（做什么、谁负责、截止时间、依赖）。",
             "acceptance": "行动项包含事项/负责人/时间/依赖"},
            {"title": "复核与跟进清单", "role": "review",
             "instruction": "复核上一步行动项，标出缺失信息，输出可直接发送的跟进清单。",
             "acceptance": "输出可发送的跟进清单与缺失项",
             "depends_on": ["s1"]},
        ],
        "builtin": True,
    },
    "parallel_research": {
        "id": "parallel_research",
        "name": "并行调研对比",
        "description": "两个方向同时调研（最多并行 2 步），再由主执行体汇总结论（3 步）。",
        "steps": [
            {"title": "方向 A 调研", "role": "research",
             "instruction": "围绕目标独立调研方向 A（事实、数据、优缺点与证据），输出结构化调研笔记；不要假设另一个方向的结果。",
             "acceptance": "包含方向 A 的关键事实、优缺点与证据"},
            {"title": "方向 B 调研", "role": "research",
             "instruction": "围绕目标独立调研方向 B（事实、数据、优缺点与证据），输出结构化调研笔记；不要假设另一个方向的结果。",
             "acceptance": "包含方向 B 的关键事实、优缺点与证据"},
            {"title": "汇总结论", "role": "review",
             "instruction": "综合前两个方向的调研笔记，按统一维度对比，给出推荐结论、适用条件与风险提示；不要重复原始调研全文。",
             "acceptance": "有统一对比维度、明确推荐结论与风险提示",
             "depends_on": ["s1", "s2"]},
        ],
        "builtin": True,
    },
}

_TEMPLATE_HINTS = (
    ("code_change", r"代码|bug|修复|重构|函数|接口|测试|仓库|编译|实现|模块|脚本"),
    ("meeting_followup", r"会议|纪要|行动项|跟进"),
    ("research_compare", r"调研|对比|比较|竞品|选型|市场|方案对比"),
    ("decision_review", r"决策|评估|风险|利弊|反方|可行性"),
    ("data_organize", r"整理|归类|表格|csv|数据|清单|去重"),
    ("document_deliver", r"周报|报告|文档|文案|总结|文章|写作|初稿"),
)
_COMPLEX_HINTS = r"对比|调研|分析|方案|代码|实现|重构|审查|报告|周报|整理|计划|步骤|先.+再|拆解|会议|跟进|评估|复盘|多步"


def _data_dir() -> Path:
    try:
        import task_queue
        return Path(task_queue.DATA_DIR)
    except Exception:
        return DATA_DIR


def _plans_path() -> Path:
    return _data_dir() / "plans.json"


def _templates_path() -> Path:
    return _data_dir() / "plan_templates.json"


def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _clean_text(value: Any, limit: int = _FIELD_MAX) -> str:
    s = " ".join(str(value or "").split())
    return s[:limit]


def is_complex_request(text: str) -> bool:
    """简单请求不规划：仅文本启发式用于提示/默认建议，不拦截普通 dispatch 快路径。"""
    t = str(text or "").strip()
    if not t:
        return False
    if len(t) >= 120 or ("\n" in t and len(t) >= 40):
        return True
    return bool(re.search(_COMPLEX_HINTS, t))


def suggest_template(text: str) -> str:
    t = str(text or "")
    for tid, pat in _TEMPLATE_HINTS:
        if re.search(pat, t, re.I):
            return tid
    return "research_compare"


def list_templates() -> list[dict[str, Any]]:
    out = [dict(v) for v in BUILTIN_TEMPLATES.values()]
    custom = _load_json(_templates_path(), {})
    if isinstance(custom, dict):
        for v in custom.values():
            if isinstance(v, dict) and v.get("id") and v.get("steps"):
                out.append(v)
    return out


def get_template(template_id: str) -> dict[str, Any] | None:
    tid = str(template_id or "").strip()
    all_t = {t["id"]: t for t in list_templates()}
    return all_t.get(tid)


def _normalize_steps(raw_steps: Any, template_steps: list[dict] | None = None) -> list[dict]:
    src = raw_steps if isinstance(raw_steps, list) and raw_steps else (template_steps or [])
    out: list[dict] = []
    for i, item in enumerate(src[:MAX_STEPS]):
        if not isinstance(item, dict):
            continue
        step_id = str(item.get("id") or ("s%d" % (len(out) + 1))).strip()[:16]
        if not re.match(r"^[A-Za-z0-9_\-]{1,16}$", step_id):
            step_id = "s%d" % (len(out) + 1)
        if any(x["id"] == step_id for x in out):
            step_id = "s%d" % (len(out) + 1)
        deps = item.get("depends_on")
        if isinstance(deps, list):
            deps = [str(x) for x in deps if isinstance(x, str)][:4]
        else:
            deps = []
        out.append({
            "id": step_id,
            "title": _clean_text(item.get("title") or ("步骤 %d" % (len(out) + 1)), 80),
            "role": _clean_text(item.get("role") or "step", 24),
            "instruction": str(item.get("instruction") or "").strip()[:_GOAL_MAX],
            "acceptance": str(item.get("acceptance") or "").strip()[:300],
            "agent": str(item.get("agent") or "").strip().lower()[:40],
            "model": str(item.get("model") or "").strip()[:80],
            "depends_on": deps,
            "approval_after": bool(item.get("approval_after")),
            "blind_review": bool(item.get("blind_review")),
            "status": "pending",
            "task_id": "",
            "result_excerpt": "",
            "error": "",
            "evidence": {},
        })
    return out


def _effective_deps(steps: list[dict]) -> dict[str, list[str]]:
    """有效依赖：任一步显式声明 depends_on 时按 DAG；全为空时兼容旧模板为线性链。"""
    ids = [str(s.get("id") or "") for s in steps]
    explicit = any((s.get("depends_on") or []) for s in steps)
    out: dict[str, list[str]] = {}
    for i, s in enumerate(steps):
        sid = ids[i]
        if not sid:
            continue
        if explicit:
            out[sid] = [d for d in (s.get("depends_on") or [])
                        if d in ids and d != sid]
        else:
            out[sid] = [ids[i - 1]] if i > 0 else []
    return out


def _validate_dependencies(steps: list[dict]) -> tuple[bool, str, str]:
    """校验依赖：未知/自依赖/循环；返回 (ok, code, message)。"""
    ids = [str(s.get("id") or "") for s in steps]
    idset = set(ids)
    for s in steps:
        sid = str(s.get("id") or "")
        for d in (s.get("depends_on") or []):
            if d == sid:
                return False, "INVALID_DEPENDENCY", "步骤不能依赖自己"
            if d not in idset:
                return False, "INVALID_DEPENDENCY", "步骤「%s」依赖了不存在的步骤 %s" % (sid, d)
    deps = _effective_deps(steps)
    indeg = {sid: 0 for sid in ids}
    rev: dict[str, list[str]] = {sid: [] for sid in ids}
    for sid, ds in deps.items():
        indeg[sid] = len(ds)
        for d in ds:
            rev[d].append(sid)
    q = [sid for sid in ids if indeg.get(sid, 0) == 0]
    seen = 0
    while q:
        cur = q.pop(0)
        seen += 1
        for nxt in rev.get(cur, []):
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)
    if seen != len(ids):
        return False, "DEPENDENCY_CYCLE", "步骤依赖存在循环，无法执行"
    return True, "", ""


def draft_plan(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    goal = str(payload.get("text") or payload.get("goal") or "").strip()
    if not goal:
        return {"ok": False, "code": "EMPTY_TEXT", "message": "任务目标不能为空"}
    if len(goal) > _GOAL_MAX:
        return {"ok": False, "code": "TOO_LONG", "message": "任务目标过长（最多 4000 字）"}
    tid = str(payload.get("template_id") or "").strip()
    tpl = get_template(tid) if tid else None
    if tid and not tpl:
        return {"ok": False, "code": "TEMPLATE_NOT_FOUND", "message": "未知计划模板"}
    if not tpl:
        tpl = get_template(suggest_template(goal)) or list_templates()[0]
    raw_steps = payload.get("steps")
    if isinstance(raw_steps, list) and len(raw_steps) > MAX_STEPS:
        return {"ok": False, "code": "TOO_MANY_STEPS", "message": "计划最多 4 步"}
    steps = _normalize_steps(raw_steps, tpl.get("steps"))
    if len(steps) < MIN_STEPS:
        return {"ok": False, "code": "TOO_FEW_STEPS", "message": "计划至少需要 2 步"}
    if len(steps) > MAX_STEPS:
        return {"ok": False, "code": "TOO_MANY_STEPS", "message": "计划最多 4 步"}
    dep_ok, dep_code, dep_msg = _validate_dependencies(steps)
    if not dep_ok:
        return {"ok": False, "code": dep_code, "message": dep_msg}
    now = time.time()
    plan_id = "plan_%d_%s" % (int(now), uuid.uuid4().hex[:6])
    plan = {
        "plan_id": plan_id,
        "title": _clean_text(payload.get("title") or tpl.get("name") or "任务计划", 80),
        "goal": goal,
        "template_id": tpl.get("id") or "custom",
        "template_name": tpl.get("name") or "自定义",
        "status": "draft",
        "steps": steps,
        "current_step": 0,
        "requires_confirm": True,
        "pending_approval": None,
        "stop_requested": False,
        "run_generation": 0,
        "summary": "",
        "error": "",
        "created_at": now,
        "updated_at": now,
        "confirmed_at": 0.0,
        "completed_at": 0.0,
    }
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        if not isinstance(plans, dict):
            plans = {}
        plans[plan_id] = plan
        if len(plans) > MAX_PLANS:
            evict = sorted(plans.items(), key=lambda kv: float((kv[1] or {}).get("created_at") or 0))
            for k, v in evict:
                if len(plans) <= MAX_PLANS:
                    break
                if k != plan_id and (v or {}).get("status") not in ("running", "waiting_approval"):
                    plans.pop(k, None)
        _save_json(_plans_path(), plans)
    return {"ok": True, "plan": plan,
            "needs_plan": is_complex_request(goal),
            "suggested_template": tpl.get("id")}


def get_plan(plan_id: str) -> dict[str, Any]:
    with _LOCK:
        plans = _load_json(_plans_path(), {})
    rec = plans.get(str(plan_id or "").strip()) if isinstance(plans, dict) else None
    if not isinstance(rec, dict):
        return {"ok": False, "code": "PLAN_NOT_FOUND", "message": "计划不存在"}
    return {"ok": True, "plan": rec}


def list_plans(limit: int = 20) -> list[dict[str, Any]]:
    with _LOCK:
        plans = _load_json(_plans_path(), {})
    vals = [v for v in (plans.values() if isinstance(plans, dict) else []) if isinstance(v, dict)]
    vals.sort(key=lambda x: float(x.get("updated_at") or x.get("created_at") or 0), reverse=True)
    return vals[:max(1, min(100, int(limit)))]


def _update_plan(plan_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        if not isinstance(plans, dict) or plan_id not in plans:
            return None
        cur = plans[plan_id]
        cur.update(patch)
        cur["updated_at"] = time.time()
        plans[plan_id] = cur
        _save_json(_plans_path(), plans)
        return cur


def confirm_plan(payload: dict[str, Any], *, sync: bool = False) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    plan_id = str(payload.get("plan_id") or "").strip()
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        plan = plans.get(plan_id) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            return {"ok": False, "code": "PLAN_NOT_FOUND", "message": "计划不存在"}
        if plan.get("status") != "draft":
            return {"ok": False, "code": "INVALID_STATE",
                    "message": "只有草稿计划可以确认执行"}
        raw_steps = payload.get("steps")
        if raw_steps is not None:
            if isinstance(raw_steps, list) and len(raw_steps) > MAX_STEPS:
                return {"ok": False, "code": "TOO_MANY_STEPS", "message": "计划最多 4 步"}
            steps = _normalize_steps(raw_steps)
            if len(steps) < MIN_STEPS:
                return {"ok": False, "code": "TOO_FEW_STEPS", "message": "计划至少需要 2 步"}
            if len(steps) > MAX_STEPS:
                return {"ok": False, "code": "TOO_MANY_STEPS", "message": "计划最多 4 步"}
            for s in steps:
                if not s.get("instruction"):
                    return {"ok": False, "code": "EMPTY_STEP",
                            "message": "每个步骤都需要说明"}
            dep_ok, dep_code, dep_msg = _validate_dependencies(steps)
            if not dep_ok:
                return {"ok": False, "code": dep_code, "message": dep_msg}
            plan["steps"] = steps
        dep_ok, dep_code, dep_msg = _validate_dependencies(plan.get("steps") or [])
        if not dep_ok:
            return {"ok": False, "code": dep_code, "message": dep_msg}
        now = time.time()
        plan.update({
            "status": "running",
            "current_step": 0,
            "pending_approval": None,
            "stop_requested": False,
            "confirmed_at": now,
            "updated_at": now,
            "error": "",
            "run_generation": int(plan.get("run_generation") or 0) + 1,
        })
        plans[plan_id] = plan
        _save_json(_plans_path(), plans)
    if sync:
        _execute_plan(plan_id, wait_all=True)
    else:
        threading.Thread(target=_execute_plan, args=(plan_id,), daemon=True,
                         name="plan-%s" % plan_id).start()
    res = get_plan(plan_id)
    return {"ok": True, "plan_id": plan_id, "plan": res.get("plan")}


def _step_prompt(plan: dict, step: dict, idx: int, steps: list[dict],
                 deps_map: dict[str, list[str]] | None = None) -> str:
    goal = plan.get("goal") or ""
    parts = [
        "你正在执行一个多步任务计划的第 %d/%d 步。" % (idx + 1, len(steps)),
        "总目标：\n" + goal[:1600],
        "当前步骤：%s" % (step.get("title") or ""),
        "要求：\n%s" % (step.get("instruction") or ""),
    ]
    if step.get("acceptance"):
        parts.append("验收标准：%s" % step.get("acceptance"))
    deps_map = deps_map if deps_map is not None else _effective_deps(steps)
    dep_ids = deps_map.get(str(step.get("id") or ""), [])
    dep_steps = [p for p in steps if p.get("id") in dep_ids]
    if step.get("blind_review"):
        # 隔离盲审：只给验收标准 + 依赖步骤产出节选，不携带原始目标/隐私映射/历史决策
        prev = dep_steps[0] if dep_steps else (steps[idx - 1] if idx > 0 else {})
        artifact = str(prev.get("result_excerpt") or "")[:1500]
        return "\n\n".join([
            "你正在执行一个多步任务计划的独立审查步骤（隔离盲审）。",
            "仅根据下面的交接材料与验收标准审查，不要假设未提供的背景信息。",
            "待审查产出：\n" + (artifact or "（上一步无可用产出）"),
            "审查要求：\n" + (step.get("instruction") or ""),
            "验收标准：%s" % (step.get("acceptance") or "给出明确结论与问题清单"),
        ])
    prev_blocks = []
    # NF-01: 显式 DAG 时只带上依赖步骤的产出；根节点（无依赖）不注入无关历史
    source_steps = dep_steps if any(s.get("depends_on") for s in steps) else steps[max(0, idx - 2):idx]
    for p in source_steps:
        ex = str(p.get("result_excerpt") or "").strip()
        if ex:
            prev_blocks.append("【%s】\n%s" % (p.get("title") or p.get("id"), ex[:1200]))
    if prev_blocks:
        parts.append("上几步产出节选：\n" + "\n\n".join(prev_blocks))
    parts.append("请直接完成当前步骤并给出结果；不要继续执行后续步骤。")
    return "\n\n".join(parts)


def _dispatch_plan_step(prompt: str, agent: str = "", model: str = "") -> dict[str, Any]:
    """派发单个计划步骤（经 m2_api 标准闸门）并等待终态；测试可 patch 本函数。"""
    import m2_api
    payload: dict[str, Any] = {"text": prompt}
    if agent:
        payload["agent"] = agent
    else:
        try:
            import smart_scheduler as _ss
            r = _ss.pick_agent(prompt)
            if r.get("ok") and r.get("selected"):
                payload["agent"] = r["selected"]
        except Exception:
            pass
    if model:
        payload["model"] = model
    res = json.loads(m2_api.dispatch(payload))
    if not res.get("ok"):
        return {"ok": False, "task_id": res.get("task_id") or "",
                "status": "failed", "reply": "",
                "error": str(res.get("message") or "派发失败")[:200]}
    tid = str(res.get("task_id") or "")
    try:
        import orchestrator_chains as _oc
        final = _oc._wait_task_terminal(tid, timeout=STEP_WAIT_TIMEOUT_S, poll_s=0.5)
    except Exception:
        final = {}
    st = str(final.get("status") or "unknown")
    reply = str(final.get("last_reply") or "")
    err = final.get("error") if isinstance(final.get("error"), dict) else {}
    return {
        "ok": st == "done",
        "task_id": tid,
        "status": st,
        "reply": reply,
        "error": "" if st == "done" else str(err.get("hint") or err.get("label") or st)[:200],
    }


def _synthesize(plan: dict) -> dict[str, Any]:
    steps = plan.get("steps") or []
    lines = []
    for s in steps:
        lines.append("- %s：%s" % (s.get("title") or s.get("id"),
                                   "完成" if s.get("status") == "done" else (s.get("status") or "?")))
    last_ok = None
    for s in reversed(steps):
        if s.get("status") == "done" and str(s.get("result_excerpt") or "").strip():
            last_ok = s
            break
    return {
        "headline": "计划执行完成，等待你验收" if all(s.get("status") == "done" for s in steps)
        else "计划已停止或部分完成",
        "steps_done": sum(1 for s in steps if s.get("status") == "done"),
        "steps_total": len(steps),
        "text": "\n".join(lines),
        "final_excerpt": str((last_ok or {}).get("result_excerpt") or "")[:1600],
    }


def _apply_step_result(step: dict, res: dict) -> bool:
    ok = bool((res or {}).get("ok"))
    final_st = str((res or {}).get("status") or ("done" if ok else "failed"))
    step["task_id"] = str((res or {}).get("task_id") or step.get("task_id") or "")
    step["status"] = "done" if ok else "failed"
    step["result_excerpt"] = str((res or {}).get("reply") or "").strip()[:1200]
    step["error"] = "" if ok else str((res or {}).get("error") or "步骤执行失败")[:200]
    step["evidence"] = {
        "task_status": final_st,
        "ok": ok,
        "reply_chars": len(str((res or {}).get("reply") or "")),
    }
    step["finished_at"] = time.time()
    return ok


def _plan_step_worker(step_id: str, prompt: str, agent: str, model: str,
                      out: "queue.Queue") -> None:
    try:
        res = _dispatch_plan_step(prompt, agent=agent, model=model)
    except Exception as e:
        res = {"ok": False, "status": "failed", "task_id": "", "reply": "",
               "error": str(e)[:200]}
    out.put((step_id, res))


def _sync_current_step(plan: dict) -> None:
    steps = plan.get("steps") or []
    for i, s in enumerate(steps):
        if s.get("status") != "done":
            plan["current_step"] = i
            return
    plan["current_step"] = len(steps)


def _execute_plan(plan_id: str, wait_all: bool = False) -> None:
    """有界并行 DAG-lite 调度器：同一时刻最多 MAX_PARALLEL_STEPS 步在跑。

    唯一 writer 是调度器线程（_LOCK 内读写 plans.json）；worker 只派发并回传结果。
    失败即停并把同批仍在跑的步骤标 stopped；run_generation 防止旧 worker 回写。
    """
    while True:
        with _LOCK:
            plans = _load_json(_plans_path(), {})
            plan = plans.get(plan_id) if isinstance(plans, dict) else None
            if not isinstance(plan, dict):
                return
            if plan.get("status") != "running" or plan.get("stop_requested"):
                return
            gen = int(plan.get("run_generation") or 0)
            steps = plan.get("steps") or []
            deps_map = _effective_deps(steps)
            by_id = {s.get("id"): s for s in steps}
            # 审批门：任一完成但未批准的 approval_after 步骤，停在 waiting_approval
            for s in steps:
                if (s.get("status") == "done" and s.get("approval_after")
                        and not s.get("approved")):
                    plan["status"] = "waiting_approval"
                    plan["pending_approval"] = {
                        "step_id": s.get("id"), "title": s.get("title") or "",
                        "question": "步骤「%s」已完成，是否继续下一步？" % (
                            s.get("title") or s.get("id")),
                    }
                    plan["updated_at"] = time.time()
                    plans[plan_id] = plan
                    _save_json(_plans_path(), plans)
                    return
            pending = [s for s in steps if s.get("status") == "pending"]
            running = [s for s in steps if s.get("status") == "running"]
            if not pending and not running:
                if steps and all(s.get("status") == "done" for s in steps):
                    plan["status"] = "waiting_human"
                    plan["summary"] = _synthesize(plan)
                    plan["completed_at"] = time.time()
                else:
                    plan["status"] = "failed"
                    plan["error"] = plan.get("error") or "计划没有可完成的步骤"
                    plan["summary"] = _synthesize(plan)
                plan["updated_at"] = time.time()
                plans[plan_id] = plan
                _save_json(_plans_path(), plans)
                return
            if running:
                # 正常单调度器不会进入；若外部重入则退出，避免同一计划双跑
                return

            def _ready(s: dict) -> bool:
                if s.get("status") != "pending":
                    return False
                for d in deps_map.get(s.get("id"), []):
                    dep = by_id.get(d)
                    if not dep or dep.get("status") != "done":
                        return False
                    if dep.get("approval_after") and not dep.get("approved"):
                        return False
                return True

            ready = [s for s in steps if _ready(s)]
            if not ready:
                plan["status"] = "failed"
                plan["error"] = "步骤依赖无法满足，计划停止：请检查失败或缺失的前置步骤"
                plan["summary"] = _synthesize(plan)
                plan["updated_at"] = time.time()
                plans[plan_id] = plan
                _save_json(_plans_path(), plans)
                return
            launch = ready[:MAX_PARALLEL_STEPS]
            launched = []
            for s in launch:
                idx = next(i for i, x in enumerate(steps)
                           if x.get("id") == s.get("id"))
                s["status"] = "running"
                s["started_at"] = time.time()
                s.pop("finished_at", None)
                s["error"] = ""
                prompt = _step_prompt(plan, s, idx, steps, deps_map)
                launched.append({
                    "id": s.get("id"), "prompt": prompt,
                    "agent": str(s.get("agent") or ""),
                    "model": str(s.get("model") or ""),
                })
            plan["steps"] = steps
            _sync_current_step(plan)
            plan["updated_at"] = time.time()
            plans[plan_id] = plan
            _save_json(_plans_path(), plans)

        out: "queue.Queue" = queue.Queue()
        threads = []
        for info in launched:
            th = threading.Thread(
                target=_plan_step_worker,
                args=(info["id"], info["prompt"], info["agent"], info["model"], out),
                daemon=True, name="plan-step-%s-%s" % (plan_id, info["id"]))
            th.start()
            threads.append(th)
        issues_done = 0
        failed = False
        aborted = False
        while issues_done < len(launched):
            try:
                step_id, res = out.get(timeout=STEP_WAIT_TIMEOUT_S + 60.0)
            except queue.Empty:
                aborted = True
                break
            issues_done += 1
            with _LOCK:
                plans = _load_json(_plans_path(), {})
                plan = plans.get(plan_id) if isinstance(plans, dict) else None
                if (not isinstance(plan, dict) or plan.get("status") != "running"
                        or plan.get("stop_requested")
                        or int(plan.get("run_generation") or 0) != gen):
                    aborted = True
                else:
                    steps = plan.get("steps") or []
                    step = next((s for s in steps if s.get("id") == step_id), None)
                    if not step:
                        aborted = True
                    else:
                        ok = _apply_step_result(step, res)
                        plan["steps"] = steps
                        plan["updated_at"] = time.time()
                        if not ok:
                            failed = True
                            for s in steps:
                                if s is not step and s.get("status") == "running":
                                    s["status"] = "stopped"
                            plan["error"] = "步骤「%s」失败：%s" % (
                                step.get("title") or step.get("id"),
                                step.get("error") or "")
                            plan["status"] = "failed"
                            plan["summary"] = _synthesize(plan)
                            # 让仍在飞的同批 worker 结果失效
                            plan["run_generation"] = int(plan.get("run_generation") or 0) + 1
                        else:
                            _sync_current_step(plan)
                        plans[plan_id] = plan
                        _save_json(_plans_path(), plans)
            if aborted or failed:
                break
        if wait_all:
            for th in threads:
                th.join(timeout=30.0)
        if aborted or failed:
            return


def approve_plan(payload: dict[str, Any], *, sync: bool = False) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    plan_id = str(payload.get("plan_id") or "").strip()
    action = str(payload.get("action") or "approve").strip().lower()
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        plan = plans.get(plan_id) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            return {"ok": False, "code": "PLAN_NOT_FOUND", "message": "计划不存在"}
        if plan.get("status") != "waiting_approval":
            return {"ok": False, "code": "INVALID_STATE",
                    "message": "当前没有等待确认的步骤"}
        if action in ("reject", "stop", "cancel"):
            plan["status"] = "stopped"
            plan["stop_requested"] = True
            plan["pending_approval"] = None
            plan["run_generation"] = int(plan.get("run_generation") or 0) + 1
            plan["updated_at"] = time.time()
            plans[plan_id] = plan
            _save_json(_plans_path(), plans)
            return {"ok": True, "plan_id": plan_id, "plan": plan}
        if action != "approve":
            return {"ok": False, "code": "INVALID_ACTION", "message": "action 仅支持 approve/stop"}
        step_id = str((plan.get("pending_approval") or {}).get("step_id") or "")
        for s in plan.get("steps") or []:
            if s.get("id") == step_id:
                s["approved"] = True
        plan["status"] = "running"
        plan["pending_approval"] = None
        plan["run_generation"] = int(plan.get("run_generation") or 0) + 1
        plan["updated_at"] = time.time()
        plans[plan_id] = plan
        _save_json(_plans_path(), plans)
    if sync:
        _execute_plan(plan_id, wait_all=True)
    else:
        threading.Thread(target=_execute_plan, args=(plan_id,), daemon=True,
                         name="plan-%s" % plan_id).start()
    res = get_plan(plan_id)
    return {"ok": True, "plan_id": plan_id, "plan": res.get("plan")}


def stop_plan(plan_id: str) -> dict[str, Any]:
    plan_id = str(plan_id or "").strip()
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        plan = plans.get(plan_id) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            return {"ok": False, "code": "PLAN_NOT_FOUND", "message": "计划不存在"}
        if plan.get("status") in ("done", "cancelled", "stopped", "failed"):
            return {"ok": True, "plan": plan}
        for s in plan.get("steps") or []:
            if s.get("status") == "running":
                s["status"] = "stopped"
        plan["status"] = "stopped"
        plan["stop_requested"] = True
        plan["pending_approval"] = None
        plan["run_generation"] = int(plan.get("run_generation") or 0) + 1
        plan["summary"] = _synthesize(plan)
        plan["updated_at"] = time.time()
        plans[plan_id] = plan
        _save_json(_plans_path(), plans)
        return {"ok": True, "plan": plan}


def accept_plan(plan_id: str) -> dict[str, Any]:
    plan_id = str(plan_id or "").strip()
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        plan = plans.get(plan_id) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            return {"ok": False, "code": "PLAN_NOT_FOUND", "message": "计划不存在"}
        if plan.get("status") != "waiting_human":
            return {"ok": False, "code": "INVALID_STATE",
                    "message": "只有等待验收的计划可以接受"}
        plan["status"] = "done"
        plan["accepted_at"] = time.time()
        plan["updated_at"] = time.time()
        plans[plan_id] = plan
        _save_json(_plans_path(), plans)
        return {"ok": True, "plan": plan}


def retry_step(payload: dict[str, Any], *, sync: bool = False) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    plan_id = str(payload.get("plan_id") or "").strip()
    step_id = str(payload.get("step_id") or "").strip()
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        plan = plans.get(plan_id) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            return {"ok": False, "code": "PLAN_NOT_FOUND", "message": "计划不存在"}
        if plan.get("status") in ("running", "waiting_approval", "draft"):
            return {"ok": False, "code": "INVALID_STATE",
                    "message": "计划正在执行或待确认，不能重跑单步"}
        steps = plan.get("steps") or []
        idx = next((i for i, s in enumerate(steps) if s.get("id") == step_id), -1)
        if idx < 0:
            return {"ok": False, "code": "STEP_NOT_FOUND", "message": "步骤不存在"}
        new_agent = str(payload.get("agent") or "").strip().lower()[:40]
        if new_agent and re.fullmatch(r"[a-z0-9][a-z0-9_\-]{0,39}", new_agent):
            steps[idx]["agent"] = new_agent
        # NF-01: 重跑目标 + 传递依赖它的下游步骤 + 失败/停止时被中断的步骤；
        # 不相关且已完成的兄弟步骤保留结果，避免并行计划整体重跑。
        deps_map = _effective_deps(steps)
        rev: dict[str, list[str]] = {str(s.get("id") or ""): [] for s in steps}
        for sid, ds in deps_map.items():
            for d in ds:
                if d in rev:
                    rev[d].append(sid)
        reset_ids = {step_id}
        todo = [step_id]
        while todo:
            cur = todo.pop()
            for nxt in rev.get(cur, []):
                if nxt not in reset_ids:
                    reset_ids.add(nxt)
                    todo.append(nxt)
        for s in steps:
            if str(s.get("status") or "") == "stopped":
                reset_ids.add(str(s.get("id") or ""))
        min_idx = len(steps)
        for j, s in enumerate(steps):
            if str(s.get("id") or "") not in reset_ids:
                continue
            min_idx = min(min_idx, j)
            s["status"] = "pending"
            s["task_id"] = ""
            s["result_excerpt"] = ""
            s["error"] = ""
            s["evidence"] = {}
            s.pop("started_at", None)
            s.pop("finished_at", None)
            s.pop("approved", None)
        plan["steps"] = steps
        plan["current_step"] = min_idx if min_idx < len(steps) else idx
        plan["status"] = "running"
        plan["stop_requested"] = False
        plan["pending_approval"] = None
        plan["error"] = ""
        plan["run_generation"] = int(plan.get("run_generation") or 0) + 1
        plan["updated_at"] = time.time()
        plans[plan_id] = plan
        _save_json(_plans_path(), plans)
    if sync:
        _execute_plan(plan_id, wait_all=True)
    else:
        threading.Thread(target=_execute_plan, args=(plan_id,), daemon=True,
                         name="plan-%s" % plan_id).start()
    res = get_plan(plan_id)
    return {"ok": True, "plan_id": plan_id, "plan": res.get("plan")}


def save_template(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    name = _clean_text(payload.get("name"), 60)
    if not name:
        return {"ok": False, "code": "INVALID_NAME", "message": "模板名称不能为空"}
    raw_steps = payload.get("steps")
    if isinstance(raw_steps, list) and len(raw_steps) > MAX_STEPS:
        return {"ok": False, "code": "INVALID_STEPS", "message": "模板最多 4 个步骤"}
    steps = _normalize_steps(raw_steps)
    if len(steps) < MIN_STEPS or len(steps) > MAX_STEPS:
        return {"ok": False, "code": "INVALID_STEPS", "message": "模板需要 2–4 个步骤"}
    for s in steps:
        s.pop("status", None)
        s.pop("task_id", None)
        s.pop("result_excerpt", None)
        s.pop("error", None)
        s.pop("evidence", None)
    dep_ok, dep_code, dep_msg = _validate_dependencies(steps)
    if not dep_ok:
        return {"ok": False, "code": dep_code, "message": dep_msg}
    tid = "custom_" + uuid.uuid4().hex[:8]
    rec = {"id": tid, "name": name, "description": _clean_text(payload.get("description"), 240),
           "steps": steps, "builtin": False, "created_at": time.time()}
    with _LOCK:
        data = _load_json(_templates_path(), {})
        if not isinstance(data, dict):
            data = {}
        if len(data) >= MAX_CUSTOM_TEMPLATES:
            return {"ok": False, "code": "LIMIT_EXCEEDED",
                    "message": "最多保存 %d 个自定义计划模板" % MAX_CUSTOM_TEMPLATES}
        data[tid] = rec
        _save_json(_templates_path(), data)
    return {"ok": True, "template": rec}


def delete_template(template_id: str) -> dict[str, Any]:
    tid = str(template_id or "").strip()
    if tid in BUILTIN_TEMPLATES:
        return {"ok": False, "code": "IMMUTABLE_PRESET", "message": "内置模板不可删除"}
    with _LOCK:
        data = _load_json(_templates_path(), {})
        if not isinstance(data, dict) or tid not in data:
            return {"ok": False, "code": "NOT_FOUND", "message": "模板不存在"}
        data.pop(tid, None)
        _save_json(_templates_path(), data)
    return {"ok": True, "deleted": tid}


def dashboard() -> dict[str, Any]:
    return {"ok": True, "templates": list_templates(),
            "plans": list_plans(20), "limits": {
                "min_steps": MIN_STEPS, "max_steps": MAX_STEPS,
                "max_parallel_steps": MAX_PARALLEL_STEPS}}


def reassign_step(plan_id: str, step_id: str, agent: str, note: str = "") -> dict:
    """仅更换目标步骤的执行体（静态配置），不启动执行、不改依赖或 retry_step 语义。"""
    pid = str(plan_id or "").strip()
    sid = str(step_id or "").strip()
    new_agent = str(agent or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", new_agent):
        raise ValueError("执行体名称非法：仅允许字母数字._-，且不超过 40 字符")
    with _LOCK:
        plans = _load_json(_plans_path(), {})
        plan = plans.get(pid) if isinstance(plans, dict) else None
        if not isinstance(plan, dict):
            raise ValueError("计划不存在")
        steps = plan.get("steps") or []
        step = next((s for s in steps if isinstance(s, dict) and s.get("id") == sid), None)
        if step is None:
            raise ValueError("步骤不存在")
        cur_status = str(step.get("status") or "")
        plan_status = str(plan.get("status") or "")
        if cur_status == "running":
            raise ValueError("步骤正在执行中，不能更换执行体")
        if (plan_status not in ("draft", "waiting_approval", "waiting_human", "failed")
                or cur_status not in ("pending", "failed", "stopped", "skipped")):
            raise ValueError("当前计划或步骤状态不允许更换执行体")
        step["agent"] = new_agent
        clean_note = str(note or "").strip()
        if clean_note:
            old_note = str(step.get("note") or "").strip()
            step["note"] = (old_note + "\n" + clean_note if old_note else clean_note)[:200]
        if cur_status in ("failed", "stopped"):
            step["status"] = "pending"
            step["error"] = ""
        plan["updated_at"] = time.time()
        plans[pid] = plan
        _save_json(_plans_path(), plans)
        summary = {
            "id": step.get("id"),
            "title": step.get("title") or "",
            "agent": step.get("agent") or "",
            "status": step.get("status") or "",
            "note": step.get("note") or "",
            "error": step.get("error") or "",
            "depends_on": list(step.get("depends_on") or []),
        }
        return {"ok": True, "plan_id": pid, "step_id": sid,
                "agent": new_agent, "step": summary}
