"""opn-zclone: smaller cases of several commands.

- A mounted device that cannot be traced to a disk stops only the commands
  that erase a drive; create-store and clear-drive say the true reason.
- restore-bundle refuses a pool name that is imported already before its
  questions; restore-bundle and rescue take a lone drive name as DISK.
- status says (none) for empty lists.
- Reading an old drive's version leaves no folder behind.
- rescue also names the zroot pools that zpool import sees.
- update logs that it kept the replaced version only when it did.

Same method as test_zclone_bundle.py and test_zclone_rescue.py, whose
cases this module uses.
Run: python3 -m unittest discover -s tests
"""

import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import SCRIPT, ZcloneCase, write
from test_zclone_install import InstallCase
from test_zclone_rescue import COPIED, RescueCase, STOCK_LABELS, STOCK_SHOW


def script_text():
    with open(SCRIPT) as handle:
        return handle.read()


class InUseByTheDrivesOwnCount(ZcloneCase):
    """Whether a drive is in use is the kernel's count of opens (geom Mode); mounts and the like only word why."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088), da7=(512, 64023257088))
        write(os.path.join(self.fx, "mounts"), "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n"
                                               "/dev/ufsid/0123456789abcdef on /media/card (ufs, local)\n")

    def mode(self, disk, mode):
        write(os.path.join(self.fx, "mode." + disk), mode)

    def test_a_mount_that_cannot_be_traced_stops_only_the_drive_it_is_on(self):
        done = self.harness("assert_not_in_use da4 && echo usable")
        self.assertEqual(done.stdout, "usable\n", done.stderr)
        self.mode("da4", "r1w0e0")
        done = self.harness("assert_not_in_use da4")
        self.assertEqual(done.returncode, 1)
        self.assertIn("da4 cannot be used: the system holds it open (geom Mode r1w0e0), and not by a mount, swap or pool "
                      "this program can name (geli, gmirror, or a program reading it?); release it first", done.stderr)

    def test_a_mount_traced_to_the_drive_is_named(self):
        write(os.path.join(self.fx, "mounts"), "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n"
                                               "/dev/da4p1 on /media/card (msdosfs, local)\n")
        done = self.harness("assert_not_in_use da4")
        self.assertEqual(done.returncode, 1)
        self.assertIn("da4 cannot be used: '/dev/da4p1' is mounted on '/media/card'; unmount it first", done.stderr)

    def test_no_mode_or_no_answer_counts_as_in_use(self):
        for mode in ("none", "fail"):
            self.mode("da4", mode)
            done = self.harness("assert_not_in_use da4")
            self.assertEqual(done.returncode, 1, mode)
            self.assertIn("da4 cannot be used: its state could not be read ('geom disk list da4' shows no Mode line), "
                          "so it counts as in use", done.stderr)
        for mode in ("r0w0e1", "r0w1e0", "R0W0E0", "r0w0e00"):
            self.mode("da4", mode)
            self.assertEqual(self.harness("assert_not_in_use da4").returncode, 1, mode)

    def test_no_command_has_a_second_rule(self):
        text = script_text()
        for gone in ("disk_has_mounts", "mounts_text", "DHM_UNTRACED", " traced\n", "need_pool_disks\n\tRESCUE_OK"):
            self.assertNotIn(gone, text)
        runs = [line for line in text.splitlines() if "geom disk list" in line and not line.lstrip().startswith(("#", "printf"))]
        self.assertEqual(len(runs), 1, runs)

    def test_create_store_and_clear_drive_say_the_true_reason(self):
        self.mode("da7", "r1w1e1")
        body = ('disk_exists() { :; }; show_drive() { :; }; confirm_exact() { :; }; drive_recheck() { :; }; '
                'POOL=zroot; SOURCE_DISKS=nda0; ')
        done = self.harness(body + "cmd_store init da7")
        self.assertEqual(done.returncode, 1)
        self.assertIn("da7 cannot be used: the system holds it open (geom Mode r1w1e1)", done.stderr)
        write(os.path.join(self.fx, "da7.labels"), "=>  40  1000  da7  GPT  (1G)\n  40  100  1  zclone-store  (1M)\n")
        done = self.harness(body + "cmd_erase clear da7")
        self.assertEqual(done.returncode, 1)
        self.assertIn("da7 cannot be erased: the system holds it open (geom Mode r1w1e1)", done.stderr)
        with open(os.path.join(self.fx, "gpart.log")) as handle:
            self.assertNotIn("gpart destroy", handle.read())


class RestorePoolName(ZcloneCase):
    """restore-bundle refuses a pool name that is imported already, before its questions."""

    BODY = ('assert_source_ok() { :; }; warn_if_no_hook() { :; }; restore_pick_bundle() { BUNDLE="$FX"; }; '
            'bundle_load() { b="$1"; m_alloc=1; m_sec=512; }; verify_bundle() { :; }; bundle_features() { :; }; '
            'disk_exists() { :; }; assert_geometry_ok() { :; }; refuse_stock_labels() { :; }; '
            'restore_write() { echo "WRITTEN $*"; exit 0; }; CMD=restore-bundle; ')

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da7=(512, 64023257088))

    def test_a_clone_name_that_is_imported_is_refused_before_the_question(self):
        write(os.path.join(self.fx, "pools"), "zroot\nzclone-Moss\n")
        done = self.harness(self.BODY + "cmd_restore da7", answers="Moss\nzclone-Moss\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("a pool named zclone-Moss is already imported on this system", done.stderr)
        self.assertNotIn("RESTORE will DESTROY", done.stdout)
        self.assertNotIn("WRITTEN", done.stdout)

    def test_a_free_name_goes_on(self):
        done = self.harness(self.BODY + "cmd_restore da7", answers="Moss\nzclone-Moss\n")
        self.assertIn("RESTORE will DESTROY", done.stdout)
        self.assertIn("WRITTEN da7 zclone-Moss", done.stdout)

    def test_a_lone_drive_name_is_the_disk(self):
        done = self.harness(self.BODY.replace('restore_pick_bundle() { BUNDLE="$FX"; }; ',
                                              'restore_pick_bundle() { echo "STORE [$1]"; BUNDLE="$FX"; }; ')
                            + "cmd_restore da7", answers="Moss\nzclone-Moss\n")
        self.assertIn("STORE []", done.stdout)
        self.assertIn("WRITTEN da7 zclone-Moss", done.stdout)


class StatusNone(ZcloneCase):
    def test_empty_lists_say_none(self):
        done = self.run_zclone("status")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Clone snapshots on zroot:\n  (none)\n", done.stdout)
        self.assertIn("Exported clone pools visible right now:\n  (none)\n", done.stdout)

    def test_full_lists_are_shown(self):
        for tool, case in (("zfs", "*\"-t snapshot -d 1 zroot\"*) printf 'zroot@zclone-A-20261215031500\\t1M\\tMon Dec 15\\n'; exit 0 ;;"),
                           ("zpool", "import) printf '   pool: zclone-B\\n     id: 42\\n  state: ONLINE\\n'; exit 0 ;;")):
            os.rename(os.path.join(self.bin, tool), os.path.join(self.fx, tool + "-before"))
            write(os.path.join(self.bin, tool), '#!/bin/sh\ncase "$*" in\n  {}\nesac\nexec "$FX/{}-before" "$@"\n'.format(case, tool))
            os.chmod(os.path.join(self.bin, tool), 0o755)
        done = self.run_zclone("status")
        self.assertIn("Clone snapshots on zroot:\n  zroot@zclone-A-20261215031500", done.stdout)
        self.assertIn("Exported clone pools visible right now:\n     pool: zclone-B\n", done.stdout)


class RescueLoneDisk(RescueCase):
    def test_a_lone_drive_name_is_the_disk_and_the_store_is_beside_the_script(self):
        body = ('disk_exists() { tr " " "\\n" < "$FX/disks" | grep -qx -- "$1"; }; '
                'MOUNTD_PIDFILE="$FX/mountd.pid"; wait_for_new_disk() { die "would wait"; }; verify_bundle() { :; }; '
                'partition_target() { echo "REACHED partition_target $1"; exit 0; }; cmd_rescue nda0')
        # $0 is "harness", in the store's folder, as /mnt/opn-zclone is in /mnt.
        done = subprocess.run(["dash", "-c", '. "$1"; ' + body, "harness", self.library], capture_output=True,
                              text=True, input="1\nzroot\n", env=self.env(), timeout=60, cwd=self.store)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("no such directory", done.stderr)
        self.assertIn("REACHED partition_target nda0", done.stdout)


class TheLookLeavesNoFolder(RescueCase):
    def test_reading_an_old_drive_leaves_no_folder(self):
        self.fx_write("nda0.labels", STOCK_LABELS)
        self.fx_write("nda0.show", STOCK_SHOW)
        from test_zclone_rescue import STOCK_LIST, ZDB_OLD
        self.fx_write("nda0.list", STOCK_LIST)
        self.fx_write("zdb.nda0p4", ZDB_OLD)
        stand_in = ('zpool() { case "$*" in "import -o readonly=on -N -f -R "*) echo zroot >> "$FX/pools"; return 0 ;; '
                    '"get -H -o value bootfs zroot") echo zroot/ROOT/default; return 0 ;; '
                    '"export zroot") grep -vx zroot "$FX/pools" > "$FX/pools.new"; mv "$FX/pools.new" "$FX/pools"; return 0 ;; esac; '
                    'command zpool "$@"; }; '
                    'mount() { case "$*" in "-t zfs -o ro "*) return 0 ;; esac; command mount "$@"; }; umount() { :; }; ')
        done = self.rescue('"{}" nda0'.format(self.bundle), "nda0\nzroot\n", stand_in=stand_in, first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("REACHED partition_target nda0", done.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.fx, "altroot-look")), os.listdir(self.fx))


class RescueSeesImportablePools(RescueCase):
    """A pool named zroot that only zpool import shows (zdb reads no label on its drive)."""

    def setUp(self):
        super().setUp()
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da7=(512, 64023257088),
                   nda1=(512, 21474836480))
        write(os.path.join(self.fx, "disks"), "nda1 nda0 da7 da1 da0 cd0\n")
        for name in ("esp.img", "gptzfsboot"):
            shutil.copy(os.path.join(self.bundle, name), os.path.join(self.fx, "dev.nda0p" + ("1" if name == "esp.img" else "2")))
        write(os.path.join(self.fx, "dev.nda0"), "P" * 446 + "the drive's own partition table")

    def importable(self, device):
        self.fx_write("importable", "   pool: zroot\n     id: 9081726354\n  state: ONLINE\n action: x\n config:\n\n"
                                    "\tzroot       ONLINE\n\t  {}    ONLINE\n".format(device))

    def test_a_pool_on_a_drive_that_can_be_told_is_named_by_the_drive(self):
        self.importable("nda1p4")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=COPIED)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Other drives hold a pool named zroot or the stock labels:\n  nda1: 20.0 GiB, a pool named zroot\n",
                      done.stdout)
        tail = done.stdout[done.stdout.index("  MATCH "):]
        self.assertRegex(tail, r"\n      sh \S+ clear-drive nda1\n")

    def test_a_pool_whose_drive_cannot_be_told_is_named_without_one(self):
        self.importable("diskid/DISK-SN0000STANDIN2p4")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=COPIED)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("  a pool named zroot (id 9081726354) that 'zpool import' sees, on a drive that could not be told\n",
                      done.stdout)
        tail = done.stdout[done.stdout.index("  MATCH "):]
        self.assertIn("Do not start the firewall yet.", tail)
        self.assertIn("(the pool with id 9081726354: its drive could not be told; 'zpool import' lists its devices)", tail)

    def test_the_pool_on_the_target_is_not_named(self):
        self.importable("nda0p4")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertNotIn("Other drives hold", done.stdout)


class UpdateLogLine(InstallCase):
    """update writes that it kept the replaced version only when it did."""

    def setUp(self):
        super().setUp()
        self.first_install()

    def log(self):
        with open(os.path.join(self.state, "zclone.log")) as handle:
            return [line for line in handle if " update: " in line]

    def test_kept_is_logged_when_the_new_version_is_in_place(self):
        self.publish(self.variant("20991231.30", entries=(("20991231.30", "a change"),)))
        done = self.run_file(self.installed, "update", answers="yes\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.log()), 1)
        self.assertIn("update: {} -> 20991231.30; {} kept as '".format(self.version, self.version), self.log()[0])

    def test_nothing_kept_is_not_logged_as_kept(self):
        # A new version whose install ends well without putting itself in place.
        stand_in = ('#!/bin/sh\n#\n# opn-zclone - a stand-in whose install changes nothing\nVERSION="20991231.31"\n'
                    '# --- changelog ---\n#   20991231.31  a stand-in\n# --- end changelog ---\nexit 0\n\n# End of File #\n')
        self.publish(stand_in)
        done = self.run_file(self.installed, "update", answers="yes\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("Kept ", done.stdout)
        self.assertFalse(os.path.exists(self.previous))
        self.assertEqual(len(self.log()), 1)
        self.assertNotIn("kept", self.log()[0])

if __name__ == "__main__":
    unittest.main()

# End of File #
