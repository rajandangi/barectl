"""The application's settings for a scenario process (docs/quality.md#lanes-and-scenarios).

A scenario needs the application's tables and not its history, so Django creates them from the
models. Each scenario process otherwise runs every migration again.
"""

from config.settings import *  # noqa: F403
from config.settings import DATABASES

DATABASES["default"]["TEST"] = {"MIGRATE": False}
