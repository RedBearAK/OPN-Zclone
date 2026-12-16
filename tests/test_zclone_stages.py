"""opn-zclone: which stage a failed pipe is blamed on, signals, unfinished bundles, .eli swap.

Same method as test_zclone_bundle.py, whose stand-ins and harness this
module uses: the script runs in dash against stand-ins for the FreeBSD
tools. The stand-in zfs send writes more than a pipe holds, so a reader
that quits early breaks its pipe and it fails the way a real send does
(it records that in fx/send_broken); the stand-in receive and age can
quit early, fail after reading everything, or succeed.
Run: python3 -m unittest discover -s tests
"""

import os
import pty
import select
import signal
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import HOST_UUID, VERIFY_STAND_IN, ZcloneCase, write

PLAIN_FSTAB = "/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0\tnone\tswap\tsw\t0\t0\n"
ELI_FSTAB = ("# Device\tMountpoint\tFStype\tOptions\tDump\tPass#\n"
             "/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0.eli\tnone\tswap\tsw\t0\t0\n")

# For the tests of what a restore receives: the check after it (scrub, EFI
# partition and boot code read from the drive) only exports the pool and
# finds nothing; it is tested in test_zclone_hardening.py and the rescue tests.
CHECK_STAND_IN = 'check_restored() { export_clone "$2"; RC_DIFFER=""; VF_PROBLEM=""; }; '


class StageCase(ZcloneCase):
    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088), da9=(512, 250059350016))
        self.altroot = os.path.join(self.fx, "altroot")
        os.makedirs(os.path.join(self.altroot, "etc"))

    def mode(self, name, value):
        write(os.path.join(self.fx, name + "_mode"), value)

    def source_fstab(self, text):
        write(os.path.join(self.fx, "fstab"), text)

    def received_fstab(self, text):
        """The fstab of the root dataset as the receive left it under the altroot."""
        write(os.path.join(self.altroot, "etc", "fstab"), text)

    def clone_fstab(self):
        with open(os.path.join(self.altroot, "etc", "fstab")) as handle:
            return handle.read()

    def send_broke(self):
        return os.path.exists(os.path.join(self.fx, "send_broken"))

    def flag_files(self):
        return [f for f in os.listdir(self.state) if f.startswith(".")]


class SendToPool(StageCase):
    """send_to_pool, used by refresh-clone, create-clone and create-primary."""

    SEND = "detect_source; send_to_pool 0 zclone-A -R -c zroot@zclone-A-20261215093000"

    def test_a_good_send_and_receive(self):
        done = self.harness(self.SEND + "; echo returned")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("returned", done.stdout)
        self.assertGreater(os.path.getsize(os.path.join(self.fx, "received")), 65536)

    def test_a_failing_send_is_blamed_on_the_send(self):
        self.mode("send", "fail")
        done = self.harness(self.SEND)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("ERROR: zfs send to zclone-A failed", done.stderr)
        self.assertNotIn("receive", done.stderr)
        self.assertEqual(self.flag_files(), [])

    def test_a_receive_that_fails_after_reading_everything_is_blamed_on_the_receive(self):
        self.mode("recv", "late")
        done = self.harness(self.SEND)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertFalse(self.send_broke())
        self.assertIn("ERROR: zfs receive into zclone-A failed", done.stderr)
        self.assertNotIn("zfs send to", done.stderr)

    def test_a_receive_that_quits_early_breaks_the_send_and_both_are_named(self):
        self.mode("recv", "early")
        done = self.harness(self.SEND)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertTrue(self.send_broke(), "the stand-in send did not meet a broken pipe")
        self.assertIn("zfs send and zfs receive into zclone-A both stopped", done.stderr)
        self.assertNotIn("zfs send to zclone-A failed", done.stderr)
        self.assertIn("out of space", done.stderr)
        self.assertEqual(self.flag_files(), [])


class BundleStore(StageCase):
    """A store directory with one older bundle of this system."""

    def setUp(self):
        super().setUp()
        self.store = os.path.join(self.tmp, "store")
        self.bundles = os.path.join(self.store, "zclone-bundles")
        older = os.path.join(self.bundles, "fw-20261102T031500Z")
        os.makedirs(older)
        write(os.path.join(older, "manifest"),
              "zclone_bundle=1\nbundle_format=1\ncreated_epoch=1762053300\nhostname=fw\ngroup={}\n"
              "stream_file=stream.zfs\nstream_bytes=10\nmin_restore_bytes=1\nstream_encryption=none\n".format(HOST_UUID))
        write(os.path.join(older, "SHA256"), "")
        self.before = sorted(os.listdir(self.bundles))

    def snapshots(self):
        with open(os.path.join(self.fx, "snaps")) as handle:
            return handle.read().split()


class EncryptedBundleStages(BundleStore):
    def test_an_age_that_quits_early_breaks_the_send_and_both_are_named(self):
        self.mode("age", "early")
        done = self.run_zclone("create-bundle", self.store, "--recipient", "age1quitsearly3", "--keep", "1")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertTrue(self.send_broke(), "the stand-in send did not meet a broken pipe")
        self.assertIn("zfs send of zroot@bundle-", done.stderr)
        self.assertIn("and age both stopped", done.stderr)
        self.assertNotIn("failed; the stream", done.stderr)
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before)
        self.assertEqual(self.snapshots(), [])
        self.assertEqual(self.flag_files(), [])


class Interrupted(BundleStore):
    """A signal while create-bundle writes the stream, sent like Ctrl+C or a hangup: to the whole group."""

    def interrupt(self, sig, *args):
        self.mode("send", "slow")
        started = os.path.join(self.fx, "send_started")
        proc = subprocess.Popen(["dash", self.script, "create-bundle", self.store] + list(args),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=self.env(), start_new_session=True)
        try:
            deadline = time.monotonic() + 20
            while not os.path.exists(started) and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertTrue(os.path.exists(started), "the send never started")
            # The run is now inside its stream write, with the bundle directory
            # and the one-shot snapshot in place.
            self.assertEqual(len(os.listdir(self.bundles)), len(self.before) + 1)
            self.assertEqual(len(self.snapshots()), 1)
            os.killpg(proc.pid, sig)
            out, err = proc.communicate(timeout=30)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
        return proc.returncode, out, err

    def check_cleaned(self, code, out, err, want, name):
        self.assertEqual(code, want, out + err)
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before, "the unfinished bundle was left")
        self.assertEqual(self.snapshots(), [], "the one-shot snapshot was left")
        self.assertEqual(self.flag_files(), [])
        self.assertIn("INTERRUPTED ({}, exit {}) during: write stream to".format(name, want), out)
        self.assertNotIn("bundle written", out)
        with open(os.path.join(self.state, "zclone.log")) as handle:
            log = handle.read()
        self.assertIn("removed incomplete bundle", log)
        self.assertIn("removed one-shot snapshot", log)

    def test_ctrl_c_on_a_plain_bundle(self):
        self.check_cleaned(*self.interrupt(signal.SIGINT, "--keep", "1"), 130, "INT")

    def test_term_on_an_encrypted_bundle(self):
        self.check_cleaned(*self.interrupt(signal.SIGTERM, "--recipient", "age1termed5"), 143, "TERM")

    def test_hangup_on_a_plain_bundle(self):
        self.check_cleaned(*self.interrupt(signal.SIGHUP), 129, "HUP")

    def test_hangup_with_the_terminal_gone_still_cleans_up(self):
        """An ssh session that drops: the terminal is closed before the hangup, so every message fails to write."""
        self.mode("send", "slow")
        started = os.path.join(self.fx, "send_started")
        master, slave = pty.openpty()
        proc = subprocess.Popen(["dash", self.script, "create-bundle", self.store, "--keep", "3"],
                                stdin=slave, stdout=slave, stderr=slave, env=self.env(), start_new_session=True)
        os.close(slave)
        try:
            deadline = time.monotonic() + 20
            while not os.path.exists(started) and proc.poll() is None and time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        os.read(master, 65536)
                    except OSError:
                        pass
            self.assertTrue(os.path.exists(started), "the send never started")
            os.close(master)
            os.killpg(proc.pid, signal.SIGHUP)
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        self.assertEqual(proc.returncode, 129)
        self.assertEqual(sorted(os.listdir(self.bundles)), self.before, "the unfinished bundle was left")
        self.assertEqual(self.snapshots(), [], "the one-shot snapshot was left")
        self.assertEqual(self.flag_files(), [])
        with open(os.path.join(self.state, "zclone.log")) as handle:
            log = handle.read()
        self.assertIn("INTERRUPTED (HUP, exit 129)", log)
        self.assertIn("removed incomplete bundle", log)
        self.assertIn("removed one-shot snapshot", log)


class RestoreWithAge(BundleStore):
    """A bundle written with --recipient and restored with --identity, up to the end."""

    def setUp(self):
        super().setUp()
        self.source_fstab(ELI_FSTAB)
        made = self.run_zclone("create-bundle", self.store, "--recipient", "age1roundtrip9", "--keep", "all")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.bundle = os.path.join(self.bundles, sorted(set(os.listdir(self.bundles)) - set(self.before))[0])
        with open(os.path.join(self.bundle, "stream.zfs.age")) as handle:
            self.plain_stream = handle.read().split("\n", 1)[1]
        self.received_fstab(ELI_FSTAB)
        write(os.path.join(self.fx, "key.txt"), "AGE-SECRET-KEY-STANDIN\n")
        os.remove(os.path.join(self.fx, "send_broken")) if os.path.exists(os.path.join(self.fx, "send_broken")) else None

    def restore(self):
        body = CHECK_STAND_IN + ('disk_exists() {{ true; }}; detect_source; '
                'cmd_restore "$FX/../store/zclone-bundles/{}" da9 --identity "$FX/key.txt"; echo restored').format(
                    os.path.basename(self.bundle))
        return self.harness(body, answers="B\nzclone-B\n")

    def test_a_good_restore_receives_the_stream_and_keeps_encrypted_swap(self):
        done = self.restore()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("restored", done.stdout)
        with open(os.path.join(self.fx, "received")) as handle:
            self.assertEqual(handle.read(), self.plain_stream)
        fstab = self.clone_fstab()
        self.assertIn("/dev/gpt/zclone-B-swap.eli\tnone\tswap\tsw\t0\t0\n", fstab)
        self.assertIn("/dev/gpt/zclone-B-efi\t/boot/efi\t", fstab)
        self.assertNotIn("swap0", fstab)
        with open(os.path.join(self.state, "registry")) as handle:
            self.assertTrue(handle.read().startswith("zclone-B|"))

    def test_a_wrong_identity_is_named_by_age_and_not_asserted(self):
        self.mode("age", "wrong")
        done = self.restore()
        self.assertEqual(done.returncode, 1, done.stdout)
        # age gives no stream, so the real receive fails too: both stopped.
        self.assertIn("age -d and zfs receive into zclone-B both stopped", done.stderr)
        self.assertIn("no identity matched", done.stderr)

    def test_an_age_that_fails_after_its_output_is_blamed_on_age(self):
        self.mode("age", "late")
        done = self.restore()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("ERROR: age -d failed on", done.stderr)
        self.assertNotIn("both stopped", done.stderr)

    def test_a_receive_that_quits_early_is_not_called_a_wrong_passphrase(self):
        self.mode("recv", "early")
        done = self.restore()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("age -d and zfs receive into zclone-B both stopped", done.stderr)
        self.assertNotIn("wrong passphrase", done.stderr)
        self.assertEqual(self.flag_files(), [])

    def test_a_receive_that_fails_after_reading_everything_is_blamed_on_the_receive(self):
        self.mode("recv", "late")
        done = self.restore()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("ERROR: zfs receive into zclone-B failed", done.stderr)
        self.assertNotIn("age -d", done.stderr)


class OlderBundle(BundleStore):
    """A bundle written before the rename carries its copy of the script as 'zclone'."""

    def test_it_verifies_and_restores(self):
        made = self.run_zclone("create-bundle", self.store, "--keep", "all")
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        name = sorted(set(os.listdir(self.bundles)) - set(self.before))[0]
        folder = os.path.join(self.bundles, name)
        os.rename(os.path.join(folder, "opn-zclone"), os.path.join(folder, "zclone"))
        with open(os.path.join(folder, "SHA256")) as handle:
            listed = handle.read()
        self.assertIn("  opn-zclone\n", listed)
        write(os.path.join(folder, "SHA256"), listed.replace("  opn-zclone\n", "  zclone\n"))
        self.received_fstab(PLAIN_FSTAB)
        done = self.harness(CHECK_STAND_IN + 'disk_exists() {{ true; }}; detect_source; cmd_restore "$FX/../store/zclone-bundles/{}" da9'
                            .format(name), answers="C\nzclone-C\n")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("  ok  zclone\n", done.stdout)
        self.assertIn("==> da9 restored from " + name, done.stdout)


class EncryptedSwap(StageCase):
    """An fstab swap entry ending in .eli keeps it on the clone."""

    def run_cycle(self, fstab):
        self.source_fstab(fstab)
        self.received_fstab(fstab)
        return self.harness(VERIFY_STAND_IN + "detect_source; clone_cycle da4 zclone-A 4071825513")

    def test_a_clone_of_encrypted_swap_keeps_the_eli(self):
        done = self.run_cycle(ELI_FSTAB)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        fstab = self.clone_fstab()
        self.assertIn("/dev/gpt/zclone-A-swap.eli\tnone\tswap\tsw\t0\t0\n", fstab)
        self.assertIn("/dev/gpt/zclone-A-efi\t/boot/efi\t", fstab)
        self.assertIn("# Device\tMountpoint", fstab)

    def test_a_clone_of_plain_swap_stays_plain(self):
        done = self.run_cycle(PLAIN_FSTAB)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        fstab = self.clone_fstab()
        self.assertIn("/dev/gpt/zclone-A-swap\tnone\tswap\tsw\t0\t0\n", fstab)
        self.assertNotIn(".eli", fstab)

    def test_stock_naming_keeps_the_eli(self):
        """create-primary's fix-up: pool zroot, labels efiboot0 and swap0, from a clone's fstab."""
        clone_fstab = "/dev/gpt/zclone-A-efi\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/zclone-A-swap.eli\tnone\tswap\tsw\t0\t0\n"
        self.received_fstab(clone_fstab)
        done = self.harness('ALTROOT="$FX/altroot"; fixup_clone_root zroot/ROOT/default zroot efiboot0 swap0 '
                            'zclone-A /dev/gpt/zclone-A-efi /dev/gpt/zclone-A-swap.eli')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.clone_fstab(),
                         "/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0.eli\tnone\tswap\tsw\t0\t0\n")


if __name__ == "__main__":
    unittest.main()

# End of File #
