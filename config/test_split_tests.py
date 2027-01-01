import argparse
import os
import subprocess
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import yaml
from django.test import SimpleTestCase

from . import split_tests

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"


class PartitionTests(SimpleTestCase):
    """docs/quality.md#split-test-runs: every selected class runs in exactly one group."""

    def test_every_class_lands_in_exactly_one_group(self) -> None:
        for tags, excluded in ((("browser",), ()), ((), ("browser", "scenario"))):
            sizes = split_tests.classes(tags, excluded)
            for count in (1, 2, 6):
                with self.subTest(tags=tags, count=count):
                    groups = split_tests.partition(sizes, count)
                    self.assertEqual(len(groups), count)
                    self.assertEqual(
                        Counter(label for group in groups for label in group),
                        Counter(dict.fromkeys(sizes, 1)),
                    )

    def test_groups_hold_even_numbers_of_tests(self) -> None:
        sizes = {"a": 6, "b": 5, "c": 4, "d": 3, "e": 2}
        self.assertEqual(split_tests.partition(sizes, 2), [["a", "d", "e"], ["b", "c"]])

    def test_a_module_that_cannot_load_stops_the_run(self) -> None:
        broken = unittest.defaultTestLoader.loadTestsFromName("config.missing")
        with (
            mock.patch("django.test.runner.DiscoverRunner.build_suite", return_value=broken),
            self.assertRaisesRegex(SystemExit, "could not be loaded"),
        ):
            split_tests.classes([], [])


class CommandTests(SimpleTestCase):
    def test_a_shard_names_one_of_its_groups(self) -> None:
        self.assertEqual(split_tests.shard("1/2"), (1, 2))
        self.assertEqual(split_tests.shard("2/2"), (2, 2))
        for value in ("0/2", "3/2", "1", "1/", "a/2", "-1/2"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                split_tests.shard(value)

    def test_each_process_gets_its_own_configured_database(self) -> None:
        with mock.patch.dict(os.environ, {split_tests.DATABASE_ENV: "/data/browser.sqlite3"}):
            names = [split_tests.environment(index)[split_tests.DATABASE_ENV] for index in (1, 2)]
        self.assertEqual(names, ["/data/browser-1.sqlite3", "/data/browser-2.sqlite3"])
        with mock.patch.dict(os.environ):
            os.environ.pop(split_tests.DATABASE_ENV, None)
            self.assertNotIn(split_tests.DATABASE_ENV, split_tests.environment(1))

    def test_one_failed_process_fails_the_run(self) -> None:
        for codes, expected in (((0, 0), 0), ((0, 1), 1), ((1, 0), 1)):
            children = [mock.Mock(wait=mock.Mock(return_value=code)) for code in codes]
            with (
                self.subTest(codes=codes),
                mock.patch("config.split_tests.subprocess.Popen", side_effect=children),
                mock.patch("sys.stdout"),
            ):
                self.assertEqual(split_tests.run([["a"], ["b"]], []), expected)

    def test_processes_refuse_djangos_parallel_option(self) -> None:
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            split_tests.main(["--processes", "2", "--parallel"])


class WorkflowTests(SimpleTestCase):
    def test_the_required_check_stands_for_the_static_checks_and_every_shard(self) -> None:
        jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(jobs["check"]["needs"], ["tested", "static", "fast"])
        (judge,) = jobs["check"]["steps"]
        self.assertEqual(
            judge["env"],
            {"STATIC": "${{ needs.static.result }}", "FAST": "${{ needs.fast.result }}"},
        )
        for static, fast, expected in (
            ("success", "success", 0),
            ("failure", "success", 1),
            ("success", "failure", 1),
            ("success", "cancelled", 1),
            ("success", "skipped", 1),
        ):
            with self.subTest(static=static, fast=fast):
                completed = subprocess.run(  # noqa: S603 - actual workflow shell
                    ["/bin/bash", "-e", "-c", judge["run"]],
                    env={"STATIC": static, "FAST": fast},
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(completed.returncode, expected)

    def test_the_matrix_runs_every_shard(self) -> None:
        fast = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["fast"]
        shards = fast["strategy"]["matrix"]["shard"]
        self.assertEqual(shards, list(range(1, len(shards) + 1)))
        command = fast["steps"][-1]["run"]
        self.assertIn(f"--shard ${{{{ matrix.shard }}}}/{len(shards)} ", command)
        self.assertIn("--exclude-tag browser --exclude-tag scenario", command)
