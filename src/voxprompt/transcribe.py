"""Spracherkennung über NVIDIA Parakeet TDT 0.6B v3 (parakeet-mlx) + Plausibilitäts-Guard.

Parakeet erkennt Deutsch und Englisch selbst (auch gemischt) und setzt Satzzeichen und
Großschreibung. Anders als Whisper erfindet es bei Stille keine Floskeln wie „Vielen Dank.“;
bei Genuschel springt es aber gelegentlich in eine fremde Schrift (z. B. kyrillisch).
`looks_like_hallucination()` fängt das und Wort-Schleifen ab.

Das Modell wird beim ersten Diktat aus dem Modellordner geladen und bleibt bis `unload()`
im Speicher.
"""

from __future__ import annotations

import re
import threading

import numpy as np
import soundfile as sf

DEFAULT_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
SAMPLE_RATE = 16_000

_lock = threading.Lock()
_model = None
_model_path: str | None = None

# Buchstaben, die in deutschem oder englischem Text vorkommen (Latein inkl. Umlaute/Akzente).
_LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]")
_LETTER = re.compile(r"[^\W\d_]")


def looks_like_hallucination(text: str) -> bool:
    """True, wenn der Text nicht nach einem echten Diktat aussieht (verwerfen statt einfügen)."""
    t = text.strip()
    if len(t) < 2:
        return True
    low = t.lower()

    # Überwiegend fremde Schrift (kyrillisch, griechisch, …): Parakeet hat sich verhört.
    letters = _LETTER.findall(low)
    if letters and sum(1 for c in letters if _LATIN.match(c)) / len(letters) < 0.7:
        return True

    # Starke Wort-/Phrasen-Wiederholung (z. B. "la la la la la la").
    words = re.findall(r"\w+", low)
    if len(words) >= 4 and len(set(words)) == 1:
        return True
    if len(words) >= 8 and len(set(words)) / len(words) < 0.25:
        return True

    return False


def _load_audio(wav_path: str) -> np.ndarray:
    """Liest die WAV als float32-mono-Array (16 kHz).

    Über soundfile statt über den Pfad: parakeet-mlx würde für einen Pfad ffmpeg aufrufen;
    mit einem fertigen Array entfällt diese Systemabhängigkeit. Der Recorder schreibt
    bereits 16 kHz mono.
    """
    audio, sample_rate = sf.read(wav_path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sample_rate != SAMPLE_RATE:
        print(
            f"[transcribe] Warnung: {sample_rate} Hz statt {SAMPLE_RATE} Hz — "
            "Parakeet erwartet 16 kHz.",
            flush=True,
        )
    return np.ascontiguousarray(audio)


def is_loaded() -> bool:
    """True, wenn das Spracherkennungsmodell im Speicher gehalten wird."""
    return _model is not None


def unload() -> bool:
    """Gibt das Spracherkennungsmodell frei. True, wenn eins geladen war.

    Die Metal-Buffer gibt erst `mx.clear_cache()` beim Aufrufer zurück.
    """
    global _model, _model_path
    with _lock:
        if _model is None:
            return False
        _model = None
        _model_path = None
        return True


def _get_model(model: str):
    global _model, _model_path
    with _lock:
        if _model is None or _model_path != model:
            from parakeet_mlx import from_pretrained

            _model = from_pretrained(model)
            _model_path = model
        return _model


def transcribe(wav_path: str, model: str = DEFAULT_MODEL) -> str:
    """Transkribiert eine WAV-Datei und gibt den reinen Text zurück.

    `model` ist ein lokaler Modellordner (config.json + model.safetensors) oder eine
    Hugging-Face-Repo-ID. Die Sprache erkennt Parakeet selbst.
    """
    import mlx.core as mx
    from parakeet_mlx.audio import get_logmel

    audio = _load_audio(wav_path)
    m = _get_model(model)
    if len(audio) < m.preprocessor_config.hop_length:
        return ""
    mel = get_logmel(mx.array(audio), m.preprocessor_config)
    return m.generate(mel)[0].text.strip()
