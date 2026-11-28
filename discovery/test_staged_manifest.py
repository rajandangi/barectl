"""The pre-commit refresh of the transcript manifest (docs/quality.md#recorded-transcripts)."""

import os
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import override
from unittest import mock

from django.test import SimpleTestCase

from . import recorded, staged_manifest
from . import transcript_provenance as provenance


class HashedPathTests(SimpleTestCase):
    def test_a_staged_shared_source_or_capture_input_triggers_the_refresh(self) -> None:
        for path in (
            "sites/bodies/common.py",
            "bootstrap/bodies/foundation.sh",
            "sites/bodies/pool.conf",
            "sites/services.py",
            "disposable/test_fence.py",
            "disposable/scenarios.py",
            "docker/disposable-server/pins.json",
            "uv.lock",
            "scripts/record-all-transcripts.sh",
            "removed/module.py",
        ):
            with self.subTest(path=path):
                self.assertTrue(provenance.hashed(path))

    def test_docs_tests_templates_and_recorded_evidence_do_not_trigger_it(self) -> None:
        for path in (
            "docs/quality.md",
            "sites/test_views.py",
            "security/tests/test_recorded.py",
            "sites/migrations/0001_initial.py",
            "templates/sites/detail.html",
            "frontend/main.ts",
            "discovery/transcripts/pristine-26.04.json",
            "discovery/transcript_sources.json",
            ".githooks/pre-commit",
            ".ai/cli.py",
            "scripts/refresh-transcript-baseline.sh",
        ):
            with self.subTest(path=path):
                self.assertFalse(provenance.hashed(path))


class FakeTree:
    """A staged tree whose manifest check and replay results the test chooses."""

    def __init__(self, changes: tuple[str, ...], refusal: str | None = None) -> None:
        self.changes = changes
        self.refusal = refusal
        self.refreshes: list[bool] = []
        self.staged = False

    def stale(self) -> tuple[str, ...]:
        return self.changes

    def refresh(self, *, command_neutral: bool) -> str | None:
        self.refreshes.append(command_neutral)
        return self.refusal

    def stage_manifest(self) -> None:
        self.staged = True


class CommitTests(SimpleTestCase):
    def commit(self, staged: tuple[str, ...], tree: FakeTree) -> tuple[str | None, bool]:
        opened = False

        @contextmanager
        def open_tree() -> Iterator[FakeTree]:
            nonlocal opened
            opened = True
            yield tree

        return staged_manifest.commit(staged, open_tree), opened

    def test_nothing_relevant_staged_leaves_the_tree_unexported(self) -> None:
        tree = FakeTree(("sites/bodies/common.py",))
        message, opened = self.commit(("docs/quality.md", "sites/test_views.py"), tree)
        self.assertIsNone(message)
        self.assertFalse(opened)

    def test_a_current_manifest_is_left_alone(self) -> None:
        tree = FakeTree(())
        message, opened = self.commit(("sites/services.py",), tree)
        self.assertIsNone(message)
        self.assertTrue(opened)
        self.assertEqual(tree.refreshes, [])
        self.assertFalse(tree.staged)

    def test_a_matching_replay_stages_the_refreshed_manifest(self) -> None:
        tree = FakeTree(("audit", "capture:pristine-26.04", "sites/bodies/common.py"))
        message, _ = self.commit(("sites/bodies/common.py",), tree)
        self.assertEqual(tree.refreshes, [True])
        self.assertTrue(tree.staged)
        self.assertEqual(
            message,
            "pre-commit: the replay matched every recorded command; staged the refreshed "
            "discovery/transcript_sources.json.",
        )

    def test_a_harness_only_change_refreshes_without_the_replay(self) -> None:
        tree = FakeTree(("audit",))
        message, _ = self.commit(("disposable/scenarios.py",), tree)
        self.assertEqual(tree.refreshes, [False])
        self.assertTrue(tree.staged)
        self.assertEqual(
            message,
            "pre-commit: only harness inputs changed; staged the refreshed "
            "discovery/transcript_sources.json.",
        )

    def test_a_refused_replay_leaves_the_manifest_and_names_the_states_to_record(self) -> None:
        tree = FakeTree(
            ("capture:foundation-26.04", "capture:pristine-26.04", "sites/bodies/common.py"),
            refusal="FAILED (failures=2)",
        )
        message, _ = self.commit(("sites/bodies/common.py",), tree)
        self.assertEqual(tree.refreshes, [True])
        self.assertFalse(tree.staged)
        self.assertEqual(
            message,
            "pre-commit: recorded commands changed (FAILED (failures=2)); left "
            "discovery/transcript_sources.json alone. Record foundation-26.04, pristine-26.04 "
            "with scripts/record-all-transcripts.sh --affected.",
        )

    def test_a_refusal_without_a_failed_replay_is_not_called_a_command_change(self) -> None:
        tree = FakeTree(
            ("capture:pristine-26.04", "sites/bodies/common.py"),
            refusal="Recorded transcript bytes changed; run scripts/record-all-transcripts.sh.",
        )
        message, _ = self.commit(("sites/bodies/common.py",), tree)
        self.assertFalse(tree.staged)
        self.assertEqual(
            message,
            "pre-commit: the refresh refused (Recorded transcript bytes changed; run "
            "scripts/record-all-transcripts.sh.); left discovery/transcript_sources.json alone. "
            "Record pristine-26.04 with scripts/record-all-transcripts.sh --affected.",
        )

    def test_a_refusal_that_affects_every_state_says_so_instead_of_listing_them(self) -> None:
        tree = FakeTree(
            ("sites/bodies/common.py", *(f"capture:{state}" for state in recorded.stored())),
            refusal="FAILED (failures=34)",
        )
        message, _ = self.commit(("sites/bodies/common.py",), tree)
        self.assertEqual(
            message,
            "pre-commit: recorded commands changed (FAILED (failures=34)); left "
            "discovery/transcript_sources.json alone. Record every recorded state with "
            "scripts/record-all-transcripts.sh --affected.",
        )

    def test_changed_pins_need_recording_without_a_replay(self) -> None:
        tree = FakeTree(("capture:pristine-26.04",))
        message, _ = self.commit(("docker/disposable-server/pins.json",), tree)
        self.assertEqual(tree.refreshes, [])
        self.assertFalse(tree.staged)
        self.assertEqual(
            message,
            "pre-commit: capture pins or recorded transcripts changed; left "
            "discovery/transcript_sources.json alone. Record pristine-26.04 with "
            "scripts/record-all-transcripts.sh --affected.",
        )


class StagedTreeTests(SimpleTestCase):
    """The hook's git plumbing, in a repository of its own.

    A hook exports GIT_DIR, GIT_INDEX_FILE and friends; the fixture strips them so its git
    commands cannot reach this checkout (docs/quality.md#before-every-push).
    """

    @override
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        isolated = {
            name: value for name, value in os.environ.items() if not name.startswith("GIT_")
        }
        patch = mock.patch.dict(os.environ, isolated, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q")
        self.git("config", "user.name", "Staged Manifest Test")
        self.git("config", "user.email", "staged@example.invalid")
        self.write("sites/services.py", "committed\n")
        self.write(staged_manifest.MANIFEST, "{}\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.write(".env", "SECRET_KEY=test\n")

    def git(self, *arguments: str) -> str:
        result = subprocess.run(  # noqa: S603 - the test owns the fixed argv
            ["git", *arguments],  # noqa: S607 - PATH resolution is the test's own git
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def test_the_tree_holds_the_staged_text_and_index_without_unstaged_edits(self) -> None:
        self.write("sites/services.py", "staged\n")
        self.git("add", "sites/services.py")
        self.write("sites/services.py", "unstaged\n")
        self.write("sites/untracked.py", "untracked\n")

        with staged_manifest.StagedTree(self.root) as tree:
            self.assertEqual((tree.root / "sites/services.py").read_text(), "staged\n")
            self.assertFalse((tree.root / "sites/untracked.py").exists())
            self.assertEqual((tree.root / ".env").read_text(), "SECRET_KEY=test\n")
            listed = subprocess.run(
                ["git", "ls-files", "*.py"],  # noqa: S607 - PATH resolution is the test's own git
                cwd=tree.root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            self.assertEqual(listed, "sites/services.py\n")
            exported = tree.root
        self.assertFalse(exported.exists())
        self.assertEqual(
            self.git("status", "--porcelain"),
            "MM sites/services.py\n?? .env\n?? sites/untracked.py\n",
        )

    def test_the_refreshed_manifest_joins_the_index_and_a_clean_working_copy(self) -> None:
        with staged_manifest.StagedTree(self.root) as tree:
            (tree.root / staged_manifest.MANIFEST).write_text("refreshed\n")
            tree.stage_manifest()

        self.assertEqual(self.git("show", f":{staged_manifest.MANIFEST}"), "refreshed\n")
        self.assertEqual((self.root / staged_manifest.MANIFEST).read_text(), "refreshed\n")
        self.assertEqual(self.git("diff", "--name-only"), "")

    def test_an_unstaged_manifest_edit_survives_the_staged_refresh(self) -> None:
        self.write(staged_manifest.MANIFEST, "edited\n")
        with staged_manifest.StagedTree(self.root) as tree:
            (tree.root / staged_manifest.MANIFEST).write_text("refreshed\n")
            tree.stage_manifest()

        self.assertEqual(self.git("show", f":{staged_manifest.MANIFEST}"), "refreshed\n")
        self.assertEqual((self.root / staged_manifest.MANIFEST).read_text(), "edited\n")

    def test_a_checkout_without_env_cannot_replay(self) -> None:
        (self.root / ".env").unlink()
        with (
            self.assertRaisesMessage(staged_manifest.TreeUnavailable, ".env is missing"),
            staged_manifest.StagedTree(self.root),
        ):
            pass
