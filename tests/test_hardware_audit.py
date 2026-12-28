import errno
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "hardware-audit.py"
SPEC = importlib.util.spec_from_file_location("hardware_audit", MODULE_PATH)
hardware_audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hardware_audit)


class FormatBytesTest(unittest.TestCase):
    def test_report_title_for_audit_only(self):
        title = hardware_audit.report_title(
            "Hardware inspection only (no wipe performed)"
        )
        self.assertEqual(title, "Hardware Audit Report")

    def test_report_title_for_successful_wipe(self):
        title = hardware_audit.report_title(
            "Successfully erased on 2026-12-20 via NVMe Format"
        )
        self.assertEqual(
            title,
            "Hardware Audit &amp; Data Erasure Report",
        )

    def test_formats_bytes(self):
        self.assertEqual(hardware_audit.format_bytes(1024), "1.0 KiB")
        self.assertEqual(hardware_audit.format_bytes(1024 ** 3), "1.0 GiB")

    def test_reports_decimal_and_binary_capacity(self):
        theoretical, practical = hardware_audit.format_capacity(500_000_000_000)
        self.assertEqual(theoretical, "500.0 GB")
        self.assertEqual(practical, "465.7 GiB")

    def test_groups_storage_totals(self):
        disks = [
            {"model": "Test SSD", "type": "SSD", "raw_size_bytes": 500_000_000_000},
            {"model": "Test SSD", "type": "SSD", "raw_size_bytes": 500_000_000_000},
        ]
        totals = hardware_audit.build_storage_totals(disks)
        self.assertEqual(totals[0]["count"], 2)
        self.assertEqual(totals[0]["theoretical"], "1.0 TB")
        self.assertEqual(totals[0]["practical"], "931.3 GiB")

    def test_marks_apple_ssd_marketed_capacity(self):
        disks = [{
            "model": "APPLE SSD AP0512Z",
            "type": "SSD/NVMe",
            "raw_size_bytes": 500_277_792_768,
        }]
        totals = hardware_audit.build_storage_totals(disks)
        self.assertEqual(totals[0]["marketed"], "512 GB")
        totals = hardware_audit.build_storage_totals(disks * 2)
        self.assertEqual(totals[0]["marketed"], "1024 GB")


class WipeConfirmationTest(unittest.TestCase):
    def test_direct_wipe_requires_confirmation_token(self):
        with patch.object(hardware_audit.subprocess, "run") as run_mock:
            result = hardware_audit.wipe_disk_interactive("/dev/test")
        self.assertIn("Refused", result)
        run_mock.assert_not_called()

    def test_wrong_confirmation_aborts(self):
        with patch.object(hardware_audit, "validate_wipe_target", return_value=Path("/dev/test")):
            with patch.object(hardware_audit, "run_command", return_value="target"), \
                    patch.object(hardware_audit.shutil, "which", return_value="/bin/tool"):
                result = hardware_audit.wipe_disk_interactive(
                    "/dev/test",
                    confirmation_input=lambda prompt: "NO",
                    confirmation_token="ERASE_DATA_PERMANENTLY",
                )
        self.assertEqual(result, "Aborted by operator")

    def test_wipe_requires_explicit_cli_confirmation(self):
        with patch.object(hardware_audit, "platform", autospec=True) as platform_mock:
            platform_mock.system.return_value = "Linux"
            with patch.object(hardware_audit, "get_system_info", return_value={}):
                with patch.object(hardware_audit, "get_battery_info", return_value={}):
                    with patch.object(hardware_audit, "get_storage_info", return_value=[]):
                        with patch.object(hardware_audit, "generate_html_report"):
                            result = hardware_audit.main(["--wipe", "/dev/test"])
        self.assertEqual(result, 2)

    def test_linux_wipe_dry_run_never_executes(self):
        with patch.object(hardware_audit.platform, "system", return_value="Linux"):
            with patch.object(hardware_audit, "validate_wipe_target", return_value=Path("/dev/nvme0n1")):
                with patch.object(hardware_audit.subprocess, "run") as run_mock:
                    plan = hardware_audit.build_wipe_plan("/dev/nvme0n1")
        self.assertTrue(plan["supported"])
        run_mock.assert_not_called()
        self.assertIn("nvme", plan["command"])

    def test_macos_wipe_dry_run_never_executes(self):
        with patch.object(hardware_audit.platform, "system", return_value="Darwin"):
            with patch.object(hardware_audit.subprocess, "run") as run_mock:
                plan = hardware_audit.build_wipe_plan("/dev/disk0")
        self.assertFalse(plan["supported"])
        run_mock.assert_not_called()

    def test_windows_wipe_dry_run_never_executes(self):
        with patch.object(hardware_audit.platform, "system", return_value="Windows"):
            with patch.object(hardware_audit.subprocess, "run") as run_mock:
                plan = hardware_audit.build_wipe_plan("\\\\.\\PHYSICALDRIVE0")
        self.assertFalse(plan["supported"])
        run_mock.assert_not_called()


class ReportTest(unittest.TestCase):
    def test_generates_html_report(self):
        system = {
            "date": "2026-12-20 12:00",
            "manufacturer": "Test & Co",
            "model": "<Test Model>",
            "serial": "ABC123",
            "cpu": "Test CPU",
            "ram_gb": "16.0 GiB",
        }
        battery = {"status": "No battery detected"}
        disks = [{
            "path": "/dev/test",
            "model": "Test Disk",
            "size": "1.0 GiB",
            "type": "SSD",
            "capacity_theoretical": "1.0 GB",
            "capacity_practical": "1.0 GiB",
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
        self.assertIn("Sale Readiness Overview", report)
        self.assertIn("Overall status", report)
        self.assertIn("Theoretical / Practical Capacity", report)
        self.assertIn("Type: Not reported", report)
        self.assertIn("<title>Hardware Audit Report</title>", report)
        self.assertIn("<h1>Hardware Audit Report</h1>", report)
        self.assertIn("Total SSD / HDD Capacity", report)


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


def lsblk(kind="disk", mountpoint=None, children=()):
    return json.dumps({"blockdevices": [{
        "name": "sda", "type": kind, "mountpoint": mountpoint,
        "children": list(children),
    }]})


@unittest.skipUnless(os.name == "posix", "uses /dev paths")
class WipeTargetTest(unittest.TestCase):
    """The target check must refuse whenever a disk is, or might be, in use."""

    def validate(self, output, open_error=None):
        with patch.object(hardware_audit.platform, "system", return_value="Linux"), \
                patch.object(Path, "resolve", lambda self, strict=False: Path("/dev/sda")), \
                patch.object(Path, "is_block_device", return_value=True), \
                patch.object(hardware_audit, "run_command", return_value=output), \
                patch.object(hardware_audit.os, "open", side_effect=open_error, return_value=9), \
                patch.object(hardware_audit.os, "close"):
            return hardware_audit.validate_wipe_target("/dev/sda")

    def test_accepts_unused_disk(self):
        part = {"name": "sda1", "type": "part", "mountpoint": None}
        self.assertEqual(self.validate(lsblk(children=[part])), Path("/dev/sda"))

    def test_refuses_mounted_partition_and_swap(self):
        for mountpoint in ("/", "[SWAP]"):
            part = {"name": "sda1", "type": "part", "mountpoint": mountpoint}
            with self.assertRaisesRegex(ValueError, "mounted"):
                self.validate(lsblk(children=[part]))

    def test_refuses_lvm_or_luks_on_partition(self):
        mapper = {"name": "root", "type": "crypt", "mountpoint": None}
        part = {"name": "sda1", "type": "part", "mountpoint": None, "children": [mapper]}
        with self.assertRaisesRegex(ValueError, "in use"):
            self.validate(lsblk(children=[part]))

    def test_refuses_partition(self):
        with self.assertRaisesRegex(ValueError, "whole disk"):
            self.validate(lsblk(kind="part"))

    def test_refuses_when_lsblk_fails(self):
        for output in ("", "garbage", "{}", '{"blockdevices": []}'):
            with self.assertRaisesRegex(ValueError, "refusing"):
                self.validate(output)

    def test_refuses_when_kernel_reports_disk_busy(self):
        with self.assertRaisesRegex(ValueError, "in use"):
            self.validate(lsblk(), OSError(errno.EBUSY, "busy"))

    def test_refuses_when_disk_cannot_be_opened(self):
        with self.assertRaisesRegex(ValueError, "root"):
            self.validate(lsblk(), PermissionError(errno.EACCES, "denied"))


@unittest.skipUnless(os.name == "posix", "uses /dev paths")
class WipeExecutionTest(unittest.TestCase):
    def wipe(self, path="/dev/sda", answer=None, targets=None, **run):
        targets = targets or [Path(path), Path(path)]
        answer = answer or (lambda prompt: f"WIPE {path}")
        with patch.object(hardware_audit, "validate_wipe_target", side_effect=targets), \
                patch.object(hardware_audit, "run_command", return_value="Disk SER1"), \
                patch.object(hardware_audit.shutil, "which", return_value="/bin/tool"), \
                patch.object(hardware_audit, "overwrite_disk", **run) as overwrite_mock, \
                patch.object(hardware_audit.subprocess, "run", **run) as run_mock:
            result = hardware_audit.wipe_disk_interactive(
                path, confirmation_input=answer,
                confirmation_token="ERASE_DATA_PERMANENTLY",
            )
        return result, run_mock if "nvme" in path else overwrite_mock

    def test_success_names_the_erased_disk(self):
        result, run_mock = self.wipe(return_value=Mock(returncode=0))
        self.assertTrue(result.startswith("Successfully erased /dev/sda (Disk SER1)"))
        run_mock.assert_called_once_with(Path("/dev/sda"))

    def test_nvme_uses_format(self):
        _, run_mock = self.wipe("/dev/nvme0n1", return_value=Mock(returncode=0))
        self.assertEqual(run_mock.call_args[0][0][:2], ["nvme", "format"])

    def test_nonzero_exit_and_interrupt_are_failures(self):
        self.assertIn("failed", self.wipe("/dev/nvme0n1", return_value=Mock(returncode=1))[0])
        for error in (KeyboardInterrupt, OSError(errno.EIO, "Input/output error")):
            result = self.wipe(side_effect=error)[0]
            self.assertIn("Erase failed", result)
            self.assertIn("partially", result)

    def test_overwrite_replaces_every_byte(self):
        # The size is deliberately not a multiple of the chunk size.
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "disk"
            target.write_bytes(b"secret" * 1000)
            passes = []
            with patch.object(
                hardware_audit.os, "fsync",
                side_effect=lambda descriptor: passes.append(target.read_bytes()),
            ):
                hardware_audit.overwrite_disk(target, chunk_size=1024)
            self.assertEqual(target.read_bytes(), bytes(6000))
        # Halfway, the random pass had replaced everything with nonzero data.
        self.assertTrue(any(
            b"secret" not in content and content.count(0) < 200 for content in passes
        ))

    def test_target_is_checked_again_after_confirmation(self):
        result, run_mock = self.wipe(targets=[Path("/dev/sda"), ValueError("now mounted")])
        self.assertIn("now mounted", result)
        run_mock.assert_not_called()

    def test_closed_input_aborts(self):
        def closed(prompt):
            raise EOFError
        result, run_mock = self.wipe(answer=closed)
        self.assertEqual(result, "Aborted by operator")
        run_mock.assert_not_called()


class MainTest(unittest.TestCase):
    def run_main(self, wipe_log):
        with patch.object(hardware_audit, "require_root"), \
                patch.object(hardware_audit, "get_system_info", return_value={}), \
                patch.object(hardware_audit, "get_battery_info", return_value={}), \
                patch.object(hardware_audit, "get_storage_info", return_value=[]), \
                patch.object(hardware_audit, "generate_html_report"), \
                patch.object(hardware_audit, "wipe_disk_interactive", return_value=wipe_log):
            return hardware_audit.main(
                ["--wipe", "/dev/sda", "--confirm-wipe", "ERASE_DATA_PERMANENTLY"]
            )

    def test_exit_status_reflects_wipe_result(self):
        self.assertEqual(self.run_main("Successfully erased /dev/sda"), 0)
        self.assertEqual(self.run_main("Erase failed (exit code 1)"), 1)
        self.assertEqual(self.run_main("Aborted by operator"), 1)

    def test_unwritable_output_stops_before_wiping(self):
        with patch.object(hardware_audit, "require_root"), \
                patch.object(hardware_audit, "wipe_disk_interactive") as wipe:
            result = hardware_audit.main([
                "--wipe", "/dev/sda", "--confirm-wipe", "ERASE_DATA_PERMANENTLY",
                "--out", "/no/such/directory/report.html",
            ])
        self.assertEqual(result, 2)
        wipe.assert_not_called()


class SaleSummaryTest(unittest.TestCase):
    def overall(self, *statuses):
        disks = [{"model": "D", "type": "SSD", "smart": status} for status in statuses]
        return hardware_audit.build_sale_summary({}, {}, disks, "none")["overall"]

    def test_only_verified_healthy_storage_is_ready(self):
        self.assertEqual(self.overall("PASSED"), "Ready for resale review")
        self.assertEqual(self.overall("Healthy"), "Ready for resale review")
        self.assertEqual(self.overall("PASSED", "Unknown"), "Needs verification")
        self.assertEqual(self.overall("Not reported"), "Needs verification")
        for status in ("FAILED!", "Failing", "Unhealthy", "Warning"):
            self.assertEqual(self.overall("PASSED", status), "Attention required")


class LinuxTest(unittest.TestCase):
    def storage(self, devices, smart="SMART overall-health self-assessment test result: PASSED"):
        def run(command, **kwargs):
            return json.dumps({"blockdevices": devices}) if command[0] == "lsblk" else smart
        with patch.object(hardware_audit.platform, "system", return_value="Linux"), \
                patch.object(hardware_audit, "run_command", side_effect=run):
            return hardware_audit.get_storage_info()

    def test_detects_rotational_disks_in_old_and_new_lsblk_output(self):
        for rota, expected in ((True, "HDD"), ("1", "HDD"), (False, "SSD"), ("0", "SSD")):
            disks = self.storage([
                {"name": "sda", "type": "disk", "size": 1000, "rota": rota, "tran": "sata"},
            ])
            self.assertEqual(disks[0]["type"], expected)
            self.assertEqual(disks[0]["smart"], "PASSED")

    def test_skips_live_medium_and_virtual_disks(self):
        disks = self.storage([
            {"name": "sdb", "type": "disk", "size": 1000,
             "children": [{"name": "sdb1", "type": "part", "mountpoint": "/cdrom"}]},
            {"name": "zram0", "type": "disk", "size": 1000},
            {"name": "sdc", "type": "disk", "size": 0},
            {"name": "sda", "type": "disk", "size": 1000},
        ])
        self.assertEqual([disk["path"] for disk in disks], ["/dev/sda"])

    def test_sums_memory_modules(self):
        info = hardware_audit.parse_dmidecode_memory(
            "Memory Device\n\tSize: 8 GB\n\tType: DDR4\n\tSpeed: 3200 MT/s\n"
            "Memory Device\n\tSize: 8192 MB\n\tType: DDR4\n\tSpeed: 3200 MT/s\n"
            "Memory Device\n\tSize: No Module Installed\n\tType: Unknown\n\tSpeed: Unknown\n"
        )
        self.assertEqual(
            (info["bytes"], info["count"], info["type"], info["speed"]),
            (16 * 1024 ** 3, 2, "DDR4", "3200 MT/s"),
        )

    def test_battery_reports_chemistry_and_correct_unit(self):
        with tempfile.TemporaryDirectory() as directory:
            battery = Path(directory) / "BAT0"
            battery.mkdir()
            for name, value in (("charge_full_design", "4000000"), ("charge_full", "3000000"),
                                ("cycle_count", "12"), ("technology", "Li-ion")):
                (battery / name).write_text(value, encoding="utf-8")
            with patch.object(hardware_audit.platform, "system", return_value="Linux"), \
                    patch.object(hardware_audit, "POWER_SUPPLY_PATH", Path(directory)):
                info = hardware_audit.get_battery_info()
        self.assertEqual(info["health"], "75.0%")
        self.assertEqual(info["type"], "Li-ion")
        self.assertEqual(info["design_capacity"], "4000 mAh")


class CommandTest(unittest.TestCase):
    def test_failed_command_does_not_leak_error_text(self):
        script = "import sys; print('partial'); sys.exit(4)"
        self.assertEqual(hardware_audit.run_command([sys.executable, "-c", script]), "")
        self.assertEqual(
            hardware_audit.run_command([sys.executable, "-c", script], allow_failure=True),
            "partial",
        )


class OperatorTest(unittest.TestCase):
    def report(self, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.html"
            hardware_audit.generate_html_report(
                {}, {"status": "None"}, [], output_file=output, **kwargs
            )
            return output.read_text(encoding="utf-8")

    def test_operator_is_optional_and_escaped(self):
        self.assertNotIn("Performed by", self.report())
        self.assertIn("Example &amp; Co", self.report(operator="Example & Co"))

    def test_every_report_carries_a_disclaimer(self):
        for wipe_log in ("none", "Successfully erased /dev/sda"):
            report = self.report(wipe_log=wipe_log)
            self.assertIn("without warranty", report)
            self.assertIn("not a certificate", report)

    def test_erasure_report_states_its_limits(self):
        self.assertIn("not independently verified", self.report(wipe_log="Successfully erased /dev/sda"))
        self.assertNotIn("not independently verified", self.report())


if __name__ == "__main__":
    unittest.main()
