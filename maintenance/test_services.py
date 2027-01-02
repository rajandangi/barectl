"""Every review names the services and object caches it interrupts in one way (#623)."""

from dataclasses import replace

from django.test import SimpleTestCase

from cache.convention import instance_paths
from discovery.fakes import COLLECTED
from discovery.models import ObservationOutcome, WebStackComponent
from discovery.snapshot import Observation, ObservedCache
from discovery.ssh import CommandResult
from maintenance.services import (
    SERVICE_STATE_COMMAND,
    cache_unit,
    cached_sites,
    service_name,
    service_states,
    stopped_services,
    unread_services,
    updated_services,
)

READ, UNREAD = ObservationOutcome.OBSERVED, ObservationOutcome.INACCESSIBLE
CACHES = (
    ObservedCache("shop", "on"),
    ObservedCache("blog", "off"),
    ObservedCache("news", "partial"),
    ObservedCache("docs", "unsupported"),
)
RUNNING = (("mariadb.service", "active"), ("ssh.service", "active"))


class _Shell:
    def __init__(self, *rows: tuple[str, str]) -> None:
        self.rows = rows

    def run(self, command: str, **_options: object) -> CommandResult:
        if command == "id -u":
            return CommandResult(0, "0\n")
        return CommandResult(0, "".join(f"{unit}\t{state}\n" for unit, state in self.rows))


class ServiceNameTests(SimpleTestCase):
    def test_a_cache_is_any_site_instance_that_is_not_off(self) -> None:
        observed = replace(COLLECTED, cache=Observation(READ, (), "", CACHES))
        self.assertEqual(cached_sites(observed), ("docs", "news", "shop"))
        named = stopped_services(observed, ("shop",)).splitlines()
        self.assertEqual(
            named[-3:], [f"Object cache for {site}" for site in ("docs", "news", "shop")]
        )
        self.assertIsNone(cached_sites(replace(COLLECTED, cache=Observation(UNREAD, (), "", ()))))

    def test_a_cache_is_named_by_its_own_service_and_not_the_masked_shared_one(self) -> None:
        self.assertEqual(cache_unit("shop"), instance_paths("shop").unit)
        self.assertNotIn("valkey-server.service", SERVICE_STATE_COMMAND)
        for packages in (None, {"libc6"}, {"valkey-server"}):
            with self.subTest(packages=packages):
                self.assertIn(
                    "Object cache (valkey-server@shop.service): shop",
                    updated_services(RUNNING, ("blog", "shop"), ("shop",), packages),
                )
        self.assertEqual(updated_services(RUNNING, ("blog",), ("shop",), {"curl"}), "None.")

    def test_every_service_has_a_name(self) -> None:
        for unit, name in (
            ("caddy.service", "Web server"),
            ("haproxy-site@shop.service", "Site proxy for shop"),
            ("php-fpm-site-php84@shop.service", "PHP for shop"),
            ("valkey-server@shop.service", "Object cache for shop"),
            ("mariadb.service", "MariaDB"),
            ("postgresql@18-main.service", "PostgreSQL"),
        ):
            with self.subTest(unit):
                self.assertEqual(service_name(unit), name)


class UnreadServiceTests(SimpleTestCase):
    def test_an_unreadable_cache_or_database_is_not_an_absent_one(self) -> None:
        row = COLLECTED.components[0]
        for database, cache, expected in (
            (UNREAD, READ, ("MariaDB",)),
            (READ, UNREAD, ("object caches",)),
            (ObservationOutcome.ABSENT, ObservationOutcome.ABSENT, ()),
        ):
            components = tuple(
                replace(row, component=component, package=replace(row.package, outcome=outcome))
                for component, outcome in (
                    (WebStackComponent.MARIADB, database),
                    (WebStackComponent.POSTGRESQL, READ),
                )
            )
            observed = replace(
                COLLECTED, components=components, cache=Observation(cache, (), "", ())
            )
            with self.subTest(expected=expected):
                self.assertEqual(unread_services(observed), expected)

    def test_an_installation_says_what_could_not_be_read(self) -> None:
        unknown = updated_services(None, ("alpha",), ("alpha",), {"libc6"})
        self.assertIn("Could not be read. The database, the object caches and SSH can", unknown)
        self.assertIn("valkey-server@alpha.service", unknown)
        self.assertEqual(
            updated_services(RUNNING, ("alpha",), None, {"valkey-server"}),
            "Object cache: its sites could not be read",
        )

    def test_a_missing_service_is_an_unreadable_answer(self) -> None:
        rows = tuple(
            (unit, "inactive")
            for unit in ("mariadb.service", "postgresql.service", "ssh.service", "ssh.socket")
        )
        self.assertEqual(service_states(_Shell(*rows)), rows)  # type: ignore[arg-type]
        for index in range(len(rows)):
            with self.subTest(missing=rows[index][0]):
                shell = _Shell(*rows[:index], *rows[index + 1 :])
                self.assertIsNone(service_states(shell))  # type: ignore[arg-type]
