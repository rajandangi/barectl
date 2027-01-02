from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy
from django.views.generic import RedirectView

from automation.views import prepare_schedule
from automation.worker_views import prepare_workers
from backups.schedule import prepare_schedule as prepare_backup_schedule
from backups.views import (
    cancel_export,
    check_now,
    download_export,
    prepare_back_up_first,
    prepare_backup,
    prepare_copy,
    prepare_delete_removed,
    prepare_disable_retention,
    prepare_enable,
    prepare_export,
    prepare_keep,
    prepare_reopen,
    prepare_restore,
    prepare_retention,
    recovery_kit,
)
from bootstrap.certificate_email_views import prepare_certificate_email
from cache.views import object_cache_prepare, prepare_site_cache, read_site_cache
from dashboard.forms import SignInForm
from dashboard.settings_views import settings_page
from databases.site_views import prepare_site_database
from databases.views import database_prepare
from laravel.settings_views import prepare_environment
from logs.journal_retention_views import prepare_journal_retention
from logs.views import live_log, log_page, prepare_rotation, read_log
from maintenance.views import prepare_schedule as prepare_server_schedule
from operations.views import (
    change_apply,
    change_detail,
    change_prepare_again,
    run_acknowledge,
    run_check,
    run_detail,
    run_status,
    server_change_prepare,
)
from runtimes.defaults_views import prepare_default
from security.views import (
    prepare_auto_updates,
    prepare_firewall,
    prepare_restart,
    prepare_sign_in,
    prepare_updates_check,
    prepare_updates_install,
)
from servers.backup_storage_views import (
    prepare_connect,
    prepare_remove_storage,
    prepare_replace_passphrase,
    prepare_storage,
)
from servers.views import (
    activity,
    activity_rows,
    server_add,
    server_confirm_host,
    server_detail,
    server_discovery,
    server_edit,
    server_list,
    server_remove,
    server_status,
    server_verify,
    site_detail,
)
from sites.deploy_views import prepare_deploy, prepare_rollback, save_deploy_settings
from sites.domains_views import prepare_domains
from sites.node_views import prepare_node
from sites.php_views import prepare_php
from sites.pool_views import prepare_pool
from sites.readiness_views import prepare_readiness
from sites.remove_views import prepare_remove
from sites.views import (
    server_http_site_prepare,
    server_laravel_site_prepare,
    server_wordpress_site_prepare,
    site_create,
    site_create_continue,
    site_create_platform,
    site_list,
)
from wordpress.settings_views import prepare_settings as prepare_wordpress_settings
from wordpress.views import prepare_core, prepare_password

urlpatterns = [
    path(
        "servers/<int:pk>/sites/<str:identifier>/runtime/php/prepare/",
        prepare_php,
        name="site_php_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/runtime/node/prepare/",
        prepare_node,
        name="site_node_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/runtime/php-settings/prepare/",
        prepare_pool,
        name="site_pool_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/readiness/prepare/",
        prepare_readiness,
        name="site_readiness_prepare",
    ),
    path(
        "servers/<int:pk>/settings/defaults/<str:family>/prepare/",
        prepare_default,
        name="runtime_default_prepare",
    ),
    path(
        "servers/<int:pk>/stack/defaults/<str:family>/prepare/",
        RedirectView.as_view(
            pattern_name="runtime_default_prepare", permanent=False, query_string=True
        ),
        name="runtime_default_prepare_legacy",
    ),
    path("sites/", site_list, name="sites"),
    path("sites/create/", site_create, name="site_create"),
    path(
        "servers/<int:pk>/sites/create/",
        site_create,
        name="server_site_create",
    ),
    path(
        "servers/<int:pk>/sites/create/continue/",
        site_create_continue,
        name="site_create_continue",
    ),
    path(
        "servers/<int:pk>/sites/create/<str:platform>/",
        site_create_platform,
        name="site_create_platform",
    ),
    path("", server_list, name="servers"),
    path("activity/", activity, name="activity"),
    path("activity/rows/", activity_rows, name="activity_rows"),
    path("settings/", settings_page, name="settings"),
    path("servers/add/", server_add, name="server_add"),
    path("servers/<int:pk>/", server_detail, name="server_detail"),
    path(
        "servers/<int:pk>/setup/",
        RedirectView.as_view(pattern_name="server_detail", permanent=False),
        name="server_setup",
    ),
    path(
        "servers/<int:pk>/activity/",
        RedirectView.as_view(url=reverse_lazy("activity"), permanent=False),
        name="server_activity",
    ),
    path("servers/<int:pk>/jobs/", server_detail, {"section": "jobs"}, name="server_jobs"),
    path(
        "servers/<int:pk>/security/", server_detail, {"section": "security"}, name="server_security"
    ),
    path(
        "servers/<int:pk>/security/automatic-updates/prepare/",
        prepare_auto_updates,
        name="security_auto_updates_prepare",
    ),
    path(
        "servers/<int:pk>/security/firewall/prepare/",
        prepare_firewall,
        name="security_firewall_prepare",
    ),
    path(
        "servers/<int:pk>/security/sign-in/prepare/",
        prepare_sign_in,
        name="security_sign_in_prepare",
    ),
    path(
        "servers/<int:pk>/security/restart/prepare/",
        prepare_restart,
        name="security_restart_prepare",
    ),
    path(
        "servers/<int:pk>/security/updates/check/prepare/",
        prepare_updates_check,
        name="security_updates_check_prepare",
    ),
    path(
        "servers/<int:pk>/security/updates/install/prepare/",
        prepare_updates_install,
        name="security_updates_install_prepare",
    ),
    path(
        "servers/<int:pk>/advanced/", server_detail, {"section": "advanced"}, name="server_advanced"
    ),
    path("servers/<int:pk>/sites/", server_detail, {"section": "sites"}, name="server_sites"),
    path(
        "servers/<int:pk>/stack/",
        RedirectView.as_view(pattern_name="server_advanced", permanent=False, query_string=True),
        name="server_stack",
    ),
    path(
        "servers/<int:pk>/settings/",
        server_detail,
        {"section": "settings"},
        name="server_settings",
    ),
    path(
        "servers/<int:pk>/settings/database/prepare/",
        database_prepare,
        name="database_prepare",
    ),
    path(
        "servers/<int:pk>/settings/object-cache/prepare/",
        object_cache_prepare,
        name="object_cache_prepare",
    ),
    path(
        "servers/<int:pk>/settings/certificate-email/prepare/",
        prepare_certificate_email,
        name="certificate_email_prepare",
    ),
    path(
        "servers/<int:pk>/settings/schedules/<slug:group>/prepare/",
        prepare_server_schedule,
        name="schedule_prepare",
    ),
    path(
        "servers/<int:pk>/settings/journal-retention/prepare/",
        prepare_journal_retention,
        name="journal_retention_prepare",
    ),
    path(
        "servers/<int:pk>/settings/backup-storage/prepare/",
        prepare_storage,
        name="backup_storage_prepare",
    ),
    path(
        "servers/<int:pk>/settings/backup-storage/remove/prepare/",
        prepare_remove_storage,
        name="backup_storage_remove_prepare",
    ),
    path(
        "servers/<int:pk>/settings/backup-storage/connect/prepare/",
        prepare_connect,
        name="backup_storage_connect_prepare",
    ),
    path(
        "servers/<int:pk>/settings/backup-storage/passphrase/prepare/",
        prepare_replace_passphrase,
        name="backup_storage_replace_prepare",
    ),
    path("servers/<int:pk>/edit/", server_edit, name="server_edit"),
    path("servers/<int:pk>/discovery/", server_discovery, name="server_discovery"),
    path("servers/<int:pk>/status/", server_status, name="server_status"),
    path("servers/<int:pk>/confirm-host/", server_confirm_host, name="server_confirm_host"),
    path("servers/<int:pk>/verify/", server_verify, name="server_verify"),
    path("servers/<int:pk>/remove/", server_remove, name="server_remove"),
    path(
        "servers/<int:pk>/sites/http/prepare/",
        server_http_site_prepare,
        name="server_http_site_prepare",
    ),
    path(
        "servers/<int:pk>/sites/laravel/prepare/",
        server_laravel_site_prepare,
        name="server_laravel_site_prepare",
    ),
    path(
        "servers/<int:pk>/sites/wordpress/prepare/",
        server_wordpress_site_prepare,
        name="server_wordpress_site_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/",
        site_detail,
        {"section": "overview"},
        name="site_detail",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/runtime/",
        RedirectView.as_view(pattern_name="site_settings", permanent=False),
        name="site_runtime",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/logs/",
        site_detail,
        {"section": "logs"},
        name="site_logs",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/logs/read/",
        read_log,
        name="site_log_read",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/logs/page/",
        log_page,
        name="site_log_page",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/logs/live/",
        live_log,
        name="site_log_live",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/logs/rotation/prepare/",
        prepare_rotation,
        name="site_log_rotation_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/deployments/",
        site_detail,
        {"section": "deployments"},
        name="site_deployments",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/deployments/deploy/prepare/",
        prepare_deploy,
        name="site_deploy_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/deployments/rollback/prepare/",
        prepare_rollback,
        name="site_rollback_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/deployments/settings/",
        save_deploy_settings,
        name="site_deploy_settings",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/database/",
        site_detail,
        {"section": "database"},
        name="site_database",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/",
        site_detail,
        {"section": "settings"},
        name="site_settings",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/domains/prepare/",
        prepare_domains,
        name="site_domains_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/object-cache/prepare/",
        prepare_site_cache,
        name="site_object_cache_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/object-cache/read/",
        read_site_cache,
        name="site_object_cache_read",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/remove/prepare/",
        prepare_remove,
        name="site_remove_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/scheduled-tasks/prepare/",
        prepare_schedule,
        name="site_scheduled_tasks_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/settings/queue-workers/prepare/",
        prepare_workers,
        name="site_queue_workers_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/environment/",
        site_detail,
        {"section": "environment"},
        name="site_environment",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/environment/prepare/",
        prepare_environment,
        name="site_environment_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/wordpress/",
        site_detail,
        {"section": "wordpress"},
        name="site_wordpress",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/wordpress/settings/prepare/",
        prepare_wordpress_settings,
        name="site_wordpress_settings_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/wordpress/password/prepare/",
        prepare_password,
        name="site_wordpress_password_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/wordpress/core/prepare/",
        prepare_core,
        name="site_wordpress_core_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/database/prepare/",
        prepare_site_database,
        name="site_database_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/activity/",
        site_detail,
        {"section": "activity"},
        name="site_activity",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/",
        site_detail,
        {"section": "backups"},
        name="site_backups",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/enable/prepare/",
        prepare_enable,
        name="site_backups_enable_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/back-up/prepare/",
        prepare_backup,
        name="site_backups_backup_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/back-up-first/prepare/",
        prepare_back_up_first,
        name="site_backups_before_deploy_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/reopen/prepare/",
        prepare_reopen,
        name="site_backups_reopen_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/restore/prepare/",
        prepare_restore,
        name="site_backups_restore_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/removed/delete/prepare/",
        prepare_delete_removed,
        name="site_backups_removed_delete_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/retention/prepare/",
        prepare_retention,
        name="site_backups_retention_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/retention/disable/prepare/",
        prepare_disable_retention,
        name="site_backups_retention_disable_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/keep/prepare/",
        prepare_keep,
        name="site_backups_keep_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/schedule/prepare/",
        prepare_backup_schedule,
        name="site_backups_schedule_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/check/",
        check_now,
        name="site_backups_check",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/export/prepare/",
        prepare_export,
        name="site_backups_export_prepare",
    ),
    path(
        "servers/<int:pk>/backups/exports/<str:token>/cancel/",
        cancel_export,
        name="site_backups_export_cancel",
    ),
    path(
        "servers/<int:pk>/backups/exports/<str:token>/<str:artifact>/",
        download_export,
        name="site_backups_export_download",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/copy/prepare/",
        prepare_copy,
        name="site_backups_copy_prepare",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/backups/kit/",
        recovery_kit,
        name="site_backups_kit",
    ),
    path(
        "servers/<int:pk>/sites/<str:identifier>/advanced/",
        RedirectView.as_view(pattern_name="site_logs", permanent=False),
        name="site_advanced",
    ),
    path(
        "servers/<int:pk>/changes/",
        RedirectView.as_view(url=reverse_lazy("activity"), permanent=False),
        name="server_changes",
    ),
    path(
        "servers/<int:pk>/changes/prepare/",
        server_change_prepare,
        name="server_change_prepare",
    ),
    path("changes/<int:operation_id>/", change_detail, name="change_detail"),
    path(
        "changes/<int:operation_id>/again/",
        change_prepare_again,
        name="change_prepare_again",
    ),
    path("changes/<int:operation_id>/apply/", change_apply, name="change_apply"),
    path("runs/<int:operation_id>/", run_detail, name="run_detail"),
    path("runs/<int:operation_id>/status/", run_status, name="run_status"),
    path("runs/<int:operation_id>/check/", run_check, name="run_check"),
    path("runs/<int:operation_id>/acknowledge/", run_acknowledge, name="run_acknowledge"),
    path(
        "accounts/login/",
        auth_views.LoginView.as_view(authentication_form=SignInForm),
        name="login",
    ),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
]
