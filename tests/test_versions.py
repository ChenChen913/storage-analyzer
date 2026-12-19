from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import version_evidence as v


class VersionTests(unittest.TestCase):
    def test_order_is_not_retirement(self):
        values = ["2.6.9", "2.6.10-rc.1", "2.6.10"]
        self.assertEqual(sorted(reversed(values), key=v.version_key), values)
        self.assertIsNone(v.version_key("2026.03.05"))
        self.assertIsNone(v.version_key("2.6.10+dev"))
        self.assertEqual(v.decide({"launcher": True}), "active")
        self.assertEqual(v.decide({}), "unconfirmed")

    def test_all_profiles_required(self):
        facts = dict(
            profiles=[False] * 10 + [True], references_complete=True, obsolete=True, replacement=True
        )
        self.assertEqual(v.decide(facts), "conflict")
        facts["profiles"][-1] = None
        self.assertEqual(v.decide(facts), "unconfirmed")
        facts["profiles"][-1] = False
        self.assertEqual(v.decide(facts), "obsolete_review")
        for field, status in [
            ("dependency", "conflict"),
            ("reboot", "pending"),
            ("rollback", "rollback"),
            ("only_valid", "protected"),
            ("evidence_incomplete", "unconfirmed"),
        ]:
            self.assertEqual(v.decide({**facts, field: True}), status)

    def test_stream_evidence_is_scoped_to_exact_extension(self):
        import inspector
        import usage

        observer = usage.UsageAccumulator()
        root = r"C:\Users\u\.vscode"
        fact = dict(
            install_root=root,
            profile="",
            component="test.editor",
            version="2.6.9",
            kind="extension",
            obsolete=True,
            replacement=True,
            references_complete=True,
            profiles=[False] * 11,
            running=False,
            launcher=False,
            dependency=False,
            pending=False,
            reboot=False,
            repair=False,
            rollback=False,
        )
        observer.version_facts = v.indexed_facts([fact])
        rows = [
            (root + "\\extensions\\test.editor-" + ver + "\\file", 8)
            for ver in ("2.6.10", "2.6.9", "2.6.10-rc.1")
        ]
        inspector.summarize(iter(rows), observer=observer)
        versions = observer.finish("scan", {})["versions"]
        self.assertEqual([r["status"] for r in versions], ["obsolete_review", "unconfirmed", "unconfirmed"])
        for change in [dict(launcher=None), dict(evidence_incomplete=True), dict(profiles=[])]:
            self.assertEqual(v.decide(v.merge_facts(dict(fact, **change))), "unconfirmed")
        fact["profiles"][-1] = True
        self.assertEqual(observer.finish("scan", {})["versions"][0]["status"], "conflict")
        fact["profiles"][-1] = None
        self.assertEqual(observer.finish("scan", {})["versions"][0]["status"], "unconfirmed")
        self.assertNotIn("trash_paths", str(versions))

    def test_install_download_and_updater_are_independent(self):
        import usage
        import inspector

        root = r"C:\Users\Demo\AppData\Local\Programs\Code"
        observer = usage.UsageAccumulator()
        rows = [
            (root + tail, 77)
            for tail in (r"\bin\2.6.9\editor.exe", r"\Downloads\pkg-2.6.9.msi", r"\Updates\pkg-2.6.9.part")
        ]
        with (
            patch("builtins.open", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            inspector.summarize(iter(rows), observer=observer)
            findings = observer.finish("scan", {})["versions"]
        self.assertEqual(
            {r["kind"]: r["status"] for r in findings},
            {"installed": "unconfirmed", "download": "unconfirmed", "update": "pending"},
        )
        self.assertNotIn("trash_paths", str(findings))

    def test_limit_corruption_and_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            # macOS may use /var -> /private/var. Match the scanner's resolved root.
            root = Path(tmp).resolve(strict=True)
            path = root / ".obsolete"
            reader = v.Metadata()
            path.write_bytes(b"x" * (v.MAX_FILE + 1))
            with patch("builtins.open", side_effect=AssertionError) as read:
                self.assertIsNone(reader.read(path, "obsolete"))
                v.collect_metadata(reader, "Codex", tmp, path, ["auth.json"])
                read.assert_not_called()
            self.assertTrue(reader.incomplete)
            path.write_text("{")
            self.assertIsNone(reader.read(path, "obsolete"))
            path.write_text('{"test.extension-2.1.0": true}')
            self.assertEqual(reader.read(path, "obsolete"), {"test.extension-2.1.0"})
            if sys.platform != "win32":
                alias = root / "alias"
                alias.symlink_to(root, target_is_directory=True)
                with patch("builtins.open", side_effect=AssertionError) as read:
                    self.assertIsNone(reader.read(alias / path.name, "obsolete"))
                    read.assert_not_called()
