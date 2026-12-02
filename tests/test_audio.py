"""Tests für die VAD-Stufe (Schritt 7) und den Recorder-Zustand."""

from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

import voxprompt.audio as audio


def _write(tmp_path, data: np.ndarray, sr: int = 16_000) -> str:
    path = tmp_path / "x.wav"
    sf.write(path, data, sr, subtype="PCM_16")
    return str(path)


def test_stille_keine_sprache(tmp_path) -> None:
    silent = np.zeros(16_000, dtype=np.float32)  # 1 s Stille
    assert audio.contains_speech(_write(tmp_path, silent)) is False


def test_zu_kurz_ist_leer(tmp_path) -> None:
    tiny = np.zeros(100, dtype=np.float32)  # < eine VAD-Frame
    assert audio.contains_speech(_write(tmp_path, tiny)) is False


class _FakeStream:
    """Minimaler sd.InputStream-Ersatz; kann beim Start gezielt scheitern."""

    def __init__(self, fail_on_start: bool = False, **_kwargs) -> None:
        self.fail_on_start = fail_on_start
        self.started = False
        self.closed = False

    def start(self) -> None:
        if self.fail_on_start:
            raise RuntimeError("Gerät belegt")
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True


def test_start_fehler_hinterlaesst_keinen_aufnahmezustand(monkeypatch) -> None:
    """Scheitert das Öffnen des Streams, darf die App nicht in "nimmt auf" hängen.

    Sonst zeigt das Icon 🔴, es wird aber nichts aufgezeichnet und nichts verarbeitet.
    """
    created: list[_FakeStream] = []

    def fake_input_stream(**kwargs):
        stream = _FakeStream(fail_on_start=True, **kwargs)
        created.append(stream)
        return stream

    monkeypatch.setattr(audio.sd, "InputStream", fake_input_stream)
    rec = audio.Recorder()
    with pytest.raises(RuntimeError):
        rec.start()
    assert rec.is_recording is False       # kein Zombie-Zustand
    assert rec.recording_seconds == 0.0
    assert created[0].closed is True       # kein geleckter PortAudio-Stream
    assert rec._stream is None


def test_stop_schliesst_stream_auch_ohne_aufnahme(monkeypatch) -> None:
    """Ein Stream aus einem Fehlversuch wird beim Stop trotzdem freigegeben."""
    monkeypatch.setattr(audio.sd, "InputStream", lambda **kw: _FakeStream(**kw))
    rec = audio.Recorder()
    leftover = _FakeStream()
    rec._stream = leftover
    assert rec.stop() is None
    assert leftover.closed is True
    assert rec._stream is None


def test_recording_seconds_laeuft_nur_waehrend_aufnahme(monkeypatch) -> None:
    monkeypatch.setattr(audio.sd, "InputStream", lambda **kw: _FakeStream(**kw))
    rec = audio.Recorder()
    assert rec.recording_seconds == 0.0
    rec.start()
    assert rec.is_recording is True
    assert rec.recording_seconds >= 0.0
    rec.stop()  # keine Frames -> None, Zustand trotzdem sauber
    assert rec.recording_seconds == 0.0


def test_energy_fallback_erkennt_lautes_signal(tmp_path, monkeypatch) -> None:
    # webrtcvad ausschalten -> Energie-Fallback erzwingen
    monkeypatch.setattr(audio, "webrtcvad", None)
    rng = np.random.default_rng(0)
    loud = (0.2 * rng.standard_normal(16_000)).astype(np.float32)
    assert audio.contains_speech(_write(tmp_path, loud)) is True
    silent = np.zeros(16_000, dtype=np.float32)
    assert audio.contains_speech(_write(tmp_path, silent)) is False
