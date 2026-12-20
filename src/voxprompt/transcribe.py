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


def _load_parakeet(model: str):
    """Lädt Parakeet aus einem Modellordner (config.json + model.safetensors).

    Nachgebaut statt `parakeet_mlx.from_pretrained`: das öffnet die config.json ohne
    Kodierung, und die aus dem Finder gestartete App läuft mit ASCII als Standard. Die
    Config enthält Sonderzeichen im Vokabular -> UnicodeDecodeError. Hier explizit UTF-8.
    Eine Hugging-Face-Repo-ID wird erst in den HF-Cache geladen (nur Entwicklung).
    """
    import json
    import os

    import mlx.core as mx
    from mlx.utils import tree_flatten, tree_unflatten
    from parakeet_mlx.utils import from_config

    from voxprompt import mlxmem

    mlxmem.limit_cache()

    if os.path.isdir(model):
        config_path = os.path.join(model, "config.json")
        weights = os.path.join(model, "model.safetensors")
    else:
        from huggingface_hub import hf_hub_download

        config_path = hf_hub_download(model, "config.json")
        weights = hf_hub_download(model, "model.safetensors")
    with open(config_path, encoding="utf-8") as f:
        config = json.load(f)
    m = from_config(config)
    m.load_weights(weights)
    params = [(k, v.astype(mx.bfloat16)) for k, v in tree_flatten(m.parameters())]
    m.update(tree_unflatten(params))
    # Gleich auswerten: MLX bindet noch nicht berechnete Arrays an den Thread, der sie angelegt
    # hat. Der Live-Text erkennt in einem anderen Thread als das Diktat („no Stream(gpu, 0)“).
    mx.eval(m.parameters())
    return m


def _get_model(model: str):
    global _model, _model_path
    with _lock:
        if _model is None or _model_path != model:
            _model = _load_parakeet(model)
            _model_path = model
        return _model


_boost_cache: tuple | None = None   # (Modell, Fachwörter, PhraseBoost)


def _boost_for(m, terms: list[str]):
    global _boost_cache
    from voxprompt.phrase_boost import PhraseBoost

    key = tuple(terms)
    if _boost_cache is None or _boost_cache[0] is not m or _boost_cache[1] != key:
        _boost_cache = (m, key, PhraseBoost(list(terms), m.vocabulary))
    return _boost_cache[2]


def transcribe(wav_path: str, model: str = DEFAULT_MODEL, terms: list[str] | None = None) -> str:
    """Transkribiert eine WAV-Datei und gibt den reinen Text zurück.

    `model` ist ein lokaler Modellordner (config.json + model.safetensors) oder eine
    Hugging-Face-Repo-ID. Die Sprache erkennt Parakeet selbst. `terms`: Fachwörter, die
    Parakeet lieber zu Ende schreibt (phrase_boost.py); nur bei TDT-Modellen.
    """
    return transcribe_array(_load_audio(wav_path), model=model, terms=terms)


def transcribe_array(audio: np.ndarray, model: str = DEFAULT_MODEL, terms: list[str] | None = None) -> str:
    """Wie transcribe(), aber für ein float32-mono-Array mit 16 kHz (Live-Text)."""
    import mlx.core as mx
    from parakeet_mlx.audio import get_logmel

    m = _get_model(model)
    if len(audio) < m.preprocessor_config.hop_length:
        return ""
    mel = get_logmel(mx.array(audio), m.preprocessor_config)
    if terms:
        from parakeet_mlx.alignment import sentences_to_result, tokens_to_sentences
        from parakeet_mlx.parakeet import DecodingConfig, ParakeetTDT

        from voxprompt.phrase_boost import decode_greedy_boosted

        boost = _boost_for(m, terms) if isinstance(m, ParakeetTDT) else None
        if boost:
            features, lengths = m.encoder(mx.expand_dims(mel, 0) if mel.ndim == 2 else mel)
            mx.eval(features, lengths)
            tokens = decode_greedy_boosted(m, features[0:1], int(lengths[0]), boost)
            result = sentences_to_result(tokens_to_sentences(tokens, DecodingConfig().sentence))
            return result.text.strip()
    return m.generate(mel)[0].text.strip()
