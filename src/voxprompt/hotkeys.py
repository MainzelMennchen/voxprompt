"""Globale Hotkeys / Push-to-Talk (Schritt 2, erweitert in Schritt 6).

Globaler Push-to-Talk-Hotkey über pynput: eine einzelne dedizierte Taste
(konfigurierbar, Default rechte Wahltaste). Halten = Aufnahme, Loslassen = Stop.
Fallback auf Toggle, falls Hold-to-Talk im Test flakey ist. Zusätzlich optionale
Tastenkombinationen (z. B. ⌘⇧1/2/3) für die Modus-Umschaltung.

Wichtig (macOS): Es läuft bewusst nur EIN pynput-Listener. Zwei parallele Listener
rufen die nicht thread-sichere Carbon-Keycode-API gleichzeitig auf und lassen den
Prozess mit SIGABRT abstürzen. Combos werden daher im selben Listener über
pynput-HotKey-Matcher behandelt.

⚠️ Event-Tap-Timeout (Ursache für "Hotkey reagiert nach längerer Nutzung nicht mehr"):
macOS deaktiviert einen CGEventTap, dessen Callback zu lange braucht, und schickt
dafür ein `kCGEventTapDisabledByTimeout`-Event. pynput ignoriert dieses Event und
aktiviert den Tap NICHT wieder — ab dann kommen dauerhaft keine Tastenevents mehr an,
obwohl Thread und Runloop weiterlaufen. Zwei Gegenmaßnahmen hier:

1. `_TapListener` merkt sich den Tap; ein Watchdog-Thread prüft ihn regelmäßig
   (`CGEventTapIsEnabled`) und schaltet ihn wieder ein. `on_tap_recovered` meldet
   das dem Aufrufer (die App kann dann eine hängende Aufnahme aufräumen).
2. Callbacks laufen NICHT im Tap-Callback, sondern auf einem eigenen seriellen
   Worker-Thread. Langsame Arbeit (Mikrofon öffnen, WAV schreiben) kann den Tap
   damit gar nicht erst in den Timeout laufen lassen. Die Reihenfolge
   (press vor release) bleibt durch die FIFO-Queue erhalten.

pynput braucht die Berechtigung "Eingabeüberwachung" (Input Monitoring) für die
App/den Terminal-Prozess, sonst kommen keine Tastenevents an.

Bearbeiten-Modus (EditTrigger): Leertaste gedrückt halten, während in einem Textfeld Text markiert
ist -> Aufnahme der Anweisung, Loslassen -> Stop. Dafür muss der Tap die Leertaste abfangen können
(aktiver statt nur lauschender Tap, braucht "Bedienungshilfen"). Ein kurzer Druck tippt weiter ein
Leerzeichen, ohne Markierung bleibt die Leertaste ganz unberührt.
"""

from __future__ import annotations

import queue
import threading
from typing import Callable

from pynput import keyboard

# Wie oft der Watchdog prüft, ob der Event-Tap noch aktiv ist (Sekunden).
DEFAULT_WATCHDOG_INTERVAL = 2.0

# Bearbeiten-Modus: so lange muss die Leertaste bei markiertem Text gehalten werden (Sekunden).
DEFAULT_EDIT_HOLD_S = 0.35
SPACE_KEYCODE = 49
# Kennung selbst erzeugter Tastenevents (kCGEventSourceUserData), damit der Tap sie durchlässt.
_SYNTHETIC_MARK = 0x766F78  # "vox"


def parse_key(spec: str) -> "keyboard.Key | keyboard.KeyCode":
    """Wandelt einen Config-String in ein pynput-Key-Objekt.

    Formate: "<alt_r>" / "<cmd>" (benannte Sondertaste) oder ein einzelnes
    Zeichen wie "a". Wirft ValueError bei unbekanntem Namen.
    """
    s = spec.strip()
    if s.startswith("<") and s.endswith(">"):
        name = s[1:-1]
        try:
            return getattr(keyboard.Key, name)
        except AttributeError as exc:
            raise ValueError(f"Unbekannte Taste: {spec!r}") from exc
    if len(s) == 1:
        return keyboard.KeyCode.from_char(s)
    raise ValueError(f"Hotkey-Spec nicht erkannt: {spec!r} (z. B. '<alt_r>' oder 'a')")


def _safe(callback: Callable[[], None]) -> None:
    try:
        callback()
    except Exception as exc:  # Worker-Thread darf nicht sterben
        print(f"[hotkeys] callback error: {exc}", flush=True)


class EditTrigger:
    """Leertaste halten bei markiertem Text -> Bearbeiten-Aufnahme (läuft im Event-Tap).

    Zustände: "idle"; "pending" (Leertaste unten, Text markiert, Haltezeit läuft, Leertaste
    zurückgehalten); "active" (Aufnahme läuft bis zum Loslassen).
    - Kein markierter Text oder Leertaste mit ⌘/⌃/⌥/⇧: Event geht unverändert durch.
    - Losgelassen vor Ablauf der Haltezeit: das zurückgehaltene Leerzeichen wird nachgeschickt (ersetzt
      die Markierung wie gewohnt).
    - Andere Taste während "pending" (schnelles Tippen): erst das Leerzeichen, dann diese Taste.
    - Auto-Repeat der gehaltenen Leertaste wird verschluckt.

    `selection()` fragt die Markierung ab (context.selected_text) und muss schnell sein; `dispatch` reiht die
    Callbacks auf dem Worker-Thread ein. `on_start(text)` bekommt den markierten Text.
    """

    def __init__(
        self,
        selection: Callable[[], "str | None"],
        on_start: Callable[[str], None],
        on_stop: Callable[[], None],
        hold_s: float = DEFAULT_EDIT_HOLD_S,
        post: Callable[[object], None] | None = None,
        timer_factory: Callable[..., threading.Timer] = threading.Timer,
    ) -> None:
        self._selection = selection
        self._on_start = on_start
        self._on_stop = on_stop
        self.hold_s = hold_s
        self._post = post or _post_event
        self._timer_factory = timer_factory
        self._dispatch: Callable[[Callable[[], None]], None] = _safe
        self._lock = threading.Lock()
        self._state = "idle"
        self._text = ""
        self._timer: threading.Timer | None = None

    @property
    def state(self) -> str:
        return self._state

    def intercept(self, event_type, event):  # noqa: ANN001, ANN201
        """darwin_intercept von pynput: Event zurückgeben = durchlassen, None = verschlucken."""
        try:
            return self._intercept(event_type, event)
        except Exception as exc:  # nie Tastatureingaben verlieren
            print(f"[hotkeys] Bearbeiten-Auslöser: {exc}", flush=True)
            return event

    def _intercept(self, event_type, event):  # noqa: ANN001, ANN202
        import Quartz as Q

        if Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == _SYNTHETIC_MARK:
            return event
        if event_type not in (Q.kCGEventKeyDown, Q.kCGEventKeyUp):
            return event
        is_space = Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode) == SPACE_KEYCODE
        down = event_type == Q.kCGEventKeyDown
        with self._lock:
            state = self._state
            if not is_space:
                if state == "pending" and down:
                    self._cancel_locked()
                    self._post_space()
                    self._post(_marked(Q.CGEventCreateCopy(event)))
                    return None
                return event
            if down:
                if state != "idle":
                    return None   # Auto-Repeat der gehaltenen Leertaste
                mods = (Q.kCGEventFlagMaskCommand | Q.kCGEventFlagMaskControl
                        | Q.kCGEventFlagMaskAlternate | Q.kCGEventFlagMaskShift)
                if Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventAutorepeat) or (
                        Q.CGEventGetFlags(event) & mods):
                    return event
                text = self._selection()
                if not text:
                    return event
                self._state, self._text = "pending", text
                self._timer = self._timer_factory(self.hold_s, self._fire)
                self._timer.daemon = True
                self._timer.start()
                return None
            if state == "pending":
                self._cancel_locked()
                self._post_space()
                return None
            if state == "active":
                self._state = "idle"
                self._dispatch(self._on_stop)
                return None
            return event

    def _fire(self) -> None:
        """Haltezeit abgelaufen (Timer-Thread): Aufnahme starten."""
        with self._lock:
            if self._state != "pending":
                return
            self._state, self._timer = "active", None
            text = self._text
        self._dispatch(lambda: self._on_start(text))

    def _cancel_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._state, self._text = "idle", ""

    def _post_space(self) -> None:
        import Quartz as Q

        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(None, SPACE_KEYCODE, down)
            Q.CGEventSetFlags(ev, 0)
            self._post(_marked(ev))

    def reset(self) -> None:
        """Nach verlorenen Events (Tap-Timeout): eine laufende Aufnahme beenden, Zustand zurück."""
        with self._lock:
            was_active = self._state == "active"
            self._cancel_locked()
        if was_active:
            self._dispatch(self._on_stop)


def _marked(event):  # noqa: ANN001, ANN202
    import Quartz as Q

    Q.CGEventSetIntegerValueField(event, Q.kCGEventSourceUserData, _SYNTHETIC_MARK)
    return event


def _post_event(event) -> None:  # noqa: ANN001
    import Quartz as Q

    Q.CGEventPost(Q.kCGHIDEventTap, event)


class _TapListener(keyboard.Listener):
    """pynput-Listener, der seinen Quartz-Event-Tap festhält.

    pynput hält den Tap nur als lokale Variable in `_run()`; ohne Referenz lässt
    er sich von außen nicht wieder einschalten, wenn macOS ihn wegen Timeout
    deaktiviert hat. Diese Unterklasse fängt ihn beim Erzeugen ab.
    """

    _vox_tap = None

    def _create_event_tap(self):  # noqa: ANN001, ANN201
        tap = super()._create_event_tap()
        self._vox_tap = tap
        return tap


class HotkeyListener:
    """Ein einziger globaler Listener für Push-to-Talk UND die Modus-Combos.

    mode="hold":   Drücken -> on_press, Loslassen -> on_release.
    mode="toggle": jedes Drücken wechselt zwischen on_press und on_release.
    Tasten-Auto-Repeat (gedrückt halten feuert mehrfach 'press') wird dedupliziert.

    combos: {"<cmd>+<shift>+1": callback, ...} — beim Auslösen wird der jeweilige
    Callback aufgerufen (für die Modus-/Sprach-Umschaltung).

    on_tap_recovered: wird gerufen, wenn der Watchdog einen von macOS deaktivierten
    Event-Tap reaktiviert hat. Zu diesem Zeitpunkt sind Tastenevents verloren
    gegangen — insbesondere kann ein 'release' fehlen, die App also in einem
    hängenden Aufnahmezustand stecken.
    """

    def __init__(
        self,
        push_to_talk: str,
        on_press: Callable[[], None],
        on_release: Callable[[], None],
        mode: str = "hold",
        combos: dict[str, Callable[[], None]] | None = None,
        on_tap_recovered: Callable[[], None] | None = None,
        watchdog_interval: float = DEFAULT_WATCHDOG_INTERVAL,
        edit_trigger: EditTrigger | None = None,
    ) -> None:
        self._target = parse_key(push_to_talk)
        self._ptt_press = on_press
        self._ptt_release = on_release
        self._mode = mode if mode in ("hold", "toggle") else "hold"
        self._listener: _TapListener | None = None
        self._held = False   # physische Taste aktuell gedrückt (Auto-Repeat-Schutz)
        self._active = False  # Toggle-Zustand (läuft die Aufnahme?)
        self._on_tap_recovered = on_tap_recovered
        self._watchdog_interval = watchdog_interval
        self._edit = edit_trigger
        if edit_trigger is not None:
            edit_trigger._dispatch = self._dispatch

        # Serielle Abarbeitung der Callbacks außerhalb des Tap-Callbacks.
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._worker: threading.Thread | None = None
        self._watchdog: threading.Thread | None = None
        self._stopping = threading.Event()

        # Combos als pynput-HotKey-Matcher (werden im selben Listener gefüttert).
        self._hotkeys: list[keyboard.HotKey] = []
        for spec, callback in (combos or {}).items():
            self._hotkeys.append(
                keyboard.HotKey(keyboard.HotKey.parse(spec), self._wrap(callback))
            )

    def _wrap(self, callback: Callable[[], None]) -> Callable[[], None]:
        return lambda: self._dispatch(callback)

    def _matches(self, key) -> bool:  # noqa: ANN001
        return key == self._target

    def _canonical(self, key):  # noqa: ANN001
        return self._listener.canonical(key) if self._listener else key

    # --- Callback-Dispatch (hält den Event-Tap-Callback kurz) ---

    def _dispatch(self, callback: Callable[[], None]) -> None:
        """Reiht den Callback auf dem Worker-Thread ein (FIFO, Reihenfolge bleibt).

        Läuft kein Worker (Tests, Listener nicht gestartet), wird direkt ausgeführt.
        """
        if self._worker is not None and self._worker.is_alive():
            self._queue.put(callback)
        else:
            _safe(callback)

    def _work(self) -> None:
        while True:
            callback = self._queue.get()
            if callback is None:  # Stop-Sentinel
                return
            _safe(callback)

    def _join_dispatch(self, timeout: float = 2.0) -> None:
        """Wartet, bis die eingereihten Callbacks abgearbeitet sind (für Tests)."""
        done = threading.Event()
        self._dispatch(done.set)
        done.wait(timeout)

    # --- Listener-Callbacks (laufen im pynput-Thread) ---

    def _on_press(self, key) -> None:  # noqa: ANN001
        canonical = self._canonical(key)
        for hotkey in self._hotkeys:
            hotkey.press(canonical)
        if self._matches(key) and not self._held:
            self._held = True
            if self._mode == "toggle":
                self._active = not self._active
                self._dispatch(self._ptt_press if self._active else self._ptt_release)
            else:
                self._dispatch(self._ptt_press)

    def _on_release(self, key) -> None:  # noqa: ANN001
        canonical = self._canonical(key)
        for hotkey in self._hotkeys:
            hotkey.release(canonical)
        if self._matches(key):
            self._held = False
            if self._mode == "hold":
                self._dispatch(self._ptt_release)

    # --- Event-Tap-Watchdog ---

    def tap_enabled(self) -> bool | None:
        """True/False, ob der Event-Tap aktiv ist; None, wenn nicht feststellbar."""
        listener = self._listener
        tap = getattr(listener, "_vox_tap", None) if listener is not None else None
        if tap is None:
            return None
        try:
            import Quartz

            return bool(Quartz.CGEventTapIsEnabled(tap))
        except Exception:
            return None

    def reenable_tap(self) -> bool:
        """Schaltet einen deaktivierten Event-Tap wieder ein. True bei Erfolg."""
        listener = self._listener
        tap = getattr(listener, "_vox_tap", None) if listener is not None else None
        if tap is None:
            return False
        try:
            import Quartz

            Quartz.CGEventTapEnable(tap, True)
            return bool(Quartz.CGEventTapIsEnabled(tap))
        except Exception as exc:
            print(f"[hotkeys] Event-Tap konnte nicht reaktiviert werden: {exc}", flush=True)
            return False

    def _watch(self) -> None:
        """Prüft periodisch, ob macOS den Event-Tap deaktiviert hat, und heilt ihn."""
        while not self._stopping.wait(self._watchdog_interval):
            if self.tap_enabled() is not False:
                continue
            print(
                "[hotkeys] Event-Tap war deaktiviert (macOS-Timeout) — reaktiviere …",
                flush=True,
            )
            if self.reenable_tap():
                if self._edit is not None:
                    self._edit.reset()
                if self._on_tap_recovered is not None:
                    # Events sind verloren gegangen; ein fehlendes 'release' würde die
                    # Aufnahme sonst ewig weiterlaufen lassen.
                    self._held = False
                    self._dispatch(self._on_tap_recovered)

    # --- Lifecycle ---

    def start(self) -> None:
        """Startet Worker, globalen Listener und Watchdog (nicht blockierend)."""
        if self._listener is not None:
            return
        self._stopping.clear()
        self._worker = threading.Thread(target=self._work, daemon=True, name="voxprompt-hotkeys")
        self._worker.start()
        extra = {}
        if self._edit is not None:
            # Aktiver Tap (darf die Leertaste zurückhalten). Ohne "Bedienungshilfen" ließe macOS ihn
            # gar nicht erst anlegen, und Push-to-Talk wäre mit weg -> dann nur lauschen.
            from voxprompt import context

            if context.accessibility_trusted():
                extra["darwin_intercept"] = self._edit.intercept
            else:
                print("[hotkeys] Bearbeiten mit der Leertaste aus: Bedienungshilfen fehlen", flush=True)
        self._listener = _TapListener(
            on_press=self._on_press,
            on_release=self._on_release,
            **extra,
        )
        self._listener.start()
        if self._watchdog_interval > 0:
            self._watchdog = threading.Thread(
                target=self._watch, daemon=True, name="voxprompt-tap-watchdog"
            )
            self._watchdog.start()

    def stop(self) -> None:
        """Stoppt Listener, Watchdog und Worker."""
        self._stopping.set()
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
        if self._worker is not None:
            self._queue.put(None)
            self._worker = None
        self._watchdog = None
