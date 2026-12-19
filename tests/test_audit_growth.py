# -*- coding: utf-8 -*-
"""阶段 D 历史能力测试：audit（自适应审计）与 growth（增长监测）。

覆盖：
- 三档审计的判据不只看时间（清单变化率、新增目录、新应用、覆盖不完整、档案损坏、近期清理）
- 用户可强制指定审计强度，且每次扫描仍要求独立 scan_id 与 coverage
- 增长监测：样本不足不编造速度、清理后复发识别、缓存复发、下载目录大文件
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import audit  # noqa: E402
import growth  # noqa: E402
import registry  # noqa: E402

GB = 2 ** 30
MB = 2 ** 20


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        for p, sz in rows:
            f.write('"%s",%d\n' % (p, sz))


def base_signals(**kw):
    s = {
        "rows": 100000, "bytes": 500 * GB, "prev_rows": 100000, "prev_bytes": 500 * GB,
        "change_rate_rows": 0.01, "change_rate_bytes": 0.01,
        "inventory_mismatch": None, "apps": ["Chrome"], "new_apps": [],
        "days_since_full_audit": 1.0, "recent_cleanup": False,
        "recent_cleanup_note": "", "last_coverage_complete": True,
        "last_coverage_status": "complete", "registry_corrupt": False,
        "registry": {"known_dirs": 100, "unclassified": 5, "deleted": 2,
                     "new_dirs": 1, "big_growth_bytes": 0},
        "scan_id": "s-1",
    }
    s.update(kw)
    return s


class AuditDecideTests(unittest.TestCase):
    def test_light_when_stable(self):
        mode, reasons = audit.decide(base_signals())
        self.assertEqual(mode, "light")
        self.assertTrue(reasons)

    def test_force_wins(self):
        for m in ("light", "standard", "full"):
            mode, reasons = audit.decide(base_signals(registry_corrupt=True), force=m)
            self.assertEqual(mode, m)
            self.assertIn("用户强制", reasons[0])

    def test_first_run_is_full(self):
        mode, reasons = audit.decide(base_signals(days_since_full_audit=None))
        self.assertEqual(mode, "full")
        self.assertTrue(any("没有完整审计记录" in r for r in reasons))

    def test_stale_registry_forces_full(self):
        mode, _ = audit.decide(base_signals(days_since_full_audit=45))
        self.assertEqual(mode, "full")

    def test_big_change_rate_forces_full(self):
        mode, reasons = audit.decide(base_signals(change_rate_rows=0.55))
        self.assertEqual(mode, "full")
        self.assertTrue(any("变化率" in r for r in reasons))

    def test_many_new_apps_forces_full(self):
        mode, _ = audit.decide(base_signals(new_apps=["A", "B", "C"]))
        self.assertEqual(mode, "full")

    def test_incomplete_coverage_blocks_light(self):
        mode, reasons = audit.decide(base_signals(last_coverage_complete=False,
                                                  last_coverage_status="partial"))
        self.assertEqual(mode, "full")
        self.assertTrue(any("覆盖不完整" in r for r in reasons))

    def test_corrupt_registry_forces_full(self):
        mode, _ = audit.decide(base_signals(registry_corrupt=True))
        self.assertEqual(mode, "full")

    def test_recent_cleanup_forces_standard_not_light(self):
        mode, reasons = audit.decide(base_signals(recent_cleanup=True,
                                                  recent_cleanup_note="刚刚清理过"))
        self.assertEqual(mode, "standard")
        self.assertTrue(any("清理" in r for r in reasons))

    def test_new_app_forces_standard(self):
        mode, _ = audit.decide(base_signals(new_apps=["Trae"]))
        self.assertEqual(mode, "standard")

    def test_inventory_mismatch_is_suspect(self):
        mode, reasons = audit.decide(base_signals(inventory_mismatch=0.20))
        self.assertEqual(mode, "full")
        self.assertTrue(any("不一致" in r for r in reasons))

    def test_unclassified_dirs_block_light(self):
        mode, _ = audit.decide(base_signals(
            registry={"known_dirs": 100, "unclassified": 50, "deleted": 0,
                      "new_dirs": 0, "big_growth_bytes": 0}))
        self.assertEqual(mode, "standard")

    def test_huge_big_dir_growth_forces_full(self):
        mode, reasons = audit.decide(base_signals(
            registry={"known_dirs": 100, "unclassified": 0, "deleted": 0,
                      "new_dirs": 0, "big_growth_bytes": 200 * GB}))
        self.assertEqual(mode, "full")
        self.assertTrue(any("累计增长" in r for r in reasons))


class AuditStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_audit_")
        self._saved = (audit.STATE_DIR, audit.AUDIT_STATE, audit.REG_FILE, audit.AUDIT_LOG)
        audit.STATE_DIR = self.tmp
        audit.AUDIT_STATE = os.path.join(self.tmp, "audit_state.json")
        audit.REG_FILE = os.path.join(self.tmp, "registry.json")
        audit.AUDIT_LOG = os.path.join(self.tmp, "audit.jsonl")
        self.csv = os.path.join(self.tmp, "scan_C.csv")

    def tearDown(self):
        (audit.STATE_DIR, audit.AUDIT_STATE, audit.REG_FILE,
         audit.AUDIT_LOG) = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_commit_full_sets_timestamp_and_commit_standard_does_not(self):
        write_csv(self.csv, [("C:\\a\\f%d.bin" % i, 1024) for i in range(10)])
        st = audit.commit("full", scan={"scan_id": "s-1"}, csvs=[self.csv])
        first = st["last_full_audit_at"]
        self.assertTrue(first)
        audit.commit("standard", csvs=[self.csv])
        st2 = audit.load_state()
        self.assertEqual(st2["last_full_audit_at"], first)
        self.assertEqual(st2["last_mode"], "standard")
        self.assertEqual(len(st2["history"]), 2)

    def test_commit_records_scan_snapshot(self):
        write_csv(self.csv, [("C:\\a\\f.bin", 5)])
        audit.commit("standard", scan={"scan_id": "s-9", "coverage": {"complete": True}},
                     csvs=[self.csv])
        st = audit.load_state()
        self.assertEqual(st["last_scan"]["scan_id"], "s-9")
        self.assertEqual(st["last_scan"]["rows"], 1)

    def test_plan_contains_must_do_rules(self):
        write_csv(self.csv, [("C:\\a\\f.bin", 5)])
        plan = audit.build_plan([self.csv], scan={"scan_id": "s-1",
                                                 "coverage": {"complete": True}})
        self.assertEqual(plan["mode"], "full")   # 首次无记录
        self.assertTrue(any("独立生成 scan_id" in m for m in plan["must_do"]))
        self.assertTrue(any("过期清单" in m for m in plan["must_do"]))
        self.assertIn("signals", plan)

    def test_plan_light_has_skips(self):
        write_csv(self.csv, [("C:\\a\\f.bin", 5)])
        audit.save_state({"version": 1,
                          "last_full_audit_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "last_run_at": "", "last_mode": "full",
                          "last_scan": {"rows": 1, "bytes": 5}, "known_apps": [],
                          "history": []})
        plan = audit.build_plan([self.csv], scan={"scan_id": "s-2",
                                                 "coverage": {"complete": True}})
        self.assertEqual(plan["mode"], "light")
        self.assertTrue(plan["skips"])
        self.assertIn("registry.json", audit.REG_FILE)

    def test_recent_cleanup_detected_from_audit_log(self):
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(audit.AUDIT_LOG, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now, "mode": "trash", "path": "C:\\x", "ok": True}) + "\n")
        found, note = audit._recent_cleanup()
        self.assertTrue(found, note)

    def test_mismatch_between_scan_and_csv_is_suspect(self):
        write_csv(self.csv, [("C:\\a\\f%d.bin" % i, 1) for i in range(10)])
        sig = audit.collect_signals([self.csv], scan={
            "scan_id": "s-1", "file_inventory": {"rows": 100},
            "coverage": {"complete": True}})
        self.assertEqual(sig["last_coverage_status"], "suspect")
        self.assertGreater(sig["inventory_mismatch"], 0.05)


class RegistrySampleTests(unittest.TestCase):
    def test_normalize_keeps_only_valid_history(self):
        reg = registry.normalize_reg({"dirs": {"C:\\a": {"size": 10, "history": [
            {"at": "t", "ts": 1, "size": 5}, {"bad": True}, "junk"]}}})
        hist = reg["dirs"]["C:\\a"]["history"]
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["size"], 5)

    def test_append_sample_caps_and_dedupes(self):
        ent = {}
        now = time.time()
        for i in range(registry.HISTORY_KEEP + 10):
            registry._append_sample(ent, i * 100, "t", now - 100000 + i * 5000)
        self.assertEqual(len(ent["history"]), registry.HISTORY_KEEP)
        self.assertEqual(ent["history"][-1]["size"], (registry.HISTORY_KEEP + 9) * 100)

    def test_append_sample_dedupes_same_size_within_a_day(self):
        ent = {}
        now = time.time()
        registry._append_sample(ent, 100, "t1", now)
        registry._append_sample(ent, 100, "t2", now + 60)
        self.assertEqual(len(ent["history"]), 1)
        registry._append_sample(ent, 100, "t3", now + registry.SAMPLE_MIN_INTERVAL + 1)
        self.assertEqual(len(ent["history"]), 2)


class GrowthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_growth_")
        self.csv = os.path.join(self.tmp, "scan_C.csv")
        self.log = os.path.join(self.tmp, "audit.jsonl")
        now = time.time()

        def samples(pairs):
            return [{"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)),
                     "ts": int(t), "size": s} for t, s in pairs]

        self.reg = {"dirs": {
            "C:\\Users\\me\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Cache": {
                "size": 9 * GB, "tier": "green",
                "history": samples([(now - 7 * 86400, 1 * GB), (now, 9 * GB)])},
            "C:\\Users\\me\\AppData\\Local\\Temp\\logs": {
                "size": 3 * GB,
                "history": samples([(now - 7 * 86400, 2 * GB), (now, 3 * GB)])},
            "C:\\Users\\me\\AppData\\Roaming\\npm-cache": {
                "size": 20 * GB,
                "history": samples([(now - 30 * 86400, 8 * GB), (now, 20 * GB)])},
            "C:\\one-sample": {"size": 5 * GB,
                               "history": samples([(now, 5 * GB)])},
            "C:\\deleted": {"size": 1 * GB, "deleted": True,
                            "history": samples([(now - 86400, 1 * GB), (now, 1 * GB)])},
        }}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_growth_of_needs_two_samples(self):
        self.assertIsNone(growth.growth_of({"history": [{"ts": 1, "size": 10}]}, 7))
        self.assertIsNone(growth.growth_of({}, 7))

    def test_growth_rate_uses_window(self):
        g = growth.growth_of(self.reg["dirs"][
            "C:\\Users\\me\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Cache"], 7)
        self.assertGreaterEqual(g["delta_bytes"], 7 * GB)
        self.assertAlmostEqual(g["span_days"], 7.0, places=1)
        self.assertGreater(g["bytes_per_day"], 0)

    def test_analysis_finds_growth_and_npm_30d(self):
        out = growth.analyze(registry=self.reg, csvs=[], events={}, window_days=7)
        paths = [g["path"] for g in out["growing"]]
        self.assertNotIn("C:\\one-sample", paths)       # 单样本不进（growth_of 返回 None）
        self.assertIn("C:\\Users\\me\\AppData\\Roaming\\npm-cache", paths)
        self.assertNotIn("C:\\deleted", paths)          # 已标记删除不算
        kinds = {s["kind"] for s in out["suggestions"]}
        self.assertIn("app_growth", kinds)
        self.assertTrue(any("npm" in s["text"] for s in out["suggestions"]))

    def test_regrowth_after_cleanup_detected(self):
        now = time.time()
        cache = "C:\\cache\\Code Cache"
        self.reg["dirs"][cache] = {
            "size": 6 * GB,
            "history": [{"at": "x", "ts": int(now - 3 * 86400), "size": 100 * MB},
                        {"at": "y", "ts": int(now), "size": 6 * GB}]}
        events = {growth._norm(cache): {"ts": now - 2 * 86400,
                                        "at": "2026-12-08 10:00:00", "mode": "trash"}}
        out = growth.analyze(registry=self.reg, csvs=[], events=events, window_days=7)
        self.assertFalse(out["regrowth_after_cleanup"])
        self.assertEqual(out["post_event_observations"][0]["status"], "missing_rescan")
        self.reg["dirs"][cache]["scope_key"] = "s"
        events[growth._norm(cache)].update(event_id="a", scope_key="s", before_bytes=100 * MB,
            taken_us=int((now - 3 * 86400) * 1e6), verified_us=int((now - 86400) * 1e6),
            verification_status="verified_by_rescan", after_bytes=0)
        out = growth.analyze(registry=self.reg, csvs=[], events=events)
        rg = [r for r in out["regrowth_after_cleanup"] if r["path"] == cache]
        self.assertTrue(rg, out["regrowth_after_cleanup"])
        self.assertTrue(rg[0]["is_cache"])
        self.assertTrue(any(s["kind"] == "cache_recurrence" for s in out["suggestions"]))

    def test_no_history_warns_instead_of_faking(self):
        out = growth.analyze(registry={"dirs": {"C:\\x": {"size": 5 * GB, "history": []}}},
                            csvs=[], events={})
        self.assertEqual(out["stats"]["dirs_with_history"], 0)
        self.assertTrue(any("足够的大小样本" in w for w in out["warnings"]))
        self.assertEqual(out["growing"], [])

    def test_downloads_big_files_from_csv(self):
        write_csv(self.csv, [("C:\\Users\\me\\Downloads\\movie.iso", 3 * GB),
                             ("C:\\Users\\me\\Downloads\\small.txt", 10),
                             ("C:\\other\\huge.iso", 5 * GB)])
        out = growth.analyze(registry={}, csvs=[self.csv], events={})
        kinds = {s["kind"] for s in out["suggestions"]}
        self.assertIn("downloads_big_files", kinds)
        sug = [s for s in out["suggestions"] if s["kind"] == "downloads_big_files"][0]
        self.assertEqual(sug["confidence"], "low")

    def test_load_cleanup_events_reads_jsonl_safely(self):
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(self.log, "w", encoding="utf-8") as f:
            f.write("{坏行\n")
            f.write(json.dumps({"ts": now, "mode": "rm", "path": "C:\\a", "ok": True}) + "\n")
            f.write(json.dumps({"ts": now, "mode": "rm", "path": "C:\\b", "ok": False}) + "\n")
            f.write(json.dumps({"ts": now, "mode": "rm", "action": "batch",
                                "path": "C:\\c", "ok": True}) + "\n")
        ev = growth.load_cleanup_events(self.log)
        self.assertIn(growth._norm("C:\\a"), ev)
        self.assertNotIn(growth._norm("C:\\b"), ev)
        self.assertNotIn(growth._norm("C:\\c"), ev)


if __name__ == "__main__":
    unittest.main()
