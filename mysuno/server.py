"""FastAPI-приложение MySuno (только localhost, один пользователь)."""
from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, caption, config, files, flash, presets, samples, sources, streaming, translate
from . import lyrics as lyrics_tools
from .engine import get_engine, hardware
from .jobs import JobManager
from .library import ALL, Watcher, get_library

library = get_library()
engine = get_engine()
jobs: JobManager | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global jobs
    jobs = JobManager(engine, library, config.load_settings)
    settings = config.load_settings()

    def background_start() -> None:
        # Последовательно: ACE на время загрузки DiT меняет глобальный default dtype, поэтому переводчик
        # (CPU, ~2 с) прогреваем ДО загрузки моделей, а не параллельно с ней.
        if settings.get("translate", True):
            translate.warmup()
        if settings.get("preload", True):
            jobs.submit({}, kind="load")   # модели грузятся и прогреваются в фоне — первый трек стартует сразу

    threading.Thread(target=background_start, name="background-start", daemon=True).start()
    watcher = Watcher(library.sync, samples.sync)   # правки папок tracks/ и samples/ вне программы
    watcher.start()
    yield
    watcher.stop()


app = FastAPI(title="MySuno", version=__version__, lifespan=lifespan)


@app.exception_handler(files.FileBusy)
def file_busy(_: Request, exc: files.FileBusy):
    """Файл держит другая программа — это не сбой, а понятный пользователю отказ."""
    return JSONResponse({"detail": str(exc)}, status_code=423)


# ------------------------------------------------------------------ модели запросов
class GenerateRequest(BaseModel):
    prompt: str = Field("", max_length=2000)
    genres: list[str] = []
    negative_genres: list[str] = []
    moods: list[str] = []
    vocal: str = "auto"
    voice: list[str] = Field([], max_length=40)   # характеристики голоса (presets.VOICES)
    instrumental: bool = False
    lyrics: str = Field("", max_length=4096)
    auto_lyrics: bool = True
    thinking: bool = True
    duration: float = Field(60, ge=10, le=600)
    # Flash: about — пожелание, auto — длину выбирает модель по тексту, exact — жёсткий предел (возможен обрыв)
    duration_mode: str = Field("about", pattern="^(about|auto|exact)$")
    fade_end: bool = True           # плавно увести звук, если музыка в конце оборвалась
    temperature: float = Field(0.85, ge=0, le=2)
    lm_cfg_scale: float | None = Field(None, ge=1, le=10)   # CFG LM-планировщика (None = 4.0 по умолчанию движка)
    steps: int | None = Field(None, ge=1, le=200)
    guidance: float = Field(7.0, ge=1, le=15)
    seed: int | None = None
    batch: int = Field(1, ge=1, le=16)
    rank: bool = False              # выбрать лучший из `batch` вариантов по оценке качества
    keep_all: bool = False          # при rank сохранить и остальные варианты
    cot_caption: bool = True        # LM переписывает caption в «родной» для DiT вид
    guard: bool = True              # перегенерировать одиночный трек при шуме/дроне
    lm_rep_penalty: float | None = Field(None, ge=1.0, le=1.5)   # None = по умолчанию движка
    lm_top_p: float | None = Field(None, gt=0, le=1)
    adg: bool | None = None
    shift: float | None = Field(None, ge=1, le=5)
    sampler: str | None = Field(None, pattern="^(euler|heun|sde)$")   # None = euler (ODE) по умолчанию ACE
    bpm: int | None = Field(None, ge=30, le=300)
    keyscale: str = Field("", max_length=40)   # тональность («C major»); пусто — решает LM
    timesignature: str | None = Field(None, pattern="^(2|3|4|6)$")   # долей в такте; None — решает LM
    # ---- только ACE Music V1 Flash; None — значения авторов модели (flash.MUSIC_SAMPLING) ----
    flash_temperature: float | None = Field(None, ge=0.05, le=2)
    flash_top_p: float | None = Field(None, ge=0.01, le=1)
    flash_top_k: int | None = Field(None, ge=1, le=1000)
    flash_penalty: float | None = Field(None, ge=1, le=2)    # защита от зацикливания: штраф за повтор токена…
    flash_window: int | None = Field(None, ge=0, le=100)     # …среди стольких последних (25 токенов = 1 с)
    flash_cfg: float | None = Field(None, ge=1, le=20)       # guidance диффузии
    flash_score: bool = False                                # сначала написать ноты (ABC), потом музыку
    flash_language: str = Field("", pattern="^([a-z]{2,3})?$")   # язык вокала в плане; пусто — по тексту
    format: str | None = None
    title: str = Field("", max_length=120)
    folder: str = Field("", max_length=400)   # папка архива («Рок/Баллады»), пусто — без папки


class CoverRequest(GenerateRequest):
    """Кавер: исходник задаёт мелодию, ритм и структуру; стиль — жанры/описание; текст пуст → инструментал."""
    source_id: str | None = None          # загруженный файл (data/sources)
    source_track_id: str | None = None    # или трек из архива
    source_name: str = Field("", max_length=120)
    start: float = Field(0, ge=0)          # фрагмент исходника, с
    end: float | None = Field(None, ge=0)  # None = до конца
    cover_mode: str = Field("auto", pattern="^(auto|cover|edit)$")   # авто | по нотам (cover) | перекраска (FlowEdit)
    cover_strength: float = Field(0.6, ge=0, le=1)   # близость: доля шагов cover / окно FlowEdit
    cover_noise: float = Field(0.0, ge=0, le=1)      # старт с зашумлённого исходника: ближе звучание/тембр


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
    """Последнее содержимое форм (без него страница берёт значения по умолчанию)."""
    try:
        return json.loads(config.UI_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@app.put("/api/ui-state")
async def put_ui_state(request: Request):
    """Сохраняет состояние форм: ключи верхнего уровня (create, cover) заменяются целиком."""
    raw = await request.body()
    if len(raw) > UI_STATE_LIMIT:
        raise HTTPException(413, "Слишком большое состояние формы")
    try:
        patch = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(400, "Некорректный JSON") from exc
    if not isinstance(patch, dict):
        raise HTTPException(400, "Ожидается объект")
    state = {**get_ui_state(), **{k: v for k, v in patch.items() if k in ("create", "cover")}}
    tmp = config.UI_STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(config.UI_STATE_FILE)   # атомарно: обрыв посреди записи не портит файл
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


class TagsBody(BaseModel):
    genres: list[str] = []
    moods: list[str] = []


@app.post("/api/check")
def check_tags(body: TagsBody):
    return {"warnings": presets.check_conflicts(body.genres, body.moods)}


class CaptionBody(BaseModel):
    prompt: str = Field("", max_length=4000)
    genres: list[str] = []
    moods: list[str] = []
    negative_genres: list[str] = []
    vocal: str = "auto"
    voice: list[str] = []
    lyrics: str = Field("", max_length=8000)
    cover: bool = False      # каверы всегда делает ACE-Step


@app.post("/api/caption")
def measure_caption(body: CaptionBody):
    """Итоговое описание для выбранной модели: сколько токенов оно займёт и что не поместится."""
    settings = config.load_settings()
    return caption.measure(body.model_dump(), settings, is_flash=not body.cover and settings["dit_model"] == flash.MODEL)


# ------------------------------------------------------------------ генерация
@app.post("/api/generate")
def generate(body: GenerateRequest):
    settings = config.load_settings()
    if body.duration > settings["max_duration"]:
        raise HTTPException(400, f"Длительность больше лимита из настроек ({settings['max_duration']} с)")
    if not (body.prompt.strip() or body.genres or body.lyrics.strip()):
        raise HTTPException(400, "Опишите музыку, выберите жанр или введите текст песни")
    request = body.model_dump()
    warnings = presets.check_conflicts(body.genres, body.moods)
    if body.lyrics.strip():
        request["lyrics"], lyric_warnings = lyrics_tools.normalize(body.lyrics)
        warnings += lyric_warnings
    if body.duration > 240:
        warnings.append("Треки длиннее 4 минут чаще получаются с повторами и «кашей» — надёжнее 1–3 минуты")
    job = jobs.submit(request).to_dict()
    job["warnings"] = warnings
    return job


# ------------------------------------------------------------------ каверы
@app.post("/api/sources")
async def upload_source(request: Request):
    """Тело запроса — сам файл; имя в заголовке X-Filename (URL-encoded). 415 — пусть браузер пришлёт WAV."""
    data = await request.body()
    try:
        return sources.save_upload(data, unquote(request.headers.get("x-filename", "")))
    except sources.UnsupportedAudio as exc:
        raise HTTPException(415, str(exc)) from exc
    except sources.SourceError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/sources")
def list_sources():
    """Загруженные исходники + сколько каверов из каждого сделано (по параметрам треков архива)."""
    used: dict[str, int] = {}
    for track in library.list_tracks("all"):
        req = (track.get("params") or {}).get("request") or {}
        if req.get("task") == "cover" and req.get("source_id"):
            used[req["source_id"]] = used.get(req["source_id"], 0) + 1
    return {"sources": [{**s, "covers": used.get(s["id"], 0)} for s in sources.list_sources()]}


class SourcePatch(BaseModel):
    name: str = Field(..., max_length=120)


@app.patch("/api/sources/{source_id}")
def rename_source(source_id: str, body: SourcePatch):
    try:
        return sources.rename_source(source_id, body.name)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    except sources.SourceError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/sources/{source_id}/audio")
def source_audio(source_id: str):
    try:
        path = sources.source_file(source_id)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    return FileResponse(path, media_type=streaming.media_type(path))


@app.delete("/api/sources/{source_id}")
def delete_source(source_id: str):
    try:
        sources.delete_source(source_id)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    return {"ok": True}


@app.post("/api/cover")
def cover(body: CoverRequest):
    settings = config.load_settings()
    if bool(body.source_id) == bool(body.source_track_id):
        raise HTTPException(400, "Загрузите файл или выберите готовый трек")
    try:
        if body.source_id:
            total = sources.get_source(body.source_id)["duration"]
        else:
            track = library.get_track(body.source_track_id)
            if not track:
                raise KeyError("Трек-исходник не найден")
            library.track_path(track["id"])
            total = track["duration"] or 0
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    end = min(body.end, total) if body.end else total
    length = end - body.start
    if length < sources.MIN_SECONDS:
        raise HTTPException(400, f"Фрагмент слишком короткий — нужно хотя бы {sources.MIN_SECONDS:.0f} с")
    if length > settings["max_duration"] + 1:
        raise HTTPException(400, f"Фрагмент длиннее лимита из настроек ({settings['max_duration']} с) — выделите часть")
    request = body.model_dump()
    request.update(task="cover", duration=round(length, 2), auto_lyrics=False, thinking=False)
    warnings = presets.check_conflicts(body.genres, body.moods)
    if body.lyrics.strip():
        request["lyrics"], lyric_warnings = lyrics_tools.normalize(body.lyrics)
        warnings += lyric_warnings
    if length > 240:
        warnings.append("Фрагменты длиннее 4 минут чаще получаются с «кашей» — надёжнее 1–3 минуты")
    job = jobs.submit(request).to_dict()
    job["warnings"] = warnings
    return job


# ------------------------------------------------------------------ библиотека звучаний
class SampleRequest(BaseModel):
    kind: str = Field(..., pattern="^(genre|mood)$")
    id: str = Field(..., max_length=40)
    replace: bool = False   # True — сгенерировать заново, даже если сэмпл уже есть


@app.get("/api/samples")
def list_samples():
    """Готовые сэмплы {ключ: описание} и сэмплы в работе {ключ: id задачи}; ключ — «вид-id», напр. genre-rock."""
    return {"samples": samples.list_samples(), "pending": jobs.pending_samples(),
            "seconds": samples.SAMPLE_SECONDS, "root": str(samples.SAMPLES_DIR), "revision": samples.revision}


@app.post("/api/samples")
def create_sample(body: SampleRequest):
    try:
        request = samples.build_request(body.kind, body.id)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    k = samples.key(body.kind, body.id)
    pending = jobs.pending_samples().get(k)
    if pending:   # уже в очереди — второй раз не ставим
        return jobs.get(pending).to_dict()
    if k in samples.list_samples() and not body.replace:
        raise HTTPException(409, "Сэмпл уже есть в библиотеке")
    return jobs.submit(request).to_dict()


class SampleAllRequest(BaseModel):
    replace: bool = True   # True — пересоздать и готовые; False — только недостающие


@app.post("/api/samples/all")
def create_all_samples(body: SampleAllRequest):
    """Ставит в очередь сэмплы всех жанров и настроений (кроме уже ждущих в очереди)."""
    pending, have = jobs.pending_samples(), samples.list_samples()
    queued = 0
    for kind, preset_id in samples.all_presets():
        k = samples.key(kind, preset_id)
        if k in pending or (k in have and not body.replace):
            continue
        jobs.submit(samples.build_request(kind, preset_id))
        queued += 1
    return {"queued": queued}


@app.delete("/api/samples")
def delete_all_samples():
    """Удаляет все сэмплы и снимает с очереди ещё не начатые."""
    for job_id in jobs.pending_samples().values():
        job = jobs.get(job_id)
        if job and job.status == "queued":
            jobs.cancel(job_id)
    return {"deleted": samples.delete_all()}


@app.get("/api/samples/{kind}/{preset_id}/audio")
def sample_audio(kind: str, preset_id: str, request: Request):
    try:
        path = samples.sample_file(kind, preset_id)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    return streaming.audio_response(path, request)


@app.delete("/api/samples/{kind}/{preset_id}")
def delete_sample(kind: str, preset_id: str):
    try:
        samples.delete(kind, preset_id)
    except KeyError as exc:
        raise HTTPException(404, exc.args[0]) from exc
    return {"ok": True}


@app.post("/api/samples/reveal")
def reveal_samples():
    """Открывает папку сэмплов в Проводнике."""
    files.reveal(samples.SAMPLES_DIR)
    return {"ok": True}


@app.get("/api/jobs")
def list_jobs():
    """Очередь; revision растут при любом изменении архива и сэмплов, в том числе на диске."""
    return {"jobs": jobs.list(), "engine": engine.status(),
            "library_revision": library.revision, "samples_revision": samples.revision}


@app.delete("/api/jobs/{job_id}")
def cancel_job(job_id: str):
    action = jobs.cancel(job_id)
    if action is None:
        raise HTTPException(409, "Эту задачу нельзя отменить")
    return {"ok": True, "action": action}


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
def list_folders(rating: str = "all", model: str = ALL):
    return _checked(lambda: library.list_folders(rating, model))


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
def list_tracks(folder: str = ALL, q: str = "", rating: str = "all", model: str = ALL):
    """folder: «*» — все треки, пусто — без папки, иначе путь папки. model: «*» — любая, пусто — неизвестна."""
    return {"tracks": _checked(lambda: library.list_tracks(folder, q, rating, model))}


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
