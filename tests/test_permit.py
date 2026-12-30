import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pc"))
from permit_linux import GONE, join, plan, split  # noqa: E402

A, B = "ACR:Big:1", "SPT:Small:2"
rec = lambda screen: (screen, "perms", "data of " + screen)  # noqa: E731


def saved(key, screen, gone=0):
    return {"key": key, "screen": screen, "perms": "perms", "data": "data of " + screen, "gone": gone}


class File(unittest.TestCase):
    def test_what_follows_the_key_stays(self):
        for text, parts in (("k", ("k", "")), ("k\nclipboard=1\n", ("k", "clipboard=1")), ("", ("", ""))):
            self.assertEqual((split(text), join(*parts)), (parts, text))


class Plan(unittest.TestCase):
    def test_nothing_allowed_nothing_made_up(self):
        self.assertEqual(plan([], "", {}, {A}, 1), ([], [], ""))
        self.assertEqual(plan([], "k", {"k": rec("")}, {A}, 1), ([], [], "k"))
        self.assertEqual(plan([], "k", {"k": None}, {A}, 1), ([], [], "k"))

    def test_an_answer_is_kept(self):
        self.assertEqual(plan([], "k", {"k": rec(A)}, {A}, 1), ([saved("k", A)], [], "k"))

    def test_the_screen_was_off_and_gnome_lost_it(self):
        for key in ("k", ""):  # before and after TailRemote throws its key away
            keep, back, use = plan([saved("k", A)], key, {"k": rec("")}, {B}, 1)
            self.assertEqual((keep, back, use), ([saved("k", A)], [saved("k", A)], "k"))

    def test_a_request_that_failed_lost_both(self):
        self.assertEqual(plan([saved("k", A)], "", {"k": None}, {A}, 1)[1:], ([saved("k", A)], "k"))

    def test_taken_away_by_the_owner(self):
        keep, back, _ = plan([saved("k", A)], "k", {"k": None}, {A}, 1000)
        self.assertEqual((keep, back), ([saved("k", A, 1000)], []))
        self.assertEqual(plan(keep, "k", {"k": None}, {A}, 1000 + GONE)[:2], ([], []))

    def test_a_second_answer_for_when_the_usual_screen_is_off(self):
        both, _, use = plan([saved("k", A)], "n", {"k": rec(A), "n": rec(B)}, {B}, 1)
        self.assertEqual((both, use), ([saved("k", A), saved("n", B)], "n"))
        recs = {"k": rec(A), "n": rec(B)}
        self.assertEqual(plan(both, "n", recs, {A, B}, 1)[2], "k")  # the usual one is back
        self.assertEqual(plan(both, "k", recs, {B}, 1)[2], "n")

    def test_another_choice_while_the_usual_screen_is_on(self):
        keep, _, use = plan([saved("k", A)], "n", {"k": rec(A), "n": rec(B)}, {A, B}, 1)
        self.assertEqual((keep, use), ([saved("n", B), saved("k", A)], "n"))

    def test_a_new_answer_for_the_same_screen(self):
        self.assertEqual(plan([saved("k", A)], "n", {"k": rec(A), "n": rec(A)}, {A}, 1)[0], [saved("n", A)])


if __name__ == "__main__":
    unittest.main()
