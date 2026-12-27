# -*- coding: utf-8 -*-
"""组织层 v1(2026-12-20, REQ-20261220-09): Program / WorkUnit / Acceptance / Review 的
schema 校验 + 状态存储 + 状态机。

设计来源: docs/roadmap/AI-NATIVE-ORG-AND-ORCHESTRATION-DESIGN-2026-12-20.md。
原则:
  - 组织 = 合同, 不是群聊: 每个 WorkUnit 带目标/范围/验收/风险/负责人/复核方式;
  - trust but verify: 完成由可执行验收证明, 作者不自判; 失败最多 max_rework 轮回修,
    仍失败 → needs_human 交 L0(人)裁决;
  - 历史兼容: 没有 program/unit 字段的任务与链行为完全不变。

存储: data/programs.json(原子写 + mtime 缓存), 与 task_state.json 分离,
避免组织层状态拖慢任务事件热路径; 任务侧只留一个轻量 unit 链接字段。
执行循环在 org_loop.py, 验收执行在 acceptance_runner.py。
"""
import copy
import hashlib
import itertools
import json
import os
import re
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "programs.json"
_lock = threading.RLock()
_tmp_seq = itertools.count(1)
_cache = None
_cache_mtime_ns: int | None = None
_cache_path: Path | None = None

ORG_VERSION = 1
DEFAULT_MAX_REWORK = 2
MAX_EVENTS = 200
MAX_EVIDENCE = 80
MAX_ARTIFACTS = 120
LEASE_S = 3600.0           # 单元进入活跃态后的租约(防僵尸单元被当成在跑)

PROGRAM_STATUSES = ("proposed", "running", "blocked", "done", "failed",
                    "needs_human", "cancelled")
UNIT_STATUSES = ("proposed", "ready", "claimed", "running", "review", "rework",
                 "done", "failed", "blocked", "needs_human", "cancelled")
UNIT_ACTIVE = ("claimed", "running", "review")
UNIT_TERMINAL = ("done", "failed", "cancelled")
UNIT_ROLES = ("worker", "reviewer", "coordinator")
REVIEW_MODES = ("agent", "deterministic_only")
RISK_LEVELS = ("R0", "R1", "R2", "R3")
ACCEPTANCE_KINDS = ("unittest", "py_test", "hidden_py", "command",
                    "file_exists", "reply_regex", "json_file", "human_review")

# 状态机: 单元只能沿这些边走(非法迁移抛 OrgStateError)。
UNIT_TRANSITIONS = {
    "proposed": {"ready", "cancelled"},
    "ready": {"claimed", "blocked", "cancelled"},
    "claimed": {"running", "ready", "failed", "blocked", "cancelled"},
    "running": {"review", "failed", "blocked", "needs_human", "cancelled"},
    "review": {"done", "rework", "failed", "blocked", "needs_human", "cancelled"},
    "rework": {"claimed", "blocked", "needs_human", "cancelled"},
    # needs_human 由 L0(人)裁决: 接受 / 再给一轮回修 / 取消
    "needs_human": {"done", "rework", "cancelled"},
    # blocked(用户停止/暂停)可由人重试或取消
    "blocked": {"ready", "cancelled", "needs_human"},
    "failed": {"cancelled"},
    "done": set(),
    "cancelled": set(),
}


class OrgError(Exception):
    """组织层错误基类。"""


class OrgSchemaError(OrgError):
    """Plan / WorkUnit / Acceptance 不符合 schema。"""


class OrgStateError(OrgError):
    """非法状态迁移或对象不存在。"""


_id_re = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_agent_re = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_rel_part_re = re.compile(r"[\\/]+")


def safe_rel(name) -> bool:
    """沙盒内相对路径是否安全: 非绝对、无盘符、无 . / .. 段、无通配。"""
    if not isinstance(name, str) or not name or len(name) > 200:
        return False
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        return False
    if any(ch in name for ch in '*?"<>|\r\n\t'):
        return False
    if "//" in name or "\\\\" in name:
        return False
    return all(p not in ("", ".", "..") for p in _rel_part_re.split(name))


def safe_arg(arg) -> bool:
    """解释器命令行参数白名单: 不经 shell, 无空白/元字符; 值必须是安全相对路径。"""
    if not isinstance(arg, str) or not arg or len(arg) > 120:
        return False
    if not re.fullmatch(r"[A-Za-z0-9_./\\:=\-+,]+", arg):
        return False
    if arg.startswith("-"):
        # 选项: -x / --long / --opt=value
        name, _, val = arg.lstrip("-").partition("=")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
            return False
        return not val or safe_rel(val)
    return safe_rel(arg)


def _int_field(x: dict, key: str, default, lo: int, hi: int, errs: list, tag: str):
    v = x.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not (lo <= v <= hi):
        errs.append("%s: %s 必须是 %d~%d 的整数" % (tag, key, lo, hi))
        return default
    return v


def validate_acceptance(items, where: str = "unit") -> list:
    """校验一组验收项, 返回错误列表(空 = 合法)。"""
    if not isinstance(items, list) or not items:
        return ["%s: acceptance 必须是非空列表" % where]
    errs = []
    seen = set()
    for i, x in enumerate(items):
        tag = "%s.acceptance[%d]" % (where, i)
        if not isinstance(x, dict):
            errs.append(tag + ": 必须是对象")
            continue
        aid = str(x.get("id") or "")
        if not _id_re.match(aid):
            errs.append(tag + ": id 非法(%r)" % aid)
        elif aid in seen:
            errs.append(tag + ": id 重复(%s)" % aid)
        seen.add(aid)
        kind = x.get("kind")
        if kind not in ACCEPTANCE_KINDS:
            errs.append(tag + ": kind 非法(%r)" % (kind,))
            continue
        if "required" in x and not isinstance(x["required"], bool):
            errs.append(tag + ": required 必须是布尔")
        if kind == "unittest":
            if not safe_rel(x.get("start_dir", "tests")):
                errs.append(tag + ": start_dir 非法")
            _int_field(x, "min_ran", 1, 1, 100000, errs, tag)
        elif kind == "py_test":
            s = x.get("script")
            if not (safe_rel(s) and s.endswith(".py") and "/" not in s
                    and "\\" not in s):
                errs.append(tag + ": script 必须是沙盒内的 .py 文件名")
            _int_field(x, "min_ran", 1, 1, 100000, errs, tag)
        elif kind == "hidden_py":
            code = x.get("code")
            if not isinstance(code, str) or not (10 <= len(code) <= 40000):
                errs.append(tag + ": code 必须是 10~40000 字符的 Python 源码")
            _float_field(x, "timeout", 60.0, 5.0, 600.0, errs, tag)
        elif kind == "command":
            args = x.get("args")
            if (not isinstance(args, list) or not (1 <= len(args) <= 16)
                    or not all(safe_arg(a) for a in args)):
                errs.append(tag + ": args 必须是 1~16 个安全参数")
            _int_field(x, "expect_rc", 0, 0, 255, errs, tag)
            if not isinstance(x.get("expect_stdout", []), list):
                errs.append(tag + ": expect_stdout 必须是列表")
        elif kind == "file_exists":
            files = x.get("files")
            if (not isinstance(files, list) or not (1 <= len(files) <= 40)
                    or not all(safe_rel(f) for f in files)):
                errs.append(tag + ": files 必须是 1~40 个沙盒内相对路径")
            contains = x.get("contains", {})
            if not isinstance(contains, dict) or not all(
                    k in (files or []) and isinstance(v, list)
                    and all(isinstance(s, str) for s in v)
                    for k, v in contains.items()):
                errs.append(tag + ": contains 必须是 {文件: [子串...]}")
            _int_field(x, "min_bytes", 1, 0, 10 ** 8, errs, tag)
        elif kind == "reply_regex":
            try:
                re.compile(str(x.get("pattern") or ""))
            except re.error as e:
                errs.append(tag + ": pattern 非法(%s)" % e)
        elif kind == "json_file":
            f = x.get("file")
            if not safe_rel(f):
                errs.append(tag + ": file 必须是沙盒内相对路径")
            if not isinstance(x.get("expect"), dict):
                errs.append(tag + ": expect 必须是 {字段: 期望值}")
        # human_review: 无参数
    return errs


def _float_field(x: dict, key: str, default, lo: float, hi: float,
                 errs: list, tag: str):
    v = x.get(key, default)
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi
    if not ok:
        errs.append("%s: %s 必须是 %g~%g 的数字" % (tag, key, lo, hi))
        return default
    return float(v)


def validate_unit(spec, idx: int) -> list:
    """校验单个 WorkUnit 规格, 返回错误列表(空 = 合法)。"""
    tag = "units[%d]" % idx
    if not isinstance(spec, dict):
        return [tag + ": 必须是对象"]
    errs = []
    uid = str(spec.get("unit_id") or "")
    if not _id_re.match(uid):
        errs.append(tag + ": unit_id 非法(%r)" % uid)
    role = spec.get("role", "worker")
    if role not in UNIT_ROLES:
        errs.append(tag + ": role 非法(%r)" % (role,))
    title = spec.get("title", "")
    if not isinstance(title, str) or len(title) > 200:
        errs.append(tag + ": title 必须是 <=200 字符")
    agent = spec.get("agent") or ""
    if agent and not _agent_re.match(str(agent)):
        errs.append(tag + ": agent 非法(%r)" % (agent,))
    for key in ("depends_on",):
        v = spec.get(key, [])
        if not isinstance(v, list) or not all(_id_re.match(str(x)) for x in v):
            errs.append(tag + ": %s 必须是 unit_id 列表" % key)
    cf = spec.get("continue_from") or ""
    if cf and not _id_re.match(str(cf)):
        errs.append(tag + ": continue_from 非法(%r)" % (cf,))
    errs += validate_acceptance(spec.get("acceptance"),
                                "%s(%s)" % (tag, uid or "?"))
    rv = spec.get("review") or {}
    if not isinstance(rv, dict):
        errs.append(tag + ": review 必须是对象")
    else:
        if rv.get("mode", "deterministic_only") not in REVIEW_MODES:
            errs.append(tag + ": review.mode 非法")
        ra = rv.get("agent") or ""
        if ra and not _agent_re.match(str(ra)):
            errs.append(tag + ": review.agent 非法(%r)" % (ra,))
    _int_field(spec, "max_rework", DEFAULT_MAX_REWORK, 0, 5, errs, tag)
    if spec.get("risk_level", "R1") not in RISK_LEVELS:
        errs.append(tag + ": risk_level 非法")
    prompt = spec.get("prompt", "")
    if not isinstance(prompt, str) or len(prompt) > 40000:
        errs.append(tag + ": prompt 必须是 <=40000 字符")
    if role == "worker" and not prompt.strip():
        errs.append(tag + ": worker 单元必须有 prompt")
    st = spec.get("stage_tag") or ""
    if st and not re.fullmatch(r"[A-Za-z0-9_\-]{1,20}", str(st)):
        errs.append(tag + ": stage_tag 非法")
    sb = spec.get("sandbox") or ""
    if sb and not isinstance(sb, str):
        errs.append(tag + ": sandbox 必须是字符串路径")
    return errs


def _unit_deps(spec: dict) -> list:
    deps = [x for x in (spec.get("depends_on") or []) if x]
    cf = spec.get("continue_from")
    if cf and cf not in deps:
        deps.append(cf)
    return deps


def validate_units(units) -> list:
    """校验整份 Plan: 单元各自合法 + id 唯一 + 依赖存在 + 无环。"""
    if not isinstance(units, list) or not (1 <= len(units) <= 40):
        return ["units: 必须是 1~40 个工作单元"]
    errs = []
    for i, spec in enumerate(units):
        errs += validate_unit(spec, i)
    ids = [str(u.get("unit_id") or "") for u in units if isinstance(u, dict)]
    dup = sorted({x for x in ids if ids.count(x) > 1})
    if dup:
        errs.append("units: unit_id 重复 %s" % dup)
    idset = set(ids)
    for i, u in enumerate(units):
        if not isinstance(u, dict):
            continue
        for d in _unit_deps(u):
            if d not in idset:
                errs.append("units[%d]: 依赖的单元不存在(%s)" % (i, d))
        if u.get("continue_from") and u.get("continue_from") == u.get("unit_id"):
            errs.append("units[%d]: continue_from 不能指向自己" % i)
    # 环检测(Kahn): 有环则无法排序
    indeg = {x: 0 for x in ids if x}
    for u in units:
        if isinstance(u, dict):
            for d in _unit_deps(u):
                if u.get("unit_id") in indeg:
                    indeg[u["unit_id"]] += 1
    queue = [x for x, n in indeg.items() if n == 0]
    seen = 0
    while queue:
        x = queue.pop()
        seen += 1
        for u in units:
            if isinstance(u, dict) and x in _unit_deps(u):
                y = u.get("unit_id")
                if y in indeg:
                    indeg[y] -= 1
                    if indeg[y] == 0:
                        queue.append(y)
    if seen != len(indeg):
        errs.append("units: 依赖成环, 无法排序")
    return errs


# ---------------- 存储(原子写 + mtime 缓存, 与 task_state 同模式) ----------------

def _now() -> float:
    return time.time()


def _file_mtime_ns(p: Path):
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return None


def _load() -> dict:
    global _cache, _cache_mtime_ns, _cache_path
    with _lock:
        disk_mt = _file_mtime_ns(STATE_FILE)
        if _cache is not None and _cache_path == STATE_FILE and disk_mt is not None \
                and _cache_mtime_ns == disk_mt:
            return _cache
        for i in range(5):
            try:
                _cache = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
                if not isinstance(_cache, dict):
                    _cache = {}
                break
            except FileNotFoundError:
                _cache = {}
                break
            except Exception:
                time.sleep(0.03 * (2 ** i))
                _cache = {}
        _cache.setdefault("programs", {})
        _cache_mtime_ns = _file_mtime_ns(STATE_FILE)
        _cache_path = STATE_FILE
        return _cache


def _save(data: dict) -> None:
    global _cache, _cache_mtime_ns, _cache_path
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    seq = next(_tmp_seq)
    tmp = STATE_FILE.with_name("programs.tmp.%d.%d.%d" % (
        os.getpid(), seq, int(time.time() * 1000) % 1_000_000))
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    last = None
    for i in range(8):
        try:
            os.replace(str(tmp), str(STATE_FILE))
            _cache = data
            _cache_path = STATE_FILE
            _cache_mtime_ns = _file_mtime_ns(STATE_FILE)
            return
        except OSError as e:
            last = e
            time.sleep(0.03 * (2 ** min(i, 5)))
    try:
        tmp.unlink()
    except Exception:
        pass
    raise last if last else OrgError("programs.json 落盘失败")


def _get(data: dict, pid) -> dict:
    p = (data.get("programs") or {}).get(str(pid or ""))
    if not isinstance(p, dict):
        raise OrgStateError("program 不存在: %s" % pid)
    return p


def _unit(p: dict, uid) -> dict:
    for u in p.get("units") or []:
        if isinstance(u, dict) and u.get("unit_id") == str(uid or ""):
            return u
    raise OrgStateError("unit 不存在: %s/%s" % (p.get("program_id"), uid))


def _ev(p: dict, kind: str, label: str, detail: str = "", unit_id: str = "") -> None:
    ev = p.setdefault("events", [])
    ev.append({"ts": _now(), "kind": str(kind)[:20], "label": str(label)[:160],
               "detail": str(detail)[:400], "unit_id": str(unit_id)[:64]})
    del ev[:-MAX_EVENTS]
    p["updated_ts"] = _now()


def _mutate(pid, fn) -> dict:
    """持锁修改一个 program 后返回脱离缓存的副本。"""
    data = _load()
    with _lock:
        p = _get(data, pid)
        fn(p)
        _save(data)
    return copy.deepcopy(p)


def new_program_id(goal: str, units: list) -> str:
    """确定性 id: 时间 + 内容哈希前 8 位(不用 random)。"""
    h = hashlib.sha256(json.dumps([goal, units], ensure_ascii=False,
                                  sort_keys=True).encode("utf-8")).hexdigest()[:8]
    return "prog-%s-%s" % (time.strftime("%y%m%d-%H%M%S"), h)


def _unit_record(spec: dict) -> dict:
    review = dict(spec.get("review") or {})
    review.setdefault("mode", "deterministic_only")
    return {
        "unit_id": str(spec.get("unit_id") or ""),
        "title": str(spec.get("title") or "")[:200],
        "role": spec.get("role") or "worker",
        "agent": str(spec.get("agent") or ""),
        "depends_on": [str(x) for x in (spec.get("depends_on") or [])],
        "continue_from": str(spec.get("continue_from") or ""),
        "acceptance": copy.deepcopy(spec.get("acceptance") or []),
        "review": review,
        "max_rework": int(spec.get("max_rework", DEFAULT_MAX_REWORK)
                          if isinstance(spec.get("max_rework", DEFAULT_MAX_REWORK), int)
                          else DEFAULT_MAX_REWORK),
        "risk_level": spec.get("risk_level") or "R1",
        "stage_tag": str(spec.get("stage_tag") or ""),
        "sandbox": str(spec.get("sandbox") or ""),
        "prompt": str(spec.get("prompt") or ""),
        "status": "proposed" if _unit_deps(spec) else "ready",
        "attempts": 0, "rework_count": 0, "extra_rounds": 0,
        "task_ids": [], "review_task_ids": [], "evidence": [], "artifacts": [],
        "owner_agent": "", "started_ts": 0.0, "ended_ts": 0.0, "lease_until": 0.0,
        "review_result": None, "last_failure": "",
    }


def create_program(goal, units, *, title="", constraints=None, acceptance_summary="",
                   risk_ceiling="R1", max_rework=DEFAULT_MAX_REWORK, template="",
                   agent="", reviewer_agent="", sandbox="", created_by="",
                   chain_id="") -> dict:
    """创建 Program(含 Plan)。schema 不合法抛 OrgSchemaError。

    Program 对应一个计划线程: goal / 约束 / 验收摘要 / 风险上限 / 回修上限,
    units 是有序的 WorkUnit 规格(见 validate_unit)。"""
    goal = str(goal or "").strip()
    if not goal:
        raise OrgSchemaError("goal 不能为空")
    errs = validate_units(units)
    if risk_ceiling not in RISK_LEVELS:
        errs.append("risk_ceiling 非法(%r)" % (risk_ceiling,))
    if isinstance(max_rework, bool) or not isinstance(max_rework, int) \
            or not (0 <= max_rework <= 5):
        errs.append("max_rework 必须是 0~5 的整数")
    for key, val in (("agent", agent), ("reviewer_agent", reviewer_agent)):
        if val and not _agent_re.match(str(val)):
            errs.append("%s 非法(%r)" % (key, val))
    if errs:
        raise OrgSchemaError("; ".join(errs)[:1200])
    now = _now()
    recs = [_unit_record(u) for u in units]
    p = {
        "program_id": new_program_id(goal, units),
        "version": ORG_VERSION,
        "title": (str(title or "") or goal)[:80],
        "goal": goal[:4000],
        "constraints": [str(c)[:300] for c in (constraints or [])][:20],
        "acceptance_summary": str(acceptance_summary or "")[:2000],
        "risk_ceiling": risk_ceiling,
        "max_rework": int(max_rework),
        "template": str(template or "")[:60],
        "agent": str(agent or ""),
        "reviewer_agent": str(reviewer_agent or ""),
        "sandbox": str(sandbox or ""),
        "chain_id": str(chain_id or ""),
        "created_by": str(created_by or "")[:60],
        "status": "proposed",
        "started_ts": 0.0, "ended_ts": 0.0,
        "degraded": False, "degraded_reasons": [],
        "units": recs,
        "events": [{"ts": now, "kind": "program", "label": "已创建计划",
                    "detail": "%d 个工作单元" % len(recs), "unit_id": ""}],
        "created_ts": now, "updated_ts": now,
    }
    data = _load()
    with _lock:
        data.setdefault("programs", {})[p["program_id"]] = p
        _save(data)
    return copy.deepcopy(p)


# ---------------- 读取 ----------------

def get_program(pid) -> dict | None:
    p = (_load().get("programs") or {}).get(str(pid or ""))
    return copy.deepcopy(p) if isinstance(p, dict) else None


def find_unit(p: dict, uid) -> dict | None:
    for u in (p or {}).get("units") or []:
        if isinstance(u, dict) and u.get("unit_id") == str(uid or ""):
            return u
    return None


def unit_counts(p: dict) -> dict:
    out = {}
    for u in (p or {}).get("units") or []:
        if isinstance(u, dict):
            k = str(u.get("status") or "")
            out[k] = out.get(k, 0) + 1
    return out


def program_overview(p: dict) -> dict:
    return {
        "program_id": p.get("program_id"),
        "title": p.get("title"),
        "goal": (p.get("goal") or "")[:120],
        "status": p.get("status"),
        "template": p.get("template"),
        "agent": p.get("agent"),
        "reviewer_agent": p.get("reviewer_agent"),
        "risk_ceiling": p.get("risk_ceiling"),
        "degraded": bool(p.get("degraded")),
        "counts": unit_counts(p),
        "created_ts": p.get("created_ts") or 0,
        "started_ts": p.get("started_ts") or 0,
        "updated_ts": p.get("updated_ts") or 0,
        "ended_ts": p.get("ended_ts") or 0,
    }


def list_programs(limit: int = 50) -> list:
    """Program 概览(按 updated_ts 倒序)。"""
    try:
        n = max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        n = 50
    out = [program_overview(p) for p in (_load().get("programs") or {}).values()
           if isinstance(p, dict)]
    out.sort(key=lambda x: -(x.get("updated_ts") or 0))
    return out[:n]


def can_rework(u: dict) -> bool:
    """回修预算: 已回修次数 < max_rework + 人工追加轮数。"""
    return int(u.get("rework_count") or 0) < (
        int(u.get("max_rework") or 0) + int(u.get("extra_rounds") or 0))


# ---------------- 状态迁移 ----------------

def _recompute(p: dict) -> str:
    """由单元状态推导 program 状态(调用方已持锁)。"""
    units = [u for u in (p.get("units") or []) if isinstance(u, dict)]
    sts = [str(u.get("status") or "") for u in units]
    if not units:
        return str(p.get("status") or "proposed")
    if all(s == "done" for s in sts):
        new = "done"
    elif all(s in UNIT_TERMINAL for s in sts):
        new = "failed" if any(s == "failed" for s in sts) else "cancelled"
    elif any(s == "needs_human" for s in sts):
        new = "needs_human"
    elif any(s in UNIT_ACTIVE or s == "rework" for s in sts):
        new = "running"
    elif any(s == "blocked" for s in sts):
        new = "blocked"
    elif p.get("started_ts"):
        new = "running"
    else:
        new = "proposed"
    if new != p.get("status") and p.get("status") != "cancelled":
        _ev(p, "program", "Program: %s → %s" % (p.get("status"), new))
        p["status"] = new
    if new in ("done", "failed", "cancelled"):
        p["ended_ts"] = p.get("ended_ts") or _now()
    return new


def start_program(pid) -> dict:
    def _fn(p: dict) -> None:
        if p.get("status") != "proposed":
            return          # 幂等: 已启动/恢复运行不改状态
        p["status"] = "running"
        p["started_ts"] = _now()
        _ev(p, "program", "Program 启动", "%d 个单元" % len(p.get("units") or []))
    return _mutate(pid, _fn)


def release_dependents(pid) -> int:
    """依赖已全部 done 的 proposed 单元转为 ready。返回释放数量。"""
    box = [0]

    def _fn(p: dict) -> None:
        st = {u.get("unit_id"): u.get("status") for u in p.get("units") or []}
        for u in p.get("units") or []:
            if u.get("status") != "proposed":
                continue
            if all(st.get(d) == "done" for d in _unit_deps(u)):
                u["status"] = "ready"
                box[0] += 1
                _ev(p, "unit", "%s: proposed → ready" % u.get("unit_id"),
                    "依赖已完成", u.get("unit_id"))
    _mutate(pid, _fn)
    return box[0]


def transition_unit(pid, uid, to: str, *, expect=None, note: str = "",
                    agent: str = "", task_id: str = "", inc_rework: int = 0,
                    extra_rounds: int = 0, last_failure=None,
                    review_result=None) -> dict:
    """单元状态迁移(校验状态机)。非法迁移抛 OrgStateError。"""
    if to not in UNIT_STATUSES:
        raise OrgSchemaError("未知的单元状态: %r" % (to,))

    def _fn(p: dict) -> None:
        u = _unit(p, uid)
        cur = str(u.get("status") or "")
        if to == cur:
            return              # 幂等重放
        if expect and cur != expect:
            raise OrgStateError("状态已变化: 期望 %s 实际 %s" % (expect, cur))
        if to not in UNIT_TRANSITIONS.get(cur, set()):
            raise OrgStateError("非法迁移: %s → %s (unit %s)" % (cur, to, uid))
        u["status"] = to
        if agent:
            u["owner_agent"] = str(agent)[:40]
        if task_id:
            arr = u.setdefault("task_ids", [])
            if task_id not in arr:
                arr.append(str(task_id)[:80])
                del arr[:-40]
        if inc_rework:
            u["rework_count"] = int(u.get("rework_count") or 0) + int(inc_rework)
        if extra_rounds:
            u["extra_rounds"] = int(u.get("extra_rounds") or 0) + int(extra_rounds)
        if last_failure is not None:
            u["last_failure"] = str(last_failure)[:600]
        if review_result is not None:
            u["review_result"] = copy.deepcopy(review_result)
        now = _now()
        if to == "claimed":
            u["attempts"] = int(u.get("attempts") or 0) + 1
            u["started_ts"] = u.get("started_ts") or now
        if to in UNIT_ACTIVE:
            u["lease_until"] = now + LEASE_S
        if to in UNIT_TERMINAL or to == "needs_human":
            u["ended_ts"] = now
            u["lease_until"] = 0.0
        _ev(p, "unit", "%s: %s → %s" % (uid, cur, to), note, uid)
        _recompute(p)
    return _mutate(pid, _fn)


def patch_unit(pid, uid, **fields) -> dict:
    """不改状态, 只补单元的运行期字段(任务 id 列表、租约等)。"""
    allowed = ("review_task_ids", "lease_until", "owner_agent")

    def _fn(p: dict) -> None:
        u = _unit(p, uid)
        for k, v in fields.items():
            if k in allowed:
                u[k] = v
    return _mutate(pid, _fn)


def add_task_ref(pid, uid, task_id: str, review: bool = False) -> dict:
    """把一个任务 id 记到单元上(worker 任务 / reviewer 任务)。"""
    tid = str(task_id or "").strip()[:80]
    if not tid:
        raise OrgSchemaError("task_id 不能为空")

    def _fn(p: dict) -> None:
        u = _unit(p, uid)
        arr = u.setdefault("review_task_ids" if review else "task_ids", [])
        if tid not in arr:
            arr.append(tid)
            del arr[:-40]
    return _mutate(pid, _fn)


def record_evidence(pid, uid, evidence: dict) -> dict:
    """给单元记一条证据(验收结果/复核结论/执行结果/人工裁决)。"""
    if not isinstance(evidence, dict):
        raise OrgSchemaError("evidence 必须是对象")

    def _fn(p: dict) -> None:
        u = _unit(p, uid)
        e = copy.deepcopy(evidence)
        e["ts"] = _now()
        if len(json.dumps(e, ensure_ascii=False)) > 8000:
            e.pop("results", None)
            e["trimmed"] = True
        arr = u.setdefault("evidence", [])
        arr.append(e)
        del arr[:-MAX_EVIDENCE]
        _ev(p, "evidence", "%s: %s" % (uid, e.get("kind") or "evidence"),
            str(e.get("summary") or "")[:200], uid)
    return _mutate(pid, _fn)


def set_artifacts(pid, uid, artifacts: list) -> dict:
    """登记单元工件清单(相对路径/大小/摘要)。"""
    def _fn(p: dict) -> None:
        u = _unit(p, uid)
        arr = []
        for a in (artifacts or [])[:MAX_ARTIFACTS]:
            if isinstance(a, dict):
                arr.append({"path": str(a.get("path") or "")[:200],
                            "bytes": int(a.get("bytes") or 0),
                            "sha256": str(a.get("sha256") or "")[:64]})
        u["artifacts"] = arr
        _ev(p, "artifact", "%s: 登记工件" % uid, "%d 个" % len(arr), uid)
    return _mutate(pid, _fn)


def add_event(pid, kind: str, label: str, detail: str = "", unit_id: str = "") -> dict:
    def _fn(p: dict) -> None:
        _ev(p, kind, label, detail, unit_id)
    return _mutate(pid, _fn)


def mark_degraded(pid, reason: str) -> dict:
    """标记降级(功能可用但未获连续性/复核认证, 如 fu-* 续发、复核人不可用)。"""
    def _fn(p: dict) -> None:
        p["degraded"] = True
        reasons = p.setdefault("degraded_reasons", [])
        r = str(reason or "")[:200]
        if r and r not in reasons:
            reasons.append(r)
            del reasons[:-10]
        _ev(p, "program", "Program 标记降级", r)
    return _mutate(pid, _fn)


def recompute_status(pid) -> dict:
    def _fn(p: dict) -> None:
        _recompute(p)
    return _mutate(pid, _fn)


def _grant_round(u: dict) -> None:
    u["extra_rounds"] = int(u.get("extra_rounds") or 0) + 1


def human_decision(pid, uid, decision: str, note: str = "") -> dict:
    """L0(人)对 needs_human / blocked 单元的裁决。

    decision:
      accept  — 人工验收通过 → done(复核方式记为 human_accept)
      rework  — 再给一轮回修(回修预算 +1) → rework
      retry   — blocked 单元重新排队 → ready
      cancel  — 取消该单元 → cancelled
    """
    d = str(decision or "").strip().lower()
    if d not in ("accept", "rework", "retry", "cancel"):
        raise OrgSchemaError("未知的裁决: %r" % (decision,))

    def _fn(p: dict) -> None:
        u = _unit(p, uid)
        cur = str(u.get("status") or "")
        allowed = {
            "accept": ("needs_human",),
            "rework": ("needs_human", "blocked"),
            "retry": ("blocked",),
            "cancel": ("needs_human", "blocked", "proposed", "ready"),
        }[d]
        if cur not in allowed:
            raise OrgStateError("单元 %s 当前为 %s, 不支持 %s" % (uid, cur, d))
        if d == "accept":
            u["status"] = "done"
            u["review_result"] = {"mode": "human_accept", "note": str(note or "")[:300]}
        elif d == "rework":
            u["status"] = "rework"
            _grant_round(u)
            u["last_failure"] = ("人工裁决: 再回修一轮。 " + str(note or ""))[:600]
        elif d == "retry":
            u["status"] = "ready"
        else:
            u["status"] = "cancelled"
        now = _now()
        if u["status"] in UNIT_TERMINAL:
            u["ended_ts"] = now
            u["lease_until"] = 0.0
        p["ended_ts"] = 0.0
        _ev(p, "decision", "%s: 人工裁决 %s" % (uid, d), note, uid)
        _recompute(p)
    return _mutate(pid, _fn)


def cancel_program(pid, note: str = "") -> dict:
    """取消整个 Program(未到终态的单元全部置 cancelled)。"""
    def _fn(p: dict) -> None:
        if p.get("status") == "cancelled":
            return
        for u in p.get("units") or []:
            if u.get("status") not in UNIT_TERMINAL:
                u["status"] = "cancelled"
                u["ended_ts"] = _now()
                u["lease_until"] = 0.0
                _ev(p, "unit", "%s: → cancelled" % u.get("unit_id"), note,
                    u.get("unit_id"))
        p["status"] = "cancelled"
        p["ended_ts"] = _now()
        _ev(p, "program", "Program 已取消", note)
    return _mutate(pid, _fn)


def attach_chain(pid, chain_id: str) -> dict:
    """把 Plan 挂到任务链上(chain_id 通常等于首个单元任务的 task_id)。"""
    cid = str(chain_id or "").strip()
    if not _id_re.match(cid):
        raise OrgSchemaError("chain_id 非法")

    def _fn(p: dict) -> None:
        p["chain_id"] = cid
        _ev(p, "program", "已关联任务链", cid)
    return _mutate(pid, _fn)


# ---------------- 任务侧链接字段 ----------------

def unit_meta(program_id: str, unit_id: str, role: str, attempt: int = 1) -> dict:
    """写到任务记录上的轻量链接(任务 → 工作单元)。"""
    return {"program_id": str(program_id)[:64], "unit_id": str(unit_id)[:64],
            "role": str(role or "worker")[:20], "attempt": int(attempt or 1)}


def clean_unit_meta(obj) -> dict | None:
    """清洗外部(API)传入的 unit 链接; 不合法返回 None(不影响任务本身)。"""
    if not isinstance(obj, dict):
        return None
    pid = str(obj.get("program_id") or "")
    uid = str(obj.get("unit_id") or "")
    role = str(obj.get("role") or "worker")
    if not (_id_re.match(pid) and _id_re.match(uid)) or role not in UNIT_ROLES:
        return None
    try:
        attempt = max(1, min(int(obj.get("attempt") or 1), 999))
    except (TypeError, ValueError):
        attempt = 1
    return unit_meta(pid, uid, role, attempt)
