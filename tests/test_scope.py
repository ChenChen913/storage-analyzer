import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_analyzer as cli
import growth
import observations
import scope


class ScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        env = patch.dict(
            os.environ,
            STORAGE_ANALYZER_STATE=str(self.tmp / "state"),
            STORAGE_ANALYZER_ORIGINS=str(self.tmp / "origin"),
        )
        env.start()
        self.addCleanup(env.stop)
        self.a = dict(
            scan_id="a",
            system=dict(device=dict(model="same")),
            observation_ref="first",
            coverage=dict(
                method="everything+walk",
                measured_us=100,
                complete=True,
                drives=["C:\\", "D:\\"],
                drives_detail=[
                    dict(drive="C:\\", source="walk", denied=0),
                    dict(drive="D:\\", source="everything"),
                ],
            ),
        )
        self.b = copy.deepcopy(self.a)
        self.b.update(scan_id="b", observation_ref="second")
        self.b["coverage"]["measured_us"] = 200
        self.proof = dict(host="local", volumes={"C:": "1", "D:": "2"})
        self.proofs = dict(a=self.proof, b=self.proof)

    def test_pair_requires_local_proof_and_per_volume_identity(self):
        self.assertEqual(scope.compare(self.a, self.b)["reasons"], ["origin_unknown"])
        self.assertEqual(scope.compare(self.a, self.b, self.proofs)["status"], "comparable")
        for field, value, reason in [
            ("host", "foreign", "host_changed"),
            ("volumes", {"C:": "changed", "D:": "2"}, "volume_changed"),
        ]:
            proofs = dict(self.proofs, b={**self.proof, field: value})
            self.assertEqual(scope.compare(self.a, self.b, proofs)["reasons"], [reason])
        self.b["system"]["device"]["model"] = "other"
        self.assertEqual(scope.compare(self.a, self.b)["reasons"], ["host_changed"])
        self.b["system"] = {}
        details = self.b["coverage"]["drives_detail"]
        details[0]["source"], details[1]["source"] = details[1]["source"], details[0]["source"]
        self.assertEqual(scope.compare(self.a, self.b, self.proofs)["reasons"], ["source_changed"])

    def test_quality_and_time(self):
        for update, reason in [
            ({"measured_us": 0}, "time_unknown"),
            ({"measured_us": 100}, "out_of_order"),
            ({"limited": True}, "incomplete"),
            ({"reused": True}, "stale_source"),
            ({"metric": "allocated_estimate"}, "metric_changed"),
            ({"rule_set": "usage-2"}, "policy_changed"),
            ({"top": 1}, "scope_changed"),
        ]:
            data = dict(self.b, coverage=dict(self.b["coverage"], **update))
            self.assertEqual(scope.compare(self.a, data, self.proofs)["reasons"], [reason])
        self.assertEqual(scope.compare(self.a, self.a)["reasons"], ["same_scan"])
        self.assertEqual(scope.compare(self.a, dict(self.b, redacted=True))["reasons"], ["redacted"])

    def test_state_idempotence_rollback_and_read_only(self):
        native = self.proof["volumes"]
        self.assertEqual(observations.read(self.a)[1], {})
        self.assertFalse(any(p.exists() for p in observations.paths()))
        observations.commit(self.a, native)
        observations.commit(self.a, native)
        with self.assertRaises(ValueError):
            observations.commit(dict(self.a, yellow=[dict(path="C:\\a", size_bytes=1)]), native)
        with self.assertRaises(KeyError):
            observations.commit(self.b, native, [{}])
        with observations.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)
            self.assertIsNone(observations.resolve(db, self.b))
            changed = dict(self.a, coverage=self.b["coverage"])
            self.assertIsNone(observations.resolve(db, changed))
        with observations.connection(True):
            with self.assertRaises(sqlite3.OperationalError):
                observations.commit(self.b, native)
        observations.commit(self.b, native)
        self.assertEqual(len(observations.read(self.b, self.a)[1]), 2)
        observations.clear()
        self.assertEqual(observations.read(self.b, self.a)[1], {})

    def live(self, i, mode="record", **kwargs):
        csv = self.tmp / "scan.csv"
        csv.write_text(r'"C:\Users\Demo\AppData\Roaming\Doubao\GPUCache\a",' + str(20 * i), encoding="utf8")
        scan = dict(
            scan_id=str(i),
            system={},
            scan_finished_at="2026-01-02 01:00:00",
            coverage=dict(
                complete=True,
                drives=["C:\\"],
                method="walk",
                measured_us=1000000 * i,
                drives_detail=[dict(drive="C:\\", source="walk", denied=0)],
            ),
            file_inventory=dict(csv=[dict(drive="C:\\", path=str(csv))]),
        )
        out = self.tmp / str(i)
        args = ["sa", "analyze", "--live", "--out-dir", str(out), "--detail", "deep", "--history-mode", mode]
        for k, v in kwargs.items():
            args.extend(["--" + k, str(v)])
        with (
            patch.object(cli, "live_scan", return_value=scan),
            patch.object(cli.device_info, "native_volumes", return_value={"C:": "private-volume"}),
            patch.object(sys, "argv", args),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            cli.main()
        html = out / "report.html"
        self.assertNotIn("private-volume", html.read_text(encoding="utf8"))
        self.assertEqual(list(out.iterdir()), [html])
        return cli.read_analysis(html)

    def test_post_check_matches_event_then_expires_on_new_action(self):
        first = self.live(1)
        path = first["yellow"][0]["path"]
        log = self.tmp / "state" / "audit.jsonl"
        event = dict(
            event_id="e1",
            event_us=1200000,
            mode="trash",
            status="trashed",
            scan_id=first["scan_id"],
            scope_key=first["observation_ref"],
            ok=True,
            path=path,
            ts="2026-01-01 00:00:00",
        )
        log.write_text(json.dumps(event) + "\n", encoding="utf8")
        after = dict(
            verification_status="verified_by_rescan",
            taken_us=1100000,
            verified_us=1300000,
            scan_id=first["scan_id"],
            scope_key=first["observation_ref"],
            actual_released_bytes=18,
            items=[dict(event_id="e1", path=path, before_bytes=20, after_bytes=2, exists_after=True)],
        )
        target = self.tmp / "check.json"
        target.write_text(json.dumps(after), encoding="utf8")
        second = self.live(2, **{"post-check": target})

        def row(report):
            return report["diagnostics"]["growth"]["post_event_observations"][0]

        self.assertEqual(row(second)["regrowth_bytes"], 38)
        self.assertEqual(row(self.live(3))["regrowth_bytes"], 58)
        with log.open("a", encoding="utf8") as f:
            f.write(json.dumps(dict(event, event_id="e2", event_us=3500000)) + "\n")
        self.assertEqual(row(self.live(4))["status"], "missing_rescan")

    def test_audit_success_carries_original_scan_reference(self):
        import server

        path = self.tmp / "audit.jsonl"
        with (
            patch.object(server, "DATA", self.a),
            patch.object(server, "STATE_DIR", str(self.tmp)),
            patch.object(server, "AUDIT_FILE", str(path)),
        ):
            server.audit(dict(mode="trash", status="trashed", ok=True, path="C:\\cache"))
        (event,) = growth.load_cleanup_events(path).values()
        self.assertEqual((event["scan_id"], event["scope_key"]), ("a", "first"))
        self.assertTrue(event["event_id"])

    def test_check_must_match_volume_and_capture_interval(self):
        path = r"C:\Demo\cache"
        item = dict(event_id="e1", path=path, before_bytes=20, after_bytes=2)
        event = dict(event_id="e1", event_us=130, mode="trash", path=path, scan_id="a", scope_key="first")
        ba = dict(
            verification_status="verified_by_rescan",
            taken_us=120,
            verified_us=150,
            scan_id="a",
            scope_key="first",
            items=[item],
        )

        def match(row, action=event):
            events = {cli.contracts.path_key(row["items"][0]["path"]): action}
            return observations.event_checks(row, self.a, self.proof, events, 200)

        self.assertEqual(len(match(ba)), 1)
        self.assertFalse(match(ba, dict(event, scan_id="other")))
        for change in [
            dict(verified_us=200),
            dict(taken_us=90),
            dict(scope_key=None),
            dict(items=[dict(item, path=r"E:\Demo\cache")]),
        ]:
            self.assertFalse(match(dict(ba, **change)))
        data = dict(self.b, diagnostics=cli.usage.empty("b"))
        observations.trends(data, self.a, {}, match(ba), {}, self.proof)
        (row,) = data["diagnostics"]["growth"]["post_event_observations"]
        self.assertEqual(row["status"], "waiting")
        self.assertIsNone(row["current_bytes"])

    @unittest.skipUnless(os.name == "nt", "Windows archive CLI")
    def test_archive_uses_original_record_and_csv_identity(self):
        csv = self.tmp / "source.csv"
        csv.write_text(r'"C:\Data\test.bin",120', encoding="utf8")
        ident = cli.inventory.csv_identity(csv)
        ts = time.time_ns() // 1000
        scan = dict(
            scan_id="record",
            system={},
            scan_finished_at="2026-01-02 01:00:00",
            coverage=dict(
                complete=True,
                drives=["C:\\"],
                method="walk",
                measured_us=ts,
                scope="windows_all",
                drives_detail=[dict(drive="C:\\", source="walk", denied=0, csv=ident)],
            ),
            file_inventory=dict(csv=[dict(drive="C:\\", **ident)]),
        )
        argv = [
            "sa",
            "analyze",
            "--live",
            "--out-dir",
            str(self.tmp),
            "--history-mode",
            "record",
            "--with-json",
        ]
        report = self.tmp / "analysis.json"
        with (
            patch.object(cli, "live_scan", return_value=scan),
            patch.object(cli.device_info, "native_volumes", return_value={"C:": "private"}) as native,
            patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            cli.main()
            key, sid, measured = observations.archive_scope(report, [csv])
            self.assertTrue(key)
            self.assertEqual((sid, measured), ("record", ts))
            native.return_value = {"C:": "replacement"}
            with self.assertRaises(ValueError):
                observations.archive_scope(report, [csv])
            native.return_value = {"C:": "private"}
            csv.write_text("changed")
            with self.assertRaises(ValueError):
                observations.archive_scope(report, [csv])

    def test_archive_only_matches_full_native_input(self):
        for mode in ("windows_all", "windows_selected", "mac_summary"):
            report = dict(self.a, coverage=dict(self.a["coverage"], scope=mode))
            context = dict(live=True, matched_origin=True, all_fixed=True, write_state=True)
            self.assertEqual(scope.capabilities(report, context)["registry"], mode == "windows_all")
            self.assertFalse(scope.capabilities(report, dict(context, matched_origin=False))["registry"])

    def test_live_record_read_and_corruption(self):
        first = self.live(1)
        self.assertIn("observation_ref", first)
        second = self.live(2, "read", previous=self.tmp / "1/report.html")
        self.assertNotIn("observation_ref", second)
        self.assertEqual(second["comparison"]["rows"][0]["delta_bytes"], 20)
        third = self.live(3)
        self.assertEqual(third["comparison"]["rows"][0]["delta_bytes"], 40)
        (row,) = third["diagnostics"]["growth"]["rows"]
        self.assertEqual(row["net"], 40)
        self.assertIsNone(row["bytes_per_day"])
        main, _ = observations.paths()
        main.write_bytes(b"broken-db")
        fourth = self.live(4)
        self.assertNotIn("observation_ref", fourth)
        self.assertIn("历史库", str(fourth["notices"]))
        self.assertEqual(main.read_bytes(), b"broken-db")


class GrowthTests(unittest.TestCase):
    def samples(self, *values):
        return dict(
            size=values[-1] * 2**20,
            scope_key="scope",
            history=[dict(ts=(i + 1) * 86400, size=n * 2**20) for i, n in enumerate(values)],
        )

    def test_net_and_disjoint_ancestors(self):
        root = r"X:\Users\Demo\AppData\Roaming\Doubao"
        dirs = {root: self.samples(300, 500), root + r"\Code Cache": self.samples(100, 300)}

        def app():
            return growth.analyze(registry=dict(dirs=dirs), events={})["app_growth"][0]

        self.assertEqual(app()["net"], 200 * 2**20)
        dirs[root.replace("Roaming", "Local")] = self.samples(100, 20)
        self.assertEqual(
            [app()[k] // 2**20 for k in ("gross_growth", "gross_reduction", "net")], [200, 80, 120]
        )

    def test_only_verified_rescan_anchors_regrowth(self):
        path = r"C:\Code Cache"
        entry = self.samples(500, 20, 220)
        ev = dict(
            event_id="1",
            mode="trash",
            ts=172799,
            path=path,
            scope_key="scope",
            before_bytes=500 * 2**20,
            after_bytes=20 * 2**20,
            taken_us=86400_000_000,
            verified_us=172800_000_000,
            verification_status="verified_by_rescan",
        )
        row = growth.post_event(path, entry, ev)
        self.assertEqual(
            [row[k] // 2**20 for k in ("regrowth_bytes", "dir_delta_bytes", "since_before_bytes")],
            [200, 480, -280],
        )
        for bad in [
            dict(ev, verification_status="failed"),
            dict(ev, scope_key="other"),
            dict(ev, event_id="2", check=ev),
            dict(ev, verified_us=0),
            dict(ev, exists_after=False),
        ]:
            self.assertNotIn("regrowth_bytes", growth.post_event(path, entry, bad))

    def test_elapsed_time_and_clock_reversal(self):
        entry = self.samples(1, 2, 3)
        self.assertIsNone(growth.growth_of(entry, 30)["window_days"])
        self.assertTrue(growth.growth_of(entry, 30)["sustained"])
        for span in (1200, 43200):
            entry["history"][-1]["ts"] = 172800 + span
            self.assertEqual(growth.growth_of(entry)["bytes_per_day"] is None, span < 43200)
        entry["history"].reverse()
        self.assertIsNone(growth.growth_of(entry))
