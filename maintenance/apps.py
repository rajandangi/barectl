from typing import override

from django.apps import AppConfig


class MaintenanceConfig(AppConfig):
    name = "maintenance"

    @override
    def ready(self) -> None:
        from operations.engine import register_kind

        from .panel import register_schedule
        from .restart import AUTOMATIC_RESTART, SET_AUTOMATIC_RESTART

        register_kind(SET_AUTOMATIC_RESTART)
        register_schedule(AUTOMATIC_RESTART)
