"""Restart the server on a schedule when Ubuntu needs it (#641).

docs/security.md#automatic-restart. The run is ``maintenance/bodies/restart.py``; the change is
``maintenance/change.py``. A restart an operator asks for now is ``security/restart.py``.
"""

import importlib.resources
from typing import Final

from databases.observation import installed_engines, specs
from discovery.models import ObservationOutcome, WebStackComponent
from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell
from sites.recognition import target_sites

from .bodies.restart_reasons import RESTART_RUN_REASONS
from .change import ScheduleChange, SchedulePlan
from .panel import Schedule
from .program import Program, assemble

GROUP: Final = "restart"
SLUG: Final = "set_automatic_restart"
PROGRAM: Final[Program] = assemble(
    SLUG, importlib.resources.files("maintenance.bodies").joinpath("restart.py").read_text()
)


def run_document() -> dict[str, object]:
    """A restart has nothing to choose."""
    return {}


def _services(collected: CollectedSnapshot, sites: tuple[str, ...]) -> str:
    caches = sorted(row.identifier for row in collected.cache.value if row.state != "off")
    return "\n".join(
        (
            "Web server",
            *(("The web serving and PHP of every site",) if sites else ()),
            *(engine.label for engine in installed_engines(collected)),
            *(f"Object cache for {site}" for site in caches),
        )
    )


def _unread(collected: CollectedSnapshot) -> tuple[str, ...]:
    """What may run on the server without this review being able to name it."""
    readable = (ObservationOutcome.OBSERVED, ObservationOutcome.ABSENT)
    packages = {row.component: row.package.outcome for row in collected.components}
    # Without the Valkey package there is no cache to name, whatever its own read says.
    no_valkey = packages.get(WebStackComponent.VALKEY) == ObservationOutcome.ABSENT
    caches_read = no_valkey or collected.cache.outcome in readable
    return (
        *(spec.label for spec in specs().values() if packages.get(spec.component) not in readable),
        *(() if caches_read else ("object caches",)),
    )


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
        {"label": "Services that stop and start", "value": _services(collected, sites)},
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
        refusals=tuple(
            f"The server's {name} could not be read, so this review cannot name everything a "
            "restart interrupts. Check the server again, then prepare a new review."
            for name in _unread(collected)
        ),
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
