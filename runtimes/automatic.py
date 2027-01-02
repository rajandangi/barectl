"""Install newer PHP and Node.js builds of the same release line on a schedule (#623).

docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md. One reviewed Shared
change agrees to every future build of the installed release lines, and publishes the
program the server then runs on its own timer. The run itself is
``runtimes/bodies/automatic.py``.
"""

import base64
import gzip
import hashlib
import importlib.resources
import json
import re
import shlex
import zoneinfo
from dataclasses import dataclass
from functools import cache
from typing import Final

from automation.bodies.source import without_imports
from bootstrap.standing import Standing
from contract.version import VERSION as CONTRACT_VERSION
from discovery.models import ObservationOutcome
from discovery.ssh import RemoteShell
from maintenance import observation as maintenance_observation
from maintenance.convention import MAINTENANCE_KINDS, maintenance_calendar
from maintenance.observation import OFF, ON, OUTSIDE, PAUSED, ObservedMaintenance
from operations import apt, revert
from operations.consent import DeclaredEffect, Scope
from operations.engine import BodyContext, ChangeKind, NativeBody, ReviewDraft
from operations.inputs import InputShape, PreparationInputs
from operations.models import ChangeReview

from . import update
from .bodies.reasons import AUTOMATIC_REASONS
from .presentation import PHP_ENTRIES, runtime_label
from .signed import SIGNED_LINES
from .updates import usage_by_entry

GROUP: Final = "runtimes"
SLUG: Final = "set_automatic_runtime_updates"
LABEL: Final = "Change automatic PHP and Node.js updates"
STAGES: Final = ("preflight", "install", "verify")
OBSERVED_KEYS: Final = frozenset({*MAINTENANCE_KINDS, "timer_state"})
_OBSERVED_VALUE = re.compile(r"absent|[0-9a-f]{64}")
_TIMER_STATE = re.compile(r"[a-z-]{1,32}")

RUN_SOURCE: Final = without_imports(
    importlib.resources.files("runtimes.bodies")
    .joinpath("automatic.py")
    .read_text()
    .replace('REVERT_PROBE: str = ""', "REVERT_PROBE: str = " + repr(revert.refusal_step("exit 1")))
    .replace('APT_PROBE: str = ""', "APT_PROBE: str = " + repr(apt.PROCESS_PROBE))
    .replace(
        "RESULT_FIELDS: dict[str, object] = {}",
        "RESULT_FIELDS: dict[str, object] = "
        + repr({"change_kind": SLUG, "contract": CONTRACT_VERSION}),
    ),
    (
        "automation.bodies.units",
        "automation.convention",
        "maintenance.bodies.schedule",
        "maintenance.convention",
        "operations.bodies.mutation_lock",
        "runtimes.bodies.update",
        "runtimes.signed",
        "sites.bodies.common",
        "sites.bodies.php_runtime",
    ),
)
BODY_SOURCE: Final = "\n".join(
    (
        update.BODY_SOURCE,
        importlib.resources.files("operations.bodies").joinpath("mutation_lock.py").read_text(),
        RUN_SOURCE,
        # The timer passes its payload's path; a reviewed change passes its own document.
        "if sys.argv[2].startswith('/'):",
        "    run_schedule(sys.argv[2])",
        "else:",
        "    apply_schedule(",
        "        sys.argv[1], json.loads(gzip.decompress(base64.b64decode(sys.argv[2])))",
        "    )",
        "",
    )
)
BODY_BYTES: Final = (
    "#!/bin/sh\nexec python3 -c "
    + shlex.quote(
        "import base64,gzip,json,sys\nexec(gzip.decompress(base64.b64decode("
        + repr(base64.b64encode(gzip.compress(BODY_SOURCE.encode(), mtime=0)).decode())
        + ")))"
    )
    + ' "$0" "$@"'
).encode()
BODY_SHA256: Final = hashlib.sha256(BODY_BYTES).hexdigest()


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


def needs_review(observed: ObservedMaintenance) -> bool:
    """Whether another Barectl release set up this schedule, so its program is not this one's."""
    return observed.state in (ON, PAUSED) and (
        observed.script_sha256 != BODY_SHA256 or observed.run != run_document()
    )


def schedule_label(frequency: str, weekday: str, at: str, timezone: str) -> str:
    day = f"Every {WEEKDAY_LABELS[weekday]}" if frequency == "weekly" else "Every day"
    return f"{day} at {at} ({timezone})"


WEEKDAY_LABELS: Final = {
    "Mon": "Monday",
    "Tue": "Tuesday",
    "Wed": "Wednesday",
    "Thu": "Thursday",
    "Fri": "Friday",
    "Sat": "Saturday",
    "Sun": "Sunday",
}


@dataclass(frozen=True)
class AutomaticEvidence:
    standing: Standing | None
    schedule: ObservedMaintenance | None
    # Every installed version with the sites that use it.
    installed: dict[str, tuple[str, ...]]
    site_names: tuple[str, ...]
    sites_outcome: ObservationOutcome
    boot_id: str
    uptime_centiseconds: int | None
    # Whether the server's own time zone data knows the requested schedule.
    calendar_known: bool


def inspect(shell: RemoteShell, inputs: PreparationInputs) -> AutomaticEvidence:
    from discovery.observations import collect

    snapshot = collect(shell)
    profiles = update.read_profiles(shell)
    usage = usage_by_entry(snapshot.sites.value)
    rows = maintenance_observation.read(shell)
    return AutomaticEvidence(
        snapshot.standing.standing if snapshot.standing else None,
        next(row for row in rows if row.group == GROUP) if rows is not None else None,
        {
            row.entry: usage.get(row.entry, ())
            for row in snapshot.runtimes
            if row.path and row.entry in SIGNED_LINES
        },
        tuple(
            sorted(
                site.identifier
                for site in snapshot.sites.value
                if site.identifier and site.file.startswith("/etc/caddy/sites/")
            )
        ),
        snapshot.sites.outcome,
        profiles.boot if profiles else "",
        profiles.uptime if profiles else None,
        inputs.schedule_state == OFF
        or shell.run(
            shlex.join(
                [
                    "systemd-analyze",
                    "calendar",
                    maintenance_calendar(
                        inputs.frequency, inputs.weekday, inputs.at, inputs.timezone
                    ),
                ]
            )
        ).exit_status
        == 0,
    )


def _refusals(evidence: AutomaticEvidence, inputs: PreparationInputs) -> list[str]:
    refusals: list[str] = []
    if evidence.standing != Standing.TARGET_STACK:
        refusals.append("Set up and verify the host foundation before scheduling updates.")
    if evidence.sites_outcome != ObservationOutcome.OBSERVED:
        refusals.append("The server's site inventory could not be read.")
    if evidence.schedule is None:
        refusals.append("The server's update schedule could not be read.")
    elif evidence.schedule.state == OUTSIDE:
        refusals.append(
            f"{evidence.schedule.problem} Resolve it through ordinary administration, then "
            "check the server again."
        )
    if not evidence.calendar_known:
        refusals.append(
            f"The server does not know the time zone {inputs.timezone}. Choose another one."
        )
    if inputs.schedule_state == ON and not evidence.installed:
        refusals.append("This server has no PHP or Node.js version to update.")
    return refusals


def php_note(installed: dict[str, tuple[str, ...]]) -> str:
    """Why PHP waits on a server with one PHP version, or nothing."""
    present = [entry for entry in PHP_ENTRIES if entry in installed]
    if len(present) != 1 or not installed[present[0]]:
        return ""
    return (
        f"{runtime_label(present[0])} is not updated while it is the only PHP version: its sites "
        "need another one to keep serving during the switch. Add another PHP version first."
    )


def _details(
    evidence: AutomaticEvidence, inputs: PreparationInputs, current: ObservedMaintenance
) -> list[dict[str, str]]:
    before = (
        "Off"
        if current.state == OFF
        else schedule_label(current.frequency, current.weekday, current.at, current.timezone)
        + (" — paused" if current.state == PAUSED else "")
    )
    if inputs.schedule_state == OFF:
        return [{"label": "Automatic updates", "value": f"{before} → Off"}]
    after = schedule_label(inputs.frequency, inputs.weekday, inputs.at, inputs.timezone)
    rows = [
        {"label": "Automatic updates", "value": f"{before} → {after}"},
        *(
            {
                "label": runtime_label(entry),
                "value": "Used by " + ", ".join(sites) + "." if sites else "No site uses it.",
            }
            for entry, sites in sorted(evidence.installed.items())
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
        {
            "label": "Clock changes",
            "value": (
                "A time the clock skips does not run that day. A time the clock repeats runs once."
            ),
        },
    ]
    if note := php_note(evidence.installed):
        rows.append({"label": "PHP", "value": note})
    return rows


def review(evidence: object, inputs: PreparationInputs) -> ReviewDraft:
    if not isinstance(evidence, AutomaticEvidence):
        raise ValueError("An update schedule needs native evidence.")
    refusals = _refusals(evidence, inputs)
    current = evidence.schedule or ObservedMaintenance(GROUP)
    turning_on = inputs.schedule_state == ON
    unchanged = not refusals and (
        (
            current.state == ON
            and not needs_review(current)
            and (current.frequency, current.weekday, current.at, current.timezone)
            == (inputs.frequency, inputs.weekday, inputs.at, inputs.timezone)
        )
        if turning_on
        else current.state == OFF
    )
    used = tuple(sorted({site for sites in evidence.installed.values() for site in sites}))
    document: dict[str, object] = {
        "version": 1,
        "body_sha256": BODY_SHA256,
        "group": GROUP,
        "state": inputs.schedule_state,
        "frequency": inputs.frequency,
        "weekday": inputs.weekday,
        "at": inputs.at,
        "timezone": inputs.timezone,
        "observed": dict(current.observed),
        "details": _details(evidence, inputs, current) if not refusals else [],
    }
    if unchanged:
        document["note"] = (
            "Automatic updates already follow this schedule."
            if turning_on
            else "Automatic updates are already off."
        )
    versions = ", ".join(runtime_label(entry) for entry in sorted(evidence.installed))
    return ReviewDraft(
        kind=SLUG,
        intent=(
            "Update PHP and Node.js automatically on this server."
            if turning_on
            else "Stop automatic PHP and Node.js updates on this server."
        ),
        effects=()
        if refusals or unchanged
        else (
            DeclaredEffect(
                Scope.SHARED,
                (
                    f"The server installs newer builds of {versions} on its own, "
                    "without another review. Every site that uses one of them is included."
                    if turning_on
                    else f"The server stops updating {versions or 'PHP and Node.js'} on its own."
                ),
                used,
            ),
        ),
        stages=STAGES,
        postconditions=(
            (
                "The server's own timer runs at the reviewed time, with the dashboard closed.",
                "A missed run is not made up later.",
            )
            if turning_on
            else ("The timer and everything it ran are removed from the server.",)
        ),
        refusals=tuple(refusals),
        boot_id=evidence.boot_id,
        uptime_centiseconds=evidence.uptime_centiseconds,
        document=document,
        current_sites=evidence.site_names,
        sites_read=update.SITE_FILES,
    )


def decode(document: dict[str, object]) -> dict[str, object]:
    """The closed document the body applies, or ``ValueError``."""
    state, observed = document.get("state"), document.get("observed")
    values = {key: str(document.get(key)) for key in ("frequency", "weekday", "at", "timezone")}
    if (
        document.get("version") != 1
        or document.get("body_sha256") != BODY_SHA256
        or document.get("group") != GROUP
        or state not in (ON, OFF)
        or not isinstance(observed, dict)
        or set(observed) != OBSERVED_KEYS
        or not all(
            isinstance(value, str)
            and (_TIMER_STATE if key == "timer_state" else _OBSERVED_VALUE).fullmatch(value)
            for key, value in observed.items()
        )
    ):
        raise ValueError("The update schedule review is not a valid selection.")
    if state == ON:
        maintenance_calendar(**values)
        if values["timezone"] not in zoneinfo.available_timezones():
            raise ValueError("The update schedule review names an unknown time zone.")
    elif any(values.values()):
        raise ValueError("The update schedule review is not a valid selection.")
    return {"group": GROUP, "state": state, **values, "observed": observed, "run": run_document()}


def body(document: dict[str, object], context: BodyContext) -> NativeBody:
    encoded = base64.b64encode(
        gzip.compress(json.dumps(decode(document)).encode(), mtime=0)
    ).decode()
    return NativeBody(BODY_BYTES, (encoded,))


def verify(shell: RemoteShell, stored: ChangeReview) -> bool | None:
    wanted = decode(stored.document)
    rows = maintenance_observation.read(shell)
    if rows is None:
        return None
    found = next(row for row in rows if row.group == GROUP)
    if wanted["state"] == OFF:
        return found.state == OFF
    return (
        found.state == ON
        and not needs_review(found)
        and found.next_us > 0
        and (found.frequency, found.weekday, found.at, found.timezone)
        == tuple(wanted[key] for key in ("frequency", "weekday", "at", "timezone"))
    )


SET_AUTOMATIC_UPDATES: Final = ChangeKind(
    slug=SLUG,
    label=LABEL,
    inspect=inspect,
    review=review,
    body=body,
    verify=verify,
    refresh_discovery=True,
    input_shape=InputShape.MAINTENANCE_SCHEDULE,
    reasons=AUTOMATIC_REASONS,
    body_sources=("maintenance/bodies/schedule.py", "runtimes/bodies/automatic.py"),
)
