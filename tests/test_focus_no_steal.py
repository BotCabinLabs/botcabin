# -*- coding: utf-8 -*-
"""抢焦点回归: 全局桌面锁 + 定时签到安静模式 + 不重复置前(2026-12-15)。"""
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import desk_lock  # noqa: E402
import doubao_driver as dd  # noqa: E402
import trae_driver as tr  # noqa: E402
import ui_checkin  # noqa: E402
import workbuddy_api as wb  # noqa: E402


class TestDeskLock(unittest.TestCase):
    def tearDown(self):
        # 防御: 测试结束后锁必须可用
        while desk_lock._owner.get("depth"):
            desk_lock.release()

    def test_reentrant_same_thread(self):
        with desk_lock.hold("a"):
            with desk_lock.hold("b"):
                self.assertEqual(desk_lock.current(), "b")
            self.assertEqual(desk_lock.current(), "b")
        self.assertEqual(desk_lock.current(), "")

    def test_second_thread_waits_then_runs(self):
        order = []
        entered = threading.Event()
        release_ev = threading.Event()

        def first():
            with desk_lock.hold("workbuddy"):
                entered.set()
                release_ev.wait(2)
                order.append("first")

        t1 = threading.Thread(target=first)
        t1.start()
        entered.wait(2)

        def second():
            with desk_lock.hold("codebuddy"):
                order.append("second")

        t2 = threading.Thread(target=second)
        t2.start()
        time.sleep(0.2)
        self.assertEqual(order, [])          # 第二个线程被桌面锁挡住
        release_ev.set()
        t1.join(2)
        t2.join(2)
        self.assertEqual(order, ["first", "second"])

    def test_on_wait_is_called(self):
        entered = threading.Event()
        release_ev = threading.Event()
        waited = []

        def first():
            with desk_lock.hold("workbuddy"):
                entered.set()
                release_ev.wait(2)

        t1 = threading.Thread(target=first)
        t1.start()
        entered.wait(2)
        got = {}

        def second():
            got["ok"] = desk_lock.acquire("codebuddy",
                                          on_wait=lambda: waited.append(1))
            if got["ok"]:
                desk_lock.release()

        t2 = threading.Thread(target=second)
        t2.start()
        time.sleep(0.2)
        self.assertEqual(waited, [1])
        release_ev.set()
        t1.join(2)
        t2.join(2)
        self.assertTrue(got.get("ok"))


class TestQuietCheckin(unittest.TestCase):
    def test_ui_checkin_forwards_quiet_to_driver(self):
        seen = {}

        def fake_checkin(quiet=False):
            seen["quiet"] = quiet
            return {"ok": True}

        fake = types.ModuleType("doubao_driver")
        fake.checkin = fake_checkin
        with mock.patch.dict(sys.modules, {"doubao_driver": fake}):
            r = ui_checkin.ui_checkin("doubao", quiet=True)
        self.assertTrue(r.get("ok"))
        self.assertTrue(seen.get("quiet"))

    def test_doubao_quiet_skips_ui_path(self):
        async def fake_api():
            return {"ok": True, "via": "api"}

        called = {"ui": False}

        async def fake_ui(*a, **k):
            called["ui"] = True
            return {"ok": True}

        with mock.patch.object(dd, "ensure_doubao", lambda: "cdp-ready"), \
             mock.patch.object(dd, "cdp_alive", lambda: True), \
             mock.patch.object(dd, "_find_main_hwnd", lambda: 1), \
             mock.patch.object(dd, "_checkin_async", fake_api), \
             mock.patch("doubao_ui_checkin.run_async", fake_ui), \
             mock.patch.object(dd, "_doubao_lock", threading.RLock()):
            r = dd.checkin(quiet=True)
        self.assertTrue(r.get("ok"))
        self.assertFalse(called["ui"])

    def test_doubao_quiet_not_running_does_not_launch(self):
        with mock.patch.object(dd, "ensure_doubao") as m, \
             mock.patch.object(dd, "cdp_alive", lambda: False), \
             mock.patch.object(dd, "_doubao_lock", threading.RLock()):
            r = dd.checkin(quiet=True)
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("err"), "not_running_quiet")
        m.assert_not_called()

    def test_trae_quiet_skips_avatar_fallback(self):
        async def fake_ipc():
            return {"ok": False, "err": "no_ipc"}

        called = {"avatar": False}

        async def fake_avatar():
            called["avatar"] = True
            return {"ok": True}

        with mock.patch.object(tr, "ensure_trae", lambda: "cdp-ready"), \
             mock.patch.object(tr, "cdp_alive", lambda: True), \
             mock.patch.object(tr, "_ws_ready", lambda: True), \
             mock.patch.object(tr, "_wait_page_ready", lambda *a, **k: True), \
             mock.patch.object(tr, "_ipc_checkin_async", fake_ipc), \
             mock.patch.object(tr, "_checkin_async", fake_avatar):
            r = tr.checkin(quiet=True)
        self.assertFalse(r.get("ok"))
        self.assertFalse(called["avatar"])

    def test_workbuddy_checkin_has_quiet_and_no_bring_to_front(self):
        import inspect
        self.assertIn("quiet", inspect.signature(wb.checkin).parameters)
        self.assertIn("quiet", inspect.signature(wb.checkin_native).parameters)
        src = (ROOT / "scripts" / "workbuddy_api.py").read_text(encoding="utf-8")
        self.assertNotIn('await call("Page.bringToFront")', src)


if __name__ == "__main__":
    unittest.main()
