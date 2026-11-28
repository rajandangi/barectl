"""Refresh the transcript manifest in a commit that cannot change a recorded command.

`.githooks/pre-commit` runs this module; docs/quality.md#recorded-transcripts owns the rule.
The refresh runs on the staged tree, so unstaged edits are never hashed or committed.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from pathlib import Path
from types import TracebackType
from typing import Protocol, Self

from . import recorded, source_manifest
from . import transcript_provenance as provenance
from .source_manifest import Remedy

MANIFEST = source_manifest.MANIFEST.relative_to(source_manifest.REPOSITORY).as_posix()


class TreeUnavailable(RuntimeError):
    """The staged tree could not be checked; the push check still guards the manifest."""


class Tree(Protocol):
    def stale(self) -> tuple[str, ...]:
        """The entries ``python -m discovery.source_manifest`` reports for this tree."""
        ...

    def refresh(self, *, command_neutral: bool) -> str | None:
        """Refresh the tree's manifest; the refusal's last line, or None when it refreshed."""
        ...

    def stage_manifest(self) -> None:
        """Stage the tree's refreshed manifest into the commit being made."""
        ...


def commit(
    staged: Iterable[str], open_tree: Callable[[], AbstractContextManager[Tree]]
) -> str | None:
    """What the hook did to the manifest, or None when the commit needs nothing."""
    if not any(provenance.hashed(path) for path in staged):
        return None
    with open_tree() as tree:
        changes = tree.stale()
        if not changes:
            return None
        affected = [
            change.removeprefix("capture:") for change in changes if change.startswith("capture:")
        ]
        states = (
            "every recorded state"
            if set(affected) == set(recorded.stored())
            else ", ".join(affected)
        )
        remedy = source_manifest.remedy(changes)
        reason = remedy.reason
        if remedy is not Remedy.RECORD:
            refusal = tree.refresh(command_neutral=remedy is Remedy.COMMAND_NEUTRAL)
            if refusal is None:
                tree.stage_manifest()
                done = (
                    "the replay matched every recorded command"
                    if remedy is Remedy.COMMAND_NEUTRAL
                    else reason
                )
                return f"pre-commit: {done}; staged the refreshed {MANIFEST}."
            failed = refusal.startswith("FAILED")
            reason = (
                f"{'recorded commands changed' if failed else 'the refresh refused'} ({refusal})"
            )
    record = states or "the affected states"
    return f"pre-commit: {reason}; left {MANIFEST} alone. Record {record} with {Remedy.RECORD}."


def _git(
    *arguments: str, cwd: Path, environment: dict[str, str] | None = None, stdin: bytes = b""
) -> str:
    result = subprocess.run(  # noqa: S603 - fixed Git plumbing
        ("git", *arguments),  # noqa: S607 - the hook's own Git from the developer's PATH
        cwd=cwd,
        env=environment,
        input=stdin,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise TreeUnavailable(f"git {arguments[0]} failed: {detail}")
    return result.stdout.decode().strip()


def _reason(output: str) -> str:
    lines = [
        line
        for line in output.splitlines()
        if line.strip() and not line.startswith("Destroying test database")
    ]
    return lines[-1] if lines else "no output"


class StagedTree:
    """The index being committed, exported to a private checkout with its own index.

    The checkout borrows this repository's objects through Git alternates and runs with
    the hook's ``GIT_*`` variables removed, so its commands cannot change this checkout.
    The replay reuses this checkout's virtual environment without syncing it.
    """

    def __init__(self, repository: Path) -> None:
        self._repository = repository
        self._environment = {
            **{name: value for name, value in os.environ.items() if not name.startswith("GIT_")},
            "UV_PROJECT_ENVIRONMENT": sys.prefix,
            "UV_NO_SYNC": "1",
        }
        self._exported = b""

    def __enter__(self) -> Self:
        self._directory = tempfile.TemporaryDirectory(prefix="barectl-staged-")
        self.root = Path(self._directory.name) / "tree"
        try:
            self._export()
        except BaseException:
            self._directory.cleanup()
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._directory.cleanup()

    def _export(self) -> None:
        settings = self._repository / ".env"
        if not settings.is_file():
            raise TreeUnavailable(".env is missing")
        tree = _git("write-tree", cwd=self._repository)
        objects = _git(
            "rev-parse", "--path-format=absolute", "--git-path", "objects", cwd=self._repository
        )
        _git("init", "-q", str(self.root), cwd=self.root.parent, environment=self._environment)
        alternates = self.root / ".git" / "objects" / "info" / "alternates"
        alternates.parent.mkdir(parents=True, exist_ok=True)
        alternates.write_text(objects + "\n", encoding="utf-8")
        _git("read-tree", tree, cwd=self.root, environment=self._environment)
        _git("checkout-index", "--all", cwd=self.root, environment=self._environment)
        shutil.copyfile(settings, self.root / ".env")
        manifest = self.root / MANIFEST
        self._exported = manifest.read_bytes() if manifest.is_file() else b""

    def _run(self, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed manifest commands in the exported tree
            command,
            cwd=self.root,
            env=self._environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def stale(self) -> tuple[str, ...]:
        result = self._run(
            "uv", "run", "--env-file", ".env", "python", "-m", "discovery.source_manifest"
        )
        changes = tuple(result.stdout.split())
        if result.returncode == 0:
            return ()
        if result.returncode != 1 or not changes:
            raise TreeUnavailable(_reason(result.stderr))
        return changes

    def refresh(self, *, command_neutral: bool) -> str | None:
        mode = ("--command-neutral",) if command_neutral else ()
        result = self._run("sh", "scripts/refresh-transcript-baseline.sh", *mode)
        return None if result.returncode == 0 else _reason(result.stderr or result.stdout)

    def stage_manifest(self) -> None:
        content = (self.root / MANIFEST).read_bytes()
        blob = _git("hash-object", "-w", "--stdin", cwd=self._repository, stdin=content)
        _git(
            "update-index",
            "--add",
            "--cacheinfo",
            f"100644,{blob},{MANIFEST}",
            cwd=self._repository,
        )
        working = self._repository / MANIFEST
        if working.is_file() and working.read_bytes() == self._exported:
            working.write_bytes(content)


def main() -> int:
    repository = source_manifest.REPOSITORY
    try:
        names = _git("diff", "--cached", "--name-only", "--no-renames", "-z", cwd=repository)
        message = commit(filter(None, names.split("\0")), lambda: StagedTree(repository))
    except TreeUnavailable as error:
        message = f"pre-commit: could not check {MANIFEST} ({error}); the push check guards it."
    if message:
        print(message, file=sys.stderr)  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
