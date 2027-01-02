"""The catalog update body names its realisation step when realisation stops (#495, #501)."""

import os
import pathlib
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from unittest import mock

from django.test import SimpleTestCase

from operations import engine

from .bodies import update


class KeptClientTests(SimpleTestCase):
    """Which phpredis build a PHP build outside the catalog goes back to (ADR 0045)."""

    def kept(self, loads: tuple[str, ...], *, listed: bool = False) -> str:
        known = {os.uname().machine: {"php84": ("/nix/store/php",) if listed else ()}}

        def check(php: str, client: str) -> None:
            if client.rsplit("/", 1)[1] not in loads:
                raise ValueError("undefined symbol")

        with tempfile.TemporaryDirectory() as name:
            root = pathlib.Path(name).resolve()
            for number, build in ((9, "oldest"), (10, "older"), (11, "newest")):
                (root / build).mkdir()
                (root / f"php84_redis-{number}-link").symlink_to(root / build)
            (root / "php84_redis").symlink_to(root / "php84_redis-11-link")
            with (
                mock.patch.object(update, "PROFILE_ROOT", str(root)),
                mock.patch.object(update, "KNOWN_PHP", known),
                mock.patch.object(update, "check_client", check),
            ):
                return update.kept_client("php84", "/nix/store/php").rsplit("/", 1)[-1]

    def test_the_newest_client_that_loads_returns_with_the_php_build(self) -> None:
        self.assertEqual(self.kept(("newest", "older", "oldest")), "newest")
        self.assertEqual(self.kept(("older", "oldest")), "older")
        with self.assertRaises(ValueError):
            self.kept(())

    def test_a_catalog_build_uses_the_catalogs_own_client(self) -> None:
        self.assertEqual(self.kept((), listed=True), "")


class CatalogUpdateBodyTests(SimpleTestCase):
    def test_a_realisation_failure_reports_the_realisation_step(self) -> None:
        document: dict[str, object] = {
            "states": {},
            "entries": [
                {
                    "entry": "nodejs_22",
                    "kind": "node",
                    "from": "/nix/store/old",
                    "to": "/nix/store/new",
                }
            ],
        }
        output = StringIO()
        with (
            mock.patch.object(update, "profile_path", return_value="/nix/store/old"),
            mock.patch.object(update, "realise", side_effect=OSError("cache unreachable")),
            redirect_stdout(output),
        ):
            update.update_catalog(document)

        line = engine.parse_result_line(output.getvalue())
        self.assertIsNotNone(line)
        if line is None:
            self.fail("The update body printed no result line.")
        self.assertEqual((line.result_class, line.reason), ("refused", "runtime_realise"))

    def test_a_cached_sites_client_builds_are_realised_before_anything_changes(self) -> None:
        document: dict[str, object] = {
            "states": {"alpha": "d"},
            "entries": [
                {
                    "entry": "php84",
                    "kind": "php",
                    "from": "/nix/store/old",
                    "to": "/nix/store/new",
                    "sites": ["alpha"],
                }
            ],
        }
        with (
            mock.patch.object(update, "profile_path", return_value="/nix/store/old"),
            mock.patch.object(
                update,
                "php_state",
                return_value={
                    "digest": "d",
                    "native": {"sites": [{"identifier": "alpha", "client": "phpredis"}]},
                },
            ),
            mock.patch.object(
                update,
                "offered_redis",
                side_effect=lambda entry, build="": (
                    f"/nix/store/{entry}-redis{build.replace('/nix/store/', '-')}"
                    "/lib/php/extensions/redis.so"
                ),
            ),
            mock.patch.object(update, "realise", side_effect=OSError("stop here")) as realise,
            redirect_stdout(StringIO()),
        ):
            update.update_catalog(document)

        realise.assert_called_once_with(
            ["/nix/store/new", "/nix/store/php84-redis-new", "/nix/store/php85-redis"]
        )
