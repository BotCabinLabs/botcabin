# -*- coding: utf-8 -*-
"""result_judge.py —— 统一执行结果判定原型（beta.3 B3-01 的纯函数种子）。

输入是执行体驱动的“结构化观测快照”，而不是自由文本：
  streaming / waiting / aborted / error / final / candidate_text / finished_card / timed_out

输出统一任务终态或 running：
  done | waiting_user | stopped | failed | uncertain | running
以及 error_code / retryable / keep_partial / text / confidence / reason。

本模块当前用于场景工厂 MVP 与回归测试；后续 B3-01 会把各驱动接入同一判定。
"""
from __future__ import annotations

try:
    from . import agent_errors
except ImportError:  # scripts/ 作为顶层模块目录时
    import agent_errors

STATUSES = ("running", "done", "waiting_user", "stopped", "failed", "uncertain")

_RETRYABLE_CODES = {"TIMEOUT", "NETWORK_ERROR", "UNKNOWN"}

# 只在“当前回合候选正文/完成卡”里检查的厂商失败标记，避免历史轮次污染。
_CANDIDATE_FAILURE_MARKERS = (
    ("out of credits", "QUOTA_EXHAUSTED"),
    ("not enough credits", "QUOTA_EXHAUSTED"),
    ("insufficient", "QUOTA_EXHAUSTED"),
    ("积分不足", "QUOTA_EXHAUSTED"),
    ("请求已被中断", "STOPPED"),
    ("异常打断", "STOPPED"),
    ("abnormally stopped", "STOPPED"),
    ("上下文长度已超过最大限制", "CONTEXT_TOO_LONG"),
)


def _retryable(code: str) -> bool:
    return code in _RETRYABLE_CODES


class PartialTimeout(TimeoutError):
    """超时异常（保持 TimeoutError 兼容），携带统一判定出的部分正文。

    任务层可读取 ``partial_text``/``uncertain`` 决定「待确认（可能已完成）」，
    而不是把已经采集到的正文丢掉或直接判普通失败。
    """

    def __init__(self, message: str, partial_text: str = "",
                 error_code: str = "TIMEOUT", uncertain: bool = False) -> None:
        super().__init__(message)
        self.partial_text = partial_text or ""
        self.error_code = error_code or "TIMEOUT"
        self.uncertain = bool(uncertain)


class TurnJudge:
    """有状态地消费同一回合的多次轮询观测，返回统一判定结果。"""

    def __init__(self, waiting_threshold: int = 2,
                 stable_threshold: int = 3,
                 check_candidate_markers: bool = True) -> None:
        self.waiting_threshold = max(1, int(waiting_threshold))
        self.stable_threshold = max(1, int(stable_threshold))
        # 驱动把任意正文当候选时（答案本身可能含 "insufficient" 等词），
        # 关闭候选文案失败标记检查；结构化错误卡/错误字段不受影响。
        self.check_candidate_markers = bool(check_candidate_markers)
        self.waiting_streak = 0
        self.stable_count = 0
        self.prev_candidate = ""
        self.last_candidate = ""
        self.partial_text = ""
        self.saw_finished_card = False

    def _result(self, status: str, *, text: str = "", error_code: str = "",
                confidence: str = "high", keep_partial: bool = False,
                reason: str = "") -> dict:
        if status not in STATUSES:
            raise ValueError("bad status: %r" % (status,))
        return {
            "status": status,
            "error_code": error_code,
            "confidence": confidence,
            "retryable": _retryable(error_code) if status in ("failed", "uncertain") else False,
            "keep_partial": bool(keep_partial),
            "text": text or "",
            "reason": reason,
        }

    def observe(self, snap: dict) -> dict:
        snap = snap if isinstance(snap, dict) else {}
        streaming = bool(snap.get("streaming"))
        waiting = bool(snap.get("waiting"))
        error = str(snap.get("error") or "").strip()
        final = str(snap.get("final") or "").strip()
        finished = bool(snap.get("finished_card") or final)
        candidate = final or str(snap.get("candidate_text") or "").strip()
        aborted = bool(snap.get("aborted"))
        timed_out = bool(snap.get("timed_out"))

        if finished:
            self.saw_finished_card = True
        if candidate:
            self.last_candidate = candidate
            self.partial_text = candidate

        # 0) 明确的完成卡正文优先于滞后的 waiting 标记（避免历史提问框/残留文案
        # 把已经完成的回合永远判成 waiting_user）；但错误卡/手动停止仍是更高优先级。
        if finished and final and not streaming and not error and not aborted:
            return self._result("done", text=final, confidence="high",
                                reason="finished_card")

        # 1) 执行体反问/等待用户回答：不是失败，不能当超时处理。
        if waiting:
            self.waiting_streak += 1
        else:
            self.waiting_streak = 0
        if self.waiting_streak >= self.waiting_threshold:
            return self._result("waiting_user", text=self.last_candidate,
                                confidence="high",
                                reason="ask_user_waiting")

        # 2) 当前回合错误卡（流式未结束时不急着判错；等待回答优先，不误杀）。
        if error and not streaming and not waiting:
            err = agent_errors.classify(error)
            code = str(err.get("code") or "UNKNOWN")
            return self._result("failed", text=self.last_candidate,
                                error_code=code, confidence="high",
                                keep_partial=bool(self.last_candidate),
                                reason="vendor_or_bridge_error")

        # 3) 手动停止：保留已经生成的正文，不误报成失败。
        if aborted and not streaming:
            keep = bool(candidate or self.last_candidate)
            return self._result("stopped",
                                text=self.last_candidate if keep else "",
                                confidence="high", keep_partial=keep,
                                reason="stopped_with_text" if keep else "stopped_no_text")

        # 4) 完成卡/最终正文是最强完成信号。
        if finished and final:
            return self._result("done", text=final, confidence="high",
                                reason="finished_card")
        if final and not streaming and not error and not aborted:
            return self._result("done", text=final, confidence="high",
                                reason="final_text")

        # 5) 候选正文内的厂商失败标记（仅当前回合候选，不看历史）。
        if self.check_candidate_markers and candidate and not streaming:
            low = candidate.lower()
            for mark, code in _CANDIDATE_FAILURE_MARKERS:
                if mark in low:
                    return self._result("failed", text=candidate,
                                        error_code=code, confidence="high",
                                        keep_partial=True,
                                        reason="candidate_failure_marker")

        # 6) 正文稳定判停（与现有轮询语义一致：不再流式 + 连续 N 次不变）。
        if candidate:
            if candidate == self.prev_candidate:
                self.stable_count += 1
            else:
                self.stable_count = 0
            self.prev_candidate = candidate
        else:
            self.prev_candidate = ""
            self.stable_count = 0
        if candidate and not streaming and self.stable_count >= self.stable_threshold:
            return self._result("done", text=candidate, confidence="medium",
                                reason="stable_text")

        # 7) 超时处理：有正文进入待确认并保留；没有正文才判失败/空输出。
        if timed_out:
            if candidate or self.last_candidate:
                return self._result("uncertain",
                                    text=candidate or self.last_candidate,
                                    error_code="TIMEOUT",
                                    confidence="low", keep_partial=True,
                                    reason="timeout_partial_text")
            if self.saw_finished_card:
                return self._result("failed", error_code="COLLECT_EMPTY",
                                    confidence="high", reason="timeout_empty_finish")
            return self._result("failed", error_code="TIMEOUT",
                                confidence="medium", reason="timeout_no_text")

        # 8) 仍在执行。
        return self._result("running", text=self.last_candidate,
                            confidence="low", keep_partial=bool(self.last_candidate),
                            reason="in_progress")


def timeout_result(candidate_text: str = "", *,
                   saw_finished_card: bool = False) -> dict:
    """独立的超时判定：有部分正文 -> uncertain（保留正文），否则 failed。

    不复用轮询中的 judge 实例，避免同一候选在超时这一刻刚好凑满稳定次数被误判 done。
    """
    j = TurnJudge(waiting_threshold=1, stable_threshold=10 ** 9,
                  check_candidate_markers=False)
    j.saw_finished_card = bool(saw_finished_card)
    return j.observe({"timed_out": True, "streaming": False,
                      "candidate_text": str(candidate_text or "")})


def observe_sequence(observations: list[dict], **kwargs) -> dict:
    judge = TurnJudge(**kwargs)
    result = judge.observe({})
    for snap in observations:
        result = judge.observe(snap)
        if result["status"] != "running":
            return result
    return result
