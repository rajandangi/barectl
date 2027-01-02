"""Ubuntu's own update schedule in Server Settings, Jobs and Security (#642)."""

import re
from dataclasses import replace
from typing import Final, override

from django.utils import timezone

from bootstrap.standing import HostJudgment, Standing
from discovery.fakes import COLLECTED, record_attempt
from discovery.models import DiscoveryAttempt, ObservationOutcome
from discovery.snapshot import Observation, current_snapshot, save_snapshot
from maintenance.observation import ON, ObservedMaintenance, RunResult, UpdateResult
from operations.models import ChangePreparation
from security.observation import AutoUpdatesState, SecurityState
from security.testing import blocked, check, ok_state
from security.update_schedule import ALLOWED_ORIGINS, CUSTOM_TIMER, GROUP, UNFINISHED
from servers.models import Server
from servers.testing import ControllerConfigTestCase

TIMED_PACKAGES: Final = (
    UpdateResult("libc6", "", "", "", ""),
    UpdateResult("openssl", "", "", "", ""),
)
TIMED: Final = ObservedMaintenance(
    GROUP,
    ON,
    frequency="weekly",
    weekday="Sun",
    at="04:30",
    timezone="Asia/Kathmandu",
    next_us=1798930800000000,
    selected=("other",),
    last=RunResult(
        1798326000000000,
        "succeeded",
        updates=TIMED_PACKAGES,
    ),
)


class UbuntuScheduleTests(ControllerConfigTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.grant("view_server", "view_changes", "change_site")
        self.client.force_login(self.user)
        self.server = Server.objects.create(name="Web", ssh_alias="web.example.com")

    def observe(self, schedule: ObservedMaintenance = TIMED, outside: tuple[str, ...] = ()) -> None:
        state = ok_state()
        ubuntu = state.auto_updates.value
        assert isinstance(ubuntu, AutoUpdatesState)  # noqa: S101 - a fixture's own type
        origins = ALLOWED_ORIGINS[schedule.selected]
        updates = replace(ubuntu, schedule=schedule, allowed_origins=origins, outside=outside)
        self.store(replace(state, auto_updates=check(updates)))

    def store(self, state: SecurityState) -> None:
        collected = replace(
            COLLECTED,
            components=(),
            standing=HostJudgment(Standing.TARGET_STACK, (), (), ()),
            security=Observation(ObservationOutcome.OBSERVED, (), "", state),
        )
        attempt = record_attempt(self.server, DiscoveryAttempt.Status.SUCCEEDED)
        save_snapshot(attempt, collected, timezone.now())

    def page(self, name: str = "settings") -> str:
        response = self.client.get(f"/servers/{self.server.pk}/{name}/")
        self.assertEqual(response.status_code, 200)
        text = " ".join(response.content.decode().split())
        if name != "settings":
            return text
        section = text[text.index('id="schedule-ubuntu"') :]
        return section[: section.index("</section>")]

    def test_a_stored_snapshot_shows_the_choice_the_next_run_and_the_last_result(self) -> None:
        self.observe()
        page = self.page()
        for shown in (
            "Every Sunday at 04:30 (Asia/Kathmandu)",
            "<dd> Other updates </dd>",
            "2027-01-03 04:45 Asia/Kathmandu",
            "Updates were installed.",
            "Packages: libc6, openssl",
            "Other updates include security fixes that Ubuntu also publishes there.",
        ):
            self.assertIn(shown, page)
        jobs = self.page("jobs")
        self.assertIn("<strong>Automatic Ubuntu updates</strong>", jobs)
        self.assertIn("Last run: Updates were installed.", jobs)
        security = self.page("security")
        self.assertIn("Installs other updates. Every Sunday at 04:30 (Asia/Kathmandu).", security)
        self.assertIn("Some security fixes wait", security)

    def test_the_stored_schedule_reads_back_what_was_observed(self) -> None:
        run = RunResult(5, "partial", "updates_failed", (), TIMED_PACKAGES, this_boot=True)
        for schedule in (
            TIMED,
            replace(TIMED, problem=UNFINISHED, running=True, last=run),
            replace(TIMED, last=None),
        ):
            with self.subTest(last=schedule.last):
                self.observe(schedule, outside=("One.", "Two."))
                snapshot = current_snapshot(self.server)
                state = snapshot and snapshot.collected.security.value
                if not state or not state.auto_updates.value:
                    self.fail("The snapshot keeps no automatic updates.")
                self.assertEqual(state.auto_updates.value.schedule, schedule)
                self.assertEqual(state.auto_updates.value.outside, ("One.", "Two."))

    def test_a_failed_run_needs_attention_in_jobs(self) -> None:
        self.observe(replace(TIMED, last=RunResult(5, "partial", "updates_failed")))
        self.assertIn("Last run: Ubuntu could not install every update.", self.page("jobs"))

    def test_someone_elses_settings_are_reported_and_not_offered(self) -> None:
        self.grant("change_shared")
        self.observe(outside=(CUSTOM_TIMER,))
        page = self.page()
        self.assertIn(CUSTOM_TIMER.replace("'", "&#x27;"), page)
        self.assertNotIn("<form", page)

    def test_an_unfinished_change_says_how_to_put_it_right(self) -> None:
        self.observe(replace(TIMED, problem=UNFINISHED))
        self.assertIn(UNFINISHED, self.page())

    def test_an_unread_check_is_not_shown_as_off(self) -> None:
        state = replace(ok_state(), auto_updates=blocked())
        self.store(state)
        page = self.page()
        self.assertIn("Barectl needs root", page)
        self.assertNotIn("<dt>Schedule</dt>", page)

    def test_only_a_shared_operator_can_change_it(self) -> None:
        self.observe()
        url = f"/servers/{self.server.pk}/settings/schedules/ubuntu/prepare/"
        site_operator = list(self.user.user_permissions.all())
        viewer = [row for row in site_operator if row.codename != "change_site"]
        for role, permissions in (("site operator", site_operator), ("viewer", viewer)):
            with self.subTest(role):
                self.user.user_permissions.set(permissions)
                self.assertNotIn("<form", self.page())
                self.client.post(url, {"state": "off"})
                self.assertEqual(ChangePreparation.objects.count(), 0)
        self.grant("change_site", "change_shared")
        boxes = re.findall(r'type="checkbox" name="(\w+)"([^>]*)>', self.page())
        self.assertEqual(
            [(name, "checked" in rest) for name, rest in boxes],
            [("security", False), ("other", True)],
        )
        self.client.post(url, {"security": "on", "day": "own"})
        prepared = ChangePreparation.objects.get()
        self.assertEqual(prepared.kind_slug, "set_automatic_security_updates")
        self.assertEqual(prepared.inputs, {"version": 1, "state": "on", "selected": ["security"]})
