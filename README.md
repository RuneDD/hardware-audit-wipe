# hardware-audit-wipe

`hardware-audit-wipe` is a local Windows, Linux, and macOS CLI for refurbished-device intake. It
collects system, battery, and storage information, retrieves SMART health where
available, and generates a printable HTML audit report.

Reports include sale-readiness status, RAM type and speed, battery type and
health/cycle data, storage type, and both decimal (theoretical) and binary
(practical) disk capacities. Physical storage is also summarized by model and
type so all SSD/HDD capacity is visible as a total, rather than only per device.

An optional wipe mode provides a deliberately strict confirmation flow for
NVMe User Data Erase or a SATA/USB one-pass random and zero overwrite.

## Platform support

| Platform | Hardware audit/report | Destructive wipe |
| --- | --- | --- |
| Linux | Supported | Supported for selected unmounted block devices |
| macOS | Supported | Not currently implemented |
| Windows | Supported | Not currently implemented |

The wipe implementation is therefore Linux-only at present. macOS and Windows
reports can be generated normally, but `--wipe` exits safely without erasing a
disk. This is intentional: wiping behavior depends heavily on the storage
controller, operating system, boot environment, mounted volumes, and recovery
mechanisms.

## Safety

- Wiping is destructive and cannot be undone.
- Wipe mode requires root and accepts an absolute `/dev` block-device path only.
- The target must not be mounted.
- The operator must type the exact `WIPE /dev/...` confirmation.
- The script does not claim that one-pass overwriting is suitable for every
  storage technology or compliance requirement.
- NVMe and SATA Secure Erase support is controller-dependent. Verify the
  resulting device state and SMART/SMART-like data independently.
- Linux wipe operations require both `--confirm-wipe ERASE_DATA_PERMANENTLY`
  and an exact interactive `WIPE /dev/...` response.
- macOS and Windows wipe operations are not implemented.
- Use `--wipe-dry-run` to inspect a planned wipe without executing any
  destructive command.

Example Linux dry-run:

```bash
python3 hardware-audit.py --wipe-dry-run /dev/nvme0n1 --out audit.html
```

## macOS

The audit can run without root permissions:

```bash
python3 hardware-audit.py --out laptop_report.html
```

On macOS, the script uses `system_profiler`, `ioreg`, and `diskutil` to collect
hardware, battery, and storage information. Interactive wiping is intentionally
not implemented because macOS disk and Secure Erase behavior depends on the
device, storage controller, and operating system recovery environment.

Future macOS wipe support would require an OS-specific implementation and a
carefully separated recovery workflow. Modern internal SSDs and APFS containers
may need to be handled through Apple-supported recovery tools, such as macOS
Recovery or Apple Configurator, rather than by overwriting them while macOS is
running. Mounted system containers must be excluded and the final sanitization
method verified for the exact model.

## Windows

Run the audit from a regular terminal:

```powershell
python hardware-audit.py --out laptop_report.html
```

On Windows, the script uses Windows PowerShell or PowerShell 7 plus CIM for
system, battery, and physical-disk information. No Python packages are required.

Interactive wiping is intentionally not implemented on Windows. Use a dedicated
vendor or Windows recovery-environment data sanitization tool and verify the
selected target independently before and after the operation.

Future Windows wipe support could use OS-specific methods such as `diskpart
clean` or vendor/NVMe/secure-erase tools. It would require a second
physical-drive identification pass, mounted-volume and boot-device protection,
and preferably execution from a Windows recovery environment. It must not use
the audit script while the target is the currently booted system disk.

## Linux requirements

Recommended Linux packages:

- `python3`
- `util-linux` (`lsblk`, `findmnt`)
- `smartmontools` (`smartctl`)
- `dmidecode`
- `nvme-cli` for NVMe format
- `shred` from GNU coreutils for SATA/USB fallback
- `free` and `lscpu` from procps/util-linux

No Python packages are required.

Example Ubuntu Live package setup:

```bash
sudo apt update
sudo apt install python3 util-linux dmidecode smartmontools nvme-cli coreutils procps
```

## Usage

Audit only and generate an HTML report:

```bash
sudo python3 hardware-audit.py --out laptop_report.html
```

Audit and interactively erase a device:

```bash
sudo python3 hardware-audit.py \
  --wipe /dev/nvme0n1 \
  --confirm-wipe ERASE_DATA_PERMANENTLY \
  --out certificate_SN1234.html
```

Open the generated HTML in a browser and print or save it as PDF.

Do not specify a mounted device, a partition such as `/dev/sda1`, or the live
USB/media device itself.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile hardware-audit.py
```
