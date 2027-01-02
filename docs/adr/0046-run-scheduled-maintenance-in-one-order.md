# Run scheduled maintenance in one order

Accepted on 2027-01-02 for [#623](https://github.com/rajandangi/barectl/issues/623) and
[#640](https://github.com/rajandangi/barectl/issues/640). It extends the schedule of
[ADR 0045](0045-update-runtimes-on-the-server-from-the-signed-channel.md) to every group of
server maintenance: runtimes and tools, the restart
([#641](https://github.com/rajandangi/barectl/issues/641)) and Ubuntu's updates
([#642](https://github.com/rajandangi/barectl/issues/642)).

## Context

A server can keep Ubuntu packages, runtimes and tools updated, and restart when an update needs
it. Each can interrupt sites, and an operator may give them the same time. systemd starts timers
that are due together in no promised order, and a restart in the middle of an update would leave
it unfinished.

## Decision

**Each group has its own schedule.** A group has a day, a time and a time zone, one reviewed
Shared change, and one section in Server Settings. Jobs lists every schedule with its next run,
what its last run did, and why a run was skipped.

**One fixed order.** Ubuntu updates run first (`apt-daily-upgrade.service`), then runtimes and
tools (`barectl-maintenance-runtimes.service`), then the restart
(`barectl-maintenance-restart.service`). A run waits a few seconds for timers due at the same
moment, then waits while an earlier group is running or queued to start. It never waits for a
later one. An earlier group can also start while a run downloads, so a run that is about to take the
shared lock looks once more and waits with what is left of its limit. The wait is at most 1 hour for runtimes and 2 hours for the restart. When it ends, the
run changes nothing and reports why. The service's own time limit is the wait plus the time its
work may take.

**No late start.** A run does not take the server when its time limit leaves less than 30 minutes
for an installation. It reports that, and its schedule stays on.

**Waiting holds nothing.** A run waits before it takes the shared lock. Under the lock it reads
the server again, and leaves it alone during a Barectl change, an open confirm-or-revert window,
a site backup, offsite copy, check or cleanup, or an APT run, or when its own schedule was
changed or paused. The next run tries again. Ubuntu's service is the exception: it takes only
APT's locks, starts at its time, and does not wait for Barectl's lock.

**Only Barectl or a shutdown stops a run.** An Ubuntu update can replace a library that a waiting
run has loaded. needrestart then runs `systemctl restart` for the run's service and waits for it,
while the new run waits for that same Ubuntu update. The services therefore set
`RefuseManualStop=yes`, which needrestart reads and respects; its configuration stays as Ubuntu
ships it. systemd then refuses `systemctl stop` and `systemctl restart`, and a shutdown still stops
the run. Changing or turning off a schedule holds the shared lock, so a run has changed nothing
yet: it sends the run SIGTERM, and after 30 seconds ends all its processes with SIGKILL. An
administrator stops a run with
`systemctl kill --kill-whom=main --signal=TERM barectl-maintenance-<group>.service`.

**One result for each run.** A run ignores SIGTERM from the moment it starts to report. An earlier
SIGTERM is answered once, with its own reason or a rollback. A failed look at an earlier group
counts as still running, within the same limit. The restart is the exception: it has to report
before the server goes down, so it reports that a restart was asked for, and reports again when the
server stays up. The newest result counts. A SIGTERM after its first result ends it, because a
shutdown sends one.

**Restart.** A Barectl timer, in the same form as the runtime schedule. The run checks
`/run/reboot-required` after the wait, because an update in the same window can create it. It
also takes APT's own front-end lock.

**Ubuntu updates.** `apt-daily-upgrade.timer` and unattended-upgrades stay the only mechanism.
Barectl adds a timer drop-in for the time and one APT configuration file for the package groups.
Security and other updates are chosen separately and share one time. Turning updates on without a
time keeps Ubuntu's own timing. The file sets `APT::Periodic::Unattended-Upgrade "always"`: with
`"1"`, `apt.systemd.daily` skips a second run on the same calendar day in the server's zone.

**Tools.** Caddy, HAProxy, Composer, WP-CLI and restic join the PHP and Node.js schedule. A run
keeps Caddy, Composer and WP-CLI on their major version, and HAProxy and restic on their minor
version.

**End of a Nix release.** The channel stops changing, so a run finds nothing newer. The page shows
the date and asks the operator to upgrade Barectl.

## Alternatives considered

- **One shared window for all groups.** Rejected: an operator may want security fixes daily and a
  restart only on Sunday.
- **`After=` between the services.** Rejected: systemd orders only jobs that are queued together,
  and it would wait without a limit and without a reason the operator can read.
- **`ConditionPathExists=/run/reboot-required`.** Rejected: systemd checks it before the wait, so
  it misses a restart that an update in the same window needs.
- **unattended-upgrades' own `Automatic-Reboot`.** Rejected: it has no weekly day or time zone and
  does not check for Barectl's own work.
- **A needrestart exception for Barectl's services.** Rejected: it changes another package's
  configuration for what one line in Barectl's own unit already does.

## Consequences

- A long earlier group can make a later one skip a day. The reason is in Jobs.
- Every run starts its work a few seconds after its time.
- A schedule keeps the program that installed it, as in ADR 0045.

## Sources

- [systemd.unit](https://www.freedesktop.org/software/systemd/man/latest/systemd.unit.html):
  `After=`, `ConditionPathExists=` and `RefuseManualStop=`.
- needrestart 3.11-1ubuntu2.26.04.1, `/usr/sbin/needrestart`: `systemd_refuse_restart`.
- [systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html) and
  [systemd.service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html):
  `AccuracySec=` and `TimeoutStartSec=`.
- [unattended-upgrades](https://github.com/mvo5/unattended-upgrades/blob/master/README.md).
