"""The fixed native schedule a server runs its own maintenance with (#623, ADR 0045, ADR 0046).

One group of maintenance has one timer, one service, one script and one payload. The timer runs
without a controller, so a fresh controller reads the schedule, its next run and its last
result from these files, systemd and the journal. Assembled as source text into the native
programs, so it imports only the standard library.
"""

import json
import re
from typing import Final

MAINTENANCE_ROOT: Final = "/etc/barectl/maintenance"
MAINTENANCE_GROUPS: Final = ("runtimes", "restart")
# The service each scheduled group runs as, in the one order they run in.
RUN_ORDER: Final = {
    "ubuntu": "apt-daily-upgrade.service",
    "runtimes": "barectl-maintenance-runtimes.service",
    "restart": "barectl-maintenance-restart.service",
}
MAINTENANCE_KINDS: Final = ("service", "timer", "script", "payload")
FREQUENCIES: Final = ("daily", "weekly")
# systemd's own weekday names, in calendar order.
WEEKDAYS: Final = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SCHEDULE_TIME: Final = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])\Z")
SCHEDULE_ZONE: Final = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{0,31}(?:/[A-Za-z0-9_+-]{1,32}){0,2}\Z")
# How long a run waits for the groups before it, and how long its own work may then take.
EARLIER_WAIT_SECONDS: Final = {"runtimes": 3600, "restart": 7200}
WORK_SECONDS: Final = {"runtimes": 10800, "restart": 1800}
# The least time an installation needs, with its checks and its way back. A run that waited or
# downloaded for longer than this leaves does not begin one.
INSTALL_SECONDS: Final = 1800
# A stop during a move still returns the sites to the previous build.
MAINTENANCE_STOP_TIMEOUT: Final = "15min"
LOCK_WAIT_SECONDS: Final = 30
MAX_MAINTENANCE_PAYLOAD: Final = 16384
# What a run's result line says about each update, in the order a reader takes them.
UPDATE_FIELDS: Final = ("entry", "from", "to", "class", "reason", "failing")
_GROUP_TITLES: Final = {"runtimes": "runtime and tool updates", "restart": "automatic restart"}


def maintenance_unit(group: str, kind: str) -> str:
    if group not in MAINTENANCE_GROUPS or kind not in ("service", "timer"):
        raise ValueError("Not a maintenance unit.")
    return f"barectl-maintenance-{group}.{kind}"


def earlier_units(group: str) -> tuple[str, ...]:
    """The services that run before this group when their times overlap."""
    order = list(RUN_ORDER)
    return tuple(RUN_ORDER[name] for name in order[: order.index(group)])


def schedule_file(group: str, kind: str) -> str:
    if group not in MAINTENANCE_GROUPS:
        raise ValueError("Not a maintenance group.")
    if kind == "script":
        return f"{MAINTENANCE_ROOT}/{group}.sh"
    if kind == "payload":
        return f"{MAINTENANCE_ROOT}/{group}.json"
    return f"/etc/systemd/system/{maintenance_unit(group, kind)}"


def maintenance_calendar(frequency: str, weekday: str, at: str, timezone: str) -> str:
    """The systemd calendar expression of one reviewed schedule.

    systemd evaluates it in ``timezone``. A time a clock change skips does not occur that
    day, and a repeated time occurs once.
    """
    if (
        frequency not in FREQUENCIES
        or (weekday not in WEEKDAYS if frequency == "weekly" else weekday != "")
        or SCHEDULE_TIME.fullmatch(at) is None
        or SCHEDULE_ZONE.fullmatch(timezone) is None
    ):
        raise ValueError("Not a supported maintenance schedule.")
    return f"{weekday} *-*-* {at}:00 {timezone}".lstrip()


def maintenance_payload(
    group: str, frequency: str, weekday: str, at: str, timezone: str, run: dict[str, object]
) -> str:
    maintenance_calendar(frequency, weekday, at, timezone)
    return json.dumps(
        {
            "version": 1,
            "group": group,
            "frequency": frequency,
            "weekday": weekday,
            "at": at,
            "timezone": timezone,
            "run": run,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def maintenance_unit_text(group: str, kind: str, expression: str) -> str:
    if kind == "service":
        # Ordered after the sites' services, so a shutdown stops a run before them. needrestart
        # restarts a service whose libraries an update replaced, unless it refuses a manual stop.
        return (
            "[Unit]\n"
            f"Description=Barectl {_GROUP_TITLES[group]}\n"
            "Wants=network-online.target\n"
            "After=network-online.target multi-user.target\n"
            "RefuseManualStop=yes\n"
            "\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"TimeoutStartSec={EARLIER_WAIT_SECONDS[group] + WORK_SECONDS[group]}s\n"
            f"TimeoutStopSec={MAINTENANCE_STOP_TIMEOUT}\n"
            "KillMode=mixed\n"
            f"ExecStart=/bin/sh {schedule_file(group, 'script')} "
            f"{schedule_file(group, 'payload')}\n"
        )
    return (
        "[Unit]\n"
        f"Description=Barectl schedule for {_GROUP_TITLES[group]}\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={expression}\n"
        "AccuracySec=1s\n"
        "RandomizedDelaySec=0\n"
        "Persistent=false\n"
        "DeferReactivation=yes\n"
        f"Unit={maintenance_unit(group, 'service')}\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
