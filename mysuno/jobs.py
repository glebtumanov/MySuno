"""Очередь задач: один фоновый поток (GPU один), прогресс доступен через polling."""
from __future__ import annotations

import json
import queue
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from . import __version__, config, metadata, presets, samples, sources
from .engine import AceEngine, Cancelled
from .library import Library

HISTORY_LIMIT = 30


@dataclass
class Job:
    id: str
    kind: str                       # generate | load
    request: dict[str, Any]
    status: str = "queued"          # queued | running | done | error | cancelled
    progress: float = 0.0
    stage: str = "В очереди"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    track_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        now = time.time()
        end = self.finished_at or now
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "progress": round(self.progress, 3),
            "stage": self.stage,
            "error": self.error,
            "track_ids": self.track_ids,
            "elapsed": round(end - self.started_at, 1) if self.started_at else 0,
            "created_at": self.created_at,
            "title": _job_title(self),
            "sample": self.request.get("sample"),   # сэмпл библиотеки: {kind, id}; в архив не попадает
        }


def _job_title(job: Job) -> str:
    if job.kind == "load":
        return "Загрузка моделей"
    req = job.request
    return ((req.get("title") or "").strip() or _auto_title(req))[:60]


class JobManager:
    def __init__(self, engine: AceEngine, library: Library, get_settings) -> None:
        self.engine = engine
        self.library = library
        self.get_settings = get_settings
        self._q: queue.Queue[Job] = queue.Queue()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        library.on_removed = self.forget_track           # файл удалён — из очереди трек тоже уходит
        library.on_folder_moved = self.folder_moved
        self._thread = threading.Thread(target=self._worker, name="job-worker", daemon=True)
        self._thread.start()

    # ---- API ----
    def submit(self, request: dict[str, Any], kind: str = "generate") -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, request=request)
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
            self._trim()
        self._q.put(job)
        return job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = (self._jobs[i] for i in reversed(self._order))
            # успешные задачи загрузки моделей — служебные, в очереди их не показываем
            return [j.to_dict() for j in jobs if not (j.kind == "load" and j.status == "done")]

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def pending_samples(self) -> dict[str, str]:
        """{ключ сэмпла: id задачи} для сэмплов, которые ждут в очереди или генерируются."""
        with self._lock:
            return {samples.key(s["kind"], s["id"]): j.id for j in self._jobs.values()
                    if (s := j.request.get("sample")) and j.status in ("queued", "running")}

    def cancel(self, job_id: str) -> str | None:
        """Отменяет задачу в очереди, останавливает выполняющуюся или убирает завершённую из списка.

        Возвращает выполненное действие: "cancelled" | "stopping" | "removed" (None — задачи нет).
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            if job.status == "queued":
                job.status, job.stage, job.finished_at = "cancelled", "Отменено", time.time()
                return "cancelled"
            if job.status == "running":
                if job.kind != "generate":
                    return None   # загрузку моделей прерывать нельзя
                job.stage = "Останавливаю…"
                self.engine.request_cancel()
                return "stopping"
            self._jobs.pop(job_id, None)
            self._order.remove(job_id)
            return "removed"

    def forget_track(self, track_id: str) -> None:
        """Убирает трек из готовых задач очереди (дизлайк или удаление); опустевшая готовая задача исчезает."""
        with self._lock:
            for job_id in list(self._order):
                job = self._jobs[job_id]
                if track_id not in job.track_ids:
                    continue
                job.track_ids.remove(track_id)
                if not job.track_ids and job.status == "done":
                    self._jobs.pop(job_id, None)
                    self._order.remove(job_id)

    def folder_moved(self, old: str, new: str) -> None:
        """Папку переименовали: ещё не готовые треки сохранятся в неё же."""
        with self._lock:
            for job in self._jobs.values():
                folder = job.request.get("folder") or ""
                if job.status in ("queued", "running") and (folder == old or folder.startswith(old + "/")):
                    job.request["folder"] = new + folder[len(old):]

    def _trim(self) -> None:
        finished = [i for i in self._order if self._jobs[i].status in ("done", "error", "cancelled")]
        for i in finished[: max(0, len(self._order) - HISTORY_LIMIT)]:
            self._jobs.pop(i, None)
            self._order.remove(i)

    # ---- worker ----
    def _worker(self) -> None:
        while True:
            job = self._q.get()
            if job.status == "cancelled":
                continue
            job.status, job.started_at, job.stage = "running", time.time(), "Запуск…"

            def progress(value: float, desc: str, _job: Job = job) -> None:
                _job.progress = max(_job.progress, min(1.0, value))
                _job.stage = desc

            try:
                if job.kind == "load":
                    self.engine.ensure_loaded(self.get_settings(), progress)
                else:
                    self._run_generate(job, progress)
                job.progress, job.status, job.stage = 1.0, "done", "Готово"
            except Cancelled:
                job.status, job.stage = "cancelled", "Отменено"
            except Exception as exc:  # noqa: BLE001
                logger.error("Задача {} упала: {}\n{}", job.id, exc, traceback.format_exc())
                job.status, job.error, job.stage = "error", str(exc) or type(exc).__name__, "Ошибка"
            finally:
                job.finished_at = time.time()

    def _run_generate(self, job: Job, progress) -> None:
        settings = self.get_settings()
        req = job.request
        tmp = config.TMP_DIR / job.id
        try:
            if req.get("task") == "cover":
                progress(0.01, "Подготовка исходника…")
                src, length = sources.cut_segment(self._source_path(req), req.get("start") or 0, req.get("end"), tmp)
                req = {**req, "_src_path": str(src), "duration": round(length, 2)}
            self._generate_and_store(job, req, settings, progress, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _source_path(self, req: dict[str, Any]) -> Path:
        if req.get("source_id"):
            try:
                return sources.source_file(req["source_id"])
            except KeyError as exc:
                raise sources.SourceError("Файл-исходник удалён") from exc
        try:
            return self.library.track_path(req.get("source_track_id") or "")
        except KeyError as exc:
            raise sources.SourceError("Трек-исходник удалён из архива") from exc

    def _generate_and_store(self, job: Job, req: dict[str, Any], settings: dict[str, Any], progress,
                            tmp: Path) -> None:
        result = self.engine.generate(req, settings, progress, tmp)
        if req.get("sample"):
            progress(0.99, "Сохранение в библиотеку…")
            self._store_sample(req, result)
            return
        progress(0.99, "Сохранение в архив…")

        title = (req.get("title") or "").strip() or _auto_title(req)
        n = len(result["tracks"])
        for i, t in enumerate(result["tracks"], start=1):
            # папку берём из задачи: за время генерации её могли переименовать; занятое название → «… 1», «… 2»
            track = self.library.add_file(Path(t["path"]), title=title, folder=job.request.get("folder") or "",
                                          meta=_track_meta(req, result, t, i, n))
            job.track_ids.append(track["id"])

    @staticmethod
    def _store_sample(req: dict[str, Any], result: dict[str, Any]) -> None:
        t = result["tracks"][0]
        instrumental = presets.is_instrumental(req.get("vocal") or "auto")
        samples.store(req["sample"]["kind"], req["sample"]["id"], Path(t["path"]), {
            **_track_meta(req, result, t, 1, 1),
            "instrumental": instrumental,
            "language": None if instrumental else req.get("vocal_language") or "ru",
        })


def _track_meta(req: dict[str, Any], result: dict[str, Any], t: dict[str, Any], index: int, count: int) -> dict[str, Any]:
    """Запись, которая сохранится внутри файла: всё, что нужно, чтобы понять и повторить генерацию."""
    params = {
        "request": {k: v for k, v in req.items() if not k.startswith("_")}, "negative": result["negative"],
        "description_en": result["description_en"], "plan": result["plan"],
        "stages": result.get("stages"), "time_costs": _round_costs(result.get("time_costs")),
        "score": t.get("score"), "method": t.get("method"), "cover": _cover_info(req, result, t),
        # фактические параметры генерации этого трека: всё, что ушло в ACE (seed, шаги, CFG, BPM и
        # тональность от LM…), метаданные LM, конфиг батча и настройки движка на момент генерации
        "generation": {"ace": t.get("ace") or {}, **(t.get("generation") or result.get("generation") or {})},
        "batch_index": index, "batch_size": count, "ranked": result.get("ranked", False),
    }
    params = json.loads(json.dumps(params, ensure_ascii=False, default=str))
    return metadata.build(track_id=uuid.uuid4().hex[:16], duration=t["duration"], seed=t.get("seed"),
                          gen_seconds=result["gen_seconds"], prompt=req.get("prompt", ""), caption=result["caption"],
                          lyrics=result["lyrics"], params=params, app_version=__version__)


def _cover_info(req: dict[str, Any], result: dict[str, Any], track: dict[str, Any]) -> dict[str, Any] | None:
    """Параметры, специфичные для кавера: исходник, фрагмент, способ этого трека и что LM услышала в исходнике."""
    if req.get("task") != "cover":
        return None
    start = float(req.get("start") or 0)
    length = float(req.get("duration") or 0)
    return {
        **(result.get("cover") or {}),
        "method": track.get("method"),
        "source_id": req.get("source_id"),
        "source_track_id": req.get("source_track_id"),
        "source_name": req.get("source_name"),
        "start": round(start, 2),
        "end": round(start + length, 2),
        "length": round(length, 2),
        "strength": req.get("cover_strength"),
        "noise": req.get("cover_noise"),
    }


def _round_costs(costs: dict[str, Any] | None) -> dict[str, float]:
    return {k: round(v, 2) for k, v in (costs or {}).items() if isinstance(v, (int, float))}


def _auto_title(req: dict[str, Any]) -> str:
    if req.get("task") == "cover":
        return f"Кавер – {(req.get('source_name') or 'исходник')[:50]}"
    labels = {i: l for i, l, _ in presets.GENRES}
    genres = [labels[g] for g in req.get("genres", []) if g in labels]
    if genres:   # название по умолчанию — жанры
        return ", ".join(genres[:3])
    prompt = (req.get("prompt") or "").strip()
    if prompt:
        return prompt[:40] + ("…" if len(prompt) > 40 else "")
    return "Без названия"
