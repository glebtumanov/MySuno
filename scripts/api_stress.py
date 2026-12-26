r"""Стресс-тест движка по HTTP (сервер запущен): .venv\Scripts\python.exe scripts\api_stress.py

Проверяет предзагрузку, несколько вариантов, выбор лучшего, длинную песню, режимы длительности, инструментал, отмену
посреди генерации и то, что после отмены движок продолжает работать. Тестовые треки в конце удаляются в корзину.
"""
import subprocess
import sys
import time

from http_api import FINISHED, call, delete_tracks, generate, get_job, wait_engine, wait_job

created: list[str] = []
failures: list[str] = []


def vram() -> str:
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"], capture_output=True, text=True)
    return out.stdout.strip()


def check(name: str, passed: bool, extra: str = "") -> None:
    print(f"  {'OK ' if passed else 'FAIL'} {name} {extra}", flush=True)
    if not passed:
        failures.append(name)


def song(label: str, expected: int = 1, **fields) -> None:
    job, seconds = generate(f"stress {label}", **fields)
    created.extend(job["track_ids"])
    check(label, job["status"] == "done" and len(job["track_ids"]) == expected,
          f"({job['status']}, {seconds:.1f} с, треков: {len(job['track_ids'])}) {job['error'] or ''}")


def cancel_running() -> None:
    job_id = call("/api/generate", "POST", {"prompt": "эпическая музыка", "genres": ["cinematic"], "vocal": "none",
                                            "duration": 240, "title": "stress отмена"})["id"]
    while (job := get_job(job_id))["status"] not in FINISHED and not (job["status"] == "running" and job["progress"] > 0.28):
        time.sleep(0.2)
    started = time.time()
    action = call(f"/api/jobs/{job_id}", "DELETE")["action"]
    if action == "removed":   # успела закончиться раньше
        created.extend(job["track_ids"])
        return check("отмена выполняющейся", False, "(генерация закончилась до отмены)")
    job = wait_job(job_id, timeout=120)
    check("отмена выполняющейся", job["status"] == "cancelled", f"(остановилась за {time.time() - started:.1f} с)")


def main() -> None:
    print("== предзагрузка ==")
    engine = wait_engine()
    check("модель готова после старта", engine["state"] == "ready",
          f"(загрузка {engine['load_seconds']} с, прогрев {engine['warmup_seconds']} с, VRAM {vram()})")
    try:
        print("== генерации ==")
        song("30 с", duration=30)
        song("60 с, 4 варианта", duration=60, batch=4, expected=4)
        song("60 с, лучший из 2", duration=60, batch=2, rank=True)
        song("длина по тексту", duration=60, duration_mode="auto")
        song("300 с, точно", duration=300, duration_mode="exact")
        song("инструментал", duration=30, vocal="none", lyrics="")
        print("== отмена ==")
        cancel_running()
        song("30 с после отмены", duration=30)
    finally:
        delete_tracks(created)
    print("== итог ==")
    engine = call("/api/info")["engine"]
    print("движок:", engine["state"], engine["plan"], "| VRAM", vram())
    print("удалено тестовых треков:", len(created))
    print("ПРОВАЛЕНО:" if failures else "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ", failures or "")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
