"""Rich synthesized multi-tier notification sounds + custom audio playback for Windows/Qt."""
from __future__ import annotations

import io
import math
import os
import struct
import threading
import wave
from pathlib import Path

try:
    import winsound
except ImportError:
    winsound = None  # type: ignore[assignment]

SOUND_PRESETS: list[tuple[str, str]] = [
    ("kawaii", "Кавай (Аниме-синт)"),
    ("crystal", "Кристалл (Хорд)"),
    ("arcade", "Аркада (8-bit)"),
    ("sonar", "Сонар (Тактический)"),
    ("bell", "Колокол (Глубокий)"),
    ("custom", "Свой файл (.wav / .mp3)"),
]

VALID_SOUND_PRESETS: set[str] = {k for k, _ in SOUND_PRESETS}

_SAMPLE_RATE = 22050
_WAV_CACHE: dict[tuple[str, int], bytes] = {}
_CACHE_LOCK = threading.Lock()


def deal_sound_tier(deal: object) -> int:
    """Return sound tier 1..3 based on deal profit, percentage, quality, or watchlist."""
    try:
        profit = float(getattr(deal, "profit_total", 0.0) or 0.0)
        pct = float(getattr(deal, "profit_pct", 0.0) or 0.0)
        tier_tuple = getattr(deal, "tier", (0, 0))
        qlt = int(tier_tuple[0]) if isinstance(tier_tuple, (tuple, list)) and tier_tuple else 0
        is_wl = bool(getattr(deal, "is_watchlist", False))
        if is_wl or profit >= 500_000.0 or pct >= 35.0 or qlt >= 4:
            return 3
        if profit >= 150_000.0 or pct >= 20.0 or qlt >= 2:
            return 2
    except Exception:
        pass
    return 1


def _osc(wave_type: str, phase: float) -> float:
    if wave_type == "sine":
        return math.sin(phase)
    if wave_type == "triangle":
        p = (phase / (2.0 * math.pi)) % 1.0
        return 4.0 * abs(p - 0.5) - 1.0
    if wave_type == "square":
        return 1.0 if math.sin(phase) >= 0.0 else -1.0
    if wave_type == "saw":
        p = (phase / (2.0 * math.pi)) % 1.0
        return 2.0 * p - 1.0
    return math.sin(phase)


def _synth_notes(
    notes: list[tuple[float, float, float, float, float, str]],
) -> bytes:
    """Synthesize a list of (freq_start, freq_end, delay_s, dur_s, gain, wave) into 16-bit mono WAV."""
    total_dur = max((d + dur for _, _, d, dur, _, _ in notes), default=0.3) + 0.06
    n_samples = int(total_dur * _SAMPLE_RATE)
    buf = [0.0] * n_samples
    two_pi = 2.0 * math.pi

    for f0, f1, delay, dur, gain, wtype in notes:
        i0 = max(0, int(delay * _SAMPLE_RATE))
        count = max(1, int(dur * _SAMPLE_RATE))
        i1 = min(n_samples, i0 + count)
        phase = 0.0
        attack = max(1, int(0.012 * _SAMPLE_RATE))
        for idx in range(i0, i1):
            local = idx - i0
            t_norm = local / float(count)
            freq = f0 + (f1 - f0) * t_norm
            phase += two_pi * freq / _SAMPLE_RATE
            if local < attack:
                env = local / float(attack)
            else:
                # Smooth exponential-like decay
                rem = (local - attack) / float(max(1, count - attack))
                env = (1.0 - rem) ** 2.2
            buf[idx] += _osc(wtype, phase) * env * gain

    # Soft clip & convert to 16-bit PCM
    pcm = bytearray(n_samples * 2)
    for idx, sample in enumerate(buf):
        clamped = max(-0.95, min(0.95, math.tanh(sample * 1.15)))
        struct.pack_into("<h", pcm, idx * 2, int(clamped * 32767.0))

    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(_SAMPLE_RATE)
        wf.writeframes(bytes(pcm))
    return out.getvalue()


def _build_preset_wav(preset: str, tier: int) -> bytes:
    tier = max(1, min(3, int(tier)))

    if preset == "kawaii":
        # Bright anime-style pitch-bend sparkle chime with harmonic shimmer
        if tier == 1:
            notes = [
                (784.0, 987.77, 0.00, 0.14, 0.32, "sine"),
                (1568.0, 1975.5, 0.00, 0.12, 0.12, "triangle"),
                (1046.5, 1174.66, 0.10, 0.24, 0.34, "sine"),
                (2093.0, 2349.32, 0.10, 0.18, 0.12, "sine"),
            ]
        elif tier == 2:
            notes = [
                (784.0, 880.0, 0.00, 0.12, 0.30, "sine"),
                (987.77, 1174.66, 0.08, 0.16, 0.32, "triangle"),
                (1318.5, 1567.98, 0.16, 0.28, 0.36, "sine"),
                (2637.0, 3135.96, 0.16, 0.22, 0.12, "sine"),
            ]
        else:
            notes = [
                (784.0, 880.0, 0.00, 0.11, 0.28, "sine"),
                (987.77, 1046.5, 0.065, 0.13, 0.30, "triangle"),
                (1174.66, 1318.5, 0.13, 0.15, 0.32, "triangle"),
                (1567.98, 1760.0, 0.195, 0.22, 0.34, "sine"),
                (2093.0, 2093.0, 0.26, 0.36, 0.32, "sine"),
                (3135.96, 3135.96, 0.26, 0.28, 0.12, "sine"),
            ]
        return _synth_notes(notes)

    if preset == "arcade":
        # Classic 8-bit coin / power-up / jackpot
        if tier == 1:
            notes = [
                (987.77, 987.77, 0.00, 0.08, 0.22, "square"),
                (1318.51, 1318.51, 0.08, 0.22, 0.24, "square"),
            ]
        elif tier == 2:
            notes = [
                (659.25, 659.25, 0.00, 0.07, 0.20, "square"),
                (783.99, 783.99, 0.07, 0.07, 0.21, "square"),
                (1318.51, 1318.51, 0.14, 0.09, 0.22, "square"),
                (1046.50, 1046.50, 0.22, 0.08, 0.21, "square"),
                (1567.98, 1567.98, 0.29, 0.24, 0.24, "square"),
            ]
        else:
            notes = [
                (523.25, 523.25, 0.00, 0.06, 0.20, "square"),
                (659.25, 659.25, 0.055, 0.06, 0.20, "square"),
                (783.99, 783.99, 0.11, 0.06, 0.21, "square"),
                (1046.50, 1046.50, 0.165, 0.07, 0.22, "square"),
                (1318.51, 1318.51, 0.22, 0.08, 0.22, "square"),
                (1567.98, 1567.98, 0.28, 0.10, 0.23, "square"),
                (2093.00, 2093.00, 0.35, 0.28, 0.24, "square"),
            ]
        return _synth_notes(notes)

    if preset == "sonar":
        # Deep tactical radar ping & lock-on
        if tier == 1:
            notes = [
                (880.0, 875.0, 0.00, 0.36, 0.34, "sine"),
                (1760.0, 1750.0, 0.00, 0.14, 0.10, "sine"),
            ]
        elif tier == 2:
            notes = [
                (880.0, 875.0, 0.00, 0.20, 0.32, "sine"),
                (1174.66, 1170.0, 0.14, 0.34, 0.36, "sine"),
                (2349.32, 2340.0, 0.14, 0.16, 0.10, "sine"),
            ]
        else:
            notes = [
                (660.0, 660.0, 0.00, 0.12, 0.30, "sine"),
                (880.0, 880.0, 0.11, 0.12, 0.32, "sine"),
                (1320.0, 1315.0, 0.22, 0.42, 0.38, "sine"),
                (2640.0, 2630.0, 0.22, 0.22, 0.12, "sine"),
            ]
        return _synth_notes(notes)

    if preset == "bell":
        # Metallic bell with harmonic + inharmonic overtones
        def _bell_hit(base: float, delay: float, dur: float, gain: float) -> list[tuple[float, float, float, float, float, str]]:
            return [
                (base, base, delay, dur, gain, "sine"),
                (base * 2.0, base * 2.0, delay, dur * 0.72, gain * 0.45, "sine"),
                (base * 2.756, base * 2.756, delay, dur * 0.45, gain * 0.25, "sine"),
                (base * 4.07, base * 4.07, delay, dur * 0.28, gain * 0.14, "sine"),
            ]

        if tier == 1:
            notes = _bell_hit(587.33, 0.0, 0.45, 0.34)
        elif tier == 2:
            notes = _bell_hit(587.33, 0.0, 0.36, 0.30) + _bell_hit(880.0, 0.16, 0.48, 0.34)
        else:
            notes = (
                _bell_hit(587.33, 0.0, 0.32, 0.28)
                + _bell_hit(739.99, 0.13, 0.34, 0.30)
                + _bell_hit(1174.66, 0.26, 0.56, 0.36)
            )
        return _synth_notes(notes)

    # Default / "crystal": warm harmonic chord + shimmer arpeggio
    if tier == 1:
        notes = [
            (523.25, 523.25, 0.00, 0.26, 0.30, "triangle"),
            (659.25, 659.25, 0.08, 0.34, 0.32, "sine"),
            (1318.51, 1318.51, 0.08, 0.22, 0.10, "sine"),
        ]
    elif tier == 2:
        notes = [
            (523.25, 523.25, 0.00, 0.28, 0.28, "triangle"),
            (659.25, 659.25, 0.08, 0.32, 0.30, "triangle"),
            (783.99, 783.99, 0.16, 0.42, 0.34, "sine"),
            (1567.98, 1567.98, 0.16, 0.28, 0.12, "sine"),
        ]
    else:
        notes = [
            (523.25, 523.25, 0.00, 0.32, 0.26, "triangle"),
            (659.25, 659.25, 0.065, 0.34, 0.28, "triangle"),
            (783.99, 783.99, 0.13, 0.36, 0.30, "triangle"),
            (987.77, 987.77, 0.195, 0.40, 0.30, "sine"),
            (1174.66, 1174.66, 0.26, 0.50, 0.34, "sine"),
            (2349.32, 2349.32, 0.26, 0.34, 0.12, "sine"),
        ]
    return _synth_notes(notes)


def _get_cached_wav(preset: str, tier: int) -> bytes:
    key = (preset, max(1, min(3, int(tier))))
    with _CACHE_LOCK:
        cached = _WAV_CACHE.get(key)
        if cached is not None:
            return cached
    data = _build_preset_wav(key[0], key[1])
    with _CACHE_LOCK:
        _WAV_CACHE[key] = data
    return data


def play_deal_sound(
    preset: str = "kawaii",
    tier: int = 1,
    custom_path: str = "",
) -> None:
    """Play notification sound asynchronously without blocking the UI thread."""
    if winsound is None:
        return
    eff_preset = preset if preset in VALID_SOUND_PRESETS else "kawaii"

    if eff_preset == "custom" and custom_path:
        p = Path(custom_path)
        if p.is_file():
            ext = p.suffix.lower()
            if ext == ".wav":
                try:
                    winsound.PlaySound(str(p), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
                    return
                except Exception:
                    pass
            else:
                # Non-WAV (e.g. .mp3/.ogg): play via Qt QMediaPlayer if available, else fallback to synth
                if _play_via_qt_media(str(p)):
                    return

    try:
        wav_bytes = _get_cached_wav(eff_preset if eff_preset != "custom" else "kawaii", tier)
        winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        try:
            winsound.MessageBeep(winsound.MB_OK)
        except Exception:
            pass


_QT_PLAYER = None
_QT_AUDIO_OUT = None


def _play_via_qt_media(file_path: str) -> bool:
    """Play .mp3/.ogg/.m4a on Windows using PySide6.QtMultimedia if available."""
    global _QT_PLAYER, _QT_AUDIO_OUT
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return False
    try:
        from PySide6.QtCore import QUrl
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

        if _QT_PLAYER is None:
            _QT_AUDIO_OUT = QAudioOutput()
            _QT_AUDIO_OUT.setVolume(0.85)
            _QT_PLAYER = QMediaPlayer()
            _QT_PLAYER.setAudioOutput(_QT_AUDIO_OUT)
        _QT_PLAYER.stop()
        _QT_PLAYER.setSource(QUrl.fromLocalFile(file_path))
        _QT_PLAYER.play()
        return True
    except Exception:
        return False
