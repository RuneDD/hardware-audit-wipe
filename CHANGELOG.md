# Changelog

## 1.0.0

First public release.

- Hardware audit with an HTML report on Linux, macOS, and Windows.
- Optional disk erase on Linux for NVMe and other disks, with a dry-run mode.
- Disks that are mounted, in use as swap, or used by LVM, LUKS, RAID, or ZFS are
  refused, as are disks whose state cannot be determined.
