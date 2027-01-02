import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Final

from django.core.exceptions import ImproperlyConfigured

# docs/contracts.md#application-surface: the environment variables the operator
# documentation promises. The native contract imports this one constant, so a rename
# here is a contract change rather than a second list drifting beside this one.
DOCUMENTED_ENVIRONMENT: Final = (
    "BARECTL_ALLOWED_HOSTS",
    "BARECTL_CONFIDENTIAL_KEY",
    "BARECTL_DEBUG",
    "BARECTL_EXPORT_STAGING",
    "BARECTL_SECRET_KEY",
    "BARECTL_SSH_APPROVED_KEYS",
    "BARECTL_SSH_CONFIG",
    "BARECTL_SSH_KNOWN_HOSTS",
    "BARECTL_TEST_DATABASE",
    "BARECTL_VITE_DEV_SERVER_URL",
)


def _test_tag(argv: list[str]) -> str:
    """The first tag selected by Django's test command, in either spelling."""
    for index, argument in enumerate(argv):
        if argument in ("--tag", "-t") and index + 1 < len(argv):
            return argv[index + 1]
        if argument.startswith("--tag="):
            return argument.partition("=")[2]
    return ""


def selected_test_database(argv: list[str], configured: str | None) -> str | None:
    """A file database for browser tests, so the live server and test share WAL and timeout.

    Django's in-memory shared-cache test database returns ``SQLITE_LOCKED`` to the test
    while the browser's live server writes (docs/quality.md#local-commands).
    """
    if configured:
        return configured
    if _test_tag(argv) == "browser":
        return str(Path(tempfile.gettempdir()) / f"barectl-browser-{os.getpid()}.sqlite3")
    return None


BASE_DIR = Path(__file__).resolve().parent.parent
DEBUG = os.environ.get("BARECTL_DEBUG", "0") == "1"
SECRET_KEY = os.environ.get("BARECTL_SECRET_KEY", "")
if not SECRET_KEY:
    raise ImproperlyConfigured("Set BARECTL_SECRET_KEY, or use --env-file .env for development.")
if not DEBUG and (len(SECRET_KEY) < 50 or SECRET_KEY.startswith("local-development")):
    raise ImproperlyConfigured(
        "Hosting requires a random BARECTL_SECRET_KEY of at least 50 characters."
    )
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("BARECTL_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
    if host.strip()
]
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_tasks_db",
    "dashboard",
    "servers",
    "operations",
    "discovery",
    "bootstrap",
    "runtimes",
    "maintenance",
    "sites",
    "wordpress",
    "laravel",
    "databases",
    "automation",
    "cache",
    "logs",
    "backups",
    "security",
    "jobs",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "dashboard.middleware.HtmxAuthenticationMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"
test_database = selected_test_database(sys.argv, os.environ.get("BARECTL_TEST_DATABASE") or None)
if test_database and (test_database.startswith("file:") or test_database == ":memory:"):
    raise ImproperlyConfigured("Set BARECTL_TEST_DATABASE to a filesystem path, or leave it unset.")
if test_database and Path(test_database).resolve() == (BASE_DIR / "db.sqlite3").resolve():
    raise ImproperlyConfigured("The test database must be separate from the application database.")
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "TEST": {"NAME": test_database},
        # Transactions take the write lock when they begin, so concurrent requests and the
        # worker wait for each other instead of failing with "database is locked"; the
        # write-ahead log keeps a request's reads from waiting on the worker's writes, and
        # the busy timeout outlasts any single worker transaction
        # (docs/architecture.md#state-and-discovery).
        "OPTIONS": {
            "transaction_mode": "IMMEDIATE",
            "timeout": 30,
            "init_command": "PRAGMA journal_mode=WAL;",
        },
    }
}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# docs/frontend-assets.md#development-and-production
VITE_MANIFEST_PATH = BASE_DIR / "static" / "dist" / ".vite" / "manifest.json"
VITE_DEV_SERVER_URL = os.environ.get("BARECTL_VITE_DEV_SERVER_URL", "").strip().rstrip("/")
if VITE_DEV_SERVER_URL and not DEBUG:
    raise ImproperlyConfigured("BARECTL_VITE_DEV_SERVER_URL requires BARECTL_DEBUG=1.")
# docs/ssh-aliases.md#configuration-file
SSH_CONFIG_PATH = os.environ.get("BARECTL_SSH_CONFIG", "").strip() or "~/.ssh/config"
# docs/adr/0032-keep-secrets-in-private-native-files.md#the-confidential-input-channel:
# the worker-generated key the confidential input channel seals with. Private to the
# controller account and never committed (*.key is ignored).
CONFIDENTIAL_KEY_PATH = os.environ.get("BARECTL_CONFIDENTIAL_KEY", "").strip() or str(
    BASE_DIR / "confidential.key"
)
# docs/backups.md#export: one export's private controller staging. The worker writes here
# and the authenticated download reads it; nothing here is a public path or a database blob.
EXPORT_STAGING_PATH = os.environ.get("BARECTL_EXPORT_STAGING", "").strip() or str(
    BASE_DIR / "exports"
)
# docs/ssh-connections.md#running-the-worker
TASKS = {"default": {"BACKEND": "django_tasks_db.DatabaseBackend"}}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    # docs/ssh-connections.md#failures-and-logs
    "handlers": {"discard": {"class": "logging.NullHandler"}},
    "loggers": {
        name: {"handlers": ["discard"], "level": "CRITICAL", "propagate": False}
        for name in ("paramiko", "pyinfra")
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "servers"
LOGOUT_REDIRECT_URL = "login"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 31536000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG

SSH_KNOWN_HOSTS_PATH = os.environ.get(
    "BARECTL_SSH_KNOWN_HOSTS", "~/.local/share/barectl/known_hosts"
)

# docs/saved-server-connections.md#approved-key-files
SSH_APPROVED_KEYS: object = json.loads(os.environ.get("BARECTL_SSH_APPROVED_KEYS", "{}"))
