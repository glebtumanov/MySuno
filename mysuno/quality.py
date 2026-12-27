"""Проверка готового звука: эвристики шума и расшифровка вокала (Whisper).

Эвристики: `noise_ratio` — доля окон с высокой спектральной флэтностью («каша из шума»), `static` — доля почти
неизменных соседних окон (зацикленный дрон).
"""
from __future__ import annotations

import re
import threading

import numpy as np
from loguru import logger

WINDOW_S = 10.0
_lock = threading.Lock()


def release() -> None:
    """Выгружает Whisper и освобождает видеопамять."""
    global _whisper, _whisper_device
    with _lock:
        if _whisper is None:
            return
        _whisper = _whisper_device = None
    import torch

    try:
        torch.cuda.empty_cache()
    except RuntimeError as exc:   # контекст CUDA повреждён: понятную ошибку покажет движок
        logger.warning("Видеопамять Whisper не освобождена: {}", exc)


# ---------------------------------------------------------------- эвристики
def _mel_filter(n_freq: int, sr: int, n_mels: int = 48, fmin: float = 60.0, fmax: float = 16000.0) -> np.ndarray:
    def hz2mel(f):
        return 2595 * np.log10(1 + f / 700)

    def mel2hz(m):
        return 700 * (10 ** (m / 2595) - 1)

    pts = mel2hz(np.linspace(hz2mel(fmin), hz2mel(fmax), n_mels + 2))
    freqs = np.linspace(0, sr / 2, n_freq)
    fb = np.zeros((n_mels, n_freq), dtype=np.float32)
    for i in range(n_mels):
        lo, mid, hi = pts[i], pts[i + 1], pts[i + 2]
        fb[i] = np.clip(np.minimum((freqs - lo) / (mid - lo + 1e-9), (hi - freqs) / (hi - mid + 1e-9)), 0, None)
    return fb


def spectral_stats(mono: np.ndarray, sr: int, window_s: float = WINDOW_S) -> dict[str, float]:
    """Флэтность по окнам (белый шум ≈ 0.5–1, музыка ≈ 0.001–0.05) и «статичность» соседних окон."""
    n_fft, hop = 2048, 1024
    if len(mono) < n_fft * 4:
        return {"flat_median": 0.0, "noise_ratio": 0.0, "static": 0.0}
    win = np.hanning(n_fft).astype(np.float32)
    n = 1 + (len(mono) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(n)[:, None]
    spec = np.abs(np.fft.rfft(mono[idx] * win, axis=1)) ** 2 + 1e-12
    freqs = np.fft.rfftfreq(n_fft, 1 / sr)
    band = (freqs >= 100) & (freqs <= 16000)
    s = spec[:, band]
    flat = np.exp(np.log(s).mean(1)) / s.mean(1)
    per = max(1, int(window_s * sr / hop))
    starts = [i for i in range(0, len(flat), per) if len(flat) - i >= per // 2]     # хвостовой огрызок < полокна не берём
    wins = [float(np.median(flat[i:i + per])) for i in starts] or [float(np.median(flat))]
    # статичность: косинусная близость усреднённых лог-мел-спектров соседних окон
    mel = np.log(spec @ _mel_filter(spec.shape[1], sr).T + 1e-9)
    vecs = np.stack([mel[i:i + per].mean(0) for i in starts]) if len(starts) > 1 else None
    static = 0.0
    if vecs is not None:
        vecs = vecs - vecs.mean(1, keepdims=True)
        v = vecs / (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9)
        sims = (v[:-1] * v[1:]).sum(1)
        static = float(np.mean(sims > 0.995))
    return {"flat_median": float(np.median(wins)), "noise_ratio": float(np.mean([w > 0.15 for w in wins])), "static": static}


# ---------------------------------------------------------------- расшифровка вокала (Whisper)
WHISPER_ID = "openai/whisper-large-v3-turbo"
_whisper = None
_whisper_device = None


def _get_whisper(device: str):
    global _whisper, _whisper_device
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor

    want = "cuda" if device == "cuda" and torch.cuda.is_available() else "cpu"
    with _lock:
        if _whisper is None:
            proc = WhisperProcessor.from_pretrained(WHISPER_ID)
            model = WhisperForConditionalGeneration.from_pretrained(WHISPER_ID, dtype=torch.float32).eval()
            _whisper = (proc, model)
        if _whisper_device != want:
            _whisper[1].to(want).to(torch.float16 if want == "cuda" else torch.float32)
            _whisper_device = want
        return _whisper[0], _whisper[1], want


def whisper_ready() -> bool:
    """Скачан ли Whisper: ради необязательной проверки 1.5 ГБ не загружаем."""
    from huggingface_hub import try_to_load_from_cache

    return isinstance(try_to_load_from_cache(WHISPER_ID, "model.safetensors"), str)


def heard(audio: np.ndarray, sr: int, device: str = "cuda", language: str | None = "ru") -> list[tuple[str, float]]:
    """Все спетые слова песни с их временем, с. Whisper даёт время фраз, внутри фразы слова расставляются равномерно."""
    import torch
    import torchaudio

    mono = torchaudio.functional.resample(torch.from_numpy(np.asarray(audio, dtype=np.float32).mean(1)), sr, 16000).numpy()
    proc, model, dev = _get_whisper(device)
    chunk, out = 30 * 16000, []
    pieces = [(i, mono[i:i + chunk]) for i in range(0, len(mono), chunk) if len(mono) - i > 16000]
    for k in range(0, len(pieces), 4):
        group = pieces[k:k + 4]
        feats = proc([p for _, p in group], sampling_rate=16000, return_tensors="pt")["input_features"].to(dev, dtype=model.dtype)
        with torch.inference_mode():
            ids = model.generate(input_features=feats, language=language, task="transcribe", return_timestamps=True)
        for (at, piece), row in zip(group, ids):
            length = len(piece) / 16000
            for phrase in proc.tokenizer.decode(row, output_offsets=True)["offsets"]:
                if _NOT_SUNG.search(phrase["text"]):
                    continue
                begin, end = phrase["timestamp"]
                end = length if end is None else min(end, length)
                spoken = _words(phrase["text"])
                out += [(w, round(at / 16000 + begin + (end - begin) * n / len(spoken), 2)) for n, w in enumerate(spoken)]
    return out


# Чем Whisper заполняет музыку без слов
_NOT_SUNG = re.compile(r"субтитр|dimatorzok|продолжение следует|редактор|корректор", re.IGNORECASE)


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-zа-яё ]", " ", text.lower().replace("ё", "е")).replace("[", " ").split()
