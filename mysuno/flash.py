"""ACE Music V1 Flash: мост между движком MySuno и моделью, живущей в собственном окружении.

Flash требует transformers 5, а переводчик и Whisper сервера — transformers 4, поэтому модели Flash работают в отдельных
процессах (Python из vendor/ACE-Music-V1-Flash/.venv). Здесь — только координатор апстрима (`acemusic.pipeline`):
ему хватает numpy, и он импортируется прямо в процесс сервера.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import config, score

MODEL = "ace-music-v1-flash"     # под этим именем модель записывается в метаданные трека
LM_NAME = "flash-2B"
MAX_STEPS = 100                  # предел шагов DiT (по умолчанию 16, solver midpoint апстрима)
AB3_FROM_STEPS = 31              # с этого числа шагов — solver ab3 (см. sampler)
TOKENS_PER_SECOND = 25           # музыкальных токенов LM на секунду песни
MAX_TEXT = 4096                  # описание + текст песни: предел модели, символов
MAX_SECONDS = 600                # длиннее песен модель не делает
# Насколько пожелание по длительности может сдвинуть длину, которую модель сама выбрала по тексту. Замеры с расшифровкой
# (scripts/flash_ending_lab.py): при 0.92 последние строки не прозвучали, при 1.25 текст кончился раньше, модель пошла
# по второму кругу и оборвалась посреди куплета
FIT_SHORTER, FIT_LONGER = 1.0, 1.1

PYTHON = config.FLASH_ROOT / ".venv" / "Scripts" / "python.exe"
MODELS = config.FLASH_ROOT / "models"
_FILES = ("lm/model.safetensors", "lm/loop/weights.safetensors", "dit/weights.safetensors", "decoder/weights.safetensors")


def installed() -> bool:
    """Установлены ли окружение и веса (setup.ps1)."""
    return PYTHON.is_file() and all((MODELS / f).is_file() for f in _FILES)


def _import_path() -> str:
    """Делает код апстрима (`acemusic`) доступным для импорта."""
    root = str(config.FLASH_ROOT)
    if root not in sys.path:
        sys.path.append(root)          # в конец: наши модули важнее
    return root


def _setup_environment(low_vram: bool, loops: int) -> None:
    """Переменные, которые наследуют процессы моделей."""
    os.environ["PYTHONPATH"] = _import_path()    # на сам сервер уже не влияет, нужно только дочерним процессам
    os.environ["ACEMUSIC_COMPILE"] = "0"   # torch.compile на GPU требует Triton
    os.environ["ACEMUSIC_LOW_VRAM"] = "1" if low_vram else "0"
    os.environ["ACEMUSIC_LOOP_DEPTH"] = str(loops)   # LM читает при запуске: другое число — перезапуск процессов


def key_name(keyscale: str) -> str | None:
    """«Bb minor» → «B♭ minor»: так тональность записана в планах, на которых училась модель."""
    text = " ".join((keyscale or "").split())
    return re.sub(r"^([A-G])b\b", "\\1♭", text) or None


def sampler(steps: int | None) -> str:
    """Чем DiT проходит шаги. midpoint вызывает модель дважды за шаг, ab3 — один раз (и ещё один в начале).

    При равном числе вызовов они одинаково точны (scripts/flash_solver_lab.py): ab3 с 31 шага не уступает 16 шагам
    midpoint, так что дальше второй вызов на шаг лишь удваивал бы время.
    """
    return "ab3" if (steps or 0) >= AB3_FROM_STEPS else "midpoint"


# Параметры LM на этапе музыки: ключ запроса → имя у апстрима (умолчания авторов — SAMPLING_DEFAULTS["music"]).
# penalty и window — защита от зацикливания: штраф токену за каждый повтор среди window последних (25 токенов = 1 с).
# Ещё одна защита включена всегда: 16 одинаковых токенов подряд — и модель переписывает это место (RepeatGuard).
MUSIC_SAMPLING = {"flash_temperature": "temperature", "flash_top_p": "top_p", "flash_top_k": "top_k",
                  "flash_penalty": "penalty", "flash_window": "window"}


def request_options(req: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Параметры запроса MySuno под именами апстрима (кроме описания, текста и seed)."""
    mode = req.get("duration_mode") or "about"
    steps = min(int(req["steps"]), MAX_STEPS) if req.get("steps") else None
    out: dict[str, Any] = {
        "duration": None if mode == "auto" else float(req.get("duration") or 60),
        "max_duration": min(MAX_SECONDS, settings.get("max_duration") or MAX_SECONDS),
        "flexible": mode != "exact",
        "abc": bool(req.get("flash_score")),
        "bpm": req.get("bpm") or None,
        "keyscale": key_name(req.get("keyscale") or ""),
        "steps": steps,
        "sampler": sampler(steps),
    }
    music = {name: req[key] for key, name in MUSIC_SAMPLING.items() if req.get(key) is not None}
    if music:
        out["sampling"] = {"music": music}
    for key, name in (("timesignature", "timesignature"), ("flash_language", "language")):
        if req.get(key):
            out[name] = req[key]
    if req.get("score"):       # темп, тональность, размер и длину задают ноты
        out.update(score=req["score"], abc=True, bpm=None, keyscale=None, timesignature=None)
        if out["flexible"]:
            out["target"] = min(out["max_duration"], round(score.describe(req["score"])["seconds"]))
    return out


def ceiling(target: float) -> float:
    """Предел длины: модель заканчивает почти точно по плану, запас нужен, чтобы допеть, а предел — от зацикливания."""
    return min(float(MAX_SECONDS), target * 1.25 + 20)


def fit_duration(wanted: float | None, natural: float, sung: bool) -> float:
    """Длина песни: пожелание (None — на усмотрение модели) в тех пределах, где текст успевает прозвучать.

    natural — длина, которую модель сама записала в план. У инструментала слов нет, поэтому пожелание берётся как есть.
    """
    if not wanted:
        return natural
    if not sung:
        return wanted
    return round(min(max(wanted, natural * FIT_SHORTER), natural * FIT_LONGER))


def apply_soft_duration(options: dict[str, Any], target: float, limit: float) -> None:
    """Модель видит в плане песни target, а оборвать её может только limit.

    У апстрима заданная длительность — и число в плане, и жёсткий потолок музыкальных токенов. Потолок он берёт из
    duration, а в план пишет min(duration, max_duration) (acemusic/lm/stages.py, run_stages), поэтому достаточно развести два поля. Менять их надо после validate_options: она их сравнивает.
    """
    options["duration"], options["max_duration"] = max(float(limit), float(target)), float(target)


class Flash:
    """Резидентные процессы моделей: LM и аудио (DiT + декодер)."""

    def __init__(self, *, low_vram: bool = True, loops: int = 2) -> None:
        if not installed():
            raise RuntimeError("ACE Music V1 Flash не установлена: запустите setup.ps1")
        _setup_environment(low_vram, loops)
        from acemusic.backend import add_model_arguments, worker_commands
        from acemusic.pipeline import Pipeline

        parser = argparse.ArgumentParser()
        add_model_arguments(parser)
        args = parser.parse_args(["--models", str(MODELS), "--backend", "pytorch", "--lm-backend", "transformers",
                                  "--ar-python", str(PYTHON), "--audio-python", str(PYTHON)])
        commands = {**worker_commands(args), "lm": [str(PYTHON), str(Path(__file__).with_name("flash_lm.py")),
                                                    "--checkpoint", str(MODELS / "lm"), "--bits", "16"]}
        self.pipeline = Pipeline(commands, config.DATA / "logs" / "flash", quiet=True)

    def wait_ready(self) -> None:
        for worker in dict.fromkeys(self.pipeline.workers.values()):
            worker.wait_ready()

    def close(self) -> None:
        self.pipeline.close()

    def generate(self, options: dict[str, Any], out_dir: Path, *, cancelled: threading.Event,
                 progress: Callable[[float, str], None]) -> dict[str, Any]:
        """Одна песня. Возвращает {"audio": float32 [n, 2], "metadata", "options", "score", "tokens", "cut"}; None в audio — отмена.

        flexible в options — длительность лишь пожелание: сначала модель составляет план без неё и так оценивает, сколько
        нужно этому тексту (≈ 2 с), затем fit_duration выбирает длину. Без flexible duration — жёсткий предел.
        target вместе с flexible — длина уже известна, оценка не нужна.
        cut — песня упёрлась в предел длины, а не закончилась сама; natural — оценка модели, с.
        score — ноты в формате ABC, по которым сыграна песня (только с "abc" в options), иначе None.
        """
        from acemusic.audio_output import committed_pcm
        from acemusic.lm.contract import is_instrumental_lyric
        from acemusic.options import validate_options
        from acemusic.session import Session

        out_dir.mkdir(parents=True, exist_ok=True)
        checked = validate_options({**options, "music": True, "fixed_window": True})
        natural = None
        if options.get("flexible") and options.get("target"):
            target = min(float(options["target"]), checked["max_duration"] or MAX_SECONDS)
            apply_soft_duration(checked, target, ceiling(target))
        elif options.get("flexible"):
            progress(0.02, "Flash оценивает длину песни…")
            natural = self._natural_seconds(checked, out_dir, cancelled)
            if natural:
                wanted, most = checked["duration"], checked["max_duration"] or MAX_SECONDS
                target = min(most, fit_duration(wanted, natural, not is_instrumental_lyric(checked["lyrics"])))
                apply_soft_duration(checked, target, ceiling(target))
        session = Session(out_dir, checked)
        done = threading.Event()

        def watch() -> None:
            while not done.wait(0.2):
                if cancelled.is_set():
                    session.request_cancel()
                    return
                with contextlib.suppress(Exception):   # прогресс не должен ронять генерацию
                    progress(*_progress(session))

        watcher = threading.Thread(target=watch, name="flash-progress", daemon=True)
        watcher.start()
        try:
            self.pipeline.run(session)
        finally:
            done.set()
            watcher.join()
        state = session.state or {}
        result = {"metadata": state.get("metadata") or {}, "options": session.options,
                  "score": (state.get("abc") or "").strip() or None,
                  "tokens": len(state.get("music_tokens") or ()), "audio": None,
                  "cut": any(e["event"] == "stage_end" and e.get("stage") == "music" and e.get("reason") == "length"
                             for e in session.events)}
        result["natural"] = natural
        if session.cancelled.is_set():
            return result
        if session.status != "complete":
            raise RuntimeError(next((e["message"] for e in reversed(session.events) if e["event"] == "error"),
                                    "Flash не закончила песню"))
        result["audio"] = np.array(committed_pcm(session.pcm), dtype=np.float32)   # копия: файл сессии временный
        return result

    def _natural_seconds(self, checked: dict[str, Any], out_dir: Path, cancelled: threading.Event) -> float | None:
        """Длина песни в плане, который модель составила без подсказки. None — плана нет (отмена, сбой)."""
        from acemusic.session import Session

        # score (ноты) здесь не нужен, а без music и abc работа заканчивается сразу после плана
        plan = {k: v for k, v in checked.items() if k != "score"}
        session = Session(out_dir, {**plan, "duration": None, "max_duration": None, "abc": False, "music": False})
        if cancelled.is_set():
            return None
        self.pipeline.run(session)
        return ((session.state or {}).get("condition") or {}).get("duration_seconds")


def _progress(session) -> tuple[float, str]:
    """Доля готовности песни: токены LM (основное время) и отрендеренный звук."""
    state = session.state or {}
    if state.get("stage", "plan") == "plan":
        return 0.03, "Flash планирует песню…"
    seconds = (state.get("condition") or {}).get("duration_seconds") or session.options.get("duration") or 60
    written = len(state.get("music_tokens") or ()) / (seconds * TOKENS_PER_SECOND)
    rendered = session.timeline.committed / (seconds * 48000)
    desc = "Flash сочиняет музыку…" if written < 0.98 else "Flash рендерит звук…"
    return min(0.98, 0.05 + 0.6 * min(1.0, written) + 0.33 * min(1.0, rendered)), desc


def save(audio: np.ndarray, path: Path) -> None:
    """Экспорт с громкостью −16 LUFS и мягким лимитером, как у апстрима (формат — по расширению)."""
    _import_path()   # модели могли загрузиться в WSL2, без настройки этого процесса
    from acemusic.audio_output import write_audio

    write_audio(audio, path, path.suffix.lstrip("."))
