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

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "recurring.json"
FIRED = ROOT / "data" / "recurring_fired.json"
# 风控冻结(2026-11-30 自 magpie-workbuddy-tasks 吸收): 上游 403/11140 =
# 风控信号, 立即冻结该 agent 的周期派发(默认 24h), 避免升级为账号风险
FREEZE_FILE = ROOT / "data" / "recurring_freeze.json"
GLOBAL_THROTTLE_S = 1.0  # 全局派发最小间隔(上游限速安全)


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
    DATA.parent.mkdir(parents=True, exist_ok=True)
    DATA.write_text(json.dumps(items, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def _fired() -> set:
    return set(_read_json(FIRED, []))


def _mark_fired(key: str) -> None:
    f = _fired()
    f.add(key)
    FIRED.write_text(json.dumps(sorted(f)[-500:], indent=0), encoding="utf-8")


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
        if it.get("windows"):
            if _wkey(it, now):
                out.append(it)
        elif now - (it.get("last_run_ts") or 0) >= it.get("interval_min", 60) * 60:
            out.append(it)
    return out


_last_dispatch_ts = 0.0


CHECKIN_LOG = ROOT / "data" / "checkin_log.json"


def _log_checkin(agent: str, result: dict) -> None:
    """签到结果台账(控制台/排障读取口), 只留最近 60 条。"""
    log = _read_json(CHECKIN_LOG, [])
    if not isinstance(log, list):
        log = []
    log.append({"agent": agent, "ts": time.time(),
                "ok": bool(result.get("ok")),
                "already": bool(result.get("already")),
                "via": result.get("via") or result.get("clicked") or "ui",
                "detail": {k: result[k] for k in
                           ("date", "streak", "reward", "after", "error")
                           if k in result}})
    CHECKIN_LOG.write_text(json.dumps(log[-60:], ensure_ascii=False, indent=1),
                           encoding="utf-8")


def dispatch_due(now: float | None = None) -> list:
    """到期即派发(worker 线程调用);返回派发 task_id 列表。

    签到直连通道(2026-12-01): id 以 checkin- 开头的任务不走聊天派发
    (零额度零思考时间), 直接 ui_checkin(接口型优先, UI 点击兜底),
    结果记 checkin_log + health 台账。聊天派发保留给普通任务。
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
        # 窗口模式: 先记 fired(触发即去重,失败走重试由错误分类决定)
        wkey = _wkey(it, now or time.time()) if it.get("windows") else None
        if wkey:
            _mark_fired(wkey)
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
                # 定时签到用安静模式(不抢用户焦点)并占用桌面锁, 不与任务并发
                with desk_lock.hold(agent):
                    r = uc.ui_checkin(agent, quiet=True)
            except Exception as e:
                r = {"ok": False, "error": str(e)[:120]}
            if not r.get("ok"):
                # 2026-12-06 修正: 聊天兜底不能作为签到成功证据 —— 执行体
                # 回一句"抱歉/学习中"也会被 deliver 判 ok, 造成台账假阳性。
                # 签到只认专用通道(API/IPC)的服务端终态; 失败如实落账,
                # 不再自动烧一轮 LLM。用户可从控制台看到原因并手动处理。
                dedicated = r
                r = {"ok": False, "via": "dedicated_failed",
                     "error": str(dedicated.get("error")
                                  or dedicated.get("err")
                                  or dedicated.get("reason")
                                  or "checkin failed")[:160],
                     "detail": dedicated}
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
            items = load()
            for x in items:
                if x.get("id") == it["id"]:
                    x["last_run_ts"] = time.time()
                    x.setdefault("runs", 0)
                    x["runs"] += 1
            save(items)
            continue
        tid = "rec-%s-%s-%d" % (it["id"], stamp, int(now or time.time()) % 1000)
        try:
            ar.deliver(tid, it["text"], agent=agent, source="recurring")
            sent.append(tid)
        except Exception:
            pass
        items = load()
        for x in items:
            if x.get("id") == it["id"]:
                x["last_run_ts"] = time.time()
                x.setdefault("runs", 0)
                x["runs"] += 1
        save(items)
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
            except Exception:
                pass
            try:
                for tid in dispatch_due():
                    _dbg("recurring dispatched: %s" % tid)
            except Exception as e:
                _dbg("recurring worker error: %s" % str(e)[:120])

    def stop(self) -> None:
        self._stop.set()


_worker = None


def start_worker(interval: float = 30.0):
    global _worker
    if _worker and _worker.is_alive():
        return _worker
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
                "如果今天已经签到过，只回复「已签到」三个字，不要做别的。")]
    added = 0
    for ag, text in targets:
        rid = "checkin-%s" % ag
        if any(x.get("id") == rid for x in items):
            continue
        items.append({"id": rid, "text": text, "agent": ag,
                      "interval_min": 1440, "enabled": True,
                      "windows": ["10:31"], "jitter_min": 15,
                      "last_run_ts": 0, "runs": 0})
        added += 1
    # 存量 WB 任务恢复(接口型通道已通, 2026-12-01 billing API 实测)
    for x in items:
        if x.get("id") == "checkin-workbuddy" and not x.get("enabled"):
            x.pop("note", None)
            x["enabled"] = True
    if added:
        save(items)
    return added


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
                    "WB/Trae/豆包 每日 10:31 后自动签到攒额度(直连通道);"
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
        print("dispatched:", dispatch_due())
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
