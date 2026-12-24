"""Языковая модель ACE Music V1 Flash без Triton (запускается Python'ом из окружения Flash, не сервером).

Быстрый рантайм апстрима (nanovllm: весь шаг декодера — один CUDA Graph) безусловно импортирует Triton в одном
модуле, хотя умеет работать и без него: внимание через SDPA, рекуррентные слои на обычном PyTorch. Бинарники Triton
под Windows не подписаны, и Smart App Control может их блокировать, поэтому запускаем рантайм без них.

Модуль внимания загружается с заглушкой вместо Triton (его ядро при ACEMUSIC_NANOVLLM_DECODE_ATTN=sdpa не вызывается),
остальные видят, что Triton не установлен, и берут свои ветки на PyTorch.

Ядро Triton читало ровно столько позиций кэша, сколько токенов уже есть, а SDPA в захваченном графе — всегда весь кэш
(24 576). Поэтому граф захватывается для «видимой» части кэша, кратной VISIBLE_STEP, и перезахватывается, когда песня
её перерастает. Результат тот же: невидимый хвост и так закрыт маской.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import types

PACKAGE = "acemusic.backend.pytorch.nanovllm"
VISIBLE_STEP = 2048      # токенов


def _load_attention_without_triton() -> None:
    lang = types.ModuleType("triton.language")
    lang.constexpr = object   # только аннотации в сигнатуре ядра
    stub = types.ModuleType("triton")
    stub.jit = lambda fn: fn
    stub.language = lang
    # Пакет nanovllm в __init__ тянет сразу все модули — подставляем пустой пакет, чтобы загрузить один attention
    spec = importlib.util.find_spec(PACKAGE)
    package = types.ModuleType(PACKAGE)
    package.__path__ = list(spec.submodule_search_locations)
    package.__package__ = PACKAGE
    sys.modules.update({"triton": stub, "triton.language": lang, PACKAGE: package})
    try:
        importlib.import_module(f"{PACKAGE}.attention")   # остаётся в sys.modules — настоящий пакет возьмёт его оттуда
    finally:
        del sys.modules["triton.language"], sys.modules[PACKAGE]
        sys.modules["triton"] = None   # дальше `import triton` → ImportError


def visible_length(position: int, context: int) -> int:
    """Сколько позиций кэша показывать графу; запас в 4 — прогревочные шаги перед захватом."""
    return min(context, -(-(position + 4) // VISIBLE_STEP) * VISIBLE_STEP)


def _limit_visible_cache() -> None:
    from acemusic.backend.pytorch import lm_nanovllm
    from acemusic.backend.pytorch.nanovllm import model
    from acemusic.backend.pytorch.nanovllm.runner import NanoVLLMRunner

    attend = model.masked_decode_attention
    visible = [None]   # None — весь кэш

    def visible_attention(query, cache, slot, scale, length, out):
        return attend(query, cache, slot, scale, visible[0] or length, out)

    class Runner(NanoVLLMRunner):
        def capture(self, warmups=2):
            need = visible_length(self.position, self.context)
            if need != visible[0]:
                visible[0] = need
                self._graph = self._hidden = None
            return super().capture(warmups)

        def decode(self, token):
            if visible[0] is not None and visible[0] < self.context and self.position + 4 > visible[0]:
                self.capture()
            return super().decode(token)

    model.masked_decode_attention = visible_attention
    lm_nanovllm.NanoVLLMRunner = Runner


def main() -> None:
    os.environ["ACEMUSIC_NANOVLLM_DECODE_ATTN"] = "sdpa"
    os.environ["ACEMUSIC_NANOVLLM_GDN_FUSED"] = "0"
    _load_attention_without_triton()
    _limit_visible_cache()
    from acemusic.backend.pytorch import lm_nanovllm

    lm_nanovllm.main()


if __name__ == "__main__":
    main()
