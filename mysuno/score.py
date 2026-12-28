"""Ноты в формате ABC, по которым играет модель: проверка, главное о них, переделка для музыки без слов.

Модель училась на записи SheetSage2: партии «V: Vocal» и «V: Ins» группами по 1–4 такта, аккорды в кавычках внутри партии
голоса, перед группой — комментарий с названием раздела («% verse»). Ноты из других программ она тоже принимает.
"""
from __future__ import annotations

import re
from typing import Any

MAX_CHARS = 16_000                   # ≈ 12 600 токенов: в контекст модели (24 576) ещё должны поместиться текст и музыка
DEFAULT_BPM = 120                    # в нотах может не быть темпа

_NOTE = re.compile(r"[_=^]*([A-Ga-gz])[,']*(\d*)(?:/(\d*))?(-?)")
_ASIDE = re.compile(r'("[^"]*"|\[[A-Za-z]:[^\]]*\])')     # аккорды и вставки вроде [K:Am]: буквы в них — не ноты
_FIELD = re.compile(r"^([A-Za-z]):(.*)$")
_PAIR = re.compile(r"^(V: *Vocal *\n(?:[MK]:.*\n)*)(.*)(\nV: *Ins *\n(?:[MK]:.*\n)*)(.*)$", re.M)


def clean(text: str) -> str:
    """Ноты с едиными переносами строк, только первая пьеса; ValueError — это не ABC."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\ufeff \n\t")
    pieces = [m.start() for m in re.finditer(r"^X:", text, re.M)]
    if len(pieces) > 1:
        text = text[:pieces[1]].rstrip()
    if len(text) > MAX_CHARS:
        raise ValueError(f"Ноты длиннее {MAX_CHARS} символов: модель столько не прочитает")
    if not re.search(r"^K:", text, re.M):
        raise ValueError("Это не ноты в формате ABC: нет строки с тональностью (K:)")
    if not any(bars for bars, _ in _voices(text).values()):
        raise ValueError("В нотах нет ни одного такта")
    return text


def describe(abc: str) -> dict[str, Any]:
    """Главное о нотах: длина в секундах, темп, тональность, размер и число нот в партии голоса."""
    head = _header(abc)
    beats = max((beats for _, beats in _voices(abc).values()), default=0)
    return {"seconds": round(beats * 60 / _bpm(head.get("Q", "")), 1), "bpm": round(_bpm(head.get("Q", ""))),
            "keyscale": _key(head.get("K", "")), "metre": head.get("M", "4/4"), "vocal_notes": _vocal_notes(abc)}


def instrumental(abc: str) -> str:
    """Мелодия голоса переходит к инструментам: без этого модель в музыке без слов её пропускает.

    В каждом такте инструментам достаётся мелодия голоса, если он в нём поёт, иначе остаётся их собственная.
    """
    def move(m: re.Match) -> str:
        vocal, ins = _bars(m[2]), _bars(m[4])
        if len(vocal) != len(ins):
            return m[0]
        lead = [re.sub('"[^"]*"', "", v) if _sings(v, i) else i for v, i in zip(vocal, ins)]
        return m[1] + "|".join(map(_rests, vocal)) + "|" + m[3] + "|".join(lead) + "|"

    return _PAIR.sub(move, abc)


# ------------------------------------------------------------------ разбор
def _header(abc: str) -> dict[str, str]:
    """Поля до первой строки K: включительно."""
    head: dict[str, str] = {}
    for line in abc.split("\n"):
        if field := _FIELD.match(line):
            head.setdefault(field[1], field[2].partition("%")[0].strip())
            if field[1] == "K":
                break
    return head


def _voices(abc: str) -> dict[str, tuple[int, float]]:
    """Партия → (тактов, длина в четвертях). Повторы (|: :|) не разворачиваются: модель играет ноты как записано."""
    out: dict[str, tuple[int, float]] = {}
    metre = {"": _metre(_header(abc).get("M", ""))}
    voice, started = "", False
    for line in abc.split("\n"):
        field = _FIELD.match(line)
        if field:
            name, value = field[1], field[2].strip()
            started = started or name == "K"
            if name == "V" and started:
                voice = value.split()[0] if value else ""
            elif name == "M" and started:
                metre[voice] = _metre(value)
            continue
        if not started:
            continue
        if inline := re.match(r"\s*\[V:\s*([^\]\s]+)", line):
            voice = inline[1]
        bars = len(_bars(line))
        count, beats = out.get(voice, (0, 0.0))
        out[voice] = count + bars, beats + bars * metre.get(voice, metre[""])
    return out


def _bars(line: str) -> list[str]:
    """Такты строки; «Z4» — четыре такта паузы."""
    out: list[str] = []
    for bar in re.split(r":*\|+[\]:]*", line.partition("%")[0]):
        bar = bar.strip()
        if rest := re.fullmatch(r"Z(\d*)", bar):
            out += ["Z"] * int(rest[1] or 1)
        elif re.search(r"[A-Ga-gzxZ]", _ASIDE.sub("", bar)):
            out.append(bar)
    return out


def _load(bar: str) -> tuple[float, float]:
    """(сколько в такте звучит нот, сколько длится такт) — в единицах L:."""
    notes = total = 0.0
    for letter, number, divisor, _ in _NOTE.findall(_ASIDE.sub("", bar)):
        length = int(number or 1) / int(divisor or 1)
        total += length
        notes += length if letter != "z" else 0
    return notes, total


def _sings(vocal: str, ins: str) -> bool:
    notes, total = _load(vocal)
    return notes > 0 and (notes >= total / 4 or notes >= _load(ins)[0])


def _rests(bar: str) -> str:
    """Такт, где вместо нот паузы, а аккорды остались."""
    return "".join(part if _ASIDE.fullmatch(part) else re.sub(r"[_=^]*[A-Ga-g][,']*", "z", part).replace("-", "")
                   for part in _ASIDE.split(bar))


def _vocal_notes(abc: str) -> int:
    """Ноты партии голоса; залигованные считаются одной. Партий «Vocal» и «Ins» нет — голосу достаётся первая."""
    voice, first, started, counts = "", None, False, {}
    for line in abc.split("\n"):
        if field := _FIELD.match(line):
            started = started or field[1] == "K"
            if field[1] == "V":
                voice = (field[2].split() or [""])[0]
                first = first or voice
            continue
        if started:
            notes = _NOTE.findall(_ASIDE.sub("", line.partition("%")[0]))
            counts[voice] = counts.get(voice, 0) + sum(n[0] != "z" and not n[3] for n in notes)
    return counts.get("Vocal", 0) if "Ins" in counts else counts.get(first or "", 0)


def _metre(text: str) -> float:
    """Длина такта в четвертях."""
    m = re.match(r"(\d+)/(\d+)", text)
    return 4 * int(m[1]) / int(m[2]) if m and int(m[1]) and int(m[2]) else 4.0


def _bpm(text: str) -> float:
    """Темп в четвертях: «1/4=118», «3/8=60», «120»."""
    m = re.search(r"(?:(\d+)/(\d+)\s*=\s*)?(\d+(?:\.\d+)?)\s*$", re.sub('"[^"]*"', "", text))
    if not m or not float(m[3]):
        return DEFAULT_BPM
    return float(m[3]) * (4 * int(m[1]) / int(m[2]) if m[1] and int(m[1]) and int(m[2] or 0) else 1)


def _key(text: str) -> str:
    m = re.match(r"([A-G][#b]?)\s*(m|min|minor|maj|major)?\s*$", text)
    return f"{m[1]} {'minor' if m[2] in ('m', 'min', 'minor') else 'major'}" if m else ""
