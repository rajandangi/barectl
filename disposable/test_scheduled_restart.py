"""A scheduled restart leaves a server alone that does not need it or is busy (#641).

docs/security.md#automatic-restart. The container shares its host's kernel, so the restart
itself is proven in the VM lane (disposable/test_vm_lane.py). Here every run must end with the
server still up: nothing asked for a restart, something else is at work, or systemd refuses it.
"""

import shlex
from dataclasses import replace
from pathlib import Path

from django.test import tag

from cache import observation as valkey
from discovery.models import ObservationOutcome
from discovery.observations import collect
from jobs.schedules import ScheduleRow, schedule_work
from maintenance import observation as maintenance_observation
from maintenance import restart
from maintenance.bodies import restart as run
from maintenance.observation import OFF, ON, ObservedMaintenance
from maintenance.program import assemble
from operations.inputs import InputShape, PreparationInputs, decode_inputs
from servers.models import Server

from .change_testing import apply_change, submit_draft, wait_result
from .scenario_testing import SCENARIO_TAG, ScenarioTestCase
from .test_prepared_sites import PREPARED_IDENTIFIER

SERVICE = "barectl-maintenance-restart.service"
UPDATES = "barectl-maintenance-runtimes.service"
REQUIRED = "/run/reboot-required"
APT_HOLDER = (
    "import fcntl,time; f=open('/var/lib/dpkg/lock-frontend','w'); "
    "fcntl.lockf(f, fcntl.LOCK_EX); time.sleep(600)"
)


# The product waits a minute for a refused restart that systemd may still have accepted. Here
# systemd has certainly refused it, so this server's own run waits only a few seconds.
WAIT = "FAILED_REQUEST_WAIT_SECONDS: Final = "
SHORT_WAIT = replace(
    restart.SCHEDULE,
    program=assemble(
        restart.SLUG,
        (Path(run.__file__)).read_text(encoding="utf-8").replace(f"{WAIT}60\n", f"{WAIT}3\n"),
    ),
)


@tag(SCENARIO_TAG)
class ScheduledRestartSkips(ScenarioTestCase):
    layer = "L2"
    exclusive = True
    prefix = "s641"

    def inputs(self, at: str = "04:00") -> PreparationInputs:
        value: dict[str, object] = {"version": 1, "state": OFF}
        if at:
            value = {
                "version": 1,
                "state": ON,
                "frequency": "daily",
                "weekday": "",
                "at": at,
                "timezone": "UTC",
            }
        return decode_inputs(value, (), InputShape.MAINTENANCE_SCHEDULE)

    def fresh(self) -> tuple[ObservedMaintenance, ScheduleRow]:
        """The schedule and its Jobs row, as a controller without a database reads them."""
        with self.shell() as shell:
            observed = collect(shell, releases=True)
        found = next(row for row in observed.maintenance.value if row.group == restart.GROUP)
        rows, _warnings = schedule_work(observed, Server(pk=1))
        return found, next(row for row in rows if row.title == "Automatic restart")

    def schedule(self) -> ObservedMaintenance:
        """The schedule alone, as discovery reads it over a new connection."""
        with self.shell() as shell:
            rows = maintenance_observation.read(shell) or ()
        return next(row for row in rows if row.group == restart.GROUP)

    def run_now(self, outcome: str, reason: str, first: str = "") -> None:
        """Start the service as its timer does, and read its result back."""
        self.native(f"{first} systemctl start {SERVICE}; true", timeout=120)
        journal = self.native(
            f"journalctl -o cat _SYSTEMD_INVOCATION_ID=$(systemctl show -P InvocationID {SERVICE})"
        )
        found = self.schedule()
        if found.last is None:
            self.fail("No run was read: " + journal)
        self.assertEqual((found.last.outcome, found.last.reason), (outcome, reason), journal)
        self.assertIsNotNone(found.next_at)
        self.assertEqual("barectl-stage restart" in journal, reason == "restart_requested")
        self.assertEqual(self.started(), self.before)

    def assert_the_cache_reads_as_off(self) -> None:
        """The prepared server has a site and no Valkey, which is not an unreadable cache."""
        with self.shell() as shell:
            collected = collect(shell)
        self.assertIsNone(valkey.installed(collected))
        self.assertEqual(collected.cache.outcome, ObservationOutcome.OBSERVED)
        self.assertEqual(
            [(row.identifier, row.state, row.problem) for row in collected.cache.value],
            [(PREPARED_IDENTIFIER, "off", "")],
        )

    def started(self) -> str:
        return self.native("systemctl show -P UserspaceTimestampMonotonic")

    def assert_busy_server_is_left_alone(self) -> None:
        copy = f"barectl-site-{PREPARED_IDENTIFIER}-copy.service"
        change = f"barectl-apply-{'0' * 31}1.service"
        window = f"barectl-revert-{'0' * 31}1"
        for start, stop, reason in (
            (f"--unit={change} sleep 600", change, "maintenance_change"),
            (f"--unit={window} --on-active=600 true", f"{window}.timer", "maintenance_revert"),
            (f"--unit={copy} sleep 600", copy, "maintenance_site_work"),
            (
                f"--unit=s641-apt python3 -c {shlex.quote(APT_HOLDER)}",
                "s641-apt.service",
                "maintenance_packages",
            ),
        ):
            with self.subTest(reason=reason):
                self.native(f"systemd-run --quiet --collect {start}; sleep 0.5")
                self.run_now("refused", reason)
                self.native(f"systemctl stop {stop}")
        _found, row = self.fresh()
        self.assertIn("the next run tries again", row.attention_sentence)
        self.assertIsNotNone(row.next_run_at)

    def test_only_a_server_that_needs_it_and_is_idle_is_asked_to_restart(self) -> None:
        self.before = self.started()
        kind = SHORT_WAIT.kind()
        self.assertIn(f"{WAIT}3\n", SHORT_WAIT.program.source)
        self.assert_the_cache_reads_as_off()
        with self.shell() as shell:
            late = kind.review(kind.inspect(shell, self.inputs("05:00")), self.inputs("05:00"))
        self.assertEqual(late.refusals, ())
        self.assertIn(PREPARED_IDENTIFIER, late.effects[0].sites)
        apply_change(self, kind, self.inputs())
        with self.shell() as shell:
            stale = submit_draft(self, shell, kind, late)
        wait_result(self, stale, expected="refused", reason="evidence")
        self.assertEqual(self.schedule().at, "04:00")

        self.native(f"rm -f {REQUIRED}")
        self.run_now("succeeded", "restart_not_needed")
        _found, row = self.fresh()
        self.assertFalse(row.needs_attention)
        self.assertIn("No restart was needed", row.state)

        self.native(f"touch {REQUIRED}")
        self.assert_busy_server_is_left_alone()

        # An update in the same window needs the restart only while the run already waits for it.
        # systemd then refuses that restart, so the run must not read as a finished one.
        self.native(f"systemctl mask --runtime reboot.target; rm -f {REQUIRED}")
        update = (
            f"systemd-run --quiet --collect --no-block --unit={UPDATES} -p Type=oneshot "
            f"sh -c 'sleep 5; touch {REQUIRED}'; test ! -e {REQUIRED} &&"
        )
        self.run_now("partial", "restart_requested", first=update)
        _found, row = self.fresh()
        self.assertIn("was asked to restart but did not", row.attention_sentence)

        apply_change(self, kind, self.inputs(at=""))
        self.assertEqual(self.fresh()[0].state, OFF)
