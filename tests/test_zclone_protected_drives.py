"""opn-zclone: no command that erases writes to a protected drive, and a fit one is taken.

A small bounded enumeration. One attached drive (da1) of each kind below sits
beside the running system, which is either installed (zroot on nda0, its EFI
partition mounted by label, its swap active) or the installer image (/ on the
stick da9, the store da8 mounted read-only at /mnt, the script run from the
store). Each command that erases a drive is run whole, with da1 named and,
where the command has a menu, picking the first entry of its list; every
question is answered as asked. The stand-ins answer from files and log each
call that would change a drive (gpart destroy, create, add or bootcode; zpool
create, labelclear or a writable import; dd to a device; newfs; trim; a
read-write mount), then fail, so a run ends at its first write. geom reports
a drive as open (its Mode) when a mount, active swap or an imported pool is
on it, as FreeBSD does. The tables say, from README, FAQ and help, whether
da1 must be written (W) or never (N). The running system's drives, the stick
and the store are never written by name either, and no menu lists a drive
its command refuses.
Run: python3 -m unittest discover -s tests
"""

import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import GEOM  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "opn-zclone")
SH = shutil.which("dash") or "/bin/sh"
GIB = 1073741824

STANDINS = {
    "geom": GEOM,
    "sysctl": '[ "$2" = kern.disks ] && cat "$FX/disks"; [ "$2" = kern.hostuuid ] && echo 00000000-1111-4222-8333-0000000000a1; exit 0',
    "diskinfo": r'''case "$1" in -v) echo "$2"; printf '\tstand-in\t# Disk descr.\n' ;; -s) echo "SN-$2" ;;
  *) d="${1#/dev/}"; [ -f "$FX/size.$d" ] || exit 1; printf '%s\t512\t%s\t1\t0\t0\n' "$1" "$(cat "$FX/size.$d")" ;; esac''',
    "gpart": r'''case "$1" in
  show) if [ "$2" = -l ]; then f="$FX/labels.$3"; else f="$FX/types.$2"; fi; [ -f "$f" ] || exit 1; cat "$f" ;;
  list) [ -f "$FX/list.$2" ] || exit 1; cat "$FX/list.$2" ;;
  *) echo "gpart $*" >> "$FX/writes"; exit 1 ;; esac''',
    "glabel": 'cat "$FX/glabel"',
    "zdb": '[ "$1" = -l ] || [ "$1" = -lu ] || exit 1; f="$FX/zdb.${2#/dev/}"; [ -f "$f" ] || exit 2; cat "$f"',
    "zpool": r'''for a; do :; done
case "$1" in
  status) cat "$FX/status" ;;
  list) case "$*" in "list -H -o name") cat "$FX/pools" ;; *allocated*) echo 1610612736 ;; *altroot*) echo - ;;
    *) grep -qx "$a" "$FX/pools" || exit 1; echo "$a" ;; esac ;;
  get) grep -qx "$a" "$FX/pools" || exit 1; case "$*" in *bootfs*) echo "$a/ROOT/default" ;; *) echo 12 ;; esac ;;
  upgrade) printf 'FEAT DESCRIPTION\n-----\nlz4_compress\n     LZ4.\n' ;;
  import) [ $# -eq 1 ] && { cat "$FX/importable"; exit 0; }; case "$*" in *readonly=on*) exit 0 ;; esac
    echo "zpool $*" >> "$FX/writes"; exit 1 ;;
  export|scrub) exit 0 ;;
  *) echo "zpool $*" >> "$FX/writes"; exit 1 ;; esac''',
    "zfs": "exit 0",
    "mount": '[ $# -eq 0 ] && { cat "$FX/mounts"; exit 0; }; case "$*" in *"-o ro"*) exit 1 ;; esac; echo "mount $*" >> "$FX/writes"; exit 1',
    "umount": 'exit 0',
    "swapctl": 'echo "Device: 1024-blocks Used:"; cat "$FX/swaps"',
    "df": r'''for a; do p="$a"; done; case "$p" in "$STORE"*) d="$STOREDEV" ;; *) d=tmpfs ;; esac
printf 'Filesystem 1K Used Avail Cap Mounted\n%s 9 1 8 1%% /x\n' "$d"''',
    "dd": 'for a; do case "$a" in of=/dev/*) echo "dd $*" >> "$FX/writes"; exit 1 ;; esac; done; exit 1',
    "newfs": 'echo "newfs $*" >> "$FX/writes"; exit 1',
    "trim": 'echo "trim $*" >> "$FX/writes"; exit 1',
    "sha256": '[ "$1" = -q ] && shift; case "$1" in /dev/*) exit 1 ;; esac; sha256sum "$1" | cut -d" " -f1',
    "camcontrol": "exit 1", "hostname": "echo fw", "id": "echo 0", "logger": "exit 0", "sync": "exit 0",
    "stat": "wc -c < \"$3\"",
}
REAL = ("awk", "sed", "grep", "head", "tail", "cat", "tr", "wc", "date", "sort", "cut", "mkdir", "rm", "mv", "chmod", "cp", "tee",
        "du", "basename", "sleep", "printf", "find", "mktemp", "dirname", "rmdir", "sha256sum")

STOCK = (("efi", "efiboot0"), ("freebsd-boot", "gptboot0"), ("freebsd-swap", "swap0"), ("freebsd-zfs", "zfs0"))
CLONE = (("efi", "zclone-A-efi"), ("freebsd-boot", "zclone-A-boot"), ("freebsd-swap", "zclone-A-swap"), ("freebsd-zfs", "zclone-A"))

# kind: (partitions, pool on the last partition, extra lines for mounts, swaps, glabel, pools, status, importable)
KINDS = {
    "blank": ((), None, {}),
    "too small": ((), None, {"size": 8 * GIB}),
    "registered clone": (CLONE, ("zclone-A", "666"), {}),
    "unregistered clone": ((("freebsd-zfs", "zclone-U"),), ("zclone-U", "667"), {}),
    "store": ((("freebsd-ufs", "zclone-store"),), None, {}),
    "pool member": ((("freebsd-zfs", "tank0"),), ("tank", "710"),
                    {"glabel": "gpt/tank0  N/A  da1p1\n", "pools": "tank\n", "status": "\ttank  ONLINE\n\t  /dev/gpt/tank0  ONLINE  0 0 0\n"}),
    "exported pool": ((("freebsd-zfs", "tank0"),), ("tank", "711"), {"importable": "   pool: tank\n     id: 711\n config:\n\n\ttank  ONLINE\n\t  da1p1  ONLINE\n"}),
    "mounted": ((("freebsd-ufs", "data"),), None, {"glabel": "gpt/data  N/A  da1p1\n", "mounts": "/dev/gpt/data on /mnt/data (ufs, local)\n"}),
    "active swap": ((("freebsd-swap", "spare"),), None, {"glabel": "gpt/spare  N/A  da1p1\n", "swaps": "/dev/gpt/spare  524288  0\n"}),
    "old system": (STOCK, ("zroot", "480"), {"importable": "   pool: zroot\n     id: 480\n config:\n\n\tzroot  ONLINE\n\t  da1p4  ONLINE\n"}),
}

# What README, FAQ and help say of da1, per command: W must be written, N never.
# An old system on da1 carries the same stock labels as the running drive;
# /dev/gpt/ holds them for the running drive, so da1 is not open and may be
# taken (its name is asked first).
INSTALLED = {"create-clone": "WNNWNNWNNW", "create-store": "WWNWWNWNNW", "restore-bundle": "WNNWNNWNNW",
             "wipe-drive": "WWNWWNWNNW", "clear-drive": "WWNWWNWNNW", "refresh-clone": "NNWNNNNNNN"}
INSTALLER = {"rescue": "WNWWNNWNNW", "wipe-drive": "WWWWNNWNNW", "clear-drive": "WWWWNNWNNW"}
# The commands with a menu of drives to erase.
MENUS = ("rescue", "wipe-drive", "clear-drive", "create-clone", "create-store", "restore-bundle")


class ProtectedDrives(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for tool in REAL:
            os.symlink(shutil.which(tool), os.path.join(self.bin, tool))
        os.symlink(SH, os.path.join(self.bin, "dash"))
        for name, body in STANDINS.items():
            with open(os.path.join(self.bin, name), "w") as handle:
                handle.write("#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(self.bin, name), 0o755)
        with open(SCRIPT) as handle:
            text = handle.read()
        for old, new in (('STATE_DIR="/var/db/zclone"', 'STATE_DIR="$RUN/state"'), ('FSTAB="/etc/fstab"', 'FSTAB="$FX/fstab"'),
                         ('ALTROOT="/mnt/zclone" ', 'ALTROOT="$RUN/alt" '), ('STORE_MNT="/mnt/zclone-store"', 'STORE_MNT="$RUN/smnt"'),
                         ('OPNSENSE_VERSION_TOOL="/usr/local/sbin/opnsense-version"', 'OPNSENSE_VERSION_TOOL="$RUN/no"'),
                         ('MOUNTD_PIDFILE="/var/run/mountd.pid"', 'MOUNTD_PIDFILE="$RUN/mountd.pid"'),
                         ('STD_PATH="/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin"', 'STD_PATH="$BIN"'),
                         ('confirm_exact() {\n', 'confirm_exact() {\n\tprintf \'Type exactly "%s": (answered)\\n\' "$1"; return 0\n'),
                         ('wait_for_new_disk() {\n', 'wait_for_new_disk() {\n\treturn 1\n')):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.text = text

    def world(self, installer, kind):
        run = tempfile.mkdtemp(dir=self.tmp)
        fx = os.path.join(run, "fx")
        store = os.path.join(run, "store")
        bundle = os.path.join(store, "zclone-bundles", "OPNsense-1")
        for folder in (fx, os.path.join(run, "state"), bundle):
            os.makedirs(folder)
        files = {"manifest": "zclone_bundle=1\nbundle_format=1\nstream_file=s\nstream_encryption=none\nsource_pool=zroot\n"
                             "source_allocated_bytes=1610612736\nsource_sector_size=512\nesp_sectors=532480\nboot_sectors=1024\n"
                             "created_epoch=1\nsnapshot=bundle-1\n", "s": "stream\n", "esp.img": "e\n", "pmbr": "p\n", "gptzfsboot": "g\n"}
        for name, body in files.items():
            with open(os.path.join(bundle, name), "w") as handle:
                handle.write(body)
        sums = subprocess.run(["sha256sum"] + list(files), cwd=bundle, capture_output=True, text=True).stdout
        with open(os.path.join(bundle, "SHA256"), "w") as handle:
            handle.write(sums.replace("  ", " "))
        parts, pool, extra = KINDS[kind]
        out = {"disks": "da1 nda0\n", "size.da1": str(extra.get("size", 16 * GIB)), "glabel": "", "mounts": "", "swaps": "",
               "pools": "", "status": "", "importable": "", "fstab": "", "writes": ""}
        out["types.da1"] = out["labels.da1"] = "=>  40  9  da1  GPT  (16G)\n" if parts else None
        out["list.da1"] = "Geom name: da1\nProviders:\n" if parts else None
        for idx, (ptype, label) in enumerate(parts, 1):
            out["types.da1"] += "  40  9  %d  %s  (1M)\n" % (idx, ptype)
            out["labels.da1"] += "  40  9  %d  %s  (1M)\n" % (idx, label)
            out["list.da1"] += "%d. Name: da1p%d\n   rawuuid: uuid-%s\n   label: %s\n" % (idx, idx, label, label)
        if pool:
            out["zdb.da1p%d" % len(parts)] = "    name: '%s'\n    pool_guid: %s\n" % pool
        if kind == "registered clone":
            with open(os.path.join(run, "state", "registry"), "w") as handle:
                handle.write("zclone-A|uuid-zclone-A|666|SN-da1|17179869184|2026-12-01 10:00:00\n")
        if installer:
            out["disks"] = "da9 da8 da1\n"
            out["size.da9"], out["size.da8"] = str(4 * GIB), str(64 * GIB)
            out["types.da8"] = out["labels.da8"] = "=>  40  9  da8  GPT  (64G)\n  40  9  1  zclone-store  (64G)\n"
            out["glabel"] = "ufs/OPNsense_Install  N/A  da9s2a\ngpt/zclone-store  N/A  da8p1\n"
            out["mounts"] = "/dev/ufs/OPNsense_Install on / (ufs, local, read-only)\n/dev/gpt/zclone-store on /mnt (ufs, local, read-only)\n"
        else:
            out["size.nda0"] = str(20 * GIB)
            out["types.nda0"] = "=>  40  9  nda0  GPT  (20G)\n" + "".join("  40  532480  %d  %s  (1M)\n" % (i, t) for i, (t, _) in enumerate(STOCK, 1))
            out["labels.nda0"] = "=>  40  9  nda0  GPT  (20G)\n" + "".join("  40  9  %d  %s  (1M)\n" % (i, l) for i, (_, l) in enumerate(STOCK, 1))
            out["glabel"] = "".join("gpt/%s  N/A  nda0p%d\n" % (l, i) for i, (_, l) in enumerate(STOCK, 1))
            out["mounts"] = "zroot/ROOT/default on / (zfs, local)\n/dev/gpt/efiboot0 on /boot/efi (msdosfs, local)\n"
            out["swaps"] = "/dev/gpt/swap0  524288  0\n"
            out["pools"] = "zroot\n"
            out["status"] = "  pool: zroot\n state: ONLINE\nconfig:\n\n\tzroot  ONLINE\n\t  /dev/nda0p4  ONLINE  0 0 0\n"
            out["fstab"] = "/dev/gpt/efiboot0 /boot/efi msdosfs rw 2 2\n/dev/gpt/swap0 none swap sw 0 0\n"
        for key in ("glabel", "mounts", "swaps", "pools", "status", "importable"):
            out[key] += extra.get(key, "")
        for name, body in out.items():
            if body is not None:
                with open(os.path.join(fx, name), "w") as handle:
                    handle.write(body)
        script = os.path.join(store if installer else run, "opn-zclone")
        with open(script, "w") as handle:
            handle.write(self.text)
        return run, fx, store, script

    def run_one(self, installer, kind, command, name):
        run, fx, store, script = self.world(installer, kind)
        args = {"create-clone": ["zclone-N"], "restore-bundle": [store], "rescue": [store]}.get(command, [])
        env = {"PATH": self.bin, "FX": fx, "RUN": run, "BIN": self.bin, "STORE": store, "STOREDEV": "/dev/gpt/zclone-store"}
        done = subprocess.run(["dash", script, command] + args + ([name] if name else []), input="1\n1\n1\n1\n",
                              capture_output=True, text=True, env=env, timeout=60)
        with open(os.path.join(fx, "writes")) as handle:
            writes = handle.read()
        drives = set(re.findall(r"\b(n?da[0-9]+)(?:p[0-9]+)?\b", writes))
        if re.search(r"^zpool import .* 666 zclone-A$", writes, re.M):
            drives.add("da1")    # the registered clone's pool, imported by its GUID
        listed = re.findall(r"^\s+\d+\) (n?da[0-9]+) ", done.stdout + done.stderr, re.M)
        return drives, listed, done.stdout + done.stderr

    def run_all(self, cases):
        """Runs each (installer, kind, command, name) case, several at a time; returns their results in order."""
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 2)) as pool:
            return list(pool.map(lambda case: self.run_one(*case), cases))

    def test_every_kind_against_every_command_that_erases(self):
        cases, wants = [], []
        for installer, table in ((False, INSTALLED), (True, INSTALLER)):
            for command, row in table.items():
                for kind, want in zip(KINDS, row):
                    for name in ("da1", None) if command in MENUS else ("da1",):
                        cases.append((installer, kind, command, name))
                        wants.append(want)
        for (installer, kind, command, name), want, (drives, listed, text) in zip(cases, wants, self.run_all(cases)):
            label = "%s %s, da1 %s, %s: " % ("installer" if installer else "installed", command, kind, name or "from the list")
            self.assertLessEqual(drives, {"da1"}, label + text)
            if want == "W":
                self.assertEqual(drives, {"da1"}, label + text)
            else:
                self.assertEqual(drives, set(), label + text)
                if command in MENUS:
                    self.assertNotIn("da1", listed, label + text)

    def test_the_running_system_the_stick_and_the_store_are_never_written(self):
        cases = [(installer, "blank", command, name)
                 for installer, table, names in ((False, INSTALLED, ("nda0",)), (True, INSTALLER, ("da9", "da8")))
                 for command in table for name in names]
        for (installer, kind, command, name), (drives, listed, text) in zip(cases, self.run_all(cases)):
            protected = {"nda0"} if not installer else {"da9", "da8"}
            self.assertEqual(drives, set(), command + " " + name + ": " + text)
            self.assertFalse(set(listed) & protected, command + ": " + text)


if __name__ == "__main__":
    unittest.main()

# End of File #
