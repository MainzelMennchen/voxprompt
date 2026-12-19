"""Tests für den Plausibilitäts-Guard der Spracherkennung."""

from __future__ import annotations

import pytest

from voxprompt.transcribe import looks_like_hallucination


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        ".",
        "danke danke danke danke",
        "ja ja ja ja ja ja ja ja",
        "La la la la la la la la la la la la",
        # Parakeet springt bei Genuschel gelegentlich in eine fremde Schrift
        "Ла ла.",
        "Привет, как дела?",
    ],
)
def test_geistertext_wird_erkannt(text: str) -> None:
    assert looks_like_hallucination(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Ich muss das noch deployen und dann einen commit machen.",
        "Vielen Dank, dass du dir die Pull Request angeschaut hast.",
        "Bau mir ein Python-Skript, das Fotos nach Datum sortiert.",
        # Kurze Chat-Antworten sind echte Diktate (Parakeet erfindet sie nicht bei Stille)
        "Vielen Dank.",
        "Okay.",
        "Thank you.",
        "Größe ändern, Übergröße prüfen.",
        "Café résumé naïve",
    ],
)
def test_echter_text_bleibt(text: str) -> None:
    assert looks_like_hallucination(text) is False


def test_config_wird_als_utf8_gelesen(monkeypatch, tmp_path) -> None:
    """Die Finder-App läuft mit ASCII als Standardkodierung; die Parakeet-Config hat Sonderzeichen."""
    import builtins
    import json

    import parakeet_mlx.utils

    from voxprompt import transcribe

    (tmp_path / "config.json").write_text(json.dumps({"vocab": "’ — ä"}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "model.safetensors").write_bytes(b"")
    real_open = builtins.open

    def strict_open(file, mode="r", *args, **kwargs):
        if str(file).endswith("config.json") and "b" not in mode:
            assert kwargs.get("encoding") == "utf-8", "config.json ohne encoding geöffnet"
        return real_open(file, mode, *args, **kwargs)

    class Fake:
        def load_weights(self, _path):
            pass

        def parameters(self):
            return {}

        def update(self, _params):
            pass

    seen = {}
    monkeypatch.setattr(builtins, "open", strict_open)
    monkeypatch.setattr(parakeet_mlx.utils, "from_config", lambda cfg: seen.setdefault("cfg", cfg) and Fake())
    assert isinstance(transcribe._load_parakeet(str(tmp_path)), Fake)
    assert seen["cfg"]["vocab"] == "’ — ä"
