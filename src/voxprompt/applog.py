"""Logdatei der gebauten App.

Aus dem Finder gestartet schreibt ein py2app-Bundle stdout/stderr nach /dev/null; Fehler
der laufenden App wären dann nicht mehr nachvollziehbar. Im Bundle landen die Meldungen
deshalb mit Zeitstempel in ~/Library/Logs/voxprompt.log (bei 5 MB auf .1 rotiert).

Diktierter Text gehört nicht in diese Datei: das Diktat-Protokoll ist in der verteilten
App bewusst aus. Meldungen, die Text enthalten, gehen über text_for_log().
"""

from __future__ import annotations

import faulthandler
import os
import sys
import time
from typing import TextIO

LOG_PATH = os.path.expanduser("~/Library/Logs/voxprompt.log")
MAX_BYTES = 5 * 1024 * 1024


def in_bundle() -> bool:
    """True in der gebauten App (py2app setzt sys.frozen), False beim Start aus dem Quellcode."""
    return bool(getattr(sys, "frozen", False))


def text_for_log(text: str | None) -> str:
    """Diktierten Text für eine Konsolenmeldung: im Quellcode-Lauf ganz, im Bundle nur die Länge."""
    if text is None:
        return "None"
    return f"<{len(text)} Zeichen>" if in_bundle() else repr(text)


class _TimestampWriter:
    """Schreibt in eine Datei und setzt an jeden Zeilenanfang Datum und Uhrzeit."""

    def __init__(self, f: TextIO) -> None:
        self._f = f
        self._line_start = True

    def write(self, s: str) -> int:
        out = []
        for part in s.splitlines(keepends=True):
            if self._line_start:
                out.append(time.strftime("%Y-%m-%d %H:%M:%S "))
            out.append(part)
            self._line_start = part.endswith("\n")
        self._f.write("".join(out))
        self._f.flush()
        return len(s)

    def flush(self) -> None:
        self._f.flush()

    def fileno(self) -> int:
        return self._f.fileno()

    def isatty(self) -> bool:
        return False


def _rotate(path: str) -> None:
    try:
        if os.path.getsize(path) > MAX_BYTES:
            os.replace(path, path + ".1")
    except OSError:
        pass


def setup(path: str = LOG_PATH) -> str | None:
    """Leitet stdout/stderr in die Logdatei um. Gibt den Pfad zurück, None bei Fehlern."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _rotate(path)
        f = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 (lebt so lange wie die App)
    except OSError:
        return None
    writer = _TimestampWriter(f)
    sys.stdout = writer  # type: ignore[assignment]
    sys.stderr = writer  # type: ignore[assignment]
    faulthandler.enable(file=f)  # harte Abstürze (z. B. in nativen Bibliotheken)
    from voxprompt import __version__

    print(f"[voxprompt] ===== Start, Version {__version__}, PID {os.getpid()} =====", flush=True)
    return path
