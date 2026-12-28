"""FastAPI-приложение MySuno (только localhost, один пользователь)."""
from __future__ import annotations

import json
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from pydantic import BaseModel, Field

from . import __version__, caption, config, files, flash, notes, presets, score, song_file, streaming, translate
from . import lyrics as lyrics_tools
from .engine import EngineError, get_engine
from .hardware import hardware
from .jobs import JobManager
from .library import ALL, Watcher, get_library

library = get_library()
engine = get_engine()
taker = notes.Taker(engine)
jobs: JobManager | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global jobs
    jobs = JobManager(engine, library, config.load_settings, config.QUEUE_FILE)
    settings = config.load_settings()

    def background_start() -> None:
        # Последовательно: и переводчик, и загрузка модели впервые импортируют torch, из двух потоков это ненадёжно
        if settings["translate"]:
            try:
                translate.warmup()
            except Exception:  # noqa: BLE001 — прогрев необязателен, а очередь должна пойти в любом случае
                logger.exception("Прогрев переводчика не удался")
        if settings["preload"] and not jobs.pending():
            jobs.submit({}, kind="load")   # модель грузится и прогревается в фоне — первый трек стартует сразу
        jobs.start()                       # и продолжается очередь, оставшаяся с прошлого запуска

    threading.Thread(target=background_start, name="background-start", daemon=True).start()
    watcher = Watcher(library.sync)   # правки папки tracks/ вне программы
    watcher.start()
    yield
    watcher.stop()
    taker.cancel()
    jobs.close()


app = FastAPI(title="MySuno", version=__version__, lifespan=lifespan)


@app.exception_handler(files.FileBusy)
def file_busy(_: Request, exc: files.FileBusy):
    """Файл держит другая программа — это не сбой, а понятный пользователю отказ."""
    return JSONResponse({"detail": str(exc)}, status_code=423)


# ------------------------------------------------------------------ модели запросов
class GenerateRequest(BaseModel):
    prompt: str = Field("", max_length=2000)
    genres: list[str] = []
    moods: list[str] = []
    vocal: str = "auto"
    voice: list[str] = Field([], max_length=60)   # характеристики голоса (presets.VOICES)
    instrumental: bool = False
    lyrics: str = Field("", max_length=4096)      # пусто — песня без слов
    duration: float = Field(60, ge=10, le=flash.MAX_SECONDS)
    # about — пожелание, auto — длину выбирает модель по тексту, exact — жёсткий предел (возможен обрыв)
    duration_mode: str = Field("about", pattern="^(about|auto|exact)$")
    fade_end: bool = True           # плавно увести звук, если музыка в конце оборвалась
    steps: int | None = Field(None, ge=1, le=flash.MAX_STEPS)
    seed: int | None = None
    guard: bool = True              # перегенерировать трек при шуме/дроне
    bpm: int | None = Field(None, ge=30, le=300)
    keyscale: str = Field("", max_length=40)   # тональность («C major»); пусто — решает модель
    timesignature: str | None = Field(None, pattern="^(2|3|4|6)$")   # долей в такте; None — решает модель
    # ---- None — значения авторов модели (flash.MUSIC_SAMPLING) ----
    flash_temperature: float | None = Field(None, ge=0.05, le=2)
    flash_top_p: float | None = Field(None, ge=0.01, le=1)
    flash_top_k: int | None = Field(None, ge=1, le=1000)
    flash_penalty: float | None = Field(None, ge=1, le=2)    # защита от зацикливания: штраф за повтор токена…
    flash_window: int | None = Field(None, ge=0, le=100)     # …среди стольких последних (25 токенов = 1 с)
    flash_score: bool = False                                # сначала написать ноты (ABC), потом музыку
    score: str = Field("", max_length=score.MAX_CHARS)       # готовые ноты (ABC): играть по ним; пусто — без них
    score_source: str = Field("", max_length=255)            # имя файла, из которого взяты ноты
    flash_language: str = Field("", pattern="^([a-z]{2,3})?$")   # язык вокала в плане; пусто — по тексту
    format: str | None = Field(None, pattern="^(flac|mp3|wav)$")   # None — из настроек
    title: str = Field("", max_length=120)
    folder: str = Field("", max_length=400)   # папка архива («Рок/Баллады»), пусто — без папки


class FolderCreate(BaseModel):
    name: str = Field(..., max_length=200)
    parent: str = Field("", max_length=400)


class FolderPatch(BaseModel):
    path: str = Field(..., max_length=400)
    name: str | None = Field(None, max_length=200)     # переименовать
    parent: str | None = Field(None, max_length=400)   # перенести в другую папку ("" — в корень)


class RevealBody(BaseModel):
    folder: str = Field("", max_length=400)


class TrackPatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    folder: str | None = Field(None, max_length=400)   # "" — «Без папки», None — не переносить
    rating: int | None = Field(None, ge=-1, le=1)      # 1 лайк, -1 дизлайк (убирает из очереди), 0 сброс


# ------------------------------------------------------------------ система
@app.get("/api/info")
def info():
    return {"version": __version__, "hardware": hardware(), "engine": engine.status()}


@app.get("/api/presets")
def get_presets():
    return presets.presets_payload()


@app.get("/api/settings")
def get_settings():
    return config.load_settings()


@app.put("/api/settings")
def put_settings(patch: dict):
    try:
        return config.update_settings(patch)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc)) from exc


UI_STATE_LIMIT = 256 * 1024


@app.get("/api/ui-state")
def get_ui_state():
    """Последнее содержимое формы «Создать» (без него страница берёт значения по умолчанию)."""
    try:
        return json.loads(config.UI_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@app.put("/api/ui-state")
async def put_ui_state(request: Request):
    """Сохраняет содержимое формы: {"create": {...}}."""
    raw = await request.body()
    if len(raw) > UI_STATE_LIMIT:
        raise HTTPException(413, "Слишком большое состояние формы")
    try:
        patch = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "Некорректный JSON") from exc
    if not isinstance(patch, dict) or not isinstance(patch.get("create"), dict):
        raise HTTPException(400, "Ожидается объект {create: {…}}")
    await run_in_threadpool(files.write_text, config.UI_STATE_FILE, json.dumps({"create": patch["create"]}, ensure_ascii=False))
    return {"ok": True}


@app.post("/api/engine/load")
def engine_load():
    return jobs.submit({}, kind="load").to_dict()


@app.post("/api/engine/unload")
def engine_unload():
    if engine.busy():
        raise HTTPException(409, "Движок занят генерацией")
    engine.unload()
    return engine.status()


# ------------------------------------------------------------------ тексты и проверки
class TextBody(BaseModel):
    text: str = Field("", max_length=8000)


@app.post("/api/lyrics/normalize")
def normalize_lyrics(body: TextBody):
    """Приводит текст к виду, который лучше понимает модель (английские теги секций), и проверяет метрику строк."""
    text, warnings = lyrics_tools.normalize(body.text)
    return {"text": text, "warnings": warnings}


class CaptionBody(BaseModel):
    prompt: str = Field("", max_length=4000)
    genres: list[str] = []
    moods: list[str] = []
    vocal: str = "auto"
    voice: list[str] = []
    lyrics: str = Field("", max_length=8000)


@app.post("/api/caption")
def measure_caption(body: CaptionBody):
    """Итоговое описание для модели: сколько токенов оно займёт и что не поместится."""
    return caption.measure(body.model_dump(), config.load_settings())


class SongFileBody(BaseModel):
    text: str
    save: bool = False       # сохранить в папку songs: текст вставлен, а не прочитан из файла


@app.post("/api/song-file")
def read_song_file(body: SongFileBody):
    """Текст JSON с параметрами песни → значения формы и замечания к ним."""
    folders = [f["path"] for f in library.list_folders()["folders"]]
    try:
        form, notes = song_file.read(body.text, config.load_settings()["max_duration"], folders)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    saved = None
    if body.save:
        try:
            path = song_file.save(body.text, config.SONGS_DIR)
            saved = f"{path.parent.name}/{path.name}"
        except OSError as exc:       # песня всё равно загружается
            logger.warning("Не удалось сохранить JSON песни: {}", exc)
            notes.append(f"Не удалось сохранить файл в папку songs: {exc}")
    return {"form": form, "notes": notes, "saved": saved}


# ------------------------------------------------------------------ ноты
UPLOAD_LIMIT = 500 * 2**20


def _score(text: str) -> str:
    try:
        return score.clean(text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/notes")
async def take_notes(request: Request, name: str):
    """Файл (тело запроса) → ноты ABC. Песня записывается на слух около минуты; новый запрос отменяет прежний."""
    name = Path(name.replace("\\", "/")).name[:255]
    suffix = Path(name).suffix.lower()
    if suffix not in notes.EXTENSIONS:
        raise HTTPException(400, f"Ноты можно взять из файлов {', '.join(e[1:].upper() for e in notes.EXTENSIONS)}")
    with tempfile.TemporaryDirectory(prefix="upload-", dir=config.TMP_DIR) as tmp:
        path, size = Path(tmp) / f"source{suffix}", 0
        with path.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > UPLOAD_LIMIT:
                    raise HTTPException(413, "Файл больше 500 МБ")
                f.write(chunk)
        try:
            result = await run_in_threadpool(taker.take, path)
        except notes.Cancelled as exc:
            raise HTTPException(409, "Отменено") from exc
        except EngineError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            logger.exception("Не удалось взять ноты из «{}»", name)
            raise HTTPException(500, str(exc)) from exc
    return {**result, "source": name}


@app.delete("/api/notes")
def cancel_notes():
    taker.cancel()
    return {"ok": True}


class ScoreBody(BaseModel):
    score: str = Field(..., max_length=2 * score.MAX_CHARS)


@app.post("/api/notes/info")
def notes_info(body: ScoreBody):
    """Длина, темп, тональность нот и сколько нот достанется голосу."""
    return score.describe(_score(body.score))


# ------------------------------------------------------------------ генерация
@app.post("/api/generate")
def generate(body: GenerateRequest):
    settings = config.load_settings()
    if body.duration > settings["max_duration"]:
        raise HTTPException(400, f"Длительность больше лимита из настроек ({settings['max_duration']} с)")
    if not (body.prompt.strip() or body.genres or body.lyrics.strip()):
        raise HTTPException(400, "Опишите музыку, выберите жанр или введите текст песни")
    request = body.model_dump()
    if body.score.strip():
        request.update(score=_score(body.score), bpm=None, keyscale="", timesignature=None)   # их задают ноты
        if body.duration_mode != "exact":      # длину задают ноты; по ней же считается время очереди
            seconds = score.describe(request["score"])["seconds"]
            request["duration"] = max(10, min(settings["max_duration"], round(seconds)))
    else:
        request["score"] = request["score_source"] = ""
    warnings = presets.check_conflicts(body.genres, body.moods)
    if body.lyrics.strip():
        request["lyrics"], lyric_warnings = lyrics_tools.normalize(body.lyrics)
        warnings += lyric_warnings
    if caption.is_instrumental(request) and not (body.instrumental or presets.is_instrumental(body.vocal)) and body.vocal != "auto":
        warnings.append("Текста нет, поэтому песня будет без вокала")
    job = jobs.submit(request).to_dict()
    job["warnings"] = warnings
    return job


# ------------------------------------------------------------------ очередь
@app.get("/api/jobs")
def list_jobs():
    """Очередь; library_revision растёт при любом изменении архива, в том числе на диске."""
    return {"jobs": jobs.list(), "paused": jobs.paused, "engine": engine.status(), "library_revision": library.revision}


class ClearBody(BaseModel):
    track_ids: list[str]


@app.post("/api/queue/clear")
def clear_queue(body: ClearBody):
    """Убирает готовые треки из списка очереди. Файлы и вкладка «Треки» не меняются."""
    jobs.forget_tracks(body.track_ids)
    return {"ok": True}


@app.post("/api/queue/{action}")
def control_queue(action: Literal["stop", "finish", "resume"]):
    """stop — остановить сразу, finish — доделать текущую песню и остановиться, resume — возобновить."""
    if action == "resume":
        jobs.resume()
    else:
        jobs.pause(finish_current=action == "finish")
    return {"ok": True, "paused": jobs.paused}


@app.delete("/api/jobs/{job_id}")
def cancel_job(job_id: str):
    action = jobs.cancel(job_id)
    if action is None:
        raise HTTPException(409, "Эту задачу нельзя отменить")
    return {"ok": True, "action": action}


@app.post("/api/jobs/{job_id}/retry")
def retry_job(job_id: str):
    """Прерванная, упавшая или отменённая задача начинается заново с теми же параметрами."""
    if not jobs.retry(job_id):
        raise HTTPException(409, "Эту задачу нельзя запустить заново")
    return {"ok": True}


class MoveBody(BaseModel):
    before: str | None = None   # задача, перед которой встать; None — в конец


@app.post("/api/jobs/{job_id}/move")
def move_job(job_id: str, body: MoveBody):
    """Меняет место в очереди: и порядок генерации, и порядок прослушивания."""
    if not jobs.move(job_id, body.before):
        raise HTTPException(409, "Очередь изменилась: этой задачи в ней уже нет")
    return {"ok": True}


@app.post("/api/jobs/{job_id}/run-now")
def run_job_now(job_id: str):
    """Ждущая задача начнётся сразу после текущей, даже если очередь остановлена."""
    if not jobs.run_now(job_id):
        raise HTTPException(409, "Эта задача уже не ждёт в очереди")
    return {"ok": True}


@app.post("/api/tracks/{track_id}/heard")
def track_heard(track_id: str):
    """Снимает в очереди отметку «не послушано»."""
    jobs.mark_heard(track_id)
    return {"ok": True}


# ------------------------------------------------------------------ папки
def _checked(action):
    """Ошибки архива → ответы HTTP: нет такого — 404, нельзя — 400."""
    try:
        return action()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc


@app.get("/api/folders")
def list_folders(rating: str = "all"):
    return _checked(lambda: library.list_folders(rating))


@app.post("/api/folders")
def create_folder(body: FolderCreate):
    return _checked(lambda: library.create_folder(body.name, body.parent))


@app.patch("/api/folders")
def patch_folder(body: FolderPatch):
    path = body.path
    if body.parent is not None:
        path = _checked(lambda: library.move_folder(path, body.parent))
    if body.name is not None:
        path = _checked(lambda: library.rename_folder(path, body.name))
    return {"path": path}


@app.delete("/api/folders")
def delete_folder(path: str):
    """Папка с содержимым уходит в корзину Windows."""
    return {"tracks": _checked(lambda: library.delete_folder(path))}


@app.post("/api/folders/reveal")
def reveal_folder(body: RevealBody):
    files.reveal(_checked(lambda: library.folder_path(body.folder)))
    return {"ok": True}


# ------------------------------------------------------------------ треки
@app.get("/api/tracks")
def list_tracks(folder: str = ALL, q: str = "", rating: str = "all"):
    """folder: «*» — все треки, пусто — без папки, иначе путь папки."""
    return {"tracks": _checked(lambda: library.list_tracks(folder, q, rating))}


@app.patch("/api/tracks/{track_id}")
def patch_track(track_id: str, body: TrackPatch):
    track = _checked(lambda: library.update_track(track_id, title=body.title, folder=body.folder, rating=body.rating))
    if body.rating == -1:
        jobs.forget_track(track_id)
    return track


@app.delete("/api/tracks/{track_id}")
def delete_track(track_id: str):
    """Файл уходит в корзину Windows; из очереди трек убирает library.on_removed."""
    _checked(lambda: library.delete_track(track_id))
    return {"ok": True}


@app.get("/api/tracks/{track_id}/audio")
def track_audio(track_id: str, request: Request):
    return streaming.audio_response(_checked(lambda: library.track_path(track_id)), request)


@app.get("/api/tracks/{track_id}/download")
def track_download(track_id: str):
    """Файл целиком, с метаданными внутри."""
    path = _checked(lambda: library.track_path(track_id))
    return FileResponse(path, filename=path.name, media_type=streaming.media_type(path))


@app.post("/api/tracks/{track_id}/reveal")
def reveal_track(track_id: str):
    """Показывает файл в Проводнике."""
    files.reveal(_checked(lambda: library.track_path(track_id)))
    return {"ok": True}


# ------------------------------------------------------------------ статика
@app.get("/")
def index():
    return FileResponse(config.WEB_DIR / "index.html", headers={"Cache-Control": "no-store"})


class _NoCacheStatic(StaticFiles):
    """Статика всегда ревалидируется (ETag), чтобы правки UI применялись сразу."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", _NoCacheStatic(directory=config.WEB_DIR), name="static")
