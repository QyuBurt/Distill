"""Easter eggs. One sub-package per egg; the window only knows how to unlock an egg and how to shut it down.
The files an egg keeps are named here (not inside the egg) so tests/__init__.py moves them into the test sandbox."""
from __future__ import annotations

from ..layout import CONFIG_DIR

AQUARIUM_FILE = CONFIG_DIR / "distill_aquarium.json"  # the aquarium's save: unlocked, shown, kelp, seaweed, fish, upgrades, last-saved time
