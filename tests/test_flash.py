"""ACE Music V1 Flash: план загрузки, настройки, генерация и вспомогательные функции (без GPU и без весов)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from mysuno import config, engine, flash, flash_lm, flash_wsl


def cuda(present=True):
    return mock.patch.object(engine, "hardware", return_value={"cuda": present})


class PlanTest(unittest.TestCase):
    def plan(self, safe=False, **over):
        with cuda():
            return engine.resolve_plan({**config.DEFAULT_SETTINGS, "flash_engine": "windows", **over}, safe=safe)

    def test_plan(self):
        plan = self.plan()
        self.assertEqual((plan["dit"], plan["backend"], plan["offload"], plan["flash_loops"]), (flash.MODEL, "cuda-graph", True, 2))
        self.assertFalse(self.plan(offload="off")["offload"])
        self.assertTrue(self.plan(offload="off", safe=True)["offload"])
        self.assertEqual(self.plan(flash_loops=3)["flash_loops"], 3)   # другой план — перезапуск процессов модели

    def test_cpu_is_refused(self):
        with cuda(False), self.assertRaises(engine.EngineError):
            engine.resolve_plan(config.DEFAULT_SETTINGS)

    def test_loops_reach_the_worker(self):
        with mock.patch.dict(os.environ), mock.patch.object(sys, "path", list(sys.path)):
            flash._setup_environment(True, 3)
            self.assertEqual(os.environ["ACEMUSIC_LOOP_DEPTH"], "3")

    def test_missing_install_names_the_command(self):
        with mock.patch.object(flash, "installed", return_value=False), self.assertRaisesRegex(engine.EngineError, "setup.ps1"):
            engine.Engine()._load(self.plan(), lambda *_: None)


class SettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "s.json"
        patch = mock.patch.object(config, "SETTINGS_FILE", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def test_values_are_validated(self):
        self.assertEqual(config.update_settings({"flash_loops": "3", "max_duration": 9999, "лишнее": 1})["flash_loops"], 3)
        for bad in ({"flash_loops": 0}, {"flash_loops": "много"}, {"offload": "auto"}, {"audio_format": "ogg"}):
            with self.assertRaises(ValueError):
                config.update_settings(bad)
        self.assertEqual(config.load_settings(), {**config.DEFAULT_SETTINGS, "flash_loops": 3, "max_duration": 600})

    def test_file_of_previous_version(self):
        self.file.write_text(json.dumps({"dit_model": "acestep-v15-turbo", "device": "cpu", "offload": "auto", "audio_format": "mp3"}), "utf-8")
        self.assertEqual(config.load_settings(), {**config.DEFAULT_SETTINGS, "audio_format": "mp3"})
        for broken in ("", "[1]", "{"):
            self.file.write_text(broken, "utf-8")
            self.assertEqual(config.load_settings(), config.DEFAULT_SETTINGS)


# Подмена процесса в WSL2: говорит по тому же протоколу. Описание песни задаёт поведение.
HOST = """
import json, sys
import numpy as np
print("wsl: предупреждение не в JSON")
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    m = json.loads(line)
    if m.get("cancel"):
        print(json.dumps({"result": {"tokens": 1}, "audio": False}), flush=True); continue
    kind = m["generate"]["caption"]
    if kind == "die": sys.exit(3)
    if kind == "wait": continue
    if kind == "fail": print(json.dumps({"error": "CUDA out of memory"}), flush=True); continue
    print(json.dumps({"progress": [0.5, "Flash сочиняет музыку…"]}), flush=True)
    np.save(m["out"], np.ones((4, 2), dtype=np.float32))
    print(json.dumps({"result": {"tokens": 7, "options": {}, "metadata": {}}, "audio": True}), flush=True)
"""


class WslTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        marker = self.tmp / "wsl.json"
        marker.write_text(json.dumps({"distro": "Ubuntu-24.04", "home": "/home/u/mysuno-flash"}), "utf-8")
        for target, name, value in ((flash_wsl, "MARKER", marker), (config, "DATA", self.tmp),
                                    (flash_wsl, "linux_path", str)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def host(self, code=HOST):
        real = subprocess.Popen
        with mock.patch.object(flash_wsl.subprocess, "Popen", lambda command, **kw: real([sys.executable, "-X", "utf8", "-c", code], **kw)):
            client = flash_wsl.FlashWsl()
        self.addCleanup(client.close)
        return client

    def run_song(self, client, caption, cancelled=None, progress=lambda *_: None):
        return client.generate({"caption": caption}, self.tmp / "out", cancelled=cancelled or threading.Event(), progress=progress)

    def test_song_and_error_keep_the_host(self):
        client, seen = self.host(), []
        client.wait_ready()
        with self.assertRaisesRegex(RuntimeError, "out of memory") as caught:
            self.run_song(client, "fail")
        self.assertNotIsInstance(caught.exception, flash_wsl.HostDied)
        result = self.run_song(client, "ok", progress=lambda *a: seen.append(a))
        self.assertEqual((result["audio"].shape, result["tokens"], seen), ((4, 2), 7, [(0.5, "Flash сочиняет музыку…")]))
        self.assertTrue(client.alive())

    def test_cancel(self):
        client, cancelled = self.host(), threading.Event()
        client.wait_ready()
        cancelled.set()
        self.assertIsNone(self.run_song(client, "wait", cancelled)["audio"])

    def test_death_is_reported(self):
        client = self.host()
        client.wait_ready()
        with self.assertRaises(flash_wsl.HostDied):
            self.run_song(client, "die")
        with self.assertRaises(flash_wsl.HostDied):
            self.host("raise SystemExit('нет CUDA')").wait_ready()

    def test_plan_follows_setting_and_marker(self):
        settings = config.DEFAULT_SETTINGS
        with cuda(), mock.patch.object(flash_wsl.shutil, "which", return_value="wsl.exe"):
            self.assertEqual(engine.resolve_plan(settings)["backend"], "vllm")
            self.assertEqual(engine.resolve_plan({**settings, "flash_engine": "windows"})["flash_engine"], "windows")
            flash_wsl.MARKER.write_text("испорчено", "utf-8")
            self.assertEqual(engine.resolve_plan(settings)["flash_engine"], "windows")

    def test_failed_start_falls_back_to_windows(self):
        plan = {"flash_engine": "wsl", "offload": True, "flash_loops": 2, "backend": "vllm"}
        with mock.patch.object(flash_wsl, "FlashWsl", side_effect=flash_wsl.HostDied("нет CUDA")), \
                mock.patch.object(flash, "installed", return_value=True), mock.patch.object(flash, "Flash") as windows:
            engine.Engine()._load(plan, lambda *_: None)
        windows.assert_called_once_with(low_vram=True, loops=2)
        self.assertEqual((plan["flash_engine"], plan["backend"], plan["flash_note"]), ("windows", "cuda-graph", "нет CUDA"))

    def test_dead_host_repeats_the_song_but_not_after_cancel(self):
        eng = engine.Engine()
        with mock.patch.object(eng, "_generate", side_effect=[flash_wsl.HostDied("x"), {"track": 1}]) as run:
            self.assertEqual(eng.generate({}, {}, lambda *_: None, self.tmp), {"track": 1})
            self.assertEqual(run.call_count, 2)

        def cancelled(*_, **__):
            eng.request_cancel()
            raise flash_wsl.HostDied("x")
        with mock.patch.object(eng, "_generate", side_effect=cancelled) as run, self.assertRaises(engine.Cancelled):
            eng.generate({}, {}, lambda *_: None, self.tmp)
        self.assertEqual(run.call_count, 1)


class LinuxPathTest(unittest.TestCase):
    def test_linux_path(self):
        self.assertEqual(flash_wsl.linux_path("C:\\My Suno\\data"), "/mnt/c/My Suno/data")
        with self.assertRaises(ValueError):
            flash_wsl.linux_path("\\\\server\\share")


class FakeFlash:
    """Вместо модели: отдаёт заготовленные песни и запоминает, о чём её просили."""

    def __init__(self, *sounds):
        self.sounds, self.asked = list(sounds), []

    def generate(self, options, out_dir, *, cancelled, progress):
        self.asked.append(options)
        audio = self.sounds.pop(0) if len(self.sounds) > 1 else self.sounds[0]
        return {"audio": audio, "metadata": {"bpm": 100, "duration": 5}, "options": dict(options), "cut": False, "natural": 5.0}

    def close(self):
        pass


def tone(seconds=5):
    t = np.arange(48000 * seconds) / 48000
    fade = np.clip((seconds - t) / 2, 0, 1)
    return np.stack([0.2 * fade * np.sin(2 * np.pi * f * t) for f in (220, 330)], axis=1).astype(np.float32)


class GenerateTest(unittest.TestCase):
    def run_song(self, model, **req):
        eng = engine.Engine()
        eng.flash, eng.plan = model, {"flash_loops": 2, "flash_engine": "windows"}
        settings = {**config.DEFAULT_SETTINGS, "translate": False}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(eng, "ensure_loaded"), \
                mock.patch.object(flash, "save", side_effect=lambda audio, path: path.write_bytes(b"x")):
            return eng.generate({"prompt": "rain", **req}, settings, lambda *_: None, Path(tmp) / "job")

    def test_song_repeats_the_chosen_seed(self):
        model = FakeFlash(tone())
        result = self.run_song(model, seed=2**32 - 1, format="wav")
        self.assertEqual((result["track"]["seed"], Path(result["track"]["path"]).name), (2**32 - 1, "track.wav"))
        self.assertEqual((model.asked[0]["lyrics"], model.asked[0]["caption"]), ("[Instrumental]", "rain, instrumental"))
        self.assertEqual(result["track"]["generation"]["ace"]["duration_natural"], 5.0)
        json.dumps(result)

    def test_score_is_kept_with_the_song(self):
        model = FakeFlash(tone())
        self.assertNotIn("score", self.run_song(model)["track"]["generation"])
        plain = model.generate
        model.generate = lambda *a, **k: {**plain(*a, **k), "score": "X:1\nK:Dm\nD4|"}
        result = self.run_song(model, flash_score=True)
        self.assertTrue(model.asked[-1]["abc"])
        self.assertEqual(result["track"]["generation"]["score"], "X:1\nK:Dm\nD4|")

    def test_given_score_rules_the_song(self):
        """Длина — по нотам, темп и тональность формы не мешают, без слов мелодию голоса играют инструменты."""
        notes = "X:1\nM:4/4\nL:1/4\nQ:1/4=60\nV: Vocal\nV: Ins\nK:C\nV: Vocal\n\"C\"CDEF|GABc|\nV: Ins\nZ2|"
        model = FakeFlash(tone())
        self.run_song(model, score=notes, bpm=90, keyscale="D minor", timesignature="3", duration=200)
        asked = model.asked[0]
        self.assertEqual((asked["target"], asked["abc"], asked["bpm"], asked["keyscale"], asked["timesignature"]), (8, True, None, None, None))
        self.assertIn('V: Vocal\n"C"zzzz|zzzz|\nV: Ins\nCDEF|GABc|', asked["score"])
        result = self.run_song(model, score=notes, lyrics="Дождь стучит по крыше", duration_mode="exact", duration=30)
        self.assertEqual((model.asked[1]["score"], model.asked[1]["duration"]), (notes, 30))
        self.assertNotIn("target", model.asked[1])
        self.assertNotIn("score", result["track"]["generation"]["ace"])

    def test_noise_is_rendered_again_with_the_new_seed(self):
        noise = np.random.default_rng(0).normal(0, .2, (48000 * 5, 2)).astype(np.float32)
        model = FakeFlash(noise, tone())
        result = self.run_song(model)
        self.assertEqual((len(model.asked), result["stages"]["noise_retries"]), (2, 1))
        self.assertEqual(result["track"]["seed"], model.asked[1]["seed"])
        for req in ({"seed": 5}, {"guard": False}):   # выбранный seed не трогаем
            self.assertEqual(self.run_song(FakeFlash(noise), **req)["stages"]["noise_retries"], 0)

    def test_out_of_memory_is_repeated_once_in_safe_mode(self):
        eng = engine.Engine()
        with mock.patch.object(eng, "_generate", side_effect=[RuntimeError("CUDA out of memory"), {"track": 1}]):
            self.assertEqual(eng.generate({}, {}, lambda *_: None, Path(".")), {"track": 1})
        self.assertTrue(eng._safe_mode)


class HelpersTest(unittest.TestCase):
    def test_key_name(self):
        self.assertEqual(flash.key_name("Bb minor"), "B♭ minor")
        self.assertEqual(flash.key_name("F# major"), "F# major")
        self.assertEqual(flash.key_name("C major"), "C major")
        self.assertIsNone(flash.key_name(""))

    def test_sampler_follows_steps(self):
        self.assertEqual([flash.sampler(s) for s in (None, 16, 30, 31, 100)],
                         ["midpoint", "midpoint", "midpoint", "ab3", "ab3"])

    @unittest.skipUnless(flash.installed(), "Flash не установлена")
    def test_save_works_without_local_models(self):
        """С движком WSL2 flash.Flash в процессе сервера не создаётся, а сохраняет песню всё равно он."""
        code = ("import sys, numpy as np; from pathlib import Path; from mysuno import flash; "
                "flash.save(np.random.default_rng(0).uniform(-.1, .1, (48000, 2)).astype('float32'), Path(sys.argv[1]))")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.flac"
            subprocess.run([sys.executable, "-c", code, str(path)], check=True, cwd=config.ROOT)
            self.assertGreater(path.stat().st_size, 1000)

    def test_visible_length_covers_position_and_warmup(self):
        for position in (1, 260, 2043, 2044, 2045, 15000, 24570):
            length = flash_lm.visible_length(position, 24576)
            self.assertGreaterEqual(length, min(position + 4, 24576))
            self.assertLessEqual(length, 24576)
            self.assertLess(length - position - 4, flash_lm.VISIBLE_STEP)


if __name__ == "__main__":
    unittest.main()
