from typing import override

from django.apps import AppConfig


class SecurityConfig(AppConfig):
    name = "security"

    @override
    def ready(self) -> None:
        from maintenance.panel import register_schedule
        from operations.engine import register_kind

        from .automatic_presentation import UBUNTU_UPDATES
        from .change import SET_AUTOMATIC_SECURITY_UPDATES
        from .firewall import MANAGE_FIREWALL
        from .restart import RESTART_SERVER
        from .sign_in import REQUIRE_KEY_SIGN_IN
        from .updates import CHECK_FOR_UPDATES, INSTALL_UPDATES

        register_kind(SET_AUTOMATIC_SECURITY_UPDATES)
        register_kind(MANAGE_FIREWALL)
        register_kind(REQUIRE_KEY_SIGN_IN)
        register_kind(CHECK_FOR_UPDATES)
        register_kind(INSTALL_UPDATES)
        register_kind(RESTART_SERVER)
        register_schedule(UBUNTU_UPDATES)
