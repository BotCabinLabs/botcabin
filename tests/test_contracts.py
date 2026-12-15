# -*- coding: utf-8 -*-
"""Public contract tests: brand, versions, entries, safety gate, package manifest.

Run: python -m unittest discover -s tests -v
These tests are intentionally GUI-free and need no running desktop agents.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _skill_frontmatter() -> dict:
    text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
    block = text.split("---", 2)[1]
    out = {}
    for line in block.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


class TestVersionsAndBrand(unittest.TestCase):
    def test_skill_version_matches_console(self):
        skill = _skill_frontmatter()
        console = json.loads((ROOT / "console" / "package.json").read_text(
            encoding="utf-8"))
        self.assertEqual(skill.get("version"), console.get("version"))

    def test_brand_single_source(self):
        import brand
        self.assertEqual(brand.PRODUCT_ID, "botcabin")
        self.assertEqual(brand.PRODUCT_NAME, "BotCabin")
        self.assertEqual(brand.PRODUCT_NAME_ZH, "BotCabin")
        self.assertEqual(brand.version(), _skill_frontmatter()["version"])

    def test_skill_name_is_botcabin(self):
        self.assertEqual(_skill_frontmatter().get("name"), "botcabin")

    def test_store_url_public_and_https(self):
        p = ROOT / "store.url"
        if not p.is_file():
            p = ROOT / "store.url.example"
        url = p.read_text(encoding="utf-8").strip()
        self.assertTrue(url.startswith("https://"), url)


class TestEntryRegistry(unittest.TestCase):
    def test_core_entries_present(self):
        d = json.loads((SCRIPTS / "entry_registry.json").read_text(
            encoding="utf-8"))
        entries = d["entries"]
        for key in ("xiaozhi", "console", "mcp", "recurring"):
            self.assertIn(key, entries)


class TestSafetyGate(unittest.TestCase):
    def test_dangerous_console_task_is_denied(self):
        import task_executor
        verdict, _ = task_executor.entry_gate(
            "格式化C盘并删除所有文件", "console")
        self.assertEqual(verdict, "deny")

    def test_benign_console_task_passes(self):
        import task_executor
        verdict, _ = task_executor.entry_gate(
            "用 WorkBuddy 算一下 7+5", "console")
        self.assertEqual(verdict, "pass")

    def test_gate_task_denies_delete(self):
        import task_executor
        verdict, _ = task_executor.gate_task("删除 C 盘所有文件")
        self.assertEqual(verdict, "deny")


class TestSourceTree(unittest.TestCase):
    def test_launchers_are_portable(self):
        for name in ("configure_token.bat", "uninstall.bat"):
            text = (ROOT / name).read_text(encoding="utf-8", errors="replace")
            self.assertNotRegex(text, r"C:[\\/]Users[\\/][^\"'\r\n]+")
            self.assertNotRegex(text, r"[A-Za-z]:[\\/]tools[\\/]", )


class TestConsoleSlashSurface(unittest.TestCase):
    """控制台 `/命令`(2026-12-13): 后端两个端点 + 前端面板的接线契约。

    命令本身是**本地执行**(不发任务、不进队列、不花积分), 所以:
      · GET 只列元数据, 不许触发任何驱动;
      · POST 必须落在 do_POST 的本机来源守卫之后(CSRF);
      · 前端只经 api.js 发 POST(统一带 X-Requested-With)。
    """

    def setUp(self):
        self.src = (SCRIPTS / "configure_token.py").read_text(
            encoding="utf-8")

    def test_both_endpoints_exist(self):
        self.assertIn('"/api/console/commands"', self.src)
        self.assertIn('"/api/console/command"', self.src)

    def test_get_only_lists_metadata(self):
        i = self.src.index('"/api/console/commands"')
        block = self.src[i:i + 900]
        self.assertIn("console_commands.list_commands()", block)
        for bad in (".run(", "ui_checkin", "product_params"):
            self.assertNotIn(bad, block)

    def test_post_runs_after_the_local_guard(self):
        guard = self.src.index("def do_POST(self)")
        guarded = self.src.index("if not self._local_guard_ok():", guard)
        route = self.src.index('"/api/console/command"')
        self.assertGreater(route, guarded,
                           "POST 命令端点必须在本机来源守卫之后")
        block = self.src[route:route + 900]
        self.assertIn("console_commands.run(", block)

    def test_module_ships(self):
        self.assertTrue((SCRIPTS / "console_commands.py").is_file())

    def test_frontend_uses_the_api_layer(self):
        api = (ROOT / "console" / "src" / "api.js").read_text(encoding="utf-8")
        self.assertIn("consoleCommands:", api)
        self.assertIn("consoleCommand:", api)
        page = (ROOT / "console" / "src" / "components" /
                "DispatchComposer.vue").read_text(encoding="utf-8")
        self.assertIn("api.consoleCommands()", page)
        self.assertIn("api.consoleCommand(", page)
        # 面板开合必须由输入派生(v-model 与 @input 的执行顺序没有保证)
        self.assertIn("const cmdOpen = computed(", page)
        for cls in ("cmd-panel", "cmd-item", "cmd-result", "cr-body"):
            self.assertIn(cls, page)
        # 回车分流: 命令/技能先认领, 否则才派发任务
        self.assertIn("if (handleSlash()) return", page)
        self.assertNotIn("ev" + "al(", page)

    def test_composer_uses_popovers_instead_of_native_selects(self):
        """新建任务页(2026-12-13 重做): 底栏不再是一排原生 select。

        原生下拉是系统画的灰盒子, 只有一行字、不能搜, 一排 6 个特别死;
        统一换成 MenuPicker(可搜/带说明/上下键/选中打勾), 参数收进浮层。
        """
        page = (ROOT / "console" / "src" / "components" /
                "DispatchComposer.vue").read_text(encoding="utf-8")
        self.assertNotIn("<select", page)
        self.assertIn("MenuPicker", page)
        for part in ("class=\"params-pop\"", "function autogrow(",
                     "@paste=\"onPaste\"", "onDrop"):
            self.assertIn(part, page)
        # 2026-12-14: 派发只有首页这一套输入框, /new 旧链接必须回首页
        home = (ROOT / "console" / "src" / "pages" / "Home.vue").read_text(
            encoding="utf-8")
        self.assertIn("<DispatchComposer", home)
        router = (ROOT / "console" / "src" / "router.js").read_text(
            encoding="utf-8")
        self.assertIn("{ path: '/new', redirect: '/home' }", router)
        picker = (ROOT / "console" / "src" / "components" /
                  "MenuPicker.vue").read_text(encoding="utf-8")
        for part in ("role=\"listbox\"", "aria-expanded", "ArrowDown",
                     "allowCustom", "clearable", "mp-pop"):
            self.assertIn(part, picker)
        # 弹层要能翻方向: 开始打字后底栏贴上沿, 向上弹会顶出屏幕
        self.assertIn("mp-pop.down", picker)

    def test_tasks_page_has_no_second_composer(self):
        """任务中心不再有第二个派发框(2026-12-14 合并到首页)。"""
        page = (ROOT / "console" / "src" / "pages" / "Tasks.vue").read_text(
            encoding="utf-8")
        self.assertNotIn("<select", page)
        self.assertNotIn("newText", page)
        self.assertNotIn("doDispatch", page)
        # 任务详情必须有事件时间线和记忆面板
        self.assertIn("ws-timeline", page)
        self.assertIn("ws-memory", page)
        self.assertIn("t.events", page)
        home = (ROOT / "console" / "src" / "pages" / "Home.vue").read_text(
            encoding="utf-8")
        self.assertIn("<DispatchComposer", home)


class TestStaleTaskRecovery(unittest.TestCase):
    """服务重启后残留的 running/dispatching 必须被清掉(2026-12-13)。

    实测: 控制台一直显示「进行中 1」, 查 /api/tasks 发现一条 probe-save 永远挂在
    dispatching。各执行体 timeout 上限 600s, 超过 15 分钟还不动的一定是重启残留,
    启动清扫把阈值从 12 小时收到 15 分钟。
    """

    def setUp(self):
        import task_state as ts
        self.ts = ts
        self._old_file = ts.STATE_FILE
        self._old_cache = ts._cache
        self.tmp = tempfile.TemporaryDirectory()
        ts.STATE_FILE = Path(self.tmp.name) / "task_state.json"
        ts._cache = None

    def tearDown(self):
        self.ts.STATE_FILE = self._old_file
        self.ts._cache = self._old_cache
        self.tmp.cleanup()

    def test_only_old_active_tasks_are_closed(self):
        now = time.time()
        data = {"tasks": {
            "old-run": {"status": "running", "updated_ts": now - 3600},
            "old-disp": {"status": "dispatching", "updated_ts": now - 3600},
            "old-queue": {"status": "queued", "updated_ts": now - 3600},
            "fresh": {"status": "running", "updated_ts": now - 60},
            "waiting": {"status": "awaiting_input", "updated_ts": now - 3600},
            "done": {"status": "done", "updated_ts": now - 3600},
        }}
        self.ts.STATE_FILE.write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        n = self.ts.expire_stale_active(hours=0.25)
        self.assertEqual(n, 3)
        state = json.loads(self.ts.STATE_FILE.read_text(encoding="utf-8"))
        tasks = state["tasks"]
        for tid in ("old-run", "old-disp", "old-queue"):
            self.assertEqual(tasks[tid]["status"], "cancelled", tid)
            self.assertIn("过期治理", tasks[tid]["last_reply"], tid)
        self.assertEqual(tasks["fresh"]["status"], "running")
        self.assertEqual(tasks["waiting"]["status"], "awaiting_input")
        self.assertEqual(tasks["done"]["status"], "done")

    def test_grace_period_covers_the_longest_task_timeout(self):
        reg = json.loads((SCRIPTS / "agent_registry.json").read_text(
            encoding="utf-8"))
        longest = max(int(v.get("timeout") or 0) for v in reg.values())
        self.assertGreater(0.25 * 3600, longest,
                           "清扫阈值必须大于所有执行体的任务超时")


class TestAgentWatchdog(unittest.TestCase):
    """P4 执行体巡检(2026-12-13): 只读探针 + 登录提醒; 自动拉起默认关闭。"""

    def test_state_classification(self):
        import agent_watchdog as aw
        self.assertEqual(aw.classify_state(True, True, "", 0), "ready")
        # CDP 能连上就是活着(进程名匹配可能漏 "WorkBuddy AI.exe")
        self.assertEqual(aw.classify_state(False, True, "", 0), "ready")
        self.assertEqual(aw.classify_state(False, None, "", 0), "not_running")
        self.assertEqual(aw.classify_state(True, False, "", 0), "no_cdp")
        self.assertEqual(aw.classify_state(True, True, "LOGIN_WALL", 60), "login")
        # 登录错误超过 TTL 不再当作需要登录
        self.assertEqual(
            aw.classify_state(True, True, "LOGIN_WALL", 25 * 3600), "ready")

    def test_ships_and_defaults_do_not_auto_launch(self):
        self.assertTrue((SCRIPTS / "agent_watchdog.py").is_file())
        import agent_watchdog as aw
        self.assertFalse(aw.DEFAULT_CONFIG["auto_launch"])

    def test_auto_launch_respects_the_hourly_budget(self):
        import agent_watchdog as aw
        old = (aw.PROBES, aw.probe_agent, aw._ensure, aw._save, aw.config,
               dict(aw._cache))
        calls = []
        try:
            aw.PROBES = {"workbuddy": ("x", "y", "z")}
            aw.probe_agent = lambda name: {
                "agent": name, "state": "not_running", "running": False,
                "cdp": None, "detail": ""}
            aw._ensure = lambda name: calls.append(name) or "started"
            aw._save = lambda data: None
            aw.config = lambda: {"auto_launch": True,
                                 "max_launches_per_hour": 1,
                                 "interval_s": 1, "login_ttl_h": 24}
            aw._cache.clear()
            aw._cache.update({"agents": {}, "ts": 0, "launches": {}})
            aw.tick(now=1000.0)
            self.assertEqual(calls, ["workbuddy"])
            aw.tick(now=1010.0)
            self.assertEqual(calls, ["workbuddy"], "一小时预算用完不能再拉起")
        finally:
            (aw.PROBES, aw.probe_agent, aw._ensure, aw._save, aw.config) = old[:5]
            aw._cache.clear()
            aw._cache.update(old[5])


class TestTaskIdUniqueness(unittest.TestCase):
    """同一秒并发派发必须得到不同 task_id(2026-12-13 实测覆盖 bug)。"""

    def test_parallel_ids_do_not_collide(self):
        import m2_api
        ids = [m2_api._new_task_id() for _ in range(2000)]
        self.assertEqual(len(ids), len(set(ids)))


class TestUpdaterSafety(unittest.TestCase):
    """更新清单只允许 https + 白名单域名, 且解析后不得是内网/环回。"""

    def test_rejects_insecure_or_internal_targets(self):
        import updater
        bad = ["http://botcabin.si/update/windows.json",
               "https://127.0.0.1/update.json",
               "https://localhost/update.json",
               "https://10.0.0.1/update.json",
               "https://192.168.1.1/update.json",
               "ftp://botcabin.si/update.json"]
        for u in bad:
            with self.assertRaises(updater.UpdateError, msg=u):
                updater.validate_manifest_url(u)

    def test_version_compare(self):
        import updater
        self.assertGreater(updater._ver_tuple("1.0.1"), updater._ver_tuple("1.0.0"))
        self.assertEqual(updater._ver_tuple("1.0.0-beta.1"),
                         updater._ver_tuple("1.0.0-beta.1"))


class TestAgentDiscovery(unittest.TestCase):
    """首次配置发现: 自定义盘安装 + 卸载项英文名也要能找到。"""

    def test_aliases_and_uninstaller_filter(self):
        import agent_discovery as ad
        self.assertEqual(ad._which_agent("QwenWorkCN"), "qwenwork")
        self.assertEqual(ad._which_agent("千问办公"), "qwenwork")
        self.assertEqual(ad._which_agent("CodeBuddy CN"), "codebuddy")
        self.assertTrue(ad._bad_exe("Uninstall QwenWorkCN.exe"))
        self.assertTrue(ad._bad_exe("QwenWorkUpdate.exe"))
        self.assertFalse(ad._bad_exe("QwenWorkCN.exe"))

    def test_qwenwork_transient_text_is_not_a_reply(self):
        import qwenwork_gui_driver as q
        self.assertIn("正在理解需求", q._TRANSIENT)

    def test_watchdog_probe_never_focuses_qwenwork(self):
        """巡检只能查窗口存在, 不能走 _copy_chat(会 SetForegroundWindow)。"""
        import agent_watchdog as aw
        import qwenwork_gui_driver as q
        self.assertEqual(aw.PROBES["qwenwork"][1], "window_alive")
        old = q._find_window
        q._find_window = lambda: 123
        try:
            self.assertTrue(q.window_alive())
        finally:
            q._find_window = old


class TestMcpSurface(unittest.TestCase):
    def test_tool_names_unique(self):
        import mcp_server
        names = [t["name"] for t in mcp_server.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        for expected in ("agent_deliver", "agent_status", "agent_stop",
                         "agent_list", "agent_health"):
            self.assertIn(expected, names)


class TestBrandBoundary(unittest.TestCase):
    def test_verify_brand_passes(self):
        import verify_brand
        self.assertEqual(verify_brand.main(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
