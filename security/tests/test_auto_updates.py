import base64
import subprocess
from dataclasses import replace

from django.test import SimpleTestCase

from databases.packages import Simulation, Transition
from discovery.fakes import COLLECTED
from discovery.models import ObservationOutcome, WebStackComponent
from discovery.snapshot import (
    Observation,
    ObservedCache,
)
from maintenance.observation import ObservedMaintenance
from operations.consent import Scope, consent_of
from operations.engine import BodyContext
from operations.inputs import InputShape, PreparationInputs, decode_inputs
from operations.models import Consent
from security.change import (
    BODY_BYTES,
    GRADUAL_UPDATES,
    OTHER_UPDATES,
    SLUG,
    AutoUpdatesEvidence,
    body,
    review,
)
from security.observation import AutoUpdatesState
from security.services import cache_sites, restarted_services, unread_databases
from security.update_schedule import (
    ALLOWED_ORIGINS,
    CHOICES,
    CUSTOM_FREQUENCY,
    CUSTOM_SERVICE,
    CUSTOM_TIMER,
    DEFAULT_ALLOWED_ORIGINS,
    EDITED,
    GROUP,
    TIMER_FILE,
    UPDATES_FILE,
)

BOOT_ID = "0123456789abcdef0123456789abcdef"
DIGEST = "a" * 64
ABSENT = {"updates": "absent", "timer": "absent"}


def _inputs(value: dict[str, object]) -> PreparationInputs:
    return decode_inputs({"version": 1, **value}, CHOICES, InputShape.SERVER_TIMED_SCHEDULE)


ON = _inputs({"state": "on", "selected": ["security"]})
OFF = _inputs({"state": "off"})
TIMED = _inputs(
    {
        "state": "on",
        "frequency": "weekly",
        "weekday": "Sun",
        "at": "04:30",
        "timezone": "Asia/Kathmandu",
        "selected": ["other", "security"],
    }
)
OWN = ObservedMaintenance(GROUP, state="on", selected=("security",), next_us=5, observed=ABSENT)
WEEKLY = replace(
    OWN,
    selected=("other", "security"),
    frequency="weekly",
    weekday="Sun",
    at="04:30",
    timezone="Asia/Kathmandu",
    observed={"updates": DIGEST, "timer": DIGEST},
)


def _state(
    *,
    enabled: bool = True,
    list_update_timer: str = "enabled",
    upgrade_timer: str = "enabled",
    automatic_reboot: bool = False,
    allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS,
    conffile_matches_package: bool | None = True,
    last_upgrade: str = "Packages that were upgraded: openssl",
    newest_log_age: int | None = 3600,
    package_installed: bool = True,
    package_blacklist: tuple[str, ...] = (),
    schedule: ObservedMaintenance | None = None,
    outside: tuple[str, ...] = (),
) -> AutoUpdatesState:
    return AutoUpdatesState(
        enabled,
        list_update_timer,
        upgrade_timer,
        automatic_reboot,
        allowed_origins,
        conffile_matches_package,
        last_upgrade,
        newest_log_age,
        package_installed,
        package_blacklist,
        schedule or (OWN if enabled else replace(OWN, state="off")),
        outside,
    )


def _evidence(
    state: AutoUpdatesState | None = None,
    *,
    simulation: Simulation | None = None,
) -> AutoUpdatesEvidence:
    return AutoUpdatesEvidence(
        state=state or _state(),
        standing="Target stack",
        machine="x86_64",
        deb_arch="amd64",
        boot_id=BOOT_ID,
        uptime_centiseconds=500000,
        apt="apt 3.2.0 (amd64)",
        dpkg="Debian 'dpkg' package management program version 1.23.1 (amd64).",
        systemd="systemd 259 (259-1ubuntu1)",
        held=(),
        installed_version="2.12ubuntu9",
        precondition_digest=DIGEST,
        settings_digest=DIGEST,
        simulation=simulation,
        sites=("alpha", "beta"),
        cache_sites=("beta",),
        services=(
            ("mariadb.service", "active"),
            ("postgresql.service", "inactive"),
            ("valkey-server.service", "active"),
            ("ssh.service", "active"),
        ),
    )


def _simulation() -> Simulation:
    return Simulation(
        (
            Transition(
                "Inst",
                "unattended-upgrades",
                "",
                "2.12ubuntu9",
                "all",
                ("resolute/main",),
            ),
            Transition(
                "Conf",
                "unattended-upgrades",
                "",
                "2.12ubuntu9",
                "all",
                ("resolute/main",),
            ),
        ),
        (),
    )


class AutomaticUpdatesReviewTests(SimpleTestCase):
    def test_a_supported_enabled_setup_needs_no_change(self) -> None:
        draft = review(_evidence(), ON)
        self.assertTrue(draft.eligible, draft.refusals)
        self.assertFalse(draft.effects)
        self.assertIn("already set this way", str(draft.document["note"]))

    def test_turning_updates_on_is_a_shared_server_change_naming_every_site(self) -> None:
        draft = review(_evidence(_state(enabled=False)), ON)
        self.assertTrue(draft.eligible, draft.refusals)
        self.assertEqual([effect.scope for effect in draft.effects], [Scope.SERVER])
        self.assertEqual(draft.effects[0].sites, ("alpha", "beta"))
        self.assertEqual(consent_of(draft.effects), Consent.SHARED)
        self.assertEqual(draft.current_sites, ("alpha", "beta"))
        self.assertEqual(draft.sites_read.count("/etc/caddy/sites"), 1)

    def test_customized_origins_refuse_turning_updates_on_and_leave_them_alone(self) -> None:
        state = _state(allowed_origins=("Ubuntu:resolute", "Example:resolute"))
        on = review(_evidence(state), ON)
        self.assertFalse(on.eligible)
        self.assertTrue(any("allowed update sources" in reason for reason in on.refusals))
        off = review(_evidence(state), OFF)
        self.assertTrue(off.eligible, off.refusals)

    def test_blacklists_automatic_reboot_and_a_disabled_timer_are_customized(self) -> None:
        for state, reason in (
            (_state(package_blacklist=("linux-",)), "kept out"),
            (_state(automatic_reboot=True), "restart itself"),
            (_state(upgrade_timer="disabled"), "timers is disabled"),
            (_state(conffile_matches_package=False), "settings file was edited"),
        ):
            with self.subTest(reason=reason):
                draft = review(_evidence(state), ON)
                self.assertFalse(draft.eligible)
                self.assertTrue(any(reason in item for item in draft.refusals), draft.refusals)

    def test_a_missing_package_is_the_exact_reviewed_transaction(self) -> None:
        state = _state(
            enabled=False,
            package_installed=False,
            allowed_origins=(),
            conffile_matches_package=None,
        )
        draft = review(_evidence(state, simulation=_simulation()), ON)
        self.assertTrue(draft.eligible, draft.refusals)
        self.assertTrue(draft.document["install"])
        self.assertEqual(draft.document["roots"], [["unattended-upgrades", "2.12ubuntu9"]])
        actions = draft.document["actions"]
        self.assertIsInstance(actions, list)
        self.assertEqual(len(actions), 2)  # type: ignore[arg-type]
        native = body(draft.document, BodyContext("unit", BOOT_ID, 500000))
        self.assertIn("barectl_package_guard", native.arguments[3])

    def test_the_body_refuses_a_tampered_selection(self) -> None:
        draft = review(_evidence(_state(enabled=False)), ON)
        document = dict(draft.document)
        document["state"] = "sideways"
        with self.assertRaises(ValueError):
            body(document, BodyContext("unit", BOOT_ID, 500000))

    def test_the_kind_slug_is_the_one_the_security_page_prepares(self) -> None:
        self.assertEqual(SLUG, "set_automatic_security_updates")

    def details(self, state: AutoUpdatesState, inputs: PreparationInputs) -> dict[str, str]:
        draft = review(_evidence(state), inputs)
        self.assertTrue(draft.eligible, draft.refusals)
        rows = draft.document["details"]
        self.assertIsInstance(rows, list)
        return {row["label"]: row["value"] for row in rows}  # type: ignore[attr-defined]

    def test_the_review_names_the_choice_the_services_and_their_sites(self) -> None:
        details = self.details(_state(), TIMED)
        self.assertEqual(
            details["Automatic updates"],
            "Security updates. Once a day, at Ubuntu's own time. → "
            "Security and other updates. Every Sunday at 04:30 (Asia/Kathmandu).",
        )
        self.assertEqual(
            details["Services that can restart"],
            "Database (mariadb.service): alpha, beta\n"
            "Object cache (valkey-server.service): beta\n"
            "SSH (ssh.service): no sites",
        )
        self.assertEqual(details["Affected sites"], "alpha, beta")
        self.assertIn("skips", details["Clock changes"])
        effect = review(_evidence(), TIMED).effects[0]
        self.assertIn("include security fixes that Ubuntu also publishes", effect.text)
        self.assertEqual(effect.sites, ("alpha", "beta"))
        self.assertIn(GRADUAL_UPDATES, details["Other updates"])
        security_only = str(self.details(_state(enabled=False), ON))
        self.assertNotIn(OTHER_UPDATES, security_only)
        self.assertNotIn(GRADUAL_UPDATES, security_only)

    def test_what_could_not_be_read_is_never_shown_as_nothing(self) -> None:
        for evidence, unread in (
            (replace(_evidence(), services=None), "running services"),
            (replace(_evidence(), cache_sites=None), "object caches"),
            (replace(_evidence(), unread_databases=("MariaDB",)), "MariaDB"),
        ):
            with self.subTest(unread):
                refused = review(evidence, TIMED)
                self.assertIn(unread, str(refused.refusals))
                self.assertEqual(refused.document["details"], [])
                off = review(evidence, OFF)
                self.assertTrue(off.eligible, off.refusals)
                self.assertTrue(off.effects)
        no_sites = replace(_evidence(), sites=(), sites_read=False)
        for inputs in (TIMED, OFF):
            self.assertIn("site inventory", str(review(no_sites, inputs).refusals))
        idle = replace(
            _evidence(), cache_sites=None, services=(("valkey-server.service", "inactive"),)
        )
        self.assertIn("object caches", str(review(idle, TIMED).refusals))

    def test_each_difference_from_the_schedule_in_place_is_a_change(self) -> None:
        state = _state(schedule=WEEKLY, allowed_origins=ALLOWED_ORIGINS[("other", "security")])
        self.assertFalse(review(_evidence(state), TIMED).effects)
        for inputs in (
            replace(TIMED, at="04:31"),
            replace(TIMED, timezone="UTC"),
            replace(TIMED, selected=("security",)),
            ON,
            OFF,
        ):
            with self.subTest(inputs=inputs):
                draft = review(_evidence(state), inputs)
                self.assertTrue(draft.eligible, draft.refusals)
                self.assertTrue(draft.effects)
        for schedule in (replace(WEEKLY, state="paused"), replace(WEEKLY, problem="unfinished")):
            unfinished = replace(state, schedule=schedule)
            self.assertTrue(review(_evidence(unfinished), TIMED).effects)
        leftover = replace(state, enabled=False, schedule=replace(WEEKLY, state="off"))
        self.assertTrue(review(_evidence(leftover), OFF).effects)

    def test_origins_that_do_not_match_barectls_own_file_are_customized(self) -> None:
        state = _state(schedule=WEEKLY)
        self.assertIn("update sources", str(review(_evidence(state), TIMED).refusals))

    def test_settings_someone_else_made_are_refused_and_named(self) -> None:
        for reason, turn_off_refused in (
            (EDITED, True),
            (CUSTOM_FREQUENCY, True),
            (CUSTOM_TIMER, False),
            (CUSTOM_SERVICE, False),
        ):
            with self.subTest(reason):
                state = _state(outside=(reason,))
                self.assertIn(reason, review(_evidence(state), TIMED).refusals)
                refused = reason in review(_evidence(state), OFF).refusals
                self.assertEqual(refused, turn_off_refused)

    def test_a_choice_and_a_known_time_zone_are_needed(self) -> None:
        nothing = review(_evidence(), replace(TIMED, selected=()))
        self.assertIn("Choose which updates", str(nothing.refusals))
        zone = review(replace(_evidence(), calendar_known=False), TIMED)
        self.assertIn("does not know the time zone", str(zone.refusals))

    def files(self, inputs: PreparationInputs, **changes: object) -> tuple[str, str]:
        document = {**review(_evidence(_state(enabled=False)), inputs).document, **changes}
        updates, timer = body(document, BodyContext("unit", BOOT_ID, 500000)).arguments[7:]
        return base64.b64decode(updates).decode(), base64.b64decode(timer).decode()

    def test_the_body_gets_the_two_files_or_their_removal(self) -> None:
        updates, timer = self.files(TIMED)
        self.assertIn('-updates";', updates)
        self.assertIn('"always"', updates)
        self.assertIn("OnCalendar=Sun *-*-* 04:30:00 Asia/Kathmandu\n", timer)
        self.assertEqual(self.files(ON), ("", ""))
        cases: tuple[dict[str, object], ...] = (
            {"timezone": "Mars/Base"},
            {"at": "25:00"},
            {"at": ""},
            {"selected": ["caddy"]},
            {"selected": []},
            {"selected": "other"},
            {"state": "off"},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.files(TIMED, **changes)

    def test_the_native_body_names_the_files_discovery_reads(self) -> None:
        self.assertIn(f"updates_file={UPDATES_FILE}\n".encode(), BODY_BYTES)
        self.assertIn(f"timer_file={TIMER_FILE}\n".encode(), BODY_BYTES)


class StepOrderTests(SimpleTestCase):
    def switch_after(self, state: str, failing: int) -> str:
        """Ubuntu's own switch after the body's steps, when one of them fails."""
        body = BODY_BYTES.decode()
        start = body.index('if [ "$state" = on ]; then\n  set_periodic')
        steps = body[start : body.index("settle_runtimes\n", start)]
        script = f"""
step=0
next() {{ step=$((step + 1)); [ "$step" -ne {failing} ]; }}
set_periodic() {{ next && switch=$1; }}
set_timer() {{ next; }}
set_list_timer() {{ next; }}
publish() {{ next; }}
partial() {{ echo "stopped $switch"; exit; }}
refused() {{ echo refused; exit; }}
state={state} switch=before updates_file= updates_content=
{steps}
echo "finished $switch"
"""
        return subprocess.run(  # noqa: S603 - the repository's own text
            ["/bin/sh", "-c", script], capture_output=True, text=True, check=True
        ).stdout.strip()

    def test_turning_off_ends_with_ubuntus_switch_and_turning_on_starts_with_it(self) -> None:
        self.assertEqual(
            [self.switch_after("off", step) for step in range(5)],
            [
                "finished false",
                "stopped before",
                "stopped before",
                "stopped before",
                "finished false",
            ],
        )
        self.assertEqual(
            [self.switch_after("on", step) for step in range(6)],
            ["finished true", "stopped before", *["stopped true"] * 3, "finished true"],
        )


class RestartedServiceTests(SimpleTestCase):
    def test_an_unreadable_cache_or_database_is_not_an_absent_one(self) -> None:
        unread, read = ObservationOutcome.INACCESSIBLE, ObservationOutcome.OBSERVED
        for outcome, expected in ((unread, None), (read, ())):
            caches: Observation[tuple[ObservedCache, ...]] = Observation(outcome, (), "", ())
            self.assertEqual(cache_sites(replace(COLLECTED, cache=caches)), expected)
        row = COLLECTED.components[0]
        for outcome, found in (
            (unread, ("MariaDB",)),
            (ObservationOutcome.ABSENT, ()),
            (read, ()),
        ):
            databases = tuple(
                replace(row, component=component, package=replace(row.package, outcome=state))
                for component, state in (
                    (WebStackComponent.MARIADB, outcome),
                    (WebStackComponent.POSTGRESQL, read),
                )
            )
            self.assertEqual(unread_databases(replace(COLLECTED, components=databases)), found)

    def test_an_installation_says_what_could_not_be_read(self) -> None:
        running = (("mariadb.service", "active"), ("valkey-server.service", "active"))
        self.assertEqual(
            restarted_services(None, ("alpha",), (), {"libc6"}),
            "Could not be read. The database, the object cache and SSH can restart.",
        )
        self.assertEqual(
            restarted_services(running, ("alpha",), None, {"valkey-server"}),
            "Object cache (valkey-server.service): its sites could not be read",
        )
        self.assertEqual(restarted_services(running, ("alpha",), None, {"curl"}), "None.")


class ServerTimedInputTests(SimpleTestCase):
    def test_only_this_shape_accepts_a_schedule_without_a_time(self) -> None:
        own = {"version": 1, "state": "on", "selected": ["security"]}
        decoded = decode_inputs(own, CHOICES, InputShape.SERVER_TIMED_SCHEDULE)
        self.assertEqual((decoded.at, decoded.selected), ("", ("security",)))
        self.assertEqual(decoded.document(), own)
        with self.assertRaises(ValueError):
            decode_inputs(own, CHOICES, InputShape.MAINTENANCE_SCHEDULE)
        for value in (
            {"version": 1, "state": "on"},
            {**own, "selected": []},
            {**own, "selected": ["security", "other"]},
            {**own, "selected": ["caddy"]},
            {**own, "at": ""},
            {**own, "frequency": "daily"},
            {**own, "state": "off"},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                decode_inputs(value, CHOICES, InputShape.SERVER_TIMED_SCHEDULE)
