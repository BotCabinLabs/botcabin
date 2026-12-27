# -*- coding: utf-8 -*-
"""桥进程启动时的孤儿任务清理(2026-12-20)。

背景: 服务重启后执行线程已死, 但旧逻辑只清理“超过 15 分钟”的活跃任务
(configure_token 启动块的 expire_stale_active(hours=0.25)), 重启前刚开跑的任务会
永远停在 running —— 没有任何周期清扫会再碰它, 控制台“进行中”数字与 C2 的
“状态收口/无残留任务”都会被它污染。

做法: 任务记录带 owner_pid(task_state.create_task / set_status 写入)。启动时把
“归属进程已不存在”的活跃任务全部关闭; 与时间无关, 也不会误伤其它存活进程
(如 relay)正在执行的任务。无法确认归属的旧记录仍走原来的 15 分钟规则。
"""
import task_state as ts

ORPHAN_LABEL = "服务重启，原执行进程已终止，自动关闭"
ORPHAN_NOTE = "执行线程随进程退出；如需继续，可在任务中心对该任务续发"
ORPHAN_UNKNOWN_LABEL = "服务重启，执行状态未知，已暂停等待核查"
ORPHAN_UNKNOWN_NOTE = "为避免自动重跑造成重复副作用，已保留原回复并暂停；请在任务中心核查后继续"


def startup_cleanup() -> dict:
    """B4-37 重启恢复: 可安全恢复的孤儿关闭；状态未知的置 paused 等待核查。"""
    ids = ts.orphan_active()
    if not ids:
        return {"orphans": [], "cancelled": 0, "paused": 0}
    rec = ts.orphan_recovery()
    cancelled_ids, paused_ids = [], []
    for tid in ids:
        info = rec.get(tid) or {"state": "unknown", "reason": "无法判定恢复状态"}
        if info.get("state") == "unknown":
            ts.park_orphan_unknown(
                tid, "重启恢复待核查",
                info.get("reason") or ORPHAN_UNKNOWN_NOTE)
            paused_ids.append(tid)
        else:
            cancelled_ids.append(tid)
    n = ts.cancel_tasks(cancelled_ids, ORPHAN_LABEL, ORPHAN_NOTE) if cancelled_ids else 0
    for tid in cancelled_ids:
        try:
            ts.mark_recovery_state(
                tid, "safe_resume", (rec.get(tid) or {}).get("reason") or "",
                "resume")
        except Exception:
            pass
    return {"orphans": list(ids), "cancelled": int(n), "paused": len(paused_ids)}


def sync_runtime() -> dict:
    """启动时同步执行体版本/安装/缓存/状态（升级后取最新版本，重启不沿用旧态）。

    - 执行体版本/exe 变化检测；失效模型动态目录与执行体状态缓存；
    - 清理后端模块内 exe/模型缓存（DSH/OpenCode 等）；
    - 返回 changes/untested 供启动日志与诊断展示。
    """
    out = {"ok": True}
    try:
        import agent_versions
        v = agent_versions.sync_on_startup()
        out["versions"] = v
    except Exception as e:
        out["version_error"] = str(e)[:160]
    try:
        import model_catalog
        model_catalog.invalidate_dynamic()
    except Exception:
        pass
    try:
        import agent_roster
        agent_roster.invalidate_cache()
    except Exception:
        pass
    try:
        import agent_router
        agent_router.invalidate_overview_cache()
    except Exception:
        pass
    try:
        import dsh_driver
        dsh_driver.invalidate_models()
        dsh_driver._exe_cache["ts"] = 0.0
        dsh_driver._exe_cache["exe"] = ""
    except Exception:
        pass
    return out


def reconcile_health() -> list:
    """健康账本自愈: 之后有成功投递却仍停红叉的执行体翻绿(见 agent_errors.reconcile)。"""
    import agent_errors
    import agent_observability as obs
    return agent_errors.reconcile(obs.latest_ok_by_agent())


def reclassify_unknown(apply: bool = False) -> dict:
    """历史 UNKNOWN 错误按现行分类表回填(取证巡检 RT-05: 禁止闭门 UNKNOWN)。

    分类表每扩充一次, 之前落在 UNKNOWN 的旧记录不会自己更新。这里把
    task_state 里 code=UNKNOWN 的失败任务与健康账本里的 UNKNOWN 条目重判:
    能归类 → 回填(保留 raw, 标注 reclassified_from/at; 不动 updated_ts);
    仍归不了 → 原样保留并如实列出, 等分类表扩充。apply=False 只预演。
    """
    import agent_errors
    out = {"applied": bool(apply), "tasks": [], "health": [],
           "still_unknown": []}
    task_out = ts.reclassify_task_errors(agent_errors.reclassify, apply=apply)
    out["tasks"] = task_out.get("tasks") or []
    out["still_unknown"] = task_out.get("still_unknown") or []
    with agent_errors._lock:
        h = agent_errors._load()
        hn = 0
        for agent, ent in h.items():
            new = agent_errors.reclassify(
                ent.get("error") if isinstance(ent, dict) else None)
            if new is None:
                continue
            out["health"].append({"agent": agent, "code": new["code"]})
            if apply:
                ent["error"] = new
                hn += 1
        if hn:
            agent_errors._save(h)
    return out
