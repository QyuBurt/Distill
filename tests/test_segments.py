"""Which buttons are the ends of a joined strip (segments.py), and when a hover tooltip is blocked (tooltips.tooltips_blocked)."""
import unittest

from distill import segments as sg
from distill.tooltips import tooltips_blocked


class RolesTests(unittest.TestCase):
    def test_ends_are_the_first_and_last_showing(self):
        self.assertEqual(sg.roles([True, True, True, True]), ["first", "middle", "middle", "last"])

    def test_two_buttons_are_the_pin_and_branch_pair(self):
        self.assertEqual(sg.roles([False, True, True, False, False]), ["", "first", "last", "", ""])

    def test_a_hidden_button_never_makes_an_end_of_a_gap(self):
        # play hidden (not installed), the middle ones hidden, readme showing: the ends are whoever shows
        self.assertEqual(sg.roles([False, True, True, False, False, False, False, True, False]),
                         ["", "first", "middle", "", "", "", "", "last", ""])

    def test_one_button_is_rounded_on_both_ends_and_none_is_nothing(self):
        self.assertEqual(sg.roles([False, True, False]), ["", "only", ""])
        self.assertEqual(sg.roles([False, False]), ["", ""])
        self.assertEqual(sg.roles([]), [])

    def test_a_button_folding_away_hands_its_end_over_at_once_and_keeps_its_shape(self):
        # the last button starts to fold away: it is still on screen, but the one before it is already the right end
        goal = [True, True, True, False]
        showing = [True, True, True, True]
        self.assertEqual(sg.roles(goal, showing), ["first", "middle", "last", "keep"])
        # a button opening is counted as soon as it starts, before it has any width
        self.assertEqual(sg.roles([True, True, True], [True, True, False]), ["first", "middle", "last"])

    def test_the_strip_is_on_screen_until_the_last_button_has_gone(self):
        self.assertTrue(sg.strip_shown([True, False], [False, False]))   # one is opening into an empty strip
        self.assertTrue(sg.strip_shown([False, False], [True, False]))   # the last one is still folding away
        self.assertFalse(sg.strip_shown([False, False], [False, False]))

    def test_a_button_coming_back_moves_the_ends(self):
        before = sg.roles([False, True, True, True])
        after = sg.roles([True, True, True, True])
        self.assertEqual((before[1], after[1]), ("first", "middle"))  # (it was the left end, now Play is)
        self.assertEqual((before[0], after[0]), ("", "first"))


class W:
    """A stand-in for a widget: a parent chain and some attributes."""

    def __init__(self, parent=None, **attrs):
        self._parent = parent
        self.__dict__.update(attrs)

    def parentWidget(self):  # noqa: N802
        return self._parent


class TooltipRuleTests(unittest.TestCase):
    def test_ordinary_widgets_show_their_tooltips(self):
        self.assertFalse(tooltips_blocked(W(W())))

    def test_the_overlay_and_its_chevrons_are_quiet(self):
        overlay = W(suppresses_tooltips=True)
        self.assertTrue(tooltips_blocked(W(overlay)))  # a chevron, or the dim area
        self.assertTrue(tooltips_blocked(overlay))

    def test_the_card_inside_the_overlay_keeps_its_tooltips(self):
        overlay = W(suppresses_tooltips=True)
        card = W(overlay, keeps_tooltips=True)
        button = W(W(card))  # an icon button deep inside the card
        self.assertFalse(tooltips_blocked(button))
        self.assertFalse(tooltips_blocked(card))

    def test_the_card_goes_quiet_for_a_moment_after_stepping(self):
        paused = [True]
        overlay = W(suppresses_tooltips=True)
        card = W(overlay, keeps_tooltips=True, tooltips_paused=lambda: paused[0])
        button = W(card)
        self.assertTrue(tooltips_blocked(button))
        paused[0] = False
        self.assertFalse(tooltips_blocked(button))


if __name__ == "__main__":
    unittest.main()
