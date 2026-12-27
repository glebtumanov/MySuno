"""Очередь задач: один фоновый поток (GPU один), прогресс доступен через polling.

Очередь хранится в data/queue.json и переживает перезапуск: ожидающие задачи продолжаются сами, а та, что выполнялась,
становится прерванной — её параметры целы, и её можно начать заново (retry).

Порядок задаёт список, как его видит пользователь: сверху вниз от последней начатой задачи, а когда ниже ждать нечего —
снова сверху. Новые задачи добавляются вниз, переставить любую можно вручную (move), начать вне очереди — run_now.

Очередь можно остановить (pause) и возобновить (resume). Остановленная не берёт новых песен, в том числе после перезапуска;
добавлять их в неё можно.
"""
from __future__ import annotations

import contextlib
import json
import re
import shutil
import threading
import time
import traceback
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from . import __version__, caption, config, files, metadata, presets
from .engine import Cancelled, Engine
from .library import Library

HISTORY_LIMIT = 30         # сколько закончившихся ничем задач (ошибка, отмена) помнить
CLOSE_TIMEOUT = 5          # с: сколько ждать остановки генерации при выключении сервера
STAGES = {"queued": "В очереди", "done": "Готово", "error": "Ошибка", "cancelled": "Отменено", "interrupted": "Прервано"}
RETRYABLE = ("interrupted", "error", "cancelled")


@dataclass
class Job:
    id: str
    kind: str                       # generate | load
    request: dict[str, Any]
    status: str = "queued"          # queued | running | done | error | cancelled | interrupted (сервер выключили)
    progress: float = 0.0
    stage: str = STAGES["queued"]
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    error: str | None = None
    track_ids: list[str] = field(default_factory=list)
    heard: set[str] = field(default_factory=set)   # послушанные из track_ids
    stopping: bool = False          # пользователь нажал «Остановить»
    requeue: bool = False           # прервана остановкой всей очереди: вернётся на своё место и потом начнётся заново
    urgent: bool = False            # «Запустить немедленно»: пойдёт сразу после текущей, даже если очередь остановлена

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
            "track_ids": list(self.track_ids),
            "unheard": self.unheard(),
            "elapsed": round(end - self.started_at, 1) if self.started_at else 0,
            "created_at": self.created_at,
            "title": _job_title(self),
            "stopping": self.stopping or self.requeue,
            "urgent": self.urgent and self.status == "queued",
            "cost": self._cost(),
        }

    def _cost(self) -> dict[str, Any] | None:
        """От чего зависит время генерации: по этому интерфейс считает, когда закончится очередь."""
        if self.kind != "generate" or self.status not in ("queued", "running"):
            return None
        return {**{k: self.request.get(k) for k in ("duration", "steps")},
                "sung": not caption.is_instrumental(self.request)}

    def unheard(self) -> list[str]:
        return [i for i in self.track_ids if i not in self.heard]

    def set_status(self, status: str) -> None:
        self.status, self.stage = status, STAGES[status]

    def reset(self) -> None:
        """Обратно в очередь, как только что созданная. Треки прошлой попытки, если были, остаются в архиве."""
        self.set_status("queued")
        self.progress, self.started_at, self.finished_at, self.error = 0.0, None, None, None
        self.stopping = self.requeue = self.urgent = False
        self.track_ids, self.heard = [], set()

    def dump(self) -> dict[str, Any]:
        return {**{k: getattr(self, k) for k in _SAVED}, "heard": sorted(self.heard)}

    @classmethod
    def restore(cls, raw: dict[str, Any], library: Library) -> Job:
        """Задача из файла; исключение — запись испорчена."""
        if not re.fullmatch("[0-9a-f]{12}", raw["id"]) or not isinstance(raw["request"], dict):
            raise ValueError("не похоже на задачу")
        job = cls(kind="generate", **{k: raw[k] for k in _SAVED if k in raw}, heard=set(raw.get("heard") or ()))
        # пока сервер не работал, файлы могли удалить
        job.track_ids = [i for i in job.track_ids if isinstance(i, str) and library.get_track(i)]
        if job.status == "running":     # сервер выключился посреди генерации
            shutil.rmtree(config.TMP_DIR / job.id, ignore_errors=True)
            job.status = ("done" if job.track_ids else "cancelled" if job.stopping else "queued" if job.requeue
                          else "interrupted")
            job.requeue = False
            job.started_at = None       # сколько она успела поработать, уже не важно
        job.set_status(job.status)      # неизвестный статус — KeyError
        job.to_dict()                   # значения не тех типов обнаружатся здесь, а не при каждом опросе
        return job


_SAVED = ("id", "request", "status", "created_at", "started_at", "finished_at", "error", "track_ids", "stopping",
          "requeue", "urgent")


def _job_title(job: Job) -> str:
    if job.kind == "load":
        return "Загрузка модели"
    req = job.request
    return ((req.get("title") or "").strip() or _auto_title(req))[:60]


class JobManager:
    """store — файл, в котором очередь переживает перезапуск. Задачи выполняются после start()."""

    def __init__(self, engine: Engine, library: Library, get_settings, store: Path) -> None:
        self.engine = engine
        self.library = library
        self.get_settings = get_settings
        self._store = store
        self._jobs: dict[str, Job] = {}                  # в порядке списка, сверху вниз
        self._cursor: str | None = None                  # последняя начатая песня: следующую ищем от неё вниз (None — сверху)
        self._lock = threading.Condition()               # уведомляет поток о новой работе
        self._closing = False
        self._paused = False                             # очередь остановлена: новые песни не начинаются
        self._restore()
        library.on_removed = self.forget_track           # файл удалён — из очереди трек тоже уходит
        library.on_folder_moved = self.folder_moved
        self._thread = threading.Thread(target=self._worker, name="job-worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        """Выключение сервера: текущая генерация прерывается, но остаётся в очереди."""
        with self._lock:
            self._closing = True
            if any(j.status == "running" and j.kind == "generate" for j in self._jobs.values()):
                self.engine.request_cancel()
            self._save()
            self._lock.notify_all()
        if self._thread.is_alive():
            self._thread.join(CLOSE_TIMEOUT)   # не успела — в файле она «running», и _restore поймёт, что её прервали

    # ---- хранение ----
    def _save(self) -> None:
        """Вызывать под блокировкой после каждого изменения, которое должно пережить перезапуск."""
        data = {"paused": self._paused, "cursor": self._cursor,
                "jobs": [j.dump() for j in self._jobs.values() if j.kind == "generate"]}
        try:
            files.write_text(self._store, json.dumps(data))
        except OSError as exc:   # диск полон или файл занят: очередь работает дальше, запишется со следующим изменением
            logger.warning("Очередь не сохранена: {}", exc)

    def _restore(self) -> None:
        try:
            data = json.loads(files.read_text(self._store))   # файл занят — ошибка запуска: иначе очередь затёрлась бы
            raw = list(data["jobs"])
        except FileNotFoundError:
            return
        except (ValueError, KeyError, TypeError) as exc:
            logger.warning("Очередь не прочитана, начинаю новую (прежняя — в queue.bak): {}", exc)
            with contextlib.suppress(OSError):
                self._store.replace(self._store.with_suffix(".bak"))
            return
        self._paused = data.get("paused") is True
        for item in raw:
            try:
                job = Job.restore(item, self.library)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                logger.warning("Задача из сохранённой очереди пропущена: {}", exc)
                continue
            self._jobs[job.id] = job
        cursor = data.get("cursor")
        self._cursor = cursor if isinstance(cursor, str) and cursor in self._jobs else None
        for job in list(self._jobs.values()):
            if job.status == "done" and not job.track_ids:
                self._remove(job.id)
        self._save()

    # ---- API ----
    def submit(self, request: dict[str, Any], kind: str = "generate") -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, request=request)
        with self._lock:
            self._jobs[job.id] = job
            self._trim()
            self._save()
            self._lock.notify_all()
        return job

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            # успешные задачи загрузки модели — служебные, в очереди их не показываем
            return [j.to_dict() for j in self._jobs.values() if not (j.kind == "load" and j.status == "done")]

    def pending(self) -> bool:
        """Есть ли задачи, которые пойдут в работу без участия пользователя."""
        with self._lock:
            return self._ready() is not None

    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self, finish_current: bool) -> None:
        """Останавливает очередь: после текущей песни (finish_current) или сразу — тогда она вернётся в очередь и начнётся заново."""
        with self._lock:
            self._paused = True
            for waiting in self._jobs.values():
                waiting.urgent = False     # «остановить» относится и к тем, что запущены вне очереди
            job = self._running()
            if job and not finish_current and not job.stopping:
                job.requeue, job.stage = True, "Останавливаю…"
                self.engine.request_cancel()
            self._save()

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self._save()
            self._lock.notify_all()

    def cancel(self, job_id: str) -> str | None:
        """Отменяет задачу в очереди, останавливает выполняющуюся или убирает завершённую из списка.

        Возвращает выполненное действие: "cancelled" | "stopping" | "removed" (None — задачи нет).
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            if job.status == "queued":
                job.set_status("cancelled")
                job.finished_at = time.time()
                action = "cancelled"
            elif job.status == "running":
                if job.kind != "generate":
                    return None   # загрузку модели прерывать нельзя
                job.stopping, job.requeue, job.stage = True, False, "Останавливаю…"
                self.engine.request_cancel()
                action = "stopping"
            else:
                self._remove(job_id)
                action = "removed"
            self._save()
            return action

    def retry(self, job_id: str) -> bool:
        """Начинает задачу заново с теми же параметрами; False — такой нет или она не остановлена."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.kind != "generate" or job.status not in RETRYABLE:
                return False
            job.reset()
            self._save()
            self._lock.notify_all()
            return True

    def move(self, job_id: str, before: str | None) -> bool:
        """Ставит задачу перед другой (None — в конец списка); False — одной из них уже нет."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or (before is not None and before not in self._jobs):
                return False
            if before != job_id:
                job.urgent = False         # место, выбранное вручную, важнее прежнего «запустить немедленно»
                self._place(job, before)
                self._save()
            return True

    def run_now(self, job_id: str) -> bool:
        """Начинает ждущую задачу сразу после текущей. В списке она встаёт на это же место, и дальше очередь идёт как шла.

        Остановленная очередь выполнит только её. False — такой задачи нет или она не ждёт.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.kind != "generate" or job.status != "queued":
                return False
            running, order = self._running(), [i for i in self._jobs if i != job_id]
            if running and not running.requeue:
                after = order.index(running.id) + 1
                self._place(job, order[after] if after < len(order) else None)
            elif following := running or next((j for j in self._ahead() if j.status == "queued" and j is not job), None):
                self._place(job, following.id)
            job.urgent = True
            self._save()
            self._lock.notify_all()
            return True

    def mark_heard(self, track_id: str) -> None:
        with self._lock:
            for job in self._jobs.values():
                if track_id in job.unheard():
                    job.heard.add(track_id)
                    self._save()

    def forget_track(self, track_id: str) -> None:
        self.forget_tracks([track_id])

    def forget_tracks(self, track_ids: Iterable[str]) -> None:
        """Убирает треки из списка очереди (дизлайк, удаление, очистка списка); опустевшая готовая задача исчезает."""
        gone, changed = set(track_ids), False
        with self._lock:
            for job in list(self._jobs.values()):
                if gone.isdisjoint(job.track_ids):
                    continue
                changed = True
                job.track_ids = [i for i in job.track_ids if i not in gone]
                job.heard -= gone
                if not job.track_ids and job.status == "done":
                    self._remove(job.id)
            if changed:
                self._save()

    def folder_moved(self, old: str, new: str) -> None:
        """Папку переименовали: ещё не готовые треки сохранятся в неё же."""
        with self._lock:
            for job in self._jobs.values():
                folder = job.request.get("folder") or ""
                if job.status != "done" and (folder == old or folder.startswith(old + "/")):
                    job.request["folder"] = new + folder[len(old):]
            self._save()

    def _trim(self) -> None:
        """Сами из списка уходят только старые задачи без песен. Песни, и послушанные тоже, убирает лишь пользователь."""
        spare = [j for j in self._jobs.values() if j.status in ("done", "error", "cancelled") and not j.track_ids]
        for job in sorted(spare, key=lambda j: j.finished_at or 0)[:-HISTORY_LIMIT]:
            self._remove(job.id)

    # ---- порядок (вызывать под блокировкой) ----
    def _running(self) -> Job | None:
        return next((j for j in self._jobs.values() if j.status == "running" and j.kind == "generate"), None)

    def _ahead(self) -> list[Job]:
        """Все задачи по порядку выполнения: от последней начатой (её могли вернуть в очередь) вниз, затем сверху до неё."""
        ids = list(self._jobs)
        start = ids.index(self._cursor) if self._cursor else 0
        return [self._jobs[i] for i in ids[start:] + ids[:start]]

    def _place(self, job: Job, before: str | None) -> None:
        order = [j for j in self._jobs.values() if j is not job]
        order.insert(next((i for i, j in enumerate(order) if j.id == before), len(order)), job)
        self._jobs = {j.id: j for j in order}

    def _remove(self, job_id: str) -> None:
        if job_id == self._cursor:         # очередь продолжится с того же места — со следующей за убранной
            ids = list(self._jobs)
            self._cursor = next(iter(ids[ids.index(job_id) + 1:]), None)
        del self._jobs[job_id]

    # ---- worker ----
    def _ready(self) -> Job | None:
        """Следующая задача. Остановленная очередь не держит загрузку модели: её просят отдельно, в настройках."""
        waiting = [j for j in self._ahead() if j.status == "queued"]
        return next((j for j in waiting if j.urgent), None) or next(
            (j for j in waiting if not self._paused or j.kind == "load"), None)

    def _next(self) -> Job | None:
        """Ждёт и берёт следующую задачу; None — сервер выключается."""
        with self._lock:
            while not self._closing:
                if job := self._ready():
                    self.engine.reset_cancel()
                    job.status, job.started_at, job.stage = "running", time.time(), "Запуск…"
                    job.urgent = False
                    if job.kind == "generate":
                        self._cursor = job.id
                    self._save()
                    return job
                self._lock.wait()
        return None

    def _worker(self) -> None:
        while job := self._next():
            def progress(value: float, desc: str, _job: Job = job) -> None:
                _job.progress = max(_job.progress, min(1.0, value))
                if not (_job.stopping or _job.requeue):
                    _job.stage = desc

            status, error = "done", None
            try:
                if job.kind == "load":
                    self.engine.ensure_loaded(self.get_settings(), progress)
                else:
                    self._run_generate(job, progress)
            except Cancelled:
                status = "cancelled"
            except Exception as exc:  # noqa: BLE001
                logger.error("Задача {} упала: {}\n{}", job.id, exc, traceback.format_exc())
                status, error = "error", str(exc) or type(exc).__name__
            with self._lock:
                if status == "cancelled" and job.requeue:
                    job.reset()
                    self._save()
                    continue
                job.requeue = False
                if self._closing and status != "done" and not job.stopping:
                    status, error, job.started_at = "interrupted", None, None
                job.set_status(status)
                job.error, job.finished_at = error, time.time()
                if status == "done":
                    job.progress = 1.0
                self._save()

    def _run_generate(self, job: Job, progress) -> None:
        settings = self.get_settings()
        req = job.request
        tmp = config.TMP_DIR / job.id
        try:
            result = self.engine.generate(req, settings, progress, tmp)
            progress(0.99, "Сохранение трека…")
            title = (req.get("title") or "").strip() or _auto_title(req)
            # папку берём в последний момент: за время генерации её могли переименовать; занятое название → «… 1», «… 2»
            track = self.library.add_file(Path(result["track"]["path"]), title=title, folder=req.get("folder") or "",
                                          meta=_track_meta(req, result))
            with self._lock:
                job.track_ids.append(track["id"])
                self._save()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _track_meta(req: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """Запись, которая сохранится внутри файла: всё, что нужно, чтобы понять и повторить генерацию."""
    track = result["track"]
    params = {
        "request": req, "description_en": result["description_en"], "plan": result["plan"], "stages": result["stages"],
        # фактические параметры этого трека (seed, шаги, BPM и тональность от LM…) и настройки движка на момент генерации
        "generation": track["generation"],
    }
    params = json.loads(json.dumps(params, ensure_ascii=False, default=str))
    return metadata.build(track_id=uuid.uuid4().hex[:16], duration=track["duration"], seed=track["seed"],
                          gen_seconds=result["gen_seconds"], prompt=req.get("prompt", ""), caption=result["caption"],
                          lyrics=result["lyrics"], params=params, app_version=__version__)


def _auto_title(req: dict[str, Any]) -> str:
    labels = {i: l for i, l, _ in presets.GENRES}
    genres = [labels[g] for g in req.get("genres", []) if g in labels]
    if genres:   # название по умолчанию — жанры
        return ", ".join(genres[:3])
    prompt = (req.get("prompt") or "").strip()
    if prompt:
        return prompt[:40] + ("…" if len(prompt) > 40 else "")
    return "Без названия"
