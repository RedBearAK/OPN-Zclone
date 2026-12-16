"""opn-zclone list-drives: the removable/fixed column and the note under it.

The script at the top of the repository is run for real, in a POSIX sh
(dash when it is installed, /bin/sh otherwise), against stand-ins for the
FreeBSD tools:

- camcontrol: inquiry lines in the form `camcontrol inquiry` prints them,
  two "Fixed" (a USB stick that reports itself as a fixed disk, and an NVMe
  enclosure that holds the bundle store) and one "Removable", in the form
  the kernel log shows it, which is the same;
- mount, zpool, gpart, diskinfo, sysctl: answers in the forms the script
  reads, written here.

The script under test is a copy with two path constants (STATE_DIR, FSTAB)
and its standard PATH pointed into the test's folder; nothing else is
changed.
Run: python3 -m unittest discover -s tests
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import GEOM  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "opn-zclone")

# The shell the script runs in, linked as "dash": dash when installed, /bin/sh otherwise.
SH = shutil.which("dash") or "/bin/sh"

BASICS = ("dash", "awk", "sed", "grep", "head", "tail", "cat", "tr", "wc", "date", "sort", "cut", "mkdir", "rm",
          "rmdir", "mv", "cp", "chmod", "sleep", "basename", "dirname", "tee")

# The script's line that puts the system's folders first in PATH.
STD_PATH_LINE = 'STD_PATH="/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin"'

INQUIRY = {
    "fixed_stick": "pass1: <Lexar USB Flash Drive 1100> Fixed Direct Access SPC-4 SCSI device\n"
             "pass1: Serial Number AA00BB11CC220001\n"
             "pass1: 400.000MB/s transfers",
    "store": "pass2: <USB3 NVMe Bridge 1.00> Fixed Direct Access SPC-4 SCSI device\n"
             "pass2: Serial Number 000000000042\n"
             "pass2: 400.000MB/s transfers",
    "removable_stick": "da0: <Kingston DataTraveler 2.0 1.00> Removable Direct Access SPC-2 SCSI device",
}

# disk: (bytes, description, inquiry, labels by partition index)
FIXED_STICK = (123480309760, "Lexar USB Flash Drive", "fixed_stick",
         {1: "zclone-spare-efi", 2: "zclone-spare-boot", 3: "zclone-spare-swap",
          4: "zclone-spare"})
STORE = (250059350016, "USB3 NVMe Bridge", "store", {1: "zclone-store"})
REMOVABLE_STICK = (15938355200, "Kingston DataTraveler 2.0", "removable_stick",
            {1: "zclone-usbstick-efi", 2: "zclone-usbstick-boot", 3: "zclone-usbstick-swap", 4: "zclone-usbstick"})
INTERNAL = (512110190592, "Generic NVMe SSD", None, {})

STUBS = {
    "geom": GEOM,
    # Active swap: fx/swaps, in the form of swapctl -l, when a test makes it.
    "swapctl": '[ -f "$FX/swaps" ] && cat "$FX/swaps"; exit 0',
    "sync": "exit 0",
    "mount": "echo 'zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)'",
    "zpool": r'''printf '  pool: zroot\n state: ONLINE\nconfig:\n\n\tNAME            STATE     READ WRITE CKSUM\n'
printf '\tzroot           ONLINE       0     0     0\n\t  /dev/nda0p4  ONLINE       0     0     0\n' ''',
    "sysctl": 'cat "$FX/disks"',
    "diskinfo": r'''case "$1" in
  -v) printf '%s\n\t512         \t# sectorsize\n\t%s\t# Disk descr.\n' "$2" "$(cat "$FX/$2.descr")" ;;
  -s) echo ident ;;
  *) [ -f "$FX/$1.bytes" ] || { echo "diskinfo: $1: ioctl(DIOCGMEDIASIZE) failed, probably not a disk." >&2; exit 1; }
     printf '%s\t512\t%s\t1\t0\t0\n' "$1" "$(cat "$FX/$1.bytes")" ;;
esac''',
    "gpart": r'''case "$1 $2" in
  "show nda0") printf '=>  40  1000215136  nda0  GPT  (477G)\n  40  532480  1  efi  (260M)\n  532520  1024  2  freebsd-boot  (512K)\n' ;;
  "show -l") cat "$FX/$3.labels" ;;
  "list "*) cat "$FX/$2.list" ;;
esac''',
    "camcontrol": r'''[ "$1" = inquiry ] || exit 2
[ -f "$FX/$2.inquiry" ] || { echo "camcontrol: cam_lookup_pass: no passthrough device" >&2; exit 1; }
cat "$FX/$2.inquiry"''',
    "id": "echo 0",
    "logger": "exit 0",
    "zfs": "exit 0",
    "dd": "exit 0",
    "sha256": "exit 0",
    "newfs": "exit 0",
    "glabel": "exit 0",
    "zdb": "exit 1",
    "umount": "exit 0",
}


class ListDrives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = os.path.join(self.tmp, "bin")
        self.fx = os.path.join(self.tmp, "fx")
        self.state = os.path.join(self.tmp, "state")
        for folder in (self.bin, self.fx, self.state):
            os.makedirs(folder)
        for tool in BASICS:
            os.symlink(SH if tool == "dash" else shutil.which(tool), os.path.join(self.bin, tool))
        for name, body in STUBS.items():
            path = os.path.join(self.bin, name)
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n" + body + "\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        fstab = os.path.join(self.fx, "fstab")
        with open(fstab, "w") as handle:
            handle.write("/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0\tnone\tswap\tsw\t0\t0\n")
        with open(SCRIPT) as handle:
            text = handle.read()
        for old, new in (('STATE_DIR="/var/db/zclone"', 'STATE_DIR="{}"'.format(self.state)),
                         ('FSTAB="/etc/fstab"', 'FSTAB="{}"'.format(fstab)),
                         (STD_PATH_LINE, 'STD_PATH="{}"'.format(self.bin))):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.script = os.path.join(self.tmp, "opn-zclone")
        with open(self.script, "w") as handle:
            handle.write(text)

    def attach(self, registered=(), **disks):
        disks["nda0"] = INTERNAL
        with open(os.path.join(self.fx, "disks"), "w") as handle:
            handle.write(" ".join(sorted(disks, reverse=True)) + "\n")
        with open(os.path.join(self.state, "registry"), "w") as handle:
            for label in registered:
                handle.write("{}|uuid-{}|guid|ident|1|2026-12-02 17:00:00\n".format(label, label))
        for disk, (size, descr, inquiry, labels) in disks.items():
            for ext, text in (("bytes", str(size)), ("descr", descr)):
                with open(os.path.join(self.fx, disk + "." + ext), "w") as handle:
                    handle.write(text + "\n")
            if inquiry:
                with open(os.path.join(self.fx, disk + ".inquiry"), "w") as handle:
                    handle.write(INQUIRY[inquiry] + "\n")
            with open(os.path.join(self.fx, disk + ".labels"), "w") as handle:
                handle.write("=>  40  1000  {}  GPT  (1G)\n".format(disk))
                for index, label in labels.items():
                    handle.write("  40  100  {}  {}  (1M)\n".format(index, label))
            with open(os.path.join(self.fx, disk + ".list"), "w") as handle:
                for index, label in labels.items():
                    handle.write("{}. Name: {}p{}\n   label: {}\n   rawuuid: uuid-{}\n".format(
                        index, disk, index, label, label))

    def list_drives(self):
        done = subprocess.run(["dash", self.script, "list-drives"], capture_output=True, text=True,
                              env={"PATH": self.bin, "FX": self.fx}, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def test_a_fixed_stick_and_the_store_say_fixed_and_the_clone_gets_the_note(self):
        """A clone on a stick that reports itself as fixed, and the bundle store, beside the internal drive."""
        self.attach(registered=["zclone-spare"], da0=FIXED_STICK, da1=STORE)
        out = self.list_drives()
        lines = out.splitlines()
        for line in (
            "  nda0    476.9 GiB   512-byte sectors  -          Generic NVMe SSD         "
            "member of zroot, the running system",
            "  da0     115.0 GiB   512-byte sectors  fixed      Lexar USB Flash Drive    "
            "registered clone zclone-spare",
            "  da1     232.9 GiB   512-byte sectors  fixed      USB3 NVMe Bridge         "
            "bundle store (UFS); never a clone target",
            "Fixed clone drive attached: da0. It reports itself as a fixed disk, so the",
            "firmware may boot from it instead of the internal drive. Unplug it before a reboot.",
        ):
            self.assertIn(line, lines)
        self.assertNotIn("da1.", out)

    def test_a_removable_stick_says_removable_and_gets_no_note(self):
        self.attach(registered=["zclone-usbstick"], da0=REMOVABLE_STICK)
        out = self.list_drives()
        self.assertIn("  da0      14.8 GiB   512-byte sectors  removable  Kingston DataTraveler 2.0 "
                      "registered clone zclone-usbstick", out.splitlines())
        self.assertNotIn("Fixed clone drive", out)

    def test_a_fixed_drive_that_is_only_the_store_gets_no_note(self):
        self.attach(da1=STORE)
        self.assertNotIn("Fixed clone drive", self.list_drives())

    def test_drives_without_media_are_left_out(self):
        """An empty optical drive cannot be read by diskinfo; an empty card reader may say size 0."""
        self.attach(da0=REMOVABLE_STICK, da3=(0, "Card Reader", None, {}))
        with open(os.path.join(self.fx, "disks"), "a") as handle:
            handle.write("cd0\n")
        out = self.list_drives()
        self.assertIn("  da0 ", out)
        self.assertNotIn("cd0", out)
        self.assertNotIn("da3", out)


if __name__ == "__main__":
    unittest.main()

# End of File #
