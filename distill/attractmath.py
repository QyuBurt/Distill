"""Attract mode (the screensaver) without any window code: when it may start, what it shows and in what order, how the colour wash moves,
how a key or a pad button is read, and what the battery changes. No Qt here, so every rule can be tested on its own.

The window is ui/attract.py; the game facts it shows are gathered in attract.py."""
from __future__ import annotations

import calendar
import math
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime

# ---- timing and rules (every number the player could notice is here, with the test that holds it) -------------------------
IDLE_MINUTES = 5  # default wait before the show starts by itself
JITTER_PX = 8  # the pointer must move this far from where the show began to count as a wake-up
GRACE_S = 1.0  # movement in the first second is ignored (the click or key that started the show can leave the pointer moving)
SCENE_S = 12.75  # a still scene: half as long again as the first build's 8.5 s, so there is time to read the overview
VIDEO_MAX_S = 20.0  # no scene, video or not, stays longer than this: nothing may sit still for over 20 seconds
STATIC_LIMIT_S = 20.0
MIN_FADE_S = 0.9  # no crossfade is quicker than this (photosensitivity: no flashes)
SCENE_FADE_S = 1.6
STAGGER_S = 0.3  # one element after another
REVEAL_S = 0.9
RECENT_DAYS = 30  # "Recently added"
HIDE_TAG = "hide"  # a game carrying this tag is never shown
FPS_PLUGGED, FPS_BATTERY = 60, 30  # 60 is only the guess when the display's refresh rate can't be read; on battery the show is held to 30
FPS_MAX = 280  # the highest refresh rate it will draw at


# ---- when the show may start --------------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Blocks:
    """Things that keep the show from starting (and stop it if it is running)."""
    game_running: bool = False
    run_active: bool = False  # a conversion, Organise run or other tool run
    download_active: bool = False
    modal_open: bool = False
    splash_up: bool = False
    foreign_fullscreen: bool = False  # another program has the screen (a full-screen game or video, a presentation)
    resonance_playing: bool = False
    allow_resonance: bool = False  # the setting that lets the show start over Resonance

    def blocked(self) -> bool:
        return (self.game_running or self.run_active or self.download_active or self.modal_open or self.splash_up
                or self.foreign_fullscreen or (self.resonance_playing and not self.allow_resonance))


def should_start(idle_seconds: float, minutes: float, blocks: Blocks, enabled: bool = True) -> bool:
    """True when the player has been idle long enough, the setting is on and nothing is going on."""
    if not enabled or minutes <= 0:
        return False
    return idle_seconds >= minutes * 60.0 and not blocks.blocked()


def moved_past_jitter(anchor: tuple[float, float], pos: tuple[float, float], age_s: float, jitter: float = JITTER_PX, grace: float = GRACE_S) -> bool:
    """Has the pointer moved far enough from where the show began to be a real wake-up? A bumped desk is not."""
    if age_s < grace:
        return False
    return math.hypot(pos[0] - anchor[0], pos[1] - anchor[1]) > jitter


# ---- keys and pad buttons ------------------------------------------------------------------------------------------------
OPEN, PLAY, EXIT, NEXT, PREV = "open", "play", "exit", "next", "prev"


MUTE = "mute"


def action_for_key(name: str) -> str:
    """What a key does: Enter opens the shown game's page, P plays it, M mutes or unmutes the trailers, every other key leaves."""
    n = name.casefold()
    if n in ("return", "enter"):
        return OPEN
    if n == "p":
        return PLAY
    if n == "m":
        return MUTE
    return EXIT


XI_UP, XI_DOWN, XI_LEFT, XI_RIGHT, XI_START, XI_BACK = 0x0001, 0x0002, 0x0004, 0x0008, 0x0010, 0x0020
XI_A, XI_B = 0x1000, 0x2000
STICK_DEAD = 20000  # of 32767


def pad_actions(prev: int, cur: int, stick_prev: int = 0, stick: int = 0) -> list[str]:
    """What new pad presses do. A opens the page, Start plays, left / right (D-pad or stick) skip, any other button leaves."""
    out: list[str] = []
    fresh = cur & ~prev
    if fresh & XI_A:
        out.append(OPEN)
    if fresh & XI_START:
        out.append(PLAY)
    if fresh & XI_LEFT:
        out.append(PREV)
    if fresh & XI_RIGHT:
        out.append(NEXT)
    if fresh & ~(XI_A | XI_START | XI_LEFT | XI_RIGHT):
        out.append(EXIT)
    if abs(stick_prev) < STICK_DEAD <= abs(stick):  # the stick has just been pushed over
        out.append(NEXT if stick > 0 else PREV)
    return out


def pad_active(prev: int, cur: int, stick_prev: int = 0, stick: int = 0) -> bool:
    """Any new press or a stick push: enough to count as the player being there (resets the idle clock)."""
    return bool(cur & ~prev) or (abs(stick_prev) < STICK_DEAD <= abs(stick))


# ---- battery -------------------------------------------------------------------------------------------------------------
def frame_ms(on_battery: bool) -> int:
    """The repaint interval when the display's own rate is not known: 60 fps plugged in, 30 on battery."""
    return round(1000 / (FPS_BATTERY if on_battery else FPS_PLUGGED))


def display_hz(hz: object) -> float:
    """The display's refresh rate as a usable number: a missing, zero, negative, not-a-number or implausible one is read as 60."""
    try:
        value = float(hz)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float(FPS_PLUGGED)
    return value if 24.0 <= value <= 1000.0 else float(FPS_PLUGGED)  # (also false for NaN)


def frame_period(hz: object, on_battery: bool) -> float:
    """Seconds between frames: one for every refresh of the display, so motion is paced exactly as the screen shows it (a fixed 60 fps
    on a 144 Hz or 59.94 Hz screen beats against it and judders). On battery it is held to FPS_BATTERY, but never above the display."""
    rate = min(display_hz(hz), float(FPS_MAX))
    if on_battery:
        rate = min(rate, float(FPS_BATTERY))
    return 1.0 / rate


class FramePacer:
    """When to draw the next frame, so frames keep the display's pace over time. A timer that waits a whole number of milliseconds between
    frames cannot (16 ms is 62.5 fps, on a 60 Hz screen a frame in every sixteen is dropped or doubled, a beat you can see). This aims each
    frame at an absolute time one period after the last aim, so the rounding of one frame is made up by the next, and the long-run rate is
    exact. After a stall (more than two periods behind) it starts again from now rather than racing to catch up."""

    def __init__(self, period: float):
        self.period = period
        self._next: float | None = None

    def reset(self) -> None:
        self._next = None

    def delay_ms(self, now: float) -> int:
        """Milliseconds to wait from `now` (a monotonic clock, in seconds) for the next frame."""
        if self._next is None or now - self._next > 2.0 * self.period:
            self._next = now
        self._next += self.period
        return max(1, round((self._next - now) * 1000.0))  # (never 0: behind by a lot, it still lets the event loop breathe between frames)


def video_allowed(setting_on: bool, on_battery: bool) -> bool:
    return setting_on and not on_battery


# ---- dates --------------------------------------------------------------------------------------------------------------
_MONTHS = {**{m.casefold(): i for i, m in enumerate(calendar.month_name) if m}, **{m.casefold(): i for i, m in enumerate(calendar.month_abbr) if m}}
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_MDY = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")
_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b")


def parse_date(text: str) -> date | None:
    """A full release date from the usual shapes ('1996-07-05', 'July 5, 1996', '5 July 1996'). A year on its own is None."""
    t = (text or "").strip()
    try:
        if m := _ISO.search(t):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _MDY.search(t):
            if (mo := _MONTHS.get(m[1].casefold())):
                return date(int(m[3]), mo, int(m[2]))
        if m := _DMY.search(t):
            if (mo := _MONTHS.get(m[2].casefold())):
                return date(int(m[3]), mo, int(m[1]))
    except ValueError:
        return None
    return None


def on_this_day(released: str, today: date) -> int | None:
    """The year, when the game came out on today's month and day in an earlier (or this) year."""
    d = parse_date(released)
    if d is not None and (d.month, d.day) == (today.month, today.day) and d.year <= today.year:
        return d.year
    return None


def is_recent(added: float, now: float, days: int = RECENT_DAYS) -> bool:
    return added > 0 and 0 <= now - added <= days * 86400


# ---- what is shown -------------------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Cand:
    """What the picker needs to know about one game (built by attract.py from the library)."""
    id: str
    system: str
    title: str = ""
    year: str = ""
    released: str = ""
    favorite: bool = False
    rating: int = 0
    added: float = 0.0
    play_seconds: float = 0.0
    tags: str = ""
    has_cover: bool = False
    has_backdrop: bool = False
    has_video: bool = False
    last_shown: float = 0.0  # when the show last showed it (0 = never)
    missing: bool = False  # its file is gone


@dataclass(frozen=True, slots=True)
class Scene:
    kind: str  # 'platform' | 'game' | 'today' | 'recent'
    system: str
    game_id: str = ""
    note: str = ""  # the eyebrow's lead: 'On this day · 1998'


def tag_list(tags: str) -> list[str]:
    return [t.strip().casefold() for t in (tags or "").split("|") if t.strip()]


def eligible(c: Cand, hidden_systems: frozenset[str] | set[str] = frozenset(), scope_system: str = "", favorites_only: bool = False) -> bool:
    """May this game be shown? It needs a cover or a backdrop, must not be hidden (its tag, or its platform), not missing, and in scope."""
    if c.missing or not (c.has_cover or c.has_backdrop):
        return False
    if HIDE_TAG in tag_list(c.tags) or c.system.casefold() in {s.casefold() for s in hidden_systems}:
        return False
    if scope_system and c.system.casefold() != scope_system.casefold():
        return False
    return c.favorite or not favorites_only


def score(c: Cand, now: float, rng: random.Random) -> float:
    """A game's weight in the draw: favourites, good ratings and art count for more, and so does not having been shown for a while."""
    s = 1.0 + (1.5 if c.favorite else 0.0) + (1.0 if c.rating >= 4 else 0.0) + (0.5 if c.has_backdrop else 0.0) + (0.4 if c.has_video else 0.0)
    days = 30.0 if c.last_shown <= 0 else min(30.0, max(0.0, (now - c.last_shown) / 86400.0))
    s += days / 15.0
    return s * (0.75 + rng.random() * 0.5)


def pick_weighted(pool: list[Cand], count: int, now: float, rng: random.Random) -> list[Cand]:
    """`count` games from the pool, without repeats, the heavier ones likelier first."""
    left, out = list(pool), []
    while left and len(out) < count:
        weights = [score(c, now, rng) for c in left]
        out.append(left.pop(rng.choices(range(len(left)), weights=weights)[0]))
    return out


def platform_stats(cands: list[Cand], system: str) -> dict:
    """What a platform's opening scene says: how many games, hours played and the newest year."""
    mine = [c for c in cands if c.system.casefold() == system.casefold()]
    years = [int(c.year) for c in mine if re.fullmatch(r"\d{4}", c.year or "")]
    return {"games": len(mine), "hours": round(sum(c.play_seconds for c in mine) / 3600.0), "newest": max(years) if years else 0}


def build_loop(cands: list[Cand], now: float, today: date, rng: random.Random, *, hidden_systems=frozenset(), scope_system: str = "",
               favorites_only: bool = False, platforms: int = 2, per_platform: int = 4, recent_ids: tuple[str, ...] = (),
               show_today: bool = True, show_recent: bool = True, last_system: str = "") -> list[Scene]:
    """One round of the show: a platform scene then some of its games, for a couple of platforms, with one 'On this day' and one
    'Recently added' game slipped in when there are any. A game shown lately (`recent_ids`) is passed over unless nothing else is left."""
    pool = [c for c in cands if eligible(c, hidden_systems, scope_system, favorites_only)]
    if not pool:
        return []
    fresh = [c for c in pool if c.id not in set(recent_ids)] or pool
    by_system: dict[str, list[Cand]] = {}
    for c in fresh:
        by_system.setdefault(c.system, []).append(c)
    names = list(by_system)
    order: list[str] = []
    # Every platform starts level, however many games it has. Downloaded art and videos raise its chance, up to ten times.
    weights = {n: 1.0 + 9.0 * sum(c.has_backdrop or c.has_video for c in by_system[n]) / len(by_system[n]) for n in names}
    left = list(names)
    while left and len(order) < platforms:
        pool_names = [n for n in left if n != last_system] or left
        n = rng.choices(pool_names, weights=[weights[x] for x in pool_names])[0]
        left.remove(n)
        order.append(n)
    scenes: list[Scene] = []
    used: set[str] = set()
    for n in order:
        scenes.append(Scene("platform", n))
        for c in pick_weighted(by_system[n], per_platform, now, rng):
            scenes.append(Scene("game", n, c.id))
            used.add(c.id)
    extras: list[Scene] = []
    if show_today:
        todays = [(c, y) for c in fresh if c.id not in used and (y := on_this_day(c.released, today)) is not None]
        if todays:
            c, y = max(todays, key=lambda cy: score(cy[0], now, rng))
            extras.append(Scene("today", c.system, c.id, f"On this day · {y}"))
            used.add(c.id)
    if show_recent:
        news = [c for c in fresh if c.id not in used and is_recent(c.added, now)]
        if news:
            c = max(news, key=lambda x: score(x, now, rng))
            extras.append(Scene("recent", c.system, c.id, "Recently added"))
            used.add(c.id)
    if extras and scenes:  # the 'On this day' game second in the round, 'Recently added' towards its end
        for sc in extras:
            at = min(2, len(scenes)) if sc.kind == "today" else max(len(scenes) - 1, 1)
            scenes.insert(at, sc)
    return scenes


def scene_seconds(scene: Scene, has_video: bool, video_on: bool, clip_seconds: float = 0.0) -> float:
    """How long a scene stays. A scene with a playing video stays for the clip, but never past VIDEO_MAX_S."""
    if scene.kind != "platform" and has_video and video_on and clip_seconds > 0:
        return min(max(clip_seconds, SCENE_S), VIDEO_MAX_S)
    return SCENE_S


def keep_indices(i: int, n: int) -> set[int]:
    """Which scenes' full-size art to hold: the one before, this one and the next (so the pictures cost three screens, not the library)."""
    if n <= 0:
        return set()
    return {(i - 1) % n, i % n, (i + 1) % n}


# ---- motion --------------------------------------------------------------------------------------------------------------
def ease_out_cubic(t: float) -> float:
    t = min(max(t, 0.0), 1.0)
    return 1.0 - (1.0 - t) ** 3


def reveal(t: float, index: int, reduce: bool = False) -> float:
    """How far element number `index` has come in `t` seconds after its scene began (0..1, eased). Under Reduce Motion everything is in at once."""
    if reduce:
        return 1.0
    return ease_out_cubic((t - index * STAGGER_S) / REVEAL_S)


BLOB_PERIODS = (23.0, 29.0, 26.0)  # seconds for a blob to go there and back is twice this
BLOB_HOME = ((0.05, 0.05), (0.95, 0.25), (0.45, 1.05))  # centres, as fractions of the screen
BLOB_REACH = ((0.28, 0.22), (-0.30, 0.18), (0.30, -0.26))


def blob_state(t: float, i: int, reduce: bool = False) -> tuple[float, float, float]:
    """Where blob `i` of the wash is at time `t`: (x, y, scale), x and y as fractions of the screen. Still under Reduce Motion."""
    hx, hy = BLOB_HOME[i]
    if reduce:
        return hx, hy, 1.0
    w = 0.5 - 0.5 * math.cos(math.pi * t / BLOB_PERIODS[i] + i * 2.1)  # 0..1, slowly back and forth
    rx, ry = BLOB_REACH[i]
    return hx + rx * w, hy + ry * w, 1.0 + (0.22 if i != 1 else -0.15) * w


def hue_shift(t: float, reduce: bool = False) -> float:
    """The wash's slow breathing, in degrees of hue (up to 18 each way over 36 s)."""
    return 0.0 if reduce else 18.0 * math.sin(2 * math.pi * t / 36.0)


DRIFT_PERIOD_S, DRIFT_AMP_PX = 90.0, 16.0  # a slow wander: the clock's fastest speed is about half a pixel a second
DRIFT_STEP_PERIOD_S, DRIFT_GLIDE_S = 60.0, 6.0  # Reduce Motion: one move a minute, and the move itself takes six seconds


def smootherstep(x: float) -> float:
    """0 -> 1 with no sudden start or stop (the first and second derivatives are zero at both ends)."""
    x = min(max(x, 0.0), 1.0)
    return x * x * x * (x * (x * 6.0 - 15.0) + 10.0)


def drift_offset(t: float, reduce: bool = False, period: float = DRIFT_PERIOD_S, amp: float = DRIFT_AMP_PX) -> tuple[float, float]:
    """How far the clock, hints and progress line have wandered, so that none of them sits on the same pixels for long. The result is in
    fractions of a pixel (whole-pixel steps showed as a small jump every second or so, and the window draws it at that exact position).
    Under Reduce Motion it moves once a minute, easing in and out over a few seconds, instead of wandering all the time."""
    if reduce:
        corners = ((0.0, 0.0), (amp, 0.0), (amp, amp), (0.0, amp))
        k = int(t // DRIFT_STEP_PERIOD_S)
        frac = (t - k * DRIFT_STEP_PERIOD_S) / DRIFT_GLIDE_S
        a, b = corners[(k - 1) % 4 if k > 0 else 0], corners[k % 4]
        g = smootherstep(frac)
        return a[0] + (b[0] - a[0]) * g, a[1] + (b[1] - a[1]) * g
    return amp * 0.5 * (1 - math.cos(2 * math.pi * t / period)), amp * 0.5 * (1 - math.cos(2 * math.pi * t / (period * 1.3)))


def clock_text(now: datetime, hour24: bool) -> str:
    if hour24:
        return f"{now.hour:02d}:{now.minute:02d}"
    h = now.hour % 12 or 12
    return f"{h}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'}"


# ---- colour --------------------------------------------------------------------------------------------------------------
def hsv_rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    """Hue 0..360, saturation and value 0..1, as 0..255 red, green, blue."""
    h = h % 360.0
    c = v * s
    x = c * (1 - abs((h / 60.0) % 2 - 1))
    m = v - c
    r, g, b = ((c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x))[int(h // 60) % 6]
    return round((r + m) * 255), round((g + m) * 255), round((b + m) * 255)


WASH_DIM = 0.42  # the wash's value is held to this share so white type always reads


def wash_colours(stops, shift: float = 0.0, dim: float = WASH_DIM) -> list[tuple[int, int, int]]:
    """The base gradient's colours from a poster style's stops ((position, hue, saturation, value) each), dimmed and hue-shifted."""
    return [hsv_rgb(h + shift, s, v * dim) for _p, h, s, v in stops]


def blob_colours(stops, shift: float = 0.0) -> list[tuple[int, int, int]]:
    """The three drifting blobs' centre colours: a little brighter than the base so they read as light moving."""
    return [hsv_rgb(h + shift, s, min(1.0, v + 0.2) * 0.9 * 0.55) for _p, h, s, v in stops]


@dataclass(slots=True)
class Show:
    """The running order and where the show is in it (the window drives this)."""
    scenes: list[Scene] = field(default_factory=list)
    index: int = 0

    def current(self) -> Scene | None:
        return self.scenes[self.index % len(self.scenes)] if self.scenes else None

    def step(self, by: int) -> None:
        if self.scenes:
            self.index = (self.index + by) % len(self.scenes)


# ---- layout (rectangles as (x, y, w, h) in pixels, so the window and the picture loader agree on every size) -----------------
Rect = tuple[float, float, float, float]


def _stack(rows: list[tuple[str, float]], gap: float, centre: float) -> dict[str, tuple[float, float]]:
    """Rows of (name, height) set one under another with `gap` between, the block centred on `centre`: name -> (y, height)."""
    total = sum(h for _n, h in rows) + gap * (len(rows) - 1)
    y = centre - total / 2
    out = {}
    for name, h in rows:
        out[name] = (y, h)
        y += h + gap
    return out


def player_figures(s: float, players: int) -> tuple:
    """The "Max players" figures at body size `s`: (figures, label_x). Each figure is (head, shoulders), two (x, y, w, h) boxes measured
    from the left edge and the middle of the line. Shoulders is the whole ellipse; only its top half is drawn. Up to four players, a
    figure each; beyond that one figure, and label_x is where "× N" starts."""
    head, wide, tall, neck, gap = .56 * s, 1.0 * s, .62 * s, .08 * s, .30 * s
    top = -(head + neck + tall) / 2
    figures = [((x + (wide - head) / 2, top, head, head), (x, top + head + neck, wide, 2 * tall))
               for x in (n * (wide + gap) for n in range(players if players <= 4 else 1))]
    return figures, (wide + .45 * s if players > 4 else None)


MEDIA_DEGREES_PER_SECOND = 14.0  # the disc's turn, as on the game's page


MEDIA_OUT_AT_S, MEDIA_OUT_S = 1.8, 0.9  # the case is fully in at 1.8 s; then its disc or cartridge slides out


def media_slide(rect: tuple, cover: tuple, kind: str, out: float) -> tuple:
    """`rect` (from media_rect) when `out` (0..1) of the way from hidden behind the case to its place: a cartridge rises out of
    the top, a disc or UMD moves out of the right-hand side."""
    x, y, w, h = rect
    cx, cy, cw, _ch = cover
    out = min(max(out, 0.0), 1.0)
    if kind == "cart":
        return x, cy + (y - cy) * out, w, h
    hidden = cx + max(0.0, cw - w)
    return hidden + (x - hidden) * out, y, w, h


def media_rect(cover: tuple, kind: str, shape: str, scale: float, aspect: float, corner: float) -> tuple:
    """Where a game's disc or cartridge goes behind its cover (x, y, w, h). A disc or UMD is centred on the cover's right edge; a cartridge
    pokes half way up out of the top. `scale` is mediashape's, `aspect` the picture's height over its width."""
    x, y, cw, ch = cover
    if kind == "cart":
        w = cw * scale
        return x + (cw - w) / 2, y - w * aspect / 2, w, w * aspect
    w = min(ch * scale, ch - 2 * corner)
    h = w * aspect if shape == "umd" else w
    return x + cw - w / 2, y + (ch - h) / 2, w, h


def layout(w: float, h: float, kind: str = "game", has_cover: bool = True, n_shots: int = 0) -> dict:
    """Big Box "Colorful" arrangement. Games: words and a stats card on the left, media panel on the right, cover over the seam.
    Platforms: hardware on the left, words on the right. Sizes follow the screen's height."""
    out = {"eyebrow_px": max(11.0, .02 * h), "body_px": max(13.0, .021 * h), "chip_px": max(11.0, .017 * h),
           "title_px": max(28.0, .058 * h), "stat_px": max(20.0, .038 * h), "shots": [], "stats": [], "cover": None, "logo": None, "panel": None}
    if kind == "platform":
        x, width = .05 * w, .36 * w
        out.update(cover=(.46 * w, .1 * h, .5 * w, .8 * h), logo=None)
        ys = {"eyebrow": (.24, .035), "title": (.28, .15), "text": (.23, .44)}
        out["stats"] = [(x + (i % 2) * width / 2, (.70 + .10 * (i // 2)) * h, width / 2, .09 * h) for i in range(4)]
    else:
        x, width = .05 * w, .25 * w
        out["panel"] = (.37 * w, .023 * h, .617 * w, .90 * h)
        if has_cover:
            cw = min(.197 * w, .36 * h)
            out["cover"] = (.3475 * w - cw * .13, .26 * h, cw, .48 * h)
        ys = {"eyebrow": (.095, .025), "title": (.12, .15), "text": (.29, .40)}
        out["card"] = (x, .71 * h, width, .19 * h)
    lw = min(width, .32 * h)
    out.update(x=x, width=width, logo=(x + (width - lw) / 2, .12 * h, lw, .08 * h))  # centred over the words, the same on both kinds
    for name, (top, tall) in ys.items():
        out[name] = (x, top * h, width, tall * h)
    if kind != "platform":  # the platform's logo sits in the panel's top right corner, level with the clock
        out["logo"] = (.987 * w - .095 * w - .012 * w, .039 * h, .095 * w, .032 * h)
    if kind == "platform":  # logo, description, three facts, the specs; hardware and four figures to the right
        x, width = .05 * w, .42 * w
        right, rw = .525 * w, .425 * w
        out.update(x=x, width=width, logo=(x + (width - .32 * h) / 2 if width > .32 * h else x, .095 * h, min(width, .32 * h), .065 * h),
                   eyebrow=(x, .165 * h, width, .012 * h), title=(x, .165 * h, width, .012 * h), text=(x, .185 * h, width, .40 * h),
                   facts=[(x + i * width / 3, .605 * h, width / 3, .08 * h) for i in range(3)], specs=(x, .69 * h, width, .175 * h),
                   cover=(right, .13 * h, rw, .53 * h),
                   stats=[(right + (i % 2) * rw / 2, (.70 + .10 * (i // 2)) * h, rw / 2, .085 * h) for i in range(4)])
    return out
