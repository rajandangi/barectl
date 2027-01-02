"""The per-site object-cache PHP client: rendering and native recognition (#390)."""

import pathlib
import tempfile
from collections.abc import Callable
from types import SimpleNamespace
from typing import ClassVar, cast, override
from unittest import mock

from django.test import SimpleTestCase

from runtimes.catalog import Architecture, load
from runtimes.extensions import entry_for, shared_object
from runtimes.extensions import path as redis_path
from sites import observation
from sites.bodies.common import (
    php_wrapper_variant,
    pool_file,
    retained_php_shape,
    site_client,
    site_fpm_files,
    wrapper,
)
from sites.bodies.php_runtime import PHPState, missing_php_modules, php_settings
from sites.bodies.pool import (
    SitePool,
    pool_extension,
    render_pool_settings,
    supported_pool,
    without_extension,
)
from sites.configuration import SiteSettings, render_pool
from sites.serving import diagnostic_pool

SHOP = SiteSettings("shop", ("shop.example.com",), "php84")
EXTENSION = redis_path(Architecture.AARCH64, "php84")
RETIRED = next(
    shared_object(build)
    for build in load().builds
    if build.retired and build.entry == "php84_redis" and build.architecture == Architecture.AARCH64
)
KNOWN = {"aarch64": {"php84": (EXTENSION, RETIRED), "php85": ()}}
OFFERED = {"aarch64": {"php84": EXTENSION, "php85": redis_path(Architecture.AARCH64, "php85")}}


class Ceiling:
    """The offline body markers normal bodies replace with the app's own render sources."""

    saved_pool: ClassVar[str] = ""
    saved_master: ClassVar[dict[str, dict[str, str]]] = {}

    @classmethod
    def setUpClass(cls) -> None:
        import sites.bodies.common as common
        from runtimes.configuration import render

        cls.saved_pool = common.POOL_TEMPLATE
        cls.saved_master = common.NATIVE_MASTER_FILES
        common.POOL_TEMPLATE = render_pool(SiteSettings("shop", ("shop.example.com",), "php84"))
        common.NATIVE_MASTER_FILES = {
            entry: {"php.ini": render(entry).ini, "php-fpm.conf": render(entry).master}
            for entry in ("php84", "php85")
        }

    @classmethod
    def tearDownClass(cls) -> None:
        import sites.bodies.common as common

        common.POOL_TEMPLATE = cls.saved_pool
        common.NATIVE_MASTER_FILES = cls.saved_master


class ClientRenderingTests(Ceiling, SimpleTestCase):
    def test_the_enabled_pool_and_diagnostic_pool_name_the_locked_shared_object(self) -> None:
        self.assertTrue(EXTENSION.endswith("/lib/php/extensions/redis.so"))
        pool = pool_file(SHOP, EXTENSION)
        self.assertIn(f"php_admin_value[extension] = {EXTENSION}\n", pool)
        diagnostic = diagnostic_pool(SHOP, EXTENSION)
        self.assertIn(f"php_admin_value[extension] = {EXTENSION}\n", diagnostic)
        self.assertNotIn("php_admin_value[extension]", pool_file(SHOP))
        self.assertNotIn("php_admin_value[extension]", diagnostic_pool(SHOP))
        files = site_fpm_files(SHOP, EXTENSION)
        self.assertIn(EXTENSION, files["/etc/php-fpm/sites/shop/php84/pools/shop.conf"])
        self.assertIn(EXTENSION, files["/etc/php-fpm/sites/shop/php84/pools/diagnostic.conf"])

    def test_the_cli_wrapper_names_the_extension_on_the_command_line(self) -> None:
        php = wrapper(SHOP, "php", EXTENSION)
        self.assertIn(f"-dextension={EXTENSION}", php)
        self.assertTrue(php.startswith("#!/bin/sh\nexec "))
        self.assertIn(
            f'"/nix/var/nix/profiles/barectl/php84/bin/php" -dextension={EXTENSION} "$@"', php
        )
        composer = wrapper(SHOP, "composer", EXTENSION)
        self.assertIn(
            f'"/nix/var/nix/profiles/barectl/php84/bin/php" -dextension={EXTENSION} '
            '"/nix/var/nix/profiles/barectl/composer/share/php/composer/bin/composer" "$@"',
            composer,
        )
        self.assertNotIn("-dextension=", wrapper(SHOP, "php"))

    def test_a_pool_with_the_client_is_supported_only_with_that_exact_store_path(self) -> None:
        plain = render_pool(SHOP)
        enabled = pool_file(SHOP, EXTENSION)
        self.assertTrue(supported_pool("shop", "php84", plain))
        self.assertTrue(supported_pool("shop", "php84", enabled, EXTENSION))
        self.assertFalse(supported_pool("shop", "php84", enabled))
        self.assertFalse(
            supported_pool("shop", "php84", pool_file(SHOP, "not-a-store-path"), "not-a-store-path")
        )
        self.assertFalse(
            supported_pool("shop", "php84", enabled.replace("redis.so", "evil.so"), EXTENSION)
        )
        self.assertTrue(
            supported_pool("shop", "php84", render_pool_settings(enabled, _pool()), EXTENSION)
        )

    def test_only_the_client_line_is_added_or_removed(self) -> None:
        enabled = pool_file(SHOP, EXTENSION)
        self.assertEqual(pool_extension(enabled, "shop"), EXTENSION)
        self.assertEqual(pool_extension(without_extension(enabled), "shop"), "")
        self.assertEqual(without_extension(enabled), render_pool(SHOP))


def _pool() -> SitePool:
    return SitePool()


class RetiredClientTests(Ceiling, SimpleTestCase):
    """A site keeps the phpredis build an earlier release enabled until an update moves it."""

    @override
    def setUp(self) -> None:
        for patch in (
            mock.patch("sites.bodies.common.KNOWN_REDIS", KNOWN),
            mock.patch("sites.bodies.common.OFFERED_REDIS", OFFERED, create=True),
            mock.patch("os.uname", return_value=SimpleNamespace(machine="aarch64")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def site_settings(self) -> SimpleNamespace:
        return SimpleNamespace(
            identifier="shop",
            names=["shop.example.com"],
            runtime="php84",
            directory="/var/www/shop",
            account="sshop",
            proxy="pshop",
            socket="/run/php-fpm/sites/shop/php84/app.sock",
        )

    def pool(self, text: str) -> None:
        path = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / "shop.conf"
        path.write_text(text)
        patch = mock.patch("sites.bodies.common.site_pool_path", return_value=str(path))
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_native_source_pairs_each_php_build_with_its_own_releases_client(
        self,
    ) -> None:
        namespace: dict[str, object] = {}
        exec(  # noqa: S102 - the assembled native source
            compile(observation.COMMON_SOURCE, "common.py", "exec"), namespace
        )
        known = cast(Callable[[str], tuple[str, ...]], namespace["known_redis"])
        offered = cast(Callable[[str, str], str], namespace["offered_redis"])
        for machine, architecture in (
            ("x86_64", Architecture.X86_64),
            ("aarch64", Architecture.AARCH64),
        ):
            for runtime in ("php84", "php85"):
                builds = [
                    build
                    for build in load().builds
                    if build.entry == entry_for(runtime) and build.architecture == architecture
                ]
                self.assertTrue(any(build.retired for build in builds))
                with (
                    self.subTest(machine=machine, runtime=runtime),
                    mock.patch("os.uname", return_value=SimpleNamespace(machine=machine)),
                ):
                    self.assertEqual(
                        sorted(known(runtime)), sorted(shared_object(build) for build in builds)
                    )
                    self.assertEqual(offered(runtime, ""), redis_path(architecture, runtime))
                    for php in load().builds:
                        if (php.entry, php.architecture) == (runtime, architecture):
                            client = next(item for item in builds if item.nixpkgs == php.nixpkgs)
                            self.assertEqual(offered(runtime, php.path), shared_object(client))

    def test_a_retired_build_is_the_sites_client(self) -> None:
        self.pool(pool_file(SHOP, RETIRED))
        self.assertEqual(site_client(self.site_settings()), "phpredis")

    def test_a_build_outside_the_catalog_is_not_a_client(self) -> None:
        self.pool(pool_file(SHOP, EXTENSION.replace("a", "b")))
        self.assertEqual(site_client(self.site_settings()), "")

    def test_a_php_switch_writes_the_offered_build_of_its_target(self) -> None:
        self.pool(pool_file(SHOP, RETIRED))
        row = {
            "identifier": "shop",
            "names": ["shop.example.com"],
            "https": True,
            "readiness": "/",
        }
        state = cast(PHPState, {"native": {"sites": [row]}, "proxy": {"selection": "php84"}})
        self.assertEqual(php_settings("shop", state, "php85").client, OFFERED["aarch64"]["php85"])
        # Reversing an interrupted switch keeps the files the source runtime still has.
        self.assertEqual(php_settings("shop", state, "php84").client, RETIRED)

    def test_a_drained_runtime_with_a_client_is_recognized_for_removal(self) -> None:
        for client in (EXTENSION, RETIRED):
            files = {
                path: (0, 0o644, "file", text.encode())
                for path, text in site_fpm_files(SHOP, client).items()
            }
            base = "/etc/php-fpm/sites/shop/php84"
            directories = dict.fromkeys((base, base + "/pools"), (0, 493, "dir", b""))
            diagnostic = base + "/pools/diagnostic.conf"
            for observed, active, shape in (
                ({**directories, **files}, True, "complete"),
                ({**directories, diagnostic: files[diagnostic]}, False, "partial"),
                (
                    {**directories, **files, diagnostic: (0, 0o644, "file", b"[diagnostic]\n")},
                    False,
                    "unsupported",
                ),
            ):
                with (
                    self.subTest(client=client, shape=shape),
                    mock.patch("sites.bodies.common.php_runtime_entries", return_value=observed),
                ):
                    self.assertEqual(retained_php_shape(self.site_settings(), active=active), shape)

    def test_a_target_runtime_supplies_the_client_only_when_the_catalog_does(self) -> None:
        state = cast(
            PHPState,
            {
                "services": {"php84": {"extensions": ["json", "redis"]}, "php85": None},
                "modules": {"php84": ["json"], "php85": ["json"]},
                "builtins": {"php84": ["json"], "php85": ["json"]},
            },
        )
        self.assertEqual(missing_php_modules(state, "php85", redis=True), [])
        self.assertEqual(missing_php_modules(state, "php85", redis=False), ["redis"])


class WrapperRecognitionTests(SimpleTestCase):
    def site_settings(self) -> SimpleNamespace:
        return SimpleNamespace(
            identifier="shop",
            names=["shop.example.com"],
            runtime="php84",
            directory="/var/www/shop",
            account="sshop",
            proxy="pshop",
        )

    def test_all_three_commands_agreeing_on_the_client_are_recognized(self) -> None:
        settings = self.site_settings()
        contents = {name: wrapper(settings, name, EXTENSION) for name in ("php", "composer", "wp")}
        with (
            mock.patch.object(
                pathlib.Path,
                "read_text",
                autospec=True,
                side_effect=lambda path: contents[path.name],
            ),
            mock.patch("sites.bodies.common.safe", return_value=True),
            mock.patch("sites.bodies.common.metadata_matches", return_value=True),
            mock.patch("sites.bodies.common.known_redis", return_value=(EXTENSION,)),
        ):
            self.assertEqual(php_wrapper_variant(settings), ("php84", EXTENSION))

    def test_all_three_commands_on_a_retired_client_are_recognized(self) -> None:
        settings = self.site_settings()
        contents = {name: wrapper(settings, name, RETIRED) for name in ("php", "composer", "wp")}
        with (
            mock.patch.object(
                pathlib.Path,
                "read_text",
                autospec=True,
                side_effect=lambda path: contents[path.name],
            ),
            mock.patch("sites.bodies.common.safe", return_value=True),
            mock.patch("sites.bodies.common.metadata_matches", return_value=True),
            mock.patch("sites.bodies.common.KNOWN_REDIS", KNOWN),
            mock.patch("os.uname", return_value=SimpleNamespace(machine="aarch64")),
        ):
            self.assertEqual(php_wrapper_variant(settings), ("php84", RETIRED))

    def test_one_command_without_the_client_is_not_recognized(self) -> None:
        settings = self.site_settings()
        contents = {name: wrapper(settings, name, EXTENSION) for name in ("php", "composer", "wp")}
        contents["wp"] = wrapper(settings, "wp")
        with (
            mock.patch.object(
                pathlib.Path,
                "read_text",
                autospec=True,
                side_effect=lambda path: contents[path.name],
            ),
            mock.patch("sites.bodies.common.safe", return_value=True),
            mock.patch("sites.bodies.common.metadata_matches", return_value=True),
            mock.patch("sites.bodies.common.known_redis", return_value=(EXTENSION,)),
        ):
            self.assertIsNone(php_wrapper_variant(settings))
