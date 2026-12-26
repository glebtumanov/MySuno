r"""Солвер и число шагов DiT: .venv\Scripts\python.exe scripts\flash_solver_lab.py [--prompts pop_f,jazz] [--duration 30]

Сервер остановить! LM сочиняет песню один раз, а DiT рендерит одни и те же токены из одного и того же шума разными
способами, поэтому варианты отличаются только солвером. Точность — расхождение с почти точным решением (midpoint, 100
шагов = 200 вызовов модели); строка other_seed показывает для масштаба, как далеко отстоит другой дубль той же песни.

Файлы: data/lab/flash_solver/<промпт>__<вариант>.flac и results.json.
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from mysuno import config, flash, presets, translate  # noqa: E402

OUT = config.DATA / "lab" / "flash_solver"
LY_POP = """[Verse 1]
Осень стучится в окно
Тихо, как старый друг
Город укрыт серым сном
Дождь рисует круг

[Chorus]
Я помню твои глаза
Тёплые, как свет
Пусть уходит осень прочь
Только твой след"""
LY_ROCK = """[Verse 1]
Дорога летит вперёд
Ветер в лицо стучит
Мотор поёт свою песню
Сердце в груди горит

[Chorus]
Мы не вернёмся назад
Небо над нами огонь
Мы выбираем свободу
Громче, громче, вперёд"""
PROMPTS = {
    "pop_f": dict(genres=["pop", "ballad"], vocal="female", prompt="лирическая песня про осенний дождь, пианино и струнные", lyrics=LY_POP),
    "rock_m": dict(genres=["rock"], vocal="male", prompt="энергичная песня про дорогу и свободу, гитарный драйв", lyrics=LY_ROCK),
    "jazz": dict(genres=["jazz"], vocal="none", prompt="вечерний джаз, фортепиано, контрабас, щёточные барабаны"),
    "techno": dict(genres=["techno"], vocal="none", prompt="гипнотический клубный трек, глубокий бас, плавное нарастание"),
    "cine": dict(genres=["cinematic"], vocal="none", prompt="эпическая оркестровая тема, струнные и медные, нарастающее напряжение"),
}
REFERENCE = "mid100"
# имя → (солвер, шаги, сдвиг seed)
VARIANTS = {
    REFERENCE: ("midpoint", 100, 0),   # 200 вызовов модели
    "ab3_100": ("ab3", 100, 0),        # 101
    "mid16": ("midpoint", 16, 0),      # 32 — по умолчанию
    "ab3_31": ("ab3", 31, 0),          # 32
    "mid8": ("midpoint", 8, 0),        # 16
    "ab3_15": ("ab3", 15, 0),          # 16
    "other_seed": ("midpoint", 16, 1),
}


def snr(x: np.ndarray, ref: np.ndarray) -> float:
    return float(10 * np.log10((ref ** 2).sum() / max(((x - ref) ** 2).sum(), 1e-12)))


def log_mel(audio: np.ndarray) -> np.ndarray:
    from mysuno.quality import _mel_filter

    n = 2048
    mono = audio.mean(1)
    frames = np.lib.stride_tricks.sliding_window_view(mono, n)[::1024] * np.hanning(n)
    power = np.abs(np.fft.rfft(frames)) ** 2
    mel = power @ np.asarray(_mel_filter(n // 2 + 1, 48000)).reshape(-1, n // 2 + 1).T
    return 10 * np.log10(np.maximum(mel, mel.max() * 1e-7))   # пол −70 дБ: тишина не должна решать


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompts", default="pop_f,rock_m,jazz,techno,cine")
    ap.add_argument("--duration", type=float, default=30)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    fl = flash.Flash(low_vram=True)
    from acemusic.options import validate_options
    from acemusic.session import Session

    rows, tmp = [], config.TMP_DIR / "flash-solver-lab"
    try:
        fl.wait_ready()
        for name in args.prompts.split(","):
            p = PROMPTS[name]
            caption = presets.build_caption(p["genres"], [], p["vocal"], translate.ru_to_en(p["prompt"]), limit=flash.MAX_TEXT)
            work = tmp / name
            work.mkdir(parents=True, exist_ok=True)
            session = Session(work, validate_options({
                "caption": caption, "lyrics": p.get("lyrics") or "[Instrumental]", "duration": args.duration, "abc": False,
                "seed": 1, "steps": 1, "music": True, "fixed_window": True}))
            fl.pipeline.run(session)
            if session.status != "complete":
                raise RuntimeError(f"{name}: {session.events[-3:]}")
            state = session.state
            ref_path, latent, pcm = (str(work / f) for f in ("lab_ref.npy", "lab_latent.npy", "lab_pcm.npy"))
            np.save(ref_path, np.empty((0, 128), np.float32))
            best = {}
            for variant, (sampler, steps, shift) in VARIANTS.items():
                seed = session.options["seed"] + shift
                t = time.time()
                dit = fl.pipeline.call_audio("dit", dict(
                    music_tokens=state["music_tokens"], condition=state["condition"], seed=seed, reference=ref_path, redo=0,
                    out=latent, sampler=sampler, steps=steps, cfg_scale=1.0, full_context=True))
                dit_s = time.time() - t
                fl.pipeline.call_audio("decoder", dict(latent=latent, seed=seed, out=pcm))
                lat, audio = np.load(latent).astype(np.float32), np.load(pcm).astype(np.float32)
                flash.save(audio, OUT / f"{name}__{variant}.flac")
                mel = log_mel(audio)
                if variant == REFERENCE:
                    best = {"lat": lat, "mel": mel}
                row = {"prompt": name, "variant": variant, "nfe": dit["nfe"], "dit_s": round(dit_s, 2),
                       "latent_snr_db": None if variant == REFERENCE else round(snr(lat, best["lat"]), 1),
                       "mel_diff_db": round(float(np.abs(mel - best["mel"]).mean()), 2)}
                rows.append(row)
                print(json.dumps(row), flush=True)
    finally:
        fl.close()
        shutil.rmtree(tmp, ignore_errors=True)
    (OUT / "results.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"\n{'вариант':12}{'вызовов':>8}{'DiT, с':>9}{'SNR латента, дБ':>17}{'спектр, дБ':>12}")
    for variant in VARIANTS:
        r = [x for x in rows if x["variant"] == variant]
        s = [x["latent_snr_db"] for x in r if x["latent_snr_db"] is not None]
        print(f"{variant:12}{r[0]['nfe']:8}{np.mean([x['dit_s'] for x in r]):9.1f}"
              f"{(f'{np.mean(s):.1f}' if s else '—'):>17}{np.mean([x['mel_diff_db'] for x in r]):12.2f}")
    sf.info(str(OUT / f"{rows[0]['prompt']}__{REFERENCE}.flac"))


if __name__ == "__main__":
    main()
