"""opn-zclone rescue, and a drive that holds a system as the target of create-primary.

rescue runs on OPNsense's installer image: / is a read-only UFS on the
stick it started from (da0 here, /dev/ufs/OPNsense_Install), the bundle
store is mounted read-only at /mnt (da1, gpt/zclone-store), and the script
runs from the store. The other drives: nda0, the internal drive (blank, or
holding the old system: stock labels and a pool zroot that zdb reads), da7
an attached drive, cd0 an empty optical drive. Each test checks what is
offered, what is refused and why, the two answers before a drive that holds
a system is erased, a drive swapped at the question, that the store is never
touched, a failed receive, age missing or taken from the store, and the
folder put at mountd's pid file while the run lasts.

Uses the stateful stand-ins of test_zclone_rebuild.py and the diskinfo of
test_zclone_recheck.py, with zdb (fx/zdb.PROVIDER holds what zdb -l and
zdb -lu print), a zpool that lists fx/importable for "zpool import", a gpart
that prints fx/DISK.show for "gpart show DISK", and a date that takes the
BSD form "date -r SECONDS".
Run: python3 -m unittest discover -s tests
"""

import hashlib
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import write
from test_zclone_rebuild import GPART, ZPOOL
from test_zclone_recheck import DISKINFO, LOGGING, RecheckCase

LIVE_MOUNTS = ("/dev/ufs/OPNsense_Install on / (ufs, local, noatime, read-only)\n"
               "tmpfs on /tmp (tmpfs, local)\n"
               "/dev/gpt/zclone-store on /mnt (ufs, local, read-only)\n")
LIVE_GLABEL = ("ufs/OPNsense_Install  N/A  da0s2a\n"
               "gpt/zclone-store  N/A  da1p1\n")
STORE_LABELS = "=>  40  125045344  da1  GPT  (60G)\n  40  125045304  1  zclone-store  (60G)\n"
STOCK_LABELS = ("=>  40  41942960  nda0  GPT  (20G)\n  40  1024  2  gptboot0  (512K)\n"
                "  2048  532480  1  efiboot0  (260M)\n  534528  4194304  3  swap0  (2.0G)\n"
                "  4728832  37212160  4  zfs0  (18G)\n")
STOCK_SHOW = ("=>  40  41942960  nda0  GPT  (20G)\n  40  1024  2  freebsd-boot  (512K)\n"
              "  2048  532480  1  efi  (260M)\n  534528  4194304  3  freebsd-swap  (2.0G)\n"
              "  4728832  37212160  4  freebsd-zfs  (18G)\n")
STOCK_LIST = ("Geom name: nda0\nProviders:\n1. Name: nda0p1\n   rawuuid: uuid-old-efi\n   label: efiboot0\n"
              "2. Name: nda0p2\n   rawuuid: uuid-old-boot\n   label: gptboot0\n"
              "3. Name: nda0p3\n   rawuuid: uuid-old-swap\n   label: swap0\n"
              "4. Name: nda0p4\n   rawuuid: uuid-old-zfs\n   label: zfs0\nConsumers:\n1. Name: nda0\n")
OLD_POOL_GUID = "4800112233445566778"
ZDB_OLD = ("------------------------------------\nLABEL 0\n------------------------------------\n"
           "    version: 5000\n    name: 'zroot'\n    state: 0\n    txg: 107\n"
           "    pool_guid: " + OLD_POOL_GUID + "\n    hostname: ''\n    top_guid: 2213\n"
           "    Uberblock[0]\n\tmagic = 0000000000bab10c\n\ttxg = 105\n\ttimestamp = 1796800000 UTC = x\n"
           "    Uberblock[3]\n\tmagic = 0000000000bab10c\n\ttxg = 107\n\ttimestamp = 1796890000 UTC = x\n"
           "    Uberblock[1]\n\tmagic = 0000000000bab10c\n\ttxg = 102\n\ttimestamp = 1796790000 UTC = x\n")

ZDB = r'''f="$FX/zdb.${2#/dev/}"
[ -f "$f" ] || { echo "failed to unpack label 0" >&2; exit 2; }
cat "$f"'''

ZPOOL_WRAP = r'''case "$*" in
  import) [ -f "$FX/importable" ] && cat "$FX/importable"; exit 0 ;;
esac
exec "$FX/zpool-stateful" "$@"'''

GPART_WRAP = r'''if [ "$1" = show ] && [ "$2" != -l ] && [ -f "$FX/$2.show" ]; then echo "gpart $*" >> "$FX/gpart.log"; cat "$FX/$2.show"; exit 0; fi
exec "$FX/gpart-stateful" "$@"'''

DATE_WRAP = r'''if [ "$1" = -r ]; then shift; s="$1"; shift; exec "$REALDATE" -u -d "@$s" "$@"; fi
exec "$REALDATE" "$@"'''

DF = r'''case "$1" in
  -T) printf 'Filesystem Type\n/dev/gpt/zclone-store ufs 1 1 1 1%% /x\n' ;;
  -k) printf 'Filesystem 1024-blocks Used Avail Capacity Mounted\n/dev/gpt/zclone-store 900000000 10 800000000 1%% /x\n' ;;
  *) printf 'Filesystem 1024-blocks Used Avail Capacity Mounted\n%s 900000000 10 800000000 1%% /x\n' "$(cat "$FX/dfdev")" ;;
esac'''

FEATURES = "feature@async_destroy\tenabled\nfeature@lz4_compress\tactive\nfeature@zstd_compress\tenabled\nfeature@draid\tdisabled\n"

# The copy is stood in for from restore_write on; the check after it reads
# the drive's ESP and boot code from fx/dev.NAME files.
COPIED = ('restore_write() { echo "WRITTEN $1 $2 $3 $4 $5 $6"; UUID=uuid-new; GUID=777; BFS=zroot/ROOT/default; IMPORTED_POOL=zroot; '
          'echo zroot >> "$FX/pools"; }; scrub_pool() { echo "SCRUBBED $1 $2"; VF_PROBLEM="${SCRUB_PROBLEM:-}"; }; '
          'sha256() { [ "$1" = -q ] && shift; case "${1:-}" in /dev/*) f="$FX/dev.${1#/dev/}"; [ -f "$f" ] || return 1; set -- "$f" ;; esac; '
          'if [ $# -eq 0 ]; then sha256sum | cut -d" " -f1; else sha256sum "$1" | cut -d" " -f1; fi; }; '
          'device_head() { head -c "$2" "$FX/dev.${1#/dev/}"; }; '
          'dd() { for a; do case "$a" in if=*) i="${a#if=}" ;; esac; done; case "$i" in /dev/*) i="$FX/dev.${i#/dev/}" ;; esac; '
          '[ -f "$i" ] || { echo "dd: $i: No such file or directory" >&2; return 1; }; cat "$i"; }; ')


def file_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


class RescueCase(RecheckCase):
    """The installer image on da0, the store on da1 (mounted at /mnt), nda0 blank, da7, an empty cd0."""

    def setUp(self):
        super().setUp()
        for name, body in (("zpool-stateful", ZPOOL), ("gpart-stateful", GPART)):
            write(os.path.join(self.fx, name), "#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(self.fx, name), 0o755)
        for name, body in (("zdb", ZDB), ("zpool", ZPOOL_WRAP), ("gpart", GPART_WRAP), ("df", DF)):
            path = os.path.join(self.bin, name)
            if os.path.lexists(path):
                os.remove(path)
            write(path, "#!/bin/sh\n" + body + "\n")
            os.chmod(path, 0o755)
        os.remove(os.path.join(self.bin, "date"))
        write(os.path.join(self.bin, "date"), "#!/bin/sh\n" + DATE_WRAP + "\n")
        os.chmod(os.path.join(self.bin, "date"), 0o755)
        for tool in ("dirname", "head", "cmp", "rmdir", "mktemp"):
            if not os.path.lexists(os.path.join(self.bin, tool)):
                os.symlink(shutil.which(tool), os.path.join(self.bin, tool))
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da7=(512, 64023257088))
        write(os.path.join(self.fx, "disks"), "nda0 da7 da1 da0 cd0\n")
        self.fx_write("mounts", LIVE_MOUNTS)
        self.fx_write("glabel", LIVE_GLABEL)
        self.fx_write("pools", "")
        self.fx_write("dfdev", "/dev/gpt/zclone-store")
        os.remove(os.path.join(self.fx, "status.zroot"))
        self.fx_write("da1.labels", STORE_LABELS)
        self.fx_write("da1.list", "Geom name: da1\nProviders:\n1. Name: da1p1\n   rawuuid: uuid-store\n   label: zclone-store\n")
        self.fx_write("da4.labels", "")
        # The store, mounted read-only at /mnt on the real system, and one bundle in it.
        self.store = os.path.join(self.tmp, "store")
        self.bundle = os.path.join(self.store, "zclone-bundles", "OPNsense-20261210T120000Z")
        os.makedirs(self.bundle)
        write(os.path.join(self.bundle, "manifest"),
              "zclone_bundle=1\nbundle_format=1\nstream_file=stream.zfs\nstream_encryption=none\nstream_bytes=1100000000\n"
              "source_pool=zroot\nsource_allocated_bytes=1150000000\nsource_sector_size=512\nhostname=OPNsense.internal\n"
              "source_bootfs=zroot/ROOT/default\nsnapshot=bundle-20261210120000\nesp_sectors=532480\nboot_sectors=1024\n"
              "ashift=0\ncreated=2026-12-10 12:01:00 UTC\ncreated_epoch=1796904060\nsource_disk=nda0\n"
              "efi_ref=/dev/gpt/efiboot0\nswap_ref=/dev/nda0p3\nopnsense_version=26.7\nmin_restore_bytes=12884901888\n")
        write(os.path.join(self.bundle, "SHA256"), "")
        write(os.path.join(self.bundle, "stream.zfs"), "stream stand-in\n")
        write(os.path.join(self.bundle, "features.txt"), FEATURES)
        for name, text in (("esp.img", "EFI system partition image, 260 MiB stand-in\n"),
                           ("pmbr", "P" * 446 + "partition table area, not compared"),
                           ("gptzfsboot", "gptzfsboot stand-in of the bundle\n")):
            write(os.path.join(self.bundle, name), text)
        # The list a bundle carries; the check after a rescue compares the
        # drive's EFI partition with the checksum listed for esp.img.
        write(os.path.join(self.bundle, "SHA256"), "".join(
            "{}  {}\n".format(file_sha256(os.path.join(self.bundle, name)), name)
            for name in ("manifest", "stream.zfs", "esp.img", "pmbr", "gptzfsboot", "features.txt")))
        write(os.path.join(self.store, "opn-zclone"), "#!/bin/sh\n# opn-zclone - stand-in\nVERSION=\"20261215.6\"\n")
        self.mountd = os.path.join(self.fx, "mountd.pid")
        self.store_before = self.listing(self.store)

    def env(self):
        env = super().env()
        env["REALDATE"] = shutil.which("date")
        return env

    @staticmethod
    def listing(top):
        found = []
        for folder, _, files in os.walk(top):
            for name in files:
                path = os.path.join(folder, name)
                with open(path, "rb") as handle:
                    found.append((os.path.relpath(path, top), handle.read()))
        return sorted(found)

    def system_on_nda0(self):
        """nda0 holds the old system: stock labels and pool zroot."""
        self.fx_write("nda0.labels", STOCK_LABELS)
        self.fx_write("nda0.show", STOCK_SHOW)
        self.fx_write("nda0.list", STOCK_LIST)
        self.fx_write("zdb.nda0p4", ZDB_OLD)

    def rescue(self, args, answers, swap=":", stand_in="", first_change=None):
        """Run rescue ARGS; SWAP (shell) right after each confirmation; FIRST_CHANGE, if named, ends the run there."""
        body = ('disk_exists() { tr " " "\\n" < "$FX/disks" | grep -qx -- "$1"; }; '
                'MOUNTD_PIDFILE="$FX/mountd.pid"; wait_for_new_disk() { die "would wait for a new drive"; }; '
                'verify_bundle() { echo "CHECKSUMS VERIFIED"; }; '
                'confirm_exact() { printf "Type exactly \\"%s\\": " "$1"; read -r ans || die "no input"; '
                '[ "$ans" = "$1" ] || die "aborted by user"; ' + swap + '; }; ' + stand_in)
        if first_change:
            body += first_change + '() { echo "REACHED ' + first_change + ' $1"; [ -d "$MOUNTD_PIDFILE" ] && echo "MOUNTD FOLDER"; exit 0; }; '
        return self.harness(body + 'cmd_rescue ' + args, answers=answers)

    def assert_nothing_changed(self, done):
        self.assertNotIn("REACHED", done.stdout)
        self.assertNotIn("WRITTEN", done.stdout)
        gparts = self.read("gpart.log")
        for verb in ("destroy", "create", "add", "bootcode"):
            self.assertNotIn("gpart " + verb, gparts)
        self.assertNotIn("create", self.read("zpool.log"))
        self.assertNotIn("labelclear", self.read("zpool.log"))
        self.assertEqual(self.read("dd.log"), "")
        self.assert_store_untouched()
        self.assertFalse(os.path.exists(self.mountd), "the folder at mountd's pid file was left")

    def assert_store_untouched(self):
        self.assertEqual(self.listing(self.store), self.store_before)
        for line in self.read("gpart.log").splitlines():
            self.assertFalse(line.endswith(" da1") and not line.startswith("gpart show"), line)


class Refusals(RescueCase):

    def test_a_system_running_from_zfs_is_sent_to_restore_bundle(self):
        self.fx_write("mounts", "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n")
        done = self.rescue('"{}" nda0'.format(self.bundle), "1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("this system runs from ZFS (pool zroot); rescue is for OPNsense's installer image. "
                      "Here 'opn-zclone restore-bundle --primary' makes a drive from a bundle", done.stderr)
        self.assert_nothing_changed(done)

    def test_a_start_drive_that_cannot_be_told_is_still_refused_by_its_own_state(self):
        # Which drive '/dev/ufs/OPNsense_Install' is cannot be told; da0 is
        # open (a read-only UFS mount by label), which is enough.
        self.disks(da0=(512, 64023257088))
        self.fx_write("glabel", "gpt/zclone-store  N/A  da1p1\n")
        self.fx_write("mode.da0", "r1w0e1")
        done = self.rescue('"{}" da0'.format(self.bundle), "1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da0 cannot take the bundle: the system holds it open (geom Mode r1w0e1)", done.stderr)
        self.assert_nothing_changed(done)

    def test_a_bundle_drive_that_cannot_be_told_is_still_refused_by_its_own_state(self):
        self.fx_write("dfdev", "/dev/gpt/some-other-label")
        self.fx_write("glabel", "ufs/OPNsense_Install  N/A  da0s2a\n")
        self.fx_write("mode.da1", "r1w0e1")
        done = self.rescue('"{}" da1'.format(self.bundle), "1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da1 cannot take the bundle: the system holds it open (geom Mode r1w0e1)", done.stderr)
        self.assert_nothing_changed(done)

    def test_the_menu_offers_only_the_drives_that_may_take_it_and_says_why_the_others_not(self):
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480),
                   da7=(512, 64023257088), da5=(4096, 64023257088), da6=(512, 4294967296), da8=(512, 64023257088))
        write(os.path.join(self.fx, "disks"), "da8 nda0 da7 da6 da5 da1 da0 cd0\n")
        self.fx_write("mounts", LIVE_MOUNTS + "/dev/da8p2 on /media (msdosfs, local)\n")
        done = self.rescue('"{}"'.format(self.bundle), "9\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Drives left out:\n"
                      "  cd0: no media\n"
                      "  da0: the drive this system was started from\n"
                      "  da1: it holds the bundle\n"
                      "  da5: sector size differs: source=512 target=4096 (the copied EFI partition needs the same sector size)\n"
                      "  da6: target (4.0 GiB) is below the 12.0 GiB minimum\n"
                      "  da8: '/dev/da8p2' is mounted on '/media'; unmount it first\n", done.stdout)
        offered = [line.split(")")[1].split()[0] for line in done.stderr.splitlines() if line.startswith("  ") and ") " in line]
        self.assertEqual(offered, ["da7", "nda0"])
        self.assert_nothing_changed(done)

    def test_each_left_out_drive_is_refused_when_named(self):
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da6=(512, 4294967296))
        for disk, why in (("da0", "the drive this system was started from"), ("da1", "it holds the bundle"),
                          ("da6", "target (4.0 GiB) is below the 12.0 GiB minimum")):
            with self.subTest(disk=disk):
                done = self.rescue('"{}" {}'.format(self.bundle, disk), "1\n")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("ERROR: {} cannot take the bundle: {}".format(disk, why), done.stderr)
                self.assert_nothing_changed(done)

    def test_the_script_s_own_drive_is_left_out(self):
        # The bundle is on an NFS mount, the script on a stick of its own (da7).
        stand_in = ('path_disk() { case "$1" in *zclone-bundles*) return 0 ;; *) echo da7 ;; esac; }; ')
        done = self.rescue('"{}" da7'.format(self.bundle), "1\n", stand_in=stand_in)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da7 cannot take the bundle: it holds this script", done.stderr)

    def test_a_member_of_an_imported_pool_is_left_out(self):
        self.fx_write("pools", "tank\n")
        self.pool("tank", "/dev/da7p1")
        done = self.rescue('"{}" da7'.format(self.bundle), "1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da7 cannot take the bundle: it is a member of the imported pool tank", done.stderr)

    def test_no_drive_at_all_says_so_and_why(self):
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088))
        write(os.path.join(self.fx, "disks"), "da1 da0 cd0\n")
        done = self.rescue('"{}"'.format(self.bundle), "1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Drives left out:\n  cd0: no media\n  da0: the drive this system was started from\n"
                      "  da1: it holds the bundle\n", done.stdout)
        self.assertIn("ERROR: no drive can take this bundle (see above); nothing was changed", done.stderr)
        self.assert_nothing_changed(done)

    def test_without_a_store_beside_the_script_it_says_how_to_mount_it(self):
        done = self.rescue('', "1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("mount -o ro /dev/gpt/zclone-store /mnt, then sh /mnt/opn-zclone rescue", done.stderr)
        self.assert_nothing_changed(done)

    def test_a_feature_this_system_lacks_is_refused_before_anything_is_erased(self):
        with open(os.path.join(self.bundle, "features.txt"), "a") as handle:
            handle.write("feature@raidz_expansion\tactive\nfeature@fast_dedup\tenabled\n")
        self.store_before = self.listing(self.store)
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("the bundle's pool uses ZFS features this system does not have: raidz_expansion fast_dedup; "
                      "nothing was changed", done.stderr)
        self.assert_nothing_changed(done)


class TwoAnswers(RescueCase):

    def test_a_blank_drive_needs_only_zroot(self):
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("HOLDS A SYSTEM", done.stdout)
        self.assertIn('RESCUE will DESTROY everything on nda0', done.stdout)
        self.assertIn("REACHED partition_target nda0\nMOUNTD FOLDER", done.stdout)

    def test_a_drive_with_a_system_is_described_and_needs_its_name_then_zroot(self):
        self.system_on_nda0()
        done = self.rescue('"{}" nda0'.format(self.bundle), "nda0\nzroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("nda0 HOLDS A SYSTEM, which is lost when the drive is erased:\n"
                      "  drive:      20.0 GiB, stock labels (gptboot0 and others)\n"
                      "  pool:       pool 'zroot'\n"
                      "  version:    could not be read\n"
                      "  last used:  2026-12-10 08:06 UTC\n"
                      "To erase it anyway, type the drive's name first.\n"
                      'Type exactly "nda0": RESCUE will DESTROY everything on nda0', done.stdout)
        self.assertIn("REACHED partition_target nda0", done.stdout)

    def test_the_version_is_read_from_the_pool_imported_read_only(self):
        self.system_on_nda0()
        stand_in = ('zpool() { case "$*" in "import -o readonly=on -N -f -R "*) echo "IMPORT $*" >> "$FX/look.log"; echo zroot >> "$FX/pools"; return 0 ;; '
                    '"get -H -o value bootfs zroot") echo zroot/ROOT/default; return 0 ;; '
                    '"export zroot") echo "EXPORT" >> "$FX/look.log"; return 0 ;; esac; command zpool "$@"; }; '
                    'mount() { case "$*" in "-t zfs -o ro zroot/ROOT/default "*) echo "MOUNT $*" >> "$FX/look.log"; '
                    'mkdir -p "$6/usr/local/opnsense/version"; printf \'{\\n    "CORE_ABI": "26.7",\\n    "CORE_VERSION": "26.7.1",\\n}\\n\' '
                    '> "$6/usr/local/opnsense/version/core"; return 0 ;; esac; command mount "$@"; }; '
                    'umount() { echo "UMOUNT $*" >> "$FX/look.log"; }; ')
        done = self.rescue('"{}" nda0'.format(self.bundle), "nda0\nzroot\n", stand_in=stand_in, first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("  version:    OPNsense 26.7.1\n", done.stdout)
        look = self.read("look.log").splitlines()
        self.assertEqual([line.split()[0] for line in look], ["IMPORT", "MOUNT", "UMOUNT", "EXPORT"])
        self.assertIn(OLD_POOL_GUID, look[0])

    def test_zroot_alone_does_not_erase_a_drive_with_a_system(self):
        self.system_on_nda0()
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\nzroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("aborted by user", done.stderr)
        self.assert_nothing_changed(done)

    def test_the_name_alone_does_not_erase_it(self):
        self.system_on_nda0()
        done = self.rescue('"{}" nda0'.format(self.bundle), "nda0\nnda0\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("aborted by user", done.stderr)
        self.assert_nothing_changed(done)

    def test_the_menu_marks_a_drive_that_holds_a_system(self):
        self.system_on_nda0()
        done = self.rescue('"{}"'.format(self.store), "1\n2\nnda0\nzroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        menu = [line for line in done.stderr.splitlines() if line.startswith("  2) ")]
        self.assertEqual(len(menu), 1, done.stderr)
        self.assertTrue(menu[0].startswith("  2) nda0 ") and menu[0].endswith("holds a system (zroot)"), menu[0])


class Swapped(RescueCase):

    def test_a_drive_swapped_at_the_question_is_not_erased(self):
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target",
                           swap='echo "OTHER-SERIAL" > "$FX/nda0.ident"')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("nda0 is no longer the drive that was checked", done.stderr)
        self.assert_nothing_changed(done)

    def test_a_store_that_became_the_target_at_the_question_is_not_erased(self):
        # The store unplugged and plugged back in as nda0's name.
        swap = 'printf "gpt/zclone-store  N/A  nda0p1\\nufs/OPNsense_Install  N/A  da0s2a\\n" > "$FX/glabel"'
        stand_in = 'drive_recheck() { :; }; '
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target", swap=swap,
                           stand_in=stand_in)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: nda0 cannot take the bundle: it holds the bundle; nothing was changed", done.stderr)
        self.assert_nothing_changed(done)

    def test_a_store_unplugged_at_the_question_stops_the_run(self):
        # Unplugged while mounted: every read of the bundle fails from then on.
        swap = 'printf "ufs/OPNsense_Install  N/A  da0s2a\\n" > "$FX/glabel"; manifest_get() { return 1; }'
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target", swap=swap)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("the bundle '{}' can no longer be read (was the store unplugged?); nothing was changed".format(self.bundle),
                      done.stderr)
        self.assert_nothing_changed(done)


class AfterTheCopy(RescueCase):

    def setUp(self):
        super().setUp()
        for name in ("esp.img", "gptzfsboot"):
            shutil.copy(os.path.join(self.bundle, name), os.path.join(self.fx, "dev.nda0p" + ("1" if name == "esp.img" else "2")))
        write(os.path.join(self.fx, "dev.nda0"), "P" * 446 + "the drive's own partition table")

    def test_a_good_copy_says_match_and_what_to_do(self):
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=COPIED)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("WRITTEN nda0 zroot efiboot0 gptboot0 swap0 zfs0", done.stdout)
        self.assertIn("SCRUBBED zroot nda0", done.stdout)
        self.assertIn("  MATCH  The whole pool read back with 0 errors;", done.stdout)
        self.assertIn("Shut down (shutdown -p now), remove the installer stick and the bundle store, then start "
                      "the firewall from nda0.", done.stdout)
        self.assertIn("zpool export zroot", self.read("zpool.log"))
        self.assert_store_untouched()
        self.assertFalse(os.path.exists(self.mountd))

    def test_an_esp_that_differs_says_do_not_rely_and_exits_1(self):
        write(os.path.join(self.fx, "dev.nda0p1"), "something else\n")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=COPIED)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("  DIFFERENT  Not as in the bundle: EFI partition. Do not rely on this drive.", done.stdout)
        self.assertIn("Do not start from nda0; run rescue again.", done.stdout)
        self.assertNotIn("Shut down", done.stdout)

    def test_a_scrub_with_errors_says_failed(self):
        done = self.harness_scrub("3 checksum errors; ")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("  FAILED  Reading the pool back: 3 checksum errors. Do not rely on this drive.", done.stdout)

    def harness_scrub(self, problem):
        return self.rescue('"{}" nda0'.format(self.bundle), "zroot\n",
                           stand_in=COPIED + 'SCRUB_PROBLEM="{}"; '.format(problem))

    def test_a_failed_receive_exports_the_pool_and_leaves_the_store(self):
        stand_in = ('partition_target() { echo "partition_target $*" >> "$FX/gpart.log"; }; '
                    'zfs() { case "$1" in receive) cat > /dev/null; echo "cannot receive: checksum mismatch" >&2; return 1 ;; esac; '
                    'command zfs "$@"; }; ')
        self.fx_write("ondisk.nda0", "")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=stand_in)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: zfs receive into zroot failed", done.stderr)
        self.assertIn("exported zroot, which this run had imported", done.stdout)
        self.assertIn("compatibility=off zroot", self.read("zpool.log"))
        self.assertNotIn("zroot", self.read("pools"))
        self.assert_store_untouched()
        self.assertFalse(os.path.exists(self.mountd))


class Mountd(RescueCase):

    def test_an_empty_file_left_by_an_earlier_attempt_is_replaced_and_nothing_is_left(self):
        write(self.mountd, "")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertIn("MOUNTD FOLDER", done.stdout)
        self.assertFalse(os.path.exists(self.mountd))

    def test_a_pid_file_with_a_pid_is_left_as_it_is(self):
        write(self.mountd, "4242\n")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertNotIn("MOUNTD FOLDER", done.stdout)
        with open(self.mountd) as handle:
            self.assertEqual(handle.read(), "4242\n")


class Age(RescueCase):

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.bundle, "manifest")) as handle:
            text = handle.read().replace("stream_file=stream.zfs\nstream_encryption=none\n",
                                         "stream_file=stream.zfs.age\nstream_encryption=age-passphrase\n")
        write(os.path.join(self.bundle, "manifest"), text)
        os.rename(os.path.join(self.bundle, "stream.zfs"), os.path.join(self.bundle, "stream.zfs.age"))
        write(os.path.join(self.bundle, "stream.zfs.age"), "age-encryption.org/v1\nthe plain stream\n")
        os.remove(os.path.join(self.bin, "age"))
        self.store_age = os.path.join(self.store, "age")
        write(self.store_age, "#!/bin/sh\n"
              'echo "STORE AGE $*" >> "$FX/age.log"\ncase "$(cat "$FX/age_mode")" in wrong) echo "age: error: incorrect passphrase" >&2; exit 1 ;; esac\n'
              'for a; do f="$a"; done; tail -n +2 "$f"\n')
        os.chmod(self.store_age, 0o755)
        with open(self.store_age, "rb") as handle:
            write(os.path.join(self.store, "age.sha256"), hashlib.sha256(handle.read()).hexdigest() + "  age\n")
        self.store_before = self.listing(self.store)

    def test_age_missing_everywhere_says_where_to_put_it(self):
        os.remove(self.store_age)
        self.store_before = self.listing(self.store)
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("the stream is encrypted with age, which this system does not have, and the store has no copy of it",
                      done.stderr)
        self.assert_nothing_changed(done)

    def test_a_store_age_that_does_not_match_its_checksum_is_not_used(self):
        with open(self.store_age, "a") as handle:
            handle.write("# changed\n")
        self.store_before = self.listing(self.store)
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("does not match its checksum in 'age.sha256'; nothing was changed", done.stderr)
        self.assert_nothing_changed(done)

    def test_the_store_s_age_is_used_and_the_key_tested_before_the_question(self):
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Using the store's copy of age", done.stdout)
        self.assertIn("The key opens the stream.", done.stdout)
        self.assertLess(done.stdout.index("The key opens the stream."), done.stdout.index("RESCUE will DESTROY"))
        self.assertIn("STORE AGE -d", self.read("age.log"))

    def test_a_wrong_passphrase_is_refused_before_anything_is_erased(self):
        self.mode("age", "wrong")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("age: error: incorrect passphrase", done.stderr)
        self.assertIn("age could not decrypt the stream (wrong passphrase or identity, see above); nothing was changed",
                      done.stderr)
        self.assertNotIn("RESCUE will DESTROY", done.stdout)
        self.assert_nothing_changed(done)

    def mode(self, name, value):
        write(os.path.join(self.fx, name + "_mode"), value)


# zpool import as FreeBSD prints it for the old pool on nda0.
IMPORTABLE_OLD = ("   pool: zroot\n     id: {}\n  state: ONLINE\n action: The pool can be imported using its name or "
                  "numeric identifier.\n config:\n\n\tzroot       ONLINE\n\t  nda0p4    ONLINE\n\n").format(OLD_POOL_GUID)


class PrimaryCase(RescueCase):
    """create-primary while running from clone zclone-K on da7; nda0 is the old internal drive with zroot."""

    def setUp(self):
        super().setUp()
        self.fx_write("mounts", "zclone-K/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n")
        self.pool("zclone-K", "/dev/da7p4")
        self.fx_write("pools", "zclone-K\n")
        self.fx_write("glabel", "")
        self.fx_write("da7.show", "=>  40  125045344  da7  GPT  (60G)\n  40  532480  1  efi  (260M)\n"
                      "  532520  1024  2  freebsd-boot  (512K)\n")
        self.system_on_nda0()
        self.fx_write("importable", IMPORTABLE_OLD)

    def primary(self, answers, swap=":"):
        body = ('disk_exists() { tr " " "\\n" < "$FX/disks" | grep -qx -- "$1"; }; detect_source; '
                'confirm_exact() { printf "Type exactly \\"%s\\": " "$1"; read -r ans || die "no input"; '
                '[ "$ans" = "$1" ] || die "aborted by user"; ' + swap + '; }; '
                'partition_target() { echo "REACHED partition_target $1"; exit 0; }; cmd_primary nda0')
        return self.harness(body, answers=answers)


class MakePrimaryOntoTheOldDrive(PrimaryCase):

    def test_the_old_drive_is_taken_after_its_name_and_zroot(self):
        done = self.primary("nda0\nzroot\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("nda0 HOLDS A SYSTEM", done.stdout)
        self.assertIn('Type exactly "nda0": CREATE-PRIMARY will DESTROY everything on nda0', done.stdout)
        self.assertIn("REACHED partition_target nda0", done.stdout)

    def test_zroot_alone_is_not_enough(self):
        done = self.primary("zroot\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("aborted by user", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_a_second_zroot_drive_is_refused(self):
        self.fx_write("importable", IMPORTABLE_OLD + "   pool: zroot\n     id: 1122334455\n  state: ONLINE\n config:\n\n"
                      "\tzroot       ONLINE\n\t  gpt/zfs1  ONLINE\n")
        done = self.primary("nda0\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("zpool import sees a pool named zroot (id 1122334455) on 'gpt/zfs1', which cannot be traced to a "
                      "drive, so it may not be on nda0; remove that disk first", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_stock_labels_on_another_drive_are_refused(self):
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da7=(512, 64023257088),
                   da9=(512, 21474836480))
        self.fx_write("da9.labels", STOCK_LABELS.replace("nda0", "da9"))
        done = self.primary("nda0\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da9 carries stock label gptboot0; remove that disk, or clear it first ('opn-zclone clear-drive da9'", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_a_second_zroot_drive_attached_at_the_question_is_refused(self):
        swap = ('printf "   pool: zroot\\n     id: 1122334455\\n config:\\n\\n\\tzroot  ONLINE\\n\\t  da9p4  ONLINE\\n" '
                '>> "$FX/importable"')
        done = self.primary("nda0\nzroot\n", swap=swap)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("zpool import sees a pool named zroot (id 1122334455) on 'da9p4', which cannot be traced", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_the_running_clone_s_drive_stays_refused(self):
        body = ('disk_exists() { true; }; detect_source; cmd_primary da7')
        done = self.harness(body, answers="da7\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da7 cannot be used: a drive of zclone-K, the running system", done.stderr)


class StoreTop(RescueCase):
    """create-bundle and create-store keep the script (and age) at the top of the store."""

    def put_as(self, script, extra=""):
        # $0 is the script being run: dash -c's name argument.
        return subprocess.run(["dash", "-c", '. "$1"; store_put_rescue "$2" ' + extra, script, self.library, self.store],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, env=self.env(), timeout=60)

    def test_an_older_copy_is_replaced_and_a_newer_one_kept(self):
        done = self.put_as(self.script)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(os.path.join(self.store, "opn-zclone")) as handle, open(self.script) as mine:
            self.assertEqual(handle.read(), mine.read())
        self.assertFalse([f for f in os.listdir(self.store) if f.startswith(".")])
        write(os.path.join(self.store, "opn-zclone"), "#!/bin/sh\n# opn-zclone - newer\nVERSION=\"20271231.2\"\n")
        done = self.put_as(self.script)
        self.assertIn("The store's opn-zclone is 20271231.2, newer than this one", done.stdout)
        with open(os.path.join(self.store, "opn-zclone")) as handle:
            self.assertIn("20271231.2", handle.read())

    def test_age_is_copied_with_its_checksum_and_nothing_counts_as_a_bundle(self):
        done = self.put_as(self.script, "age")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(os.path.join(self.bin, "age"), "rb") as handle:
            want = hashlib.sha256(handle.read()).hexdigest()
        with open(os.path.join(self.store, "age.sha256")) as handle:
            self.assertEqual(handle.read(), want + "  age\n")
        listed = self.harness('STOREDIR="{}/zclone-bundles"; store_bundles; cmd_bundles "{}"'.format(self.store, self.store))
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertNotIn("Unfinished", listed.stdout)
        self.assertNotIn("age", listed.stdout.replace("stream", ""))
        self.assertEqual(listed.stdout.count("OPNsense-20261210T120000Z"), 2)


MIRROR_HALF = (STOCK_LABELS.replace("nda0", "nda1").replace("gptboot0", "gptboot1").replace("efiboot0", "efiboot1")
               .replace("swap0", "swap1").replace("zfs0", "zfs1"))


class OtherSystems(RescueCase):
    """Another drive with a zroot or the stock labels: rescue goes on and says what to do with it."""

    def setUp(self):
        super().setUp()
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da7=(512, 64023257088),
                   nda1=(512, 21474836480))
        write(os.path.join(self.fx, "disks"), "nda1 nda0 da7 da1 da0 cd0\n")
        self.fx_write("nda1.labels", STOCK_LABELS.replace("nda0", "nda1"))
        self.fx_write("nda1.show", STOCK_SHOW.replace("nda0", "nda1"))
        self.fx_write("zdb.nda1p4", ZDB_OLD)
        for name in ("esp.img", "gptzfsboot"):
            shutil.copy(os.path.join(self.bundle, name), os.path.join(self.fx, "dev.nda0p" + ("1" if name == "esp.img" else "2")))
        write(os.path.join(self.fx, "dev.nda0"), "P" * 446 + "the drive's own partition table")

    def test_it_is_named_before_the_questions_and_not_refused(self):
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Other drives hold a pool named zroot or the stock labels:\n"
                      "  nda1: 20.0 GiB, a pool named zroot and stock labels (gptboot0 and others)\n"
                      "rescue can go on, but the firewall must not be started with such a drive attached. Started with it attached, "
                      "the firewall may run the old drive's system instead of the restored one", done.stdout)
        self.assertLess(done.stdout.index("Other drives hold"), done.stdout.index("RESCUE will DESTROY"))
        self.assertIn("REACHED partition_target nda0", done.stdout)

    def test_the_closing_text_says_not_to_start_and_how_to_erase_it(self):
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=COPIED)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        tail = done.stdout[done.stdout.index("  MATCH "):]
        self.assertIn("    Do not start the firewall yet. These drives hold a pool named zroot or the stock labels:\n"
                      "      nda1: 20.0 GiB, a pool named zroot and stock labels (gptboot0 and others)\n", tail)
        self.assertRegex(tail, r"\n      sh \S+ clear-drive nda1\n")
        self.assertNotIn("then start the firewall from nda0.", tail)

    def test_the_closing_text_is_worked_out_again_at_the_end(self):
        # The old drive is disconnected while the copy runs: the end says to start.
        unplug = COPIED.replace('restore_write() {', 'restore_write() { echo "nda0 da7 da1 da0 cd0" > "$FX/disks"; ')
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=unplug)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Other drives hold a pool named zroot", done.stdout)
        tail = done.stdout[done.stdout.index("  MATCH "):]
        self.assertNotIn("nda1", tail)
        self.assertIn("then start the firewall from nda0.", tail)

    def test_the_drives_rescue_keeps_are_not_named(self):
        self.fx_write("da1.labels", STOCK_LABELS.replace("nda0", "da1"))
        self.fx_write("nda1.labels", "")
        os.remove(os.path.join(self.fx, "zdb.nda1p4"))
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertNotIn("Other drives hold", done.stdout)

    def test_the_other_half_of_an_old_mirror_is_named(self):
        self.fx_write("nda1.labels", MIRROR_HALF)
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("  nda1: 20.0 GiB, a pool named zroot and stock labels (gptboot1 and others)\n", done.stdout)


class MirrorHalf(PrimaryCase):
    """The other half of the old zroot mirror on nda1: create-primary onto nda0 refuses it."""

    def setUp(self):
        super().setUp()
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da7=(512, 64023257088),
                   nda1=(512, 21474836480))
        write(os.path.join(self.fx, "disks"), "nda1 nda0 da7 da1 da0 cd0\n")
        self.fx_write("nda1.show", STOCK_SHOW.replace("nda0", "nda1"))
        self.fx_write("zdb.nda1p4", ZDB_OLD)

    def test_mirror_labels_are_stock_labels(self):
        self.fx_write("nda1.labels", MIRROR_HALF)
        done = self.primary("nda0\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("nda1 carries stock label gptboot1; remove that disk, or clear it first ('opn-zclone clear-drive nda1'", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_a_pool_named_zroot_without_labels_is_refused_with_the_same_pool_guid(self):
        self.fx_write("nda1.labels", "=>  40  41942960  nda1  GPT  (20G)\n  4728832  37212160  4  (null)  (18G)\n")
        done = self.primary("nda0\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("nda1 holds a pool named zroot; remove that disk, or clear it first ('opn-zclone clear-drive nda1'", done.stderr)
        self.assertNotIn("REACHED", done.stdout)


LOOK = ('zpool() { case "$*" in "import -o readonly=on -N -f -R "*) echo "IMPORT" >> "$FX/look.log"; echo zroot >> "$FX/pools"; return 0 ;; '
        '"get -H -o value bootfs zroot") echo zroot/ROOT/default; return 0 ;; '
        '"export zroot") echo "EXPORT" >> "$FX/look.log"; sed -i "/^zroot$/d" "$FX/pools"; return 0 ;; esac; command zpool "$@"; }; '
        'mount() { case "$*" in "-t zfs -o ro zroot/ROOT/default "*) echo "MOUNT" >> "$FX/look.log"; %s ;; esac; command mount "$@"; }; '
        'umount() { echo "UMOUNT $*" >> "$FX/look.log"; }; ')


class TheLook(RescueCase):
    """The read-only look at the old drive's pool is undone by on_exit after a stop."""

    def test_ctrl_c_during_the_look_unmounts_and_exports(self):
        self.system_on_nda0()
        body = ('disk_exists() { tr " " "\\n" < "$FX/disks" | grep -qx -- "$1"; }; MOUNTD_PIDFILE="$FX/mountd.pid"; '
                'verify_bundle() { :; }; ' + LOOK % 'kill -INT 0; sleep 1; return 0' + 'cmd_rescue "{}" nda0'.format(self.bundle))
        # Ctrl-C reaches every process of the terminal's group, as kill -INT 0 does here.
        done = subprocess.run(["dash", "-c", '. "$1"; ' + body, "harness", self.library], capture_output=True, text=True,
                              input="nda0\nzroot\n", env=self.env(), timeout=60, start_new_session=True)
        self.assertEqual(done.returncode, 130, done.stdout + done.stderr)
        look = self.read("look.log").splitlines()
        self.assertEqual([line.split()[0] for line in look], ["IMPORT", "MOUNT", "UMOUNT", "EXPORT"], look)
        self.assertNotIn("zroot", self.read("pools"))
        self.assertNotIn("Type exactly", done.stdout)

    def test_a_pool_that_cannot_be_exported_again_stops_the_run(self):
        self.system_on_nda0()
        stand_in = LOOK.replace('"export zroot") echo "EXPORT" >> "$FX/look.log"; sed -i "/^zroot$/d" "$FX/pools"; return 0 ;;',
                                '"export zroot") echo "EXPORT" >> "$FX/look.log"; return 1 ;;') % 'return 0'
        done = self.rescue('"{}" nda0'.format(self.bundle), "nda0\nzroot\n", stand_in=stand_in, first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("cannot export pool zroot again after reading its version; nothing was changed", done.stderr)
        self.assertNotIn("REACHED", done.stdout)


class MountedByLabel(RescueCase):
    """A drive mounted by a label other than a GPT one is not offered; mounts that are not drives change nothing."""

    def setUp(self):
        super().setUp()
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480),
                   da7=(512, 64023257088), da8=(512, 32023257088))
        write(os.path.join(self.fx, "disks"), "da8 nda0 da7 da1 da0 cd0\n")

    def test_a_stick_mounted_by_its_msdosfs_label_is_left_out(self):
        self.fx_write("mounts", LIVE_MOUNTS + "/dev/msdosfs/KEYS on /media (msdosfs, local)\n")
        self.fx_write("glabel", LIVE_GLABEL + "msdosfs/KEYS  N/A  da8s1\n")
        done = self.rescue('"{}" da8'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da8 cannot take the bundle: '/dev/msdosfs/KEYS' is mounted on '/media'; unmount it first", done.stderr)
        self.assert_nothing_changed(done)

    def test_mounts_that_are_not_drives_leave_the_drives_offered(self):
        self.fx_write("mounts", LIVE_MOUNTS + "devfs on /dev (devfs)\n<above>:/tmp/.media/var on /var (unionfs, local)\n"
                      "nas:/export on /net (nfs)\nzroot/data on /data (zfs, local)\n/dev/md0 on /md (ufs, local)\n"
                      "/dev/fuse on /fuse (fusefs)\n")
        done = self.rescue('"{}"'.format(self.bundle), "9\n")
        offered = [line.split(")")[1].split()[0] for line in done.stderr.splitlines() if line.startswith("  ") and ") " in line]
        self.assertEqual(offered, ["da7", "da8", "nda0"])

    def test_a_device_that_cannot_be_traced_leaves_out_only_the_drive_it_is_on(self):
        # '/dev/iso9660/MYSTERY' is on da7, which the kernel counts as open.
        self.fx_write("mounts", LIVE_MOUNTS + "/dev/iso9660/MYSTERY on /cd (cd9660, local)\n")
        self.fx_write("mode.da7", "r1w0e1")
        done = self.rescue('"{}" da7'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da7 cannot take the bundle: the system holds it open (geom Mode r1w0e1)", done.stderr)
        self.assert_nothing_changed(done)
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertIn("REACHED partition_target nda0", done.stdout, done.stderr)

    def test_the_identity_file_s_drive_is_left_out(self):
        stand_in = ('path_disk() { case "$1" in */keys/*) echo da8 ;; *) echo da1 ;; esac; }; ')
        done = self.rescue('--identity /media/keys/id "{}" da8'.format(self.bundle), "zroot\n", stand_in=stand_in)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("ERROR: da8 cannot take the bundle: it holds the identity file", done.stderr)


class AlreadyImported(RescueCase):

    def test_a_zroot_already_imported_is_refused_before_any_question(self):
        self.fx_write("pools", "zroot\n")
        self.pool("zroot", "/dev/da7p4")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("a pool named zroot is already imported on this system, and rescue makes a new pool of that name; "
                      "nothing was changed", done.stderr)
        self.assertNotIn("Type exactly", done.stdout)
        self.assertNotIn("zpool export", self.read("zpool.log"))
        self.assert_nothing_changed(done)

    def test_restore_write_does_not_export_a_pool_it_did_not_make(self):
        self.fx_write("pools", "zroot\n")
        self.pool("zroot", "/dev/da7p4")
        done = self.harness('partition_target() { :; }; part_rawuuid() { echo uuid; }; COMPAT_FILE=""; ashift=12; '
                            'restore_write nda0 zroot efiboot0 gptboot0 swap0 zfs0')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("a pool named zroot is already imported on this system; nda0 was partitioned, but no pool was made on it",
                      done.stderr)
        self.assertNotIn("create", self.read("zpool.log"))
        self.assertNotIn("export", self.read("zpool.log"))


class Quiet(RescueCase):

    def test_store_copies_that_fail_end_in_a_warning(self):
        done = self.harness('sha256() { return 1; }; store_put_rescue "' + self.store + '" age || warn "outer"; echo AFTER')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("AFTER", done.stdout)
        self.assertIn("could not read the checksum of", done.stdout + done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.store, "age")))

    def test_the_status_line_waits_until_the_pool_grows(self):
        # allocated: the start, twice unchanged (age waiting), then growing; the sixth read stops it.
        body = ('sleep() { :; }; printf "1000\\n1000\\n1000\\n5000\\n9000\\n" > "$FX/alloc"; '
                'zpool() { n=$(cat "$FX/alloc.n" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$FX/alloc.n"; '
                '[ $n -le 5 ] || kill -TERM $$; sed -n "${n}p" "$FX/alloc"; }; '
                'receive_status zroot nda0')
        done = self.harness(body)
        lines = [line for line in (done.stdout + done.stderr).splitlines() if "zfs receive into" in line]
        self.assertEqual(len(lines), 2, done.stdout + done.stderr)
        self.assertIn("4.9 KiB written", lines[0])

    def test_the_pool_is_made_with_the_bundle_s_features_only(self):
        stand_in = ('partition_target() { echo "partition_target $*" >> "$FX/gpart.log"; }; '
                    'zpool() { case "$1" in create) for a; do case "$a" in compatibility=*) cp "${a#compatibility=}" "$FX/compat.seen" ;; esac; done ;; esac; '
                    'command zpool "$@"; }; '
                    'zfs() { case "$1" in receive) cat > /dev/null; return 1 ;; esac; command zfs "$@"; }; ')
        self.fx_write("ondisk.nda0", "")
        done = self.rescue('"{}" nda0'.format(self.bundle), "zroot\n", stand_in=stand_in)
        self.assertIn("zpool create -f -o ashift=12 -o compatibility=", self.read("zpool.log"))
        self.assertEqual(self.read("compat.seen"), "async_destroy\nlz4_compress\nzstd_compress\n", done.stdout + done.stderr)


class DataPool(RescueCase):

    def test_a_drive_with_another_pool_says_so_and_still_needs_both_answers(self):
        self.fx_write("nda0.show", STOCK_SHOW)
        self.fx_write("zdb.nda0p4", ZDB_OLD.replace("name: 'zroot'", "name: 'tank'"))
        done = self.rescue('"{}"'.format(self.bundle), "2\nzroot\nzroot\n", first_change="partition_target")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        menu = [line for line in done.stderr.splitlines() if line.startswith("  2) ")]
        self.assertTrue(menu and menu[0].endswith("holds a ZFS pool (tank)"), done.stderr)
        self.assertIn("nda0 HOLDS A ZFS POOL (tank), which is lost when the drive is erased:\n  drive:      20.0 GiB\n"
                      "  pool:       pool 'tank'\n", done.stdout)
        self.assertIn("aborted by user", done.stderr)
        self.assert_nothing_changed(done)


if __name__ == "__main__":
    unittest.main()

# End of File #
