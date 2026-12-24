"""Тесты словаря пресетов (без GPU и моделей): python -m unittest discover -s tests"""
import unittest

from mysuno import presets


class AutoTitleTests(unittest.TestCase):
    def test_genres_first(self):
        from mysuno.jobs import _auto_title

        self.assertEqual(_auto_title({"genres": ["rock", "jazz"], "prompt": "дождь"}), "Rock, Jazz")
        self.assertEqual(_auto_title({"genres": [], "prompt": "дождь"}), "дождь")
        self.assertEqual(_auto_title({}), "Без названия")


class BuildCaptionTests(unittest.TestCase):
    def test_genres_vocal_description(self):
        caption, neg = presets.build_caption(["rock", "jazz"], ["sad"], "female", "rain in autumn")
        self.assertIn("rock", caption)
        self.assertIn("jazz", caption)
        self.assertIn("sad", caption)
        self.assertIn("female vocals", caption)
        self.assertTrue(caption.endswith("rain in autumn"))
        self.assertEqual(neg, "NO USER INPUT")

    def test_negative_genres_removed_from_positive_and_passed_to_lm(self):
        caption, neg = presets.build_caption(["rock", "metal"], [], "auto", "", ["metal", "punk"])
        self.assertNotIn("heavy metal", caption)
        self.assertIn("rock", caption)
        self.assertEqual(neg, "heavy metal, punk rock")

    def test_unknown_ids_are_ignored(self):
        caption, neg = presets.build_caption(["nope"], ["nope"], "nope", "")
        self.assertEqual(caption, "")
        self.assertEqual(neg, "NO USER INPUT")

    def test_caption_is_limited(self):
        caption, _ = presets.build_caption([g[0] for g in presets.GENRES], [], "auto", "x" * 300)
        self.assertLessEqual(len(caption), presets.CAPTION_LIMIT)

    def test_instrumental_vocal(self):
        self.assertTrue(presets.is_instrumental("none"))
        self.assertFalse(presets.is_instrumental("male"))
        self.assertFalse(presets.is_instrumental("unknown-id"))

    def test_vocal_types_cover_requirements(self):
        ids = {v[0] for v in presets.VOCALS}
        self.assertTrue({"male", "female", "child", "choir"} <= ids)


if __name__ == "__main__":
    unittest.main()
