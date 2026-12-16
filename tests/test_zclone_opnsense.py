"""opn-zclone on OPNsense and elsewhere: the boot guard and the messages about the import at boot.

Same method as test_zclone_bundle.py, whose stand-ins and harness this
module uses. The copy of the script under test looks for OPNsense at
fx/opnsense-version (made executable by the OPNsense cases, absent in the
others), writes the guard under fx/rc.syshook.d/early and reads rc from
fx/rc, whose lines around the import and the early syshook are those of
OPNsense core's src/etc/rc.
Run: python3 -m unittest discover -s tests
"""

import hashlib
import os
import re
import stat
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import SCRIPT, VERIFY_STAND_IN, ZcloneCase, write

OPNSENSE_RC = """#!/bin/sh
	zpool import -Na; sleep 1
	zfs mount -va
# Execute the import syshook / plugin commands
/usr/local/etc/rc.syshook import
# Execute the early syshook / plugin commands
/usr/local/etc/rc.syshook early
# Execute the normal syshook / plugin commands
/usr/local/etc/rc.syshook start
"""

# The guard's text as opn-zclone embeds it (from 'cat > "$tmp" <<EOF' to
# 'EOF'), version 2 (it names opn-zclone). It must not change without a new
# HOOK_VERSION: hook_installed compares only that number, so a change
# without one would never reach an installed guard.
GUARD_TEXT_SHA256 = "5db6ccaf78b9efdafa7415a6725c4419f7981f3a34f6f37d59813d417cc8c110"

# The first lines of a version 1 guard, as zclone 20261011.2 installed it.
GUARD_ONE = ("#!/bin/sh\n# zclone-guard 1 - installed by zclone 20261011.2; reinstall with 'zclone install-guard'.\n"
             "#\n# OPNsense's rc runs 'zpool import -Na' then 'zfs mount -va', so a clone\nexit 0\n")

OPNSENSE_DISCONNECT = "    DISCONNECT da4 NOW. A clone drive left attached is imported over the running system at the next boot."


class OpnsenseCase(ZcloneCase):
    def setUp(self):
        super().setUp()
        self.disks(nda0=(512, 512110190592), da4=(512, 64023257088), da5=(512, 15938355200))
        self.hook = os.path.join(self.fx, "rc.syshook.d", "early", "00-zclone-guard")
        os.makedirs(os.path.join(self.fx, "altroot", "etc"))

    def be_opnsense(self):
        path = os.path.join(self.fx, "opnsense-version")
        write(path, "#!/bin/sh\necho 'OPNsense 26.7.10_2'\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        write(os.path.join(self.fx, "rc"), OPNSENSE_RC)

    def clone_end(self, disk):
        write(os.path.join(self.fx, "altroot", "etc", "fstab"),
              "/dev/gpt/efiboot0\t/boot/efi\tmsdosfs\trw\t2\t2\n/dev/gpt/swap0\tnone\tswap\tsw\t0\t0\n")
        done = self.harness(VERIFY_STAND_IN + "detect_source; clone_cycle {} zclone-A 4071825513".format(disk))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.split("\n==> ", 1)[1]


class Guard(OpnsenseCase):
    def test_the_embedded_guard_and_its_version_are_unchanged(self):
        with open(SCRIPT) as handle:
            text = handle.read()
        guard = re.search(r'(?ms)^\tcat > "\$tmp" <<EOF$.*?^EOF$', text).group(0)
        self.assertEqual(hashlib.sha256((guard + "\n").encode()).hexdigest(), GUARD_TEXT_SHA256)
        self.assertEqual(re.findall(r'(?m)^HOOK_VERSION="([0-9]+)"', text), ["2"])

    def test_install_guard_on_opnsense(self):
        self.be_opnsense()
        done = self.run_zclone("install-guard")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(self.hook) as handle:
            installed = handle.read()
        self.assertIn("# zclone-guard 2 - installed by opn-zclone ", installed)
        self.assertIn("reinstall with 'opn-zclone install-guard'.", installed)
        self.assertNotIn("'zclone ", installed)
        self.assertIn("rc ordering OK: 'zfs mount -va' at line 3, early syshook at line 6.", done.stdout)
        status = self.run_zclone("status")
        self.assertIn("Boot guard: installed (", status.stdout)

    def test_a_version_one_guard_is_outdated_and_rewritten(self):
        self.be_opnsense()
        os.makedirs(os.path.dirname(self.hook))
        write(self.hook, GUARD_ONE)
        os.chmod(self.hook, 0o755)
        self.assertIn("Boot guard: NOT installed", self.run_zclone("status").stdout)
        self.assertIn("WARNING: the boot guard is not installed (or is outdated)", self.harness("warn_if_no_hook").stdout)
        done = self.run_zclone("install-guard")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        with open(self.hook) as handle:
            self.assertTrue(handle.read().startswith("#!/bin/sh\n# zclone-guard 2 - installed by opn-zclone "))
        self.assertIn("Boot guard: installed (", self.run_zclone("status").stdout)
        self.assertEqual(self.harness("warn_if_no_hook").stdout, "")

    def test_install_guard_elsewhere_refuses_and_writes_nothing(self):
        done = self.run_zclone("install-guard")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("this system is not OPNsense", done.stderr)
        self.assertIn("nothing was installed", done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.fx, "rc.syshook.d")))

    def test_status_line(self):
        self.assertIn("Boot guard: not used (this system is not OPNsense)", self.run_zclone("status").stdout)
        self.be_opnsense()
        out = self.run_zclone("status").stdout
        self.assertIn("Boot guard: NOT installed; run 'opn-zclone install-guard'", out)
        self.assertNotIn("not used", out)

    def test_the_missing_guard_warning(self):
        self.assertEqual(self.harness("warn_if_no_hook").stdout, "")
        self.be_opnsense()
        self.assertIn("WARNING: the boot guard is not installed", self.harness("warn_if_no_hook").stdout)


class Messages(OpnsenseCase):
    def test_the_disconnect_line_after_a_clone_on_opnsense_is_the_same_for_fixed_and_removable(self):
        self.be_opnsense()
        camcontrol = os.path.join(self.bin, "camcontrol")
        write(camcontrol, '#!/bin/sh\ncase "$2" in\n'
              '  da4) echo "da4: <Lexar USB Flash Drive 1100> Fixed Direct Access SPC-4 SCSI device" ;;\n'
              '  da5) echo "da5: <Kingston DataTraveler 2.0 1.00> Removable Direct Access SPC-2 SCSI device" ;;\n'
              'esac\n')
        fixed = self.clone_end("da4")
        removable = self.clone_end("da5")
        self.assertIn("\n" + OPNSENSE_DISCONNECT + "\n", fixed)
        # Timestamps and elapsed seconds differ between the two runs.
        self.assertEqual(re.sub(r"\d", "0", fixed.replace("da4", "DISK")),
                         re.sub(r"\d", "0", removable.replace("da5", "DISK")))

    def test_the_disconnect_line_after_a_clone_elsewhere(self):
        end = self.clone_end("da4")
        self.assertIn("\n    DISCONNECT da4 NOW.\n", end)
        self.assertNotIn("imported", end)
        self.assertNotIn("at boot", end)

    def test_a_pool_imported_without_altroot(self):
        body = "detect_source; boot_imported_clone_pools() { echo zclone-A; }; "
        for opnsense in (False, True):
            if opnsense:
                self.be_opnsense()
            with self.subTest(opnsense=opnsense):
                source = self.harness(body + "assert_source_ok")
                cleanup = self.harness(body + "cmd_cleanup")
                for done in (source, cleanup):
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertEqual("install-guard" in done.stdout + done.stderr, opnsense)
                    self.assertIn("detach the clone drive", done.stdout + done.stderr)

    def test_the_bundle_readme_names_the_kind_of_system(self):
        for opnsense, kind in ((False, "a FreeBSD system"), (True, "an OPNsense system")):
            if opnsense:
                self.be_opnsense()
            store = os.path.join(self.tmp, "store-opnsense" if opnsense else "store-freebsd")
            os.makedirs(store)
            with self.subTest(opnsense=opnsense):
                done = self.run_zclone("create-bundle", store, "--keep", "1")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                folder = os.path.join(store, "zclone-bundles", sorted(os.listdir(os.path.join(store, "zclone-bundles")))[-1])
                with open(os.path.join(folder, "README.txt")) as handle:
                    self.assertTrue(handle.readline().startswith("opn-zclone bundle - a restorable copy of " + kind + " "))


if __name__ == "__main__":
    unittest.main()

# End of File #
