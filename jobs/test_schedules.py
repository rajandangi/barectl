"""The server's own schedules in Jobs, from a fresh controller's stored observation (#640)."""

import contextlib
import io
from dataclasses import replace
from datetime import UTC, datetime

from django.test import SimpleTestCase

from discovery.fakes import COLLECTED
from discovery.models import ObservationOutcome
from discovery.snapshot import Observation
from maintenance.observation import (
    OFF,
    ON,
    OUTSIDE,
    PAUSED,
    ObservedMaintenance,
    RunResult,
    UpdateResult,
    run_result,
)
from runtimes.bodies import automatic
from servers.models import Server

from .schedules import ScheduleRow, schedule_work

SERVER = Server(pk=7, name="Web", ssh_alias="web.example.com")
WEEKLY = "Every Sunday at 03:30 (Europe/Berlin)"
INSTALLED = ObservedMaintenance(
    "runtimes",
    ON,
    frequency="weekly",
    weekday="Sun",
    at="03:30",
    timezone="Europe/Berlin",
    next_us=1798943400000000,
)


class ScheduleRowTests(SimpleTestCase):
    def row(self, schedule: ObservedMaintenance) -> ScheduleRow:
        collected = replace(
            COLLECTED, maintenance=Observation(ObservationOutcome.OBSERVED, (), "", (schedule,))
        )
        rows, warnings = schedule_work(collected, SERVER)
        self.assertEqual(warnings, ())
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_a_schedule_shows_its_next_run_and_last_result(self) -> None:
        row = self.row(replace(INSTALLED, last=RunResult(1798900000000000, "succeeded")))
        self.assertEqual(row.title, "Automatic runtime and tool updates")
        self.assertEqual(row.state, f"{WEEKLY}. Last run: Everything was already up to date.")
        self.assertEqual(row.next_run_at, datetime(2027, 1, 3, 2, 30, tzinfo=UTC))
        self.assertFalse(row.needs_attention)
        self.assertEqual(row.link_url, "/servers/7/settings/#schedule-runtimes")

    def test_a_skipped_run_needs_attention_and_says_why(self) -> None:
        waiting = (UpdateResult("php84", "8.4.28", "8.4.29", "refused", "maintenance_site_work"),)
        for reason, updates, sentence in (
            (
                "maintenance_wait",
                (),
                "Updates that run first were still running when the longest wait ended.",
            ),
            ("maintenance_lock", (), "Another change was running on the server."),
            (
                "maintenance_site_work",
                waiting,
                "A site backup, copy, check or cleanup was running.",
            ),
        ):
            with self.subTest(reason=reason):
                row = self.row(
                    replace(INSTALLED, last=RunResult(5, "refused", reason, (), updates))
                )
                self.assertTrue(row.needs_attention)
                self.assertEqual(
                    row.attention_sentence,
                    f"Last run: {sentence} Nothing changed, and the next run tries again.",
                )
                self.assertIsNotNone(row.next_run_at)

    def test_a_skipped_run_is_not_hidden_by_an_update_refused_earlier(self) -> None:
        refused = automatic.Update("php84", "php", "/old", "/new", "", "8.4.28", "8.4.29")
        refused.stop("refused", "automatic_signature")
        waiting = automatic.Update("caddy", "tool", "/old", "/new", "", "2.11.7", "2.11.9")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            automatic.finish([refused, waiting], "maintenance_lock")
        line = output.getvalue().strip().removeprefix("barectl-result ")
        last = run_result({"at_us": 5, "result": line, "this_boot": True})
        self.assertEqual(
            self.row(replace(INSTALLED, last=last)).attention_sentence,
            "Last run: Another change was running on the server. Nothing changed, and the next "
            "run tries again.",
        )

    def test_each_state_reads_as_settings_reads_it(self) -> None:
        for schedule, state, attention in (
            (ObservedMaintenance("runtimes"), "Off", ""),
            (ObservedMaintenance("runtimes", OFF, last=RunResult(5, "refused", "x")), "Off", ""),
            (INSTALLED, WEEKLY, ""),
            (replace(INSTALLED, state=PAUSED, next_us=0), WEEKLY, "Paused"),
            (replace(INSTALLED, state=PAUSED, running=True), "A run is in progress", ""),
            # The newest run in the journal is the one still going, so it has no result yet.
            (replace(INSTALLED, running=True, last=RunResult(5)), "A run is in progress", ""),
            (
                replace(INSTALLED, state=PAUSED, next_us=0, running=True, last=RunResult(5)),
                "A run is in progress",
                "",
            ),
            (ObservedMaintenance("runtimes", OUTSIDE, "Edited."), "Edited.", "Edited."),
            (
                replace(INSTALLED, last=RunResult(5)),
                f"{WEEKLY}. Last run: The run stopped before it finished. Check the server again.",
                "Last run: The run stopped before it finished. Check the server again.",
            ),
        ):
            with self.subTest(state=state, attention=attention):
                row = self.row(schedule)
                self.assertEqual((row.state, row.attention_sentence), (state, attention))
                self.assertFalse(row.next_run_unknown)
                if schedule.running:
                    self.assertEqual(row.facts, ())

    def test_a_problem_needs_attention_unless_the_schedule_is_paused_or_running(self) -> None:
        problem = "The server does not look for new updates."
        troubled = replace(INSTALLED, problem=problem, last=RunResult(5, "succeeded"))
        row = self.row(troubled)
        self.assertTrue(row.needs_attention)
        self.assertEqual(row.summary, problem)
        self.assertIsNotNone(row.next_run_at)
        paused = self.row(replace(troubled, state=PAUSED, next_us=0))
        self.assertEqual(paused.summary, "Paused. Last run: Everything was already up to date.")
        self.assertEqual(self.row(replace(troubled, running=True)).summary, "A run is in progress")
        self.assertFalse(self.row(replace(troubled, state=OFF)).needs_attention)

    def test_each_updated_version_is_a_detail(self) -> None:
        updates = (UpdateResult("php84", "8.4.28", "8.4.29", "succeeded", ""),)
        row = self.row(replace(INSTALLED, last=RunResult(5, "succeeded", "", (), updates)))
        self.assertIn(("PHP 8.4", "Updated from 8.4.28 to 8.4.29."), row.detail_lines)

    def test_an_unreadable_schedule_is_a_warning_and_not_a_row(self) -> None:
        unread: Observation[tuple[ObservedMaintenance, ...]] = Observation(
            ObservationOutcome.INACCESSIBLE, (), "Not read.", ()
        )
        self.assertEqual(
            schedule_work(replace(COLLECTED, maintenance=unread), SERVER), ((), ("Not read.",))
        )
        self.assertEqual(schedule_work(COLLECTED, SERVER), ((), ()))
