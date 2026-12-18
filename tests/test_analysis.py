# -*- coding: utf-8 -*-
"""阶段 C 新增模块测试：inventory / contracts / environment / probe / inspector。

运行：python -m unittest discover -s tests -v

约束：
- 只用临时目录，不碰真实用户数据，不做任何破坏性操作。
- 占用探测用「当前进程自己打开的句柄」模拟，不结束任何进程。
- 环境体检只读；单项超时/失败一律按 unknown 断言。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import contracts  # noqa: E402
import environment  # noqa: E402
import inspector  # noqa: E402
import inventory  # noqa: E402
import probe  # noqa: E402

IS_WIN = sys.platform.startswith("win")


def write_csv(path, rows, bom=True, extra=""):
    with open(path, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
        for p, sz in rows:
            f.write('"%s",%d\n' % (p, sz))
        if extra:
            f.write(extra)


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_inv_")
        self.csv = os.path.join(self.tmp, "scan_C.csv")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_iter_rows_handles_bom_and_quoted_comma(self):
        write_csv(self.csv, [("C:\\a,b\\f1.txt", 10), ("C:\\a,b\\f2.txt", 20)])
        rows = list(inventory.iter_rows(self.csv))
        self.assertEqual(rows, [("C:\\a,b\\f1.txt", 10), ("C:\\a,b\\f2.txt", 20)])

    def test_iter_rows_cleans_placeholder_and_negative(self):
        write_csv(self.csv, [("C:\\x\\big.bin", 2 ** 64 - 1), ("C:\\x\\neg.bin", -5),
                             ("C:\\x\\ok.bin", 7)])
        rows = dict(inventory.iter_rows(self.csv))
        self.assertEqual(rows["C:\\x\\big.bin"], 0)
        self.assertEqual(rows["C:\\x\\neg.bin"], 0)
        self.assertEqual(rows["C:\\x\\ok.bin"], 7)

    def test_iter_rows_counted_counts_malformed(self):
        write_csv(self.csv, [("C:\\x\\a.bin", 1)], extra="garbage,line\n\nbroken\n")
        stats = {"malformed": 0}
        rows = list(inventory.iter_rows_counted(self.csv, stats))
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["malformed"], 2)  # 空行不计入

    def test_parent_and_ancestors(self):
        self.assertEqual(inventory.parent_of("C:\\a\\b\\c"), "C:\\a\\b")
        self.assertEqual(inventory.parent_of("C:\\a"), "C:")      # 盘符根是合法的聚合节点
        self.assertEqual(inventory.parent_of("C:"), "")           # 到顶层返回空
        self.assertEqual(inventory.parent_of("/home/u/x"), "/home/u")
        self.assertIn("C:\\a\\b", inventory.ancestors("C:\\a\\b\\c"))

    def test_build_tree_has_no_double_count(self):
        direct = {"C:\\a\\b": 100, "C:\\a\\b\\c": 50, "C:\\a": 10}
        tree = inventory.build_tree(direct)
        self.assertEqual(tree["C:\\a\\b\\c"], 50)
        self.assertEqual(tree["C:\\a\\b"], 150)
        self.assertEqual(tree["C:\\a"], 160)

    def test_classify_ext_never_claims_db_is_safe(self):
        hint = inventory.classify_ext(".db")
        self.assertEqual(hint["kind"], "ambiguous")
        self.assertEqual(hint["confidence"], "unknown")
        self.assertEqual(inventory.classify_ext(".zzz")["kind"], "unknown")
        self.assertEqual(inventory.classify_ext(".docx")["kind"], "user_data")

    def test_file_type_profile_facts_and_hints(self):
        rows = [("C:\\d\\a.bin", 10), ("C:\\d\\b.bin", 30), ("C:\\e\\c.db", 5)]
        prof = inventory.file_type_profile(rows, top_n=5)
        self.assertEqual(prof["total_files"], 3)
        self.assertEqual(prof["total_bytes"], 45)
        top = prof["types"][0]
        self.assertEqual(top["ext"], ".bin")
        self.assertEqual(top["max_file"]["bytes"], 30)
        self.assertIn("hint", top)

    def test_app_profile_keeps_unknown_bucket(self):
        rows = [("C:\\AppData\\Local\\Google\\Chrome\\User Data\\x", 10),
                ("C:\\somewhere\\random.bin", 20)]
        prof = inventory.app_profile(rows, min_bytes=0)
        names = {a["app"] for a in prof["apps"]}
        self.assertIn("Chrome", names)
        self.assertIn("unknown_app", names)
        unknown = [a for a in prof["apps"] if a["app"] == "unknown_app"][0]
        self.assertFalse(unknown["identified"])
        self.assertEqual(prof["apps"][0]["app"], "Chrome")
        self.assertEqual(prof["unassigned_bytes"], 20)
        self.assertEqual(prof["identified_bytes"], 10)

    def test_app_paths_and_unassigned_totals_survive_limits(self):
        for path, app in [(r"C:\Users\u\AppData\Local\pnpm-cache\v12", "pnpm"),
                          (r"D:\Apps\Qoder CN\.qoder-versions\1", "Qoder"),
                          (r"C:\Users\u\AppData\Local\Doubao\User Data", "豆包"),
                          ("/Users/u/Library/Application Support/Code", "VSCode"),
                          ("/home/u/.config/obsidian", "Obsidian"),
                          ("/home/u/.cache/ms-playwright/x", "Playwright"),
                          ("/home/u/Documents/Code", None),
                          ("/home/u/Movies/douyin", None)]:
            with self.subTest(path=path):
                self.assertEqual(inventory.app_of(path)[0], app)
        prof = inventory.app_profile([("/home/u/.ollama/models/x", 10),
                                      ("/home/u/pictures/y", 99)], limit=1)
        self.assertEqual([item["app"] for item in prof["apps"]], ["Ollama"])
        self.assertEqual(prof["unassigned_bytes"], 99)
        self.assertEqual(prof["unassigned_files"], 1)
        self.assertEqual(inventory.category_of("/home/u/.config/Code/Cache")[0], "cache")

    def test_csv_identity_reports_age(self):
        write_csv(self.csv, [("C:\\x\\a", 1)])
        ident = inventory.csv_identity(self.csv)
        self.assertEqual(ident["path"], os.path.abspath(self.csv))
        self.assertGreaterEqual(ident["age_hours"], 0)
        self.assertIsNone(inventory.csv_identity(os.path.join(self.tmp, "nope.csv")))


class ContractTests(unittest.TestCase):
    def test_space_ledger_buckets_are_exclusive(self):
        led = contracts.SpaceLedger(scope="测试", source="unit")
        led.add(contracts.SpaceItem("C:\\a", "green", "likely_available", 100))
        led.add(contracts.SpaceItem("C:\\b", "green", "in_use", 200))
        led.add(contracts.SpaceItem("C:\\c", "yellow", "pending_restart", 300))
        led.add(contracts.SpaceItem("C:\\d", "red", "user_keep", 400))
        led.add(contracts.SpaceItem("C:\\e", "yellow", "unknown", 500))
        led.add(contracts.SpaceItem("C:\\f", "green", "permission_blocked", 600))
        totals = led.totals()
        self.assertEqual(totals["candidate_total"]["value"], 2100)
        self.assertEqual(totals["likely_available"]["value"], 100)
        self.assertEqual(led.check_exclusive(), [])

    def test_space_ledger_rejects_illegal_values(self):
        led = contracts.SpaceLedger()
        self.assertFalse(led.add(contracts.SpaceItem("C:\\a", "green", "safe", 1)))
        self.assertFalse(led.add(contracts.SpaceItem("C:\\b", "blue", "in_use", 1)))
        self.assertEqual(len(led.errors), 2)

    def test_ledger_never_calls_likely_available_guaranteed(self):
        led = contracts.SpaceLedger()
        led.add(contracts.SpaceItem("C:\\a", "green", "likely_available", 1))
        note = led.totals()["likely_available"].get("note", "")
        self.assertIn("不保证释放", note)

    def test_measurement_keeps_provenance(self):
        m = contracts.Measurement(value=1024, unit="bytes", measured_at="2026-12-10 10:00:00",
                                  source="scan", scope="C:", confidence="high",
                                  is_estimate=False).to_dict()
        for k in ("value", "unit", "measured_at", "source", "scope", "confidence",
                  "is_estimate"):
            self.assertIn(k, m)

    def test_execution_assessment_validate(self):
        a = contracts.ExecutionAssessment(assessed_at="t", target_path="C:\\x",
                                          cleanup_suitability="green",
                                          availability_status="in_use")
        self.assertEqual(a.validate(), [])
        a.availability_status = "safe"
        self.assertTrue(a.validate())

    def test_nature_and_exec_status_are_separate(self):
        self.assertEqual(len(contracts.NATURE), 3)
        self.assertIn("likely_available", contracts.EXEC_STATUS)
        self.assertNotIn("green", contracts.EXEC_STATUS)
        self.assertNotIn("likely_available", contracts.NATURE)


class EnvironmentTests(unittest.TestCase):
    @unittest.skipIf(IS_WIN, "POSIX ps")
    def test_process_paths_with_spaces_and_candidate_boundaries(self):
        app = "/Applications/Example App.app"
        exe = app + "/Contents/MacOS/Example App"
        output = f"  123 {exe}\n  456 {app}.old/helper\n  999 kernel_task\n"
        with patch.object(environment, "_run", return_value=output):
            rows = environment.check_processes()
            snap = environment.snapshot(candidates=[app])
        self.assertEqual(rows[0], {"id": "123", "name": "Example App", "path": exe})
        self.assertEqual(rows[2]["path"], "")
        self.assertEqual([p["id"] for p in snap["relevant_processes"]], ["123"])

    def test_desktop_shell_is_not_an_update_signal(self):
        for shell in ("sihost", "SiHost.exe"):
            for running in ("Running", "4", 4):
                self.assertEqual(environment._update_status([{"name": shell}],
                                                            {"bits": running}), "unknown")
        self.assertEqual(environment._update_status([], {"bits": "Stopped"}), "unknown")
        self.assertEqual(environment._update_status([{"name": "sihost"}], {"bits": 1}), "idle")
        self.assertEqual(environment._update_status([{"name": "TiWorker.exe"}], {}), "working")

    def test_reboot_weak_evidence_is_not_pending(self):
        weak_only = [{"key": "k", "weight": "weak", "present": True}]
        self.assertEqual(environment._reboot_status(weak_only), "unknown")
        strong = [{"key": "k", "weight": "strong", "present": True}]
        self.assertEqual(environment._reboot_status(strong), "pending")
        self.assertEqual(environment._reboot_status([]), "none")

    def test_timed_turns_failure_into_unknown(self):
        entry = environment._timed("boom", lambda: (_ for _ in ()).throw(RuntimeError("x")),
                                   timeout=2)
        self.assertEqual(entry["status"], "unknown")
        self.assertIn("RuntimeError", entry["detail"])
        self.assertIn("checked_at", entry)

    def test_disk_pressure_is_readonly_and_structured(self):
        out = environment.check_disk_pressure([os.environ.get("SystemDrive", "C:") + "\\"]
                                              if IS_WIN else ["/"])
        self.assertTrue(out)
        self.assertIn("free_bytes", out[0])
        self.assertIn("low", out[0])

    def test_snapshot_records_every_check(self):
        snap = environment.snapshot(drives=None, candidates=None, timeout=8.0)
        names = {c["name"] for c in snap["checks"]}
        self.assertTrue({"os_info", "permission", "processes", "reboot",
                         "disk_pressure"}.issubset(names))
        for c in snap["checks"]:
            self.assertIn("checked_at", c)
            self.assertIn(c["status"], ("ok", "unknown"))
        self.assertIn(snap["update_status"], ("idle", "working", "unknown"))
        self.assertIn(snap["reboot_status"], ("none", "pending", "unknown"))
        self.assertIn(snap["permission_status"], ("admin", "standard", "unknown"))


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_probe_")
        self.env_clean = {"update_status": "idle", "reboot_status": "none",
                          "confidence": "high"}
        self._rm = probe.rm_processes

    def tearDown(self):
        probe.rm_processes = self._rm
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _dir_with_files(self, name, n=3):
        d = os.path.join(self.tmp, name)
        os.makedirs(d, exist_ok=True)
        for i in range(n):
            with open(os.path.join(d, "f%d.bin" % i), "wb") as f:
                f.write(b"x" * 512)
        return d

    @unittest.skipUnless(IS_WIN, "Restart Manager / 重启判定仅 Windows")
    def test_likely_available_when_no_locks(self):
        d = self._dir_with_files("free")
        a = probe.assess(d, env=self.env_clean)
        self.assertEqual(a["availability_status"], "likely_available")
        self.assertTrue(any("不代表一定能删除" in c for c in a["caveats"]))

    def test_allocation_flags_detects_hardlink(self):
        d = self._dir_with_files("links", n=1)
        src = os.path.join(d, "f0.bin")
        dst = os.path.join(d, "f0-link.bin")
        try:
            os.link(src, dst)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("本机不支持硬链接")
        hard, compressed, sparse = probe.allocation_flags([src, dst])
        self.assertGreaterEqual(hard, 2)
        self.assertGreaterEqual(compressed, 0)
        self.assertGreaterEqual(sparse, 0)

    @unittest.skipUnless(IS_WIN, "Restart Manager 仅 Windows")
    def test_in_use_when_handle_is_open(self):
        d = self._dir_with_files("locked")
        fh = open(os.path.join(d, "held.bin"), "wb")
        try:
            fh.write(b"y" * 256)
            fh.flush()
            a = probe.assess(d, env=self.env_clean)
            self.assertEqual(a["availability_status"], "in_use")
            self.assertTrue(a["blocking_processes"])
            self.assertTrue(a["blocking_processes"][0].get("name"))
        finally:
            fh.close()

    def test_missing_path_is_unknown_not_safe(self):
        a = probe.assess(os.path.join(self.tmp, "nope"), env=self.env_clean)
        self.assertEqual(a["availability_status"], "unknown")
        self.assertEqual(a["confidence"], "unknown")

    def test_probe_failure_never_becomes_safe(self):
        d = self._dir_with_files("fail")
        probe.rm_processes = lambda paths: ([], "伪造失败")
        a = probe.assess(d, env=self.env_clean)
        self.assertEqual(a["availability_status"], "unknown")
        self.assertTrue(any("探测失败不等于安全" in c for c in a["caveats"]))

    def test_permission_blocked(self):
        f = os.path.join(self.tmp, "ro.bin")
        with open(f, "wb") as fh:
            fh.write(b"z")
        os.chmod(f, 0o444)
        try:
            a = probe.assess(f, env=self.env_clean)
            self.assertEqual(a["permission_status"], "blocked")
            self.assertEqual(a["availability_status"], "permission_blocked")
        finally:
            os.chmod(f, 0o644)

    @unittest.skipUnless(IS_WIN, "Restart Manager / 重启判定仅 Windows")
    def test_pending_restart_for_system_like_path(self):
        d = os.path.join(self.tmp, "program files fake")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "a.dll"), "wb") as f:
            f.write(b"z")
        a = probe.assess(d, env={"update_status": "working", "reboot_status": "pending",
                                 "confidence": "medium"})
        self.assertEqual(a["availability_status"], "pending_restart")
        self.assertEqual(a["reboot_requirement"], "required")

    @unittest.skipUnless(IS_WIN, "Restart Manager / 重启判定仅 Windows")
    def test_env_unknown_lowers_confidence(self):
        d = self._dir_with_files("envless")
        a = probe.assess(d, env={})
        self.assertEqual(a["availability_status"], "likely_available")
        self.assertEqual(a["confidence"], "low")
        self.assertTrue(any("环境体检不可用" in c for c in a["caveats"]))

    def test_write_probe_detects_writing_file(self):
        d = self._dir_with_files("writing", n=1)
        target = os.path.join(d, "f0.bin")
        stop = threading.Event()

        def writer():
            with open(target, "ab") as f:
                while not stop.is_set():
                    f.write(b"w" * 4096)
                    f.flush()
                    time.sleep(0.02)

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        try:
            changed = probe.write_probe([target], interval=0.3, limit=1)
            self.assertTrue(changed)
        finally:
            stop.set()
            t.join(timeout=3)

    def test_close_suggestion_never_kills(self):
        a = {"target_path": "C:\\x", "availability_status": "in_use",
             "blocking_processes": [{"pid": 1, "name": "Demo"}]}
        sugg = probe.close_suggestions([a])
        self.assertEqual(len(sugg), 1)
        self.assertIn("不要用脚本强杀", sugg[0]["suggestion"])
        self.assertIn("Demo", sugg[0]["suggestion"])
        self.assertNotIn("kill", dir(probe))

    def test_assess_reports_sampling_limit(self):
        d = self._dir_with_files("many", n=12)
        a = probe.assess(d, env=self.env_clean, max_files=3)
        self.assertTrue(any("采样达到上限" in c for c in a["caveats"]))


class InspectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_insp_")
        self.csv = os.path.join(self.tmp, "scan_C.csv")
        self.rows = [
            ("C:\\Data\\cache\\Code Cache\\a.bin", 50 * 1024 ** 2),
            ("C:\\Data\\cache\\Code Cache\\b.bin", 50 * 1024 ** 2),
            ("C:\\Data\\logs\\app.log", 10 * 1024 ** 2),
            ("C:\\Data\\db\\app.db", 300 * 1024 ** 2),
            ("C:\\Data\\big\\huge.iso", 900 * 1024 ** 2),
            ("C:\\Users\\me\\Documents\\report.docx", 20 * 1024 ** 2),
        ]
        write_csv(self.csv, self.rows, extra="malformed,line\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _budget(self, timeout=30):
        return inspector.Budget(timeout=timeout)

    def test_types_counts_and_hints(self):
        out = inspector.cmd_types([self.csv], self._budget(), top=10)
        self.assertEqual(out["total_files"], len(self.rows))
        self.assertEqual(out["total_bytes"], sum(s for _, s in self.rows))
        self.assertEqual(out["types"][0]["ext"], ".iso")
        self.assertEqual(out["types"][0]["hint"]["kind"], "archive")

    def test_big_respects_min_size(self):
        out = inspector.cmd_big([self.csv], self._budget(), min_mb=100, limit=10)
        paths = [f["path"] for f in out["files"]]
        self.assertIn("C:\\Data\\big\\huge.iso", paths)
        self.assertNotIn("C:\\Data\\logs\\app.log", paths)

    def test_userdata_marks_protected_dirs(self):
        out = inspector.cmd_userdata([self.csv], self._budget())
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["dirs"][0]["path"], "C:\\Users\\me\\Documents")
        self.assertIn("个人数据", out["dirs"][0]["reason"])

    def test_caches_marks_cache_dirs(self):
        out = inspector.cmd_caches([self.csv], self._budget())
        paths = [d["path"] for d in out["dirs"]]
        self.assertIn("C:\\Data\\cache\\Code Cache", paths)
        self.assertEqual(out["dirs"][0]["kind"], "safe_cache_basename")

    def test_tree_reports_subtree_and_depth(self):
        out = inspector.cmd_tree([self.csv], self._budget(), path="C:\\Data", depth=2,
                                 limit=20)
        self.assertGreater(out["subtree_bytes"], 0)
        paths = {c["path"]: c["depth"] for c in out["children"]}
        self.assertEqual(paths["C:\\Data\\cache"], 1)
        self.assertEqual(paths["C:\\Data\\cache\\Code Cache"], 2)

    def test_risk_flags_protected_and_cache(self):
        out = inspector.cmd_risk([self.csv], self._budget(),
                                 path="C:\\Users\\me", depth=2)
        by_path = {c["path"]: c for c in out["children"]}
        self.assertEqual(by_path["C:\\Users\\me\\Documents"]["risk"], "high")
        out2 = inspector.cmd_risk([self.csv], self._budget(), path="C:\\Data", depth=2)
        by2 = {c["path"]: c for c in out2["children"]}
        self.assertEqual(by2["C:\\Data\\cache\\Code Cache"]["risk"], "low")

    def test_inventory_does_not_resolve_paths_against_the_host(self):
        with patch.object(inspector.safety, "protected_reason", side_effect=AssertionError):
            for command in (inspector.cmd_types, inspector.cmd_big, inspector.cmd_caches,
                            inspector.cmd_userdata, inspector.cmd_all):
                command([self.csv], self._budget())
            risk = inspector.cmd_risk([self.csv], self._budget(), path=r"C:\Data")
        levels = {c["path"]: c["risk"] for c in risk["children"]}
        self.assertEqual(levels[r"C:\Data\cache\Code Cache"], "low")
        self.assertTrue(inspector.safety.inventory_reason(r"C:\Windows\Code Cache"))
        self.assertTrue(inspector.safety.inventory_reason("/System/Code Cache"))
        self.assertTrue(inspector.safety.inventory_reason("/Users/me/.ssh/Code Cache"))

    def test_live_risk_retains_local_repository_check(self):
        base = os.path.join(self.tmp, "project")
        os.makedirs(os.path.join(base, ".git"))
        child = os.path.join(base, "Code Cache")
        os.makedirs(child)
        write_csv(self.csv, [(os.path.join(child, "a.bin"), 1024)])
        result = inspector.cmd_risk([self.csv], self._budget(), path=base, live=True)
        self.assertEqual(result["children"][0]["risk"], "high")
        self.assertTrue(result["live_check"]["exists"])

    def test_all_is_single_pass(self):
        b = self._budget()
        out = inspector.cmd_all([self.csv], b, top=5, min_mb=10, limit=10)
        self.assertEqual(b.stats()["rows"], len(self.rows))
        self.assertEqual(b.stats()["malformed_rows"], 1)
        self.assertIn("只遍历清单一次", out["note"])
        self.assertEqual(out["types"]["total_files"], len(self.rows))

    def test_timeout_truncates_with_warning(self):
        b = inspector.Budget(timeout=1)
        b.started -= 10  # 让预算立即过期（timeout=0 表示不限制，所以不能直接用 0）
        out = inspector.cmd_types([self.csv], b, top=5)
        self.assertTrue(b.truncated)
        self.assertTrue(any("超时" in w for w in b.warnings))
        self.assertEqual(out["total_files"], 0)

    def test_missing_csv_is_warning_not_crash(self):
        b = self._budget()
        out = inspector.cmd_types([os.path.join(self.tmp, "nope.csv")], b, top=5)
        self.assertEqual(out["total_files"], 0)
        self.assertTrue(any("CSV 不存在" in w for w in b.warnings))

    def test_live_check_is_readonly(self):
        out = inspector.cmd_tree([self.csv], self._budget(), path=self.tmp, depth=1,
                                 live=True)
        self.assertIn("live_check", out)
        self.assertTrue(out["live_check"]["exists"])

    def test_cli_output_is_stable_json(self):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "inspector.py"),
                            "types", "--csv", self.csv, "--top", "3"],
                           capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(sorted(payload), ["command", "generated_at", "inputs", "limits",
                                           "mode", "result", "stats", "tool", "warnings"])
        self.assertEqual(payload["mode"], "inventory")
        self.assertEqual(payload["stats"]["malformed_rows"], 1)

    def test_denied_reads_scan_coverage(self):
        scan_json = os.path.join(self.tmp, "scan.json")
        with open(scan_json, "w", encoding="utf-8") as f:
            json.dump({"scan_id": "s1", "coverage": {"denied_dirs": 7, "complete": False,
                                                     "partial": True, "reused": False,
                                                     "drives_detail": [
                                                         {"drive": "C:", "denied": 7,
                                                          "status": "partial",
                                                          "errors": ["x"]}]}}, f)
        out = inspector.cmd_denied(scan_json, self._budget())
        self.assertEqual(out["denied_dirs"], 7)
        self.assertTrue(out["partial"])
        self.assertEqual(out["per_drive"][0]["drive"], "C:")


class RepoHygieneTests(unittest.TestCase):
    """防止 scripts/ 下的文件名遮蔽标准库（实测会让 dataclasses 直接崩）。"""

    STDLIB = ["inspect", "json", "csv", "os", "sys", "time", "math", "types", "logging",
              "http", "socket", "pathlib", "dataclasses", "statistics", "random", "io",
              "re", "shutil", "tempfile", "hashlib", "argparse", "subprocess",
              "threading", "queue", "uuid", "base64", "datetime", "collections",
              "itertools", "functools", "string", "struct", "ctypes", "signal", "glob",
              "platform", "traceback", "unittest", "email", "urllib", "zipfile", "gzip",
              "sqlite3", "pickle", "copy", "enum", "abc", "contextlib", "warnings",
              "weakref", "textwrap", "importlib", "site"]

    def test_scripts_do_not_shadow_stdlib(self):
        names = {os.path.splitext(f)[0] for f in os.listdir(SCRIPTS)
                 if f.endswith(".py")}
        clash = names & set(self.STDLIB)
        self.assertFalse(clash, "scripts/ 下的文件名遮蔽了标准库：%s" % clash)

    def test_dataclasses_still_importable_with_scripts_on_path(self):
        self.assertTrue(hasattr(contracts, "SpaceLedger"))


class DrilldownTests(unittest.TestCase):
    """drilldown 清单模式：depth>1 不能把父子目录重复算进总量。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_dd_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(self.root, "sub", "deep"))
        self.rows = [
            (os.path.join(self.root, "a.txt"), 100 * 1024),
            (os.path.join(self.root, "sub", "b.bin"), 200 * 1024),
            (os.path.join(self.root, "sub", "deep", "c.bin"), 300 * 1024),
        ]
        for p, sz in self.rows:
            with open(p, "wb") as f:
                f.write(b"x" * sz)
        self.csv = os.path.join(self.tmp, "scan_C.csv")
        write_csv(self.csv, self.rows)

    def _run(self, depth):
        import contextlib
        import io
        import drilldown
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            drilldown.drilldown_csv(self.root, [self.csv], min_kb=0, limit=50,
                                    depth=depth)
        return json.loads(buf.getvalue())

    def test_depth1_totals_and_children(self):
        out = self._run(1)
        self.assertEqual(out["mode"], "inventory")
        self.assertEqual(out["total_visible_kb"], 600)
        names = {c["name"]: c["size_kb"] for c in out["children"]}
        self.assertEqual(names["a.txt"], 100)
        self.assertEqual(names["sub"], 500)

    def test_depth2_does_not_double_count_total(self):
        out = self._run(2)
        self.assertEqual(out["total_visible_kb"], 600)
        names = {c["name"]: c["size_kb"] for c in out["children"]}
        self.assertEqual(names["sub"], 500)
        self.assertEqual(names[os.path.join("sub", "deep")], 300)
        # 子项之和大于总量是允许的（不同层级），但总量必须等于一级之和
        self.assertEqual(sum(names.values()), 900)


if __name__ == "__main__":
    unittest.main()
