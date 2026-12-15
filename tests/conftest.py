"""Gemeinsame Test-Vorbereitung.

Jeder Test bekommt einen eigenen, leeren Modellordner (nie den echten unter
~/Library/Application Support) und einen leeren Hugging-Face-Cache. Darin liegt ein
als installiert markiertes Whisper, damit App-Tests transkribieren können.
Die Notch-Anzeige wird durch eine Attrappe ersetzt (keine echten Fenster).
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


class FakeIsland:
    """Ersetzt die Notch-Anzeige in Tests: merkt sich die Zustände, öffnet kein Fenster."""

    instances: list["FakeIsland"] = []

    def __init__(self, icon_paths) -> None:  # noqa: ANN001
        self.icon_paths = icon_paths
        self.states = []
        FakeIsland.instances.append(self)

    def render(self, state) -> None:  # noqa: ANN001
        self.states.append(state)


@pytest.fixture(autouse=True)
def _keine_notch_fenster(monkeypatch):
    from voxprompt import notch

    FakeIsland.instances = []
    monkeypatch.setattr(notch, "NotchIsland", FakeIsland)
    return FakeIsland


@pytest.fixture(autouse=True)
def _keine_persoenliche_config(tmp_path_factory, monkeypatch):
    """Tests lesen nie die echte persönliche Config unter ~/Library/Application Support."""
    from voxprompt import app as app_mod

    path = tmp_path_factory.mktemp("persoenlich") / "config.toml"
    monkeypatch.setattr(app_mod, "USER_CONFIG", str(path))
    monkeypatch.setattr(app_mod, "_user_config_error", None)
    return path
