"""Offline CLI and platform checks. Only ever operate on temporary files."""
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
        self.invoke("a", "analyze", "--scan", EXAMPLES / "round1.json")
        args = ["analyze", "--scan", EXAMPLES / "round2.json",
                "--previous", self.tmp / "a/report.html", "--registry", EXAMPLES / "registry.json"]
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
        d["coverage"] = other["coverage"]
        d["yellow"].append({"path": "X:\\missing", "size_bytes": 123})
        comparison = cli.history_comparison(other, d, {})
        self.assertTrue(comparison["comparable"])
        self.assertNotIn("missing", str(comparison["rows"]))
        d["coverage"] = dict(d["coverage"], drives_detail=[{"denied": 2, "source": "walk"}])
        self.assertFalse(cli.history_comparison(other, d, {})["comparable"])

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
