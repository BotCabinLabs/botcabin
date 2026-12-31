# -*- coding: utf-8 -*-
"""orchestrator_chains.py —— 结构化交接单与有界异构编排流水线（2026-12-26，P0-4）。

设计原则（吸取 Orca 护栏教训，实用、有界、绝不死循环）：
  1. 结构化交接单（Handoff Brief）：把上一执行体的产出压缩成标准工程交接单
     （目标 / 已完成 / 关键决策 / 未决问题 / 变更文件 / 下一步指令），替代杂乱聊天粘贴；
  2. 有界两阶段异构编排（严格最多 2 步，绝不自治死循环、绝不静默外部副作用）：
     - implement_and_review：主执行体实现（可选独立 Git Worktree）→ 异构执行体代码审查并输出结构化结论；
     - dual_isolated_compare：双异构执行体并行实现（各自独立 Git Worktree）→ 汇总双方案与 Diff 供人工择优；
     - draft_and_verify：主执行体起草 → 异构执行体事实/逻辑核查清单；
  3. 全程走标准派发入口（受隐私防火墙、入口安全闸、429 熔断、预算控制保护），
     完成后停在 `waiting_human` 交用户一键采纳/跟进/重做。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
_LOCK = threading.Lock()
_MAX_CUSTOM_PIPELINES = 30
_MAX_RUNS = 100
MAX_CONCURRENT_RUNS = 4
_STEP_WAIT_TIMEOUT_S = 660.0

PRESET_PIPELINES: dict[str, dict[str, Any]] = {
    "implement_and_review": {
        "id": "implement_and_review",
        "name": "主写 + 异构代码审查",
        "description": "执行体 A 实现方案（支持独立 Git Worktree 隔离），随后由不同执行体 B 做独立审查并输出 APPROVE/REVISE 结论，最后交人工拍板。",
        "steps": [
            {"role": "implement", "label": "主实现"},
            {"role": "review", "label": "异构审查", "heterogeneous": True},
        ],
        "builtin": True,
    },
    "dual_isolated_compare": {
        "id": "dual_isolated_compare",
        "name": "双执行体并行对比",
        "description": "同时派发给两个不同执行体（代码仓自动分配各自独立 Git Worktree 防互踩），汇总两份回复与 Diff 供你择优。",
        "steps": [
            {"role": "candidate_a", "label": "方案 A", "parallel": True},
            {"role": "candidate_b", "label": "方案 B", "parallel": True, "heterogeneous": True},
        ],
        "builtin": True,
    },
    "draft_and_verify": {
        "id": "draft_and_verify",
        "name": "起草 + 异构事实核查",
        "description": "执行体 A 起草文档/方案，执行体 B 独立做事实、边界与逻辑漏洞核查并输出核查清单。",
        "steps": [
            {"role": "draft", "label": "初稿起草"},
            {"role": "verify", "label": "异构核查", "heterogeneous": True},
        ],
        "builtin": True,
    },
}


def _data_dir() -> Path:
    try:
        import task_queue
        return Path(task_queue.DATA_DIR)
    except Exception:
        return DATA_DIR


def _custom_path() -> Path:
    return _data_dir() / "pipelines.json"


def _runs_path() -> Path:
    return _data_dir() / "pipeline_runs.json"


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


def build_handoff_brief(brief: dict[str, Any] | None, *,
                        fallback_text: str = "",
                        next_instruction: str = "") -> str:
    """生成结构化工程交接单（避免直接拼接冗长原始对话）。"""
    b = brief if isinstance(brief, dict) else {}
    goal = str(b.get("goal") or "").strip()
    done = str(b.get("done_summary") or b.get("summary") or "").strip() or str(fallback_text or "").strip()[:1200]
    decisions = b.get("key_decisions") or []
    open_issues = b.get("open_issues") or []
    changed_files = b.get("changed_files") or []
    next_step = str(next_instruction or b.get("next_instruction") or "").strip()

    lines = ["## 任务交接单（Handoff Brief）"]
    if goal:
        lines.append(f"- **总目标**：{goal}")
    if done:
        lines.append(f"- **上一执行体已完成**：\n{done[:1800]}")
    if isinstance(decisions, list) and decisions:
        lines.append("- **关键决策与约束**：")
        for item in decisions[:8]:
            s = str(item or "").strip()
            if s:
                lines.append(f"  - {s[:200]}")
    if isinstance(open_issues, list) and open_issues:
        lines.append("- **未决问题 / 审查重点**：")
        for item in open_issues[:8]:
            s = str(item or "").strip()
            if s:
                lines.append(f"  - {s[:200]}")
    if isinstance(changed_files, list) and changed_files:
        files = [str(x).strip()[:160] for x in changed_files[:20] if str(x).strip()]
        if files:
            lines.append("- **涉及文件**：" + "、".join(files))
    if next_step:
        lines.append(f"- **请你继续完成**：\n{next_step}")
    return "\n".join(lines).strip()


def parse_review_verdict(reply_text: str) -> dict[str, Any]:
    """从异构审查回复中解析结构化结论（APPROVE / REVISE / COMMENT）与要点。"""
    txt = str(reply_text or "").strip()
    up = txt.upper()
    verdict = "COMMENT"
    if re.search(r"\bREVISE\b|需修改|建议修改|打回|不通过|CHANGES_REQUESTED", up):
        verdict = "REVISE"
    elif re.search(r"\bAPPROVE[D]?\b|审查通过|通过审查|无阻塞问题|LGTM", up):
        verdict = "APPROVE"

    findings: list[str] = []
    for line in txt.splitlines():
        s = line.strip()
        if re.match(r"^(?:[-*•]|\d+[.、)])\s+", s):
            cleaned = re.sub(r"^(?:[-*•]|\d+[.、)])\s+", "", s).strip()
            if cleaned and len(findings) < 8:
                findings.append(cleaned[:200])
    summary = txt.splitlines()[0][:200] if txt else "审查未返回正文"
    return {
        "verdict": verdict,
        "summary": summary,
        "findings": findings,
    }


def list_pipelines() -> list[dict[str, Any]]:
    custom = _load_json(_custom_path(), {})
    out = list(PRESET_PIPELINES.values())
    if isinstance(custom, dict):
        for v in custom.values():
            if isinstance(v, dict) and v.get("id"):
                out.append(v)
    return out


def save_pipeline(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    name = str(payload.get("name") or "").strip()[:60]
    if not name:
        return {"ok": False, "code": "INVALID_NAME", "message": "流水线名称不能为空"}
    base_preset = str(payload.get("preset_id") or "implement_and_review").strip()
    if base_preset not in PRESET_PIPELINES:
        base_preset = "implement_and_review"
    raw_pid = str(payload.get("id") or "").strip().lower()
    if raw_pid and not re.match(r"^[a-z0-9][a-z0-9_-]{1,48}$", raw_pid):
        return {"ok": False, "code": "INVALID_ID", "message": "流水线 ID 只能包含小写字母、数字、下划线和连字符"}
    pid = raw_pid or f"custom_{uuid.uuid4().hex[:8]}"
    if pid in PRESET_PIPELINES:
        return {"ok": False, "code": "IMMUTABLE_PRESET", "message": "内置流水线不可覆盖，请保存为新模板"}
    primary = str(payload.get("primary_agent") or "").strip().lower()
    secondary = str(payload.get("secondary_agent") or "").strip().lower()
    rec = {
        "id": pid,
        "name": name,
        "description": str(payload.get("description") or "").strip()[:240],
        "preset_id": base_preset,
        "primary_agent": primary,
        "secondary_agent": secondary,
        "isolation": str(payload.get("isolation") or "worktree").strip(),
        "steps": PRESET_PIPELINES[base_preset]["steps"],
        "builtin": False,
        "updated_at": time.time(),
    }
    with _LOCK:
        data = _load_json(_custom_path(), {})
        if not isinstance(data, dict):
            data = {}
        if pid not in data and len(data) >= _MAX_CUSTOM_PIPELINES:
            return {"ok": False, "code": "LIMIT_EXCEEDED", "message": f"最多保存 {_MAX_CUSTOM_PIPELINES} 条自定义流水线"}
        data[pid] = rec
        _save_json(_custom_path(), data)
    return {"ok": True, "pipeline": rec}


def delete_pipeline(pid: str) -> dict[str, Any]:
    pid = str(pid or "").strip()
    if pid in PRESET_PIPELINES:
        return {"ok": False, "code": "IMMUTABLE_PRESET", "message": "内置流水线不可删除"}
    with _LOCK:
        data = _load_json(_custom_path(), {})
        if not isinstance(data, dict) or pid not in data:
            return {"ok": False, "code": "NOT_FOUND", "message": "流水线不存在"}
        data.pop(pid, None)
        _save_json(_custom_path(), data)
    return {"ok": True, "deleted": pid}


def _run_summary(steps: list[dict[str, Any]], status: str) -> dict[str, Any]:
    """有界流水线结果摘要（不改原始步骤/正文，仅给人工拍板提供可读汇总）。"""
    lines = []
    for s in steps or []:
        st = "完成" if s.get("ok") else ("超时" if s.get("timeout_pending") else "失败")
        lines.append("- %s（%s）：%s" % (s.get("label") or s.get("role") or "步骤",
                                       s.get("agent") or "?", st))
    last = next((s for s in reversed(steps or [])
                 if s.get("ok") and str(s.get("reply") or "").strip()), {})
    done = sum(1 for s in (steps or []) if s.get("ok"))
    return {
        "headline": "流水线完成，等待你拍板" if status == "waiting_human"
        else ("流水线部分完成/需接力" if status == "timeout_pending" else "流水线失败"),
        "steps_total": len(steps or []),
        "steps_done": done,
        "text": "\n".join(lines),
        "final_excerpt": str(last.get("reply") or "").strip()[:1200],
    }


def _update_run(run_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        runs = _load_json(_runs_path(), {})
        if not isinstance(runs, dict):
            runs = {}
        cur = runs.get(run_id) or {"run_id": run_id}
        cur.update(patch)
        cur["updated_at"] = time.time()
        runs[run_id] = cur
        # 保留最近 _MAX_RUNS 条（绝不裁剪正在运行中的记录）
        if len(runs) > _MAX_RUNS:
            evictable = sorted(
                ((k, v) for k, v in runs.items()
                 if k != run_id and isinstance(v, dict) and v.get("status") != "running"),
                key=lambda kv: float(kv[1].get("created_at") or 0),
            )
            for k, _ in evictable[:len(runs) - _MAX_RUNS]:
                runs.pop(k, None)
        _save_json(_runs_path(), runs)
        return cur


def get_run(run_id: str) -> dict[str, Any]:
    with _LOCK:
        runs = _load_json(_runs_path(), {})
    rec = runs.get(str(run_id or "").strip()) if isinstance(runs, dict) else None
    if not rec:
        return {"ok": False, "code": "RUN_NOT_FOUND", "message": "流水线运行记录不存在"}
    return {"ok": True, "run": rec}


def list_runs(limit: int = 20) -> list[dict[str, Any]]:
    with _LOCK:
        runs = _load_json(_runs_path(), {})
    vals = list(runs.values()) if isinstance(runs, dict) else []
    vals.sort(key=lambda x: float((x or {}).get("created_at") or 0), reverse=True)
    return vals[:max(1, min(100, int(limit)))]


def _choose_pair(primary_agent: str, secondary_agent: str, text: str) -> tuple[str, str]:
    import smart_scheduler as _ss
    a = str(primary_agent or "").strip().lower()
    b = str(secondary_agent or "").strip().lower()
    if not a:
        r1 = _ss.pick_agent(text)
        if not r1.get("ok") or not r1.get("selected"):
            raise RuntimeError("没有可用的主执行体")
        a = r1["selected"]
    if not b or b == a:
        r2 = _ss.pick_agent(text, exclude_agents=[a])
        if r2.get("ok") and r2.get("selected"):
            b = r2["selected"]
        else:
            # 退化：如果本机只有一个可用执行体，允许显式标注同执行体二次独立审查
            b = a
    return a, b


def _wait_task_terminal(task_id: str, timeout: float = _STEP_WAIT_TIMEOUT_S,
                        poll_s: float = 0.25) -> dict[str, Any]:
    import task_state as ts
    deadline = time.monotonic() + max(5.0, float(timeout))
    while time.monotonic() < deadline:
        t = ts.get_task(task_id) or {}
        st = str(t.get("status") or "")
        if st in ("done", "failed", "cancelled", "uncertain", "paused"):
            return t
        time.sleep(poll_s)
    cur = ts.get_task(task_id) or {}
    if not cur:
        return {"status": "timeout"}
    if str(cur.get("status") or "") not in ("done", "failed", "cancelled", "uncertain", "paused"):
        cur = dict(cur)
        cur["status"] = "timeout_pending"
    return cur


def _dispatch_step(text: str, *, agent: str, model: str = "",
                   repo_path: str = "", isolation: str = "") -> dict[str, Any]:
    import m2_api
    payload: dict[str, Any] = {
        "text": text,
        "agent": agent,
    }
    if model:
        payload["model"] = model
    if repo_path and isolation == "worktree":
        payload["repo_path"] = repo_path
        payload["isolation"] = "worktree"
    res = json.loads(m2_api.dispatch(payload))
    if not res.get("ok"):
        return {"ok": False, "error": res.get("message") or "派发失败", "task_id": res.get("task_id") or ""}
    tid = str(res.get("task_id") or "")
    final = _wait_task_terminal(tid)
    st = str(final.get("status") or "unknown")
    return {
        "ok": st == "done",
        "timeout_pending": st == "timeout_pending",
        "task_id": tid,
        "status": st,
        "reply": str(final.get("last_reply") or ""),
        "error": str((final.get("error") or {}).get("hint") or ""),
        "worktree": final.get("worktree") or None,
    }


def start_run(payload: dict[str, Any], *, sync: bool = False) -> dict[str, Any]:
    """启动有界两阶段编排流水线（默认后台执行，sync=True 供单测确定性验证）。"""
    if not isinstance(payload, dict):
        return {"ok": False, "code": "INVALID_PAYLOAD", "message": "参数必须是对象"}
    if payload.get("confirm_context") is False:
        return {"ok": False, "code": "NEED_CONFIRM",
                "message": "多执行体流水线会把上下文交给第二个执行体，请先确认 (confirm_context=true)"}
    text = str(payload.get("text") or "").strip()
    if not text:
        return {"ok": False, "code": "EMPTY_TEXT", "message": "任务内容不能为空"}
    with _LOCK:
        _cur_runs = _load_json(_runs_path(), {})
        _inflight = sum(
            1 for v in (_cur_runs.values() if isinstance(_cur_runs, dict) else ())
            if isinstance(v, dict) and v.get("status") == "running"
        )
        if _inflight >= MAX_CONCURRENT_RUNS:
            return {"ok": False, "code": "PIPELINE_BUSY",
                    "message": f"当前已有 {_inflight} 条编排流水线正在运行（上限 {MAX_CONCURRENT_RUNS}），请稍后再启动"}
    pid = str(payload.get("preset_id") or payload.get("pipeline_id") or "implement_and_review").strip()
    all_p = {p["id"]: p for p in list_pipelines()}
    spec = all_p.get(pid)
    if not spec:
        return {"ok": False, "code": "PIPELINE_NOT_FOUND", "message": f"未知流水线: {pid}"}

    preset_kind = spec.get("preset_id") or spec["id"]
    if preset_kind not in PRESET_PIPELINES:
        preset_kind = "implement_and_review"

    try:
        agent_a, agent_b = _choose_pair(
            str(payload.get("primary_agent") or spec.get("primary_agent") or ""),
            str(payload.get("reviewer_agent") or payload.get("secondary_agent") or spec.get("secondary_agent") or ""),
            text,
        )
    except Exception as e:
        return {"ok": False, "code": "NO_AGENT", "message": str(e)[:160]}

    repo_path = str(payload.get("repo_path") or "").strip()
    isolation = str(payload.get("isolation") or spec.get("isolation") or ("worktree" if repo_path else "")).strip()
    run_id = f"pipe_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    run_rec = {
        "run_id": run_id,
        "pipeline_id": pid,
        "preset_kind": preset_kind,
        "pipeline_name": spec.get("name") or pid,
        "status": "running",
        "primary_agent": agent_a,
        "secondary_agent": agent_b,
        "repo_path": repo_path,
        "isolation": isolation,
        "steps": [],
        "verdict": None,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    _update_run(run_id, run_rec)

    def _execute():
        try:
            if preset_kind == "dual_isolated_compare":
                out_holder: dict[str, Any] = {}

                def _run_one(slot: str, ag: str):
                    out_holder[slot] = _dispatch_step(
                        text, agent=ag, repo_path=repo_path, isolation=isolation
                    )

                t1 = threading.Thread(target=_run_one, args=("a", agent_a), daemon=True)
                t2 = threading.Thread(target=_run_one, args=("b", agent_b), daemon=True)
                t1.start()
                t2.start()
                t1.join(timeout=_STEP_WAIT_TIMEOUT_S + 60.0)
                t2.join(timeout=_STEP_WAIT_TIMEOUT_S + 60.0)
                ra = out_holder.get("a") or {"ok": False, "timeout_pending": t1.is_alive(), "error": "方案 A 仍在执行"}
                rb = out_holder.get("b") or {"ok": False, "timeout_pending": t2.is_alive(), "error": "方案 B 仍在执行"}
                steps = [
                    {"role": "candidate_a", "label": f"方案 A ({agent_a})", "agent": agent_a, **ra},
                    {"role": "candidate_b", "label": f"方案 B ({agent_b})", "agent": agent_b, **rb},
                ]
                pending_any = bool(ra.get("timeout_pending") or rb.get("timeout_pending"))
                ok_any = bool(ra.get("ok") or rb.get("ok"))
                final_st = "timeout_pending" if pending_any else ("waiting_human" if ok_any else "failed")
                _update_run(run_id, {
                    "status": final_st,
                    "steps": steps,
                    "verdict": {"mode": "compare", "ready_for_choice": ok_any and not pending_any},
                    "summary": _run_summary(steps, final_st),
                })
                return

            # 两阶段串行：Step 1 主执行 → Step 2 异构审查/核查（严格有界，绝不循环）
            s1 = _dispatch_step(text, agent=agent_a, repo_path=repo_path, isolation=isolation)
            steps = [{"role": "step1", "label": "主执行", "agent": agent_a, **s1}]
            if s1.get("timeout_pending"):
                _update_run(run_id, {"status": "timeout_pending", "steps": steps,
                                     "summary": _run_summary(steps, "timeout_pending")})
                return
            if not s1.get("ok"):
                _update_run(run_id, {"status": "failed", "steps": steps,
                                     "summary": _run_summary(steps, "failed")})
                return

            # 若启用了 worktree，附带只读 diff 摘要给审查者
            diff_note = ""
            if s1.get("task_id") and isolation == "worktree":
                try:
                    import worktree_manager as _wm
                    insp = _wm.inspect_worktree(s1["task_id"])
                    if insp.get("ok") and insp.get("dirty"):
                        diff_note = f"\n\n### 工作树变更摘要\n```\n{insp.get('diff_stat') or ''}\n```\n变更文件：{', '.join(insp.get('changed_files') or [])}"
                except Exception:
                    pass

            brief = build_handoff_brief(
                {
                    "goal": text[:600],
                    "done_summary": s1.get("reply", "")[:1600],
                    "open_issues": ["请核查逻辑漏洞、边界条件、安全风险与遗漏测试"],
                },
                next_instruction=(
                    "请以独立审查者身份审阅以上产出，首行明确给出 `VERDICT: APPROVE` 或 `VERDICT: REVISE`，"
                    "随后列出具体问题与可执行修改建议。" + diff_note
                ),
            )
            s2 = _dispatch_step(brief, agent=agent_b)
            verdict = parse_review_verdict(s2.get("reply") or "") if s2.get("ok") else None
            steps.append({"role": "step2", "label": "异构审查", "agent": agent_b,
                          "verdict": verdict, **s2})
            if verdict and verdict.get("verdict") in ("APPROVE", "REVISE"):
                try:
                    import smart_scheduler as _ss
                    _ss.record_quality_signal(
                        agent_a,
                        outcome=verdict["verdict"].lower(),
                        source="review",
                    )
                except Exception:
                    pass
            final_st = "timeout_pending" if s2.get("timeout_pending") else "waiting_human"
            _update_run(run_id, {
                "status": final_st,
                "steps": steps,
                "verdict": verdict,
                "summary": _run_summary(steps, final_st),
            })
        except Exception as e:
            _update_run(run_id, {"status": "failed", "error": str(e)[:200]})

    if sync:
        _execute()
        return {"ok": True, **get_run(run_id)["run"]}

    th = threading.Thread(target=_execute, daemon=True, name=f"pipeline-{run_id}")
    th.start()
    return {"ok": True, "run_id": run_id, "status": "running",
            "primary_agent": agent_a, "secondary_agent": agent_b,
            "pipeline_id": pid, "preset_kind": preset_kind}
