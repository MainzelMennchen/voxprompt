"""Diktat-Protokoll: jedes Diktat, jede Korrektur und Markierung als JSONL-Zeile.

Datengrundlage für das Verbessern der eigenen Modelle (Laya v2, E4B v2) mit
echten Diktaten. Liegt nur lokal (Standard ~/voxprompt_data/), nie im Repo:
die Zeilen enthalten den vollen diktierten Text.

Eine Zeile pro Ereignis (append-only, Schema in `SCHEMA`):

- type "dictation": ein Diktat mit Transkript, Ziel-App, Laya-Entscheidung,
  verwendetem Modell, Ergebnis, Zeiten und Status
  (ok | silence | hallucination | transcribe_error | llm_error | error).
- type "correction": Laya lag falsch, das Diktat wurde im anderen Modus neu
  erzeugt (Kürzel, Standard ⌃⌥K). `ref` zeigt auf die id des Diktats.
- type "flag": das Ergebnis war schlecht (Kürzel, Standard ⌃⌥F). `ref` wie oben.
- type "review": im Prüffenster übernommen. `output` = Ergebnis des Modells, `edited` = die
  eingefügte Fassung (von Hand korrigiert, wenn `changed`), `glossary_added` = dabei gelernte
  Fachwörter. `ref` wie oben. Eine übernommene Fassung gilt als geprüft richtig.

Für Laya zählt pro Diktat die LETZTE Entscheidung: die ursprüngliche, falls nicht
korrigiert, sonst das `to` der letzten Korrektur.

Logging darf den Diktat-Ablauf nie stören: `write()` wirft nie.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = 1


def new_id() -> str:
    """Sortierbare, eindeutige id, z. B. '20261202-174501-3fa9'."""
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


class DictationLog:
    def __init__(self, path: str | Path | None, save_audio: bool = False) -> None:
        self.path = Path(path).expanduser() if path else None
        self.save_audio_enabled = bool(save_audio) and self.path is not None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.path is not None

    @property
    def audio_dir(self) -> Path | None:
        return self.path.parent / "audio" if self.path else None

    def write(self, record: dict) -> bool:
        """Hängt ein Ereignis an. True wenn geschrieben, False bei Fehler/aus."""
        if self.path is None:
            return False
        try:
            entry = {"schema": SCHEMA, "ts": datetime.now().astimezone().isoformat(timespec="seconds")}
            entry.update(record)
            line = json.dumps(entry, ensure_ascii=False)
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                # Nur für den Nutzer lesbar: enthält alles, was diktiert wurde.
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            return True
        except Exception as exc:  # noqa: BLE001 — Logging darf den Hauptflow nie stören
            print(f"[voxprompt] Diktat-Protokoll fehlgeschlagen (ignoriert): {exc}", flush=True)
            return False

    def keep_audio(self, wav_path: str | Path, rec_id: str) -> str | None:
        """Kopiert die Aufnahme nach audio/<id>.wav (falls eingeschaltet). Pfad oder None."""
        if not self.save_audio_enabled:
            return None
        try:
            target = self.audio_dir / f"{rec_id}.wav"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(wav_path, target)
            os.chmod(target, 0o600)
            return str(target)
        except Exception as exc:  # noqa: BLE001
            print(f"[voxprompt] Audio nicht gespeichert (ignoriert): {exc}", flush=True)
            return None


def read(path: str | Path) -> list[dict]:
    """Liest alle Ereignisse (kaputte Zeilen werden übersprungen)."""
    events = []
    p = Path(path).expanduser()
    if not p.exists():
        return events
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def merged(events: list[dict]) -> list[dict]:
    """Diktate mit ihren Korrekturen/Markierungen zusammengeführt.

    Jedes Diktat bekommt `final_mode` (nach der letzten Korrektur), `final_output`,
    `corrections` (Anzahl) und `flagged` (bool).
    """
    by_id: dict[str, dict] = {}
    order: list[dict] = []
    for ev in events:
        if ev.get("type") == "dictation":
            d = dict(ev, final_mode=ev.get("mode"), final_output=ev.get("output"),
                     corrections=0, flagged=False)
            order.append(d)
            if ev.get("id"):
                by_id[ev["id"]] = d
        elif ev.get("type") in ("correction", "flag") and ev.get("ref") in by_id:
            d = by_id[ev["ref"]]
            if ev["type"] == "correction" and ev.get("output") is not None:
                d["corrections"] += 1
                d["final_mode"] = ev.get("to")
                d["final_output"] = ev.get("output")
            elif ev["type"] == "flag":
                d["flagged"] = True
    return order
