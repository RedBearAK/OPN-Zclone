"""opn-zclone wipe-drive, clear-drive, and forget-clone --wipe and --clear.

The drives are files: fx/dev/DISK stands for /dev/DISK, filled with 0xA5
so that what was not written shows. The dd stand-in (Python) writes and
reads those files as FreeBSD's dd would a device: it stops at the end of
the drive with "end of device", says "N bytes transferred" on stderr, and
logs each write as "DEVICE START END" in fx/writes.log. fx/dd_mode makes
it fail: "error:BYTE" (an I/O error at that byte), "short:BYTE" (exit 0,
but stops there), "slow:N" (from the Nth write to a drive on, each write
first waits a little and marks fx/slow_started). The rest are the stand-ins of
test_zclone_bundle.py, with gpart, zdb, zpool labelclear, trim and umount
that keep what they did in fx.
Run: python3 -m unittest discover -s tests
"""

import os
import signal
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import STUBS, ZcloneCase, write

MIB = 1048576

DD = r'''#!PYTHON
import os, sys, time
fx = os.environ["FX"]
args = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)
def where(path):
    if path.startswith("/dev/") and path != "/dev/zero":
        return os.path.join(fx, "dev", path[5:]), True
    return path, False
bs = int(args.get("bs", "512")); count = int(args.get("count", "0"))
mode = open(os.path.join(fx, "dd_mode")).read().strip() if os.path.exists(os.path.join(fx, "dd_mode")) else "ok"
def done(n, err=None, rc=0):
    if err:
        sys.stderr.write("dd: %s: %s\n" % (args.get("of", args.get("if")), err))
    sys.stderr.write("%d+0 records in\n%d+0 records out\n%d bytes transferred in 0.001 secs (%d bytes/sec)\n" % (n // bs, n // bs, n, n))
    sys.exit(rc)
if args.get("if") == "/dev/zero":
    path, device = where(args["of"])
    start = int(args.get("seek", "0")) * bs
    want = count * bs
    end = start + want
    err, rc = None, 0
    if device:
        size = os.path.getsize(path)
        if end > size:
            end, err, rc = max(size, start), "end of device", 1
        kind, _, at = mode.partition(":")
        if kind in ("error", "short") and start <= int(at) < end:
            end = int(at)
            err, rc = ("Input/output error", 1) if kind == "error" else (None, 0)
        if kind == "slow" and sum(1 for _ in open(os.path.join(fx, "writes.log"))) + 1 >= int(at):
            open(os.path.join(fx, "slow_started"), "w").close()
            time.sleep(0.3)
        with open(os.path.join(fx, "writes.log"), "a") as log:
            log.write("%s %d %d\n" % (args["of"], start, end))
    with open(path, "r+b" if os.path.exists(path) else "wb") as handle:
        handle.seek(start)
        handle.write(b"\0" * (end - start))
    done(end - start, err, rc)
path, device = where(args["if"])
start = int(args.get("skip", "0")) * bs
with open(path, "rb") as handle:
    handle.seek(start)
    data = handle.read(count * bs)
with open(args["of"], "wb") as out:
    out.write(data)
done(len(data))
'''

GPART = r'''echo "gpart $*" >> "$FX/gpart.log"
last=""; for a; do last="$a"; done
case "$1" in
  show) if [ "$2" = -l ]; then [ -f "$FX/$3.labels" ] && cat "$FX/$3.labels"; exit 0; fi
    case "$2" in
      nda0) printf '=>  40  1000215136  nda0  GPT  (477G)\n  40  532480  1  efi  (260M)\n  532520  1024  2  freebsd-boot  (512K)\n' ;;
      *) [ -f "$FX/$2.table" ] || exit 1; cat "$FX/$2.table" ;;
    esac ;;
  list) [ -f "$FX/$2.list" ] && cat "$FX/$2.list" ;;
  destroy) [ -f "$FX/destroy_fails" ] && { echo "gpart: Device busy" >&2; exit 1; }
    rm -f "$FX/$last.table" "$FX/$last.labels" "$FX/$last.list" ;;
esac
exit 0'''

ZDB = r'''echo "zdb $*" >> "$FX/zdb.log"
last=""; for a; do last="$a"; done
case "$1" in
  -l|-lu) [ -f "$FX/zdb-l.${2#/dev/}" ] || exit 2; cat "$FX/zdb-l.${2#/dev/}" ;;
  -e) case "$*" in
        *" -C "*) [ -f "$FX/zdb-C" ] || exit 1; cat "$FX/zdb-C" ;;
        *" -m "*) [ -f "$FX/zdb-m" ] || exit 1; cat "$FX/zdb-m" ;;
      esac ;;
  *) exit 1 ;;
esac'''

ZPOOL = r'''if [ "$1" = labelclear ]; then
  echo "zpool $*" >> "$FX/zpool.log"
  [ -f "$FX/labelclear_fails" ] && { echo "failed to clear label" >&2; exit 1; }
  for a; do last="$a"; done; rm -f "$FX/zdb-l.${last#/dev/}"; exit 0
fi
''' + STUBS["zpool"]

TRIM = r'''echo "trim $*" >> "$FX/trim.log"
[ -f "$FX/trim_works" ] || { echo "trim: /dev/da1: Operation not supported" >&2; exit 1; }'''

UMOUNT = r'''echo "umount $*" >> "$FX/umount.log"
grep -v " on $1 " "$FX/mounts" > "$FX/mounts.new"; mv "$FX/mounts.new" "$FX/mounts"'''

# A clone drive of 12 MiB and 3 sectors: swap at 256 KiB to 768 KiB,
# partition 4 from 1 MiB, so the pool's data area starts at 5 MiB.
CLONE_TABLE = ("=>  40  24573  da1  GPT  (12M)\n  512  1024  3  freebsd-swap  (512K)\n"
               "  2048  22520  4  freebsd-zfs  (11M)\n")
CLONE_LABELS = ("=>  40  24573  da1  GPT  (12M)\n  512  1024  3  zclone-W-swap  (512K)\n"
                "  2048  22520  4  zclone-W  (11M)\n")
ZDB_LABEL = "    version: 5000\n    name: 'zclone-W'\n    state: 1\n    pool_guid: 8800112233\n"
ZDB_CONFIG = "zclone-W:\n    vdev_tree:\n        metaslab_array: 64\n        metaslab_shift: 20\n        ashift: 12\n"
# Metaslabs of 1 MiB: 0 never used, 1 and 3 in use (data area + 1 MiB and
# + 3 MiB: drive MiB 6 and 8), 2 never used.
ZDB_METASLABS = ("Metaslabs:\n\tvdev          0\t  metaslab shift   20   ms_unflushed_phys object 67\n"
                 "\tmetaslabs     4   offset                spacemap          free\n"
                 "\t---------------   -------------------   ---------------   ------------\n"
                 "\tmetaslab      0   offset            0   spacemap      0   free       1M\n"
                 "\tmetaslab      1   offset       100000   spacemap     69   free     900K\n"
                 "space map object 69:\n  smp_length = 0xf8\n  smp_alloc = 0x4000\n"
                 "\tmetaslab      2   offset       200000   spacemap      0   free       1M\n"
                 "\tmetaslab      3   offset       300000   spacemap     71   free     512K\n")
SIZE = 12 * MIB + 3 * 512


class WipeCase(ZcloneCase):
    """The running system (zroot on nda0) and da1, a drive of SIZE bytes filled with 0xA5."""

    def setUp(self):
        super().setUp()
        python = sys.executable
        stubs = {"dd": DD.replace("PYTHON", python), "gpart": "#!/bin/sh\n" + GPART, "zdb": "#!/bin/sh\n" + ZDB,
                 "zpool": "#!/bin/sh\n" + ZPOOL, "trim": "#!/bin/sh\n" + TRIM, "umount": "#!/bin/sh\n" + UMOUNT}
        for name, body in stubs.items():
            path = os.path.join(self.bin, name)
            write(path, body + "\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        os.makedirs(os.path.join(self.fx, "dev"))
        self.drive("da1", 512, SIZE)
        for name in ("writes.log", "gpart.log", "zpool.log", "trim.log", "umount.log"):
            write(os.path.join(self.fx, name), "")

    def drive(self, disk, sector, size):
        self.disks(nda0=(512, 512110190592), **{disk: (sector, size)})
        with open(os.path.join(self.fx, "dev", disk), "wb") as handle:
            handle.write(b"\xa5" * size)

    def clone_drive(self, metaslabs=True):
        for name, text in (("da1.table", CLONE_TABLE), ("da1.labels", CLONE_LABELS), ("zdb-l.da1p4", ZDB_LABEL)):
            write(os.path.join(self.fx, name), text)
        if metaslabs:
            write(os.path.join(self.fx, "zdb-C"), ZDB_CONFIG)
            write(os.path.join(self.fx, "zdb-m"), ZDB_METASLABS)

    def read_fx(self, name):
        with open(os.path.join(self.fx, name)) as handle:
            return handle.read()

    def read_state(self, name):
        with open(os.path.join(self.state, name)) as handle:
            return handle.read()

    def content(self, disk="da1"):
        with open(os.path.join(self.fx, "dev", disk), "rb") as handle:
            return handle.read()

    def writes(self):
        return [(int(s), int(e)) for _, s, e in (line.split() for line in self.read_fx("writes.log").splitlines())]

    BODY = ('disk_exists() { [ -f "$FX/dev/$1" ]; }; WIPE_STEP_MIB=2; WIPE_REPORT_SECONDS=0; WIPE_SAMPLES=5; ')

    def erase(self, mode, disk, answers, extra=""):
        return self.harness(self.BODY + extra + "cmd_erase {} {}".format(mode, disk), answers=answers)

    def assert_every_byte_once(self, writes, size):
        """The writes of one pass: no gap, no overlap, nothing past the end."""
        at = 0
        for start, end in sorted(writes):
            self.assertEqual(start, at, writes)
            at = end
        self.assertEqual(at, size)


class Order(WipeCase):
    def test_the_areas_in_use_go_first_and_every_byte_is_written_once(self):
        self.clone_drive()
        done = self.erase("wipe", "da1", "da1\nwipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.content(), b"\0" * SIZE)
        writes = self.writes()
        # The clear: first MiB, last MiB; then the wipe itself.
        self.assertEqual(writes[:2], [(0, MIB), (SIZE - MIB, SIZE)])
        wipe = writes[2:]
        self.assert_every_byte_once(wipe, SIZE)
        # Swap (MiB 0), metaslabs 1 and 3 (MiB 6 and 8) before anything else.
        self.assertEqual(wipe[:3], [(0, MIB), (6 * MIB, 7 * MIB), (8 * MIB, 9 * MIB)])
        # The rest in order, two MiB per dd, and the three sectors last.
        self.assertEqual(wipe[3:], [(MIB, 3 * MIB), (3 * MIB, 5 * MIB), (5 * MIB, 6 * MIB), (7 * MIB, 8 * MIB),
                                    (9 * MIB, 11 * MIB), (11 * MIB, 12 * MIB), (12 * MIB, SIZE)])
        self.assertIn("2 metaslab(s) of pool 'zclone-W' and the swap in use first, then the rest", done.stdout)
        self.assertIn("  wiping da1, the areas in use: ", done.stdout)
        self.assertIn("  wiping da1, the rest of the drive: ", done.stdout)
        self.assertIn("==> da1 is wiped: all 12.0 MiB written with zeros", done.stdout)
        self.assertIn("5 sample(s) of 1 MiB from the first MiB to the last, and the 3 sectors after them read back as zeros",
                      done.stdout)
        self.assertIn("USB sticks and SSDs keep spare areas that no overwrite reaches", done.stdout)
        self.assertLess(done.stdout.index("wiping da1, the areas in use"), done.stdout.index("wiping da1, the rest"))

    def test_the_labels_and_table_go_before_the_writing(self):
        self.clone_drive()
        done = self.erase("wipe", "da1", "da1\nwipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("zpool labelclear -f /dev/da1p4", self.read_fx("zpool.log"))
        self.assertIn("gpart destroy -F da1", self.read_fx("gpart.log"))
        self.assertFalse(os.path.exists(os.path.join(self.fx, "da1.table")))

    def test_an_unreadable_map_falls_back_to_the_plain_order(self):
        self.clone_drive(metaslabs=False)
        write(os.path.join(self.fx, "da1.table"), CLONE_TABLE.replace("freebsd-swap", "freebsd-ufs"))
        done = self.erase("wipe", "da1", "da1\nwipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("from first to last sector (the map of pool 'zclone-W' could not be read)", done.stdout)
        wipe = self.writes()[2:]
        self.assertEqual(wipe, sorted(wipe))
        self.assert_every_byte_once(wipe, SIZE)
        self.assertEqual(self.content(), b"\0" * SIZE)

    def test_a_map_past_the_end_of_the_drive_falls_back(self):
        self.clone_drive()
        write(os.path.join(self.fx, "zdb-m"), ZDB_METASLABS.replace("offset       300000", "offset      9900000"))
        done = self.erase("wipe", "da1", "da1\nwipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("(zdb's map of pool 'zclone-W' reaches past the end of the drive)", done.stdout)
        # Swap still goes first; the metaslabs are not used.
        self.assertEqual(self.writes()[2], (0, MIB))
        self.assertEqual(self.writes()[3], (MIB, 3 * MIB))

    def test_a_drive_of_4096_byte_sectors_and_an_odd_size(self):
        size = 7 * MIB + 2 * 4096
        self.drive("da1", 4096, size)
        done = self.erase("wipe", "da1", "wipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.content(), b"\0" * size)
        wipe = self.writes()[2:]
        self.assert_every_byte_once(wipe, size)
        self.assertEqual(wipe[-1], (7 * MIB, size))
        self.assertIn("from first to last sector (no areas in use were found)", done.stdout)

    def test_trim_is_sent_and_its_refusal_is_no_error(self):
        done = self.erase("wipe", "da1", "wipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read_fx("trim.log"), "trim -f -q /dev/da1\n")
        self.assertIn("The drive did not take TRIM (most USB sticks do not); the writing does not need it.", done.stdout)
        self.assertEqual(self.content(), b"\0" * SIZE)
        write(os.path.join(self.fx, "trim_works"), "")
        done = self.erase("wipe", "da1", "wipe da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("TRIM sent for all of da1", done.stdout)

    def test_a_store_has_its_files_overwritten_first(self):
        mnt = os.path.join(self.fx, "storemnt")
        bundle = os.path.join(mnt, "zclone-bundles", "fw-20261215T120000Z")
        os.makedirs(bundle)
        files = {"manifest": "host=fw\nsecret-ish=1\n" * 3, "stream.zfs": "S" * 70000, "esp.img": "E" * 1234}
        for name, text in files.items():
            write(os.path.join(bundle, name), text)
        write(os.path.join(mnt, "README.txt"), "store readme\n")
        write(os.path.join(self.fx, "da1.labels"), "=>  40  24573  da1  GPT  (12M)\n  40  24533  1  zclone-store  (12M)\n")
        write(os.path.join(self.fx, "da1.table"), "=>  40  24573  da1  GPT  (12M)\n  40  24533  1  freebsd-ufs  (12M)\n")
        write(os.path.join(self.fx, "glabel"), "gpt/zclone-store  N/A  da1p1\n")
        with open(os.path.join(self.fx, "mounts"), "a") as handle:
            handle.write("/dev/gpt/zclone-store on {} (ufs, local, noatime)\n".format(mnt))
        done = self.erase("wipe", "da1", "wipe da1\n", 'STORE_MNT="$FX/storemnt"; ')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for name, text in files.items():
            with open(os.path.join(bundle, name), "rb") as handle:
                self.assertEqual(handle.read(), b"\0" * len(text), name)
        self.assertIn("4 file(s) overwritten.", done.stdout)
        self.assertIn("the store's files were overwritten in place first; now the whole drive, from first to last sector",
                      done.stdout)
        self.assertEqual(self.read_fx("umount.log"), "umount {}\n".format(mnt))
        self.assertEqual(self.content(), b"\0" * SIZE)
        self.assertLess(done.stdout.index("Overwriting the store's files in place first."),
                        done.stdout.index("Writing zeros over all of da1"))


class Failures(WipeCase):
    def test_a_write_error_halfway_says_how_far_and_exits_1(self):
        write(os.path.join(self.fx, "dd_mode"), "error:{}".format(5 * MIB + 4096))
        done = self.erase("wipe", "da1", "wipe da1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 is only partly wiped: writing stopped after 5.0 MiB of 12.0 MiB (41%), in the rest of the drive, "
                      "with: dd: /dev/da1: Input/output error. Data may remain on the rest of it.", done.stderr)
        self.assertNotIn("is wiped", done.stdout)

    def test_a_success_exit_with_too_little_written_is_a_failure(self):
        write(os.path.join(self.fx, "dd_mode"), "short:{}".format(9 * MIB))
        done = self.erase("wipe", "da1", "wipe da1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 is only partly wiped: writing stopped after 9.0 MiB of 12.0 MiB", done.stderr)
        self.assertIn("with: dd wrote 1,048,576 of 2,097,152 bytes (exit 0)", done.stderr)
        self.assertNotIn("is wiped", done.stdout)

    def test_a_drive_that_keeps_its_old_data_fails_the_check(self):
        # dd says it wrote, but the drive keeps what it had.
        dd = os.path.join(self.bin, "dd")
        with open(dd) as handle:
            text = handle.read()
        write(dd, text.replace('handle.write(b"\\0" * (end - start))', 'handle.write(b"\\0" * (end - start)) if not device else None'))
        done = self.erase("wipe", "da1", "wipe da1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 does not hold the zeros written at byte 0: the drive did not keep what was written", done.stderr)

    def test_a_stop_says_what_was_written_and_how_to_start_again(self):
        self.clone_drive()
        # Writes 1 and 2 clear the ends, 3 to 5 are the areas in use: stop in the sixth.
        write(os.path.join(self.fx, "dd_mode"), "slow:6")
        proc = subprocess.Popen(["dash", "-c", '. "$1"; ' + self.BODY + "cmd_erase wipe da1", "harness", self.library],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=self.env(), start_new_session=True)
        proc.stdin.write("da1\nwipe da1\n")
        proc.stdin.flush()
        deadline = time.time() + 30
        while not os.path.exists(os.path.join(self.fx, "slow_started")) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(os.path.join(self.fx, "slow_started")))
        os.killpg(proc.pid, signal.SIGINT)
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130, out + err)
        self.assertIn("NOTE: da1 is only partly wiped (3.0 MiB of the drive written): ", out)
        self.assertIn("the areas in use were overwritten; the rest was not, and older copies may remain there. "
                      "'opn-zclone wipe-drive da1' starts again from the beginning.", out)
        self.assertNotIn("is wiped", out)


class Clear(WipeCase):
    def test_clear_takes_the_labels_table_and_ends_and_leaves_the_data(self):
        self.clone_drive()
        done = self.erase("clear", "da1", "da1\nclear da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read_fx("zpool.log"), "zpool labelclear -f /dev/da1p4\n")
        self.assertIn("gpart destroy -F da1", self.read_fx("gpart.log"))
        data = self.content()
        self.assertEqual(data[:MIB], b"\0" * MIB)
        self.assertEqual(data[SIZE - MIB:], b"\0" * MIB)
        self.assertEqual(data[MIB:SIZE - MIB], b"\xa5" * (SIZE - 2 * MIB))
        self.assertIn("Its data is still on it and can be recovered with the right tools; 'opn-zclone wipe-drive da1' "
                      "overwrites it.", done.stdout)
        self.assertIn("Its data stays on it and can be recovered", done.stdout)

    def test_a_failing_drive_is_cleared_as_far_as_it_can_be(self):
        self.clone_drive()
        write(os.path.join(self.fx, "labelclear_fails"), "")
        write(os.path.join(self.fx, "destroy_fails"), "")
        done = self.erase("clear", "da1", "da1\nclear da1\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 could not be cleared in full: the ZFS label on da1p4, the partition table failed (a failing drive?); "
                      "what could be was cleared", done.stderr)
        self.assertEqual(self.content()[:MIB], b"\0" * MIB)
        self.assertEqual(self.content()[SIZE - MIB:], b"\0" * MIB)


class Guards(WipeCase):
    def refused(self, done, text):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(text, done.stderr)
        self.assertEqual(self.read_fx("writes.log"), "")
        self.assertNotIn("destroy", self.read_fx("gpart.log"))
        if "swapped" not in text and "aborted" not in text:
            # Refused before any question is asked.
            self.assertNotIn("Type exactly", done.stdout)

    def test_the_running_systems_drive(self):
        write(os.path.join(self.fx, "dev", "nda0"), "")
        self.refused(self.erase("wipe", "nda0", "wipe nda0\n"), "nda0 cannot be erased: the running system's drive (pool zroot)")

    def test_a_member_of_an_imported_pool(self):
        write(os.path.join(self.fx, "pools"), "zroot\ntank\n")
        self.pool("tank", "/dev/da1p1")
        self.refused(self.erase("clear", "da1", "clear da1\n"), "da1 cannot be erased: it is a member of the imported pool tank ('zpool export tank' releases it)")

    def test_a_mounted_drive(self):
        with open(os.path.join(self.fx, "mounts"), "a") as handle:
            handle.write("/dev/da1p1 on /media/card (msdosfs, local)\n")
        self.refused(self.erase("wipe", "da1", "wipe da1\n"), "da1 cannot be erased: '/dev/da1p1' is mounted on '/media/card'; unmount it first")

    def test_a_clone_this_system_refreshes(self):
        self.clone_drive()
        write(os.path.join(self.fx, "da1.list"), "Geom name: da1\nProviders:\n4. Name: da1p4\n   rawuuid: uuid-w\n")
        write(os.path.join(self.state, "registry"), "zclone-W|uuid-w|8800112233|ident-da1|12584448|2026-12-15 12:00:00\n")
        self.refused(self.erase("wipe", "da1", "da1\nwipe da1\n"),
                     "da1 cannot be erased: it is clone zclone-W, which this system refreshes; "
                     "'opn-zclone forget-clone --wipe zclone-W' forgets it and wipes the drive (--clear clears it)")

    def test_a_drive_swapped_at_the_question(self):
        swap = ('confirm_erase() { printf "%s\\n" "=>  40  24573  da1  GPT  (12M)" > "$FX/da1.table"; '
                'printf "Geom name: da1\\nProviders:\\n1. Name: da1p1\\n   rawuuid: uuid-new\\n" > "$FX/da1.list"; }; ')
        self.refused(self.erase("wipe", "da1", "", swap), "da1 is no longer the drive that was checked")

    def test_the_wrong_answer_changes_nothing(self):
        self.refused(self.erase("wipe", "da1", "wipe da2\n"), "aborted by user")

    def test_wipe_store_takes_only_a_store(self):
        done = self.harness(self.BODY + "CMD_GIVEN=wipe-store; cmd_erase wipe da1", answers="wipe da1\n")
        self.refused(done, "da1 is not a bundle store (no zclone-store label on partition 1); "
                           "'opn-zclone wipe-drive da1' wipes any drive")


class InstallerImage(WipeCase):
    """Started from the installer image on da0, this script on the store da2 (mounted at /mnt)."""

    def setUp(self):
        super().setUp()
        self.disks(da0=(512, 8053063680), da1=(512, SIZE), da2=(512, 64023257088), da3=(512, SIZE))
        for disk in ("da0", "da2"):
            write(os.path.join(self.fx, "dev", disk), "")
        with open(os.path.join(self.fx, "dev", "da3"), "wb") as handle:
            handle.write(b"\xa5" * SIZE)
        write(os.path.join(self.fx, "mounts"), "/dev/ufs/OPNsense_Install on / (ufs, local, noatime, read-only)\n"
                                               "/dev/gpt/zclone-store on /mnt (ufs, local, read-only)\n")
        write(os.path.join(self.fx, "glabel"), "ufs/OPNsense_Install  N/A  da0s2a\ngpt/zclone-store  N/A  da2p1\n")
        write(os.path.join(self.fx, "pools"), "")
        os.remove(os.path.join(self.fx, "status.zroot"))
        df = os.path.join(self.bin, "df")
        write(df, "#!/bin/sh\nprintf 'Filesystem 1024-blocks Used Avail Capacity Mounted\\n/dev/gpt/zclone-store 1 1 1 1%% /mnt\\n'\n")
        os.chmod(df, 0o755)
        write(os.path.join(self.fx, "da3.labels"), "=>  40  24573  da3  GPT  (12M)\n  40  24533  1  zclone-store  (12M)\n")

    def erase_here(self, mode, disk, answers):
        return self.harness(self.BODY + 'MOUNTD_PIDFILE="$FX/mountd.pid"; ' + "cmd_erase {} {}".format(mode, disk),
                            answers=answers)

    def test_the_start_drive_the_scripts_drive_and_a_store_are_refused(self):
        for disk, why in (("da0", "the drive this system was started from"), ("da2", "it holds this script"),
                          ("da3", "a bundle store")):
            done = self.erase_here("clear", disk, "clear {}\n".format(disk))
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("{} cannot be erased: {}".format(disk, why), done.stderr)
        self.assertEqual(self.read_fx("writes.log"), "")

    def test_an_old_system_drive_is_cleared_and_the_hint_names_this_script(self):
        self.clone_drive()
        done = self.erase_here("clear", "da1", "da1\nclear da1\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("gpart destroy -F da1", self.read_fx("gpart.log"))
        self.assertIn("'sh harness wipe-drive da1' overwrites it", done.stdout)


class ForgetClone(WipeCase):
    def setUp(self):
        super().setUp()
        self.clone_drive()
        write(os.path.join(self.fx, "da1.list"), "Geom name: da1\nProviders:\n4. Name: da1p4\n   rawuuid: uuid-w\n")
        write(os.path.join(self.state, "registry"), "zclone-W|uuid-w|8800112233|ident-da1|12584448|2026-12-15 12:00:00\n")

    def forget(self, option):
        return self.harness(self.BODY + "detect_source; cmd_unregister {} zclone-W".format(option), answers="zclone-W\n")

    def test_clear_forgets_and_clears(self):
        done = self.forget("--clear")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read_fx("zpool.log"), "zpool labelclear -f /dev/da1p4\n")
        self.assertIn("gpart destroy -F da1", self.read_fx("gpart.log"))
        self.assertEqual(self.content()[MIB:SIZE - MIB], b"\xa5" * (SIZE - 2 * MIB))
        self.assertEqual(self.read_state("registry"), "")

    def test_wipe_forgets_and_overwrites_all_of_it(self):
        done = self.forget("--wipe")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ALL OF IT (12.0 MiB) WILL BE OVERWRITTEN with zeros", done.stdout)
        self.assertEqual(self.content(), b"\0" * SIZE)
        self.assertEqual(self.read_state("registry"), "")
        self.assertIn("==> da1 is wiped", done.stdout)

    def test_clear_and_wipe_together_are_refused(self):
        done = self.forget("--clear --wipe")
        self.assertEqual(done.returncode, 64)
        self.assertIn("--clear and --wipe exclude each other", done.stderr)


if __name__ == "__main__":
    unittest.main()

# End of File #
