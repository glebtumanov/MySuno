"""Flash внутри WSL2: этот файл запускает Python из Linux, а не сервер (его клиент — flash_wsl.py).

Процесс держит модели и координатор апстрима рядом с ними и говорит с сервером строками JSON через stdin/stdout:

  сюда:   {"generate": {...параметры...}, "out": "/mnt/c/.../audio.npy"}   {"cancel": true}
  отсюда: {"ready": true}   {"progress": [0.4, "Flash сочиняет музыку…"]}   {"result": {...}}   {"error": "..."}

Закрытый stdin (сервер завершился, в том числе аварийно) — сигнал выгрузить модели и выйти.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import shutil
import signal
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from mysuno import config, flash  # noqa: E402

EXIT_TIMEOUT = 25   # с на мирную выгрузку моделей; потом процессы завершаются принудительно


class HostFlash(flash.Flash):
    """Тот же Flash, но LM — vLLM (INT8), а DiT и декодер — с Triton и torch.compile."""

    def __init__(self, home: Path, logs: Path, *, low_vram: bool, loops: int) -> None:   # noqa: super — другие процессы
        flash._setup_environment(low_vram, loops)
        os.environ["ACEMUSIC_COMPILE"] = "1"
        # Готовые ядра храним не в /tmp: его чистят, а их сборка занимает минуты
        os.environ["TORCHINDUCTOR_CACHE_DIR"] = str(home / "cache" / "inductor")
        os.environ["PATH"] = f"{Path(sys.executable).parent}:{os.environ.get('PATH', '')}"
        from acemusic.pipeline import Pipeline

        module = [sys.executable, "-m"]
        self.pipeline = Pipeline({
            "lm": [*module, "acemusic.backend.pytorch.lm", "--checkpoint", str(home / "models" / "lm-int8")],
            "audio": [*module, "acemusic.backend.pytorch.worker", "--dit", str(flash.MODELS / "dit"),
                      "--decoder", str(flash.MODELS / "decoder")],
        }, logs, quiet=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--logs", type=Path, required=True)
    ap.add_argument("--low-vram", type=int, default=1)
    ap.add_argument("--loops", type=int, default=2)
    args = ap.parse_args()

    with contextlib.suppress(OSError):
        os.setpgid(0, 0)   # своя группа: при зависании завершаем её целиком, вместе с процессами моделей
    replies, sys.stdout = sys.stdout, sys.stderr   # в stdout — только ответы, логи библиотек идут в stderr
    replies.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    writing = threading.Lock()
    jobs: queue.Queue = queue.Queue()
    cancelled = threading.Event()

    def send(**message) -> None:
        with writing, contextlib.suppress(OSError, ValueError):   # сервера уже нет — выйдем по закрытому stdin
            replies.write(json.dumps(message, ensure_ascii=False, default=str) + "\n")
            replies.flush()

    def listen() -> None:
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("cancel"):
                cancelled.set()
            else:
                cancelled.clear()
                jobs.put(message)
        cancelled.set()
        jobs.put(None)
        killer = threading.Timer(EXIT_TIMEOUT, lambda: os.killpg(0, signal.SIGKILL))
        killer.daemon = True
        killer.start()

    threading.Thread(target=listen, name="stdin", daemon=True).start()
    model = None
    try:
        model = HostFlash(args.home, args.logs, low_vram=bool(args.low_vram), loops=args.loops)
        model.wait_ready()
        send(ready=True)
        while (job := jobs.get()) is not None:
            work = Path(tempfile.mkdtemp(prefix="mysuno-flash-"))
            try:
                result = model.generate(job["generate"], work / "session", cancelled=cancelled,
                                        progress=lambda value, desc: send(progress=[value, desc]))
                audio = result.pop("audio")
                if audio is not None:
                    np.save(job["out"], audio)
                send(result=result, audio=audio is not None)
            except Exception as exc:  # noqa: BLE001 — ошибка песни не должна ронять модели
                send(error=f"{exc}")
            finally:
                shutil.rmtree(work, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001
        send(error=f"{exc}", fatal=True)
        raise
    finally:
        if model is not None:
            model.close()


if __name__ == "__main__":
    main()
