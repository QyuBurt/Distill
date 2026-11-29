"""Every number the aquarium plays by, in one place (no Qt). Seconds, pixels. Two currencies: seaweed (cut from the stalks) and
pearls (dropped by fish; they sink, and are lost if they lie on the bottom too long)."""
from __future__ import annotations

from dataclasses import dataclass

SAVE_VERSION = 2
MAX_OFFLINE_S = 24 * 3600  # time away that still counts
MAX_DT = 0.05  # one simulation step is never longer than this, whatever the frame took
FRAME_MS = 16  # ~60 frames a second
RENDER_STYLE = "pixel"  # "pixel" (the default, like the game) or "vector" (smooth outlined shapes, vector_art.py)
FRAME_MS_REDUCED = 100  # Settings > Reduce Motion
AUTOSAVE_S = 30.0
FEED_IDLE_S = 25.0  # Feed Mode switches itself off after this long without a click, so it never keeps Distill from being clicked

# ---- the tank (the whole window) -----------------------------------------------------------------------------------
FLOOR_MARGIN = 4  # the seaweed's roots and the eggs sit this far above the window's bottom edge
TOP_MARGIN = 30
SIDE_MARGIN = 40
SQUID_TILE = 220  # the square of the window he hides under: its side, px
SQUID_PEEK_EVERY = (25.0, 60.0)  # seconds between his peeks out from under it
SQUID_PEEK_FOR = (2.6, 4.0)  # and how long each lasts
SQUID_FIRST_PEEK = (8.0, 16.0)
SQUID_BODY_H = 110  # his height when fully out, px (the sprite)
ARM_NODES, ARM_LINK = 10, 56.0  # the arms that hold his wares: nodes, and the length of a link (reach: 9 x 56 = 504 px)
GRAB_NODES, GRAB_LINK = 7, 46.0  # the arm that holds the square
ITEM_HIT = 34.0  # how close to an item counts as on it
ITEM_MARGIN = 80.0  # items keep this far from the window's edges
ITEM_GAP = 120.0  # and this far from each other
SNOW = 26  # drifting specks of marine snow

# ---- seaweed -----------------------------------------------------------------------------------------------------
SEG_H = 12.0  # one segment's height
MAX_SEGMENTS = 8  # nodes in a stalk (a full-grown one has 8 segments)
MIN_SEGMENTS = 1  # the root: never cut
BASE_GROWTH = 0.04  # segments a second (one every 25 s)
FERT_BONUS = 0.35  # extra growth per level of fertiliser
SPROUT_S = 60.0  # a new stalk this often, up to the plots the tank has
BASE_PLOTS = 6  # roots the tank starts with room for (the Squid sells more)
MAX_STALKS = 18
STALK_HIT = 10.0
SEGMENT_VALUE = 1.0  # seaweed for each segment cut

# ---- the water moving seaweed ----------------------------------------------------------------------------------------
POINTER_PUSH = 900.0  # how hard the cursor shoves seaweed it passes
POINTER_REACH = 70.0
CURRENT = (380.0, 180.0)  # strength of the two slow swells that sway it

# ---- crabs (feeders and trimmers) ---------------------------------------------------------------------------------------
CRAB_PERIOD = 14.0  # a crab goes looking for a stalk this often
CRAB_TRIM_AT = 5  # ...and only for one at least this tall
CRAB_SPEED = 55.0
CRAB_PEARL_S = 45.0  # a crab brings a pearl this often

# ---- fish --------------------------------------------------------------------------------------------------------
START_FISH = 3
MAX_FISH = 6
EGG_TIME = 25.0  # seconds from laid to hatched
EGG_SINK = 40.0
GROW_PELLETS = 4  # pellets from a fry to an adult
HUNGER_RATE = 0.004  # per second: hungry after ~1 min, sulking after ~2
HUNGRY_AT = 0.25  # starts looking for food
SULK_AT = 0.5  # earns less from here
SULK_MULT = 0.4
OFFLINE_HUNGER_CAP = 0.95
PELLET_FEED = 0.30  # hunger a pellet takes away (times the food's power)
BREED_FED = 5  # pellets an adult eats before it may lay an egg
BREED_CHANCE = 0.6
PEARL_MIN = 1.0  # pearls a fish gathers before it drops one
PEARL_SINK = 24.0
PEARL_FLOOR_LIFE = 18.0  # a pearl on the bottom is lost after this long
PEARL_HIT = 11.0

# ---- colours: a child's come from its parents ----------------------------------------------------------------------
GENE_BLEND = 0.25  # a gene is the blend of both parents' (half-way round the colour wheel) this often...
GENE_WILD = 0.06  # ...a brand-new random one this often...
GENE_MUTATE = 0.035  # ...and otherwise one parent's, either way nudged a little
PATTERN_WILD = 0.10  # the markings change to a new kind this often
VARIANT_INHERIT = 0.35  # a rare variant in a parent is passed on this often
SHAPE_WILD = 0.08  # the tail or the dorsal fin changes to a new kind this often
HAT_WILD = 0.04  # a child gets a new hat (or loses it) this often; a hat is otherwise passed down from either parent
HAT_CHANCE = 0.1  # a fish with no parents wears one this often

# ---- food --------------------------------------------------------------------------------------------------------
MAX_PELLETS = 12
PELLET_SINK = 34.0
PELLET_FLOOR_LIFE = 14.0
DROP_COOLDOWN = 0.12


@dataclass(frozen=True)
class Species:
    key: str
    name: str
    length: float  # adult length on screen, px (matches the sprite in pixelart.SHAPES)
    aspect: float  # half-height / half-length
    speed: float  # px/s
    earn: float  # pearls a second as a fed adult
    weight: int  # how often an egg turns out to be this one
    school: bool  # swims with its own kind


SPECIES = {
    "guppy": Species("guppy", "Guppy", 90.0, 0.33, 52.0, 0.050, 55, False),
    "tetra": Species("tetra", "Neon Tetra", 81.0, 0.3, 62.0, 0.040, 45, True),
}


@dataclass(frozen=True)
class Variant:
    key: str
    label: str
    earn_mult: float
    chance: float  # rolled for each new fish, rarest first


VARIANTS = {
    "common": Variant("common", "", 1.0, 0.0),
    "ghost": Variant("ghost", "Ghost", 1.8, 0.08),  # pale and glassy
    "golden": Variant("golden", "Golden", 2.5, 0.04),  # gold all over
}
VARIANT_ROLL_ORDER = ("golden", "ghost")

# ---- the Squid's shop --------------------------------------------------------------------------------------------
FERT_COSTS = (30, 60, 115, 220, 420)  # seaweed
CRAB_COSTS = (60, 160, 400)  # seaweed


@dataclass(frozen=True)
class Upgrade:
    key: str
    name: str
    blurb: str
    unit: str  # what the level is counted in: "Level 2 of 5", "1 of 3 crabs"
    costs: tuple[int, ...]  # one price per level
    currency: str
    done: str  # what the Squid says when it is bought


UPGRADES = {u.key: u for u in (
    Upgrade("pellet_value", "Pellet value", "Each pellet fills a fish up 30% more for each level.", "Level", (40, 80, 140, 230), "seaweed", "Richer pellets."),
    Upgrade("pellet_stock", "Pellet stock", "Room for 3 more pellets in the water at once.", "Level", (25, 50, 90, 150), "seaweed", "A bigger tub of food."),
    Upgrade("pellet_cooldown", "Pellet cooldown", "Drop pellets 20% faster for each level.", "Level", (25, 50, 90, 150), "seaweed", "A quicker flick."),
    Upgrade("fertiliser", "Seaweed growth", "Seaweed grows 35% faster for each level.", "Level", FERT_COSTS, "seaweed", "The seaweed perks up."),
    Upgrade("crab", "Feeder crab", "Eats fallen pellets, snips tall seaweed, hops when poked and brings the odd pearl.", "Crabs", CRAB_COSTS, "seaweed",
            "A crab moves in."),
)}
SHOP_ORDER = ("egg", "pellet_value", "pellet_stock", "pellet_cooldown", "fertiliser", "crab")
PELLET_STOCK_STEP = 3
PELLET_COOLDOWN_STEP = 0.8  # the wait is multiplied by this for each level
PELLET_VALUE_STEP = 0.3


def level_max(key: str) -> int:
    return len(UPGRADES[key].costs) if key in UPGRADES else (MAX_STALKS if key == "plots" else 0)


def egg_cost(fish_count: int) -> int:
    """Pearls."""
    return round(10 * 1.7 ** max(0, fish_count - START_FISH))
