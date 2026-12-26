"""Описание песни в том виде, в каком его получает модель, и сколько места оно занимает.

Пределы у моделей на итоговый английский текст, а не на набранный: к переводу добавляются теги жанров, настроения и голоса.
Поэтому и генерация, и счётчик в форме собирают описание одной функцией.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import config, flash, presets, translate

FLASH_CHARS = 2000    # Flash читает описание целиком: предел 4096 символов вместе с текстом песни, 512 токенов — у DiT


@dataclass(frozen=True)
class Encoder:
    """Чем и в каком окружении модель превращает описание в токены."""
    tokenizer: Path
    tokens: int           # предел вместе с шаблоном; лишнее модель молча отбрасывает
    chars: int
    template: str         # шаблон модели с самыми длинными из обычных значений: место под них занято всегда
    special: bool


def _template(instruction: str) -> str:
    return (f"# Instruction\n{instruction}\n\n# Caption\n{{}}\n\n# Metas\n- bpm: 120\n- timesignature: 4\n"
            "- keyscale: F# minor\n- duration: 240 seconds\n<|endoftext|>\n")


# acemusic/lm/conditions.py и backend/pytorch/dit.py (512); acestep/constants.py и handler/conditioning_text.py (256)
FLASH = Encoder(flash.MODELS / "dit" / "tokenizer" / "tokenizer.json", 512, FLASH_CHARS,
                _template("Generate audio semantic tokens based on the given conditions:"), False)
ACE = Encoder(config.ACE_ROOT / "checkpoints" / "Qwen3-Embedding-0.6B" / "tokenizer.json", 256, presets.CAPTION_LIMIT,
              _template("Fill the audio semantic mask based on the given conditions:"), True)

_lock = threading.Lock()


@lru_cache(maxsize=2)
def _tokenizer(path: Path):
    from tokenizers import Tokenizer

    return Tokenizer.from_file(str(path))


def compose(req: dict[str, Any], settings: dict[str, Any], limit: int) -> tuple[str, str, str]:
    """(описание для модели, исключённые жанры, перевод описания пользователя)."""
    prompt = (req.get("prompt") or "").strip()
    english = translate.ru_to_en(prompt) if settings.get("translate", True) else prompt
    caption, negative = presets.build_caption(
        req.get("genres") or [], req.get("moods") or [], req.get("vocal") or "auto",
        english, req.get("negative_genres") or [], req.get("voice") or [], limit=limit)
    return caption, negative, english


def for_flash(caption: str, instrumental: bool) -> str:
    """Flash узнаёт про инструментал только из описания, а пустого описания не принимает."""
    if not caption:
        return "instrumental music" if instrumental else "music"
    return caption + ", instrumental" if instrumental and "instrumental" not in caption.lower() else caption


def measure(req: dict[str, Any], settings: dict[str, Any], *, is_flash: bool) -> dict[str, Any]:
    """Сколько токенов и символов займёт описание, каков предел и что не поместится."""
    enc = FLASH if is_flash else ACE
    full, _, _ = compose(req, settings, limit=10**6)
    chars = enc.chars
    if is_flash:
        chars = max(0, min(chars, flash.MAX_TEXT - len((req.get("lyrics") or "").strip())))
    kept, _, _ = compose(req, settings, limit=chars)
    lost = full[len(kept):].strip(" ,")
    if is_flash and full:
        full = for_flash(full, presets.is_instrumental(req.get("vocal") or "auto"))
    out = {"caption": full, "chars": len(full), "chars_limit": chars, "tokens": None, "tokens_limit": None,
           "lost": lost}
    try:
        with _lock:
            tok = _tokenizer(enc.tokenizer)
            count = lambda text: len(tok.encode(text, add_special_tokens=enc.special).ids)  # noqa: E731
            empty = count(enc.template.format(""))
            out["tokens"] = max(0, count(enc.template.replace("{}", full)) - empty) if full else 0
            out["tokens_limit"] = enc.tokens - empty
            if out["tokens"] > out["tokens_limit"] and not out["lost"]:
                ids = tok.encode(full, add_special_tokens=False).ids
                out["lost"] = tok.decode(ids[out["tokens_limit"]:]).strip(" ,")
    except Exception:  # noqa: BLE001 — модель ещё не скачана: остаётся счёт символов
        pass
    return out
