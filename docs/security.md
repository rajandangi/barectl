# Security checks

A server's **Security** section reports what
Barectl could read about its exposure. The standard firewall can be turned on and extra
ports allowed or removed, key sign-in required, automatic updates turned on or off, Ubuntu
updates checked for and installed, and the server restarted. The Web runtimes
check links to the existing catalog update in Advanced.

## What it reads

Discovery reads the checks through the fixed root path (`discovery/root_read.py`): root, or
the exact passwordless sudo authorization. Without either, every check says "Could not
check" with that reason. It never prompts and never falls back to an unprivileged guess.
Each fixed read checks identity and, when needed, lists authorization for that exact read
and executes it in one SSH call. Identity and sudo permission are checked afresh for every
read. Authorization output is discarded so it cannot consume the read's output budget.

| Check | Evidence |
| --- | --- |
| Firewall | UFW package and service state, `ufw status verbose`, `ufw show added`, `ufw.conf`, the IPv6 setting and digests of `before.rules` and `after.rules`; firewalld, Docker, nftables and iptables for another manager. |
| Firewall listeners | `ss -Hlnptu` listeners, compared with the effective SSH ports, 80/tcp, 443/tcp and 443/udp, as part of the Firewall check. |
| SSH sign-in | `sshd -T` effective settings and `sshd -T -C` for each login account on this connection, `ssh.socket` listen values, accounts with a login shell and no `authorized_keys` readable to that account, and OpenSSH's per-source penalties. |
| Automatic security updates | `apt-config dump`, the two `apt-daily` timers, the `50unattended-upgrades` conffile digest, Barectl's two files, the journal of `apt-daily-upgrade.service` and the unattended-upgrades log. |
| Ubuntu updates | `apt-get -s upgrade --with-new-pkgs`, `apt-cache policy`, `apt-mark showhold` and the newest package-list index time, without refreshing the lists. |
| Restart needed | `/run/reboot-required` and `/run/reboot-required.pkgs`. |
| Web runtimes | The existing runtime and foundation observations, compared with the catalog lock this release ships; each in-use runtime shows its profile build and age. |

Rules and settings in the supported shape are adopted whoever made them (ADR 0026).
Anything else is reported once as outside supported settings and would block only the
action that depends on it. A cloud provider's firewall is outside what Barectl can see,
and the section says so.

## Storage and presentation

The snapshot keeps one typed row per check with its own outcome, plus child rows for
firewall rules, listeners and waiting updates (ADR 0003). Opening the section reads only
the stored snapshot; it makes no SSH connection and queues no operation. The page says
when each check was read and whether a later connection check failed, using the same
freshness notice as the rest of the server page. It shows no score.

Engine detail, such as service state and configuration files, stays in
[Advanced](dashboard-workflows.md). The Caddy administration socket, its port 2019,
Nix users and OPcache protections come from the existing foundation and runtime
verdicts there.

## Upstream fixes and TCP reachability

**Check upstream fixes and reachability** requests fresh discovery through the same
worker as **Refresh server**. Only this action runs the additional checks. The Security
page keeps the last successful report for the current saved connection, with its completion
time. It shows the latest connection check's progress or failure alongside that report and
labels the report older while a later check is queued or running, after one fails, or after
one publishes a newer host snapshot. The next completed verification replaces the shown
report. A change to the saved connection hides results for the previous connection.
Opening the page or polling its fragment reads stored results and starts no network checks.

The advisory check looks up the observed Nix store path and server architecture in the
catalog, including retired builds, and recognizes a build outside it by its official signature. It reports unmatched profiles, unsupported versions
and recognized entries with no source, including separate PHP extensions. PHP's repository
advisories cover the PHP runtime and its bundled modules. The check can identify restic
when backup observations include its profile. The current runtime read may leave the
FastCGI client build unverified because it does not expose the installed profile path.

Node.js uses the [release index](https://nodejs.org/dist/index.json) and shows the newest
stable security release above the installed version on its major line. Barectl reads
[published upstream repository advisories](https://docs.github.com/en/rest/security-advisories/repository-advisories#list-repository-security-advisories)
for recognized builds of PHP, Composer, Caddy, FastCGI client, HAProxy, restic and WP-CLI.
The controller sends fixed HTTPS requests with generic client headers. It checks one
page per repository with up to four requests in flight. HTTPS setup uses a four-second
socket timeout. The controller's DNS resolver controls name resolution time. Once connected,
each request has a four-second deadline and a 2 MiB response limit. The report flags unread
pages, unavailable sources, rate limits, unsupported records and matches omitted at its
display limit. An empty result applies only to the supported records on the pages read.

The Security page shows the installed version, the upstream notice and its fixed version
when available. PHP fixes use the installed major and minor line. The offered build for
the same entry and architecture can reach the upstream fix, be older than the fix or be
absent. The comparison can also be unknown, for example when an advisory names no fixed
version. Matches use upstream version evidence. Nix builds may include backports, and this
check cannot verify an individual build's patch status. Review catalog updates through the
existing action in Advanced, which works independently of advisory availability.

The worker checks TCP from the Barectl controller host after SSH verifies the saved public
unicast IPv4 or IPv6 address. It connects directly to that numeric address. The worker
skips an SSH alias, a hostname, a nonpublic address or a scoped IPv6 address, and still
checks upstream advisories.

The worker includes the saved SSH port, 80 and 443 once each. It adds up to nine more
distinct ports from observed non-loopback TCP listeners, starting with the lowest port
number. The report counts extra ports omitted at the limit. If the worker could not read
the listeners, it checks only the standard ports and reports the coverage gap. It attempts
up to four connections at a time with a 1.5-second timeout per connection. Each connection
closes without sending application data.

The Security report shows when verification completed, the numeric destination and whether
each TCP connection was accepted, refused or inconclusive. It calls out accepted extra
ports. These results describe the controller host's network path to that address. A
controller on a different network can get different results. Provider rules and the
server's Firewall check are separate from this TCP evidence.

## Firewall

UFW 0.36.2 from the Ubuntu archive is the only supported firewall. The standard is UFW
active and enabled at boot, `IPV6=yes`, deny incoming, allow outgoing, deny routed, logging
low, and an allow rule for every effective SSH port on TCP, 80/tcp, 443/tcp and 443/udp, on
IPv4 and IPv6. 80/tcp serves certificate challenges and redirects visitors to HTTPS;
443/udp serves HTTP/3. A missing UFW is installed first through the exact APT transaction of
[ADR 0007](adr/0007-admit-exact-package-transactions-with-an-inline-apt-guard.md), naming
every package and version.

**Turn on firewall** is a kind of the one change engine ([ADR
0035](adr/0035-one-change-engine-with-effect-derived-consent.md)) and declares a server
effect, so it needs Shared consent and its site list is rechecked under the mutation lock.
It adopts rules in the supported grammar whoever added them; a rule outside it, an edited
`before.rules` or `after.rules`, firewalld, Docker installed, or another nftables or
iptables filter ruleset refuses firewall actions only. UFW's own chains and Docker's
internal DNS rules are not another manager.

The effective SSH ports are the `sshd -T` port lines, `ssh.socket`'s `ListenStream` values
and the ports sshd actually listens on. They must agree and include the port the server's
SSH daemon sees the verified connection on; otherwise every firewall action refuses.

**Allow a port** and **Remove a port** take one port or range, TCP or UDP, from anywhere or
from one IPv4 or IPv6 network. They are offered only while the standard holds. Standard
rules cannot be removed; removing an absent rule or adding a duplicate is "No changes
needed". Changes go only through `ufw` commands and the rule files are never edited.
Preparation runs each rule change with `ufw --dry-run`. It does not dry-run `ufw enable`:
ufw 0.36.2 writes `ENABLED=yes` to `/etc/ufw/ufw.conf` even under `--dry-run`, so the body
enables and validates the result under the lock instead.

### Confirm-or-revert

Every firewall change runs inside the five-minute window of [ADR
0023](adr/0023-change-server-access-with-native-confirm-or-revert.md). Its body saves a
root-only preimage of the UFW files under `/run/barectl/revert-<run>`, records whether UFW
was enabled, arms `barectl-revert-<run>.timer` with `systemd-run --on-active=300`, then
applies and validates. A failed body starts the revert service at once. The revert service
waits up to 120 seconds for the mutation lock, restarts on failure up to three times,
restores the preimage, and then runs `ufw reload`, or `ufw --force disable` when UFW was
disabled before.

After a successful run the worker opens a **new** verified connection, not the one that
watched the run, and runs one fixed confirmation under the mutation lock. It stops the
timer and removes the preimage only when the revert service has no invocation and an empty
control group. The run page shows the window outcome as **Kept**, **Put back** or **Not
known**, read from the timer, service, journal and preimage. A successful run whose window
is not confirmed is recorded as failed: the server puts the old firewall back on its own.
Every change payload refuses while a revert timer is active, its service is running or
failed, or a preimage remains. A restart inside the window keeps the new firewall and loses
only the automatic put-back.

## SSH sign-in

**Require key sign-in** writes `/etc/ssh/sshd_config.d/00-barectl-sign-in.conf` as
root:root 0644. It sets `PasswordAuthentication no`,
`KbdInteractiveAuthentication no` and `PermitRootLogin prohibit-password`. When the
verified Barectl connection signs in as a non-root user with the required sudo access,
it sets `PermitRootLogin no` instead. It does not change ports, listen addresses, users
or keys. Barectl leaves the server's `PerSourcePenalties` setting unchanged.

Preparation reads the effective `sshd -T` settings and checks `sshd -T -C` for each
account with a login shell using the current connection's client and server addresses
and port. It accepts the packaged `sshd_config.d/*.conf` include and `Match` conditions
limited to User, Group or all. Other includes or address, host and port dependent
conditions leave the SSH check unknown and refuse the change, because one controller
address cannot establish the policy for every connection. The confirm screen lists
login accounts whose `authorized_keys` is unreadable to that account. Site accounts
with `nologin` do not appear. Barectl refuses when it cannot read the accounts or check
their effective sign-in settings. An earlier drop-in that wins, or a supported `Match`
block that still allows passwords, makes verification fail.

This is a Shared server change in the same five-minute [confirm-or-revert](#confirm-or-revert)
window as the firewall. The body saves the prior drop-in or its absence, arms the timer,
writes the fixed file, runs `sshd -t`, and reloads an active `ssh.service`. If the body
or a new key connection cannot confirm the policy, the revert service restores the
prior file, runs `sshd -t` and reloads SSH. Both `ssh.socket` and `ssh.service` may be
enabled on Ubuntu 26.04; no socket restart is needed for this policy.

## Automatic Ubuntu updates

Ubuntu's own timer and unattended-upgrades install the updates; Barectl sets which ones and
when. Ubuntu's standard is its own package, enabled by default: `unattended-upgrades` installed,
both `APT::Periodic` values `"1"`, the package's allowed origins, no package blacklist,
`Unattended-Upgrade::Automatic-Reboot` false, and `apt-daily.timer` and
`apt-daily-upgrade.timer` enabled.

One change, **Change automatic Ubuntu updates**, serves two places:

- **Security** turns them on or off. **Turn on** means security updates at Ubuntu's own time,
  once a day. When something stopped updates that are on, **Resume** or **Repair** saves the
  choice the server holds once more.
- **Server Settings, Automatic Ubuntu updates** also chooses **Security updates**, **Other
  updates** or both, and a day, a time and a time zone. Both choices share one time. "Once a
  day, at Ubuntu's own time" keeps Ubuntu's timing.

| Choice | Installs from |
| --- | --- |
| Security updates | The four sources Ubuntu's package ships: the release pocket, `-security` and the two Expanded Security Maintenance suites. |
| Other updates | The release pocket and `-updates`. An update can need a new package from the release pocket. |
| Both | All five. |

Ubuntu also publishes most security fixes in `-updates`, so **Other updates** alone still
installs them there, and the review says so. It does not install the Expanded Security
Maintenance suites or a fix that is only in `-security`.

Ubuntu releases some `-updates` packages to a few servers first. Ubuntu's automatic updates do
not wait for a server's turn, so they also install an update that the Security page lists as
waiting for Ubuntu's rollout. The review says so.

The package lists keep Ubuntu's own refresh time. A run installs what the newest lists offer, so
an update published after the last refresh waits for the next run.

Server Settings and Jobs show the schedule, the next run and what the newest run installed. They
come from the server's timer, journal and log, so another controller shows the same. A run that
reported an error, was stopped while it installed, or left an update waiting for an answer about a
changed configuration file needs attention in Jobs. Held updates are named. With a chosen time, a
missed run is not made up, so a weekly schedule waits until the next week; with Ubuntu's own
timing, Ubuntu makes it up. Ubuntu's own timing runs once a calendar day, and a second start on
that day is not a problem.

Ubuntu's service takes only APT's locks. It does not wait for a Barectl change, so it can start
during one and restart the database while the change uses it. If Barectl is installing packages at
that moment, the run reports that it could not get the lock, and the next run tries again. A
change is never started while Ubuntu's run is active.

The change declares a server effect naming the sites read from current evidence, so it needs
Shared consent and its site list is rechecked under the mutation lock. Its review names the
[services](#services-a-review-names) an update can restart and the sites each one serves.
Automatic updates can
restart the database engine and the sites' object caches, so sites may pause briefly; they do not
restart Caddy, HAProxy or PHP from the Nix catalog. They do not restart the server either: an
update that needs a restart waits for **Restart server** or for
[Automatic restart](#automatic-restart). The exception is a server on which someone else set
Ubuntu to restart it after updates (`Unattended-Upgrade::Automatic-Reboot`). Security and Server
Settings then say only that, and updates cannot be turned on until it is undone.

These settings of someone else's are reported and left unchanged, and the review refuses to turn
updates on over them:

- other allowed origins, a package blacklist or a list of the only packages to update;
- an automatic restart, or an installation that waits for a shutdown;
- updates only on certain days, postponed updates, or Ubuntu's daily work switched off;
- a disabled timer, or a masked service;
- another change to either timer or its service, another interval for looking for updates or for
  installing them, or an edited Barectl file.

Security and Server Settings say what to undo and to check the server again. Both still offer
**Turn off** while updates are on, unless an interval is customized or Barectl's own file was
edited, because turning off would have to overwrite those. For an edited file they name the
commands that remove it, and for an interval the exact setting to remove.

Updates that are on but stopped need attention on every page: a stopped timer, a daily list
refresh that is stopped or switched off, and a change that did not finish. Ubuntu's own
`dpkg-reconfigure unattended-upgrades`, answered with No, only switches the list refresh off
while a chosen time is set, because Barectl's file still asks for the run. Barectl shows that
updates still install, and both saving the schedule and turning it off put it right.

When unattended-upgrades was removed while Barectl's files are still there, no update installs, and
the schedule is shown as paused. **Turn off** then removes the files, so that a later installation of
the package starts with Ubuntu's own settings. Without Barectl's files, a removed package counts as
off, whatever Ubuntu's own switch still says: **Turn on** installs the package again.

**Turn off** removes Barectl's two files and sets Ubuntu's own switch to off. Every other setting
is then what Ubuntu or the operator made it. The files and the order of the steps are in
[the native design](security-native-design.md#automatic-ubuntu-updates).

## Ubuntu updates

The check lists Ubuntu's waiting package updates, security updates first, with the age of
the package lists. Security means the candidate is published by the release's `-security`
suite, even when Ubuntu also copies it into `-updates`. Phased candidates are shown as
waiting for Ubuntu's rollout, held packages as held by an administrator, and an update that
would remove a package as blocked. The section never installs those.

**Check for updates** is its own change kind. It runs Ubuntu's `apt-get update` under the
shared mutation lock, changes no installed package, and then refreshes discovery so the list
age and waiting updates are read back from the server. A permitted operator sees it beside
the waiting updates and whenever the lists are more than a day old.

**Install updates** offers security updates only, or all installable updates. Its review
extends Phase B's exact APT transaction ([ADR
0024](adr/0024-admit-exact-reviewed-upgrade-transactions.md)): it names every selected
package at its candidate version with `--only-upgrade` and every new dependency, with the
download and installed sizes. Removals and downgrades refuse, as do an unfinished package
state and a package whose configuration file differs from dpkg's or ucf's recorded digest,
each with a reason. Held, phased and blocked updates stay listed as kept waiting and are
never installed. Only the authenticated Ubuntu 26.04 archive suites are accepted; Barectl
adds no source.

The confirm screen discloses the [services](#services-a-review-names) Ubuntu may restart and the
sites they serve. The
database engine and Valkey can restart, so their sites may pause briefly; SSH can restart
without affecting site traffic. Web serving and PHP come from Nix and are not restarted by
Ubuntu updates. The body rechecks the reviewed package state under the mutation lock and the
inline guard admits only the reviewed upgrade and new-package lines, so a list refresh, a
hold, a modified configuration file or a newly resolved dependency between review and apply
stops the run instead of installing more than was confirmed. A lost response is reconciled
from the unit's native evidence and never resubmitted.

Verification reads every installed version, `dpkg --audit`, the foundation's profile units
and each site's [readiness](sites.md#readiness). Discovery then reads the versions, the
waiting updates and any restart Ubuntu asks for from the server alone.

## Restart

**Restart server** is offered on the Restart needed check when `/run/reboot-required` is
present. Its review names the packages in
`/run/reboot-required.pkgs`, the sites, the [services](#services-a-review-names) that stop and
start, the expected downtime and the provider-console fallback. It is a Shared server change, so its site list
is rechecked under the mutation lock.

The engine's shared admission refuses while another Barectl change or a confirm-or-revert
window is active. Under the lock the body re-reads the restart-needed packages and refuses
if they changed. It also refuses while a site backup, copy, integrity check or cleanup, or
`apt-daily.service` or `apt-daily-upgrade.service` still has processes. Scheduled site tasks
and queue workers do not block: they stop with the server and start
again after boot. The body writes its one result line and then runs `systemctl reboot`.

Success means a **new boot identity** on a fresh verified connection. Verification then
requires the web server, every site's proxy and PHP, the database engine and every enabled
object cache to be running, and every site to answer its readiness path. No verified
connection within ten minutes closes the run as outcome unknown with provider-console
guidance. Barectl never retries a restart, so a broken boot is not made worse.

While **Automatic restart** is on, the check also shows when the server will restart by itself.

### Automatic restart

**Server Settings → Automatic restart** lets the server restart itself when Ubuntu needs it
([ADR 0046](adr/0046-run-scheduled-maintenance-in-one-order.md)). An Administrator turns it on,
changes it or turns it off through one Shared review: daily or weekly, a time and a time zone.
The review names the sites and services a restart interrupts, and says that scheduled tasks and
queue workers stop and start again and that nobody checks the result until Barectl next checks
the server.

At that time the server itself:

1. waits up to two hours for Ubuntu updates and runtime and tool updates to finish;
2. does nothing when `/run/reboot-required` is absent, and says that no restart was needed;
3. takes the shared lock and skips during a Barectl change, an open confirm-or-revert window, a
   site backup, copy, check or cleanup, or a package run, or when the schedule was changed or
   paused meanwhile;
4. takes the lock APT and dpkg use and keeps it until the shutdown begins, so no package
   installation can start before that; and
5. records its result, writes the journal to disk, skips if a site backup, copy, check or cleanup
   has started meanwhile, and restarts.

| What happened | What Server Settings and Jobs show |
| --- | --- |
| No restart was needed | The last run says so. |
| The server was busy | The reason, as needing attention. The next run tries again. |
| The server restarted | The server restarted, and Barectl did not check its sites. |
| The restart was asked for but did not happen | That it did not happen, as needing attention. |
| The run failed before it asked for a restart | That it stopped on a problem, as needing attention. |

The last result describes the last run,
not the last boot: a run that an administrator ends just before it asks for the restart reads as a
restart after any later one.

Without a controller, an administrator reads the schedule with
`systemctl list-timers barectl-maintenance-restart.timer`, its runs with
`journalctl -u barectl-maintenance-restart.service`, and pauses it with
`systemctl disable --now barectl-maintenance-restart.timer`.

## Services a review names

Ubuntu updates and a restart interrupt the same services, and every review names them in the same
words. Each site's object cache has its own service, `valkey-server@<site>.service`. It is named
whenever the site's cache is set up, also while it is stopped, because it can run again before the
change does. **Restart server** lists a cache that differs from Barectl's own setup as not set up
the way Barectl sets it up, and does not wait for it afterwards.

When the databases, the object caches or, for Ubuntu updates, the running services could not be
read, the review cannot name everything. Then:

- **Automatic Ubuntu updates** and **Automatic restart** cannot be turned on. They can still be
  turned off, except when the site list itself could not be read;
- **Restart server** says what could not be read and still restarts the server. An operator who
  watches the restart may need it most when a service does not answer.

## Limits

- The checks are a snapshot, not live status. A later failed or running connection check
  marks them stale without discarding the last readable evidence.
- The firewall, SSH sign-in, automatic updates, Ubuntu package updates and a
  server restart can be changed here.
- A firewall whose revert service fails is left for ordinary administration: every later
  change refuses while the failed service or its preimage remains, and Barectl never retries
  the revert.
- Installing updates is not reversible. Downgrades are refused, so recovery is ordinary
  administration or a backup. Installing updates does not restart the
  server; use **Restart server** or [Automatic restart](#automatic-restart).
- The newest log is Ubuntu's own retained output. A host without it shows that the history
  could not be read; Barectl does not reconstruct a result from another file.
- Web runtime fixes arrive through reviewed Barectl releases, not Ubuntu updates. The
  server can also update its runtimes and tools itself
  ([automatic updates](php-versions.md#automatic-updates)). The check links to the existing catalog update action rather than adding another path.
