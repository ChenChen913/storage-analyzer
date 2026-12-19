from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ai_profiles
import inspector
import usage


class AITests(unittest.TestCase):
    def test_private_stream_and_two_backup_generations(self):
        rows = [
            (rf"X:\Users\Demo\AppData\Roaming\WorkBuddy\workspace\sessions\private-{i}\{gen}\file", 5)
            for i in range(3)
            for gen in ("modify_backup", "modify_backup_v2")
        ]
        rows.extend(
            [
                ("/home/u/.codex/sessions/private-1/a", 1),
                ("/home/u/.codex/runtime/a", 1),
                ("/home/u/.claude/projects/private-2/a", 1),
                ("/home/u/.codex/auth.json", 1),
                ("/home/u/projects/.codex/sessions/file", 1),
            ]
        )
        observer = usage.UsageAccumulator(True)
        with patch("builtins.open", side_effect=AssertionError) as read:
            inspector.summarize(iter(rows), observer=observer)
            read.assert_not_called()
        diag = observer.finish("test", {})
        self.assertNotIn("private-", str(diag))
        backups = diag["apps"][0]["parts"][0]
        self.assertEqual(
            (backups["role"], backups["route"], backups["bytes"]), ("rollback_backup", "protect", 30)
        )
        self.assertEqual(diag["ai"][0]["sessions"], 3)
        self.assertEqual(diag["ai"][0]["ages"], {"unknown": 30})
        self.assertEqual(sum(a["bytes"] for a in diag["apps"]), 35)
        self.assertIn("unknown_app", str(diag["apps"]))

    def test_shared_blocks_require_all_manifests(self):
        blocks = {"common": 6, "a": 2, "b": 3}
        refs = [["common", "a"], ["common", "b"]]
        result = ai_profiles.model_usage(blocks, refs, True)
        self.assertEqual(result["bytes"], 11)
        self.assertEqual(result["models"][0]["exclusive_bytes"], 2)
        result = ai_profiles.model_usage(blocks, refs[:1], True)
        self.assertIsNone(result["models"][0]["exclusive_bytes"])
