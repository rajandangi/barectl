"""Ask the server which builds outside the catalog lock the official cache signed (ADR 0045)."""

import json
import shlex
from collections.abc import Iterable
from typing import Final

from discovery.root_read import run_root
from discovery.ssh import RemoteShell
from operations import native

from .catalog import load
from .observation import SIGNED_SOURCE
from .signed import RECOGNIZED_LINES, named_version

# The one extra read; the assembled helper defines ``officially_signed`` and ``json``.
_READ: Final = (
    SIGNED_SOURCE
    + "\nimport sys\n"
    + "print(json.dumps([path for path in sys.argv[1:] if officially_signed(path)]))\n"
)


def signed_paths(shell: RemoteShell, paths: Iterable[str]) -> frozenset[str] | None:
    """The unlisted, release-line builds among ``paths`` with a valid official signature.

    A server whose builds are all listed needs no extra read. ``None`` means the server did
    not answer.
    """
    listed = {build.path for build in load().builds}
    candidates = sorted(
        {
            path
            for path in paths
            if path not in listed and any(named_version(entry, path) for entry in RECOGNIZED_LINES)
        }
    )
    if not candidates:
        return frozenset()
    command = shlex.join(["python3", "-c", _READ, *candidates])
    result = run_root(
        shell, "sh -c " + shlex.quote("; ".join([*native.read_lock_steps(), "exec " + command]))
    )
    if result.exit_status or result.truncated:
        return None
    try:
        value: object = json.loads(result.stdout)
    except ValueError:
        return None
    if not isinstance(value, list) or not all(path in candidates for path in value):
        return None
    return frozenset(str(path) for path in value)
