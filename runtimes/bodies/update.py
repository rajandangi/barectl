"""Apply reviewed catalog builds without refused requests (Phase B #386).

Appended to the site PHP program's source, so the request-preserving switch primitives,
site locks and readiness checks are the same code a site PHP change uses. PHP entries move
each affected site to the other installed runtime through ADR 0038's admission and drain,
switch the profile, restart its diagnostic master, then move the site back. Caddy and
HAProxy profiles restart the stack's own services. The previous generation stays; only
after every reviewed postcondition holds are older generations collected.
"""

import contextlib
import os
import pathlib
import subprocess
import sys
from collections.abc import Iterator
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # Assembled into this body by automation/bodies/source.py (Phase C #395).
    from automation.bodies.units import fence, restore
    from maintenance.bodies.schedule import pause_schedule

# COMPOSED-SITE-PROGRAM: these names are defined by the site PHP program this source is
# appended to; the composer removes this block before staging.
from runtimes.signed import REDIS_OBJECT
from sites.bodies.common import (
    KNOWN_PHP,
    known_php,
    offered_redis,
    open_site_lock,
    realise_client,
    result,
    same_site_lock,
    stage,
    verify_readiness,
    wrapper,
)
from sites.bodies.php_runtime import (
    PHPState,
    finish_source_php,
    missing_php_modules,
    php_settings,
    php_state,
    replace_php_wrapper,
    select_target_php,
    start_target_php,
)

# END-COMPOSED-SITE-PROGRAM


class FenceStopped(Exception):
    """A moved site's background work could not be paused or started again (#395)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


PROFILE_ROOT = "/nix/var/nix/profiles/barectl"
NIX_BIN = "/nix/var/nix/profiles/default/bin"
NIX_ENV = {"HOME": "/root", "USER": "root"}


def native(argv: list[str], *, timeout: int = 600) -> str:
    environment = {**os.environ, **NIX_ENV}
    process = subprocess.run(  # noqa: S603 - fixed native argv from the reviewed catalog
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=environment,
    )
    if process.returncode:
        raise ValueError(
            f"{os.path.basename(argv[0])} exited with {process.returncode}: "
            + " ".join(process.stderr[-300:].split())
        )
    return process.stdout


def profile_path(entry: str) -> str:
    return os.path.realpath(f"{PROFILE_ROOT}/{entry}")


def other_php(entry: str) -> str:
    return "php85" if entry == "php84" else "php84"


def realise(paths: list[str]) -> None:
    """Realise the reviewed builds; nothing is built locally and nothing else is used.

    A path this server already holds is returned as it is. A missing closure comes from the
    configured signed substituter, cache.nixos.org, or realisation refuses.
    """
    native(
        [
            NIX_BIN + "/nix-store",
            "--realise",
            *paths,
            "--option",
            "max-jobs",
            "0",
            "--option",
            "fallback",
            "false",
        ]
    )


def check_php_build(path: str, entry: str) -> None:
    """Refuse a reviewed build that cannot run before any profile or site changes."""
    if not known_php(entry, path):
        raise ValueError("A reviewed PHP build is neither listed nor officially signed.")
    for name in ("php", "php-fpm", ".php-fpm-wrapped"):
        if not os.path.lexists(f"{path}/bin/{name}"):
            raise ValueError("A reviewed PHP build is missing a required executable.")
    executable = os.path.realpath(f"{path}/bin/.php-fpm-wrapped")
    if not executable.startswith("/nix/store/") or not executable.endswith("/bin/php-fpm"):
        raise ValueError("A reviewed PHP build has no supported wrapped executable.")
    native(
        [
            f"{path}/bin/php-fpm",
            "-t",
            "-y",
            f"/etc/php-fpm/{entry}/php-fpm.conf",
            "-c",
            f"/etc/php-fpm/{entry}/php.ini",
        ],
        timeout=60,
    )


def set_profile(entry: str, path: str) -> None:
    native(
        [NIX_BIN + "/nix-env", "--profile", f"{PROFILE_ROOT}/{entry}", "--set", path],
        timeout=120,
    )


def check_client(php: str, client: str) -> None:
    """Prove the phpredis build loads in the PHP build it will be used with."""
    modules = native([f"{php}/bin/php", "-d", f"extension={client}{REDIS_OBJECT}", "-m"])
    if "redis" not in modules.split():
        raise ValueError("The phpredis build does not load in the PHP build.")


def kept_client(entry: str, path: str) -> str:
    """The phpredis build an unlisted PHP build goes back to, or ``""`` for the lock's own.

    A scheduled update keeps each client in the runtime's own profile, newest last. The
    installed one stays when it loads in ``path``; otherwise the one before it returns.
    """
    profile = f"{PROFILE_ROOT}/{entry}_redis"
    if path in KNOWN_PHP.get(os.uname().machine, {}).get(entry, ()) or not os.path.islink(profile):
        return ""
    earlier = sorted(
        pathlib.Path(PROFILE_ROOT).glob(f"{entry}_redis-*-link"),
        key=lambda link: int(link.name.removesuffix("-link").rsplit("-", 1)[1]),
        reverse=True,
    )
    links = [profile, *(str(link) for link in earlier)]
    for client in dict.fromkeys(os.path.realpath(link) for link in links):
        with contextlib.suppress(ValueError, OSError, subprocess.SubprocessError):
            check_client(path, client)
            return client
    raise ValueError("No kept phpredis build loads in the reviewed PHP build.")


def release_paired_client(entry: str, path: str) -> None:
    """A listed PHP build uses the lock's phpredis, not the one a scheduled update paired."""
    if path in KNOWN_PHP.get(os.uname().machine, {}).get(entry, ()):
        remove_client_profile(entry)


def remove_client_profile(entry: str) -> None:
    for link in [
        *pathlib.Path(PROFILE_ROOT).glob(f"{entry}_redis-*-link"),
        pathlib.Path(f"{PROFILE_ROOT}/{entry}_redis"),
    ]:
        if link.is_symlink():
            link.unlink()


def restart(unit: str) -> None:
    native(["systemctl", "restart", unit], timeout=340)


def service_properties(unit: str, *properties: str) -> dict[str, str]:
    report = native(["systemctl", "show", unit, *(f"-p{name}" for name in properties)])
    return dict(line.split("=", 1) for line in report.splitlines() if "=" in line)


def running_executable(unit: str, expected: str) -> None:
    values = service_properties(unit, "ActiveState", "MainPID")
    pid = values.get("MainPID", "0")
    if values.get("ActiveState") != "active" or not pid.isdecimal() or int(pid) <= 0:
        raise ValueError("A restarted native service is not active.")
    if os.path.realpath(f"/proc/{pid}/exe") != os.path.realpath(expected):
        raise ValueError("A restarted native service runs another executable.")


def active_site_units(entry: str) -> list[str]:
    output = native(
        [
            "systemctl",
            "list-units",
            "--type=service",
            "--state=active",
            "--no-legend",
            "--plain",
            f"php-fpm-site-{entry}@*.service",
        ]
    )
    return [line.split()[0] for line in output.splitlines() if line.split()]


def haproxy_units() -> list[str]:
    output = native(
        [
            "systemctl",
            "list-units",
            "--type=service",
            "--state=active",
            "--no-legend",
            "--plain",
            "haproxy-site@*.service",
        ]
    )
    return [line.split()[0] for line in output.splitlines() if line.split()]


def switch_site(settings: SimpleNamespace, state: PHPState, descriptor: int) -> None:
    """Serve one site, whose background work is paused, from ``settings``' PHP runtime."""
    identifier, target = str(settings.identifier), str(settings.runtime)
    source = other_php(target)
    source_evidence = start_target_php(settings, state, source)
    select_target_php(settings, state, source)
    finish_source_php(settings, state, source, source_evidence, descriptor)
    for name in ("php", "composer", "wp"):
        replace_php_wrapper(
            pathlib.Path(settings.directory) / "bin" / name,
            wrapper(settings, name, getattr(settings, "client", "")),
        )
    final = php_state(identifier)
    if (
        not final["complete"]
        or final["proxy"]["selection"] != target
        or not same_site_lock(descriptor, identifier)
    ):
        raise ValueError("A site's PHP runtime did not verify after the update.")
    verify_readiness(php_settings(identifier, final, target))


# The site locks a scheduled update already holds for all of its moves.
HELD_SITES: dict[str, int] = {}


@contextlib.contextmanager
def site_lock(identifier: str) -> Iterator[int]:
    """The site's deployment lock, taken now unless this program holds it already."""
    if identifier in HELD_SITES:
        yield HELD_SITES[identifier]
        return
    descriptor = open_site_lock(identifier)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def move_site(identifier: str, target: str, document: dict[str, object]) -> None:
    with site_lock(identifier) as descriptor:
        state = php_state(identifier)
        if state["profiles"].get(target) != profile_path(target):
            raise ValueError("A site's target runtime profile changed during the update.")
        if missing_php_modules(state, target, redis=bool(offered_redis(target))):
            raise ValueError("A site's target runtime would lose a loaded optional module.")
        settings = php_settings(identifier, state, target)
        if settings.client:
            realise_client(settings.client)
        if fence(document, identifier):
            raise FenceStopped("automation_fence")
        switch_site(settings, state, descriptor)
        if not restore(document, identifier):
            raise FenceStopped("automation_restore")


def client_builds(identifier: str, state: PHPState, entry: str, path: str) -> set[str]:
    """The phpredis builds a site with the object cache on loads during and after its move to
    ``path``, the new build of ``entry``."""
    if not any(
        row["identifier"] == identifier and row.get("client") for row in state["native"]["sites"]
    ):
        return set()
    clients = (offered_redis(entry, path), offered_redis(other_php(entry)))
    return {"/".join(client.split("/")[:4]) for client in clients if client}


def update_php(item: dict[str, object], document: dict[str, object]) -> None:
    entry = str(item["entry"])
    sites = item["sites"]
    if not isinstance(sites, list):
        raise ValueError("A reviewed PHP update lost its sites.")
    identifiers = [site for site in sites if isinstance(site, str)]
    if len(identifiers) != len(sites):
        raise ValueError("A reviewed PHP update names an invalid site.")
    for identifier in identifiers:
        move_site(identifier, other_php(entry), document)
    if active_site_units(entry):
        raise ValueError("A site's PHP service still serves from the updated runtime.")
    set_profile(entry, str(item["to"]))
    client = item.get("client")
    if isinstance(client, str) and client:
        set_profile(f"{entry}_redis", client)
    else:
        release_paired_client(entry, str(item["to"]))
    restart(f"php-fpm@{entry}.service")
    running_executable(f"php-fpm@{entry}.service", f"{item['to']!s}/bin/.php-fpm-wrapped")
    for identifier in identifiers:
        move_site(identifier, entry, document)


def update_service(item: dict[str, object]) -> None:
    entry = str(item["entry"])
    set_profile(entry, str(item["to"]))
    path = str(item["to"])
    if entry == "caddy":
        restart("caddy.service")
        running_executable("caddy.service", path + "/bin/caddy")
    elif entry == "haproxy":
        for unit in haproxy_units():
            restart(unit)
            running_executable(unit, path + "/bin/haproxy")


def verify_entry(item: dict[str, object]) -> None:
    if profile_path(str(item["entry"])) != str(item["to"]):
        raise ValueError("A profile did not move to the updated catalog build.")


def verify_php_site(identifier: str, entry: str, path: str) -> None:
    final = php_state(identifier)
    if (
        not final["complete"]
        or final["proxy"]["selection"] != entry
        or final["profiles"].get(entry) != path
    ):
        raise ValueError("A site did not return to its updated runtime.")


def delete_generations(entry: str) -> None:
    native(
        [
            NIX_BIN + "/nix-env",
            "--profile",
            f"{PROFILE_ROOT}/{entry}",
            "--delete-generations",
            "+2",
        ],
        timeout=120,
    )


def collect_store() -> None:
    subprocess.run(  # noqa: S603 - the fixed Nix garbage collector
        [NIX_BIN + "/nix-store", "--gc"],
        stdin=subprocess.DEVNULL,
        env={**os.environ, **NIX_ENV},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=900,
        check=True,
    )


def update_catalog(document: dict[str, object]) -> None:  # noqa: C901 - one reviewed run
    entries = document.get("entries")
    if not isinstance(entries, list) or not entries:
        result("refused", "evidence")
        return
    stage("preflight")
    changed = False
    try:
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError("The reviewed catalog update is malformed.")
            if profile_path(str(item["entry"])) != str(item["from"]):
                result("refused", "evidence")
                return
        states = document.get("states")
        if not isinstance(states, dict):
            raise ValueError("The reviewed catalog update has no site state.")
        clients: set[str] = set()
        for item in entries:
            if not isinstance(item, dict) or item.get("kind") != "php":
                continue
            sites = item.get("sites")
            if not isinstance(sites, list):
                continue
            for identifier in sites:
                if not isinstance(identifier, str):
                    raise ValueError("A reviewed PHP update names an invalid site.")
                state = php_state(identifier)
                if state["digest"] != states.get(identifier):
                    result("refused", "evidence")
                    return
                clients |= client_builds(identifier, state, str(item["entry"]), str(item["to"]))
        stage("realise")
        try:
            realise(
                [
                    *(str(item["to"]) for item in entries if isinstance(item, dict)),
                    *sorted(clients),
                ]
            )
            for item in entries:
                if isinstance(item, dict) and item.get("kind") == "php":
                    check_php_build(str(item["to"]), str(item["entry"]))
                    item["client"] = kept_client(str(item["entry"]), str(item["to"]))
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            sys.stderr.write(
                "Catalog update realisation stopped ("
                + type(error).__name__
                + "): "
                + str(error)[:500]
                + "\n"
            )
            result("refused", "runtime_realise")
            return
        changed = True
        if document.get("pause_updates") is True:
            pause_schedule("runtimes")
        stage("sites")
        for item in entries:
            if isinstance(item, dict) and item.get("kind") == "php":
                update_php(item, document)
        stage("profiles")
        for item in entries:
            if isinstance(item, dict) and item.get("kind") != "php":
                update_service(item)
        stage("verify")
        for item in entries:
            if not isinstance(item, dict):
                raise ValueError("The reviewed catalog update is malformed.")
            verify_entry(item)
            if item.get("kind") == "php":
                sites = item.get("sites")
                if isinstance(sites, list):
                    for identifier in sites:
                        if isinstance(identifier, str):
                            verify_php_site(identifier, str(item["entry"]), str(item["to"]))
        stage("collect")
        for item in entries:
            if isinstance(item, dict):
                delete_generations(str(item["entry"]))
                if item.get("client"):
                    delete_generations(f"{item['entry']}_redis")
        try:
            collect_store()
        except OSError, subprocess.SubprocessError:
            sys.stderr.write("Garbage collection did not finish; older builds stay in the store.\n")
        result("succeeded")
    except FenceStopped as error:
        result("partial" if changed else "refused", error.reason)
    except BlockingIOError:
        result("lock_busy")
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        sys.stderr.write(
            "Catalog update stopped (" + type(error).__name__ + "): " + str(error)[:500] + "\n"
        )
        result("partial" if changed else "refused", "runtime_config" if changed else "evidence")
