import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pc"))
from mode_linux import pick  # noqa: E402


def m(w, h, hz):
    return {"w": w, "h": h, "hz": hz}


class Pick(unittest.TestCase):
    def test_a_fast_screen_stays_fast(self):
        modes = [m(2560, 1440, 180), m(1920, 1080, 120), m(1920, 1080, 144), m(1920, 1080, 60), m(1280, 720, 60)]
        self.assertEqual(pick(modes, 1280, 800), m(1920, 1080, 144))

    def test_a_60_hz_screen(self):
        modes = [m(1920, 1080, 60), m(1280, 720, 60), m(1280, 720, 50)]
        self.assertEqual(pick(modes, 1280, 800), m(1280, 720, 60))

    def test_nothing_big_enough(self):
        self.assertIsNone(pick([m(800, 600, 60)], 1280, 800))

    def test_the_recorder_doesnt_disturb_the_stream(self):
        # A limit on GNOME's side makes it repeat pictures in the stream: 95 a second for a game's 60.
        src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pc", "games", "trscreen.py")).read()
        self.assertNotIn("max-framerate", src)


if __name__ == "__main__":
    unittest.main()
