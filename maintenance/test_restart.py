"""A server restarts on its own schedule only when Ubuntu asked for it (#641)."""

import ast
import collections
import contextlib
import io
import json
import pathlib
import signal
import subprocess
import sys
import tempfile
from dataclasses import replace
from typing import override
from unittest import mock

from django.contrib.auth.models import Group
from django.test import SimpleTestCase
from django.utils import timezone

from bootstrap.standing import HostJudgment, Standing
from discovery.fakes import COLLECTED, record_attempt
from discovery.models import DiscoveryAttempt, ObservationOutcome
from discovery.snapshot import Observation, ObservedCache, save_snapshot
from jobs.schedules import schedule_work
from maintenance import restart as schedule
from maintenance.bodies import restart as body
from maintenance.bodies import run as shared
from maintenance.bodies.run import Refused
from maintenance.change import ScheduleEvidence
from maintenance.observation import ON, ObservedMaintenance, RunResult, run_result
from operations.consent import Scope
from operations.engine import ReviewDraft
from operations.inputs import InputShape, decode_inputs
from operations.models import ChangePreparation
from servers.models import Server
from servers.testing import ControllerConfigTestCase

WANTED: dict[str, object] = {
    "version": 1,
    "state": "on",
    "frequency": "weekly",
    "weekday": "Sun",
    "at": "03:30",
    "timezone": "Europe/Berlin",
}
OBSERVED = dict.fromkeys(("service", "timer", "script", "payload", "timer_state"), "absent")
INSTALLED = ObservedMaintenance(
    "restart",
    ON,
    frequency="weekly",
    weekday="Sun",
    at="03:30",
    timezone="Europe/Berlin",
    next_us=1798943400000000,
    script_sha256=schedule.PROGRAM.sha256,
    observed=OBSERVED,
)
NOT_RESTARTED = (
    "The server was asked to restart but did not. If it still needs a restart, the next run "
    "tries again, or choose Restart server on the Security page."
)


class RestartRunTests(SimpleTestCase):
    """One run, with the native files under a temporary directory and no real restart."""

    @override
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = pathlib.Path(directory.name)
        self.required = root / "reboot-required"
        self.package_lock = root / "lock-frontend"
        self.steps: list[str] = []
        # The signals systemd sends reach whatever handler the run installed last.
        self.handler: object = signal.SIG_DFL
        self.sleep = mock.Mock(side_effect=lambda _seconds: self.shut_down())
        for target, name, value in (
            (body, "REBOOT_REQUIRED", str(self.required)),
            (body, "PACKAGE_LOCK", str(self.package_lock)),
            (body, "hold_server", lambda run: self.steps.append("hold")),
            (shared, "run_payload", lambda path: {"group": "restart", "run": {}}),
            (shared, "current_text", lambda path: "text"),
            (shared, "wait_for_earlier", lambda group: self.steps.append("wait")),
            (shared, "_reported", []),
        ):
            self.enterContext(mock.patch.object(target, name, value))
        self.enterContext(mock.patch("signal.signal", self.install))
        self.enterContext(mock.patch("maintenance.bodies.restart.time.sleep", self.sleep))

    def install(self, signum: int, handler: object) -> None:
        self.assertEqual(signum, signal.SIGTERM)
        self.handler = handler

    def shut_down(self) -> None:
        if callable(self.handler):
            self.handler(signal.SIGTERM, None)

    def results(self, **command: object) -> list[tuple[str, str]]:
        """Every result line of one run, in the order the journal keeps them."""
        output = io.StringIO()

        def run(argv: list[str], **_: object) -> None:
            # What is already printed when the command starts.
            printed = "after result" if "barectl-result" in output.getvalue() else "before result"
            self.steps.append(f"{pathlib.Path(argv[0]).name} {argv[1]} {printed}")
            if failure := command.get(argv[1].lstrip("-")):
                raise subprocess.CalledProcessError(int(str(failure)), argv)

        with (
            mock.patch("maintenance.bodies.restart.subprocess.run", run),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            try:
                body.run_schedule("/payload")
            except SystemExit as ended:
                # systemd reads any other end of a oneshot service as a failed one.
                self.assertEqual(ended.code, 0)
        return [
            (value["class"], value.get("reason", ""))
            for line in output.getvalue().splitlines()
            if line.startswith("barectl-result ")
            for value in [json.loads(line.removeprefix("barectl-result "))]
        ]

    def test_without_a_request_from_ubuntu_nothing_is_held_or_restarted(self) -> None:
        self.assertEqual(self.results(), [("succeeded", "restart_not_needed")])
        self.assertEqual(self.steps, ["wait"])

    def test_a_request_made_while_the_run_waited_restarts_the_server(self) -> None:
        with mock.patch.object(shared, "wait_for_earlier", lambda group: self.required.touch()):
            self.assertEqual(self.results(), [("succeeded", "restart_requested")])
        self.assertEqual(
            self.steps,
            ["hold", "journalctl --sync after result", "systemctl reboot after result"],
        )

    def test_a_request_that_went_away_before_the_locks_restarts_nothing(self) -> None:
        self.required.touch()
        with mock.patch.object(body, "hold_server", lambda run: self.required.unlink()):
            self.assertEqual(self.results(), [("succeeded", "restart_not_needed")])
        self.assertEqual(self.steps, ["wait"])

    def test_a_busy_server_is_left_alone(self) -> None:
        self.required.touch()
        busy = mock.Mock(side_effect=Refused("maintenance_revert"))
        with mock.patch.object(body, "hold_server", busy):
            self.assertEqual(self.results(), [("refused", "maintenance_revert")])
        self.assertEqual(self.steps, ["wait"])

    def test_a_package_transaction_that_holds_apts_own_lock_is_left_alone(self) -> None:
        self.required.touch()
        source = (
            "import fcntl,sys; f=open(sys.argv[1],'w'); fcntl.lockf(f, fcntl.LOCK_EX); "
            "print('held', flush=True); sys.stdin.read()"
        )
        with subprocess.Popen(  # noqa: S603 - this test's own fixed program
            [sys.executable, "-c", source, str(self.package_lock)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as holder:
            if holder.stdout is None:
                self.fail("The holder has no output.")
            self.assertEqual(holder.stdout.readline(), b"held\n")
            self.assertEqual(self.results(), [("refused", "maintenance_packages")])
            holder.kill()
        self.assertEqual(self.steps, ["wait", "hold"])

    def test_packages_stay_held_while_the_shutdown_begins(self) -> None:
        self.required.touch()
        probe = (
            "import fcntl,sys; f=open(sys.argv[1],'w')\n"
            "try: fcntl.lockf(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "except OSError: sys.exit(7)"
        )
        found: list[int] = []
        real = subprocess.run

        def stopped(_seconds: float) -> None:
            argv = [sys.executable, "-c", probe, str(self.package_lock)]
            found.append(real(argv, check=False).returncode)
            self.shut_down()

        self.sleep.side_effect = stopped
        self.results()
        self.assertEqual(found, [7])

    def test_a_restart_that_does_not_happen_is_the_newest_result(self) -> None:
        self.required.touch()
        both = [("succeeded", "restart_requested"), ("partial", "restart_requested")]
        for failure in ({"reboot": 1}, {"sync": 1}):
            with self.subTest(failure=failure):
                self.assertEqual(self.results(**failure), both)
        self.sleep.side_effect = None
        self.assertEqual(self.results(), both)
        self.assertEqual(self.steps.count("systemctl reboot after result"), 2)

    def test_no_name_in_the_program_replaces_another(self) -> None:
        names: collections.Counter[str] = collections.Counter()
        for node in ast.parse(schedule.PROGRAM.source).body:
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                names[node.name] += 1
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names[node.target.id] += 1
            elif isinstance(node, ast.Assign):
                names.update(item.id for item in node.targets if isinstance(item, ast.Name))
        self.assertEqual([name for name, count in names.items() if count > 1], [])


class RestartResultTests(SimpleTestCase):
    def last(self, outcome: str, reason: str, *, this_boot: bool) -> RunResult:
        line = {"class": outcome, "reason": reason, "sites": [], "updates": []}
        found = run_result({"at_us": 5, "result": json.dumps(line), "this_boot": this_boot})
        if found is None:
            self.fail("The run was not read.")
        return found

    def test_jobs_says_whether_the_server_restarted(self) -> None:
        for outcome, reason, this_boot, text, attention in (
            (
                "succeeded",
                "restart_requested",
                False,
                "The server restarted. Barectl did not check its sites at that moment.",
                False,
            ),
            ("succeeded", "restart_requested", True, NOT_RESTARTED, True),
            # The run itself saw that the restart did not happen; a later boot changes nothing.
            ("partial", "restart_requested", False, NOT_RESTARTED, True),
            (
                "succeeded",
                "restart_not_needed",
                True,
                "No restart was needed, so the server kept running.",
                False,
            ),
        ):
            with self.subTest(outcome=outcome, reason=reason, this_boot=this_boot):
                row = replace(INSTALLED, last=self.last(outcome, reason, this_boot=this_boot))
                collected = replace(
                    COLLECTED, maintenance=Observation(ObservationOutcome.OBSERVED, (), "", (row,))
                )
                (shown,), _warnings = schedule_work(collected, Server(pk=7))
                self.assertEqual(shown.title, "Automatic restart")
                self.assertTrue(shown.state.endswith(f"Last run: {text}"), shown.state)
                self.assertEqual(shown.needs_attention, attention)
                self.assertIsNotNone(shown.next_run_at)


class RestartReviewTests(SimpleTestCase):
    def review(self, **wanted: object) -> ReviewDraft:
        site = COLLECTED.sites.value[0]
        collected = replace(
            COLLECTED,
            sites=replace(
                COLLECTED.sites,
                value=tuple(
                    replace(site, identifier=name, file=f"/etc/caddy/sites/{name}.caddy")
                    for name in ("shop", "blog")
                ),
            ),
            cache=Observation(
                ObservationOutcome.OBSERVED,
                (),
                "",
                (ObservedCache("shop", "on"), ObservedCache("blog", "off")),
            ),
        )
        evidence = ScheduleEvidence(
            Standing.TARGET_STACK,
            ObservedMaintenance("restart", observed=OBSERVED),
            schedule.plan(collected),
            ("blog", "shop"),
            ObservationOutcome.OBSERVED,
            "boot",
            5,
            True,
        )
        return schedule.SCHEDULE.review(
            evidence, decode_inputs({**WANTED, **wanted}, (), InputShape.MAINTENANCE_SCHEDULE)
        )

    def test_the_review_names_what_a_restart_interrupts_and_who_checks_it(self) -> None:
        draft = self.review()
        self.assertEqual(draft.refusals, ())
        self.assertEqual(draft.effects[0].scope, Scope.SHARED)
        self.assertEqual(draft.effects[0].sites, ("blog", "shop"))
        details = draft.document["details"]
        if not isinstance(details, list):
            self.fail("The review has no details.")
        shown = {row["label"]: row["value"] for row in details}
        self.assertEqual(shown["Automatic restart"], "Off → Every Sunday at 03:30 (Europe/Berlin)")
        self.assertEqual(shown["Affected sites"], "blog, shop. Sites added later are included.")
        services = shown["Services that stop and start"].splitlines()
        self.assertIn("Web server", services)
        self.assertIn("The web serving and PHP of every site", services)
        self.assertIn("Object cache for shop", services)
        self.assertNotIn("Object cache for blog", services)
        self.assertIn(
            "stop with the server and start again", shown["Scheduled tasks and queue workers"]
        )
        self.assertIn("Nobody checks", shown["After a restart"])


class AutomaticRestartPageTests(ControllerConfigTestCase):
    """The rendered section, for each of Barectl's three roles."""

    @override
    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)
        self.server = Server.objects.create(name="Web", ssh_alias="web.example.com")
        collected = replace(
            COLLECTED,
            components=(),
            standing=HostJudgment(Standing.TARGET_STACK, (), (), ()),
            maintenance=Observation(ObservationOutcome.OBSERVED, (), "", (INSTALLED,)),
        )
        attempt = record_attempt(self.server, DiscoveryAttempt.Status.SUCCEEDED)
        save_snapshot(attempt, collected, timezone.now())

    def page(self) -> str:
        text = self.client.get(f"/servers/{self.server.pk}/settings/").content.decode()
        start = text.index('id="schedule-restart"')
        return " ".join(text[start : text.index("</section>", start)].split())

    def prepare(self, **data: str) -> list[dict[str, object]]:
        path = f"/servers/{self.server.pk}/settings/schedules/restart/prepare/"
        self.client.post(path, data)
        return [row.inputs for row in ChangePreparation.objects.filter(kind_slug=schedule.SLUG)]

    def test_an_administrator_changes_it_and_turns_it_off(self) -> None:
        self.user.groups.add(Group.objects.get(name="Administrator"))
        page = self.page()
        self.assertIn("2027-01-03 03:30 Europe/Berlin", page)
        self.assertIn("Turn off automatic restart", page)
        for name in ("day", "at", "timezone"):
            self.assertIn(f'name="{name}"', page)
        self.assertEqual(self.prepare(day="Sun", at="03:30", timezone="Europe/Berlin"), [WANTED])

    def test_an_administrator_turns_it_off(self) -> None:
        self.user.groups.add(Group.objects.get(name="Administrator"))
        self.assertIn('name="state" value="off"', self.page())
        self.assertEqual(self.prepare(state="off"), [{"version": 1, "state": "off"}])

    def test_other_roles_read_it_and_change_nothing(self) -> None:
        for role in ("Viewer", "Site operator"):
            with self.subTest(role=role):
                self.user.groups.set([Group.objects.get(name=role)])
                page = self.page()
                self.assertIn("Every Sunday at 03:30 (Europe/Berlin)", page)
                self.assertNotIn("<form", page)
                self.assertEqual(self.prepare(state="off"), [])
