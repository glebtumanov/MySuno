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
        caption = presets.build_caption(["rock", "jazz"], ["sad"], "female", "rain in autumn", limit=2000)
        for part in ("rock", "jazz", "sad", "female vocals"):
            self.assertIn(part, caption)
        self.assertTrue(caption.endswith("rain in autumn"))

    def test_unknown_ids_are_ignored(self):
        self.assertEqual(presets.build_caption(["nope"], ["nope"], "nope", limit=2000), "")

    def test_caption_is_limited(self):
        caption = presets.build_caption([g[0] for g in presets.GENRES], [], "auto", "x" * 300, limit=500)
        self.assertLessEqual(len(caption), 500)

    def test_instrumental_vocal(self):
        self.assertTrue(presets.is_instrumental("none"))
        self.assertFalse(presets.is_instrumental("male"))
        self.assertFalse(presets.is_instrumental("unknown-id"))

    def test_vocal_types_cover_requirements(self):
        ids = {v[0] for v in presets.VOCALS}
        self.assertTrue({"male", "female", "child", "choir"} <= ids)


if __name__ == "__main__":
    unittest.main()
