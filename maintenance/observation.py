"""Recognize a server's own maintenance schedules from native evidence (#623, ADR 0045)."""

import hashlib
import json
import re
import shlex
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import Final

from automation.convention import directives_map
from discovery.root_read import run_root
from discovery.ssh import RemoteShell
from operations.models import Result

from .convention import (
    MAINTENANCE_GROUPS,
    MAINTENANCE_KINDS,
    UPDATE_FIELDS,
    maintenance_calendar,
    maintenance_payload,
    maintenance_unit,
    maintenance_unit_text,
    schedule_file,
)
from .source import OBSERVE_SOURCE

OFF: Final = "off"
ON: Final = "on"
PAUSED: Final = "paused"
OUTSIDE: Final = "outside"
READ_COMMAND: Final = shlex.join(["python3", "-c", OBSERVE_SOURCE])
# A scheduled restart reports this just before it asks for the restart (bodies/restart.py).
RESTART_REQUESTED: Final = "restart_requested"
OUTSIDE_PROBLEM: Final = "The schedule on the server is outside supported settings."


def outside_step(group: str) -> str:
    """What an administrator does on the server before the schedule can be set here again."""
    files = " ".join(schedule_file(group, kind) for kind in MAINTENANCE_KINDS)
    return (
        "An administrator can remove it on the server with sudo systemctl disable --now "
        f"{maintenance_unit(group, 'timer')} and then sudo rm -f {files}. Check the server again "
        "after that, then turn it on here."
    )


_RESULTS: Final = frozenset({Result.SUCCEEDED.value, Result.REFUSED.value, Result.PARTIAL.value})
_WORD = re.compile(r"[a-z][a-z0-9_]{0,63}")
# An entry can be named as its package is, such as wp-cli.
_ENTRY = re.compile(r"[a-z][a-z0-9_]{0,31}(?:-[a-z0-9_]{1,31}){0,2}")
_VERSION = re.compile(r"[0-9A-Za-z.+_-]{0,40}")
_SITE = re.compile(r"[a-z][a-z0-9]{2,23}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class UpdateResult:
    """What one run did with one installed version."""

    entry: str
    from_version: str
    to_version: str
    outcome: str
    reason: str
    # Sites that answered neither before this update nor after it.
    failing: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunResult:
    """A schedule's newest run. An empty outcome means it stopped without a result."""

    at_us: int
    outcome: str = ""
    reason: str = ""
    sites: tuple[str, ...] = ()
    updates: tuple[UpdateResult, ...] = ()
    # Whether the server has stayed up since this run.
    this_boot: bool = False

    @property
    def at(self) -> datetime | None:
        return moment(self.at_us)


@dataclass(frozen=True)
class ObservedMaintenance:
    """One group's schedule as the server holds it now."""

    group: str
    state: str = OFF
    problem: str = ""
    frequency: str = ""
    weekday: str = ""
    at: str = ""
    timezone: str = ""
    next_us: int = 0
    running: bool = False
    # What the schedule runs; another Barectl release may have installed another program.
    script_sha256: str = ""
    run: dict[str, object] = field(default_factory=dict)
    # The chosen options of a group that offers them.
    selected: tuple[str, ...] = ()
    last: RunResult | None = None
    # Each file's digest and the timer's state, as a change compares them before it writes.
    observed: dict[str, str] = field(default_factory=dict)

    @property
    def next_at(self) -> datetime | None:
        return moment(self.next_us)

    def document(self) -> dict[str, object]:
        return asdict(self)


def moment(microseconds: int) -> datetime | None:
    if microseconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(microseconds / 1_000_000, tz=UTC)
    except OverflowError, OSError, ValueError:
        return None


def from_document(value: dict[str, object]) -> ObservedMaintenance:
    """Read back what ``ObservedMaintenance.document`` stored."""
    fields = dict(value)
    selected = fields["selected"]
    fields["selected"] = tuple(selected) if isinstance(selected, list) else ()
    last = fields.get("last")
    if isinstance(last, dict):
        fields["last"] = RunResult(
            **{
                **last,
                "sites": tuple(last["sites"]),
                "updates": tuple(
                    UpdateResult(**{**row, "failing": tuple(row.get("failing", ()))})
                    for row in last["updates"]
                ),
            }
        )
    return ObservedMaintenance(**fields)  # type: ignore[arg-type]


def read(shell: RemoteShell) -> tuple[ObservedMaintenance, ...] | None:
    result = run_root(shell, READ_COMMAND)
    if result.exit_status or result.truncated:
        return None
    try:
        value: object = json.loads(result.stdout)
        if not isinstance(value, dict) or set(value) != set(MAINTENANCE_GROUPS):
            return None
        return tuple(project(group, value[group]) for group in MAINTENANCE_GROUPS)
    except ValueError, KeyError, TypeError:
        return None


def project(group: str, row: dict[str, object]) -> ObservedMaintenance:
    """Judge one group's files by the fixed form; anything else is outside supported settings."""
    texts = {kind: row[kind] for kind in ("service", "timer", "payload")}
    script = row["script_sha256"]
    timer, service = row["timer_show"], row["service_show"]
    if (
        not all(text is None or isinstance(text, str) for text in texts.values())
        or not (script is None or (isinstance(script, str) and _DIGEST.fullmatch(script)))
        or not isinstance(timer, dict)
        or not isinstance(service, dict)
    ):
        raise ValueError("The maintenance read is not in its own form.")
    last = run_result(row["last"])
    observed = {
        kind: "absent" if text is None else hashlib.sha256(str(text).encode()).hexdigest()
        for kind, text in texts.items()
    }
    observed["script"] = str(script or "absent")
    observed["timer_state"] = str(timer["UnitFileState"]) or "absent"
    running = service["ActiveState"] in ("activating", "deactivating")
    if script is None and not any(text is not None for text in texts.values()):
        return ObservedMaintenance(group, running=running, last=last, observed=observed)
    outside = ObservedMaintenance(
        group, OUTSIDE, OUTSIDE_PROBLEM, running=running, last=last, observed=observed
    )
    try:
        payload: object = json.loads(str(texts["payload"]))
        if not isinstance(payload, dict) or not isinstance(payload["run"], dict):
            return outside
        frequency, weekday, at, timezone = (
            str(payload[key]) for key in ("frequency", "weekday", "at", "timezone")
        )
        expression = maintenance_calendar(frequency, weekday, at, timezone)
        expected = maintenance_payload(group, frequency, weekday, at, timezone, payload["run"])
    except ValueError, KeyError:
        return outside
    if (
        script is None
        or texts["payload"] != expected
        or any(
            directives_map(str(texts[kind] or ""))
            != directives_map(maintenance_unit_text(group, kind, expression))
            for kind in ("service", "timer")
        )
    ):
        return outside
    on = timer["UnitFileState"] == "enabled" and timer["ActiveState"] == "active"
    return ObservedMaintenance(
        group,
        ON if on else PAUSED,
        frequency=frequency,
        weekday=weekday,
        at=at,
        timezone=timezone,
        next_us=unix_us(timer["NextElapseUSecRealtime"]) if on else 0,
        running=running,
        script_sha256=script,
        run=payload["run"],
        last=last,
        observed=observed,
    )


def unix_us(value: object) -> int:
    """A moment as ``systemctl show --timestamp=unix`` prints it, in microseconds."""
    text = str(value).removeprefix("@")
    return int(text) * 1_000_000 if text.isdigit() and len(text) <= 12 else 0


def run_result(value: object) -> RunResult | None:
    """The newest run. A result line that is not in the fixed form is shown as no result."""
    if not isinstance(value, dict):
        return None
    at = value["at_us"]
    at_us = at if type(at) is int and 0 <= at <= 10**17 else 0
    this_boot = value["this_boot"] is True
    unknown = RunResult(at_us, this_boot=this_boot)
    *scalars, failing = UPDATE_FIELDS
    try:
        line = json.loads(str(value["result"]))
        updates = tuple(
            UpdateResult(*(*(row[name] for name in scalars), tuple(row.get(failing, ()))))
            for row in line["updates"]
        )
        found = RunResult(
            at_us, line["class"], line.get("reason", ""), tuple(line["sites"]), updates, this_boot
        )
    except ValueError, KeyError, TypeError, AttributeError:
        return unknown
    valid = (
        found.outcome in _RESULTS
        and (found.reason == "" or _matches(_WORD, found.reason))
        and len(updates) <= 16
        and all(_matches(_SITE, site) for site in found.sites)
        and all(
            _matches(_ENTRY, row.entry)
            and _matches(_VERSION, row.from_version)
            and _matches(_VERSION, row.to_version)
            and row.outcome in ("", *_RESULTS)
            and (row.reason == "" or _matches(_WORD, row.reason))
            and all(_matches(_SITE, site) for site in row.failing)
            for row in updates
        )
    )
    if not valid:
        return unknown
    if found.reason == RESTART_REQUESTED and this_boot:
        # The server has stayed up since it was asked to restart.
        return replace(found, outcome=Result.PARTIAL.value)
    return found


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None
