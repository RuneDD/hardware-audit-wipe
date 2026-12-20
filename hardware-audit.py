#!/usr/bin/env python3
"""Collect local hardware diagnostics and optionally erase a selected disk."""

import argparse
import datetime
import html
import json
import os
import platform
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys


DEFAULT_OUTPUT = "audit_report.html"


def run_command(command, timeout=30):
    """Run a command without a shell and return its combined text output."""
    executable = shutil.which(command[0])
    if executable is None:
        return ""

    try:
        result = subprocess.run(
            [executable, *command[1:]],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Error: {exc}"

    output = result.stdout.strip()
    if result.returncode != 0:
        error = result.stderr.strip()
        if error:
            return f"Error: {error}"
        if output:
            return f"Error: {output}"
        return f"Error: command exited with status {result.returncode}"
    return output


def run_powershell(script):
    """Run a PowerShell script and return JSON or text output."""
    executable = shutil.which("pwsh") or shutil.which("powershell")
    if executable is None:
        return ""
    try:
        result = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Error: {exc}"

    if result.returncode != 0:
        return f"Error: {result.stderr.strip()}"
    return result.stdout.strip()


def require_root():
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise PermissionError(
            "This script must be run as root (sudo) to access hardware and disk information."
        )


def get_system_info():
    """Collect basic system hardware information."""
    if platform.system() == "Windows":
        script = (
            "$computer = Get-CimInstance Win32_ComputerSystem;"
            "$processor = Get-CimInstance Win32_Processor | Select-Object -First 1;"
            "$bios = Get-CimInstance Win32_BIOS;"
            "$memory = Get-CimInstance Win32_PhysicalMemory | Select-Object -First 1;"
            "[pscustomobject]@{"
            "Manufacturer=$computer.Manufacturer;"
            "Model=$computer.Model;"
            "Serial=$bios.SerialNumber;"
            "CPU=$processor.Name;"
            "RAMBytes=$computer.TotalPhysicalMemory;"
            "RAMType=$memory.SMBIOSMemoryType;"
            "RAMSpeed=$memory.Speed;"
            "RAMSlots=($memory.Count)"
            "} | ConvertTo-Json -Compress"
        )
        raw = run_powershell(script)
        try:
            item = json.loads(raw)
        except json.JSONDecodeError:
            item = {}

        return {
            "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "os": f"Windows {platform.release()}",
            "manufacturer": item.get("Manufacturer") or "",
            "model": item.get("Model") or "",
            "serial": item.get("Serial") or "",
            "cpu": item.get("CPU") or "",
            "ram_gb": format_bytes(item.get("RAMBytes"))
            if item.get("RAMBytes") is not None
            else "",
            "ram_type": windows_memory_type(item.get("RAMType")),
            "ram_speed": f"{item.get('RAMSpeed')} MHz"
            if item.get("RAMSpeed")
            else "Not reported",
            "ram_slots": "System memory module",
        }

    if platform.system() == "Darwin":
        hardware = run_command(
            ["system_profiler", "SPHardwareDataType", "-json"],
            timeout=60,
        )
        try:
            hardware_data = json.loads(hardware)
            item = hardware_data.get("SPHardwareDataType", [{}])[0]
        except (json.JSONDecodeError, IndexError):
            item = {}

        model = item.get("machine_model") or item.get("machine_name") or ""
        memory = item.get("physical_memory") or ""
        chip = (
            item.get("chip")
            or item.get("chip_type")
            or item.get("cpu_type")
            or ""
        )
        ram_details_raw = run_command(
            ["system_profiler", "SPMemoryDataType", "-json"],
            timeout=60,
        )
        ram_type = "Unified memory" if "Apple" in chip else "Not reported"
        ram_speed = "Integrated"
        try:
            ram_details = json.loads(ram_details_raw)
            ram_items = ram_details.get("SPMemoryDataType", [])
            if ram_items:
                text = json.dumps(ram_items)
                if '"type"' in text.lower():
                    ram_type = "DDR4/DDR5 or unified memory"
                for key, value in ram_items[0].items():
                    key_lower = str(key).lower()
                    if "speed" in key_lower:
                        ram_speed = str(value)
        except json.JSONDecodeError:
            pass
        return {
            "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "os": f"macOS {platform.mac_ver()[0]}",
            "manufacturer": "Apple",
            "model": model,
            "serial": item.get("serial_number") or "",
            "cpu": chip,
            "ram_gb": memory,
            "ram_type": ram_type,
            "ram_speed": ram_speed,
            "ram_slots": "Unified/soldered or system memory module",
        }

    ram_type = run_command(
        ["dmidecode", "-t", "memory"],
        timeout=30,
    )
    ram_type_match = "Not reported"
    ram_speed_match = "Not reported"
    for line in ram_type.splitlines():
        line = line.strip()
        if line.startswith("Type:") and line != "Type: Unknown":
            ram_type_match = line.split(":", 1)[1].strip()
        if line.startswith("Speed:") and "Unknown" not in line:
            ram_speed_match = line.split(":", 1)[1].strip()

    return {
        "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "os": f"{platform.system()} {platform.release()}",
        "manufacturer": run_command(["dmidecode", "-s", "system-manufacturer"]),
        "model": run_command(["dmidecode", "-s", "system-product-name"]),
        "serial": run_command(["dmidecode", "-s", "system-serial-number"]),
        "cpu": run_command(["lscpu"]),
        "ram_gb": run_command(["free", "-g"]),
        "ram_type": ram_type_match,
        "ram_speed": ram_speed_match,
        "ram_slots": "System memory module",
    }


def get_battery_info():
    """Read battery health directly from the Linux power supply sysfs."""
    if platform.system() == "Windows":
        script = (
            "$battery = Get-CimInstance Win32_Battery | Select-Object -First 1;"
            "if ($battery) {"
            "[pscustomobject]@{"
            "Present=$true;"
            "Estimate=$battery.EstimatedChargeRemaining;"
            "Status=$battery.Status;"
            "Chemistry=$battery.Chemistry;"
            "DesignVoltage=$battery.DesignVoltage;"
            "}"
            "} else { [pscustomobject]@{ Present=$false } }"
            " | ConvertTo-Json -Compress"
        )
        raw = run_powershell(script)
        try:
            battery = json.loads(raw)
        except json.JSONDecodeError:
            return {"status": "Battery status could not be read"}

        if not battery.get("Present"):
            return {"status": "No battery detected (desktop or missing battery)"}

        estimate = battery.get("Estimate")
        status = battery.get("Status")
        details = []
        if estimate is not None:
            details.append(f"Charge: {estimate}%")
        if status:
            details.append(f"Status: {status}")
        return {
            "status": "; ".join(details) if details else "Battery detected",
            "type": windows_battery_type(battery.get("Chemistry")),
            "health": "Not reported",
            "cycles": "Not reported",
        }

    if platform.system() == "Darwin":
        raw = run_command(["ioreg", "-r", "-c", "AppleSmartBattery", "-a"], timeout=30)
        if not raw:
            return {"status": "No battery detected (desktop or missing battery)"}
        try:
            entries = plistlib.loads(raw.encode("utf-8"))
            battery = entries[0] if entries else {}
        except (plistlib.InvalidFileException, ValueError, IndexError):
            return {"status": "Battery status could not be read"}

        design = battery.get("DesignCapacity")
        current = (
            battery.get("NominalChargeCapacity")
            or battery.get("AppleRawMaxCapacity")
            or battery.get("MaxCapacity")
        )
        cycles = battery.get("CycleCount")
        if design is None or current is None:
            return {"status": "Battery information is not available"}

        try:
            health = round((int(current) / int(design)) * 100, 1)
        except (TypeError, ValueError, ZeroDivisionError):
            health = "N/A"

        return {
            "health": f"{health}%",
            "cycles": str(cycles) if cycles is not None else "N/A",
            "type": "Lithium-ion",
            "design_capacity": f"{design} mAh",
            "current_capacity": f"{current} mAh",
        }

    battery_paths = sorted(Path("/sys/class/power_supply").glob("BAT*"))
    if not battery_paths:
        return {"status": "No battery detected (desktop or missing battery)"}

    battery = battery_paths[0]
    info = {}
    for label, filename in (
        ("cycles", "cycle_count"),
        ("design_capacity", "energy_full_design"),
        ("current_capacity", "energy_full"),
    ):
        path = battery / filename
        if not path.exists() and filename.startswith("energy_"):
            path = battery / filename.replace("energy_", "charge_", 1)
        info[label] = path.read_text(encoding="utf-8").strip() if path.exists() else "N/A"

    try:
        health = round(
            int(info["current_capacity"]) / int(info["design_capacity"]) * 100,
            1,
        )
        info["health"] = f"{health}%"
    except (ValueError, ZeroDivisionError):
        info["health"] = "N/A"
    type_path = battery / "type"
    info["type"] = type_path.read_text(encoding="utf-8").strip() if type_path.exists() else "Not reported"
    info["design_capacity"] = f"{info['design_capacity']} microWh"
    info["current_capacity"] = f"{info['current_capacity']} microWh"
    return info


def get_storage_info():
    """List physical disks and retrieve available SMART health status."""
    if platform.system() == "Windows":
        script = (
            "Get-CimInstance Win32_DiskDrive | ForEach-Object {"
            "[pscustomobject]@{"
            "Path=$_.DeviceID;"
            "Model=$_.Model;"
            "Size=$_.Size;"
            "Serial=$_.SerialNumber;"
            "Interface=$_.InterfaceType;"
            "MediaType=$_.MediaType;"
            "BusType=$_.BusType;"
            "SMART='Not reported'"
            "}"
            "} | ConvertTo-Json -Compress"
        )
        raw = run_powershell(script)
        if not raw:
            return []
        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            return []

        if isinstance(items, dict):
            items = [items]

        disks = []
        for item in items:
            disks.append(
                {
                    "path": item.get("Path") or "Unknown",
                    "model": item.get("Model") or "Unknown",
                    "raw_size_bytes": item.get("Size"),
                    "size": format_bytes(item.get("Size")) if item.get("Size") is not None else "Unknown",
                    "capacity_theoretical": format_capacity(item.get("Size"))[0],
                    "capacity_practical": format_capacity(item.get("Size"))[1],
                    "serial": item.get("Serial") or "Not reported",
                    "interface": item.get("Interface") or "Unknown",
                    "type": item.get("MediaType") or item.get("BusType") or "Not reported",
                    "smart": item.get("SMART") or "Not reported",
                }
            )
        return disks

    if platform.system() == "Darwin":
        raw = run_command(["diskutil", "list", "-plist"], timeout=30)
        if not raw:
            return []
        try:
            disk_list = plistlib.loads(raw.encode("utf-8"))
        except (plistlib.InvalidFileException, ValueError):
            return []

        disks = []
        for identifier in disk_list.get("WholeDisks", []):
            info_raw = run_command(
                ["diskutil", "info", "-plist", identifier],
                timeout=30,
            )
            if not info_raw:
                continue
            try:
                info = plistlib.loads(info_raw.encode("utf-8"))
            except (plistlib.InvalidFileException, ValueError):
                continue

            if info.get("VirtualOrPhysical") == "Virtual":
                continue

            smart_status = (
                info.get("SMARTStatus")
                or info.get("SmartStatus")
                or "Not reported"
            )
            disks.append(
                {
                    "path": info.get("DeviceNode") or f"/dev/{identifier}",
                    "model": info.get("MediaName") or info.get("DeviceModel") or "Unknown",
                    "raw_size_bytes": info.get("TotalSize"),
                    "size": format_bytes(info.get("TotalSize")) if isinstance(info.get("TotalSize"), (int, float)) else "Unknown",
                    "capacity_theoretical": format_capacity(info.get("TotalSize"))[0],
                    "capacity_practical": format_capacity(info.get("TotalSize"))[1],
                    "serial": (
                        info.get("SerialNumber")
                        or info.get("DiskUUID")
                        or info.get("VolumeName")
                        or "Not reported"
                    ),
                    "interface": info.get("Protocol") or "Unknown",
                    "type": "SSD/NVMe" if "nvme" in str(info.get("Protocol", "")).lower() or "ssd" in str(info.get("MediaName", "")).lower() else (info.get("Protocol") or "Not reported"),
                    "smart": str(smart_status),
                }
            )
        return disks

    disks_json = run_command(
        [
            "lsblk",
            "-J",
            "-d",
            "-b",
            "-o",
            "NAME,MODEL,SIZE,TYPE,SERIAL,TRAN,ROTA",
        ]
    )
    disks = []
    if not disks_json:
        return disks

    try:
        data = json.loads(disks_json)
    except json.JSONDecodeError:
        return disks

    for disk in data.get("blockdevices", []):
        if disk.get("type") != "disk":
            continue

        device = f"/dev/{disk['name']}"
        smart_output = run_command(["smartctl", "-H", device])
        smart_status = "Unknown"
        for line in smart_output.splitlines():
            lower = line.lower()
            if "test result" in lower or "health status" in lower:
                smart_status = line.split(":", 1)[-1].strip()
                break

        size_bytes = disk.get("size")
        try:
            size = format_bytes(int(size_bytes))
            theoretical, practical = format_capacity(int(size_bytes))
        except (TypeError, ValueError):
            size = "Unknown"
            theoretical, practical = "Unknown", "Unknown"

        rotational = str(disk.get("rota", "")).lower() == "1"
        storage_type = "HDD" if rotational else ("SSD" if disk.get("tran") else "SSD/Storage")

        disks.append(
            {
                "path": device,
                "model": disk.get("model") or "Unknown",
                "raw_size_bytes": int(size_bytes) if size_bytes is not None else None,
                "size": size,
                "capacity_theoretical": theoretical,
                "capacity_practical": practical,
                "serial": disk.get("serial") or "Unknown",
                "interface": disk.get("tran") or "Unknown",
                "type": storage_type,
                "smart": smart_status,
            }
        )
    return disks


def format_bytes(value):
    """Format a byte count using binary units."""
    units = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")
    size = float(value)
    for unit in units:
        if abs(size) < 1024.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{value} B"


def format_decimal_bytes(value):
    """Format a byte count using SI decimal units."""
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "Not reported"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    for unit in units:
        if abs(size) < 1000.0 or unit == units[-1]:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1000.0
    return f"{value} B"


def format_capacity(value):
    """Return theoretical (SI) and practical (binary) capacity labels."""
    if value is None:
        return "Not reported", "Not reported"
    return format_decimal_bytes(value), format_bytes(value)


def windows_memory_type(value):
    """Translate SMBIOSMemoryType values returned by Windows CIM."""
    types = {
        20: "DDR",
        21: "DDR2",
        22: "DDR2 FB-DIMM",
        24: "DDR3",
        26: "DDR4",
        34: "DDR5",
    }
    try:
        return types.get(int(value), f"Type {value}")
    except (TypeError, ValueError):
        return "Not reported"


def windows_battery_type(value):
    """Translate Win32_Battery Chemistry values."""
    types = {
        1: "Other",
        2: "Unknown",
        3: "Lead-acid",
        4: "Nickel-cadmium",
        5: "Nickel-metal hydride",
        6: "Lithium-ion",
        7: "Zinc-air",
        8: "Lithium-polymer",
    }
    try:
        return types.get(int(value), f"Type {value}")
    except (TypeError, ValueError):
        return "Not reported"


def marketed_storage_capacity(model, raw_bytes):
    """Estimate marketed capacity for model names that encode an Apple SSD size."""
    import re

    match = re.search(r"\bAP(?:0)?([0-9]{3,4})[A-Z]*\b", str(model), re.IGNORECASE)
    if match:
        digits = int(match.group(1))
        if 128 <= digits <= 8192:
            return f"{digits} GB"
    return format_capacity(raw_bytes)[0] if raw_bytes is not None else "Not reported"


def build_storage_totals(disks):
    """Group physical disks by model and storage type and sum their capacity."""
    groups = {}
    for disk in disks:
        model = str(disk.get("model") or "Unknown")
        storage_type = str(disk.get("type") or "Not reported")
        key = (model, storage_type)
        group = groups.setdefault(
            key,
            {
                "model": model,
                "type": storage_type,
                "count": 0,
                "raw_bytes": 0,
            },
        )
        group["count"] += 1
        try:
            group["raw_bytes"] += int(disk.get("raw_size_bytes") or 0)
        except (TypeError, ValueError):
            pass

    totals = []
    for group in groups.values():
        raw_bytes = group["raw_bytes"] or None
        totals.append(
            {
                **group,
                "marketed": marketed_storage_capacity(group["model"], raw_bytes),
                "theoretical": format_capacity(raw_bytes)[0],
                "practical": format_capacity(raw_bytes)[1],
            }
        )
    return sorted(totals, key=lambda item: (item["model"].lower(), item["type"].lower()))


def escape(value):
    return html.escape(str(value), quote=True)


def report_title(wipe_log):
    """Use certificate wording only after a successful data-erasure operation."""
    return (
        "Hardware Audit &amp; Data Erasure Certificate"
        if "successfully erased" in wipe_log.lower()
        else "Hardware Audit Report"
    )


def build_sale_summary(system_info, battery_info, disks, wipe_log):
    """Build a concise, print-friendly resale condition overview."""
    battery_status = "Not reported"
    battery_detail = "No battery data available"
    if "health" in battery_info:
        battery_status = battery_info["health"]
        battery_detail = f"{battery_info['cycles']} cycles"
    elif "status" in battery_info:
        battery_detail = battery_info["status"]
    battery_detail = (
        f"{battery_info.get('type', 'Type not reported')} | {battery_detail}"
    )

    storage_statuses = [str(disk.get("smart", "Unknown")).lower() for disk in disks]
    if not disks:
        storage_status = "Not detected"
    elif any("fail" in status or "bad" in status or "error" in status for status in storage_statuses):
        storage_status = "Attention required"
    elif any("pass" in status or "verified" in status or "good" in status for status in storage_statuses):
        storage_status = "Healthy"
    else:
        storage_status = "Verify manually"

    storage_totals = build_storage_totals(disks)
    storage_detail = ", ".join(
        (
            f"{total['count']}x {total['model']} "
            f"({total['marketed']})"
        )
        for total in storage_totals
    ) or "No physical storage detected"

    wipe_lower = wipe_log.lower()
    if "successfully erased" in wipe_lower:
        wipe_status = "Completed"
    elif "aborted" in wipe_lower or "failed" in wipe_lower:
        wipe_status = "Attention required"
    else:
        wipe_status = "Not performed"

    if storage_status == "Attention required" or wipe_status == "Attention required":
        overall = "Attention required"
    elif not disks:
        overall = "Needs verification"
    else:
        overall = "Ready for resale review"

    return {
        "overall": overall,
        "battery_status": battery_status,
        "battery_detail": battery_detail,
        "storage_status": storage_status,
        "storage_detail": storage_detail,
        "wipe_status": wipe_status,
    }


def generate_html_report(
    system_info,
    battery_info,
    disks,
    wipe_log="Hardware inspection only (no wipe performed)",
    output_file=DEFAULT_OUTPUT,
):
    sale_summary = build_sale_summary(system_info, battery_info, disks, wipe_log)
    report_title_text = report_title(wipe_log)
    storage_totals = build_storage_totals(disks)
    storage_total_rows = "".join(
        (
            "<tr>"
            f"<td>{escape(total['model'])}</td>"
            f"<td>{escape(total['type'])}</td>"
            f"<td>{escape(total['count'])}</td>"
            f"<td><strong>{escape(total['marketed'])}</strong>"
            f"<br><small>Combined: {escape(total['theoretical'])} decimal / "
            f"{escape(total['practical'])} binary</small></td>"
            "</tr>"
        )
        for total in storage_totals
    )
    disk_rows = "".join(
        (
            "<tr>"
            f"<td>{escape(disk['path'])}</td>"
            f"<td>{escape(disk['model'])}</td>"
            f"<td>{escape(disk.get('type') or 'Not reported')}</td>"
            f"<td>{escape(disk.get('capacity_theoretical') or disk['size'])}<br><small>Practical: {escape(disk.get('capacity_practical') or disk['size'])}</small></td>"
            f"<td>{escape(disk['serial'])}</td>"
            f"<td><strong>{escape(disk['smart'])}</strong></td>"
            "</tr>"
        )
        for disk in disks
    )

    if "health" in battery_info:
        battery_html = (
            f"<p><strong>Health:</strong> {escape(battery_info['health'])} "
            f"| <strong>Cycle Count:</strong> {escape(battery_info['cycles'])} "
            f"| <strong>Type:</strong> {escape(battery_info.get('type') or 'Not reported')}</p>"
        )
        design_capacity = battery_info.get("design_capacity")
        current_capacity = battery_info.get("current_capacity")
        if design_capacity or current_capacity:
            battery_html += (
                f"<p><strong>Design Capacity:</strong> {escape(design_capacity or 'Not reported')} "
                f"| <strong>Current Capacity:</strong> {escape(current_capacity or 'Not reported')}</p>"
            )
    else:
        battery_html = (
            f"<p>{escape(battery_info['status'])}"
            f" | <strong>Type:</strong> {escape(battery_info.get('type') or 'Not reported')}</p>"
        )

    cpu = system_info["cpu"]
    ram = system_info["ram_gb"]
    if cpu:
        cpu_line = next(
            (line.strip() for line in cpu.splitlines() if "Model name:" in line),
            cpu.splitlines()[0].strip(),
        )
    else:
        cpu_line = "Unknown"
    if ram:
        ram_line = next(
            (
                f"{line.split()[1]} GB"
                for line in ram.splitlines()
                if line.startswith("Mem:")
            ),
            ram,
        )
    else:
        ram_line = "Unknown"

    report = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{report_title_text}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1a1a1a; max-width: 800px; margin: 40px auto; padding: 20px; border: 1px solid #e0e0e0; }}
    h1 {{ border-bottom: 2px solid #000; padding-bottom: 10px; font-size: 22px; }}
    h2 {{ margin-top: 25px; font-size: 16px; color: #333; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 10px; }}
    th, td {{ border: 1px solid #ddd; padding: 8px; text-align: left; font-size: 13px; }}
    th {{ background-color: #f4f4f4; }}
    .badge {{ background: #eef6ee; color: #1b5e20; padding: 4px 8px; border-radius: 4px; font-weight: bold; font-size: 12px; }}
    .summary {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin: 20px 0; }}
    .card {{ border: 1px solid #ddd; border-radius: 6px; padding: 12px; background: #fafafa; }}
    .card strong {{ display: block; margin-bottom: 4px; }}
    .overall {{ grid-column: 1 / -1; background: #edf5ff; border-color: #b8d3ef; }}
    .footer {{ margin-top: 40px; font-size: 12px; color: #666; border-top: 1px solid #eee; padding-top: 10px; }}
    @media (max-width: 600px) {{ .summary {{ grid-template-columns: 1fr; }} .overall {{ grid-column: auto; }} }}
  </style>
</head>
<body>
  <h1>{report_title_text}</h1>
  <p><strong>Date:</strong> {escape(system_info['date'])} &nbsp;|&nbsp; <strong>Performed by:</strong> IntOps BV</p>
  <h2>Sale Readiness Overview</h2>
  <div class="summary">
    <div class="card overall"><strong>Overall status</strong>{escape(sale_summary['overall'])}</div>
    <div class="card"><strong>Device</strong>{escape(system_info.get('manufacturer') or 'Unknown')} {escape(system_info.get('model') or 'Unknown')}<br>{escape(system_info.get('os') or 'Operating system not reported')}</div>
    <div class="card"><strong>Battery</strong>{escape(sale_summary['battery_status'])}<br>{escape(sale_summary['battery_detail'])}</div>
    <div class="card"><strong>Storage</strong>{escape(sale_summary['storage_status'])}<br>{escape(sale_summary['storage_detail'])}</div>
    <div class="card"><strong>Data erasure</strong>{escape(sale_summary['wipe_status'])}</div>
  </div>
  <h2>1. System Information</h2>
  <table>
    <tr><th>Manufacturer &amp; Model</th><td>{escape(system_info['manufacturer'])} {escape(system_info['model'])}</td></tr>
    <tr><th>Serial Number</th><td>{escape(system_info['serial'])}</td></tr>
    <tr><th>Processor (CPU)</th><td>{escape(cpu_line.replace('Model name:', '').strip())}</td></tr>
    <tr><th>Memory (RAM)</th><td>{escape(ram_line)}<br><small>Type: {escape(system_info.get('ram_type') or 'Not reported')} | Speed: {escape(system_info.get('ram_speed') or 'Not reported')} | {escape(system_info.get('ram_slots') or 'Configuration not reported')}</small></td></tr>
  </table>
  <h2>2. Battery Status</h2>
  {battery_html}
  <h2>3. Total SSD / HDD Capacity</h2>
  <table>
    <tr><th>Storage Model</th><th>Type</th><th>Devices</th><th>Total Capacity</th></tr>
    {storage_total_rows or '<tr><td colspan="4">No physical storage detected</td></tr>'}
  </table>
  <h2>4. Storage &amp; SMART Health</h2>
  <table>
    <tr><th>Device</th><th>Model</th><th>Type</th><th>Theoretical / Practical Capacity</th><th>Serial</th><th>SMART Status</th></tr>
    {disk_rows or '<tr><td colspan="6">No physical disks detected</td></tr>'}
  </table>
  <h2>5. Data Erasure Log</h2>
  <p><span class="badge">{escape(wipe_log)}</span></p>
  <div class="footer">IntOps BV &mdash; Hardware &amp; Data Security Check. This report was generated locally on the audited device.</div>
</body>
</html>
"""

    output_path = Path(output_file)
    output_path.write_text(report, encoding="utf-8")
    print(f"[+] Report saved to: {output_path}")


def validate_wipe_target(device):
    if platform.system() == "Windows":
        raise ValueError(
            "Interactive disk wiping is not implemented on Windows; use a dedicated "
            "vendor or recovery-environment data sanitization tool instead."
        )

    if platform.system() == "Darwin":
        raise ValueError(
            "Interactive disk wiping is not implemented on macOS; use a dedicated "
            "Apple-supported secure erase procedure instead."
        )

    path = Path(device)
    if not path.is_absolute():
        raise ValueError("Wipe target must be an absolute /dev device path.")
    if not path.exists():
        raise ValueError(f"Device {device} not found.")
    if not path.is_block_device():
        raise ValueError(f"Target {device} is not a block device.")

    mounts = run_command(["findmnt", "-rn", "-o", "SOURCE"])
    if mounts:
        mounted_sources = set(mounts.splitlines())
        if str(path) in mounted_sources:
            raise ValueError(f"Target {device} is mounted and cannot be erased safely.")
        for source in mounted_sources:
            if source.startswith(f"{path}"):
                raise ValueError(f"A partition or mount on {device} is currently mounted.")

    return path


def wipe_disk_interactive(
    device,
    confirmation_input=input,
    confirmation_token=None,
):
    """Safely confirm and erase one selected disk."""
    if confirmation_token != "ERASE_DATA_PERMANENTLY":
        print("[-] Destructive wipe refused: explicit CLI confirmation token is missing.")
        return "Refused (missing confirmation token)"

    try:
        path = validate_wipe_target(device)
    except ValueError as exc:
        print(f"[-] {exc}")
        return f"Failed ({exc})"

    print(f"\n[!] WARNING: All data on {device} will be permanently erased.")
    target_info = run_command(
        ["lsblk", "-d", "-o", "NAME,MODEL,SIZE,SERIAL", str(path)]
    )
    print(f"Target:\n{target_info}")
    confirmation = confirmation_input(
        f"Type exact string 'WIPE {device}' to proceed: "
    )
    if confirmation != f"WIPE {device}":
        print("[-] Aborted.")
        return "Aborted by operator"

    if "nvme" in str(path):
        if shutil.which("nvme") is None:
            print("[-] nvme-cli is not installed.")
            return "Erase failed (nvme-cli missing)"
        print(f"[*] Starting NVMe User Data Erase on {device}...")
        command = ["nvme", "format", str(path), "--ses=1", "--force"]
        method = "NVMe Format (User Data Erase)"
    else:
        if shutil.which("shred") is None:
            print("[-] shred is not installed.")
            return "Erase failed (shred missing)"
        print(f"[*] Starting SATA/USB wipe (one-pass random and zero fill) on {device}...")
        command = ["shred", "-v", "-n", "1", "-z", str(path)]
        method = "Shred (one-pass random and zero fill)"

    try:
        result = subprocess.run(command, check=False)
    except OSError as exc:
        print(f"[-] Erase failed: {exc}")
        return f"Erase failed ({exc})"

    if result.returncode == 0:
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        return f"Successfully erased on {timestamp} via {method}"

    return f"Erase failed (exit code {result.returncode})"


def build_wipe_plan(device):
    """Describe a wipe command without executing any process."""
    operating_system = platform.system()
    if operating_system == "Windows":
        return {
            "supported": False,
            "method": "Not implemented",
            "command": [],
            "reason": "Use a dedicated vendor or Windows recovery-environment tool.",
        }
    if operating_system == "Darwin":
        return {
            "supported": False,
            "method": "Not implemented",
            "command": [],
            "reason": "Use an Apple-supported secure erase procedure.",
        }

    try:
        path = validate_wipe_target(device)
    except ValueError as exc:
        return {
            "supported": False,
            "method": "Not available",
            "command": [],
            "reason": str(exc),
        }

    if "nvme" in str(path):
        command = ["nvme", "format", str(path), "--ses=1", "--force"]
        method = "NVMe format (User Data Erase)"
    else:
        command = ["shred", "-v", "-n", "1", "-z", str(path)]
        method = "One-pass random and zero overwrite"
    return {
        "supported": True,
        "method": method,
        "command": command,
        "reason": "Dry-run only; no destructive command was executed.",
    }


def dry_run_wipe(device):
    """Validate and print an irreversible wipe plan without executing it."""
    plan = build_wipe_plan(device)
    print("[DRY-RUN] No destructive command was executed.")
    print(f"[DRY-RUN] Target: {device}")
    print(f"[DRY-RUN] Method: {plan['method']}")
    print(f"[DRY-RUN] Reason: {plan['reason']}")
    if plan["command"]:
        print("[DRY-RUN] Command:")
        print("  " + " ".join(plan["command"]))
    return plan


def build_parser():
    parser = argparse.ArgumentParser(
        description="Hardware Audit & Secure Data Erasure CLI"
    )
    parser.add_argument(
        "--wipe",
        metavar="DEVICE",
        help="Target block device to securely erase (for example, /dev/nvme0n1)",
    )
    parser.add_argument(
        "--confirm-wipe",
        metavar="TOKEN",
        help="Destructive-operation confirmation token",
    )
    parser.add_argument(
        "--wipe-dry-run",
        metavar="DEVICE",
        help="Validate and display a wipe plan without executing it",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUTPUT,
        help=f"Output filename for the HTML report (default: {DEFAULT_OUTPUT})",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    wipe_log = "Hardware inspection only (no wipe performed)"

    if args.wipe_dry_run:
        plan = dry_run_wipe(args.wipe_dry_run)
        wipe_log = (
            "DRY-RUN only: destructive wipe command was not executed"
            if plan["supported"]
            else f"DRY-RUN only: {plan['reason']}"
        )

    if args.wipe:
        if args.wipe_dry_run:
            print("[-] --wipe and --wipe-dry-run cannot be used together.", file=sys.stderr)
            return 2
        if args.confirm_wipe != "ERASE_DATA_PERMANENTLY":
            print(
                "[-] Destructive wipe refused: pass --confirm-wipe ERASE_DATA_PERMANENTLY "
                "only after independently verifying the target.",
                file=sys.stderr,
            )
            return 2

    if args.wipe:
        try:
            require_root()
        except PermissionError as exc:
            print(f"[-] {exc}", file=sys.stderr)
            return 1

    print("[*] Collecting hardware diagnostics...")
    system_info = get_system_info()
    battery_info = get_battery_info()
    disks = get_storage_info()

    if args.wipe:
        wipe_log = wipe_disk_interactive(
            args.wipe,
            confirmation_token=args.confirm_wipe,
        )

    generate_html_report(
        system_info,
        battery_info,
        disks,
        wipe_log,
        args.out,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
