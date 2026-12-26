"""Концовка песни: распознавание обрыва и плавное затухание; длительность как пожелание."""
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from mysuno import audio, ending, flash, lyric_guide, presets

SR = 8000


def tone(seconds, level=0.3):
    t = np.arange(int(seconds * SR)) / SR
    return np.repeat((level * np.sin(2 * np.pi * 220 * t)).astype(np.float32)[:, None], 2, axis=1)


class EndingTest(unittest.TestCase):
    def test_abrupt_end_fades_to_silence(self):
        song = tone(60)
        out, info = ending.finish(song, SR, cut=True)
        self.assertTrue(info["abrupt"] and info["cut"])
        self.assertEqual((len(out), info["fade"]), (len(song), ending.MAX_FADE))
        self.assertLess(np.abs(out[-20:]).max(), 1e-3)
        keep = len(song) - int(ending.MAX_FADE * SR) - 1
        np.testing.assert_array_equal(out[:keep], song[:keep])
        self.assertGreater(np.abs(song[-200:]).max(), 0.2)   # исходный массив не изменён

    def test_own_ending_gets_a_shorter_fade(self):
        self.assertEqual(ending.finish(tone(60), SR)[1]["fade"], ending.LOUD_FADE)
        song = tone(60)
        song[-2 * SR:] *= 0.25                      # −12 дБ: уже стихала
        self.assertEqual(ending.finish(song, SR)[1]["fade"], ending.SHORT_FADE)

    def test_decoder_rolloff_does_not_hide_a_cut(self):
        song = tone(60)
        song[-int(0.3 * SR):] *= np.exp(-np.linspace(0, 7, int(0.3 * SR)))[:, None].astype(np.float32)
        info = ending.finish(song, SR)[1]
        self.assertTrue(info["abrupt"])
        json.dumps(info)                            # сведения уходят в метаданные трека

    def test_loud_final_hit_is_an_ending(self):
        song = np.concatenate([tone(30), np.zeros((SR // 2, 2), np.float32)])
        self.assertFalse(ending.finish(song, SR)[1]["abrupt"])

    def test_natural_decay_is_untouched(self):
        song = tone(30)
        song[-3 * SR:] *= np.exp(-np.linspace(0, 5, 3 * SR))[:, None].astype(np.float32)
        out, info = ending.finish(song, SR)
        self.assertFalse(info["abrupt"])
        np.testing.assert_array_equal(out, song)

    def test_long_silence_is_trimmed(self):
        out, info = ending.finish(np.concatenate([tone(20), np.zeros((5 * SR, 2), np.float32)]), SR)
        self.assertAlmostEqual(len(out) / SR, 20 + ending.KEEP_SILENCE, delta=0.1)
        self.assertFalse(info["abrupt"])

    def test_silence_and_emptiness(self):
        for data in (np.zeros((SR, 2), np.float32), np.zeros((0, 2), np.float32)):
            out, info = ending.finish(data, SR)
            self.assertEqual((len(out), info["abrupt"]), (len(data), False))

    def test_file_keeps_its_format(self):
        import soundfile as sf
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.flac"
            sf.write(path, tone(20), SR, subtype="PCM_16")
            length, info = audio.finish_file(path, cut=True)
            self.assertEqual((length, sf.info(str(path)).subtype), (20.0, "PCM_16"))
            self.assertLess(np.abs(sf.read(path)[0][-10:]).max(), 1e-3)
            self.assertGreater(info["fade"], 0)


class DurationTest(unittest.TestCase):
    def test_wish_is_limited_by_the_lyrics(self):
        self.assertEqual(flash.fit_duration(120, 300, True), 300)    # слова не поместились бы
        self.assertEqual(flash.fit_duration(315, 300, True), 315)
        self.assertEqual(flash.fit_duration(280, 200, True), 220)    # пришлось бы тянуть время
        self.assertEqual(flash.fit_duration(60, 160, False), 60)     # инструментал: слов нет
        self.assertEqual(flash.fit_duration(None, 210, True), 210)

    def test_plan_and_limit_are_separate(self):
        options = {"duration": 200.0, "max_duration": None}
        flash.apply_soft_duration(options, 200, flash.ceiling(200))
        self.assertEqual((options["max_duration"], options["duration"]), (200.0, 270.0))
        self.assertEqual(flash.ceiling(590), flash.MAX_SECONDS)

    def test_request_options(self):
        settings = {"max_duration": 300}
        about = flash.request_options({"duration": 90}, settings)
        self.assertEqual(about, {"duration": 90.0, "max_duration": 300, "flexible": True, "abc": False})
        self.assertIsNone(flash.request_options({"duration": 90, "duration_mode": "auto"}, settings)["duration"])
        self.assertFalse(flash.request_options({"duration": 90, "duration_mode": "exact"}, settings)["flexible"])
        full = flash.request_options({"flash_penalty": 1.3, "flash_window": 0, "flash_top_k": None, "timesignature": "3",
                                      "flash_language": "ru", "flash_cfg": 2, "flash_score": True}, settings)
        self.assertEqual(full["sampling"], {"music": {"penalty": 1.3, "window": 0}})
        self.assertEqual((full["timesignature"], full["language"], full["cfg_scale"], full["abc"]), ("3", "ru", 2, True))

    @unittest.skipUnless(flash.installed(), "Flash не установлена")
    def test_upstream_accepts_every_option(self):
        """Имена и границы параметров совпадают с апстримом, а план и потолок он берёт из разных полей."""
        flash._import_path()
        from acemusic.options import SAMPLING_DEFAULTS, validate_options

        self.assertEqual(set(flash.MUSIC_SAMPLING.values()), set(SAMPLING_DEFAULTS["music"]))
        out = validate_options({"caption": "x", **flash.request_options(
            {"duration": 60, "flash_penalty": 2, "flash_window": 100, "flash_top_k": 1000, "flash_top_p": .01,
             "flash_temperature": .05, "flash_cfg": 20, "timesignature": "6", "flash_language": "uk"}, {})})
        self.assertEqual(out["sampling"]["music"], {"temperature": .05, "top_k": 1000, "top_p": .01, "penalty": 2, "window": 100})
        self.assertEqual(out["sampling"]["plan"], SAMPLING_DEFAULTS["plan"])
        source = (flash.config.FLASH_ROOT / "acemusic" / "lm" / "stages.py").read_text("utf-8")
        self.assertIn('code_generation_budget(o.get("duration") or maximum)', source)
        self.assertIn('min(o["duration"], maximum)', source)


class VoiceTest(unittest.TestCase):
    def test_traits_become_one_phrase(self):
        self.assertEqual(presets.voice_tags("male", ["whisper", "bass", "hoarse", "young"]),
                         "hoarse raspy, young youthful voice, very deep bass voice, whispered vocals")

    def test_contradictions_are_dropped(self):
        self.assertEqual(presets.voice_tags("female", ["bass", "soprano"]), "high soprano voice")
        self.assertEqual(presets.voice_tags("auto", ["bass", "soprano"]), "very deep bass voice")
        self.assertEqual(presets.voice_tags("none", ["bass"]), "")
        self.assertEqual(presets.voice_tags("male", ["нет такого"]), "")

    def test_caption_has_the_voice_and_its_own_limit(self):
        caption, _ = presets.build_caption(["rock"], [], "male", "x, " * 400, voice=["hoarse"], limit=2000)
        self.assertIn("male singer, hoarse raspy, x", caption)
        self.assertGreater(len(caption), 1000)
        self.assertLessEqual(len(presets.build_caption(["rock"], [], "male", "x, " * 400)[0]), presets.CAPTION_LIMIT)

    def test_ids_are_unique(self):
        ids = [i[0] for g in presets.VOICES for i in g[3]]
        self.assertEqual(len(ids), len(set(ids)))


class GuideTest(unittest.TestCase):
    def test_tags_survive_normalization(self):
        """«Подготовить текст» и отправка песни не должны портить то, что вставила подсказка."""
        from mysuno import lyrics

        for _, _, items in lyric_guide.GROUPS:
            for insert, *_rest, source in items:
                self.assertIn(source, lyric_guide.SOURCES)
                if insert.startswith("["):
                    self.assertIn(insert, lyrics.normalize(f"{insert}\nстрока песни")[0])


if __name__ == "__main__":
    unittest.main()
