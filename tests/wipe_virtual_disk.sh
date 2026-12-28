#!/usr/bin/env bash
# Really erase a disk that exists only in memory, and check every byte.
#
# Needs root and the Linux scsi_debug module. Only a disk whose model is
# "scsi_debug" is ever used. Usage: wipe_virtual_disk.sh [PYTHON]
set -euo pipefail

python=${1:-python3}
tool=$(cd "$(dirname "$0")/.." && pwd)/hardware-audit.py
work=$(mktemp -d)
mapping=audit-test

cleanup() {
  set +e
  umount "$work/mnt" 2>/dev/null
  [ -n "${disk:-}" ] && swapoff "${disk}1" 2>/dev/null
  dmsetup remove "$mapping" 2>/dev/null
  udevadm settle
  modprobe -r scsi_debug
  rm -rf "$work"
}

fail() { echo "FAILED: $*" >&2; cat "$work/log" >&2 2>/dev/null; exit 1; }
hash_disk() { blockdev --flushbufs "$disk"; sha256sum < "$disk"; }

wipe() { # wipe TYPED_CONFIRMATION
  printf '%s\n' "$1" | "$python" "$tool" --wipe "$disk" \
    --confirm-wipe ERASE_DATA_PERMANENTLY --out "$work/report.html" > "$work/log" 2>&1
}

expect_refused() { # expect_refused DESCRIPTION EXPECTED_MESSAGE TYPED_CONFIRMATION
  local before
  before=$(hash_disk)
  if wipe "$3"; then fail "$1: the wipe was not refused"; fi
  grep -q "$2" "$work/log" || fail "$1: expected message '$2'"
  [ "$before" = "$(hash_disk)" ] || fail "$1: the disk was changed"
  echo "ok - refused: $1"
}

if [ -e /sys/module/scsi_debug ]; then
  echo "scsi_debug is already loaded; not touching its disks." >&2
  exit 1
fi
trap cleanup EXIT
modprobe scsi_debug dev_size_mb=64
udevadm settle
disk=$(lsblk -dnpro NAME,MODEL | awk '$2 == "scsi_debug" {print $1}')
[ "$(wc -w <<< "$disk")" = 1 ] || fail "expected exactly one virtual disk, found: $disk"
echo "Virtual disk: $disk"

size=$(blockdev --getsize64 "$disk")
yes "secret customer data" | head -c "$size" > "$disk" || true
sync
[ "$(head -c 20 "$disk")" = "secret customer data" ] || fail "could not write test data"
echo ',,L' | sfdisk --quiet "$disk"
udevadm settle

expect_refused "wrong confirmation" "Aborted" "WIPE /dev/something-else"

mkfs.ext4 -q -F "${disk}1"
mkdir "$work/mnt"
mount -o ro "${disk}1" "$work/mnt"
expect_refused "mounted partition" "is mounted at" "WIPE $disk"
umount "$work/mnt"

mkswap -q "${disk}1"
swapon "${disk}1"
expect_refused "active swap" "is mounted at" "WIPE $disk"
swapoff "${disk}1"

dmsetup create "$mapping" --table "0 2048 linear ${disk}1 0"
udevadm settle
expect_refused "device mapper (as used by LVM and LUKS)" "is in use by" "WIPE $disk"
dmsetup remove "$mapping"
udevadm settle

grep -qa "secret customer data" "$disk" || fail "test data was lost before the wipe"
before=$(hash_disk)
"$python" "$tool" --wipe-dry-run "$disk" --out "$work/dry.html" > "$work/log" 2>&1 \
  || fail "the dry run refused an unused disk"
[ "$before" = "$(hash_disk)" ] || fail "the dry run changed the disk"
echo "ok - dry run changes nothing"

wipe "WIPE $disk" || fail "the wipe did not succeed"
grep -q "Successfully erased $disk" "$work/report.html" || fail "the report does not record the wipe"
blockdev --flushbufs "$disk"
cmp -n "$size" "$disk" /dev/zero || fail "data remains on the disk"
echo "ok - all $size bytes are zero after the wipe"
