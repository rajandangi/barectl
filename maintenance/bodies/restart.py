"""Restart the server on a schedule, only when Ubuntu asked for it (#641).

docs/security.md#automatic-restart. Appended to the shared run (maintenance/bodies/run.py),
which waits for updates in the same window first, so a restart those updates need is found here.
"""

import fcntl
import os
import signal
import subprocess
import time
from types import FrameType
from typing import Final

from maintenance.bodies.run import (
    RUN_FAILURES,
    Refused,
    ScheduledRun,
    explain,
    hold_server,
    report,
    run_maintenance,
    site_work_running,
)
from sites.bodies.common import stage

REBOOT_REQUIRED: Final = "/run/reboot-required"
# apt and dpkg both hold this file's lock for a whole transaction.
PACKAGE_LOCK: Final = "/var/lib/dpkg/lock-frontend"
# systemd stops this run first in a shutdown; an inhibitor can delay that for a short time.
SHUTDOWN_WAIT_SECONDS: Final = 300
# A failed request can still have been accepted, when only its answer was lost. Ubuntu lets an
# inhibitor delay an accepted one for 30 seconds (unattended-upgrades-logind-maxdelay.conf).
FAILED_REQUEST_WAIT_SECONDS: Final = 60


def restart_needed() -> bool:
    return os.path.exists(REBOOT_REQUIRED)


def hold_packages() -> None:
    """Keep apt and dpkg out until this process ends, or refuse while one of them works."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    # Never closed: closing any descriptor of the file would release the lock.
    descriptor = os.open(PACKAGE_LOCK, flags, 0o640)
    try:
        fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError, PermissionError:
        raise Refused("maintenance_packages") from None


def shutdown_began(_signum: int, _frame: FrameType | None) -> None:
    """systemd stops this run because the server is going down: its result is already right."""
    raise SystemExit(0)


def native(*argv: str) -> bool:
    try:
        subprocess.run(argv, stdin=subprocess.DEVNULL, timeout=120, check=True)  # noqa: S603 - fixed native argv
    except RUN_FAILURES as error:
        explain(f"{type(error).__name__}: {error}")
        return False
    return True


def restart(run: ScheduledRun) -> None:
    if not restart_needed():
        report("succeeded", "restart_not_needed")
        return
    hold_server(run)
    hold_packages()
    if not restart_needed():
        report("succeeded", "restart_not_needed")
        return
    stage("restart")
    # The next boot reads this line, so it is on disk before the server goes down.
    stops: list[int] = []
    report("succeeded", "restart_requested", on_stop=lambda signum, _frame: stops.append(signum))
    # systemd stops this run first in a shutdown, whoever asked for it: its result is then right.
    signal.signal(signal.SIGTERM, shutdown_began)
    if stops:
        raise SystemExit(0)
    # From here on the run reports again only when the server stays up; the newest result counts.
    if not native("/usr/bin/journalctl", "--sync"):
        report("refused", "maintenance_failed")
        return
    # Checks, cleanups and separate copies do not take the shared lock, so they can start late.
    if site_work_running():
        report("refused", "maintenance_site_work")
        return
    requested = native("/usr/bin/systemctl", "reboot")
    time.sleep(SHUTDOWN_WAIT_SECONDS if requested else FAILED_REQUEST_WAIT_SECONDS)
    report("partial", "restart_requested")


def run_schedule(path: str) -> None:
    run_maintenance(path, restart)
