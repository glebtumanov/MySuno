"""Flash в WSL2: клиент процесса flash_host.py с тем же интерфейсом, что у flash.Flash.

Под Linux доступны vLLM и Triton, поэтому Flash считает почти вдвое быстрее, чем под Windows. Окружение ставит
setup.ps1 -FlashWsl; оно оставляет метку wsl.json рядом с моделью. Нет метки или WSL2 не запускается — движок
берёт вариант для Windows (engine._load).
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from . import config

MARKER = config.FLASH_ROOT / "wsl.json"   # {"distro": "Ubuntu-24.04", "home": "/home/<имя>/mysuno-flash"}
START_TIMEOUT = 600       # с; самый первый запуск собирает ядра (замер — около 2,5 минут)
CANCEL_TIMEOUT = 60       # с на отмену: рендер окна прервать нельзя, но он короче
CLOSE_TIMEOUT = 35        # с; чуть больше flash_host.EXIT_TIMEOUT


class HostDied(RuntimeError):
    """Процесс в WSL2 не запустился или завершился сам: модели надо загружать заново."""


def read_marker(path: Path) -> dict[str, str] | None:
    """Где в WSL2 лежит окружение; None — метки нет или она испорчена."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if data.get("distro") and data.get("home") else None
    except (OSError, ValueError, AttributeError):
        return None


def installed() -> bool:
    return os.name == "nt" and read_marker(MARKER) is not None and shutil.which("wsl.exe") is not None


def linux_path(path: Path | str) -> str:
    """C:\\MySuno\\data → /mnt/c/MySuno/data"""
    text = str(path).replace("\\", "/")
    drive = re.match(r"^([A-Za-z]):/", text)
    if not drive:
        raise ValueError(f"Путь недоступен из WSL2: {path}")
    return f"/mnt/{drive[1].lower()}/{text[3:]}"


class FlashWsl:
    def __init__(self, *, low_vram: bool = True, loops: int = 2) -> None:
        marker = read_marker(MARKER)
        if marker is None:
            raise HostDied("Flash для WSL2 не установлена: запустите setup.ps1 -FlashWsl")
        logs = config.DATA / "logs" / "flash-wsl"
        logs.mkdir(parents=True, exist_ok=True)
        self._log_path = logs / "host.log"
        self._log = self._log_path.open("wb")
        # --exec: без оболочки, иначе wsl.exe подставит «$…» из аргументов
        command = ["wsl.exe", "-d", marker["distro"], "--cd", "/", "--exec", f"{marker['home']}/.venv/bin/python",
                   linux_path(Path(__file__).with_name("flash_host.py")), "--home", marker["home"],
                   "--logs", linux_path(logs), "--low-vram", str(int(low_vram)), "--loops", str(loops)]
        self._process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log,
                                         env={**os.environ, "WSL_UTF8": "1"},
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._messages: queue.Queue = queue.Queue()
        threading.Thread(target=self._listen, name="flash-wsl", daemon=True).start()

    # ---- связь ----
    def _listen(self) -> None:
        for line in self._process.stdout:
            try:
                message = json.loads(line.decode("utf-8"))
            except ValueError:
                continue   # сообщение самой wsl.exe
            if isinstance(message, dict):
                self._messages.put(message)
        self._messages.put(None)

    def _send(self, message: dict[str, Any]) -> None:
        try:
            self._process.stdin.write(json.dumps(message).encode("ascii") + b"\n")
            self._process.stdin.flush()
        except OSError as exc:
            raise self._died() from exc

    def _died(self) -> HostDied:
        with contextlib.suppress(OSError):
            tail = self._log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
            if tail:
                return HostDied(f"Процесс Flash в WSL2 завершился: {tail[0][:300]}")
        return HostDied("Процесс Flash в WSL2 завершился")

    def alive(self) -> bool:
        return self._process.poll() is None

    # ---- интерфейс flash.Flash ----
    def wait_ready(self) -> None:
        deadline = time.time() + START_TIMEOUT
        while True:
            try:
                message = self._messages.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                raise HostDied(f"Flash в WSL2 не запустилась за {START_TIMEOUT} с") from None
            if message is None:
                raise self._died()
            if message.get("error") is not None:
                raise HostDied(f"Flash в WSL2: {message['error']}")
            if message.get("ready"):
                return

    def generate(self, options: dict[str, Any], out_dir: Path, *, cancelled: threading.Event,
                 progress: Callable[[float, str], None]) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        pcm = out_dir / "audio.npy"
        self._send({"generate": options, "out": linux_path(pcm.resolve())})
        cancel_deadline = None
        while True:
            if cancelled.is_set() and cancel_deadline is None:
                self._send({"cancel": True})
                cancel_deadline = time.time() + CANCEL_TIMEOUT
            try:
                message = self._messages.get(timeout=0.2)
            except queue.Empty:
                if cancel_deadline and time.time() > cancel_deadline:
                    self._process.kill()
                    raise HostDied("Flash в WSL2 не ответила на отмену") from None
                continue
            if message is None:
                raise self._died()
            if message.get("error") is not None:
                raise RuntimeError(message["error"])
            if "progress" in message:
                with contextlib.suppress(Exception):   # прогресс не должен ронять генерацию
                    progress(*message["progress"])
            elif "result" in message:
                audio = np.load(pcm) if message.get("audio") else None
                pcm.unlink(missing_ok=True)
                return {**message["result"], "audio": audio}

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._process.stdin.close()   # по этому сигналу flash_host выгружает модели
        try:
            self._process.wait(CLOSE_TIMEOUT)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._log.close()
