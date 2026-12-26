r"""Слушается ли модель регистра голоса: .venv\Scripts\python.exe scripts\flash_voice_lab.py [--seeds 1,2,3] [--ways old,caption,tags,both,oldtags]

Модели сервера выгрузить! Одна и та же песня поётся без сопровождения (иначе высоту голоса не измерить) с разными
указаниями регистра; измеряется медиана основного тона голоса, Гц. Мужской бас ~80–130, баритон ~110–175, тенор ~150–260.
Звук: data/lab/flash_voice/<имя>.flac.
"""
import argparse
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from mysuno import config, flash_wsl  # noqa: E402

OUT = config.DATA / "lab" / "flash_voice"
SONG = "a cappella, solo voice only, no instruments, slow folk ballad"
LYRICS = ("[Verse 1{0}]\nНад рекой плывёт туман,\nГаснут в окнах огоньки.\nСтарый клён хранит роман\nНа скамейке у реки.\n\n"
          "[Chorus{0}]\nПодожди, не уходи,\nКостёр ещё не догорел.\nПодожди, не уходи,\nЯ сказать тебе не посмел.")
# регистр → (как было в описании, новое описание, тег раздела)
REGISTERS = {
    "none": ("", "", ""),
    "bass": ("very deep bass voice", "deep low male vocals, low-pitched bass-baritone", "Deep Low Male Vocal"),
    "baritone": ("rich low baritone voice", "warm male baritone vocals", "Male Baritone"),
    "tenor": ("high tenor voice", "high-pitched male tenor vocals", "High Male Tenor"),
}


def pitch(audio: np.ndarray, sr: int) -> list[float]:
    """Основной тон по кадрам 64 мс (автокорреляция): только звучащие и явно тональные кадры."""
    mono = audio.mean(1)
    size, hop = int(0.064 * sr), int(0.032 * sr)
    frames = np.stack([mono[i:i + size] for i in range(0, len(mono) - size, hop)]) * np.hanning(size)
    power = np.fft.irfft(np.abs(np.fft.rfft(frames, 2 * size)) ** 2)[:, :size]
    window = np.fft.irfft(np.abs(np.fft.rfft(np.hanning(size), 2 * size)) ** 2)[:size]
    lo, hi = int(sr / 600), int(sr / 65)
    ac = (power / (power[:, :1] + 1e-9) / (window / window[0]))[:, lo:hi]
    loud = power[:, 0] > np.percentile(power[:, 0], 95) * 0.02
    out = []
    for row in ac[loud]:
        top = row.max()
        if top > 0.8:   # самый короткий период среди почти лучших — иначе октава ниже
            peaks = np.flatnonzero((row[1:-1] >= row[:-2]) & (row[1:-1] >= row[2:]) & (row[1:-1] > 0.92 * top)) + 1
            if len(peaks):
                out.append(sr / (lo + peaks[0]))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--ways", default="old,caption,tags,both")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    jobs = [("none", "-", s) for s in args.seeds.split(",")]
    jobs += [(r, w, s) for r in ("bass", "tenor") for w in args.ways.split(",") for s in args.seeds.split(",")]
    client = flash_wsl.FlashWsl()
    rows: dict[str, list[float]] = {}
    try:
        client.wait_ready()
        for register, way, seed in jobs:
            old, new, tag = REGISTERS[register]
            words = old if way in ("old", "oldtags") else new if way in ("caption", "both") else ""
            caption = ", ".join(x for x in ("male vocals, male singer", words, SONG) if x)
            lyrics = LYRICS.format(f" - {tag}" if way in ("tags", "both", "oldtags") else "")
            name = f"{register}__{way}__s{seed}"
            r = client.generate({"caption": caption, "lyrics": lyrics, "abc": False, "duration": 40, "seed": int(seed)},
                                OUT / "tmp", cancelled=threading.Event(), progress=lambda *_: None)
            sf.write(OUT / f"{name}.flac", r["audio"].clip(-1, 1), 48000)
            f0 = pitch(r["audio"], 48000)
            median = float(np.median(f0)) if f0 else 0.0
            rows.setdefault(f"{register} {way}", []).append(median)
            print(name, f"{median:.0f} Гц", f"кадров {len(f0)}", flush=True)
    finally:
        client.close()
    for key, values in rows.items():
        print(f"{key:18} {np.mean(values):5.0f} Гц  {[round(v) for v in values]}", flush=True)
    (OUT / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
    print("LAB DONE", flush=True)


if __name__ == "__main__":
    main()
