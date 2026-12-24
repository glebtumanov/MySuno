"""Архив на диске: метаданные внутри файлов, синхронизация с папками, переезд со старой базы (без GPU)."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf
from starlette.requests import Request

from mysuno import config, files, metadata, migrate, samples, streaming, tags
from mysuno.library import ALL, Library

RATE = 48000
FORMATS = {".flac": ("FLAC", "PCM_16"), ".mp3": ("MP3", "MPEG_LAYER_III"), ".wav": ("WAV", "FLOAT"),
           ".ogg": ("OGG", "VORBIS"), ".opus": ("OGG", "OPUS"), ".aiff": ("AIFF", "PCM_16")}
PARAMS = {"request": {"genres": ["rock"], "bpm": 120, "steps": 8, "folder": "Рок"},
          "plan": {"dit": "acestep-v15-turbo", "lm": "acestep-5Hz-lm-1.7B"},
          "generation": {"ace": {"inference_steps": 8, "guidance_scale": 7.0, "seed": 42, "cot_keyscale": "C# minor"}}}


def make_audio(path: Path, seed: int = 0, seconds: float = 1.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(seed).normal(0, 0.1, (int(RATE * seconds), 2)).astype("float32")
    fmt, subtype = FORMATS[path.suffix]
    sf.write(str(path), noise, RATE, format=fmt, subtype=subtype)
    return path


def make_meta(track_id: str = "a" * 16, **over):
    return metadata.build(**{"track_id": track_id, "created_at": 1.7e9, "seed": 42, "duration": 1.0, "prompt": "дождь «ё» 🎵",
                             "caption": "rock", "lyrics": "[verse]\nСтрока раз\nСтрока два", "params": PARAMS, **over})


class Temp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)


class NameTests(unittest.TestCase):
    def test_forbidden_characters(self):
        for raw, want in {"Кавер: Рок": "Кавер – Рок", 'Песня "Осень"': "Песня «Осень»", "AC/DC": "AC-DC", "Кто ты?": "Кто ты",
                          "  a   b  ": "a b", "конец...": "конец", "CON": "_CON", "nul.txt": "_nul.txt", "12:30": "12-30",
                          "..\\..\\x": "-..-x", "R&B, Lo-fi 100%_hit": "R&B, Lo-fi 100%_hit"}.items():
            self.assertEqual(files.clean_name(raw), want, raw)

    def test_empty(self):
        for raw in ("", "   ", "???", "..."):
            with self.assertRaises(ValueError):
                files.clean_name(raw)


class TagTests(Temp):
    def test_round_trip_keeps_audio(self):
        for ext in FORMATS:
            with self.subTest(ext):
                path = make_audio(self.dir / f"x{ext}")
                before, _ = sf.read(str(path))
                for title in ("Первое", "Второе название"):   # повторная запись заменяет, а не накапливает
                    tags.write(path, title, make_meta())
                info = tags.read(path)
                self.assertEqual(info.meta["params"], PARAMS)
                self.assertEqual(info.meta["lyrics"], "[verse]\nСтрока раз\nСтрока два")
                self.assertEqual((info.meta["model"], info.meta["bpm"], info.meta["keyscale"], info.meta["seed"]),
                                 ("acestep-v15-turbo", 120, "C# minor", 42))
                self.assertEqual((info.title, info.genre), ("Второе название", "Rock"))
                self.assertIn("Строка раз", info.lyrics)
                np.testing.assert_array_equal(before, sf.read(str(path))[0])
                self.assertEqual([p.name for p in self.dir.iterdir() if p.suffix == ext], [path.name])   # без временных

    def test_foreign_tags_survive(self):
        from mutagen.flac import FLAC

        path = make_audio(self.dir / "x.flac")
        f = FLAC(path)
        f["ARTIST"] = "Кто-то"
        f.save()
        tags.write(path, "Имя", make_meta())
        self.assertEqual(FLAC(path)["ARTIST"], ["Кто-то"])

    def test_failed_write_leaves_file_untouched(self):
        path = make_audio(self.dir / "x.mp3")
        data = path.read_bytes()
        with mock.patch.object(tags, "_write_tags", side_effect=RuntimeError("сбой")), self.assertRaises(tags.TagError):
            tags.write(path, "Имя", make_meta())
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(len(list(self.dir.iterdir())), 1)


class StreamTests(Temp):
    def get(self, path, **headers):
        scope = {"type": "http", "method": "GET", "path": "/", "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]}
        return streaming.audio_response(path, Request(scope))

    def test_stream_does_not_depend_on_tags(self):
        for ext in (".flac", ".mp3", ".wav"):
            with self.subTest(ext):
                path = make_audio(self.dir / f"x{ext}")
                before = self.get(path)
                tags.write(path, "Имя", make_meta())
                after = self.get(path)
                self.assertEqual((before.body, before.headers["etag"]), (after.body, after.headers["etag"]))
                out = self.dir / f"stream{ext}"
                out.write_bytes(after.body)
                np.testing.assert_array_equal(sf.read(str(out))[0], sf.read(str(path))[0])   # поток — полноценный файл

    def test_ranges(self):
        path = make_audio(self.dir / "x.flac")
        whole = self.get(path).body
        for spec, part in {"bytes=0-9": whole[:10], "bytes=5-": whole[5:], "bytes=-7": whole[-7:], "bytes=60-99": whole[60:100]}.items():
            r = self.get(path, range=spec)
            self.assertEqual((r.status_code, r.body), (206, part), spec)
        self.assertEqual(self.get(path, range="bytes=0-9").headers["content-range"], f"bytes 0-9/{len(whole)}")
        self.assertEqual(self.get(path, range=f"bytes={len(whole)}-").status_code, 416)


class LibraryTests(Temp):
    def setUp(self):
        super().setUp()
        self.root, self.index = self.dir / "tracks", self.dir / "index.db"
        self.lib = Library(self.root, self.index)
        self.addCleanup(lambda: self.lib.close())
        self._n = 0

    def add(self, title="Песня", folder="", ext=".flac", **over):
        self._n += 1
        src = make_audio(self.dir / "tmp" / f"{self._n}{ext}", seed=self._n)
        return self.lib.add_file(src, title=title, folder=folder, meta=make_meta(f"{self._n:016x}", **over))

    def titles(self, *args, **kw):
        return sorted(t["title"] for t in self.lib.list_tracks(*args, **kw))

    def reopen(self):
        """Кэш потерян: всё должно восстановиться по файлам."""
        self.lib.close()
        self.index.unlink()
        self.lib = Library(self.root, self.index)

    def strip(self, path):
        from mutagen.flac import FLAC

        f = FLAC(path)
        f.delete()

    def test_names_and_folders_match_disk(self):
        self.lib.create_folder("Рок")
        a = [self.add("Кавер: Рок", "Рок")["title"] for _ in range(3)]
        self.assertEqual(a, ["Кавер – Рок", "Кавер – Рок 1", "Кавер – Рок 2"])
        self.assertEqual(sorted(p.name for p in (self.root / "Рок").iterdir()),
                         ["Кавер – Рок 1.flac", "Кавер – Рок 2.flac", "Кавер – Рок.flac"])
        self.assertEqual(self.add("Кавер: Рок")["title"], "Кавер – Рок")   # в другой папке имя свободно
        self.assertFalse(self.lib.sync())                                    # свои же правки — не «изменения извне»

    def test_missing_target_folder_is_created(self):
        self.add("x", "Новая/Вложенная")
        self.assertEqual([f["path"] for f in self.lib.list_folders()["folders"]], ["Новая", "Новая/Вложенная"])

    def test_model_filter(self):
        flash = {**PARAMS, "plan": {"dit": "ace-music-v1-flash"}}
        self.add("Турбо 1", "Рок")
        self.add("Турбо 2")
        self.lib.update_track(self.add("Флеш", "Рок", params=flash)["id"], rating=-1)
        make_audio(self.root / "Свой.flac", seed=99)
        self.lib.sync()
        self.assertEqual(self.lib.list_folders()["models"], [{"id": "acestep-v15-turbo", "count": 2}, {"id": "", "count": 1},
                                                             {"id": "ace-music-v1-flash", "count": 1}])
        self.assertEqual([m["id"] for m in self.lib.list_folders("visible")["models"]], ["acestep-v15-turbo", ""])
        self.assertEqual(self.titles(model="acestep-v15-turbo"), ["Турбо 1", "Турбо 2"])
        self.assertEqual(self.titles("Рок", model="ace-music-v1-flash"), ["Флеш"])
        self.assertEqual(self.titles(model=""), ["Свой"])
        self.assertEqual(self.titles(model="' OR 1=1 --"), [])
        counts = self.lib.list_folders(model="acestep-v15-turbo")
        self.assertEqual((counts["total"], counts["unfiled"], counts["folders"][0]["count"]), (2, 1, 1))

    def test_everything_survives_index_loss(self):
        t = self.add("Песня", "Рок")
        self.lib.update_track(t["id"], rating=1)
        before = self.lib.get_track(t["id"])
        self.reopen()
        self.assertEqual(self.lib.get_track(t["id"]), before)
        self.assertEqual((before["model"], before["seed"], before["params"]), ("acestep-v15-turbo", 42, PARAMS))

    def test_corrupt_index_is_rebuilt(self):
        t = self.add()
        self.lib.close()
        for p in self.dir.glob("index.db*"):
            p.unlink()
        self.index.write_bytes(b"garbage" * 1000)
        self.lib = Library(self.root, self.index)
        self.assertIsNotNone(self.lib.get_track(t["id"]))

    def test_external_rename_move_and_delete(self):
        t = self.add("Старое")
        self.lib.update_track(t["id"], rating=1)
        removed = []
        self.lib.on_removed = removed.append
        (self.root / "Старое.flac").rename(self.root / "Новое.flac")
        self.assertTrue(self.lib.sync())
        self.assertEqual((self.lib.get_track(t["id"])["title"], tags.read(self.root / "Новое.flac").title), ("Новое", "Новое"))
        (self.root / "Джаз").mkdir()
        (self.root / "Новое.flac").rename(self.root / "Джаз" / "Новое.flac")
        self.assertTrue(self.lib.sync())
        got = self.lib.get_track(t["id"])
        self.assertEqual((got["folder"], got["rating"], removed), ("Джаз", 1, []))
        (self.root / "Джаз").rename(self.root / "Блюз")
        self.lib.sync()
        self.assertEqual(self.lib.get_track(t["id"])["folder"], "Блюз")
        (self.root / "Блюз" / "Новое.flac").unlink()
        self.assertTrue(self.lib.sync())
        self.assertEqual((self.lib.list_tracks(), removed), ([], [t["id"]]))

    def test_case_only_rename(self):
        t = self.add("rock")
        self.assertEqual(self.lib.update_track(t["id"], title="Rock")["title"], "Rock")
        self.assertEqual([p.name for p in self.root.iterdir()], ["Rock.flac"])

    def test_copy_becomes_separate_track(self):
        t = self.add("Песня")
        shutil.copy(self.root / "Песня.flac", self.root / "А копия.flac")
        self.lib.sync()
        tracks = {x["title"]: x for x in self.lib.list_tracks()}
        self.assertEqual(tracks["Песня"]["id"], t["id"])
        self.assertNotEqual(tracks["А копия"]["id"], t["id"])
        self.assertEqual(tracks["А копия"]["params"], PARAMS)
        ids = {k: v["id"] for k, v in tracks.items()}
        self.reopen()
        self.assertEqual({x["title"]: x["id"] for x in self.lib.list_tracks()}, ids)

    def test_stripped_tags_are_restored(self):
        t = self.add("Песня")
        self.lib.update_track(t["id"], rating=-1)
        self.strip(self.root / "Песня.flac")
        (self.root / "Песня.flac").rename(self.root / "Другая.flac")   # стёрли теги и переименовали
        self.lib.sync()
        self.assertEqual(self.lib.get_track(t["id"])["title"], "Другая")
        meta = tags.read(self.root / "Другая.flac").meta
        self.assertEqual((meta["id"], meta["rating"], meta["params"]), (t["id"], -1, PARAMS))

    def test_replaced_file_is_not_given_old_metadata(self):
        t = self.add("Песня")
        make_audio(self.root / "Песня.flac", seed=999)
        self.lib.sync()
        [got] = self.lib.list_tracks()
        self.assertNotEqual(got["id"], t["id"])
        self.assertTrue(got["external"])

    def test_foreign_file(self):
        path = make_audio(self.root / "Чужая.ogg")
        data = path.read_bytes()
        self.lib.sync()
        [t] = self.lib.list_tracks()
        self.assertEqual((t["title"], t["external"], t["duration"], t["params"]), ("Чужая", True, 1.0, {}))
        self.lib.update_track(t["id"], title="Моя")
        self.assertEqual((self.root / "Моя.ogg").read_bytes(), data)   # чужой файл без нужды не меняем
        self.lib.update_track(t["id"], rating=1)
        self.reopen()
        self.assertEqual((self.lib.get_track(t["id"])["rating"], self.lib.get_track(t["id"])["external"]), (1, True))

    def test_not_audio_and_hidden_are_ignored(self):
        (self.root / "cover.jpg").write_bytes(b"x")
        (self.root / ".git").mkdir()
        make_audio(self.root / ".git" / "x.flac")
        (self.root / "битый.mp3").write_bytes(b"not audio")
        self.lib.sync()
        self.assertEqual(self.titles(), ["битый"])   # виден, чтобы его можно было удалить
        self.assertEqual(self.lib.list_folders()["folders"], [])

    @unittest.skipUnless(os.name == "nt", "блокировка файлов есть только в Windows")
    def test_busy_file_keeps_change_and_writes_it_later(self):
        t = self.add("Песня")
        with open(self.root / "Песня.flac", "rb"):
            got = self.lib.update_track(t["id"], rating=1)
            self.assertEqual((got["rating"], got["pending"]), (1, True))
            with self.assertRaises(files.FileBusy):
                self.lib.update_track(t["id"], title="Другое")
            self.assertEqual(self.titles(), ["Песня"])
        self.lib._retry_at.clear()
        self.lib.sync()
        self.assertFalse(self.lib.get_track(t["id"])["pending"])
        self.assertEqual(tags.read(self.root / "Песня.flac").meta["rating"], 1)

    def test_rename_and_move(self):
        self.lib.create_folder("А")
        a, b = self.add("one"), self.add("two")
        with self.assertRaises(ValueError):
            self.lib.update_track(a["id"], title="two")
        self.lib.update_track(a["id"], folder="А")
        self.lib.update_track(b["id"], title="one")
        self.assertEqual(self.lib.update_track(b["id"], folder="А")["title"], "one 1")   # перенос не затирает тёзку
        with self.assertRaises(KeyError):
            self.lib.update_track(a["id"], folder="нет такой")
        self.assertEqual(self.lib.update_track(a["id"], folder="")["folder"], "")

    def test_paths_cannot_escape_root(self):
        for bad in ("..", "../x", "C:/Windows", "а/../..", "/etc", "a//b", ".git"):
            with self.assertRaises(KeyError):
                self.lib.create_folder("x", bad)
            with self.assertRaises(KeyError):
                self.lib.add_file(make_audio(self.dir / "t.flac"), title="x", folder=bad, meta=make_meta())

    def test_nested_folders(self):
        self.lib.create_folder("Рок")
        self.lib.create_folder("Баллады", "Рок")
        t = self.add("x", "Рок/Баллады")
        self.add("y", "Рок")
        with self.assertRaises(ValueError):
            self.lib.create_folder("рок")
        moved = []
        self.lib.on_folder_moved = lambda *a: moved.append(a)
        self.assertEqual(self.lib.rename_folder("Рок", "Металл"), "Металл")
        self.assertEqual((self.lib.get_track(t["id"])["folder"], moved), ("Металл/Баллады", [("Рок", "Металл")]))
        with self.assertRaises(ValueError):
            self.lib.move_folder("Металл", "Металл/Баллады")
        self.lib.move_folder("Металл/Баллады", "")
        self.assertEqual({f["path"]: f["count"] for f in self.lib.list_folders()["folders"]}, {"Баллады": 1, "Металл": 1})
        self.assertFalse(self.lib.sync())

    def test_delete_goes_to_trash(self):
        t = self.add("x", "Рок")
        self.add("y", "Рок")
        with mock.patch.object(files, "trash", side_effect=lambda p: shutil.rmtree(p) if p.is_dir() else p.unlink()) as trash:
            self.lib.delete_track(t["id"])
            self.assertEqual(trash.call_args[0][0], self.root / "Рок" / "x.flac")
            self.assertEqual(self.lib.delete_folder("Рок"), 1)
        self.assertEqual((self.lib.list_tracks(), self.lib.list_folders()["folders"]), ([], []))

    def test_filters_and_search(self):
        a = self.add("Осенний Дождь", prompt="")
        self.add("beta", "Рок/Глубже", prompt="весна")
        self.lib.update_track(a["id"], rating=-1)
        self.assertEqual(self.titles(rating="visible"), ["beta"])
        self.assertEqual(self.titles(rating="disliked"), ["Осенний Дождь"])
        self.assertEqual(self.titles(ALL, "дождь осен"), ["Осенний Дождь"])   # кириллица без учёта регистра
        self.assertEqual(self.titles("Рок", "ВЕСНА"), ["beta"])               # поиск заходит во вложенные папки
        self.assertEqual(self.titles("Рок"), [])
        self.assertEqual(self.titles(""), ["Осенний Дождь"])
        with self.assertRaises(ValueError):
            self.lib.list_tracks(rating="?")

    def test_unavailable_root_is_not_mass_deletion(self):
        self.add()
        with mock.patch("mysuno.library.os.scandir", side_effect=OSError("диск отключён")):
            self.assertFalse(self.lib.sync())
        self.assertEqual(len(self.lib.list_tracks()), 1)


class SampleTests(Temp):
    def setUp(self):
        super().setUp()
        for target, value in ((samples, "SAMPLES_DIR"),):
            p = mock.patch.object(target, value, self.dir)
            p.start()
            self.addCleanup(p.stop)
        samples._cache.clear(), samples._found.clear()

    def store(self, ext, seed=0):
        src = make_audio(self.dir / "tmp" / f"s{ext}", seed)
        samples.store("genre", "rock", src, make_meta(instrumental=True, language=None))

    def test_store_rename_delete(self):
        self.store(".mp3")
        self.store(".flac", 1)   # другой формат заменяет прежний файл
        self.assertEqual([p.name for p in (self.dir / "Жанры").iterdir()], ["Rock.flac"])
        s = samples.list_samples()["genre-rock"]
        self.assertEqual((s["dit"], s["title"], s["instrumental"], s["external"]), ("acestep-v15-turbo", "Rock", True, False))
        (self.dir / "Жанры" / "Rock.flac").rename(self.dir / "Жанры" / "Мой рок.flac")
        self.assertEqual(samples.list_samples()["genre-rock"]["title"], "Мой рок")   # узнан по записи внутри
        (self.dir / "Жанры" / "Мой рок.flac").rename(self.dir / "Жанры" / "Metal.flac")
        self.assertEqual(list(samples.list_samples()), ["genre-metal"])              # имя файла главнее
        (self.dir / "Жанры" / "Metal.flac").unlink()
        rev = samples.revision
        self.assertEqual(samples.list_samples(), {})
        self.assertGreater(samples.revision, rev)

    def test_own_file(self):
        make_audio(self.dir / "Настроение" / "грустное.wav")
        self.assertTrue(samples.list_samples()["mood-sad"]["external"])


class MigrationTests(Temp):
    def test_everything_moves(self):
        data, tracks, smp = self.dir / "data", self.dir / "tracks", self.dir / "samples"
        for target, name, value in ((config, "TRACKS_DIR", tracks), (config, "UI_STATE_FILE", data / "ui_state.json"),
                                    (samples, "SAMPLES_DIR", smp), (migrate, "BACKUP_DIR", data / "backup"),
                                    (migrate, "OLD_DB", data / "library.db"), (migrate, "OLD_TRACKS", data / "tracks"),
                                    (migrate, "OLD_SAMPLES", data / "samples")):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        samples._cache.clear(), samples._found.clear()
        old = [make_audio(data / "tracks" / f"{i}{e}", i) for i, e in enumerate((".flac", ".mp3", ".flac"))]
        make_audio(data / "tracks" / "orphan.flac", 9)
        audio = [sf.read(str(p))[0] for p in old]
        conn = sqlite3.connect(data / "library.db")
        conn.executescript("CREATE TABLE folders(id INTEGER, name TEXT, created_at REAL);"
                           "CREATE TABLE tracks(id TEXT, title TEXT, folder_id INTEGER, filename TEXT, fmt TEXT, duration REAL, seed INTEGER,"
                           "gen_seconds REAL, prompt TEXT, caption TEXT, lyrics TEXT, params TEXT, created_at REAL, rating INTEGER)")
        conn.execute("INSERT INTO folders VALUES (3, 'Мои: песни', 0)")
        params = json.dumps({**PARAMS, "request": {"genres": ["rock"], "folder_id": 3}})
        for i, p in enumerate(old):
            conn.execute("INSERT INTO tracks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (f"{i:016x}", "Кавер: x", 3 if i < 2 else None, p.name, p.suffix[1:], 1.0, i, 5.0, "п", "c", "л", params, 1.7e9 + i, i - 1))
        conn.commit()
        conn.close()
        (data / "ui_state.json").write_text(json.dumps({"create": {"folder_id": 3}, "cover": {"folder_id": None}}))
        make_audio(data / "samples" / "genre-rock-1.mp3", 5)
        entry = {"kind": "genre", "id": "rock", "filename": "genre-rock-1.mp3", "created_at": 1.7e9, "dit": "acestep-v15-turbo",
                 "duration": 1.0, "seed": 7, "bpm": 150, "keyscale": "B minor", "instrumental": True, "language": None}
        (data / "samples" / "index.json").write_text(json.dumps({"genre-rock": entry}))

        migrate.run()
        migrate.run()   # повторный запуск ничего не делает

        lib = Library(tracks, self.dir / "index.db")
        self.addCleanup(lib.close)
        got = lib.list_tracks()
        self.assertEqual([(t["title"], t["folder"], t["rating"], t["seed"]) for t in got],
                         [("Кавер – x", "", 1, 2), ("Кавер – x 1", "Мои – песни", 0, 1), ("Кавер – x", "Мои – песни", -1, 0)])
        self.assertEqual(got[1]["params"]["request"]["folder"], "Мои – песни")
        for t, a in zip(reversed(got), audio):
            np.testing.assert_array_equal(sf.read(t["location"])[0], a)
        self.assertEqual(json.loads((data / "ui_state.json").read_text("utf-8")),
                         {"create": {"folder": "Мои – песни"}, "cover": {"folder": ""}})
        s = samples.list_samples()["genre-rock"]
        self.assertEqual((s["seed"], s["bpm"], s["dit"], s["created_at"]), (7, 150, "acestep-v15-turbo", 1.7e9))
        self.assertEqual(sorted(p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()),
                         ["backup/library.db", "backup/samples-index.json", "backup/tracks-without-record/orphan.flac", "ui_state.json"])


if __name__ == "__main__":
    unittest.main()
