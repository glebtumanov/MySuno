"""Тесты эвристик шума (без моделей)."""
import unittest

import numpy as np

from mysuno import quality


class NoiseHeuristicsTests(unittest.TestCase):
    sr = 48000

    def test_white_noise_is_flagged_and_tone_is_not(self):
        rng = np.random.default_rng(0)
        noise = rng.normal(0, 0.1, self.sr * 40).astype("float32")
        t = np.arange(self.sr * 40) / self.sr
        tone = (0.3 * np.sin(2 * np.pi * 440 * t) + 0.1 * np.sin(2 * np.pi * 660 * t)).astype("float32")
        n, m = quality.spectral_stats(noise, self.sr), quality.spectral_stats(tone, self.sr)
        self.assertGreater(n["noise_ratio"], 0.9)
        self.assertEqual(m["noise_ratio"], 0.0)
        self.assertGreater(n["flat_median"], 10 * m["flat_median"])

    def test_stationary_drone_has_high_static_share(self):
        t = np.arange(self.sr * 60) / self.sr
        drone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")
        self.assertGreater(quality.spectral_stats(drone, self.sr)["static"], 0.8)


if __name__ == "__main__":
    unittest.main()
