# -*- coding: utf-8 -*-
"""workspaces.py —— NF-04 本地项目/工作区注册与任务归属（纯本地存储，不上传路径/内容）。

存于 data/workspaces.json（schema_version=1），RLock + 临时文件 os.replace 原子写。
工作区 root 仅用于本机标识与上下文附带，绝不写入任务正文或上传到外部。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid

SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
STORE_FILE = DATA_DIR / "workspaces.json"

MAX_WORKSPACES = 30
NAME_MAX = 60
NOTE_MAX = 200

_LOCK = threading.RLock()


def _path() -> Path:
    return Path(STORE_FILE)


def _ensure_scripts_path() -> None:
    sdir = str(Path(__file__).resolve().parent)
    if sdir not in sys.path:
        sys.path.insert(0, sdir)


def _read_all() -> list[dict]:
    p = _path()
    try:
        if not p.is_file():
            return []
        obj = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return []
    rows = obj.get("items") if isinstance(obj, dict) else obj
    if not isinstance(rows, list):
        return []
    return [dict(r) for r in rows if isinstance(r, dict) and r.get("id")]


def _write_all(items: list[dict]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": SCHEMA_VERSION, "items": items}
    tmp = p.with_name(".%s.%s.%s.tmp" % (p.name, os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(str(tmp), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(p))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _clean_name(name, existing: list[dict], self_id: str = "") -> str:
    s = str(name or "").strip()
    if not s or len(s) > NAME_MAX:
        raise ValueError("工作区名称长度需为 1~60 字符")
    low = s.lower()
    for it in existing:
        if str(it.get("id")) != str(self_id) and str(it.get("name") or "").strip().lower() == low:
            raise ValueError("工作区名称已存在")
    return s


def _clean_note(note) -> str:
    s = str(note or "").strip()
    if len(s) > NOTE_MAX:
        raise ValueError("备注长度不能超过 200 字符")
    return s


def _normalize_root(root) -> str:
    raw = str(root or "").strip()
    if not raw:
        raise ValueError("工作区根目录不能为空")
    return os.path.normpath(os.path.abspath(os.path.expanduser(raw)))


def list_workspaces() -> list[dict]:
    with _LOCK:
        return [dict(it) for it in _read_all()]


def get_workspace(wid) -> dict | None:
    wid = str(wid or "").strip()
    if not wid:
        return None
    with _LOCK:
        for it in _read_all():
            if str(it.get("id")) == wid:
                return dict(it)
    return None


def save_workspace(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("请求体必须是对象")
    now = time.time()
    with _LOCK:
        items = _read_all()
        wid = str(payload.get("id") or "").strip()
        if wid:
            target = None
            for it in items:
                if str(it.get("id")) == wid:
                    target = it
                    break
            if target is None:
                raise ValueError("工作区不存在")
            if "name" in payload:
                target["name"] = _clean_name(payload.get("name"), items, self_id=wid)
            else:
                target["name"] = _clean_name(target.get("name"), items, self_id=wid)
            if "note" in payload:
                target["note"] = _clean_note(payload.get("note"))
            if "enabled" in payload:
                target["enabled"] = bool(payload.get("enabled"))
            # root 只允许新建时写一次，更新时忽略 root 变更
            target["updated_at"] = now
            _write_all(items)
            return dict(target)

        if len(items) >= MAX_WORKSPACES:
            raise ValueError("工作区数量已达上限 %d" % MAX_WORKSPACES)
        name = _clean_name(payload.get("name"), items)
        note = _clean_note(payload.get("note"))
        root = _normalize_root(payload.get("root"))
        enabled = bool(payload.get("enabled", True))
        existing_ids = {str(it.get("id")) for it in items}
        new_id = "ws_" + uuid.uuid4().hex[:8]
        while new_id in existing_ids:
            new_id = "ws_" + uuid.uuid4().hex[:8]
        item = {
            "id": new_id,
            "name": name,
            "root": root,
            "enabled": enabled,
            "note": note,
            "created_at": now,
            "updated_at": now,
        }
        items.append(item)
        _write_all(items)
        return dict(item)


def delete_workspace(wid) -> dict:
    wid = str(wid or "").strip()
    if not wid:
        raise ValueError("缺少工作区 id")
    with _LOCK:
        items = _read_all()
        kept = [it for it in items if str(it.get("id")) != wid]
        if len(kept) == len(items):
            raise ValueError("工作区不存在")
        _write_all(kept)
    # 只删除工作区定义，绝不改动任务记录
    return {"ok": True, "id": wid, "deleted": True}


def _task_state_mod():
    _ensure_scripts_path()
    import task_state
    return task_state


def link_task(task_id: str, workspace_id: str) -> dict:
    task_id = str(task_id or "").strip()
    workspace_id = str(workspace_id or "").strip()
    if not task_id:
        raise ValueError("缺少 task_id")
    if not get_workspace(workspace_id):
        raise ValueError("工作区不存在")
    ts = _task_state_mod()
    ts.set_meta(task_id, "workspace_id", workspace_id)
    return {"ok": True, "task_id": task_id, "workspace_id": workspace_id}


def _task_wid(t: dict) -> str:
    meta = t.get("meta")
    if isinstance(meta, dict) and meta.get("workspace_id"):
        return str(meta.get("workspace_id") or "")
    return str(t.get("workspace_id") or "")


def summarize_workspace(wid, tasks: list[dict]) -> dict:
    """纯函数统计指定工作区任务数/完成数/失败数/最近任务时间戳；不返回正文与绝对路径。"""
    wid = str(wid or "")
    total = done = failed = 0
    last_ts = 0.0
    for t in (tasks or []):
        if not isinstance(t, dict) or _task_wid(t) != wid:
            continue
        total += 1
        st = str(t.get("status") or "")
        if st == "done":
            done += 1
        elif st == "failed":
            failed += 1
        try:
            ts = float(t.get("updated_ts") or t.get("ts") or t.get("created_ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts > last_ts:
            last_ts = ts
    return {
        "workspace_id": wid,
        "total": total,
        "done": done,
        "failed": failed,
        "last_task_ts": last_ts,
    }


def context_brief(wid: str, budget_chars: int = 800) -> str:
    ws = get_workspace(wid)
    if not ws:
        raise ValueError("工作区不存在")
    try:
        budget = int(budget_chars)
    except (TypeError, ValueError):
        budget = 800
    if budget <= 0:
        return ""
    name = str(ws.get("name") or "").strip()
    note = str(ws.get("note") or "").strip()
    root = str(ws.get("root") or "").strip()
    fallback_lines = ["【工作区】%s" % name]
    if note:
        fallback_lines.append("备注：" + note)
    lines = ["【工作区】%s" % name, "根目录：%s" % root] + fallback_lines[1:]
    try:
        _ensure_scripts_path()
        import project_memory_store as pms
        mems = [m for m in pms.list_memories(root) if m.get("pinned")][:3]
        for m in mems:
            title = " ".join(str(m.get("title") or "").split())
            content = " ".join(str(m.get("content") or "").split())
            if title or content:
                line = ("- %s: %s" % (title, content)).rstrip() if content else "- " + title
                lines.append(line)
    except Exception:
        lines = fallback_lines
    return "\n".join(lines)[:budget]
