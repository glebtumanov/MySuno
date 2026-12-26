"""Что за компьютер: процессор, память, видеокарта."""
from __future__ import annotations

import os
from typing import Any


def _cpu_name() -> str:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except OSError:
        import platform

        return platform.processor() or "CPU"


_cache: dict[str, Any] | None = None


def hardware() -> dict[str, Any]:
    """Описание железа; кэшируется всё, кроме свободной видеопамяти."""
    global _cache
    import torch

    if _cache is None:
        import psutil

        _cache = {
            "cpu_name": _cpu_name(),
            "cores": psutil.cpu_count(logical=False) or os.cpu_count(),
            "threads": psutil.cpu_count(logical=True) or os.cpu_count(),
            "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
            "torch": torch.__version__,
            "cuda": bool(torch.cuda.is_available()),
            "cuda_version": torch.version.cuda,
        }
    info = {**_cache, "gpus": []}
    if info["cuda"]:
        props = torch.cuda.get_device_properties(0)
        gpu = {"name": props.name, "vram_gb": round(props.total_memory / 2**30, 1), "free_gb": None}
        try:
            gpu["free_gb"] = round(torch.cuda.mem_get_info(0)[0] / 2**30, 1)
        except RuntimeError:   # контекст CUDA сломан (фатальная ошибка) — статус всё равно должен отдаваться
            pass
        info["gpus"].append(gpu)
    return info
