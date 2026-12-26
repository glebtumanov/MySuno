r"""Генерация без сервера и интерфейса: .venv\Scripts\python.exe scripts\smoke_test.py [--seconds 15] [--vocal]

Сервер остановить! Загружает модель, делает короткий трек и печатает время. Результат — в data/tmp/smoke.
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mysuno import config  # noqa: E402
from mysuno.engine import get_engine, hardware  # noqa: E402

LYRICS = "[Verse 1]\nДождь стучит по крыше,\nТихо город спит.\n\n[Chorus]\nЯ тебя услышу,\nСердце говорит."


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=15)
    ap.add_argument("--vocal", action="store_true", help="с вокалом (русский текст)")
    args = ap.parse_args()

    print("Железо:", hardware())
    request = {
        "prompt": "спокойная лирическая композиция, осенний дождь",
        "genres": ["pop", "ballad"] if args.vocal else ["ambient"],
        "vocal": "female" if args.vocal else "none",
        "lyrics": LYRICS if args.vocal else "",
        "duration": args.seconds,
        "batch": 1,
        "format": "flac",
    }
    engine = get_engine()
    started = time.time()
    try:
        out = engine.generate(request, config.load_settings(), lambda value, text: print(f"  [{value * 100:5.1f}%] {text}"),
                              config.TMP_DIR / "smoke")
    finally:
        engine.unload()
    print(f"\nГотово за {time.time() - started:.1f} с (генерация {out['gen_seconds']} с)")
    print("План:", out["plan"])
    print("Описание:", out["caption"])
    for track in out["tracks"]:
        print("Файл:", track["path"], f"{track['duration']} с, seed={track['seed']}")
    print("Этапы, с:", out["stages"])


if __name__ == "__main__":
    main()
