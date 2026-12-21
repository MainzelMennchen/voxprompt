"""Prüffenster: Abschluss (übernehmen / abbrechen) ohne echtes Fenster."""

import json

import pytest

from voxprompt import app as app_mod
from voxprompt import glossary
from voxprompt.modes import Mode


@pytest.fixture
def v(monkeypatch, tmp_path):
    log = tmp_path / "d.jsonl"
    monkeypatch.setattr(app_mod, "_load_config", lambda: {
        "llm": {"llm_backend": "endpoint"}, "output": {"review": True},
        "logging": {"dictation_log": str(log)},
        "glossary": {"file": str(tmp_path / "F.txt")},
    })
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    clip: list[str] = []
    monkeypatch.setattr(app_mod.output, "to_clipboard", clip.append)
    pasted: list[int] = []
    monkeypatch.setattr(app_mod.output, "paste", lambda: pasted.append(1))
    monkeypatch.setattr(app_mod.threading, "Thread",
                        lambda target, args=(), daemon=None, **k: type("T", (), {"start": lambda self: target(*args)})())
    monkeypatch.setattr(app_mod.time, "sleep", lambda _s: None)
    a = app_mod.VoxPromptApp()
    a._clip, a._pasted, a._log = clip, pasted, log
    a._review_info = {"text": "mit Cloud und Deep Seek", "title": "t", "mode": Mode.PROMPT,
                      "kind": "done", "id": "x1", "pid": None}
    a._last = {"id": "x1", "output": "mit Cloud und Deep Seek", "mode": Mode.PROMPT}
    return a


def test_uebernehmen_fuegt_ein_speichert_und_lernt(v) -> None:
    v._review_done("mit Claude und DeepSeek", ["DeepSeek"])
    assert v._clip[-1] == "mit Claude und DeepSeek" and v._pasted == [1]
    rec = json.loads(v._log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["type"] == "review" and rec["changed"] and rec["edited"] == "mit Claude und DeepSeek"
    assert rec["glossary_added"] == ["DeepSeek"]
    assert glossary.load(v._glossary_file) == ["DeepSeek"]
    assert v._last["output"] == "mit Claude und DeepSeek"


def test_abbrechen_laesst_das_original_in_der_zwischenablage(v) -> None:
    v._review_done(None, [])
    assert v._clip == [] and v._pasted == [] and not v._log.exists()
    s = v._island_model.state(app_mod.time.monotonic(), recording=False)
    assert (s.kind, s.detail) == ("done", "⌘V")


def test_vorschlaege_aus_der_korrektur() -> None:
    got = glossary.suggest_terms("mit Cloud und Deep Seek, bitte", "mit Claude und DeepSeek, bitte", [])
    assert got == [("Claude", False), ("DeepSeek", True)]
    assert glossary.suggest_terms("die Maus", "das Haus", []) == [("das Haus", False)]
    assert glossary.suggest_terms("a deepseek b", "a DeepSeek b", ["deepseek"]) == []
    assert glossary.suggest_terms("Satz.", "Satz. Und noch ein ganz neuer Satz.", []) == []


class _FakeWin:
    def __init__(self) -> None:
        self.calls: list = []

    def set_busy(self, header):
        self.calls.append(("busy", header))

    def set_idle(self, header):
        self.calls.append(("idle", header))

    def replace(self, text, header, switch_label):
        self.calls.append(("replace", text, header, switch_label))


def test_cmd_k_erzeugt_im_anderen_modus_und_protokolliert_fuer_laya(v, monkeypatch) -> None:
    v._last = dict(v._last, transcript="mit cloud und deep seek", language="de")
    seen = []
    monkeypatch.setattr(app_mod.modes, "process",
                        lambda mode, text, *a, **k: seen.append(mode) or "Mit Claude und DeepSeek.")
    win = _FakeWin()
    v._review_win = win
    v._review_switch()
    assert seen == [Mode.CLEANUP] and win.calls[0][0] == "busy"
    assert v._clip[-1] == "Mit Claude und DeepSeek."      # liegt sofort in der Zwischenablage
    v._service_review()                                    # Main-Thread übernimmt ins Fenster
    kind, text, header, label = win.calls[-1]
    assert (kind, text) == ("replace", "Mit Claude und DeepSeek.")
    assert "Bereinigt" in header and "Prompt" in label
    assert v._review_info["mode"] == Mode.CLEANUP and v._last["mode"] == Mode.CLEANUP
    rec = json.loads(v._log.read_text(encoding="utf-8").splitlines()[-1])
    assert (rec["type"], rec["ref"], rec["from"], rec["to"], rec["via"]) == (
        "correction", "x1", "prompt", "cleanup", "review")
    assert not v._processing
    # Übernehmen danach protokolliert den neuen Modus
    v._review_done("Mit Claude und DeepSeek.", [])
    rec = json.loads(v._log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["type"] == "review" and rec["mode"] == "cleanup" and not rec["changed"]


def test_cmd_k_fehler_gibt_das_fenster_wieder_frei(v, monkeypatch) -> None:
    v._last = dict(v._last, transcript="x", language="de")

    def boom(*_a, **_k):
        raise RuntimeError("LLM weg")
    monkeypatch.setattr(app_mod.modes, "process", boom)
    monkeypatch.setattr(v, "_notify", lambda *_a: None)
    win = _FakeWin()
    v._review_win = win
    v._review_switch()
    v._service_review()
    assert [c[0] for c in win.calls] == ["busy", "idle"] and v._review_info["mode"] == Mode.PROMPT
