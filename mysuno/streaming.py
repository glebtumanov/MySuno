"""Отдача аудио браузеру.

Плееру уходит только звук, без тегов: оценка или переименование меняют файл, но не то, что уже играет, — перемотка
не сбивается. Файл открывается лишь на время чтения куска, поэтому во время воспроизведения его можно
переименовать, перенести или удалить (Windows не даёт этого делать с открытыми файлами).
"""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import Response

from . import tags

mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/ogg", ".opus")
mimetypes.add_type("audio/ogg", ".oga")
CHUNK = 4 * 2**20   # больше за один ответ на Range не отдаём — браузер запросит продолжение


def media_type(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def audio_response(path: Path, request: Request) -> Response:
    try:
        lay = tags.layout(path)
        total = lay.total
        etag = f'"{tags.audio_key(path) or f"{lay.size:x}-{path.stat().st_mtime_ns:x}"}"'
        headers = {"Accept-Ranges": "bytes", "ETag": etag, "Cache-Control": "no-cache"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        spec = request.headers.get("range")
        if spec and request.headers.get("if-range") in (None, etag):
            bounds = _parse_range(spec, total)
            if bounds is None:
                return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{total}"})
            start, end = bounds[0], min(bounds[1], bounds[0] + CHUNK)
            body = tags.read_audio(path, lay, start, end)
            headers["Content-Range"] = f"bytes {start}-{start + len(body) - 1}/{total}"
            return Response(body, status_code=206, headers=headers, media_type=media_type(path))
        return Response(tags.read_audio(path, lay, 0, total), headers=headers, media_type=media_type(path))
    except FileNotFoundError as exc:
        raise HTTPException(404, "Файл удалён с диска") from exc
    except OSError as exc:
        raise HTTPException(423, "Файл занят другой программой") from exc


def _parse_range(spec: str, total: int) -> tuple[int, int] | None:
    """«bytes=a-b» → [a, b+1); None — диапазон вне файла."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", spec.split(",")[0].strip())
    if not m or not (m[1] or m[2]):
        return None
    if not m[1]:
        start, end = max(0, total - int(m[2])), total
    else:
        start, end = int(m[1]), min(int(m[2]) + 1, total) if m[2] else total
    return (start, end) if start < end else None
