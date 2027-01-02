"""The words of the automatic PHP and Node.js update schedule (#623, ADR 0045)."""

from typing import Final

from discovery.snapshot import CollectedSnapshot
from maintenance.observation import PAUSED, ObservedMaintenance, RunResult, UpdateResult
from maintenance.panel import Note, RunLine, RunSummary, Schedule, run_sentence, summarize_run
from operations.models import Result

from .automatic import GROUP, SCHEDULE, SLUG, installed_sites, php_note
from .presentation import runtime_label


def _line(row: UpdateResult) -> RunLine:
    if row.outcome == Result.SUCCEEDED:
        text = f"Updated from {row.from_version} to {row.to_version}."
    elif row.outcome:
        text = f"{row.from_version} → {row.to_version}: {run_sentence(row.outcome, row.reason)}"
    else:
        text = f"{row.from_version} → {row.to_version}"
    return RunLine(runtime_label(row.entry), text)


def summarize(run: RunResult, row: ObservedMaintenance) -> RunSummary:
    if not run.outcome and row.state == PAUSED:
        return RunSummary(
            "The run was cut off while it changed the server. A site may still use another PHP "
            "version: check each site's PHP version before you resume."
        )
    if run.outcome == Result.SUCCEEDED and not run.updates:
        return RunSummary("Everything was already up to date.")
    if not run.updates:
        return summarize_run(run, row)
    return RunSummary(
        "Updates were installed."
        if run.outcome == Result.SUCCEEDED
        else "Not every update was installed.",
        tuple(_line(update) for update in run.updates),
    )


def notes(collected: CollectedSnapshot) -> tuple[Note, ...]:
    text = php_note(installed_sites(collected))
    return (Note(text, "#settings-php-versions-heading", "Add PHP version"),) if text else ()


AUTOMATIC_UPDATES: Final = Schedule(
    group=GROUP,
    slug=SLUG,
    title="Automatic PHP and Node.js updates",
    intro=(
        "The server installs newer versions of the same release line on its own, such as PHP "
        "8.4.28 to 8.4.29. It never moves a site to another release line."
    ),
    setting="automatic updates",
    summarize=summarize,
    notes=notes,
    needs_review=SCHEDULE.needs_review,
)
