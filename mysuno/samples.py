"""Библиотека звучаний: минутные сэмплы жанров и настроений.

Хранятся так же, как показаны на вкладке: samples/<раздел>/<подпись>.<формат>, например samples/Жанры/Rock.mp3.
Метаданные — внутри файлов, как у треков архива; отдельного индекса нет. Сэмпл узнаётся по имени файла, а
переименованный — по записи внутри него. Можно положить и свой файл: назовите его как жанр или настроение.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

from loguru import logger

from . import config, files, metadata, presets, tags

SAMPLES_DIR = config.SAMPLES_DIR
SAMPLE_SECONDS = 60
KINDS = ("genre", "mood")   # жанр | настроение
FOLDERS = {"genre": "Жанры", "mood": "Настроение"}   # как называются разделы на вкладке

revision = 1                # растёт при любом изменении набора файлов — по нему UI перечитывает вкладку
_lock = threading.RLock()
_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}   # путь → (размер и время, описание файла)
_found: dict[str, list[dict[str, Any]]] = {}                      # ключ сэмпла → его файлы, первый — показываемый


def _labels(kind: str) -> dict[str, str]:
    items = presets.MOODS if kind == "mood" else presets.GENRES
    return {i: label for i, label, _ in items}


def key(kind: str, preset_id: str) -> str:
    return f"{kind}-{preset_id}"


def validate(kind: str, preset_id: str) -> str:
    """Подпись пресета; KeyError — такого вида или пресета нет."""
    if kind not in KINDS:
        raise KeyError("Неизвестный вид сэмпла")
    label = _labels(kind).get(preset_id)
    if label is None:
        raise KeyError("Неизвестный жанр или настроение")
    return label


def title(kind: str, preset_id: str) -> str:
    return f"Сэмпл: {validate(kind, preset_id)}"


def language(kind: str, preset_id: str) -> str:
    """Язык вокала сэмпла: жанры — английский, кроме «национальных»; настроения — русский."""
    if kind == "mood":
        return "ru"
    return presets.GENRE_LANGUAGE.get(preset_id, "en")


def build_request(kind: str, preset_id: str) -> dict[str, Any]:
    """Запрос генерации сэмпла: только этот жанр / настроение, остальное решает LM (вокал, текст, темп)."""
    validate(kind, preset_id)
    return {
        "vocal_language": language(kind, preset_id),
        "prompt": "",
        "genres": [preset_id] if kind == "genre" else [],
        "moods": [preset_id] if kind == "mood" else [],
        # жанр без обязательного вокала — инструментальный сэмпл; настроения — с вокалом на выбор LM
        "vocal": "none" if kind == "genre" and preset_id not in presets.VOCAL_GENRES else "auto",
        "lyrics": "",
        "auto_lyrics": True,
        "thinking": True,
        "duration": SAMPLE_SECONDS,
        "duration_mode": "exact",   # сэмпл — отрывок одной длины, а не законченная песня
        "temperature": 0.85,
        "guidance": 7.0,
        "batch": 1,
        "title": title(kind, preset_id),
        "sample": {"kind": kind, "id": preset_id},
    }


def all_presets() -> list[tuple[str, str]]:
    """(вид, id) всех пресетов библиотеки в порядке показа."""
    return [(kind, i) for kind in KINDS for i in _labels(kind)]


# ------------------------------------------------------------------ диск
def folder(kind: str) -> Path:
    return SAMPLES_DIR / FOLDERS[kind]


for _kind in KINDS:   # разделы видны на диске сразу: в них можно класть свои файлы
    folder(_kind).mkdir(parents=True, exist_ok=True)


def sync() -> bool:
    """Перечитывает папки сэмплов; True — набор изменился. Неизменившиеся файлы заново не открываются."""
    global _found, revision
    with _lock:
        found: dict[str, list[dict[str, Any]]] = {}
        alive: set[str] = set()
        for kind in KINDS:
            by_label = {files.clean_name(label).casefold(): i for i, label in _labels(kind).items()}
            directory = folder(kind)
            if not directory.is_dir():
                continue
            with os.scandir(directory) as it:
                entries = [e for e in it if not e.name.startswith(".") and e.is_file()
                           and os.path.splitext(e.name)[1].lower() in tags.EXTENSIONS]
            for e in entries:
                st = e.stat()
                sig = (st.st_size, st.st_mtime_ns)
                item = _describe(Path(e.path), sig)
                if item is None:
                    continue
                alive.add(e.path)
                named = by_label.get(item["title"].casefold())
                preset_id = named or (item["preset"] if item["preset"] in _labels(kind) else None)
                if preset_id:
                    found.setdefault(key(kind, preset_id), []).append(
                        {**item, "kind": kind, "id": preset_id, "_order": (named is None, -st.st_mtime_ns)})
        for candidates in found.values():
            candidates.sort(key=lambda c: c["_order"])
        for path in [p for p in _cache if p not in alive]:
            del _cache[path]
        if found == _found:
            return False
        _found = found
        revision += 1
        return True


def _describe(path: Path, sig: tuple[int, int]) -> dict[str, Any] | None:
    cached = _cache.get(str(path))
    if cached and cached[0] == sig:
        return cached[1]
    try:
        info = tags.read(path)
    except OSError:
        return None   # файл занят или ещё копируется — прочитаем на следующем проходе
    except tags.TagError as exc:
        logger.debug("{}", exc)
        info = tags.AudioInfo()
    meta = metadata.normalize(info.meta or metadata.foreign(info, "", sig[1] / 1e9))
    sample = meta.get("sample") if isinstance(meta.get("sample"), dict) else {}
    vocal = (meta["params"].get("request") or {}).get("vocal") or "auto"
    item = {
        "title": path.stem, "filename": path.name, "fmt": path.suffix[1:].lower(),
        "version": sig[1],                        # в адресе аудио: браузер не возьмёт прежний файл из кэша
        "preset": sample.get("id"),
        "external": info.meta is None,            # файл положил пользователь
        "duration": info.duration or meta["duration"],
        "created_at": meta["created_at"] or sig[1] / 1e9,
        "dit": meta.get("model"),
        "instrumental": bool(meta.get("instrumental", presets.is_instrumental(vocal))),
        "negative": meta["params"].get("negative"),
        **{k: meta.get(k) for k in ("seed", "gen_seconds", "caption", "lyrics", "language", "bpm", "keyscale")},
    }
    _cache[str(path)] = (sig, item)
    return item


def list_samples() -> dict[str, dict[str, Any]]:
    """{ключ: описание} готовых сэмплов."""
    with _lock:
        sync()
        return {k: {n: v for n, v in c[0].items() if n not in ("_order", "preset")} for k, c in _found.items()}


def _paths(kind: str, preset_id: str) -> list[Path]:
    validate(kind, preset_id)
    with _lock:
        sync()
        return [folder(kind) / c["filename"] for c in _found.get(key(kind, preset_id), [])]


def sample_file(kind: str, preset_id: str) -> Path:
    paths = _paths(kind, preset_id)
    if not paths:
        raise KeyError("Сэмпла ещё нет")
    return paths[0]


def store(kind: str, preset_id: str, src: Path, meta: dict[str, Any]) -> Path:
    """Записывает метаданные в готовый файл и ставит его на место; прежний сэмпл того же пресета заменяется."""
    name = files.clean_name(validate(kind, preset_id))
    with _lock:
        previous = _paths(kind, preset_id)
        folder(kind).mkdir(parents=True, exist_ok=True)
        dst = folder(kind) / f"{name}{src.suffix.lower()}"
        for c in _found.get(key(kind, preset_id), []):
            if c["external"]:   # файл пользователя не затираем, а отправляем в корзину
                files.trash(folder(kind) / c["filename"])
        tags.write(src, name, {**meta, "sample": {"kind": kind, "id": preset_id}})
        files.install(src, dst)
        for old in previous:
            if not (old.exists() and os.path.samefile(old, dst)):
                old.unlink(missing_ok=True)
        sync()
    return dst


def delete(kind: str, preset_id: str) -> None:
    """Отправляет сэмпл в корзину."""
    with _lock:
        paths = _paths(kind, preset_id)
        if not paths:
            raise KeyError("Сэмпла нет")
        for path in paths:
            files.trash(path)
        sync()


def delete_all() -> int:
    """Отправляет в корзину все сэмплы; возвращает их число."""
    with _lock:
        sync()
        keys = list(_found)
        for k in keys:
            for c in _found[k]:
                files.trash(folder(c["kind"]) / c["filename"])
        sync()
    return len(keys)
