"""ACE Music V1 Flash: мост между движком MySuno и моделью, живущей в собственном окружении.

Flash требует transformers 5 и torch ≥ 2.14, ACE-Step 1.5 — transformers 4, поэтому модели Flash работают в отдельных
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

from . import config

MODEL = "ace-music-v1-flash"     # значение настройки dit_model
LM_NAME = "flash-2B"
MAX_STEPS = 100                  # предел шагов DiT (по умолчанию 16, solver midpoint апстрима)
AB3_FROM_STEPS = 31              # с этого числа шагов — solver ab3 (см. sampler)
TOKENS_PER_SECOND = 25           # музыкальных токенов LM на секунду песни
MAX_TEXT = 4096                  # описание + текст песни: предел модели, символов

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
        sys.path.append(root)          # в конец: наши и ACE-Step модули важнее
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


class Flash:
    """Резидентные процессы моделей: LM и аудио (DiT + декодер)."""

    def __init__(self, *, fast_lm: bool = True, low_vram: bool = False, loops: int = 2) -> None:
        if not installed():
            raise RuntimeError("ACE Music V1 Flash не установлена: запустите setup.ps1 -Flash")
        _setup_environment(low_vram, loops)
        from acemusic.backend import add_model_arguments, worker_commands
        from acemusic.pipeline import Pipeline

        parser = argparse.ArgumentParser()
        add_model_arguments(parser)
        args = parser.parse_args(["--models", str(MODELS), "--backend", "pytorch", "--lm-backend", "transformers",
                                  "--ar-python", str(PYTHON), "--audio-python", str(PYTHON)])
        commands = worker_commands(args)
        if fast_lm:
            commands["lm"] = [str(PYTHON), str(Path(__file__).with_name("flash_lm.py")),
                              "--checkpoint", str(MODELS / "lm"), "--bits", "16"]
        self.pipeline = Pipeline(commands, config.DATA / "logs" / "flash", quiet=True)

    def wait_ready(self) -> None:
        for worker in dict.fromkeys(self.pipeline.workers.values()):
            worker.wait_ready()

    def close(self) -> None:
        self.pipeline.close()

    def generate(self, options: dict[str, Any], out_dir: Path, *, cancelled: threading.Event,
                 progress: Callable[[float, str], None]) -> dict[str, Any]:
        """Одна песня. Возвращает {"audio": float32 [n, 2], "metadata", "options", "tokens"}; None в audio — отмена."""
        from acemusic.audio_output import committed_pcm
        from acemusic.options import validate_options
        from acemusic.session import Session

        out_dir.mkdir(parents=True, exist_ok=True)
        session = Session(out_dir, validate_options({**options, "music": True, "fixed_window": True}))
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
                  "tokens": len(state.get("music_tokens") or ()), "audio": None}
        if session.cancelled.is_set():
            return result
        if session.status != "complete":
            raise RuntimeError(next((e["message"] for e in reversed(session.events) if e["event"] == "error"),
                                    "Flash не закончила песню"))
        result["audio"] = np.array(committed_pcm(session.pcm), dtype=np.float32)   # копия: файл сессии временный
        return result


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
