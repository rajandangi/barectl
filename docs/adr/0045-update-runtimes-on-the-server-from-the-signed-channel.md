# Update runtimes on the server from the signed release channel

Accepted on 2027-01-02 for [#623](https://github.com/rajandangi/barectl/issues/623). Amends
[ADR 0028](0028-supply-runtimes-and-tools-from-pinned-nix.md), which let a fix reach a server
only through a Barectl release, and
[ADR 0035](0035-one-change-engine-with-effect-derived-consent.md), whose Shared reviews name a
fixed site list. [ADR 0024](0024-admit-exact-reviewed-upgrade-transactions.md) is unchanged:
it covers Ubuntu packages.

## Context

A PHP or Node.js security release should reach a server without waiting for a Barectl release
and an operator. Nothing but the server runs while the dashboard is closed, and no Barectl
agent may be installed on it. The server therefore needs a source of newer builds it can trust
by itself, and a controller needs a way to recognize a build its catalog lock does not list.

## Decision

**One reviewed schedule.** An Administrator turns updates on for a server with one Shared
change: daily or weekly, a time and an IANA time zone. The review names the installed versions
and the sites that use them. It agrees to newer builds of the installed release lines only, and
it covers sites added later. The change publishes one systemd timer, one service, the program
and its payload under `/etc/barectl/maintenance/`. These are configuration, not a record:
discovery reads the schedule, its next run and its last result from the units, systemd and the
journal. Each other group of maintenance has its own schedule, and the groups run in one order
([ADR 0046](0046-run-scheduled-maintenance-in-one-order.md)).

**The tested channel is the source.** The server resolves `channels.nixos.org/<channel>` once to
an exact release. It downloads that release's `store-paths.xz`, and stops when every installed
build is in the list. Otherwise it downloads the same release's `nixexprs.tar.xz` and evaluates
the lock's own package attributes as `nobody`, in restricted mode, against Nix's dummy store. A
build is taken only when it is in the release's list, belongs to the same release line and is
not older. An equal version with another store path is a rebuild and is taken. The channel name
comes from the reviewed payload, so a run never moves to another Nix release.

**The signature is the recognition.** A build outside the lock is recognized when its store
name matches its entry and release line, it carries a valid `cache.nixos.org` signature and it
is not content-addressed. The server checks this offline with `nix store verify`. Every
controller that has this rule gets the same answer, so no list of installed builds is kept.
**Update available** never offers a build that is older than an installed one.

**Tools have release lines too.** The same rule recognizes a tool build outside the lock, so a
newer tool never makes the host or its sites look unmanaged
([#643](https://github.com/rajandangi/barectl/issues/643)):

| Tool | Release line | Why |
| --- | --- | --- |
| Caddy | major version 2 | fixes are published only for the newest minor release |
| HAProxy | branch 3.3 | each branch is maintained separately, and 3.5 stops existing sites ([#625](https://github.com/rajandangi/barectl/issues/625)) |
| Composer, WP-CLI | major version 2 | both follow semantic versioning |
| restic | minor version 0.20 | before 1.0, a minor release can change behavior |

Every restic 0.18 build Barectl offered is in the lock, and the channel has no newer one, so an
unlisted 0.18 build stays unknown. The FastCGI client has no release line: only listed builds
are recognized.

**The schedule updates the tools too.** One search and one review cover runtimes and tools, and
each tool is its own update. A tool whose channel has only another release line is held: the run
reports it and still succeeds. Before the lock, each build must run and report its version.
Composer and WP-CLI do so under every installed PHP. A new Caddy validates the live
configuration, and a new HAProxy checks every site's; both are checked again under the lock. A
Caddy or HAProxy update then restarts the service, as the reviewed update does, and compares each
site's answer at its readiness path with the one it gave before, which is asked again for a few
seconds when it does not pass. HAProxy restarts one site at a time and stops at the first failure.
The previous build returns, and the schedule stays paused, when a site that passed no longer
passes, when a site that gave any HTTP status gives none, or when Caddy itself gives no answer on
port 80 for a name no site has. The standard Caddyfile always answers that name, so a silent Caddy
is found also on a server without sites or with only failing ones. A Caddy that gives no answer
before the update is left alone, because nothing could then tell a good new build from a broken
one. A site that fails its check before and after the update, but still gives an HTTP status if it
gave one, is reported and causes no rollback. Sites stop answering for a moment during these
restarts, and the review says so.

**A rollback serves first and cleans up last.** The previous build is selected and every service
runs it again before the failed build's generation is deleted. A deletion that fails is reported
and stops nothing.

**PHP and phpredis move together.** Both come from one release, are loaded together before any
site moves, and are kept from garbage collection by their own profiles.

**The same switch as a reviewed update.** Each site moves to the other installed PHP version and
back through [ADR 0038](0038-drain-site-php-through-private-haproxy.md)'s drain. A server whose
only PHP version has sites keeps it and says why; Node.js updates still run.

**Downloads hold nothing.** The run finds, downloads and tests builds before it takes the shared
lock. It waits a bounded time for the lock, then reads the server again. It leaves the server
alone when another change, an open revert window, package maintenance or a site backup is active,
or when the schedule was changed or paused while it was downloading. It holds every affected
site's deployment lock from before the first move until the last, so no deployment can start
between a site's two moves.

**Nothing changed means try again; a failed change means stop.** A run that changed nothing
reports why, and the next run tries again. A run pauses the schedule before its first change
and turns it on again when every update ended well. A run that fails or is stopped puts the
previous build and every site back and leaves the schedule paused; a site that cannot return
keeps its PHP version and does not hold back the others. A run that is killed, or cut off
by a reboot or a power loss, cannot put anything back: systemd refuses to start services during
a shutdown. During a PHP update its sites keep serving from the version they were on; during a
Caddy or HAProxy restart they can be down. The paused schedule keeps a later run from reporting
success over them. Reverting a PHP build also pauses the schedule,
so the next run does not install the same build again. Resuming is a reviewed change.

**Missed time.** systemd evaluates the schedule in its time zone. A local time the clock skips
does not run that day, a repeated time runs once, and a run missed while the server was off is
not made up.

## Alternatives considered

- **Hydra's latest finished build.** Rejected: it may not have passed the channel's tests, and
  parallel lookups were refused with HTTP 429.
- **The store-path list alone.** Rejected: it names neither the architecture nor the attribute.
- **An allow-list published by Barectl.** Rejected: a server would depend on a Barectl service.
- **A marker file naming installed builds.** Rejected: a second record can disagree with the
  store, and another controller would have to trust it.
- **Holding requests in the site proxy on a one-PHP server.** Deferred: it changes every site's
  proxy configuration.

## Consequences

- A fix reaches a server when the NixOS channel has tested it, not when Barectl releases.
- The server trusts the channel's choice of build. The signature proves who built a path, not
  that it is the newest. An older version is refused, but a rebuild of the same version carries
  no order: an attacker who controls the channel host could offer an older signed rebuild of the
  installed version, and nothing else.
- Sites cannot be deployed while an update moves them. The deployment is refused and can be
  repeated when the run ends.
- A search for updates needs 2 GB of free disk space for a short time. Evaluating the packages
  took about 0.3 s and 174 MB of memory on arm64; a container limited to 256 MB could not unpack
  the release.
- A controller without this rule reports an automatic build as unknown. Every controller is
  upgraded before automatic updates are turned on.
- A schedule keeps the program that installed it. A controller whose program differs shows the
  schedule and asks for a new review; it never replaces it silently.

## Sources

- [Nix channels](https://nix.dev/manual/nix/2.35/command-ref/nix-channel) and the
  [NixOS release files](https://releases.nixos.org/?prefix=nixos/).
- [`nix store verify`](https://nix.dev/manual/nix/2.35/command-ref/new-cli/nix3-store-verify):
  signatures and content-addressed paths.
- [`restrict-eval`](https://nix.dev/manual/nix/2.35/command-ref/conf-file#conf-restrict-eval).
- [systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)
  and [systemd.time](https://www.freedesktop.org/software/systemd/man/latest/systemd.time.html).
