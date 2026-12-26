"""Описание песни в том виде, в каком его получает модель, и сколько места оно занимает.

Предел у модели на итоговый английский текст, а не на набранный: к переводу добавляются теги жанров, настроения и голоса.
Поэтому и генерация, и счётчик в форме собирают описание одной функцией.
"""
from __future__ import annotations

import threading
from functools import lru_cache
from typing import Any

from . import flash, lyrics, presets, translate

MAX_CHARS = 2000      # из 4096 символов, которые модель принимает вместе с текстом песни
MAX_TOKENS = 512      # предел DiT вместе с шаблоном (acemusic/backend/pytorch/dit.py); лишнее он молча отбрасывает
TOKENIZER = flash.MODELS / "dit" / "tokenizer" / "tokenizer.json"
# Шаблон из acemusic/lm/conditions.py с самыми длинными из обычных значений: место под них занято всегда
_TEMPLATE = ("# Instruction\nGenerate audio semantic tokens based on the given conditions:\n\n# Caption\n{}\n\n# Metas\n"
             "- bpm: 120\n- timesignature: 4\n- keyscale: F# minor\n- duration: 240 seconds\n<|endoftext|>\n")

_lock = threading.Lock()



@lru_cache(maxsize=1)
def _tokenizer():
    from tokenizers import Tokenizer

    return Tokenizer.from_file(str(TOKENIZER))


def is_instrumental(req: dict[str, Any]) -> bool:
    """Песня без слов: так выбрано в форме либо петь нечего."""
    return (bool(req.get("instrumental")) or presets.is_instrumental(req.get("vocal") or "auto")
            or not lyrics.has_words(req.get("lyrics") or ""))


def compose(req: dict[str, Any], settings: dict[str, Any]) -> tuple[str, str]:
    """(описание для модели, перевод описания пользователя)."""
    english = _english(req, settings)
    return _marked(_tags(req, english, MAX_CHARS), req), english


def _english(req: dict[str, Any], settings: dict[str, Any]) -> str:
    prompt = (req.get("prompt") or "").strip()
    return translate.ru_to_en(prompt) if settings.get("translate", True) else prompt


def _tags(req: dict[str, Any], english: str, limit: int) -> str:
    vocal = "none" if is_instrumental(req) else req.get("vocal") or "auto"
    return presets.build_caption(req.get("genres") or [], req.get("moods") or [], vocal, english, req.get("voice") or [],
                                 limit=limit)


def _marked(caption: str, req: dict[str, Any]) -> str:
    """Модель узнаёт про инструментал только из описания, а пустого описания не принимает."""
    if not is_instrumental(req):
        return caption or "music"
    if not caption:
        return "instrumental music"
    return caption if "instrumental" in caption.lower() else f"{caption}, instrumental"


def measure(req: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    """Сколько токенов и символов займёт описание, каков предел и что не поместится."""
    english = _english(req, settings)
    chars = max(0, min(MAX_CHARS, flash.MAX_TEXT - len((req.get("lyrics") or "").strip())))
    full = _tags(req, english, 10**6)
    lost = full[len(_tags(req, english, chars)):].strip(" ,")
    if full:
        full = _marked(full, req)
    out = {"caption": full, "chars": len(full), "chars_limit": chars, "tokens": None, "tokens_limit": None,
           "lost": lost}
    try:
        with _lock:
            tok = _tokenizer()
            count = lambda text: len(tok.encode(text, add_special_tokens=False).ids)  # noqa: E731
            empty = count(_TEMPLATE.format(""))
            out["tokens"] = max(0, count(_TEMPLATE.replace("{}", full)) - empty) if full else 0
            out["tokens_limit"] = MAX_TOKENS - empty
            if out["tokens"] > out["tokens_limit"] and not lost:
                ids = tok.encode(full, add_special_tokens=False).ids
                out["lost"] = tok.decode(ids[out["tokens_limit"]:]).strip(" ,")
    except Exception:  # noqa: BLE001 — модель ещё не скачана: остаётся счёт символов
        pass
    return out
