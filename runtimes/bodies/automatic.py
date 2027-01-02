"""Install newer runtime and tool builds of the same release line on a schedule (#623, #643).

docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md. Appended to the
catalog update's program, so a scheduled update moves sites with the same drain, readiness
checks and site locks a reviewed one uses. It finds the newest builds in the release channel,
downloads and checks them while nothing is held, then takes the shared lock and reads the
server again before it changes anything. ``maintenance/bodies/run.py`` holds what every
scheduled run shares.
"""

import contextlib
import glob
import json
import lzma
import os
import pathlib
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import partial
from typing import Final

from automation.bodies.units import (
    active_state,
    current_text,
    enable_timer,
    fence,
    installed_units,
    load_state,
    refuse_manual_start,
    restore,
    units_on,
    wait_slice_empty,
)
from automation.convention import (
    MAX_FENCE_BUDGET_SECONDS,
    SYSTEMD_DIRECTORY,
    slice_name,
    stop_budget,
)
from maintenance.bodies.run import (
    Refused,
    RunStopped,
    ScheduledRun,
    explain,
    hold_server,
    report,
    run_maintenance,
)
from maintenance.bodies.schedule import pause_schedule
from maintenance.convention import INSTALL_SECONDS, UPDATE_FIELDS, maintenance_unit
from runtimes.bodies.automatic_tools import (
    FAILURES,
    SERVING_TOOLS,
    Served,
    check_tool_build,
    done,
    held_build,
    official_tool,
    return_serving,
    serve_with,
    served_sites,
    still_failing,
)
from runtimes.bodies.update import (
    HELD_SITES,
    NIX_BIN,
    NIX_ENV,
    PROFILE_ROOT,
    active_site_units,
    check_client,
    check_php_build,
    collect_store,
    delete_generations,
    native,
    other_php,
    profile_path,
    realise,
    remove_client_profile,
    restart,
    running_executable,
    set_profile,
    site_lock,
    switch_site,
    update_php,
    verify_php_site,
)
from runtimes.signed import (
    RECOGNIZED_LINES,
    REDIS_OBJECT,
    TOOL_LINES,
    named_version,
    signed_version,
    version_key,
)
from sites.bodies.common import (
    KNOWN_NODE,
    SiteRecord,
    known_php,
    native_state,
    offered_redis,
    open_site_lock,
    php_site_unit,
    realise_client,
    run,
    stage,
)
from sites.bodies.php_runtime import missing_php_modules, php_settings, php_state

GROUP: Final = "runtimes"
CHANNEL: Final = re.compile(r"nixos-([0-9]{2}\.[0-9]{2})\Z")
ATTRIBUTE: Final = re.compile(r"[a-z][A-Za-z0-9_-]{1,31}(?:\.[a-z][A-Za-z0-9_-]{1,31}){0,2}\Z")
# Not /tmp: it can be memory-backed, and the unpacked release would fill it.
WORK: Final = "/var/tmp"  # noqa: S108
WORK_PREFIX: Final = "barectl-maintenance-runtimes-"
MAX_DOWNLOAD_BYTES: Final = 200 * 1024 * 1024
# The unpacked release is about 360 MB and a complete PHP closure about 270 MB.
SPACE_BYTES: Final = 2 * 1024 * 1024 * 1024
EVALUATION: Final = (
    'let p = import <nixpkgs> { system = "@system@"; config = { }; overlays = [ ]; }; '
    'get = name: let v = p.lib.getAttrFromPath (p.lib.splitString "." name) p; '
    "in [ v.version v.out.outPath ]; in builtins.mapAttrs (entry: get) { @entries@ }"
)


@dataclass
class Update:
    """One installed runtime or tool and the other build the channel has for it."""

    entry: str
    kind: str
    source: str
    target: str
    client: str
    from_version: str
    to_version: str
    sites: list[str] = field(default_factory=list)
    # Sites that failed their readiness check both before the update and after it.
    failing: list[str] = field(default_factory=list)
    outcome: str = ""
    reason: str = ""

    @property
    def held(self) -> bool:
        """Whether the tool stays on its release line, which is not a failure."""
        return self.kind == "tool" and self.reason == "automatic_line"

    def stop(self, outcome: str, reason: str) -> None:
        self.outcome, self.reason = outcome, reason


class RolledBack(Exception):
    """An update failed after changes began; ``reason`` says what the rollback achieved."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Finding the newest builds ------------------------------------------------------------------


def curl(url: str, *options: str) -> str:
    return native(
        [
            "/usr/bin/curl",
            "--silent",
            "--show-error",
            "--fail",
            "--proto",
            "=https",
            "--connect-timeout",
            "30",
            *options,
            url,
        ],
        timeout=1800,
    )


def channel_release(channel: str) -> str:
    """The exact release the channel points at now; both files come from this one release."""
    match = CHANNEL.fullmatch(channel)
    if match is None:
        raise ValueError("The release channel is outside supported settings.")
    location = curl(
        f"https://channels.nixos.org/{channel}",
        "--max-time",
        "60",
        "--output",
        "/dev/null",
        "--write-out",
        "%{redirect_url}",
    ).strip()
    version = re.escape(match.group(1))
    if not re.fullmatch(
        rf"https://releases\.nixos\.org/nixos/{version}/nixos-{version}\.[0-9]+\.[0-9a-f]{{7,40}}",
        location,
    ):
        raise ValueError("The release channel answered with an unexpected address.")
    return location


def download(release: str, name: str, directory: pathlib.Path) -> pathlib.Path:
    target = directory / name
    curl(
        f"{release}/{name}",
        "--max-time",
        "1500",
        "--max-filesize",
        str(MAX_DOWNLOAD_BYTES),
        "--retry",
        "2",
        "--output",
        str(target),
    )
    return target


def release_paths(archive: pathlib.Path) -> frozenset[str]:
    with lzma.open(archive, "rt", encoding="utf-8") as listing:
        return frozenset(line.strip() for line in listing)


def evaluate(archive: pathlib.Path, directory: pathlib.Path, entries: dict[str, str]) -> object:
    """Each entry's version and store path in the release.

    The release's own expressions run as an unprivileged user with no store, no network and
    no build.
    """
    unpacked = directory / "release"
    unpacked.mkdir(mode=0o755)
    with tarfile.open(archive, "r:xz") as bundle:
        bundle.extractall(unpacked, filter="data")
    roots = list(unpacked.iterdir())
    if len(roots) != 1 or not roots[0].is_dir():
        raise ValueError("The release archive has an unexpected layout.")
    directory.chmod(0o755)
    wanted = " ".join(f'{entry} = "{attribute}";' for entry, attribute in entries.items())
    expression = EVALUATION.replace("@system@", f"{os.uname().machine}-linux").replace(
        "@entries@", wanted
    )
    return json.loads(
        native(
            [
                "/usr/bin/setpriv",
                "--reuid=nobody",
                "--regid=nogroup",
                "--clear-groups",
                "--no-new-privs",
                "/usr/bin/env",
                "-i",
                "HOME=/nonexistent",
                NIX_BIN + "/nix-instantiate",
                "--eval",
                "--strict",
                "--json",
                "--store",
                "dummy://",
                "--option",
                "restrict-eval",
                "true",
                "--option",
                "allow-import-from-derivation",
                "false",
                "-I",
                f"nixpkgs={roots[0]}",
                "-E",
                expression,
            ]
        )
    )


def newest_builds(
    channel: str, entries: dict[str, str], installed: dict[str, str], directory: pathlib.Path
) -> tuple[dict[str, tuple[str, str]], frozenset[str]]:
    """What the channel offers for the ``installed`` entries that are not in it already."""
    release = channel_release(channel)
    listed = release_paths(download(release, "store-paths.xz", directory))
    offered: dict[str, tuple[str, str]] = {}
    missing = {entry: path for entry, path in installed.items() if path not in listed}
    for entry, path in missing.items():
        if held := held_build(entry, path, listed):
            offered[entry] = held
    wanted = {
        entry: attribute
        for entry, attribute in entries.items()
        if entry.removesuffix("_redis") in missing and entry not in offered
    }
    if not wanted:
        return offered, listed
    answer = evaluate(download(release, "nixexprs.tar.xz", directory), directory, wanted)
    for entry in wanted:
        row = answer.get(entry) if isinstance(answer, dict) else None
        if not isinstance(row, list) or [type(item) for item in row] != [str, str]:
            raise ValueError("The release did not describe every requested build.")
        offered[entry] = (str(row[0]), str(row[1]))
    return offered, listed


def recognised_version(entry: str, path: str) -> str:
    """The version of an installed build Barectl recognizes, or ``""``."""
    machine = os.uname().machine
    listed = entry in ("php84", "php85") and known_php(entry, path)
    listed = listed or path in KNOWN_NODE.get(machine, {}).get(entry, ())
    if listed:
        return named_version(entry, path)
    return official_tool(entry, path) if entry in TOOL_LINES else signed_version(entry, path)


def check_offer(entry: str, offered: tuple[str, str], installed: str, listed: object) -> None:
    """Refuse an offered build that leaves the release line, is older, or is not published."""
    version, path = offered
    if named_version(entry, path) != version or not version:
        raise Refused("automatic_line")
    if installed and version_key(version) < version_key(installed):
        raise Refused("automatic_older")
    if not isinstance(listed, frozenset) or path not in listed:
        raise Refused("automatic_unlisted")


# Downloading and checking one build ----------------------------------------------------------


def fetch_build(entry: str, path: str, roots: pathlib.Path) -> None:
    """Hold one build from the signed cache; nothing is built here and no site uses it yet."""
    process = subprocess.run(  # noqa: S603 - a checked store path
        [
            NIX_BIN + "/nix-store",
            "--realise",
            path,
            "--add-root",
            str(roots / entry),
            "--option",
            "max-jobs",
            "0",
            "--option",
            "fallback",
            "false",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=3600,
        check=False,
        env={**os.environ, **NIX_ENV},
    )
    if process.returncode:
        explain(process.stderr[-500:])
        unsigned = re.search(r"not signed by any|lacks a (?:valid )?signature", process.stderr)
        raise Refused("automatic_signature" if unsigned else "runtime_realise")
    if not signed_version(entry, path):
        raise Refused("automatic_signature")


def check_node_build(path: str, version: str) -> None:
    if native([f"{path}/bin/node", "--version"], timeout=60).strip() != f"v{version}":
        raise ValueError("The Node.js build reports another version.")
    if not os.path.lexists(f"{path}/bin/npm"):
        raise ValueError("The Node.js build is missing npm.")


def prepare_build(update: Update, roots: pathlib.Path) -> None:
    entry, path, client = update.entry, update.target, update.client
    fetch_build(entry, path, roots)
    if client:
        fetch_build(f"{entry}_redis", client, roots)
    try:
        if update.kind == "node":
            check_node_build(path, update.to_version)
            return
        if update.kind == "tool":
            check_tool_build(entry, path, update.to_version)
            return
        check_php_build(path, entry)
        check_client(path, client)
        # An object-cache site also loads the other version's client while it is moved.
        partner = offered_redis(other_php(entry))
        if partner and any(
            REDIS_OBJECT in pathlib.Path(pool).read_text(encoding="utf-8")
            for pool in glob.glob(f"/etc/php-fpm/sites/*/{entry}/pools/*.conf")
        ):
            realise([partner.removesuffix(REDIS_OBJECT)])
            check_client(profile_path(other_php(entry)), partner.removesuffix(REDIS_OBJECT))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        explain(f"{entry}: {error}")
        raise Refused("automatic_check") from error


# Under the shared lock -----------------------------------------------------------------------


def pause_plan(sites: list[str]) -> dict[str, object]:
    """What to pause around each site's move, as a review would record it now."""
    plans: list[dict[str, object]] = []
    for identifier in sites:
        timers, services = installed_units(identifier)
        if not timers and not services:
            continue
        names = [*timers, *services]
        # An earlier unfinished change still holds this site's work.
        if any(
            load_state(name) == "masked" or refuse_manual_start(name) == "yes" for name in names
        ):
            raise Refused("automatic_site")
        texts = [current_text(pathlib.Path(SYSTEMD_DIRECTORY) / name) or "" for name in names]
        budget = stop_budget(texts)
        if budget is None:
            raise Refused("automatic_site")
        plans.append(
            {
                "identifier": identifier,
                "slice": slice_name(identifier),
                "timers": sorted(timers),
                "services": sorted(services),
                "resume": sorted(units_on(identifier, timers, services)),
                "budget_seconds": budget,
            }
        )
    return {"version": 1, "sites": plans}


def sites_on(entry: str, rows: list[SiteRecord]) -> list[str]:
    """The sites a PHP update moves, each complete and able to run on the other version.

    Their deployment locks stay held until the update ends, so no deployment can start
    between a site's two moves or stop its rollback.
    """
    other = other_php(entry)
    if any(row["state"] != "complete" or row["problem"] for row in rows):
        raise Refused("automatic_site")
    sites = sorted(row["identifier"] for row in rows if row["runtime"] == entry)
    expected = sorted(f"php-fpm-site-{entry}@{identifier}.service" for identifier in sites)
    if sorted(active_site_units(entry)) != expected:
        raise Refused("automatic_site")
    if not sites:
        return []
    if not recognised_version(other, profile_path(other)):
        raise Refused("automatic_other_php")
    for identifier in sites:
        try:
            # A deployment holds its site's lock; the next run tries again.
            HELD_SITES[identifier] = open_site_lock(identifier)
            state = php_state(identifier)
            unable = not state["complete"] or bool(
                missing_php_modules(state, other, redis=bool(offered_redis(other)))
            )
        except BlockingIOError as error:
            raise Refused("automatic_site_busy") from error
        except FAILURES as error:
            explain(f"{identifier}: {error}")
            unable = True
        if unable:
            raise Refused("automatic_site")
    return sites


def generation(entry: str) -> int:
    """The profile's current Nix generation number."""
    match = re.fullmatch(rf"{entry}-([0-9]+)-link", os.readlink(f"{PROFILE_ROOT}/{entry}"))
    if match is None:
        raise ValueError("The runtime profile has no numbered generation.")
    return int(match.group(1))


def change_generation(entry: str, action: str, number: int) -> None:
    profile = f"{PROFILE_ROOT}/{entry}"
    native([NIX_BIN + "/nix-env", "--profile", profile, action, str(number)], timeout=120)


def return_profile(entry: str, previous: int) -> None:
    if generation(entry) != previous:
        change_generation(entry, "--switch-generation", previous)


def delete_failed_build(entry: str, failed: int) -> None:
    """Delete the failed generation, so a later Revert never offers it."""
    change_generation(entry, "--delete-generations", failed)


def work_held(identifier: str) -> bool:
    """Whether the failed step already paused the site's background work completely."""
    names = [name for group in installed_units(identifier) for name in group]
    return (
        all(load_state(name) == "masked" for name in names)
        and wait_slice_empty(slice_name(identifier), MAX_FENCE_BUDGET_SECONDS)
        and all(active_state(name) in ("inactive", "failed") for name in names)
    )


def hold_work(document: dict[str, object], identifier: str) -> None:
    """Keep the site's background work paused; the failed step may have paused some of it."""
    if not fence(document, identifier) or work_held(identifier):
        return
    restore(document, identifier)
    if fence(document, identifier):
        raise ValueError("A site's background work could not be held for the rollback.")


def settle_services(identifier: str) -> None:
    """Stop a PHP service that failed to start, which systemd may still be restarting."""
    for entry in ("php84", "php85"):
        unit = php_site_unit(identifier, entry)
        if active_state(unit) not in ("active", "inactive"):
            for action in ("stop", "reset-failed"):
                run(["/usr/bin/systemctl", action, unit], check=False)


def return_site(identifier: str, target: str, document: dict[str, object]) -> None:
    with site_lock(identifier) as descriptor:
        settle_services(identifier)
        state = php_state(identifier)
        if state["complete"] and state["proxy"]["selection"] == target:
            return
        hold_work(document, identifier)
        settings = php_settings(identifier, state, target)
        if settings.client:
            realise_client(settings.client)
        switch_site(settings, state, descriptor)


def resume_site(identifier: str, document: dict[str, object]) -> None:
    """Start the background work of a site that serves from one PHP version again."""
    if not php_state(identifier)["complete"]:
        raise ValueError("The site is between two PHP versions, so its work stays paused.")
    if not restore(document, identifier):
        raise ValueError("The site's background work did not start again.")


def verify_returned(identifier: str, entry: str, source: str) -> None:
    verify_php_site(identifier, entry, source)
    running_executable(php_site_unit(identifier, entry), f"{source}/bin/.php-fpm-wrapped")


def return_build(entry: str, previous: int, client: str) -> None:
    """Select the previous PHP build and its phpredis build again."""
    return_profile(entry, previous)
    if client:
        set_profile(f"{entry}_redis", client)
    else:
        remove_client_profile(entry)
    unit = f"php-fpm@{entry}.service"
    restart(unit)
    running_executable(unit, profile_path(entry) + "/bin/.php-fpm-wrapped")


def roll_back(
    update: Update, previous: int, client: str, document: dict[str, object], served: Served
) -> str:
    """Serve from the previous build again, then delete the failed one. Returns the reason.

    Deleting comes last: it can fail, and by then every service runs the previous build.
    """
    failed = generation(update.entry)
    returned = done(
        f"{update.entry} rollback",
        partial(return_update, update, previous, client, document, served),
    )
    deleted = failed == previous or done(
        f"{update.entry} failed build", partial(delete_failed_build, update.entry, failed)
    )
    if not returned:
        return "automatic_rollback_failed"
    return "automatic_rolled_back" if deleted else "automatic_build_left"


def return_update(
    update: Update, previous: int, client: str, document: dict[str, object], served: Served
) -> None:
    """Serve every site from the previous build again and start its background work.

    Each site is on its own: one that cannot return keeps serving where it is, and the
    others still return.
    """
    entry, sites = update.entry, update.sites
    if update.kind != "php":
        return_profile(entry, previous)
        if entry in SERVING_TOOLS:
            return_serving(entry, update.source, served)
        return
    returned = True
    if generation(entry) != previous:
        for site in sites:
            done(site, partial(return_site, site, other_php(entry), document))
        returned = done(entry, partial(return_build, entry, previous, client))
    left: list[str] = []
    for site in sites:
        moved = returned and done(site, partial(return_site, site, entry, document))
        resumed = done(site, partial(resume_site, site, document))
        if not (
            moved and resumed and done(site, partial(verify_returned, site, entry, update.source))
        ):
            left.append(site)
    if left or not returned:
        raise ValueError("Not returned to the previous build: " + ", ".join(left or [entry]))


def affected_sites(update: Update) -> tuple[dict[str, object], Served]:
    """Name the sites this update concerns, and record what its rollback has to restore.

    A PHP update pauses work around each site's move. Caddy and HAProxy are checked again with
    the configuration the server has now, and the sites they serve are asked for an answer.
    """
    if update.kind == "tool" and update.entry not in SERVING_TOOLS:
        return {}, Served()
    try:
        rows = native_state("observed", "", protections=False)["sites"]
        if update.kind == "node":
            update.sites = sorted(
                row["identifier"] for row in rows if row["node_runtime"] == update.entry
            )
            return {}, Served()
        if update.kind == "tool":
            served = served_sites(update.entry, rows)
            update.sites = served.identifiers
            check_again(update)
            return {}, served
        update.sites = sites_on(update.entry, rows)
        return {"automation_fence": pause_plan(update.sites)}, Served()
    except FAILURES as error:
        explain(f"{update.entry}: {error}")
        raise Refused("automatic_site") from error


def check_again(update: Update) -> None:
    """A site can have been added or changed while the build was downloading."""
    try:
        check_tool_build(update.entry, update.target, update.to_version)
    except FAILURES as error:
        explain(f"{update.entry}: {error}")
        raise Refused("automatic_check") from error


def install_build(update: Update) -> None:
    """Install one checked build, or put the previous one back."""
    try:
        change_build(update)
    finally:
        while HELD_SITES:
            os.close(HELD_SITES.popitem()[1])


def change_build(update: Update) -> None:
    entry = update.entry
    if profile_path(entry) != update.source:
        raise Refused("automatic_changed")
    document, served = affected_sites(update)
    previous = generation(entry)
    client = profile_path(f"{entry}_redis")
    client = client if client.startswith("/nix/store/") else ""
    try:
        # A run that is killed or loses power from here on leaves the schedule paused, so no
        # later run reports success over a site it left on the other version.
        pause_schedule(GROUP)
        if update.kind == "php":
            item: dict[str, object] = {
                "entry": entry,
                "to": update.target,
                "client": update.client,
                "sites": update.sites,
            }
            update_php(item, document)
            for identifier in update.sites:
                verify_php_site(identifier, entry, update.target)
        else:
            set_profile(entry, update.target)
            if update.kind == "node":
                check_node_build(f"{PROFILE_ROOT}/{entry}", update.to_version)
            elif entry in SERVING_TOOLS:
                serve_with(entry, update.target, served)
                update.failing = still_failing(served)
            else:
                check_tool_build(entry, f"{PROFILE_ROOT}/{entry}", update.to_version)
        if profile_path(entry) != update.target:
            raise ValueError("A profile did not move to the new build.")
        # Inside the ``try``, so a stop request finds the build either named or rolled back.
        update.stop("succeeded", "")
    except (RunStopped, *FAILURES) as error:
        # A stop request must not cut the rollback short; systemd ends the run with SIGKILL
        # if it outlives the service's own stop limit. A first one can still arrive here.
        try:  # noqa: SIM105 - calling suppress() would open the same gap again
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        except RunStopped:
            pass
        # The stop can have come before the schedule was paused, and the result says it is.
        done("the schedule", partial(pause_schedule, GROUP))
        explain(f"{entry} update failed ({type(error).__name__}): {error}")
        stage("rollback")
        try:
            reason = roll_back(update, previous, client, document, served)
        except FAILURES as problem:
            explain(f"{entry} rollback failed ({type(problem).__name__}): {problem}")
            reason = "automatic_rollback_failed"
        raise RolledBack(reason) from error


# The run ------------------------------------------------------------------------------------


def report_updates(outcome: str, reason: str, updates: list[Update]) -> None:
    report(
        outcome,
        reason,
        {site for update in updates for site in update.sites},
        [
            dict(
                zip(
                    UPDATE_FIELDS,
                    (
                        update.entry,
                        update.from_version,
                        update.to_version,
                        update.outcome,
                        update.reason,
                        update.failing,
                    ),
                    strict=True,
                )
            )
            for update in updates
        ],
    )


def finish(updates: list[Update], reason: str = "") -> None:
    """One result for independent updates: what stopped decides its class and reason.

    ``reason`` is why every update without an outcome of its own did not run. It is also the
    whole run's reason when nothing changed, so an update refused earlier does not hide it. A
    tool held on its release line stops nothing.
    """
    for update in updates:
        if not update.outcome:
            update.stop("refused", reason)
    stopped = [update for update in updates if update.outcome != "succeeded" and not update.held]
    partly = [update for update in stopped if update.outcome == "partial"]
    changed = bool(partly) or any(update.outcome == "succeeded" for update in updates)
    if not stopped and not (reason and not changed):
        report_updates("succeeded", "", updates)
    elif changed:
        report_updates("partial", (partly or stopped)[0].reason, updates)
    else:
        report_updates("refused", reason or stopped[0].reason, updates)


def planned(run: dict[str, object], directory: pathlib.Path) -> list[Update]:
    """Every installed entry the channel has another build for, refused ones included."""
    channel, attributes = str(run.get("channel")), run.get("entries")
    if not isinstance(attributes, dict) or not all(
        entry in RECOGNIZED_LINES and isinstance(name, str) and ATTRIBUTE.fullmatch(name)
        for entry, name in attributes.items()
    ):
        raise ValueError("The maintenance payload names an unsupported runtime or tool.")
    installed = {
        entry: profile_path(entry)
        for entry in sorted(attributes, key=update_order)
        if not entry.endswith("_redis") and os.path.islink(f"{PROFILE_ROOT}/{entry}")
    }
    if not installed:
        return []
    offered, listed = newest_builds(channel, attributes, installed, directory)
    updates: list[Update] = []
    for entry, current in installed.items():
        if entry not in offered or offered[entry][1] == current:
            continue
        kind = entry_kind(entry)
        client = offered[f"{entry}_redis"] if kind == "php" else ("", "")
        update = Update(
            entry,
            kind,
            current,
            offered[entry][1],
            client[1],
            recognised_version(entry, current),
            offered[entry][0][:40],
        )
        updates.append(update)
        try:
            if not update.from_version:
                raise Refused("automatic_unrecognised")
            # The installed tool can be the one on another line, such as an older restic.
            if kind == "tool" and not named_version(entry, current):
                raise Refused("automatic_line")
            check_offer(entry, offered[entry], update.from_version, listed)
            if kind == "php":
                held = offered_redis(entry).removesuffix(REDIS_OBJECT)
                check_offer(f"{entry}_redis", client, named_version(f"{entry}_redis", held), listed)
        except Refused as refusal:
            update.stop("refused", refusal.reason)
    return updates


def entry_kind(entry: str) -> str:
    if entry in TOOL_LINES:
        return "tool"
    return "php" if entry.startswith("php") else "node"


def update_order(entry: str) -> tuple[bool, bool, str]:
    """Runtimes first, then the tools that run with them, and last what interrupts sites."""
    return entry in SERVING_TOOLS, entry in TOOL_LINES, entry


@contextlib.contextmanager
def working_directory() -> Iterator[pathlib.Path]:
    for leftover in glob.glob(f"{WORK}/{WORK_PREFIX}*"):
        shutil.rmtree(leftover, ignore_errors=True)
    if min(shutil.disk_usage(path).free for path in (WORK, "/nix")) < SPACE_BYTES:
        raise Refused("automatic_space")
    with tempfile.TemporaryDirectory(prefix=WORK_PREFIX, dir=WORK) as name:
        yield pathlib.Path(name)


def install_all(updates: list[Update], run: ScheduledRun) -> None:
    """Install every prepared build under the shared lock, each on its own."""
    hold_server(run, INSTALL_SECONDS)
    try:
        install_each(updates, run)
        resume_schedule(updates)
    except RunStopped:
        resume_schedule(updates)
        raise
    finish(updates)
    if any(update.outcome == "succeeded" for update in updates):
        remove_old_builds(updates)


def resume_schedule(updates: list[Update]) -> None:
    """Turn the timer on again after updates that all ended well; each one turned it off."""
    if any(update.outcome == "succeeded" for update in updates):
        done("the schedule", partial(enable_timer, maintenance_unit(GROUP, "timer")))


def install_each(updates: list[Update], run: ScheduledRun) -> None:
    for update in updates:
        if update.outcome:
            continue
        stage("install-" + update.entry.replace("_", "-"))
        try:
            run.need_time(INSTALL_SECONDS)
            install_build(update)
        except Refused as refusal:
            update.stop("refused", refusal.reason)
        except RolledBack as failure:
            update.stop("partial", failure.reason)
            raise Refused("maintenance_stopped") from failure


def remove_old_builds(updates: list[Update]) -> None:
    """Keep each updated runtime's previous build, and free what nothing uses any more."""
    try:
        for update in updates:
            if update.outcome == "succeeded":
                delete_generations(update.entry)
                if update.client:
                    delete_generations(f"{update.entry}_redis")
        collect_store()
    except FAILURES as error:
        explain(f"Older builds stay in the store: {error}")


def find_updates(run: dict[str, object], directory: pathlib.Path) -> list[Update]:
    stage("find")
    try:
        return planned(run, directory)
    except FAILURES as error:
        explain(f"{type(error).__name__}: {error}")
        raise Refused("automatic_channel") from error


def install_newer(updates: list[Update], run: ScheduledRun) -> None:
    """Fill ``updates`` with what the release offers and install it."""
    with working_directory() as directory:
        updates.extend(find_updates(run.options, directory))
        shutil.rmtree(directory / "release", ignore_errors=True)
        stage("download")
        for update in updates:
            if not update.outcome:
                try:
                    prepare_build(update, directory)
                except Refused as refusal:
                    update.stop("refused", refusal.reason)
        if all(update.outcome for update in updates):
            finish(updates)
            return
        install_all(updates, run)


def run_schedule(path: str) -> None:
    updates: list[Update] = []
    run_maintenance(path, partial(install_newer, updates), partial(finish, updates))
