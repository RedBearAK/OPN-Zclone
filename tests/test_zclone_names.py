"""opn-zclone: command names (the old ones still work), help, PATH
and the check of the programs a command needs.

Same method as test_zclone_bundle.py (the script run in dash against
stand-ins for the FreeBSD tools, or its functions sourced by a harness),
whose ZcloneCase this module uses. Help is also run as a user who is not root, with no ZFS tool on
PATH at all.
Run: python3 -m unittest discover -s tests
"""

import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_zclone_bundle import SCRIPT, SH, STD_PATH_LINE, ZcloneCase, which, write

# Old name -> today's name.
OLD = {"register-clone": "create-clone", "run-clone": "refresh-clone", "run": "refresh-clone",
       "unregister-clone": "forget-clone", "make-primary": "create-primary", "init-store": "create-store",
       "unmount-store": "umount-store", "wipe-store": "wipe-drive"}


def script_text():
    with open(SCRIPT) as handle:
        return handle.read()


def dispatch_names(text):
    """The command names of main's dispatch table (the last case on $CMD)."""
    main = text.split("# ---------------------------------------------------------------- main")[1]
    table = main[main.rindex('case "$CMD" in'):]
    table = table[:table.index("\nesac")]
    names = set()
    for label in re.findall(r"(?m)^\t([a-z|*-]+)\)", table):
        names.update(n for n in label.split("|") if n != "*")
    # Handled before need_root, in the first case on $CMD.
    first = main[main.index('case "$CMD" in'):]
    first = first[:first.index("\nesac")]
    for label in re.findall(r"(?m)^\t([a-zA-Z|-]+)\)", first):
        names.update(n for n in label.split("|") if not n.startswith("-"))
    return names


def help_entry_names(text):
    body = text[text.index("help_entry() {"):]
    body = body[:body.index("\n}\n")]
    return set(re.findall(r"(?m)^\t([a-z-]+)\) cat <<'HELP'$", body))


class HelpCase(ZcloneCase):
    def as_user(self, *args):
        """Run the script as someone who is not root, with no ZFS or disk tool on PATH."""
        bare = os.path.join(self.tmp, "bare")
        os.makedirs(bare, exist_ok=True)
        for tool in ("dash", "awk", "sed", "grep", "head", "cut", "tr", "sort", "cat"):
            if not os.path.lexists(os.path.join(bare, tool)):
                os.symlink(which(tool), os.path.join(bare, tool))
        write(os.path.join(bare, "id"), "#!/bin/sh\necho 1000\n")
        os.chmod(os.path.join(bare, "id"), 0o755)
        with open(self.script) as handle:
            text = handle.read().replace('STD_PATH="{}"'.format(self.bin), 'STD_PATH="{}"'.format(bare))
        path = os.path.join(self.tmp, "opn-zclone-user")
        write(path, text)
        return subprocess.run(["dash", path] + list(args), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, env={"PATH": bare}, timeout=60)


class Screen(HelpCase):
    def test_alone_one_screen_by_task_exit_64_and_help_the_same_with_0(self):
        alone = self.as_user()
        self.assertEqual(alone.returncode, 64, alone.stdout + alone.stderr)
        helped = self.as_user("help")
        self.assertEqual(helped.returncode, 0, helped.stderr)
        self.assertEqual(alone.stdout, helped.stdout)
        lines = alone.stdout.splitlines()
        # 23, so that the prompt after it fits on a screen of 24 lines.
        self.assertLessEqual(len(lines), 23)
        self.assertEqual([line for line in lines if len(line) > 80], [])
        labels = [line[:16].strip() for line in lines[1:-1] if line[:16].strip()]
        self.assertEqual(labels, ["Clones", "Bundles", "Store drive", "Any drive", "Drive has died", "This program"])
        self.assertIn("help COMMAND", lines[-1])
        shown = [line[16:31].strip() for line in lines[1:-1]]
        self.assertEqual(set(shown) & set(OLD), set())
        self.assertEqual(len(shown), len(set(shown)))

    def test_every_command_is_on_the_screen_or_named_in_a_line_of_it(self):
        out = self.as_user("help").stdout
        for name in help_entry_names(script_text()) - {"action-text", "help"}:
            self.assertRegex(out, r"(?m)(^|\s|\()" + re.escape(name) + r"(\s|[:,.]|$)", name)


class OneCommand(HelpCase):
    def test_every_command_says_what_it_does_its_usage_what_it_erases_and_an_example(self):
        for name in sorted(help_entry_names(script_text())):
            done = self.as_user("help", name)
            self.assertEqual(done.returncode, 0, name + done.stderr)
            self.assertTrue(done.stdout.startswith("opn-zclone {}: ".format(name)), done.stdout)
            self.assertIn("\nUsage: ", done.stdout, name)
            self.assertIn("\nErases: ", done.stdout, name)
            self.assertRegex(done.stdout, r"\nExamples?( \([^)]*\))?:\n  ", name)
            for line in done.stdout.splitlines():
                if "https://" not in line:
                    self.assertLessEqual(len(line), 80, line)

    def test_dash_dash_help_and_dash_h_are_the_same_and_run_nothing(self):
        want = self.as_user("help", "create-clone").stdout
        for args in (("create-clone", "--help"), ("create-clone", "-h"), ("create-clone", "da1", "--help"),
                     ("register-clone", "-h")):
            done = self.as_user(*args)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, want, ""), args)

    def test_an_old_name_shows_the_new_one(self):
        for old, new in OLD.items():
            self.assertEqual(self.as_user("help", old).stdout, self.as_user("help", new).stdout, old)
            self.assertTrue(self.as_user("help", old).stdout.startswith("opn-zclone {}: ".format(new)))

    def test_help_all_is_made_of_the_command_texts(self):
        everything = self.as_user("help", "all")
        self.assertEqual(everything.returncode, 0)
        for name in help_entry_names(script_text()):
            self.assertIn(self.as_user("help", name).stdout, everything.stdout + "\n", name)
        for old in ("register-clone", "unregister-clone", "make-primary", "init-store", "run-clone", "--stock"):
            self.assertNotIn(old, everything.stdout)

    def test_restore_bundle_names_primary_not_stock(self):
        out = self.as_user("help", "restore-bundle").stdout
        self.assertIn("--primary", out)
        self.assertNotIn("--stock", out)


class Coverage(unittest.TestCase):
    def test_the_dispatch_table_and_the_help_entries_name_the_same_commands(self):
        text = script_text()
        dispatched = dispatch_names(text)
        entries = help_entry_names(text)
        self.assertEqual(dispatched - set(OLD), entries)
        self.assertEqual(entries - dispatched, set())
        groups = re.search(r"(?ms)^HELP_GROUPS='(.*?)'$", text).group(1)
        listed = [n for line in groups.splitlines() for n in line.split("|")[1].split()]
        self.assertEqual(sorted(listed), sorted(entries))
        old_names = re.search(r'(?m)^OLD_NAMES="(.*)"$', text).group(1).split()
        self.assertEqual(dict(pair.split(":") for pair in old_names), OLD)
        self.assertEqual(set(OLD) & entries, set())


class Mistakes(HelpCase):
    def test_a_mistyped_command_gets_the_error_the_nearest_name_and_where_help_is(self):
        for typed, near in (("creat-clone", "'create-clone'"), ("rgister-clone", "'create-clone'"),
                            ("lsit-drives", "'list-drives'"), ("stat", "'status'"),
                            ("restore", "'restore-bundle'")):
            done = self.as_user(typed)
            self.assertEqual(done.returncode, 64, typed)
            self.assertEqual(done.stdout, "")
            self.assertEqual(done.stderr, "ERROR: unknown command '{}'\nDid you mean {}?\n"
                             "See 'opn-zclone help' for the list of commands.\n".format(typed, near))

    def test_a_word_near_nothing_gets_no_guess(self):
        done = self.as_user("frobnicate")
        self.assertEqual(done.returncode, 64)
        self.assertEqual(done.stderr, "ERROR: unknown command 'frobnicate'\nSee 'opn-zclone help' for the list of commands.\n")
        self.assertEqual(self.as_user("help", "frobnicate").returncode, 64)

    def test_a_wrong_option_gets_the_error_the_nearest_option_and_where_help_is(self):
        done = self.run_zclone("restore-bundle", "--primry")
        self.assertEqual(done.returncode, 64, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")
        self.assertEqual(done.stderr, "ERROR: unknown option '--primry' for 'opn-zclone restore-bundle'\n"
                                      "Did you mean '--primary'?\nSee 'opn-zclone help restore-bundle'.\n")
        done = self.run_zclone("forget-clone", "--wpie")
        self.assertEqual(done.returncode, 64)
        self.assertIn("Did you mean '--wipe'?", done.stderr)
        done = self.run_zclone("verify-clone", "da1", "da2")
        self.assertEqual((done.returncode, done.stdout), (64, ""))
        self.assertEqual(done.stderr, "ERROR: too many arguments for 'opn-zclone verify-clone'\n"
                                      "See 'opn-zclone help verify-clone'.\n")

    def test_every_command_refuses_an_unknown_option_the_same_way(self):
        log = os.path.join(self.state, "zclone.log")
        for command, typed, near in (("create-clone", "--wpie", None), ("create-store", "--force", None),
                                     ("list-drives", "--all", None), ("status", "--verbose", None),
                                     ("update", "--chek", "'--check'"), ("wipe-drive", "--quick", None),
                                     ("create-bundle", "--encrpyt", "'--encrypt'")):
            before = open(log).read() if os.path.exists(log) else ""
            done = self.run_zclone(command, typed)
            self.assertEqual((done.returncode, done.stdout), (64, ""), command + done.stderr)
            expected = "ERROR: unknown option '{}' for 'opn-zclone {}'\n".format(typed, command)
            if near:
                expected += "Did you mean {}?\n".format(near)
            self.assertEqual(done.stderr, expected + "See 'opn-zclone help {}'.\n".format(command))
            after = open(log).read() if os.path.exists(log) else ""
            self.assertEqual(after, before, command)
        done = self.as_user("help", "--help")
        self.assertEqual((done.returncode, done.stdout), (0, self.as_user().stdout))

    def test_without_root_a_command_says_so_and_help_does_not_need_it(self):
        done = self.as_user("status")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stderr, "ERROR: 'opn-zclone status' must run as root ('opn-zclone help' does not)\n")
        self.assertEqual(self.as_user("version").returncode, 0)
        self.assertEqual(self.as_user("changelog").returncode, 0)


class OldNames(ZcloneCase):
    """Each old name reaches the code of today's name: the same output, word for word."""

    def same(self, old, new, *args):
        was = self.run_zclone(old, *args)
        now = self.run_zclone(new, *args)
        self.assertEqual((was.returncode, was.stdout, was.stderr), (now.returncode, now.stdout, now.stderr), old)
        return now

    def test_each_old_name(self):
        self.assertIn("no such drive: 'da99'", self.same("register-clone", "create-clone", "da99").stderr)
        self.assertIn("no such drive: 'da99'", self.same("run-clone", "refresh-clone", "da99").stderr)
        self.assertIn("no such drive: 'da99'", self.same("run", "refresh-clone", "da99").stderr)
        self.assertIn("for 'opn-zclone forget-clone'", self.same("unregister-clone", "forget-clone", "--bogus").stderr)
        self.assertIn("already booted from zroot; 'create-primary' is for use while booted from a clone",
                      self.same("make-primary", "create-primary").stderr)
        self.assertIn("no such drive: 'da99'", self.same("init-store", "create-store", "da99").stderr)
        self.assertEqual(self.same("unmount-store", "umount-store").stdout, "not mounted\n")

    def test_restore_bundle_stock_is_primary(self):
        body = ('assert_source_ok() { :; }; warn_if_no_hook() { :; }; restore_pick_bundle() { BUNDLE="$FX"; }; '
                'bundle_load() { b="$1"; m_alloc=1; m_sec=512; }; verify_bundle() { :; }; bundle_features() { :; }; '
                'manifest_get() { echo 1; }; wait_for_new_disk() { die "would wait for a new drive"; }; '
                'POOL=zroot; CMD=restore-bundle; cmd_restore OPTION da99')
        stock = self.harness(body.replace("OPTION", "--stock"))
        primary = self.harness(body.replace("OPTION", "--primary"))
        self.assertEqual((stock.returncode, stock.stdout, stock.stderr), (primary.returncode, primary.stdout, primary.stderr))
        self.assertIn("already booted from zroot; --primary is for use while booted from a clone", primary.stderr)
        plain = self.harness(body.replace("OPTION", ""))
        self.assertNotIn("already booted", plain.stderr)


class PathAndTools(ZcloneCase):
    def test_path_is_the_system_folders_then_the_callers(self):
        text = script_text()
        self.assertEqual(text.count(STD_PATH_LINE + "\n"), 1)
        self.assertIn('PATH="${STD_PATH}${PATH:+:${PATH}}"\nexport PATH\n', text)
        lib = os.path.join(self.tmp, "path-lib")
        write(lib, text.replace(STD_PATH_LINE, 'STD_PATH="/standard/sbin:/standard/bin"').split(
            "# ---------------------------------------------------------------- main")[0])
        done = subprocess.run([SH, "-c", '. "$1"; printf "%s" "$PATH"', "harness", lib],
                              capture_output=True, text=True, env={"PATH": "/tmp/age-here:" + self.bin}, timeout=60)
        self.assertEqual(done.stdout, "/standard/sbin:/standard/bin:/tmp/age-here:" + self.bin)

    def remove_tools(self, *names):
        for name in names:
            os.remove(os.path.join(self.bin, name))

    def test_every_missing_program_is_named_at_once_and_nothing_is_changed(self):
        self.remove_tools("newfs", "zdb", "glabel")
        self.disks(nda0=(512, 512110190592), da7=(512, 64023257088))
        done = self.run_zclone("create-store", "da7")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(done.stdout, "")
        self.assertRegex(done.stderr, r"^ERROR: 'create-store' needs programs that this system does not have: "
                                      r"zdb glabel newfs\. Nothing was changed\.")
        self.assertFalse(os.path.exists(os.path.join(self.fx, "gpart.log")), "a disk tool ran before the check")
        self.assertEqual(os.listdir(self.state), [])

    def test_the_list_is_per_command(self):
        self.remove_tools("newfs")
        self.assertIn("newfs", self.run_zclone("create-store", "da7").stderr)
        status = self.run_zclone("status")
        self.assertEqual(status.returncode, 0, status.stderr)

    def test_help_and_version_need_none_of_them(self):
        self.remove_tools("zpool", "zfs", "zdb", "gpart", "glabel", "diskinfo", "sysctl", "logger", "id", "mount")
        for args in (("help",), ("help", "rescue"), ("version",), ("changelog",), ("action-text",), ("rescue", "--help")):
            self.assertEqual(self.run_zclone(*args).returncode, 0, args)



if __name__ == "__main__":
    unittest.main()

# End of File #
