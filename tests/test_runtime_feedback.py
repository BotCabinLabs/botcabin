# -*- coding: utf-8 -*-
"""Runtime feedback contract (2026-12-14).

任务不只是一行状态: 需要 phase + 过程事件 + 轮次明细, 任务详情才能回放
"受理 → 执行中 → 等待回复 → 完成"; 项目记忆要能记录携带来源。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_memory  # noqa: E402
import task_state  # noqa: E402


class TestTaskEvents(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file = task_state.STATE_FILE
        self.old_cache = task_state._cache
        task_state.STATE_FILE = Path(self.tmp.name) / "task_state.json"
        task_state._cache = None

    def tearDown(self):
        task_state.STATE_FILE = self.old_file
        task_state._cache = self.old_cache
        self.tmp.cleanup()

    def test_lifecycle_events_and_turns(self):
        task_state.create_task("t1", "workbuddy", "写个文件")
        t = task_state.get_task("t1")
        self.assertEqual(t["phase"], "accepted")
        self.assertEqual(t["events"][-1]["label"], "已受理")

        task_state.set_status("t1", task_state.RUNNING)
        task_state.set_phase("t1", "waiting_reply", "已交给执行体，等待回复",
                             "workbuddy · Hy4 flash")
        t = task_state.get_task("t1")
        self.assertEqual(t["phase"], "waiting_reply")
        labels = [e["label"] for e in t["events"]]
        self.assertIn("执行中", labels)
        self.assertIn("已交给执行体，等待回复", labels)

        task_state.append_turn("t1", "完成", 3.2)
        t = task_state.get_task("t1")
        self.assertEqual(t["turns"], 2)
        self.assertEqual(t["turns_detail"][-1]["turn"], 2)
        self.assertEqual(t["turns_detail"][-1]["seconds"], 3.2)
        self.assertTrue(any(e["kind"] == "turn" for e in t["events"]))

    def test_events_are_capped(self):
        task_state.create_task("t2", "workbuddy", "x")
        for i in range(120):
            task_state.add_event("t2", "info", "e%d" % i)
        t = task_state.get_task("t2")
        self.assertLessEqual(len(t["events"]), task_state._MAX_EVENTS)
        self.assertEqual(t["events"][-1]["label"], "e119")

    def test_persisted_shape_has_phase(self):
        task_state.create_task("t3", "doubao", "x")
        raw = json.loads(task_state.STATE_FILE.read_text(encoding="utf-8"))
        self.assertIn("phase", raw["tasks"]["t3"])
        self.assertTrue(raw["tasks"]["t3"]["events"])


class TestProjectMemoryInfo(unittest.TestCase):
    def test_info_reports_path_and_chars(self):
        with tempfile.TemporaryDirectory() as d:
            md = Path(d) / "memory.md"
            md.write_text("- 用 pnpm\n", encoding="utf-8")
            target = Path(d) / "notes.txt"
            target.write_text("x", encoding="utf-8")
            info = agent_memory.project_memory_info(str(target))
            self.assertTrue(info["content"].startswith("- 用 pnpm"))
            self.assertEqual(info["path"], str(md))
            self.assertGreater(info["chars"], 0)

    def test_inject_returns_meta(self):
        with tempfile.TemporaryDirectory() as d:
            md = Path(d) / "memory.md"
            md.write_text("约定: 只回数字\n", encoding="utf-8")
            target = Path(d) / "a.txt"
            target.write_text("x", encoding="utf-8")
            text, info = agent_memory.inject_memory_with_meta(
                "处理 " + str(target))
            self.assertIn("[项目记忆]", text)
            self.assertEqual(info["path"], str(md))
            self.assertEqual(agent_memory.inject_memory("普通任务"), "普通任务")


if __name__ == "__main__":
    unittest.main()
