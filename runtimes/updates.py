"""Which installed catalog builds a Barectl release can update (docs/php-versions.md).

An update compares the build an entry's Nix profile resolves to with the build this
Barectl release offers for the same entry and architecture. A profile is only updated when
both are recognized; an unknown profile is reported by runtime reconstruction and is never
adopted here. Retired builds stay recognized, so a newer controller can update an older
server's build without first reinstalling the runtime. A build a scheduled update installed
is recognized by its signature and is only replaced by a newer version, never an older one
(ADR 0045).
"""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from discovery.snapshot import CollectedSnapshot, ObservedSite

from .catalog import Architecture, Build, Kind, load
from .signed import version_key

# The entries whose new build needs the stack's own services restarted after their profile
# changes (docs/target-architecture.md#nix).
SERVICE_ENTRIES: tuple[str, ...] = ("caddy", "haproxy")


@dataclass(frozen=True)
class CatalogUpdate:
    """One installed build this release replaces, and what the replacement reaches."""

    entry: str
    kind: Kind
    installed: Build
    offered: Build
    sites: tuple[str, ...] = ()

    @property
    def restarts_service(self) -> bool:
        return self.entry in SERVICE_ENTRIES


def usage_by_entry(sites: Iterable[ObservedSite]) -> dict[str, tuple[str, ...]]:
    """The sites each runtime entry serves, from the site observation."""
    found: dict[str, set[str]] = {}
    for site in sites:
        for entry in (site.php_version, site.node_runtime):
            if entry and site.identifier:
                found.setdefault(entry, set()).add(site.identifier)
    return {entry: tuple(sorted(identifiers)) for entry, identifiers in found.items()}


def signed_builds(snapshot: CollectedSnapshot) -> frozenset[str]:
    """The observed builds the server's own evidence recognized, listed or signed.

    Discovery records a runtime's version only for a recognized build of its entry, and the
    backup read reports a tool it does not recognize as a problem.
    """
    return frozenset(
        (
            *(row.path for row in snapshot.runtimes if row.path and row.version),
            *(snapshot.standing.signed if snapshot.standing else ()),
            *(row.profile for row in snapshot.backups.value if row.tool_recognized),
        )
    )


def installed_builds(
    architecture: Architecture, profiles: Mapping[str, str], signed: Collection[str] = ()
) -> dict[str, Build]:
    """The recognized build each installed profile resolves to.

    ``signed`` holds the unlisted paths whose official signature the server verified.
    """
    recognised: dict[str, Build] = {}
    for entry, path in profiles.items():
        if not path:
            continue
        build = (
            load().recognise(architecture, path)
            if path in signed
            else load().identify(architecture, path)
        )
        if build is not None and build.entry == entry:
            recognised[entry] = build
    return recognised


def updates(
    architecture: Architecture,
    profiles: Mapping[str, str],
    usage: Mapping[str, tuple[str, ...]],
    signed: Collection[str] = (),
) -> tuple[CatalogUpdate, ...]:
    """Every installed profile this release replaces with its offered build, by entry.

    A newer installed build is never replaced. A listed one is also replaced by another build
    of the same version, which an unlisted one is not.
    """
    listed = {build.path for build in load().builds}
    offered = {build.entry: build for build in load().offered(architecture)}
    recognised = installed_builds(architecture, profiles, signed)
    rows = []
    for entry in sorted(recognised):
        current, wanted = recognised[entry], offered.get(entry)
        # A phpredis build follows its PHP runtime and is never updated on its own.
        if wanted is None or current.path == wanted.path or current.kind is Kind.EXTENSION:
            continue
        installed, available = version_key(current.version), version_key(wanted.version)
        if available < installed or (available == installed and current.path not in listed):
            continue
        rows.append(
            CatalogUpdate(
                entry,
                current.kind,
                current,
                wanted,
                usage.get(entry, ()),
            )
        )
    return tuple(rows)
