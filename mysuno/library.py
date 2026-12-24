"""Архив — папка tracks/ на диске: папки архива — это папки, подпись трека — имя файла, метаданные — внутри файла.

Источник правды — диск. База data/index.db — только кэш для быстрых списков и поиска: её можно удалить, и она
соберётся заново по файлам. Правки извне (Проводник, другие программы) находит sync(), её раз в секунду-две
вызывает LibraryWatcher.

Порядок записи всегда «сначала файл, потом кэш». Если файл занят другой программой, изменение метаданных остаётся в кэше
с пометкой dirty и дописывается в файл, как только он освободится.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from . import config, files, metadata, tags

ALL = "*"           # «Все треки»: такого имени папки в Windows быть не может
ROOT = ""           # треки без папки лежат в корне
_VERSION = 1
_MODEL = "IFNULL(CAST(json_extract(meta, '$.model') AS TEXT), '')"   # пусто — модель неизвестна
_SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id         TEXT PRIMARY KEY,
    path       TEXT NOT NULL UNIQUE,         -- относительно корня, через «/»
    folder     TEXT NOT NULL,
    title      TEXT NOT NULL,
    size       INTEGER NOT NULL,
    mtime_ns   INTEGER NOT NULL,
    audio_key  TEXT,                         -- отпечаток звука без тегов
    duration   REAL,
    created_at REAL NOT NULL,
    rating     INTEGER NOT NULL DEFAULT 0,   -- 1 лайк, -1 дизлайк, 0 без оценки
    own        INTEGER NOT NULL DEFAULT 0,   -- 1 — в файле есть (или должна быть) запись MySuno
    dirty      INTEGER NOT NULL DEFAULT 0,   -- 1 — запись ещё не дошла до файла
    search     TEXT NOT NULL DEFAULT '',
    meta       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_folder ON tracks(folder);
CREATE INDEX IF NOT EXISTS idx_created ON tracks(created_at DESC);
"""
_RATING_FILTERS = {
    "all": "1=1",
    "visible": "rating >= 0",      # по умолчанию: без дизлайков
    "liked": "rating = 1",
    "disliked": "rating = -1",
    "unrated": "rating = 0",
}
_RETRY_SECONDS = 20                # пауза перед повторной записью тегов в занятый файл


def _rating_cond(rating: str) -> str:
    if rating not in _RATING_FILTERS:
        raise ValueError("Неизвестный фильтр оценки")
    return _RATING_FILTERS[rating]


class Library:
    """Потокобезопасна: все операции идут под одной блокировкой, поэтому sync не видит их на полпути."""

    def __init__(self, root: Path | str, index: Path | str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.revision = 1                                          # растёт при любом изменении — по нему UI обновляется
        self.on_removed: Callable[[str], None] | None = None       # трек исчез (удалён в программе или на диске)
        self.on_folder_moved: Callable[[str, str], None] | None = None
        self._lock = threading.RLock()
        self._folders: list[str] = []
        self._retry_at: dict[str, float] = {}
        self._conn = _open_index(Path(index))
        self._clean_temp()
        self.sync()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- папки ---------------------------------------------------------
    def list_folders(self, rating: str = "all", model: str = ALL) -> dict[str, Any]:
        """Дерево папок со счётчиками (с учётом фильтров оценки и модели). count — треки в самой папке, без вложенных.

        models — какие модели есть среди треков (с учётом оценки, но не папки): из них состоит фильтр по модели.
        """
        cond = _rating_cond(rating)
        with self._lock:
            models = [{"id": m, "count": n} for m, n in self._conn.execute(
                f"SELECT {_MODEL} AS m, COUNT(*) AS n FROM tracks WHERE {cond} GROUP BY m ORDER BY n DESC, m")]
            by_model, args = ("", []) if model == ALL else (f" AND {_MODEL} = ?", [model])
            counts = dict(self._conn.execute(
                f"SELECT folder, COUNT(*) FROM tracks WHERE {cond}{by_model} GROUP BY folder", args).fetchall())
            folders = [{"path": p, "name": p.rsplit("/", 1)[-1], "parent": _parent(p), "depth": p.count("/"),
                        "count": counts.get(p, 0)} for p in self._folders]
            return {"folders": folders, "total": sum(counts.values()), "unfiled": counts.get(ROOT, 0),
                    "models": models, "root": str(self.root), "revision": self.revision}

    def create_folder(self, name: str, parent: str = ROOT) -> dict[str, Any]:
        name = files.clean_name(name)
        with self._lock:
            target = self._dir(parent) / name
            self._check_length(target)
            try:
                target.mkdir()
            except FileExistsError as exc:
                raise ValueError("Папка с таким именем уже существует") from exc
            self._folders_changed()
            path = _join(parent, name)
            return {"path": path, "name": name, "parent": parent, "depth": path.count("/"), "count": 0}

    def rename_folder(self, path: str, name: str) -> str:
        """Переименовывает папку на диске; возвращает её новый путь."""
        return self._relocate_folder(path, _join(_parent(path), files.clean_name(name)))

    def move_folder(self, path: str, parent: str) -> str:
        if parent == path or parent.startswith(path + "/"):
            raise ValueError("Нельзя переместить папку в неё саму")
        self._dir(parent)
        return self._relocate_folder(path, _join(parent, path.rsplit("/", 1)[-1]))

    def _relocate_folder(self, old: str, new: str) -> str:
        if old == ROOT:
            raise KeyError("Папка не найдена")
        with self._lock:
            src = self._dir(old)
            if new == old:
                return old
            dst = self.root.joinpath(*new.split("/"))
            self._check_length(dst)
            try:
                files.move(src, dst)
            except FileExistsError as exc:
                raise ValueError("Папка с таким именем уже существует") from exc
            with self._conn:
                for r in self._conn.execute("SELECT id, path, folder FROM tracks WHERE folder = ? OR substr(folder, 1, ?) = ?",
                                            (old, len(old) + 1, old + "/")).fetchall():
                    self._conn.execute("UPDATE tracks SET path = ?, folder = ? WHERE id = ?",
                                       (new + r["path"][len(old):], new + r["folder"][len(old):], r["id"]))
            self._folders_changed()
        if self.on_folder_moved:
            self.on_folder_moved(old, new)
        return new

    def delete_folder(self, path: str) -> int:
        """Отправляет папку со всем содержимым в корзину; возвращает число треков в ней."""
        if path == ROOT:
            raise KeyError("Папка не найдена")
        with self._lock:
            files.trash(self._dir(path))
            before = self._count()
            self.sync()
            return before - self._count()

    def folder_path(self, path: str) -> Path:
        with self._lock:
            return self._dir(path)

    # ---- треки ---------------------------------------------------------
    def add_file(self, src: Path, *, title: str, folder: str = ROOT, meta: dict[str, Any]) -> dict[str, Any]:
        """Записывает метаданные в готовый файл и переносит его в архив. Занятое название получает номер."""
        ext = src.suffix.lower()
        title = files.clean_name(title, "Название")
        with self._lock:
            target_dir = self._dir(folder, create=True)
            dst = self._free_path(target_dir, title, ext)
            dirty = False
            try:
                tags.write(src, dst.stem, meta)
            except (tags.TagError, OSError) as exc:   # готовый трек важнее: сохраняем, теги допишет sync
                logger.warning("Трек сохранён, но метаданные пока не записаны: {}", exc)
                dirty = True
            files.install(src, dst)
            rel = self._rel(dst)
            with self._conn:
                self._save(rel, meta["id"], metadata.normalize(meta), dst.stat(), tags.audio_key(dst),
                           meta.get("duration"), own=True, dirty=dirty)
            if folder not in self._folders and folder != ROOT:
                self._folders = self._scan()[0]
            self.revision += 1
            return self.get_track(meta["id"])  # type: ignore[return-value]

    def get_track(self, track_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._row(track_id)
        return _track(row, self.root) if row else None

    def track_path(self, track_id: str) -> Path:
        """Файл трека; KeyError — трека или файла нет."""
        with self._lock:
            row = self._row(track_id)
        path = self._abs(row["path"]) if row else None
        if path is None:
            raise KeyError("Трек не найден")
        if not path.is_file():
            raise KeyError("Файл трека удалён с диска")
        return path

    def list_tracks(self, folder: str = ALL, search: str = "", rating: str = "all",
                    model: str = ALL) -> list[dict[str, Any]]:
        """folder: ALL — все, ROOT — без папки, иначе путь папки. Поиск внутри папки захватывает и вложенные.
        model: ALL — любая, пусто — модель неизвестна (свои файлы), иначе имя модели."""
        sql, args = f"SELECT * FROM tracks WHERE {_rating_cond(rating)}", []
        words = search.casefold().split()
        if folder != ALL:
            if words and folder != ROOT:
                sql += " AND (folder = ? OR substr(folder, 1, ?) = ?)"
                args += [folder, len(folder) + 1, folder + "/"]
            else:
                sql += " AND folder = ?"
                args.append(folder)
        if model != ALL:
            sql += f" AND {_MODEL} = ?"
            args.append(model)
        for word in words:
            sql += " AND instr(search, ?) > 0"
            args.append(word)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY created_at DESC, path", args).fetchall()
        return [_track(r, self.root) for r in rows]

    def update_track(self, track_id: str, *, title: str | None = None, folder: str | None = None,
                     rating: int | None = None) -> dict[str, Any]:
        """Переименование и перенос меняют файл на диске, оценка — метаданные внутри него."""
        if rating not in (None, -1, 0, 1):
            raise ValueError("Оценка должна быть -1, 0 или 1")
        if title is not None:
            title = files.clean_name(title, "Название")
        with self._lock:
            row = self._row(track_id)
            if not row:
                raise KeyError("Трек не найден")
            src = self.track_path(track_id)
            target_dir = self._dir(folder) if folder is not None else src.parent
            if target_dir != src.parent:
                dst = self._free_path(target_dir, title or src.stem, src.suffix)
            else:
                dst = src.with_name((title or src.stem) + src.suffix)
                self._check_length(dst)
            meta, dirty = json.loads(row["meta"]), bool(row["dirty"])
            if str(dst) != str(src):   # сравнение Path в Windows не видит смены регистра
                try:
                    files.move(src, dst)
                except FileExistsError as exc:
                    raise ValueError(f"В этой папке уже есть трек «{dst.stem}»") from exc
                dirty = dirty or (bool(row["own"]) and dst.stem != src.stem)
            own = bool(row["own"])
            if rating is not None and rating != row["rating"]:
                meta["rating"], own, dirty = rating, True, True
            with self._conn:
                self._save(self._rel(dst), track_id, meta, dst.stat(), row["audio_key"], row["duration"], own, dirty)
            self._retry_at.pop(track_id, None)
            self._flush_dirty()
            self.revision += 1
            return self.get_track(track_id)  # type: ignore[return-value]

    def delete_track(self, track_id: str) -> None:
        """Отправляет файл в корзину. Метаданные — внутри него, поэтому восстановленный трек вернётся целиком."""
        with self._lock:
            row = self._row(track_id)
            if not row:
                raise KeyError("Трек не найден")
            files.trash(self._abs(row["path"]))
            with self._conn:
                self._conn.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
            self.revision += 1
        self._removed([track_id])

    # ---- синхронизация с диском ------------------------------------------
    def sync(self) -> bool:
        """Приводит кэш в соответствие с диском; True — что-то изменилось."""
        with self._lock:
            try:
                folders, found, unreadable = self._scan()
            except OSError as exc:   # папка недоступна (отключён диск): это не «все треки удалены»
                logger.warning("Папка архива недоступна: {}", exc)
                return False
            rows = {r["path"]: r for r in self._conn.execute("SELECT id, path, size, mtime_ns FROM tracks")}
            changed = [p for p, sig in found.items()
                       if p not in rows or (rows[p]["size"], rows[p]["mtime_ns"]) != sig]
            gone = [p for p in rows if p not in found and not any(p.startswith(u + "/") for u in unreadable)]
            removed: list[str] = []
            touched = folders != self._folders
            self._folders = folders
            if changed or gone:
                seen, removed = self._absorb(changed, gone, found)
                touched = touched or seen
            self._flush_dirty()
            if touched:
                self.revision += 1
        self._removed(removed)
        return touched

    def _absorb(self, changed: list[str], gone: list[str], found: dict[str, tuple[int, int]]) -> tuple[bool, list[str]]:
        """Новые, изменённые и пропавшие файлы. Пропавший и новый с тем же id или звуком — это перенос."""
        infos: dict[str, tuple[tags.AudioInfo, str | None]] = {}
        for path in changed:
            try:
                infos[path] = tags.read(self._abs(path)), tags.audio_key(self._abs(path))
            except FileNotFoundError:
                continue
            except OSError:
                continue   # файл ещё копируется или занят — вернёмся к нему на следующем проходе
            except tags.TagError as exc:
                logger.debug("{}", exc)
                infos[path] = tags.AudioInfo(), None

        # Свободные записи кэша: файл исчез или на его месте теперь другое содержимое
        pool = {p: r for p in (*gone, *infos) if (r := self._conn.execute("SELECT * FROM tracks WHERE path = ?", (p,)).fetchone())}
        old_ids = {r["id"] for r in pool.values()}
        with self._conn:
            self._conn.executemany("DELETE FROM tracks WHERE path = ?", [(p,) for p in pool])
            alive = {r[0] for r in self._conn.execute("SELECT id FROM tracks")}
            before = {r["id"]: (r["path"], r["meta"], r["duration"]) for r in pool.values()}

            def original_first(path: str) -> tuple:
                """При совпадении id оригиналом считается файл на прежнем месте, затем — с прежним названием."""
                meta = infos[path][0].meta or {}
                same_place = path in pool and pool[path]["id"] == meta.get("id")
                return not same_place, meta.get("title") != _stem(path), path

            touched = False
            for path in sorted(infos, key=original_first):
                info, key = infos[path]
                row = self._match(path, info, key, pool)
                track_id, meta, own, dirty = self._identify(path, info, key, row, alive, found[path][1] / 1e9)
                alive.add(track_id)
                self._save(path, track_id, meta, found[path], key, info.duration or meta.get("duration"), own, dirty)
                now = self._row(track_id)
                touched = touched or before.get(track_id) != (now["path"], now["meta"], now["duration"])
        removed = [i for i in old_ids if i not in alive]
        return touched or bool(removed), removed

    @staticmethod
    def _match(path: str, info: tags.AudioInfo, key: str | None, pool: dict[str, sqlite3.Row]) -> sqlite3.Row | None:
        """Запись кэша, которой соответствует файл, — изымается из pool."""
        def take(test) -> sqlite3.Row | None:
            order = sorted(pool, key=lambda p: p != path)   # сначала та же позиция
            hit = next((p for p in order if test(p, pool[p])), None)
            return pool.pop(hit) if hit is not None else None

        if info.meta and metadata.valid_id(info.meta.get("id")):
            return take(lambda p, r: r["id"] == info.meta["id"])
        if key:
            return take(lambda p, r: r["audio_key"] == key)
        # формат без отпечатка звука: тот же файл — это то же место (или имя) и та же длительность
        return take(lambda p, r: r["audio_key"] is None and _stem(p) == _stem(path) and r["duration"] == info.duration)

    @staticmethod
    def _identify(path: str, info: tags.AudioInfo, key: str | None, row: sqlite3.Row | None, alive: set[str],
                  mtime: float) -> tuple[str, dict[str, Any], bool, bool]:
        """(id, запись, есть ли она в файле, надо ли её дописать)."""
        cached = json.loads(row["meta"]) if row else None
        if row and row["own"] and (row["dirty"] or not info.meta):
            # неотправленная правка либо теги стёрты другой программой — возвращаем запись в файл
            return row["id"], cached, True, True
        if info.meta:
            meta = metadata.normalize(info.meta)
            track_id = meta.get("id")
            if not metadata.valid_id(track_id) or track_id in alive:   # копия файла — самостоятельный трек
                track_id = _new_id()
            stale = meta.get("id") != track_id or info.meta.get("title") != _stem(path)
            return track_id, {**meta, "id": track_id}, True, stale
        if row:
            return row["id"], cached, False, False
        track_id = hashlib.sha1((key or path).encode()).hexdigest()[:16]   # постоянный id, хотя в файл ничего не пишем
        if track_id in alive:
            track_id = _new_id()
        return track_id, metadata.foreign(info, track_id, mtime), False, False

    def _flush_dirty(self) -> None:
        """Дописывает отложенные метаданные в файлы."""
        now = time.monotonic()
        for r in self._conn.execute("SELECT * FROM tracks WHERE dirty = 1").fetchall():
            if self._retry_at.get(r["id"], 0) > now:
                continue
            path = self._abs(r["path"])
            try:
                tags.write(path, path.stem, json.loads(r["meta"]))
                st = path.stat()
            except FileNotFoundError:
                continue
            except (OSError, tags.TagError) as exc:
                logger.warning("Метаданные пока не записаны в файл: {}", exc)
                self._retry_at[r["id"]] = now + _RETRY_SECONDS
                continue
            self._retry_at.pop(r["id"], None)
            with self._conn:
                self._conn.execute("UPDATE tracks SET dirty = 0, size = ?, mtime_ns = ? WHERE id = ?",
                                   (st.st_size, st.st_mtime_ns, r["id"]))

    def _scan(self) -> tuple[list[str], dict[str, tuple[int, int]], list[str]]:
        """Обход диска: папки, {файл: (размер, время)} и папки, которые не удалось прочитать."""
        folders: list[str] = []
        found: dict[str, tuple[int, int]] = {}
        unreadable: list[str] = []

        def walk(directory: str, rel: str) -> None:
            with os.scandir(directory) as it:
                entries = list(it)
            for e in entries:
                if e.name.startswith("."):
                    continue
                path = _join(rel, e.name)
                if e.is_dir(follow_symlinks=False):
                    if e.is_junction() or _hidden(e):   # ссылки могут зациклить обход
                        continue
                    folders.append(path)
                    try:
                        walk(e.path, path)
                    except OSError:
                        unreadable.append(path)
                elif os.path.splitext(e.name)[1].lower() in tags.EXTENSIONS and e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    found[path] = (st.st_size, st.st_mtime_ns)

        walk(str(self.root), ROOT)
        return sorted(folders, key=lambda p: p.casefold().split("/")), found, unreadable

    # ---- внутреннее ------------------------------------------------------
    def _save(self, path: str, track_id: str, meta: dict[str, Any], stat: os.stat_result | tuple[int, int],
              audio_key: str | None, duration: float | None, own: bool, dirty: bool = False) -> None:
        size, mtime = stat if type(stat) is tuple else (stat.st_size, stat.st_mtime_ns)
        title = _stem(path)
        text = "\n".join([title, meta.get("prompt") or "", meta.get("caption") or "", meta.get("model") or "",
                          " ".join(g for g in meta.get("genres") or [] if isinstance(g, str))]).casefold()
        self._conn.execute(
            "INSERT OR REPLACE INTO tracks(id, path, folder, title, size, mtime_ns, audio_key, duration, created_at, rating,"
            " own, dirty, search, meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (track_id, path, _parent(path), title, size, mtime, audio_key, duration,
             meta.get("created_at") or mtime / 1e9, meta.get("rating") or 0, int(own), int(dirty), text,
             json.dumps(meta, ensure_ascii=False)))

    def _row(self, track_id: str) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()

    def _count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _abs(self, rel: str) -> Path:
        return self.root.joinpath(*rel.split("/"))

    def _dir(self, folder: str, create: bool = False) -> Path:
        """Папка архива по её пути; выйти за пределы корня нельзя."""
        if folder == ROOT:
            return self.root
        parts = folder.split("/")
        if any(not p or p.startswith(".") or set(p) & set('\\:*?"<>|') for p in parts):
            raise KeyError("Папка не найдена")
        path = self.root.joinpath(*parts)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise KeyError("Папка не найдена")
        return path

    @staticmethod
    def _check_length(path: Path) -> None:
        if len(str(path)) > files.PATH_LIMIT:
            raise ValueError("Слишком длинное название: полный путь к файлу не помещается в ограничение Windows")

    def _free_path(self, directory: Path, title: str, ext: str) -> Path:
        """«Рок», а если занято — «Рок 1», «Рок 2», … (без учёта регистра и расширения)."""
        room = min(files.NAME_LIMIT, files.PATH_LIMIT - len(str(directory)) - 1 - len(ext))
        if room < 8:
            raise ValueError("Слишком глубокая папка: путь не помещается в ограничение Windows")
        taken = {p.stem.casefold() for p in directory.iterdir() if p.suffix.lower() in tags.EXTENSIONS}
        name, n = title[:room].strip().rstrip("."), 0
        while name.casefold() in taken:
            n += 1
            name = f"{title[:room - len(str(n)) - 1].strip()} {n}"
        return directory / f"{name}{ext}"

    def _folders_changed(self) -> None:
        self._folders = self._scan()[0]
        self.revision += 1

    def _removed(self, ids: list[str]) -> None:
        for track_id in ids:
            self._retry_at.pop(track_id, None)
            if self.on_removed:
                self.on_removed(track_id)

    def _clean_temp(self) -> None:
        """Остатки прерванной записи: сам файл при этом цел."""
        for p in self.root.rglob(files.TMP_PREFIX + "*"):
            p.unlink(missing_ok=True)


class Watcher:
    """Фоновый поток: следит за папками и подхватывает изменения, сделанные вне программы."""

    def __init__(self, *sources: Callable[[], Any], interval: float = 1.5):
        self._sources, self._interval = sources, interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="library-watcher", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        last = ""
        while not self._stop.wait(self._interval):
            for source in self._sources:
                try:
                    source()
                    last = ""
                except Exception as exc:  # noqa: BLE001 — слежение не должно умирать; одинаковые ошибки не повторяем
                    if str(exc) != last:
                        last = str(exc)
                        logger.exception("Сбой синхронизации с диском")


def _open_index(path: Path) -> sqlite3.Connection:
    """Открывает кэш; повреждённый или другой версии — пересоздаёт, данные при этом остаются в файлах."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        conn = sqlite3.connect(str(path), check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != _VERSION:
                conn.execute("DROP TABLE IF EXISTS tracks")
            conn.executescript(_SCHEMA)
            conn.execute(f"PRAGMA user_version = {_VERSION}")
            conn.execute("SELECT COUNT(*) FROM tracks").fetchone()
            conn.commit()
            return conn
        except sqlite3.DatabaseError:
            conn.close()
            if attempt:
                raise
            logger.warning("Кэш архива повреждён — собираю заново по файлам")
            for suffix in ("", "-wal", "-shm"):
                Path(f"{path}{suffix}").unlink(missing_ok=True)
    raise AssertionError


def _track(row: sqlite3.Row, root: Path) -> dict[str, Any]:
    meta = json.loads(row["meta"])
    filename = row["path"].rsplit("/", 1)[-1]
    return {
        "id": row["id"],
        "title": row["title"],
        "folder": row["folder"],
        "filename": filename,
        "location": str(root.joinpath(*row["path"].split("/"))),
        "fmt": filename.rsplit(".", 1)[-1].lower(),
        "size": row["size"],
        "duration": row["duration"],
        "created_at": row["created_at"],
        "rating": row["rating"],
        "external": not meta.get("params"),   # файл принесён извне: параметров генерации нет
        "pending": bool(row["dirty"]),        # метаданные ещё не дошли до файла
        **{k: meta.get(k) for k in ("model", "lm_model", "bpm", "keyscale", "seed", "gen_seconds")},
        **{k: meta.get(k) or "" for k in ("prompt", "caption", "lyrics")},
        "params": meta.get("params") or {},
    }


def _hidden(entry: os.DirEntry) -> bool:
    attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attrs & 0x6)   # скрытые и системные


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def _parent(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ROOT


def _stem(path: str) -> str:
    return os.path.splitext(path.rsplit("/", 1)[-1])[0]


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


_instance: Library | None = None


def get_library() -> Library:
    global _instance
    if _instance is None:
        from . import migrate

        migrate.run()
        _instance = Library(config.TRACKS_DIR, config.INDEX_FILE)
    return _instance
