# -*- coding: utf-8 -*-
"""Remote gateway contract (2026-12-14): 令牌 / 作用域 / 限流 / 审计 / 远程安全闸。

全部纯逻辑单测, 不开网络、不开任何监听端口; 令牌一律由 remote_gateway.generate_token
在运行时生成(≥24 字符), 只以 SHA-256 入库, 绝不写入任何持久化的可用凭据。
"""
import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import remote_gateway as rg  # noqa: E402
import bridge_core  # noqa: E402
import task_queue  # noqa: E402
import telemetry  # noqa: E402


def _tok() -> str:
    return rg.generate_token()


class _Base(unittest.TestCase):
    """把 remote_gateway / task_queue 的持久化路径都重定向到临时目录。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self._old = {
            "cfg": rg.CONFIG_FILE, "audit": rg.AUDIT_FILE,
            "status": rg.STATUS_FILE, "max_bytes": rg.AUDIT_MAX_BYTES,
            "q_root": task_queue.ROOT, "q_data": task_queue.DATA_DIR,
            "q_file": task_queue.QUEUE_FILE,
            "log": bridge_core.LOG_FILE, "notify": telemetry.notify,
        }
        rg.CONFIG_FILE = d / "config.json"
        rg.AUDIT_FILE = d / "remote_audit.jsonl"
        rg.STATUS_FILE = d / "remote_status.json"
        task_queue.ROOT = d
        task_queue.DATA_DIR = d / "data"
        task_queue.QUEUE_FILE = d / "data" / "inbox.json"
        # 测试期不写真实安装目录、不弹气泡: 桥日志/桥状态重定向, notify 置空
        bridge_core.LOG_FILE = d / "bridge.log"
        bridge_core.STATUS_FILE = d / "status.json"
        telemetry.notify = lambda *a, **k: None

    def tearDown(self):
        for k, v in self._old.items():
            if k.startswith("q_"):
                name = {"q_root": "ROOT", "q_data": "DATA_DIR",
                        "q_file": "QUEUE_FILE"}[k]
                setattr(task_queue, name, v)
            elif k in ("log",):
                setattr(bridge_core, "LOG_FILE", v)
            elif k == "notify":
                setattr(telemetry, "notify", v)
            else:
                setattr(rg, {"cfg": "CONFIG_FILE", "audit": "AUDIT_FILE",
                             "status": "STATUS_FILE",
                             "max_bytes": "AUDIT_MAX_BYTES"}[k], v)
        self.tmp.cleanup()

    def _audit_text(self) -> str:
        if not rg.AUDIT_FILE.exists():
            return ""
        return rg.AUDIT_FILE.read_text(encoding="utf-8")


class _FakeWS:
    """BridgeSession 的最小 ws 替身: 顺序收帧、记录发帧。"""

    def __init__(self, incoming):
        self._incoming = list(incoming)
        self.sent = []

    def __aiter__(self):
        self._it = iter(self._incoming)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration

    async def send(self, text: str):
        self.sent.append(text)


def _call(cid, name, args=None, i=1):
    return json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                       "params": {"name": name, "arguments": args or {}}},
                      ensure_ascii=False)


def _run_session(ws, principal, limiter=None):
    guard = rg.DispatchGuard(principal, limiter=limiter, remote=("127.0.0.1", 5555))
    session = bridge_core.BridgeSession(
        ws, "listen:test", proactive_init=False,
        source="remote:%s" % principal.name, entry="remote",
        tool_guard=guard.check, on_tool_result=guard.note_result)
    asyncio.run(session.run())
    return ws.sent


class TestTokenBasics(_Base):
    def test_generate_token_length_and_alphabet(self):
        ok = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
        for _ in range(50):
            t = rg.generate_token()
            self.assertEqual(len(t), 32)
            self.assertTrue(set(t) <= ok)

    def test_hash_auth_correct_incorrect_empty(self):
        a, b = _tok(), _tok()
        principals = rg.load_principals({}, cli_token=a)
        hit = rg.authenticate(a, principals)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.name, "default")
        self.assertEqual(hit.scopes, ("submit", "read"))
        self.assertIsNone(rg.authenticate(b, principals))
        self.assertIsNone(rg.authenticate("", principals))
        # 明文永不落盘: 主体对外视图里只有名字/scope, 存储侧只有哈希
        self.assertNotIn(a, json.dumps([p.public() for p in principals]))
        self.assertEqual(principals[0].sha256, rg.hash_token(a))

    def test_auth_iterates_all_entries(self):
        tokens = [_tok() for _ in range(4)]
        principals = rg.load_principals(
            {"listen_tokens": [{"name": "p%d" % i, "sha256": rg.hash_token(t),
                                "scopes": ["read"]} for i, t in enumerate(tokens)]})
        hit = rg.authenticate(tokens[3], principals)
        self.assertEqual(hit.name, "p3")

    def test_short_token_is_invalid_everywhere(self):
        self.assertTrue(rg.token_problem("short-token"))
        self.assertFalse(rg.token_problem(_tok()))
        with self.assertRaises(ValueError):
            rg.load_principals({"listen_token": "short-token"})
        cfg_file = rg.CONFIG_FILE
        cfg_file.write_text(json.dumps({"listen_token": "short-token"}),
                            encoding="utf-8")
        with self.assertRaises(ValueError):
            rg.load_principals(rg.read_config())
        with self.assertRaises(ValueError):
            rg.load_principals({}, token_file=self._token_file(["short-token x"]))

    def _token_file(self, lines) -> Path:
        p = Path(self.tmp.name) / "tokens.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p


class TestTokenFile(_Base):
    def test_parse_comments_blank_and_scopes(self):
        a, b = _tok(), _tok()
        p = Path(self.tmp.name) / "tokens.txt"
        p.write_text(
            "# 监听令牌(改文件即轮换)\n"
            "\n"
            "%s\n" % a +
            "%s phone read\n" % b +
            "%s ops submit,read # 行内注释\n" % _tok(),
            encoding="utf-8")
        entries = rg.parse_token_file(p)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0]["name"], "default")
        self.assertEqual(entries[0]["scopes"], ("submit", "read"))
        self.assertEqual(entries[1]["name"], "phone")
        self.assertEqual(entries[1]["scopes"], ("read",))
        self.assertEqual(entries[2]["name"], "ops")
        self.assertEqual(entries[2]["scopes"], ("submit", "read"))

    def test_reload_picks_up_rotation_without_restart(self):
        a, b = _tok(), _tok()
        p = Path(self.tmp.name) / "tokens.txt"
        p.write_text(a + "\n", encoding="utf-8")
        principals = rg.load_principals({}, token_file=p)
        self.assertIsNotNone(rg.authenticate(a, principals))
        # 轮换 = 改文件; 每次连接重新 load → 旧令牌失效, 新令牌生效
        p.write_text(b + " phone\n", encoding="utf-8")
        principals = rg.load_principals({}, token_file=p)
        self.assertIsNone(rg.authenticate(a, principals))
        hit = rg.authenticate(b, principals)
        self.assertEqual(hit.name, "phone")

    def test_missing_or_empty_file_refused(self):
        with self.assertRaises(ValueError):
            rg.parse_token_file(Path(self.tmp.name) / "nope.txt")
        p = Path(self.tmp.name) / "empty.txt"
        p.write_text("# 只有注释\n\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            rg.parse_token_file(p)


class TestScopesAndRate(_Base):
    def _read_only(self) -> rg.Principal:
        return rg.Principal("ro", rg.hash_token(_tok()), ("read",))

    def test_read_only_principal_cannot_submit(self):
        guard = rg.DispatchGuard(self._read_only(), audit_fn=lambda *a, **k: None)
        with self.assertRaises(rg.ToolCallDenied) as cm:
            guard.check("submit_task", {"task": "写周报"})
        self.assertEqual(cm.exception.code, rg.ERROR_SCOPE_DENIED)
        # read 权限调用放行
        guard.check("get_results", {"limit": 3})
        guard.check("query_task", {"task_id": "x"})

    def test_per_minute_window_and_expiry(self):
        now = [1000.0]
        lim = rg.SlidingWindowLimiter(per_min=2, per_hour=100, clock=lambda: now[0])
        p = rg.Principal("ops", rg.hash_token(_tok()), ("submit", "read"))
        guard = rg.DispatchGuard(p, limiter=lim, audit_fn=lambda *a, **k: None)
        guard.check("submit_task", {"task": "一"})
        guard.check("submit_task", {"task": "二"})
        with self.assertRaises(rg.ToolCallDenied) as cm:
            guard.check("submit_task", {"task": "三"})
        self.assertEqual(cm.exception.code, rg.ERROR_RATE_LIMITED)
        self.assertIn("秒后重试", cm.exception.message)
        now[0] += 61  # 分钟窗口滑出 → 放行(小时窗口未超)
        guard.check("submit_task", {"task": "四"})

    def test_per_hour_window_and_expiry(self):
        now = [2000.0]
        lim = rg.SlidingWindowLimiter(per_min=100, per_hour=3, clock=lambda: now[0])
        p = rg.Principal("ops", rg.hash_token(_tok()), ("submit",))
        guard = rg.DispatchGuard(p, limiter=lim, audit_fn=lambda *a, **k: None)
        for i in range(3):
            guard.check("submit_task", {"task": str(i)})
        with self.assertRaises(rg.ToolCallDenied):
            guard.check("submit_task", {"task": "x"})
        now[0] += 3599  # 还没满一小时 → 仍被拒
        with self.assertRaises(rg.ToolCallDenied):
            guard.check("submit_task", {"task": "x"})
        now[0] += 2  # 滑出小时窗口 → 放行
        guard.check("submit_task", {"task": "y"})

    def test_rate_limit_creates_no_task(self):
        p = rg.Principal("ops", rg.hash_token(_tok()), ("submit", "read"))
        lim = rg.SlidingWindowLimiter(per_min=2, per_hour=100, clock=time.time)
        sent = _run_session(_FakeWS([
            _call(1, "submit_task", {"task": "写周报一"}),
            _call(2, "submit_task", {"task": "写周报二"}),
            _call(3, "submit_task", {"task": "写周报三"}),
        ]), p, limiter=lim)
        err = json.loads(sent[2])
        self.assertEqual(err["error"]["code"], rg.ERROR_RATE_LIMITED)
        self.assertIn("秒后重试", err["error"]["message"])
        # 超限那次没有创建任何任务(前两条是 confirm 状态的正常入队)
        self.assertEqual(len(task_queue._load()["tasks"]), 2)


class TestRemoteSecurityGate(_Base):
    def test_dangerous_words_rejected_not_dispatched(self):
        for text in ("帮我格式化C盘", "重启一下电脑", "给这个账户支付100元",
                     "删除所有临时文件", "把注册表清空", "转账给张三"):
            with self.assertRaises(rg.RemoteGateDenied):
                rg.check_remote_submit(text)
        # 普通任务放行(交给队列 + 确认闸)
        rg.check_remote_submit("写一份周报")

    def test_gate_deny_returns_text_and_creates_no_task(self):
        p = rg.Principal("ops", rg.hash_token(_tok()), ("submit", "read"))
        sent = _run_session(_FakeWS([
            _call(1, "submit_task", {"task": "帮我格式化C盘"}),
        ]), p)
        reply = json.loads(sent[0])
        body = reply["result"]["content"][0]["text"]
        self.assertIn("拒绝", body)
        self.assertIn("未派发", body)
        self.assertNotIn("error", reply)
        self.assertEqual(task_queue._load()["tasks"], [])
        audit = self._audit_text()
        self.assertIn("gate_deny", audit)
        self.assertNotIn("格式化C盘", audit)  # 任务原文绝不入审计


class TestSourceTagging(_Base):
    def test_listen_tasks_tagged_remote_principal(self):
        p = rg.Principal("ops", rg.hash_token(_tok()), ("submit", "read"))
        _run_session(_FakeWS([
            _call(1, "submit_task", {"task": "写一份周报"}),
        ]), p)
        tasks = task_queue._load()["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["source"], "remote:ops")
        self.assertEqual(tasks[0]["status"], "confirm")  # 非白名单 → 确认闸

    def test_tunnel_default_source_unchanged(self):
        text = bridge_core.handle_tool("submit_task", {"task": "写一份周报"})
        self.assertIn("任务编号", text)
        tasks = task_queue._load()["tasks"]
        self.assertEqual(tasks[0]["source"], "xiaozhi")


class TestAudit(_Base):
    def test_audit_fields_without_token_or_task_text(self):
        token = _tok()
        p = rg.Principal("ops", rg.hash_token(token), ("submit", "read"))
        _run_session(_FakeWS([
            _call(1, "submit_task", {"task": "写一份周报"}),
            _call(2, "get_results", {}),
        ]), p)
        text = self._audit_text()
        events = [json.loads(x)["event"] for x in text.strip().splitlines()]
        # connect/disconnect 由 listen_forever 的连接壳负责(需真实监听, 不在本单测);
        # 会话内可测的是 submit/read 两类
        self.assertEqual(events, ["submit", "read"])
        self.assertNotIn(token, text)
        self.assertNotIn("写一份周报", text)
        recs = [json.loads(x) for x in text.strip().splitlines()]
        rec = next(r for r in recs if r["event"] == "submit")
        for field in ("ts", "event", "principal", "scope", "tool", "task_id",
                      "remote", "task_chars", "message"):
            self.assertIn(field, rec)
        self.assertEqual(rec["task_chars"], len("写一份周报"))
        self.assertEqual(rec["task_id"], tasks_id_from(text))
        self.assertEqual(rec["principal"], "ops")

    def test_rotation_at_size(self):
        rg.AUDIT_MAX_BYTES = 150
        for i in range(6):
            rg.audit("submit", principal="p", task_id=str(i),
                     message="x" * 80)
        self.assertTrue(Path(str(rg.AUDIT_FILE) + ".1").exists())
        kept = self._audit_text().strip().splitlines()
        self.assertLessEqual(len(kept), 3)  # 轮转后主文件只剩最近几条

    def test_audit_tail(self):
        for i in range(25):
            rg.audit("connect", principal="p%d" % i)
        tail = rg.audit_tail(20)
        self.assertEqual(len(tail), 20)
        self.assertEqual(tail[-1]["principal"], "p24")


def tasks_id_from(audit_text: str) -> str:
    for line in audit_text.splitlines():
        rec = json.loads(line)
        if rec.get("event") == "submit" and rec.get("task_id"):
            return rec["task_id"]
    return ""


class TestRotateRevoke(_Base):
    def test_rotate_writes_hash_only_and_returns_plaintext_once(self):
        cfg = Path(self.tmp.name) / "config.json"
        cfg.write_text(json.dumps({"mcp_endpoint": "wss://x", "listen_token": _tok()}),
                       encoding="utf-8")
        token = rg.rotate_config_token(cfg, "phone", scopes=("read",))
        self.assertEqual(len(token), 32)
        raw = cfg.read_text(encoding="utf-8")
        self.assertNotIn(token, raw)  # 明文绝不入文件
        self.assertNotIn('"listen_token"', raw)  # 旧明文键退役
        data = json.loads(raw)
        entry = data["listen_tokens"][0]
        self.assertEqual(entry["name"], "phone")
        self.assertEqual(entry["sha256"], rg.hash_token(token))
        self.assertEqual(entry["scopes"], ["read"])
        self.assertNotIn("listen_token", data)  # 旧明文键退役
        self.assertEqual(data["mcp_endpoint"], "wss://x")  # 其它键保留

    def test_rotate_same_name_replaces(self):
        cfg = Path(self.tmp.name) / "config.json"
        t1 = rg.rotate_config_token(cfg, "phone")
        t2 = rg.rotate_config_token(cfg, "phone")
        self.assertNotEqual(t1, t2)
        data = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(data["listen_tokens"]), 1)
        principals = rg.load_principals(data)
        self.assertIsNone(rg.authenticate(t1, principals))
        self.assertIsNotNone(rg.authenticate(t2, principals))

    def test_rotate_validates_scopes_and_name(self):
        cfg = Path(self.tmp.name) / "config.json"
        with self.assertRaises(ValueError):
            rg.rotate_config_token(cfg, "x", scopes=("root",))
        with self.assertRaises(ValueError):
            rg.rotate_config_token(cfg, "  ")

    def test_revoke(self):
        cfg = Path(self.tmp.name) / "config.json"
        rg.rotate_config_token(cfg, "phone")
        rg.rotate_config_token(cfg, "ops")
        self.assertTrue(rg.revoke_config_token(cfg, "phone"))
        self.assertFalse(rg.revoke_config_token(cfg, "phone"))
        data = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual([e["name"] for e in data["listen_tokens"]], ["ops"])
        # 撤销 default(旧明文单令牌) → listen_token 键一并清除
        cfg2 = Path(self.tmp.name) / "c2.json"
        cfg2.write_text(json.dumps({"listen_token": _tok()}), encoding="utf-8")
        self.assertTrue(rg.revoke_config_token(cfg2, "default"))
        self.assertNotIn("listen_token", json.loads(cfg2.read_text(encoding="utf-8")))


class TestStatus(_Base):
    def _cfg_with_principal(self):
        rg.CONFIG_FILE.write_text(json.dumps({
            "listen_tokens": [{"name": "phone", "sha256": rg.hash_token(_tok()),
                               "scopes": ["read"], "created_ts": 1700000000}],
        }), encoding="utf-8")

    def test_fresh_heartbeat_is_listening(self):
        self._cfg_with_principal()
        rg.STATUS_FILE.write_text(json.dumps({
            "listening": True, "host": "0.0.0.0", "port": 8890,
            "active_connections": 2, "heartbeat_ts": time.time(),
        }), encoding="utf-8")
        st = rg.status()
        self.assertTrue(st["listening"])
        self.assertFalse(st["stale"])
        self.assertEqual(st["active_connections"], 2)
        self.assertEqual(st["principals"][0]["name"], "phone")
        self.assertNotIn("sha256", json.dumps(st["principals"]))

    def test_stale_heartbeat_reports_stopped(self):
        self._cfg_with_principal()
        rg.STATUS_FILE.write_text(json.dumps({
            "listening": True, "host": "0.0.0.0", "port": 8890,
            "heartbeat_ts": time.time() - (rg.STATUS_STALE_SECONDS + 60),
        }), encoding="utf-8")
        st = rg.status()
        self.assertFalse(st["listening"])
        self.assertTrue(st["stale"])

    def test_missing_status_file(self):
        self._cfg_with_principal()
        st = rg.status()
        self.assertFalse(st["listening"])
        self.assertFalse(st["stale"])
        self.assertEqual([p["name"] for p in st["principals"]], ["phone"])
        self.assertEqual(st["limits"]["max_connections"], rg.MAX_CONNECTIONS_DEFAULT)

    def test_limits_from_config(self):
        rg.CONFIG_FILE.write_text(json.dumps({
            "listen_max_connections": 9, "listen_rate_per_min": 25,
            "listen_rate_per_hour": "bad",
        }), encoding="utf-8")
        lim = rg.limits_from_config()
        self.assertEqual(lim, {"max_connections": 9, "per_min": 25,
                               "per_hour": rg.RATE_PER_HOUR_DEFAULT})


class TestConnectionCap(_Base):
    def test_cap_and_release(self):
        c = rg.ConnectionCounter(2)
        self.assertTrue(c.acquire("a"))
        self.assertTrue(c.acquire("b"))
        self.assertFalse(c.acquire("c"))
        self.assertEqual(c.active, 2)
        c.release("b")
        self.assertTrue(c.acquire("c"))


class TestPreflight(_Base):
    def test_non_loopback_without_token_refused_with_usage(self):
        msg = rg.preflight("0.0.0.0", usage="USAGE-LINE")
        self.assertIn("拒绝启动", msg)
        self.assertIn("用法: USAGE-LINE", msg)

    def test_short_cli_token_refused_non_loopback_only(self):
        short = "short-token"
        self.assertIn("长度", rg.preflight("0.0.0.0", cli_token=short))
        self.assertIsNone(rg.preflight("127.0.0.1", cli_token=short))  # 环回兼容旧用法

    def test_valid_token_passes(self):
        self.assertIsNone(rg.preflight("0.0.0.0", cli_token=_tok()))
        tf = Path(self.tmp.name) / "tokens.txt"
        tf.write_text(_tok() + "\n", encoding="utf-8")
        self.assertIsNone(rg.preflight("0.0.0.0", token_file=str(tf)))

    def test_unusable_token_file_refused_even_loopback(self):
        msg = rg.preflight("127.0.0.1", token_file=str(Path(self.tmp.name) / "no.txt"))
        self.assertIn("令牌文件", msg)

    def test_short_config_token_refused_even_loopback(self):
        rg.CONFIG_FILE.write_text(json.dumps({"listen_token": "short-token"}),
                                  encoding="utf-8")
        msg = rg.preflight("127.0.0.1")
        self.assertIn("拒绝启动", msg)
        self.assertIn("listen_token", msg)


if __name__ == "__main__":
    unittest.main()
