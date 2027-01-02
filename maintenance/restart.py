"""Restart the server on a schedule when Ubuntu needs it (#641).

docs/security.md#automatic-restart. The run is ``maintenance/bodies/restart.py``; the change is
``maintenance/change.py``. A restart an operator asks for now is ``security/restart.py``.
"""

import importlib.resources
from typing import Final

from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell
from sites.recognition import target_sites

from .bodies.restart_reasons import RESTART_RUN_REASONS
from .change import ScheduleChange, SchedulePlan
from .panel import Schedule
from .program import Program, assemble
from .services import stopped_services, unread_refusals, unread_services

GROUP: Final = "restart"
SLUG: Final = "set_automatic_restart"
PROGRAM: Final[Program] = assemble(
    SLUG, importlib.resources.files("maintenance.bodies").joinpath("restart.py").read_text()
)


def run_document() -> dict[str, object]:
    """A restart has nothing to choose."""
    return {}


def plan(collected: CollectedSnapshot) -> SchedulePlan:
    sites = tuple(sorted(site.identifier for site in target_sites(collected)))
    details = (
        {
            "label": "When it restarts",
            "value": (
                "Only when Ubuntu has asked for a restart, for example after a kernel update. "
                "Otherwise the server keeps running."
            ),
        },
        {
            "label": "Affected sites",
            "value": f"{', '.join(sites) or 'None yet'}. Sites added later are included.",
        },
        {"label": "Services that stop and start", "value": stopped_services(collected, sites)},
        {
            "label": "Scheduled tasks and queue workers",
            "value": (
                "They stop with the server and start again after it returns. Work that is "
                "running at that moment may be interrupted."
            ),
        },
        {
            "label": "Expected downtime",
            "value": "Usually under a minute; a large or busy server can take longer.",
        },
        {
            "label": "When it waits for the next time",
            "value": (
                "While a Barectl change, a firewall or sign-in change that is not confirmed, a "
                "site backup, copy, check or cleanup, or a package installation is running. "
                "Jobs shows the reason."
            ),
        },
        {
            "label": "After a restart",
            "value": (
                "Nobody checks that the server and its sites came back until Barectl next "
                "checks the server. If it does not return, use your server provider's console."
            ),
        },
    )
    return SchedulePlan(
        effect_on=(
            "The server restarts on its own at the chosen time when Ubuntu needs it, without "
            "another review. Sites, scheduled tasks and queue workers stop and start again."
        ),
        effect_off=(
            "The server stops restarting on its own. A restart Ubuntu needs then waits for you."
        ),
        sites=sites,
        details=details,
        refusals=unread_refusals(unread_services(collected), "a restart interrupts"),
    )


def _plan(_shell: RemoteShell, collected: CollectedSnapshot) -> SchedulePlan:
    return plan(collected)


SCHEDULE: Final = ScheduleChange(
    group=GROUP,
    slug=SLUG,
    label="Change automatic restart",
    setting="Automatic restart",
    intent_on="Restart this server automatically when Ubuntu needs it.",
    intent_off="Stop restarting this server automatically.",
    program=PROGRAM,
    run_document=run_document,
    plan=_plan,
    reasons=RESTART_RUN_REASONS,
    body_sources=("maintenance/bodies/restart.py",),
)
SET_AUTOMATIC_RESTART: Final = SCHEDULE.kind()
AUTOMATIC_RESTART: Final = Schedule(
    group=GROUP,
    slug=SLUG,
    title="Automatic restart",
    intro=(
        "Some Ubuntu updates take effect only after a restart. The server restarts at this time "
        "only when one is needed. Your sites are unavailable until it returns, usually in under "
        "a minute."
    ),
    setting="automatic restart",
    needs_review=SCHEDULE.needs_review,
)
