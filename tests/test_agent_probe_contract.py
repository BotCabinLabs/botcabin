# -*- coding: utf-8 -*-
"""能力审计/在线探针的离线契约测试（不启动 UI）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tools"))

import agent_adapter  # noqa: E402
import agent_capability_audit as audit  # noqa: E402
import agent_probe  # noqa: E402


class TestAuditContract(unittest.TestCase):
    def test_all_active_agents_audit_clean(self):
        caps = agent_adapter.all_capabilities()
        enabled = audit._enabled_map()
        for name in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork"):
            self.assertIn(name, caps)
            row = audit.audit_one(name, caps[name], enabled.get(name))
            self.assertTrue(row["ok"], "%s: %s" % (name, row["errors"]))

    def test_capability_claims_match_hooks(self):
        caps = agent_adapter.all_capabilities()
        # 之前是假能力：quota/checkin 声明 true 但基类抛 unsupported
        self.assertFalse(caps["workbuddy"]["quota"])
        self.assertFalse(caps["codebuddy"]["quota"])
        self.assertFalse(caps["doubao"]["quota"])
        # 2026-12-12 实测(暗号两轮): CodeBuddy / QwenWork 的跟进都能答出上一轮
        # 记住的内容, 此前标 false 的理由不成立
        self.assertTrue(caps["codebuddy"]["follow_up"])
        self.assertTrue(caps["qwenwork"]["follow_up"])
        # QwenWork GUI 无独立推理档
        self.assertEqual(caps["qwenwork"]["reasoning"]["mode"], "none")
        # Trae / CodeBuddy 技能均已接通
        self.assertTrue(caps["trae"]["skills"]["invoke"])
        self.assertTrue(caps["codebuddy"]["skills"]["invoke"])
        # 未自动配置第三方 MCP 时，不声称可调用
        self.assertFalse(caps["workbuddy"]["mcp"]["invoke"])
        self.assertFalse(caps["codebuddy"]["mcp"]["invoke"])
        self.assertFalse(caps["trae"]["mcp"]["invoke"])
        # CLI 不冒充可选模型/停止/跟进
        cli = agent_adapter.get_adapter("qwenwork-cli").capabilities()
        self.assertFalse(cli["model_selection"])
        self.assertFalse(cli["stop"])
        self.assertFalse(cli["follow_up"])

    def test_probe_config_covers_agents(self):
        cfg = agent_probe._load_cfg()
        for name in ("workbuddy", "codebuddy", "trae", "doubao", "qwenwork"):
            self.assertIn(name, cfg["agents"])
        self.assertEqual(cfg["agents"]["codebuddy"]["skill"]["name"], "find-skills")
        self.assertEqual(cfg["agents"]["workbuddy"]["stop"], True)
        # 2026-12-12: CodeBuddy 的停止控件已定位(DIV + aria 含「点击停止」), 开启自动判定
        self.assertEqual(cfg["agents"]["codebuddy"]["stop"], True)


class TestProbeHelpers(unittest.TestCase):
    def test_unicode_hyphen_normalization(self):
        self.assertTrue(agent_probe._match(
            "BC\u2011DOUBAO\u2011ABC123", r"BC\-DOUBAO\-ABC123"))
        self.assertTrue(agent_probe._match("12", r"\b12\b"))
        self.assertFalse(agent_probe._match("13", r"\b12\b"))

    def test_quick_stages(self):
        self.assertEqual(agent_probe.ALL_STAGES[:2], ["status", "text"])


if __name__ == "__main__":
    unittest.main()
