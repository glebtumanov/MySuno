"""SheetSage2 внутри WSL2: этот файл запускает Python из Linux, а не сервер (его клиент — notes.py).

Одна песня — один запуск: модель занимает 3 ГБ видеопамяти, и держать её рядом с Flash незачем. Из проекта здесь ничего не
импортируется: у SheetSage2 своё окружение. Закрытый stdin (отмена, сервер завершился) — сигнал сразу выйти.
"""
import argparse
import json
import os
import sys
import threading
from pathlib import Path

RATE = 24000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", type=Path, required=True)
    ap.add_argument("--audio", type=Path, required=True)    # npy: моно, RATE
    ap.add_argument("--out", type=Path, required=True)      # сюда — JSON с нотами
    args = ap.parse_args()
    threading.Thread(target=lambda: (sys.stdin.read(), os._exit(1)), daemon=True).start()
    os.environ.update(HF_HUB_OFFLINE="1", HF_HOME=str(Path(sys.prefix).parent / "hf"))

    import numpy as np
    import torch
    from transformers import AutoModel

    model = AutoModel.from_pretrained(str(args.models / "SheetSage2"), trust_remote_code=True,
                                      base_model_path=str(args.models / "MERT-v2-FullSong")).eval()
    result = model.to("cuda" if torch.cuda.is_available() else "cpu").transcribe(np.load(args.audio), sampling_rate=RATE)
    args.out.write_text(json.dumps({"abc": result.get("abc") or "", "error": result.get("abc_error"),
                                    "warnings": result.get("warnings") or []}, ensure_ascii=False, default=str), encoding="utf-8")
    sys.stdout.flush()
    os._exit(0)      # выгружать модель по частям незачем


if __name__ == "__main__":
    sys.path.pop(0)      # папка mysuno: её модули могли бы подменить чужие
    main()
