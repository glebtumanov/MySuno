"""Параметры песни из JSON-файла → форма «Создать».

Файл обычно пишет другая языковая модель по docs/song-json.md, поэтому разбор терпимый: текст вокруг JSON отбрасывается, а
негодный параметр не мешает загрузить остальные. Обо всём, что пришлось исправить или отбросить, говорят замечания.
Имена параметров — те же, что в запросе /api/generate; обратно, из формы в файл, их пишет кнопка «Выгрузить JSON» (web/app.js).
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Iterable

from . import files, flash, lyrics, presets, score

MAX_CHARS = 100_000
TEXTS = {"title": 120, "prompt": 2000, "lyrics": 4096, "folder": 400,      # символов
         "score": score.MAX_CHARS, "score_source": 255}
# Ползунки формы: (от, до, шаг). Промежуточных значений у них нет
NUMBERS: dict[str, tuple[float, float, float]] = {
    "duration": (10, flash.MAX_SECONDS, 5), "bpm": (30, 300, 1), "steps": (1, flash.MAX_STEPS, 1),
    "seed": (0, 2**32 - 1, 1), "count": (1, 10, 1),
    "flash_penalty": (1, 2, 0.05), "flash_window": (0, 100, 5), "flash_temperature": (0.05, 2, 0.05),
    "flash_top_p": (0.05, 1, 0.01), "flash_top_k": (1, 500, 1),
}
FLAGS = ("fade_end", "flash_score")
COUNTS = (1, 2, 3, 4, 5, 6, 8, 10)       # «Композиций» — список, а не ползунок
_NOTES = ("C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B")
KEYS = [f"{note} {mode}" for mode in ("major", "minor") for note in _NOTES]
_SAME_NOTE = {"Db": "C#", "D#": "Eb", "Gb": "F#", "G#": "Ab", "A#": "Bb", "Cb": "B", "B#": "C", "E#": "F", "Fb": "E"}
LANGUAGES = ("ru", "uk", "en", "de", "fr", "es", "it", "pt", "pl", "ja", "ko", "zh")
# Параметр → {как может быть записано значение: значение формы}
CHOICES: dict[str, dict[str, str]] = {
    "vocal": {name: i for i, label, _, _ in presets.VOCALS for name in (i, label.lower())},
    "duration_mode": {"about": "about", "auto": "auto", "exact": "exact"},
    "timesignature": {name: beats for beats, unit in (("2", 4), ("3", 4), ("4", 4), ("6", 8)) for name in (beats, f"{beats}/{unit}")},
    "flash_language": {code: code for code in LANGUAGES},
    "format": {"flac": "flac", "mp3": "mp3", "wav": "wav"},
}
_VOICE_ITEMS = [(group, many, *item) for group, _, many, items in presets.VOICES for item in items]
LISTS: dict[str, dict[str, str]] = {
    "genres": {name: i for i, label, _ in presets.GENRES for name in (i, label.lower())},
    "moods": {name: i for i, label, _ in presets.MOODS for name in (i, label.lower())},
    "voice": {name: i for _, _, i, label, _, _ in _VOICE_ITEMS for name in (i, label.lower())},
}
KNOWN = (*TEXTS, *NUMBERS, *FLAGS, *CHOICES, *LISTS, "keyscale")


def read(text: str, max_duration: float, folders: Iterable[str] = ()) -> tuple[dict[str, Any], list[str]]:
    """(параметры для формы, замечания). Параметров, которых в файле нет или которые равны null, нет и в ответе.

    ValueError — файл не читается целиком: это не JSON, песен несколько или нет ни одного знакомого параметра.
    """
    if len(text) > MAX_CHARS:
        raise ValueError("Слишком большой файл: это не параметры песни")
    if "\ufffd" in text:                    # так браузер читает буквы не в UTF-8
        raise ValueError("Файл не в кодировке UTF-8: пересохраните его или вставьте текст")
    notes: list[str] = []
    data = _parse(text, notes)
    if not any(key in KNOWN for key in data):
        raise ValueError("В файле нет параметров песни. Нужен объект вида {\"title\": \"…\", \"genres\": [\"rock\"], \"lyrics\": \"…\"}")
    form: dict[str, Any] = {}
    for key, value in data.items():
        if key not in KNOWN:
            notes.append(f"{_show(key)}: такого параметра нет, пропущен")
        elif value is None:
            if key == "format":
                form[key] = None         # «По умолчанию» — тоже выбор, его пишет выгрузка
        else:
            try:
                form[key] = _value(key, value, max_duration, notes)
            except ValueError as exc:
                notes.append(f"{key}: {exc} — параметр пропущен")
    if form.get("score"):
        try:
            form["score"] = score.clean(form["score"])
        except ValueError as exc:
            notes.append(f"score: {exc} — параметр пропущен")
            del form["score"]
    if not form.get("score"):
        form.pop("score_source", None)
    _check_together(form, set(folders), notes)
    return form, notes


def save(text: str, directory: Path) -> Path:
    """Сохраняет JSON из текста под названием песни, без пояснений вокруг него. Занятое имя получает номер, а точная копия не нужна."""
    data = _parse(text, [])
    content = _whole(json.dumps(data, ensure_ascii=False, indent=2)) + "\n"
    try:
        name = files.clean_name(_text("title", data.get("title"), []))
    except ValueError:                       # названия нет или в нём одни запрещённые знаки
        name = "Без названия"
    directory.mkdir(parents=True, exist_ok=True)
    path, number = directory / f"{name}.json", 0
    while path.exists():
        if path.is_file() and path.read_bytes().replace(b"\r\n", b"\n") == content.encode("utf-8"):
            return path
        number += 1
        path = directory / f"{name} {number}.json"
    files.write_text(path, content)
    return path


# ------------------------------------------------------------------ разбор текста
def _parse(text: str, notes: list[str]) -> dict[str, Any]:
    first = re.search(r'\{\s*["}]', text)      # фигурная скобка может быть и в пояснениях до JSON
    start = first.start() if first else text.find("{")
    if start < 0:
        raise ValueError("Это не JSON: в тексте нет фигурной скобки {")
    try:
        data, end = _decode(text, start, notes)
    except json.JSONDecodeError:
        # лишняя запятая перед закрывающей скобкой; строки регулярное выражение проходит целиком и не меняет
        fixed = text[:start] + re.sub(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])', lambda m: m[1] or "", text[start:])
        try:
            data, end = _decode(fixed, start, notes)
        except json.JSONDecodeError as exc:
            near = fixed[max(0, exc.pos - 25):exc.pos + 15].replace("\n", " ").strip()
            raise ValueError(f"Ошибка в JSON, строка {exc.lineno}, рядом с «{near}». Частые причины: кавычка \" внутри текста "
                             "(нужны «ёлочки»), пропущенная запятая, комментарий, обрезанный конец") from exc
        text = fixed
    except (ValueError, RecursionError) as exc:              # слишком длинное число, слишком глубокая вложенность
        raise ValueError("Не удалось разобрать JSON") from exc
    rest = text[end:].lstrip()
    if re.search(r'\{\s*"', rest):
        raise ValueError("В файле несколько песен. Загружайте по одной: один файл — один объект {…}")
    if re.search(r'"\w+"\s*:', rest):
        raise ValueError("JSON закрыт раньше времени: после } идут ещё параметры")
    return data


def _decode(text: str, start: int, notes: list[str]) -> tuple[dict[str, Any], int]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        names = [key for key, _ in pairs]
        notes.extend(f"{_show(key)}: записано несколько раз, взято последнее" for key in dict.fromkeys(names) if names.count(key) > 1)
        return dict(pairs)

    # strict=False: языковые модели оставляют в тексте песни настоящие переносы строк вместо \n
    return json.JSONDecoder(strict=False, object_pairs_hook=unique).raw_decode(text, start)


# ------------------------------------------------------------------ значения
def _show(value: Any) -> str:
    text = _whole(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    return f"«{text[:40]}…»" if len(text) > 40 else f"«{text}»"


def _whole(text: str) -> str:
    """Без половинок эмодзи («\\ud83d»): в UTF-8 их не записать."""
    return re.sub("[\ud800-\udfff]", "", text)


def _value(key: str, value: Any, max_duration: float, notes: list[str]) -> Any:
    if key in TEXTS:
        return _text(key, value, notes)
    if key in NUMBERS:
        return _number(key, value, max_duration, notes)
    if key in FLAGS:
        flag = value if isinstance(value, bool) else {"true": True, "false": False}.get(str(value).strip().lower())
        if flag is None:
            raise ValueError(f"нужно true или false, а не {_show(value)}")
        return flag
    if key in LISTS:
        return _list(key, value, notes)
    if isinstance(value, (dict, list, bool)):
        raise ValueError(f"не подходит значение {_show(value)}")
    name = str(value).strip()
    if not name:
        return ""
    if key == "keyscale":
        return _keyscale(name)
    choice = CHOICES[key].get(name.lower())
    if choice is None:
        raise ValueError(f"нет варианта {_show(name)}, есть {', '.join(dict.fromkeys(CHOICES[key].values()))}")
    return choice


def _text(key: str, value: Any, notes: list[str]) -> str:
    if isinstance(value, list) and all(isinstance(line, str) for line in value):
        value = "\n".join(value)                             # текст песни построчно
    if not isinstance(value, str):
        raise ValueError(f"нужна строка, а не {_show(value)}")
    value = _whole(value).replace("\r\n", "\n").strip()
    if key == "title":
        value = " ".join(value.split())
    elif "\n" not in value:
        value = value.replace("\\n", "\n")                  # перенос строки, экранированный дважды
    limit = TEXTS[key]
    if len(value) > limit:
        if key == "title":
            value = value[:limit].rstrip()
            notes.append(f"title: длиннее {limit} символов, обрезано")
        else:                                                # что выбросить из текста, решает человек
            notes.append(f"{key}: {len(value)} символов при пределе {limit} — сократите, иначе генерация не запустится")
    return value


def _number(key: str, value: Any, max_duration: float, notes: list[str]) -> float | int:
    low, high, step = NUMBERS[key]
    if key == "duration":
        high = min(high, max_duration)
    if isinstance(value, str):
        try:
            value = float(value.strip().replace(",", "."))
        except ValueError:
            pass
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:      # value != value — NaN
        raise ValueError(f"нужно число, а не {_show(value)}")
    number = low + math.floor((min(max(value, low), high) - low) / step + 0.5) * step      # ближайшее деление ползунка
    if number > high:
        number -= step
    number = round(number, 2)
    if key == "count":
        number = max(c for c in COUNTS if c <= number)
    if number != value:
        notes.append(f"{key}: {_show(value)} — " + ("" if low <= value <= high else f"вне пределов {low}–{high}, ") + f"взято {number}")
    return number


def _list(key: str, value: Any, notes: list[str]) -> list[str]:
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list):
        raise ValueError(f"нужен список, а не {_show(value)}")
    out: list[str] = []
    for item in items:
        name = item.strip().lstrip("+") if isinstance(item, str) else ""
        found = LISTS[key].get(name.lower())
        if found is None:
            if item != "":
                notes.append(f"{key}: в списке MySuno нет {_show(item)}, пропущено")
        elif found not in out:
            out.append(found)
    return out


def _keyscale(name: str) -> str:
    m = re.fullmatch(r"([A-Ga-g])\s*([#♯b♭]?)\s*(major|minor|maj|min|m)?", name.strip(), re.IGNORECASE)
    if m:
        note = m[1].upper() + m[2].replace("♯", "#").replace("♭", "b").lower()
        minor = m[3] and (m[3].lower().startswith("min") or m[3] == "m")
        key = f"{_SAME_NOTE.get(note, note)} {'minor' if minor else 'major'}"
        if m[3] and key in KEYS:
            return key
    raise ValueError(f"нет тональности {_show(name)}, пишите как «A minor» или «Eb major»")


# ------------------------------------------------------------------ сочетания
def _check_together(form: dict[str, Any], folders: set[str], notes: list[str]) -> None:
    """Поправки, которые форма сделала бы молча, и замечания к тексту песни."""
    if form.get("vocal") == "none":
        notes += [f"{key}: вокал выключен (vocal: none), не используется" for key in ("lyrics", "voice") if form.get(key)]
    elif form.get("voice"):
        form["voice"] = _fitting_voice(form.get("vocal", "auto"), form["voice"], notes)
    folder = form.get("folder")
    if folder and folder not in folders:
        del form["folder"]
        notes.append(f"folder: папки {_show(folder)} нет, создайте её на вкладке «Треки»")
    words = form.get("lyrics", "")
    if words and form.get("vocal") != "none":
        notes += lyrics.normalize(words, auto_structure=False)[1]


def _fitting_voice(vocal: str, voice: list[str], notes: list[str]) -> list[str]:
    sex, taken, out = presets.VOICE_SEX.get(vocal), set(), []
    for group, many, i, _, _, only in _VOICE_ITEMS:
        if i not in voice:
            continue
        if sex and only and only != sex:
            notes.append(f"voice: «{i}» не подходит к vocal «{vocal}», пропущено")
        elif not many and group in taken:
            notes.append(f"voice: «{i}» лишнее, в группе {group} выбирается одно")
        else:
            taken.add(group)
            out.append(i)
    return out
