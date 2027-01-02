"""A server updates its runtimes and tools from the release channel (#623, #643, ADR 0045).

The channel's two hosts are served on the server itself, from a small release whose builds
the test chooses. The installed build is an earlier release's PHP 8.4 and the newer one is this
release's, both with their official signatures. The fixture lock does not list the newer build,
so the controller recognizes it by its signature alone. As in the real release, the only
HAProxy is on another line, so every run holds it.
"""

import base64
import importlib
import json
import shlex
import time
from datetime import UTC, datetime
from typing import cast, override

from django.test import tag

from backups import change as backup_change
from bootstrap import foundation
from bootstrap.standing import Standing
from cache import instance
from discovery.models import SiteState
from discovery.observations import collect
from discovery.snapshot import CollectedSnapshot, Snapshot
from jobs.presentation import JobsView
from jobs.presentation import present as present_jobs
from jobs.schedules import ScheduleRow, schedule_work
from maintenance import observation as maintenance_observation
from maintenance import services
from maintenance.convention import maintenance_calendar
from maintenance.observation import OFF, ON, PAUSED, ObservedMaintenance, RunResult
from operations.inputs import InputShape, PreparationInputs, decode_inputs
from runtimes import automatic as runtime_automatic
from runtimes import catalog as runtime_catalog
from runtimes import revert as runtime_revert
from runtimes import signed
from runtimes import update as runtime_update
from runtimes import updates as runtime_updates
from runtimes.presentation import shown_runtimes, shown_updates
from servers.models import Server
from sites import change as site_change
from sites.client_change import SET_SITE_PHP_CLIENT
from sites.php_change import SET_SITE_PHP

from . import mirror
from .change_testing import apply_change, submit_change, submit_draft, wait_result
from .scenario_testing import SCENARIO_TAG
from .test_catalog_update import NIX, PROFILE, CatalogScenario
from .test_prepared_wordpress import OTHER_SITE
from .wordpress_testing import (
    WORDPRESS_DOMAIN,
    WORDPRESS_SITE,
    start_wordpress_cron_for_fence,
)

ROOT = "/run/s623"
ADDRESS = "127.0.0.77"
HOSTS = ("channels.nixos.org", "releases.nixos.org")
RELEASE = "nixos-26.11.1.0123456789ab"
SERVICE = "barectl-maintenance-runtimes.service"
# The v0.4.0 catalog's builds are the retired ones the mirror serves.
OLD_NIXPKGS = "7c8764b7"
# The real release's HAProxy. A held tool is never downloaded, so only its name matters here.
OTHER_LINE = ("3.5.2", "/nix/store/p0xjcnhd6aqrsdf1sh4302pyxs7f33cr-haproxy-3.5.2")
UBUNTU_UPDATES = "apt-daily-upgrade.service"
# Installs the same zlib1g files again from a package built on the server, without a network:
# python3 then maps a replaced library, and APT's own hook runs needrestart.
REPLACE_LIBRARY = f"""set -e
mkdir -p {ROOT}/zlib1g/DEBIAN
chmod 755 {ROOT}/zlib1g {ROOT}/zlib1g/DEBIAN
dpkg-query -L zlib1g | while read -r path; do
    if [ -f "$path" ] || [ -L "$path" ]; then echo "$path"; fi
done | tar -C / -cf - -T - 2>/dev/null | tar -C {ROOT}/zlib1g -xf -
dpkg-query -s zlib1g | sed '/^Status:/d' >{ROOT}/zlib1g/DEBIAN/control
dpkg-deb --build {ROOT}/zlib1g {ROOT}/zlib1g.deb >/dev/null
DEBIAN_FRONTEND=noninteractive timeout 60 \\
    apt-get install -y --reinstall --allow-downgrades {ROOT}/zlib1g.deb 2>&1"""
# The release's own library is not needed: each name is looked up whole.
EXPRESSION = """{ system, config, overlays }:
let builds = builtins.fromJSON (builtins.readFile ./builds.json); in {
  lib.splitString = separator: name: name;
  lib.getAttrFromPath = name: packages: {
    version = builtins.elemAt builds.${name} 0;
    out.outPath = builtins.elemAt builds.${name} 1;
  };
}
"""
SERVER = f"""import http.server, os, ssl
class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.headers["Host"] == "channels.nixos.org":
            self.send_response(302)
            self.send_header("Location", "https://releases.nixos.org/nixos/26.11/{RELEASE}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            super().do_GET()
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("{ROOT}/tls.crt", "{ROOT}/tls.key")
os.chdir("{ROOT}/files")
server = http.server.ThreadingHTTPServer(("{ADDRESS}", 443), Handler)
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
"""


class AutomaticScenario(CatalogScenario):
    """One site on an older PHP 8.4, and a release channel the test fills."""

    older: tuple[str, ...] = ("php84",)

    @override
    def setUp(self) -> None:
        super().setUp()
        self.old, self.old_version = self.retired("php84")
        for entry in self.older:
            path, _version = self.retired(entry)
            restart = {
                "caddy": "systemctl restart caddy.service",
                "composer": "true",
                "haproxy": "systemctl restart 'haproxy-site@*.service'",
                "wp-cli": "true",
            }.get(
                entry,
                f"systemctl restart php-fpm@{entry}.service 'php-fpm-site-{entry}@*.service'",
            )
            self.native(
                f"{NIX}/nix-store --realise {shlex.quote(path)} >/dev/null && "
                f"{NIX}/nix-env --profile {PROFILE}/{entry} --set {shlex.quote(path)} && "
                f"{NIX}/nix-env --profile {PROFILE}/{entry} --delete-generations old && {restart}",
                timeout=120,
            )
        self.use_catalog(self.fixture(self.old, self.old_version))
        importlib.reload(runtime_automatic)
        self.redis = self.listed("php84_redis")
        self.create_site()
        self.prepare_channel()

    @override
    def tearDown(self) -> None:
        try:
            self.native(
                "systemctl disable --now barectl-maintenance-runtimes.timer; "
                f"systemctl kill --signal=KILL {SERVICE}; "
                "rm -rf /etc/systemd/system/barectl-maintenance-runtimes.* "
                f"/etc/barectl/maintenance {PROFILE}/php84_redis* "
                f"{PROFILE}/nodejs_22*; systemctl stop s623-channel;"
                f" sed '/{ADDRESS}/d' /etc/hosts >{ROOT}/hosts; cat {ROOT}/hosts >/etc/hosts;"
                f" rm -rf {ROOT}; systemctl daemon-reload;"
                " true"
            )
        finally:
            super().tearDown()
            importlib.reload(runtime_automatic)

    def write(self, path: str, content: bytes) -> None:
        encoded = base64.b64encode(content).decode()
        self.native(f"printf %s {encoded} | base64 -d >{shlex.quote(path)}")

    def listed(self, entry: str) -> str:
        architecture = runtime_catalog.architecture_of(self.native("uname -m").strip())
        document = json.loads(self.original_lock.read_text())
        return str(document["entries"][entry]["builds"][str(architecture)]["path"])

    def retired(self, entry: str) -> tuple[str, str]:
        architecture = str(runtime_catalog.architecture_of(self.native("uname -m").strip()))
        return next(
            (str(row["path"]), str(row["version"]))
            for row in json.loads(self.original_lock.read_text())["retired"]
            if (row["entry"], row["architecture"]) == (entry, architecture)
            and row["nixpkgs"].startswith(OLD_NIXPKGS)
        )

    @override
    def fixture(self, path: str, version: str) -> dict[str, object]:
        """A lock that offers the older PHP 8.4 pair and does not know this release's."""
        document = super().fixture(path, version)
        client, client_version = self.retired("php84_redis")
        architecture = str(runtime_catalog.architecture_of(self.native("uname -m").strip()))
        entries = cast(dict[str, dict[str, dict[str, dict[str, object]]]], document["entries"])
        offered = entries["php84_redis"]["builds"][architecture]
        offered.update(path=client, version=client_version)
        unlisted = (self.original_php84, path, client)
        retired = cast(list[dict[str, object]], document["retired"])
        document["retired"] = [row for row in retired if row["path"] not in unlisted]
        return document

    def prepare_channel(self) -> None:
        certificate, key = mirror.mirror_certificate(HOSTS)
        self.native(f"install -d -m 755 {ROOT} {ROOT}/files/nixos/26.11/{RELEASE}")
        self.write(f"{ROOT}/tls.crt", certificate.read_bytes())
        self.write(f"{ROOT}/tls.key", key.read_bytes())
        self.write(f"{ROOT}/serve.py", SERVER.encode())
        self.native(f"echo '{ADDRESS} {' '.join(HOSTS)}' >>/etc/hosts")

    def open_channel(self) -> None:
        """Serve the release; Barectl refuses a server with a foreign listener on port 443."""
        self.native(
            f"systemd-run --quiet --collect --unit=s623-channel -- python3 {ROOT}/serve.py; "
            f"curl --silent --retry 20 --retry-delay 0 --retry-connrefused --output /dev/null "
            f"https://{HOSTS[1]}/"
        )

    def offer(self, version: str, path: str) -> None:
        """Publish a release whose PHP 8.4 is ``path``; everything else is this release's."""
        self.publish({"php84": (version, path)})

    def publish(self, chosen: dict[str, tuple[str, str]]) -> None:
        """Publish a release with the ``chosen`` builds; everything else is this release's."""
        chosen = {"haproxy": OTHER_LINE, **chosen}
        builds: dict[str, tuple[str, str]] = {}
        for entry, name in cast(
            dict[str, str], runtime_automatic.run_document()["entries"]
        ).items():
            listed = self.listed(entry)
            builds[name] = chosen.get(entry) or (signed.named_version(entry, listed), listed)
        directory = f"{ROOT}/files/nixos/26.11/{RELEASE}"
        self.native(f"rm -rf {ROOT}/{RELEASE}; install -d {ROOT}/{RELEASE}")
        self.write(f"{ROOT}/{RELEASE}/default.nix", EXPRESSION.encode())
        self.write(f"{ROOT}/{RELEASE}/builds.json", json.dumps(builds).encode())
        paths = "\n".join(path for _version, path in builds.values()) + "\n"
        self.write(f"{ROOT}/store-paths", paths.encode())
        self.native(
            f"xz -c {ROOT}/store-paths >{directory}/store-paths.xz; "
            f"tar -C {ROOT} -cJf {directory}/nixexprs.tar.xz {RELEASE}"
        )

    def set_schedule(self, at: str = "04:00", timezone: str = "UTC") -> None:
        apply_change(
            self, runtime_automatic.SET_AUTOMATIC_UPDATES, self.inputs(at, timezone), timeout=60
        )

    def inputs(self, at: str = "04:00", timezone: str = "UTC") -> PreparationInputs:
        value: dict[str, object] = {"version": 1, "state": OFF}
        if at:
            value = {
                "version": 1,
                "state": ON,
                "frequency": "daily",
                "weekday": "",
                "at": at,
                "timezone": timezone,
            }
        return decode_inputs(value, (), InputShape.MAINTENANCE_SCHEDULE)

    def schedule(self) -> ObservedMaintenance:
        with self.shell() as shell:
            rows = maintenance_observation.read(shell)
        if rows is None:
            self.fail("The schedule could not be read.")
        return rows[0]

    def run_now(self) -> RunResult:
        """Start the service as its timer does, and read the result back."""
        self.open_channel()
        self.native(f"systemctl start {SERVICE}; true", timeout=170)
        return self.finished()

    def finished(self, timeout: float = 120) -> RunResult:
        """The run's result, with the release channel closed again."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self.schedule()
            if found.last and found.last.outcome and not found.running:
                self.native("systemctl stop s623-channel")
                return found.last
            time.sleep(1)
        raise AssertionError("No result: " + self.journal())

    def journal(self) -> str:
        return self.native(f"journalctl -u {SERVICE} -n 60 --no-pager")

    def assert_serves(self, path: str) -> None:
        self.assertEqual(self.native(f"readlink -f {PROFILE}/php84").strip(), path)
        self.assertEqual(self.runtime_version(), "8.4")
        running = self.native(
            "readlink -f /proc/$(systemctl show -P MainPID "
            f"php-fpm-site-php84@{self.site}.service)/exe"
        )
        self.assertEqual(running, self.native(f"readlink -f {path}/bin/.php-fpm-wrapped"))

    def jobs(self, collected: CollectedSnapshot) -> JobsView:
        """The Jobs page of a fresh controller."""
        snapshot = Snapshot(collected, datetime.now(UTC), "web.example.com")
        return present_jobs(snapshot, Server(pk=1), may_view_changes=True)

    def automatic(self, view: JobsView) -> ScheduleRow:
        group = next(group for group in view.groups if group.key == "automatic")
        row = next(row for row in group.rows if row.key == "server:runtimes")
        return cast(ScheduleRow, row)

    def discover(self) -> CollectedSnapshot:
        """What a fresh controller with an empty database reads."""
        with self.shell() as shell:
            return collect(shell, releases=True)


@tag(SCENARIO_TAG)
class AutomaticRuntimeUpdate(AutomaticScenario):
    prefix = "s623a"
    site = "s623a"

    def test_the_timer_installs_a_newer_signed_build_a_fresh_controller_recognizes(self) -> None:
        new = self.original_php84
        version = signed.named_version("php84", new)
        self.offer(version, new)
        old_node, old_node_version = self.retired("nodejs_22")
        self.native(
            f"{NIX}/nix-store --realise {shlex.quote(old_node)} >/dev/null && "
            f"{NIX}/nix-env --profile {PROFILE}/nodejs_22 --set {shlex.quote(old_node)}"
        )
        node = self.listed("nodejs_22")
        node_version = signed.named_version("nodejs_22", node)
        # The server's own clock names the next whole minute the timer can still reach.
        at = self.native("date -u -d '+75 seconds' +%H:%M").strip()
        self.set_schedule(at)
        self.assertEqual(self.schedule().state, ON)
        self.open_channel()
        # The run waits and downloads before it changes anything, so the requests cover it all.
        self.native(
            f"timeout 90 sh -c 'until systemctl is-active {SERVICE} | grep -qx activating; "
            "do sleep 0.2; done'"
        )
        self.start_requests()
        self.assertNotIn("barectl-stage install", self.journal())
        try:
            last = self.finished()
        finally:
            self.stop_requests()
        self.assertEqual(last.outcome, "succeeded", self.journal())
        self.assert_no_failures()
        self.assertEqual(last.sites, (self.site,))
        self.assertEqual(
            [(row.entry, row.from_version, row.to_version) for row in last.updates],
            [
                ("nodejs_22", old_node_version, node_version),
                ("php84", self.old_version, version),
                ("haproxy", signed.named_version("haproxy", self.listed("haproxy")), "3.5.2"),
            ],
        )
        self.assert_serves(new)
        self.assertEqual(
            self.native(f"{PROFILE}/nodejs_22/bin/node --version").strip(), f"v{node_version}"
        )
        self.assertEqual(self.native(f"readlink -f {PROFILE}/php84_redis").strip(), self.redis)

        observed = self.discover()
        row = next(row for row in observed.runtimes if row.entry == "php84")
        self.assertEqual((row.version, row.problem), (version, ""))
        site = next(site for site in observed.sites.value if site.identifier == self.site)
        self.assertEqual(site.state, SiteState.MANAGED, site)
        self.assertEqual(observed.maintenance.value[0].last, last)
        with self.shell() as shell:
            found = runtime_update.read_profiles(shell)
        if found is None:
            self.fail("The profiles could not be read.")
        architecture = runtime_catalog.architecture_of(self.native("uname -m").strip())
        if architecture is None:
            self.fail("No supported architecture.")
        self.assertEqual(
            [
                row.entry
                for row in runtime_updates.updates(architecture, found.paths, {}, found.signed)
            ],
            [],
        )
        # The object cache uses the client that came with the installed build, and a revert
        # brings back the client of the build it returns to.
        pool = f"cat /etc/php-fpm/sites/{self.site}/php84/pools/*.conf"
        apply_change(
            self,
            SET_SITE_PHP_CLIENT,
            PreparationInputs(identifier=self.site, php_client=True),
            timeout=60,
        )
        self.assertIn(self.redis, self.native(pool))
        # The same controller can still change the server; the previous build stays for it.
        apply_change(self, runtime_revert.REVERT_RUNTIME, PreparationInputs("php84"), timeout=120)
        self.assert_serves(self.old)
        self.assertIn(self.retired("php84_redis")[0], self.native(pool))
        self.assertEqual(self.schedule().state, PAUSED)


@tag(SCENARIO_TAG)
class AutomaticRuntimeInterruption(AutomaticScenario):
    """A new build that crashes as a site starts on it, and a run killed between two moves."""

    prefix = "s623i"
    site = "s623i"

    def crash_new_build(self, new: str) -> None:
        unit = f"php-fpm-site-php84@{self.site}.service"
        self.native(
            "systemd-run --quiet --collect --unit=s623-crash -- /bin/sh -c "
            + shlex.quote(
                f"wrapped=$(readlink -f {new}/bin/.php-fpm-wrapped); while :; do "
                f"pid=$(systemctl show -P MainPID {unit}); "
                '[ "$(readlink -f /proc/$pid/exe)" != "$wrapped" ] || kill -9 $pid; done'
            )
        )
        self.addCleanup(self.native, "systemctl stop s623-crash 2>/dev/null; true")

    def test_a_crashing_build_is_rolled_back_and_a_killed_run_leaves_updates_paused(self) -> None:
        new = self.original_php84
        self.offer(signed.named_version("php84", new), new)
        self.set_schedule()
        self.crash_new_build(new)
        self.start_requests()
        try:
            last = self.run_now()
        finally:
            self.stop_requests()
        self.assertEqual(
            (last.outcome, last.reason), ("partial", "automatic_rolled_back"), self.journal()
        )
        self.assert_no_failures()
        self.assert_serves(self.old)
        self.assertEqual(self.schedule().state, PAUSED)
        self.native("systemctl stop s623-crash")

        self.set_schedule()
        self.open_channel()
        self.native(
            f"systemctl start --no-block {SERVICE}; timeout 100 sh -c "
            + shlex.quote(f'until [ "$(readlink -f {PROFILE}/php84)" = {new} ]; do sleep 0.1; done')
            + f"; systemctl kill --signal=KILL {SERVICE}; systemctl stop s623-channel",
            timeout=170,
        )
        found = self.schedule()
        self.assertEqual((found.state, found.running), (PAUSED, False), self.journal())
        if found.last is None:
            self.fail("The killed run is not shown.")
        self.assertEqual(found.last.outcome, "")
        # The site kept serving from the other version; an ordinary change brings it back.
        self.assertEqual(self.runtime_version(), "8.5")
        apply_change(self, SET_SITE_PHP, PreparationInputs("php84", self.site), timeout=60)
        self.assert_serves(new)


@tag(SCENARIO_TAG)
class AutomaticRuntimeRefusals(AutomaticScenario):
    prefix = "s623r"
    site = "s623r"

    def refused(self, version: str, path: str) -> str:
        self.offer(version, path)
        last = self.run_now()
        self.assertEqual(last.outcome, "refused", self.journal())
        self.assert_serves(self.old)
        return last.reason

    def assert_clock_changes(self) -> None:
        """A skipped time does not run that day; a repeated time runs at its first occurrence."""
        for base, days in (
            # Berlin skips 02:30 on 28 March 2027 and repeats it on 31 October 2027.
            ("2027-03-27 12:00:00 UTC", ["2027-03-29 00:30:00", "2027-03-30 00:30:00"]),
            ("2027-10-30 12:00:00 UTC", ["2027-10-31 00:30:00", "2027-11-01 01:30:00"]),
        ):
            expression = maintenance_calendar("daily", "", "02:30", "Europe/Berlin")
            output = self.native(
                f"TZ=UTC LC_ALL=C systemd-analyze calendar --base-time='{base}' --iterations=2 "
                + shlex.quote(expression)
            )
            with self.subTest(base=base):
                for day in days:
                    self.assertIn(day, output)

    def hold_ubuntu_updates(self, directives: str) -> None:
        """Keep Ubuntu's own update service unfinished, so a run waits for it."""
        fixture = f"/run/systemd/system/{UBUNTU_UPDATES}.d"
        self.native(
            f"install -d {fixture}; printf '[Service]\\nExecStart=\\n{directives}\\n' "
            f">{fixture}/s640.conf; systemctl daemon-reload; "
            f"systemctl start --no-block {UBUNTU_UPDATES}"
        )

    def release_ubuntu_updates(self) -> None:
        self.native(
            f"systemctl stop {UBUNTU_UPDATES}; systemctl reset-failed {UBUNTU_UPDATES}; "
            f"rm -rf /run/systemd/system/{UBUNTU_UPDATES}.d; systemctl daemon-reload; true"
        )

    def invocation(self) -> str:
        return self.native(f"systemctl show -P InvocationID {SERVICE}").strip()

    def start_waiting_run(self, hold: int = 0) -> str:
        """Start a run, which then waits for Ubuntu's updates, and name it.

        ``hold`` seconds later it must still be waiting.
        """
        self.native(
            f"systemctl start --no-block {SERVICE}; timeout 20 sh -c 'until journalctl -o cat "
            f"_SYSTEMD_INVOCATION_ID=$(systemctl show -P InvocationID {SERVICE}) "
            f'| grep -q "barectl-stage wait"; do sleep 0.2; done\'; sleep {hold}'
        )
        invocation = self.invocation()
        waiting = self.native(f"journalctl -o cat _SYSTEMD_INVOCATION_ID={invocation}")
        self.assertIn("barectl-stage wait", waiting)
        self.assertNotIn("barectl-stage find", waiting)
        self.assertTrue(self.schedule().running)
        return invocation

    def assert_only_a_change_stops_a_waiting_run(self) -> None:
        """An update that replaces its libraries leaves a run alone; a schedule change ends it."""
        # Between two attempts the service has no process, so a reviewed change is admitted.
        self.hold_ubuntu_updates("ExecStart=/bin/false\\nRestart=on-failure\\nRestartSec=600")
        try:
            # Longer than the run's own first wait and one more look.
            invocation = self.start_waiting_run(hold=6)
            output = self.native(REPLACE_LIBRARY, timeout=90)
            self.assertIn("Service restarts being refused by systemd:\n " + SERVICE, output)
            self.assertEqual(self.invocation(), invocation)
            self.assertTrue(self.schedule().running)

            self.set_schedule("05:00")
            changed = self.schedule()
            self.assertEqual((changed.state, changed.at, changed.running), (ON, "05:00", False))
            if changed.last is None:
                self.fail("The stopped run is not shown.")
            self.assertEqual(
                (changed.last.outcome, changed.last.reason), ("refused", "maintenance_stopped")
            )
            self.assertNotEqual(self.start_waiting_run(), invocation)
            self.set_schedule(at="")
            off = self.schedule()
            self.assertEqual((off.state, off.running), (OFF, False))
            self.assertEqual(
                self.native(f"systemctl show -P LoadState {SERVICE}").strip(), "not-found"
            )
        finally:
            self.release_ubuntu_updates()
        self.set_schedule()

    def assert_waits_and_skips(self) -> None:
        """The run waits for Ubuntu's updates, then leaves a server with site work alone."""
        copy = f"barectl-site-{self.site}-copy.service"
        self.native(f"systemd-run --quiet --collect --unit={copy} -- sleep 300")
        self.hold_ubuntu_updates("ExecStart=/bin/sleep 300")
        try:
            self.start_waiting_run()
            # Ubuntu's updates keep other work from being judged, and the schedules stay shown.
            view = self.jobs(self.discover())
            self.assertFalse(view.target_stack)
            self.assertIn("Check the server again in a few minutes", view.notices[0].text)
            self.assertEqual(self.automatic(view).state, "A run is in progress")
            self.open_channel()
            self.release_ubuntu_updates()
            last = self.finished()
        finally:
            self.release_ubuntu_updates()
            self.native(f"systemctl stop {copy}; true")
        self.assertEqual(
            (last.outcome, last.reason, last.this_boot),
            ("refused", "maintenance_site_work", True),
            self.journal(),
        )
        self.assert_serves(self.old)
        rows, warnings = schedule_work(self.discover(), Server(pk=1))
        row = next(row for row in rows if row.key == "server:runtimes")
        self.assertEqual(warnings, ())
        self.assertEqual(row.title, "Automatic runtime and tool updates")
        self.assertEqual(
            row.attention_sentence,
            "Last run: A site backup, copy, check or cleanup was running. Nothing changed, "
            "and the next run tries again.",
        )
        self.assertIsNotNone(row.next_run_at)

    def test_only_a_signed_newer_build_that_passes_its_checks_reaches_a_site(self) -> None:
        self.assert_clock_changes()
        self.set_schedule()
        master = self.native(f"systemctl show -P InvocationID php-fpm-site-php84@{self.site}")
        unsigned = self.add_build(self.original_php84, base="php-with-extensions-8.4.99")
        self.assertEqual(self.refused("8.4.99", unsigned), "automatic_signature")
        other = self.original_php85
        version = signed.named_version("php85", other)
        self.assertEqual(self.refused(version, other), "automatic_line")
        older = self.original_php84.rsplit("-", 1)[0] + "-8.4.0"
        self.assertEqual(self.refused("8.4.0", older), "automatic_older")
        configuration = "/etc/php-fpm/php84/php-fpm.conf"
        self.native(f"cp -a {configuration} {ROOT}/saved; echo 'broken = [' >>{configuration}")
        try:
            new = self.original_php84
            version = signed.named_version("php84", new)
            self.assertEqual(self.refused(version, new), "automatic_check")
        finally:
            self.native(f"cp -a {ROOT}/saved {configuration}")
        self.assert_only_a_change_stops_a_waiting_run()
        self.assert_waits_and_skips()
        # The site's own master never restarted, and nothing paused the schedule.
        self.assertEqual(
            self.native(f"systemctl show -P InvocationID php-fpm-site-php84@{self.site}"), master
        )
        self.assertEqual(self.schedule().state, ON)


@tag(SCENARIO_TAG)
class AutomaticRuntimeRollback(AutomaticScenario):
    prefix = "s623b"
    site = "s623b"

    def test_a_failed_update_returns_every_site_and_pauses_until_it_is_resumed(self) -> None:
        new = self.original_php84
        self.offer(signed.named_version("php84", new), new)
        # Two controllers review the same server; only the first review can apply.
        with self.shell() as shell:
            kind = runtime_automatic.SET_AUTOMATIC_UPDATES
            late = kind.review(kind.inspect(shell, self.inputs("05:00")), self.inputs("05:00"))
        self.set_schedule()
        with self.shell() as shell:
            wait_result(
                self,
                submit_draft(self, shell, kind, late),
                expected="refused",
                reason="evidence",
            )
        self.assertEqual(self.schedule().at, "04:00")

        self.open_channel()
        self.start_requests()
        try:
            self.native(
                f"systemctl start --no-block {SERVICE}; timeout 100 sh -c "
                + shlex.quote(
                    f'until [ "$(readlink -f {PROFILE}/php84)" = {new} ]; do sleep 0.1; done'
                )
                + f"; systemctl kill --kill-whom=main --signal=TERM {SERVICE}",
                timeout=170,
            )
            last = self.finished()
        finally:
            self.stop_requests()
        self.assertEqual(
            (last.outcome, last.reason), ("partial", "automatic_rolled_back"), self.journal()
        )
        self.assert_no_failures()
        self.assert_serves(self.old)
        self.assertEqual(self.schedule().state, PAUSED)
        self.native(f"test ! -e {PROFILE}/php84_redis")
        observed = self.discover()
        site = next(site for site in observed.sites.value if site.identifier == self.site)
        self.assertEqual(site.state, SiteState.MANAGED, site)

        self.set_schedule()
        self.assertEqual(self.schedule().state, ON)
        self.assertEqual(self.run_now().outcome, "succeeded", self.journal())
        self.assert_serves(new)
        submitted = submit_change(self, runtime_automatic.SET_AUTOMATIC_UPDATES, self.inputs(at=""))
        wait_result(self, submitted)
        self.assertEqual(self.schedule().state, OFF)
        self.native("test ! -e /etc/barectl/maintenance/runtimes.sh")


class AutomaticToolScenario(AutomaticScenario):
    """The site's PHP is current and the tools are older. The fixture lock does not list this
    release's Caddy and Composer, so only their signatures recognize them.
    """

    older: tuple[str, ...] = ("caddy", "composer", "haproxy")
    unlisted: tuple[str, ...] = ("caddy", "composer")

    @override
    def setUp(self) -> None:
        # These bake in the lock too. The cleanup runs after the original lock is back.
        self.addCleanup(self.reload_kinds)
        super().setUp()

    @override
    def use_catalog(self, document: dict[str, object]) -> None:
        super().use_catalog(document)
        self.reload_kinds()

    def reload_kinds(self) -> None:
        for module in (foundation, site_change, backup_change):
            importlib.reload(module)

    @override
    def create_site(self) -> None:
        self.add_site(self.site)

    def add_site(self, identifier: str) -> None:
        inputs = PreparationInputs("php84", identifier, (f"{identifier}.example.com",))
        apply_change(self, site_change.CREATE_SITE, inputs, timeout=60)

    @override
    def fixture(self, path: str, version: str) -> dict[str, object]:
        document: dict[str, object] = json.loads(self.original_lock.read_text())
        architecture = str(runtime_catalog.architecture_of(self.native("uname -m").strip()))
        entries = cast(dict[str, dict[str, dict[str, dict[str, object]]]], document["entries"])
        for entry in self.unlisted:
            path, version = self.retired(entry)
            entries[entry]["builds"][architecture].update(path=path, version=version)
            document["retired"] = [
                row
                for row in cast(list[dict[str, object]], document["retired"])
                if row["path"] != path
            ]
        return document

    def newer(self, entry: str) -> tuple[str, str]:
        path = self.listed(entry)
        return signed.named_version(entry, path), path

    def current(self, entry: str) -> tuple[str, str]:
        path, version = self.retired(entry)
        return version, path

    def assert_runs(self, unit: str, entry: str, path: str) -> None:
        """The profile selects ``path`` and the service runs its executable."""
        self.assertEqual(self.native(f"readlink -f {PROFILE}/{entry}").strip(), path)
        self.assertEqual(
            self.native(f"readlink -f /proc/$(systemctl show -P MainPID {unit})/exe"),
            self.native(f"readlink -f {path}/bin/{entry}"),
        )


@tag(SCENARIO_TAG)
class AutomaticToolUpdate(AutomaticToolScenario):
    prefix = "s643u"
    site = "s643u"

    def test_a_run_updates_tools_and_a_fresh_controller_still_manages_the_server(self) -> None:
        proxy = self.native(f"systemctl show -P InvocationID haproxy-site@{self.site}")
        self.publish({})
        self.set_schedule()
        last = self.run_now()
        self.assertEqual((last.outcome, last.reason), ("succeeded", ""), self.journal())
        caddy, composer = self.newer("caddy"), self.newer("composer")
        self.assertEqual(
            [
                (row.entry, row.from_version, row.to_version, row.outcome, row.reason)
                for row in last.updates
            ],
            [
                ("composer", self.current("composer")[0], composer[0], "succeeded", ""),
                ("caddy", self.current("caddy")[0], caddy[0], "succeeded", ""),
                ("haproxy", self.current("haproxy")[0], "3.5.2", "refused", "automatic_line"),
            ],
        )
        self.assertEqual(last.sites, (self.site,))
        self.assertEqual(self.schedule().state, ON)
        self.assert_runs("caddy.service", "caddy", caddy[1])
        self.assertEqual(self.runtime_version(), "8.4")
        self.assertIn(
            f"Composer version {composer[0]}",
            self.native(
                f"runuser -u s{self.site} -- env HOME=/tmp "
                f"/var/www/{self.site}/bin/composer --version --no-ansi"
            ),
        )
        # HAProxy on another line is left alone: same build, same process.
        self.assert_runs(f"haproxy-site@{self.site}.service", "haproxy", self.current("haproxy")[1])
        self.assertEqual(
            self.native(f"systemctl show -P InvocationID haproxy-site@{self.site}"), proxy
        )

        observed = self.discover()
        if observed.standing is None:
            self.fail("The host was not judged.")
        self.assertEqual(observed.standing.standing, Standing.TARGET_STACK, observed.standing)
        self.assertEqual(set(observed.standing.signed), {caddy[1], composer[1]})
        site = next(row for row in observed.sites.value if row.identifier == self.site)
        self.assertEqual(site.state, SiteState.MANAGED, site)
        self.assertEqual(
            [row.entry for row in shown_updates(observed, shown_runtimes(observed))], ["haproxy"]
        )
        other = "s643other"
        self.add_site(other)
        backup = PreparationInputs("", other)
        apply_change(self, backup_change.ENABLE, backup, timeout=150, secret=b"s643-native-secret")
        apply_change(self, backup_change.BACK_UP_FULL, backup, timeout=150)


@tag(SCENARIO_TAG)
class AutomaticToolRollback(AutomaticToolScenario):
    """A Caddy build that passes its checks, starts and then answers no request."""

    older: tuple[str, ...] = ("caddy", "composer", "wp-cli")
    prefix = "s643b"
    site = "s643b"
    drop_in = "/run/systemd/system/caddy.service.d"

    def silence_new_caddy(self, path: str) -> None:
        script = (
            f'[ "$(readlink -f /proc/$1/exe)" != "$(readlink -f {path}/bin/caddy)" ] '
            "|| kill -STOP $1\n"
        )
        self.write(f"{ROOT}/silence.sh", script.encode())
        self.native(f"install -d {self.drop_in}")
        unit = f"[Service]\nExecStartPost=+/bin/sh {ROOT}/silence.sh $MAINPID\n"
        self.write(f"{self.drop_in}/s643.conf", unit.encode())
        self.native("systemctl daemon-reload")

    def let_caddy_answer(self) -> None:
        self.native(f"rm -rf {self.drop_in}; systemctl daemon-reload")

    def assert_unsigned_is_refused(self) -> None:
        source = self.listed("composer")
        path = self.native(
            "parent=$(mktemp -d /run/s643.XXXXXX); "
            f"cp -R --no-preserve=mode {source} $parent/composer-2.99.0; "
            f"{NIX}/nix-store --add $parent/composer-2.99.0; rm -rf $parent"
        ).strip()
        self.added_builds.append(path)
        current = {name: self.current(name) for name in ("caddy", "wp-cli")}
        self.publish({"composer": ("2.99.0", path), **current})
        last = self.run_now()
        self.assertEqual(
            (last.outcome, last.reason), ("refused", "automatic_signature"), self.journal()
        )
        self.assertEqual(
            self.native(f"readlink -f {PROFILE}/composer").strip(), self.current("composer")[1]
        )
        self.assertEqual(self.schedule().state, ON)

    def test_a_caddy_that_does_not_serve_returns_and_a_later_run_updates_every_tool(self) -> None:
        self.set_schedule()
        self.assert_unsigned_is_refused()

        caddy = self.newer("caddy")[1]
        self.publish({name: self.current(name) for name in ("composer", "wp-cli")})
        self.silence_new_caddy(caddy)
        try:
            last = self.run_now()
        finally:
            self.let_caddy_answer()
        self.assertEqual(
            (last.outcome, last.reason), ("partial", "automatic_rolled_back"), self.journal()
        )
        # The check that needs no working site found it.
        self.assertIn("the web server does not answer", self.journal())
        self.assertEqual(
            [(row.entry, row.outcome) for row in last.updates],
            [("caddy", "partial"), ("haproxy", "refused")],
        )
        self.assert_runs("caddy.service", "caddy", self.current("caddy")[1])
        self.assertEqual(self.runtime_version(), "8.4")
        self.assertEqual(self.schedule().state, PAUSED)
        self.assert_a_paused_schedule_is_shown_while_caddy_is_down()

        self.set_schedule()
        self.publish({})
        last = self.run_now()
        self.assertEqual((last.outcome, last.reason), ("succeeded", ""), self.journal())
        self.assertEqual(
            [(row.entry, row.outcome) for row in last.updates],
            [
                ("composer", "succeeded"),
                ("wp-cli", "succeeded"),
                ("caddy", "succeeded"),
                ("haproxy", "refused"),
            ],
        )
        self.assert_runs("caddy.service", "caddy", caddy)
        self.assertEqual(self.runtime_version(), "8.4")
        self.assertEqual(self.schedule().state, ON)
        self.assert_wp_cli_is_rebuilt(last)
        self.assert_restic_is_checked()

    def assert_a_paused_schedule_is_shown_while_caddy_is_down(self) -> None:
        self.native("systemctl stop caddy.service")
        try:
            view = self.jobs(self.discover())
        finally:
            self.native("systemctl start caddy.service")
        self.assertFalse(view.target_stack)
        self.assertIn("the web server. Choose Set up server", view.notices[0].text)
        self.assertIn("Paused. Last run", self.automatic(view).attention_sentence)
        self.assertEqual(view.groups[0].key, "attention")

    def assert_wp_cli_is_rebuilt(self, last: RunResult) -> None:
        """The same version from another build, which every site's command then runs."""
        row = next(row for row in last.updates if row.entry == "wp-cli")
        version, path = self.newer("wp-cli")
        self.assertEqual((row.from_version, row.to_version), (version, version))
        self.assertNotEqual(path, self.current("wp-cli")[1])
        self.assertEqual(self.native(f"readlink -f {PROFILE}/wp-cli").strip(), path)
        self.assertIn(
            f"WP-CLI {version}",
            self.native(
                f"runuser -u s{self.site} -- env HOME=/tmp /var/www/{self.site}/bin/wp --version"
            ),
        )

    def assert_restic_is_checked(self) -> None:
        """No older restic of this line exists, so the run's own check tests the listed one."""
        version, path = self.newer("restic")
        self.native(f"{NIX}/nix-store --realise {shlex.quote(path)} >/dev/null", timeout=120)
        functions = runtime_automatic.PROGRAM.source.rpartition("if sys.argv[2].startswith")[0]
        check = "\ncheck_tool_build('restic', sys.argv[1], sys.argv[2])\n"
        source = ("import base64,gzip,json,sys\n" + functions + check).encode()
        for reported, status, problem in (
            (version, 0, ""),
            ("0.20.99", 1, "does not report restic 0.20.99"),
        ):
            with self.subTest(reported=reported), self.shell() as shell:
                result = shell.run(f"python3 - {shlex.quote(path)} {reported} 2>&1", stdin=source)
                self.assertEqual(result.exit_status, status, result.stdout)
                self.assertIn(problem, result.stdout)


@tag(SCENARIO_TAG)
class AutomaticProxyRollback(AutomaticToolScenario):
    """Three sites, and a HAProxy build that stops serving the second one."""

    older: tuple[str, ...] = ("haproxy",)
    unlisted: tuple[str, ...] = ()
    prefix = "s643p"
    site = "s643pa"
    others = ("s643pb", "s643pc")

    def change_page(self, identifier: str, statement: str) -> None:
        """Put one statement first in the site's page; the age makes OPcache take it at once."""
        page = f"/var/www/{identifier}/current/public/index.php"
        self.native(
            f"sed '1s/<?php/<?php {statement};/' {page} >{ROOT}/page && "
            f"grep -q '{statement}' {ROOT}/page && cat {ROOT}/page >{page} && "
            f"touch -d '-1 minute' {page}"
        )

    def status(self, identifier: str) -> str:
        return self.native(
            "curl --silent --output /dev/null --write-out '%{http_code}' --max-time 10 "
            f"--header 'Host: {identifier}.example.com' http://127.0.0.1/"
        )

    def proxies(self) -> list[str]:
        """Each site's proxy process, named by its systemd invocation."""
        return [
            self.native(f"systemctl show -P InvocationID haproxy-site@{name}").strip()
            for name in (self.site, *self.others)
        ]

    def freeze_new_proxy(self, identifier: str, path: str) -> None:
        """Stop the site's new proxy once it has started, so only its readiness check fails."""
        unit = f"haproxy-site@{identifier}.service"
        self.native(
            "systemd-run --quiet --collect --unit=s643-freeze -- /bin/sh -c "
            + shlex.quote(
                f"new=$(readlink -f {path}/bin/haproxy); "
                f'until [ "$(readlink -f /proc/$(systemctl show -P MainPID {unit})/exe)" = "$new" '
                f"] && [ -S /run/haproxy/{identifier}/admin.sock ]; do sleep 0.05; done; "
                f"systemctl kill --signal=STOP {unit}"
            )
        )
        self.addCleanup(self.native, "systemctl stop s643-freeze 2>/dev/null; true")

    def assert_every_proxy_runs(self, path: str) -> None:
        for name in (self.site, *self.others):
            self.assert_runs(f"haproxy-site@{name}.service", "haproxy", path)

    def test_a_failed_site_returns_every_moved_proxy_and_interrupts_no_other(self) -> None:
        for name in self.others:
            self.add_site(name)
        second, third = self.others
        # The page answers only after the proxy is frozen, so the check cannot pass before that.
        self.change_page(second, "sleep(1)")
        (new_version, new), (old_version, old) = self.newer("haproxy"), self.current("haproxy")
        self.publish({"haproxy": (new_version, new)})
        self.set_schedule()
        before = self.proxies()
        self.freeze_new_proxy(second, new)
        last = self.run_now()
        self.assertEqual(
            (last.outcome, last.reason), ("partial", "automatic_rolled_back"), self.journal()
        )
        self.assertIn(f"{second} does not answer", self.journal())
        self.assertEqual(
            [(row.entry, row.from_version, row.to_version, row.outcome) for row in last.updates],
            [("haproxy", old_version, new_version, "partial")],
        )
        self.assert_every_proxy_runs(old)
        after = self.proxies()
        self.assertEqual(
            [earlier == later for earlier, later in zip(before, after, strict=True)],
            [False, False, True],
        )
        self.assertEqual(
            [self.status(name) for name in (self.site, second, third)], ["200", "200", "200"]
        )
        self.assertEqual(self.schedule().state, PAUSED)
        # Only the previous generation is left, so Revert cannot offer the failed build.
        self.assertEqual(self.native(f"ls -d {PROFILE}/haproxy-*-link | wc -l").strip(), "1")

        # A site that already fails is reported, and does not stop an update that works.
        self.change_page(third, "http_response_code(500)")
        self.set_schedule()
        last = self.run_now()
        self.assertEqual((last.outcome, last.reason), ("succeeded", ""), self.journal())
        self.assertEqual(
            [(row.entry, row.outcome, row.failing) for row in last.updates],
            [("haproxy", "succeeded", (third,))],
        )
        self.assert_every_proxy_runs(new)
        self.assertEqual(
            [self.status(name) for name in (self.site, second, third)], ["200", "200", "500"]
        )
        self.assertEqual(self.schedule().state, ON)


@tag(SCENARIO_TAG)
class AutomaticObjectCacheUpdate(AutomaticScenario):
    """A WordPress site's PHP, its cache client and its background work change together."""

    layer = "L4"
    # Its PHP 8.5 is older too, so the site waits there with that build's own client.
    older: tuple[str, ...] = ("php84", "php85")
    prefix = "l3wordpress"
    site = WORDPRESS_SITE

    @property
    @override
    def domain(self) -> str:
        return WORDPRESS_DOMAIN

    def wp(self, *arguments: str) -> str:
        base = f"/var/www/{self.site}"
        return self.native(
            f"runuser -u s{self.site} -- {base}/bin/wp --path={base}/current/public "
            + shlex.join(arguments)
        )

    @override
    def runtime_version(self) -> str:
        return self.wp("eval", "echo PHP_MAJOR_VERSION . '.' . PHP_MINOR_VERSION;").strip()

    @override
    def create_site(self) -> None:
        for enabled in (False, True):
            apply_change(
                self,
                SET_SITE_PHP_CLIENT,
                PreparationInputs(identifier=self.site, php_client=enabled),
                timeout=60,
            )
        apply_change(
            self,
            instance.SET_SITE_OBJECT_CACHE,
            PreparationInputs(identifier=self.site, object_cache=True, cache_mib=64),
            timeout=120,
        )
        start_wordpress_cron_for_fence(self)

    def named_services(self) -> str:
        """What a review of Ubuntu's updates says can restart."""
        with self.shell() as shell:
            states = services.service_states(shell)
            cached = services.cached_sites(collect(shell))
        self.assertIsNotNone(states)
        return services.updated_services(states, (self.site,), cached)

    def test_php_and_its_cache_client_move_together_and_scheduled_work_returns(self) -> None:
        timer = f"barectl-site-{self.site}-wpcron.timer"
        self.assertEqual(self.native(f"systemctl is-active {timer}").strip(), "active")
        new = self.original_php84
        client, _version = self.retired("php84_redis")
        pool = f"cat /etc/php-fpm/sites/{self.site}/php84/pools/*.conf"
        self.assertIn(client, self.native(pool))
        self.assertIn(
            f"Object cache (valkey-server@{self.site}.service): {self.site}",
            self.named_services(),
        )
        self.offer(signed.named_version("php84", new), new)
        self.set_schedule()
        self.start_requests()
        try:
            last = self.run_now()
        finally:
            self.stop_requests()
        self.assertEqual(last.outcome, "succeeded", self.journal())
        self.assert_no_failures()
        self.assertEqual(last.sites, (self.site, OTHER_SITE))
        self.assert_serves(new)
        self.assertEqual(self.native(f"systemctl is-active {timer}").strip(), "active")
        self.assertEqual(
            [(row.entry, row.outcome) for row in last.updates],
            [("php84", "succeeded"), ("php85", "succeeded"), ("haproxy", "refused")],
        )
        self.assertIn(self.redis, self.native(pool))
        self.assertNotIn(client, self.native(pool))
        status = self.wp("redis", "status")
        self.assertIn("Status: Connected", status)
        self.assertIn("Client: PhpRedis", status)
