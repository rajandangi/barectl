"""The server's own schedules in the native contract (ADR 0045, ADR 0046)."""

from maintenance import convention
from security import update_schedule

_RUN = {"<option>": "<value>"}


def build() -> dict[str, object]:
    groups: dict[str, object] = {}
    for group in convention.MAINTENANCE_GROUPS:
        groups[group] = {
            "service": {
                "path": convention.schedule_file(group, "service"),
                "mode": "0644",
                "template": convention.maintenance_unit_text(group, "service", ""),
            },
            "timer": {
                "path": convention.schedule_file(group, "timer"),
                "mode": "0644",
                "template": convention.maintenance_unit_text(group, "timer", "<calendar>"),
            },
            "script": {"path": convention.schedule_file(group, "script"), "mode": "0600"},
            "payload": {
                "path": convention.schedule_file(group, "payload"),
                "mode": "0600",
                "example": convention.maintenance_payload(
                    group, "weekly", "Sun", "03:30", "UTC", dict(_RUN)
                ),
            },
        }
    timing = update_schedule.Timing("weekly", "Sun", "03:30", "UTC")
    return {
        "ubuntu": {
            "updates": {
                "path": update_schedule.UPDATES_FILE,
                "mode": update_schedule.FILE_MODE,
                "texts": {
                    f"{' and '.join(selected)}{', timed' if timed else ''}": (
                        update_schedule.updates_text(selected, timed=timed)
                    )
                    for selected in update_schedule.ALLOWED_ORIGINS
                    for timed in (False, True)
                },
            },
            "timer": {
                "path": update_schedule.TIMER_FILE,
                "mode": update_schedule.FILE_MODE,
                "example": update_schedule.timer_text(timing),
            },
        },
        "directory": convention.MAINTENANCE_ROOT,
        "directory_mode": "0700",
        "owner": "root",
        "group": "root",
        "calendar": {
            "daily": convention.maintenance_calendar("daily", "", "03:30", "UTC"),
            "weekly": convention.maintenance_calendar("weekly", "Sun", "03:30", "UTC"),
        },
        "update_fields": list(convention.UPDATE_FIELDS),
        "run_order": list(convention.RUN_ORDER.values()),
        "groups": groups,
    }
