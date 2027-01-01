"""Run one shard of the tests, or all of them split over processes.

docs/quality.md#split-test-runs. Each group is a plain ``manage.py test`` run of whole test
classes, so Django's own selection, databases and ``--parallel`` apply unchanged.
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
DATABASE_ENV = "BARECTL_TEST_DATABASE"


def classes(tags: Sequence[str], exclude_tags: Sequence[str]) -> Counter[str]:
    """Each selected test class's label and its number of selected tests."""
    import django
    from django.test.runner import DiscoverRunner

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    found: Counter[str] = Counter()
    runner = DiscoverRunner(tags=list(tags), exclude_tags=list(exclude_tags), verbosity=0)
    for test in runner.build_suite():
        kind = type(test)
        if kind.__module__ == unittest.loader.__name__:
            raise SystemExit(f"A test module could not be loaded: {test}")
        found[f"{kind.__module__}.{kind.__qualname__}"] += 1
    return found


def partition(sizes: Mapping[str, int], count: int) -> list[list[str]]:
    """Split the classes into ``count`` groups with even numbers of tests."""
    groups: list[list[str]] = [[] for _ in range(count)]
    loads = [0] * count
    for label in sorted(sizes, key=lambda item: (-sizes[item], item)):
        index = loads.index(min(loads))
        groups[index].append(label)
        loads[index] += sizes[label]
    return groups


def shard(value: str) -> tuple[int, int]:
    index, separator, count = value.partition("/")
    if not (separator and index.isdecimal() and count.isdecimal()):
        raise argparse.ArgumentTypeError("use I/N, for example 1/2")
    if not 1 <= int(index) <= int(count):
        raise argparse.ArgumentTypeError("the shard must be between 1 and N")
    return int(index), int(count)


def processes(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError("use one process or more")
    return int(value)


def environment(index: int) -> dict[str, str]:
    """The child's environment, with a test database no other process shares."""
    chosen = dict(os.environ)
    if configured := chosen.get(DATABASE_ENV):
        path = Path(configured)
        chosen[DATABASE_ENV] = str(path.with_name(f"{path.stem}-{index}{path.suffix}"))
    return chosen


def run(groups: Sequence[Sequence[str]], options: Sequence[str]) -> int:
    """Run every group at once, print each one's output whole, and fail if any failed."""
    started = time.monotonic()
    status = 0
    with ExitStack() as stack:
        children = []
        for index, labels in enumerate(groups, start=1):
            output = stack.enter_context(tempfile.TemporaryFile())
            child = subprocess.Popen(  # noqa: S603 - this repository's own test command
                [sys.executable, "manage.py", "test", *labels, *options],
                cwd=REPOSITORY,
                env=environment(index),
                stdout=output,
                stderr=subprocess.STDOUT,
            )
            stack.callback(child.wait)
            stack.callback(child.terminate)
            children.append((child, output))
        for index, (child, output) in enumerate(children, start=1):
            code = child.wait()
            output.seek(0)
            sys.stdout.write(f"== process {index}/{len(groups)}: exit {code}\n")
            sys.stdout.write(output.read().decode(errors="replace"))
            sys.stdout.flush()
            status = status or int(code != 0)
    seconds = time.monotonic() - started
    sys.stdout.write(f"{len(groups)} processes finished in {seconds:.0f} s.\n")
    return status


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m config.split_tests",
        description="Other options go to manage.py test unchanged.",
        allow_abbrev=False,
    )
    parser.add_argument("--tag", action="append", default=[])
    parser.add_argument("--exclude-tag", action="append", default=[])
    split = parser.add_mutually_exclusive_group(required=True)
    split.add_argument("--shard", type=shard, metavar="I/N", help="run only shard I of N")
    split.add_argument("--processes", type=processes, help="run every test over N processes")
    options, passed = parser.parse_known_args(argv)
    if options.processes and "--parallel" in passed:
        parser.error("--parallel processes share files in the checkout; use --shard with it")
    tags: list[str] = options.tag
    exclude_tags: list[str] = options.exclude_tag
    for tag in tags:
        passed += ["--tag", tag]
    for tag in exclude_tags:
        passed += ["--exclude-tag", tag]
    sizes = classes(tags, exclude_tags)
    if options.shard:
        index, count = options.shard
        groups = [partition(sizes, count)[index - 1]]
    else:
        groups = partition(sizes, options.processes)
    groups = [group for group in groups if group]
    if not groups:
        raise SystemExit("No test matches the selection.")
    return run(groups, passed)


if __name__ == "__main__":
    raise SystemExit(main())
