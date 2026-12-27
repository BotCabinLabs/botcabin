# -*- coding: utf-8 -*-
"""schedule_text.py -- 自然语言定时计划解析与下次触发计算（B4-42，2026-12-25）。

纯函数、无网络/无文件访问：
- parse_schedule_text(text) -> {ok, kind, time, weekday, interval_min, max_runs, text, summary, message}
- next_run_ts(schedule, now) -> 下次触发 epoch 秒
- describe_schedule(schedule) -> 给 UI/API 的简短中文描述

支持：
- 每 30 分钟 / 每 2 小时 / every 30 minutes / every 2 hours
- 每天 09:30 / 每天晚上 9 点 / daily at 09:30
- 每个工作日 09:00 / weekdays at 09:00
- 每周一 09:30 / every monday at 09:30
- 可选“最多 N 次 / 共 N 次 / max N runs”
- 计划短语后的文字作为续跑指令；无法识别时明确拒绝，不猜测。
"""
from __future__ import annotations

import datetime as _dt
import math
import re
import time

MIN_INTERVAL_MIN = 1.0
MAX_INTERVAL_MIN = 60 * 24 * 30  # 30 天
MAX_RUNS_LIMIT = 1000
DEFAULT_TEXT = "继续完成剩余部分。"
WEEKDAY_CN = ("一", "二", "三", "四", "五", "六", "日")
_WEEKDAY_EN = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
_CN_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6,
               "1": 0, "2": 1, "3": 2, "4": 3, "5": 4, "6": 5, "7": 6}
_CN_NUM = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

# 时间段 + 时刻：支持 09:30 / 9点30分 / 9点半 / 9点 / 9:30 pm / 下午3点
_TIME_PREFIX = (
    r"(?:(上午|早上|早晨|凌晨|中午|下午|傍晚|晚上|夜里|晚)\s*)?"
    r"(?<![0-9])"
    r"(\d{1,2}|[零〇一二两三四五六七八九十]{1,3})"
    r"(?:\s*:\s*(\d{1,2})"
    r"|\s*(?:点|时)\s*(?:(半)|(\d{1,2})\s*分?)?"
    r"|\s*(am|pm))?"
)
_TIME_RE = re.compile(_TIME_PREFIX, re.I)

_MAX_RUNS_RE = re.compile(
    r"(?:最多|总共|共|上限|限)\s*(\d{1,4})\s*(?:次|回)"
    r"|(?:max(?:imum)?\s*(\d{1,4})\s*(?:runs?|times?))"
    r"|(?:for\s+(\d{1,4})\s+(?:runs?|times?))",
    re.I,
)
_INTERVAL_CN_RE = re.compile(
    r"^每(?:隔)?\s*(?:(\d+(?:\.\d+)?)\s*(分钟|分)|半小时|(?:(\d+(?:\.\d+)?)\s*)?个?\s*(?:小时|钟头))",
    re.I,
)
_INTERVAL_EN_RE = re.compile(
    r"^every\s+(?:(\d+(?:\.\d+)?)\s*(minutes?|mins?|hours?|hrs?)|hour|half\s+an\s+hour)",
    re.I,
)
_DAILY_CN_RE = re.compile(r"^(每天|每日|天天|每早|每晚)")
_DAILY_EN_RE = re.compile(r"^(daily|every\s+day)", re.I)
_WEEKDAYS_CN_RE = re.compile(r"^(每个工作日|每工作日|工作日|周一至周五|周一到周五|星期一至星期五|星期一到星期五)")
_WEEKDAYS_EN_RE = re.compile(r"^(weekdays|every\s+weekday)", re.I)
_WEEKLY_CN_RE = re.compile(r"^每(?:周|星期|礼拜)([一二三四五六日天1-7])")
_WEEKLY_EN_RE = re.compile(r"^every\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)", re.I)


def _parse_cn_number(s: str) -> int | None:
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_NUM.get(left, None) if left else 1
        ones = _CN_NUM.get(right, None) if right else 0
        if tens is None or ones is None:
            return None
        return tens * 10 + ones
    if len(s) == 1 and s in _CN_NUM:
        return _CN_NUM[s]
    return None


def _normalize(raw: object) -> str:
    text = str(raw or "").strip()
    text = text.replace("\u3000", " ").replace("：", ":")
    text = re.sub(r"\s+", " ", text)
    return text


def _clean_instruction(rest: str) -> str:
    text = rest or ""
    text = re.sub(r"^\s*(?:[,，。;；:：\-—]|at\b|于\b|的\b)+\s*", "", text, flags=re.I)
    text = re.sub(r"\s*(?:[,，。;；:：\-—])+\s*$", "", text)
    return text.strip()[:500]


def _take_max_runs(rest: str) -> tuple[int | None, str, str | None]:
    """从剩余文本提取“最多 N 次”并从指令中移除。错误信息为第三个返回值。"""
    m = _MAX_RUNS_RE.search(rest or "")
    if not m:
        return None, rest or "", None
    raw_n = next((g for g in m.groups() if g is not None), None)
    try:
        n = int(raw_n)
    except (TypeError, ValueError):
        return None, rest, "次数必须是 1-%d 的整数" % MAX_RUNS_LIMIT
    if n < 1 or n > MAX_RUNS_LIMIT:
        return None, rest, "次数必须是 1-%d 的整数" % MAX_RUNS_LIMIT
    cleaned = (rest[:m.start()] + " " + rest[m.end():]).strip()
    return n, cleaned, None


def _parse_time(rest: str) -> tuple[int | None, int | None, str, str | None]:
    """读取段首时刻（允许前置 at/于/的）。返回 (hour, minute, remaining, error)。"""
    segment = (rest or "").strip()
    segment = re.sub(r"^(?:at\b|于|的)\s*", "", segment, flags=re.I)
    m = _TIME_RE.match(segment)
    if not m:
        return None, None, rest or "", None
    period, h_raw, colon_min, half, dot_min, ampm = m.groups()
    hour = _parse_cn_number(h_raw)
    if hour is None:
        return None, None, rest, None
    minute = 0
    if colon_min is not None:
        minute = int(colon_min)
    elif half:
        minute = 30
    elif dot_min is not None:
        minute = int(dot_min)
    # 单独数字/裸小时只有带明确时段、冒号、点或 am/pm 才接受
    suffix = segment[m.end():]
    has_explicit_time = bool(period or colon_min is not None or half or dot_min is not None
                             or ampm or re.search(r"(点|时)", segment[:m.end()]))
    if not has_explicit_time:
        # 允许英文 "daily at 9" 之类仅当 at 被消费且后面不是数字
        if not re.match(r"^\s*at\b", rest or "", re.I):
            return None, None, rest, None
    if minute < 0 or minute > 59:
        return None, None, rest, "时间分钟必须在 00-59"
    if period:
        period_txt = period
        if period_txt in ("下午", "傍晚", "晚上", "夜里", "晚"):
            if hour < 12:
                hour += 12
        elif period_txt == "中午":
            if hour < 11:
                hour += 12
        elif period_txt in ("上午", "早上", "早晨", "凌晨"):
            if hour == 12:
                hour = 0
    if ampm:
        if ampm.lower() == "pm" and hour < 12:
            hour += 12
        elif ampm.lower() == "am" and hour == 12:
            hour = 0
    if hour < 0 or hour > 23:
        return None, None, rest, "时间小时必须在 00-23"
    return hour, minute, suffix, None


def _schedule_text(kind: str, time_str: str | None, weekday: int | None,
                   instruction: str) -> dict:
    if kind == "interval":
        return {"ok": True, "kind": "interval", "time": None, "weekday": None,
                "interval_min": None, "max_runs": None,
                "text": instruction or DEFAULT_TEXT, "summary": "",
                "message": ""}
    return {"ok": True, "kind": kind, "time": time_str, "weekday": weekday,
            "interval_min": 1440 if kind in ("daily", "weekdays") else 10080,
            "max_runs": None, "text": instruction or DEFAULT_TEXT, "summary": "",
            "message": ""}


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


def parse_schedule_text(raw: object) -> dict:
    """解析自然语言定时。失败时返回 {ok: False, message}，不猜测、不写入。"""
    text = _normalize(raw)
    if not text:
        return _fail("请填写定时表达，例如「每天 09:30」「每 2 小时」「每周一 09:30」。")
    if len(text) > 2000:
        return _fail("定时表达过长，请控制在 2000 字以内。")

    kind = None
    interval_min = None
    time_str = None
    weekday = None
    rest = ""

    # 1) 间隔：每 N 分钟 / 每 N 小时 / every N ...
    m = _INTERVAL_CN_RE.match(text)
    if m:
        kind = "interval"
        if m.group(2) is not None:
            try:
                interval_min = float(m.group(1))
            except (TypeError, ValueError):
                return _fail("间隔必须是大于 0 的数字。")
        elif "半小时" in m.group(0):
            interval_min = 30.0
        else:
            n = m.group(3)
            interval_min = 60.0 if n is None else float(n) * 60.0
        rest = text[m.end():]
    else:
        m = _INTERVAL_EN_RE.match(text)
        if m:
            kind = "interval"
            low = m.group(0).lower()
            if "hour" in low and m.group(1) is None:
                interval_min = 60.0
            elif "half" in low:
                interval_min = 30.0
            else:
                try:
                    n = float(m.group(1))
                except (TypeError, ValueError):
                    return _fail("间隔必须是大于 0 的数字。")
                unit = (m.group(2) or "").lower()
                interval_min = n * 60.0 if unit.startswith("h") else n
            rest = text[m.end():]

    # 2) 每天
    if kind is None:
        m = _DAILY_CN_RE.match(text) or _DAILY_EN_RE.match(text)
        if m:
            kind = "daily"
            tail = text[m.end():]
            if m.re is _DAILY_CN_RE and m.group(1) == "每晚":
                tail = "晚上 " + tail.lstrip()
            elif m.re is _DAILY_CN_RE and m.group(1) == "每早":
                tail = "早上 " + tail.lstrip()
            hour, minute, rest, err = _parse_time(tail)
            if err:
                return _fail(err)
            if hour is None:
                return _fail("请写明每天的时间，例如「每天 09:30」或「每天晚上 9 点」。")
            time_str = "%02d:%02d" % (hour, minute)
            rest = _clean_instruction(rest)
        # 3) 工作日
    if kind is None:
        m = _WEEKDAYS_CN_RE.match(text) or _WEEKDAYS_EN_RE.match(text)
        if m:
            kind = "weekdays"
            hour, minute, rest, err = _parse_time(text[m.end():])
            if err:
                return _fail(err)
            if hour is None:
                return _fail("请写明工作日的时间，例如「每个工作日 09:00」。")
            time_str = "%02d:%02d" % (hour, minute)
            rest = _clean_instruction(rest)
        # 4) 每周几
    if kind is None:
        m = _WEEKLY_CN_RE.match(text)
        if m:
            kind = "weekly"
            weekday = _CN_WEEKDAY.get(m.group(1))
            hour, minute, rest, err = _parse_time(text[m.end():])
            if err:
                return _fail(err)
            if weekday is None:
                return _fail("无法识别星期，请用「每周一」到「每周日」。")
            if hour is None:
                return _fail("请写明每周几的时间，例如「每周一 09:30」。")
            time_str = "%02d:%02d" % (hour, minute)
            rest = _clean_instruction(rest)
    if kind is None:
        m = _WEEKLY_EN_RE.match(text)
        if m:
            kind = "weekly"
            weekday = _WEEKDAY_EN.get(m.group(1).lower())
            hour, minute, rest, err = _parse_time(text[m.end():])
            if err:
                return _fail(err)
            if weekday is None:
                return _fail("无法识别星期，例如 every monday at 09:30。")
            if hour is None:
                return _fail("请写明每周几的时间，例如 every monday at 09:30。")
            time_str = "%02d:%02d" % (hour, minute)
            rest = _clean_instruction(rest)

    if kind is None:
        return _fail("无法识别这个定时表达。请用例如「每 2 小时」「每天 09:30」「每个工作日 09:00」「每周一 09:30」；未设置定时。")

    if kind == "interval":
        if interval_min is None or not math.isfinite(interval_min) or \
                interval_min < MIN_INTERVAL_MIN or interval_min > MAX_INTERVAL_MIN:
            return _fail("间隔范围必须在 1 分钟到 43200 分钟（30 天）之间。")
        # 间隔文本后的“最多 N 次”与指令
        max_runs, rest, err = _take_max_runs(rest)
        if err:
            return _fail(err)
        instruction = _clean_instruction(rest)
    else:
        max_runs, rest, err = _take_max_runs(rest)
        if err:
            return _fail(err)
        instruction = _clean_instruction(rest)

    out = _schedule_text(kind, time_str, weekday, instruction)
    if kind == "interval":
        out["interval_min"] = interval_min
    out["max_runs"] = max_runs
    out["natural_text"] = text[:200]
    out["summary"] = describe_fields(kind, time_str, weekday, out["interval_min"])
    out["message"] = ""
    return out


def describe_fields(kind: str, time_str: str | None = None,
                    weekday: int | None = None,
                    interval_min: float | None = None) -> str:
    if kind == "daily":
        return "每天 " + (time_str or "09:00")
    if kind == "weekdays":
        return "工作日 " + (time_str or "09:00")
    if kind == "weekly":
        try:
            name = WEEKDAY_CN[int(weekday)] if weekday is not None else "一"
        except Exception:
            name = "一"
        return "每周%s %s" % (name, time_str or "09:00")
    try:
        mins = float(interval_min or 0)
    except (TypeError, ValueError):
        mins = 0.0
    if mins <= 0:
        return "每 1 分钟"
    if mins >= 60 and abs(mins % 60) < 1e-9:
        return "每 %d 小时" % int(mins // 60)
    if abs(mins - round(mins)) < 1e-9:
        return "每 %d 分钟" % int(round(mins))
    return "每 %.2g 分钟" % mins


def describe_schedule(schedule: dict | None) -> str:
    s = schedule if isinstance(schedule, dict) else {}
    kind = str(s.get("kind") or "interval")
    if kind in ("daily", "weekdays", "weekly"):
        time_str = str(s.get("time") or "09:00")
        wd = s.get("weekday")
        try:
            wd = int(wd) if wd is not None else 0
        except (TypeError, ValueError):
            wd = 0
        return describe_fields(kind, time_str, wd, s.get("interval_min"))
    return describe_fields("interval", None, None, s.get("interval_min") or 1)


def _parse_hm(time_str: object) -> tuple[int, int] | None:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(time_str or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mi <= 59:
        return h, mi
    return None


def next_run_ts(schedule: dict | None, now: float | None = None) -> float:
    """给定 schedule 与当前 epoch，返回下一次触发 epoch。

    - interval：保持旧语义（now + interval_min*60）
    - daily/weekdays/weekly：本地时间下一个严格晚于 now 的 HH:MM
    """
    s = schedule if isinstance(schedule, dict) else {}
    now = time.time() if now is None else float(now)
    kind = str(s.get("kind") or "interval")
    if kind not in ("daily", "weekdays", "weekly"):
        try:
            interval = float(s.get("interval_min") or 1)
        except (TypeError, ValueError):
            interval = 1.0
        if not math.isfinite(interval) or interval <= 0:
            interval = 1.0
        return now + interval * 60.0
    hm = _parse_hm(s.get("time"))
    if hm is None:
        hm = (9, 0)
    hour, minute = hm
    base = _dt.datetime.fromtimestamp(now)
    if kind == "daily":
        cand = base.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand.timestamp() <= now:
            cand += _dt.timedelta(days=1)
        return cand.timestamp()
    if kind == "weekdays":
        for offset in range(0, 8):
            day = base.date() + _dt.timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            cand = _dt.datetime.combine(day, _dt.time(hour, minute))
            if cand.timestamp() > now:
                return cand.timestamp()
        # 理论上不会走到，兜底下周一
        cand = base.replace(hour=hour, minute=minute, second=0, microsecond=0) + _dt.timedelta(days=7)
        return cand.timestamp()
    # weekly
    try:
        wd = int(s.get("weekday"))
        if wd < 0 or wd > 6:
            wd = 0
    except (TypeError, ValueError):
        wd = 0
    delta = (wd - base.weekday()) % 7
    day = base.date() + _dt.timedelta(days=delta)
    cand = _dt.datetime.combine(day, _dt.time(hour, minute))
    if cand.timestamp() <= now:
        cand += _dt.timedelta(days=7)
    return cand.timestamp()
