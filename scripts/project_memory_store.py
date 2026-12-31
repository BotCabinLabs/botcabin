# -*- coding: utf-8 -*-
"""project_memory_store.py —— NF-08 结构化项目记忆库（本地优先、可增删改查）。

存储在 data/project_memory.json（schema_version=1），仅本地读写，不访问网络。
与 agent_memory.py 的 <项目根>/memory.md（L2）互不干扰；本模块只提供结构化条目。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

SCHEMA_VERSION = 1
ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
MEMORY_FILE = DATA_DIR / "project_memory.json"
STORE_FILE = MEMORY_FILE
FILE = MEMORY_FILE
DATA_FILE = MEMORY_FILE
_DEFAULT_MEMORY_FILE = Path(MEMORY_FILE)

MAX_PER_PROJECT = 30
MAX_GLOBAL = 300
TITLE_MAX = 80
CONTENT_MAX = 600
TAGS_MAX = 5
PROJECT_KEY_MAX = 260

_LOCK = threading.RLock()
_lock = _LOCK
_RLock = _LOCK  # 兼容外部检查命名

_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s，。；;\"'<>|]+|(?<!\w)/(?:Users|home|root)/[^\s，。；;\"'<>|]+")


def _path() -> Path:
    """每次动态解析路径，方便测试覆盖 DATA_DIR 或各文件路径常量。"""
    for cand in (STORE_FILE, MEMORY_FILE, FILE, DATA_FILE):
        if Path(cand) != _DEFAULT_MEMORY_FILE:
            return Path(cand)
    return Path(DATA_DIR) / "project_memory.json"


def _normalize_key(project_key) -> str:
    raw = str(project_key or "").strip()
    if not raw:
        raise ValueError("project_key 不能为空")
    if len(raw) > PROJECT_KEY_MAX:
        raise ValueError("project_key 长度不能超过 260")
    # 真实目录路径用规范化小写路径的 sha256 前 12 位，避免绝对路径外泄到前端字段。
    is_path = bool(re.match(r"^[A-Za-z]:[\\/]", raw)) or raw.startswith(
        ("/", "\\\\", "~")) or ("/" in raw) or ("\\" in raw)
    if is_path:
        norm = os.path.normpath(os.path.expanduser(raw)).replace("\\", "/").lower()
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]
    return raw


def _read_all() -> list[dict]:
    p = _path()
    try:
        if not p.is_file():
            return []
        obj = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception:
        return []
    if isinstance(obj, list):
        rows = obj
    elif isinstance(obj, dict):
        rows = obj.get("items")
        if not isinstance(rows, list):
            rows = obj.get("memories")
    else:
        rows = []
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
        os.replace(str(tmp), str(p))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _clean_tags(tags) -> list[str]:
    if isinstance(tags, str):
        tags = [x for x in re.split(r"[,，]", tags) if x.strip()]
    if not isinstance(tags, (list, tuple)):
        return []
    out: list[str] = []
    for t in tags:
        s = str(t or "").strip()[:30]
        if s and s not in out:
            out.append(s)
        if len(out) >= TAGS_MAX:
            break
    return out


def _sort_key(item: dict):
    try:
        ts = float(item.get("updated_at") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    return (not bool(item.get("pinned")), -ts)


def list_memories(project_key=None) -> list[dict]:
    """列出记忆；project_key=None 返回全部，否则按规范化 key 过滤。"""
    key = _normalize_key(project_key) if project_key is not None and str(project_key).strip() else None
    with _LOCK:
        rows = _read_all()
    if key is not None:
        rows = [r for r in rows if r.get("project_key") == key]
    rows.sort(key=_sort_key)
    return rows


def get_memory(mid: str) -> dict | None:
    mid = str(mid or "").strip()
    if not mid:
        return None
    with _LOCK:
        for row in _read_all():
            if row.get("id") == mid:
                return dict(row)
    return None


def _evict_for_capacity(items: list[dict], project_key: str) -> list[dict]:
    """超出项目/全局上限时优先淘汰最久未更新的未置顶条目，保证硬上限。"""
    items = list(items)
    while sum(1 for r in items if r.get("project_key") == project_key) >= MAX_PER_PROJECT:
        pool = [r for r in items if r.get("project_key") == project_key]
        pool.sort(key=lambda r: (bool(r.get("pinned")), float(r.get("updated_at") or 0)))
        victim = pool[0]
        items = [r for r in items if r.get("id") != victim.get("id")]
    while len(items) >= MAX_GLOBAL:
        pool = sorted(items, key=lambda r: (bool(r.get("pinned")),
                                             float(r.get("updated_at") or 0)))
        victim = pool[0]
        items = [r for r in items if r.get("id") != victim.get("id")]
    return items


def save_memory(payload: dict) -> dict:
    """新增或按 payload['id'] 更新记忆，返回落库后的条目；参数非法抛 ValueError。"""
    if not isinstance(payload, dict):
        raise ValueError("payload 必须是对象")
    raw_key = payload.get("project_key") or payload.get("project_root") or ""
    key = _normalize_key(raw_key)
    content = str(payload.get("content") or "").strip()[:CONTENT_MAX]
    title = str(payload.get("title") or "").strip()[:TITLE_MAX]
    if not title:
        title = (content.splitlines()[0][:40] if content else "项目约定")[:TITLE_MAX]
    if (not content and not str(payload.get("title") or "").strip()
            and not str(payload.get("id") or "").strip()):
        raise ValueError("content 不能为空")
    tags = _clean_tags(payload.get("tags", []))
    pinned = bool(payload.get("pinned", False))
    source = payload.get("source") if payload.get("source") in ("manual", "candidate") else "manual"

    with _LOCK:
        items = _read_all()
        now = time.time()
        existing = None
        mid = str(payload.get("id") or "").strip()
        if mid:
            for r in items:
                if r.get("id") == mid:
                    existing = r
                    break
        if existing is not None:
            if "title" not in payload:
                title = str(existing.get("title") or title)[:TITLE_MAX]
            if "content" not in payload:
                content = str(existing.get("content") or "")[:CONTENT_MAX]
            if "tags" not in payload:
                tags = _clean_tags(existing.get("tags"))
            if "pinned" not in payload:
                pinned = bool(existing.get("pinned"))
            # 项目变更时也要保证目标项目不超限。
            items = [r for r in items if r.get("id") != mid]
            items = _evict_for_capacity(items, key)
            try:
                created = float(existing.get("created_at") or now)
            except (TypeError, ValueError):
                created = now
            item = {
                "id": mid,
                "project_key": key,
                "title": title,
                "content": content,
                "tags": tags,
                "pinned": pinned,
                "created_at": created,
                "updated_at": now,
                "source": source,
            }
        else:
            items = _evict_for_capacity(items, key)
            item = {
                "id": "pm_" + uuid.uuid4().hex[:8],
                "project_key": key,
                "title": title,
                "content": content,
                "tags": tags,
                "pinned": pinned,
                "created_at": now,
                "updated_at": now,
                "source": source,
            }
            while any(r.get("id") == item["id"] for r in items):
                item["id"] = "pm_" + uuid.uuid4().hex[:8]
        items.append(item)
        _write_all(items)
        return dict(item)


def delete_memory(mid: str) -> bool:
    mid = str(mid or "").strip()
    if not mid:
        return False
    with _LOCK:
        items = _read_all()
        kept = [r for r in items if r.get("id") != mid]
        if len(kept) == len(items):
            return False
        _write_all(kept)
        return True


def clear_project(project_key) -> int:
    key = _normalize_key(project_key)
    with _LOCK:
        items = _read_all()
        kept = [r for r in items if r.get("project_key") != key]
        removed = len(items) - len(kept)
        if removed:
            _write_all(kept)
        return removed


def _redact(text: str) -> str:
    return _PATH_RE.sub("[本地路径]", text or "")


def build_context_block(project_key, budget_chars: int = 1200) -> str:
    """生成注入用纯文本块：pinned 优先、updated_at 倒序，严格不超过 budget_chars。"""
    try:
        budget = int(budget_chars)
    except (TypeError, ValueError):
        budget = 1200
    if budget <= 0:
        return ""
    header = "【项目记忆】"
    if budget <= len(header):
        return header[:budget]
    try:
        rows = list_memories(project_key)
    except Exception:
        return ""
    lines = [header]
    for r in rows:
        title = " ".join(_redact(str(r.get("title") or "")).split()) or "项目约定"
        content = " ".join(_redact(str(r.get("content") or "")).split())
        line = ("- %s: %s" % (title, content)).rstrip() if content else "- " + title
        cur_len = len("\n".join(lines))
        full_len = cur_len + 1 + len(line)
        if full_len <= budget:
            lines.append(line)
            continue
        # 单条放不下时仅在剩余空间足够一条短行时截断该行，不留下半截结构。
        avail = budget - cur_len - 1
        if avail >= 12:
            prefix = "- " + title[:min(len(title), max(4, avail // 2))] + ": "
            room = max(1, avail - len(prefix) - 1)
            short_content = (content[:room - 1] + "…") if len(content) > room else content
            partial = (prefix + short_content)[:avail]
            candidate = "\n".join(lines + [partial])
            if len(candidate) <= budget:
                lines.append(partial)
        break
    return "\n".join(lines)[:budget]


def candidates_from_reply(reply: str) -> list[str]:
    """从回复中提取约定候选（只返回文本列表，绝不自动写库）。"""
    text = str(reply or "")
    if not text:
        return []
    out: list[str] = []
    try:
        import agent_memory
        for s in agent_memory.extract_conventions_from_reply(text):
            s = " ".join(str(s or "").split())[:CONTENT_MAX]
            if s and s not in out:
                out.append(s)
    except Exception:
        pass
    extra_pats = (
        r"(?:请)?(?:记住|请记得|后续统一)[:：，,]?\s*([^\n。]{5,120})",
        r"(?:默认|统一)(?:使用|采用)\s*([^\n。]{3,80})",
        r"(?:必须|禁止)[^\n。]{3,80}",
    )
    for pat in extra_pats:
        for m in re.finditer(pat, text):
            s = " ".join((m.group(1) if m.lastindex else m.group(0)).split()).strip(" ，,。:：")
            if len(s) >= 4 and s not in out:
                out.append(s[:CONTENT_MAX])
    return out[:5]
