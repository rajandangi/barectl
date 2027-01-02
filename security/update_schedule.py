"""The two files that set when Ubuntu updates install, and which ones (#642, ADR 0046).

docs/security-native-design.md#automatic-ubuntu-updates. Ubuntu's own timer and
unattended-upgrades do the work. Each file has one exact form, so a fresh controller reads the
choice back from the files and reports anything else as customized.
"""

import hashlib
import importlib.resources
import json
import re
import shlex
from dataclasses import dataclass
from typing import Final

from discovery.root_read import run_root
from discovery.ssh import RemoteShell
from maintenance.convention import maintenance_calendar
from maintenance.observation import (
    OFF,
    ON,
    PAUSED,
    ObservedMaintenance,
    RunResult,
    UpdateResult,
    unix_us,
)
from operations.inputs import PreparationInputs
from operations.models import Result

GROUP: Final = "ubuntu"
SECURITY: Final = "security"
OTHER: Final = "other"
# The change's choices, in the sorted order its inputs use.
CHOICES: Final = (OTHER, SECURITY)
LIST_TIMER: Final = "apt-daily.timer"
UPGRADE_TIMER: Final = "apt-daily-upgrade.timer"
SERVICES: Final = ("apt-daily.service", "apt-daily-upgrade.service")
# Why a run left an update waiting: an administrator holds it, or it asks about a changed file.
HELD: Final = "held"
CONFIG: Final = "config"
# APT reads its files in name order, so this one follows Ubuntu's 20auto-upgrades and
# 50unattended-upgrades.
UPDATES_FILE: Final = "/etc/apt/apt.conf.d/60barectl-automatic-updates"
FILE_MODE: Final = "0644"
TIMER_FILE: Final = f"/etc/systemd/system/{UPGRADE_TIMER}.d/60-barectl.conf"

# The allowed origins Ubuntu's package ships, read from its own
# /etc/apt/apt.conf.d/50unattended-upgrades (Ubuntu automatic updates).
DEFAULT_ALLOWED_ORIGINS: Final = (
    "${distro_id}:${distro_codename}",
    "${distro_id}:${distro_codename}-security",
    "${distro_id}ESMApps:${distro_codename}-apps-security",
    "${distro_id}ESM:${distro_codename}-infra-security",
)
_RELEASE: Final = DEFAULT_ALLOWED_ORIGINS[0]
_UPDATES: Final = "${distro_id}:${distro_codename}-updates"
ALLOWED_ORIGINS: Final[dict[tuple[str, ...], tuple[str, ...]]] = {
    (SECURITY,): DEFAULT_ALLOWED_ORIGINS,
    # An update can need a new package from the release pocket.
    (OTHER,): (_RELEASE, _UPDATES),
    (OTHER, SECURITY): (*DEFAULT_ALLOWED_ORIGINS, _UPDATES),
}

GROUP_WORDS: Final[dict[tuple[str, ...], str]] = {
    (SECURITY,): "security updates",
    (OTHER,): "other updates",
    (OTHER, SECURITY): "security and other updates",
}

EDITED: Final = "Barectl's own automatic-update settings were edited on the server."
CUSTOM_LISTS: Final = "How often Ubuntu looks for new updates is customized."
CUSTOM_FREQUENCY: Final = "How often Ubuntu installs updates is customized."
CUSTOM_TIMER: Final = "The time of one of Ubuntu's update timers is customized."
CUSTOM_SERVICE: Final = "One of Ubuntu's update services is blocked or customized."
# Turning updates off would have to overwrite these to have an effect.
KEEPS_UPDATES_ON: Final = (EDITED, CUSTOM_LISTS, CUSTOM_FREQUENCY)
# Settings that stop or move Ubuntu's updates whatever the two files say, with the values that
# change nothing. Ubuntu's server image sets none of them.
_LIMITS: Final[tuple[tuple[re.Pattern[str], frozenset[str], str], ...]] = tuple(
    (re.compile(rf'{name}(?:::[^ ]*)? "(?P<value>[^"]*)";', re.IGNORECASE), frozenset(none), words)
    for name, none, words in (
        ("APT::Periodic::Enable", ("", "1"), "Ubuntu's own daily update work is switched off."),
        ("Unattended-Upgrade::Update-Days", ("",), "Updates install only on certain days."),
        (
            "Unattended-Upgrade::Package-Whitelist",
            ("",),
            "Updates install only for named packages.",
        ),
        (
            "Unattended-Upgrade::InstallOnShutdown",
            ("", "0", "no", "false", "without", "off", "disable"),
            "Updates wait until the server shuts down.",
        ),
        ("Unattended-Upgrade::Postpone-For-Days", ("", "0"), "Updates can be postponed for days."),
    )
)
NOT_INSTALLED: Final = (
    "The package that installs Ubuntu's updates was removed from the server, so none install."
)
UNFINISHED: Final = "The last change to Ubuntu's automatic updates did not finish."
LISTS_OFF: Final = (
    "Ubuntu still installs updates by itself, but no longer looks for new ones every day."
)
LISTS_STOPPED: Final = "Ubuntu's daily look for new updates is stopped."

READ_SOURCE: Final = (
    importlib.resources.files("security.bodies").joinpath("observe_updates.py").read_text()
)
READ_COMMAND: Final = shlex.join(["python3", "-c", READ_SOURCE])
_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.:-]{0,79}")
_CALENDAR = re.compile(
    r"(?:(?P<weekday>[A-Z][a-z]{2}) )?\*-\*-\* (?P<at>[0-9:]{5}):00 (?P<timezone>\S+)"
)
_PACKAGED_UNITS: Final = ("/usr/lib/systemd/system/", "/lib/systemd/system/")
_OUTCOMES: Final[dict[str, tuple[str, str]]] = {
    "installed": (Result.SUCCEEDED, ""),
    "none": (Result.SUCCEEDED, "updates_none"),
    "config": (Result.PARTIAL, "updates_config"),
    "already": (Result.SUCCEEDED, "updates_already"),
    "ran": (Result.SUCCEEDED, "updates_ran"),
    "failed": (Result.PARTIAL, "updates_failed"),
    "broken": (Result.FAILED, "updates_broken"),
    "not_run": (Result.REFUSED, "updates_not_run"),
    "interrupted": ("", ""),
}


@dataclass(frozen=True)
class Timing:
    frequency: str = ""
    weekday: str = ""
    at: str = ""
    timezone: str = ""


def timing_of(value: ObservedMaintenance | PreparationInputs) -> Timing:
    return Timing(value.frequency, value.weekday, value.at, value.timezone)


def updates_text(selected: tuple[str, ...], *, timed: bool) -> str:
    """The APT settings of one choice, or nothing when Ubuntu's own file already says it."""
    if selected == (SECURITY,) and not timed:
        return ""
    origins = "".join(f'\t"{origin}";\n' for origin in ALLOWED_ORIGINS[selected])
    # "1" would skip a second run on one calendar day of the server's own zone (ADR 0046).
    always = 'APT::Periodic::Unattended-Upgrade "always";\n' if timed else ""
    return (
        "// Set by Barectl: which Ubuntu updates install by themselves.\n"
        "#clear Unattended-Upgrade::Allowed-Origins;\n"
        "Unattended-Upgrade::Allowed-Origins {\n"
        f"{origins}"
        "};\n"
        f"{always}"
    )


def timer_text(timing: Timing) -> str:
    """The timer's settings for one reviewed time, or nothing for Ubuntu's own timing."""
    if timing == Timing():
        return ""
    expression = maintenance_calendar(timing.frequency, timing.weekday, timing.at, timing.timezone)
    return (
        "# Set by Barectl: when Ubuntu installs updates by itself.\n"
        "[Timer]\n"
        "OnCalendar=\n"
        f"OnCalendar={expression}\n"
        "AccuracySec=1s\n"
        "RandomizedDelaySec=0\n"
        "Persistent=false\n"
    )


def parse_updates(text: str) -> tuple[tuple[str, ...], bool] | None:
    return next(
        (
            (selected, timed)
            for selected in ALLOWED_ORIGINS
            for timed in (True, False)
            if text and text == updates_text(selected, timed=timed)
        ),
        None,
    )


def parse_timer(text: str) -> Timing | None:
    lines = text.splitlines()
    match = _CALENDAR.fullmatch(lines[3].removeprefix("OnCalendar=")) if len(lines) > 3 else None
    if match is None:
        return None
    weekday = match["weekday"] or ""
    timing = Timing("weekly" if weekday else "daily", weekday, match["at"], match["timezone"])
    try:
        return timing if timer_text(timing) == text else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Reading:
    """What the server's files and timers say about Ubuntu's automatic updates."""

    enabled: bool
    schedule: ObservedMaintenance
    # Settings Barectl reports and leaves unchanged.
    outside: tuple[str, ...] = ()


def limits(config: str) -> tuple[str, ...]:
    """Why APT's effective settings keep updates from installing at the shown time."""
    lines = [line.strip() for line in config.splitlines()]
    return tuple(
        words
        for pattern, none, words in _LIMITS
        if any(
            match["value"].lower() not in none for match in map(pattern.fullmatch, lines) if match
        )
    )


def read(shell: RemoteShell, periodic: tuple[str, str], *, installed: bool) -> Reading | None:
    """Read the schedule.

    Args:
        shell: The verified connection.
        periodic: APT's effective list refresh and upgrade intervals.
        installed: Whether unattended-upgrades is installed.
    """
    result = run_root(shell, READ_COMMAND)
    if result.exit_status or result.truncated:
        return None
    try:
        return recognize(json.loads(result.stdout), periodic, installed=installed)
    except KeyError, TypeError, ValueError, AttributeError:
        return None


def recognize(row: dict[str, object], periodic: tuple[str, str], *, installed: bool) -> Reading:
    texts = {"updates": row["updates_file"], "timer": row["timer_file"]}
    shown, services, last = row["timers"], row["services"], row["last"]
    if (
        not isinstance(shown, dict)
        or not isinstance(services, dict)
        or not all(text is None or isinstance(text, str) for text in texts.values())
    ):
        raise ValueError("The automatic-update read is not in its own form.")
    updates, timer = texts["updates"], texts["timer"]
    choice = parse_updates(str(updates)) if updates is not None else ((SECURITY,), False)
    timing = parse_timer(str(timer)) if timer is not None else Timing()
    outside = []
    if choice is None or timing is None:
        outside.append(EDITED)
    selected, timed = choice or ((SECURITY,), False)
    timing = timing or Timing()
    lists, upgrade = periodic
    if lists not in ("", "0", "1"):
        outside.append(CUSTOM_LISTS)
    # Barectl's file says "always" exactly when it holds a time, and it is read last. Once that
    # file is edited, "always" can be its own.
    if upgrade not in ("", "0", "1", "always") or (
        choice is not None and (upgrade == "always") != timed
    ):
        outside.append(CUSTOM_FREQUENCY)
    if any(_customized(name, shown[name]) for name in (LIST_TIMER, UPGRADE_TIMER)):
        outside.append(CUSTOM_TIMER)
    if any(
        services[name]["LoadState"] != "loaded" or _customized(name, services[name])
        for name in SERVICES
    ):
        outside.append(CUSTOM_SERVICE)
    own = shown[UPGRADE_TIMER]
    loaded = TIMER_FILE in str(own["DropInPaths"]).split() and own["NeedDaemonReload"] != "yes"
    finished = (timing != Timing()) == timed == loaded
    # apt.systemd.daily installs by this value alone, from whatever lists the server has.
    enabled = upgrade not in ("", "0")
    active = own["ActiveState"] == "active"
    kept = any(text is not None for text in texts.values())
    if installed:
        state = (ON if active else PAUSED) if enabled else OFF
    else:
        # Barectl's files would take effect again with the package, so they can be turned off.
        state = PAUSED if kept else OFF
    problem = (
        _problem(
            finished=finished,
            enabled=enabled,
            lists=lists,
            looking=shown[LIST_TIMER]["ActiveState"] == "active",
        )
        if installed
        else NOT_INSTALLED
        if kept
        else ""
    )
    schedule = ObservedMaintenance(
        GROUP,
        state,
        problem,
        frequency=timing.frequency,
        weekday=timing.weekday,
        at=timing.at,
        timezone=timing.timezone,
        next_us=unix_us(own["NextElapseUSecRealtime"]) if state == ON else 0,
        running=row["running"] is True,
        selected=selected,
        last=_last(last),
        observed={
            name: "absent" if text is None else hashlib.sha256(str(text).encode()).hexdigest()
            for name, text in texts.items()
        },
    )
    return Reading(enabled, schedule, tuple(outside))


def _problem(*, finished: bool, enabled: bool, lists: str, looking: bool) -> str:
    """What saving the settings again puts right."""
    if not finished:
        return UNFINISHED
    if enabled and lists in ("", "0"):
        return LISTS_OFF
    return LISTS_STOPPED if enabled and not looking else ""


def _customized(name: str, shown: dict[str, object]) -> bool:
    fragment = str(shown["FragmentPath"])
    # A container host can add one drop-in to every service at once.
    own = {path for path in str(shown["DropInPaths"]).split() if "/system/service.d/" not in path}
    return (fragment != "" and fragment not in {root + name for root in _PACKAGED_UNITS}) or bool(
        own - {TIMER_FILE}
    )


def _last(value: object) -> RunResult | None:
    if not isinstance(value, dict):
        return None
    at = value["at_us"]
    outcome, reason = _OUTCOMES[str(value["result"])]
    updates = []
    for key, mark in (("packages", ""), (HELD, HELD), (CONFIG, CONFIG)):
        names = value[key]
        if not isinstance(names, list):
            raise ValueError("The automatic-update run is not in its own form.")
        updates += [
            UpdateResult(name, "", "", "", mark)
            for name in map(str, names)
            if _PACKAGE.fullmatch(name)
        ]
    if type(at) is not int or not 0 <= at <= 10**17:
        raise ValueError("The automatic-update run is not in its own form.")
    return RunResult(
        at,
        outcome,
        reason,
        updates=tuple(updates),
        this_boot=value["this_boot"] is True,
    )
