# Changelog

## 1.3.4 - 2027-01-02

Barectl moves its runtime catalog to NixOS 26.11, which offers the PHP 8.4.29 and 8.5.14
security releases, and upgrades Django past published advisories. See the
[release qualification](docs/v1.3.4-qualification.md) and [upgrade guide](docs/upgrade.md).

### Runtime catalog

- The catalog pins NixOS 26.11 at `32495c76`, because NixOS 26.05 stopped receiving security
  updates after 2026-12-31. It offers PHP 8.4.29 and 8.5.14, Node.js 22.24.0 and 24.24.0,
  Caddy 2.11.9, Composer 2.11.4, restic 0.20.0 and phpredis 6.4.0. WP-CLI keeps its version.
  Earlier builds stay recognized as retired builds. Installing this release does not update a
  managed server; apply catalog updates through the dashboard's existing review workflow
  ([runtime catalog lock](docs/quality.md#runtime-catalog-lock), [#624](https://github.com/rajandangi/barectl/issues/624)).
- HAProxy stays at 3.3.17. HAProxy 3.5 enters an empty `chroot` by default and could not reach
  the PHP-FPM sockets that each site's configuration names ([#625](https://github.com/rajandangi/barectl/issues/625)).

### Application dependencies

- Django moves from 6.1.1 to 6.1.4, clearing CVE-2026-119642, CVE-2026-125673 and four other
  advisories ([#621](https://github.com/rajandangi/barectl/issues/621)). `sqlparse` moves from 0.6.0 to 0.6.1, clearing CVE-2026-112307
  ([#624](https://github.com/rajandangi/barectl/issues/624)).

### Frontend toolchain

- Vite+ moves from 1.9.0 to 1.12.0, with `@voidzero-dev/vite-plus-core` 8.4.5000. The lockfile
  resolves `ws` 8.23.4, `js-yaml` 4.3.3, `semver` 7.8.6 and `postcss-selector-parser` 7.2.1.
  Together they clear twelve npm advisories. Browsers still receive only the compiled assets
  ([frontend assets](docs/frontend-assets.md#dependency-audit-status), [#624](https://github.com/rajandangi/barectl/issues/624)).

### Development checks

- A push to `main` skips the repeat test run when a pull request already passed on the same
  tree ([pushes to main](docs/quality.md#pushes-to-main), [#616](https://github.com/rajandangi/barectl/issues/616)).
- The Laravel scheduler scenario names the failing read when it finds no schedule row
  ([#618](https://github.com/rajandangi/barectl/issues/618)).
- The mirror carries the v0.4.0 catalog's builds, so the arm64 v0.4.0 compatibility scenario
  can install that release's stack ([#620](https://github.com/rajandangi/barectl/pull/620)).

### Upgrade compatibility

- 1.3.4 adds no controller database migration. Native contract version 2 remains in force. An
  upgrade from 1.1.0 or 1.2.0 still applies the one 1.3.0 migration.
- Upgrade every controller before applying a catalog update. A 1.3.3 or earlier controller
  reads an updated server as **Not manageable** ([mixed controller versions](docs/upgrade.md#mixed-controller-versions)).

## 1.3.3 - 2026-12-07

Barectl refreshes its runtime catalog to the current NixOS 26.05 channel, with new PHP and
Node.js patch releases, and keeps Add runtime working as the catalog grows. See the
[release qualification](docs/v1.3.3-qualification.md) and [upgrade guide](docs/upgrade.md).

### Runtime catalog

- The catalog pins NixOS 26.05 at `64ac961a` and offers PHP 8.4.28 and 8.5.13 and Node.js
  22.23.5 and 24.22.3. Caddy, HAProxy, Composer, restic, WP-CLI and phpredis keep their
  versions. Earlier builds stay recognized as retired builds. Installing this release does
  not update a managed server; apply catalog updates through the dashboard's existing
  review workflow ([runtime catalog lock](docs/quality.md#runtime-catalog-lock),
  [#608](https://github.com/rajandangi/barectl/issues/608)).
- Add runtime carries its runtime read program in the staged body instead of the run's
  payload. With the new pin, the PHP review's payload would have exceeded the 16 KiB
  limit and every Add runtime for PHP would have been refused. It is now about 6.5 KB and
  no longer grows with the catalog ([runtimes](docs/runtimes.md),
  [#608](https://github.com/rajandangi/barectl/issues/608)).

### Development checks

- The locked development dependency `filelock` moves from 4.2.4 to 4.3.3, clearing the
  advisories that failed the strict Python dependency audit. No application code imports it
  ([#610](https://github.com/rajandangi/barectl/issues/610)).
- `mirror.sh -- generate` resolves the Ubuntu fixture packages from the frozen snapshot
  only, so regenerating the mirror manifest no longer depends on what the live Ubuntu
  archive serves ([local mirror](docs/quality.md#the-local-mirror),
  [#612](https://github.com/rajandangi/barectl/issues/612)).

### Upgrade compatibility

- 1.3.3 adds no controller database migration and changes no application dependency.
  Native contract version 2 remains in force. An upgrade from 1.1.0 or 1.2.0 still applies
  the one 1.3.0 migration ([upgrade guide](docs/upgrade.md)).

## 1.3.2 - 2026-12-04

Barectl upgrades its build-time frontend toolchain past newly published npm advisories,
and the daily mirror drift check no longer reports a dropped TLS connection as drift.
Application behavior is unchanged. See the
[release qualification](docs/v1.3.2-qualification.md) and [upgrade guide](docs/upgrade.md).

### Frontend toolchain

- Vite+ moves from 1.3.0 to 1.9.0, with `@voidzero-dev/vite-plus-core` 8.4.0 and Vitest
  5.1.2. The lockfile resolves `ws` 8.23.1 and `cross-spawn` 7.1.2, clearing
  GHSA-p79r-mf8q-r78h, GHSA-5qr3-w62x-jmwx, GHSA-37g9-w4hg-h9qr, GHSA-ghv9-86vm-4v8m and
  GHSA-m6qr-m48x-3xhh. Type checking in `vp check` now runs on the `tsrs` compiler that
  Vite+ bundles. Browsers still receive only the compiled assets
  ([frontend assets](docs/frontend-assets.md#dependency-audit-status),
  [#605](https://github.com/rajandangi/barectl/issues/605)).

### Development checks

- The mirror drift check treats a TLS session or response body that the upstream closes
  early as a transient outage. It retries the entry and, if it stays unavailable,
  reports it as unavailable instead of opening a drift issue. A certificate that does not verify still fails the
  check ([local mirror](docs/quality.md#the-local-mirror),
  [#602](https://github.com/rajandangi/barectl/issues/602)).

### Upgrade compatibility

- 1.3.2 adds no controller database migration and changes no Python dependency. The
  install step's `npm ci` and `npm run build` pick up the new frontend toolchain. Native
  contract version 2 remains in force. An upgrade from 1.1.0 or 1.2.0 still applies the
  one 1.3.0 migration ([upgrade guide](docs/upgrade.md)).

## 1.3.1 - 2026-11-29

Barectl fixes two timing races: a change stopped mid-output could skip restarting the
runtime PHP masters, and Create site could leave **Short name** empty. See the
[release qualification](docs/v1.3.1-qualification.md) and [upgrade guide](docs/upgrade.md).

### Runtime PHP masters

- A change that reloads systemd and is stopped while writing its own output now still
  restarts each running runtime PHP master once and ends as a stopped run. Before, the
  body's SIGTERM handler could fail while restarting them, leave later masters without
  their restart and end the run with status 1
  ([runtimes](docs/runtimes.md#restarting-the-runtime-masters-after-a-systemd-reload),
  [#596](https://github.com/rajandangi/barectl/issues/596)).

### Sites

- Create site fills in **Short name** from a domain typed before the dashboard script
  runs. A Short name the server rendered or the operator edited is kept
  ([#598](https://github.com/rajandangi/barectl/issues/598)).

### Development checks

- A pre-commit hook refreshes the transcript manifest inside the commit when the replay
  proves no recorded command changed, and names the states to record when one did. The
  pre-push check names the command each stale manifest needs
  ([recorded transcripts](docs/quality.md#recorded-transcripts),
  [#591](https://github.com/rajandangi/barectl/issues/591)).

### Upgrade compatibility

- 1.3.1 adds no controller database migration and changes no dependency. Native contract
  version 2 remains in force. An upgrade from 1.1.0 or 1.2.0 still applies the one 1.3.0
  migration ([upgrade guide](docs/upgrade.md)).

## 1.3.0 - 2026-11-29

Barectl adds an on-demand Security check for upstream runtime fixes and TCP reachability
from the controller host. It repairs site creation and per-site changes after a stopped
creation, a systemd reload or a second site, and reports interrupted fences and backups
truthfully. See the [release qualification](docs/v1.3.0-qualification.md) and
[Security checks](docs/security.md#upstream-fixes-and-tcp-reachability).

### Security verification

- **Check upstream fixes and reachability** in the Security section requests fresh
  discovery through the Refresh server worker. Opening or polling the page starts no
  network checks. The page keeps the last successful report for the current saved
  connection, labels it older while a later check runs or after one fails, and hides it
  after the connection changes.
- The advisory check matches installed catalog builds against published upstream
  advisories for PHP, Composer, Caddy, the FastCGI client, HAProxy, restic and WP-CLI,
  and against the Node.js release index for the installed major line. It shows the
  upstream fixed version, whether the offered catalog build reaches it, and any
  coverage gaps. Matches are upstream version evidence; Nix builds may carry backports.
- The TCP check runs from the controller host against the verified public address. It
  tries the saved SSH port, 80, 443 and up to nine more observed listeners, and reports
  each as accepted, refused or inconclusive. These results describe the controller
  host's network path, not the server's firewall rules.

### Sites

- A site whose creation stopped partway can be removed from its **Settings** and
  created again, also from a fresh controller. Create refuses the stopped identifier and
  points to removal; **Remove site** deletes only what exists
  ([native recovery](docs/recovery.md#after-a-change-stopped-partway)).
- While a stopped creation is on the server, Create for plain, WordPress and Laravel
  sites prepares a review again instead of failing to read the server's state.
- Every change that reloads systemd restarts each running runtime PHP master once, as
  the change ends, including when the run is stopped. Create site keeps working after
  scheduled tasks, queue workers, backups, Remove site, updates and other Barectl changes
  that reload systemd, and back-to-back changes stay inside systemd's start limit. Site
  PHP masters and proxies are not restarted
  ([runtimes](docs/runtimes.md#restarting-the-runtime-masters-after-a-systemd-reload)).
- Readiness, WordPress password reset, **Verify core files**, WordPress settings and the
  Laravel environment now work on servers with two or more sites. These one-site
  changes read only their own site's Caddy file and keep Site scope.

### Background work and backups

- Editing a Laravel environment brings fenced queue workers that were running back on
  the new environment; workers that were off stay off. A restore step that times out
  reports partly applied, not refused
  ([fencing site changes](docs/automation.md#fencing-site-changes)).
- A fence that stops once it has tried to pause background work reports partly applied,
  with a sentence that points to the site's **Scheduled tasks** or **Queue workers**. A
  fence that stops before its first pause, or whose paused work does not drain in time,
  still refuses ([fencing site changes](docs/automation.md#fencing-site-changes)).
- A full backup whose pause stopped partway shows **Not saved** in Jobs and **The backup
  did not run.** in the site's Backups section, and is never offered as a recovery point,
  including on Laravel deploy
  ([when a full capture stops](docs/backups.md#when-a-full-capture-stops)).

## 1.2.0 - 2026-11-18

Barectl adds a local CLI for the existing Refresh server workflow and improves
collection and WordPress cron handover. See the [release qualification](docs/v1.2.0-qualification.md)
and [CLI guide](docs/cli.md).

### Refresh server

- Submit a refresh and read its status from the controller host with the `barectl` CLI.
  Dashboard and CLI requests share the same operation, worker, permission checks and
  stored progress. Status reports the requested attempt; a retained snapshot from an
  earlier connection is marked historical, never current inventory. See the
  [CLI guide](docs/cli.md) for authentication, JSON outcomes and exit codes.
- Read eleven fixed hosting-panel paths in one SSH call, with missing, hidden and unknown
  classifications preserved. On one disposable Ubuntu server, the controlled
  25 ms-delay comparison reduced panel reads from 24 to 1 and the software-stage median
  from 6.8837 s to 5.4661 s. These are collection measurements, not full-refresh or
  live-server timings ([measurement](notes/performance-panel-checks.md)).

### Native recovery and development checks

- WordPress cron On and Off changes now reload the site's serving PHP master and verify
  a new completed configuration load before handover. Off preserves an existing server
  task until verification. A proven pre-write refusal and an uncertain post-effect
  failure keep distinct outcomes with recovery instructions
  ([scheduled tasks](docs/automation.md#turning-wordpress-server-cron-on-and-off)).
- The application contract guard accepts documented additive commands while retaining
  released shapes, history and native contract version 2. The pinned cloud-image VM
  downloader handles its corrected source without expanding provider qualification.
  A cited subset of coding standards is included in the development documentation.

## 1.1.0 - 2026-11-15

Dashboard control for journald log retention, with a reviewed server-wide change and
native reconstruction, plus faster discovery and controller queries. See the
[release qualification](docs/v1.1.0-qualification.md),
[journal retention setting](docs/logs.md#retention) and
[upgrade guide](docs/upgrade.md#mixed-controller-versions).

### Server settings

- Set journald log retention from **Server Settings > Server logs**: one reviewed Shared
  change writes a disk cap (`SystemMaxUse`) and maximum age (`MaxRetentionSec`) together,
  restarts journald and verifies both effective values. Discovery reports Not configured,
  Managed or Outside supported settings, and Barectl never deletes logs or runs
  `journalctl --vacuum-*`. The native contract moves to version 2; upgrade every controller
  before applying any 1.1.0 change ([ADR 0044](docs/adr/0044-own-journald-log-retention-in-a-separate-drop-in.md),
  [upgrade guide](docs/upgrade.md#mixed-controller-versions)).

### Upgrade compatibility

- Controller database migration from 0.4.x and 1.0.x remains supported, but native
  admission is separate: a retained explicit contract-1 result makes 1.1.0 report
  Outside supported settings and refuse changes. There is no in-app result migration
  or override. Review the [mixed-controller and retained-history limits](docs/upgrade.md#mixed-controller-versions)
  before upgrading an active 1.0.1 installation.

### Performance and navigation

- Read the log catalogue with one consistent query selection and batch snapshot integrity
  writes. The benchmark reports include small and large workloads:
  [log catalogue](notes/performance-log-catalogue.md),
  [snapshot writes](notes/performance-refresh-server.md).
- Combine required-tool lookups, each fixed root read's fresh identity and exact sudo
  authorization, and the one Nix binary presence/ancestor probe into fewer SSH calls.
  Read permissions and observation classifications are preserved. Controlled comparisons
  and the separate registered-server measurement are recorded in
  [tool lookups](notes/performance-installed-software.md),
  [security and backups](notes/performance-security-backups.md) and
  [the Nix binary probe](notes/performance-nix-binary-probe.md).
- Avoid stale-operation recovery writes when no operation is old enough to need recovery.
- Scroll server section navigation to the document top.

## 1.0.1 - 2026-11-13

Dashboard improvements, a refreshed runtime catalog, and shared development setup.
See the [release qualification](docs/v1.0.1-qualification.md) and [upgrade guide](docs/upgrade.md).

### Dashboard

- Servers open on **Sites**. Each server page shows its address and last checked details, with a **Refresh server** action. Edit saved connections from the server list.
- Find connection checks and changes across servers in **Activity**, with a filter for individual servers.
- Change your password in **Settings > Your account**. Settings also shows approved SSH keys, instructions for starting the worker, and the software Barectl offers.
- Updated navigation, table spacing, and alert styling for narrow screens.
- Server details use a compact right column on desktop and remain fully visible above
  the server sections on smaller screens.
- Connection checks show their progress. Upgrade the controller database with
  `python manage.py barectl_upgrade` before restarting the dashboard and worker
  ([upgrade guide](docs/upgrade.md)).

### Runtime catalog

- Refresh the catalog from the pinned NixOS 26.05 channel, including PHP 8.4.27 and
  8.5.12, Node.js 22.23.4 and 24.22.1, and HAProxy 3.3.17. Earlier builds remain
  recognized. Installing this release does not update a managed server; apply catalog
  updates through the dashboard's existing review workflow
  ([#546](https://github.com/rajandangi/barectl/pull/546)).

### Development setup

- Keep project instructions, skills, provider profiles and the eval runner in `.ai/`.
  `uv run python .ai/cli.py setup` prepares the supported provider layouts through relative
  symlinks, preserves local settings and refuses conflicting paths. Checks include the
  shared sources, and the existing `python -m evals.runner` command remains available.

## 1.0.0 - 2026-11-09

Barectl 1.0 is a compatibility and proof release, not a feature release. A 0.4.x
installation upgrades in place: the local database, saved connections, servers, settings,
permissions and operation history are kept. **v0.3.0 and earlier are not upgradeable**;
their database and Nginx, Certbot and APT-PHP stack were replaced, so start a new
installation and discover the servers again. The tested revisions, environments and every
unqualified case are in the [qualification record](docs/v1.0-qualification.md).

Upgrade with the [upgrade guide](docs/upgrade.md): stop the worker, back up the database and
`.env`, install 1.0, run `python manage.py barectl_upgrade`, restart the worker, and check
every server. The command refuses a pre-0.4.0 database, active work or a live worker, writes
a timestamped backup, migrates, and queues a fresh discovery for every saved server.

### Stable native contract

- The contract is versioned at **1** and published in [native contracts](docs/contracts.md).
  It freezes the site convention, server foundation, backup layout, `barectl-result` line and
  reason vocabulary, and the permission, URL, command and environment surface. A changed
  shape requires a new contract version with a migration or dual-read and a deprecation
  window; the fast contract test and `contract/history.json` enforce it.
- Every change result line carries `"contract": 1`. Discovery records the version from the
  retained line and reports **Outside supported settings** when it cannot recognize it; every
  change card is withheld and a direct prepare is refused. Discovery stays read-only and
  writes no version marker on a server.
- A server built by the v0.4.0 release is discovered by 1.0 as the target stack and accepts
  an ordinary change without a server-side edit (the `V040` native fixture).

### Recovery guarantees

- [The recovery guarantee matrix](docs/recovery-guarantees.md) lists each covered failure,
  the test that proves it, the operator action and the explicit non-promise.
- New native abrupt-termination cases cover a worker killed after review before dispatch,
  a worker killed after dispatch, a server stopped during a body, and a reboot during a
  paused full capture. They prove the result class, no replay and the single recovery action.
- A review is not a transaction: there is no automatic rollback or replay, and no RPO/RTO is
  promised beyond the measured restore scenarios.

### Phase E close

- Journald log-retention settings are deferred from Phase E and 1.0 to 1.1 by
  [ADR 0043](docs/adr/0043-defer-log-retention-settings-to-1-1.md); Phase E is complete
  without them.
- The [1.0 low-resource result](docs/v1.0-low-resource.md) records 1, 2 and 4 GiB
  memory-capped containers for memory and disk. The 1 GiB cgroup headroom is a recorded miss
  against the provisional 900 MiB threshold, with its next action; the 2 and 4 GiB classes
  meet it. No real small host was measured.

## 0.4.0 - 2026-11-08

Barectl 0.4.0 replaces the Nginx, Certbot and APT PHP stack with the [target stack](docs/target-architecture.md): Caddy, Nix-supplied runtimes, and a private HAProxy process and PHP-FPM master per site. It completes Phases A to D and the Security and Server Jobs parts of Phase E; journald log-retention settings are deferred from 1.0 to 1.1 ([ADR 0043](docs/adr/0043-defer-log-retention-settings-to-1-1.md)). Servers set up by earlier builds are read as Not manageable, and the local database must be rebuilt because earlier migrations are not kept.

### Dashboard

- One preparation gate decides whether every change card is offered and whether its POST may queue, from the same stored facts: host standing and freshness, active change work, the caller's permissions, the site's shape and the card's own requirement. A withheld card names the single most actionable reason, and the POST refuses with the same sentence. A log read, cache reading or backup check no longer withholds an unrelated change; a running or failed connection check withholds with the freshness reason; partly applied, not-following, gated or paused and unreadable-evidence states now behave the same on every card, including log rotation, the backup schedule and the cache client. The gate is an admission hint only: the review, the native mutation lock, fresh revalidation and the worker's permission check still decide whether a change runs ([#507](https://github.com/rajandangi/barectl/issues/507)).

### Security (Phase E)

- **Check for updates** refreshes Ubuntu's own package lists as one change under the shared mutation lock, so the Security section's list age and waiting updates are current without installing anything. **Install updates** installs security updates only, or all installable updates, by extending the exact APT transaction of ADR 0024: the confirm screen names every package at its candidate version and every new dependency, discloses the services Ubuntu may restart and the sites they serve, and refuses removals, downgrades, holds, phased candidates, unfinished package states and modified conffiles with a reason. The run verifies installed versions, the package database, the foundation's units and each site's readiness, then discovery shows the versions and any restart needed. The native scenario installs the snapshot's release-pocket OpenSSL and upgrades it, and proves a stale review, an unreviewed dependency, a hold placed after review and a modified conffile refuse before dpkg changes anything ([security](docs/security.md#ubuntu-updates), [#304](https://github.com/rajandangi/barectl/issues/304)).
- Fix the Security check's package-list age: the read reports the newest index time and the projection now turns it into an age, so the section shows how long ago the lists were refreshed instead of a date far in the past. A candidate published by both `-updates` and `-security` is counted as a security update.

### Agent environment

- Every native run takes one host-wide lock inside the runner itself, so the orchestrator, an implementer proving a single item, and the full build wait for the lane owner instead of contending into false failures; `build.sh` holds that lock once for its side-by-side stages. Every item time in `disposable/shard_times.json` now names the run it came from and a placeholder fails the fast gate, which also predicts each hosted shard's stop against the target so budget growth shows up before a phase's last ticket. A mistyped scenario label is named with a suggestion and the `--list` command instead of a Django loader error. Fixtures under any `fixtures/` directory must be recorded from a real server, and a fixture that writes through the container as root cleans up through the container.
- A transcript recording pass keeps going past a failed state and names the states it could not record, so `scripts/record-all-transcripts.sh --from <state>` resumes instead of repeating the states that already passed; `--only <state>` records one state without writing the source manifest ([recorded transcripts](docs/quality.md#recorded-transcripts)).

### Protection (Phase D)

- Qualify Phase D on a real server and record the evidence: the tested revision, the restic 0.18.1 and MariaDB 11.8 supply, the measured scenario and build times, the local S3-compatible provider fixture, and every named gate. The safe failures are proved in the same shared native suite: a dump failure leaves no recovery point, a server short of the reserved free space refuses the capture and deletes nothing, and a capture killed after the pause stays gated with one sentence and one **Reopen site** action. The backup native items start from the prepared server snapshot instead of repeating the APT refresh and the database engine install, and the record names the build's remaining target miss with its next action ([qualification record](docs/phase-d-qualification.md), [#410](https://github.com/rajandangi/barectl/issues/410)).

- **Export** a recovery point to this computer for local development. It is one reviewed change that declares the **site data leaves the server** effect, so it needs Shared consent and a Site operator cannot apply it. The server restores the point into private staging, leaves out WordPress's private configuration and Laravel's `.env` and cached configuration, and builds a bounded tar archive plus the database dump. The worker moves both through the same SSH connection in bounded reads to private controller staging; the Backups section serves them as authenticated, no-store downloads that expire after 30 minutes and are removed on download, expiry or cancellation. Nothing is a public URL or a database blob ([backups](docs/backups.md#export), [#409](https://github.com/rajandangi/barectl/issues/409)).

- **Back up now** offers **Full site**: one reviewed change pauses the site behind its maintenance page, fences its background work, drains its private admission and FPM workers, copies the database stream and the site's files as two snapshots under one point and time, tags them complete only after both are verified present, then reopens the site. The review names what is paused and excluded, and its consent follows the Caddy reload (Site for the only site, Shared otherwise). A site without a database copies files only. A half point is reported as incomplete and is never restorable. A shortage of free space refuses the capture without deleting anything. A capture killed after the pause, or interrupted by a reboot, stays paused with one sentence and one **Reopen site** action that removes the page but leaves background work for the operator's own Scheduled tasks or Queue workers review ([backups](docs/backups.md), [native recovery](docs/recovery.md#after-a-change-stopped-partway), [#399](https://github.com/rajandangi/barectl/issues/399)).

### Target stack (Phase A)

- Add a server from the dashboard with a saved connection: address, SSH user, port and this computer's SSH agent or an approved key file. An unknown host key is trusted only when it matches the fingerprint the operator pastes from the provider ([saved server connections](docs/saved-server-connections.md)).
- Every discovery judges the host's standing: Fresh host, Incomplete foundation, Target stack or Not manageable, with named reasons ([setting up a server](docs/bootstrap.md#host-standing)).
- **Set up server** installs the pinned multi-user Nix, Caddy and the foundation's tools from the runtime catalog lock, and persistent journald, as one reviewed native run ([setting up a server](docs/bootstrap.md)).
- Add PHP 8.4, PHP 8.5, Node.js 22 and Node.js 24 runtimes from the catalog, and set the server's default `php`, `composer`, `wp`, `node`, `npm` and `npx` ([runtimes](docs/runtimes.md), [server defaults](docs/runtime-defaults.md)).
- Create plain PHP sites over HTTP, each with its own account, PHP-FPM master, private HAProxy admission and Caddy site file; switch a site's PHP runtime without dropped requests, and select its Node runtime ([creating a PHP site](docs/sites.md), [site convention](docs/site-conventions.md)).
- One change engine prepares, reviews, applies, verifies and reconciles every change, with consent derived from the change's effects ([ADR 0035](docs/adr/0035-one-change-engine-with-effect-derived-consent.md)).
- A fresh controller reconstructs the foundation, runtimes, defaults and sites from the server alone.
- A snapshot-based offline native test harness with a five-minute target and a 15-minute limit ([test time budget](docs/quality.md#test-time-budget)).
- Admit changes on a real Ubuntu 26.04 host: the update check watches only `apt-daily.service` and `apt-daily-upgrade.service`, so the unattended-upgrades shutdown helper that runs for the host's whole uptime is no longer read as update work and no longer refuses every change forever. The native L0 and L0-standing images carry the 26.04 cloud image's default unattended-upgrades, ufw, needrestart and update-notifier-common packages, and prove the host-standing judgment, an admitted change and a refused unexpected apt-daily control group on them ([#411](https://github.com/rajandangi/barectl/issues/411)).

### PHP sites (Phase B)

- Serve every new site over HTTPS with a certificate Caddy issues and renews, and show its state on the site page: Issued with its expiry, Waiting for DNS and issuance, Failing with Caddy's reason, Renewal due, or Not used for an HTTP-only site. An HTTP-only site is a create-form option; HTTP requests redirect to HTTPS while ACME challenges keep answering, unknown host names get 404 on HTTP and are refused on HTTPS, the public listeners stay SSH, 80/tcp, 443/tcp and 443/udp, and the review warns without refusing when a name does not resolve to the server. Certificate state comes from Caddy's own stored files and journal, so a fresh controller reconstructs it ([HTTPS](docs/tls.md), [ADR 0027](docs/adr/0027-serve-sites-and-https-with-caddy.md)).
- Set or clear the optional certificate contact email from Server **Settings > HTTPS**. The address is Caddy's global `email` option for certificate authority notices; an empty setting publishes no email line, and creating a site never asks for it. One Shared change rewrites only that line in the main configuration, preserves other global options, validates the candidate with Caddy, reloads it and verifies the running configuration, restoring the previous file on failure. Discovery reads the rendered file, so a fresh controller shows the setting without a Barectl marker ([HTTPS](docs/tls.md#certificate-contact-email)).
- Give a plain PHP site a readiness path on its Runtime page, `/` by default. A change is one Site review; after the identity probe, Barectl requests the path with the site's primary Host and requires an answer below 500 at `/` or exactly 200 at another path. A non-default path is native evidence in the site's Caddy file, so a fresh controller reconstructs it without a Barectl marker ([readiness](docs/sites.md#readiness)).
- Edit a site's bounded PHP-FPM pool settings from its Runtime page: the process manager, its children and spare counts, the idle, slow-request and request timeouts, and the memory, upload and post limits. Values outside the supported bounds are refused at the form and at review; applying rewrites only that site's pool file, validates it, and sends a graceful reload to the site's own master, so running requests finish and no other site's master is touched. A fresh controller reconstructs the values from the pool file alone ([PHP settings](docs/sites.md#php-settings)).
- Install MariaDB 11.8 or PostgreSQL 18 as the server's one database engine from Server **Settings > Database**. The review simulates APT against the server's own sources and names every package at its exact version; the run installs exactly those under the inline `DPkg::Pre-Install-Pkgs` guard, starts and enables the service, and hardens MariaDB to its local socket with no anonymous account or test database ([ADR 0007](docs/adr/0007-admit-exact-package-transactions-with-an-inline-apt-guard.md)). It refuses a foreign or other-version engine and installing the second engine, and removal is refused while the engine holds any database. Git can ride the same transaction. Discovery reconstructs the engine and its version from the server alone ([databases](docs/databases.md)).
- Give a site its own database and principal, both named `s<id>`, over the local socket with no password, from Site **Settings > Database**. The review names the convention's statements, runs them one by one and reports progress; the body proves the binding through the site's own PHP master, and a fresh review finishes only what is missing. The principal holds every privilege on that one database and can dump and re-import it, and a fresh controller reconstructs the binding from the server alone ([ADR 0010](docs/adr/0010-use-local-site-identities-for-database-access.md), [ADR 0013](docs/adr/0013-create-a-database-binding-statement-by-statement.md), [databases](docs/databases.md)).
- Create a Laravel site from the dashboard with its domain, Git repository and branch. One reviewed change builds the site and its database, writes a private `.env` from Laravel's production defaults with a server-generated `APP_KEY`, and — for a private SSH repository — generates an ed25519 deploy key as the site user and trusts the repository host key only by an exact fingerprint match (ADR 0034). Only the deploy key's public half is shown, and it never reaches the controller. A fresh controller reconstructs the site, its repository and branch, its environment key names and the deploy key's public half from the server alone ([creating a Laravel site](docs/sites.md#creating-a-laravel-site), [ADR 0019](docs/adr/0019-deploy-laravel-through-reviewed-native-releases.md), [ADR 0034](docs/adr/0034-trust-a-fresh-host-by-confirming-its-fingerprint.md)).
- Deploy a Laravel site from its **Deployments** section. The review resolves the branch to an exact commit and states the free disk, the retained releases it will remove and whether pending migrations will run; the apply fetches that commit, installs from the committed `composer.lock` with the site's own Composer and PHP, builds Laravel's caches, and switches `current` behind a maintenance page, running pending migrations once and lifting the page only when `/up` answers 200. A failure before the switch leaves the old release serving; a failed migration or boot keeps the gate and reports which release is current, and nothing is retried. The run reloads the site's own PHP-FPM master gracefully after switching `current`, so readiness observes the new release and running requests finish. **Roll back** reactivates a retained release with a review that says schema, data, storage and settings are not reversed, and each deploy keeps `current` plus the newest five releases ([ADR 0019](docs/adr/0019-deploy-laravel-through-reviewed-native-releases.md), [ADR 0040](docs/adr/0040-classify-laravel-release-permissions.md), [deploying](docs/sites.md#deploying-a-laravel-site)).
- Reset a WordPress site's administrator password and verify its core files from its **WordPress** section. The new password is typed on the confirm screen and reaches the server only over the confidential channel; WordPress's own sign-in page must accept it before the run succeeds. Core verification compares the installed files with WordPress.org's official checksums and reports a match, a mismatch and an unavailable checksum service as separate outcomes ([WordPress](docs/wordpress.md#actions), [ADR 0032](docs/adr/0032-keep-secrets-in-private-native-files.md)).
- Edit a Laravel site's Environment and a WordPress site's extra constants from the dashboard. The page lists key names and server-computed digests; Laravel's fixed non-secret keys show their values and every other value is write-only. A save sends only the changed keys over the confidential channel, rewrites only their lines as the site user at 0600, leaves untouched lines byte-identical, rebuilds Laravel's cached configuration when one is in use, and keeps Barectl-owned WordPress names fixed ([settings](docs/settings.md), [ADR 0032](docs/adr/0032-keep-secrets-in-private-native-files.md)).
- Remove a site from its **Settings** section. The review lists the Caddy file, services, PHP-FPM and HAProxy configuration, database and principal, stored certificate, directory and accounts, and states that no backup exists before Phase D. Applying is Destructive consent and requires typing the primary domain; the run gates the site, removes those resources, and verifies that nothing remains while the other sites keep serving. A failure reports partly applied and a fresh review finishes the remainder ([removing a site](docs/sites.md#removing-a-site)).
- Create a WordPress site from the dashboard with its domain, title, administrator username and email. The review asks for the administrator password on its confirm screen and sends it only over the confidential channel; it is never stored. One reviewed change builds the site and its MariaDB binding, verifies the pinned core archive's size and SHA-256, installs it as the site user, writes server-generated salts to a private configuration, keeps the site gated until the home, login and REST pages answer over HTTPS, and reports the core version from native files without running PHP. A fresh review finishes an interrupted install without reinstalling into existing tables. PostgreSQL servers disable the tile with the reason ([WordPress](docs/wordpress.md), [ADR 0017](docs/adr/0017-manage-wordpress-as-a-site-application.md), [ADR 0018](docs/adr/0018-generate-wordpress-secrets-on-the-server.md), [ADR 0032](docs/adr/0032-keep-secrets-in-private-native-files.md)).
- Show **Update available** for PHP, Caddy and HAProxy when a newer catalog build ships, naming the affected sites, and apply it through one Shared review: PHP sites move through the switch-and-drain, Caddy and HAProxy restart only when their own build changes, the previous generation stays until verification, and older generations are collected afterwards. A failed build is refused before any profile changes, and **Revert** restores a PHP profile's previous generation. **Remove** a PHP runtime that no site and no server default selects ([runtimes](docs/runtimes.md), [ADR 0038](docs/adr/0038-drain-site-php-through-private-haproxy.md)).
- Install a missing database engine or PHP version from inside Create site as **Step 1**. A WordPress host with no engine offers MariaDB; a Laravel host offers MariaDB or PostgreSQL; the runtime select lists catalog PHP builds it can install. Each step queues the existing reviewed Add runtime or Install database engine change, and its finished run returns to the create form with the operator's answers kept ([Step 1](docs/sites.md#step-1-a-missing-runtime-or-database-engine)).

### Tooling

- Record every native transcript state in one pass with `scripts/record-all-transcripts.sh`, keep a failed native item's unit, journal and directory state beside its log, and let `BARECTL_BUDGET_STRICT=1 docker/disposable-server/build.sh` fail on a missed time target as well as a limit. A checked-in shared-source digest manifest names stale transcripts; the native runner takes a host-wide lock, so suites serialize on one host; the validator stage runs two lanes and the hosted matrix fourteen; linked worktrees build the production assets during setup, and the implementer brief/handoff shape is recorded in `docs/agents/implementer-brief.md`.

### Automation and cache (Phase C)
- Run a Laravel site's **database queue workers** from Settings with one reviewed definition: up to eight queue names in priority order, one to four processes and a 30 to 900 second job timeout. Start writes `DB_QUEUE_RETRY_AFTER` above the timeout before any process starts and enables boot activation; Stop disables it so an explicit stop survives a reboot; Restart is graceful and lets each process finish its current job. A crash restarts within a five-start limit and a crash loop reads **stopped after repeated crashes** with a Start action that clears it. Start and Restart refuse without a verified current release, recorded migrations, the `jobs` table, PCNTL or with a duplicate worker; Stop is always available. Discovery reconstructs the definition and state from the units alone ([automation](docs/automation.md#laravel-database-queue-workers), [#266](https://github.com/rajandangi/barectl/issues/266)).
- Run a Laravel site's scheduler from Site **Settings > Scheduled tasks**. **Turn on** publishes one root-owned timer and bounded oneshot service in the site's slice, running `artisan schedule:run` every minute as the site account from its current release and selected PHP; **Turn off** stops and removes them, and **Run now** starts one run and waits for its result. Every run is limited to one hour with the whole process group stopped at that limit, has no catch-up after downtime and never overlaps the next tick. Turning on and Run now need a verified ungated Deploy or Roll back outcome with no pending migrations, a hand-made crontab or Supervisor scheduler blocks turning on, and turning off is always available. Discovery reconstructs the scheduler and distinguishes a skipped tick and a timed-out run from success ([automation](docs/automation.md#turning-the-laravel-scheduler-on-and-off-and-run-now), [#265](https://github.com/rajandangi/barectl/issues/265)).
- Settle the object cache's PHP client as phpredis from the runtime catalog. The lock gains the packaged `redis` extension for PHP 8.4 and 8.5 (`php84_redis`, `php85_redis`) as supply, never as a runtime an operator adds; a site loads it from its locked store path through its own pool and `bin/php`/`composer`/`wp` wrappers, and enabling or disabling it is a Site review that restarts only that site's master ([PHP extensions](docs/runtimes.md#php-extensions), [#390](https://github.com/rajandangi/barectl/issues/390)).
- Point a Laravel site's cache store at its own Valkey instance from **Settings > Object cache**. The change writes `CACHE_STORE=redis`, `REDIS_HOST` and `REDIS_PORT=0` through the Edit settings environment path, rebuilds Laravel's cached configuration and gracefully restarts the site's running workers. The three keys are Barectl-managed and read-only in Environment while they name the site's private cache, and their values stay on the server. Turning off restores the recorded previous store, rebuilds the configuration and restarts workers before the instance stops; a controller without that record refuses to guess, while a gated or partly deployed site can always disconnect. Discovery recognizes the `.env` wiring from digests and reconstructs the state on a fresh controller ([object cache](docs/object-cache.md#laravel-wiring-and-ordering), [#393](https://github.com/rajandangi/barectl/issues/393)).
- Read a site's **Logs** on request: Visits, PHP errors, slow PHP requests, the application log and a WordPress debug log, each as a bounded page of at most 500 lines and 256 KiB with older pages, a search term and a time range; opening the section contacts nothing. Secret values from the site's private environment or WordPress constants are replaced on the server first, access lines show time, method, path, status and duration with the raw line one click away, and a page is kept only 24 hours or until the next read. Reading needs the new view-evidence permission; a Viewer sees the explanation instead. Barectl writes one root-owned rotation file per site for the logs it creates (daily or 20 MiB, five compressed files, 14 days) on every create path, and offers a reviewed **Set up log rotation** repair when it is missing or edited outside the supported shape ([logs](docs/logs.md), [#389](https://github.com/rajandangi/barectl/issues/389)).
- Add **Scheduled tasks**, **Queue workers** and **Object cache** to a site's **Logs**, read from the journal of the units their own conventions name: the WordPress `wpcron` or Laravel `schedule` unit, every installed `queue1`…`queueN` worker in process order, and the site's packaged `valkey-server@<identifier>` instance. Each source keeps the same 500-line and 256 KiB bounds, server-side secret replacement and controller second pass as the file logs, continues older pages by cursor, and offers a live panel that polls `--after-cursor` only while it is visible, appends without moving focus and announces new lines through the Logs status region. A source whose unit is not installed reads as **not configured**, distinct from an empty, missing or unreadable log, and Barectl never classifies an outcome from these lines ([logs](docs/logs.md#live-view), [#397](https://github.com/rajandangi/barectl/issues/397)).
- Install Valkey from Server **Settings > Object cache (Valkey)** as one reviewed APT transaction that names the package, its exact version and APT's download size. The run installs exactly those packages under the inline `DPkg::Pre-Install-Pkgs` guard, stops and masks the distribution's shared `valkey-server.service` so nothing listens on TCP 6379, and restarts the running PHP masters and site proxies so a package transaction's `daemon-reload` leaves them verifiable (#428). It is Shared consent, so a Site operator is refused in the page and on a direct POST; an installed and masked Valkey proposes no changes, and discovery reconstructs the package, version and masked unit from the server alone ([object cache](docs/object-cache.md)).

- Turn on a WordPress site's **Settings > Object cache** for that site alone. One Site review creates the packaged `valkey-server@<identifier>.service` with a root-owned drop-in and configuration, running as the site account over a private `0600` Unix socket with no TCP, password or persistence, `allkeys-lru` and a reviewed memory limit; writes the reserved `WP_REDIS_SCHEME`, `WP_REDIS_PATH` and `WP_REDIS_PREFIX` constants; installs the pinned Redis Object Cache plugin from its checked archive and enables its drop-in; and proves the plugin reports Connected through phpredis. Another site's account can neither open the socket nor read the configuration, and the cache refuses administrative commands while ordinary flushes work. Turning it off disables the drop-in and clears the constants before stopping and removing the instance. The site screen offers **Install Valkey** first and refuses with a reason when Valkey, WordPress or the site's PHP client is missing. Overview shows one cache line, and **Check the cache** reads used memory against the limit, evictions and connected clients on demand through the worker, keeping nothing beyond the request. Discovery reconstructs the instance, its wiring and a supported in-bounds memory edit; a changed `User`, `ExecStart` or socket is reported once and blocks turning it on. Site removal removes the cache with the site ([object cache](docs/object-cache.md#a-sites-own-cache-implemented-392-and-393), [#392](https://github.com/rajandangi/barectl/issues/392)).
- Pause a site's background work around every change that alters its code, schema, runtime, settings or files, and start exactly the reviewed work again only after the change verifies. The review records the plan once; the body runtime-masks each timer and service, stops the slice and proves it empty within a budget derived from the units' own stop budgets, and removes boot activation while a maintenance gate is up so a reboot cannot bypass the fence. A unit added, removed or enabled since the review refuses the change with nothing done, and turning work back on is the ordinary Scheduled tasks or Queue workers review, which asks rather than guessing ([automation](docs/automation.md#fencing-site-changes), [ADR 0036](docs/adr/0036-run-site-automation-in-per-site-slices-without-the-global-lock.md), [#395](https://github.com/rajandangi/barectl/issues/395)).
- Qualify Phase C and add the scheduled breadth job: a userspace reboot with no controller, a maintenance gate kept off across that boot, a scheduler tick longer than a calendar minute, and the memory of a cache instance and its workers inside 1, 2 and 4 GiB memory cgroups. The job is never a required check and adds no time to a merge build ([qualification record](docs/phase-c-qualification.md), [test time budget](docs/quality.md#the-scheduled-breadth-job), [#398](https://github.com/rajandangi/barectl/issues/398)).

### Removed

- The Nginx, Certbot, APT PHP, third-party PHP source, database, TLS and WordPress workflows, their discovery and their native suites, deleted at the Phase A exit ([#341](https://github.com/rajandangi/barectl/issues/341)); Phase B builds the HTTPS, database, WordPress and Laravel workflows on the target stack. Servers set up by earlier builds are reported as Not manageable.
- Ubuntu 24.04 support: a server on Ubuntu 24.04 is reported as an unsupported release ([#345](https://github.com/rajandangi/barectl/issues/345)).
- Earlier database migrations: rebuild the local database with `migrate` on an empty database.

## 0.3.0 - 2026-10-04

- Install a site's certificate through one **Create and Install** request with its discovered domain names and contact email. The worker prepares and verifies the challenge route, guarded renewal setup, production order and HTTPS activation automatically. There is no separate agreement checkbox; the request authorizes noninteractive registration. Unknown outcomes pause for Check outcome on the original run, failures stop without replay, and individual plans remain under Advanced TLS diagnostics ([ADR 0014](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/adr/0014-install-site-certificates-with-one-operator-action.md)).

### TLS

- Activate HTTPS for a site with two exact reviewed Nginx candidates ([TLS](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/tls.md#activation)): first the HTTPS server block with HTTP and the challenge route unchanged, then the HTTP redirect to the literal canonical name while preserving the challenge route; no HSTS. The run publishes the shared default TLS rejection server `/etc/nginx/conf.d/tls-default-reject.conf` (IPv4 and IPv6 443 `default_server`, `ssl_reject_handshake on`), keeps the site file's preimage, requires `nginx -t` before every reload, and verifies the certificate actually served for each name, the redirect, the challenge route, that an unknown name receives no certificate and that a Host different from a valid SNI is not served the site. A refused first candidate is restored; a failed redirect leaves the verified HTTPS state, and every stop has its boundary and recovery.
- Order one production certificate for a site ([TLS](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/tls.md#issuance)): the review reads the allowlisted production authority, the operator's contact address and the order request's authorization of noninteractive terms handling, the exact names, the existing lineage and account state (a matching lineage is a plan without changes; other names or another account contact are refused), and repeats the readiness reads fresh. Applying needs `tls.issue_certificate` and runs one `certonly` into Certbot's ordinary lineage under the shared mutation lock, rechecking the site, renewal setup, readiness and lineage digests inside the unit before Certbot runs, and classifying the order's DNS, CAA, rate-limit and account boundaries. Verification records the certificate's names, validity, serial, SHA-256 DER fingerprint, key identity and renewal configuration; a lost answer is checked from the unit alone and the order is never submitted twice.
- Reconstruct activated sites from the server ([site certificate observations](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/ssh-connections.md)): discovery recognizes the four convention site forms, records the Nginx certificate references and the site's stage, reads the public certificate's names, issuer, validity and fingerprint and the certificate served per name over 127.0.0.1 (never private-key bytes), and observes `certbot` and `certbot.timer`. Root-only evidence is named inaccessible, never absent, and a mismatch between the certificate on disk and the one served is visible without being an error.
- The site convention's revision 3 adds the HTTPS and redirect forms and the shared default rejection server ([TLS convention](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/site-conventions.md#https-activation)); site admission recognizes a challenged site as owning its webroot across both activated forms.
- Order a staging certificate to demonstrate the public path ([TLS](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/tls.md#staging)). The staging order repeats the readiness reads fresh, requires the site to be exactly the convention's and the guarded Certbot at its qualified version, and records the operator's contact address and the order request's authorization of noninteractive terms handling. A reviewed staging review proposes one `certonly` order against the allowlisted staging authority through the site's challenge webroot, into isolated configuration, work and log directories (`/etc/letsencrypt-staging/<id>` and siblings); the staged certificate's subject, dates and names are the time-stamped evidence, Nginx never references them, and no production state is read or written. A lost answer is reconciled without ordering twice. The order's exits name DNS/routing, CAA, rate-limit, account and other failures; a lineage for other names is never adopted.
- Review the external prerequisites of a site's TLS with a read-only readiness review ([TLS](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/tls.md#readiness)): for a complete convention site with its challenge route, fresh DNS answers from the server's own resolver, the server's own global addresses, its NTP-synchronized clock and the authority directory's answer over every family the names publish. A proxy or CDN in front of the site, an AAAA record without a working IPv6 path, CAA that names another authority, an unreachable directory or an unsynchronized clock refuses the review.
- Review and apply Certbot renewal setup ([TLS](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/tls.md#certbot-renewal-setup), [ADR 0013](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/adr/0013-inhibit-certbot-renewal-until-the-guard-is-verified.md)). The plan reviews the distribution's Certbot (2.9.0 on 24.04, 4.0.0 on 26.04) exactly as a package profile and adds the runtime inhibition, three renewal files with their complete bytes and the timer's enablement, and shows renewal's current state read-only. Installation or repair is refused while Certbot has accounts, lineages or hooks, or while other certificate automation exists, which Barectl never disables. A fully satisfied guarded setup is inspected without changes after issuance; its native renewal configuration must still meet the supported convention. One native unit masks the timer and service at runtime, installs the reviewed transaction, publishes the wrapper, deploy hook and drop-in, requires systemd to load exactly that override, and only then enables the packaged timer. The wrapper takes the mutation lock with the apply payloads' own steps, skips while a Barectl run has processes, renews with `--no-directory-hooks` and one deploy hook that validates Nginx before reloading, and fails with 80 when a renewed certificate is not the one served. No certificate is ordered.
- Refuse every apply run, cleanup and site run with exit 25, before any change, while Certbot's packaged renewal service `certbot.service` has processes, including one that outlived its main process, and keep an unknown outcome reconciling until it ends ([ADR 0006](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/adr/0006-use-native-bootstrap-execution.md#payload)). The closure probe prints a fifth line for it. Controllers without this check must be upgraded or stopped before renewal is set up.
- Review and apply a site's HTTP-01 challenge route ([TLS](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/tls.md)), with its own `tls.view_tlsplan`, `tls.prepare_tlsplan` and `tls.apply_tlsplan` permissions in a **TLS plans** section. For a complete convention site, one native unit keeps the site file's preimage root-only in `/var/backups/nginx`, creates the webroot `/var/lib/letsencrypt/<id>`, renames the reviewed replacement over the site file only while it still has the reviewed bytes, restores the preimage when `nginx -t` refuses it, reloads Nginx and proves the route with a temporary probe; each later stop is recorded with its boundary. The site convention's revision 2 recognizes the route in site admission and discovery, which reports the webroot as a resource, so a site with its route stays satisfied and never blocks another site. No certificate is ordered.

### PHP sites

- Keep a request's database reads from waiting behind the worker's writes: the SQLite database now uses the write-ahead log, and the busy timeout is 30 seconds, so the worker and concurrent requests queue behind each other instead of failing with "database is locked" ([state and discovery](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/architecture.md#state-and-discovery)).
- Give a complete convention site its own PostgreSQL database in the release default's `main` cluster ([database bindings](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/databases.md#database-bindings)), with the same review, boundaries and proof as MariaDB. The role authenticates by peer through the distribution's `pg_hba.conf` rule and has no password, memberships or powers; its database is created from `template0` with `template1`'s reviewed libc locale, and PUBLIC's `CONNECT` and `TEMPORARY` and its rights on the public schema are revoked (exit 60 when the schema's revoke fails). Each plan's catalog read covers the other engine, so a site keeps one binding and never switches engines.
- Give a complete convention site its own MariaDB database ([database bindings](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/databases.md#database-bindings)). The review requires the established engine and PHP driver, reads the catalog under the site's name and admits only its absence, or no changes for the convention's exact rows; partial, custom and other-engine bindings are refused with what exists. The run revalidates the site, engine, driver and catalog under the lock, proves through the site's pool that PHP runs as the site user with the driver, then creates the unix_socket principal, the utf8mb4 database and its exact grant, each in its own client invocation without conditional statements, compares the catalog with the predicted result, and proves through the pool that the site uses its database and is refused others, administration and password-less TCP ([ADR 0013](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/adr/0013-create-a-database-binding-statement-by-statement.md)). Each boundary has its exit status and recovery; nothing is dropped, resumed or retried. A privileged, read-only catalog inspection reads every binding when discovery cannot, without updating it.
- Review and apply the release's PHP driver for MariaDB or PostgreSQL ([site databases](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/databases.md#php-database-drivers)), with their own `databases` permissions and a **Database plans** section. The exact package transaction installs `php<version>-mysql` or `php<version>-pgsql` at the installed PHP's version, never upgrading PHP, and refuses when no source offers it; the review judges the PHP-FPM tree by the site grammar, lists every pool the reload restarts and invalidates earlier site and database plans. After `php-fpm -t` the run reloads PHP-FPM and waits for every pool's socket (exit 26 when that fails), and verification checks the modules' links, `php-fpm -m` and every socket. The stock PHP profile still refuses a tree with site pools.
- Reconstruct each site's database binding from MariaDB's and PostgreSQL's catalogs ([site database observations](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/ssh-connections.md#site-database-observations)). A root SSH identity reads, without a password or any write, every account, role, database, grant, ACL and `pg_hba.conf` rule under the site's principal name `s<id>`; a satisfied binding matches the [database convention](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/site-conventions.md#database-convention), and partial bindings name their missing statements while custom ones name each difference. Other identities, including ones with sudo, see catalogs as inaccessible, since discovery never escalates; a name in both engines is unsupported, and another account's grant that reaches the name is named and stops the binding from matching. No authentication string, hash or `pg_hba.conf` option is read, and the PostgreSQL profile's readiness check now reads only whether a rule has options or an error. Site admission now also refuses a PHP `conf.d` link that names no present, unmodified distribution module file.
- Reconstruct PHP sites that follow the [native site convention](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/site-conventions.md) from native evidence alone ([site observations](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/ssh-connections.md#site-observations)). Discovery follows each candidate's enabled Nginx file to its root and FastCGI socket, the one pool listening on it, the site user's account, password lock where the shadow database is readable, and each path's and parent directory's owner, group and mode, with the SSH user's own permissions. Every resource has its own observed, absent, inaccessible or unsupported outcome, and broken sockets, missing accounts, shared names, roots, sockets or identities, other pools on the socket, a site that would be the default server, and unknown includes in site files, `nginx.conf` or `php-fpm.conf` leave a site incomplete. A new **Sites** section shows them only to accounts with the `discovery.view_siteobservation` permission. The convention's exact Nginx and pool files are documented, including `include fastcgi.conf;` as its one FastCGI include.
- Apply reviewed site plans ([creating a PHP site](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/sites.md)), with `sites.apply_siteplan` checked at request, at dispatch and for closing an unknown outcome. One native unit under the mutation lock rechecks the reviewed site digest, creates the account with `useradd` and binds its IDs, creates the directories, and publishes each file by staging it beside its destination and linking it into place only while the destination is absent, so nothing is replaced ([ADR 0012](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/adr/0012-publish-site-files-without-replacing-them.md)). It validates the pool and the site before each reload, withdraws only a rejected pool or link it just published, checks Host routing and the PHP identity through a temporary probe, and removes the probe before success. Each stop after the first change is recorded as partly applied with its boundary and ordinary-administration recovery; nothing is removed, resumed or adopted. The worker verifies the site with fresh reads, keeps the reviewed files, directories and account in the run's audit after registration removal, and queues discovery, which finds the site complete.
- Review creating an HTTP PHP site ([reviewing a PHP site](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/sites.md)). A **Site plans** section takes a site identifier and 1 to 10 DNS names of at most 46 characters, and a worker preparation reads the server as root or through noninteractive sudo without writing anything. The plan shows every generated file's complete bytes, the directories, the `useradd` account and its allocation policy, the reloads, routing, the temporary serving probe and the isolation limits, or refuses unsupported layouts, collisions, partial sites and missing or changed evidence; a site that already matches is a plan without changes. Site plans have their own view, prepare and apply permissions, and applying them is not offered. The Nginx and PHP bootstrap profiles still refuse a tree that holds a site.

### Reviewed bootstrap

- Bootstrap the release's default PostgreSQL major and its `main` cluster through exact package review, independently of any site ([PostgreSQL](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/bootstrap.md#postgresql)): PostgreSQL 16 on Ubuntu 24.04 and 18 on Ubuntu 26.04, from `main`. Readiness is the cluster's own unit running, never the umbrella unit's active (exited) state, and a fixed read-only check as `postgres` through the local socket whose exact output shows the distribution's data directory, listeners, password encryption, password-less `postgres` role and `pg_hba.conf` rules; preparation runs it with root or listed sudo authorization, and every run ends with it. Settings pg_createcluster writes from the server's locale are left out of the configuration comparison, which uses `pg_conftool` instead of the generated file's digest. The check also refuses settings from `ALTER SYSTEM` or other files, changes waiting for a restart and configuration not yet reloaded. A stopped or partly created cluster is refused, never started. Other majors, extra clusters, remnants, a server package from another archive, custom configuration, authentication and listeners are refused without adoption or migration.
- Bootstrap the release's MariaDB server through exact package review, independently of any site ([MariaDB](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/bootstrap.md#mariadb)): MariaDB 10.11 from `main` and `universe` on Ubuntu 24.04 and 11.8 from `main` on Ubuntu 26.04. Readiness is proven by one fixed read-only check as root through the local socket, without a password or option files, whose exact output shows `root@localhost` authenticated only by `unix_socket` and no anonymous or remote root account: preparation runs it with root or listed sudo authorization, and an established engine is a plan without changes only when it holds; every run ends with it. Verification also requires the running distribution unit, the initialized data directory, a listener on `127.0.0.1` only, the distribution's `my.cnf` alternative and `mariadbd --print-defaults` options, and no `/etc/my.cnf`. Other database servers' packages, unaccounted data directories and remnants, custom configuration, authentication and listeners are refused without erasing, migrating or adopting them. Package profiles now require every installed version to come from a component the profile installs from, and PHP installations need the release's `universe` indexes, which part of its closure comes from.

### Qualification

- Disclose a v0.3-only exception for the unpatched development dependency advisory [GHSA-vfj7-8cjw-p6xm](https://github.com/advisories/GHSA-vfj7-8cjw-p6xm), reached through Stylelint and `braces@3.0.3`. The audit remains failing and visible; all other required release checks must pass. See the [qualification record](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/v0.3-qualification.md#final-release-verification).

- Publish [native recovery](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/recovery.md), the inspection-first guide after a partial change: run-page and unit evidence, partial accounts and files, package initialization, partial database DDL, issued-but-unactivated certificates, redirect failure, disk-versus-served certificate mismatch, unknown outcomes and reboots, and what is never promised. The [v0.3 qualification record](https://github.com/rajandangi/barectl/blob/v0.3.0/docs/v0.3-qualification.md#v0-3-journeys-reconstruction-and-native-recovery) records the chained site/database/TLS journey, the fresh-controller reconstruction, the real-reboot timer/lock/sentinel evidence and every remaining limit, including the separately recorded public staging follow-up.

## 0.2.0 - 2026-09-29

First public release. The discovery foundation and reviewed bootstrap ship together. Qualification is limited to the environments and revisions in the [qualification record](https://github.com/rajandangi/barectl/blob/v0.2.0/docs/v0.2-qualification.md), including its [untested cases](https://github.com/rajandangi/barectl/blob/v0.2.0/docs/v0.2-qualification.md#not-qualified).

### Reviewed bootstrap

- Bootstrap hosting providers' Ubuntu 26.04 images ([ADR 0008](https://github.com/rajandangi/barectl/blob/v0.2.0/docs/adr/0008-review-each-ubuntu-release-by-its-own-policy.md#hosting-providers-images)). Authenticated third-party sources may stay configured: the review lists them, a metadata refresh updates them with every other source and fails unless all authenticate, and an installation is refused while any of them offers one of its packages, at any version, or an index is unauthenticated. A Release file without an `Origin`, whose field APT prints as `$(ORIGIN)`, is read as empty, and a repository with a port in its address no longer makes its Release fields unreadable. `ubuntu-helper-virt-hwe`'s pre-install hook is admitted on 26.04, and installations pass `DPkg::Lock::Timeout=0`, so a server's configured lock timeout cannot make them wait. The disposable 26.04 image reproduces these customizations for every suite.
- Support Ubuntu 26.04 LTS for reviewed bootstrap beside Ubuntu 24.04 ([ADR 0008](https://github.com/rajandangi/barectl/blob/v0.2.0/docs/adr/0008-review-each-ubuntu-release-by-its-own-policy.md)). Each release is reviewed by its own policy: its archives only, its qualified APT and systemd series (apt 3.2 and systemd 259 on 26.04), its tested APT hook baseline and its default PHP version. The PHP profile is now **PHP profile (FPM and CLI)** and installs PHP 8.3 on 24.04 and PHP 8.5 on 26.04, as its plan states. sudo-rs, 26.04's default sudo, is supported for the noninteractive checks and dispatch. Any other release is refused after reading only its platform. APT evidence that cannot be read now names the field and repository, or the configuration line, without credentials. The disposable-server tests run for both releases, in parallel locally and in CI, and `docker/vm-server/run-tests.sh` can boot either release's cloud image.
- Bootstrap Ubuntu 24.04 servers with reviewed plans ([bootstrapping a server](https://github.com/rajandangi/barectl/blob/v0.2.0/docs/bootstrap.md)): the distribution's Nginx, PHP 8.3 FPM and CLI without a web server, an explicit package metadata refresh, and a cleanup of finished runs. Plans are immutable reviews of native evidence with a 15-minute admission deadline; apply runs a transient systemd unit under one native lock shared by every controller and alias, admits only APT's exact reviewed transaction through an inline pre-install guard, verifies postconditions separately from execution, and reconciles lost answers, controller loss and reboots from native evidence without ever submitting a run again.
- Admit the APT hooks that Ubuntu's official 24.04 server cloud image adds through `packagekit`, `appstream` and `snapd`. Before, every plan on that image was refused for unknown hooks. None of them runs before dpkg.
- Qualify v0.2 end to end ([qualification record](https://github.com/rajandangi/barectl/blob/v0.2.0/docs/v0.2-qualification.md)): one operator journey from a clean server through partial failure, recovery, removal and reconstruction by another installation with its own key and database; a Chromium journey against the disposable server; and, opt-in, a real kernel reboot during a PHP installation on Ubuntu's cloud image under QEMU (`docker/vm-server/run-tests.sh`).
- The disposable-server tests print the server's architecture and package revisions, need the production frontend build, and run in CI with Chromium.

### Discovery foundation

These changes were developed under the unreleased 0.0.1 version; there was no separate 0.0.1 release.

- Add Django authentication and server inventory.
- Protect inventory access with Django permissions.
- Add environment-based configuration, CI, and project documentation.
- Record the discovery-first roadmap before remote operations were implemented.
- Restyle sign-in and the Servers page with a Barectl USWDS theme, the approved palette and self-hosted Inter.
- Build frontend assets with Vite and serve them through Django's static files using the Vite manifest.
- Add HTMX 4 server search with fragment updates, CSRF headers and authentication-aware redirects.
- Add Playwright browser tests against production-built assets.
- Register and edit servers by choosing an SSH alias from the controller's configuration, resolved with paramiko's configuration parser as pyinfra's SSH connector resolves a configuration file. Patterns, `Match` blocks, removed aliases and aliases using settings the connection does not implement are rejected with guidance.
- Verify SSH connections in a durable `db_worker` process after registration or on request. Host keys must already be trusted in the controller's known_hosts; unknown, changed and revoked keys are refused. Authentication uses the controller's key files or SSH agent.
- Show each server's connection state and an operating system snapshot read from os-release, with collection time, provenance and sanitized failures. Discovery attempts and snapshots are stored separately, with one active attempt per server.
- Add architecture, available CPUs, memory and root filesystem capacity to the snapshot, read with `uname -m`, `nproc`, `/proc/meminfo` and `df`. Missing, unrunnable and unsupported observations are shown with warnings, never as zero.
- Observe Nginx site files and PHP-FPM pools during discovery, read with the SSH user's own permissions from the supported Debian and Ubuntu layouts. Only server names, listen addresses, pool names and PHP versions are stored; credentials, secret environment values and configuration dumps are discarded before persistence. Permission denials and unsupported syntax are distinct from absent sites and pools, partial results are preserved, and sites are never linked to pools.
- Name discovery observations after the glossary in `CONTEXT.md` throughout the server page, code and documentation: web-stack components, component observations, Nginx site files and PHP-FPM pools.
- Report observations Barectl could not inspect as unsupported, never absent. A missing inspection command, os-release file or `/proc/meminfo` no longer claims the server lacks an operating system or capacity, and the database refuses absent attributes. Nginx site files and PHP-FPM pools are read only where dpkg shows the component installed, and pools only for installed PHP-FPM versions; configuration left by removed packages is not reported.
- Read Nginx site files and PHP-FPM pools only after confirming that `nginx.conf` and each version's `php-fpm.conf` include the Debian directories, as the stock files do. A missing, unparseable or changed include is reported as unsupported instead of showing configuration the daemon may not load.
- Report each PostgreSQL cluster's systemd unit, such as `postgresql@16-main.service`, after the `postgresql.service` umbrella unit, so a stopped cluster is visible while the umbrella stays `active (exited)`. Clusters are found in postgresql-common's `/etc/postgresql/<version>/<cluster>` layout with the SSH user's own permissions, including clusters systemd has not loaded. An unreadable or incomplete listing is inaccessible or unsupported, never absent, and server-reported names are validated before use.
- Remove servers from the dashboard after confirmation. Only Barectl's local records are deleted, and the database refuses removal during discovery (`docs/ssh-connections.md#server-removal`).
- Remove Django admin. The dashboard is the only operator interface; operator accounts are created with `manage.py createsuperuser` and passwords reset with `manage.py changepassword` on the controller host.
- Add an Activity page listing every recorded discovery attempt across servers, newest first, with each attempt's outcome, recorded and finished times, sanitized failure reasons, the collection time of the snapshot it published and, while that snapshot is the server's current one, its warnings about observations Barectl could not inspect. Each server page gains a discovery history section, and failed or interrupted attempts stay listed beside the earlier snapshot they did not replace.
- Stop a discovery attempt whose commands together run longer than 5 minutes, so a slow healthy server fails with an explanation instead of being recovered as interrupted after 10 minutes and losing its result.
- Extend acceptance tests: every simulated discovery command is checked against the read-only allow-list; browser tests also run against the Vite development server; real-server tests check that every run leaves configuration, packages and running services unchanged, that a root-only site file yields partial results, and that rediscovery after removing all of Barectl's records reconstructs the complete snapshot.
- Align the README and dashboard plan with the implemented discovery, worker, HTMX and Vite integration.
- Record the dpkg query as the service observation's source when the dpkg database cannot be read, as Nginx site file and PHP-FPM pool observations already do.
- Show every observation's warning the same way: an alert when the observation is not observed, and a note beneath an observed one. The warnings of Nginx site file and PHP-FPM pool collections with entries are no longer labelled as observed alerts, and an observed Nginx site file's note about included files it skips appears once, on that file.
- Check the discovery tests' simulated server against a real shell: parent directories now exist for every described path, `test -x` succeeds only for searchable directories, and the read-only allow-list accepts the `test -e` checks on parent directories that discovery runs when a configuration directory is missing.
- Test observation rules through the single collection interface, `discovery.observations.collect`, without the worker or the server page, and test the page's rendering of each kind of observation from stored snapshots.
- Recover abandoned discovery attempts inside every read that returns attempts, so no page can show one as queued or running. The Activity and removal pages now recover them too, and the discovery section takes its connection wording from the same status the Servers pages show.
- Run the disposable-server acceptance tests in CI: `docker/disposable-server/run-tests.sh` builds an Ubuntu 24.04 server with systemd and the web stack in Docker, provisions the states the tests exercise, and runs them, locally or in the new `disposable-server` job.
- Record the reads that decided an observation as its source. The PHP-FPM pool observation names each `php-fpm.conf` whose include could not be confirmed and each pool directory Barectl tried to list, instead of `/etc/php`, which Barectl does not read, and the server page shows every read of a source.
- Add a pre-push quality gate: `.githooks/pre-push` runs the Python checks, the non-browser tests and the disposable-server tests before every push, once enabled with `git config core.hooksPath .githooks`.
- Report PHP-FPM pools as absent when every pool file the pool directories list does not exist, such as broken symlinks, as Nginx site files already are. Pools are an observed empty collection only when the directories list no pool files.
- Read Nginx site files and PHP-FPM pools through one configuration collection, which confirms the include, lists the directory, reads listed entries and applies the cap the same way for both. A PHP-FPM pool collection that never listed a directory now reports only why it could not, as Nginx site files already did.
- Read a server's discovery, and Activity, through one read that recovers abandoned attempts once per request, so the server page and its polled fragment no longer sweep for them twice. The running and succeeded connection messages no longer claim that only operating system and capacity observations are read.
- Run discovery through pyinfra's SSH connector, the SSH integration future provisioning will use. Registration, verification, refresh, retry and snapshots are unchanged: host keys stay strictly checked against the controller's known_hosts, exact exit statuses and the 64 KiB output bound are kept through a fixed shell wrapper, and stalled commands, dropped connections and forced worker stops fail or interrupt the attempt and release the connection. The direct paramiko connection is removed.
