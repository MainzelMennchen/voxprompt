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


# --- Bearbeiten: rechte ⌘ allein halten (EditTrigger) ---

from pynput import keyboard as _kb  # noqa: E402

from voxprompt.hotkeys import EditTrigger  # noqa: E402


class _Timer:
    def __init__(self, seconds, fn) -> None:
        self.seconds, self.fn, self.cancelled, self.daemon = seconds, fn, False, False

    def start(self) -> None:
        pass

    def cancel(self) -> None:
        self.cancelled = True


def _trigger():
    started, stopped, timers = [], [], []

    def timer(seconds, fn):
        timers.append(_Timer(seconds, fn))
        return timers[-1]

    trig = EditTrigger("<cmd_r>", lambda: started.append(1), lambda: stopped.append(1), timer_factory=timer)
    return trig, started, stopped, timers


def test_rechte_cmd_halten_startet_und_loslassen_stoppt() -> None:
    trig, started, stopped, timers = _trigger()
    trig.press(_kb.Key.cmd_r)
    assert trig.state == "pending" and timers[0].seconds == 0.35
    trig.press(_kb.Key.cmd_r)                      # Auto-Repeat: kein zweiter Timer
    assert len(timers) == 1
    timers[0].fn()
    assert trig.state == "active" and started == [1]
    trig.release(_kb.Key.cmd_r)
    assert trig.state == "idle" and stopped == [1]


def test_kurzer_druck_startet_nichts() -> None:
    trig, started, stopped, timers = _trigger()
    trig.press(_kb.Key.cmd_r)
    trig.release(_kb.Key.cmd_r)
    assert timers[0].cancelled and started == [] and stopped == []
    timers[0].fn()                                 # zu spät feuernder Timer bleibt wirkungslos
    assert started == []


def test_kuerzel_mit_rechter_cmd_bleibt_kuerzel() -> None:
    trig, started, _stopped, timers = _trigger()
    trig.press(_kb.Key.cmd_r)
    trig.press(_kb.KeyCode.from_char("c"))         # ⌘C
    assert trig.state == "blocked" and timers[0].cancelled
    timers[0].fn()
    trig.release(_kb.KeyCode.from_char("c"))
    trig.release(_kb.Key.cmd_r)
    assert trig.state == "idle" and started == []


def test_linke_cmd_ist_nicht_die_bearbeiten_taste() -> None:
    trig, _started, _stopped, timers = _trigger()
    trig.press(_kb.Key.cmd)
    assert trig.state == "idle" and timers == []


def test_reset_beendet_eine_laufende_bearbeitung() -> None:
    trig, _started, stopped, timers = _trigger()
    trig.press(_kb.Key.cmd_r)
    timers[0].fn()
    trig.reset()
    assert trig.state == "idle" and stopped == [1]


def test_listener_reicht_tasten_an_den_bearbeiten_ausloeser() -> None:
    trig, started, stopped, timers = _trigger()
    listener = HotkeyListener("<alt_r>", lambda: None, lambda: None, edit_trigger=trig, watchdog_interval=0)
    listener._on_press(_kb.Key.cmd_r)
    timers[0].fn()
    listener._on_release(_kb.Key.cmd_r)
    assert started == [1] and stopped == [1]
