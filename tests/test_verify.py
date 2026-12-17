# -*- coding: utf-8 -*-
"""verify.py 测试：清理前后测量与验证。

约束：只在临时目录里造数据，用真实文件系统测量，但不删除用户任何文件。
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

import verify  # noqa: E402

IS_WIN = sys.platform.startswith("win")


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_verify_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, name, files):
        d = os.path.join(self.tmp, name)
        os.makedirs(d, exist_ok=True)
        for fn, size in files:
            p = os.path.join(d, fn)
            os.makedirs(os.path.dirname(p), exist_ok=True) if os.path.dirname(p) != d else None
            with open(p, "wb") as f:
                f.write(b"x" * size)
        return d

    def test_distinct_roots_and_subset(self):
        a = self._make("cache", [(os.path.join("sub", "x"), 4096)])
        b = os.path.join(a, "sub")
        c = self._make("cache-old", [("y", 600)])
        snapshots = [verify.snapshot(paths) for paths in
                     ([a, b], [b, a], [a, a + os.sep, b], [b, c, a])]
        self.assertEqual([s["total_bytes"] for s in snapshots], [4096]*3 + [4696])
        shutil.rmtree(a)
        shutil.rmtree(c)
        for snap in snapshots:
            snap["total_bytes"] = 999999  # do not trust old aggregate
            result = verify.compare(snap)
            self.assertEqual(result["actual_released_bytes"], 4696 if snap is snapshots[-1] else 4096)
            self.assertEqual(result["actual_released_allocated_bytes"], snap["total_allocated_bytes"])
            self.assertEqual(verify.compare(snap, [b, b])["actual_released_bytes"], 4096)

    def test_missing_or_bad_evidence(self):
        from unittest.mock import patch
        a = self._make("a", [("x", 10)])
        snap = verify.snapshot([a])
        for bad, status in [({}, "unverified"), ({"items":[]}, "unverified"),
                            ({"items":[None]}, "failed"), ({"items":{}}, "failed"),
                            (dict(snap, errors=[{"error":"denied"}]), "failed"),
                            ({"items":[{"path":a,"bytes":-5}]}, "failed"),
                            (verify.snapshot([a+"missing"]), "failed")]:
            result = verify.compare(bad)
            self.assertEqual(result["verification_status"], status)
            self.assertNotIn("actual_released_bytes", result)
        self.assertEqual(verify.compare(snap, [])["verification_status"], "unverified")
        self.assertEqual(verify.compare(snap, [a+"missing"])["verification_status"], "failed")
        with patch("verify.os.lstat", side_effect=PermissionError("denied")):
            self.assertEqual(verify.compare(snap)["verification_status"], "failed")
        del snap["items"][0]["allocated_bytes"]
        result = verify.compare(snap)
        self.assertEqual(result["actual_released_bytes"], 0)
        self.assertIsNone(result["actual_released_allocated_bytes"])

    def test_disk_changes_and_missing_drive(self):
        from unittest.mock import patch
        snap = verify.snapshot([self._make("a", [("x", 10)])])
        self.assertIsNone(verify.compare(snap)["disk_free_delta_bytes"])
        snap["disk"] = {"drive": self.tmp, "free_bytes": 2048}
        for free in (0, 2048, 4096):
            with patch("verify.disk_usage", return_value={"free_bytes":free}):
                result = verify.compare(snap)
                self.assertEqual(result["disk_free_delta_bytes"], free-2048)
                self.assertEqual(result["drive"], self.tmp)
        self.assertIn("-2.0", verify._fmt(-2048))

    def test_measure_counts_files_and_bytes(self):
        d = self._make("a", [("f1.bin", 100), (os.path.join("sub", "f2.bin"), 200)])
        info = verify.measure_path(d)
        self.assertTrue(info["exists"])
        self.assertEqual(info["bytes"], 300)
        self.assertEqual(info["files"], 2)

    def test_measure_missing_path(self):
        info = verify.measure_path(os.path.join(self.tmp, "nope"))
        self.assertFalse(info["exists"])
        self.assertEqual(info["error"], "路径不存在")

    def test_compare_reports_measured_release(self):
        a = self._make("a", [("f1.bin", 4000)])
        b = self._make("b", [("f2.bin", 1000)])
        before = verify.snapshot([a, b])
        shutil.rmtree(a)                      # 模拟清理：直接删测试自己的临时目录
        with open(os.path.join(b, "f2.bin"), "wb") as f:
            f.write(b"y" * 400)
        after = verify.compare(before)
        self.assertEqual(after["verification_status"], "verified_by_rescan")
        self.assertEqual(after["actual_released_bytes"], 4000 + 600)
        by_path = {i["path"]: i for i in after["items"]}
        self.assertEqual(by_path[a]["after_bytes"], 0)
        self.assertEqual(by_path[a]["delta_bytes"], 4000)
        self.assertNotIn(a, after["remaining_paths"])   # 已彻底删除，不该算残留
        self.assertIn(b, after["remaining_paths"])      # 还有残留在，如实标注

    def test_regenerated_path_is_not_netted(self):
        a = self._make("a", [("f1.bin", 1000)])
        before = verify.snapshot([a])
        with open(os.path.join(a, "f1.bin"), "wb") as f:
            f.write(b"z" * 5000)
        after = verify.compare(before)
        self.assertEqual(after["actual_released_bytes"], 0)
        self.assertIn(a, after["regenerated_paths"])

    def test_disk_fields_present_when_drive_given(self):
        drive = (os.environ.get("SystemDrive", "C:") + "\\") if IS_WIN else "/"
        a = self._make("a", [("f.bin", 10)])
        before = verify.snapshot([a], drive)
        self.assertIn("used_bytes", before["disk"])
        after = verify.compare(before)
        self.assertTrue(after["disk_used_before"])

    def test_allocated_bytes_reported_separately(self):
        """逻辑大小与磁盘占用分开：硬链接/稀疏文件多时，实际释放看 allocated。"""
        a = self._make("a", [("f.bin", 4096)])
        before = verify.snapshot([a])
        self.assertIn("allocated_bytes", before["items"][0])
        self.assertIn("total_allocated_bytes", before)
        after = verify.compare(before)
        self.assertIn("actual_released_allocated_bytes", after)
        self.assertIn("allocated_delta_bytes", after["items"][0])

    def test_long_path_over_260(self):
        """超过 MAX_PATH(260) 的路径也能测量；系统未启用长路径则跳过。"""
        if not IS_WIN:
            self.skipTest("Windows 长路径")
        deep = self.tmp
        try:
            while len(deep) < 280:
                deep = os.path.join(deep, "d" * 20)
                os.makedirs(deep)
            with open(os.path.join(deep, "x.bin"), "wb") as f:
                f.write(b"x" * 123)
        except OSError as e:
            self.skipTest("系统未启用 LongPathsEnabled：%s" % e)
        m = verify.measure_path(deep)
        self.assertEqual(m["files"], 1)
        self.assertEqual(m["bytes"], 123)
        shutil.rmtree(deep, ignore_errors=True)

    def test_link_not_followed(self):
        target = self._make("target", [("big.bin", 5000)])
        link = os.path.join(self.tmp, "link")
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("本机不允许创建符号链接（需开发者模式/管理员）")
        info = verify.measure_path(link)
        self.assertEqual(info["bytes"], 0)     # 只计链接本身，不把目标算进来
        self.assertEqual(info["links"], 1)

    def test_cli_empty_or_invalid_snapshot(self):
        src = os.path.join(self.tmp, "broken.json")
        for content, expected in [("{}", "unverified"), ("{", "failed")]:
            with open(src, "w", encoding="utf-8") as f:
                f.write(content)
            result = subprocess.run([sys.executable, os.path.join(SCRIPTS, "verify.py"),
                                     "compare", "--before", src], capture_output=True,
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            self.assertEqual(result.returncode, 1)
            data = json.loads(result.stdout)
            self.assertEqual(data["verification_status"], expected)
            self.assertNotIn("actual_released_bytes", data)

    def test_cli_snapshot_and_compare(self):
        a = self._make("a", [("f.bin", 2048)])
        out1 = os.path.join(self.tmp, "before.json")
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "verify.py"),
                            "snapshot", "--paths", a, "--out", out1],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        shutil.rmtree(a)
        out2 = os.path.join(self.tmp, "ba.json")
        r2 = subprocess.run([sys.executable, os.path.join(SCRIPTS, "verify.py"),
                             "compare", "--before", out1, "--out", out2],
                            capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        with open(out2, encoding="utf-8") as f:
            ba = json.load(f)
        self.assertEqual(ba["verification_status"], "verified_by_rescan")
        self.assertEqual(ba["actual_released_bytes"], 2048)


if __name__ == "__main__":
    unittest.main()
