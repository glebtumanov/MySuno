"""Повтор генерации и освобождение видеопамяти (без GPU и моделей): python -m unittest discover -s tests"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from mysuno import engine, quality


class RetryTest(unittest.TestCase):
    def run_engine(self, *results):
        """Результаты _generate по порядку вызовов: (итог или исключение, сколько раз освобождали оценщики к концу)."""
        me = engine.Engine()
        with (tempfile.TemporaryDirectory() as folder, mock.patch.object(me, "unload"), mock.patch.object(quality, "release") as release,
              mock.patch.object(me, "_generate", side_effect=results) as generate):
            try:
                out = me.generate({}, {}, lambda *_: None, Path(folder))
            except Exception as exc:  # noqa: BLE001
                out = exc
            return out, release.call_count, generate.call_count, me

    def test_scorers_are_released_after_success_and_after_retry(self):
        self.assertEqual(self.run_engine({"tracks": []})[:3], ({"tracks": []}, 1, 1))
        out, released, calls, me = self.run_engine(RuntimeError("CUDA out of memory"), {"tracks": [1]})
        self.assertEqual((out, released, calls), ({"tracks": [1]}, 2, 2))   # до повтора и после него
        self.assertTrue(me._safe_mode)

    def test_other_errors_are_not_retried(self):
        out, released, calls, _ = self.run_engine(ValueError("нет"))
        self.assertEqual((str(out), released, calls), ("нет", 1, 1))


class DefectTest(unittest.TestCase):
    def test_failed_check_keeps_the_song(self):
        with mock.patch.object(quality, "spectral_stats", side_effect=MemoryError("Unable to allocate")):
            self.assertIsNone(engine._defect(np.zeros((engine.RATE, 2), np.float32)))


if __name__ == "__main__":
    unittest.main()
