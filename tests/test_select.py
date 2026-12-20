"""Tests for the select option tables."""

import unittest

from custom_components.vanmoof.pymoof_vendor.clients.sx3 import BellTone
from custom_components.vanmoof.select import BELL_TONES, LIGHT_MODES


class OptionTableTests(unittest.TestCase):
    def test_light_modes_match_the_bike(self):
        # Checked on a real S3: writing 2 turns the light off; 0 and 1 light it
        # in the dark (auto and always on).
        self.assertEqual(LIGHT_MODES, {"auto": 0, "on": 1, "off": 2})

    def test_every_bell_tone_has_an_option(self):
        # A tone without an option shows as "unknown" (sonar was missing).
        self.assertEqual(set(BELL_TONES.values()), set(BellTone))
