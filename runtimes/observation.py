"""Bounded native runtime reconstruction.

A profile's identity is its path in the catalog lock or an official signature the server
checked (docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md).
"""

import base64
import importlib.resources
import json
import re
import shlex
from dataclasses import dataclass
from typing import Final

from discovery.root_read import run_root
from discovery.ssh import RemoteShell
from operations import native

from .catalog import Architecture, architecture_of, load
from .configuration import MANDATORY, PROBE, UNIT, render
from .live import live_values as _live
from .live import master_identity as _master_identity
from .live import protected as _protected

_EXPECTED_FILES: Final = {
    entry: {
        key: base64.b64encode(value.encode()).decode()
        for key, value in (("master", render(entry).master), ("pool", render(entry).pool))
    }
    for entry in ("php84", "php85")
}
BOUNDED_IMPORT: Final = "from runtimes.bounded import bounded\n"
BOUNDED_SOURCE: Final = importlib.resources.files("runtimes").joinpath("bounded.py").read_text()


SIGNED_IMPORT: Final = re.compile(
    r"^from runtimes\.signed import (?:\([^)]*\)|[^\n]*)\n", re.MULTILINE
)
SIGNED_SOURCE: Final = importlib.resources.files("runtimes").joinpath("signed.py").read_text()


def with_bounded(*sources: str) -> str:
    """One native body: the bounded probe once, then each module without its import of it."""
    return "\n".join((BOUNDED_SOURCE, *(source.replace(BOUNDED_IMPORT, "") for source in sources)))


def with_signed(source: str) -> str:
    """One native body that recognizes builds outside the lock by their signature (ADR 0045)."""
    return SIGNED_SOURCE + "\n" + SIGNED_IMPORT.sub("", source)


READ_SOURCE: Final = with_bounded(
    SIGNED_SOURCE,
    importlib.resources.files("runtimes.bodies")
    .joinpath("read.py")
    .read_text()
    .replace("from runtimes.signed import signed_version\n", "")
    .replace(
        "EXPECTED_FILES: dict[str, dict[str, str]] = {}",
        "EXPECTED_FILES: dict[str, dict[str, str]] = " + repr(_EXPECTED_FILES),
    )
    .replace(
        "KNOWN_FCGI: dict[str, tuple[str, ...]] = {}",
        "KNOWN_FCGI: dict[str, tuple[str, ...]] = "
        + repr(
            {
                machine: tuple(
                    build.path
                    for build in load().builds
                    if build.entry == "fcgi" and build.architecture == architecture
                )
                for machine, architecture in (
                    ("x86_64", Architecture.X86_64),
                    ("aarch64", Architecture.AARCH64),
                )
            }
        ),
    ),
)


@dataclass(frozen=True)
class RuntimeObservation:
    entry: str
    path: str
    generation: str
    version: str
    extensions: tuple[str, ...]
    master_state: str
    protections: tuple[tuple[str, str], ...]
    problem: str
    # When the profile generation link was last changed, in epoch seconds; 0 if unread.
    installed_at: int = 0

    @property
    def manageable(self) -> bool:
        return not self.problem


def read_arguments(selection: str, architecture: Architecture) -> tuple[str, ...]:
    fcgi = next(b for b in load().offered(architecture) if b.entry == "fcgi")
    return (
        selection,
        fcgi.path,
        base64.b64encode(PROBE.encode()).decode(),
        base64.b64encode(UNIT.encode()).decode(),
    )


def read_command(selection: str, architecture: Architecture) -> str:
    command = shlex.join(["python3", "-c", READ_SOURCE, *read_arguments(selection, architecture)])
    return "sh -c " + shlex.quote("; ".join([*native.read_lock_steps(), "exec " + command]))


def read(
    shell: RemoteShell, selection: str, architecture: Architecture
) -> dict[str, object] | None:
    result = run_root(shell, read_command(selection, architecture))
    if result.exit_status or result.truncated:
        return None
    try:
        value: object = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(value, dict) or set(value) != {
        "version",
        "architecture",
        "boot",
        "uptime",
        "digest",
        "admissible",
        "runtimes",
    }:
        return None
    if type(value["admissible"]) is not bool:
        return None
    if (
        type(value["version"]) is not int
        or value["version"] != 1
        or architecture_of(str(value["architecture"])) != architecture
    ):
        return None
    if (
        not isinstance(value["digest"], str)
        or re.fullmatch(r"[0-9a-f]{64}", value["digest"]) is None
    ):
        return None
    if not isinstance(value["boot"], str) or re.fullmatch(r"[0-9a-f-]{36}", value["boot"]) is None:
        return None
    if type(value["uptime"]) is not int or value["uptime"] < 0:
        return None
    rows = value["runtimes"]
    if (
        not isinstance(rows, list)
        or len(rows) > 64
        or not all(isinstance(row, dict) for row in rows)
    ):
        return None
    return value


def _installed_at(row: dict[str, object]) -> int:
    profile = row.get("profile")
    if not isinstance(profile, dict):
        return 0
    mtime = profile.get("mtime")
    if type(mtime) is not int or mtime < 0:
        return 0
    return mtime // 1_000_000_000


def _text(row: dict[str, object], key: str) -> str:
    value = row.get(key)
    return value if isinstance(value, str) and len(value) <= 32768 else ""


def observations(value: object, architecture: Architecture) -> tuple[RuntimeObservation, ...]:
    if not isinstance(value, list):
        return ()
    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        row: dict[str, object] = item
        entry, path = _text(row, "entry"), _text(row, "path")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", entry):
            continue
        build = load().identify(architecture, path)
        if build is None and row.get("signed") is True:
            build = load().recognise(architecture, path)
        problem = ""
        version = ""
        extensions: tuple[str, ...] = ()
        protections: tuple[tuple[str, str], ...] = ()
        state = "Profile only"
        if build is None or build.entry != entry:
            problem = "Unknown profile store path. Barectl cannot change this runtime or its pools."
        else:
            version = build.version
            if build.kind.value == "php":
                state, extensions, protections, problem = _php(row, entry, version)
        rows.append(
            RuntimeObservation(
                entry,
                path,
                _text(row, "generation"),
                version,
                extensions,
                state,
                protections,
                problem,
                _installed_at(row),
            )
        )
    return tuple(rows)


def _php(
    row: dict[str, object], entry: str, version: str
) -> tuple[str, tuple[str, ...], tuple[tuple[str, str], ...], str]:
    unit = _text(row, "unit")
    state = next(
        (line.partition("=")[2] for line in unit.splitlines() if line.startswith("ActiveState=")),
        "Unavailable",
    )
    failure = (
        "Protection fault. Pool changes on this master are blocked until "
        "its native configuration and live protections match."
    )
    files = row.get("files")
    expected = render(entry)
    if not isinstance(files, dict):
        return state, (), (), failure
    for path, content in (
        (f"/etc/php-fpm/{entry}/php.ini", expected.ini),
        (f"/etc/php-fpm/{entry}/php-fpm.conf", expected.master),
        (f"/etc/php-fpm/{entry}/pools/diagnostic.conf", expected.pool),
        ("/etc/systemd/system/php-fpm@.service", expected.unit),
    ):
        metadata = files.get(path)
        if (
            not isinstance(metadata, dict)
            or metadata.get("uid") != 0
            or metadata.get("type") != 32768
            or metadata.get("mode") not in (0o600, 0o644)
            or metadata.get("bytes") != base64.b64encode(content.encode()).decode()
        ):
            return state, (), (), failure
    if (
        "PHP_INI_SCAN_DIR" in unit
        or f"/nix/var/nix/profiles/barectl/{entry}/bin/php-fpm" not in unit
        or state != "active"
    ):
        return state, (), (), failure
    if not _master_identity(row):
        return state, (), (), failure
    live = _live(row, version)
    if live is None:
        return state, (), (), failure
    ini, opcache, raw_extensions = live
    extensions = tuple(raw_extensions)
    protections = tuple((key, str(ini.get(key, "Unavailable"))) for key in MANDATORY)
    if not _protected(ini, opcache, extensions):
        return state, extensions, protections, failure
    return state, extensions, protections, ""
