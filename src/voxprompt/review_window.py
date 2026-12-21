"""Prüffenster nach dem Diktat: Ergebnis ansehen, korrigieren, mit ↩ einfügen.

Erscheint unter der Notch, sobald ein Diktat fertig ist ([output] review). Es nimmt den Fokus
(zum Tippen nötig); beim Schließen holt die App die vorige App wieder nach vorn.

    ↩        übernehmen: die (korrigierte) Fassung wird eingefügt und als richtig gespeichert
    ⇧↩ / ⌥↩  neue Zeile
    esc      abbrechen: das ursprüngliche Ergebnis bleibt in der Zwischenablage (⌘V)
    ⌘K       im anderen Modus neu erzeugen (Laya lag falsch); wird als Korrektur für Laya protokolliert

Unten schlägt das Fenster Fachwörter aus der Korrektur vor (glossary.suggest_terms):
angehakte kommen beim Übernehmen in die Liste.

Nur auf dem Main-Thread benutzen.
"""

from __future__ import annotations

from typing import Callable

W, H = 580, 300        # Startgröße; die Höhe passt sich dem Text an (MIN_H … MAX_H)
MIN_H, MAX_H = 170, 460
CHROME_H = 94          # Kopfzeile + Fußzeile + Ränder
SUGGEST_DELAY_S = 0.4

_classes: dict = {}


def _make_classes():
    if _classes:
        return _classes
    import AppKit
    import objc
    from Foundation import NSObject

    from voxprompt.glossary_window import edit_key_equivalent

    class VoxReviewPanel(AppKit.NSPanel):
        def canBecomeKeyWindow(self):  # noqa: N802
            return True

        def canBecomeMainWindow(self):  # noqa: N802
            return True

        def constrainFrameRect_toScreen_(self, rect, screen):  # noqa: N802, ANN001
            return rect

        def performKeyEquivalent_(self, event):
            flags = event.modifierFlags() & AppKit.NSEventModifierFlagDeviceIndependentFlagsMask
            if (flags & AppKit.NSEventModifierFlagCommand
                    and (event.charactersIgnoringModifiers() or "").lower() == "k"):
                self.ctrl.switch()
                return True
            if edit_key_equivalent(self, event):
                return True
            return objc.super(VoxReviewPanel, self).performKeyEquivalent_(event)

        def cancelOperation_(self, _sender):  # esc außerhalb des Textfelds
            self.ctrl.cancel()

    class VoxReviewDelegate(NSObject):
        def textView_doCommandBySelector_(self, _tv, sel):  # noqa: N802
            name = str(sel)
            if name == "insertNewline:":
                flags = AppKit.NSApp.currentEvent().modifierFlags() if AppKit.NSApp.currentEvent() else 0
                if flags & (AppKit.NSEventModifierFlagShift | AppKit.NSEventModifierFlagOption):
                    return False   # neue Zeile
                self.ctrl.confirm()
                return True
            if name == "cancelOperation:":
                self.ctrl.cancel()
                return True
            return False

        def textDidChange_(self, _note):
            self.ctrl.changed()

        def suggestTimer_(self, _timer):
            self.ctrl.update_suggestions()

        def switchClicked_(self, _sender):  # noqa: N802
            self.ctrl.switch()

    _classes.update(panel=VoxReviewPanel, delegate=VoxReviewDelegate)
    return _classes


def _target_screen(AppKit):  # noqa: ANN001, ANN202, N803
    mouse = AppKit.NSEvent.mouseLocation()
    for screen in AppKit.NSScreen.screens():
        if AppKit.NSMouseInRect(mouse, screen.frame(), False):
            return screen
    return AppKit.NSScreen.mainScreen()


class ReviewWindow:
    def __init__(self, text: str, header: str, hint: str, suggest_label: str,
                 on_done: Callable[[str | None, list[str]], None],
                 suggest: Callable[[str], list[tuple[str, bool]]] = lambda _t: [],
                 switch_label: str = "", on_switch: Callable[[], None] | None = None):
        """on_done(text, terms): text = übernommene Fassung oder None (abgebrochen).

        on_switch: ⌘K bzw. Knopf unten rechts (switch_label): im anderen Modus neu erzeugen.
        Die App ruft danach set_busy/replace/set_idle auf."""
        import AppKit

        cls = _make_classes()
        self.original = text
        self.on_done = on_done
        self.suggest = suggest
        self.timer = None
        self.closed = False
        self.boxes: list = []
        self.on_switch = on_switch
        self.busy = False

        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        p = cls["panel"].alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, W, H), style, AppKit.NSBackingStoreBuffered, False)
        p.ctrl = self
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(True)
        p.setLevel_(AppKit.NSStatusWindowLevel)
        p.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
        p.setReleasedWhenClosed_(False)
        p.setHidesOnDeactivate_(False)

        # Schwarz wie die Notch-Anzeige, damit beides zusammengehört.
        bg = AppKit.NSView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, W, H))
        bg.setAppearance_(AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
        bg.setWantsLayer_(True)
        bg.layer().setBackgroundColor_(AppKit.NSColor.colorWithWhite_alpha_(0.06, 0.97).CGColor())
        bg.layer().setCornerRadius_(18)
        bg.layer().setMasksToBounds_(True)
        bg.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        p.setContentView_(bg)

        def label(text_, size, weight, alpha=1.0):
            t = AppKit.NSTextField.labelWithString_(text_)
            t.setFont_(AppKit.NSFont.systemFontOfSize_weight_(size, weight))
            t.setTextColor_(AppKit.NSColor.colorWithWhite_alpha_(1.0, alpha))
            return t

        head = self.head = label(header, 13, AppKit.NSFontWeightSemibold)
        head.setFrame_(AppKit.NSMakeRect(20, H - 34, W * 0.5, 18))
        head.setAutoresizingMask_(AppKit.NSViewMinYMargin)
        bg.addSubview_(head)
        keys = label(hint, 11, AppKit.NSFontWeightMedium, 0.55)
        keys.setAlignment_(AppKit.NSTextAlignmentRight)
        keys.setFrame_(AppKit.NSMakeRect(W * 0.35, H - 33, W * 0.65 - 20, 16))
        keys.setAutoresizingMask_(AppKit.NSViewMinYMargin)
        bg.addSubview_(keys)

        scroll = AppKit.NSScrollView.alloc().initWithFrame_(AppKit.NSMakeRect(14, 50, W - 28, H - 94))
        scroll.setHasVerticalScroller_(True)
        scroll.setDrawsBackground_(False)
        scroll.setBorderType_(AppKit.NSNoBorder)
        scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        size = scroll.contentSize()
        tv = AppKit.NSTextView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, size.width, size.height))
        tv.setRichText_(False)
        tv.setAllowsUndo_(True)
        tv.setDrawsBackground_(False)
        tv.setTextColor_(AppKit.NSColor.whiteColor())
        tv.setInsertionPointColor_(AppKit.NSColor.whiteColor())
        tv.setFont_(AppKit.NSFont.systemFontOfSize_(14))
        tv.setTextContainerInset_(AppKit.NSMakeSize(6, 4))
        for setter in ("setAutomaticQuoteSubstitutionEnabled_", "setAutomaticDashSubstitutionEnabled_",
                       "setAutomaticTextReplacementEnabled_", "setAutomaticSpellingCorrectionEnabled_"):
            getattr(tv, setter)(False)
        tv.setVerticallyResizable_(True)
        tv.setAutoresizingMask_(AppKit.NSViewWidthSizable)
        tv.textContainer().setWidthTracksTextView_(True)
        tv.setString_(text)
        tv.setTypingAttributes_({AppKit.NSForegroundColorAttributeName: AppKit.NSColor.whiteColor(),
                                 AppKit.NSFontAttributeName: AppKit.NSFont.systemFontOfSize_(14)})
        scroll.setDocumentView_(tv)
        bg.addSubview_(scroll)

        sep = AppKit.NSBox.alloc().initWithFrame_(AppKit.NSMakeRect(20, 44, W - 40, 1))
        sep.setBoxType_(AppKit.NSBoxSeparator)
        sep.setAutoresizingMask_(AppKit.NSViewMaxYMargin)
        bg.addSubview_(sep)
        self.suggest_label = label(suggest_label, 11, AppKit.NSFontWeightMedium, 0.55)
        self.suggest_label.setFrame_(AppKit.NSMakeRect(20, 15, 150, 16))
        self.suggest_label.setHidden_(True)
        bg.addSubview_(self.suggest_label)

        d = cls["delegate"].alloc().init()
        d.ctrl = self
        tv.setDelegate_(d)
        self.panel, self.text, self.bg, self.delegate = p, tv, bg, d

        # Unten rechts: im anderen Modus neu erzeugen (⌘K)
        self.switch_btn = None
        self.right_edge = W - 20   # bis hier dürfen Fachwort-Vorschläge reichen
        if on_switch is not None and switch_label:
            b = AppKit.NSButton.buttonWithTitle_target_action_(switch_label, d, "switchClicked:")
            b.setBezelStyle_(AppKit.NSBezelStyleRecessed)
            b.setFont_(AppKit.NSFont.systemFontOfSize_weight_(11, AppKit.NSFontWeightMedium))
            b.setRefusesFirstResponder_(True)
            b.sizeToFit()
            fr = b.frame()
            b.setFrameOrigin_(AppKit.NSMakePoint(W - 16 - fr.size.width, 11))
            b.setAutoresizingMask_(AppKit.NSViewMinXMargin | AppKit.NSViewMaxYMargin)
            bg.addSubview_(b)
            self.switch_btn = b
            self.right_edge = W - 30 - fr.size.width

    def _fit_height(self) -> int:
        import AppKit

        # Höhe nach dem Text: kurze Ergebnisse in einem kleinen Fenster, lange mit Rollbalken.
        lm, tc = self.text.layoutManager(), self.text.textContainer()
        lm.ensureLayoutForTextContainer_(tc)
        text_h = lm.usedRectForTextContainer_(tc).size.height + 12
        return int(min(MAX_H, max(MIN_H, text_h + CHROME_H)))

    def show(self) -> None:
        import AppKit

        h = self._fit_height()
        self.panel.setContentSize_(AppKit.NSMakeSize(W, h))
        screen = _target_screen(AppKit)
        if screen is not None:
            f = screen.frame()
            try:
                top_inset = max(screen.safeAreaInsets().top, 0)
            except AttributeError:
                top_inset = 0
            bar = (f.origin.y + f.size.height) - (screen.visibleFrame().origin.y + screen.visibleFrame().size.height)
            gap = max(top_inset, bar, 24) + 10
            self.panel.setFrameOrigin_(AppKit.NSMakePoint(f.origin.x + (f.size.width - W) / 2,
                                                          f.origin.y + f.size.height - gap - h))
        # Nicht aktivierendes Panel (wie Spotlight): die vorige App bleibt vorn, nur die Tasten
        # kommen hier an. Nach dem Schließen landet ⌘V wieder dort.
        self.panel.makeKeyAndOrderFront_(None)
        if not self.panel.isKeyWindow():
            AppKit.NSApp.activateIgnoringOtherApps_(True)
            self.panel.makeKeyAndOrderFront_(None)
        self.panel.makeFirstResponder_(self.text)
        self.text.setSelectedRange_((len(self.original), 0))

    # --- Fachwort-Vorschläge ---

    def changed(self) -> None:
        import AppKit

        if self.timer is not None:
            self.timer.invalidate()
        self.timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            SUGGEST_DELAY_S, self.delegate, "suggestTimer:", None, False)

    def update_suggestions(self) -> None:
        import AppKit

        self.timer = None
        try:
            found = self.suggest(str(self.text.string()))
        except Exception as exc:  # Vorschläge sind Zugabe
            print(f"[voxprompt] Fachwort-Vorschläge ausgesetzt: {exc}", flush=True)
            found = []
        keep = {str(b.title()): b.state() for b in self.boxes}
        for b in self.boxes:
            b.removeFromSuperview()
        self.boxes = []
        x = 20 + 150
        for term, checked in found:
            b = AppKit.NSButton.checkboxWithTitle_target_action_(term, None, None)
            b.setFont_(AppKit.NSFont.systemFontOfSize_(12))
            b.setState_(keep.get(term, AppKit.NSControlStateValueOn if checked else AppKit.NSControlStateValueOff))
            b.sizeToFit()
            fr = b.frame()
            if x + fr.size.width > self.right_edge:
                break
            b.setFrameOrigin_(AppKit.NSMakePoint(x, 13))
            self.bg.addSubview_(b)
            self.boxes.append(b)
            x += fr.size.width + 14
        self.suggest_label.setHidden_(not self.boxes)

    def checked_terms(self) -> list[str]:
        import AppKit

        return [str(b.title()) for b in self.boxes if b.state() == AppKit.NSControlStateValueOn]

    # --- Anderer Modus (⌘K) ---

    def switch(self) -> None:
        if self.busy or self.closed or self.on_switch is None:
            return
        self.on_switch()

    def set_busy(self, header: str) -> None:
        """Während die App neu erzeugt: Text gesperrt und abgeblendet, Kopfzeile sagt Bescheid."""
        self.busy = True
        self.head.setStringValue_(header)
        self.text.setEditable_(False)
        self.text.setAlphaValue_(0.4)
        if self.switch_btn is not None:
            self.switch_btn.setEnabled_(False)

    def set_idle(self, header: str) -> None:
        self.busy = False
        self.head.setStringValue_(header)
        self.text.setEditable_(True)
        self.text.setAlphaValue_(1.0)
        if self.switch_btn is not None:
            self.switch_btn.setEnabled_(True)
        self.panel.makeFirstResponder_(self.text)

    def replace(self, text: str, header: str, switch_label: str) -> None:
        """Neues Ergebnis (anderer Modus) ins Fenster; Höhe nach oben hin anpassen."""
        import AppKit

        self.original = text
        self.text.setString_(text)
        if self.switch_btn is not None and switch_label:
            b = self.switch_btn
            b.setTitle_(switch_label)
            b.sizeToFit()
            fr, width = b.frame(), self.panel.frame().size.width
            b.setFrameOrigin_(AppKit.NSMakePoint(width - 16 - fr.size.width, fr.origin.y))
            self.right_edge = width - 30 - fr.size.width
        for b in self.boxes:
            b.removeFromSuperview()
        self.boxes = []
        self.suggest_label.setHidden_(True)
        self.set_idle(header)
        fr = self.panel.frame()
        h = self._fit_height()
        top = fr.origin.y + fr.size.height
        self.panel.setFrame_display_(AppKit.NSMakeRect(fr.origin.x, top - h, fr.size.width, h), True)
        self.text.setSelectedRange_((len(text), 0))

    # --- Abschluss ---

    def confirm(self) -> None:
        if self.busy:   # erst das neue Ergebnis abwarten
            return
        if self.timer is not None:   # Vorschläge zum letzten Stand berechnen
            self.timer.invalidate()
            self.update_suggestions()
        self._finish(str(self.text.string()).strip(), self.checked_terms())

    def cancel(self) -> None:
        self._finish(None, [])

    def close(self) -> None:
        """Von außen schließen (neues Diktat): wie Abbrechen."""
        self.cancel()

    def _finish(self, text: str | None, terms: list[str]) -> None:
        if self.closed:
            return
        self.closed = True
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        self.panel.orderOut_(None)
        self.panel.close()
        self.on_done(text, terms)
