# hardware-audit-wipe

[![Tests](https://github.com/RuneDD/hardware-audit-wipe/actions/workflows/tests.yml/badge.svg)](https://github.com/RuneDD/hardware-audit-wipe/actions/workflows/tests.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

A command-line tool for checking used computers before resale. It reads system,
memory, battery, and disk information, checks disk health, and writes a printable
HTML report. On Linux it can also erase a disk, behind strict safety checks.

It is a single Python file with no Python dependencies. It runs entirely on the
device being checked and sends nothing over the network.

![Sample report with fictional data](docs/sample-report.png)

## Quick start

You need Python 3.9 or newer.

```bash
git clone https://github.com/RuneDD/hardware-audit-wipe.git
cd hardware-audit-wipe
```

macOS:

```bash
python3 hardware-audit.py --out report.html
```

Windows:

```powershell
python hardware-audit.py --out report.html
```

Linux, where serial numbers, memory details, and SMART data require root:

```bash
sudo python3 hardware-audit.py --out report.html
```

Open the report in a browser to print it or save it as PDF.

> Reports contain serial numbers. Check them before you share or publish them.

## Platform support

| | Linux | macOS | Windows |
| --- | --- | --- | --- |
| System and memory | Yes | Yes | Yes |
| Battery charge/status | No | No | Yes |
| Battery health and cycles | Yes | Yes | No |
| Disk health | SMART, via `smartctl` | SMART status, via `diskutil` | Windows health status |
| Disk erase | Yes | No | No |

What is reported depends on what the hardware and firmware expose. Missing
values are shown as "Not reported", "Unknown", or "N/A".

### Linux packages

On Ubuntu or Debian, including a live session:

```bash
sudo apt install python3 util-linux dmidecode smartmontools nvme-cli coreutils
```

`smartmontools` is needed for disk health, `dmidecode` for serial and memory
details, `nvme-cli` to erase NVMe disks, and `coreutils` (`shred`) to erase other
disks. The USB stick of common live distributions is left out of the report.

## Options

| Option | Purpose |
| --- | --- |
| `--out FILE` | Report file (default: `audit_report.html`); an existing file is overwritten |
| `--operator NAME` | Person or company to show as "Performed by" |
| `--wipe-dry-run DEVICE` | Check a disk and show the erase command without running it |
| `--wipe DEVICE` | Erase a whole disk (Linux only) |
| `--confirm-wipe TOKEN` | Required with `--wipe` |
| `--version` | Show the version |

The exit status is `0` on success, `1` if a wipe or dry run was refused, aborted,
or failed, and `2` for invalid options or an unwritable report file.

## Erasing a disk

> **Erasing is permanent.** Check the device name, model, and serial number
> yourself before you confirm.

Start the computer from a live USB stick, so that its internal disk is not in
use. Do a dry run first:

```bash
sudo python3 hardware-audit.py --wipe-dry-run /dev/nvme0n1 --out report.html
```

Then erase the disk:

```bash
sudo python3 hardware-audit.py \
  --wipe /dev/nvme0n1 \
  --confirm-wipe ERASE_DATA_PERMANENTLY \
  --out report.html
```

The tool then asks you to type `WIPE /dev/nvme0n1`. Save the report somewhere
other than the live session, which is lost when you shut down.

It refuses to continue if:

- it is not running as root, or the confirmation token or typed text is wrong;
- the target is a partition or anything else that is not a whole disk;
- any part of the disk is mounted, used as swap, or used by LVM, LUKS, or RAID;
- the kernel reports that the disk is in use for any other reason;
- it cannot determine whether the disk is in use.

The disk is checked again after you confirm.

### Method and limits

| Disk | Method |
| --- | --- |
| NVMe | `nvme format --ses=1` (User Data Erase) |
| Other disks | `shred -n 1 -z` (one random pass, then zeros) |

- The report records that the erase command finished without an error. The tool
  does **not** verify the result by reading the disk back.
- Overwriting cannot reach remapped sectors or spare SSD blocks. For SATA SSDs,
  prefer the manufacturer's secure erase tool.
- The `shred` method is tested automatically on a virtual disk. The NVMe method
  has only been tested with simulated commands, not on a real or virtual disk.
- On some NVMe disks, formatting one namespace erases all of them.
- The tool makes no claim of compliance with NIST SP 800-88 or any other
  standard. Check your own legal and contractual requirements.

For macOS and Windows, use the tools provided by Apple, Microsoft, or the disk
manufacturer.

## "Sale readiness"

The overall status is a hint, not a guarantee. It is based on disk health and the
result of a wipe, if any. It does not judge the battery's condition or check
whether a disk still contains data.

## Contributing

Bug reports and hardware compatibility reports are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) for security
problems. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Disclaimer

IntOps BV makes this software available free of charge, for anyone to use or not
as they see fit. It is provided **as is, without warranty of any kind and without
any obligation to provide support, maintenance, or updates**.

You are solely responsible for deciding whether it suits your purpose, for having
backups, for being authorized to inspect or erase a device, and for verifying the
results. Reports are automated output. They are not certificates and not legal,
security, or compliance advice.

To the maximum extent permitted by applicable law, IntOps BV and the contributors
are not liable for any damage arising from the use of, or inability to use, this
software, including loss of data. Sections 7 and 8 of the [license](LICENSE) set
out the full terms; this summary does not replace or change them.

## License

Copyright 2026 IntOps BV. Licensed under the [Apache License 2.0](LICENSE).
