# -*- coding: utf-8 -*-
"""shell_prefs.py —— 桌面壳偏好与壳命令队列（纯本地文件，不联网）。

· prefs：{"close_to_tray": true} —— 点 × 时是隐藏到托盘还是直接退出（默认隐藏）。
· cmd 队列：data/shell_cmd.jsonl —— 第二次启动 EXE 时写一条 {"cmd":"show"}，
  已驻留的壳轮询到后把窗口唤回前台（否则单实例锁会让第二次启动静默退出）。
桥进程（设置页开关）与壳进程读写同一文件；任何失败都回退默认值，不影响壳运行。
路径只允许是模块级常量（离线沙盒按常量重定向；测试覆盖常量指向临时文件）。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
STORE_FILE = DATA_DIR / "shell_prefs.json"
CMD_QUEUE = DATA_DIR / "shell_cmd.jsonl"

DEFAULTS: dict = {"close_to_tray": True}
ALLOWED_CMDS = ("show",)
_CMD_TTL_S = 10 * 60.0   # 壳命令只在其有效期内有意义（过了就是陈旧残留）
_LOCK = threading.RLock()


def get_prefs() -> dict:
    out = dict(DEFAULTS)
    try:
        obj = json.loads(Path(STORE_FILE).read_text(encoding="utf-8-sig", errors="replace"))
        if isinstance(obj, dict):
            for k in DEFAULTS:
                if k in obj and isinstance(obj[k], bool):
                    out[k] = obj[k]
    except Exception:
        pass
    return out


def set_prefs(payload: dict) -> dict:
    """更新布尔偏好并写回（小文件、加锁直写；坏值抛 ValueError 不落盘）。"""
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是对象")
    cur = get_prefs()
    for k in DEFAULTS:
        if k in payload:
            if not isinstance(payload[k], bool):
                raise ValueError("%s 必须是布尔值" % k)
            cur[k] = payload[k]
    with _LOCK:
        p = Path(STORE_FILE)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return cur


def close_to_tray() -> bool:
    return bool(get_prefs().get("close_to_tray"))


# ---------------- 壳命令队列 ----------------

def push_cmd(cmd: str) -> bool:
    """追加一条壳命令（第二次启动时唤回窗口）。只接受白名单命令。"""
    if cmd not in ALLOWED_CMDS:
        return False
    try:
        q = Path(CMD_QUEUE)
        q.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with open(str(q), "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"cmd": cmd, "ts": time.time(),
                                     "id": uuid.uuid4().hex[:8]}) + "\n")
        return True
    except Exception:
        return False


def read_cmds(after_ts: float, now: float | None = None) -> list[dict]:
    """读取 ts > after_ts 且未过期的命令（旧残留不重放）。坏行跳过。"""
    now_ts = float(now if now is not None else time.time())
    out: list[dict] = []
    try:
        lines = Path(CMD_QUEUE).read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return out
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if not isinstance(rec, dict) or rec.get("cmd") not in ALLOWED_CMDS:
            continue
        try:
            ts = float(rec.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if ts <= after_ts or now_ts - ts > _CMD_TTL_S:
            continue
        out.append({"cmd": rec["cmd"], "ts": ts, "id": str(rec.get("id") or "")})
    return out


def prune_cmds(keep_ts: float) -> int:
    """壳消费后截掉旧命令，只保留 ts >= keep_ts 的行。"""
    q = Path(CMD_QUEUE)
    try:
        lines = q.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return 0
    kept: list[str] = []
    for line in lines:
        try:
            ts = float(json.loads(line).get("ts") or 0)
        except Exception:
            continue
        if ts >= keep_ts:
            kept.append(line)
    removed = len(lines) - len(kept)
    if removed <= 0:
        return 0
    with _LOCK:
        q.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    return removed
