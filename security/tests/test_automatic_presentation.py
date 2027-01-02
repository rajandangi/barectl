"""Ubuntu's own update schedule in Server Settings, Jobs and Security (#642)."""

import html
import re
from dataclasses import replace
from typing import Final, override

from django.utils import timezone
from django.utils.html import escape

from bootstrap.standing import HostJudgment, Standing
from discovery.fakes import COLLECTED, record_attempt
from discovery.models import DiscoveryAttempt, ObservationOutcome
from discovery.snapshot import Observation, current_snapshot, save_snapshot
from jobs.schedules import schedule_work
from maintenance.observation import (
    OFF,
    ON,
    PAUSED,
    ObservedMaintenance,
    RunResult,
    UpdateResult,
)
from operations.models import ChangePreparation
from security.observation import AutoUpdatesState, SecurityState
from security.presentation import NO_SERVER_RESTART
from security.testing import blocked, check, ok_state
from security.update_schedule import (
    ALLOWED_ORIGINS,
    CUSTOM_FREQUENCY,
    CUSTOM_TIMER,
    EDITED,
    GROUP,
    LISTS_OFF,
    LISTS_STOPPED,
    NOT_INSTALLED,
    TIMER_FILE,
    UNFINISHED,
    UPDATES_FILE,
)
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
            "Installed: libc6, openssl",
            "Other updates include security fixes that Ubuntu also publishes there.",
            NO_SERVER_RESTART,
        ):
            self.assertIn(shown, page)
        jobs = self.page("jobs")
        self.assertIn("<strong>Automatic Ubuntu updates</strong>", jobs)
        self.assertIn("Last run: Updates were installed.", jobs)
        security = self.page("security")
        self.assertIn("Installs other updates. Every Sunday at 04:30 (Asia/Kathmandu).", security)
        self.assertIn("Some security fixes wait", security)
        self.assertIn(NO_SERVER_RESTART, security)

    def test_the_stored_schedule_reads_back_what_was_observed(self) -> None:
        kept = (
            UpdateResult("apt", "", "", "", "held"),
            UpdateResult("nginx", "", "", "", "config"),
        )
        updates = (*TIMED_PACKAGES, *kept)
        run = RunResult(5, "partial", "updates_failed", (), updates, this_boot=True)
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

    def test_each_result_says_what_the_run_did(self) -> None:
        for outcome, reason, sentence, attention in (
            ("succeeded", "updates_none", "Ubuntu found nothing it could install from the", False),
            ("succeeded", "updates_already", "already done", False),
            ("partial", "updates_config", "ask about a changed configuration file", True),
            ("partial", "updates_failed", "Ubuntu could not install every update.", True),
            ("failed", "updates_broken", "stopped before it finished", True),
            ("refused", "updates_not_run", "did not look for updates", True),
        ):
            with self.subTest(reason):
                self.observe(replace(TIMED, last=RunResult(5, outcome, reason)))
                self.assertIn(sentence, html.unescape(self.page("jobs")))
                self.assertEqual(self.needs_attention(), attention)

    def needs_attention(self) -> bool:
        snapshot = current_snapshot(self.server)
        if snapshot is None:
            self.fail("No snapshot was stored.")
        rows, _warnings = schedule_work(snapshot.collected, self.server)
        return next(row for row in rows if row.key == "server:ubuntu").needs_attention

    def test_updates_left_waiting_are_named(self) -> None:
        updates = (
            *TIMED_PACKAGES,
            UpdateResult("apt", "", "", "", "held"),
            UpdateResult("nginx", "", "", "", "config"),
        )
        self.observe(
            replace(TIMED, last=RunResult(5, "partial", "updates_config", updates=updates))
        )
        page = self.page()
        self.assertIn("Installed: libc6, openssl", page)
        self.assertIn("Kept back: apt", page)
        self.assertIn("Waiting for your answer: nginx", page)

    def test_stopped_updates_need_attention_and_one_action_saves_them_again(self) -> None:
        self.grant("change_shared")
        url = f"/servers/{self.server.pk}/security/automatic-updates/prepare/"
        saved = {
            "version": 1,
            "state": "on",
            "frequency": "weekly",
            "weekday": "Sun",
            "at": "04:30",
            "timezone": "Asia/Kathmandu",
            "selected": ["security"],
        }
        timed = replace(TIMED, selected=("security",))
        for schedule, sentence, action in (
            (replace(timed, state=PAUSED, next_us=0), "timer is stopped", "Resume"),
            (replace(timed, problem=UNFINISHED), "did not finish", "Repair"),
            (replace(timed, problem=LISTS_OFF), "no longer looks for new ones", "Repair"),
            (replace(timed, problem=LISTS_STOPPED), "look for new updates is stopped", "Repair"),
        ):
            with self.subTest(sentence):
                self.observe(schedule)
                page = self.page("security")
                start = page.index("Automatic security updates")
                check = page[start : page.index("</section>", start)]
                self.assertIn(sentence, check)
                self.assertNotIn("installs security updates by itself, without", check)
                self.assertRegex(check, rf'value="repair">.*type="submit">{action}</button>')
                self.assertTrue(self.needs_attention())
        self.client.post(url, {"state": "repair"})
        self.assertEqual(ChangePreparation.objects.get().inputs, saved)

    def test_repair_asks_for_nothing_when_updates_are_off(self) -> None:
        self.grant("change_shared")
        self.observe(replace(TIMED, state=OFF))
        self.client.post(
            f"/servers/{self.server.pk}/security/automatic-updates/prepare/", {"state": "repair"}
        )
        self.assertEqual(ChangePreparation.objects.count(), 0)

    def test_someone_elses_settings_are_reported_with_what_to_do_next(self) -> None:
        self.grant("change_site", "change_shared")
        prepare = f"/servers/{self.server.pk}/settings/schedules/ubuntu/prepare/"
        for reason, step, off in (
            (CUSTOM_TIMER, "Undo this on the server, then check the server again.", True),
            (EDITED, f"sudo rm -f {UPDATES_FILE} {TIMER_FILE}. Check the server again", False),
            (CUSTOM_FREQUENCY, "remove the added APT::Periodic::Unattended-Upgrade", False),
        ):
            with self.subTest(reason):
                ChangePreparation.objects.all().delete()
                self.observe(outside=(reason,))
                security = self.client.get(f"/servers/{self.server.pk}/security/")
                for page in (self.page(), " ".join(security.content.decode().split())):
                    self.assertIn(escape(reason), page)
                    self.assertIn(step, page)
                    self.assertNotIn("Change it in Server Settings.", page)
                    self.assertEqual('name="state" value="off"' in page, off)
                self.assertNotIn('name="day"', self.page())
                self.client.post(prepare, {"security": "on", "day": "own"})
                self.assertEqual(ChangePreparation.objects.count(), 0)
                self.client.post(prepare, {"state": "off"})
                self.assertEqual(ChangePreparation.objects.count(), int(off))

    def test_a_removed_package_leaves_files_that_can_be_turned_off(self) -> None:
        self.grant("change_site", "change_shared")
        self.observe(replace(TIMED, state=PAUSED, problem=NOT_INSTALLED))
        page = self.page()
        self.assertIn(escape(NOT_INSTALLED), page)
        self.assertIn('name="state" value="off"', page)

    def test_an_unfinished_change_says_how_to_put_it_right(self) -> None:
        self.observe(replace(TIMED, problem=UNFINISHED))
        self.assertIn(
            f"{UNFINISHED.replace("'", '&#x27;')} Save the schedule again to put it right.",
            self.page(),
        )

    def test_an_unread_check_is_not_shown_as_off(self) -> None:
        state = replace(ok_state(), auto_updates=blocked())
        self.store(state)
        page = self.page()
        self.assertIn("Barectl needs root", page)
        self.assertIn("Check the server again.", page)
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
