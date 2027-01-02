from unittest import mock

from django.test import SimpleTestCase

from discovery.models import ObservationOutcome
from discovery.ssh import CommandResult
from security import observation


class _Shell:
    host_key = "ssh-ed25519 SHA256:test"

    def __init__(self, root: bool) -> None:
        self.root = root

    def run(self, command: str, stdin: bytes | None = None) -> CommandResult:
        if command == "id -u":
            return CommandResult(0, "0\n" if self.root else "1000\n")
        if command.startswith("sudo -n -l "):
            return CommandResult(1, "")
        return CommandResult(127, "")


class RootAccessTests(SimpleTestCase):
    def test_without_root_every_check_says_why_it_could_not_be_read(self) -> None:
        observed = observation.collect(_Shell(root=False))
        self.assertTrue(observed.observed)
        self.assertIsNotNone(observed.value)
        for check in (
            observed.value.firewall,
            observed.value.listeners,
            observed.value.ssh,
            observed.value.auto_updates,
            observed.value.updates,
            observed.value.restart,
        ):
            self.assertEqual(check.status, ObservationOutcome.INACCESSIBLE)
            self.assertIn("root", check.warning)
            self.assertIsNone(check.value)


class AutomaticUpdatesPackageTests(SimpleTestCase):
    def test_a_removed_package_that_left_its_settings_files_is_not_installed(self) -> None:
        files = "\n /etc/apt/apt.conf.d/50unattended-upgrades 0123\n"
        # dpkg-query exits with 1 for a package it never knew.
        for status, output, installed in (
            (0, f"installed{files}", True),
            (0, f"config-files{files}", False),
            (1, "", False),
        ):
            answers = {observation.UNATTENDED_CONFFILES_COMMAND: CommandResult(status, output)}

            def answer(
                _shell: object, command: str, known: dict[str, CommandResult] = answers
            ) -> CommandResult:
                return known.get(command, CommandResult(0, ""))

            with (
                self.subTest(output),
                mock.patch.object(observation, "update_schedule") as rows,
                mock.patch.object(observation, "run_root", answer),
            ):
                state = observation._read_auto_updates(_Shell(root=True)).value
                self.assertIs(state is not None and state.package_installed, installed)
                self.assertEqual(rows.read.call_args.kwargs["installed"], installed)

    def test_every_yes_that_apt_accepts_restarts_the_server(self) -> None:
        for value, restarts in (
            *((yes, True) for yes in ("true", "1", "yes", "with", "on", "Enable")),
            *((no, False) for no in ("false", "0", "no", "")),
        ):
            config = f'Unattended-Upgrade::Automatic-Reboot "{value}";\n'
            answers = {observation.APT_CONFIG_COMMAND: CommandResult(0, config)}

            def answer(
                _shell: object, command: str, known: dict[str, CommandResult] = answers
            ) -> CommandResult:
                return known.get(command, CommandResult(0, ""))

            with (
                self.subTest(value),
                mock.patch.object(observation, "update_schedule"),
                mock.patch.object(observation, "run_root", answer),
            ):
                state = observation._read_auto_updates(_Shell(root=True)).value
                self.assertIs(state is not None and state.automatic_reboot, restarts)


class ListenerTests(SimpleTestCase):
    SS = """\
tcp LISTEN 0      4096         0.0.0.0:22         0.0.0.0:*    users:(("sshd",pid=812,fd=3))
tcp LISTEN 0      511          0.0.0.0:80         0.0.0.0:*    users:(("caddy",pid=1200,fd=4))
tcp LISTEN 0      4096       127.0.0.1:5432       0.0.0.0:*    users:(("postgres",pid=900,fd=5))
tcp LISTEN 0      4096             [::]:443            [::]:*    users:(("caddy",pid=1200,fd=5))
udp UNCONN 0      0               0.0.0.0:443        0.0.0.0:*    users:(("caddy",pid=1200,fd=6))
"""

    def test_each_listener_keeps_its_process_and_public_exposure(self) -> None:
        rows = observation.parse_listeners(self.SS)
        self.assertIsNotNone(rows)
        self.assertEqual(
            [(row.process, row.port, row.protocol, row.public) for row in rows or ()],
            [
                ("sshd", 22, "tcp", True),
                ("caddy", 80, "tcp", True),
                ("postgres", 5432, "tcp", False),
                ("caddy", 443, "tcp", True),
                ("caddy", 443, "udp", True),
            ],
        )

    def test_malformed_output_is_not_a_guess(self) -> None:
        self.assertIsNone(observation.parse_listeners("nonsense\n"))


class FirewallEnabledTests(SimpleTestCase):
    def test_the_standard_needs_ufw_active_now_and_enabled_at_boot(self) -> None:
        self.assertIs(observation.enabled_for_standard(True, True), True)
        self.assertIs(observation.enabled_for_standard(True, False), False)
        self.assertIs(observation.enabled_for_standard(False, True), False)
        self.assertIsNone(observation.enabled_for_standard(None, True))


class FirewallParserTests(SimpleTestCase):
    STATUS = """\
Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), deny (routed)
New profiles: skip
"""

    def test_status_reports_the_standard_defaults(self) -> None:
        enabled, defaults, logging = observation.parse_ufw_status(self.STATUS)
        self.assertTrue(enabled)
        self.assertEqual(defaults, ("deny", "allow", "deny"))
        self.assertEqual(logging, "on (low)")

    def test_rules_in_the_supported_shape_are_adopted_and_others_are_not(self) -> None:
        rules = observation.parse_ufw_added(
            """\
Added user rules (see 'ufw status' for running firewall):
ufw allow 22/tcp
ufw allow 443/udp
ufw allow proto tcp from 203.0.113.0/24 to any port 5432
ufw allow from 198.51.100.0/24 to any port 6379 proto tcp
ufw deny 3306/tcp
ufw allow in on eth0 to any port 8080
""",
            (22,),
        )
        self.assertEqual(
            [rule.kind for rule in rules],
            ["standard", "standard", "operator", "operator", "outside", "outside"],
        )
        self.assertEqual(rules[2].network, "203.0.113.0/24")
        self.assertEqual(rules[2].ports, "5432")
        self.assertEqual(rules[3].protocol, "tcp")
        self.assertEqual(rules[3].ports, "6379")


class SshParserTests(SimpleTestCase):
    SSHD = """\
port 22
port 2222
passwordauthentication no
kbdinteractiveauthentication no
permitrootlogin prohibit-password
persourcepenalties yes
"""

    def test_effective_settings_and_every_port(self) -> None:
        settings = observation.parse_sshd(self.SSHD)
        self.assertEqual(
            None
            if settings is None
            else (
                settings.password_authentication,
                settings.ports,
                settings.permit_root_login,
            ),
            ("no", (22, 2222), "prohibit-password"),
        )

    def test_accounts_with_a_login_shell_and_no_key_are_named(self) -> None:
        accounts = observation.parse_accounts_without_keys(
            """\
root:x:0:0:root:/root:/bin/bash
deploy:x:1000:1000::/home/deploy:/bin/bash
site:x:900:900::/var/www/site:/usr/sbin/nologin
unnamed:x:1001:1001::/home/unnamed:/bin/sh
""",
            "/root/.ssh/authorized_keys\n",
        )
        self.assertEqual(accounts, ("deploy", "unnamed"))

    def test_socket_listen_stream_ports(self) -> None:
        self.assertEqual(observation.parse_socket_ports("ListenStream=[::]:22\n"), (22,))

    def test_match_contexts_cover_every_login_account_and_exclude_nologin(self) -> None:
        names = observation.parse_login_accounts(
            "root:x:0:0::/root:/bin/bash\n"
            "deploy:x:1000:1000::/home/deploy:/bin/sh\n"
            "site:x:900:900::/srv/site:/usr/sbin/nologin\n"
            "fish:x:1001:1001::/home/fish:/usr/bin/fish\n",
            frozenset({"/bin/bash", "/bin/sh", "/usr/bin/fish"}),
        )
        self.assertEqual(names, ("deploy", "fish", "root"))
        self.assertEqual(
            observation.sshd_match_command("deploy", "192.0.2.4", "192.0.2.8", "22"),
            "sshd -T -C user=deploy,host=192.0.2.4,addr=192.0.2.4,laddr=192.0.2.8,lport=22",
        )

    def test_context_dependent_match_cannot_claim_key_only_sign_in(self) -> None:
        standard = "Include /etc/ssh/sshd_config.d/*.conf\n"
        self.assertTrue(
            observation.parse_ssh_grammar(
                standard + "Match User deploy Group operators # account-only\nMatch all\n"
            )
        )
        for line in (
            "Match Address 203.0.113.0/24",
            "Match Host office.example.com",
            "Match User deploy LocalPort 2222",
            "Include /etc/ssh/other/*.conf",
        ):
            with self.subTest(line=line):
                self.assertFalse(observation.parse_ssh_grammar(standard + line + "\n"))


class UpdateParserTests(SimpleTestCase):
    SIMULATION = """\
NOTE: This is only a simulation!
The following packages will be upgraded:
  libssl3 libc6
Inst libssl3 [3.0.0] (3.0.1 Ubuntu:26.04/resolute-security [amd64])
Inst libc6 [2.39] (2.40 Ubuntu:26.04/resolute-updates [amd64])
The following packages have been kept back:
  openssl
"""

    def test_security_other_and_kept_back_are_separate(self) -> None:
        rows = observation.parse_upgrades(self.SIMULATION)
        self.assertEqual(
            rows,
            (
                ("libssl3", "3.0.0", "3.0.1"),
                ("libc6", "2.39", "2.40"),
                ("openssl", "", "kept"),
            ),
        )
        archives = observation.parse_apt_policy(
            """\
libssl3:
  Installed: 3.0.0
  Candidate: 3.0.1
  Version table:
     3.0.1 500
        500 http://archive.ubuntu.com/ubuntu resolute-security/main amd64 Packages
libc6:
  Installed: 2.39
  Candidate: 2.40
  Version table:
     2.40 500
        500 http://archive.ubuntu.com/ubuntu resolute-updates/main amd64 Packages
openssl:
  Installed: 3.0.0
  Candidate: 3.0.0
  Version table:
     3.0.0 100
        100 /var/lib/dpkg/status
fixture:
  Installed: 1.0
  Candidate: 2.0
  Version table:
     2.0 500
        500 file:/tmp/security-check-repo resolute-security/main all Packages
"""
        )
        self.assertEqual(archives["libssl3"], "resolute-security/main")
        self.assertEqual(archives["libc6"], "resolute-updates/main")
        self.assertEqual(archives["fixture"], "resolute-security/main")

    def test_a_candidate_in_updates_and_security_is_a_security_update(self) -> None:
        archives = observation.parse_apt_policy(
            """\
openssl:
  Installed: 3.5.5-1ubuntu3
  Candidate: 3.5.5-1ubuntu3.7
  Version table:
     3.5.5-1ubuntu3.7 500
        500 http://archive.ubuntu.com/ubuntu resolute-updates/main arm64 Packages
     3.5.5-1ubuntu3.7 500
        500 http://security.ubuntu.com/ubuntu resolute-security/main arm64 Packages
     3.5.5-1ubuntu3 500
        500 http://archive.ubuntu.com/ubuntu resolute/main arm64 Packages
"""
        )
        self.assertEqual(archives["openssl"], "resolute-security/main")

    def test_apt_config_reports_the_effective_automatic_update_values(self) -> None:
        values = observation.parse_apt_config(
            """\
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Allowed-Origins:: "Ubuntu:resolute";
Unattended-Upgrade::Allowed-Origins:: "Ubuntu:resolute-security";
"""
        )
        self.assertEqual(values["APT::Periodic::Unattended-Upgrade"], "1")
        self.assertEqual(values["Unattended-Upgrade::Automatic-Reboot"], "false")

    def test_package_blacklist_keeps_every_pattern_and_ignores_the_empty_header(self) -> None:
        text = """\
Unattended-Upgrade::Package-Blacklist "";
Unattended-Upgrade::Package-Blacklist:: "linux-";
Unattended-Upgrade::Package-Blacklist:: "libc6$";
"""
        self.assertEqual(observation.parse_package_blacklist(text), ("linux-", "libc6$"))

    def test_a_later_apt_file_wins_and_every_origin_is_kept(self) -> None:
        text = """\
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::Unattended-Upgrade "0";
Unattended-Upgrade::Allowed-Origins:: "Ubuntu:resolute";
Unattended-Upgrade::Allowed-Origins:: "Ubuntu:resolute-security";
"""
        self.assertEqual(
            observation.parse_apt_config(text)["APT::Periodic::Unattended-Upgrade"], "0"
        )
        self.assertEqual(
            observation.parse_allowed_origins(text),
            ("Ubuntu:resolute", "Ubuntu:resolute-security"),
        )

    def test_the_list_age_is_the_time_since_the_newest_index(self) -> None:
        self.assertEqual(
            observation.parse_list_age("1792312892.5", now=1792312893.0),
            0,
        )
        self.assertEqual(
            observation.parse_list_age("1792312892.5", now=1792316492.5),
            3600,
        )
        self.assertIsNone(observation.parse_list_age(""))

    def test_timer_state_reads_whether_it_starts_at_boot(self) -> None:
        timers = observation.parse_timers(
            """\
Id=apt-daily.timer
UnitFileState=enabled
ActiveState=active

Id=apt-daily-upgrade.timer
UnitFileState=disabled
ActiveState=inactive
"""
        )
        self.assertEqual(timers["apt-daily.timer"], "enabled")
        self.assertEqual(timers["apt-daily-upgrade.timer"], "disabled")
