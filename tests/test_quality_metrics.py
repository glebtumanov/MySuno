"""Тесты эвристик шума и расшифровки вокала (без моделей)."""
import unittest
from unittest import mock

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


class HeardTests(unittest.TestCase):
    """Вместо Whisper — заготовленные фразы: первый проход бросил окно на первом слове."""

    def listen(self, *answers, seconds=58, **kwargs):
        self.windows = []

        def transcribe(mono, windows, device, language):
            self.windows.append(windows)
            return list(answers[len(self.windows) - 1])

        with mock.patch.object(quality, "_transcribe", side_effect=transcribe):
            return quality.heard(np.zeros((seconds * 16000, 2), np.float32), 16000, **kwargs)

    first = [(0.0, 10.0, ["солнце"]), (30.0, 57.0, "пой со мной широкий свет нет печали нам раздольно и конца дороге нет".split() * 2)]

    def test_silent_places_are_heard_again_until_it_is_enough(self):
        found = (10.0, 14.0, "солнце всходит над рекою".split())
        words = self.listen(self.first, [found], enough=lambda heard: len(heard) > 28)
        self.assertEqual(self.windows, [[(0.0, 30.0), (30.0, 58.0)], [(2.0, 22.0), (22.0, 30.0)]])
        self.assertEqual(words[:3], [("солнце", 0.0), ("солнце", 10.0), ("всходит", 11.0)])

    def test_one_pass_when_nothing_is_missing(self):
        self.listen(self.first)
        self.assertEqual(len(self.windows), 1)
        self.listen(self.first, enough=lambda heard: True)
        self.assertEqual(len(self.windows), 1)

    def test_same_place_is_not_heard_twice(self):
        self.listen(self.first, [], [], enough=lambda heard: False)
        self.assertEqual(len(self.windows), 2)


if __name__ == "__main__":
    unittest.main()
