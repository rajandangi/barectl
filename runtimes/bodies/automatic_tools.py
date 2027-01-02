"""Update the server's tools on the schedule PHP and Node.js use (#643).

docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md. Assembled before
``runtimes/bodies/automatic.py``, which finds and downloads the builds. A command tool only
changes its profile. A new Caddy or HAProxy build restarts what serves the sites, so each site
must do at least as well after the restart as before it, and Caddy itself must answer.
"""

import glob
import os
import re
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from functools import partial
from types import SimpleNamespace
from typing import Final

from maintenance.bodies.run import RUN_FAILURES, Refused, explain
from runtimes.bodies.update import (
    HELD_SITES,
    PROFILE_ROOT,
    FenceStopped,
    haproxy_units,
    native,
    restart,
    running_executable,
)
from runtimes.signed import TOOL_LINES, named_version, officially_signed, version_key
from sites.bodies.admission import hap_wait
from sites.bodies.common import SiteRecord, open_site_lock, readiness_status, run
from sites.names import readiness_ok

FAILURES: Final = (FenceStopped, *RUN_FAILURES)
CADDY_SERVICE: Final = "caddy.service"
SERVING_TOOLS: Final = ("caddy", "haproxy")
# A restarted service can need a moment before its first site answers.
ANSWER_SECONDS: Final = 15
# One slow answer must not take a site out of the check.
BASELINE_SECONDS: Final = 5
UNPRIVILEGED: Final = (
    "/usr/bin/setpriv",
    "--reuid=nobody",
    "--regid=nogroup",
    "--clear-groups",
    "--no-new-privs",
    "/usr/bin/env",
    "-i",
    "HOME=/nonexistent",
)
# The service's own user, so a log file the check opens keeps its owner.
AS_CADDY: Final = (
    "/usr/sbin/runuser",
    "-u",
    "caddy",
    "--",
    "/usr/bin/env",
    "-i",
    "HOME=/var/lib/caddy",
)


def done(name: str, step: Callable[[], object]) -> bool:
    """Run one step whose failure must not keep the steps after it from running."""
    try:
        step()
    except FAILURES as error:
        explain(f"{name} ({type(error).__name__}): {error}")
        return False
    return True


# Release lines -------------------------------------------------------------------------------


def tool_version(entry: str, path: str) -> str:
    """The version a tool's store path names, whatever its release line, or ``""``."""
    match = re.fullmatch(
        rf"/nix/store/[0-9a-z]{{32}}-{re.escape(entry)}-([0-9]+(?:\.[0-9]+){{1,3}})", path
    )
    return match.group(1) if match and entry in TOOL_LINES else ""


def official_tool(entry: str, path: str) -> str:
    """The version of an officially signed tool of any release line, or ``""``."""
    version = tool_version(entry, path)
    return version if version and officially_signed(path) else ""


def held_build(entry: str, path: str, listed: Collection[str]) -> tuple[str, str] | None:
    """The release's newest build of a tool that stays on another release line.

    The release's own list answers this, so a held tool costs no evaluation on every run.
    """
    builds = [(version, item) for item in listed if (version := tool_version(entry, item))]
    if named_version(entry, path) and any(named_version(entry, item) for _, item in builds):
        return None
    return max(builds, key=lambda build: version_key(build[0]), default=None)


# Checking one build --------------------------------------------------------------------------


def check_report(argv: Iterable[str], expected: str) -> None:
    output = native([*argv], timeout=120)
    if not re.search(rf"(?m)^{re.escape(expected)}(?![0-9.])", output):
        raise ValueError(f"The new build does not report {expected}.")


def check_tool_build(entry: str, path: str, version: str) -> None:
    """Prove a build runs, and accepts the configuration this server serves with now."""
    if entry == "caddy":
        check_report([f"{path}/bin/caddy", "version"], f"v{version}")
        configuration = ["--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
        native([*AS_CADDY, f"{path}/bin/caddy", "validate", *configuration], timeout=120)
    elif entry == "haproxy":
        check_report([f"{path}/bin/haproxy", "-v"], f"HAProxy version {version}")
        for site in sorted(glob.glob("/etc/haproxy/sites/*.cfg")):
            native([f"{path}/bin/haproxy", "-c", "-f", site], timeout=60)
    elif entry == "restic":
        check_report([*UNPRIVILEGED, f"{path}/bin/restic", "version"], f"restic {version}")
    else:
        program, expected = {
            "composer": ("share/php/composer/bin/composer", f"Composer version {version}"),
            "wp-cli": ("share/wp-cli/wp-cli.phar", f"WP-CLI {version}"),
        }[entry]
        for php in ("php84", "php85"):
            if os.path.islink(f"{PROFILE_ROOT}/{php}"):
                command = [f"{PROFILE_ROOT}/{php}/bin/php", f"{path}/{program}", "--version"]
                check_report([*UNPRIVILEGED, *command], expected)


# Serving with one build ----------------------------------------------------------------------


@dataclass
class Served:
    """What a restart of one tool interrupts, as it was before the restart."""

    identifiers: list[str] = field(default_factory=list)
    # What gave any HTTP answer before; each must still answer, and pass if it passed.
    checked: list[SimpleNamespace] = field(default_factory=list)
    # Sites that did not pass their readiness check before.
    failing: list[SimpleNamespace] = field(default_factory=list)


def proxy_unit(identifier: str) -> str:
    return f"haproxy-site@{identifier}.service"


def caddy_itself() -> SimpleNamespace:
    """A name no site can have. The standard Caddyfile answers it, also without any site."""
    return SimpleNamespace(
        identifier="the web server",
        names=["barectl-unknown.invalid"],
        https=False,
        readiness="/",
    )


def record_answers(sites: list[SimpleNamespace]) -> None:
    """Keep each site's HTTP status from before the update, 0 for no answer at all."""
    for site in sites:
        site.before = readiness_status(site)
    deadline = time.monotonic() + BASELINE_SECONDS
    while waiting := [site for site in sites if not readiness_ok(site.readiness, site.before)]:
        time.sleep(1)
        for site in waiting:
            site.before = readiness_status(site) or site.before
        if time.monotonic() >= deadline:
            return


def answers(site: SimpleNamespace) -> bool:
    """Whether a site does as well as before: it passes again, or still gives some answer."""
    status = readiness_status(site)
    if readiness_ok(site.readiness, site.before):
        return readiness_ok(site.readiness, status)
    return status > 0


def wait_answer(site: SimpleNamespace) -> None:
    deadline = time.monotonic() + ANSWER_SECONDS
    while not answers(site):
        if time.monotonic() >= deadline:
            raise ValueError(f"{site.identifier} does not answer at {site.readiness}.")
        time.sleep(0.5)


def hold_sites(identifiers: Iterable[str]) -> None:
    """Keep deployments away until the update ends; they check that their site answers."""
    for identifier in identifiers:
        try:
            HELD_SITES[identifier] = open_site_lock(identifier)
        except BlockingIOError as error:
            raise Refused("automatic_site_busy") from error
        except FAILURES as error:
            # A site without its own lock file cannot be deployed either.
            explain(f"{identifier}: {error}")


def proxied_sites() -> list[str]:
    """Every site whose proxy runs, also one that Caddy does not serve at the moment."""
    return sorted(
        unit.removeprefix("haproxy-site@").removesuffix(".service") for unit in haproxy_units()
    )


def served_sites(entry: str, rows: Iterable[SiteRecord]) -> Served:
    """Hold the sites ``entry`` serves, and record how each of them answers now."""
    sites = [SimpleNamespace(**row) for row in rows if row["names"]]
    identifiers = (
        proxied_sites() if entry == "haproxy" else sorted(site.identifier for site in sites)
    )
    hold_sites(identifiers)
    checked: list[SimpleNamespace] = []
    if entry == "caddy":
        itself = caddy_itself()
        record_answers([itself])
        # Without an answer now, nothing could tell a working new build from a broken one.
        if not itself.before:
            raise Refused("automatic_web_server")
        checked.append(itself)
    sites = [site for site in sites if site.identifier in identifiers]
    record_answers(sites)
    checked += [site for site in sites if site.before]
    failing = [site for site in sites if not readiness_ok(site.readiness, site.before)]
    for site in failing:
        explain(f"{site.identifier} gave {site.before} at {site.readiness} before the update")
    return Served(identifiers, checked, failing)


def still_failing(served: Served) -> list[str]:
    """Sites that passed neither before nor after; the update did not stop them."""
    return sorted(
        site.identifier
        for site in served.failing
        if not readiness_ok(site.readiness, readiness_status(site))
    )


def restart_proxy(identifier: str) -> None:
    restart(proxy_unit(identifier))
    hap_wait(identifier)


def serve_with(entry: str, path: str, served: Served) -> None:
    """Restart what runs ``entry`` and check everything that answered before.

    HAProxy runs once for each site, so its first failure leaves the other sites untouched.
    """
    if entry == "caddy":
        restart(CADDY_SERVICE)
        running_executable(CADDY_SERVICE, f"{path}/bin/caddy")
        for site in served.checked:
            wait_answer(site)
        return
    for identifier in served.identifiers:
        restart_proxy(identifier)
        running_executable(proxy_unit(identifier), f"{path}/bin/haproxy")
        for site in served.checked:
            if site.identifier == identifier:
                wait_answer(site)


def return_service(unit: str, executable: str, start: Callable[[], None]) -> None:
    # A build that kept crashing can have used up the service's start limit.
    run(["/usr/bin/systemctl", "reset-failed", unit], check=False)
    start()
    running_executable(unit, executable)


def runs_build(unit: str, executable: str) -> bool:
    try:
        running_executable(unit, executable)
    except FAILURES:
        return False
    return True


def return_serving(entry: str, path: str, served: Served) -> None:
    """Serve with the previous build, already selected again, and check the same sites.

    A proxy the failed update did not reach still runs that build and is not interrupted. Each
    service and site is on its own, so one that does not return holds back no other.
    """
    services: list[tuple[str, Callable[[], None]]] = (
        [(CADDY_SERVICE, partial(restart, CADDY_SERVICE))]
        if entry == "caddy"
        else [(proxy_unit(site), partial(restart_proxy, site)) for site in served.identifiers]
    )
    executable = f"{path}/bin/{entry}"
    left = [
        unit
        for unit, start in services
        if not runs_build(unit, executable)
        and not done(unit, partial(return_service, unit, executable, start))
    ]
    left += [
        site.identifier
        for site in served.checked
        if not done(site.identifier, partial(wait_answer, site))
    ]
    if left:
        raise ValueError("Not returned to the previous build: " + ", ".join(left))
