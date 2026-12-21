"""Tests für den Hotkey-Listener (Schritt 2/6).

Treibt die Listener-Callbacks direkt (ohne echten globalen Listener), prüft
Push-to-Talk und die Combo-Modus-Umschaltung im selben Listener.
"""

from __future__ import annotations

import threading
import time

from pynput import keyboard

from voxprompt.hotkeys import HotkeyListener, parse_key


def test_parse_key() -> None:
    assert parse_key("<alt_r>") == keyboard.Key.alt_r
    assert parse_key("a") == keyboard.KeyCode.from_char("a")


def test_ptt_und_combo_in_einem_listener() -> None:
    ptt: list[str] = []
    combo_fired: list[str] = []

    hl = HotkeyListener(
        "<alt_r>",
        on_press=lambda: ptt.append("start"),
        on_release=lambda: ptt.append("stop"),
        mode="hold",
        combos={"<cmd>+<shift>+1": lambda: combo_fired.append("mode1")},
    )

    # Push-to-Talk: Druck/Loslassen
    hl._on_press(keyboard.Key.alt_r)
    hl._on_press(keyboard.Key.alt_r)  # Auto-Repeat -> ignoriert
    hl._on_release(keyboard.Key.alt_r)
    assert ptt == ["start", "stop"]

    # Combo ⌘⇧1: alle drei Tasten drücken -> Callback feuert
    for key in keyboard.HotKey.parse("<cmd>+<shift>+1"):
        hl._on_press(key)
    assert combo_fired == ["mode1"]
    # PTT wurde durch die Combo-Tasten nicht ausgelöst
    assert ptt == ["start", "stop"]


def test_dispatch_ueber_worker_thread() -> None:
    """Callbacks laufen auf dem Worker, nicht im Event-Tap-Callback.

    Genau dafür ist der Worker da: langsame Arbeit (Mikrofon öffnen, WAV schreiben)
    im Tap-Callback lässt macOS den Event-Tap wegen Timeout deaktivieren.
    """
    threads: list[str] = []
    hl = HotkeyListener(
        "<alt_r>",
        on_press=lambda: threads.append(threading.current_thread().name),
        on_release=lambda: None,
    )
    # Nur den Worker starten (kein echter globaler Listener/Event-Tap).
    hl._worker = threading.Thread(target=hl._work, daemon=True, name="voxprompt-hotkeys")
    hl._worker.start()
    try:
        hl._on_press(keyboard.Key.alt_r)
        hl._join_dispatch()
        assert threads == ["voxprompt-hotkeys"]
    finally:
        hl.stop()


def test_watchdog_reaktiviert_toten_tap() -> None:
    """Deaktivierter Event-Tap -> reenable + on_tap_recovered (Kern des Hängers)."""
    recovered: list[str] = []
    hl = HotkeyListener(
        "<alt_r>",
        on_press=lambda: None,
        on_release=lambda: None,
        on_tap_recovered=lambda: recovered.append("recovered"),
        watchdog_interval=0.01,
    )
    hl._held = True  # so, als wäre die Taste beim Timeout gedrückt gewesen
    enabled = [False]  # Tap ist tot
    hl.tap_enabled = lambda: enabled[0]  # type: ignore[method-assign]

    def fake_reenable() -> bool:
        enabled[0] = True
        return True

    hl.reenable_tap = fake_reenable  # type: ignore[method-assign]

    hl._stopping.clear()
    t = threading.Thread(target=hl._watch, daemon=True)
    t.start()
    try:
        for _ in range(200):
            if recovered:
                break
            time.sleep(0.01)
        assert recovered == ["recovered"]
        assert enabled[0] is True
        assert hl._held is False  # Zustand zurückgesetzt, sonst blockiert der nächste Druck
    finally:
        hl._stopping.set()
        t.join(timeout=1)


def test_tap_helfer_ohne_listener_sind_stumm() -> None:
    """Ohne laufenden Listener gibt es keinen Tap — keine Ausnahme, nur None/False."""
    hl = HotkeyListener("<alt_r>", on_press=lambda: None, on_release=lambda: None)
    assert hl.tap_enabled() is None
    assert hl.reenable_tap() is False


def test_toggle_modus() -> None:
    ev: list[str] = []
    hl = HotkeyListener(
        "<alt_r>",
        on_press=lambda: ev.append("start"),
        on_release=lambda: ev.append("stop"),
        mode="toggle",
    )
    hl._on_press(keyboard.Key.alt_r); hl._on_release(keyboard.Key.alt_r)  # -> start
    hl._on_press(keyboard.Key.alt_r); hl._on_release(keyboard.Key.alt_r)  # -> stop
    assert ev == ["start", "stop"]


# --- Bearbeiten: Leertaste halten bei markiertem Text (EditTrigger) ---

import Quartz as Q  # noqa: E402

from voxprompt.hotkeys import SPACE_KEYCODE, EditTrigger  # noqa: E402


class _Timer:
    def __init__(self, seconds, fn) -> None:
        self.seconds, self.fn, self.cancelled, self.daemon = seconds, fn, False, False

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        self.cancelled = True


def _key(code: int, down: bool, flags: int = 0, repeat: bool = False):
    ev = Q.CGEventCreateKeyboardEvent(None, code, down)
    Q.CGEventSetFlags(ev, flags)
    if repeat:
        Q.CGEventSetIntegerValueField(ev, Q.kCGKeyboardEventAutorepeat, 1)
    return ev


def _trigger(selection="markierter Text"):
    posted, started, stopped, timers = [], [], [], []

    def timer(seconds, fn):
        timers.append(_Timer(seconds, fn))
        return timers[-1]

    trig = EditTrigger(lambda: selection, started.append, lambda: stopped.append(1),
                       post=posted.append, timer_factory=timer)
    return trig, posted, started, stopped, timers


def _down(trig, code=SPACE_KEYCODE, **kw):
    ev = _key(code, True, **kw)
    return ev, trig.intercept(Q.kCGEventKeyDown, ev)


def _up(trig, code=SPACE_KEYCODE):
    ev = _key(code, False)
    return ev, trig.intercept(Q.kCGEventKeyUp, ev)


def _codes(posted):
    return [(Q.CGEventGetIntegerValueField(e, Q.kCGKeyboardEventKeycode),
             Q.CGEventGetType(e) == Q.kCGEventKeyDown) for e in posted]


def test_ohne_markierung_bleibt_die_leertaste_unberuehrt() -> None:
    trig, posted, started, _s, _t = _trigger(selection=None)
    ev, out = _down(trig)
    assert out is ev and trig.state == "idle"
    ev, out = _up(trig)
    assert out is ev and posted == [] and started == []


def test_kurzer_druck_mit_markierung_tippt_ein_leerzeichen() -> None:
    trig, posted, started, _s, timers = _trigger()
    _ev, out = _down(trig)
    assert out is None and trig.state == "pending"          # zurückgehalten, Haltezeit läuft
    _ev, out = _up(trig)
    assert out is None and trig.state == "idle" and timers[0].cancelled
    assert _codes(posted) == [(SPACE_KEYCODE, True), (SPACE_KEYCODE, False)] and started == []
    # nachgeschickte Leerzeichen sind markiert und gehen selbst durch den Tap
    assert all(trig.intercept(Q.CGEventGetType(e), e) is e for e in posted)


def test_halten_startet_die_aufnahme_mit_dem_markierten_text() -> None:
    trig, posted, started, stopped, timers = _trigger()
    _down(trig)
    timers[0].fn()                                          # Haltezeit abgelaufen
    assert trig.state == "active" and started == ["markierter Text"]
    _ev, out = _down(trig, repeat=True)
    assert out is None                                      # Auto-Repeat verschluckt
    _ev, out = _up(trig)
    assert out is None and stopped == [1] and trig.state == "idle" and posted == []


def test_schnelles_tippen_behaelt_die_reihenfolge() -> None:
    trig, posted, started, _s, _t = _trigger()
    _down(trig)
    _ev, out = _down(trig, code=13)                         # "w" vor dem Loslassen der Leertaste
    assert out is None and trig.state == "idle"
    assert _codes(posted) == [(SPACE_KEYCODE, True), (SPACE_KEYCODE, False), (13, True)]
    _ev, out = _up(trig)                                    # Leertaste-Loslassen danach: normal durch
    assert out is not None and started == []


def test_leertaste_mit_sondertaste_geht_durch() -> None:
    trig, posted, _st, _s, _t = _trigger()
    for flag in (Q.kCGEventFlagMaskCommand, Q.kCGEventFlagMaskControl, Q.kCGEventFlagMaskShift):
        ev, out = _down(trig, flags=flag)
        assert out is ev and trig.state == "idle"
    assert posted == []


def test_reset_beendet_eine_laufende_bearbeitung() -> None:
    trig, _p, _st, stopped, timers = _trigger()
    _down(trig)
    timers[0].fn()
    trig.reset()
    assert trig.state == "idle" and stopped == [1]


def test_fehler_in_der_abfrage_verliert_keine_taste() -> None:
    def boom():
        raise RuntimeError("AX weg")
    trig = EditTrigger(boom, lambda t: None, lambda: None, post=lambda e: None)
    ev = _key(SPACE_KEYCODE, True)
    assert trig.intercept(Q.kCGEventKeyDown, ev) is ev
