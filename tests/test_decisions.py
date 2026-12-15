# -*- coding: utf-8 -*-
"""Decision ledger (2026-12-14).

待处理/待确认是一种状态收集: 每次分叉决策都要结构化落账(自动/命中偏好/
用户/转人工), 用户对同一张选择卡的处理要能学成偏好, 下次自动照此选。
路由层规则给得出安全答案时必须真的续答, 而不是只标成"等你处理"。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_fork  # noqa: E402
import decisions  # noqa: E402
import task_state  # noqa: E402


def _choice_fork(question="你想创建哪种文件？", options=None):
    return {"state": "asking_choice", "question": question,
            "options": options or ["Word 文档 (.docx)", "Markdown 文档 (.md)"]}


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        self._saved = (decisions.DATA_DIR, decisions.LOG_FILE,
                      decisions.PREFS_FILE, task_state.STATE_FILE,
                      task_state._cache)
        decisions.DATA_DIR = tmp
        decisions.LOG_FILE = tmp / "decisions.jsonl"
        decisions.PREFS_FILE = tmp / "decision_prefs.json"
        task_state.STATE_FILE = tmp / "task_state.json"
        task_state._cache = None
        agent_fork.set_task_context("", "")

    def tearDown(self):
        (decisions.DATA_DIR, decisions.LOG_FILE, decisions.PREFS_FILE,
         task_state.STATE_FILE, task_state._cache) = self._saved
        self.tmp.cleanup()

    def log(self):
        return decisions.recent(500)


class TestLedger(_Base):
    def test_record_writes_log_and_mirrors_on_task(self):
        task_state.create_task("t1", "workbuddy", "写个文件")
        decisions.record("t1", "workbuddy", _choice_fork(), "auto",
                         answer="请选择第一个方案。", rule="first_option")
        rows = self.log()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "auto")
        self.assertEqual(rows[0]["rule"], "first_option")
        self.assertEqual(rows[0]["kind_label"], "选择")
        mirror = task_state.get_task("t1")["decisions"]
        self.assertEqual(mirror[-1]["decision_label"], "规则自动")

    def test_norm_folds_paths_and_digits(self):
        self.assertEqual(decisions.norm_text("是否覆盖 C:/x/a1.txt?"),
                         decisions.norm_text("是否覆盖 D:\\y\\b22.txt？"))
        self.assertNotEqual(decisions.norm_text("是否覆盖 a.txt"),
                            decisions.norm_text("是否删除 a.txt"))

    def test_match_choice(self):
        opts = ["Word 文档 (.docx)", "Markdown 文档 (.md)"]
        self.assertEqual(decisions.match_choice(opts, "2"), opts[1])
        self.assertEqual(decisions.match_choice(opts, "选 2"), opts[1])
        self.assertEqual(decisions.match_choice(opts, "第 2 个"), opts[1])
        self.assertEqual(decisions.match_choice(opts, "用 Markdown 文档 (.md)"),
                         opts[1])
        self.assertIsNone(decisions.match_choice(opts, "随便"))
        self.assertIsNone(decisions.match_choice(opts, "9"))

    def test_learn_and_remember_same_card(self):
        task_state.create_task("t1", "workbuddy", "建文档")
        pending = {"state": "asking_choice",
                   "question": "你想创建哪种文件？(1/2)",
                   "options": ["Word 文档 (.docx)", "Markdown 文档 (.md)"]}
        decisions.note_user_answer("t1", "workbuddy", pending, "2")
        self.assertEqual(
            decisions.remembered_choice("workbuddy", _choice_fork()),
            "Markdown 文档 (.md)")
        # 换了执行体不算同一张卡; 选项集变了也不算
        self.assertIsNone(decisions.remembered_choice("trae", _choice_fork()))
        self.assertIsNone(decisions.remembered_choice(
            "workbuddy", _choice_fork(options=["PDF 文档", "图片"])))
        rows = self.log()
        self.assertEqual(rows[0]["decision"], "user")
        self.assertEqual(rows[0]["rule"], "matched_option")

    def test_conflicting_choices_are_not_guessed(self):
        pending = {"state": "asking_choice", "question": "先做哪一步？",
                   "options": ["先整理目录", "先写正文"]}
        f = {"state": "asking_choice", "question": "先做哪一步？",
             "options": ["先整理目录", "先写正文"]}
        decisions.learn("workbuddy", f, "先整理目录")
        decisions.learn("workbuddy", f, "先写正文")
        self.assertIsNone(decisions.remembered_choice("workbuddy", f))
        decisions.learn("workbuddy", f, "先整理目录")
        self.assertEqual(decisions.remembered_choice("workbuddy", f),
                         "先整理目录")
        item = decisions.prefs()[0]
        self.assertEqual(item["count"], 3)
        self.assertTrue(decisions.forget(item["key"]))
        self.assertIsNone(decisions.remembered_choice("workbuddy", f))

    def test_confirmation_is_recorded_but_never_learned(self):
        pending = {"state": "asking_confirmation",
                   "question": "是否删除 C:/Windows/x.txt？", "options": []}
        decisions.note_user_answer("t1", "workbuddy", pending, "确认执行")
        self.assertEqual(self.log()[0]["decision"], "user")
        self.assertEqual(decisions.prefs(), [])
        self.assertIsNone(decisions.remembered_choice(
            "workbuddy", {"state": "asking_confirmation",
                          "question": "是否删除 C:/Windows/x.txt？"}))

    def test_stats_and_view(self):
        f = _choice_fork()
        decisions.record("a", "workbuddy", f, "auto", answer="x", rule="first_option")
        decisions.record("b", "workbuddy", f, "deferred")
        decisions.record("c", "trae", f, "deferred")
        decisions.record("d", "trae", f, "learned", rule="learned_preference")
        st = decisions.stats(days=1)
        self.assertEqual(st["total"], 4)
        self.assertEqual(st["by_decision"]["auto"], 1)
        self.assertEqual(st["by_decision"]["learned"], 1)
        self.assertEqual(st["by_decision"]["deferred"], 2)
        self.assertEqual(st["auto_rate"], 50.0)
        self.assertEqual(st["by_agent"]["trae"], 2)
        # 反复转人工的问题按"执行体·问题"聚合
        self.assertEqual(sum(q["count"] for q in st["top_deferred"]), 2)
        view = decisions.view(limit=10)
        self.assertEqual(len(view["items"]), 4)
        self.assertEqual(view["items"][0]["task_id"], "d")


class TestAutoRespondWithMemory(_Base):
    def test_no_task_context_means_no_ledger_row(self):
        # 有依据的选择(产品推荐)才会自动答; 没有任务上下文时不落账
        fork = {"state": "asking_choice", "question": "篇幅？",
                "options": ["约 600 字", "约 1200 字（推荐）"]}
        ans = agent_fork.auto_respond(fork, task_text="写一份文档")
        self.assertIn("1200", ans)
        self.assertEqual(self.log(), [])

    def test_learned_preference_is_used_and_recorded(self):
        fork = {"state": "asking_choice", "question": "请选择处理方式",
                "options": ["在当前工作区新建文件", "提供真实路径"]}
        decisions.learn("workbuddy", fork, "提供真实路径")
        task_state.create_task("t1", "workbuddy", "写点东西")
        agent_fork.set_task_context("t1", "workbuddy", "Hy4 flash")
        ans = agent_fork.auto_respond(fork, task_text="写点东西")
        self.assertIn("按你之前的选择", ans)
        self.assertIn("提供真实路径", ans)
        row = self.log()[0]
        self.assertEqual(row["decision"], "learned")
        self.assertEqual(row["rule"], "learned_preference")
        self.assertEqual(row["model"], "Hy4 flash")
        self.assertEqual(row["task_id"], "t1")

    def test_task_path_evidence_beats_learned_preference(self):
        fork = {"state": "asking_choice", "question": "请选择处理方式",
                "options": ["提供真实路径", "在当前工作区新建文件"]}
        decisions.learn("workbuddy", fork, "在当前工作区新建文件")
        agent_fork.set_task_context("t2", "workbuddy")
        ans = agent_fork.auto_respond(fork, task_text="读取 H:/notes/a.txt 的内容")
        self.assertIn("H:/notes/a.txt", ans)
        self.assertEqual(self.log()[0]["rule"], "task_path")

    def test_rule_is_tagged_per_call(self):
        fork = {"state": "asking_choice", "question": "请选择",
                "options": ["方案 A（推荐）", "方案 B"]}
        agent_fork.set_task_context("t3", "workbuddy")
        agent_fork.auto_respond(fork, task_text="随便")
        self.assertEqual(self.log()[-1]["rule"], "recommended")


class TestRouterSettle(_Base):
    def setUp(self):
        super().setUp()
        import agent_router as ar
        self.ar = ar
        self.patches = [mock.patch.object(ar, "_notify_needs_user"),
                        mock.patch.object(ar, "_dbg", lambda m: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def _mk(self, tid, text):
        task_state.create_task(tid, "workbuddy", text)
        return tid

    def test_safe_confirmation_is_answered_not_parked(self):
        target = str(Path.home() / "Desktop" / "a.txt").replace("\\", "/")
        tid = self._mk("s1", "把结果写入 " + target)
        reply = "文件已存在，是否覆盖 %s？请确认后我继续。" % target
        done = "已覆盖写入完成。"
        with mock.patch.object(self.ar, "follow_up",
                               return_value={"ok": True, "speak": done}) as fu:
            st = self.ar._settle_fork(tid, reply, "把结果写入 " + target,
                                      "workbuddy", model="Hy4 flash")
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["speak"], done)
        self.assertEqual(fu.call_count, 1)
        self.assertIn("确认执行", fu.call_args.args[1])
        labels = [e["label"] for e in task_state.get_task(tid)["events"]]
        self.assertIn("自动决策·确认", labels)
        row = self.log()[0]
        self.assertEqual((row["decision"], row["rule"], row["task_id"]),
                         ("auto", "question_path_whitelisted", "s1"))

    def test_choice_without_history_goes_to_user_with_options(self):
        tid = self._mk("s2", "帮我建个文档")
        reply = ("你想创建哪种文件？\n1/2\n1\nWord 文档 (.docx)\n"
                 "2\nMarkdown 文档 (.md)")
        with mock.patch.object(self.ar, "follow_up") as fu:
            st = self.ar._settle_fork(tid, reply, "帮我建个文档", "workbuddy")
        self.assertEqual(st["status"], task_state.AWAITING_INPUT)
        fu.assert_not_called()
        t = task_state.get_task(tid)
        self.assertEqual(t["needs_action"]["kind"], "choice")
        self.assertEqual(len(t["fork_pending"]["options"]), 2)
        self.assertEqual(self.log()[0]["decision"], "deferred")

    def test_unsafe_confirmation_fails_visibly(self):
        tid = self._mk("s3", "清理系统目录")
        reply = "是否删除 C:/Windows/System32/drivers/hosts？请确认后我继续。"
        st = self.ar._settle_fork(tid, reply, "清理系统目录", "workbuddy")
        self.assertEqual(st["status"], "failed")
        self.assertEqual(st["error"]["code"], "CONFIRM_REQUIRED")
        self.assertEqual(task_state.get_task(tid)["needs_action"]["kind"],
                         "confirm")

    def test_repeated_asking_stops_after_rounds(self):
        target = str(Path.home() / "Desktop" / "b.txt").replace("\\", "/")
        tid = self._mk("s4", "写入 " + target)
        reply = "是否覆盖 %s？请确认后我继续。" % target
        with mock.patch.object(self.ar, "follow_up",
                               return_value={"ok": True, "speak": reply}) as fu:
            st = self.ar._settle_fork(tid, reply, "写入 " + target,
                                      "workbuddy", rounds=1)
        self.assertEqual(fu.call_count, 1)
        self.assertEqual(st["status"], "failed")
        self.assertIn("仍在追问", self.log()[0]["reason"])

    def test_learned_choice_is_answered(self):
        fork = {"state": "asking_choice", "question": "请选择处理方式",
                "options": ["在当前工作区新建文件", "提供真实路径"]}
        decisions.learn("workbuddy", fork, "提供真实路径")
        tid = self._mk("s5", "写点东西")
        reply = "请选择处理方式\n1/2\n1\n在当前工作区新建文件\n2\n提供真实路径"
        with mock.patch.object(self.ar, "follow_up",
                               return_value={"ok": True, "speak": "好的，已完成。"}):
            st = self.ar._settle_fork(tid, reply, "写点东西", "workbuddy")
        self.assertEqual(st["status"], "done")
        self.assertEqual(self.log()[0]["decision"], "learned")

    def test_user_answer_is_recorded_and_learned(self):
        tid = self._mk("s6", "建个文档")
        task_state.set_meta(tid, "fork_pending", {
            "state": "asking_choice", "question": "你想创建哪种文件？",
            "options": ["Word 文档 (.docx)", "Markdown 文档 (.md)"]})
        pending = self.ar._pending_fork(tid)
        rec = self.ar._note_user_decision(tid, "workbuddy", "2", pending)
        self.assertEqual(rec["decision"], "user")
        self.assertEqual(
            decisions.remembered_choice("workbuddy", _choice_fork()),
            "Markdown 文档 (.md)")
        labels = [e["label"] for e in task_state.get_task(tid)["events"]]
        self.assertIn("你已处理", labels)
        # 发送成功后待办被清掉: 没有待办分叉的普通跟进不记账
        task_state.set_meta(tid, "fork_pending", None)
        self.assertIsNone(self.ar._note_user_decision(tid, "workbuddy", "再来一个"))
        # 只学到一次: 同一答复重试不会重复计票
        self.assertEqual(decisions.prefs()[0]["count"], 1)


if __name__ == "__main__":
    unittest.main()
