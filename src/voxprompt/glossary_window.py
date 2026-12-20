"""Fenster für die Fachwortliste: speichert beim Tippen automatisch (kein „Sichern“ nötig).

Statt TextEdit: Dort muss man sichern (oder auf das Autosichern von macOS warten), und eine
halb gespeicherte Datei könnte gerade gelesen werden. Hier wird kurz nach der letzten Eingabe
und beim Schließen gespeichert, atomar (temporäre Datei + Umbenennen). Das nächste Diktat liest
die Liste neu (glossary.load prüft die Änderungszeit).

Nur auf dem Main-Thread aufrufen (Menü-Callback).
"""

from __future__ import annotations

import os
import tempfile
import time

SAVE_DELAY_S = 0.6

_classes: dict = {}
_open: dict[str, object] = {}   # Pfad -> Controller (hält Fenster und Delegate am Leben)


def save_text(path: str, text: str) -> None:
    """Schreibt atomar: Leser sehen die alte oder die neue Datei, nie eine halbe."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".Fachwoerter-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") or not text else text + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _make_classes():
    if _classes:
        return _classes
    import AppKit
    import objc
    from Foundation import NSObject

    class VoxGlossaryWindow(AppKit.NSWindow):
        # Ein Menüleisten-Programm hat kein Bearbeiten-Menü, also auch kein ⌘C/⌘V/⌘Z: selbst verteilen.
        _ACTIONS = {"x": "cut:", "c": "copy:", "v": "paste:", "a": "selectAll:", "z": "undo:"}

        def performKeyEquivalent_(self, event):
            flags = event.modifierFlags() & AppKit.NSEventModifierFlagDeviceIndependentFlagsMask
            key = (event.charactersIgnoringModifiers() or "").lower()
            if flags & AppKit.NSEventModifierFlagCommand:
                if key == "z" and flags & AppKit.NSEventModifierFlagShift:
                    return AppKit.NSApp.sendAction_to_from_("redo:", None, self)
                if key == "w":
                    self.performClose_(self)
                    return True
                action = self._ACTIONS.get(key)
                if action:
                    return AppKit.NSApp.sendAction_to_from_(action, None, self)
            return objc.super(VoxGlossaryWindow, self).performKeyEquivalent_(event)

    class VoxGlossaryDelegate(NSObject):
        def textDidChange_(self, _note):
            self.ctrl.changed()

        def windowWillClose_(self, _note):
            self.ctrl.closed()

        def saveTimer_(self, _timer):
            self.ctrl.save()

    _classes.update(window=VoxGlossaryWindow, delegate=VoxGlossaryDelegate)
    return _classes


class _Controller:
    def __init__(self, path: str, title: str, hint: str, saved_fmt: str, on_error):
        import AppKit

        cls = _make_classes()
        self.path, self.saved_fmt, self.on_error = path, saved_fmt, on_error
        self.timer = None
        self.dirty = False
        with open(path, encoding="utf-8") as f:
            self.last_saved = f.read()

        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable
                 | AppKit.NSWindowStyleMaskResizable | AppKit.NSWindowStyleMaskMiniaturizable)
        w = cls["window"].alloc().initWithContentRect_styleMask_backing_defer_(
            AppKit.NSMakeRect(0, 0, 460, 520), style, AppKit.NSBackingStoreBuffered, False)
        w.setTitle_(title)
        w.setReleasedWhenClosed_(False)
        w.setMinSize_(AppKit.NSMakeSize(320, 300))
        content = w.contentView()
        W, H = 460, 520

        label = AppKit.NSTextField.wrappingLabelWithString_(hint)
        label.setFrame_(AppKit.NSMakeRect(16, H - 74, W - 32, 60))
        label.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewMinYMargin)
        label.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        content.addSubview_(label)

        scroll = AppKit.NSScrollView.alloc().initWithFrame_(AppKit.NSMakeRect(16, 36, W - 32, H - 120))
        scroll.setHasVerticalScroller_(True)
        scroll.setBorderType_(AppKit.NSBezelBorder)
        scroll.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
        size = scroll.contentSize()
        tv = AppKit.NSTextView.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, size.width, size.height))
        tv.setRichText_(False)
        tv.setAllowsUndo_(True)
        tv.setAutomaticQuoteSubstitutionEnabled_(False)
        tv.setAutomaticDashSubstitutionEnabled_(False)
        tv.setAutomaticTextReplacementEnabled_(False)
        tv.setAutomaticSpellingCorrectionEnabled_(False)
        tv.setFont_(AppKit.NSFont.systemFontOfSize_(14))
        tv.setTextContainerInset_(AppKit.NSMakeSize(6, 6))
        tv.setVerticallyResizable_(True)
        tv.setAutoresizingMask_(AppKit.NSViewWidthSizable)
        tv.textContainer().setWidthTracksTextView_(True)
        tv.setString_(self.last_saved)
        scroll.setDocumentView_(tv)
        content.addSubview_(scroll)

        status = AppKit.NSTextField.labelWithString_("")
        status.setFrame_(AppKit.NSMakeRect(16, 10, W - 32, 18))
        status.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewMaxYMargin)
        status.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        status.setFont_(AppKit.NSFont.systemFontOfSize_(11))
        content.addSubview_(status)

        d = cls["delegate"].alloc().init()
        d.ctrl = self
        tv.setDelegate_(d)
        w.setDelegate_(d)
        self.window, self.text, self.status, self.delegate = w, tv, status, d
        w.center()
        # Cursor ans Ende, damit man gleich ein neues Wort tippen kann
        tv.setSelectedRange_((len(self.last_saved), 0))
        w.makeFirstResponder_(tv)

    def show(self) -> None:
        import AppKit

        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def changed(self) -> None:
        import AppKit

        self.dirty = True
        if self.timer is not None:
            self.timer.invalidate()
        self.timer = AppKit.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            SAVE_DELAY_S, self.delegate, "saveTimer:", None, False)

    def save(self) -> None:
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        if not self.dirty:
            return
        text = str(self.text.string())
        try:
            if text != self.last_saved:
                save_text(self.path, text)
                self.last_saved = text
            self.dirty = False
            self.status.setStringValue_(self.saved_fmt.format(time=time.strftime("%H:%M:%S")))
        except OSError as exc:
            self.status.setStringValue_(str(exc))
            self.on_error(str(exc))

    def closed(self) -> None:
        self.save()
        _open.pop(self.path, None)


def show(path: str, title: str, hint: str, saved_fmt: str, on_error=lambda _msg: None) -> None:
    """Öffnet das Fenster (oder holt das offene nach vorn). Die Datei muss existieren."""
    ctrl = _open.get(path)
    if ctrl is None:
        ctrl = _Controller(path, title, hint, saved_fmt, on_error)
        _open[path] = ctrl
    ctrl.show()
