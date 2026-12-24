"""Swap oddly shaped platform logos for better fitting variants from PRO100BYTE/console-logos.

    python devtools/fetch_platform_logos.py            # preview: lists the swaps, writes logo_swaps.png
    python devtools/fetch_platform_logos.py --apply    # also overwrites the files in distill/assets/platforms

Needs git and Pillow. The first run downloads about 250 MB into the temp folder.
Only logos outside GOOD are touched, and only where a variant of the same platform fits the sidebar clearly better.
"""
import argparse
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from distill.platformlogos import key, _decode_stem  # noqa: E402

REPO = "https://github.com/PRO100BYTE/console-logos.git"
SET = "Normal (1920x1080 max) (Full Set) v2.1"
FOLDERS = {"on-dark": "Dark - Color", "on-light": "Light - Color"}
BOX = (112, 30)          # games_widgets.LOGO_BOX
GOOD = (2.6, 5.5)        # width / height that already looks right
SAVE_MAX = (320, 72)     # the size of the bundled files
SKIP = {"nintendo-3ds"}  # logos to leave alone: here the best shape is the 'New 3DS', a different console


def checkout() -> Path:
    dest = Path(tempfile.gettempdir()) / "distill-console-logos"
    if not (dest / SET).is_dir():
        shutil.rmtree(dest, ignore_errors=True)  # a download that was cut off starts again
        subprocess.run(["git", "clone", "--depth", "1", "--filter=blob:none", "--no-checkout", REPO, str(dest)], check=True)
        subprocess.run(["git", "-C", str(dest), "sparse-checkout", "set", "--no-cone",
                        *[f"/{SET}/{f}/" for f in FOLDERS.values()]], check=True)
        subprocess.run(["git", "-C", str(dest), "checkout"], check=True)
    return dest / SET


def trimmed(path: Path) -> Image.Image | None:
    image = Image.open(path).convert("RGBA")
    box = image.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    return image.crop(box) if box else None


def aspect(image: Image.Image) -> float:
    return image.width / image.height


def area(image: Image.Image) -> float:
    """How much of the sidebar's box the logo fills, 0 to 1."""
    scale = min(BOX[0] / image.width, BOX[1] / image.height)
    return image.width * image.height * scale * scale / (BOX[0] * BOX[1])


def lost(image: Image.Image, theme: str) -> float:
    """The share of the logo that is hard to see on the theme's background, 0 to 1."""
    small = image.copy()
    small.thumbnail((160, 60))
    raw = small.tobytes()
    lumas = [0.299 * raw[i] + 0.587 * raw[i + 1] + 0.114 * raw[i + 2] for i in range(0, len(raw), 4) if raw[i + 3] > 128]
    if not lumas:
        return 1.0
    return sum(v < 85 if theme == "on-dark" else v > 185 for v in lumas) / len(lumas)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    apply = parser.parse_args().apply
    source = checkout()
    swaps = []
    for theme in FOLDERS:
        variants: dict[str, list[Path]] = {}
        # both colour folders: which one reads better differs from logo to logo, so lost() decides
        for path in sorted(p for f in FOLDERS.values() for p in (source / f).rglob("*.png")):
            name = re.sub(r"(\s*-+\s*\d{1,2}(?!\d))+$", "", path.stem)  # 'Sega Mega Drive-11' -> 'Sega Mega Drive'
            variants.setdefault(key(name), []).append(path)
        for mine in sorted((ROOT / "distill" / "assets" / "platforms" / theme).glob("*.png")):
            now = trimmed(mine)
            if mine.stem in SKIP or now is None or GOOD[0] <= aspect(now) <= GOOD[1]:
                continue
            stem = re.sub(r"-\d+$", "", _decode_stem(mine.stem)) if mine.stem.endswith("-01") else _decode_stem(mine.stem)
            limit = min(0.25, lost(now, theme) + 0.05)  # never harder to see than a little worse than today's
            found = [(p, im) for p in variants.get(key(stem), []) if (im := trimmed(p)) is not None and lost(im, theme) <= limit]
            if not found:
                continue
            path, best = min(found, key=lambda f: abs(math.log(aspect(f[1]) / (BOX[0] / BOX[1]))))
            if area(best) < area(now) * 1.2:  # not enough of a gain to change the artwork
                continue
            best.thumbnail(SAVE_MAX, Image.Resampling.LANCZOS)
            swaps.append((theme, mine, now, best, path.name))

    sheet = Image.new("RGB", (460, max(1, len(swaps)) * 44), "#808080")
    draw = ImageDraw.Draw(sheet)
    for row, (theme, mine, now, best, name) in enumerate(swaps):
        y = row * 44
        draw.rectangle((0, y, 459, y + 43), fill="#16181d" if theme == "on-dark" else "#f2f2f4")
        for x, image in ((8, now), (240, best)):
            shown = image.copy()
            shown.thumbnail(BOX, Image.Resampling.LANCZOS)
            sheet.paste(shown, (x + (BOX[0] - shown.width) // 2, y + 7 + (BOX[1] - shown.height) // 2), shown)
        draw.text((128, y + 16), "->", fill="#888888")
        draw.text((360, y + 16), mine.stem[:16], fill="#888888")
        print(f"{theme:8}  {mine.stem:40} {aspect(now):5.1f} -> {aspect(best):4.1f}  {name}")
        if apply:
            best.save(mine, optimize=True)
    sheet.save(ROOT / "logo_swaps.png")
    print(f"{len(swaps)} swaps {'applied' if apply else 'found (run again with --apply to use them)'}")


if __name__ == "__main__":
    main()
