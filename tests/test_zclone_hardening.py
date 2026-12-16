"""opn-zclone: checks hardened after a review of the whole program.

Keep counts, labels, store paths, extra arguments, bundle ownership,
the registry writer, one-shot snapshots left by a power cut and the
other fixes of that round. Same method as test_zclone_bundle.py, whose
stand-ins and harness this module uses: the script runs in dash against
stand-ins for the FreeBSD tools; none of them touches a device.
Run: python3 -m unittest discover -s tests
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import HOST_UUID, OTHER_UUID, SCRIPT, SH as SH_PATH, ZcloneCase, write
from test_zclone_rebuild import DATASETS, RebuildCase
from test_zclone_stages import PLAIN_FSTAB, BundleStore
from test_zclone_install import InstallCase
from test_zclone_rescue import IMPORTABLE_OLD, OLD_POOL_GUID, PrimaryCase


class StoreCase(ZcloneCase):
    """A store directory with bundles of this system and of another, and one unfinished write."""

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
                  "zclone_bundle=1\nbundle_format=1\ncreated_epoch={}\nhostname={}\ngroup={}\n"
                  "stream_file=stream.zfs\nstream_bytes=10\nmin_restore_bytes=1\nstream_encryption=none\n".format(
                      epoch, name.split("-")[0], group))
            write(os.path.join(folder, "stream.zfs"), "old stream " + name + "\n")
            write(os.path.join(folder, "SHA256"), "")
        self.unfinished = os.path.join(self.bundles, "fw-20261124T075959Z")
        os.makedirs(self.unfinished)
        write(os.path.join(self.unfinished, "manifest"),
              "zclone_bundle=1\nbundle_format=1\ncreated_epoch=1763971199\nhostname=fw\ngroup={}\n"
              "stream_file=stream.zfs\nstream_encryption=none\n".format(HOST_UUID))
        self.before = sorted(os.listdir(self.bundles))

    def new_bundles(self):
        return sorted(set(os.listdir(self.bundles)) - set(self.before))


class KeepCounts(StoreCase):
    """One check for --keep, set-keep, prune-bundles and the store's policy: 1 to 9999."""

    BAD = ("00", "0", "007", "99999999999999999999", "12345", "3x", "-2")

    def mine_left(self):
        return sorted(n for n in os.listdir(self.bundles) if n.startswith("fw-"))

    def test_prune_bundles_refuses_a_bad_count_and_removes_nothing(self):
        for count in self.BAD:
            done = self.run_zclone("prune-bundles", self.store, count)
            self.assertNotEqual(done.returncode, 0, count + ": " + done.stdout + done.stderr)
            self.assertEqual(sorted(os.listdir(self.bundles)), self.before, count)
            self.assertNotIn("Pruning", done.stdout, count)

    def test_a_bad_policy_value_prunes_nothing(self):
        for value in ("00", "99999999999999999999", "2 ", "0002"):
            write(os.path.join(self.bundles, "policy"), "keep={}\n".format(value))
            pruned = self.run_zclone("prune-bundles", self.store)
            self.assertEqual(pruned.returncode, 1, value + ": " + pruned.stdout + pruned.stderr)
            self.assertIn("not a whole number from 1 to 9999", pruned.stderr, value)
            self.assertEqual(sorted(os.listdir(self.bundles)), sorted(self.before + ["policy"]), value)

    def test_create_bundle_with_a_bad_policy_warns_and_keeps_every_bundle(self):
        write(os.path.join(self.bundles, "policy"), "keep=000\n")
        done = self.run_zclone("create-bundle", self.store)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("keep='000'", done.stdout)
        self.assertNotIn("Pruning", done.stdout)
        self.assertEqual(len(self.new_bundles()), 2)  # the new bundle and the policy file

    def test_set_keep_and_create_bundle_refuse_a_bad_count(self):
        for count in ("0000", "10000", "18446744073709551617"):
            done = self.run_zclone("set-keep", count, self.store)
            self.assertNotEqual(done.returncode, 0, count)
            self.assertFalse(os.path.exists(os.path.join(self.bundles, "policy")), count)
            done = self.run_zclone("create-bundle", self.store, "--keep", count)
            self.assertNotEqual(done.returncode, 0, count)
            self.assertIn("1 to 9999", done.stderr, count)
            self.assertEqual(sorted(os.listdir(self.bundles)), self.before, count)

    def test_the_loop_removes_nothing_when_its_test_cannot_be_made(self):
        """With the count check out of the way, a count test(1) cannot compare must not remove a bundle."""
        for count in ("99999999999999999999", "two", ""):
            done = self.harness('keep_count_ok() {{ return 0; }}; STOREDIR="{}"; prune_my_bundles "{}"'.format(
                self.bundles, count))
            self.assertEqual(sorted(os.listdir(self.bundles)), self.before, count + ": " + done.stdout + done.stderr)
            self.assertNotIn("Pruning", done.stdout, count)

    def test_a_good_count_still_prunes_the_oldest(self):
        done = self.run_zclone("prune-bundles", self.store, "1")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mine_left(), ["fw-20261119T224107Z", "fw-20261124T075959Z"])
        self.assertIn("other-20261001T000000Z", os.listdir(self.bundles))


class RegistryCase(ZcloneCase):
    """A registry of three clones."""

    REGISTRY = ("zclone-A|uuid-a|111|ident-a|64023257088|2026-11-02 03:15:00\n"
                "zclone-spare1|uuid-s|222|ident-s|32023257088|2026-11-19 22:41:07\n"
                "zclone-B|uuid-b|333|ident-b|250059350016|2026-10-09 12:00:00\n")

    def setUp(self):
        super().setUp()
        self.registry = os.path.join(self.state, "registry")
        write(self.registry, self.REGISTRY)


class Labels(RegistryCase):
    """valid_label by text, forget-clone's argument checked, registry and snapshots compared exactly."""

    def test_valid_label_takes_letters_and_digits_only(self):
        good = ("zclone-A", "zclone-spare1", "zclone-ABCDEFGHIJKLMNOP", "zclone-7")
        bad = ("zclone-", "zclone-.*", "zclone-a b", "zclone-ABCDEFGHIJKLMNOPQ", "zclone-[AB]", "zclone-A|x",
               "zclone-\u00e9", "Zclone-A", "zclone-A-efi", "xzclone-A", "zclone-*")
        for label in good + bad:
            done = subprocess_label(self, label)
            self.assertEqual(done, "yes" if label in good else "no", label)

    def test_forget_clone_refuses_a_pattern_and_keeps_the_registry(self):
        for label in ("zclone-.*", "zclone-[AB]", "zclone-A.*"):
            done = subprocess.run(["dash", self.script, "forget-clone", label], capture_output=True, text=True,
                                  input=label + "\n", env=self.env(), timeout=60)
            self.assertEqual(done.returncode, 1, label + ": " + done.stdout + done.stderr)
            self.assertIn("not a clone label", done.stderr, label)
            with open(self.registry) as handle:
                self.assertEqual(handle.read(), self.REGISTRY, label)

    def test_registry_lookup_compares_the_whole_label(self):
        done = self.harness('REGISTRY="{}"; registry_lookup zclone-spare && echo found; registry_lookup "zclone-." && echo found; '
                            'registry_lookup zclone-B | cut -d"|" -f3'.format(self.registry))
        self.assertEqual(done.stdout, "333\n", done.stderr)

    def test_only_the_labels_own_snapshots_are_pruned(self):
        write(os.path.join(self.fx, "snaps"), "\n".join([
            "zroot@zclone-A-20261102031500", "zroot@zclone-A-20261119224107", "zroot@zclone-A-20261009120000",
            "zroot@zclone-AB-20261001000000", "zroot@zclone-A-manual", "zroot@zclone-A-", "zroot@2026-11-01-be",
            "zroot@zclone-A-20261124075959x", "zroot@zclone-A-20260901000000"]) + "\n")
        stub = os.path.join(self.bin, "zfs")
        with open(stub) as handle:
            body = handle.read()
        write(stub, body.replace('case "$1" in', 'case "$1" in\n  list) [ "$2" = -H ] && { cat "$FX/snaps"; exit 0; } ;;', 1))
        done = self.harness("prune_snapshots zroot zclone-A")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(os.path.join(self.fx, "snaps")) as handle:
            left = handle.read().split()
        self.assertEqual(sorted(left), sorted([
            "zroot@zclone-A-20261102031500", "zroot@zclone-A-20261119224107",
            "zroot@zclone-AB-20261001000000", "zroot@zclone-A-manual", "zroot@zclone-A-", "zroot@2026-11-01-be",
            "zroot@zclone-A-20261124075959x"]))


# A disk that fills while a temporary file is written: a stand-in for the
# tools a writer uses, which writes only the first line and fails when its
# output is a file whose name holds MARK (found through /proc, so Linux only).
FULL_DISK = r'''#!/bin/sh
case "$(READLINK /proc/$$/fd/1 2>/dev/null)" in
  *MARK*) "REAL" "$@" | HEAD -n 1; exit 1 ;;
esac
exec "REAL" "$@"
'''


def fill_disk_for(case, mark, tools=("awk", "grep", "cat")):
    for tool in tools:
        path = os.path.join(case.bin, tool)
        real = os.path.realpath(path)
        os.remove(path)
        write(path, FULL_DISK.replace("MARK", mark).replace("REAL", real).replace(
            "READLINK", shutil.which("readlink")).replace("HEAD", shutil.which("head")))
        os.chmod(path, 0o755)


class OneWriter(RegistryCase):
    """The registry and the store's policy are written whole, checked and renamed; a failed write stops."""

    def test_a_failed_registry_write_keeps_the_old_registry_and_stops(self):
        fill_disk_for(self, "registry")
        for body in ('registry_write remove zclone-spare1', 'registry_write add "zclone-C|u|4|i|5|now"',
                     'registry_write guid zclone-B uuid-b 999'):
            done = self.harness('REGISTRY="{}"; {}; echo went on'.format(self.registry, body))
            self.assertEqual(done.returncode, 1, body + ": " + done.stdout + done.stderr)
            self.assertNotIn("went on", done.stdout, body)
            self.assertIn("left as it was", done.stderr, body)
            with open(self.registry) as handle:
                self.assertEqual(handle.read(), self.REGISTRY, body)
            self.assertEqual([f for f in os.listdir(self.state) if f.startswith(".")], [], body)

    def test_forget_clone_on_a_full_disk_keeps_the_registry(self):
        fill_disk_for(self, "registry")
        done = subprocess.run(["dash", self.script, "forget-clone", "zclone-B"], capture_output=True, text=True,
                              input="zclone-B\n", env=self.env(), timeout=60)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        with open(self.registry) as handle:
            self.assertEqual(handle.read(), self.REGISTRY)

    def test_the_writer_changes_one_entry(self):
        done = self.harness('REGISTRY="{}"; registry_write remove zclone-spare1; '
                            'registry_write add "zclone-C|uuid-c|444|ident-c|16000000000|2026-12-16 01:02:03"; '
                            'registry_write guid zclone-B uuid-b 999'.format(self.registry))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(self.registry) as handle:
            self.assertEqual(handle.read(), self.REGISTRY.replace(
                "zclone-spare1|uuid-s|222|ident-s|32023257088|2026-11-19 22:41:07\n", "").replace("|333|", "|999|")
                + "zclone-C|uuid-c|444|ident-c|16000000000|2026-12-16 01:02:03\n")

    def test_a_failed_policy_write_keeps_the_old_policy_and_stops(self):
        store = os.path.join(self.tmp, "store", "zclone-bundles")
        os.makedirs(store)
        policy = "other=7\nkeep=3\nlast=x\n"
        write(os.path.join(store, "policy"), policy)
        fill_disk_for(self, "policy.tmp")
        done = self.run_zclone("set-keep", "5", os.path.join(self.tmp, "store"))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        with open(os.path.join(store, "policy")) as handle:
            self.assertEqual(handle.read(), policy)
        self.assertFalse(os.path.exists(os.path.join(store, "policy.tmp")))


class CleanupSettles(StoreCase):
    """A cleanup step that fails for a moment after a stop is tried again, and says what it waits for."""

    def flaky_destroy(self, failures):
        stub = os.path.join(self.bin, "zfs")
        with open(stub) as handle:
            body = handle.read()
        write(os.path.join(self.fx, "destroy_failures"), str(failures))
        write(stub, body.replace('case "$1" in', '''n="$(cat "$FX/destroy_failures")"
if [ "$1" = destroy ] && [ "$n" -gt 0 ]; then echo $((n - 1)) > "$FX/destroy_failures"; echo "dataset is busy" >&2; exit 1; fi
case "$1" in''', 1))

    def test_the_one_shot_snapshot_of_a_failed_bundle_is_removed_once_free(self):
        self.flaky_destroy(3)
        write(os.path.join(self.fx, "send_mode"), "fail")
        done = self.run_zclone("create-bundle", self.store, "--keep", "4")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Waiting up to 15 s for snapshot 'zroot@bundle-", done.stdout)
        with open(os.path.join(self.fx, "snaps")) as handle:
            self.assertEqual(handle.read().strip(), "", "the one-shot snapshot was left")
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before)

    def test_settle_gives_up_after_its_time_and_returns_failure(self):
        done = self.harness('SETTLE_SECONDS=2; n=0; busy() { n=$((n + 1)); return 1; }; '
                            'settle "the thing" busy || echo "gave up after $n tries"')
        self.assertIn("Waiting up to 2 s for the thing", done.stdout)
        self.assertIn("gave up after 3 tries", done.stdout)


class BundleOwner(StoreCase):
    """The hostname rule of bundle_is_mine holds only for manifests without a group key."""

    def add(self, name, epoch, lines):
        folder = os.path.join(self.bundles, name)
        os.makedirs(folder)
        write(os.path.join(folder, "manifest"), "zclone_bundle=1\nbundle_format=1\ncreated_epoch={}\n{}"
              "stream_file=stream.zfs\nstream_bytes=10\nmin_restore_bytes=1\nstream_encryption=none\n".format(
                  epoch, lines))
        write(os.path.join(folder, "SHA256"), "")

    def test_another_system_of_the_same_name_is_not_mine(self):
        # Same hostname, another group (a second firewall also called fw), the
        # hostname form of a group written as a key by a system without a host
        # UUID, and that form for another name.
        self.add("fw-20260801T000000Z", 1754006400, "hostname=fw\ngroup={}\n".format(OTHER_UUID))
        self.add("fw-20260702T101010Z", 1751451010, "hostname=fw\ngroup=host:fw\n")
        self.add("fw-20260703T000000Z", 1751500800, "hostname=fw\ngroup=host:elsewhere\n")
        # A bundle from before group keys, of this hostname, is mine; one of another hostname is not.
        self.add("fw-20260601T000000Z", 1748736000, "hostname=fw\n")
        self.add("edge-20260501T000000Z", 1746057600, "hostname=edge\n")
        done = self.harness('STOREDIR="{}"; my_bundles'.format(self.bundles))
        mine = [os.path.basename(line) for line in done.stdout.split()]
        self.assertEqual(mine, ["fw-20261119T224107Z", "fw-20261102T031500Z", "fw-20261009T120000Z",
                                "fw-20260601T000000Z"], done.stderr)
        pruned = self.run_zclone("prune-bundles", self.store, "1")
        self.assertEqual(pruned.returncode, 0, pruned.stdout + pruned.stderr)
        for kept in ("fw-20260801T000000Z", "fw-20260702T101010Z", "fw-20260703T000000Z", "edge-20260501T000000Z", "other-20261001T000000Z"):
            self.assertIn(kept, os.listdir(self.bundles))
        self.assertNotIn("fw-20260601T000000Z", os.listdir(self.bundles))


class ExtraArguments(ZcloneCase):
    """Every command refuses arguments beyond those its Usage line names, the same way, before anything runs."""

    TAKES = {  # command: the most arguments it takes, as written in a valid call
        "create-clone": ["zclone-A", "da4"], "refresh-clone": ["da4"], "verify-clone": ["da4"],
        "forget-clone": ["--clear", "zclone-A"], "create-primary": ["da4"], "cleanup-clone": [],
        "create-bundle": ["/mnt/x", "--keep", "3", "--recipient", "age1key5", "--group", "office"],
        "list-bundles": ["/mnt/x"], "prune-bundles": ["/mnt/x", "2"], "set-keep": ["4", "/mnt/x"],
        "restore-bundle": ["/mnt/x", "da4", "--identity", "/root/key.txt", "--primary"],
        "rescue": ["/mnt/x", "da4", "--identity", "/tmp/k"], "create-store": ["da7"], "mount-store": [],
        "umount-store": [], "store-status": [], "list-drives": [], "wipe-drive": ["da9"], "clear-drive": ["da2"],
        "status": [], "install": [], "update": ["/tmp/opn-zclone"], "install-guard": [], "remove-guard": [],
        "version": [], "changelog": [], "action-text": [],
        # old names count as the new ones
        "unmount-store": [], "run-clone": ["da4"],
    }

    def test_one_argument_too_many_is_refused_by_every_command(self):
        extras = ("extra", "da12", "zclone-Q")
        for number, (command, args) in enumerate(sorted(self.TAKES.items())):
            extra = extras[number % len(extras)]
            done = self.run_zclone(command, *(args + [extra]))
            self.assertEqual(done.returncode, 64, command + ": " + done.stdout + done.stderr)
            self.assertIn("ERROR: too many arguments for 'opn-zclone ", done.stderr, command)
            self.assertEqual(done.stdout, "", command)
            self.assertFalse(os.path.exists(os.path.join(self.fx, "gpart.log")), command)

    def test_the_values_of_options_are_not_counted(self):
        done = self.run_zclone("create-bundle", os.path.join(self.tmp, "nowhere"), "--keep", "2", "--group", "office")
        self.assertNotIn("too many arguments", done.stderr)
        self.assertIn("no such directory", done.stderr)
        done = self.run_zclone("prune-bundles", os.path.join(self.tmp, "nowhere"), "2")
        self.assertNotIn("too many arguments", done.stderr)


class StorePath(ZcloneCase):
    """resolve_store refuses a store path with whitespace or glob characters, with a clear message."""

    def test_a_store_path_with_a_space_or_glob_character_is_refused(self):
        for name in ("my store", "st*re", "a?b", "[ab]", "tab\there", "new\nline", "end "):
            folder = os.path.join(self.tmp, name)
            os.makedirs(os.path.join(folder, "zclone-bundles"))
            for command in (["create-bundle", folder], ["list-bundles", folder], ["set-keep", "3", folder]):
                done = self.run_zclone(*command)
                self.assertEqual(done.returncode, 1, repr(name) + ": " + done.stdout + done.stderr)
                self.assertIn("holds a space, a tab or one of * ? [", done.stderr, repr(name))
            self.assertEqual(os.listdir(os.path.join(folder, "zclone-bundles")), [], repr(name))

    def test_a_plain_path_is_taken(self):
        folder = os.path.join(self.tmp, "store-2026_12.x")
        os.makedirs(folder)
        done = self.run_zclone("set-keep", "3", folder)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class OtherRuns(ZcloneCase):
    """other_runs leaves out this run and every process below it, at any depth."""

    def test_descendants_at_any_depth_are_not_other_runs(self):
        write(os.path.join(self.bin, "ps"), '#!/bin/sh\ncat "$FX/ps"\n')
        os.chmod(os.path.join(self.bin, "ps"), 0o755)
        table = ("    1     0 /sbin/init --\n"
                 "{me} 900 /bin/sh /usr/local/sbin/opn-zclone create-bundle\n"
                 " 7001 {me} /bin/sh /usr/local/sbin/opn-zclone create-bundle\n"
                 " 7002  7001 /bin/sh /usr/local/sbin/opn-zclone create-bundle\n"
                 "70031  7002 sh /tmp/opn-zclone install\n"
                 " 7004 70031 zfs send -R zroot@bundle-20261216014500\n"
                 " 5120     1 /bin/sh /usr/local/sbin/opn-zclone refresh-clone da4\n"
                 " 5121  5120 /bin/sh /usr/local/sbin/opn-zclone refresh-clone da4\n"
                 "  880     1 dash /root/zclone status\n"
                 "  881     1 /usr/local/bin/python3 /root/opn-zclone-notes.py\n")
        done = self.harness('printf "{}" "$$" "$$" > "$FX/ps"; other_runs'.format(
            table.replace("{me}", "%s").replace("\n", "\\n")))
        self.assertEqual(done.stdout.splitlines(), [
            "5120: /bin/sh /usr/local/sbin/opn-zclone refresh-clone da4",
            "5121: /bin/sh /usr/local/sbin/opn-zclone refresh-clone da4",
            "880: dash /root/zclone status"], done.stderr)


class Wording(ZcloneCase):
    """Help texts that must be right: csh needs env for PATH=, set-keep all and --auto-prune."""

    def test_rescue_help_names_env_for_the_age_path(self):
        done = self.run_zclone("help", "rescue")
        self.assertIn("  env PATH=/tmp:$PATH sh /mnt/opn-zclone rescue\n", done.stdout)
        with open(self.script) as handle:
            self.assertIn("run again with: env PATH=/tmp:\\$PATH sh $0 rescue", handle.read())

    def test_set_keep_says_auto_prune_still_deletes(self):
        done = self.run_zclone("help", "set-keep")
        self.assertIn("create-bundle --auto-prune\nstill deletes older bundles", done.stdout)


class StateAfterAStop(RebuildCase):
    """The state never says more than what is true after a stop: rebuild and pruning."""

    OLD_STATE = "label=zclone-A\nsnapshot=zclone-A-20261101031500\nresult=OK\nverified=the same\n"

    def test_a_stopped_rebuild_leaves_no_old_result(self):
        self.shared("zclone-A-20261101031500")
        self.snap("zclone-B-20261205041500", DATASETS)
        write(os.path.join(self.fx, "zsnaps"),
              "".join(line + "\n" for line in self.zsnaps() if not line.startswith("zroot") or "zclone-A-" not in line))
        write(os.path.join(self.state, "state-zclone-A"), self.OLD_STATE)
        write(os.path.join(self.state, "facts-zclone-A"), "snapshot=zclone-A-20261101031500\n")
        write(os.path.join(self.fx, "stop_at"), "create\n")
        proc = subprocess.run(["dash", "-c", '. "$1"; ' + self.RUN, "harness", self.library], input="zclone-A\n",
                              capture_output=True, text=True, env=self.env(), start_new_session=True, timeout=60)
        self.assertEqual(proc.returncode, 143, proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.state, "state-zclone-A")), "the old result=OK stayed")
        self.assertFalse(os.path.exists(os.path.join(self.state, "facts-zclone-A")))
        status = self.harness("detect_source; cmd_status")
        self.assertNotIn("result=OK", status.stdout)

    def test_a_failed_pruning_leaves_the_copy_finished_state(self):
        self.shared("zclone-A-20261128231500")
        self.shared("zclone-A-20261205041500")
        self.shared("zclone-A-20261210021500")
        zfs = os.path.join(self.bin, "zfs")
        with open(zfs) as handle:
            body = handle.read()
        write(zfs, body.replace("  destroy)\n", '  destroy)\n    echo "cannot destroy snapshot: dataset is busy" >&2; exit 1\n', 1))
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        with open(os.path.join(self.state, "state-zclone-A")) as handle:
            state = handle.read()
        self.assertIn("result=NOT-VERIFIED\n", state)
        self.assertIn("verified=the copy finished; its verification did not\n", state)

class DeviceReads(ZcloneCase):
    """read_sha256: devices are read through dd in 1 MiB blocks, and a failing stage is noticed."""

    DD = ('dd() { echo "dd $*" >> "$FX/dd.args"; for a; do case "$a" in if=*) i="${a#if=}" ;; esac; done; '
          'case "$(cat "$FX/dd_mode" 2>/dev/null)" in fail) head -c 7 "$i"; echo "dd: $i: Input/output error" >&2; return 1 ;; esac; '
          'cat "$i"; }; ')

    def setUp(self):
        super().setUp()
        self.esp = os.path.join(self.fx, "esp-partition")
        with open(self.esp, "wb") as handle:
            handle.write(b"FAT32 boot sector " + bytes(range(256)) * 37 + b" EFI/BOOT/BOOTX64.EFI")
        with open(self.esp, "rb") as handle:
            self.want = hashlib.sha256(handle.read()).hexdigest()

    def test_the_checksum_is_of_what_dd_read_in_1_mib_blocks(self):
        done = self.harness(self.DD + 'read_sha256 "{}"'.format(self.esp))
        self.assertEqual(done.stdout, self.want + "\n", done.stderr)
        with open(os.path.join(self.fx, "dd.args")) as handle:
            self.assertEqual(handle.read(), "dd if={} bs=1m status=none\n".format(self.esp))

    def test_a_copy_gets_the_same_bytes(self):
        copy = os.path.join(self.tmp, "esp.img")
        done = self.harness(self.DD + 'read_sha256 "{}" "{}"'.format(self.esp, copy))
        self.assertEqual(done.stdout, self.want + "\n", done.stderr)
        with open(copy, "rb") as handle, open(self.esp, "rb") as source:
            self.assertEqual(handle.read(), source.read())

    def test_a_failing_read_or_copy_gives_no_checksum(self):
        write(os.path.join(self.fx, "dd_mode"), "fail")
        done = self.harness(self.DD + 'read_sha256 "{}" && echo GOT || echo "NONE $?"'.format(self.esp))
        self.assertEqual(done.stdout, "NONE 1\n", done.stderr)
        os.remove(os.path.join(self.fx, "dd_mode"))
        done = self.harness(self.DD + 'read_sha256 "{}" "{}" && echo GOT || echo "NONE $?"'.format(
            self.esp, os.path.join(self.tmp, "no-such-folder", "esp.img")))
        self.assertEqual(done.stdout, "NONE 1\n", done.stderr)
        self.assertEqual([f for f in os.listdir(self.state) if f.startswith(".")], [])

    def test_no_raw_device_is_given_to_sha256(self):
        with open(SCRIPT) as handle:
            self.assertNotRegex(handle.read(), r'sha256 -q "/dev/')


class BundleChecksums(StoreCase):
    """create-bundle: the checksums are of the bytes on their way to the store, and no stage fails unnoticed."""

    def tee_stand_in(self, body):
        path = os.path.join(self.bin, "tee")
        os.remove(path)
        write(path, "#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o755)

    def listed(self, folder):
        with open(os.path.join(folder, "SHA256")) as handle:
            return dict(reversed(line.split()) for line in handle if line.strip())

    def test_a_store_that_keeps_other_bytes_is_caught_by_the_checksum(self):
        # The store keeps a changed copy of what it was sent (one block of
        # the stream altered); what was sent is passed on unchanged.
        self.tee_stand_in('cat > "$FX/tee.in"; cat "$FX/tee.in"\n'
                          'case "$1" in */stream.zfs*) sed "s/block 1733 of/block 1733 OF/" "$FX/tee.in" > "$1" ;; '
                          '*) cat "$FX/tee.in" > "$1" ;; esac')
        for args in ([], ["--recipient", "age1storekeeps9"]):
            before = set(os.listdir(self.bundles))
            done = self.run_zclone("create-bundle", self.store, *args)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            new = sorted(set(os.listdir(self.bundles)) - before)
            folder = os.path.join(self.bundles, new[0])
            stream = "stream.zfs" + (".age" if args else "")
            with open(os.path.join(folder, stream), "rb") as handle:
                kept = handle.read()
            self.assertIn(b"block 1733 OF", kept)
            self.assertNotEqual(self.listed(folder)[stream], hashlib.sha256(kept).hexdigest(), args)
            self.assertEqual(self.listed(folder)[stream],
                             hashlib.sha256(kept.replace(b"block 1733 OF", b"block 1733 of")).hexdigest(), args)
            check = self.harness('set -e; verify_bundle "{}"'.format(folder))
            self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
            self.assertIn("checksum mismatch: " + stream, check.stderr)
            os.makedirs(os.path.join(self.tmp, "moved"), exist_ok=True)
            os.rename(folder, os.path.join(self.tmp, "moved", new[0] + stream))

    def test_a_failed_write_to_the_store_ends_the_run_and_removes_the_bundle(self):
        self.tee_stand_in('case "$1" in */stream.zfs*) head -c 5000 > "$1"; cat > /dev/null; '
                          'echo "tee: $1: No space left on device" >&2; exit 1 ;; esac; exec ' + shutil.which("tee") + ' "$@"')
        for args in (["--keep", "1"], ["--recipient", "age1fullstore4", "--keep", "2"]):
            done = self.run_zclone("create-bundle", self.store, *args)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("or its checksum failed", done.stderr)
            self.assertEqual(sorted(os.listdir(self.bundles)), self.before)
            self.assertNotIn("Pruning", done.stdout)
            self.assertEqual([f for f in os.listdir(self.state) if f.startswith(".")], [])
            with open(os.path.join(self.fx, "snaps")) as handle:
                self.assertEqual(handle.read().strip(), "")

    def test_a_failed_checksum_ends_the_run(self):
        sha = os.path.join(self.bin, "sha256")
        with open(sha) as handle:
            body = handle.read()
        write(sha, body.replace('if [ $# -eq 0 ]; then', 'if [ $# -eq 0 ]; then cat > /dev/null; echo "sha256: read error" >&2; exit 1; fi\nif false; then', 1))
        done = self.run_zclone("create-bundle", self.store, "--keep", "3")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before)

    def test_the_boot_files_are_listed_with_the_checksums_of_their_copies(self):
        done = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        folder = os.path.join(self.bundles, sorted(set(os.listdir(self.bundles)) - set(self.before))[0])
        for name in ("pmbr", "gptzfsboot", "esp.img"):
            with open(os.path.join(folder, name), "rb") as handle:
                self.assertEqual(self.listed(folder)[name], hashlib.sha256(handle.read()).hexdigest(), name)
        with open(os.path.join(folder, "pmbr")) as handle:
            self.assertEqual(handle.read(), "protective MBR stand-in\n")


class LostLabelSnapshot(RebuildCase):
    """refresh-clone: a source dataset (not a clone) without the label snapshot that the clone's has is no base."""

    BASE = "zclone-A-20261205041500"

    def setUp(self):
        super().setUp()
        self.shared("zclone-A-20261128231500")
        self.shared(self.BASE)
        self.snap("2026-12-09-manual", ["zroot/var"])

    def drop_on_source(self, dataset, *names):
        write(os.path.join(self.fx, "zsnaps"), "".join(
            line + "\n" for line in self.zsnaps() if line.split("\t")[0] not in [dataset + "@" + n for n in names]))

    def test_a_dataset_that_lost_the_snapshot_makes_the_rebuild_offered(self):
        # zfs rollback or destroy on the source took both label snapshots of
        # var/log; the clone's var/log still has them.
        self.drop_on_source("zroot/var/log", "zclone-A-20261128231500", self.BASE)
        done = self.run_clone("zclone-A\n")
        self.assertIn("da4 (zclone-A) and zroot share no complete snapshot", done.stdout)
        self.assert_rebuilt_and_copied(done, "900001")

    def test_only_the_older_snapshot_is_still_whole(self):
        self.drop_on_source("zroot/tmp", self.BASE)
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sends = [line for line in self.read("zfs.log").splitlines() if line.startswith("zfs send")]
        self.assertIn("-I zroot@zclone-A-20261128231500 ", sends[-1])

    def test_a_failed_receive_leaves_no_new_snapshot_on_the_source(self):
        before = self.names("zroot")
        write(os.path.join(self.fx, "recv_mode"), "partial:3")
        done = self.run_clone("yes\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.names("zroot"), before)
        self.assertIn("removed one-shot snapshot zroot@zclone-A-", self.read_log())

    def read_log(self):
        with open(os.path.join(self.state, "zclone.log")) as handle:
            return handle.read()


class LeftoverOneShots(StoreCase):
    """Snapshots of create-bundle and create-primary left by a power cut: listed, and removed at the next start."""

    LEFT = ["zroot@bundle-20261201031500", "zroot@primary-20261130224500"]
    KEPT = ["zroot@bundle-2026120103150", "zroot@bundle-20261201031500x", "zroot@bundle-manual",
            "zroot@zclone-A-20261201031500", "zroot@primary-20261202010101", "zroot@Bundle-20261203000000",
            "zroot@2026-12-01-upgrade"]
    HELD = "zroot@primary-20261202010101"

    def setUp(self):
        super().setUp()
        write(os.path.join(self.fx, "snaps"), "\n".join(self.KEPT[:3] + [self.LEFT[0]] + self.KEPT[3:] + [self.LEFT[1]]) + "\n")
        write(os.path.join(self.fx, "hold." + self.HELD), "{}\tkeep\tTue Dec  2 01:02 2026\n".format(self.HELD))
        zfs = os.path.join(self.bin, "zfs")
        with open(zfs) as handle:
            body = handle.read()
        write(zfs, body.replace('case "$1" in', '''case "$*" in
  "list -H -o name -t snapshot -d 1 zroot"*) grep "^zroot@" "$FX/snaps"; exit 0 ;;
  "list -H -o name,used,creation -t snapshot -d 1"*) grep "^zroot@" "$FX/snaps" | sed 's/$/\t1M\tMon Dec  1 2026/'; exit 0 ;;
  "holds -r -H "*) for a; do :; done; [ -f "$FX/hold.$a" ] && cat "$FX/hold.$a"; exit 0 ;;
esac
case "$1" in''', 1))
        self.ps("")

    def ps(self, others):
        write(os.path.join(self.fx, "ps"), "    1     0 /sbin/init --\n  300     1 /usr/sbin/cron -s\n" + others)
        write(os.path.join(self.bin, "ps"), '#!/bin/sh\ncat "$FX/ps"\n')
        os.chmod(os.path.join(self.bin, "ps"), 0o755)

    def snaps(self):
        with open(os.path.join(self.fx, "snaps")) as handle:
            return [line for line in handle.read().split() if line]

    def test_status_lists_them(self):
        done = self.run_zclone("status")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        part = done.stdout.split("did not end (the next of either removes them):\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(part.split(), [self.LEFT[0], self.HELD, self.LEFT[1]])

    def test_create_bundle_removes_them_at_its_start_and_logs_it(self):
        done = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.snaps(), self.KEPT)
        with open(os.path.join(self.state, "zclone.log")) as handle:
            log = handle.read()
        for name in self.LEFT:
            self.assertIn("removed '{}', a snapshot left by an earlier run".format(name), log)
        self.assertIn("'{}' has a hold".format(self.HELD), done.stdout)

    def test_with_another_run_active_they_are_left_alone_and_nothing_is_refused(self):
        self.ps("  4410     1 /bin/sh /usr/local/sbin/opn-zclone create-bundle --keep 3\n")
        done = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("another opn-zclone run is active, so these snapshots of an earlier run were left alone", done.stdout)
        self.assertEqual(sorted(self.snaps()), sorted(self.KEPT + self.LEFT))

    def test_create_primary_removes_them_at_its_start(self):
        done = self.harness('detect_source; remove_leftover_oneshots; echo "went on"')
        self.assertIn("went on", done.stdout, done.stderr)
        self.assertEqual(self.snaps(), self.KEPT)
        with open(SCRIPT) as handle:
            text = handle.read()
        primary = text[text.index("cmd_primary() {"):]
        self.assertLess(primary.index("remove_leftover_oneshots"), primary.index('zfs snapshot -r'))


GUARD_ZPOOL = r'''echo "zpool $*" >> "$FX/guard.log"
case "$1" in
  list) case "$*" in
          "list -H -o name") cut -f1 "$FX/guard.pools" ;;
          *altroot*) for a; do :; done; awk -F'\t' -v p="$a" '$1 == p { print $2 }' "$FX/guard.pools" ;;
        esac ;;
  export) for a; do :; done
          if [ "$2" = -f ]; then grep -qx "$a" "$FX/guard.busy_force" 2>/dev/null && exit 1
          else grep -qx "$a" "$FX/guard.busy" 2>/dev/null && exit 1; fi ;;
esac
exit 0'''

GUARD_ZFS = r'''echo "zfs $*" >> "$FX/guard.log"
case "$1" in
  list) for a; do :; done; grep -e "^$a\$" -e "^$a/" "$FX/guard.datasets" ;;
esac
exit 0'''


class GuardAtBoot(ZcloneCase):
    """The boot guard itself, run with stand-ins for mount, zpool, zfs and logger as OPNsense's early stage would."""

    def setUp(self):
        super().setUp()
        path = os.path.join(self.fx, "opnsense-version")
        write(path, "#!/bin/sh\necho 'OPNsense 26.7.10_2'\n")
        os.chmod(path, 0o755)
        write(os.path.join(self.fx, "rc"), "zpool import -Na\nzfs mount -va\n/usr/local/etc/rc.syshook early\n")
        done = self.run_zclone("install-guard")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.hook = os.path.join(self.fx, "rc.syshook.d", "early", "00-zclone-guard")
        self.guard_bin = os.path.join(self.tmp, "guard-bin")
        os.makedirs(self.guard_bin)
        for tool in ("awk", "sort", "cut", "grep", "cat"):
            os.symlink(shutil.which(tool), os.path.join(self.guard_bin, tool))
        for name, body in (("zpool", GUARD_ZPOOL), ("zfs", GUARD_ZFS),
                           ("mount", 'cat "$FX/guard.mounts"'), ("logger", 'echo "logger $*" >> "$FX/guard.log"')):
            write(os.path.join(self.guard_bin, name), "#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(self.guard_bin, name), 0o755)

    def boot(self, root, pools, datasets=(), busy=(), busy_force=()):
        write(os.path.join(self.fx, "guard.mounts"),
              "{} on / (zfs, local, noatime, nfsv4acls)\ndevfs on /dev (devfs)\n/dev/gpt/efiboot0 on /boot/efi (msdosfs, local)\n".format(root))
        write(os.path.join(self.fx, "guard.pools"), "".join("{}\t{}\n".format(p, a) for p, a in pools))
        write(os.path.join(self.fx, "guard.datasets"), "".join(d + "\n" for d in datasets))
        write(os.path.join(self.fx, "guard.busy"), "".join(b + "\n" for b in busy))
        write(os.path.join(self.fx, "guard.busy_force"), "".join(b + "\n" for b in busy_force))
        write(os.path.join(self.fx, "guard.log"), "")
        done = subprocess.run([SH_PATH, self.hook], capture_output=True, text=True, timeout=30,
                              env={"PATH": self.guard_bin, "FX": self.fx})
        with open(os.path.join(self.fx, "guard.log")) as handle:
            return done, handle.read().splitlines()

    def test_attached_clones_are_exported_and_the_rest_left(self):
        done, log = self.boot("zroot/ROOT/default", [
            ("zroot", "-"), ("zclone-A", "-"), ("tank", "-"), ("zclone-B", "/mnt/zclone"), ("zclone-spare7", "-")])
        self.assertEqual(done.returncode, 0, done.stderr)
        exports = [line for line in log if line.startswith("zpool export")]
        self.assertEqual(exports, ["zpool export zclone-A", "zpool export zclone-spare7"])
        self.assertIn("logger -t zclone-guard exported pool zclone-A (attached clone, not the boot pool)", log)
        self.assertEqual(log[-1], "zfs mount -a")

    def test_booted_from_a_clone_the_stock_pool_is_exported(self):
        done, log = self.boot("zclone-A/ROOT/default", [("zclone-A", "-"), ("zroot", "-"), ("zclone-C", "-")])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([line for line in log if line.startswith("zpool export")],
                         ["zpool export zroot", "zpool export zclone-C"])

    def test_a_busy_pool_is_unmounted_deepest_first_then_forced(self):
        datasets = ["zclone-A", "zclone-A/ROOT", "zclone-A/ROOT/default", "zclone-A/var", "zclone-A/var/log",
                    "zclone-A/tmp", "zclone-AB/var"]
        done, log = self.boot("zroot/ROOT/default", [("zroot", "-"), ("zclone-A", "-")], datasets, busy=["zclone-A"])
        self.assertEqual(done.returncode, 0, done.stderr)
        unmounts = [line.split()[-1] for line in log if line.startswith("zfs unmount -f")]
        self.assertEqual(unmounts, sorted(datasets[:6], reverse=True))
        self.assertIn("zpool export -f zclone-A", log)
        self.assertIn("logger -t zclone-guard force-exported pool zclone-A after unmounting its datasets", log)

    def test_it_never_fails_the_boot(self):
        done, log = self.boot("zroot/ROOT/default", [("zroot", "-"), ("zclone-A", "-")], ["zclone-A"],
                              busy=["zclone-A"], busy_force=["zclone-A"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("logger -t zclone-guard FAILED to export pool zclone-A; its datasets may be mounted over the "
                      "running system", log)
        write(os.path.join(self.fx, "guard.mounts"), "/dev/ada0p2 on / (ufs, local)\n")
        done = subprocess.run([SH_PATH, self.hook], capture_output=True, text=True, timeout=30,
                              env={"PATH": self.guard_bin, "FX": self.fx})
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_its_new_file_is_never_in_the_early_folder_and_goes_on_failure(self):
        os.remove(self.hook)
        early = os.path.dirname(self.hook)
        done = self.harness('chmod() {{ for f in "{0}"/* "{0}"/.[!.]*; do [ ! -e "$f" ] || echo "$f"; done '
                            '> "$FX/early.listing"; return 1; }}; cmd_hook'.format(early))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        with open(os.path.join(self.fx, "early.listing")) as handle:
            self.assertEqual(handle.read(), "")
        self.assertEqual(os.listdir(early), [])
        self.assertEqual(os.listdir(os.path.dirname(early)), ["early"])


class StoreMountUndone(ZcloneCase):
    """create-store: a stop after its own mount unmounts the store again."""

    def test_a_stop_after_the_mount_unmounts(self):
        self.disks(nda0=(512, 512110190592), da7=(512, 64023257088))
        write(os.path.join(self.bin, "umount"), '#!/bin/sh\necho "umount $*" >> "$FX/umount.log"\n')
        mount = os.path.join(self.bin, "mount")
        write(mount, '#!/bin/sh\n[ $# -eq 0 ] && exec cat "$FX/mounts"\necho "mount $*" >> "$FX/mount.log"\n')
        done = self.harness('STORE_MNT="$FX/storemnt"; disk_exists() { true; }; detect_source; '
                            'store_put_rescue() { kill -TERM $$; }; cmd_store init da7', answers="zclone-store\n")
        self.assertEqual(done.returncode, 143, done.stdout + done.stderr)
        with open(os.path.join(self.fx, "mount.log")) as handle:
            self.assertIn("/dev/da7p1", handle.read())
        with open(os.path.join(self.fx, "umount.log")) as handle:
            self.assertIn("umount {}".format(os.path.join(self.fx, "storemnt")), handle.read())


class OnExitExport(ZcloneCase):
    """on_exit says what it is about to do before an export that can hang on a pulled drive."""

    def test_the_export_is_announced_with_what_to_do_if_it_hangs(self):
        write(os.path.join(self.fx, "pools"), "zroot\nzclone-Q\n")
        done = self.harness('detect_source; IMPORTED_POOL=zclone-Q; STEP="receive"; false')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        before, after = done.stdout.split("Exporting zclone-Q, which this run had imported.", 1)
        self.assertIn("FAILED (exit 1) during: receive", before)
        self.assertIn("If its drive was pulled out, this does not end and cannot be stopped: then restart the "
                      "firewall without that drive.", after)
        self.assertIn("exported zclone-Q, which this run had imported", after)


OLD_SYSTEM_GPART = r'''echo "gpart $*" >> "$FX/gpart.log"
case "$1 $2" in
  "show nda0") printf '=>  40  1000215136  nda0  GPT  (477G)\n  40  532480  1  efi  (260M)\n  532520  1024  2  freebsd-boot  (512K)\n' ;;
  "show -l") [ -f "$FX/$3.labels" ] && cat "$FX/$3.labels" ;;
  "show da"*) [ -f "$FX/$2.types" ] && cat "$FX/$2.types" ;;
esac
exit 0'''

OLD_SYSTEM_ZDB = r'''for a; do :; done
case "$a" in
  /dev/da7p4) [ "$1" = -lu ] && { printf '    Uberblock[3]\n\ttimestamp = 1764900000 UTC = Fri Dec  5 02:00:00 2025\n'; exit 0; }
              printf "    name: 'zroot'\n    pool_guid: 9081726354\n" ;;
  *) echo "failed to unpack label 0" >&2; exit 1 ;;
esac'''

TYPES = ("=>  40  125045344  {0}  GPT  (60G)\n  40  532480  1  efi  (260M)\n  532520  1024  2  freebsd-boot  (512K)\n"
         "  533544  4194304  3  freebsd-swap  (2.0G)\n  4727848  120317536  4  freebsd-zfs  (57G)\n")
LABELS = ("=>  40  125045344  {0}  GPT  (60G)\n  40  532480  1  {1}  (260M)\n  532520  1024  2  {2}  (512K)\n"
          "  533544  4194304  3  {3}  (2.0G)\n  4727848  120317536  4  {4}  (57G)\n")


class NameQuestion(BundleStore):
    """create-clone, create-store and restore-bundle ask for the drive's name first when it holds a system or a pool."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da7=(512, 64023257088), da8=(512, 32023257088), da9=(512, 64023257088))
        for name, body in (("gpart", OLD_SYSTEM_GPART), ("zdb", OLD_SYSTEM_ZDB)):
            write(os.path.join(self.bin, name), "#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(self.bin, name), 0o755)
        # da7: an old OPNsense drive, stock labels and a readable pool zroot.
        write(os.path.join(self.fx, "da7.types"), TYPES.format("da7"))
        write(os.path.join(self.fx, "da7.labels"), LABELS.format("da7", "efiboot0", "gptboot0", "swap0", "zfs0"))
        # da8: a ZFS partition whose label cannot be read, under labels of someone's own.
        write(os.path.join(self.fx, "da8.types"), TYPES.format("da8"))
        write(os.path.join(self.fx, "da8.labels"), LABELS.format("da8", "esp", "boot", "swapA", "data"))
        # da9: blank.

    STOP = 'drive_recheck() { echo "REACHED the first change on $1"; exit 0; }; disk_exists() { true; }; detect_source; '

    def questions(self, out):
        return re.findall(r'Type exactly "([^"]+)"', out)

    def test_create_clone_onto_an_old_system_asks_its_name_first(self):
        done = self.harness(self.STOP + "cmd_register da7", answers="C\nda7\nzclone-C\n")
        self.assertIn("REACHED the first change on da7", done.stdout, done.stderr)
        self.assertIn("da7 HOLDS A SYSTEM, which is lost when the drive is erased:", done.stdout)
        self.assertIn("  pool:       pool 'zroot'", done.stdout)
        self.assertEqual(self.questions(done.stdout), ["da7", "zclone-C"])

    def test_an_old_system_drive_is_free_while_the_running_efi_has_its_label(self):
        # The running system's EFI partition is mounted as /dev/gpt/efiboot0
        # and its swap is gpt/swap0; da7 carries the same labels, but /dev/gpt/
        # names the running drive's, and nothing holds da7 open.
        write(os.path.join(self.fx, "glabel"), "gpt/efiboot0  N/A  nda0p1\ngpt/swap0  N/A  nda0p3\ngpt/zfs0  N/A  nda0p4\n")
        write(os.path.join(self.fx, "mounts"), "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n"
                                               "/dev/gpt/efiboot0 on /boot/efi (msdosfs, local)\n")
        write(os.path.join(self.fx, "swaps"), "Device:       1024-blocks     Used:\n/dev/gpt/swap0  8388608  0\n")
        for body, answers, words in (("cmd_register da7", "C\nda7\nzclone-C\n", ["da7", "zclone-C"]),
                                     ("cmd_erase wipe da7", "da7\nwipe da7\n", ["da7", "wipe da7"])):
            done = self.harness(self.STOP + body, answers=answers)
            self.assertIn("REACHED the first change on da7", done.stdout, body + done.stderr)
            self.assertEqual(self.questions(done.stdout), words, body)
        write(os.path.join(self.fx, "mode.da7"), "r1w1e1")
        done = self.harness(self.STOP + "cmd_register da7", answers="C\nda7\nzclone-C\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da7 cannot be used: the system holds it open (geom Mode r1w1e1)", done.stderr)

    def test_a_wrong_name_stops_before_anything(self):
        done = self.harness(self.STOP + "cmd_register da7", answers="C\nzclone-C\nzclone-C\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("aborted by user", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_an_unreadable_zfs_partition_counts_as_holding_something(self):
        done = self.harness(self.STOP + "cmd_store init da8", answers="da8\nzclone-store\n")
        self.assertIn("REACHED the first change on da8", done.stdout, done.stderr)
        self.assertIn("da8 HOLDS A ZFS PARTITION that could not be read", done.stdout)
        self.assertEqual(self.questions(done.stdout), ["da8", "zclone-store"])

    def test_a_blank_drive_keeps_the_one_question(self):
        for body, answers, word in (("cmd_register da9", "C\nzclone-C\n", "zclone-C"),
                                    ("cmd_store init da9", "zclone-store\n", "zclone-store")):
            done = self.harness(self.STOP + body, answers=answers)
            self.assertIn("REACHED the first change on da9", done.stdout, done.stderr)
            self.assertEqual(self.questions(done.stdout), [word], body)

    def test_restore_bundle_as_a_clone_asks_too(self):
        made = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        bundle = os.path.join(self.bundles, sorted(set(os.listdir(self.bundles)) - set(self.before))[0])
        done = self.harness(self.STOP + 'cmd_restore "{}" da7'.format(bundle), answers="E\nda7\nzclone-E\n")
        self.assertIn("REACHED the first change on da7", done.stdout, done.stderr)
        self.assertEqual(self.questions(done.stdout), ["da7", "zclone-E"])

    def test_a_registered_clone_and_a_store_keep_their_question(self):
        write(os.path.join(self.state, "registry"), "zclone-F|uuid-da8p4|55|ident-da8|32023257088|2026-12-01 00:00:00\n")
        write(os.path.join(self.fx, "da8.labels"), LABELS.format("da8", "zclone-F-efi", "zclone-F-boot", "zclone-F-swap", "zclone-F"))
        done = self.harness('gpart() { case "$1" in list) printf "4. Name: da8p4\\n   rawuuid: uuid-da8p4\\n" ;; '
                            '*) command gpart "$@" ;; esac; }; confirm_name_if_system da8; echo "no question"')
        self.assertIn("no question", done.stdout, done.stderr)
        write(os.path.join(self.fx, "da8.labels"), "=>  40  125045344  da8  GPT  (60G)\n  40  125045304  1  zclone-store  (60G)\n")
        done = self.harness("confirm_name_if_system da8; echo 'no question'")
        self.assertIn("no question", done.stdout, done.stderr)

class ClaimsCovered(StoreCase):
    """Behaviour the code and its texts claim, each tested by name."""

    def status_stand_in(self, scan, rows="", errors="No known data errors"):
        text = ("  pool: zclone-A\n state: ONLINE\n  scan: {}\nconfig:\n\n"
                "\tNAME        STATE     READ WRITE CKSUM\n\tzclone-A    ONLINE       0     0     0\n{}"
                "\nerrors: {}\n").format(scan, rows, errors)
        write(os.path.join(self.fx, "status.zclone-A"), text)

    def scrub(self):
        return self.harness('VF_PROBLEM=""; VF_READ_ERRORS=0; scrub_pool zclone-A da4; '
                            'echo "problem=[$VF_PROBLEM] read_errors=$VF_READ_ERRORS"')

    def test_a_scrub_that_repaired_something_is_a_problem(self):
        self.status_stand_in("scrub repaired 1.50M in 00:00:07 with 0 errors on Tue Dec 16 01:02:03 2026")
        self.assertIn("problem=[the scrub found errors; ] read_errors=1", self.scrub().stdout)

    def test_a_scrub_that_did_not_finish_is_a_problem(self):
        for scan in ("scrub canceled on Tue Dec 16 01:02:03 2026", "resilvered 12K in 00:00:01 with 0 errors on Tue Dec 16 2026", ""):
            self.status_stand_in(scan)
            self.assertIn("problem=[the scrub did not finish; ] read_errors=0", self.scrub().stdout, scan)

    def test_error_counts_are_read_before_the_export(self):
        self.status_stand_in("scrub repaired 0B in 00:00:07 with 0 errors on Tue Dec 16 01:02:03 2026",
                             "\t  da4p4     ONLINE       0     2     7\n\t  da5p4     ONLINE       3     0     0\n")
        self.assertIn("problem=[3 read errors, 2 write errors, 7 checksum errors; ] read_errors=1", self.scrub().stdout)
        self.status_stand_in("scrub repaired 0B in 00:00:07 with 0 errors on Tue Dec 16 01:02:03 2026", "",
                             "1 data errors, use '-v' for a list")
        self.assertIn("problem=[data errors; ] read_errors=1", self.scrub().stdout)

    def test_room_is_never_made_by_deleting_the_newest_bundle(self):
        # Two bundles of this system; one too few to make room: the newest stays.
        write(os.path.join(self.bin, "df"), '#!/bin/sh\nprintf "Filesystem 1024-blocks Used Avail Capacity Mounted\\n'
              '/dev/gpt/zclone-store 900000 10 1000 1%% /x\\n"\n')
        os.chmod(os.path.join(self.bin, "df"), 0o755)
        done = self.harness('STOREDIR="{}"; pruned_for_space=0; make_room_for_bundle 104857600 1 512'.format(self.bundles))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("even after deleting every older bundle of this system", done.stderr)
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before)
        for name in ("fw-20261102T031500Z", "fw-20261009T120000Z"):
            os.rename(os.path.join(self.bundles, name), os.path.join(self.tmp, name))
        done = self.harness('STOREDIR="{}"; pruned_for_space=0; make_room_for_bundle 104857600 1 512'.format(self.bundles))
        self.assertIn("the newest, fw-20261119T224107Z, is never deleted for space", done.stderr)
        self.assertIn("fw-20261119T224107Z", os.listdir(self.bundles))

    def test_an_empty_stream_is_refused(self):
        zfs = os.path.join(self.bin, "zfs")
        with open(zfs) as handle:
            body = handle.read()
        write(zfs, body.replace("  send)\n", "  send)\n    case \"$*\" in *-v*) printf 'size\\t0\\n' >&2 ;; esac; exit 0\n", 1))
        done = self.run_zclone("create-bundle", self.store, "--keep", "1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("stream file is empty", done.stderr)
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before)

    def test_the_restore_headroom_is_30_percent_of_the_data(self):
        done = self.harness('ESP_SECTORS=532480; BOOT_SECTORS=1024; need_bytes_for 10000000000 512 64023257088')
        self.assertEqual(done.stdout.strip(), str(10000000000 * 13 // 10 + (532480 + 1024) * 512 + 8589934592), done.stderr)
        done = self.harness('ESP_SECTORS=66584; BOOT_SECTORS=128; need_bytes_for 777777777 4096 16000000000')
        self.assertEqual(done.stdout.strip(), str(777777777 * 13 // 10 + (66584 + 128) * 4096 + 2147483648), done.stderr)

    def test_on_exit_removes_the_install_file_stops_the_status_lines_and_unmounts_a_wipe_store(self):
        install_tmp = os.path.join(self.tmp, "opn-zclone.new.4242")
        write(install_tmp, "half a script")
        write(os.path.join(self.bin, "umount"), '#!/bin/sh\necho "umount $*" >> "$FX/umount.log"\n')
        os.chmod(os.path.join(self.bin, "umount"), 0o755)
        done = self.harness('INSTALL_TMP="{}"; sleep 120 >/dev/null 2>&1 & RECV_STATUS_PID=$!; echo "$RECV_STATUS_PID" > "$FX/status.pid"; '
                            'STORE_MNT="$FX/storemnt"; WIPE_MOUNTED=1; exit 1'.format(install_tmp))
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertFalse(os.path.exists(install_tmp))
        with open(os.path.join(self.fx, "status.pid")) as handle:
            pid = int(handle.read())
        alive = running(pid)
        if alive:
            os.kill(pid, 15)
        self.assertFalse(alive, "the status lines' process still runs")
        with open(os.path.join(self.fx, "umount.log")) as handle:
            self.assertIn("umount " + os.path.join(self.fx, "storemnt"), handle.read())


class ScriptCheck(ZcloneCase):
    """update's check of a new file: shebang, header, one VERSION, the last line, sh -n."""

    GOOD = '#!/bin/sh\n#\n# opn-zclone - maintain bootable ZFS clones\nVERSION="20261216.3"\necho ready\n\n# End of File #\n'

    def check(self, text):
        path = os.path.join(self.tmp, "candidate")
        write(path, text)
        write(os.path.join(self.bin, "sh"), "#!/bin/sh\nexec {} \"$@\"\n".format(SH_PATH))
        os.chmod(os.path.join(self.bin, "sh"), 0o755)
        return self.harness('script_check "{}" && echo PASSED'.format(path)).stdout

    def test_a_good_file_passes(self):
        self.assertEqual(self.check(self.GOOD), "PASSED\n")

    def test_each_part_is_checked(self):
        for text, says in (
                (self.GOOD.replace("# opn-zclone - ", "# other-tool - "), "its header does not name it"),
                (self.GOOD.replace('VERSION="20261216.3"', 'VERSION="2026121"'), "no single valid VERSION line"),
                (self.GOOD.replace('VERSION="20261216.3"\n', 'VERSION="20261216.3"\nVERSION="20261217.0"\n'), "no single valid VERSION line"),
                (self.GOOD.replace("echo ready", "if then fi ("), "does not pass the shell's syntax check"),
                (self.GOOD.replace("#!/bin/sh", "<!DOCTYPE html>"), "is not a shell script")):
            self.assertIn(says, self.check(text), says)


class UpdateRecheck(InstallCase):
    """update asks once more for other runs after its question: one may have started while it waited."""

    NEWER = "20261216.4"

    def setUp(self):
        super().setUp()
        self.be_opnsense()
        self.first_install()
        self.new_text = self.variant(self.NEWER, entries=((self.NEWER, "a later change"),))

    def update(self, answers):
        return self.run_file(self.installed, "update", answers=answers)

    def assert_unchanged(self):
        self.assertEqual(self.read(self.installed), self.text)
        self.assertFalse(os.path.exists(self.previous))
        self.assert_no_leftovers()

    def ps_from_call(self, first):
        # FreeBSD's ps as the other run would show it, from call FIRST on.
        write(os.path.join(self.bin, "ps"),
              '#!/bin/sh\nn=$(($(cat "$FX/ps.count" 2>/dev/null || echo 0) + 1)); echo "$n" > "$FX/ps.count"\n'
              '[ "$n" -lt {} ] || echo " 5151  5100 /bin/sh /usr/local/sbin/opn-zclone create-clone da3"\n'.format(first))
        os.chmod(os.path.join(self.bin, "ps"), 0o755)

    def test_a_run_started_during_the_question_stops_the_update(self):
        self.publish(self.new_text)
        self.ps_from_call(99)
        declined = self.update(answers="no\n")
        self.assertEqual(declined.returncode, 1, declined.stdout + declined.stderr)
        with open(os.path.join(self.fx, "ps.count")) as handle:
            before_question = int(handle.read())
        os.remove(os.path.join(self.fx, "ps.count"))
        self.ps_from_call(before_question + 1)
        done = self.update(answers="yes\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("Install opn-zclone", done.stdout)
        self.assertIn("  5151: /bin/sh /usr/local/sbin/opn-zclone create-clone da3", done.stderr)
        self.assert_unchanged()


class WipeTotal(ZcloneCase):
    """wipe_write compares what it wrote with the drive's size, whatever the plan said."""

    def test_a_plan_that_misses_a_part_is_a_failure(self):
        done = self.harness('disk_geometry() { echo 512 12582912; }; zero_write() { ZW_DONE=$3; ZW_ERR=""; }; WIPE_USED=""; '
                            'wipe_plan() { cat > /dev/null; echo "rest 0 $(($1 - 3))"; echo "rest 10 1"; }; wipe_write da1')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da1 is only partly wiped: writing stopped after 10.0 MiB of 12.0 MiB (83%), in the count of what was written, "
                      "with: the parts written do not add up to the whole drive. Data may remain", done.stderr)


# The partitions of drives in TargetMenus, as gpart lists them (label and rawuuid).
GPART_LIST = ('gpart() { case "$1" in list) [ -f "$FX/$2.list" ] && cat "$FX/$2.list" ;; '
              '*) command gpart "$@" ;; esac; }; ')


class TargetMenus(ZcloneCase):
    """create-clone, create-store, restore-bundle and create-primary offer only the drives they would take."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da1=(512, 64023257088), da3=(512, 64023257088), da4=(512, 32023257088),
                   da6=(512, 4294967296), da7=(512, 64023257088), da8=(512, 62023257088))
        self.pool("zroot", "/dev/nda0p4")
        write(os.path.join(self.fx, "glabel"), "gpt/zfs0  N/A  nda0p4\n")
        write(os.path.join(self.fx, "da1.labels"), "=>  40  125045344  da1  GPT  (60G)\n  40  125045304  1  zclone-store  (60G)\n")
        for disk, uuid in (("da3", "uuid-river"), ("da4", "uuid-elsewhere")):
            write(os.path.join(self.fx, disk + ".labels"),
                  "=>  40  125045344  {0}  GPT  (60G)\n  40  532480  1  zclone-River-efi  (260M)\n"
                  "  4727848  120317536  4  zclone-River  (57G)\n".format(disk))
            write(os.path.join(self.fx, disk + ".list"), "Geom name: {0}\n4. Name: {0}p4\n   rawuuid: {1}\n".format(disk, uuid))
        write(os.path.join(self.state, "registry"), "zclone-River|uuid-river|4242|ident-da3|64023257088|2026-12-01 09:00:00\n")
        write(os.path.join(self.fx, "mounts"), "zroot/ROOT/default on / (zfs, local, noatime, nfsv4acls)\n"
                                               "/dev/da8p1 on /media/stick (msdosfs, local)\n")

    STALE = ("it carries the label zclone-River of a registered clone on another drive (its rawuuid differs); "
             "'opn-zclone clear-drive da4' clears this one, and the registered clone stays as it is")

    def menu(self, kind):
        done = self.harness(GPART_LIST + "detect_source; target_choose " + kind + "; echo \"PICKED $PICK\"", answers="1\n")
        part = done.stderr.split("Drives left out:\n", 1)[1].split("Attached drives (potential targets):", 1)[0]
        left = dict(line.strip().split(": ", 1) for line in part.splitlines())
        offered = [line.split(")")[1].split()[0] for line in done.stderr.splitlines() if re.match(r"^  \d+\) ", line)]
        return left, offered, done

    def test_create_clone_offers_the_free_drive_and_says_why_not_the_others(self):
        left, offered, done = self.menu("clone")
        self.assertEqual(offered, ["da7"], done.stdout + done.stderr)
        self.assertIn("PICKED da7", done.stdout)
        self.assertEqual(left, {
            "da1": "a bundle store; 'opn-zclone clear-drive da1' clears it for reuse",
            "da3": "it is registered clone zclone-River; 'opn-zclone refresh-clone' refreshes it, and "
                   "'opn-zclone forget-clone zclone-River' frees it",
            "da4": self.STALE,
            "da6": "target (4.0 GiB) is below the 12.0 GiB minimum",
            "da8": "'/dev/da8p1' is mounted on '/media/stick'; unmount it first",
            "nda0": "a drive of zroot, the running system"})

    def test_a_typed_name_and_the_menu_give_one_answer(self):
        for kind in ("clone", "store", "primary"):
            left, offered, _ = self.menu(kind)
            for disk in ("da1", "da3", "da4", "da6", "da7", "da8", "nda0"):
                done = self.harness(GPART_LIST + "detect_source; target_check {} {} && echo TAKEN".format(disk, kind))
                if disk in offered:
                    self.assertIn("TAKEN", done.stdout, kind + " " + disk + done.stderr)
                else:
                    self.assertIn("{} cannot be used: {}".format(disk, left[disk]), done.stderr, kind + " " + disk)

    def test_create_store_takes_a_store_and_a_small_drive(self):
        left, offered, done = self.menu("store")
        self.assertEqual(offered, ["da1", "da6", "da7"], done.stderr)
        self.assertEqual(left["da3"], "it is registered clone zclone-River; 'opn-zclone forget-clone zclone-River' frees it first")
        self.assertEqual(left["da4"], self.STALE)

    def test_a_drive_taken_into_use_at_the_question_is_not_erased(self):
        # da7 is free when chosen; while the question waits, something opens it.
        body = (GPART_LIST + 'disk_exists() { true; }; partition_target() { echo "REACHED partition_target $1"; exit 0; }; '
                'confirm_exact() { printf "Type exactly \\"%s\\": " "$1"; read -r ans; [ "$ans" = "$1" ] || die "aborted by user"; '
                'echo r1w0e1 > "$FX/mode.da7"; }; detect_source; ')
        for command, answers in (("cmd_register da7", "Pine\nzclone-Pine\n"), ("cmd_store init da7", "zclone-store\n"),
                                 ("cmd_primary da7", "zroot\n")):
            write(os.path.join(self.fx, "mode.da7"), "r0w0e0")
            done = self.harness(body.replace("detect_source; ", "detect_source; " + ("POOL=zclone-K; assert_source_ok() { :; }; refuse_stock_labels() { :; }; " if "primary" in command else "")) + command,
                                answers=answers)
            self.assertEqual(done.returncode, 1, command + done.stdout + done.stderr)
            self.assertIn("da7 cannot be used: the system holds it open (geom Mode r1w0e1)", done.stderr, command)
            self.assertIn("nothing was changed", done.stderr, command)
            self.assertNotIn("REACHED", done.stdout, command)

    def test_a_stale_label_is_never_answered_with_forget_clone(self):
        for kind in ("clone", "store", "primary", "restore 1000000000 512"):
            left, _, _ = self.menu(kind)
            self.assertEqual(left["da4"], self.STALE, kind)


class CloneTwin(ZcloneCase):
    """refresh-clone and verify-clone refuse when another drive carries the same clone."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da3=(512, 64023257088), da5=(512, 64023257088), da9=(512, 31914983424))
        self.pool("zroot", "/dev/nda0p4")
        write(os.path.join(self.state, "registry"), "zclone-Fern|uuid-fern|9191|ident-da3|64023257088|2026-12-01 09:00:00\n")
        write(os.path.join(self.fx, "da3.labels"), "=>  40  9  da3  GPT  (60G)\n  4727848  9  4  zclone-Fern  (57G)\n")
        write(os.path.join(self.fx, "da3.list"), "4. Name: da3p4\n   rawuuid: uuid-fern\n")

    BODY = GPART_LIST.replace('list) [ -f "$FX/$2.list" ] && cat "$FX/$2.list" ;; ',
                              'list) [ -f "$FX/$2.list" ] && cat "$FX/$2.list" ;; show) [ $# -eq 2 ] && [ -f "$FX/$2.types" ] '
                              '&& { cat "$FX/$2.types"; return 0; }; command gpart "$@" ;; ') + \
        'zdb() { for a; do :; done; [ -f "$FX/zdb.${a#/dev/}" ] && cat "$FX/zdb.${a#/dev/}"; }; '

    def test_a_copy_with_the_same_label_and_rawuuid(self):
        write(os.path.join(self.fx, "da5.labels"), "=>  40  9  da5  GPT  (60G)\n  4727848  9  4  zclone-Fern  (57G)\n")
        write(os.path.join(self.fx, "da5.list"), "4. Name: da5p4\n   rawuuid: uuid-fern\n")
        done = self.harness(self.BODY + "identify_clone_disk da3; echo IDENTIFIED")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da3 and da5 both carry clone zclone-Fern with the same rawuuid (uuid-fern)", done.stderr)

    def test_a_copy_of_the_pool_under_another_label(self):
        write(os.path.join(self.fx, "da9.types"), "=>  40  9  da9  GPT  (30G)\n  40  9  1  freebsd-zfs  (30G)\n")
        write(os.path.join(self.fx, "zdb.da9p1"), "    name: 'zclone-Fern'\n    pool_guid: 9191\n")
        done = self.harness(self.BODY + "identify_clone_disk da3; echo IDENTIFIED")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da3 and da9 both hold the pool of clone zclone-Fern (GUID 9191)", done.stderr)

    def test_a_drive_alone_is_identified(self):
        write(os.path.join(self.fx, "da9.types"), "=>  40  9  da9  GPT  (30G)\n  40  9  1  freebsd-zfs  (30G)\n")
        write(os.path.join(self.fx, "zdb.da9p1"), "    name: 'tank'\n    pool_guid: 91910\n")
        done = self.harness(self.BODY + "identify_clone_disk da3; echo \"IDENTIFIED $LBL $GUID\"")
        self.assertIn("IDENTIFIED zclone-Fern 9191", done.stdout, done.stderr)


class NoMedia(ZcloneCase):
    """A card reader without a card is no drive."""

    def test_no_media_is_no_drive(self):
        # da2: a card reader with no card reports a size of 0; cd0: no disc, and diskinfo fails.
        self.disks(nda0=(512, 512110190592), da2=(512, 0), da3=(512, 31914983424))
        write(os.path.join(self.fx, "disks"), "nda0 da2 da3 cd0\n")
        done = self.harness('diskinfo() { [ "$1" != cd0 ] || { echo "diskinfo: /dev/cd0: Device not configured" >&2; return 1; }; '
                            'command diskinfo "$@"; }; for d in nda0 da2 da3 cd0; do disk_exists $d && echo $d; done; need_disk cd0')
        self.assertEqual(done.stdout.split(), ["nda0", "da3"], done.stderr)
        self.assertIn("no such drive: 'cd0'", done.stderr)


class SectionLabels(unittest.TestCase):
    """The boxed section labels: ASCII, within 100 columns, all listed in the header and found by one grep."""

    def test_the_labels_and_the_header_list_agree(self):
        with open(SCRIPT) as handle:
            text = handle.read()
        names = [line.strip("#").strip() for line in text.splitlines() if re.match(r"^#+  [A-Z]", line)]
        self.assertGreaterEqual(len(names), 16)
        header = text[:text.index("# Version: the VERSION line below")]
        listed = header.split("lists them):\n", 1)[1].replace("#", " ").replace("\n", " ")
        self.assertEqual([n.strip() for n in listed.rstrip(". \n").split(",")], names)
        for line in text.splitlines():
            if line.startswith("###"):
                self.assertLessEqual(len(line), 100, line)
        self.assertTrue(text.isascii())


class TwoStores(ZcloneCase):
    """With two store drives attached, nothing is mounted by the shared label."""

    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da1=(512, 64023257088), da2=(512, 128023257088))
        for disk in ("da1", "da2"):
            write(os.path.join(self.fx, disk + ".labels"),
                  "=>  40  9  {0}  GPT  (60G)\n  40  9  1  zclone-store  (60G)\n".format(disk))

    def test_two_stores_are_refused_and_one_is_named(self):
        for body in ("store_automount", "cmd_store mount", "CMD_GIVEN=wipe-store; cmd_erase wipe"):
            done = self.harness('STORE_MNT="$FX/storemnt"; ' + body)
            self.assertEqual(done.returncode, 1, body + done.stdout + done.stderr)
            self.assertIn("the drives da1 da2 are all bundle stores (labelled zclone-store); attach only the one to use", done.stderr)
        os.remove(os.path.join(self.fx, "da1.labels"))
        done = self.harness("one_store_disk && echo \"ONE $SD\"")
        self.assertEqual(done.stdout, "ONE da2\n", done.stderr)

    def test_the_store_is_mounted_by_its_own_partition(self):
        with open(SCRIPT) as handle:
            text = handle.read()
        self.assertNotIn('mount -t ufs -o noatime "/dev/gpt/${STORE_LABEL}"', text)
        self.assertEqual(text.count('mount -t ufs -o noatime "/dev/${SD}p1" "${STORE_MNT}"'), 2)

class MirrorHalf(PrimaryCase):
    """create-primary onto one half of an old zroot mirror: the other half is another system's drive."""

    def test_the_other_half_is_refused_though_it_shares_the_pool_guid(self):
        # zdb cannot read da9's label; zpool import shows both halves.
        self.disks(da0=(512, 8053063680), da1=(512, 64023257088), nda0=(512, 21474836480), da7=(512, 64023257088),
                   da9=(512, 21474836480))
        self.fx_write("importable", IMPORTABLE_OLD.replace("\tzroot       ONLINE\n\t  nda0p4    ONLINE\n",
                      "\tzroot       ONLINE\n\t  mirror-0  ONLINE\n\t    nda0p4  ONLINE\n\t    da9p4   ONLINE\n"))
        done = self.primary("nda0\nzroot\n")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("da9 holds a pool named zroot; remove that disk, or clear it first", done.stderr)
        self.assertNotIn("REACHED", done.stdout)

    def test_the_target_alone_in_zpool_import_is_its_own(self):
        done = self.primary("nda0\nzroot\n")
        self.assertIn("REACHED partition_target nda0", done.stdout, done.stderr)
        self.assertIn(str(OLD_POOL_GUID), IMPORTABLE_OLD)

# Drives as files: /dev/NAME is fx/dev.NAME for dd (both ways) and
# device_head; the scrub finds nothing.
DEVICE_FILES = ('scrub_pool() { :; }; '
                'dd() { i=""; o=""; for a; do case "$a" in if=*) i="${a#if=}" ;; of=*) o="${a#of=}" ;; esac; done; '
                'case "$i" in /dev/*) i="$FX/dev.${i#/dev/}" ;; esac; case "$o" in /dev/*) o="$FX/dev.${o#/dev/}" ;; esac; '
                '[ -f "$i" ] || { echo "dd: $i: No such file or directory" >&2; return 1; }; '
                'if [ -n "$o" ]; then cat "$i" > "$o"; [ ! -f "$FX/bad_write" ] || echo "one bad block" >> "$o"; else cat "$i"; fi; }; '
                'device_head() { head -c "$2" "$FX/dev.${1#/dev/}"; }; ')


class RestoreCheck(BundleStore):
    """restore-bundle ends with rescue's check (check_restored); the ESP is compared with the recorded checksum."""

    def setUp(self):
        super().setUp()
        # A protective MBR of a sector: boot code, then the partition table area.
        write(os.path.join(self.fx, "boot", "pmbr"), ("pmbr boot code " * 40)[:446] + "T" * 64 + "U\xaa")
        made = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.bundle = os.path.join(self.bundles, sorted(set(os.listdir(self.bundles)) - set(self.before))[0])
        self.received_fstab(PLAIN_FSTAB)
        with open(os.path.join(self.bundle, "gptzfsboot"), "rb") as handle:
            write_bytes(os.path.join(self.fx, "dev.da9p2"), handle.read() + b"\0" * 300)
        with open(os.path.join(self.bundle, "pmbr"), "rb") as handle:
            write_bytes(os.path.join(self.fx, "dev.da9"), handle.read()[:446] + b"da9's own partition table" + b"\0" * 40)

    def check(self):
        return self.harness(DEVICE_FILES + ('export_clone() {{ :; }}; check_restored da9 zclone-D "{}"; '
                                            'echo "differ=[$RC_DIFFER]"').format(self.bundle))

    def test_a_drive_as_in_the_bundle_differs_in_nothing(self):
        shutil.copy(os.path.join(self.bundle, "esp.img"), os.path.join(self.fx, "dev.da9p1"))
        self.assertIn("differ=[]", self.check().stdout)

    def test_the_esp_is_compared_with_the_recorded_checksum(self):
        # esp.img changed on the store after it was listed, and the drive
        # holds that changed image: the recorded checksum tells.
        with open(os.path.join(self.bundle, "esp.img"), "a") as handle:
            handle.write("changed on the store\n")
        shutil.copy(os.path.join(self.bundle, "esp.img"), os.path.join(self.fx, "dev.da9p1"))
        self.assertIn("differ=[EFI partition, ]", self.check().stdout)

    def test_each_part_that_differs_is_named(self):
        write(os.path.join(self.fx, "dev.da9p2"), "other boot code\n")
        write(os.path.join(self.fx, "dev.da9"), "Q" * 446)
        self.assertIn("differ=[EFI partition, legacy boot code, protective MBR, ]", self.check().stdout)

    def restore(self):
        return self.harness(DEVICE_FILES + 'disk_exists() {{ true; }}; detect_source; cmd_restore "{}" da9'.format(
            self.bundle), answers="D\nzclone-D\n")

    def clone_state(self):
        with open(os.path.join(self.state, "state-zclone-D")) as handle:
            return handle.read()

    def test_a_good_restore_says_match_and_what_was_proven(self):
        done = self.restore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("  MATCH  The whole pool read back with 0 errors;", done.stdout)
        self.assertIn("result=OK\nverified=the whole pool read back with 0 errors; the EFI partition, "
                      "legacy boot code and protective MBR are the bundle's\n", self.clone_state())

    def test_a_bad_write_says_different_and_ends_with_exit_1(self):
        write(os.path.join(self.fx, "bad_write"), "")
        done = self.restore()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("  DIFFERENT  Not as in the bundle: EFI partition. Do not rely on this drive.", done.stdout)
        self.assertIn("da9 is not as in the bundle", done.stderr)
        self.assertIn("result=DIFFERENT\nverified=not as in the bundle: EFI partition\n", self.clone_state())


def running(pid):
    """Is process PID alive (a zombie counts as ended)? Waits up to 5 s for it to end."""
    for _ in range(50):
        try:
            with open("/proc/{}/stat".format(pid)) as handle:
                if handle.read().rsplit(") ", 1)[1].startswith("Z"):
                    return False
        except FileNotFoundError:
            return False
        time.sleep(0.1)
    return True


def write_bytes(path, data):
    with open(path, "wb") as handle:
        handle.write(data)


def subprocess_label(case, label):
    done = subprocess.run(["dash", "-c", '. "$1"; valid_label "$2" && echo yes || echo no', "harness", case.library,
                           label], capture_output=True, text=True, env=case.env(), timeout=60)
    return done.stdout.strip()


if __name__ == "__main__":
    unittest.main()

# End of File #
