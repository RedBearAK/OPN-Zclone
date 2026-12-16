"""opn-zclone: after the typed confirmation, the disk name must still mean the drive that was shown.

A drive can be swapped while a question is open, and the kernel gives the
next one the same daN. Every command that erases a drive notes the drive's
identity when it shows it (ident, sector and media size, partition table
with labels and rawuuids, or none) and compares it after the question,
before the first change. Each test here swaps the drive on its disk name
just after the confirmation was typed (the harness replaces confirm_exact
with one that reads the answer and then changes the stand-ins' files) and
checks that nothing was erased, created or registered; the unswapped run
of each command still reaches its first change.

Uses the stateful stand-ins of test_zclone_rebuild.py, with a diskinfo
that reads a drive's ident from fx/DISK.ident (absent: "ident-DISK"; the
file may be empty, as for a USB bridge that reports none) and newfs,
umount and dd stand-ins that log what they were given.
Run: python3 -m unittest discover -s tests
"""

import os
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import write
from test_zclone_rebuild import RebuildCase

DISKINFO = r'''case "$1" in
  -v) printf '%s\n\t%s\t# Disk descr.\n' "$2" stand-in ;;
  -s) if [ -f "$FX/$2.ident" ]; then cat "$FX/$2.ident"; else echo "ident-$2"; fi ;;
  *) [ -f "$FX/$1.sector" ] || { echo "diskinfo: $1: No such file or directory" >&2; exit 1; }
     printf '%s\t%s\t%s\t1\t0\t0\n' "$1" "$(cat "$FX/$1.sector")" "$(cat "$FX/$1.bytes")" ;;
esac'''

LOGGING = {
    "newfs": 'echo "newfs $*" >> "$FX/newfs.log"',
    "umount": 'echo "umount $*" >> "$FX/umount.log"',
    # Says how much it wrote, as FreeBSD's dd does, so a clear goes through.
    "dd": 'echo "dd $*" >> "$FX/dd.log"; for a; do case "$a" in bs=*) bs="${a#bs=}" ;; count=*) n="${a#count=}" ;; esac; done; '
          'echo "$((bs * n)) bytes transferred in 0.001 secs (1 bytes/sec)" >&2',
}

DA7_FOREIGN_LABELS = "=>  40  125045344  da7  GPT  (60G)\n  40  125045304  1  camera-card  (60G)\n"
DA7_FOREIGN_LIST = "Geom name: da7\nProviders:\n1. Name: da7p1\n   rawuuid: uuid-camera-first\n   label: camera-card\n"
STORE_LABELS = "=>  40  125045344  {0}  GPT  (60G)\n  40  125045304  1  zclone-store  (60G)\n"
STORE_LIST = "Geom name: {0}\nProviders:\n1. Name: {0}p1\n   rawuuid: {1}\n   label: zclone-store\nConsumers:\n1. Name: {0}\n"

# Shell run just after the confirmation was typed.
GONE = 'tr " " "\\n" < "$FX/disks" | grep -vx da7 | tr "\\n" " " > "$FX/x"; mv "$FX/x" "$FX/disks"; rm -f "$FX/da7.sector" "$FX/da7.bytes"'
NONE = ":"


class RecheckCase(RebuildCase):
    """The running system (zroot on nda0), registered clone da4 (zclone-A) and a third drive da7."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088), da7=(512, 64023257088))
        for name, body in dict(LOGGING, diskinfo=DISKINFO).items():
            path = os.path.join(self.bin, name)
            write(path, "#!/bin/sh\n" + body + "\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        for name in ("newfs.log", "umount.log", "dd.log"):
            write(os.path.join(self.fx, name), "")
        os.makedirs(os.path.join(self.fx, "storemnt"))

    def fx_write(self, name, text):
        write(os.path.join(self.fx, name), text)

    def run_body(self, command, swap, answers, first_change=None):
        """Run COMMAND with SWAP (shell) done right after the confirmation; FIRST_CHANGE, if named, only says it was reached."""
        body = ('disk_exists() { tr " " "\\n" < "$FX/disks" | grep -qx -- "$1"; }; '
                'STORE_MNT="$FX/storemnt"; detect_source; '
                'confirm_exact() { printf "Type exactly \\"%s\\": " "$1"; read -r ans || die "no input"; '
                '[ "$ans" = "$1" ] || die "aborted by user"; ' + swap + '; }; ')
        if first_change:
            body += first_change + '() { echo "REACHED ' + first_change + ' $1"; exit 0; }; '
        return self.harness(body + command, answers=answers)

    def assert_refused(self, done, disk, what):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("{} is no longer the drive that was checked ({}); nothing was changed".format(disk, what),
                      done.stderr)
        self.assertNotIn("REACHED", done.stdout)
        self.assertEqual(self.registry(), self.registry_before)
        gparts = self.read("gpart.log")
        for verb in ("destroy", "create", "add", "bootcode"):
            self.assertNotIn("gpart " + verb, gparts)
        zpools = self.read("zpool.log")
        self.assertNotIn("labelclear", zpools)
        self.assertNotIn("create", zpools)
        self.assertEqual(self.read("newfs.log"), "")
        self.assertEqual(self.read("dd.log"), "")
        self.assertNotIn("zfs snapshot", self.read("zfs.log"))
        self.assertNotIn("zfs destroy", self.read("zfs.log"))


class RegisterClone(RecheckCase):
    """create-clone onto da7, a blank drive whose bridge reports no ident."""

    def setUp(self):
        super().setUp()
        self.fx_write("da7.ident", "")

    def register(self, swap):
        return self.run_body("cmd_register da7 zclone-N", swap, "zclone-N\n", "partition_target")

    def test_a_blank_drive_swapped_for_one_with_data_is_not_erased(self):
        done = self.register('printf "{}" > "$FX/da7.labels"; printf "{}" > "$FX/da7.list"'.format(
            DA7_FOREIGN_LABELS.replace("\n", "\\n"), DA7_FOREIGN_LIST.replace("\n", "\\n")))
        self.assert_refused(done, "da7", "ident '', 59.6 GiB, no partition table")

    def test_the_drive_gone_at_the_question_is_refused(self):
        done = self.register(GONE)
        self.assert_refused(done, "da7", "ident '', 59.6 GiB, no partition table")

    def test_the_unswapped_drive_is_registered(self):
        done = self.register(NONE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("REACHED partition_target da7", done.stdout)


class MakePrimary(RecheckCase):
    """create-primary onto da7 (a former camera card) while booted from a clone, zclone-K on nda0."""

    def setUp(self):
        super().setUp()
        self.fx_write("mounts", "zclone-K/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n")
        os.remove(os.path.join(self.fx, "status.zroot"))
        self.pool("zclone-K", "/dev/nda0p4")
        self.fx_write("pools", "zclone-K\n")
        self.fx_write("da7.labels", DA7_FOREIGN_LABELS)
        self.fx_write("da7.list", DA7_FOREIGN_LIST)

    def primary(self, swap):
        return self.run_body("cmd_primary da7", swap, "zroot\n", "partition_target")

    def test_the_same_ident_and_size_with_another_partition_table_is_not_erased(self):
        done = self.primary('sed "s/uuid-camera-first/uuid-camera-second/" "$FX/da7.list" > "$FX/x"; mv "$FX/x" "$FX/da7.list"')
        self.assert_refused(done, "da7", "ident 'ident-da7', 59.6 GiB, partitions camera-card")

    def test_a_stock_drive_attached_at_the_question_is_refused(self):
        done = self.primary('echo "da9 da7 da4 nda0" > "$FX/disks"; echo 512 > "$FX/da9.sector"; echo 1073741824 > "$FX/da9.bytes"; '
                            'printf "=>  40  1000  da9  GPT  (1G)\\n  40  900  1  efiboot0  (1G)\\n" > "$FX/da9.labels"')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da9 carries stock label efiboot0", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_the_unswapped_drive_is_partitioned(self):
        done = self.primary(NONE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("REACHED partition_target da7", done.stdout)

    # The copy is stood in for from the partitioning on; verify_copy says
    # whether the check passed.
    COPIED = ('partition_target() { :; }; create_target_pool() { echo 1234; }; import_clone() { :; }; export_clone() { :; }; '
              'send_estimate() { echo 1000; }; send_to_pool() { :; }; set_clone_bootfs_name() { BFS=zroot/ROOT/default; }; '
              'fixup_clone_root() { :; }; copy_boot_partitions() { :; }; '
              'zfs() { case "$1" in snapshot|destroy|list) return 0 ;; esac; command zfs "$@"; }; '
              'zpool() { case "$1 $*" in set*) return 0 ;; *allocated*) echo 1000; return 0 ;; esac; command zpool "$@"; }; '
              'verify_copy() { VERIFY_OK=RESULT; VF_TOOK="1 s"; VF_REPORT="  REPORT STOOD IN FOR"; }')

    def test_a_copy_that_passed_the_check_says_to_boot_from_it(self):
        done = self.run_body("cmd_primary da7", self.COPIED.replace("RESULT", "1"), "zroot\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Shut down, DISCONNECT the drive you booted from (zclone-K) or set the firmware to boot da7 first",
                      done.stdout)
        self.assertNotIn("did not pass", done.stdout)

    def test_a_copy_that_failed_the_check_says_to_keep_the_running_drive(self):
        done = self.run_body("cmd_primary da7", self.COPIED.replace("RESULT", "0"), "zroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("  REPORT STOOD IN FOR\n\n    da7 did not pass the check. Keep using the drive the system runs from now "
                      "(zclone-K); do not boot from da7.\n", done.stdout)
        self.assertNotIn("Shut down", done.stdout)
        self.assertNotIn("Booted from da7", done.stdout)
        self.assertIn("ERROR: zroot on da7 is not the same as zclone-K@primary-", done.stderr)


class RestoreBundle(RecheckCase):
    """restore-bundle onto da7, a blank drive whose bridge reports no ident."""

    def setUp(self):
        super().setUp()
        self.fx_write("da7.ident", "")
        bundle = os.path.join(self.tmp, "fw-20261215T120000Z")
        os.makedirs(bundle)
        write(os.path.join(bundle, "manifest"),
              "zclone_bundle=1\nbundle_format=1\nstream_file=stream.zfs\nstream_encryption=none\nstream_bytes=10\n"
              "source_pool=zroot\nsource_allocated_bytes=5368709120\nsource_sector_size=512\n"
              "source_bootfs=zroot/ROOT/default\nsnapshot=bundle-20261215T120000Z\nesp_sectors=532480\nboot_sectors=1024\n"
              "ashift=12\nhostname=fw\ncreated=2026-12-15 12:00:00\nsource_disk=nda0\n")
        write(os.path.join(bundle, "SHA256"), "")
        self.bundle = bundle

    def restore(self, swap):
        return self.run_body('verify_bundle() {{ :; }}; cmd_restore "{}" da7'.format(self.bundle), swap,
                             "R\nzclone-R\n", "partition_target")

    def test_the_same_empty_ident_with_another_size_is_not_erased(self):
        done = self.restore('echo 250059350016 > "$FX/da7.bytes"')
        self.assert_refused(done, "da7", "ident '', 59.6 GiB, no partition table")

    def test_the_unswapped_drive_is_partitioned(self):
        done = self.restore(NONE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("REACHED partition_target da7", done.stdout)


class UnregisterWipe(RecheckCase):
    """forget-clone --clear zclone-A, attached as da4."""

    def unregister(self, swap):
        return self.run_body("cmd_unregister --clear zclone-A", swap, "zclone-A\n")

    def test_a_byte_copy_with_another_ident_is_not_erased(self):
        # Same partition table, label and rawuuid (a dd copy of the clone), another drive.
        done = self.unregister('echo "WD-COPY-0042" > "$FX/da4.ident"')
        self.assert_refused(done, "da4",
                            "ident 'ident-da4', 59.6 GiB, partitions (null) (null) (null) zclone-A")

    def test_the_unswapped_drive_is_wiped_and_forgotten(self):
        done = self.unregister(NONE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("gpart destroy -F da4", self.read("gpart.log"))
        self.assertNotIn("zclone-A|", self.registry())


class InitStore(RecheckCase):
    """create-store onto da7, a former camera card."""

    def setUp(self):
        super().setUp()
        self.fx_write("da7.labels", DA7_FOREIGN_LABELS)
        self.fx_write("da7.list", DA7_FOREIGN_LIST)

    def init(self, swap):
        return self.run_body("cmd_store init da7", swap, "zclone-store\n")

    def test_the_drive_gone_at_the_question_is_refused(self):
        done = self.init(GONE)
        self.assert_refused(done, "da7", "ident 'ident-da7', 59.6 GiB, partitions camera-card")

    def test_another_drive_with_another_ident_and_table_is_not_erased(self):
        done = self.init('echo "SN-OTHER" > "$FX/da7.ident"; rm -f "$FX/da7.labels" "$FX/da7.list"')
        self.assert_refused(done, "da7", "ident 'ident-da7', 59.6 GiB, partitions camera-card")

    def test_the_unswapped_drive_is_formatted_on_its_own_partition(self):
        # Another store drive is attached: /dev/gpt/zclone-store would be that one.
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088), da7=(512, 64023257088), da9=(512, 32023257088))
        self.fx_write("da9.labels", STORE_LABELS.format("da9"))
        done = self.init(NONE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("gpart destroy -F da7", self.read("gpart.log"))
        self.assertEqual(self.read("newfs.log"), "newfs -U -L zclone-store /dev/da7p1\n")
        self.assertNotIn("da9", self.read("gpart.log").replace("gpart show -l da9", ""))


class WipeStore(RecheckCase):
    """clear-drive on da7, a store drive."""

    def setUp(self):
        super().setUp()
        self.fx_write("da7.labels", STORE_LABELS.format("da7"))
        self.fx_write("da7.list", STORE_LIST.format("da7", "uuid-store-seven"))

    def wipe(self, swap):
        return self.run_body("cmd_erase clear da7", swap, "clear da7\n")

    def test_another_store_drive_swapped_in_is_not_erased(self):
        done = self.wipe('echo "SN-STORE-2" > "$FX/da7.ident"; '
                         'sed "s/uuid-store-seven/uuid-store-other/" "$FX/da7.list" > "$FX/x"; mv "$FX/x" "$FX/da7.list"')
        self.assert_refused(done, "da7", "ident 'ident-da7', 59.6 GiB, partitions zclone-store")

    def test_the_unswapped_drive_is_wiped(self):
        done = self.wipe(NONE)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("gpart destroy -F da7", self.read("gpart.log"))


class RunClone(RecheckCase):
    """refresh-clone on da4 (zclone-A), refresh and rebuild."""

    def test_a_refresh_onto_a_byte_copy_with_another_ident_is_refused(self):
        self.shared("zclone-A-20261201031500")
        self.before = self.zsnaps()
        done = self.run_body("cmd_run da4", 'echo "WD-COPY-0042" > "$FX/da4.ident"', "yes\n")
        self.assert_refused(done, "da4",
                            "ident 'ident-da4', 59.6 GiB, partitions (null) (null) (null) zclone-A")
        self.assertEqual(self.zsnaps(), self.before)

    def test_an_unswapped_refresh_goes_on(self):
        self.shared("zclone-A-20261201031500")
        done = self.run_body("cmd_run da4", NONE, "yes\n", "clone_cycle")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("REACHED clone_cycle da4", done.stdout)

    def test_a_rebuild_onto_a_copy_of_another_size_is_refused(self):
        self.snap("zclone-A-20261101031500", [d.replace("zroot", "zclone-A", 1) for d in
                                               ("zroot", "zroot/ROOT", "zroot/var")])
        self.before = self.zsnaps()
        done = self.run_body("cmd_run da4", 'echo 250059350016 > "$FX/da4.bytes"', "zclone-A\n")
        self.assert_refused(done, "da4",
                            "ident 'ident-da4', 59.6 GiB, partitions (null) (null) (null) zclone-A")
        self.assertEqual(self.read("ondisk.da4").split()[0], "4071825513")

    def test_an_unswapped_rebuild_goes_on(self):
        self.snap("zclone-A-20261101031500", [d.replace("zroot", "zclone-A", 1) for d in ("zroot", "zroot/var")])
        done = self.run_body("cmd_run da4", NONE, "zclone-A\n", "rebuild_clone_pool")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("REACHED rebuild_clone_pool da4", done.stdout)


if __name__ == "__main__":
    unittest.main()

# End of File #
