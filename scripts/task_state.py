# -*- coding: utf-8 -*-
"""task_state.py —— 任务状态机(权威状态源,v1.1.0 系统性纠正)。

背景(2026-11-27 用户系统性指正):此前任务状态散落三处互不知情
(router._busy 锁 / sessions.jsonl 审计 / inbox.json 队列),导致:
  ① 新任务派发不打招呼就打断 WB 正在跑的旧任务;
  ② follow-up 不判定目标任务是否当前任务,指令插错会话;
  ③ "我说一点你改一点",无系统性状态模型。

本模块 = 唯一权威状态源:
  TaskState: queued→dispatching→running→awaiting_input→done/failed/cancelled
  agent 视角: current_task(窗口绑定)+busy(自主执行中)
  意图分类: 新请求 → 全新任务 or 已有任务的延续(判据显式可解释)

存储: data/task_state.json(原子写),内存缓存+锁。
"""
import functools
import itertools
import json
import math
import os
import re
import secrets
import threading
import time
from pathlib import Path

try:
    import msvcrt
except Exception:
    msvcrt = None
try:
    import fcntl
except Exception:
    fcntl = None

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "task_state.json"
_lock = threading.Lock()
_tmp_seq = itertools.count(1)
_cache = None


# ---------------- 跨进程事务(B4-37, 2026-12-23) ----------------
# 桥进程 + relay 守护会同时读改写 task_state.json。进程内 _lock 不够：
# 两个进程各自 _load -> 改 -> _save 会互相覆盖(丢更新)。所有写函数在
# 最外层通过 _synchronized 获取 STATE_FILE 同目录的事务锁；进入时丢弃缓存
# 以读取另一个进程刚写入的最新状态。读函数不加跨进程锁(避免读写互卡)。
_state_tx_thread = threading.RLock()
_state_tx_local = threading.local()


def _state_lock_timeout() -> float:
    try:
        v = float(os.environ.get("BOTCABIN_STATE_LOCK_TIMEOUT", "10") or 10)
    except (TypeError, ValueError):
        v = 10.0
    return max(0.1, min(120.0, v))


def _state_lock_path() -> Path:
    return Path(str(STATE_FILE) + ".lock")


def _acquire_state_file_lock(timeout: float | None = None):
    """获取 task_state 跨进程事务锁；返回句柄/True(不支持平台时)。"""
    wait = _state_lock_timeout() if timeout is None else max(0.0, float(timeout))
    p = _state_lock_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        return True
    if os.name == "nt" and msvcrt is not None:
        try:
            fh = open(p, "a+b")
            fh.seek(0, 2)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
        except Exception:
            return True
        deadline = time.time() + wait
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return fh
            except OSError:
                if time.time() >= deadline:
                    try:
                        fh.close()
                    except Exception:
                        pass
                    raise TimeoutError("task_state 跨进程事务锁超时(%.2fs)" % wait)
                time.sleep(0.02)
    if fcntl is not None:
        try:
            fh = open(p, "a+b")
        except Exception:
            return True
        deadline = time.time() + wait
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fh
            except OSError:
                if time.time() >= deadline:
                    try:
                        fh.close()
                    except Exception:
                        pass
                    raise TimeoutError("task_state 跨进程事务锁超时(%.2fs)" % wait)
                time.sleep(0.02)
    return True


def _release_state_file_lock(fh) -> None:
    if fh is None or fh is True:
        return
    try:
        if os.name == "nt" and msvcrt is not None:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        elif fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        fh.close()
    except Exception:
        pass


def _synchronized(fn):
    """把 task_state 的整段读改写包进跨进程事务(进程内可重入)。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        depth = int(getattr(_state_tx_local, "depth", 0) or 0)
        if depth > 0:
            _state_tx_local.depth = depth + 1
            try:
                return fn(*args, **kwargs)
            finally:
                _state_tx_local.depth = depth
        global _cache, _cache_mtime_ns, _cache_path
        _state_tx_thread.acquire()
        fh = None
        try:
            fh = _acquire_state_file_lock()
            # 另一个进程可能刚写入；进入最外层事务必须丢缓存再读盘。
            _cache = None
            _cache_mtime_ns = None
            _cache_path = None
            _state_tx_local.depth = 1
            try:
                return fn(*args, **kwargs)
            finally:
                _state_tx_local.depth = 0
        finally:
            if fh is not None:
                _release_state_file_lock(fh)
            _state_tx_thread.release()
    return wrapper

# 任务状态
QUEUED = "queued"
DISPATCHING = "dispatching"
RUNNING = "running"
# Run-to-Done 回合已完成并停在原会话等待用户后续指令（标签「等你回复」）。
# 注意：它表示「本回合已结束、可续聊」，不是「执行体反问你、必须你回答才能继续」；
# 后者由 meta.needs_action / fork_pending / attention 字段表达，切勿混用。
AWAITING_INPUT = "awaiting_input"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"

OPEN_STATES = {QUEUED, DISPATCHING, RUNNING, AWAITING_INPUT}

# 任务生命周期(2026-12-14): done 只代表"本轮结束", 不代表任务关闭。
# 用户要能挑一个历史任务接着做(同一任务追加回合), 直到显式归档。
LIFECYCLE_OPEN = "open"
LIFECYCLE_CLOSED = "closed"

# 过程事件(2026-12-14): 任务不只报一个状态词, 还要能回放"走到了哪一步"。
# 事件只增不改, 每单最多保留 80 条; phase 是当前阶段, 供列表/首页快速显示。
_MAX_EVENTS = 80
_STATUS_LABEL = {
    QUEUED: "已排队",
    DISPATCHING: "派发中",
    RUNNING: "执行中",
    AWAITING_INPUT: "等你回复",
    DONE: "已完成",
    FAILED: "失败",
    CANCELLED: "已停止",
    "paused": "已暂停",
    "pending": "待确认",
    "confirm": "待确认",
}


def _event_append(t: dict, kind: str, label: str, detail: str = "",
                  ts: float | None = None) -> None:
    """给任务追加一条过程事件(调用方已持锁)。"""
    ev = t.setdefault("events", [])
    ev.append({"ts": ts or _now(), "kind": str(kind or "info"),
               "label": str(label or "")[:120],
               "detail": str(detail or "")[:300]})
    if len(ev) > _MAX_EVENTS:
        del ev[:-_MAX_EVENTS]
    t["updated_ts"] = ts or _now()

# 延续意图标记(任务文本以此类词开头 → 判为延续而非全新)
_CONTINUATION_PAT = re.compile(
    r"^\s*(继续|接着|再把|然后|追加|另外在|同一个|该任务|那个任务|这个任务)")
# 文本继承判定(2026-12-18): 除了开头“继续/接着”，还要识别明确的回指
# （“继续上一个任务/接着刚才那个/在原任务基础上…”）。
_CONTINUATION_LEAD_RE = re.compile(
    r"^\s*(?:请|麻烦|帮我|那就|好的?[，,、\s]*)?"
    r"(?:继续|接着|往下|续上|延续)")
_CONTINUATION_VERB_RE = re.compile(r"(继续|接着|往下|续上|延续)")
_CONTINUATION_REF_RE = re.compile(
    r"(上(?:一)?(?:个|条|步|轮|单)|上一轮|上一次|上次|"
    r"上面(?:的)?(?:一?个|那?个|这?个|一?条)?|上文|前文|"
    r"刚才|刚刚|前面|之前|原任务|原(?:来)?的?(?:任务|对话)|"
    r"这个任务|该任务|同一(?:个)?任务|这条任务|那条任务)")
_NEW_TASK_BREAK_RE = re.compile(
    r"(重新(?:开始|做|写|来)|换(?:一个|个)?任务|另(?:一|外)(?:个|件)?(?:任务|事)|新任务)")
# 否定式回指（“请忽略之前所有数字”“不要参考刚才的方案”）不是延续旧任务的证据
_NEGATED_REF_RE = re.compile(
    r"(?:忽略|忘记|无视|不要管|别管|不用管|不参考|不沿用|抛开|不要用|别用|不要看|别看)"
    r"[^，,。！!？?\n]{0,8}"
    r"(?:刚才|刚刚|上面|上文|前文|之前|上次|上一条|上一轮|上一个|原任务|旧任务)")
# 真实任务用语(2026-12-18 从 data/sessions.jsonl 1050 轮抽取): “刚才的答案再加
# 10 是多少”“刚才创建的文件行数”“把刚才的任务结论再报一遍”等没有“继续/接着”
# 动词，但强回指上一轮结果，也应接回同一任务；避免把“等我回复后再继续”这类
# 条件句误判(它不含回指词)。
_CONTINUATION_BACKREF_RE = re.compile(
    r"(?:刚才|刚刚|上面|上文|前文|之前|上次|上一条|上一轮|上一个|原任务)"
    r"[^，,。！!？?\n]{0,10}?"
    r"(?:答案|结果|结论|回复|输出|内容|任务|文件|方案|步骤|数值|数字|"
    r"计算|创建|生成|修改|写|说|做|报|列举|列出)")

CONTINUATION_OPEN_S = 86400.0     # 已有未完结任务可继续的窗口(运行中/等待中)
CONTINUATION_RECENT_S = 1800.0    # 泛“继续/接着”指向刚结束任务的窗口
CONTINUATION_EXPLICIT_S = 86400.0  # 明确回指上一个任务时的窗口


def _now() -> float:
    return time.time()


_cache_mtime_ns: int | None = None
_cache_path: Path | None = None


def _file_mtime_ns(p: Path) -> int | None:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return None


def _state_rev_of(data) -> int:
    """安全读取 state_rev：缺失/损坏（bad/list/dict/None）一律按 0 兼容。"""
    if not isinstance(data, dict):
        return 0
    try:
        v = data.get("state_rev")
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _load_locked() -> dict:
    """_load 的无锁内部实现：调用方必须已持有 _lock（_lock 非重入）。"""
    global _cache, _cache_mtime_ns, _cache_path
    cur_path = STATE_FILE
    disk_mt = _file_mtime_ns(cur_path)
    if _cache is not None and _cache_path == cur_path and disk_mt is not None \
            and _cache_mtime_ns == disk_mt:
        return _cache
    for i in range(5):
        try:
            mt_before = _file_mtime_ns(cur_path)
            txt = cur_path.read_text(encoding="utf-8-sig")
            mt_after = _file_mtime_ns(cur_path)
            if mt_before != mt_after:
                # 读取期间另一进程完成了替换: 内容与 mtime 可能不配对，重试
                time.sleep(0.03 * (2 ** i))
                continue
            _cache = json.loads(txt)
            _cache_mtime_ns = mt_after
            _cache_path = cur_path
            break
        except FileNotFoundError:
            _cache = {"tasks": {}}
            _cache_mtime_ns = None
            _cache_path = cur_path
            break
        except Exception:
            # 文件正被别的进程替换的瞬间可能读到空/半截: 退避重试
            time.sleep(0.03 * (2 ** i))
            _cache = {"tasks": {}}
            _cache_mtime_ns = None
            _cache_path = cur_path
    return _cache


def _load() -> dict:
    with _lock:
        return _load_locked()


# 2026-12-20 KI-01: 任务回复摘要仍保持 2000 字符(控制台列表/事件用),
# 超出部分落盘为全文工件, 供 API/用户回看, 避免长 JSON/表格/审计结论被截断。
REPLY_KEEP = 2000
ARTIFACT_MAX_TURNS = 20
_safe_id_re = re.compile(r"[^A-Za-z0-9._-]+")


def artifact_root() -> Path:
    return Path(STATE_FILE).parent / "artifacts"


def _save_reply_artifact(task_id: str, turn: int, reply: str) -> dict | None:
    """把超长回复全文写入 data/artifacts/<task_id>/turn-N.txt, 返回工件元数据。"""
    n = len(reply or "")
    if n <= REPLY_KEEP:
        return None
    try:
        safe = _safe_id_re.sub("_", str(task_id or "task"))[:80] or "task"
        d = artifact_root() / safe
        d.mkdir(parents=True, exist_ok=True)
        try:
            turn_n = max(1, int(turn or 1))
        except (TypeError, ValueError):
            turn_n = 1
        fname = "turn-%d.txt" % turn_n
        (d / fname).write_text(reply, encoding="utf-8")
    except Exception:
        return None
    return {
        "turn": turn_n,
        "path": "artifacts/%s/%s" % (safe, fname),
        "chars": n,
    }


def _apply_reply_artifact(t: dict, task_id: str, turn: int, reply: str) -> None:
    """调用方已持锁: 更新 reply_chars / reply_artifact / reply_artifacts。"""
    n = len(reply or "")
    t["reply_chars"] = n
    art = _save_reply_artifact(task_id, turn, reply or "")
    if not art:
        return
    t["reply_artifact"] = art
    arr = t.get("reply_artifacts")
    if not isinstance(arr, list):
        arr = []
    arr = [x for x in arr if not (isinstance(x, dict)
                                  and x.get("turn") == art["turn"])]
    arr.append(art)
    t["reply_artifacts"] = arr[-ARTIFACT_MAX_TURNS:]


def _save(data: dict) -> None:
    """原子落盘：唯一临时文件 + 退避重试。

    2026-12-13 实测产品级 bug：控制台投递时 `os.replace` 抛
    `[WinError 5] 拒绝访问`，整个任务直接 failed。原因有两个：
      ① 固定用 `task_state.tmp`：桥进程 + 后台投递线程 + 定时任务同时写时，
         两个写者会争同一个临时文件；
      ② Windows 上 `os.replace` 的目标文件正被另一个进程读取时会抛
         WinError 5/32（不是 POSIX 的原子 rename 语义）。
    所以临时文件名带上 pid+毫秒，替换失败按指数退避重试。
    """
    global _cache, _cache_mtime_ns, _cache_path
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    # beta.4 M4: 全局状态版本，前端可据此跳过无变化重渲染；旧文件缺字段按 0。
    # 失败时不能污染内存缓存/版本：先按副本序列化，成功落盘后再提交 rev 与缓存。
    new_rev = None
    payload_data = data
    if isinstance(data, dict):
        new_rev = _state_rev_of(data) + 1
        payload_data = dict(data)
        payload_data["state_rev"] = new_rev
    seq = next(_tmp_seq)
    tmp = STATE_FILE.with_name("task_state.tmp.%d.%d.%d" % (
        os.getpid(), seq, int(time.time() * 1000) % 1_000_000))
    last: OSError | None = None
    try:
        payload = json.dumps(payload_data, ensure_ascii=False, indent=1)
        tmp.write_text(payload, encoding="utf-8")
        for i in range(8):
            try:
                os.replace(str(tmp), str(STATE_FILE))
                if isinstance(data, dict) and new_rev is not None:
                    data["state_rev"] = new_rev
                _cache = data
                _cache_path = STATE_FILE
                _cache_mtime_ns = _file_mtime_ns(STATE_FILE)
                return
            except OSError as e:
                last = e
                time.sleep(0.03 * (2 ** min(i, 5)))
    except Exception as e:
        if last is None:
            last = e
    finally:
        if STATE_FILE.exists() and tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass
    # 落盘失败：丢弃可能已被调用方原地修改过的缓存，强制下次从磁盘重读
    _cache = None
    _cache_mtime_ns = None
    _cache_path = None
    raise last if isinstance(last, OSError) else RuntimeError(
        str(last) if last else "task_state 落盘失败")


# ---------------- 任务生命周期 ----------------

@_synchronized
def create_task(task_id: str, agent: str, text: str,
                model: str | None = None) -> dict:
    data = _load()
    with _lock:
        now = _now()
        # 异步 dispatch 先建 pending 记录，后台 deliver 再调 create_task 接管状态。
        # 这期间用户/探针可能已经入队 follow-up：不能在重置记录时静默丢掉，
        # 否则任务结束时队列为空，跟进永远不执行（2026-12-19 实机复现）。
        _old = data["tasks"].get(task_id) or {}
        _queued = list(_old.get("follow_ups_queued") or [])
        _rec = {
            "task_id": task_id,
            "agent": agent,
            "active_agent": agent,
            "status": DISPATCHING,
            "phase": "accepted",
            "lifecycle": _old.get("lifecycle") or LIFECYCLE_OPEN,
            "turns": 1,
            "first_prompt": (text or "")[:300],
            "model": model,
            "created_ts": now,
            "updated_ts": now,
            "follow_ups_queued": _queued,
            "last_reply": "",
            # 归属进程(2026-12-20): 桥重启后据此判断活跃任务是否已成孤儿
            "owner_pid": os.getpid(),
            "agent_runs": [{"agent": agent, "model": model,
                            "started_ts": now, "outcome": ""}],
            "events": [{"ts": now, "kind": "accepted", "label": "已受理",
                        "detail": agent or ""}],
        }
        # 组织层 v1(2026-12-20): 任务 → 工作单元的轻量链接也要跨 create_task 保留,
        # 否则 dispatch 先写的 unit 元数据会被这里的重置抹掉。
        for _keep in ("budget", "schedule", "source", "unit",
                      "route_mode", "model_first"):
            if _old.get(_keep) is not None:
                _rec[_keep] = _old[_keep]
        data["tasks"][task_id] = _rec
        _save(data)
    return get_task(task_id)


@_synchronized
def set_status(task_id: str, status: str,
               last_reply: str | None = None,
               event_label: str | None = None) -> dict | None:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        # 归档只读(2026-12-22): 已归档任务不允许被续发/接力/对比等重新置为活跃态
        if t.get("lifecycle") == LIFECYCLE_CLOSED and status in OPEN_STATES:
            return t
        t["status"] = status
        t["phase"] = status
        if status == CANCELLED:
            # B4-37: 已取消任务不保留残留跟进/租约，避免 worker 复活或阻塞新任务
            t["follow_ups_queued"] = []
            t.pop("follow_up_lease", None)
        if status in (RUNNING, DISPATCHING):
            # 续发/接力可能在本进程里重新激活旧任务: 归属进程跟着更新
            t["owner_pid"] = os.getpid()
        if last_reply is not None:
            t["last_reply"] = (last_reply or "")[:REPLY_KEEP]
            _apply_reply_artifact(t, t.get("task_id") or task_id,
                                  int(t.get("turns") or 1), last_reply or "")
        _event_append(t, "status", event_label or _STATUS_LABEL.get(status, status),
                      (last_reply or "")[:300])
        _save(data)
    return t


@_synchronized
def record_first_turn(task_id: str, prompt: str, reply: str,
                      seconds: float = 0.0) -> dict | None:
    """记录首轮对话到 turns_detail（首轮建任务时 turns 已为 1，不能再 +1）。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        detail = t.setdefault("turns_detail", [])
        if any(isinstance(x, dict) and int(x.get("turn") or 0) == 1
               for x in detail):
            return t
        detail.insert(0, {
            "turn": 1,
            "prompt": (prompt or "")[:500],
            "reply": (reply or "")[:500],
            "seconds": round(float(seconds or 0), 1),
            "ts": _now(),
        })
        del detail[:-20]
        _apply_reply_artifact(t, t.get("task_id") or task_id, 1, reply or "")
        _save(data)
    return t


@_synchronized
def append_turn(task_id: str, reply: str, seconds: float,
                new_status: str = AWAITING_INPUT,
                prompt: str = "", agent: str | None = None,
                kind: str = "", compare_group: str = "",
                model: str | None = None) -> dict | None:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t["turns"] = int(t.get("turns") or 1) + 1
        # 用户已停止/暂停时不覆盖其控制态（对比/续发等后台回合收尾不能把
        # cancelled/paused 改回 running/done）。
        if t.get("status") not in ("cancelled", "paused"):
            t["status"] = new_status
            t["phase"] = new_status
        t["last_reply"] = (reply or "")[:REPLY_KEEP]
        _apply_reply_artifact(t, t.get("task_id") or task_id, t["turns"], reply or "")
        detail = t.setdefault("turns_detail", [])
        entry = {"turn": t["turns"], "reply": (reply or "")[:500],
                 "seconds": round(float(seconds or 0), 1),
                 "ts": _now()}
        if prompt:
            entry["prompt"] = (prompt or "")[:500]
        if agent:
            entry["agent"] = agent
        if model:
            entry["model"] = model
        if kind:
            entry["kind"] = kind
        if compare_group:
            entry["compare_group"] = compare_group
        detail.append(entry)
        del detail[:-20]
        _event_append(t, "turn", "第 %d 轮完成" % t["turns"],
                      "耗时 %.1fs" % seconds if seconds else "")
        _save(data)
    return t


def get_task(task_id: str) -> dict | None:
    return _load().get("tasks", {}).get(task_id)


def tasks_snapshot() -> list:
    """Return a detached copy of all tasks for read-only workers/tests."""
    return json.loads(json.dumps(list(_load().get("tasks", {}).values()),
                                  ensure_ascii=False))


def load_snapshot() -> dict:
    """线程安全只读快照(tasks + chains + state_rev)。

    beta.4 M4: tasks/chains/state_rev 在同一把锁内读取，保证同一版本；
    beta.4 E7: 去掉每次读都对全表做 json.dumps+json.loads 深拷贝的热点。
    改为在单把 _lock 内一次性取齐 _load 缓存引用后做外层 + 每个任务/链的顶层浅拷贝
    （O(任务数) 指针拷贝，毫秒级以下），不再深拷贝 events/正文等大嵌套结构：
      - 外层 dict 与每个 task/chain 顶层 dict 都是新建对象，写方后续对 _cache 内任务
        顶层字段的原地修改（t["status"]=... 等）不会改到已发出的快照；
      - 嵌套字段按只读契约共享引用，调用方不得原地修改嵌套结构；
      - 所有写方均经 @_synchronized 重读新事务副本并原子落盘递增 state_rev。
    """
    with _lock:
        data = _load_locked()
        raw_tasks = data.get("tasks") if isinstance(data, dict) else {}
        raw_chains = data.get("chains") if isinstance(data, dict) else {}
        tasks = ({k: dict(v) if isinstance(v, dict) else v for k, v in raw_tasks.items()}
                 if isinstance(raw_tasks, dict) else {})
        chains = ({k: dict(v) if isinstance(v, dict) else v for k, v in raw_chains.items()}
                  if isinstance(raw_chains, dict) else {})
        return {
            "tasks": tasks,
            "chains": chains,
            "state_rev": _state_rev_of(data),
        }


@_synchronized
def update_task(task_id: str, **fields) -> dict | None:
    """Atomically update explicit task fields (used by fork/schedule)."""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t.update(fields)
        t["updated_ts"] = _now()
        _save(data)
    return t


@_synchronized
def set_budget(task_id: str, max_turns=None, max_credits=None) -> dict | None:
    """设置任务级预算: 轮次上限 / 积分上限(None 表示不限)。"""
    mt = None
    if max_turns not in (None, ""):
        if isinstance(max_turns, bool):
            raise ValueError("最大轮次必须是正整数")
        try:
            if isinstance(max_turns, float) and not max_turns.is_integer():
                raise ValueError("最大轮次必须是正整数")
            mt = int(max_turns)
        except (TypeError, ValueError):
            raise ValueError("最大轮次必须是正整数")
        if mt < 1:
            raise ValueError("最大轮次必须 >= 1")
    mc = None
    if max_credits not in (None, ""):
        if isinstance(max_credits, bool):
            raise ValueError("积分上限必须是大于等于 0 的有限数字")
        try:
            mc = float(max_credits)
        except (TypeError, ValueError):
            raise ValueError("积分上限必须是大于等于 0 的有限数字")
        if not math.isfinite(mc) or mc < 0:
            raise ValueError("积分上限必须是大于等于 0 的有限数字")
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t["budget"] = {"max_turns": mt, "max_credits": mc}
        t.pop("budget_blocked", None)
        _event_append(t, "budget", "已更新任务预算",
                      ("轮次 %s · 积分 %s" % (mt if mt is not None else "不限",
                                              mc if mc is not None else "不限"))[:120])
        _save(data)
    return t


def budget_exceeded(task_id: str) -> str:
    """返回超限原因(空串=未超限)。在继续/接力/定时续跑前调用。"""
    t = get_task(task_id)
    if not t:
        return ""
    b = t.get("budget") or {}
    mt = b.get("max_turns")
    turns = int(t.get("turns") or 1)
    if mt and turns >= int(mt):
        return "轮次已达上限(%d/%d)" % (turns, int(mt))
    mc = b.get("max_credits")
    if mc is not None:
        try:
            import agent_observability as obs
            used = float(obs.task_credits_used(task_id) or 0.0)
        except Exception:
            used = 0.0
        if used >= float(mc):
            return "积分已达上限(%.2f/%.2f)" % (used, float(mc))
    return ""


@_synchronized
def pause_for_budget(task_id: str, reason: str) -> dict | None:
    """预算超限: 暂停任务 + 记录原因 + 通知标记(通知由调用方/托盘读取)。"""
    t = set_status(task_id, "paused")
    if not t:
        return None
    data = _load()
    with _lock:
        cur = data["tasks"].get(task_id)
        if not cur:
            return None
        cur["budget_blocked"] = reason[:200]
        _event_append(cur, "budget", "达到任务预算上限，已暂停", reason)
        _save(data)
    return cur


@_synchronized
def set_meta(task_id: str, key: str, value) -> dict | None:
    """附加元数据(会话柄/分叉记录等),不触碰状态机字段。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t[str(key)] = value
        t["updated_ts"] = _now()
        _save(data)
    return t


@_synchronized
def add_event(task_id: str, kind: str, label: str,
              detail: str = "") -> dict | None:
    """追加过程事件, 不改状态机字段(phase 由 set_phase 改)。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        _event_append(t, kind, label, detail)
        _save(data)
    return t


@_synchronized
def set_lifecycle(task_id: str, lifecycle: str) -> dict | None:
    """任务生命周期: open(可继续) / closed(归档)。done 只是本轮结束。"""
    lc = LIFECYCLE_CLOSED if lifecycle == LIFECYCLE_CLOSED else LIFECYCLE_OPEN
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t["lifecycle"] = lc
        if lc == LIFECYCLE_CLOSED:
            # 归档时一并清理残留排队跟进并停用定时计划，避免僵尸队列/后续误触发
            if t.get("follow_ups_queued"):
                t["follow_ups_queued"] = []
            t.pop("follow_up_lease", None)
            if isinstance(t.get("schedule"), dict) and t["schedule"].get("enabled"):
                t["schedule"] = dict(t["schedule"], enabled=False)
        _event_append(t, "lifecycle",
                      "任务归档" if lc == LIFECYCLE_CLOSED else "任务恢复可继续")
        _save(data)
    return t


def close_task(task_id: str) -> dict | None:
    """归档: 之后不再出现在"可继续"列表, 但历史与回复保留。"""
    return set_lifecycle(task_id, LIFECYCLE_CLOSED)


@_synchronized
def auto_archive_done(ttl_hours: float = 24.0, now: float | None = None) -> int:
    """beta.4 M5: 正常完成/取消的任务 24h 无操作自动归档（成功零打扰）。

    只处理 open 且 done/cancelled 的任务；失败/待处理/暂停保持原样，等用户处理。
    幂等；返回本次归档数量。
    """
    cutoff_now = float(now if now is not None else time.time())
    ttl_s = float(ttl_hours) * 3600.0
    data = _load()
    n = 0
    with _lock:
        for t in (data.get("tasks") or {}).values():
            if not isinstance(t, dict):
                continue
            if (t.get("lifecycle") or LIFECYCLE_OPEN) == LIFECYCLE_CLOSED:
                continue
            if str(t.get("status") or "") not in ("done", "cancelled"):
                continue
            last = float(t.get("updated_ts") or t.get("created_ts") or 0)
            if not last or cutoff_now - last < ttl_s:
                continue
            t["lifecycle"] = LIFECYCLE_CLOSED
            if t.get("follow_ups_queued"):
                t["follow_ups_queued"] = []
            t.pop("follow_up_lease", None)
            if isinstance(t.get("schedule"), dict) and t["schedule"].get("enabled"):
                t["schedule"] = dict(t["schedule"], enabled=False)
            prev_updated = t.get("updated_ts")
            _event_append(t, "lifecycle", "自动归档",
                          "正常完成超过 %g 小时无操作，自动归档" % ttl_hours)
            # 归档是后台治理，不应把 updated_ts 抬到当前时刻（否则污染耗时统计/排序）
            if prev_updated is not None:
                t["updated_ts"] = prev_updated
            n += 1
        if n:
            _save(data)
    return n


@_synchronized
def set_schedule(task_id: str, schedule: dict | None) -> dict | None:
    """设置任务的定时续跑计划; schedule=None 清除。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        if schedule is None:
            t.pop("schedule", None)
        else:
            t["schedule"] = schedule
        _event_append(t, "schedule",
                      "已更新定时续跑" if schedule else "已清除定时续跑",
                      (str(schedule) if schedule else "")[:160])
        _save(data)
    return t


@_synchronized
def append_agent_run(task_id: str, agent: str, *, model: str | None = None,
                     session_title: str = "", outcome: str = "",
                     handoff_from: str = "",
                     tiers: dict | None = None) -> dict | None:
    """记录一个执行回合属于哪个执行体(跨执行体接力时保留归属)。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        runs = t.setdefault("agent_runs", [])
        if not runs and handoff_from:
            # 老任务(在 agent_runs 字段之前创建)接力时, 补一条原执行体记录,
            # 否则时间线上只剩接力后的执行体, 看不出是谁做的前几轮。
            runs.append({"agent": handoff_from, "model": t.get("model"),
                         "started_ts": t.get("created_ts") or _now(),
                         "ended_ts": _now(), "outcome": outcome or "done"})
        if runs:
            runs[-1]["ended_ts"] = _now()
            if not runs[-1].get("outcome"):
                runs[-1]["outcome"] = outcome or "done"
        _new_run = {"agent": agent, "model": model,
                    "started_ts": _now(), "outcome": "",
                    "session_title": session_title or "",
                    "handoff_from": handoff_from or ""}
        if tiers:
            _new_run["tiers"] = dict(tiers)
        runs.append(_new_run)
        del runs[:-20]
        t["active_agent"] = agent
        t["agent"] = agent
        _save(data)
    return t


@_synchronized
def set_phase(task_id: str, phase: str, label: str,
              detail: str = "") -> dict | None:
    """更新当前阶段并记一条事件, 状态本身不变。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        t["phase"] = str(phase or "")[:40]
        _event_append(t, "phase", label, detail)
        _save(data)
    return t


def latest_task_for_agent(agent: str) -> dict | None:
    best = None
    for t in _load().get("tasks", {}).values():
        if t.get("agent") == agent:
            if not best or t.get("updated_ts", 0) >= best.get("updated_ts", 0):
                best = t
    return best


# "进行中"的任务态: 正在排队/派发/执行/等待首轮开始
_ACTIVE_STATUSES = ("pending", "queued", DISPATCHING, RUNNING)


def has_other_active_task(agent: str, exclude_task_id: str = "") -> bool:
    """该执行体除 exclude_task_id 之外, 是否还有任务处在进行中?

    给跟进 worker / follow_up 的跨进程守卫用(2026-12-20 实机教训): 进程内的
    _busy 旗标看不见另一个进程(relay 守护 / 控制台桥)里正在跑的任务, 任务状态
    才是两边共享的事实。此前 worker 用 latest_task_for_agent(按 updated_ts)
    判断"最新任务在跑", 而入队操作本身会刷新本任务的 updated_ts —— 守卫被绕过。
    """
    if not agent:
        return False
    for t in _load().get("tasks", {}).values():
        if t.get("task_id") == exclude_task_id:
            continue
        a = t.get("active_agent") or t.get("agent") or ""
        if a == agent and t.get("status") in _ACTIVE_STATUSES:
            return True
    return False


def open_task_for_agent(agent: str) -> dict | None:
    """该执行体最近的**未完结**任务(可被延续/跟进的对象)。"""
    best = None
    for t in _load().get("tasks", {}).values():
        if t.get("agent") == agent and t.get("status") in OPEN_STATES:
            if not best or t.get("updated_ts", 0) >= best.get("updated_ts", 0):
                best = t
    return best


# ---------------- 意图分类(系统性判定,替代拍脑袋) ----------------

def _task_recency(t: dict) -> float:
    try:
        return float(t.get("updated_ts") or t.get("created_ts") or 0)
    except (TypeError, ValueError):
        return 0.0


def resolve_continuation(text: str, agent: str | None = None,
                         now: float | None = None) -> dict | None:
    """文本继承判定(2026-12-18): 把“继续上一个任务/接着刚才的”绑定到已有任务。

    与旧 classify_request 不同:
      · 未完结任务(queued/dispatching/running/awaiting_input)优先，窗口放宽到 24h，
        避免长任务跑过 30 分钟后再跟进被误开新任务；
      · 明确回指(“上一个任务/刚才那个/原任务”)可继续 24h 内刚 done/failed/cancelled
        的任务，仍保持“同一任务追加回合”，不新建；
      · 泛开头“继续/接着”无语义回指时，仅匹配 30 分钟内的任务，避免误吞新主题；
      · agent 仅在调用方显式点名时传入，作为过滤条件；未点名时跨执行体找最近任务。
    返回 None 表示全新任务; 否则 {task_id, task, status, agent, reason}。
    """
    t = (text or "").strip()
    if not t:
        return None
    # 2026-12-19 修正: 明确声明“新任务/换一个任务/重新开始”必须无条件断开，
    # 不能被否定式回指（“新任务，请忽略之前所有数字”）绕过而劫持旧任务。
    if _NEW_TASK_BREAK_RE.search(t):
        return None
    t_scan = _NEGATED_REF_RE.sub("", t)
    lead = bool(_CONTINUATION_LEAD_RE.search(t_scan))
    has_ref = bool(_CONTINUATION_REF_RE.search(t_scan))
    has_verb = bool(_CONTINUATION_VERB_RE.search(t_scan))
    strong_backref = bool(_CONTINUATION_BACKREF_RE.search(t_scan))
    explicit_ref = has_ref and (has_verb or strong_backref)
    if not (lead or explicit_ref):
        return None
    cur = float(now if now is not None else _now())
    items = []
    for tid, task in _load().get("tasks", {}).items():
        if not isinstance(task, dict):
            continue
        if task.get("lifecycle") == LIFECYCLE_CLOSED:
            continue
        status = task.get("status")
        if status not in (QUEUED, DISPATCHING, RUNNING, AWAITING_INPUT,
                          DONE, FAILED, CANCELLED, "paused"):
            continue
        owner = task.get("active_agent") or task.get("agent") or ""
        if agent and owner != agent:
            continue
        ts = _task_recency(task)
        if ts <= 0:
            continue
        items.append((ts, task, owner))
    if not items:
        return None
    items.sort(key=lambda x: x[0], reverse=True)
    open_cut = cur - CONTINUATION_OPEN_S
    open_tasks = [x for x in items
                  if x[1].get("status") in OPEN_STATES and x[0] >= open_cut]
    picked, reason = None, ""
    if open_tasks:
        picked, reason = open_tasks[0], "open_task"
    elif explicit_ref:
        recent = [x for x in items if x[0] >= cur - CONTINUATION_EXPLICIT_S]
        if recent:
            picked, reason = recent[0], "explicit_reference"
    elif lead:
        recent = [x for x in items if x[0] >= cur - CONTINUATION_RECENT_S]
        if recent:
            picked, reason = recent[0], "recent_task"
    if not picked:
        return None
    ts, task, owner = picked
    return {
        "task_id": task.get("task_id"),
        "task": task,
        "status": task.get("status"),
        "agent": owner,
        "reason": reason,
        "age_s": round(max(0.0, cur - ts), 1),
    }


def classify_request(text: str, agent: str) -> dict:
    """新请求系统性判定:延续已有任务 or 全新任务（统一委托 resolve_continuation）。"""
    cont = resolve_continuation(text, agent=agent)
    if cont:
        return {
            "intent": "follow_up",
            "target_task_id": cont.get("task_id"),
            "open_task_status": cont.get("status"),
            "reason": cont.get("reason"),
        }
    return {
        "intent": "new",
        "target_task_id": None,
        "open_task_status": None,
    }


# ---------------- 跟进队列(WB 忙时不打断,排队续发) ----------------

@_synchronized
def queue_follow_up(task_id: str, text: str) -> int:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return -1
        t.setdefault("follow_ups_queued", []).append(
            {"text": text[:1000], "queued_ts": _now()})
        _save(data)
    return len(t.get("follow_ups_queued", []))


@_synchronized
def pop_follow_up(task_id: str) -> str | None:
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        q = t.get("follow_ups_queued") or []
        if not q:
            return None
        item = q.pop(0)
        t["follow_ups_queued"] = q
        _save(data)
        return item.get("text")


def has_queued_follow_up(task_id: str) -> bool:
    t = get_task(task_id)
    return bool(t and t.get("follow_ups_queued"))


@_synchronized
def claim_follow_up(task_id: str, lease_seconds: float = 120.0,
                    owner_pid: int | None = None) -> dict | None:
    """领取队首跟进但先不删除(B4-37 租约): 返回 {token,text,expires_ts}。

    同一任务同时只允许一个有效租约；worker 崩溃后租约到期可由另一个 worker 重领。
    """
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return None
        q = t.get("follow_ups_queued") or []
        if not q:
            return None
        now = _now()
        lease = t.get("follow_up_lease")
        if isinstance(lease, dict):
            try:
                exp = float(lease.get("expires_ts") or 0)
            except (TypeError, ValueError):
                exp = 0.0
            if exp > now:
                return None
            t.pop("follow_up_lease", None)
        item = q[0]
        if not isinstance(item, dict):
            return None
        text = str(item.get("text") or "")
        try:
            secs = max(0.05, float(lease_seconds or 120.0))
        except (TypeError, ValueError):
            secs = 120.0
        token = secrets.token_hex(12)
        lease = {
            "token": token,
            "text": text,
            "claimed_ts": now,
            "expires_ts": now + secs,
            "owner_pid": int(owner_pid or os.getpid()),
        }
        t["follow_up_lease"] = lease
        _save(data)
        return {"token": token, "text": text, "expires_ts": lease["expires_ts"]}


@_synchronized
def ack_follow_up(task_id: str, token: str) -> bool:
    """确认跟进已处理: 只移除 token 对应的队首并清租约。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return False
        lease = t.get("follow_up_lease")
        if not isinstance(lease, dict) or str(lease.get("token") or "") != str(token or ""):
            return False
        q = t.get("follow_ups_queued") or []
        if q and isinstance(q[0], dict) and \
                str(q[0].get("text") or "") == str(lease.get("text") or ""):
            q.pop(0)
        t["follow_ups_queued"] = q
        t.pop("follow_up_lease", None)
        _save(data)
        return True


@_synchronized
def release_follow_up(task_id: str, token: str | None = None) -> bool:
    """释放租约但保留队列(忙/瞬态失败回队首复用同一条)。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return False
        lease = t.get("follow_up_lease")
        if not isinstance(lease, dict):
            return False
        if token is not None and str(lease.get("token") or "") != str(token or ""):
            return False
        t.pop("follow_up_lease", None)
        _save(data)
        return True


@_synchronized
def clear_follow_ups(task_id: str, token: str | None = None) -> bool:
    """清空排队跟进与租约；token 给定时只清自己租约对应的队列。"""
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return False
        lease = t.get("follow_up_lease")
        if token is not None:
            if not isinstance(lease, dict) or \
                    str(lease.get("token") or "") != str(token or ""):
                return False
        t["follow_ups_queued"] = []
        t.pop("follow_up_lease", None)
        _save(data)
        return True


def tasks_with_pending_follow_ups() -> list:
    """有排队跟进、且已不在执行中的任务,按 updated_ts 升序(worker 处理顺序)。

    2026-12-14: done/failed 也要能继续(同一任务追加回合) —— 旧实现只认
    awaiting_input, 历史任务入队后永远发不出去。真正执行中的任务不在此列,
    等它本轮结束后自然会进入下一轮扫描。
    """
    out = []
    for t in _load().get("tasks", {}).values():
        st = t.get("status")
        if st not in (AWAITING_INPUT, DONE, FAILED, CANCELLED):
            continue
        if t.get("lifecycle") == LIFECYCLE_CLOSED:
            continue
        if t.get("follow_ups_queued"):
            out.append(t)
    out.sort(key=lambda t: t.get("updated_ts", 0))
    return out


@_synchronized
def requeue_front(task_id: str, text: str) -> int:
    """瞬态失败回队首(worker 重试用);返回队列长度,任务不存在返回 -1。

    2026-12-20 实机: 任务被停止/归档后, worker 手里的旧跟进失败仍会 requeue,
    导致已取消任务反复重试并点击/切换旧会话, 干扰后续任务(会话抖动→连续超时)。
    已归档/已取消/已暂停的任务拒绝回队。
    """
    data = _load()
    with _lock:
        t = data["tasks"].get(task_id)
        if not t:
            return -1
        if t.get("lifecycle") == LIFECYCLE_CLOSED or \
                t.get("status") in (CANCELLED, "paused"):
            return 0
        t.setdefault("follow_ups_queued", []).insert(
            0, {"text": text[:1000], "queued_ts": _now()})
        t["updated_ts"] = _now()
        _save(data)
    return len(t.get("follow_ups_queued", []))


# ---------------- FR-C06 任务链(关联与合并显;CAS+tombstone) ----------------

@_synchronized
def create_chain(chain_id: str, title: str, first_task: str, agent: str) -> dict:
    """新任务无延续目标时自动建链;首任务入链。"""
    data = _load()
    with _lock:
        chains = data.setdefault("chains", {})
        ch = {
            "chain_id": chain_id,
            "title": (title or "")[:60],
            "status": "open",
            "created_ts": _now(),
            "updated_ts": _now(),
            "revision": 1,
            "members": [{"task_id": first_task, "agent": agent, "turn": 1,
                         "ts": _now(), "artifact_refs": []}],
            "deleted_turns": [],
        }
        chains[chain_id] = ch
        # 任务回链
        t = data["tasks"].get(first_task)
        if t:
            t["chain_id"] = chain_id
            # 组织层 v1: 链头任务属于某个 Program 时, 把 program_id 挂到链上
            _unit = t.get("unit")
            if isinstance(_unit, dict) and _unit.get("program_id"):
                ch["program_id"] = str(_unit["program_id"])[:64]
        _save(data)
    return ch


@_synchronized
def append_to_chain(chain_id: str, task_id: str, agent: str) -> tuple[bool, dict | None]:
    """延续任务归入链(带 CAS revision;冲突返回 (False, chain))。"""
    data = _load()
    with _lock:
        chains = data.setdefault("chains", {})
        ch = chains.get(chain_id)
        if not ch:
            return False, None
        ch["members"].append({"task_id": task_id, "agent": agent,
                              "turn": len(ch["members"]) + 1,
                              "ts": _now(), "artifact_refs": []})
        ch["revision"] = int(ch.get("revision") or 1) + 1
        ch["updated_ts"] = _now()
        t = data["tasks"].get(task_id)
        if t:
            t["chain_id"] = chain_id
        _save(data)
    return True, ch


def get_chain(chain_id: str) -> dict | None:
    return _load().get("chains", {}).get(chain_id)


def chain_of_task(task_id: str) -> dict | None:
    cid = (_load().get("tasks", {}).get(task_id) or {}).get("chain_id")
    return get_chain(cid) if cid else None


@_synchronized
def delete_chain_member(chain_id: str, turn: int) -> tuple[bool, dict | None]:
    """tombstone 删除:回合标删不物理删(审计可回放, DSH 精华)。"""
    data = _load()
    with _lock:
        ch = data.get("chains", {}).get(chain_id)
        if not ch:
            return False, None
        if turn not in ch.get("deleted_turns", []):
            ch.setdefault("deleted_turns", []).append(turn)
        ch["revision"] = int(ch.get("revision") or 1) + 1
        ch["updated_ts"] = _now()
        _save(data)
    return True, ch


def chains_overview(limit: int = 50) -> list:
    """全部链概览(管理台任务中心数据源):按 updated_ts 倒序。"""
    out = []
    for ch in _load().get("chains", {}).values():
        out.append({
            "chain_id": ch.get("chain_id"),
            "title": ch.get("title"),
            "status": ch.get("status"),
            "turns": len(ch.get("members", [])),
            "updated_ts": ch.get("updated_ts"),
            "revision": ch.get("revision"),
        })
    out.sort(key=lambda c: -(c.get("updated_ts") or 0))
    return out[: max(1, min(limit, 200))]


@_synchronized
def expire_stale_awaiting(hours: float = 24.0) -> int:
    """过期治理(v2.8, 2026-12-02): awaiting_input 超时自动取消, 防积压。

    分叉(需你选择)超 24h 无人响应 → 判定为用户不打算继续 → 标 cancelled
    (理由入档)。recurring worker 每轮调用。返回取消数。"""
    data = _load()
    n = 0
    cutoff = _now() - hours * 3600
    with _lock:
        for t in data.get("tasks", {}).values():
            if not isinstance(t, dict):
                continue
            if t.get("status") not in (AWAITING_INPUT, "confirm"):
                continue
            # 兼容旧版 confirm 待确认任务（无 created/updated_ts 的残留也按过期处理）
            if (t.get("updated_ts") or 0) >= cutoff:
                continue
            if t.get("status") == "confirm":
                t["status"] = CANCELLED
                t["phase"] = CANCELLED
                t["follow_ups_queued"] = []
                t.pop("follow_up_lease", None)
                t["updated_ts"] = _now()
                t["last_reply"] = ("[过期治理] 等待确认超过 %g 小时无人响应,"
                                   " 自动关闭" % hours) + \
                    " 原回复: " + (t.get("last_reply") or "")[:200]
            else:
                t["status"] = CANCELLED
                t["phase"] = CANCELLED
                t["follow_ups_queued"] = []
                t.pop("follow_up_lease", None)
                t["updated_ts"] = _now()
                t["last_reply"] = ("[过期治理] 等待选择超过 %g 小时无人响应,"
                                   " 自动关闭" % hours) + \
                    " 原回复: " + (t.get("last_reply") or "")[:200]
            # 过期关闭后不再出现在「需处理/可继续」：清掉待处理与分叉元数据
            for _k in ("needs_action", "fork_pending", "turn_result"):
                t.pop(_k, None)
            _event_append(t, "expired", "等待超时，自动关闭",
                          "超过 %g 小时无人响应" % hours)
            n += 1
        if n:
            _save(data)
    return n


@_synchronized
def expire_stale_active(hours: float = 12.0) -> int:
    """僵尸活跃任务治理(2026-12-04): running/dispatching 超 N 小时无更新
    → 服务进程早已重启(执行线程已死, 状态永远停在派发中) → 标 cancelled。
    会话卡上"⏱ 51h26m"这类异常计时即此积压的可见信号。返回清理数。"""
    data = _load()
    n = 0
    cutoff = _now() - hours * 3600
    with _lock:
        for t in data.get("tasks", {}).values():
            if not isinstance(t, dict):
                continue
            if t.get("status") not in (RUNNING, DISPATCHING, QUEUED):
                continue
            if (t.get("updated_ts") or 0) >= cutoff:
                continue
            t["status"] = CANCELLED
            t["follow_ups_queued"] = []
            t.pop("follow_up_lease", None)
            t["updated_ts"] = _now()
            t["last_reply"] = ("[过期治理] 活跃态超过 %g 小时无更新"
                               "(服务重启后残留), 自动关闭" % hours)
            n += 1
        if n:
            _save(data)
    return n


def pid_alive(pid: int) -> bool:
    """进程是否还存在(Windows 用 OpenProcess 查询; 不用 os.kill, 它在 Windows 上会终止进程)。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                # 5 = 拒绝访问(进程存在但无权限); 87 = 参数无效(进程不存在)
                return k32.GetLastError() == 5
            k32.CloseHandle(h)
            return True
        except Exception:
            return True         # 无法确认时保守地当作存活
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True


def orphan_active() -> list:
    """归属进程已不存在的活跃任务(running/dispatching/queued/pending)。

    2026-12-20: 桥重启时只清理“超过 15 分钟”的活跃任务, 重启前刚开跑的任务会永远
    停在 running(没有任何周期清扫会再碰它)。任务记录带 owner_pid 后可以精确判断:
    执行线程随进程而死, 归属进程不在了就一定是孤儿, 与时间无关, 也不会误伤
    其它存活进程(如 relay)正在执行的任务。
    """
    out = []
    me = os.getpid()
    for tid, t in _load().get("tasks", {}).items():
        if not isinstance(t, dict):
            continue
        if t.get("status") not in (RUNNING, DISPATCHING, QUEUED, "pending"):
            continue
        opid = t.get("owner_pid")
        if isinstance(opid, int) and not isinstance(opid, bool) \
                and opid > 0 and opid != me and not pid_alive(opid):
            out.append(tid)
    return out


def orphan_recovery() -> dict:
    """B4-37: 给每个孤儿任务判定恢复类型(safe_resume / unknown)。

    unknown 表示任务已进入执行或已有部分输出，无法确认外部副作用是否完成；
    启动清理默认置 paused + recovery_state，等待用户“一键核查/继续”，不自动重跑。
    """
    out = {}
    data = _load()
    for tid in orphan_active():
        t = data.get("tasks", {}).get(tid) or {}
        has_output = bool(
            t.get("last_reply") or t.get("turns_detail")
            or t.get("reply_artifact") or t.get("reply_artifacts")
        )
        runs = t.get("agent_runs") or []
        phase = str(t.get("phase") or "")
        dispatched = phase in ("preparing", "waiting_reply", "running",
                               "replying", "comparing", "reviewing")
        if has_output or len(runs) > 1 or dispatched:
            out[tid] = {
                "state": "unknown",
                "reason": "任务已进入执行或已有部分输出，无法确认副作用是否完成",
            }
        else:
            out[tid] = {
                "state": "safe_resume",
                "reason": "尚未进入执行/无部分输出，可安全恢复",
            }
    return out


@_synchronized
def park_orphan_unknown(task_id: str, label: str, reason: str) -> dict | None:
    """原子地把状态未知的孤儿任务置 paused + recovery_state + 事件(B4-37)。"""
    data = _load()
    with _lock:
        t = data.get("tasks", {}).get(task_id)
        if not isinstance(t, dict):
            return None
        if t.get("lifecycle") == LIFECYCLE_CLOSED:
            return t
        t["status"] = "paused"
        t["phase"] = "paused"
        t["follow_ups_queued"] = []
        t.pop("follow_up_lease", None)
        t["recovery_state"] = {
            "state": "unknown",
            "reason": reason or "",
            "action": "verify",
            "ts": _now(),
            "source": "startup_cleanup",
        }
        _event_append(t, "recovery", label, reason or "")
        _save(data)
        return t


@_synchronized
def mark_recovery_state(task_id: str, state: str, reason: str = "",
                         action: str = "") -> dict | None:
    data = _load()
    with _lock:
        t = data.get("tasks", {}).get(task_id)
        if not isinstance(t, dict):
            return None
        t["recovery_state"] = {
            "state": state, "reason": reason or "", "action": action or "",
            "ts": _now(), "source": "startup_cleanup",
        }
        _save(data)
        return t


@_synchronized
def reclassify_task_errors(reclassify_fn, apply: bool = False) -> dict:
    """在跨进程事务内重判任务错误码，避免启动回填覆盖并发写入。"""
    out = {"applied": bool(apply), "tasks": [], "still_unknown": []}
    data = _load()
    n = 0
    with _lock:
        for tid, t in (data.get("tasks") or {}).items():
            cur = t.get("error") if isinstance(t, dict) else None
            new = reclassify_fn(cur)
            if new is None:
                if isinstance(cur, dict) and cur.get("code") == "UNKNOWN":
                    out["still_unknown"].append({
                        "task_id": tid, "agent": t.get("agent"),
                        "raw": cur.get("raw")})
                continue
            out["tasks"].append({"task_id": tid, "agent": t.get("agent"),
                                 "raw": cur.get("raw"), "code": new["code"]})
            if apply:
                t["error"] = new
                n += 1
        if n:
            _save(data)
    return out


@_synchronized
def cancel_tasks(task_ids, label: str, note: str = "") -> int:
    """把指定任务置为 cancelled(保留原回复, 只追加事件)。返回实际关闭数。"""
    want = {str(x) for x in (task_ids or [])}
    if not want:
        return 0
    data = _load()
    n = 0
    with _lock:
        for tid in want:
            t = data.get("tasks", {}).get(tid)
            if not isinstance(t, dict):
                continue
            if t.get("status") not in (RUNNING, DISPATCHING, QUEUED, "pending"):
                continue
            t["status"] = CANCELLED
            t["phase"] = CANCELLED
            t["follow_ups_queued"] = []
            t.pop("follow_up_lease", None)
            t["updated_ts"] = _now()
            _event_append(t, "expired", str(label)[:120], str(note)[:300])
            n += 1
        if n:
            _save(data)
    return n
