"""Переезд со старого хранения (data/tracks/<id>.flac + library.db, data/samples + index.json) на папки tracks/ и samples/.

Запускается сам при старте, если находит старую базу. Каждый файл копируется на новое место вместе с метаданными,
копия проверяется, и только потом исчезает оригинал — прерванный переезд продолжится при следующем запуске.
Прежние library.db и index.json остаются в data/backup.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from loguru import logger

from . import config, files, metadata, tags

BACKUP_DIR = config.DATA / "backup"
OLD_DB = config.DATA / "library.db"
OLD_TRACKS = config.DATA / "tracks"
OLD_SAMPLES = config.DATA / "samples"


def run() -> None:
    if OLD_DB.exists():
        _tracks()
    if (OLD_SAMPLES / "index.json").exists():
        _samples()


def _tracks() -> None:
    started = time.time()
    conn = sqlite3.connect(str(OLD_DB))
    conn.row_factory = sqlite3.Row
    folders = {r["id"]: files.clean_name(r["name"]) for r in conn.execute("SELECT id, name FROM folders")}
    rows = conn.execute("SELECT * FROM tracks ORDER BY created_at, rowid").fetchall()
    logger.info("Переношу архив в {}: треков {}, папок {}", config.TRACKS_DIR, len(rows), len(folders))
    for name in folders.values():
        (config.TRACKS_DIR / name).mkdir(parents=True, exist_ok=True)

    moved, missing, failed = 0, [], []
    done = _embedded_ids(config.TRACKS_DIR)
    for r in rows:
        src = OLD_TRACKS / r["filename"]
        if r["id"] in done:   # перенесён прошлым, прерванным запуском
            src.unlink(missing_ok=True)
            continue
        if not src.is_file():
            missing.append(r["title"])
            continue
        directory = config.TRACKS_DIR / folders.get(r["folder_id"], "")
        try:
            _copy(src, _free(directory, files.clean_name(r["title"], "Название"), src.suffix.lower()),
                  track_meta(dict(r), folders), r["created_at"])
            src.unlink()
            moved += 1
        except Exception as exc:  # noqa: BLE001 — один плохой файл не должен срывать переезд
            logger.error("Не удалось перенести «{}» ({}): {}", r["title"], src.name, exc)
            failed.append(r["title"])
    conn.close()
    _ui_state(folders)
    logger.info("Архив перенесён: {} треков за {:.0f} с{}", moved, time.time() - started,
                f"; файлов не было на диске: {len(missing)}" if missing else "")
    if failed:
        logger.warning("Не перенесены: {}. Повторю при следующем запуске", ", ".join(failed))
        return
    _checkpoint(OLD_DB)
    _to_backup(OLD_DB)
    if OLD_TRACKS.is_dir():
        leftovers = list(OLD_TRACKS.iterdir())   # файлы без записи в базе: в архиве их не было
        for p in leftovers:
            _to_backup(p, "tracks-without-record")
        if leftovers:
            logger.info("Файлы, которых не было в базе ({}), лежат в {}", len(leftovers), BACKUP_DIR / "tracks-without-record")
        OLD_TRACKS.rmdir()


def _samples() -> None:
    from . import samples

    index = json.loads((OLD_SAMPLES / "index.json").read_text(encoding="utf-8"))
    failed = 0
    for entry in index.values():
        src = OLD_SAMPLES / entry.get("filename", "")
        if not src.is_file():
            continue
        try:
            label = files.clean_name(samples.validate(entry["kind"], entry["id"]))
            dst = samples.folder(entry["kind"]) / f"{label}{src.suffix.lower()}"
            _copy(src, dst, sample_meta(entry), entry["created_at"])
            src.unlink()
        except Exception as exc:  # noqa: BLE001
            logger.error("Не удалось перенести сэмпл {}: {}", src.name, exc)
            failed += 1
    logger.info("Сэмплы перенесены в {}", config.SAMPLES_DIR)
    if failed:
        return
    _to_backup(OLD_SAMPLES / "index.json", name="samples-index.json")
    for p in list(OLD_SAMPLES.iterdir()):
        _to_backup(p, "samples-without-record")
    OLD_SAMPLES.rmdir()


# ------------------------------------------------------------------ записи
def track_meta(row: dict[str, Any], folders: dict[int, str]) -> dict[str, Any]:
    """Строка прежней базы → запись для файла."""
    try:
        params = json.loads(row.get("params") or "{}")
    except ValueError:
        params = {}
    if isinstance(params.get("request"), dict):
        params["request"] = _folder_field(params["request"], folders)
    return metadata.build(track_id=row["id"], created_at=row["created_at"], rating=row.get("rating") or 0,
                          duration=row["duration"], seed=row["seed"], gen_seconds=row["gen_seconds"],
                          prompt=row["prompt"], caption=row["caption"], lyrics=row["lyrics"], params=params)


def sample_meta(entry: dict[str, Any]) -> dict[str, Any]:
    from . import samples

    params = {"request": samples.build_request(entry["kind"], entry["id"]), "negative": entry.get("negative"),
              "plan": {"dit": entry.get("dit")}}
    meta = metadata.build(track_id=os.urandom(8).hex(), created_at=entry.get("created_at"), params=params,
                          **{k: entry.get(k) for k in ("duration", "seed", "gen_seconds", "caption", "lyrics")},
                          language=entry.get("language"), instrumental=bool(entry.get("instrumental")),
                          sample={"kind": entry["kind"], "id": entry["id"]})
    return {**meta, "bpm": meta["bpm"] or metadata.first_bpm(entry.get("bpm")),
            "keyscale": meta["keyscale"] or metadata.first_key(entry.get("keyscale"))}


def _folder_field(request: dict[str, Any], folders: dict[int, str]) -> dict[str, Any]:
    if "folder_id" not in request:
        return request
    request = dict(request)
    request["folder"] = folders.get(request.pop("folder_id"), "")
    return request


def _ui_state(folders: dict[int, str]) -> None:
    """В сохранённых формах папка была номером."""
    try:
        state = json.loads(config.UI_STATE_FILE.read_text(encoding="utf-8"))
        state = {k: _folder_field(v, folders) if isinstance(v, dict) else v for k, v in state.items()}
        config.UI_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError, AttributeError):
        pass


# ------------------------------------------------------------------ файлы
def _copy(src: Path, dst: Path, meta: dict[str, Any], created_at: float) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = files.temp_beside(dst)
    try:
        shutil.copyfile(src, tmp)
        tags.write(tmp, dst.stem, meta)   # внутри — проверка, что запись читается, а звук не изменился
        if tags.audio_key(tmp) != tags.audio_key(src):
            raise tags.TagError("копия отличается от оригинала")
        os.utime(tmp, (created_at, created_at))   # в Проводнике останется дата создания трека
        files.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def _free(directory: Path, title: str, ext: str) -> Path:
    taken = {p.stem.casefold() for p in directory.iterdir()} if directory.is_dir() else set()
    name, n = title, 0
    while name.casefold() in taken:
        n += 1
        name = f"{title} {n}"
    return directory / f"{name}{ext}"


def _embedded_ids(root: Path) -> set[str]:
    ids = set()
    for p in root.rglob("*") if root.is_dir() else ():
        if p.suffix.lower() in tags.EXTENSIONS and not files.is_temp(p.name):
            try:
                ids.add((tags.read(p).meta or {}).get("id"))
            except (tags.TagError, OSError):
                continue
    return ids


def _checkpoint(db: Path) -> None:
    """Сливает журнал WAL в сам файл базы, чтобы в backup попало всё."""
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.close()


def _to_backup(path: Path, sub: str = "", name: str = "") -> None:
    target = BACKUP_DIR / sub
    target.mkdir(parents=True, exist_ok=True)
    dst = target / (name or path.name)
    if dst.exists():
        dst = dst.with_name(f"{dst.stem}-{int(time.time())}{dst.suffix}")
    shutil.move(str(path), str(dst))
