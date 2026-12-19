from contextlib import ExitStack
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import migration as m

G = 2**30


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.src = dict(volume_ref="v1", pool_ref="p1", mount="C:", free_bytes=18 * G, captured_us=42)
        self.dst = dict(
            volume_ref="v2",
            pool_ref="p2",
            mount="D:",
            free_bytes=45 * G,
            total_bytes=200 * G,
            captured_us=42,
            online=True,
            writable_evidence=True,
            connection_kind="fixed",
            filesystem="NTFS",
        )
        self.item = dict(
            id="item",
            workload="model",
            bytes=24 * G,
            peak_bytes=28 * G,
            source_scratch_bytes=0,
            preflight_complete=True,
        )

    def test_capacity_and_exact_boundaries(self):
        first = m.plan(self.src, self.dst, self.item, 42)
        second = m.plan(self.src, self.dst, dict(self.item, id="other", bytes=12 * G, peak_bytes=12 * G), 42)
        self.assertEqual(first["budget_bytes"], 35 * G)
        self.assertEqual(first["status"], "reviewable")
        self.assertEqual(second["status"], "reviewable")
        self.assertEqual(m.combine(self.src, self.dst, [first, second])["short_bytes"], 5 * G)
        self.assertFalse(
            m.combine(self.src, self.dst, [dict(first, source_scratch_bytes=25 * G)])["feasible"]
        )
        for delta in (0, 1):
            p = dict(first, peak_bytes=35 * G + delta)
            self.assertEqual(m.combine(self.src, self.dst, [p])["feasible"], delta == 0)
        self.assertFalse(m.combine(self.src, {}, [first])["feasible"])

    def test_no_side_effects_or_double_credit(self):
        with ExitStack() as stack:
            calls = [
                stack.enter_context(patch(name, side_effect=AssertionError))
                for name in [
                    "builtins.open",
                    "os.remove",
                    "os.symlink",
                    "shutil.copy",
                    "shutil.move",
                    "subprocess.run",
                    "subprocess.Popen",
                    "socket.socket",
                ]
            ]
            for update, reason in [
                ({"pool_ref": None}, "pool_unknown"),
                ({"pool_ref": "p1"}, "same_pool"),
                ({"volume_ref": "v1"}, "same_volume"),
                ({"writable_evidence": False}, "not_writable"),
                ({"image_backing_ref": "v1"}, "image_on_source"),
            ]:
                p = m.plan(self.src, dict(self.dst, **update), self.item, 42)
                self.assertIn(reason, p["blockers"])
                self.assertNotEqual(p["status"], "reviewable")
            p = dict(m.plan(self.src, self.dst, self.item, 42), paths=[r"C:\data\sub"])
            self.assertIn("overlap", m.combine(self.src, self.dst, [p, p])["blockers"])
            self.assertIn("overlap", m.combine(self.src, self.dst, [p], [r"C:\data"])["blockers"])
            for call in calls:
                call.assert_not_called()

    def test_goals(self):
        self.assertEqual(m.target_bytes("0.0000000001"), 1)
        self.assertEqual(m.target_bytes("40") - self.src["free_bytes"], 22 * G)
        self.assertEqual(m.target_bytes("40") - int(18.25 * G), int(21.75 * G))
        for x in ("Infinity", "NaN", "-0.1", "201"):
            with self.assertRaises(ValueError):
                m.target_bytes(x, 200 * G)
