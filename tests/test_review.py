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
                        lambda target, args=(), kwargs=None, daemon=None, **k: type(
                            "T", (), {"start": lambda self: target(*args, **(kwargs or {}))})())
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


def test_cmd_k_nimmt_immer_das_gesprochene_original(v, monkeypatch) -> None:
    """Hin und her wechseln: Eingabe ist jedes Mal das Transkript, nie der Text im Fenster."""
    v._last = dict(v._last, transcript="das gesprochene original", language="de")
    seen = []

    def process(mode, text, *_a, **_k):
        seen.append((mode, text))
        return f"Ergebnis {len(seen)}"
    monkeypatch.setattr(app_mod.modes, "process", process)
    v._review_win = _FakeWin()
    for _ in range(3):
        v._review_switch()
        v._service_review()
    assert seen == [(m, "das gesprochene original") for m in (Mode.CLEANUP, Mode.PROMPT, Mode.CLEANUP)]
    assert v._last["transcript"] == "das gesprochene original"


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


# --- Bearbeiten: Leertaste halten bei markiertem Text ---


class _FakeRecorder:
    def __init__(self, wav) -> None:
        self.wav, self.is_recording, self.last_duration, self.recording_seconds = wav, False, 2.0, 0.0

    def start(self) -> None:
        self.is_recording = True

    def stop(self):
        self.is_recording = False
        return self.wav


@pytest.fixture
def ed(v, monkeypatch, tmp_path):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    v._recorder = _FakeRecorder(str(wav))
    v._live = type("L", (), {"start": lambda s: None, "stop": lambda s: None, "text": ""})()
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a: True)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "Mach das bitte förmlicher.")
    monkeypatch.setattr(app_mod.models, "local_path", lambda m: m)
    monkeypatch.setattr(app_mod, "_frontmost_pid", lambda: 4242)
    notes: list = []
    monkeypatch.setattr(v, "_notify", lambda *a: notes.append(a))
    v._notes = notes
    v._last = None
    return v


def test_bearbeiten_schreibt_die_markierung_um_und_zeigt_das_pruffenster(ed, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(app_mod.modes, "edit",
                        lambda text, instr, llm, **k: calls.append((text, instr, k)) or "Sehr geehrte Frau Weber,")
    ed._start_edit("hey anna,")
    assert ed._recorder.is_recording and ed._edit_text == "hey anna,"
    ed._stop_edit()
    assert ed._edit_text is None and not ed._processing
    text, instr, kw = calls[0]
    assert (text, instr, kw["adapter"]) == ("hey anna,", "Mach das bitte förmlicher.", "edit_adapter")
    assert ed._clip[-1] == "Sehr geehrte Frau Weber,"
    pending = ed._review_pending
    assert pending["mode"] == Mode.EDIT and pending["pid"] == 4242 and pending["text"] == "Sehr geehrte Frau Weber,"
    rec = json.loads(ed._log.read_text(encoding="utf-8").splitlines()[-1])
    assert (rec["mode"], rec["status"], rec["selection"], rec["transcript"]) == (
        "edit", "ok", "hey anna,", "Mach das bitte förmlicher.")
    assert rec["laya"] is None and ed._last is None        # kein Laya, keine ⌘K-Korrektur
    # Prüffenster: ohne Moduswechsel-Knopf, Überschrift „Bearbeitet“
    assert ed._mode_label(Mode.EDIT) == "Bearbeitet"


def test_bearbeiten_fehler_fuegt_nichts_ein(ed, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise app_mod.LLMError("Adapter fehlt")
    monkeypatch.setattr(app_mod.modes, "edit", boom)
    ed._start_edit("Text")
    ed._stop_edit()
    assert ed._clip == [] and ed._review_pending is None
    assert ed._notes and "Bearbeiten fehlgeschlagen" in ed._notes[-1][0]
    rec = json.loads(ed._log.read_text(encoding="utf-8").splitlines()[-1])
    assert rec["status"] == "llm_error" and rec["output"] is None


def test_bearbeiten_taste_prueft_adapter_berechtigung_und_markierung(ed, monkeypatch, tmp_path) -> None:
    started = []
    monkeypatch.setattr(ed, "_start_edit", started.append)
    monkeypatch.setattr(app_mod.context, "accessibility_trusted", lambda: True)
    monkeypatch.setattr(app_mod.context, "selected_text", lambda timeout=0: ("markiert", "x"))
    monkeypatch.setattr(app_mod.context, "copy_selection", lambda: None)
    ed._begin_edit()                                       # Endpoint-Backend: kein Adapterwechsel
    assert started == [] and "nicht verfügbar" in ed._notes[-1][0]
    from voxprompt.llm import InProcessLLM

    ed._mode_llms[Mode.PROMPT] = InProcessLLM("m")
    ed._mode_models[Mode.PROMPT] = str(tmp_path)
    (tmp_path / "edit_adapter").mkdir()
    (tmp_path / "edit_adapter" / "adapters.safetensors").write_bytes(b"x")
    ed._edit_ready_at = (-1e9, False)
    monkeypatch.setattr(app_mod.context, "accessibility_trusted", lambda: False)
    ed._begin_edit()
    assert started == [] and "Bedienungshilfen" in ed._notes[-1][1]
    monkeypatch.setattr(app_mod.context, "accessibility_trusted", lambda: True)
    monkeypatch.setattr(app_mod.context, "selected_text", lambda timeout=0: (None, "app: keine Markierung"))
    ed._begin_edit()
    assert started == [] and ed._notes[-1][0] == "Kein Text markiert"
    monkeypatch.setattr(app_mod.context, "copy_selection", lambda: "per Kopieren")   # Fallback ⌘C
    ed._begin_edit()
    assert started == ["per Kopieren"]
    monkeypatch.setattr(app_mod.context, "selected_text", lambda timeout=0: ("markiert", "app: AX"))
    ed._begin_edit()
    assert started == ["per Kopieren", "markiert"]


def test_markierung_eines_programms_im_terminal_kommt_aus_der_zwischenablage(ed, monkeypatch) -> None:
    """Claude Code im Vollbild markiert selbst: das Terminal meldet nichts, der Text ist aber schon kopiert."""
    ctx = app_mod.context
    term, code = ctx.FrontApp("Terminal", "com.apple.Terminal"), ctx.FrontApp("VS Code", "com.microsoft.VSCode")
    state = {"front": term, "count": 5, "text": "alt", "cmd_c": None}
    started: list = []
    monkeypatch.setattr(ed, "_start_edit", started.append)
    monkeypatch.setattr(ed, "_edit_available", lambda: True)
    monkeypatch.setattr(ctx, "accessibility_trusted", lambda: True)
    monkeypatch.setattr(ctx, "selected_text", lambda timeout=0: (None, "AX 0"))
    monkeypatch.setattr(ctx, "frontmost_app", lambda: state["front"])
    monkeypatch.setattr(ctx, "clipboard_count", lambda: state["count"])
    monkeypatch.setattr(ctx, "clipboard_text", lambda: state["text"])
    monkeypatch.setattr(ctx, "copy_selection", lambda: state["cmd_c"])
    ed._clip_watch = w = ctx.ClipboardWatch()
    tick = lambda: w.tick(state["count"], app_mod.time.monotonic(), front=lambda: state["front"])  # noqa: E731
    tick()
    ed._begin_edit()
    assert started == []                                    # Inhalt vom Start: Alter unbekannt
    state.update(count=6, text="im Terminal markiert")
    tick()
    ed._begin_edit()
    assert started == ["im Terminal markiert"]
    ed._to_clipboard("eigenes Ergebnis")                    # voxprompts eigener Text ist nie eine Markierung
    ed._begin_edit()
    assert len(started) == 1
    state.update(count=7, text="im Editor kopiert", front=code, cmd_c="im Editor markiert")
    tick()
    ed._begin_edit()
    assert started[-1] == "im Editor markiert"              # Cursor/VS Code: ⌘C geht vor
    state["cmd_c"] = None
    ed._begin_edit()
    assert started[-1] == "im Editor kopiert"               # eingebautes Terminal
    state["front"] = term
    ed._begin_edit()
    assert len(started) == 3                                # in einer anderen App kopiert


def test_clipboard_watch_vergisst_alte_und_fremde_kopien() -> None:
    ctx = app_mod.context
    word, term = ctx.FrontApp("Word", "com.microsoft.Word"), ctx.FrontApp("Terminal", "com.apple.Terminal")
    w = ctx.ClipboardWatch()
    w.tick(1, 0.0, front=lambda: term)
    w.tick(2, 10.0, front=lambda: term)
    assert w.fresh("com.apple.Terminal", 2, 60.0) and not w.fresh("com.apple.Terminal", 2, 71.0)
    assert not w.fresh("com.apple.Terminal", 3, 11.0)       # inzwischen noch etwas anderes kopiert
    w.tick(3, 20.0, front=lambda: word)
    assert not w.fresh("com.microsoft.Word", 3, 21.0)       # normale Apps: nur echte Markierung zählt
