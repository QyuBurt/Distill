from distill import fetchprefs, gamemedia as mm, mediareplace


def test_replace_keeps_old_picture_when_nothing_new(tmp_path, monkeypatch):
    monkeypatch.setattr(mm, "MEDIA_DIR", tmp_path)
    monkeypatch.setattr(mm, "_dir", lambda: tmp_path)
    old = tmp_path / "back_k.jpg"
    old.write_bytes(b"old")
    assert not mediareplace.replacing("k", "SNES", "back", "g", lambda: False)
    assert old.read_bytes() == b"old"
    assert mediareplace.replacing("k", "SNES", "back", "g", lambda: old.write_bytes(b"new") > 0)
    assert old.read_bytes() == b"new"


def test_chosen_picture_is_not_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(mm, "_dir", lambda: tmp_path)
    (tmp_path / "back_k.jpg").write_bytes(b"mine")
    (tmp_path / "back_k.custom").write_text("custom")
    assert not mediareplace.allowed("k", "SNES", "back", "g")


def test_prefs(tmp_path, monkeypatch):
    monkeypatch.setattr(fetchprefs, "FILE", tmp_path / "p.json")
    assert fetchprefs.shots() == 8 and fetchprefs.order() == []
    fetchprefs.set_shots(99)
    fetchprefs.set_order(["igdb", "launchbox"])
    assert fetchprefs.shots() == fetchprefs.MAX_SHOTS
    assert fetchprefs.before_launchbox() == ["igdb"]
