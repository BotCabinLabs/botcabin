# -*- coding: utf-8 -*-
"""agent_memory.py —— 记忆三层(FR-C08, v1.2)。

L1 回合记忆  = 任务链内问答(context_pack 注入, 见 SRS DETAIL-A FR-C07)
L2 项目记忆  = <项目根>/memory.md(项目约定/踩坑/偏好; 派单时自动携带)
L3 用户档案  = data/user_profile.json(默认执行体/档位/称呼/热词/静默时段)

读写规则: 全部失败静默(记忆缺失不阻断派单); memory.md 为自由 markdown,
以 `- key: value` 行为主(可粗解析); 用户档案写入仅经配置页/校准流程。
"""
import json
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILE_FILE = ROOT / "data" / "user_profile.json"
_lock = threading.Lock()

PROJECT_MARKERS = (".git", "package.json", "pyproject.toml", "memory.md",
                   "requirements.txt", "index.html")


def _extract_paths(text: str) -> list[str]:
    return re.findall(r"[A-Za-z]:[\\/][^\s\"'，。;；()（）]{2,}", text or "")


def _project_root_from_path(p: str) -> Path | None:
    cur = Path(p)
    if not cur.exists():
        cur = cur.parent
    for _ in range(4):
        if not cur.exists():
            return None
        for marker in PROJECT_MARKERS:
            if (cur / marker).exists():
                return cur
        if cur == cur.parent:
            return None
        cur = cur.parent
    return None


def project_memory_info(text: str, limit: int = 1500) -> dict:
    """按任务文本探测项目根 → 返回 {content, path, chars};无则空字典。"""
    for p in _extract_paths(text)[:3]:
        root = _project_root_from_path(p)
        if root:
            md = root / "memory.md"
            try:
                if md.exists():
                    content = md.read_text(
                        encoding="utf-8", errors="replace")[:limit]
                    return {"content": content, "path": str(md),
                            "chars": len(content)}
            except Exception:
                continue
    return {}


def project_memory_for(text: str, limit: int = 1500) -> str:
    """按任务文本探测项目根 → 返回 memory.md 内容(≤limit 字);无则空串。"""
    return project_memory_info(text, limit).get("content", "")


def save_project_memory(project_dir: str, content: str) -> bool:
    try:
        md = Path(project_dir) / "memory.md"
        old = md.read_text(encoding="utf-8", errors="replace") if md.exists() else ""
        md.write_text((old + "\n" if old else "") + content, encoding="utf-8")
        return True
    except Exception:
        return False


def get_profile() -> dict:
    try:
        return json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_profile(patch: dict) -> dict:
    prof = get_profile()
    with _lock:
        prof.update(patch or {})
        PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROFILE_FILE.write_text(json.dumps(prof, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    return prof


def profile_pref(key: str, default=None):
    return get_profile().get(key, default)


_MEMORY_BLOCK_TMPL = (
    "[项目记忆](自动携带,帮助你无需重新摸底)\n{content}\n[/项目记忆]\n\n")


def inject_memory(task_text: str) -> str:
    """派单入口调用:任务文本含项目路径 → 返回「记忆块+原文本」;否则原文本。"""
    return inject_memory_with_meta(task_text)[0]


def inject_memory_with_meta(task_text: str) -> tuple[str, dict]:
    """同 inject_memory, 额外返回记忆来源/字数, 供任务详情展示。"""
    info = project_memory_info(task_text)
    if not info:
        return task_text, {}
    return _MEMORY_BLOCK_TMPL.format(content=info["content"]) + task_text, info


def extract_conventions_from_reply(reply: str) -> list[str]:
    """从 agent 回复粗提取约定类语句(候选, 人工确认后写入 memory.md)。"""
    pats = (
        r"(?:使用|用的是)\s*(pnpm|npm|yarn|pytest|vitest|poetry|uv)\b",
        r"(?:测试|构建|运行)(?:命令|用)\s*[`']?([\w\- ]{2,40})[`']?",
        r"(?:约定|规范)[:：]\s*(.{5,80})",
    )
    out = []
    for pat in pats:
        for m in re.finditer(pat, reply or ""):
            s = m.group(0).strip()
            if s not in out and len(s) < 100:
                out.append(s)
    return out[:5]
