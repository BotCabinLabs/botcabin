# -*- coding: utf-8 -*-
"""能力适配层契约测试（2026-12-10）。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_adapter  # noqa: E402
import model_catalog  # noqa: E402


class TestCapabilityDescriptors(unittest.TestCase):
    def test_all_five_agents_present(self):
        caps = agent_adapter.all_capabilities()
        for name in ("workbuddy", "codebuddy", "trae", "qoder", "doubao",
                     "qwenwork"):
            self.assertIn(name, caps)
        for name in ("workbuddy", "codebuddy", "trae", "qoder", "doubao"):
            self.assertGreater(len(caps[name]["models"]), 0)

    def test_reasoning_modes_are_truthful(self):
        caps = agent_adapter.all_capabilities()
        self.assertEqual(caps["doubao"]["reasoning"]["mode"], "independent")
        self.assertEqual(caps["doubao"]["reasoning"]["levels"],
                         ["low", "medium", "high", "ultra", "max"])
        self.assertEqual(caps["codebuddy"]["reasoning"]["mode"], "none")
        self.assertEqual(caps["trae"]["reasoning"]["mode"], "none")
        self.assertEqual(caps["workbuddy"]["reasoning"]["mode"], "model_tier")
        self.assertEqual(caps["qoder"]["reasoning"]["mode"], "model_tier")

    def test_unsupported_effort_raises(self):
        cb = agent_adapter.get_adapter("codebuddy")
        with self.assertRaises(agent_adapter.CapabilityUnsupported):
            cb.select_effort("high")
        tr = agent_adapter.get_adapter("trae")
        with self.assertRaises(agent_adapter.CapabilityUnsupported):
            tr.select_effort("high")

    def test_attachment_capability_flags(self):
        caps = agent_adapter.all_capabilities()
        self.assertTrue(caps["codebuddy"]["attachments"]["supported"])
        self.assertTrue(caps["workbuddy"]["attachments"]["supported"])
        self.assertTrue(caps["trae"]["attachments"]["supported"])
        self.assertTrue(caps["doubao"]["attachments"]["supported"])
        self.assertFalse(caps["qoder"]["attachments"]["supported"])
        self.assertTrue(caps["qwenwork"]["text"])
        self.assertTrue(caps["qwenwork"]["attachments"]["supported"])
        self.assertTrue(caps["qwenwork"]["skills"]["supported"])
        self.assertTrue(caps["qwenwork"]["skills"]["invoke"])
        self.assertTrue(caps["qwenwork"]["mcp"]["supported"])
        self.assertTrue(caps["qwenwork"]["mcp"]["invoke"])
        self.assertEqual(caps["qwenwork"]["reasoning"]["mode"], "none")
        self.assertEqual(len(caps["qwenwork"]["models"]), 15)
        self.assertIn("Qwen3.8-Max", caps["qwenwork"]["models"])
        self.assertIn("MiniMax-M3.1-Flash", caps["qwenwork"]["models"])
        cli = agent_adapter.get_adapter("qwenwork-cli").capabilities()
        self.assertTrue(cli["attachments"]["supported"])
        self.assertTrue(cli["skills"]["supported"])
        self.assertTrue(cli["mcp"]["supported"])

    def test_qoder_blocked_is_explicit(self):
        caps = agent_adapter.all_capabilities()
        self.assertEqual(caps["qoder"]["blocked"]["code"], "model_invalid")


class TestModelCatalog(unittest.TestCase):
    def test_catalog_counts(self):
        self.assertGreaterEqual(len(model_catalog.catalog_for("workbuddy")), 19)
        self.assertGreaterEqual(len(model_catalog.catalog_for("codebuddy")), 17)
        self.assertGreaterEqual(len(model_catalog.catalog_for("trae")), 23)
        self.assertGreaterEqual(len(model_catalog.catalog_for("qoder")), 20)
        self.assertGreaterEqual(len(model_catalog.catalog_for("doubao")), 18)

    def test_known_models_present(self):
        for agent in ("workbuddy", "codebuddy", "trae", "qoder"):
            ids = [m["id"] for m in model_catalog.catalog_for(agent)]
            self.assertIn("MiniMax-M4", ids, agent)
        doubao = [m["id"] for m in model_catalog.catalog_for("doubao")]
        for mid in ("MiniMax M4", "豆包 2.1 Lite", "GLM 5.4", "Step 5",
                    "MiMo V2.6 Flash"):
            self.assertIn(mid, doubao)

    def test_effort_resolution(self):
        self.assertEqual(model_catalog.efforts_for("doubao", "MiniMax M4"),
                         ["low", "medium", "high", "ultra", "max"])
        self.assertEqual(model_catalog.efforts_for("doubao", "豆包 2.1 Lite"),
                         ["low", "medium", "high"])
        self.assertEqual(model_catalog.efforts_for("doubao", "GLM 5.4"),
                         ["low", "high", "max"])
        self.assertEqual(model_catalog.efforts_for("doubao", "Qwen 4 Max"),
                         ["low", "high", "ultra"])
        self.assertEqual(model_catalog.efforts_for("trae", "MiniMax-M4"), [])
        self.assertEqual(model_catalog.efforts_for("codebuddy", "Hy4 flash"), [])
        self.assertEqual(model_catalog.resolve_effort(
            "doubao", "豆包 2.1 Lite", "max"), "high")
        self.assertEqual(model_catalog.resolve_effort(
            "doubao", "GLM 5.4", "medium"), "low")
        self.assertEqual(model_catalog.resolve_effort(
            "doubao", "MiniMax M4", "max"), "max")

    def test_models_detail_per_model_levels(self):
        caps = agent_adapter.all_capabilities()
        detail = {m["id"]: m for m in caps["doubao"]["models_detail"]}
        self.assertEqual(detail["豆包 2.1 Lite"]["reasoning"]["levels"],
                         ["low", "medium", "high"])
        self.assertEqual(detail["MiniMax M4"]["reasoning"]["levels"],
                         ["low", "medium", "high", "ultra", "max"])
        self.assertEqual(detail["GLM 5.4"]["reasoning"]["levels"],
                         ["low", "high", "max"])
        self.assertEqual(detail["Qwen 4 Max"]["reasoning"]["levels"],
                         ["low", "high", "ultra"])
        self.assertEqual(detail["豆包 2.1 Pro"]["blocked"]["code"],
                         "subscription")
        trae = {m["id"]: m for m in caps["trae"]["models_detail"]}
        restricted = {k for k, v in trae.items()
                      if v.get("blocked") and v["blocked"]["code"] == "restricted"}
        self.assertEqual(restricted, {"GLM-5.4", "Kimi-K3.1-Pro",
                                      "Kimi-K3.1-Pro-Highspeed", "Qwen4-Max"})
        qoder = caps["qoder"]["models_detail"]
        self.assertTrue(all(m.get("blocked") for m in qoder))


class TestReplyClean(unittest.TestCase):
    def test_strips_old_turns_and_metrics(self):
        raw = ("old answer\n共消耗\n1.0\nMiniMax-M4\n19:00\n"
               "只回答附件文件中的验证码，不要解释\n19:01\nWorkBuddy\n"
               "已完成 5s\n\nBOTCABIN-TEST-1\n\n共消耗\n2.0\nMiniMax-M4\n19:02")
        out = agent_adapter.clean_reply(raw, "只回答附件文件中的验证码，不要解释")
        self.assertEqual(out, "BOTCABIN-TEST-1")

    def test_preserves_code_indent(self):
        raw = "任务\n19:01\nWorkBuddy\n已完成 3s\ndef f():\n    return 1"
        out = agent_adapter.clean_reply(raw, "任务")
        self.assertIn("    return 1", out)


class TestDispatchValidation(unittest.TestCase):
    def test_rejects_url_attachment(self):
        import m2_api
        r = json.loads(m2_api.dispatch({
            "text": "x", "agent": "doubao",
            "attachments": ["https://example.com/a.txt"]}))
        self.assertFalse(r["ok"])
        self.assertIn("URL", r["message"])

    def test_rejects_missing_attachment(self):
        import m2_api
        r = json.loads(m2_api.dispatch({
            "text": "x", "agent": "doubao",
            "attachments": [str(ROOT / "data" / "no-such-file-xyz.txt")]}))
        self.assertFalse(r["ok"])
        self.assertIn("附件不存在", r["message"])


if __name__ == "__main__":
    unittest.main()
