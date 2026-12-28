"""«Взять ноты»: разбор ABC, выбор источника, место в видеопамяти и запросы к серверу (без GPU и SheetSage2)."""
import contextlib
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile

from mysuno import config, engine, metadata, notes, score, tags

HEAD = 'X:1\nT:\nM:4/4\nL:1/16\nQ:1/4=120\nV: Vocal clef=treble name="Vocal Melody"\nV: Ins clef=treble name="Ins Melody"\nK:Am\n'
SONG = HEAD + ('% verse\nV: Vocal\n"Am"z4c4d4e4-|"F"e16|"G"z16|\nV: Ins\nA16|Z2|\n'
               '% chorus\nV: Vocal\nM:3/4\nK:C\n"C"[K:C]^c4d4e4|\nV: Ins\nM:3/4\nK:C\nG12|')


class ScoreTests(unittest.TestCase):
    def test_describe(self):
        # три такта 4/4 и один 3/4 при 120 ударах; залигованная нота — одна
        self.assertEqual(score.describe(SONG), {"seconds": 7.5, "bpm": 120, "keyscale": "A minor", "metre": "4/4", "vocal_notes": 6})

    def test_scores_of_other_programs(self):
        plain = score.clean("\ufeffX:1\r\nT:Song\r\nM:6/8\r\nL:1/8\r\nQ:\"Allegro\" 3/8=80\r\nK:D minor\r\n|:ABc def|[1 g3 g3:|[2 a6|]\r\n\r\nX:2\r\nK:C\r\nC|")
        self.assertNotIn("X:2", plain)
        self.assertEqual(score.describe(plain), {"seconds": 4.5, "bpm": 120, "keyscale": "D minor", "metre": "6/8", "vocal_notes": 9})
        self.assertEqual(score.describe("K:C\nCDEF|")["seconds"], 2)      # ни темпа, ни размера

    def test_not_a_score(self):
        for text in ("", "Привет", "K:C\n", "X:1\nT:Без тональности\nABc|", "K:C\n" + "C|" * score.MAX_CHARS):
            with self.assertRaises(ValueError):
                score.clean(text)

    def test_instruments_take_the_vocal_line(self):
        moved = score.instrumental(SONG)
        self.assertIn('V: Vocal\n"Am"z4z4z4z4|"F"z16|"G"z16|\nV: Ins\nz4c4d4e4-|e16|Z|\n', moved)
        self.assertIn('V: Vocal\nM:3/4\nK:C\n"C"[K:C]z4z4z4|\nV: Ins\nM:3/4\nK:C\n[K:C]^c4d4e4|', moved)
        self.assertEqual((score.describe(moved)["seconds"], score.describe(moved)["vocal_notes"]), (7.5, 0))

    def test_unknown_layout_is_left_alone(self):
        for text in ("X:1\nK:C\nCDEF|", HEAD + "V: Vocal\nC16|C16|\nV: Ins\nC16|"):
            self.assertEqual(score.instrumental(text), text)


class TakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.taker = notes.Taker(mock.Mock(room=lambda gb: contextlib.nullcontext()))

    def song(self, params=None, name="a.flac"):
        path = self.dir / name
        soundfile.write(path, np.zeros((48000 * 2, 2), np.float32), 48000)
        if params:
            tags.write(path, "a", metadata.build(track_id="0" * 16, params=params))
        return path

    def test_abc_file(self):
        path = self.dir / "a.abc"
        path.write_bytes("X:1\r\nT:Песня\r\nK:C\r\nC4|\r\n".encode("cp1251"))
        self.assertEqual(self.taker.take(path), {"score": "X:1\nT:Песня\nK:C\nC4|", "how": "abc"})

    def test_notes_inside_the_song_are_used(self):
        original, played = HEAD + "V: Vocal\nC16|", HEAD + "V: Vocal\nD16|"
        with mock.patch.object(notes, "_listen", side_effect=AssertionError):
            self.assertEqual(self.taker.take(self.song({"generation": {"score": played}})), {"score": played, "how": "inside"})
            self.assertEqual(self.taker.take(self.song({"request": {"score": original}, "generation": {"score": played}}))["score"], original)

    def test_recording_is_heard(self):
        with mock.patch.object(notes, "installed", return_value=True), mock.patch.object(notes, "_listen", return_value=SONG) as listen:
            self.assertEqual(self.taker.take(self.song({"generation": {"score": "испорчено"}})), {"score": SONG, "how": "heard"})
        self.assertEqual(listen.call_args[0][0].shape, (notes.RATE * 2,))
        with mock.patch.object(notes, "installed", return_value=False), self.assertRaisesRegex(ValueError, "не установлена"):
            self.taker.take(self.song())

    def test_new_file_cancels_the_previous(self):
        began = threading.Event()

        def listen(sound, cancelled):
            began.set()
            if not cancelled.wait(10):
                raise AssertionError("не отменено")
            raise notes.Cancelled

        errors, first, second = [], self.song(name="1.wav"), self.dir / "2.abc"
        second.write_text(SONG, encoding="utf-8")

        def take():
            try:
                self.taker.take(first)
            except notes.Cancelled as exc:
                errors.append(exc)
        with mock.patch.object(notes, "installed", return_value=True), mock.patch.object(notes, "_listen", side_effect=listen):
            thread = threading.Thread(target=take)
            thread.start()
            self.assertTrue(began.wait(10))
            self.assertEqual(self.taker.take(second)["how"], "abc")
            thread.join(10)
        self.assertEqual(len(errors), 1)


class RoomTests(unittest.TestCase):
    def room(self, state, *free):
        eng = engine.Engine()
        eng.state = state
        with mock.patch.object(engine, "free_vram_gb", side_effect=free), mock.patch.object(eng, "unload") as unload:
            with eng.room(4.5):
                busy = []
                thread = threading.Thread(target=lambda: busy.append(eng.busy()))
                thread.start()
                thread.join()
        return unload.called, busy[0]

    def test_room(self):
        self.assertEqual(self.room("ready", 7), (False, False))          # рядом с моделью, песни не ждут
        self.assertEqual(self.room("ready", 1, 1), (True, True))
        self.assertEqual(self.room("unloaded", 14), (False, True))       # загрузка модели подождёт

    def test_song_is_not_interrupted(self):
        eng, held, done = engine.Engine(), threading.Event(), threading.Event()

        def generate():
            with eng._lock:
                held.set()
                done.wait(10)
        thread = threading.Thread(target=generate)
        thread.start()
        held.wait(10)
        try:
            with self.assertRaises(engine.EngineError), eng.room(4.5):
                pass
        finally:
            done.set()
            thread.join()


class ServerTests(unittest.TestCase):
    def setUp(self):
        from fastapi import HTTPException
        from mysuno import server
        self.server, self.error = server, HTTPException

    def upload(self, name, data=b""):
        import asyncio

        async def stream():
            yield data
        return asyncio.run(self.server.take_notes(mock.Mock(stream=stream), name))

    def test_upload(self):
        self.assertEqual(self.upload("C:\\Музыка\\Песня.ABC", SONG.encode()), {"score": SONG, "how": "abc", "source": "Песня.ABC"})
        for name, data, code in (("a.m4a", b"", 400), ("a.abc", b"?", 400), ("a.mp3", b"?", 400)):
            with mock.patch.object(notes, "installed", return_value=True), self.assertRaises(self.error) as caught:
                self.upload(name, data)
            self.assertEqual(caught.exception.status_code, code, name)

    def generate(self, **body):
        with mock.patch.object(self.server, "jobs") as jobs, \
                mock.patch.object(config, "load_settings", return_value={**config.DEFAULT_SETTINGS, "max_duration": 300}):
            jobs.submit.return_value.to_dict.return_value = {}
            self.server.generate(self.server.GenerateRequest(prompt="rain", **body))
        return jobs.submit.call_args[0][0]

    def test_notes_and_source_go_to_the_job(self):
        long = HEAD + "V: Vocal\n" + "C16|" * 100
        request = self.generate(score=long + "\r\n", score_source="Песня.mp3", duration=60, bpm=90, keyscale="D minor")
        self.assertEqual((request["score"], request["score_source"], request["duration"]), (long, "Песня.mp3", 200))
        self.assertEqual((request["bpm"], request["keyscale"]), (None, ""))      # иначе в тегах файла был бы не темп нот
        self.assertEqual(self.generate(score=long, duration=60, duration_mode="exact")["duration"], 60)
        self.assertEqual(self.generate(score_source="лишнее.mp3", duration=60)["score_source"], "")
        with self.assertRaises(self.error):
            self.generate(score="не ноты")


if __name__ == "__main__":
    unittest.main()
