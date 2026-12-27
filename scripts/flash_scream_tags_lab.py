r"""Кричит ли певец только там, где стоит тег: .venv\Scripts\python.exe scripts\flash_scream_tags_lab.py [--seeds 1,2,3,4] [--only line,cry] [--measure]

Модели сервера выгрузить! Одна песня (куплет, припев, куплет) с группой и одним голосом, меняется только разметка крика. По
расшифровке вокала находится, где звучит каждый раздел, и для него считается близость к крику (CLAP): тег работает, если в
помеченном месте крика больше, чем у той же песни без тега, а в куплетах — столько же.
Звук, замеры и страница для сравнения на слух: data/lab/scream_tags/index.html. --measure — пересчитать по готовому звуку.
"""
import argparse
import html
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import soundfile as sf  # noqa: E402

from flash_voice_words_lab import NEUTRAL, clap_model, embedded  # noqa: E402
from mysuno import config, flash_wsl, presets, quality, sung  # noqa: E402

OUT = config.DATA / "lab" / "scream_tags"
SECONDS = 45
PROMPT = "Bluesy stadium hard rock, two crunchy electric guitars, punchy bass, stomping drums, raw live sound"
VOICE = ["tenor", "hoarse", "nasal"]
SCREAM = "a man screaming in a high-pitched rock voice"
VERSE_1 = "Engine burning down the line,\nEvery red light looks like mine.\nGot no brakes and got no shame,\nThunder knows me by my name."
CHORUS = ["Turn it up and let it roar,", "Kick the hinges off the door!", "Turn it up and let it roar,", "We came back to get some more!"]
VERSE_2 = "Neon dripping on the floor,\nJukebox begging me for more.\nEmpty pockets, silver tongue,\nTrouble likes me when I'm young."


def song(tag: str = "[Chorus]", before_last: str = "", after: str = "") -> str:
    chorus = "\n".join([*CHORUS[:3], *filter(None, [before_last]), CHORUS[3]])
    return "\n\n".join(filter(None, [f"[Verse 1]\n{VERSE_1}", f"{tag}\n{chorus}", after, f"[Verse 2]\n{VERSE_2}"]))


# проба → (подпись, добавка к описанию, текст, где ждём крик: припев, его последняя строка, после припева или везде)
TESTS = {
    "plain": ("Без крика", "", song(), "chorus"),
    "section": ("[Chorus - Screamed Vocals, Full Band]", "", song("[Chorus - Screamed Vocals, Full Band]"), "chorus"),
    "shouted": ("[Chorus - Shouted Vocals, Full Band]", "", song("[Chorus - Shouted Vocals, Full Band]"), "chorus"),
    "line": ("[Scream] перед последней строкой припева", "", song(before_last="[Scream]"), "line"),
    "lineapp": ("[Scream] перед последней строкой припева, отделён пустой строкой", "", song(before_last="\n[Scream]"), "line"),
    "cry": ("[Scream - Raw Male Scream] и «Aaaaaaah!» после припева", "",
            song(after="[Scream - Raw Male Scream, Distorted Guitars]\nAaaaaaah!"), "after"),
    "caption": ("Крик в характеристиках (на всю песню)", "high-pitched screaming rock vocals", song(), "chorus"),
}


def generate(seeds: list[str], only: list[str]) -> None:
    client = flash_wsl.FlashWsl()
    try:
        client.wait_ready()
        for seed in seeds:
            for name in only:
                _, extra, words, _ = TESTS[name]
                caption = presets.build_caption(["hardrock"], [], "male", ", ".join(filter(None, [extra, PROMPT])), VOICE, limit=2000)
                r = client.generate({"caption": caption, "lyrics": words, "abc": False, "duration": SECONDS, "bpm": 120,
                                     "language": "en", "seed": int(seed)}, OUT / "tmp", cancelled=threading.Event(),
                                    progress=lambda *_: None)
                sf.write(OUT / f"{name}__s{seed}.flac", r["audio"].clip(-1, 1), 48000)
                print(name, seed, f"{len(r['audio']) / 48000:.0f} с", flush=True)
    finally:
        client.close()


def scream(proc, model, pieces: list[np.ndarray], sr: int) -> list[float]:
    """Насколько каждый кусок ближе к «кричит», чем к «поёт». Длиннее 10 с CLAP обрезает в случайном месте, поэтому режем сами."""
    import torch

    parts = [np.array_split(p, int(np.ceil(len(p) / (10 * sr)))) for p in pieces]
    inputs = proc(text=[NEUTRAL, SCREAM], audio=[x for p in parts for x in p], sampling_rate=sr, return_tensors="pt", padding=True)
    with torch.inference_mode():
        out = model(**inputs.to("cuda"))
    near = out.audio_embeds @ out.text_embeds.T
    score = iter((near[:, 1] - near[:, 0]).tolist())
    return [float(np.mean([next(score) for _ in p])) for p in parts]


def measure(path: Path, proc, model) -> dict:
    """Крик в куплетах и в припеве, а ещё в его последней строке и сразу после него; None — раздел не распознан."""
    audio, sr = sf.read(path, dtype="float32", always_2d=True)
    heard = quality.heard(audio, sr, language="en")
    parts = [VERSE_1, "\n".join(CHORUS[:3]), CHORUS[3], VERSE_2]
    flat = [(n, w) for n, part in enumerate(parts) for line in sung.lines(part) for w in line]
    pairs = sung._align([w for _, w in flat], [w for w, _ in heard])
    times = [sorted(heard[j][1] for i, j in pairs.items() if flat[i][0] == n) for n in range(len(parts))]
    span = [(t[0], t[-1] + 0.5) if len(t) >= 3 else None for t in times]
    chorus = (span[1][0], span[2][1] if span[2] else span[1][1]) if span[1] else None
    after = (span[2][1], span[3][0]) if span[2] and span[3] and span[3][0] - span[2][1] > 1 else None
    where = {"verse1": span[0], "verse2": span[3], "chorus": chorus, "line": span[2], "after": after}
    pieces = {k: audio[int(a * sr):int(b * sr)].mean(1) for k, v in where.items() if v and v[1] - v[0] >= 1 for a, b in [v]}
    score = dict(zip(pieces, scream(proc, model, list(pieces.values()), sr))) if pieces else {}
    return {"where": where, "words": len(pairs) / len(flat), "scream": {k: score.get(k) for k in where}}


def page(names: list[str]) -> None:
    seeds = sorted({n.rsplit("__s", 1)[1] for n in names}, key=int)
    head = "".join(f"<th>Вариант {s}</th>" for s in seeds)
    body = "".join(f"<tr><th>{html.escape(title)}</th>" + "".join(
        f'<td><audio controls preload="none" src="{embedded(OUT / f"{name}__s{s}.flac")}"></audio></td>' for s in seeds) + "</tr>"
        for name, (title, *_) in TESTS.items())
    (OUT / "index.html").write_text(f"""<!doctype html><html lang="ru"><meta charset="utf-8"><title>Пробы тегов крика — MySuno</title>
<style>body{{font:15px system-ui,sans-serif;background:#111217;color:#e8e8ee;margin:24px}}p{{color:#a5a7b4;max-width:75ch}}
th{{text-align:left;font-weight:600;padding:8px 14px 8px 0;max-width:260px}}td{{padding:4px 10px 4px 0}}audio{{width:230px;height:36px}}</style>
<h1>Теги крика</h1><p>Куплет, припев, куплет. Голос, текст и темп одинаковы, меняется только разметка крика; в столбце один и тот же seed.
Хороший тег: в припеве (или в отмеченном месте) крик, а оба куплета спеты обычным голосом.</p>
<table><tr><th></th>{head}</tr>{body}</table>
<script>document.addEventListener("play",e=>document.querySelectorAll("audio").forEach(a=>a!==e.target&&a.pause()),true)</script></html>""", "utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="1,2,3,4")
    ap.add_argument("--only", default=",".join(TESTS), help="пробы через запятую")
    ap.add_argument("--measure", action="store_true")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if not args.measure:
        generate(args.seeds.split(","), args.only.split(","))
    clap_parts = clap_model()
    rows = {p.stem: measure(p, *clap_parts) for p in sorted(OUT.glob("*__s*.flac"))}
    (OUT / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
    print(f"{'крик, CLAP':12}" + "".join(f"{k:>9}" for k in ("verse1", "chorus", "line", "after", "verse2", "words")))
    for name in TESTS:
        for key in sorted(k for k in rows if k.startswith(f"{name}__")):
            s = rows[key]["scream"]
            print(f"{key:12}" + "".join(f"{s[k]:9.2f}" if s[k] is not None else f"{'—':>9}" for k in
                                        ("verse1", "chorus", "line", "after", "verse2")) + f"{rows[key]['words']:9.2f}", flush=True)
    page(list(rows))
    print("LAB DONE", flush=True)


if __name__ == "__main__":
    main()
