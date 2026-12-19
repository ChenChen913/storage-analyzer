# -*- coding: utf-8 -*-
"""阶段 D 报告能力测试：report_model 归一化 + 模板渲染。

覆盖：
- 双维度（清理性质 × 执行状态）不合并
- 空间账本互斥、红档不计入候选
- 「实际释放」必须经过复扫验证
- 时间基准分开记录
- 模板在最小 DOM 桩上能渲染出新区块（需要 node，缺失则跳过）
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import contracts  # noqa: E402
import report_model  # noqa: E402
from report_util import json_for_script  # noqa: E402

TEMPLATE = os.path.join(ROOT, "assets", "report_template.html")
NODE = shutil.which("node")


def sample_analysis():
    return {
        "generated_at": "2026-12-10 12:00:00",
        "scan_seconds": 12.5,
        "system": {"os": "Windows 11", "build": "22631", "arch": "x64", "user": "me",
                   "home": "C:\\Users\\me", "filesystem": "NTFS", "disk_name": "C:",
                   "disk_total": "1 TB", "disk_used": "800 GB", "disk_free": "200 GB",
                   "purgeable": "10 GB"},
        "top5": [{"rank": 1, "tier": "green", "size": "约 12.3 GB", "type": "缓存",
                  "name": "Chrome 缓存", "path": "C:\\cache\\chrome", "note": ""}],
        "green": [{"name": "Chrome 缓存", "path": "C:\\cache\\chrome",
                   "size_estimate": "约 12.3 GB", "kill_processes": ["chrome"],
                   "trash_paths": ["C:\\cache\\chrome\\Code Cache"],
                   "commands": [{"label": "手动", "cmd": "echo hi"}]}],
        "yellow": [{"name": "下载目录", "path": "C:\\Users\\me\\Downloads", "size": "30 GB",
                    "content_profile": "混合", "why_manual": "含用户文件",
                    "disposal": "人工确认", "risk": "可能误删"}],
        "red": [{"name": "微信数据", "path": "C:\\Users\\me\\Documents\\WeChat Files",
                 "size": "50 GB", "why_keep": "聊天记录", "indirect_release": "应用内清理",
                 "auto_reclaim": "", "app_paths": ["C:\\Users\\me\\Documents\\WeChat Files"]}],
        "denied": ["C:\\Windows\\System32\\config"],
        "summary": {"overview": "总览", "tier_stats": {"green": "12.3 GB", "yellow": "30 GB",
                                                       "red": "50 GB"},
                    "priority": ["先清缓存"], "long_term": ["卸载不用的软件"]},
    }


def probe_payload():
    return {"assessed_at": "2026-12-10 12:05:00", "assessments": [
        {"target_path": "C:\\cache\\chrome", "availability_status": "in_use",
         "confidence": "high", "permission_status": "ok",
         "blocking_processes": [{"pid": 1, "name": "chrome"}],
         "caveats": ["检测到 1 个进程持有文件"]}]}


class ReportModelTests(unittest.TestCase):
    def test_default_exec_status_is_unknown_not_safe(self):
        data, warnings = report_model.normalize(sample_analysis())
        for tier in ("green", "yellow", "red"):
            for it in data[tier]:
                self.assertEqual(it["exec_status"], "unknown")
                self.assertTrue(it["exec_caveats"])
        self.assertEqual(warnings, [])

    def test_nature_and_status_are_separate_fields(self):
        data, _ = report_model.normalize(sample_analysis())
        it = data["green"][0]
        self.assertEqual(it["tier"], "green")
        self.assertIn(it["exec_status"], contracts.EXEC_STATUS)
        self.assertNotIn(it["exec_status"], contracts.NATURE)

    def test_json_for_script_neutralizes_injection(self):
        """文件名里的 </script> 不能提前闭合脚本；U+2028 不能当换行。"""
        raw = {"path": "</script><script>alert(1)</script>",
               "name": "a\u2028b\u2029c"}
        s = json_for_script(raw)
        self.assertNotIn("</script>", s)
        self.assertIn("<\\/script>", s)
        self.assertNotIn("\u2028", s)
        self.assertNotIn("\u2029", s)

    def test_ledger_buckets_are_exclusive_and_exclude_red(self):
        data, _ = report_model.normalize(sample_analysis())
        led = data["ledger"]
        self.assertEqual(led["errors"], [])
        total = led["candidate_total"]["value"]
        bucket_sum = sum(led["buckets"][k]["value"] for k in contracts.EXEC_STATUS)
        self.assertEqual(bucket_sum, total)
        # 红档 50 GB 不计入候选（候选 = 12.3 + 30 GB）
        self.assertEqual(led["not_recommended_total"]["value"], 50 * 2 ** 30)
        self.assertLess(total, 50 * 2 ** 30)
        self.assertEqual(led["by_nature"]["red"]["value"], 50 * 2 ** 30)

    def test_duplicate_path_is_counted_once(self):
        """同一路径在绿灯与黄灯各列一次时，不能重复计入候选总量。"""
        d = sample_analysis()
        p = d["green"][0]["path"]
        d["yellow"][0]["trash_paths"] = [p]
        d["yellow"][0]["path"] = p
        d["yellow"][0]["size"] = "5 GB"
        data, warnings = report_model.normalize(d)
        led = data["ledger"]
        self.assertTrue(any("重复" in e for e in led["errors"]))
        self.assertTrue(any("重复" in w for w in warnings))
        self.assertEqual(led["items"], 0)
        self.assertEqual(led["pending_count"], 2)
        self.assertEqual(led["candidate_total"]["value"], 0)

    def test_ledger_permutations_and_conflicts(self):
        from itertools import permutations
        a = {"path": r"C:\cache", "size_bytes": 8192}
        b = {"path": r"C:\cache\sub", "size_bytes": 4096}
        c = {"path": r"C:\cache-old", "size_bytes": 600}
        for order in permutations([a,b,c]):
            data, warnings = report_model.normalize({"green": [dict(x) for x in order]})
            ledger = data["ledger"]
            self.assertTrue(warnings)
            self.assertEqual(ledger["candidate_total"]["value"], 8792)
            self.assertEqual(ledger["by_nature"]["green"]["value"], 8792)
            self.assertEqual(sum(x["value"] for x in ledger["buckets"].values()), 8792)
            self.assertEqual(ledger["items"], 2)
        for tier, child in [("red", b), ("yellow", b), ("green",dict(b,exec_status="in_use")),
                            ("green",dict(a,size_bytes=42)), ("green",dict(b,size_bytes=9000))]:
            d = {"green":[dict(a)]}
            d.setdefault(tier, []).append(dict(child))
            data, warnings = report_model.normalize(d)
            self.assertTrue(warnings)
            self.assertEqual(data["ledger"]["items"], 0)
            self.assertGreater(data["ledger"]["pending_count"], 0)

    def test_old_double_counted_rescan_is_not_verified(self):
        rows = [{"path": p, "before_bytes": 4096, "after_bytes": 0}
                for p in ("/cache", "/cache/sub")]
        ba = {"verification_status":"verified_by_rescan", "items":rows, "actual_released_bytes":8192}
        data, _ = report_model.normalize({"before_after":ba})
        self.assertEqual(data["before_after"]["verification_status"], "failed")
        self.assertNotIn("actual_released_bytes", data["before_after"])

    def test_verification_requires_rows(self):
        for ba in ({}, {"actual_released_bytes": 10}, {"actual_released_bytes": 0, "failed_paths":["x"]}):
            ba["verification_status"] = "verified_by_rescan"
            data, _ = report_model.normalize({"before_after":ba})
            self.assertNotIn("actual_released_bytes", data["before_after"])

    def test_overlapping_parent_and_child_counted_once(self):
        """父目录与子目录同时入账时只能算一次，否则候选总量虚增。"""
        led = contracts.SpaceLedger(scope="测试")
        self.assertTrue(led.add(contracts.SpaceItem(
            "C:\\cache", "green", "likely_available", 100)))
        self.assertFalse(led.add(contracts.SpaceItem(
            "C:\\cache\\sub", "green", "likely_available", 40)))
        self.assertEqual(led.totals()["candidate_total"]["value"], 100)
        self.assertTrue(any("父子重叠" in e for e in led.errors))

    def test_child_before_parent_is_also_deduped(self):
        led = contracts.SpaceLedger(scope="测试")
        self.assertTrue(led.add(contracts.SpaceItem(
            "C:\\cache\\sub", "green", "likely_available", 40)))
        self.assertFalse(led.add(contracts.SpaceItem(
            "C:\\cache", "green", "likely_available", 100)))
        self.assertEqual(led.totals()["candidate_total"]["value"], 40)

    def test_sibling_prefix_is_not_overlap(self):
        """C:\\a 与 C:\\ab 是兄弟，不是父子，不能误判。"""
        led = contracts.SpaceLedger(scope="测试")
        self.assertTrue(led.add(contracts.SpaceItem(
            "C:\\a", "green", "likely_available", 10)))
        self.assertTrue(led.add(contracts.SpaceItem(
            "C:\\ab", "green", "likely_available", 20)))
        self.assertEqual(led.totals()["candidate_total"]["value"], 30)

    def test_scan_coverage_is_separate_from_permission_bucket(self):
        """扫描盲区不能被写成 permission_blocked=0 或 0 字节。"""
        scan = {"scan_id": "s-cov", "scan_finished_at": "2026-12-10 11:58:00",
                "coverage": {"method": "wiztree", "complete": False,
                             "partial": True, "limited": True, "suspect": False,
                             "files_scanned": 123, "drives": ["C:\\"],
                             "denied_dirs": 0, "wiztree_admin": False,
                             "caveats": ["普通权限导出，受保护目录可能漏计"]}}
        data, _ = report_model.normalize(sample_analysis(), scan=scan)
        led = data["ledger"]
        cov = led["coverage"]
        self.assertEqual(cov["status"], "limited")
        self.assertFalse(cov["complete"])
        self.assertFalse(cov["wiztree_admin"])
        self.assertIsNone(cov["denied_dirs"])
        self.assertEqual(cov["caveats"], ["普通权限导出，受保护目录可能漏计"])
        self.assertIn("不是 0", cov["note"])
        # 候选路径本身没有权限问题，permission_blocked 仍可为 0；
        # 它不能被拿来代表扫描盲区。
        self.assertEqual(led["buckets"]["permission_blocked"]["value"], 0)
        self.assertNotIn("blind_spot_bytes", cov)

    def test_coverage_counts_only_measured_denials(self):
        cov = {"complete": True, "method": "walk", "drives_detail": [
            {"drive": "C:", "source": "walk", "denied": 0}]}
        self.assertEqual(report_model.build_coverage({"coverage": cov})["denied_dirs"], 0)
        cov["drives_detail"].append({"drive": "D:", "source": "wiztree", "denied": 0,
                                     "limited": True})
        result = report_model.build_coverage({"coverage": cov})
        self.assertIsNone(result["denied_dirs"])
        self.assertFalse(result["complete"])
        cov["drives_detail"][0]["denied"] = 3
        self.assertEqual(report_model.build_coverage({"coverage": cov})["denied_dirs"], 3)
        self.assertIsNone(report_model.build_coverage({"coverage": {"method": "csv"}})["denied_dirs"])

    def test_scan_coverage_unknown_without_scan(self):
        data, _ = report_model.normalize(sample_analysis())
        cov = data["ledger"]["coverage"]
        self.assertEqual(cov["status"], "unknown")
        self.assertFalse(cov["complete"])
        self.assertIsNone(cov["files_scanned"])
        self.assertTrue(cov["caveats"])

    def test_scan_coverage_complete_after_admin_scan(self):
        scan = {"scan_id": "s-admin", "scan_finished_at": "2026-12-10 11:58:00",
                "coverage": {"method": "wiztree", "complete": True,
                             "partial": False, "limited": False, "suspect": False,
                             "files_scanned": 456, "drives": ["C:\\", "D:\\"],
                             "denied_dirs": 0, "wiztree_admin": True,
                             "caveats": []}}
        data, _ = report_model.normalize(sample_analysis(), scan=scan)
        cov = data["ledger"]["coverage"]
        self.assertEqual(cov["status"], "complete")
        self.assertTrue(cov["complete"])
        self.assertTrue(cov["wiztree_admin"])
        self.assertEqual(cov["files_scanned"], 456)

    def test_ledger_uses_scan_finish_time_when_available(self):
        scan = {"scan_id": "s-9", "scan_finished_at": "2026-12-10 11:58:00"}
        data, _ = report_model.normalize(sample_analysis(), scan=scan)
        self.assertEqual(data["ledger"]["measured_at"], "2026-12-10 11:58:00")
        self.assertEqual(data["ledger"]["candidate_total"]["measured_at"],
                         "2026-12-10 11:58:00")

    def test_string_size_is_marked_as_estimate(self):
        data, _ = report_model.normalize(sample_analysis())
        it = data["green"][0]
        self.assertTrue(it["is_estimate"])
        self.assertEqual(it["confidence"], "low")
        self.assertIn("字符串估算", it["source"])

    def test_explicit_size_bytes_is_not_estimate(self):
        d = sample_analysis()
        d["green"][0]["size_bytes"] = 12345678
        d["green"][0]["is_estimate"] = False
        data, _ = report_model.normalize(d)
        it = data["green"][0]
        self.assertEqual(it["size_bytes"], 12345678)
        self.assertFalse(it["is_estimate"])

    def test_unparsable_size_is_excluded_with_warning(self):
        d = sample_analysis()
        d["green"][0].pop("size_estimate")
        d["green"][0]["size"] = "说不清"
        data, warnings = report_model.normalize(d)
        self.assertIsNone(data["green"][0]["size_bytes"])
        self.assertTrue(any("无法解析大小" in w for w in warnings))

    def test_probe_result_is_bound_to_item(self):
        data, _ = report_model.normalize(sample_analysis(), probe=probe_payload())
        it = data["green"][0]
        self.assertEqual(it["exec_status"], "in_use")
        self.assertEqual(it["exec_confidence"], "high")
        self.assertTrue(it["needs_close_app"])
        self.assertEqual(it["blocking_processes"][0]["name"], "chrome")

    def test_probe_on_ancestor_dir_binds_to_child(self):
        d = sample_analysis()
        d["green"][0]["path"] = "C:\\cache\\chrome\\Code Cache"
        data, _ = report_model.normalize(d, probe=probe_payload())
        self.assertEqual(data["green"][0]["exec_status"], "in_use")

    def test_no_actual_released_without_rescan(self):
        d = sample_analysis()
        d["before_after"] = {"executed_at": "2026-12-10 12:10:00",
                             "actual_released_bytes": 999,
                             "verification_status": "unverified"}
        data, warnings = report_model.normalize(d)
        ba = data["before_after"]
        self.assertNotIn("actual_released_bytes", ba)
        self.assertIn("未复扫验证", ba["actual_released_note"])
        self.assertTrue(any("未经复扫验证" in w for w in warnings))

    def test_verified_before_after_keeps_released(self):
        d = sample_analysis()
        d["before_after"] = {"executed_at": "2026-12-10 12:10:00",
                             "rescan_at": "2026-12-10 12:20:00",
                             "verification_status": "verified_by_rescan",
                             "actual_released_bytes": 4096,
                             "disk_used_before": "800 GB", "disk_used_after": "799.9 GB",
                             "failed_paths": [], "remaining_paths": [],
                             "regenerated_paths": ["C:\\cache\\chrome"],
                             "items": [{"path": "C:\\cache\\chrome", "before_bytes": 8192,
                                        "after_bytes": 4096, "delta_bytes": 4096}]}
        data, _ = report_model.normalize(d)
        ba = data["before_after"]
        self.assertEqual(ba["actual_released_bytes"], 4096)
        self.assertEqual(ba["verification_status"], "verified_by_rescan")
        self.assertEqual(ba["items"][0]["delta_bytes"], 4096)

    def test_times_are_recorded_separately(self):
        scan = {"scan_id": "s-1", "scan_started_at": "2026-12-10 11:50:00",
                "scan_finished_at": "2026-12-10 11:58:00"}
        env = {"captured_at": "2026-12-10 11:49:00"}
        data, _ = report_model.normalize(sample_analysis(), scan=scan, env=env,
                                         probe=probe_payload())
        t = data["times"]
        self.assertEqual(t["scan_id"], "s-1")
        self.assertEqual(t["scan_started_at"], "2026-12-10 11:50:00")
        self.assertEqual(t["env_captured_at"], "2026-12-10 11:49:00")
        self.assertEqual(t["probe_assessed_at"], "2026-12-10 12:05:00")
        self.assertEqual(t["report_generated_at"], "2026-12-10 12:00:00")
        self.assertEqual(t["cleanup_executed_at"], "")   # 没执行就是空，不拿别的顶替
        self.assertEqual(t["rescan_at"], "")

    def test_measurement_fields_are_all_present(self):
        data, _ = report_model.normalize(sample_analysis())
        m = data["ledger"]["candidate_total"]
        for k in ("value", "unit", "measured_at", "source", "scope", "confidence",
                  "is_estimate"):
            self.assertIn(k, m)

    def test_recommended_action_defaults_by_tier_and_status(self):
        d = sample_analysis()
        d["green"][0]["exec_status"] = "pending_restart"
        data, _ = report_model.normalize(d)
        self.assertIn("重启", data["green"][0]["recommended_action"])
        self.assertTrue(data["green"][0]["needs_reboot"])
        self.assertIn("不建议", data["red"][0]["recommended_action"])

    def test_cli_writes_normalized_json(self):
        tmp = tempfile.mkdtemp(prefix="sa_rm_")
        try:
            src = os.path.join(tmp, "a.json")
            out = os.path.join(tmp, "n.json")
            with open(src, "w", encoding="utf-8") as f:
                json.dump(sample_analysis(), f, ensure_ascii=False)
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "report_model.py"),
                                src, "--out", out],
                               capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as f:
                data = json.load(f)
            self.assertIn("ledger", data)
            self.assertIn("times", data)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ReportRenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_rep_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, *options):
        src = os.path.join(self.tmp, "analysis.json")
        out = os.path.join(self.tmp, "report.html")
        with open(src, "w", encoding="utf-8") as f:
            json.dump(sample_analysis(), f, ensure_ascii=False)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "build_report.py"),
                            src, out, "--no-history", *options],
                           capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, encoding="utf-8") as f:
            return f.read()

    def test_default_standalone_v4(self):
        html = self._build()
        self.assertIn('name="storage-report" content="v4"', html)
        for marker in ("__REPORT_DATA__", "__DELETE_CONFIG__", "buildGallery", "localDevice",
                       "模拟", "grant_endpoint", "data-classic="):
            self.assertNotIn(marker, html)

    def test_build_report_emits_new_blocks(self):
        html = self._build("--template", "classic")
        self.assertIn("空间账本", html)
        self.assertIn("扫描覆盖", html)
        self.assertIn("时间基准", html)
        self.assertIn("执行状态与可信度", html)
        self.assertIn("renderLedger", html)
        self.assertNotIn("__REPORT_DATA__", html)

    def test_static_report_has_no_delete_config(self):
        html = self._build("--template", "classic")
        self.assertIn("const DELETE = null;", html)

    @unittest.skipUnless(NODE, "需要 node 才能在 DOM 桩上跑模板脚本")
    def test_template_script_renders_without_error(self):
        data, _ = report_model.normalize(sample_analysis(), probe=probe_payload())
        data_path = os.path.join(self.tmp, "data.json")
        with open(data_path, "w", encoding="utf-8") as f:
            f.write(json_for_script(data))
        for template in (TEMPLATE, os.path.join(ROOT, "assets", "report_v4.html")):
            with self.subTest(template=template):
                r = subprocess.run([NODE, os.path.join(ROOT, "tests", "render_smoke.cjs"),
                                    template, data_path],
                                   capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("RENDER_OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
