"""Why a scheduled run left the server alone (#640).

The server prints these without any controller, so each sentence says what the next run does
instead of asking for a new review.
"""

from typing import Final

from operations.models import Result
from operations.reasons import ResultReason

NEXT_RUN: Final = " Nothing changed, and the next run tries again."
# For a run that may already have changed something, which has its own result then.
TRY_AGAIN: Final = " The next run tries again."


def skipped(name: str, sentence: str, then: str = NEXT_RUN) -> ResultReason:
    return ResultReason(name, {Result.REFUSED: sentence + then})


# These stop a whole run, whatever the group does.
RUN_REASONS: Final = (
    skipped(
        "maintenance_wait",
        "Updates that run first were still running when the longest wait ended.",
    ),
    skipped(
        "maintenance_time",
        "Waiting or downloading took so long that too little time was left to finish safely.",
    ),
    skipped("maintenance_lock", "Another change was running on the server."),
    skipped("maintenance_change", "Another Barectl change was running on the server."),
    skipped("maintenance_site_work", "A site backup, copy, check or cleanup was running."),
    skipped("maintenance_revert", "A firewall or sign-in change was waiting to be confirmed."),
    skipped("maintenance_packages", "Ubuntu was installing or checking packages."),
    skipped(
        "maintenance_unreadable", "The server could not tell whether packages were being installed."
    ),
    skipped("maintenance_changed", "The schedule was changed or paused during the run."),
    skipped("maintenance_stopped", "The run was stopped before it got this far.", TRY_AGAIN),
    skipped("maintenance_failed", "The run stopped on an unexpected problem.", TRY_AGAIN),
)
SCHEDULE_REASONS: Final = (
    ResultReason(
        "maintenance_schedule",
        {
            Result.PARTIAL: (
                "The schedule was written but systemd did not confirm it. Check the server "
                "again, then prepare a new review."
            ),
        },
    ),
    ResultReason(
        "maintenance_calendar",
        {
            Result.REFUSED: (
                "The server does not know the chosen time zone, so the schedule did not change. "
                "Choose another one, then prepare a new review."
            ),
        },
    ),
    *RUN_REASONS,
)
SCHEDULE_BODIES: Final = ("maintenance/bodies/schedule.py", "maintenance/bodies/run.py")
