"""Допет ли текст песни: сопоставление с расшифровкой вокала."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from mysuno import engine, quality, sung

LYRICS = """[Intro]
(гитара плачет)

[Verse 1]
Ветер кружит над заливом
Тихо гаснут маяки
Чайки спят неторопливо
На песке возле реки

[Verse 2]
Лодка дремлет у причала
В темноте едва видна
За кормою зазвенела
Серебристая волна

[Outro]
Все закончится рассветом
Солнце выйдет из воды
И останутся за летом
Наши легкие следы
"""


def sing(text, start=10.0, step=0.7):
    return [(w, round(start + n * step, 2)) for n, w in enumerate(sung.words(text))]


FULL = " ".join(" ".join(line) for line in sung.lines(LYRICS))


class SungTest(unittest.TestCase):
    def test_tags_and_backing_are_not_lyrics(self):
        self.assertEqual(len(sung.lines(LYRICS)), 12)
        self.assertEqual(sung.lines("[Chorus]\n(а-а)"), [])

    def test_complete_song(self):
        s = sung.follow(LYRICS, sing(FULL.replace("причала", "причалы").replace("рассветом", "рассвете")))
        self.assertEqual((s.complete, s.share, s.repeat), (True, 1.0, None))
        self.assertAlmostEqual(s.end, sing(FULL)[-1][1])

    def test_unfinished_song_becomes_longer(self):
        s = sung.follow(LYRICS, sing(FULL.split(" все ")[0]))
        self.assertFalse(s.complete)
        self.assertAlmostEqual(s.share, 0.68, delta=0.05)
        self.assertEqual(sung.longer(200, 0.8), 262)
        self.assertEqual(sung.longer(200, 0.2), 280)          # не больше LONGEST

    def test_second_round_is_found(self):
        first = sing(FULL)
        s = sung.follow(LYRICS, first + sing("ветер кружит над заливом тихо гаснут", first[-1][1] + 20))
        self.assertTrue(s.complete)
        self.assertAlmostEqual(s.repeat, first[-1][1] + 20)
        self.assertAlmostEqual(sung.ending_at(s), s.repeat - 0.4)

    def test_repeated_refrain_is_an_ending(self):
        first = sing(FULL)
        s = sung.follow(LYRICS, first + sing("наши легкие следы наши легкие следы", first[-1][1] + 8))
        self.assertTrue(s.complete)
        self.assertIsNone(sung.ending_at(s))

    def test_second_round_without_a_pause_is_kept(self):
        first = sing(FULL)
        s = sung.follow(LYRICS, first + sing("ветер кружит над заливом", first[-1][1] + 1))
        self.assertIsNone(sung.ending_at(s))

    def test_unreliable_transcript_is_ignored(self):
        self.assertIsNone(sung.follow(LYRICS, []))
        self.assertIsNone(sung.follow("[Instrumental]", sing(FULL)))
        self.assertIsNone(sung.follow(LYRICS, sing("ла ла ла тра та та наши легкие следы")))


class FinishWordsTest(unittest.TestCase):
    """Engine._finish_words: что делается с оборвавшейся песней."""

    def run_it(self, heard, again=None, seconds=60, loud=True):
        noise = lambda sec: np.random.default_rng(0).normal(0, 0.1, (int(sec * 48000), 2)).astype(np.float32)  # noqa: E731
        audio = noise(seconds)
        if not loud:
            audio[-5 * 48000:] *= np.linspace(1, 0, 5 * 48000)[:, None].astype(np.float32) ** 4
        generate = mock.Mock(return_value={"audio": noise(again)} if again else None)
        me = SimpleNamespace(flash=SimpleNamespace(generate=generate), _cancel=None, check_cancel=lambda: None)
        with mock.patch.object(quality, "whisper_ready", return_value=True), \
                mock.patch.object(engine, "_whisper_device", return_value="cpu"), \
                mock.patch.object(quality, "heard", side_effect=heard) as listened:
            _, out, info = engine.Engine._finish_words(me, {"audio": audio}, {"lyrics": LYRICS, "max_duration": 600}, Path("."),
                                                    lambda *_: None, trim=True)
        return round(len(out) / 48000, 1), info, generate, listened

    def test_quiet_ending_is_not_checked(self):
        length, info, generate, listened = self.run_it([], loud=False)
        self.assertEqual((length, info, generate.called, listened.called), (60.0, {}, False, False))

    def test_unfinished_song_is_made_again(self):
        length, info, generate, _ = self.run_it([sing(FULL.split(" все ")[0]), sing(FULL)], again=80)
        self.assertEqual((length, info["extended"], info["sung"]), (80.0, 60, 1.0))
        self.assertEqual(generate.call_args.args[0]["target"], 84)

    def test_worse_second_try_is_dropped(self):
        half = sing(FULL.split(" все ")[0])
        length, info, *_ = self.run_it([half, half[:20]], again=80)
        self.assertEqual((length, "extended" in info), (60.0, False))

    def test_second_round_is_made_again_shorter(self):
        first = sing(FULL)
        end = first[-1][1]
        again = sing("ветер кружит над заливом", end + 12)
        length, info, generate, _ = self.run_it([first + again, first], again=end + 13, seconds=end + 20)
        self.assertEqual(generate.call_args.args[0]["target"], round(end + 12))
        self.assertEqual((length, info["shortened"], "trimmed" in info), (round(end + 13, 1), round(end + 20), False))

    def test_ending_on_the_last_word_gets_room(self):
        end = sing(FULL)[-1][1]
        length, info, generate, _ = self.run_it([sing(FULL), sing(FULL)], again=end + 10, seconds=end + 2)
        self.assertEqual(generate.call_args.args[0]["target"], round(end + 10))
        self.assertEqual((length, info["extended"]), (round(end + 10, 1), round(end + 2)))

    def test_ending_far_from_the_words_only_fades(self):
        end = sing(FULL)[-1][1]
        _, info, generate, _ = self.run_it([sing(FULL)], seconds=end + 15)
        self.assertFalse(generate.called or "trimmed" in info)

    def test_second_round_is_cut_off_if_it_stays(self):
        first = sing(FULL)
        end = first[-1][1]
        length, info, *_ = self.run_it([first + sing("ветер кружит над заливом", end + 12)] * 2, again=end + 20, seconds=end + 20)
        self.assertAlmostEqual(length, end + 11.6, delta=0.1)
        self.assertAlmostEqual(info["trimmed"], 8.4, delta=0.1)

    def test_failed_check_keeps_the_song(self):
        length, info, *_ = self.run_it(RuntimeError("нет памяти"))
        self.assertEqual((length, info), (60.0, {}))


if __name__ == "__main__":
    unittest.main()
