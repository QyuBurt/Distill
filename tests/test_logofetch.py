from distill import logofetch as lf

PATHS = ["set/Dark - Color/Consoles/Sega Mega Drive-11.png", "set/Dark - Color/Consoles/Sega Mega Drive ---02.png",
         "set/Dark - Color/Consoles/Nintendo Wii U-01.png", "set/Dark - Color/Handhelds/Atari Lynx-01.png",
         "set/Dark - Color/Computers/Camputers Lynx-01.png"]


def test_versions_are_grouped_and_numbered():
    assert lf.variants(PATHS, ("Sega Mega Drive",)) == [PATHS[1], PATHS[0]]


def test_name_without_maker_only_when_unambiguous():
    assert lf.variants(PATHS, ("Wii U",)) == [PATHS[2]]
    assert lf.variants(PATHS, ("Lynx",)) == []


def test_logos_that_fit_are_tried_first():
    assert lf.order([("wide", 9.0), ("first", 4.0), ("second", 3.0), ("unknown", 0.0)]) == ["first", "second", "wide"]


def test_a_number_in_the_name_is_not_a_version():
    paths = ["set/Dark - Color/Casio PV-1000-02.png"]
    assert lf.variants(paths, ("Casio PV-1000",)) == paths
