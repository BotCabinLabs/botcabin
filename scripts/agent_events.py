# -*- coding: utf-8 -*-
"""agent_events.py —— 注意力事件总线(FR-C09, v1.2)。

四类事件: task.done / task.failed / task.needs_confirm / task.stalled
消费者 = 本地看板标记（last_event.json）等扩展；
任务终态通知统一由 agent_router._notify_task_status / _notify_needs_user 走
托盘队列（脱敏模板 + 限频）与 UI 确认面，本总线不再直接弹 Windows 气泡，
避免重复通知、成功打扰以及把 result.speak/error 原文带进系统通知。
节流: 同类型+同任务 60s 合并; 失败静默: 任何消费者异常不影响主流程。
"""
import json
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE_FILE = ROOT / "data" / "user_profile.json"
LAST_EVENT_FILE = ROOT / "data" / "last_event.json"
_lock = threading.Lock()
_consumers: list = []
_last_fire: dict[str, float] = {}
THROTTLE_S = 60.0


def on(events: list[str], name: str, fn) -> None:
    """注册消费者; events 为关注的事件类型列表; 同名覆盖。"""
    with _lock:
        global _consumers
        _consumers = [c for c in _consumers if c["name"] != name]
        _consumers.append({"name": name, "events": set(events), "fn": fn})


def _quiet_hours_active() -> bool:
    try:
        qh = (json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
              .get("quiet_hours") or "")
        if not qh or "-" not in qh:
            return False
        a, b = qh.split("-", 1)
        import datetime
        now = datetime.datetime.now().strftime("%H:%M")
        if a <= b:
            return a <= now <= b
        return now >= a or now <= b
    except Exception:
        return False


def emit(event_type: str, task_id: str = "", agent: str = "",
         summary: str = "", **extra) -> None:
    """发布事件 → 路由到已注册消费者(逐个调用, 失败静默)。"""
    ev = {"type": event_type, "task_id": task_id, "agent": agent,
          "summary": (summary or "")[:200], "ts": time.time(),
          **{k: v for k, v in extra.items() if k not in ("type", "task_id")}}
    key = event_type + ":" + task_id
    with _lock:
        last = _last_fire.get(key, 0)
        if time.time() - last < THROTTLE_S:
            return
        _last_fire[key] = time.time()
        consumers = list(_consumers)

    for c in consumers:
        if event_type not in c["events"]:
            continue
        try:
            c["fn"](ev)
        except Exception:
            continue


# —— 内置消费者(FEEDBACK 插排实现) ——

def _toast_consumer(ev: dict) -> None:
    """已停用的旧 Windows 气泡消费者（保留函数名兼容旧导入，不再发通知）。

    2026-12-27 真实事故：旧版仍在注册该消费者，导致每个 task.done/task.failed
    都再弹一次气泡，且 summary 来自 result.speak，可能带错误原文/任务片段
    （用户看到「BotCabin · 任务完成」/「CodeBuddy 积分额度不足…」等一堆通知）。
    现在任务通知只保留脱敏的有界路径，不再从这里弹窗。
    """
    return


def _dashboard_touch(ev: dict) -> None:
    """触本地标记文件(UI 轮询感知最近事件)；只写本机，不发通知。"""
    try:
        LAST_EVENT_FILE.write_text(
            json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def register_defaults() -> None:
    # 不再注册 windows-toast：统一由 agent_router._notify_task_status /
    # _notify_needs_user 负责失败/待处理提醒；成功保持安静。
    on(["task.done", "task.failed", "task.stalled", "task.needs_confirm"],
       "dashboard-mark", _dashboard_touch)
