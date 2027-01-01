"""Tests for src/usr/libexec/vpinos/vpinos-test-builds. No network, no
apt, no root: the list is served from a folder and signed with a
throwaway key, and apt is mocked. Needs gpg and sqv.

    cd vpinos-core && PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests
"""

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "src", "usr", "libexec", "vpinos", "vpinos-test-builds")
loader = importlib.machinery.SourceFileLoader("vpinos_test_builds", TOOL)
tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("vpinos_test_builds", loader))
loader.exec_module(tool)

STABLE = "1:10.9.0-7642-c73609e20-1"
VERSION = "1:10.9.0-7646-abc-1~dev.keep.1"


def entry(**changes):
    test = {
        "id": "keep", "name": "Keep", "description": "Try it.", "package": "vpinball",
        "version": VERSION, "source": "https://example.org/x", "expires": "2999-01-01",
        "debs": {"amd64": {"file": "vpinball_1.deb", "sha256": hashlib.sha256(b"deb").hexdigest()}},
    }
    test.update(changes)
    return test


@unittest.skipUnless(shutil.which("gpg") and shutil.which("sqv"), "needs gpg and sqv")
class TestBuilds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gnupg = tempfile.mkdtemp()
        cls.gpg("--passphrase", "", "--quick-gen-key", "repo@example.org", "default", "default", "never")
        cls.gpg("--passphrase", "", "--quick-gen-key", "other@example.org", "default", "default", "never")

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--homedir", cls.gnupg, "--kill", "all"], check=False)
        shutil.rmtree(cls.gnupg, ignore_errors=True)

    @classmethod
    def gpg(cls, *args):
        return subprocess.run(["gpg", "--homedir", cls.gnupg, "--batch", "--yes", "--pinentry-mode", "loopback", *args],
                              check=True, capture_output=True).stdout

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.site = os.path.join(self.dir, "site")
        os.mkdir(self.site)
        keyring = os.path.join(self.dir, "repo.asc")
        with open(keyring, "wb") as handle:
            handle.write(self.gpg("--armor", "--export", "repo@example.org"))
        self.installed = STABLE
        self.calls = []
        self.apt_ok = True
        self.fields = {"Package": "vpinball", "Version": VERSION}
        home = os.path.join(self.dir, "home")
        os.mkdir(home)
        for patcher in (
            mock.patch.object(tool, "BASE_URL", "file://" + self.site),
            mock.patch.object(tool, "KEYRING", keyring),
            mock.patch.object(tool, "STATE_DIR", os.path.join(self.dir, "state")),
            mock.patch.object(tool, "CACHE_DIR", os.path.join(self.dir, "cache")),
            mock.patch.object(tool, "LOG", os.path.join(self.dir, "log")),
            mock.patch.object(tool, "architecture", lambda: "amd64"),
            mock.patch.object(tool, "installed_version", lambda package: self.installed),
            mock.patch.object(tool, "deb_field", lambda path, field: self.fields[field]),
            mock.patch.object(tool, "stable_version", lambda package: STABLE),
            mock.patch.object(tool, "apt", self.apt),
            mock.patch.object(tool, "mark", self.mark),
            mock.patch.dict(os.environ, {"HOME": home}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            patcher.__enter__()
            self.addCleanup(patcher.__exit__, None, None, None)
        self.home = home
        with open(os.path.join(self.site, "vpinball_1.deb"), "wb") as handle:
            handle.write(b"deb")

    def apt(self, *args):
        self.calls.append(args[0])
        if args[0] == "install" and self.apt_ok:
            self.installed = STABLE if args[-1].endswith(STABLE) else VERSION
        return self.apt_ok or args[0] == "update"

    def mark(self, action, package):
        self.calls.append(action)
        return True

    def publish(self, *tests, key="repo@example.org", tamper=False):
        data = os.path.join(self.dir, "tests.json")
        with open(data, "w", encoding="utf-8") as handle:
            json.dump({"tests": list(tests)}, handle)
        signed = self.gpg("--local-user", key, "--clearsign", "-o", "-", data)
        if tamper:
            signed = signed.replace(b"Try it.", b"Pwned!!")
        with open(os.path.join(self.site, "tests.json.asc"), "wb") as handle:
            handle.write(signed)

    def test_signed_list(self):
        self.publish(entry())
        self.assertEqual([test["id"] for test in tool.fetch_tests()], ["keep"])

    def test_wrong_key_and_tampering_are_refused(self):
        self.publish(entry(), key="other@example.org")
        self.assertRaises(tool.Problem, tool.fetch_tests)
        self.publish(entry(), tamper=True)
        self.assertRaises(tool.Problem, tool.fetch_tests)

    def test_unusable_entries_are_left_out(self):
        self.publish(entry(expires="2020-01-01"), entry(package="vpinos-kernel"), entry(package="linux-image-1"), entry(package="Bad Name"), entry(id="../x"),
                     entry(version=STABLE), entry(name="a\x1b[2J"), entry(debs={"amd64": {"file": "../x.deb", "sha256": "0" * 64}}),
                     {"id": "broken"}, "text")
        self.assertEqual(tool.fetch_tests(), [])

    def test_install_holds_and_leave_releases(self):
        self.publish(entry())
        tool.install("keep")
        self.assertEqual(self.calls, ["update", "unhold", "install", "hold"])
        self.assertEqual(tool.active_test("vpinball")["id"], "keep")
        self.calls.clear()
        tool.leave("vpinball")
        self.assertEqual(self.calls, ["update", "unhold", "install"])
        self.assertEqual(tool.active_tests(), [])

    def test_bad_download_installs_nothing(self):
        self.publish(entry())
        with open(os.path.join(self.site, "vpinball_1.deb"), "wb") as handle:
            handle.write(b"other")
        self.assertRaises(tool.Problem, tool.install, "keep")
        self.assertEqual(self.calls, [])

    def test_wrong_package_inside_installs_nothing(self):
        self.publish(entry())
        self.fields["Package"] = "sudo"
        self.assertRaises(tool.Problem, tool.install, "keep")
        self.assertEqual(self.calls, [])

    def test_failed_leave_keeps_the_test_held(self):
        self.publish(entry())
        tool.install("keep")
        self.calls.clear()
        self.apt_ok = False
        self.assertRaises(tool.Problem, tool.leave, "vpinball")
        self.assertEqual(self.calls, ["update", "unhold", "install", "hold"])
        self.assertTrue(tool.active_test("vpinball"))

    def test_apt_by_hand_ends_the_test(self):
        self.publish(entry())
        tool.install("keep")
        self.installed = STABLE
        self.assertEqual(tool.active_tests(), [])

    def test_any_package_and_all_architectures(self):
        deb = {"file": "vpinball_1.deb", "sha256": hashlib.sha256(b"deb").hexdigest()}
        self.publish(entry(package="some-tool", debs={"all": deb}))
        self.fields["Package"] = "some-tool"
        self.installed = ""
        tool.install("keep")
        self.assertEqual(tool.active_test("some-tool")["replaced"], False)
        self.calls.clear()
        tool.leave("some-tool")  # not installed before the test: removed again
        self.assertEqual(self.calls, ["update", "unhold", "remove"])

    def test_leave_needs_an_installed_test(self):
        self.assertRaises(tool.Problem, tool.leave, "vpinball")
        self.assertEqual(self.calls, [])

    def test_settings_round_trip(self):
        folder = os.path.join(self.dir, "prefs")
        os.makedirs(folder)
        path = os.path.join(folder, "VPinballX.ini")

        def write(text):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)

        def text(where):
            with open(where, encoding="utf-8") as handle:
                return handle.read()

        with mock.patch.object(tool, "output", lambda *cmd: folder):
            self.assertFalse(tool.has_settings("vpinball"))
            write("stable")
            tool.save_settings("vpinball")
            write("test")
            with mock.patch.object(tool, "active_test", lambda package: entry()):
                tool.save_settings("vpinball")  # a second test keeps the first copy
            tool.restore_settings("vpinball")
            self.assertEqual(text(path), "stable")
            self.assertEqual(text(os.path.join(tool.backup_dir("vpinball"), "from-test", "VPinballX.ini")), "test")
            tool.save_settings("some-tool")
            self.assertFalse(tool.has_settings("some-tool"))

    def test_commands_only_take_what_they_cover(self):
        self.assertRaises(tool.Problem, tool.main, ["leave", "--purge"])
        self.assertRaises(tool.Problem, tool.main, ["install", "../x"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tool.main(["install"]), 2)


if __name__ == "__main__":
    unittest.main()
