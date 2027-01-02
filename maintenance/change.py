"""The one reviewed change that sets a group's schedule (#640).

docs/adr/0046-run-scheduled-maintenance-in-one-order.md. A group supplies its words, its
program and what the schedule would reach on this server. The review, the closed document, the
two-controller check and the verification are the same for every group.
"""

import base64
import gzip
import json
import re
import shlex
import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from bootstrap.standing import Standing
from discovery.models import ObservationOutcome
from discovery.root_read import run_root
from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell
from operations import native
from operations.consent import DeclaredEffect, Scope
from operations.engine import BodyContext, ChangeKind, NativeBody, ReviewDraft
from operations.inputs import InputShape, PreparationInputs
from operations.models import ChangeReview
from operations.reasons import ResultReason
from sites.observation import SITE_IDENTIFIERS_COMMAND

from . import observation
from .bodies.reasons import SCHEDULE_BODIES, SCHEDULE_REASONS
from .convention import MAINTENANCE_KINDS, maintenance_calendar
from .observation import OFF, ON, OUTSIDE, PAUSED, ObservedMaintenance
from .program import Program

STAGES: Final = ("preflight", "install", "verify")
TIMING: Final = ("frequency", "weekday", "at", "timezone")
OBSERVED_KEYS: Final = frozenset({*MAINTENANCE_KINDS, "timer_state"})
SITES_UNREAD: Final = "The server's site inventory could not be read."
WEEKDAY_LABELS: Final = {
    "Mon": "Monday",
    "Tue": "Tuesday",
    "Wed": "Wednesday",
    "Thu": "Thursday",
    "Fri": "Friday",
    "Sat": "Saturday",
    "Sun": "Sunday",
}
CLOCK_CHANGES: Final = {
    "label": "Clock changes",
    "value": "A time the clock skips does not run that day. A time the clock repeats runs once.",
}
_OBSERVED_VALUE = re.compile(r"absent|[0-9a-f]{64}")
_TIMER_STATE = re.compile(r"[a-z-]{1,32}")
_BOOT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_BOOT_COMMAND: Final = "sh -c " + shlex.quote(
    "; ".join(
        [
            *native.read_lock_steps(),
            "cat /proc/sys/kernel/random/boot_id",
            "cut -d' ' -f1 /proc/uptime | tr -d .",
        ]
    )
)


@dataclass(frozen=True)
class SchedulePlan:
    """What a group's schedule would reach on one server, as its review states it."""

    effect_on: str
    effect_off: str
    sites: tuple[str, ...] = ()
    details: tuple[dict[str, str], ...] = ()
    # Why it cannot be turned on; turning it off stays possible.
    refusals: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScheduleEvidence:
    standing: Standing | None
    schedule: ObservedMaintenance | None
    plan: SchedulePlan
    site_names: tuple[str, ...]
    sites_outcome: ObservationOutcome
    boot_id: str
    uptime_centiseconds: int | None
    # Whether the server's own time zone data knows the requested schedule.
    calendar_known: bool


def schedule_label(frequency: str, weekday: str, at: str, timezone: str) -> str:
    day = f"Every {WEEKDAY_LABELS[weekday]}" if frequency == "weekly" else "Every day"
    return f"{day} at {at} ({timezone})"


def unknown_zone(timezone: str) -> str:
    """Why a schedule cannot use a zone the server does not have."""
    return f"The server does not know the time zone {timezone}. Choose another one."


def local_time(at: datetime | None, timezone: str) -> str:
    """A run as the schedule's own time zone reads it."""
    if at is None or not timezone:
        return ""
    try:
        zone = zoneinfo.ZoneInfo(timezone)
    except OSError, ValueError:
        return ""
    return f"{at.astimezone(zone):%Y-%m-%d %H:%M} {timezone}"


def calendar_known(shell: RemoteShell, inputs: PreparationInputs) -> bool:
    if inputs.schedule_state == OFF:
        return True
    expression = maintenance_calendar(inputs.frequency, inputs.weekday, inputs.at, inputs.timezone)
    command = shlex.join(["systemd-analyze", "calendar", expression])
    return shell.run(command).exit_status == 0


def _boot(shell: RemoteShell) -> tuple[str, int | None]:
    result = run_root(shell, _BOOT_COMMAND)
    lines = result.stdout.split()
    if (
        result.exit_status
        or len(lines) != 2
        or not _BOOT.fullmatch(lines[0])
        or not lines[1].isdecimal()
    ):
        return "", None
    return lines[0], int(lines[1])


@dataclass(frozen=True)
class ScheduleChange:
    """One group's schedule change. ``kind`` is what the engine runs."""

    group: str
    slug: str
    label: str
    # The setting's name in a review's details, such as "Automatic updates".
    setting: str
    intent_on: str
    intent_off: str
    program: Program
    # What the run is allowed to do; the reviewed payload carries it.
    run_document: Callable[[], dict[str, object]]
    plan: Callable[[RemoteShell, CollectedSnapshot], SchedulePlan]
    reasons: tuple[ResultReason, ...] = ()
    body_sources: tuple[str, ...] = ()

    def kind(self) -> ChangeKind:
        return ChangeKind(
            slug=self.slug,
            label=self.label,
            inspect=self.inspect,
            review=self.review,
            body=self.body,
            verify=self.verify,
            refresh_discovery=True,
            input_shape=InputShape.MAINTENANCE_SCHEDULE,
            reasons=(*SCHEDULE_REASONS, *self.reasons),
            body_sources=(*SCHEDULE_BODIES, *self.body_sources),
        )

    def needs_review(self, observed: ObservedMaintenance) -> bool:
        """Whether another Barectl release set up this schedule with another program."""
        return observed.state in (ON, PAUSED) and (
            observed.script_sha256 != self.program.sha256 or observed.run != self.run_document()
        )

    def _row(self, shell: RemoteShell) -> ObservedMaintenance | None:
        rows = observation.read(shell)
        return next(row for row in rows if row.group == self.group) if rows is not None else None

    def inspect(self, shell: RemoteShell, inputs: PreparationInputs) -> ScheduleEvidence:
        from discovery.observations import collect

        snapshot = collect(shell)
        boot_id, uptime = _boot(shell)
        return ScheduleEvidence(
            snapshot.standing.standing if snapshot.standing else None,
            self._row(shell),
            self.plan(shell, snapshot),
            tuple(
                sorted(
                    site.identifier
                    for site in snapshot.sites.value
                    if site.identifier and site.file.startswith("/etc/caddy/sites/")
                )
            ),
            snapshot.sites.outcome,
            boot_id,
            uptime,
            calendar_known(shell, inputs),
        )

    def review(self, evidence: object, inputs: PreparationInputs) -> ReviewDraft:
        if not isinstance(evidence, ScheduleEvidence):
            raise ValueError("A schedule needs native evidence.")
        turning_on = inputs.schedule_state == ON
        refusals = _refusals(evidence, inputs)
        current = evidence.schedule or ObservedMaintenance(self.group)
        unchanged = not refusals and self._in_place(current, inputs)
        document: dict[str, object] = {
            "version": 1,
            "body_sha256": self.program.sha256,
            "group": self.group,
            "state": inputs.schedule_state,
            **_timing(inputs),
            "observed": dict(current.observed),
            "details": [] if refusals else self._details(evidence.plan, inputs, current),
        }
        if unchanged:
            document["note"] = (
                "This schedule is already in place."
                if turning_on
                else "This schedule is already off."
            )
        effect = evidence.plan.effect_on if turning_on else evidence.plan.effect_off
        return ReviewDraft(
            kind=self.slug,
            intent=self.intent_on if turning_on else self.intent_off,
            effects=()
            if refusals or unchanged
            else (DeclaredEffect(Scope.SHARED, effect, evidence.plan.sites),),
            stages=STAGES,
            postconditions=(
                "The server's own timer runs at the reviewed time, with the dashboard closed.",
                "A missed run is not made up later.",
            )
            if turning_on
            else ("The timer and everything it ran are removed from the server.",),
            refusals=refusals,
            boot_id=evidence.boot_id,
            uptime_centiseconds=evidence.uptime_centiseconds,
            document=document,
            current_sites=evidence.site_names,
            sites_read=SITE_IDENTIFIERS_COMMAND,
        )

    def _in_place(self, current: ObservedMaintenance, inputs: PreparationInputs) -> bool:
        if inputs.schedule_state == OFF:
            return current.state == OFF
        return (
            current.state == ON
            and not self.needs_review(current)
            and _timing(current) == _timing(inputs)
        )

    def _details(
        self, plan: SchedulePlan, inputs: PreparationInputs, current: ObservedMaintenance
    ) -> list[dict[str, str]]:
        before = "Off" if current.state == OFF else schedule_label(**_timing(current))
        if current.state == PAUSED:
            before += " — paused"
        if inputs.schedule_state == OFF:
            return [{"label": self.setting, "value": f"{before} → Off"}]
        after = schedule_label(**_timing(inputs))
        return [
            {"label": self.setting, "value": f"{before} → {after}"},
            *plan.details,
            dict(CLOCK_CHANGES),
        ]

    def decode(self, document: dict[str, object]) -> dict[str, object]:
        """The closed document the body applies, or ``ValueError``."""
        state, observed = document.get("state"), document.get("observed")
        values = {key: str(document.get(key)) for key in TIMING}
        if (
            document.get("version") != 1
            or document.get("body_sha256") != self.program.sha256
            or document.get("group") != self.group
            or state not in (ON, OFF)
            or not isinstance(observed, dict)
            or set(observed) != OBSERVED_KEYS
            or not all(
                isinstance(value, str)
                and (_TIMER_STATE if key == "timer_state" else _OBSERVED_VALUE).fullmatch(value)
                for key, value in observed.items()
            )
        ):
            raise ValueError("The schedule review is not a valid selection.")
        if state == ON:
            maintenance_calendar(**values)
            if values["timezone"] not in zoneinfo.available_timezones():
                raise ValueError("The schedule review names an unknown time zone.")
        elif any(values.values()):
            raise ValueError("The schedule review is not a valid selection.")
        return {
            "group": self.group,
            "state": state,
            **values,
            "observed": observed,
            "run": self.run_document(),
        }

    def body(self, document: dict[str, object], context: BodyContext) -> NativeBody:
        encoded = base64.b64encode(
            gzip.compress(json.dumps(self.decode(document)).encode(), mtime=0)
        ).decode()
        return NativeBody(self.program.body, (encoded,))

    def verify(self, shell: RemoteShell, stored: ChangeReview) -> bool | None:
        wanted = self.decode(stored.document)
        found = self._row(shell)
        if found is None:
            return None
        if wanted["state"] == OFF:
            return found.state == OFF
        return (
            found.state == ON
            and not self.needs_review(found)
            and found.next_us > 0
            and _timing(found) == {key: wanted[key] for key in TIMING}
        )


def _timing(value: ObservedMaintenance | PreparationInputs) -> dict[str, str]:
    return {
        "frequency": value.frequency,
        "weekday": value.weekday,
        "at": value.at,
        "timezone": value.timezone,
    }


def _refusals(evidence: ScheduleEvidence, inputs: PreparationInputs) -> tuple[str, ...]:
    refusals: list[str] = []
    if evidence.standing != Standing.TARGET_STACK:
        refusals.append("Set up and verify the host foundation before setting a schedule.")
    if evidence.sites_outcome != ObservationOutcome.OBSERVED:
        refusals.append(SITES_UNREAD)
    if evidence.schedule is None:
        refusals.append("The server's schedules could not be read. Check the server again.")
    elif evidence.schedule.state == OUTSIDE:
        refusals.append(
            f"{evidence.schedule.problem} {observation.outside_step(evidence.schedule.group)}"
        )
    if not evidence.calendar_known:
        refusals.append(unknown_zone(inputs.timezone))
    if inputs.schedule_state == ON:
        refusals.extend(evidence.plan.refusals)
    return tuple(refusals)
