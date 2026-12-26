"""Общее для проверок по HTTP (bench.py, api_e2e.py, api_stress.py): запросы к запущенному серверу и пример песни."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any, Callable

BASE = f"http://127.0.0.1:{os.environ.get('MYSUNO_PORT', '8000')}"
VERSE_CHORUS = ("[Verse 1]\nДождь стучит по крыше,\nТихо город спит.\nЯ тебя услышу,\nСердце говорит.\n\n"
                "[Chorus]\nОсень, осень, осень,\nТы со мной одна.\nПусть идут дожди,\nНе нужна весна.")
LYRICS = (VERSE_CHORUS + "\n\n[Verse 2]\nВетер гонит листья\nПо пустой стране,\nТы приснишься снова\nМне в ночной тишине.\n\n"
          "[Chorus]\nОсень, осень, осень,\nТы со мной одна.\nПусть идут дожди,\nНе нужна весна.")
SONG = {"prompt": "лирическая поп-баллада про осень", "genres": ["pop", "ballad"], "vocal": "female", "lyrics": LYRICS, "batch": 1}
FINISHED = ("done", "error", "cancelled")


def request(path: str, method: str = "GET", body: Any = None, headers: dict[str, str] | None = None) -> tuple[Any, bytes]:
    """(ответ, тело) — для проверки заголовков и звука; JSON удобнее получать через call."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as response:
        return response, response.read()


def call(path: str, method: str = "GET", body: Any = None) -> Any:
    return json.loads(request(path, method, body)[1])


def wait_engine(timeout: float = 600) -> dict[str, Any]:
    """Загружает модель, если она не в памяти (первый запуск в WSL2 занимает несколько минут): состояние движка."""
    if call("/api/info")["engine"]["state"] == "unloaded":
        call("/api/engine/load", "POST")
    deadline = time.time() + timeout
    while True:
        engine = call("/api/info")["engine"]
        if engine["state"] not in ("unloaded", "loading") or time.time() > deadline:
            return engine
        time.sleep(1)


def get_job(job_id: str) -> dict[str, Any]:
    return next(job for job in call("/api/jobs")["jobs"] if job["id"] == job_id)


def wait_job(job_id: str, timeout: float = 1800, on_update: Callable[[dict[str, Any]], None] = lambda _: None) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = get_job(job_id)
        on_update(job)
        if job["status"] in FINISHED:
            return job
        time.sleep(0.5)
    raise TimeoutError(job_id)


def generate(title: str, **fields: Any) -> tuple[dict[str, Any], float]:
    """Песня по умолчанию с изменёнными полями: (завершённая задача, секунды)."""
    started = time.time()
    job = call("/api/generate", "POST", {**SONG, "title": title, **fields})
    return wait_job(job["id"]), time.time() - started


def delete_tracks(ids: list[str]) -> None:
    for track_id in ids:
        call(f"/api/tracks/{track_id}", "DELETE")
