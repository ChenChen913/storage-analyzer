"""Offline CLI and platform checks. Only ever operate on temporary files."""
from collections import Counter
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
sys.path.insert(0, str(ROOT))
import storage_analyzer as cli
import scan
import verify


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = patch.dict(os.environ, STORAGE_ANALYZER_STATE=str(self.tmp / "state"),
                         STORAGE_ANALYZER_ORIGINS=str(self.tmp / "local"))
        env.start()
        self.addCleanup(env.stop)

    def recorded(self, data):
        data["observation_ref"] = "ref-" + data["scan_id"]
        cli.observations.commit(data, {"X:": "temporary-volume"})
        path = self.tmp / (data["scan_id"] + ".json")
        path.write_text(json.dumps(data), encoding="utf8")
        return path

    def bound_registry(self, current):
        data = cli.read_object(current)
        with cli.observations.connection() as db:
            proof = cli.observations.resolve(db, data)
        reg = cli.read_object(EXAMPLES / "registry.json")
        reg["scope_key"] = cli.observations.scope_key(data, proof)
        path = self.tmp / "registry.json"
        path.write_text(json.dumps(reg), encoding="utf8")
        return path

    def invoke(self, name, *args, ok=True):
        out = self.tmp / name
        r = subprocess.run([sys.executable, str(ROOT / "storage_analyzer.py"),
                            *args, "--out-dir", out], cwd=self.tmp, capture_output=True,
                           env=dict(os.environ, PYTHONUTF8="1"), text=True, encoding="utf-8")
        if not ok:
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)
            return r.stderr
        self.assertEqual(r.returncode, 0, r.stderr)
        page = (out / "report.html").read_text(encoding="utf-8")
        if "classic" in args:
            self.assertIn("const DELETE = null;", page)
        else:
            self.assertIn('name="storage-report" content="v4"', page)
            self.assertNotIn('data-classic=', page)
            self.assertNotIn('grant_endpoint', page)
        if "--with-json" in args:
            self.assertEqual(cli.read_object(out / "manifest.json")["version"], 1)
            return cli.read_object(out / "analysis.json")
        self.assertEqual([p.name for p in out.iterdir()], ["report.html"])
        return cli.read_analysis(out / "report.html")

    def test_two_rounds_and_rebuild(self):
        first = self.invoke("a", "analyze", "--scan", EXAMPLES / "round1.json")
        args = ["analyze", "--scan", EXAMPLES / "round2.json",
                "--previous", self.tmp / "a/report.html", "--registry", EXAMPLES / "registry.json"]
        bare = self.invoke("legacy", *args)
        self.assertFalse(bare["comparison"]["comparable"])
        self.assertEqual(bare["comparison"]["rows"], [])
        self.assertEqual(bare["ledger"]["buckets"]["user_keep"]["value"], 0)
        prev = self.recorded(first)
        self.invoke("recorded", "report", "--analysis", prev)
        bare.pop("comparison")
        current = self.recorded(bare)
        args = ["report", "--analysis", current, "--previous", self.tmp / "recorded/report.html",
                "--registry", EXAMPLES / "registry.json"]
        unbound = self.invoke("unbound", *args)
        self.assertEqual(unbound["ledger"]["buckets"]["user_keep"]["value"], 0)
        self.assertIn("档案来源", unbound["comparison"]["note"])
        args[-1] = self.bound_registry(current)
        data = self.invoke("b", *args)
        rows = data["comparison"]["rows"]
        self.assertEqual([r["delta_bytes"] // 2**20 for r in rows], [712, 212, 128, 0])
        self.assertTrue(rows[1]["returned"])
        self.assertEqual(rows[-1]["decision"], "keep")
        self.assertEqual(data["ledger"]["buckets"]["user_keep"]["value"], 980 * 2**20)
        self.assertFalse(data["green"])
        self.assertFalse(any(i.get("trash_paths") for i in data["yellow"]))
        self.assertIn("24", str(data["notices"]))
        self.assertIn("未提供探测", str(data["notices"]))
        for second in (self.invoke("copy", *args),
                       self.invoke("report", "report", "--analysis", self.tmp / "b/report.html")):
            self.assertEqual(data["ledger"], second["ledger"])
        self.assertIn("已存在", self.invoke("b", *args, ok=False))

    def test_kind_change_with_keep_cli(self):
        path = r"X:\Demo\Archive"
        for day, kind in enumerate(("file", "directory"), 1):
            data = dict(system={}, scan_id=str(day), scan_finished_at=f"2026-01-0{day} 00:00:00",
                        coverage=dict(drives=["X:\\"], method="walk", complete=True,
                                      measured_us=day, drives_detail=[dict(drive="X:\\", source="walk", denied=0)]),
                        yellow=[dict(name="entry", path=path, size_bytes=day, kind=kind)])
            self.recorded(data)
        result = self.invoke("change", "report", "--analysis", self.tmp / "2.json",
                             "--previous", self.tmp / "1.json", "--registry", self.bound_registry(self.tmp / "2.json"))
        self.assertTrue(result["comparison"]["comparable"])
        row, = result["comparison"]["rows"]
        self.assertIsNone(row["delta_bytes"])
        self.assertEqual((row["decision"], row["reason"]), ("keep", "kind_changed"))
        self.assertEqual(result["yellow"][0]["exec_status"], "user_keep")
        clean = self.invoke("plain", "report", "--analysis", self.tmp / "2.json", "--previous", self.tmp / "1.json")
        self.assertIsNone(clean["comparison"]["rows"][0]["delta_bytes"])

    def test_optional_sidecars_and_unrelated_html(self):
        data = self.invoke("editable", "report", "--analysis", EXAMPLES / "reviewed.json",
                           "--with-json")
        self.assertEqual(data, cli.read_analysis(self.tmp / "editable/report.html"))
        foreign = self.tmp / "other.html"
        foreign.write_text("<html><script>throw Error()</script></html>", encoding="utf8")
        self.assertIn("第四版", self.invoke("invalid", "report", "--analysis", foreign, ok=False))
        self.assertFalse((self.tmp / "invalid").exists())

    def test_offline_insights_and_classic_fallback(self):
        data = self.invoke("offline", "analyze", "--csv", EXAMPLES / "round2.csv", "--with-json")
        self.assertEqual(data["system"], {})
        profile = data["inspection"]
        self.assertEqual(profile["types"]["total_files"], data["coverage"]["files_scanned"])
        self.assertTrue(profile["big"]["files"])
        self.assertTrue(profile["apps"]["apps"])
        classic = self.invoke("classic", "report", "--template", "classic", "--with-json",
                              "--analysis", self.tmp / "offline/analysis.json")
        self.assertEqual(classic["ledger"], data["ledger"])
        self.assertIn("--local-device", self.invoke("wrong", "analyze", "--scan",
                                                   EXAMPLES / "round1.json", "--local-device", ok=False))

    def test_partial_scope_and_missing_paths(self):
        d = self.invoke("a", "analyze", "--csv", EXAMPLES / "round2.csv")
        self.assertFalse(d["coverage"]["complete"])
        other = self.invoke("b", "analyze", "--scan", EXAMPLES / "round2.json")
        self.assertFalse(cli.history_comparison(other, d, {})["comparable"])
        d["coverage"] = dict(other["coverage"], drives=["Z:\\"])
        d["scan_finished_at"] = "2025-12-01 00:00:00"
        self.assertFalse(cli.history_comparison(other, d, {})["comparable"])
        d["coverage"] = dict(other["coverage"], measured_us=1)
        proof = dict(host="host", volumes={"X:": "fixed"})
        proofs = {r["scan_id"]: proof for r in (d, other)}
        d["yellow"].append({"path": "X:\\missing", "size_bytes": 123})
        comparison = cli.history_comparison(other, d, {}, proofs)
        self.assertTrue(comparison["comparable"])
        self.assertNotIn("missing", str(comparison["rows"]))
        d["coverage"] = dict(d["coverage"], drives_detail=[{"denied": 2, "source": "walk"}])
        self.assertFalse(cli.history_comparison(other, d, {}, proofs)["comparable"])

    def test_detail_and_planning_have_no_authority(self):
        base = ["analyze", "--scan", EXAMPLES / "round2.json"]
        a = self.invoke("normal", *base)
        b = self.invoke("detail", *base, "--detail", "deep", "--plan-migration",
                        "--focus-volume", "X", "--target-free-gib", "4.5")
        self.assertEqual(a["ledger"], b["ledger"])
        self.assertEqual(b["diagnostics"]["target"]["target_free_bytes"], int(4.5*2**30))
        self.assertFalse(b["diagnostics"]["migration"]["plans"])
        self.assertEqual(self.invoke("again", "report", "--analysis", self.tmp / "detail/report.html")
                         ["diagnostics"], b["diagnostics"])
        for options in (["--history-mode","record"], ["--detail","deep","--local-evidence"],
                        ["--destination","X"], ["--history-mode","off","--previous","anything"],
                        ["--target-free-gib","-1"],["--plan-migration","--destination","D"]):
            self.invoke("invalid", *base, *options, ok=False)
        shared = self.tmp / "shared.json"
        shared.write_text('{"redacted":true,"system":{}}')
        self.assertIn("原始报告",self.invoke("invalid", *base, "--previous", shared, ok=False))
        self.assertFalse((self.tmp / "invalid").exists())

    def test_validation_messages(self):
        broken = self.tmp / "bad.json"
        d = cli.read_object(EXAMPLES / "round1.json")
        d["file_inventory"]["csv"][0].update(path=str(EXAMPLES / "round1.csv"), rows=999)
        broken.write_text(json.dumps(d), encoding="utf-8")
        self.assertIn("csv[0].rows", self.invoke("bad", "analyze", "--scan", broken, ok=False))
        for bad, field in [({"system":{}, "yellow":[{}]}, "yellow[0].path"),
                           ({"system":{}, "schema_version":99}, "schema_version"),
                           ({"system":{}, "red":[{"name":"x","path":"y","scan_id":"bad"}]}, "red[0].scan_id")]:
            broken.write_text(json.dumps(bad), encoding="utf-8")
            self.assertIn(field, self.invoke("bad", "report", "--analysis", broken, ok=False))
            self.assertEqual(cli.read_object(broken), bad)

    def test_legacy_formats_and_recovery(self):
        old = self.tmp / "legacy.json"
        old.write_text('{"system":{},"yellow":[]}', encoding="utf-8")
        self.assertEqual(self.invoke("legacy", "report", "--analysis", old)["schema_version"], 1)
        self.assertEqual(cli.registry.normalize_reg({"dirs":{}})["version"], 1)
        with self.assertRaises(ValueError):
            cli.registry.normalize_reg({"version":99})
        with patch("statefile.os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                cli.statefile.save_json(str(old), {"new":1})
        self.assertEqual(cli.read_object(old), {"system":{}, "yellow":[]})

    def test_real_temp_walk_rescan_restore_simulated_trash(self):
        folder = self.tmp / "cache"
        folder.mkdir()
        sample = folder / "样例.bin"
        sample.write_bytes(b"x" * 4096)
        csv = self.tmp / "list.csv"
        self.assertEqual(scan.walk_export_csv(str(folder), str(csv))["files"], 1)
        data = self.invoke("walk", "analyze", "--csv", csv)
        self.assertEqual(data["ledger"]["candidate_total"]["value"], 4096)
        snap = verify.snapshot([str(folder), str(sample)])
        with patch("verify.os.scandir", side_effect=PermissionError("denied")):
            self.assertEqual(verify.compare(snap)["verification_status"], "failed")
        held = self.tmp / "held"
        sample.rename(held)
        self.assertEqual(verify.compare(snap)["actual_released_bytes"], 4096)
        held.rename(sample)
        self.assertEqual(verify.compare(snap)["actual_released_bytes"], 0)
        self.assertEqual(sample.read_bytes(), b"x" * 4096)

    def test_native_temporary_directory(self):
        # Exercise each platform's native reader without walking a user profile.
        folder = self.tmp / "cache"
        folder.mkdir()
        (folder / "example.dat").write_bytes(b"m" * 16384)
        if sys.platform == "darwin":
            rows = scan.du_children(str(self.tmp), min_kb=0)
            self.assertEqual(rows[0]["name"], "cache")
            self.assertGreater(rows[0]["size_kb"], 0)
        else:
            csv = self.tmp / "scan.csv"
            scan.walk_export_csv(str(folder), str(csv))
            result = scan.combined_pass(str(csv), str(folder))
            self.assertEqual(result["count"], 1)
        if os.name == "posix" and os.geteuid() != 0:
            snap = verify.snapshot([str(folder)])
            folder.chmod(0)
            try:
                self.assertEqual(verify.compare(snap)["verification_status"], "failed")
            finally:
                folder.chmod(0o700)
            self.assertEqual(verify.compare(snap)["actual_released_bytes"], 0)

    def test_mac_scan_output_and_failed_subtotals(self):
        for name in ("a", "b", "c", "d", "e"):
            (self.tmp / name).mkdir()
        results = [
            subprocess.CompletedProcess([], 0, b"128\tpath\n", b""),
            subprocess.CompletedProcess([], 1, b"256\tpartial\n", b"du: private: Permission denied\n"),
            subprocess.TimeoutExpired(["du"], 120),
            subprocess.CompletedProcess([], 0, b"unreadable", b""),
            OSError("du unavailable"),
        ]
        target = self.tmp / "扫描 结果.json"
        with patch.object(scan, "MAC_TARGETS", [("home", str(self.tmp), 0)]), \
                patch.object(scan, "system_info_macos", return_value={}), \
                patch.object(scan, "_small_tree_kb", return_value=None), \
                patch.object(scan.subprocess, "run", side_effect=results), \
                patch.object(sys, "platform", "darwin"), \
                patch.object(sys, "argv", ["scan.py", "--out", str(target)]), \
                patch.object(sys, "stdout", new_callable=io.StringIO) as stdout, \
                patch.object(sys, "stderr", new_callable=io.StringIO):
            scan.main()
            self.assertEqual(stdout.getvalue(), "")
        result = cli.read_object(target)
        self.assertEqual([x["size_kb"] for x in result["groups"]["home"]], [128])
        cov = result["coverage"]
        self.assertTrue(cov["partial"])
        self.assertFalse(cov["complete"])
        self.assertIsNone(cov["denied_dirs"])
        self.assertEqual(cov["drives_detail"][0]["status"], "partial")
        self.assertEqual(len(cov["errors"]), 3)
        self.assertNotIn("private", str(cov))
        report = self.invoke("result", "analyze", "--scan", target)
        self.assertIn("权限不足", str(report["notices"]))
        self.assertEqual(report["ledger"]["candidate_total"]["value"], 128 * 1024)
        result["groups"] = {}
        with self.assertRaisesRegex(ValueError, "超时"):
            cli.draft(result, self.tmp, [])

    def test_mac_volume_metadata_and_stdout(self):
        info = {"volumes": [{"mount": "/", "name": "自定义卷", "filesystem": "APFS"}]}
        with patch.object(scan.device_info, "enrich", return_value=info), \
                patch.object(scan, "run", return_value=""), \
                patch.object(scan, "MAC_TARGETS", []), \
                patch.object(sys, "platform", "darwin"), \
                patch.object(sys, "argv", ["scan.py"]), \
                patch.object(sys, "stdout", new_callable=io.StringIO) as stdout:
            scan.main()
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["system"]["disk_name"], "自定义卷")
        self.assertEqual(result["system"]["disks"][0]["name"], "自定义卷")
        self.assertFalse(result["coverage"]["complete"])
        self.assertIsNone(result["coverage"]["files_scanned"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS native du")
    def test_mac_denied_subtree_and_link(self):
        if os.geteuid() == 0:
            self.skipTest("chmod requires a non-root reader")
        parent = self.tmp / "测试 目录"
        denied = parent / "private"
        denied.mkdir(parents=True)
        (parent / "readable").write_bytes(b"x" * 8192)
        (denied / "hidden").write_bytes(b"y" * 16384)
        (self.tmp / "link").symlink_to(parent, target_is_directory=True)
        issues = Counter()
        denied.chmod(0)
        try:
            self.assertEqual(scan.du_children(str(self.tmp), min_kb=0, issues=issues), [])
        finally:
            denied.chmod(0o700)
        self.assertEqual(issues, {"denied": 1, "links": 1, "du_calls": 1})
        self.assertEqual(len(scan.du_children(str(self.tmp), min_kb=0)), 1)

    def test_probe_association_and_mac_summary(self):
        path = self.tmp / "scan.json"
        path.write_text(json.dumps({"scan_id":"mac", "groups":{"caches":[
            {"path":"/sample/Cache","size_kb":500}]}}), encoding="utf-8")
        data = self.invoke("mac", "analyze", "--scan", path)
        self.assertEqual(data["yellow"][0]["size_bytes"], 512000)
        probe = self.tmp / "probe.json"
        probe.write_text('{"scan_id":"other","assessments":[]}', encoding="utf-8")
        error = self.invoke("mix", "analyze", "--scan", path, "--probe", probe, ok=False)
        self.assertIn("probe.scan_id", error)


if __name__ == "__main__":
    unittest.main()
