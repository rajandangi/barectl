"""The maintenance helpers as source text for the native programs that need them."""

import importlib.resources
from typing import Final

from automation.bodies.source import without_imports

CONVENTION_SOURCE: Final = (
    importlib.resources.files("maintenance").joinpath("convention.py").read_text()
)
# Appended after the site program and the automation helpers, whose names it uses.
SCHEDULE_SOURCE: Final = (
    CONVENTION_SOURCE
    + "\n"
    + without_imports(
        importlib.resources.files("maintenance.bodies").joinpath("schedule.py").read_text(),
        (
            "automation.bodies.units",
            "maintenance.convention",
            "runtimes.bodies.masters",
            "sites.bodies.common",
        ),
    )
)
OBSERVE_SOURCE: Final = (
    CONVENTION_SOURCE
    + "\n"
    + without_imports(
        importlib.resources.files("maintenance.bodies").joinpath("observe.py").read_text(),
        ("maintenance.convention",),
    )
)
