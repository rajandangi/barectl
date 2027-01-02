"""When Ubuntu installs updates and which ones, read back from its own files (#642)."""

import gzip
import json
import os
import stat
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Final, cast
from unittest import mock

from django.test import SimpleTestCase

from maintenance.observation import OFF, ON, PAUSED, RunResult
from security import update_schedule
from security.bodies import observe_updates
from security.change import BODY_BYTES
from security.update_schedule import (
    CUSTOM_FREQUENCY,
    CUSTOM_LISTS,
    CUSTOM_SERVICE,
    CUSTOM_TIMER,
    EDITED,
    FILE_MODE,
    LISTS_OFF,
    LISTS_STOPPED,
    NOT_INSTALLED,
    TIMER_FILE,
    UPDATES_FILE,
    Reading,
    Timing,
    limits,
    recognize,
    timer_text,
    updates_text,
)

# As `apt-config dump` and `systemd-analyze verify` accepted them on Ubuntu 26.04.
TIMED_OTHER: Final = """\
// Set by Barectl: which Ubuntu updates install by themselves.
#clear Unattended-Upgrade::Allowed-Origins;
Unattended-Upgrade::Allowed-Origins {
\t"${distro_id}:${distro_codename}";
\t"${distro_id}:${distro_codename}-updates";
};
APT::Periodic::Unattended-Upgrade "always";
"""
SUNDAY: Final = """\
# Set by Barectl: when Ubuntu installs updates by itself.
[Timer]
OnCalendar=
OnCalendar=Sun *-*-* 04:30:00 Asia/Kathmandu
AccuracySec=1s
RandomizedDelaySec=0
Persistent=false
"""
WEEKLY: Final = Timing("weekly", "Sun", "04:30", "Asia/Kathmandu")
RAN: Final = {
    "at_us": 5,
    "result": "installed",
    "packages": ["libc6"],
    "held": ["openssl"],
    "config": ["nginx"],
    "this_boot": True,
}


def timer(name: str, **changes: str) -> dict[str, object]:
    return {
        "ActiveState": "active",
        "FragmentPath": f"/usr/lib/systemd/system/{name}",
        "DropInPaths": "",
        "NeedDaemonReload": "no",
        "NextElapseUSecRealtime": "@1798943400",
        "LoadState": "loaded",
        **changes,
    }


def reading(
    updates: str | None = None,
    drop_in: str | None = None,
    *,
    periodic: tuple[str, str] = ("1", "1"),
    loaded: bool | None = None,
    upgrade: dict[str, str] | None = None,
    lists: dict[str, str] | None = None,
    service: dict[str, str] | None = None,
    last: object = None,
    installed: bool = True,
) -> Reading:
    paths = TIMER_FILE if (drop_in is not None if loaded is None else loaded) else ""
    row: dict[str, object] = {
        "updates_file": updates,
        "timer_file": drop_in,
        "timers": {
            "apt-daily.timer": timer("apt-daily.timer", **(lists or {})),
            "apt-daily-upgrade.timer": timer(
                "apt-daily-upgrade.timer", **{"DropInPaths": paths, **(upgrade or {})}
            ),
        },
        "services": {
            "apt-daily.service": timer("apt-daily.service"),
            "apt-daily-upgrade.service": timer("apt-daily-upgrade.service", **(service or {})),
        },
        "running": False,
        "last": last,
    }
    return recognize(row, periodic, installed=installed)


class FileFormTests(SimpleTestCase):
    def test_each_choice_has_one_exact_text(self) -> None:
        self.assertEqual(updates_text(("other",), timed=True), TIMED_OTHER)
        self.assertEqual(timer_text(WEEKLY), SUNDAY)
        # Ubuntu's own file already says this, so Barectl adds none.
        self.assertEqual(updates_text(("security",), timed=False), "")
        self.assertEqual(timer_text(Timing()), "")
        both = updates_text(("other", "security"), timed=False)
        self.assertIn('ESM:${distro_codename}-infra-security";', both)
        self.assertIn('${distro_codename}-updates";', both)
        self.assertNotIn("Periodic", both)

    def test_the_server_reads_the_files_barectl_writes(self) -> None:
        self.assertEqual(observe_updates.UPDATES_FILE, UPDATES_FILE)
        self.assertEqual(observe_updates.TIMER_FILE, TIMER_FILE)


class RecognizeTests(SimpleTestCase):
    def test_ubuntus_own_settings_are_security_updates_at_its_own_time(self) -> None:
        found = reading()
        self.assertTrue(found.enabled)
        self.assertEqual(found.outside, ())
        schedule = found.schedule
        self.assertEqual((schedule.state, schedule.selected), (ON, ("security",)))
        self.assertEqual((schedule.at, schedule.problem), ("", ""))
        self.assertEqual(schedule.next_us, 1798943400000000)
        self.assertEqual(schedule.observed, {"updates": "absent", "timer": "absent"})

    def test_barectls_own_files_are_a_supported_schedule(self) -> None:
        found = reading(TIMED_OTHER, SUNDAY, periodic=("1", "always"))
        self.assertTrue(found.enabled)
        self.assertEqual(found.outside, ())
        self.assertEqual(found.schedule.problem, "")
        self.assertEqual(found.schedule.selected, ("other",))
        self.assertEqual(update_schedule.timing_of(found.schedule), WEEKLY)

    def test_barectls_files_without_the_package_wait_to_be_removed(self) -> None:
        kept = reading(TIMED_OTHER, SUNDAY, periodic=("1", "always"), installed=False).schedule
        self.assertEqual((kept.state, kept.problem), (PAUSED, NOT_INSTALLED))
        gone = reading(installed=False).schedule
        self.assertEqual((gone.state, gone.problem), (OFF, ""))

    def test_anything_near_the_exact_form_is_reported(self) -> None:
        always = ("1", "always")
        cases: tuple[tuple[str, Reading, str], ...] = (
            (
                "foreign origin",
                reading(TIMED_OTHER.replace("-updates", "-proposed"), SUNDAY),
                EDITED,
            ),
            ("empty file", reading(""), EDITED),
            ("no time zone", reading(None, SUNDAY.replace(" Asia/Kathmandu", "")), EDITED),
            ("bad time", reading(None, SUNDAY.replace("04:30", "24:30")), EDITED),
            ("catch up", reading(None, SUNDAY.replace("=false", "=true")), EDITED),
            ("always alone", reading(periodic=always), CUSTOM_FREQUENCY),
            ("every week", reading(periodic=("1", "7")), CUSTOM_FREQUENCY),
            (
                "a later file undoes always",
                reading(TIMED_OTHER, SUNDAY, periodic=("1", "1")),
                CUSTOM_FREQUENCY,
            ),
            (
                "a later file turns a chosen time off",
                reading(TIMED_OTHER, SUNDAY, periodic=("1", "0")),
                CUSTOM_FREQUENCY,
            ),
            (
                "masked service",
                reading(
                    service={
                        "LoadState": "masked",
                        "FragmentPath": "/etc/systemd/system/apt-daily-upgrade.service",
                    }
                ),
                CUSTOM_SERVICE,
            ),
            (
                "changed service",
                reading(
                    service={
                        "DropInPaths": "/etc/systemd/system/apt-daily-upgrade.service.d/a.conf"
                    }
                ),
                CUSTOM_SERVICE,
            ),
            (
                "another drop-in",
                reading(upgrade={"DropInPaths": f"{TIMER_FILE} /etc/x.timer.d/a.conf"}),
                CUSTOM_TIMER,
            ),
            ("list timer", reading(lists={"DropInPaths": "/etc/x.timer.d/a.conf"}), CUSTOM_TIMER),
            (
                "own unit",
                reading(upgrade={"FragmentPath": "/etc/systemd/system/apt-daily-upgrade.timer"}),
                CUSTOM_TIMER,
            ),
        )
        for name, found, problem in cases:
            with self.subTest(name):
                self.assertIn(problem, found.outside)

    def test_each_interval_is_reported_by_itself(self) -> None:
        for periodic, outside in (
            (("7", "1"), (CUSTOM_LISTS,)),
            (("1", "7"), (CUSTOM_FREQUENCY,)),
            (("7", "7"), (CUSTOM_LISTS, CUSTOM_FREQUENCY)),
        ):
            with self.subTest(periodic):
                self.assertEqual(reading(periodic=periodic).outside, outside)
        # The edited file itself can say "always"; only another value is someone else's setting.
        edited = TIMED_OTHER.replace("-updates", "-proposed")
        for upgrade, outside in (("always", (EDITED,)), ("7", (EDITED, CUSTOM_FREQUENCY))):
            with self.subTest(upgrade):
                found = reading(edited, SUNDAY, periodic=("1", upgrade))
                self.assertEqual(found.outside, outside)

    def test_a_change_that_stopped_partway_shows_what_still_happens(self) -> None:
        without_time = reading(TIMED_OTHER, periodic=("1", "always"))
        self.assertEqual(without_time.outside, ())
        self.assertEqual((without_time.schedule.state, without_time.schedule.at), (ON, ""))
        without_choice = reading(None, SUNDAY)
        self.assertEqual(without_choice.schedule.selected, ("security",))
        self.assertEqual(without_choice.schedule.at, "04:30")
        not_loaded = reading(TIMED_OTHER, SUNDAY, periodic=("1", "always"), loaded=False)
        for found in (without_time, without_choice, not_loaded):
            self.assertIn("did not finish", found.schedule.problem)

    def test_a_setting_for_every_service_is_not_a_change_of_this_one(self) -> None:
        container = {"DropInPaths": "/run/systemd/system/service.d/zzz-lxc-service.conf"}
        self.assertEqual(reading(service=container).outside, ())

    def test_updates_that_still_install_are_on_when_the_lists_stand_still(self) -> None:
        # `dpkg-reconfigure unattended-upgrades` answered with No writes both values as "0",
        # and Barectl's file still says "always".
        refused = reading(TIMED_OTHER, SUNDAY, periodic=("0", "always"))
        for found in (refused, reading(periodic=("0", "1")), reading(periodic=("", "1"))):
            self.assertTrue(found.enabled)
            self.assertEqual(found.outside, ())
            self.assertEqual((found.schedule.state, found.schedule.problem), (ON, LISTS_OFF))
        self.assertEqual(update_schedule.timing_of(refused.schedule), WEEKLY)
        stopped = {"ActiveState": "inactive"}
        self.assertEqual(reading(lists=stopped).schedule.problem, LISTS_STOPPED)
        self.assertEqual(reading(periodic=("0", "0"), lists=stopped).schedule.problem, "")

    def test_off_and_a_stopped_timer_are_not_on(self) -> None:
        self.assertEqual(reading(periodic=("0", "0")).schedule.state, OFF)
        self.assertEqual(reading(periodic=("", "")).schedule.state, OFF)
        stopped = reading(upgrade={"ActiveState": "inactive"}).schedule
        self.assertEqual((stopped.state, stopped.next_us), (PAUSED, 0))

    def test_the_newest_run_keeps_its_packages_and_outcome(self) -> None:
        last = reading(last=RAN).schedule.last
        self.assertIsNotNone(last)
        found = cast(RunResult, last)
        self.assertEqual((found.at_us, found.outcome, found.reason), (5, "succeeded", ""))
        self.assertEqual(
            [(row.entry, row.reason) for row in found.updates],
            [("libc6", ""), ("openssl", "held"), ("nginx", "config")],
        )
        for result, expected in (
            ("failed", ("partial", "updates_failed")),
            ("broken", ("failed", "updates_broken")),
            ("config", ("partial", "updates_config")),
            ("already", ("succeeded", "updates_already")),
            ("not_run", ("refused", "updates_not_run")),
            ("interrupted", ("", "")),
        ):
            found = cast(RunResult, reading(last={**RAN, "result": result}).schedule.last)
            self.assertEqual((found.outcome, found.reason), expected)
        with self.assertRaises(KeyError):
            reading(last={**RAN, "result": "odd"})


class LimitTests(SimpleTestCase):
    """Settings that keep Ubuntu from installing at the shown time, as APT 3.2 dumps them."""

    def test_ubuntus_own_settings_limit_nothing(self) -> None:
        # /etc/apt/apt.conf.d of the Ubuntu 26.04 server image of 2026-10-16.
        self.assertEqual(
            limits(
                'APT::Periodic::Update-Package-Lists "1";\n'
                'APT::Periodic::Download-Upgradeable-Packages "0";\n'
                'APT::Periodic::AutocleanInterval "0";\n'
                'APT::Periodic::Unattended-Upgrade "1";\n'
                'Unattended-Upgrade "";\n'
                'Unattended-Upgrade::Package-Blacklist "";\n'
                'Unattended-Upgrade::DevRelease "auto";\n'
            ),
            (),
        )
        self.assertEqual(
            limits(
                'APT::Periodic::Enable "1";\nUnattended-Upgrade::Update-Days "";\n'
                'Unattended-Upgrade::InstallOnShutdown "false";\n'
                'Unattended-Upgrade::Postpone-For-Days "0";\n'
            ),
            (),
        )

    def test_each_limit_is_named(self) -> None:
        for line, word in (
            ('APT::Periodic::Enable "0";', "switched off"),
            ('Unattended-Upgrade::Update-Days:: "Mon";', "certain days"),
            ('unattended-upgrade::update-days::x "1";', "certain days"),
            ('Unattended-Upgrade::Package-Whitelist:: "nginx";', "named packages"),
            ('Unattended-Upgrade::InstallOnShutdown "true";', "shuts down"),
            ('Unattended-Upgrade::Postpone-For-Days "3";', "postponed"),
        ):
            with self.subTest(line):
                found = limits(f'APT "";\n{line}\n')
                self.assertEqual(len(found), 1)
                self.assertIn(word, found[0])


def log(at: int, *lines: str) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))
    return "".join(f"{stamp},315 {line}\n" for line in lines)


class RunLogTests(SimpleTestCase):
    """Log lines as Ubuntu 26.04's unattended-upgrades 2.12ubuntu9 writes them."""

    STARTED = "INFO Starting unattended upgrades script"
    WILL = "INFO Packages that will be upgraded: libc6 openssl"
    DONE = "INFO All upgrades installed"
    NONE = "INFO No packages found that can be upgraded unattended and no pending auto-removals"
    CONFIG = "WARNING Package nginx has conffile prompt and needs to be upgraded manually"
    HELD = "INFO Package openssl is marked to be held back."
    AT = 1798893720

    def run_of(
        self,
        current: str,
        older: str = "",
        *,
        ended: str = observe_updates.FINISHED,
        start: int = AT,
        stamp: int = 0,
    ) -> dict[str, object]:
        entries = [
            {
                "MESSAGE_ID": observe_updates.STARTING,
                "INVOCATION_ID": "a",
                "__REALTIME_TIMESTAMP": f"{start}209911",
                "_BOOT_ID": "boot",
            }
        ]
        if ended:
            entries.insert(
                0,
                {
                    **entries[0],
                    "MESSAGE_ID": ended,
                    "__REALTIME_TIMESTAMP": f"{start + 5}790470",
                },
            )
        journal = "\n".join(json.dumps(entry) for entry in entries)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "log"
            if current:
                path.write_text(current)
            if older:
                Path(f"{path}.1.gz").write_bytes(gzip.compress(older.encode()))
            boot = Path(directory) / "boot"
            boot.write_text("bo-ot\n")
            stamped = Path(directory) / "upgrade-stamp"
            if stamp:
                stamped.touch()
                os.utime(stamped, (stamp, stamp))
            with (
                mock.patch.object(observe_updates, "LOG", os.fspath(path)),
                mock.patch.object(observe_updates, "BOOT_ID", os.fspath(boot)),
                mock.patch.object(observe_updates, "STAMP", os.fspath(stamped)),
                mock.patch.object(observe_updates, "native", return_value=journal),
            ):
                return observe_updates.last_run(running=False) or {}

    def test_only_this_runs_lines_decide_what_it_did(self) -> None:
        at = self.AT
        installed = log(at, self.STARTED, self.WILL) + log(at + 5, self.DONE)
        cases: tuple[tuple[str, str, list[str]], ...] = (
            ("installed", installed, ["libc6", "openssl"]),
            ("none", log(at, self.STARTED, self.NONE), []),
            ("ran", log(at, self.STARTED, "INFO Alles erledigt"), []),
            ("failed", log(at, self.STARTED, "ERROR Lock could not be acquired", self.NONE), []),
            ("failed", log(at, "WARNING System is on battery power, stopping"), []),
            # A day before and a second after the run.
            ("not_run", log(at - 86400, "ERROR x") + log(at + 7, "INFO x"), []),
            ("not_run", "", []),
        )
        for result, text, packages in cases:
            with self.subTest(result, text=text):
                found = self.run_of(text)
                self.assertEqual((found["result"], found["packages"]), (result, packages))
                self.assertEqual(found["at_us"], 1798893720209911)
                self.assertTrue(found["this_boot"])

    def test_an_update_that_was_kept_back_is_named(self) -> None:
        related = (
            "INFO Package libssl3t64 is kept back because a related package is kept back or "
            "due to local apt_preferences(5)."
        )
        cases: tuple[tuple[str, tuple[str, ...], list[str], list[str]], ...] = (
            ("none", (self.NONE, self.HELD), ["openssl"], []),
            (
                "installed",
                (self.WILL, self.DONE, self.HELD, related),
                ["openssl", "libssl3t64"],
                [],
            ),
            ("config", (self.CONFIG, self.NONE), [], ["nginx"]),
            ("config", (self.CONFIG, self.WILL, self.DONE), [], ["nginx"]),
            ("failed", (self.CONFIG, self.WILL), [], ["nginx"]),
        )
        for result, lines, held, config in cases:
            with self.subTest(lines=lines):
                found = self.run_of(log(self.AT, self.STARTED, *lines))
                self.assertEqual(
                    (found["result"], found["held"], found["config"]), (result, held, config)
                )

    def test_a_run_that_did_not_finish_its_installation_is_not_a_success(self) -> None:
        started = log(self.AT, self.STARTED, self.WILL)
        self.assertEqual(self.run_of(started)["result"], "failed")
        # What was removed first says nothing about the installation.
        removed = log(self.AT, self.STARTED, self.DONE, self.WILL)
        self.assertEqual(self.run_of(removed)["result"], "failed")
        skipped = "WARNING package libc6 upgradable but fails to be marked for upgrade (E:x)"
        self.assertEqual(
            self.run_of(log(self.AT, self.STARTED, skipped, self.NONE))["result"], "failed"
        )
        for text in (started, started + log(self.AT + 1, self.DONE), ""):
            with self.subTest(text=text):
                found = self.run_of(text, ended=observe_updates.FAILED)
                self.assertEqual(found["result"], "broken")

    def test_a_second_start_on_one_day_is_not_a_missing_run(self) -> None:
        self.assertEqual(self.run_of("", stamp=self.AT - 3600)["result"], "already")
        self.assertEqual(self.run_of("", stamp=self.AT - 86400)["result"], "not_run")

    def test_a_rotated_log_and_a_run_that_never_ended(self) -> None:
        text = log(self.AT + 1, self.STARTED, self.WILL, self.DONE)
        self.assertEqual(self.run_of("", older=text)["result"], "installed")
        self.assertEqual(self.run_of(text, ended="")["result"], "interrupted")

    def test_the_repeated_hour_belongs_to_the_run_that_wrote_it(self) -> None:
        previous = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Berlin"
        time.tzset()
        try:
            # 02:30 on 2026-10-25, in summer time and an hour later in winter time.
            for start in (1792888200, 1792891800):
                text = log(start, self.STARTED, self.NONE)
                self.assertIn("2026-10-25 02:30:00", text)
                self.assertEqual(self.run_of(text, start=start)["result"], "none")
        finally:
            if previous is None:
                del os.environ["TZ"]
            else:
                os.environ["TZ"] = previous
            time.tzset()


class NativeReadTests(SimpleTestCase):
    """The file and journal reads themselves."""

    def test_only_a_plain_root_owned_file_of_the_written_mode_is_read(self) -> None:
        self.assertEqual(int(FILE_MODE, 8), observe_updates.FILE_MODE)
        self.assertIn(f'chmod {FILE_MODE} "$temporary"', BODY_BYTES.decode())
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "file"
            path.write_text("text")
            plain = {"st_mode": stat.S_IFREG | 0o644, "st_uid": 0, "st_gid": 0, "st_size": 4}
            for changes, expected in (
                ({}, "text"),
                ({"st_size": 4096}, "text"),
                ({"st_size": 4097}, ""),
                ({"st_uid": 1000}, ""),
                ({"st_gid": 1000}, ""),
                ({"st_mode": stat.S_IFREG | 0o600}, ""),
                ({"st_mode": stat.S_IFREG | 0o664}, ""),
                ({"st_mode": stat.S_IFLNK | 0o644}, ""),
                ({"st_mode": stat.S_IFDIR | 0o644}, ""),
            ):
                info = SimpleNamespace(**{**plain, **changes})
                with (
                    self.subTest(changes=changes),
                    mock.patch.object(Path, "lstat", return_value=info),
                ):
                    self.assertEqual(observe_updates.read_file(os.fspath(path)), expected)
            self.assertIsNone(observe_updates.read_file(os.fspath(path) + "-absent"))
            self.assertIsNone(observe_updates.read_file(os.fspath(path / "below")))
            with mock.patch.object(Path, "lstat", side_effect=PermissionError):
                self.assertEqual(observe_updates.read_file(os.fspath(path)), "")

    def test_the_journal_read_asks_systemd_itself_for_one_services_runs(self) -> None:
        with mock.patch.object(observe_updates, "native", return_value="") as native:
            self.assertIsNone(observe_updates.last_run(running=False))
        (argv,) = [call.args for call in native.call_args_list]
        self.assertEqual(argv[0], "/usr/bin/journalctl")
        # Only systemd's own messages: another process can write the same words.
        self.assertEqual(
            argv[-5:],
            (
                "_PID=1",
                "UNIT=apt-daily-upgrade.service",
                "MESSAGE_ID=7d4958e842da4a758f6c1cdc7b36dcc5",
                "MESSAGE_ID=39f53479d3a045ac8e11786248231fbf",
                "MESSAGE_ID=be02cf6855d2428ba40df7e9d022f03d",
            ),
        )
        for option in ("--output=json", "--reverse", "--lines=20", "--no-pager"):
            self.assertIn(option, argv)


class ReadingFailureTests(SimpleTestCase):
    def test_a_row_outside_its_own_form_is_never_read_as_off(self) -> None:
        good = reading(last=RAN)
        self.assertEqual(replace(good.schedule).state, ON)
        with self.assertRaises(ValueError):
            recognize(
                {"updates_file": 1, "timer_file": None, "timers": {}, "services": {}, "last": None},
                ("1", "1"),
                installed=True,
            )
