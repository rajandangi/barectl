"""The source files whose text is embedded in a recorded native transcript.

A change to one of these files changes a fixed read or body command that transcripts replay.
The checked-in manifest lets the fast layer name the stale evidence and the one command that
re-records it, before a replay fails with an unrecorded command
(docs/quality.md#recorded-transcripts).
"""

import hashlib
import json
import sys
from collections.abc import Collection, Mapping
from enum import StrEnum
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
MANIFEST = Path(__file__).resolve().with_name("transcript_sources.json")
FORMAT = 1

# Native mutation bodies. Their text is staged for a change and never replayed by a
# recorded transcript, so a change here does not need a capture pass.
MUTATION_SOURCES = ("operations/recovery.py",)

# Python modules that build fixed native reads whose command text a transcript embeds.
# docs/quality.md#recorded-transcripts lists the recording pass.
COMMAND_SOURCES = (
    "disposable/foundation_testing.py",
    "disposable/test_fence.py",
    "disposable/wordpress_testing.py",
    "databases/packages.py",
    "discovery/observations/__init__.py",
    "discovery/observations/caddy_email.py",
    "discovery/observations/components.py",
    "discovery/observations/probes.py",
    "discovery/observations/standing.py",
    "discovery/root_read.py",
    "discovery/ssh.py",
    "jobs/observation.py",
    "operations/revert.py",
    "runtimes/recognition.py",
    "maintenance/observation.py",
    "maintenance/program.py",
    "maintenance/services.py",
    "maintenance/source.py",
    "security/change.py",
    "security/firewall.py",
    "security/observation.py",
    "security/restart.py",
    "security/sign_in.py",
    "security/update_schedule.py",
    "security/updates.py",
)

# Shared native reads and body sources. A transcript may embed only some of them, but every
# one can change a command a transcript holds; record all states when any changes.
SOURCES = (
    *COMMAND_SOURCES,
    "automation/bodies/observe.py",
    "automation/bodies/observe_workers.py",
    "automation/bodies/schedule.py",
    "automation/bodies/scheduler.py",
    "automation/bodies/units.py",
    "automation/bodies/worker.py",
    "automation/bodies/worker_env.py",
    "automation/bodies/worker_read.py",
    "automation/convention.py",
    "automation/duplicates.py",
    "automation/worker_duplicates.py",
    "automation/workers.py",
    "backups/bodies/backup.py",
    "backups/bodies/connect.py",
    "backups/bodies/copy.py",
    "backups/bodies/enable.py",
    "backups/bodies/export.py",
    "backups/bodies/full.py",
    "backups/bodies/integrity.py",
    "backups/bodies/keys.py",
    "backups/bodies/native.py",
    "backups/bodies/observe.py",
    "backups/bodies/observe_schedule.py",
    "backups/bodies/offsite.py",
    "backups/bodies/paused.py",
    "backups/bodies/removed.py",
    "backups/bodies/reopen.py",
    "backups/bodies/restore.py",
    "backups/bodies/retention.py",
    "backups/bodies/schedule.py",
    "backups/convention.py",
    "bootstrap/bodies/certificate_email.py",
    "bootstrap/bodies/foundation.sh",
    "bootstrap/bodies/foundation_read.sh",
    "cache/bodies/instance.py",
    "cache/convention.py",
    "cache/laravel.py",
    "databases/binding.py",
    "databases/bodies/site.py",
    "laravel/bodies/common.py",
    "laravel/bodies/create.py",
    "laravel/bodies/deploy.py",
    "laravel/bodies/pending.py",
    "laravel/bodies/rollback.py",
    "laravel/bodies/settings.py",
    "logs/bodies/journal_retention.py",
    "logs/bodies/read.py",
    "logs/bodies/rotation.py",
    "logs/journal_retention_change.py",
    "maintenance/bodies/observe.py",
    "maintenance/bodies/restart.py",
    "maintenance/bodies/run.py",
    "maintenance/bodies/schedule.py",
    "maintenance/change.py",
    "maintenance/convention.py",
    "maintenance/restart.py",
    "operations/bodies/clear_runs.sh",
    "operations/bodies/mutation_lock.py",
    "runtimes/automatic.py",
    "runtimes/bodies/automatic.py",
    "runtimes/bodies/automatic_tools.py",
    "runtimes/catalog_pins.json",
    "runtimes/bodies/add.sh",
    "runtimes/bodies/defaults.py",
    "runtimes/bodies/masters.py",
    "runtimes/bodies/php-fpm@.service",
    "runtimes/bodies/probe.php",
    "runtimes/bodies/read.py",
    "runtimes/bounded.py",
    "runtimes/configuration.py",
    "runtimes/live.py",
    "runtimes/signed.py",
    "security/bodies/automatic_updates.sh",
    "security/bodies/check_updates.sh",
    "security/bodies/observe_updates.py",
    "security/bodies/firewall.sh",
    "security/bodies/restart.sh",
    "security/bodies/sign_in.sh",
    "security/bodies/install_updates.sh",
    "sites/bodies/admission.py",
    "sites/bodies/client_change.py",
    "sites/bodies/common.py",
    "sites/bodies/create.py",
    "sites/bodies/domains.py",
    "sites/bodies/logrotate.py",
    "sites/bodies/node.py",
    "sites/bodies/php_runtime.py",
    "sites/bodies/pool.conf",
    "sites/bodies/pool.py",
    "sites/bodies/pool_boundary.py",
    "sites/bodies/pool_change.py",
    "sites/bodies/readiness.py",
    "sites/bodies/remove.py",
    "sites/bodies/site_fpm.py",
    "sites/configuration.py",
    "sites/names.py",
    "sites/serving.py",
    "wordpress/bodies/actions.py",
    "wordpress/bodies/install.py",
    "wordpress/bodies/settings.py",
    "wordpress/convention.py",
)


def digests() -> dict[str, str]:
    """The current digest of every shared source, keyed by repository-relative path."""
    return {path: hashlib.sha256((REPOSITORY / path).read_bytes()).hexdigest() for path in SOURCES}


def read() -> dict[str, str]:
    """The recorded manifest, validated as it is read."""
    document = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("version") != FORMAT:
        raise ValueError(f"{MANIFEST.name} is not a format {FORMAT} manifest.")
    sources = document.get("sources")
    if not isinstance(sources, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in sources.items()
    ):
        raise ValueError(f"{MANIFEST.name} does not hold a source digest map.")
    return sources


class BaselineRefused(ValueError):
    """A harness-only baseline cannot absorb this change."""


def baseline_document(
    recorded: Mapping[str, str],
    current: Mapping[str, str],
    *,
    current_inputs: Mapping[str, str],
    command_inputs: Mapping[str, str],
    capture_pins: Mapping[str, str],
    capture_states: Mapping[str, str],
    command_neutral: bool = False,
) -> dict[str, object]:
    """The manifest for additions that no recorded command embeds.

    A changed or removed source can change command text a transcript replays, so it still
    needs the recording pass. A new harness-only file does not.
    """
    removed = sorted(set(recorded) - set(current))
    changed = sorted(
        path for path in set(recorded) & set(current) if recorded[path] != current[path]
    )
    if removed and not set(removed) <= set(MUTATION_SOURCES):
        raise BaselineRefused(
            "Shared sources were removed; run scripts/record-all-transcripts.sh: "
            + ", ".join(removed)
        )
    if changed and not command_neutral:
        raise BaselineRefused(
            "Shared source text changed; run scripts/record-all-transcripts.sh, or "
            "scripts/refresh-transcript-baseline.sh --command-neutral when the edit cannot "
            "change a recorded command: " + ", ".join(changed)
        )
    return {
        "version": FORMAT,
        "sources": dict(sorted(current.items())),
        "capture_inputs": dict(sorted(current_inputs.items())),
        "capture_command_inputs": dict(sorted(command_inputs.items())),
        "capture_pins": dict(capture_pins),
        "capture_states": dict(capture_states),
    }


def refresh_baseline(*, command_neutral: bool = False) -> tuple[str, ...]:
    """Refresh the manifest for added harness-only or proven command-neutral sources.

    ``command_neutral`` is set only by ``scripts/refresh-transcript-baseline.sh
    --command-neutral`` after it replays every recorded transcript, so a changed command
    still needs the full recording pass.
    """
    document = json.loads(MANIFEST.read_text(encoding="utf-8"))
    recorded = read()
    current = digests()
    from . import recorded as transcripts
    from . import transcript_provenance as provenance

    states = {
        state: provenance.digest(transcripts.TRANSCRIPTS / f"{state}.json")
        for state in transcripts.stored()
    }
    if document.get("capture_pins") != transcripts.current_pins():
        raise BaselineRefused("Capture pins changed; run scripts/record-all-transcripts.sh.")
    if document.get("capture_states") != states:
        raise BaselineRefused(
            "Recorded transcript bytes changed; run scripts/record-all-transcripts.sh."
        )
    inputs = provenance.inputs()
    updated = baseline_document(
        recorded,
        current,
        current_inputs=inputs,
        command_inputs=provenance.command_inputs(),
        capture_pins=transcripts.current_pins(),
        capture_states=states,
        command_neutral=command_neutral,
    )
    temporary = MANIFEST.with_suffix(".tmp")
    temporary.write_text(json.dumps(updated, indent=2) + "\n", encoding="utf-8")
    temporary.replace(MANIFEST)
    return tuple(sorted(set(current) - set(recorded)))


def write(*, capture: dict[str, object] | None = None) -> Path:
    """Write the current digest map; run after `scripts/record-all-transcripts.sh`."""
    if capture is None:
        raise ValueError("A verified capture pass is required; use record-all-transcripts.sh")
    document = {"version": FORMAT, "sources": dict(sorted(digests().items())), **capture}
    temporary = MANIFEST.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(document, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(MANIFEST)
    return MANIFEST


def stale() -> tuple[str, ...]:
    """The shared sources whose digest differs from the recorded manifest."""
    recorded = read()
    current = digests()
    changes = {
        path for path in set(recorded) | set(current) if recorded.get(path) != current.get(path)
    }
    from . import recorded as transcripts
    from . import transcript_provenance as provenance

    changes.update(f"capture:{state}" for state in provenance.plan(transcripts.stored()))
    # The capture audit also covers files that no recorded command embeds, such as a new
    # test helper or harness module. A changed audit means the recorded inputs no longer
    # describe this tree even when every source digest still matches.
    if not provenance.audited_exclusion():
        changes.add("audit")
    return tuple(sorted(changes))


class Remedy(StrEnum):
    """The command that brings a stale manifest up to date.

    docs/quality.md#recorded-transcripts names when each one applies.
    """

    REFRESH = "scripts/refresh-transcript-baseline.sh"
    COMMAND_NEUTRAL = "scripts/refresh-transcript-baseline.sh --command-neutral"
    RECORD = "scripts/record-all-transcripts.sh --affected"

    @property
    def reason(self) -> str:
        """What moved, in the words the push and commit hooks both print."""
        match self:
            case Remedy.REFRESH:
                return "only harness inputs changed"
            case Remedy.COMMAND_NEUTRAL:
                return "shared source hashes moved"
            case Remedy.RECORD:
                return "capture pins or recorded transcripts changed"


def remedy(changes: Collection[str]) -> Remedy:
    """The remedy for the entries ``stale()`` reports."""
    if set(changes) <= {"audit"}:
        return Remedy.REFRESH
    if any(change != "audit" and not change.startswith("capture:") for change in changes):
        return Remedy.COMMAND_NEUTRAL
    return Remedy.RECORD


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ["write"]:
        print(  # noqa: T201
            "Use scripts/record-all-transcripts.sh; direct writes have no capture receipts",
            file=sys.stderr,
        )
        return 1
    if arguments in (["refresh-baseline"], ["refresh-baseline", "--command-neutral"]):
        try:
            added = refresh_baseline(command_neutral=len(arguments) == 2)
        except BaselineRefused as error:
            print(str(error), file=sys.stderr)  # noqa: T201
            return 1
        print("Added harness-only sources: " + (", ".join(added) or "none"))  # noqa: T201
        return 0
    if arguments:
        print(  # noqa: T201
            "usage: python -m discovery.source_manifest "
            "[write|refresh-baseline [--command-neutral]]",
            file=sys.stderr,
        )
        return 2
    changes = stale()
    for path in changes:
        print(path)  # noqa: T201
    if not changes:
        return 0
    needed = remedy(changes)
    advice = f"{needed.reason}; run {needed}"
    if needed is Remedy.COMMAND_NEUTRAL:
        advice += f". It replays every recorded transcript; if it refuses, run {Remedy.RECORD}"
    print(f"stale transcript manifest: {advice}", file=sys.stderr)  # noqa: T201
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
