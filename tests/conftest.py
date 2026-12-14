"""Gemeinsame Test-Vorbereitung.

Jeder Test bekommt einen eigenen, leeren Modellordner (nie den echten unter
~/Library/Application Support) und einen leeren Hugging-Face-Cache. Darin liegt ein
als installiert markiertes Whisper, damit App-Tests transkribieren können.
"""

from __future__ import annotations

import pytest

from voxprompt import models


@pytest.fixture(autouse=True)
def _eigener_modellordner(tmp_path_factory, monkeypatch):
    root = tmp_path_factory.mktemp("modelle")
    monkeypatch.setattr(models, "MODELS_DIR", str(root / "Modelle"))
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(root / "hf-cache"))
    whisper = root / "Modelle" / models.DEFAULT_WHISPER.replace("/", "--") / "test"
    whisper.mkdir(parents=True)
    (whisper / models._MARKER).write_text("{}")
    return root
