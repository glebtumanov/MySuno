"""Тесты загрузки параметров песни из JSON (без GPU и моделей)."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mysuno import config, presets, song_file

HTML = (config.WEB_DIR / "index.html").read_text(encoding="utf-8")


def read(data, max_duration=300, folders=()):
    return song_file.read(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), max_duration, folders)


def options(field):
    """Значения <select id=field> без «Авто»."""
    body = re.search(rf'<select id="{field}">(.*?)</select>', HTML, re.S)[1]
    return [v for v in re.findall(r'<option(?: value="([^"]*)")?>', body) if v]


class ParseTests(unittest.TestCase):
    def test_all_parameters(self):
        song = {"title": "Дождь", "genres": ["rock", "jazz"], "prompt": "warm piano", "moods": ["sad"], "vocal": "female",
                "voice": ["soprano", "warm"], "lyrics": "[Verse 1]\nДождь стучит по крыше снова", "duration": 180,
                "duration_mode": "about", "fade_end": False, "bpm": 92, "keyscale": "A minor", "timesignature": "3",
                "steps": 20, "seed": 7, "count": 2, "format": "flac", "folder": "Рок/Баллады",
                "flash_penalty": 1.25, "flash_window": 25, "flash_temperature": 0.9, "flash_top_p": 0.9, "flash_top_k": 50,
                "flash_language": "ru", "flash_score": True,
                "score": "X:1\nK:Dm\nD4|", "score_source": "Песня.mp3"}
        self.assertEqual(set(song), set(song_file.KNOWN))
        self.assertEqual(read(song, folders=["Рок/Баллады"]), (song, []))

    def test_broken_score_is_dropped_with_its_source(self):
        form, notes = read({"title": "а", "score": "до ре ми", "score_source": "a.mp3"})
        self.assertEqual((form, len(notes)), ({"title": "а"}, 1))

    def test_null_means_default(self):
        self.assertEqual(read({"title": "а", "bpm": None, "seed": None, "format": None}), ({"title": "а", "format": None}, []))

    def test_text_around_and_small_mistakes(self):
        for text in ('Вот ваш файл:\n```json\n{"title": "а"}\n```\nГотово {удачи}!', '\ufeff{"title": "а",}', '[{"title": "а"}]', 'Вот {ваш} файл: {"title": "а"}'):
            self.assertEqual(read(text)[0], {"title": "а"}, text)

    def test_real_line_breaks_and_lines_as_list(self):
        self.assertEqual(read('{"lyrics": "[Chorus]\nЛетим над городом вдвоём"}')[0]["lyrics"], "[Chorus]\nЛетим над городом вдвоём")
        self.assertEqual(read({"lyrics": ["[Chorus]", "Летим над городом вдвоём"]})[0]["lyrics"], "[Chorus]\nЛетим над городом вдвоём")

        self.assertEqual(read('{"lyrics": "[Chorus]\\\\nЛетим над городом вдвоём"}')[0]["lyrics"], "[Chorus]\nЛетим над городом вдвоём")

    def test_extra_comma_fix_keeps_strings(self):
        self.assertEqual(read('{"prompt": "a, ] \\\" b, }", "genres": ["rock",],}')[0], {"prompt": 'a, ] " b, }', "genres": ["rock"]})

    def test_repeated_key(self):
        form, notes = read('{"title": "а", "title": "б"}')
        self.assertEqual((form, len(notes)), ({"title": "б"}, 1))

    def test_unreadable(self):
        for text, part in (("", "не JSON"), ("[1, 2]", "не JSON"), ('{"a": 1}', "нет параметров"), ('{"title": "а "б" в"}', "кавычка"),
                           ('[{"title": "а"}, {"title": "б"}]', "несколько"), ('{"title": "а"}\n```\nПесня 2:\n```json\n{"title": "б"}', "несколько"), ('{"title": "\ufffd"}', "UTF-8"),
                           ('{"title": "а"}, "bpm": 90}', "раньше времени"), ('{"title": "а"}\n"bpm": 90}', "раньше времени"), ('{"title": ' + "[" * 50000, "разобрать"),
                           ('{"bpm": ' + "9" * 5000 + "}", "разобрать")):
            with self.assertRaises(ValueError) as err:
                read(text)
            self.assertIn(part, str(err.exception))


class SaveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "songs"

    def test_named_after_song_without_text_around(self):
        path = song_file.save('Вот файл:\n```json\n{"title": "Дождь: ночь?", "mood": "x", "lyrics": "а\\nб",}\n```', self.dir)
        self.assertEqual((path.parent, path.name), (self.dir, "Дождь – ночь.json"))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"title": "Дождь: ночь?", "mood": "x", "lyrics": "а\nб"})

    def test_same_name_never_overwrites(self):
        names = [song_file.save(json.dumps({"title": "Дождь", "bpm": bpm}), self.dir).name for bpm in (90, 91, 90, 91, 92)]
        self.assertEqual(names, ["Дождь.json", "Дождь 1.json", "Дождь.json", "Дождь 1.json", "Дождь 2.json"])
        self.assertEqual(len(list(self.dir.iterdir())), 3)

    def test_odd_titles(self):
        for title, name in ((None, "Без названия"), ("???", "Без названия"), (5, "Без названия"), ("../../a", "-..-a"), ("con", "_con"),
                            ("а" * 300, "а" * 120), ("а\ud83d", "а")):
            path = song_file.save(json.dumps({"title": title, "seed": len(name)}), self.dir)
            self.assertEqual(path.parent, self.dir)
            self.assertTrue(path.stem.startswith(name), path.name)

    def test_server_saves_only_when_asked(self):
        from mysuno import server
        text = '{"title": "Дождь"}'
        with mock.patch.object(config, "SONGS_DIR", self.dir):
            self.assertIsNone(server.read_song_file(server.SongFileBody(text=text))["saved"])
            self.assertFalse(self.dir.exists())
            self.assertEqual(server.read_song_file(server.SongFileBody(text=text, save=True))["saved"], "songs/Дождь.json")
            with mock.patch.object(song_file, "save", side_effect=PermissionError("нет прав")):
                answer = server.read_song_file(server.SongFileBody(text=text, save=True))
            self.assertEqual((answer["form"], answer["saved"], len(answer["notes"])), ({"title": "Дождь"}, None, 1))


class ValueTests(unittest.TestCase):
    def test_bad_value_does_not_spoil_the_rest(self):
        form, notes = read({"title": "а", "bpm": "быстро", "genres": ["rock", "шугейз"], "vocal": "бас", "mood": "sad", "fade_end": 5,
                            "keyscale": "H minor", "lyrics": 5, "moods": {"a": 1}, "seed": True})
        self.assertEqual(form, {"title": "а", "genres": ["rock"]})
        self.assertEqual(len(notes), 9)

    def test_numbers_are_clamped(self):
        form, notes = read('{"duration": 900, "bpm": 10, "count": 7, "flash_top_p": 0, "steps": 1e999, "seed": -1}')
        self.assertEqual(form, {"duration": 300, "bpm": 30, "count": 6, "flash_top_p": 0.05, "steps": 100, "seed": 0})
        self.assertEqual(len(notes), 6)
        self.assertEqual(read('{"bpm": NaN, "title": "а"}')[0], {"title": "а"})

    def test_numbers_follow_slider_steps(self):
        form, notes = read({"duration": 183, "flash_window": 23, "flash_penalty": 1.23, "bpm": 92.5, "seed": 4294967295, "flash_top_p": 0.93})
        self.assertEqual(form, {"duration": 185, "flash_window": 25, "flash_penalty": 1.25, "bpm": 93, "seed": 4294967295, "flash_top_p": 0.93})
        self.assertEqual(len(notes), 4)
        self.assertEqual(read({"duration": 183}, max_duration=183)[0], {"duration": 180})

    def test_every_slider_value_is_kept(self):
        for key, (low, high, step) in song_file.NUMBERS.items():
            values = song_file.COUNTS if key == "count" else [round(low + i * step, 2) for i in range(min(600, round((high - low) / step) + 1))]
            for value in values:
                self.assertEqual(read({key: value}, max_duration=600), ({key: value}, []))

    def test_half_of_emoji(self):
        form, notes = read('{"title": "а\\ud83d", "\\ud83d": 1, "genres": ["\\ud83d"]}')
        self.assertEqual(form, {"title": "а", "genres": []})
        "".join(notes).encode("utf-8")

    def test_other_spellings(self):
        form, notes = read({"genres": "Rock, +Классика", "moods": ["Грустное"], "vocal": "Женский", "timesignature": "6/8", "bpm": "92",
                            "fade_end": "false"})
        self.assertEqual(form, {"genres": ["rock", "classical"], "moods": ["sad"], "vocal": "female", "timesignature": "6", "bpm": 92,
                                "fade_end": False})
        self.assertEqual(notes, [])
        self.assertEqual(read({"timesignature": 3})[0], {"timesignature": "3"})

    def test_keyscale(self):
        for text, key in (("a minor", "A minor"), ("Am", "A minor"), ("B♭ major", "Bb major"), ("bbm", "Bb minor"), ("Db major", "C# major"),
                          ("F#M", "F# major"), ("Cb major", "B major")):
            self.assertEqual(read({"keyscale": text})[0], {"keyscale": key}, text)

    def test_long_texts_are_not_cut(self):
        form, notes = read({"title": "а" * 200, "lyrics": "ля " * 2000})
        self.assertEqual((len(form["title"]), len(form["lyrics"])), (120, 5999))
        self.assertTrue(any("5999" in n for n in notes))

    def test_voice_fits_vocal(self):
        form, notes = read({"vocal": "female", "voice": ["bass", "soprano", "mezzo", "warm", "soft"]})
        self.assertEqual(form["voice"], ["mezzo", "warm", "soft"])
        self.assertEqual(len(notes), 2)

    def test_folder_and_lyrics_notes(self):
        form, notes = read({"folder": "Нет такой", "lyrics": "[Verse 1]\nМне 25 и я пою для вас"})
        self.assertNotIn("folder", form)
        self.assertEqual(len(notes), 2)
        self.assertEqual(len(read({"vocal": "none", "lyrics": "Слова", "voice": ["warm"]})[1]), 2)


class SameAsFormTests(unittest.TestCase):
    """Пределы и списки — те же, что в форме и в запросе генерации."""

    def test_ranges(self):
        ids = {"flash_penalty": "flashPenalty", "flash_window": "flashWindow", "flash_temperature": "flashTemp",
               "flash_top_p": "flashTopP", "flash_top_k": "flashTopK"}
        for key, limits in song_file.NUMBERS.items():
            tag = re.search(rf'<input [^>]*id="f-{ids.get(key, key)}"[^>]*>', HTML)
            if key not in ("duration", "count"):          # у длительности предел из настроек, у композиций — список
                self.assertEqual([float(re.search(rf'{a}="([\d.]+)"', tag[0])[1]) for a in ("min", "max", "step") if a in tag[0]], list(limits)[:3 if "step" in tag[0] else 2], key)

    def test_lists(self):
        self.assertEqual(options("f-key"), song_file.KEYS)
        self.assertEqual(options("f-flashLang"), list(song_file.LANGUAGES))
        self.assertEqual(set(options("f-meter")), set(song_file.CHOICES["timesignature"].values()))
        counts = re.search(r'<select id="f-count">(.*?)</select>', HTML, re.S)[1]
        self.assertEqual([int(n) for n in re.findall(r"<option(?: selected)?>(\d+)", counts)], list(song_file.COUNTS))

    def test_every_value_is_accepted_by_generation(self):
        from mysuno.server import GenerateRequest
        for key, (low, high, _) in song_file.NUMBERS.items():
            for value in (low, high) if key != "count" else ():
                GenerateRequest(**{key: value})
        for key, limit in song_file.TEXTS.items():
            GenerateRequest(**{key: "а" * limit})
            with self.assertRaises(ValueError):
                GenerateRequest(**{key: "а" * (limit + 1)})
        for key, values in song_file.CHOICES.items():
            for value in values.values():
                GenerateRequest(**{key: value})
        self.assertEqual(set(song_file.KNOWN) - {"count"}, set(song_file.KNOWN) & set(GenerateRequest.model_fields))


class GuideTests(unittest.TestCase):
    """docs/song-json.md — инструкция для другой языковой модели: списки в ней не должны отстать от программы."""
    GUIDE = (config.ROOT / "docs" / "song-json.md").read_text(encoding="utf-8")

    def test_examples_load_without_notes(self):
        examples = re.findall(r"```json\n(.*?)```", self.GUIDE, re.S)
        self.assertEqual(len(examples), 3)
        for text in examples:
            self.assertEqual(read(text, folders=["Техно/Ночь"]), (json.loads(text), []))

    def test_everything_is_described(self):
        ids = [i for items in (*song_file.LISTS.values(), song_file.CHOICES["vocal"]) for i in items.values()]
        for name in (*ids, *song_file.KNOWN):
            self.assertIn(f"`{name}`", self.GUIDE)
        for language in song_file.LANGUAGES:
            self.assertIn(f'`"{language}"`', self.GUIDE)
        for a, b in presets.MOOD_CONFLICTS:
            self.assertIn(f"`{a}` + `{b}`", self.GUIDE)


if __name__ == "__main__":
    unittest.main()
