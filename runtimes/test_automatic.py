"""The reviewed schedule for automatic PHP and Node.js updates and its page (#623)."""

from dataclasses import replace
from typing import override
from unittest import mock

from django.utils import timezone

from bootstrap.standing import HostJudgment, Standing
from discovery.fakes import COLLECTED, record_attempt
from discovery.models import DiscoveryAttempt, ObservationOutcome
from discovery.snapshot import Observation, save_snapshot
from maintenance.change import ScheduleEvidence
from maintenance.observation import OFF, ON, OUTSIDE, PAUSED, ObservedMaintenance, RunResult
from maintenance.observation import UpdateResult as Line
from operations.consent import Scope
from operations.engine import BodyContext, ReviewDraft
from operations.inputs import InputShape, decode_inputs
from operations.models import ChangePreparation
from operations.native import MAX_BODY
from runtimes import automatic
from runtimes.automatic import SCHEDULE, SLUG
from servers.models import Server
from servers.testing import ControllerConfigTestCase

OBSERVED = {
    "service": "a" * 64,
    "timer": "b" * 64,
    "script": automatic.PROGRAM.sha256,
    "payload": "c" * 64,
    "timer_state": "enabled",
}
WANTED: dict[str, object] = {
    "version": 1,
    "state": "on",
    "frequency": "weekly",
    "weekday": "Sun",
    "at": "03:30",
    "timezone": "Europe/Berlin",
}
INSTALLED = ObservedMaintenance(
    "runtimes",
    ON,
    frequency="weekly",
    weekday="Sun",
    at="03:30",
    timezone="Europe/Berlin",
    next_us=1798943400000000,
    script_sha256=automatic.PROGRAM.sha256,
    run=automatic.run_document(),
    observed=OBSERVED,
)
INSTALLED_SITES: dict[str, tuple[str, ...]] = {
    "php84": ("blog", "shop"),
    "php85": (),
    "nodejs_22": ("shop",),
}
NOTHING = ObservedMaintenance("runtimes", observed=dict.fromkeys(OBSERVED, "absent"))


class ScheduleReviewTests(ControllerConfigTestCase):
    def review(
        self,
        schedule: ObservedMaintenance | None,
        wanted: dict[str, object] = WANTED,
        **changes: object,
    ) -> ReviewDraft:
        evidence = ScheduleEvidence(
            Standing.TARGET_STACK,
            schedule,
            automatic.plan(INSTALLED_SITES),
            ("blog", "shop"),
            ObservationOutcome.OBSERVED,
            "boot",
            5,
            True,
        )
        return SCHEDULE.review(
            replace(evidence, **changes),  # type: ignore[arg-type]
            decode_inputs(wanted, (), InputShape.MAINTENANCE_SCHEDULE),
        )

    def test_turning_it_on_is_shared_and_names_every_version_and_site(self) -> None:
        draft = self.review(NOTHING)
        self.assertEqual(draft.refusals, ())
        self.assertEqual(draft.effects[0].scope, Scope.SHARED)
        self.assertEqual(draft.effects[0].sites, ("blog", "shop"))
        for label in ("PHP 8.4", "PHP 8.5", "Node.js 22"):
            self.assertIn(label, draft.effects[0].text)
        body = SCHEDULE.body(draft.document, BodyContext("", "", 0))
        self.assertLessEqual(len(body.source), MAX_BODY)
        decoded = SCHEDULE.decode(draft.document)
        self.assertEqual(decoded["run"], automatic.run_document())
        self.assertEqual(decoded["observed"], NOTHING.observed)

    def test_the_same_schedule_changes_nothing_and_a_paused_one_resumes(self) -> None:
        self.assertEqual(self.review(INSTALLED).effects, ())
        self.assertTrue(self.review(replace(INSTALLED, state=PAUSED)).effects)
        off: dict[str, object] = {"version": 1, "state": "off"}
        self.assertEqual(self.review(NOTHING, off).effects, ())
        self.assertTrue(self.review(INSTALLED, off).effects)

    def test_a_schedule_from_another_barectl_release_needs_a_review(self) -> None:
        self.assertFalse(SCHEDULE.needs_review(INSTALLED))
        for changes in ({"script_sha256": "d" * 64}, {"run": {"channel": "nixos-26.05"}}):
            other = replace(INSTALLED, **changes)
            with self.subTest(changes=changes):
                self.assertTrue(SCHEDULE.needs_review(other))
                self.assertTrue(self.review(other).effects)

    def test_what_cannot_be_read_or_supported_is_refused(self) -> None:
        cases: tuple[tuple[str, ObservedMaintenance | None, dict[str, object]], ...] = (
            ("unread", None, {}),
            ("edited", replace(NOTHING, state=OUTSIDE), {}),
            ("zone", NOTHING, {"calendar_known": False}),
            ("nothing installed", NOTHING, {"plan": automatic.plan({})}),
            ("standing", NOTHING, {"standing": Standing.NOT_MANAGEABLE}),
            ("sites", NOTHING, {"sites_outcome": ObservationOutcome.INACCESSIBLE}),
        )
        for name, schedule, changes in cases:
            with self.subTest(name):
                draft = self.review(schedule, WANTED, **changes)
                self.assertTrue(draft.refusals)
                self.assertEqual(draft.effects, ())

    def test_the_only_php_version_is_named_as_waiting(self) -> None:
        draft = self.review(NOTHING, plan=automatic.plan({"php84": ("shop",)}))
        self.assertIn("another PHP version", str(draft.document["details"]))
        self.assertEqual(automatic.php_note({"php84": ()}), "")
        self.assertEqual(automatic.php_note({"php84": ("shop",), "php85": ()}), "")

    def test_a_changed_document_never_reaches_the_server(self) -> None:
        document = self.review(NOTHING).document
        cases: tuple[dict[str, object], ...] = (
            {"state": "paused"},
            {"timezone": "Mars/Base"},
            {"at": "25:00"},
            {"body_sha256": "0" * 64},
            {"observed": {}},
            {"observed": {**NOTHING.observed, "timer": "x"}},
            {"group": "caddy"},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                SCHEDULE.body({**document, **changes}, BodyContext("", "", 0))

    def test_only_the_closed_form_is_an_input(self) -> None:
        for value in (
            {**WANTED, "extra": 1},
            {**WANTED, "state": "off"},
            {**WANTED, "weekday": ""},
            {**WANTED, "timezone": "UTC\n"},
            {"version": 1, "state": "on"},
            {"version": 1, "state": "on", "selected": []},
            {**WANTED, "at": ""},
            {"version": 1},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                decode_inputs(value, (), InputShape.MAINTENANCE_SCHEDULE)
        for wanted in (WANTED, {"version": 1, "state": "off"}):
            decoded = decode_inputs(wanted, (), InputShape.MAINTENANCE_SCHEDULE)
            self.assertEqual(decoded.document(), wanted)

    def test_a_group_with_options_takes_a_sorted_part_of_its_own(self) -> None:
        choices = ("other", "security")
        for selected in (["security"], ["other", "security"]):
            wanted = {**WANTED, "selected": selected}
            decoded = decode_inputs(wanted, choices, InputShape.MAINTENANCE_SCHEDULE)
            self.assertEqual(decoded.selected, tuple(selected))
            self.assertEqual(decoded.document(), wanted)
        decoded = decode_inputs(WANTED, choices, InputShape.MAINTENANCE_SCHEDULE)
        self.assertEqual(decoded.selected, ())
        for chosen in (
            [],
            ["security", "other"],
            ["other", "other"],
            ["caddy"],
            [1],
            "other",
            None,
        ):
            with self.subTest(selected=chosen), self.assertRaises(ValueError):
                decode_inputs(
                    {**WANTED, "selected": chosen}, choices, InputShape.MAINTENANCE_SCHEDULE
                )
        with self.assertRaises(ValueError):
            decode_inputs({**WANTED, "selected": ["security"]}, (), InputShape.MAINTENANCE_SCHEDULE)


class AutomaticUpdatesPageTests(ControllerConfigTestCase):
    @override
    def setUp(self) -> None:
        super().setUp()
        self.grant("view_server", "view_changes", "change_site", "change_shared")
        self.client.force_login(self.user)
        self.server = Server.objects.create(name="Web", ssh_alias="web.example.com")

    def observe(
        self,
        row: ObservedMaintenance | None,
        outcome: ObservationOutcome = ObservationOutcome.INACCESSIBLE,
    ) -> None:
        collected = replace(
            COLLECTED,
            components=(),
            standing=HostJudgment(Standing.TARGET_STACK, (), (), ()),
            maintenance=Observation(
                ObservationOutcome.OBSERVED if row else outcome,
                (),
                "" if row else "The automatic update schedule could not be read.",
                (row,) if row else (),
            ),
        )
        attempt = record_attempt(self.server, DiscoveryAttempt.Status.SUCCEEDED)
        save_snapshot(attempt, collected, timezone.now())

    def page(self) -> str:
        with mock.patch("discovery.ssh.connect", side_effect=AssertionError("View used SSH")):
            response = self.client.get(f"/servers/{self.server.pk}/settings/")
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        start = text.index('id="schedule-runtimes"')
        return " ".join(text[start : text.index("</section>", start)].split())

    def prepare(self, **data: str) -> list[dict[str, object]]:
        self.client.post(f"/servers/{self.server.pk}/settings/schedules/runtimes/prepare/", data)
        return [row.inputs for row in ChangePreparation.objects.filter(kind_slug=SLUG)]

    def test_a_fresh_dashboard_shows_what_the_server_holds(self) -> None:
        last = RunResult(
            1798900000000000,
            "partial",
            "automatic_signature",
            ("shop",),
            (
                Line("nodejs_22", "22.23.0", "22.24.0", "succeeded", ""),
                Line("php84", "8.4.28", "8.4.29", "refused", "automatic_signature"),
            ),
        )
        self.observe(replace(INSTALLED, last=last))
        page = self.page()
        self.assertIn("Every Sunday at 03:30 (Europe/Berlin)", page)
        self.assertIn("2027-01-03 03:30 Europe/Berlin", page)
        self.assertIn("2027-01-03 02:30 UTC", page)
        self.assertIn("Node.js 22: Updated from 22.23.0 to 22.24.0.", page)
        self.assertIn("no valid signature", page)
        self.assertIn("Turn off automatic updates", page)
        self.assertNotIn("Another Barectl version", page)

    def test_each_state_offers_its_own_step(self) -> None:
        for row, shown, absent in (
            (NOTHING, "Turn on automatic updates", "Turn off"),
            (replace(INSTALLED, state=PAUSED, next_us=0), "Resume automatic updates", "Next run"),
            (replace(INSTALLED, script_sha256="d" * 64), "Another Barectl version", "Resume"),
            (replace(NOTHING, state=OUTSIDE, problem="Edited."), "Edited.", "<form"),
            (None, "could not be read", "<form"),
            (replace(INSTALLED, last=RunResult(5)), "stopped before it finished", "Resume"),
            (
                replace(INSTALLED, state=PAUSED, next_us=0, last=RunResult(5)),
                "PHP version before you resume",
                "stopped before it finished",
            ),
            (replace(INSTALLED, state=PAUSED, running=True), "A run is in progress", "paused"),
        ):
            with self.subTest(shown=shown):
                self.observe(row)
                page = self.page()
                self.assertIn(shown, page)
                self.assertNotIn(absent, page)

    def test_a_server_that_is_not_set_up_gets_a_plain_sentence(self) -> None:
        self.observe(None, ObservationOutcome.ABSENT)
        page = self.page()
        self.assertIn("when it checks a server that is set up", page)
        self.assertNotIn("could not be read", page)

    def test_the_form_prepares_one_review(self) -> None:
        self.observe(NOTHING)
        self.assertEqual(self.prepare(day="Mon", at="nope", timezone="UTC"), [])
        self.assertEqual(self.prepare(day="Mon", at="04:00", timezone="Mars/Base"), [])
        self.assertEqual(
            self.prepare(day="Mon", at="04:00", timezone="Asia/Kathmandu"),
            [
                {
                    "version": 1,
                    "state": "on",
                    "frequency": "weekly",
                    "weekday": "Mon",
                    "at": "04:00",
                    "timezone": "Asia/Kathmandu",
                }
            ],
        )

    def test_turning_off_needs_no_schedule_fields(self) -> None:
        self.observe(INSTALLED)
        self.assertEqual(self.prepare(state=OFF), [{"version": 1, "state": "off"}])

    def test_an_account_without_shared_changes_cannot_change_it(self) -> None:
        self.observe(INSTALLED)
        self.user.user_permissions.filter(codename="change_shared").delete()
        self.assertNotIn("<form", self.page())
        self.assertEqual(self.prepare(state=OFF), [])
        self.user.user_permissions.clear()
        self.grant("view_server", "view_changes")
        self.assertNotIn("<form", self.page())
        response = self.client.post(
            f"/servers/{self.server.pk}/settings/schedules/runtimes/prepare/", {"state": OFF}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ChangePreparation.objects.filter(kind_slug=SLUG).count(), 0)
