#!/usr/bin/env python3
# Copyright 2026 IntOps BV
# SPDX-License-Identifier: Apache-2.0
"""Collect local hardware diagnostics and optionally erase a selected disk."""

import argparse
import datetime
import errno
import html
import json
import os
import platform
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys


__version__ = "1.0.0"

DEFAULT_OUTPUT = "audit_report.html"
WIPE_TOKEN = "ERASE_DATA_PERMANENTLY"
POWER_SUPPLY_PATH = Path("/sys/class/power_supply")
DMI_PATH = Path("/sys/class/dmi/id")
# Where common live distributions mount the medium they booted from.
LIVE_MOUNTPOINTS = {
    "/cdrom",
    "/run/archiso/bootmnt",
    "/run/initramfs/live",
    "/run/live/medium",
}


def run_command(command, timeout=30, allow_failure=False):
    """Run a command without a shell and return its standard output.

    Returns an empty string when the command is missing, times out, or fails.
    With allow_failure, output is returned even if the exit status is nonzero.
    """
    executable = shutil.which(command[0])
    if executable is None:
        return ""

    env = dict(os.environ)
    if platform.system() == "Linux":
        env["LC_ALL"] = "C"
    try:
        result = subprocess.run(
            [executable, *command[1:]],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""

    if result.returncode != 0 and not allow_failure:
        return ""
    return result.stdout.strip()


def run_powershell(script):
    """Run a PowerShell script and return its output, or an empty string."""
    executable = "pwsh" if shutil.which("pwsh") else "powershell"
    script = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;" + script
    return run_command(
        [executable, "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=60,
    )


def parse_json_object(raw):
    """Parse a JSON object, returning an empty dict for anything else."""
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def read_text(path):
    """Read a small sysfs-style file, returning an empty string on failure."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def require_root():
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        raise PermissionError(
            "This script must be run as root (sudo) to access hardware and disk information."
        )


def get_system_info():
    """Collect basic system hardware information."""
    collectors = {"Windows": get_windows_system_info, "Darwin": get_macos_system_info}
    info = collectors.get(platform.system(), get_linux_system_info)()
    info["date"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    return info


def get_windows_system_info():
    script = (
        "$computer = Get-CimInstance Win32_ComputerSystem;"
        "$processor = Get-CimInstance Win32_Processor | Select-Object -First 1;"
        "$bios = Get-CimInstance Win32_BIOS;"
        "$memory = @(Get-CimInstance Win32_PhysicalMemory);"
        "[pscustomobject]@{"
        "Manufacturer=$computer.Manufacturer;"
        "Model=$computer.Model;"
        "Serial=$bios.SerialNumber;"
        "CPU=$processor.Name;"
        "RAMBytes=$computer.TotalPhysicalMemory;"
        "RAMInstalledBytes=($memory | Measure-Object -Property Capacity -Sum).Sum;"
        "RAMType=($memory | Select-Object -First 1).SMBIOSMemoryType;"
        "RAMSpeed=($memory | Select-Object -First 1).Speed;"
        "RAMModules=$memory.Count"
        "} | ConvertTo-Json -Compress"
    )
    item = parse_json_object(run_powershell(script))
    ram_bytes = item.get("RAMInstalledBytes") or item.get("RAMBytes")
    return {
        "os": f"Windows {platform.release()}",
        "manufacturer": item.get("Manufacturer") or "",
        "model": item.get("Model") or "",
        "serial": item.get("Serial") or "",
        "cpu": (item.get("CPU") or "").strip(),
        "ram_gb": format_bytes(ram_bytes) if ram_bytes else "",
        "ram_type": windows_memory_type(item.get("RAMType")),
        "ram_speed": f"{item['RAMSpeed']} MT/s" if item.get("RAMSpeed") else "",
        "ram_slots": describe_modules(item.get("RAMModules")),
    }


def get_macos_system_info():
    hardware = parse_json_object(
        run_command(["system_profiler", "SPHardwareDataType", "-json"], timeout=60)
    )
    item = (hardware.get("SPHardwareDataType") or [{}])[0]
    memory = parse_json_object(
        run_command(["system_profiler", "SPMemoryDataType", "-json"], timeout=60)
    )

    # Apple silicon reports one flat entry; Intel Macs nest modules in _items.
    modules = []
    for entry in memory.get("SPMemoryDataType") or []:
        modules.extend(entry.get("_items") or [entry])
    modules = [
        module for module in modules
        if module.get("dimm_type") not in (None, "", "empty")
    ]
    first = modules[0] if modules else {}

    chip = item.get("chip") or item.get("chip_type") or item.get("cpu_type") or ""
    return {
        "os": f"macOS {platform.mac_ver()[0]}",
        "manufacturer": "Apple",
        "model": item.get("machine_model") or item.get("machine_name") or "",
        "serial": item.get("serial_number") or "",
        "cpu": chip,
        "ram_gb": item.get("physical_memory") or "",
        "ram_type": first.get("dimm_type") or "",
        "ram_speed": first.get("dimm_speed") or "",
        "ram_slots": "Unified memory" if "Apple" in chip else describe_modules(len(modules)),
    }


def get_linux_system_info():
    memory = parse_dmidecode_memory(run_command(["dmidecode", "-t", "memory"]))
    ram_bytes = memory["bytes"]
    if not ram_bytes:
        # Usable rather than installed memory, but available without root.
        try:
            ram_bytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (AttributeError, OSError, ValueError):
            ram_bytes = 0

    cpu = re.search(r"^\s*Model name:\s*(.+)$", run_command(["lscpu"]), re.MULTILINE)
    return {
        "os": f"{platform.system()} {platform.release()}",
        "manufacturer": run_command(["dmidecode", "-s", "system-manufacturer"])
        or read_text(DMI_PATH / "sys_vendor"),
        "model": run_command(["dmidecode", "-s", "system-product-name"])
        or read_text(DMI_PATH / "product_name"),
        "serial": run_command(["dmidecode", "-s", "system-serial-number"]),
        "cpu": cpu.group(1).strip() if cpu else "",
        "ram_gb": format_bytes(ram_bytes) if ram_bytes else "",
        "ram_type": memory["type"],
        "ram_speed": memory["speed"],
        "ram_slots": describe_modules(memory["count"]),
    }


def parse_dmidecode_memory(output):
    """Summarize the installed modules in `dmidecode -t memory` output."""
    units = {"MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4}
    summary = {"bytes": 0, "count": 0, "type": "", "speed": ""}
    for block in output.split("Memory Device\n")[1:]:
        fields = {}
        for line in block.splitlines():
            key, separator, value = line.strip().partition(":")
            if separator:
                fields.setdefault(key, value.strip())
        size = re.fullmatch(r"(\d+) (MB|GB|TB)", fields.get("Size", ""))
        if not size:
            continue
        summary["bytes"] += int(size.group(1)) * units[size.group(2)]
        summary["count"] += 1
        for name, field in (("type", "Type"), ("speed", "Speed")):
            value = fields.get(field, "Unknown")
            if not summary[name] and value != "Unknown":
                summary[name] = value
    return summary


def describe_modules(count):
    if not count:
        return ""
    return f"{count} memory module{'' if count == 1 else 's'}"


def get_battery_info():
    """Collect battery health, type, and cycle count where available."""
    if platform.system() == "Windows":
        script = (
            "$battery = Get-CimInstance Win32_Battery | Select-Object -First 1;"
            "[pscustomobject]@{"
            "Present=[bool]$battery;"
            "Estimate=$battery.EstimatedChargeRemaining;"
            "Status=$battery.Status;"
            "Chemistry=$battery.Chemistry"
            "} | ConvertTo-Json -Compress"
        )
        battery = parse_json_object(run_powershell(script))
        if not battery:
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
            health = f"{round(int(current) / int(design) * 100, 1)}%"
        except (TypeError, ValueError, ZeroDivisionError):
            health = "N/A"

        return {
            "health": health,
            "cycles": str(cycles) if cycles is not None else "N/A",
            "type": "Lithium-ion",
            "design_capacity": f"{design} mAh",
            "current_capacity": f"{current} mAh",
        }

    battery_paths = sorted(POWER_SUPPLY_PATH.glob("BAT*"))
    if not battery_paths:
        return {"status": "No battery detected (desktop or missing battery)"}

    # Firmware reports either energy (microwatt-hours) or charge (microamp-hours).
    battery = battery_paths[0]
    prefix, unit = ("energy", "mWh")
    if not (battery / "energy_full").exists():
        prefix, unit = ("charge", "mAh")
    info = {
        "cycles": read_text(battery / "cycle_count") or "N/A",
        "type": read_text(battery / "technology") or "Not reported",
        "health": "N/A",
    }
    try:
        design = int(read_text(battery / f"{prefix}_full_design"))
        current = int(read_text(battery / f"{prefix}_full"))
        info["health"] = f"{round(current / design * 100, 1)}%"
        info["design_capacity"] = f"{round(design / 1000)} {unit}"
        info["current_capacity"] = f"{round(current / 1000)} {unit}"
    except (ValueError, ZeroDivisionError):
        pass
    return info


def get_storage_info():
    """List physical disks and retrieve available SMART health status."""
    if platform.system() == "Windows":
        script = (
            "$physical = @(Get-PhysicalDisk -ErrorAction SilentlyContinue);"
            "Get-CimInstance Win32_DiskDrive | ForEach-Object {"
            "$drive = $_;"
            "$disk = $physical | Where-Object { $_.DeviceId -eq [string]$drive.Index }"
            " | Select-Object -First 1;"
            "[pscustomobject]@{"
            "Path=$drive.DeviceID;"
            "Model=$drive.Model;"
            "Size=$drive.Size;"
            "Serial=$drive.SerialNumber;"
            "Interface=$drive.InterfaceType;"
            "MediaType=[string]$disk.MediaType;"
            "BusType=[string]$disk.BusType;"
            "SMART=[string]$disk.HealthStatus"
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
        items = items or []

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
                    "serial": (item.get("Serial") or "Not reported").strip(),
                    "interface": item.get("BusType") or item.get("Interface") or "Unknown",
                    "type": item.get("MediaType") or "Not reported",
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

            protocol = info.get("BusProtocol") or info.get("Protocol") or "Unknown"
            if info.get("VirtualOrPhysical") == "Virtual" or protocol == "Disk Image":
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
                    "serial": info.get("SerialNumber") or "Not reported",
                    "interface": protocol,
                    "type": {True: "SSD", False: "HDD"}.get(info.get("SolidState"), "Not reported"),
                    "smart": str(smart_status),
                }
            )
        return disks

    # Without -d, lsblk includes partitions, which reveal the live medium.
    raw = run_command(
        ["lsblk", "-J", "-b", "-o", "NAME,MODEL,SIZE,TYPE,SERIAL,TRAN,ROTA,MOUNTPOINT"]
    )
    disks = []
    for disk in parse_json_object(raw).get("blockdevices") or []:
        try:
            size_bytes = int(disk.get("size") or 0)
        except (TypeError, ValueError):
            size_bytes = 0
        if (
            disk.get("type") != "disk"
            or disk["name"].startswith("zram")
            or not size_bytes
            or any(node.get("mountpoint") in LIVE_MOUNTPOINTS for node in walk_devices(disk))
        ):
            continue

        device = f"/dev/{disk['name']}"
        # smartctl uses its exit status as a bit mask, also for failing disks.
        smart_output = run_command(["smartctl", "-H", device], allow_failure=True)
        smart = re.search(
            r"^.*(?:test result|health status):\s*(.+)$",
            smart_output,
            re.IGNORECASE | re.MULTILINE,
        )
        theoretical, practical = format_capacity(size_bytes)
        # lsblk prints ROTA as a boolean or, in older releases, as "0"/"1".
        rotational = str(disk.get("rota")).lower() in ("1", "true")
        disks.append(
            {
                "path": device,
                "model": disk.get("model") or "Unknown",
                "raw_size_bytes": size_bytes,
                "size": format_bytes(size_bytes),
                "capacity_theoretical": theoretical,
                "capacity_practical": practical,
                "serial": disk.get("serial") or "Unknown",
                "interface": disk.get("tran") or "Unknown",
                "type": "HDD" if rotational else "SSD",
                "smart": smart.group(1).strip() if smart else "Unknown",
            }
        )
    return disks


def walk_devices(device):
    """Yield an lsblk device and everything stacked on top of it."""
    yield device
    for child in device.get("children") or []:
        yield from walk_devices(child)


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
    """Translate SMBIOS memory type codes returned by Windows CIM."""
    types = {
        18: "DDR",
        19: "DDR2",
        20: "DDR2 FB-DIMM",
        24: "DDR3",
        26: "DDR4",
        27: "LPDDR",
        28: "LPDDR2",
        29: "LPDDR3",
        30: "LPDDR4",
        34: "DDR5",
        35: "LPDDR5",
    }
    return types.get(value, "Not reported")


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


def marketed_storage_capacity(model, raw_bytes, count=1):
    """Estimate marketed capacity for model names that encode an Apple SSD size."""
    match = re.search(r"\bAP(?:0)?([0-9]{3,4})[A-Z]*\b", str(model), re.IGNORECASE)
    if match:
        digits = int(match.group(1))
        if 128 <= digits <= 8192:
            return f"{digits * count} GB"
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
                "marketed": marketed_storage_capacity(
                    group["model"], raw_bytes, group["count"]
                ),
                "theoretical": format_capacity(raw_bytes)[0],
                "practical": format_capacity(raw_bytes)[1],
            }
        )
    return sorted(totals, key=lambda item: (item["model"].lower(), item["type"].lower()))


def escape(value):
    return html.escape(str(value), quote=True)


def classify_health(status):
    """Reduce a tool-specific disk health string to good, bad, or unknown."""
    words = set(re.findall(r"[a-z]+", str(status).lower()))
    if words & {"bad", "error", "unhealthy", "warning"} or any(
        word.startswith("fail") for word in words
    ):
        return "bad"
    if words & {"passed", "verified", "good", "ok", "healthy"}:
        return "good"
    return "unknown"


def report_title(wipe_log):
    """Mention data erasure only after a successful erase operation."""
    return (
        "Hardware Audit &amp; Data Erasure Report"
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

    storage_health = [classify_health(disk.get("smart")) for disk in disks]
    if not disks:
        storage_status = "Not detected"
    elif "bad" in storage_health:
        storage_status = "Attention required"
    elif "unknown" not in storage_health:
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
    elif storage_status != "Healthy":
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
    operator=None,
):
    """Write the audit results to a self-contained HTML file."""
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
            f"<p>{escape(battery_info.get('status') or 'Not reported')}"
            f" | <strong>Type:</strong> {escape(battery_info.get('type') or 'Not reported')}</p>"
        )

    def system(key):
        return escape(system_info.get(key) or "Not reported")

    operator_html = (
        f" &nbsp;|&nbsp; <strong>Performed by:</strong> {escape(operator)}" if operator else ""
    )
    erasure_note = (
        "<p><small>This records that the erase completed without reporting an error. "
        "The result was not independently verified. Overwriting cannot reach remapped sectors "
        "or spare blocks, particularly on SSDs.</small></p>"
        if sale_summary["wipe_status"] == "Completed"
        else ""
    )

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
  <p><strong>Date:</strong> {system('date')}{operator_html}</p>
  <h2>Sale Readiness Overview</h2>
  <div class="summary">
    <div class="card overall"><strong>Overall status</strong>{escape(sale_summary['overall'])}</div>
    <div class="card"><strong>Device</strong>{system('manufacturer')} {system('model')}<br>{system('os')}</div>
    <div class="card"><strong>Battery</strong>{escape(sale_summary['battery_status'])}<br>{escape(sale_summary['battery_detail'])}</div>
    <div class="card"><strong>Storage</strong>{escape(sale_summary['storage_status'])}<br>{escape(sale_summary['storage_detail'])}</div>
    <div class="card"><strong>Data erasure</strong>{escape(sale_summary['wipe_status'])}</div>
  </div>
  <h2>1. System Information</h2>
  <table>
    <tr><th>Manufacturer &amp; Model</th><td>{system('manufacturer')} {system('model')}</td></tr>
    <tr><th>Serial Number</th><td>{system('serial')}</td></tr>
    <tr><th>Processor (CPU)</th><td>{system('cpu')}</td></tr>
    <tr><th>Memory (RAM)</th><td>{system('ram_gb')}<br><small>Type: {system('ram_type')} | Speed: {system('ram_speed')} | Configuration: {system('ram_slots')}</small></td></tr>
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
  {erasure_note}
  <div class="footer">Generated locally on the audited device by hardware-audit-wipe {__version__}. Automated output, provided as is and without warranty. This is not a certificate of data erasure or of the condition of the device.</div>
</body>
</html>
"""

    output_path = Path(output_file)
    output_path.write_text(report, encoding="utf-8")
    print(f"[+] Report saved to: {output_path}")


def validate_wipe_target(device):
    """Return the resolved disk path, or raise ValueError unless it is unused.

    Every check fails closed: a disk whose state cannot be determined is refused.
    """
    system = platform.system()
    if system == "Windows":
        raise ValueError(
            "Interactive disk wiping is not implemented on Windows; use a dedicated "
            "vendor or recovery-environment data sanitization tool instead."
        )
    if system == "Darwin":
        raise ValueError(
            "Interactive disk wiping is not implemented on macOS; use a dedicated "
            "Apple-supported secure erase procedure instead."
        )
    if system != "Linux":
        raise ValueError(f"Disk wiping is not implemented on {system}.")

    if not Path(device).is_absolute():
        raise ValueError("Wipe target must be an absolute /dev device path.")
    # Resolve links such as /dev/disk/by-id/... so every check sees the real disk.
    try:
        path = Path(device).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError(f"Device {device} not found.") from None
    if not path.is_block_device():
        raise ValueError(f"Target {device} is not a block device.")

    raw = run_command(["lsblk", "-J", "-o", "NAME,TYPE,MOUNTPOINT", str(path)])
    devices = parse_json_object(raw).get("blockdevices") or []
    if len(devices) != 1:
        raise ValueError(f"Could not determine whether {path} is in use; refusing to erase it.")
    disk = devices[0]
    if disk.get("type") != "disk":
        raise ValueError(f"Target {path} is not a whole disk (type: {disk.get('type')}).")
    for node in walk_devices(disk):
        if node.get("mountpoint"):
            raise ValueError(
                f"{node.get('name')} on {path} is mounted at {node['mountpoint']}."
            )
        if node is not disk and node.get("type") != "part":
            raise ValueError(
                f"{path} is in use by {node.get('name')} (type: {node.get('type')})."
            )

    # An exclusive open fails if the kernel has any claim on the disk or its
    # partitions, which also covers users lsblk cannot show, such as ZFS.
    try:
        os.close(os.open(path, os.O_RDONLY | os.O_EXCL))
    except PermissionError:
        raise ValueError(f"Checking {path} requires root (sudo).") from None
    except OSError as exc:
        if exc.errno == errno.EBUSY:
            raise ValueError(f"{path} is in use by the system.") from None
        raise ValueError(f"Could not open {path}: {exc.strerror}.") from None

    return path


def wipe_command(path):
    """Return the external erase command, if any, and a description of the method."""
    if path.name.startswith("nvme"):
        return (
            ["nvme", "format", str(path), "--ses=1", "--force"],
            "NVMe Format (User Data Erase)",
        )
    return [], "Overwrite (one random pass, then zeros)"


def overwrite_disk(path, chunk_size=4 * 1024 ** 2):
    """Overwrite a whole disk with random data and then with zeros.

    Done here because not every version of shred accepts block devices. The
    exclusive open keeps the disk from being mounted while it is being erased.
    """
    descriptor = os.open(path, os.O_WRONLY | os.O_EXCL)
    try:
        size = os.lseek(descriptor, 0, os.SEEK_END)
        if size <= 0:
            raise OSError(errno.EIO, "Could not determine the disk size")
        zeros = bytes(chunk_size)
        for label, random_data in (("random", True), ("zeros", False)):
            os.lseek(descriptor, 0, os.SEEK_SET)
            written = 0
            reported = -1
            while written < size:
                length = min(chunk_size, size - written)
                data = os.urandom(length) if random_data else zeros[:length]
                written += os.write(descriptor, data)
                percent = written * 100 // size
                if percent // 5 > reported // 5 or written == size:
                    # Flush first, so that progress reflects data on the disk.
                    os.fsync(descriptor)
                    print(f"    {label}: {percent}%", flush=True)
                    reported = percent
    finally:
        os.close(descriptor)


def wipe_disk_interactive(
    device,
    confirmation_input=input,
    confirmation_token=None,
):
    """Safely confirm and erase one selected disk."""
    if confirmation_token != WIPE_TOKEN:
        print("[-] Destructive wipe refused: explicit CLI confirmation token is missing.")
        return "Refused (missing confirmation token)"

    try:
        path = validate_wipe_target(device)
    except ValueError as exc:
        print(f"[-] {exc}")
        return f"Failed ({exc})"

    command, method = wipe_command(path)
    if command and shutil.which(command[0]) is None:
        print(f"[-] {command[0]} is not installed.")
        return f"Erase failed ({command[0]} missing)"

    print(f"\n[!] WARNING: All data on {path} will be permanently erased.")
    print("    This software comes without warranty. You are responsible for choosing")
    print("    the right disk, having a backup, and being authorized to erase it.")
    print("Target:")
    print(run_command(["lsblk", "-d", "-o", "NAME,MODEL,SIZE,SERIAL", str(path)]))
    identity = " ".join(run_command(["lsblk", "-dn", "-o", "MODEL,SERIAL", str(path)]).split())
    try:
        confirmation = confirmation_input(f"Type exact string 'WIPE {path}' to proceed: ")
    except (EOFError, KeyboardInterrupt):
        confirmation = None
    if confirmation != f"WIPE {path}":
        print("[-] Aborted.")
        return "Aborted by operator"

    # The disk may have been mounted while the prompt was open.
    try:
        validate_wipe_target(str(path))
    except ValueError as exc:
        print(f"[-] {exc}")
        return f"Failed ({exc})"

    print(f"[*] Erasing {path} via {method}...", flush=True)
    try:
        if command:
            exit_code = subprocess.run(command, check=False).returncode
        else:
            overwrite_disk(path)
            exit_code = 0
    except OSError as exc:
        print(f"[-] Erase failed: {exc}")
        return f"Erase failed ({exc}; {path} may be partially erased)"
    except KeyboardInterrupt:
        print("[-] Interrupted.")
        return f"Erase failed (interrupted; {path} may be partially erased)"

    if exit_code != 0:
        return f"Erase failed (exit code {exit_code})"

    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    target = f"{path} ({identity})" if identity else str(path)
    return f"Successfully erased {target} on {timestamp} via {method}"


def build_wipe_plan(device):
    """Describe a wipe command without erasing anything."""
    try:
        path = validate_wipe_target(device)
    except ValueError as exc:
        return {
            "supported": False,
            "method": "Not available",
            "command": [],
            "reason": str(exc),
        }

    command, method = wipe_command(path)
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
        "--operator",
        metavar="NAME",
        help="Person or company to show as 'Performed by' in the report",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--out",
        default=DEFAULT_OUTPUT,
        help=f"Output filename for the HTML report (default: {DEFAULT_OUTPUT})",
    )
    return parser


def output_error(output_file):
    """Return why a report cannot be written to output_file, if that is known."""
    path = Path(output_file)
    if path.is_dir():
        return f"{path} is a directory."
    if not path.parent.is_dir():
        return f"Directory {path.parent} does not exist."
    if not os.access(path if path.exists() else path.parent, os.W_OK):
        return f"{path} is not writable."
    return None


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.wipe and args.wipe_dry_run:
        print("[-] --wipe and --wipe-dry-run cannot be used together.", file=sys.stderr)
        return 2
    if args.wipe and args.confirm_wipe != WIPE_TOKEN:
        print(
            f"[-] Destructive wipe refused: pass --confirm-wipe {WIPE_TOKEN} "
            "only after independently verifying the target.",
            file=sys.stderr,
        )
        return 2
    # Check this first: a wipe must not finish without a place for its report.
    error = output_error(args.out)
    if error:
        print(f"[-] Cannot write report: {error}", file=sys.stderr)
        return 2

    if args.wipe:
        try:
            require_root()
        except PermissionError as exc:
            print(f"[-] {exc}", file=sys.stderr)
            return 1
    elif platform.system() == "Linux" and os.geteuid() != 0:
        print("[!] Not running as root: serial number, memory, and SMART data may be missing.")

    wipe_log = "Hardware inspection only (no wipe performed)"
    succeeded = True
    if args.wipe_dry_run:
        plan = dry_run_wipe(args.wipe_dry_run)
        succeeded = plan["supported"]
        wipe_log = (
            "DRY-RUN only: destructive wipe command was not executed"
            if succeeded
            else f"DRY-RUN only: {plan['reason']}"
        )

    print("[*] Collecting hardware diagnostics...")
    system_info = get_system_info()
    battery_info = get_battery_info()
    disks = get_storage_info()

    if args.wipe:
        wipe_log = wipe_disk_interactive(
            args.wipe,
            confirmation_token=args.confirm_wipe,
        )
        succeeded = wipe_log.startswith("Successfully erased")
        print(f"[*] Wipe result: {wipe_log}")

    generate_html_report(
        system_info,
        battery_info,
        disks,
        wipe_log,
        args.out,
        args.operator,
    )
    return 0 if succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
