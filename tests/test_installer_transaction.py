# -*- coding: utf-8 -*-
"""Installer transaction contract: swap, commit, rollback, config/data safety."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import install_setup as inst  # noqa: E402
import uninstall  # noqa: E402
import verify_install  # noqa: E402


class TestInstallTransaction(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.src = base / "src"
        self.target = base / "botcabin"
        (self.src / "scripts").mkdir(parents=True)
        (self.src / "assets").mkdir(parents=True)
        (self.src / "console" / "dist").mkdir(parents=True)
        (self.src / "scripts" / "new.py").write_text("new", encoding="utf-8")
        (self.src / "assets" / "new.txt").write_text("new", encoding="utf-8")
        (self.src / "console" / "dist" / "index.html").write_text("new", encoding="utf-8")
        (self.src / "README.md").write_text("new readme", encoding="utf-8")
        (self.src / "config.template.json").write_text("{}", encoding="utf-8")

        (self.target / "scripts").mkdir(parents=True)
        (self.target / "assets").mkdir(parents=True)
        (self.target / "console" / "dist").mkdir(parents=True)
        (self.target / "scripts" / "old.py").write_text("old", encoding="utf-8")
        (self.target / "assets" / "old.txt").write_text("old", encoding="utf-8")
        (self.target / "console" / "dist" / "old.html").write_text("old", encoding="utf-8")
        (self.target / "README.md").write_text("old readme", encoding="utf-8")
        (self.target / "config.json").write_text('{"keep": true}', encoding="utf-8")
        (self.target / "data").mkdir()
        (self.target / "data" / "keep.txt").write_text("keep", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _tx(self):
        return inst.InstallTransaction(self.src, self.target, stamp="test")

    def test_commit_swaps_and_keeps_config_data(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        tx.commit()
        self.assertEqual((self.target / "scripts" / "new.py").read_text(encoding="utf-8"), "new")
        self.assertFalse((self.target / "scripts" / "old.py").exists())
        self.assertTrue((tx.backup / "scripts" / "old.py").exists())
        self.assertEqual((self.target / "config.json").read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual((self.target / "data" / "keep.txt").read_text(encoding="utf-8"), "keep")
        journal = json.loads((tx.backup / "install-transaction.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["status"], "committed")
        self.assertIn("scripts", journal["backup_items"])

    def test_rollback_restores_old_tree(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        tx.rollback()
        self.assertEqual((self.target / "scripts" / "old.py").read_text(encoding="utf-8"), "old")
        self.assertFalse((self.target / "scripts" / "new.py").exists())
        self.assertEqual((self.target / "config.json").read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual((self.target / "data" / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_restore_backup_after_commit(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        tx.commit()
        self.assertTrue(inst.restore_backup(self.target, tx.backup))
        self.assertEqual((self.target / "scripts" / "old.py").read_text(encoding="utf-8"), "old")
        self.assertFalse((self.target / "scripts" / "new.py").exists())
        self.assertEqual((self.target / "config.json").read_text(encoding="utf-8"), '{"keep": true}')

    def test_no_launch_selfcheck_accepts_missing_service(self):
        with patch.object(verify_install, "_http_status",
                          return_value=(None, {"err": "down"})):
            checks = verify_install.run_checks(
                Path(self.tmp.name), allow_no_service=True)
        service = [c for c in checks if c["name"] == "控制台服务"][0]
        self.assertEqual(service["level"], "WARN")

    def test_normal_selfcheck_fails_when_service_missing(self):
        with patch.object(verify_install, "_http_status",
                          return_value=(None, {"err": "down"})):
            checks = verify_install.run_checks(Path(self.tmp.name))
        service = [c for c in checks if c["name"] == "控制台服务"][0]
        self.assertEqual(service["level"], "FAIL")

    def test_rollback_new_install_prunes_empty_console(self):
        target = Path(self.tmp.name) / "fresh"
        tx = inst.InstallTransaction(self.src, target, stamp="fresh")
        tx.prepare()
        tx.swap()
        tx.rollback()
        self.assertFalse((target / "console").exists())
        self.assertFalse((target / "scripts").exists())
        self.assertFalse((target / "assets").exists())

    def test_swap_failure_does_not_delete_untouched_old_tree(self):
        tx = self._tx()
        tx.prepare()
        real_replace = os.replace
        state = {"raised": False}

        def flaky(src, dst):
            if (not state["raised"] and str(src).endswith("scripts")
                    and ".backup-" in str(dst)):
                state["raised"] = True
                raise PermissionError("locked")
            return real_replace(src, dst)

        with patch.object(inst.os, "replace", side_effect=flaky):
            with self.assertRaises(PermissionError):
                tx.swap()
        self.assertTrue((self.target / "scripts" / "old.py").exists())
        self.assertFalse((self.target / "scripts" / "new.py").exists())
        self.assertEqual((self.target / "config.json").read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual((self.target / "data" / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_rollback_failure_keeps_backup_and_marks_failed(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        with patch.object(inst, "_stop_target_processes", lambda _target: None), \
                patch.object(inst.os, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(RuntimeError):
                tx.rollback()
        self.assertEqual(tx.status, "rollback_failed")
        self.assertTrue((tx.backup / "scripts" / "old.py").exists())

    def test_restore_backup_failure_returns_false(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        tx.commit()
        with patch.object(inst, "_stop_target_processes", lambda _target: None), \
                patch.object(inst.os, "replace", side_effect=PermissionError("locked")):
            self.assertFalse(inst.restore_backup(self.target, tx.backup))
        journal = json.loads((tx.backup / "install-transaction.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["status"], "rollback_failed")

    def test_recover_interrupted_swap_restores_old_tree(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        self.assertTrue((self.target / "scripts" / "new.py").exists())
        self.assertTrue(inst.recover_interrupted(self.target))
        self.assertEqual((self.target / "scripts" / "old.py").read_text(encoding="utf-8"), "old")
        self.assertFalse((self.target / "scripts" / "new.py").exists())
        self.assertEqual((self.target / "config.json").read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual((self.target / "data" / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_recover_interrupted_does_not_restore_committed(self):
        tx = self._tx()
        tx.prepare()
        tx.swap()
        tx.commit()
        self.assertTrue(inst.recover_interrupted(self.target))
        self.assertEqual((self.target / "scripts" / "new.py").read_text(encoding="utf-8"), "new")
        self.assertFalse((self.target / "scripts" / "old.py").exists())

    def test_exe_uninstall_preserves_config_and_data(self):
        target = Path(self.tmp.name) / "app"
        target.mkdir()
        (target / "config.json").write_text('{"keep": true}', encoding="utf-8")
        (target / "data").mkdir()
        (target / "data" / "keep.txt").write_text("keep", encoding="utf-8")
        backup = Path(self.tmp.name) / "backup"
        old_target = uninstall.TARGET
        uninstall.TARGET = target
        try:
            self.assertTrue(uninstall._preserve_data(backup))
        finally:
            uninstall.TARGET = old_target
        self.assertEqual((backup / "config.json").read_text(encoding="utf-8"), '{"keep": true}')
        self.assertEqual((backup / "data" / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_refuses_source_equal_target(self):
        tx = inst.InstallTransaction(self.target, self.target, stamp="same")
        with self.assertRaises(RuntimeError):
            tx.prepare()


if __name__ == "__main__":
    unittest.main()
