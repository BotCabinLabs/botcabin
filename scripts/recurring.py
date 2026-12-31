# -*- coding: utf-8 -*-
"""recurring.py —— 周期性 agent 任务(主动循环 MVP, Instinct 借鉴 F-1)。

数据: data/recurring.json
  [{"id","text","agent","interval_min","enabled","last_run_ts"}]

用法:
  python scripts/recurring.py add <id> --agent workbuddy --interval 60
        --text "每天检查…"(interval 分钟;任务 id 自动加时间戳防重)
  python scripts/recurring.py list
  python scripts/recurring.py enable <id> | disable <id> | remove <id>
  python scripts/recurring.py due                 # 查看哪些到期(调试)

运行: relay.py 主线程里 start_worker() 已接线(每 30s 检查一次);
到期即 ar.deliver(task_id="rec-<id>-<时间戳>", ...)。
"""
from __future__ import annotations

import itertools
import json
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "recurring.json"
FIRED = ROOT / "data" / "recurring_fired.json"
# 风控冻结(2026-11-30 自 magpie-workbuddy-tasks 吸收): 上游 403/11140 =
# 风控信号, 立即冻结该 agent 的周期派发(默认 24h), 避免升级为账号风险
FREEZE_FILE = ROOT / "data" / "recurring_freeze.json"
GLOBAL_THROTTLE_S = 1.0  # 全局派发最小间隔(上游限速安全)
# 2026-12-26: 「客户端已在运行但无调试口」(running_not_ready/already_running) 不会
# 自愈, 最多重试 3 次后当天停止探测(旧逻辑按最长 15min 退避整天重试; 12-25 实测
# 豆包 24h 失败 15 次)。用户重新打开应用/手动签到仍会走 clear_checkin_retry 解除。
CHECKIN_RUNNING_NOT_READY_MAX_RETRIES = 3
# 2026-12-27: 豆包/豆包工作上游返回 710010702「系统错误」(not_checked_all_queries)
# 属临时性上游/账号侧拒绝：30 分钟后有界重试 2 次，避免当天无限空转，也不放弃偶发恢复。
CHECKIN_UPSTREAM_ERR_MAX_RETRIES = 2
CHECKIN_UPSTREAM_RETRY_DELAY_S = 1800.0

_lock = threading.RLock()
_tmp_seq = itertools.count(1)


def _atomic_write_json(path: Path, obj, indent=None) -> None:
    """原子写 JSON(Windows os.replace 被并发读取撞到 WinError 5 时短重试)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.%d.%d.tmp" % (
        path.name, os.getpid(), threading.get_ident(), next(_tmp_seq)))
    try:
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=indent),
                       encoding="utf-8")
        for i in range(8):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if i == 7:
                    raise
                time.sleep(0.02 * (i + 1))
            except OSError:
                if i == 7:
                    raise
                time.sleep(0.02 * (i + 1))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _read_json(path: Path, default):
    """读 JSON, 兼容 UTF-8 BOM。

    2026-12-13 实测: Windows 记事本/PowerShell 的 Set-Content -Encoding utf8
    都会写 BOM, 而 `utf-8` 解码器不剥 BOM → json.loads 报
    "Unexpected UTF-8 BOM" → 这里原来直接 return [] → **签到静默不跑**。
    用户手改配置是最常见的操作, 所以必须兼容。
    """
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def load() -> list:
    return _read_json(DATA, [])


def save(items: list) -> None:
    with _lock:
        _atomic_write_json(DATA, items, indent=1)


def _fired() -> set:
    return set(_read_json(FIRED, []))


def _mark_fired(key: str) -> None:
    if not key:
        return
    with _lock:
        f = _fired()
        f.add(key)
        _atomic_write_json(FIRED, sorted(f)[-500:], indent=0)


def _unmark_fired(key: str) -> None:
    if not key:
        return
    with _lock:
        f = _fired()
        if key in f:
            f.discard(key)
            _atomic_write_json(FIRED, sorted(f)[-500:], indent=0)


def _claim_window(key: str) -> bool:
    """跨进程原子认领窗口：返回 True 表示本进程抢到；已认领/被占用返回 False。"""
    if not key:
        return False
    h = None
    try:
        import desk_lock
        h = desk_lock.try_file_lock(FIRED.with_name(FIRED.name + ".claim.lock"))
        if h is None:
            return False
        with _lock:
            f = _fired()
            if key in f:
                return False
            f.add(key)
            _atomic_write_json(FIRED, sorted(f)[-500:], indent=0)
        return True
    except Exception:
        with _lock:
            f = _fired()
            if key in f:
                return False
            f.add(key)
            _atomic_write_json(FIRED, sorted(f)[-500:], indent=0)
            return True
    finally:
        if h not in (None, True):
            try:
                import desk_lock
                desk_lock.release_file_lock(h)
            except Exception:
                pass


def _frozen(agent: str | None) -> str | None:
    d = _read_json(FREEZE_FILE, None)
    if not isinstance(d, dict):
        return None
    if d.get("until", 0) < time.time():
        return None
    if d.get("agent") in (None, agent):
        return d.get("reason", "risk-control")
    return None


def freeze(agent: str | None, reason: str, hours: float = 24.0) -> None:
    FREEZE_FILE.parent.mkdir(parents=True, exist_ok=True)
    FREEZE_FILE.write_text(json.dumps(
        {"agent": agent, "reason": reason[:120],
         "until": time.time() + hours * 3600}, ensure_ascii=False),
        encoding="utf-8")


def _wkey(it: dict, now: float) -> str | None:
    """当天窗口键(已到点[含确定性错峰]且当日未触发)或 None。
    windows=["09:01","21:01"], jitter_min=错峰分钟(确定性 hash, 每日同偏移)。"""
    wins = it.get("windows")
    if not wins:
        return None
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    import hashlib
    jitter_s = int(it.get("jitter_min", 0)) * 60
    for w in wins:
        try:
            hh, mm = w.split(":")
            t = time.strptime("%s %s" % (day, w), "%Y-%m-%d %H:%M")
            wt = time.mktime(t)
        except ValueError:
            continue
        key = "%s:%s:%s" % (it["id"], day, w)
        due_at = wt
        if jitter_s:
            h = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
            due_at = wt + (h % jitter_s)
        if now >= due_at and key not in _fired():
            return key
    return None


def due_items(now: float | None = None) -> list:
    """到期清单。两种模式(2026-11-30 调度策略自 workbuddy-tasks 吸收):
    interval 模式: now-last_run >= interval_min;
    windows 模式: 当日窗口到点且该窗口当日未触发(北京时间,每天一次)。
    """
    now = now or time.time()
    out = []
    for it in load():
        if not it.get("enabled"):
            continue
        try:
            if float(it.get("retry_after_ts") or 0) > now:
                continue
        except (TypeError, ValueError):
            pass
        if it.get("windows"):
            if _wkey(it, now):
                out.append(it)
        elif now - (it.get("last_run_ts") or 0) >= it.get("interval_min", 60) * 60:
            out.append(it)
    return out


_last_dispatch_ts = 0.0


CHECKIN_LOG = ROOT / "data" / "checkin_log.json"
CHECKIN_SPECS = [
    ("workbuddy", "WorkBuddy",
     "每日签到领积分；接口通道，不占用聊天额度"),
    ("trae", "Trae CN",
     "每日签到 +100 积分；客户端原生 IPC 通道"),
    ("doubao", "豆包",
     "每日签到领额度奖励；后台静默执行，未打开时最小化唤醒自动补签"),
    ("doubaowork", "豆包工作",
     "每日签到领 200 额度；后台静默执行，未打开时最小化唤醒自动补签"),
]


def _log_checkin(agent: str, result: dict) -> None:
    """签到结果台账(控制台/排障读取口), 只留最近 60 条；原子写并保护今日最新记录。"""
    now_ts = time.time()
    entry = {"agent": agent, "ts": now_ts,
             "ok": bool(result.get("ok")),
             "already": bool(result.get("already")),
             "via": result.get("via") or result.get("clicked") or "ui",
             "detail": {k: result[k] for k in
                        ("date", "streak", "reward", "credit", "credits",
                        "after", "note", "error", "err", "code", "msg",
                        "woke", "launched", "restarted",
                        "foreground_assist", "foreground_after",
                        "wake_seconds", "skip_reason", "launch_left_running")

                        if k in result}}
    with _lock:
        log = _read_json(CHECKIN_LOG, [])
        if not isinstance(log, list):
            log = []
        log.append(entry)
        keep = log[-60:]
        today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
        latest_today = {}
        for e in log:
            if not isinstance(e, dict):
                continue
            try:
                day = time.strftime("%Y-%m-%d", time.localtime(
                    float(e.get("ts") or 0)))
            except (TypeError, ValueError):
                continue
            if day == today and e.get("agent"):
                latest_today[str(e.get("agent"))] = e
        keep_ids = {id(x) for x in keep}
        extras = [e for e in latest_today.values() if id(e) not in keep_ids]
        if extras:
            keep = keep + extras
        _atomic_write_json(CHECKIN_LOG, keep, indent=1)


def list_jobs(include_checkin: bool = True) -> list[dict]:
    """自动化页/API 用：列出周期任务（脱敏字段投影，不返回内部锁/临时字段）。"""
    out = []
    for x in load():
        if not isinstance(x, dict) or not x.get("id"):
            continue
        iid = str(x.get("id"))
        if iid.startswith("checkin-") and not include_checkin:
            continue
        out.append({
            "id": iid,
            "text": str(x.get("text") or "")[:500],
            "agent": str(x.get("agent") or ""),
            "enabled": bool(x.get("enabled", True)),
            "interval_min": x.get("interval_min"),
            "windows": list(x.get("windows") or []),
            "jitter_min": x.get("jitter_min"),
            "auto_wake": bool(x.get("auto_wake", True)),
            "last_run_ts": float(x.get("last_run_ts") or 0),
            "runs": int(x.get("runs") or 0),
            "retry_count": int(x.get("retry_count") or 0),
            "retry_after_ts": float(x.get("retry_after_ts") or 0),
            "last_retry_reason": str(x.get("last_retry_reason") or "")[:120],
            "last_error": str(x.get("last_error") or "")[:120],
            "user_choice": bool(x.get("user_choice")),
            "is_checkin": iid.startswith("checkin-"),
        })
    return out


def set_job_enabled(job_id: str, enabled: bool) -> dict:
    """启用/停用周期任务（checkin-* 走 checkin-prefs，不在此处改）。"""
    jid = str(job_id or "").strip()
    if not jid:
        raise ValueError("缺少任务 id")
    if jid.startswith("checkin-"):
        raise ValueError("签到开关请在签到设置中管理")
    items = load()
    want = bool(enabled)
    for x in items:
        if str(x.get("id") or "") == jid:
            x["enabled"] = want
            if want:
                x.pop("retry_after_ts", None)
                x.pop("retry_count", None)
            save(items)
            return next((j for j in list_jobs() if j["id"] == jid), {"id": jid, "enabled": want})
    raise ValueError("周期任务不存在: %s" % jid)


def checkin_policy_path() -> Path:
    return DATA.with_name("checkin_policy.json")


def get_checkin_policy() -> dict:
    """自动签到修复策略（显式 opt-in，默认关闭；与 DATA 同目录便于测试隔离）。"""
    raw = _read_json(checkin_policy_path(), {})
    if not isinstance(raw, dict):
        raw = {}
    return {
        "auto_restart": bool(raw.get("auto_restart")),
        "foreground_fallback": bool(raw.get("foreground_fallback")),
    }


def set_checkin_policy(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("签到策略格式错误")
    cur = get_checkin_policy()
    for k in ("auto_restart", "foreground_fallback"):
        if k in payload:
            cur[k] = bool(payload.get(k))
    with _lock:
        _atomic_write_json(checkin_policy_path(), cur, indent=1)
    return cur


def _clean_windows(raw) -> list:
    out = []
    if isinstance(raw, str):
        raw = [x for x in raw.replace("，", ",").split(",")]
    if isinstance(raw, (list, tuple)):
        for x in raw:
            s = str(x or "").strip()
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
            if not m:
                continue
            hh, mm = int(m.group(1)), int(m.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                out.append("%02d:%02d" % (hh, mm))
    return sorted(set(out))


def save_job(payload: dict) -> dict:
    """新建/编辑自定义周期任务（checkin-* 不允许在此编辑/删除）。"""
    if not isinstance(payload, dict):
        raise ValueError("周期任务格式错误")
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ValueError("任务说明不能为空")
    if len(text) > 500:
        raise ValueError("任务说明最多 500 字")
    agent = str(payload.get("agent") or "").strip().lower()[:40]
    if not agent or not re.fullmatch(r"[a-z0-9][a-z0-9_\-]*", agent):
        raise ValueError("请选择执行体")
    windows = _clean_windows(payload.get("windows"))
    raw_interval = payload.get("interval_min")
    if windows:
        kind = "windows"
        interval = 1440
    else:
        if raw_interval in (None, ""):
            raise ValueError("请填写运行间隔分钟，或每天运行时间")
        try:
            interval = float(raw_interval)
        except (TypeError, ValueError):
            raise ValueError("间隔分钟必须是大于 0 的数字")
        if not (interval > 0) or interval > 43200:
            raise ValueError("间隔分钟需在 1–43200 之间")
        interval = int(interval) if float(interval).is_integer() else interval
        kind = "interval"
    jid = str(payload.get("id") or "").strip()
    if jid.startswith("checkin-"):
        raise ValueError("签到开关请在「每日自动签到」中管理")
    items = load()
    existing = next((x for x in items if str(x.get("id") or "") == jid), None) if jid else None
    if jid and not existing:
        raise ValueError("周期任务不存在: %s" % jid)
    if existing:
        cur = existing
        cur["text"] = text
        cur["agent"] = agent
        cur["interval_min"] = interval
        cur["windows"] = windows if windows else []
        cur["enabled"] = bool(payload.get("enabled", cur.get("enabled", True)))
        cur.pop("retry_after_ts", None)
        cur.pop("retry_count", None)
    else:
        token = "job_" + uuid.uuid4().hex[:8]
        cur = {
            "id": token,
            "text": text,
            "agent": agent,
            "interval_min": interval,
            "enabled": bool(payload.get("enabled", True)),
            "windows": windows if windows else [],
            "last_run_ts": 0,
            "runs": 0,
            "user_choice": True,
        }
        items.append(cur)
    save(items)
    return next((j for j in list_jobs() if j["id"] == (existing or cur)["id"]), {})


def delete_job(job_id: str) -> dict:
    jid = str(job_id or "").strip()
    if not jid:
        raise ValueError("缺少任务 id")
    if jid.startswith("checkin-"):
        raise ValueError("签到集成项不可删除")
    items = load()
    kept = [x for x in items if str(x.get("id") or "") != jid]
    if len(kept) == len(items):
        raise ValueError("周期任务不存在: %s" % jid)
    save(kept)
    return {"id": jid, "deleted": True}


def auto_wake_allowed() -> bool:
    """自动唤醒签到总开关（默认开；可用环境变量关闭，便于离线/排障）。"""
    v = str(os.environ.get("BOTCABIN_AUTO_WAKE_CHECKIN", "1")).strip().lower()
    return v not in ("0", "false", "off", "no", "disable")


def dispatch_due(now: float | None = None, allow_wake: bool = False) -> list:
    """到期即派发(worker 线程调用);返回派发 task_id 列表。

    签到直连通道(2026-12-01): id 以 checkin- 开头的任务不走聊天派发
    (零额度零思考时间), 直接 ui_checkin(接口型优先, UI 点击兜底),
    结果记 checkin_log + health 台账。聊天派发保留给普通任务。
    beta.4 新增 allow_wake(worker=True): 客户端未运行且已安装+登录确认时
    最小化拉起后再签（checkin_wake），不在默认调用里启用以免离线/排障误拉起。
    风控三件套(自 workbuddy-tasks 吸收): ①全局 ≥1s 节流 ②风控冻结期
    全部跳过 ③派发后记 fired/last_run 防重。
    """
    global _last_dispatch_ts
    import agent_router as ar
    sent = []
    for it in due_items(now):
        agent = it.get("agent") or None
        fz = _frozen(agent)
        if fz:
            if it.get("windows"):
                _mark_fired(_wkey(it, now) or "")
            continue
        # 窗口模式: 跨进程原子认领窗口后再派发；已被另一进程认领则跳过。
        wkey = None
        if it.get("windows"):
            wkey = _wkey(it, now or time.time())
            if not wkey or not _claim_window(wkey):
                continue
        elif now is None:
            now = time.time()
        gap = time.time() - _last_dispatch_ts
        if gap < GLOBAL_THROTTLE_S:
            time.sleep(GLOBAL_THROTTLE_S - gap)
        _last_dispatch_ts = time.time()
        stamp = time.strftime("%Y%m%d-%H%M")
        if it["id"].startswith("checkin-"):
            # 专用通道: 接口型/IPC/UI 点击(零额度、零聊天)。
            r = {"ok": False, "error": "no_agent"}
            try:
                import desk_lock
                import ui_checkin as uc
                # 定时签到用安静模式(不抢用户焦点)并占用桌面锁, 不与任务并发；
                # 短等待避免长任务占桌时 worker 被阻塞 30s；超时按可重试处理。
                with desk_lock.hold(agent, timeout=5.0):
                    r = uc.ui_checkin(agent, quiet=True)
                    _err0 = str(r.get("error") or r.get("err")
                                or r.get("reason") or "").lower()
                    _policy = get_checkin_policy()
                    _assist = ((agent in ("doubao", "doubaowork"))
                               and (_policy.get("auto_restart")
                                    or _policy.get("foreground_fallback")))
                    _stale_markers = (
                        "not_checked_all_queries", "get_fail_all_queries",
                        "710010702", "no_alice_entries", "bad_json", "empty",
                        "no_window", "clicked_but_unconfirmed",
                        "ui_click_no_effect", "running_not_ready",
                        "not_running")
                    _wake_ok = (allow_wake and auto_wake_allowed()
                                and bool(it.get("auto_wake", True))
                                and not r.get("ok")
                                and ("not_running" in _err0
                                     or "quiet_unsupported" in _err0
                                     or (_assist and any(m in _err0
                                                         for m in _stale_markers))))
                    if _wake_ok:
                        try:
                            import checkin_wake as _cw
                            r = _cw.wake_and_checkin(agent)
                        except Exception as _we:
                            r = {"ok": False, "woke": False, "launched": False,
                                 "error": "wake_exc:%s" % str(_we)[:120],
                                 "detail": r}
            except Exception as e:
                r = {"ok": False, "error": str(e)[:120]}
            if not r.get("ok"):
                # 2026-12-06 修正: 聊天兜底不能作为签到成功证据 —— 执行体
                # 回一句"抱歉/学习中"也会被 deliver 判 ok, 造成台账假阳性。
                # 签到只认专用通道(API/IPC)的服务端终态; 失败如实落账,
                # 不再自动烧一轮 LLM。用户可从控制台看到原因并手动处理。
                dedicated = r
                _flat = {}
                if isinstance(dedicated, dict):
                    for _k in ("woke", "launched", "wake_seconds",
                               "skip_reason", "launch_left_running",
                               "code", "err", "restarted",
                               "foreground_assist", "foreground_after"):
                        if _k in dedicated:
                            _flat[_k] = dedicated[_k]
                    _det = dedicated.get("detail")
                    if isinstance(_det, dict):
                        for _k in ("woke", "launched", "wake_seconds",
                                   "skip_reason", "launch_left_running",
                                   "restarted", "foreground_assist"):
                            if _k not in _flat and _k in _det:
                                _flat[_k] = _det[_k]
                r = {"ok": False, "via": "dedicated_failed",
                     "error": str(dedicated.get("error")
                                  or dedicated.get("err")
                                  or dedicated.get("reason")
                                  or "checkin failed")[:160],
                     "detail": dedicated, **_flat}
            _log_checkin(agent, r)
            try:
                import agent_errors as ae
                ae.record_health(agent, bool(r.get("ok")),
                                 str(r.get("error") or "checkin ok"),
                                 source="checkin")
            except Exception:
                pass
            sent.append("direct:%s:%s" % (it["id"],
                                          "ok" if r.get("ok") else "fail"))
            # 2026-12-16: 客户端没开导致 quiet 签到失败时, 不能把当天窗口
            # 永久记为已触发; 撤回 fired 并 60s 后重试，等用户打开应用后
            # 自动补签(否则 Trae/豆包 打开后也不会再签)。
            err_txt = str(r.get("error") or "").lower()
            upstream_err = any(k in err_txt for k in (
                "not_checked_all_queries", "get_fail_all_queries", "710010702"))
            retryable = (not r.get("ok") and any(
                k in err_txt for k in (
                    "not_running", "quiet_unsupported", "login_required",
                    "login_unknown", "launch_failed", "launch_not_ready",
                    "running_not_ready", "desk_busy", "desk_lock",
                    "restart_failed", "foreground_exc",
                    "等待桌面锁", "桌面锁")))
            # 2026-12-26: running_not_ready(已在运行无调试口) 不会自愈, 有界重试;
            # 超限后不撤回 fired, 当天不再每 15 分钟空转。
            if retryable and "running_not_ready" in err_txt:
                if int(it.get("retry_count") or 0) >= CHECKIN_RUNNING_NOT_READY_MAX_RETRIES:
                    retryable = False
            # 2026-12-27: 上游 710010702 系统错误有界重试 2 次（30min 间隔）
            upstream_retry = (not r.get("ok")) and upstream_err
            if upstream_retry and int(it.get("retry_count") or 0) >= CHECKIN_UPSTREAM_ERR_MAX_RETRIES:
                upstream_retry = False
            retryable = retryable or upstream_retry
            if retryable and wkey:
                _unmark_fired(wkey)
            attempt_ts = time.time()
            if (not r.get("ok")) and not retryable:
                # 自动路径最终失败（重试耗尽或不可重试）：只提醒一次，说明下一步怎么做，
                # 不再让用户面对静默失败。文案为静态标签，经 tray_notify 统一脱敏/限频。
                try:
                    import tray_notify
                    _lbl = next((l for a, l, _n in CHECKIN_SPECS
                                 if a == agent), agent)
                    _day = time.strftime("%Y-%m-%d", time.localtime(attempt_ts))
                    tray_notify.push(
                        "needs_action",
                        "BotCabin · %s 今日自动签到未完成" % _lbl,
                        "可在应用内手动签到后，到执行体页点「我已手动签到」；"
                        "或点「签到」按提示重启应用并签到。",
                        task_id="checkin-%s-%s-failed" % (agent, _day),
                        status="failed")
                except Exception:
                    pass
            items = load()
            for x in items:
                if x.get("id") == it["id"]:
                    x["last_run_ts"] = attempt_ts
                    if retryable:
                        # 退避: 60s → 120s → 240s → 480s → 最长 15min, 避免
                        # 客户端整天没开时每 60s 反复探测/刷失败日志;
                        # 上游系统错误使用 30min 固定起步退避;
                        # 用户点「打开应用」会 clear_checkin_retry 立即触发。
                        prev_n = int(x.get("retry_count") or 0)
                        delay = min(900, 60 * (2 ** min(prev_n, 4)))
                        if upstream_err:
                            delay = max(delay, CHECKIN_UPSTREAM_RETRY_DELAY_S)
                        x["retry_after_ts"] = attempt_ts + delay
                        x["retry_count"] = prev_n + 1
                        x["last_retry_reason"] = (r.get("error") or r.get("err")
                                                  or ("upstream_system_error" if upstream_err else "not_running"))
                    else:
                        x.pop("retry_after_ts", None)
                        x.pop("retry_count", None)
                        x.pop("last_retry_reason", None)
                        x.setdefault("runs", 0)
                        x["runs"] += 1
            save(items)
            continue
        tid = "rec-%s-%s-%d" % (it["id"], stamp, int(now or time.time()) % 1000)
        res = None
        try:
            res = ar.deliver(tid, it["text"], agent=agent, source="recurring")
        except Exception as e:
            res = {"ok": False, "speak": "执行失败:%s" % str(e)[:200]}
        ok = bool(isinstance(res, dict) and res.get("ok"))
        err = None
        if not ok:
            msg = (res.get("speak") if isinstance(res, dict) else "") or "执行失败"
            try:
                import agent_errors as _ae
                err = _ae.classify(msg)
            except Exception:
                err = {"code": "UNKNOWN"}
        attempt_ts = time.time()
        with _lock:
            items = load()
            for x in items:
                if x.get("id") == it["id"]:
                    x["last_run_ts"] = attempt_ts
                    if ok:
                        x.pop("retry_after_ts", None)
                        x.pop("retry_count", None)
                        x.pop("last_retry_reason", None)
                        x.pop("last_error", None)
                        x.setdefault("runs", 0)
                        x["runs"] += 1
                    else:
                        # 失败不计入 runs（保证 max_runs 不被失败耗尽），按错误码退避，
                        # 避免额度耗尽/限流时每个周期反复空跑。
                        code = (err or {}).get("code") or "UNKNOWN"
                        prev_n = int(x.get("retry_count") or 0)
                        if code in ("QUOTA_EXHAUSTED", "LOGIN_WALL", "CREDENTIALS_MISSING"):
                            base = 1800.0
                        elif code == "RATE_LIMITED":
                            base = 300.0
                        else:
                            base = 120.0
                        delay = min(6 * 3600.0, base * (2 ** min(prev_n, 4)))
                        x["retry_after_ts"] = attempt_ts + delay
                        x["retry_count"] = prev_n + 1
                        x["last_retry_reason"] = code
                        x["last_error"] = str((res or {}).get("speak") or "")[:200] if isinstance(res, dict) else ""
                        if wkey:
                            _unmark_fired(wkey)
            save(items)
        if ok:
            sent.append(tid)
        else:
            try:
                import telemetry
                telemetry.notify("BotCabin · 周期任务未投递",
                                 "%s: %s" % ((err or {}).get("label") or "失败",
                                             ((err or {}).get("hint") or "")[:60]))
            except Exception:
                pass
    return sent


def detect_wb_plugin_daemons() -> dict:
    """探测本机是否跑着社区 WorkBuddy 收益插件后台(tasks:4390 / plus:3439)。

    共存原则(用户定则"直接上手缩短周期"): 检测到即让路——recurring 不重复
    调度 WB 收益任务,控制台可直链其看板。
    """
    import socket
    out = {}
    for port, name in ((4390, "magpie-workbuddy-tasks"),
                       (3439, "magpie-workbuddy-plus")):
        try:
            s = socket.socket()
            s.settimeout(0.5)
            s.connect(("127.0.0.1", port))
            s.close()
            out[name] = "http://127.0.0.1:%d" % port
        except Exception:
            pass
    return out


def task_schedules_due(now: float | None = None) -> list:
    """到期的任务级定时续跑(任务自身 schedule 字段)。"""
    import task_state as ts
    now = time.time() if now is None else float(now)
    out = []
    for t in ts.tasks_snapshot():
        sched = t.get("schedule") or {}
        if not isinstance(sched, dict) or not sched.get("enabled"):
            continue
        if t.get("lifecycle") == ts.LIFECYCLE_CLOSED:
            continue
        try:
            due = float(sched.get("next_run_ts") or 0)
        except Exception:
            due = 0
        if due and due <= now:
            out.append(t)
    out.sort(key=lambda x: float((x.get("schedule") or {}).get("next_run_ts") or 0))
    return out


def dispatch_task_schedules(now: float | None = None) -> list:
    """到期的任务级定时续跑: 入跟进队列(FIFO), 受预算/最多次数约束。"""
    import task_state as ts
    import agent_router as ar
    now = time.time() if now is None else float(now)
    sent = []
    for t in task_schedules_due(now):
        tid = t.get("task_id") or ""
        sched = dict(t.get("schedule") or {})
        if not tid or not sched:
            continue
        # 预算检查: 超限暂停任务并停用定时计划
        why = ts.budget_exceeded(tid)
        if why:
            ts.pause_for_budget(tid, why)
            sched["enabled"] = False
            sched["state"] = "budget_paused"
            sched["updated_ts"] = now
            ts.set_schedule(tid, sched)
            try:
                import tray_notify
                tray_notify.push("needs_action", "BotCabin · 定时续跑已暂停",
                                 "预算已达上限：" + why, task_id=tid,
                                 status="paused")
            except Exception:
                pass
            continue
        if t.get("status") == ts.CANCELLED:
            sched["enabled"] = False
            sched["state"] = "stopped"
            sched["updated_ts"] = now
            ts.set_schedule(tid, sched)
            continue
        # 最多次数检查
        if sched.get("max_runs") is not None and \
                int(sched.get("runs") or 0) >= int(sched["max_runs"]):
            sched["enabled"] = False
            sched["state"] = "finished"
            sched["updated_ts"] = now
            ts.set_schedule(tid, sched)
            continue
        # 本轮还在执行/暂停时先等
        if t.get("status") in (ts.QUEUED, ts.DISPATCHING, ts.RUNNING, "paused"):
            continue
        agent = t.get("active_agent") or t.get("agent") or ""
        # 执行体近期已知账号级阻塞(额度耗尽/限流/登录墙)时暂停定时续跑，
        # 不把定时计划变成反复空撞的失败循环。
        try:
            import agent_errors as _ae
            _blk = _ae.known_block(agent, ttl_s=600.0)
        except Exception:
            _blk = None
        if _blk:
            sched["enabled"] = False
            sched["state"] = "error_paused"
            sched["last_error"] = str(_blk.get("code") or "")[:40]
            sched["updated_ts"] = now
            ts.set_schedule(tid, sched)
            try:
                ts.add_event(tid, "schedule", "定时续跑已暂停",
                             "%s：%s" % (_blk.get("label") or _blk.get("code") or "执行体不可用",
                                         _blk.get("hint") or ""))
                import tray_notify
                tray_notify.push("needs_action", "BotCabin · 定时续跑已暂停",
                                 "执行体 %s 当前不可用：%s" % (
                                     agent, _blk.get("label") or _blk.get("code")),
                                 task_id=tid, status="paused")
            except Exception:
                pass
            continue
        latest = ts.latest_task_for_agent(agent) if agent else None
        if latest and latest.get("task_id") != tid and \
                latest.get("status") in (ts.QUEUED, ts.DISPATCHING, ts.RUNNING):
            continue
        text = str(sched.get("text") or "继续完成剩余部分。").strip()[:500]
        n = ts.queue_follow_up(tid, text)
        if n is None or (isinstance(n, int) and n < 0):
            continue
        sched["runs"] = int(sched.get("runs") or 0) + 1
        sched["last_run_ts"] = now
        try:
            import schedule_text as _st
            sched["next_run_ts"] = _st.next_run_ts(sched, now)
        except Exception:
            sched["next_run_ts"] = now + float(sched.get("interval_min") or 1) * 60
        sched["state"] = "active"
        if sched.get("max_runs") is not None and \
                sched["runs"] >= int(sched["max_runs"]):
            sched["enabled"] = False
            sched["state"] = "finished"
        ts.set_schedule(tid, sched)
        try:
            ts.add_event(tid, "schedule", "定时续跑已排队", text[:120])
        except Exception:
            pass
        try:
            ar.kick_follow_up_worker()
        except Exception:
            pass
        sent.append(tid)
    return sent


class RecurringWorker(threading.Thread):
    """周期检查线程(每 30s);relay 守护里启动。"""

    def __init__(self, interval: float = 30.0):
        super().__init__(daemon=True, name="recurring-worker")
        self.interval = interval
        self._stop = threading.Event()

    def run(self) -> None:
        from cdp_driver import _dbg
        while not self._stop.is_set():
            if self._stop.wait(self.interval):
                break
            try:
                # v2.8 过期治理(2026-12-02): awaiting 超 24h 自动取消防积压
                import task_state as _ts
                _n = _ts.expire_stale_awaiting(24.0)
                if _n:
                    _dbg("expire_stale_awaiting: %d cancelled" % _n)
                try:
                    import task_queue as _tq
                    _nq = _tq.expire_stale_confirm(24.0)
                    if _nq:
                        _dbg("expire_stale_confirm: %d closed" % _nq)
                except Exception:
                    pass
            except Exception:
                pass
            try:
                # beta.4: 生产 worker 允许在已安装+已登录时最小化唤醒客户端签到
                for tid in dispatch_due(allow_wake=True):
                    _dbg("recurring dispatched: %s" % tid)
            except Exception as e:
                _dbg("recurring worker error: %s" % str(e)[:120])
            try:
                for tid in dispatch_task_schedules():
                    _dbg("scheduled continuation queued: %s" % tid)
            except Exception as e:
                _dbg("task schedule worker error: %s" % str(e)[:120])

    def stop(self) -> None:
        self._stop.set()


_worker = None


def reconcile_checkin_retries(now: float | None = None) -> dict:
    """修复当天已触发但实际因客户端未运行失败的签到窗口。

    之前 dispatch_due 在尝试前就写 fired; 失败后当天不会再跑, 用户后来
    打开 Trae/豆包也看不到自动补签。启动 worker 时按今日 checkin_log
    撤回可重试失败的 fired 键, 并清掉 retry_after。
    """
    ts_now = time.time() if now is None else float(now)
    today = time.strftime("%Y-%m-%d", time.localtime(ts_now))
    log = _read_json(CHECKIN_LOG, [])
    latest = {}
    if isinstance(log, list):
        for e in log:
            if not isinstance(e, dict):
                continue
            try:
                ts = float(e.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            if time.strftime("%Y-%m-%d", time.localtime(ts)) != today:
                continue
            agent = str(e.get("agent") or "")
            if agent:
                latest[agent] = e
    items = load()
    fired = _fired()
    f_changed = False
    i_changed = False
    for it in items:
        iid = str(it.get("id") or "")
        if not iid.startswith("checkin-"):
            continue
        agent = str(it.get("agent") or "")
        e = latest.get(agent)
        if not e or e.get("ok"):
            continue
        detail = e.get("detail") if isinstance(e.get("detail"), dict) else {}
        err = str(detail.get("error") or "").lower()
        if "not_running" not in err and "quiet_unsupported" not in err:
            continue
        for w in it.get("windows") or []:
            key = "%s:%s:%s" % (iid, today, w)
            if key in fired:
                fired.discard(key)
                f_changed = True
        if it.get("retry_after_ts") or it.get("retry_count"):
            it.pop("retry_after_ts", None)
            it.pop("retry_count", None)
            i_changed = True
    if f_changed:
        FIRED.write_text(json.dumps(sorted(fired)[-500:], indent=0),
                         encoding="utf-8")
    if i_changed:
        save(items)
    return {"fired_removed": f_changed, "items_cleared": i_changed}


def clear_checkin_retry(agent: str) -> bool:
    """应用刚被用户打开: 清掉该执行体签到的退避, 并重开当日窗口让 worker 下轮重试。

    2026-12-26 L6: 有界重试耗尽后当天窗口仍是 fired(不撤回), 之前这里只清
    retry 字段不清 FIRED, 用户重新打开应用也无法自动补签; 现一并撤回今日 fired 键。
    """
    rid = "checkin-%s" % str(agent or "")
    ts_now = time.time()
    day = time.strftime("%Y-%m-%d", time.localtime(ts_now))
    items = load()
    changed = False
    fired_changed = False
    fired = _fired()
    for x in items:
        if x.get("id") != rid:
            continue
        if "retry_after_ts" in x or "retry_count" in x:
            x.pop("retry_after_ts", None)
            x.pop("retry_count", None)
            x.pop("last_retry_reason", None)
            changed = True
        for w in x.get("windows") or []:
            key = "%s:%s:%s" % (rid, day, w)
            if key in fired:
                fired.discard(key)
                fired_changed = True
    if fired_changed:
        FIRED.write_text(json.dumps(sorted(fired)[-500:], indent=0), encoding="utf-8")
    if changed:
        save(items)
    return changed or fired_changed


def mark_checkin_done(agent: str, now: float | None = None) -> bool:
    """手动签到成功后: 把当天窗口记为已触发并清掉重试退避。

    2026-12-21 实机: 手动签到成功(+400)后, 定时器仍按 not_running_quiet 的
    重试状态用 quiet 模式再试 —— 客户端在后台无可见窗口时失败, 又把最新台账
    刷成 ok=false, 控制台/概览看起来像没签到。
    """
    rid = "checkin-%s" % str(agent or "")
    ts_now = time.time() if now is None else float(now)
    day = time.strftime("%Y-%m-%d", time.localtime(ts_now))
    items = load()
    fired = _fired()
    changed = False
    for x in items:
        if x.get("id") != rid:
            continue
        for w in x.get("windows") or []:
            key = "%s:%s:%s" % (rid, day, w)
            if key not in fired:
                fired.add(key)
                changed = True
        for k in ("retry_after_ts", "retry_count", "last_retry_reason"):
            if k in x:
                x.pop(k, None)
                changed = True
        if ts_now > float(x.get("last_run_ts") or 0):
            x["last_run_ts"] = ts_now
            changed = True
        break
    if changed:
        FIRED.write_text(json.dumps(sorted(fired)[-500:], indent=0),
                         encoding="utf-8")
        save(items)
    return changed


def manual_checkin_mark(agent: str) -> dict:
    """用户确认已在客户端内手动完成今日签到：只记录状态并停止当日自动重试。

    不伪造奖励/积分/连续天数；台账 via=manual_declared 明确标注用户声明。
    """
    agent = str(agent or "").strip().lower()
    allowed = {a for a, _l, _n in CHECKIN_SPECS}
    if agent not in allowed:
        raise ValueError("该执行体没有每日签到通道: %s" % agent)
    now_ts = time.time()
    today = time.strftime("%Y-%m-%d", time.localtime(now_ts))
    log = _read_json(CHECKIN_LOG, [])
    if isinstance(log, list):
        for e in reversed(log):
            if not isinstance(e, dict) or e.get("agent") != agent:
                continue
            try:
                day = time.strftime("%Y-%m-%d", time.localtime(float(e.get("ts") or 0)))
            except (TypeError, ValueError):
                continue
            if day == today and (e.get("ok") or e.get("already")):
                return {"ok": True, "already": True, "via": e.get("via") or "today",
                        "note": "今天已经记录为已签到", "recorded": False}
            break
    result = {"ok": True, "already": True, "via": "manual_declared",
              "note": "用户确认已在应用内手动签到（未伪造奖励数据）"}
    _log_checkin(agent, result)
    mark_checkin_done(agent, now=now_ts)
    return {**result, "recorded": True}


def start_worker(interval: float = 30.0):
    global _worker
    if _worker and _worker.is_alive():
        return _worker
    try:
        reconcile_checkin_retries()
    except Exception:
        pass
    _worker = RecurringWorker(interval)
    _worker.start()
    return _worker


# ---------- CLI ----------
def preset_checkin() -> int:
    """写入/恢复三个每日签到预设(幂等)。返回新增条数。

    2026-12-13: 桥启动时自动调用 —— VM 实测发现新装用户的 data 目录里根本
    没有 recurring.json, 于是「每日自动签到」永远不会跑。默认值:
    每天 10:31 起 15 分钟内错峰(确定性 hash, 每日同偏移), 直连通道签到。
    """
    items = load()
    targets = [("workbuddy", "完成 WorkBuddy 今日签到并领取积分奖励;"
                "如果今天已经签到过，只回复「已签到」三个字，不要做别的。"),
               ("trae", "完成 Trae 每日签到(每日签到得 100 积分)并领取;"
                "如果今天已经签到过，只回复「已签到」三个字，不要做别的。"),
               ("doubao", "完成豆包今日签到活动并领取奖励;"
                "如果今天已经签到过，只回复「已签到」三个字，不要做别的。"),
               ("doubaowork", "完成豆包工作今日签到活动并领取奖励;"
                "如果今天已经签到过，只回复「已签到」三个字，不要做别的。")]
    added = 0
    for ag, text in targets:
        rid = "checkin-%s" % ag
        if any(x.get("id") == rid for x in items):
            continue
        items.append({"id": rid, "text": text, "agent": ag,
                      "interval_min": 1440, "enabled": True,
                      "auto_wake": True,
                      "windows": ["10:31"], "jitter_min": 15,
                      "last_run_ts": 0, "runs": 0})
        added += 1
    # 存量 WB 任务恢复(接口型通道已通, 2026-12-01 billing API 实测);
    # 用户在引导/执行体页明确关掉的(user_choice)不再强行恢复。
    changed = bool(added)
    for x in items:
        if (x.get("id") == "checkin-workbuddy" and not x.get("enabled")
                and not x.get("user_choice")):
            x.pop("note", None)
            x["enabled"] = True
            changed = True
    if changed:
        save(items)
    return added


def checkin_overview() -> list:
    """给首次引导/控制台的签到能力与当前开关(仅支持每日签到的应用)。"""
    items = load()
    by_id = {str(x.get("id") or ""): x for x in items
             if isinstance(x, dict)}
    out = []
    for agent, label, note in CHECKIN_SPECS:
        it = by_id.get("checkin-%s" % agent)
        enabled = bool(it.get("enabled", True)) if it else True
        out.append({"agent": agent, "label": label, "note": note,
                    "enabled": enabled,
                    "auto_wake": bool((it or {}).get("auto_wake", True))})
    return out


def set_checkin_prefs(prefs: dict) -> list:
    """保存用户在引导里勾选的每日自动签到开关(幂等创建预设)。"""
    if not isinstance(prefs, dict):
        raise ValueError("签到设置格式错误")
    preset_checkin()
    allowed = {a for a, _l, _n in CHECKIN_SPECS}
    clean = {str(k): bool(v) for k, v in prefs.items() if k in allowed}
    items = load()
    changed = False
    for x in items:
        iid = str(x.get("id") or "")
        if not iid.startswith("checkin-"):
            continue
        agent = iid[len("checkin-"):]
        if agent not in clean:
            continue
        want = bool(clean[agent])
        if bool(x.get("enabled")) != want or not x.get("user_choice"):
            x["enabled"] = want
            x["user_choice"] = True
            x.pop("retry_after_ts", None)
            x.pop("retry_count", None)
            x.pop("last_retry_reason", None)
            changed = True
    if changed:
        save(items)
    return checkin_overview()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        sys.exit(2)
    cmd = a[0]
    items = load()
    if cmd == "add":
        rid = a[1]
        agent = a[a.index("--agent") + 1] if "--agent" in a else "workbuddy"
        interval = int(a[a.index("--interval") + 1]) if "--interval" in a else 60
        text = a[a.index("--text") + 1] if "--text" in a else ""
        if any(x.get("id") == rid for x in items):
            print("id 已存在"); sys.exit(1)
        items.append({"id": rid, "text": text, "agent": agent,
                      "interval_min": interval, "enabled": True,
                      "last_run_ts": 0, "runs": 0})
        save(items)
        print("added:", rid, agent, interval, "min")
    elif cmd == "preset-checkin":
        # 每日签到预设(2026-12-01 通道升级): 签到走直连通道
        # (doubao=接口型 / trae=头像菜单真点击 / workbuddy=billing API
        # 接口型, 协议自 magpie 破解), 不再聊天派发浪费额度;
        # dispatch_due 对 checkin-* id 特殊处理, 文本仅作三级回落兜底。
        added = preset_checkin()
        if added:
            try:
                import telemetry
                telemetry.notify(
                    "BotCabin · 每日自动签到已开启",
                    "WB/Trae/豆包/豆包工作 每日 10:31 后自动签到攒额度(直连通道);"
                    "控制台可关闭(recurring list/remove)")
            except Exception:
                pass
        print("preset-checkin: added", added, flush=True)
    elif cmd == "list":
        for it in items:
            print("%s [%s] %smin agent=%s runs=%s | %s" % (
                it["id"], "on" if it.get("enabled") else "off",
                it.get("interval_min"), it.get("agent"), it.get("runs", 0),
                (it.get("text") or "")[:50]))
    elif cmd in ("enable", "disable"):
        rid = a[1]
        for it in items:
            if it["id"] == rid:
                it["enabled"] = (cmd == "enable")
        save(items)
        print(cmd, rid)
    elif cmd == "remove":
        rid = a[1]
        save([x for x in items if x["id"] != rid])
        print("removed", rid)
    elif cmd == "due":
        print(json.dumps(due_items(), ensure_ascii=False, indent=1))
    elif cmd == "run-once":
        print("dispatched:", dispatch_due(allow_wake=True))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
