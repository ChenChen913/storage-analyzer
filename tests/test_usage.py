import copy
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_analyzer as cli
import mac_inventory
import usage
import inventory
import inspector
import diagnostics


class UsageTests(unittest.TestCase):
    def setUp(self):
        ctx = tempfile.TemporaryDirectory()
        self.addCleanup(ctx.cleanup)
        self.tmp = Path(ctx.name)

    def draft(self, rows):
        file = self.tmp / "x.csv"
        file.write_text("".join(f'"{path}",{n}\n' for path, n in rows), encoding="utf8")
        return cli.draft(
            dict(file_inventory=dict(csv=[dict(path=file.name)]), coverage=dict(complete=True)),
            self.tmp,
            [],
            deep=True,
        )[0]

    def test_size_states_duplicates_and_conflicts(self):
        data = self.draft([("X:\\dir\\" + str(i), n) for i, n in enumerate((0, -1, 2**63))])
        self.assertEqual(
            [r[2] for r in inventory.iter_measurements(self.tmp / "x.csv")],
            ["known", "invalid_size", "invalid_size"],
        )
        self.assertFalse(data["coverage"]["complete"])
        (s,) = data["diagnostics"]["scopes"]
        self.assertEqual((s["files"], s["unknown_size_files"], s["observed_bytes"]), (1, 2, 0))
        self.assertFalse(s["aggregation_complete"])
        self.assertTrue(data["diagnostics"]["apps"][0]["parts"][0]["known_subtotal"])
        data = self.draft([(r"X:\dir\a", 3), (r"X:\dir\a", 3), (r"X:\dir\A", 5)])
        self.assertEqual(data["coverage"]["duplicates"], 2)
        self.assertFalse(data["coverage"]["complete"])
        self.assertEqual(data["diagnostics"]["scopes"][0]["observed_bytes"], 3)

    def test_profile_totals_protection_and_volume(self):
        root = r"C:\Users\Demo\AppData\Roaming\Doubao"
        rows = [(root + rf"\Profile {i}\GPUCache\x", 8 * 2**20) for i in range(100)]
        rows += [
            (root + r"\IndexedDB\Cache\x", 4),
            (root + r"\Service Worker\Database\CURRENT", 5),
            (root + r"\Profile 0\GPUCache\Cookies", 6),
            (root + r"\Profile 0\GPUCache\data.db-wal", 7),
            (root.replace("C:", "D:") + r"\GPUCache\x", 5 * 2**30),
        ]
        data = self.draft(rows)
        diag = data["diagnostics"]
        diagnostics.check(data)
        self.assertEqual(len(diag["apps"]), 2)
        c = min(diag["apps"], key=lambda a: a["bytes"])
        self.assertEqual(sum(p["bytes"] for p in c["parts"] if p["route"] == "review"), 800 * 2**20)
        self.assertEqual(sum(p["bytes"] for p in c["parts"] if p["route"] == "protect"), 22)
        self.assertEqual(data["inspection"]["apps"]["apps"][0]["categories"]["database"]["bytes"], 16)
        caches = data["inspection"]["caches"]["dirs"]
        self.assertFalse(any("IndexedDB" in d["path"] for d in caches))

    def test_risk_checks_protection_before_cache_name(self):
        root = r"C:\Users\Demo\AppData\Roaming\Doubao"
        self.draft([(root + r"\IndexedDB\GPUCache\x", 5), (root + r"\GPUCache\y", 1)])
        result = inspector.cmd_risk([str(self.tmp / "x.csv")], inspector.Budget(), root)
        rows = {row["path"]: row for row in result["children"]}
        self.assertEqual(rows[root + r"\IndexedDB\GPUCache"]["risk"], "high")
        self.assertEqual(rows[root + r"\GPUCache"]["category"], "cache")

    def test_mac_stream_includes_unranked_and_reports_hardlinks(self):
        root = self.tmp / "volume"
        root.mkdir()
        file = root / "first"
        file.write_bytes(b"123")
        try:
            os.link(file, root / "second")
        except OSError:
            self.skipTest("hard links unavailable")
        observer = usage.UsageAccumulator()
        groups, cov, summary = mac_inventory.collect([root], {}, top=1, observer=observer)
        (s,) = observer.finish("test", cov)["scopes"]
        self.assertTrue(s["truncated"])
        self.assertEqual((s["duplicate_link_bytes"], s["files"], s["observed_bytes"]), (3, 2, 6))

    def test_bad_graph_degrades_with_ledger_intact(self):
        data = self.draft([(r"X:\dir\one", 7)])
        ledger = cli.report_model.normalize(copy.deepcopy(data))[0]["ledger"]
        for field, value in [
            ("version", 2),
            ("scan_id", "foreign"),
            ("ai", [dict(part_ref="missing")]),
            ("apps", []),
            ("scopes", []),
        ]:
            broken = copy.deepcopy(data)
            broken["diagnostics"][field] = value
            out, warnings = cli.report_model.normalize(broken)
            self.assertNotIn("diagnostics", out)
            self.assertTrue(warnings)
            self.assertEqual(out["ledger"]["candidate_total"]["value"], ledger["candidate_total"]["value"])
        large = self.draft([(r"X:\dir\one", 2**56)])
        diagnostics.check(large)
        self.assertEqual(large["diagnostics"]["apps"][0]["bytes_decimal"], str(2**56))
        self.assertIsNone(large["diagnostics"]["apps"][0]["bytes"])

    def test_redaction_and_action_isolation(self):
        import server

        data = self.draft([(r"C:\private-canary\a", 7)])
        data["diagnostics"]["apps"][0]["parts"][0]["trash_paths"] = ["private-canary"]
        self.assertEqual(server.build_allowlists(data), server.build_allowlists(dict(data, diagnostics={})))
        data.update(redacted=True, observation_ref="private-canary", notices=["private-canary"])
        data["yellow"][0]["trash_paths"] = ["private-canary"]
        out, _ = cli.report_model.normalize(data)
        self.assertNotIn("private-canary", str(out))
        self.assertEqual(server.build_allowlists(data), (set(), set(), set()))

    def test_offline_pure_cross_platform(self):
        observer = usage.UsageAccumulator()
        with (
            patch("os.stat", side_effect=AssertionError),
            patch("subprocess.run", side_effect=AssertionError),
        ):
            inspector.summarize(
                iter(
                    [
                        ("/home/u/projects/Doubao/cache/a", 1),
                        ("/Users/u/Library/Application Support/Code/GPUCache/x", 2),
                        (r"C:\Users\u\.codex\sessions\x", 3),
                    ]
                ),
                observer=observer,
            )
        self.assertEqual(
            {app["app_id"] for app in observer.finish("x", {})["apps"]}, {"unknown_app", "VSCode", "Codex"}
        )
