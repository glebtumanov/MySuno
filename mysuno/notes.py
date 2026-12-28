"""«Взять ноты»: мелодия и аккорды из файла — готовой песни или нот .abc.

Песню на слух записывает SheetSage2 (https://huggingface.co/m-a-p/SheetSage2, лицензия весов — CC BY-NC 4.0). Она работает в WSL2
в собственном окружении (notes_host.py); веса лежат в data/sheetsage2, рядом — метка wsl.json, где искать окружение. Всё это
ставит setup.ps1 -Notes.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from loguru import logger

from . import config, flash, flash_wsl, score, tags
from .engine import Engine
from .notes_host import RATE

ROOT = config.DATA / "sheetsage2"
MARKER = ROOT / "wsl.json"          # {"distro": "Ubuntu-24.04", "home": "/home/<имя>/sheetsage2"}
AUDIO = (".mp3", ".flac", ".wav", ".ogg", ".oga", ".opus", ".aiff", ".aif")     # читает libsndfile
EXTENSIONS = (*AUDIO, ".abc")
VRAM_GB = 4.5                       # пик SheetSage2 — 3.3 ГБ
TIMEOUT = 900                       # с; обычно хватает минуты


class Cancelled(Exception):
    """Ноты больше не нужны."""


def installed() -> bool:
    return (os.name == "nt" and flash_wsl.read_marker(MARKER) is not None and shutil.which("wsl.exe") is not None
            and all((ROOT / name / "model.safetensors").is_file() for name in ("SheetSage2", "MERT-v2-FullSong")))


class Taker:
    """Берёт ноты по одному файлу: новый запрос отменяет прежний — в форме место только для одних нот."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._busy = threading.Lock()
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        self._cancelled.set()

    def take(self, path: Path) -> dict[str, Any]:
        """{"score": ноты, "how": abc | inside | heard}. ValueError — взять их из этого файла нельзя."""
        self.cancel()
        with self._busy:
            self._cancelled = cancelled = threading.Event()
            if path.suffix.lower() == ".abc":
                return {"score": score.clean(_text(path)), "how": "abc"}
            if inside := _inside(path):
                return {"score": inside, "how": "inside"}
            if not installed():
                raise ValueError("Чтобы брать ноты на слух, нужна SheetSage2, а она не установлена: запустите setup.ps1 -Notes. "
                                 "Без неё подойдут файл .abc и песня MySuno, сыгранная по нотам")
            sound = _sound(path)
            with self._engine.room(VRAM_GB):
                return {"score": score.clean(_listen(sound, cancelled)), "how": "heard"}


def _text(path: Path) -> str:
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251", "replace")


def _inside(path: Path) -> str | None:
    """Ноты, сохранённые в самой песне MySuno: они точнее записанных на слух."""
    try:
        params = (tags.read(path).meta or {}).get("params")
    except (tags.TagError, OSError):
        return None
    for key in ("request", "generation"):      # сначала исходные ноты, потом — по которым сыграно
        part = params.get(key) if isinstance(params, dict) else None
        text = part.get("score") if isinstance(part, dict) else None
        if isinstance(text, str) and text:
            with contextlib.suppress(ValueError):
                return score.clean(text)
    return None


def _sound(path: Path) -> np.ndarray:
    """Моно, RATE; длиннее, чем модель умеет петь, не читаем."""
    import soundfile
    import torch
    import torchaudio

    try:
        with soundfile.SoundFile(path) as f:
            rate = f.samplerate
            audio = f.read(flash.MAX_SECONDS * rate, dtype="float32", always_2d=True).mean(1)
    except soundfile.LibsndfileError as exc:
        raise ValueError("Не удалось прочитать звук: файл повреждён или в другом формате") from exc
    if len(audio) < rate:
        raise ValueError("Запись короче секунды")
    return torchaudio.functional.resample(torch.from_numpy(audio), rate, RATE).numpy()


def _listen(sound: np.ndarray, cancelled: threading.Event) -> str:
    """Ноты, записанные SheetSage2 на слух."""
    marker, started = flash_wsl.read_marker(MARKER), time.time()
    log_path = config.DATA / "logs" / "sheetsage2.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="notes-", dir=config.TMP_DIR) as tmp, log_path.open("wb") as log:
        audio, out = Path(tmp) / "audio.npy", Path(tmp) / "notes.json"
        np.save(audio, sound)
        path = flash_wsl.linux_path
        process = subprocess.Popen(
            ["wsl.exe", "-d", marker["distro"], "--cd", "/", "--exec", f"{marker['home']}/.venv/bin/python",
             path(Path(__file__).with_name("notes_host.py")), "--models", path(ROOT), "--audio", path(audio), "--out", path(out)],
            stdin=subprocess.PIPE, stdout=log, stderr=log, env={**os.environ, "WSL_UTF8": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            while process.poll() is None:
                if cancelled.wait(0.2):
                    raise Cancelled
                if time.time() - started > TIMEOUT:
                    raise RuntimeError(f"SheetSage2 не справилась за {TIMEOUT // 60} минут")
        finally:
            _stop(process)
        if not out.is_file():
            raise RuntimeError(f"SheetSage2 завершилась с ошибкой: {_last_line(log_path)}")
        result = json.loads(out.read_text(encoding="utf-8"))
    logger.info("Ноты: {:.0f} с песни за {:.0f} с, замечания: {}", len(sound) / RATE, time.time() - started, result["warnings"])
    if not result["abc"]:
        raise ValueError(f"Не удалось записать ноты этой песни: {result['error'] or 'мелодия не найдена'}")
    return result["abc"]


def _stop(process: subprocess.Popen) -> None:
    with contextlib.suppress(OSError):
        process.stdin.close()        # по этому сигналу процесс в Linux выходит; убить одну wsl.exe было бы мало
    try:
        process.wait(15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _last_line(path: Path) -> str:
    lines = re.sub(r"\x1b\[[\d;]*m", "", path.read_text(encoding="utf-8", errors="replace")).strip().splitlines()
    return lines[-1][:300] if lines else "причина неизвестна"
