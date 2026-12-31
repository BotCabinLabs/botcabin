# -*- coding: utf-8 -*-
"""turn_observer.py —— 会话事件流（JSONL）旁路观测与证据分级（beta.5 地基，2026-12-29）。

设计目标：解决 DOM 观测的三大根因（多块回复只读到首块/进度句、虚拟列表冻结、
侧栏误定向导致串话）。控制仍由现有驱动完成，本模块只**只读**采集执行体自身落盘的
会话 JSONL 事件文件，绝不写文件、绝不读取 auth/凭据文件、绝不发网络请求。

证据等级（Evidence Tier）：
  E1 — 官方进程退出码 + 协议终态（CLI `--output-format json` / ACP `stopReason` 直返）；
  E2 — 会话 JSONL 终态事件（`acp-terminal-state` stopReason=end_turn，或最后一条
       assistant message status=completed 且未核销工具为空，且本轮回合已落盘静止）；
  E3 — 产物/副作用验证（文件哈希变更、测试通过；由外层组合，本模块提供字段）；
  E4 — DOM 文本稳定猜测（仅作兜底，最高给 `done_unverified` 可信度 `low`）。

边界说明：
  - JSONL 的 sessionId 即桌面会话 ID（与侧栏 data-conversation-id 对应），支持显式传入
    `session_id` 精准锁定；未传入时按「起始后新出现且 user input_text 含任务首行」匹配唯一文件。
  - `uncertain` / `cancelled` 绝不伪装成 `done`；调用方保持原返回字符串接口完全兼容。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

EVIDENCE_E1 = "E1_official_terminal"
EVIDENCE_E2 = "E2_session_jsonl_terminal"
EVIDENCE_E3 = "E3_artifact_verified"
EVIDENCE_E4 = "E4_dom_stable_guess"

# 各执行体的会话 JSONL 根目录（只存根，不触碰 auth 目录）
DEFAULT_ROOTS = {
    "workbuddy": Path.home() / ".workbuddy" / "projects",
    "codebuddy": Path.home() / ".codebuddy" / "projects",
}


def text_digest(text: str, n: int = 64) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()[:n]


def extract_block_text(content: Any, block_type: str = "output_text") -> str:
    """只提取 output_text 块，绝不混入 reasoning / tool 参数。"""
    if not isinstance(content, list):
        return ""
    parts = []
    for b in content:
        if isinstance(b, dict) and b.get("type") == block_type and isinstance(b.get("text"), str):
            t = b["text"].strip()
            if t:
                parts.append(t)
    return "\n\n".join(parts)


def make_outcome(text: str = "", *, status: str = "running",
                 evidence: str = EVIDENCE_E4, stop_reason: str = "",
                 session_id: str = "", confidence: str = "low",
                 reason: str = "", pending_tools: int = 0) -> dict[str, Any]:
    return {
        "status": status,
        "text": text or "",
        "evidence": evidence,
        "stop_reason": stop_reason or "",
        "session_id": session_id or "",
        "confidence": confidence,
        "pending_tools": max(0, int(pending_tools or 0)),
        "reason": reason or "",
    }


class JsonlTurnObserver:
    """单回合增量 JSONL 观测器：按字节游标只读新增行，维护本轮状态机。"""

    def __init__(self, prompt_text: str, *, session_id: str = "",
                 root_dir: Path | None = None, started_ts_ms: int | None = None) -> None:
        self.prompt_digest = text_digest(prompt_text.strip()[:120])
        self.prompt_head = prompt_text.strip()[:48]
        self.target_session_id = str(session_id or "").strip()
        self.root_dir = Path(root_dir) if root_dir else None
        self.started_ts_ms = int(started_ts_ms or (time.time() * 1000))
        self.path: Path | None = None
        self.offset = 0
        self.buf = ""  # 半行缓冲
        self.turn_started = False
        self.session_id = ""
        self.outputs: list[str] = []
        self.pending_calls: set[str] = set()
        self.last_assistant_status = ""
        self.stop_reason = ""
        self.cancelled = False
        self.incomplete = False
        self.terminal_ts_ms = 0
        self.last_progress_ts = time.time()
        self.bound_by_explicit_id = False

    # ---- 文件发现（只读目录 stat，不读无关文件正文超过绑定所需） ----

    def bind(self) -> bool:
        """绑定到本轮会话 JSONL 文件。显式 session_id 优先，其次按 mtime + prompt 头匹配。"""
        if self.path is not None and self.path.is_file():
            return True
        roots = [self.root_dir] if self.root_dir is not None else [
            r for r in DEFAULT_ROOTS.values() if r.is_dir()]
        candidates: list[tuple[float, Path]] = []
        for root in roots:
            if not root or not root.is_dir():
                continue
            try:
                for p in root.rglob("*.jsonl"):
                    try:
                        st = p.stat()
                        # 文件修改时间允许比发送时间早 30 秒（系统时钟/缓冲误差）
                        if st.st_mtime * 1000 >= self.started_ts_ms - 30_000:
                            candidates.append((st.st_mtime, p))
                    except OSError:
                        continue
            except OSError:
                continue
        candidates.sort(key=lambda x: x[0], reverse=True)
        # 显式 session_id：文件名或目录匹配即锁定
        if self.target_session_id:
            for _, p in candidates:
                if self.target_session_id in p.name:
                    self.path = p
                    self.session_id = self.target_session_id
                    self.offset = 0  # 全文件扫描以本回合 marker 之后的记录为准
                    self.bound_by_explicit_id = True
                    return True
            return False

        # 未显式给 session_id：读候选文件尾部找 prompt_head 出现的 user input_text 记录
        for _, p in candidates[:25]:
            try:
                with p.open("rb") as fh:
                    data = fh.read(2 * 1024 * 1024)
            except OSError:
                continue
            text = data.decode("utf-8", errors="ignore")
            if self.prompt_head and self.prompt_head in text:
                # 必须是含本轮 input_text 的 user message（排除工具返回碰巧含同文本的旧文件）
                for line in text.splitlines()[-400:]:
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if (d.get("type") == "message" and d.get("role") == "user"
                            and self.prompt_head[:24] in extract_block_text(d.get("content"), "input_text")):
                        self.path = p
                        self.session_id = str(d.get("sessionId") or p.stem)
                        # 从该 user message 记录位置开始观测（只计本轮之后的事件）
                        idx = data.rfind(line.encode("utf-8", errors="ignore"))
                        self.offset = max(0, idx)
                        return True
            time.sleep(0)  # 让出 GIL，不阻塞轮询
        return False

    # ---- 增量读取与事件消费 ----

    def _consume(self, d: dict) -> None:
        t = str(d.get("type") or "")
        # 未遇到本轮 user prompt 之前（显式 id 全文件扫模式）忽略历史记录
        if self.bound_by_explicit_id and not self.turn_started:
            if (t == "message" and d.get("role") == "user"
                    and self.prompt_head[:24] in extract_block_text(d.get("content"), "input_text")):
                self.turn_started = True
            else:
                return
        ts = d.get("timestamp")
        if isinstance(ts, (int, float)):
            ts_ms = int(ts if ts > 1e11 else ts * 1000)
        else:
            ts_ms = int(time.time() * 1000)
        self.last_progress_ts = time.time()

        if t == "message":
            role = str(d.get("role") or "")
            if role == "assistant":
                txt = extract_block_text(d.get("content"), "output_text")
                if txt and (not self.outputs or self.outputs[-1] != txt):
                    self.outputs.append(txt)
                st = str(d.get("status") or "")
                self.last_assistant_status = st or self.last_assistant_status
                if st == "incomplete":
                    self.incomplete = True
        elif t == "function_call":
            # 工具调用前的 assistant 文本属于过程叙述（如「我先探索…」），
            # 一旦进入工具轮就清空候选回复，最终回复只取最后一轮工具之后的文本。
            self.outputs = []
            cid = str(d.get("callId") or d.get("id") or "")
            if cid:
                self.pending_calls.add(cid)
        elif t == "function_call_result":
            cid = str(d.get("callId") or d.get("id") or "")
            if cid:
                self.pending_calls.discard(cid)
            else:
                # 无 id 兜底：清空计数不可靠，保守移除最早一个
                if self.pending_calls:
                    self.pending_calls.pop()
        elif t == "acp-terminal-state":
            sr = str(d.get("stopReason") or "")
            if sr:
                self.stop_reason = sr
                self.terminal_ts_ms = ts_ms
                if sr == "cancelled":
                    self.cancelled = True

    def poll(self) -> dict[str, Any]:
        """读取新增字节并返回当前 TurnOutcome 快照。"""
        if self.path is None and not self.bind():
            return make_outcome("", status="running", evidence=EVIDENCE_E4,
                                confidence="low", reason="jsonl_not_bound_yet",
                                pending_tools=len(self.pending_calls))
        try:
            size = self.path.stat().st_size
            if size < self.offset:  # 文件被轮转/截断：从头读
                self.offset = 0
                self.buf = ""
            if size > self.offset:
                with self.path.open("rb") as fh:
                    fh.seek(self.offset)
                    chunk = fh.read(min(size - self.offset, 4 * 1024 * 1024))
                    self.offset = fh.tell()
                self.buf += chunk.decode("utf-8", errors="ignore")
                lines = self.buf.split("\n")
                self.buf = lines.pop()  # 最后一行可能不完整，留到下轮
                for line in lines:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    self._consume(d)
        except OSError:
            pass

        text = "\n\n".join(self.outputs[-4:]).strip()  # 最终回复一般在最后 1–2 块，防中间叙事过长
        pend = len(self.pending_calls)
        now_ms = int(time.time() * 1000)

        if self.cancelled or self.stop_reason == "cancelled":
            return make_outcome(text, status="cancelled", evidence=EVIDENCE_E2,
                                stop_reason="cancelled", session_id=self.session_id,
                                confidence="high", reason="session_terminal_cancelled", pending_tools=pend)
        # 终态判定：有 acp-terminal-state end_turn（需确认不是上一轮残留的旧终态）且未核销工具为空
        # 注意：单条 assistant 消息 status="incomplete" 仅表示该消息块流式未闭合，
        # 若工具已全部核销且出现本轮 end_turn 或文件静止宽限期已过，仍允许关闭轮次
        # （否则流式分段最后一条 incomplete 会把已完成回合永久卡在 running）。
        fresh_terminal = (self.stop_reason == "end_turn"
                          and (not self.terminal_ts_ms or self.terminal_ts_ms >= self.started_ts_ms - 10_000))
        # 某些任务只有 assistant message completed 而没有写 terminal-state（短问答）：
        # 允许 E2 次强证据 —— 最近 assistant 消息 status=completed、无待跑工具、且文件已静止 >= 2.5s
        quiet_ms = (time.time() - self.last_progress_ts) * 1000
        completed_msg_terminal = (self.last_assistant_status == "completed" and pend == 0 and quiet_ms >= 2500)
        if pend == 0 and (fresh_terminal or completed_msg_terminal):
            reason = "jsonl_end_turn" if fresh_terminal else "jsonl_assistant_completed_quiet"
            if text:
                return make_outcome(text, status="done", evidence=EVIDENCE_E2,
                                    stop_reason=self.stop_reason or "end_turn",
                                    session_id=self.session_id, confidence="high",
                                    reason=reason, pending_tools=pend)
            return make_outcome("", status="done_empty", evidence=EVIDENCE_E2,
                                stop_reason=self.stop_reason or "end_turn",
                                session_id=self.session_id, confidence="medium",
                                reason=reason + "_empty_text", pending_tools=pend)
        return make_outcome(text, status="running", evidence=EVIDENCE_E2,
                            session_id=self.session_id, confidence="medium",
                            reason=("pending_tools=%d" % pend) if pend else "streaming_no_terminal_yet",
                            pending_tools=pend)


def verdict_from_dom_fallback(text: str, *, uncertain: bool = False) -> dict[str, Any]:
    """E4 DOM 兜底裁决：没有 JSONL 终态佐证时，最高只能给低置信/未验证标记。"""
    if uncertain or not str(text or "").strip():
        return make_outcome(text, status="uncertain" if text else "failed",
                            evidence=EVIDENCE_E4, confidence="low", reason="dom_timeout_partial")
    return make_outcome(text, status="done", evidence=EVIDENCE_E4, confidence="low",
                        reason="dom_stable_no_jsonl_terminal")
