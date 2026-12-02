# Bauplan: Obsidian-Vault-Modus für voxprompt

Auftrag an den lokalen Agent. **Vor jedem Schritt `CLAUDE.md` lesen** — dort stehen
die Architektur, die bisherigen Fallen (macOS-Listener, iCloud, LM Studio) und der
aktuelle Stand.

## Ziel der Funktion

Erik erzählt frei über ein Projekt. voxprompt transkribiert, formt daraus saubere
Dokumentation und schreibt sie **in den Obsidian-Vault** — entweder in eine
passende bestehende Notiz oder in eine neu angelegte. Kein Chat, keine Antwort auf
das Gesagte: dokumentieren, nicht kommentieren (gleiche Disziplin wie Modus 3).

## Arbeitsweise

Gleiches Grundprinzip wie im Rest des Projekts: **strikt schrittweise**. Pro Schritt
nur das Nötige bauen und den Akzeptanztest bestehen, bevor es weitergeht.
Abhängigkeiten erst im jeweiligen Schritt zu `pyproject.toml` hinzufügen.

Jeder Schritt unten hat drei Teile:
- **Randbedingungen** — nicht verhandelbar, das sind Fakten aus dieser Codebasis.
- **Was du selbst entscheidest** — bewusst offen gelassen. Begründe deine Wahl kurz
  im Commit bzw. in `CLAUDE.md`.
- **Akzeptanz** — was funktionieren muss, bevor der nächste Schritt beginnt.

---

## Harte Randbedingungen für das ganze Feature

**Eigener Vault: `~/dev/voxprompt-vault`.** Er ist bereits angelegt (mit
`.obsidian/`, `START-HIER.md` und einem leeren `Projekte/`) und folgt dem Muster
des vorhandenen `~/dev/opencode-agents-vault`. Erik muss ihn in Obsidian einmal
über „Ordner als Vault öffnen" registrieren.

Der echte Vault (`Eriks Vault` in iCloud) ist **kein Ziel** und wird von dieser
Funktion nicht angefasst. Das ist eine bewusste Entscheidung: automatischer
Schreibzugriff auf gewachsene Notizen erst, wenn die Funktion erprobt ist.

Zwei Konsequenzen, die du beide beachten musst:
- Der neue Vault liegt außerhalb von iCloud. Ausgelagerte Dateien, Sync-Konflikte
  und der `UF_HIDDEN`-Ärger aus CLAUDE.md fallen damit weg — bau **keine**
  iCloud-Sonderbehandlung ein, die niemand braucht.
- Trotzdem darfst du den Vault-Pfad nicht fest verdrahten. Er kommt aus
  `config.toml` (`[vault] path`), damit das Ziel später ohne Codeänderung auf den
  echten Vault umgestellt werden kann. Alles, was du über Pfade annimmst, muss
  auch für einen Pfad mit Leerzeichen und Umlauten stimmen (`Eriks Vault`,
  `Projekte/Ocura`) — also `pathlib`, keine String-Konkatenation, keine
  Shell-Aufrufe mit ungequoteten Pfaden.

**Der Vault startet leer.** Genau ein `START-HIER.md` und ein leerer Ordner
`Projekte/`. Der Normalfall der ersten Wochen ist also „es gibt noch keine
passende Notiz" — das ist der Hauptpfad, nicht der Randfall. Siehe Schritt 2.

**Nie zerstören.** In bestehende Notizen wird in der ersten Fassung ausschließlich
**angehängt**, nie umgeschrieben, nie gelöscht. Vor jedem Schreibzugriff eine
Sicherungskopie. Auch wenn der Vault jetzt „nur" die diktierten Notizen enthält:
sobald da ein halbes Jahr Projektdokumentation drin steht, ist er genauso wenig
ersetzbar wie der echte.

**Der Zielpfad kommt vom LLM — behandle ihn als unsicher.** Absolute Pfade, `..`,
führende Slashes, Zeilenumbrüche im Namen: alles muss gegen die Vault-Wurzel
validiert werden. Ein Schreibzugriff außerhalb des Vaults darf strukturell
unmöglich sein, nicht nur unwahrscheinlich.

**Nur EIN pynput-Listener.** Ein zweiter Listener ruft die nicht thread-sichere
Carbon-API parallel auf → reproduzierbarer SIGABRT. Neue Hotkeys gehören in das
bestehende `combos`-Dict in `app.py`.

**UI-Regeln aus der Codebasis.** `rumps`-Aufrufe (Notification, Menü, Alert) nur
auf dem Main-Thread — für Notifications gibt es `_notify()`, das über eine Queue
einreiht und vom 0.2-s-Timer zugestellt wird. Langsame Arbeit gehört in einen
Worker-Thread, nie in den Hotkey-Callback.

**Latenz ist ein Designproblem, kein Detail.** Bereinigen läuft aktuell auf
`qwen3.8-27b` und braucht warm 24–52 s; ein Modellwechsel in LM Studio kostet
zusätzlich 60–90 s (29 GB Reload). Wenn dein Entwurf zwei LLM-Aufrufe hintereinander
macht (Zielnotiz wählen + Text formen), sind das im schlechtesten Fall über zwei
Minuten pro Diktat. Plane das aktiv ein — siehe Schritt 2.

---

## Schritt 1 — `vault.py`: Dateizugriff, keine Intelligenz

Ein Modul, das den Vault kennt und sonst nichts. Kein LLM, keine Prompts, keine
Entscheidungen darüber, wohin etwas geschrieben wird.

Mindestens: Notizen auflisten, eine Notiz lesen, an eine bestehende Notiz anhängen,
eine neue Notiz anlegen. Vault-Pfad aus `config.toml` (`[vault] path`), `~` und
Umgebungsvariablen expandiert.

**Randbedingungen**
- Ausschließen: alles was mit `.` beginnt (`.obsidian/`, `.trash/`, …).
- Pfad-Validierung gegen die Vault-Wurzel (siehe oben). Schreib dafür einen eigenen
  Test mit bösartigen Eingaben (`../../etc/passwd`, `/tmp/x.md`, `foo/../../bar`).
- Fehler als eigene Exception-Klasse mit Klartext-Meldung, tauglich für eine
  Menüleisten-Notification — Muster: `LLMError` in `llm.py`.
- Existiert der Vault-Pfad nicht, ist das ein klarer Fehler — **nicht** stillschweigend
  anlegen. Ein Tippfehler in der Config darf nicht dazu führen, dass Notizen in
  einem frisch erzeugten Geisterordner landen.
- Kein Netzwerk, keine Obsidian-API, keine Plugins. Nur Dateien.

**Was du selbst entscheidest**
- Wie du Anhängen umsetzt. Denk darüber nach, ob `open(..., 'a')` oder
  temp-Datei + `os.replace` hier richtiger ist — die Antwort ist nicht dieselbe wie
  beim Anlegen einer neuen Datei, weil Obsidian die Datei offen haben kann.
- Ob Unterordner beim Anlegen automatisch entstehen dürfen (`Projekte/Neu/X.md`)
  oder nur unterhalb bereits existierender Ordner.
- Wie die Sicherungskopien aussehen und wo sie liegen (nicht im Vault sichtbar!).

**Akzeptanz**
pytest gegen einen temporären Vault deckt Anlegen, Anhängen, Ausschlüsse und die
Pfad-Validierung ab. Zusätzlich live gegen `~/dev/voxprompt-vault`: das Modul
listet `START-HIER.md` (und nichts aus `.obsidian/`), legt eine neue Notiz unter
`Projekte/` an, hängt daran an, und Obsidian zeigt beides. Testnotiz danach
aufräumen.

---

## Schritt 2 — Zielfindung: in welche Notiz gehört das?

Der interessante Teil. Eingabe: das Transkript. Ausgabe: eine Entscheidung —
bestehende Notiz (welche?) oder neue Notiz (welcher Pfad, welcher Titel?).

**Randbedingungen**
- **Der Vault startet leer.** Die ersten Diktate legen zwangsläufig neue Notizen an.
  „Neue Notiz" ist damit der Hauptpfad und muss von Anfang an gut sein — Titel und
  Ablageort müssen stimmen, sonst wächst da in zwei Wochen ein Chaos heran, das
  keine spätere Zielfindung mehr retten kann.
- Ein Index aus Pfad, Titel, Frontmatter-Tags und den ersten Überschriften passt
  vollständig in einen Prompt und wird das bei diesem Vault noch sehr lange tun.
  Bau **keine** Embedding-/Vektor-Lösung. Überleg dir stattdessen, ab welcher
  Notizanzahl dein Ansatz kippt, und schreib die Zahl in `CLAUDE.md`.
- Die Entscheidung muss maschinenlesbar zurückkommen (strukturiert, nicht Prosa),
  und dein Code muss mit einer kaputten Antwort umgehen können, ohne zu schreiben.
- „Ich bin unsicher" muss ein möglicher Ausgang sein und darf nicht heimlich zu
  „schreib halt irgendwohin" werden.

**Was du selbst entscheidest**
- Ob Zielfindung und Textformung ein LLM-Aufruf sind oder zwei. **Lies vorher den
  Latenz-Absatz oben.** Ein zweiter Aufruf gegen ein anderes Modell erzwingt in
  LM Studio einen Modellwechsel — das ist der teuerste Fall. Ein Aufruf gegen das
  kleine schnelle Modell für die Auswahl kann trotzdem richtig sein. Miss es, statt
  zu raten, und schreib die Messung in `CLAUDE.md`.
- Wie „unsicher" behandelt wird: neue Notiz? Nachfragen? In einen Eingangskorb?
- Ob Erik die Zielnotiz auch explizit ansagen können soll („in die Server-Notiz:
  …") und wie du das erkennst.

**Akzeptanz**
Zwei Fälle, beide **ohne Schreibzugriff prüfbar** — die Entscheidung muss sich
testen lassen, bevor sie ausgeführt wird:
1. Leerer Vault, Diktat über ein Projekt → neue Notiz mit brauchbarem Titel an
   brauchbarer Stelle.
2. Vault mit ein paar Notizen (leg dir dafür eine Fixture an, orientiert an der
   Struktur von `Eriks Vault`: `Projekte/Server/Hardware.md`,
   `Projekte/Ocura/Website.md`, …) → ein Diktat über den Heim-Server landet
   nachvollziehbar bei der Server-Notiz, eines über ein neues Thema erzeugt
   trotzdem eine neue Notiz statt sich an die nächstbeste zu hängen.

---

## Schritt 3 — System-Prompt: aus Gerede wird Dokumentation

Neuer Prompt in `src/voxprompt/prompts/`. Analog zu `cleanup.md` und
`prompt_builder.md` aufgebaut.

**Randbedingungen**
- **Nicht antworten, nicht kommentieren, nichts erfinden.** Nur das Gesagte
  dokumentieren. Wenn Erik eine Frage in den Raum stellt, wird die Frage
  dokumentiert, nicht beantwortet. Diese Disziplin ist der Kern des Features.
- Deutsch als Matrixsprache, englische Fachbegriffe korrekt geschrieben (gleiche
  Linie wie `cleanup.md`).
- Das Ergebnis ist Markdown im Stil von Eriks echten Notizen: YAML-Frontmatter mit
  `tags`, ansonsten lockere Struktur, keine Template-Bürokratie. Der Zielvault ist
  leer — schau dir als Vorbild die Notizen in `Eriks Vault` an (nur **lesen**,
  `Projekte/Server/Hardware.md` und `Projekte/Pi Coding Agent.md` sind gute
  Beispiele), damit die diktierten Notizen später zum Rest passen, falls beides
  zusammengeführt wird.
- `prompt_builder.md` bleibt **byte-genau unangetastet** — ein Test sichert das ab.

**Was du selbst entscheidest**
- Ob es einen Prompt gibt oder zwei (neue Notiz vs. Ergänzung einer bestehenden
  sind unterschiedliche Aufgaben: bei der Ergänzung muss sich der Text an bereits
  Vorhandenes anschließen, ohne es zu wiederholen).
- Wie viel Kontext der bestehenden Notiz du dafür mitschickst.
- Ob und wie neu geschriebene Abschnitte markiert werden (Datum? Überschrift?
  Nichts?) — überleg, was Erik in einem halben Jahr in der Notiz sehen will.
- Ob eine DE/EN-Variante nötig ist (`modes.py` hat dafür schon das Muster
  `_CLEANUP_LANGUAGE_VARIANTS`).

**Akzeptanz**
Ein unsauberes, sprunghaftes Diktat über ein Projekt wird zu einem Abschnitt, den
man ohne Nacharbeit in die Notiz stellen würde. Kein erfundener Inhalt, keine
Rückfrage, keine Meta-Kommentare des Modells.

---

## Schritt 4 — Verdrahtung in `app.py`

Der Modus wird bedienbar: Menü, Hotkey, Rückmeldung.

**Randbedingungen**
- Hotkey in das bestehende `combos`-Dict (SIGABRT-Falle, siehe oben).
- Der Modus wird beim Aufnahmestopp festgehalten und in die Pipeline übergeben —
  `_process(wav_path, mode, language)` macht das bereits so, halte dich daran.
- Der Text landet **zusätzlich** in der Zwischenablage. Wenn der Vault-Schreibzugriff
  scheitert, hat Erik sein Diktat trotzdem — das ist die gleiche Fallback-Logik wie
  „LLM nicht verfügbar → Rohtext kopiert".
- Rückmeldung muss den **Zielpfad** nennen. „Gespeichert" ohne Wohin ist nutzlos.

**Was du selbst entscheidest**
- Vierter `Mode` oder ein orthogonales Ausgabeziel neben den bestehenden Modi?
  Beides ist vertretbar. Ein vierter Modus fügt sich nahtlos in Menü, Hotkeys und
  `_mode_models` ein; ein Ausgabeziel wäre konzeptionell sauberer, weil „wohin
  schreiben" und „wie formulieren" verschiedene Achsen sind. Entscheide dich und
  begründe es.
- Ob es einen Menüpunkt „Zuletzt geschriebene Notiz öffnen" gibt (`obsidian://`-URL).
- Welche Taste. `⌘⇧4` liegt nahe, ist aber die macOS-Systemkombi für Screenshots —
  nimm sie **nicht**. Gleiche Kategorie Fehler wie `⌥⌘D` beim Sprachschalter.

**Akzeptanz**
Diktat → Menüleiste meldet die Zieldatei → die Notiz enthält den Abschnitt →
Obsidian zeigt ihn ohne Neustart. Modus per Menü und per Hotkey erreichbar,
Häkchen sitzt richtig.

---

## Schritt 5 — Sicherheit und Fehlerfälle

Erst hier wird das Feature alltagstauglich.

**Randbedingungen**
- **Rückgängig.** Der letzte Schreibzugriff muss sich zurücknehmen lassen. Ohne das
  traut man dem Feature nicht.
- Jede Stufe meldet ihren Fehler als Notification statt abzustürzen — Vault nicht
  gefunden, Datei schreibgeschützt, LLM liefert Unsinn, Zielpfad ungültig,
  Vault-Pfad zeigt ins Leere. Muster: die Stufen-Gliederung in `_process`.
- Ein Trockenlauf-Schalter, der alles rechnet und nur nicht schreibt. Den brauchst
  du selbst zum Testen, ohne den Vault vollzumüllen.
- Testnotizen aus `~/dev/voxprompt-vault` hinterher wieder entfernen.
- **`Eriks Vault` bleibt unangetastet.** Lesen als Stilvorlage ist erlaubt, schreiben
  nicht — auch nicht testweise, auch nicht „nur kurz".

**Was du selbst entscheidest**
- Wie Rückgängig bedient wird (Menüpunkt? Wie weit zurück?).
- Ob ein Bestätigungsschritt vor dem Schreiben sinnvoll ist oder das Feature
  kaputt macht (der Reiz ist ja gerade, dass man nur redet).

**Akzeptanz**
Alle Fehlerfälle einzeln durchgespielt und jeweils mit klarer Meldung beendet, nie
mit einem Absturz und nie mit einem halb geschriebenen File. Rückgängig stellt den
vorherigen Stand exakt her.

---

## Zum Schluss

- `CLAUDE.md` fortschreiben: neuer Abschnitt im Stil der vorhandenen — was gebaut
  wurde, welche Entscheidungen du warum getroffen hast, welche Fallen du gefunden
  hast, was verifiziert ist (mit Zahlen).
- Neue Config-Felder in die Liste unter „Config-Felder" aufnehmen und in
  `config.toml` **und** `packaging/config.toml` kommentiert eintragen.
- Die Testsuite bleibt grün (aktuell 92 Tests).
- Kommentare und Commits auf Deutsch, wie im restlichen Projekt.
