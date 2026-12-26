"""Чем и когда заканчивается песня Flash: только языковая модель, пачками, без рендера звука.

  1. список песен (Windows):  data/lab/flash_length/songs.json — {"имя": {"caption", "lyrics", "durations": [с, …]}}
  2. прогон (WSL2):           ~/mysuno-flash/.venv/bin/python scripts/flash_length_lab.py [--seeds 1,2,3] [--out имя]

Режимы: hard — длительность как жёсткий потолок (так задумано апстримом), soft — та же длительность в плане песни, но
потолок 600 с, и песню заканчивает сама модель, auto — длительность выбирает модель. Модели сервера выгрузить!
Токены каждой песни сохраняются в data/lab/flash_length/<имя>/.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLASH = ROOT / "vendor" / "ACE-Music-V1-Flash"
OUT = ROOT / "data" / "lab" / "flash_length"
HOME = Path.home() / "mysuno-flash"
CEILING = 600


def jobs_for(songs, seeds, modes, validate_options, plan_only=False):
    for name, song in songs.items():
        for seed in seeds:
            for mode in modes:
                for duration in ([None] if mode == "auto" else song["durations"]):
                    options = validate_options({
                        "caption": song["caption"], "lyrics": song["lyrics"], "abc": False, "music": not plan_only, "seed": seed,
                        "duration": duration, "sampling": song.get("sampling")})
                    if mode == "soft":   # потолок и длительность плана — разные поля (см. mysuno/flash.py)
                        options.update(duration=float(CEILING), max_duration=float(duration))
                    yield {"song": name, "seed": seed, "mode": mode, "target": duration}, options


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--songs", default="songs.json")
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--modes", default="hard,soft,auto")
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--plan-only", action="store_true", help="только план песни: какую длину модель выбирает сама (быстро)")
    ap.add_argument("--out", default="run1")
    args = ap.parse_args()
    sys.path.insert(0, str(FLASH))
    os.environ.update(PYTHONPATH=str(FLASH), ACEMUSIC_LOW_VRAM="1", ACEMUSIC_COMPILE="0")
    os.environ["PATH"] = f"{HOME / '.venv' / 'bin'}:{os.environ['PATH']}"
    from acemusic.options import validate_options
    from acemusic.process import Worker

    songs = json.loads((OUT / args.songs).read_text(encoding="utf-8"))
    todo = list(jobs_for(songs, [int(s) for s in args.seeds.split(",")], args.modes.split(","), validate_options, args.plan_only))
    logs = HOME / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    lm = Worker([str(HOME / ".venv/bin/python"), "-m", "acemusic.backend.pytorch.lm", "--checkpoint",
                 str(HOME / "models" / "lm-int8")], logs / "length-lab.log", quiet=True, name="lm")
    t0, rows = time.time(), []
    lm.wait_ready()
    print("ready", round(time.time() - t0, 1), "s, max_batch", lm.ready.get("max_batch"), "jobs", len(todo), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(0, len(todo), args.batch):
            part = todo[i:i + args.batch]
            lm.send({"group": [dict(options=o, state=None, cancel=f"{tmp}/{i}-{k}", job_id=f"{i}-{k}")
                               for k, (_, o) in enumerate(part)]})
            info = [dict(r) for r, _ in part]
            while (reply := lm.read()).get("event") != "group_end":
                k = reply.get("job")
                if k is None:
                    raise RuntimeError(reply)
                if reply["event"] == "checkpoint":
                    info[k]["state"] = reply["state"]
                elif reply["event"] == "stage_end":
                    info[k][f"{reply['stage']}_reason"] = reply["reason"]
                elif reply["event"] in ("error", "warning"):
                    info[k][reply["event"]] = reply["message"]
            for row in info:
                state = row.pop("state", None) or {}
                meta = state.get("metadata") or {}
                row.update(plan_s=meta.get("duration"), seconds=round(len(state.get("music_tokens") or ()) / 25, 1),
                           bpm=meta.get("bpm"))
                key = f"{row['song']}__{row['mode']}{row['target'] or ''}__s{row['seed']}"
                (OUT / args.out).mkdir(exist_ok=True)
                (OUT / args.out / f"{key}.json").write_text(json.dumps(
                    {"row": row, "music_tokens": state.get("music_tokens"), "condition": state.get("condition"),
                     "plan": state.get("plan")}, ensure_ascii=False), encoding="utf-8")
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    lm.close()
    (OUT / f"{args.out}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("LAB DONE", round(time.time() - t0, 1), "s", flush=True)


if __name__ == "__main__":
    main()
