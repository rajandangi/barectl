"""Fixed native evidence used by the shared host-standing judgment."""

import json
import re
import shlex
from dataclasses import replace
from types import MappingProxyType

from bootstrap.standing import HostEvidence, HostJudgment, judge
from operations.apt import PROCESS_COMMAND

from ..root_read import run_root
from ..snapshot import (
    FilesystemSize,
    Observation,
    OsRelease,
)
from ..ssh import RemoteShell
from .probes import COMMAND_NOT_FOUND, _Failed, _path_missing, _read_file, _run, _test

_VERSIONS = (
    ("apt", "apt --version", re.compile(r"apt ([0-9]+\.[0-9]+)\.[0-9]+")),
    (
        "dpkg",
        "dpkg --version",
        re.compile(r"Debian 'dpkg' package management program version ([0-9]+\.[0-9]+)\.[0-9]+"),
    ),
    ("systemd", "systemctl --version", re.compile(r"systemd ([0-9]+)(?:\.| \()")),
)
_PANEL_PATHS = (
    "/usr/local/cpanel",
    "/usr/local/psa",
    "/usr/local/directadmin",
    "/usr/local/hestia",
    "/usr/local/vesta",
    "/usr/local/CyberCP",
    "/usr/local/ispconfig",
    "/etc/webmin",
    "/www/server",
    "/etc/runcloud",
    "/home/clp",
)
_PANEL_COMMAND = (
    "panel_state() {\n"
    "  path=$1\n"
    '  if test -e "$path"; then printf "present\\n"; return; fi\n'
    '  while [ "$path" != / ]; do\n'
    '    path=${path%/*}; [ -n "$path" ] || path=/\n'
    '    if test -x "$path"; then printf "missing\\n"; return; fi\n'
    '    if test -e "$path"; then printf "unreadable\\n"; return; fi\n'
    "  done\n"
    '  printf "missing\\n"\n'
    "}\n"
    "for path in " + shlex.join(_PANEL_PATHS) + '; do panel_state "$path"; done'
)
_PANEL_STATES = MappingProxyType({"present": True, "missing": False, "unreadable": None})
_LISTENERS = "ss -Hlnpt '( sport = :80 or sport = :443 )'"
_NIX_BINARY_PATH = "/nix/var/nix/profiles/default/bin/nix"
_NIX_BINARY_COMMAND = (
    f"path={shlex.quote(_NIX_BINARY_PATH)}; "
    'if test -e "$path"; then printf "present\\n"; exit 0; fi; '
    'while [ "$path" != / ]; do '
    'path=${path%/*}; [ -n "$path" ] || path=/; '
    'if test -x "$path"; then printf "missing\\n"; exit 0; fi; '
    'if test -e "$path"; then printf "unreadable\\n"; exit 0; fi; '
    'done; printf "missing\\n"'
)
_TOOLS = (
    "apt-get",
    "dpkg-query",
    "df",
    "systemctl",
    "ss",
    "timedatectl",
    "getent",
    "id",
    "curl",
    "sha256sum",
    "tar",
    "xz",
    "flock",
    "journalctl",
    "systemd-analyze",
    "readlink",
    "stat",
    "awk",
    "sed",
    "grep",
    "/usr/sbin/useradd",
    "/usr/sbin/groupadd",
    "/usr/sbin/runuser",
)
_TOOLS_COMMAND = (
    "for tool in " + shlex.join(_TOOLS) + "; do\n"
    '  output=$(command -v "$tool"); status=$?\n'
    '  if [ "$status" -eq 0 ]; then\n'
    '    case "$output" in *[![:space:]]*) printf "present\\n";; *) printf "missing\\n";; esac\n'
    f'  elif [ "$status" -eq {COMMAND_NOT_FOUND} ]; then printf "missing\\n"\n'
    '  else printf "unreadable\\n"; fi\n'
    "done"
)
_TOOL_STATES: dict[str, bool | None] = {"present": True, "missing": False, "unreadable": None}
_FOUNDATION_PATHS = (
    ("Nix", ("/nix/var/nix/profiles/default/bin/nix", "/etc/nix/nix.conf")),
    ("Catalog realisation", ("/nix/var/nix/profiles/per-user/root/profile/bin/caddy",)),
    ("Caddy", ("/etc/caddy/Caddyfile", "/etc/systemd/system/caddy.service")),
    ("journald", ("/etc/systemd/journald.conf.d/50-barectl.conf",)),
    ("Verify", ("/etc/caddy/sites",)),
)


def collect(
    shell: RemoteShell,
    os_release: Observation[OsRelease | None],
    architecture: Observation[str | None],
    filesystem: Observation[FilesystemSize | None],
    installed_packages: frozenset[str] | None,
) -> HostJudgment:
    """Judge the current host from fixed observations; failed reads remain unknown."""
    judgment, _ = collect_with_foundation(
        shell, os_release, architecture, filesystem, installed_packages
    )
    return judgment


def collect_with_foundation(
    shell: RemoteShell,
    os_release: Observation[OsRelease | None],
    architecture: Observation[str | None],
    filesystem: Observation[FilesystemSize | None],
    installed_packages: frozenset[str] | None,
) -> tuple[HostJudgment, dict[str, str] | None]:
    """The host judgment and the fixed foundation read it already made, if any.

    Discovery reconstructs the journal retention observation from the same read, so one
    collection issues one foundation read.
    """
    series = {name: _series(shell, command, pattern) for name, command, pattern in _VERSIONS}
    user_id = _integer(shell, "id -u")
    privileged = user_id == 0 if user_id is not None else None
    if privileged is False:
        checked = run_root(shell, "id -u")
        privileged = checked.exit_status == 0 and checked.stdout.strip() == "0"
    free_disk = filesystem.value.avail_bytes if filesystem.observed and filesystem.value else None
    available_memory = _available_memory(shell)
    proxy_stacks = _haproxy_stacks(shell)
    stacks = (*_foreign_stacks(installed_packages), *(proxy_stacks or ()))
    listeners = _listeners(shell)
    panel_states = _panel_states(shell)
    panels = tuple(path for path, state in panel_states if state is True)
    nix_shape = _nix_shape(shell)
    nix_ids_free = _nix_ids_free(shell)
    tool_status = _required_tools(shell)
    missing_tools = tuple(tool for tool, available in tool_status if available is False)
    clock = _boolean_command(shell, "timedatectl show -p NTPSynchronized --value", "yes", "no")
    apt_active = _apt_active(shell)
    foundation = tuple(_stage(shell, paths) for _, paths in _FOUNDATION_PATHS)
    release = (
        os_release.value.version_id
        if os_release.observed and os_release.value and os_release.value.id == "ubuntu"
        else None
    )
    machine = architecture.value if architecture.observed else None
    architecture_name = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine or "", machine)
    judgment = judge(
        HostEvidence(
            release=release,
            architecture=architecture_name,
            apt_series=series["apt"],
            dpkg_series=series["dpkg"],
            systemd_series=series["systemd"],
            privileged=privileged,
            free_disk_bytes=free_disk,
            available_memory_bytes=available_memory,
            foreign_web_stacks=stacks,
            foreign_stacks_readable=installed_packages is not None and proxy_stacks is not None,
            privileged_listeners=listeners or (),
            panel_paths=panels,
            nix_shape=nix_shape,
            nix_build_uid_range_free=nix_ids_free,
            required_tools_missing=missing_tools,
            required_tools_readable=all(available is not None for _, available in tool_status),
            clock_synchronized=clock,
            apt_daily_active=apt_active,
            foundation=foundation,
            panel_paths_readable=all(state is not None for _, state in panel_states),
            listeners_readable=listeners is not None,
        )
    )
    foundation_values: dict[str, str] | None = None
    if nix_shape == "supported":
        from bootstrap import foundation as host_foundation
        from runtimes.catalog import architecture_of
        from runtimes.recognition import signed_paths
        from runtimes.updates import installed_builds

        foundation_values = host_foundation.read(shell)
        catalog_architecture = architecture_of(machine or "")
        if foundation_values and catalog_architecture:
            own_executable = foundation_values.get("caddy_executable", "")
            running_caddy = own_executable.removesuffix("/bin/caddy")
            profiles = {
                entry: foundation_values.get(entry, "") for entry in host_foundation.PROFILES
            }
            # An unanswered signature check leaves an unlisted build unknown.
            signed = signed_paths(shell, (*profiles.values(), running_caddy)) or frozenset()
            exact = host_foundation.complete(foundation_values, catalog_architecture, signed)
            observed_stages = (
                "present" if foundation_values.get("daemon") == "active" else "incomplete",
                "present"
                if all(path.startswith("/nix/store/") for path in profiles.values())
                else "incomplete",
                "present"
                if foundation_values.get("caddy_valid") == "yes"
                and foundation_values.get("caddy_state") == "active"
                else "incomplete",
                "present" if foundation_values.get("journal") == "persistent" else "incomplete",
                "present" if exact else "incomplete",
            )
            own_pid = foundation_values.get("caddy_pid", "")
            known = installed_builds(catalog_architecture, {"caddy": running_caddy}, signed)
            foreign = tuple(
                line
                for line in (listeners or ())
                if not (known and own_pid and f"pid={own_pid}," in line)
            )
            judgment = judge(
                HostEvidence(
                    release=release,
                    architecture=architecture_name,
                    apt_series=series["apt"],
                    dpkg_series=series["dpkg"],
                    systemd_series=series["systemd"],
                    privileged=privileged,
                    free_disk_bytes=free_disk,
                    available_memory_bytes=available_memory,
                    foreign_web_stacks=stacks,
                    foreign_stacks_readable=installed_packages is not None
                    and proxy_stacks is not None,
                    privileged_listeners=foreign,
                    panel_paths=panels,
                    nix_shape=nix_shape,
                    nix_build_uid_range_free=nix_ids_free,
                    required_tools_missing=missing_tools,
                    required_tools_readable=all(
                        available is not None for _, available in tool_status
                    ),
                    clock_synchronized=clock,
                    apt_daily_active=apt_active,
                    foundation=observed_stages,
                    panel_paths_readable=all(state is not None for _, state in panel_states),
                    listeners_readable=listeners is not None,
                )
            )
            judgment = replace(
                judgment,
                evidence=(
                    *judgment.evidence,
                    (
                        "Caddy version",
                        foundation_values.get("caddy_version", "Could not be read"),
                    ),
                    ("Caddy state", foundation_values.get("caddy_state", "Could not be read")),
                    (
                        "Caddy configuration",
                        foundation_values.get("caddy_valid", "Could not be read"),
                    ),
                    ("Nix daemon", foundation_values.get("daemon", "Could not be read")),
                    ("Journal storage", foundation_values.get("journal", "Could not be read")),
                ),
                profiles=tuple(profiles.items()),
                signed=tuple(sorted(signed.intersection(profiles.values()))),
            )
    return judgment, foundation_values


def _series(shell: RemoteShell, command: str, pattern: re.Pattern[str]) -> str | None:
    result = _run(shell, command)
    if isinstance(result, _Failed):
        return None
    match = pattern.search(result)
    return match.group(1) if match else None


def _integer(shell: RemoteShell, command: str) -> int | None:
    result = _run(shell, command)
    if isinstance(result, _Failed):
        return None
    value = result.strip()
    return int(value) if re.fullmatch(r"[0-9]{1,10}", value) else None


def _available_memory(shell: RemoteShell) -> int | None:
    result = _read_file(shell, "/proc/meminfo")
    if isinstance(result, _Failed):
        return None
    for line in result.splitlines():
        match = re.fullmatch(r"MemAvailable:\s+([0-9]+) kB", line)
        if match:
            return int(match[1]) * 1024
    return None


def _foreign_stacks(installed_packages: frozenset[str] | None) -> tuple[str, ...]:
    installed: list[str] = []
    if installed_packages is not None:
        families = (
            ("Apache", {"apache2", "apache2-bin"}),
            ("Nginx", {"nginx", "nginx-core", "nginx-full", "nginx-light", "nginx-extras"}),
            ("Lighttpd", {"lighttpd"}),
            ("Caddy", {"caddy"}),
            ("HAProxy", {"haproxy"}),
            ("OpenLiteSpeed", {"openlitespeed"}),
        )
        for label, known in families:
            packages = sorted(installed_packages & known)
            if packages:
                installed.append(f"{label} packages: {', '.join(packages)}")
        php = sorted(name for name in installed_packages if name.startswith("php"))
        if php:
            installed.append(f"APT PHP packages: {', '.join(php)}")
    return tuple(dict.fromkeys(installed))


def _haproxy_stacks(shell: RemoteShell) -> tuple[str, ...] | None:
    from sites.observation import PROXY_INVENTORY_COMMAND

    result = run_root(shell, PROXY_INVENTORY_COMMAND)
    if result.exit_status or result.truncated:
        return None
    try:
        value: object = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(value, list) or any(not isinstance(row, str) for row in value):
        return None
    return tuple(value)


def _listeners(shell: RemoteShell) -> tuple[str, ...] | None:
    result = run_root(shell, _LISTENERS)
    if result.exit_status != 0 or result.truncated:
        return None
    return tuple(line[:300] for line in result.stdout.splitlines()[:20])


def _nix_shape(shell: RemoteShell) -> str | None:
    binary_path = _NIX_BINARY_PATH
    result = shell.run(_NIX_BINARY_COMMAND)
    binary = (
        None
        if result.exit_status or result.truncated
        else {"present\n": True, "missing\n": False}.get(result.stdout)
    )
    store = _path_state(shell, "/nix/store")
    config = _path_state(shell, "/etc/nix/nix.conf")
    if None in (binary, store, config):
        return None
    if not binary and not store and not config:
        return "absent"
    if binary and store and config and _test(shell, "-x", binary_path) and _supported_nix(shell):
        return "supported"
    return "partial"


def _path_state(shell: RemoteShell, path: str) -> bool | None:
    if _test(shell, "-e", path):
        return True
    return False if _path_missing(shell, path) else None


def _panel_states(shell: RemoteShell) -> tuple[tuple[str, bool | None], ...]:
    result = shell.run(_PANEL_COMMAND)
    states = result.stdout.split("\n")
    if (
        result.exit_status
        or result.truncated
        or len(states) != len(_PANEL_PATHS) + 1
        or states[-1] != ""
        or any(state not in _PANEL_STATES for state in states[:-1])
    ):
        return tuple((path, None) for path in _PANEL_PATHS)
    return tuple(
        (path, _PANEL_STATES[state]) for path, state in zip(_PANEL_PATHS, states[:-1], strict=True)
    )


def _supported_nix(shell: RemoteShell) -> bool:
    version = _run(shell, "/nix/var/nix/profiles/default/bin/nix --version")
    config = _read_file(shell, "/etc/nix/nix.conf")
    if isinstance(version, _Failed) or isinstance(config, _Failed):
        return False
    expected = {
        "allowed-users": "root",
        "trusted-users": "root",
        "substituters": "https://cache.nixos.org",
        "trusted-public-keys": "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY=",
        "max-jobs": "0",
        "fallback": "false",
    }
    observed = {
        name.strip(): value.strip()
        for line in config.splitlines()
        if "=" in line
        for name, _, value in (line.partition("="),)
    }
    return version.strip() == "nix (Nix) 2.35.2" and observed == expected


def _nix_ids_free(shell: RemoteShell) -> bool | None:
    result = _run(shell, "getent passwd")
    if isinstance(result, _Failed):
        return None
    reserved: list[list[str]] = []
    for line in result.splitlines():
        fields = line.split(":")
        if len(fields) != 7 or not fields[2].isdigit():
            return None
        if 30001 <= int(fields[2]) <= 30032:
            reserved.append(fields)
    if not reserved:
        reserved_group = shell.run("getent group 30000")
        return (
            reserved_group.exit_status == 2
            and not reserved_group.stdout
            and not reserved_group.truncated
        )

    if len(reserved) != 32 or not _supported_nix(shell):
        return False
    group = _run(shell, "getent group nixbld")
    if isinstance(group, _Failed):
        return None
    fields = group.strip().split(":")
    if len(fields) != 4 or fields[2] != "30000":
        return False
    members = set(fields[3].split(","))
    expected = {f"nixbld{index}" for index in range(1, 33)}
    return members == expected and all(
        account[0] == f"nixbld{int(account[2]) - 30000}"
        and account[3] == fields[2]
        and account[5] == "/var/empty"
        and account[6] in {"/sbin/nologin", "/usr/sbin/nologin"}
        for account in reserved
    )


def _required_tools(shell: RemoteShell) -> tuple[tuple[str, bool | None], ...]:
    result = shell.run(_TOOLS_COMMAND)
    states = result.stdout.splitlines()
    if (
        result.exit_status
        or result.truncated
        or len(states) != len(_TOOLS)
        or any(state not in _TOOL_STATES for state in states)
    ):
        return tuple((tool, None) for tool in _TOOLS)
    return tuple((tool, _TOOL_STATES[state]) for tool, state in zip(_TOOLS, states, strict=True))


def _boolean_command(shell: RemoteShell, command: str, yes: str, no: str) -> bool | None:
    result = _run(shell, command)
    if isinstance(result, _Failed):
        return None
    value = result.strip().lower()
    return True if value == yes else False if value == no else None


def _apt_active(shell: RemoteShell) -> bool | None:
    result = shell.run(PROCESS_COMMAND)
    if result.truncated or result.exit_status not in {0, 1}:
        return None
    return result.exit_status == 1


def _stage(shell: RemoteShell, paths: tuple[str, ...]) -> str:
    present = tuple(_path_state(shell, path) for path in paths)
    if None in present:
        return "unreadable"
    if not any(present):
        return "absent"
    return "present" if all(present) else "incomplete"
