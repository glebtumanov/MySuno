"""Что из текста песни прозвучало и когда: сравнение текста с расшифровкой вокала (quality.heard).

Длину песни модель задаёт себе сама и ошибается в обе стороны: то не допевает последний припев, то, допев, идёт по
второму кругу и обрывается посреди куплета. Здесь по расшифровке определяется, какой из этих случаев перед нами.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from functools import lru_cache

Heard = list[tuple[str, float]]   # слово и секунда, на которой оно спето

LINE_SHARE = 0.5     # строка прозвучала, если распознана такая доля её слов
SPARE_WORDS = 4      # столько последних слов распознавание могло просто не расслышать
SPARE_SHARE = 0.04   # …или такую долю текста
TRUST = 0.5          # распознано меньше слов — расшифровке верить нельзя (хор, гроул, неизвестный язык)
MIN_OUTRO = 5.0      # с между концом текста и вторым кругом: если меньше, концовкой это не сделать
MIN_TAIL = 4.0       # с после последнего слова: если меньше, музыка обрывается вместе с голосом
OUTRO, OUTRO_SHARE = 12.0, 0.08   # с и доля песни, которые нужны на концовку после текста
LONGEST = 1.4        # во столько раз, не больше, удлиняется песня, в которую не поместился текст
REPEAT_WORDS = 3     # с такого числа слов подряд из начала песни считаем, что пошёл второй круг
REFRAIN_LINES = 4    # повтор последних строк — обычная концовка, а не второй круг


@dataclass(frozen=True)
class Sung:
    complete: bool           # текст допет до конца
    share: float             # какая доля текста позади к последней спетой строке (0…1)
    end: float               # с: когда спета последняя строка
    repeat: float | None     # с: где после этого начался второй круг


def words(text: str) -> list[str]:
    return re.findall(r"[a-zа-я]+", text.lower().replace("ё", "е"))


def lines(lyrics: str) -> list[list[str]]:
    """Строки текста без тегов и бэк-вокала в скобках: его распознавание слышит через раз."""
    clean = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", lyrics)
    return [w for w in map(words, clean.splitlines()) if w]


@lru_cache(maxsize=65536)
def _same(a: str, b: str) -> float:
    """Вес совпадения слов: короткие «не», «я» весят меньше; в пении слова искажаются на букву-две."""
    if a != b and (min(len(a), len(b)) < 4 or difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() < 0.75):
        return 0.0
    return min(len(a), 5) / 5


def _align(text: list[str], heard: list[str]) -> dict[int, int]:
    """Самое полное сопоставление по порядку: слово текста → спетое слово, из равных — самое раннее."""
    n, m = len(text), len(heard)
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        row, above, a = best[i], best[i - 1], text[i - 1]
        for j in range(1, m + 1):
            w = _same(a, heard[j - 1])
            row[j] = max(above[j], row[j - 1], above[j - 1] + w if w else 0.0)
    pairs, i, j = {}, n, m
    while i and j:
        if best[i][j] == best[i][j - 1]:
            j -= 1
        elif best[i][j] == best[i - 1][j]:
            i -= 1
        else:
            pairs[i - 1] = j - 1
            i, j = i - 1, j - 1
    return pairs


def follow(lyrics: str, heard: Heard) -> Sung | None:
    """None — сравнить не с чем: нет текста или вокал не распознан."""
    text = lines(lyrics)
    flat = [w for line in text for w in line]
    if not flat or len(heard) < 3:
        return None
    pairs = _align(flat, [w for w, _ in heard])
    last, start = None, 0
    for index, line in enumerate(text):
        hits = [pairs[k] for k in range(start, start + len(line)) if k in pairs]
        start += len(line)
        if len(hits) >= max(1, LINE_SHARE * len(line)):
            last = (index, start, max(hits))
    if last is None:
        return None
    _, passed, at = last
    if sum(k < passed for k in pairs) < TRUST * passed:
        return None
    left = len(flat) - passed
    complete = left <= max(SPARE_WORDS, SPARE_SHARE * len(flat))
    repeat = _repeat(text, heard[at + 1:]) if complete else None
    return Sung(complete, round(passed / len(flat), 3), heard[at][1], repeat)


def longer(length: float, share: float) -> float:
    """Какой длины сделать песню, если за length секунд прозвучала доля текста share: с запасом на концовку."""
    return round(min(length * LONGEST, length / max(share, 0.1) + max(12.0, 0.05 * length)))


def better_length(sung: Sung, length: float) -> float | None:
    """Какой длины пересчитать оборвавшуюся песню, чтобы она закончилась сама. None — дело не в длине.

    На слух пересчёт лучше любой обрезки: модель сама сочиняет концовку под новую длину.
    """
    if not sung.complete:
        return longer(length, sung.share)                              # текст не допет
    if sung.repeat is not None:
        return round(sung.end + max(OUTRO, OUTRO_SHARE * length))      # допет, и пошёл второй круг
    if length - sung.end < MIN_TAIL:
        return round(length + max(OUTRO, OUTRO_SHARE * length) - MIN_TAIL)   # оборвана на последнем слове
    return None


def merit(sung: Sung, length: float, quiet: bool) -> tuple:
    """Для сравнения двух попыток: текст допет, второго круга нет, конец спокойный, последнее слово не у самого края."""
    return sung.complete, 1.0 if sung.complete else sung.share, sung.repeat is None, quiet, length - sung.end >= MIN_TAIL


def ending_at(sung: Sung) -> float | None:
    """С какой секунды отрезать второй круг. None — его нет или обрезать негде."""
    if sung.repeat is None or sung.repeat - sung.end < MIN_OUTRO:
        return None
    return sung.repeat - 0.4


def _repeat(text: list[list[str]], after: Heard) -> float | None:
    """Где после конца текста снова зазвучала одна из прежних строк."""
    refrain = [" ".join(line) for line in text[-REFRAIN_LINES:]]
    earlier = [line for line in text[:-REFRAIN_LINES] if len(line) >= REPEAT_WORDS and " ".join(line) not in refrain]
    found = [after[pairs[min(pairs)]][1] for line in earlier
             if len(pairs := _align(line, [w for w, _ in after])) >= max(REPEAT_WORDS, 0.7 * len(line))
             and max(pairs.values()) - min(pairs.values()) < 2 * len(line)]
    return min(found, default=None)
