"""Leerlauf: nach `[memory] unload_after_minutes` ohne Diktat werden die Modelle entladen."""

from __future__ import annotations

import functools
import sys
import types

import pytest

from voxprompt import app as app_mod
from voxprompt import transcribe
from voxprompt.llm import InProcessLLM


class _FakeBackend:
    def __init__(self, loaded: bool = True) -> None:
        self.loaded = loaded

    def unload(self) -> bool:
        was, self.loaded = self.loaded, False
        return was


def _make_vox(monkeypatch, memory: dict | None = None):
    cfg = {"llm": {"llm_backend": "endpoint"}, "modes": {"default_mode": "cleanup"}}
    if memory is not None:
        cfg["memory"] = memory
    monkeypatch.setattr(app_mod, "_load_config", lambda: cfg)
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    return app_mod.VoxPromptApp()


@pytest.fixture
def vox(monkeypatch):
    v = _make_vox(monkeypatch)
    v._fake_llm = _FakeBackend()
    v._llm_backends.append(v._fake_llm)
    v._laya = object()
    monkeypatch.setattr(app_mod.transcribe, "unload", lambda: True)
    # Threads im Test sofort ausführen.
    monkeypatch.setattr(app_mod.threading, "Thread",
                        lambda target, daemon=None, args=(): types.SimpleNamespace(start=lambda: target(*args)))
    return v


def test_default_10_minuten_und_abschaltbar(monkeypatch) -> None:
    assert _make_vox(monkeypatch)._unload_after_s == 600
    assert _make_vox(monkeypatch, {"unload_after_minutes": 0})._unload_after_s == 0


def test_entlaedt_alles(vox) -> None:
    assert vox._unload_models() == ["Whisper", "Sprachmodell", "Laya"]
    assert vox._laya is None and not vox._fake_llm.loaded


def test_nicht_waehrend_eines_diktats(vox) -> None:
    vox._begin_processing()
    assert vox._unload_models() == []
    assert vox._laya is not None and vox._fake_llm.loaded


def test_timer_erst_nach_leerlaufzeit_und_nur_einmal(vox, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(vox, "_unload_models", lambda: calls.append(1))
    now = [1000.0]
    monkeypatch.setattr(app_mod.time, "monotonic", lambda: now[0])
    vox._mark_activity()

    now[0] += 599
    vox._check_idle_unload(None)
    assert calls == []
    now[0] += 2
    vox._check_idle_unload(None)
    vox._check_idle_unload(None)
    assert calls == [1]  # nur einmal pro Leerlaufphase

    vox._mark_activity()  # neues Diktat -> Zähler von vorn
    now[0] += 601
    vox._check_idle_unload(None)
    assert calls == [1, 1]


def test_timer_wartet_waehrend_aufnahme(vox, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(vox, "_unload_models", lambda: calls.append(1))
    monkeypatch.setattr(type(vox._recorder), "is_recording", property(lambda _s: True))
    vox._last_activity -= 10_000
    vox._check_idle_unload(None)
    assert calls == [] and not vox._idle_unloaded


def test_whisper_unload_leert_beide_caches(monkeypatch) -> None:
    holder = type("ModelHolder", (), {"model": "m", "model_path": "p"})
    loader = functools.lru_cache(maxsize=2)(lambda path: object())
    loader("repo")
    fake = types.SimpleNamespace(ModelHolder=holder, load_model=loader)
    monkeypatch.setitem(sys.modules, "mlx_whisper.transcribe", fake)

    assert transcribe.is_loaded()
    assert transcribe.unload() is True
    assert holder.model is None and loader.cache_info().currsize == 0
    assert not transcribe.is_loaded() and transcribe.unload() is False


def test_inprocess_llm_unload() -> None:
    llm = InProcessLLM("x")
    assert llm.unload() is False
    llm._model, llm._tokenizer, llm._loaded_id = object(), object(), "x"
    assert llm.is_loaded and llm.unload() is True and not llm.is_loaded
