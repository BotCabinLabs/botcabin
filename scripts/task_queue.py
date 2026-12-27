# -*- coding: utf-8 -*-
"""xiaozhi-bridge 本地任务队列

设计要点(还原自原版方案的三条规矩之二):
  任务先落本地队列 data/inbox.json,再由桌面 Agent(WorkBuddy 等)领取执行,
  Agent 没运行时任务不丢。所有写入走 tempfile + os.replace 原子替换。
"""
from __future__ import annotations

import itertools
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path

def _resolve_root() -> Path:
    """队列/配置只认一份:优先环境变量(测试),其次固定安装目录,最后脚本所在项目。

    技能包可能被 WorkBuddy 复制到任意位置(如 ~/.workbuddy/skills/),
    若按脚本位置找队列会出现第二份队列,所以运行时一律归拢到 %USERPROFILE%\\xiaozhi-bridge。
    """
    env = os.environ.get("XIAOZHI_BRIDGE_ROOT", "").strip()
    if env:
        return Path(env)
    home = os.environ.get("USERPROFILE") or str(Path.home())
    fixed = Path(home) / "xiaozhi-bridge"
    if (fixed / "scripts" / "task_queue.py").exists():
        return fixed
    return Path(__file__).resolve().parent.parent


ROOT = _resolve_root()
DATA_DIR = ROOT / "data"
QUEUE_FILE = DATA_DIR / "inbox.json"

MAX_KEEP = 200  # 最多保留的历史任务数
_lock = threading.RLock()
_tmp_seq = itertools.count(1)


def _ensure() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def _load() -> dict:
    _ensure()
    if not QUEUE_FILE.exists():
        return {"tasks": []}
    try:
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
            return {"tasks": []}
        return data
    except Exception:
        # 文件损坏时备份后重建,不丢目录
        try:
            QUEUE_FILE.replace(QUEUE_FILE.with_suffix(".corrupt.bak"))
        except Exception:
            pass
        return {"tasks": []}


def _save(data: dict) -> None:
    _ensure()
    tmp = QUEUE_FILE.with_name("%s.%d.%d.%d.tmp" % (
        QUEUE_FILE.name, os.getpid(), threading.get_ident(), next(_tmp_seq)))
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        for i in range(8):
            try:
                os.replace(tmp, QUEUE_FILE)
                return
            except (PermissionError, OSError):
                if i == 7:
                    raise
                time.sleep(0.02 * (i + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def add_task(text: str, source: str = "xiaozhi") -> dict:
    """任务入队(带代码级安全闸,见 task_executor.gate_task):

    - deny:命中危险语义 → 抛 ValueError,任务不落盘;
    - confirm:非白名单任务 → 落盘但 status='confirm'(不可被领取),
      用户在配置页「任务确认」区点确认后转 pending;
    - auto:白名单内 → 正常 pending。
    """
    import task_executor  # 局部引入:与 ROOT 解析同源

    verdict, note = task_executor.gate_task(text)
    if verdict == "deny":
        raise ValueError("任务被安全闸拒绝:" + note)
    text = (text or "").strip()
    if not text:
        raise ValueError("task text is empty")
    with _lock:
        data = _load()
        status = "pending" if verdict == "auto" else "confirm"
        task = {
            "id": uuid.uuid4().hex[:12],
            "ts": time.time(),
            "source": source,
            "text": text,
            "status": status,          # confirm -> pending -> claimed -> done
            "gate_note": note,
            "claimed_by": None,
            "claimed_ts": None,
            "result": None,
            "done_ts": None,
        }
        data["tasks"].append(task)
        data["tasks"] = data["tasks"][-MAX_KEEP:]
        _save(data)
    if status == "confirm":
        try:
            from telemetry import notify
            notify("BotCabin", "收到一条需要确认的任务(#" + task["id"][:6]
                   + "),请在配置页「任务确认」区查看。")
        except Exception:
            pass
    return task


def confirm_task(task_id: str, ok: bool = True) -> dict:
    """用户在配置页对 confirm 状态任务做出裁决:确认→pending,拒绝→done(拒绝结论)。"""
    with _lock:
        data = _load()
        for t in data["tasks"]:
            if t["id"] == task_id and t.get("status") == "confirm":
                if ok:
                    t["status"] = "pending"
                    t["gate_note"] = "用户已确认"
                else:
                    t["status"] = "done"
                    t["result"] = "用户在配置页拒绝了该任务,未执行。"
                    t["claimed_by"] = "user:deny"
                    t["done_ts"] = time.time()
                _save(data)
                return {"ok": True, "status": t["status"]}
        return {"ok": False, "message": "任务不存在或不在待确认状态"}


def expire_stale_confirm(hours: float = 24.0, now: float | None = None) -> int:
    """过期治理：旧版 confirm 待确认任务超过 N 小时无人响应 → 自动关闭，避免永久占「需处理」。

    只处理 confirm（pending 可能是用户离线时正常排队的任务）；写入历史结论并从确认区移除。
    """
    now_ts = float(now if now is not None else time.time())
    cutoff = now_ts - float(hours) * 3600
    with _lock:
        data = _load()
        n = 0
        for t in data.get("tasks") or []:
            if not isinstance(t, dict) or t.get("status") != "confirm":
                continue
            try:
                ts = float(t.get("ts") or t.get("created_ts") or 0)
            except (TypeError, ValueError):
                ts = 0.0
            if ts and ts >= cutoff:
                continue
            t["status"] = "done"
            t["result"] = ("[过期治理] 等待确认超过 %g 小时无人响应, 自动关闭"
                           % hours)
            t["claimed_by"] = "expired"
            t["done_ts"] = now_ts
            n += 1
        if n:
            _save(data)
    return n


def add_completed_task(text: str, result: str, source: str = "xiaozhi") -> dict:
    """直接写入一条已完成任务(桥即时执行用):不进 pending,不产生可被领取的窗口。

    保留历史记录是为了 get_results / 「结果出来了吗」仍能读到结论。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("task text is empty")
    with _lock:
        data = _load()
        now = time.time()
        task = {
            "id": uuid.uuid4().hex[:12],
            "ts": now,
            "source": source,
            "text": text,
            "status": "done",
            "claimed_by": "bridge:auto",
            "claimed_ts": now,
            "result": (result or "").strip(),
            "done_ts": now,
        }
        data["tasks"].append(task)
        data["tasks"] = data["tasks"][-MAX_KEEP:]
        _save(data)
        return task


def claim_task(claimant: str = "agent") -> dict | None:
    """领取最早的 pending 任务(原子:load-modify-replace)。"""
    with _lock:
        data = _load()
        for t in data["tasks"]:
            if t.get("status") == "pending":
                t["status"] = "claimed"
                t["claimed_by"] = claimant
                t["claimed_ts"] = time.time()
                _save(data)
                return t
        return None


def claim_task_wait(claimant: str = "agent", wait_seconds: float = 0.0,
                    interval: float = 0.5) -> dict | None:
    """阻塞等待领取:队列空时短间隔轮询,任务一到立刻返回(还原原版 ring_wait_for_task)。

    上限被调用方钳制(连接器里 ≤60s,必须小于 WorkBuddy MCP 客户端 120 秒工具超时,
    避免产生孤儿领取——原版 README 记载的已知问题)。
    """
    import time as _t
    deadline = _t.monotonic() + max(0.0, float(wait_seconds))
    while True:
        t = claim_task(claimant)
        if t is not None:
            return t
        if _t.monotonic() >= deadline:
            return None
        _t.sleep(interval)


def complete_task(task_id: str, result: str) -> dict | None:
    with _lock:
        data = _load()
        for t in data["tasks"]:
            if t.get("id") == task_id:
                t["status"] = "done"
                t["result"] = (result or "").strip()
                t["done_ts"] = time.time()
                _save(data)
                return t
        return None


def fail_task(task_id: str, reason: str) -> dict | None:
    """领取后执行失败:放回 pending 让其他 Agent 重试;累计失败 3 次转 failed 终态。

    不设上限的话,被巡检拒绝的危险任务会「领取→拒绝→放回」无限循环,每 30 秒烧一班。
    """
    with _lock:
        data = _load()
        for t in data["tasks"]:
            if t.get("id") == task_id:
                attempts = int(t.get("attempts") or 0) + 1
                t["attempts"] = attempts
                t["last_error"] = (reason or "").strip()[:500]
                if attempts >= 3:
                    t["status"] = "failed"
                    t["done_ts"] = time.time()
                else:
                    t["status"] = "pending"
                    t["claimed_by"] = None
                    t["claimed_ts"] = None
                _save(data)
                return t
        return None


def get_recent_results(limit: int = 3) -> list[dict]:
    data = _load()
    done = [t for t in data["tasks"] if t.get("status") == "done" and t.get("result")]
    done.sort(key=lambda t: t.get("done_ts") or 0, reverse=True)
    return done[: max(1, min(limit, 10))]


def list_tasks() -> list[dict]:
    """只读返回当前队列任务副本(供控制台任务中心/确认区读取)。"""
    data = _load()
    out = []
    for t in data.get("tasks", []):
        if isinstance(t, dict):
            out.append(dict(t))
    return out


def get_task(task_id: str) -> dict | None:
    data = _load()
    for t in data["tasks"]:
        if t.get("id") == task_id:
            return t
    return None


def stats() -> dict:
    data = _load()
    return {
        "pending": sum(1 for t in data["tasks"] if t["status"] == "pending"),
        "claimed": sum(1 for t in data["tasks"] if t["status"] == "claimed"),
        "done": sum(1 for t in data["tasks"] if t["status"] == "done"),
    }


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(stats(), ensure_ascii=False))
