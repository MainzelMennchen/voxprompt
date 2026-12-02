"""Menüleiste: drei monochrome Template-Symbole statt Emojis."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from voxprompt import app as app_mod

ASSETS = Path(__file__).resolve().parents[1] / "assets"


@pytest.mark.parametrize("name", app_mod.ICON_FILES.values())
def test_icons_vorhanden_und_monochrom(name) -> None:
    for file in (name, name.replace(".png", "@2x.png")):
        img = Image.open(ASSETS / file).convert("RGBA")
        assert img.size in ((22, 22), (44, 44))
        # Template-Bild: nur Schwarz + Alpha (macOS färbt selbst um)
        assert {px[:3] for px in img.getdata() if px[3]} <= {(0, 0, 0)}


@pytest.fixture
def vox(monkeypatch):
    monkeypatch.setattr(app_mod, "_load_config", lambda: {"llm": {"llm_backend": "endpoint"}})
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    v = app_mod.VoxPromptApp()
    for name in ("_sync_language_menu", "_sync_update_item", "_drain_notifications",
                 "_check_stuck_recording"):
        monkeypatch.setattr(v, name, lambda: None)
    return v


@pytest.mark.parametrize("recording, processing, expected", [
    (False, False, "menubar_template.png"),
    (True, False, "menubar_recording_template.png"),
    (False, True, "menubar_thinking_template.png"),
])
def test_zustand_zeigt_passendes_symbol(vox, monkeypatch, recording, processing, expected) -> None:
    monkeypatch.setattr(type(vox._recorder), "is_recording", property(lambda _s: recording))
    if processing:
        vox._begin_processing()
    vox._refresh_ui(None)
    assert Path(vox.icon).name == expected
    assert vox.title in ("", None)
