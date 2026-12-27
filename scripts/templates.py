# -*- coding: utf-8 -*-
"""templates.py —— beta.4 E5/B4-34 轻量任务模板（本地 CRUD，不含密钥/路径收集）。

存储：data/templates.json（最多 50 条）。模板是用户自己的常用任务文本 +
可选执行体/模型/输出格式，仅本机保存；不自动发送任务。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
TEMPLATES_FILE = DATA / "templates.json"
MAX_TEMPLATES = 50
_lock = threading.Lock()
_SAFE_AGENT = re.compile(r"^[A-Za-z0-9_.-]{0,60}$")


def _j(ok: bool, **kw) -> str:
    return json.dumps(dict({"ok": ok}, **kw), ensure_ascii=False)


@contextlib.contextmanager
def _file_lock():
    """跨进程模板写锁（桥/控制台双进程）；拿不到返回 False，不静默覆盖。"""
    h = None
    got = True
    try:
        import desk_lock
        lock_path = TEMPLATES_FILE.with_name(TEMPLATES_FILE.name + ".lock")
        for _ in range(40):
            h = desk_lock.try_file_lock(lock_path)
            if h is not None:
                break
            time.sleep(0.05)
        if h is None:
            got = False
    except Exception:
        got = True
    try:
        yield got
    finally:
        if h not in (None, True):
            try:
                import desk_lock
                desk_lock.release_file_lock(h)
            except Exception:
                pass


def _load() -> list[dict]:
    try:
        d = json.loads(TEMPLATES_FILE.read_text(encoding="utf-8"))
        items = d.get("items") if isinstance(d, dict) else d
        return [x for x in (items or []) if isinstance(x, dict)]
    except Exception:
        return []


def _save(items: list[dict]) -> None:
    TEMPLATES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = TEMPLATES_FILE.with_name("%s.tmp.%d.%d" % (
        TEMPLATES_FILE.name, os.getpid(), int(time.time() * 1000) % 1_000_000))
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(str(tmp), str(TEMPLATES_FILE))


def _clean(payload: dict, existing_id: str = "") -> tuple[dict | None, str]:
    payload = payload if isinstance(payload, dict) else {}
    title = str(payload.get("title") or "").strip()[:80]
    text = str(payload.get("text") or "").strip()
    agent = str(payload.get("agent") or "").strip()
    model = str(payload.get("model") or "").strip()[:120]
    fmt = str(payload.get("format") or "").strip()[:40]
    if not text:
        return None, "模板内容不能为空"
    if len(text) > 4000:
        return None, "模板内容过长（最多 4000 字）"
    if not title:
        title = text.replace("\n", " ")[:30]
    if agent and not _SAFE_AGENT.match(agent):
        return None, "执行体名称不合法"
    if "\x00" in title or "\x00" in text or "\x00" in model or "\x00" in fmt:
        return None, "模板包含非法字符"
    now = time.time()
    return {
        "id": existing_id or ("tpl-%d-%s" % (int(now), secrets.token_hex(3))),
        "title": title, "text": text, "agent": agent, "model": model,
        "format": fmt, "created_ts": now, "updated_ts": now,
    }, ""


def list_templates_json() -> str:
    try:
        items = sorted(_load(), key=lambda x: float(x.get("updated_ts") or 0),
                       reverse=True)
        return _j(True, items=items, max=MAX_TEMPLATES)
    except Exception as e:
        return _j(False, items=[], message=str(e)[:160])


def save_template(payload: dict) -> str:
    try:
        tid = str((payload or {}).get("id") or "").strip()
        with _file_lock() as got:
            if not got:
                return _j(False, message="模板正在保存，请稍后重试")
            with _lock:
                items = _load()
                existing = next((x for x in items if x.get("id") == tid), None) if tid else None
                item, err = _clean(payload, existing_id=existing.get("id") if existing else "")
                if err:
                    return _j(False, message=err)
                if existing:
                    item["created_ts"] = existing.get("created_ts") or item["created_ts"]
                    for i, x in enumerate(items):
                        if x.get("id") == existing.get("id"):
                            items[i] = item
                            break
                else:
                    if len(items) >= MAX_TEMPLATES:
                        return _j(False, message="模板数量已达上限（%d）" % MAX_TEMPLATES)
                    ids = {str(x.get("id") or "") for x in items}
                    while item["id"] in ids:
                        item["id"] = "tpl-%d-%s" % (int(time.time()), secrets.token_hex(3))
                    items.append(item)
                _save(items)
        return _j(True, item=item, items=items)
    except Exception as e:
        return _j(False, message=str(e)[:160])


def delete_template(payload: dict) -> str:
    try:
        tid = str((payload or {}).get("id") or "").strip()
        if not tid:
            return _j(False, message="缺少模板 ID")
        with _file_lock() as got:
            if not got:
                return _j(False, message="模板正在保存，请稍后重试")
            with _lock:
                items = _load()
                left = [x for x in items if x.get("id") != tid]
                if len(left) == len(items):
                    return _j(False, message="模板不存在")
                _save(left)
        return _j(True, deleted=tid, items=left)
    except Exception as e:
        return _j(False, message=str(e)[:160])
