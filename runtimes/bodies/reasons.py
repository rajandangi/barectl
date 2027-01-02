"""The result reasons the runtime bodies can print (#495, #501).

``add.sh`` prints the realisation, configuration and start steps; the removal body prints
the two reasons that had no vocabulary at all, a runtime still in use and default commands
Barectl could not read. The configuration reason is also printed by the shared site bodies,
whose partial sentence is reused here so one reason never carries two wordings.
"""

from typing import Final

from operations.body_reasons import RUNTIME_CONFIG
from operations.models import Result
from operations.reasons import ResultReason
from sites.bodies.reasons import SITE_REASONS

RUNTIME_REALISE: Final = ResultReason(
    "runtime_realise",
    {
        Result.REFUSED: (
            "The runtime realisation step stopped before any profile moved: the server could "
            "not realise or verify the exact reviewed build. Read the run's journal on the "
            "server, then prepare a new review."
        ),
        Result.PARTIAL: (
            "The runtime realisation step stopped: the server could not realise the exact "
            "reviewed store path from the signed cache, so the run stopped partway. Read the "
            "run's journal on the server, then prepare a new review of what remains."
        ),
    },
)

ADD_REASONS: Final = (
    RUNTIME_REALISE,
    ResultReason(
        "runtime_start",
        {
            Result.PARTIAL: (
                "The runtime start step stopped: the server could not enable and start the PHP "
                "master for this runtime, so the run stopped partway. Read the run's journal on "
                "the server, then prepare a new review of what remains."
            ),
        },
    ),
)

REMOVE_REASONS: Final = (
    ResultReason(
        "runtime_in_use",
        {
            Result.REFUSED: (
                "The runtime is still in use, so the run stopped before removing anything. The "
                "server default commands still select it, or a site still uses it; change the "
                "server default to another runtime, or move the site to another runtime, then "
                "prepare a new review."
            ),
        },
    ),
    ResultReason(
        "defaults_unreadable",
        {
            Result.REFUSED: (
                "Barectl could not read the server's default PHP and Node commands, so it "
                "cannot prove this runtime is unused and stopped before removing anything. Run "
                "discovery again, check the default commands through ordinary administration, "
                "then prepare a new review."
            ),
        },
    ),
)

DEFAULTS_REASONS: Final = (RUNTIME_CONFIG,)

# The catalog update and revert stage the site PHP program, so their vocabulary is the
# shared site vocabulary plus the realisation step the update body names itself. The site
# runtime-configuration reason is replaced by RUNTIME_CONFIG, which carries both outcomes.
UPDATE_REASONS: Final = (
    *SITE_REASONS,
    RUNTIME_REALISE,
)


def _stopped(name: str, sentence: str) -> ResultReason:
    return ResultReason(name, {Result.REFUSED: sentence})


_NEXT_RUN = " Nothing changed for it, and the next run tries again."

# What a scheduled update run reports. The server prints these without any controller, so
# each sentence says what the next run does instead of asking for a new review.
AUTOMATIC_REASONS: Final = (
    *(reason for reason in UPDATE_REASONS if reason.name == "automation_fence"),
    RUNTIME_REALISE,
    _stopped(
        "automatic_channel",
        "The server could not read the newest official builds." + _NEXT_RUN,
    ),
    _stopped(
        "automatic_space",
        "The server needs 2 GB of free disk space to look for updates. Nothing changed, and "
        "the next run tries again.",
    ),
    _stopped(
        "automatic_line",
        "The newest official build is from another release line, so it was not installed.",
    ),
    _stopped(
        "automatic_older",
        "The newest official build is older than the installed one, so it was not installed.",
    ),
    _stopped(
        "automatic_unlisted",
        "The newest build is not in the official release's own list, so it was not installed.",
    ),
    _stopped(
        "automatic_signature",
        "The build has no valid signature from the official Nix cache, so it was not installed.",
    ),
    _stopped(
        "automatic_check",
        "The new build did not pass its checks with this server's configuration, so no site "
        "used it.",
    ),
    _stopped(
        "automatic_unrecognised",
        "The installed build is not one Barectl recognizes, so it was not replaced.",
    ),
    _stopped(
        "automatic_other_php",
        "Its sites need another installed PHP version to keep serving during the update. Add "
        "a PHP version first.",
    ),
    _stopped(
        "automatic_site",
        "A site is incomplete or outside supported settings, so this was not updated. Repair "
        "the site first.",
    ),
    _stopped(
        "automatic_web_server",
        "The web server gave no answer before the update, so the server could not have checked "
        "the new version. Check that your sites answer." + _NEXT_RUN,
    ),
    _stopped("automatic_site_busy", "A site was being deployed." + _NEXT_RUN),
    _stopped(
        "automatic_changed",
        "The installed version changed while the run was downloading." + _NEXT_RUN,
    ),
    ResultReason(
        "automatic_rolled_back",
        {
            Result.PARTIAL: (
                "The update failed, so the server returned to the previous version and paused "
                "automatic updates. Read the run's journal on the server before you resume them."
            ),
        },
    ),
    ResultReason(
        "automatic_rollback_failed",
        {
            Result.PARTIAL: (
                "The update failed and the server could not return completely to the previous "
                "version, so sites may not answer. Automatic updates are paused. Check now that "
                "each site answers, and its PHP version."
            ),
        },
    ),
    ResultReason(
        "automatic_build_left",
        {
            Result.PARTIAL: (
                "The update failed, so the server returned to the previous version and paused "
                "automatic updates. Your sites use the previous version again, but the failed "
                "one could not be deleted from the server, and Revert can offer it later. Read "
                "the run's journal on the server before you resume them."
            ),
        },
    ),
)
