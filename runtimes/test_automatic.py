"""The reviewed schedule for automatic runtime and tool updates and its page (#623, #643)."""

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import cast, override
from unittest import mock

from django.utils import timezone

from backups.observation import ObservedBackup
from bootstrap.standing import HostJudgment, Standing
from discovery.fakes import COLLECTED, record_attempt
from discovery.models import DiscoveryAttempt, ObservationOutcome
from discovery.snapshot import CollectedSnapshot, Observation, save_snapshot
from discovery.ssh import RemoteShell
from jobs.schedules import ScheduleRow, schedule_work
from maintenance.change import ScheduleEvidence
from maintenance.observation import OFF, ON, OUTSIDE, PAUSED, ObservedMaintenance, RunResult
from maintenance.observation import UpdateResult as Line
from operations.consent import Scope
from operations.engine import BodyContext, ReviewDraft
from operations.inputs import InputShape, decode_inputs
from operations.models import ChangePreparation, Result
from operations.native import MAX_BODY
from runtimes import automatic
from runtimes.automatic import SCHEDULE, SLUG
from runtimes.automatic_presentation import support_note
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
    "caddy": ("blog", "shop", "static"),
    "haproxy": ("blog", "shop", "static"),
    "wp-cli": (),
}
NOTHING = ObservedMaintenance("runtimes", observed=dict.fromkeys(OBSERVED, "absent"))


def collected(
    row: ObservedMaintenance | None,
    outcome: ObservationOutcome = ObservationOutcome.INACCESSIBLE,
) -> CollectedSnapshot:
    return replace(
        COLLECTED,
        components=(),
        standing=HostJudgment(
            Standing.TARGET_STACK,
            (),
            (),
            (),
            profiles=(("caddy", "/nix/store/caddy"), ("haproxy", "/nix/store/haproxy")),
        ),
        maintenance=Observation(
            ObservationOutcome.OBSERVED if row else outcome,
            (),
            "" if row else "The automatic update schedule could not be read.",
            (row,) if row else (),
        ),
    )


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
        self.assertEqual(draft.effects[0].sites, ("blog", "shop", "static"))
        for label in ("PHP 8.4", "PHP 8.5", "Node.js 22", "Web server (Caddy)", "WP-CLI"):
            self.assertIn(label, draft.effects[0].text)
        body = SCHEDULE.body(draft.document, BodyContext("", "", 0))
        self.assertLessEqual(len(body.source), MAX_BODY)
        decoded = SCHEDULE.decode(draft.document)
        self.assertEqual(decoded["run"], automatic.run_document())
        self.assertEqual(decoded["observed"], NOTHING.observed)

    def test_the_review_names_the_sites_a_restart_interrupts(self) -> None:
        draft = self.review(NOTHING)
        self.assertIn("sites stop answering for a moment", draft.effects[0].text)
        rows = draft.document["details"]
        if not isinstance(rows, list):
            self.fail("The review has no details.")
        details = {row["label"]: row["value"] for row in rows}
        self.assertEqual(
            details["Web server (Caddy)"],
            "The web server restarts on its new version. Every site stops answering for a "
            "moment: blog, shop, static.",
        )
        self.assertEqual(details["WP-CLI"], "No site stops answering.")

    def test_a_held_site_proxy_is_promised_no_update(self) -> None:
        def reviewed() -> tuple[str, str]:
            plan = automatic.plan(INSTALLED_SITES)
            rows = {row["label"]: row["value"] for row in plan.details}
            return f"{plan.effect_on} {plan.effect_off}", rows["Site proxy (HAProxy)"]

        effect, row = reviewed()
        self.assertNotIn("Site proxy", effect)
        self.assertIn("When Web server (Caddy) is updated, sites stop answering", effect)
        self.assertIn("stays on version 3.3", row)
        self.assertNotIn("restart", row)
        with mock.patch.object(automatic, "held_entries", return_value=frozenset()):
            effect, row = reviewed()
        self.assertIn("Site proxy (HAProxy)", effect)
        self.assertIn("one after another", row)
        self.assertIn("blog, shop, static", row)

    def test_a_run_looks_for_every_tool_with_a_release_line_and_no_other(self) -> None:
        entries = automatic.run_document()["entries"]
        self.assertEqual(
            {
                entry: name
                for entry, name in dict(entries).items()  # type: ignore[call-overload]
                if not entry.startswith(("php", "nodejs"))
            },
            {
                "caddy": "caddy",
                "composer": "php84Packages.composer",
                "haproxy": "haproxy",
                "restic": "restic",
                "wp-cli": "wp-cli",
            },
        )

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

    def test_what_hides_a_version_or_a_site_refuses_turning_it_on_only(self) -> None:
        def reviewed(observed: CollectedSnapshot, wanted: dict[str, object]) -> ReviewDraft:
            shell = cast(RemoteShell, None)
            return self.review(INSTALLED, wanted, plan=SCHEDULE.plan(shell, observed))

        known = collected(NOTHING)
        unread = Observation[tuple[ObservedBackup, ...]](ObservationOutcome.UNSUPPORTED, (), "", ())
        self.assertEqual(reviewed(known, {**WANTED, "at": "05:00"}).refusals, ())
        for name, observed in (
            ("PHP and Node.js versions", replace(known, runtime_warning="Not readable.")),
            ("site backups", replace(known, backups=unread)),
        ):
            with self.subTest(name):
                (refusal,) = reviewed(observed, {**WANTED, "at": "05:00"}).refusals
                self.assertIn(f"The server's {name} could not be read", refusal)
                self.assertIn("Check the server again", refusal)
                off = reviewed(observed, {"version": 1, "state": "off"})
                self.assertEqual(off.refusals, ())
                self.assertTrue(off.effects)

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
        attempt = record_attempt(self.server, DiscoveryAttempt.Status.SUCCEEDED)
        save_snapshot(attempt, collected(row, outcome), timezone.now())

    def page(self) -> str:
        with mock.patch("discovery.ssh.connect", side_effect=AssertionError("View used SSH")):
            response = self.client.get(f"/servers/{self.server.pk}/settings/")
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        start = text.index('id="schedule-runtimes"')
        return " ".join(text[start : text.index("</section>", start)].split())

    def test_the_page_names_the_day_security_fixes_stop_and_warns_in_the_last_month(self) -> None:
        self.observe(INSTALLED)
        for day, shown, warned in (
            (datetime(2027, 5, 31, tzinfo=UTC), "gets security fixes until 30 June 2027", False),
            (datetime(2027, 6, 1, tzinfo=UTC), "gets security fixes until 30 June 2027", True),
            (datetime(2027, 7, 1, tzinfo=UTC), "stopped getting security fixes on 30 June", True),
        ):
            with self.subTest(day=day), mock.patch.object(timezone, "now", return_value=day):
                note = support_note(collected(INSTALLED), day.date())
                if note is None:
                    self.fail("No note.")
                self.assertEqual(note.warning, warned)
                self.assertIn(shown, note.text)
                self.assertIn("Upgrade Barectl", note.text)
        self.assertIn("NixOS 26.11", self.page())
        old = replace(INSTALLED, run={"channel": "nixos-26.05"})
        note = support_note(collected(old), date(2027, 1, 2))
        if note is None:
            self.fail("No note.")
        self.assertIn("stopped getting security fixes on 31 December 2026", note.text)
        self.assertIn("Choose Change schedule", note.text)
        self.assertIn("The server finds no newer versions.", note.text)

    def test_the_support_note_names_the_step_the_page_offers(self) -> None:
        after = date(2027, 7, 1)
        old: dict[str, object] = {"channel": "nixos-26.05"}
        for row, step, searches in (
            (replace(INSTALLED, run=old), "Change schedule", True),
            (replace(INSTALLED, run=old, state=PAUSED), "Resume automatic updates", False),
        ):
            with self.subTest(step=step):
                note = support_note(collected(row), after)
                if note is None:
                    self.fail("No note.")
                self.assertIn(f"Choose {step} to get updates again.", note.text)
                self.assertEqual("finds no newer versions" in note.text, searches)
                self.observe(row)
                self.assertRegex(self.page(), rf">\s*{step}\s*</button>")
        note = support_note(collected(NOTHING), after)
        if note is None:
            self.fail("No note.")
        self.assertIn("Upgrade Barectl", note.text)
        self.assertNotIn("finds no newer versions", note.text)

    def test_a_warning_note_is_an_alert(self) -> None:
        self.observe(INSTALLED)
        for day, alerts in ((date(2027, 1, 2), 0), (date(2027, 6, 30), 1)):
            note = support_note(collected(INSTALLED), day)
            with mock.patch("runtimes.automatic_presentation.support_note", return_value=note):
                self.assertEqual(self.page().count("usa-alert--warning"), alerts)

    def test_a_held_site_proxy_is_explained_and_its_run_reads_as_done(self) -> None:
        last = RunResult(
            5,
            "succeeded",
            "",
            ("blog",),
            (
                Line("caddy", "2.11.7", "2.11.9", "succeeded", "", ("blog",)),
                Line("haproxy", "3.3.17", "3.5.2", "refused", "automatic_line"),
            ),
        )
        self.observe(replace(INSTALLED, last=last))
        page = self.page()
        self.assertIn("Updates were installed.", page)
        self.assertIn(
            "Web server: Updated from 2.11.7 to 2.11.9. Already failing its check before this "
            "update, and still failing: blog.",
            page,
        )
        self.assertIn("Site proxy: 3.3.17 → 3.5.2: The newest official build is from", page)
        self.assertIn("The site proxy stays on version 3.3 for now", page)

    def jobs_row(self, row: ObservedMaintenance) -> ScheduleRow:
        rows, _warnings = schedule_work(collected(row), self.server)
        return next(row for row in rows if row.key == "server:runtimes")

    def test_an_ordinary_day_with_a_held_site_proxy_says_what_it_did(self) -> None:
        held = Line("haproxy", "3.3.17", "3.5.2", "refused", "automatic_line")
        row = replace(INSTALLED, last=RunResult(5, "succeeded", "", (), (held,)))
        self.observe(row)
        sentence = "Site proxy stays on its version. Everything else was already up to date."
        self.assertIn(sentence, self.page())
        work = self.jobs_row(row)
        self.assertIn(f"Last run: {sentence}", work.state)
        self.assertFalse(work.needs_attention)

    def test_a_failed_rollback_is_the_headline_in_jobs_and_settings(self) -> None:
        caddy = Line("caddy", "2.11.7", "2.11.9", "partial", "automatic_rollback_failed")
        last = RunResult(5, "partial", "automatic_rollback_failed", ("blog",), (caddy,))
        row = replace(INSTALLED, state=PAUSED, next_us=0, last=last)
        self.observe(row)
        work = self.jobs_row(row)
        self.assertTrue(work.needs_attention)
        headline = (
            "The update failed and the server could not return completely to the previous "
            "version, so sites may not answer."
        )
        self.assertTrue(
            work.summary.startswith(f"Paused. Last run: {headline}"),
            work.summary,
        )
        self.assertIn("Check now that each site answers", work.summary)
        page = self.page()
        self.assertEqual(page.count(headline), 1)
        self.assertIn("Web server: 2.11.7 → 2.11.9: This update failed.", page)

    def test_every_reason_a_run_can_report_has_its_own_sentence(self) -> None:
        for name, outcome in (
            ("automatic_build_left", Result.PARTIAL),
            ("automatic_web_server", Result.REFUSED),
        ):
            reason = next(row for row in SCHEDULE.reasons if row.name == name)
            self.assertTrue(reason.sentences[outcome])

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
