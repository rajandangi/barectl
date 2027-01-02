# Type checking and static analysis

Barectl requires strict checking of first-party code and runtime validation at external boundaries. Passing checks is not a proof that all runtime behavior is type-safe: Django's dynamic ORM, template context lookup, third-party interfaces, and remote command output still need behavioral tests.

## Official guidance first

Before choosing a dependency or recommending an approach, read the relevant framework's official guidance and the dependency maintainers' documentation for the versions in use. Check compatibility explicitly. Record the source and rationale for consequential decisions. Distinguish a framework recommendation, a third-party maintainer recommendation, and a Barectl-specific policy. Do not describe a third-party tool as Django-endorsed without evidence.

## Enforced now

| Area | Gate | Scope |
| --- | --- | --- |
| Python types | mypy strict with django-stubs | First-party Python, including tests and migrations |
| Python static analysis | Ruff | Errors, imports, annotations, Django rules, bug patterns, security patterns, modernization, simplification |
| Python formatting | Ruff formatter | First-party Python |
| Python dead code | Vulture at 60% confidence | First-party Python, including functions, classes, tests and migrations |
| Architecture map | `scripts/check_module_map.py` | Added first-party Python modules named in their `docs/architecture.md` app row |
| Django templates | djLint Django profile | Template formatting and lint rules |
| Frontend types | TypeScript strict, including checked JavaScript, type-checked by Vite+'s bundled `tsrs` in `vp check` | First-party tooling (`tsconfig.json`) and browser source (`frontend/tsconfig.json`); declaration checking enabled |
| Frontend formatting | Oxfmt through `vp check` | First-party TypeScript, JavaScript, JSON and Sass; templates, Markdown, TOML and generated files keep their own tools |
| Frontend static analysis | Oxlint through Vite+ with type-aware rules, ported from typescript-eslint's strict type-checked preset | Unsafe values, unhandled promises, exhaustive switches, explicit function returns |
| Stylesheets | Stylelint standard SCSS configuration | First-party Sass in `frontend/`, with zero warnings allowed |
| Frontend dead code | Knip | Unused JS/TS/Sass files, exports and npm dependencies |
| Asset build | `npm run build` (`vp build`) | Vite production build, manifest and license notices |
| Dependency vulnerabilities | pip-audit and npm audit | Installed Python dependencies and the npm dependency tree |
| Django configuration | System checks | Installed apps and framework configuration |
| Schema consistency | Migration check | Model changes without corresponding migrations |
| Behavior | Django tests | Authentication, permissions, CSRF, HTMX responses, input validation, Vite manifest handling |
| Concurrency | `servers.test_race` | Removal and discovery requests in separate processes on a SQLite database file, each order holding one transaction open while the other request starts |
| Browser | Playwright tests tagged `browser` | Sign-in, server registration, editing and removal, connection-check progress, change preparation and review, keyboard access, focus, responsive layout, HTMX 4 and USWDS lifecycle against production-built assets |
| Native scenarios | Django tests tagged `scenario`, run by `disposable/scenarios.py` ([native layer](#native-layer)), on real offline servers booted from the L0 and L1 snapshots | Lifecycle outcomes on the target stack: host standing, the host foundation, runtimes, server defaults, sites, PHP switching, concurrency and fresh-controller reconstruction |

CI's `Checks` workflow runs for pull requests and pushes to `main` or `release`; a newer commit on a pull request cancels the checks still running for the previous one, while every push to `main` or `release` completes its own run. `main` contains current development and `release` contains stable releases. Every other branch is a feature branch. Direct pushes to those branches and tags do not trigger CI. Updates to a feature branch with an open pull request still run the pull-request checks.

Python 3.14 is the minimum supported version. The project metadata, Ruff and mypy all target that minimum. Development and CI use Python 3.14, and CI has no jobs for older Python versions. Separate Node 24, browser and dependency-audit jobs enforce frontend checks, the browser path and vulnerability auditing. Hosted CI runs after publishing the changes. Vulnerability checks require network access and can report newly disclosed issues without source changes.

### Split test runs

`python -m config.split_tests` runs the selected tests in groups of whole test classes with even numbers of tests. Each group is an ordinary `manage.py test` process, and other options pass through to it. `--processes N` runs every group at once on this machine; `--shard I/N` runs one group, for a job per shard.

The browser tests run in six processes, locally and in CI. They do not use Django's `--parallel`: outside the `fork` start method its [SQLite worker setup](https://github.com/django/django/blob/6.1.4/django/db/backends/sqlite3/creation.py) replaces the file test database with a shared in-memory one, which returns `SQLITE_LOCKED` while the live server writes. Each process has its own file database; with `BARECTL_TEST_DATABASE` set, each adds its number to that name.

CI runs the fast gate as two shards with `--parallel`. `--processes` refuses `--parallel`, because two parallel runs in one checkout write the same `default_N.sqlite3` worker databases and delete each other's. The required `check` job passes only when the `static` job and every `fast` shard succeed.

### Pushes to main

A push to `main` or `release` first asks the GitHub API, through `scripts/tested-tree.sh`, whether its commit is the merge or squash commit of a pull request into that branch whose head has the identical tree, and whether that head's checks concluded `success`: `check`, `frontend`, `browser` and `dependency-audit` for `Checks`, and `native` with `scenarios / prepare` for `Native`. Requiring `scenarios / prepare` means a head that passed only at the [exempt-path step](#native-affecting-paths) never stands in for a scenario run. When the answer is yes, `Checks` skips its test jobs, and `Native` runs only its preparation job, which saves any new snapshot for later pull requests, because a pull request's caches are restored only by its own runs ([GitHub cache restrictions](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#restrictions-for-accessing-a-cache)). Its `native` job names the tested head. Every other push runs every job, including a direct push, a merge of a pull request that was not up to date and therefore produced a new tree, a head whose checks did not all pass, and any API failure. The skipped `Checks` jobs save no npm or uv cache for that lockfile; the next pull request downloads those packages.

### Python typing policy

- Annotate function inputs and outputs. Use precise domain types for application services and infrastructure adapters.
- Run mypy in strict mode with the Django plugin and strict settings/model checking. Reject explicit `Any`, types derived from unfollowed imports, unused ignores, and ignores without an error code.
- Reject decorators that erase annotations, unused awaitable results, incomplete matches, mutable attribute narrowing, and overrides without `@override`. Treat bytes strictly and report unreachable code.
- Do not use blanket `ignore_missing_imports`, module-wide error disabling, or casts merely to silence errors. A necessary boundary exception must be narrow and explained.
- Validate forms, configuration, JSON, and SSH output before converting them into trusted application types. `cast()` does not validate runtime data.
- Keep vendor code and generated asset bundles outside first-party lint scope. Generated Django migrations remain type-checked; their framework-generated class-level lists have a documented Ruff `RUF012` exception and their narrowed metadata has a mypy `mutable-override` exception. All other configured checks still apply.
- Add narrowly typed adapters or local stubs when a necessary third-party interface lacks types, after checking upstream support. Do not spread untyped values through application code.
- paramiko ships without inline types. The development group pins typeshed's `types-paramiko` release for paramiko 5.0.0; update both together, and the `[tool.uv]` overrides that let pyinfra 3.10.0 use them. pyinfra ships inline types; its untyped `Inventory` and `Config` constructors are the only calls marked `no-untyped-call`.

django-stubs 6.1.1 documents support for Django 6.1 and mypy 1.13–2.3. This project uses its `compatible-mypy` extra and a locked mypy 2.3 release. This is third-party compatibility guidance, not a claim of Django endorsement.

The Django plugin loads application settings and models. Run it with the documented development environment or non-production CI settings, never with production credentials merely to run analysis.

Do not blindly enable every optional rule. For example, global `disallow_any_expr` rejects valid Django decorators, model classes, and generated migration structures because the upstream interfaces contain `Any`. The project uses strict checking without that global option, validates external input, and requires narrow typed application interfaces. Strict mode is not a claim that Django's dynamic internals have become statically proven. Ruff's explicit rule selection similarly avoids mutually incompatible style rules and pytest-only conventions in this Django unittest project.

### Local commands

```bash
uv sync --locked
uv run python .ai/cli.py setup
uv run python .ai/cli.py setup --check
uv run ruff check . .ai
uv run ruff format --check . .ai
uv run --env-file .env mypy
uv run vulture
uv run python scripts/check_module_map.py
uv run djlint templates --lint --check
shellcheck $(git ls-files '*/bodies/*.sh')
uv run --env-file .env python manage.py check
uv run --env-file .env python manage.py makemigrations --check --dry-run
uv run --env-file .env python manage.py test --exclude-tag browser --exclude-tag scenario --parallel
npm ci
npm run check
npm run build
uv run playwright install chromium
uv run --env-file .env python -m config.split_tests --processes 6 --tag browser
uv run pip-audit --strict
npm run audit:dependencies
```

### Before every push

`.githooks/pre-push` runs the Python checks and the fast gate -- the non-browser, non-scenario tests, with Django's `--parallel` -- and `npm run check`. A failure aborts the push. When the pushed commits change a [native-affecting path](#native-affecting-paths), it ends by reminding you to run the native scenarios. When the transcript manifest is stale, it names the command that refreshes it. `.githooks/pre-commit` keeps that manifest current in each commit ([recorded transcripts](#recorded-transcripts)). Enable both once per clone:

```bash
git config core.hooksPath .githooks
```

The development group pins `tblib` so Django's parallel runner can return worker tracebacks and report ordinary assertion failures. Django installs its pickling support automatically. This follows [Django 6.1's parallel-test guidance](https://docs.djangoproject.com/en/6.1/ref/django-admin/#cmdoption-test-parallel); [tblib 3.2.2 declares Python 3.14 support](https://pypi.org/project/tblib/3.2.2/). Some exception objects remain unpicklable; rerun an affected test with `--parallel=1` when Django cannot serialize it.

The hook also runs `disposable.test_verification`, whose temporary repository strips inherited `GIT_*` variables so it cannot change this checkout; before that isolation, a hook run could leave `core.bare=true` here. If a host still reports that, restore it with `git config core.bare false` before continuing. It needs `.env` and `node_modules`. `git push --no-verify` skips it. uv writes the environment's absolute path into each installed command's shebang, so after a checkout moves, `uv run mypy` and the other tool commands fail with `Failed to spawn` while `uv run python` still works. Rebuild the environment from the lock with `uv sync --locked --reinstall`. The frontend build, browser tests and dependency audits run in CI on each pull request; GitHub Actions is free for public repositories on standard GitHub-hosted runners.

The fast gate has a time target in the [test time budget](#test-time-budget).

The browser tests need a production build and `npm ci` first. `scripts/worktree-setup.sh` builds `static/dist` when it is missing, so a linked worktree starts with the production assets the browser tests use. A browser test run uses a file test database automatically, so the live server and the test use the application's WAL and 30-second busy timeout instead of SQLite's in-memory shared cache, which returns `SQLITE_LOCKED` while the server writes. Set `BARECTL_TEST_DATABASE` to choose another file. The production tests collect static files into a temporary `STATIC_ROOT` and serve them without the Vite development server. The development tests start the project's Vite server on a free port, selected with `BARECTL_VITE_DEV_PORT`, and check that modules, styles and fonts load from it and that USWDS binds once across HTMX fragment updates. If a compatible Chromium is already installed, set `BARECTL_BROWSER_EXECUTABLE` to its path instead of running `playwright install`. Playwright's sync API keeps an event loop running on the test thread, so the browser test classes set Django's documented `DJANGO_ALLOW_ASYNC_UNSAFE` switch for their own duration only. Test database calls remain synchronous.

## Test time budget

This section is the single source of truth for test time. Adding code must not add to the total time the suite takes. A slower suite is a defect, and the suite is fixed; a budget is never raised to make room.

| Stage | Target | Hard limit |
| --- | --- | --- |
| Fast gate: controller tests without `browser` and `scenario`, with `--parallel` | 90 s | |
| Joint fast stage: controller-fast and fast snapshot validators, run side by side | 60 s | |
| One native item | | 180 s |
| Local full build: controller-fast, fast validators, browser tests and native lifecycle scenarios, as `docker/disposable-server/build.sh` runs them | 300 s | 900 s |
| Shared hosted snapshot preparation: one cold `Native` run's missing layers, special images, mirror and fixture CA | 300 s | 900 s |
| One hosted `Native` shard: validators and the egress control on shard 1, every lifecycle stage, scenarios and cleanup | 300 s | 900 s |

A cold hosted run has two required measured phases: the shared snapshot preparation job and each scenario shard. Both use the same target and hard limit. Preparation runs first and saves each exact-key snapshot; the shards restore those archives, so a shard never repeats the same product flow as another shard. The shard phase no longer contains missing-layer preparation on a cold run because the previous required phase performed it. The preparation phase's own duration is reported, and the workflow keeps the unchanged 900-second hard limit. A cold qualification reports both phase lists; neither may exceed 300 seconds.

The build limit counts from the runner's start, including any S1 preparation of L1. `build.sh` and `disposable/scenarios.py` report each measured time against its target and limit. The [scheduled breadth job](#the-scheduled-breadth-job) and the [cloud-image VM lane](#the-cloud-image-vm-lane) are outside this budget: they are never required checks, and they add no time to a merge build.

The baseline is the [Phase A qualification record](phase-a-qualification.md#build-budget): a cold local full build in 159 s, the fast gate in 22 s, the joint fast stage in 88 s while it prepares L1 (about 35 s with L1 present), browser tests in 42 s, the longest item at 40.7 s locally and the longest hosted shard at 412 s of scenario time. A newer measurement replaces it there.

The budget is a ratchet. A change may not raise the measured total, or any stage's time, beyond run-to-run noise. If it does, the same change speeds the suite back up before it merges: it consolidates tests, shares fixtures and prepared state, removes duplicate coverage or parallelizes. It never raises a target or a limit.

`BARECTL_BUDGET_STRICT=1 docker/disposable-server/build.sh --env-file .env` exits nonzero when a target is missed, not only when a limit is. A measured target miss is a defect: record it in the qualification record and fix it before the next phase; the Phase C record names the current joint-fast and hosted-shard misses.

How to keep it fast:

- Measure before and after. Django's `test --durations N` lists the slowest tests, as [pytest's `--durations`](https://docs.pytest.org/en/stable/how-to/usage.html#profiling-test-execution-duration) does; start with the slowest.
- Keep every test parallel-safe. Django's [`--parallel`](https://docs.djangoproject.com/en/6.1/ref/django-admin/#cmdoption-test-parallel) runs one process per core with its own database, and keeps a test class on one worker, so split a long class. Rails [parallelizes by default](https://guides.rubyonrails.org/testing.html#parallel-testing) for the same reason, and CPython's [`-j0`](https://devguide.python.org/testing/run-write-tests/#running) runs its suite across processes.
- Prepare expensive state once and share it. GitLab's [testing guide](https://docs.gitlab.com/development/testing_guide/best_practices/#test-slowness) creates shared records once per group, builds only the records a test needs, and asserts several outcomes of one expensive action in one example.
- Request only the capabilities a test needs. GitLab scopes browser and background-job capabilities to the examples that use them; here, prove a behavior in the fast layer and add a native scenario only when the fast layer cannot prove it ([ADR 0033](adr/0033-prove-real-behavior-in-two-test-layers.md)).
- Remove duplicate coverage. A test that repeats another test's outcome is deleted, not kept for safety.

### Failure-to-recovery contract

`operations/recovery_testing.py` compares an emitted native result with an independently established effect boundary and renders the real recovery template. Preflight refusal before window creation, uncertain target write and confirmed-write failure require `refused`, `failed` and `partial`, respectively. Native access-changing scenarios pass their actual journal result and native window evidence to the same contract that fast workflow tests exercise. It checks the headline, access outcome, absence of contradictory no-change claims, and the existing Try again action. Extend existing scenario cases rather than adding duplicate native items.

Before the final full transcript pass, run focused tests and affected native scenarios, obtain preliminary independent Spec and Standards review, resolve findings, and freeze command-affecting sources. Final review still applies to the exact pushed head.

### Durable build evidence

`build.sh` retains complete stage logs and a machine-readable verification ledger under its run directory. Each invocation uses a unique run directory under the controller cache, `barectl/builds`. Set `BARECTL_BUILD_LOGS` to choose its parent directory. Use the printed artifact paths when a failure's traceback exceeds the terminal summary. Each quiet run also writes `LOG.json`, `LOG.pid` and `LOG.status`. The ledger records the command, source revision, staged index and working-tree fingerprints, untracked input identity, result, exit status, duration and full log path. The restricted `quiet-run.sh build LOG ENV_FILE` interface accepts only the four fixed build gates identified by the log stem and records their full safe argument lists with `command_redacted=false`. Generic `run` and `start` commands record only the executable and a digest of the complete argument list, with `command_redacted=true`; environment values are never stored. Aggregate completion requires matching valid atomic status markers, retained logs and matching results. Any failed Git probe prevents a complete source-identity claim. Untracked sources prevent a complete unchanged-source claim. Source identity alone does not establish equivalent runtime, configuration or dependency state. This is evidence, not an automatic gate-skip mechanism. Preserve the ledger and logs in phase handoffs; a failed stage remains failed regardless of what the bounded summary prints. Compare stage durations against the same inputs and account for observed host variation before attributing a budget regression.

## Recorded transcripts

The fast layer of [ADR 0033](adr/0033-prove-real-behavior-in-two-test-layers.md) meets the server at `RemoteShell.run` ([ADR 0002](adr/0002-keep-the-remote-shell-seam.md)) with real command output recorded from a real server. `discovery/recorded.py` holds both test adapters of the seam:

- `RecordingShell` wraps a real connection and keeps every command with its exit status, output, truncation flag and the SHA-256 of any standard input. Standard input itself is never kept. It refuses, without sending it, a command that names a path inside a site's private directory (`/var/www/<id>/private/`) or the confidential staging directory `/run/barectl/secrets` ([ADR 0032](adr/0032-keep-secrets-in-private-native-files.md)), or that contains a known secret, and a refused recording can no longer produce a transcript. Known secrets in output are replaced with `<secret>`.
- `ReplayShell` answers exactly the commands a transcript holds. A repeated command replays its results in order and then keeps the last. A command the transcript lacks fails the test with `unrecorded command; re-record <state>`; it never becomes an empty success. Standard input whose digest differs from the recording fails the same way. A test may override the result of a recorded command, never invent one, and may pass a described filesystem (`FakeServer`) that answers the `test`, `cat` and `ls` probes under its contract test.

Each transcript is one JSON file per server state in `discovery/transcripts/<state>.json`, with the pins its server was built from. Search one with `uv run python -m discovery.recorded TEXT`, which prints the state and the matching command line; a repository-wide text search reads every recorded body and result, including several-hundred-kilobyte bodies. `docker/disposable-server/pins.json` holds the current pin set, which is the digest of the Ubuntu base image today; the Nix release, nixpkgs revision and catalog lock join it as they arrive. A fast test fails when any transcript was recorded with other pins, so moving a pin means recording again in the same change. Another fast test reads every transcript and fails if one holds the secret every recording seeds on its server or a command naming a secret location.

The scheduled `Native mirror cache` workflow fetches the checked-in mirror on the default branch and saves it under the same cache key the native scenarios restore. A pull request can then use the cached mirror when `snapshot.ubuntu.com` is unavailable, instead of failing before any scenario runs.

A staged body and a fixed read share their source: `sites/bodies/common.py` is part of the site read's program, and `laravel/bodies/common.py` part of the Laravel read's. Editing either changes the recorded command, so record every state whose read embeds it again in the same change rather than patching a transcript ([automation](automation.md#fencing-site-changes) did this for #395).

When a shared read or provisioning source changes, freeze the candidate after focused proof and preliminary review. Record all declared states for the initial verified pass:

```bash
scripts/record-all-transcripts.sh --env-file .env
```

The pass snapshots source, provisioning and pin inputs in the ignored `.quiet-run/transcript-pass.json`. Each successful state receives a receipt identifying its actual captured JSON, pins and content hash. The recorder continues after a failed state, then exits nonzero with its failed states and resume point. A full pass writes the source manifest only after verifying all required receipts.

`--from STATE` resumes an interrupted pass only when its frozen inputs, pins and declared state list still match, and completed transcript hashes remain intact. Changed inputs refuse resume. `--only STATE` records one state without updating the complete manifest. `--check` records nothing and verifies the committed source manifest.

After a verified pass establishes receipts, use dependency-aware selection:

```bash
scripts/record-all-transcripts.sh --env-file .env --affected
uv run --env-file .env python -m discovery.transcript_provenance affected ubuntu-24.04
```

`--affected` inherits only hash-verified unaffected receipts and recaptures required states. A legacy manifest without receipts requires a full first pass. Dependency coverage is deliberately conservative: the first audited exemption is the unsupported Ubuntu 24.04 state, which does not consume the Ubuntu 26.04 SSH sign-in body. All other read, provisioning and pin inputs remain dependencies. Unknown consumers require full capture. Pin changes retain full invalidation; exact command and standard-input matching still apply in ReplayShell.

`discovery/source_manifest.py` lists command-building modules and fixed bodies. Add every new command-building module to `COMMAND_SOURCES` and fixed native sources to `SOURCES`; a missing dependency must not be inferred as independence. A mutation body whose text no recorded command embeds goes in `MUTATION_SOURCES` instead, so editing it does not force a capture pass. The manifest records capture inputs, pins and state receipts alongside source digests. Use the affected-state explanation before deciding what can be reused, then run `scripts/record-all-transcripts.sh --check` after the pass. Handoffs name the frozen revision, receipts and literal capture/check results.

Adding a harness-only file that no recorded command embeds does not need a full recording pass. Run `scripts/refresh-transcript-baseline.sh`; it updates the source digests and capture inputs, and refuses a changed or removed shared read source (a removed mutation source is allowed), changed pins or changed transcript bytes. The manifest keeps the per-file input digests and derives the audit digest from them at check time, so parallel worktrees merge independent edits without a summary line that always conflicts. Any command-source or transcript change still needs `scripts/record-all-transcripts.sh`.

When a shared-source edit cannot change a recorded command—adding registration metadata to a kind module, for example—run `scripts/refresh-transcript-baseline.sh --command-neutral`. It replays every stored transcript first and rewrites the manifest only when the replay still matches exactly. A real command or transcript change still needs the full pass.

`.githooks/pre-commit` runs the right refresh for you. When a commit stages a file the manifest hashes, `discovery/staged_manifest.py` exports the staged index to a temporary checkout, so unstaged and untracked files are never hashed, and checks the manifest there. When only harness inputs moved, it runs the plain refresh. When a shared source moved, it runs `--command-neutral`. Either way, a successful refresh is staged into the same commit, and the hook prints one line saying so. When the replay finds a changed command, or the pins or transcript bytes moved, the hook leaves the manifest alone and names the states to record with `scripts/record-all-transcripts.sh --affected`. It never rewrites transcripts, pins or receipts, and it never blocks the commit; the pre-push check still refuses a stale manifest and names the same remedy. A commit that stages no hashed file skips the check in about 0.2 seconds; the plain refresh takes about a second and the replay five to seven. `git commit <paths>` commits the refreshed manifest but leaves the older one in the index, so stage it again before the next commit.

A plain state is recorded from the L0 snapshot at the L0 discovery scenario's checkpoint ([native layer](#native-layer)):

```bash
docker/disposable-server/run-scenarios.sh --env-file .env -- --record pristine-26.04
```

Scenario checkpoints of the native harness record the other states.

## Native layer

The native layer of [ADR 0033](adr/0033-prove-real-behavior-in-two-test-layers.md) runs lifecycle scenarios on real, offline servers, within the [test time budget](#test-time-budget).

### Snapshots

L0 is the pinned Ubuntu 26.04 base image, by digest (`docker/disposable-server/pins.json`), with the server packages including the cloud image's unattended-upgrades, ufw, needrestart and update-notifier-common, rsyslog as a server forwards to it and the harness's fixture CA. `disposable/images.py` builds, caches and loads it, keyed by a hash of its inputs; CI restores it from `actions/cache` by that key. `L0-standing` is a native-test fixture with Nginx, Apache and APT PHP installed during image build; each isolated scenario removes the packages it is not exercising before discovery, so no network or package installation is needed in the offline lane. `L0-24.04` is the pinned Ubuntu 24.04 image used only to prove the unsupported-release judgment. These fixture layers do not qualify those hosts for management. L1 is the verified host foundation with both supported PHP runtimes. Its key hashes the engine-rendered payload and fixed native body, catalog lock and pinned base. A missing L1 first checks its exact-key archive. If the complete ordinary S1 scenario is selected, that full journey prepares L1 and receives credit once for its identical successful result. Other consumers use `PrepareFoundation`, which applies the same foundation and runtime kinds, verifies their outcomes and freshly reconstructs the required state. The ordinary S1 journey remains required when cached L1 is present. Both paths share canonical snapshot cleanup, and the minimal fixture's native configuration was compared against the original S1 image ([qualification](test-budget-qualification.md)). When `BARECTL_NATIVE_L0_CACHE` names an archive directory, image saves occur within the measured native phase, before its elapsed report. Runtime and site scenarios extend the observed host through the same native change engine.

A cold run prepares each missing snapshot once, in the shared preparation job, rather than in each consumer. Foundation preparation completes before its descendants; L2, L3 and L5 then share one wave across the measured three lanes, and L4 follows L3 on the same lane. The mirror fetch and the fixture image build overlap the L0 image build, so neither is a serial preamble; one builder thread prepares the special `L0-standing` and `L0-24.04` Docker targets alongside the product flows, keeping the phase within the runner's four-CPU default. `run-scenarios.sh -- --prepare-all` performs this preparation and stops before scenarios; the ordinary runner uses the same dependency waves for any layer its selected scenarios still need. When every restored archive holds its keyed image, `--prepare-all` builds nothing and reports no preparation work. It loads each archive to prove the image tag, because a file name alone cannot distinguish an older key; an archive left by another key causes a rebuild and is overwritten, never saved again under the new key.

Automation scenarios prove WordPress server cron and Laravel database queue workers on a real host, including work that runs with every controller closed and fresh-controller reconstruction. The serving of [ADR 0038](adr/0038-drain-site-php-through-private-haproxy.md) has its own scenarios: independent site admission and masters, both PHP switch directions with active and queued requests and delayed bodies, post-response worker drain, single-thread source-removability refusal, retained backend state across restarts, target failure, reverse rollback, controller loss and fresh-controller reconstruction, socket and process isolation, and unrelated-site continuity.

The WordPress cron and PHP-fence scenarios reuse L3's product-created site and database engine, configuring real fixture HTTPS before their lifecycle checks. The cron scenario retains automatic calendar initiation and controller-independent work. The fence scenario needs cron enabled before switching PHP, so it starts the existing cron service after the ordinary enable body reaches its tick stage, then checks that body's emitted result and verification. This avoids a second calendar wait while retaining the real timer, serving, runtime-switch, restore, nondraining refusal and reconstruction assertions ([#357 C1/C3](https://github.com/rajandangi/barectl/issues/357), [#395](https://github.com/rajandangi/barectl/issues/395)).

### The scheduled breadth job

A test class tagged as breadth is excluded from ordinary discovery and runs only with
`run-scenarios.sh -- --breadth`, in the weekly and dispatched `Native breadth` workflow. It
is never a required check and never adds to the merge build. The job proves what a merge
build must not pay for:

| Scenario | What it proves |
| --- | --- |
| `RebootAutomation` | The container's init restarts with no Barectl controller: the queue workers return enabled, the timer is armed for the next calendar minute, a missed minute is not replayed as a burst, and the site serves |
| `RebootGateFence` | A Deploy whose `/up` fails leaves the gate up with boot activation off for the timer and every worker; a boot cannot start them; Roll back closes the gate and restores exactly that work |
| `LongSchedulerTick` | A tick that runs longer than a calendar minute is followed by the next calendar elapse, not an immediate second start (`DeferReactivation=yes`) |
| `JobsSurvivingEvidence` | A real journald rotation and vacuum remove an older finished change, a newer change survives a boot, and Jobs shows the survivor and the start of the retained history without claiming nothing ran |
| `MemoryOneGiB`, `MemoryTwoGiB`, `MemoryFourGiB` | The cache instance and each queue worker are measured inside a 1, 2 and 4 GiB memory cgroup, and the site still serves |

The container shares the Docker VM's kernel, so the reboot is a userspace reboot and each
memory class is a cgroup limit, not a whole 1/2/4 GiB host. The
[Phase C qualification record](phase-c-qualification.md#not-qualified) states both gaps; the
job prints one `BREADTH_MEMORY` line per class and copies it into the run summary.

### The cloud-image VM lane

`Native VM` (`.github/workflows/native-vm.yml`) runs weekly and on dispatch. It boots the
official Ubuntu 26.04 cloud image, pinned to a dated Ubuntu image directory by URL, SHA-256
and size in `docker/disposable-server/cloud-image.json`. It boots the image under QEMU and
drives it over SSH with the same `BARECTL_SSH_TEST_*` contract the native scenarios use.
It is the only lane with a real kernel reboot and real cloud-image defaults; a container
shares its host's kernel, so its boot ID cannot change. The image is fetched into
`~/.cache/barectl/native/cloud-images` and verified before use.

The guest is real but isolated. A NoCloud seed served from the host installs the lane's
generated controller key and disables password SSH; the lane pins the guest's generated host
key on its first localhost-only connection. The seed also aliases every mirrored host to the
QEMU gateway, trusts the fixture CA and points APT at the same snapshot the
[native mirror](#the-local-mirror) serves. QEMU user networking runs with `restrict=on`; the
guest reaches only the seed and the mirror through `guestfwd` proxies to the host, DNS is
disabled, and nothing but the image download needs the internet. The lane waits for
`cloud-init status --wait` before running tests; cloud-init is then disabled for later boots,
so a test reboot returns to SSH without repeating the image's network wait.

`disposable/test_vm_lane.py` holds the `vm`-tagged scenarios. `VmReboot` reads
`/proc/sys/kernel/random/boot_id`, runs `systemctl reboot` through the SSH shell, waits for
SSH to return within a bounded time, and asserts the boot ID changed; it also proves the
mirror answers over HTTPS while an external address and an unknown name do not; when no
snapshot index is cached, that one check is skipped and the native mirror lane remains the
package-serving proof. `VmRestart`
submits the Restart server body with a reviewed document naming one reboot-required package
and SSH, then requires a new boot ID, a succeeded result line and the fresh-connection
verification. `VmScheduledRestart` applies a restart schedule due about two minutes later, lets
the guest's own timer restart it, and requires a new boot ID and the schedule, its next run and
the result read back after the boot. The classes connect as root with the lane's controller key, like the container
scenarios. The review, consent and foundation path are covered by the fast layer and the
container scenarios; preparing the whole foundation on a cloud image is not part of this
lane. The lane runs `manage.py test --tag vm`, always tears the guest down, keeps the console,
QEMU, mirror and test logs, and uploads them as an artifact. A failure opens or comments on the
`Native VM lane failed` issue, as the drift job does. The lane is never a required check and
adds nothing to the merge build or the [test time budget](#test-time-budget).

Run it locally on macOS arm64 with HVF or on a Linux host with a usable `/dev/kvm`. The lane
probes the KVM API (`KVM_GET_API_VERSION` must report 12 and `KVM_CREATE_VM` must succeed)
before selecting KVM, so a hosted runner that exposes a device it cannot actually use falls
back to TCG:

```bash
docker/disposable-server/mirror.sh --env-file .env -- fetch
uv run --env-file .env python -m disposable.vm_lane
uv run --env-file .env python -m disposable.vm_lane --boot-only
```

`--boot-only` boots once and prints cloud-init status, listeners, failed units, addresses,
`/etc/hosts` and the last journal lines, then stops the guest and keeps the work directory.
Use it before changing the lane; it avoids a full test run for a diagnosis.

A new `workflow_dispatch` workflow is only dispatchable once it is on the default branch.
Merge the lane first, dispatch it on `main`, and record the post-merge head in the
qualification record.

The first run downloads the pinned image; `--keep` keeps the work directory, `--image`
uses a local base image, `--arch` chooses the pinned architecture, and `--ssh-port`,
`--seed-port` and `--mirror-port` choose ports. Logs are kept under
`~/.cache/barectl/native/vm-logs` or `BARECTL_DISPOSABLE_LOGS`. A `vm` class carries both
the `scenario` tag so the fast gate excludes it and the `vm` tag the lane selects; the native
runner excludes `vm` classes from every ordinary selection, so it needs only its
`vulture_allowlist.py` registration.

### Fast snapshot validators

`run-scenarios.sh -- --validators` selects the six fast native validator classes and packs them across two isolated L1 lanes using their recorded durations. They check actual Caddy/PHP-FPM validators, Node selection, automation, runtime defaults, journal reads and the supported per-site log rotation file with real `logrotate --debug`, including before-effect scratch refusals and safe publication baselines. Ordinary lifecycle discovery, list, shard and recording selections exclude these classes; validator mode refuses shard, recording and egress options. They retain the `scenario` exclusion tag so ordinary controller tests never require Docker. Missing keyed L1 uses the minimal verified preparation described above, without another key or higher item/build limits.

The full build reports controller-fast and fast-validators separately and their joint elapsed time against the joint fast-stage target of the [test time budget](#test-time-budget). The required Native workflow runs the validator stage on shard 1 before lifecycle checks; a validator failure fails the shard and required aggregate. Its logs are retained separately from lifecycle logs.

### The local mirror

`docker/disposable-server/mirror-manifest.json` lists every upstream file a build needs with its SHA-256: the Nix installer tarball, the Nix binary-cache closure of the runtime catalog lock (byte copies of each `narinfo` and NAR, as cache.nixos.org serves them) and the Ubuntu archive's frozen release pocket, the only pocket whose bytes are stable. `docker/disposable-server/mirror.sh -- fetch` downloads and verifies them into `~/.cache/barectl/native/mirror`; it needs the internet and runs only when asked. `mirror.sh -- generate` resolves the Ubuntu fixture packages with APT inside the pinned base image, reading only the frozen snapshot and never the live archive, so regenerating the manifest after a catalog pin bump leaves the snapshot entries unchanged. Nothing at scenario time reaches the internet: each lane serves the mirror under the real host names over HTTPS with the fixture CA, which L0 trusts, so every signature stays the upstream's own. A workflow restores the newest mirror saved under an earlier manifest when the exact key misses, and the fetch verifies every restored byte against the current manifest, so a changed manifest downloads only the files it adds or changes instead of the whole mirror. `mirror.sh -- drift` reports any file whose upstream bytes changed, and the [drift job](#drift-and-the-weekly-jobs) opens an issue; an upstream that stays unavailable after retries is reported as unavailable instead, does not count as drift and opens no issue. Transient means HTTP 408, 429 or any 5xx, a timeout, or a connection failure, including a TLS session or response body the upstream closes early. Any other response, including a removed file's 404 or 410, a name that does not resolve and a certificate that does not verify are permanent errors, so they fail the drift job instead of hiding drift. A scenario proves the mirror end to end: L0's Nix client installs from the mirrored tarball, realises a catalog path with `max-jobs = 0` and reads the official `cache.nixos.org-1` signature back, with only ADR 0028's `nix.conf` in place.

### Lanes and scenarios

Snapshot layers are keyed by their native configuration inputs: L1 is the verified foundation described above, L2 adds one plain site the product created, L3 adds MariaDB and one WordPress site, L4 adds the masked Valkey package and the site's phpredis client so the WordPress cache scenario stays a small item, and L5 adds the deployed Laravel queue-worker fixture with its database, cache route and phpredis client so the Laravel cache lifecycle stays one too. A missing layer is prepared through the real product flow and cached like the others. Bump `PREPARED_FORMAT` in `disposable/images.py` when a prepared layer's contents change beyond the bodies its key names: GitHub cache keys are immutable, so a stale archive under an unchanged key makes every shard prepare the layer again and miss the 300-second target.

A scenario is a Django test class tagged `scenario` (excluded from the fast layer) declaring the snapshot layer it needs, whether it needs a server of its own, the name prefix for every resource it creates, and the checkpoint states it records. A fixture that writes through the container as root removes its files through the container too (`docker exec … rm -rf`), never through the host's Python cleanup, which cannot delete root-owned content on a shared runner. Each scenario process creates its empty controller database from the current models, without running the migrations (`disposable/scenario_settings.py`); the fast and browser suites run them. Non-exclusive scenarios share one server per lane in sequence, each prefixed and followed by a residue check; a failed scenario or residue check discards the server, so the next scenario gets a fresh one. A residue check waits for a removed pool's workers before deleting the account. A lane's server joins only an `--internal` network, so it has no egress and only Docker's aliased names resolve; the harness reaches its SSH through a dual-homed forwarder, and the runner refuses an item that asks for a name no mirror serves, naming the host. `run-scenarios.sh -- --check-egress` proves that refusal with a scenario that deliberately looks one up. The default number of lanes is `min(16, floor(CPUs / 0.875), floor(Docker VM GiB / 0.5))`, or `--lanes` / `BARECTL_NATIVE_LANES`; the same-allocation measurements and qualification status are in the [test budget record](test-budget-qualification.md). Hosted shards use three lanes on the unchanged standard runner; the [qualification record](test-budget-qualification.md) distinguishes the measured two-lane baseline from the current capacity trial.

### Limits

The runner kills an item at the item limit and stops the build at the build limit, naming the scenarios that did not finish; the summary reports the total against the target and the limit. The numbers are in the [test time budget](#test-time-budget). `--shard I/N` partitions the selected scenarios by their item times recorded in `disposable/shard_times.json` rather than by count, placing each scenario where it leaves the shortest predicted stop and giving the first shard the recorded stages it carries, so the shards finish together. A predicted stop is a shard's busiest lane plus a 90 s allowance, measured from the hosted runs, for the lane's start, each item's server boot and residue check, and the scheduling tail.

Every item time names the run it came from (`sources` in the record); a ticket that has not measured its item yet writes `"placeholder"` and the meta-tests fail until it does, so a checkout never merges a guessed weight that mis-packs the shards. The same meta-tests predict each shard's stop from the record and fail when the busiest exceeds the target, so budget growth shows up in the fast gate rather than in a phase's last ticket. A local item time understates the hosted one by up to about 1.5×, so an item measured near 100 s locally sits close to the 180 s kill on a shared hosted lane; split it before it ships rather than after a hosted run kills it.

### Recording

`run-scenarios.sh -- --record <state>` runs the scenario that records `<state>` with a recording shell and writes each checkpoint's transcript to `discovery/transcripts/<state>.json`. `record-all-transcripts.sh` runs that for every declared state, keeps going past a failed state, and names the failures and the `--from` state that resumes them ([recorded transcripts](#recorded-transcripts)).

### Adding a scenario

A new native scenario registers in five places; a missing one fails a meta-test or leaves dead code:

- the test class with `@tag(SCENARIO_TAG)`, `layer`, `prefix` and `records`;
- a preparation class also in `_PREPARATIONS` in `disposable/scenarios.py`, so the runner builds its layer on demand and in `--prepare-all`;
- its import and tuple entry in `vulture_allowlist.py`;
- its item time and source in `disposable/shard_times.json` (ordinary scenarios only; a preparation class is not scheduled and needs none);
- its expected standing in `discovery/test_host_standing.py` when it records a state.

Record new states on the ticket branch and run the scenario through `run-scenarios.sh` before pushing.

### Quarantine

A test that fails intermittently is never retried; it is marked with `disposable.quarantine.quarantine(issue, owner=..., since=...)` ([ADR 0033](adr/0033-prove-real-behavior-in-two-test-layers.md)). Outside the weekly quarantined job the marked test is skipped, so an intermittent failure never turns the required checks red; the job sets `BARECTL_RUN_QUARANTINED` and runs the quarantined scenarios and browser tests. A meta-test fails when a marked test's issue is closed, is not labelled `flaky`, or was quarantined more than 14 days ago; it reads the issue with `gh`, authenticated locally or by `GH_TOKEN` in CI.

### Running them locally

```bash
docker/disposable-server/mirror.sh --env-file .env -- fetch
docker/disposable-server/run-scenarios.sh --env-file .env -- --validators
docker/disposable-server/run-scenarios.sh --env-file .env
uv run --env-file .env python -m disposable.vm_lane
```

A failed hosted run is summarized with `scripts/native-summary.sh <run-id>`, which prints each shard's phase time, scenario total and failing items instead of the full job logs. The runner takes the host-wide native lock itself (`disposable/locking.py`), so a second suite waits instead of sharing lanes; `build.sh` holds that lock once across its validator and lifecycle stages and passes `--no-lock`. `-- --help` lists the runner's options (`--validators`, `--lanes`, `--shard`, `--record`, `--list`, `--keep-failed`, `--quarantined`, `--no-lock`). Logs are kept under `~/.cache/barectl/native/scenario-logs` or `BARECTL_DISPOSABLE_LOGS`. The VM lane is separate from the runner and does not take the native lock: it owns its own QEMU guest.

`docker/disposable-server/build.sh` starts controller-fast with `--parallel`, fast snapshot validators and browser tests together. Native lifecycle work starts after both fast gates finish, while browser work continues. This prevents native startup from delaying the joint fast stage. The full-build clock starts before every gate and includes that wait; native receives only the remaining part of the original 900-second deadline. Each fixed build gate also uses the system `timeout` utility with that remaining deadline, so Docker setup is bounded before scenario execution begins. GNU and BSD `timeout` are supported; the general foreground runner and transcript passes remain unbounded. The report keeps each stage's own time, the joint fast time and the complete wall time against the unchanged targets and limits. Unsharded native work orders its isolated units by the actual local measurements in `disposable/local_times.json`; hosted shards retain their separate hosted timing record.

### The required check

The `Native` workflow (`.github/workflows/native.yml`) runs on every pull request and push to `main`. A push whose tree a pull request already passed runs only the preparation ([pushes to main](#pushes-to-main)). Its pull-request `paths` job decides whether the change is native-affecting ([native-affecting paths](#native-affecting-paths)); a pull request with none is green at that step. Otherwise eleven `scenarios` shards of three lanes run on GitHub's x86_64 `ubuntu-26.04` runners through the reusable `.github/workflows/native-scenarios.yml`, and the `native` job aggregates them. The shards are balanced by item time as [Limits](#limits) describes; `disposable/shard_times.json` names each measurement's source, with validators and egress control assigned to the first shard. Meta-tests reject missing item measurements or a predicted stop above the [test time budget](#test-time-budget)'s target.

One required preparation job restores or creates the versioned fixture CA and looks up the mirror and every exact-key snapshot without downloading them. When all of them exist it stops there. Otherwise it restores them and prepares anything missing once. Each snapshot key holds only its own archive: `actions/cache` archives a directory path whole, so a `!` exclusion below it has no effect. Each shard then restores only the snapshots its own scenarios, and on shard 1 its validators and egress control, start from (`run-scenarios.sh -- --list-snapshots --shard I/N`). The job shares that exact CA with every shard through a same-run artifact and saves the completed snapshots for the shards and later runs. The CA certificate remains part of every image key. A cached descendant needs no ancestor preparation. Missing layers are prepared through the real product changes and saved for later runs, including L5 and both special images. Main pushes populate caches accessible to later pull requests; a pull request's cache is never promoted into the default branch. A cold qualification passes a `cache-namespace` to the `Native` workflow, which prefixes every CA, mirror and snapshot key; unrelated caches remain untouched and every restore in that run misses. Refresh hosted timings from that run's `native-scenarios-*` artifacts by copying actual item times from each `logs/summary.json`.

The shared preparation phase includes the mirror fetch, the fixture CA and every Docker image build and archive it performs. Each shard's complete phase includes actual image loading, validators and egress control on shard 1, scenarios and cleanup. GitHub queueing, checkout, dependency setup and cache transport are platform work outside those measurements. Each phase fails above the unchanged 300-second target; one cumulative 900-second deadline bounds each phase's required commands, including the mirror fetch. A cold run therefore has one preparation phase and one phase per shard, and none may exceed the target. Branch protection for `main` requires the `native` check.

### Drift and the weekly jobs

`Native drift` (`.github/workflows/native-drift.yml`) runs daily and on dispatch: `mirror.sh -- drift` against the live upstreams, opening an issue when a manifest hash no longer matches. A transient upstream outage is reported as unavailable and neither counts as drift nor opens an issue. `Native weekly` (`.github/workflows/native-weekly.yml`) runs the same eleven scenario shards on arm64 and the quarantined scenarios on amd64. `Native VM` (`.github/workflows/native-vm.yml`) runs the [cloud-image VM lane](#the-cloud-image-vm-lane) weekly and on dispatch. None of them blocks a merge.

### Runtime catalog lock

`runtimes/catalog_lock.json` is the catalog lock of [ADR 0028](adr/0028-supply-runtimes-and-tools-from-pinned-nix.md): for each entry and architecture (`x86_64-linux`, `aarch64-linux`), the store path of the build's `out` output (the only output a server realises), its version, closure size and closure download size, plus the pinned Nix installer release and its SHA-256 for each architecture. It is generated, never edited by hand. Its only inputs are `runtimes/catalog_pins.json`, which names the Nix release, the pinned nixos release channel whose head the lock's freshness is judged against, and the nixpkgs revisions, oldest first, each with its source tarball's SHA-256 (from `nix-prefetch-url --unpack`) and its entries (kind and attribute path), and the evaluation in `runtimes/catalog.nix`.

`python -m runtimes.lock_generation generate` evaluates every pinned revision for both architectures with `nix-instantiate`, reads closure sizes from cache.nixos.org with `nix path-info --closure-size`, downloads both installer tarballs to hash them, and writes the lock. It needs Nix and runs in CI, or in the official `nixos/nix` container. The newest revision's builds are offered; a build only an earlier revision produces is retired, so it is still recognized and never offered. The pins' optional `held` field is the one exception: it names an entry the newest revision leaves out and the last revision that names it, and that build stays offered until the entry moves. Builds are retired, never removed: generation refuses a lock that would drop a build the previous lock lists, so an older revision stays pinned for as long as its builds may be on servers. Changing the catalog means editing the pins and regenerating the lock in the same pull request, then regenerating `docker/disposable-server/mirror-manifest.json` with `mirror.sh -- generate` so the native scenarios mirror the new closures, and re-recording every transcript because the pins enter their provenance.

`python -m runtimes.lock_generation freshness` judges the lock's nixpkgs revision against the pinned channel's head from channel and commit metadata, never file dates: the head comes from `channels.nixos.org/<channel>/git-revision` and both commits' dates from the [GitHub commits API](https://docs.github.com/en/rest/commits/commits#get-a-commit). It refuses a lock more than 14 days behind the head, so PHP and Caddy security fixes cannot wait unnoticed for a Barectl release. `python -m runtimes.lock_generation realise <architecture>` realises every offered build the way a server does, [`nix-store --realise`](https://nix.dev/manual/nix/latest/command-ref/nix-store/realise) with `max-jobs = 0` and `fallback = false`, then reports one line per build, the closure's store-path count, unpacked size, the summed per-entry downloads (shared closures counted per entry), wall time and that no derivation was built; success under those options proves the whole closure came from the cache.

The `Runtime catalog` workflow (`.github/workflows/runtime-catalog.yml`) runs on pull requests and pushes to `main` that change those files, on an x86_64 and an arm64 runner. It fetches the base branch, then installs Nix (`.github/install-pinned-nix.sh`): `python -m runtimes.lock_generation installer <architecture>` validates the lock under review, builds the release URL from its pinned version, and accepts its SHA-256 only if it equals the base branch's lock for the same release or, for a new release, the `.sha256` file published beside the tarball on releases.nixos.org; the script checks the download against that digest before running it. `check` then regenerates the lock and fails with a diff unless it is byte-identical to the committed one, which catches a hand edit, judging retirement against the base branch's lock, so dropping a revision and regenerating still fails. On failure the job uploads the regenerated lock as an artifact. `drift` checks every locked build, offered or retired: `nix path-info --recursive` and `nix store verify --no-contents --recursive` against cache.nixos.org with only its published key must find the whole closure with valid signatures. It prints one line per build and fails when one is missing. In the pull-request job `drift`, `freshness` and `realise` only report ([ADR 0033](adr/0033-prove-real-behavior-in-two-test-layers.md)); the same workflow runs them daily and on dispatch as its own job, which fails the run when a closure loses its signed metadata, when the lock falls more than 14 days behind the channel head, or when the catalog cannot be realised on x86_64 without building, and gates no pull request. These two `nix` subcommands are experimental and run only in this tooling; servers never use them. Sources: [`nix path-info`](https://nix.dev/manual/nix/latest/command-ref/new-cli/nix3-path-info), [`nix store verify`](https://nix.dev/manual/nix/latest/command-ref/new-cli/nix3-store-verify), [`nix-store --realise`](https://nix.dev/manual/nix/latest/command-ref/nix-store/realise), [channels.nixos.org](https://channels.nixos.org), [the GitHub commits API](https://docs.github.com/en/rest/commits/commits#get-a-commit), [`builtins.fetchTarball`](https://nix.dev/manual/nix/latest/language/builtins#builtins.fetchTarball), [installing a binary distribution](https://nix.dev/manual/nix/latest/installation/installing-binary).

### Native-affecting paths

`.github/native-exempt-paths` lists the paths whose changes cannot affect the native suites, one shell pattern per line where `*` also matches `/`: Markdown files, `docs/`, `LICENSE`, `.gitignore`, the Git hooks and the lint-only configuration of Stylelint, Knip and Vulture. Every other path is native-affecting, so a new directory or file counts until it is listed. `docker/disposable-server/native-paths.sh` applies the list for both the pre-push reminder and CI.

The `paths` job of the `Native` workflow compares each pull request's head with its base. With no native-affecting change, the `native` check passes at the exempt-path step. Otherwise the `scenarios` shards run and the `native` job passes only when they do; that job is the one required check. The workflows use no path filters, because GitHub leaves the checks of a workflow skipped by path filtering pending, which blocks a pull request that requires them.

## Code comments

A comment is allowed only where the code cannot make the business logic clear: a rule, constraint or upstream behaviour that names and structure cannot express. Comments that restate the code, narrate steps, repeat identifiers or describe history are removed in review.

Business rules have one home: an ADR in `docs/adr/` or another document in `docs/`. When code depends on such a rule and a reader needs the pointer, reference the document, for example `# docs/adr/0006-use-native-bootstrap-execution.md`, rather than restating the rule in several files. Docstrings follow the same rule.

## Dead-code checks

Run `uv run vulture` for Python and `npm run deadcode` for JavaScript and TypeScript. Both commands fail on findings and run in CI. `npm run check` includes the frontend command.

For a managed worktree whose absolute path contains `.codex`, the metadata exclusion can match the whole checkout. Run Vulture against a clean tracked-file archive outside that path before treating its exit status as validation; retain the same configuration and confidence threshold.

Vulture 2.16 scans the repository, including tests, settings and migrations. It excludes virtual environments, installed npm packages, Git and local agent metadata, collected static files and generated bundles. The 60% threshold includes unused functions, classes and attributes. Raising it to 100% would miss those cases. Ruff also reports unused imports and local variables.

`vulture_allowlist.py` records the current settings, deployment callables, URL configuration, app registration, middleware, system check, template tag, form fields and options, template-read attributes, ORM fields and constraints, migration metadata and test hooks that Django reads indirectly. Its references stay under `TYPE_CHECKING`, and mypy checks them. Review each addition against a real framework or template use. Do not generate and accept a blanket allowlist from the findings. Vulture also recognizes some unittest conventions itself.

Vulture compares names across scopes. A reference can hide an unrelated unused symbol with the same name, and dynamic calls can produce false positives. Passing the gate does not prove every Python file is reachable. Check URLs, templates, registrations and tests before deleting reported code.

Knip 6.38.0 checks unused files, exports and dependencies beyond TypeScript's unused-local checks. Its Stylelint and Vite plugins discover the tooling entry files. `knip.json` registers the three Vite entries that templates load, `frontend/main.ts`, `frontend/uswds-init.ts` and `frontend/jobs-time.ts`. The project glob includes first-party JS/TS and Sass throughout the repository, so adding an orphan file fails. Knip follows Sass `@use` and `@forward`, which is how it sees the Inter package. Vendor files and generated bundles are excluded. Register new template entry points in both `vite.config.ts` and `knip.json`. Do not mark every source file as an entry point. These checks do not establish whether CSS selectors or Django templates are unused.

These tools and the 60% threshold are Barectl choices based on their maintainers' documentation, not Django recommendations.

## Package security

Django's official system checks inspect framework configuration. `manage.py check --deploy` adds deployment checks, and Django recommends running it against production settings. It does not query package vulnerability advisories. The official documentation reviewed for this setup does not provide a Django-native dependency vulnerability scanner.

The existing `uv run pip-audit --strict` audits installed Python packages, including development tools. CI installs the locked environment first. pip-audit is a PyPA project, not a Django tool. `npm run audit:dependencies` uses exact-pinned audit-ci to audit the complete locked npm dependency tree, including development tools. It prints the full npm report and fails at low severity or higher, with two owner-accepted advisory IDs ignored in the npm script. The decisions and reassessment conditions are in the [braces review](braces-advisory-review.md#required-audit-policy) and [picomatch review](picomatch-advisory-review.md). Other advisories and registry errors remain failures. Both jobs require registry or advisory-service access. Keep their failures visible; do not use blanket vulnerability ignores or automatic fixes in CI. A policy pass does not mean the raw audit has zero findings.

An audit reports known advisories for the installed versions. It does not prove that a dependency is safe or that the application uses it securely. Run Django's deployment checks with the real deployment settings before hosting. The development CI settings deliberately enable debug mode and do not represent a production security review.

## Frontend policy

The checkers analyze the tooling configuration, the browser TypeScript in `frontend/` and the Sass theme. The source globs automatically include new first-party JS/TS and Sass files. See `docs/frontend-assets.md` for the asset pipeline.

- TypeScript enables `strict`, checked indexed access, exact optional properties, explicit overrides, return-path checking, unused-code detection, unreachable-code errors, side-effect import checking, and declaration-file checking. JavaScript tooling also uses `checkJs`. `frontend/tsconfig.json` extends those options with Vite's bundler resolution and client types. `vp check` type-checks both projects with each folder's own `tsconfig.json`, independently of asset bundling, because Vite only strips types. `knip.json` lists both projects for Knip's TypeScript plugin.
- USWDS publishes its component behaviors as untyped CommonJS. `frontend/types/uswds.d.ts` declares only the lifecycle methods Barectl calls.
- Vite+ runs Oxlint from the `lint` block of `vite.config.ts` with type-aware rules, every one an error. Oxlint's correctness category is enabled in full, including for TypeScript files; the explicit rules carry over the rest of typescript-eslint's `strictTypeChecked` preset, and the TypeScript override keeps its `no-undef`, `no-redeclare`, `no-var` and `prefer-*` adjustments. Unused disable directives are errors. Explicit `any`, unsafe values, floating promises, incomplete switches, and unexplained suppression directives are rejected. Oxlint does not implement `no-generated-empty-object-type`; `no-dupe-args` and `no-octal` are covered by strict mode. This stricter rule set is a deliberate Barectl policy based on the user's request, not the upstream default for every project.
- `vp check` also runs Oxfmt from the `fmt` block. Its `ignorePatterns` leave Django templates to djLint, Python's TOML to its own tooling, and Markdown unformatted.
- Type checking and Oxlint's type-aware rules run on `tsrs`, the Rust port of the TypeScript 7 compiler bundled with Vite+ (`7.1.0` in Vite+ 1.12.0), so the TypeScript version follows the `vite-plus` pin; there is no separate `typescript` package. Node 24 and matching Node declarations are pinned by major; package versions are exact and lockfiles are committed when the changes are committed.
- Stylelint uses `stylelint-config-standard-scss` for `frontend/**/*.scss`. Barectl changes one rule: class names may use the USWDS BEM form `block__element--modifier`. Generated bundles and third-party USWDS sources are not Barectl source.
- The browser tests exercise rendered pages, HTMX 4 requests and USWDS behavior against the production build, and startup and fragment updates against the Vite development server. They check keyboard access, focus, error association and layout, but do not replace a full accessibility audit. Template linting does not prove context-variable correctness or accessibility.

These stricter flags and the selected Ruff rule families are Barectl policies chosen for the user's requirements, not universal upstream defaults. Future packages and versions must be verified against their official documentation before installation.

## Sources consulted

- [django-stubs setup and compatibility](https://github.com/typeddjango/django-stubs)
- [mypy configuration](https://mypy.readthedocs.io/en/stable/config_file.html)
- [mypy runtime generic-class guidance](https://mypy.readthedocs.io/en/stable/runtime_troubles.html#using-classes-that-are-generic-in-stubs-but-not-at-runtime)
- [Ruff configuration](https://docs.astral.sh/ruff/configuration/) and [rule catalog](https://docs.astral.sh/ruff/rules/)
- [djLint configuration](https://djlint.com/docs/configuration/) and [lint rules](https://djlint.com/docs/linter/)
- [Django system checks](https://docs.djangoproject.com/en/6.1/topics/checks/)
- [TypeScript strict mode](https://www.typescriptlang.org/tsconfig/strict.html), [indexed access](https://www.typescriptlang.org/tsconfig/noUncheckedIndexedAccess.html), and [optional properties](https://www.typescriptlang.org/tsconfig/exactOptionalPropertyTypes.html)
- [Vite TypeScript behavior](https://vite.dev/guide/features.html#typescript)
- [Django LiveServerTestCase](https://docs.djangoproject.com/en/6.1/topics/testing/tools/#liveservertestcase) and [async safety](https://docs.djangoproject.com/en/6.1/topics/async/#async-safety)
- [Playwright for Python](https://playwright.dev/python/docs/intro) and [continuous integration](https://playwright.dev/python/docs/ci)
- [Vite+ migration](https://viteplus.dev/guide/migrate), [lint](https://viteplus.dev/guide/lint), [format](https://viteplus.dev/guide/fmt) and [check](https://viteplus.dev/guide/check)
- [Stylelint getting started](https://stylelint.io/user-guide/get-started/)
- [typescript-eslint strict presets](https://typescript-eslint.io/users/configs/#strict-type-checked), the origin of the ported rules
- [PyPA pip-audit](https://github.com/pypa/pip-audit), [npm audit](https://docs.npmjs.com/cli/v11/commands/npm-audit/) and [audit-ci 7.1.0](https://github.com/IBM/audit-ci/blob/v7.1.0/README.md)
- [Vulture usage, confidence levels and false positives](https://github.com/jendrikseipp/vulture)
- [Knip setup](https://knip.dev/overview/getting-started), [configuration](https://knip.dev/reference/configuration), and [entry files](https://knip.dev/explanations/entry-files)
- [Django deployment checks](https://docs.djangoproject.com/en/6.1/ref/django-admin/#cmdoption-check-deploy) and [deployment checklist](https://docs.djangoproject.com/en/6.1/howto/deployment/checklist/)

For current Django documentation retrieval and the MCP finding, see `docs/documentation-sources.md`.
