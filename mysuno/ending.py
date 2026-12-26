"""Конец песни: был ли он естественным и как завершить песню, если музыка оборвалась.

Модель может закончить сама (последний аккорд отзвучал — трогать нечего) или оборваться на полной громкости: упёрлась
в предел длины либо поставила точку, не дав звуку затихнуть. Во втором случае хвост плавно уводится в тишину.
"""
from __future__ import annotations

from typing import Any

import numpy as np

FRAME = 0.05            # с: шаг, которым измеряется громкость
TAIL = 1.0              # с: по этому отрезку судим о концовке (последние ~0.3 с декодер Flash гасит сам — им верить нельзя)
QUIET_DB = -20.0        # хвост тише песни на столько — уже отзвучал
LOUD_DB = -9.0          # хвост громче — музыка шла в полную силу, увести её надо дольше
SILENCE_DB = -55.0      # тише — тишина, её лишнее отрезаем
REST = 0.3              # с тишины в самом конце — песня поставила точку сама, даже если последний удар громкий
KEEP_SILENCE = 0.6      # с тишины оставить в конце
MAX_FADE = 7.0          # с: песня упёрлась в предел длины
LOUD_FADE = 5.0         # с: модель закончила сама, но в полную громкость
SHORT_FADE = 2.5        # с: звук уже стихал, но не успел отзвучать
MIN_SONG_SHARE = 0.12   # у коротких песен затухание не длиннее этой доли


def _levels(audio: np.ndarray, sr: int) -> np.ndarray:
    """Громкость кадров по FRAME секунд, дБ относительно громкости звучащей части песни."""
    size = max(1, int(FRAME * sr))
    n = len(audio) // size
    if not n:
        return np.zeros(0)
    # считаем с конца: последний кадр обязан захватить самый край файла
    power = np.square(audio[len(audio) - n * size:].astype(np.float64)).reshape(n, -1).mean(1)
    loud = power[power > power.max() * 1e-4]
    reference = loud.mean() if loud.size else 1.0
    return 10 * np.log10(np.maximum(power / max(reference, 1e-20), 1e-12))


def inspect(audio: np.ndarray, sr: int) -> dict[str, Any]:
    """{"abrupt": оборвана ли музыка, "tail_db": громкость последней секунды, "silence": тишина в конце, с}."""
    levels = _levels(audio, sr)
    if not levels.size or not np.any(audio):
        return {"abrupt": False, "tail_db": None, "silence": 0.0}
    sounding = np.flatnonzero(levels > SILENCE_DB)
    silence = (len(levels) - 1 - sounding[-1]) * FRAME if sounding.size else 0.0
    tail = float(10 * np.log10(np.mean(10 ** (levels[-round(TAIL / FRAME):] / 10))))
    return {"abrupt": bool(tail > QUIET_DB and silence < REST), "tail_db": round(tail, 1), "silence": round(float(silence), 2)}


def fade_seconds(length: float, cut: bool, tail_db: float = 0.0) -> float:
    longest = MAX_FADE if cut else LOUD_FADE if tail_db > LOUD_DB else SHORT_FADE
    return min(longest, length * MIN_SONG_SHARE)


def finish(audio: np.ndarray, sr: int, *, cut: bool = False) -> tuple[np.ndarray, dict[str, Any]]:
    """Возвращает (звук [n, каналы], сведения о концовке). cut — песня упёрлась в предел длины.

    Затухание — половина косинуса по амплитуде: без ступеньки и в начале, и в конце.
    """
    info = {**inspect(audio, sr), "cut": bool(cut), "fade": 0.0}
    if info["silence"] > KEEP_SILENCE:
        audio = audio[:len(audio) - int((info["silence"] - KEEP_SILENCE) * sr)]
    if info["abrupt"]:
        n = int(fade_seconds(len(audio) / sr, cut, info["tail_db"]) * sr)
        if n > 1:
            curve = 0.5 * (1 + np.cos(np.linspace(0, np.pi, n, dtype=np.float32)))
            audio = audio.copy()
            audio[-n:] *= curve[:, None]
            info["fade"] = round(n / sr, 2)
    return audio, info
