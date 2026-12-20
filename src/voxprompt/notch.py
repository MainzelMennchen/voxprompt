"""Statusanzeige an der Notch (Prototyp, Option B, im Stil der Dynamic Island).

Zeigt den Diktat-Status dort, wo man ihn auch bei ausgeblendeter Menüleiste sieht
(Vollbild-Apps, Terminal): eine schwarze Form, die aus der Notch herauswächst.

    Taste gedrückt      -> klappt kurz auf ("Aufnahme"), dann kompakt: links das
                           Aufnahme-Symbol, rechts roter Punkt + Dauer. Mit Live-Text
                           klappt sie weiter auf und zeigt die letzten erkannten Worte.
    Verarbeitung        -> kompakt: Denkwolke + drei pulsierende Punkte (kein Text)
    fertig              -> klappt kurz auf mit Haken ("Text bereit · ⌘V"), dann
                           kompakt: Haken + "⌘V"
    ⌘V gedrückt         -> zieht sich in die Notch zurück und verschwindet

Zwei Teile: IslandModel entscheidet rein aus Zeit und App-Zustand, was zu sehen ist
(ohne AppKit, testbar). NotchIsland zeichnet das mit AppKit in ein Fenster, das nie
den Fokus nimmt (sonst landete ⌘V im falschen Fenster), über Vollbild-Apps und auf
allen Schreibtischen liegt und Mausklicks durchlässt.

Ohne Notch (externer Monitor, ältere Macs) erscheint dieselbe Form oben in der Mitte.
"""

from __future__ import annotations

import contextlib

import threading
from dataclasses import dataclass

# --- Zeiten (Sekunden) ---
INTRO_S = 1.2          # so lange ist die Anzeige nach dem Drücken der Taste aufgeklappt
DONE_EXPANDED_S = 1.6  # so lange ist "Text bereit" mit großem Haken aufgeklappt
DONE_TIMEOUT_S = 30.0  # spätestens dann verschwindet der Hinweis, auch ohne ⌘V
MIN_CHECK_S = 0.9      # der Haken bleibt mindestens so lange (schnelles ⌘V, Auto-Paste)
NOTHING_S = 1.8        # "Keine Sprache erkannt" / Fehler

# --- Maße (Punkte) ---
WING = 92              # Breite links und rechts neben der Notch (kompakt)
EXPANDED_EXTRA_H = 46  # so weit klappt die Form unter die Notch auf
EXPANDED_MIN_W = 320
# Ohne Notch: kompakt genau so hoch wie die Menüleiste (wirkt wie ein Teil von ihr),
# aufgeklappt eine flache Kapsel mit mittig sitzendem Inhalt (kein leerer Streifen
# oben, wo sonst die Notch wäre).
BAR_FALLBACK_H = 24    # Menüleistenhöhe, falls sie nicht ermittelbar ist (ausgeblendet)
FLAT_EXPANDED_H = 50   # Höhe aufgeklappt ohne Notch
DOT_S, DOT_GAP = 5, 4  # "arbeitet"-Punkte (Durchmesser, Abstand)
LIVE_EXTRA_H = 82      # Live-Text: so weit klappt die Form unter die Notch auf (zwei Zeilen)
LIVE_MIN_W = 440
LIVE_FLAT_H = 82       # Live-Text ohne Notch
LIVE_CHARS = 110       # so viele Zeichen vom Ende des Live-Textes passen in zwei Zeilen
DOTS_W = 3 * DOT_S + 2 * DOT_GAP

@dataclass(frozen=True)
class IslandState:
    kind: str            # hidden | recording | processing | done | raw | nothing
    expanded: bool = False
    title: str = ""      # großer Text (aufgeklappt)
    detail: str = ""     # rechts (kompakt) bzw. Untertitel (aufgeklappt)
    text: str = ""       # Live-Text während der Aufnahme (leer = keiner)


HIDDEN = IslandState("hidden")


class IslandModel:
    """Entscheidet aus App-Zustand und Zeit, was die Anzeige zeigt.

    Wird aus mehreren Threads gefüttert (Pipeline, Tasten-Listener) und vom
    UI-Timer auf dem Main-Thread abgefragt; deshalb mit Lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rec_start: float | None = None
        self._result: tuple[str, float, str, str] | None = None  # kind, Zeit, Titel, Detail
        self._pasted_at: float | None = None

    def result(self, kind: str, now: float, title: str, detail: str = "") -> None:
        """Ein Diktat ist fertig: kind = done | raw | nothing."""
        with self._lock:
            self._result = (kind, now, title, detail)
            self._pasted_at = None

    def pasted(self, now: float) -> None:
        """⌘V wurde gedrückt (oder automatisch eingefügt)."""
        with self._lock:
            if self._result is not None and now >= self._result[1]:
                self._pasted_at = now

    def state(self, now: float, recording: bool, rec_seconds: float = 0.0,
              phase: str | None = None, rec_title: str = "Aufnahme",
              live_text: str = "") -> IslandState:
        with self._lock:
            if recording:
                if self._rec_start is None:
                    self._rec_start = now
                    self._result = None  # neues Diktat: alter Hinweis ist erledigt
                secs = int(rec_seconds)
                duration = f"{secs // 60}:{secs % 60:02d}"
                if live_text:
                    return IslandState("recording", True, rec_title, duration, live_text)
                return IslandState("recording", now - self._rec_start < INTRO_S,
                                   rec_title, duration)
            self._rec_start = None
            if phase:
                # Bewusst ohne Text: rechts laufen nur drei Punkte (siehe NotchIsland).
                return IslandState("processing", False, "Verarbeite")
            if self._result is None:
                return HIDDEN
            kind, at, title, detail = self._result
            age = now - at
            if kind == "nothing":
                if age < NOTHING_S:
                    return IslandState("nothing", True, title, detail)
                self._result = None
                return HIDDEN
            if age >= DONE_TIMEOUT_S or (self._pasted_at is not None and age >= MIN_CHECK_S):
                self._result = None
                return HIDDEN
            # Schon eingefügt: den Haken noch kurz zeigen, ohne "⌘V"-Hinweis.
            if self._pasted_at is not None:
                return IslandState(kind, True, title, "")
            return IslandState(kind, age < DONE_EXPANDED_S, title, detail)


# --- Geometrie (rein, testbar) ---


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float


def island_rects(screen: Rect, notch_w: float, notch_h: float,
                 bar_h: float = BAR_FALLBACK_H) -> dict[str, Rect]:
    """Rechtecke der Form in Bildschirmkoordinaten (Ursprung unten links, wie AppKit).

    Mit Notch:
      hidden   = genau die Notch (die schwarze Form verschmilzt mit ihr)
      compact  = Notch + je WING links und rechts
      expanded = breiter und EXPANDED_EXTRA_H tiefer
    Ohne Notch (notch_w = 0; bar_h = Höhe der Menüleiste):
      hidden   = Breite 0 oben in der Mitte (die Form wächst aus einem Punkt)
      compact  = 2 * WING breit, genau so hoch wie die Menüleiste
      expanded = flach (FLAT_EXPANDED_H), Inhalt mittig
    live (beide Fälle) = breiter und tiefer als expanded, Platz für zwei Zeilen Live-Text
    """
    has_notch = notch_w > 0
    h = notch_h if has_notch else bar_h
    top = screen.y + screen.h
    cx = screen.x + screen.w / 2

    def centered(w: float, hh: float) -> Rect:
        return Rect(cx - w / 2, top - hh, w, hh)

    compact_w = notch_w + 2 * WING
    expanded_w = max(EXPANDED_MIN_W, compact_w + 60)
    live_w = max(LIVE_MIN_W, compact_w + 140)
    return {
        "hidden": centered(notch_w, h),
        "compact": centered(compact_w, h),
        "expanded": centered(expanded_w, h + EXPANDED_EXTRA_H if has_notch else FLAT_EXPANDED_H),
        "live": centered(live_w, h + LIVE_EXTRA_H if has_notch else LIVE_FLAT_H),
    }


# --- AppKit-Anzeige ---


def _notch_geometry(screen) -> tuple[float, float]:  # noqa: ANN001
    """(Breite, Höhe) der Notch eines NSScreen; (0, 0) ohne Notch."""
    try:
        top = screen.safeAreaInsets().top
        if top <= 0:
            return 0.0, 0.0
        left = screen.auxiliaryTopLeftArea()
        right = screen.auxiliaryTopRightArea()
        width = screen.frame().size.width - left.size.width - right.size.width
        return max(0.0, width), float(top)
    except AttributeError:  # macOS < 12
        return 0.0, 0.0


def _menu_bar_height(screen) -> float:  # noqa: ANN001
    """Höhe der Menüleiste eines NSScreen (ohne Notch); BAR_FALLBACK_H, falls ausgeblendet."""
    try:
        f, v = screen.frame(), screen.visibleFrame()
        bar = (f.origin.y + f.size.height) - (v.origin.y + v.size.height)
    except AttributeError:
        return BAR_FALLBACK_H
    return float(bar) if 16 <= bar <= 40 else BAR_FALLBACK_H


class NotchIsland:
    """Zeichnet IslandState an der Notch. Nur auf dem Main-Thread benutzen."""

    def __init__(self, icon_paths: dict[str, str | None], stay_ordered: bool = True) -> None:
        """stay_ordered: Fenster nie wegnehmen, nur unsichtbar machen, und nach jedem Wechsel
        von Schreibtisch oder Vollbild-App wieder nach vorn holen. Ein weggenommenes Fenster
        erscheint sonst nicht über Apps im Vollbild (es bleibt dem alten Schreibtisch zugeordnet).
        """
        import AppKit
        import objc
        from Quartz import CABasicAnimation, CACurrentMediaTime, CAMediaTimingFunction

        self._AppKit = AppKit
        self._CABasicAnimation = CABasicAnimation
        self._CAMediaTimingFunction = CAMediaTimingFunction
        self._CACurrentMediaTime = CACurrentMediaTime
        self._shown_key: tuple | None = None
        self._screen_key: tuple | None = None
        self._stay_ordered = stay_ordered
        self._space_observer = None
        self._observers: list = []
        # Nach Aufwachen oder Bildschirmwechsel: Fenster neu aufbauen lassen (die App fragt
        # needs_rebuild ab). Nach Stunden mit Ruhezustand zeigte das alte Fenster sonst
        # manchmal nichts mehr über Apps im Vollbild, bis zum Neustart.
        self.needs_rebuild = False

        panel_cls = _panel_class(AppKit, objc)
        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        self._panel = panel_cls.alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 10, 10), style, AppKit.NSBackingStoreBuffered, False
        )
        p = self._panel
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(False)
        p.setIgnoresMouseEvents_(True)
        p.setLevel_(AppKit.NSMainMenuWindowLevel + 3)  # über Menüleiste und Notch
        p.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorStationary
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorIgnoresCycle
        )
        p.setHidesOnDeactivate_(False)
        p.setReleasedWhenClosed_(False)

        root = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 10, 10))
        root.setWantsLayer_(True)
        p.setContentView_(root)

        # Die schwarze Form; untere Ecken rund, oben bündig mit dem Bildschirmrand.
        self._island = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 10, 10))
        self._island.setWantsLayer_(True)
        layer = self._island.layer()
        layer.setBackgroundColor_(AppKit.NSColor.blackColor().CGColor())
        layer.setMaskedCorners_(1 | 2)  # kCALayerMinXMinYCorner | kCALayerMaxXMinYCorner
        layer.setMasksToBounds_(True)
        root.addSubview_(self._island)

        white = AppKit.NSColor.whiteColor()
        self._icons = {}
        for state, path in icon_paths.items():
            img = AppKit.NSImage.alloc().initWithContentsOfFile_(path) if path else None
            if img is not None:
                img.setTemplate_(True)
            self._icons[state] = img
        check = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "checkmark.circle.fill", "fertig")
        warn = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "exclamationmark.circle.fill", "Hinweis")
        self._icons["check"], self._icons["warn"] = check, warn

        self._icon = AppKit.NSImageView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 18, 18))
        self._icon.setImageScaling_(AppKit.NSImageScaleProportionallyUpOrDown)
        self._icon.setContentTintColor_(white)
        self._island.addSubview_(self._icon)

        self._title = self._label(AppKit.NSFont.systemFontOfSize_weight_(15, AppKit.NSFontWeightSemibold))
        self._detail = self._label(AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(
            13, AppKit.NSFontWeightMedium))
        self._island.addSubview_(self._title)
        self._island.addSubview_(self._detail)

        # Live-Text: zwei Zeilen unter Symbol und Dauer, das Ende des bisher Gesagten.
        self._live = AppKit.NSTextField.wrappingLabelWithString_("")
        self._live.setFont_(AppKit.NSFont.systemFontOfSize_weight_(13, AppKit.NSFontWeightRegular))
        self._live.setTextColor_(AppKit.NSColor.colorWithWhite_alpha_(1.0, 0.88))
        self._live.setMaximumNumberOfLines_(2)
        self._live.setLineBreakMode_(AppKit.NSLineBreakByWordWrapping)   # gekürzt wird vorn (_tail)
        self._live.setAlphaValue_(0.0)
        self._island.addSubview_(self._live)

        self._dot = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 8, 8))
        self._dot.setWantsLayer_(True)
        self._dot.layer().setBackgroundColor_(AppKit.NSColor.systemRedColor().CGColor())
        self._dot.layer().setCornerRadius_(4)
        self._island.addSubview_(self._dot)

        # "Arbeitet": drei Punkte, die nacheinander aufleuchten (statt Phasentext).
        self._dots = AppKit.NSView.alloc().initWithFrame_(
            AppKit.NSMakeRect(0, 0, DOTS_W, DOT_S))
        self._dots.setWantsLayer_(True)
        for i in range(3):
            d = AppKit.NSView.alloc().initWithFrame_(
                AppKit.NSMakeRect(i * (DOT_S + DOT_GAP), 0, DOT_S, DOT_S))
            d.setWantsLayer_(True)
            d.layer().setBackgroundColor_(white.CGColor())
            d.layer().setCornerRadius_(DOT_S / 2)
            d.layer().setOpacity_(0.3)
            self._dots.addSubview_(d)
        self._island.addSubview_(self._dots)

        self._rects: dict[str, Rect] = {}
        self._origin = (0.0, 0.0)
        self._has_notch = False
        self._place()
        self._apply(HIDDEN, animate=False)
        if stay_ordered:
            self._panel.orderFrontRegardless()  # unsichtbar (Form transparent), aber da
            center = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
            self._space_observer = center.addObserverForName_object_queue_usingBlock_(
                AppKit.NSWorkspaceActiveSpaceDidChangeNotification, None,
                AppKit.NSOperationQueue.mainQueue(), self._on_space_change)
        main = AppKit.NSOperationQueue.mainQueue()
        ws_center = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
        self._observers.append((ws_center, ws_center.addObserverForName_object_queue_usingBlock_(
            AppKit.NSWorkspaceDidWakeNotification, None, main, self._request_rebuild)))
        app_center = AppKit.NSNotificationCenter.defaultCenter()
        self._observers.append((app_center, app_center.addObserverForName_object_queue_usingBlock_(
            AppKit.NSApplicationDidChangeScreenParametersNotification, None, main,
            self._request_rebuild)))

    def _request_rebuild(self, _note) -> None:  # noqa: ANN001
        self.needs_rebuild = True

    def check(self) -> tuple[bool, str]:
        """Nach dem Einblenden: (ok, Werte fürs Log). ok, wenn macOS das Fenster eingeblendet
        und auf dem aktuellen Bereich meldet. Die Verdeckung meldet macOS nicht immer
        zuverlässig; sie steht nur im Text."""
        p = self._panel
        on_space = bool(p.isVisible() and p.isOnActiveSpace())
        visible_bit = bool(p.occlusionState() & self._AppKit.NSWindowOcclusionStateVisible)
        f = p.frame()
        info = (f"isVisible={p.isVisible()} isOnActiveSpace={p.isOnActiveSpace()} "
                f"occlusionVisible={visible_bit} frame=({f.origin.x:.0f},{f.origin.y:.0f},"
                f"{f.size.width:.0f}x{f.size.height:.0f}) level={p.level()}")
        return on_space, ("" if visible_bit else info)

    def _on_space_change(self, _note) -> None:  # noqa: ANN001
        """Neuer Schreibtisch oder Vollbild-App: Fenster dort wieder einreihen."""
        with contextlib.suppress(Exception):
            self._panel.orderFrontRegardless()

    def _label(self, font):  # noqa: ANN001, ANN202
        AppKit = self._AppKit
        t = AppKit.NSTextField.labelWithString_("")
        t.setFont_(font)
        t.setTextColor_(AppKit.NSColor.whiteColor())
        t.setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        return t

    # --- Platzierung ---

    def close(self) -> None:
        """Fenster endgültig schließen (vor einem Neuaufbau nach einem Fehler)."""
        if self._space_observer is not None:
            self._AppKit.NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(
                self._space_observer)
            self._space_observer = None
        for center, token in self._observers:
            center.removeObserver_(token)
        self._observers = []
        self._panel.orderOut_(None)
        self._panel.close()

    def _target_screen(self):  # noqa: ANN202
        """Bildschirm mit dem Mauszeiger (dort schaut man meist hin)."""
        AppKit = self._AppKit
        mouse = AppKit.NSEvent.mouseLocation()
        for screen in AppKit.NSScreen.screens():
            if AppKit.NSMouseInRect(mouse, screen.frame(), False):
                return screen
        return AppKit.NSScreen.mainScreen()

    def _place(self) -> None:
        AppKit = self._AppKit
        screen = self._target_screen()
        if screen is None:
            return
        f = screen.frame()
        notch_w, notch_h = _notch_geometry(screen)
        bar_h = 0.0 if notch_w > 0 else _menu_bar_height(screen)
        key = (f.origin.x, f.origin.y, f.size.width, f.size.height, notch_w, notch_h, bar_h)
        if key == self._screen_key:
            return
        self._screen_key = key
        self._has_notch = notch_w > 0
        rects = island_rects(Rect(f.origin.x, f.origin.y, f.size.width, f.size.height),
                             notch_w, notch_h, bar_h or BAR_FALLBACK_H)
        big = rects["live"]   # die größte Form
        # Fenster = größte Form (+ Rand); die Form bewegt sich darin.
        win = Rect(big.x - 10, big.y, big.w + 20, big.h)
        self._panel.setFrame_display_(AppKit.NSMakeRect(win.x, win.y, win.w, win.h), True)
        self._origin = (win.x, win.y)
        self._rects = rects
        self._shown_key = None  # nach Bildschirmwechsel neu aufbauen

    def _local(self, r: Rect):  # noqa: ANN202
        return self._AppKit.NSMakeRect(r.x - self._origin[0], r.y - self._origin[1], r.w, r.h)

    # --- Darstellung ---

    def render(self, state: IslandState) -> None:
        """Vom UI-Timer aufgerufen (Main-Thread). Animiert nur bei Zustandswechsel."""
        if state.kind != "hidden" and self._shown_key in (None, ("hidden", False, False)):
            self._place()  # beim Einblenden den Bildschirm mit dem Mauszeiger nehmen
        key = (state.kind, state.expanded, bool(state.text))
        if key == self._shown_key:
            self._detail.setStringValue_(state.detail)  # z. B. die laufende Dauer
            if state.text:
                self._live.setStringValue_(_tail(state.text, LIVE_CHARS))
            return
        self._apply(state, animate=self._shown_key is not None)
        self._shown_key = key

    def _apply(self, state: IslandState, animate: bool) -> None:
        AppKit = self._AppKit
        hidden = state.kind == "hidden"
        live = bool(state.text) and not hidden
        rect = self._rects.get("hidden" if hidden else "live" if live
                               else "expanded" if state.expanded else "compact")
        if rect is None:
            return
        if not hidden:
            self._panel.orderFrontRegardless()
        island = self._local(rect)
        w, h = rect.w, rect.h
        notch_h = self._rects["hidden"].h
        notch_w = self._rects["hidden"].w

        # Inhalt
        icon_key = {"recording": "recording", "processing": "thinking", "done": "check",
                    "raw": "warn", "nothing": "warn"}.get(state.kind)
        tint = {"done": AppKit.NSColor.systemGreenColor(), "raw": AppKit.NSColor.systemOrangeColor(),
                "nothing": AppKit.NSColor.systemOrangeColor()}.get(state.kind,
                                                                   AppKit.NSColor.whiteColor())
        if icon_key:
            self._icon.setImage_(self._icons.get(icon_key))
            self._icon.setContentTintColor_(tint)
        self._title.setStringValue_(state.title)
        self._detail.setStringValue_(state.detail)
        self._detail.setAlignment_(AppKit.NSTextAlignmentRight)
        if live:
            self._live.setStringValue_(_tail(state.text, LIVE_CHARS))
        live_f = AppKit.NSMakeRect(18, -60, max(10, w - 36), 36)   # ausgeblendet
        live_alpha = 0.0

        if live:
            # Oben im Streifen unter der Notch: Symbol, „Aufnahme“, roter Punkt + Dauer rechts;
            # darunter zwei Zeilen Live-Text.
            band = h - notch_h if self._has_notch else h
            row_y = band - 30
            icon_s = 18
            icon_f = AppKit.NSMakeRect(18, row_y, icon_s, icon_s)
            title_f = AppKit.NSMakeRect(18 + icon_s + 8, row_y - 1, w * 0.45, 20)
            detail_f = AppKit.NSMakeRect(w * 0.5, row_y, w * 0.5 - 20, 18)
            dot_f = AppKit.NSMakeRect(w - 20 - 8 - 40, row_y + 5, 8, 8)
            dots_f = AppKit.NSMakeRect(w - 20 - DOTS_W, row_y + 6, DOTS_W, DOT_S)
            live_f = AppKit.NSMakeRect(18, 13, w - 36, row_y - 18)
            radius = 22 if self._has_notch else 18
            title_alpha, dot_alpha, dots_alpha, live_alpha = 1.0, 1.0, 0.0, 1.0
        elif state.expanded:
            # Mit Notch: Inhalt im Streifen unter ihr. Ohne Notch: mittig in der
            # ganzen (flachen) Form. Großes Symbol links, Titel daneben, Detail rechts.
            band = h - notch_h if self._has_notch else h
            icon_s = 26
            icon_f = AppKit.NSMakeRect(18, (band - icon_s) / 2, icon_s, icon_s)
            title_f = AppKit.NSMakeRect(18 + icon_s + 10, (band - 20) / 2, w * 0.45, 20)
            detail_f = AppKit.NSMakeRect(w * 0.45, (band - 18) / 2, w * 0.55 - 20, 18)
            dot_f = AppKit.NSMakeRect(w - 20 - 8, band - 14, 8, 8)
            dots_f = AppKit.NSMakeRect(w - 20 - DOTS_W, (band - DOT_S) / 2, DOTS_W, DOT_S)
            radius = 22 if self._has_notch else 18
            title_alpha, dot_alpha, dots_alpha = 1.0, 0.0, 0.0
        else:
            # Kompakt: Symbol im linken Flügel, Detail im rechten (die Mitte ist die Kamera).
            wing = (w - notch_w) / 2 if self._has_notch else w / 2
            icon_s = min(18, h - 6)  # in der niedrigeren Menüleiste etwas kleiner
            icon_f = AppKit.NSMakeRect((wing - icon_s) / 2 + 4, (h - icon_s) / 2, icon_s, icon_s)
            right_x = w - wing
            show_dot = state.kind == "recording"
            dot_f = AppKit.NSMakeRect(right_x + 8, (h - 8) / 2, 8, 8)
            dx = 22 if show_dot else 6
            detail_f = AppKit.NSMakeRect(right_x + dx, (h - 18) / 2, wing - dx - 12, 18)
            title_f = AppKit.NSMakeRect(icon_f.origin.x, -30, 10, 20)  # ausgeblendet
            # Punkte spiegelbildlich zum Symbol links: mittig im rechten Flügel.
            dots_f = AppKit.NSMakeRect(right_x + (wing - DOTS_W) / 2 - 4, (h - DOT_S) / 2,
                                       DOTS_W, DOT_S)
            radius = min(12.0, h / 2)
            title_alpha, dot_alpha = 0.0, 1.0 if show_dot else 0.0
            dots_alpha = 1.0 if state.kind == "processing" else 0.0
        content_alpha = 0.0 if hidden else 1.0

        if not hidden:
            self._island.setAlphaValue_(1.0)

        def change() -> None:
            target = (lambda v: v.animator()) if animate else (lambda v: v)
            target(self._island).setFrame_(island)
            target(self._icon).setFrame_(icon_f)
            target(self._title).setFrame_(title_f)
            target(self._detail).setFrame_(detail_f)
            target(self._dot).setFrame_(dot_f)
            target(self._dots).setFrame_(dots_f)
            target(self._live).setFrame_(live_f)
            target(self._live).setAlphaValue_(content_alpha * live_alpha)
            target(self._dots).setAlphaValue_(content_alpha * dots_alpha)
            target(self._icon).setAlphaValue_(content_alpha)
            target(self._title).setAlphaValue_(content_alpha * title_alpha)
            target(self._detail).setAlphaValue_(content_alpha)
            target(self._dot).setAlphaValue_(content_alpha * dot_alpha)
            self._island.layer().setCornerRadius_(radius)

        def finished() -> None:
            # Eingeklappt: Form ganz weg (mit Notch läge sonst Schwarz auf Schwarz,
            # bei kleinen Abweichungen als Rand sichtbar) und Fenster aus.
            if hidden and self._shown_key == ("hidden", False, False):
                self._island.setAlphaValue_(0.0)
                if not self._stay_ordered:
                    self._panel.orderOut_(None)

        self._pulse(state.kind == "recording")
        self._wave(state.kind == "processing")
        if not animate:
            change()
            if hidden:
                self._island.setAlphaValue_(0.0)
                if not self._stay_ordered:
                    self._panel.orderOut_(None)
            return

        timing = (self._CAMediaTimingFunction.functionWithControlPoints____(0.34, 1.4, 0.64, 1.0)
                  if not hidden else self._CAMediaTimingFunction.functionWithName_("easeIn"))

        def group(ctx) -> None:  # noqa: ANN001
            ctx.setDuration_(0.45 if not hidden else 0.3)
            ctx.setAllowsImplicitAnimation_(True)
            ctx.setTimingFunction_(timing)  # leichtes Überschwingen wie die Dynamic Island
            change()

        AppKit.NSAnimationContext.runAnimationGroup_completionHandler_(group, finished)

    def _pulse(self, on: bool) -> None:
        layer = self._dot.layer()
        if on:
            if layer.animationForKey_("puls") is None:
                a = self._CABasicAnimation.animationWithKeyPath_("opacity")
                a.setFromValue_(1.0)
                a.setToValue_(0.25)
                a.setDuration_(0.7)
                a.setAutoreverses_(True)
                a.setRepeatCount_(1e9)
                layer.addAnimation_forKey_(a, "puls")
        else:
            layer.removeAnimationForKey_("puls")

    def _wave(self, on: bool) -> None:
        """Die drei Punkte leuchten nacheinander auf (Welle von links nach rechts)."""
        start = self._CACurrentMediaTime()
        for i, d in enumerate(self._dots.subviews()):
            layer = d.layer()
            if not on:
                layer.removeAnimationForKey_("welle")
            elif layer.animationForKey_("welle") is None:
                a = self._CABasicAnimation.animationWithKeyPath_("opacity")
                a.setFromValue_(0.3)
                a.setToValue_(1.0)
                a.setDuration_(0.45)
                a.setAutoreverses_(True)
                a.setRepeatCount_(1e9)
                a.setBeginTime_(start + i * 0.18)
                a.setFillMode_("backwards")
                a.setTimingFunction_(self._CAMediaTimingFunction.functionWithName_("easeInEaseOut"))
                layer.addAnimation_forKey_(a, "welle")


def _tail(text: str, max_chars: int) -> str:
    from voxprompt.live import tail

    return tail(text, max_chars)


_PANEL_CLASS = None


def _panel_class(AppKit, objc):  # noqa: ANN001, ANN202
    """NSPanel, das nie Fokus nimmt und über der Menüleiste liegen darf."""
    global _PANEL_CLASS
    if _PANEL_CLASS is not None:
        return _PANEL_CLASS

    class VoxNotchPanel(AppKit.NSPanel):
        def canBecomeKeyWindow(self):  # noqa: N802
            return False

        def canBecomeMainWindow(self):  # noqa: N802
            return False

        def constrainFrameRect_toScreen_(self, rect, screen):  # noqa: N802, ANN001
            return rect  # nicht unter die Menüleiste schieben

    _PANEL_CLASS = VoxNotchPanel
    return _PANEL_CLASS
