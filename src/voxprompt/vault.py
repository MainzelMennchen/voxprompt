"""Reiner Dateizugriff auf den Obsidian-Vault.

Kein LLM, keine Intelligenz – nur robuste Basisoperationen: Pfade validieren,
Notizdateien auflisten, lesen, anhängen und (atomar) erstellen. Vor jedem
Schreibzugriff wird eine Sicherungskopie der betroffenen Datei angelegt.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path


class VaultError(Exception):
    """Klartext-Fehler aus der Vault-Stufe — geeignet für eine Menüleisten-Notification."""


class Vault:
    """Sichere Dateizugriffe auf einen Obsidian-Vault (reine stdlib, kein Netz)."""

    def __init__(self, root: Path, backup_dir: Path | None = None) -> None:
        root = Path(root).expanduser()
        self._backup_dir = (
            backup_dir or Path.home() / ".voxprompt" / "vault-backups"
        ).expanduser()
        if not root.exists() or not root.is_dir():
            raise VaultError(f"Vault nicht gefunden: {root}")
        self._root = root

    @classmethod
    def from_config(cls, config: dict) -> Vault | None:
        """Erzeugt eine Vault-Instanz aus dem Config-Dict.

        `config["vault"]["path"]` wird (auch mit Umgebungsvariablen und `~`)
        aufgelöst; leer fehlt → None (Vault-Funktion einfach aus).
        """
        vault_cfg = config.get("vault") or {}
        path = str(vault_cfg.get("path") or "").strip()
        if not path:
            return None
        return cls(Path(os.path.expandvars(path)).expanduser())

    def resolve(self, rel_path: str) -> Path:
        """Validiert einen relativen Vault-Pfad und löst ihn absolut auf.

        Abgewiesen (VaultError): leer, führt mit "/", enthält NUL- oder
        Steuerzeichen (z.B. "\\n") oder die erste Komponente fängt mit "." an.
        Das Ergebnis muss innerhalb des Vaults liegen (Escape-Tricks wie
        "../" fallen durch den relative_to-Check).
        """
        if not rel_path.strip():
            raise VaultError("Pfad darf nicht leer sein")
        if rel_path.startswith("/"):
            raise VaultError(f"Pfad muss relativ zum Vault sein: {rel_path!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in rel_path):
            raise VaultError(f"Pfad enthält verbotene Steuerzeichen: {rel_path!r}")
        first_component = rel_path.split("/", 1)[0]
        if first_component.startswith("."):
            raise VaultError(f"Versteckte Pfade sind nicht erlaubt: {rel_path!r}")
        candidate = (self._root / rel_path).resolve()
        root = self._root.resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            raise VaultError(f"Pfad outside des Vaults abgelehnt: {rel_path!r}") from None
        return candidate

    def list_notes(self) -> list[str]:
        """Alle Markdown-Notizen als sortierte relative POSIX-Pfade.

        Verzeichnisse und Dateien, die mit "." beginnen (z.B. ".obsidian",
        ".trash"), werden ignoriert; nur Endung ".md" (case-insensitiv).
        """
        notes: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self._root):
            # In-place-Filter: versteckte Verzeichnisse gar nicht betreten.
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for filename in filenames:
                if filename.startswith("."):
                    continue
                if not filename.lower().endswith(".md"):
                    continue
                notes.append(
                    (Path(dirpath) / filename).relative_to(self._root).as_posix()
                )
        return sorted(notes)

    def read_note(self, rel_path: str) -> str:
        """Liest eine Notiz als UTF-8-Text."""
        p = self.resolve(rel_path)
        if not p.is_file():
            raise VaultError(f"Notiz nicht gefunden: {rel_path}")
        return p.read_text(encoding="utf-8")

    def _backup(self, target: Path) -> None:
        """Legt eine Zeitstempel-Sicherung von ``target`` im Backup-Ordner an."""
        self._backup_dir.mkdir(parents=True, exist_ok=True)
        rel = target.relative_to(self._root.resolve()).as_posix().replace("/", "_")
        name = datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "_" + rel
        shutil.copy2(target, self._backup_dir / name)

    def append_note(self, rel_path: str, text: str) -> None:
        """Hängt ``text`` an eine existierende Notiz an.

        Vorher Sicherungskopie; fehlt der letzte Zeilenumbruch, wird
        zuerst eine Leerzeile eingefügt, damit keine Sätze zusammenkleben.
        """
        p = self.resolve(rel_path)
        if not p.is_file():
            raise VaultError(f"Notiz nicht gefunden: {rel_path}")
        self._backup(p)
        existing = p.read_bytes()
        needs_newline = bool(existing) and not existing.endswith(b"\n")
        with p.open("a", encoding="utf-8") as fh:
            if needs_newline:
                fh.write("\n")
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())

    def create_note(self, rel_path: str, content: str) -> None:
        """Erstellt eine neue Notiz atomar.

        Über eine existierende Datei wird nie geschrieben; Zieldateien in
        neuen Ordnern werden vorher angelegt. Das Schreiben läuft über eine
        temporäre Datei im selben Ordner + os.replace (atomar, kein
        halbgeschriebenes Ziel bei Abbruch).
        """
        p = self.resolve(rel_path)
        if p.exists():
            raise VaultError(f"Notiz existiert bereits: {rel_path}")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(
            dir=p.parent,
            suffix=".tmp",
            mode="w",
            encoding="utf-8",
            delete=False,
        )
        try:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp.name, p)
        except BaseException:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
            raise
