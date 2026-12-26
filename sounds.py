"""
Sintetizador leve de sons minimalistas de interface (WAV em memória via winsound).
Sem dependências externas e 100% assíncrono (não trava a câmera nem o menu).
"""

from __future__ import annotations

import io
import math
import struct
import sys
import threading
import wave
from typing import Sequence, Tuple

if sys.platform == "win32":
    import winsound
else:
    winsound = None  # type: ignore[assignment]

_ENABLED = True
_CACHE: dict[str, bytes] = {}


def set_sounds_enabled(enabled: bool) -> None:
    global _ENABLED
    _ENABLED = bool(enabled)


def is_sounds_enabled() -> bool:
    return _ENABLED


def _synth_tones(notes: Sequence[Tuple[float, float, float]], sample_rate: int = 22050) -> bytes:
    """
    Gera um WAV PCM 16-bit mono suave com envelope de ataque/decaimento exponencial.
    notes: lista de (freq_hz, duration_sec, volume_0_to_1).
    """
    frames = bytearray()
    for freq, dur, vol in notes:
        total_samples = max(1, int(sample_rate * dur))
        attack = max(1, int(total_samples * 0.12))
        for i in range(total_samples):
            t = i / sample_rate
            if i < attack:
                env = i / attack
            else:
                decay_progress = (i - attack) / max(1, total_samples - attack)
                env = math.exp(-4.2 * decay_progress)
            sample = math.sin(2.0 * math.pi * freq * t)
            # Pequeno harmônico suave para timbre mais moderno
            sample += 0.22 * math.sin(4.0 * math.pi * freq * t)
            val = int(max(-1.0, min(1.0, sample * vol * env)) * 32767)
            frames.extend(struct.pack("<h", val))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _get_sound(name: str) -> bytes:
    if name not in _CACHE:
        presets = {
            "click": [(680.0, 0.032, 0.16)],
            "start": [(523.25, 0.065, 0.18), (659.25, 0.095, 0.20)],
            "back": [(587.33, 0.055, 0.16), (440.00, 0.085, 0.15)],
            "shutter": [(1200.0, 0.022, 0.22), (820.0, 0.035, 0.18)],
            "detected": [(783.99, 0.075, 0.12)],
            "update": [(523.25, 0.07, 0.18), (659.25, 0.07, 0.18), (783.99, 0.12, 0.20)],
        }
        _CACHE[name] = _synth_tones(presets.get(name, [(600.0, 0.04, 0.15)]))
    return _CACHE[name]


def play_sound(name: str) -> None:
    """Reproduz um efeito sonoro suave sem bloquear a thread principal."""
    if not _ENABLED or winsound is None:
        return
    data = _get_sound(name)

    def _play() -> None:
        try:
            winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_play, daemon=True).start()
