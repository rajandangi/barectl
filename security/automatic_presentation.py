"""The words of Ubuntu's own update schedule in Server Settings and Jobs (#642, ADR 0046)."""

from typing import Final

from discovery.snapshot import CollectedSnapshot
from maintenance.observation import OFF, OUTSIDE, ObservedMaintenance, RunResult
from maintenance.panel import Note, Reading, RunLine, RunSummary, Schedule, summarize_run

from .change import SLUG
from .observation import AutoUpdatesState
from .presentation import (
    NO_SERVER_RESTART,
    OWN_TIMING,
    SERVER_RESTARTS,
    custom_updates,
    outside_step,
    removable,
)
from .update_schedule import CONFIG, GROUP, HELD, OTHER, SECURITY

# What a run did, by the reason security/update_schedule.py gives it.
_RUNS: Final = {
    "": "Updates were installed.",
    "updates_none": (
        "Ubuntu found nothing it could install from the chosen updates. Security lists every "
        "waiting update."
    ),
    "updates_already": "Ubuntu had already done that day's run.",
    "updates_config": (
        "Some updates ask about a changed configuration file, so Ubuntu left them waiting. "
        "Install them yourself on the server."
    ),
    "updates_ran": "Ubuntu finished without reporting a problem.",
    "updates_failed": (
        "Ubuntu could not install every update. Its log on the server says why; waiting updates "
        "are listed in Security."
    ),
    "updates_broken": (
        "Ubuntu's update run was stopped before it finished. A package may be only partly "
        "installed; its log on the server says more."
    ),
    "updates_not_run": "Ubuntu started at its time but did not look for updates.",
}
_LINES: Final = (
    ("", "Installed"),
    (HELD, "Kept back"),
    (CONFIG, "Waiting for your answer"),
)


def _state(collected: CollectedSnapshot) -> AutoUpdatesState | None:
    security = collected.security.value if collected.security.observed else None
    return security.auto_updates.value if security and security.auto_updates.observed else None


def observe(collected: CollectedSnapshot) -> Reading:
    state = _state(collected)
    if state is None:
        security = collected.security.value
        reason = security.auto_updates.warning if security else collected.security.warning
        return Reading(None, f"{reason} Check the server again." if reason else "")
    custom = custom_updates(state)
    if custom and state.schedule.state != OFF:
        problem = f"{' '.join(custom)} Barectl leaves these settings unchanged."
        return Reading(
            ObservedMaintenance(GROUP, OUTSIDE, problem, last=state.schedule.last),
            step=outside_step(state),
            removable=removable(state),
        )
    return Reading(state.schedule)


def summarize(run: RunResult, row: ObservedMaintenance) -> RunSummary:
    if not run.outcome:
        return summarize_run(run, row)
    lines = (
        RunLine(label, ", ".join(row.entry for row in run.updates if row.reason == reason))
        for reason, label in _LINES
    )
    return RunSummary(_RUNS[run.reason], tuple(line for line in lines if line.text))


def notes(collected: CollectedSnapshot) -> tuple[Note, ...]:
    state = _state(collected)
    problem = state.schedule.problem if state else ""
    return (
        *((Note(f"{problem} Save the schedule again to put it right."),) if problem else ()),
        Note(SERVER_RESTARTS if state and state.automatic_reboot else NO_SERVER_RESTART),
        Note("Other updates include security fixes that Ubuntu also publishes there."),
    )


UBUNTU_UPDATES: Final = Schedule(
    group=GROUP,
    slug=SLUG,
    title="Automatic Ubuntu updates",
    intro=(
        "Ubuntu installs the updates you choose on its own. The database and the object caches "
        "can restart, so sites may pause briefly."
    ),
    setting="Ubuntu updates",
    options=((SECURITY, "Security updates"), (OTHER, "Other updates")),
    own_timing=OWN_TIMING,
    observe=observe,
    summarize=summarize,
    notes=notes,
)
