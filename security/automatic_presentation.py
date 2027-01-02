"""The words of Ubuntu's own update schedule in Server Settings and Jobs (#642, ADR 0046)."""

from typing import Final

from discovery.snapshot import CollectedSnapshot
from maintenance.observation import OFF, OUTSIDE, ObservedMaintenance, RunResult
from maintenance.panel import Note, Reading, RunLine, RunSummary, Schedule, summarize_run

from .change import SLUG
from .observation import AutoUpdatesState
from .presentation import OWN_TIMING, custom_updates
from .update_schedule import GROUP, OTHER, SECURITY

# What a run did, by the reason security/update_schedule.py gives it.
_RUNS: Final = {
    "": "Updates were installed.",
    "updates_none": "No updates were waiting.",
    "updates_ran": "Ubuntu finished without reporting a problem.",
    "updates_failed": (
        "Ubuntu could not install every update. Its log on the server says why; waiting updates "
        "are listed in Security."
    ),
    "updates_not_run": "Ubuntu started at its time but did not look for updates.",
}


def _state(collected: CollectedSnapshot) -> AutoUpdatesState | None:
    security = collected.security.value if collected.security.observed else None
    return security.auto_updates.value if security and security.auto_updates.observed else None


def observe(collected: CollectedSnapshot) -> Reading:
    state = _state(collected)
    if state is None:
        security = collected.security.value
        return Reading(None, security.auto_updates.warning if security else "")
    custom = custom_updates(state)
    if custom and state.schedule.state != OFF:
        problem = f"{' '.join(custom)} Barectl leaves these settings unchanged."
        return Reading(ObservedMaintenance(GROUP, OUTSIDE, problem, last=state.schedule.last))
    return Reading(state.schedule)


def summarize(run: RunResult, row: ObservedMaintenance) -> RunSummary:
    if not run.outcome:
        return summarize_run(run, row)
    packages = ", ".join(update.entry for update in run.updates)
    return RunSummary(_RUNS[run.reason], (RunLine("Packages", packages),) if packages else ())


def notes(collected: CollectedSnapshot) -> tuple[Note, ...]:
    state = _state(collected)
    problem = state.schedule.problem if state else ""
    return (
        *((Note(problem),) if problem else ()),
        Note("Other updates include security fixes that Ubuntu also publishes there."),
    )


UBUNTU_UPDATES: Final = Schedule(
    group=GROUP,
    slug=SLUG,
    title="Automatic Ubuntu updates",
    intro=(
        "Ubuntu installs the updates you choose on its own. The database and the object cache "
        "can restart, so sites may pause briefly. The server itself is not restarted."
    ),
    setting="Ubuntu updates",
    options=((SECURITY, "Security updates"), (OTHER, "Other updates")),
    own_timing=OWN_TIMING,
    observe=observe,
    summarize=summarize,
    notes=notes,
)
