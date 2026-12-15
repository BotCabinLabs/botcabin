# -*- coding: utf-8 -*-
"""历史任务继续 + 跨执行体接力 + 托盘通知(2026-12-14)。

设计要点:
  · done 只是"本轮结束", 任务默认 lifecycle=open, 可继续;
  · 继续 = 同一任务追加回合; 执行中的任务先排队, 本轮结束后发;
  · 换执行体走接力, 必须确认上下文外发, 且本轮执行中不允许交接;
  · 托盘通知只写用户可见终态, 同一任务同一状态 8 秒内去重。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_observability  # noqa: E402
import agent_router  # noqa: E402
import m2_api  # noqa: E402
import task_state as ts  # noqa: E402
import tray_notify  # noqa: E402


class _StateFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_file = ts.STATE_FILE
        self._old_cache = ts._cache
        ts.STATE_FILE = Path(self.tmp.name) / "task_state.json"
        ts._cache = None

    def tearDown(self):
        ts.STATE_FILE = self._old_file
        ts._cache = self._old_cache
        self.tmp.cleanup()


class TestLifecycle(_StateFixture):
    def test_new_task_is_open_and_can_be_continued(self):
        t = ts.create_task("sm-life-1", "workbuddy", "读文件")
        self.assertEqual(t.get("lifecycle"), ts.LIFECYCLE_OPEN)
        self.assertEqual(t.get("active_agent"), "workbuddy")
        self.assertTrue(t.get("agent_runs"))

    def test_done_task_with_queue_is_scanned(self):
        ts.create_task("sm-life-2", "workbuddy", "读文件")
        ts.set_status("sm-life-2", ts.DONE, "ok")
        ts.queue_follow_up("sm-life-2", "再写一行")
        rows = ts.tasks_with_pending_follow_ups()
        self.assertEqual([r["task_id"] for r in rows], ["sm-life-2"])

    def test_closed_task_is_not_scanned(self):
        ts.create_task("sm-life-3", "workbuddy", "读文件")
        ts.close_task("sm-life-3")
        ts.queue_follow_up("sm-life-3", "再写一行")
        self.assertEqual(ts.tasks_with_pending_follow_ups(), [])


class TestFollowUpApi(_StateFixture):
    def _task(self, tid="sm-api-1", status=ts.DONE):
        ts.create_task(tid, "workbuddy", "读文件")
        if status != ts.DISPATCHING:
            ts.set_status(tid, status, "ok")
        return tid

    def test_done_task_continues_without_rewriting_status(self):
        tid = self._task()
        with mock.patch.object(agent_observability, "session_detail",
                               return_value={"title": "会话A", "agent": "workbuddy"}), \
             mock.patch.object(agent_router, "kick_follow_up_worker"):
            r = json.loads(m2_api.follow_up({"task_id": tid, "text": "再写一行"}))
        self.assertTrue(r.get("ok"))
        self.assertFalse(r.get("waiting_turn"))
        t = ts.get_task(tid)
        self.assertEqual(t.get("status"), ts.DONE)   # 等 worker 真正发出才变执行中
        self.assertEqual(len(t.get("follow_ups_queued")), 1)

    def test_running_task_queues_for_after_turn(self):
        tid = self._task(status=ts.RUNNING)
        with mock.patch.object(agent_observability, "session_detail",
                               return_value={"title": "会话A", "agent": "workbuddy"}), \
             mock.patch.object(agent_router, "kick_follow_up_worker"):
            r = json.loads(m2_api.follow_up({"task_id": tid, "text": "再加一句"}))
        self.assertTrue(r.get("ok"))
        self.assertTrue(r.get("waiting_turn"))
        self.assertEqual(ts.get_task(tid).get("status"), ts.RUNNING)

    def test_closed_task_rejected(self):
        tid = self._task()
        ts.close_task(tid)
        r = json.loads(m2_api.follow_up({"task_id": tid, "text": "继续"}))
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "TASK_CLOSED")

    def test_agent_mismatch_points_to_handoff(self):
        tid = self._task()
        r = json.loads(m2_api.follow_up(
            {"task_id": tid, "text": "继续", "agent": "codebuddy"}))
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "USE_HANDOFF")

    def test_missing_session_is_rejected_with_reason(self):
        tid = self._task()
        with mock.patch.object(agent_observability, "session_detail",
                               return_value=None):
            r = json.loads(m2_api.follow_up({"task_id": tid, "text": "继续"}))
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "SESSION_LOST")
        self.assertIn("接力", r.get("message") or "")


class TestHandoffGuards(_StateFixture):
    def setUp(self):
        super().setUp()
        m2_api._handoff_inflight.clear()

    def test_running_task_cannot_handoff(self):
        ts.create_task("sm-ho-1", "workbuddy", "读文件")
        ts.set_status("sm-ho-1", ts.RUNNING)
        r = json.loads(m2_api.handoff({"task_id": "sm-ho-1", "agent": "codebuddy",
                                       "text": "继续", "confirm_context": True}))
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "TASK_RUNNING")

    def test_context_export_requires_confirmation(self):
        ts.create_task("sm-ho-2", "workbuddy", "读文件")
        ts.set_status("sm-ho-2", ts.DONE, "ok")
        r = json.loads(m2_api.handoff({"task_id": "sm-ho-2", "agent": "codebuddy",
                                       "text": "继续"}))
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "NEED_CONFIRM")

    def test_confirmed_handoff_starts_background_worker(self):
        ts.create_task("sm-ho-3", "workbuddy", "读文件")
        ts.set_status("sm-ho-3", ts.DONE, "ok")
        with mock.patch.object(agent_router, "handoff_task",
                               return_value={"ok": True, "speak": "done",
                                             "agent": "codebuddy"}) as m:
            r = json.loads(m2_api.handoff({"task_id": "sm-ho-3",
                                           "agent": "codebuddy", "text": "继续",
                                           "confirm_context": True}))
            self.assertTrue(r.get("ok"))
            self.assertTrue(r.get("accepted"))
            for _ in range(100):
                if m.called:
                    break
                __import__("time").sleep(0.01)
        m.assert_called_once()
        self.assertNotIn("sm-ho-3", m2_api._handoff_inflight)


class TestSessionAttribution(_StateFixture):
    def test_append_turn_uses_latest_agent(self):
        with tempfile.TemporaryDirectory() as d:
            old = agent_observability.SESSIONS_FILE
            agent_observability.SESSIONS_FILE = Path(d) / "sessions.jsonl"
            try:
                with open(agent_observability.SESSIONS_FILE, "w",
                          encoding="utf-8") as f:
                    f.write(json.dumps({"task_id": "t1", "agent": "qwenwork",
                                        "turn": 1, "reply": "9"}) + "\n")
                    f.write(json.dumps({"task_id": "t1", "agent": "codebuddy",
                                        "turn": 2, "reply": "11"}) + "\n")
                rec = agent_observability.append_turn("t1", "p", "12", 1.0)
                self.assertEqual(rec["agent"], "codebuddy")
                rec = agent_observability.append_turn(
                    "t1", "p", "13", 1.0, agent="trae")
                self.assertEqual(rec["agent"], "trae")
            finally:
                agent_observability.SESSIONS_FILE = old

    def test_non_cdp_agent_does_not_read_workbuddy_title(self):
        import types
        ts.create_task("sm-sess-1", "codebuddy", "读文件")
        fake = types.ModuleType("cdp_driver")
        fake.last_session_title = lambda: "WorkBuddy 当前会话"
        with mock.patch.dict("sys.modules", {"cdp_driver": fake}), \
             mock.patch.object(agent_router, "_registry",
                               return_value={"codebuddy": {"driver": "cb"}}), \
             mock.patch.object(agent_observability, "record_session",
                               return_value={}) as m:
            agent_router._record_session("sm-sess-1", "codebuddy", "p",
                                         {"ok": True, "speak": "1"}, 0.0, {})
        self.assertEqual(m.call_args.kwargs.get("title"), "")
        self.assertEqual(m.call_args.args[1], "codebuddy")


class TestTrayNotify(unittest.TestCase):
    def test_same_task_state_is_deduped(self):
        with tempfile.TemporaryDirectory() as d:
            old_q, old_seen = tray_notify.QUEUE, tray_notify._seen
            tray_notify.QUEUE = Path(d) / "tray.jsonl"
            tray_notify._seen = {}
            try:
                self.assertTrue(tray_notify.push("done", "标题", "内容",
                                                 task_id="t1", status="done"))
                self.assertFalse(tray_notify.push("done", "标题", "内容",
                                                  task_id="t1", status="done"))
                lines = tray_notify.QUEUE.read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(lines), 1)
            finally:
                tray_notify.QUEUE, tray_notify._seen = old_q, old_seen


if __name__ == "__main__":
    unittest.main()
