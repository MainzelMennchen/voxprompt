"""Menüleiste: drei monochrome Template-Symbole statt Emojis."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from voxprompt import app as app_mod

ASSETS = Path(__file__).resolve().parents[1] / "assets"


@pytest.mark.parametrize("name", app_mod.ICON_FILES.values())
def test_icons_vorhanden_monochrom_und_retina(name) -> None:
    img = Image.open(ASSETS / name)
    sizes = []
    for i in range(img.n_frames):
        img.seek(i)
        frame = img.convert("RGBA")
        sizes.append(frame.size)
        # Template-Bild: nur Schwarz + Alpha (macOS färbt selbst um)
        assert {px[:3] for px in frame.getdata() if px[3]} <= {(0, 0, 0)}
        # geglättete Kanten: es gibt halbtransparente Pixel
        assert any(0 < px[3] < 255 for px in frame.getdata())
    # 1x und 2x (Retina) in einer Datei, passend zu rumps' 20 x 20 Punkt
    assert sorted(sizes) == [(20, 20), (40, 40)]


def _margins(alpha: Image.Image) -> tuple[float, float, float, float]:
    """Ränder (oben, unten, links, rechts) mit Teilpixeln: Kanten über die Deckkraft."""
    w, h = alpha.size
    px = alpha.load()
    rows = [sum(px[x, y] for x in range(w)) / 255 for y in range(h)]
    cols = [sum(px[x, y] for y in range(h)) / 255 for x in range(w)]

    def edges(v: list[float]) -> tuple[float, float]:
        # erste/letzte belegte Zeile, anteilig nach Deckkraft der Randzeile
        m = max(v)
        inner = [i for i, x in enumerate(v) if x > 0.02 * m]
        first, last = inner[0], inner[-1]
        return first + 1 - min(1, v[first] / m * 4), len(v) - 1 - last + 1 - min(1, v[last] / m * 4)

    top, bottom = edges(rows)
    left, right = edges(cols)
    return top, bottom, left, right


@pytest.mark.parametrize("name", app_mod.ICON_FILES.values())
def test_icons_sitzen_mittig(name) -> None:
    """Das Glyph sitzt mittig im Bild, sonst steht es in der Menüleiste schief.

    macOS zentriert das Bild, nicht das Glyph darin; das Mikrofon stand früher 1 pt zu hoch.
    """
    img = Image.open(ASSETS / name)
    for i in range(img.n_frames):
        img.seek(i)
        frame = img.convert("RGBA")
        top, bottom, left, right = _margins(frame.getchannel("A"))
        tol = frame.width / 20  # höchstens 1 Pixel bei 20 px (0,5 pt)
        assert abs(top - bottom) <= tol, (name, frame.size, top, bottom)
        assert abs(left - right) <= tol, (name, frame.size, left, right)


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
    (False, False, "menubar_template.tiff"),
    (True, False, "menubar_recording_template.tiff"),
    (False, True, "menubar_thinking_template.tiff"),
])
def test_zustand_zeigt_passendes_symbol(vox, monkeypatch, recording, processing, expected) -> None:
    monkeypatch.setattr(type(vox._recorder), "is_recording", property(lambda _s: recording))
    if processing:
        vox._begin_processing()
    vox._refresh_ui(None)
    assert Path(vox.icon).name == expected
    assert vox.title in ("", None)
