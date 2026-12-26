"""Скачивание вспомогательных моделей: python -m mysuno.download  (переводчик ru→en и оценщики качества).

Веса самой Flash скачивает setup.ps1. Без этих моделей приложение тоже работает: описание не переводится, а оценщики
загрузятся при первом использовании.
"""
from __future__ import annotations

import sys

from . import config, quality, translate  # noqa: F401 — config задаёт HF_HOME до загрузки huggingface_hub

_TEXT = ["*.json", "*.txt"]
MODELS = (   # что это, репозиторий, какие файлы нужны
    ("Переводчик ru→en, ~300 МБ", translate.MODEL_ID, ["*.json", "*.spm", "*.bin"]),
    ("Оценка звука (Audiobox), ~0.4 ГБ", "facebook/audiobox-aesthetics", [*_TEXT, "*.safetensors"]),
    ("Соответствие описанию (CLAP), ~1.1 ГБ", quality.CLAP_ID, [*_TEXT, "*.safetensors", "*.bin"]),
    ("Распознавание слов (Whisper), ~1.5 ГБ", quality.WHISPER_ID, [*_TEXT, "*.safetensors"]),
)


def main() -> int:
    from huggingface_hub import snapshot_download

    failed = 0
    for title, repo, files in MODELS:
        print(f"{title}…", flush=True)
        try:
            snapshot_download(repo, allow_patterns=files)
        except Exception as exc:  # noqa: BLE001 — одна недоступная модель не мешает скачать остальные
            failed += 1
            print(f"  не скачалась: {exc}")
    print("Готово." if not failed else f"Не скачано моделей: {failed}. Проверьте доступ к Hugging Face и запустите ещё раз.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
