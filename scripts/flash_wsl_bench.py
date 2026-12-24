"""Скорость Flash: текущий вариант (Windows, nano-vLLM без Triton) против прототипа в WSL2 (vLLM + Triton).

  Windows:  vendor/ACE-Step-1.5/.venv/Scripts/python.exe scripts/flash_wsl_bench.py win
  WSL2:     ~/mysuno-flash/.venv/bin/python scripts/flash_wsl_bench.py wsl [--compile] [--lm lm-int8|lm]

Сервер остановить! Песни идут по одной, модели уже загружены и прогреты. Итог: data/lab/flash_wsl/<имя>.json и .flac.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLASH = ROOT / "vendor" / "ACE-Music-V1-Flash"
OUT = ROOT / "data" / "lab" / "flash_wsl"
LYRICS = """[Verse 1]
Осень стучится в окно
Тихо, как старый друг
Город укрыт серым сном
Дождь рисует круг

[Chorus]
Я помню твои глаза
Тёплые, как свет
Пусть уходит осень прочь
Только твой след"""
SONGS = {
    "pop": dict(caption="pop ballad, female vocal, a lyrical song about autumn rain, piano and strings", lyrics=LYRICS),
    "techno": dict(caption="techno, instrumental, hypnotic club track, deep bass, smooth build-up", lyrics="[Instrumental]"),
}
MORE = {   # для сравнения качества (--seeds)
    "rock": dict(caption="rock, male vocal, energetic song about the road and freedom, guitar drive", lyrics=LYRICS),
    "jazz": dict(caption="jazz, instrumental, evening jazz, piano, double bass, brushed drums", lyrics="[Instrumental]"),
}


def windows_pipeline(args):
    sys.path.insert(0, str(ROOT))
    from mysuno import flash

    fl = flash.Flash(low_vram=True)
    return fl.pipeline


def wsl_pipeline(args):
    home = Path.home() / "mysuno-flash"
    sys.path.insert(0, str(FLASH))
    os.environ.update(PYTHONPATH=str(FLASH), ACEMUSIC_LOW_VRAM="1", ACEMUSIC_COMPILE="1" if args.compile else "0")
    os.environ["PATH"] = f"{home / '.venv' / 'bin'}:{os.environ['PATH']}"
    from acemusic.pipeline import Pipeline

    python = str(home / ".venv" / "bin" / "python")
    target = home / "models" / args.lm if args.lm != "lm" else FLASH / "models" / "lm"
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    audio = [python, "-m", "acemusic.backend.pytorch.worker", "--dit", str(FLASH / "models" / "dit"),
             "--decoder", str(FLASH / "models" / "decoder")]
    lm = [python, "-m", "acemusic.backend.pytorch.lm", "--checkpoint", str(target)]
    return Pipeline({"lm": lm, "audio": audio}, logs, quiet=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("win", "wsl"))
    ap.add_argument("--compile", action="store_true")
    ap.add_argument("--lm", default="lm-int8")
    ap.add_argument("--duration", type=float, default=120)
    ap.add_argument("--name")
    ap.add_argument("--seeds", help="сравнение качества: 4 песни на каждый seed, например 1,2,3")
    args = ap.parse_args()
    name = args.name or args.mode
    OUT.mkdir(parents=True, exist_ok=True)
    t = time.time()
    pipeline = (windows_pipeline if args.mode == "win" else wsl_pipeline)(args)
    from acemusic.audio_output import committed_pcm, write_audio
    from acemusic.options import validate_options
    from acemusic.session import Session

    work = Path(tempfile.mkdtemp(prefix="flash-bench-"))
    result = {"name": name, "songs": {}}

    def run(key, options):
        folder = work / key
        folder.mkdir()
        session = Session(folder, validate_options({"abc": False, "seed": 7, "music": True, "fixed_window": True, **options}))
        started = time.time()
        pipeline.run(session)
        seconds = time.time() - started
        if session.status != "complete":
            raise RuntimeError(str(session.events[-3:])[:1500])
        return session, seconds

    try:
        for worker in dict.fromkeys(pipeline.workers.values()):
            worker.wait_ready()
        result["load_s"] = round(time.time() - t, 1)
        result["warmup_s"] = round(run("warmup", dict(caption="ambient, instrumental", duration=25))[1], 1)
        songs = SONGS
        if args.seeds:
            songs = {f"{k}_s{s}": dict(v, seed=int(s)) for s in args.seeds.split(",") for k, v in {**SONGS, **MORE}.items()}
        for key, song in songs.items():
            session, seconds = run(key, dict(song, duration=args.duration))
            pcm = committed_pcm(session.pcm)
            events = [{k: v for k, v in e.items() if isinstance(v, (int, float, str, bool))} for e in session.events]
            write_audio(pcm, OUT / f"{name}__{key}.flac", "flac")
            length = len(pcm) / 48000
            tokens = len(session.state["music_tokens"])
            row = {"seconds": round(seconds, 1), "song_s": round(length, 1), "rtf": round(seconds / length, 3), "tokens": tokens,
                   "dit_s": round(sum(e.get("seconds", 0) for e in events if e["event"] == "dit"), 1),
                   "decoder_s": round(sum(e.get("seconds", 0) for e in events if e["event"] == "decoder"), 1),
                   "gdn": next((e.get("gdn_backend") for e in events if e["event"] == "dit"), None)}
            result["songs"][key] = row
            (OUT / f"{name}__{key}.events.json").write_text(json.dumps(events, ensure_ascii=False, indent=0), encoding="utf-8")
            print(key, json.dumps(row), flush=True)
    finally:
        pipeline.close()
        shutil.rmtree(work, ignore_errors=True)
    (OUT / f"{name}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print("BENCH DONE", json.dumps({k: result[k] for k in ("name", "load_s", "warmup_s")}), flush=True)


if __name__ == "__main__":
    main()
