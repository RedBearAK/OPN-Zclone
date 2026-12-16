"""opn-zclone refresh-clone: a clone that shares no snapshot with the source is rebuilt.

Same method as test_zclone_bundle.py, whose harness this module uses, with
stand-ins for zfs, zpool and gpart that keep state: which pools are
imported, which pool is on partition 4 of each drive (fx/ondisk.DISK,
"GUID NAME"), and every snapshot with its GUID (fx/zsnaps, "NAME<tab>GUID",
in the order they were made). The stand-in send writes one record per
dataset and snapshot; the stand-in receive refuses a full stream into a
dataset that has snapshots ("destination has snapshots"), as zfs_receive_one
in libzfs does even with -F, and an incremental one whose base the dataset
lacks. A snapshot whose GUID the dataset already holds is skipped, as the
real receive skips it. Stops are made by the stand-ins: TERM to the whole
process group after the pool is created or exported, or a receive that
ends after some datasets.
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
from test_zclone_bundle import VERIFY_STAND_IN, ZcloneCase, write

DATASETS = ["zroot", "zroot/ROOT", "zroot/ROOT/default", "zroot/tmp", "zroot/var", "zroot/var/log"]
FSTAB = "/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0\tnone\tswap\tsw\t0\t0\n"
REGISTRY_B = "zclone-B|uuid-zclone-B|5550001112223334445|ident-B|15938355200|2026-10-12 09:30:00\n"
REGISTRY_C = "zclone-C|uuid-zclone-C|7770009998887776665|ident-C|250059350016|2026-12-02 14:00:00\n"
OLD_GUID = "4071825513"

ZPOOL = r'''echo "zpool $*" >> "$FX/zpool.log"
last=""; before=""; for a; do before="$last"; last="$a"; done
case "$1" in
  status) shift; [ "$1" = -P ] && shift
    if [ $# -ge 1 ]; then cat "$FX/status.$1"; else cat "$FX"/status.*; fi ;;
  list)
    case "$*" in
      "list -H -o name") cat "$FX/pools" ;;
      "list -H -o name "*) grep -qx "$last" "$FX/pools" || exit 1; echo "$last" ;;
      *allocated*) echo 5368709120 ;;
      *altroot*) echo /mnt/zclone ;;
    esac ;;
  get)
    case "$*" in
      *bootfs*) echo zroot/ROOT/default ;;
      *ashift*) echo 12 ;;
      *guid*) if [ "$last" = zroot ]; then echo 13071947318807324611; else cat "$FX"/ondisk.* 2>/dev/null | awk -v n="$last" '$2 == n { print $1 }'; fi ;;
    esac ;;
  set) ;;
  upgrade) printf 'FEAT DESCRIPTION\n-----\nasync_destroy   (read-only compatible)\n     Destroy.\nlz4_compress\n     LZ4.\nzstd_compress\n     zstd.\n' ;;
  import)
    found=""
    for f in "$FX"/ondisk.*; do [ -f "$f" ] && [ "$(cut -d' ' -f1 "$f")" = "$before" ] && found="$f"; done
    [ -n "$found" ] || { echo "cannot import '$before': no such pool available" >&2; exit 1; }
    force=0; ro=0
    case " $* " in *" -f "*) force=1 ;; esac
    case "$*" in *readonly=on*) ro=1 ;; esac
    case "$(cut -d' ' -f3 "$found")" in
      mmp) echo "cannot import '$last': pool is imported on host 'standby' (hostid=1a2b3c4d)." >&2; exit 1 ;;
      active) [ "$force" -eq 1 ] || { printf "cannot import '%s': pool was previously in use from another system.\nLast accessed by  (hostid=0) at Tue Oct  6 19:18:02 2026\nThe pool can be imported, use 'zpool import -f' to import the pool.\n" "$last" >&2; exit 1; } ;;
    esac
    echo "$last" >> "$FX/pools"; echo "$ro" > "$FX/ro.$last" ;;
  export)
    grep -vx "$2" "$FX/pools" > "$FX/pools.new"; mv "$FX/pools.new" "$FX/pools"
    if [ "$(cat "$FX/ro.$2" 2>/dev/null)" = 0 ]; then
      for f in "$FX"/ondisk.*; do [ "$(cut -d' ' -f2 "$f")" = "$2" ] && cut -d' ' -f1,2 "$f" > "$f.new" && mv "$f.new" "$f"; done
    fi
    [ -f "$FX/created" ] && [ "$(cat "$FX/stop_at")" = export ] && kill -TERM 0
    exit 0 ;;
  labelclear)
    disk="${last#/dev/}"; disk="${disk%p4}"
    if [ -f "$FX/ondisk.$disk" ]; then
      name="$(cut -d' ' -f2 "$FX/ondisk.$disk")"
      awk -F'\t' -v n="$name" 'index($1, n "@") != 1 && index($1, n "/") != 1' "$FX/zsnaps" > "$FX/zsnaps.new"; mv "$FX/zsnaps.new" "$FX/zsnaps"
      rm -f "$FX/ondisk.$disk"
    fi ;;
  create)
    disk="${last#/dev/}"; disk="${disk%p4}"
    guid=$(( $(cat "$FX/next_pool_guid") + 1 )); echo "$guid" > "$FX/next_pool_guid"
    awk -F'\t' -v n="$before" 'index($1, n "@") != 1 && index($1, n "/") != 1' "$FX/zsnaps" > "$FX/zsnaps.new"; mv "$FX/zsnaps.new" "$FX/zsnaps"
    echo "$guid $before" > "$FX/ondisk.$disk"
    echo "$before" >> "$FX/pools"
    : > "$FX/created"
    [ "$(cat "$FX/stop_at")" = create ] && kill -TERM 0
    exit 0 ;;
esac'''

ZFS = r'''echo "zfs $*" >> "$FX/zfs.log"
last=""; for a; do last="$a"; done
imported() { grep -qx "${1%%[/@]*}" "$FX/pools"; }
under() { awk -F'\t' -v d="$1" '{ ds = $1; sub(/@.*/, "", ds) } ds == d || index(ds, d "/") == 1' "$FX/zsnaps"; }
case "$1" in
  snapshot)
    sn="${last#*@}"
    grep -q "^$last	" "$FX/zsnaps" && { echo "cannot create snapshot '$last': dataset already exists" >&2; exit 1; }
    for ds in $(cat "$FX/datasets"); do
      guid=$(( $(cat "$FX/next_guid") + 1 )); echo "$guid" > "$FX/next_guid"
      printf '%s@%s\t%s\n' "$ds" "$sn" "$guid" >> "$FX/zsnaps"
    done ;;
  destroy)
    ds="${last%@*}"; sn="${last#*@}"
    awk -F'\t' -v d="$ds" -v s="$sn" '{ n = $1; sub(/@.*/, "", n); t = $1; sub(/^[^@]*@/, "", t) } !((n == d || index(n, d "/") == 1) && t == s)' "$FX/zsnaps" > "$FX/zsnaps.new"
    mv "$FX/zsnaps.new" "$FX/zsnaps" ;;
  list)
    imported "$last" || { echo "cannot open '$last': dataset does not exist" >&2; exit 1; }
    case "$*" in
      *"-o name,mounted"*) ;;
      # The source's datasets with their origin: fx/origins names the
      # clones ("DATASET<tab>ORIGIN"), as zfs promote leaves them; the rest have "-".
      *"-o name,origin"*) awk -F'\t' -v f="$FX/origins" 'BEGIN { while ((getline l < f) > 0) { split(l, p, "\t"); o[p[1]] = p[2] } }
                            { print $1 "\t" (($1 in o) ? o[$1] : "-") }' "$FX/datasets" ;;
      *"-o name,guid -t snapshot -r"*) under "$last" ;;
      *"-o name -t snapshot -r"*) under "$last" | cut -f1 ;;
      *"-d 1"*) awk -F'\t' -v d="$last" 'index($1, d "@") == 1 { print $1 }' "$FX/zsnaps" ;;
      *) awk -F'\t' -v n="$last" '$1 == n { print $1; f = 1 } END { exit !f }' "$FX/zsnaps" || exit 1 ;;
    esac ;;
  get) echo lz4 ;;
  send)
    to="${last#*@}"; from=""; prev=""
    for a; do [ "$prev" = -I ] && from="${a#*@}"; prev="$a"; done
    case "$*" in *-v*) printf 'full\tzroot@x\t1000\nsize\t1000\n' >&2; printf '01:02:03\t4096\tzroot@x\n' >&2 ;; esac
    awk -F'\t' -v to="$to" -v from="$from" -v dsfile="$FX/datasets" '
      BEGIN { while ((getline l < dsfile) > 0) order[++n] = l }
      { ds = $1; sub(/@.*/, "", ds); sn = $1; sub(/^[^@]*@/, "", sn); c[ds]++; nm[ds, c[ds]] = sn; gd[ds, c[ds]] = $2 }
      END {
        for (i = 1; i <= n; i++) {
          ds = order[i]; rel = substr(ds, 6); ti = 0; fi = 0
          for (j = 1; j <= c[ds]; j++) { if (nm[ds, j] == to) ti = j; if (from != "" && nm[ds, j] == from) fi = j }
          if (!ti) continue
          if (fi) { printf "DS\t%s\tINCR\t%s\n", rel, gd[ds, fi]; s = fi + 1 } else { printf "DS\t%s\tFULL\t0\n", rel; s = 1 }
          all = ""; for (j = 1; j <= ti; j++) all = all " " gd[ds, j] " "; printf "HAVE\t%s\t%s\n", rel, all
          for (j = s; j <= ti; j++) printf "SNAP\t%s@%s\t%s\n", rel, nm[ds, j], gd[ds, j]
        }
      }' "$FX/zsnaps"
    awk 'BEGIN { for (i = 0; i < 3000; i++) printf "FILL\tzfs stream block %d, %s\n", i, (i % 7 == 3 ? "odd" : (i % 11 == 5 ? "rare" : "even")) }' ;;
  receive)
    mode="$(cat "$FX/recv_mode")"; limit=""
    case "$mode" in partial:*) limit="${mode#partial:}" ;; esac
    imported "$last" || { cat > /dev/null; echo "cannot open '$last': dataset does not exist" >&2; exit 1; }
    # The whole state is read, changed in memory and written back at the
    # end, also after an error, so what was received before it stays.
    awk -F'\t' -v dest="$last" -v limit="$limit" -v f="$FX/zsnaps" '
      function dsof(name) { sub(/@.*/, "", name); return name }
      function snof(name) { sub(/^[^@]*@/, "", name); return name }
      function on(ds, g) { return (g in at) && !dead[at[g]] && dsof(nm[at[g]]) == ds }
      function anysnap(ds,  i) { for (i = 1; i <= n; i++) if (!dead[i] && dsof(nm[i]) == ds) return nm[i]; return "" }
      function under(ds) { return ds == dest || index(ds, dest "/") == 1 }
      BEGIN { while ((getline l < f) > 0) { split(l, p, "\t"); n++; nm[n] = p[1]; gd[n] = p[2] ""; at[gd[n]] = n }; close(f) }
      $1 == "DS" {
        if (limit != "" && done >= limit + 0) { print "cannot receive: stream ends unexpectedly" > "/dev/stderr"; bad = 1; exit 1 }
        done++; cur = dest $2; kind = $3; from = $4 ""; instream[cur] = 1; if (kind == "INCR") incr = 1
        if (kind == "FULL" && (e = anysnap(cur)) != "") { printf "cannot receive new filesystem stream: destination has snapshots (eg. %s)\nmust destroy them to overwrite it\n", e > "/dev/stderr"; bad = 1; exit 1 }
        next }
      $1 == "HAVE" {
        keep[cur] = $3
        if (kind != "INCR" || on(cur, from)) next
        if (!(from in at) || dead[at[from]] || !under(dsof(nm[at[from]]))) { printf "cannot receive incremental stream: most recent snapshot of %s does not match incremental source\n", cur > "/dev/stderr"; bad = 1; exit 1 }
        # The base sits on another dataset (zfs promote on one side): the
        # replication promotes back, so the source snapshots of this
        # dataset move here with their GUIDs.
        k = split($3, gs, " ")
        for (j = 1; j <= k; j++) if ((gs[j] in at) && !dead[at[gs[j]]] && under(dsof(nm[at[gs[j]]]))) nm[at[gs[j]]] = cur "@" snof(nm[at[gs[j]]])
        next }
      $1 == "SNAP" {
        g = $3 ""
        if (on(cur, g)) next
        n++; nm[n] = dest $2; gd[n] = g; at[g] = n
        next }
      END {
        # -F with an incremental -R package (recv_incremental_replication):
        # snapshots and datasets of the destination that the source no
        # longer has are destroyed.
        if (!bad && incr) for (i = 1; i <= n; i++) {
          ds = dsof(nm[i])
          if (under(ds) && (!(ds in instream) || index(keep[ds], " " gd[i] " ") == 0)) dead[i] = 1
        }
        printf "" > (f ".new")
        for (i = 1; i <= n; i++) if (!dead[i]) print nm[i] "\t" gd[i] > (f ".new")
        close(f ".new"); system("mv \"" f ".new\" \"" f "\"")
        if (bad) exit 1
      }' || exit 1
    ;;
esac
exit 0'''

GPART = r'''echo "gpart $*" >> "$FX/gpart.log"
case "$1 $2" in
  "show nda0") printf '=>  40  1000215136  %s  GPT  (477G)\n  40  532480  1  efi  (260M)\n  532520  1024  2  freebsd-boot  (512K)\n' "$2" ;;
  "show -l") [ -f "$FX/$3.labels" ] && cat "$FX/$3.labels" ;;
  list*) [ -f "$FX/$2.list" ] && cat "$FX/$2.list" ;;
esac
exit 0'''


class RebuildCase(ZcloneCase):
    """The running system (zroot on nda0) and clone drive da4, registered as zclone-A between B and C."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088))
        for name, body in (("zpool", ZPOOL), ("zfs", ZFS), ("gpart", GPART)):
            path = os.path.join(self.bin, name)
            write(path, "#!/bin/sh\n" + body + "\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        os.makedirs(os.path.join(self.fx, "altroot", "etc"))
        write(os.path.join(self.fx, "altroot", "etc", "fstab"), FSTAB)
        write(os.path.join(self.fx, "datasets"), "\n".join(DATASETS) + "\n")
        for name, value in (("next_guid", "500000"), ("next_pool_guid", "900000"), ("stop_at", "none"), ("zsnaps", ""),
                            ("zpool.log", ""), ("zfs.log", ""), ("gpart.log", "")):
            write(os.path.join(self.fx, name), value + ("\n" if value else ""))
        write(os.path.join(self.fx, "da4.labels"),
              "=>  40  125045344  da4  GPT  (60G)\n  40  532480  1  zclone-A-efi  (260M)\n"
              "  532520  1024  2  zclone-A-boot  (512K)\n  533544  16777216  3  zclone-A-swap  (8.0G)\n"
              "  17311744  107733640  4  zclone-A  (51G)\n")
        write(os.path.join(self.fx, "da4.list"),
              "".join("{0}. Name: da4p{0}\n   rawuuid: uuid-part{0}-da4\n".format(i) for i in (1, 2, 3))
              + "4. Name: da4p4\n   label: zclone-A\n   rawuuid: uuid-zclone-A\n")
        write(os.path.join(self.fx, "ondisk.da4"), OLD_GUID + " zclone-A\n")
        self.registry_before = (REGISTRY_B + "zclone-A|uuid-zclone-A|{}|ident-da4|64023257088|2026-09-20 10:00:00\n"
                                .format(OLD_GUID) + REGISTRY_C)
        write(os.path.join(self.state, "registry"), self.registry_before)
        self.guids = 1000

    # --- building the snapshots -------------------------------------------------

    def snap(self, name, datasets, guid=None):
        """Add snapshot NAME on each of DATASETS; GUID shared with the source when given."""
        lines = []
        for ds in datasets:
            self.guids += 7 if len(lines) % 3 else 13
            lines.append("{}@{}\t{}\n".format(ds, name, guid(ds) if guid else self.guids))
        with open(os.path.join(self.fx, "zsnaps"), "a") as handle:
            handle.write("".join(lines))

    def shared(self, name, on_clone=None):
        """Snapshot NAME on every source dataset and, with the same GUIDs, on the clone's (all or ON_CLONE)."""
        self.snap(name, DATASETS)
        source = dict(line.split("\t") for line in self.zsnaps() if line.startswith("zroot"))
        clone = [d.replace("zroot", "zclone-A", 1) for d in DATASETS]
        self.snap(name, on_clone or clone, guid=lambda ds: source[ds.replace("zclone-A", "zroot", 1) + "@" + name])

    # --- reading the state -------------------------------------------------------

    def read(self, name):
        with open(os.path.join(self.fx, name)) as handle:
            return handle.read()

    def zsnaps(self):
        return [line for line in self.read("zsnaps").splitlines() if line]

    def names(self, prefix):
        return sorted(line.split("\t")[0] for line in self.zsnaps() if line.startswith(prefix))

    def registry(self):
        with open(os.path.join(self.state, "registry")) as handle:
            return handle.read()

    def pending(self):
        return os.path.exists(os.path.join(self.state, "rebuild-zclone-A"))

    def imported(self):
        return [p for p in self.read("pools").splitlines() if p]

    def disk_guid(self):
        return self.read("ondisk.da4").split()[0]

    # --- running ------------------------------------------------------------------

    RUN = VERIFY_STAND_IN + 'disk_exists() { true; }; detect_source; cmd_run da4'

    def run_clone(self, answers):
        return self.harness(self.RUN, answers=answers)

    def cleanup(self):
        done = self.harness("detect_source; cmd_cleanup")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def assert_untouched(self, before_snaps):
        """Nothing changed: registry, the pool on the drive, the snapshots; nothing imported but zroot."""
        self.assertEqual(self.registry(), self.registry_before)
        self.assertEqual(self.disk_guid(), OLD_GUID)
        self.assertEqual(self.zsnaps(), before_snaps)
        self.assertEqual(self.imported(), ["zroot"])
        self.assertFalse(self.pending())
        log = self.read("zpool.log")
        self.assertIn("zpool import -o readonly=on -N -R", log)
        self.assertNotIn("labelclear", log)
        self.assertNotIn("create", log)
        self.assertNotIn("zfs snapshot", self.read("zfs.log"))

    def assert_rebuilt_and_copied(self, done, new_guid):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.disk_guid(), new_guid)
        self.assertEqual(self.registry(), self.registry_before.replace("|" + OLD_GUID + "|", "|" + new_guid + "|"))
        self.assertFalse(self.pending())
        self.assertEqual(self.imported(), ["zroot"])
        snap = done.stdout.split("now at @", 1)[1].split(" ", 1)[0]
        # A full -R copy holds every snapshot of the source; pruning then
        # treats both sides alike.
        self.assertEqual(self.names("zclone-A"), sorted(n.replace("zroot", "zclone-A", 1) for n in self.names("zroot")))
        for ds in DATASETS:
            self.assertIn(ds.replace("zroot", "zclone-A", 1) + "@" + snap, self.names("zclone-A"))
        sends = [line for line in self.read("zfs.log").splitlines() if line.startswith("zfs send")]
        self.assertNotIn("-I", sends[-1])
        with open(os.path.join(self.state, "state-zclone-A")) as handle:
            state = handle.read()
        self.assertIn("base_snapshot=none (full send)\n", state)
        self.assertIn("clone_pool_guid={}\n".format(new_guid), state)
        self.assertIn("(the pool on this drive was made anew)", done.stdout)
        # Only partition 4 of da4 was touched; the partition table stays.
        for line in self.read("zpool.log").splitlines():
            if " labelclear " in line or " create " in line:
                self.assertTrue(line.endswith(" /dev/da4p4"), line)
        gparts = self.read("gpart.log")
        for verb in ("destroy", "create", "add"):
            self.assertNotIn("gpart " + verb, gparts)


class NoSharedSnapshot(RebuildCase):
    """The clone holds snapshots, but none of them is still on the source (pruned or destroyed here)."""

    def setUp(self):
        super().setUp()
        self.shared("zclone-A-20261101031500")
        self.snap("2026-11-30-upgrade", ["zroot/ROOT/default"])
        self.snap("zclone-B-20261205041500", DATASETS)
        # The source no longer has the clone's snapshot.
        write(os.path.join(self.fx, "zsnaps"),
              "".join(line + "\n" for line in self.zsnaps() if not line.startswith("zroot") or "zclone-A-" not in line))
        self.before = self.zsnaps()

    def test_the_label_typed_rebuilds_the_pool_and_sends_a_full_copy(self):
        done = self.run_clone("zclone-A\n")
        self.assertIn("da4 (zclone-A) and zroot share no complete snapshot", done.stdout)
        self.assertIn("must be rebuilt from scratch", done.stdout)
        self.assertIn("REBUILD will ERASE the old copy on da4 first", done.stdout)
        self.assertIn("da4 is NOT BOOTABLE until this run has finished", done.stdout)
        self.assertIn('Type exactly "zclone-A"', done.stdout)
        self.assertNotIn('Type exactly "yes"', done.stdout)
        self.assert_rebuilt_and_copied(done, "900001")
        self.assertNotIn("zclone-A@zclone-A-20261101031500", self.names("zclone-A"))
        self.assertIn("zclone-A/ROOT/default@2026-11-30-upgrade", self.names("zclone-A"))

    def test_a_declined_rebuild_changes_nothing(self):
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("aborted by user", done.stderr)
        self.assert_untouched(self.before)

    def test_end_of_input_at_the_question_changes_nothing(self):
        done = self.run_clone("")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no input", done.stderr)
        self.assert_untouched(self.before)

    def test_ctrl_c_at_the_question_changes_nothing(self):
        out_path = os.path.join(self.tmp, "out")
        with open(out_path, "w") as out:
            proc = subprocess.Popen(["dash", "-c", '. "$1"; ' + self.RUN, "harness", self.library],
                                    stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT,
                                    env=self.env(), start_new_session=True)
            try:
                deadline = time.monotonic() + 20
                while "Type exactly" not in self.read_path(out_path) and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertIn('Type exactly "zclone-A"', self.read_path(out_path))
                os.killpg(proc.pid, signal.SIGINT)
                proc.wait(timeout=30)
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                proc.stdin.close()
        self.assertEqual(proc.returncode, 130, self.read_path(out_path))
        self.assertIn("INTERRUPTED (INT, exit 130)", self.read_path(out_path))
        self.assert_untouched(self.before)

    @staticmethod
    def read_path(path):
        with open(path) as handle:
            return handle.read()

    def stopped(self, where):
        write(os.path.join(self.fx, "stop_at"), where + "\n")
        proc = subprocess.run(["dash", "-c", '. "$1"; ' + self.RUN, "harness", self.library], input="zclone-A\n",
                              capture_output=True, text=True, env=self.env(), start_new_session=True, timeout=60)
        write(os.path.join(self.fx, "stop_at"), "none\n")
        os.remove(os.path.join(self.fx, "created"))
        self.assertEqual(proc.returncode, 143, proc.stdout + proc.stderr)
        self.assertIn("INTERRUPTED (TERM, exit 143)", proc.stdout)
        # The marker is there and the registry still names the old pool.
        self.assertTrue(self.pending())
        self.assertEqual(self.registry(), self.registry_before)
        self.assertNotIn("zfs snapshot", self.read("zfs.log"))
        return proc

    def test_stopped_after_the_new_pool_was_made_then_a_second_run(self):
        self.stopped("create")
        self.assertEqual(self.imported(), ["zroot"], "the stopped run left the new pool imported")
        done = self.run_clone("zclone-A\n")
        self.assertIn("An earlier rebuild of zclone-A on da4 did not finish", done.stdout)
        self.assert_rebuilt_and_copied(done, "900002")

    def test_stopped_after_the_new_pool_was_exported_then_a_second_run(self):
        self.stopped("export")
        self.assertEqual(self.imported(), ["zroot"])
        self.assertEqual(self.disk_guid(), "900001")
        done = self.run_clone("zclone-A\n")
        self.assertIn("An earlier rebuild of zclone-A on da4 did not finish", done.stdout)
        self.assert_rebuilt_and_copied(done, "900002")

    def test_stopped_during_the_full_receive_then_a_second_run(self):
        write(os.path.join(self.fx, "recv_mode"), "partial:2")
        failed = self.run_clone("zclone-A\n")
        self.assertEqual(failed.returncode, 1, failed.stdout + failed.stderr)
        self.assertIn("stream ends unexpectedly", failed.stderr)
        # The new pool is recorded; the copy holds two datasets of six.
        self.assertFalse(self.pending())
        self.assertIn("|900001|", self.registry())
        self.assertEqual(sorted({n.split("@")[0] for n in self.names("zclone-A")}), ["zclone-A", "zclone-A/ROOT"])
        self.assertEqual(self.imported(), ["zroot"], "the failed run left its pool imported")
        self.assertIn("exported zclone-A, which this run had imported", failed.stdout)
        write(os.path.join(self.fx, "recv_mode"), "ok")
        time.sleep(1.1)  # the snapshot name has a resolution of one second
        done = self.run_clone("zclone-A\n")
        self.assertIn("share no complete snapshot", done.stdout)
        self.assert_rebuilt_and_copied(done, "900002")

    def swapped(self, swap):
        """Run with SWAP (shell) done just after the label was typed, as if the drive on da4 was exchanged."""
        body = (VERIFY_STAND_IN + 'disk_exists() { true; }; detect_source; '
                'confirm_exact() { printf "Type exactly \\"%s\\": " "$1"; read -r ans || die "no input"; '
                '[ "$ans" = "$1" ] || die "aborted by user"; ' + swap + '; }; cmd_run da4')
        return self.harness(body, answers="zclone-A\n")

    def assert_swap_refused(self, done, ondisk):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da4 is no longer the drive that was checked (zclone-A, rawuuid uuid-zclone-A); nothing was changed",
                      done.stderr)
        self.assertEqual(self.registry(), self.registry_before)
        self.assertEqual(self.read("ondisk.da4"), ondisk)
        self.assertEqual(self.zsnaps(), self.before)
        self.assertEqual(self.imported(), ["zroot"])
        self.assertFalse(self.pending())
        self.assertNotIn("labelclear", self.read("zpool.log"))
        self.assertNotIn("create", self.read("zpool.log"))

    def test_another_registered_clone_swapped_in_at_the_question_is_not_erased(self):
        done = self.swapped('sed "s/zclone-A/zclone-B/g" "$FX/da4.labels" > "$FX/x" && mv "$FX/x" "$FX/da4.labels"; '
                            'sed "s/zclone-A/zclone-B/g" "$FX/da4.list" > "$FX/x" && mv "$FX/x" "$FX/da4.list"; '
                            'echo "5550001112223334445 zclone-B" > "$FX/ondisk.da4"')
        self.assert_swap_refused(done, "5550001112223334445 zclone-B\n")
        self.assertNotIn("zclone-B,", done.stderr)

    def test_an_unregistered_drive_swapped_in_at_the_question_is_not_erased(self):
        done = self.swapped('printf "=>  40  1000  da4  GPT  (1G)\\n  40  900  1  ms-basic-data  (1G)\\n" > "$FX/da4.labels"; '
                            'printf "1. Name: da4p1\\n   rawuuid: uuid-camera-card\\n" > "$FX/da4.list"; '
                            'rm -f "$FX/ondisk.da4"; echo "6660001 tank" > "$FX/ondisk.da4"')
        self.assert_swap_refused(done, "6660001 tank\n")

    def test_clone_cycle_itself_refuses_a_full_send_over_snapshots(self):
        done = self.harness(VERIFY_STAND_IN + "detect_source; clone_cycle da4 zclone-A " + OLD_GUID)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("holds snapshots but shares no complete snapshot with zroot", done.stderr)
        self.assertEqual(self.imported(), ["zroot"])
        self.assertEqual(self.zsnaps(), self.before)


class BootedClone(RebuildCase):
    """A clone that was booted: never exported, so its pool says it is in use by another system."""

    BE = "zclone-A/ROOT/default@2026-12-10-before-update"

    def setUp(self):
        super().setUp()
        write(os.path.join(self.fx, "ondisk.da4"), OLD_GUID + " zclone-A active\n")

    def test_it_is_imported_with_force_and_refreshed(self):
        self.shared("zclone-A-20261001031500")
        self.snap("2026-10-05-upgrade", ["zroot/ROOT/default"])
        # Made while it ran from the clone: a snapshot and a boot environment.
        self.snap("2026-10-06-booted", ["zclone-A/ROOT/default", "zclone-A/var/log"])
        self.snap("2026-10-06-be", ["zclone-A/ROOT/booted-be"])
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.count("Note: zclone-A has been booted and was never exported, so it is imported with -f"), 1)
        self.assertLess(done.stdout.index("has been booted"), done.stdout.index('Type exactly "yes"'))
        imports = [line for line in self.read("zpool.log").splitlines() if line.startswith("zpool import")]
        self.assertEqual([("-f" in line.split(), "readonly=on" in line) for line in imports],
                         [(False, True), (True, True), (False, False), (True, False)])
        sends = [line for line in self.read("zfs.log").splitlines() if line.startswith("zfs send")]
        self.assertIn("-I zroot@zclone-A-20261001031500 ", sends[-1])
        clone = self.names("zclone-A")
        self.assertIn("zclone-A/ROOT/default@2026-10-05-upgrade", clone)
        for gone in ("2026-10-06-booted", "2026-10-06-be", "booted-be"):
            self.assertFalse([n for n in clone if gone in n], gone)
        self.assertEqual(clone, sorted(n.replace("zroot", "zclone-A", 1) for n in self.names("zroot")))
        # The refresh exported it read-write, so it is no longer marked in use.
        self.assertEqual(self.read("ondisk.da4").split(), [OLD_GUID, "zclone-A"])
        self.assertEqual(self.imported(), ["zroot"])

    def test_without_a_shared_snapshot_it_is_rebuilt(self):
        self.snap("zclone-A-20261001031500", [d.replace("zroot", "zclone-A", 1) for d in DATASETS])
        done = self.run_clone("zclone-A\n")
        self.assertIn("has been booted", done.stdout)
        self.assertIn("share no complete snapshot", done.stdout)
        self.assert_rebuilt_and_copied(done, "900001")

    def test_a_pool_active_on_another_host_is_still_refused(self):
        write(os.path.join(self.fx, "ondisk.da4"), OLD_GUID + " zclone-A mmp\n")
        self.shared("zclone-A-20261001031500")
        before = self.zsnaps()
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("pool is imported on host 'standby'", done.stderr)
        self.assertIn("cannot import pool zclone-A", done.stderr)
        self.assertNotIn(" -f ", self.read("zpool.log"))
        self.assertEqual(self.imported(), ["zroot"])
        self.assertEqual(self.zsnaps(), before)


class SameNameOtherGuid(RebuildCase):
    """A snapshot name on both sides is not enough: the GUIDs must match too."""

    def clone_datasets(self):
        return [d.replace("zroot", "zclone-A", 1) for d in DATASETS]

    def test_the_same_name_with_other_guids_is_rebuilt(self):
        self.snap("zclone-A-20261205041500", DATASETS)
        self.snap("zclone-A-20261205041500", self.clone_datasets())
        done = self.run_clone("zclone-A\n")
        self.assertIn("share no complete snapshot", done.stdout)
        self.assert_rebuilt_and_copied(done, "900001")

    def test_an_older_truly_shared_snapshot_is_the_base(self):
        self.shared("zclone-A-20261128231500")
        self.snap("zclone-A-20261205041500", DATASETS)
        self.snap("zclone-A-20261205041500", self.clone_datasets())
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("share no complete snapshot", done.stdout)
        sends = [line for line in self.read("zfs.log").splitlines() if line.startswith("zfs send")]
        self.assertIn("-I zroot@zclone-A-20261128231500 ", sends[-1])


class Promoted(RebuildCase):
    """A boot environment activated (zfs promote) on one side moves label snapshots to another dataset."""

    BASE = "zclone-A-20261205041500"

    def setUp(self):
        super().setUp()
        self.shared(self.BASE)
        self.shared("2026-12-08-upgrade", on_clone=["zclone-A/ROOT/default"])
        # shared() puts the upgrade snapshot on every source dataset; keep it on ROOT/default only.
        write(os.path.join(self.fx, "zsnaps"), "".join(
            line + "\n" for line in self.zsnaps()
            if "@2026-12-08-upgrade" not in line or line.split("@")[0] in ("zroot/ROOT/default", "zclone-A/ROOT/default")))

    def move(self, old, new, *names):
        """What zfs promote does: snapshots NAMES of dataset OLD now belong to NEW, GUIDs kept."""
        lines = []
        for line in self.zsnaps():
            name, guid = line.split("\t")
            dataset, snap = name.split("@")
            if dataset == old and snap in names:
                name = new + "@" + snap
            lines.append(name + "\t" + guid + "\n")
        write(os.path.join(self.fx, "zsnaps"), "".join(lines))

    def assert_incremental(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("share no complete snapshot", done.stdout)
        self.assertEqual(done.stdout.count("Type exactly"), 1)
        self.assertIn('Type exactly "yes"', done.stdout)
        self.assertNotIn("labelclear", self.read("zpool.log"))
        sends = [line for line in self.read("zfs.log").splitlines() if line.startswith("zfs send")]
        self.assertIn("-I zroot@{} ".format(self.BASE), sends[-1])
        self.assertEqual(self.names("zclone-A"), sorted(n.replace("zroot", "zclone-A", 1) for n in self.names("zroot")))

    def test_promoted_on_the_clone(self):
        self.move("zclone-A/ROOT/default", "zclone-A/ROOT/newbe", self.BASE, "2026-12-08-upgrade")
        self.snap("2026-12-10-booted", ["zclone-A/ROOT/newbe"])
        done = self.run_clone("yes\n")
        self.assert_incremental(done)
        self.assertFalse([n for n in self.names("zclone-A") if "newbe" in n or "booted" in n])
        self.assertIn("zclone-A/ROOT/default@" + self.BASE, self.names("zclone-A"))

    def test_promoted_on_the_source(self):
        self.move("zroot/ROOT/default", "zroot/ROOT/newbe", self.BASE, "2026-12-08-upgrade")
        # A replication stream sends an origin before its clones.
        order = ["zroot", "zroot/ROOT", "zroot/ROOT/newbe", "zroot/ROOT/default", "zroot/tmp", "zroot/var", "zroot/var/log"]
        write(os.path.join(self.fx, "datasets"), "\n".join(order) + "\n")
        write(os.path.join(self.fx, "origins"), "zroot/ROOT/default\tzroot/ROOT/newbe@2026-12-08-upgrade\n")
        done = self.run_clone("yes\n")
        self.assert_incremental(done)
        self.assertIn("zclone-A/ROOT/newbe@" + self.BASE, self.names("zclone-A"))


class LongGuids(RebuildCase):
    """GUIDs are 64-bit: two that differ in the last digit only are equal as doubles, not as GUIDs."""

    def test_a_guid_one_off_in_the_last_digit_is_not_shared(self):
        name = "zclone-A-20261205041500"
        lines = []
        for number, dataset in enumerate(DATASETS):
            guid = "1464047176428855{}".format(7099 + 7 * number)
            clone_guid = str(int(guid) - 1) if dataset == "zroot/var" else guid
            lines.append("{}@{}\t{}\n{}@{}\t{}\n".format(dataset, name, guid,
                                                       dataset.replace("zroot", "zclone-A", 1), name, clone_guid))
        write(os.path.join(self.fx, "zsnaps"), "".join(lines))
        before = self.zsnaps()
        done = self.run_clone("no\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("share no complete snapshot", done.stdout)
        self.assertEqual(self.zsnaps(), before)


class OtherDrivesMarker(RebuildCase):
    """A rebuild marker left for this label by another drive (its rawuuid) is not this drive's."""

    def test_it_is_removed_and_the_refresh_is_normal(self):
        marker = os.path.join(self.state, "rebuild-zclone-A")
        write(marker, "rawuuid=uuid-retired-drive\nstarted=2026-11-02 10:00:00\n")
        self.shared("zclone-A-20261205041500")
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("did not finish", done.stdout)
        self.assertIn("left by a rebuild of another drive labelled zclone-A", done.stdout)
        self.assertFalse(os.path.exists(marker))
        self.assertNotIn("labelclear", self.read("zpool.log"))


class RegistryRewrite(RebuildCase):
    """registry_set_guid changes one entry or nothing."""

    def refused(self, label, uuid):
        done = self.harness("registry_set_guid {} {} 123456789; echo changed".format(label, uuid))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn("changed", done.stdout)
        self.assertIn("not found exactly once", done.stderr)
        self.assertFalse([f for f in os.listdir(self.state) if f.startswith(".registry-new")])
        return done

    def test_a_missing_entry_leaves_the_registry_unchanged(self):
        self.refused("zclone-Q", "uuid-zclone-Q")
        self.assertEqual(self.registry(), self.registry_before)

    def test_an_entry_there_twice_leaves_the_registry_unchanged(self):
        doubled = self.registry_before + "zclone-A|uuid-zclone-A|{}|ident-da4|64023257088|2026-12-01 09:00:00\n".format(OLD_GUID)
        write(os.path.join(self.state, "registry"), doubled)
        self.refused("zclone-A", "uuid-zclone-A")
        self.assertEqual(self.registry(), doubled)

    def test_the_entry_with_another_rawuuid_is_not_changed(self):
        self.refused("zclone-A", "uuid-other-drive")
        self.assertEqual(self.registry(), self.registry_before)


class RegisterStopped(RebuildCase):
    """create-clone stopped between zpool create and its export."""

    def test_the_new_pool_is_exported(self):
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088), da5=(512, 250059350016))
        write(os.path.join(self.fx, "da5.list"), "4. Name: da5p4\n   label: zclone-D\n   rawuuid: uuid-zclone-D\n")
        write(os.path.join(self.fx, "stop_at"), "create\n")
        done = subprocess.run(["dash", "-c", '. "$1"; disk_exists() { true; }; detect_source; cmd_register zclone-D da5',
                               "harness", self.library], input="zclone-D\n", capture_output=True, text=True,
                              env=self.env(), start_new_session=True, timeout=60)
        self.assertEqual(done.returncode, 143, done.stdout + done.stderr)
        self.assertIn("exported zclone-D, which this run had imported", done.stdout)
        self.assertEqual(self.imported(), ["zroot"])
        self.assertEqual(self.registry(), self.registry_before)


class ChildSnapshotsOnly(RebuildCase):
    """The clone's top dataset has no snapshot; a child dataset has one."""

    def setUp(self):
        super().setUp()
        self.snap("2026-10-02-before-upgrade", ["zclone-A/ROOT/default"])
        self.snap("zclone-A-20261210120000", DATASETS)

    def test_it_is_rebuilt(self):
        done = self.run_clone("zclone-A\n")
        self.assertIn("share no complete snapshot", done.stdout)
        self.assert_rebuilt_and_copied(done, "900001")


class Unchanged(RebuildCase):
    """The first copy and the incremental refresh ask "yes" as before and recreate nothing."""

    def assert_plain_run(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('Type exactly "yes"', done.stdout)
        self.assertEqual(done.stdout.count("Type exactly"), 1)
        self.assertNotIn("share no complete snapshot", done.stdout)
        self.assertNotIn("REBUILD", done.stdout)
        log = self.read("zpool.log")
        self.assertNotIn("labelclear", log)
        self.assertNotIn("create", log)
        self.assertEqual(self.registry(), self.registry_before)
        self.assertEqual(self.disk_guid(), OLD_GUID)
        self.assertEqual(self.imported(), ["zroot"])

    def sends(self):
        return [line for line in self.read("zfs.log").splitlines() if line.startswith("zfs send")]

    def test_the_first_copy_into_an_empty_pool(self):
        done = self.run_clone("yes\n")
        self.assert_plain_run(done)
        self.assertIn("(first run for this drive)", done.stdout)
        self.assertNotIn("-I", self.sends()[-1])
        self.assertEqual(len(self.names("zclone-A")), len(DATASETS))

    def test_the_incremental_refresh(self):
        self.shared("zclone-A-20261128231500")
        self.shared("zclone-A-20261205041500")
        self.snap("2026-12-08-upgrade", ["zroot/ROOT/default"])
        done = self.run_clone("yes\n")
        self.assert_plain_run(done)
        self.assertIn("-I zroot@zclone-A-20261205041500 ", self.sends()[-1])
        self.assertIn("Incremental send from @zclone-A-20261205041500", done.stdout)
        self.assertIn("zclone-A/ROOT/default@2026-12-08-upgrade", self.names("zclone-A"))

    def test_a_newer_snapshot_on_some_datasets_only_is_not_the_base(self):
        """A refresh that stopped part-way left its snapshot on the clone's first datasets only."""
        self.shared("zclone-A-20261128231500")
        self.shared("zclone-A-20261205041500", on_clone=["zclone-A", "zclone-A/ROOT"])
        done = self.run_clone("yes\n")
        self.assert_plain_run(done)
        self.assertIn("-I zroot@zclone-A-20261128231500 ", self.sends()[-1])


if __name__ == "__main__":
    unittest.main()

# End of File #
