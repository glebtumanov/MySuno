"""Движок: загрузка ACE Music V1 Flash, генерация песен, проверка и выбор лучшего варианта."""
from __future__ import annotations

import os
import random
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
from loguru import logger

from . import caption as captions
from . import config, ending, flash, flash_wsl, quality, sung
from .hardware import hardware

ProgressCb = Callable[[float, str], None]

RATE = 48000               # Гц: частота, в которой модель отдаёт звук
MAX_BATCH = 16             # вариантов на один трек
MAX_NOISE_RETRIES = 2
NOISE_RATIO_LIMIT = 0.25   # доля 10-с окон с флэтностью > 0.15, после которой результат считаем «кашей»
NOISE_FLAT_LIMIT = 0.10    # или медианная флэтность по треку
STATIC_LIMIT = 0.60        # доля почти неизменных соседних 10-с окон = «дрон» (у нормальных треков < 0.3)
STATIC_GENRES = frozenset({"ambient", "lofi", "classical"})   # здесь статичность — норма
SCORER_VRAM_GB = 4.5       # столько должно быть свободно, чтобы оценивать на видеокарте


class EngineError(RuntimeError):
    """Ожидаемая ошибка движка с понятным пользователю сообщением."""


class Cancelled(Exception):
    """Пользователь отменил генерацию."""


_FATAL_CUDA = ("device-side assert", "illegal memory access", "cuda error", "cublas_status", "unspecified launch failure")


def resolve_plan(settings: dict[str, Any], safe: bool = False) -> dict[str, Any]:
    """Настройки → параметры загрузки модели. safe — повтор после нехватки видеопамяти."""
    if not hardware()["cuda"]:
        raise EngineError("ACE Music V1 Flash работает только на видеокарте NVIDIA с поддержкой CUDA")
    wsl = settings["flash_engine"] == "auto" and flash_wsl.installed()
    return {"dit": flash.MODEL, "lm": flash.LM_NAME, "backend": "vllm" if wsl else "cuda-graph",
            "offload": safe or settings["offload"] == "on", "flash_loops": settings["flash_loops"],
            "flash_engine": "wsl" if wsl else "windows"}


class Engine:
    """Держит модель загруженной между задачами. Сама модель живёт в отдельных процессах (flash.py, flash_wsl.py)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.flash: flash.Flash | flash_wsl.FlashWsl | None = None
        self.plan: dict[str, Any] | None = None        # фактически загруженная конфигурация
        self._requested: dict[str, Any] | None = None  # план до загрузки (для сравнения с настройками)
        self._safe_mode = False                        # включается после нехватки VRAM
        self._cancel = threading.Event()               # запрос отмены текущей генерации
        self._fatal: str | None = None                 # фатальная ошибка CUDA: помогает только перезапуск процесса
        self.state = "unloaded"      # unloaded | loading | ready | error
        self.last_error: str | None = None
        self.load_seconds: float | None = None
        self.warmup_seconds: float | None = None

    # ---- отмена ----
    def request_cancel(self) -> None:
        """Просит текущую генерацию остановиться."""
        self._cancel.set()

    def reset_cancel(self) -> None:
        """Забывает прошлую отмену. Вызывается до начала задачи: отмена, пришедшая сразу после старта, не потеряется."""
        self._cancel.clear()

    def check_cancel(self) -> None:
        if self._cancel.is_set():
            raise Cancelled()

    # ---- загрузка ----
    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "plan": self.plan,
            "error": self.last_error,
            "fatal": self._fatal is not None,
            "load_seconds": self.load_seconds,
            "warmup_seconds": self.warmup_seconds,
        }

    def busy(self) -> bool:
        if self._lock.acquire(blocking=False):
            self._lock.release()
            return False
        return True

    def unload(self, reset_safe: bool = True) -> None:
        with self._lock:
            if reset_safe:
                self._safe_mode = False
            self._release()
            self.state = "unloaded"
            self.plan = None
            self._requested = None

    def _release(self) -> None:
        if self.flash is not None:
            try:
                self.flash.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Flash close: {}", exc)
        self.flash = None
        quality.release()

    def ensure_loaded(self, settings: dict[str, Any], progress: ProgressCb) -> None:
        with self._lock:
            if self._fatal:
                raise EngineError(self._fatal)
            plan = resolve_plan(settings, safe=self._safe_mode)
            alive = not isinstance(self.flash, flash_wsl.FlashWsl) or self.flash.alive()   # WSL2 могли выключить
            if self.state == "ready" and self._requested == plan and alive:
                return
            requested = dict(plan)
            self.state = "loading"
            self.last_error = None
            started = time.time()
            try:
                self._release()
                self._load(plan, progress)
            except Exception as exc:
                self.state = "error"
                self.last_error = str(exc)
                self._release()
                raise
            self.plan = plan
            self._requested = requested
            self.load_seconds = round(time.time() - started, 1)
            logger.info("Модель загружена за {} с, план: {}", self.load_seconds, plan)
            self._warmup(progress)
            self.state = "ready"   # «готово» только после прогрева, чтобы статус не обманывал

    def _load(self, plan: dict[str, Any], progress: ProgressCb) -> None:
        """Flash в WSL2, а если она не поднялась — запасной вариант для Windows (план правится под фактический)."""
        if not flash.installed():
            raise EngineError("ACE Music V1 Flash не установлена. Выполните в папке MySuno: "
                              "powershell -ExecutionPolicy Bypass -File setup.ps1")
        options = {"low_vram": plan["offload"], "loops": plan["flash_loops"]}
        if plan["flash_engine"] == "wsl":
            try:
                progress(0.05, "Загрузка модели в WSL2…")
                self.flash = flash_wsl.FlashWsl(**options)
                self.flash.wait_ready()
                return
            except Exception as exc:  # noqa: BLE001 — любая причина, лишь бы песня получилась
                logger.warning("Flash в WSL2 не запустилась, беру вариант для Windows: {}", exc)
                plan.update(flash_engine="windows", backend="cuda-graph", flash_note=str(exc))
                self._release()
        progress(0.05, "Загрузка модели…")
        self.flash = flash.Flash(**options)
        self.flash.wait_ready()

    def _warmup(self, progress: ProgressCb) -> None:
        """Короткая песня вхолостую: захват CUDA-графа LM и ядра DiT/декодера."""
        progress(0.9, "Прогрев модели…")
        t = time.time()
        tmp = config.TMP_DIR / f"flash-warmup-{os.getpid()}"
        try:
            self.flash.generate({"caption": "ambient, soft pads, instrumental", "duration": 6, "seed": 1, "abc": False},
                                tmp, cancelled=threading.Event(), progress=lambda *_: None)
        except Exception as exc:  # noqa: BLE001 — прогрев необязателен
            logger.warning("Прогрев не удался: {}", exc)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.warmup_seconds = round(time.time() - t, 1)
        logger.info("Прогрев завершён за {} с", self.warmup_seconds)

    def _note_if_fatal(self, exc: BaseException) -> bool:
        """Фатальная ошибка CUDA необратима в рамках процесса — запоминаем и просим перезапуск."""
        text = f"{type(exc).__name__} {exc}".lower()
        if any(marker in text for marker in _FATAL_CUDA) and not _is_oom(exc):
            self._fatal = ("Критическая ошибка CUDA — контекст видеокарты повреждён. "
                           "Закройте окно сервера и запустите run.bat заново.")
            self.state, self.last_error = "error", self._fatal
            logger.error("Фатальная ошибка CUDA: {}", exc)
            return True
        return False

    # ---- генерация ----
    def generate(self, req: dict[str, Any], settings: dict[str, Any], progress: ProgressCb,
                 out_dir: Path) -> dict[str, Any]:
        """Выполняет задачу; возвращает {"tracks": [...], "caption", "lyrics", ...}."""
        try:
            return self._generate_or_retry(req, settings, progress, out_dir)
        finally:
            quality.release()        # память видеокарты нужна модели, а не оценщикам

    def _generate_or_retry(self, req: dict[str, Any], settings: dict[str, Any], progress: ProgressCb,
                           out_dir: Path) -> dict[str, Any]:
        """Если процесс модели умер или не хватило видеопамяти, модель загружается заново и задача повторяется один раз."""
        try:
            return self._generate(req, settings, progress, out_dir)
        except Cancelled:
            raise
        except flash_wsl.HostDied as exc:
            self.unload(reset_safe=False)
            if self._cancel.is_set():
                raise Cancelled() from exc
            logger.warning("{} — загружаю модель заново и повторяю", exc)
        except Exception as exc:  # noqa: BLE001
            if self._note_if_fatal(exc):
                raise EngineError(self._fatal) from exc
            if not _is_oom(exc):
                raise
            logger.warning("Нехватка VRAM — перезагружаю модель в экономном режиме")
            self.unload(reset_safe=False)
            self._safe_mode = True   # остаёмся в нём, пока пользователь не нажмёт «Выгрузить»
        quality.release()
        return self._generate(req, settings, progress, out_dir)

    def _generate(self, req: dict[str, Any], settings: dict[str, Any], progress: ProgressCb,
                  out_dir: Path) -> dict[str, Any]:
        """Варианты делаются по одному, у каждого свой seed: любой можно повторить отдельно."""
        with self._lock:
            started = time.time()
            stages: dict[str, float] = {}
            progress(0.01, "Подготовка запроса…")
            instrumental = captions.is_instrumental(req)
            caption, description_en = captions.compose(req, settings)
            lyrics = "[Instrumental]" if instrumental else req["lyrics"].strip()
            stages["translate"] = round(time.time() - started, 2)
            self.ensure_loaded(settings, lambda value, desc: progress(0.01 + 0.04 * value, desc))   # дальше — сама песня
            stages["prepare"] = round(time.time() - started - stages["translate"], 2)
            if len(caption) + len(lyrics) > flash.MAX_TEXT:
                raise EngineError(f"Описание и текст песни вместе длиннее {flash.MAX_TEXT} символов — сократите их")

            batch = max(1, min(MAX_BATCH, int(req.get("batch") or 1)))
            ranked = bool(req.get("rank")) and batch > 1
            seed = req.get("seed")
            fixed_seed = seed is not None and int(seed) >= 0
            retries = MAX_NOISE_RETRIES if req.get("guard", True) and batch == 1 and not fixed_seed else 0
            options = {"caption": caption, "lyrics": lyrics, **flash.request_options(req, settings)}
            out_format = req.get("format") or settings["audio_format"]
            out_dir.mkdir(parents=True, exist_ok=True)
            tracks, retries_used = [], 0
            render_started = time.time()
            for i in range(batch):
                def report(value: float, desc: str, _i: int = i) -> None:
                    progress(0.05 + 0.85 * (_i + value) / batch, f"{desc} ({_i + 1}/{batch})" if batch > 1 else desc)

                work = out_dir / f"session-{i}"
                song = {**options, "seed": (int(seed) + i) % 2**32 if fixed_seed else random.randrange(2**32)}
                result, used = self._render(song, work, report, retries, bool(STATIC_GENRES & set(req.get("genres") or [])))
                retries_used += used
                audio, tail = self._finish(result, song, req, work / "longer", report, instrumental)
                path = out_dir / f"track-{i}.{out_format}"
                flash.save(audio, path)
                tracks.append(self._track(path, audio, result, tail, req, settings))
            stages["generate_music"] = round(time.time() - render_started, 2)
            stages["noise_retries"] = retries_used

            if ranked:
                rank_started = time.time()
                self._rank(tracks, "" if instrumental else lyrics, caption, progress)
                stages["rank"] = round(time.time() - rank_started, 2)
                if not req.get("keep_all"):
                    for track in tracks[1:]:
                        Path(track["path"]).unlink(missing_ok=True)
                    tracks = tracks[:1]
            stages["total"] = round(time.time() - started, 2)
            return {"tracks": tracks, "ranked": ranked, "stages": stages, "caption": caption, "description_en": description_en,
                    "lyrics": lyrics, "gen_seconds": round(time.time() - started, 1), "plan": dict(self.plan or {})}

    def _render(self, song: dict[str, Any], work: Path, progress: ProgressCb, retries: int,
                allow_static: bool) -> tuple[dict[str, Any], int]:
        """Песня от модели и число перегенераций: шум и «дрон» переделываются с новым seed (он меняется в song)."""
        for attempt in range(retries + 1):
            self.check_cancel()
            result = self.flash.generate(song, work / str(attempt), cancelled=self._cancel, progress=progress)
            self.check_cancel()
            if result["audio"] is None or not len(result["audio"]):
                raise EngineError("Модель вернула пустой звук")
            reason = _defect(result["audio"], allow_static) if attempt < retries else None
            if reason is None:
                break
            logger.warning("Брак: {} — перегенерирую ({}/{})", reason, attempt + 1, retries)
            song["seed"] = random.randrange(2**32)
        return result, attempt

    def _finish(self, result: dict[str, Any], song: dict[str, Any], req: dict[str, Any], work: Path, progress: ProgressCb,
                instrumental: bool) -> tuple[np.ndarray, dict[str, Any]]:
        """Доводит конец песни: (звук, сведения о концовке). result обновляется, если песня пересчитана с другой длиной."""
        fade, words = bool(req.get("fade_end", True)), {}
        audio = result["audio"]
        if song["flexible"] and not instrumental:
            again, audio, words = self._finish_words(result, song, work, progress, trim=fade)
            if again is not result:
                result.update(again, natural=result["natural"])
        if fade:
            audio, tail = ending.finish(audio, RATE, cut=result["cut"])
        else:
            tail = {**ending.inspect(audio, RATE), "cut": result["cut"]}
        return audio, {**tail, **words}

    def _finish_words(self, result: dict[str, Any], song: dict[str, Any], work: Path, progress: ProgressCb, *,
                      trim: bool) -> tuple[dict[str, Any], np.ndarray, dict[str, Any]]:
        """Песня оборвалась — слушаем, где кончился текст, и исправляем длину. Возвращает (результат, звук, сведения).

        Длина не подошла (текст не допет, пошёл второй круг, обрыв на последнем слове) — песня пересчитывается один раз,
        с длиной sung.better_length. Если второй круг остался и после этого, он отрезается (trim).
        Спокойно закончившиеся песни не проверяются: это стоило бы 5 с на каждую.
        """
        lyrics, audio, info = song["lyrics"], result["audio"], {}
        if not ending.inspect(audio, RATE)["abrupt"] or not quality.whisper_ready():
            return result, audio, info
        language = "ru" if re.search("[а-яё]", lyrics, re.IGNORECASE) else None

        def listen(sound: np.ndarray) -> sung.Sung | None:
            return sung.follow(lyrics, quality.heard(sound, RATE, device=_scorer_device(), language=language))

        try:
            progress(0.97, "Проверяю, допет ли текст…")
            state = listen(audio)
            length = len(audio) / RATE
            if state and (target := sung.better_length(state, length)):
                target = min(target, song["max_duration"])
                if abs(target - length) > 5:
                    logger.info("Прозвучало {:.0%} текста, конец слов {:.0f} с из {:.0f}, второй круг: {} — пересчитываю на {:.0f} с",
                                state.share, state.end, length, state.repeat, target)
                    again = self.flash.generate({**song, "target": target}, work, cancelled=self._cancel,
                                                progress=lambda v, d: progress(v, f"Подбираю длину под текст · {d}"))
                    self.check_cancel()
                    if again["audio"] is not None and len(again["audio"]):
                        quiet = not ending.inspect(again["audio"], RATE)["abrupt"]
                        better = listen(again["audio"])
                        if better and sung.merit(better, len(again["audio"]) / RATE, quiet) > sung.merit(state, length, False):
                            result, audio, state = again, again["audio"], better
                            info["extended" if target > length else "shortened"] = round(length)
            if state:
                info.update(sung=state.share, words_end=round(state.end, 1))
                stop = sung.ending_at(state) if trim and state.complete and ending.inspect(audio, RATE)["abrupt"] else None
                if stop:
                    info["trimmed"] = round(len(audio) / RATE - stop, 1)
                    audio = audio[:int(stop * RATE)]
        except Exception as exc:  # noqa: BLE001 — проверка необязательна, готовую песню терять нельзя
            self.check_cancel()
            logger.warning("Не удалось проверить конец текста: {}", exc)
        return result, audio, info

    def _track(self, path: Path, audio: np.ndarray, result: dict[str, Any], tail: dict[str, Any], req: dict[str, Any],
               settings: dict[str, Any]) -> dict[str, Any]:
        """Описание готового варианта: файл и всё, что с ним было при генерации."""
        plan, used = result["metadata"], result["options"]
        ace = {
            **{k: v for k, v in used.items() if k not in ("sampling", "max_duration", "steps")},
            "music_sampling": (used.get("sampling") or {}).get("music"),
            # пожелание, оценка модели по тексту, длина в плане; конец: оборван ли, затухание
            "duration": plan.get("duration"), "duration_wanted": req.get("duration"),
            "duration_natural": result.get("natural"), "ending": tail,
            "inference_steps": used.get("steps"), "loops": self.plan["flash_loops"], "engine": self.plan["flash_engine"],
            **{k: plan.get(k) for k in ("bpm", "keyscale", "timesignature")},
        }
        return {"path": str(path), "seed": used.get("seed"), "duration": round(len(audio) / RATE, 2),
                "generation": _jsonable({"ace": ace, "lm_metadata": plan, "settings": settings})}

    def _rank(self, tracks: list[dict[str, Any]], lyrics: str, caption: str, progress: ProgressCb) -> None:
        """Оценивает варианты и сортирует: лучший первым.

        Сводный балл: эстетика Audiobox (+ штрафы за шум/статику), соответствие описанию (CLAP),
        для песни со словами — разборчивость текста (Whisper).
        """
        device = _scorer_device()
        for i, track in enumerate(tracks):
            self.check_cancel()
            progress(0.9 + 0.08 * i / len(tracks), f"Оценка варианта {i + 1}/{len(tracks)}…")
            aes = quality.score_file(track["path"], device=device)
            clap = quality.clap_similarity(track["path"], caption, device=device)
            lyr = quality.lyrics_match(quality.transcribe(track["path"], device=device), lyrics) if lyrics else None
            track["score"] = {k: round(float(v), 3) for k, v in {
                "total": quality.total_score(aes, lyr, clap), "clap": clap,
                **{k: aes[k] for k in ("CE", "PQ", "CE_p10", "noise_ratio", "static")}, **(lyr or {})}.items()}
        tracks.sort(key=lambda t: -t["score"]["total"])
        for rank, track in enumerate(tracks, 1):
            track["score"]["rank"] = rank
        logger.info("Ранжирование: {}", [t["score"]["total"] for t in tracks])


def _defect(audio: np.ndarray, allow_static: bool = False) -> str | None:
    """Быстрая проверка звука без моделей (~1 с): причина брака или None.

    «Шум»: белый шум имеет спектральную флэтность 0.5–1, музыка 0.001–0.05;
    «дрон»: длинный трек, где спектр почти не меняется, — модель зациклилась.
    """
    try:
        st = quality.spectral_stats(audio.mean(1), RATE)
    except Exception as exc:  # noqa: BLE001 — готовая песня важнее проверки
        logger.warning("Проверка на шум не удалась: {}", exc)
        return None
    if st["noise_ratio"] > NOISE_RATIO_LIMIT or st["flat_median"] > NOISE_FLAT_LIMIT:
        return f"шум (флэтность {st['flat_median']:.2f}, шумовых окон {st['noise_ratio']:.0%})"
    if not allow_static and len(audio) >= 60 * RATE and st["static"] > STATIC_LIMIT:
        return f"статичный дрон ({st['static']:.0%} неизменных окон)"
    return None


def _scorer_device() -> str:
    """Оценщики (Audiobox ~0.5 ГБ, CLAP ~0.7 ГБ, Whisper ~1.7 ГБ) — на GPU, если есть запас; иначе на CPU."""
    import torch

    try:
        free = torch.cuda.mem_get_info()[0] if torch.cuda.is_available() else 0
    except RuntimeError:
        free = 0
    return "cuda" if free > SCORER_VRAM_GB * 2**30 else "cpu"


_SKIP = object()


def _jsonable(value: Any) -> Any:
    """Приводит параметры к JSON: массивы и прочие объекты отбрасываются, скаляры numpy → числа."""
    if isinstance(value, dict):
        return {str(k): v for k, raw in value.items() if (v := _jsonable(raw)) is not _SKIP}
    if isinstance(value, (list, tuple)):
        return [v for v in map(_jsonable, value) if v is not _SKIP]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if getattr(value, "ndim", None) == 0 and hasattr(value, "item"):
        return value.item()
    return _SKIP


def _is_oom(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return "out of memory" in text or "outofmemory" in text


_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = Engine()
    return _engine
