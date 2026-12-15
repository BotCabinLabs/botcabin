# -*- coding: utf-8 -*-
"""Fork policy (2026-12-14): only actionable tails may block a task.

历史/侧栏噪声里带"不存在/请确认"曾让已完成任务被误挂 awaiting_input 24h。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_fork  # noqa: E402


class TestActionableFork(unittest.TestCase):
    def test_question_at_tail_is_actionable(self):
        reply = ("文件不存在，无法读取：C:/tmp/none.txt。\n"
                 "请提供正确路径后我再继续。")
        self.assertTrue(agent_fork.is_actionable_fork(reply))

    def test_done_report_with_old_noise_is_not_actionable(self):
        reply = ("[项目记忆]\n文件不存在，请确认路径\n[/项目记忆]\n"
                 "协助开发任务：写 60 行数字\n"
                 "今天 18:31 | 共用时 39 秒 | 继续处理任务 | 60\n"
                 "已完成。总行数 60。")
        self.assertFalse(agent_fork.is_actionable_fork(reply))

    def test_choice_card_is_actionable_without_question_mark(self):
        reply = ("你想做什么类型的文档？\n1/2\n1\nWord 文档 (.docx)\n"
                 "2\nMarkdown 文档 (.md)\n3\n腾讯在线文档")
        self.assertTrue(agent_fork.is_actionable_fork(reply))

    def test_detect_alone_is_not_enough(self):
        # detect 命中"不存在", 但末尾没有任何请求动作
        reply = "读取失败：C:/tmp/none.txt 不存在。没有创建或虚构内容。"
        self.assertEqual(agent_fork.detect(reply)["state"],
                         "asking_clarification")
        self.assertFalse(agent_fork.is_actionable_fork(reply))

    def test_auto_select_prefers_recommended(self):
        ans = agent_fork.auto_respond({
            "state": "asking_choice", "question": "篇幅？",
            "options": ["约 600 字", "约 1200 字（推荐）", "约 2000 字"],
        }, task_text="写一份文档")
        self.assertIn("1200", ans)

    def test_auto_select_matches_task_path(self):
        ans = agent_fork.auto_respond({
            "state": "asking_choice", "question": "实际想要的是？",
            "options": ["ts 文件", "js 文件", "test_spec.py"],
        }, task_text="写 test_spec.py")
        self.assertIn("test_spec.py", ans)

    def test_confirm_by_matching_filename_inside_whitelist(self):
        home = Path.home()
        task = "在 %s 创建 test_spec.py" % (home / "wb_tasks" / "landing")
        ans = agent_fork.auto_respond({
            "state": "asking_confirmation", "question": "是否覆盖 test_spec.py？",
        }, task_text=task)
        self.assertEqual(ans, "确认执行。")

    def test_confirm_filename_outside_whitelist_is_rejected(self):
        task = r"在 C:\Windows\System32\test_spec.py 创建文件"
        ans = agent_fork.auto_respond({
            "state": "asking_confirmation", "question": "是否覆盖 test_spec.py？",
        }, task_text=task)
        self.assertIsNone(ans)


if __name__ == "__main__":
    unittest.main()
