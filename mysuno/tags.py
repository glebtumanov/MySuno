"""Метаданные внутри аудиофайла: файл сам несёт модель, параметры генерации, текст и оценку.

Полная запись — JSON в собственном поле MYSUNO. Рядом заполняются обычные теги (название, жанр, темп, текст,
комментарий с моделью и seed), чтобы их показывали Проводник и любой плеер. Где лежит запись:

    MP3, WAV, AIFF   ID3v2, кадр TXXX:MYSUNO
    FLAC, OGG, OPUS  комментарий Vorbis MYSUNO
    M4A              атом ----:com.mysuno:MYSUNO

Запись атомарна: теги пишутся в копию рядом, копия перечитывается, звук сверяется с исходным, и только потом
она заменяет файл. Прерванная запись оставляет прежний файл нетронутым.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import files

FIELD = "MYSUNO"
SCHEMA = 1
EXTENSIONS = {".flac", ".mp3", ".wav", ".ogg", ".oga", ".opus", ".m4a", ".aiff", ".aif"}
_MP4_KEY = "----:com.mysuno:MYSUNO"
_ID3 = {".mp3", ".wav", ".aiff", ".aif"}


class TagError(RuntimeError):
    """Файл не удалось прочитать или записать; исходный файл при этом не изменён."""


@dataclass
class AudioInfo:
    """Что прочитано из файла. meta — запись MySuno или None, если её нет (файл принесли извне)."""
    duration: float | None = None
    meta: dict[str, Any] | None = None
    title: str = ""
    genre: str = ""
    lyrics: str = ""


# ------------------------------------------------------------------ чтение
def read(path: Path) -> AudioInfo:
    audio = _open(path)
    ext = path.suffix.lower()
    tags = audio.tags
    length = getattr(audio.info, "length", None)
    info = AudioInfo(duration=round(float(length), 2) if length else None)
    if tags is None:
        return info
    if ext in _ID3:
        frame = tags.get(f"TXXX:{FIELD}")
        raw = frame.text[0] if frame and frame.text else None
        info.title, info.genre = _id3_text(tags, "TIT2"), _id3_text(tags, "TCON")
        lyrics = tags.getall("USLT")
        info.lyrics = lyrics[0].text if lyrics else ""
    elif ext == ".m4a":
        raw = bytes(tags[_MP4_KEY][0]).decode("utf-8", "replace") if tags.get(_MP4_KEY) else None
        info.title, info.genre, info.lyrics = (str((tags.get(k) or [""])[0]) for k in ("\xa9nam", "\xa9gen", "\xa9lyr"))
    else:
        first = lambda k: (tags.get(k) or [""])[0]  # noqa: E731
        raw = first(FIELD) or None
        info.title, info.genre, info.lyrics = first("TITLE"), first("GENRE"), first("LYRICS")
    info.meta = _parse(raw)
    return info


def _parse(raw: str | None) -> dict[str, Any] | None:
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("schema") else None


def _id3_text(tags, key: str) -> str:
    frame = tags.get(key)
    return str(frame.text[0]) if frame and frame.text else ""


def _open(path: Path):
    from mutagen import MutagenError
    from mutagen.aiff import AIFF
    from mutagen.flac import FLAC
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis
    from mutagen.wave import WAVE

    kinds = {".flac": (FLAC,), ".mp3": (MP3,), ".wav": (WAVE,), ".aiff": (AIFF,), ".aif": (AIFF,), ".m4a": (MP4,),
             ".opus": (OggOpus,), ".ogg": (OggVorbis, OggOpus), ".oga": (OggVorbis, OggOpus)}
    ext = path.suffix.lower()
    error: Exception | None = None
    for cls in kinds.get(ext, ()):
        try:
            return cls(path)
        except (MutagenError, OSError, ValueError, struct.error) as exc:
            error = exc
    if isinstance(error, OSError) or isinstance(getattr(error, "__context__", None), OSError):
        cause = error if isinstance(error, OSError) else error.__context__
        if isinstance(cause, FileNotFoundError):
            raise cause
    raise TagError(f"Не удалось прочитать «{path.name}»: {error or 'формат не поддерживается'}")


# ------------------------------------------------------------------ запись
def write(path: Path, title: str, meta: dict[str, Any]) -> None:
    """Записывает метаданные в файл; звук не меняется ни на бит. TagError / FileBusy — файл остался прежним."""
    record = {**meta, "schema": SCHEMA, "app": "MySuno", "title": title}
    raw = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    tmp = files.temp_beside(path)
    try:
        try:
            shutil.copyfile(path, tmp)
            _write_tags(tmp, title, raw, record)
            if read(tmp).meta != json.loads(raw):
                raise TagError("запись не прочиталась обратно")
            if audio_key(tmp) != audio_key(path):
                raise TagError("звук изменился при записи тегов")
            files.flush(tmp)
        except (TagError, FileNotFoundError):
            raise
        except PermissionError as exc:
            raise files.FileBusy(f"«{path.name}» занят другой программой") from exc
        except Exception as exc:  # noqa: BLE001 — любая ошибка записи: исходный файл не тронут
            raise TagError(f"Не удалось записать метаданные в «{path.name}»: {exc}") from exc
        files.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write_tags(path: Path, title: str, raw: str, record: dict[str, Any]) -> None:
    audio = _open(path)
    if audio.tags is None:
        audio.add_tags()
    tags, ext = audio.tags, path.suffix.lower()
    common = _common(record)
    if ext in _ID3:
        from mutagen.id3 import COMM, TBPM, TCON, TDRC, TIT2, TKEY, TSSE, TXXX, USLT

        put = lambda frame: tags.setall(frame.HashKey, [frame])  # noqa: E731
        put(TXXX(encoding=1, desc=FIELD, text=[raw]))
        put(TIT2(encoding=1, text=[title]))
        for key, frame in (("genre", TCON), ("bpm", TBPM), ("key", TKEY), ("date", TDRC), ("model", TSSE)):
            if common[key]:
                put(frame(encoding=1, text=[common[key]]))
        if common["comment"]:
            put(COMM(encoding=1, lang="rus", desc="", text=[common["comment"]]))
        if common["lyrics"]:
            put(USLT(encoding=1, lang="und", desc="", text=common["lyrics"]))
        tags.update_to_v23()   # Проводник Windows надёжно читает именно ID3v2.3
        audio.save(v2_version=3, v23_sep=None)
    elif ext == ".m4a":
        from mutagen.mp4 import MP4FreeForm

        tags[_MP4_KEY] = [MP4FreeForm(raw.encode("utf-8"))]
        tags["\xa9nam"] = [title]
        for key, atom in (("genre", "\xa9gen"), ("date", "\xa9day"), ("model", "\xa9too"), ("comment", "\xa9cmt"),
                          ("lyrics", "\xa9lyr")):
            if common[key]:
                tags[atom] = [common[key]]
        audio.save()
    else:
        tags[FIELD], tags["TITLE"] = [raw], [title]
        for key, name in (("genre", "GENRE"), ("bpm", "BPM"), ("key", "INITIALKEY"), ("date", "DATE"),
                          ("model", "ENCODER"), ("comment", "COMMENT"), ("lyrics", "LYRICS")):
            if common[key]:
                tags[name] = [common[key]]
        audio.save()


def _common(record: dict[str, Any]) -> dict[str, str]:
    """Обычные теги для Проводника и плееров; пустые не пишутся, чтобы не затереть чужие."""
    seed, model = record.get("seed"), record.get("model")
    parts = [f"модель {model}" if model else "", f"seed {seed}" if seed is not None else "", record.get("summary") or ""]
    comment = " · ".join(p for p in parts if p)
    created = record.get("created_at")
    lyrics = (record.get("lyrics") or "").strip()
    return {
        "genre": ", ".join(record.get("genres") or []),
        "bpm": str(record["bpm"]) if record.get("bpm") else "",
        "key": _initial_key(record.get("keyscale")),
        "date": time.strftime("%Y-%m-%d", time.localtime(created)) if created else "",
        "model": f"MySuno / {model}" if model else "",
        "comment": f"MySuno · {comment}" if comment else "",
        "lyrics": "" if lyrics.startswith("[Instrumental]") else lyrics,
    }


def _initial_key(keyscale: str | None) -> str:
    """«C# minor» → «C#m»: ID3 допускает в TKEY не больше трёх символов."""
    parts = (keyscale or "").split()
    if not parts or parts[0][:1].upper() not in "ABCDEFG" or len(parts[0]) > 2:
        return ""
    return parts[0] + ("m" if len(parts) > 1 and parts[1].lower().startswith("min") else "")


# ------------------------------------------------------------------ звук без тегов
@dataclass
class Layout:
    """Где в файле лежит звук. head — заголовок, который надо отдать перед ним; exact=False — разобрать не удалось."""
    size: int
    offset: int = 0
    length: int = 0
    head: bytes = b""
    exact: bool = False

    @property
    def total(self) -> int:
        return len(self.head) + self.length


def layout(path: Path) -> Layout:
    """Разметка файла для FLAC, MP3 и WAV: звук без метаданных. Для остальных форматов — файл целиком."""
    ext = path.suffix.lower()
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        whole = Layout(size=size, length=size)
        parser = {".flac": _flac, ".mp3": _mp3, ".wav": _wav}.get(ext)
        try:
            return (parser(f, size) if parser else None) or whole
        except (struct.error, IndexError):
            return whole


def _id3_size(f, offset: int) -> int:
    f.seek(offset)
    h = f.read(10)
    if len(h) < 10 or h[:3] != b"ID3":
        return 0
    n = (h[6] & 127) << 21 | (h[7] & 127) << 14 | (h[8] & 127) << 7 | (h[9] & 127)
    return n + 10 + (10 if h[5] & 0x10 else 0)


def _mp3(f, size: int) -> Layout | None:
    start = _id3_size(f, 0)
    end = size
    if size - start >= 128:
        f.seek(size - 128)
        if f.read(3) == b"TAG":
            end -= 128
    return Layout(size, start, end - start, exact=True) if end > start else None


def _flac(f, size: int) -> Layout | None:
    pos = _id3_size(f, 0)
    f.seek(pos)
    if f.read(4) != b"fLaC":
        return None
    pos += 4
    blocks: list[bytes] = []
    last = False
    while not last:
        f.seek(pos)
        h = f.read(4)
        last, kind, n = bool(h[0] & 128), h[0] & 127, int.from_bytes(h[1:4], "big")
        if kind in (0, 3):   # STREAMINFO и SEEKTABLE нужны для декодирования и перемотки
            blocks.append(bytes([kind]) + h[1:4] + f.read(n))
        pos += 4 + n
    if not blocks or pos >= size:
        return None
    blocks[-1] = bytes([blocks[-1][0] | 128]) + blocks[-1][1:]
    return Layout(size, pos, size - pos, head=b"fLaC" + b"".join(blocks), exact=True)


def _wav(f, size: int) -> Layout | None:
    f.seek(0)
    h = f.read(12)
    if h[:4] != b"RIFF" or h[8:12] != b"WAVE":
        return None
    pos, head = 12, b""
    while pos + 8 <= size:
        f.seek(pos)
        name, n = struct.unpack("<4sI", f.read(8))
        if name == b"data":
            n = min(n, size - pos - 8)
            body = b"WAVE" + head + struct.pack("<4sI", b"data", n)
            return Layout(size, pos + 8, n, head=struct.pack("<4sI", b"RIFF", len(body) + n) + body, exact=True)
        if name in (b"fmt ", b"fact"):
            head += struct.pack("<4sI", name, n) + f.read(n) + (b"\0" if n % 2 else b"")
        pos += 8 + n + n % 2
    return None


def read_audio(path: Path, lay: Layout, start: int, end: int) -> bytes:
    """Байты [start, end) потока «заголовок + звук»."""
    out = lay.head[start:end]
    a, b = max(0, start - len(lay.head)), end - len(lay.head)
    if b > a:
        with open(path, "rb") as f:
            f.seek(lay.offset + a)
            out += f.read(b - a)
    return out


_SAMPLE = 64 * 1024


def audio_key(path: Path) -> str | None:
    """Отпечаток звука, не зависящий от тегов и имени файла (None — для форматов, где звук не отделить)."""
    lay = layout(path)
    if not lay.exact:
        return None
    digest = hashlib.sha1(lay.head)
    with open(path, "rb") as f:
        for pos in sorted({0, max(0, lay.length // 2 - _SAMPLE // 2), max(0, lay.length - _SAMPLE)}):
            f.seek(lay.offset + pos)
            digest.update(f.read(min(_SAMPLE, lay.length - pos)))
    return f"{path.suffix.lower()[1:]}-{lay.length}-{digest.hexdigest()[:24]}"
