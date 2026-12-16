"""opn-zclone install, update, update --check and update --undo.

Same method as test_zclone_bundle.py, whose stand-ins and harness this
module uses. The copy of the script under test installs itself at
fx/sbin/opn-zclone and its configd action at fx/actions.d/; fetch serves
the files in fx/release/ (or says what FreeBSD's fetch says when it
cannot), install copies and sets the mode, service and ps are stand-ins,
and TMPDIR is a folder of the test, so leftovers can be seen.
Run: python3 -m unittest discover -s tests
"""

import hashlib
import os
import select
import shutil
import signal
import stat
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import SH, ZcloneCase, write

EXTRA_STUBS = {
    "install": r'''mode=""; fail=0
[ -f "$FX/install_fail" ] && fail=1
while [ $# -gt 2 ]; do case "$1" in -m) mode="$2"; shift ;; -o|-g) shift ;; esac; shift; done
[ "$fail" -eq 0 ] || { echo "install: $2: Read-only file system" >&2; exit 1; }
cat "$1" > "$2" || exit 1
chmod "$mode" "$2"''',
    "service": 'echo "service $*" >> "$FX/service.log"',
    "fetch": r'''out=""; url=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -T) shift ;; -q) ;; *) url="$1" ;; esac; shift; done
echo "$url" >> "$FX/fetch.log"
case "$(cat "$FX/fetch_mode" 2>/dev/null)" in
  offline) echo "fetch: $url: No address record" >&2; exit 1 ;;
  refused) echo "fetch: $url: Connection refused" >&2; exit 1 ;;
esac
name="${url##*/}"
[ -f "$FX/release/$name" ] || { echo "fetch: $url: Not Found" >&2; exit 1; }
cat "$FX/release/$name" > "$out"''',
    # The test's lines, then two for this run as FreeBSD's ps shows it: the
    # shell itself and the subshell that runs ps (dash forks one for $(...)).
    "ps": r'''[ -f "$FX/ps" ] && cat "$FX/ps"
if [ -f "$FX/ps_self" ]; then
  grand="$(awk '{ print $4 }' "/proc/$PPID/stat")"
  echo "$grand 1 /bin/sh /usr/local/sbin/opn-zclone update"
  echo "$PPID $grand /bin/sh /usr/local/sbin/opn-zclone update"
fi
exit 0''',
}

OPNSENSE_RC = "#!/bin/sh\n\tzpool import -Na\n\tzfs mount -va\n/usr/local/etc/rc.syshook early\n"

# An opn-zclone from before install existed: install-guard only.
OLD_WITHOUT_INSTALL = """#!/bin/sh
#
# opn-zclone - maintain bootable ZFS clones (a stand-in for 20261215.3)
VERSION="20261215.3"
case "$1" in
	install-guard) echo "install-guard of 20261215.3" >> "$FX/old.log" ;;
	*) exit 64 ;;
esac

# End of File #
"""


class InstallCase(ZcloneCase):
    def setUp(self):
        super().setUp()
        for tool in ("mktemp", "cmp", "readlink", "ls"):
            if not os.path.lexists(os.path.join(self.bin, tool)):
                os.symlink(shutil.which(tool), os.path.join(self.bin, tool))
        os.symlink(SH, os.path.join(self.bin, "sh"))
        for name, body in EXTRA_STUBS.items():
            path = os.path.join(self.bin, name)
            write(path, "#!/bin/sh\n" + body + "\n")
            os.chmod(path, 0o755)
        self.sbin = os.path.join(self.fx, "sbin")
        self.actions = os.path.join(self.fx, "actions.d")
        self.release = os.path.join(self.fx, "release")
        self.tmpdir = os.path.join(self.tmp, "tmpdir")
        self.download = os.path.join(self.tmp, "download")
        for folder in (self.sbin, self.actions, self.release, self.tmpdir, self.download):
            os.makedirs(folder)
        self.installed = os.path.join(self.sbin, "opn-zclone")
        self.action = os.path.join(self.actions, "actions_zclone.conf")
        self.previous = os.path.join(self.state, "opn-zclone.previous")
        with open(self.script) as handle:
            text = handle.read()
        for old, new in (('INSTALL_PATH="/usr/local/sbin/opn-zclone"', 'INSTALL_PATH="{}"'.format(self.installed)),
                         ('ACTION_FILE="/usr/local/opnsense/service/conf/actions.d/actions_zclone.conf"',
                          'ACTION_FILE="{}"'.format(self.action))):
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        self.text = text
        self.version = self.version_of(text)
        write(self.script, text)
        write(self.library, text.split("# ---------------------------------------------------------------- main")[0])

    @staticmethod
    def version_of(text):
        return [line for line in text.splitlines() if line.startswith("VERSION=")][0].split('"')[1]

    def variant(self, version, entries=(), action_description=None):
        """The script under test as another VERSION, with changelog ENTRIES (version, text) added on top."""
        text = self.text.replace('VERSION="{}"'.format(self.version), 'VERSION="{}"'.format(version))
        added = "".join("#   {:<10}  {}\n".format(v, line) for v, line in entries)
        text = text.replace("# --- changelog ---\n", "# --- changelog ---\n" + added, 1)
        if action_description:
            text = text.replace("'description:opn-zclone: bundle to the store drive'",
                                "'description:{}'".format(action_description))
        return text

    def env(self):
        env = super().env()
        env["TMPDIR"] = self.tmpdir
        return env

    def be_opnsense(self):
        path = os.path.join(self.fx, "opnsense-version")
        write(path, "#!/bin/sh\necho 'OPNsense 26.7.10_2'\n")
        os.chmod(path, 0o755)
        write(os.path.join(self.fx, "rc"), OPNSENSE_RC)

    def run_file(self, path, *args, answers=""):
        return subprocess.run(["dash", path] + list(args), capture_output=True, text=True, input=answers,
                              env=self.env(), timeout=60)

    def first_install(self, text=None):
        path = os.path.join(self.download, "opn-zclone")
        write(path, text if text is not None else self.text)
        done = self.run_file(path, "install")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def publish(self, text, checksum=None):
        write(os.path.join(self.release, "opn-zclone"), text)
        digest = checksum or hashlib.sha256(text.encode()).hexdigest()
        write(os.path.join(self.release, "opn-zclone.sha256"), "SHA256 (opn-zclone) = {}\n".format(digest))

    def read(self, path):
        with open(path) as handle:
            return handle.read()

    def action_text(self):
        """The configd action as this version of the script writes it (its action-text command)."""
        done = self.run_file(self.script, "action-text")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def restarts(self):
        path = os.path.join(self.fx, "service.log")
        return self.read(path).count("service configd restart") if os.path.exists(path) else 0

    def assert_no_leftovers(self):
        self.assertEqual(os.listdir(self.tmpdir), [])
        self.assertEqual([n for n in os.listdir(self.sbin) if n != "opn-zclone"], [])
        self.assertEqual([n for n in os.listdir(self.actions) if n != "actions_zclone.conf"], [])
        self.assertEqual([n for n in os.listdir(self.state) if n.startswith(".")], [])


class Install(InstallCase):
    def test_a_fresh_install_on_opnsense(self):
        self.be_opnsense()
        done = self.first_install()
        self.assertEqual(self.read(self.installed), self.text)
        self.assertEqual(stat.S_IMODE(os.stat(self.installed).st_mode), 0o755)
        self.assertTrue(os.path.exists(os.path.join(self.fx, "rc.syshook.d", "early", "00-zclone-guard")))
        self.assertEqual(self.read(self.action), self.action_text())
        self.assertEqual(self.restarts(), 1)
        out = done.stdout
        self.assertIn("script      '{}': installed".format(self.installed), out)
        self.assertIn("boot guard  installed (version 2)", out)
        self.assertIn("cron action installed", out)
        self.assertIn("  rehash ", out)
        self.assertIn("opn-zclone list-drives", out)
        self.assertIn("System > Settings > Cron", out)
        self.assertIn('command "opn-zclone: bundle to the store drive".', out)
        self.assert_no_leftovers()

    def test_a_repeat_install_changes_nothing(self):
        self.be_opnsense()
        self.first_install()
        watched = (self.installed, self.action, os.path.join(self.fx, "rc.syshook.d", "early", "00-zclone-guard"))
        before = [(self.read(p), os.stat(p).st_mtime_ns) for p in watched]
        time.sleep(0.05)
        again = self.run_file(self.installed, "install")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("already in place (run from there)", again.stdout)
        self.assertIn("boot guard  already installed", again.stdout)
        self.assertIn("cron action already in place", again.stdout)
        self.assertNotIn("rehash", again.stdout)
        downloaded = self.run_file(os.path.join(self.download, "opn-zclone"), "install")
        self.assertEqual(downloaded.returncode, 0, downloaded.stdout + downloaded.stderr)
        self.assertIn("already in place, unchanged", downloaded.stdout)
        self.assertEqual([(self.read(p), os.stat(p).st_mtime_ns) for p in watched], before)
        self.assertEqual(self.restarts(), 1)
        self.assert_no_leftovers()

    def test_not_opnsense_installs_the_script_only(self):
        done = self.first_install()
        self.assertEqual(self.read(self.installed), self.text)
        self.assertFalse(os.path.exists(os.path.join(self.fx, "rc.syshook.d")))
        self.assertFalse(os.path.exists(self.action))
        self.assertEqual(self.restarts(), 0)
        self.assertIn("Plain FreeBSD\nis untested; only the script was installed.", done.stdout)
        self.assertNotIn("System > Settings > Cron", done.stdout)

    def test_an_edited_action_file_is_kept(self):
        self.be_opnsense()
        self.first_install(self.variant("20261215.2", action_description="opn-zclone: an older wording"))
        edited = self.action_text().replace("--auto-prune", "--auto-prune --recipient age1qexample")
        write(self.action, edited)
        done = self.run_file(self.script, "install")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read(self.action), edited)
        self.assertIn("cron action LEFT AS IT IS", done.stdout)
        self.assertIn("  rm '{}'\n  opn-zclone install".format(self.action), done.stdout)
        self.assertEqual(self.restarts(), 1)
        self.assertEqual(self.read(self.installed), self.text)

    def test_the_stock_action_of_the_replaced_version_is_updated(self):
        self.be_opnsense()
        self.first_install(self.variant("20261215.2", action_description="opn-zclone: an older wording"))
        self.assertIn("description:opn-zclone: an older wording\n", self.read(self.action))
        done = self.run_file(self.script, "install")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("cron action updated to this version's", done.stdout)
        self.assertEqual(self.read(self.action), self.action_text())
        self.assertEqual(self.restarts(), 2)
        self.assert_no_leftovers()

    def test_a_link_or_folder_at_the_target_is_refused(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        write(elsewhere, "someone's script\n")
        os.symlink(elsewhere, self.installed)
        done = self.run_file(self.script, "install")
        self.assertEqual(done.returncode, 1)
        self.assertIn("is a symbolic link (to '{}')".format(elsewhere), done.stderr)
        self.assertTrue(os.path.islink(self.installed))
        self.assertEqual(self.read(elsewhere), "someone's script\n")
        os.remove(self.installed)
        os.makedirs(self.installed)
        done = self.run_file(self.script, "install")
        self.assertEqual(done.returncode, 1)
        self.assertIn("exists and is not a plain file", done.stderr)

    def test_no_zfs_root_is_refused(self):
        write(os.path.join(self.fx, "mounts"), "/dev/gpt/rootfs on / (ufs, local, soft-updates)\n")
        done = self.run_file(self.script, "install")
        self.assertEqual(done.returncode, 1)
        self.assertIn("/ is not on ZFS", done.stderr)
        self.assertFalse(os.path.exists(self.installed))
        self.assertNotIn("cleanup-clone", done.stdout + done.stderr)

    def test_a_cut_off_download_is_not_installed(self):
        path = os.path.join(self.download, "opn-zclone")
        write(path, self.text.rsplit("# End of File #", 1)[0])
        done = self.run_file(path, "install")
        self.assertEqual(done.returncode, 1)
        self.assertIn("is incomplete", done.stderr)
        self.assertFalse(os.path.exists(self.installed))


class Update(InstallCase):
    NEWER = "20991231.10"

    def setUp(self):
        super().setUp()
        self.be_opnsense()
        self.first_install()
        self.new_text = self.variant(self.NEWER, entries=((self.NEWER, "a change worth reading"),
                                                          ("20991231.9", "an earlier change")))

    def update(self, *args, answers="yes\n"):
        return self.run_file(self.installed, "update", *args, answers=answers)

    def assert_unchanged(self):
        self.assertEqual(self.read(self.installed), self.text)
        self.assertFalse(os.path.exists(self.previous))
        self.assert_no_leftovers()

    def test_a_good_update(self):
        self.publish(self.new_text)
        done = self.update()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read(self.installed), self.new_text)
        self.assertEqual(self.read(self.previous), self.text)
        out = done.stdout
        self.assertIn("Fetching 'https://github.com/RedBearAK/OPN-Zclone/releases/latest/download/opn-zclone' (fetch gives up after 30 s", out)
        self.assertIn("Checksum matches", out)
        self.assertIn("Installed: {}\nNew:       {}".format(self.version, self.NEWER), out)
        self.assertIn("20991231.10  a change worth reading", out)
        self.assertIn("20991231.9  an earlier change", out)
        self.assertNotIn("  {}  the script installs".format(self.version), out)
        self.assertIn("Running the new version's install:", out)
        self.assertNotIn("rehash", out)
        self.assertIn("already in place", out)
        self.assert_no_leftovers()

    def test_the_same_version_stops(self):
        self.publish(self.text)
        done = self.update(answers="")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("the same version; nothing to do", done.stdout)
        self.assert_unchanged()

    def test_an_older_release_is_refused(self):
        self.publish(self.variant("20261215.3"))
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("older than the installed", done.stderr)
        self.assertIn("opn-zclone update --undo", done.stderr)
        self.assert_unchanged()

    def test_declined(self):
        self.publish(self.new_text)
        done = self.update(answers="no\n")
        self.assertEqual(done.returncode, 1)
        self.assertIn("aborted by user", done.stderr)
        self.assert_unchanged()

    def test_a_wrong_checksum(self):
        self.publish(self.new_text, checksum="0f" * 32)
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("the checksum does not match", done.stderr)
        self.assertNotIn("signed", done.stdout + done.stderr)
        self.assert_unchanged()

    def test_a_cut_off_release_with_its_own_checksum(self):
        self.publish(self.new_text[: len(self.new_text) - 300])
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("is incomplete: it does not end with the line", done.stderr)
        self.assert_unchanged()

    def test_a_web_page_instead_of_the_script(self):
        page = os.path.join(self.tmp, "page.html")
        write(page, "<!DOCTYPE html>\n<html><body>Sign in to the hotel network</body></html>\n")
        done = self.update(page)
        self.assertEqual(done.returncode, 1)
        self.assertIn("is not a shell script", done.stderr)
        self.publish("<!DOCTYPE html>\n<html>rate limited</html>\n", checksum="see the web page")
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("holds no SHA-256 value", done.stderr)
        self.assert_unchanged()

    def test_fetch_failing(self):
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("fetch said: fetch: https://", done.stderr)
        self.assertIn("'opn-zclone' was not found at", done.stderr)
        write(os.path.join(self.fx, "fetch_mode"), "offline")
        done = self.update()
        self.assertIn("could not reach the download server", done.stderr)
        write(os.path.join(self.fx, "fetch_mode"), "refused")
        self.publish(self.new_text)
        done = self.update()
        self.assertIn("could not reach the download server", done.stderr)
        self.assert_unchanged()

    def test_a_local_file_needs_no_checksum(self):
        path = os.path.join(self.tmp, "carried-over")
        write(path, self.new_text)
        done = self.update(path)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("a local file: no checksum to compare", done.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.fx, "fetch.log")))
        self.assertEqual(self.read(self.installed), self.new_text)

    def test_another_run_is_refused_and_this_one_is_not(self):
        self.publish(self.new_text)
        write(os.path.join(self.fx, "ps"),
              "  812     1 /usr/sbin/cron -s\n"
              " 4242  4100 /bin/sh /usr/local/sbin/opn-zclone create-bundle --auto-prune\n"
              " 4300  4299 vi /usr/local/sbin/opn-zclone\n")
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("  4242: /bin/sh /usr/local/sbin/opn-zclone create-bundle --auto-prune", done.stderr)
        self.assertNotIn("4300", done.stderr)
        self.assert_unchanged()
        os.remove(os.path.join(self.fx, "ps"))
        write(os.path.join(self.fx, "pools"), "zroot\nzclone-A\n")
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("imported by a run in progress", done.stderr)
        self.assert_unchanged()
        write(os.path.join(self.fx, "pools"), "zroot\n")
        write(os.path.join(self.fx, "ps_self"), "")
        done = self.update()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read(self.installed), self.new_text)

    def test_the_new_install_failing_leaves_the_old_script(self):
        self.publish(self.new_text)
        # The version an earlier update kept stays kept.
        older = self.variant("20261215.2")
        write(self.previous, older)
        write(os.path.join(self.fx, "install_fail"), "")
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertIn("is a whole script", done.stderr)
        self.assertEqual(self.read(self.installed), self.text)
        self.assertEqual(self.read(self.previous), older)
        self.assertNotIn("Kept ", done.stdout)
        self.assert_no_leftovers()

    def test_a_failure_after_the_script_is_in_place_leaves_the_new_one(self):
        new = self.new_text.replace("'description:opn-zclone: bundle to the store drive'",
                                    "'description:opn-zclone: a new wording'")
        self.publish(new)
        os.chmod(self.actions, 0o500)
        self.addCleanup(os.chmod, self.actions, 0o755)
        done = self.update()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.read(self.installed), new)
        self.assertEqual(self.read(self.previous), self.text)
        self.assertEqual(os.listdir(self.tmpdir), [])

    def test_ctrl_c_at_the_question(self):
        self.publish(self.new_text)
        proc = subprocess.Popen(["dash", self.installed, "update"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=self.env())
        seen = b""
        deadline = time.time() + 30
        while b"Type exactly" not in seen and time.time() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 1)
            if ready:
                seen += os.read(proc.stdout.fileno(), 4096)
        self.assertIn(b"Type exactly", seen)
        proc.send_signal(signal.SIGINT)
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130)
        self.assert_unchanged()


class Check(InstallCase):
    def setUp(self):
        super().setUp()
        self.first_install()

    def test_an_update_exists(self):
        self.publish(self.variant("20991231"))
        done = self.run_file(self.installed, "update", "--check")
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("Installed:      {}\nNewest release: 20991231\nAn update is available".format(self.version), done.stdout)
        self.assertEqual(self.read(os.path.join(self.fx, "fetch.log")).count("\n"), 1)
        self.assertEqual(self.read(self.installed), self.text)
        self.assertEqual(os.listdir(self.tmpdir), [])

    def test_up_to_date_and_unknown(self):
        self.publish(self.text)
        done = self.run_file(self.installed, "update", "--check")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("opn-zclone is up to date.", done.stdout)
        os.remove(os.path.join(self.release, "opn-zclone"))
        done = self.run_file(self.installed, "update", "--check")
        self.assertEqual(done.returncode, 1)


class Undo(InstallCase):
    def setUp(self):
        super().setUp()
        self.be_opnsense()
        self.first_install()

    def undo(self, answers="yes\n"):
        return self.run_file(self.installed, "update", "--undo", answers=answers)

    def test_without_a_kept_version(self):
        done = self.undo()
        self.assertEqual(done.returncode, 1)
        self.assertIn("No previous version is kept", done.stderr)
        self.assertEqual(self.read(self.installed), self.text)

    def test_back_and_forward_again(self):
        new = self.variant("20261220.1", entries=(("20261220.1", "newer"),))
        self.publish(new)
        self.assertEqual(self.run_file(self.installed, "update", answers="yes\n").returncode, 0)
        done = self.undo()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read(self.installed), self.text)
        self.assertEqual(self.read(self.previous), new)
        self.assertIn("a second --undo returns to it", done.stdout)
        done = self.undo()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read(self.installed), new)
        self.assertEqual(self.read(self.previous), self.text)
        self.assert_no_leftovers()

    def test_declined(self):
        write(self.previous, self.variant("20261215.2"))
        done = self.undo(answers="nope\n")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.read(self.installed), self.text)

    def test_to_a_version_without_install(self):
        write(self.previous, OLD_WITHOUT_INSTALL)
        done = self.undo()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read(self.installed), OLD_WITHOUT_INSTALL)
        self.assertEqual(stat.S_IMODE(os.stat(self.installed).st_mode), 0o755)
        self.assertEqual(self.read(os.path.join(self.fx, "old.log")), "install-guard of 20261215.3\n")
        self.assertIn("has no install of its own, so the cron action was left as it is", done.stdout)
        self.assertEqual(self.read(self.previous), self.text)
        self.assertEqual(self.read(self.action), self.action_text())
        self.assert_no_leftovers()


class Versions(InstallCase):
    def test_comparison_as_numbers(self):
        pairs = [("20261215.10", "20261215.9", "1"), ("20261215", "20261215.0", "0"), ("20261215.1", "20261215", "1"),
                 ("20261214.99", "20261215", "-1"), ("20270101", "20261231.9999", "1"), ("20261215.3", "20261215.30", "-1"),
                 ("20261215.04", "20261215.4", "0"), ("20261216", "20261216", "0")]
        body = "; ".join('version_cmp {} {}'.format(a, b) for a, b, _ in pairs)
        done = self.harness(body)
        self.assertEqual(done.stdout.split(), [want for _, _, want in pairs], done.stderr)

    def test_valid_and_invalid(self):
        cases = {"20261215": True, "20261215.0": True, "20261215.9999": True, "20261215.12": True,
                 "2026121": False, "202612150": False, "20261215.": False, "20261215.1.2": False,
                 "20261215.x": False, "": False, "20261215.12345": False, "v20261215": False, "20261215 ": False}
        body = "; ".join("valid_version '{}' && echo yes || echo no".format(v) for v in cases)
        done = self.harness(body)
        self.assertEqual(done.stdout.split(), ["yes" if ok else "no" for ok in cases.values()], done.stderr)


if __name__ == "__main__":
    unittest.main()

# End of File #
