"""ACE Music V1 Flash: выбор плана, маршрутизация и вспомогательные функции (без GPU и без весов)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from mysuno import audio, config, engine, flash, flash_lm


class PlanTest(unittest.TestCase):
    def settings(self, **over):
        return {**config.DEFAULT_SETTINGS, "dit_model": flash.MODEL, "device": "cuda", **over}

    def test_plan(self):
        with mock.patch("torch.cuda.is_available", return_value=True):
            plan = engine.resolve_plan(self.settings(fast_lm=True))
            self.assertEqual((plan["dit"], plan["backend"], plan["offload"]), (flash.MODEL, "cuda-graph", True))
            self.assertFalse(engine.resolve_plan(self.settings(offload="off"))["offload"])
            self.assertTrue(engine.resolve_plan(self.settings(offload="off"), safe=True)["offload"])
            self.assertEqual(engine.resolve_plan(self.settings(fast_lm=False))["backend"], "transformers")

    def test_cpu_is_refused(self):
        with self.assertRaises(engine.EngineError):
            engine.resolve_plan(self.settings(device="cpu"))

    def test_missing_install_names_the_command(self):
        with mock.patch.object(flash, "installed", return_value=False), self.assertRaisesRegex(engine.EngineError, "-Flash"):
            engine.AceEngine()._download({"dit": flash.MODEL}, lambda *_: None)

    def test_setting_is_accepted(self):
        self.assertIn(flash.MODEL, config.DIT_MODELS)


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
