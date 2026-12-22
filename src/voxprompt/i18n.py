"""Texte der Oberfläche auf Deutsch und Englisch.

Die Sprache der Oberfläche folgt der Diktatsprache (Menü DE/EN): wer auf EN stellt,
bekommt Menü, Mitteilungen, Dialoge und die Notch-Anzeige auf Englisch.

    t("de", "models.ready.title")            -> "Modelle bereit"
    t("en", "update.current.msg", version=…) -> "voxprompt … is up to date."

Unbekannte Sprache -> Deutsch. Unbekannter Schlüssel -> KeyError (Tippfehler sollen
in den Tests auffallen, nicht still als Schlüssel in der Oberfläche landen).
"""

from __future__ import annotations

DEFAULT = "de"

TEXTS: dict[str, dict[str, str]] = {
    # --- Menü ---
    "menu.updates": {"de": "Auf Updates prüfen …", "en": "Check for Updates …"},
    "menu.update_available": {"de": "⬆︎ Update auf {version} laden",
                              "en": "⬆︎ Download Update {version}"},
    "menu.login": {"de": "Beim Anmelden starten", "en": "Start at Login"},
    "menu.update_source": {"de": "⬆︎ Version {version} ansehen", "en": "⬆︎ View Version {version}"},
    "menu.licenses": {"de": "Lizenzen …", "en": "Licenses …"},
    "menu.glossary": {"de": "Fachwörter …", "en": "Custom Words …"},
    "glossary.window.title": {"de": "Fachwörter", "en": "Custom Words"},
    "review.header": {"de": "{mode} · prüfen", "en": "{mode} · review"},
    "review.hint": {"de": "↩ einfügen   ⇧↩ neue Zeile   esc abbrechen",
                    "en": "↩ insert   ⇧↩ new line   esc cancel"},
    "review.suggest": {"de": "Als Fachwort merken:", "en": "Add as custom word:"},
    "review.switch.prompt": {"de": "↺ Als Prompt  ⌘K", "en": "↺ As prompt  ⌘K"},
    "review.switch.cleanup": {"de": "↺ Nur bereinigen  ⌘K", "en": "↺ Clean up only  ⌘K"},
    "review.switching.prompt": {"de": "Wird als Prompt neu erzeugt …", "en": "Regenerating as prompt …"},
    "review.switching.cleanup": {"de": "Wird neu bereinigt …", "en": "Cleaning up again …"},
    "glossary.window.hint": {
        "de": "Ein Wort oder Name pro Zeile, genau so geschrieben, wie es erscheinen soll. "
              "Zeilen mit # zählen nicht. Wird beim Tippen automatisch gespeichert und gilt ab dem nächsten Diktat.",
        "en": "One word or name per line, spelled exactly as it should appear. "
              "Lines starting with # are ignored. Saved automatically as you type; applies from the next dictation.",
    },
    "glossary.window.saved": {"de": "Gespeichert um {time}", "en": "Saved at {time}"},
    "menu.quit": {"de": "Beenden", "en": "Quit"},

    # --- Sprache ---
    "language.title": {"de": "Sprache", "en": "Language"},
    "language.msg": {"de": "Deutsch – Diktat und Oberfläche",
                     "en": "English – dictation and interface"},

    # --- Update-Prüfung ---
    "update.searching.title": {"de": "Update-Prüfung", "en": "Update Check"},
    "update.searching.msg": {"de": "Suche nach Updates …", "en": "Checking for updates …"},
    "update.available.title": {"de": "Update verfügbar", "en": "Update Available"},
    "update.available.msg": {"de": "voxprompt {version} ist verfügbar – im Menü herunterladen.",
                             "en": "voxprompt {version} is available – download it from the menu."},
    "update.source.title": {"de": "Neue Version im Quellcode", "en": "New Version in the Source Code"},
    "update.source.msg": {
        "de": "voxprompt {version} ist verfügbar – mit git pull und scripts/build_app.sh neu bauen.",
        "en": "voxprompt {version} is available – rebuild with git pull and scripts/build_app.sh.",
    },
    "update.current.title": {"de": "Kein Update", "en": "No Update"},
    "update.current.msg": {"de": "voxprompt {version} ist aktuell.",
                           "en": "voxprompt {version} is up to date."},
    "update.no_release.title": {"de": "Noch keine Version veröffentlicht",
                                "en": "No Release Published Yet"},
    "update.no_release.msg": {"de": "Es gibt noch keine veröffentlichte Version. Du hast voxprompt {version}.",
                              "en": "No version has been published yet. You have voxprompt {version}."},
    "update.failed.title": {"de": "Update-Prüfung nicht möglich", "en": "Couldn't Check for Updates"},
    "update.offline.msg": {"de": "Keine Verbindung zu GitHub. Später erneut versuchen.",
                           "en": "No connection to GitHub. Try again later."},
    "update.error.msg": {"de": "GitHub antwortet nicht wie erwartet ({detail}). Später erneut versuchen.",
                         "en": "GitHub did not respond as expected ({detail}). Try again later."},

    # --- Persönliche Config ---
    "config.invalid.title": {"de": "Persönliche Config fehlerhaft – wird ignoriert",
                             "en": "Personal config is invalid – ignored"},

    # --- Modelle ---
    "models.import.title": {"de": "Modelle werden übernommen", "en": "Importing Models"},
    "models.import.msg": {"de": "{names} liegen schon im Hugging-Face-Ordner – kein Download nötig.",
                          "en": "{names} are already in the Hugging Face folder – no download needed."},
    "models.alert.title": {"de": "voxprompt – Modelle werden geladen",
                           "en": "voxprompt – Downloading Models"},
    "models.alert.ok": {"de": "Jetzt laden", "en": "Download Now"},
    "models.alert.partial": {
        "de": "Der Download von {partial} war nicht vollständig. voxprompt setzt ihn jetzt fort "
              "({names}); der Fortschritt erscheint im Menüleisten-Icon (⬇ %). Danach kannst du "
              "normal diktieren.",
        "en": "The download of {partial} was incomplete. voxprompt is resuming it now ({names}); "
              "progress appears in the menu bar icon (⬇ %). After that you can dictate as usual.",
    },
    "models.alert.first": {
        "de": "Beim ersten Start lädt voxprompt die benötigten Modelle ({names}, mehrere GB) von "
              "Hugging Face. Das dauert einmalig ein paar Minuten; der Fortschritt erscheint im "
              "Menüleisten-Icon (⬇ %). Danach kannst du normal diktieren.",
        "en": "On first launch voxprompt downloads the required models ({names}, several GB) from "
              "Hugging Face. This takes a few minutes once; progress appears in the menu bar icon "
              "(⬇ %). After that you can dictate as usual.",
    },
    "models.still_loading.title": {"de": "Modelle werden noch geladen – {result}",
                                   "en": "Models are still loading – {result}"},
    "models.still_loading.msg": {"de": "Fortschritt im Menüleisten-Icon ({pct} %).",
                                 "en": "Progress in the menu bar icon ({pct} %)."},
    "models.incomplete.title": {"de": "Modell unvollständig – {result}",
                                "en": "Model incomplete – {result}"},
    "models.incomplete.msg": {"de": "Download von {names} wird fortgesetzt (⬇ % im Menüleisten-Icon).",
                              "en": "Resuming download of {names} (⬇ % in the menu bar icon)."},
    "models.failed.title": {"de": "Modell-Download fehlgeschlagen", "en": "Model Download Failed"},
    "models.interrupted.title": {"de": "Download unterbrochen – wird fortgesetzt",
                                 "en": "Download interrupted – will resume"},
    "models.interrupted.msg": {
        "de": "Die Verbindung ist schlecht. voxprompt versucht es automatisch weiter; bereits "
              "Geladenes bleibt erhalten.",
        "en": "The connection is poor. voxprompt keeps retrying automatically; what has already "
              "been downloaded is kept.",
    },
    "models.ready.title": {"de": "Modelle bereit", "en": "Models Ready"},
    "models.ready.msg": {"de": "Du kannst jetzt diktieren.", "en": "You can start dictating now."},
    "models.not_ready.title": {"de": "Noch nicht bereit", "en": "Not Ready Yet"},
    "models.not_ready.loading": {"de": "Modelle werden noch geladen …",
                                 "en": "Models are still loading …"},
    "models.not_ready.missing": {"de": "Modelle nicht bereit", "en": "Models not ready"},
    # Was mit dem aktuellen Diktat passiert ist (Teil der Überschriften oben)
    "result.raw_copied": {"de": "Rohtext kopiert", "en": "raw text copied"},
    "result.nothing_transcribed": {"de": "nichts transkribiert", "en": "nothing transcribed"},

    # --- Sprachmodell / Laya ---
    "server.title": {"de": "LLM-Server", "en": "LLM Server"},
    "server.failed.msg": {"de": "Start fehlgeschlagen: {error}", "en": "Failed to start: {error}"},
    "laya.unavailable.title": {"de": "Auto-Modus: Laya nicht verfügbar",
                               "en": "Auto mode: Laya unavailable"},
    "laya.unavailable.msg": {"de": "Diktate werden nur bereinigt.",
                             "en": "Dictations will only be cleaned up."},
    "llm.unavailable.title": {"de": "LLM nicht verfügbar – Rohtext kopiert",
                              "en": "LLM unavailable – raw text copied"},

    # --- Korrektur & Markierung ---
    "no_dictation.msg": {"de": "Noch kein Diktat seit dem Start.", "en": "No dictation since launch."},
    "correct.nothing.title": {"de": "Nichts zu korrigieren", "en": "Nothing to Correct"},
    "busy.title": {"de": "Bitte kurz warten", "en": "Please Wait a Moment"},
    "busy.msg": {"de": "Ein Diktat wird gerade verarbeitet.",
                 "en": "A dictation is being processed."},
    "correct.failed.title": {"de": "Korrektur fehlgeschlagen", "en": "Correction Failed"},
    "correct.done.title": {"de": "Korrigiert: {label} – einfügen mit ⌘V",
                           "en": "Corrected: {label} – paste with ⌘V"},
    "flag.nothing.title": {"de": "Nichts zu markieren", "en": "Nothing to Flag"},
    "flag.log_off.title": {"de": "Protokoll ist aus", "en": "Log Is Off"},
    "flag.log_off.msg": {"de": "In der persönlichen Config unter [logging] dictation_log setzen.",
                         "en": "Set [logging] dictation_log in your personal config."},
    "flag.done.title": {"de": "Als schlecht markiert", "en": "Flagged as Bad"},
    "flag.done.msg": {"de": "Wird beim nächsten Training berücksichtigt.",
                      "en": "Will be taken into account in the next training run."},

    # --- Start beim Anmelden ---
    "login.title": {"de": "Start beim Anmelden", "en": "Start at Login"},
    "login.dev_only.msg": {"de": "Funktioniert nur in der installierten voxprompt.app.",
                           "en": "Only works in the installed voxprompt.app."},
    "login.enabled": {"de": "aktiviert", "en": "enabled"},
    "login.disabled": {"de": "deaktiviert", "en": "disabled"},
    "login.error.title": {"de": "Start beim Anmelden – Fehler", "en": "Start at Login – Error"},

    # --- Aufnahme ---
    "rec.error.title": {"de": "Aufnahme-Fehler", "en": "Recording Error"},
    "hotkey.recovered.title": {"de": "Hotkey wiederhergestellt", "en": "Hotkey Restored"},
    "hotkey.recovered.msg": {"de": "macOS hatte die Tastenerkennung deaktiviert.",
                             "en": "macOS had disabled key detection."},
    "rec.auto_stopped.title": {"de": "Aufnahme automatisch beendet",
                               "en": "Recording Stopped Automatically"},
    "rec.auto_stopped.msg": {"de": "Maximaldauer ({seconds}s) erreicht.",
                             "en": "Maximum length ({seconds}s) reached."},

    # --- Ergebnis eines Diktats ---
    "silence.title": {"de": "Stille", "en": "Silence"},
    "silence.msg": {"de": "Keine Sprache erkannt – nichts transkribiert.",
                    "en": "No speech detected – nothing transcribed."},
    "transcribe.failed.title": {"de": "Transkription fehlgeschlagen", "en": "Transcription Failed"},
    "discarded.title": {"de": "Verworfen", "en": "Discarded"},
    "discarded.msg": {"de": "Unsicheres oder leeres Transkript verworfen.",
                      "en": "Uncertain or empty transcript discarded."},
    "post.failed.title": {"de": "Nachbearbeitung fehlgeschlagen", "en": "Post-processing Failed"},
    "result.ready.title": {"de": "Text bereit{auto} – einfügen mit ⌘V",
                           "en": "Text ready{auto} – paste with ⌘V"},
    "result.raw_ready.title": {"de": "Rohtext bereit{auto} – einfügen mit ⌘V",
                               "en": "Raw text ready{auto} – paste with ⌘V"},
    "autopaste.failed.title": {"de": "Auto-Paste fehlgeschlagen", "en": "Auto-paste Failed"},
    "autopaste.failed.msg": {"de": "{error} (Text liegt in der Zwischenablage)",
                             "en": "{error} (text is on the clipboard)"},
    "mode.raw": {"de": "Roh", "en": "Raw"},
    "mode.cleanup": {"de": "Bereinigt", "en": "Cleaned up"},
    "mode.prompt": {"de": "Prompt", "en": "Prompt"},
    "mode.edit": {"de": "Bearbeitet", "en": "Edited"},

    # --- Bearbeiten (rechte ⌘ halten bei markiertem Text) ---
    "edit.ready.title": {"de": "Bearbeitet – ersetzen mit ⌘V",
                         "en": "Edited – replace with ⌘V"},
    "edit.failed.title": {"de": "Bearbeiten fehlgeschlagen", "en": "Editing Failed"},
    "edit.no_selection.title": {"de": "Kein Text markiert", "en": "No Text Selected"},
    "edit.no_selection.msg": {"de": "Text in einem Textfeld markieren, dann die rechte ⌘ halten und sprechen.",
                              "en": "Select text in a text field, then hold right ⌘ and speak."},
    "edit.unavailable.title": {"de": "Bearbeiten nicht verfügbar", "en": "Editing Unavailable"},
    "edit.unavailable.msg": {"de": "Der Bearbeiten-Adapter fehlt noch (wird mit den Modellen geladen).",
                             "en": "The edit adapter is missing (it is downloaded with the models)."},
    "edit.no_access.msg": {"de": "voxprompt braucht die Berechtigung Bedienungshilfen, um markierten Text zu lesen.",
                           "en": "voxprompt needs the Accessibility permission to read selected text."},
    "edit.failed.msg": {"de": "{error} (der markierte Text bleibt unverändert)",
                        "en": "{error} (the selected text stays unchanged)"},

    # --- Notch-Anzeige (kurz, passt in die Form) ---
    "island.recording": {"de": "Aufnahme", "en": "Recording"},
    "island.recording_edit": {"de": "Anweisung", "en": "Instruction"},
    "island.no_selection": {"de": "Kein Text markiert", "en": "No text selected"},
    "island.ready": {"de": "Text bereit", "en": "Text ready"},
    "island.raw_ready": {"de": "Rohtext bereit", "en": "Raw text ready"},
    "island.no_speech": {"de": "Keine Sprache erkannt", "en": "No speech detected"},
    "island.nothing_transcribed": {"de": "Nichts transkribiert", "en": "Nothing transcribed"},
    "island.discarded": {"de": "Verworfen", "en": "Discarded"},
    "island.error": {"de": "Fehler", "en": "Error"},
}


def t(lang: str, key: str, **values: object) -> str:
    """Text `key` in Sprache `lang` (Fallback Deutsch), Platzhalter aus `values`."""
    entry = TEXTS[key]
    text = entry.get(lang) or entry[DEFAULT]
    return text.format(**values) if values else text
