"""A registered schedule gets its Settings section, form and Jobs row (#640)."""

import re
from dataclasses import replace
from typing import Final, override
from unittest import mock

from django.utils import timezone

from bootstrap.standing import FOUNDATION_STAGES, PACKAGES_ACTIVE, HostJudgment, Standing
from discovery.fakes import COLLECTED, record_attempt
from discovery.models import DiscoveryAttempt, ObservationOutcome
from discovery.snapshot import Observation, save_snapshot
from maintenance import panel
from maintenance.observation import OFF, ON, PAUSED, ObservedMaintenance, RunResult
from maintenance.panel import Note, Reading, Schedule
from operations import change_requirements, engine, reasons
from operations.inputs import InputShape
from operations.models import ChangePreparation
from runtimes.automatic import SET_AUTOMATIC_UPDATES
from servers.models import Server
from servers.testing import ControllerConfigTestCase

SLUG: Final = "set_ubuntu_schedule"
TARGET: Final = HostJudgment(Standing.TARGET_STACK, (), (), ())
CHOICES: Final = ("other", "security")
OBSERVED: Final = ObservedMaintenance(
    "ubuntu",
    ON,
    frequency="daily",
    at="02:00",
    timezone="Asia/Kathmandu",
    next_us=1798943400000000,
    selected=("security",),
    last=RunResult(1798900000000000, "succeeded"),
)


class RegisteredScheduleTests(ControllerConfigTestCase):
    """A group with options, whose observation is not one of Barectl's own timers."""

    @override
    def setUp(self) -> None:
        super().setUp()
        for registry in (engine._KINDS, reasons._STARTUP_KINDS, panel._SCHEDULES):
            self.enterContext(mock.patch.dict(registry))
        engine.register_kind(
            replace(
                SET_AUTOMATIC_UPDATES,
                slug=SLUG,
                label="Ubuntu updates",
                input_choices=CHOICES,
                input_shape=InputShape.SERVER_TIMED_SCHEDULE,
            )
        )
        requirements = change_requirements.REQUIREMENTS
        self.enterContext(
            mock.patch.dict(requirements, {SLUG: change_requirements.MAINTENANCE_SCHEDULE})
        )
        self.reading = Reading(OBSERVED)
        self.register()
        self.grant("view_server", "view_changes", "change_site", "change_shared")
        self.client.force_login(self.user)
        self.server = Server.objects.create(name="Web", ssh_alias="web.example.com")
        self.observe()

    def register(self, own_timing: str = "") -> None:
        schedule = Schedule(
            group="ubuntu",
            slug=SLUG,
            title="Automatic Ubuntu updates",
            intro="Ubuntu installs the chosen updates.",
            setting="Ubuntu updates",
            options=(("security", "Security updates"), ("other", "Other updates")),
            observe=lambda collected: self.reading,
            notes=lambda collected: (Note("Read this.", "#there", "There"),),
        )
        panel.register_schedule(replace(schedule, own_timing=own_timing))

    def observe(
        self,
        standing: HostJudgment = TARGET,
        outcome: ObservationOutcome = ObservationOutcome.ABSENT,
    ) -> None:
        collected = replace(
            COLLECTED,
            components=(),
            standing=standing,
            maintenance=Observation(outcome, (), "", ()),
        )
        attempt = record_attempt(self.server, DiscoveryAttempt.Status.SUCCEEDED)
        save_snapshot(attempt, collected, timezone.now())

    def section(self, page: str = "settings") -> str:
        response = self.client.get(f"/servers/{self.server.pk}/{page}/")
        self.assertEqual(response.status_code, 200)
        return " ".join(response.content.decode().split())

    def prepare(self, group: str = "ubuntu", **data: str) -> list[dict[str, object]]:
        self.client.post(f"/servers/{self.server.pk}/settings/schedules/{group}/prepare/", data)
        return [row.inputs for row in ChangePreparation.objects.filter(kind_slug=SLUG)]

    def test_it_appears_before_the_groups_that_run_later(self) -> None:
        page = self.section()
        self.assertLess(
            page.index('id="schedule-ubuntu"'),
            page.index('id="schedule-runtimes"'),
        )
        self.assertLess(
            page.index('id="schedule-runtimes"'),
            page.index('id="schedule-restart"'),
        )
        for shown in (
            "Every day at 02:00 (Asia/Kathmandu)",
            "2027-01-03 08:15 Asia/Kathmandu",
            "2027-01-03 02:30 UTC",
            "The run finished.",
            'Read this. <a href="#there">There</a>',
            "Turn off Ubuntu updates",
            "a weekly schedule waits until the next week",
        ):
            self.assertIn(shown, page)

    def test_the_rendered_options_reach_the_review(self) -> None:
        page = self.section()
        section = page[page.index('id="schedule-ubuntu"') :]
        section = section[: section.index("</section>")]
        boxes = re.findall(r'<input type="checkbox" name="(\w+)"([^>]*)>', section)
        self.assertEqual(
            [(name, "checked" in rest) for name, rest in boxes],
            [("security", True), ("other", False)],
        )
        timing = {"day": "Mon", "at": "04:00", "timezone": "UTC"}
        self.assertEqual(self.prepare(**timing), [])
        self.assertEqual(
            self.prepare(**timing, **{name: "on" for name, _rest in boxes}),
            [
                {
                    "version": 1,
                    "state": ON,
                    "frequency": "weekly",
                    "weekday": "Mon",
                    "at": "04:00",
                    "timezone": "UTC",
                    "selected": ["other", "security"],
                }
            ],
        )

    def test_a_schedule_without_a_time_keeps_the_servers_own(self) -> None:
        self.reading = Reading(replace(OBSERVED, frequency="", at="", timezone=""))
        page = self.section()
        self.assertIn("<dt>Schedule</dt> <dd> On </dd>", page)
        self.assertIn("2027-01-03 02:30 UTC", page)
        self.assertIn('value="03:30"', page)

    def test_only_a_schedule_that_allows_it_can_keep_the_servers_own_time(self) -> None:
        own = {"security": "on", "day": "own", "at": "03:30", "timezone": "UTC"}
        self.assertNotIn('value="own"', self.section())
        self.assertEqual(self.prepare(**own), [])
        self.register(own_timing="At Ubuntu's own time")
        self.reading = Reading(replace(OBSERVED, frequency="", at="", timezone=""))
        page = self.section()
        self.assertIn('<option value="own" selected>At Ubuntu&#x27;s own time</option>', page)
        self.assertIn("<dt>Schedule</dt> <dd> At Ubuntu&#x27;s own time </dd>", page)
        self.assertIn("<dt>Installs</dt> <dd> Security updates </dd>", page)
        self.assertIn(
            "At Ubuntu&#x27;s own time. Last run: The run finished.", self.section("jobs")
        )
        self.assertEqual(
            self.prepare(**own), [{"version": 1, "state": ON, "selected": ["security"]}]
        )

    def test_a_chosen_day_still_needs_a_time(self) -> None:
        self.register(own_timing="At Ubuntu's own time")
        for changes in ({"at": ""}, {"at": "24:00"}, {"timezone": ""}, {"timezone": "Mars/Base"}):
            timing = {"day": "Mon", "at": "04:00", "timezone": "UTC", **changes}
            with self.subTest(changes=changes):
                self.assertEqual(self.prepare(security="on", **timing), [])

    def test_a_run_in_progress_is_not_shown_as_stopped(self) -> None:
        for state in (ON, PAUSED):
            self.reading = Reading(
                replace(OBSERVED, state=state, next_us=0, running=True, last=RunResult(5))
            )
            with self.subTest(state=state):
                page = self.section()
                self.assertIn("A run is in progress.", page)
                self.assertNotIn("stopped before it finished", page)
                row = self.section("jobs")
                self.assertIn("A run is in progress", row)
                self.assertNotIn("stopped before it finished", row)
                self.assertNotIn("Next run unknown", row)

    def test_an_unknown_group_has_no_route(self) -> None:
        response = self.client.post(
            f"/servers/{self.server.pk}/settings/schedules/caddy/prepare/", {"state": OFF}
        )
        self.assertEqual(response.status_code, 404)

    def test_jobs_lists_it_with_its_next_run(self) -> None:
        page = self.section("jobs")
        row = page[page.index("<strong>Automatic Ubuntu updates</strong>") :]
        self.assertIn("Every day at 02:00 (Asia/Kathmandu). Last run: The run finished.", row)
        self.assertIn("Next run <time", row)
        self.assertIn(f'href="/servers/{self.server.pk}/settings/#schedule-ubuntu"', row)

    def test_a_server_that_cannot_change_now_still_shows_its_schedules_and_the_way_out(
        self,
    ) -> None:
        present = tuple((stage, "present") for stage in FOUNDATION_STAGES)
        broken = tuple(
            (stage, "incomplete" if stage in ("Caddy", "Verify") else state)
            for stage, state in present
        )
        paused = replace(OBSERVED, state=PAUSED, next_us=0, last=RunResult(5, "partial", "x"))
        for name, judgment, row, reason in (
            (
                "Ubuntu installs updates",
                HostJudgment(Standing.NOT_MANAGEABLE, (PACKAGES_ACTIVE,), (), present),
                replace(OBSERVED, running=True),
                "Check the server again in a few minutes.",
            ),
            (
                "the web server is down after a failed update",
                HostJudgment(Standing.INCOMPLETE_FOUNDATION, (), (), broken),
                paused,
                "missing or not running: the web server. Choose Set up server",
            ),
        ):
            with self.subTest(name):
                self.reading = Reading(row)
                self.observe(judgment, ObservationOutcome.OBSERVED)
                jobs = self.section("jobs")
                self.assertIn("<strong>Automatic Ubuntu updates</strong>", jobs)
                self.assertIn("Only the server&#x27;s own schedules are shown.", jobs)
                self.assertIn(reason, jobs)
                self.assertEqual("Needs attention" in jobs, row is paused)
                page = self.section()
                section = page[page.index('id="schedule-ubuntu"') :]
                section = section[: section.index("</section>")]
                self.assertIn("Every day at 02:00 (Asia/Kathmandu)", section)
                self.assertIn("This schedule cannot be changed now.", section)
                self.assertIn(reason, section)
                self.assertNotIn("<form", section)
                self.assertEqual(self.prepare(state=OFF), [])

    def test_a_server_that_was_never_set_up_says_to_set_it_up(self) -> None:
        self.observe(HostJudgment(Standing.FRESH, (), (), ()))
        self.assertIn(
            "This schedule cannot be changed now. This server is not set up yet. Choose Set up "
            "server on its Overview page first.",
            self.section(),
        )
        self.assertEqual(self.prepare(state=OFF), [])

    def test_a_server_that_was_never_set_up_has_no_schedules_to_show(self) -> None:
        self.observe(
            HostJudgment(Standing.NOT_MANAGEABLE, ("Other stack.",), (), ()),
            ObservationOutcome.ABSENT,
        )
        self.assertNotIn("Automatic Ubuntu updates", self.section("jobs"))

    def test_a_group_needs_a_place_in_the_run_order(self) -> None:
        with self.assertRaises(ValueError):
            panel.register_schedule(Schedule("caddy", SLUG, "Caddy", "", "caddy"))
