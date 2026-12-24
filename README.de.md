# voxprompt

[English](README.md) · **Deutsch**

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://www.gnu.org/licenses/gpl-3.0)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![macOS 13+](https://img.shields.io/badge/macOS-13%2B-black.svg)](https://www.apple.com/macos/)

Lokales Push-to-Talk-Diktiertool für macOS. Deutsch-primär mit englischem
Code-Switching: lokale Spracherkennung (NVIDIA Parakeet, über parakeet-mlx) und lokale LLM-Nachbearbeitung
die selbst entscheidet, ob ein Diktat ein zu bereinigender Text oder ein Prompt für eine KI ist.

## Installieren

Du brauchst einen Mac mit Apple-Chip (M1 oder neuer), macOS 13 oder neuer, etwa 10 GB freien Platz und am
besten 16 GB RAM. Fertige Downloads gibt es auf GitHub nicht: Baue die App selbst (wenige Befehle) oder nutze
ein DMG, das dir jemand gegeben hat.

### Selbst bauen

1. [Homebrew](https://brew.sh/de) installieren, falls noch nicht vorhanden, dann uv: `brew install uv`
2. Code holen und App bauen (Python und alle Bibliotheken holt uv selbst):

   ```bash
   git clone https://github.com/MainzelMennchen/voxprompt.git
   cd voxprompt
   ./scripts/build_app.sh
   ```

3. `dist/voxprompt.app` in den Programme-Ordner legen: `cp -R dist/voxprompt.app /Applications/`
4. voxprompt öffnen, weiter bei [Erste Schritte](#erste-schritte).

### Mit einem DMG

1. DMG öffnen und **voxprompt.app** in den Programme-Ordner ziehen.
2. voxprompt öffnen. Die App ist nicht von Apple beglaubigt, deshalb blockiert macOS sie beim ersten Mal. Meldung
   schließen, dann *Systemeinstellungen → Datenschutz & Sicherheit*, nach unten scrollen und bei „voxprompt“ auf
   **Dennoch öffnen** klicken.
3. Weiter bei [Erste Schritte](#erste-schritte).

### Erste Schritte

1. **Modelle laden:** Beim ersten Start lädt die App ihre Modelle von selbst (einmalig knapp 8 GB). Der
   Fortschritt steht in der Menüleiste; warte auf „Modelle bereit“.
2. **Berechtigungen erteilen** für voxprompt unter *Systemeinstellungen → Datenschutz & Sicherheit*: Mikrofon,
   Eingabeüberwachung und Bedienungshilfen ([wofür](#macos-berechtigungen-nötig-sonst-tut-sich-nichts)).
   Danach voxprompt über die Menüleiste beenden und neu öffnen.
3. **Diktieren:** In ein Textfeld klicken, **rechte Wahltaste (⌥)** halten, sprechen, loslassen. Das Ergebnis
   erscheint in einem kleinen Fenster; **↩** fügt es ein.

Über das Mikrofon-Symbol in der Menüleiste erreichst du das Menü: Sprache (DE/EN), Fachwörter, „Beim Anmelden
starten“, **Beenden**.

## Push-to-Talk

Standard-Taste: **rechte Wahltaste (right ⌥ / `<alt_r>`)**. Halten zum Aufnehmen,
loslassen zum Stoppen. Menüleisten-Symbol und Notch zeigen den Status (bereit, Aufnahme, verarbeitet).
Taste und Verhalten (`hold`/`toggle`) sind in [config.toml](config.toml) unter `[hotkeys]`
einstellbar.

Nach dem Loslassen wird die Aufnahme transkribiert (Parakeet, erkennt Deutsch und Englisch selbst), je nach
Modus nachbearbeitet und das Ergebnis **in die Zwischenablage** gelegt. Danach erscheint das
Prüffenster (↩ fügt ein, s. u.); ohne Prüffenster mit ⌘V einfügen (oder per Auto-Paste).

> Beim **ersten** Lauf lädt voxprompt das Spracherkennungsmodell
> `mlx-community/parakeet-tdt-0.6b-v3` (~2,5 GB) von Hugging Face in seinen eigenen Modellordner
> (siehe unten). Das dauert einmalig ein paar Minuten. Das Modell steht in [config.toml](config.toml)
> (`[transcription] model`).

### macOS-Berechtigungen (nötig, sonst tut sich nichts)

Beim ersten Lauf fragt macOS nicht immer von selbst. Erteile die Rechte manuell unter
*Systemeinstellungen → Datenschutz & Sicherheit*:

- **Eingabeüberwachung (Input Monitoring):** für die globale Push-to-Talk-Taste (pynput).
  Ohne diese Freigabe meldet die Konsole „This process is not trusted!" und die Taste
  feuert nicht.
- **Mikrofon:** für die Aufnahme (sonst nimmt die App nur Stille auf).
- **Bedienungshilfen (Accessibility):** zum Einfügen (⌘V simulieren) und für Bearbeiten (markierten
  Text lesen).

Freigeben musst du die App, von der aus gestartet wird: **voxprompt** bei der gebauten App, dein Terminal beim
Start aus dem Quellcode (als Dienst: siehe Hinweis unter „Als Dienst starten"). Danach die App neu starten.

## Aus dem Quellcode starten (Entwicklung)

```bash
uv run --directory packaging voxprompt   # mit Einstellungen und Modellen der verteilten App
uv run voxprompt                         # mit der config.toml im Projektordner
```

Die `config.toml` im Projektordner ist die Entwicklungs-Config des Autors. Sie zeigt auf Modellordner auf seinem
Mac; passe die Pfade zuerst an (`cleanup_model`, `prompt_model`, `[laya] model_dir`) oder nimm den ersten Befehl.

## Als .app bauen (py2app)

```bash
./scripts/build_app.sh        # -> dist/voxprompt.app (~360 MB, ohne Modelle)
```

Die `.app` ist eigenständig (eigenes Python + alle nativen MLX-Libs) und braucht weder ein
uv-Environment noch einen laufenden Server; sie nutzt das `inprocess`-Backend. Modelle lädt
sie beim ersten Start. Doppelklick startet die Menüleisten-App. Liegt im Schlüsselbund ein selbst signiertes
Zertifikat „voxprompt Lokal“, signiert `build_app.sh` damit; dann bleiben die macOS-Berechtigungen
über neue Builds hinweg erteilt (sonst ad hoc, Berechtigungen nach jedem Build neu erteilen).
Signieren und Notarisieren für die Weitergabe an andere Macs fehlen noch.

### Verteilbares DMG

```bash
brew install create-dmg     # einmalig
./scripts/make_dmg.sh        # -> dist/voxprompt.dmg (Drag-to-Applications)
```

DMG öffnen, **voxprompt.app in den Programme-Ordner ziehen**, fertig. (Hinweis: create-dmg
fährt für das Fensterlayout den Finder per AppleScript; bei einem `AppleEvent timed out`
einfach das Skript erneut laufen lassen.)

## App-Icon austauschen

Das mitgelieferte `assets/icon.png` ist nur ein **Platzhalter**. Eigenes Icon (1024×1024 PNG)
einfach unter `assets/icon.png` ablegen und neu generieren:

```bash
./scripts/make_icons.sh   # baut assets/voxprompt.icns + Menüleisten-Template neu
```

Das Menüleisten-Icon ist ein monochromes **Template** (passt sich an helle/dunkle Menüleiste
an); das App-Icon (`.icns`) kommt beim Build ins `.app`-Bundle.

**Anzeige an der Notch:** Weil die Menüleiste in Vollbild-Apps (z. B. dem Terminal)
ausgeblendet ist, zeigt voxprompt den Status zusätzlich an der Notch, mit denselben
Symbolen. Beim Drücken der Taste klappt sie kurz auf („Aufnahme“), danach zeigt sie
Dauer, beim Verarbeiten drei pulsierende Punkte und schließlich einen Haken bei „Text bereit · ⌘V“.
Mit ⌘V (oder automatischem Einfügen) zieht sie sich zurück. Ohne Notch erscheint sie
oben in der Mitte. Abschalten: `[output] notch = false`. Vorschau ohne Diktat:
`uv run python scripts/notch_demo.py`.

## Erster Start: Modelle laden

Beim allerersten Start lädt voxprompt die benötigten Modelle (Spracherkennung, Laya und bei
`inprocess` das Sprachmodell samt Adaptern; zusammen knapp 8 GB) von Hugging Face. Ein Hinweisfenster
erklärt das, der Fortschritt erscheint als `⬇ %` im Menüleisten-Icon, danach meldet eine
Notification „Modelle bereit". Der App-Start selbst bleibt schnell: die Modelle werden
**lazy** beim ersten Diktat in den Speicher geladen und nach 10 Minuten ohne Diktat wieder
entladen (`[memory] unload_after_minutes`).

Die Modelle liegen im eigenen Ordner der App, `~/Library/Application Support/voxprompt/Modelle`
(ein Unterordner je Modell und Commit). Zum Entfernen die App beenden und den Ordner löschen;
beim nächsten Start lädt sie die Modelle neu.

- **Schon im Hugging-Face-Cache?** Dateien, die mit gleicher Prüfsumme in
  `~/.cache/huggingface` liegen, werden als APFS-Klon übernommen: kein Download, kein
  zusätzlicher Speicherplatz, kein Dialog. Der Hugging-Face-Cache wird nur gelesen, nie verändert.
- **Abgebrochener Download:** wird an der Abbruchstelle fortgesetzt, auch nach einem
  Neustart der App; hängt die Verbindung, versucht voxprompt es automatisch erneut
  (`↓ % ⏸` in der Menüleiste).
- **Vollständigkeit:** Jede Datei wird gegen ihre Prüfsumme geprüft; ein Modell gilt erst
  als installiert, wenn alle Dateien stimmen.
- **Ausschalten, Absturz, Stromausfall:** Eine Datei bekommt ihren endgültigen Namen erst,
  wenn sie geprüft und sicher auf der Platte ist; die Markierung „installiert“ kommt
  zuletzt. Nach einem Neustart macht voxprompt einfach weiter; lädt ein installiertes
  Modell nicht, prüft es die Prüfsummen erneut und repariert nur die kaputten Dateien.
- **Feste Modellstände:** Die Verteil-Config bindet jedes Modell an einen Commit
  (`org/name@commit`); eine App-Version nutzt immer das Modell, mit dem sie getestet wurde.

## LLM-Backend: endpoint vs. inprocess

`[llm] llm_backend` in [config.toml](config.toml):
- **`endpoint`** (Default, Entwicklung): HTTP gegen einen lokalen MLX-Server
  (`llm_endpoint`). Kann den Server automatisch mitstarten (s. u.).
- **`inprocess`** (für die verteilbare App): lädt das Modell über `mlx_lm` direkt in den
  Prozess. **Kein Server, kein Port** nötig. Das Modell wird beim ersten Gebrauch geladen
  und im Leerlauf wieder entladen. Bearbeiten und der eigene Prompt-Adapter (Adapterwechsel) gehen nur hier.

Mit `endpoint` für den Prompt-Modus: `prompt_adapter = ""` setzen und `system_prompts` passend zum Modell des Servers wählen.

## LLM-Server automatisch starten/stoppen

Mit `[llm] manage_server = true` (Standard: aus) fährt voxprompt beim Start den lokalen
LLM-Server selbst hoch und beim Beenden wieder herunter (das geladene Modell wird dabei
entladen). Der Startbefehl steht in `[llm] server_command` ({host}/{port} kommen aus
`llm_endpoint`). Läuft beim Start bereits ein Server unter `llm_endpoint` (z. B. manuell
gestartet), wird er **übernommen und beim Beenden nicht** gestoppt.

So genügt:

```bash
uv run voxprompt          # startet auch den mlx_lm.server
# … diktieren …
# Quit im Menü (oder Strg-C / Prozess beenden) -> Server wird gestoppt, Modell entladen
```

Server-Log: `/tmp/voxprompt-mlx.log`.

> Hinweis: Wer voxprompt als immer laufenden **LaunchAgent** betreibt (s. u.), hat den
> Server faktisch dauerhaft an (KeepAlive startet die App nach Quit neu). Das automatische
> Stoppen beim Beenden greift v. a. im Standalone-Betrieb (`uv run voxprompt`). Für reinen
> On-Demand-Betrieb den LaunchAgent entladen.

## Als Dienst starten (LaunchAgent, Autostart beim Login)

Die gebaute App startet über den Menüpunkt **Beim Anmelden starten** von selbst. Für den
Entwicklungsbetrieb (`uv run`) geht es auch so: voxprompt läuft als **LaunchAgent** (nicht als system LaunchDaemon; eine Menüleisten-App
mit globalen Hotkeys braucht die eingeloggte GUI-Session). Damit startet es automatisch beim
Login, wird nach Absturz/Beenden neu gestartet und übersteht Ab-/Anmelden und Reboot.

```bash
# 1) plist in den LaunchAgents-Ordner kopieren
cp ~/dev/voxprompt/scripts/com.erik.voxprompt.plist ~/Library/LaunchAgents/

# 2) laden (startet die App sofort; RunAtLoad=true)
launchctl load ~/Library/LaunchAgents/com.erik.voxprompt.plist

# Status / Logs
launchctl list | grep voxprompt
tail -f /tmp/voxprompt.err.log   # u. a. die pynput-Berechtigungsmeldung

# Stoppen / entladen (nötig, weil KeepAlive es sonst neu startet)
launchctl unload ~/Library/LaunchAgents/com.erik.voxprompt.plist

# Nach einer plist-Änderung: erst unload, dann load
```

**Wichtig, Berechtigungen für den Dienst:** Mikrofon, Eingabeüberwachung und (für
Auto-Paste) Bedienungshilfen müssen dem Prozess erteilt werden, der jetzt startet; das ist
nicht mehr dein Terminal, sondern der über launchd gestartete Python-Prozess
(`…/voxprompt/.venv/bin/python3`). macOS fragt beim ersten Tastendruck/ersten Mikrofonzugriff;
falls nicht, die Einträge unter *Systemeinstellungen → Datenschutz & Sicherheit* manuell
hinzufügen (Liste über „+" und den Python-Pfad). Nach dem Erteilen einmal
`launchctl unload`/`load`.

> KeepAlive=true heißt: „Quit" im Menü startet den Dienst sofort neu. Zum echten Beenden
> `launchctl unload` benutzen. Pfade in der plist (uv unter `~/.local/bin/uv`,
> Projekt `~/dev/voxprompt`) ggf. anpassen, falls du das Projekt verschiebst.

## Status

Strikt schrittweise gebaut, **alle 8 Schritte fertig** (Gerüst → Audio/Hotkey →
STT+Clipboard → LLM-Client → Modus 2 → Modus 3+Umschaltung → Hardening → LaunchAgent).
Aufnahme → Transkription (Parakeet) → Modus-Nachbearbeitung übers lokale LLM →
Zwischenablage/Auto-Paste, mit VAD, Halluzinations-Guard und Fehler-Notifications. Seitdem dazugekommen:
Laya (Modus-Entscheidung), Parakeet statt Whisper, Notch-Anzeige, Prüffenster mit Live-Text, Fachwörter
und Bearbeiten. Mit dem `endpoint`-Backend muss der Server laufen (`[llm] llm_endpoint` in
[config.toml](config.toml)); die gebaute App rechnet alles im Prozess.

### Auto-Paste (optional)

`[output] auto_paste = true` in [config.toml](config.toml) fügt das Ergebnis nach dem
Kopieren direkt per ⌘V ins fokussierte Feld ein. Braucht zusätzlich die macOS-Freigabe
**Bedienungshilfen (Accessibility)** für den startenden Prozess.

### Prüffenster und Live-Text

Beim Sprechen klappt die Notch auf und zeigt die zuletzt erkannten Worte (`[output] live_text`).
Parakeet erkennt dafür nebenher etwa alle 0,7 s die letzten 20 Sekunden; das ist nur Anzeige, das
Ergebnis wird wie bisher aus der ganzen Aufnahme erkannt.

Nach jedem Diktat erscheint unter der Notch ein kleines Prüffenster (`[output] review`). Das Ergebnis
liegt schon in der Zwischenablage. **↩** fügt die (korrigierte) Fassung in die App ein, in die du diktiert
hast, **⇧↩** macht eine neue Zeile, **esc** schließt es, das Original bleibt in der Zwischenablage (⌘V).
Eine neue Aufnahme schließt ein offenes Fenster wie esc. Hast du einen Namen geändert, schlägt das
Fenster ihn unten als Fachwort vor („Claude“, „DeepSeek“); angehakte kommen mit ↩ in die Liste. Was wie
ein Name aussieht (DeepSeek, E4B, MLX), ist vorausgewählt, normale Wörter nicht. Mit eingeschaltetem
Diktat-Protokoll wird die korrigierte Fassung als richtig gespeichert (`type: review`), für die nächste
Trainingsrunde. Hat Laya den falschen Modus gewählt, erzeugt **⌘K** (oder der Knopf unten rechts) das
Diktat im anderen Modus neu, also „Als Prompt“ oder „Nur bereinigen“, direkt im Fenster. Mit Protokoll wird
das als Korrektur für Laya gespeichert (`type: correction`, `via: review`). Außerhalb des Fensters wird nichts beobachtet. Einfügen mit ↩ braucht wie Auto-Paste die
Freigabe **Bedienungshilfen**; ohne sie bleibt der Text in der Zwischenablage.

## Persönliche Einstellungen

Die gebaute App liest ihre Config aus dem Bundle; Änderungen dort wären nach dem
nächsten Build weg. Eigene Einstellungen gehören deshalb in
`~/Library/Application Support/voxprompt/config.toml`. Die Datei enthält nur, was
abweichen soll, und wird beim Start über die App-Config gelegt (gilt auch für
`uv run`). Sie überlebt jeden Build und jedes Update und kommt nie ins Repo. Ist sie
fehlerhaft, meldet die App das und nutzt die App-Config.

Beispiel: das Diktat-Protokoll (in der verteilten App aus) für dich einschalten:

```toml
[logging]
dictation_log = "~/voxprompt_data/dictations.jsonl"
save_audio = true   # Aufnahmen als WAV in ~/voxprompt_data/audio/
```

## Fachwörter

Namen und Fachbegriffe, die die Spracherkennung oft falsch hört („Deep Seq“, „Cloud“ statt Claude),
kommen in eine eigene Liste: Menü **Fachwörter …** öffnet ein kleines Fenster, ein Wort pro Zeile. Es
speichert beim Tippen automatisch, und schon das nächste Diktat nutzt die neue Liste. Die Liste ist die
Textdatei `~/Library/Application Support/voxprompt/Fachwoerter.txt`.

- Die Spracherkennung kennt die Liste: Hat Parakeet ein Fachwort angefangen, schreibt es dieses lieber
  zu Ende („DeepSeag“ → DeepSeek, „Cloed“ → Claude). Wie bei Handys Engine (transcribe.cpp) wird nur die
  Wahl zwischen Wortstücken beeinflusst, nie ob überhaupt etwas geschrieben wird, und das erste Stück bekommt
  keinen Bonus: Fachwörter tauchen weder in Stille noch mitten in normalen Wörtern auf. Kostet keine Zeit.
- Fast gleich geschriebene Wörter werden direkt nach der Spracherkennung angeglichen
  („Deepseq“ → DeepSeek, „Open Router“ → OpenRouter), nach dem Vorbild von Handy, aber strenger:
  normale Wörter wie „Cloud“ bleiben stehen.
- Das Sprachmodell bekommt die Fachwörter mit, die im Diktat vorkommen könnten, und entscheidet aus dem Zusammenhang, ob „Cloud“ Claude meint.
  Dafür ist E4B ab V3c2 trainiert (Prompt-Sätze `e4b-v3c` und `e4b-v4`).

Abschalten oder anpassen in `[glossary]` der Config (`enabled`, `speech_recognition`, `fuzzy`, `threshold`, `file`).

## Modi

Es gibt nichts auszuwählen: Bei jedem Diktat entscheidet ein kleiner Klassifikator
(Laya) anhand des Textes, der App im Vordergrund (z. B. Mail, Slack, Cursor, claude.ai)
und der Sprache, welches der beiden Ergebnisse du bekommst:

| Ergebnis | was es macht |
|----------|--------------|
| **Bereinigt** | Transkript säubern (Interpunktion, Füllwörter, korrekte engl. Schreibweise) |
| **Prompt** | aus gesprochenem Gedanken-Dump einen einsatzbereiten Prompt bauen: Auftrag zuerst, dann Hintergrund und Anforderungen (beantwortet ihn NICHT) |

Die Benachrichtigung zeigt, was gewählt wurde. Ist der Klassifikator nicht verfügbar,
wird jedes Diktat bereinigt. Im Menü bleibt nur die Sprache (DE/EN, auch per
⌃⌥D / ⌃⌥E, einstellbar in [config.toml](config.toml) unter `[hotkeys]`). Sie gilt
für Diktat und Oberfläche: auf EN sind auch Menü, Mitteilungen, Dialoge und die
Notch-Anzeige englisch.

**Auf Updates prüfen …** meldet ehrlich, was los ist: neue Version, aktuell, noch keine
Version veröffentlicht oder keine Verbindung. Die App ersetzt sich nie selbst.
Selbst gebaute Apps prüfen den neuesten Versions-Tag (`v0.3.0`) in diesem Repo; eine neue
Version heißt dann „mit `git pull` und `scripts/build_app.sh` neu bauen“. Fertige Downloads
gibt es auf GitHub bewusst nicht. Für eine signierte Fassung zeigt `[updates] feed_url`
auf eine kleine JSON-Datei (`{"version": "0.3.0", "url": "https://…"}`), die Vorrang hat.

### Bearbeiten: markierten Text umschreiben

Text markieren, **rechte ⌘ allein gedrückt halten**, sagen, was passieren soll („mach das
förmlicher“, „kürz das auf zwei Sätze“, „mach Stichpunkte daraus“, „übersetz das ins Englische“) und
loslassen. Der umgeschriebene Text kommt ins Prüffenster (oder in die Zwischenablage); mit ↩ bzw. ⌘V
ersetzt er die Markierung. Kürzel mit der rechten ⌘ (⌘C, ⌘V …) bleiben Kürzel: Die Aufnahme startet
erst, wenn die Taste 0,35 s allein gehalten wird. Ist nichts markiert, sagt eine Meldung das.

Dahinter steckt ein eigener LoRA-Adapter für dasselbe Sprachmodell (`4bit/edit_adapter` in
`MainzelMennchen/voxprompt-e4b`); auch der Prompt-Modus hat einen eigenen (`4bit/prompt_adapter`). Die App tauscht
nur die Adaptergewichte im geladenen Modell (~1 ms), es kommt kein zweites Modell in den Speicher. Die Markierung
kommt über die Bedienungshilfen oder per ⌘C aus Apps, die sie nicht melden (Browser, Word, Electron-Apps).
Terminal-Programme, die die Maus selbst verarbeiten (Claude Code im Vollbild, herdr, tmux), kopieren beim Markieren;
voxprompt nimmt dann diese Kopie, wenn sie jünger als eine Minute ist. Dort wird das Ergebnis am Cursor eingefügt
und ersetzt den alten Text nicht. Einstellbar unter `[hotkeys] edit_key` und
`edit_hold_seconds`, ausschalten mit `edit_key = ""`.

Zwei weitere Kürzel helfen, die Modelle mit echter Nutzung zu verbessern:

- **⌃⌥K** – falsch entschieden: das letzte Diktat im anderen Modus neu erzeugen (Bereinigt ↔ Prompt).
- **⌃⌥F** – das letzte Ergebnis war schlecht: für die nächste Trainingsrunde markieren.

Ist `[logging] dictation_log` gesetzt, landet jedes Diktat (Transkript, Ziel-App, Entscheidung,
Ergebnis, Zeiten) samt Korrekturen und Markierungen in einer lokalen JSONL-Datei, optional mit
Audio. Sie verlässt den Rechner nie; `scripts/dictation_report.py` wertet sie aus. In der
verteilten App ist das Protokoll aus.

## Voraussetzungen

- Mac mit Apple Silicon (MLX), macOS 13 oder neuer, 16 GB RAM empfohlen
- Zum Selberbauen: Python 3.12, [uv](https://docs.astral.sh/uv/)
- Nur für das `endpoint`-Backend: ein lokaler OpenAI-kompatibler LLM-Server, z. B.
  `uv run mlx_lm.server --model <Modell> --port 8080`

## Lizenz

© 2026 Erik ([github.com/MainzelMennchen](https://github.com/MainzelMennchen)).

Der Quellcode steht unter der **GNU General Public License v3.0**
([GPL-3.0-only](https://www.gnu.org/licenses/gpl-3.0)). Siehe [LICENSE](LICENSE).

Kurz gesagt: Du darfst voxprompt nutzen, untersuchen, verändern und
weitergeben, auch kommerziell. Wer es oder eine veränderte Fassung weitergibt,
muss das unter derselben Lizenz tun und den Quellcode veröffentlichen.

**Name und Logo:** Die GPL gilt nur für den Code. Der Name „VoxPrompt" und das
App-Icon sind für Forks nicht freigegeben; veränderte Fassungen bitte unter
eigenem Namen und Icon veröffentlichen.

**Fremder Code:** `src/voxprompt/laya.py` enthält aus [Laya](https://github.com/NandhaKishorM/laya)
von Convai Innovations übertragenen Code unter der Apache License 2.0
([LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt)). Die Lizenzen aller mitgelieferten
Bibliotheken zeigt die App im Menü unter „Lizenzen …".

**Modelle:** Die Modelle werden getrennt geladen und haben eigene Lizenzen. Die
VoxPrompt-Modelle (das feinjustierte Gemma 4 E4B und das Laya-Entscheidungsmodell)
und ihre Trainingsdaten stehen unter
[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/): Nutzen,
untersuchen und weitertrainieren ist erlaubt, aber nicht kommerziell, und
abgeleitete Modelle behalten dieselbe Lizenz. Kommerzielle Lizenzen auf Anfrage.
Die Basismodelle behalten ihre ursprünglichen Lizenzen. Die Spracherkennung nutzt [NVIDIA Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) von NVIDIA
unter [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), in der MLX-Umwandlung von mlx-community.

**Zusatzerlaubnis für Nutzer der App:** Die VoxPrompt-Modelle in der offiziellen VoxPrompt-App
oder in einem nicht kommerziellen Fork davon zu nutzen, ist für jeden Zweck erlaubt, auch im
Beruf (zum Beispiel geschäftliche Mails oder Prompts diktieren). Nicht erlaubt bleibt, die
Modelle zu verkaufen, unterzulizenzieren oder in andere kommerzielle Produkte oder Dienste
einzubauen.
