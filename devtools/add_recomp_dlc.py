"""One-off: copy RomShelf's per-game DLC flags into distill/assets/recomp_needs.json (which was built without them).

    python devtools/add_recomp_dlc.py path/to/RomShelf/romshelf/known_recomps.json

A game gets "dlc": "needed" (the project requires DLC) or "dlc": "optional" (it takes DLC but runs without). Safe to run twice.
Data licence: see RomShelf's LICENSE.txt (credit line stays in the file's "about").
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "distill" / "assets" / "recomp_needs.json"


def main(src: str) -> int:
    known = json.loads(Path(src).read_text(encoding="utf-8"))["recomps"]
    flags: dict[tuple[str, str], str] = {}
    for e in known:
        for g in e.get("games", ()):
            d = g.get("dlc") or {}
            word = "needed" if d.get("need") else "optional" if d.get("optional") else ""
            if word and (flags.get((e["project"], g["title"])) != "needed"):  # (a project listing the same title twice: 'needed' wins)
                flags[(e["project"], g["title"])] = word
    data = json.loads(TARGET.read_text(encoding="utf-8"))
    hit = 0
    for entries in data["needs"].values():
        for e in entries:
            for g in e.get("games", ()):
                word = flags.get((e["project"], g.get("title", "")))
                if word and g.get("dlc") != word:
                    g["dlc"] = word
                    hit += 1
    TARGET.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{len(flags)} games with DLC in RomShelf's list, {hit} entries updated here")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]) if len(sys.argv) > 1 else print(__doc__) or 1)
