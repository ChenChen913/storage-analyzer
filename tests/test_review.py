"""Read-only synthetic coverage of Windows storage review and source selection."""
import csv
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import storage_analyzer as cli
import diagnostics
import everything
import inventory
import observations
import scan
import triage

M = 2 ** 20
CACHE = r"C:\Users\Demo\AppData\Local\Google\Chrome\User Data\Profile 2\Cache"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def review(self, rows, **updates):
        f = self.tmp / "list.csv"
        with f.open("w", encoding="utf8", newline="") as h:
            csv.writer(h).writerows(rows)
        cov = dict(method="everything", drives=["C:\\"], drives_detail=[dict(drive="C:\\", source="everything")],
                   complete=True, fresh=True, scope="windows_all", measured_us=100)
        cov.update(updates)
        scan_data = dict(scan_id="1", coverage=cov, system={},
                         file_inventory=dict(csv=[dict(path=str(f), drive="C:\\")]))
        data, _ = cli.draft(scan_data, self.tmp, [], deep=True, review=True)
        diagnostics.check(data)
        return data

    def test_nested_roots_and_ambiguous_locations(self):
        def row(path, name):
            return dict(install_path=path, name=name, source="registry")
        known = triage.Installations([
            row(r"E:\Custom\Product", "Host"), row(r"E:\Custom\Product\Editor", "Child"),
            row("C:\\", "Root"), row(r"C:\Windows", "OS"), row(r"C:\Program Files", "Common"),
            row(r"F:\SharedX", "A"), row(r"F:\SharedX", "B"), row(r"E:\..\junk", "Bad"),
        ])
        for path in (r"E:\Custom\ProductX", r"C:\Program Files\Demo", r"C:\Windows\a",
                     r"F:\SharedX\other", r"E:\..\junk"):
            self.assertIsNone(known.lookup(path))
        d, app, root, cls = inventory.classify_row(r"e:\custom\product\EDITOR\lib\one.dll", {}, known)
        self.assertEqual((app, root, cls[0]), ("Child", r"E:\Custom\Product\Editor", "install"))
        self.assertEqual(known.lookup(r"E:\Custom\Product\abc")[0], "Host")

    def test_protect_home_sessions(self):
        self.assertEqual(inventory.owner(r"D:\Users\dev\.workbuddy-ai\workspace\sessions")[0], "WorkBuddy")
        self.assertEqual(inventory.owner(r"D:\projects\.workbuddy\cache")[0], None)

    def test_green_requires_full_file_evidence(self):
        rows = [(CACHE+r"\Cache_Data\index", 10*M), (CACHE+r"\Cache_Data\f_000001", 2*M)]
        data = self.review(rows)
        self.assertEqual([(i["path"], i["files"]) for i in data["green"]], [(CACHE, 2)])
        self.assertNotIn("trash_paths", data["green"][0])
        self.assertFalse(self.review(rows, partial=True)["green"])
        for extra in ("Cookies", "draft.txt", r"indexeddb\index", "Bookmarks", "database.db"):
            self.assertFalse(self.review(rows+[(CACHE+"\\"+extra, 1)])["green"])
        self.assertFalse(self.review([(r"C:\Projects\Cache\index", 400*M)])["green"])

    def test_no_overlap_or_dangerous_targets(self):
        data = self.review([
            (r"C:\Users\Me\AppData\Local\MyApp\logs\debug.log", 14*M),
            (r"C:\Users\Me\AppData\Local\MyApp\assets.dat", 600*M),
            (r"C:\Users\Me\AppData\Local\MyApp\logs\cache\data", 21*M),
            (r"C:\Users\Me\.workbuddy\workspace\sessions\rollback_backup\a", 1010*M),
            (r"C:\Recovery\features\oem.ppkg", 1600*M),
            (r"C:\pagefile.sys", 3*1024*M),
        ])
        targets = [x["path"] for t in ("green", "yellow", "red") for x in data[t]]
        self.assertEqual(len(targets), 2)
        self.assertEqual(data["yellow"][0]["size_bytes"], 35*M)
        self.assertTrue(data["red"][0]["path"].endswith(".workbuddy"))
        self.assertEqual(len(data["storage_review"]["volumes"][0]["system"]), 2)
        self.assertFalse(any(a.startswith(b+"\\") for a in targets for b in targets))

    def test_big_locations_survive_many_small_log_directories(self):
        rows = [(fr"C:\Users\Me\AppData\Local\Test{i}\log\x.log", 10*M) for i in range(45)]
        rows.extend([(r"C:\Users\Me\.codex\visualizations\movie.mp4", 2010*M),
                     (r"C:\Users\Me\.workbuddy\workspace\sessions\rollback_backup\a", 1900*M)])
        rows.extend([(fr"C:\Program Files\Example{i}\x.dll", 260*M) for i in range(36)])
        data = self.review(rows)
        self.assertEqual(data["yellow"][0]["role"], "archive")
        self.assertEqual(data["red"][0]["role"], "protected")
        self.assertIn("个人资料及作品", str(data["summary"]["priority"]))

    def test_incremental_never_skips_green_or_reuses_prior_status(self):
        rows = [(CACHE+r"\Cache_Data\index", 10*M),
                (r"C:\Users\Me\AppData\Roaming\App\logs\debug.log", 18*M)]
        data = self.review(rows)
        data["comparison"] = dict(comparable=True, rows=[
            dict(path=x["path"], delta_bytes=0) for t in ("yellow", "green") for x in data[t]])
        with patch("environment.snapshot", return_value={}), patch("probe.assess_many", return_value=[]) as probe:
            cli.probe_review(data, True, lambda msg: None)
            self.assertEqual(probe.call_args.args[0], [CACHE])
            self.assertFalse(probe.call_args.kwargs["do_write_probe"])
            data["comparison"]["comparable"] = False
            cli.probe_review(data, True, lambda msg: None)
            self.assertEqual(len(probe.call_args.args[0]), 2)

    def test_volume_change_scope_and_capacity(self):
        data = self.review([(CACHE+r"\Cache_Data\index", 10*M)])
        data["system"] = dict(volumes=[dict(mount="C:", total_bytes=400, free_bytes=140)])
        data["observation_ref"] = "ref"
        native = {"C:": "fake-id"}
        with patch.dict(os.environ, STORAGE_ANALYZER_STATE=str(self.tmp/"db"),
                        STORAGE_ANALYZER_ORIGINS=str(self.tmp/"ids")):
            observations.commit(data, native)
            data["coverage"]["measured_us"] = 200
            data["scan_id"] = "2"
            data["system"]["volumes"][0]["free_bytes"] = 80
            proof = observations.read(data, native=native)[1]["2"]
            delta, = observations.volume_changes(data, proof)
            self.assertEqual(delta["free_delta_bytes"], -60)
            data["system"]["volumes"][0]["total_bytes"] = 800
            self.assertEqual(observations.volume_changes(data, proof), [])
            data["system"]["volumes"][0]["total_bytes"] = 400
            data["coverage"]["rule_set"] = "different"
            self.assertEqual(observations.volume_changes(data, proof), [])


def reply(rc=0, output=""):
    return subprocess.CompletedProcess(["es"], rc, output, "")


class SourceTests(unittest.TestCase):
    def test_inaccessible_size_does_not_discard_other_entries(self):
        with tempfile.TemporaryDirectory() as td:
            source = Path(td)/"inventory.csv"
            source.write_text('"D:\\App\\a",10\n"D:\\WpSystem\\missing.msix",18446744073709551615\n',
                              encoding="utf-8")
            with patch.object(everything, "recover", side_effect=PermissionError):
                rows, report = everything.inspect_export(source, "D:\\")
            self.assertEqual((rows, report), (2, {"unresolved_sizes": 1}))
            stats = {}
            self.assertEqual(list(inventory.iter_measurements(source, stats)),
                             [(r"D:\App\a", 10, "known"), (r"D:\WpSystem\missing.msix", None, "invalid_size")])
            self.assertEqual(stats["unknown_size_files"], 1)

    def test_emoji_and_unknown_size_recovered_from_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            a = folder / "\U0001F4DA"
            b = folder / "\U0001F4D3"
            a.mkdir()
            b.mkdir()
            (a / "page.png").write_bytes(b"abc")
            (b / "page.png").write_bytes(b"xyz0")
            (folder / "small").write_bytes(b"z")
            drive = td + os.sep
            export = folder / "raw.csv"
            export.write_text(f'"{drive}\ufffd\ufffd\\page.png",3\n"{drive}small",18446744073709551615\n',
                              encoding="utf8")
            n, fixes = everything.inspect_export(export, drive)
            self.assertEqual((n, fixes), (2, {"names": 1, "sizes": 1}))
            self.assertEqual(list(inventory.iter_rows(export)), [(str(a / "page.png"), 3),
                                                                (str(folder / "small"), 1)])

    def test_ambiguous_or_traversing_paths_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            drive = td + os.sep
            for emoji in ("\U0001F4DA", "\U0001F4D3"):
                (Path(td) / emoji).write_bytes(b"x")
            for path in ("\ufffd\ufffd", "..\\x", "missing", "x:y"):
                with self.assertRaises(ValueError):
                    everything.recover(drive + path, 1, drive, {})

    def test_direct_walk_reports_logical_and_large_files(self):
        with tempfile.TemporaryDirectory() as td:
            file = Path(td) / "one"
            file.write_bytes(b"x" * M)
            (Path(td) / "two").write_bytes(b"123")
            stats = scan.direct_totals(td)
            self.assertEqual(stats["files"], 2)
            self.assertEqual(stats["observed_bytes"], M+3)
            self.assertEqual(stats["large_checked_bytes"], M)
            self.assertEqual(stats["errors"], 0)

    def test_indexed_stream_does_not_duplicate_aggregation(self):
        def export(es, drive, path):
            Path(path).write_text("C:\\test,30\n", encoding="utf8")
            return dict(ok=True, actual=1, expected=1)

        with tempfile.TemporaryDirectory() as td, patch.object(scan, "find_es", return_value="es"), \
                patch.object(scan, "everything_ready", return_value=dict(ok=True)), \
                patch.object(scan, "es_export_csv", side_effect=export), \
                patch.object(scan, "system_info_windows", return_value={}), \
                patch.object(scan, "combined_pass", side_effect=AssertionError):
            _, _, cov, artifacts = scan.scan_windows(dict(
                source="everything", drives=["C:\\"], inventory_only=True, tmpdir=td))
            self.assertEqual(cov["files_scanned"], 1)
            self.assertEqual(len(artifacts["files"]), 1)
            self.assertEqual(cov["method"], "everything")

    def test_missing_ipc_explicit_start_and_wait(self):
        with patch.object(scan, "_es_run", side_effect=[reply(8), reply(8), reply(0, "1.4.1.1024")]), \
                patch.object(scan.os.path, "isfile", return_value=True), patch.object(scan._sp, "Popen") as run, \
                patch.object(scan.time, "sleep"):
            result = scan.everything_ready("es.exe")
            self.assertFalse(result["ok"])
            self.assertIn("IPC", result["error"])
            run.assert_not_called()
            self.assertTrue(scan.everything_ready("es.exe", True)["started"])
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], "-startup")

    def test_do_not_start_for_other_errors(self):
        with patch.object(scan, "_es_run", return_value=reply(6)), patch.object(scan._sp, "Popen") as start:
            self.assertFalse(scan.everything_ready("es", True)["ok"])
            start.assert_not_called()

    def test_old_export_survives_invalid_counts(self):
        with tempfile.TemporaryDirectory() as td:
            file = Path(td)/"old.csv"
            file.write_text("sentinel", encoding="utf8")
            for result in (reply(8), reply(0, "0"), reply(0, "abc"), reply(0, "500")):
                with patch.object(scan, "_es_run", return_value=result):
                    self.assertFalse(scan.es_export_csv("es", "C:\\", str(file))["ok"])
                self.assertEqual(file.read_text(encoding="utf8"), "sentinel")

    def test_export_checks_layout_before_publish(self):
        def execute(args, timeout):
            if "-get-result-count" in args:
                return reply(0, "1")
            Path(args[args.index("-export-csv")+1]).write_text(line, encoding="utf-8")
            return reply()

        with tempfile.TemporaryDirectory() as td, patch.object(scan, "_es_run", side_effect=execute):
            for line, ok in [('D:\\test,2', False), ('C:\\test,2 KB', False), ('"C:\\a,b",20', True)]:
                result = scan.es_export_csv("es", "C:\\", str(Path(td)/"out.csv"))
                self.assertEqual(result["ok"], ok)
