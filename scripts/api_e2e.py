r"""Сквозной тест по HTTP (сервер запущен): .venv\Scripts\python.exe scripts\api_e2e.py [--seconds 30]

Создаёт две песни через /api/generate, ждёт результат, проверяет звук (в том числе Range) и печатает время по этапам.
Треки остаются во вкладке «Треки».
"""
import argparse
import sys
import time

from http_api import SONG, VERSE_CHORUS, call, request, wait_job


def run_job(body: dict, label: str) -> dict:
    started, last = time.time(), ""

    def show(job: dict) -> None:
        nonlocal last
        line = f"[{job['status']:8}] {job['progress'] * 100:5.1f}%  {job['stage']}"
        if line != last:
            print(f"  {time.time() - started:6.1f}s {line}", flush=True)
            last = line

    job = wait_job(call("/api/generate", "POST", body)["id"], on_update=show)
    print(f"{label}: {job['status']} за {time.time() - started:.1f} с")
    if job["status"] != "done":
        sys.exit(f"  ошибка: {job['error']}")
    return job


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=30)
    args = ap.parse_args()

    body = {**SONG, "title": "E2E тест", "prompt": "грустная лирическая песня про осенний дождь, пианино и струнные",
            "moods": ["sad"], "lyrics": VERSE_CHORUS, "duration": args.seconds}
    print("== 1-я генерация (с загрузкой модели, если она ещё не в памяти) ==")
    first = run_job(body, "1")
    print("== 2-я генерация (модель уже в памяти) ==")
    second = run_job({**body, "title": "E2E тест 2"}, "2")

    tracks = {t["id"]: t for t in call("/api/tracks")["tracks"]}
    for track_id in first["track_ids"] + second["track_ids"]:
        path, track = f"/api/tracks/{track_id}/audio", tracks[track_id]
        whole, audio = request(path)
        print(f"'{track['title']}' {track['duration']} с, описание: {track['caption']}")
        print(f"  звук: {len(audio) / 1024:.0f} КБ, {whole.headers.get_content_type()}, Accept-Ranges={whole.headers.get('Accept-Ranges')}")
        part, chunk = request(path, headers={"Range": "bytes=0-1023"})
        print(f"  Range 0-1023 → HTTP {part.status}, {len(chunk)} байт, Content-Range={part.headers.get('Content-Range')}")
        if part.status != 206 or len(chunk) != 1024:
            sys.exit("  ошибка: сервер не отдаёт звук по частям")
    print("движок:", call("/api/info")["engine"])


if __name__ == "__main__":
    main()
