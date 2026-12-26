"""Подготовка текста песни: нормализация структурных тегов и проверка метрики строк.

Зачем: модель обучена на английских тегах структуры ([Verse], [Chorus]…). Русские «[Припев]» она может спеть как слова,
а текст без тегов получает худшую структуру. Лучше всего поются строки по 6–10 слогов и пустая строка между секциями.
"""
from __future__ import annotations

import re
import unicodedata

# русское название секции → английский тег
_SECTION_MAP = {
    "вступление": "Intro", "интро": "Intro", "intro": "Intro",
    "куплет": "Verse", "verse": "Verse",
    "предприпев": "Pre-Chorus", "pre-chorus": "Pre-Chorus", "prechorus": "Pre-Chorus",
    "припев": "Chorus", "chorus": "Chorus", "хук": "Chorus",
    "бридж": "Bridge", "мост": "Bridge", "bridge": "Bridge",
    "проигрыш": "Instrumental", "инструментал": "Instrumental", "instrumental": "Instrumental",
    "соло": "Solo", "solo": "Solo",
    "аутро": "Outro", "окончание": "Outro", "концовка": "Outro", "outro": "Outro",
    "финальный припев": "Final Chorus", "final chorus": "Final Chorus",
}
_TAG = re.compile(r"^\s*\[\s*([^\]]+?)\s*\]\s*$")
_VOWELS = set("аеёиоуыэюяіїє")
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_LATIN_VOWELS = re.compile("[aeiouyœæø]+")
# немая e на конце английских и французских слов: love, you're, loved (но wanted — два слога, little — тоже)
_SILENT_E = re.compile("(?<=[^aeiouy])(?<![^aeiouy]l)e$|(?<=[^aeiouytd])ed$")


# Ремарка в круглых скобках: «(гитара плачет)». Модель поёт всё, что в круглых скобках, бэк-вокалом
_REMARK = re.compile(r"^\s*\([^)]*\b(гитар|музык|барабан|пианино|фортепиано|роял|скрипк|саксофон|синтезатор|оркестр|инструмент|проигрыш|соло\b|"
                     r"аккорд|звучит|играет|вступа|затиха|пауза|тишина|ш[её]потом|шепчет|голосом|guitar|drums|piano|music|solo\b|whisper|fade)",
                     re.IGNORECASE)


def has_words(text: str) -> bool:
    """Есть ли в тексте слова, которые поют (а не только теги вроде [Guitar Solo])."""
    return bool(re.search(r"\w", re.sub(r"\[[^\]]*\]", " ", text or "")))


def count_syllables(line: str) -> int:
    """Грубая оценка числа слогов: в кириллице их столько, сколько гласных, в латинице — сколько групп гласных подряд."""
    return sum(_word_syllables(word) for word in _WORD.findall(unicodedata.normalize("NFC", line).lower()))


def _word_syllables(word: str) -> int:
    if re.search("[а-яёіїєґ]", word):
        return sum(ch in _VOWELS for ch in word)
    letters = "".join(ch for ch in unicodedata.normalize("NFD", word) if ch.isalpha())   # é → e
    groups = len(_LATIN_VOWELS.findall(letters))
    return groups - 1 if groups > 1 and _SILENT_E.search(word) else groups


def _canon_tag(inner: str) -> str:
    """«Припев — громкий» → «Chorus - громкий»: название — по-английски, уточнение — как есть, через дефис или двоеточие."""
    inner = re.sub(r"\s+[—–]\s+", " - ", inner)      # модель училась на дефисе
    split = re.match(r"^(.*?)(\s+-\s+|:\s*|-(?=\s))(.*)$", inner)
    head, sep, tail = (split[1], ": " if split[2].startswith(":") else " - ", split[3]) if split else (inner, "", "")
    head = head.strip()
    m = re.match(r"^(.*?)(\s+\d+)?$", head)
    name, num = (m.group(1).strip(), (m.group(2) or "").strip()) if m else (head, "")
    eng = _SECTION_MAP.get(name.lower())
    if eng is None:
        return inner.strip()          # неизвестный тег (например [raspy vocal]) — не трогаем
    out = eng + (f" {num}" if num else "")
    return f"{out}{sep}{tail.strip()}" if tail.strip() else out


def normalize(text: str, auto_structure: bool = True) -> tuple[str, list[str]]:
    """Возвращает (текст для модели, предупреждения). Не меняет слова песни."""
    warnings: list[str] = []
    lines = [ln.rstrip() for ln in text.replace("﻿", "").replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    for ln in lines:
        m = _TAG.match(ln)
        out.append(f"[{_canon_tag(m.group(1))}]" if m else ln)
    text = "\n".join(out).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    # пустая строка перед каждым тегом (кроме первого)
    text = re.sub(r"(?<!\n)\n(\[[^\]]+\])", r"\n\n\1", text)

    has_tags = any(_TAG.match(ln) for ln in text.split("\n"))
    if not has_tags and auto_structure:
        blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
        if len(blocks) >= 2:
            seen: dict[str, int] = {}
            verse = 0
            tagged = []
            for b in blocks:
                key = re.sub(r"\W+", " ", b.lower()).strip()
                if key in seen:
                    tag = "Chorus"
                else:
                    seen[key] = 1
                    verse += 1
                    tag = f"Verse {verse}"
                tagged.append(f"[{tag}]\n{b.strip()}")
            text = "\n\n".join(tagged)
            warnings.append("В тексте не было тегов структуры — расставил автоматически ([Verse]/[Chorus])")
        elif blocks:
            warnings.append("Текст без секций: разделите куплеты и припев пустыми строками и подпишите [Куплет]/[Припев]")

    for i, ln in enumerate(text.split("\n"), 1):
        if not ln.strip() or _TAG.match(ln):
            continue
        if _REMARK.match(ln):
            warnings.append(f"Модель споёт это бэк-вокалом: «{ln.strip()[:50]}». Ремарки пишите в квадратных скобках: [Guitar Solo], [whispered]")
        elif re.search(r"\d", ln):
            warnings.append(f"Цифры лучше написать словами: «{ln.strip()[:40]}»")
        n = count_syllables(ln)
        if n > 14:
            warnings.append(f"Строка слишком длинная ({n} слогов, лучше 6–10): «{ln.strip()[:40]}…»")
        elif 0 < n < 3 and len(ln.split()) < 2:
            warnings.append(f"Очень короткая строка: «{ln.strip()}»")
    return text, list(dict.fromkeys(warnings))[:8]     # строка припева повторяется — замечание о ней одно
