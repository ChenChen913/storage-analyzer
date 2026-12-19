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
sys.path.insert(0, str(ROOT))
import mac_inventory
import scan
import storage_analyzer as cli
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


class MacInventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "样例 Volume"
        self.root.mkdir()
        self.folder = self.root / "目录"
        self.folder.mkdir()
        self.file = self.folder / "sample,1.bin"
        self.file.write_bytes(b"abc")
        (self.root / "large.dat").write_bytes(b"x" * 11)

    def draft(self, **options):
        groups, coverage, inspection = mac_inventory.collect([self.root], {}, **options)
        raw = {"groups": groups, "coverage": coverage, "inspection": inspection,
               "scan_finished_at": "2026-12-18 10:00:00"}
        return cli.draft(raw, self.tmp, [])[0]

    def test_thresholds_limit_display_only_and_csv_is_optional(self):
        target = self.tmp / "inventory.csv"
        data = self.draft(inventory_out=target, top=1)
        self.assertEqual(data["inspection"]["types"]["total_bytes"], 14)
        self.assertTrue(data["coverage"]["roots"][0]["truncated"])
        self.assertEqual([r["kind"] for r in data["yellow"]], ["file"])
        self.assertEqual(dict(cli.inventory.iter_rows(target))[str(self.file)], 3)
        with self.assertRaises(FileExistsError):
            self.draft(inventory_out=target)
        with self.assertRaises(ValueError):
            self.draft(inventory_out=self.root / "loop.csv")
        with self.assertRaises(ValueError):
            self.draft(top=0)
        self.assertEqual(self.draft(minimum=100)["yellow"], [])
        self.assertEqual(self.draft(minimum=100)["coverage"]["files_scanned"], 2)

    @unittest.skipIf(os.name == "nt", "Windows filenames exclude quotes and newlines")
    def test_csv_preserves_quotes_and_line_breaks(self):
        special = self.root / '合并,"样例"\r\n下一行.txt'
        special.write_bytes(b"data")
        target = self.tmp / "records.csv"
        data = self.draft(inventory_out=target)
        stats = {}
        rows = dict(cli.inventory.iter_rows_counted(target, stats))
        self.assertEqual(stats["malformed"], 0)
        self.assertEqual(len(rows), data["coverage"]["files_scanned"])
        self.assertEqual(rows[str(special)], 4)
        self.assertEqual(rows, dict(cli.inventory.iter_rows(target)))

    def test_volume_grouping_and_nested_roots(self):
        other = self.tmp / "外接盘"
        other.mkdir()
        (other / "image.jpg").write_bytes(b"ok")
        groups, coverage, _ = mac_inventory.collect(
            [other, self.root, other], {"volumes": [{"mount": str(other)}]})
        self.assertEqual(len(groups), 2)
        self.assertEqual(coverage["files_scanned"], 3)
        self.assertEqual(len(coverage["drives_detail"]), 2)
        with self.assertRaises(ValueError):
            mac_inventory.collect([self.root, self.folder], {})
        with self.assertRaises(ValueError):
            mac_inventory.collect([self.file], {})

    def test_overlapping_roots_and_export_through_case_alias(self):
        alias = self.root.with_name(self.root.name.swapcase())
        if not alias.exists() or not alias.samefile(self.root):
            self.skipTest("case-sensitive test volume")
        for roots in ([self.root, alias / self.folder.name], [alias / self.folder.name, self.root]):
            with self.assertRaises(ValueError):
                mac_inventory.collect(roots, {})
        with self.assertRaises(ValueError):
            self.draft(inventory_out=alias / "loop.csv")
        self.assertFalse((self.root / "loop.csv").exists())
        _, coverage, _ = mac_inventory.collect([alias, self.root], {})
        self.assertEqual(coverage["files_scanned"], 2)

    def test_history_compares_same_roots_and_common_items_only(self):
        first = self.draft()
        self.file.write_bytes(b"abcde")
        (self.root / "large.dat").unlink()
        second = self.draft()
        first["coverage"]["measured_us"] = 1
        self.assertFalse(cli.history_comparison(second, first, {})["comparable"])
        proof = dict(host="local", volumes={"/": "fixture"})
        changed = self.draft(top=2)
        proofs = {r["scan_id"]: proof for r in (first, second, changed)}
        comp = cli.history_comparison(second, first, {}, proofs)
        self.assertTrue(comp["comparable"])
        self.assertEqual([r["delta_bytes"] for r in comp["rows"]], [2])
        self.assertFalse(cli.history_comparison(changed, first, {}, proofs)["comparable"])
        second["coverage"]["roots"][0]["inode"] = "changed"
        self.assertFalse(cli.history_comparison(second, first, {}, proofs)["comparable"])

    def test_failure_excludes_subtree_and_blocks_comparison(self):
        first = self.draft()
        real = os.scandir

        def restricted(path):
            if path == str(self.folder):
                raise PermissionError("denied")
            return real(path)

        with patch.object(os, "scandir", side_effect=restricted):
            second = self.draft()
        self.assertEqual(second["coverage"]["denied_dirs"], 1)
        self.assertEqual([r["name"] for r in second["yellow"]], ["large.dat"])
        self.assertFalse(cli.history_comparison(second, first, {})["comparable"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS allocated blocks")
    def test_small_tree_matches_native_du_and_skips_links(self):
        (self.folder / "link").symlink_to(self.file)
        os.link(self.file, self.folder / "hard")
        with (self.folder / "sparse").open("wb") as f:
            f.truncate(2**28)
        expected = int(subprocess.check_output(["du", "-sk", self.folder]).split()[0])
        self.assertEqual(scan._small_tree_kb(str(self.folder)), expected)
        self.assertIsNone(scan._small_tree_kb(str(self.folder), limit=1))
        result = self.draft()
        self.assertEqual(result["coverage"]["roots"][0]["links_skipped"], 1)
        self.assertEqual(result["inspection"]["types"]["total_bytes"], 2**28 + 17)

    @unittest.skipUnless(sys.platform == "darwin", "macOS command line")
    def test_local_scan_cli_and_rebuild(self):
        out = self.tmp / "report"
        subprocess.run([sys.executable, str(ROOT / "storage_analyzer.py"), "analyze",
                        "--roots", str(self.root), "--out-dir", str(out)],
                       capture_output=True, check=True)
        data = cli.read_analysis(out / "report.html")
        self.assertEqual(data["ledger"]["candidate_total"]["value"], 14)
        self.assertEqual(data["ledger"]["coverage"]["status"], "partial")
        self.assertEqual(data["inspection"]["types"]["total_files"], 2)
