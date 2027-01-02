# Native contract

Barectl publishes one versioned native contract for the shapes it reads and writes on a
managed server. The current contract version is **2**. The decision is
[ADR 0042](adr/0042-version-the-native-contract-without-a-server-marker.md), which amends
[ADR 0015](adr/0015-recognize-only-the-convention.md) and
[ADR 0026](adr/0026-manage-fresh-hosts-on-one-target-stack.md) with one version number and
one change policy.

The contract is not a marker, inventory or journal on the server. A managed server stays
the source of truth, and a fresh controller recognizes its native shapes without a Barectl
database ([state and discovery](architecture.md#state-and-discovery)). The version travels
in every change's `barectl-result` line as `"contract": 2`; the line is native evidence,
not a tracking record.

`contract/` owns the machine-readable manifest and its test. `contract/manifest.json` is
the pinned expectation, and `contract/test_contract.py` builds the manifest from the owning
modules and fails when a promised shape changes, is removed or is renamed without updating
the version and the pinned file together. `contract/history.json` records the canonical
SHA-256 of every released version's section shapes, so a shape change also fails unless
`contract/version.py` is bumped and the new history entry names its migration and
deprecation window. A version enters the history when it is released, and an existing entry
is never edited; a later shape change needs a new version and a new entry. Each section is one module registered in `contract/manifest.py`; a
later area adds one module and one registry entry.

The version-2 guard permits reviewed new names in `application.commands` at the same
version. `contract/test_contract.py` keeps the released command list and a separate
append-only tuple of reviewed same-version additions, currently `barectl`. The candidate
must contain exactly those command names before the guard hashes it with only the command
list restored to the released value. Every later documented addition must be recorded in
that tuple. The unchanged released version-2 digest anchors the historical list. A removed,
renamed or retyped command, an unrecorded addition, or any change elsewhere in the manifest
still fails even if the pinned manifest and history file are regenerated.

Every other reviewed addition is recorded in `PROMISED_VERSION_TWO_ADDITIONS` as its path in
the manifest and the digest of its value. The guard removes those values before it hashes the
rest, and fails when one is missing or differs from its recorded digest, so an addition is
promised from the release that ships it. The owning-module
versus pinned-manifest comparison remains exact.

## Change policy

- **Additive change.** A new optional field, site, runtime, command or permission that
  leaves every existing promised shape unchanged is compatible. It may ship within
  the current contract version when every reader in the previous release ignores it safely. The manifest
  gains the entry, and the contract test records it.
- **Breaking change.** Removing, renaming, retyping or meaningfully changing a promised
  shape requires a new contract version. The release must carry a discovery migration or
  dual-read support for the previous version and keep both for at least one release, a
  deprecation window. The contract names the old and new shapes, and the pinned manifest
  keeps both during the window.
- **Unmigratable shape.** A shape the controller cannot migrate is reported once as
  **Outside supported settings** and blocks only the actions that depend on it. Discovery
  stays read-only and never rewrites the server to fit.
- **Refusal.** A controller that cannot recognize a version, or that finds a shape outside
  its contract, refuses every change with one plain sentence. It does not guess, downgrade,
  rewrite or partially apply.

## Site convention

The native PHP site layout is owned by [site conventions](site-conventions.md), with
runtime selection and serving masters in [runtimes](runtimes.md). The manifest's
`site_convention` section covers:

- the identifier grammar and reserved names;
- the site and proxy accounts and the shared `caddy` user;
- site directories with their owners, groups and modes, including `releases/`, `current`,
  `private/`, `logs/` and `bin/`;
- the release layout, `current` link and the stable `.deploy.lock`;
- the per-site Caddy file and its route;
- the HAProxy service template, configuration, state file and its HTTP and administrative
  sockets; and
- the per-runtime PHP-FPM service templates, configuration files, master and diagnostic
  pools, and application, status and diagnostic sockets.

## Server foundation

The host foundation is owned by [setting up a server](bootstrap.md), and its runtime
profiles and templates by [runtimes](runtimes.md). The module that publishes the shapes is
in the [module map](architecture.md#module-map). The manifest's `foundation` section
covers:

- the Nix profile root and the foundation's `caddy`, `composer`, `wp-cli` and `haproxy`
  profiles, plus the catalog's runtime entries and the Nix configuration;
- the catalog lock's path, format, architectures and entry pattern;
- the main Caddy configuration, its unit, its sites directory and its private admin
  socket, the persistent-journal drop-in, and the separate retention drop-in's path,
  `root:root` ownership, `0644` mode, rendered `[Journal]` shape and fixed disk-cap and
  maximum-age choices;
- the runtime master unit template and the per-site PHP-FPM templates;
- the root-controlled mutation lock directory and file; and
- the transient unit prefix and name pattern, the payload and staged-body limits, the
  setup stages and the engine's exit contract.

## Backups

The backup layout is owned by [backups](backups.md); the operator's recovery commands are
[native recovery](recovery.md). The module that publishes the shapes is
`backups/convention.py`, and the recovery kit's fields come from its public signature. The
manifest's `backups` section covers:

- the onsite repository root, a site's repository directory and its root-only server key;
- the offsite storage root, non-secret config file, capture and pruning credential files,
  source-site list and health repository, plus the `s3:<endpoint>/<bucket>/<prefix>/<site>`
  repository shape and the supported providers;
- the pinned restic profile, entry, binary, cache directory and repository lock root;
- the capture marker, identifier, tag and point grammars, the database name and dump
  filename, the scope, part, origin and application names, the parts each scope requires,
  the retention policies and free-space headroom;
- the live and paused snapshot tag order, including `complete`;
- the schedule's script, payload and slice, service and timer files and contents, its
  frequencies, weekly day, UTC calendar expressions, scopes, timeout, lock wait and window;
  and
- the recovery kit's non-secret fields.

## Automatic updates

The server's own schedules are owned by
[ADR 0045](adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md) and
[ADR 0046](adr/0046-run-scheduled-maintenance-in-one-order.md), and the one for runtimes and tools by
[PHP versions](php-versions.md#automatic-updates). The module that publishes the shapes is
`maintenance/convention.py`. The manifest's `maintenance` section covers:

- the script and payload paths and the payload's fields and version;
- the service and timer names and contents, the frequencies and the calendar expressions. The
  services refuse a manual stop, so needrestart leaves a run alone
  ([ADR 0046](adr/0046-run-scheduled-maintenance-in-one-order.md));
- the order the services run in;
- the fields of each row in a run's `updates` list. `failing` names the sites that answered
  neither before the update nor after it; and
- the path, mode and content of the two files that set Ubuntu's own updates, from
  `security/update_schedule.py` ([security](security.md#automatic-ubuntu-updates)).

It is a version-2 addition with the `set_automatic_runtime_updates` and `set_automatic_restart`
kinds, the `schedule_prepare` route and the `automatic_updates_schedule` reason. An earlier
controller does not know the two Ubuntu files: it reports other sources as customized, and updates
with a chosen time as off. A 1.3.4 or earlier controller reads the schedule change's
result as unreadable evidence, which blocks nothing, and does not read the schedule. A new
version would make every server with retained version-2 results **Outside supported settings**
for the upgraded controller ([retained result lines](#retained-result-lines)).

## Results

The result line and its vocabulary are owned by the
[one change engine](adr/0035-one-change-engine-with-effect-derived-consent.md), read by
[server jobs](server-jobs.md) and written into the operator's
[native recovery](recovery.md) journal evidence. `operations/engine.py` is the one reader,
and `operations/reasons.py`, `operations/body_reasons.py` and each app's
`bodies/reasons.py` declare the reasons. The manifest's `results` section is built from
those modules and does not keep a second list:

- the `barectl-result ` line and its `barectl-stage ` progress prefix;
- every wire field: `class`, `reason`, `change_kind`, `sites` and the contract version
  field `contract`, whose current value is 2;
- the result classes `succeeded`, `refused`, `partial`, `failed`, `lock_busy` and
  `timed_out`, and the site identifier grammar the `sites` field accepts;
- the engine's admission reasons, the shared body reasons, every registered kind's and
  non-kind body's reasons, and the retired names that stay readable as older evidence.

Version 2 adds the `set_journal_retention` kind and its `journal_retention` reason (with a
refused and a partial sentence) and the `journal_retention_prepare` route. It changes no
version-1 native shape, so the new setting needs no server-configuration migration.
Every change run by 1.1.0, 1.2.0 or a 1.3 release writes contract 2. A 1.0.1 controller reads that newer result
as **Outside supported settings**, withholds every change card and refuses direct
preparation. Upgrade every controller before applying a change from any newer release.

### Retained result lines

Jobs keeps the `contract` value on each observed result line. A controller compares it
with its own contract version before it offers a change. A recorded version newer than the
controller's, or an older positive version, is reported as **Outside supported settings**:
the server page says so, every change card is withheld with one plain sentence, and a
direct preparation request is refused. A line written before the field existed recorded
`0`; v0.4.0 wrote no field and is contract 1, so `0` is compatible. No result lines
establish no version and are not by themselves unrecognized. Discovery stays read-only:
it reads the retained line and never writes a version marker on the server.

Consequently, retained explicit contract-1 results can block changes after a controller
database upgrade to 1.1.0, 1.2.0 or a 1.3 release, despite the unchanged native configuration shapes. There is no
in-app result-line migration or override. See the [upgrade compatibility limits](upgrade.md#mixed-controller-versions).

## Application surface

The application surface is what operators and scripts address directly: permission names,
URL names, management commands and documented environment variables. It is owned by
`operations/models.py`, the URLconf, Django's command registry, `config.settings` and
`dashboard/management/commands/`, and described by
[operator accounts](operator-accounts.md), [site logs](logs.md#permission),
[settings and secrets](settings.md#permissions-and-discovery),
[dashboard workflows](dashboard-workflows.md) and [upgrading](upgrade.md). The manifest's
`application` section is built from those owners and covers:

- the change engine's six scope permissions `operations.view_changes`,
  `operations.change_site`, `operations.change_shared`, `operations.change_destructive`,
  `operations.manage_secrets` and `operations.view_evidence`, plus `servers.view_server`,
  `servers.add_server`, `servers.change_server`, `servers.delete_server`,
  `discovery.add_discoveryattempt` and `discovery.view_siteobservation`;
- every named route in `config/urls.py`, including the redirects that keep the old
  `stack/`, `setup/` and `changes/` paths working;
- the documented management commands `barectl`, `barectl_upgrade`, `changepassword`, `check`,
  `collectstatic`, `createsuperuser`, `db_worker`, `makemigrations`, `migrate`,
  `runserver`, `showmigrations` and `test`; and
- the documented environment variables `BARECTL_SECRET_KEY`, `BARECTL_ALLOWED_HOSTS`,
  `BARECTL_DEBUG`, `BARECTL_SSH_CONFIG`, `BARECTL_SSH_KNOWN_HOSTS`,
  `BARECTL_SSH_APPROVED_KEYS`, `BARECTL_CONFIDENTIAL_KEY`, `BARECTL_EXPORT_STAGING`,
  `BARECTL_VITE_DEV_SERVER_URL` and `BARECTL_TEST_DATABASE`.

A permission name, URL name, command or documented environment variable is part of the
contract. Renaming, removing or retyping one is a breaking change under
[ADR 0042](adr/0042-version-the-native-contract-without-a-server-marker.md): it needs a new
contract version, a discovery migration or dual-read support for the previous name, and at
least one release of deprecation. Adding one is additive when every existing shape is
unchanged.
