r"""Скорость генерации через HTTP (сервер запущен): .venv\Scripts\python.exe scripts\bench.py

Прогоняет несколько конфигураций на прогретой модели и печатает время. Треки в конце удаляются в корзину.
Длина песни зависит от текста, поэтому берётся режим «Точно».
"""
from http_api import call, delete_tracks, generate, wait_engine

created: list[str] = []


def run(label: str, **fields) -> None:
    job, seconds = generate(f"bench {label}", duration_mode="exact", **fields)
    created.extend(job["track_ids"])
    ids = set(job["track_ids"])
    sound = sum(t["duration"] or 0 for t in call("/api/tracks")["tracks"] if t["id"] in ids)
    print(f"{label:28} {job['status']:9} {seconds:6.1f} с  (звука {sound:.0f} с, x{sound / seconds:4.1f} от реального времени)"
          f"  {job['error'] or ''}", flush=True)


def main() -> None:
    engine = wait_engine()
    print(f"движок: {engine['state']}, загрузка {engine['load_seconds']} с, прогрев {engine['warmup_seconds']} с, план {engine['plan']}")
    try:
        run("разогрев, 15 с", duration=15)
        for seconds in (30, 60, 120, 240):
            run(f"{seconds} с", duration=seconds)
        run("120 с, 100 шагов", duration=120, steps=100)
        run("60 с, 2 варианта", duration=60, batch=2)
        run("60 с, лучший из 4", duration=60, batch=4, rank=True)
    finally:
        delete_tracks(created)


if __name__ == "__main__":
    main()
