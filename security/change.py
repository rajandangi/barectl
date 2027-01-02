"""Choose whether, when and which Ubuntu updates install by themselves (#303, #642).

The review reads Ubuntu's own unattended-upgrades evidence, refuses a customized setup for
turning updates on, and names the exact package transaction when the package is missing.
The body sets the package's own debconf answer, runs the distribution's ``dpkg-reconfigure``
and keeps Barectl's two files (docs/security-native-design.md#automatic-ubuntu-updates).
Ubuntu's timer stays the only scheduler. Verification reads the values back from the server.
"""

import base64
import hashlib
import importlib.resources
import zoneinfo
from dataclasses import asdict, dataclass
from typing import Final

from bootstrap.standing import Standing
from databases.packages import (
    PackageAction,
    Simulation,
    actions_of,
    check_package,
    check_version,
    guard,
    parse_simulation,
    simulate_command,
    valid_digest,
)
from discovery.root_read import run_root
from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell
from maintenance.change import CLOCK_CHANGES, SITES_UNREAD, calendar_known, unknown_zone
from maintenance.observation import OFF, ON, ObservedMaintenance
from maintenance.services import (
    cached_sites,
    service_states,
    unread_refusals,
    unread_services,
    updated_services,
)
from operations import recovery
from operations.consent import DeclaredEffect, Scope
from operations.engine import BodyContext, ChangeKind, NativeBody, ReviewDraft
from operations.inputs import InputShape, PreparationInputs
from operations.models import ChangeReview

from . import observation, update_schedule
from .bodies.reasons import AUTOMATIC_UPDATES_REASONS
from .presentation import (
    NO_SERVER_RESTART,
    RESTART_DISCLOSURE,
    custom_updates,
    outside_step,
    removable,
    schedule_words,
)
from .update_schedule import FILE_MODE, OTHER, SECURITY, TIMER_FILE, UPDATES_FILE, Timing

SLUG: Final = "set_automatic_security_updates"
LABEL: Final = "Change automatic Ubuntu updates"
STATES: Final = (ON, OFF)
ROOTS: Final = ("unattended-upgrades",)
STAGES_ON: Final = ("preflight", "install", "configure", "verify")
STAGES_OFF: Final = ("preflight", "configure", "verify")
_DEB_ARCH: Final = {"x86_64": "amd64", "aarch64": "arm64"}
_MIN_DISK_BYTES: Final = 512 * 1024**2
_MIN_MEMORY_KIB: Final = 256 * 1024
_SETTINGS = "'^(APT::Periodic|Unattended-Upgrade)'"
_TIMERS = f"{update_schedule.LIST_TIMER} {update_schedule.UPGRADE_TIMER}"
_SERVICES = " ".join(update_schedule.SERVICES)
_UNIT_DIRECTORIES = " ".join(
    f"/etc/systemd/system/{name}.d" for name in (*_TIMERS.split(), *update_schedule.SERVICES)
)
# Every setting of someone else's: APT's other files and other changes to
# the timers and their services.
_OTHER_FILES = (
    f"find /etc/apt/apt.conf /etc/apt/apt.conf.d {_UNIT_DIRECTORIES} -maxdepth 1 "
    "\\( -type f -o -type l \\) ! -name '20auto-upgrades*' "
    f"! -path {UPDATES_FILE} ! -path {TIMER_FILE} -exec sha256sum {{}} + 2>/dev/null "
    "| LC_ALL=C sort"
)
PRECONDITION_COMMAND: Final = (
    "{ "
    "dpkg-query -W -f='${db:Status-Status} ${Version}\\n' unattended-upgrades "
    "2>/dev/null || true; "
    f"{_OTHER_FILES}; "
    f"for file in /etc/apt/apt.conf.d/20auto-upgrades {UPDATES_FILE} {TIMER_FILE}; do "
    'stat -c \'%n %F %U %G %a\' "$file" 2>/dev/null && sha256sum "$file" || true; done; '
    f"apt-config dump | grep -Ei {_SETTINGS} || true; "
    f"systemctl show {_TIMERS} "
    "-p Id -p UnitFileState -p ActiveState -p FragmentPath -p DropInPaths; "
    f"systemctl show {_SERVICES} -p Id -p LoadState -p FragmentPath -p DropInPaths; "
    "} | sha256sum | cut -d' ' -f1"
)
SETTINGS_COMMAND: Final = f"{_OTHER_FILES} | sha256sum | cut -d' ' -f1"
DIGEST_FUNCTIONS: Final = (
    f"precondition_digest() {{ {PRECONDITION_COMMAND}; }}\n"
    f"settings_digest() {{ {SETTINGS_COMMAND}; }}"
)
BODY_BYTES: Final = (
    importlib.resources.files("security.bodies")
    .joinpath("automatic_updates.sh")
    .read_text()
    .replace("# SECURITY_DIGEST_FUNCTIONS", DIGEST_FUNCTIONS)
    .replace("@UPDATES_FILE@", UPDATES_FILE)
    .replace("@TIMER_FILE@", TIMER_FILE)
    .replace("@FILE_MODE@", FILE_MODE)
    .replace("# RESTART_RUNTIME_MASTERS", recovery.runtime_masters_shell().rstrip("\n"))
    .rstrip("\n")
    .encode()
)
BODY_SHA256: Final = hashlib.sha256(BODY_BYTES).hexdigest()
OTHER_UPDATES: Final = "Other updates include security fixes that Ubuntu also publishes there."
# unattended-upgrades does not apply APT's phasing
# (docs/security-native-design.md#automatic-ubuntu-updates).
GRADUAL_UPDATES: Final = (
    "Ubuntu releases some updates to a few servers first. Automatic updates install them "
    "without waiting for this server's turn."
)
SITES_READ: Final = (
    "find /etc/caddy/sites -maxdepth 1 -type f -name '*.caddy' -printf '%f\\n' "
    "| sed 's/\\.caddy$//' | LC_ALL=C sort"
)


@dataclass(frozen=True)
class AutoUpdatesEvidence:
    state: observation.AutoUpdatesState | None
    standing: str
    machine: str
    deb_arch: str
    boot_id: str
    uptime_centiseconds: int | None
    apt: str
    dpkg: str
    systemd: str
    held: tuple[str, ...]
    installed_version: str
    precondition_digest: str
    settings_digest: str
    disk_bytes: int | None = None
    memory_kib: int | None = None
    simulation: Simulation | None = None
    simulation_error: str = ""
    sites: tuple[str, ...] = ()
    sites_read: bool = True
    # ``None`` when they could not be read.
    cached_sites: tuple[str, ...] | None = ()
    services: tuple[tuple[str, str], ...] | None = ()
    unread: tuple[str, ...] = ()
    # Whether the server's own time zone data knows the requested schedule.
    calendar_known: bool = True


def security_inputs(state: str) -> dict[str, object]:
    """What the Security page asks for: security updates at Ubuntu's own time, or off."""
    inputs: dict[str, object] = {"version": 1, "state": state}
    return {**inputs, "selected": [SECURITY]} if state == ON else inputs


def saved_inputs(schedule: ObservedMaintenance) -> dict[str, object]:
    """The choice the server holds now, to save once more when something stopped it."""
    timing = update_schedule.timing_of(schedule)
    return {
        "version": 1,
        "state": ON,
        "selected": list(schedule.selected or (SECURITY,)),
        **(asdict(timing) if timing.at else {}),
    }


def read_command() -> str:
    parts = [
        "printf 'boot\\t%s\\n' \"$(cat /proc/sys/kernel/random/boot_id)\"",
        "printf 'uptime\\t%s\\n' \"$(cut -d' ' -f1 /proc/uptime | tr -d .)\"",
        "printf 'apt\\t%s\\n' \"$(apt --version)\"",
        "printf 'dpkg\\t%s\\n' \"$(dpkg --version | head -1)\"",
        "printf 'systemd\\t%s\\n' \"$(systemctl --version | head -1)\"",
        "printf 'holds\\t%s\\n' \"$(apt-mark showhold | tr '\\n' ',')\"",
        "printf 'disk\\t%s\\n' \"$(df -B1 --output=avail / | tail -1)\"",
        "printf 'memory\\t%s\\n' \"$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)\"",
        (
            "printf 'package\\t%s\\n' \"$(dpkg-query -W -f='${db:Status-Status}' "
            'unattended-upgrades 2>/dev/null || true)"'
        ),
        (
            "printf 'version\\t%s\\n' \"$(dpkg-query -W -f='${Version}' "
            'unattended-upgrades 2>/dev/null || true)"'
        ),
        f"printf 'precondition\\t%s\\n' \"$({PRECONDITION_COMMAND})\"",
        f"printf 'settings\\t%s\\n' \"$({SETTINGS_COMMAND})\"",
    ]
    return "; ".join(parts)


def _values(shell: RemoteShell) -> dict[str, str]:
    result = run_root(shell, read_command())
    if result.exit_status != 0 or result.truncated:
        return {}
    allowed = {
        "boot",
        "uptime",
        "apt",
        "dpkg",
        "systemd",
        "holds",
        "disk",
        "memory",
        "package",
        "version",
        "precondition",
        "settings",
    }
    values: dict[str, str] = {}
    for line in result.stdout.splitlines():
        name, separator, value = line.partition("\t")
        if not separator or name not in allowed or name in values:
            return {}
        values[name] = value
    return values


def _collect(shell: RemoteShell) -> CollectedSnapshot:
    from discovery.observations import collect

    return collect(shell)


def _sites(observed: CollectedSnapshot) -> tuple[str, ...]:
    if not observed.sites.observed or observed.sites.value is None:
        return ()
    return tuple(sorted({site.identifier for site in observed.sites.value}))


def inspect(shell: RemoteShell, inputs: PreparationInputs) -> AutoUpdatesEvidence:
    observed = _collect(shell)
    values = _values(shell)
    state = (
        observed.security.value.auto_updates.value
        if observed.security.observed and observed.security.value is not None
        else None
    )
    machine = observed.architecture.value or ""
    deb_arch = _DEB_ARCH.get(machine, "")
    simulation: Simulation | None = None
    simulation_error = ""
    if (
        inputs.schedule_state == ON
        and state is not None
        and not state.package_installed
        and deb_arch
    ):
        result = run_root(shell, simulate_command(ROOTS))
        if result.exit_status == 0 and not result.truncated:
            try:
                simulation = parse_simulation(result.stdout)
            except ValueError:
                simulation_error = "APT's simulation is not in a supported form."
        else:
            simulation_error = "APT could not resolve the installation."
    return AutoUpdatesEvidence(
        state=state,
        standing=observed.standing.standing.value if observed.standing else "",
        machine=machine,
        deb_arch=deb_arch,
        boot_id=values.get("boot", ""),
        uptime_centiseconds=(int(values["uptime"]) if values.get("uptime", "").isdigit() else None),
        apt=values.get("apt", ""),
        dpkg=values.get("dpkg", ""),
        systemd=values.get("systemd", ""),
        held=tuple(part for part in values.get("holds", "").split(",") if part),
        installed_version=(
            values.get("version", "") if values.get("package", "") == "installed" else ""
        ),
        precondition_digest=values.get("precondition", ""),
        settings_digest=values.get("settings", ""),
        disk_bytes=int(values["disk"]) if values.get("disk", "").isdigit() else None,
        memory_kib=int(values["memory"]) if values.get("memory", "").isdigit() else None,
        simulation=simulation,
        simulation_error=simulation_error,
        sites=_sites(observed),
        sites_read=observed.sites.observed,
        cached_sites=cached_sites(observed),
        services=service_states(shell),
        unread=unread_services(observed),
        calendar_known=not inputs.at or calendar_known(shell, inputs),
    )


def _platform_reasons(evidence: AutoUpdatesEvidence) -> list[str]:
    reasons: list[str] = []
    if evidence.standing != Standing.TARGET_STACK.value:
        reasons.append(
            "Set up and verify the host foundation before changing automatic security updates."
        )
    if not evidence.deb_arch:
        reasons.append("The server's architecture is not one Barectl supports.")
    if evidence.apt and not evidence.apt.startswith("apt 3.2."):
        reasons.append("The server is not the supported Ubuntu 26.04 platform.")
    if evidence.dpkg and "version 1.23." not in evidence.dpkg:
        reasons.append("The server is not the supported Ubuntu 26.04 platform.")
    if evidence.systemd and not evidence.systemd.startswith("systemd 259 "):
        reasons.append("The server is not the supported Ubuntu 26.04 platform.")
    if evidence.disk_bytes is not None and evidence.disk_bytes < _MIN_DISK_BYTES:
        reasons.append("The server lacks the free disk a reviewed update change needs.")
    if evidence.memory_kib is not None and evidence.memory_kib < _MIN_MEMORY_KIB:
        reasons.append("The server lacks the free memory a reviewed update change needs.")
    if not valid_digest(evidence.precondition_digest) or not evidence.boot_id:
        reasons.append("The server's automatic-update evidence could not be read.")
    if not valid_digest(evidence.settings_digest):
        reasons.append("The server's allowed update sources could not be read.")
    return reasons


def _transaction(
    evidence: AutoUpdatesEvidence,
) -> tuple[tuple[PackageAction, ...], str, list[str]]:
    refusals: list[str] = []
    simulation = evidence.simulation
    if evidence.simulation_error:
        return (), "", [evidence.simulation_error]
    if simulation is None:
        return (), "", ["APT could not resolve the unattended-upgrades installation."]
    refusals.extend(simulation.problems)
    installed = next(
        (
            transition
            for transition in simulation.transitions
            if transition.action == "Inst" and transition.package == ROOTS[0]
        ),
        None,
    )
    if installed is None:
        refusals.append(
            "APT's simulation does not install unattended-upgrades. Check the package "
            "indexes, then prepare again."
        )
    held = {name.split(":", 1)[0] for name in evidence.held}
    refusals.extend(
        f"{transition.package} is held with apt-mark hold. Release the hold through "
        "ordinary administration, then prepare again."
        for transition in simulation.transitions
        if transition.package in held
    )
    try:
        actions = actions_of(simulation.transitions, evidence.deb_arch)
    except ValueError as error:
        refusals.append(f"{error} This reduced transaction only installs missing packages.")
        return (), installed.version if installed is not None else "", refusals
    return actions, installed.version if installed is not None else "", refusals


def _choice(evidence: AutoUpdatesEvidence) -> str:
    """What Ubuntu installs by itself now, and when."""
    state = evidence.state
    if state is None or not state.enabled or not state.package_installed:
        return "Off"
    return _words(state.schedule.selected or (SECURITY,), update_schedule.timing_of(state.schedule))


def _words(selected: tuple[str, ...], timing: Timing) -> str:
    updates = update_schedule.GROUP_WORDS[selected]
    return f"{updates[0].upper()}{updates[1:]}. {schedule_words(timing)}."


def _details(
    evidence: AutoUpdatesEvidence, inputs: PreparationInputs, version: str, *, install: bool
) -> list[dict[str, str]]:
    state = evidence.state
    last = state.last_upgrade if state is not None else ""
    if state is not None and state.newest_log_age is not None and not last:
        last = f"No result was recorded; the newest log is {state.newest_log_age} seconds old."
    on = inputs.schedule_state == ON
    timing = update_schedule.timing_of(inputs)
    after = _words(inputs.selected, timing) if on else "Off"
    details = [
        {"label": "Automatic updates", "value": f"{_choice(evidence)} → {after}"},
        {
            "label": "Package",
            "value": (
                f"Install unattended-upgrades {version} from the Ubuntu archive."
                if install
                else f"unattended-upgrades {version or 'not installed'}"
            ),
        },
        {
            "label": "Ubuntu's own history",
            "value": last or "No run is recorded in the newest log.",
        },
    ]
    if not on:
        return [
            *details,
            {"label": "Restart", "value": "Nothing is restarted by automatic updates."},
            {"label": "Affected sites", "value": ", ".join(evidence.sites) or "None."},
        ]
    services = updated_services(evidence.services, evidence.sites, evidence.cached_sites)
    return [
        *details,
        {
            "label": "Allowed update sources",
            "value": "\n".join(update_schedule.ALLOWED_ORIGINS[inputs.selected]),
        },
        *(
            [{"label": "Other updates", "value": f"{OTHER_UPDATES} {GRADUAL_UPDATES}"}]
            if OTHER in inputs.selected
            else []
        ),
        {
            "label": "Package lists",
            "value": (
                "Ubuntu refreshes its lists once a day at its own time. A run installs what the "
                "newest lists offer."
            ),
        },
        *([dict(CLOCK_CHANGES)] if inputs.at else []),
        {"label": "Services that can restart", "value": services},
        {"label": "Affected sites", "value": ", ".join(evidence.sites) or "None."},
        {"label": "Restart", "value": RESTART_DISCLOSURE},
    ]


def _refusals(evidence: AutoUpdatesEvidence, inputs: PreparationInputs) -> list[str]:
    state = evidence.state
    refusals = _platform_reasons(evidence)
    if not evidence.sites_read:
        refusals.append(SITES_UNREAD)
    if inputs.schedule_state == ON:
        refusals.extend(
            unread_refusals(
                (
                    *(("running services",) if evidence.services is None else ()),
                    *evidence.unread,
                ),
                "an update can interrupt",
            )
        )
    if inputs.schedule_state not in STATES:
        refusals.append("Choose whether to turn automatic updates on or off.")
    elif state is None:
        refusals.append("The automatic-update settings could not be read. Check the server again.")
    elif inputs.schedule_state == ON:
        if custom := custom_updates(state):
            refusals.extend((*custom, outside_step(state)))
    elif not removable(state):
        kept = [reason for reason in state.outside if reason in update_schedule.KEEPS_UPDATES_ON]
        refusals.extend((*kept, outside_step(state)))
    if inputs.schedule_state == ON and inputs.selected not in update_schedule.ALLOWED_ORIGINS:
        refusals.append("Choose which updates Ubuntu installs by itself.")
    if not evidence.calendar_known:
        refusals.append(unknown_zone(inputs.timezone))
    return refusals


def _installs(state: observation.AutoUpdatesState) -> bool:
    """Ubuntu's own switch does nothing without the package it belongs to."""
    return state.enabled and state.package_installed


def _in_place(
    state: observation.AutoUpdatesState, inputs: PreparationInputs, *, install: bool
) -> bool:
    schedule = state.schedule
    if inputs.schedule_state == OFF:
        return not _installs(state) and set(schedule.observed.values()) <= {"absent"}
    return (
        not install
        and schedule.state == ON
        and not schedule.problem
        and (schedule.selected or (SECURITY,)) == inputs.selected
        and update_schedule.timing_of(schedule) == update_schedule.timing_of(inputs)
    )


def _effect(inputs: PreparationInputs, version: str, *, install: bool) -> str:
    if inputs.schedule_state == OFF:
        return (
            "Turn off Ubuntu's automatic updates and remove the chosen time and update choice. "
            "Other settings on the server stay unchanged."
        )
    updates = update_schedule.GROUP_WORDS[inputs.selected]
    when = schedule_words(update_schedule.timing_of(inputs))
    return " ".join(
        (
            f"Ubuntu installs {updates} by itself. {when}.",
            *([OTHER_UPDATES] if OTHER in inputs.selected else []),
            *(
                [f"Install unattended-upgrades {version} from the Ubuntu archive."]
                if install
                else []
            ),
            RESTART_DISCLOSURE,
        )
    )


def _postconditions(inputs: PreparationInputs) -> tuple[str, ...]:
    if inputs.schedule_state == OFF:
        return (
            "Ubuntu no longer installs updates by itself.",
            "Barectl's own settings are removed; every other setting stays as it was.",
            "Discovery reads the effective setting back from the server alone.",
        )
    return (
        f"Ubuntu installs {update_schedule.GROUP_WORDS[inputs.selected]} by itself.",
        "The server's own timer starts the run, with the dashboard closed."
        + (" A missed run is not made up later." if inputs.at else ""),
        NO_SERVER_RESTART,
        "Every other setting stays as it was.",
        "Discovery reads the effective setting back from the server alone.",
    )


def review(evidence: object, inputs: PreparationInputs) -> ReviewDraft:
    if not isinstance(evidence, AutoUpdatesEvidence):
        raise ValueError("An automatic-updates change needs native evidence.")
    state = evidence.state
    on = inputs.schedule_state == ON
    refusals = _refusals(evidence, inputs)
    install = bool(state is not None and on and not state.package_installed)
    actions: tuple[PackageAction, ...] = ()
    version = evidence.installed_version if state is not None and state.package_installed else ""
    if install:
        actions, version, transaction_refusals = _transaction(evidence)
        refusals.extend(transaction_refusals)
    elif state is not None and state.package_installed and not version:
        refusals.append("The unattended-upgrades version could not be read. Prepare again.")
    unchanged = state is not None and not refusals and _in_place(state, inputs, install=install)
    document: dict[str, object] = {
        "version": 2,
        "body_sha256": BODY_SHA256,
        "state": inputs.schedule_state,
        "selected": list(inputs.selected),
        **asdict(update_schedule.timing_of(inputs)),
        "install": install,
        "package_installed": state.package_installed if state is not None else False,
        "package_version": version,
        "architecture": evidence.machine,
        "deb_arch": evidence.deb_arch,
        "precondition_digest": evidence.precondition_digest,
        # Installing the package adds its own settings.
        "settings_digest": "" if install else evidence.settings_digest,
        "roots": [[ROOTS[0], version]] if install else [],
        "actions": [
            [action.unpack, action.package, action.version, action.architecture]
            for action in actions
        ],
        "details": [] if refusals else _details(evidence, inputs, version, install=install),
    }
    if unchanged:
        document["note"] = (
            "Ubuntu's automatic updates are already set this way."
            if on
            else "Ubuntu's automatic updates are already off."
        )
    return ReviewDraft(
        SLUG,
        "Change which Ubuntu updates install by themselves, and when."
        if on
        else "Turn off Ubuntu's automatic updates.",
        effects=()
        if refusals or unchanged
        else (
            DeclaredEffect(Scope.SERVER, _effect(inputs, version, install=install), evidence.sites),
        ),
        stages=STAGES_ON if on else STAGES_OFF,
        postconditions=() if refusals else _postconditions(inputs),
        refusals=tuple(dict.fromkeys(refusals)),
        sites_read=SITES_READ,
        current_sites=evidence.sites,
        boot_id=evidence.boot_id,
        uptime_centiseconds=evidence.uptime_centiseconds,
        document=document,
    )


def _files(document: dict[str, object]) -> tuple[str, str]:
    """The reviewed text of Barectl's two files; an empty one is removed."""
    chosen = document.get("selected")
    values = {key: document.get(key) for key in ("frequency", "weekday", "at", "timezone")}
    if not isinstance(chosen, list) or not all(isinstance(text, str) for text in values.values()):
        raise ValueError("The automatic-updates review is not a valid immutable selection.")
    timing = Timing(**{key: str(text) for key, text in values.items()})
    selected = tuple(map(str, chosen))
    if document.get("state") == OFF:
        if selected or timing != Timing():
            raise ValueError("The automatic-updates review is not a valid immutable selection.")
        return "", ""
    if selected not in update_schedule.ALLOWED_ORIGINS or (
        timing.timezone and timing.timezone not in zoneinfo.available_timezones()
    ):
        raise ValueError("The automatic-updates review is not a valid immutable selection.")
    return (
        update_schedule.updates_text(selected, timed=timing != Timing()),
        update_schedule.timer_text(timing),
    )


def body(document: dict[str, object], context: BodyContext) -> NativeBody:
    state = document.get("state")
    install = document.get("install")
    version = document.get("package_version")
    digest = document.get("precondition_digest")
    settings = document.get("settings_digest")
    roots = document.get("roots")
    actions = document.get("actions")
    if (
        document.get("version") != 2
        or document.get("body_sha256") != BODY_SHA256
        or state not in STATES
        or type(install) is not bool
        or not isinstance(version, str)
        # Barectl's files can be removed after the package itself is gone.
        or (not version and (state == ON or document.get("package_installed") is not False))
        or not isinstance(digest, str)
        or not valid_digest(digest)
        or not isinstance(settings, str)
        or (settings and not valid_digest(settings))
        or not isinstance(roots, list)
        or not isinstance(actions, list)
    ):
        raise ValueError("The automatic-updates review is not a valid immutable selection.")
    if version:
        check_version(version)
    files = [base64.b64encode(text.encode()).decode() for text in _files(document)]
    approved: list[PackageAction] = []
    if install:
        if (
            len(roots) != 1
            or not isinstance(roots[0], list)
            or len(roots[0]) != 2
            or roots[0][0] != ROOTS[0]
            or roots[0][1] != version
            or not actions
        ):
            raise ValueError("The automatic-updates review names an invalid transaction.")
        check_package(str(roots[0][0]))
        for action in actions:
            if not isinstance(action, list) or len(action) != 4 or type(action[0]) is not bool:
                raise ValueError("The automatic-updates review names invalid actions.")
            approved.append(
                PackageAction(action[0], str(action[1]), str(action[2]), str(action[3]))
            )
        try:
            guard_text = guard(tuple(approved))
        except ValueError as error:
            raise ValueError("The automatic-updates review is not a valid transaction.") from error
        requested = f"{ROOTS[0]}={version}"
    else:
        if roots or actions:
            raise ValueError("The automatic-updates review names a transaction without install.")
        guard_text = ""
        requested = ""
    return NativeBody(
        BODY_BYTES,
        (str(state), digest, requested, guard_text, ROOTS[0], version, settings, *files),
    )


def verify(shell: RemoteShell, stored: ChangeReview) -> bool | None:
    document = stored.document
    body(document, BodyContext("", "", 0))
    observed = observation.collect(shell)
    values = _values(shell)
    if not observed.observed or not values:
        return None
    check = observed.value.auto_updates
    if not check.observed or check.value is None:
        return None
    state = check.value
    settings = str(document["settings_digest"])
    if settings and values.get("settings") != settings:
        return False
    updates, timer = _files(document)
    wanted = {
        name: hashlib.sha256(text.encode()).hexdigest() if text else "absent"
        for name, text in (("updates", updates), ("timer", timer))
    }
    schedule = state.schedule
    if schedule.observed != wanted or schedule.problem:
        return False
    if document["state"] == OFF:
        return not _installs(state)
    return (
        schedule.state == ON
        and schedule.next_us > 0
        and not custom_updates(state)
        and values.get("package") == "installed"
        and values.get("version") == document["package_version"]
    )


SET_AUTOMATIC_SECURITY_UPDATES: Final = ChangeKind(
    SLUG,
    LABEL,
    inspect,
    review,
    body,
    verify,
    refresh_discovery=True,
    input_choices=update_schedule.CHOICES,
    input_shape=InputShape.SERVER_TIMED_SCHEDULE,
    reasons=AUTOMATIC_UPDATES_REASONS,
    body_sources=("security/bodies/automatic_updates.sh",),
)
