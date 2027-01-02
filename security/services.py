"""The services an Ubuntu update can restart, and the sites each of them serves."""

from dataclasses import dataclass
from typing import Final

from discovery.root_read import run_root
from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell

SERVICE_STATE_COMMAND: Final = (
    "for unit in mariadb.service postgresql.service valkey-server.service ssh.service "
    "ssh.socket; do printf '%s\\t%s\\n' \"$unit\" "
    '"$(systemctl is-active "$unit" 2>/dev/null || true)"; done'
)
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


def cache_sites(observed: CollectedSnapshot) -> tuple[str, ...]:
    if not observed.cache.observed or observed.cache.value is None:
        return ()
    return tuple(
        sorted(
            {item.identifier for item in observed.cache.value if item.state in {"on", "partial"}}
        )
    )


def service_states(shell: RemoteShell) -> tuple[tuple[str, str], ...]:
    result = run_root(shell, SERVICE_STATE_COMMAND)
    if result.exit_status != 0 or result.truncated:
        return ()
    rows = (line.partition("\t") for line in result.stdout.splitlines())
    return tuple((unit, state) for unit, _, state in rows if unit and state)


def restarted_services(
    services: tuple[tuple[str, str], ...],
    sites: tuple[str, ...],
    cached: tuple[str, ...],
    packages: set[str] | None = None,
) -> list[str]:
    """Each running service the updates can restart; any of them when none are named."""
    states = dict(services)
    sensitive = packages is None or bool(packages & _RESTART_SENSITIVE)
    lines: list[str] = []
    for service in _SERVICES:
        if states.get(service.unit) != "active":
            continue
        if not (sensitive or (packages or set()) & set(service.owners)):
            continue
        reached = {"sites": sites, "cache": cached}.get(service.scope, ())
        served = ", ".join(reached) if reached else "no sites"
        lines.append(f"{service.label} ({service.unit}): {served}")
    return lines
