"""Live-Text: während der Aufnahme laufend erkennen, was bisher gesagt wurde (nur zur Anzeige).

Alle INTERVAL_S Sekunden werden die letzten WINDOW_S Sekunden der laufenden Aufnahme mit
Parakeet erkannt (gierig, wie das normale Diktat; bei 20 s Audio ~0,2 s). Das Ergebnis zeigt
die Notch. Das eigentliche Diktat erkennt danach wie bisher die ganze Aufnahme; der Live-Text
fließt nirgends ein.

Läuft nur, solange nichts anderes rechnet (`busy()`), damit Parakeet nicht gleichzeitig von
zwei Threads benutzt wird. stop() wartet, bis der Thread fertig ist.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

INTERVAL_S = 0.7
WINDOW_S = 20.0
MIN_AUDIO_S = 0.6


class LiveTranscriber:
    def __init__(self, recorder, transcribe_fn: Callable, busy: Callable[[], bool] = lambda: False):
        """transcribe_fn(audio) -> str; recorder.snapshot(seconds) liefert das Audio."""
        self._recorder = recorder
        self._transcribe = transcribe_fn
        self._busy = busy
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._text = ""

    @property
    def text(self) -> str:
        with self._lock:
            return self._text

    def start(self) -> None:
        self.stop()
        self._stop = threading.Event()
        with self._lock:
            self._text = ""
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True,
                                        name="voxprompt-live")
        self._thread.start()

    def stop(self) -> None:
        t, self._thread = self._thread, None
        self._stop.set()
        if t is not None and t is not threading.current_thread():
            t.join(timeout=3.0)
        with self._lock:
            self._text = ""

    def _run(self, stop: threading.Event) -> None:
        sr = getattr(self._recorder, "sample_rate", 16000)
        while not stop.wait(INTERVAL_S):
            if self._busy():
                continue
            audio = self._recorder.snapshot(WINDOW_S)
            if audio is None or len(audio) < MIN_AUDIO_S * sr:
                continue
            try:
                text = self._transcribe(audio)
            except Exception as exc:  # Anzeige ist Zugabe: nie das Diktat stören
                print(f"[voxprompt] Live-Text ausgesetzt: {exc}", flush=True)
                return
            if not stop.is_set():
                with self._lock:
                    self._text = " ".join(text.split())
            time.sleep(0)


def tail(text: str, max_chars: int) -> str:
    """Das Ende des Textes, an einer Wortgrenze abgeschnitten, mit „…“ vorn."""
    text = " ".join(text.split())
    if len(text) <= max_chars:
        return text
    cut = text[-max_chars:]
    space = cut.find(" ")
    if 0 <= space < max_chars // 3:
        cut = cut[space + 1:]
    return "… " + cut
