"""Obergrenze für den Puffer-Cache von MLX.

MLX hebt freigegebene GPU-Puffer zur Wiederverwendung auf, standardmäßig fast unbegrenzt. Jede
Spracherkennung mit anderer Länge legt andere Puffergrößen an; mit dem Live-Text (alle 0,7 s eine
Erkennung) wuchs der Cache so in einem Diktat auf über 6 GB. Gemessen 2026-12-20: mit 512 MB
Grenze gleich schnell (Parakeet und E4B), die App braucht statt ~14 GB Spitze ~7 GB.
"""

from __future__ import annotations

CACHE_LIMIT_BYTES = 512 * 1024**2
_done = False


def limit_cache() -> None:
    """Einmal pro Prozess, vor dem ersten Laden eines Modells."""
    global _done
    if _done:
        return
    _done = True
    try:
        import mlx.core as mx

        mx.set_cache_limit(CACHE_LIMIT_BYTES)
    except Exception as exc:  # ohne Grenze läuft alles, nur mit mehr Speicher
        print(f"[voxprompt] MLX-Cache-Grenze nicht gesetzt: {exc}", flush=True)
