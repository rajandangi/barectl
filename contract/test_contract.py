"""The fast guard on Barectl's promised native shapes (docs/contracts.md, ADR 0042).

The test compares the manifest built from the owning modules with the pinned expectation in
``manifest.json`` and with the released shape digests in ``history.json``. A changed,
removed or renamed shape fails here unless the contract version, the pinned file and a new
history entry change together in the same review.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
from typing import cast
from unittest.mock import patch

from django.test import SimpleTestCase

from logs import journal_retention

from . import foundation
from .manifest import SECTIONS, VERSION, manifest

PINNED = Path(__file__).with_name("manifest.json")
HISTORY = Path(__file__).with_name("history.json")
HISTORY_NOTICE = (
    "Bump contract/version.py and add a contract/history.json entry for the new version "
    "with a migration/dual-read and a deprecation window."
)
# A version enters this record when it is released. An existing entry is never edited: a
# changed shape needs a new version and a new history entry (docs/contracts.md, ADR 0042).
RELEASED_HISTORY = MappingProxyType(
    {
        "1": "6635196b2c4e0db8c9e964e56c1da2bbe04c72f3409754eb833205a2a1c61153",
        "2": "48227634e465f577b19269065f417e7684ec89d051058aeb024b8017f6710257",
    }
)
# Released command snapshot; see docs/contracts.md#change-policy.
RELEASED_COMMANDS = (
    "barectl_upgrade",
    "changepassword",
    "check",
    "collectstatic",
    "createsuperuser",
    "db_worker",
    "makemigrations",
    "migrate",
    "runserver",
    "showmigrations",
    "test",
)
# docs/contracts.md#change-policy
PROMISED_VERSION_TWO_COMMAND_ADDITIONS = ("barectl",)
# docs/contracts.md#change-policy: each reviewed addition's path and its value's digest.
PROMISED_VERSION_TWO_ADDITIONS = MappingProxyType(
    {
        ("maintenance",): "fa81fa66cbe8208a7a17258f5bc2fa688555bd358a5ed2e5479ad8d426ef21c5",
        (
            "application",
            "url_names",
            "schedule_prepare",
        ): "3db8697f91642cdbfb896dd94cc831abfc028571148c9a437530e044657972c2",
        (
            "results",
            "reasons",
            "kinds",
            "set_automatic_runtime_updates",
        ): "41ab3a25893d7335e2b32d0854e22b9e240e15cb4909bf74e91bd10d326e891b",
        (
            "results",
            "reasons",
            "kinds",
            "set_automatic_security_updates",
            "automatic_updates_schedule",
        ): "537c95a6886c361d21e695e00be3075f79732e1b36aa2fb2cdf14b63ab8a28de",
        (
            "results",
            "reasons",
            "kinds",
            "set_automatic_restart",
        ): "bde41d718ee7b9ad07a779bb2a227e6427eeeefd3c8ac6b55c39771ac4854d0c",
    }
)


def version_two_command_problems(built: dict[str, object]) -> list[str]:
    """See docs/contracts.md#change-policy."""
    application = built.get("application")
    if not isinstance(application, dict):
        return []
    commands = application.get("commands")
    if not isinstance(commands, list) or not all(type(name) is str for name in commands):
        return []
    promised = set(RELEASED_COMMANDS) | set(PROMISED_VERSION_TWO_COMMAND_ADDITIONS)
    actual = set(commands)
    missing = promised - actual
    unrecorded = actual - promised
    problems = []
    if missing:
        problems.append(
            f"application.commands is missing promised names {sorted(missing)}. {HISTORY_NOTICE}"
        )
    if unrecorded:
        problems.append(
            "application.commands has unrecorded same-version additions "
            f"{sorted(unrecorded)}; record reviewed additions in "
            "PROMISED_VERSION_TWO_COMMAND_ADDITIONS."
        )
    return problems


def shapes_digest(built: dict[str, object]) -> str:
    """The canonical SHA-256 of a manifest's section shapes, excluding its version."""
    shapes = {name: value for name, value in built.items() if name != "version"}
    encoded = json.dumps(shapes, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def value_digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def without_additions(built: dict[str, object]) -> tuple[dict[str, object], list[str]]:
    """``built`` as released, and every promised addition that is missing or changed."""
    released = deepcopy(built)
    problems: list[str] = []
    for path, digest in PROMISED_VERSION_TWO_ADDITIONS.items():
        *parents, name = path
        holder: object = released
        for parent in parents:
            holder = holder.get(parent) if isinstance(holder, dict) else None
        value: object = None
        if isinstance(holder, dict):
            value = holder.pop(name, None)
        elif isinstance(holder, list) and holder.count(name) == 1:
            holder.remove(name)
            value = name
        if value is None or value_digest(value) != digest:
            problems.append(
                f"The reviewed addition {'.'.join(path)} is missing or changed "
                f"({value_digest(value)}). {HISTORY_NOTICE}"
            )
    return released, problems


def version_two_digest(built: dict[str, object]) -> str:
    """See docs/contracts.md#change-policy for version-two digest normalization."""
    built, _problems = without_additions(built)
    application = built.get("application")
    if not isinstance(application, dict):
        return shapes_digest(built)
    commands = application.get("commands")
    if not isinstance(commands, list) or not all(type(name) is str for name in commands):
        return shapes_digest(built)
    if len(commands) != len(set(commands)) or version_two_command_problems(built):
        return shapes_digest(built)
    normalized = {
        **built,
        "application": {**application, "commands": list(RELEASED_COMMANDS)},
    }
    return shapes_digest(normalized)


def history_problems(built: dict[str, object], history: dict[str, str], version: int) -> list[str]:
    """Every way ``history`` fails to record the built shapes, each naming the fix."""
    problems: list[str] = []
    expected = [str(number) for number in range(1, version + 1)]
    keys = sorted(history, key=lambda key: int(key) if key.isdigit() else -1)
    if keys != expected:
        problems.append(
            f"contract/history.json must name exactly versions 1..{version}; found {keys}. "
            + HISTORY_NOTICE
        )
    recorded = history.get(str(version))
    if version == 2:
        problems.extend(version_two_command_problems(built))
        problems.extend(without_additions(built)[1])
    digest = version_two_digest(built) if version == 2 else shapes_digest(built)
    expected_digest = RELEASED_HISTORY["2"] if version == 2 else digest
    if recorded != expected_digest or digest != expected_digest:
        problems.append(
            f"contract/history.json version {version} records {recorded!r}, but the built "
            f"shapes hash to {digest}; released digest is {expected_digest}. {HISTORY_NOTICE}"
        )
    return problems


def released_history_problems(history: dict[str, str]) -> list[str]:
    """Every released version whose recorded digest is missing or was rewritten."""
    problems: list[str] = []
    for version, digest in RELEASED_HISTORY.items():
        recorded = history.get(version)
        if recorded != digest:
            problems.append(
                f"contract/history.json version {version} was released with {digest!r} but "
                f"records {recorded!r}; a released entry is never edited. {HISTORY_NOTICE}"
            )
    return problems


def _mapping(value: object) -> dict[str, object] | None:
    if isinstance(value, dict):
        return {str(key): item for key, item in value.items()}
    return None


def _sequence(value: object) -> list[object] | None:
    if isinstance(value, list):
        return list(value)
    return None


def differences(pinned: object, actual: object, path: str = "$") -> list[str]:
    """Every place ``actual`` leaves ``pinned``, each named by its manifest path."""
    if type(pinned) is not type(actual):
        return [f"{path}: {type(pinned).__name__} -> {type(actual).__name__}"]
    pinned_map, actual_map = _mapping(pinned), _mapping(actual)
    if pinned_map is not None and actual_map is not None:
        changes = [
            f"{path}.{key}: removed" for key in sorted(pinned_map.keys() - actual_map.keys())
        ]
        changes += [f"{path}.{key}: added" for key in sorted(actual_map.keys() - pinned_map.keys())]
        changes += [
            change
            for key in sorted(pinned_map.keys() & actual_map.keys())
            for change in differences(pinned_map[key], actual_map[key], f"{path}.{key}")
        ]
        return changes
    pinned_list, actual_list = _sequence(pinned), _sequence(actual)
    if pinned_list is not None and actual_list is not None:
        changes = (
            []
            if len(pinned_list) == len(actual_list)
            else [f"{path}: {len(pinned_list)} -> {len(actual_list)} entries"]
        )
        changes += [
            change
            for index, (before, after) in enumerate(zip(pinned_list, actual_list, strict=False))
            for change in differences(before, after, f"{path}[{index}]")
        ]
        return changes
    return [] if pinned == actual else [f"{path}: {pinned!r} -> {actual!r}"]


class DifferenceTest(SimpleTestCase):
    def test_each_changed_removed_or_added_shape_is_named_by_path(self) -> None:
        self.assertEqual(
            differences({"a": {"b": 1}}, {"a": {"b": 2}}),
            ["$.a.b: 1 -> 2"],
        )
        self.assertEqual(differences({"a": 1}, {}), ["$.a: removed"])
        self.assertEqual(differences({}, {"a": 1}), ["$.a: added"])


class FoundationRetentionContractTests(SimpleTestCase):
    def test_the_foundation_section_pins_the_retention_drop_in(self) -> None:
        journald = foundation.build()["journald"]
        if not isinstance(journald, dict):
            self.fail("The foundation journald section is not a mapping.")
        retention = journald["retention"]
        if not isinstance(retention, dict):
            self.fail("The foundation retention section is not a mapping.")
        self.assertEqual(retention["path"], journal_retention.RETENTION_PATH)
        self.assertEqual(retention["owner"], "root")
        self.assertEqual(retention["group"], "root")
        self.assertEqual(retention["mode"], "0644")
        self.assertEqual(retention["shape"], journal_retention.SHAPE)
        self.assertEqual(retention["disk_cap_choices"], list(journal_retention.DISK_CAP_CHOICES))
        self.assertEqual(retention["max_age_choices"], list(journal_retention.MAX_AGE_CHOICES))


class JournalRetentionContractTests(SimpleTestCase):
    def test_version_two_pins_the_new_url_kind_and_reason(self) -> None:
        pinned = json.loads(PINNED.read_text(encoding="utf-8"))
        self.assertEqual(pinned["version"], 2)
        application = cast(dict[str, object], pinned["application"])
        self.assertIn("journal_retention_prepare", cast(list[str], application["url_names"]))
        results = cast(dict[str, object], pinned["results"])
        self.assertEqual(results["contract"], 2)
        reasons = cast(dict[str, object], results["reasons"])
        kinds = cast(dict[str, list[str]], reasons["kinds"])
        self.assertIn("journal_retention", kinds["set_journal_retention"])


class ManifestContractTest(SimpleTestCase):
    def test_reviewed_addition_keeps_released_version_two_digest(self) -> None:
        built = manifest()
        application = cast(dict[str, object], built["application"])
        self.assertIn("barectl", cast(list[str], application["commands"]))
        history = json.loads(HISTORY.read_text(encoding="utf-8"))

        self.assertEqual(history_problems(built, history, VERSION), [])

    def test_unrecorded_addition_needs_an_explicit_promise(self) -> None:
        built = deepcopy(manifest())
        application = cast(dict[str, object], built["application"])
        cast(list[str], application["commands"]).append("new_command")
        history = json.loads(HISTORY.read_text(encoding="utf-8"))

        problems = history_problems(built, history, VERSION)
        self.assertIn("unrecorded same-version additions", " ".join(problems))
        with patch(
            "contract.test_contract.PROMISED_VERSION_TWO_COMMAND_ADDITIONS",
            (*PROMISED_VERSION_TWO_COMMAND_ADDITIONS, "new_command"),
        ):
            self.assertEqual(history_problems(built, history, VERSION), [])

    def test_a_changed_or_removed_promised_shape_fails_after_pin_regeneration(self) -> None:
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        for path in PROMISED_VERSION_TWO_ADDITIONS:
            with self.subTest(path=path):
                built = deepcopy(manifest())
                holder: object = built
                for parent in path[:-1]:
                    holder = cast(dict[str, object], holder)[parent]
                if isinstance(holder, list):
                    holder.remove(path[-1])
                else:
                    cast(dict[str, object], holder)[path[-1]] = {"changed": True}
                self.assertIn(".".join(path), " ".join(history_problems(built, history, VERSION)))

    def test_removed_promised_addition_fails_after_pin_regeneration(self) -> None:
        built = deepcopy(manifest())
        application = cast(dict[str, object], built["application"])
        cast(list[str], application["commands"]).remove("barectl")
        regenerated_pin = deepcopy(built)
        history = json.loads(HISTORY.read_text(encoding="utf-8"))

        self.assertEqual(differences(regenerated_pin, built), [])
        self.assertIn("barectl", " ".join(history_problems(built, history, VERSION)))

    def test_changed_commands_and_native_shapes_cannot_reuse_version_two(self) -> None:
        released = manifest()
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        for case in ("removed", "renamed", "retyped", "renamed_addition", "additive_and_native"):
            with self.subTest(case=case):
                built = deepcopy(released)
                application = cast(dict[str, object], built["application"])
                commands = cast(list[str], application["commands"])
                if case == "removed":
                    commands.remove("check")
                elif case == "renamed":
                    commands[commands.index("check")] = "check_renamed"
                elif case == "retyped":
                    cast(list[object], commands)[commands.index("check")] = 42
                elif case == "renamed_addition":
                    commands[commands.index("barectl")] = "barectl_renamed"
                else:
                    commands.append("new_command")
                    results = cast(dict[str, object], built["results"])
                    results["prefix"] = "changed "
                self.assertTrue(history_problems(built, history, VERSION))

    def test_regenerated_history_cannot_hide_same_version_native_change(self) -> None:
        built = deepcopy(manifest())
        results = cast(dict[str, object], built["results"])
        results["prefix"] = "changed "
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        history["2"] = shapes_digest(built)

        self.assertTrue(history_problems(built, history, VERSION))

    def test_changed_historical_commands_cannot_authorize_an_addition(self) -> None:
        built = manifest()
        history = json.loads(HISTORY.read_text(encoding="utf-8"))

        with patch(
            "contract.test_contract.RELEASED_COMMANDS",
            (*RELEASED_COMMANDS, "barectl"),
        ):
            self.assertTrue(history_problems(built, history, VERSION))

    def test_changed_released_history_cannot_authorize_native_change(self) -> None:
        built = deepcopy(manifest())
        results = cast(dict[str, object], built["results"])
        results["prefix"] = "changed "
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        history["2"] = shapes_digest(built)

        self.assertTrue(released_history_problems(history))

    def test_pinned_manifest_matches_the_owning_modules(self) -> None:
        pinned = json.loads(PINNED.read_text(encoding="utf-8"))
        changes = differences(pinned, manifest())
        self.assertEqual(
            changes,
            [],
            "The native contract changed without a versioned update. Changed paths: "
            + "; ".join(changes),
        )

    def test_pinned_manifest_carries_the_contract_version(self) -> None:
        pinned = json.loads(PINNED.read_text(encoding="utf-8"))
        self.assertEqual(pinned.get("version"), VERSION)
        self.assertEqual(manifest()["version"], VERSION)

    def test_history_records_every_released_contract_shape(self) -> None:
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        self.assertEqual(history_problems(manifest(), history, VERSION), [])

    def test_released_history_is_append_only(self) -> None:
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        self.assertEqual(released_history_problems(history), [])

    def test_a_rewritten_released_entry_fails(self) -> None:
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        history["1"] = "0" * 64

        problems = released_history_problems(history)

        self.assertTrue(problems)
        self.assertIn("version 1", " ".join(problems))
        self.assertIn("never edited", " ".join(problems))

    def test_a_changed_shape_without_a_history_entry_fails(self) -> None:
        built = manifest()
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
        changed = dict(built)
        results = cast(dict[str, object], built["results"])
        changed["results"] = {**results, "prefix": "barectl-changed "}

        problems = history_problems(changed, history, VERSION)

        self.assertTrue(problems)
        message = " ".join(problems)
        self.assertIn("contract/version.py", message)
        self.assertIn("deprecation window", message)

    def test_manifest_is_a_json_serializable_mapping(self) -> None:
        built = manifest()
        self.assertEqual(json.loads(json.dumps(built)), built)
        self.assertIs(type(built["version"]), int)

    def test_section_registry_names_are_unique(self) -> None:
        names = [section.name for section in SECTIONS]
        self.assertEqual(len(names), len(set(names)))
