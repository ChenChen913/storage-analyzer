"""Offline V4 report contracts. All device and filesystem probes are stubbed."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_report
import device_info
import inspector
import report_model


class DeviceTests(unittest.TestCase):
    def test_pc_metadata_and_multiple_volumes(self):
        output = "\n".join([
            "vendor=LENOVO", "model=21HM", "version=ThinkPad X1 Carbon",
            "os=Microsoft Windows 11 Pro", "release=10.0.26100", "build=26100",
            "patch=100", "feature=24H2", "disk=D:|exFAT|500|210|2",
            "disk=C:|NTFS|1000|400|3", "disk=E:|NTFS|||3",
        ])
        with patch.object(device_info.platform, "system", return_value="Windows"), \
                patch.object(device_info, "run", return_value=output):
            info = device_info.enrich({"disk_name": "C:\\"})
        self.assertEqual(info["device"]["model"], "ThinkPad X1 Carbon")
        self.assertEqual(info["device"]["code"], "21HM")
        self.assertEqual(info["device"]["build"], "26100.100")
        self.assertEqual(info["device"]["os"], "Windows 11 Pro")
        self.assertEqual([v["name"] for v in info["volumes"]], ["C:", "D:"])
        self.assertEqual(info["volumes"][0]["used_bytes"], 600)
        self.assertEqual(info["disk_name"], "C:\\")

    def test_mac_identifier_excludes_unrelated_fields(self):
        hardware = {"SPHardwareDataType": [{
            "machine_model": "Mac14,2", "chip_type": "Apple M2",
            "serial_number": "private-serial", "platform_UUID": "private-uuid",
        }]}
        with patch.object(device_info.platform, "system", return_value="Darwin"), \
                patch.object(device_info, "query", return_value=hardware), \
                patch.object(device_info, "run", side_effect=["15.3", "24D60"]), \
                patch.object(device_info, "local_mounts", return_value=[{"mount": "/"}]):
            info = device_info.detect_device()
        self.assertEqual(info["code"], "Mac14,2")
        self.assertEqual(info["os"], "macOS 15.3")
        self.assertNotIn("private-", json.dumps(info))

    def test_linux_and_firmware_fallback(self):
        with patch.object(device_info.platform, "system", return_value="Linux"), \
                patch.object(device_info, "read_field", side_effect=[
                    "System Manufacturer", "System Product Name", "", "", "Board One"]), \
                patch.object(device_info, "local_mounts", return_value=[]), \
                patch.object(device_info, "system_release",
                             return_value={"PRETTY_NAME": "Debian 12", "ID": "debian"}):
            info = device_info.detect_device()
        self.assertEqual(info["vendor"], "")
        self.assertEqual(info["model"], "Board One")
        self.assertEqual(info["os"], "Debian 12")
        with patch.object(device_info, "detect_device", side_effect=OSError()):
            self.assertEqual(device_info.enrich({"os": "Linux"}), {"os": "Linux"})


class ReportDataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)

    def write(self, name, data):
        path = self.tmp / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_probe_refresh_from_normalized_draft(self):
        data = {"green": [{"path": "/cache", "size_bytes": 12}],
                "yellow": [{"path": "/keep", "size_bytes": 10, "exec_status": "user_keep"}]}
        report_model.normalize(data)
        data["green"][0]["recommended_action"] = "关闭预览后从应用内处理"
        self.assertEqual(data["green"][0]["exec_status"], "unknown")
        probe = self.write("probe.json", {"assessments": [
            {"target_path": "/cache", "availability_status": "in_use"},
            {"target_path": "/keep", "availability_status": "likely_available"}]})
        build_report.prepare_data(data, probe_path=probe)
        self.assertEqual(data["green"][0]["exec_status"], "in_use")
        self.assertEqual(data["yellow"][0]["exec_status"], "user_keep")
        self.assertEqual(data["green"][0]["recommended_action"], "关闭预览后从应用内处理")
        self.assertEqual(data["ledger"]["buckets"]["in_use"]["value"], 12)

    def test_scan_and_inspection_identity(self):
        meta = {"device": {"model": "Source"}, "volumes": [{"name": "X:"}]}
        source = {"size_bytes": 50, "mtime": "2026-01-01 12:00:00"}
        scan = self.write("scan.json", {"scan_id": "round", "system": meta, "scan_seconds": 5,
                                       "file_inventory": {"csv": [source]}})
        inspection = self.write("inspect.json", {"command": "all", "result": {"apps": {}},
                                                 "inputs": {"csv_identity": [source]}})
        with patch.object(device_info, "detect_device", side_effect=AssertionError()):
            data = build_report.prepare_data({"system": {"os": "Windows"}}, scan,
                                             inspection_path=inspection)
        self.assertEqual(data["system"]["device"]["model"], "Source")
        self.assertEqual(data["inspection"], {"apps": {}})
        self.assertEqual(data["scan_seconds"], 5)
        with self.assertRaisesRegex(ValueError, "scan_id"):
            build_report.prepare_data({"scan_id": "other"}, scan)
        with self.assertRaisesRegex(ValueError, "CSV"):
            build_report.attach_inspection(data, inspection, [dict(source, size_bytes=1)])
        with self.assertRaisesRegex(ValueError, "inspector.py all"):
            build_report.attach_inspection(data, scan)

    def test_offline_inspection_never_probes_paths(self):
        with patch.object(inspector.safety, "protected_reason", side_effect=AssertionError()):
            result = inspector.summarize(iter([("/other/home/Code Cache/a.log", 11)]),
                                         offline=True)
        self.assertEqual(result["types"]["total_bytes"], 11)
        self.assertEqual(result["caches"]["dirs"][0]["bytes"], 11)

    def test_embedded_data_round_trip(self):
        data = build_report.read_json(ROOT / "examples" / "reviewed.json")
        data["summary"]["overview"] = "<!-- <script> </script>\u2028 __DELETE_CONFIG__"
        build_report.prepare_data(data)
        html = build_report.static_html(data)
        blob = re.search(r'<script id="analysis" type="application/json">(.*?)</script>',
                         html, re.DOTALL).group(1)
        self.assertNotIn("<", blob)
        self.assertEqual(json.loads(blob), data)
        self.assertNotIn("data-classic=", html)
        self.assertNotIn("fetch(", html)
        self.assertEqual(data["ledger"]["candidate_total"]["value"], int(79.5 * 2**30))
        self.assertEqual(data["ledger"]["not_recommended_total"]["value"], 178 * 2**30)


if __name__ == "__main__":
    unittest.main()
