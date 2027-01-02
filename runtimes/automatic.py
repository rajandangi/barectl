"""Install newer runtime and tool builds of the same release line on a schedule (#623, #643).

docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md. One reviewed Shared
change agrees to every future build of the installed release lines, and publishes the
program the server then runs on its own timer. The run itself is
``runtimes/bodies/automatic.py``; the change is ``maintenance/change.py``.
"""

import importlib.resources
import json
import re
from dataclasses import replace
from datetime import date
from functools import cache
from typing import Final

from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell
from maintenance.change import ScheduleChange, SchedulePlan
from maintenance.program import Program, assemble
from maintenance.services import READ, unread_refusals

from . import update
from .bodies.reasons import AUTOMATIC_REASONS
from .presentation import PHP_ENTRIES, reviewed_label, runtime_label
from .signed import RECOGNIZED_LINES, TOOL_LINES
from .updates import SERVICE_ENTRIES, usage_by_entry

GROUP: Final = "runtimes"
SLUG: Final = "set_automatic_runtime_updates"
_BODIES: Final = importlib.resources.files("runtimes.bodies")
PROGRAM: Final[Program] = assemble(
    SLUG,
    "\n".join(
        _BODIES.joinpath(name).read_text() for name in ("automatic_tools.py", "automatic.py")
    ),
    base=update.BODY_SOURCE,
    imports=(
        "runtimes.bodies.automatic_tools",
        "runtimes.bodies.update",
        "runtimes.signed",
        "sites.bodies.admission",
        "sites.bodies.php_runtime",
        "sites.names",
    ),
)


_PINS: Final = json.loads(
    importlib.resources.files("runtimes").joinpath("catalog_pins.json").read_text()
)


@cache
def run_document() -> dict[str, object]:
    """What a scheduled run looks for: this release's channel and package names."""
    # An entry the newest revision does not offer is held at an earlier one.
    attributes = {
        entry: row["attribute"]
        for revision in _PINS["revisions"]
        for entry, row in revision["entries"].items()
    }
    return {
        "channel": _PINS["channel"],
        "entries": {entry: attributes[entry] for entry in sorted(RECOGNIZED_LINES)},
    }


def held_entries() -> frozenset[str]:
    """The tools this Barectl release keeps on an earlier release line than its channel's."""
    return frozenset(_PINS["held"])


def support_end(channel: str) -> date | None:
    """The last day a NixOS release gets security fixes.

    A release is supported for seven months: one from May until 31 December, one from November
    until 30 June. https://nixos.org/blog/announcements/2026/nixos-2611/ and
    https://nixos.org/blog/announcements/2025/nixos-2505/
    """
    match = re.fullmatch(r"nixos-([0-9]{2})\.(05|11)", channel)
    if match is None:
        return None
    year = 2000 + int(match.group(1))
    return date(year, 12, 31) if match.group(2) == "05" else date(year + 1, 6, 30)


def installed_entries(collected: CollectedSnapshot) -> dict[str, tuple[str, ...]]:
    """Every installed version a run can update, with the sites that use it.

    A tool that serves sites names every site, because its restart interrupts them.
    """
    usage = usage_by_entry(collected.sites.value)
    sites = tuple(sorted({row.identifier for row in collected.sites.value if row.identifier}))
    present = {row.entry for row in collected.runtimes if row.path}
    if collected.standing is not None:
        present |= {entry for entry, path in collected.standing.profiles if path}
    if any(row.profile for row in collected.backups.value):
        present.add("restic")
    return {
        entry: sites if entry in SERVICE_ENTRIES else usage.get(entry, ())
        for entry in sorted(present & set(RECOGNIZED_LINES))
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


def held_note(installed: dict[str, tuple[str, ...]]) -> str:
    """Why HAProxy waits while the release channel only has a later release line (#625)."""
    if "haproxy" not in installed or "haproxy" not in held_entries():
        return ""
    return (
        "The site proxy stays on version 3.3 for now and gets no automatic updates. The newer "
        "official builds are from another release line, which would stop existing sites. A later "
        "Barectl version will update it."
    )


def _named(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), *names[-1:])))


def _usage(entry: str, sites: tuple[str, ...]) -> str:
    if note := held_note({entry: sites}):
        return note
    if entry == "haproxy":
        return (
            "Each site has its own proxy, and they restart one after another. A site stops "
            f"answering for a moment while its proxy restarts: {', '.join(sites) or 'no site yet'}."
        )
    if entry == "caddy":
        return (
            "The web server restarts on its new version. Every site stops answering for a "
            f"moment: {', '.join(sites) or 'no site yet'}."
        )
    if entry in TOOL_LINES:
        return "No site stops answering."
    return "Used by " + ", ".join(sites) + "." if sites else "No site uses it."


def plan(installed: dict[str, tuple[str, ...]]) -> SchedulePlan:
    updated = [entry for entry in installed if entry not in held_entries()]
    versions = _named([reviewed_label(entry) for entry in updated])
    interrupting = [entry for entry in updated if entry in SERVICE_ENTRIES]
    details = [
        *(
            {"label": reviewed_label(entry), "value": _usage(entry, sites)}
            for entry, sites in installed.items()
        ),
        {
            "label": "What a run installs",
            "value": (
                "Only newer builds of the installed release lines, signed by the official Nix "
                "cache. It never moves a site or a tool to another release line and never "
                "installs an older version."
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
                "The server returns to the previous version, checks that every site works as "
                "it did before, and pauses automatic updates until an administrator resumes "
                "them."
            ),
        },
    ]
    if note := php_note(installed):
        details.append({"label": "PHP", "value": note})
    interruption = (
        f" When {_named([reviewed_label(entry) for entry in interrupting])} "
        f"{'are' if len(interrupting) > 1 else 'is'} updated, sites stop answering for a moment."
        if interrupting
        else ""
    )
    return SchedulePlan(
        effect_on=(
            f"The server installs newer builds of {versions} on its own, without another "
            f"review. Every site that uses one of them is included.{interruption}"
        ),
        effect_off=f"The server stops updating {versions or 'its runtimes and tools'} on its own.",
        sites=tuple(sorted({site for sites in installed.values() for site in sites})),
        details=tuple(details),
        refusals=() if updated else ("This server has no runtime or tool to update.",),
    )


def _unread(collected: CollectedSnapshot) -> tuple[str, ...]:
    """What can hide an installed version, or a site that uses one, from the review."""
    return (
        *(("PHP and Node.js versions",) if collected.runtime_warning else ()),
        *(("site backups",) if collected.backups.outcome not in READ else ()),
    )


def _plan(_shell: RemoteShell, collected: CollectedSnapshot) -> SchedulePlan:
    known = plan(installed_entries(collected))
    unread = unread_refusals(_unread(collected), "an update reaches")
    return replace(known, refusals=(*unread, *known.refusals))


SCHEDULE: Final = ScheduleChange(
    group=GROUP,
    slug=SLUG,
    label="Change automatic runtime and tool updates",
    setting="Automatic updates",
    intent_on="Update PHP, Node.js and the server's tools automatically on this server.",
    intent_off="Stop automatic runtime and tool updates on this server.",
    program=PROGRAM,
    run_document=run_document,
    plan=_plan,
    reasons=AUTOMATIC_REASONS,
    body_sources=("runtimes/bodies/automatic.py", "runtimes/bodies/automatic_tools.py"),
)
SET_AUTOMATIC_UPDATES: Final = SCHEDULE.kind()
