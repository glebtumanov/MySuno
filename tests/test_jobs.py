"""Очередь: сохранение между запусками, прерванные задачи, отметки «послушано» (без GPU)."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mysuno import config, files
from mysuno.engine import Cancelled
from mysuno.jobs import HISTORY_LIMIT, JobManager


class FakeEngine:
    """Генерация длится, пока её не отпустят (finish) или не отменят."""

    def __init__(self):
        self.cancelled, self.finish, self.seen = threading.Event(), threading.Event(), []

    def request_cancel(self):
        self.cancelled.set()

    def reset_cancel(self):
        self.cancelled.clear()

    def generate(self, req, settings, progress, out_dir):
        self.seen.append(req["title"])
        out_dir.mkdir(parents=True, exist_ok=True)
        progress(0.5, "Сочиняю…")
        while not self.finish.wait(0.01):
            if self.cancelled.is_set():
                raise Cancelled()
        if req.get("fail"):
            raise RuntimeError("сломалось")
        track = {"path": str(out_dir / "track.flac"), "duration": 60, "seed": 1, "generation": {}}
        return {"track": track, "stages": {}, "caption": "", "description_en": "", "lyrics": "",
                "gen_seconds": 1, "plan": {}}


class FakeLibrary:
    def __init__(self):
        self.tracks = {}

    def add_file(self, src, *, title, folder, meta):
        self.tracks[meta["id"]] = {"id": meta["id"], "title": title}
        return self.tracks[meta["id"]]

    def get_track(self, track_id):
        return self.tracks.get(track_id)


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = self.dir / "queue.json"
        patch = mock.patch.object(config, "TMP_DIR", self.dir / "tmp")
        patch.start()
        self.addCleanup(patch.stop)
        self.library = FakeLibrary()

    def server(self, start=True):
        """Новый запуск программы с той же очередью и тем же архивом."""
        manager = JobManager(FakeEngine(), self.library, dict, self.store)
        self.addCleanup(manager.close)
        if start:
            manager.start()
        return manager

    def wait(self, manager, job_id, status):
        deadline = time.time() + 5
        while (job := self.job(manager, job_id))["status"] != status:
            self.assertLess(time.time(), deadline, f"{job['status']} вместо {status}")
            time.sleep(0.005)
        return job

    @staticmethod
    def job(manager, job_id):
        return next(j for j in manager.list() if j["id"] == job_id)

    def ready(self, manager, title="Песня"):
        manager.engine.finish.set()
        job_id = manager.submit({"title": title}).id
        return self.wait(manager, job_id, "done")

    def test_heard_mark_survives_restart(self):
        first = self.server()
        a, b = self.ready(first, "А"), self.ready(first, "Б")
        self.assertEqual(a["unheard"], a["track_ids"])
        first.mark_heard(a["track_ids"][0])
        first.mark_heard("нет такого")
        first.close()
        second = self.server()
        self.assertEqual([j["title"] for j in second.list()], ["А", "Б"])
        self.assertEqual(self.job(second, a["id"])["unheard"], [])
        self.assertEqual(self.job(second, b["id"])["unheard"], b["track_ids"])

    def test_shutdown_interrupts_and_retry_starts_again(self):
        first = self.server()
        running = first.submit({"title": "Прерванная", "lyrics": "[verse]\nДождь", "seed": 7}).id
        self.wait(first, running, "running")
        waiting = first.submit({"title": "Ждёт"}).id
        first.close()
        self.assertEqual(self.job(first, running)["status"], "interrupted")

        second = self.server()
        second.engine.finish.set()
        self.wait(second, waiting, "done")                 # ожидавшая продолжилась сама
        job = self.job(second, running)
        self.assertEqual((job["status"], job["elapsed"], job["error"]), ("interrupted", 0, None))
        self.assertTrue(second.retry(running))
        self.wait(second, running, "done")
        self.assertEqual(second._jobs[running].request, {"title": "Прерванная", "lyrics": "[verse]\nДождь", "seed": 7})
        self.assertFalse(second.retry(running))            # готовую заново не начать

    def test_killed_server_leaves_interrupted_job(self):
        """Процесс убили: close() не вызван, в файле задача так и осталась выполняющейся."""
        first = self.server()
        job_id = first.submit({"title": "x"}).id
        self.wait(first, job_id, "running")
        self.assertEqual(json.loads(self.store.read_text("utf-8"))["jobs"][0]["status"], "running")
        leftovers = config.TMP_DIR / job_id
        leftovers.mkdir(parents=True, exist_ok=True)
        snapshot = self.store.read_text("utf-8")
        first.close()
        self.store.write_text(snapshot, "utf-8")
        self.assertEqual(self.job(self.server(start=False), job_id)["status"], "interrupted")
        self.assertFalse(leftovers.exists())

    def test_retried_job_above_waits_for_the_next_round(self):
        manager = self.server()
        a = manager.submit({"title": "А"}).id
        self.wait(manager, a, "running")
        manager.cancel(a)
        self.wait(manager, a, "cancelled")
        b, c = manager.submit({"title": "Б"}).id, manager.submit({"title": "В"}).id
        self.wait(manager, b, "running")
        manager.retry(a)
        manager.engine.finish.set()
        self.wait(manager, c, "done")
        self.wait(manager, a, "done")
        self.assertEqual(manager.engine.seen, ["А", "Б", "В", "А"])

    def test_error_is_saved_and_can_be_retried(self):
        manager = self.server()
        manager.engine.finish.set()
        job_id = manager.submit({"title": "x", "fail": True}).id
        self.assertEqual(self.wait(manager, job_id, "error")["error"], "сломалось")
        manager.close()
        again = self.server()
        self.assertEqual(self.job(again, job_id)["error"], "сломалось")
        self.assertTrue(again.retry(job_id))

    def test_removed_tracks_leave_the_queue(self):
        manager = self.server()
        a, b = self.ready(manager, "А"), self.ready(manager, "Б")
        manager.forget_track(a["track_ids"][0])
        self.assertEqual([j["title"] for j in manager.list()], ["Б"])
        manager.close()
        self.library.tracks.clear()                        # файлы удалили, пока программа не работала
        self.assertEqual(self.server().list(), [])
        self.assertEqual(json.loads(self.store.read_text("utf-8"))["jobs"], [])
        self.assertTrue(b["track_ids"])

    def test_songs_never_leave_the_list_by_themselves(self):
        """Ни прослушивание, ни длинная очередь, ни перезапуск не убирают готовые песни из плеера."""
        manager = self.server()
        songs = [self.ready(manager, str(i)) for i in range(HISTORY_LIMIT + 3)]
        for job in songs:
            manager.mark_heard(job["track_ids"][0])
        manager.pause(finish_current=True)
        for i in range(HISTORY_LIMIT + 3):
            manager.submit({"title": f"ждёт {i}"})
        ids = {j["id"] for j in songs}
        self.assertLessEqual(ids, {j["id"] for j in manager.list()})
        manager.close()
        again = self.server()
        again.submit({"title": "ещё"})
        left = {j["id"]: j for j in again.list()}
        self.assertLessEqual(ids, left.keys())
        self.assertFalse(any(left[i]["unheard"] for i in ids))

    def test_old_failures_leave_the_list(self):
        manager = self.server(start=False)
        failed = [manager.submit({"title": str(i)}).id for i in range(HISTORY_LIMIT + 3)]
        for job_id in failed:
            manager.cancel(job_id)
        last = manager.submit({"title": "ещё"}).id
        self.assertEqual([j["id"] for j in manager.list()], [*failed[3:], last])

    def test_clearing_heard_tracks(self):
        manager = self.server()
        a, b, _ = (self.ready(manager, title) for title in "АБВ")
        self.wait(manager, manager.submit({"title": "Г", "fail": True}).id, "error")
        for job in (a, b):
            manager.mark_heard(job["track_ids"][0])
        manager.forget_tracks([a["track_ids"][0], b["track_ids"][0], "нет такого"])
        self.assertEqual([j["title"] for j in manager.list()], ["В", "Г"])
        manager.close()
        self.assertEqual([j["title"] for j in self.server(start=False).list()], ["В", "Г"])
        self.assertEqual(len(self.library.tracks), 3)      # сами песни остались в архиве

    def test_folder_rename_reaches_interrupted_job(self):
        manager = self.server(start=False)
        job_id = manager.submit({"title": "x", "folder": "Рок/Баллады"}).id
        manager.cancel(job_id)
        manager.folder_moved("Рок", "Метал")
        self.assertEqual(self.server(start=False)._jobs[job_id].request["folder"], "Метал/Баллады")

    def test_killed_server_with_tracks_or_stop(self):
        """Процесс убили после сохранения песни, после нажатия «Остановить» и после удаления файла."""
        self.library.tracks = {"песня": {"id": "песня"}}
        base = {"request": {"title": "x"}, "status": "running", "started_at": 1.0}
        self.store.write_text(json.dumps({"jobs": [
            {**base, "id": "a" * 12, "track_ids": ["песня"]}, {**base, "id": "b" * 12, "stopping": True},
            {**base, "id": "c" * 12, "track_ids": ["удалена"]}]}), "utf-8")
        jobs = {j["id"][0]: j for j in self.server(start=False).list()}
        self.assertEqual({k: j["status"] for k, j in jobs.items()}, {"a": "done", "b": "cancelled", "c": "interrupted"})
        self.assertEqual(jobs["a"]["unheard"], ["песня"])

    def test_retry_forgets_tracks_of_the_failed_attempt(self):
        self.library.tracks = {"песня": {"id": "песня"}}
        self.store.write_text(json.dumps({"jobs": [{"id": "a" * 12, "request": {"title": "x"}, "status": "error",
                                                    "track_ids": ["песня"], "heard": ["песня"]}]}), "utf-8")
        manager = self.server(start=False)
        self.assertTrue(manager.retry("a" * 12))
        self.assertEqual(manager.list()[0]["track_ids"], [])

    def test_stop_right_after_start_is_not_lost(self):
        manager = self.server()
        for i in range(20):
            job_id = manager.submit({"title": str(i)}).id
            while self.job(manager, job_id)["status"] == "queued":
                pass
            self.assertEqual(manager.cancel(job_id), "stopping")
            self.wait(manager, job_id, "cancelled")

    def test_finish_current_and_stop(self):
        manager = self.server()
        a, b = manager.submit({"title": "А"}).id, manager.submit({"title": "Б"}).id
        self.wait(manager, a, "running")
        manager.pause(finish_current=True)
        manager.engine.finish.set()
        self.wait(manager, a, "done")
        time.sleep(0.05)
        self.assertEqual((self.job(manager, b)["status"], manager.engine.seen, manager.pending()), ("queued", ["А"], False))
        manager.resume()
        self.wait(manager, b, "done")

    def test_stop_returns_the_song_to_its_place(self):
        manager = self.server()
        a, b = manager.submit({"title": "А"}).id, manager.submit({"title": "Б"}).id
        self.wait(manager, a, "running")
        manager.pause(finish_current=False)
        job = self.wait(manager, a, "queued")
        self.assertEqual((job["progress"], job["elapsed"], job["stage"]), (0, 0, "В очереди"))
        manager.engine.finish.set()
        manager.resume()
        self.wait(manager, b, "done")
        self.assertEqual(manager.engine.seen, ["А", "А", "Б"])

    def queue(self, titles, start=True):
        """Очередь, в которой первая песня уже генерируется: (manager, {название: id})."""
        manager = self.server(start)
        ids = {t: manager.submit({"title": t}).id for t in titles}
        if start:
            self.wait(manager, ids[titles[0]], "running")
        return manager, ids

    @staticmethod
    def titles(manager):
        return "".join(j["title"] for j in manager.list())

    def finish_all(self, manager, ids):
        manager.engine.finish.set()
        for job_id in ids.values():
            self.wait(manager, job_id, "done")
        return "".join(manager.engine.seen)

    def test_order_is_from_the_current_song_down_then_from_the_top(self):
        manager, ids = self.queue("АБВГ")
        self.assertTrue(manager.move(ids["Г"], ids["А"]))          # выше текущей — дойдёт, когда очередь вернётся наверх
        self.assertTrue(manager.move(ids["Б"], None))
        self.assertEqual(self.titles(manager), "ГАВБ")
        self.assertEqual(self.finish_all(manager, ids), "АВБГ")

    def test_moving_the_running_song_moves_the_place_in_the_queue(self):
        manager, ids = self.queue("АБВ")
        manager.move(ids["А"], ids["В"])
        self.assertEqual(self.titles(manager), "БАВ")
        self.assertEqual(self.finish_all(manager, ids), "АВБ")

    def test_move_of_missing_jobs(self):
        manager, ids = self.queue("АБ", start=False)
        self.assertFalse(manager.move("нет", None))
        self.assertFalse(manager.move(ids["А"], "нет"))
        self.assertTrue(manager.move(ids["А"], ids["А"]))
        self.assertEqual(self.titles(manager), "АБ")

    def test_order_and_place_survive_restart(self):
        first, ids = self.queue("АБВГ")
        first.move(ids["Г"], ids["А"])
        first.close()
        self.assertEqual(self.titles(second := self.server()), "ГАБВ")
        second.engine.finish.set()
        for title in "БВГ":
            self.wait(second, ids[title], "done")
        self.assertEqual("".join(second.engine.seen), "БВГ")

    def test_removing_the_last_started_song_keeps_the_place(self):
        manager, ids = self.queue("АБВ")
        manager.pause(finish_current=True)
        manager.move(ids["В"], ids["А"])
        manager.cancel(ids["А"])
        self.wait(manager, ids["А"], "cancelled")
        self.assertEqual(manager.cancel(ids.pop("А")), "removed")
        manager.resume()
        self.assertEqual(self.finish_all(manager, ids), "АБВ")

    def test_run_now_waits_for_the_current_song(self):
        manager, ids = self.queue("АБВГ")
        self.assertTrue(manager.run_now(ids["В"]))
        self.assertTrue(manager.run_now(ids["Г"]))                 # нажатая последней — первая
        self.assertEqual((self.titles(manager), manager.engine.seen), ("АГВБ", ["А"]))
        self.assertFalse(manager.run_now(ids["А"]))
        self.assertFalse(manager.run_now("нет"))
        self.assertEqual(self.finish_all(manager, ids), "АГВБ")

    def test_run_now_in_a_stopped_queue_runs_only_that_song(self):
        manager, ids = self.queue("АБВ")
        manager.pause(finish_current=False)
        self.wait(manager, ids["А"], "queued")
        manager.engine.finish.set()
        manager.run_now(ids["В"])
        self.wait(manager, ids["В"], "done")
        time.sleep(0.05)
        self.assertEqual((self.titles(manager), manager.engine.seen, manager.paused), ("ВАБ", ["А", "В"], True))
        manager.resume()
        self.assertEqual(self.finish_all(manager, ids), "АВАБ")

    def test_stop_and_manual_move_cancel_run_now(self):
        manager, ids = self.queue("АБВ")
        manager.run_now(ids["В"])
        manager.move(ids["В"], None)
        self.assertFalse(self.job(manager, ids["В"])["urgent"])
        manager.run_now(ids["В"])
        manager.pause(finish_current=True)
        manager.engine.finish.set()
        self.wait(manager, ids["А"], "done")
        time.sleep(0.05)
        self.assertEqual(manager.engine.seen, ["А"])

    def test_cancel_wins_over_queue_stop(self):
        for stop_first in (True, False):
            manager = self.server()
            job_id = manager.submit({"title": "x"}).id
            self.wait(manager, job_id, "running")
            with manager._lock:       # обе кнопки — раньше, чем генерация успеет остановиться
                actions = [lambda: manager.pause(finish_current=False), lambda: manager.cancel(job_id)]
                for action in actions if stop_first else reversed(actions):
                    action()
            self.wait(manager, job_id, "cancelled")
            manager.resume()

    def test_stopped_queue_survives_restart(self):
        first = self.server()
        a = first.submit({"title": "А"}).id
        self.wait(first, a, "running")
        first.pause(finish_current=False)
        self.wait(first, a, "queued")
        first.close()
        second = self.server()
        second.engine.finish.set()
        b = second.submit({"title": "Б"}).id
        load = second.submit({}, kind="load")              # модель загрузить можно и при остановленной очереди
        second.engine.ensure_loaded = lambda *_: None
        deadline = time.time() + 5
        while load.status != "done" and time.time() < deadline:
            time.sleep(0.005)
        self.assertEqual((load.status, second.paused, second.engine.seen), ("done", True, []))
        second.resume()
        self.wait(second, b, "done")
        self.assertEqual(second.engine.seen, ["А", "Б"])

    def test_killed_while_stopping_the_queue(self):
        self.store.write_text(json.dumps({"paused": True, "jobs": [
            {"id": "a" * 12, "request": {"title": "x"}, "status": "running", "requeue": True}]}), "utf-8")
        manager = self.server(start=False)
        self.assertEqual((manager.list()[0]["status"], manager.paused), ("queued", True))

    def test_cost_is_known_until_the_song_is_ready(self):
        manager = self.server(start=False)
        sung = manager.submit({"title": "А", "duration": 90, "steps": None, "lyrics": "[verse]\nДождь"}).id
        tags_only = manager.submit({"title": "Б", "duration": 60, "lyrics": "[inst]"}).id
        self.assertEqual(self.job(manager, sung)["cost"], {"duration": 90, "steps": None, "sung": True})
        self.assertFalse(self.job(manager, tags_only)["cost"]["sung"])
        manager.cancel(sung)
        self.assertIsNone(self.job(manager, sung)["cost"])

    def test_failed_save_does_not_stop_the_queue(self):
        manager = self.server()
        with mock.patch.object(files, "replace", side_effect=files.FileBusy("занят")):
            job = self.ready(manager)
        manager.close()                                    # выключение дописывает то, что не удалось раньше
        self.assertEqual(self.job(self.server(start=False), job["id"])["unheard"], job["track_ids"])

    def test_busy_file_is_not_overwritten(self):
        self.store.write_text('{"jobs": []}', "utf-8")
        with mock.patch.object(Path, "read_text", side_effect=PermissionError), mock.patch.object(files.time, "sleep"), \
                self.assertRaises(files.FileBusy):
            JobManager(FakeEngine(), self.library, dict, self.store)

    def test_close_before_start(self):
        manager = self.server(start=False)
        job_id = manager.submit({"title": "x"}).id
        manager.close()
        manager.start()
        manager._thread.join(5)
        self.assertEqual(self.job(manager, job_id)["status"], "queued")

    def test_broken_file(self):
        for text in ("{", "[]", '{"jobs": null}'):
            self.store.write_text(text, "utf-8")
            self.assertEqual(self.server(start=False).list(), [])
            self.assertEqual(self.store.with_suffix(".bak").read_text("utf-8"), text)
        good = {"id": "a" * 12, "request": {"title": "x"}, "status": "queued", "track_ids": []}
        bad = [None, {}, {**good, "id": "../.."}, {**good, "status": "?"}, {**good, "request": None},
               {**good, "track_ids": None}, {**good, "started_at": "x"}, {**good, "request": {"title": 5}}]
        self.store.write_text(json.dumps({"jobs": [*bad, good]}), "utf-8")
        self.assertEqual([j["id"] for j in self.server(start=False).list()], [good["id"]])


if __name__ == "__main__":
    unittest.main()
