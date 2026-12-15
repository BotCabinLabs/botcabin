# -*- coding: utf-8 -*-
"""agent_sessions.py —— 本机 AI 执行体会话扫描器(2026-12-04)。

机制移植自 magpie agent-office 插件(lib/scan.mjs + lib/readers.mjs, MIT):
  1) sources 源表: 每个 agent 的会话文件位置(~/.<agent>/projects/**/*.jsonl);
  2) Claude 通用格式 reducer: JSONL 行折叠成会话事实
     {title, model, phase, turns, chars, started, updated};
  3) 活跃检测: ~/.<agent>/sessions/<pid>.json {pid, sessionId, cwd} + 心跳。

我们的执行体映射(实证本机目录):
  workbuddy ~/.workbuddy/projects  | codebuddy ~/.codebuddy/projects
  qoder     ~/.qoder/projects      | (trae/doubao 无本地会话文件, 走进程检测)
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

HOME = Path.home()

# ---- 源表(移植 agent-office sources()) ------------------------------------
SOURCES = [
    {"agent": "workbuddy",
     "root": HOME / ".workbuddy" / "projects",
     "live": HOME / ".workbuddy" / "sessions"},
    {"agent": "codebuddy",
     "root": HOME / ".codebuddy" / "projects",
     "live": HOME / ".codebuddy" / "sessions"},
    {"agent": "qoder",
     "root": HOME / ".qoder" / "projects",
     "live": HOME / ".qoder" / "sessions"},
]

# 进程名检测(无本地会话文件的 Electron 执行体)
PROC_AGENTS = [
    {"agent": "trae", "procs": ["Trae.exe"]},
    {"agent": "doubao", "procs": ["Doubao.exe"]},
]

MAX_TURNS_LISTED = 4          # 列表页最多带最近 4 轮摘要
LIVE_HEARTBEAT_S = 600        # 心跳超 10 分钟视为死亡


def _iso_epoch(s: str) -> float | None:
    """ISO 时间串 → epoch。v2.11(2026-12-05 口径修正): 尊重带时区偏移的
    写法(Z / +08:00) —— 此前截前 19 位按**本机时区**解析, 而会话 JSONL 的
    时间戳多为 UTC(Z), 在 UTC+8 机器上会早 8 小时; 无偏移串保持按本地时间。"""
    s = (s or "").strip()
    if not s:
        return None
    try:
        from datetime import datetime
        # aware(带 Z/±HH:MM) → 按其偏移取绝对时间; naive → 按本机时区(与旧行为一致)
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _iter_session_files(root: Path):
    """root/<proj>/<uuid>.jsonl 展开成 (proj_dir, file)。"""
    if not root.is_dir():
        return
    for proj in root.iterdir():
        if not proj.is_dir() or proj.name == "memory":
            continue
        for f in sorted(proj.glob("*.jsonl")):
            yield proj, f


def _txt(content) -> str:
    """message.content(str|list) → 纯文本。块类型兼容
    text(Qoder)与 input_text/output_text(WB/CB Code 通用格式)。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict) and b.get("type") in (
                    "text", "input_text", "output_text"):
                t = b.get("text") or b.get("content") or ""
                if isinstance(t, str):
                    out.append(t)
        return "\n".join(out)
    return ""


_SYS_RE = re.compile(r"<system-reminder\b.*?</system-reminder>", re.S)
_UQ_RE = re.compile(r"<user_query>(.*?)</user_query>", re.S)
_MEM_RE = re.compile(r"\[项目记忆\].*?\[/项目记忆\]\s*", re.S)


def _user_text(content) -> str:
    """用户消息: 提取文本并剥掉 harness 包裹。WB 的真实提问在
    <user_query>…</user_query> 里; <system-reminder> 是环境上下文;
    [项目记忆] 是 WB 自动携带的记忆块。"""
    t = _txt(content)
    m = _UQ_RE.search(t)
    if m:
        t = m.group(1)
    else:
        t = _SYS_RE.sub("", t)
    t = _MEM_RE.sub("", t)
    return t.strip()


def _line_role(j: dict) -> tuple[str | None, dict]:
    """统一两种行格式: WB/CB 的 {type:message, role} 与
    Qoder/Claude 的 {type:user|assistant, message:{role, content}}。
    返回 (role|None, message dict)。"""
    t = j.get("type")
    if t == "message":
        return j.get("role"), j
    if t in ("user", "assistant"):
        return t, j.get("message") or j
    return None, j


def read_session(f: Path) -> dict | None:
    """单文件全量折叠成会话事实(增量游标 v2 再加, 先求正确)。"""
    try:
        st = f.stat()
        if st.st_size > 8 * 1024 * 1024:
            return None  # 异常超大文件跳过, 不拖慢扫描
        fact = {
            "id": f.stem, "project": f.parent.name,
            "title": "", "model": "", "cwd": "",
            "phase": "idle", "turns": 0, "chars": 0,
            "started": None, "updated": st.st_mtime,
            "last_user": "", "last_reply": "",
            "size": st.st_size, "file": str(f),
        }
        recent: list[dict] = []          # 最近几轮(user→assistant)摘要
        pending_tools: set[str] = set()  # 未应答的 tool_use / function_call id
        cur_user = ""
        with open(f, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    j = json.loads(raw)
                except Exception:
                    continue  # 尾行撕裂/坏行跳过
                t = j.get("type")
                # ---- 元数据行(WB/CB 特有 + Qoder 特有) ----
                if t == "runtime-config" and j.get("model"):
                    fact["model"] = j["model"]
                    continue
                if t == "ai-title" and j.get("title"):
                    fact["title"] = str(j["title"])[:80]
                    continue
                if t == "session-meta":
                    if not fact["cwd"] and j.get("cwd"):
                        fact["cwd"] = j["cwd"]
                    continue
                if t == "workspace-directories" and not fact["cwd"]:
                    dirs = j.get("directories") or []
                    if dirs:
                        fact["cwd"] = dirs[0]
                    continue
                # ---- 工具调用行(WB/CB 的 function_call 族) ----
                if t == "function_call":
                    pending_tools.add(str(j.get("id") or j.get("call_id") or "?"))
                    continue
                if t == "function_call_result":
                    pending_tools.clear()
                    continue
                # ---- 消息行(双格式统一) ----
                role, msg = _line_role(j)
                if role not in ("user", "assistant"):
                    continue
                content = msg.get("content")
                ts = j.get("timestamp")
                mt = None
                if isinstance(ts, str) and len(ts) >= 19:
                    mt = _iso_epoch(ts)
                elif isinstance(ts, (int, float)) and ts > 1e12:
                    mt = ts / 1000.0
                if mt:
                    fact["updated"] = max(fact["updated"] or mt, mt)
                    if fact["started"] is None:
                        fact["started"] = mt
                if role == "user":
                    txt = _user_text(content)
                    if txt:
                        cur_user = txt
                        fact["turns"] += 1
                        fact["chars"] += len(txt)
                        fact["last_user"] = txt[:120]
                else:
                    # model 兜底(WB 的 providerData.model)
                    if not fact["model"]:
                        pd = msg.get("providerData") or {}
                        if pd.get("model"):
                            fact["model"] = str(pd["model"])
                    text = _txt(content)
                    stop = msg.get("stop_reason")
                    if text.strip():
                        fact["chars"] += len(text)
                        fact["last_reply"] = text.strip()[:200]
                    if pending_tools:
                        fact["phase"] = "tool"
                    elif "[Request interrupted" in text:
                        fact["phase"] = "aborted"
                    elif stop == "end_turn" and not cur_user:
                        fact["phase"] = "done"
                    if cur_user and (text.strip() or stop == "end_turn"):
                        recent.append({"q": cur_user[:100],
                                       "a": text.strip()[:100],
                                       "phase": fact["phase"]})
                        cur_user = ""
        fact["recent"] = recent[-MAX_TURNS_LISTED:]
        # 标题: ai-title 行优先, 否则首条用户消息, 最后退回项目名
        if not fact["title"]:
            fact["title"] = (fact["last_user"] or fact["project"])[:80]
        return fact
    except Exception:
        return None


def _live_map(live_dir: Path) -> dict[str, dict]:
    """live 目录 pid 文件 → {sessionId: {pid, cwd}}; 心跳超时的忽略。"""
    out: dict[str, dict] = {}
    if not live_dir.is_dir():
        return out
    now = time.time()
    for p in live_dir.glob("*.json"):
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
            sid = j.get("sessionId")
            if not sid:
                continue
            hb = j.get("lastHeartbeat")
            if isinstance(hb, (int, float)) and now - hb / 1000 > LIVE_HEARTBEAT_S:
                continue
            out[str(sid)] = {"pid": j.get("pid"), "cwd": j.get("cwd") or ""}
        except Exception:
            continue
    return out


def _proc_alive(name: str) -> bool:
    try:
        import winproc
        return bool(winproc.proc_running(name))
    except Exception:
        return False


def scan(per_agent: int = 12) -> dict:
    """全量扫描。返回 {agents: [...], scanned_at}。会话按 updated 倒序。"""
    agents = []
    for src in SOURCES:
        live = _live_map(src["live"])
        sessions = []
        for proj, f in _iter_session_files(src["root"]):
            fact = read_session(f)
            if fact:
                fact["live"] = fact["id"] in live
                if fact["live"] and live[fact["id"]].get("cwd"):
                    fact["cwd"] = live[fact["id"]]["cwd"]
                sessions.append(fact)
        sessions.sort(key=lambda x: x["updated"] or 0, reverse=True)
        agents.append({
            "agent": src["agent"],
            "live_ids": list(live.keys()),
            "proc": True,
            "sessions": sessions[:per_agent],
            "total": len(sessions),
        })
    for pa in PROC_AGENTS:
        agents.append({"agent": pa["agent"],
                       "proc": _proc_alive(pa["procs"][0]),
                       "live_ids": [], "sessions": [], "total": 0,
                       "note": "无本地会话文件, 走桥内任务记录"})
    return {"agents": agents, "scanned_at": int(time.time())}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = scan(per_agent=int(sys.argv[1]) if len(sys.argv) > 1 else 6)
    for a in r["agents"]:
        print(f"== {a['agent']}  proc={a['proc']}  live={len(a['live_ids'])}"
              f"  total={a['total']}")
        for s in a["sessions"][:6]:
            mark = "LIVE" if s.get("live") else "    "
            print(f"  [{mark}] {s['phase']:<8} t{s['turns']:<3} "
                  f"{time.strftime('%m-%d %H:%M', time.localtime(s['updated']))} "
                  f"{s['title'][:56]}")
