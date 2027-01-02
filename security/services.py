"""The services an Ubuntu update can restart, and the sites each of them serves."""

from dataclasses import dataclass
from typing import Final

from databases.observation import specs
from discovery.models import ObservationOutcome
from discovery.root_read import run_root
from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell

SERVICE_STATE_COMMAND: Final = (
    "for unit in mariadb.service postgresql.service valkey-server.service ssh.service "
    "ssh.socket; do printf '%s\\t%s\\n' \"$unit\" "
    '"$(systemctl is-active "$unit" 2>/dev/null || true)"; done'
)
_READ: Final = (ObservationOutcome.OBSERVED, ObservationOutcome.ABSENT)
_RESTART_SENSITIVE: Final = frozenset(
    {"libssl3t64", "libc6", "libsystemd0", "libsystemd-shared", "libgnutls30t64"}
)


@dataclass(frozen=True)
class _Service:
    unit: str
    label: str
    owners: tuple[str, ...]
    # Which sites the service's restart reaches: every site, or sites with an object cache.
    scope: str = ""


_SERVICES: Final = (
    _Service(
        "mariadb.service",
        "Database",
        ("mariadb-server", "mariadb-server-core", "libmariadb3"),
        "sites",
    ),
    _Service(
        "postgresql.service",
        "Database",
        ("postgresql", "postgresql-18", "postgresql-common"),
        "sites",
    ),
    _Service(
        "valkey-server.service",
        "Object cache",
        ("valkey-server", "valkey-tools"),
        "cache",
    ),
    _Service("ssh.service", "SSH", ("openssh-server",)),
    _Service("ssh.socket", "SSH", ("openssh-server",)),
)


def cache_sites(observed: CollectedSnapshot) -> tuple[str, ...] | None:
    """Every site with an object cache, or ``None`` when they could not be read."""
    if observed.cache.outcome not in _READ:
        return None
    return tuple(
        sorted({row.identifier for row in observed.cache.value if row.state in {"on", "partial"}})
    )


def unread_databases(observed: CollectedSnapshot) -> tuple[str, ...]:
    packages = {row.component: row.package.outcome for row in observed.components}
    return tuple(
        spec.label for spec in specs().values() if packages.get(spec.component) not in _READ
    )


def service_states(shell: RemoteShell) -> tuple[tuple[str, str], ...] | None:
    """Each service's state, or ``None`` when any of them could not be read."""
    result = run_root(shell, SERVICE_STATE_COMMAND)
    if result.exit_status != 0 or result.truncated:
        return None
    rows = [line.partition("\t") for line in result.stdout.splitlines()]
    states = tuple((unit, state) for unit, _, state in rows if unit and state)
    return states if {unit for unit, _ in states} == {row.unit for row in _SERVICES} else None


def restarted_services(
    services: tuple[tuple[str, str], ...] | None,
    sites: tuple[str, ...],
    cached: tuple[str, ...] | None,
    packages: set[str] | None = None,
) -> str:
    """Each running service the updates can restart; any of them when none are named."""
    if services is None:
        return "Could not be read. The database, the object cache and SSH can restart."
    states = dict(services)
    sensitive = packages is None or bool(packages & _RESTART_SENSITIVE)
    lines: list[str] = []
    for service in _SERVICES:
        if states.get(service.unit) != "active":
            continue
        if not (sensitive or (packages or set()) & set(service.owners)):
            continue
        reached = {"sites": sites, "cache": cached}.get(service.scope, ())
        served = (
            "its sites could not be read" if reached is None else ", ".join(reached) or "no sites"
        )
        lines.append(f"{service.label} ({service.unit}): {served}")
    return "\n".join(lines) or "None."
