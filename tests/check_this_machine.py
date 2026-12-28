"""Check that an audit of the current machine returns real, plausible values.

Meant for CI runners. Unlike the unit tests, this runs the actual system
commands. Serial numbers are not printed.
"""

import platform
import sys

from test_hardware_audit import hardware_audit


def main():
    system = hardware_audit.get_system_info()
    battery = hardware_audit.get_battery_info()
    disks = hardware_audit.get_storage_info()

    for name, section in [("system", system), ("battery", battery)] + [
        ("disk", disk) for disk in disks
    ]:
        print(name, {key: value for key, value in section.items() if key != "serial"})

    problems = [
        f"system: no {key}"
        for key in ("os", "manufacturer", "model", "cpu", "ram_gb")
        if not system.get(key)
    ]
    if battery.get("status") == "Battery status could not be read":
        problems.append("battery: query failed")
    # Virtual Macs do not always expose a physical disk.
    if not disks and platform.system() != "Darwin":
        problems.append("no disks found")
    for disk in disks:
        if not disk["raw_size_bytes"] or disk["model"] == "Unknown":
            problems.append(f"{disk['path']}: no size or model")
        if platform.system() == "Windows" and disk["smart"] == "Not reported":
            problems.append(f"{disk['path']}: no Windows health status")

    for problem in problems:
        print(f"FAILED: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
