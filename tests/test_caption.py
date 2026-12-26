"""Счётчик описания: пределы моделей, что не поместится, перевод длинных текстов."""
import unittest
from unittest import mock

from mysuno import caption, flash, translate

PLAIN = {"translate": False}


def words(n):
    return ", ".join(["warm piano"] * n)


@unittest.skipUnless(caption.FLASH.tokenizer.exists() and caption.ACE.tokenizer.exists(), "нет токенизаторов моделей")
class MeasureTest(unittest.TestCase):
    def test_short_caption_fits(self):
        r = caption.measure({"prompt": "warm piano", "vocal": "auto"}, PLAIN, is_flash=True)
        self.assertEqual((r["chars"], r["chars_limit"], r["lost"]), (10, 2000, ""))
        self.assertIn(r["tokens"], (2, 3))      # перевод строки шаблона может слиться с последним словом
        self.assertTrue(400 < r["tokens_limit"] < 512)

    def test_tags_are_counted(self):
        bare = caption.measure({"prompt": "warm piano"}, PLAIN, is_flash=True)
        full = caption.measure({"prompt": "warm piano", "genres": ["rock"], "vocal": "male", "voice": ["bass"]}, PLAIN, is_flash=True)
        self.assertGreater(full["tokens"], bare["tokens"] + 5)
        self.assertIn("deep bass voice", full["caption"])

    def test_what_is_lost_matches_what_the_engine_drops(self):
        req = {"prompt": words(60)}
        r = caption.measure(req, PLAIN, is_flash=False)
        kept = caption.compose(req, PLAIN, caption.ACE.chars)[0]
        self.assertGreater(r["chars"], r["chars_limit"])
        self.assertLessEqual(len(kept), 500)
        self.assertEqual(kept + ", " + r["lost"], r["caption"])

    def test_lyrics_take_space_from_flash_only(self):
        req = {"prompt": "warm piano", "lyrics": "а" * 3000}
        self.assertEqual(caption.measure(req, PLAIN, is_flash=True)["chars_limit"], flash.MAX_TEXT - 3000)
        self.assertEqual(caption.measure(req, PLAIN, is_flash=False)["chars_limit"], 500)

    def test_flash_instrumental_mark_is_counted(self):
        req = {"prompt": "warm piano", "vocal": "none"}
        engine_text = caption.for_flash(caption.compose(req, PLAIN, caption.FLASH.chars)[0], True)
        r = caption.measure(req, PLAIN, is_flash=True)
        self.assertEqual((r["caption"], r["lost"]), (engine_text, ""))
        self.assertEqual((caption.for_flash("", True), caption.for_flash("", False)), ("instrumental music", "music"))

    def test_token_overflow(self):
        r = caption.measure({"prompt": " ".join("qzxv" for _ in range(390))}, PLAIN, is_flash=True)
        self.assertLess(r["chars"], r["chars_limit"])
        self.assertGreater(r["tokens"], r["tokens_limit"])
        self.assertTrue(r["lost"])

    def test_missing_tokenizer_leaves_characters(self):
        with mock.patch.object(caption, "_tokenizer", side_effect=OSError):
            r = caption.measure({"prompt": "warm piano"}, PLAIN, is_flash=True)
        self.assertEqual((r["tokens"], r["chars"]), (None, 10))

    def test_empty(self):
        self.assertEqual(caption.measure({}, PLAIN, is_flash=True)["tokens"], 0)


class SplitTest(unittest.TestCase):
    size = staticmethod(lambda part: len(part.split()))

    def test_by_sentences_without_losses(self):
        text = " ".join(f"Предложение номер {i} про тихое пианино." for i in range(60))
        parts = translate._split(text, self.size)
        self.assertGreater(len(parts), 3)
        self.assertTrue(all(self.size(p) <= translate.PART for p in parts))
        self.assertEqual(" ".join(parts), text)

    def test_long_sentence_is_split_by_commas(self):
        text = ", ".join(["тихое пианино"] * 100)
        parts = translate._split(text, self.size)
        self.assertGreater(len(parts), 1)
        self.assertEqual(" ".join(parts), text)


if __name__ == "__main__":
    unittest.main()
