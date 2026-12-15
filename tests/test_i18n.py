"""Oberfläche auf Deutsch/Englisch: folgt der Diktatsprache (Menü DE/EN)."""

from __future__ import annotations

import re
import string
from pathlib import Path

import pytest

from voxprompt import app as app_mod
from voxprompt import i18n, notch, updates
from voxprompt.modes import Mode

SRC = Path(__file__).resolve().parents[1] / "src" / "voxprompt"


def _fields(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_jeder_text_gibt_es_auf_deutsch_und_englisch_mit_gleichen_platzhaltern() -> None:
    for key, entry in i18n.TEXTS.items():
        assert set(entry) == {"de", "en"}, key
        assert entry["de"].strip() and entry["en"].strip(), key
        assert _fields(entry["de"]) == _fields(entry["en"]), key


def test_jeder_schluessel_im_code_existiert() -> None:
    """Tippfehler in Schlüsseln fallen hier auf, nicht erst in der Oberfläche."""
    code = (SRC / "app.py").read_text()
    used = set(re.findall(r'_t\(\s*"([a-z_.]+)"', code))
    used |= set(re.findall(r'"((?:island|result|mode|login|models|update)\.[a-z_.]+)"', code))
    assert used, "keine Schlüssel gefunden?"
    assert used <= set(i18n.TEXTS), used - set(i18n.TEXTS)


def test_unbekannte_sprache_faellt_auf_deutsch_zurueck() -> None:
    assert i18n.t("fr", "models.ready.title") == "Modelle bereit"
    assert i18n.t("en", "update.current.msg", version="1.0") == "voxprompt 1.0 is up to date."


@pytest.fixture
def vox(monkeypatch):
    def make(language: str = "de"):
        monkeypatch.setattr(app_mod, "_load_config", lambda: {
            "llm": {"llm_backend": "endpoint"},
            "transcription": {"primary_language": language},
            "updates": {"repo": "o/r", "check_on_start": False},
        })
        monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
        monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
        monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)
        return app_mod.VoxPromptApp()
    return make


def _notes(v) -> list[tuple[str, str]]:
    out = []
    while not v._notifications.empty():
        out.append(v._notifications.get())
    return out


def test_menue_wechselt_mit_der_sprache(vox) -> None:
    v = vox("de")
    assert (v._login_item.title, v._quit_item.title, v._update_item.title) == (
        "Beim Anmelden starten", "Beenden", "Auf Updates prüfen …")
    v._set_language("en")
    v._refresh_ui(None)
    assert (v._login_item.title, v._licenses_item.title, v._quit_item.title,
            v._update_item.title) == ("Start at Login", "Licenses …", "Quit",
                                      "Check for Updates …")
    # die Menüeinträge DE/EN selbst bleiben gleich
    assert [item.title for item in v._language_items.values()] == ["DE", "EN"]


def test_englisch_von_anfang_an(vox) -> None:
    assert vox("en")._quit_item.title == "Quit"


def test_meldungen_in_der_aktuellen_sprache(vox, monkeypatch, tmp_path) -> None:
    v = vox("de")
    v._set_language("en")
    assert _notes(v)[-1] == ("Language", "English – dictation and interface")

    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "hello there")
    monkeypatch.setattr(app_mod.modes, "process", lambda *a, **k: "Hello there.")
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    v._process(str(wav), Mode.CLEANUP, "en")
    assert _notes(v)[-1][0] == "Text ready – paste with ⌘V"
    state = v._island_model.state(app_mod.time.monotonic(), recording=False)
    assert state.title == "Text ready"


def test_notch_aufnahme_titel_auf_englisch(vox, monkeypatch, _keine_notch_fenster) -> None:
    import types

    v = vox("en")
    monkeypatch.setattr(v, "_recorder", types.SimpleNamespace(
        is_recording=True, recording_seconds=1.0))
    v._refresh_ui(None)
    state = _keine_notch_fenster.instances[-1].states[-1]
    assert (state.kind, state.title) == ("recording", "Recording")


@pytest.mark.parametrize("status, detail, title_de, title_en", [
    ("current", "", "Kein Update", "No Update"),
    ("no_release", "", "Noch keine Version veröffentlicht", "No Release Published Yet"),
    ("offline", "ConnectError", "Update-Prüfung nicht möglich", "Couldn't Check for Updates"),
    ("error", "HTTP 403", "Update-Prüfung nicht möglich", "Couldn't Check for Updates"),
])
def test_update_knopf_meldet_ehrlich(vox, monkeypatch, status, detail, title_de, title_en) -> None:
    monkeypatch.setattr(updates, "check", lambda repo, **kw: updates.CheckResult(status, detail=detail))
    for lang, title in (("de", title_de), ("en", title_en)):
        v = vox(lang)
        _notes(v)
        v._check_updates(notify_if_current=True)
        notes = _notes(v)
        assert notes[-1][0] == title
        if status in ("offline", "error"):
            assert "aktuell" not in notes[-1][1] and "up to date" not in notes[-1][1]
        if status == "error":
            assert "HTTP 403" in notes[-1][1]


@pytest.mark.parametrize("kind, note, menu", [
    ("download", ("Update Available", "voxprompt 0.3.0 is available – download it from the menu."),
     "⬆︎ Download Update 0.3.0"),
    ("source", ("New Version in the Source Code",
                "voxprompt 0.3.0 is available – rebuild with git pull and scripts/build_app.sh."),
     "⬆︎ View Version 0.3.0"),
])
def test_update_gefunden_aendert_menue(vox, monkeypatch, kind, note, menu) -> None:
    info = updates.UpdateInfo(version="0.3.0", tag="v0.3.0", url="https://x", kind=kind)
    monkeypatch.setattr(updates, "check", lambda repo, **kw: updates.CheckResult("update", info))
    v = vox("en")
    _notes(v)
    v._check_updates(notify_if_current=False)
    assert _notes(v)[-1] == note
    v._sync_update_item()
    assert v._update_item.title == menu


def test_feed_aus_config_hat_vorrang(vox, monkeypatch) -> None:
    seen = {}

    def fake(repo, **kw):
        seen.update(repo=repo, **kw)
        return updates.CheckResult("current")

    monkeypatch.setattr(updates, "check", fake)
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint"},
        "updates": {"repo": "", "feed_url": "https://voxprompt.example/latest.json",
                    "check_on_start": False},
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    v = app_mod.VoxPromptApp()
    assert v._update_item is not None  # Menüpunkt auch ohne Repo
    v._check_updates(notify_if_current=True)
    assert seen == {"repo": "", "feed_url": "https://voxprompt.example/latest.json"}


def test_ohne_update_quelle_kein_menuepunkt(monkeypatch) -> None:
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint"}, "updates": {"repo": "", "feed_url": ""},
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    assert app_mod.VoxPromptApp()._update_item is None


def test_hintergrund_pruefung_bleibt_still(vox, monkeypatch) -> None:
    monkeypatch.setattr(updates, "check", lambda repo, **kw: updates.CheckResult("offline"))
    v = vox("de")
    _notes(v)
    v._check_updates(notify_if_current=False)
    assert _notes(v) == []


def test_notch_modell_nimmt_titel_an() -> None:
    m = notch.IslandModel()
    assert m.state(0.0, recording=True, rec_title="Recording").title == "Recording"
    assert notch.IslandModel().state(0.0, recording=True).title == "Aufnahme"
