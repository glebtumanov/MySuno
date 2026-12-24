"""Запись о треке, которая хранится внутри файла: из чего она состоит и как её получить.

Запись самодостаточна: по ней восстанавливается всё, что показывает архив, и повторяется генерация.
"""
from __future__ import annotations

import re
import time
from typing import Any

from . import presets, tags

_ID = re.compile(r"^[0-9a-f]{16}$")


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def build(*, track_id: str, created_at: float | None = None, rating: int = 0, duration: float | None = None,
          seed: int | None = None, gen_seconds: float | None = None, prompt: str = "", caption: str = "",
          lyrics: str = "", params: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    """Полная запись. Модель, жанры, темп и тональность вынесены наверх, чтобы не искать их в params."""
    params = params or {}
    return {
        "id": track_id,
        "created_at": created_at or time.time(),
        "rating": rating,
        **facts(params),
        "seed": seed,
        "duration": duration,
        "gen_seconds": gen_seconds,
        "prompt": prompt or "",
        "caption": caption or "",
        "lyrics": lyrics or "",
        "params": params,
        **extra,
    }


def facts(params: dict[str, Any]) -> dict[str, Any]:
    """Главное о генерации: модели, жанры, фактические BPM и тональность, строка с шагами и сэмплером."""
    request, plan = _dict(params.get("request")), _dict(params.get("plan"))
    generation = _dict(params.get("generation"))
    ace, lm = _dict(generation.get("ace")), _dict(generation.get("lm_metadata"))
    model = plan.get("dit") or _dict(generation.get("settings")).get("dit_model")
    labels = {i: label for i, label, _ in presets.GENRES}
    steps = ace.get("inference_steps") or request.get("steps")
    sampler = ace.get("sampler_mode") or request.get("sampler")
    summary = [f"шагов {steps}" if steps else "", str(sampler or ""),
               f"guidance {ace['guidance_scale']}" if ace.get("guidance_scale") is not None else "",
               "кавер" if request.get("task") == "cover" else ""]
    return {
        "model": model,
        "lm_model": plan.get("lm"),
        "genres": [labels[g] for g in request.get("genres") or [] if g in labels],
        "bpm": first_bpm(request.get("bpm"), ace.get("bpm"), ace.get("cot_bpm"), lm.get("bpm")),
        "keyscale": first_key(request.get("keyscale"), ace.get("keyscale"), ace.get("cot_keyscale"), lm.get("keyscale")),
        "summary": " · ".join(s for s in summary if s),
    }


def foreign(info: tags.AudioInfo, track_id: str, created_at: float) -> dict[str, Any]:
    """Запись для файла, созданного не в MySuno: берём то, что есть в обычных тегах."""
    return build(track_id=track_id, created_at=created_at, caption=info.genre, lyrics=info.lyrics,
                 duration=info.duration)


def normalize(meta: dict[str, Any]) -> dict[str, Any]:
    """Приводит прочитанную из файла запись к ожидаемым типам: файл могли править чем угодно."""
    out = dict(meta)
    out["rating"] = meta.get("rating") if meta.get("rating") in (-1, 0, 1) else 0
    out["params"] = _dict(meta.get("params"))
    if "request" in out["params"]:
        out["params"]["request"] = _dict(out["params"]["request"])
    for key in ("prompt", "caption", "lyrics"):
        out[key] = meta[key] if isinstance(meta.get(key), str) else ""
    for key in ("created_at", "duration", "gen_seconds", "seed"):
        value = meta.get(key)
        out[key] = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    return out


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def first_bpm(*values: Any) -> int | None:
    for v in values:
        try:
            if v and float(v) > 0:
                return round(float(v))
        except (TypeError, ValueError):
            continue
    return None


def first_key(*values: Any) -> str:
    for v in values:
        if isinstance(v, str) and v.strip() and v.strip().lower() not in ("n/a", "na", "none", "unknown"):
            return v.strip()
    return ""
