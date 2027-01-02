"""The server's own schedules in Jobs' Automatic work (#640).

Each registered schedule is one row with its next run and what its last run did, read from
the stored snapshot the way Server Settings reads it. A skipped run needs attention as a
skipped backup does.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar, Final

from django.urls import reverse

from discovery.snapshot import CollectedSnapshot
from maintenance.convention import RUN_ORDER
from maintenance.observation import OFF, OUTSIDE, ObservedMaintenance
from maintenance.panel import RunSummary, Schedule, is_paused, schedules
from operations.models import Result
from servers.models import Server

SERVER_SCHEDULE: Final = "server_schedule"


@dataclass(frozen=True)
class ScheduleRow:
    """One server-wide schedule; it belongs to no site."""

    key: str
    title: str
    state: str
    link_url: str
    next_run_at: datetime | None = None
    next_run_unknown: bool = False
    needs_attention: bool = False
    attention_sentence: str = ""
    facts: tuple[tuple[str, str], ...] = ()
    unit: str = ""
    identifier: str = ""
    work_type: str = SERVER_SCHEDULE
    link_label: str = "Open schedule"
    sites: tuple[str, ...] = ()
    result_class: str = ""

    # Templates branch on this without importing the row types (jobs/presentation.py).
    is_automatic: ClassVar[bool] = True

    @property
    def summary(self) -> str:
        return self.attention_sentence or self.state

    @property
    def detail_lines(self) -> tuple[tuple[str, str], ...]:
        return (("Units", self.unit), *self.facts)


def schedule_work(
    collected: CollectedSnapshot, server: Server
) -> tuple[tuple[ScheduleRow, ...], tuple[str, ...]]:
    """Every observed schedule's row, and why any other could not be read."""
    rows: list[ScheduleRow] = []
    warnings: list[str] = []
    for schedule in schedules():
        reading = schedule.read(collected)
        if reading.row is not None:
            rows.append(_row(schedule, reading.row, server))
        elif reading.problem:
            warnings.append(reading.problem)
    return tuple(rows), tuple(dict.fromkeys(warnings))


def _state(schedule: Schedule, row: ObservedMaintenance, last: RunSummary) -> str:
    if row.state == OFF:
        return "Off"
    if row.running:
        return "A run is in progress"
    label = schedule.timing(row) or "On"
    return f"{label}. Last run: {last.text}" if last.text else label


def _attention(row: ObservedMaintenance, last: RunSummary) -> str:
    if row.state == OFF or row.running:
        return ""
    if row.state == OUTSIDE:
        return row.problem
    if is_paused(row):
        return f"Paused. Last run: {last.text}" if last.text else "Paused"
    if row.problem:
        return row.problem
    if row.last is not None and row.last.outcome != Result.SUCCEEDED:
        return f"Last run: {last.text}"
    return ""


def _row(schedule: Schedule, row: ObservedMaintenance, server: Server) -> ScheduleRow:
    last = schedule.last_run(row)
    attention = _attention(row, last)
    last_at = row.last.at if row.last is not None and last.text else None
    return ScheduleRow(
        key=f"server:{schedule.group}",
        title=schedule.title,
        state=attention if row.state == OUTSIDE else _state(schedule, row, last),
        link_url=reverse("server_settings", args=(server.pk,)) + "#" + schedule.anchor,
        next_run_at=row.next_at,
        next_run_unknown=(
            row.next_at is None and not attention and not row.running and row.state != OFF
        ),
        needs_attention=bool(attention),
        attention_sentence=attention,
        facts=(
            *((("Last run", last_at.isoformat()),) if last_at is not None else ()),
            *((line.label, line.text) for line in last.lines),
        ),
        unit=RUN_ORDER[schedule.group],
    )
