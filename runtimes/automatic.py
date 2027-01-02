"""Install newer PHP and Node.js builds of the same release line on a schedule (#623).

docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md. One reviewed Shared
change agrees to every future build of the installed release lines, and publishes the
program the server then runs on its own timer. The run itself is
``runtimes/bodies/automatic.py``; the change is ``maintenance/change.py``.
"""

import importlib.resources
import json
from functools import cache
from typing import Final

from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell
from maintenance.change import ScheduleChange, SchedulePlan
from maintenance.program import Program, assemble

from . import update
from .bodies.reasons import AUTOMATIC_REASONS
from .presentation import PHP_ENTRIES, runtime_label
from .signed import SIGNED_LINES
from .updates import usage_by_entry

GROUP: Final = "runtimes"
SLUG: Final = "set_automatic_runtime_updates"
PROGRAM: Final[Program] = assemble(
    SLUG,
    importlib.resources.files("runtimes.bodies").joinpath("automatic.py").read_text(),
    base=update.BODY_SOURCE,
    imports=("runtimes.bodies.update", "runtimes.signed", "sites.bodies.php_runtime"),
)


@cache
def run_document() -> dict[str, object]:
    """What a scheduled run looks for: this release's channel and package names."""
    pins = json.loads(
        importlib.resources.files("runtimes").joinpath("catalog_pins.json").read_text()
    )
    entries = pins["revisions"][-1]["entries"]
    return {
        "channel": pins["channel"],
        "entries": {entry: entries[entry]["attribute"] for entry in sorted(SIGNED_LINES)},
    }


def installed_sites(collected: CollectedSnapshot) -> dict[str, tuple[str, ...]]:
    """Every installed version a run can update, with the sites that use it."""
    usage = usage_by_entry(collected.sites.value)
    return {
        row.entry: usage.get(row.entry, ())
        for row in collected.runtimes
        if row.path and row.entry in SIGNED_LINES
    }


def php_note(installed: dict[str, tuple[str, ...]]) -> str:
    """Why PHP waits on a server with one PHP version, or nothing."""
    present = [entry for entry in PHP_ENTRIES if entry in installed]
    if len(present) != 1 or not installed[present[0]]:
        return ""
    return (
        f"{runtime_label(present[0])} is not updated while it is the only PHP version: its sites "
        "need another one to keep serving during the switch. Add another PHP version first."
    )


def plan(installed: dict[str, tuple[str, ...]]) -> SchedulePlan:
    versions = ", ".join(runtime_label(entry) for entry in sorted(installed))
    details = [
        *(
            {
                "label": runtime_label(entry),
                "value": "Used by " + ", ".join(sites) + "." if sites else "No site uses it.",
            }
            for entry, sites in sorted(installed.items())
        ),
        {
            "label": "What a run installs",
            "value": (
                "Only newer builds of the installed release lines, signed by the official Nix "
                "cache. It never moves a site to another release line and never installs an "
                "older version."
            ),
        },
        {
            "label": "While PHP is updated",
            "value": (
                "Each site moves to the other installed PHP version and back. It keeps "
                "answering requests, and its scheduled tasks and queue workers pause for the "
                "move. Sites added later are included."
            ),
        },
        {
            "label": "If an update fails",
            "value": (
                "The server returns every site to the previous version and pauses automatic "
                "updates until an administrator resumes them."
            ),
        },
    ]
    if note := php_note(installed):
        details.append({"label": "PHP", "value": note})
    return SchedulePlan(
        effect_on=(
            f"The server installs newer builds of {versions} on its own, "
            "without another review. Every site that uses one of them is included."
        ),
        effect_off=f"The server stops updating {versions or 'PHP and Node.js'} on its own.",
        sites=tuple(sorted({site for sites in installed.values() for site in sites})),
        details=tuple(details),
        refusals=() if installed else ("This server has no PHP or Node.js version to update.",),
    )


def _plan(_shell: RemoteShell, collected: CollectedSnapshot) -> SchedulePlan:
    return plan(installed_sites(collected))


SCHEDULE: Final = ScheduleChange(
    group=GROUP,
    slug=SLUG,
    label="Change automatic PHP and Node.js updates",
    setting="Automatic updates",
    intent_on="Update PHP and Node.js automatically on this server.",
    intent_off="Stop automatic PHP and Node.js updates on this server.",
    program=PROGRAM,
    run_document=run_document,
    plan=_plan,
    reasons=AUTOMATIC_REASONS,
    body_sources=("runtimes/bodies/automatic.py",),
)
SET_AUTOMATIC_UPDATES: Final = SCHEDULE.kind()
