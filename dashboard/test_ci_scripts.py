"""A push to main skips only the tests a pull request already passed on the same tree."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml
from django.conf import settings
from django.test import SimpleTestCase

REPOSITORY = Path(settings.BASE_DIR)
SCRIPT = REPOSITORY / "scripts/tested-tree.sh"
WORKFLOWS = REPOSITORY / ".github/workflows"
MERGE = "a" * 40
HEAD = "b" * 40
CHECKS = ("check", "frontend", "browser", "dependency-audit")
# gh api runs --jq filters as jq does; the stub replays canned API bodies through jq.
GH_STUB = """#!/bin/sh
endpoint= filter=
while [ $# -gt 0 ]; do
    case "$1" in
        api | --paginate) ;;
        --jq) shift; filter=$1 ;;
        *) endpoint=$1 ;;
    esac
    shift
done
body="$GH_FIXTURES/$(printf '%s' "${endpoint%%\\?*}" | tr / _).json"
[ -f "$body" ] || { echo "gh: HTTP 404 for $endpoint" >&2; exit 1; }
exec jq -r "$filter" "$body"
"""


def pull(
    *, merge: str = MERGE, base: str = "main", merged: bool = True, head: str = HEAD
) -> dict[str, object]:
    return {
        "number": 613,
        "merged_at": "2026-12-07T00:00:00Z" if merged else None,
        "merge_commit_sha": merge,
        "base": {"ref": base},
        "head": {"sha": head},
    }


def check_runs(*names: str, conclusion: str = "success") -> dict[str, object]:
    return {"check_runs": [{"name": name, "conclusion": conclusion} for name in names]}


class TestedTreeTests(SimpleTestCase):
    def run_gate(
        self,
        *checks: str,
        pulls: list[dict[str, object]] | None = None,
        trees: tuple[str, str] = ("t1", "t1"),
        runs: dict[str, object] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if shutil.which("jq") is None:
            self.fail("The tested-tree test needs jq, as GitHub's runners provide.")
        bodies = {
            f"repos/o/r/commits/{MERGE}/pulls": [pull()] if pulls is None else pulls,
            f"repos/o/r/git/commits/{MERGE}": {"tree": {"sha": trees[0]}},
            f"repos/o/r/git/commits/{HEAD}": {"tree": {"sha": trees[1]}},
            f"repos/o/r/commits/{HEAD}/check-runs": runs or check_runs(*CHECKS),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for endpoint, body in bodies.items():
                (root / (endpoint.replace("/", "_") + ".json")).write_text(json.dumps(body))
            gh = root / "gh"
            gh.write_text(GH_STUB, encoding="utf-8")
            gh.chmod(0o755)
            return subprocess.run(  # noqa: S603 - this repository's own script
                [str(SCRIPT), "o/r", "main", MERGE, *(checks or CHECKS)],
                env=os.environ | {"PATH": f"{root}:{os.environ['PATH']}", "GH_FIXTURES": directory},
                check=False,
                capture_output=True,
                text=True,
            )

    def test_a_merge_with_the_tested_tree_names_the_head(self) -> None:
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, HEAD + "\n")
        self.assertIn("#613", result.stderr)

    def test_any_other_push_runs_every_job(self) -> None:
        cases = {
            "direct push": {"pulls": []},
            "another merge": {"pulls": [pull(merge="c" * 40)]},
            "another base": {"pulls": [pull(base="release")]},
            "unmerged": {"pulls": [pull(merged=False)]},
            "stale merge": {"trees": ("t1", "t2")},
            "failed check": {"runs": check_runs(*CHECKS, conclusion="failure")},
            "missing check": {"runs": check_runs(*CHECKS[:-1])},
        }
        for name, case in cases.items():
            with self.subTest(name):
                result = self.run_gate(**case)  # type: ignore[arg-type]
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("Run every job", result.stderr)

    def test_a_head_that_skipped_the_scenarios_does_not_stand_in_for_them(self) -> None:
        exempt = check_runs("native", "paths")
        result = self.run_gate("native", "scenarios / prepare", runs=exempt)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("scenarios / prepare did not run", result.stderr)

    def test_an_api_failure_runs_every_job(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            failing = Path(directory) / "gh"
            failing.write_text("#!/bin/sh\nexit 4\n", encoding="utf-8")
            failing.chmod(0o755)
            result = subprocess.run(  # noqa: S603 - this repository's own script
                [str(SCRIPT), "o/r", "main", MERGE, "check"],
                env=os.environ | {"PATH": f"{directory}:{os.environ['PATH']}"},
                check=False,
                capture_output=True,
                text=True,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


def gate_checks(run: str) -> list[str]:
    """The check names a workflow's ``tested`` step passes to the gate script."""
    command = re.search(r"\$GITHUB_SHA\" \\\n\s+(.*)\); then", run)
    words = re.findall(r'"([^"]+)"|(\S+)', command.group(1) if command else "")
    return [quoted or bare for quoted, bare in words]


def tree_step(job: dict[str, list[dict[str, str]]]) -> str:
    return next(step["run"] for step in job["steps"] if step.get("id") == "tree")


class WorkflowWiringTests(SimpleTestCase):
    def test_checks_skips_exactly_the_jobs_the_gate_asks_about(self) -> None:
        jobs = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())["jobs"]
        self.assertEqual(jobs["tested"]["if"], "github.event_name == 'push'")
        self.assertEqual(gate_checks(tree_step(jobs["tested"])), list(CHECKS))
        # `check` stands for the jobs it needs (config/test_split_tests.py).
        parts = [name for name in jobs["check"]["needs"] if name != "tested"]
        self.assertEqual(set(jobs) - {"tested"}, {*CHECKS, *parts})
        for name in (*CHECKS, *parts):
            with self.subTest(name):
                needs = jobs[name]["needs"]
                self.assertEqual(needs, ["tested", *parts] if name == "check" else "tested")
                self.assertEqual(
                    jobs[name]["if"], "${{ !cancelled() && needs.tested.outputs.head == '' }}"
                )

    def test_native_keeps_its_preparation_and_skips_only_the_shards(self) -> None:
        jobs = yaml.safe_load((WORKFLOWS / "native.yml").read_text())["jobs"]
        self.assertEqual(jobs["tested"]["if"], "github.event_name == 'push'")
        self.assertEqual(gate_checks(tree_step(jobs["tested"])), ["native", "scenarios / prepare"])
        self.assertEqual(
            jobs["scenarios"]["with"]["prepare-only"], "${{ needs.tested.outputs.head != '' }}"
        )
        self.assertIn("needs.tested.outputs.head", jobs["native"]["steps"][0]["run"])
        reusable = yaml.safe_load((WORKFLOWS / "native-scenarios.yml").read_text())
        self.assertIs(reusable[True]["workflow_call"]["inputs"]["prepare-only"]["default"], False)
        self.assertEqual(reusable["jobs"]["scenarios"]["if"], "${{ !inputs.prepare-only }}")
        self.assertNotIn("if", reusable["jobs"]["prepare"])
