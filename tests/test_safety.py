# -*- coding: utf-8 -*-
"""safety.py / 授权模型 / 统一执行入口的安全测试。

全部在临时沙箱里进行：不碰用户目录、不碰真实回收站、不做破坏性操作。
Windows 专有用例（junction、文件占用）在非 Windows 上自动跳过。
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)

import safety  # noqa: E402
import server  # noqa: E402

WIN = sys.platform.startswith("win")


def make_dir_link(link, target):
    """Windows 用 junction（无需管理员），其他平台用符号链接；失败返回 False。"""
    if WIN:
        r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target],
                           capture_output=True, text=True)
        return r.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


def make_file_link(link, target):
    try:
        os.symlink(target, link)
        return True
    except (OSError, NotImplementedError):
        return False


class ProtectedPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_prot_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    # ---- Windows 专有 ----
    @unittest.skipUnless(WIN, "Windows 路径形态")
    def test_windows_system_and_root_paths_blocked(self):
        drive = os.environ.get("SystemDrive", "C:") + "\\"
        cases = [
            drive,
            os.path.join(drive, "Windows"),
            os.path.join(drive, "Windows", "System32", "drivers"),
            os.path.join(drive, "Program Files"),
            os.path.join(drive, "Program Files", "WindowsApps", "x"),
            os.path.join(drive, "Program Files", "Common Files", "x"),
            os.path.join(drive, "ProgramData"),
            os.path.join(drive, "ProgramData", "Microsoft", "Windows"),
            os.path.join(drive, "Users"),
        ]
        for p in cases:
            with self.subTest(path=p):
                self.assertIsNotNone(safety.check_path_safety(p), p)

    @unittest.skipUnless(WIN, "Windows 路径形态")
    def test_windows_user_data_dirs_blocked(self):
        base = os.path.join("C:\\Users", "someone")
        for name in ("Documents", "Downloads", "Desktop", "Pictures", "Videos",
                     "Music", "OneDrive"):
            p = os.path.join(base, name, "file.bin")
            with self.subTest(path=p):
                self.assertIsNotNone(safety.check_path_safety(p), p)

    @unittest.skipUnless(WIN, "Windows 路径形态")
    def test_windows_appdata_roots_blocked_but_cache_allowed(self):
        base = os.path.join("C:\\Users", "someone", "AppData")
        for p in (base,
                  os.path.join(base, "Local"),
                  os.path.join(base, "Roaming"),
                  os.path.join(base, "LocalLow")):
            with self.subTest(path=p):
                self.assertIsNotNone(safety.check_path_safety(p), p)
        # 纯缓存子目录必须仍然可用，否则这个 skill 就没有存在意义
        for p in (os.path.join(base, "Local", "Google", "Chrome", "User Data",
                               "Default", "Code Cache"),
                  os.path.join(base, "Local", "Microsoft", "Edge", "User Data",
                               "Default", "Service Worker"),
                  os.path.join(base, "Roaming", "Tencent", "xwechat", "log")):
            with self.subTest(path=p):
                self.assertIsNone(safety.check_path_safety(p), p)

    @unittest.skipUnless(WIN, "Windows 路径形态")
    def test_windows_app_core_data_blocked(self):
        base = os.path.join("C:\\Users", "someone", "AppData", "Roaming", "Tencent")
        self.assertIsNotNone(safety.check_path_safety(os.path.join(base, "xwechat")))
        self.assertIsNotNone(safety.check_path_safety(
            os.path.join(base, "xwechat", "xplugin")))
        self.assertIsNotNone(safety.check_path_safety(
            os.path.join(base, "xwechat", "radium", "users", "1", "applet")))

    @unittest.skipUnless(WIN, "UNC 仅 Windows")
    def test_unc_and_extended_prefix_blocked(self):
        for p in (r"\\server\share\dir", r"\\?\C:\Windows", r"\\.\PhysicalDrive0"):
            with self.subTest(path=p):
                self.assertIsNotNone(safety.check_path_safety(p), p)
        self.assertTrue(safety.is_unc(r"\\server\share"))
        self.assertTrue(safety.is_extended_prefix(r"\\?\C:\x"))

    @unittest.skipUnless(WIN, "GetDriveTypeW 仅 Windows")
    def test_drive_type_reported(self):
        self.assertEqual(safety.drive_type(os.environ.get("SystemDrive", "C:") + "\\"),
                         "fixed")
        self.assertEqual(safety.drive_type(r"\\server\share"), "unknown")

    # ---- 平台无关 ----
    def test_login_state_and_user_data_blocked(self):
        prof = os.path.join(self.tmp, "User Data", "Default")
        for name in ("Cookies", "Login Data", "Web Data", "Bookmarks", "History",
                     "Preferences", "Local State", "Extensions", "Local Storage",
                     "IndexedDB", "Session Storage"):
            with self.subTest(name=name):
                self.assertIsNotNone(
                    safety.check_path_safety(os.path.join(prof, name)), name)
        # 同名目录不在浏览器 profile 下时不应被误伤（目录名不是唯一判据）
        self.assertIsNone(safety.check_path_safety(
            os.path.join(self.tmp, "someapp", "Sessions")))

    def test_app_core_segments_blocked(self):
        for seg in ("xplugin", "applet", "micromsg"):
            with self.subTest(seg=seg):
                self.assertIsNotNone(safety.check_path_safety(
                    os.path.join(self.tmp, "app", seg, "data")))

    def test_credentials_blocked(self):
        for seg in (".ssh", ".gnupg", ".aws", ".kube", ".docker", ".git"):
            with self.subTest(seg=seg):
                self.assertIsNotNone(safety.check_path_safety(
                    os.path.join(self.tmp, seg, "file")))

    def test_source_repo_blocked(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, ".git"))
        os.makedirs(os.path.join(repo, "src", "deep"))
        self.assertIsNotNone(safety.check_path_safety(
            os.path.join(repo, "src", "deep", "main.py")))
        self.assertIsNotNone(safety.check_path_safety(os.path.join(repo, "src")))

    def test_relative_path_rejected(self):
        self.assertIsNotNone(safety.check_path_safety("relative" + os.sep + "path"))
        self.assertIsNotNone(safety.check_path_safety(".." + os.sep + ".."))

    def test_temp_root_blocked_but_children_allowed(self):
        tmp = tempfile.gettempdir()
        self.assertIsNotNone(safety.check_path_safety(tmp))
        child = os.path.join(tmp, "sa_some_cache_dir")
        self.assertIsNone(safety.check_path_safety(child))

    @unittest.skipIf(WIN, "POSIX 路径形态")
    def test_posix_system_paths_blocked(self):
        for p in ("/", "/etc/passwd", "/usr/lib", "/System/Library", "/Applications",
                  "/Users", "/home"):
            with self.subTest(path=p):
                self.assertIsNotNone(safety.check_path_safety(p), p)

    @unittest.skipIf(WIN, "POSIX 路径形态")
    def test_posix_user_data_blocked_and_cache_allowed(self):
        fake_home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(fake_home, "Documents"))
        os.makedirs(os.path.join(fake_home, "Library", "Caches"))
        orig = safety._home
        self.addCleanup(setattr, safety, "_home", orig)
        safety._home = lambda: fake_home
        self.assertIsNotNone(safety.check_path_safety(fake_home))
        self.assertIsNotNone(safety.check_path_safety(
            os.path.join(fake_home, "Documents", "a.txt")))
        self.assertIsNotNone(safety.check_path_safety(
            os.path.join(fake_home, "Library")))
        self.assertIsNone(safety.check_path_safety(
            os.path.join(fake_home, "Library", "Caches", "pip")), "缓存必须仍可清理")


class DeleteSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_del_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _tree(self, root):
        os.makedirs(os.path.join(root, "sub"), exist_ok=True)
        with open(os.path.join(root, "sub", "a.bin"), "wb") as f:
            f.write(b"x" * 2048)
        with open(os.path.join(root, "b.bin"), "wb") as f:
            f.write(b"y" * 1024)

    def test_delete_tree_counts_bytes_and_clears(self):
        victim = os.path.join(self.tmp, "victim")
        self._tree(victim)
        acc = safety.delete_path(victim)
        self.assertTrue(acc["ok"], acc)
        self.assertEqual(acc["removed_bytes"], 2048 + 1024)
        self.assertEqual(acc["files_removed"], 2)
        self.assertFalse(os.path.exists(victim))

    def test_inner_link_target_survives(self):
        target = os.path.join(self.tmp, "target")
        os.makedirs(target)
        keep = os.path.join(target, "keep.txt")
        with open(keep, "w", encoding="utf-8") as f:
            f.write("keep")
        victim = os.path.join(self.tmp, "victim")
        self._tree(victim)
        link = os.path.join(victim, "inner_link")
        if not make_dir_link(link, target):
            self.skipTest("当前环境无法创建目录链接")
        self.assertTrue(safety.is_reparse_point(link))
        acc = safety.delete_path(victim)
        self.assertTrue(acc["ok"], acc)
        self.assertFalse(os.path.exists(victim))
        self.assertTrue(os.path.exists(keep), "内层链接的目标必须保留")
        self.assertEqual(acc["links_removed"], 1)

    def test_root_link_removes_link_only(self):
        target = os.path.join(self.tmp, "target")
        os.makedirs(target)
        keep = os.path.join(target, "keep.txt")
        with open(keep, "w", encoding="utf-8") as f:
            f.write("keep")
        link = os.path.join(self.tmp, "link")
        if not make_dir_link(link, target):
            self.skipTest("当前环境无法创建目录链接")
        acc = safety.delete_path(link)
        self.assertTrue(acc["ok"], acc)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(os.path.exists(keep))

    def test_file_symlink_removes_link_only(self):
        real = os.path.join(self.tmp, "real.bin")
        with open(real, "wb") as f:
            f.write(b"z" * 512)
        link = os.path.join(self.tmp, "file_link")
        if not make_file_link(link, real):
            self.skipTest("当前环境无法创建文件符号链接")
        acc = safety.delete_path(link)
        self.assertTrue(acc["ok"], acc)
        self.assertFalse(os.path.lexists(link))
        self.assertTrue(os.path.exists(real))

    def test_hard_link_other_name_survives(self):
        a = os.path.join(self.tmp, "a.bin")
        with open(a, "wb") as f:
            f.write(b"h" * 4096)
        b = os.path.join(self.tmp, "b.bin")
        try:
            os.link(a, b)
        except (OSError, AttributeError, NotImplementedError):
            self.skipTest("当前文件系统不支持硬链接")
        acc = safety.delete_path(a)
        self.assertTrue(acc["ok"], acc)
        self.assertFalse(os.path.exists(a))
        self.assertTrue(os.path.exists(b), "硬链接的另一个名字必须保留")

    def test_missing_path_reports_error(self):
        acc = safety.delete_path(os.path.join(self.tmp, "nope"))
        self.assertFalse(acc["ok"])
        self.assertTrue(acc["error"])
        self.assertTrue(acc["failures"])

    @unittest.skipUnless(WIN, "文件占用导致删除失败仅 Windows 可稳定复现")
    def test_partial_failure_is_recorded_not_hidden(self):
        victim = os.path.join(self.tmp, "victim")
        self._tree(victim)
        locked = os.path.join(victim, "sub", "a.bin")
        holder = open(locked, "rb")  # 独占句柄：删除必然失败
        try:
            acc = safety.delete_path(victim)
        finally:
            holder.close()
        self.assertFalse(acc["ok"], "有子项失败时整体不能报成功")
        self.assertTrue(acc["failures"], "必须逐项记录失败")
        self.assertTrue(os.path.exists(locked), "删不掉的文件必须保持原样")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_snap_")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_verify_detects_content_change(self):
        p = os.path.join(self.tmp, "f.bin")
        with open(p, "wb") as f:
            f.write(b"a" * 16)
        snap = safety.snapshot(p)
        self.assertTrue(safety.verify_snapshot(p, snap))
        with open(p, "ab") as f:
            f.write(b"b")
        self.assertFalse(safety.verify_snapshot(p, snap), "文件被改动后不得执行")

    def test_verify_detects_type_change(self):
        p = os.path.join(self.tmp, "swap")
        os.makedirs(p)
        snap = safety.snapshot(p)
        os.rmdir(p)
        with open(p, "wb") as f:
            f.write(b"x")
        self.assertFalse(safety.verify_snapshot(p, snap), "目录被换成文件后不得执行")

    def test_verify_detects_disappearance(self):
        p = os.path.join(self.tmp, "gone.bin")
        with open(p, "wb") as f:
            f.write(b"x")
        snap = safety.snapshot(p)
        os.remove(p)
        self.assertFalse(safety.verify_snapshot(p, snap))

    def test_snapshot_missing_returns_none(self):
        self.assertIsNone(safety.snapshot(os.path.join(self.tmp, "nope")))


class GrantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_grant_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.a = os.path.join(self.tmp, "a.bin")
        self.b = os.path.join(self.tmp, "b.bin")
        for p in (self.a, self.b):
            with open(p, "wb") as f:
                f.write(b"x")
        self.clock = [1000.0]
        self.store = safety.GrantStore("FP", ttl=60, clock=lambda: self.clock[0])

    def test_bound_to_path(self):
        g = self.store.create([self.a])
        self.assertIsNone(self.store.check(g, self.a, "FP"))
        self.assertIsNotNone(self.store.check(g, self.b, "FP"))

    def test_single_use(self):
        g = self.store.create([self.a])
        self.store.consume(g, self.a)
        self.assertIsNotNone(self.store.check(g, self.a, "FP"))

    def test_expiry(self):
        g = self.store.create([self.a])
        self.clock[0] = 1100.0
        self.assertIsNotNone(self.store.check(g, self.a, "FP"))
        self.assertIn("过期", self.store.check(g, self.a, "FP"))

    def test_report_fingerprint_binding(self):
        g = self.store.create([self.a])
        self.assertIsNotNone(self.store.check(g, self.a, "OTHER"))

    def test_unknown_grant(self):
        self.assertIsNotNone(self.store.check("nope", self.a, "FP"))

    def test_restart_drops_all_grants(self):
        g = self.store.create([self.a])
        fresh = safety.GrantStore("FP", ttl=60, clock=lambda: self.clock[0])
        self.assertIsNotNone(fresh.check(g, self.a, "FP"))

    def test_report_fingerprint_changes_with_report(self):
        d1 = {"generated_at": "2026-12-10 10:00:00",
              "green": [{"trash_paths": [self.a]}]}
        d2 = {"generated_at": "2026-12-10 11:00:00",
              "green": [{"trash_paths": [self.a]}]}
        d3 = {"generated_at": "2026-12-10 10:00:00",
              "green": [{"trash_paths": [self.b]}]}
        self.assertNotEqual(safety.report_fingerprint(d1), safety.report_fingerprint(d2))
        self.assertNotEqual(safety.report_fingerprint(d1), safety.report_fingerprint(d3))
        self.assertEqual(safety.report_fingerprint(d1), safety.report_fingerprint(dict(d1)))


class UnifiedEntryTests(unittest.TestCase):
    """统一执行入口：protected 路径即使在白名单里也必须被拒。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sa_entry_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved = (server.RM_ALLOW, server.TRASH_ALLOW, server.OPEN_ALLOW,
                      server.ALLOW_RM, server.READ_ONLY, server.ROOTS,
                      server.REPORT_FP, server.GRANTS, server.STATE_DIR,
                      server.AUDIT_FILE)
        server.RM_ALLOW = set()
        server.TRASH_ALLOW = set()
        server.OPEN_ALLOW = set()
        server.ALLOW_RM = True
        server.READ_ONLY = False
        server.ROOTS = [os.path.realpath(self.tmp)]
        server.REPORT_FP = "FP"
        server.GRANTS = safety.GrantStore("FP", ttl=600)
        server.STATE_DIR = self.tmp
        server.AUDIT_FILE = os.path.join(self.tmp, "audit.jsonl")

    def tearDown(self):
        (server.RM_ALLOW, server.TRASH_ALLOW, server.OPEN_ALLOW, server.ALLOW_RM,
         server.READ_ONLY, server.ROOTS, server.REPORT_FP, server.GRANTS,
         server.STATE_DIR, server.AUDIT_FILE) = self.saved

    def test_protected_path_rejected_even_if_allowlisted(self):
        p = os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "Windows",
                         "Temp", "x") if WIN else "/etc/passwd"
        server.TRASH_ALLOW = {safety.raw_norm(p)}
        server.RM_ALLOW = {safety.raw_norm(p)}
        code, payload = server.execute_action("trash", [p])
        self.assertEqual(code, 403, payload)
        self.assertIn("不允许", payload["error"])

    def test_unc_rejected_even_if_allowlisted(self):
        if not WIN:
            self.skipTest("UNC 仅 Windows")
        p = r"\\server\share\cache"
        server.TRASH_ALLOW = {safety.raw_norm(p)}
        code, payload = server.execute_action("trash", [p])
        self.assertEqual(code, 403, payload)

    def test_trash_never_downgrades_to_rm(self):
        p = os.path.join(self.tmp, "cache.bin")
        with open(p, "wb") as f:
            f.write(b"x")
        server.TRASH_ALLOW = {safety.raw_norm(p)}
        original = server.move_to_trash
        self.addCleanup(setattr, server, "move_to_trash", original)

        def boom(path):
            raise OSError("SHFileOperation failed (code 5)")

        server.move_to_trash = boom
        code, payload = server.execute_action("trash", [p])
        self.assertEqual(code, 200, payload)
        self.assertFalse(payload["ok"])
        self.assertTrue(os.path.exists(p), "回收站失败不得降级为永久删除")

    def test_type_change_between_validation_and_execution_rejected(self):
        p = os.path.join(self.tmp, "swap")
        os.makedirs(p)
        server.RM_ALLOW = {safety.raw_norm(p)}
        g = server.GRANTS.create([p])
        orig = safety.verify_snapshot
        self.addCleanup(setattr, safety, "verify_snapshot", orig)
        safety.verify_snapshot = lambda path, snap: False   # 模拟执行前对象被替换
        code, payload = server.execute_action("rm", [p], grant=g)
        self.assertEqual(code, 200, payload)
        self.assertFalse(payload["ok"], "类型变化必须被拒绝")
        self.assertIn("变化", payload["results"][0]["error"])
        self.assertTrue(os.path.exists(p), "被替换的对象不得删除")

    def test_grant_claim_is_atomic_under_concurrency(self):
        """同一 grant 同一路径被两个线程同时 claim，只能有一个成功。"""
        gs = safety.GrantStore("FP", ttl=60.0)
        p = os.path.join(self.tmp, "race.bin")
        open(p, "wb").close()
        gid = gs.create([p])
        barrier = threading.Barrier(2)
        out = []

        def worker():
            barrier.wait()
            out.append(gs.claim(gid, p, "FP"))

        ts = [threading.Thread(target=worker) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(5)
        self.assertEqual(sorted(x is None for x in out), [False, True])

    def test_act_cli_refuses_permanent_delete(self):
        report = os.path.join(self.tmp, "analysis.json")
        with open(report, "w", encoding="utf-8") as f:
            json.dump({"green": [{"trash_paths": []}]}, f)
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        r = subprocess.run(
            [sys.executable, os.path.join(SCRIPTS, "act.py"), "--report", report,
             "--mode", "rm", "--paths", os.path.join(self.tmp, "x"), "--yes"],
            capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("永久删除", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
