# voxprompt Vault

Dieser Vault gehört dem Diktier-Modus von voxprompt. Alles hier drin ist
**per Sprache entstanden**: Erik erzählt frei über ein Projekt, voxprompt
transkribiert, formt daraus Dokumentation und schreibt sie hierher — in eine
passende bestehende Notiz oder in eine neu angelegte.

Bewusst getrennt von „Eriks Vault":
- Der echte Vault liegt in iCloud und enthält gewachsene Notizen. Ein
  automatischer Schreibzugriff hat da nichts zu suchen, solange die Funktion
  nicht erprobt ist.
- Dieser Vault liegt unter `~/dev/`, also außerhalb von iCloud — keine
  ausgelagerten Dateien, keine Sync-Konflikte.

Das Ziel ist über `[vault] path` in `config.toml` umstellbar. Wenn sich die
Funktion bewährt, kann sie später auf den echten Vault zeigen.

## Konventionen

- `Projekte/` — je Projekt eine Notiz oder ein Unterordner.
- Frontmatter mit `tags`, wie im echten Vault.

## Sicherheitsnetz

Der Core-Plugin „Dateiwiederherstellung" (file-recovery) ist aktiv: Obsidian legt
Snapshots an, falls doch mal etwas überschrieben wird.
