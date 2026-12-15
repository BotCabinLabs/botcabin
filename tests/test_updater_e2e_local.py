# -*- coding: utf-8 -*-
"""热更新本地端到端: 清单 → 下载 → 校验 → 替换 → 重启脚本(2026-12-14)。

真实公网部署需要站点凭据; 这里用本机 HTTP 服务 + 测试专用 URL 校验放行,
把除"公网 TLS/域名"之外的整条链跑一遍。生产代码的 URL 白名单不被放宽。
"""
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import task_queue  # noqa: E402
import updater  # noqa: E402


def _payload(seed: bytes, size: int = 1100 * 1024) -> bytes:
    body = bytearray(b"MZ" + seed)
    while len(body) < size:
        body.extend(seed)
    return bytes(body[:size])


class _Handler(BaseHTTPRequestHandler):
    payload = b""
    manifest = b""

    def do_GET(self):
        if self.path == "/windows.json":
            body, ctype = self.manifest, "application/json"
        elif self.path == "/new.exe":
            body, ctype = self.payload, "application/octet-stream"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestUpdaterLocalE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.new = _payload(b"NEW")
        self.old = _payload(b"OLD")
        self.sha = hashlib.sha256(self.new).hexdigest()
        _Handler.payload = self.new
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        _Handler.manifest = json.dumps({
            "version": "1.0.0-beta.2",
            "url": self._url("/new.exe"),
            "sha256": self.sha,
            "notes": "test update",
        }, ensure_ascii=False).encode()
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self._orig_validate = updater.validate_download_url

    def tearDown(self):
        updater.validate_download_url = self._orig_validate
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def _url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def test_any_historical_version_jumps_to_latest(self):
        """滚动通道: 任何旧版本都直接看到同一个最新包, 没有逐级升级门槛。"""
        updater.validate_download_url = lambda u: u
        url = self._url("/windows.json")
        for cur in ("0.1.0", "1.0.0-beta.1"):
            info = updater.check(url, current=cur)
            self.assertTrue(info["has_update"], cur)
            self.assertEqual(info["latest"], "1.0.0-beta.2", cur)
            self.assertEqual(info["url"], self._url("/new.exe"), cur)
            self.assertNotIn("min_version", info)
        same = updater.check(url, current="1.0.0-beta.2")
        self.assertFalse(same["has_update"])

    def test_manifest_download_apply_and_relaunch(self):
        # 测试专用: 只放行本机 URL, 生产白名单不修改
        updater.validate_download_url = lambda u: u
        info = updater.check(self._url("/windows.json"),
                             current="1.0.0-beta.1")
        self.assertTrue(info["has_update"])
        self.assertEqual(info["latest"], "1.0.0-beta.2")

        staged = self.dir / "staged.exe"
        updater.download(self._url("/new.exe"), self.sha, staged)
        self.assertEqual(staged.read_bytes(), self.new)

        installed = self.dir / "BotCabin.exe"
        installed.write_bytes(self.old)
        data = self.dir / "BotCabin" / "data"
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", str(installed)), \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}), \
             mock.patch.object(updater, "_launch_detached") as m_launch, \
             mock.patch.object(updater, "_schedule_exit") as m_exit:
            target = updater.apply_update(staged, self.sha)
        self.assertEqual(target, installed)
        self.assertEqual(installed.read_bytes(), self.new)
        old = installed.with_name(installed.name + ".old-%d" % __import__("os").getpid())
        self.assertTrue(old.is_file())
        self.assertEqual(old.read_bytes(), self.old)
        cmds = list(data.glob("update_relaunch_*.cmd"))
        self.assertEqual(len(cmds), 1)
        text = cmds[0].read_text(encoding="mbcs", errors="replace")
        self.assertIn(str(installed), text)
        self.assertIn(str(old), text)
        m_launch.assert_called_once()
        m_exit.assert_called_once()

    def test_copy_failure_rolls_back(self):
        updater.validate_download_url = lambda u: u
        staged = self.dir / "staged.exe"
        staged.write_bytes(self.new)
        installed = self.dir / "BotCabin.exe"
        installed.write_bytes(self.old)
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", str(installed)), \
             mock.patch("shutil.copyfile", side_effect=OSError("disk full")):
            with self.assertRaises(updater.UpdateError):
                updater.apply_update(staged, self.sha)
        self.assertEqual(installed.read_bytes(), self.old)


if __name__ == "__main__":
    unittest.main()
