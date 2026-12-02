"""Diktat-Protokoll (dictlog.py) und die Kürzel Korrektur (⌃⌥K) / Markierung (⌃⌥F)."""

from __future__ import annotations

import json
import os
import stat
import types

import pytest

from voxprompt import app as app_mod
from voxprompt import context, dictlog
from voxprompt.modes import Mode


# --- dictlog.py ----------------------------------------------------------------------

def test_schreibt_jsonl_nur_fuer_nutzer_lesbar(tmp_path) -> None:
    log = dictlog.DictationLog(tmp_path / "d" / "dictations.jsonl")
    assert log.write({"type": "dictation", "id": "a", "transcript": "grüße"})
    assert log.write({"type": "flag", "ref": "a"})
    lines = (tmp_path / "d" / "dictations.jsonl").read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    assert first["schema"] == dictlog.SCHEMA and first["ts"] and first["transcript"] == "grüße"
    assert stat.S_IMODE(os.stat(tmp_path / "d" / "dictations.jsonl").st_mode) == 0o600


def test_aus_ohne_pfad_und_wirft_nie(tmp_path) -> None:
    assert not dictlog.DictationLog("").enabled
    assert dictlog.DictationLog("").write({"x": 1}) is False
    blocker = tmp_path / "datei"
    blocker.write_text("x")
    assert dictlog.DictationLog(blocker / "log.jsonl").write({"x": 1}) is False


def test_audio_nur_wenn_eingeschaltet(tmp_path) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    assert dictlog.DictationLog(tmp_path / "l.jsonl").keep_audio(wav, "id1") is None
    kept = dictlog.DictationLog(tmp_path / "l.jsonl", save_audio=True).keep_audio(wav, "id1")
    assert kept == str(tmp_path / "audio" / "id1.wav") and open(kept, "rb").read() == b"RIFF"


def test_merged_letzte_korrektur_zaehlt() -> None:
    events = [
        {"type": "dictation", "id": "a", "mode": "cleanup", "output": "A"},
        {"type": "correction", "ref": "a", "from": "cleanup", "to": "prompt", "output": "A2"},
        {"type": "correction", "ref": "a", "from": "prompt", "to": "cleanup", "output": "A3"},
        {"type": "dictation", "id": "b", "mode": "prompt", "output": "B"},
        {"type": "flag", "ref": "b"},
        {"type": "flag", "ref": "unbekannt"},
    ]
    a, b = dictlog.merged(events)
    assert (a["final_mode"], a["final_output"], a["corrections"]) == ("cleanup", "A3", 2)
    assert b["flagged"] and b["final_mode"] == "prompt" and b["corrections"] == 0


def test_resolve_target_speichert_nur_host() -> None:
    safari = context.FrontApp("Safari", "com.apple.Safari")
    t = context.resolve_target(safari, lambda _b: "https://claude.ai/chat/geheim?x=1")
    assert t == context.Target("Browser (Claude)", "Safari", "com.apple.Safari", "claude.ai")
    t = context.resolve_target(context.FrontApp("Cursor", "com.todesktop.230313mzl4w4u92"))
    assert (t.category, t.url_host) == ("Cursor", None)
    assert context.resolve_target(None) == context.Target("Browser (allgemein)")


# --- App: Protokoll pro Diktat, Korrektur, Markierung ---------------------------------

class _FakeLaya:
    def __init__(self, p: float) -> None:
        self.p = p

    def p_prompt(self, app, language, dictation) -> float:
        return self.p


@pytest.fixture
def vox(monkeypatch, tmp_path):
    log_path = tmp_path / "data" / "dictations.jsonl"
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint", "cleanup_model": "m-clean", "prompt_model": "m-prompt"},
        "laya": {"model_dir": "/x/voxprompt_laya_mlx"},
        "logging": {"dictation_log": str(log_path), "save_audio": True},
    })
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "erklär mir docker")
    monkeypatch.setattr(app_mod.context, "browser_url", lambda _bid, timeout=1.0: "https://chatgpt.com/c/1")
    delivered: list = []
    monkeypatch.setattr(app_mod.output, "to_clipboard", lambda t: delivered.append(t))
    calls: list = []

    def fake_process(mode, transcript, llm, **kwargs):
        calls.append((mode, kwargs.get("model_override")))
        return f"{mode.value}:{transcript}"

    monkeypatch.setattr(app_mod.modes, "process", fake_process)
    # Hintergrund-Threads im Test sofort ausführen.
    monkeypatch.setattr(app_mod.threading, "Thread",
                        lambda target, args=(), kwargs=None, daemon=None:
                        types.SimpleNamespace(start=lambda: target(*args, **(kwargs or {}))))
    v = app_mod.VoxPromptApp()
    v._notes = []
    monkeypatch.setattr(v, "_notify", lambda title, msg: v._notes.append(title))
    v._laya = _FakeLaya(0.9)
    v.t = types.SimpleNamespace(log=log_path, delivered=delivered, calls=calls, tmp=tmp_path)
    return v


def _dictate(vox, app=("Safari", "com.apple.Safari")):
    wav = vox.t.tmp / "rec.wav"
    wav.write_bytes(b"RIFFdata")
    vox._process(str(wav), Mode.AUTO, "de", context.FrontApp(*app), duration_s=3.21)


def _events(vox):
    return dictlog.read(vox.t.log)


def test_diktat_wird_vollstaendig_protokolliert(vox) -> None:
    _dictate(vox)
    (rec,) = _events(vox)
    assert rec["type"] == "dictation" and rec["status"] == "ok"
    assert rec["transcript"] == "erklär mir docker" and rec["output"] == "prompt:erklär mir docker"
    assert rec["mode"] == "prompt" and rec["duration_s"] == 3.21 and rec["ui_language"] == "de"
    assert rec["target"] == {"category": "Browser (ChatGPT)", "name": "Safari",
                             "bundle_id": "com.apple.Safari", "url_host": "chatgpt.com"}
    assert rec["laya"]["p_prompt"] == 0.9 and rec["laya"]["decision"] == "prompt"
    assert rec["laya"]["model"] == "voxprompt_laya_mlx" and rec["laya"]["threshold"] == 0.5
    assert rec["llm"] == {"model": "m-prompt", "prompt_set": "default"}
    assert set(rec["timings"]) >= {"transcribe_s", "decide_s", "llm_s", "total_s"}
    assert open(rec["audio"], "rb").read() == b"RIFFdata"


def test_stille_und_halluzination_mit_status(vox, monkeypatch) -> None:
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: False)
    _dictate(vox)
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "Vielen Dank.")
    _dictate(vox)
    silence, hallu = _events(vox)
    assert silence["status"] == "silence" and silence["audio"] is None
    assert hallu["status"] == "hallucination" and hallu["transcript"] == "Vielen Dank."
    assert vox._last is None  # nichts zu korrigieren


def test_korrektur_wechselt_modus_und_protokolliert(vox) -> None:
    _dictate(vox)
    vox._correct_last()
    assert vox.t.calls[-1] == (Mode.CLEANUP, "m-clean")
    assert vox.t.delivered[-1] == "cleanup:erklär mir docker"
    vox._correct_last()  # nochmal: zurück auf Prompt
    dic, c1, c2 = _events(vox)
    assert (c1["type"], c1["ref"], c1["from"], c1["to"]) == ("correction", dic["id"], "prompt", "cleanup")
    assert c2["to"] == "prompt" and c2["output"] == "prompt:erklär mir docker"
    (merged,) = dictlog.merged(_events(vox))
    assert merged["final_mode"] == "prompt" and merged["corrections"] == 2
    assert not vox._processing  # Zähler wieder auf 0


def test_markieren(vox) -> None:
    vox._flag_last()
    assert vox._notes[-1] == "Nichts zu markieren" and _events(vox) == []
    _dictate(vox)
    vox._flag_last()
    dic, flag = _events(vox)
    assert (flag["type"], flag["ref"], flag["mode"]) == ("flag", dic["id"], "prompt")
    assert flag["output"] == dic["output"]


def test_korrektur_ohne_diktat_und_waehrend_verarbeitung(vox) -> None:
    vox._correct_last()
    assert vox._notes[-1] == "Nichts zu korrigieren"
    _dictate(vox)
    vox._begin_processing()
    vox._correct_last()
    assert vox._notes[-1] == "Bitte kurz warten" and len(_events(vox)) == 1


def test_ohne_laya_trotzdem_protokolliert(vox) -> None:
    vox._laya, vox._laya_dir = None, ""
    _dictate(vox)
    (rec,) = _events(vox)
    assert rec["mode"] == "cleanup" and rec["laya"]["p_prompt"] is None and rec["laya"]["error"]
