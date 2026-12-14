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


# --- Unvollständiges Sprachmodell zur Laufzeit erkennen und nachladen ---


def _llm_scheitert(vox, monkeypatch, tmp_path):
    from voxprompt.llm import LLMError

    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "ein satz zum testen")
    clipboard: list[str] = []
    monkeypatch.setattr(app_mod.output, "to_clipboard", clipboard.append)

    def fail(*_a, **_k):
        raise LLMError("In-Process-LLM fehlgeschlagen: No safetensors found")

    monkeypatch.setattr(app_mod.modes, "process", fail)
    notes: list[str] = []
    monkeypatch.setattr(vox, "_notify", lambda title, msg: notes.append(title))
    return clipboard, notes


def test_llm_fehler_wegen_unvollstaendigem_modell_startet_download(vox, monkeypatch, tmp_path) -> None:
    clipboard, notes = _llm_scheitert(vox, monkeypatch, tmp_path)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [("Sprachmodell", "org/llm")])
    started: list[list] = []
    monkeypatch.setattr(app_mod.models, "download_models", lambda m, _cb: started.append(m))

    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert clipboard == ["ein satz zum testen"]  # Rohtext wie bisher
    assert notes[0] == "Modell unvollständig – Rohtext kopiert"
    assert "LLM nicht verfügbar – Rohtext kopiert" not in notes
    # Download-Thread läuft (bzw. lief) mit dem fehlenden Modell.
    import time
    for _ in range(50):
        if started:
            break
        time.sleep(0.01)
    assert started == [[("Sprachmodell", "org/llm")]]
    assert vox._models_ready is True  # Diktieren bleibt währenddessen möglich


def test_waehrend_download_kein_zweiter_download(vox, monkeypatch, tmp_path) -> None:
    clipboard, notes = _llm_scheitert(vox, monkeypatch, tmp_path)
    vox._downloading = True
    monkeypatch.setattr(app_mod.models, "missing_models",
                        lambda _c: pytest.fail("darf während des Downloads nicht neu prüfen"))
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert clipboard == ["ein satz zum testen"]
    assert notes[0] == "Modelle werden noch geladen – Rohtext kopiert"


def test_llm_fehler_ohne_fehlendes_modell_wie_bisher(vox, monkeypatch, tmp_path) -> None:
    clipboard, notes = _llm_scheitert(vox, monkeypatch, tmp_path)
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")  # Fixture: missing_models -> []
    assert notes[0] == "LLM nicht verfügbar – Rohtext kopiert"
    assert vox._downloading is False


# --- Download in der App: automatische Wiederholungen ---


def test_download_wird_automatisch_wiederholt(vox, monkeypatch) -> None:
    runs = iter([ConnectionError("kein Netz"), ConnectionError("hängt"), None])

    def fake_download(_m, _cb):
        exc = next(runs)
        if exc:
            raise exc

    monkeypatch.setattr(app_mod.models, "download_models", fake_download)
    waits: list[float] = []
    vox._dl_retry_wait = waits.append
    notes: list[str] = []
    monkeypatch.setattr(vox, "_notify", lambda title, msg: notes.append(title))
    monkeypatch.setattr(vox, "_get_laya", lambda: None)
    vox._models_ready, vox._downloading = False, True
    vox._download_models()
    assert waits == [app_mod.DOWNLOAD_RETRY_S] * 2
    assert notes == ["Download unterbrochen – wird fortgesetzt", "Modelle bereit"]  # nur 1x gemeldet
    assert vox._models_ready is True and vox._downloading is False and vox._dl_waiting is False


def test_download_endgueltiger_fehler_ohne_wiederholung(vox, monkeypatch) -> None:
    def fake_download(_m, _cb):
        raise app_mod.models.PermanentDownloadError("HTTP 404")

    monkeypatch.setattr(app_mod.models, "download_models", fake_download)
    vox._dl_retry_wait = lambda _s: pytest.fail("darf nicht wiederholen")
    notes: list[str] = []
    monkeypatch.setattr(vox, "_notify", lambda title, msg: notes.append(title))
    vox._models_ready, vox._downloading = False, True
    vox._download_models()
    assert notes == ["Modell-Download fehlgeschlagen"]
    assert vox._models_ready is False and vox._downloading is False


# --- Eigener Modellordner: Start und fehlendes Whisper ---


def _warte(cond) -> None:
    import time
    for _ in range(100):
        if cond():
            return
        time.sleep(0.01)


def test_start_uebernimmt_aus_hf_ohne_dialog(vox, monkeypatch) -> None:
    vox._missing_models = [("Sprachmodell", "org/llm@rev1")]
    monkeypatch.setattr(app_mod.models, "available_in_hf_cache", lambda _s: True)
    monkeypatch.setattr(app_mod.rumps, "alert", lambda *a, **k: pytest.fail("kein Dialog erwartet"))
    started: list = []
    monkeypatch.setattr(app_mod.models, "download_models", lambda m, _cb: started.append(m))
    notes: list[str] = []
    monkeypatch.setattr(vox, "_notify", lambda title, msg: notes.append(title))
    monkeypatch.setattr(vox, "_get_laya", lambda: None)
    vox._first_run_check(app_mod.rumps.Timer(lambda _t: None, 1))
    _warte(lambda: vox._models_ready)
    assert started == [[("Sprachmodell", "org/llm@rev1")]]
    assert notes[0] == "Modelle werden übernommen" and vox._models_ready is True


def test_start_mit_download_zeigt_dialog(vox, monkeypatch) -> None:
    vox._missing_models = [("Sprachmodell", "org/llm@rev1")]
    monkeypatch.setattr(app_mod.models, "available_in_hf_cache", lambda _s: False)
    alerts: list = []
    monkeypatch.setattr(app_mod.rumps, "alert", lambda **k: alerts.append(k["message"]))
    monkeypatch.setattr(app_mod.models, "download_models", lambda m, _cb: None)
    monkeypatch.setattr(vox, "_notify", lambda *a: None)
    monkeypatch.setattr(vox, "_get_laya", lambda: None)
    vox._first_run_check(app_mod.rumps.Timer(lambda _t: None, 1))
    _warte(lambda: vox._models_ready)
    assert len(alerts) == 1 and "Beim ersten Start" in alerts[0]


def test_whisper_kommt_aus_dem_eigenen_ordner(vox, monkeypatch, tmp_path) -> None:
    seen: dict = {}
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)
    monkeypatch.setattr(app_mod.modes, "process", lambda *a, **k: "ok")

    def fake_transcribe(wav, model, language):
        seen["model"] = model
        return "ein satz"

    monkeypatch.setattr(app_mod.transcribe, "transcribe", fake_transcribe)
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert seen["model"].startswith(app_mod.models.MODELS_DIR)  # Pfad, keine Repo-ID


def test_fehlendes_whisper_startet_nachladen(vox, monkeypatch, tmp_path) -> None:
    import shutil
    shutil.rmtree(app_mod.models.MODELS_DIR)  # Whisper weg (z. B. Ordner gelöscht)
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.models, "missing_models",
                        lambda _c: [("Spracherkennung", app_mod.models.DEFAULT_WHISPER)])
    started: list = []
    monkeypatch.setattr(app_mod.models, "download_models", lambda m, _cb: started.append(m))
    notes: list[str] = []
    monkeypatch.setattr(vox, "_notify", lambda title, msg: notes.append(title))
    monkeypatch.setattr(vox, "_get_laya", lambda: None)
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    _warte(lambda: started)
    assert notes[0] == "Modell unvollständig – nichts transkribiert"
    assert started == [[("Spracherkennung", app_mod.models.DEFAULT_WHISPER)]]


def test_ladefehler_bei_installiertem_modell_prueft_und_repariert(vox, monkeypatch, tmp_path) -> None:
    """Gilt alles als installiert, lädt aber nicht: einmal nachprüfen, Kaputtes neu holen."""
    clipboard, notes = _llm_scheitert(vox, monkeypatch, tmp_path)
    state = {"kaputt": False}
    checked: list[str] = []

    def verify(spec):
        checked.append(spec)
        state["kaputt"] = True
        return ["model.safetensors"]

    monkeypatch.setattr(app_mod.models, "verify_installed", verify)
    monkeypatch.setattr(app_mod.models, "missing_models",
                        lambda _c: [("Sprachmodell", "org/llm@rev1")] if state["kaputt"] else [])
    started: list = []
    monkeypatch.setattr(app_mod.models, "download_models", lambda m, _cb: started.append(m))
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    _warte(lambda: started)
    assert checked and started == [[("Sprachmodell", "org/llm@rev1")]]
    assert notes[0] == "Modell unvollständig – Rohtext kopiert"
    # Zweiter Fehler in derselben Sitzung: nicht erneut alles durchrechnen.
    state["kaputt"] = False
    vox._downloading = False
    n = len(checked)
    vox._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert len(checked) == n
