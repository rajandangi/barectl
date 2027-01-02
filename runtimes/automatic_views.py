"""Server Settings: when the server updates PHP and Node.js on its own (#623, ADR 0045).

The section reads the latest stored observation only; opening Settings issues no SSH.
"""

import zoneinfo
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import override

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.models import AnonymousUser, User
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from discovery.models import ObservationOutcome
from discovery.snapshot import CollectedSnapshot
from maintenance.convention import SCHEDULE_TIME, SCHEDULE_ZONE
from maintenance.observation import OFF, ON, OUTSIDE, PAUSED, ObservedMaintenance, RunResult
from operations import change_requirements, preparation, reasons, services
from operations.consent import PREPARE_PERMISSIONS
from operations.lifecycle import OperationRefused
from operations.models import Result
from servers.discovery_state import DiscoveryState, server_state
from servers.models import Server
from servers.preparation import decide_for_server

from .automatic import GROUP, SLUG, WEEKDAY_LABELS, needs_review, php_note, schedule_label
from .presentation import runtime_label
from .signed import SIGNED_LINES
from .updates import usage_by_entry

DAILY = "daily"
DEFAULT_TIME = "03:30"
DEFAULT_ZONE = "UTC"
# Older spellings and fixed offsets; the region names cover every place once.
_HIDDEN_ZONES = ("Etc/", "SystemV/", "US/", "posix/", "right/")


@cache
def timezone_choices() -> tuple[tuple[str, str], ...]:
    names = sorted(
        name
        for name in zoneinfo.available_timezones()
        if "/" in name and not name.startswith(_HIDDEN_ZONES) and SCHEDULE_ZONE.fullmatch(name)
    )
    return tuple((name, name.replace("_", " ")) for name in (DEFAULT_ZONE, *names))


class AutomaticUpdatesForm(forms.Form):
    day = forms.ChoiceField(
        choices=[(DAILY, "Every day"), *((k, f"Every {v}") for k, v in WEEKDAY_LABELS.items())],
        label="Day",
        widget=forms.Select(attrs={"class": "usa-select"}),
    )
    at = forms.RegexField(
        SCHEDULE_TIME,
        label="Time",
        widget=forms.TimeInput(attrs={"class": "usa-input", "type": "time"}),
    )
    timezone = forms.ChoiceField(
        label="Time zone", widget=forms.Select(attrs={"class": "usa-select"})
    )

    @override
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        zone = self.fields["timezone"]
        if isinstance(zone, forms.ChoiceField):
            zone.choices = timezone_choices()
        for name in self.fields:
            self.fields[name].widget.attrs["id"] = f"automatic-updates-{name}"


@dataclass(frozen=True)
class RunLine:
    """One version's line of the last run."""

    label: str
    text: str


@dataclass(frozen=True)
class AutomaticPanel:
    state: str
    checked: bool
    problem: str = ""
    schedule: str = ""
    next_at: datetime | None = None
    next_local: str = ""
    running: bool = False
    needs_review: bool = False
    last_at: datetime | None = None
    last_summary: str = ""
    last_lines: tuple[RunLine, ...] = ()
    php_note: str = ""
    gate_reason: str = ""
    can_prepare: bool = False

    @property
    def on(self) -> bool:
        return self.state == ON

    @property
    def paused(self) -> bool:
        # A run turns the timer off while it changes the server.
        return self.state == PAUSED and not self.running

    @property
    def outside(self) -> bool:
        return self.state == OUTSIDE

    @property
    def submit_label(self) -> str:
        if self.state == OFF:
            return "Turn on automatic updates"
        return "Resume automatic updates" if self.paused else "Change schedule"


def _sentence(outcome: str, reason: str) -> str:
    if outcome == Result.LOCK_BUSY:
        return "Another change was running on the server. The next run tries again."
    return reasons.sentence(Result(outcome), reason) if outcome else ""


def last_run(run: RunResult | None, *, paused: bool) -> tuple[str, tuple[RunLine, ...]]:
    """What the newest run did, in plain words."""
    if run is None:
        return "", ()
    if not run.outcome and paused:
        return (
            "The run was cut off while it changed the server. A site may still use another PHP "
            "version: check each site's PHP version before you resume."
        ), ()
    if not run.outcome:
        return "The run stopped before it finished. Check the server again.", ()
    lines = tuple(
        RunLine(
            runtime_label(row.entry),
            f"Updated from {row.from_version} to {row.to_version}."
            if row.outcome == Result.SUCCEEDED
            else f"{row.from_version} → {row.to_version}: {_sentence(row.outcome, row.reason)}"
            if row.outcome
            else "",
        )
        for row in run.updates
    )
    if run.outcome == Result.LOCK_BUSY or not lines:
        return (
            "Everything was already up to date."
            if run.outcome == Result.SUCCEEDED
            else _sentence(run.outcome, run.reason)
        ), ()
    if run.outcome == Result.SUCCEEDED:
        return "Updates were installed.", lines
    return "Not every update was installed.", lines


def _installed(collected: CollectedSnapshot) -> dict[str, tuple[str, ...]]:
    usage = usage_by_entry(collected.sites.value)
    return {
        row.entry: usage.get(row.entry, ())
        for row in collected.runtimes
        if row.path and row.entry in SIGNED_LINES
    }


def _local(row: ObservedMaintenance) -> str:
    """The next run as the schedule's own time zone reads it; templates show UTC."""
    if row.next_at is None:
        return ""
    try:
        zone = zoneinfo.ZoneInfo(row.timezone)
    except OSError, ValueError:
        return ""
    return f"{row.next_at.astimezone(zone):%Y-%m-%d %H:%M} {row.timezone}"


def context_for_server(state: DiscoveryState, user: User | AnonymousUser) -> dict[str, object]:
    snapshot = state.snapshot
    found = snapshot.collected.maintenance if snapshot is not None else None
    row = next((row for row in found.value if row.group == GROUP), None) if found else None
    decision = (
        decide_for_server(state, user, change_requirements.AUTOMATIC_UPDATES)
        if isinstance(user, User)
        else preparation.Decision(False)
    )
    if snapshot is None or row is None:
        unread = found is not None and found.outcome == ObservationOutcome.INACCESSIBLE
        panel = AutomaticPanel("", False, problem=found.warning if found and unread else "")
    else:
        summary, lines = last_run(row.last, paused=row.state == PAUSED)
        panel = AutomaticPanel(
            row.state,
            True,
            problem=row.problem,
            schedule=schedule_label(row.frequency, row.weekday, row.at, row.timezone)
            if row.state in (ON, PAUSED)
            else "",
            next_at=row.next_at,
            next_local=_local(row),
            running=row.running,
            needs_review=needs_review(row),
            last_at=row.last.at if row.last else None,
            last_summary=summary,
            last_lines=lines,
            php_note=php_note(_installed(snapshot.collected)),
            gate_reason=decision.sentence,
            can_prepare=decision.allowed and row.state != OUTSIDE and state.snapshot_notice is None,
        )
    initial = (
        {"day": row.weekday or DAILY, "at": row.at, "timezone": row.timezone}
        if row is not None and row.state in (ON, PAUSED)
        else {"day": DAILY, "at": DEFAULT_TIME, "timezone": DEFAULT_ZONE}
    )
    return {
        "automatic_updates": panel,
        "automatic_updates_form": AutomaticUpdatesForm(initial=initial),
    }


@require_POST
@login_required
@permission_required(PREPARE_PERMISSIONS, raise_exception=True)
def prepare_automatic_updates(request: HttpRequest, pk: int) -> HttpResponse:
    if not isinstance(request.user, User):
        raise Http404
    server = get_object_or_404(Server, pk=pk)
    state = server_state(server)
    back = redirect("server_settings", pk=pk)
    panel = context_for_server(state, request.user)["automatic_updates"]
    if not isinstance(panel, AutomaticPanel) or not panel.can_prepare:
        decision = decide_for_server(state, request.user, change_requirements.AUTOMATIC_UPDATES)
        messages.error(
            request,
            decision.sentence or "Check the server again before changing automatic updates.",
        )
        return back
    inputs: dict[str, object] = {"version": 1, "state": OFF}
    if request.POST.get("state") != OFF:
        form = AutomaticUpdatesForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Choose a day, a time such as 03:30 and a time zone.")
            return back
        day = str(form.cleaned_data["day"])
        inputs = {
            "version": 1,
            "state": ON,
            "frequency": DAILY if day == DAILY else "weekly",
            "weekday": "" if day == DAILY else day,
            "at": str(form.cleaned_data["at"]),
            "timezone": str(form.cleaned_data["timezone"]),
        }
    try:
        queued = services.request_prepare(server, request.user, SLUG, inputs=inputs)
    except OperationRefused:
        messages.error(request, "The saved connection changed. Refresh and prepare a new review.")
        return back
    except Server.DoesNotExist:
        raise Http404 from None
    if queued is None:
        messages.error(request, "Wait for the current operation before preparing this review.")
        return back
    return redirect("change_detail", operation_id=queued.pk)
