# -*- coding: utf-8 -*-
"""CodeBuddy 回复采集判定(2026-12-14 实机回归暴露)。

一轮回答会分多段渲染: 「我先检查一下」→ 工具步骤(进度头「已处理 8s」)→ 最终回复。
旧逻辑"AI 正文条数一增加就返回"会把中间一段当成最终回复, 执行体后面的提问就丢了,
任务被假判完成 —— 用户看到的就是"它从来不自己决策/从来不问我"。
可靠信号: 输入框上的「停止生成」按钮(处理期间可见, 正文出完才消失)。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import codebuddy_driver as cb  # noqa: E402


class TestTransient(unittest.TestCase):
    def test_running_header_is_transient(self):
        # 2026-12-14 实采: 工具步骤期间的进度头
        self.assertTrue(cb._is_transient("已处理 8s\n检查目标目录是否存在"))
        self.assertTrue(cb._is_transient("已处理 12.5s"))
        self.assertTrue(cb._is_transient("思考中"))

    def test_final_reply_is_not_transient(self):
        self.assertFalse(cb._is_transient("目录 H:\\x\\auto3 不存在。要创建吗？请回复后我再继续。"))
        self.assertFalse(cb._is_transient("1"))

    def test_poll_js_reports_running_flag(self):
        self.assertIn('[class*="stop" i]', cb._POLL_JS)
        self.assertIn("runAny", cb._POLL_JS)


class TestCleanReply(unittest.TestCase):
    def test_tool_step_header_and_card_status_are_stripped(self):
        # 2026-12-14 实采(ui-1214-190525): 卡片前面的进度头与卡片状态行不是正文
        raw = ("已处理 20s\n检查目标文件是否存在\n等待您的回答...\n\n"
               "【等待你的回答】文件不存在，下一步怎么办？\n请选择：\n1. 我来提供正文")
        self.assertEqual(cb._clean_reply(raw),
                         "检查目标文件是否存在\n\n【等待你的回答】文件不存在，下一步怎么办？\n"
                         "请选择：\n1. 我来提供正文")

    def test_numeric_answer_after_header_survives(self):
        self.assertEqual(cb._clean_reply("已处理 12s\n1"), "1")


class TestPollVerdict(unittest.TestCase):
    TEXT = "先不要动手：请先检查目录是否存在；不存在就先问我。"
    HEAD = TEXT[:24]
    BASE_N = 0

    def _v(self, val, n, run, prev="", fresh=False, baseline=""):
        return cb._poll_verdict(val, n, run, prev, fresh, baseline,
                                self.BASE_N, self.HEAD, self.TEXT)

    def test_real_sequence_from_live_probe(self):
        # 探针实采(ui-1214-180538): 空正文+运行中 → 一句旁白+运行中 → 最终回复
        a, fresh = self._v("", 1, True)
        self.assertEqual((a, fresh), ("wait", True))
        narr = "I'll check whether the directory exists first, without making any changes yet"
        a, fresh = self._v(narr, 3, True, "", fresh)
        self.assertEqual(a, "wait")           # 旧逻辑在这里就返回了
        final = "目录 H:\\x\\auto3 不存在。\n\n要创建这个目录并继续写入 note.txt 吗？"
        a, fresh = self._v(final, 4, False, "", fresh)
        self.assertEqual(a, "again")
        a, _ = self._v(final, 3, False, final, fresh)
        self.assertEqual(a, "done")

    def test_tool_step_header_without_stop_button_is_rejected(self):
        # 停止按钮选择器万一失效, 进度头本身也不能当回复
        a, _ = self._v("已处理 8s\n检查目标目录是否存在", 2, False, "")
        self.assertEqual(a, "wait")

    def test_stability_is_required_even_when_count_grew(self):
        ans = "2"
        a, _ = self._v(ans, 2, False, "", False)
        self.assertEqual(a, "again")          # 不再"条数一增加就返回"

    def test_old_content_is_skipped_until_fresh(self):
        a, _ = self._v("旧回复", 0, False, "", False, baseline="旧回复")
        self.assertEqual(a, "wait")
        a, fresh = self._v("旧回复", 1, False, "", False, baseline="旧回复")
        self.assertEqual((a, fresh), ("again", True))

    def test_echo_of_prompt_only_is_rejected(self):
        a, _ = self._v(self.HEAD, 1, False, "")
        self.assertEqual(a, "wait")


if __name__ == "__main__":
    unittest.main()
