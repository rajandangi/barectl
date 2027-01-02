"""What a scheduled restart reports besides the reasons every run shares (#641)."""

from typing import Final

from operations.models import Result
from operations.reasons import ResultReason

RESTART_RUN_REASONS: Final = (
    ResultReason(
        "restart_not_needed",
        {Result.SUCCEEDED: "No restart was needed, so the server kept running."},
    ),
    ResultReason(
        "restart_requested",
        {
            Result.SUCCEEDED: (
                "The server restarted. Barectl did not check its sites at that moment."
            ),
            Result.PARTIAL: (
                "The server was asked to restart but did not. If it still needs a restart, the "
                "next run tries again, or choose Restart server on the Security page."
            ),
        },
    ),
)
