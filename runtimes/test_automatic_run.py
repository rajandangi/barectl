"""The run a server starts on its own: what it installs, refuses and puts back (#623)."""

import contextlib
import io
import json
import linecache
import lzma
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import replace
from types import FrameType, SimpleNamespace
from typing import TYPE_CHECKING, cast, override
from unittest import mock

from django.test import SimpleTestCase

from maintenance.bodies.run import Refused, RunStopped, ScheduledRun, stop_requested
from maintenance.convention import UPDATE_FIELDS
from runtimes.bodies import automatic, automatic_tools, update
from runtimes.bodies.automatic import RolledBack, Update

if TYPE_CHECKING:
    from _typeshed import TraceFunction

HASH = "/nix/store/" + "a" * 32 + "-"
OTHER = "/nix/store/" + "b" * 32 + "-"
OLD, NEW = HASH + "php-with-extensions-8.4.28", HASH + "php-with-extensions-8.4.29"
REDIS = HASH + "php-redis-6.3.0"
NODE = HASH + "nodejs-22.24.0"
OLD_CADDY, NEW_CADDY = HASH + "caddy-2.11.7", HASH + "caddy-2.11.9"
OLD_PROXY, NEW_PROXY = HASH + "haproxy-3.3.11", HASH + "haproxy-3.3.17"
RELEASE = "https://releases.nixos.org/nixos/26.11/nixos-26.11.4395.32495c760d5d"
TIMER = "barectl-maintenance-runtimes.timer"
RUN: dict[str, object] = {
    "channel": "nixos-26.11",
    "entries": {
        "nodejs_22": "nodejs_22",
        "php84": "php84",
        "php84_redis": "php84.extensions.redis",
    },
}


def tool_update(entry: str, source: str, target: str) -> Update:
    before, after = (path.rpartition("-")[2] for path in (source, target))
    return Update(entry, "tool", source, target, "", before, after)


def php_update() -> Update:
    return Update("php84", "php", OLD, NEW, REDIS, "8.4.28", "8.4.29")


class ChannelTests(SimpleTestCase):
    def test_both_files_come_from_the_one_release_the_channel_names(self) -> None:
        with mock.patch.object(automatic, "curl", return_value=RELEASE) as curl:
            self.assertEqual(automatic.channel_release("nixos-26.11"), RELEASE)
        self.assertEqual(curl.call_args.args[0], "https://channels.nixos.org/nixos-26.11")

    def test_another_address_or_channel_is_refused(self) -> None:
        for location in (
            "",
            RELEASE.replace("https", "http"),
            RELEASE.replace("releases.nixos.org", "example.org"),
            RELEASE.replace("26.11", "27.05"),
            RELEASE + "/../../evil",
        ):
            with (
                self.subTest(location=location),
                mock.patch.object(automatic, "curl", return_value=location),
                self.assertRaises(ValueError),
            ):
                automatic.channel_release("nixos-26.11")
        with self.assertRaises(ValueError):
            automatic.channel_release("nixos-unstable")

    def test_nothing_newer_needs_only_the_release_list(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            listing = pathlib.Path(name) / "store-paths.xz"
            listing.write_bytes(lzma.compress(f"{OLD}\n{NODE}\n".encode()))
            with (
                mock.patch.object(automatic, "channel_release", return_value=RELEASE),
                mock.patch.object(automatic, "download", return_value=listing) as download,
            ):
                offered, listed = automatic.newest_builds(
                    "nixos-26.11", {"php84": "php84"}, {"php84": OLD}, pathlib.Path(name)
                )
        self.assertEqual((offered, listed), ({}, frozenset({OLD, NODE})))
        download.assert_called_once()


class OfferTests(SimpleTestCase):
    def refused(self, *arguments: object) -> str:
        try:
            automatic.check_offer(*arguments)  # type: ignore[arg-type]
        except Refused as refusal:
            return refusal.reason
        return ""

    def test_only_a_published_build_of_the_same_line_that_is_not_older_is_taken(self) -> None:
        older = HASH + "php-with-extensions-8.4.9"
        line = HASH + "php-with-extensions-8.5.2"
        listed = frozenset({NEW, older, line})
        for name, offered, expected in (
            ("newer", ("8.4.29", NEW), ""),
            ("another release line", ("8.5.2", line), "automatic_line"),
            ("version and path disagree", ("8.4.30", NEW), "automatic_line"),
            ("older", ("8.4.9", older), "automatic_older"),
            ("not published", ("8.4.29", OTHER + NEW[44:]), "automatic_unlisted"),
        ):
            with self.subTest(name):
                self.assertEqual(self.refused("php84", offered, "8.4.28", listed), expected)

    def test_a_rebuild_of_the_same_version_is_taken(self) -> None:
        self.assertEqual(self.refused("php84", ("8.4.29", NEW), "8.4.29", frozenset({NEW})), "")

    def test_a_refused_runtime_does_not_stop_the_others(self) -> None:
        offered = {
            "php84": ("8.5.2", HASH + "php-with-extensions-8.5.2"),
            "php84_redis": ("6.3.0", REDIS),
            "nodejs_22": ("22.24.0", NODE),
        }
        installed = {"php84": OLD, "nodejs_22": HASH + "nodejs-22.23.0"}
        with (
            mock.patch.object(automatic, "profile_path", installed.__getitem__),
            mock.patch("runtimes.bodies.automatic.os.path.islink", return_value=True),
            mock.patch.object(automatic, "recognised_version", side_effect=("22.23.0", "8.4.28")),
            mock.patch.object(automatic, "offered_redis", return_value=""),
            mock.patch.object(
                automatic, "newest_builds", return_value=(offered, frozenset({NODE, REDIS}))
            ),
        ):
            updates = automatic.planned(RUN, pathlib.Path("/unused"))
        self.assertEqual(
            {update.entry: (update.outcome, update.reason) for update in updates},
            {"nodejs_22": ("", ""), "php84": ("refused", "automatic_line")},
        )


class HeldToolTests(SimpleTestCase):
    """A tool stays on its release line, and waiting there is not a failed run."""

    def offered(self, installed: dict[str, str], *listed: str) -> dict[str, tuple[str, str]]:
        """What the release offers, when every answer has to come from its own list."""
        with (
            mock.patch.object(automatic, "channel_release", return_value=RELEASE),
            mock.patch.object(automatic, "download"),
            mock.patch.object(automatic, "release_paths", return_value=frozenset(listed)),
            mock.patch.object(automatic, "evaluate", side_effect=AssertionError("evaluated")),
        ):
            attributes = dict.fromkeys(installed, "name")
            offered, _listed = automatic.newest_builds(
                "nixos-26.11", attributes, installed, pathlib.Path("/unused")
            )
        return offered

    def test_a_release_without_the_installed_line_needs_no_evaluation(self) -> None:
        newest = HASH + "haproxy-3.5.12"
        self.assertEqual(
            self.offered({"haproxy": NEW_PROXY}, HASH + "haproxy-3.5.2", newest),
            {"haproxy": ("3.5.12", newest)},
        )
        with self.assertRaisesRegex(AssertionError, "evaluated"):
            self.offered({"haproxy": OLD_PROXY}, newest, NEW_PROXY)

    def planned(self, entry: str, path: str, *listed: str, signed: bool = True) -> Update:
        run: dict[str, object] = {"channel": "nixos-26.11", "entries": {entry: entry}}
        offered = self.offered({entry: path}, *listed)
        with (
            mock.patch.object(automatic, "profile_path", return_value=path),
            mock.patch("runtimes.bodies.automatic.os.path.islink", return_value=True),
            mock.patch.object(automatic_tools, "officially_signed", return_value=signed),
            mock.patch.object(
                automatic, "newest_builds", return_value=(offered, frozenset(listed))
            ),
        ):
            (update,) = automatic.planned(run, pathlib.Path("/unused"))
        return update

    def test_a_tool_on_another_line_is_held_and_an_unknown_one_is_not(self) -> None:
        restic = HASH + "restic-0.20.0"
        for entry, path, listed in (
            ("haproxy", NEW_PROXY, HASH + "haproxy-3.5.2"),
            # This installed build is on the other line; the offered one is on the supported one.
            ("restic", HASH + "restic-0.18.1", restic),
        ):
            with self.subTest(entry):
                held = self.planned(entry, path, listed)
                self.assertEqual((held.reason, held.held), ("automatic_line", True))
                self.assertEqual(held.from_version, path.rpartition("-")[2])
                unknown = self.planned(entry, path, listed, signed=False)
                self.assertEqual((unknown.reason, unknown.held), ("automatic_unrecognised", False))


class ToolCheckTests(SimpleTestCase):
    def check(self, entry: str, version: str, output: str) -> list[list[str]]:
        with (
            mock.patch.object(automatic_tools, "native", return_value=output) as native,
            mock.patch("runtimes.bodies.automatic_tools.os.path.islink", return_value=True),
            mock.patch(
                "runtimes.bodies.automatic_tools.glob.glob", return_value=["/b.cfg", "/a.cfg"]
            ),
        ):
            automatic_tools.check_tool_build(entry, "/new", version)
        return [call.args[0] for call in native.call_args_list]

    def test_caddy_checks_the_live_configuration_as_its_own_user(self) -> None:
        validate = self.check("caddy", "2.11.9", "v2.11.9 h1:abc\n")[1]
        self.assertEqual(validate[:3], ["/usr/sbin/runuser", "-u", "caddy"])
        self.assertIn("/new/bin/caddy", validate)
        self.assertEqual(
            validate[-5:],
            ["validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"],
        )

    def test_haproxy_checks_every_sites_configuration(self) -> None:
        commands = self.check("haproxy", "3.3.17", "HAProxy version 3.3.17-947802e 2026/10/14")
        self.assertEqual(
            commands[1:],
            [["/new/bin/haproxy", "-c", "-f", path] for path in ("/a.cfg", "/b.cfg")],
        )

    def test_a_php_tool_runs_under_every_installed_php(self) -> None:
        output = "PHP version 8.4.29 (/nix/store/x)\nComposer version 2.11.4 2026-12-09\n"
        commands = self.check("composer", "2.11.4", output)
        self.assertEqual(
            [command[-3] for command in commands],
            [f"{update.PROFILE_ROOT}/{entry}/bin/php" for entry in ("php84", "php85")],
        )

    def test_another_reported_version_is_refused(self) -> None:
        for entry, output in (
            ("restic", "restic 0.20.10 compiled with go1.27.5"),
            ("wp-cli", "WP-CLI 2.11.0"),
            ("caddy", ""),
        ):
            with self.subTest(entry), self.assertRaises(ValueError):
                self.check(entry, "0.20.1", output)


class SignatureTests(SimpleTestCase):
    def refused(self, returncode: int, stderr: str, version: str) -> str:
        done = subprocess.CompletedProcess([], returncode, "", stderr)
        with (
            mock.patch("runtimes.bodies.automatic.subprocess.run", return_value=done) as run,
            mock.patch.object(automatic, "signed_version", return_value=version),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            try:
                automatic.fetch_build("php84", NEW, pathlib.Path("/roots"))
            except Refused as refusal:
                return refusal.reason
            finally:
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index("max-jobs") + 1], "0")
        return ""

    def test_a_build_without_a_valid_signature_is_refused(self) -> None:
        unsigned = "error: path is not signed by any of the keys in 'trusted-public-keys'"
        self.assertEqual(self.refused(1, unsigned, ""), "automatic_signature")
        self.assertEqual(self.refused(0, "", ""), "automatic_signature")
        self.assertEqual(self.refused(1, "error: unable to download", ""), "runtime_realise")
        self.assertEqual(self.refused(0, "", "8.4.29"), "")

    def test_a_failed_configuration_test_stops_before_any_site(self) -> None:
        with (
            mock.patch.object(automatic, "fetch_build"),
            mock.patch.object(automatic, "check_php_build", side_effect=ValueError("bad")),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(Refused, "automatic_check"),
        ):
            automatic.prepare_build(php_update(), pathlib.Path("/roots"))


class RunCase(SimpleTestCase):
    @override
    def setUp(self) -> None:
        self.output = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.output))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def result(self) -> dict[str, object]:
        lines = [
            line.removeprefix("barectl-result ")
            for line in self.output.getvalue().splitlines()
            if line.startswith("barectl-result ")
        ]
        self.assertEqual(len(lines), 1, lines)
        value = json.loads(lines[0])
        self.assertIsInstance(value, dict)
        return dict(value)


class ResultTests(RunCase):
    def test_no_updates_is_a_success_and_a_failed_search_is_not(self) -> None:
        automatic.finish([])
        self.assertEqual(self.result()["class"], "succeeded")
        self.output.truncate(0)
        self.output.seek(0)
        automatic.finish([], "automatic_channel")
        result = self.result()
        self.assertEqual((result["class"], result["reason"]), ("refused", "automatic_channel"))

    def test_one_refused_update_beside_an_installed_one_is_partial(self) -> None:
        done, refused = php_update(), php_update()
        done.stop("succeeded", "")
        refused.stop("refused", "automatic_older")
        automatic.finish([done, refused])
        result = self.result()
        self.assertEqual((result["class"], result["reason"]), ("partial", "automatic_older"))

    def test_a_held_tool_does_not_make_the_run_fail(self) -> None:
        held = tool_update("haproxy", NEW_PROXY, HASH + "haproxy-3.5.2")
        held.stop("refused", "automatic_line")
        done = php_update()
        done.stop("succeeded", "")
        for updates in ([held], [done, held]):
            self.output.truncate(0)
            self.output.seek(0)
            automatic.finish(updates)
            result = self.result()
            self.assertEqual((result["class"], result.get("reason")), ("succeeded", None))

    def test_a_skipped_run_gives_its_own_reason_and_each_update_keeps_its_own(self) -> None:
        unsigned, held, waiting = (
            php_update(),
            tool_update("haproxy", NEW_PROXY, HASH + "haproxy-3.5.2"),
            tool_update("caddy", OLD_CADDY, NEW_CADDY),
        )
        unsigned.stop("refused", "automatic_signature")
        held.stop("refused", "automatic_line")
        automatic.finish([unsigned, held, waiting], "maintenance_lock")
        result = self.result()
        self.assertEqual((result["class"], result["reason"]), ("refused", "maintenance_lock"))
        self.assertEqual(
            [update.reason for update in (unsigned, held, waiting)],
            ["automatic_signature", "automatic_line", "maintenance_lock"],
        )


class InstallTests(RunCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.resumed: list[str] = []
        self.run_begun = ScheduledRun("runtimes", "/payload", "text", {})
        for name, value in {
            "hold_server": mock.Mock(),
            "enable_timer": self.resumed.append,
            "remove_old_builds": mock.Mock(),
        }.items():
            patch = mock.patch.object(automatic, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def install(self, updates: list[Update], *failures: Exception | None) -> mock.Mock:
        ends = iter(failures)

        def build(update: Update) -> None:
            if (failure := next(ends, None)) is not None:
                raise failure
            update.stop("succeeded", "")

        with mock.patch.object(automatic, "install_build", side_effect=build) as install:
            try:
                automatic.install_all(updates, self.run_begun)
            except Refused as refusal:
                automatic.finish(updates, refusal.reason)
        return install

    def test_an_installed_build_is_reported(self) -> None:
        self.install([php_update()])
        self.assertEqual(self.result()["class"], "succeeded")
        self.assertEqual(self.resumed, [TIMER])

    def test_a_stop_between_two_updates_keeps_the_schedule_on(self) -> None:
        updates = [php_update(), php_update()]
        with self.assertRaises(RunStopped):
            self.install(updates, None, RunStopped())
        self.assertEqual([update.outcome for update in updates], ["succeeded", ""])
        self.assertEqual(self.resumed, [TIMER])

    def test_every_update_is_named_with_the_fields_a_reader_takes(self) -> None:
        self.install([php_update()])
        (row,) = cast(list[dict[str, object]], self.result()["updates"])
        self.assertEqual(tuple(row), UPDATE_FIELDS)
        self.assertEqual((row["from"], row["to"]), ("8.4.28", "8.4.29"))

    def test_an_update_without_enough_time_left_is_not_begun(self) -> None:
        late = replace(self.run_begun, began=self.run_begun.began - 14400 + 1700)
        with mock.patch.object(self, "run_begun", late):
            self.install([php_update()]).assert_not_called()
        result = self.result()
        self.assertEqual((result["class"], result["reason"]), ("refused", "maintenance_time"))
        # Nothing was begun, so nothing paused the schedule and nothing has to resume it.
        self.assertEqual(self.resumed, [])

    def test_a_busy_server_is_left_alone(self) -> None:
        with mock.patch.object(
            automatic, "hold_server", side_effect=Refused("maintenance_site_work")
        ):
            self.install([php_update()]).assert_not_called()
        result = self.result()
        self.assertEqual((result["class"], result["reason"]), ("refused", "maintenance_site_work"))
        self.assertEqual(self.resumed, [])

    def test_a_failed_update_leaves_the_schedule_paused_and_stops_the_rest(self) -> None:
        for reason in (
            "automatic_rolled_back",
            "automatic_rollback_failed",
            "automatic_build_left",
        ):
            self.output.truncate(0)
            self.output.seek(0)
            with self.subTest(reason=reason):
                install = self.install([php_update(), php_update()], RolledBack(reason))
                install.assert_called_once()
                result = self.result()
                self.assertEqual((result["class"], result["reason"]), ("partial", reason))
                self.assertEqual(self.resumed, [])


class RollBackTests(RunCase):
    """What one failed PHP update puts back, in order."""

    @contextlib.contextmanager
    def server(
        self,
        failure: Exception | None,
        steps: list[str],
        sites: tuple[str, ...] = ("shop",),
        stuck: str = "",
        delete_failure: Exception | None = None,
    ) -> Iterator[dict[str, str]]:
        profiles = {"php84": OLD, "php84_redis": "", "php85": HASH + "php-with-extensions-8.5.2"}
        numbers = {"php84": 4}

        def update(item: dict[str, object], document: dict[str, object]) -> None:
            profiles["php84"], numbers["php84"] = NEW, 5
            if failure is not None:
                raise failure

        def affected(row: Update) -> tuple[dict[str, object], automatic_tools.Served]:
            row.sites = list(sites)
            return {}, automatic_tools.Served()

        def return_site(site: str, entry: str, document: dict[str, object]) -> None:
            if site == stuck:
                raise BlockingIOError
            steps.append(f"{site} on {entry}")

        def restore(document: dict[str, object], site: str) -> bool:
            steps.append(f"{site} work")
            return True

        def back(entry: str, previous: int) -> None:
            steps.append("profile")
            profiles[entry], numbers[entry] = OLD, previous

        def delete(entry: str, failed: int) -> None:
            steps.append(f"delete {failed}")
            if delete_failure is not None:
                raise delete_failure

        with (
            mock.patch.multiple(
                automatic,
                profile_path=profiles.__getitem__,
                generation=numbers.__getitem__,
                affected_sites=affected,
                update_php=update,
                verify_php_site=mock.Mock(),
                return_site=return_site,
                php_state=lambda site: {"complete": True},
                pause_schedule=lambda group: steps.append("paused"),
                return_profile=back,
                delete_failed_build=delete,
                remove_client_profile=lambda entry: steps.append("client"),
                restart=lambda unit: steps.append("master"),
                running_executable=mock.Mock(),
                restore=restore,
            ),
            mock.patch("runtimes.bodies.automatic.signal.signal"),
        ):
            yield profiles

    def test_every_site_serves_from_the_previous_build_again(self) -> None:
        steps: list[str] = []
        with (
            self.server(ValueError("readiness"), steps) as profiles,
            self.assertRaises(RolledBack) as raised,
        ):
            automatic.install_build(php_update())
        self.assertEqual(raised.exception.reason, "automatic_rolled_back")
        self.assertEqual(
            steps,
            [
                "paused",
                "paused",
                "shop on php85",
                "profile",
                "client",
                "master",
                "shop on php84",
                "shop work",
                "delete 5",
            ],
        )
        self.assertEqual(profiles["php84"], OLD)

    def test_a_failed_php_build_that_cannot_be_deleted_leaves_no_site_behind(self) -> None:
        steps: list[str] = []
        failure = subprocess.TimeoutExpired("nix-env", 120)
        with (
            self.server(ValueError("readiness"), steps, delete_failure=failure),
            self.assertRaises(RolledBack) as raised,
        ):
            automatic.install_build(php_update())
        self.assertEqual(steps[-3:], ["shop on php84", "shop work", "delete 5"])
        self.assertEqual(raised.exception.reason, "automatic_build_left")

    def test_a_stop_request_after_changes_began_also_rolls_back(self) -> None:
        steps: list[str] = []
        with self.server(RunStopped(), steps), self.assertRaises(RolledBack):
            automatic.install_build(php_update())
        self.assertEqual(steps[-2:], ["shop work", "delete 5"])

    def test_a_site_that_cannot_return_does_not_strand_the_others(self) -> None:
        steps: list[str] = []
        with (
            self.server(ValueError("readiness"), steps, ("blog", "shop", "wiki"), "shop"),
            self.assertRaises(RolledBack) as raised,
        ):
            automatic.install_build(php_update())
        self.assertEqual(raised.exception.reason, "automatic_rollback_failed")
        self.assertEqual(
            steps[-6:],
            [
                "blog on php84",
                "blog work",
                "shop work",
                "wiki on php84",
                "wiki work",
                "delete 5",
            ],
        )

    def test_a_runtime_changed_meanwhile_is_left_alone(self) -> None:
        with (
            self.server(None, []) as profiles,
            self.assertRaisesRegex(Refused, "automatic_changed"),
        ):
            profiles["php84"] = NEW
            automatic.install_build(php_update())


class ServingToolTests(RunCase):
    """A new Caddy or HAProxy build restarts what serves the sites."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self.steps: list[str] = []
        # What the profile selects, what each service runs, and who does not answer on a build.
        self.profile = ""
        self.running: dict[str, str] = {}
        self.silent: dict[str, set[str]] = {}
        # The HTTP status of each site on a build, when it is not the one ``silent`` gives.
        self.statuses: dict[str, dict[str, int]] = {}
        self.names: tuple[str, ...] = ("blog", "shop", "wiki")
        self.delete_failure: Exception | None = None
        self.addCleanup(update.HELD_SITES.clear)

    def select(self, entry: str, path: str) -> None:
        self.steps.append("new profile")
        self.profile, self.number = path, 5

    def nix_env(self, argv: list[str], **options: object) -> str:
        if "--switch-generation" in argv:
            self.steps.append("previous profile")
            self.profile, self.number = self.source, 4
        elif "--delete-generations" in argv:
            self.steps.append("failed build deleted")
            if self.delete_failure is not None:
                raise self.delete_failure
        else:
            raise AssertionError(argv)
        return ""

    def restart(self, unit: str) -> None:
        self.steps.append(unit)
        self.running[unit] = self.profile

    def executable(self, unit: str, expected: str) -> None:
        if expected != f"{self.running[unit]}/bin/{self.entry}":
            raise ValueError("another executable")

    def status(self, site: SimpleNamespace) -> int:
        unit = (
            "caddy.service" if self.entry == "caddy" else f"haproxy-site@{site.identifier}.service"
        )
        build = self.running.get(unit, "")
        if site.identifier in self.statuses.get(build, ()):
            return self.statuses[build][site.identifier]
        if site.identifier not in self.names:
            self.assertEqual(site.names, ["barectl-unknown.invalid"])
            return 404
        return 503 if site.identifier in self.silent.get(build, ()) else 200

    def install(self, entry: str, source: str, target: str) -> Update:
        with (
            self.server(entry, source, target) as wanted,
            mock.patch("runtimes.bodies.automatic.signal.signal"),
        ):
            automatic.install_build(wanted)
        return wanted

    @contextlib.contextmanager
    def server(self, entry: str, source: str, target: str) -> Iterator[Update]:
        self.entry, self.source, self.profile, self.number = entry, source, source, 4
        names = self.names
        proxies = [f"haproxy-site@{name}.service" for name in names]
        self.running = dict.fromkeys(["caddy.service"] if entry == "caddy" else proxies, source)
        rows = [{"identifier": name, "names": [name], "readiness": "/"} for name in names]
        wanted = tool_update(entry, source, target)
        with (
            mock.patch.multiple(
                automatic,
                profile_path=lambda name: self.profile,
                generation=lambda name: self.number,
                native=self.nix_env,
                native_state=lambda *args, **options: {"sites": rows},
                check_tool_build=lambda *args: self.steps.append("checked"),
                pause_schedule=lambda group: self.steps.append("paused"),
                set_profile=self.select,
            ),
            mock.patch.multiple(
                automatic_tools,
                haproxy_units=lambda: proxies,
                open_site_lock=lambda site: os.open("/dev/null", os.O_RDONLY),
                readiness_status=self.status,
                restart=self.restart,
                running_executable=self.executable,
                hap_wait=mock.Mock(),
                run=mock.Mock(),
                ANSWER_SECONDS=0,
                BASELINE_SECONDS=0,
            ),
            mock.patch("runtimes.bodies.automatic_tools.time.sleep"),
        ):
            yield wanted

    def stopped_at(self, step: int) -> tuple[bool, Update]:
        """Deliver SIGTERM before the numbered line of one update's own code."""
        seen = 0
        sources = (automatic.__file__, automatic_tools.__file__)

        def trace(frame: FrameType, event: str, _argument: object) -> TraceFunction | None:
            nonlocal seen
            if frame.f_code.co_filename not in sources:
                return None
            line = linecache.getline(frame.f_code.co_filename, frame.f_lineno).lstrip()
            # Python answers a signal after a call or a jump, so never on these two between an
            # exception and its handler's first call.
            if (
                event == "line"
                and not line.startswith(("except ", "try:"))
                and signal.getsignal(signal.SIGTERM) is stop_requested
            ):
                seen += 1
                if seen == step:
                    signal.raise_signal(signal.SIGTERM)
            return trace

        self.steps = []
        before, handler = sys.gettrace(), signal.signal(signal.SIGTERM, stop_requested)
        with (
            self.server("caddy", OLD_CADDY, NEW_CADDY) as wanted,
            mock.patch.multiple(
                automatic,
                hold_server=mock.Mock(),
                enable_timer=lambda unit: self.steps.append("resumed"),
                remove_old_builds=mock.Mock(),
            ),
            contextlib.suppress(RunStopped, Refused),
        ):
            sys.settrace(trace)
            try:
                automatic.install_all([wanted], ScheduledRun("runtimes", "/payload", "text", {}))
            finally:
                sys.settrace(before)
                signal.signal(signal.SIGTERM, handler)
        return seen >= step, wanted

    def test_a_stop_at_any_moment_leaves_the_build_the_result_names(self) -> None:
        for build, silent in (("good", set[str]()), ("bad", {"shop"})):
            self.silent = {NEW_CADDY: silent}
            step, stopped, outcomes = 0, True, set[str]()
            while stopped:
                step += 1
                with self.subTest(build=build, step=step):
                    stopped, wanted = self.stopped_at(step)
                    outcomes.add(wanted.outcome)
                    kept = NEW_CADDY if wanted.outcome == "succeeded" else OLD_CADDY
                    self.assertEqual((self.profile, self.running["caddy.service"]), (kept, kept))
                    # Paused before the first change, and on again only after an installed build.
                    paused = "paused" in self.steps and "resumed" not in self.steps
                    self.assertEqual(paused, wanted.outcome == "partial", self.steps)
            self.assertGreater(step, 50)
            self.assertEqual(
                outcomes, {"", "partial", "succeeded"} if build == "good" else {"", "partial"}
            )

    def test_a_site_that_stops_answering_brings_the_previous_caddy_back(self) -> None:
        self.silent = {NEW_CADDY: {"shop"}}
        with self.assertRaises(RolledBack) as raised:
            self.install("caddy", OLD_CADDY, NEW_CADDY)
        self.assertEqual(raised.exception.reason, "automatic_rolled_back")
        self.assertEqual(
            self.steps,
            [
                "checked",
                "paused",
                "new profile",
                "caddy.service",
                "paused",
                "previous profile",
                "caddy.service",
                "failed build deleted",
            ],
        )
        self.assertEqual(self.running, {"caddy.service": OLD_CADDY})
        self.assertEqual(update.HELD_SITES, {})

    def test_a_failed_build_that_cannot_be_deleted_never_keeps_sites_on_it(self) -> None:
        for failure in (ValueError("nix-env: lock"), subprocess.TimeoutExpired("nix-env", 120)):
            for entry, source, target in (
                ("caddy", OLD_CADDY, NEW_CADDY),
                ("haproxy", OLD_PROXY, NEW_PROXY),
            ):
                with self.subTest(failure=failure, entry=entry):
                    self.steps = []
                    self.silent, self.delete_failure = {target: {"shop"}}, failure
                    with self.assertRaises(RolledBack) as raised:
                        self.install(entry, source, target)
                    self.assertEqual(set(self.running.values()), {source})
                    self.assertEqual(self.steps[-1], "failed build deleted")
                    self.assertEqual(raised.exception.reason, "automatic_build_left")

    def test_a_site_that_failed_before_is_reported_and_rolls_nothing_back(self) -> None:
        self.silent = {OLD_CADDY: {"blog", "wiki"}, NEW_CADDY: {"wiki"}}
        done = self.install("caddy", OLD_CADDY, NEW_CADDY)
        self.assertEqual(self.running, {"caddy.service": NEW_CADDY})
        self.assertEqual((done.sites, done.failing), (["blog", "shop", "wiki"], ["wiki"]))

    def test_a_caddy_that_answers_nothing_returns_whatever_the_sites_did_before(self) -> None:
        silent = dict.fromkeys(("blog", "shop", "wiki", "the web server"), 0)
        for name, sites, before in (
            ("no sites", (), {}),
            ("a maintenance page", ("blog", "shop"), {"blog": 503, "shop": 503}),
            ("no answer", ("blog",), {"blog": 0}),
        ):
            with self.subTest(name):
                self.names, self.statuses = sites, {OLD_CADDY: before, NEW_CADDY: silent}
                with self.assertRaises(RolledBack) as raised:
                    self.install("caddy", OLD_CADDY, NEW_CADDY)
                self.assertEqual(raised.exception.reason, "automatic_rolled_back")
                self.assertEqual(self.running, {"caddy.service": OLD_CADDY})

    def test_a_site_that_showed_an_error_page_must_still_answer(self) -> None:
        """The web server itself answers; one site no longer does, such as on port 443."""
        self.statuses = {OLD_CADDY: {"shop": 503}, NEW_CADDY: {"shop": 0}}
        with self.assertRaises(RolledBack):
            self.install("caddy", OLD_CADDY, NEW_CADDY)
        self.statuses = {OLD_CADDY: {"shop": 503}, NEW_CADDY: {"shop": 502}}
        self.assertEqual(self.install("caddy", OLD_CADDY, NEW_CADDY).failing, ["shop"])

    def test_one_slow_answer_before_the_update_does_not_excuse_a_site(self) -> None:
        answers = iter([0])
        status = self.status

        def slow_once(site: SimpleNamespace) -> int:
            return next(answers, status(site)) if site.identifier == "shop" else status(site)

        self.silent = {NEW_CADDY: {"shop"}}
        with mock.patch.object(self, "status", slow_once), self.assertRaises(RolledBack):
            self.install("caddy", OLD_CADDY, NEW_CADDY)

    def test_a_caddy_that_answered_nothing_before_is_not_updated(self) -> None:
        self.statuses = {OLD_CADDY: {"the web server": 0}}
        with self.assertRaisesRegex(Refused, "automatic_web_server"):
            self.install("caddy", OLD_CADDY, NEW_CADDY)
        self.assertEqual(self.steps, [])
        self.assertEqual(self.running, {"caddy.service": OLD_CADDY})

    def test_haproxy_stops_at_its_first_failure_and_leaves_the_other_sites_alone(self) -> None:
        self.silent = {NEW_PROXY: {"shop"}}
        with self.assertRaises(RolledBack) as raised:
            self.install("haproxy", OLD_PROXY, NEW_PROXY)
        self.assertEqual(raised.exception.reason, "automatic_rolled_back")
        blog, shop = "haproxy-site@blog.service", "haproxy-site@shop.service"
        self.assertEqual(
            self.steps[2:],
            [
                "new profile",
                blog,
                shop,
                "paused",
                "previous profile",
                blog,
                shop,
                "failed build deleted",
            ],
        )
        self.assertEqual(set(self.running.values()), {OLD_PROXY})

    def test_a_site_that_does_not_return_is_an_incomplete_rollback(self) -> None:
        status, restarted = self.status, "caddy.service"

        def gone(site: SimpleNamespace) -> int:
            return 0 if site.identifier == "shop" and restarted in self.steps else status(site)

        with (
            mock.patch.object(self, "status", gone),
            self.assertRaises(RolledBack) as raised,
        ):
            self.install("caddy", OLD_CADDY, NEW_CADDY)
        self.assertEqual(raised.exception.reason, "automatic_rollback_failed")

    def test_a_site_being_deployed_leaves_the_server_alone(self) -> None:
        with (
            mock.patch.object(automatic_tools, "hold_sites", side_effect=Refused("busy")),
            self.assertRaisesRegex(Refused, "busy"),
        ):
            self.install("caddy", OLD_CADDY, NEW_CADDY)
        self.assertEqual(self.steps, [])

    def test_a_configuration_changed_during_the_download_is_checked_again(self) -> None:
        with (
            mock.patch.object(automatic, "check_again", side_effect=Refused("automatic_check")),
            self.assertRaisesRegex(Refused, "automatic_check"),
        ):
            self.install("haproxy", OLD_PROXY, NEW_PROXY)
        self.assertEqual(self.steps, [])


class HeldWorkTests(SimpleTestCase):
    def hold(self, fences: list[str], *, held: bool) -> list[str]:
        calls: list[str] = []

        def fence(document: object, site: str) -> str:
            calls.append("fence")
            return fences.pop(0)

        with mock.patch.multiple(
            automatic,
            fence=fence,
            work_held=lambda site: held,
            restore=lambda document, site: calls.append("restore"),
        ):
            automatic.hold_work({}, "shop")
        return calls

    def test_work_the_failed_step_paused_partly_is_paused_again(self) -> None:
        self.assertEqual(self.hold([""], held=False), ["fence"])
        self.assertEqual(self.hold(["refused"], held=True), ["fence"])
        self.assertEqual(self.hold(["partial", ""], held=False), ["fence", "restore", "fence"])
        with self.assertRaises(ValueError):
            self.hold(["partial", "partial"], held=False)

    def test_a_php_service_that_keeps_failing_is_stopped_before_the_site_is_read(self) -> None:
        states = {"php-fpm-site-php84@shop.service": "activating"}
        with (
            mock.patch.object(
                automatic, "active_state", side_effect=lambda unit: states.get(unit, "active")
            ),
            mock.patch.object(automatic, "run") as run,
        ):
            automatic.settle_services("shop")
        self.assertEqual(
            [call.args[0][1:] for call in run.call_args_list],
            [[verb, "php-fpm-site-php84@shop.service"] for verb in ("stop", "reset-failed")],
        )


class SiteAdmissionTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        self.addCleanup(update.HELD_SITES.clear)

    def sites(self, *rows: dict[str, str], other: str = "8.5.2") -> list[str]:
        full = [{"state": "complete", "problem": "", "runtime": "php84", **row} for row in rows]
        active = [
            f"php-fpm-site-php84@{row['identifier']}.service"
            for row in full
            if row["runtime"] == "php84"
        ]
        with (
            mock.patch.object(automatic, "active_site_units", return_value=active),
            mock.patch.object(automatic, "recognised_version", return_value=other),
            mock.patch.object(automatic, "profile_path", return_value=""),
            mock.patch.object(
                automatic,
                "open_site_lock",
                side_effect=lambda site: os.open("/dev/null", os.O_RDONLY),
            ),
            mock.patch.object(automatic, "php_state", return_value={"complete": True}),
            mock.patch.object(automatic, "missing_php_modules", return_value=()),
        ):
            return automatic.sites_on("php84", full)  # type: ignore[arg-type]

    def test_only_the_runtimes_own_sites_move(self) -> None:
        self.assertEqual(
            self.sites({"identifier": "shop"}, {"identifier": "blog", "runtime": "php85"}),
            ["shop"],
        )

    def test_the_sites_locks_are_held_for_both_moves(self) -> None:
        self.sites({"identifier": "shop"})
        with update.site_lock("shop") as first, update.site_lock("shop") as second:
            self.assertEqual(first, second)
        os.fstat(update.HELD_SITES["shop"])

    def test_one_installed_php_version_updates_only_without_sites(self) -> None:
        self.assertEqual(self.sites(other=""), [])
        with self.assertRaisesRegex(Refused, "automatic_other_php"):
            self.sites({"identifier": "shop"}, other="")

    def test_an_incomplete_site_stops_php_updates(self) -> None:
        with self.assertRaisesRegex(Refused, "automatic_site"):
            self.sites({"identifier": "shop", "state": "partly_applied"})
