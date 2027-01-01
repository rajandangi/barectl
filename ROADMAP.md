# Roadmap

[GitHub Releases](https://github.com/rajandangi/barectl/releases) lists published versions. [GitHub Issues](https://github.com/rajandangi/barectl/issues) tracks implementation and priorities.

## Next

Nothing scheduled.

## Later

- Optional shared database for Barectl records across installations.
- Fleet overview and full CLI parity. The first local [Refresh server CLI workflow](docs/cli.md) ships in v1.2.0.
- Tested team hosting with credential management.

## Released

[v1.3.4](https://github.com/rajandangi/barectl/releases/tag/v1.3.4) moves the runtime catalog to NixOS 26.11 with the PHP 8.4.29 and 8.5.14 security releases, and upgrades Django to 6.1.4. [Release notes](CHANGELOG.md#134---2027-01-02) · [Qualification](docs/v1.3.4-qualification.md)

[v1.3.3](https://github.com/rajandangi/barectl/releases/tag/v1.3.3) refreshes the runtime catalog to PHP 8.4.28 and 8.5.13 and Node.js 22.23.5 and 24.22.3, and keeps Add runtime's PHP review under the native payload limit as the catalog grows. [Release notes](CHANGELOG.md#133---2026-12-07) · [Qualification](docs/v1.3.3-qualification.md)

[v1.3.2](https://github.com/rajandangi/barectl/releases/tag/v1.3.2) upgrades the build-time frontend toolchain past new npm advisories and stops the mirror drift check reporting a dropped TLS connection as drift. [Release notes](CHANGELOG.md#132---2026-12-04) · [Qualification](docs/v1.3.2-qualification.md)

[v1.3.1](https://github.com/rajandangi/barectl/releases/tag/v1.3.1) fixes a stopped change that could skip restarting the runtime PHP masters and a Create site form that could leave Short name empty. [Release notes](CHANGELOG.md#131---2026-11-29) · [Qualification](docs/v1.3.1-qualification.md)

[v1.3.0](https://github.com/rajandangi/barectl/releases/tag/v1.3.0) adds an on-demand Security check for upstream runtime fixes and TCP reachability from the controller host, repairs site creation and per-site changes after a stopped creation, a systemd reload or a second site, and reports interrupted fences and backups truthfully. [Release notes](CHANGELOG.md#130---2026-11-29) · [Qualification](docs/v1.3.0-qualification.md) · [Security checks](docs/security.md#upstream-fixes-and-tcp-reachability)

[v1.2.0](https://github.com/rajandangi/barectl/releases/tag/v1.2.0) adds a local CLI for Refresh server and status, improves fixed panel reads, and repairs WordPress cron handover to serving PHP. [Release notes](CHANGELOG.md#120---2026-11-18) · [Qualification](docs/v1.2.0-qualification.md) · [CLI guide](docs/cli.md)

[v1.1.0](https://github.com/rajandangi/barectl/releases/tag/v1.1.0) adds the dashboard setting for journald log retention, deferred from 1.0 in [ADR 0043](docs/adr/0043-defer-log-retention-settings-to-1-1.md), and improves discovery and controller-query performance. [Release notes](CHANGELOG.md#110---2026-11-15) · [Qualification](docs/v1.1.0-qualification.md) · [Journal retention setting](docs/logs.md#retention)

[v1.0.1](https://github.com/rajandangi/barectl/releases/tag/v1.0.1) includes dashboard improvements, a runtime catalog refresh, and shared development setup. [Release notes](CHANGELOG.md#101---2026-11-13) · [Qualification](docs/v1.0.1-qualification.md)

[v1.0.0](https://github.com/rajandangi/barectl/releases/tag/v1.0.0) is the first official release. It delivers the capabilities below on the [supported hosting stack](docs/target-architecture.md), with stable configuration contracts and tested recovery procedures. [1.0 specification](https://github.com/rajandangi/barectl/issues/528) · [1.0 qualification](docs/v1.0-qualification.md)

| Phase | Shipped scope | Specification | Qualification |
| --- | --- | --- | --- |
| A | SSH connections, server setup, runtimes, plain PHP sites, and discovery from a fresh controller | [#325](https://github.com/rajandangi/barectl/issues/325) | [Phase A](docs/phase-a-qualification.md) |
| B | HTTPS, databases, WordPress, and Laravel deployment | [#356](https://github.com/rajandangi/barectl/issues/356) | [Phase B](docs/phase-b-qualification.md) |
| C | Site schedules, Laravel queues, Valkey, and log viewing | [#357](https://github.com/rajandangi/barectl/issues/357) | [Phase C](docs/phase-c-qualification.md) |
| D | Encrypted restic backups, offsite copies, and selective restore | [#358](https://github.com/rajandangi/barectl/issues/358) | [Phase D](docs/phase-d-qualification.md) |
| E | Scoped operator permissions, server security, and jobs reported by the server | [Security #301](https://github.com/rajandangi/barectl/issues/301), [Server Jobs #284](https://github.com/rajandangi/barectl/issues/284) | [Phase E](docs/phase-e-qualification.md) |

## Outside scope

Email hosting, billing, reseller management, DNS hosting, and container orchestration.
