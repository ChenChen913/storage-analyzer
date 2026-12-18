"""Portable regressions and an opt-in Finder round trip for a single disposable file."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import server
import verify


class FinderTests(unittest.TestCase):
    def test_no_fallback_after_denial_cancel_or_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            item = Path(d) / '样例 文件.txt'
            item.write_bytes(b"keep")
            for result, message in [
                (subprocess.CompletedProcess([], 1, "", "denied (-1743)"), "权限"),
                (subprocess.CompletedProcess([], 1, "", "cancelled (-128)"), "取消"),
                (subprocess.CompletedProcess([], 1, "", "unavailable"), "unavailable"),
                (subprocess.TimeoutExpired("osascript", 120), "超时"),
            ]:
                with self.subTest(message=message), patch.object(
                        server.subprocess, "run", side_effect=[result]) as invoke:
                    with self.assertRaisesRegex(OSError, message):
                        server._trash_macos(str(item))
                    self.assertEqual(invoke.call_args.args[0][-2:], [d, item.name])
                    self.assertEqual(item.read_bytes(), b"keep")

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("SA_REAL_FINDER") == "1",
                         "SA_REAL_FINDER=1 enables a real Finder Trash and restore test")
    def test_finder_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            sample = Path(d).resolve() / ("sa-测试 样例-" + uuid.uuid4().hex + ".txt")
            payload = os.urandom(4096)
            sample.write_bytes(payload)
            before = verify.snapshot([str(sample)])
            with patch.multiple(server, READ_ONLY=False, ROOTS=[d],
                                TRASH_ALLOW={str(sample)}, AUDIT_FILE=os.path.join(d, "audit.jsonl")):
                try:
                    code, response = server.execute_action("trash", [str(sample)])
                    self.assertEqual(code, 200, response)
                    self.assertTrue(response["ok"], response)
                    self.assertFalse(sample.exists())
                    self.assertEqual(verify.compare(before)["actual_released_bytes"], len(payload))
                finally:
                    if not os.path.lexists(sample):
                        # Restore this exact UUID only. Never enumerate or empty the Trash.
                        restore = """
on run argv
    set targetFolder to POSIX file (item 1 of argv) as alias
    set itemName to item 2 of argv
    tell application "Finder" to move item itemName of trash to targetFolder
end run
"""
                        subprocess.run(["/usr/bin/osascript", "-e", restore,
                                        str(sample.parent), sample.name],
                                       check=True, timeout=120, capture_output=True)
                self.assertEqual(sample.read_bytes(), payload)
                self.assertEqual(verify.compare(before)["actual_released_bytes"], 0)
