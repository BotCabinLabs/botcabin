# -*- coding: utf-8 -*-
"""模型参数目录 / 输入长度闸 / 按上下文择模 的离线契约测试（不启动 UI）。

背景(2026-12-13 实测):
  - WorkBuddy / CodeBuddy 输入框有 100,000 字硬上限, 超出部分被**静默截断**
    (界面无提示) —— 任务看着发出去了, 实际只发了前半段;
  - Trae 上 Seed-Code 约 178k token 通过、约 356k token 报上下文超限(4026);
  - 豆包上 豆包 2.1 Lite 约 178k token 通过、约 356k token 不报错但答非所问;
  - 上下文档位 / 思考强度是**产品在客户端里按模型给的**(WorkBuddy 信息卡与上下文
    用量圆环、CodeBuddy / Trae 悬浮模型行的弹出层), 厂商 API 数字只是旁证。
所以: 产品档位 / 厂商口径 / 沿用值 / 实测边界分层、各带来源; 拦截只认实测硬事实;
超限绝不截断后发送。
"""
import copy
import inspect
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_adapter  # noqa: E402
import agent_router  # noqa: E402
import doubao_driver  # noqa: E402
import model_catalog  # noqa: E402

REGISTRY = ROOT / "scripts" / "agent_registry.json"
FIXTURE = ROOT / "tests" / "fixtures" / "model_params.json"
_CJK = "巡检记录边缘节点调度器对象存储网关会话编号重试次数本次覆盖了与里包含若干无关的"


def cjk(n: int) -> str:
    return (_CJK * (n // len(_CJK) + 1))[:n]


def _reg(**enabled) -> dict:
    """真实注册表的副本, 开关按测试需要固定(不依赖用户当下的启停状态)。"""
    base = json.loads(REGISTRY.read_text(encoding="utf-8"))
    want = {"workbuddy": True, "codebuddy": True, "trae": True, "doubao": True,
            "qwenwork": True}
    want.update(enabled)
    for name, spec in base.items():
        if isinstance(spec, dict):
            spec["enabled"] = bool(want.get(name, False))
    return base


class TestVendorCatalog(unittest.TestCase):
    """① 厂商官方口径: 逐条带出处; 每个模型都挂得上厂商键。"""

    def test_counts_are_unchanged_and_qwenwork_is_in_the_catalog(self):
        for agent, n in (("workbuddy", 19), ("codebuddy", 17), ("trae", 23),
                         ("qoder", 20), ("doubao", 18), ("qwenwork", 15)):
            self.assertEqual(len(model_catalog.catalog_for(agent)), n, agent)

    def test_every_model_maps_to_a_known_vendor_key(self):
        for agent, models in model_catalog.CATALOGS.items():
            for m in models:
                self.assertIn(m["key"], set(model_catalog.VENDOR) | {None},
                              "%s/%s 的厂商键不存在" % (agent, m["id"]))

    def test_official_numbers_for_each_model_family(self):
        v = model_catalog.VENDOR
        # 混元: 1024k 上下文 / 最大输入 960k / 输出 64k; Hy4 与 flash 支持图片
        self.assertEqual((v["hy4"]["context"], v["hy4"]["max_input"],
                          v["hy4"]["max_output"]),
                         (1_048_576, 983_040, 65_536))
        self.assertTrue(v["hy4"]["vision"])
        self.assertTrue(v["hy4-flash"]["vision"])
        # 智谱: 全系 1M / 128K; 5.3 与 5.2 纯文本, 5.4 与 5.3-Flash 收图收视频
        for k in ("glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx", "glm-5.2"):
            self.assertEqual((v[k]["context"], v[k]["max_output"]),
                             (1_000_000, 131_072), k)
        self.assertEqual((v["glm-5.4"]["vision"], v["glm-5.4"]["video"]), (True, True))
        self.assertFalse(v["glm-5.3"]["vision"])
        self.assertFalse(v["glm-5.2"]["vision"])
        # 字节: 0915 版 1024K, Turbo 256K; 输出 256K
        self.assertEqual(v["doubao-2.1-lite"]["context"], 1_048_576)
        self.assertEqual(v["doubao-2.1-pro"]["max_output"], 262_144)
        self.assertEqual(v["seed-2.1-turbo"]["context"], 262_144)
        self.assertEqual(v["seed-evolving"]["context"], 1_048_576)
        # Seed-Code 方舟列表里没有 → 只有媒体口径
        self.assertEqual(v["seed-code"]["conf"], "media")
        self.assertEqual(v["seed-code"]["context"], 262_144)
        # Kuka-T 只有 Trae 的限时活动, 参数无官方口径
        self.assertEqual(v["kuka-t"]["conf"], "unknown")
        self.assertEqual(v["kuka-t"]["context"], 0)
        # Qwen: 1M / 最大输入 991,808 / 输出 131,072
        for k in ("qwen4-max", "qwen3.8-max", "qwen3.8-flash"):
            self.assertEqual((v[k]["context"], v[k]["max_input"], v[k]["max_output"]),
                             (1_000_000, 991_808, 131_072), k)
        # 其余家族的上下文与最大输出
        self.assertEqual(v["step-5"]["max_output"], 65_536)
        self.assertFalse(v["ling-3.1-flash"]["vision"])
        self.assertEqual(v["ling-3.1-flash"]["max_output"], 262_144)
        self.assertEqual(v["mimo-v2.6-pro"]["max_output"], 131_072)
        self.assertEqual(v["minimax-m4"]["max_output"], 262_144)
        self.assertEqual(v["minimax-m3.1-flash"]["max_output"], 524_288)
        self.assertEqual(v["minimax-m3"]["max_output"], 524_288)
        self.assertFalse(v["deepseek-v4-pro"]["vision"])
        self.assertTrue(v["deepseek-v4.1-flash"]["vision"])
        self.assertEqual(v["deepseek-v4-pro"]["max_output"], 393_216)
        for k in ("kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3",
                  "kimi-k2.8-preview"):
            self.assertEqual(v[k]["context"], 1_048_576, k)
        # Qoder 自研模型官方未公开任何参数
        self.assertEqual(v["qoder-sonus"]["conf"], "unknown")
        self.assertEqual(v["qoder-cantus"]["context"], 0)

    def test_every_vendor_entry_has_a_source_and_confidence(self):
        for key, v in model_catalog.VENDOR.items():
            self.assertIn(v["conf"], ("official", "media", "partial", "unknown"), key)
            if v["context"]:
                self.assertTrue(v["src"], "%s 有数字却没有出处" % key)
                self.assertIn(v["src"], model_catalog.VENDOR_SOURCES, key)

    def test_context_comes_from_the_product_not_from_vendor_docs(self):
        """我们驱动的是客户端: 「带的上下文」是产品给的档位, 不是厂商 API 文档。"""
        wb = {m["id"]: m for m in model_catalog.catalog_for("workbuddy")}
        # WorkBuddy 里 Hy4: 300K/600K/960K 三档, 默认 300K(界面「推荐使用」)
        self.assertEqual(wb["Hy4"]["context_tiers"], ["300K", "600K", "960K"])
        self.assertEqual(wb["Hy4"]["context_default"], "300K")
        self.assertEqual(wb["Hy4"]["context"], 960000)
        self.assertEqual(wb["Hy4"]["context_source"], "product_ui_2026-12-13")
        # 厂商 API 文档的 1M 与 12-10 的沿用值 192K 都只是旁证, 不冒充产品口径
        self.assertEqual(wb["Hy4"]["vendor_context"], 1_048_576)
        self.assertEqual(wb["Hy4"]["agent_context"], 192000)
        self.assertEqual(wb["Hy4"]["max_output"], 65_536)       # 厂商口径的最大输出
        # 没读到档位的: 如实留空, 不拿厂商数字或沿用值去补
        self.assertEqual(wb["快速"]["context"], 0)
        self.assertEqual(wb["快速"]["context_tiers"], [])
        self.assertEqual(wb["快速"]["context_source"], "unknown")
        trae = {m["id"]: m for m in model_catalog.catalog_for("trae")}
        # Trae 不列档位, 只有 Max 开关(开启后扩展至 1M)
        self.assertEqual(trae["Seed-Code"]["context"], 0)
        self.assertEqual(trae["Kuka-T"]["max_mode"], "1M")
        # 2026-12-14 实读: Seed-Code 有 Max, 但信息层没有思考强度
        self.assertEqual(trae["Seed-Code"]["max_mode"], "1M")

    def test_product_tiers_and_thinking_levels_read_from_each_client(self):
        cb = {m["id"]: m for m in model_catalog.catalog_for("codebuddy")}
        self.assertEqual(cb["Step-5"]["context_tiers"], ["1M"])
        self.assertEqual(cb["Step-5"]["thinking_levels"],
                         ["Low", "Medium", "High", "X-High", "Max"])
        self.assertEqual(cb["Deepseek-V4-Pro"]["thinking_levels"], ["Low", "High", "X-High"])
        trae = {m["id"]: m for m in model_catalog.catalog_for("trae")}
        self.assertEqual(trae["Seed-Code"]["thinking_levels"], [])
        self.assertEqual(trae["GLM-5.3"]["thinking_levels"], [])
        self.assertEqual(trae["GLM-5.3-FlashX"]["thinking_levels"], ["轻", "高", "极高"])
        # 豆包的推理强度来自产品面板(2026-12-10 实测), 逐模型不同
        db = {m["id"]: m for m in model_catalog.catalog_for("doubao")}
        self.assertEqual(db["豆包 2.1 Lite"]["thinking_levels"], ["low", "medium", "high"])
        self.assertEqual(db["豆包 2.1 Lite"]["thinking_source"], "product_ui_2026-12-10")
        # 读不到的如实留空: Trae 有 4 个模型在免费方案下带锁, 档位没显示
        self.assertEqual(trae["GLM-5.4"]["thinking_levels"], [])
        self.assertFalse(trae["GLM-5.4"]["thinking_read"])
        # 读到了但产品不给思考强度控件的: thinking_read=True, levels 为空
        self.assertEqual(cb["Kimi-K3"]["context_tiers"], ["1M"])
        self.assertEqual(cb["Kimi-K3"]["thinking_levels"], [])
        self.assertTrue(cb["Kimi-K3"]["thinking_read"])

    def test_model_lookup_normalises_names_and_aliases(self):
        info = model_catalog.model_info
        self.assertEqual(info("codebuddy", "Hy4Free")["id"], "Hy4 flash")  # 免费档别名
        self.assertEqual(info("workbuddy", "GLM 5.4")["id"], "GLM-5.4")
        self.assertEqual(info("trae", "deepseek v4 pro")["id"], "DeepSeek-V4-Pro")
        self.assertIsNone(info("trae", "不存在的模型"))
        self.assertIsNone(info("trae", None))

    def test_token_estimate_is_conservative(self):
        est = model_catalog.estimate_tokens
        self.assertEqual(est("中文" * 100), 200)       # 中日韩 1 字 ≈ 1 token
        self.assertEqual(est("abc" * 100), 100)       # 其余约 3 字符 ≈ 1 token
        self.assertEqual(est(""), 0)
        self.assertGreaterEqual(est("mixed 中英 abc" * 10), 40)


class TestMeasuredLimits(unittest.TestCase):
    """③ 执行体硬限制与实测边界: registry 的 limits 必须与实测夹具同步。"""

    def test_registry_limits_match_the_measured_fixture(self):
        fx = json.loads(FIXTURE.read_text(encoding="utf-8"))["agents"]
        for agent in ("workbuddy", "codebuddy", "trae", "doubao"):
            lim = model_catalog.agent_limits(agent)
            self.assertEqual(lim["input_chars"],
                             fx[agent]["input"]["max_input_chars"], agent)
            cv, ctx = lim["context_verified"], fx[agent]["context"]
            self.assertEqual(cv["model"], ctx["model"], agent)
            self.assertEqual(cv["ok_chars"], ctx["context_ok_chars"], agent)
            self.assertEqual(cv["ok_tokens"], ctx["context_ok_est_tokens"], agent)
            failed = [r for r in ctx["rows"] if r.get("pass") is False]
            if failed:
                self.assertEqual(cv["fail_tokens"], failed[0]["est_tokens"], agent)

    def test_input_caps_by_kind(self):
        # WB/CB 是硬截断; Trae/豆包只是"写到这个数仍未截断", 另有卡死点
        for agent in ("workbuddy", "codebuddy"):
            lim = model_catalog.agent_limits(agent)
            self.assertEqual((lim["input_chars_kind"], lim["input_chars"]),
                             ("hard_cap", 100000))
        self.assertEqual(model_catalog.agent_limits("trae")["input_chars_kind"],
                         "at_least")
        self.assertEqual(model_catalog.agent_limits("trae")["input_chars_stall"],
                         900000)
        self.assertEqual(model_catalog.agent_limits("doubao")["input_chars"],
                         1500000)
        self.assertEqual(model_catalog.agent_limits("doubao")["input_chars_stall"],
                         1600000)
        # QwenWork(2026-12-13 前台实读): 粘贴长文本自动转「粘贴的文本」附件,
        # 没有硬截断; 输入框本身的上限没探到, 路由按不拦截处理
        qw = model_catalog.agent_limits("qwenwork")
        self.assertEqual(qw["input_chars_kind"], "paste_to_attachment")
        self.assertEqual(qw["input_chars"], 50000)
        self.assertIn("附件", qw["note"])
        self.assertEqual(model_catalog.agent_limits("no-such-agent"), {})


class TestFits(unittest.TestCase):
    def test_hard_cap_blocks_and_says_it_would_be_truncated(self):
        r = model_catalog.fits("workbuddy", "Hy4 flash", cjk(100001))
        self.assertEqual(r["level"], "block")
        self.assertIn("硬上限 100,000 字", r["reasons"][0])
        self.assertIn("静默截断", r["reasons"][0])
        # 执行体级上限与选哪个模型无关
        for m in ("Kimi-K3.1-Pro", "快速", None, "不存在的模型"):
            self.assertEqual(model_catalog.fits("workbuddy", m, cjk(100001))["level"],
                             "block", m)
        self.assertEqual(model_catalog.fits("codebuddy", "Hy4Free", cjk(100001))["level"],
                         "block")

    def test_verified_pass_range_is_ok_and_beyond_it_only_warns(self):
        self.assertEqual(model_catalog.fits("workbuddy", "Hy4 flash", cjk(50000))["level"],
                         "ok")
        r = model_catalog.fits("workbuddy", "Hy4 flash", cjk(95000))
        self.assertEqual(r["level"], "warn")
        self.assertIn("实测只通过到 88,612 token", r["warn"])
        # 豆包 Lite: 15 万字在实测范围内, 25 万字只告警
        self.assertEqual(model_catalog.fits("doubao", "豆包 2.1 Lite", cjk(150000))["level"],
                         "ok")
        self.assertEqual(model_catalog.fits("doubao", "豆包 2.1 Lite", cjk(250000))["level"],
                         "warn")

    def test_measured_failure_point_blocks_only_the_measured_model(self):
        r = model_catalog.fits("doubao", "豆包 2.1 Lite", cjk(400000))
        self.assertEqual(r["level"], "block")
        self.assertIn("实测失败点 356,169 token", r["reasons"][0])
        # 同一个端换别的模型: 没有这个模型的实测证据, 只提示
        r2 = model_catalog.fits("doubao", "DeepSeek V4.1 Flash", cjk(400000))
        self.assertEqual(r2["level"], "warn")
        self.assertIn("同端 豆包 2.1 Lite 实测只通过到", r2["warn"])

    def test_vendor_context_is_reference_only_and_never_blocks(self):
        # 厂商 API 说 Seed-Code 是 256K —— 我们驱动的是客户端, 这个数不拿来拦:
        # 26 万字只因为超出「实测通过范围」而告警
        r = model_catalog.fits("trae", "Seed-Code", cjk(262144))
        self.assertEqual(r["level"], "warn")
        self.assertIn("实测只通过到 178,392 token", r["warn"])
        # 经客户端实测到的失败点(约 356k token)才是硬证据
        self.assertEqual(model_catalog.fits("trae", "Seed-Code", cjk(400000))["level"],
                         "block")
        # 产品没给档位的模型: 厂商口径再小也不拦(没有经客户端的硬证据)
        self.assertEqual(model_catalog.fits("qwenwork", "GLM-5.4", cjk(1100000))["level"],
                         "ok")
        # 这个模型实测过: 以实测为准
        self.assertEqual(model_catalog.fits("trae", "Seed-Code", cjk(150000))["level"],
                         "ok")
        # 产品给了多档、文本超过默认档: 只提示要在产品里手动切档, 不拦
        fake = {"context_tiers": ["300K", "600K", "1M"], "context_default": "300K",
                "context": 1_000_000}
        with mock.patch.object(model_catalog, "model_info", return_value=fake), \
                mock.patch.object(model_catalog, "agent_limits", return_value={}):
            r = model_catalog.fits("trae", "X", cjk(400000))
        self.assertEqual(r["level"], "warn")
        self.assertIn("默认 300K 档", r["warn"])
        self.assertIn("BotCabin 不会自动切", r["warn"])

    def test_composer_stall_point_blocks(self):
        r = model_catalog.fits("trae", "Seed-2.1-Pro-0915", cjk(900000))
        # 90 万字: 没到模型上下文, 但输入框实测写到这就卡死
        self.assertIn("卡死", " ".join(r["reasons"]))
        self.assertEqual(r["level"], "block")
        r = model_catalog.fits("doubao", "Qwen 4 Max", cjk(1600000))
        self.assertEqual(r["level"], "block")
        self.assertIn("1,600,000 字", " ".join(r["reasons"]))

    def test_qwenwork_paste_to_attachment_never_blocks(self):
        """QwenWork 粘贴长文本会转成附件(2026-12-13 实读), 所以不拦任何长度。"""
        for n in (500000, 2000000):
            r = model_catalog.fits("qwenwork", "标准", cjk(n))
            self.assertEqual(r["level"], "ok", n)
        self.assertEqual(r["input_chars_kind"], "paste_to_attachment")


class TestContextAwareModelChoice(unittest.TestCase):
    """候选链里挑装得下的: 跳过装不下的, 实测范围内的优先, 同级保持原顺序。"""

    def setUp(self):
        self._p = mock.patch.object(agent_router, "_registry",
                                    lambda: _reg())
        self._p.start()
        self.addCleanup(self._p.stop)

    def test_order_by_fit(self):
        order = model_catalog.order_by_fit
        # 40 万字: Lite 实测失败点之后 → 跳过; 顺延到链内下一个
        chain = doubao_driver.model_chain_for("打开浏览器查一下天气", "simple")
        self.assertEqual(chain[0], "豆包 2.1 Lite")
        self.assertEqual(order("doubao", chain, cjk(400000)),
                         ["DeepSeek V4.1 Flash"])
        # 全都装不下 → 空
        self.assertEqual(order("trae", ["Seed-Code"], cjk(400000)), [])
        self.assertIsNone(model_catalog.pick_fitting("trae", ["Seed-Code"], cjk(400000)))
        self.assertEqual(order("trae", [], cjk(10)), [])
        # 同级别保持链的原顺序
        self.assertEqual(order("doubao", chain, "打开浏览器查一下天气"), chain)

    def test_candidate_groups_follow_the_delivery_order(self):
        groups = agent_router.model_candidate_groups
        # 普通任务只看价格档
        self.assertEqual(groups("打开浏览器查一下天气", "workbuddy", "simple"),
                         [["Hy4 flash", "GLM-5.3-Flash", "Space-Bunny"]])
        # 复杂任务: 先 by_task, 再档位
        g = groups("帮我实现一个 HTTP 服务，要求支持并发、日志和单元测试",
                   "workbuddy", "complex")
        self.assertEqual(g[0], ["DeepSeek-V4-Pro", "GLM-5.4"])
        self.assertEqual(g[1][0], "DeepSeek-V4-Pro")
        # 点名别名只有它自己 —— 明确的选择不被悄悄替换
        self.assertEqual(groups("用 kimi 总结这个文档", "workbuddy", "complex"),
                         [["Kimi-K3.1-Pro"]])
        # 豆包走驱动自己的档位链(全名)
        self.assertEqual(groups("打开浏览器查一下天气", "doubao", "simple")[0][0],
                         "豆包 2.1 Lite")

    def test_pick_model_skips_what_cannot_hold_the_text(self):
        pick = agent_router.pick_model
        # 豆包 40 万字: Lite 装不下 → DeepSeek V4.1 Flash
        self.assertEqual(pick(cjk(400000), "doubao", complexity="simple"),
                         "DeepSeek V4.1 Flash")
        # Trae 简单档只有 Seed-Code, 全装不下时仍返回链首 —— 由闸门去拒绝
        self.assertEqual(pick(cjk(400000), "trae", complexity="simple"), "Seed-Code")
        # 点名的模型装不下也不替换
        self.assertEqual(pick("用 seed " + cjk(400000), "trae", complexity="simple"),
                         "Seed-Code")
        # 装得下时与原来完全一致
        self.assertEqual(pick("打开浏览器查一下天气", "trae"), "Seed-Code")
        self.assertEqual(pick("打开浏览器查一下天气", "workbuddy"), "Hy4 flash")

    def test_doubao_driver_chain_is_context_aware(self):
        src = inspect.getsource(doubao_driver.select_model_chain)
        self.assertIn('order_by_fit("doubao", chain, text)', src)
        self.assertLess(src.index("model_chain_for(text, complexity)"),
                        src.index("order_by_fit"))
        self.assertLess(src.index("order_by_fit"), src.index("select_model(m)"))


class TestSizeGate(unittest.TestCase):
    def setUp(self):
        self._p = mock.patch.object(agent_router, "_registry", lambda: _reg())
        self._p.start()
        self.addCleanup(self._p.stop)

    def test_normal_text_passes_without_pinning_a_model(self):
        for agent in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork"):
            r = agent_router._size_gate("打开浏览器查一下天气", agent,
                                        pinned=True)
            self.assertEqual((r["action"], r["model"], r.get("note")),
                             ("pass", None, None), agent)
        # effort 不该因为闸门而变成"钉模型"(WB 的档位映射要保持原样)
        r = agent_router._size_gate("写一份方案", "workbuddy", effort="high")
        self.assertEqual(r["model"], None)

    def test_pinned_agent_over_the_cap_is_denied_not_truncated(self):
        text = cjk(120000)
        r = agent_router._size_gate(text, "workbuddy", pinned=True)
        self.assertEqual(r["action"], "deny")
        # 输入框上限是执行体级的, 不提模型名; 说清原因 + 可行的替代 + 兜底办法
        self.assertIn("文本太长, WorkBuddy发不出去", r["speak"])
        self.assertIn("硬上限 100,000 字", r["speak"])
        self.assertIn("可以改用: Trae(Seed-Code)、豆包(豆包 2.1 Lite)", r["speak"])
        self.assertIn("拆成几段分次发送", r["speak"])
        self.assertIn("附件", r["speak"])
        self.assertNotIn("WorkBuddy(", r["speak"])
        self.assertEqual(r["fit"]["chars"], 120000)

    def test_unpinned_task_is_rerouted_to_an_agent_that_fits(self):
        r = agent_router._size_gate(cjk(150000), "workbuddy", pinned=False)
        self.assertEqual(r["action"], "reroute")
        # 按注册表顺序第一个装得下的(Trae), 而且用低价档
        self.assertEqual((r["agent"], r["model"]), ("trae", "Seed-Code"))
        self.assertEqual(r["note"]["from"], "workbuddy")
        self.assertEqual(r["note"]["chars"], 150000)

    def test_reroute_skips_agents_whose_limits_are_unknown(self):
        # QwenWork 上限没测 → 即使排在前面也不能当"装得下"
        found = agent_router._agents_that_fit(cjk(150000), exclude="workbuddy")
        names = [a["agent"] for a in found]
        self.assertNotIn("qwenwork", names)
        self.assertNotIn("qoder", names)
        for a in found:
            self.assertTrue(model_catalog.agent_limits(a["agent"]).get("input_chars"))

    def test_nothing_fits_is_denied_with_the_split_hint(self):
        r = agent_router._size_gate(cjk(2000000), "workbuddy", pinned=False)
        self.assertEqual(r["action"], "deny")
        self.assertNotIn("可以改用", r["speak"])
        self.assertIn("拆成几段分次发送", r["speak"])

    def test_explicit_model_that_cannot_hold_the_text_is_denied(self):
        r = agent_router._size_gate(cjk(400000), "doubao",
                                    model_override="豆包 2.1 Lite", pinned=True)
        self.assertEqual(r["action"], "deny")
        self.assertIn("豆包(豆包 2.1 Lite) 发不出去", r["speak"])
        self.assertIn("实测失败点", r["speak"])
        # 明确点名的模型不被替换成链里下一个
        self.assertEqual(r["model"], "豆包 2.1 Lite")

    def test_chain_head_blocked_pins_the_next_that_fits(self):
        # 低价档(effort=low → simple 链): Lite 实测失败点之后 → 钉住链内下一个
        r = agent_router._size_gate(cjk(400000), "doubao", effort="low", pinned=True)
        self.assertEqual(r["action"], "pass")
        self.assertEqual(r["model"], "DeepSeek V4.1 Flash")
        # 不指定档位时, 这么长的文本自动判成复杂任务, 链首是 Qwen 4 Max(没被拦)
        # → 不需要钉, 原有选模逻辑照常
        r = agent_router._size_gate(cjk(400000), "doubao", pinned=True)
        self.assertEqual((r["action"], r["model"]), ("pass", None))

    def test_beyond_verified_range_is_recorded_as_a_warning(self):
        r = agent_router._size_gate(cjk(200000), "trae", pinned=True)
        self.assertEqual(r["action"], "pass")
        self.assertEqual(r["model"], None)
        self.assertEqual(r["note"]["level"], "warn")
        self.assertEqual(r["note"]["model"], "Seed-Code")

    def test_empty_text_passes(self):
        r = agent_router._size_gate("", "workbuddy")
        self.assertEqual((r["action"], r["fit"]), ("pass", None))


class _FakeTaskState:
    """内存里的任务状态机: 集成测试不碰 data/task_state.json。"""
    RUNNING = "running"
    AWAITING_INPUT = "awaiting_input"

    def __init__(self):
        self.tasks = {}

    def classify_request(self, text, agent=None):
        return {"intent": "new", "target_task_id": None}

    def create_task(self, task_id, agent, text, model=None):
        self.tasks[task_id] = {"task_id": task_id, "agent": agent,
                               "status": "dispatching", "text": text,
                               "model": model, "first_prompt": text[:300]}
        return self.tasks[task_id]

    def get_task(self, task_id):
        return self.tasks.get(task_id)

    def set_status(self, task_id, status, last_reply=None):
        if task_id in self.tasks:
            self.tasks[task_id]["status"] = status
            self.tasks[task_id]["last_reply"] = last_reply
        return self.tasks.get(task_id)

    def set_meta(self, task_id, key, value):
        if task_id in self.tasks:
            self.tasks[task_id][key] = value
        return self.tasks.get(task_id)

    def chain_of_task(self, task_id):
        return [task_id]


class TestDeliverIntegration(unittest.TestCase):
    """deliver() 真实走一遍闸门(下游全部打桩): 拒绝时一个字都不发, 改派时任务
    记录落到新执行体上。"""

    def setUp(self):
        self.ts = _FakeTaskState()
        self.sent = []

        def fake_deliver(task_id, text, agent=None, model_override=None, **kw):
            self.sent.append({"task_id": task_id, "chars": len(text),
                              "agent": agent, "model": model_override})
            return {"ok": True, "speak": "done"}

        mods = {"agent_memory": mock.Mock(inject_memory=lambda t: t),
                "agent_events": mock.Mock(),
                "agent_observability": mock.Mock()}
        for p in (mock.patch.object(agent_router, "_registry", lambda: _reg()),
                  mock.patch.object(agent_router, "task_state", self.ts),
                  mock.patch.object(agent_router, "_deliver_impl", fake_deliver),
                  mock.patch.object(agent_router, "preflight",
                                    lambda a, t: {"action": "deliver", "reason": ""}),
                  mock.patch("cdp_driver.last_session_title", return_value="unit"),
                  mock.patch.dict(sys.modules, mods)):
            p.start()
            self.addCleanup(p.stop)

    def test_over_cap_task_is_refused_before_anything_is_sent(self):
        text = cjk(120000)
        r = agent_router.deliver("size-denied", text, agent="workbuddy",
                                 source="console")
        self.assertEqual((r["ok"], r.get("code")), (False, "INPUT_TOO_LONG"))
        self.assertEqual(self.sent, [])                    # 一个字都没发出去
        self.assertEqual(len(text), 120000)                # 调用方的文本没被截断
        t = self.ts.tasks["size-denied"]
        self.assertEqual(t["status"], "failed")
        err = t["error"]
        self.assertEqual((err["code"], err["category"], err["rule"]),
                         ("INPUT_TOO_LONG", "bridge", "size_gate"))
        self.assertIn("硬上限 100,000 字", err["hint"])
        self.assertEqual(err["chars"], 120000)

    def test_unpinned_long_task_is_rerouted_and_recorded(self):
        r = agent_router.deliver("size-reroute", cjk(150000), agent=None,
                                 source="console")
        self.assertEqual(r["ok"], True)
        self.assertEqual(len(self.sent), 1)
        # 任务记录落在改派后的执行体上, 用的是低价档
        t = self.ts.tasks["size-reroute"]
        self.assertEqual(t["agent"], "trae")
        self.assertEqual(t["model"], "Seed-Code")
        self.assertEqual(t["size_gate"]["from"], "workbuddy")
        self.assertEqual(self.sent[0]["agent"], "trae")
        self.assertEqual(self.sent[0]["model"], "Seed-Code")

    def test_fitting_task_keeps_its_agent_and_model_choice(self):
        r = agent_router.deliver("size-ok", "打开浏览器查一下天气",
                                 agent="workbuddy", source="console")
        self.assertEqual(r["ok"], True)
        self.assertEqual(self.sent[0]["agent"], "workbuddy")
        self.assertIsNone(self.sent[0]["model"])           # 没有被闸门钉模型
        self.assertNotIn("size_gate", self.ts.tasks["size-ok"])

    def test_gate_runs_on_the_text_that_is_actually_sent(self):
        """闸门量的是注入项目记忆之后的文本: 记忆同样占输入框。"""
        import agent_router as ar
        src = inspect.getsource(ar.deliver)
        i_inject = src.index("text, memory_info = agent_memory.inject_memory_with_meta(text)")
        i_gate = src.index("_size_gate(text, agent_resolved")
        i_create = src.index("task_state.create_task(task_id, agent_resolved, raw_text")
        self.assertLess(i_inject, i_gate)
        self.assertLess(i_gate, i_create)
        # 注入只做一次(闸门之前), 闸门之后不再改写正文
        self.assertEqual(src.count("inject_memory_with_meta("), 1)
        # 任务记录存原文
        with mock.patch.dict(sys.modules, {"agent_memory": mock.Mock(
                inject_memory_with_meta=lambda t: (
                    "[项目记忆]\n" + t,
                    {"chars": 7, "path": "x/memory.md"}))}):
            agent_router.deliver("size-mem", "打开浏览器查一下天气",
                                 agent="workbuddy", source="console")
        self.assertTrue(self.ts.tasks["size-mem"]["first_prompt"].startswith("打开浏览器"))
        self.assertTrue(self.sent[-1]["chars"] > len("打开浏览器查一下天气"))

    def test_follow_up_checks_the_text_it_is_about_to_send(self):
        src = inspect.getsource(agent_router.follow_up)
        i_gate = src.index('model_catalog.fits(tgt, None, fu_text)')
        self.assertLess(src.index('fu_text = "继续之前的任务:%s"'), i_gate)
        self.assertLess(src.index('fu_text += "\\n涉及路径:%s"'), i_gate)
        self.assertLess(i_gate, src.index("_busy[tgt] = True"))
        self.assertIn('"INPUT_TOO_LONG"', src)


class TestTaskLevelTiers(unittest.TestCase):
    """任务级档位(2026-12-13): deliver 带 context_tier/thinking_level/max 时,
    先切档位并回读, 切不过去就**不投递**(不降级发送)。"""

    def test_unsupported_agent_is_refused_without_sending(self):
        r = agent_router._apply_tiers("qwenwork", None, "600K", None, None)
        self.assertFalse(r["ok"])
        self.assertIn("不支持", r["err"])

    def test_each_kind_is_checked_against_the_switch_declaration(self):
        # trae 不支持 context
        r = agent_router._apply_tiers("trae", "Seed-Code", "1M", None, None)
        self.assertFalse(r["ok"])
        self.assertIn("不支持", r["err"])
        # workbuddy 不支持 max
        r = agent_router._apply_tiers("workbuddy", "Hy4 flash", None, None, True)
        self.assertFalse(r["ok"])
        self.assertIn("不支持", r["err"])

    def test_switch_failure_is_reported_not_swallowed(self):
        fake = mock.Mock()
        fake.select_context_tier.return_value = {
            "context": {"supported": True, "changed": False, "err": "回读没切过去"}}

        class FakeAdapter:
            driver = fake
            def capabilities(self):
                return {"tier_controls": {"read": True,
                                          "switch": {"context": True, "thinking": False,
                                                     "max": False}, "note": ""}}
        with mock.patch.object(agent_adapter, "get_adapter", lambda n: FakeAdapter()):
            r = agent_router._apply_tiers("workbuddy", "Hy4 flash", "600K", None, None)
        self.assertFalse(r["ok"])
        self.assertIn("回读没切过去", r["err"])

    def test_successful_switch_reports_what_was_applied(self):
        fake = mock.Mock()
        fake.select_context_tier.return_value = {
            "context": {"supported": True, "changed": True, "current": "600K"}}
        fake.select_thinking_level.return_value = {
            "thinking": {"supported": True, "changed": True, "current": "高"}}

        class FakeAdapter:
            driver = fake
            def capabilities(self):
                return {"tier_controls": {"read": True,
                                          "switch": {"context": True, "thinking": True,
                                                     "max": False}, "note": ""}}
        with mock.patch.object(agent_adapter, "get_adapter", lambda n: FakeAdapter()):
            r = agent_router._apply_tiers("workbuddy", "GLM-5.3", "600K", "高", None)
        self.assertTrue(r["ok"], r)
        self.assertEqual([a["kind"] for a in r["applied"]], ["context", "thinking"])
        # 模型名原样传给驱动(切档位前先定好模型)
        fake.select_context_tier.assert_called_once_with("600K", "GLM-5.3")

    def test_deliver_refuses_when_tier_switch_fails(self):
        ts = _FakeTaskState()
        sent = []

        def fake_deliver(task_id, text, agent=None, model_override=None, **kw):
            sent.append(text)
            return {"ok": True, "speak": "done"}

        mods = {"agent_memory": mock.Mock(inject_memory=lambda t: t),
                "agent_events": mock.Mock(),
                "agent_observability": mock.Mock()}
        with mock.patch.object(agent_router, "_registry", lambda: _reg()), \
                mock.patch.object(agent_router, "task_state", ts), \
                mock.patch.object(agent_router, "_deliver_impl", fake_deliver), \
                mock.patch.object(agent_router, "preflight",
                                  lambda a, t: {"action": "deliver", "reason": ""}), \
                mock.patch.object(agent_router, "_validate_tiers",
                                  lambda *a, **k: {"ok": False, "err": "假失败"}), \
                mock.patch("cdp_driver.last_session_title", return_value="unit"), \
                mock.patch.dict(sys.modules, mods):
            r = agent_router.deliver("tier-fail", "写个文件", agent="workbuddy",
                                     source="console", context_tier="600K")
        self.assertFalse(r["ok"])
        self.assertEqual(r.get("code"), "TIER_SWITCH_FAILED")
        self.assertEqual(sent, [])                        # 一个字都没发
        err = ts.tasks["tier-fail"]["error"]
        self.assertEqual((err["code"], err["rule"]), ("TIER_SWITCH_FAILED", "tier_switch"))

    def test_deliver_records_applied_tiers_on_the_task(self):
        ts = _FakeTaskState()
        sent = []

        def fake_deliver(task_id, text, agent=None, model_override=None, **kw):
            sent.append(text)
            return {"ok": True, "speak": "done"}

        mods = {"agent_memory": mock.Mock(inject_memory=lambda t: t),
                "agent_events": mock.Mock(),
                "agent_observability": mock.Mock()}
        applied = {"ok": True, "applied": [{"kind": "context", "level": "600K"}]}
        with mock.patch.object(agent_router, "_registry", lambda: _reg()), \
                mock.patch.object(agent_router, "task_state", ts), \
                mock.patch.object(agent_router, "_deliver_impl", fake_deliver), \
                mock.patch.object(agent_router, "preflight",
                                  lambda a, t: {"action": "deliver", "reason": ""}), \
                mock.patch.object(agent_router, "_apply_tiers", lambda *a, **k: applied), \
                mock.patch("cdp_driver.last_session_title", return_value="unit"), \
                mock.patch.dict(sys.modules, mods):
            r = agent_router.deliver("tier-ok", "写个文件", agent="workbuddy",
                                     source="console", context_tier="600K")
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(sent), 1)
        self.assertEqual(ts.tasks["tier-ok"]["tiers"], applied["applied"])


class TestCodeBuddyReplyCleanup(unittest.TestCase):
    """CodeBuddy 的回复收集(2026-12-13): [class*=chatMessageBox] 是整个虚拟列表,
    直接取 innerText 会把提问/时间/状态/积分一起带出来。改成取
    assistantTextContent 里的 markdown; _clean_reply 再兜底剥状态行。"""

    def setUp(self):
        import codebuddy_driver as cb
        self.cb = cb

    def test_stats_lines_are_stripped(self):
        clean = self.cb._clean_reply
        raw = "\n".join([
            "已完成 5s",
            "24",
            "积分: 0",
            "Tokens: 18,495",
            "52 分钟前",
            "08:11",
            "CodeBuddy",
            "刚刚",
        ])
        out = clean(raw)
        self.assertIn("24", out)
        for junk in ("已完成", "积分", "Tokens", "分钟前", "08:11", "CodeBuddy", "刚刚"):
            self.assertNotIn(junk, out, junk)

    def test_body_text_is_kept(self):
        out = self.cb._clean_reply("第一段正文\n\n第二段正文")
        self.assertEqual(out, "第一段正文\n\n第二段正文")

    def test_poll_result_carries_message_count(self):
        """轮询结果必须带 AI 正文条数: 两次答案相同时只比文本会误判超时。"""
        src = self.cb._POLL_JS
        self.assertIn("assistantTextContent", src)
        self.assertIn("n: ats.length", src)
        self.assertIn("return JSON.stringify", src)


class TestCapabilitiesExposeParams(unittest.TestCase):
    def test_every_adapter_declares_limits_and_per_model_params(self):
        keys = ("context", "context_source", "max_input", "max_output", "vision",
                "video", "modality_source")
        for name in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork"):
            caps = agent_adapter.get_adapter(name).capabilities()
            self.assertIn("limits", caps, name)
            self.assertTrue(caps["limits"].get("input_chars_kind"), name)
            self.assertEqual(caps["limits"], model_catalog.agent_limits(name))
            for m in caps["models_detail"]:
                for k in keys:
                    self.assertIn(k, m, "%s/%s 缺 %s" % (name, m["id"], k))

    def test_params_expose_product_tiers_first(self):
        wb_caps = agent_adapter.get_adapter("workbuddy").capabilities()
        wb = {m["id"]: m for m in wb_caps["models_detail"]}
        # 产品给的档位是主数据
        self.assertEqual(wb["Hy4 flash"]["context_tiers"], ["300K", "600K", "960K"])
        self.assertEqual(wb["Hy4 flash"]["context_default"], "300K")
        self.assertEqual(wb["Hy4 flash"]["context_source"], "product_ui_2026-12-13")
        self.assertEqual(wb["Hy4 flash"]["context"], 960000)
        # 厂商 API 文档的数字只是旁证, 仍然带着
        self.assertEqual(wb["Hy4 flash"]["vendor_context"], 1_048_576)
        self.assertEqual(wb["Hy4 flash"]["max_output"], 65_536)
        self.assertIs(wb["Hy4 flash"]["vision"], True)
        self.assertIs(wb["GLM-5.3"]["vision"], False)       # GLM 5.3 纯文本
        self.assertIsNone(wb["快速"]["vision"])             # 档位没有厂商口径 → 不猜
        # 产品里怎么控制上下文/思考强度, 登记在执行体级 limits 里
        self.assertIn("上下文用量圆环", wb_caps["limits"]["context_control"])
        self.assertIn("思考强度", wb_caps["limits"]["thinking_control"])
        self.assertEqual(wb_caps["limits"]["input_chars_kind"], "hard_cap")

    def test_product_has_thinking_but_botcabin_does_not_drive_it_yet(self):
        """「产品里有」和「我们支持切换」是两回事, 必须分开写、不冒充支持。"""
        cb = {m["id"]: m for m in agent_adapter.get_adapter("codebuddy")
              .capabilities()["models_detail"]}
        self.assertEqual(cb["Step-5"]["thinking_levels"],
                         ["Low", "Medium", "High", "X-High", "Max"])
        self.assertEqual(cb["Step-5"]["reasoning"]["product"]["levels"],
                         ["Low", "Medium", "High", "X-High", "Max"])
        self.assertFalse(cb["Step-5"]["reasoning"]["product"]["driven"])
        self.assertEqual(cb["Step-5"]["reasoning"]["levels"], [])
        self.assertEqual(model_catalog.efforts_for("codebuddy", "Step-5"), [])
        trae = {m["id"]: m for m in agent_adapter.get_adapter("trae")
                .capabilities()["models_detail"]}
        self.assertEqual(trae["Seed-Code"]["reasoning"]["product"]["levels"], [])
        self.assertFalse(trae["Seed-Code"]["reasoning"]["product"]["driven"])
        # 豆包的推理强度是真的能切、能回读
        db = {m["id"]: m for m in agent_adapter.get_adapter("doubao")
              .capabilities()["models_detail"]}
        self.assertTrue(db["MiniMax M4"]["reasoning"]["product"]["driven"])
        self.assertEqual(db["MiniMax M4"]["reasoning"]["product"]["levels"],
                         db["MiniMax M4"]["reasoning"]["levels"])

    def test_qwenwork_uses_the_catalog_but_keeps_gui_credits_text(self):
        caps = agent_adapter.get_adapter("qwenwork").capabilities()
        rows = {m["id"]: m for m in caps["models_detail"]}
        self.assertEqual(len(rows), 15)
        # 产品没给档位: context 如实为 0; 厂商口径只留在 vendor_context
        self.assertEqual(rows["GLM-5.4"]["context"], 0)
        self.assertEqual(rows["GLM-5.4"]["vendor_context"], 1_000_000)
        self.assertEqual(rows["GLM-5.4"]["credits"], "适中")
        self.assertTrue(rows["标准"]["free"])
        self.assertEqual(rows["标准"]["context"], 0)
        self.assertIn("没有独立的思考强度档", caps["limits"]["thinking_control"])
        self.assertEqual(caps["models"], [m[0] for m in
                                          agent_adapter.QwenWorkAdapter._GUI_MODELS])
        # 目录是唯一来源: 适配层与驱动不再各抄一份
        self.assertEqual([m[0] for m in agent_adapter.QwenWorkAdapter._GUI_MODELS],
                         [m["id"] for m in model_catalog.QWENWORK_MODELS])

    def test_blocked_models_use_one_shared_definition(self):
        self.assertEqual(model_catalog.model_blocked(
            "doubao", {"note": "当前账号点选弹「升级豆包订阅」，档位未采"})["code"],
            "subscription")
        self.assertEqual(model_catalog.model_blocked(
            "trae", {"note": "当前账号受限(restricted)"})["code"], "restricted")
        self.assertIsNone(model_catalog.model_blocked("workbuddy", {"note": ""}))
        # 目录里真实的 4 个带锁模型(免费方案): 同一处口径
        for mid in ("GLM-5.4", "Kimi-K3.1-Pro-Highspeed", "Kimi-K3.1-Pro", "Qwen4-Max"):
            m = model_catalog.model_info("trae", mid)
            self.assertEqual(model_catalog.model_blocked("trae", m)["code"], "restricted", mid)


class TestWorkBuddyProductTiers(unittest.TestCase):
    """WorkBuddy 的思考强度也在**信息卡**上(悬浮模型行 → 信息卡「思考强度 ›」),
    2026-12-13 19 个模型全部实读; 与官方文档配图不一致处按界面为准。"""

    def setUp(self):
        self.rows = {m["id"]: m for m in model_catalog.catalog_for("workbuddy")}

    def test_all_19_models_read(self):
        self.assertEqual(len(self.rows), 19)
        for mid, m in self.rows.items():
            self.assertTrue(m["thinking_read"], mid)

    def test_thinking_levels_per_model(self):
        # 固定一档: 产品不提供切换
        for mid in ("Hy4", "Hy4 flash"):
            self.assertEqual(self.rows[mid]["thinking_levels"], ["高"], mid)
        # 五档
        for mid in ("MiniMax-M4", "MiniMax-M3.1-Flash", "Space-Bunny", "Step-5"):
            self.assertEqual(self.rows[mid]["thinking_levels"], ["低", "中", "高", "超高", "极致"], mid)
        # 三档
        for mid in ("DeepSeek-V4.1-Flash", "GLM-5.4", "GLM-5.3", "GLM-5.3-Flash",
                    "Kimi-K3.1-Pro", "Kimi-K3", "Kimi-K2.8-Preview"):
            self.assertEqual(self.rows[mid]["thinking_levels"], ["低", "高", "极致"], mid)
        # 两档(注意: 官方配图画的是 低/高/超高, 界面实际是 高/超高)
        for mid in ("DeepSeek-V4-Pro", "GLM-5.2"):
            self.assertEqual(self.rows[mid]["thinking_levels"], ["高", "超高"], mid)
        # 产品不提供
        self.assertEqual(self.rows["Xiaomi MiMo-V2.6-Pro"]["thinking_levels"], [])
        # 自动档位: 卡上没有入口
        for mid in ("快速", "均衡"):
            self.assertEqual(self.rows[mid]["thinking_levels"], [], mid)
            self.assertEqual(self.rows[mid]["context_tiers"], [], mid)

    def test_context_tiers_per_model(self):
        for mid in ("Hy4", "Hy4 flash"):
            self.assertEqual(self.rows[mid]["context_tiers"], ["300K", "600K", "960K"], mid)
        self.assertEqual(self.rows["Step-5"]["context_tiers"], ["300K", "1M"])
        for mid in ("MiniMax-M4", "GLM-5.4", "Kimi-K3", "Space-Bunny",
                    "Xiaomi MiMo-V2.6-Pro"):
            self.assertEqual(self.rows[mid]["context_tiers"], ["300K", "600K", "1M"], mid)
        self.assertEqual(self.rows["极致"]["context_tiers"], ["300K"])
        for mid, m in self.rows.items():
            if m["context_tiers"]:
                self.assertEqual(m["context_default"], "300K", mid)

    def test_registry_says_both_entries(self):
        lim = model_catalog.agent_limits("workbuddy")
        self.assertIn("上下文用量圆环", lim["context_control"])
        self.assertIn("信息卡", lim["context_control"])
        self.assertIn("信息卡", lim["thinking_control"])
        self.assertIn("MiMo-V2.6-Pro", lim["thinking_control"])


class TestProductTiersComplete(unittest.TestCase):
    """2026-12-13 第二轮(先滚进视口再 hover): CodeBuddy / Trae 逐模型全部读完。
    「产品不给这个模型思考强度」和「没读到」必须分得清(thinking_read)。"""

    def test_codebuddy_all_17_models_read(self):
        rows = {m["id"]: m for m in model_catalog.catalog_for("codebuddy")}
        self.assertEqual(len(rows), 17)
        for mid, m in rows.items():
            self.assertTrue(m["context_tiers"], "%s 没有上下文档位" % mid)
            self.assertTrue(m["thinking_read"], "%s 的思考强度没读" % mid)
        self.assertEqual(rows["GLM-5.3-Flash"]["thinking_levels"], ["Low", "High", "Max"])
        self.assertEqual(rows["MiniMax-M3.1-Flash"]["thinking_levels"],
                         ["Low", "Medium", "High", "X-High", "Max"])
        self.assertEqual(rows["GLM-5.2"]["thinking_levels"], ["High", "X-High"])
        self.assertEqual(rows["Kimi-K2.8-Preview"]["thinking_levels"],
                         ["Low", "Medium", "High"])
        self.assertEqual(rows["Kimi-K3.1-Pro"]["thinking_levels"], ["Low", "High", "Max"])
        self.assertEqual(rows["Kimi-K3.1-Pro"]["context_tiers"], ["300K", "600K", "1M"])
        # Hy4 系的思考强度是固定一档(读到了), 不是没读
        self.assertEqual(rows["Hy4"]["thinking_levels"], ["High"])
        self.assertEqual(rows["Hy4 flash"]["thinking_levels"], ["High"])
        # 这些: 信息层出来了, 但产品不给思考强度控件
        for mid in ("Kimi-K3", "Xiaomi MiMo-V2.6-Pro", "Auto"):
            self.assertTrue(rows[mid]["thinking_read"], mid)
            self.assertEqual(rows[mid]["thinking_levels"], [], mid)
        self.assertEqual(rows["Kimi-K3"]["context_tiers"], ["1M"])
        self.assertEqual(rows["Auto"]["context_tiers"], ["256K"])

    def test_trae_all_23_models_read(self):
        rows = {m["id"]: m for m in model_catalog.catalog_for("trae")}
        self.assertEqual(len(rows), 23)
        locked = ["GLM-5.4", "Kimi-K3.1-Pro-Highspeed", "Kimi-K3.1-Pro", "Qwen4-Max"]
        read = sorted(mid for mid, m in rows.items() if m["thinking_read"])
        self.assertEqual(read, sorted(set(rows) - set(locked)))
        for mid in locked:
            # 免费方案下带锁: 悬浮出来的是「升级后即可解锁」, 档位没显示
            self.assertFalse(rows[mid]["thinking_read"], mid)
            self.assertIn("带锁", rows[mid]["product_note"], mid)
        self.assertEqual(rows["Step-5"]["thinking_levels"], [])
        self.assertEqual(rows["Seed-2.1-Turbo"]["thinking_levels"], [])
        for mid in ("MiniMax-M4", "DeepSeek-V4.1-Flash", "DeepSeek-V4-Pro", "Kimi-K3",
                    "MiniMax-M3.1-Flash", "Qwen3.8-Flash", "Qwen3.8-Max",
                    "GLM-5.3-FlashX"):
            self.assertEqual(rows[mid]["thinking_levels"], ["轻", "高", "极高"], mid)
            self.assertEqual(rows[mid]["max_mode"], "1M", mid)
        # 只有 Max 开关, 没有思考强度(2026-12-14 逐一复核)
        for mid in ("Kuka-T", "Seed-Evolving", "MiMo-V2.6-Flash", "MiMo-V2.6-Pro",
                    "MiniMax-M3", "Seed-2.1-Turbo", "Seed-Code",
                    "Seed-2.1-Pro-0915", "Step-5", "GLM-5.3"):
            self.assertTrue(rows[mid]["thinking_read"], mid)
            self.assertEqual(rows[mid]["thinking_levels"], [], mid)
            self.assertEqual(rows[mid]["max_mode"], "1M", mid)

    def test_thinking_read_flag_is_exposed(self):
        p = model_catalog.model_params(model_catalog.model_info("codebuddy", "Kimi-K3"))
        self.assertTrue(p["thinking_read"])
        self.assertEqual(p["thinking_levels"], [])
        q = model_catalog.model_params(model_catalog.model_info("trae", "GLM-5.4"))
        self.assertFalse(q["thinking_read"])
        self.assertIn("带锁", q["product_note"])

    def test_params_doc_separates_none_from_unread(self):
        """生成的文档里: 没控件写「无」, 没读才写「未读到」。"""
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "model_params_doc", ROOT / "tools" / "model_params_doc.py")
        doc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(doc)
        text = "\n".join(doc.model_table("codebuddy"))
        line = next(x for x in text.splitlines() if x.startswith("| Kimi-K3 "))
        self.assertIn("无(产品不提供)", line)
        self.assertNotIn("未读到", line)
        trae = "\n".join(doc.model_table("trae"))
        locked = next(x for x in trae.splitlines() if x.startswith("| GLM-5.4 "))
        self.assertIn("未读到", locked)
        self.assertIn("带锁", locked)


class TestWorkBuddyTierReadback(unittest.TestCase):
    """select_effort 传的是 '快速0.15x', 芯片回读只有 'Select model: 快速' ——
    2026-12-13 实测把成功的切换误判成失败; 同时 'Hy4' 会把 'Hy4 flash' 当成已选。"""

    def setUp(self):
        import cdp_driver
        self.wb = cdp_driver

    def test_tier_names_with_multiplier_match_the_chip(self):
        m = self.wb._wb_model_match
        for effort in ("low", "medium", "high", "ultra", "max"):
            tier = {"low": "快速0.15x", "medium": "均衡0.50x"}.get(effort, "极致1.00x")
            chip = {"low": "快速", "medium": "均衡"}.get(effort, "极致")
            self.assertTrue(m("Select model: " + chip, tier), effort)
            self.assertTrue(m("选择模型: " + chip, tier), effort)

    def test_prefix_models_are_not_confused(self):
        m = self.wb._wb_model_match
        self.assertFalse(m("Select model: Hy4 flash", "Hy4"))     # 以前算「已选」
        self.assertTrue(m("Select model: Hy4", "Hy4"))
        self.assertFalse(m("Select model: Hy4", "Hy4 flash"))
        self.assertFalse(m("Select model: GLM-5.3-Flash", "GLM-5.3"))
        self.assertFalse(m("Select model: GLM-5.3", "GLM-5.3-Flash"))
        self.assertFalse(m("Select model: Kimi-K3.1-Pro", "Kimi-K3"))
        self.assertFalse(m("Select model: Kimi-K3", "Kimi-K3.1-Pro"))
        self.assertTrue(m("Select model: Kimi-K3.1-Pro", "Kimi-K3.1-Pro"))
        self.assertFalse(m("", "快速"))
        self.assertFalse(m("Select model: 快速", ""))

    def test_free_alias_resolves_to_hy4_flash_only(self):
        m = self.wb._wb_model_match
        self.assertTrue(m("Select model: Hy4 flash", "Hy4Free"))
        self.assertFalse(m("Select model: Hy4", "Hy4Free"))       # 付费的 Hy4 不算数
        self.assertTrue(m("Select model: Hy4Free", "Hy4Free"))    # 面板真叫这个名时照常

    def test_both_clickers_never_fall_back_to_a_paid_namesake(self):
        """两处选模 JS: 免费档名('Hy4Free')只认 0.00x 那一行, 免费行不在就宁可不选。"""
        import inspect
        src = inspect.getsource(self.wb)
        self.assertEqual(src.count("&& !wantFree"), 2)


class TestQwenWorkWindowFinder(unittest.TestCase):
    """最小化窗口的 GetWindowRect 是 160x28(位于 -32000,-32000): 以前按尺寸过滤
    会把主窗口丢掉, 客户端一最小化就报「未找到 QwenWork 客户端窗口」。"""

    def setUp(self):
        import qwenwork_gui_driver as qw
        self.qw = qw

    def test_minimized_main_window_is_still_found(self):
        f = self.qw._is_qwenwork_window
        self.assertTrue(f("QwenWork", "Chrome_WidgetWin_1", (160, 28), True, ""))
        self.assertTrue(f("", "Chrome_WidgetWin_1", (160, 28), True,
                          r"C:\App\QwenWork\qwenworkcn.exe"))

    def test_small_or_foreign_windows_are_rejected(self):
        f = self.qw._is_qwenwork_window
        self.assertFalse(f("QwenWork", "Chrome_WidgetWin_1", (400, 300), False, ""))
        self.assertFalse(f("QwenWork", "Chrome_WidgetWin_0", (1200, 800), False, ""))
        self.assertFalse(f("Trae", "Chrome_WidgetWin_1", (1200, 800), False,
                           r"C:\Trae\Trae.exe"))
        self.assertTrue(f("QwenWork", "Chrome_WidgetWin_1", (1200, 800), False, ""))
        self.assertTrue(f("千问工作", "Chrome_WidgetWin_1", (1200, 800), False, ""))
        self.assertTrue(f("", "Chrome_WidgetWin_1", (1200, 800), False,
                          r"C:\App\QwenWork\QwenWorkCN.exe"))

    def test_find_window_enumerates_a_minimized_client(self):
        from types import SimpleNamespace
        wins = {
            101: dict(title="ZCode", cls="Chrome_WidgetWin_1", visible=True, iconic=False,
                      rect=(0, 0, 1400, 900), pid=1),
            202: dict(title="", cls="Chrome_WidgetWin_1", visible=True, iconic=False,
                      rect=(900, 700, 1100, 750), pid=2),           # 没最小化的小弹层
            303: dict(title="QwenWork", cls="Chrome_WidgetWin_1", visible=True, iconic=True,
                      rect=(-32000, -32000, -31840, -31972), pid=3),
            404: dict(title="QwenWork", cls="Chrome_WidgetWin_1", visible=False, iconic=False,
                      rect=(0, 0, 1200, 800), pid=4),              # 隐藏的不算
        }
        gui = SimpleNamespace(
            IsWindowVisible=lambda h: wins[h]["visible"],
            GetWindowText=lambda h: wins[h]["title"],
            GetClassName=lambda h: wins[h]["cls"],
            IsIconic=lambda h: wins[h]["iconic"],
            GetWindowRect=lambda h: wins[h]["rect"],
            EnumWindows=lambda cb, _l: [cb(h, 0) for h in wins] and 0)
        proc = SimpleNamespace(GetWindowThreadProcessId=lambda h: (0, wins[h]["pid"]))
        with mock.patch.object(self.qw, "win32gui", gui), \
                mock.patch.object(self.qw, "win32process", proc), \
                mock.patch.object(self.qw, "_pid_image", lambda pid: ""):
            self.assertEqual(self.qw._find_window(), 303)


class TestTierControlsDeclared(unittest.TestCase):
    """产品档位的「能读/能切」声明: 驱动实机验证过才声明, 没实现就不声明。

    2026-12-13 实机验证记录:
      WorkBuddy  信息卡「上下文窗口 ›」「思考强度 ›」        读+切 ✓
      CodeBuddy  hover 层「上下文」「思考强度」滑杆            读+切 ✓
                 (产品行为: 改某模型档位会把它设为当前模型)
      Trae       hover 层「思考强度」单选 + 「切换 Max」        读+切 ✓
      豆包       「推理强度」二级菜单                          读+切 ✓(原有)
      QwenWork   输入区没有档位控件                             未实现
    """

    def test_switch_declarations_match_what_was_live_verified(self):
        expect = {
            "workbuddy": {"context": True, "thinking": True, "max": False},
            "codebuddy": {"context": True, "thinking": True, "max": False},
            "trae": {"context": False, "thinking": True, "max": True},
            "doubao": {"context": False, "thinking": True, "max": False},
            "qwenwork": {"context": False, "thinking": False, "max": False},
        }
        for name, want in expect.items():
            caps = agent_adapter.get_adapter(name).capabilities()
            self.assertEqual(caps["tier_controls"]["switch"], want, name)
            self.assertEqual(caps["tier_controls"]["read"], name != "qwenwork", name)
            self.assertTrue(caps["tier_controls"]["note"], name)

    def test_drivers_expose_the_matching_functions(self):
        import cdp_driver
        import codebuddy_driver
        import trae_driver
        for mod, fns in ((cdp_driver, ("product_params", "select_context_tier",
                                      "select_thinking_level")),
                         (codebuddy_driver, ("product_params", "select_context_tier",
                                             "select_thinking_level")),
                         (trae_driver, ("product_params", "select_thinking_level",
                                        "set_max_mode"))):
            for fn in fns:
                self.assertTrue(callable(getattr(mod, fn, None)),
                                "%s.%s 不存在" % (mod.__name__, fn))

    def test_api_refuses_agents_without_support(self):
        import m2_api
        r = json.loads(m2_api.agent_tier_run("qwenwork", "read"))
        self.assertFalse(r["ok"])
        self.assertIn("还不能", r["message"])
        # 声明了不可切的类型也必须拒绝, 不能"试试看"
        r2 = json.loads(m2_api.agent_tier_run("trae", "context", level="1M"))
        self.assertFalse(r2["ok"])
        self.assertIn("不支持", r2["message"])
        r3 = json.loads(m2_api.agent_tier_run("workbuddy", "max", on=True))
        self.assertFalse(r3["ok"])
        r4 = json.loads(m2_api.agent_tier_run("trae", "thinking"))
        self.assertFalse(r4["ok"])          # 缺 level
        self.assertIn("level", r4["message"])

    def test_api_passes_level_and_model_through(self):
        import m2_api
        calls = []

        class FakeDriver:
            def select_thinking_level(self, level, model):
                calls.append(("thinking", level, model))
                return {"model": model, "thinking": {"current": level, "changed": True}}

            def select_context_tier(self, level, model):
                calls.append(("context", level, model))
                return {"model": model, "context": {"current": level, "changed": True}}

            def set_max_mode(self, on, model):
                calls.append(("max", on, model))
                return {"model": model, "max": {"current": on, "changed": True}}

            def product_params(self, model):
                calls.append(("read", None, model))
                return {"model": model}

        class FakeAdapter:
            driver = FakeDriver()
            def capabilities(self):
                return {"tier_controls": {
                    "read": True,
                    "switch": {"context": True, "thinking": True, "max": True},
                    "note": "fake"}}

        with mock.patch.object(agent_adapter, "get_adapter", lambda n: FakeAdapter()):
            r = json.loads(m2_api.agent_tier_run("workbuddy", "thinking",
                                                 model="GLM-5.3", level="高"))
            self.assertTrue(r["ok"], r)
            self.assertEqual(calls[-1], ("thinking", "高", "GLM-5.3"))
            r = json.loads(m2_api.agent_tier_run("workbuddy", "context",
                                                 model="Hy4 flash", level="600K"))
            self.assertTrue(r["ok"], r)
            self.assertEqual(calls[-1], ("context", "600K", "Hy4 flash"))
            r = json.loads(m2_api.agent_tier_run("workbuddy", "max",
                                                 model="GLM-5.3", on=True))
            self.assertTrue(r["ok"], r)
            self.assertEqual(calls[-1], ("max", True, "GLM-5.3"))

    def test_codebuddy_switch_is_documented_as_also_switching_model(self):
        """CodeBuddy 的产品行为要写进代码注释与能力说明, 否则调用方会误用。"""
        import inspect
        src = inspect.getsource(__import__("codebuddy_driver"))
        self.assertIn("顺带把这个模型设为当前模型", src)
        self.assertIn("不能发方向键", src)


class TraeRestrictedModels(unittest.TestCase):
    """Trae 受限模型不渲染档位浮层(2026-12-13 实测 GLM-5.4)。

    控制台 `/tiers trae GLM-5.4` 当时报「hover 信息层没出来」, 会被理解成窗口/
    焦点坏了。真实原因是模型在当前方案受限, 客户端根本不给浮层; 错误话术要
    如实说是模型受限。
    """

    def test_restricted_row_text_is_recognized(self):
        import trae_driver
        for text in ("GLM 5.4 受限", "GLM-5.4 (restricted)", "受限模型",
                     "带锁, 没显示档位", "locked for free plan"):
            self.assertTrue(trae_driver._trae_restricted_text(text), text)
        for text in ("GLM 5.3", "Seed-Code", ""):
            self.assertFalse(trae_driver._trae_restricted_text(text), text)

    def test_catalog_lock_note_is_found_for_glm54(self):
        import trae_driver
        note = trae_driver._trae_locked_note("GLM-5.4")
        self.assertIn("带锁", note)
        self.assertEqual(trae_driver._trae_locked_note("GLM-5.3"), "")
        self.assertEqual(trae_driver._trae_locked_note(None), "")

    def test_error_message_blames_the_model_not_the_window(self):
        import inspect
        import trae_driver
        src = inspect.getsource(trae_driver._trae_product_op_async)
        self.assertIn("带锁", src)
        self.assertIn("不显示档位浮层", src)


class MultimodalDeclarations(unittest.TestCase):
    """图片附件只按**实机入口**声明, 不按模型 vision 字段猜(2026-12-13)。

    实机: WorkBuddy / CodeBuddy 同一入口附加 PNG, 免费视觉模型都读出了图里的
    数字; Trae 的附件入口附加图片没有出现在输入框(匹配数 0) → 暂不声明。
    """

    def test_image_is_declared_only_where_live_probe_passed(self):
        import agent_adapter
        for name in ("workbuddy", "codebuddy"):
            kinds = agent_adapter.get_adapter(name).capabilities()[
                "attachments"]["kinds"]
            self.assertIn("image", kinds, name)
        trae = agent_adapter.get_adapter("trae").capabilities()[
            "attachments"]["kinds"]
        self.assertNotIn("image", trae)


class DoubaoThinkingBridge(unittest.TestCase):
    """豆包的产品思考强度就是芯片后缀; 控制台传中文档位要能映射到 select_effort。"""

    def test_chinese_level_maps_to_effort(self):
        import doubao_driver
        calls = []
        old = doubao_driver.select_effort
        doubao_driver.select_effort = lambda e: calls.append(e) or "verified"
        try:
            r = doubao_driver.select_thinking_level("极高")
        finally:
            doubao_driver.select_effort = old
        self.assertEqual(calls, ["ultra"])
        self.assertEqual(r["thinking"]["current"], "极高")
        self.assertTrue(r["thinking"]["changed"])


class ConsoleSlashCommands(unittest.TestCase):
    """控制台 `/命令`(2026-12-13): 本地执行、不进任务队列、不花积分。

    前端在输入框里用 `/` 唤出命令面板; 后端一张注册表 + 两个端点。
    这里只测离线可测的部分: 解析/分发/未知命令/只读边界。
    """

    def setUp(self):
        import console_commands
        self.cc = console_commands

    def test_registry_is_exactly_the_read_only_set(self):
        names = [c["name"] for c in self.cc.list_commands()]
        self.assertEqual(names, ["help", "status", "agents", "tiers",
                                 "checkin", "diag"])
        # 高风险操作不做成斜杠命令: 停任务/删文件/改配置留在按钮上(带确认)
        for bad in ("stop", "kill", "delete", "rm", "reset", "config"):
            self.assertNotIn(bad, names)

    def test_every_command_documents_its_args_and_desc(self):
        for c in self.cc.list_commands():
            self.assertTrue(c["desc"], c)
            self.assertIn("aliases", c)
            self.assertNotIn("fn", c, "对外只暴露元数据, 不暴露函数")

    def test_parse_accepts_chinese_alias_and_args(self):
        self.assertEqual(self.cc.parse("/签到 workbuddy"),
                         ("签到", ["workbuddy"]))
        self.assertEqual(self.cc.parse("  /tiers  workbuddy  GLM-5.3 "),
                         ("tiers", ["workbuddy", "GLM-5.3"]))

    def test_non_commands_are_not_parsed(self):
        for line in ("", "/", "帮我写个文件", "tiers workbuddy"):
            self.assertEqual(self.cc.parse(line), (None, []))

    def test_help_lists_every_command(self):
        r = self.cc.run("/help")
        self.assertTrue(r["ok"])
        for c in self.cc.list_commands():
            self.assertTrue(any("/" + c["name"] in ln for ln in r["lines"]), c)

    def test_unknown_command_points_at_help(self):
        r = self.cc.run("/nope")
        self.assertFalse(r["ok"])
        self.assertIn("/help", " ".join(r["lines"]))

    def test_tiers_without_args_returns_usage_not_an_error(self):
        r = self.cc.run("/tiers")
        self.assertFalse(r["ok"])
        self.assertIn("<agent>", " ".join(r["lines"]))

    def test_tiers_reads_through_the_driver_and_reports_levels(self):
        fake_params = {
            "model": "GLM-5.3",
            "context": {"supported": True, "current": "300K",
                        "levels": ["300K", "600K", "1M"]},
            "thinking": {"supported": True, "current": "高",
                         "levels": ["低", "高", "极致"]},
            "max": {"supported": False},
        }
        ad = mock.Mock()
        ad.capabilities.return_value = {"tier_controls": {"read": True}}
        ad.driver.product_params.return_value = fake_params
        with mock.patch.object(agent_adapter, "get_adapter", return_value=ad):
            r = self.cc.run("/tiers workbuddy GLM-5.3")
        self.assertTrue(r["ok"], r)
        body = "\n".join(r["lines"])
        self.assertIn("上下文：300K（可选 300K/600K/1M）", body)
        self.assertIn("思考强度：高（可选 低/高/极致）", body)
        ad.driver.product_params.assert_called_once_with("GLM-5.3")

    def test_agent_without_product_tiers_says_so_instead_of_guessing(self):
        ad = mock.Mock()
        ad.capabilities.return_value = {"tier_controls": {"read": False}}
        with mock.patch.object(agent_adapter, "get_adapter", return_value=ad):
            r = self.cc.run("/tiers qwenwork")
        self.assertFalse(r["ok"])
        self.assertIn("不支持", r["title"])

    def test_run_result_carries_command_and_elapsed(self):
        r = self.cc.run("/help")
        self.assertEqual(r["command"], "help")
        self.assertIn("elapsed_ms", r)


if __name__ == "__main__":
    unittest.main()
