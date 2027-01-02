"""What every scheduled run on a server shares: its turn, its lock and its one result (#640)."""

import ast
import collections
import contextlib
import glob
import io
import json
import os
import pathlib
import signal
import sys
import tempfile
from collections.abc import Callable
from types import FrameType
from typing import TYPE_CHECKING, override
from unittest import mock

from django.test import SimpleTestCase

from maintenance.bodies import run as shared
from maintenance.bodies import schedule
from maintenance.bodies.reasons import RUN_REASONS
from maintenance.bodies.run import Refused, ScheduledRun
from maintenance.convention import EARLIER_WAIT_SECONDS, INSTALL_SECONDS, WORK_SECONDS
from maintenance.program import assemble
from operations.models import Result
from operations.reasons import sentence

if TYPE_CHECKING:
    from _typeshed import TraceFunction

APT = "apt-daily-upgrade.service"
RUNTIMES = "barectl-maintenance-runtimes.service"
IDLE = "ActiveState=inactive\n"
BUSY = "ActiveState=activating\n"
FAILED = "no answer"
RUN = ScheduledRun("restart", "/payload", "text", {})


class WaitTests(SimpleTestCase):
    """The clock moves only when the run sleeps."""

    def wait(
        self,
        group: str,
        states: dict[str, list[str]],
        work: Callable[[str], None] = lambda group: shared.wait_for_earlier(group, 0.0),
    ) -> float:
        self.now = 0.0
        self.asked: list[str] = []

        def sleep(seconds: float) -> None:
            self.now += seconds

        def systemctl(*arguments: str) -> str:
            unit = arguments[-1]
            self.asked.append(unit)
            answers = states.get(unit, [IDLE])
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            if answer == FAILED:
                raise ValueError("The native command failed or exceeded its bound.")
            return answer

        with (
            mock.patch("maintenance.bodies.run.time.sleep", sleep),
            mock.patch("maintenance.bodies.run.time.monotonic", lambda: self.now),
            mock.patch.object(schedule, "systemctl", systemctl),
        ):
            work(group)
        return self.now

    def test_a_run_first_gives_a_timer_due_at_the_same_second_time_to_start(self) -> None:
        document = {"group": "runtimes", "run": {}}
        begun: list[ScheduledRun] = []
        with (
            mock.patch.object(shared, "run_payload", lambda path: document),
            mock.patch.object(shared, "current_text", lambda path: "text"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.wait("", {}, lambda group: self.assertEqual(shared.attempt("", begun.append), ""))
        self.assertEqual((self.now, begun[0].began), (3, 0))

    def test_each_group_waits_only_for_the_ones_before_it(self) -> None:
        self.wait("runtimes", {"barectl-maintenance-restart.service": [BUSY]})
        self.assertEqual(self.asked, [APT])
        self.wait("restart", {})
        self.assertEqual(self.asked, [APT, RUNTIMES])

    def test_an_active_earlier_group_is_waited_for(self) -> None:
        queued = "Job=812\nActiveState=inactive\n"
        for states in (
            {APT: [BUSY, BUSY, IDLE]},
            {APT: [queued, queued, IDLE]},
            {APT: [BUSY, FAILED, IDLE]},
            {APT: [BUSY, IDLE], RUNTIMES: ["ActiveState=deactivating\n", IDLE]},
        ):
            with self.subTest(states=states):
                self.assertEqual(self.wait("restart", states), 2 * 2)

    def test_the_wait_ends_with_its_own_reason(self) -> None:
        for group, unit, state, longest in (
            ("runtimes", APT, BUSY, 3600),
            ("runtimes", APT, FAILED, 3600),
            ("restart", RUNTIMES, BUSY, 7200),
        ):
            with self.subTest(group=group, state=state):
                with self.assertRaisesRegex(Refused, "maintenance_wait"):
                    self.wait(group, {unit: [state]})
                self.assertEqual(self.now, longest)

    def hold_after(self, downloaded: int, states: dict[str, list[str]], needed: int = 0) -> str:
        """How taking the server ends after the run spent ``downloaded`` seconds."""
        run = ScheduledRun("runtimes", "/payload", "text", {}, 0.0)
        taken: list[int] = []

        def lock(seconds: int) -> int:
            taken.append(seconds)
            return 1

        def work(_group: str) -> None:
            self.now = downloaded
            with mock.patch.multiple(
                shared,
                mutation_lock=lock,
                current_text=lambda path: "text",
                unit_file_state=lambda unit: "enabled",
                other_work=lambda: "",
            ):
                try:
                    shared.hold_server(run, needed)
                except Refused as refusal:
                    self.assertEqual(taken, [])
                    self.reason = refusal.reason

        self.reason = ""
        self.wait("runtimes", states, work)
        return self.reason

    def test_a_group_that_started_during_the_downloads_gets_its_turn_first(self) -> None:
        self.assertEqual(self.hold_after(1200, {APT: [BUSY, BUSY, IDLE]}), "")
        self.assertEqual(self.now, 1200 + 2 * 2)
        # Only what is left of the one limit, and nothing once it has passed.
        self.assertEqual(self.hold_after(3000, {APT: [BUSY]}), "maintenance_wait")
        self.assertLess(self.now, 3000 + 700)
        self.assertEqual(self.hold_after(5000, {APT: [BUSY]}), "maintenance_wait")
        self.assertEqual(self.now, 5000)
        self.assertEqual(self.hold_after(5000, {}), "")

    def test_the_server_is_not_taken_with_too_little_time_left(self) -> None:
        limit = EARLIER_WAIT_SECONDS["runtimes"] + WORK_SECONDS["runtimes"]
        needed = INSTALL_SECONDS
        self.assertEqual(self.hold_after(limit - needed, {}, needed), "")
        self.assertEqual(self.hold_after(limit - needed + 1, {}, needed), "maintenance_time")
        self.assertEqual(
            sentence(Result.REFUSED, "maintenance_time"),
            "Too little time was left to finish safely. Nothing changed, and the next run tries "
            "again.",
        )


class BusyServerTests(SimpleTestCase):
    def busy(self, *units: str, revert: int = 0, apt: int = 0) -> str:
        """``other_work`` with these units' processes under a stand-in control-group tree."""
        with tempfile.TemporaryDirectory() as name:
            for unit in units:
                directory = pathlib.Path(name) / "system.slice" / unit
                directory.mkdir(parents=True)
                (directory / "cgroup.events").write_text("populated 1\nfrozen 0\n")
            real = glob.glob
            with (
                mock.patch(
                    "maintenance.bodies.run.glob.glob",
                    lambda pattern, **options: real(
                        pattern.replace("/sys/fs/cgroup", name), **options
                    ),
                ),
                mock.patch.object(shared, "probe", side_effect=(revert, apt)),
            ):
                return shared.other_work()

    def test_an_idle_server_and_unrelated_work_let_the_run_go_ahead(self) -> None:
        self.assertEqual(self.busy(), "")
        self.assertEqual(self.busy("barectl-site-shop-wpcron.service", RUNTIMES), "")

    def test_every_kind_of_site_work_is_left_to_finish(self) -> None:
        for role in ("backup", "copy", "cleanup", "cleanupoffsite", "check", "checkoffsite"):
            with self.subTest(role=role):
                self.assertEqual(
                    self.busy(f"barectl-site-shop-{role}.service"), "maintenance_site_work"
                )

    def test_a_change_a_revert_window_and_packages_have_their_own_reasons(self) -> None:
        self.assertEqual(self.busy("barectl-apply-abc.service"), "maintenance_change")
        self.assertEqual(self.busy(revert=1), "maintenance_revert")
        self.assertEqual(self.busy(apt=1), "maintenance_packages")
        self.assertEqual(self.busy(apt=2), "maintenance_unreadable")


class HoldServerTests(SimpleTestCase):
    def hold(
        self, *, lock: bool = True, text: str = "text", timer: str = "enabled", work: str = ""
    ) -> str:
        held = os.open("/dev/null", os.O_RDONLY) if lock else None
        if held is not None:
            self.addCleanup(os.close, held)
        with mock.patch.multiple(
            shared,
            mutation_lock=lambda seconds: held,
            current_text=lambda path: text,
            unit_file_state=lambda unit: timer,
            other_work=lambda: work,
            unit_running=lambda unit: False,
        ):
            try:
                shared.hold_server(RUN)
            except Refused as refusal:
                return refusal.reason
        return ""

    def test_only_an_idle_server_with_the_agreed_schedule_is_held(self) -> None:
        self.assertEqual(self.hold(), "")
        self.assertEqual(self.hold(lock=False), "maintenance_lock")
        self.assertEqual(self.hold(text="other"), "maintenance_changed")
        self.assertEqual(self.hold(timer="disabled"), "maintenance_changed")
        self.assertEqual(self.hold(work="maintenance_site_work"), "maintenance_site_work")


class ResultTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        self.steps: list[str] = []
        document = {"group": "restart", "run": {"a": 1}}
        for name, value in {
            "run_payload": lambda path: document,
            "current_text": lambda path: "text",
            "_reported": [],
            "wait_for_earlier": lambda group, began, settle: self.steps.append(f"wait {group}"),
        }.items():
            patch = mock.patch.object(shared, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))

    def result(self, failure: Exception | None, *, after_result: bool = False) -> dict[str, object]:
        def work(run: ScheduledRun) -> None:
            self.steps.append(f"work {run.options}")
            if failure is None or after_result:
                shared.report("succeeded", sites={"shop", "blog"})
            if failure is not None:
                raise failure

        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            shared.run_maintenance("/payload", work)
        lines = [line for line in output.getvalue().splitlines() if "barectl-result" in line]
        self.assertEqual(len(lines), 1)
        value = json.loads(lines[0].removeprefix("barectl-result "))
        self.assertIsInstance(value, dict)
        return dict(value)

    def test_the_wait_comes_before_the_work_and_its_result(self) -> None:
        self.assertEqual(
            self.result(None), {"class": "succeeded", "sites": ["blog", "shop"], "updates": []}
        )
        self.assertEqual(self.steps, ["wait restart", "work {'a': 1}"])

    def test_a_failure_after_the_result_does_not_replace_it(self) -> None:
        self.assertEqual(self.result(OSError("disk"), after_result=True)["class"], "succeeded")

    def stopped_at(self, step: int, failure: Exception | None) -> tuple[bool, str]:
        """Deliver SIGTERM before the numbered line the run executes while it can be stopped."""
        seen = 0

        def trace(frame: FrameType, event: str, _argument: object) -> TraceFunction | None:
            nonlocal seen
            if frame.f_code.co_filename != shared.__file__:
                return None
            if event == "line" and signal.getsignal(signal.SIGTERM) is shared.stop_requested:
                seen += 1
                if seen == step:
                    signal.raise_signal(signal.SIGTERM)
            return trace

        before = sys.gettrace()
        with mock.patch.object(shared, "_reported", []):
            sys.settrace(trace)
            try:
                result = self.result(failure)
            finally:
                sys.settrace(before)
        return seen >= step, str(result.get("reason", ""))

    def test_a_stop_at_any_moment_leaves_exactly_one_result(self) -> None:
        for failure in (None, Refused("maintenance_lock"), OSError("disk")):
            step, stopped = 0, True
            while stopped:
                step += 1
                with self.subTest(failure=failure, step=step):
                    stopped, reason = self.stopped_at(step, failure)
                    if stopped:
                        self.assertEqual(reason, "maintenance_stopped")
            self.assertGreater(step, 10)

    def test_a_stop_after_the_result_is_ignored(self) -> None:
        def work(run: ScheduledRun) -> None:
            shared.report("succeeded")
            signal.raise_signal(signal.SIGTERM)
            self.steps.append("after")

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            shared.run_maintenance("/payload", work)
        self.assertEqual(output.getvalue().count("barectl-result"), 1)
        self.assertEqual(self.steps[-1], "after")

    def test_every_early_end_is_one_refused_result(self) -> None:
        for failure, reason in (
            (Refused("maintenance_lock"), "maintenance_lock"),
            (OSError("disk"), "maintenance_failed"),
        ):
            with self.subTest(reason=reason), mock.patch.object(shared, "_reported", []):
                result = self.result(failure)
                self.assertEqual((result["class"], result["reason"]), ("refused", reason))


class ReasonTests(SimpleTestCase):
    def test_only_a_reason_from_before_any_change_says_nothing_changed(self) -> None:
        unsure = {
            reason.name
            for reason in RUN_REASONS
            if "Nothing changed" not in reason.sentences[Result.REFUSED]
        }
        self.assertEqual(unsure, {"maintenance_stopped", "maintenance_failed"})


class ProgramTests(SimpleTestCase):
    def test_a_group_needs_only_its_own_work(self) -> None:
        program = assemble(
            "set_example",
            "from maintenance.bodies.run import report, run_maintenance\n\n\n"
            "def run_schedule(path: str) -> None:\n"
            "    run_maintenance(path, lambda run: report('succeeded'))\n",
        )
        tree = ast.parse(program.source)
        imported = {
            node.module.partition(".")[0]
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module
        }
        self.assertFalse(imported & {"automation", "maintenance", "operations", "sites"})
        self.assertIn("'change_kind': 'set_example'", program.source)
        self.assertNotIn('_PROBE: str = ""', program.source)

    def test_no_name_in_the_runtime_program_replaces_another(self) -> None:
        from runtimes.automatic import PROGRAM

        names: collections.Counter[str] = collections.Counter()
        for node in ast.parse(PROGRAM.source).body:
            if isinstance(node, ast.FunctionDef | ast.ClassDef):
                names[node.name] += 1
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names[node.target.id] += 1
            elif isinstance(node, ast.Assign):
                names.update(item.id for item in node.targets if isinstance(item, ast.Name))
        self.assertEqual([name for name, count in names.items() if count > 1], [])
