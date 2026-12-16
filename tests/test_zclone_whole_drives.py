"""opn-zclone: a DISK must be a whole drive the kernel lists; active swap counts as in use.

A partition (da1p4, nda0p3), a GEOM label (gpt/zclone-W) or their /dev/
forms exist in /dev as well, but every refusal compares whole-drive names,
so such a name could reach a drive the checks had passed (clear-drive
nda0p3 would clear the running system's swap). Each command that
takes a DISK is run here, whole, with such names, and must refuse before
any question with nothing written. Uses the stand-ins of
test_zclone_wipe.py.
Run: python3 -m unittest discover -s tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import write
from test_zclone_wipe import CLONE_LABELS, CLONE_TABLE, SIZE, WipeCase

NAMES = ("da1p4", "/dev/da1p4", "gpt/zclone-W", "/dev/gpt/zclone-W", "nda0p3", "/dev/nda0p2")


class PartitionNames(WipeCase):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.fx, "da1.table"), CLONE_TABLE)
        write(os.path.join(self.fx, "da1.labels"), CLONE_LABELS)
        write(os.path.join(self.fx, "glabel"), "gpt/zclone-W  N/A  da1p4\ngpt/swap0  N/A  nda0p3\n")

    def assert_nothing_done(self, done, label):
        self.assertNotEqual(done.returncode, 0, label + done.stdout + done.stderr)
        self.assertNotIn("Type exactly", done.stdout, label)
        self.assertNotIn("Select [", done.stdout + done.stderr, label)
        self.assertEqual(self.read_fx("writes.log"), "", label)
        self.assertNotIn("destroy", self.read_fx("gpart.log"), label)
        self.assertNotIn(" create", self.read_fx("gpart.log"), label)
        self.assertEqual(self.read_fx("zpool.log"), "", label)

    def test_every_command_that_takes_a_disk_refuses_a_partition_or_label(self):
        commands = (("create-clone", "zclone-N", "{}"), ("refresh-clone", "{}"), ("verify-clone", "{}"),
                    ("create-store", "{}"), ("wipe-drive", "{}"), ("wipe-store", "{}"), ("clear-drive", "{}"),
                    ("restore-bundle", "{}"), ("restore-bundle", "/nonexistent/store", "{}"), ("rescue", "{}"),
                    ("create-primary", "{}"), ("forget-clone", "{}"))
        for name in NAMES:
            on = "nda0" if "nda0" in name else "da1"
            for command in commands:
                args = [a.format(name) for a in command]
                done = self.run_zclone(*args)
                label = " ".join(args) + ": "
                self.assert_nothing_done(done, label)
                if command[0] == "create-primary":
                    # Booted from zroot, it refuses before it reads a DISK.
                    self.assertIn("already booted from zroot", done.stderr, label)
                elif command[0] == "forget-clone":
                    # It takes a clone's label, never a DISK.
                    self.assertEqual(done.returncode, 64, label)
                elif command[0] == "rescue":
                    self.assertIn("is not a whole drive: it is a partition or label on {}".format(on), done.stderr, label)
                else:
                    self.assertIn("'{}' is not a whole drive: it is a partition or label on {}.".format(name, on),
                                  done.stderr, label)

    def test_a_device_that_is_not_one_of_the_drives_is_refused(self):
        # /dev/null exists on the test host, as a partition does on
        # FreeBSD: only the kernel's list of drives says what a drive is.
        for command in ("clear-drive", "wipe-drive", "create-store", "refresh-clone"):
            for name in ("null", "/dev/null"):
                done = self.run_zclone(command, name)
                self.assert_nothing_done(done, command + " " + name)
                self.assertIn("no such drive: '{}'".format(name), done.stderr)

    def test_a_name_that_is_nothing_is_no_such_drive(self):
        done = self.run_zclone("clear-drive", "da7p1")
        self.assert_nothing_done(done, "clear-drive da7p1")
        self.assertIn("no such drive: 'da7p1' ('opn-zclone list-drives' shows the drives)", done.stderr)

    def test_a_whole_drive_by_its_dev_name_is_taken(self):
        # The stand-in zdb reads no label, so the ZFS partition counts as
        # holding something unknown and the drive's name is asked first.
        done = self.harness(self.BODY.replace('disk_exists() { [ -f "$FX/dev/$1" ]; }; ', "") + "cmd_erase clear /dev/da1",
                            answers="da1\nclear da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("==> da1 is cleared", done.stdout)


class ActiveSwap(WipeCase):
    def test_a_drive_with_active_swap_is_in_use(self):
        for device in ("/dev/da1p3", "/dev/gpt/zclone-W-swap", "/dev/da1p3.eli"):
            write(os.path.join(self.fx, "glabel"), "gpt/zclone-W-swap  N/A  da1p3\n")
            write(os.path.join(self.fx, "swaps"), "Device:       1024-blocks     Used:\n{}  524288  0\n".format(device))
            done = self.erase("wipe", "da1", "wipe da1\n")
            self.assertEqual(done.returncode, 1, device + done.stdout + done.stderr)
            self.assertIn("da1 cannot be erased: it holds active swap ('{}'; swapoff releases it)".format(device), done.stderr)
            self.assertNotIn("Type exactly", done.stdout)
            self.assertEqual(self.read_fx("writes.log"), "")

    def test_swap_that_cannot_be_traced_is_judged_by_the_drive_itself(self):
        # The kernel's count of opens says whether the swap is on da1; the
        # name it is under does not matter.
        write(os.path.join(self.fx, "swaps"), "Device:       1024-blocks     Used:\n/dev/diskid/DISK-SN0000STANDIN3p3  524288  0\n")
        write(os.path.join(self.fx, "mode.da1"), "r1w1e0")
        done = self.erase("clear", "da1", "clear da1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 cannot be erased: the system holds it open (geom Mode r1w1e0), and not by a mount, swap or pool "
                      "this program can name", done.stderr)
        self.assertNotIn("Type exactly", done.stdout)
        write(os.path.join(self.fx, "mode.da1"), "r0w0e0")
        done = self.erase("clear", "da1", "clear da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("==> da1 is cleared", done.stdout)


class InUseAtTheQuestion(WipeCase):
    def test_a_drive_that_joins_a_pool_at_the_question_is_not_erased(self):
        swap = ('confirm_erase() { printf "zroot\\ntank\\n" > "$FX/pools"; '
                'printf "  pool: tank\\n state: ONLINE\\nconfig:\\n\\n\\tNAME STATE\\n\\ttank ONLINE\\n\\t  /dev/da1p1  ONLINE  0 0 0\\n" '
                '> "$FX/status.tank"; }; ')
        done = self.erase("wipe", "da1", "", swap)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 cannot be erased: it is a member of the imported pool tank ('zpool export tank' releases it); "
                      "nothing was changed", done.stderr)
        self.assertEqual(self.read_fx("writes.log"), "")
        self.assertNotIn("destroy", self.read_fx("gpart.log"))


if __name__ == "__main__":
    unittest.main()

# End of File #
