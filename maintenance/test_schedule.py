"""The fixed schedule a server updates itself with, and how a controller reads it (#623)."""

import hashlib
import json
import pathlib
import tempfile
from typing import override
from unittest import mock

from django.test import SimpleTestCase

from discovery import observations
from discovery.models import ObservationOutcome
from discovery.ssh import CommandResult
from maintenance import observation
from maintenance.bodies import observe, schedule
from maintenance.convention import (
    earlier_units,
    maintenance_calendar,
    maintenance_payload,
    maintenance_unit_text,
)

GROUP = "runtimes"
BOOT = "0f0e0d0c-0b0a-4908-8706-050403020100"
RUN: dict[str, object] = {"channel": "nixos-26.11", "entries": {"php84": "php84"}}
WEEKLY = ("weekly", "Sun", "03:30", "Europe/Berlin")
UPDATE: dict[str, object] = {
    "entry": "php84",
    "from": "8.4.28",
    "to": "8.4.29",
    "class": "succeeded",
    "reason": "",
    "failing": [],
}
RESULT: dict[str, object] = {"class": "succeeded", "sites": ["shop"], "updates": [UPDATE]}


def native_row(
    values: tuple[str, str, str, str] | None = WEEKLY, **changes: object
) -> dict[str, object]:
    """What the root read prints for one installed schedule."""
    show = {"LoadState": "loaded", "ActiveState": "active", "UnitFileState": "enabled"}
    row: dict[str, object] = {
        "service": None,
        "timer": None,
        "payload": None,
        "script_sha256": None,
        "timer_show": {**show, "NextElapseUSecRealtime": "@1798943400"},
        "service_show": {**show, "ActiveState": "inactive", "NextElapseUSecRealtime": ""},
        "last": None,
    }
    if values is not None:
        expression = maintenance_calendar(*values)
        row |= {
            "service": maintenance_unit_text(GROUP, "service", expression),
            "timer": maintenance_unit_text(GROUP, "timer", expression),
            "payload": maintenance_payload(GROUP, *values, RUN),
            "script_sha256": "a" * 64,
        }
    return row | changes


class CalendarTests(SimpleTestCase):
    def test_a_schedule_is_one_wall_clock_time_in_its_own_time_zone(self) -> None:
        self.assertEqual(maintenance_calendar("daily", "", "03:30", "UTC"), "*-*-* 03:30:00 UTC")
        self.assertEqual(maintenance_calendar(*WEEKLY), "Sun *-*-* 03:30:00 Europe/Berlin")

    def test_anything_else_is_refused(self) -> None:
        for values in (
            ("hourly", "", "03:30", "UTC"),
            ("daily", "Sun", "03:30", "UTC"),
            ("weekly", "", "03:30", "UTC"),
            ("daily", "", "24:00", "UTC"),
            ("daily", "", "3:30", "UTC"),
            ("daily", "", "03:30\n", "UTC"),
            ("daily", "", "03:30", "UTC\nOnCalendar=minutely"),
            ("daily", "", "03:30", "Europe/Berlin Mon"),
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                maintenance_calendar(*values)

    def test_a_missed_run_is_not_made_up_later(self) -> None:
        timer = maintenance_unit_text(GROUP, "timer", maintenance_calendar(*WEEKLY))
        self.assertIn("Persistent=false\n", timer)


class RunOrderTests(SimpleTestCase):
    def test_ubuntu_updates_then_runtimes_then_the_restart(self) -> None:
        ubuntu, runtimes = "apt-daily-upgrade.service", "barectl-maintenance-runtimes.service"
        self.assertEqual(earlier_units("ubuntu"), ())
        self.assertEqual(earlier_units("runtimes"), (ubuntu,))
        self.assertEqual(earlier_units("restart"), (ubuntu, runtimes))

    def test_systemd_never_ends_a_run_that_is_still_waiting_or_working(self) -> None:
        for group, seconds in (("runtimes", 4 * 3600), ("restart", 2 * 3600 + 1800)):
            with self.subTest(group=group):
                service = maintenance_unit_text(group, "service", "")
                self.assertIn(f"TimeoutStartSec={seconds}s\n", service)

    def test_only_a_run_refuses_a_manual_stop(self) -> None:
        for group in ("runtimes", "restart"):
            self.assertIn("RefuseManualStop=yes\n", maintenance_unit_text(group, "service", ""))
            self.assertNotIn("RefuseManualStop", maintenance_unit_text(group, "timer", ""))


class StopRunTests(SimpleTestCase):
    def stop(self, *running: bool) -> list[str]:
        """The signals sent while systemd answers ``running``, the last answer for good."""
        answers, sent = list(running), list[str]()
        self.now = 0.0

        def sleep(seconds: float) -> None:
            self.now += seconds

        with (
            mock.patch("maintenance.bodies.schedule.time.sleep", sleep),
            mock.patch("maintenance.bodies.schedule.time.monotonic", lambda: self.now),
            mock.patch.multiple(
                schedule,
                unit_running=lambda unit: answers.pop(0) if len(answers) > 1 else answers[0],
                reset_failed=lambda unit: None,
                run=lambda argv, **_options: sent.append(" ".join(argv[1:4])),
            ),
        ):
            schedule.stop_run("barectl-maintenance-runtimes.service")
        return sent

    def test_a_run_is_asked_to_end_and_then_ended_within_a_bounded_time(self) -> None:
        term, kill = "kill --kill-whom=main --signal=TERM", "kill --kill-whom=all --signal=KILL"
        self.assertEqual(self.stop(False), [])
        self.assertEqual(self.stop(True, True, False), [term, term])
        self.assertEqual(self.stop(*[True] * 61, False), [term] * 60 + [kill])
        with self.assertRaises(ValueError):
            self.stop(True)
        self.assertEqual(self.now, schedule.STOP_SECONDS + schedule.KILL_SECONDS)


class ProjectionTests(SimpleTestCase):
    def test_no_files_is_off(self) -> None:
        found = observation.project(GROUP, native_row(None))
        self.assertEqual(found.state, observation.OFF)
        self.assertEqual(found.observed["timer"], "absent")

    def test_an_installed_schedule_is_read_back_whole(self) -> None:
        last = {"at_us": 1798900000000000, "result": json.dumps(RESULT), "this_boot": True}
        found = observation.project(GROUP, native_row(last=last))
        self.assertEqual(found.state, observation.ON)
        self.assertEqual((found.frequency, found.weekday, found.at, found.timezone), WEEKLY)
        self.assertEqual(found.next_us, 1798943400000000)
        self.assertEqual(found.run, RUN)
        if found.last is None:
            self.fail("The last run was not read.")
        self.assertEqual(found.last.updates[0].to_version, "8.4.29")
        self.assertTrue(found.last.this_boot)
        stored = json.loads(json.dumps(found.document()))
        self.assertEqual(observation.from_document(stored), found)

    def test_a_disabled_timer_is_paused_and_has_no_next_run(self) -> None:
        show = {
            "LoadState": "loaded",
            "ActiveState": "inactive",
            "UnitFileState": "disabled",
            "NextElapseUSecRealtime": "",
        }
        found = observation.project(GROUP, native_row(timer_show=show))
        self.assertEqual((found.state, found.next_us), (observation.PAUSED, 0))

    def test_edited_or_missing_files_are_outside_supported_settings(self) -> None:
        for changes in (
            {"timer": None},
            {"payload": None},
            {"script_sha256": None},
            {"payload": "{}"},
            {"payload": "not json"},
            {"timer": maintenance_unit_text(GROUP, "timer", "*-*-* *:*:00 UTC")},
            {"service": "[Service]\nExecStart=/bin/true\n"},
        ):
            with self.subTest(changes=changes):
                found = observation.project(GROUP, native_row(None) | native_row(**changes))
                self.assertEqual(found.state, observation.OUTSIDE)

    def test_a_result_in_another_form_is_shown_as_an_unfinished_run(self) -> None:
        for text in (
            "",
            "[]",
            json.dumps({**RESULT, "class": "unknown"}),
            json.dumps({**RESULT, "reason": "<b>"}),
            json.dumps({**RESULT, "sites": ["../etc"]}),
            json.dumps({**RESULT, "updates": [{"entry": "php84"}]}),
            *(
                json.dumps({**RESULT, "updates": [{**UPDATE, "entry": entry}]})
                for entry in ("-wp", "wp-", "wp--cli", "wp/cli", "Wp-cli", "wp-cli\n")
            ),
            json.dumps({**RESULT, "updates": [{**UPDATE, "reason": "wp-cli"}]}),
            json.dumps({**RESULT, "updates": [{**UPDATE, "failing": ["../etc"]}]}),
        ):
            with self.subTest(text=text):
                found = observation.run_result({"at_us": 5, "result": text, "this_boot": False})
                self.assertEqual(found, observation.RunResult(5))

    def test_a_tool_is_named_as_its_package_and_its_silent_sites_are_kept(self) -> None:
        line = json.dumps(
            {**RESULT, "updates": [{**UPDATE, "entry": "wp-cli", "failing": ["shop"]}]}
        )
        found = observation.run_result({"at_us": 5, "result": line, "this_boot": False})
        if found is None:
            self.fail("The result was not read.")
        self.assertEqual((found.updates[0].entry, found.updates[0].failing), ("wp-cli", ("shop",)))
        row = observation.ObservedMaintenance("runtimes", last=found)
        stored = json.loads(json.dumps(row.document()))
        self.assertEqual(observation.from_document(stored), row)

    def test_an_unreadable_answer_is_no_answer(self) -> None:
        for result in (
            CommandResult(1, ""),
            CommandResult(0, "not json"),
            CommandResult(0, "{}"),
            CommandResult(0, json.dumps({GROUP: {}})),
        ):
            with (
                self.subTest(result=result),
                mock.patch("maintenance.observation.run_root", return_value=result),
            ):
                self.assertIsNone(observation.read(mock.Mock()))
                found = observations._maintenance(
                    mock.Mock(), readable=True, sites=True, releases=True
                )
                self.assertEqual(found.outcome, ObservationOutcome.INACCESSIBLE)
                self.assertEqual(
                    found.warning,
                    "The server's schedules could not be read. Check the server again.",
                )


class ServerFilesCase(SimpleTestCase):
    """The native programs, with their files under one temporary directory."""

    @override
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.timer_state = ""
        self.results: list[tuple[str, ...]] = []
        self.units: list[tuple[str, ...]] = []
        for target, value in {
            "schedule_file": lambda group, kind: str(self.root / f"{group}.{kind}"),
            "MAINTENANCE_ROOT": str(self.root),
            "current_text": lambda path: path.read_text() if path.exists() else None,
            "safe": lambda path, **_kwargs: True,
            "result": lambda *values: self.results.append(values),
            "stage": lambda name: None,
            "run": mock.Mock(),
            "systemctl": lambda *argv: self.units.append(argv),
            "stop_run": lambda unit: self.units.append(("stop_run", unit)),
            "daemon_reload": lambda: None,
            "note_reload": lambda: None,
            "enable_timer": lambda unit: self.units.append(("enable", unit)),
            "unit_file_state": lambda unit: self.timer_state,
            "load_state": lambda unit: "loaded" if self.timer_state else "not-found",
            "publish_unit_file": lambda path, text, before: pathlib.Path(path).write_text(text),
            "properties": lambda unit: {
                "ActiveState": "active",
                "UnitFileState": "enabled",
                "NextElapseUSecRealtime": "@1798943400",
            },
        }.items():
            patch = mock.patch.object(schedule, target, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.source = self.root / "program.sh"
        self.source.write_text("#!/bin/sh\n")

    def document(self, **changes: object) -> dict[str, object]:
        frequency, weekday, at, timezone = WEEKLY
        return {
            "group": GROUP,
            "state": "on",
            "frequency": frequency,
            "weekday": weekday,
            "at": at,
            "timezone": timezone,
            "observed": schedule.schedule_state(GROUP),
            "run": RUN,
        } | changes


class ApplyScheduleTests(ServerFilesCase):
    def test_the_reviewed_schedule_is_installed_and_recognized(self) -> None:
        schedule.apply_schedule(str(self.source), self.document())
        self.assertEqual(self.results, [("succeeded",)])
        self.assertEqual(self.units[-1], ("enable", "barectl-maintenance-runtimes.timer"))
        found = observation.project(
            GROUP,
            native_row(
                service=(self.root / "runtimes.service").read_text(),
                timer=(self.root / "runtimes.timer").read_text(),
                payload=(self.root / "runtimes.payload").read_text(),
                script_sha256=hashlib.sha256(b"#!/bin/sh\n").hexdigest(),
            ),
        )
        self.assertEqual((found.state, found.at), (observation.ON, "03:30"))
        for kind in ("script", "payload"):
            self.assertEqual((self.root / f"runtimes.{kind}").stat().st_mode & 0o777, 0o600)

    def test_two_controllers_reviews_cannot_both_apply(self) -> None:
        first, second = self.document(), self.document(at="05:00")
        schedule.apply_schedule(str(self.source), first)
        self.timer_state = "enabled"
        before = (self.root / "runtimes.payload").read_text()
        schedule.apply_schedule(str(self.source), second)
        self.assertEqual(self.results, [("succeeded",), ("refused", "evidence")])
        self.assertEqual((self.root / "runtimes.payload").read_text(), before)

    def test_a_time_zone_the_server_does_not_know_changes_nothing(self) -> None:
        with mock.patch.object(schedule, "run", side_effect=ValueError("unknown")):
            schedule.apply_schedule(str(self.source), self.document())
        self.assertEqual(self.results, [("refused", "maintenance_calendar")])
        self.assertFalse((self.root / "runtimes.payload").exists())
        self.assertEqual(self.units, [])

    def test_turning_it_off_removes_every_file(self) -> None:
        schedule.apply_schedule(str(self.source), self.document())
        self.timer_state = "enabled"
        document = self.document(state="off")
        with (
            mock.patch.object(schedule, "still_loaded", return_value=False),
            mock.patch.object(
                schedule, "remove_unit_file", lambda path, text: pathlib.Path(path).unlink()
            ),
        ):
            schedule.apply_schedule(str(self.source), document)
        self.assertEqual(self.results[-1], ("succeeded",))
        self.assertEqual([path.name for path in self.root.iterdir()], ["program.sh"])
        self.assertIn(("disable", "--now", "barectl-maintenance-runtimes.timer"), self.units)
        self.assertIn(("stop_run", "barectl-maintenance-runtimes.service"), self.units)

    def test_pausing_turns_only_the_timer_off(self) -> None:
        schedule.apply_schedule(str(self.source), self.document())
        self.timer_state = "enabled"
        self.assertTrue(schedule.pause_schedule(GROUP))
        self.assertTrue((self.root / "runtimes.payload").exists())
        self.timer_state = "disabled"
        self.assertFalse(schedule.pause_schedule(GROUP))

    def test_a_run_reads_only_its_own_exact_root_only_payload(self) -> None:
        schedule.apply_schedule(str(self.source), self.document())
        path = self.root / "runtimes.payload"
        self.assertEqual(schedule.run_payload(str(path))["run"], RUN)
        text = path.read_text()
        for changed in (text + " ", text.replace("03:30", "3:30"), "{}", ""):
            path.write_text(changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                schedule.run_payload(str(path))
        path.write_text(text)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            schedule.run_payload(str(path))


class LastRunTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        boot = tempfile.NamedTemporaryFile("w")  # noqa: SIM115 - closed by the cleanup
        self.addCleanup(boot.close)
        boot.write(BOOT + "\n")
        boot.flush()
        patch = mock.patch.object(observe, "BOOT_ID", boot.name)
        patch.start()
        self.addCleanup(patch.stop)

    def journal(
        self, *entries: tuple[str, str], boot: str = BOOT.replace("-", "")
    ) -> dict[str, object] | None:
        output = "\n".join(
            json.dumps(
                {
                    "MESSAGE": message,
                    "_SYSTEMD_INVOCATION_ID": invocation,
                    "__REALTIME_TIMESTAMP": "7",
                    "_BOOT_ID": boot,
                }
            )
            for invocation, message in entries
        )
        with mock.patch.object(observe, "native", return_value=output):
            return observe.last_run("barectl-maintenance-runtimes.service")

    def test_only_the_newest_run_answers(self) -> None:
        self.assertIsNone(self.journal())
        self.assertEqual(
            self.journal(
                ("b", 'barectl-result {"class":"succeeded"}'),
                ("b", "barectl-stage find"),
                ("a", 'barectl-result {"class":"refused"}'),
            ),
            {"at_us": 7, "result": '{"class":"succeeded"}', "this_boot": True},
        )

    def test_a_run_cut_short_never_shows_an_older_result(self) -> None:
        self.assertEqual(
            self.journal(
                ("b", "barectl-stage find"), ("a", 'barectl-result {"class":"succeeded"}')
            ),
            {"at_us": 7, "result": "", "this_boot": True},
        )

    def test_a_run_before_the_last_restart_is_told_apart(self) -> None:
        before = self.journal(("a", 'barectl-result {"class":"succeeded"}'), boot="f" * 32)
        self.assertEqual(
            before, {"at_us": 7, "result": '{"class":"succeeded"}', "this_boot": False}
        )
