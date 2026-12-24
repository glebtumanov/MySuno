"""ACE Music V1 Flash: выбор плана, маршрутизация и вспомогательные функции (без GPU и без весов)."""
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

from mysuno import audio, config, engine, flash, flash_lm, flash_wsl


class PlanTest(unittest.TestCase):
    def settings(self, **over):
        return {**config.DEFAULT_SETTINGS, "dit_model": flash.MODEL, "device": "cuda", "flash_engine": "windows", **over}

    def test_plan(self):
        with mock.patch("torch.cuda.is_available", return_value=True):
            plan = engine.resolve_plan(self.settings(fast_lm=True))
            self.assertEqual((plan["dit"], plan["backend"], plan["offload"]), (flash.MODEL, "cuda-graph", True))
            self.assertFalse(engine.resolve_plan(self.settings(offload="off"))["offload"])
            self.assertTrue(engine.resolve_plan(self.settings(offload="off"), safe=True)["offload"])
            self.assertEqual(engine.resolve_plan(self.settings(fast_lm=False))["backend"], "transformers")

    def test_loops_are_part_of_the_plan(self):
        """Другое число проходов — другой план, то есть перезапуск процессов Flash."""
        with mock.patch("torch.cuda.is_available", return_value=True):
            self.assertEqual(engine.resolve_plan(self.settings())["flash_loops"], 2)
            self.assertEqual(engine.resolve_plan(self.settings(flash_loops=3))["flash_loops"], 3)
            self.assertNotIn("flash_loops", engine.resolve_plan(self.settings(dit_model="acestep-v15-turbo")))

    def test_loops_reach_the_worker(self):
        with mock.patch.dict(os.environ), mock.patch.object(sys, "path", list(sys.path)):
            flash._setup_environment(True, 3)
            self.assertEqual(os.environ["ACEMUSIC_LOOP_DEPTH"], "3")

    def test_loops_setting_is_validated(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "SETTINGS_FILE", Path(tmp) / "s.json"):
            self.assertEqual(config.update_settings({"flash_loops": "3"})["flash_loops"], 3)
            for bad in (0, 4, "много"):
                with self.assertRaises(ValueError):
                    config.update_settings({"flash_loops": bad})
            self.assertEqual(config.load_settings()["flash_loops"], 3)

    def test_cpu_is_refused(self):
        with self.assertRaises(engine.EngineError):
            engine.resolve_plan(self.settings(device="cpu"))

    def test_missing_install_names_the_command(self):
        with mock.patch.object(flash, "installed", return_value=False), self.assertRaisesRegex(engine.EngineError, "-Flash"):
            engine.AceEngine()._download({"dit": flash.MODEL}, lambda *_: None)

    def test_setting_is_accepted(self):
        self.assertIn(flash.MODEL, config.DIT_MODELS)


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
        settings = {**config.DEFAULT_SETTINGS, "dit_model": flash.MODEL, "device": "cuda"}
        with mock.patch("torch.cuda.is_available", return_value=True), \
                mock.patch.object(flash_wsl.shutil, "which", return_value="wsl.exe"):
            self.assertEqual(engine.resolve_plan(settings)["backend"], "vllm")
            self.assertEqual(engine.resolve_plan({**settings, "flash_engine": "windows"})["flash_engine"], "windows")
            flash_wsl.MARKER.write_text("испорчено", "utf-8")
            self.assertEqual(engine.resolve_plan(settings)["flash_engine"], "windows")

    def test_failed_start_falls_back_to_windows(self):
        eng = engine.AceEngine()
        plan = {"flash_engine": "wsl", "offload": True, "flash_loops": 2, "fast_lm": True, "backend": "vllm"}
        with mock.patch.object(flash_wsl, "FlashWsl", side_effect=flash_wsl.HostDied("нет CUDA")), \
                mock.patch.object(flash, "Flash") as windows:
            eng._load_flash(plan, lambda *_: None)
        windows.assert_called_once_with(fast_lm=True, low_vram=True, loops=2)
        self.assertEqual((plan["flash_engine"], plan["backend"], plan["flash_note"]), ("windows", "cuda-graph", "нет CUDA"))

    def test_dead_host_repeats_the_song_but_not_after_cancel(self):
        eng = engine.AceEngine()
        with mock.patch.object(eng, "_dispatch", side_effect=[flash_wsl.HostDied("x"), {"tracks": []}]) as run:
            self.assertEqual(eng.generate({}, {}, lambda *_: None, self.tmp), {"tracks": []})
            self.assertEqual(run.call_count, 2)

        def cancelled(*_, **__):
            eng.request_cancel()
            raise flash_wsl.HostDied("x")
        with mock.patch.object(eng, "_dispatch", side_effect=cancelled) as run, self.assertRaises(engine.Cancelled):
            eng.generate({}, {}, lambda *_: None, self.tmp)
        self.assertEqual(run.call_count, 1)


class LinuxPathTest(unittest.TestCase):
    def test_linux_path(self):
        self.assertEqual(flash_wsl.linux_path("C:\\My Suno\\data"), "/mnt/c/My Suno/data")
        with self.assertRaises(ValueError):
            flash_wsl.linux_path("\\\\server\\share")


class DispatchTest(unittest.TestCase):
    def dispatch(self, req, dit):
        eng = engine.AceEngine()
        with mock.patch.object(eng, "_generate_cover") as cover, mock.patch.object(eng, "_generate_flash") as fl, \
                mock.patch.object(eng, "_generate") as ace:
            eng._dispatch(req, {"dit_model": dit}, lambda *_: None, Path("."), False)
        return cover, fl, ace

    def test_song_goes_to_flash(self):
        cover, fl, ace = self.dispatch({}, flash.MODEL)
        self.assertTrue(fl.called and not cover.called and not ace.called)

    def test_cover_falls_back_to_ace_step(self):
        cover, fl, _ = self.dispatch({"task": "cover"}, flash.MODEL)
        self.assertFalse(fl.called)
        self.assertEqual(cover.call_args.args[1]["dit_model"], engine.COVER_FALLBACK)

    def test_ace_step_is_untouched(self):
        cover, fl, ace = self.dispatch({}, "acestep-v15-turbo")
        self.assertTrue(ace.called and not fl.called and not cover.called)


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


class SoundfileTest(unittest.TestCase):
    def test_roundtrip_keeps_format(self):
        import soundfile as sf
        import torch

        x = torch.from_numpy(np.random.default_rng(0).uniform(-0.5, 0.5, (2, 4800)).astype(np.float32))
        with tempfile.TemporaryDirectory() as tmp:
            for name, subtype in (("a.flac", "PCM_16"), ("a.wav", "FLOAT")):
                path = Path(tmp) / name
                audio._torchaudio_save(path, x, 48000, channels_first=True, backend="soundfile")
                self.assertEqual(sf.info(str(path)).subtype, subtype)
                back, sr = audio._torchaudio_load(path)
                self.assertEqual((sr, tuple(back.shape)), (48000, (2, 4800)))
                self.assertLess(float((back - x).abs().max()), 1e-4)


if __name__ == "__main__":
    unittest.main()
