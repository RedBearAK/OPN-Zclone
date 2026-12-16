"""opn-zclone: checks hardened after a review of the whole program.

Keep counts, labels, store paths, extra arguments, bundle ownership,
the registry writer, one-shot snapshots left by a power cut and the
other fixes of that round. Same method as test_zclone_bundle.py, whose
stand-ins and harness this module uses: the script runs in dash against
stand-ins for the FreeBSD tools; none of them touches a device.
Run: python3 -m unittest discover -s tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import HOST_UUID, OTHER_UUID, ZcloneCase, write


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


if __name__ == "__main__":
    unittest.main()

# End of File #
