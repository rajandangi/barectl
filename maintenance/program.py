"""The one program a schedule's change installs and the server's timer then runs (#640)."""

import base64
import gzip
import hashlib
import importlib.resources
import shlex
from dataclasses import dataclass
from typing import Final

from automation.bodies.source import AUTOMATION_SOURCE, without_imports
from contract.version import VERSION as CONTRACT_VERSION
from operations import apt, revert
from sites.observation import COMMON_SOURCE

from .source import SCHEDULE_SOURCE

# What apply_schedule and a run need; a group that changes sites brings a larger one.
BASE_SOURCE: Final = "\n".join((COMMON_SOURCE, AUTOMATION_SOURCE, SCHEDULE_SOURCE))
_IMPORTS: Final = (
    "automation.bodies.units",
    "automation.convention",
    "maintenance.bodies.run",
    "maintenance.bodies.schedule",
    "maintenance.convention",
    "operations.bodies.mutation_lock",
    "sites.bodies.common",
)


@dataclass(frozen=True)
class Program:
    source: str
    body: bytes
    sha256: str


def _run_source(slug: str) -> str:
    text = importlib.resources.files("maintenance.bodies").joinpath("run.py").read_text()
    for declared, value in (
        ('REVERT_PROBE: str = ""', revert.refusal_step("exit 1")),
        ('APT_PROBE: str = ""', apt.PROCESS_PROBE),
        (
            "RESULT_FIELDS: dict[str, object] = {}",
            {"change_kind": slug, "contract": CONTRACT_VERSION},
        ),
    ):
        text = text.replace(declared, declared.rpartition(" = ")[0] + " = " + repr(value))
    return without_imports(text, _IMPORTS)


def assemble(
    slug: str, group_source: str, *, base: str = BASE_SOURCE, imports: tuple[str, ...] = ()
) -> Program:
    """Build one group's program.

    Args:
        slug: The change kind, which every result line names.
        group_source: The group's module text. It defines ``run_schedule(path)``.
        base: The source the group builds on; it includes ``SCHEDULE_SOURCE``.
        imports: The modules ``base`` already holds, beyond the shared ones.
    """
    source = "\n".join(
        (
            base,
            importlib.resources.files("operations.bodies").joinpath("mutation_lock.py").read_text(),
            _run_source(slug),
            without_imports(group_source, (*_IMPORTS, *imports)),
            # The timer passes its payload's path; a reviewed change passes its own document.
            "if sys.argv[2].startswith('/'):",
            "    run_schedule(sys.argv[2])",
            "else:",
            "    apply_schedule(",
            "        sys.argv[1], json.loads(gzip.decompress(base64.b64decode(sys.argv[2])))",
            "    )",
            "",
        )
    )
    packed = base64.b64encode(gzip.compress(source.encode(), mtime=0)).decode()
    body = (
        "#!/bin/sh\nexec python3 -c "
        + shlex.quote(
            "import base64,gzip,json,sys\nexec(gzip.decompress(base64.b64decode("
            + repr(packed)
            + ")))"
        )
        + ' "$0" "$@"'
    ).encode()
    return Program(source, body, hashlib.sha256(body).hexdigest())
