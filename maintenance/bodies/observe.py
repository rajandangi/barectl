"""Read a server's maintenance schedules from files, systemd and the journal (#623).

One bounded root read. It runs nothing and judges nothing: the controller recognizes the
fixed form.
"""

import hashlib
import json
import pathlib
import stat
import subprocess
import sys

from maintenance.convention import (
    MAINTENANCE_GROUPS,
    MAX_MAINTENANCE_PAYLOAD,
    maintenance_unit,
    schedule_file,
)

SHOWN = ("LoadState", "ActiveState", "UnitFileState", "NextElapseUSecRealtime")
# A run prints one line per step and one result; older runs are beyond this tail.
JOURNAL_LINES = "200"
BOOT_ID = "/proc/sys/kernel/random/boot_id"


def read_file(path: str) -> str | None:
    """A root-owned regular file's text, ``""`` for an unsupported one, ``None`` if absent."""
    target = pathlib.Path(path)
    try:
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            return ""
        return target.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError, NotADirectoryError:
        return None
    except OSError:
        return ""


def native(*argv: str) -> str:
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)  # noqa: S603 - fixed native argv
    return completed.stdout if completed.returncode == 0 else ""


def shown(unit: str) -> dict[str, str]:
    output = native(
        "/usr/bin/systemctl",
        "show",
        "--no-pager",
        "--timestamp=unix",
        *(f"-p{name}" for name in SHOWN),
        unit,
    )
    values = dict.fromkeys(SHOWN, "")
    for line in output.splitlines():
        key, separator, value = line.partition("=")
        if separator and key in SHOWN:
            values[key] = value[:200]
    return values


def last_run(unit: str) -> dict[str, object] | None:
    """The newest run's own result line, or that run without one when it was cut short."""
    output = native(
        "/usr/bin/journalctl",
        "--no-pager",
        "--quiet",
        "--output=json",
        "--output-fields=MESSAGE,_SYSTEMD_INVOCATION_ID",
        "--reverse",
        "--lines=" + JOURNAL_LINES,
        "_SYSTEMD_UNIT=" + unit,
    )
    newest: dict[str, object] | None = None
    boot = pathlib.Path(BOOT_ID).read_text(encoding="ascii").strip().replace("-", "")
    for line in output.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message, invocation = entry.get("MESSAGE"), entry.get("_SYSTEMD_INVOCATION_ID")
        if not isinstance(message, str) or not message.startswith("barectl-"):
            continue
        if newest is None:
            # journalctl prints the boot of every entry, whatever fields are asked for.
            this_boot = entry.get("_BOOT_ID") == boot
            newest = {"invocation": invocation, "at_us": 0, "result": "", "this_boot": this_boot}
        if invocation != newest["invocation"]:
            break
        newest["at_us"] = newest["at_us"] or int(entry.get("__REALTIME_TIMESTAMP", "0"))
        if message.startswith("barectl-result "):
            newest["result"] = message.removeprefix("barectl-result ")[:8192]
            break
    if newest is not None:
        del newest["invocation"]
    return newest


def group_row(group: str) -> dict[str, object]:
    script = read_file(schedule_file(group, "script"))
    payload = read_file(schedule_file(group, "payload"))
    return {
        "service": read_file(schedule_file(group, "service")),
        "timer": read_file(schedule_file(group, "timer")),
        "script_sha256": None if script is None else hashlib.sha256(script.encode()).hexdigest(),
        "payload": None if payload is None else payload[:MAX_MAINTENANCE_PAYLOAD],
        "timer_show": shown(maintenance_unit(group, "timer")),
        "service_show": shown(maintenance_unit(group, "service")),
        "last": last_run(maintenance_unit(group, "service")),
    }


if __name__ == "__main__":
    sys.stdout.write(
        json.dumps({group: group_row(group) for group in MAINTENANCE_GROUPS}, sort_keys=True)
    )
