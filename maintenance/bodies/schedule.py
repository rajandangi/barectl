"""Install or remove one group's maintenance schedule (#623, ADR 0045).

The reviewed change publishes this whole program, its payload, the service and the timer.
The timer then runs the same program with the payload's path, without any controller.
"""

import hashlib
import json
import os
import pathlib
import subprocess
import time

from automation.bodies.units import (
    current_text,
    daemon_reload,
    enable_timer,
    load_state,
    properties,
    publish_unit_file,
    remove_unit_file,
    reset_failed,
    systemctl,
    unit_file_state,
)
from maintenance.convention import (
    MAINTENANCE_KINDS,
    MAINTENANCE_ROOT,
    MAX_MAINTENANCE_PAYLOAD,
    maintenance_calendar,
    maintenance_payload,
    maintenance_unit,
    maintenance_unit_text,
    schedule_file,
)
from runtimes.bodies.masters import note_reload
from sites.bodies.common import result, run, safe, stage

# How long a run may take to end itself, and then systemd to end what is left of it.
STOP_SECONDS = 30
KILL_SECONDS = 10


def file_digest(path: str) -> str:
    text = current_text(pathlib.Path(path))
    return "absent" if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()


def schedule_state(group: str) -> dict[str, str]:
    """The installed files' digests and whether the timer is on, as a review records them."""
    observed = {kind: file_digest(schedule_file(group, kind)) for kind in MAINTENANCE_KINDS}
    observed["timer_state"] = unit_file_state(maintenance_unit(group, "timer")) or "absent"
    return observed


def pause_schedule(group: str) -> bool:
    """Turn the timer off and keep its files, so the page shows the schedule as paused."""
    timer = maintenance_unit(group, "timer")
    if load_state(timer) == "not-found" or unit_file_state(timer) != "enabled":
        return False
    systemctl("disable", "--now", timer)
    note_reload()
    return True


def unit_running(unit: str) -> bool:
    """Whether a run is under way, or waits in systemd's queue to start."""
    try:
        shown = systemctl("show", "-p", "ActiveState", "-p", "Job", unit)
    except OSError, ValueError, subprocess.SubprocessError:
        # systemd does not answer while an update restarts it; only an answer says it ended.
        return True
    values = dict(line.partition("=")[::2] for line in shown.splitlines())
    queued = values.get("Job") not in (None, "", "0")
    return queued or values.get("ActiveState") in ("activating", "deactivating")


def stop_run(unit: str) -> None:
    """Ask a scheduled run to end, then end it. ``systemctl stop`` is refused (ADR 0046).

    The caller holds the shared lock, so the run has not changed anything yet.
    """
    if not unit_running(unit):
        return
    for whom, name, seconds in (("main", "TERM", STOP_SECONDS), ("all", "KILL", KILL_SECONDS)):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            # Repeated, because a queued run can start after the first request.
            run(
                ["/usr/bin/systemctl", "kill", f"--kill-whom={whom}", f"--signal={name}", unit],
                check=False,
            )
            time.sleep(0.5)
            if not unit_running(unit):
                reset_failed(unit)
                return
    raise ValueError("The scheduled run did not stop.")


def stop_schedule(group: str) -> None:
    """Stop the timer, and a run that is still waiting or downloading."""
    if load_state(maintenance_unit(group, "timer")) != "not-found":
        systemctl("disable", "--now", maintenance_unit(group, "timer"))
        note_reload()
    if load_state(maintenance_unit(group, "service")) != "not-found":
        stop_run(maintenance_unit(group, "service"))


def publish_private(path: str, text: str) -> None:
    target = pathlib.Path(path)
    temporary = target.with_suffix(target.suffix + ".new")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        output.write(text)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(target)


def schedule_root() -> None:
    root = pathlib.Path(MAINTENANCE_ROOT)
    parent = root.parent
    for directory in (parent, root):
        directory.mkdir(mode=0o700, exist_ok=True)
        if not safe(str(directory), directory=True):
            raise ValueError("The maintenance directory is outside supported settings.")


def apply_schedule(source: str, document: dict[str, object]) -> None:
    """Apply one reviewed schedule. Two controllers' reviews name the files they read, so
    the second one to apply finds other files and changes nothing."""
    group = str(document["group"])
    stage("preflight")
    observed = schedule_state(group)
    if observed != document.get("observed"):
        result("refused", "evidence")
        return
    if document.get("state") == "off":
        stage("install")
        stop_schedule(group)
        for kind in MAINTENANCE_KINDS:
            path = schedule_file(group, kind)
            remove_unit_file(path, current_text(pathlib.Path(path)))
        daemon_reload()
        stage("verify")
        left = [
            kind for kind in MAINTENANCE_KINDS if pathlib.Path(schedule_file(group, kind)).exists()
        ]
        loaded = [kind for kind in ("service", "timer") if still_loaded(group, kind)]
        result(*(("partial", "maintenance_schedule") if left or loaded else ("succeeded",)))
        return
    frequency, weekday = str(document["frequency"]), str(document["weekday"])
    at, timezone = str(document["at"]), str(document["timezone"])
    expression = maintenance_calendar(frequency, weekday, at, timezone)
    try:
        run(["/usr/bin/systemd-analyze", "calendar", expression])
    except OSError, ValueError, subprocess.SubprocessError:
        result("refused", "maintenance_calendar")
        return
    payload = document.get("run")
    if not isinstance(payload, dict):
        raise ValueError("The reviewed schedule has no run.")
    stage("install")
    stop_schedule(group)
    schedule_root()
    publish_private(
        schedule_file(group, "script"), pathlib.Path(source).read_text(encoding="utf-8")
    )
    publish_private(
        schedule_file(group, "payload"),
        maintenance_payload(group, frequency, weekday, at, timezone, payload),
    )
    for kind in ("service", "timer"):
        path = schedule_file(group, kind)
        publish_unit_file(
            path, maintenance_unit_text(group, kind, expression), current_text(pathlib.Path(path))
        )
    daemon_reload()
    enable_timer(maintenance_unit(group, "timer"))
    stage("verify")
    shown = properties(maintenance_unit(group, "timer"))
    ready = (
        shown.get("ActiveState") == "active"
        and shown.get("UnitFileState") == "enabled"
        and shown.get("NextElapseUSecRealtime", "").removeprefix("@").isdigit()
    )
    result(*(("succeeded",) if ready else ("partial", "maintenance_schedule")))


def still_loaded(group: str, kind: str) -> bool:
    return load_state(maintenance_unit(group, kind)) != "not-found"


def run_payload(path: str) -> dict[str, object]:
    """The installed payload of a scheduled run, root-only and exactly in its own form."""
    text = current_text(pathlib.Path(path))
    if text is None or len(text) > MAX_MAINTENANCE_PAYLOAD or os.lstat(path).st_mode & 0o077:
        raise ValueError("The maintenance payload is outside supported settings.")
    value = json.loads(text)
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("run"), dict)
        or path != schedule_file(str(value.get("group")), "payload")
        or text
        != maintenance_payload(
            str(value.get("group")),
            str(value.get("frequency")),
            str(value.get("weekday")),
            str(value.get("at")),
            str(value.get("timezone")),
            value["run"],
        )
    ):
        raise ValueError("The maintenance payload is outside supported settings.")
    return value
