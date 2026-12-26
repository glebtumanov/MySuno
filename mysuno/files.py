"""Работа с файлами архива: имена, безопасная замена, корзина, показ в Проводнике.

Подпись трека в интерфейсе — это имя файла без расширения, поэтому любое название сначала проходит через
clean_name: недопустимые в Windows символы заменяются на близкие по виду допустимые.
"""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import sys
import time
import unicodedata
import uuid
from pathlib import Path

NAME_LIMIT = 120                    # символов в имени файла или папки
PATH_LIMIT = 259                    # MAX_PATH без завершающего нуля
TMP_PREFIX = ".mysuno-tmp-"
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class FileBusy(OSError):
    """Файл или папку держит другая программа."""


def clean_name(name: str, what: str = "Имя папки") -> str:
    """Имя, которое можно дать файлу или папке в Windows; ValueError — если от него ничего не осталось."""
    name = unicodedata.normalize("NFC", name or "")
    name = re.sub(r"\s+", " ", name)
    name = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf", "Cs"))
    name = re.sub(r"\s*:\s+", " – ", name)              # «Кавер: Рок» → «Кавер – Рок»
    name = re.sub(r'"([^"]*)"', r"«\1»", name)
    name = name.replace('"', "").replace(":", "-").replace("?", "").replace("*", "·")
    name = name.replace("<", "‹").replace(">", "›")
    name = re.sub(r"[/\\|]", "-", name)
    name = name.strip()[:NAME_LIMIT].strip().rstrip(". ").lstrip(".").strip()   # точка в начале — скрытые файлы
    if not name:
        raise ValueError(f"{what} не может быть пустым")
    if name.split(".")[0].strip().lower() in _RESERVED:
        name = f"_{name}"
    return name


def temp_beside(path: Path) -> Path:
    """Временный файл в той же папке (замена через rename атомарна только в пределах тома) с тем же расширением."""
    return path.with_name(f"{TMP_PREFIX}{uuid.uuid4().hex[:8]}{path.suffix}")


def _retry(action, what: Path, attempts: int = 6):
    """Повторяет операцию, если файл на мгновение занят (антивирус, индексатор, чтение плеером)."""
    for i in range(attempts):
        try:
            return action()
        except FileNotFoundError:
            raise
        except PermissionError as exc:
            if i == attempts - 1:
                raise FileBusy(f"«{what.name}» занят другой программой или защищён от записи") from exc
            time.sleep(0.05 * (i + 1))


def replace(src: Path, dst: Path) -> None:
    """Атомарно ставит src на место dst (dst заменяется)."""
    _retry(lambda: os.replace(src, dst), dst)


def move(src: Path, dst: Path) -> None:
    """Переименование без перезаписи: существующий dst — ошибка (в Windows os.rename сам не перезаписывает)."""
    if dst.exists() and not (src.exists() and os.path.samefile(src, dst)):   # samefile: смена регистра имени
        raise FileExistsError(f"«{dst.name}» уже существует")
    _retry(lambda: os.rename(src, dst), src)


def install(src: Path, dst: Path) -> None:
    """Переносит файл на место dst (возможно, на другой том), заменяя прежний; dst всегда цел."""
    if src.drive.lower() == dst.drive.lower():
        replace(src, dst)
        return
    tmp = temp_beside(dst)
    try:
        shutil.copyfile(src, tmp)
        flush(tmp)
        replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    src.unlink(missing_ok=True)


def flush(path: Path) -> None:
    """Сбрасывает содержимое на диск, чтобы замена не оставила пустой файл при отключении питания."""
    with open(path, "rb+") as f:
        os.fsync(f.fileno())


def write_text(path: Path, text: str) -> None:
    """Пишет файл целиком или не меняет его вовсе: обрыв посреди записи не портит прежнее содержимое."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    flush(tmp)
    replace(tmp, path)


def read_text(path: Path) -> str:
    return _retry(lambda: path.read_text(encoding="utf-8"), path)


# ------------------------------------------------------------------ корзина и Проводник
def trash(path: Path) -> None:
    """Отправляет файл или папку в корзину Windows (на других системах — удаляет)."""
    if not path.exists():
        return
    if sys.platform != "win32":
        shutil.rmtree(path) if path.is_dir() else path.unlink()
        return
    from ctypes import wintypes as w

    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", w.HWND), ("wFunc", w.UINT), ("pFrom", w.LPCWSTR), ("pTo", w.LPCWSTR),
                    ("fFlags", w.WORD), ("aborted", w.BOOL), ("mappings", w.LPVOID), ("title", w.LPCWSTR)]

    FO_DELETE = 3
    FLAGS = 0x0040 | 0x0010 | 0x0004 | 0x0400   # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI

    def run() -> None:
        op = Operation(None, FO_DELETE, str(path.resolve()) + "\0", None, FLAGS, False, None, None)
        code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if code or op.aborted or path.exists():
            raise PermissionError(code, "SHFileOperation")

    _retry(run, path)


def reveal(path: Path) -> None:
    """Открывает Проводник: файл — выделенным в своей папке, папку — саму."""
    if sys.platform != "win32":
        raise OSError("Показ в проводнике доступен только в Windows")
    if path.is_dir():
        os.startfile(path)  # noqa: S606 — путь проверен вызывающим
    else:
        _select_in_explorer(path)


def _select_in_explorer(path: Path) -> None:
    """Через оболочку, а не `explorer /select`: тот не всегда выделяет файл в уже открытой или большой папке."""
    shell, ole = ctypes.windll.shell32, ctypes.windll.ole32
    shell.ILCreateFromPathW.restype = ctypes.c_void_p
    shell.ILCreateFromPathW.argtypes = [ctypes.c_wchar_p]
    shell.ILFree.argtypes = [ctypes.c_void_p]
    shell.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong]
    initialized = ole.CoInitializeEx(None, 0x2) >= 0   # COM нужен каждому потоку сервера
    try:
        item = shell.ILCreateFromPathW(str(path))
        if not item:
            raise FileNotFoundError(path)
        try:
            shell.SHOpenFolderAndSelectItems(item, 0, None, 0)
        finally:
            shell.ILFree(item)
    finally:
        if initialized:
            ole.CoUninitialize()
