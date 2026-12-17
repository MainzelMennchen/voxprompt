"""Tests für die Logdatei der gebauten App."""

from __future__ import annotations

import sys

from voxprompt import applog


def test_text_im_quellcode_lauf_ganz(monkeypatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert applog.text_for_log("Hallo Welt") == "'Hallo Welt'"


def test_text_im_bundle_nur_laenge(monkeypatch) -> None:
    """Die verteilte App schreibt kein Diktat ins Log (Protokoll ist dort bewusst aus)."""
    monkeypatch.setattr(sys, "frozen", "macosx_app", raising=False)
    assert applog.in_bundle()
    assert applog.text_for_log("Geheimes Diktat") == "<15 Zeichen>"
    assert applog.text_for_log(None) == "None"


def test_setup_schreibt_mit_zeitstempel_und_rotiert(tmp_path, monkeypatch) -> None:
    import faulthandler

    log = tmp_path / "Logs" / "voxprompt.log"
    log.parent.mkdir()
    log.write_text("x" * 20)
    monkeypatch.setattr(applog, "MAX_BYTES", 10)
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    try:
        assert applog.setup(str(log)) == str(log)
        print("eins")
        print("zwei", file=sys.stderr)
    finally:
        faulthandler.enable(file=sys.__stderr__)
    assert (tmp_path / "Logs" / "voxprompt.log.1").read_text() == "x" * 20
    lines = log.read_text().splitlines()
    assert "Start, Version" in lines[0]
    assert lines[1].endswith(" eins") and lines[2].endswith(" zwei")
    assert lines[1][:4].isdigit()  # Datum vorne
