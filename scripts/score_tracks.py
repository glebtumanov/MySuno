r"""Оценка качества звука: .venv\Scripts\python.exe scripts\score_tracks.py [id|путь ...]   (без аргументов — все треки)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mysuno import quality  # noqa: E402
from mysuno.library import get_library  # noqa: E402


def main() -> None:
    args = sys.argv[1:]
    items: list[tuple[str, Path]] = []
    if args and Path(args[0]).exists():
        items = [(Path(a).name, Path(a)) for a in args]
    else:
        for t in reversed(get_library().list_tracks()):
            if not args or t["id"] in args:
                items.append((f"{t['id'][:8]} {t['title'][:34]} {t['duration'] or 0:.0f}s", Path(t["location"])))
    print(f"{'трек':50} {'PQ':>5} {'CE':>5} {'CEp10':>6} {'CEmin':>6} {'flat':>6} {'шум%':>5} {'стат%':>5} {'итог':>6}")
    for name, path in items:
        s = quality.score_file(path)
        print(f"{name:50} {s['PQ']:5.2f} {s['CE']:5.2f} {s['CE_p10']:6.2f} {s['CE_min']:6.2f} "
              f"{s['flat_median']:6.3f} {s['noise_ratio'] * 100:4.0f}% {s['static'] * 100:4.0f}% {quality.overall(s):6.2f}", flush=True)


if __name__ == "__main__":
    main()
