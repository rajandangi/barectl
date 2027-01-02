"""When Ubuntu installs updates and which ones, read back from its own files (#642)."""

import gzip
import json
import os
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Final, cast
from unittest import mock

from django.test import SimpleTestCase

from maintenance.observation import OFF, ON, PAUSED, RunResult
from security import update_schedule
from security.bodies import observe_updates
from security.update_schedule import (
    CUSTOM_FREQUENCY,
    CUSTOM_TIMER,
    EDITED,
    TIMER_FILE,
    UPDATES_FILE,
    Reading,
    Timing,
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
RAN: Final = {"at_us": 5, "result": "installed", "packages": ["libc6"], "this_boot": True}


def timer(name: str, **changes: str) -> dict[str, object]:
    return {
        "ActiveState": "active",
        "FragmentPath": f"/usr/lib/systemd/system/{name}",
        "DropInPaths": "",
        "NeedDaemonReload": "no",
        "NextElapseUSecRealtime": "@1798943400",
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
    last: object = None,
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
        "running": False,
        "last": last,
    }
    return recognize(row, periodic, installed=True)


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
                "stale lists",
                reading(TIMED_OTHER, SUNDAY, periodic=("0", "always")),
                CUSTOM_FREQUENCY,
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
        self.assertEqual([row.entry for row in found.updates], ["libc6"])
        for result, expected in (
            ("failed", ("partial", "updates_failed")),
            ("not_run", ("refused", "updates_not_run")),
            ("interrupted", ("", "")),
        ):
            found = cast(RunResult, reading(last={**RAN, "result": result}).schedule.last)
            self.assertEqual((found.outcome, found.reason), expected)
        with self.assertRaises(KeyError):
            reading(last={**RAN, "result": "odd"})


def log(at: int, *lines: str) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))
    return "".join(f"{stamp},315 {line}\n" for line in lines)


class RunLogTests(SimpleTestCase):
    """Log lines as Ubuntu 26.04's unattended-upgrades 2.12 wrote them."""

    STARTED = "INFO Starting unattended upgrades script"

    def run_of(self, current: str, older: str = "", *, ended: bool = True) -> dict[str, object]:
        entries = [
            {
                "MESSAGE_ID": observe_updates.STARTING,
                "INVOCATION_ID": "a",
                "__REALTIME_TIMESTAMP": "1798893720209911",
                "_BOOT_ID": "boot",
            }
        ]
        if ended:
            entries.insert(
                0,
                {
                    **entries[0],
                    "MESSAGE_ID": observe_updates.FINISHED,
                    "__REALTIME_TIMESTAMP": "1798893725790470",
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
            with (
                mock.patch.object(observe_updates, "LOG", os.fspath(path)),
                mock.patch.object(observe_updates, "BOOT_ID", os.fspath(boot)),
                mock.patch.object(observe_updates, "native", return_value=journal),
            ):
                return observe_updates.last_run(running=False) or {}

    def test_only_this_runs_lines_decide_what_it_did(self) -> None:
        at = 1798893720
        installed = log(
            at, self.STARTED, "INFO Packages that will be upgraded: libc6 openssl"
        ) + log(at + 5, "INFO All upgrades installed")
        cases: tuple[tuple[str, str, list[str]], ...] = (
            ("installed", installed, ["libc6", "openssl"]),
            ("none", log(at, self.STARTED, "INFO No packages found that can be upgraded"), []),
            ("ran", log(at, self.STARTED, "INFO Alles erledigt"), []),
            (
                "failed",
                log(at, self.STARTED, "ERROR Lock could not be acquired", "INFO No packages found"),
                [],
            ),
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

    def test_a_rotated_log_and_a_run_that_never_ended(self) -> None:
        text = log(1798893721, self.STARTED, "INFO All upgrades installed")
        self.assertEqual(self.run_of("", older=text)["result"], "installed")
        self.assertEqual(self.run_of(text, ended=False)["result"], "interrupted")


class ReadingFailureTests(SimpleTestCase):
    def test_a_row_outside_its_own_form_is_never_read_as_off(self) -> None:
        good = reading(last=RAN)
        self.assertEqual(replace(good.schedule).state, ON)
        with self.assertRaises(ValueError):
            recognize(
                {"updates_file": 1, "timer_file": None, "timers": {}, "last": None},
                ("1", "1"),
                installed=True,
            )
