# -*- coding: utf-8 -*-
"""技能目录 / 技能真调用 / Trae 回复收集 的离线契约测试（不启动 UI）。

背景(2026-12-12 实测):
  - Trae、豆包的"技能"曾是把 "/技能名 任务" 当纯文本发出去, 模型照常回答,
    旧探针只判非空回复 → 误判 PASS;
  - 各执行体能力表里的技能名是手写的, 与真实 `/` 菜单对不上;
  - Trae 在窗口最小化时读到的 DOM 是旧快照; SOLO 模式回复末尾会再渲染一次
    任务原文, 旧的 rfind 锚定正好锚到答案后面。
"""
import inspect
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tools"))

import agent_adapter  # noqa: E402
import agent_probe  # noqa: E402
import agent_router  # noqa: E402
import doubao_driver  # noqa: E402
import qwenwork_gui_driver  # noqa: E402
import skill_catalog  # noqa: E402
import trae_driver  # noqa: E402
import win_ocr  # noqa: E402

FIVE = ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork")
VALID_TAGS = {"payment", "external", "system", "ide"}


class TestSkillCatalog(unittest.TestCase):
    def test_every_active_agent_has_real_menu_data(self):
        for name in FIVE:
            items = skill_catalog.items_for(name)
            self.assertTrue(items, "%s 技能目录为空" % name)
            names = [x["name"] for x in items]
            self.assertEqual(len(names), len(set(names)),
                             "%s 技能名重复" % name)
            for x in items:
                for key in ("name", "kind", "group", "desc", "args", "tags"):
                    self.assertIn(key, x, "%s 缺字段 %s" % (x.get("name"), key))
                self.assertIn(x["kind"], ("skill", "command", "plugin"))
                self.assertTrue(x["name"].strip())
                self.assertFalse(set(x["tags"]) - VALID_TAGS,
                                 "%s 未知标签 %s" % (x["name"], x["tags"]))

    def test_collected_counts_match_live_menus(self):
        # 2026-12-12 实采: WB 技能26+指令4; CB Skills9+内置9+Commands9;
        # Trae 插件8+命令4+技能53; 豆包 快捷4+技能35(菜单标38, 滚动采集去重后);
        # QwenWork 7
        expect = {"workbuddy": 30, "codebuddy": 27, "trae": 65,
                  "doubao": 39, "qwenwork": 7}
        for name, n in expect.items():
            self.assertEqual(len(skill_catalog.items_for(name)), n, name)

    def test_hand_written_names_that_never_existed_are_gone(self):
        doubao = [x["name"] for x in skill_catalog.items_for("doubao")]
        for ghost in ("地图", "即梦", "Archify", "Check", "Health", "Hunt"):
            self.assertNotIn(ghost, doubao)
        self.assertIn("PDF", doubao)
        self.assertIn("操作电脑", doubao)

    def test_capabilities_are_built_from_catalog(self):
        caps = agent_adapter.all_capabilities()
        for name in FIVE:
            sk = caps[name]["skills"]
            items = skill_catalog.items_for(name)
            self.assertTrue(sk["invoke"], name)
            self.assertEqual(sk["count"], len(items), name)
            self.assertEqual(len(sk["items"]), len(items), name)
            catalog_names = {x["name"] for x in items}
            for ex in sk["examples"]:
                self.assertIn(ex, catalog_names, "%s examples 不在目录里: %s" % (name, ex))
            # list_skills 返回完整条目而不是只有名字
            got = agent_adapter.get_adapter(name).list_skills()
            self.assertTrue(all("desc" in x and "tags" in x for x in got), name)

    def test_skill_info_lookup(self):
        trae = agent_adapter.get_adapter("trae")
        self.assertEqual(trae.skill_info("/lark-im")["tags"], ["external"])
        self.assertIsNone(trae.skill_info("no-such-skill"))
        wb = agent_adapter.get_adapter("workbuddy")
        self.assertIn("payment", wb.skill_info("weixinpay-pay")["tags"])
        self.assertEqual(wb.skill_info("compact")["args"], "[摘要要求]")
        db = agent_adapter.get_adapter("doubao")
        self.assertEqual(db.skill_info("/PDF")["name"], "PDF")


class TestSkillGate(unittest.TestCase):
    def test_payment_skill_only_from_console(self):
        for src in ("console", "mcp", "xiaozhi", "recurring"):
            verdict, _ = agent_router._skill_gate(
                "weixinpay-pay", "workbuddy", src)
            self.assertEqual(verdict, "pass" if src == "console" else "deny", src)

    def test_external_skill_blocked_for_unattended_entries(self):
        self.assertEqual(
            agent_router._skill_gate("lark-im", "trae", "recurring")[0], "deny")
        self.assertEqual(
            agent_router._skill_gate("lark-im", "trae", "xiaozhi")[0], "deny")
        self.assertEqual(
            agent_router._skill_gate("lark-im", "trae", "console")[0], "pass")

    def test_unknown_skill_name_blocked_for_unattended_entries(self):
        self.assertEqual(
            agent_router._skill_gate("no-such-skill", "trae", "recurring")[0], "deny")
        self.assertEqual(
            agent_router._skill_gate("no-such-skill", "trae", "console")[0], "pass")

    def test_plain_skill_and_no_skill_pass(self):
        self.assertEqual(
            agent_router._skill_gate("pdf", "trae", "xiaozhi")[0], "pass")
        self.assertEqual(
            agent_router._skill_gate(None, "trae", "xiaozhi")[0], "pass")


class TestSkillIsReallyAttached(unittest.TestCase):
    """技能必须走真实的菜单选中流程, 不能退回"纯文本前缀"。"""

    def test_doubao_driver_takes_skill_and_types_real_keys(self):
        sig = inspect.signature(doubao_driver.send_and_collect)
        self.assertIn("skill", sig.parameters)
        src = inspect.getsource(doubao_driver._select_skill_async)
        self.assertIn("_SKILL_POPUP_ROW_JS", src)      # 等建议行
        self.assertIn("_SKILL_CHIP_COUNT_JS", src)     # 校验标签已插入
        # 豆包的斜杠菜单只认按键事件, 不能用 execCommand/insertText 糊过去
        self.assertNotIn("execCommand", src)
        self.assertNotIn("Input.insertText", src)

    def test_doubao_adapter_no_longer_prefixes_plain_text(self):
        src = inspect.getsource(agent_adapter.DoubaoAdapter.send)
        self.assertIn("skill=skill", src)
        self.assertNotIn('"/" + skill', src)

    def test_trae_adapter_clicks_popup_item_with_real_mouse(self):
        src = inspect.getsource(agent_adapter.TraeAdapter._select_skill_async)
        self.assertIn("_SKILL_ITEM_JS", src)
        self.assertIn("_ws_click(ws, item", src)
        self.assertIn("_SKILL_CHIP_JS", src)
        self.assertNotIn("_ws_dom_click_leaf", src)

    def test_trae_send_keeps_chip_and_skips_editor_click(self):
        sig = inspect.signature(trae_driver.send_and_collect)
        self.assertIn("skill_chip", sig.parameters)
        src = inspect.getsource(trae_driver._trae_send_async)
        self.assertIn("if skill_chip:", src)
        self.assertIn("技能标签在写入任务文本后丢失", src)


class TestTraeReplyCollection(unittest.TestCase):
    SOLO_TAIL = ("只回答数字 58+57，不要解释\n04:29\nTRAE\n\n115\n\n"
                 "只回答数字 31+17，不要解释\n11:42\nTRAE\n\n48\n\n2%\n"
                 "只回答数字 31+17，不要解释\n@ 添加上下文，/ 使用命令和技能")
    M = "只回答数字 31+17，不要解释"

    def test_solo_trailing_echo_does_not_hide_answer(self):
        seg = trae_driver._anchor_segment(self.SOLO_TAIL, self.M)
        self.assertEqual(trae_driver._clean_segment(seg, self.M), "48")

    def test_ide_style_tail(self):
        tail = "只回答数字 7+5，不要解释\n10:15\nTRAE\n\n12\n"
        seg = trae_driver._anchor_segment(tail, "只回答数字 7+5，不要解释")
        self.assertEqual(trae_driver._clean_segment(seg, "只回答数字 7+5，不要解释"),
                         "12")

    def test_numeric_answer_is_not_dropped_as_progress(self):
        m = "只回答数字 3+4，不要解释"
        tail = m + "\n09:00\nTRAE\n\n7\n\n2%\n"
        seg = trae_driver._anchor_segment(tail, m)
        self.assertEqual(trae_driver._clean_segment(seg, m), "7")

    def test_slash_prefixed_echo_when_skill_was_not_selected(self):
        # 旧缺陷形态: 发出去的是 "/任务原文"
        tail = "/只回答数字 12+30，不要解释\n12:02\nTRAE\n思考过程\n\n42\n\n2%\n"
        m = "只回答数字 12+30，不要解释"
        seg = trae_driver._anchor_segment(tail, m)
        self.assertEqual(trae_driver._clean_segment(seg, m), "42")

    def test_chip_prefixed_echo_line_is_removed(self):
        tail = "pdf\n只回答数字 12+30，不要解释\n12:07\nTRAE\n\n42\n\n2%\n"
        m = "只回答数字 12+30，不要解释"
        seg = trae_driver._anchor_segment(tail, m)
        self.assertEqual(trae_driver._clean_segment(seg, m), "42")

    def test_thinking_only_segment_has_no_candidate(self):
        # 模型还在「思考过程」: 段内只有回显/状态行, 不能当成稳定结论
        tail = self.M + "\n11:43\nTRAE\n思考过程\n"
        seg = trae_driver._anchor_segment(tail, self.M)
        self.assertEqual(trae_driver._clean_segment(seg, self.M), "")

    def test_repeated_identical_prompt_picks_latest_turn(self):
        turn = lambda ans: self.M + "\n11:40\nTRAE\n\n%s\n\n2%%\n" % ans  # noqa: E731
        tail = turn("40") + turn("41") + self.M + "\n11:42\nTRAE\n\n48\n\n2%\n" + self.M
        seg = trae_driver._anchor_segment(tail, self.M)
        self.assertEqual(trae_driver._clean_segment(seg, self.M), "48")

    def test_window_visibility_guard_is_wired(self):
        self.assertTrue(callable(trae_driver.ensure_visible))
        self.assertTrue(callable(trae_driver._ensure_visible_async))
        src = inspect.getsource(trae_driver._trae_send_async)
        self.assertIn("_ensure_visible_async(call)", src)
        self.assertIn("Trae 窗口不可见", src)
        # 发送校验的快照必须是 body 文本(旧代码拿面板尾部比 body, 恒不相等)
        self.assertIn("pre_body", src)
        # 新任务隔离: 跟进走 router.follow_up, 不经过 Adapter.send
        send_src = inspect.getsource(agent_adapter.TraeAdapter.send)
        self.assertIn("self.driver.ensure_visible()", send_src)
        self.assertIn("self.driver.new_task()", send_src)


class TestProbeSkillEvidence(unittest.TestCase):
    def test_chip_checkers_exist_for_dom_agents(self):
        for name in ("workbuddy", "codebuddy", "trae", "doubao"):
            self.assertIn(name, agent_probe._SKILL_SEEN_JS, name)
        # QwenWork 是纯 GUI: 没有 DOM 检查器, 证据由驱动从消息文本里给
        # (见 TestQwenWorkSkillEvidence), 读不到时如实标 unverified
        self.assertNotIn("qwenwork", agent_probe._SKILL_SEEN_JS)

    def test_fixture_skill_names_exist_in_catalog(self):
        cfg = agent_probe._load_cfg()
        for name in FIVE:
            skill = cfg["agents"][name]["skill"]["name"]
            names = {x["name"] for x in skill_catalog.items_for(name)}
            self.assertIn(skill, names, "%s 探针技能 %s 不在目录" % (name, skill))

    def test_missing_chip_fails_the_stage(self):
        class Fake:
            def send(self, prompt, skill=None, timeout=0):
                return "SKILL-OK"

        caps = {"skills": {"supported": True, "invoke": True}}
        cfg = {"agents": {"trae": {"skill": {"name": "pdf", "mode": "smoke"}}}}
        run_dir = ROOT / "data" / "capability_runs" / "_unit_test"
        orig = agent_probe._skill_chip_seen
        try:
            agent_probe._skill_chip_seen = lambda a, n, m: False
            r = agent_probe._run_skill(Fake(), "trae", caps, cfg, run_dir, 5)
            self.assertEqual(r["status"], "fail")
            self.assertEqual(r["chip"], "missing")
            self.assertIn("没有「pdf」的技能标签", r["error"])

            agent_probe._skill_chip_seen = lambda a, n, m: True
            r = agent_probe._run_skill(Fake(), "trae", caps, cfg, run_dir, 5)
            self.assertEqual(r["status"], "pass")
            self.assertEqual(r["chip"], "tagged")

            agent_probe._skill_chip_seen = lambda a, n, m: None
            r = agent_probe._run_skill(Fake(), "trae", caps, cfg, run_dir, 5)
            self.assertEqual(r["status"], "pass")
            self.assertEqual(r["chip"], "unverified")
        finally:
            agent_probe._skill_chip_seen = orig


class TestReplyCleaning(unittest.TestCase):
    """clean_reply: 各端采集带回的 UI 元信息不能混进答案(只做展示清理)。"""
    T = "只回答数字 31+17，不要解释"

    def test_codebuddy_tail_meta_is_stripped(self):
        # 2026-12-12 实测: 回复 'SKILL-OK' 后面跟着时间与模型名
        self.assertEqual(agent_adapter.clean_reply(
            "SKILL-OK\n刚刚\nXiaomi MiMo-V2.6-Pro", ""), "SKILL-OK")

    def test_relative_time_deeper_in_tail_cuts_stats(self):
        self.assertEqual(agent_adapter.clean_reply(
            "A\nB\n刚刚\n1,024\n积分: 0\nGLM-5.4", ""), "A\nB")

    def test_bare_time_line_at_end_is_removed(self):
        self.assertEqual(agent_adapter.clean_reply("48\n刚刚", ""), "48")
        self.assertEqual(agent_adapter.clean_reply("5 分钟前", ""), "")

    def test_time_line_followed_by_real_sentences_keeps_answer(self):
        raw = "第一行\n刚刚\n第二行是正文。\n第三行\n第四行\n第五行"
        self.assertEqual(agent_adapter.clean_reply(raw, ""), raw)

    def test_time_line_far_from_tail_is_kept(self):
        raw = "刚刚\n" + "\n".join("第%d行" % i for i in range(1, 9))
        self.assertEqual(agent_adapter.clean_reply(raw, ""), raw)

    def test_normal_answer_untouched(self):
        raw = "结果如下：\n\n1. 项目一\n2. 项目二"
        self.assertEqual(agent_adapter.clean_reply(raw, ""), raw)

    def test_numeric_answer_survives_anchor_and_cleaning(self):
        raw = self.T + "\n13:20\n豆包\n\n48\n"
        self.assertEqual(agent_adapter.clean_reply(raw, self.T), "48")

    DOC = "本次巡检覆盖了边缘节点与调度器，记录若干无关会话编号与重试次数。" * 8
    LONG = ("阅读下面的记录，只回答其中的工单编号（形如 WO-XXXX）。\n\n"
            + DOC[:150] + "【特别记录】工单编号 WO-7319，负责人老周。" + DOC[150:])

    def test_full_prompt_echo_is_removed(self):
        """CodeBuddy 新对话采到的是「提问全文 + 答案」(2026-12-13 trace): 找针题
        的针就在提问里, 不整段去掉就会把"模型没答"判成"找到了针"。"""
        raw = self.LONG + "\n00:48\nCodeBuddy\n已完成 6s\n\nWO-7319\n\n刚刚"
        self.assertEqual(agent_adapter.clean_reply(raw, self.LONG), "WO-7319")
        # 模型没答: 采集到的只有回显 → 清理后不能还留着针
        self.assertEqual(agent_adapter.clean_reply(self.LONG + "\n刚刚", self.LONG), "")

    def test_echo_with_different_whitespace_is_removed(self):
        # innerText 的换行数与原文不同(段落合并), 比对要去空白
        flat = self.LONG.replace("\n\n", "\n")
        self.assertEqual(agent_adapter.clean_reply(flat + "\n12:03\nCodeBuddy\n已完成 4s\nWO-7319",
                                                   self.LONG), "WO-7319")

    def test_answer_that_only_shares_the_head_is_kept(self):
        # 答案开头碰巧和提问一样、但没有提问的尾部 → strip_echo 不认定回显、不切
        # (之后仍按既有的"提问开头锚点"清理, 那是另一回事)
        raw = self.LONG[:40] + "：结论如下。\n1. 第一项\n2. 第二项"
        self.assertEqual(agent_adapter.strip_echo(raw, self.LONG), raw)
        self.assertEqual(agent_adapter.strip_echo("", self.LONG), "")
        self.assertEqual(agent_adapter.strip_echo(raw, ""), raw)

    def test_short_prompt_keeps_old_anchor_behaviour(self):
        self.assertEqual(agent_adapter.clean_reply(self.T + "\n13:20\n48\n", self.T), "48")


class TestQwenWorkSkillEvidence(unittest.TestCase):
    """纯 GUI(无 DOM): 技能标签证据 = 消息文本里提示词上一行 + OCR 读数。"""
    P = "只回答 SKILL-OK，不要解释"

    @staticmethod
    def _w(text, x=0, y=0, w=30, h=10):
        return {"text": text, "x": x, "y": y, "w": w, "h": h}

    def test_chip_is_the_line_above_the_prompt(self):
        # Ctrl+A/Ctrl+C 读出的真实文本(2026-12-12)
        text = ("体验反馈\r\n关闭\r\nweb-search\r\n 只回答 SKILL-OK，不要解释\r\n"
                "13:15\r\n\r\n任务已完成 20 秒\r\nSKILL-OK")
        self.assertEqual(qwenwork_gui_driver.chip_in_text(text, self.P), "web-search")

    def test_message_without_skill_has_no_evidence(self):
        text = " 只回答 SKILL-OK，不要解释\r\n13:15\r\n任务已完成 20 秒\r\nSKILL-OK"
        self.assertIsNone(qwenwork_gui_driver.chip_in_text(text, self.P))

    def test_attachment_name_above_prompt_is_not_a_tag(self):
        text = "attach_A.txt\r\n只回答附件验证码\r\n13:15\r\n已完成"
        self.assertIsNone(qwenwork_gui_driver.chip_in_text(text, "只回答附件验证码"))

    def test_mismatched_tag_fails_after_send(self):
        text = "web-search\r\n" + self.P + "\r\n13:15\r\n任务已完成 20 秒\r\nSKILL-OK"
        with self.assertRaises(qwenwork_gui_driver.QwenWorkGuiError) as cm:
            qwenwork_gui_driver._verify_skill_chip("find-skills", None, text, self.P)
        self.assertIn("web-search", str(cm.exception))
        # 发送前 OCR 已核对过就不再重复判
        qwenwork_gui_driver._verify_skill_chip("find-skills", "ocr", text, self.P)

    def test_probe_reads_driver_evidence(self):
        ev = qwenwork_gui_driver._LAST_SKILL
        old = dict(ev)
        try:
            ev.update(skill="find-skills", post="find-skills")
            self.assertTrue(agent_probe._skill_chip_seen("qwenwork", "find-skills", "x"))
            ev.update(post="web-search")
            self.assertFalse(agent_probe._skill_chip_seen("qwenwork", "find-skills", "x"))
            ev.update(post=None)
            self.assertIsNone(agent_probe._skill_chip_seen("qwenwork", "find-skills", "x"))
        finally:
            ev.clear()
            ev.update(old)

    def test_row_reading_maps_to_longest_catalog_name(self):
        names = {qwenwork_gui_driver._norm_name(n): n
                 for n in qwenwork_gui_driver._SKILL_NAMES}
        lead = lambda *texts: [self._w(t, i * 40) for i, t in enumerate(texts)]  # noqa: E731
        # 1 倍 OCR 把 qw-pages-supabase 拆成两段: 只认第 1 段会误判成 qw-pages
        self.assertEqual(qwenwork_gui_driver._assign(
            lead("qw-pages", "supabase", "P"), names), "qw-pages-supabase")
        self.assertEqual(qwenwork_gui_driver._assign(
            lead("qw-pages", "完整对话"), names), "qw-pages")
        self.assertEqual(qwenwork_gui_driver._assign(
            lead("qw", "aPP", "创建"), names), "qw-app")
        self.assertEqual(qwenwork_gui_driver._assign(
            lead("find", "-skills", "不要"), names), "find-skills")
        # pptx 行的真实读数: 读不出就是读不出, 不能凑一个近似的
        self.assertEqual(qwenwork_gui_driver._assign(
            lead("00t", "丫", "十", "Pn"), names), "")

    def test_lead_tokens_stop_at_first_non_ascii(self):
        row = [self._w("web-search", 10), self._w("搜索网络", 90),
               self._w("Prepare", 200), self._w("Supabase", 260)]
        self.assertEqual([t["text"] for t in qwenwork_gui_driver._lead_tokens(row)],
                         ["web-search"])

    def test_join_lead_restores_split_name(self):
        self.assertEqual(qwenwork_gui_driver._join_lead(
            [self._w("find"), self._w("-skills", 30)]), "find-skills")

    def test_shipped_in_source_tree(self):
        self.assertTrue((ROOT / "scripts" / "win_ocr.py").is_file())


class TestWinOcr(unittest.TestCase):
    """win_ocr 的行合并与按名定位(不调用系统 OCR)。"""
    T = "只回答 SKILL-OK，不要解释"

    @staticmethod
    def _w(text, x, y, w, h=11):
        return {"text": text, "x": x, "y": y, "w": w, "h": h}

    def test_find_text_joins_split_words_and_matches_whole_name(self):
        words = [self._w("find", 734, 385, 20), self._w("-skills", 756, 385, 42),
                 self._w("不要", 805, 386, 20), self._w("把本技能", 830, 385, 40),
                 self._w("qw-pages-supabase", 734, 488, 140),
                 self._w("qw-pages", 734, 521, 60)]
        self.assertEqual(win_ocr.find_text(words, "find-skills"), (734, 385, 64, 11))
        self.assertEqual(win_ocr.find_text(words, "qw-pages-supabase"),
                         (734, 488, 140, 11))
        # 'qw-pages' 必须落在自己那一行, 不能命中更长的 qw-pages-supabase
        self.assertEqual(win_ocr.find_text(words, "qw-pages"), (734, 521, 60, 11))
        self.assertIsNone(win_ocr.find_text(words, "pptx"))

    def test_region_restricts_hit(self):
        words = [self._w("find-skills", 730, 307, 64),   # 搜索框里输入的词
                 self._w("find-skills", 734, 385, 64)]   # 菜单行
        box = win_ocr.find_text(words, "find-skills", region=(700, 360, 1000, 640))
        self.assertEqual(box, (734, 385, 64, 11))

    def test_lines_merge_same_row(self):
        words = [self._w("qw", 734, 488, 20), self._w("pages", 758, 488, 34),
                 self._w("supabase", 796, 488, 70), self._w("Prepare", 880, 489, 40)]
        ln = win_ocr.lines(words)
        self.assertEqual(len(ln), 1)
        self.assertEqual(ln[0]["text"], "qw pages supabase Prepare")


class TestAttachmentMarker(unittest.TestCase):
    """附件探针判据: 整串命中, 或只有唯一随机后缀(模型省略了固定前缀)。"""
    M = "BC-DOUBAO-ACB571A7"

    def test_full_marker(self):
        self.assertEqual(agent_probe._marker_hit("验证码: " + self.M, self.M), "full")

    def test_suffix_only_is_labelled_not_faked(self):
        # 2026-12-12 豆包实测: 读了附件但只回后半段
        self.assertEqual(agent_probe._marker_hit("ACB571A7", self.M), "suffix")
        self.assertEqual(agent_probe._marker_hit("acb571a7", self.M), "suffix")

    def test_unrelated_reply_misses(self):
        self.assertEqual(agent_probe._marker_hit("65A61F+E3BD1A", self.M), "")
        self.assertEqual(agent_probe._marker_hit("", self.M), "")
        self.assertEqual(agent_probe._marker_hit(None, self.M), "")

    def test_short_tail_never_counts(self):
        self.assertEqual(agent_probe._marker_hit("1A2B3F", "BC-X-A-1A2B3F"), "suffix")
        self.assertEqual(agent_probe._marker_hit("1A2B", "BC-X-1A2B"), "")

    def test_canary_spells_out_the_code(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.txt"
            agent_probe._write_canary(p, self.M)
            self.assertEqual(p.read_text(encoding="utf-8"), "验证码: %s\n" % self.M)


class TestStopProbeSafety(unittest.TestCase):
    """停止探针的提示词必须无副作用(2026-12-12 实测『数到 100000』让 SOLO Agent
    往用户工作区写了一个 10 万行的文件)。"""

    def test_stop_prompt_forbids_tools_and_files(self):
        import inspect
        src = inspect.getsource(agent_probe._run_stop)
        self.assertIn("不要调用任何工具", src)
        self.assertIn("不要创建或修改任何文件", src)
        # 旧提示词(数到 100000)会让执行体写文件或反问, 必须已移除
        self.assertNotIn("每行一个数字", src)

    def test_trae_stop_targets_the_stop_icon_too(self):
        # SOLO 模式下发送按钮换成停止图标(无 aria-label); 只认「停止」按钮
        # 的旧实现在 SOLO 下永远返回 False
        import inspect
        self.assertIn("chat-input-v2-send-button-stop-icon",
                      trae_driver._STOP_ICON_SEL)
        src = inspect.getsource(trae_driver.stop)
        self.assertIn("_STOP_ICON_SEL", src)
        # 点了不等于停了: 必须确认停止控件消失
        self.assertIn("停止控件消失", src)

    def test_trae_send_clears_leftover_draft(self):
        # SOLO 任务被「向用户提问」打断后, 原提示词会回到输入框; 不清掉就会
        # 接到下一条任务前面一起发出去
        import inspect
        src = inspect.getsource(trae_driver._trae_send_async)
        self.assertIn("leftover draft", src)
        self.assertIn("残留草稿", src)

    def test_qwenwork_stop_verifies_it_actually_stopped(self):
        # 盲点一下就返回 True 是假能力: 任务刚发出时点到空白, 调用方以为
        # 已停止而不再重试, 任务会一路跑完。现在必须先看到「生成中」才点,
        # 点完必须看到「已停止」状态行。
        import inspect
        src = inspect.getsource(qwenwork_gui_driver.stop)
        self.assertIn("_running()", src)
        self.assertIn("_STOPPED_MARK", src)


class TestPackagedRuntimeDeps(unittest.TestCase):
    """离线完整包只内置 websockets: 不能有任何脚本硬依赖 pywin32。

    2026-12-12 VM 干净安装实测: QwenWork 驱动 `import win32api` 在打包运行时里
    直接失败, 能力表整段报错(skills 0 项) —— 开发机装了 pywin32 所以一直没暴露。
    """

    def test_only_qwenwork_gui_driver_touches_pywin32(self):
        users = []
        for p in sorted((ROOT / "scripts").glob("*.py")):
            if p.name == "win32_compat.py":
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            if any(("import " + m) in text for m in
                   ("win32api", "win32gui", "win32con", "win32clipboard",
                    "win32process", "pywintypes")):
                users.append(p.name)
        self.assertEqual(users, ["qwenwork_gui_driver.py"],
                         "新脚本引用了 pywin32, 打包运行时会缺依赖: %s" % users)

    def test_qwenwork_driver_falls_back_to_ctypes_shim(self):
        src = (ROOT / "scripts" / "qwenwork_gui_driver.py").read_text(encoding="utf-8")
        self.assertIn("win32_compat", src)
        self.assertIn("except ImportError", src)

    def test_driver_works_with_pywin32_blocked(self):
        import subprocess
        code = (
            "import sys; sys.path.insert(0, r'%s');\n"
            "BLOCK = {'win32api', 'win32gui', 'win32con', 'win32clipboard',\n"
            "         'win32process', 'pywintypes'}\n"
            "class B:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] in BLOCK:\n"
            "            raise ImportError('blocked')\n"
            "        return None\n"
            "sys.meta_path.insert(0, B())\n"
            "import qwenwork_gui_driver as d\n"
            "assert len(d.list_skills()) == 7\n"
            "assert d.win32api.__class__.__module__ == 'win32_compat'\n"
            "print('OK')\n" % (ROOT / "scripts"))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        self.assertIn("OK", r.stdout, r.stderr[-800:])

    def test_shipped_in_source_tree(self):
        self.assertTrue((ROOT / "scripts" / "win32_compat.py").is_file())


class TestDefaultModelPolicy(unittest.TestCase):
    """普通任务(未点名模型)必须落到低价档。

    2026-12-12 实测: Trae 芯片停在 MiniMax-M4 Max(最贵档), 探针/日常任务全都
    在用它, 当天把账号积分跑光。注册表 tiers 三档都是 Seed-Code, 但适配器直调
    (探针/控制台)根本不走 router 的 pick_model, 于是 model=None 保持原芯片。
    """

    def test_registry_defaults_are_the_cheap_tiers(self):
        self.assertEqual(agent_adapter.registry_default_model("trae"), "Seed-Code")
        self.assertEqual(agent_adapter.registry_default_model("codebuddy"), "Hy4Free")
        self.assertEqual(agent_adapter.registry_default_model("qoder"), "HungerG Free")
        # 2026-12-12: 豆包/QwenWork 也补上 tiers —— 新对话不沿用上一轮的芯片,
        # 适配器直调必须自己落到低价档(豆包 Lite 0.01x / QwenWork 标准·免费)
        self.assertEqual(agent_adapter.registry_default_model("doubao"), "豆包 2.1 Lite")
        self.assertEqual(agent_adapter.registry_default_model("qwenwork"), "标准")
        self.assertIsNone(agent_adapter.registry_default_model("unknown-agent"))

    def test_send_paths_apply_the_default(self):
        import inspect
        for cls in (agent_adapter.AgentAdapter, agent_adapter.TraeAdapter,
                    agent_adapter.WorkBuddyAdapter, agent_adapter.DoubaoAdapter,
                    agent_adapter.QwenWorkAdapter):
            src = inspect.getsource(cls.send)
            self.assertIn("registry_default_model", src, cls.__name__)
        # WB 注册表没有 tiers, 用与 router simple 档一致的兜底
        self.assertIn("Hy4 flash",
                      inspect.getsource(agent_adapter.WorkBuddyAdapter.send))

    def test_workbuddy_switches_model_inside_the_new_session(self):
        """WB 每个新会话默认套回 MiniMax-M4: 模型必须交给 driver 在新会话内切。

        2026-12-12 视觉复核: 适配器先在旧会话切到 Hy4 flash 再派发, 新会话
        仍用 MiniMax-M4(一条「回复暗号」消耗 ♢4.32)。
        """
        import inspect
        src = inspect.getsource(agent_adapter.WorkBuddyAdapter.send)
        self.assertIn("model_pref=model", src)
        self.assertNotIn("model_pref=model_pref", src)
        # 附件/技能路径: new_chat 之后才 select_model
        for fn in (agent_adapter.WorkBuddyAdapter.send,
                   agent_adapter.WorkBuddyAdapter._send_with_skill):
            s = inspect.getsource(fn)
            self.assertLess(s.index("new_chat()"), s.index("_select_in_session"),
                            fn.__name__)

    def test_workbuddy_plain_send_forwards_model_pref(self):
        ad = agent_adapter.WorkBuddyAdapter.__new__(agent_adapter.WorkBuddyAdapter)
        seen = {}

        class Drv:
            def deliver_and_collect(self, text, timeout=0, model_pref=None, **kw):
                seen["model_pref"] = model_pref
                return "ANSWER"

        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        out = ad.send("只回答数字 1+2，不要解释", timeout=5)
        self.assertEqual(out, "ANSWER")
        self.assertEqual(seen["model_pref"], "Hy4 flash")

    def test_follow_up_skips_new_chat_and_plain_send_opens_one(self):
        """会话语义(五端统一): 新任务=新会话; follow_up=True=续接当前会话。"""
        opened = []
        sent = []

        class Drv:
            def new_chat(self):
                opened.append(1)
                return True

            def send_and_collect(self, text, timeout=0):
                sent.append(text)
                return "ANSWER"

        ad = agent_adapter.AgentAdapter.__new__(agent_adapter.AgentAdapter)
        ad.name = "fake"
        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        # 桩: 裸基类没有实现 _send_text; 记录调用以断言跟进路径
        ad._send_text = lambda text, timeout: sent.append(text) or "ANSWER"
        agent_adapter._REGISTRY_CACHE = None  # 逼注册表真的读一次(空 dict 会当成"没有 tiers")
        try:
            # 裸基类没有 _send_text: new_chat 等 UI 步骤被跳过(桩模式),
            # 跟进路径不经过 UI 也应直接返回
            self.assertEqual(ad.send("新任务", timeout=5), "ANSWER")
            self.assertEqual(ad.send("接着说", timeout=5, follow_up=True), "ANSWER")
            self.assertEqual(sent, ["接着说"], "跟进只走 _send_follow_up")
        finally:
            agent_adapter._REGISTRY_CACHE = None

    def test_concrete_adapter_send_opens_new_session(self):
        """具体适配器(豆包): 新任务先 new_chat, 跟进不开。"""
        opened = []
        sent = []

        class Drv:
            def new_chat(self):
                opened.append(1)
                return True

            def select_model(self, name):
                return "verified:" + name

            def send_and_collect(self, text, timeout=0, **kw):
                sent.append(text)
                return "ANSWER"

        ad = agent_adapter.DoubaoAdapter.__new__(agent_adapter.DoubaoAdapter)
        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        agent_adapter._REGISTRY_CACHE = None  # 空 dict 会让默认档查成 None
        try:
            self.assertEqual(ad.send("新任务", timeout=5), "ANSWER")
            self.assertEqual(opened, [1])
            self.assertEqual(ad.send("接着说", timeout=5, follow_up=True), "ANSWER")
            self.assertEqual(opened, [1], "跟进不能再开新会话")
            self.assertEqual(sent, ["新任务", "接着说"])
        finally:
            agent_adapter._REGISTRY_CACHE = None

    def test_follow_up_is_declared_only_where_it_is_implemented(self):
        caps = agent_adapter.all_capabilities()
        for name in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork"):
            self.assertTrue(caps[name]["follow_up"], name)
        # 2026-12-12 实测(暗号两轮): CodeBuddy / QwenWork 的跟进都答得出上一轮
        # 记住的暗号, 此前标 false 的理由不成立
        for cls in (agent_adapter.CodeBuddyAdapter, agent_adapter.QwenWorkAdapter):
            self.assertIn("follow_up", inspect.getsource(cls.capabilities))


class TestCodeBuddyTabs(unittest.TestCase):
    """CodeBuddy 多标签: 元素可见性必须看祖先的 visibility, 不能只看 offsetParent。"""

    def test_visibility_helper_checks_ancestors(self):
        import codebuddy_driver as cb
        for const in (cb._BASE_JS, cb._FOCUS_JS, cb._ENTER_JS, cb._TAB_STATE_JS,
                      cb._SEND_PT_JS, cb._COUNT_JS):
            self.assertIn("visibility === 'hidden'", const)
            self.assertIn("shownAll(", const)

    def test_send_flow_never_picks_the_first_contenteditable(self):
        import inspect
        import codebuddy_driver as cb
        src = inspect.getsource(cb._cb_send_and_collect_async)
        self.assertNotIn("querySelector('[contenteditable=true]')", src)
        self.assertIn("_SELECT_ALL_JS", src)

    def test_readback_matches_with_boundary(self):
        import codebuddy_driver as cb
        self.assertTrue(cb._readback_matches("Hy4 flash", "Hy4Free"))
        self.assertTrue(cb._readback_matches("GLM-5.4", "GLM-5.4"))
        self.assertTrue(cb._readback_matches("DeepSeek V4.1 Flash 0.11x",
                                             "Deepseek-V4.1-Flash"))
        # 前缀相同不算: GLM-5.3 不能命中 GLM-5.3-Flash
        self.assertFalse(cb._readback_matches("GLM-5.3-Flash", "GLM-5.3"))
        self.assertFalse(cb._readback_matches("MiniMax-M4", "Hy4Free"))

    def test_blank_tab_rule(self):
        import codebuddy_driver as cb
        self.assertTrue(cb._tab_is_blank({"tab": "New Chat", "users": 0}))
        self.assertFalse(cb._tab_is_blank({"tab": "New Chat", "users": 2}))
        self.assertFalse(cb._tab_is_blank({"tab": "回复暗号或none", "users": 0}))


class TestAgentVision(unittest.TestCase):
    def test_evidence_names_cannot_escape_the_folder(self):
        import agent_vision as av
        img = mock.MagicMock()
        self.assertIsNone(av.save(img, "build", "../evil.png"))
        self.assertIsNone(av.save(img, "build", "a/b.png"))
        self.assertIsNone(av.save(img, "build", "a\\b.png"))

    def test_unavailable_capture_is_reported_as_unverified(self):
        import agent_vision as av
        with mock.patch.object(av, "capture", return_value=None):
            r = av.look("doubao", ["x"])
        self.assertIsNone(r["ocr"])
        self.assertEqual(r["hit"], [])
        self.assertEqual(r["miss"], ["x"])

    def test_shipped_in_source_tree(self):
        self.assertTrue((ROOT / "scripts" / "agent_vision.py").is_file())


class TestQwenWorkFollowUp(unittest.TestCase):
    def test_follow_up_does_not_open_a_new_task(self):
        import inspect
        import qwenwork_gui_driver as qw
        src = inspect.getsource(qw.send_and_collect)
        self.assertIn("follow_up", src)
        self.assertIn("_collect(hwnd, prompt, timeout, skill=skill)", src)
        # 停止标记只认「本次提示词之后」的, 否则上一轮留下的「已停止」会误判
        self.assertIn("at = text.rfind(prompt.strip())",
                      inspect.getsource(qw._collect))

    def test_model_chip_match_ignores_case_and_punctuation(self):
        import qwenwork_gui_driver as qw
        self.assertTrue(qw._chip_has("自动批准 v GLM-5.4", "GLM-5.4"))
        self.assertFalse(qw._chip_has("自动批准 v 标准", "GLM-5.4"))
        self.assertFalse(qw._chip_has("", "GLM-5.4"))


class TestDoubaoModelSwitch(unittest.TestCase):
    """豆包直调路径: model=None 也要落到低价档(新对话不沿用上一轮芯片)。"""

    def test_doubao_send_applies_default_model_after_new_chat(self):
        opened = []
        seen = []

        class Drv:
            def new_chat(self):
                opened.append(1)
                return True

            def select_model(self, name):
                seen.append(name)
                return "verified:" + name

            def send_and_collect(self, text, timeout=0, **kw):
                return "ANSWER"

        ad = agent_adapter.DoubaoAdapter.__new__(agent_adapter.DoubaoAdapter)
        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        agent_adapter._REGISTRY_CACHE = None  # 空 dict 会让默认档查成 None
        try:
            self.assertEqual(ad.send("只回答数字 1+2，不要解释", timeout=5), "ANSWER")
            self.assertEqual(opened, [1])
            self.assertEqual(seen, ["豆包 2.1 Lite"])
        finally:
            agent_adapter._REGISTRY_CACHE = None

    def test_qwenwork_send_applies_default_model(self):
        seen = []

        class Drv:
            def send_and_collect(self, text, timeout=0, **kw):
                seen.append(kw.get("model"))
                return "ANSWER"

        ad = agent_adapter.QwenWorkAdapter.__new__(agent_adapter.QwenWorkAdapter)
        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        agent_adapter._REGISTRY_CACHE = None  # 空 dict 会让默认档查成 None
        try:
            self.assertEqual(ad.send("hi", timeout=5), "ANSWER")
            self.assertEqual(seen, ["标准"])
        finally:
            agent_adapter._REGISTRY_CACHE = None

    def test_trae_send_selects_seed_code_when_model_is_none(self):
        ad = agent_adapter.TraeAdapter.__new__(agent_adapter.TraeAdapter)
        calls = []

        class Drv:
            def ensure_visible(self):
                return "visible"

            def new_task(self):
                return True

            def select_model(self, name):
                calls.append(name)
                return "verified:" + name

            def send_and_collect(self, text, timeout=0, skill_chip=False):
                return "42"

        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        out = ad.send("只回答数字 31+11", timeout=5)
        self.assertEqual(out, "42")
        self.assertEqual(calls, ["Seed-Code"])

    def test_explicit_model_still_wins(self):
        ad = agent_adapter.TraeAdapter.__new__(agent_adapter.TraeAdapter)
        calls = []

        class Drv:
            def ensure_visible(self):
                return "visible"

            def new_task(self):
                return True

            def select_model(self, name):
                calls.append(name)
                return "verified:" + name

            def send_and_collect(self, text, timeout=0, skill_chip=False):
                return "ok"

        ad.driver = Drv()
        ad.ensure = lambda: "ok"
        ad.send("hi", model="GLM-5.3", timeout=5)
        self.assertEqual(calls, ["GLM-5.3"])


class TestTaskTypeRouting(unittest.TestCase):
    """按任务类型选模型(2026-12-12): 复杂任务看谁擅长, 普通任务只看价格。"""

    def test_task_type_classification(self):
        cases = {
            "帮我写一个合并区间的 Python 函数，要单元测试": "code",
            "这段代码报错了，帮我调试一下": "code",
            "把这份 PDF 附件通读并总结成 3 条": "long_context",
            "从文本里提取姓名、金额、日期，输出 JSON": "extraction",
            "把这个句子翻译成英文": "translation",
            "写一份 200 字的产品介绍文案": "writing",
            "为什么 TCP 需要拥塞控制？分析一下原因": "reasoning",
            "今天几号": "general",
        }
        for text, want in cases.items():
            self.assertEqual(agent_router.classify_task_type(text), want, text)

    def test_complex_code_task_routes_to_a_code_model(self):
        text = "帮我实现一个 HTTP 服务，要求支持并发、日志和单元测试"
        for agent, want in (("workbuddy", "DeepSeek-V4-Pro"),
                            ("codebuddy", "GLM-5.4"),
                            ("trae", "DeepSeek-V4-Pro"),
                            ("qwenwork", "GLM-5.4")):
            self.assertEqual(
                agent_router.pick_model(text, agent, complexity="complex"),
                want, agent)

    def test_ordinary_tasks_stay_on_the_cheap_tier(self):
        for agent, want in (("codebuddy", "Hy4Free"),
                            ("trae", "Seed-Code"),
                            ("qwenwork", "标准"),
                            ("workbuddy", "Hy4 flash")):
            self.assertEqual(
                agent_router.pick_model("打开浏览器查一下天气", agent), want,
                "%s 普通任务落到了非低价档" % agent)

    def test_named_model_still_wins(self):
        self.assertEqual(
            agent_router.pick_model("用 kimi 总结这个文档", "workbuddy"),
            "Kimi-K3.1-Pro")

    def test_registry_by_task_only_contains_known_models(self):
        reg = json.loads((ROOT / "scripts" / "agent_registry.json").read_text(
            encoding="utf-8"))
        for agent, spec in reg.items():
            by_task = (spec.get("models") or {}).get("by_task") or {}
            if not by_task:
                continue
            # 以能力表为准(各端模型目录来源不同: catalog / GUI 菜单)
            ids = set(agent_adapter.get_adapter(agent).capabilities()
                      .get("models") or [])
            named = set(((spec.get("models") or {}).get("named") or {}).values())
            for ttype, chain in by_task.items():
                for m in chain:
                    self.assertTrue(m in ids or m in named,
                                    "%s.by_task[%s] 含未知模型 %s" % (agent, ttype, m))


class TestDoubaoNewUi(unittest.TestCase):
    """2026-12-12 新版豆包: 对话页没有模型芯片, 工作页才有。"""

    def test_new_task_opens_the_work_page(self):
        import doubao_driver as db
        src = db._NEW_CHAT_ITEM_JS
        # 必须优先点「新工作任务」; 新对话页没有模型选择器
        self.assertIn("新工作任务", src)
        self.assertIn("新对话", src)  # 只作兜底
        self.assertLess(src.index("新工作任务"), src.index("新对话"))
        # 新任务判据必须要求芯片出现(工作页特征)
        self.assertIn("after.get(\"chip\")", __import__("inspect").getsource(
            db._new_chat_async))

    def test_model_row_picks_the_innermost_element(self):
        import doubao_driver as db
        # 外层容器高度相同 → 取面积最小那层, 否则中心点落到别的行
        self.assertIn("ra.height * ra.width", db._FIND_ROW_JS)
        self.assertNotIn("b.getBoundingClientRect().height", db._FIND_ROW_JS)

    def test_modes_only_declare_the_work_page(self):
        caps = agent_adapter.get_adapter("doubao").capabilities()
        self.assertEqual(caps["modes"], ["工作"])

    def test_probe_effort_cycle_uses_levels_every_model_has(self):
        import agent_probe
        # Lite 只有低/中/高: 用 max 会假失败(实测 noOpt)
        self.assertEqual(agent_probe._EFFORT_CYCLE, ("low", "high"))


class TestQwenWorkModelReadback(unittest.TestCase):
    """QW 模型选择: 按名字 OCR 定位; 芯片「标 准」也要认成「标准」。"""

    def test_chip_match_ignores_spaces(self):
        import qwenwork_gui_driver as qw
        self.assertTrue(qw._chip_has("标 准", "标准"))
        self.assertTrue(qw._chip_has("GLM-5.4", "GLM-5.4"))

    def test_menu_rows_filter_the_sidebar(self):
        import inspect
        import qwenwork_gui_driver as qw
        src = inspect.getsource(qw._menu_rows)
        self.assertIn("wd * 0.55", src)
        # 纵向不能过滤: 菜单顶部的「标准/高级」就在上半屏, 卡 y 会让它们永远找不到
        self.assertNotIn("ht * 0.25", src)

    def test_ocr_row_is_preferred_over_index(self):
        import inspect
        import qwenwork_gui_driver as qw
        src = inspect.getsource(qw._select_model_inline)
        # 先按名字 OCR 命中并点击; 序号法只在前者失败后才走
        self.assertLess(src.index("rows = _menu_rows"), src.index("if hit:"))
        self.assertLess(src.index("if hit:"), src.index("# 兜底: 序号法"))
        self.assertIn("via=%s", src)


class TestModelBench(unittest.TestCase):
    """评测题库与判分器: 判分必须确定性、不靠人看。"""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "model_bench", ROOT / "tools" / "model_bench.py")
        self.mb = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mb)
        self.tasks = {t["id"]: t for t in self.mb.load_tasks()}

    def test_every_task_is_gradable_without_a_human(self):
        for tid, t in self.tasks.items():
            # 判分器认三种确定性判据: 正则 expect / 结构化字段 json_fields /
            # 关键词 must_have —— 至少要有一种, 否则这道题只能靠人看
            self.assertTrue(t.get("expect") or t.get("json_fields")
                            or t.get("must_have"), tid)
            self.assertIn(t["category"], self.mb.CATS, tid)
        self.assertIn("needle", self.tasks["long_context"])
        # 抽取题按语义比对(容忍千分位/中文日期), 不是正则
        self.assertIn("amount", self.tasks["extract_json"]["json_fields"])

    def test_grader_accepts_and_rejects_the_right_answers(self):
        cases = [
            ("arith", "423", True),
            ("arith", "答案是 423 哦", False),      # 要求只回答数字
            ("format_follow", "苹果\n香蕉\n橙子", True),
            ("format_follow", "1. 苹果\n2. 香蕉\n3. 橙子", False),
            ("extract_json",
             '{"name":"北京云杉科技有限公司","amount":"12480.5","date":"2026-03-08"}',
             True),
            ("extract_json", '{"name":"北京云杉科技有限公司"}', False),
            ("code_merge",
             "```python\ndef merge_intervals(intervals):\n"
             "    intervals.sort()\n    return []\n```", True),
            ("code_merge",
             "def merge_intervals(intervals):\n return []", False),
            ("reasoning", "12/5", True),
            ("reasoning", "3 小时", False),
        ]
        for tid, reply, want in cases:
            got = self.mb.grade(self.tasks[tid], reply)["ok"]
            self.assertEqual(got, want, "%s: %r" % (tid, reply))

    def test_long_context_needle_is_embedded_not_echoed(self):
        doc = self.mb._needle_doc(self.tasks["long_context"]["needle"])
        self.assertIn(self.tasks["long_context"]["needle"], doc)
        self.assertGreater(len(doc), 2000)
        # 每一份都不一样(防背题)
        self.assertNotEqual(doc, self.mb._needle_doc("WO-0001"))

    def test_cost_gate_blocks_paid_models_by_default(self):
        ok, why = self.mb._cost_ok("workbuddy", "Hy4 flash", 0.0)
        self.assertTrue(ok, why)
        ok, why = self.mb._cost_ok("workbuddy", "DeepSeek-V4-Pro", 0.0)
        self.assertFalse(ok, why)
        self.assertIn("0.51", why)


class TestVisionTimeout(unittest.TestCase):
    """视觉截图必须有硬超时: PrintWindow 在窗口忙碌时会无限阻塞(实测卡 20 分钟)。"""

    def test_blocked_capture_is_reported_as_unverified(self):
        import time as _t
        class Slow:
            @staticmethod
            def look(*a, **k):
                _t.sleep(2.0)
                return {"shot": None, "ocr": True, "hit": [], "miss": []}

        orig = agent_probe.agent_vision
        try:
            agent_probe.agent_vision = Slow
            t0 = _t.time()
            r = agent_probe._vision("workbuddy", ROOT / "data", "t", ["x"],
                                    timeout=0.2)
            self.assertLess(_t.time() - t0, 1.0)
            self.assertIsNone(r["ocr"])
            self.assertIn("超时", r["note"])
        finally:
            agent_probe.agent_vision = orig


class TestDoubaoCheckinVerdict(unittest.TestCase):
    """签到结论只能由服务端 code 决定; 按钮消失不算成功。"""

    def test_server_code_zero_is_success(self):
        import doubao_ui_checkin as ui
        self.assertTrue(ui._verdict(0, "", False, True)["ok"])

    def test_server_error_is_failure_even_if_button_gone(self):
        import doubao_ui_checkin as ui
        v = ui._verdict(710010702, "system error", False, True)
        self.assertFalse(v["ok"])
        self.assertEqual(v["code"], 710010702)

    def test_already_signed_is_success(self):
        import doubao_ui_checkin as ui
        v = ui._verdict(None, "", True, False)
        self.assertTrue(v["ok"])
        self.assertTrue(v["already"])

    def test_no_evidence_is_not_success(self):
        import doubao_ui_checkin as ui
        self.assertFalse(ui._verdict(None, "", False, False)["ok"])
        self.assertFalse(ui._verdict(None, "", False, True)["ok"])

    def test_real_click_runs_before_synthetic_click(self):
        # 用户手动点击(真实事件)能成功, 合成 React onClick 会被服务端按旧签名拒
        import inspect
        import doubao_ui_checkin as ui
        src = inspect.getsource(ui.run_async)
        i_real = src.index("_win_click(*_phys(m, btn[")
        i_react = src.index("_JS_REACT_CLICK")
        self.assertLess(i_real, i_react)


class TestDoubaoCheckinRealClickFirst(unittest.TestCase):
    """2026-12-13 次日签到验证(截图 + 网络时间线 trace)得出的三条规则。

    - 接口型复用 performance 里的旧 a_bogus, 服务端一律 710010702; 真点击让
      App 用自己的新签名发请求, 与用户手动点同一条链路 → 真点击优先;
    - 服务端对**真请求**也回了 710010702「系统错误」(App 弹「签到失败，请稍后
      重试」) → 这是上游失败, 再追加接口请求只会多几个失败请求;
    - 兜底点击曾落到别的窗口上(豆包不在前台), 被报成笼统的「点击无效」→
      点击前必须校验前台与遮挡, 失败原因要准确。
    """

    def _run_checkin(self, ui_result: dict):
        calls = {"iface": 0}

        async def fake_ui(_url):
            return dict(ui_result)

        async def fake_iface():
            calls["iface"] += 1
            return {"ok": True, "already": True, "source": "no_card"}

        import doubao_ui_checkin
        with mock.patch.object(doubao_driver, "ensure_doubao"), \
                mock.patch.object(doubao_driver, "_chat_url",
                                  return_value="ws://t"), \
                mock.patch.object(doubao_driver, "_checkin_async", fake_iface), \
                mock.patch.object(doubao_ui_checkin, "run_async", fake_ui):
            return doubao_driver.checkin(), calls

    def test_real_click_runs_before_interface(self):
        src = inspect.getsource(doubao_driver.checkin)
        self.assertLess(src.index("doubao_ui_checkin.run_async"),
                        src.index("_checkin_async()"))

    def test_server_rejection_does_not_add_interface_requests(self):
        r, calls = self._run_checkin(
            {"ok": False, "code": 710010702,
             "err": "server_code_710010702:系统错误", "via": "ui_click"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 710010702)
        self.assertEqual(calls["iface"], 0)

    def test_ui_success_skips_interface(self):
        r, calls = self._run_checkin({"ok": True, "already": False, "code": 0,
                                      "via": "ui_click"})
        self.assertTrue(r["ok"])
        self.assertEqual(calls["iface"], 0)

    def test_window_level_failure_falls_back_to_interface(self):
        for err in ("fg_failed", "point_occluded", "no_window",
                    "btn_absent(可能已签)", "ui_click_no_effect"):
            with self.subTest(err=err):
                r, calls = self._run_checkin({"ok": False, "err": err})
                self.assertEqual(calls["iface"], 1)
                self.assertEqual(r["ui_first"]["err"], err)

    def test_fg_ready_requires_foreground_and_unoccluded_point(self):
        import ctypes
        import doubao_ui_checkin as ui
        u32 = ctypes.windll.user32
        hwnd, other = 111, 222
        cases = [  # (前台窗口, 点击点归属, 期望可点, 期望原因)
            (hwnd, hwnd, True, ""),
            (other, hwnd, False, "fg_failed"),
            (hwnd, other, False, "point_occluded"),
        ]
        for fg, owner, want_ok, want_why in cases:
            with self.subTest(fg=fg, owner=owner), \
                    mock.patch.object(u32, "GetForegroundWindow", return_value=fg), \
                    mock.patch.object(u32, "WindowFromPoint", return_value=owner), \
                    mock.patch.object(u32, "GetAncestor", side_effect=lambda h, _f: h):
                self.assertEqual(ui._fg_ready(hwnd, 10, 10), (want_ok, want_why))

    def test_to_front_uses_attach_thread_input_when_locked_out(self):
        import ctypes
        import doubao_ui_checkin as ui
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        hwnd, other = 111, 222
        # 前台锁: 第一次置前被拒 → 挂到前台线程输入队列后再置前才成功
        seq = [other, other, other, hwnd]
        with mock.patch.object(u32, "IsIconic", return_value=0), \
                mock.patch.object(u32, "SetForegroundWindow", return_value=0), \
                mock.patch.object(u32, "BringWindowToTop", return_value=0), \
                mock.patch.object(u32, "GetForegroundWindow",
                                  side_effect=lambda: seq.pop(0)), \
                mock.patch.object(k32, "GetCurrentThreadId", return_value=1), \
                mock.patch.object(u32, "GetWindowThreadProcessId",
                                  return_value=2), \
                mock.patch.object(u32, "AttachThreadInput", return_value=1) as att:
            self.assertTrue(ui._to_front(hwnd))
        self.assertEqual(att.call_count, 2)      # 挂上 + 摘下
        seq = [other, other, other, other]
        with mock.patch.object(u32, "IsIconic", return_value=0), \
                mock.patch.object(u32, "SetForegroundWindow", return_value=0), \
                mock.patch.object(u32, "BringWindowToTop", return_value=0), \
                mock.patch.object(u32, "GetForegroundWindow",
                                  side_effect=lambda: seq.pop(0)), \
                mock.patch.object(k32, "GetCurrentThreadId", return_value=1), \
                mock.patch.object(u32, "GetWindowThreadProcessId",
                                  return_value=2), \
                mock.patch.object(u32, "AttachThreadInput", return_value=1):
            self.assertFalse(ui._to_front(hwnd))


class TestStopControls(unittest.TestCase):
    """停止控件的实测差异(2026-12-12)。

    CodeBuddy: 停止控件是 DIV + aria「点击停止 · 连按两次 Esc」, 旧实现只扫
    <button> 且 aria 必须等于「停止」→ 永远 False。
    豆包: 三种入口(发送方块/loading 圆环/Esc)都停不下来 → 能力表必须标 false。
    """

    def test_trae_turn_state_detects_manual_abort(self):
        """Trae 手动终止态(2026-12-13 截图 + DOM): 点停止后 SOLO 不出完成卡,
        本轮状态条变成「手动终止输出」, 停止图标与流式类名同时消失。旧采集循环
        不认识它, 按稳定判停还要再等 15s+ —— 实测停止后 20s 驱动仍未返回。"""
        import trae_driver
        js = trae_driver._TURN_STATE_JS
        self.assertIn("aborted:aborted", js)
        self.assertIn(".latest-assistant-bar .status-text", js)
        self.assertIn("\\u624b\\u52a8\\u7ec8\\u6b62", js)       # 手动终止
        src = inspect.getsource(trae_driver)
        i_ab = src.index('if sd.get("aborted") and not sd.get("streaming"):')
        i_stable = src.index("if stable >= 3 and (not streaming or stable >= 8):")
        self.assertLess(i_ab, i_stable)                        # 终止态优先于稳定判停
        self.assertIn("Trae 本轮已被手动终止输出, 没有生成正文", src)
        # 终止标记行是 UI 状态, 不能混进回复正文
        seg = "只回答数字 1+1\n01:23\nTRAE\n手动终止输出"
        self.assertNotIn("手动终止输出", trae_driver._clean_segment(seg, "只回答数字"))

    def test_trae_turn_state_detects_upstream_error_card(self):
        """Trae 输入超过模型上下文(2026-12-13 实测 40 万字 ≈ 356k token): 本轮不出
        正文, 只有一张「上下文长度已超过最大限制。 (4026)」报错卡
        (.core-error-card)。旧循环不认识它, 干等到超时 —— 实测白等 420s。"""
        import agent_router
        import trae_driver
        self.assertIn(".core-error-card", trae_driver._TURN_STATE_JS)
        self.assertIn("error:error", trae_driver._TURN_STATE_JS)
        src = inspect.getsource(trae_driver)
        i_err = src.index('if sd.get("error") and not streaming:')
        i_stable = src.index("if stable >= 3 and (not streaming or stable >= 8):")
        self.assertLess(i_err, i_stable)
        self.assertIn("Trae 本轮报错, 任务未执行", src)
        # 这类错误原样重试没有意义 → 路由按永久错误处理
        self.assertIn("上下文长度已超过最大限制", agent_router._PERMANENT)
    def test_codebuddy_stop_matches_div_and_partial_aria(self):
        import codebuddy_driver
        import inspect
        src = inspect.getsource(codebuddy_driver.stop)
        self.assertIn("[aria-label]", src)
        self.assertIn("stop|abort", src)  # JS 里是 /\\u505c\\u6b62|stop|abort/i
        self.assertIn("slider", src)  # 排除 discrete-slider 的刻度元素

    def test_codebuddy_fixture_enables_stop(self):
        cfg = agent_probe._load_cfg()
        self.assertTrue((cfg["agents"]["codebuddy"] or {}).get("stop"))

    def test_doubao_stop_is_not_claimed_on_the_work_page(self):
        """新版 UI 复核(截图): 工作页生成期间只有麦克风，没有停止控件。

        代码里仍保留对话页圆钮的实现(发送箭头 M20 9… ↔ 圆环方块 M12 0.5…),
        但任务跑在工作页，所以能力表必须标 false 并写明原因 —— 不给控制台一个
        "按了没反应"的按钮。
        """
        import doubao_driver
        import inspect
        caps = agent_adapter.get_adapter("doubao").capabilities()
        self.assertFalse(caps.get("stop"))
        self.assertIn("工作", caps.get("stop_reason") or "")
        src = inspect.getsource(doubao_driver.stop)
        self.assertIn("M12 0.5", src)          # 对话页/旧版的圆钮实现保留
        self.assertIn("WindowFromPoint", src)
        self.assertIn("mouse_event", src)

    def test_doubao_fixture_skips_stop_probe(self):
        cfg = agent_probe._load_cfg()
        self.assertFalse((cfg["agents"]["doubao"] or {}).get("stop"))


if __name__ == "__main__":
    unittest.main()
