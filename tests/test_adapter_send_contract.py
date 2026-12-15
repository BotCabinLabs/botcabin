# -*- coding: utf-8 -*-
"""Offline: every adapter's send() must return a str on both the plain and skill paths.

Regression guard(2026-12-12): a misplaced `return` inside `if skill:` made
TraeAdapter.send() return None for every non-skill send (text/attachments),
while the skill branch kept working — so a skill-only check stayed green.
"""
import inspect
import sys
import textwrap
import ast
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import agent_adapter  # noqa: E402

AGENTS = ["workbuddy", "codebuddy", "trae", "doubao", "qwenwork"]


def _async(value):
    """返回一个协程函数, 用来替换驱动里的 async 方法(保持离线)。"""
    async def _fn(*a, **k):
        return value
    return _fn


class TestAdapterSendAlwaysReturnsText(unittest.TestCase):
    def test_plain_and_skill_paths_return_strings(self):
        for name in AGENTS:
            ad = agent_adapter.get_adapter(name)
            for kwargs in ({}, {"skill": "x"}, {"attachments": ["C:/tmp/a.txt"]}):
                with self.subTest(agent=name, kwargs=kwargs):
                    # _deliver_async / _poll_tail_async 也要打桩: WB 附件分支直接
                    # 调驱动的协程(不经 deliver_and_collect), 不打桩就会连真实
                    # WorkBuddy(2026-12-14 重启后暴露), 而这条用例声明是离线的。
                    with mock.patch.object(ad, "ensure", return_value="ok"), \
                            mock.patch.object(ad, "select_model",
                                              create=True, return_value="ok"), \
                            mock.patch.object(ad, "select_effort",
                                              create=True, return_value="ok"), \
                            mock.patch.object(ad, "attach",
                                              return_value={"ok": True}), \
                            mock.patch.object(ad, "_attach_wait",
                                              return_value=0), \
                            mock.patch.object(ad, "_select_skill",
                                              create=True,
                                              return_value="selected:x"), \
                            mock.patch.object(ad, "_send_with_skill",
                                              create=True,
                                              return_value="ANSWER"), \
                            mock.patch.object(ad.driver, "ensure_visible",
                                              create=True,
                                              return_value="visible"), \
                            mock.patch.object(ad.driver, "new_task",
                                              create=True, return_value=True), \
                            mock.patch.object(ad.driver, "new_chat",
                                              create=True, return_value=True), \
                            mock.patch.object(ad.driver, "send_and_collect",
                                              create=True,
                                              return_value="ANSWER"), \
                            mock.patch.object(ad.driver, "deliver_and_collect",
                                              create=True,
                                              return_value="ANSWER"), \
                            mock.patch.object(ad.driver, "_deliver_async",
                                              create=True,
                                              side_effect=_async("SNAP")), \
                            mock.patch.object(ad.driver, "_poll_tail_async",
                                              create=True,
                                              side_effect=_async("ANSWER")):
                        out = ad.send("只回答数字 1+2，不要解释", timeout=5,
                                      **kwargs)
                        self.assertIsInstance(
                            out, str, "%s send(%s) 返回了 %r"
                            % (name, kwargs, out))

    def test_trae_send_ends_with_top_level_return(self):
        src = inspect.getsource(agent_adapter.TraeAdapter.send)
        lines = [l for l in src.splitlines() if l.strip()]
        self.assertTrue(lines[-1].strip().startswith("return "),
                        "TraeAdapter.send 末尾不是 return: %r" % lines[-1])
        self.assertEqual(lines[-1][:8], "        ",
                         "return 缩进不在方法体顶层(可能落进某个分支)")

    def test_every_adapter_send_ends_with_return(self):
        # AST 级检查: 方法体最后一条语句必须是顶层 return(不能落在某个分支里)
        for name in AGENTS:
            ad = agent_adapter.get_adapter(name)
            cls = type(ad)
            if "send" not in cls.__dict__:
                continue  # 用基类 AgentAdapter.send
            fn = ast.parse(textwrap.dedent(inspect.getsource(cls.send))).body[0]
            self.assertTrue(isinstance(fn.body[-1], ast.Return),
                            "%s.send 方法体最后一条不是顶层 return" % name)


if __name__ == "__main__":
    unittest.main()
