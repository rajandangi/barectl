"""Recognizing official builds the catalog lock does not list (#623, ADR 0045)."""

import json
import subprocess
from dataclasses import replace
from typing import override
from unittest import mock

from django.test import SimpleTestCase

from discovery.ssh import CommandResult
from runtimes import recognition, signed
from runtimes.catalog import Architecture, Kind, load
from runtimes.updates import updates
from sites.bodies import common

HASH = "/nix/store/" + "a" * 32 + "-"
NEWER = HASH + "php-with-extensions-8.4.99"
REDIS = HASH + "php-redis-6.9.9"
NEWER_TOOLS = {
    "caddy": "2.99.1",
    "composer": "2.99.2",
    "haproxy": "3.3.99",
    "restic": "0.20.9",
    "wp-cli": "2.99.3",
}


def tool(entry: str) -> str:
    return f"{HASH}{entry}-{NEWER_TOOLS[entry]}"


def nix(described: object, verified: int = 0) -> mock.Mock:
    def run(argv: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        if "verify" in argv:
            return subprocess.CompletedProcess(argv, verified, "", "")
        return subprocess.CompletedProcess(argv, 0, json.dumps(described), "")

    return mock.Mock(side_effect=run)


class SignedBuildTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        signed.officially_signed.cache_clear()
        self.addCleanup(signed.officially_signed.cache_clear)

    def test_only_a_build_of_the_same_release_line_is_named(self) -> None:
        self.assertEqual(signed.named_version("php84", NEWER), "8.4.99")
        for entry, path in (
            ("php85", NEWER),
            ("php84", NEWER + "-dev"),
            ("php84", NEWER + "/bin/php"),
            ("php84", HASH + "php-8.4.99"),
            ("php84", "/opt" + NEWER),
            ("nodejs_22", HASH + "nodejs-24.1.0"),
            ("caddy", HASH + "caddy-3.0.0"),
            ("caddy", HASH + "xcaddy-2.99.0"),
            ("composer", HASH + "composer-3.0.0"),
            ("haproxy", HASH + "haproxy-3.5.1"),
            ("haproxy", HASH + "caddy-2.99.0"),
            ("restic", HASH + "restic-0.18.9"),
            ("restic", HASH + "restic-0.21.0"),
            ("wp-cli", HASH + "wp-cli-3.0.0"),
            ("fcgi", HASH + "fcgi-2.4.8"),
        ):
            with self.subTest(entry=entry, path=path):
                self.assertEqual(signed.named_version(entry, path), "")

    def test_a_newer_tool_of_the_same_line_is_named(self) -> None:
        for entry, version in NEWER_TOOLS.items():
            with self.subTest(entry):
                self.assertEqual(signed.named_version(entry, tool(entry)), version)

    def test_the_schedule_still_updates_only_runtimes(self) -> None:
        self.assertEqual(
            set(signed.SIGNED_LINES),
            {"php84", "php85", "nodejs_22", "nodejs_24", "php84_redis", "php85_redis"},
        )

    def test_caddy_runs_from_a_listed_or_signed_profile_only(self) -> None:
        path = tool("caddy")
        for version, allowed in ((NEWER_TOOLS["caddy"], True), ("", False)):
            with (
                self.subTest(allowed=allowed),
                mock.patch("sites.bodies.common.os.path.realpath", return_value=path),
                mock.patch("sites.bodies.common.signed_version", return_value=version),
            ):
                if allowed:
                    self.assertEqual(common.caddy_binary(), path + "/bin/caddy")
                else:
                    self.assertRaises(ValueError, common.caddy_binary)

    def test_a_build_needs_the_official_signature(self) -> None:
        for name, run, expected in (
            ("signed", nix({NEWER: {"ca": None}}), "8.4.99"),
            ("no valid signature", nix({NEWER: {"ca": None}}, verified=2), ""),
            # Nix trusts a content-addressed path without a signature.
            ("added by hand", nix({NEWER: {"ca": "fixed:r:sha256:x"}}), ""),
            ("unreported address", nix({NEWER: {}}), ""),
            ("another path", nix({REDIS: {"ca": None}}), ""),
            ("no answer", nix([]), ""),
        ):
            signed.officially_signed.cache_clear()
            with self.subTest(name), mock.patch("runtimes.signed.subprocess.run", run):
                self.assertEqual(signed.signed_version("php84", NEWER), expected)

    def test_verification_trusts_only_the_official_key(self) -> None:
        run = nix({NEWER: {"ca": None}})
        with mock.patch("runtimes.signed.subprocess.run", run):
            signed.signed_version("php84", NEWER)
        verify = run.call_args_list[-1].args[0]
        self.assertEqual(
            verify[verify.index("--option") + 1 : -1], ["trusted-public-keys", signed.SIGNING_KEY]
        )

    def test_a_signed_phpredis_is_supported_only_as_its_shared_object(self) -> None:
        shared = REDIS + signed.REDIS_OBJECT
        with mock.patch("sites.bodies.common.signed_version", return_value="6.9.9"):
            self.assertTrue(common.supported_redis("php84", shared))
            self.assertFalse(common.supported_redis("php84", REDIS))
        with mock.patch("sites.bodies.common.signed_version", return_value=""):
            self.assertFalse(common.supported_redis("php84", shared))


class SignedCatalogTests(SimpleTestCase):
    architecture = Architecture.X86_64

    def test_a_signed_build_is_recognized_but_never_offered(self) -> None:
        build = load().recognise(self.architecture, NEWER)
        if build is None:
            self.fail("The signed build was not recognized.")
        self.assertEqual((build.entry, build.version, build.kind), ("php84", "8.4.99", Kind.PHP))
        self.assertTrue(build.retired)
        self.assertIsNone(load().identify(self.architecture, NEWER))

    def test_an_installed_newer_build_is_never_offered_an_older_one(self) -> None:
        profiles = {"php84": NEWER}
        self.assertEqual(updates(self.architecture, profiles, {}, {NEWER}), ())
        # Without the server's signature check the profile stays unknown, never updated.
        self.assertEqual(updates(self.architecture, profiles, {}), ())

    def test_a_newer_tool_is_recognized_and_never_offered_an_older_build(self) -> None:
        for entry, version in NEWER_TOOLS.items():
            with self.subTest(entry):
                path = tool(entry)
                build = load().recognise(self.architecture, path)
                if build is None:
                    self.fail("The signed tool was not recognized.")
                self.assertEqual(
                    (build.entry, build.version, build.kind), (entry, version, Kind.TOOL)
                )
                self.assertEqual(updates(self.architecture, {entry: path}, {}, {path}), ())

    def test_a_newer_listed_build_is_never_offered_an_older_one(self) -> None:
        catalog = load()
        current = next(b for b in catalog.offered(self.architecture) if b.entry == "caddy")
        newer = replace(current, path=tool("caddy"), version="2.99.1", retired=True)
        rebuilt = replace(current, path=HASH + "caddy-" + current.version, retired=True)
        catalog = replace(catalog, builds=(*catalog.builds, newer, rebuilt))
        with mock.patch("runtimes.updates.load", return_value=catalog):
            self.assertEqual(updates(self.architecture, {"caddy": newer.path}, {}), ())
            found = updates(self.architecture, {"caddy": rebuilt.path}, {})
        self.assertEqual([row.offered for row in found], [current])

    def test_a_listed_restic_of_an_earlier_line_is_offered_this_releases_build(self) -> None:
        earlier = [
            build
            for build in load().builds
            if (build.entry, build.architecture) == ("restic", self.architecture) and build.retired
        ]
        self.assertEqual({build.version for build in earlier}, {"0.18.1"})
        for build in earlier:
            with self.subTest(build.path):
                found = updates(self.architecture, {"restic": build.path}, {})
                self.assertEqual(
                    [(row.installed.version, row.offered.version) for row in found],
                    [("0.18.1", "0.20.0")],
                )

    def test_an_installed_older_signed_build_is_offered_the_newer_listed_one(self) -> None:
        older = HASH + "php-with-extensions-8.4.1"
        found = updates(self.architecture, {"php84": older}, {}, {older})
        self.assertEqual([row.entry for row in found], ["php84"])

    def test_every_listed_build_has_the_name_recognition_expects(self) -> None:
        for build in load().builds:
            # Every restic 0.18 build is listed, and the channel has no newer one (#643).
            earlier = build.entry == "restic" and build.retired
            if build.entry in signed.RECOGNIZED_LINES and not earlier:
                with self.subTest(build.path):
                    self.assertEqual(signed.named_version(build.entry, build.path), build.version)


class SignedReadTests(SimpleTestCase):
    def shell(self, stdout: str, status: int = 0) -> mock.Mock:
        return mock.Mock(run=mock.Mock(return_value=CommandResult(status, stdout)))

    def test_listed_builds_need_no_extra_read(self) -> None:
        shell = self.shell("")
        listed = [build.path for build in load().builds]
        self.assertEqual(recognition.signed_paths(shell, listed), frozenset())
        shell.run.assert_not_called()

    def test_only_paths_that_were_asked_about_are_accepted(self) -> None:
        with mock.patch("runtimes.recognition.run_root") as read:
            read.return_value = CommandResult(0, json.dumps([NEWER]))
            self.assertEqual(recognition.signed_paths(mock.Mock(), [NEWER]), {NEWER})
            read.return_value = CommandResult(0, json.dumps([REDIS + "x"]))
            self.assertIsNone(recognition.signed_paths(mock.Mock(), [NEWER]))
            read.return_value = CommandResult(1, "")
            self.assertIsNone(recognition.signed_paths(mock.Mock(), [NEWER]))
