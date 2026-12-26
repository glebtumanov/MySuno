r"""Концовки песен со звуком: .venv\Scripts\python.exe scripts\flash_ending_lab.py [--songs grani,kolyb] [--seeds 1,2] [--tags none,outro]

Модели сервера выгрузить! Песни из data/lab/flash_length/songs.json делаются так же, как в программе (длительность —
пожелание), и измеряется: длина, оценка модели, оборван ли звук в конце и сколько слов последних строк прозвучало.
Звук до обработки концовки: data/lab/flash_ending/<имя>.flac, итоги — results.jsonl.
"""
import argparse
import json
import re
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import soundfile as sf  # noqa: E402

from mysuno import config, ending, flash_wsl, quality  # noqa: E402

OUT = config.DATA / "lab" / "flash_ending"
TAGS = {"none": "", "fade": "\n\n[Outro - Instrumental, Gentle Fade]", "end": "\n\n[Outro - Sustained Final Note]\n\n[End]"}


def last_lines(lyrics: str, count: int = 4) -> str:
    lines = [ln.strip() for ln in re.sub(r"\[[^\]]*\]|\([^)]*\)", "", lyrics).splitlines() if ln.strip()]
    return "\n".join(lines[-count:])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--songs", default="grani,kolyb,ex118,short")
    ap.add_argument("--seeds", default="1,2")
    ap.add_argument("--tags", default="none,fade")
    ap.add_argument("--exact", action="store_true", help="для сравнения: длительность как жёсткий предел")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    songs = json.loads((config.DATA / "lab" / "flash_length" / "songs.json").read_text("utf-8"))
    client = flash_wsl.FlashWsl()
    done = []
    try:
        client.wait_ready()
        for seed in args.seeds.split(","):
            for name in args.songs.split(","):
                for tag in args.tags.split(","):
                    song, key = songs[name], f"{name}__{tag}{'_exact' if args.exact else ''}__s{seed}"
                    t = time.time()
                    r = client.generate({"caption": song["caption"], "lyrics": song["lyrics"] + TAGS[tag], "abc": False,
                                         "duration": song["durations"][0], "seed": int(seed), "flexible": not args.exact},
                                        OUT / "tmp" / key, cancelled=threading.Event(), progress=lambda *_: None)
                    sf.write(OUT / f"{key}.flac", r["audio"].clip(-1, 1), 48000)
                    row = {"key": key, "wanted": song["durations"][0], "natural": r["natural"], "plan": r["metadata"].get("duration"),
                           "seconds": round(len(r["audio"]) / 48000, 1), "cut": r["cut"], **ending.inspect(r["audio"], 48000),
                           "took": round(time.time() - t, 1)}
                    done.append((row, song))
                    print(json.dumps(row), flush=True)
    finally:
        client.close()
    for row, song in done:   # Whisper — после выгрузки Flash
        audio, sr = sf.read(OUT / f"{row['key']}.flac")
        tail = OUT / "tmp" / "tail.wav"
        sf.write(tail, audio[-60 * sr:], sr)
        heard = quality.transcribe(tail)
        row["end_words"] = round(quality.lyrics_match(heard, last_lines(song["lyrics"]))["coverage"], 2)
        row["heard"] = heard[-160:]
        print(row["key"], row["seconds"], "abrupt" if row["abrupt"] else "ok", row["tail_db"], row["end_words"], row["heard"], flush=True)
    with (OUT / "results.jsonl").open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row, _ in done)
    print("LAB DONE", flush=True)


if __name__ == "__main__":
    main()
