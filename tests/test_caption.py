"""Счётчик описания: пределы моделей, что не поместится, перевод длинных текстов."""
import unittest
from unittest import mock

from mysuno import caption, flash, translate

PLAIN = {"translate": False}


def words(n):
    return ", ".join(["warm piano"] * n)


@unittest.skipUnless(caption.TOKENIZER.exists(), "нет токенизатора модели")
class MeasureTest(unittest.TestCase):
    def measure(self, **req):
        return caption.measure({"lyrics": "слова", **req}, PLAIN)

    def test_short_caption_fits(self):
        r = self.measure(prompt="warm piano", vocal="auto")
        self.assertEqual((r["chars"], r["chars_limit"], r["lost"]), (10, 2000, ""))
        self.assertIn(r["tokens"], (2, 3))      # перевод строки шаблона может слиться с последним словом
        self.assertTrue(400 < r["tokens_limit"] < 512)

    def test_tags_are_counted(self):
        bare = self.measure(prompt="warm piano")
        full = self.measure(prompt="warm piano", genres=["rock"], vocal="male", voice=["bass"])
        self.assertGreater(full["tokens"], bare["tokens"] + 5)
        self.assertIn("deep bass voice", full["caption"])

    def test_what_is_lost_matches_what_the_engine_drops(self):
        req = {"prompt": words(200), "lyrics": "слова"}
        r = caption.measure(req, PLAIN)
        kept = caption.compose(req, PLAIN)[0]
        self.assertGreater(r["chars"], r["chars_limit"])
        self.assertLessEqual(len(kept), caption.MAX_CHARS)
        self.assertEqual(kept + ", " + r["lost"], r["caption"])

    def test_lyrics_take_space_from_the_caption(self):
        self.assertEqual(self.measure(prompt="warm piano", lyrics="а" * 3000)["chars_limit"], flash.MAX_TEXT - 3000)

    def test_token_overflow(self):
        r = self.measure(prompt=" ".join("qzxv" for _ in range(390)))
        self.assertLess(r["chars"], r["chars_limit"])
        self.assertGreater(r["tokens"], r["tokens_limit"])
        self.assertTrue(r["lost"])

    def test_missing_tokenizer_leaves_characters(self):
        with mock.patch.object(caption, "_tokenizer", side_effect=OSError):
            r = self.measure(prompt="warm piano")
        self.assertEqual((r["tokens"], r["chars"]), (None, 10))

    def test_empty(self):
        self.assertEqual(caption.measure({}, PLAIN)["tokens"], 0)


class InstrumentalTest(unittest.TestCase):
    def compose(self, **req):
        return caption.compose(req, PLAIN)[0]

    def test_no_words_means_instrumental(self):
        """Голос без текста противоречил бы инструменталу, поэтому из описания он уходит."""
        for req in ({"vocal": "female"}, {"vocal": "none", "lyrics": "слова"}, {"vocal": "male", "lyrics": "[Guitar Solo]"},
                    {"instrumental": True, "lyrics": "слова"}):
            self.assertTrue(caption.is_instrumental(req), req)
            self.assertEqual(self.compose(prompt="warm piano", **req), "warm piano, instrumental")
        self.assertEqual(self.compose(prompt="warm piano", vocal="female", lyrics="слова"), "female vocals, female singer, warm piano")

    def test_empty_caption_and_existing_mark(self):
        self.assertEqual((self.compose(), self.compose(lyrics="слова")), ("instrumental music", "music"))
        self.assertEqual(self.compose(prompt="instrumental waltz"), "instrumental waltz")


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
