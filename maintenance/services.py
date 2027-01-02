"""The services and object caches an update or a restart interrupts, as every review names them.

docs/security.md#services-a-review-names. Ubuntu's updates, a restart asked for now and a
scheduled one reach the same services, so what they are called and what could not be read is
decided here once.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from cache import convention as cache_convention
from databases.observation import installed_engines, specs
from discovery.models import ObservationOutcome
from discovery.root_read import run_root
from discovery.snapshot import CollectedSnapshot
from discovery.ssh import RemoteShell

READ: Final = (ObservationOutcome.OBSERVED, ObservationOutcome.ABSENT)
OBJECT_CACHES: Final = "object caches"
WEB_SERVER: Final = "Web server"
_OBJECT_CACHE: Final = "Object cache"
_CACHE_PREFIX: Final = cache_convention.INSTANCE_TEMPLATE.removesuffix(".service")
_CACHE_PACKAGES: Final = frozenset({"valkey-server", "valkey-tools"})
_RESTART_SENSITIVE: Final = frozenset(
    {"libssl3t64", "libc6", "libsystemd0", "libsystemd-shared", "libgnutls30t64"}
)


@dataclass(frozen=True)
class _Service:
    unit: str
    label: str
    owners: tuple[str, ...]
    # Whether every site depends on it.
    sites: bool = False


# Each site's object cache is its own instance; the package's shared unit stays masked.
_SERVICES: Final = (
    _Service(
        "mariadb.service",
        specs()["mariadb"].label,
        ("mariadb-server", "mariadb-server-core", "libmariadb3"),
        sites=True,
    ),
    _Service(
        "postgresql.service",
        specs()["postgresql"].label,
        ("postgresql", "postgresql-18", "postgresql-common"),
        sites=True,
    ),
    _Service("ssh.service", "SSH", ("openssh-server",)),
    _Service("ssh.socket", "SSH", ("openssh-server",)),
)
SERVICE_STATE_COMMAND: Final = (
    f"for unit in {' '.join(row.unit for row in _SERVICES)}; do printf '%s\\t%s\\n' \"$unit\" "
    '"$(systemctl is-active "$unit" 2>/dev/null || true)"; done'
)


def cached_sites(observed: CollectedSnapshot) -> tuple[str, ...] | None:
    """Every site with an object cache of any kind, or ``None`` when they could not be read."""
    if observed.cache.outcome not in READ:
        return None
    return tuple(sorted({row.identifier for row in observed.cache.value if row.state != "off"}))


def unread_services(observed: CollectedSnapshot) -> tuple[str, ...]:
    """What may run on the server without a review being able to name it."""
    packages = {row.component: row.package.outcome for row in observed.components}
    return (
        *(spec.label for spec in specs().values() if packages.get(spec.component) not in READ),
        *(() if observed.cache.outcome in READ else (OBJECT_CACHES,)),
    )


def unread_refusals(names: Iterable[str], interrupts: str) -> tuple[str, ...]:
    """Why a schedule cannot be turned on. ``interrupts`` completes "everything …"."""
    return tuple(
        f"The server's {name} could not be read, so this review cannot name everything "
        f"{interrupts}. Check the server again, then prepare a new review."
        for name in names
    )


def service_states(shell: RemoteShell) -> tuple[tuple[str, str], ...] | None:
    """Each service's state, or ``None`` when any of them could not be read."""
    result = run_root(shell, SERVICE_STATE_COMMAND)
    if result.exit_status != 0 or result.truncated:
        return None
    rows = [line.partition("\t") for line in result.stdout.splitlines()]
    states = tuple((unit, state) for unit, _, state in rows if unit and state)
    return states if {unit for unit, _ in states} == {row.unit for row in _SERVICES} else None


def cache_unit(site: str) -> str:
    return f"{_CACHE_PREFIX}{site}.service"


def service_name(unit: str) -> str:
    """What an operator calls one service."""
    instance = unit.rsplit("@", 1)[-1].removesuffix(".service")
    for prefix, name in (
        ("haproxy-site@", "Site proxy"),
        ("php-fpm-site-", "PHP"),
        (_CACHE_PREFIX, _OBJECT_CACHE),
    ):
        if unit.startswith(prefix):
            return f"{name} for {instance}"
    if unit == "caddy.service":
        return WEB_SERVER
    return next((spec.label for spec in specs().values() if unit in spec.units), "Service")


def updated_services(
    services: tuple[tuple[str, str], ...] | None,
    sites: tuple[str, ...],
    cached: tuple[str, ...] | None,
    packages: set[str] | None = None,
) -> str:
    """Each service Ubuntu updates can restart; any of them when no packages are named."""
    sensitive = packages is None or bool(packages & _RESTART_SENSITIVE)
    named = packages or set()
    lines: list[str] = []
    if services is None:
        lines.append("Could not be read. The database, the object caches and SSH can restart.")
    states = dict(services or ())
    for service in _SERVICES:
        if states.get(service.unit) == "active" and (sensitive or named & set(service.owners)):
            served = ", ".join(sites if service.sites else ()) or "no sites"
            lines.append(f"{service.label} ({service.unit}): {served}")
    if sensitive or named & _CACHE_PACKAGES:
        # An instance that is stopped now can run again before the update does.
        lines.extend(f"{_OBJECT_CACHE} ({cache_unit(site)}): {site}" for site in cached or ())
        if cached is None and services is not None:
            lines.append(f"{_OBJECT_CACHE}: its sites could not be read")
    return "\n".join(lines) or "None."


def stopped_services(observed: CollectedSnapshot, sites: tuple[str, ...]) -> str:
    """Everything that stops and starts with the server, by name."""
    return "\n".join(
        (
            WEB_SERVER,
            *(("The web serving and PHP of every site",) if sites else ()),
            *(engine.label for engine in installed_engines(observed)),
            *(service_name(cache_unit(site)) for site in cached_sites(observed) or ()),
        )
    )
