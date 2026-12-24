"""Rebuild distill/assets/recomp_needs.json from a known_recomps.json export (schema 1).

    python devtools/import_known_recomps.py path/to/known_recomps.json [--dry-run]

Replaces the whole list (it is generated data, never hand-edited), so run it on a fresh export and commit the result.
Key per project: lower-case owner/repo, else name:<slug of project, or of its name when the project is blank>.
Output stays compact: empty fields are left out, dest "." becomes "" (the project's top folder), and the export's
dlc {need, optional} becomes "needed" | "optional" (needed wins). Carries over what the export knows about regions, versions,
update need / optional / named / only, a game's own platform (multi-console projects) and needs_extract_xiso.
Safe to run twice (same input, same bytes).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "distill" / "assets" / "recomp_needs.json"
ABOUT = "Game files each PC recomp project asks for. From RomShelf's known_recomps list (keyed by lower-case owner/repo, else name:<project>)."


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def key_for(e: dict) -> str:
    return (e.get("repo") or "").lower() or "name:" + _slug(e.get("project") or e.get("name") or e.get("folder") or "")


def convert_game(g: dict) -> dict:
    out: dict = {"title": g.get("title", "")}
    for src, dst in (("alt_titles", "alt"), ("serials", "serials"), ("title_ids", "ids"), ("regions", "regions"), ("kinds", "kinds"), ("versions", "versions")):
        if g.get(src):
            out[dst] = list(g[src])
    dest = g.get("dest") or ""
    if dest not in ("", "."):
        out["dest"] = dest
        if g.get("dest_new"):
            out["new"] = True
    u = g.get("update") or {}
    upd = {}
    if u.get("mode"):
        upd["mode"] = u["mode"]
    if u.get("need"):
        upd["need"] = list(u["need"])
    if u.get("optional"):
        upd["optional"] = True
    if u.get("named"):
        upd["named"] = list(u["named"])
    if u.get("only"):
        upd["only"] = str(u["only"])
    if upd:
        out["update"] = upd
    d = g.get("dlc")
    word = ("needed" if d.get("need") else "optional" if d.get("optional") else "") if isinstance(d, dict) else str(d or "")
    if word:
        out["dlc"] = word
    if g.get("platform"):
        out["platform"] = g["platform"]
    if g.get("needs_extract_xiso"):
        out["xiso_patched"] = True
    if g.get("notes"):
        out["notes"] = g["notes"]
    return out


def convert(known: dict) -> dict:
    needs: dict[str, list] = {}
    for e in known["recomps"]:
        needs.setdefault(key_for(e), []).append({
            "project": e.get("project") or e.get("name") or "",
            "platform": e.get("platform") or "",
            "verified": bool(e.get("verified")),
            "games": [convert_game(g) for g in e.get("games", ())],
        })
    return {"about": ABOUT, "needs": needs}


def main(argv: list[str]) -> int:
    paths = [a for a in argv if not a.startswith("--")]
    if not paths:
        print(__doc__)
        return 1
    data = convert(json.loads(Path(paths[0]).read_text(encoding="utf-8")))
    n_entries = sum(len(v) for v in data["needs"].values())
    n_games = sum(len(e["games"]) for v in data["needs"].values() for e in v)
    print(f"{n_entries} projects, {n_games} games, {len(data['needs'])} keys")
    if "--dry-run" not in argv:
        TARGET.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        print("wrote", TARGET)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
