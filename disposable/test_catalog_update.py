"""A catalog update keeps every request served and an unused runtime can be removed (#386).

A test catalog generation gives ``php84`` a second, locally valid build so the update moves
a live site away and back through ADR 0038's admission drain. The site's requests are driven
through Caddy throughout. A second case updates to a broken build and proves the run is
reported incomplete while the site still serves; the previous generation stays installed.
"""

import importlib
import json
import shlex
import shutil
import tempfile
import time
from pathlib import Path
from typing import cast, override

from django.test import tag

from backups import change as backup_change
from bootstrap import foundation
from bootstrap.standing import HostJudgment, Standing
from discovery.models import SiteState
from discovery.observations import collect
from discovery.snapshot import CollectedSnapshot, ObservedSite
from operations.inputs import PreparationInputs
from runtimes import catalog as runtime_catalog
from runtimes import defaults as runtime_defaults
from runtimes import remove as runtime_remove
from runtimes import revert as runtime_revert
from runtimes import update as runtime_update
from runtimes.extensions import build as redis_build
from runtimes.presentation import shown_runtimes, shown_updates
from runtimes.recognition import signed_paths
from runtimes.signed import TOOL_LINES, named_version
from runtimes.updates import updates
from sites import change as site_change
from sites import client_change, php_change
from sites import observation as site_observation
from sites.change import CREATE_SITE

from .change_testing import apply_change
from .scenario_testing import SCENARIO_TAG, ScenarioTestCase

PROFILE = "/nix/var/nix/profiles/barectl"
NIX = "/nix/var/nix/profiles/default/bin"
REQUESTS = "/run/s386cat-requests"
# Each bakes the catalog lock into its native source at import, after the ones before it.
CATALOG_READERS = (
    site_observation,
    client_change,
    php_change,
    runtime_update,
    runtime_remove,
    runtime_revert,
)


class CatalogScenario(ScenarioTestCase):
    """Shared catalog fixture, profile restoration and request driver."""

    layer = "L1"
    exclusive = True
    prefix = "s386cat"
    site = "s386cat"

    @property
    def domain(self) -> str:
        return f"{self.site}.example.com"

    @override
    def setUp(self) -> None:
        super().setUp()
        self.original_lock = runtime_catalog.LOCK_PATH
        self.original_php84 = self.native(f"readlink -f {PROFILE}/php84").strip()
        # Each added build is a rebuild: this version at another path.
        self.original_version = named_version("php84", self.original_php84)
        self.original_php85 = self.native(f"readlink -f {PROFILE}/php85").strip()
        self.added_builds: list[str] = []
        self.fixture_directory = ""
        self.requests = "0"
        self.failures = 0

    @override
    def tearDown(self) -> None:
        try:
            self.native(
                f"{NIX}/nix-env --profile {PROFILE}/php84 --set "
                + shlex.quote(self.original_php84)
                + " >/dev/null 2>&1 || true; "
                + f"{NIX}/nix-env --profile {PROFILE}/php85 --set "
                + shlex.quote(self.original_php85)
                + " >/dev/null 2>&1 || true; "
                + "systemctl reset-failed php-fpm@php84.service php-fpm@php85.service || true"
            )
            for path in self.added_builds:
                self.native(f"{NIX}/nix-store --delete {shlex.quote(path)} 2>/dev/null || true")
            if self.fixture_directory:
                shutil.rmtree(self.fixture_directory, ignore_errors=True)
            if self.original_lock != runtime_catalog.LOCK_PATH:
                runtime_catalog.LOCK_PATH = self.original_lock
                runtime_catalog.load.cache_clear()
                for module in CATALOG_READERS:
                    importlib.reload(module)
        finally:
            super().tearDown()

    def create_site(self) -> None:
        apply_change(
            self,
            CREATE_SITE,
            PreparationInputs("php84", self.site, (self.domain,)),
        )

    def runtime_version(self) -> str:
        body = self.native(
            "curl --fail --silent --header "
            + shlex.quote(f"Host: {self.domain}")
            + " http://127.0.0.1/"
        )
        return str(json.loads(body)["runtime"])

    def shell_for_runtime(self, entry: str) -> runtime_remove.RemovalEvidence:
        with self.shell() as shell:
            return runtime_remove.inspect(shell, PreparationInputs(entry))

    def add_build(self, source: str, *, complete: bool = True, base: str = "") -> str:
        names = ("php", "php-fpm", ".php-fpm-wrapped") if complete else ("php",)
        base = base or source.split("/")[-1].split("-", 1)[1]
        parent = self.native("mktemp -d /run/s386cat-build.XXXXXX").strip()
        content = parent + "/" + base
        try:
            command = f"mkdir -p {shlex.quote(content + '/bin')}; " + "".join(
                f"ln -s {shlex.quote(source + '/bin/' + name)} "
                + shlex.quote(content + "/bin/" + name)
                + "; "
                for name in names
            )
            self.native(command)
            path = (
                self.native(f"{NIX}/nix-store --add {shlex.quote(content)}")
                .strip()
                .splitlines()[-1]
            )
        finally:
            self.native(f"rm -rf {shlex.quote(parent)}")
        self.added_builds.append(path)
        self.assertIn("/nix/store/", path)
        self.assertTrue(path.endswith("-" + base))
        return path

    def add_mismatched_build(self, source: str) -> str:
        """A build whose configuration passes but whose module list differs from its service."""
        base = source.split("/")[-1].split("-", 1)[1]
        wrapper = "/run/s386cat-build"
        parent = self.native(f"mktemp -d {wrapper}.XXXXXX").strip()
        content = parent + "/" + base
        script = (
            "#!/bin/sh\n"
            'if [ "$1" = "-m" ]; then\n'
            "  printf '[PHP Modules]\\njson\\n\\n[Zend Modules]\\nZend OPcache\\n'\n"
            "  exit 0\n"
            "fi\n"
            "exec " + shlex.quote(source + "/bin/php-fpm") + ' "$@"\n'
        )
        try:
            self.native(
                f"mkdir -p {shlex.quote(content + '/bin')}; "
                f"ln -s {shlex.quote(source + '/bin/php')} "
                f"{shlex.quote(content + '/bin/php')}; "
                f"ln -s {shlex.quote(source + '/bin/.php-fpm-wrapped')} "
                f"{shlex.quote(content + '/bin/.php-fpm-wrapped')}; "
                f"printf %s {shlex.quote(script)} > {shlex.quote(content + '/bin/php-fpm')}; "
                f"chmod 755 {shlex.quote(content + '/bin/php-fpm')}"
            )
            path = (
                self.native(f"{NIX}/nix-store --add {shlex.quote(content)}")
                .strip()
                .splitlines()[-1]
            )
        finally:
            self.native(f"rm -rf {shlex.quote(parent)}")
        self.added_builds.append(path)
        self.assertIn("/nix/store/", path)
        self.assertTrue(path.endswith("-" + base))
        return path

    def fixture(self, path: str, version: str) -> dict[str, object]:
        document: dict[str, object] = json.loads(self.original_lock.read_text())
        return self.next_generation(document, "1" * 40, {"php84": (path, version)})

    def next_generation(
        self, document: dict[str, object], nixpkgs: str, offered: dict[str, tuple[str, str]]
    ) -> dict[str, object]:
        """``document`` with each entry's offered build retired for the given path and version."""
        architecture = runtime_catalog.architecture_of(self.native("uname -m").strip())
        if architecture is None:
            self.fail("No supported architecture.")
        entries = cast(dict[str, dict[str, object]], document["entries"])
        retired = cast(list[dict[str, object]], document["retired"])
        for name, (path, version) in offered.items():
            builds = cast(dict[str, dict[str, object]], entries[name]["builds"])
            build = builds[str(architecture)]
            retired.append(
                {
                    **build,
                    "entry": name,
                    "kind": entries[name]["kind"],
                    "architecture": str(architecture),
                    "nixpkgs": document["nixpkgs"],
                }
            )
            builds[str(architecture)] = {**build, "path": path, "version": version}
        document["nixpkgs"] = nixpkgs
        return document

    def use_catalog(self, document: dict[str, object]) -> None:
        self.fixture_directory = self.fixture_directory or tempfile.mkdtemp()
        fixture = Path(self.fixture_directory) / "catalog_lock.json"
        fixture.write_text(json.dumps(document))
        runtime_catalog.LOCK_PATH = fixture
        runtime_catalog.load.cache_clear()
        for module in CATALOG_READERS:
            importlib.reload(module)

    def start_requests(self) -> None:
        self.native(
            f"install -d -m 755 {REQUESTS}; rm -f {REQUESTS}/*; "
            "systemd-run --collect --unit=s386cat-client-requests -- /bin/sh -c "
            + shlex.quote(
                "count=0; failures=0; "
                f"while [ ! -e {REQUESTS}/stop ]; do "
                "code=$(curl --silent --output /dev/null --write-out '%{http_code}' "
                f"--header 'Host: {self.domain}' http://127.0.0.1/ || echo 000); "
                'count=$((count + 1)); [ "$code" = 200 ] || failures=$((failures + 1)); '
                'done; printf \'%s %s\\n\' "$count" "$failures" >'
                f"{REQUESTS}/result"
            )
        )
        time.sleep(1)

    def stop_requests(self) -> None:
        self.native(f"touch {REQUESTS}/stop")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            result = self.native(f"cat {REQUESTS}/result 2>/dev/null || true").strip()
            if result:
                self.requests, failures = result.split()
                self.failures = int(failures)
                return
            time.sleep(0.2)
        self.fail("The request loop did not report.")

    def assert_no_failures(self) -> None:
        self.assertEqual(self.failures, 0, f"{self.failures} of {self.requests} requests failed")
        self.assertGreater(int(self.requests), 0)


@tag(SCENARIO_TAG)
class CatalogRuntimeUpdate(CatalogScenario):
    prefix = "s386cat"
    site = "s386cat"

    def test_update_moves_a_live_site_without_refused_requests_and_removes_an_unused_runtime(
        self,
    ) -> None:
        self.create_site()
        fake = self.add_build(self.original_php84)
        self.use_catalog(self.fixture(fake, self.original_version))
        before = self.native(
            f"systemctl show caddy.service haproxy-site@{self.site}.service "
            "-p MainPID -p InvocationID"
        )
        self.start_requests()
        try:
            review = apply_change(
                self, runtime_update.UPDATE_CATALOG, PreparationInputs(), timeout=120
            )
        finally:
            self.stop_requests()
        self.assert_no_failures()
        self.assertEqual(self.runtime_version(), "8.4")
        self.assertEqual(self.native(f"readlink -f {PROFILE}/php84").strip(), fake)
        self.assertEqual(review.document["entries"][0]["entry"], "php84")
        self.assertGreaterEqual(
            len(
                self.native(
                    f"{NIX}/nix-env --profile {PROFILE}/php84 --list-generations"
                ).splitlines()
            ),
            2,
        )
        self.native(f"{NIX}/nix-store --check-validity {shlex.quote(self.original_php84)}")
        self.assertEqual(self.native("systemctl is-active php-fpm@php84.service").strip(), "active")
        # The PHP update never restarts Caddy or the site's private proxy.
        self.assertEqual(
            self.native(
                f"systemctl show caddy.service haproxy-site@{self.site}.service "
                "-p MainPID -p InvocationID"
            ),
            before,
        )
        used = runtime_remove.review(self.shell_for_runtime("php84"), PreparationInputs("php84"))
        self.assertFalse(used.eligible)
        self.assertIn(self.site, " ".join(used.refusals))
        removed = apply_change(
            self, runtime_remove.REMOVE_RUNTIME, PreparationInputs("php85"), timeout=120
        )
        self.assertEqual(removed.document["entry"], "php85")
        self.native(f"test ! -e {PROFILE}/php85; test ! -e /etc/php-fpm/php85")


@tag(SCENARIO_TAG)
class CatalogCacheClientUpdate(CatalogScenario):
    """A site whose object-cache client is a retired phpredis build (docs/runtimes.md)."""

    prefix = "s386catc"
    site = "s386catc"

    def observed_site(self) -> ObservedSite:
        with self.shell() as shell:
            rows = collect(shell).sites.value
        return next(row for row in rows if row.identifier == self.site)

    def add_client(self, source: str, marker: str) -> str:
        """A second valid copy of a phpredis build, at its own store path."""
        base = source.split("/")[-1].split("-", 1)[1]
        parent = self.native("mktemp -d /run/s386cat-build.XXXXXX").strip()
        content = f"{parent}/{base}"
        try:
            self.native(
                f"mkdir -p {content}/lib/php/extensions; "
                f"cp -L {source}/lib/php/extensions/redis.so {content}/lib/php/extensions/; "
                f"printf %s {shlex.quote(marker)} > {content}/marker"
            )
            path = self.native(f"{NIX}/nix-store --add {content}").strip().splitlines()[-1]
        finally:
            self.native(f"rm -rf {shlex.quote(parent)}")
        self.added_builds.append(path)
        return path

    def assert_client(self, path: str, runtime: str = "php84") -> None:
        """Both pools, all three commands and the running workers name only this build."""
        named = self.native(
            "grep -rhoE '/nix/store/[^/ ]*-php-redis-[^/ ]*' "
            f"/etc/php-fpm/sites/{self.site} /var/www/{self.site}/bin || true"
        ).split()
        self.assertEqual(named, [path] * 5 if path else [])
        mapped = self.native(
            f"group=$(systemctl show --value -p ControlGroup php-fpm-site-{runtime}@{self.site}); "
            "for pid in $(cat /sys/fs/cgroup$group/cgroup.procs); do "
            "grep -oE '/nix/store/[^/ ]*-php-redis-[^/ ]*' /proc/$pid/maps; done | sort -u"
        ).split()
        self.assertEqual(mapped, [path] if path else [])
        observed = self.observed_site()
        self.assertEqual(observed.state, SiteState.MANAGED, observed.file)
        self.assertEqual(observed.client, "phpredis" if path else "")

    def set_client(self, *, enabled: bool) -> None:
        apply_change(
            self,
            client_change.SET_SITE_PHP_CLIENT,
            PreparationInputs(identifier=self.site, php_client=enabled),
            timeout=120,
        )

    def test_an_update_moves_a_site_from_a_retired_client_to_the_offered_one(self) -> None:
        self.create_site()
        self.set_client(enabled=True)
        architecture = runtime_catalog.architecture_of(self.native("uname -m").strip())
        if architecture is None:
            self.fail("No supported architecture.")
        build = redis_build(architecture, "php84")
        if build is None:
            self.fail("No offered phpredis build.")
        retired = build.path
        self.assert_client(retired)

        fake = self.add_build(self.original_php84)
        offered = self.add_client(retired, "offered")
        document = self.next_generation(
            json.loads(self.original_lock.read_text()),
            "1" * 40,
            {"php84": (fake, self.original_version), "php84_redis": (offered, "6.4.0")},
        )
        self.use_catalog(document)
        self.assert_client(retired)

        self.start_requests()
        try:
            apply_change(self, runtime_update.UPDATE_CATALOG, PreparationInputs(), timeout=120)
        finally:
            self.stop_requests()
        self.assert_no_failures()
        self.assertEqual(self.native(f"readlink -f {PROFILE}/php84").strip(), fake)
        # Nix collects the build no site names any more and keeps the one running workers map.
        self.assert_client(offered)
        self.native(f"{NIX}/nix-store --check-validity {offered}")
        self.native(f"! {NIX}/nix-store --check-validity {retired} 2>/dev/null")

        newest = self.add_client(offered, "newest")
        document = self.next_generation(document, "2" * 40, {"php84_redis": (newest, "6.4.0")})
        self.use_catalog(document)
        self.assert_client(offered)
        apply_change(
            self, php_change.SET_SITE_PHP, PreparationInputs("php85", self.site), timeout=120
        )
        other = redis_build(architecture, "php85")
        if other is None:
            self.fail("No offered phpredis build.")
        self.assert_client(other.path, "php85")

        newest = self.add_client(other.path, "newest")
        self.use_catalog(
            self.next_generation(document, "3" * 40, {"php85_redis": (newest, "6.4.0")})
        )
        self.assert_client(other.path, "php85")
        self.set_client(enabled=False)
        self.assert_client("", "php85")


@tag(SCENARIO_TAG)
class CatalogRuntimeUpdateFailure(CatalogScenario):
    prefix = "s386catf"
    site = "s386catf"

    def test_a_broken_new_build_is_reported_incomplete_and_the_previous_generation_stays(
        self,
    ) -> None:
        self.create_site()
        broken = self.add_mismatched_build(self.original_php84)
        self.use_catalog(self.fixture(broken, self.original_version))
        apply_change(
            self,
            runtime_update.UPDATE_CATALOG,
            PreparationInputs(),
            timeout=120,
            expected="partial",
        )
        self.assertEqual(self.native(f"readlink -f {PROFILE}/php84").strip(), broken)
        self.assertEqual(self.runtime_version(), "8.5")
        generations = self.native(f"{NIX}/nix-env --profile {PROFILE}/php84 --list-generations")
        self.assertGreaterEqual(len(generations.splitlines()), 2)
        self.native(f"{NIX}/nix-store --check-validity {shlex.quote(self.original_php84)}")


@tag(SCENARIO_TAG)
class SignedToolRecognition(CatalogScenario):
    """Every tool is this release's own signed build, which the fixture lock does not list."""

    prefix = "s643"
    site = "s643t"

    @override
    def setUp(self) -> None:
        super().setUp()
        machine = self.native("uname -m").strip()
        architecture = runtime_catalog.architecture_of(machine)
        if architecture is None:
            self.fail("No supported architecture.")
        self.architecture = architecture
        self.tools = {
            build.entry: (build.path, build.version)
            for build in runtime_catalog.load().offered(architecture)
            if build.entry in TOOL_LINES
        }
        restic = self.tools["restic"][0]
        self.native(
            f"{NIX}/nix-store --realise {shlex.quote(restic)} >/dev/null && "
            f"{NIX}/nix-env --profile {PROFILE}/restic --set {shlex.quote(restic)}"
        )
        # These also bake in the lock, and only this scenario stages them with a fixture one.
        # A cleanup runs after the original lock is back.
        self.addCleanup(self.reload_kinds)
        self.use_catalog(self.without_tools())
        self.reload_kinds()

    def reload_kinds(self) -> None:
        for module in (foundation, site_change, backup_change):
            importlib.reload(module)

    def without_tools(self) -> dict[str, object]:
        """A lock that offers each tool's retired build and does not list the installed one."""
        document: dict[str, object] = json.loads(self.original_lock.read_text())
        entries = cast(dict[str, dict[str, dict[str, dict[str, object]]]], document["entries"])
        retired = cast(list[dict[str, object]], document["retired"])
        for entry in self.tools:
            older = next(
                row
                for row in retired
                if (row["entry"], row["architecture"]) == (entry, self.architecture)
            )
            retired.remove(older)
            entries[entry]["builds"][self.architecture].update(
                path=older["path"], version=older["version"]
            )
        return document

    def discover(self) -> CollectedSnapshot:
        with self.shell() as shell:
            return collect(shell)

    def standing(self) -> HostJudgment:
        judgment = self.discover().standing
        if judgment is None:
            self.fail("The host was not judged.")
        return judgment

    def assert_recognized(self) -> None:
        observed = self.discover()
        if observed.standing is None:
            self.fail("The host was not judged.")
        self.assertEqual(observed.standing.standing, Standing.TARGET_STACK, observed.standing)
        self.assertEqual(
            set(observed.standing.signed),
            {self.tools[entry][0] for entry in foundation.PROFILES},
        )
        site = next(row for row in observed.sites.value if row.identifier == self.site)
        self.assertEqual(site.state, SiteState.MANAGED, site)
        backup = next(row for row in observed.backups.value if row.identifier == self.site)
        self.assertEqual(
            (backup.profile, backup.restic_version, backup.problems), (*self.tools["restic"], ())
        )
        self.assertEqual(shown_updates(observed, shown_runtimes(observed)), ())
        with self.shell() as shell:
            profiles = runtime_update.read_profiles(shell)
        if profiles is None:
            self.fail("The profiles could not be read.")
        self.assertEqual(profiles.signed, {path for path, _version in self.tools.values()})
        self.assertEqual(updates(self.architecture, profiles.paths, {}, profiles.signed), ())

    def assert_unsigned_tool_is_unknown(self) -> None:
        """A build added by hand under a supported name is valid to Nix and carries no signature."""
        caddy = self.tools["caddy"][0]
        path = self.native(
            "parent=$(mktemp -d /run/s643.XXXXXX); mkdir -p $parent/caddy-2.99.0/bin; "
            f"ln -s {caddy}/bin/caddy $parent/caddy-2.99.0/bin/caddy; "
            f"{NIX}/nix-store --add $parent/caddy-2.99.0; rm -rf $parent"
        ).strip()
        self.added_builds.append(path)
        select = f"{NIX}/nix-env --profile {PROFILE}/caddy --set "
        self.native(select + path)
        try:
            judgment = self.standing()
        finally:
            self.native(
                f"{select}{caddy}; {NIX}/nix-env --profile {PROFILE}/caddy --delete-generations old"
            )
        self.assertEqual(judgment.standing, Standing.INCOMPLETE_FOUNDATION, judgment)
        self.assertNotIn(path, judgment.signed)
        with self.shell() as shell:
            self.assertEqual(signed_paths(shell, [path]), frozenset())

    def test_unlisted_signed_tools_keep_the_server_manageable(self) -> None:
        for path, _version in self.tools.values():
            self.assertIsNone(runtime_catalog.load().identify(self.architecture, path))
        apply_change(
            self,
            site_change.CREATE_SITE,
            PreparationInputs("php84", self.site, (self.domain,)),
            timeout=60,
        )
        self.assert_recognized()
        self.assert_unsigned_tool_is_unknown()

        apply_change(
            self, php_change.SET_SITE_PHP, PreparationInputs("php85", self.site), timeout=60
        )
        self.assertEqual(self.runtime_version(), "8.5")
        apply_change(self, runtime_defaults.SET_DEFAULT_PHP, PreparationInputs("php85"), timeout=60)
        backup = PreparationInputs("", self.site)
        apply_change(self, backup_change.ENABLE, backup, timeout=150, secret=b"s643-native-secret")
        apply_change(self, backup_change.BACK_UP_FULL, backup, timeout=150)

        # Set up server finishes a partly removed foundation and keeps the installed tools.
        self.native(
            "rm /etc/systemd/journald.conf.d/50-barectl.conf; "
            "systemctl restart systemd-journald.service"
        )
        self.assertEqual(self.standing().standing, Standing.INCOMPLETE_FOUNDATION)
        apply_change(self, foundation.HOST_FOUNDATION, PreparationInputs(), timeout=120)
        self.assert_recognized()
