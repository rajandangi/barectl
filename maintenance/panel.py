"""The registered schedules and how Server Settings and Jobs show them (#640).

docs/adr/0046-run-scheduled-maintenance-in-one-order.md. An app registers one ``Schedule``;
its Settings section, form, prepare route and Jobs row follow. Everything here reads the
latest stored observation and opens no connection.
"""

import zoneinfo
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import Final, override

from django import forms
from django.contrib.auth.models import AnonymousUser, User

from bootstrap.standing import next_step
from discovery.models import ObservationOutcome
from discovery.snapshot import CollectedSnapshot
from operations import change_requirements, preparation, reasons
from operations.models import Result
from servers.discovery_state import DiscoveryState
from servers.preparation import decide_for_server

from .bodies.reasons import RUN_REASONS
from .change import WEEKDAY_LABELS, local_time, schedule_label
from .convention import RUN_ORDER, SCHEDULE_TIME, SCHEDULE_ZONE
from .observation import (
    OFF,
    ON,
    OUTSIDE,
    PAUSED,
    ObservedMaintenance,
    RunResult,
    outside_step,
)

DAILY: Final = "daily"
# The day choice that keeps the server's own timing.
OWN_TIMING: Final = "own"
DEFAULT_TIME: Final = "03:30"
DEFAULT_ZONE: Final = "UTC"
# Older spellings and fixed offsets; the region names cover every place once.
_HIDDEN_ZONES: Final = ("Etc/", "SystemV/", "US/", "posix/", "right/")
_HOST_REASONS: Final = (
    preparation.ReasonName.HOST_NOT_MANAGEABLE,
    preparation.ReasonName.HOST_NOT_READY,
)
_WHOLE_RUN: Final = frozenset(reason.name for reason in RUN_REASONS)


# What an app registers ----------------------------------------------------------------------


@dataclass(frozen=True)
class RunLine:
    label: str
    text: str


@dataclass(frozen=True)
class RunSummary:
    """What a schedule's newest run did, in plain words."""

    text: str = ""
    lines: tuple[RunLine, ...] = ()


@dataclass(frozen=True)
class Note:
    text: str
    link_url: str = ""
    link_label: str = ""
    warning: bool = False


@dataclass(frozen=True)
class Reading:
    """One schedule in the stored observation, or why it is not there."""

    row: ObservedMaintenance | None
    problem: str = ""
    # What to do about a schedule outside supported settings, and whether turning it off works.
    step: str = ""
    removable: bool = False


def run_sentence(outcome: str, reason: str) -> str:
    return reasons.sentence(Result(outcome), reason)


def skipped_whole(run: RunResult) -> bool:
    """Whether a reason every schedule shares stopped the run before any of its work."""
    return run.outcome == Result.REFUSED and run.reason in _WHOLE_RUN


def summarize_run(run: RunResult, _row: ObservedMaintenance) -> RunSummary:
    if not run.outcome:
        return RunSummary("The run stopped before it finished. Check the server again.")
    return RunSummary(run_sentence(run.outcome, run.reason) or "The run finished.")


def _nothing(_collected: CollectedSnapshot) -> tuple[Note, ...]:
    return ()


def _own_program(_row: ObservedMaintenance) -> bool:
    return False


@dataclass(frozen=True)
class Schedule:
    """One group's words and rules for its Settings section and Jobs row."""

    group: str
    # The change kind its form prepares; its permissions come from the requirement registry.
    slug: str
    title: str
    intro: str
    # Completes "Turn on …", "Resume …" and "Turn off …".
    setting: str
    # Options an operator turns on together with the time, each a key of the kind's
    # ``input_choices`` and its label.
    options: tuple[tuple[str, str], ...] = ()
    # What the server's own timing is called, for a kind that accepts a schedule without a time
    # (``InputShape.SERVER_TIMED_SCHEDULE``). Without it a time is required.
    own_timing: str = ""
    # Where its observation is, when it is not one of Barectl's own timers.
    observe: Callable[[CollectedSnapshot], Reading] | None = None
    summarize: Callable[[RunResult, ObservedMaintenance], RunSummary] = summarize_run
    notes: Callable[[CollectedSnapshot], tuple[Note, ...]] = _nothing
    needs_review: Callable[[ObservedMaintenance], bool] = _own_program

    @property
    def anchor(self) -> str:
        return f"schedule-{self.group}"

    def read(self, collected: CollectedSnapshot) -> Reading:
        if self.observe is not None:
            return self.observe(collected)
        found = collected.maintenance
        if found.outcome == ObservationOutcome.INACCESSIBLE:
            return Reading(None, found.warning)
        row = next((row for row in found.value if row.group == self.group), None)
        if row is not None and row.state == OUTSIDE:
            return Reading(row, step=outside_step(self.group))
        return Reading(row)

    def timing(self, row: ObservedMaintenance) -> str:
        """When the schedule runs, or nothing while it is off."""
        if row.state not in (ON, PAUSED):
            return ""
        if not row.at:
            return self.own_timing
        return schedule_label(row.frequency, row.weekday, row.at, row.timezone)

    def last_run(self, row: ObservedMaintenance) -> RunSummary:
        # A run in progress has no result yet, which is not a run that stopped without one.
        if row.last is None or (row.running and not row.last.outcome):
            return RunSummary()
        if skipped_whole(row.last):
            return summarize_run(row.last, row)
        return self.summarize(row.last, row)


_SCHEDULES: dict[str, Schedule] = {}


def register_schedule(schedule: Schedule) -> None:
    if schedule.group not in RUN_ORDER:
        raise ValueError("A schedule needs its place in the run order.")
    _SCHEDULES[schedule.group] = schedule


def schedules() -> tuple[Schedule, ...]:
    """Every registered schedule, in the order the server runs them."""
    return tuple(_SCHEDULES[group] for group in RUN_ORDER if group in _SCHEDULES)


def schedule_of(group: str) -> Schedule | None:
    return _SCHEDULES.get(group)


# The Settings section -----------------------------------------------------------------------


@cache
def timezone_choices() -> tuple[tuple[str, str], ...]:
    names = sorted(
        name
        for name in zoneinfo.available_timezones()
        if "/" in name and not name.startswith(_HIDDEN_ZONES) and SCHEDULE_ZONE.fullmatch(name)
    )
    return tuple((name, name.replace("_", " ")) for name in (DEFAULT_ZONE, *names))


def _day_field(*first: tuple[str, str]) -> forms.ChoiceField:
    return forms.ChoiceField(
        choices=[
            *first,
            (DAILY, "Every day"),
            *((key, f"Every {name}") for key, name in WEEKDAY_LABELS.items()),
        ],
        label="Day",
        widget=forms.Select(attrs={"class": "usa-select"}),
    )


class ScheduleForm(forms.Form):
    day = _day_field()
    at = forms.RegexField(
        SCHEDULE_TIME,
        label="Time",
        widget=forms.TimeInput(attrs={"class": "usa-input", "type": "time"}),
    )
    timezone = forms.ChoiceField(
        label="Time zone",
        choices=timezone_choices,
        widget=forms.Select(attrs={"class": "usa-select"}),
    )

    @override
    def __init__(
        self,
        schedule: Schedule,
        data: dict[str, str] | None = None,
        row: ObservedMaintenance | None = None,
    ) -> None:
        self.options = tuple(key for key, _label in schedule.options)
        held = row if row is not None and row.state in (ON, PAUSED) else None
        day = (held.weekday or DAILY) if held else DAILY
        if held and not held.at and schedule.own_timing:
            day = OWN_TIMING
        initial: dict[str, object] = {
            "day": day,
            "at": (held.at if held else "") or DEFAULT_TIME,
            "timezone": (held.timezone if held else "") or DEFAULT_ZONE,
            **{key: key in (held.selected if held else self.options[:1]) for key in self.options},
        }
        super().__init__(data, initial=initial, auto_id=f"{schedule.anchor}-%s")
        for key, label in schedule.options:
            self.fields[key] = forms.BooleanField(
                label=label,
                required=False,
                widget=forms.CheckboxInput(attrs={"class": "usa-checkbox__input"}),
            )
        if schedule.own_timing:
            self.fields["day"] = _day_field((OWN_TIMING, schedule.own_timing))
            if data is not None and data.get("day") == OWN_TIMING:
                # The time fields are still sent; they say nothing about this choice.
                del self.fields["at"], self.fields["timezone"]
        self.order_fields((*self.options, "day", "at", "timezone"))

    @override
    def clean(self) -> dict[str, object]:
        cleaned = dict(super().clean() or {})
        if self.options and not any(cleaned.get(key) for key in self.options):
            raise forms.ValidationError("Choose at least one option.")
        return cleaned

    def inputs(self) -> dict[str, object]:
        """The valid form as the change's preparation inputs."""
        day = str(self.cleaned_data["day"])
        selected = sorted(key for key in self.options if self.cleaned_data[key])
        if day == OWN_TIMING:
            return {"version": 1, "state": ON, "selected": selected}
        return {
            "version": 1,
            "state": ON,
            "frequency": DAILY if day == DAILY else "weekly",
            "weekday": "" if day == DAILY else day,
            "at": str(self.cleaned_data["at"]),
            "timezone": str(self.cleaned_data["timezone"]),
            **({"selected": selected} if selected else {}),
        }


@dataclass(frozen=True)
class SchedulePanel:
    schedule: Schedule
    form: ScheduleForm
    reading: Reading
    label: str = ""
    # The chosen options of a schedule that is on.
    chosen: str = ""
    next_local: str = ""
    last: RunSummary = RunSummary()
    notes: tuple[Note, ...] = ()
    needs_review: bool = False
    gate_reason: str = ""
    can_prepare: bool = False
    can_turn_off: bool = False

    @property
    def row(self) -> ObservedMaintenance | None:
        return self.reading.row

    @property
    def outside(self) -> bool:
        return self.row is not None and self.row.state == OUTSIDE

    @property
    def set(self) -> bool:
        return self.row is not None and self.row.state in (ON, PAUSED)

    @property
    def paused(self) -> bool:
        return self.row is not None and is_paused(self.row)

    @property
    def submit_label(self) -> str:
        if not self.set:
            return f"Turn on {self.schedule.setting}"
        return f"Resume {self.schedule.setting}" if self.paused else "Change schedule"


def is_paused(row: ObservedMaintenance) -> bool:
    # A run can turn its own timer off while it changes the server.
    return row.state == PAUSED and not row.running


def _gate_reason(decision: preparation.Decision, state: DiscoveryState) -> str:
    """Why the schedule cannot be changed now, with the way out when the server is the reason."""
    standing = state.snapshot.collected.standing if state.snapshot is not None else None
    if decision.reason is None or standing is None or decision.reason.name not in _HOST_REASONS:
        return decision.sentence
    return f"This schedule cannot be changed now. {next_step(standing)}"


def panel(schedule: Schedule, state: DiscoveryState, user: User | AnonymousUser) -> SchedulePanel:
    decision = (
        decide_for_server(state, user, change_requirements.requirements_for(schedule.slug))
        if isinstance(user, User)
        else preparation.Decision(False)
    )
    snapshot = state.snapshot
    reading = schedule.read(snapshot.collected) if snapshot is not None else Reading(None)
    row = reading.row
    if snapshot is None or row is None:
        return SchedulePanel(
            schedule, ScheduleForm(schedule), reading, gate_reason=_gate_reason(decision, state)
        )
    allowed = decision.allowed and state.snapshot_notice is None
    return SchedulePanel(
        schedule,
        ScheduleForm(schedule, row=row),
        reading,
        label=schedule.timing(row),
        chosen=", ".join(label for key, label in schedule.options if key in row.selected)
        if row.state in (ON, PAUSED)
        else "",
        next_local=local_time(row.next_at, row.timezone),
        last=schedule.last_run(row),
        notes=schedule.notes(snapshot.collected),
        needs_review=schedule.needs_review(row),
        gate_reason=_gate_reason(decision, state),
        can_prepare=allowed and row.state != OUTSIDE,
        can_turn_off=allowed and (row.state in (ON, PAUSED) or reading.removable),
    )


def panels(state: DiscoveryState, user: User | AnonymousUser) -> tuple[SchedulePanel, ...]:
    return tuple(panel(schedule, state, user) for schedule in schedules())


def prepared_inputs(schedule: Schedule, data: dict[str, str]) -> dict[str, object] | None:
    """What a submitted section asks for, or ``None`` when the form is not complete."""
    if data.get("state") == OFF:
        return {"version": 1, "state": OFF}
    form = ScheduleForm(schedule, data)
    return form.inputs() if form.is_valid() else None
