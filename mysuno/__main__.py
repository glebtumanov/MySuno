"""Запуск: python -m mysuno  (сервер на http://127.0.0.1:8000)."""
import os
import socket
import sys
import threading
import webbrowser

import uvicorn


def port_free(host: str, port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def main() -> None:
    host = os.environ.get("MYSUNO_HOST", "127.0.0.1")
    port = int(os.environ.get("MYSUNO_PORT", "8000"))
    url, show = f"http://{host}:{port}", os.environ.get("MYSUNO_OPEN_BROWSER", "1") == "1"
    if not port_free(host, port):   # до загрузки приложения: второй экземпляр испортил бы очередь первого
        if show:
            webbrowser.open(url)
        sys.exit(f"Порт {port} занят: похоже, MySuno уже запущен — {url}")
    if show:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    # открытые соединения не должны задерживать выключение: очередь сохраняется после них
    uvicorn.run("mysuno.server:app", host=host, port=port, log_level="info", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
