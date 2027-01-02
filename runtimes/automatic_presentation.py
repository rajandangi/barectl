"""The words of the automatic runtime and tool update schedule (#623, #643, ADR 0045)."""

from datetime import date
from typing import Final

from django.utils import timezone

from discovery.snapshot import CollectedSnapshot
from maintenance.observation import ON, PAUSED, ObservedMaintenance, RunResult, UpdateResult
from maintenance.panel import (
    Note,
    RunLine,
    RunSummary,
    Schedule,
    is_paused,
    run_sentence,
    summarize_run,
)
from operations.models import Result

from .automatic import (
    GROUP,
    SCHEDULE,
    SLUG,
    held_note,
    installed_entries,
    php_note,
    run_document,
    support_end,
)
from .presentation import runtime_label

# Sites may be down, so this reason is the run's headline and not one of its details.
_ROLLBACK_FAILED: Final = "automatic_rollback_failed"


def _line(row: UpdateResult) -> RunLine:
    if row.outcome == Result.SUCCEEDED:
        text = f"Updated from {row.from_version} to {row.to_version}."
        if row.failing:
            text += (
                " Already failing its check before this update, and still failing: "
                f"{', '.join(row.failing)}."
            )
    elif row.reason == _ROLLBACK_FAILED:
        text = f"{row.from_version} → {row.to_version}: This update failed."
    elif row.outcome:
        text = f"{row.from_version} → {row.to_version}: {run_sentence(row.outcome, row.reason)}"
    else:
        text = f"{row.from_version} → {row.to_version}"
    return RunLine(runtime_label(row.entry), text)


def summarize(run: RunResult, row: ObservedMaintenance) -> RunSummary:
    if not run.outcome and row.state == PAUSED:
        return RunSummary(
            "The run was cut off while it changed the server. A site may not answer or may "
            "still use another PHP version: open each site and check its PHP version before you "
            "resume."
        )
    if not run.updates:
        if run.outcome == Result.SUCCEEDED:
            return RunSummary("Everything was already up to date.")
        return summarize_run(run, row)
    lines = tuple(_line(update) for update in run.updates)
    if run.outcome == Result.SUCCEEDED:
        if any(update.outcome == Result.SUCCEEDED for update in run.updates):
            return RunSummary("Updates were installed.", lines)
        # Only a tool held on its release line leaves a successful run without an update.
        held = " and ".join(runtime_label(update.entry) for update in run.updates)
        stays = "stay on their versions" if len(run.updates) > 1 else "stays on its version"
        return RunSummary(f"{held} {stays}. Everything else was already up to date.", lines)
    if run.reason == _ROLLBACK_FAILED:
        return RunSummary(run_sentence(run.outcome, run.reason), lines)
    return RunSummary("Not every update was installed.", lines)


def support_note(collected: CollectedSnapshot, today: date) -> Note | None:
    """When the official builds stop getting security fixes, and what to do about it."""
    offered = str(run_document()["channel"])
    row = next((row for row in collected.maintenance.value if row.group == GROUP), None)
    channel = str(row.run.get("channel") or offered) if row is not None else offered
    end = support_end(channel)
    if end is None:
        return None
    release = "NixOS " + channel.removeprefix("nixos-")
    day = f"{end.day} {end:%B %Y}"
    step = "Upgrade Barectl"
    if row is not None and channel != offered:
        # The label of the section's own button (maintenance/panel.py).
        step = "Choose " + ("Resume automatic updates" if is_paused(row) else "Change schedule")
    if today > end:
        searches = row is not None and row.state == ON
        text = (
            f"{release}, where these updates come from, stopped getting security fixes on {day}. "
            f"{'The server finds no newer versions. ' if searches else ''}"
            f"{step} to get updates again."
        )
    else:
        text = (
            f"These updates come from {release}, which gets security fixes until {day}. "
            f"{step} before then to keep getting updates."
        )
    return Note(text, warning=today >= end.replace(day=1))


def notes(collected: CollectedSnapshot) -> tuple[Note, ...]:
    installed = installed_entries(collected)
    found = [support_note(collected, timezone.now().date())]
    if text := php_note(installed):
        found.append(Note(text, "#settings-php-versions-heading", "Add PHP version"))
    if text := held_note(installed):
        found.append(Note(text))
    return tuple(note for note in found if note is not None)


AUTOMATIC_UPDATES: Final = Schedule(
    group=GROUP,
    slug=SLUG,
    title="Automatic runtime and tool updates",
    intro=(
        "The server installs newer versions of PHP, Node.js, Composer, WP-CLI, the web server, "
        "the site proxy and the backup tool on its own, such as PHP 8.4.28 to 8.4.29. It never "
        "moves one to another release line."
    ),
    setting="automatic updates",
    summarize=summarize,
    notes=notes,
    needs_review=SCHEDULE.needs_review,
)
