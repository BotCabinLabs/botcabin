# -*- coding: utf-8 -*-
"""选择/澄清策略收紧 + CodeBuddy「等你回答」卡片(2026-12-14 实机回归)。

实机暴露的三件事:
  1. 任务写「不要自己创建」, 规则只看到"创建"二字就按创建类代答;
  2. 选择卡没有任何依据时默认选第一项 = 瞎猜(删不删/用哪个账号);
  3. CodeBuddy 提问时把输入框换成「等你回答」卡片: 采不到选项、也答不上去。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_fork  # noqa: E402
import codebuddy_driver as cb  # noqa: E402

OPTS = ["我来提供内容", "写入占位文本", "创建空文件"]
CARD_TEXT = ("文件 'H:/x/real1.txt' 仍不存在。创建它时，第一行应写入什么内容？\n"
             "1\n我来提供内容\n2\n写入占位文本\n3\n创建空文件")


class TestCreateIntent(unittest.TestCase):
    def test_negated_create_verb_is_not_create_intent(self):
        self.assertFalse(agent_fork._wants_create(
            "读取 a.txt 的第一行。文件不存在就停下来问我，不要自己创建。"))
        self.assertFalse(agent_fork._wants_create(
            "如果文件不存在，不要创建任何文件，直接停下来问我应该写入什么内容。"))
        self.assertFalse(agent_fork._wants_create("读取 H:/x/a.txt 的第一行"))
        self.assertTrue(agent_fork._wants_create("在 H:/x/newdir 创建 a.txt"))
        self.assertTrue(agent_fork._wants_create("把结果写入 H:/x/a.txt"))
        self.assertTrue(agent_fork._wants_create("不要删除旧文件，另外新建 b.txt"))

    def test_read_missing_file_is_left_to_user(self):
        task = ("读取 H:/x/real1.txt 的第一行。文件不存在就停下来问我，不要自己创建。")
        ans = agent_fork.auto_respond({
            "state": "asking_clarification",
            "question": "文件 H:/x/real1.txt 不存在，请确认路径",
            "reply": "文件 H:/x/real1.txt 不存在。"}, task_text=task)
        self.assertIsNone(ans)


class TestNoBasisChoice(unittest.TestCase):
    def _card(self, options, question="创建它时，第一行应写入什么内容？"):
        return {"state": "asking_choice", "question": question, "options": options}

    def test_no_basis_is_left_to_user(self):
        self.assertIsNone(agent_fork.auto_respond(
            self._card(OPTS), task_text="读取 H:/x/real1.txt"))
        # 破坏性选项更不能默认选第一个
        self.assertIsNone(agent_fork.auto_respond(
            self._card(["删除原文件", "保留原文件"]), task_text="整理目录"))

    def test_evidence_still_auto_selects(self):
        self.assertIn("test_spec.py", agent_fork.auto_respond(
            self._card(["ts 文件", "js 文件", "test_spec.py"], "实际想要的是？"),
            task_text="写 test_spec.py"))
        self.assertIn("1200", agent_fork.auto_respond(
            self._card(["约 600 字", "约 1200 字（推荐）"], "篇幅？"),
            task_text="写一份文档"))

    def test_safe_continue_option_and_single_option(self):
        self.assertIn("跳过", agent_fork.auto_respond(
            self._card(["跳过", "删除全部"]), task_text="随便"))
        self.assertIn("Markdown 文档", agent_fork.auto_respond(
            self._card(["Markdown 文档"], "用哪种格式？"), task_text="随便"))


class TestAskingForContent(unittest.TestCase):
    def test_request_for_content_is_a_fork(self):
        # 2026-12-14 实测: 选了「我来提供内容」后执行体说这句话, 被判成已完成
        reply = "你选择了「我来提供内容」。请把文件内容发给我，我再创建文件并回复行数。"
        f = agent_fork.detect(reply)
        self.assertEqual(f["state"], "asking_clarification")
        self.assertTrue(agent_fork.is_actionable_fork(reply))
        # 没有内容可给时不能代答
        self.assertIsNone(agent_fork.auto_respond(f, task_text="检查 a.txt 是否存在"))

    def test_plain_completion_is_not_a_fork(self):
        reply = "已创建 H:/x/newdir/a.txt 并写入一行；第一行内容是：hello"
        self.assertFalse(agent_fork.is_actionable_fork(reply))

    def test_welcome_placeholder_is_not_a_fork(self):
        # 2026-12-14 WorkBuddy 实测: 空新会话欢迎页文案不能当追问
        self.assertFalse(agent_fork.is_actionable_fork(
            "今天帮你做些什么？@ 添加上下文，/调用技能与指令"))


class TestAskCard(unittest.TestCase):
    def test_option_index_from_answer_text(self):
        self.assertEqual(cb.ask_option_index("2", OPTS), 2)
        self.assertEqual(cb.ask_option_index("选 2", OPTS), 2)
        self.assertEqual(cb.ask_option_index("继续之前的任务:3", OPTS), 3)
        self.assertEqual(cb.ask_option_index("第二个", OPTS), 2)
        self.assertEqual(cb.ask_option_index("选「写入占位文本」。", OPTS), 2)
        self.assertEqual(cb.ask_option_index("按你之前的选择：选「创建空文件」。", OPTS), 3)
        self.assertEqual(cb.ask_option_index("文件路径是 H:/x。请先创建目录。", OPTS), 0)
        self.assertEqual(cb.ask_option_index("9", OPTS), 0)

    def test_composed_card_is_a_choice_fork(self):
        ask = {"present": True, "options": OPTS, "text": CARD_TEXT}
        out = cb._compose_ask("文件不存在，我已停下，未创建任何文件。", ask)
        self.assertIn("请选择：", out)
        self.assertIn("2. 写入占位文本", out)
        self.assertNotIn("输入自定义回答", out)
        f = agent_fork.detect(out)
        self.assertEqual(f["state"], "asking_choice")
        self.assertEqual(f["options"], OPTS)
        self.assertIn("第一行应写入什么内容", f.get("question") or "")
        self.assertTrue(agent_fork.is_actionable_fork(out))

    def test_composed_card_without_options_is_a_clarification(self):
        out = cb._compose_ask("", {"present": True, "options": [],
                                   "text": "要把它放到哪个目录？"})
        self.assertEqual(agent_fork.detect(out)["state"], "asking_clarification")
        self.assertTrue(agent_fork.is_actionable_fork(out))


class TestGenericForkLoop(unittest.TestCase):
    def test_same_question_after_same_answer_stops(self):
        import agent_router as ar
        reply = ("目标目录 H:/x/newdir 不存在，是否创建？请提供路径。\n"
                 "等你回复后我再继续。")
        calls = []

        def send_fn(text, timeout):
            calls.append(text)
            return reply          # 执行体原样再问

        with mock.patch.object(ar, "_dbg", lambda m: None):
            out = ar._fork_loop_generic(send_fn, reply, "在 H:/x/newdir 创建 a.txt",
                                        30.0, label="codebuddy")
        self.assertEqual(len(calls), 1)      # 不再重复灌同一条答案
        self.assertEqual(out, reply)


class TestLiveRegressionFixes(unittest.TestCase):
    def test_trae_queue_banner_classified_as_model_unavailable(self):
        import agent_errors
        banner = ("排队提醒\n当前模型请求量较高，你目前排在 1852 位。"
                  "可以尝试其他模型或切换到 Auto 模式，获得更流畅体验\n升级权益")
        self.assertEqual(agent_errors.classify(banner)["code"], "MODEL_UNAVAILABLE")

    def test_qwenwork_ensure_launches_when_window_absent(self):
        import os
        import tempfile
        import qwenwork_gui_driver as qw
        import agent_discovery
        with tempfile.NamedTemporaryFile(suffix=".exe", delete=False) as tf:
            fake_exe = tf.name
        try:
            states = iter([False, True])
            with mock.patch.object(qw, "window_alive", side_effect=lambda: next(states)), \
                 mock.patch.object(agent_discovery, "find_exe", return_value=fake_exe), \
                 mock.patch.object(os, "startfile", create=True) as m_start, \
                 mock.patch.object(qw.time, "sleep", lambda _: None):
                res = qw.ensure_qwenwork()
            self.assertEqual(res, "launched")
            m_start.assert_called_once()
        finally:
            os.unlink(fake_exe)


if __name__ == "__main__":
    unittest.main()
