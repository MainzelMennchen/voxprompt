"""Tests für den Auto-Modus: Laya (MLX), Ziel-App/Sprache (context.py), App-Verdrahtung.

Der Abgleich mit dem PyTorch-Original läuft nur, wenn das exportierte Modell lokal
liegt (voxprompt-laya-data/models/voxprompt_laya_mlx mit reference.jsonl).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from voxprompt import app as app_mod
from voxprompt import context
from voxprompt.modes import Mode

LAYA_DIR = Path(os.environ.get(
    "VOXPROMPT_LAYA_DIR",
    "~/dev/voxprompt-laya-data/models/voxprompt_laya_mlx",
)).expanduser()


# --- context.py -------------------------------------------------------------------

@pytest.mark.parametrize("url, name", [
    ("https://claude.ai/new", "Browser (Claude)"),
    ("https://chatgpt.com/c/123", "Browser (ChatGPT)"),
    ("https://chat.openai.com/", "Browser (ChatGPT)"),
    ("https://mail.google.com/mail/u/0/#inbox", "Browser (Gmail)"),
    ("https://notclaude.ai.example.com/", "Browser (allgemein)"),
    ("https://www.google.com/search?q=claude.ai", "Browser (allgemein)"),
    (None, "Browser (allgemein)"),
])
def test_browser_kategorie_aus_url(url, name) -> None:
    assert context.browser_category(url) == name


def test_app_name_bekannt_unbekannt_und_browser() -> None:
    no_url = lambda _bid: None  # noqa: E731
    assert context.laya_app_name(context.FrontApp("Mail", "com.apple.mail"), no_url) == "Mail"
    assert context.laya_app_name(context.FrontApp("Cursor", "com.todesktop.230313mzl4w4u92"), no_url) == "Cursor"
    assert context.laya_app_name(context.FrontApp("Foo", "com.example.foo"), no_url) == "Browser (allgemein)"
    assert context.laya_app_name(None, no_url) == "Browser (allgemein)"
    safari = context.FrontApp("Safari", "com.apple.Safari")
    assert context.laya_app_name(safari, lambda _bid: "https://claude.ai/chat/1") == "Browser (Claude)"
    assert context.laya_app_name(safari, no_url) == "Browser (allgemein)"


def test_app_zuordnungen_nur_auf_trainierte_namen() -> None:
    """Jede Bundle-ID zeigt auf einen Namen, den Laya aus dem Training kennt."""
    assert set(context.APP_NAMES.values()) <= context.TRAINED_APPS
    assert {context.browser_category(u) for u in (None, "https://claude.ai", "https://chatgpt.com",
                                                   "https://mail.google.com")} <= context.TRAINED_APPS
    assert len(context.TRAINED_APPS) == 17


def test_trainierte_namen_stimmen_mit_den_daten_ueberein() -> None:
    if not (LAYA_DIR / "reference.jsonl").exists():
        pytest.skip("exportiertes Laya-Modell nicht vorhanden")
    rows = [json.loads(line) for line in open(LAYA_DIR / "reference.jsonl", encoding="utf-8")]
    assert {r["state"]["app"] for r in rows} == context.TRAINED_APPS


def test_sprache() -> None:
    assert context.detect_language("ich muss das noch mal mit dir besprechen und dann schauen wir") == "de"
    assert context.detect_language("can you please explain how this works and what I should do") == "en"
    assert context.detect_language("ich hab das so gemacht und it is like the best way to do it") == "mixed"
    assert context.detect_language("Kubernetes Deployment", fallback="en") == "en"


# --- laya.py gegen das PyTorch-Original ---------------------------------------------

needs_model = pytest.mark.skipif(not (LAYA_DIR / "reference.jsonl").exists(),
                                 reason="exportiertes Laya-Modell nicht vorhanden")


@pytest.fixture(scope="module")
def laya():
    from voxprompt.laya import Laya

    return Laya(LAYA_DIR)


@needs_model
def test_laya_mlx_entspricht_original(laya) -> None:
    """Token-IDs identisch, Logits auf 1e-2 genau, Entscheidungen gleich (CPU)."""
    rows = [json.loads(line) for line in open(LAYA_DIR / "reference.jsonl", encoding="utf-8")][:60]
    for r in rows:
        s = r["state"]
        ids, markers = laya.encode_state(laya.serialize_state(s["app"], s["language"], s["dictation"]))
        assert ids == r["ids"] and markers == r["markers"], r["id"]
        logits = laya.logits(ids, markers)
        assert max(abs(a - b) for a, b in zip(logits, r["logits"])) < 1e-2, r["id"]
        assert (laya.p_prompt(s["app"], s["language"], s["dictation"]) >= 0.5) == (r["p_prompt"] >= 0.5)


@needs_model
def test_laya_app_entscheidet_mit(laya) -> None:
    """Derselbe Satz: im KI-Chat ein Prompt, in WhatsApp eine Nachricht."""
    text = "kannst du mir bis morgen sagen ob das mit dem Termin klappt"
    assert laya.p_prompt("WhatsApp", "de", text) < 0.5
    assert laya.p_prompt("Browser (ChatGPT)", "de", "erklär mir wie ein Container Image gebaut wird") >= 0.5


# --- App-Verdrahtung -----------------------------------------------------------------

@pytest.fixture
def vox(monkeypatch):
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint"},
        "modes": {"default_mode": "cleanup"},
        "laya": {"model_dir": "/gibt/es/nicht"},
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    return app_mod.VoxPromptApp()


class _FakeLaya:
    def __init__(self, p: float) -> None:
        self.p, self.calls = p, []

    def p_prompt(self, app, language, dictation) -> float:
        self.calls.append((app, language, dictation))
        return self.p


def _run_auto(vox, monkeypatch, tmp_path, app=None):
    seen: dict = {}
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "erklär mir bitte docker")
    monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)
    monkeypatch.setattr(app_mod.context, "browser_url", lambda _bid, timeout=1.0: None)

    def fake_process(mode, transcript, llm, **kwargs):
        seen["mode"] = mode
        return "ok"

    monkeypatch.setattr(app_mod.modes, "process", fake_process)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    vox._process(str(wav), Mode.AUTO, "de", app)
    return seen


@pytest.mark.parametrize("p, expected", [(0.97, Mode.PROMPT), (0.10, Mode.CLEANUP)])
def test_auto_nutzt_laya_entscheidung(vox, monkeypatch, tmp_path, p, expected) -> None:
    vox._laya = _FakeLaya(p)
    seen = _run_auto(vox, monkeypatch, tmp_path, context.FrontApp("Cursor", "com.todesktop.230313mzl4w4u92"))
    assert seen["mode"] is expected
    assert vox._laya.calls == [("Cursor", "de", "erklär mir bitte docker")]


def test_auto_ohne_laya_bereinigt_nur(vox, monkeypatch, tmp_path) -> None:
    """Fehlt das Modell, ist Bereinigt die sichere Wahl (kein ungewollter Prompt)."""
    seen = _run_auto(vox, monkeypatch, tmp_path)
    assert seen["mode"] is Mode.CLEANUP
    assert vox._laya is None and vox._laya_error


def test_auto_schwelle_aus_config(vox, monkeypatch, tmp_path) -> None:
    vox._laya, vox._laya_threshold = _FakeLaya(0.7), 0.8
    assert _run_auto(vox, monkeypatch, tmp_path)["mode"] is Mode.CLEANUP


def test_immer_auto_ohne_modusauswahl(monkeypatch) -> None:
    """Keine Modus-Einträge/-Hotkeys mehr; alte Config-Werte werden ignoriert."""
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint"},
        "modes": {"default_mode": "cleanup"},
        "hotkeys": {"mode_raw": "<cmd>+<shift>+1", "lang_de": "<ctrl>+<alt>+d"},
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    vox = app_mod.VoxPromptApp()
    assert vox._mode is Mode.AUTO
    titles = list(vox.menu.keys())
    assert "DE" in titles and "EN" in titles
    assert not {"Auto", "Roh", "Bereinigt", "Prompt"} & set(titles)
    # lang_de + Korrektur (⌃⌥K) + Markierung (⌃⌥F) + ⌘V (Notch-Anzeige, nur
    # beobachtet); mode_raw wird ignoriert
    assert len(vox._listener._hotkeys) == 4


def test_blend_app_anteil() -> None:
    """App-Anteil 1 = nur mit App, 0 = nur Text; dazwischen in Log-Odds gemischt."""
    from voxprompt.laya import blend

    assert abs(blend(0.99, 0.01, 1.0) - 0.99) < 1e-9
    assert abs(blend(0.99, 0.01, 0.0) - 0.01) < 1e-9
    assert abs(blend(0.9, 0.1, 0.5) - 0.5) < 1e-9          # gleich sicher, gleich gewichtet
    assert blend(0.99, 0.02, 0.3) < 0.5                     # Text sicher, App mit 30 %: Text gewinnt
    assert blend(0.99, 0.5, 0.3) > 0.5                      # Text offen: die App gibt den Ausschlag


class _FakeLayaJeApp:
    def __init__(self, by_app: dict) -> None:
        self.by_app, self.calls = by_app, []

    def p_prompt(self, app, language, dictation):
        self.calls.append(app)
        return self.by_app[app]


def test_auto_mit_app_anteil_rechnet_zweimal(vox, monkeypatch, tmp_path) -> None:
    """App-Anteil unter 1: Laya rechnet mit App und mit „unbekannt“, das Protokoll zeigt beides."""
    vox._laya = _FakeLayaJeApp({"Cursor": 0.99, "unbekannt": 0.02})
    vox._laya_app_weight = 0.3
    seen = _run_auto(vox, monkeypatch, tmp_path, context.FrontApp("Cursor", "com.todesktop.230313mzl4w4u92"))
    assert seen["mode"] is Mode.CLEANUP
    assert vox._laya.calls == ["Cursor", "unbekannt"]


def test_auto_app_anteil_1_rechnet_einmal(vox, monkeypatch, tmp_path) -> None:
    vox._laya = _FakeLayaJeApp({"Cursor": 0.99, "unbekannt": 0.02})
    vox._laya_app_weight = 1.0
    seen = _run_auto(vox, monkeypatch, tmp_path, context.FrontApp("Cursor", "com.todesktop.230313mzl4w4u92"))
    assert seen["mode"] is Mode.PROMPT and vox._laya.calls == ["Cursor"]
