"""What every scheduled run on a server shares (#640).

docs/adr/0046-run-scheduled-maintenance-in-one-order.md. Appended to a group's own program:
the run waits for the groups before it while nothing is held, ``hold_server`` takes the shared
lock and reads the server again, and exactly one result line reaches the journal. The restart
is the exception: it reports before the server goes down, and again when it stays up.
"""

import contextlib
import glob
import json
import pathlib
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from types import FrameType
from typing import Final

from automation.bodies.units import current_text, unit_file_state
from maintenance.bodies.schedule import run_payload, unit_running
from maintenance.convention import (
    EARLIER_WAIT_SECONDS,
    LOCK_WAIT_SECONDS,
    WORK_SECONDS,
    earlier_units,
    maintenance_unit,
)
from operations.bodies.mutation_lock import mutation_lock
from sites.bodies.common import stage

# Assembled in by maintenance/program.py, two of them from the engine's own admission steps.
REVERT_PROBE: str = ""
APT_PROBE: str = ""
RESULT_FIELDS: dict[str, object] = {}

# Timers due at the same second do not start their services in a promised order.
SETTLE_SECONDS: Final = 3
WAIT_POLL_SECONDS: Final = 2
# security/bodies/restart.sh refuses a reviewed restart for the same site work.
SITE_WORK: Final = ("backup", "copy", "cleanup", "cleanupoffsite", "check", "checkoffsite")
# What reading and changing a server can raise here, so a failed run is always reported.
RUN_FAILURES: Final = (OSError, ValueError, KeyError, EOFError, subprocess.SubprocessError)


@dataclass(frozen=True)
class ScheduledRun:
    group: str
    path: str
    text: str
    options: dict[str, object]
    # When the service began, on the clock its own time limit counts.
    began: float = field(default_factory=time.monotonic)

    def need_time(self, seconds: int) -> None:
        """Refuse work that systemd could stop partway, because the run has too little time left."""
        limit = EARLIER_WAIT_SECONDS[self.group] + WORK_SECONDS[self.group]
        if time.monotonic() + seconds > self.began + limit:
            raise Refused("maintenance_time")


class RunStopped(Exception):
    """systemd asked the run to stop."""


class Refused(Exception):
    """The whole run, or one part of it, cannot go ahead; nothing has changed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def explain(text: str) -> None:
    sys.stderr.write("barectl-problem " + text[:500].replace("\n", " ") + "\n")
    sys.stderr.flush()


# The outcome this run has reported; its work can still fail after that.
_reported: list[str] = []


def report(
    outcome: str,
    reason: str = "",
    sites: Collection[str] = (),
    updates: Collection[Mapping[str, object]] = (),
    on_stop: Callable[[int, FrameType | None], None] | signal.Handlers = signal.SIG_IGN,
) -> None:
    """Print the run's result. ``on_stop`` answers a stop from here on.

    It must not add a second result or interrupt this one, so a stop is ignored by default.
    """
    signal.signal(signal.SIGTERM, on_stop)
    value: dict[str, object] = {
        **RESULT_FIELDS,
        "class": outcome,
        "sites": sorted(sites),
        "updates": list(updates),
    }
    if reason:
        value["reason"] = reason
    sys.stdout.write("barectl-result " + json.dumps(value, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    _reported.append(outcome)


def report_refused(reason: str) -> None:
    report("refused", reason)


def wait_for_earlier(group: str, began: float, settle: int = 0) -> None:
    """Let the groups that run before this one finish, until the run's one limit for that."""
    time.sleep(settle)
    deadline = began + EARLIER_WAIT_SECONDS[group]
    while any(unit_running(unit) for unit in earlier_units(group)):
        if time.monotonic() >= deadline:
            raise Refused("maintenance_wait")
        time.sleep(WAIT_POLL_SECONDS)


def populated(pattern: str) -> bool:
    for events in glob.glob(f"/sys/fs/cgroup/**/{pattern}/cgroup.events", recursive=True):
        with contextlib.suppress(OSError):
            if "populated 1" in pathlib.Path(events).read_text(encoding="utf-8"):
                return True
    return False


def probe(text: str) -> int:
    return subprocess.run(  # noqa: S603 - fixed shell text from the engine
        ["/usr/bin/sh", "-c", text],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    ).returncode


def site_work_running() -> bool:
    return any(populated(f"barectl-site-*-{role}.service") for role in SITE_WORK)


def other_work() -> str:
    """Why the server is busy, by the same evidence a reviewed change is admitted with."""
    if populated("barectl-apply-*.service"):
        return "maintenance_change"
    if site_work_running():
        return "maintenance_site_work"
    if probe(REVERT_PROBE) != 0:
        return "maintenance_revert"
    return {0: "", 1: "maintenance_packages"}.get(probe(APT_PROBE), "maintenance_unreadable")


def hold_server(run: ScheduledRun, needed: int = 0) -> None:
    """Take the shared lock for the rest of the program, or refuse a busy or changed server.

    ``needed`` is how many seconds the work needs at least. An earlier group can have started
    while this run downloaded, so it gets its turn first.
    """
    wait_for_earlier(run.group, run.began)
    run.need_time(needed)
    # Never closed here: the runtime masters can restart as the program ends (note_reload), and
    # the lock covers that too.
    if mutation_lock(LOCK_WAIT_SECONDS) is None:
        raise Refused("maintenance_lock")
    # A schedule turned off, paused or changed while this run waited is no longer agreed.
    if (
        current_text(pathlib.Path(run.path)) != run.text
        or unit_file_state(maintenance_unit(run.group, "timer")) != "enabled"
    ):
        raise Refused("maintenance_changed")
    if reason := other_work():
        raise Refused(reason)


def stop_requested(_signum: int, _frame: FrameType | None) -> None:
    # Once: a repeated request must not interrupt the run's answer to the first.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise RunStopped


def attempt(path: str, work: Callable[[ScheduledRun], None]) -> str:
    """Wait, then do the work. Returns why it ended early, or nothing."""
    began = time.monotonic()
    try:
        document = run_payload(path)
        group, options = str(document["group"]), document["run"]
        if not isinstance(options, dict):
            raise ValueError("The maintenance payload has no run.")
        text = current_text(pathlib.Path(path)) or ""
        stage("wait")
        wait_for_earlier(group, began, SETTLE_SECONDS)
        work(ScheduledRun(group, path, text, options, began))
    except Refused as refusal:
        return refusal.reason
    except RUN_FAILURES as error:
        explain(f"{type(error).__name__}: {error}")
        return "maintenance_failed"
    return ""


def run_maintenance(
    path: str,
    work: Callable[[ScheduledRun], None],
    refuse: Callable[[str], None] = report_refused,
) -> None:
    """Run one group's ``work``, which reports its own result unless it raises.

    ``refuse`` reports the reason of a run that stopped before its result.
    """
    try:
        signal.signal(signal.SIGTERM, stop_requested)
        stage("preflight")
        reason = attempt(path, work)
        if reason and not _reported:
            refuse(reason)
    except RunStopped:
        # Raised at most once and never after ``report`` began, so nothing is reported yet.
        refuse("maintenance_stopped")
