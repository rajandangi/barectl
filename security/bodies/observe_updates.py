"""Read Ubuntu's own update schedule and its newest run (#642).

docs/security-native-design.md#automatic-ubuntu-updates. One bounded root read over files,
systemd, the journal and unattended-upgrades' log. It changes nothing and judges nothing. It
runs as one program on the server, so it imports only the standard library.
"""

import gzip
import json
import pathlib
import re
import stat
import subprocess
import sys
import time

UPDATES_FILE = "/etc/apt/apt.conf.d/60barectl-automatic-updates"
TIMER_FILE = "/etc/systemd/system/apt-daily-upgrade.timer.d/60-barectl.conf"
TIMERS = ("apt-daily.timer", "apt-daily-upgrade.timer")
SERVICE = "apt-daily-upgrade.service"
SERVICES = ("apt-daily.service", SERVICE)
SHOWN = (
    "ActiveState",
    "FragmentPath",
    "DropInPaths",
    "NeedDaemonReload",
    "NextElapseUSecRealtime",
    "LoadState",
)
# systemd's own catalog: a start job began, finished and failed.
STARTING = "7d4958e842da4a758f6c1cdc7b36dcc5"
FINISHED = "39f53479d3a045ac8e11786248231fbf"
FAILED = "be02cf6855d2428ba40df7e9d022f03d"
LOG = "/var/log/unattended-upgrades/unattended-upgrades.log"
# When unattended-upgrades last succeeded; with interval "1" it runs once a calendar day.
STAMP = "/var/lib/apt/periodic/upgrade-stamp"
BOOT_ID = "/proc/sys/kernel/random/boot_id"
FILE_MODE = 0o644
MAX_FILE = 4096
MAX_LOG = 1024 * 1024
MAX_PACKAGES = 100
UPGRADED = "Packages that will be upgraded: "
HELD = re.compile(
    r"Package (\S+) is (?:marked to be held back\.|kept back because a related package .*)"
)
CONFIG = re.compile(r"Package (\S+) has conffile prompt and needs to be upgraded manually")


def read_file(path: str) -> str | None:
    """A root-owned file's text, ``""`` for an unsupported one, ``None`` when absent."""
    target = pathlib.Path(path)
    try:
        info = target.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or (info.st_uid, info.st_gid) != (0, 0)
            or stat.S_IMODE(info.st_mode) != FILE_MODE
            or info.st_size > MAX_FILE
        ):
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
            values[key] = value[:1000]
    return values


def moments(text: str) -> list[float]:
    """Each moment a local time can mean: two in the hour a clock change repeats."""
    fields = time.strptime(text, "%Y-%m-%d %H:%M:%S")
    found = {time.mktime((*fields[:8], summer)) for summer in (0, 1)}
    return [at for at in found if time.localtime(at)[:6] == fields[:6]]


def log_lines(start: float, end: float) -> list[str]:
    """The log's lines between two moments; its times are in the server's own zone."""
    lines: list[str] = []
    for path in (LOG + ".1.gz", LOG + ".1", LOG):
        try:
            data = pathlib.Path(path).read_bytes()
            text = gzip.decompress(data) if path.endswith(".gz") else data
        except OSError, EOFError:
            continue
        for line in text[-MAX_LOG:].decode("utf-8", "replace").splitlines():
            try:
                written = moments(line[:19])
            except ValueError, OverflowError:
                continue
            if any(int(start) <= at <= end for at in written):
                lines.append(line[24:])
    return lines


def reports_failure(line: str) -> bool:
    level, _, message = line.partition(" ")
    return level == "ERROR" or (
        level == "WARNING"
        and (message.endswith(("stop", "stopping")) or "fails to be marked for" in message)
    )


def outcome(lines: list[str]) -> dict[str, object]:
    """What unattended-upgrades did; its words can be translated, its levels cannot."""
    messages = [line.partition(" ")[2] for line in lines]
    held = [match[1] for match in map(HELD.fullmatch, messages) if match]
    config = [match[1] for match in map(CONFIG.fullmatch, messages) if match]
    packages: list[str] = []
    installed = False
    for message in messages:
        if message.startswith(UPGRADED):
            packages, installed = message.removeprefix(UPGRADED).split(), False
        elif message.startswith("All upgrades installed"):
            installed = True
    if any(map(reports_failure, lines)) or (packages and not installed):
        result = "failed"
    elif config:
        result = "config"
    elif packages:
        result = "installed"
    elif any(message.startswith("No packages found") for message in messages):
        result = "none"
    else:
        result = "ran" if lines else "not_run"
    return {
        "result": result,
        "packages": packages[:MAX_PACKAGES],
        "held": held[:MAX_PACKAGES],
        "config": config[:MAX_PACKAGES],
    }


def ran_that_day(start: float) -> bool:
    """Whether apt.systemd.daily skips a start because that calendar day's run is done."""
    try:
        done = pathlib.Path(STAMP).stat().st_mtime
    except OSError:
        return False
    return time.localtime(done)[:3] >= time.localtime(start)[:3]


def last_run(running: bool) -> dict[str, object] | None:
    output = native(
        "/usr/bin/journalctl",
        "--no-pager",
        "--quiet",
        "--output=json",
        "--output-fields=MESSAGE_ID,INVOCATION_ID",
        "--reverse",
        "--lines=20",
        "_PID=1",
        "UNIT=" + SERVICE,
        *("MESSAGE_ID=" + name for name in (STARTING, FINISHED, FAILED)),
    )
    ended: dict[str, tuple[int, bool]] = {}
    for line in output.splitlines():
        entry = json.loads(line)
        at, invocation = int(entry["__REALTIME_TIMESTAMP"]), str(entry.get("INVOCATION_ID"))
        if entry["MESSAGE_ID"] != STARTING:
            ended[invocation] = (at, entry["MESSAGE_ID"] == FAILED)
            continue
        if running and invocation not in ended:
            continue
        end, broken = ended.get(invocation, (None, False))
        found = outcome(log_lines(at / 1_000_000, time.time() if end is None else end / 1_000_000))
        if end is None:
            found["result"] = "interrupted"
        elif broken:
            found["result"] = "broken"
        elif found["result"] == "not_run" and ran_that_day(at / 1_000_000):
            found["result"] = "already"
        boot = pathlib.Path(BOOT_ID).read_text(encoding="ascii").strip().replace("-", "")
        return {
            "at_us": at,
            **found,
            # journalctl prints the boot of every entry, whatever fields are asked for.
            "this_boot": entry.get("_BOOT_ID") == boot,
        }
    return None


def reading() -> dict[str, object]:
    state = native("/usr/bin/systemctl", "show", "-pActiveState", "--value", SERVICE).strip()
    running = state in ("activating", "deactivating")
    return {
        "updates_file": read_file(UPDATES_FILE),
        "timer_file": read_file(TIMER_FILE),
        "timers": {name: shown(name) for name in TIMERS},
        "services": {name: shown(name) for name in SERVICES},
        "running": running,
        "last": last_run(running),
    }


if __name__ == "__main__":
    sys.stdout.write(json.dumps(reading(), sort_keys=True))
