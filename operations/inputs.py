"""Versioned, non-secret preparation selection, validated before opening SSH."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from sites.bodies.pool import SitePool

INVALID_INPUTS = "Barectl refused invalid preparation inputs. Prepare a new review."


class InputShape(StrEnum):
    SELECTION = "selection"
    SITE_CREATE = "site_create"
    WORDPRESS_CREATE = "wordpress_create"
    LARAVEL_CREATE = "laravel_create"
    SITE_RUNTIME = "site_runtime"
    SITE_READINESS = "site_readiness"
    SITE_DOMAINS = "site_domains"
    SITE_POOL = "site_pool"
    SITE_CLIENT = "site_client"
    SITE_OBJECT_CACHE = "site_object_cache"
    SITE = "site"
    SITE_DATABASE = "site_database"
    SITE_RECOVERY_POINT = "site_recovery_point"
    SITE_REMOVE = "site_remove"
    LARAVEL_DEPLOY = "laravel_deploy"
    LARAVEL_ROLLBACK = "laravel_rollback"
    DATABASE_ENGINE = "database_engine"
    WORDPRESS_PASSWORD = "wordpress_password"  # noqa: S105 - a shape name, not a secret
    WORDPRESS_CORE = "wordpress_core"
    LARAVEL_ENVIRONMENT = "laravel_environment"
    WORDPRESS_SETTINGS = "wordpress_settings"
    CERTIFICATE_EMAIL = "certificate_email"
    FIREWALL = "firewall"
    AUTOMATION_SCHEDULE = "automation_schedule"
    BACKUP_SCHEDULE = "backup_schedule"
    LARAVEL_QUEUE_WORKERS = "laravel_queue_workers"
    SITE_LOG_ROTATION = "site_log_rotation"
    JOURNAL_RETENTION = "journal_retention"
    MAINTENANCE_SCHEDULE = "maintenance_schedule"
    # The same, for a schedule that may also keep the server's own timing.
    SERVER_TIMED_SCHEDULE = "server_timed_schedule"
    OFFSITE_STORAGE = "offsite_storage"
    SITE_BACKUP_POINT = "site_backup_point"
    BACKUP_RETENTION = "backup_retention"
    BACKUP_CAPTURE = "backup_capture"
    CONNECT_OFFSITE_STORAGE = "connect_offsite_storage"
    REPLACE_RECOVERY_PASSPHRASE = "replace_recovery_passphrase"  # noqa: S105 - a shape name
    REMOVED_BACKUP = "removed_backup"


@dataclass(frozen=True)
class PreparationInputs:
    selection: str = ""
    identifier: str = ""
    names: tuple[str, ...] = ()
    # The retained release a Roll back selects; empty for every other kind.
    release: str = ""
    # The recovery point a restore selects; empty for every other kind.
    point: str = ""
    # A restore from the kept backups of a removed site names that site; empty otherwise.
    source: str = ""
    # A reviewed backup retention period in days; 0 for every other kind.
    days: int = 0
    # The site's Deploy switch: pending migrations run only when this is true.
    migrations: bool = True
    # A full capture prepared from a Deploy confirm screen offers its completion link back
    # to Deploy (#407); the engine gains no chain of its own.
    from_deploy: bool = False
    # Whether a created site is served over HTTPS. The dashboard passes True; the native
    # scenarios and the change kind's own default keep sites HTTP-only unless asked.
    https: bool = False
    # The site's readiness path, for the one kind that changes it; empty otherwise.
    readiness: str = ""
    # A domains-and-HTTPS change: the site keeps its identifier, names and scheme change.
    domains: bool = False
    # A site pool's reviewed tunables, for the one kind that changes them.
    pool: SitePool | None = None
    # Whether the site's own cache PHP client (phpredis) is enabled (Phase C #390);
    # ``None`` means this is not a client change.
    php_client: bool | None = None
    # Whether the site's own object cache is on (Phase C #392), and its reviewed memory
    # limit in MiB when it is.
    object_cache: bool | None = None
    cache_mib: int = 0
    # The cache store a Laravel site used before Barectl turned its object cache on, from
    # the last applied review this controller recorded. ``cache_store_known`` is false on
    # a controller that has no such record, so turning the cache off refuses to guess.
    cache_store: str = ""
    cache_store_known: bool = False
    cache_store_present: bool = True
    # The primary domain a site-removal preparation uses when the server no longer names it.
    primary: str = ""
    # A database engine request that installs Git in the same reviewed transaction.
    git: bool = False
    # A Create Laravel site request: the repository locator, its branch or tag, and the
    # repository host's pasted fingerprint for an SSH locator (Phase B #382).
    repository: str = ""
    branch: str = ""
    fingerprint: str = ""
    # A Create WordPress site request: the site title, administrator username and email.
    # The administrator password travels only through the confidential input channel.
    title: str = ""
    admin_username: str = ""
    admin_email: str = ""
    # A settings review's changed keys and whether each is set or removed. Values never
    # enter the preparation: they travel only through the confidential channel.
    settings_changes: tuple[tuple[str, str], ...] = ()
    # A certificate contact email change: the optional address, or "" to remove the line.
    certificate_email: str | None = None
    # A site's scheduled-task change: "on", "off" or "run" (Phase C #357).
    schedule_state: str = ""
    # A site's one backup schedule (#402): its state plus the reviewed window.
    backup_schedule: bool = False
    frequency: str = ""
    at: str = ""
    # A backup schedule's scope or a restore's scope (database, files or the full site).
    scope: str = ""
    offsite: bool = False
    # A Laravel site's queue-worker action ("start", "stop", "restart") and, for a start,
    # the reviewed definition (Phase C #266).
    worker_action: str = ""
    worker_queues: tuple[str, ...] = ()
    worker_processes: int = 0
    worker_timeout: int = 0
    # Offsite storage: the one provider template and its non-secret location fields
    # (Phase D #403). Keys travel only through the confidential input channel.
    provider: str = ""
    bucket: str = ""
    region: str = ""
    account: str = ""
    # Connecting another server's offsite storage: the kit's prefix and source sites.
    prefix: str = ""
    sites: tuple[str, ...] = ()
    # A firewall change: turn on the standard, or add or remove one operator rule
    # (Phase E #306). ``network`` is empty for a rule from anywhere.
    firewall: bool = False
    port: str = ""
    protocol: str = ""
    network: str = ""
    # The server's reviewed journald retention pair (#551), both always set together.
    disk_cap: str = ""
    max_age: str = ""
    # One group of automatic updates (#623): ``schedule_state`` plus, when on, ``frequency``,
    # ``weekday`` for a weekly run, ``at`` and the time zone both are read in. ``selected``
    # holds the chosen options of a group that offers them (#640).
    maintenance: bool = False
    weekday: str = ""
    timezone: str = ""
    selected: tuple[str, ...] = ()

    def _settings_document(self) -> dict[str, object]:
        return {
            "version": 1,
            "identifier": self.identifier,
            "changes": [{"key": key, "action": action} for key, action in self.settings_changes],
        }

    def _wordpress_document(self) -> dict[str, object]:
        return {
            "version": 1,
            "selection": self.selection,
            "identifier": self.identifier,
            "names": list(self.names),
            "https": self.https,
            "title": self.title,
            "admin_username": self.admin_username,
            "admin_email": self.admin_email,
        }

    def _laravel_document(self) -> dict[str, object]:
        laravel: dict[str, object] = {
            "version": 1,
            "selection": self.selection,
            "identifier": self.identifier,
            "names": list(self.names),
            "https": self.https,
            "repository": self.repository,
            "branch": self.branch,
        }
        if self.fingerprint:
            laravel["fingerprint"] = self.fingerprint
        return laravel

    def document(self) -> dict[str, object]:  # noqa: C901 - every reviewed shape
        if self.maintenance:
            schedule: dict[str, object] = {"version": 1, "state": self.schedule_state}
            if self.at:
                schedule.update(
                    frequency=self.frequency,
                    weekday=self.weekday,
                    at=self.at,
                    timezone=self.timezone,
                )
            if self.selected:
                schedule["selected"] = list(self.selected)
            return schedule
        if self.disk_cap or self.max_age:
            return {"version": 1, "disk_cap": self.disk_cap, "max_age": self.max_age}
        if self.firewall:
            firewall: dict[str, object] = {"version": 1, "selection": self.selection}
            if self.selection != "on":
                firewall.update(port=self.port, protocol=self.protocol)
                if self.network:
                    firewall["network"] = self.network
            return firewall
        if self.days:
            return {
                "version": 1,
                "identifier": self.identifier,
                "days": self.days,
            }
        if self.backup_schedule:
            reviewed: dict[str, object] = {
                "version": 1,
                "identifier": self.identifier,
                "state": self.schedule_state,
            }
            if self.schedule_state == "on":
                reviewed.update(
                    frequency=self.frequency,
                    at=self.at,
                    scope=self.scope,
                    offsite=self.offsite,
                )
            return reviewed
        if self.prefix or self.sites:
            connect: dict[str, object] = {
                "version": 1,
                "provider": self.provider,
                "bucket": self.bucket,
                "prefix": self.prefix,
                "sites": list(self.sites),
            }
            if self.provider == "s3":
                connect["region"] = self.region
            else:
                connect["account"] = self.account
            return connect
        if self.provider:
            if self.provider == "s3":
                return {
                    "version": 1,
                    "provider": self.provider,
                    "bucket": self.bucket,
                    "region": self.region,
                }
            return {
                "version": 1,
                "provider": self.provider,
                "bucket": self.bucket,
                "account": self.account,
            }
        if self.worker_action:
            value: dict[str, object] = {
                "version": 1,
                "identifier": self.identifier,
                "action": self.worker_action,
            }
            if self.worker_action == "start":
                value.update(
                    queues=list(self.worker_queues),
                    processes=self.worker_processes,
                    timeout=self.worker_timeout,
                )
            return value
        if self.schedule_state:
            return {
                "version": 1,
                "identifier": self.identifier,
                "state": self.schedule_state,
            }
        if self.certificate_email is not None:
            return {"version": 1, "email": self.certificate_email}
        if self.php_client is not None:
            return {
                "version": 1,
                "identifier": self.identifier,
                "php_client": self.php_client,
            }
        if self.object_cache is not None:
            document: dict[str, object] = {
                "version": 1,
                "identifier": self.identifier,
                "object_cache": self.object_cache,
                "maxmemory_mib": self.cache_mib if self.object_cache else 0,
            }
            if self.cache_store_known:
                document.update(
                    cache_store_known=True,
                    cache_store_present=self.cache_store_present,
                    cache_store=self.cache_store,
                )
            return document
        if self.pool is not None:
            return {
                "version": 1,
                "identifier": self.identifier,
                "pool": self.pool.document(),
            }
        if self.settings_changes:
            return self._settings_document()
        if self.repository:
            return self._laravel_document()
        if self.title:
            return self._wordpress_document()
        return self._other_document()

    def _other_document(self) -> dict[str, object]:  # noqa: C901 - every other shape
        if self.domains:
            return {
                "version": 1,
                "identifier": self.identifier,
                "names": list(self.names),
                "https": self.https,
            }
        if self.release:
            return {"version": 1, "identifier": self.identifier, "release": self.release}
        if self.point:
            selected: dict[str, object] = {
                "version": 1,
                "identifier": self.identifier,
                "point": self.point,
            }
            if self.scope:
                selected["scope"] = self.scope
            if self.source:
                selected["source"] = self.source
            return selected
        if self.readiness:
            return {
                "version": 1,
                "identifier": self.identifier,
                "readiness": self.readiness,
            }
        if self.admin_username and not self.names and not self.selection:
            return {
                "version": 1,
                "identifier": self.identifier,
                "admin_username": self.admin_username,
            }
        if self.identifier and not self.names:
            if not self.selection:
                value: dict[str, object] = {"version": 1, "identifier": self.identifier}
                if self.primary:
                    value["primary"] = self.primary
                if not self.migrations:
                    value["migrations"] = False
                if self.from_deploy:
                    value["from_deploy"] = True
                return value
            return {"version": 1, "selection": self.selection, "identifier": self.identifier}
        if self.identifier:
            return {
                "version": 1,
                "selection": self.selection,
                "identifier": self.identifier,
                "names": list(self.names),
                "https": self.https,
            }
        if not self.selection:
            return {"version": 1}
        selection: dict[str, object] = {"version": 1, "selection": self.selection}
        if self.git:
            selection["git"] = True
        return selection


EMPTY_INPUTS = PreparationInputs()


def empty_inputs() -> dict[str, object]:
    return {"version": 1}


def decode_inputs(
    value: object, choices: tuple[str, ...], shape: InputShape = InputShape.SELECTION
) -> PreparationInputs:
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        raise ValueError(INVALID_INPUTS)
    if shape == InputShape.SELECTION:
        return _selection_inputs(value, choices)
    return _DECODERS[shape](value, choices)


def _selection_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    if not choices:
        if set(value) != {"version"}:
            raise ValueError(INVALID_INPUTS)
        return PreparationInputs()
    if set(value) != {"version", "selection"}:
        raise ValueError(INVALID_INPUTS)
    selection = value["selection"]
    if not isinstance(selection, str) or selection not in choices:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(selection)


def _firewall_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    selection = value.get("selection")
    if set(value) in (
        {"version", "selection"},
        {"version", "selection", "port", "protocol"},
        {"version", "selection", "port", "protocol", "network"},
    ) and isinstance(selection, str):
        raw_port = value.get("port", "")
        raw_protocol = value.get("protocol", "")
        raw_network = value.get("network", "")
        if (
            not isinstance(raw_port, str)
            or not isinstance(raw_protocol, str)
            or not isinstance(raw_network, str)
        ):
            raise ValueError(INVALID_INPUTS)
        port, protocol, network = raw_port, raw_protocol, raw_network
        if selection == "on" and (port or protocol or network):
            raise ValueError(INVALID_INPUTS)
        if selection in {"add", "remove"} and not (port and protocol):
            raise ValueError(INVALID_INPUTS)
        if selection not in {"on", "add", "remove"}:
            raise ValueError(INVALID_INPUTS)
        return PreparationInputs(
            selection, firewall=True, port=port, protocol=protocol, network=network
        )
    raise ValueError(INVALID_INPUTS)


def _domains_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import request

    if set(value) != {"version", "identifier", "names", "https"}:
        raise ValueError(INVALID_INPUTS)
    identifier, names, https = value["identifier"], value["names"], value["https"]
    if (
        not isinstance(identifier, str)
        or not isinstance(names, list)
        or not all(isinstance(name, str) for name in names)
        or type(https) is not bool
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, canonical_names = request(identifier, " ".join(names))
    except ValueError as error:
        raise ValueError(INVALID_INPUTS) from error
    if canonical != identifier or list(canonical_names) != names:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(
        identifier=identifier, names=canonical_names, https=https, domains=True
    )


def _site_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import request

    if set(value) not in (
        {"version", "selection", "identifier", "names"},
        {"version", "selection", "identifier", "names", "https"},
    ):
        raise ValueError(INVALID_INPUTS)
    identifier, names, selection = value["identifier"], value["names"], value["selection"]
    https = value.get("https", False)
    if (
        not isinstance(identifier, str)
        or not isinstance(names, list)
        or not all(isinstance(name, str) for name in names)
        or not isinstance(selection, str)
        or selection not in choices
        or type(https) is not bool
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        identifier, canonical = request(identifier, " ".join(names))
    except ValueError as error:
        raise ValueError(INVALID_INPUTS) from error
    if list(canonical) != names:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(selection, identifier, canonical, https=https)


def _laravel_create_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    from laravel.configuration import repository_locator, repository_ref, valid_fingerprint
    from sites.names import request

    required = {"version", "selection", "identifier", "names", "https", "repository", "branch"}
    if set(value) not in (required, required | {"fingerprint"}):
        raise ValueError(INVALID_INPUTS)
    identifier, names, selection = value["identifier"], value["names"], value["selection"]
    https, repository, branch = value.get("https", False), value["repository"], value["branch"]
    fingerprint = value.get("fingerprint", "")
    if (
        not isinstance(identifier, str)
        or not isinstance(names, list)
        or not all(isinstance(name, str) for name in names)
        or not isinstance(selection, str)
        or selection not in choices
        or type(https) is not bool
        or not isinstance(repository, str)
        or not isinstance(branch, str)
        or not isinstance(fingerprint, str)
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, canonical_names = request(identifier, " ".join(names))
        locator = repository_locator(repository)
        ref = repository_ref(branch)
    except ValueError as error:
        raise ValueError(INVALID_INPUTS) from error
    if canonical != identifier or list(canonical_names) != names:
        raise ValueError(INVALID_INPUTS)
    ssh = not locator.startswith("https://")
    if fingerprint and not valid_fingerprint(fingerprint):
        raise ValueError(INVALID_INPUTS)
    if ssh and not fingerprint:
        raise ValueError(INVALID_INPUTS)
    if not ssh and fingerprint:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(
        selection,
        identifier,
        canonical_names,
        https=https,
        repository=locator,
        branch=ref,
        fingerprint=fingerprint,
    )


def _admin_username_rule() -> re.Pattern[str]:
    from wordpress.convention import ADMIN_USERNAME

    return ADMIN_USERNAME


def _wordpress_create_inputs(
    value: dict[str, object], choices: tuple[str, ...]
) -> PreparationInputs:
    from sites.names import request

    required = {
        "version",
        "selection",
        "identifier",
        "names",
        "https",
        "title",
        "admin_username",
        "admin_email",
    }
    if set(value) != required:
        raise ValueError(INVALID_INPUTS)
    identifier, names, selection = value["identifier"], value["names"], value["selection"]
    https = value.get("https", False)
    title, admin_username, admin_email = (
        value["title"],
        value["admin_username"],
        value["admin_email"],
    )
    if (
        not isinstance(identifier, str)
        or not isinstance(names, list)
        or not all(isinstance(name, str) for name in names)
        or not isinstance(selection, str)
        or selection not in choices
        or type(https) is not bool
        or not isinstance(title, str)
        or not isinstance(admin_username, str)
        or not isinstance(admin_email, str)
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, canonical_names = request(identifier, " ".join(names))
    except ValueError as error:
        raise ValueError(INVALID_INPUTS) from error
    if (
        canonical != identifier
        or list(canonical_names) != names
        or not 1 <= len(title) <= 200
        or "\x00" in title
        or not _admin_username_rule().fullmatch(admin_username)
        or not re.fullmatch(r"[^@\s]{1,64}@[^@\s.]{1,190}\.[^@\s.]{2,20}", admin_email)
        or len(admin_email) > 100
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(
        selection,
        identifier,
        canonical_names,
        https=https,
        title=title,
        admin_username=admin_username,
        admin_email=admin_email,
    )


def _runtime_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import request

    if set(value) != {"version", "selection", "identifier"}:
        raise ValueError(INVALID_INPUTS)
    selection, identifier = value["selection"], value["identifier"]
    if (
        not isinstance(selection, str)
        or selection not in choices
        or not isinstance(identifier, str)
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(selection, identifier)


def _site_readiness_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import readiness_path, request

    if set(value) != {"version", "identifier", "readiness"}:
        raise ValueError(INVALID_INPUTS)
    identifier, readiness = value["identifier"], value["readiness"]
    if not isinstance(identifier, str) or not isinstance(readiness, str):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    path, problem = readiness_path(readiness)
    if canonical != identifier or problem or path != readiness:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, readiness=path)


def _site_pool_inputs(value: dict[str, object], _choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import request

    if set(value) != {"version", "identifier", "pool"}:
        raise ValueError(INVALID_INPUTS)
    identifier, pool = value["identifier"], SitePool.from_document(value["pool"])
    if not isinstance(identifier, str) or pool is None or not pool.valid_change():
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, pool=pool)


def _site_client_inputs(value: dict[str, object], _choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import request

    if set(value) != {"version", "identifier", "php_client"}:
        raise ValueError(INVALID_INPUTS)
    identifier, enabled = value["identifier"], value["php_client"]
    if not isinstance(identifier, str) or type(enabled) is not bool:
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, php_client=enabled)


def _site_object_cache_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from cache.convention import MAXMEMORY_MIB
    from sites.names import request

    base = {"version", "identifier", "object_cache", "maxmemory_mib"}
    optional = {"cache_store_known", "cache_store_present", "cache_store"}
    if not base <= set(value) <= base | optional:
        raise ValueError(INVALID_INPUTS)
    identifier, enabled, memory = value["identifier"], value["object_cache"], value["maxmemory_mib"]
    if not isinstance(identifier, str) or type(enabled) is not bool or type(memory) is not int:
        raise ValueError(INVALID_INPUTS)
    if enabled and memory not in MAXMEMORY_MIB:
        raise ValueError(INVALID_INPUTS)
    if not enabled and memory != 0:
        raise ValueError(INVALID_INPUTS)
    known = value.get("cache_store_known", False)
    present = value.get("cache_store_present", True)
    store = value.get("cache_store", "")
    if (
        type(known) is not bool
        or type(present) is not bool
        or not isinstance(store, str)
        or len(store) > 2048
        or any(character in "\x00\r\n" for character in store)
        or (not known and (present is not True or store))
        or (not present and store)
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(
        "",
        identifier,
        object_cache=enabled,
        cache_mib=memory,
        cache_store=store,
        cache_store_known=known,
        cache_store_present=present,
    )


def _database_engine_inputs(
    value: dict[str, object], choices: tuple[str, ...]
) -> PreparationInputs:
    if set(value) not in ({"version", "selection"}, {"version", "selection", "git"}):
        raise ValueError(INVALID_INPUTS)
    selection = value["selection"]
    git = value.get("git", False)
    if not isinstance(selection, str) or selection not in choices or type(git) is not bool:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(selection, git=git)


def _identifier_inputs(value: dict[str, object], choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import request

    if set(value) != {"version", "identifier"}:
        raise ValueError(INVALID_INPUTS)
    identifier = value["identifier"]
    if not isinstance(identifier, str):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier)


def _recovery_point_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    """A restore names its site, one Barectl recovery point and what to restore."""
    from backups import convention
    from sites.names import request

    if set(value) not in (
        {"version", "identifier", "point"},
        {"version", "identifier", "point", "scope"},
        {"version", "identifier", "point", "source"},
        {"version", "identifier", "point", "scope", "source"},
    ):
        raise ValueError(INVALID_INPUTS)
    identifier, point, scope = value["identifier"], value["point"], value.get("scope", "")
    source = value.get("source", "")
    if (
        not isinstance(identifier, str)
        or not isinstance(point, str)
        or not isinstance(scope, str)
        or scope not in ("", *convention.SCOPES)
        or not isinstance(source, str)
        or (source and convention.SITE_IDENTIFIER.fullmatch(source) is None)
    ):
        raise ValueError(INVALID_INPUTS)
    if convention.POINT.fullmatch(point) is None:
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, point=point, scope=scope, source=source)


def _site_remove_inputs(value: dict[str, object], _choices: tuple[str, ...]) -> PreparationInputs:
    """A site removal names its identifier and, when known, its primary domain fallback."""
    from sites.names import canonical_name, valid_identifier

    if set(value) not in (
        {"version", "identifier"},
        {"version", "identifier", "primary"},
    ):
        raise ValueError(INVALID_INPUTS)
    identifier = value["identifier"]
    if not isinstance(identifier, str) or not valid_identifier(identifier):
        raise ValueError(INVALID_INPUTS)
    primary = value.get("primary", "")
    if not isinstance(primary, str) or (primary and canonical_name(primary)[1]):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, primary=primary)


def _laravel_deploy_inputs(value: dict[str, object]) -> PreparationInputs:
    from sites.names import request

    keys = set(value)
    if keys not in ({"version", "identifier"}, {"version", "identifier", "migrations"}):
        raise ValueError(INVALID_INPUTS)
    identifier = value["identifier"]
    migrations = value.get("migrations", True)
    if not isinstance(identifier, str) or type(migrations) is not bool:
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, migrations=migrations)


def _wordpress_site(value: dict[str, object]) -> str:
    """The site identifier a WordPress action names."""
    from sites.names import valid_identifier

    if set(value) != {"version", "identifier"}:
        raise ValueError(INVALID_INPUTS)
    identifier = value["identifier"]
    if not isinstance(identifier, str) or not valid_identifier(identifier):
        raise ValueError(INVALID_INPUTS)
    return identifier


def _wordpress_core_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    return PreparationInputs("", _wordpress_site(value))


def _wordpress_password_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    if set(value) != {"version", "identifier", "admin_username"}:
        raise ValueError(INVALID_INPUTS)
    from wordpress.convention import ADMIN_USERNAME

    admin_username = value["admin_username"]
    if not isinstance(admin_username, str) or not ADMIN_USERNAME.fullmatch(admin_username):
        raise ValueError(INVALID_INPUTS)
    identifier = _wordpress_site({key: value[key] for key in ("version", "identifier")})
    return PreparationInputs("", identifier, admin_username=admin_username)


SETTING_KEY = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


def _settings_inputs(value: dict[str, object], _choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import valid_identifier

    if set(value) != {"version", "identifier", "changes"} or value.get("version") != 1:
        raise ValueError(INVALID_INPUTS)
    identifier, changes = value["identifier"], value["changes"]
    if not isinstance(identifier, str) or not valid_identifier(identifier):
        raise ValueError(INVALID_INPUTS)
    if not isinstance(changes, list) or not 1 <= len(changes) <= 64:
        raise ValueError(INVALID_INPUTS)
    decoded: list[tuple[str, str]] = []
    for change in changes:
        if not isinstance(change, dict) or set(change) != {"key", "action"}:
            raise ValueError(INVALID_INPUTS)
        key, action = change["key"], change["action"]
        if (
            not isinstance(key, str)
            or SETTING_KEY.fullmatch(key) is None
            or action not in ("set", "remove")
        ):
            raise ValueError(INVALID_INPUTS)
        decoded.append((key, str(action)))
    if len({key for key, _action in decoded}) != len(decoded):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, settings_changes=tuple(decoded))


RELEASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def valid_release_name(release: str) -> bool:
    """A retained release directory name: no path, no dot entry, no leading dash."""
    return bool(RELEASE_NAME.fullmatch(release)) and release not in {".", ".."}


def _laravel_rollback_inputs(value: dict[str, object]) -> PreparationInputs:
    from sites.names import request

    if set(value) != {"version", "identifier", "release"}:
        raise ValueError(INVALID_INPUTS)
    identifier, release = value["identifier"], value["release"]
    if not isinstance(identifier, str) or not isinstance(release, str):
        raise ValueError(INVALID_INPUTS)
    if not valid_release_name(release):
        raise ValueError(INVALID_INPUTS)
    try:
        canonical, _ = request(identifier, "example.com")
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    if canonical != identifier:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, (), release)


def _schedule_inputs(value: dict[str, object], _choices: tuple[str, ...]) -> PreparationInputs:
    from sites.names import valid_identifier

    if set(value) != {"version", "identifier", "state"} or value.get("version") != 1:
        raise ValueError(INVALID_INPUTS)
    identifier, state = value["identifier"], value["state"]
    if (
        not isinstance(identifier, str)
        or not valid_identifier(identifier)
        or state not in ("on", "off", "run")
        or not isinstance(state, str)
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, schedule_state=str(state))


def _backup_schedule_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    """One site's backup schedule: on with a daily or weekly UTC window, or off."""
    from backups import convention
    from sites.names import valid_identifier

    if "version" not in value or value.get("version") != 1:
        raise ValueError(INVALID_INPUTS)
    if set(value) not in (
        {"version", "identifier", "state"},
        {"version", "identifier", "state", "frequency", "at", "scope", "offsite"},
    ):
        raise ValueError(INVALID_INPUTS)
    identifier, state = value["identifier"], value["state"]
    if (
        not isinstance(identifier, str)
        or not valid_identifier(identifier)
        or state not in ("on", "off")
        or not isinstance(state, str)
    ):
        raise ValueError(INVALID_INPUTS)
    if state == "off":
        if set(value) != {"version", "identifier", "state"}:
            raise ValueError(INVALID_INPUTS)
        return PreparationInputs("", identifier, schedule_state="off", backup_schedule=True)
    frequency, at, scope, offsite = (
        value["frequency"],
        value["at"],
        value["scope"],
        value["offsite"],
    )
    if (
        frequency not in convention.FREQUENCIES
        or not isinstance(at, str)
        or convention.TIME.fullmatch(at) is None
        or scope not in ("database", "full")
        or type(offsite) is not bool
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(
        "",
        identifier,
        schedule_state="on",
        backup_schedule=True,
        frequency=str(frequency),
        at=at,
        scope=str(scope),
        offsite=offsite,
    )


def _worker_inputs(value: dict[str, object], _choices: tuple[str, ...]) -> PreparationInputs:
    from automation import workers
    from sites.names import valid_identifier

    if "version" not in value or value.get("version") != 1:
        raise ValueError(INVALID_INPUTS)
    if set(value) not in (
        {"version", "identifier", "action"},
        {"version", "identifier", "action", "queues", "processes", "timeout"},
    ):
        raise ValueError(INVALID_INPUTS)
    identifier, action = value["identifier"], value["action"]
    if (
        not isinstance(identifier, str)
        or not valid_identifier(identifier)
        or action not in ("start", "stop", "restart")
    ):
        raise ValueError(INVALID_INPUTS)
    if action != "start":
        if set(value) != {"version", "identifier", "action"}:
            raise ValueError(INVALID_INPUTS)
        return PreparationInputs("", identifier, worker_action=str(action))
    queues, processes, timeout = value["queues"], value["processes"], value["timeout"]
    if (
        not isinstance(queues, list)
        or not all(isinstance(name, str) for name in queues)
        or type(processes) is not int
        or type(timeout) is not int
    ):
        raise ValueError(INVALID_INPUTS)
    try:
        definition = workers.parse_definition(",".join(queues), processes, timeout)
    except ValueError:
        raise ValueError(INVALID_INPUTS) from None
    return PreparationInputs(
        "",
        identifier,
        worker_action="start",
        worker_queues=definition.queues,
        worker_processes=definition.processes,
        worker_timeout=definition.timeout,
    )


def _site_log_rotation_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from sites.names import valid_identifier

    if set(value) != {"version", "identifier"}:
        raise ValueError(INVALID_INPUTS)
    identifier = value["identifier"]
    if not isinstance(identifier, str) or not valid_identifier(identifier):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier)


def _journal_retention_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from logs.journal_retention import DISK_CAP_CHOICES, MAX_AGE_CHOICES

    if (
        set(value) != {"version", "disk_cap", "max_age"}
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        raise ValueError(INVALID_INPUTS)
    disk_cap, max_age = value["disk_cap"], value["max_age"]
    if (
        not isinstance(disk_cap, str)
        or disk_cap not in DISK_CAP_CHOICES
        or not isinstance(max_age, str)
        or max_age not in MAX_AGE_CHOICES
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(disk_cap=disk_cap, max_age=max_age)


def _maintenance_schedule_inputs(
    value: dict[str, object], choices: tuple[str, ...]
) -> PreparationInputs:
    """A server's own schedule: on at one time in one time zone, or off.

    ``selected`` is a sorted part of the kind's own choices; a kind without choices has none.
    """
    from maintenance.convention import maintenance_calendar

    if value == {"version": 1, "state": "off"}:
        return PreparationInputs(maintenance=True, schedule_state="off")
    selected = value.get("selected", [])
    if (
        set(value) - {"selected"} != {"version", "state", "frequency", "weekday", "at", "timezone"}
        or value["version"] != 1
        or value["state"] != "on"
        or not isinstance(selected, list)
        or ("selected" in value and not selected)
        or selected != sorted(set(choices) & set(map(str, selected)))
    ):
        raise ValueError(INVALID_INPUTS)
    frequency, weekday, at, timezone = (
        str(value[key]) for key in ("frequency", "weekday", "at", "timezone")
    )
    try:
        maintenance_calendar(frequency, weekday, at, timezone)
    except ValueError as error:
        raise ValueError(INVALID_INPUTS) from error
    return PreparationInputs(
        maintenance=True,
        schedule_state="on",
        frequency=frequency,
        weekday=weekday,
        at=at,
        timezone=timezone,
        selected=tuple(selected),
    )


def _server_timed_schedule_inputs(
    value: dict[str, object], choices: tuple[str, ...]
) -> PreparationInputs:
    """A schedule's inputs, or only the choices when the server keeps its own timing."""
    if value.get("state") != "on" or set(value) != {"version", "state", "selected"}:
        return _maintenance_schedule_inputs(value, choices)
    selected = value["selected"]
    if (
        not isinstance(selected, list)
        or not selected
        or selected != sorted(set(choices) & set(map(str, selected)))
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(maintenance=True, schedule_state="on", selected=tuple(selected))


def _offsite_storage_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from backups import convention

    if value.get("version") != 1 or value.get("provider") not in ("s3", "r2"):
        raise ValueError(INVALID_INPUTS)
    provider = str(value["provider"])
    bucket = value.get("bucket")
    if not isinstance(bucket, str) or convention.BUCKET.fullmatch(bucket) is None:
        raise ValueError(INVALID_INPUTS)
    if provider == "s3":
        if set(value) != {"version", "provider", "bucket", "region"}:
            raise ValueError(INVALID_INPUTS)
        region = value.get("region")
        if not isinstance(region, str) or convention.REGION.fullmatch(region) is None:
            raise ValueError(INVALID_INPUTS)
        return PreparationInputs(provider=provider, bucket=bucket, region=region)
    if set(value) != {"version", "provider", "bucket", "account"}:
        raise ValueError(INVALID_INPUTS)
    account = value.get("account")
    if not isinstance(account, str) or convention.ACCOUNT.fullmatch(account) is None:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(provider=provider, bucket=bucket, account=account)


def _connect_offsite_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from backups import convention
    from sites.names import valid_identifier

    if value.get("version") != 1 or value.get("provider") not in ("s3", "r2"):
        raise ValueError(INVALID_INPUTS)
    provider = str(value["provider"])
    bucket, prefix = value.get("bucket"), value.get("prefix")
    sites = value.get("sites")
    if (
        not isinstance(bucket, str)
        or convention.BUCKET.fullmatch(bucket) is None
        or not isinstance(prefix, str)
        or convention.PREFIX.fullmatch(prefix) is None
        or not isinstance(sites, list)
        or not 1 <= len(sites) <= 64
        or not all(isinstance(site, str) and valid_identifier(site) for site in sites)
        or len(set(sites)) != len(sites)
    ):
        raise ValueError(INVALID_INPUTS)
    if provider == "s3":
        if set(value) != {"version", "provider", "bucket", "region", "prefix", "sites"}:
            raise ValueError(INVALID_INPUTS)
        region = value.get("region")
        if not isinstance(region, str) or convention.REGION.fullmatch(region) is None:
            raise ValueError(INVALID_INPUTS)
        return PreparationInputs(
            provider=provider,
            bucket=bucket,
            region=region,
            prefix=prefix,
            sites=tuple(str(site) for site in sites),
        )
    if set(value) != {"version", "provider", "bucket", "account", "prefix", "sites"}:
        raise ValueError(INVALID_INPUTS)
    account = value.get("account")
    if not isinstance(account, str) or convention.ACCOUNT.fullmatch(account) is None:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(
        provider=provider,
        bucket=bucket,
        account=account,
        prefix=prefix,
        sites=tuple(str(site) for site in sites),
    )


def _replace_passphrase_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    if set(value) != {"version"} or value.get("version") != 1:
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs()


def _site_backup_point_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from backups import convention
    from sites.names import valid_identifier

    if set(value) != {"version", "identifier", "point"}:
        raise ValueError(INVALID_INPUTS)
    identifier, point = value["identifier"], value["point"]
    if (
        not isinstance(identifier, str)
        or not valid_identifier(identifier)
        or not isinstance(point, str)
        or convention.POINT.fullmatch(point) is None
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, point=point)


def _backup_retention_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from backups import convention
    from sites.names import valid_identifier

    if set(value) != {"version", "identifier", "days"}:
        raise ValueError(INVALID_INPUTS)
    identifier, days = value["identifier"], value["days"]
    if (
        not isinstance(identifier, str)
        or not valid_identifier(identifier)
        or type(days) is not int
        or days not in convention.RETENTION_DAYS
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, days=days)


def _certificate_email_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    from bootstrap.certificate_email import valid_email

    if set(value) != {"version", "email"}:
        raise ValueError(INVALID_INPUTS)
    email = value["email"]
    if not isinstance(email, str) or not valid_email(email):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs(certificate_email=email)


def _backup_capture_inputs(
    value: dict[str, object], _choices: tuple[str, ...]
) -> PreparationInputs:
    """A full capture, and whether it was prepared from a Deploy's confirm screen (#407)."""
    from sites.names import valid_identifier

    if set(value) not in (
        {"version", "identifier"},
        {"version", "identifier", "from_deploy"},
    ):
        raise ValueError(INVALID_INPUTS)
    identifier = value["identifier"]
    from_deploy = value.get("from_deploy", False)
    if (
        not isinstance(identifier, str)
        or not valid_identifier(identifier)
        or type(from_deploy) is not bool
    ):
        raise ValueError(INVALID_INPUTS)
    return PreparationInputs("", identifier, from_deploy=from_deploy)


_DECODERS: dict[InputShape, Callable[[dict[str, object], tuple[str, ...]], PreparationInputs]] = {
    InputShape.SITE_CREATE: _site_inputs,
    InputShape.WORDPRESS_CREATE: _wordpress_create_inputs,
    InputShape.LARAVEL_CREATE: _laravel_create_inputs,
    InputShape.SITE_RUNTIME: _runtime_inputs,
    InputShape.SITE_READINESS: _site_readiness_inputs,
    InputShape.SITE_DOMAINS: _domains_inputs,
    InputShape.SITE_POOL: _site_pool_inputs,
    InputShape.SITE_CLIENT: _site_client_inputs,
    InputShape.SITE_OBJECT_CACHE: _site_object_cache_inputs,
    InputShape.SITE: _identifier_inputs,
    InputShape.SITE_DATABASE: _identifier_inputs,
    InputShape.SITE_RECOVERY_POINT: _recovery_point_inputs,
    InputShape.SITE_REMOVE: _site_remove_inputs,
    InputShape.DATABASE_ENGINE: _database_engine_inputs,
    InputShape.LARAVEL_DEPLOY: lambda value, _choices: _laravel_deploy_inputs(value),
    InputShape.LARAVEL_ROLLBACK: lambda value, _choices: _laravel_rollback_inputs(value),
    InputShape.WORDPRESS_PASSWORD: _wordpress_password_inputs,
    InputShape.WORDPRESS_CORE: _wordpress_core_inputs,
    InputShape.LARAVEL_ENVIRONMENT: _settings_inputs,
    InputShape.WORDPRESS_SETTINGS: _settings_inputs,
    InputShape.CERTIFICATE_EMAIL: _certificate_email_inputs,
    InputShape.FIREWALL: _firewall_inputs,
    InputShape.AUTOMATION_SCHEDULE: _schedule_inputs,
    InputShape.BACKUP_SCHEDULE: _backup_schedule_inputs,
    InputShape.LARAVEL_QUEUE_WORKERS: _worker_inputs,
    InputShape.SITE_LOG_ROTATION: _site_log_rotation_inputs,
    InputShape.JOURNAL_RETENTION: _journal_retention_inputs,
    InputShape.MAINTENANCE_SCHEDULE: _maintenance_schedule_inputs,
    InputShape.SERVER_TIMED_SCHEDULE: _server_timed_schedule_inputs,
    InputShape.OFFSITE_STORAGE: _offsite_storage_inputs,
    InputShape.SITE_BACKUP_POINT: _site_backup_point_inputs,
    InputShape.BACKUP_RETENTION: _backup_retention_inputs,
    InputShape.BACKUP_CAPTURE: _backup_capture_inputs,
    InputShape.CONNECT_OFFSITE_STORAGE: _connect_offsite_inputs,
    InputShape.REPLACE_RECOVERY_PASSPHRASE: _replace_passphrase_inputs,
    InputShape.REMOVED_BACKUP: _identifier_inputs,
}
