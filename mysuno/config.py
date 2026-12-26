"""Пути проекта и сохраняемые настройки."""
from __future__ import annotations

import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("MYSUNO_HOME") or ROOT).resolve()   # где лежат треки и данные
TRACKS_DIR = HOME / "tracks"     # архив: папки и файлы — как в интерфейсе, метаданные внутри файлов (library.py)
SONGS_DIR = HOME / "songs"       # вставленные JSON с параметрами песен (song_file.py)
DATA = HOME / "data"             # служебное: настройки, кэш, временные файлы
TMP_DIR = DATA / "tmp"
INDEX_FILE = DATA / "index.db"   # кэш архива; можно удалить — соберётся заново по файлам
SETTINGS_FILE = DATA / "settings.json"
UI_STATE_FILE = DATA / "ui_state.json"   # содержимое формы «Создать» (переживает перезапуск сервера)
QUEUE_FILE = DATA / "queue.json"         # очередь: задачи с параметрами и отметки «послушано» (jobs.py)
FLASH_ROOT = ROOT / "vendor" / "ACE-Music-V1-Flash"   # исходники, отдельное окружение и веса модели
WEB_DIR = Path(__file__).resolve().parent / "web"

# Кэш Hugging Face держим внутри проекта (переводчик ru→en и т.п.).
os.environ.setdefault("HF_HOME", str(DATA / "hf"))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

for _d in (DATA, TRACKS_DIR, TMP_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULT_SETTINGS: dict[str, Any] = {
    "offload": "on",                   # on — текстовые энкодеры в ОЗУ: 9 ГБ VRAM вместо 14–15, скорость и звук те же
    "audio_format": "flac",
    "max_duration": 300,               # секунд, верхняя граница ползунка
    "translate": True,                 # переводить русское описание на английский
    "flash_loops": 2,                  # проходов LM через общий блок слоёв (1–3; 2 — как задумано авторами)
    "flash_engine": "auto",            # auto (WSL2, если установлен) | windows
    "preload": True,                   # загружать и прогревать модель при запуске сервера
}

_CHOICES: dict[str, tuple] = {
    "offload": ("on", "off"),
    "audio_format": ("flac", "mp3", "wav"),
    "flash_loops": (1, 2, 3),
    "flash_engine": ("auto", "windows"),
}
MIN_DURATION, MAX_DURATION = 10, 600

_lock = threading.Lock()


def _checked(key: str, value: Any) -> Any:
    """Значение настройки, приведённое к её типу; ValueError или TypeError — недопустимое."""
    if key == "max_duration":
        return max(MIN_DURATION, min(MAX_DURATION, int(value)))
    if key not in _CHOICES:
        return bool(value)
    if key == "flash_loops":
        value = int(value)
    if value not in _CHOICES[key]:
        raise ValueError(f"Недопустимое значение {value!r} для {key}")
    return value


def load_settings() -> dict[str, Any]:
    """Читает settings.json; недостающее и непонятное (в том числе от прежних версий) заменяет умолчаниями."""
    with _lock:
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    settings = dict(DEFAULT_SETTINGS)
    for key in settings.keys() & (data if isinstance(data, dict) else {}):
        with contextlib.suppress(ValueError, TypeError):
            settings[key] = _checked(key, data[key])
    return settings


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Валидирует и сохраняет изменения настроек, возвращает полный набор."""
    current = load_settings()
    current.update({key: _checked(key, value) for key, value in patch.items() if key in DEFAULT_SETTINGS})
    with _lock:
        SETTINGS_FILE.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return current
