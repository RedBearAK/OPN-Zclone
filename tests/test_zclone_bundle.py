"""opn-zclone: bundle writing, swap sizing, pool member resolution, help.

The script at the top of the repository is run for real, in a POSIX sh
(dash when it is installed, /bin/sh otherwise), against stand-ins for the
FreeBSD tools (zfs, zpool, gpart, glabel, diskinfo, age and the rest),
written here in the forms the script reads; none of them touches a device.
The script under test is a copy with STATE_DIR and FSTAB pointed into the
test's folder. Two ways in:

- the whole command (create-bundle, list-bundles, prune-bundles,
  restore-bundle up to its checksum step, list-drives, help, version);
- a function harness: the copy without its main section, sourced by the
  shell, so single functions (partition_target, assert_not_in_use,
  detect_source) can be called without a drive.

The glabel answers follow `glabel status -s`: one line per label provider,
"NAME  STATUS  COMPONENT", no header (sbin/geom/core/geom.c, script mode).
Run: python3 -m unittest discover -s tests
"""

import hashlib
import os
import pty
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(REPO, "opn-zclone")

# The shell the script runs in. The tests call it "dash" through a link of
# that name in their own bin folder; it is dash when installed, /bin/sh else.
SH = shutil.which("dash") or "/bin/sh"


def which(tool):
    """The program a stand-in folder links to under the name TOOL."""
    return SH if tool == "dash" else shutil.which(tool)


BASICS = ("dash", "awk", "grep", "head", "tail", "cat", "tr", "wc", "date", "sort", "cut", "mkdir",
          "rm", "mv", "chmod", "du", "basename", "uname", "sleep", "printf", "find", "mktemp", "tee")

# The script's line that puts the system's folders first in PATH.
STD_PATH_LINE = 'STD_PATH="/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin"'

HOST_UUID = "00000000-1111-4222-8333-0000000000a1"
OTHER_UUID = "00000000-1111-4222-8333-0000000000b2"

# The top line of main's section label: the script before it is the
# library the tests source.
MAIN_LABEL = r"^#+  MAIN  #+$"


def split_at_main(text):
    """The script before main's section label, and from it on."""
    at = re.search(MAIN_LABEL, text, re.M).start()
    return text[:at], text[at:]


# geom disk list DISK as FreeBSD prints it, with the Mode the kernel would
# show: r1w1e1 when something the other stand-ins show is on the drive (a
# mount, active swap, a member of an imported pool), by the drive's name,
# a partition, a GPT label or a glabel name, else r0w0e0. fx/mode.DISK
# sets it instead ("none": no Mode line; "fail": geom fails). gpart's log
# is left as it was, so that tests of what gpart was asked keep their say.
GEOM = r'''[ "$1 $2" = "disk list" ] || exit 1
d="$3"
if [ -f "$FX/mode.$d" ]; then
  m="$(cat "$FX/mode.$d")"
  [ "$m" != fail ] || exit 1
else
  [ ! -f "$FX/gpart.log" ] || cp "$FX/gpart.log" "$FX/.geom-gpart.$$"
  labels="$(gpart show -l "$d" 2>/dev/null | awk '$3 ~ /^[0-9]+$/ && $4 != "(null)" { print "gpt/" $4 }')"
  if [ -f "$FX/.geom-gpart.$$" ]; then mv "$FX/.geom-gpart.$$" "$FX/gpart.log"; else rm -f "$FX/gpart.log"; fi
  # A GPT label glabel puts on another drive is that drive's: of two
  # drives with one label, /dev/gpt/ holds it for one only.
  glabels="$(glabel status -s 2>/dev/null)"
  names="$d $(printf '%s\n' "$glabels" | awk -v d="$d" '$3 ~ ("^" d "((p|s)[0-9]+[a-h]?)?$") { print $1 }')"
  for l in $labels; do
    printf '%s\n' "$glabels" | awk -v l="$l" -v d="$d" '$1 == l && $3 !~ ("^" d "((p|s)[0-9]+[a-h]?)?$") { f = 1 } END { exit f }' && names="$names $l"
  done
  used="$( { mount 2>/dev/null | awk '$1 ~ /^\/dev\// { print $1 }'
             swapctl -l 2>/dev/null | awk '$1 ~ /^\/dev\// { print $1 }'
             for p in $(zpool list -H -o name 2>/dev/null); do zpool status -P "$p" 2>/dev/null | awk '$1 ~ /^\/dev\// { print $1 }'; done
           } | sed -e 's#^/dev/##' -e 's#\.eli$##')"
  m=r0w0e0
  for n in $names; do
    printf '%s\n' "$used" | grep -qE "^${n}((p|s)[0-9]+[a-h]?)?\$" && { m=r1w1e1; break; }
  done
fi
printf 'Geom name: %s\nProviders:\n1. Name: %s\n   Sectorsize: 512\n' "$d" "$d"
[ "$m" = none ] || printf '   Mode: %s\n' "$m"
exit 0'''

STUBS = {
    "geom": GEOM,
    "id": "echo 0",
    "logger": "exit 0",
    "hostname": "echo fw",
    "newfs": "exit 0",
    "sync": "exit 0",
    # Active swap: fx/swaps, in the form of swapctl -l, when a test makes it.
    "swapctl": '[ -f "$FX/swaps" ] && cat "$FX/swaps"; exit 0',
    "umount": "exit 0",
    # Reads no label: no drive here holds a pool zdb could name.
    "zdb": "exit 1",
    # GNU sed takes the BSD form "sed -i '' ..." as a file named ''.
    "sed": r'''if [ "$1" = -i ] && [ "$2" = "" ]; then shift 2; exec "$REALSED" -i "$@"; fi
exec "$REALSED" "$@"''',
    "mount": 'cat "$FX/mounts"',
    "sysctl": r'''case "$2" in
  kern.disks) cat "$FX/disks" ;;
  kern.hostuuid) echo "''' + HOST_UUID + r'''" ;;
esac''',
    "glabel": r'''[ "$1 $2" = "status -s" ] || exit 2
[ -f "$FX/glabel" ] && cat "$FX/glabel"
exit 0''',
    "zpool": r'''case "$1" in
  status) shift; [ "$1" = -P ] && shift
    if [ $# -ge 1 ]; then cat "$FX/status.$1"; else cat "$FX"/status.*; fi ;;
  list)
    case "$*" in
      "list -H -o name") cat "$FX/pools" ;;
      "list -H -o name "*) for a; do :; done; grep -qx "$a" "$FX/pools" || exit 1; echo "$a" ;;
      *allocated*) echo 5368709120 ;;
      *altroot*) echo /mnt/zclone ;;
    esac ;;
  get)
    case "$*" in
      *all*) printf 'feature@async_destroy\tenabled\nfeature@lz4_compress\tactive\nfeature@zstd_compress\tenabled\n' ;;
      *guid*) echo 13071947318807324611 ;;
      *bootfs*) echo zroot/ROOT/default ;;
      *ashift*) echo 12 ;;
    esac ;;
  upgrade) printf 'FEAT DESCRIPTION\n-----\nasync_destroy   (read-only compatible)\n     Destroy.\nlz4_compress\n     LZ4.\nzstd_compress\n     zstd.\n' ;;
esac''',
    "zfs": r'''case "$1" in
  snapshot) echo "$3" >> "$FX/snaps" ;;
  destroy) grep -vx "$3" "$FX/snaps" > "$FX/snaps.new"; mv "$FX/snaps.new" "$FX/snaps" ;;
  list) for a; do :; done; grep -qx "$a" "$FX/snaps" 2>/dev/null ;;
  get) echo lz4 ;;
  send)
    for a; do :; done; echo "${a#*@}" > "$FX/last_send"
    case "$*" in *-v*) printf 'full\tzroot@x\t1000\nsize\t1000\n' >&2
                       printf '01:02:03\t4096\tzroot@x\n' >&2 ;; esac
    # About 180 KiB, more than a pipe holds, so a reader that quits early
    # breaks the pipe and this send fails the way a real one does.
    awk 'BEGIN { for (i = 0; i < 4000; i++) printf "zfs stream block %d of the pool, %s\n", i, (i % 7 == 3 ? "odd" : (i % 11 == 5 ? "rare" : "even")) }' \
      || { echo "awk ended with $?" > "$FX/send_broken"; exit 1; }
    case "$(cat "$FX/send_mode")" in
      fail) echo "warning: cannot send 'zroot/var/log@x': Input/output error" >&2; exit 1 ;;
      slow) : > "$FX/send_started"; sleep 30 ;;
    esac ;;
  receive)
    for a; do :; done
    case "$(cat "$FX/recv_mode")" in
      early) head -c 100 > /dev/null; echo "cannot receive new filesystem stream: out of space" >&2; exit 1 ;;
      late) cat > /dev/null; echo "cannot receive incremental stream: checksum mismatch" >&2; exit 1 ;;
    esac
    cat > "$FX/received"
    [ -s "$FX/received" ] || { echo "cannot receive: failed to read from stream" >&2; exit 1; }
    echo "$a@$(cat "$FX/last_send")" >> "$FX/snaps" ;;
esac''',
    "age": r'''out=""; in=""; decrypt=0
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -r|-i) shift ;; -d) decrypt=1 ;; -p) ;; *) in="$1" ;; esac; shift; done
mode="$(cat "$FX/age_mode")"
if [ "$decrypt" -eq 1 ]; then
  case "$mode" in wrong) echo "age: error: no identity matched any of the recipients" >&2; exit 1 ;; esac
  tail -n +2 "$in" || exit 1
  [ "$mode" = late ] && { echo "age: error: stream ends unexpectedly" >&2; exit 1; }
  exit 0
fi
out="${out:-/dev/stdout}"; tmp="$FX/age.in.$$"
case "$mode" in
  early) head -c 900 > "$out"; echo "age: error: failed to read the recipient" >&2; exit 1 ;;
esac
cat > "$tmp"
if [ "$mode" = fail ]; then head -c 900 "$tmp" > "$out"; rm -f "$tmp"; echo "age: error: write failed" >&2; exit 1; fi
{ echo "age-encryption.org/v1"; cat "$tmp"; } > "$out"; rm -f "$tmp"''',
    "diskinfo": r'''case "$1" in
  -v) printf '%s\n\t%s\t# Disk descr.\n' "$2" stand-in ;;
  -s) echo "ident-$2" ;;
  *) printf '%s\t%s\t%s\t1\t0\t0\n' "$1" "$(cat "$FX/$1.sector")" "$(cat "$FX/$1.bytes")" ;;
esac''',
    "gpart": r'''echo "gpart $*" >> "$FX/gpart.log"
case "$1 $2" in
  "show nda0"|"show da10"|"show ada2") printf '=>  40  1000215136  %s  GPT  (477G)\n  40  532480  1  efi  (260M)\n  532520  1024  2  freebsd-boot  (512K)\n' "$2" ;;
  "show -l") [ -f "$FX/$3.labels" ] && cat "$FX/$3.labels" ;;
esac
exit 0''',
    "camcontrol": "exit 1",
    "dd": r'''of=""; for a; do case "$a" in of=*) of="${a#of=}" ;; if=*) in="${a#if=}" ;; esac; done
case "$of" in "") case "$in" in /boot/*) cat "$FX$in" ;; *) printf 'EFI image of %s\n' "$in" ;; esac ;; /dev/*) ;; *) printf 'EFI image %s\n' "$*" > "$of" ;; esac''',
    "sha256": r'''[ "$1" = -q ] && shift
if [ $# -eq 0 ]; then sha256sum | cut -d' ' -f1; exit 0; fi
sha256sum "$1" | cut -d' ' -f1''',
    "stat": r'''wc -c < "$3" | tr -d ' ' ''',
    "df": r'''if [ "$1" = -T ]; then printf 'Filesystem Type\n/dev/gpt/zclone-store ufs 1 1 1 1%% /x\n'
else printf 'Filesystem 1024-blocks Used Avail Capacity Mounted\n/dev/gpt/zclone-store 900000000 10 800000000 1%% /x\n'; fi''',
    "cp": r'''n=""; for a; do case "$a" in /boot/*) a="$FX$a" ;; esac; n="$n '$a'"; done
eval "exec $REALCP $n"''',
}


# For tests of what comes before and after the comparison of a clone with
# its source: verify_copy only exports the pool, as it does at its end, and
# reports a match. The comparison itself is tested in test_zclone_verify.py.
VERIFY_STAND_IN = ('verify_copy() { export_clone "$2"; VERIFY_OK=1; VF_TOOK="4 s"; VF_DIFFERS=""; VF_PROBLEM=""; '
                   'VF_REPORT="  MATCH (verify_copy stood in for)"; }; ')


def write(path, text):
    with open(path, "w") as handle:
        handle.write(text)


class ZcloneCase(unittest.TestCase):
    """Common stand-ins: the running system as zroot on nda0, plus attached disks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = os.path.join(self.tmp, "bin")
        self.fx = os.path.join(self.tmp, "fx")
        self.state = os.path.join(self.tmp, "state")
        for folder in (self.bin, self.fx, self.state, os.path.join(self.fx, "boot")):
            os.makedirs(folder)
        for tool in BASICS:
            os.symlink(which(tool), os.path.join(self.bin, tool))
        os.symlink(shutil.which("sha256sum"), os.path.join(self.bin, "sha256sum"))
        for tool in ("dirname", "rmdir"):
            os.symlink(shutil.which(tool), os.path.join(self.bin, tool))
        for name, body in STUBS.items():
            path = os.path.join(self.bin, name)
            write(path, "#!/bin/sh\n" + body + "\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        write(os.path.join(self.fx, "boot", "pmbr"), "protective MBR stand-in\n")
        write(os.path.join(self.fx, "boot", "gptzfsboot"), "gptzfsboot stand-in, a little longer\n")
        fstab = os.path.join(self.fx, "fstab")
        write(fstab, "/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0\tnone\tswap\tsw\t0\t0\n")
        with open(SCRIPT) as handle:
            text = handle.read()
        for old, new in (('STATE_DIR="/var/db/zclone"', 'STATE_DIR="{}"'.format(self.state)),
                         ('FSTAB="/etc/fstab"', 'FSTAB="{}"'.format(fstab)),
                         ('ALTROOT="/mnt/zclone" ', 'ALTROOT="{}" '.format(os.path.join(self.fx, "altroot"))),
                         # OPNsense is the file fx/opnsense-version, absent unless a test makes it.
                         ('OPNSENSE_VERSION_TOOL="/usr/local/sbin/opnsense-version"',
                          'OPNSENSE_VERSION_TOOL="{}"'.format(os.path.join(self.fx, "opnsense-version"))),
                         ('HOOK_DIR="/usr/local/etc/rc.syshook.d/early"',
                          'HOOK_DIR="{}"'.format(os.path.join(self.fx, "rc.syshook.d", "early"))),
                         ('RC="/usr/local/etc/rc"\n', 'RC="{}"\n'.format(os.path.join(self.fx, "rc"))),
                         # The system's folders are the test's stand-ins, so no real tool is run.
                         (STD_PATH_LINE, 'STD_PATH="{}"'.format(self.bin))):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.script = os.path.join(self.tmp, "opn-zclone")
        write(self.script, text)
        self.assertEqual(len(re.findall(MAIN_LABEL, text, re.M)), 1)
        self.library = os.path.join(self.tmp, "zclone-lib")
        write(self.library, split_at_main(text)[0])
        for name, value in (("send_mode", "ok"), ("age_mode", "ok"), ("recv_mode", "ok"), ("snaps", ""), ("pools", "zroot\n"),
                            ("mounts", "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n")):
            write(os.path.join(self.fx, name), value)
        self.disks(nda0=(512, 512110190592))
        self.pool("zroot", "/dev/nda0p4")

    def disks(self, **disks):
        write(os.path.join(self.fx, "disks"), " ".join(sorted(disks, reverse=True)) + "\n")
        for disk, (sector, size) in disks.items():
            write(os.path.join(self.fx, disk + ".sector"), str(sector))
            write(os.path.join(self.fx, disk + ".bytes"), str(size))

    def pool(self, name, *members):
        lines = ["  pool: " + name, " state: ONLINE", "config:", "",
                 "\tNAME              STATE     READ WRITE CKSUM", "\t" + name + "             ONLINE       0     0     0"]
        lines += ["\t  " + m + "  ONLINE       0     0     0" for m in members]
        lines += ["", "errors: No known data errors"]
        write(os.path.join(self.fx, "status." + name), "\n".join(lines) + "\n")

    def env(self):
        return {"PATH": self.bin, "FX": self.fx, "REALCP": shutil.which("cp"), "REALSED": shutil.which("sed")}

    def run_zclone(self, *args, tty=False):
        if not tty:
            return subprocess.run(["dash", self.script] + list(args), capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, env=self.env(), timeout=60)
        leader, follower = pty.openpty()
        try:
            return subprocess.run(["dash", self.script] + list(args), capture_output=True, text=True,
                                  stdin=follower, env=self.env(), timeout=60)
        finally:
            os.close(leader)
            os.close(follower)

    def harness(self, body, answers=None):
        """Source the script's functions and run BODY in the shell; ANSWERS, if given, is its input."""
        if answers is None:
            return subprocess.run(["dash", "-c", '. "$1"; ' + body, "harness", self.library], capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL, env=self.env(), timeout=60)
        return subprocess.run(["dash", "-c", '. "$1"; ' + body, "harness", self.library], capture_output=True,
                              text=True, input=answers, env=self.env(), timeout=60)


class BundleWriting(ZcloneCase):
    """create-bundle against a store directory holding older bundles."""

    OLDER = (  # name, created_epoch, group
        ("fw-20261102T031500Z", 1762053300, HOST_UUID),
        ("fw-20261119T224107Z", 1763592067, HOST_UUID),
        ("fw-20261009T120000Z", 1760011200, HOST_UUID),
        ("other-20261001T000000Z", 1759276800, OTHER_UUID),
    )

    def setUp(self):
        super().setUp()
        self.store = os.path.join(self.tmp, "store")
        self.bundles = os.path.join(self.store, "zclone-bundles")
        os.makedirs(self.bundles)
        for name, epoch, group in self.OLDER:
            folder = os.path.join(self.bundles, name)
            os.makedirs(folder)
            write(os.path.join(folder, "manifest"),
                  "zclone_bundle=1\nbundle_format=1\ncreated_epoch={}\nhostname=fw\ngroup={}\n"
                  "stream_file=stream.zfs\nstream_bytes=10\nmin_restore_bytes=1\nstream_encryption=none\n".format(
                      epoch, group))
            write(os.path.join(folder, "stream.zfs"), "old stream " + name + "\n")
            write(os.path.join(folder, "SHA256"), "")
        # An unfinished write of this system: no SHA256, only its temporary list.
        self.unfinished = os.path.join(self.bundles, "fw-20261124T075959Z")
        os.makedirs(self.unfinished)
        write(os.path.join(self.unfinished, "manifest"),
              "zclone_bundle=1\nbundle_format=1\ncreated_epoch=1763971199\nhostname=fw\ngroup={}\n"
              "stream_file=stream.zfs\nstream_encryption=none\n".format(HOST_UUID))
        write(os.path.join(self.unfinished, "SHA256.tmp"), "0000  manifest\n")
        self.before = sorted(os.listdir(self.bundles))

    def new_bundles(self):
        return sorted(set(os.listdir(self.bundles)) - set(self.before))

    def assert_failed_cleanly(self, done, says):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(says, done.stderr)
        self.assertEqual(self.new_bundles(), [])
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before)
        self.assertNotIn("Pruning", done.stdout)
        self.assertEqual([f for f in os.listdir(self.state) if f.startswith(".")], [])
        with open(os.path.join(self.fx, "snaps")) as handle:
            self.assertEqual(handle.read().strip(), "", "the one-shot snapshot was left behind")

    def test_a_failing_send_leaves_no_bundle_and_prunes_nothing_plain(self):
        write(os.path.join(self.fx, "send_mode"), "fail")
        done = self.run_zclone("create-bundle", self.store, "--keep", "1")
        self.assert_failed_cleanly(done, "zfs send of zroot@bundle-")
        self.assertIn("Input/output error", done.stdout)

    def test_a_failing_send_leaves_no_bundle_and_prunes_nothing_recipient(self):
        write(os.path.join(self.fx, "send_mode"), "fail")
        done = self.run_zclone("create-bundle", self.store, "--recipient", "age1qyqszqgpqyqszqgpqyqszqgp", "--keep", "2")
        self.assert_failed_cleanly(done, "zfs send of zroot@bundle-")

    def test_a_failing_send_leaves_no_bundle_and_prunes_nothing_passphrase(self):
        write(os.path.join(self.fx, "send_mode"), "fail")
        done = self.run_zclone("create-bundle", self.store, "--encrypt", "--keep", "1", tty=True)
        self.assert_failed_cleanly(done, "zfs send of zroot@bundle-")

    def test_a_failing_age_leaves_no_bundle_and_prunes_nothing(self):
        write(os.path.join(self.fx, "age_mode"), "fail")
        done = self.run_zclone("create-bundle", self.store, "--recipient", "age1zzz9example", "--keep", "1")
        self.assert_failed_cleanly(done, "age failed while encrypting")

    def check_verifiable(self, folder, stream):
        with open(os.path.join(folder, "SHA256")) as handle:
            listed = dict(reversed(line.split()) for line in handle if line.strip())
        self.assertEqual(sorted(listed), sorted(["manifest", stream, "esp.img", "pmbr", "gptzfsboot",
                                                 "features.txt", "opn-zclone", "README.txt"]))
        for name, want in listed.items():
            with open(os.path.join(folder, name), "rb") as handle:
                self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), want, name)
        self.assertFalse(os.path.exists(os.path.join(folder, "SHA256.tmp")))

    def test_a_good_run_writes_a_verifiable_private_bundle_and_prunes_to_the_policy(self):
        write(os.path.join(self.bundles, "policy"), "keep=2\n")
        self.before.append("policy")
        os.chmod(self.bundles, 0o755)
        done = self.run_zclone("create-bundle", self.store, "--recipient", "age1goodrun7")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        new = self.new_bundles()
        self.assertEqual(len(new), 1, new)
        folder = os.path.join(self.bundles, new[0])
        self.check_verifiable(folder, "stream.zfs.age")
        left = sorted(os.listdir(self.bundles))
        # keep=2: the new bundle and the newest older one of this system; the
        # other system's bundle and the unfinished directory are not touched.
        self.assertEqual(left, sorted([new[0], "fw-20261119T224107Z", "other-20261001T000000Z",
                                       "fw-20261124T075959Z", "policy"]))
        # modes: the bundle 0700, its files unreadable by group and others,
        # zclone-bundles 0700; the log (state) made under the normal umask.
        self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
        for name in os.listdir(folder):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, name)).st_mode) & 0o077, 0, name)
        self.assertEqual(stat.S_IMODE(os.stat(self.bundles).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.state, "zclone.log")).st_mode) & 0o044, 0o044)

    def test_a_good_plain_run_is_listed_and_the_unfinished_one_is_named_apart(self):
        done = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        new = self.new_bundles()
        self.check_verifiable(os.path.join(self.bundles, new[0]), "stream.zfs")
        listed = self.run_zclone("list-bundles", self.store)
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn(new[0], listed.stdout)
        self.assertIn("fw-20261009T120000Z", listed.stdout)
        bundles, unfinished = listed.stdout.split("Unfinished (no SHA256")
        self.assertNotIn("fw-20261124T075959Z", bundles)
        self.assertRegex(unfinished, r"\n  fw-20261124T075959Z  \d+\.\d (B|KiB)\n")
        self.assertNotIn(new[0], unfinished)
        self.assertIn("remove it by hand", unfinished)
        self.assertTrue(os.path.isdir(self.unfinished), "list-bundles must not delete it")

    def test_an_unfinished_sha256_is_neither_counted_nor_pruned_nor_restored(self):
        pruned = self.run_zclone("prune-bundles", self.store, "2")
        self.assertEqual(pruned.returncode, 0, pruned.stdout + pruned.stderr)
        left = sorted(os.listdir(self.bundles))
        # Counted without the unfinished one: 3 of this system, keep 2, the
        # oldest (9 Oct) goes; the unfinished directory stays where it is.
        self.assertEqual(left, sorted(["fw-20261102T031500Z", "fw-20261119T224107Z", "other-20261001T000000Z",
                                       "fw-20261124T075959Z"]))
        self.disks(nda0=(512, 512110190592), da9=(512, 64023257088))
        done = self.run_zclone("restore-bundle", self.unfinished, "da9")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("neither a bundle nor a store", done.stderr)

    def test_any_bundle_of_the_list_can_be_chosen(self):
        names = ["fw-20261119T224107Z", "fw-20261102T031500Z", "fw-20261009T120000Z", "other-20261001T000000Z"]
        for number, name in enumerate(names, 1):
            done = self.harness('set -e; STOREDIR="{}"; choose_bundle; echo "chosen $(basename "$BUNDLE")"'.format(
                self.bundles), answers="{}\n".format(number))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("chosen " + name, done.stdout)

    def test_a_list_without_the_stream_is_refused(self):
        folder = os.path.join(self.bundles, "fw-20261102T031500Z")
        names = ("manifest", "esp.img", "pmbr", "gptzfsboot")
        lines = []
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.exists(path):
                write(path, "file " + name + "\n")
            with open(path, "rb") as handle:
                lines.append("{}  {}\n".format(hashlib.sha256(handle.read()).hexdigest(), name))
        write(os.path.join(folder, "SHA256"), "".join(lines))
        self.disks(nda0=(512, 512110190592), da9=(512, 64023257088))
        done = self.run_zclone("restore-bundle", folder, "da9")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("does not list stream.zfs", done.stderr)
        with open(os.path.join(self.fx, "gpart.log")) as handle:
            self.assertEqual(re.findall(r"gpart (?:add|create|destroy)", handle.read()), [])


class SwapSize(ZcloneCase):
    """Swap is 8 GiB (2 GiB under 32 GiB) whatever the target's sector size."""

    def swap_sectors(self, sector, size):
        self.disks(nda0=(512, 512110190592), da4=(sector, size))
        os.remove(os.path.join(self.fx, "gpart.log")) if os.path.exists(os.path.join(self.fx, "gpart.log")) else None
        done = self.harness('ESP_SECTORS=532480; BOOT_SECTORS=1024; partition_target da4 e b s z')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(os.path.join(self.fx, "gpart.log")) as handle:
            found = re.findall(r"-t freebsd-swap -a 1m -s (\d+) ", handle.read())
        self.assertEqual(len(found), 1)
        return int(found[0])

    def test_sectors_for_each_sector_size(self):
        for sector, size, gib in ((512, 64023257088, 8), (4096, 250059350016, 8), (4096, 15938355200, 2),
                                  (512, 31914983424, 2), (4096, 34359738368, 8)):
            with self.subTest(sector=sector, size=size):
                self.assertEqual(self.swap_sectors(sector, size) * sector, gib * 1024 ** 3)

    def test_need_bytes_on_512_byte_drives_is_unchanged(self):
        for alloc, total in ((5368709120, 64023257088), (3221225472, 15938355200), (7516192768, 34359738368)):
            done = self.harness('ESP_SECTORS=532480; BOOT_SECTORS=1024; need_bytes_for {} 512 {}'.format(alloc, total))
            self.assertEqual(done.returncode, 0, done.stderr)
            old_sectors = 16777216 if total >= 34359738368 else 4194304
            self.assertEqual(int(done.stdout), alloc * 13 // 10 + (532480 + 1024 + old_sectors) * 512)


class PoolMembers(ZcloneCase):
    """Pool members shown by GEOM label, and whole-name disk matching."""

    def test_a_labelled_source_member_is_recognised(self):
        self.disks(nda0=(512, 512110190592), da0=(512, 123480309760), da3=(512, 15938355200))
        self.pool("zroot", "/dev/gpt/zfs0")
        write(os.path.join(self.fx, "glabel"),
              "gpt/efiboot0  N/A  nda0p1\ngptid/0a1b2c3d-1111-11ef-8222-000000000001  N/A  nda0p1\n"
              "gpt/zfs0  N/A  nda0p4\ngpt/zclone-A  N/A  da0p4\n")
        done = self.harness('detect_source; echo "part=$SRC_PART disk=$SRC_DISK"; candidate_disks | tr "\\n" " "')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("part=nda0p4 disk=nda0", done.stdout)
        self.assertIn("da0 da3 ", done.stdout + " ")
        self.assertNotIn("nda0 ", done.stdout.split("disk=nda0")[1])
        listed = self.run_zclone("list-drives")
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertRegex(listed.stdout, r"\n  nda0 .*member of zroot, the running system")

    def test_a_labelled_member_of_another_pool_is_in_use(self):
        self.disks(nda0=(512, 512110190592), da1=(512, 64023257088), da7=(512, 256060514304), da10=(4096, 250059350016))
        write(os.path.join(self.fx, "pools"), "zroot\ntank\n")
        self.pool("tank", "/dev/diskid/DISK-SN0000STANDIN1p1", "/dev/gptid/0a1b2c3d-3333-11f0-8444-000000000002")
        write(os.path.join(self.fx, "glabel"),
              "diskid/DISK-SN0000STANDIN1  N/A  da7\ngptid/0a1b2c3d-3333-11f0-8444-000000000002  N/A  da10p2\n")
        for disk, refused in (("da7", True), ("da10", True), ("da1", False)):
            with self.subTest(disk=disk):
                done = self.harness("detect_source; assert_not_in_use {}; echo free".format(disk))
                if refused:
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn("{} cannot be used: it is a member of the imported pool tank ('zpool export tank' "
                                  "releases it)".format(disk), done.stderr)
                else:
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIn("free", done.stdout)

    def test_an_unresolvable_member_leaves_the_other_drives_to_their_own_state(self):
        # Which drive '/dev/label/mystery' is on cannot be told; the kernel's
        # count of opens says da5 is free and da2 is not.
        self.disks(nda0=(512, 512110190592), da2=(512, 64023257088), da5=(512, 31914983424))
        write(os.path.join(self.fx, "pools"), "zroot\nbackup\n")
        self.pool("backup", "/dev/da2p1", "/dev/label/mystery")
        write(os.path.join(self.fx, "glabel"), "gpt/zfs0  N/A  nda0p4\n")
        done = self.harness("detect_source; assert_not_in_use da5; echo passed; assert_not_in_use da2")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("passed", done.stdout)
        self.assertIn("da2 cannot be used: it is a member of the imported pool backup", done.stderr)
        # The same member in the source pool stops the command at once.
        self.pool("zroot", "/dev/nda0p4", "/dev/label/mystery")
        done = self.harness("detect_source; echo detected")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertNotIn("detected", done.stdout)

    def test_da1_is_not_da10(self):
        self.disks(nda0=(512, 512110190592), da1=(512, 64023257088), da10=(512, 64023257088), da11=(512, 31914983424))
        write(os.path.join(self.fx, "pools"), "zroot\nspare\n")
        self.pool("spare", "/dev/da10p4")
        write(os.path.join(self.fx, "mounts"), "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n"
                                               "/dev/da11p1.eli on /mnt/x (ufs, local)\n")
        done = self.harness("detect_source; assert_not_in_use da1; echo da1-free; assert_not_in_use da10")
        self.assertEqual(done.returncode, 1)
        self.assertIn("da1-free", done.stdout)
        self.assertIn("da10 cannot be used: it is a member of the imported pool spare", done.stderr)
        # A source member on da10 does not make da1 a source disk.
        self.pool("zroot", "/dev/da10p4")
        write(os.path.join(self.fx, "status.spare"), "")
        done = self.harness("detect_source; is_source_disk da1 && echo da1-source; is_source_disk da10 && echo da10-source")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), ["da10-source"])
        done = self.harness("assert_not_in_use da1 && echo da1-free; assert_not_in_use da11")
        self.assertEqual(done.stdout.split(), ["da1-free"])
        self.assertIn("da11 cannot be used: '/dev/da11p1.eli' is mounted on '/mnt/x'; unmount it first", done.stderr)


class HelpAndVersion(ZcloneCase):
    def test_help_shows_the_version_and_the_newest_changelog_entry_is_it(self):
        version = self.run_zclone("version")
        self.assertEqual(version.returncode, 0)
        number = version.stdout.split()[1]
        helped = self.run_zclone("help")
        self.assertEqual(helped.returncode, 0)
        self.assertTrue(helped.stdout.startswith("opn-zclone {}: ".format(number)), helped.stdout)
        self.assertEqual(self.run_zclone("help", "all").stdout.splitlines()[0][:len(number) + 12],
                         "opn-zclone {}".format(number) + ":")
        log = self.run_zclone("changelog").stdout
        entries = re.findall(r"^  (\d{8}\.\d+)  ", log, re.M)
        self.assertEqual(entries[0], number)
        self.assertEqual(entries, sorted(entries, reverse=True))


if __name__ == "__main__":
    unittest.main()

# End of File #
