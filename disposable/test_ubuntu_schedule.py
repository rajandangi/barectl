"""Ubuntu installs the chosen updates at the chosen time (#642, ADR 0046).

docs/security-native-design.md#automatic-ubuntu-updates. Waiting updates in each of Ubuntu's
suites come from a local archive. Each class has its own server: the timer, what a run reports,
the settings themselves, and settings or units that someone else changed.
"""

import shlex
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast, override

from django.test import tag

from discovery.observations import collect
from discovery.snapshot import CollectedSnapshot
from jobs.schedules import schedule_work
from maintenance.observation import (
    OFF,
    ON,
    OUTSIDE,
    PAUSED,
    ObservedMaintenance,
    RunResult,
)
from operations.inputs import InputShape, PreparationInputs, decode_inputs
from security import observation as security_observation
from security.automatic_presentation import observe
from security.change import SET_AUTOMATIC_SECURITY_UPDATES as KIND
from security.presentation import turned_on
from security.update_schedule import (
    CUSTOM_FREQUENCY,
    CUSTOM_LISTS,
    CUSTOM_SERVICE,
    CUSTOM_TIMER,
    LISTS_OFF,
    LISTS_STOPPED,
    NOT_INSTALLED,
    TIMER_FILE,
    UNFINISHED,
    UPDATES_FILE,
)
from servers.models import Server

from .change_testing import apply_change, apply_run, submit_draft, wait_result
from .scenario_testing import IMAGE_APT_SETTING, SCENARIO_TAG, ScenarioTestCase

SECURITY = "barectl-s642-security"
OTHER = "barectl-s642-other"
TIMER = "apt-daily-upgrade.timer"
SERVICE = "apt-daily-upgrade.service"
STAMP = f"/var/lib/systemd/timers/stamp-{TIMER}"
REPOSITORY = "/var/lib/s642"
LIMIT = "/etc/apt/apt.conf.d/99local"
NEPAL = timedelta(hours=5, minutes=45)
FOREIGN = f"/etc/systemd/system/{TIMER}.d/50-operator.conf"
CONFIG = "barectl-s642-config"
CONFIG_FILE = f"/etc/{CONFIG}.conf"
SLOW, INSTALLING = "/run/s642-slow", "/run/s642-installing"


def archive(security: tuple[str, ...]) -> str:
    """Ubuntu's two suites in a local archive: version 2.0 waits for each installed 1.0."""
    return f"""set -eu
build() {{
  root=$(mktemp -d); mkdir "$root/DEBIAN" "$root/etc"
  chmod 755 "$root" "$root/DEBIAN" "$root/etc"
  echo "$2" >"$root/etc/$1.version"
  printf '%s\\n' "Package: $1" "Version: $2" 'Architecture: all' \\
    'Maintainer: Fixture <f@example.com>' 'Description: fixture' >"$root/DEBIAN/control"
  if [ "$1" = {CONFIG} ]; then
    echo "version $2" >"$root{CONFIG_FILE}"; echo {CONFIG_FILE} >"$root/DEBIAN/conffiles"
  fi
  printf '%s\\n' '#!/bin/sh' \\
    '[ ! -e {SLOW} ] || {{ touch {INSTALLING}; sleep 60; }}' >"$root/DEBIAN/postinst"
  chmod 755 "$root/DEBIAN/postinst"
  dpkg-deb --root-owner-group --build "$root" "{REPOSITORY}/$1_$2_all.deb" >/dev/null
}}
suite() {{
  name=$1; shift
  directory={REPOSITORY}/dists/$name/main/binary-all
  mkdir -p "$directory"
  for package in "$@"; do
    build "$package" 1.0; build "$package" 2.0
    file={REPOSITORY}/${{package}}_2.0_all.deb
    {{ dpkg-deb --field "$file"
      printf 'Filename: %s_2.0_all.deb\\nSize: %s\\nSHA256: %s\\n\\n' "$package" \\
        "$(stat -c %s "$file")" "$(sha256sum "$file" | cut -d' ' -f1)"; }} >>"$directory/Packages"
  done
  printf '%s\\n' 'Origin: Ubuntu' "Suite: $name" 'Codename: resolute' 'Components: main' \\
    'Architectures: all' "Date: $(date -Ru)" >"{REPOSITORY}/dists/$name/Release"
  echo "deb [trusted=yes] file:{REPOSITORY} $name main" >>/etc/apt/sources.list.d/s642.list
}}
umask 022
mkdir -p {REPOSITORY}
rm -f /etc/apt/sources.list.d/* {IMAGE_APT_SETTING}
suite resolute-security {" ".join(security)}
suite resolute-updates {OTHER}
apt-get update -q
"""


class _UbuntuUpdates(ScenarioTestCase):
    """One server with an update waiting in each of Ubuntu's suites."""

    layer = "L2"
    exclusive = True
    records: tuple[str, ...] = ()
    security: tuple[str, ...] = (SECURITY,)

    @override
    def setUp(self) -> None:
        super().setUp()
        if self.native(f"test -d {REPOSITORY} && echo yes || true").strip() != "yes":
            self.native(archive(self.security))
        self.native(
            f"dpkg -i --force-downgrade --force-confnew {REPOSITORY}/*_1.0_all.deb; "
            f"test ! -e {CONFIG_FILE} || echo 'changed here' >>{CONFIG_FILE}"
        )

    def inputs(self, *selected: str, at: str = "", weekday: str = "") -> PreparationInputs:
        value: dict[str, object] = {"version": 1, "state": ON if selected else OFF}
        if selected:
            value["selected"] = list(selected)
        if at:
            value.update(
                frequency="weekly" if weekday else "daily",
                weekday=weekday,
                at=at,
                timezone="Asia/Kathmandu",
            )
        return decode_inputs(value, KIND.input_choices, InputShape.SERVER_TIMED_SCHEDULE)

    def versions(self) -> dict[str, str]:
        rows = self.native(f"dpkg-query -W -f='${{Package}} ${{Version}}\\n' {SECURITY} {OTHER}")
        return dict(cast(tuple[str, str], tuple(row.split())) for row in rows.splitlines())

    def ubuntu_settings(self) -> str:
        """Every setting Ubuntu's automatic updates read, and its timer as systemd loaded it."""
        return self.native(
            "apt-config dump | grep -E '^(APT::Periodic|Unattended-Upgrade)'; "
            f"systemctl show {TIMER} -p DropInPaths -p AccuracyUSec -p RandomizedDelayUSec "
            f"-p Persistent -p ActiveState -p UnitFileState; systemctl cat {TIMER}"
        )

    def read(self) -> ObservedMaintenance:
        """The schedule as a new connection and an empty controller database read it.

        Only the security part of discovery is read: the schedule's words use no other part. The
        timer scenario reads the whole server and its Jobs page.
        """
        with self.shell() as shell:
            part = SimpleNamespace(security=security_observation.collect(shell))
        reading = observe(cast(CollectedSnapshot, part))
        if reading.row is None:
            self.fail(reading.problem or "A fresh controller did not read the schedule.")
        return reading.row

    def refusals(self, inputs: PreparationInputs) -> tuple[str, ...]:
        with self.shell() as shell:
            return KIND.review(KIND.inspect(shell, inputs), inputs).refusals

    def run_now(self, *, fails: bool = False) -> RunResult:
        """Start Ubuntu's service as its timer does, and read its result back."""
        self.native(f"systemctl start {SERVICE}{' || true' if fails else ''}")
        return cast(RunResult, self.read().last)

    def wait_for_the_timer(self, package: str) -> None:
        self.native(
            f'timeout 110 sh -c \'until [ "$(dpkg-query -W -f=\\${{Version}} {package})" = 2.0 ] '
            f"&& systemctl show {SERVICE} -p ActiveState | grep -q =inactive; do sleep 1; done'",
            timeout=120,
        )

    def periodic(self) -> tuple[str, str]:
        values = self.native("apt-config dump | grep ^APT::Periodic::")
        return tuple(  # type: ignore[return-value]
            values.partition(f'APT::Periodic::{name} "')[2].partition('"')[0]
            for name in ("Update-Package-Lists", "Unattended-Upgrade")
        )

    def next_minute(self) -> tuple[datetime, str]:
        """A time the change can still reach, as the server's schedule writes it."""
        run = (datetime.now(UTC) + timedelta(seconds=75)).replace(second=0, microsecond=0)
        # Nepal is 5 hours 45 minutes ahead of the server's own zone.
        return run, (run + NEPAL).strftime("%H:%M")


@tag(SCENARIO_TAG)
class UbuntuUpdateSchedule(_UbuntuUpdates):
    prefix = "suuschedule"

    def test_1_the_timer_installs_only_the_chosen_updates(self) -> None:
        run, at = self.next_minute()
        applied = apply_run(self, KIND, self.inputs("other", at=at), timeout=60)
        journal = self.native(f"journalctl -u {applied.unit} --no-pager -o cat")
        self.assertEqual(journal.count("barectl-restarted php-fpm@php84.service"), 1, journal)
        self.assertEqual(self.read().next_at, run)
        self.assertEqual(self.versions(), {SECURITY: "1.0", OTHER: "1.0"})

        self.wait_for_the_timer(OTHER)
        self.assertEqual(self.versions(), {SECURITY: "1.0", OTHER: "2.0"})
        found = self.read()
        self.assertEqual((found.state, found.selected, found.problem), (ON, ("other",), ""))
        self.assertEqual(
            (found.frequency, found.weekday, found.at, found.timezone),
            ("daily", "", at, "Asia/Kathmandu"),
        )
        self.assertEqual(found.next_at, run + timedelta(days=1))
        last = cast(RunResult, found.last)
        self.assertEqual((last.outcome, last.reason, last.this_boot), ("succeeded", "", True))
        self.assertEqual([update.entry for update in last.updates], [OTHER])
        self.assertLess(abs((cast(datetime, last.at) - run).total_seconds()), 5)
        with self.shell() as shell:
            rows, warnings = schedule_work(collect(shell), Server(pk=1))
        self.assertEqual(warnings, ())
        row = next(row for row in rows if row.key == "server:ubuntu")
        self.assertIn("Last run: Updates were installed.", row.summary)

    def test_2_a_review_from_before_another_controllers_change_is_refused(self) -> None:
        with self.shell() as shell:
            inputs = self.inputs("other", "security", at="03:00")
            stale = KIND.review(KIND.inspect(shell, inputs), inputs)
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        before = self.ubuntu_settings()
        with self.shell() as shell:
            submitted = submit_draft(self, shell, KIND, stale)
        wait_result(self, submitted, expected="refused", reason="evidence")
        self.assertEqual(self.ubuntu_settings(), before)
        self.assertEqual((self.read().selected, self.read().at), (("security",), "05:00"))

    def test_3_a_weekly_time_gives_the_next_such_day(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="04:30", weekday="Sun"), timeout=60)
        found = self.read()
        self.assertEqual((found.frequency, found.weekday, found.at), ("weekly", "Sun", "04:30"))
        next_at = cast(datetime, found.next_at)
        now = datetime.now(UTC)
        self.assertLess(now, next_at)
        self.assertLessEqual(next_at, now + timedelta(days=7))
        self.assertEqual((next_at + NEPAL).strftime("%a %H:%M:%S"), "Sun 04:30:00")


@tag(SCENARIO_TAG)
class UbuntuUpdateResults(_UbuntuUpdates):
    prefix = "suuresults"
    security: tuple[str, ...] = (SECURITY, CONFIG)

    def test_1_security_updates_install_and_one_that_needs_an_answer_is_named(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        last = self.run_now()
        self.assertEqual(self.versions(), {SECURITY: "2.0", OTHER: "1.0"})
        self.assertEqual((last.outcome, last.reason), ("partial", "updates_config"))
        self.assertEqual(
            [(row.entry, row.reason) for row in last.updates], [(SECURITY, ""), (CONFIG, "config")]
        )

    def test_2_updates_left_waiting_are_not_reported_as_none_waiting(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        self.native(f"apt-mark hold {SECURITY}")
        try:
            last = self.run_now()
            self.assertEqual((last.outcome, last.reason), ("partial", "updates_config"))
            self.native(f"dpkg -i --force-confnew {REPOSITORY}/{CONFIG}_2.0_all.deb")
            last = self.run_now()
            self.assertEqual((last.outcome, last.reason), ("succeeded", "updates_none"))
            self.assertEqual(
                [(row.entry, row.reason) for row in last.updates], [(SECURITY, "held")]
            )
        finally:
            self.native(f"apt-mark unhold {SECURITY}")
        self.assertEqual(self.versions(), {SECURITY: "1.0", OTHER: "1.0"})

    def test_3_a_run_killed_while_it_installs_is_a_failure(self) -> None:
        apply_change(self, KIND, self.inputs("other", at="05:00"), timeout=60)
        self.native(f"rm -f {INSTALLING}; touch {SLOW}; systemctl start --no-block {SERVICE}")
        try:
            self.native(
                f"timeout 60 sh -c 'until [ -e {INSTALLING} ]; do sleep 0.2; done'; "
                f"systemctl kill --signal=KILL {SERVICE}; "
                f"timeout 30 sh -c 'while systemctl is-active {SERVICE} | grep -qx activating; "
                "do sleep 0.2; done' || true"
            )
            last = cast(RunResult, self.read().last)
            self.assertEqual((last.outcome, last.reason), ("failed", "updates_broken"))
        finally:
            self.native(f"rm -f {SLOW}; dpkg --configure -a; systemctl reset-failed {SERVICE}")


@tag(SCENARIO_TAG)
class UbuntuUpdateSettings(_UbuntuUpdates):
    prefix = "suusettings"

    def test_1_both_groups_install_once_on_ubuntus_own_day(self) -> None:
        # The prepared server has a site and no Valkey.
        self.assertEqual(self.refusals(self.inputs("other", "security")), ())
        apply_change(self, KIND, self.inputs("other", "security"), timeout=60)
        self.native("rm -f /var/lib/apt/periodic/upgrade-stamp")
        self.assertEqual(self.run_now().reason, "")
        self.assertEqual(self.versions(), {SECURITY: "2.0", OTHER: "2.0"})
        # Ubuntu's log has whole seconds, so the next start needs its own.
        self.native("sleep 1.1")
        last = self.run_now()
        self.assertEqual((last.outcome, last.reason), ("succeeded", "updates_already"))
        found = self.read()
        self.assertEqual((found.selected, found.at), (("other", "security"), ""))

    def test_2_ubuntus_own_settings_come_back_and_nothing_runs_at_once(self) -> None:
        apply_change(self, KIND, self.inputs("security"), timeout=60)
        self.native(f"test ! -e {UPDATES_FILE} && test ! -e {TIMER_FILE}")
        own = self.ubuntu_settings()
        self.assertIn('Unattended-Upgrade "1"', own)
        apply_change(self, KIND, self.inputs("other", at="05:00"), timeout=60)
        self.assertNotEqual(self.ubuntu_settings(), own)
        # A stamp this old makes Ubuntu's timer catch up as soon as it starts.
        self.native(f"touch -d '3 days ago' {STAMP}")
        started = f"journalctl -u {SERVICE} --no-pager -o cat | grep -c '^Starting' || true"
        before = self.native(started)
        apply_change(self, KIND, self.inputs("security"), timeout=60)
        self.assertEqual(self.ubuntu_settings(), own)
        next_at = cast(datetime, self.read().next_at)
        # 06:00 in the server's own zone, and up to an hour of Ubuntu's random delay.
        self.assertEqual(next_at.hour, 6)
        self.assertEqual(self.native(started), before)
        self.native(f"test ! -e {UPDATES_FILE} && test ! -e $(dirname {TIMER_FILE})")

        apply_change(self, KIND, self.inputs(), timeout=60)
        self.assertEqual(
            self.ubuntu_settings(),
            own.replace('Lists "1"', 'Lists "0"').replace('Upgrade "1"', 'Upgrade "0"'),
        )
        self.assertEqual(self.read().state, OFF)
        self.native(f"systemctl start {SERVICE}")
        self.assertEqual(self.versions(), {SECURITY: "1.0", OTHER: "1.0"})

    def test_3_someone_elses_timer_setting_is_reported_and_kept(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        self.native(
            f"printf '[Timer]\\nRandomizedDelaySec=5m\\n' >{FOREIGN}; systemctl daemon-reload; "
            "systemctl restart 'php-fpm@*.service'"
        )
        try:
            found = self.read()
            self.assertEqual(found.state, OUTSIDE)
            self.assertIn(CUSTOM_TIMER, found.problem)
            with self.shell() as shell:
                inputs = self.inputs("other", at="04:00")
                refused = KIND.review(KIND.inspect(shell, inputs), inputs)
            self.assertIn(CUSTOM_TIMER, refused.refusals)
            kept = self.native(f"sha256sum {shlex.quote(FOREIGN)}")
            apply_change(self, KIND, self.inputs(), timeout=60)
            self.assertEqual(self.native(f"sha256sum {shlex.quote(FOREIGN)}"), kept)
            self.native(f"test ! -e {UPDATES_FILE} && test ! -e {TIMER_FILE}")
        finally:
            self.native(f"rm -f {FOREIGN}; systemctl daemon-reload")

    def test_4_ubuntus_own_no_leaves_a_chosen_time_on_and_both_answers_repair_it(self) -> None:
        apply_change(self, KIND, self.inputs("other", at="05:00"), timeout=60)
        for inputs, state, values in (
            (self.inputs("other", at="05:00"), ON, ("1", "always")),
            (self.inputs(), OFF, ("0", "0")),
        ):
            # The first repair leaves the same schedule for the second case.
            with self.subTest(state):
                self.native(
                    "printf 'no\\n' | script -qec 'DEBIAN_FRONTEND=teletype TERM=dumb "
                    "dpkg-reconfigure unattended-upgrades' /dev/null; "
                    "systemctl restart 'php-fpm@*.service'"
                )
                self.assertEqual(self.periodic(), ("0", "always"))
                found = self.read()
                self.assertEqual((found.state, found.problem), (ON, LISTS_OFF))
                apply_change(self, KIND, inputs, timeout=60)
                self.assertEqual(self.periodic(), values)
                found = self.read()
                self.assertEqual((found.state, found.problem), (state, ""))


@tag(SCENARIO_TAG)
class UbuntuUpdateRepairs(_UbuntuUpdates):
    """Settings that stop updates, and turning them off on a server in any of those states."""

    prefix = "suurepairs"

    def test_1_settings_that_stop_updates_are_refused_and_a_masked_service_turns_off(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        settings = {
            'APT::Periodic::Enable "0";': "switched off",
            'Unattended-Upgrade::Update-Days {"Mon";};': "certain days",
            'Unattended-Upgrade::Package-Whitelist {"nginx";};': "named packages",
            'Unattended-Upgrade::InstallOnShutdown "true";': "shuts down",
            'Unattended-Upgrade::Postpone-For-Days "3";': "postponed",
            'APT::Periodic::Unattended-Upgrade "1";': CUSTOM_FREQUENCY,
            'APT::Periodic::Update-Package-Lists "7";': CUSTOM_LISTS,
        }
        self.native(f"printf '%s\\n' {shlex.join(settings)} >{LIMIT}")
        try:
            found = self.read()
            self.assertEqual(found.state, OUTSIDE)
            refused = str(self.refusals(self.inputs("other")))
            for setting, reason in settings.items():
                with self.subTest(setting):
                    self.assertIn(reason, found.problem)
                    self.assertIn(reason, refused)
            kept = self.refusals(self.inputs())
            self.assertIn(CUSTOM_FREQUENCY, kept)
            self.assertIn(CUSTOM_LISTS, kept)
            self.native(
                f"printf 'APT::Periodic::Enable \"0\";' >{LIMIT}; "
                f"systemctl mask {SERVICE}; systemctl restart 'php-fpm@*.service'"
            )
            self.assertIn(CUSTOM_SERVICE, self.refusals(self.inputs("other")))
            apply_change(self, KIND, self.inputs(), timeout=60)
            self.native(f"test ! -e {UPDATES_FILE} && test ! -e {TIMER_FILE}")
            self.assertEqual((self.read().state, self.periodic()), (OFF, ("0", "0")))
        finally:
            self.native(
                f"rm -f {LIMIT}; systemctl unmask {SERVICE}; systemctl restart 'php-fpm@*.service'"
            )

    def test_2_stopped_timers_are_reported_and_started_again(self) -> None:
        saved = self.inputs("security", at="05:00")
        apply_change(self, KIND, saved, timeout=60)
        self.native("systemctl stop apt-daily.timer")
        found = self.read()
        self.assertEqual((found.state, found.problem), (ON, LISTS_STOPPED))
        self.native(f"systemctl stop {TIMER}")
        self.assertEqual(self.read().state, PAUSED)
        apply_change(self, KIND, saved, timeout=60)
        found = self.read()
        self.assertEqual((found.state, found.problem), (ON, ""))

    def test_3_turning_off_that_stops_partway_leaves_updates_on_and_says_so(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        # A file that is its own mount point can be neither removed nor replaced.
        self.native(f"mount --bind {UPDATES_FILE} {UPDATES_FILE}")
        try:
            apply_change(
                self,
                KIND,
                self.inputs(),
                timeout=60,
                expected="partial",
                reason="automatic_updates_schedule",
            )
            self.assertEqual(self.periodic(), ("1", "always"))
            found = self.read()
            self.assertEqual((found.state, found.at, found.problem), (ON, "", UNFINISHED))
        finally:
            self.native(f"umount {UPDATES_FILE}")
        apply_change(self, KIND, self.inputs(), timeout=60)
        self.assertEqual((self.read().state, self.periodic()), (OFF, ("0", "0")))

    def test_4_a_removed_package_and_a_masked_timer_leave_settings_that_can_be_removed(
        self,
    ) -> None:
        apply_change(self, KIND, self.inputs("other", at="05:00"), timeout=60)
        self.native("DEBIAN_FRONTEND=noninteractive apt-get remove -q -y unattended-upgrades")
        found = self.read()
        self.assertEqual((found.state, found.problem), (PAUSED, NOT_INSTALLED))
        self.native(f"systemctl mask {TIMER}; systemctl restart 'php-fpm@*.service'")
        apply_change(self, KIND, self.inputs(), timeout=60)
        self.native(f"test ! -e {UPDATES_FILE} && test ! -e {TIMER_FILE}")
        self.native(f"systemctl unmask {TIMER}")
        found = self.read()
        self.assertEqual((found.state, found.problem), (OFF, ""))
        # Ubuntu's switch outlives its package and turns nothing on without it.
        self.assertEqual(self.periodic(), ("1", "1"))
        with self.shell() as shell:
            security = security_observation.collect(shell).value
        state = security.auto_updates.value
        if state is None:
            self.fail("The automatic updates could not be read.")
        self.assertEqual((state.enabled, state.package_installed), (True, False))
        self.assertFalse(turned_on(state))
