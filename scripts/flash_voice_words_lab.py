r"""Слышны ли характеристики голоса: .venv\Scripts\python.exe scripts\flash_voice_words_lab.py [--seeds 1,2,3] [--measure]

Модели сервера выгрузить! Один и тот же текст с одними и теми же seed поётся с разными характеристиками (presets.VOICES): с группой
(как в песне) и без сопровождения (иначе голос не измерить). Звук, замеры и страница для сравнения на слух:
data/lab/voice_words/index.html. --measure — только пересчитать замеры и страницу по готовому звуку.
"""
import argparse
import base64
import html
import io
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from flash_voice_lab import pitch  # noqa: E402
from mysuno import config, flash_wsl, presets, quality, sung  # noqa: E402

OUT = config.DATA / "lab" / "voice_words"
SECONDS = 30
LYRICS = ("[Verse 1]\nEngine burning down the line,\nEvery red light looks like mine.\nGot no brakes and got no shame,\n"
          "Thunder knows me by my name.\n\n[Chorus]\nTurn it up and let it roar,\nKick the hinges off the door!\n"
          "Turn it up and let it roar,\nWe came back to get some more!")
# сопровождение → (подпись, жанры, описание)
BACKING = {
    "band": ("С группой", ["hardrock"], "Bluesy stadium hard rock, two crunchy electric guitars, punchy bass, stomping drums, raw live sound"),
    "solo": ("Только голос", [], "a cappella, solo voice only, no instruments, rock song"),
}
# проба → (подпись, коды голоса, слова не из presets); крик местами, тегами, — flash_scream_tags_lab.py
VOICES = {
    "plain": ("Без характеристик", [], ""),
    "nasal": ("Гнусавый", ["nasal"], ""),
    "scream": ("Крик (новый)", [], "high-pitched screaming rock vocals"),
    "oldscream": ("Крик / гроул (как было раньше)", [], "aggressive screamed and growled vocals"),
    "growl": ("Гроул", ["growl"], ""),
    "acdc": ("Тенор + хриплый + гнусавый + крик", ["tenor", "hoarse", "nasal"],
             "high-pitched screaming rock vocals"),
}
CLAP = {"nasal": "a man singing with a nasal voice", "scream": "a man screaming in a high-pitched rock voice",
        "growl": "deep guttural death metal growling"}
NEUTRAL = "a man singing"


def request(backing: str, voice: str) -> dict:
    _, genres, prompt = BACKING[backing]
    _, codes, words = VOICES[voice]
    prompt = ", ".join(filter(None, [words, prompt]))
    return {"caption": presets.build_caption(genres, [], "male", prompt, codes, limit=2000), "lyrics": LYRICS,
            "abc": False, "duration": SECONDS, "bpm": 120, "language": "en"}


def generate(seeds: list[str]) -> None:
    client = flash_wsl.FlashWsl()
    try:
        client.wait_ready()
        for seed in seeds:
            for backing in BACKING:
                for voice in VOICES:
                    path = OUT / f"{backing}__{voice}__s{seed}.flac"
                    r = client.generate({**request(backing, voice), "seed": int(seed)}, OUT / "tmp",
                                        cancelled=threading.Event(), progress=lambda *_: None)
                    sf.write(path, r["audio"].clip(-1, 1), 48000)
                    print(path.name, f"{len(r['audio']) / 48000:.0f} с", flush=True)
    finally:
        client.close()


def clap_model():
    """CLAP: насколько звук похож на словесное описание. Скачивается при первом запуске (~1.1 ГБ)."""
    from transformers import ClapModel, ClapProcessor

    name = "laion/clap-htsat-unfused"
    return ClapProcessor.from_pretrained(name), ClapModel.from_pretrained(name).eval().to("cuda")


def clap(proc, model, audio: np.ndarray, sr: int) -> dict[str, float]:
    """Насколько звук ближе к описанию характеристики, чем к нейтральному «поёт мужчина» (один проход на все описания)."""
    import torch

    mono = audio.mean(1)
    pieces = [mono[int(i):int(i) + 10 * sr] for i in np.linspace(0, max(len(mono) - 10 * sr, 0), 4)]
    inputs = proc(text=[NEUTRAL, *CLAP.values()], audios=pieces, sampling_rate=sr, return_tensors="pt", padding=True)
    with torch.inference_mode():
        out = model(**inputs.to("cuda"))
    neutral, *near = (out.audio_embeds @ out.text_embeds.T).mean(0).tolist()
    return {f"clap_{k}": v - neutral for k, v in zip(CLAP, near)}


def measure(path: Path, proc, model) -> dict:
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    power = np.abs(np.fft.rfft(audio.mean(1))) ** 2
    freqs = np.fft.rfftfreq(len(audio), 1 / sr)
    f0 = pitch(audio, sr)
    text = [w for line in sung.lines(LYRICS) for w in line]
    return {"f0": float(np.median(f0)) if f0 else 0.0,           # Гц; верно только без сопровождения
            "tonal": len(f0) / (len(audio) / sr / 0.032),        # доля чистого тона: крик и гроул её снижают
            "bright": float(power[(freqs > 2000) & (freqs < 8000)].sum() / power[(freqs > 80) & (freqs < 8000)].sum()),
            "words": len(sung._align(text, [w for w, _ in quality.heard(audio, sr, language="en")])) / len(text),
            **clap(proc, model, audio, sr)}


def embedded(path: Path) -> str:
    """Звук внутри самой страницы (MP3): соседние файлы открывает не всякий просмотрщик."""
    out = io.BytesIO()
    sf.write(out, *sf.read(path, dtype="float32"), format="MP3")
    return "data:audio/mpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def page(rows: dict[str, dict]) -> None:
    seeds = sorted({name.rsplit("__s", 1)[1] for name in rows}, key=int)
    body = ""
    for backing, (label, _, _) in BACKING.items():
        body += f"<h2>{label}</h2><table><tr><th></th>" + "".join(f"<th>Вариант {s}</th>" for s in seeds) + "</tr>"
        for voice, (title, *_) in VOICES.items():
            cells = "".join(f'<td><audio controls preload="none" src="{embedded(OUT / f"{backing}__{voice}__s{s}.flac")}"></audio></td>' for s in seeds)
            body += f"<tr><th>{html.escape(title)}</th>{cells}</tr>"
        body += "</table>"
    (OUT / "index.html").write_text(f"""<!doctype html><html lang="ru"><meta charset="utf-8"><title>Пробы голоса — MySuno</title>
<style>body{{font:15px system-ui,sans-serif;background:#111217;color:#e8e8ee;margin:24px;max-width:1150px}}h2{{margin:28px 0 8px}}
p{{color:#a5a7b4;max-width:70ch}}th{{text-align:left;font-weight:600;padding:6px 14px 6px 0}}td{{padding:4px 10px 4px 0}}audio{{width:260px;height:36px}}</style>
<h1>Пробы голоса</h1><p>Текст, темп и сопровождение одинаковы, меняется только характер голоса. В столбце у всех проб один и тот же seed:
сравнивайте по вертикали с первой строкой. Включённая проба останавливает предыдущую.</p>{body}
<script>document.addEventListener("play",e=>document.querySelectorAll("audio").forEach(a=>a!==e.target&&a.pause()),true)</script></html>""", "utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--measure", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.measure:
        generate(args.seeds.split(","))
    clap_parts = clap_model()
    rows = {p.stem: measure(p, *clap_parts) for p in sorted(OUT.glob("*__s*.flac"))}
    (OUT / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
    page(rows)
    keys = list(next(iter(rows.values())))
    print(f"{'среднее по seed':18}" + "".join(f"{k:>12}" for k in keys))
    for backing in BACKING:
        for voice in VOICES:
            group = [r for name, r in rows.items() if name.startswith(f"{backing}__{voice}__")]
            if group:
                print(f"{backing + ' ' + voice:18}" + "".join(f"{np.mean([r[k] for r in group]):12.3f}" for k in keys), flush=True)
    print("LAB DONE", flush=True)


if __name__ == "__main__":
    main()
