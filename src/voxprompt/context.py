"""Kontext für die Auto-Modus-Entscheidung (Laya): Ziel-App und Sprache des Diktats.

Laya wurde mit Zuständen {"app", "language", "dictation"} trainiert, wobei `app` einer
von 17 festen Namen ist (voxprompt-laya-data, QWEN_PROMPT.md). Die App ist ein starkes
Signal: auf dem Testsplit fällt die Genauigkeit ohne App von 95 % auf 85 %, ohne die
Browser-URL (Claude/ChatGPT/Gmail) auf 92 %. Deshalb:

- Vordergrund-App beim Aufnahmestart über NSWorkspace (Bundle-ID -> Trainingsname,
  ähnliche Apps auf die nächstliegende Kategorie).
- Bei Browsern die URL des aktiven Tabs per AppleScript (Safari + Chromium-Familie).
  Beim ersten Mal fragt macOS nach der Erlaubnis („voxprompt möchte Safari steuern“);
  ohne Erlaubnis oder bei Firefox bleibt es bei „Browser (allgemein)“.
- Sprache de/en/mixed über Funktionswörter. Beeinflusst Laya kaum (2 von 341
  Entscheidungen im Test), muss aber im Trainingsformat vorliegen.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass

GENERIC_BROWSER = "Browser (allgemein)"

# Die 17 App-Namen aus dem Laya-Training. Nur diese kennt Laya; neue Apps werden
# auf einen davon abgebildet. Ein neuer Name bräuchte ein neues Training.
TRAINED_APPS = frozenset({
    "Browser (Claude)", "Browser (ChatGPT)", "Browser (Gmail)", GENERIC_BROWSER,
    "Cursor", "VS Code", "Terminal",
    "Slack", "WhatsApp", "Discord", "Nachrichten", "Mail",
    "Notizen", "Obsidian", "Erinnerungen", "Word", "Pages",
})

# Bundle-ID -> Name aus dem Laya-Training (bzw. nächstliegende Kategorie).
APP_NAMES: dict[str, str] = {
    # Mail
    "com.apple.mail": "Mail",
    "com.microsoft.Outlook": "Mail",
    "com.readdle.smartemail-Mac": "Mail",
    "it.bloop.airmail2": "Mail",
    "org.mozilla.thunderbird": "Mail",
    "com.superhuman.electron": "Mail",
    "com.freron.MailMate": "Mail",
    # Chat
    "net.whatsapp.WhatsApp": "WhatsApp",
    "desktop.WhatsApp": "WhatsApp",
    "ru.keepcoder.Telegram": "WhatsApp",
    "org.whispersystems.signal-desktop": "WhatsApp",
    "com.apple.MobileSMS": "Nachrichten",
    "com.tinyspeck.slackmacgap": "Slack",
    "com.microsoft.teams2": "Slack",
    "com.microsoft.teams": "Slack",
    "com.hnc.Discord": "Discord",
    "com.facebook.archon": "WhatsApp",           # Messenger
    "com.apple.FaceTime": "Nachrichten",
    # Notizen/Dokumente
    "md.obsidian": "Obsidian",
    "notion.id": "Obsidian",
    "com.logseq.logseq": "Obsidian",
    "com.lukilabs.lukiapp": "Obsidian",          # Craft
    "com.apple.Notes": "Notizen",
    "net.shinyfrog.bear": "Notizen",
    "com.apple.Stickies": "Notizen",
    "com.apple.freeform": "Notizen",
    "com.apple.journal": "Notizen",
    "com.goodnotesapp.x": "Notizen",
    "com.apple.reminders": "Erinnerungen",
    "com.apple.iCal": "Erinnerungen",            # Kalender
    "com.culturedcode.ThingsMac": "Erinnerungen",
    "com.todoist.mac.Todoist": "Erinnerungen",
    "com.microsoft.Word": "Word",
    "com.microsoft.Powerpoint": "Word",
    "com.microsoft.Excel": "Word",
    "com.google.Chrome.app.docs": "Word",
    "TeXShop": "Word",
    "com.apple.Pages": "Pages",                  # Pages (Creator Studio)
    "com.apple.iWork.Pages": "Pages",
    "com.apple.Keynote": "Pages",
    "com.apple.iWork.Keynote": "Pages",
    "com.apple.Numbers": "Pages",
    "com.apple.iWork.Numbers": "Pages",
    "com.apple.TextEdit": "Pages",
    # KI-Apps (im Training nur als Browser-Variante vorhanden)
    "com.anthropic.claudefordesktop": "Browser (Claude)",
    "com.openai.chat": "Browser (ChatGPT)",
    "ai.perplexity.mac": "Browser (ChatGPT)",
    "com.apple.campo": "Browser (ChatGPT)",      # Siri AI
    "ai.unsloth.studio": "Browser (ChatGPT)",
    "ai.elementlabs.lmstudio": "Browser (ChatGPT)",
    # Code
    "com.todesktop.230313mzl4w4u92": "Cursor",
    "com.microsoft.VSCode": "VS Code",
    "com.microsoft.VSCodeInsiders": "VS Code",
    "com.exafunction.windsurf": "VS Code",
    "dev.zed.Zed": "VS Code",
    "com.apple.dt.Xcode": "VS Code",
    "com.jetbrains.pycharm": "VS Code",
    "com.jetbrains.pycharm.ce": "VS Code",
    "com.jetbrains.intellij": "VS Code",
    "com.jetbrains.CLion": "VS Code",
    "com.jetbrains.WebStorm": "VS Code",
    "cc.arduino.IDE2": "VS Code",
    "org.godotengine.godot": "VS Code",
    "org.python.IDLE": "VS Code",
    "com.sublimetext.4": "VS Code",
    "com.apple.Terminal": "Terminal",
    "com.googlecode.iterm2": "Terminal",
    "dev.warp.Warp-Stable": "Terminal",
    "com.mitchellh.ghostty": "Terminal",
    "net.kovidgoyal.kitty": "Terminal",
}

# Browser: Bundle-ID -> AppleScript, das die URL des aktiven Tabs liefert (None = keins).
_CHROMIUM = 'tell application id "{bid}" to return URL of active tab of front window'
BROWSERS: dict[str, str | None] = {
    "com.apple.Safari": 'tell application id "{bid}" to return URL of front document',
    "com.apple.SafariTechnologyPreview": 'tell application id "{bid}" to return URL of front document',
    "com.google.Chrome": _CHROMIUM,
    "com.google.Chrome.canary": _CHROMIUM,
    "company.thebrowser.Browser": _CHROMIUM,  # Arc
    "com.brave.Browser": _CHROMIUM,
    "com.microsoft.edgemac": _CHROMIUM,
    "com.vivaldi.Vivaldi": _CHROMIUM,
    "com.operasoftware.Opera": _CHROMIUM,
    "org.mozilla.firefox": None,  # kein AppleScript-Zugriff auf die URL
    "app.zen-browser.zen": None,
}

# Host -> Browser-Variante aus dem Training.
_URL_RULES: tuple[tuple[str, str], ...] = (
    (r"(^|\.)claude\.ai$", "Browser (Claude)"),
    (r"(^|\.)(chatgpt\.com|chat\.openai\.com)$", "Browser (ChatGPT)"),
    (r"^mail\.google\.com$", "Browser (Gmail)"),
)


@dataclass(frozen=True)
class FrontApp:
    name: str        # lokalisierter Name, z. B. "Safari"
    bundle_id: str   # z. B. "com.apple.Safari"


def frontmost_app() -> FrontApp | None:
    """Vordergrund-App (NSWorkspace). None, wenn nicht ermittelbar."""
    try:
        from AppKit import NSWorkspace

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        return FrontApp(str(app.localizedName() or ""), str(app.bundleIdentifier() or ""))
    except Exception:
        return None


# Höchstwartezeit für Fragen an die Vordergrund-App über die Bedienungshilfen (Sekunden).
AX_TIMEOUT_S = 0.5


def accessibility_trusted() -> bool:
    """True, wenn die App die Berechtigung „Bedienungshilfen“ hat (nötig, um Tasten abzufangen)."""
    try:
        import ApplicationServices as AX

        return bool(AX.AXIsProcessTrusted())
    except Exception:
        return False


def selected_text(timeout: float = AX_TIMEOUT_S) -> tuple[str | None, str]:
    """Markierter Text der Vordergrund-App über die Bedienungshilfen (AXSelectedText).

    Rückgabe: (Text oder None, Grund fürs Log). Der Grund enthält nie den Text selbst, nur App und
    Schritt. Viele Apps (Browser, Electron) melden ihre Markierung nicht so; dann hilft copy_selection().
    Die eigene App (Prüffenster) ist ausgenommen.
    """
    try:
        from AppKit import NSWorkspace

        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is None:
            return None, "keine Vordergrund-App"
        bid = str(front.bundleIdentifier() or "?")
        if int(front.processIdentifier()) == os.getpid():
            return None, "eigene App"
        import ApplicationServices as AX

        app = AX.AXUIElementCreateApplication(int(front.processIdentifier()))
        AX.AXUIElementSetMessagingTimeout(app, timeout)
        err, el = AX.AXUIElementCopyAttributeValue(app, AX.kAXFocusedUIElementAttribute, None)
        if err or el is None:
            return None, f"{bid}: kein fokussiertes Element (AX {err})"
        AX.AXUIElementSetMessagingTimeout(el, timeout)
        _e, role = AX.AXUIElementCopyAttributeValue(el, AX.kAXRoleAttribute, None)
        err, text = AX.AXUIElementCopyAttributeValue(el, AX.kAXSelectedTextAttribute, None)
        if err or not text or not str(text).strip():
            return None, f"{bid}/{role}: keine Markierung über Bedienungshilfen (AX {err})"
        return str(text), f"{bid}/{role}: Bedienungshilfen"
    except Exception as exc:
        return None, f"Fehler: {exc}"


def copy_selection(wait_s: float = 0.4) -> str | None:
    """Markierung per ⌘C holen (Fallback für Apps ohne AXSelectedText). None, wenn nichts kopiert wurde.

    Ändert sich die Zwischenablage nicht, war nichts markiert. Die alte Zwischenablage bleibt dann, wie sie
    war; nach einem Treffer liegt der markierte Text darin (das Ergebnis ersetzt ihn später ohnehin).
    """
    import time

    from AppKit import NSPasteboard, NSPasteboardTypeString
    from pynput.keyboard import Controller, Key

    pb = NSPasteboard.generalPasteboard()
    before = pb.changeCount()
    kb = Controller()
    with kb.pressed(Key.cmd):
        kb.press("c")
        kb.release("c")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        time.sleep(0.03)
        if pb.changeCount() != before:
            text = pb.stringForType_(NSPasteboardTypeString)
            return str(text) if text and str(text).strip() else None
    return None


def clipboard_count() -> int:
    """Änderungszähler der Zwischenablage (liest den Inhalt nicht)."""
    from AppKit import NSPasteboard

    return int(NSPasteboard.generalPasteboard().changeCount())


def clipboard_text() -> str | None:
    from AppKit import NSPasteboard, NSPasteboardTypeString

    text = NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
    return str(text) if text and str(text).strip() else None


class ClipboardWatch:
    """Merkt sich, wann und in welcher App sich die Zwischenablage zuletzt geändert hat (nie den Inhalt).

    Programme im Terminal (Claude Code im Vollbild, herdr, tmux) markieren oft selbst. Das Terminal kennt diese
    Markierung nicht, weder über die Bedienungshilfen noch per ⌘C. Sie kopieren sie aber beim Loslassen der Maus.
    Eine frische Änderung, während das Terminal vorn war, ist deshalb die Markierung.
    """

    MAX_AGE_S = 60.0
    # Laya-Kategorien, in denen Terminalprogramme laufen (bei Cursor/VS Code im eingebauten Terminal)
    CATEGORIES = ("Terminal", "Cursor", "VS Code")

    def __init__(self) -> None:
        self._count: int | None = None
        self._at = -1e9
        self._bundle = ""

    def tick(self, count: int, now: float, front=frontmost_app) -> None:
        """Regelmäßig aufrufen; die Vordergrund-App wird nur bei einer Änderung gefragt."""
        if count == self._count:
            return
        first, self._count = self._count is None, count
        if first:   # Stand beim Start: Alter unbekannt
            return
        app = front()
        self._at, self._bundle = now, app.bundle_id if app else ""

    def own_write(self, count: int) -> None:
        """voxprompt hat selbst kopiert: das ist nie eine Markierung."""
        self._count, self._at, self._bundle = count, -1e9, ""

    def fresh(self, bundle_id: str, count: int, now: float) -> bool:
        """True, wenn die Zwischenablage die Markierung eines Programms im Terminal `bundle_id` enthält."""
        return (APP_NAMES.get(bundle_id) in self.CATEGORIES and bundle_id == self._bundle and count == self._count
                and now - self._at <= self.MAX_AGE_S)


def browser_url(bundle_id: str, timeout: float = 1.0) -> str | None:
    """URL des aktiven Tabs per AppleScript; None bei Fehler/Timeout/fehlender Erlaubnis."""
    script = BROWSERS.get(bundle_id)
    if not script:
        return None
    try:
        out = subprocess.run(
            ["osascript", "-e", script.format(bid=bundle_id)],
            capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    url = out.stdout.strip()
    return url if out.returncode == 0 and url else None


def url_host(url: str | None) -> str | None:
    """Hostname einer URL in Kleinbuchstaben (ohne Pfad/Query), sonst None."""
    if not url:
        return None
    m = re.match(r"^[a-z][a-z0-9+.-]*://([^/:?#]+)", url.strip(), re.IGNORECASE)
    return m.group(1).lower() if m else None


def browser_category(url: str | None) -> str:
    host = url_host(url) or ""
    for pattern, name in _URL_RULES:
        if re.search(pattern, host):
            return name
    return GENERIC_BROWSER


@dataclass(frozen=True)
class Target:
    """Ziel eines Diktats: Laya-Kategorie plus Rohdaten fürs Protokoll.

    Die Rohdaten (Name, Bundle-ID, Host) erlauben es, alte Diktate später neuen
    Kategorien zuzuordnen; gespeichert wird bewusst nur der Host, nie die ganze URL.
    """

    category: str
    name: str | None = None
    bundle_id: str | None = None
    url_host: str | None = None


def resolve_target(app: FrontApp | None, url_lookup=browser_url) -> Target:
    if app is None:
        return Target(GENERIC_BROWSER)
    if app.bundle_id in BROWSERS:
        host = url_host(url_lookup(app.bundle_id))
        url = f"https://{host}/" if host else None
        return Target(browser_category(url), app.name, app.bundle_id, host)
    # Unbekannte App: die neutralste Trainingskategorie (dort kommen beide Labels vor).
    return Target(APP_NAMES.get(app.bundle_id, GENERIC_BROWSER), app.name, app.bundle_id)


def laya_app_name(app: FrontApp | None, url_lookup=browser_url) -> str:
    """Name der Ziel-App im Laya-Trainingsformat."""
    return resolve_target(app, url_lookup).category


# --- Sprache --------------------------------------------------------------------
# Funktionswörter; kalibriert auf den Laya-Trainingsdaten (de/en zu 99 % richtig,
# „mixed“ = Deutsch mit englischen Einschüben ist schwerer, für Laya aber unkritisch).
_DE = set(
    "der die das und ist nicht mit für ein eine einen zu auf den dem ich du es wir oder "
    "wenn dass bitte sie wie was auch noch aus bei von im sind schreibe erkläre erstelle "
    "soll sollte kannst mir mich hab habe mal ähm äh nee".split()
)
_EN = set(
    "the and is to of for with a that this it you please be are what how write explain "
    "create my i your should can me which from um uh like so just".split()
)


def detect_language(text: str, fallback: str = "de") -> str:
    """'de', 'en' oder 'mixed' im Format des Laya-Trainings."""
    words = re.findall(r"[a-zäöüß']+", text.lower())
    de = sum(w in _DE for w in words)
    en = sum(w in _EN for w in words)
    if de + en == 0:
        return fallback if fallback in ("de", "en") else "de"
    if min(de, en) >= 2 and min(de, en) / (de + en) >= 0.15:
        return "mixed"
    return "de" if de >= en else "en"
