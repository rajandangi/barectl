"""Read-only observations (docs/ssh-connections.md#bounds-and-read-only-commands)."""

import hashlib
import re
import shlex
from collections.abc import Callable
from dataclasses import replace

from automation import observation as automation_observation
from automation import worker_observation
from automation.observation import ObservedSchedule
from automation.worker_observation import ObservedWorker
from backups import observation as backup_observation
from backups.observation import ObservedBackup, OffsiteStorage
from bootstrap.standing import HostJudgment, Standing
from cache import instance as cache_instance
from jobs import observation as jobs_observation
from jobs.observation import JobReading
from laravel import observation as laravel_observation
from logs import journal_retention
from maintenance import observation as maintenance_observation
from maintenance.convention import MAINTENANCE_ROOT
from maintenance.observation import ObservedMaintenance
from operations import native
from operations.check_progress import CheckStage
from runtimes import defaults as runtime_defaults
from runtimes import observation as runtime_observation
from runtimes.catalog import architecture_of
from security import observation as security_observation
from sites import observation as site_observation
from wordpress import observation as wordpress_observation

from ..models import ObservationOutcome
from ..releases import supported
from ..snapshot import (
    CollectedSnapshot,
    FilesystemSize,
    Observation,
    ObservedCache,
    ObservedRelease,
    ObservedSetting,
    ObservedSite,
    OsRelease,
)
from ..ssh import RemoteShell
from . import caddy_email
from .components import _collect_web_stack
from .probes import _Failed, _read_file, _run
from .standing import collect_with_foundation

__all__ = ["collect"]

OS_RELEASE_FILES = ("/etc/os-release", "/usr/lib/os-release")
OS_RELEASE_FIELDS = {"PRETTY_NAME": 200, "NAME": 200, "ID": 100, "VERSION_ID": 100}

ARCH_COMMAND = "uname -m"
CPU_COMMAND = "nproc"
MEMINFO_PATH = "/proc/meminfo"
FILESYSTEM_COMMAND = "df -B1 --output=size,avail,target /"
ARCH_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,100}")
# ASCII only: str.isdigit accepts characters such as "²" that int() rejects.
DIGITS = re.compile(r"[0-9]+")
MAX_CPU_COUNT = 1_000_000
SITES_NOT_READ = "Barectl reads sites only on a host whose standing is Target stack."
JOBS_NOT_READ = "Barectl reads Jobs only on a server set up on its supported stack."


def collect(
    shell: RemoteShell,
    *,
    sites: bool = True,
    releases: bool = False,
    progress: Callable[[CheckStage], None] | None = None,
) -> CollectedSnapshot:
    """docs/adr/0001-configuration-observations-depend-on-package-observation.md

    ``sites`` False skips the hosting-site inventory for a caller that reads only host
    standing and architecture, such as a change preparation or a standing judgment. The
    returned snapshot is transient evidence and its site observation is empty because it
    was not read, so it must not be stored.

    ``releases`` opts a full discovery attempt into the Laravel release inventory; a
    transcribed read keeps it off so recorded command sets stay exact.
    """
    if progress is not None:
        progress(CheckStage.SYSTEM)
    os_release = _collect_os_release(shell)
    architecture = _collect_architecture(shell)
    cpu_count = _collect_cpu_count(shell)
    memory_bytes = _collect_memory(shell)
    filesystem = _collect_filesystem(shell)
    release = (
        supported(os_release.value.id, os_release.value.version_id)
        if os_release.observed and os_release.value
        else None
    )
    if progress is not None:
        progress(CheckStage.SOFTWARE)
    components, installed_packages = _collect_web_stack(shell, release)
    standing, foundation_values = collect_with_foundation(
        shell, os_release, architecture, filesystem, installed_packages
    )
    journal_retention_observation = (
        journal_retention.reconstruct(
            foundation_values.get("journal_retention_file", ""),
            foundation_values.get("journal_system_max_use", ""),
            foundation_values.get("journal_max_retention", ""),
        )
        if foundation_values is not None
        else None
    )
    runtime_architecture = architecture_of(architecture.value or "")
    runtimes: tuple[runtime_observation.RuntimeObservation, ...] = ()
    runtime_warning = ""
    defaults = None
    if standing.standing == Standing.TARGET_STACK and runtime_architecture:
        defaults = runtime_defaults.observations(runtime_defaults.read(shell, runtime_architecture))
        value = runtime_observation.read(shell, "php84", runtime_architecture)
        if value is None:
            runtime_warning = (
                "Runtime evidence is unavailable. Runtime and pool changes "
                "require readable native evidence."
            )
        else:
            runtimes = runtime_observation.observations(value["runtimes"], runtime_architecture)
    if progress is not None:
        progress(CheckStage.SITES)
    hosting = (
        _hosting_sites(shell, standing)
        if sites
        else Observation(ObservationOutcome.OBSERVED, (), "", ())
    )
    release_observation, settings_observation = _hosting_inventories(
        shell, standing, sites=sites, releases=releases
    )
    cache_observation = _hosting_cache(
        shell,
        standing,
        hosting,
        settings_observation,
        sites_requested=sites,
    )
    scheduled = _automation(
        shell,
        standing,
        hosting,
        settings_observation,
        sites=sites,
        releases=releases,
    )
    workers = _workers(
        shell,
        standing,
        hosting,
        release_observation,
        settings_observation,
        sites=sites,
        release_inventory=releases,
    )
    certificate_email, certificate_email_state = "", ""
    if sites and standing.standing == Standing.TARGET_STACK:
        certificate_email_state, certificate_email = caddy_email.read(shell)
    if progress is not None:
        progress(CheckStage.PROTECTION)
    security: Observation[security_observation.SecurityState | None] = (
        security_observation.collect(shell)
        if sites
        else Observation(ObservationOutcome.OBSERVED, (), "", None)
    )
    jobs = _hosting_jobs(shell, standing, sites=sites, releases=releases)
    maintenance = _maintenance(
        shell, readable=bool(foundation_values), sites=sites, releases=releases
    )
    collected = CollectedSnapshot(
        os=os_release,
        architecture=architecture,
        cpu_count=cpu_count,
        memory_bytes=memory_bytes,
        filesystem=filesystem,
        components=components,
        sites=hosting,
        standing=standing,
        runtimes=runtimes,
        runtime_warning=runtime_warning,
        runtime_defaults=defaults,
        releases=release_observation,
        settings=settings_observation,
        cache=cache_observation,
        automation=scheduled,
        workers=workers,
        certificate_email=certificate_email,
        certificate_email_state=certificate_email_state,
        journal_retention=journal_retention_observation,
        security=security,
        jobs=jobs,
        maintenance=maintenance,
    )
    backups, offsite = _hosting_backups(shell, collected, sites=sites)
    return replace(collected, backups=backups, offsite=offsite)


def _maintenance(
    shell: RemoteShell, *, readable: bool, sites: bool, releases: bool
) -> Observation[tuple[ObservedMaintenance, ...]]:
    """The server's own schedules, on a full discovery of a server whose setup can be read.

    They are also read while a run or a failed update keeps the server from being a Target
    stack (docs/php-versions.md#automatic-updates), because that is when they matter.
    """
    if not sites or not releases or not readable:
        return Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ())
    rows = maintenance_observation.read(shell)
    if rows is None:
        return Observation(
            ObservationOutcome.INACCESSIBLE,
            (MAINTENANCE_ROOT,),
            "The server's schedules could not be read. Check the server again.",
            (),
        )
    return Observation(ObservationOutcome.OBSERVED, (MAINTENANCE_ROOT,), "", rows)


def _hosting_jobs(
    shell: RemoteShell, standing: HostJudgment, *, sites: bool, releases: bool
) -> Observation[JobReading]:
    if not sites or not releases or standing.standing != Standing.TARGET_STACK:
        return Observation(ObservationOutcome.ABSENT, (), JOBS_NOT_READ, JobReading())
    reading = jobs_observation.read(shell)
    return Observation(
        ObservationOutcome.OBSERVED,
        (native.RETAINED_STATES, jobs_observation.HISTORY_COMMAND, jobs_observation.OLDEST_COMMAND),
        "",
        reading,
    )


def _hosting_sites(
    shell: RemoteShell, standing: HostJudgment
) -> Observation[tuple[ObservedSite, ...]]:
    if standing.standing == Standing.TARGET_STACK:
        return site_observation.observed_sites(shell)
    return Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ())


def _hosting_backups(
    shell: RemoteShell, collected: CollectedSnapshot, *, sites: bool
) -> tuple[Observation[tuple[ObservedBackup, ...]], Observation[OffsiteStorage | None]]:
    """Each site's backups and the server's offsite setting, on a fully observed host."""
    from databases import observation as database_observation

    absent = Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ())
    if not sites:
        return absent, Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, None)
    if collected.standing is None or collected.standing.standing != Standing.TARGET_STACK:
        return absent, Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, None)
    engines = database_observation.installed_engines(collected)
    engine = engines[0].engine if len(engines) == 1 and engines[0].managed else ""
    architecture = architecture_of(collected.architecture.value or "")
    reading = backup_observation.reading(shell, collected.sites.value, engine, architecture)
    return (
        Observation(
            ObservationOutcome(reading.outcome),
            reading.source,
            reading.warning,
            reading.observations,
        ),
        Observation(
            ObservationOutcome(reading.offsite_outcome),
            reading.source,
            reading.warning if reading.offsite is None else "",
            reading.offsite,
        ),
    )


def _hosting_inventories(
    shell: RemoteShell, standing: HostJudgment, *, sites: bool, releases: bool
) -> tuple[Observation[tuple[ObservedRelease, ...]], Observation[tuple[ObservedSetting, ...]]]:
    """The release and settings inventories, from one Laravel read where both are needed."""
    if not (sites and releases):
        return Observation(ObservationOutcome.OBSERVED, (), "", ()), Observation(
            ObservationOutcome.OBSERVED, (), "", ()
        )
    if standing.standing != Standing.TARGET_STACK:
        absent: Observation[tuple[ObservedSetting, ...]] = Observation(
            ObservationOutcome.ABSENT, (), SITES_NOT_READ, ()
        )
        return Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ()), absent
    inventory = laravel_observation.read(shell)
    if inventory is None:
        return (
            Observation(
                ObservationOutcome.INACCESSIBLE,
                ("/var/www",),
                "The release layout could not be reconstructed.",
                (),
            ),
            Observation(
                ObservationOutcome.INACCESSIBLE,
                ("/var/www",),
                "The settings inventory could not be reconstructed.",
                (),
            ),
        )
    wordpress = wordpress_observation.read(shell)
    if wordpress is None:
        settings = Observation(
            ObservationOutcome.OBSERVED,
            ("/var/www",),
            "The WordPress settings could not be reconstructed.",
            laravel_observation.settings_from(inventory),
        )
    else:
        records = [*laravel_observation.settings_from(inventory)]
        rows = wordpress.get("sites")
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            identifier = str(row["identifier"])
            constants = row.get("constants", [])
            if not isinstance(constants, list):
                continue
            records.extend(
                ObservedSetting(identifier, "wordpress", str(entry["key"]), str(entry["digest"]))
                for entry in constants
                if isinstance(entry, dict)
            )
            cron = row.get("cron")
            if isinstance(cron, dict) and cron.get("disable") in ("true", "false"):
                value = str(cron["disable"])
                records.append(
                    ObservedSetting(
                        identifier,
                        "wordpress",
                        "DISABLE_WP_CRON",
                        hashlib.sha256(value.encode()).hexdigest(),
                        value,
                    )
                )
        settings = Observation(ObservationOutcome.OBSERVED, ("/var/www",), "", tuple(records))
    return laravel_observation.releases_from(inventory), settings


def _laravel_wiring(settings: Observation[tuple[ObservedSetting, ...]]) -> dict[str, str]:
    """Each Laravel site's `.env` cache wiring, from digests only."""
    from cache.laravel import laravel_wiring_digests

    digests: dict[str, dict[str, str]] = {}
    for row in settings.value if settings.observed else ():
        if row.application != "laravel":
            continue
        digests.setdefault(row.identifier, {})[row.key] = row.digest
    return {
        identifier: laravel_wiring_digests(identifier, values)
        for identifier, values in digests.items()
    }


def _hosting_cache(
    shell: RemoteShell,
    standing: HostJudgment,
    sites: Observation[tuple[ObservedSite, ...]],
    settings: Observation[tuple[ObservedSetting, ...]],
    *,
    sites_requested: bool,
) -> Observation[tuple[ObservedCache, ...]]:
    if not sites_requested:
        return Observation(ObservationOutcome.OBSERVED, (), "", ())
    if standing.standing != Standing.TARGET_STACK:
        return Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ())
    value = cache_instance.read(shell)
    if value is None:
        return Observation(
            ObservationOutcome.INACCESSIBLE,
            ("/etc/valkey", "/var/www"),
            "The object cache could not be reconstructed.",
            (),
        )
    return Observation(
        ObservationOutcome.OBSERVED,
        ("/etc/valkey", "/var/www"),
        "",
        cache_instance.observed(value, sites.value, _laravel_wiring(settings)),
    )


def _automation(
    shell: RemoteShell,
    standing: HostJudgment,
    hosting: Observation[tuple[ObservedSite, ...]],
    settings: Observation[tuple[ObservedSetting, ...]],
    *,
    sites: bool,
    releases: bool,
) -> Observation[tuple[ObservedSchedule, ...]]:
    """The scheduled-work inventory, read only on a full discovery of a target host."""
    if not (sites and releases):
        return Observation(ObservationOutcome.OBSERVED, (), "", ())
    if standing.standing != Standing.TARGET_STACK:
        return Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ())
    value = automation_observation.read(shell)
    schedules = automation_observation.observations(
        value,
        sites=hosting.value,
        disable_wp_cron=automation_observation.cron_values(settings),
        laravel={row.identifier for row in settings.value if row.application == "laravel"},
    )
    if schedules is None:
        return Observation(
            ObservationOutcome.INACCESSIBLE,
            ("/etc/systemd/system",),
            "The scheduled tasks could not be read.",
            (),
        )
    return Observation(ObservationOutcome.OBSERVED, ("/etc/systemd/system",), "", schedules)


def _workers(
    shell: RemoteShell,
    standing: HostJudgment,
    hosting: Observation[tuple[ObservedSite, ...]],
    releases: Observation[tuple[ObservedRelease, ...]],
    settings: Observation[tuple[ObservedSetting, ...]],
    *,
    sites: bool,
    release_inventory: bool,
) -> Observation[tuple[ObservedWorker, ...]]:
    """Each Laravel site's queue workers, read only on a full target-host discovery."""
    if not (sites and release_inventory):
        return Observation(ObservationOutcome.OBSERVED, (), "", ())
    if standing.standing != Standing.TARGET_STACK:
        return Observation(ObservationOutcome.ABSENT, (), SITES_NOT_READ, ())
    laravel = frozenset(
        site.identifier
        for site in hosting.value
        if any(release.identifier == site.identifier for release in releases.value)
        or any(
            setting.identifier == site.identifier and setting.application == "laravel"
            for setting in settings.value
        )
    )
    if not laravel:
        return Observation(ObservationOutcome.OBSERVED, ("/etc/systemd/system",), "", ())
    value = worker_observation.read(shell)
    workers = worker_observation.observations(value, sites=hosting.value, laravel=laravel)
    if workers is None:
        return Observation(
            ObservationOutcome.INACCESSIBLE,
            ("/etc/systemd/system",),
            "The queue workers could not be read.",
            (),
        )
    return Observation(ObservationOutcome.OBSERVED, ("/etc/systemd/system",), "", workers)


def _collect_os_release(shell: RemoteShell) -> Observation[OsRelease | None]:
    for path in OS_RELEASE_FILES:
        text = _read_file(shell, path)
        if not isinstance(text, _Failed):
            return _parse_os_release(path, text)
        if not text.missing:
            return Observation(text.status, (path,), text.warning, None)
    return Observation(
        ObservationOutcome.UNSUPPORTED,
        (),
        "The server has neither /etc/os-release nor /usr/lib/os-release, so Barectl "
        "cannot identify the operating system.",
        None,
    )


def _parse_os_release(path: str, text: str) -> Observation[OsRelease | None]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        name, separator, raw = line.strip().partition("=")
        if not separator or name not in OS_RELEASE_FIELDS:
            continue
        try:
            # Values use shell quoting; shlex parses it without executing anything.
            words = shlex.split(raw, comments=False)
        except ValueError:
            continue
        value = " ".join(words).strip()
        if value and value.isprintable():
            fields[name] = value[: OS_RELEASE_FIELDS[name]]
    if not fields.keys() & {"PRETTY_NAME", "NAME", "ID"}:
        return Observation(
            ObservationOutcome.UNSUPPORTED,
            (path,),
            f"{path} does not identify the operating system in a supported format.",
            None,
        )
    release = OsRelease(
        fields.get("PRETTY_NAME", ""),
        fields.get("NAME", ""),
        fields.get("ID", ""),
        fields.get("VERSION_ID", ""),
    )
    return Observation(ObservationOutcome.OBSERVED, (path,), "", release)


def _collect_architecture(shell: RemoteShell) -> Observation[str | None]:
    output = _run(shell, ARCH_COMMAND)
    if isinstance(output, _Failed):
        return Observation(output.status, (ARCH_COMMAND,), output.warning, None)
    value = output.strip()
    if ARCH_PATTERN.fullmatch(value) is None:
        return Observation(
            ObservationOutcome.UNSUPPORTED,
            (ARCH_COMMAND,),
            f"{ARCH_COMMAND} did not report the architecture in a supported format.",
            None,
        )
    return Observation(ObservationOutcome.OBSERVED, (ARCH_COMMAND,), "", value)


def _collect_cpu_count(shell: RemoteShell) -> Observation[int | None]:
    output = _run(shell, CPU_COMMAND)
    if isinstance(output, _Failed):
        return Observation(output.status, (CPU_COMMAND,), output.warning, None)
    text = output.strip()
    count = int(text) if DIGITS.fullmatch(text) else 0
    if not 1 <= count <= MAX_CPU_COUNT:
        return Observation(
            ObservationOutcome.UNSUPPORTED,
            (CPU_COMMAND,),
            f"{CPU_COMMAND} did not report the CPU count in a supported format.",
            None,
        )
    return Observation(ObservationOutcome.OBSERVED, (CPU_COMMAND,), "", count)


def _collect_memory(shell: RemoteShell) -> Observation[int | None]:
    text = _read_file(shell, MEMINFO_PATH)
    if isinstance(text, _Failed) and text.missing:
        return Observation(
            text.status,
            (MEMINFO_PATH,),
            f"The server has no {MEMINFO_PATH}, so Barectl cannot report memory.",
            None,
        )
    if isinstance(text, _Failed):
        return Observation(text.status, (MEMINFO_PATH,), text.warning, None)
    for line in text.splitlines():
        name, _, rest = line.strip().partition(":")
        if name != "MemTotal":
            continue
        parts = rest.split()
        if len(parts) == 2 and parts[1] == "kB" and DIGITS.fullmatch(parts[0]):
            kilobytes = int(parts[0])
            if kilobytes > 0:
                return Observation(
                    ObservationOutcome.OBSERVED, (MEMINFO_PATH,), "", kilobytes * 1024
                )
        break
    return Observation(
        ObservationOutcome.UNSUPPORTED,
        (MEMINFO_PATH,),
        f"{MEMINFO_PATH} did not report memory in a supported format.",
        None,
    )


def _collect_filesystem(shell: RemoteShell) -> Observation[FilesystemSize | None]:
    output = _run(shell, FILESYSTEM_COMMAND)
    if isinstance(output, _Failed):
        return Observation(output.status, (FILESYSTEM_COMMAND,), output.warning, None)
    lines = [line.split() for line in output.splitlines() if line.strip()]
    # The first line is a header; the second describes the root filesystem.
    if len(lines) >= 2 and len(lines[1]) == 3 and lines[1][2] == "/":
        size, avail, _ = lines[1]
        if DIGITS.fullmatch(size) and DIGITS.fullmatch(avail):
            size_bytes, avail_bytes = int(size), int(avail)
            # A full filesystem has no available space, but it always has a size.
            if size_bytes > 0 and avail_bytes <= size_bytes:
                return Observation(
                    ObservationOutcome.OBSERVED,
                    (FILESYSTEM_COMMAND,),
                    "",
                    FilesystemSize(size_bytes, avail_bytes),
                )
    return Observation(
        ObservationOutcome.UNSUPPORTED,
        (FILESYSTEM_COMMAND,),
        "The root filesystem capacity was not reported in a supported format.",
        None,
    )
