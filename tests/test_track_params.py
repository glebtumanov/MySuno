"""Сохранение параметров генерации с треком (без GPU): python -m unittest discover -s tests -t ."""
import json
import unittest
from pathlib import Path

import numpy as np

from mysuno import jobs, metadata
from mysuno.engine import _jsonable


class JsonableTest(unittest.TestCase):
    def test_drops_non_json(self):
        params = {"seed": np.int64(42), "shift": np.float32(3.0), "tensor": object(), "timesteps": [np.float64(0.5), 0.25],
                  "path": Path("x.wav"), "nested": {"bpm": 120, "obj": object()}}
        out = _jsonable(params)
        self.assertEqual(out, {"seed": 42, "shift": 3.0, "timesteps": [0.5, 0.25], "path": "x.wav",
                               "nested": {"bpm": 120}})
        json.dumps(out)


class TrackMetaTest(unittest.TestCase):
    def test_record_has_everything_to_repeat_the_song(self):
        req = {"prompt": "дождь", "genres": ["rock"], "bpm": None, "folder": "Рок"}
        track = {"duration": 61.5, "seed": 7, "generation": {"ace": {"inference_steps": 16, "bpm": 98, "keyscale": "A minor"}}}
        result = {"caption": "rock, rain", "description_en": "rain", "lyrics": "[Instrumental]", "gen_seconds": 20.0,
                  "plan": {"dit": "ace-music-v1-flash"}, "stages": {"total": 20.0}, "ranked": True}
        meta = jobs._track_meta(req, result, track, 1, 4)
        self.assertTrue(metadata.valid_id(meta["id"]))
        self.assertEqual((meta["model"], meta["genres"], meta["bpm"], meta["keyscale"], meta["seed"], meta["summary"]),
                         ("ace-music-v1-flash", ["Rock"], 98, "A minor", 7, "шагов 16"))
        self.assertEqual((meta["params"]["request"], meta["params"]["batch_size"], meta["params"]["ranked"]), (req, 4, True))


if __name__ == "__main__":
    unittest.main()
