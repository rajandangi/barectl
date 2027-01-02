"""Host foundation behind the change engine's four-member seam.

docs/bootstrap.md#host-foundation and ADRs 0026 to 0028.
"""

import hashlib
import importlib.resources
import json
import re
import shlex
from collections.abc import Collection
from dataclasses import dataclass
from typing import Final

from discovery.root_read import run_root
from discovery.ssh import RemoteShell
from operations import recovery
from operations.consent import DeclaredEffect, Scope
from operations.engine import BodyContext, ChangeKind, NativeBody, ReviewDraft
from operations.inputs import EMPTY_INPUTS, PreparationInputs
from operations.models import ChangeReview
from runtimes.catalog import Architecture, architecture_of, load
from runtimes.updates import installed_builds
from sites.observation import PROXY_INVENTORY_COMMAND
from sites.serving import service_units

from .bodies.reasons import FOUNDATION_REASONS
from .standing import HostJudgment, Standing

SLUG: Final = "host_foundation"
LABEL: Final = "Set up server"
STAGES: Final = ("preflight", "Nix", "catalog", "Caddy", "journald", "verify")
PROFILES: Final = ("caddy", "composer", "wp-cli", "haproxy")
_RESOURCES = importlib.resources.files("bootstrap.bodies")
READ_SOURCE: Final = (
    _RESOURCES.joinpath("foundation_read.sh")
    .read_text()
    .replace("# PROXY_INVENTORY_DIGEST", PROXY_INVENTORY_COMMAND)
)
READ_COMMAND: Final = "sh -c " + shlex.quote(READ_SOURCE + "\nfoundation_read\n")


def serving_units_install() -> str:
    commands = []
    for path, content in service_units().items():
        digest = hashlib.sha256(content.encode()).hexdigest()
        commands.append(
            f"if [ -e '{path}' ] || [ -L '{path}' ]; then\n"
            f"  [ ! -L '{path}' ] && [ \"$(stat -c '%u %g %a %h' '{path}')\" = '0 0 644 1' ] && "
            f"[ \"$(sha256sum '{path}' | cut -d' ' -f1)\" = '{digest}' ] || refused foreign_stack\n"
            f"else printf %s {shlex.quote(content)} > '{path}'; chmod 644 '{path}'; fi"
        )
    return "\n".join(commands)


def serving_units_digest() -> str:
    return hashlib.sha256(
        "".join("0 0 644 1\n" + value for value in service_units().values()).encode()
    ).hexdigest()


BODY_BYTES: Final = (
    _RESOURCES.joinpath("foundation.sh")
    .read_text()
    .replace("# FOUNDATION_READ", READ_SOURCE)
    .replace("# SITE_SERVICE_UNITS", serving_units_install())
    .replace("# RESTART_RUNTIME_MASTERS", recovery.runtime_masters_shell().rstrip("\n"))
    .replace(
        "# PROXY_INVENTORY_PREFLIGHT",
        '[ "$(' + PROXY_INVENTORY_COMMAND + ")\" = '[]' ] || refused foreign_stack",
    )
    .rstrip("\n")
    .encode()
)
BODY_SHA256: Final = hashlib.sha256(BODY_BYTES).hexdigest()
_FIXED_SOURCE: Final = _RESOURCES.joinpath("foundation.sh").read_text()
CADDY_CONFIG: Final = _FIXED_SOURCE.split("<<'CONFIG'\n", 2)[2].split("\nCONFIG", 1)[0]
CADDY_UNIT: Final = _FIXED_SOURCE.split("<<'UNIT'\n", 1)[1].split("\nUNIT", 1)[0]
JOURNAL_CONFIG: Final = (
    "[Journal]" + _FIXED_SOURCE.split("printf '[Journal]", 1)[1].split("' >", 1)[0]
).replace("\\n", "\n")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_BOOT = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_RETENTION_FILE = re.compile(
    r"missing|[0-9]{1,10} [0-9]{1,10} [0-7]{3,4} [0-9]{1,10} "
    r"(?:file [0-9a-f]{64}|directory|symlink|other)"
)
_JOURNAL_VALUE = re.compile(r"[A-Za-z0-9.%:+-]{0,32}")


@dataclass(frozen=True)
class FoundationEvidence:
    standing: HostJudgment | None
    architecture: Architecture | None
    boot_id: str
    uptime_centiseconds: int | None
    precondition_digest: str
    complete: bool
    nix_supported: bool = False
    caddy_shape: str = "absent"
    profiles: tuple[tuple[str, str], ...] = ()
    signed: tuple[str, ...] = ()


def read(shell: RemoteShell) -> dict[str, str] | None:
    result = run_root(shell, READ_COMMAND)
    if result.exit_status != 0 or result.truncated:
        return None
    values: dict[str, str] = {}
    allowed = {
        "digest",
        "boot",
        "uptime",
        "architecture",
        *PROFILES,
        "daemon",
        "caddy_state",
        "socket",
        "runtime",
        "journal",
        "journal_system_max_use",
        "journal_max_retention",
        "journal_retention_file",
        "caddy_valid",
        "caddy_json",
        "caddy_version",
        "caddy_executable",
        "caddy_pid",
        "daemon_restricted",
        "caddy_running_json",
        "caddy_shape",
        "caddy_user",
        "caddy_group",
        "caddy_exec",
        "caddy_directory",
        "sites_directory",
        "caddy_file",
        "caddy_unit",
        "nix_config",
        "serving_units",
    }
    for line in result.stdout.splitlines():
        name, separator, value = line.partition("\t")
        if not separator or name not in allowed or name in values:
            return None
        values[name] = value
    if not _DIGEST.fullmatch(values.get("digest", "")):
        return None
    if not _BOOT.fullmatch(values.get("boot", "")):
        return None
    if not re.fullmatch(r"[0-9]{1,16}", values.get("uptime", "")):
        return None
    if not _RETENTION_FILE.fullmatch(values.get("journal_retention_file", "")):
        return None
    for name in ("journal_system_max_use", "journal_max_retention"):
        if name not in values or not _JOURNAL_VALUE.fullmatch(values[name]):
            return None
    return values


def complete(
    values: dict[str, str], architecture: Architecture, signed: Collection[str] = ()
) -> bool:
    """Whether ``values`` show the whole Target stack.

    ``signed`` holds the unlisted builds whose official signature the server verified.
    """
    builds = installed_builds(
        architecture, {entry: values.get(entry, "") for entry in PROFILES}, signed
    )
    if set(builds) != set(PROFILES):
        return False
    return (
        values.get("serving_units") == serving_units_digest()
        and values.get("nix_config") == "0 0 644"
        and values.get("daemon") == "active"
        and values.get("daemon_restricted") == "yes"
        and caddy_supported(values)
        and values.get("caddy_state") == "active"
        and values.get("socket") == "600"
        and values.get("runtime") == "700"
        and values.get("journal") == "persistent"
        and values.get("caddy_valid") == "yes"
        and values.get("caddy_executable") == builds["caddy"].path + "/bin/caddy"
        and values.get("caddy_version", "").split(" ", 1)[0] == "v" + builds["caddy"].version
        and supported_caddy(values.get("caddy_json", ""))
        and same_caddy(values.get("caddy_json", ""), values.get("caddy_running_json", ""))
    )


def caddy_supported(values: dict[str, str]) -> bool:
    return (
        values.get("caddy_valid") == "yes"
        and supported_caddy(values.get("caddy_json", ""))
        and _caddy_owner_supported(values)
    )


def caddy_recognized(values: dict[str, str]) -> bool:
    return (
        values.get("caddy_valid") == "yes"
        and recognized_caddy(values.get("caddy_json", ""))
        and _caddy_owner_supported(values)
    )


def _caddy_owner_supported(values: dict[str, str]) -> bool:
    return (
        values.get("caddy_user") == "caddy"
        and values.get("caddy_group") == "caddy"
        and "path=/nix/var/nix/profiles/barectl/caddy/bin/caddy ;" in values.get("caddy_exec", "")
        and "run --environ --config /etc/caddy/Caddyfile --adapter caddyfile"
        in values.get("caddy_exec", "")
        and values.get("caddy_directory") == "0 0 755"
        and values.get("sites_directory") == "0 0 755"
        and values.get("caddy_file") == "0 0 644"
        and values.get("caddy_unit") == "0 0 644"
    )


def same_caddy(adapted: str, running: str) -> bool:
    try:
        return bool(adapted and running) and json.loads(adapted) == json.loads(running)
    except ValueError:
        return False


def supported_caddy(text: str) -> bool:
    """The current foundation convention: automatic HTTPS is on and no server disables it."""
    servers = _caddy_servers(text)
    if servers is None or not all(_supported_server(server) for server in servers.values()):
        return False
    return not any(_disables_auto_https(server) for server in servers.values())


def recognized_caddy(text: str) -> bool:
    """The recognized convention, including the earlier main configuration that turned
    automatic HTTPS off, so Set up server can finish it (docs/tls.md).
    """
    servers = _caddy_servers(text)
    return servers is not None and all(_supported_server(server) for server in servers.values())


def _caddy_servers(text: str) -> dict[str, object] | None:
    """Interpret Caddy's adapted native JSON, never the Caddyfile syntax."""
    try:
        value: object = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    admin = value.get("admin")
    apps = value.get("apps")
    if not isinstance(admin, dict) or admin.get("listen") not in {
        "unix//run/caddy/admin.sock",
        "unix//run/caddy/admin.sock|0600",
    }:
        return None
    if not isinstance(apps, dict) or not isinstance(http := apps.get("http"), dict):
        return None
    servers = http.get("servers")
    if not isinstance(servers, dict) or not servers:
        return None
    return servers


def _disables_auto_https(server: object) -> bool:
    if not isinstance(server, dict):
        return False
    automatic = server.get("automatic_https")
    return isinstance(automatic, dict) and automatic.get("disable") is True


def _host_matched(route: object) -> bool:
    if (
        not isinstance(route, dict)
        or not isinstance(matches := route.get("match"), list)
        or not matches
    ):
        return False
    for match in matches:
        if (
            not isinstance(match, dict)
            or not isinstance(hosts := match.get("host"), list)
            or not hosts
        ):
            return False
        if any(
            not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9.-]{1,253}", host)
            for host in hosts
        ):
            return False
    return True


def _supported_server(server: object) -> bool:
    """One adapted HTTP server in the supported foundation or site shape.

    The ``:80`` server holds host-matched site and redirect routes before the catch-all
    that answers unknown hosts 404. An HTTPS site's own route lives in a ``:443`` server
    whose every route is host-matched, so ``strict_sni_host`` refuses unknown names.
    """
    if not isinstance(server, dict) or server.get("strict_sni_host") is not True:
        return False
    listen = server.get("listen")
    if listen not in ([":80"], [":443"]):
        return False
    routes = server.get("routes")
    if not isinstance(routes, list) or not routes:
        return False
    if listen == [":443"]:
        return all(_host_matched(route) for route in routes)
    if not all(_host_matched(route) for route in routes[:-1]):
        return False
    return _is_catch_all(routes[-1])


def _is_catch_all(fallback: object) -> bool:
    if not isinstance(fallback, dict) or "match" in fallback:
        return False
    handlers = fallback.get("handle")
    if not isinstance(handlers, list) or len(handlers) != 1:
        return False
    handler = handlers[0]
    if isinstance(handler, dict) and handler.get("handler") == "subroute":
        nested = handler.get("routes")
        if not isinstance(nested, list) or len(nested) != 1 or not isinstance(nested[0], dict):
            return False
        route = nested[0]
        if (
            set(route) != {"handle"}
            or not isinstance(route["handle"], list)
            or len(route["handle"]) != 1
        ):
            return False
        handler = route["handle"][0]
    return (
        isinstance(handler, dict)
        and handler.get("handler") == "static_response"
        and handler.get("status_code") == 404
    )


def inspect(shell: RemoteShell, inputs: PreparationInputs = EMPTY_INPUTS) -> FoundationEvidence:
    from discovery.observations import collect

    observed = collect(shell, sites=False)
    values = read(shell)
    architecture = architecture_of(observed.architecture.value or "")
    signed = observed.standing.signed if observed.standing else ()
    return FoundationEvidence(
        standing=observed.standing,
        architecture=architecture,
        boot_id=values["boot"] if values else "",
        uptime_centiseconds=int(values["uptime"]) if values else None,
        precondition_digest=values["digest"] if values else "",
        complete=bool(values and architecture and complete(values, architecture, signed)),
        nix_supported=bool(
            values
            and values.get("daemon_restricted") == "yes"
            and values.get("serving_units") == serving_units_digest()
            and values.get("nix_config") == "0 0 644"
            and observed.standing
            and ("Nix installation", "supported") in observed.standing.evidence
        ),
        caddy_shape="supported"
        if values and caddy_supported(values)
        else "older"
        if values and caddy_recognized(values)
        else values.get("caddy_shape", "unreadable")
        if values
        else "unreadable",
        profiles=tuple((entry, values.get(entry, "")) for entry in PROFILES) if values else (),
        signed=signed,
    )


def review(evidence: object, inputs: PreparationInputs = EMPTY_INPUTS) -> ReviewDraft:
    if not isinstance(evidence, FoundationEvidence):
        raise ValueError("Not foundation evidence.")
    reasons = list(
        evidence.standing.reasons if evidence.standing else ("Host evidence unavailable.",)
    )
    catalog = load()
    retained = (
        installed_builds(evidence.architecture, dict(evidence.profiles), evidence.signed)
        if evidence.architecture
        else {}
    )
    reasons.extend(
        f"The {entry} profile has an unknown catalog build: {path}."
        for entry, path in evidence.profiles
        if path and entry not in retained
    )
    if evidence.architecture is None or evidence.uptime_centiseconds is None:
        reasons.append("The foundation's architecture or native clock could not be read.")
    if not _DIGEST.fullmatch(evidence.precondition_digest) or not _BOOT.fullmatch(evidence.boot_id):
        reasons.append("The foundation preconditions could not be read.")
    document: dict[str, object] = {"version": 1, "body_sha256": BODY_SHA256}
    effects: tuple[DeclaredEffect, ...] = ()
    if not reasons and evidence.architecture:
        installer = catalog.installer(evidence.architecture)
        builds = {b.entry: b for b in catalog.offered(evidence.architecture) if b.entry in PROFILES}
        builds.update(retained)
        document.update(
            architecture=str(evidence.architecture),
            precondition_digest=evidence.precondition_digest,
            installer_url=installer.url,
            installer_sha256=installer.sha256,
            profiles={entry: builds[entry].path for entry in PROFILES},
            retained_profiles={entry: build.path for entry, build in retained.items()},
            nix_mode="keep" if evidence.nix_supported else "install",
            caddy_mode=(
                "keep"
                if evidence.caddy_shape == "supported"
                else "refresh"
                if evidence.caddy_shape == "older"
                else "install"
            ),
            details=[
                {
                    "label": "Main Caddy configuration",
                    "value": "/etc/caddy/Caddyfile (root:root, 0644):\n" + CADDY_CONFIG,
                },
                {
                    "label": "Caddy systemd unit",
                    "value": "/etc/systemd/system/caddy.service (root:root, 0644):\n" + CADDY_UNIT,
                },
                {
                    "label": "Persistent native journal",
                    "value": "/etc/systemd/journald.conf.d/50-barectl.conf (root:root, 0644):\n"
                    + JOURNAL_CONFIG,
                },
                {
                    "label": "Nix installer",
                    "value": f"{installer.version}: {installer.url}; SHA-256 {installer.sha256}",
                },
                {
                    "label": "Catalog profiles",
                    "value": "; ".join(f"{entry}: {builds[entry].path}" for entry in PROFILES),
                },
                {
                    "label": "Network destinations",
                    "value": "releases.nixos.org and cache.nixos.org over HTTPS. "
                    "Only signed official-cache builds; no local builds.",
                },
                {
                    "label": "Estimates",
                    "value": "Catalog download up to "
                    f"{sum(b.download_size for b in builds.values())} "
                    "bytes; unpacked closures up to "
                    f"{sum(b.closure_size for b in builds.values())} "
                    "bytes plus Nix. Shared closure bytes may be counted more than once. "
                    "Admission headroom is 4 GiB disk and 900 MiB memory, unqualified.",
                },
                {
                    "label": "Installer profile edits",
                    "value": "/etc/bash.bashrc, /etc/bashrc, /etc/zshrc, "
                    "/etc/bashrc.backup-before-nix or corresponding backup files where present. "
                    "The official installer adds its daemon shell hook.",
                },
                {
                    "label": "Reserved identities",
                    "value": "nixbld group and nixbld1 to nixbld32, UIDs 30001 to 30032; "
                    "caddy system user/group. Site IDs apply, site, repo and backup are reserved.",
                },
                {
                    "label": "Services",
                    "value": "nix-daemon.socket and nix-daemon.service; Caddy; "
                    "persistent systemd-journald. The Nix daemon stays running after use. "
                    "Caddy starts with a private Unix admin endpoint, directory 0700 and "
                    "socket 0600, and unknown hosts receive HTTP 404.",
                },
            ],
        )
        if evidence.complete:
            document["note"] = "The observed host foundation is complete. No changes needed."
        elif evidence.standing and (
            evidence.standing.standing is Standing.FRESH
            or (evidence.nix_supported and evidence.caddy_shape in {"absent", "supported", "older"})
        ):
            effects = (
                DeclaredEffect(
                    Scope.SERVER,
                    (
                        "Keep the supported Nix daemon and complete the catalog profiles, "
                        if evidence.nix_supported
                        else "Install the pinned multi-user Nix daemon and exact catalog profiles, "
                    )
                    + (
                        "finish Caddy's automatic HTTPS for the site files, "
                        if evidence.caddy_shape == "older"
                        else "start Caddy with automatic HTTPS, "
                    )
                    + "a private Unix admin socket, and the persistent native journal.",
                ),
            )
        else:
            reasons.append(
                "The foundation has unrecognized partial native configuration. "
                "Resolve the named evidence before preparing again; Barectl will not overwrite it."
            )
    return ReviewDraft(
        kind=SLUG,
        intent="Set up this server's host foundation.",
        effects=effects,
        stages=STAGES,
        postconditions=("Fresh native evidence recognizes the complete Target stack.",),
        refusals=tuple(reasons),
        boot_id=evidence.boot_id,
        uptime_centiseconds=evidence.uptime_centiseconds,
        document=document,
    )


def reviewed_profiles(document: dict[str, object], architecture: Architecture) -> dict[str, str]:
    catalog = load()
    profiles = {b.entry: b.path for b in catalog.offered(architecture) if b.entry in PROFILES}
    retained = document.get("retained_profiles", {})
    if not isinstance(retained, dict):
        raise ValueError("Invalid retained foundation profiles.")
    for entry, path in retained.items():
        if not isinstance(entry, str) or entry not in PROFILES or not isinstance(path, str):
            raise ValueError("Invalid retained foundation profile.")
        # The review's read verified an unlisted build's signature, and the body refuses a
        # profile that no longer selects the reviewed path.
        build = catalog.recognise(architecture, path)
        if build is None or build.entry != entry:
            raise ValueError("The retained profiles are outside the reviewed catalog.")
        profiles[entry] = path
    if document.get("profiles") != profiles:
        raise ValueError("The profiles are outside the reviewed catalog.")
    return profiles


def body(document: dict[str, object], context: BodyContext) -> NativeBody:
    if (
        type(document.get("version")) is not int
        or document.get("version") != 1
        or document.get("body_sha256") != BODY_SHA256
    ):
        raise ValueError("Unsupported foundation review.")
    architecture = document.get("architecture")
    if architecture not in tuple(Architecture):
        raise ValueError("Unsupported foundation architecture.")
    catalog = load()
    installer = catalog.installer(Architecture(str(architecture)))
    if (
        document.get("installer_url") != installer.url
        or document.get("installer_sha256") != installer.sha256
    ):
        raise ValueError("The installer is outside the reviewed catalog.")
    expected_profiles = reviewed_profiles(document, installer.architecture)
    nix_mode = document.get("nix_mode")
    caddy_mode = document.get("caddy_mode")
    if (
        not isinstance(nix_mode, str)
        or nix_mode not in {"keep", "install"}
        or not isinstance(caddy_mode, str)
        or caddy_mode not in {"keep", "install", "refresh"}
    ):
        raise ValueError("Invalid reviewed foundation stages.")
    digest = document.get("precondition_digest")
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError("The foundation digest is invalid.")
    return NativeBody(
        BODY_BYTES,
        (
            digest,
            installer.url,
            installer.sha256,
            *(expected_profiles[entry] for entry in PROFILES),
            str(nix_mode),
            str(caddy_mode),
        ),
    )


def verify(shell: RemoteShell, review: ChangeReview) -> bool | None:
    body(review.document, BodyContext("", "", 0))
    observed = inspect(shell)
    return (
        None
        if observed.standing is None
        else observed.complete and observed.standing.standing is Standing.TARGET_STACK
    )


HOST_FOUNDATION: Final = ChangeKind(
    slug=SLUG,
    label=LABEL,
    inspect=inspect,
    review=review,
    body=body,
    verify=verify,
    refresh_discovery=True,
    reasons=FOUNDATION_REASONS,
    body_sources=("bootstrap/bodies/foundation.sh",),
)
