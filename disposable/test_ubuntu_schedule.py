"""Ubuntu installs the chosen updates at the chosen time (#642, ADR 0046).

docs/security-native-design.md#automatic-ubuntu-updates. Two waiting updates, one in each of
Ubuntu's suites, come from a local archive. Ubuntu's own timer starts the run, with no
controller, and a fresh controller reads the choice, the time and the result back.
"""

import shlex
from datetime import UTC, datetime, timedelta
from typing import cast, override

from django.test import tag

from discovery.observations import collect
from jobs.schedules import schedule_work
from maintenance.observation import OFF, ON, OUTSIDE, ObservedMaintenance, RunResult
from operations.inputs import InputShape, PreparationInputs, decode_inputs
from security.automatic_presentation import observe
from security.change import SET_AUTOMATIC_SECURITY_UPDATES as KIND
from security.update_schedule import CUSTOM_TIMER, TIMER_FILE, UPDATES_FILE
from servers.models import Server

from .change_testing import apply_change, apply_run, submit_draft, wait_result
from .scenario_testing import SCENARIO_TAG, ScenarioTestCase

SECURITY = "barectl-s642-security"
OTHER = "barectl-s642-other"
TIMER = "apt-daily-upgrade.timer"
SERVICE = "apt-daily-upgrade.service"
STAMP = f"/var/lib/systemd/timers/stamp-{TIMER}"
REPOSITORY = "/var/lib/s642"
FOREIGN = f"/etc/systemd/system/{TIMER}.d/50-operator.conf"
# The container base image turns APT's own daily work off, which no Ubuntu server does.
IMAGE_SETTING = "/etc/apt/apt.conf.d/docker-disable-periodic-update"
ARCHIVE = f"""set -eu
build() {{
  root=$(mktemp -d); mkdir "$root/DEBIAN"; chmod 755 "$root" "$root/DEBIAN"
  printf '%s\\n' "Package: $1" "Version: $2" 'Architecture: all' \\
    'Maintainer: Fixture <f@example.com>' 'Description: fixture' >"$root/DEBIAN/control"
  dpkg-deb --build "$root" "{REPOSITORY}/$1_$2_all.deb" >/dev/null
}}
suite() {{
  directory={REPOSITORY}/dists/$1/main/binary-all
  mkdir -p "$directory"
  build "$2" 2.0
  file={REPOSITORY}/$2_2.0_all.deb
  {{ dpkg-deb --field "$file"
    printf 'Filename: %s_2.0_all.deb\\nSize: %s\\nSHA256: %s\\n\\n' \\
      "$2" "$(stat -c %s "$file")" "$(sha256sum "$file" | cut -d' ' -f1)"; }} >"$directory/Packages"
  printf '%s\\n' 'Origin: Ubuntu' "Suite: $1" 'Codename: resolute' 'Components: main' \\
    'Architectures: all' "Date: $(date -Ru)" >"{REPOSITORY}/dists/$1/Release"
  echo "deb [trusted=yes] file:{REPOSITORY} $1 main" >>/etc/apt/sources.list.d/s642.list
  build "$2" 1.0
}}
umask 022
mkdir -p {REPOSITORY}
rm -f /etc/apt/sources.list.d/* {IMAGE_SETTING}
suite resolute-security {SECURITY}
suite resolute-updates {OTHER}
apt-get update -q
"""


@tag(SCENARIO_TAG)
class UbuntuUpdateSchedule(ScenarioTestCase):
    layer = "L2"
    exclusive = True
    prefix = "suuschedule"
    records: tuple[str, ...] = ()

    @override
    def setUp(self) -> None:
        super().setUp()
        if self.native(f"test -d {REPOSITORY} && echo yes || true").strip() != "yes":
            self.native(ARCHIVE)
        self.native(
            f"dpkg -i --force-downgrade {REPOSITORY}/{SECURITY}_1.0_all.deb "
            f"{REPOSITORY}/{OTHER}_1.0_all.deb"
        )

    def inputs(self, *selected: str, at: str = "") -> PreparationInputs:
        value: dict[str, object] = {"version": 1, "state": ON if selected else OFF}
        if selected:
            value["selected"] = list(selected)
        if at:
            value.update(frequency="daily", weekday="", at=at, timezone="Asia/Kathmandu")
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
        """The schedule as a new connection and an empty controller database read it."""
        with self.shell() as shell:
            reading = observe(collect(shell))
        if reading.row is None:
            self.fail(reading.problem or "A fresh controller did not read the schedule.")
        return reading.row

    def test_1_the_timer_installs_only_the_chosen_updates(self) -> None:
        now = datetime.now(UTC)
        run = (now + timedelta(seconds=75)).replace(second=0, microsecond=0)
        # Nepal is 5 hours 45 minutes ahead of the server's own zone.
        at = (run + timedelta(hours=5, minutes=45)).strftime("%H:%M")
        applied = apply_run(self, KIND, self.inputs("other", at=at), timeout=60)
        journal = self.native(f"journalctl -u {applied.unit} --no-pager -o cat")
        self.assertEqual(journal.count("barectl-restarted php-fpm@php84.service"), 1, journal)
        self.assertEqual(self.read().next_at, run)
        self.assertEqual(self.versions(), {SECURITY: "1.0", OTHER: "1.0"})

        self.native(
            f'timeout 110 sh -c \'until [ "$(dpkg-query -W -f=\\${{Version}} {OTHER})" = 2.0 ] && '
            f"systemctl show {SERVICE} -p ActiveState | grep -q =inactive; do sleep 1; done'",
            timeout=120,
        )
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

    def test_3_security_updates_alone_leave_the_other_ones_waiting(self) -> None:
        apply_change(self, KIND, self.inputs("security", at="05:00"), timeout=60)
        self.native(f"systemctl start {SERVICE}")
        self.assertEqual(self.versions(), {SECURITY: "2.0", OTHER: "1.0"})
        apply_change(self, KIND, self.inputs("other", "security"), timeout=60)
        # Ubuntu's own interval is once a day again, and the run above was today's.
        self.native(f"rm -f /var/lib/apt/periodic/upgrade-stamp; systemctl start {SERVICE}")
        self.assertEqual(self.versions(), {SECURITY: "2.0", OTHER: "2.0"})
        found = self.read()
        self.assertEqual((found.selected, found.at), (("other", "security"), ""))

    def test_4_ubuntus_own_settings_come_back_and_nothing_runs_at_once(self) -> None:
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

        apply_change(self, KIND, self.inputs("other", at="05:00"), timeout=60)
        apply_change(self, KIND, self.inputs(), timeout=60)
        self.native(f"test ! -e {UPDATES_FILE} && test ! -e $(dirname {TIMER_FILE})")
        self.assertEqual(
            self.ubuntu_settings(),
            own.replace('Lists "1"', 'Lists "0"').replace('Upgrade "1"', 'Upgrade "0"'),
        )
        self.assertEqual(self.read().state, OFF)
        self.native(f"systemctl start {SERVICE}")
        self.assertEqual(self.versions(), {SECURITY: "1.0", OTHER: "1.0"})

    def test_5_someone_elses_timer_setting_is_reported_and_kept(self) -> None:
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
