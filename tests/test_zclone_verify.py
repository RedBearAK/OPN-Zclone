"""opn-zclone: the report that compares a clone with the snapshot it was made from.

Same method as test_zclone_bundle.py, whose harness this module uses: the
script runs in dash against stand-ins for the FreeBSD tools. Here they
hold one source (zroot on nda0) and one clone (zclone-A on da4):

- fx/snaps.POOL: "NAME<TAB>GUID" per snapshot, as zfs list -t snapshot -r
  prints them; fx/props.POOL: "NAME<TAB>PROPERTY<TAB>VALUE" for
  mountpoint and canmount, the clone's under the altroot as zfs get
  shows them for a pool imported with -R;
- fx/srcsnap: the source snapshot of the dataset the system starts from;
  the stand-in mount -t zfs copies it into the folder it is mounted on
  and notes fx/src_mounted, which umount removes (or fails while
  fx/umount_fails exists); fx/altroot: the clone's live dataset;
- fx/dev/DEVICE: the bytes of a partition or disk (dd, sha256, diskinfo);
- fx/scrub_mode: what zpool status says of the scrub (done, errors, or
  hang: always in progress, which never ends without a signal).

stat -f '%Sp %u %g %z %m %N' is answered by GNU stat -c '%A %u %g %s %Y %n',
the same fields. /boot/pmbr and /boot/gptzfsboot are read from fx/boot.
Run: python3 -m unittest discover -s tests
"""

import hashlib
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import ZcloneCase, write

SNAP = "zclone-A-20261212101500"
DATASETS = ["", "/ROOT", "/ROOT/default", "/tmp", "/var", "/var/log", "/usr/home dir"]
FSTAB = "# Device\tMountpoint\tFStype\tOptions\tDump\tPass#\n/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0\tnone\tswap\tsw\t0\t0\n"
CLONE_FSTAB = ("# Device\tMountpoint\tFStype\tOptions\tDump\tPass#\n/dev/gpt/zclone-A-efi\t/boot/efi\tmsdosfs\trw\t2\t2\n"
               "/dev/gpt/zclone-A-swap\tnone\tswap\tsw\t0\t0\n")
CORE = '{\n    "CORE_ABI": "26.7",\n    "product_name": "OPNsense",\n    "product_version": "26.7.10_2",\n    "product_website": "x"\n}\n'

ZPOOL = r'''echo "zpool $*" >> "$FX/zpool.log"
last=""; before=""; for a; do before="$last"; last="$a"; done
case "$1" in
  status) shift; [ "$1" = -P ] && shift
    if [ "$1" = zroot ]; then cat "$FX/status.zroot"; exit 0; fi
    grep -qx "$1" "$FX/pools" || { echo "cannot open '$1': no such pool" >&2; exit 1; }
    printf '  pool: %s\n state: ONLINE\n' "$1"
    case "$(cat "$FX/scrub_mode")" in
      hang) : > "$FX/scrub_running"; printf '  scan: scrub in progress since Sat Dec 12 10:17:01 2026\n\t1.10G / 4.20G scanned, 1.00G / 4.20G issued\n\t0B repaired, 23.81%% done, 00:01:00 to go\n' ;;
      errors) printf '  scan: scrub repaired 0B in 00:00:41 with 2 errors on Sat Dec 12 10:17:42 2026\n' ;;
      *) printf '  scan: scrub repaired 0B in 00:00:41 with 0 errors on Sat Dec 12 10:17:42 2026\n' ;;
    esac
    printf 'config:\n\n\tNAME        STATE     READ WRITE CKSUM\n\t%s    ONLINE       0     0     0\n' "$1"
    if [ "$(cat "$FX/scrub_mode")" = errors ]; then printf '\t  da4p4     ONLINE       0     0     2\n\nerrors: 2 data errors, use -v for a list\n'
    else printf '\t  da4p4     ONLINE       0     0     0\n\nerrors: No known data errors\n'; fi ;;
  list)
    case "$*" in
      "list -H -o name") cat "$FX/pools" ;;
      "list -H -o name "*) grep -qx "$last" "$FX/pools" || exit 1; echo "$last" ;;
      *allocated*) echo 5368709120 ;;
      *altroot*) echo /mnt/zclone ;;
    esac ;;
  get)
    case "$*" in
      *bootfs*) cat "$FX/bootfs.$last" ;;
      *ashift*) echo 12 ;;
      *guid*) echo 4071825513 ;;
    esac ;;
  scrub) [ "$2" = -s ] && { : > "$FX/scrub_stopped"; exit 0; } ;;
  import) echo "$last" >> "$FX/pools" ;;
  export)
    grep -vx "$2" "$FX/pools" > "$FX/pools.new"; mv "$FX/pools.new" "$FX/pools"
    rm -f "$FX/clone_mounted" ;;
esac
exit 0'''

ZFS = r'''echo "zfs $*" >> "$FX/zfs.log"
last=""; for a; do last="$a"; done
case "$1" in
  list) case "$*" in
      *"-o name "*@*) grep -q "^$last	" "$FX/snaps.${last%%[/@]*}" || exit 1 ;;
      *"-o name "*) cut -f1 "$FX/snaps.$last" ;;
      *) cat "$FX/snaps.$last" ;;
    esac ;;
  get)
    case "$*" in
      *mountpoint,canmount*) cat "$FX/props.$last" ;;
      *used*) echo 4509715660 ;;
      *guid*) awk -F'\t' -v n="$last" '$1 == n { print $2 }' "$FX/snaps.${last%%[/@]*}" ;;
    esac ;;
  mount) [ -f "$FX/no_mount" ] && exit 1; : > "$FX/clone_mounted" ;;
  unmount) rm -f "$FX/clone_mounted" ;;
  send) printf 'full\tx\t1000\nsize\t1000\n' >&2; printf '01:02:03\t4096\tzclone-A@x\n' >&2
    [ "$(cat "$FX/send_mode")" = fail ] && { echo "cannot send: Input/output error" >&2; exit 1; } ;;
esac
exit 0'''

VERIFY_STUBS = {
    "zpool": ZPOOL,
    "zfs": ZFS,
    "stat": r'''[ "$1" = -f ] || exit 2
shift 2
if [ -f "$FX/slow_stat" ]; then : > "$FX/listing_started"; sleep 30; fi
exec "$REALSTAT" -c '%A %u %g %s %Y %n' "$@"''',
    "mount": r'''if [ "$1" = -t ]; then
  echo "mount $*" >> "$FX/mount.log"
  for a; do dir="$a"; done
  [ -f "$FX/no_src_mount" ] && { echo "mount: $dir: No such file or directory" >&2; exit 1; }
  "$REALCP" -a "$FX/srcsnap/." "$dir/" && : > "$FX/src_mounted"
  exit $?
fi
cat "$FX/mounts"''',
    "umount": r'''echo "umount $*" >> "$FX/mount.log"
[ -f "$FX/umount_fails" ] && { echo "umount: unmount of $1 failed: Device busy" >&2; exit 1; }
rm -f "$FX/src_mounted"''',
    "sha256": r'''[ "$1" = -q ] && shift
if [ $# -eq 0 ]; then sha256sum | cut -d' ' -f1; exit 0; fi
f="$1"; case "$f" in /dev/*) f="$FX$f" ;; esac
[ -f "$f" ] || { echo "sha256: $1: No such file or directory" >&2; exit 1; }
sha256sum "$f" | cut -d' ' -f1''',
    "dd": r'''echo "dd $*" >> "$FX/dd.log"
for a; do case "$a" in if=*) in="${a#if=}" ;; of=*) out="${a#of=}" ;; bs=*) bs="${a#bs=}" ;; count=*) count="${a#count=}" ;; esac; done
case "$in" in /dev/*) in="$FX$in" ;; esac
if [ -n "${out:-}" ]; then case "$out" in /dev/*) out="$FX$out" ;; esac; cat "$in" > "$out"; exit 0; fi
[ -f "$in" ] || { echo "dd: $in: No such file or directory" >&2; exit 1; }
[ -n "${count:-}" ] || exec cat "$in"
head -c $((bs * count)) "$in"''',
    "diskinfo": r'''case "$1" in
  -v) printf '%s\n\t%s\t# Disk descr.\n' "$2" stand-in ;;
  -s) echo "ident-$2" ;;
  /dev/*) printf '%s\t512\t1000000\t1\t0\t0\n' "$1" ;;
  *) printf '%s\t%s\t%s\t1\t0\t0\n' "$1" "$(cat "$FX/$1.sector")" "$(cat "$FX/$1.bytes")" ;;
esac''',
}

EXTRA_TOOLS = ("find", "cmp", "mktemp", "sha256sum", "env")


class VerifyCase(ZcloneCase):
    """zroot on nda0 and the registered clone zclone-A on da4, both holding SNAP."""

    def setUp(self):
        super().setUp()
        self.tmpdir = os.path.join(self.tmp, "tmpdir")
        os.makedirs(self.tmpdir)
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088))
        for tool in EXTRA_TOOLS:
            if not os.path.exists(os.path.join(self.bin, tool)):
                os.symlink(shutil.which(tool), os.path.join(self.bin, tool))
        for name, body in VERIFY_STUBS.items():
            path = os.path.join(self.bin, name)
            if os.path.exists(path):
                os.remove(path)
            write(path, "#!/bin/sh\n" + body + "\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        # The script reads the boot code it writes from /boot; here from fx/boot.
        for path in (self.script, self.library):
            with open(path) as handle:
                text = handle.read()
            text = text.replace("/boot/gptzfsboot", self.fx + "/boot/gptzfsboot").replace("/boot/pmbr", self.fx + "/boot/pmbr")
            write(path, text)
        write(os.path.join(self.fx, "boot", "pmbr"), "P" * 446 + "table and signature, not written by bootcode")
        write(os.path.join(self.fx, "boot", "gptzfsboot"), "gptzfsboot stand-in " * 40)
        self.source_root = os.path.join(self.fx, "srcsnap")
        self.clone_root = os.path.join(self.fx, "altroot")
        self.make_tree(self.source_root, source=True)
        self.make_tree(self.clone_root, source=False)
        os.makedirs(os.path.join(self.fx, "dev"))
        self.device("nda0p1", b"EFI system partition, loader.efi v3\n" * 50)
        self.device("da4p1", b"EFI system partition, loader.efi v3\n" * 50)
        self.device("da4p2", (b"gptzfsboot stand-in " * 40) + b"\0" * 300)
        self.device("da4", (b"P" * 446) + b"partition table of da4" + b"\0" * 44)
        write(os.path.join(self.fx, "glabel"), "gpt/efiboot0  N/A  nda0p1\ngpt/swap0  N/A  nda0p3\n"
              "gpt/zclone-A-efi  N/A  da4p1\ngpt/zclone-A-swap  N/A  da4p3\n")
        self.snapshots()
        write(os.path.join(self.fx, "bootfs.zroot"), "zroot/ROOT/default\n")
        write(os.path.join(self.fx, "bootfs.zclone-A"), "zclone-A/ROOT/default\n")
        for name, value in (("scrub_mode", "done"), ("send_mode", "ok"), ("zpool.log", ""), ("zfs.log", ""), ("dd.log", "")):
            write(os.path.join(self.fx, name), value + "\n" if value else "")
        self.be_opnsense()

    def env(self):
        env = super().env()
        env["REALSTAT"] = shutil.which("stat")
        env["TMPDIR"] = self.tmpdir
        return env

    def be_opnsense(self):
        path = os.path.join(self.fx, "opnsense-version")
        write(path, "#!/bin/sh\necho 'OPNsense 26.7.10_2'\n")
        os.chmod(path, 0o755)

    def device(self, name, data):
        with open(os.path.join(self.fx, "dev", name), "wb") as handle:
            handle.write(data)

    def make_tree(self, root, source):
        """The dataset the system starts from; the clone's as fixup_clone_root leaves it."""
        files = {
            "etc/rc.conf": "hostname=fw\n",
            "etc/fstab": FSTAB if source else CLONE_FSTAB,
            "conf/config.xml": "<opnsense><system><hostname>fw</hostname></system></opnsense>\n",
            "usr/local/opnsense/version/core": CORE,
            "bin/freebsd-version": 'USERLAND_VERSION="15.1-RELEASE-p1"\n',
            "boot/loader.conf": 'vfs.root.mountfrom="zfs:{}/ROOT/default"\n'.format("zroot" if source else "zclone-A"),
            "usr/share/doc/release notes  2026.txt": "two spaces in the name\n",
            "root/.cshrc": "set prompt\n",
            "var/db/pkg/local.sqlite": "x" * 3000,
        }
        if source:
            files["etc/zfs/zpool.cache"] = "cache\n"
            files["boot/zfs/zpool.cache"] = "cache\n"
        for rel, text in files.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write(path, text)
        for rel in ("etc/zfs", "boot/zfs", "tmp", "var/log"):
            os.makedirs(os.path.join(root, rel), exist_ok=True)
        os.symlink("../usr/local/bin/python3.13", os.path.join(root, "bin", "python3"))
        # Same mtimes on both sides, as a receive leaves them; directories
        # fixup_clone_root touches get the time of the fix-up on the clone.
        stamp = 1796380871
        for folder, dirs, names in os.walk(root):
            for name in names + dirs:
                os.utime(os.path.join(folder, name), (stamp, stamp), follow_symlinks=False)
            stamp += 17
        os.utime(root, (1796380000, 1796380000))
        if not source:
            for rel in ("etc", "etc/zfs", "boot/zfs", "boot", "etc/fstab", "boot/loader.conf"):
                os.utime(os.path.join(root, rel), (1796390000, 1796390000))

    def snapshots(self, clone_guids=None):
        guids = [str(5100000000000000000 + 7919 * i) for i in range(len(DATASETS))]
        clone_guids = clone_guids or guids
        for pool, gs in (("zroot", guids), ("zclone-A", clone_guids)):
            lines = []
            for ds, guid in zip(DATASETS, gs):
                lines.append("{}{}@zclone-A-20261201031500\t{}\n".format(pool, ds, int(guid) - 3))
                lines.append("{}{}@{}\t{}\n".format(pool, ds, SNAP, guid))
            lines.insert(3, "{}/ROOT/default@2026-11-30-upgrade\t777\n".format(pool))
            write(os.path.join(self.fx, "snaps." + pool), "".join(lines))
            alt = "" if pool == "zroot" else self.clone_root
            props = []
            for ds in DATASETS:
                mp = {"": "/zroot", "/ROOT": "none", "/ROOT/default": "/"}.get(ds, ds)
                if alt and mp.startswith("/"):
                    mp = alt + (mp if mp != "/" else "")
                props.append("{}{}\tmountpoint\t{}\n".format(pool, ds, mp))
                props.append("{}{}\tcanmount\t{}\n".format(pool, ds, "noauto" if ds == "/ROOT/default" else "on"))
            write(os.path.join(self.fx, "props." + pool), "".join(props))

    def verify(self, how="copied", tty=False, extra=""):
        body = ('detect_source; ALTROOT="$FX/altroot"; echo zclone-A >> "$FX/pools"; ' + extra +
                'verify_copy da4 zclone-A 4071825513 {} {}; echo "VERIFY_OK=$VERIFY_OK"; printf "%s\\n" "$VF_REPORT"'.format(SNAP, how))
        if not tty:
            return self.harness(body)
        import pty
        leader, follower = pty.openpty()
        try:
            env = self.env()
            env.update({"NO_COLOR": ""} if "NO_COLOR" not in extra else {})
            return subprocess.run(["dash", "-c", '. "$1"; ' + body, "harness", self.library], capture_output=False,
                                  stdout=follower, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env, timeout=60), leader
        finally:
            os.close(follower)

    def report(self, done):
        self.assertIn("VERIFY_OK=", done.stdout, done.stdout + done.stderr)
        return done.stdout.split("VERIFY_OK=", 1)[1].split("\n", 1)[1]

    def assert_one_differs(self, row):
        done = self.verify()
        text = self.report(done)
        self.assertIn("VERIFY_OK=0", done.stdout)
        lines = text.splitlines()
        marked = [line for line in lines if "=/=" in line]
        self.assertEqual(len(marked), 1, text)
        self.assertTrue(marked[0].startswith("  " + row), text)
        self.assertIn("  DIFFERENT  1 of 7 differs: {}. Do not rely on this clone.".format(row), text)
        for line in lines:
            self.assertLessEqual(len(line), 80, line)
        return text


class Report(VerifyCase):
    def test_all_equal_is_a_match_in_eleven_lines_of_at_most_80_columns(self):
        done = self.verify()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("VERIFY_OK=1", done.stdout)
        text = self.report(done)
        lines = text.rstrip("\n").splitlines()
        self.assertEqual(len(lines), 11, text)
        self.assertEqual(lines[0], " " * 15 + "SOURCE" + " " * 25 + "CLONE")
        self.assertEqual(lines[1], " " * 15 + "zroot, 12 Dec 10:15" + " " * 12 + "zclone-A on da4")
        self.assertEqual(lines[2], "  Datasets     7                       ====   7")
        self.assertRegex(lines[3], r"^  Files        [0-9]+ \([0-9.]+ KiB\) +====   [0-9]+ \([0-9.]+ KiB\)$")
        self.assertEqual(lines[4], "  Version      OPNsense 26.7.10_2      ====   OPNsense 26.7.10_2")
        self.assertRegex(lines[5], r"^  Settings     config.xml [0-9a-f]{8}     ====   config.xml [0-9a-f]{8}$")
        self.assertRegex(lines[6], r"^  EFI boot     [0-9a-f]{8}, BIOS [0-9a-f]{4}     ====   [0-9a-f]{8}, BIOS [0-9a-f]{4}$")
        self.assertEqual(lines[7], "  Starts from  ROOT/default            ====   ROOT/default")
        self.assertEqual(lines[8], "  Uses         its own EFI and swap    ====   its own EFI and swap")
        self.assertEqual(lines[9], "")
        self.assertEqual(lines[10], "  MATCH  7 of 7 the same. Whole clone read back from the drive, 0 errors.")
        self.assertNotIn("bootable", text.lower())
        self.assertNotIn("\033", text)
        for line in lines:
            self.assertLessEqual(len(line), 80, line)
        # Scrubbed while writable, then read from a read-only import.
        log = self.read("zpool.log")
        self.assertLess(log.index("zpool scrub zclone-A"), log.index("zpool export zclone-A"))
        self.assertIn("zpool import -o readonly=on -N -R", log)
        self.assertEqual(self.read("pools"), "zroot\n")

    def read(self, name):
        with open(os.path.join(self.fx, name)) as handle:
            return handle.read()

    def test_a_snapshot_guid_differs(self):
        guids = [str(5100000000000000000 + 7919 * i) for i in range(len(DATASETS))]
        guids[4] = "5100000000000031677"
        self.snapshots(clone_guids=guids)
        self.assert_one_differs("Datasets")

    def test_a_mountpoint_differs(self):
        path = os.path.join(self.fx, "props.zclone-A")
        write(path, self.read("props.zclone-A").replace("/var/log\n", "/var/logs\n"))
        self.assert_one_differs("Datasets")

    def test_a_file_differs_and_is_named(self):
        path = os.path.join(self.clone_root, "usr", "share", "doc", "release notes  2026.txt")
        stamp = os.stat(path).st_mtime
        write(path, "two spaces in the name, and changed\n")
        os.utime(path, (stamp, stamp))
        text = self.assert_one_differs("Files")
        self.assertIn("  Files that differ:\n    usr/share/doc/release notes  2026.txt  size differ\n", text)

    def test_a_file_only_on_the_source(self):
        os.remove(os.path.join(self.clone_root, "root", ".cshrc"))
        text = self.assert_one_differs("Files")
        self.assertIn("    root/.cshrc  only on the source\n", text)

    def test_more_than_five_differing_files_are_counted_and_five_named(self):
        for number in (3, 11, 7, 29, 13, 2, 101):
            write(os.path.join(self.clone_root, "tmp", "extra-{}".format(number)), "n" * number)
        text = self.assert_one_differs("Files")
        # The seven files, and the folder that holds them (its size and mtime).
        self.assertIn("  Files that differ: 8, the first 5:\n    tmp  size, mtime differ\n", text)
        self.assertEqual(text.count("only on the clone"), 4)

    def test_what_the_fixup_changes_is_left_out(self):
        """fstab, zpool.cache and the rewritten loader.conf differ on purpose; the report is still a match."""
        done = self.verify()
        self.assertIn("VERIFY_OK=1", done.stdout, done.stdout)

    def test_the_version_differs(self):
        core = os.path.join(self.clone_root, "usr", "local", "opnsense", "version", "core")
        write(core, CORE.replace("26.7.10_2", "26.7.9"))
        os.utime(core, (1796380871, 1796380871))
        # The file itself differs too; Files is expected beside Version.
        text = self.report(self.verify())
        self.assertIn("  Version      OPNsense 26.7.10_2      =/=    OPNsense 26.7.9", text)
        self.assertIn("2 of 7 differ: Files, Version.", text)

    def test_the_settings_differ(self):
        path = os.path.join(self.clone_root, "conf", "config.xml")
        write(path, "<opnsense><system><hostname>fw2</hostname></system></opnsense>\n")
        text = self.report(self.verify())
        self.assertIn("2 of 7 differ: Files, Settings.", text)

    def test_the_settings_row_is_left_out_off_opnsense(self):
        os.remove(os.path.join(self.fx, "opnsense-version"))
        text = self.report(self.verify())
        self.assertNotIn("Settings", text)
        self.assertIn("  MATCH  6 of 6 the same.", text)

    def test_the_esp_on_the_clone_differs(self):
        self.device("da4p1", b"EFI system partition, loader.efi v2\n" * 50)
        self.assert_one_differs("EFI boot")

    def test_the_legacy_boot_code_on_the_clone_differs(self):
        self.device("da4p2", (b"gptzfsboot stand-in " * 39) + b"gptzfsboot old one!!" + b"\0" * 300)
        self.assert_one_differs("EFI boot")

    def test_the_pmbr_on_the_clone_differs(self):
        self.device("da4", (b"P" * 445) + b"Q" + b"partition table of da4" + b"\0" * 44)
        self.assert_one_differs("EFI boot")

    def test_the_clone_starts_from_another_boot_environment(self):
        write(os.path.join(self.fx, "bootfs.zclone-A"), "zclone-A/ROOT/2026-11-30-upgrade\n")
        self.assert_one_differs("Starts from")

    def test_the_clone_fstab_names_the_source_drive(self):
        path = os.path.join(self.clone_root, "etc", "fstab")
        write(path, CLONE_FSTAB.replace("gpt/zclone-A-efi", "gpt/efiboot0"))
        os.utime(path, (1796390000, 1796390000))
        text = self.assert_one_differs("Uses")
        self.assertIn("=/=    EFI nda0", text)

    def test_the_clone_loader_names_the_source_pool(self):
        path = os.path.join(self.clone_root, "boot", "loader.conf")
        write(path, 'vfs.root.mountfrom="zfs:zroot/ROOT/default"\n')
        os.utime(path, (1796390000, 1796390000))
        text = self.assert_one_differs("Uses")
        self.assertIn("loader names zroot", text)

    def test_a_scrub_with_errors_fails_the_verdict(self):
        write(os.path.join(self.fx, "scrub_mode"), "errors\n")
        done = self.verify()
        text = self.report(done)
        self.assertIn("VERIFY_OK=0", done.stdout)
        self.assertNotIn("=/=", text)
        flat = " ".join(text.split())
        self.assertIn("FAILED 7 of 7 the same, but reading the clone back: the scrub found errors; 2 checksum errors. "
                      "Replace the drive, or clear it and make the clone again: forget-clone --clear, then create-clone. "
                      "Do not rely on this clone.", flat)
        for line in text.splitlines():
            self.assertLessEqual(len(line), 80, line)

    def test_damage_the_scrub_repaired_is_no_match(self):
        status = os.path.join(self.bin, "zpool")
        with open(status) as handle:
            body = handle.read()
        self.assertIn("scrub repaired 0B", body)
        write(status, body.replace("scrub repaired 0B", "scrub repaired 12K"))
        done = self.verify()
        flat = " ".join(self.report(done).split())
        self.assertIn("VERIFY_OK=0", done.stdout)
        self.assertIn("the scrub found errors. Replace the drive, or clear it", flat)

    def test_error_counts_that_an_export_clears_are_read_before_it(self):
        # As on a real pool: the counts are there after the scrub and gone after the next import.
        done = self.verify(extra='pool_error_text() { [ -e "$FX/exported" ] || echo "3 read errors"; }; '
                                 'export_clone() { : > "$FX/exported"; zpool export "$1"; }; ')
        flat = " ".join(self.report(done).split())
        self.assertIn("VERIFY_OK=0", done.stdout)
        self.assertIn("FAILED 7 of 7 the same, but reading the clone back: 3 read errors. Replace the drive", flat)

    def test_errors_after_make_primary_name_make_primary(self):
        write(os.path.join(self.fx, "scrub_mode"), "errors\n")
        # create-primary's pool is the stock one; here the fixtures' zclone-A stands for it.
        body = ('detect_source; ALTROOT="$FX/altroot"; STOCK_POOL=zclone-A; echo zclone-A >> "$FX/pools"; '
                'verify_copy da4 zclone-A 4071825513 {} copied; printf "%s\\n" "$VF_REPORT"'.format(SNAP))
        flat = " ".join(self.harness(body).stdout.split())
        self.assertIn("Replace the drive, or run create-primary again. Do not rely on this clone.", flat)
        self.assertNotIn("forget-clone", flat)

    def test_a_scrub_that_did_not_finish_names_no_way_out(self):
        status = os.path.join(self.bin, "zpool")
        with open(status) as handle:
            body = handle.read()
        write(status, body.replace("  scrub) [", "  scrub) [ \"$2\" != -s ] && [ -f \"$FX/scrub_refused\" ] && exit 1; ["))
        write(os.path.join(self.fx, "scrub_refused"), "")
        flat = " ".join(self.report(self.verify()).split())
        self.assertIn("FAILED 7 of 7 the same, but reading the clone back: the scrub of zclone-A could not be started.", flat)
        self.assertNotIn("Replace the drive", flat)

    def test_a_read_back_that_fails_in_verify_clone_fails_the_verdict(self):
        write(os.path.join(self.fx, "send_mode"), "fail\n")
        text = self.report(self.verify(how="check"))
        self.assertIn("  FAILED  7 of 7 the same, but reading the clone back: zfs send stopped (see", text)

    def test_long_names_stay_within_80_columns_and_still_differ(self):
        # The two differ only in the middle, which the shown text leaves out.
        long_be = "ROOT/2026-12-12-before-the-upgrade-{}-to-26.7.10-with-the-plugins"
        write(os.path.join(self.fx, "bootfs.zroot"), "zroot/" + long_be.format("a") + "\n")
        write(os.path.join(self.fx, "mounts"), "zroot/{} on / (zfs, local, noatime, nfsv4acls)\n".format(long_be.format("a")))
        write(os.path.join(self.fx, "bootfs.zclone-A"), "zclone-A/" + long_be.format("b") + "\n")
        done = self.verify()
        text = self.report(done)
        for line in text.splitlines():
            self.assertLessEqual(len(line), 80, line)
        self.assertIn("1 of 7 differs: Starts from.", text)
        row = [line for line in text.splitlines() if line.startswith("  Starts from")][0]
        self.assertIn("~", row)
        self.assertIn("=/=", row)


class SourceMount(VerifyCase):
    """The source snapshot is mounted read-only for reading, and always unmounted before its folder goes."""

    def leftovers(self):
        return [name for name in os.listdir(self.tmpdir) if name.startswith("opn-zclone-verify.")]

    def mount_log(self):
        with open(os.path.join(self.fx, "mount.log")) as handle:
            return handle.read()

    def test_a_boot_environment_not_started_is_read_from_its_snapshot(self):
        write(os.path.join(self.fx, "bootfs.zroot"), "zroot/ROOT/26.7.10-not-started\n")
        write(os.path.join(self.fx, "bootfs.zclone-A"), "zclone-A/ROOT/26.7.10-not-started\n")
        done = self.verify()
        self.assertIn("VERIFY_OK=1", done.stdout, done.stdout + done.stderr)
        log = self.mount_log()
        self.assertIn("mount -t zfs -o ro zroot/ROOT/26.7.10-not-started@" + SNAP + " ", log)
        self.assertLess(log.index("mount -t zfs"), log.index("umount "))
        self.assertFalse(os.path.exists(os.path.join(self.fx, "src_mounted")))
        self.assertEqual(self.leftovers(), [])

    def test_a_snapshot_that_cannot_be_mounted_is_unreadable_not_a_match(self):
        write(os.path.join(self.fx, "no_src_mount"), "")
        text = self.report(self.verify())
        self.assertIn("  Files        could not be read       =/=", text)
        self.assertNotIn("MATCH", text)
        self.assertEqual(self.leftovers(), [])

    def interrupted(self, umount_fails=False):
        write(os.path.join(self.fx, "slow_stat"), "")
        if umount_fails:
            write(os.path.join(self.fx, "umount_fails"), "")
        body = ('detect_source; ALTROOT="$FX/altroot"; echo zclone-A >> "$FX/pools"; '
                'verify_copy da4 zclone-A 4071825513 {} copied'.format(SNAP))
        out_path = os.path.join(self.tmp, "out")
        with open(out_path, "w") as out:
            proc = subprocess.Popen(["dash", "-c", '. "$1"; ' + body, "harness", self.library], stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT, env=self.env(), start_new_session=True)
            try:
                deadline = time.monotonic() + 30
                while not os.path.exists(os.path.join(self.fx, "listing_started")) and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertTrue(os.path.exists(os.path.join(self.fx, "src_mounted")))
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(timeout=30)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        with open(out_path) as handle:
            output = handle.read()
        self.assertEqual(proc.returncode, 130, output)
        self.assertIn("INTERRUPTED (INT, exit 130) during: verify: compare zclone-A", output)
        return output

    def test_interrupted_during_the_listing_unmounts_then_removes_the_folder(self):
        self.interrupted()
        self.assertIn("umount ", self.mount_log())
        self.assertFalse(os.path.exists(os.path.join(self.fx, "src_mounted")))
        self.assertEqual(self.leftovers(), [])

    def test_a_mount_that_will_not_go_keeps_its_folder_and_says_so(self):
        output = self.interrupted(umount_fails=True)
        left = self.leftovers()
        self.assertEqual(len(left), 1)
        self.assertTrue(os.path.isdir(os.path.join(self.tmpdir, left[0], "source", "etc")))
        notes = [line for line in output.splitlines() if line.startswith("NOTE: '")]
        self.assertEqual(len(notes), 1, output)
        self.assertIn("is still mounted and was left in place; remove it with: umount '", notes[0])


class LongLabel(VerifyCase):
    def test_a_sixteen_character_label_on_both_sides(self):
        body = ('detect_source; POOL=zclone-ABCDEFGHIJKLMNOP; ALTROOT="$FX/altroot"; '
                'msg "$(VF_DIR="$FX"; VF_PROBLEM=""; VF_DIFFERS=""; print_report "$(fit_text "$POOL" 16), 12 Dec 10:15" '
                '"zclone-QRSTUVWXYZ012345 on da10" "Whole clone read back from the drive" "")"')
        write(os.path.join(self.fx, "source.facts"), "Uses\tits own EFI, no swap\tx\nStarts from\tROOT/" + "e" * 40 + "\ty\n")
        write(os.path.join(self.fx, "clone.facts"), "Uses\tits own EFI, no swap\tx\nStarts from\tROOT/" + "e" * 40 + "\ty\n")
        write(os.path.join(self.fx, "source.files"), "")
        write(os.path.join(self.fx, "clone.files"), "")
        done = self.harness(body)
        self.assertEqual(done.returncode, 0, done.stderr)
        for line in done.stdout.splitlines():
            self.assertLessEqual(len(line), 80, line)
        self.assertIn("zclone-~IJKLMNOP, 12 Dec 10:15", done.stdout)
        self.assertIn("zclone-QRSTUVWXYZ012345 on da10", done.stdout)


class Color(VerifyCase):
    def run_on_terminal(self, no_color):
        import pty
        leader, follower = pty.openpty()
        env = self.env()
        if no_color:
            env["NO_COLOR"] = "1"
        body = ('detect_source; ALTROOT="$FX/altroot"; echo zclone-A >> "$FX/pools"; '
                'verify_copy da4 zclone-A 4071825513 {} copied > /dev/null; printf "%s\\n" "$VF_REPORT" > "$FX/report"'.format(SNAP))
        try:
            # stdout is the terminal while verify_copy decides on colors.
            body = body.replace("copied > /dev/null", "copied")
            done = subprocess.run(["dash", "-c", '. "$1"; ' + body, "harness", self.library], stdout=follower,
                                  stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, env=env, timeout=60)
        finally:
            os.close(follower)
            os.close(leader)
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(os.path.join(self.fx, "report")) as handle:
            return handle.read()

    def test_color_on_a_terminal(self):
        text = self.run_on_terminal(no_color=False)
        self.assertIn("\033[32m====\033[0m", text)
        self.assertIn("\033[32mMATCH\033[0m", text)

    def test_no_color_with_no_color_set(self):
        text = self.run_on_terminal(no_color=True)
        self.assertNotIn("\033", text)

    def test_no_color_when_not_a_terminal(self):
        self.assertNotIn("\033", self.report(self.verify()))


class EspRecopy(VerifyCase):
    """copy_boot_partitions decides on the target's ESP as it is, not on the hash of the last run."""

    def copy(self):
        write(os.path.join(self.fx, "dd.log"), "")
        done = self.harness("detect_source; copy_boot_partitions da4")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def test_a_target_esp_altered_while_the_source_is_unchanged_is_recopied(self):
        source = self.read_dev("nda0p1")
        # The state of the last run records the source's hash, as before.
        write(os.path.join(self.state, "state-zclone-A"), "esp_sha256={}\nresult=OK\n".format(
            subprocess.run(["sha256sum", os.path.join(self.fx, "dev", "nda0p1")], capture_output=True, text=True).stdout.split()[0]))
        self.device("da4p1", b"EFI system partition, damaged\n" * 50)
        done = self.copy()
        self.assertIn("Copying EFI system partition nda0p1 -> da4p1", done.stdout)
        self.assertEqual(self.read_dev("da4p1"), source)

    def test_an_equal_target_esp_is_not_recopied(self):
        done = self.copy()
        self.assertIn("EFI system partition on da4 is already the same as the source's; not recopied", done.stdout)
        self.assertNotIn("of=/dev/da4p1", open(os.path.join(self.fx, "dd.log")).read())

    def test_an_unreadable_target_esp_is_copied(self):
        os.remove(os.path.join(self.fx, "dev", "da4p1"))
        self.device("da4p1", b"")
        done = self.copy()
        self.assertIn("Copying EFI system partition", done.stdout)

    def read_dev(self, name):
        with open(os.path.join(self.fx, "dev", name), "rb") as handle:
            return handle.read()


class CloneCycle(VerifyCase):
    """clone_cycle's end: the state file, the exit status and where the report is printed."""

    # The copy itself is stood in for; verification and what follows run as they are.
    BODY = ('detect_source; ALTROOT="$FX/altroot"; disk_exists() { true; }; '
            'common_base_snapshot() { echo zclone-A-20261201031500; }; '
            'send_to_pool() { :; }; zfs() { case "$1" in snapshot|destroy) return 0 ;; esac; command zfs "$@"; }; '
            'date() { case "$*" in "+%Y%m%d%H%M%S") echo 20261212101500 ;; *) command date "$@" ;; esac; }; '
            'fixup_clone_root() { :; }; copy_boot_partitions() { ESP_SHA=abc; }; prune_snapshots() { :; }; '
            'import_clone() { IMPORTED_POOL="$2"; echo "$2" >> "$FX/pools"; echo "zpool import $*" >> "$FX/zpool.log"; }; '
            'clone_cycle da4 zclone-A 4071825513')

    def state_file(self):
        with open(os.path.join(self.state, "state-zclone-A")) as handle:
            return handle.read()

    def test_a_match_says_ok_and_prints_the_report_right_above_disconnect(self):
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("result=OK\n", self.state_file())
        self.assertIn("  MATCH  7 of 7 the same. Whole clone read back from the drive, 0 errors.\n\n"
                      "    DISCONNECT da4 NOW. A clone drive left attached is imported over the running system at the next boot.\n",
                      done.stdout)

    def test_the_copy_and_the_check_are_told_apart(self):
        out = self.harness(self.BODY).stdout
        done = out.index("The copy is complete. Now checking it;")
        self.assertLess(done, out.index("Reading the whole clone back"))
        self.assertRegex(out, r"copied in [0-9]+ s, checked in [0-9]+ s; pool exported")

    def test_times_are_written_for_people(self):
        for seconds, text in (("0", "0 s"), ("59", "59 s"), ("60", "1 min 0 s"), ("440", "7 min 20 s"), ("7265", "121 min 5 s")):
            done = self.harness("took_text " + seconds)
            self.assertEqual(done.stdout.strip().splitlines()[-1], text)

    def test_a_difference_exits_1_and_the_state_says_different(self):
        self.device("da4p1", b"EFI system partition, loader.efi v2\n" * 50)
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        state = self.state_file()
        self.assertIn("result=DIFFERENT\n", state)
        self.assertNotIn("result=OK", state)
        self.assertIn("verified=differs: EFI boot\n", state)
        self.assertIn("DIFFERENT  1 of 7 differs: EFI boot. Do not rely on this clone.\n\n    DISCONNECT da4 NOW.", done.stdout)
        self.assertIn("ERROR: zclone-A on da4 is not the same as zroot@zclone-A-20261212101500", done.stderr)

    def test_a_copy_that_stops_no_longer_says_ok(self):
        write(os.path.join(self.state, "state-zclone-A"), "label=zclone-A\nsnapshot=zclone-A-20261201031500\nresult=OK\n")
        done = self.harness(self.BODY.replace("fixup_clone_root() { :; }", 'fixup_clone_root() { die "no /etc/fstab"; }'))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("result=NOT-VERIFIED\nverified=the copy did not finish\n", self.state_file())
        self.assertNotIn("result=OK", self.state_file())

    def test_interrupted_during_the_scrub(self):
        write(os.path.join(self.fx, "scrub_mode"), "hang\n")
        write(os.path.join(self.state, "state-zclone-A"), "snapshot=zclone-A-20261201031500\nresult=OK\n")
        out_path = os.path.join(self.tmp, "out")
        with open(out_path, "w") as out:
            proc = subprocess.Popen(["dash", "-c", '. "$1"; ' + self.BODY, "harness", self.library], stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT, env=self.env(), start_new_session=True)
            try:
                deadline = time.monotonic() + 30
                while not os.path.exists(os.path.join(self.fx, "scrub_running")) and time.monotonic() < deadline:
                    time.sleep(0.1)
                time.sleep(0.3)
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(timeout=30)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
        with open(out_path) as handle:
            output = handle.read()
        self.assertEqual(proc.returncode, 130, output)
        self.assertIn("INTERRUPTED (INT, exit 130) during: verify: scrub zclone-A on da4", output)
        self.assertIn("waiting for it to finish", output)
        self.assertIn("result=NOT-VERIFIED\n", self.state_file())
        self.assertNotIn("result=OK", self.state_file())
        self.assertIn("snapshot=zclone-A-20261212101500\n", self.state_file())
        self.assertTrue(os.path.exists(os.path.join(self.fx, "scrub_stopped")), output)
        with open(os.path.join(self.fx, "pools")) as handle:
            self.assertEqual(handle.read(), "zroot\n", output)
        self.assertEqual([f for f in os.listdir(self.state) if f.startswith(".")], [])


class VerifyCloneCommand(VerifyCase):
    """verify-clone da4: the newest shared snapshot, read-only, nothing changed."""

    def setUp(self):
        super().setUp()
        write(os.path.join(self.state, "registry"), "zclone-A|uuid-zclone-A|4071825513|ident-da4|64023257088|2026-09-20 10:00:00\n")
        write(os.path.join(self.fx, "da4.labels"), "=>  40  125045344  da4  GPT  (60G)\n  40  532480  1  zclone-A-efi  (260M)\n"
              "  532520  1024  2  zclone-A-boot  (512K)\n  533544  16777216  3  zclone-A-swap  (8.0G)\n"
              "  17311744  107733640  4  zclone-A  (51G)\n")
        gpart = os.path.join(self.bin, "gpart")
        with open(gpart) as handle:
            body = handle.read()
        write(gpart, body.replace('  list*)', '  list*)', 1).replace(
            'exit 0', '[ "$1 $2" = "list da4" ] && printf "4. Name: da4p4\\n   label: zclone-A\\n   rawuuid: uuid-zclone-A\\n"\nexit 0'))

    BODY = ('disk_exists() { true; }; ALTROOT="$FX/altroot"; detect_source; '
            'import_clone() { IMPORTED_POOL="$2"; echo "$2" >> "$FX/pools"; echo "zpool import $*" >> "$FX/zpool.log"; }; '
            'cmd_verify da4')

    def test_the_newest_shared_snapshot_is_compared_read_only(self):
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Comparing zclone-A on da4 with zroot@" + SNAP, done.stdout)
        self.assertIn("  MATCH  7 of 7 the same. Snapshots read back from the drive, 0 errors.", done.stdout)
        with open(os.path.join(self.fx, "zpool.log")) as handle:
            log = handle.read()
        self.assertIn("-o readonly=on", log)
        self.assertNotIn("scrub", log)
        with open(os.path.join(self.fx, "zfs.log")) as handle:
            zfs_log = handle.read()
        for verb in ("snapshot", "destroy", "receive", "rollback"):
            self.assertNotIn("zfs " + verb, zfs_log)
        self.assertFalse(os.path.exists(os.path.join(self.state, "state-zclone-A")))

    HINT = ("A clone that has been started since its copy differs in Files, and can differ in EFI boot "
            "(its EFI partition is marked as in use); that alone may be why.")

    def started(self):
        write(os.path.join(self.clone_root, "var", "db", "pkg", "local.sqlite"), "y" * 3001)

    def test_a_started_clone_differs_in_files_and_the_message_says_why_it_may(self):
        self.started()
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        flat = " ".join(done.stdout.split())
        self.assertIn("1 of 7 differs: Files. " + self.HINT, flat)

    def test_the_hint_also_covers_a_dirty_efi_partition(self):
        self.started()
        self.device("da4p1", b"EFI system partition, loader.efi v3, dirty\n" * 50)
        flat = " ".join(self.harness(self.BODY).stdout.split())
        self.assertIn("2 of 7 differ: Files, EFI boot. " + self.HINT, flat)

    def test_no_hint_when_another_row_differs(self):
        self.started()
        write(os.path.join(self.fx, "bootfs.zclone-A"), "zclone-A/ROOT/other\n")
        flat = " ".join(self.harness(self.BODY).stdout.split())
        self.assertIn("2 of 7 differ: Files, Starts from. Do not rely", flat)
        self.assertNotIn("started since", flat)

    def test_no_hint_when_only_efi_boot_differs(self):
        self.device("da4p1", b"EFI system partition, damaged v3!!\n" * 50)
        flat = " ".join(self.harness(self.BODY).stdout.split())
        self.assertIn("1 of 7 differs: EFI boot. Do not rely", flat)
        self.assertNotIn("started since", flat)

    # The facts of the source kept by the copy (clone_cycle, with the copy
    # itself stood in for, as in CloneCycle) and the source moving on since.

    def copy_first(self):
        done = self.harness(CloneCycle.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(os.path.exists(self.facts_path()), done.stdout)
        write(os.path.join(self.fx, "mount.log"), "")

    def facts_path(self):
        return os.path.join(self.state, "facts-zclone-A")

    def source_mounts(self):
        path = os.path.join(self.fx, "mount.log")
        if not os.path.exists(path):
            return []
        with open(path) as handle:
            return [line for line in handle if line.startswith("mount -t zfs")]

    def move_the_source_on(self):
        """A boot environment deleted, another activated, the source's boot files updated."""
        with open(os.path.join(self.fx, "snaps.zroot")) as handle:
            lines = [line for line in handle if not line.startswith("zroot/usr/home dir@")]
        lines.append("zroot/ROOT/other@{}\t999\n".format(SNAP))
        write(os.path.join(self.fx, "snaps.zroot"), "".join(lines))
        write(os.path.join(self.fx, "bootfs.zroot"), "zroot/ROOT/other\n")
        write(os.path.join(self.source_root, "etc", "rc.conf"), "hostname=another\n")
        self.device("nda0p1", b"EFI system partition, loader.efi v4, newer\n" * 50)
        write(os.path.join(self.fx, "boot", "gptzfsboot"), "newer and longer gptzfsboot " * 45)

    def test_the_copy_keeps_the_facts_of_the_source(self):
        self.copy_first()
        with open(self.facts_path()) as handle:
            text = handle.read()
        head, rows = text.split("--facts--\n")
        self.assertIn("snapshot={}\nsource_pool=zroot\nsource_bootfs=zroot/ROOT/default\n".format(SNAP), head)
        self.assertIn("boot_bytes=800\nloader_skip= ./boot/loader.conf\n", head)
        self.assertEqual([row.split("\t")[0] for row in rows.splitlines()],
                         ["Datasets", "Files", "Version", "Settings", "EFI boot", "Starts from", "Uses"])
        self.assertEqual([f for f in os.listdir(self.state) if f.startswith(".")], [])

    def test_a_source_that_moved_on_still_matches_with_the_recorded_facts(self):
        self.copy_first()
        self.move_the_source_on()
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Comparing zclone-A on da4 with zroot@{}, as it was recorded when the copy was checked".format(SNAP),
                      done.stdout)
        self.assertIn("               zroot, 12 Dec 10:15            zclone-A on da4\n", done.stdout)
        self.assertIn("  MATCH  7 of 7 the same.", done.stdout)

    def test_without_facts_the_same_source_differs(self):
        self.copy_first()
        self.move_the_source_on()
        os.remove(self.facts_path())
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("differ: Datasets, Files, EFI boot, Starts from.", " ".join(done.stdout.split()))

    def test_the_source_is_not_read_when_the_facts_are_used(self):
        self.copy_first()
        shutil.rmtree(self.source_root)
        os.remove(os.path.join(self.fx, "dev", "nda0p1"))
        os.remove(os.path.join(self.fx, "bootfs.zroot"))
        write(os.path.join(self.fx, "snaps.zroot"), "")
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("  MATCH  7 of 7 the same.", done.stdout)
        self.assertEqual(self.source_mounts(), [])

    def test_a_snapshot_the_source_no_longer_has_is_still_compared(self):
        self.copy_first()
        with open(os.path.join(self.fx, "snaps.zroot")) as handle:
            lines = [line for line in handle if SNAP not in line]
        write(os.path.join(self.fx, "snaps.zroot"), "".join(lines))
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("with zroot@{}, as it was recorded".format(SNAP), done.stdout)
        self.assertIn("  MATCH  7 of 7 the same.", done.stdout)

    def test_the_facts_of_an_older_snapshot_are_not_used(self):
        self.copy_first()
        with open(self.facts_path()) as handle:
            text = handle.read()
        write(self.facts_path(), text.replace(SNAP, "zclone-A-20261201031500"))
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Comparing zclone-A on da4 with zroot@{}\n".format(SNAP), done.stdout)
        self.assertNotIn("as it was recorded", done.stdout)
        self.assertEqual(len(self.source_mounts()), 1)

    def test_a_damaged_clone_esp_is_caught_with_the_recorded_facts(self):
        self.copy_first()
        self.move_the_source_on()
        self.device("da4p1", b"EFI system partition, damaged v3!!\n" * 50)
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("as it was recorded", done.stdout)
        self.assertIn("1 of 7 differs: EFI boot.", done.stdout)

    def test_damaged_legacy_boot_code_is_caught_with_the_recorded_facts(self):
        self.copy_first()
        self.move_the_source_on()
        self.device("da4p2", (b"gptzfsboot stand-in " * 39) + b"gptzfsboot changed! " + b"\0" * 300)
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("1 of 7 differs: EFI boot.", done.stdout)

    def test_a_changed_clone_file_is_caught_and_named_from_the_recorded_snapshot(self):
        self.copy_first()
        write(os.path.join(self.clone_root, "root", ".cshrc"), "set prompt changed\n")
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("as it was recorded", done.stdout)
        self.assertIn("1 of 7 differs: Files.", done.stdout)
        self.assertIn("    root/.cshrc  size, mtime differ\n", done.stdout)
        self.assertNotIn("only on the", done.stdout)
        self.assertEqual([line.split()[-2] for line in self.source_mounts()], ["zroot/ROOT/default@" + SNAP])

    def test_files_that_cannot_be_named_say_so_in_one_line(self):
        self.copy_first()
        write(os.path.join(self.clone_root, "root", ".cshrc"), "set prompt changed\n")
        write(os.path.join(self.fx, "no_src_mount"), "")
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("1 of 7 differs: Files.", done.stdout)
        self.assertIn("  Files that differ cannot be named: the source no longer has the snapshot.\n", done.stdout)
        self.assertNotIn("Files that differ:", done.stdout)
        self.assertNotIn("only on the", done.stdout)
        self.assertEqual(os.listdir(self.tmpdir), [])

    def test_files_are_named_from_a_snapshot_a_promoted_boot_environment_took_over(self):
        self.copy_first()
        with open(self.facts_path()) as handle:
            self.assertIn("source_bootfs_guid={}\n".format(5100000000000000000 + 7919 * 2), handle.read())
        with open(os.path.join(self.fx, "snaps.zroot")) as handle:
            text = handle.read()
        write(os.path.join(self.fx, "snaps.zroot"), text.replace("zroot/ROOT/default@", "zroot/ROOT/newer@"))
        write(os.path.join(self.clone_root, "root", ".cshrc"), "set prompt changed\n")
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("    root/.cshrc  size, mtime differ\n", done.stdout)
        self.assertEqual([line.split()[-2] for line in self.source_mounts()], ["zroot/ROOT/newer@" + SNAP])

    def test_files_of_a_snapshot_that_is_gone_are_not_named(self):
        self.copy_first()
        with open(os.path.join(self.fx, "snaps.zroot")) as handle:
            lines = [line for line in handle if "/ROOT/default@" not in line]
        write(os.path.join(self.fx, "snaps.zroot"), "".join(lines))
        write(os.path.join(self.clone_root, "root", ".cshrc"), "set prompt changed\n")
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("  Files that differ cannot be named: the source no longer has the snapshot.\n", done.stdout)
        self.assertNotIn("only on the", done.stdout)

    def test_an_interrupted_copy_leaves_no_facts(self):
        self.copy_first()
        done = self.harness(CloneCycle.BODY.replace("fixup_clone_root() { :; }", 'fixup_clone_root() { die "no /etc/fstab"; }'))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertFalse(os.path.exists(self.facts_path()))

    def test_a_copy_whose_source_could_not_be_read_keeps_no_facts(self):
        write(os.path.join(self.fx, "no_src_mount"), "")
        done = self.harness(CloneCycle.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertFalse(os.path.exists(self.facts_path()))

    def test_unregister_removes_the_facts(self):
        self.copy_first()
        done = self.harness(self.BODY.replace("cmd_verify da4", "cmd_unregister zclone-A"), answers="zclone-A\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(os.path.exists(self.facts_path()))

    def test_no_shared_snapshot_cannot_be_compared(self):
        write(os.path.join(self.fx, "snaps.zclone-A"), "zclone-A@zclone-A-20261101031500\t42\n")
        done = self.harness(self.BODY)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("zclone-A on da4 and zroot share no complete snapshot, so the clone cannot be compared with its source",
                      done.stderr)
        self.assertNotIn("SOURCE", done.stdout)
        with open(os.path.join(self.fx, "pools")) as handle:
            self.assertEqual(handle.read(), "zroot\n")

    def test_it_is_in_the_help(self):
        done = self.run_zclone("help", "verify-clone")
        self.assertIn("Usage: opn-zclone verify-clone [DISK]", done.stdout)
        self.assertIn("verify-clone   compare a clone with this system; changes nothing", self.run_zclone("help").stdout)


if __name__ == "__main__":
    unittest.main()

# End of File #
