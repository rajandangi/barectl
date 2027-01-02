"""Recognize a supported runtime build that the catalog lock does not list.

docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md. A scheduled update
installs builds newer than a Barectl release's lock. The store path's name gives the release
line and version, and the official cache's signature covers that name. Assembled as source
text into every native program that recognizes a runtime, so it imports only the standard
library.
"""

import functools
import json
import re
import subprocess

NIX = "/nix/var/nix/profiles/default/bin/nix"
# https://nix.dev/manual/nix/latest/command-ref/conf-file#conf-trusted-public-keys
SIGNING_KEY = "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
REDIS_OBJECT = "/lib/php/extensions/redis.so"
_STORE_PREFIX = r"/nix/store/[0-9a-df-np-sv-z]{32}-"
# The runtimes the automatic schedule updates; TOOL_LINES has its tools. The redis name carries no PHP line; loading it in that
# line's PHP proves the match.
RUNTIME_LINES: dict[str, str] = {
    "php84": r"php-with-extensions-(8\.4\.[0-9]{1,3})",
    "php85": r"php-with-extensions-(8\.5\.[0-9]{1,3})",
    "nodejs_22": r"nodejs-(22\.[0-9]{1,3}\.[0-9]{1,3})",
    "nodejs_24": r"nodejs-(24\.[0-9]{1,3}\.[0-9]{1,3})",
    "php84_redis": r"php-redis-([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})",
    "php85_redis": r"php-redis-([0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3})",
}
# docs/adr/0045-update-runtimes-on-the-server-from-the-signed-channel.md#decision
TOOL_LINES: dict[str, str] = {
    "caddy": r"caddy-(2\.[0-9]{1,3}\.[0-9]{1,3})",
    "composer": r"composer-(2\.[0-9]{1,3}\.[0-9]{1,3})",
    "haproxy": r"haproxy-(3\.3\.[0-9]{1,3})",
    "restic": r"restic-(0\.20\.[0-9]{1,3})",
    "wp-cli": r"wp-cli-(2\.[0-9]{1,3}\.[0-9]{1,3})",
}
RECOGNIZED_LINES: dict[str, str] = {**RUNTIME_LINES, **TOOL_LINES}


def named_version(entry: str, path: str) -> str:
    """The version ``path`` names for ``entry``'s release line, or ``""``."""
    pattern = RECOGNIZED_LINES.get(entry)
    match = re.fullmatch(_STORE_PREFIX + pattern, path) if pattern else None
    return match.group(1) if match else ""


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _nix(*arguments: str) -> str | None:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed native argv and a checked store path
            [NIX, "--extra-experimental-features", "nix-command", *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    return None if completed.returncode else completed.stdout


@functools.cache
def officially_signed(path: str) -> bool:
    """Whether this server holds ``path`` with the official cache's own signature.

    Nix accepts a content-addressed path without any signature, so a path someone added by
    hand passes ``store verify``; only a path without a content address is judged by its key.
    """
    described = _nix("path-info", "--json", "--json-format", "1", "--sigs", path)
    if described is None:
        return False
    try:
        value: object = json.loads(described)
    except ValueError:
        return False
    details = value.get(path) if isinstance(value, dict) else None
    if not isinstance(details, dict) or "ca" not in details or details["ca"] is not None:
        return False
    return (
        _nix(
            "store",
            "verify",
            "--no-contents",
            "--sigs-needed",
            "1",
            "--option",
            "trusted-public-keys",
            SIGNING_KEY,
            path,
        )
        is not None
    )


def signed_version(entry: str, path: str) -> str:
    """The version of an official build of ``entry``'s release line at ``path``, or ``""``."""
    version = named_version(entry, path)
    return version if version and officially_signed(path) else ""
