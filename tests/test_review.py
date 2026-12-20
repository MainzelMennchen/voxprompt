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
                        lambda target, daemon=None, **k: type("T", (), {"start": lambda self: target()})())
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
