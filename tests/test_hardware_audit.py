import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "hardware-audit.py"
SPEC = importlib.util.spec_from_file_location("hardware_audit", MODULE_PATH)
hardware_audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hardware_audit)


class FormatBytesTest(unittest.TestCase):
    def test_formats_bytes(self):
        self.assertEqual(hardware_audit.format_bytes(1024), "1.0 KiB")
        self.assertEqual(hardware_audit.format_bytes(1024 ** 3), "1.0 GiB")


class WipeConfirmationTest(unittest.TestCase):
    def test_wrong_confirmation_aborts(self):
        with patch.object(hardware_audit, "validate_wipe_target", return_value=Path("/dev/test")):
            with patch.object(hardware_audit, "run_command", return_value="target"):
                result = hardware_audit.wipe_disk_interactive(
                    "/dev/test",
                    confirmation_input=lambda prompt: "NO",
                )
        self.assertEqual(result, "Aborted by operator")


class ReportTest(unittest.TestCase):
    def test_generates_html_report(self):
        system = {
            "date": "2026-12-20 12:00",
            "manufacturer": "Test & Co",
            "model": "<Test Model>",
            "serial": "ABC123",
            "cpu": "Model name: Test CPU",
            "ram_gb": "Mem: 16384",
        }
        battery = {"status": "No battery detected"}
        disks = [{
            "path": "/dev/test",
            "model": "Test Disk",
            "size": "1.0 GiB",
            "serial": "DISK123",
            "smart": "PASSED",
        }]

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.html"
            hardware_audit.generate_html_report(system, battery, disks, output_file=output)
            report = output.read_text(encoding="utf-8")

        self.assertIn("Test &amp; Co", report)
        self.assertIn("&lt;Test Model&gt;", report)
        self.assertIn("DISK123", report)


class MacOSTest(unittest.TestCase):
    def test_macos_system_info(self):
        hardware_json = (
            '{"SPHardwareDataType":[{"machine_model":"MacBookPro18,2",'
            '"serial_number":"SERIAL123","chip":"Apple M1 Pro",'
            '"physical_memory":"16 GB"}]}'
        )
        with patch.object(hardware_audit.platform, "system", return_value="Darwin"):
            with patch.object(hardware_audit, "run_command", return_value=hardware_json):
                system = hardware_audit.get_system_info()

        self.assertEqual(system["manufacturer"], "Apple")
        self.assertEqual(system["model"], "MacBookPro18,2")
        self.assertEqual(system["serial"], "SERIAL123")
        self.assertEqual(system["cpu"], "Apple M1 Pro")
        self.assertEqual(system["ram_gb"], "16 GB")

    def test_macos_wipe_is_rejected(self):
        with patch.object(hardware_audit.platform, "system", return_value="Darwin"):
            with self.assertRaisesRegex(ValueError, "not implemented on macOS"):
                hardware_audit.validate_wipe_target("/dev/disk0")


class WindowsTest(unittest.TestCase):
    def test_windows_system_info(self):
        system_json = (
            '{"Manufacturer":"Contoso","Model":"Laptop 14","Serial":"WIN123",'
            '"CPU":"Example CPU","RAMBytes":17179869184}'
        )
        with patch.object(hardware_audit.platform, "system", return_value="Windows"):
            with patch.object(hardware_audit, "run_powershell", return_value=system_json):
                system = hardware_audit.get_system_info()

        self.assertEqual(system["manufacturer"], "Contoso")
        self.assertEqual(system["model"], "Laptop 14")
        self.assertEqual(system["serial"], "WIN123")
        self.assertEqual(system["cpu"], "Example CPU")
        self.assertIn("GiB", system["ram_gb"])

    def test_windows_storage_info(self):
        storage_json = (
            '[{"Path":"\\\\\\\\.\\\\PHYSICALDRIVE0","Model":"Test SSD",'
            '"Size":1000000000,"Serial":"DISK123","Interface":"NVMe",'
            '"SMART":"Not reported"}]'
        )
        with patch.object(hardware_audit.platform, "system", return_value="Windows"):
            with patch.object(hardware_audit, "run_powershell", return_value=storage_json):
                disks = hardware_audit.get_storage_info()

        self.assertEqual(disks[0]["path"], "\\\\.\\PHYSICALDRIVE0")
        self.assertEqual(disks[0]["model"], "Test SSD")
        self.assertEqual(disks[0]["serial"], "DISK123")

    def test_windows_wipe_is_rejected(self):
        with patch.object(hardware_audit.platform, "system", return_value="Windows"):
            with self.assertRaisesRegex(ValueError, "not implemented on Windows"):
                hardware_audit.validate_wipe_target("\\\\.\\PHYSICALDRIVE0")


if __name__ == "__main__":
    unittest.main()
