"""Take the server's shared change lock from a program no controller started.

A scheduled run waits a bounded time for the lock every reviewed change holds
(docs/adr/0006-use-native-bootstrap-execution.md). Assembled as source text.
"""

import fcntl
import os
import pathlib
import stat
import time

LOCK_DIRECTORY = "/run/lock/barectl"
LOCK_FILE = "/run/lock/barectl/mutation.lock"


def mutation_lock(wait_seconds: int) -> int | None:
    """The held lock's descriptor, or ``None`` when another change kept it."""
    directory = pathlib.Path(LOCK_DIRECTORY)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    held = directory.lstat()
    if not stat.S_ISDIR(held.st_mode) or held.st_uid != 0 or held.st_mode & 0o022:
        raise ValueError("The shared lock directory is outside supported settings.")
    path = pathlib.Path(LOCK_FILE)
    descriptor = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:
            raise ValueError("The shared lock file is outside supported settings.")
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return descriptor
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(descriptor)
                    return None
                time.sleep(0.25)
    except BaseException:
        os.close(descriptor)
        raise
