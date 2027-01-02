"""Read and recognise a site's backups from native evidence (Phase D #396).

One bounded root read answers the restic profile, each site's root-only repository and
server key, whether its site database exists, and the newest safe result line in the
journal. The controller validates the answer strictly; no page runs restic or opens a
repository.
"""

import importlib.resources
import json
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from discovery.root_read import run_root
from discovery.ssh import RemoteShell
from operations import native
from runtimes.catalog import Architecture, load
from runtimes.observation import with_signed
from runtimes.signed import named_version
from sites import observation as site_observation

from . import convention

if TYPE_CHECKING:
    from discovery.snapshot import ObservedSite

READ_SOURCE: Final = (
    importlib.resources.files("databases").joinpath("binding.py").read_text()
    + "\n"
    + with_signed(importlib.resources.files("backups.bodies").joinpath("observe.py").read_text())
)
UNKNOWN_TOOL: Final = "The backup tool is outside supported settings."
MAX_SITES: Final = 64
MAX_PROBLEMS: Final = 8
MAX_POINTS: Final = 500
# Jobs reads a bounded number of runs and schedules from the one passive read (#286).
MAX_RUNS: Final = 6
MAX_TIMERS_PER_SITE: Final = 5
RUN_KINDS: Final = frozenset({"capture", "copy", "check", "cleanup"})
TIMER_WORKS: Final = frozenset({"backup", "check", "cleanup"})
TIMER_LOCATIONS: Final = frozenset({"", "onsite", "offsite"})
CLEANUP_KEYS: Final = frozenset({"deleted", "kept", "skipped", "failed"})
CLASSES: Final = frozenset({"succeeded", "partial", "failed", "refused", "lock_busy"})
POINT: Final = re.compile(r"[0-9a-f]{16}")
DIGEST: Final = re.compile(r"[0-9a-f]{64}")
ISO: Final = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


# The full or files capture reasons that leave a site paused. The preparation gate and the
# Backups section read this one set, so a paused card and its reopening note cannot drift.
PAUSE_REASONS: Final = frozenset(
    {
        "backup_paused",
        "backup_dump",
        "backup_files",
        "backup_idle",
        "backup_gate",
        "backup_verify",
        "backup_partial",
        "automation_restore",
    }
)


def saved(result_class: str, snapshots: int) -> bool:
    """Whether a capture left a recovery point.

    A partial capture with no snapshot stopped before it copied anything, for example at
    its fence or its maintenance gate, so it names no point to restore (#590).
    """
    return result_class == "succeeded" or (result_class == "partial" and snapshots > 0)


@dataclass(frozen=True)
class BackupResult:
    """One safe result line the unit printed, as discovery read it."""

    result_class: str
    reason: str
    scope: str
    origin: str
    at: str
    point: str
    snapshots: int
    size: int
    # Whether the capture's offsite copy finished: "" when offsite is not configured.
    offsite: str = ""

    @property
    def time(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.at)
        except ValueError:
            return None

    @property
    def succeeded(self) -> bool:
        return saved(self.result_class, self.snapshots)


def stopped_by_pause(result: BackupResult | None) -> bool:
    """Whether the last backup or restore interrupted a site by pausing it."""
    if result is None:
        return False
    return result.reason.startswith("restore_") or (
        result.scope in ("full", "files") and result.reason in PAUSE_REASONS
    )


@dataclass(frozen=True)
class ConnectedSource:
    """One source site repository a connected offsite storage opened read-only (#408).

    ``points`` is the bounded listing last read when the storage was connected. It is a
    stale observation for the page, never authority: a restore re-lists the repository under
    its lock before it changes anything.
    """

    identifier: str
    rows: tuple[dict[str, object], ...] = ()
    problem: str = ""

    @property
    def read(self) -> bool:
        return not self.problem

    def points(self) -> tuple[dict[str, object], ...]:
        """The bounded recovery points in the last listing, grouped per part."""
        from . import check

        parsed = check.parse_listing(json.dumps(list(self.rows)))
        return tuple(check.points(parsed)) if parsed is not None else ()


@dataclass(frozen=True)
class OffsiteStorage:
    """The server's non-secret offsite location and whether its files are supported."""

    provider: str = ""
    bucket: str = ""
    region: str = ""
    endpoint: str = ""
    prefix: str = ""
    prune: bool = False
    problem: str = ""
    # The source sites a Connect existing backup storage review opened read-only (#408).
    sources: tuple[ConnectedSource, ...] = ()

    @property
    def configured(self) -> bool:
        return bool(self.provider) and not self.problem

    @property
    def label(self) -> str:
        return convention.PROVIDER_LABELS.get(self.provider, self.provider)


@dataclass(frozen=True)
class OffsiteCopy:
    """One copy run's safe result line, read from the journal."""

    result_class: str
    reason: str
    point: str
    at: str

    @property
    def copied(self) -> bool:
        return self.result_class == "succeeded"


@dataclass(frozen=True)
class IntegrityFinding:
    """One weekly integrity run's safe result line for one location (#405)."""

    location: str
    result_class: str
    reason: str
    at: str
    point: str
    checked: int
    snapshots: int
    size: int
    subset: str

    @property
    def time(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.at)
        except ValueError:
            return None

    @property
    def verified(self) -> bool:
        """Only a successful read-back of a named point makes it verified."""
        return self.result_class == "succeeded" and bool(self.point)


@dataclass(frozen=True)
class CleanupCounts:
    """One cleanup run's deleted, kept, skipped and failed point counts."""

    deleted: int = 0
    kept: int = 0
    skipped: int = 0
    failed: int = 0


@dataclass(frozen=True)
class BackupRun:
    """One safe result line for one run, as Jobs reads it (#286).

    ``result_class`` is empty when the server kept no result line for a run systemd says
    fired: Jobs words that as Could not confirm and never as success or failure.
    """

    kind: str
    result_class: str = ""
    reason: str = ""
    at: str = ""
    point: str = ""
    scope: str = ""
    origin: str = ""
    snapshots: int = 0
    size: int = 0
    offsite: str = ""
    location: str = ""
    checked: int = 0
    subset: str = ""
    onsite: CleanupCounts | None = None
    offsite_counts: CleanupCounts | None = None

    @property
    def time(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.at)
        except ValueError:
            return None

    @property
    def short_point(self) -> str:
        return self.point[:8]

    @property
    def saved(self) -> bool:
        return saved(self.result_class, self.snapshots)


@dataclass(frozen=True)
class BackupTimer:
    """One site's backup, check or cleanup timer, from systemd only (#286).

    A missing timer is not in the tuple at all: Jobs shows it as unknown and never
    invents a schedule. ``on`` is the timer being enabled and reporting a next elapse.
    """

    work: str
    location: str = ""
    on: bool = False
    next_elapse_us: int = 0
    last_trigger_us: int = 0

    @property
    def next_at(self) -> datetime | None:
        return _from_microseconds(self.next_elapse_us)

    @property
    def last_at(self) -> datetime | None:
        return _from_microseconds(self.last_trigger_us)


def _from_microseconds(microseconds: int) -> datetime | None:
    if microseconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(microseconds / 1_000_000, tz=UTC)
    except OverflowError, OSError, ValueError:
        return None


@dataclass(frozen=True)
class ObservedBackup:
    """One site's backup setup, from one snapshot's native evidence."""

    identifier: str
    profile: str = ""
    repository: bool = False
    key: bool = False
    problems: tuple[str, ...] = ()
    database: bool = False
    database_problem: str = ""
    last: BackupResult | None = None
    offsite: OffsiteStorage | None = None
    copy: OffsiteCopy | None = None
    integrity: tuple[IntegrityFinding, ...] = ()
    # Additive Phase D evidence for Jobs (#286): recent runs and the site's timers.
    runs: tuple[BackupRun, ...] = ()
    timers: tuple[BackupTimer, ...] = ()
    # The bounded read dropped older evidence; Jobs says the list is incomplete.
    runs_truncated: bool = False
    timers_truncated: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.profile) and self.repository and self.key and not self.problems

    @property
    def tool_recognized(self) -> bool:
        """Whether the server read found a listed or officially signed restic build."""
        return bool(self.profile) and UNKNOWN_TOOL not in self.problems

    @property
    def restic_version(self) -> str:
        if not self.tool_recognized:
            return ""
        build = next(
            (
                item
                for item in load().builds
                if item.entry == convention.RESTIC_ENTRY and item.path == self.profile
            ),
            None,
        )
        return build.version if build else named_version(convention.RESTIC_ENTRY, self.profile)


@dataclass(frozen=True)
class BackupReading:
    observations: tuple[ObservedBackup, ...] = ()
    warning: str = ""
    outcome: str = "observed"
    source: tuple[str, ...] = field(default_factory=tuple)
    offsite: OffsiteStorage | None = None
    offsite_outcome: str = "absent"


def known_profiles(architecture: Architecture | None) -> tuple[str, ...]:
    if architecture is None:
        return ()
    return tuple(
        build.path
        for build in load().builds
        if build.entry == convention.RESTIC_ENTRY and build.architecture == architecture
    )


def offered_restic(architecture: Architecture | None) -> tuple[str, str]:
    if architecture is None:
        return "", ""
    build = next(
        (item for item in load().offered(architecture) if item.entry == convention.RESTIC_ENTRY),
        None,
    )
    return (build.path, build.version) if build is not None else ("", "")


def read_command(identifiers: Sequence[str], engine: str, architecture: Architecture | None) -> str:
    payload = json.dumps(
        {
            "engine": engine,
            "sites": list(identifiers),
            "known": list(known_profiles(architecture)),
        },
        separators=(",", ":"),
    )
    command = site_observation.python_command(READ_SOURCE, (payload,))
    return "sh -c " + shlex_quote("; ".join([*native.read_lock_steps(), "exec " + command]))


def shlex_quote(value: str) -> str:
    import shlex

    return shlex.quote(value)


def read(
    shell: RemoteShell, identifiers: Sequence[str], engine: str, architecture: Architecture | None
) -> dict[str, object] | None:
    result = run_root(shell, read_command(identifiers, engine, architecture))
    if result.exit_status or result.truncated:
        return None
    try:
        value: object = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(value, dict) or not valid(value, identifiers):
        return None
    return value


REMOVED_LIMIT: Final = 8
REMOVED_NAME: Final = re.compile(r"[a-z][a-z0-9]{2,23}")

# The repositories a removed site leaves behind are evidence no passive read names: the
# read above answers for observed sites only. One bounded root read lists every repository
# a site once had; the controller intersects it with the sites it observed (Phase D #407).
REMOVED_SCRIPT: Final = (
    'for d in /var/lib/barectl-backups/*; do [ -d "$d/onsite" ] || continue; '
    '[ -f "$d/onsite/config" ] || continue; n=${d##*/}; '
    '[ -f "/etc/barectl/backups/$n.key" ] || continue; printf "%s\\n" "$n"; done '
    "| LC_ALL=C sort | /usr/bin/head -c 4097"
)


def removed_command() -> str:
    return "sh -c " + shlex.quote("; ".join([*native.read_lock_steps(), REMOVED_SCRIPT]))


def removed(shell: RemoteShell, current: Sequence[str]) -> tuple[str, ...] | None:
    """The site identifiers whose repository remains but whose site no longer exists."""
    result = run_root(shell, removed_command())
    if result.exit_status or result.truncated or len(result.stdout) > 4096:
        return None
    names = [line for line in result.stdout.splitlines() if line]
    if (
        len(names) > REMOVED_LIMIT
        or not all(REMOVED_NAME.fullmatch(name) is not None for name in names)
        or names != sorted(set(names))
    ):
        return None
    present = set(current)
    return tuple(name for name in names if name not in present)


def valid(value: dict[str, object], identifiers: Sequence[str]) -> bool:
    if value.get("version") != 1 or set(value) not in (
        {"version", "sites"},
        {"version", "sites", "offsite"},
    ):
        return False
    if "offsite" in value and not (value["offsite"] is None or _valid_offsite(value["offsite"])):
        return False
    rows = value.get("sites")
    return (
        isinstance(rows, list)
        and len(rows) == len(identifiers)
        and [row.get("identifier") for row in rows if isinstance(row, dict)] == list(identifiers)
        and all(_valid_site(row) for row in rows)
    )


_SITE_KEYS = {
    "identifier",
    "profile",
    "repository",
    "key",
    "problems",
    "database",
    "database_problem",
    "last",
}


INTEGRITY_LOCATIONS: Final = ("onsite", "offsite")
INTEGRITY_SUBSET: Final = re.compile(r"[0-9]{1,3}/[0-9]{1,3}\Z")


def _valid_site(value: object) -> bool:
    if not isinstance(value, dict) or not set(value) <= _SITE_KEYS | {
        "copy",
        "integrity",
        "runs",
        "timers",
        "runs_truncated",
        "timers_truncated",
    }:
        return False
    if not set(value) >= _SITE_KEYS:
        return False
    if "copy" in value and not (value["copy"] is None or _valid_copy(value["copy"])):
        return False
    if "integrity" in value and not _valid_integrity(value["integrity"]):
        return False
    if "runs" in value and not _valid_runs(value["runs"]):
        return False
    if "timers" in value and not _valid_timers(value["timers"]):
        return False
    for key in ("runs_truncated", "timers_truncated"):
        if key in value and type(value[key]) is not bool:
            return False
    return (
        isinstance(value["identifier"], str)
        and convention.SITE_IDENTIFIER.fullmatch(value["identifier"]) is not None
        and isinstance(value["profile"], str)
        and (value["profile"] == "" or value["profile"].startswith("/nix/store/"))
        and type(value["repository"]) is bool
        and type(value["key"]) is bool
        and isinstance(value["problems"], list)
        and len(value["problems"]) <= MAX_PROBLEMS
        and all(isinstance(item, str) and len(item) <= 200 for item in value["problems"])
        and type(value["database"]) is bool
        and isinstance(value["database_problem"], str)
        and len(value["database_problem"]) <= 500
        and (value["last"] is None or _valid_result(value["last"]))
    )


_OFFSITE_KEYS = {
    "provider",
    "bucket",
    "region",
    "endpoint",
    "prefix",
    "prune",
    "problem",
}


def _valid_offsite(value: object) -> bool:
    if (
        not isinstance(value, dict)
        or set(value)
        not in (
            _OFFSITE_KEYS,
            _OFFSITE_KEYS | {"sites"},
            _OFFSITE_KEYS | {"sites", "sources"},
        )
        or not _valid_sources(value.get("sites"), value.get("sources"))
    ):
        return False
    return bool(
        isinstance(value["provider"], str)
        and value["provider"] in ("", *convention.PROVIDERS)
        and isinstance(value["bucket"], str)
        and len(value["bucket"]) <= 63
        and isinstance(value["region"], str)
        and len(value["region"]) <= 32
        and isinstance(value["endpoint"], str)
        and len(value["endpoint"]) <= 200
        and isinstance(value["prefix"], str)
        and len(value["prefix"]) <= 200
        and type(value["prune"]) is bool
        and isinstance(value["problem"], str)
        and len(value["problem"]) <= 500
    )


def _valid_sources(sites: object, sources: object) -> bool:
    if sites is None and sources is None:
        return True
    if (
        not isinstance(sites, list)
        or len(sites) > MAX_SITES
        or not all(
            isinstance(site, str) and convention.SITE_IDENTIFIER.fullmatch(site) for site in sites
        )
        or len(set(sites)) != len(sites)
    ):
        return False
    if sources is None:
        return True
    return bool(
        isinstance(sources, list)
        and len(sources) <= MAX_SITES
        and all(
            isinstance(row, dict)
            and set(row) == {"site", "rows", "problem"}
            and isinstance(row["site"], str)
            and row["site"] in sites
            and isinstance(row["rows"], list)
            and len(row["rows"]) <= MAX_POINTS
            and all(isinstance(point, dict) for point in row["rows"])
            and isinstance(row["problem"], str)
            and len(row["problem"]) <= 500
            for row in sources
        )
        and len({row["site"] for row in sources}) == len(sources)
    )


_FINDING_KEYS = {
    "location",
    "class",
    "reason",
    "at",
    "point",
    "checked",
    "snapshots",
    "bytes",
    "subset",
}


def _valid_integrity(value: object) -> bool:
    if value is None:
        return True
    if not isinstance(value, dict) or set(value) != {"onsite", "offsite"}:
        return False
    return all(
        item is None or (isinstance(item, dict) and _valid_finding(item, location))
        for location, item in value.items()
    )


def _valid_finding(value: dict[str, object], location: str) -> bool:
    return bool(
        set(value) == _FINDING_KEYS
        and value["location"] == location
        and value["class"] in CLASSES
        and isinstance(value["reason"], str)
        and len(value["reason"]) <= 500
        and isinstance(value["at"], str)
        and (value["at"] == "" or ISO.fullmatch(value["at"]) is not None)
        and isinstance(value["point"], str)
        and (value["point"] == "" or POINT.fullmatch(value["point"]) is not None)
        and type(value["checked"]) is int
        and 0 <= value["checked"] <= 10_000
        and type(value["snapshots"]) is int
        and 0 <= value["snapshots"] <= 16
        and type(value["bytes"]) is int
        and value["bytes"] >= 0
        and isinstance(value["subset"], str)
        and (value["subset"] == "" or INTEGRITY_SUBSET.fullmatch(value["subset"]) is not None)
    )


def _valid_copy(value: object) -> bool:
    return bool(
        isinstance(value, dict)
        and set(value) == {"class", "reason", "point", "at"}
        and value["class"] in ("succeeded", "partial", "failed", "refused", "lock_busy")
        and isinstance(value["reason"], str)
        and len(value["reason"]) <= 500
        and isinstance(value["point"], str)
        and (value["point"] == "" or POINT.fullmatch(value["point"]) is not None)
        and isinstance(value["at"], str)
        and (value["at"] == "" or ISO.fullmatch(value["at"]) is not None)
    )


_RESULT_KEYS = {"class", "reason", "scope", "origin", "at", "point", "snapshots", "bytes"}


def _valid_result(value: object) -> bool:
    if not isinstance(value, dict) or set(value) not in (_RESULT_KEYS, _RESULT_KEYS | {"offsite"}):
        return False
    if "offsite" in value and value["offsite"] not in ("", "copied", "failed"):
        return False
    return bool(
        value["class"] in CLASSES
        and isinstance(value["reason"], str)
        and len(value["reason"]) <= 500
        and (value["scope"] == "" or value["scope"] in convention.SCOPES)
        and (value["origin"] == "" or value["origin"] in convention.ORIGINS)
        and (value["at"] == "" or (isinstance(value["at"], str) and ISO.fullmatch(value["at"])))
        and (
            value["point"] == ""
            or (isinstance(value["point"], str) and POINT.fullmatch(value["point"]))
        )
        and type(value["snapshots"]) is int
        and 0 <= value["snapshots"] <= 16
        and type(value["bytes"]) is int
        and value["bytes"] >= 0
    )


_RUN_COMMON = {"kind", "class", "reason", "at"}
_RUN_KEYS: Final = {
    "capture": _RUN_COMMON | {"point", "scope", "origin", "snapshots", "bytes", "offsite"},
    "copy": _RUN_COMMON | {"point"},
    "check": _RUN_COMMON | {"point", "location", "checked", "snapshots", "bytes", "subset"},
    "cleanup": _RUN_COMMON | {"onsite", "offsite"},
}


def _valid_runs(value: object) -> bool:
    return bool(
        isinstance(value, list)
        and len(value) <= MAX_RUNS
        and all(_valid_run(item) for item in value)
    )


def _valid_run(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    kind = value.get("kind")
    if not isinstance(kind, str) or kind not in RUN_KINDS or set(value) != _RUN_KEYS[kind]:
        return False
    if value["class"] not in (*CLASSES, ""):
        return False
    if not isinstance(value["reason"], str) or len(value["reason"]) > 500:
        return False
    if not isinstance(value["at"], str) or (value["at"] and ISO.fullmatch(value["at"]) is None):
        return False
    if kind == "capture":
        return bool(
            isinstance(value["point"], str)
            and (value["point"] == "" or POINT.fullmatch(value["point"]))
            and (value["scope"] == "" or value["scope"] in convention.SCOPES)
            and (value["origin"] == "" or value["origin"] in convention.ORIGINS)
            and type(value["snapshots"]) is int
            and 0 <= value["snapshots"] <= 16
            and type(value["bytes"]) is int
            and value["bytes"] >= 0
            and value["offsite"] in ("", "copied", "failed")
        )
    if kind == "copy":
        return bool(
            isinstance(value["point"], str)
            and (value["point"] == "" or POINT.fullmatch(value["point"]))
        )
    if kind == "check":
        return bool(
            value["location"] in ("onsite", "offsite")
            and isinstance(value["point"], str)
            and (value["point"] == "" or POINT.fullmatch(value["point"]))
            and type(value["checked"]) is int
            and 0 <= value["checked"] <= 10_000
            and type(value["snapshots"]) is int
            and 0 <= value["snapshots"] <= 16
            and type(value["bytes"]) is int
            and value["bytes"] >= 0
            and isinstance(value["subset"], str)
            and (value["subset"] == "" or INTEGRITY_SUBSET.fullmatch(value["subset"]) is not None)
        )
    return bool(_valid_counts(value["onsite"]) and _valid_counts(value["offsite"]))


def _valid_counts(value: object) -> bool:
    return bool(
        isinstance(value, dict)
        and set(value) == CLEANUP_KEYS
        and all(type(item) is int and 0 <= item <= 10_000 for item in value.values())
    )


def _valid_timers(value: object) -> bool:
    return bool(
        isinstance(value, list)
        and len(value) <= MAX_TIMERS_PER_SITE
        and all(_valid_timer(item) for item in value)
    )


def _valid_timer(value: object) -> bool:
    return bool(
        isinstance(value, dict)
        and set(value) == {"work", "location", "on", "next", "last"}
        and value["work"] in TIMER_WORKS
        and value["location"] in TIMER_LOCATIONS
        and type(value["on"]) is bool
        and type(value["next"]) is int
        and 0 <= value["next"] <= 10**17
        and type(value["last"]) is int
        and 0 <= value["last"] <= 10**17
    )


def observations(
    value: dict[str, object] | None, sites: Sequence[ObservedSite]
) -> tuple[ObservedBackup, ...] | None:
    if value is None:
        return None
    rows = value.get("sites")
    if not isinstance(rows, list):
        return None
    by_identifier = {str(row["identifier"]): row for row in rows if isinstance(row, dict)}
    offsite = offsite_of(value)
    result: list[ObservedBackup] = []
    for site in sites:
        if not site.identifier:
            continue
        row = by_identifier.get(site.identifier)
        if row is None:
            continue
        result.append(_observation(row, offsite))
    return tuple(result)


def one(value: dict[str, object] | None, identifier: str) -> ObservedBackup | None:
    """One site's backup setup from one read, without a site observation to name it."""
    if value is None:
        return None
    rows = value.get("sites")
    if not isinstance(rows, list):
        return None
    row = next(
        (item for item in rows if isinstance(item, dict) and item.get("identifier") == identifier),
        None,
    )
    return _observation(row, offsite_of(value)) if isinstance(row, dict) else None


def _observation(row: dict[str, object], offsite: OffsiteStorage | None) -> ObservedBackup:
    last = row.get("last")
    copy = row.get("copy")
    problems = row.get("problems")
    timers = timers_of(row)
    runs = with_missing_runs(runs_of(row), timers)
    return ObservedBackup(
        str(row["identifier"]),
        str(row["profile"]),
        bool(row["repository"]),
        bool(row["key"]),
        tuple(str(item) for item in problems) if isinstance(problems, list) else (),
        bool(row["database"]),
        str(row["database_problem"]),
        _result(last) if isinstance(last, dict) else None,
        offsite,
        _copy(copy) if isinstance(copy, dict) else None,
        integrity_of(row),
        runs,
        timers,
        row.get("runs_truncated") is True,
        row.get("timers_truncated") is True,
    )


def runs_of(row: dict[str, object]) -> tuple[BackupRun, ...]:
    """The site's recent safe result lines, newest first."""
    value = row.get("runs")
    if not isinstance(value, list):
        return ()
    return tuple(run for item in value if (run := run_of(item)) is not None)


def run_of(value: object) -> BackupRun | None:
    if not isinstance(value, dict) or not _valid_run(value):
        return None
    kind = str(value["kind"])
    return BackupRun(
        kind,
        str(value["class"]),
        str(value["reason"]),
        str(value["at"]),
        str(value.get("point", "")),
        str(value.get("scope", "")),
        str(value.get("origin", "")),
        int(str(value.get("snapshots", 0))),
        int(str(value.get("bytes", 0))),
        str(value.get("offsite", "")),
        str(value.get("location", "")),
        int(str(value.get("checked", 0))),
        str(value.get("subset", "")),
        _counts(value.get("onsite")) if kind == "cleanup" else None,
        _counts(value.get("offsite")) if kind == "cleanup" else None,
    )


def _counts(value: object) -> CleanupCounts | None:
    if not isinstance(value, dict) or not _valid_counts(value):
        return None
    return CleanupCounts(
        int(str(value["deleted"])),
        int(str(value["kept"])),
        int(str(value["skipped"])),
        int(str(value["failed"])),
    )


def timers_of(row: dict[str, object]) -> tuple[BackupTimer, ...]:
    """The site's timer evidence, with no entry for a timer systemd does not report."""
    value = row.get("timers")
    if not isinstance(value, list):
        return ()
    return tuple(timer for item in value if (timer := timer_of(item)) is not None)


def timer_of(value: object) -> BackupTimer | None:
    if not isinstance(value, dict) or not _valid_timer(value):
        return None
    return BackupTimer(
        str(value["work"]),
        str(value["location"]),
        value["on"] is True,
        int(str(value["next"])),
        int(str(value["last"])),
    )


def with_missing_runs(
    runs: Sequence[BackupRun], timers: Sequence[BackupTimer]
) -> tuple[BackupRun, ...]:
    """Add one Could not confirm run when a timer fired without a matching result line.

    systemd's last trigger is the only evidence that such a run happened. It is never
    turned into a success or a failure.
    """
    found = list(runs)
    for timer in timers:
        last = timer.last_at
        if last is None:
            continue
        kind = "capture" if timer.work == "backup" else timer.work
        matched = any(
            run.kind == kind
            and (timer.work == "cleanup" or not timer.location or run.location == timer.location)
            and run.time is not None
            and abs((run.time - last).total_seconds()) <= 15 * 60
            for run in found
        )
        if matched:
            continue
        found.append(BackupRun(kind, at=last.isoformat(), location=timer.location))
    found.sort(
        key=lambda run: (run.time is not None, run.time or datetime.min.replace(tzinfo=UTC)),
        reverse=True,
    )
    return tuple(found)


def integrity_of(row: dict[str, object]) -> tuple[IntegrityFinding, ...]:
    """Every location's newest integrity finding on one observed site, if any."""
    value = row.get("integrity")
    if not isinstance(value, dict):
        return ()
    findings: list[IntegrityFinding] = []
    for location in INTEGRITY_LOCATIONS:
        item = value.get(location)
        if isinstance(item, dict):
            finding = finding_of(item, location)
            if finding is not None:
                findings.append(finding)
    return tuple(findings)


def finding_of(value: object, location: str) -> IntegrityFinding | None:
    if not isinstance(value, dict) or not _valid_finding(value, location):
        return None
    return IntegrityFinding(
        location,
        str(value["class"]),
        str(value["reason"]),
        str(value["at"]),
        str(value["point"]),
        int(str(value["checked"])),
        int(str(value["snapshots"])),
        int(str(value["bytes"])),
        str(value["subset"]),
    )


def offsite_of(value: dict[str, object] | None) -> OffsiteStorage | None:
    raw = value.get("offsite") if isinstance(value, dict) else None
    if not isinstance(raw, dict):
        return None
    return OffsiteStorage(
        str(raw["provider"]),
        str(raw["bucket"]),
        str(raw["region"]),
        str(raw["endpoint"]),
        str(raw["prefix"]),
        raw["prune"] is True,
        str(raw["problem"]),
        _sources_of(raw),
    )


def _sources_of(raw: dict[str, object]) -> tuple[ConnectedSource, ...]:
    rows = raw.get("sources")
    if not isinstance(rows, list):
        return ()
    result: list[ConnectedSource] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("site"), str):
            continue
        rows = row.get("rows")
        result.append(
            ConnectedSource(
                str(row["site"]),
                tuple(item for item in rows if isinstance(item, dict))
                if isinstance(rows, list)
                else (),
                str(row.get("problem", "")),
            )
        )
    return tuple(result)


def _copy(value: dict[str, object]) -> OffsiteCopy:
    return OffsiteCopy(
        str(value["class"]),
        str(value["reason"]),
        str(value["point"]),
        str(value["at"]),
    )


def _result(value: dict[str, object]) -> BackupResult:
    return BackupResult(
        str(value["class"]),
        str(value["reason"]),
        str(value["scope"]),
        str(value["origin"]),
        str(value["at"]),
        str(value["point"]),
        int(str(value["snapshots"])),
        int(str(value["bytes"])),
        str(value.get("offsite", "")),
    )


def reading(
    shell: RemoteShell,
    sites: Sequence[ObservedSite],
    engine: str,
    architecture: Architecture | None,
) -> BackupReading:
    identifiers = tuple(site.identifier for site in sites if site.identifier)
    if not identifiers:
        return BackupReading()
    value = read(shell, identifiers, engine, architecture)
    if value is None:
        return BackupReading(
            (),
            "Backups could not be read from the server.",
            "inaccessible",
            ("/var/lib/barectl-backups", "/etc/barectl/backups"),
        )
    rows = observations(value, sites)
    offsite = offsite_of(value)
    return BackupReading(
        rows or (),
        "",
        "observed",
        ("/var/lib/barectl-backups", "/etc/barectl/backups"),
        offsite,
        "observed" if offsite is not None else "absent",
    )
