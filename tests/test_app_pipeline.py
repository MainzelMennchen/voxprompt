"""Tests für die App-Verdrahtung der Pipeline (Hardening gegen hängende Aufnahmen).

Treibt `_process` direkt mit gefälschten Stufen — ohne echtes Mikrofon, Whisper
oder LLM. Deckt die Punkte ab, die im Betrieb zu "Aufnahme-Icon kam, aber nichts
passierte" bzw. zu Ressourcen-Lecks geführt haben.
"""

from __future__ import annotations

import os

import pytest

from voxprompt import app as app_mod
from voxprompt.modes import Mode


@pytest.fixture
def vox(monkeypatch, tmp_path):
    """Eine App-Instanz mit neutraler Config und ohne echte Modelle/Server."""
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint", "cleanup_reasoning_effort": "low",
                "cleanup_model": "test-cleanup", "prompt_model": "test-prompt"},
        "audio": {"max_recording_seconds": 5},
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    return app_mod.VoxPromptApp()


def _wav(tmp_path) -> str:
    path = tmp_path / "aufnahme.wav"
    path.write_bytes(b"nicht wirklich audio")
    return str(path)


def test_process_raeumt_temp_wav_weg(vox, monkeypatch, tmp_path) -> None:
    """Die temporäre WAV wird nach der Verarbeitung gelöscht (sonst füllt sich TMPDIR)."""
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "ein satz zum testen")
    monkeypatch.setattr(app_mod.modes, "process", lambda *a, **k: "Ein Satz zum Testen.")
    monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)

    path = _wav(tmp_path)
    vox._process(path, Mode.CLEANUP, "de")
    assert not os.path.exists(path)


def test_process_raeumt_temp_wav_auch_bei_stille_weg(vox, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: False)
    path = _wav(tmp_path)
    vox._process(path, Mode.CLEANUP, "de")
    assert not os.path.exists(path)


def test_cleanup_bekommt_reasoning_effort(vox, monkeypatch, tmp_path) -> None:
    """Der Bereinigen-Modus reicht reasoning_effort durch (Denkzeit-Bremse)."""
    seen: dict = {}
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "ein satz zum testen")
    monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)

    def fake_process(mode, transcript, llm, **kwargs):
        seen.update(kwargs, mode=mode)
        return "Ein Satz zum Testen."

    monkeypatch.setattr(app_mod.modes, "process", fake_process)
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert seen["request_overrides"] == {"reasoning_effort": "low"}
    assert seen["model_override"] == "test-cleanup"
    # Nicht konfigurierte Parameter werden GAR NICHT mitgeschickt — dann gilt der
    # Server- bzw. Client-Default. Die Fixture setzt keine prompt_*-Felder.
    vox._process(_wav(tmp_path), Mode.PROMPT, "de")
    assert seen["request_overrides"] is None
    assert seen["model_override"] == "test-prompt"


def test_prompt_overrides_nur_was_konfiguriert_ist(monkeypatch, tmp_path) -> None:
    """Gesetzte prompt_*-Felder landen als Request-Parameter, fehlende nicht."""
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint", "prompt_temperature": 0.2,
                "prompt_timeout_seconds": 90},  # kein max_tokens, kein effort
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    vox = app_mod.VoxPromptApp()
    assert vox._mode_request_overrides[Mode.PROMPT] == {"temperature": 0.2, "timeout": 90}
    assert Mode.CLEANUP not in vox._mode_request_overrides


def test_process_nutzt_uebergebenen_modus_nicht_den_aktuellen(vox, monkeypatch, tmp_path) -> None:
    """Ein Moduswechsel während der Verarbeitung darf das laufende Diktat nicht kapern."""
    seen: dict = {}
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "ein satz zum testen")
    monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)
    def fake_process(mode, transcript, llm, **kwargs):
        seen["mode"] = mode
        seen["language"] = kwargs.get("language")
        return transcript

    monkeypatch.setattr(app_mod.modes, "process", fake_process)

    vox._mode, vox._language = Mode.PROMPT, "en"  # Nutzer hat inzwischen umgeschaltet
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert seen["mode"] is Mode.CLEANUP
    assert seen["language"] == "de"


def test_processing_zaehler_ueberlebt_parallele_diktate(vox, monkeypatch, tmp_path) -> None:
    """Zwei überlappende Diktate: das Icon geht erst auf idle, wenn beide fertig sind."""
    assert vox._processing is False
    vox._begin_processing()
    vox._begin_processing()
    assert vox._processing is True
    vox._end_processing()
    assert vox._processing is True  # zweites läuft noch
    vox._end_processing()
    assert vox._processing is False
    vox._end_processing()  # nie unter null
    assert vox._processing is False


def test_haenger_watchdog_beendet_zu_lange_aufnahme(vox, monkeypatch) -> None:
    """Überschreitet die Aufnahme die Maximaldauer, wird sie beendet (verlorenes Release)."""
    stopped: list[str] = []
    monkeypatch.setattr(vox, "_stop_recording", lambda: stopped.append("stop"))
    monkeypatch.setattr(type(vox._recorder), "recording_seconds", property(lambda _s: 99.0))

    vox._check_stuck_recording()
    for _ in range(200):
        if stopped:
            break
        import time

        time.sleep(0.01)
    assert stopped == ["stop"]


def test_haenger_watchdog_laesst_normale_aufnahme_laufen(vox, monkeypatch) -> None:
    stopped: list[str] = []
    monkeypatch.setattr(vox, "_stop_recording", lambda: stopped.append("stop"))
    monkeypatch.setattr(type(vox._recorder), "recording_seconds", property(lambda _s: 1.0))
    vox._check_stuck_recording()
    assert stopped == []
