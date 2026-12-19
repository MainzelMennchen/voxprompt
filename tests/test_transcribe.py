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
