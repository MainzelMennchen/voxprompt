"""Tests für die Statusanzeige an der Notch (Modell, Geometrie, App-Anbindung)."""

from __future__ import annotations

import os

import pytest

from voxprompt import app as app_mod
from voxprompt import notch
from voxprompt.modes import Mode, ProcessingPhase
from voxprompt.notch import IslandModel, Rect, island_rects

# --- Modell: was wann zu sehen ist ---


def test_ruhe_ist_unsichtbar() -> None:
    assert IslandModel().state(0.0, recording=False).kind == "hidden"


def test_aufnahme_klappt_kurz_auf_und_wird_dann_kompakt() -> None:
    m = IslandModel()
    s = m.state(10.0, recording=True, rec_seconds=0.1)
    assert (s.kind, s.expanded, s.title) == ("recording", True, "Aufnahme")
    s = m.state(10.0 + notch.INTRO_S + 0.1, recording=True, rec_seconds=65.4)
    assert (s.kind, s.expanded, s.detail) == ("recording", False, "1:05")


def test_verarbeitung_kompakt_und_ohne_text() -> None:
    """Rechts neben der Notch steht beim Verarbeiten kein Text (nur die Punkte)."""
    m = IslandModel()
    for phase in ("transcribing", "deciding", "cleaning", "prompting"):
        s = m.state(1.0, recording=False, phase=phase)
        assert (s.kind, s.expanded, s.detail) == ("processing", False, "")


def test_fertig_haken_aufgeklappt_dann_kompakt_bis_einfuegen() -> None:
    m = IslandModel()
    m.result("done", 100.0, "Text bereit", "⌘V")
    s = m.state(100.1, recording=False)
    assert (s.kind, s.expanded, s.title, s.detail) == ("done", True, "Text bereit", "⌘V")
    s = m.state(100.0 + notch.DONE_EXPANDED_S + 0.1, recording=False)
    assert (s.kind, s.expanded) == ("done", False)
    m.pasted(105.0)
    assert m.state(105.0, recording=False).kind == "hidden"


def test_schnelles_einfuegen_zeigt_haken_noch_kurz() -> None:
    """⌘V (oder Auto-Paste) direkt nach dem Ergebnis: der Haken blitzt trotzdem auf."""
    m = IslandModel()
    m.result("done", 100.0, "Text bereit", "⌘V")
    m.pasted(100.05)
    s = m.state(100.1, recording=False)
    assert (s.kind, s.expanded, s.detail) == ("done", True, "")
    assert m.state(100.0 + notch.MIN_CHECK_S, recording=False).kind == "hidden"


def test_ohne_einfuegen_verschwindet_hinweis_nach_timeout() -> None:
    m = IslandModel()
    m.result("raw", 0.0, "Rohtext bereit", "⌘V")
    assert m.state(notch.DONE_TIMEOUT_S - 1, recording=False).kind == "raw"
    assert m.state(notch.DONE_TIMEOUT_S, recording=False).kind == "hidden"


def test_einfuegen_vor_dem_ergebnis_zaehlt_nicht() -> None:
    m = IslandModel()
    m.pasted(5.0)  # altes ⌘V, kein Ergebnis da
    m.result("done", 6.0, "Text bereit", "⌘V")
    assert m.state(6.0 + notch.MIN_CHECK_S + 0.5, recording=False).kind == "done"


def test_nichts_erkannt_blendet_sich_selbst_aus() -> None:
    m = IslandModel()
    m.result("nothing", 0.0, "Keine Sprache erkannt")
    assert m.state(0.5, recording=False).kind == "nothing"
    assert m.state(notch.NOTHING_S, recording=False).kind == "hidden"


def test_neue_aufnahme_verdraengt_alten_hinweis() -> None:
    m = IslandModel()
    m.result("done", 0.0, "Text bereit", "⌘V")
    assert m.state(3.0, recording=True).kind == "recording"
    assert m.state(4.0, recording=False).kind == "hidden"


def test_zweite_aufnahme_klappt_wieder_auf() -> None:
    m = IslandModel()
    m.state(0.0, recording=True)
    m.state(5.0, recording=False)
    assert m.state(6.0, recording=True).expanded


# --- Geometrie ---


def test_rechtecke_mit_notch() -> None:
    screen = Rect(0, 0, 1512, 982)
    r = island_rects(screen, 185, 32)
    assert r["hidden"] == Rect(663.5, 950, 185, 32)  # genau die Notch
    for name in ("compact", "expanded"):
        rect = r[name]
        assert rect.y + rect.h == 982               # oben bündig
        assert rect.x + rect.w / 2 == 756           # mittig
    assert r["compact"].w == 185 + 2 * notch.WING
    assert r["compact"].h == 32
    assert r["expanded"].h == 32 + notch.EXPANDED_EXTRA_H
    assert r["expanded"].w > r["compact"].w


def test_rechtecke_ohne_notch_und_zweiter_bildschirm() -> None:
    screen = Rect(1512, -200, 1920, 1080)  # externer Monitor rechts daneben
    r = island_rects(screen, 0, 0, bar_h=24)
    assert r["hidden"].w == 0                      # wächst aus einem Punkt
    assert r["compact"].h == 24                    # bündig mit der Menüleiste
    assert r["compact"].x + r["compact"].w / 2 == 1512 + 960
    assert r["compact"].y + r["compact"].h == 880
    # aufgeklappt flach, kein leerer Streifen für eine Notch
    assert r["expanded"].h == notch.FLAT_EXPANDED_H
    assert r["expanded"].y + r["expanded"].h == 880
    assert island_rects(screen, 0, 0)["compact"].h == notch.BAR_FALLBACK_H


class _Box:
    def __init__(self, y, h):
        self.origin = type("P", (), {"y": y})()
        self.size = type("S", (), {"height": h})()


class _Screen:
    def __init__(self, visible_top):
        self._v = visible_top

    def frame(self):
        return _Box(0, 1080)

    def visibleFrame(self):
        return _Box(0, self._v)


def test_menueleistenhoehe() -> None:
    assert notch._menu_bar_height(_Screen(1080 - 24)) == 24
    assert notch._menu_bar_height(_Screen(1080 - 22)) == 22
    # ausgeblendete Menüleiste (Vollbild) -> Ersatzwert
    assert notch._menu_bar_height(_Screen(1080)) == notch.BAR_FALLBACK_H


# --- App-Anbindung ---


@pytest.fixture
def vox(monkeypatch):
    def make(output: dict | None = None):
        monkeypatch.setattr(app_mod, "_load_config", lambda: {
            "llm": {"llm_backend": "endpoint"}, "output": output or {},
        })
        monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
        monkeypatch.setattr(app_mod.output, "to_clipboard", lambda _t: None)
        return app_mod.VoxPromptApp()
    return make


def _wav(tmp_path) -> str:
    path = tmp_path / "aufnahme.wav"
    path.write_bytes(b"x")
    return str(path)


def _pipeline(monkeypatch, speech=True, llm_error=False) -> None:
    monkeypatch.setattr(app_mod.audio, "contains_speech", lambda *a, **k: speech)
    monkeypatch.setattr(app_mod.transcribe, "transcribe", lambda *a, **k: "ein satz zum testen")

    def process(*a, **k):
        if llm_error:
            raise app_mod.LLMError("kaputt")
        return "Ein Satz zum Testen."

    monkeypatch.setattr(app_mod.modes, "process", process)


def test_cmd_v_ist_als_kuerzel_registriert(vox) -> None:
    v = vox()
    specs = [frozenset(map(str, h._keys)) for h in v._listener._hotkeys]
    assert frozenset({"Key.cmd", "'v'"}) in specs


def test_fertiges_diktat_zeigt_haken_und_cmd_v_blendet_aus(vox, monkeypatch, tmp_path) -> None:
    v = vox()
    _pipeline(monkeypatch)
    v._process(_wav(tmp_path), Mode.CLEANUP, "de")
    now = app_mod.time.monotonic()
    s = v._island_model.state(now, recording=False)
    assert (s.kind, s.title, s.detail) == ("done", "Text bereit", "⌘V")
    v._on_paste_key()
    assert v._island_model.state(now + notch.MIN_CHECK_S + 0.1, recording=False).kind == "hidden"


def test_llm_ausfall_zeigt_rohtext(vox, monkeypatch, tmp_path) -> None:
    v = vox()
    _pipeline(monkeypatch, llm_error=True)
    monkeypatch.setattr(v, "_recheck_models", lambda *a, **k: False)
    v._process(_wav(tmp_path), Mode.CLEANUP, "de")
    s = v._island_model.state(app_mod.time.monotonic(), recording=False)
    assert (s.kind, s.title) == ("raw", "Rohtext bereit")


def test_stille_zeigt_kurzen_hinweis(vox, monkeypatch, tmp_path) -> None:
    v = vox()
    _pipeline(monkeypatch, speech=False)
    v._process(_wav(tmp_path), Mode.CLEANUP, "de")
    s = v._island_model.state(app_mod.time.monotonic(), recording=False)
    assert (s.kind, s.title) == ("nothing", "Keine Sprache erkannt")


def test_auto_paste_zaehlt_als_eingefuegt(vox, monkeypatch, tmp_path) -> None:
    v = vox({"auto_paste": True})
    monkeypatch.setattr(app_mod.output, "paste", lambda: None)
    _pipeline(monkeypatch)
    v._process(_wav(tmp_path), Mode.CLEANUP, "de")
    later = app_mod.time.monotonic() + notch.MIN_CHECK_S + 0.1
    assert v._island_model.state(later, recording=False).kind == "hidden"


def test_ui_timer_rendert_verarbeitung(vox, _keine_notch_fenster) -> None:
    v = vox()
    v._processing_phase = ProcessingPhase.PROMPTING
    v._refresh_ui(None)
    island = _keine_notch_fenster.instances[-1]
    assert island.icon_paths is v._icons  # gleiche Symbole wie in der Menüleiste
    assert island.states[-1].kind == "processing"


def test_abschaltbar_per_config(vox, _keine_notch_fenster) -> None:
    v = vox({"notch": False})
    v._refresh_ui(None)
    assert _keine_notch_fenster.instances == []


def test_fehler_in_der_anzeige_reisst_app_nicht_mit(vox, monkeypatch) -> None:
    """Dauerhaft kaputt: nach ISLAND_MAX_FAILURES Versuchen bis zum Neustart aus."""
    v = vox()
    monkeypatch.setattr(app_mod, "ISLAND_RETRY_S", 0.0)
    versuche = []

    def kaputt(_icons):
        versuche.append(1)
        raise RuntimeError("kein Bildschirm")

    monkeypatch.setattr(notch, "NotchIsland", kaputt)
    for _ in range(app_mod.ISLAND_MAX_FAILURES + 3):
        v._refresh_ui(None)
    assert v._island is False
    assert len(versuche) == app_mod.ISLAND_MAX_FAILURES


def test_nach_fehler_pause_vor_dem_naechsten_versuch(vox, monkeypatch) -> None:
    v = vox()
    versuche = []

    def kaputt(_icons):
        versuche.append(1)
        raise RuntimeError("kein Bildschirm")

    monkeypatch.setattr(notch, "NotchIsland", kaputt)
    v._refresh_ui(None)
    v._refresh_ui(None)  # innerhalb der Pause: kein neuer Versuch
    assert v._island is None
    assert len(versuche) == 1


def test_einmaliger_fehler_beim_zeichnen_baut_anzeige_neu_auf(vox, monkeypatch,
                                                            _keine_notch_fenster) -> None:
    """Ein Aussetzer (z. B. beim Aufwachen) schaltet die Anzeige nicht mehr für immer ab."""
    v = vox()
    monkeypatch.setattr(app_mod, "ISLAND_RETRY_S", 0.0)
    v._refresh_ui(None)
    erste = _keine_notch_fenster.instances[-1]
    geschlossen = []
    erste.close = lambda: geschlossen.append(1)

    def einmal_kaputt(_state):
        raise RuntimeError("Bildschirm weg")

    erste.render = einmal_kaputt
    v._refresh_ui(None)
    assert v._island is None and geschlossen == [1]
    assert v._island_failures == 1
    v._refresh_ui(None)  # neues Fenster, zeichnet wieder
    zweite = _keine_notch_fenster.instances[-1]
    assert zweite is not erste and v._island is zweite
    assert zweite.states and v._island_failures == 0


# --- Echte AppKit-Anzeige (kurzer Durchlauf, prüft vor allem die PyObjC-Aufrufe) ---


@pytest.mark.skipif(os.environ.get("CI") == "true", reason="braucht eine Bildschirmsitzung")
def test_echte_anzeige_rendert_alle_zustaende(monkeypatch) -> None:
    pytest.importorskip("AppKit")
    monkeypatch.undo()  # die echte Klasse, nicht die Attrappe
    import AppKit

    AppKit.NSApplication.sharedApplication()
    icons = {k: app_mod._menubar_icon_path(f) for k, f in app_mod.ICON_FILES.items()}
    island = notch.NotchIsland(icons)
    try:
        for state in (
            notch.IslandState("recording", True, "Aufnahme", "0:01"),
            notch.IslandState("recording", False, "Aufnahme", "0:02"),
            notch.IslandState("processing", False, "Verarbeite"),
            notch.IslandState("done", True, "Text bereit", "⌘V"),
            notch.IslandState("raw", False, "Rohtext bereit", "⌘V"),
            notch.IslandState("nothing", True, "Verworfen"),
            notch.HIDDEN,
        ):
            island.render(state)
        island.render(notch.IslandState("processing", False, "Verarbeite"))
        from Foundation import NSDate as _D, NSRunLoop as _R

        _R.currentRunLoop().runUntilDate_(_D.dateWithTimeIntervalSinceNow_(0.5))
        assert island.check()[0], island.check()  # eingeblendet, aktueller Bereich
        assert all(d.layer().animationForKey_("welle") for d in island._dots.subviews())
        island.render(notch.HIDDEN)
        assert not any(d.layer().animationForKey_("welle") for d in island._dots.subviews())
        assert not island._panel.canBecomeKeyWindow()  # nimmt nie den Fokus
        assert island._panel.ignoresMouseEvents()
        # Eingeklappt bleibt das Fenster eingereiht (unsichtbar), damit es auch über
        # Apps im Vollbild erscheint; die Form selbst ist durchsichtig.
        from Foundation import NSDate, NSRunLoop

        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.6))
        assert island._panel.isVisible() and island._island.alphaValue() == 0.0
        assert island._space_observer is not None
        island._on_space_change(None)  # Wechsel des Schreibtischs: wieder einreihen
        assert island._panel.isVisible()
        island.close()  # Neuaufbau nach Fehler: Fenster und Beobachter weg
        assert not island._panel.isVisible() and island._space_observer is None
    finally:
        island._panel.orderOut_(None)


# --- Selbstprüfung und Neuaufbau (lange laufende App, Ruhezustand) ---


def test_unsichtbares_fenster_wird_neu_aufgebaut(vox, monkeypatch, _keine_notch_fenster) -> None:
    v = vox()
    t = [1000.0]
    monkeypatch.setattr(app_mod.time, "monotonic", lambda: t[0])
    v._processing_phase = ProcessingPhase.PROMPTING  # sichtbarer Zustand
    v._refresh_ui(None)
    erste = _keine_notch_fenster.instances[-1]
    erste.check = lambda: (False, "isOnActiveSpace=False")
    erste.close = lambda: None
    t[0] += app_mod.ISLAND_CHECK_AFTER_S + 0.1
    v._refresh_ui(None)  # Prüfung schlägt fehl -> verworfen
    assert v._island is None
    v._refresh_ui(None)  # neues Fenster
    zweite = _keine_notch_fenster.instances[-1]
    assert zweite is not erste and v._island is zweite
    # Ist auch das neue unsichtbar, nicht sofort wieder neu bauen (höchstens alle 20 s).
    zweite.check = lambda: (False, "isOnActiveSpace=False")
    t[0] += app_mod.ISLAND_CHECK_AFTER_S + 0.1
    v._refresh_ui(None)
    assert v._island is zweite


def test_sichtbares_fenster_bleibt(vox, monkeypatch, _keine_notch_fenster) -> None:
    v = vox()
    t = [1000.0]
    monkeypatch.setattr(app_mod.time, "monotonic", lambda: t[0])
    v._processing_phase = ProcessingPhase.PROMPTING
    v._refresh_ui(None)
    erste = _keine_notch_fenster.instances[-1]
    erste.check = lambda: (True, "occlusionVisible=False")  # nur verdeckt: bleibt
    t[0] += 5
    v._refresh_ui(None)
    assert v._island is erste


def test_nach_aufwachen_neu_aufbauen_aber_nicht_mitten_in_der_anzeige(
        vox, _keine_notch_fenster) -> None:
    v = vox()
    v._processing_phase = ProcessingPhase.PROMPTING
    v._refresh_ui(None)
    erste = _keine_notch_fenster.instances[-1]
    erste.close = lambda: None
    erste.needs_rebuild = True
    v._refresh_ui(None)  # sichtbar: noch warten
    assert v._island is erste
    v._processing_phase = None
    v._refresh_ui(None)  # eingeklappt: jetzt neu
    assert v._island is None


def test_live_text_klappt_die_anzeige_auf() -> None:
    m = IslandModel()
    s = m.state(0.0, recording=True, rec_seconds=3.0, live_text="hallo welt")
    assert (s.kind, s.expanded, s.text, s.detail) == ("recording", True, "hallo welt", "0:03")
    s = m.state(5.0, recording=True, rec_seconds=5.0)
    assert (s.expanded, s.text) == (False, "")   # nach der Einblendung ohne Live-Text kompakt


def test_live_form_ist_die_groesste() -> None:
    screen = Rect(0, 0, 1512, 982)
    for r in (island_rects(screen, 185, 32), island_rects(screen, 0, 0, bar_h=24)):
        assert r["live"].h > r["expanded"].h and r["live"].w >= r["expanded"].w
        assert r["live"].y + r["live"].h == 982


def test_pruefen_haelt_den_hinweis_zurueck_bis_zum_abschluss(vox, monkeypatch, tmp_path) -> None:
    v = vox({"review": True})
    _pipeline(monkeypatch)
    v._process(_wav(tmp_path), Mode.CLEANUP, "de")
    assert v._review_pending["text"] == "Ein Satz zum Testen."
    assert v._island_model.state(app_mod.time.monotonic(), recording=False).kind == "hidden"
