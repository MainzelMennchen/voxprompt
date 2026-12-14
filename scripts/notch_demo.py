"""Vorschau der Notch-Anzeige ohne Diktat: spielt einen Ablauf durch.

    uv run python scripts/notch_demo.py            # einmal (ca. 12 s)
    uv run python scripts/notch_demo.py --loop     # endlos, Strg-C beendet
    uv run python scripts/notch_demo.py --raw      # Ablauf mit Rohtext (LLM-Fehler)

Ablauf: Taste gedrückt und gesprochen (4 s) -> Verarbeitung (Höre zu, Ordne ein,
Bereinige) -> fertig mit Haken -> nach 3 s "⌘V" -> Anzeige zieht sich zurück.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import AppKit
from PyObjCTools import AppHelper

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voxprompt import notch  # noqa: E402

ASSETS = ROOT / "assets"
ICONS = {
    "idle": str(ASSETS / "menubar_template.tiff"),
    "recording": str(ASSETS / "menubar_recording_template.tiff"),
    "thinking": str(ASSETS / "menubar_thinking_template.tiff"),
}

# (Start, Ende, Ereignis) in Sekunden ab Beginn
TIMELINE = [
    (0.0, 4.0, "recording"),
    (4.0, 5.0, "transcribing"),
    (5.0, 5.4, "deciding"),
    (5.4, 6.8, "cleaning"),
]
RESULT_AT = 6.8
PASTE_AT = 9.8
END_AT = 11.5


def main() -> None:
    loop = "--loop" in sys.argv
    raw = "--raw" in sys.argv
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    island = notch.NotchIsland(ICONS)
    model = notch.IslandModel()
    state = {"t0": time.monotonic(), "result": False, "pasted": False}

    def tick(_timer) -> None:  # noqa: ANN001
        now = time.monotonic()
        t = now - state["t0"]
        recording = any(a <= t < b and e == "recording" for a, b, e in TIMELINE)
        phase = next((e for a, b, e in TIMELINE if a <= t < b and e != "recording"), None)
        if t >= RESULT_AT and not state["result"]:
            state["result"] = True
            if raw:
                model.result("raw", now, "Rohtext bereit", "⌘V")
            else:
                model.result("done", now, "Text bereit", "⌘V")
        if t >= PASTE_AT and not state["pasted"]:
            state["pasted"] = True
            model.pasted(now)
        island.render(model.state(now, recording, rec_seconds=t, phase=phase))
        if t >= END_AT:
            if loop:
                state.update(t0=now, result=False, pasted=False)
            else:
                AppHelper.stopEventLoop()

    timer = AppKit.NSTimer.timerWithTimeInterval_repeats_block_(0.1, True, tick)
    AppKit.NSRunLoop.mainRunLoop().addTimer_forMode_(timer, AppKit.NSRunLoopCommonModes)
    AppHelper.runEventLoop(installInterrupt=True)


if __name__ == "__main__":
    main()
