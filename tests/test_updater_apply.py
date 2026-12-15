# -*- coding: utf-8 -*-
"""Updater Phase 2 contract (2026-12-14): 下载/校验/替换的安全性质。

全离线: HTTP 层用假 handler(保留真实 _NoRedirect 重定向拒绝),
替换逻辑只跑在临时目录里的假 EXE 上, 不碰真实安装与用户数据。
"""
import email.message
import hashlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import warnings
import urllib.request
import urllib.response
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import updater  # noqa: E402

GOOD_URL = "https://botcabin.si/update/x.exe"
PUBLIC_GAI = [(2, 1, 6, "", ("93.184.216.34", 443))]  # 公网样例 IP(非内网)
_real_copyfile = shutil.copyfile


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeTransport(urllib.request.BaseHandler):
    """最优先的 https_open 假传输层(handler_order=50 早于默认/代理 handler)。"""

    handler_order = 50

    def __init__(self, payload=b"", headers=None, code=200):
        self.payload = payload
        self.headers = headers or {}
        self.code = code
        self.last_req = None

    def https_open(self, req):
        self.last_req = req
        headers = dict(self.headers)
        if self.code in (301, 302, 307) and not any(
                k.lower() == "location" for k in headers):
            headers["Location"] = "https://cdn.evil.example/x.exe"
        # 真实响应头是大小写不敏感的 email.Message(http_error_302 里
        # `"location" in headers` 依赖这一点), 假传输层必须同构
        msg = email.message.Message()
        for k, v in headers.items():
            msg[k] = str(v)
        resp = urllib.response.addinfourl(
            io.BytesIO(self.payload), msg, req.full_url, code=self.code)
        resp.msg = "Found" if self.code in (301, 302, 307) else "OK"
        return resp


def fake_opener(*handlers):
    """真实 _NoRedirect + 假传输层: 重定向拒绝走的是生产代码路径。"""
    return urllib.request.build_opener(updater._NoRedirect, *handlers)


class TestValidateDownloadUrl(unittest.TestCase):
    def test_http_scheme_rejected(self):
        with self.assertRaises(updater.UpdateError):
            updater.validate_download_url("http://botcabin.si/update/x.exe")

    def test_host_outside_whitelist_rejected(self):
        with self.assertRaises(updater.UpdateError):
            updater.validate_download_url("https://evil.example.com/x.exe")

    def test_private_resolved_ip_rejected(self):
        for ip in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.0.9"):
            gai = [(2, 1, 6, "", (ip, 443))]
            with mock.patch.object(updater.socket, "getaddrinfo",
                                   lambda *a, _g=gai, **k: list(_g)):
                with self.assertRaises(updater.UpdateError):
                    updater.validate_download_url(GOOD_URL)

    def test_redirect_raises_update_error(self):
        # 302 响应进真实错误链 → 生产 NoRedirect.redirect_request 抛 UpdateError
        with warnings.catch_warnings():
            # stdlib http_error_302 在 redirect_request 抛异常时不关 fp → 假响应
            # 对象留给 GC(ResourceWarning), 与生产无关, 这里只压掉噪声
            warnings.simplefilter("ignore", ResourceWarning)
            with mock.patch.object(updater, "_reject_redirect",
                                   lambda: fake_opener(FakeTransport(code=302))):
                with mock.patch.object(updater.socket, "getaddrinfo",
                                       lambda *a, **k: list(PUBLIC_GAI)):
                    with self.assertRaises(updater.UpdateError) as ctx:
                        updater.download(GOOD_URL, sha256(b"x"),
                                         Path(tempfile.gettempdir()) / "x.part")
        self.assertIn("重定向", str(ctx.exception))


class TestDownload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / "BotCabin-9.9.9.exe"

    def tearDown(self):
        self.tmp.cleanup()

    def _dl(self, payload, want_sha, **kw):
        opener = lambda: fake_opener(FakeTransport(
            payload=payload,
            headers={"Content-Length": str(len(payload))}))
        with mock.patch.object(updater, "_reject_redirect", opener), \
             mock.patch.object(updater.socket, "getaddrinfo",
                               lambda *a, **k: list(PUBLIC_GAI)):
            kw.setdefault("max_bytes", 200 * 1024 * 1024)
            return updater.download(GOOD_URL, want_sha, self.dest, **kw)

    def test_success_writes_dest_and_removes_part(self):
        payload = b"MZ" + bytes(range(256)) * 8
        progress = []
        out = self._dl(payload, sha256(payload),
                       progress_cb=lambda r, t: progress.append((r, t)))
        self.assertEqual(out, self.dest)
        self.assertTrue(self.dest.exists())
        self.assertEqual(self.dest.read_bytes(), payload)
        self.assertFalse(Path(str(self.dest) + ".part").exists())
        self.assertEqual(progress[-1], (len(payload), len(payload)))

    def test_hash_mismatch_deletes_part_and_never_creates_dest(self):
        payload = b"MZpayload"
        with self.assertRaises(updater.UpdateError):
            self._dl(payload, "0" * 64)
        self.assertFalse(self.dest.exists())
        self.assertFalse(Path(str(self.dest) + ".part").exists())

    def test_hash_match_is_case_insensitive(self):
        payload = b"MZabc"
        out = self._dl(payload, sha256(payload).upper())
        self.assertTrue(out.exists())

    def test_oversize_aborts_and_cleans_part(self):
        payload = b"x" * 500
        with self.assertRaises(updater.UpdateError) as ctx:
            self._dl(payload, sha256(payload), max_bytes=100)
        self.assertIn("上限", str(ctx.exception))
        self.assertFalse(self.dest.exists())
        self.assertFalse(Path(str(self.dest) + ".part").exists())

    def test_empty_body_refused(self):
        with self.assertRaises(updater.UpdateError):
            self._dl(b"", sha256(b""))

    def test_short_sha_refused_before_any_fetch(self):
        with mock.patch.object(updater.socket, "getaddrinfo",
                               lambda *a, **k: list(PUBLIC_GAI)), \
             mock.patch.object(updater, "_reject_redirect") as m:
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.download(GOOD_URL, "abc123", self.dest)
            m.assert_not_called()  # sha 校验在打开连接之前
        self.assertIn("sha256", str(ctx.exception))


class TestPlanApply(unittest.TestCase):
    def test_non_frozen_refused(self):
        staged = Path(tempfile.gettempdir()) / "whatever.exe"
        with mock.patch.object(sys, "frozen", False, create=True):
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.plan_apply(staged)
        self.assertIn("单文件版", str(ctx.exception))

    def test_staged_must_be_mz_and_over_1mb(self):
        with tempfile.TemporaryDirectory() as d:
            small = Path(d) / "small.exe"
            small.write_bytes(b"MZtiny")
            nomz = Path(d) / "nomz.exe"
            nomz.write_bytes(b"PK" + b"a" * (1024 * 1024 + 1))
            with mock.patch.object(sys, "frozen", True, create=True), \
                 mock.patch.object(sys, "executable", "C:/x/BotCabin.exe"):
                with self.assertRaises(updater.UpdateError):
                    updater.plan_apply(small)
                with self.assertRaises(updater.UpdateError):
                    updater.plan_apply(nomz)


class TestApplyUpdate(unittest.TestCase):
    """替换只跑在临时目录; 重启编排与退出定时器全部 patch 掉。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        exe = Path(self.tmp.name) / "BotCabin.exe"
        exe.write_bytes(b"MZold-running-image")
        self.exe = exe
        self.staged_payload = b"MZ" + b"B" * (1024 * 1024 + 128)
        self.staged = Path(self.tmp.name) / "staged.exe"
        self.staged.write_bytes(self.staged_payload)

    def tearDown(self):
        self.tmp.cleanup()

    def _frozen(self):
        return (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "executable", str(self.exe)),
            mock.patch.object(updater, "_write_relaunch_cmd",
                              lambda e, o: Path(self.tmp.name) / "rel.cmd"),
            mock.patch.object(updater, "_launch_detached"),
            mock.patch.object(updater, "_schedule_exit"))

    def test_replace_old_renamed_new_in_place(self):
        p = self._frozen()
        with p[0], p[1], p[2], p[3] as mlaunch, p[4] as mexit:
            target = updater.apply_update(self.staged,
                                          sha256(self.staged_payload))
        self.assertEqual(target, self.exe)
        self.assertEqual(self.exe.read_bytes(), self.staged_payload)
        old = self.exe.with_name(self.exe.name + ".old-%d" % os.getpid())
        self.assertTrue(old.exists())
        self.assertEqual(old.read_bytes(), b"MZold-running-image")
        mlaunch.assert_called_once()
        mexit.assert_called_once()

    def test_rollback_when_copy_fails(self):
        p = self._frozen()
        with p[0], p[1], p[2], p[3], p[4]:
            with mock.patch.object(updater.shutil, "copyfile",
                                   side_effect=OSError("disk full")):
                with self.assertRaises(updater.UpdateError) as ctx:
                    updater.apply_update(self.staged,
                                         sha256(self.staged_payload))
        self.assertIn("回滚", str(ctx.exception))
        self.assertEqual(self.exe.read_bytes(), b"MZold-running-image")
        old = self.exe.with_name(self.exe.name + ".old-%d" % os.getpid())
        self.assertFalse(old.exists())  # 改回原位, 无残留

    def test_toctou_guard_catches_tampered_staged_file(self):
        # 场景: 下载时算好的 sha 还在, 但 staged 在安装前被改动(同大小)
        # → plan_apply 预检通过, SHA256 复验必须拦住
        p = self._frozen()
        good = sha256(self.staged_payload)
        self.staged.write_bytes(b"MZ" + b"T" * (1024 * 1024 + 128))
        with p[0], p[1], p[2], p[3], p[4]:
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.apply_update(self.staged, good)
        self.assertIn("校验失败", str(ctx.exception))
        self.assertEqual(self.exe.read_bytes(), b"MZold-running-image")

    def test_non_frozen_apply_refused(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(self.staged, sha256(self.staged_payload))

    def test_cleanup_old_only_in_frozen(self):
        stale = self.exe.with_name(self.exe.name + ".old-999")
        stale.write_bytes(b"junk")
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertEqual(updater.cleanup_old(), 0)
        self.assertTrue(stale.exists())
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", str(self.exe)):
            self.assertEqual(updater.cleanup_old(), 1)
        self.assertFalse(stale.exists())


class TestRelaunchCmd(unittest.TestCase):
    def test_cmd_content_waits_starts_cleans_selfdeletes(self):
        import task_queue
        with tempfile.TemporaryDirectory() as d:
            data_dir = Path(d) / "data"
            with mock.patch.object(task_queue, "DATA_DIR", data_dir):
                exe = Path(d) / "BotCabin.exe"
                old = exe.with_name("BotCabin.exe.old-42")
                cmd = updater._write_relaunch_cmd(exe, old)
                text = cmd.read_text(encoding="utf-8")
        self.assertIn("ping -n 9", text)            # 等 ~8s, 给旧壳释放单实例锁留时间
        self.assertIn('start "" "%s"' % exe, text)  # 拉起新 EXE
        self.assertIn('del "%s"' % old, text)       # 清 .old
        self.assertIn("%~f0", text)                 # 自删
        self.assertIn('"%s"' % old, text)


class TestSignature(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.exe = Path(self.tmp.name) / "BotCabin.exe"
        self.exe.write_bytes(b"MZ")

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_thumbprint_means_not_checked(self):
        self.assertEqual(updater.verify_signature(self.exe),
                         {"checked": False})

    def _run_json(self, js):
        class R:
            stdout = js.encode("utf-8")
        return mock.patch.object(updater.subprocess, "run",
                                 lambda *a, **k: R())

    def test_valid_and_matching_thumbprint(self):
        js = ('{"Status": "Valid", "SignerCertificate": '
              '{"Thumbprint": "ABCD1234EFFF"}}')
        with self._run_json(js):
            r = updater.verify_signature(self.exe, "abcd1234efff")
        self.assertTrue(r["checked"])

    def test_valid_but_thumbprint_mismatch(self):
        js = '{"Status": "Valid", "SignerCertificate": {"Thumbprint": "DEADBEEF"}}'
        with self._run_json(js):
            with self.assertRaises(updater.UpdateError):
                updater.verify_signature(self.exe, "ABCD1234EFFF")

    def test_not_signed_rejected(self):
        js = '{"Status": "NotSigned", "SignerCertificate": null}'
        with self._run_json(js):
            with self.assertRaises(updater.UpdateError):
                updater.verify_signature(self.exe, "ABCD1234EFFF")


class TestCheckSignerPassthrough(unittest.TestCase):
    def test_manifest_signer_field_is_passed_through(self):
        manifest = ('{"version": "9.9.9", "url": "%s", "sha256": "%s", '
                    '"notes": "n", "min_version": "1.0.0", '
                    '"signer": "ABCD1234"}'
                    % (GOOD_URL, "a" * 64)).encode("utf-8")
        opener = lambda: fake_opener(FakeTransport(payload=manifest))
        with mock.patch.object(updater, "_reject_redirect", opener), \
             mock.patch.object(updater.socket, "getaddrinfo",
                               lambda *a, **k: list(PUBLIC_GAI)):
            r = updater.check()
        self.assertEqual(r["signer"], "ABCD1234")
        self.assertTrue(r["has_update"])

    def test_missing_manifest_is_not_an_error(self):
        # 官方站点还没发布清单(首发前就是 404): 更新通道未开放, 不是故障
        import urllib.error

        def opener_404():
            class _O:
                def open(self, *a, **k):
                    raise urllib.error.HTTPError(GOOD_URL, 404, "Not Found",
                                                 {}, None)
            return _O()
        with mock.patch.object(updater, "_reject_redirect", opener_404), \
             mock.patch.object(updater.socket, "getaddrinfo",
                               lambda *a, **k: list(PUBLIC_GAI)):
            r = updater.check()
        self.assertFalse(r["has_update"])
        self.assertEqual(r["manifest"], "missing")
        self.assertIn("尚未开放", r["message"])


class TestJobStateMachine(unittest.TestCase):
    """start_download/status/install 的状态机(下载用假实现, 不碰网络)。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.updates_dir = Path(self.tmp.name) / "data" / "updates"
        import task_queue
        self._old_data_dir = task_queue.DATA_DIR
        task_queue.DATA_DIR = Path(self.tmp.name) / "data"
        self._vd = mock.patch.object(updater, "validate_download_url",
                                     lambda u: u)
        self._vd.start()
        updater.reset_state()

    def tearDown(self):
        self._vd.stop()
        import task_queue
        task_queue.DATA_DIR = self._old_data_dir
        updater.reset_state()
        self.tmp.cleanup()

    def _info(self, sha=None):
        return {"latest": "9.9.9", "current": "1.0.0",
                "url": GOOD_URL, "sha256": sha or ("a" * 64)}

    def _wait(self, want, timeout=5.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = updater.status()
            if last["state"] == want:
                return last
            time.sleep(0.02)
        raise AssertionError("状态未到 %s: %r" % (want, last))

    def test_download_reaches_ready_and_stages_file(self):
        def fake_download(url, sha, dest, max_bytes=None, timeout=None,
                          progress_cb=None):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"MZfake-staged")
            progress_cb(13, 13)
            return dest
        with mock.patch.object(updater, "download", fake_download):
            st = updater.start_download(self._info())
            self.assertEqual(st["state"], "downloading")
            st = self._wait("ready")
        staged = Path(st["staged"])
        self.assertEqual(staged.name, "BotCabin-9.9.9.exe")
        self.assertTrue(staged.exists())
        self.assertEqual(staged.parent, self.updates_dir)
        self.assertEqual(st["latest"], "9.9.9")
        self.assertEqual(st["current"], "1.0.0")

    def test_download_failure_marks_failed(self):
        def bad_download(url, sha, dest, **kw):
            raise updater.UpdateError("下载失败: 模拟断网")
        with mock.patch.object(updater, "download", bad_download):
            updater.start_download(self._info())
            st = self._wait("failed")
        self.assertIn("断网", st["message"])

    def test_second_start_while_running_returns_status(self):
        release = threading.Event()
        started = threading.Event()

        def slow_download(url, sha, dest, max_bytes=None, timeout=None,
                          progress_cb=None):
            started.set()
            release.wait(5)
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"MZslow")
            return dest
        with mock.patch.object(updater, "download", slow_download):
            updater.start_download(self._info())
            self.assertTrue(started.wait(5))
            again = updater.start_download(self._info())  # 进行中再点一次
            self.assertEqual(again["state"], "downloading")
            release.set()
            self._wait("ready")

    def test_install_refuses_when_not_ready(self):
        with self.assertRaises(updater.UpdateError) as ctx:
            updater.install()
        self.assertIn("没有可安装", str(ctx.exception))

    def test_install_through_state_machine_replaces_exe(self):
        payload = b"MZ" + b"C" * (1024 * 1024 + 4)

        def fake_download(url, sha, dest, max_bytes=None, timeout=None,
                          progress_cb=None):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
            return dest
        with mock.patch.object(updater, "download", fake_download):
            updater.start_download(self._info(sha=sha256(payload)))
            self._wait("ready")
        exe = Path(self.tmp.name) / "app" / "BotCabin.exe"
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"MZold")
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", str(exe)), \
             mock.patch.object(updater, "_write_relaunch_cmd",
                               lambda e, o: Path(self.tmp.name) / "rel.cmd"), \
             mock.patch.object(updater, "_launch_detached"), \
             mock.patch.object(updater, "_schedule_exit"):
            st = updater.install()
        self.assertEqual(st["state"], "applying")
        self.assertEqual(exe.read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
