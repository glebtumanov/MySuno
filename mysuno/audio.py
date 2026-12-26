"""Перекодирование аудио без ffmpeg (libsndfile через soundfile)."""
from __future__ import annotations

from pathlib import Path


def convert_to_mp3(src: Path) -> Path:
    """FLAC/WAV → MP3 рядом с исходником; исходник удаляется."""
    import soundfile as sf

    dst = src.with_suffix(".mp3")
    data, sr = sf.read(str(src), dtype="float32", always_2d=True)
    with sf.SoundFile(str(dst), "w", samplerate=sr, channels=data.shape[1],
                      format="MP3", subtype="MPEG_LAYER_III") as f:
        f.write(data)   # в этой версии soundfile качество не настраивается — libsndfile выбирает VBR сама
    src.unlink(missing_ok=True)
    return dst


def finish_file(path: Path, *, cut: bool) -> tuple[float, dict]:
    """Плавно завершает готовый FLAC/WAV, если музыка в нём оборвана (ending.finish). Возвращает (длина, сведения)."""
    import soundfile as sf

    from . import ending

    kind = sf.info(str(path)).subtype
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    done, tail = ending.finish(data, sr, cut=cut)
    if len(done) != len(data) or tail["fade"]:
        sf.write(str(path), done, sr, subtype=kind)
    return len(done) / sr, tail


def use_soundfile_in_torchaudio() -> None:
    """torchaudio ≥ 2.9 читает и пишет файлы только через TorchCodec + FFmpeg; подставляем soundfile, как было раньше.

    TorchCodec не подписан (Smart App Control может его блокировать), а ACE-Step сохраняет треки через torchaudio.save.
    """
    import torchaudio

    if hasattr(torchaudio, "list_audio_backends") or getattr(torchaudio.save, "mysuno", False):
        return   # старый torchaudio умеет soundfile сам либо замена уже сделана
    torchaudio.save, torchaudio.load = _torchaudio_save, _torchaudio_load


def _torchaudio_save(uri, src, sample_rate, channels_first=True, **_):
    import soundfile as sf

    data = src.detach().cpu().numpy()
    fmt = Path(uri).suffix.lstrip(".").lower()
    # разрядность — как у прежнего бэкенда soundfile: FLAC 16 бит, WAV float32
    sf.write(str(uri), data.T if channels_first else data, sample_rate,
             subtype={"flac": "PCM_16", "wav": "FLOAT"}.get(fmt))


_torchaudio_save.mysuno = True


def _torchaudio_load(uri, frame_offset=0, num_frames=-1, channels_first=True, **_):
    import soundfile as sf
    import torch

    data, sr = sf.read(str(uri), frames=num_frames, start=frame_offset, dtype="float32", always_2d=True)
    return torch.from_numpy(data.T.copy() if channels_first else data), sr
