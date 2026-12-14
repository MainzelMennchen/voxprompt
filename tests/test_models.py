"""Tests für die Modell-Verwaltung (Phase 2, Schritt 2)."""

from __future__ import annotations

import os

from voxprompt import models as models_mod


def test_lokaler_pfad_gilt_als_vorhanden(tmp_path) -> None:
    """Ein lokales Modellverzeichnis darf keinen Download auslösen."""
    d = tmp_path / "prompt-tuner-8b"
    d.mkdir()
    assert models_mod.is_local_path(str(d)) is True
    assert models_mod.is_cached(str(d)) is True
    assert models_mod.is_local_path(str(tmp_path / "gibtsnicht")) is False
    assert models_mod.is_local_path("") is False


def test_required_models_beachtet_backend_pro_modus(tmp_path) -> None:
    """Nur in-process laufende Modelle muss die App selbst vorhalten."""
    cfg = {
        "transcription": {"whisper_model": "whisper-x"},
        "llm": {
            "llm_backend": "endpoint",
            "llm_model": "server-modell",
            "cleanup_model": "gguf-auf-dem-server",
            "cleanup_backend": "endpoint",
            "prompt_model": "mlx/finetune",
            "prompt_backend": "inprocess",
        },
    }
    req = models_mod.required_models(cfg)
    assert req == {"Spracherkennung": "whisper-x", "Sprachmodell (Prompt)": "mlx/finetune"}
    # Reines endpoint-Setup: nur Whisper.
    cfg["llm"]["prompt_backend"] = "endpoint"
    assert models_mod.required_models(cfg) == {"Spracherkennung": "whisper-x"}

import importlib

import voxprompt.models as models


def test_required_models_ist_backend_abhaengig() -> None:
    base = {"transcription": {"whisper_model": "w"}, "llm": {"llm_model": "l"}}
    ep = {**base, "llm": {"llm_backend": "endpoint", "llm_model": "l"}}
    ip = {**base, "llm": {"llm_backend": "inprocess", "llm_model": "l"}}
    # endpoint: nur Whisper (LLM lädt der Server)
    assert models.required_models(ep) == {"Spracherkennung": "w"}
    # inprocess: Whisper + Sprachmodell
    assert models.required_models(ip) == {"Spracherkennung": "w", "Sprachmodell": "l"}


def test_required_models_enthaelt_per_modus_modelle() -> None:
    """inprocess: cleanup_model/prompt_model zählen mit, Duplikate nur einmal."""
    cfg = {
        "transcription": {"whisper_model": "w"},
        "llm": {
            "llm_backend": "inprocess",
            "llm_model": "stock",
            "cleanup_model": "stock",  # gleiches Repo wie Default -> kein Duplikat
            "prompt_model": "tuner",
        },
    }
    assert models.required_models(cfg) == {
        "Spracherkennung": "w",
        "Sprachmodell": "stock",
        "Sprachmodell (Prompt)": "tuner",
    }
    # endpoint: per-Modus-Modelle hostet der Server, kein Download nötig.
    cfg["llm"]["llm_backend"] = "endpoint"
    assert models.required_models(cfg) == {"Spracherkennung": "w"}


def _vollstaendig(d) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text("{}")
    (d / "model.safetensors").write_text("x")


def test_is_cached_und_missing(monkeypatch, tmp_path) -> None:
    present = tmp_path / "present"
    _vollstaendig(present)

    def fake_snapshot(repo, local_files_only=False, **kw):
        if repo == "present":
            return str(present)
        raise FileNotFoundError(repo)

    monkeypatch.setattr(models, "snapshot_download", fake_snapshot)
    assert models.is_cached("present") is True
    assert models.is_cached("absent") is False

    cfg = {
        "transcription": {"whisper_model": "present"},
        "llm": {"llm_backend": "inprocess", "llm_model": "absent"},
    }
    assert models.missing_models(cfg) == [("Sprachmodell", "absent")]


def test_repo_cache_dir() -> None:
    d = models._repo_cache_dir("mlx-community/Qwen3.5-9B-MLX-4bit")
    assert d.endswith("models--mlx-community--Qwen3.5-9B-MLX-4bit")


def test_blobs_size_summiert_dateien(tmp_path, monkeypatch) -> None:
    # blobs/-Verzeichnis mit zwei „heruntergeladenen" Dateien simulieren
    repo = "org/model"
    blobs = tmp_path / "models--org--model" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "a").write_bytes(b"x" * 100)
    (blobs / "b.incomplete").write_bytes(b"y" * 50)
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))
    assert models._blobs_size(repo) == 150


def test_install_session_caches_cached_und_idempotent() -> None:
    models.install_session_caches()
    mod = importlib.import_module("mlx_whisper.transcribe")
    assert hasattr(mod.load_model, "cache_info")  # ist jetzt lru_cache
    loader = mod.load_model
    models.install_session_caches()  # zweiter Aufruf darf nicht erneut wrappen
    assert mod.load_model is loader


def test_split_repo_mit_und_ohne_unterordner() -> None:
    assert models.split_repo("org/name") == ("org/name", "")
    assert models.split_repo("org/name/mlx") == ("org/name", "mlx")
    assert models.split_repo("org/name/a/b/") == ("org/name", "a/b")


def test_required_models_laya_aus_dem_hub_nur_ohne_lokalen_ordner() -> None:
    cfg = {"transcription": {"whisper_model": "w"}, "llm": {"llm_backend": "endpoint"},
           "laya": {"model_repo": "org/laya/mlx"}}
    assert models.required_models(cfg) == {"Spracherkennung": "w", "Entscheidungsmodell": "org/laya/mlx"}
    cfg["laya"]["model_dir"] = "/irgendwo/lokal"
    assert models.required_models(cfg) == {"Spracherkennung": "w"}


def test_bundle_config_laedt_e4b_und_laya() -> None:
    """Die Verteil-Config zeigt auf E4B v2.5 mit passendem Prompt-Satz und auf Laya."""
    import tomllib
    from pathlib import Path

    cfg = tomllib.loads((Path(__file__).parent.parent / "packaging" / "config.toml").read_text())
    req = models.required_models(cfg)
    assert req == {
        "Spracherkennung": "mlx-community/whisper-large-v3-mlx",
        "Sprachmodell": "MainzelMennchen/voxprompt-e4b",
        "Entscheidungsmodell": "MainzelMennchen/LayaVoxprompt/mlx",
    }
    assert cfg["llm"]["system_prompts"] == "e4b-v24"
    assert cfg["logging"]["dictation_log"] == "" and cfg["logging"]["training_log"] == ""


def test_local_path_nimmt_aeltere_vollstaendige_fassung(tmp_path, monkeypatch) -> None:
    """Zeigt "main" auf eine Fassung ohne den Unterordner, gilt die geladene ältere."""
    repo_dir = tmp_path / "models--org--laya"
    alt = repo_dir / "snapshots" / "alt" / "mlx"
    alt.mkdir(parents=True)
    (alt / "weights.safetensors").write_text("x")
    (alt / "config.json").write_text("{}")
    neu = repo_dir / "snapshots" / "neu"               # neuere Fassung, nur README geladen
    (neu / "mlx").mkdir(parents=True)
    (neu / "mlx" / "README.md").write_text("x")
    (repo_dir / "refs").mkdir()
    (repo_dir / "refs" / "main").write_text("neu")
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))

    def kein_treffer(*_a, **_k):
        raise FileNotFoundError("nicht im Cache")

    monkeypatch.setattr(models, "snapshot_download", kein_treffer)
    assert models.local_path("org/laya/mlx") == str(alt)
    assert models.is_cached("org/laya/mlx") is True
    assert models.is_cached("org/anderes/mlx") is False


def test_nur_readme_gilt_nicht_als_vorhanden(tmp_path, monkeypatch) -> None:
    """Eine Fassung mit nur README.md (geänderte Modellkarte) darf keinen Download verhindern."""
    snap = tmp_path / "models--org--llm" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "README.md").write_text("x")
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr(models, "snapshot_download",
                        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert models.is_cached("org/llm") is False

    # Aufgeteilte Gewichte: erst mit allen Teilen vollständig.
    (snap / "config.json").write_text("{}")
    (snap / "model.safetensors.index.json").write_text(
        '{"weight_map": {"a": "model-1.safetensors", "b": "model-2.safetensors"}}')
    (snap / "model-1.safetensors").write_text("x")
    assert models.is_cached("org/llm") is False
    (snap / "model-2.safetensors").write_text("x")
    assert models.is_cached("org/llm") is True


def _abgebrochen(tmp_path, monkeypatch):
    """Cache wie nach einem abgebrochenen Download: main zeigt auf eine Fassung mit
    Config, Tokenizer und Index, aber ohne die Gewichte (so am 12.12. beim E4B)."""
    repo_dir = tmp_path / "models--org--llm"
    snap = repo_dir / "snapshots" / "neu"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    (snap / "tokenizer.json").write_text("{}")
    (snap / "model.safetensors.index.json").write_text(
        '{"weight_map": {"a": "model-00001-of-00002.safetensors",'
        ' "b": "model-00002-of-00002.safetensors"}}')
    blobs = repo_dir / "blobs"
    blobs.mkdir()
    (blobs / "abc").write_text("{}")
    (blobs / "def.incomplete").write_bytes(b"x" * 10)
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))
    # snapshot_download(local_files_only=True) liefert die Fassung, ohne zu prüfen.
    monkeypatch.setattr(models, "snapshot_download", lambda *a, **k: str(snap))
    return snap


def test_abgebrochener_download_gilt_als_fehlend(tmp_path, monkeypatch) -> None:
    _abgebrochen(tmp_path, monkeypatch)
    assert models.is_cached("org/llm") is False
    assert models.has_partial_download("org/llm") is True
    assert models.has_partial_download("org/anderes") is False
    cfg = {"transcription": {"whisper_model": "org/llm"}, "llm": {"llm_backend": "endpoint"}}
    assert models.missing_models(cfg) == [("Spracherkennung", "org/llm")]
    import pytest
    with pytest.raises(FileNotFoundError):
        models.local_path("org/llm")


# --- Fortsetzbarer Download (eigener HTTP-Range-Download für große Dateien) ---

import hashlib as _hashlib

import httpx
import pytest

DATA = bytes(range(256)) * 12  # 3072 Bytes


def _server(monkeypatch, plan):
    """Fake-Hub: plan ist eine Liste von Antworten pro Anfrage.

    Eintrag: ("ok", None) = ab Range liefern | ("cut", n) = n Bytes, dann hängt es
    (ReadTimeout) | ("ignore_range", None) = 200 mit ganzer Datei | ("dead", None) =
    keine Verbindung | ("status", code).
    """
    seen = []

    def handler(request):
        rng = request.headers.get("range")
        seen.append(rng)
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        kind, arg = plan.pop(0) if plan else ("ok", None)
        if kind == "dead":
            raise httpx.ConnectError("kein Netz", request=request)
        if kind == "status":
            return httpx.Response(arg)
        if kind == "ignore_range":
            return httpx.Response(200, content=DATA)
        body = DATA[start:]
        code = 206 if rng else 200
        if kind == "cut":
            def gen():
                yield body[:arg]
                raise httpx.ReadTimeout("hängt", request=request)
            return httpx.Response(code, content=gen())
        return httpx.Response(code, content=body)

    monkeypatch.setattr(models, "_http_client",
                        lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(models, "_sleep", lambda _s: None)
    return seen


def test_download_setzt_nach_abbruch_an_der_stelle_fort(tmp_path, monkeypatch) -> None:
    seen = _server(monkeypatch, [("cut", 1000), ("cut", 500), ("ok", None)])
    part = str(tmp_path / "x.part")
    models._resumable_get("https://hub/x", part, len(DATA))
    assert open(part, "rb").read() == DATA
    assert seen == [None, "bytes=1000-", "bytes=1500-"]


def test_teil_datei_ueberlebt_neustart(tmp_path, monkeypatch) -> None:
    """Liegt schon eine Teil-Datei da (App-Neustart), wird nur der Rest geladen."""
    part = tmp_path / "x.part"
    part.write_bytes(DATA[:2000])
    seen = _server(monkeypatch, [])
    models._resumable_get("https://hub/x", str(part), len(DATA))
    assert part.read_bytes() == DATA
    assert seen == ["bytes=2000-"]


def test_server_ignoriert_range(tmp_path, monkeypatch) -> None:
    part = tmp_path / "x.part"
    part.write_bytes(DATA[:2000])
    _server(monkeypatch, [("ignore_range", None)])
    models._resumable_get("https://hub/x", str(part), len(DATA))
    assert part.read_bytes() == DATA  # nicht doppelt angehängt


def test_ohne_fortschritt_aufgeben_teil_datei_bleibt(tmp_path, monkeypatch) -> None:
    part = tmp_path / "x.part"
    part.write_bytes(DATA[:100])
    plan = [("dead", None)] * models.MAX_ATTEMPTS_WITHOUT_PROGRESS
    seen = _server(monkeypatch, plan)
    with pytest.raises(ConnectionError):
        models._resumable_get("https://hub/x", str(part), len(DATA))
    assert len(seen) == models.MAX_ATTEMPTS_WITHOUT_PROGRESS
    assert part.read_bytes() == DATA[:100]  # für den nächsten Anlauf


def test_fortschritt_setzt_fehlerzaehler_zurueck(tmp_path, monkeypatch) -> None:
    """Viele Abbrüche sind ok, solange jedes Mal etwas ankommt (wackliges WLAN)."""
    n = models.MAX_ATTEMPTS_WITHOUT_PROGRESS
    plan = ([("dead", None)] * (n - 1) + [("cut", 100)]) * 3
    _server(monkeypatch, plan)
    part = str(tmp_path / "x.part")
    models._resumable_get("https://hub/x", part, len(DATA))
    assert open(part, "rb").read() == DATA


def test_404_ist_endgueltig(tmp_path, monkeypatch) -> None:
    _server(monkeypatch, [("status", 404)])
    with pytest.raises(models.PermanentDownloadError):
        models._resumable_get("https://hub/x", str(tmp_path / "x.part"), len(DATA))


def test_fetch_large_prueft_sha_und_legt_blob_wie_hf_ab(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))
    _server(monkeypatch, [("cut", 700)])
    sha = _hashlib.sha256(DATA).hexdigest()
    models._fetch_large("org/llm", "rev1", "sub/model.safetensors", len(DATA), sha)
    blob = tmp_path / "models--org--llm" / "blobs" / sha
    link = tmp_path / "models--org--llm" / "snapshots" / "rev1" / "sub" / "model.safetensors"
    assert blob.read_bytes() == DATA and not (blob.parent / (sha + ".part")).exists()
    assert link.is_symlink() and not os.path.isabs(os.readlink(link))
    assert link.read_bytes() == DATA


def test_fetch_large_falsche_pruefsumme(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))
    _server(monkeypatch, [])
    with pytest.raises(models.PermanentDownloadError):
        models._fetch_large("org/llm", "rev1", "model.safetensors", len(DATA), "0" * 64)
    assert not list((tmp_path / "models--org--llm" / "blobs").iterdir())


def test_download_model_komplett(tmp_path, monkeypatch) -> None:
    """Ende zu Ende: kleine Dateien über snapshot_download, Gewichte fortsetzbar, main gesetzt."""
    from types import SimpleNamespace as NS

    monkeypatch.setattr(models, "HF_HUB_CACHE", str(tmp_path))
    _server(monkeypatch, [("cut", 1234), ("dead", None)])
    sha = _hashlib.sha256(DATA).hexdigest()
    info = NS(sha="rev1", siblings=[
        NS(rfilename="config.json", size=2, lfs=None),
        NS(rfilename="model.safetensors", size=len(DATA), lfs=NS(sha256=sha)),
    ])
    monkeypatch.setattr(models, "HfApi", lambda: NS(model_info=lambda *a, **k: info))
    calls = []

    def fake_snapshot(repo, **kw):
        calls.append(kw)
        snap = tmp_path / "models--org--llm" / "snapshots" / kw["revision"]
        snap.mkdir(parents=True, exist_ok=True)
        (snap / "config.json").write_text("{}")
        return str(snap)

    monkeypatch.setattr(models, "snapshot_download", fake_snapshot)
    progress = []
    models.download_model("LLM", "org/llm", lambda *a: progress.append(a))
    assert calls[0]["ignore_patterns"] == ["model.safetensors"]  # Gewichte nicht über hf
    assert (tmp_path / "models--org--llm" / "refs" / "main").read_text() == "rev1"
    monkeypatch.setattr(models, "snapshot_download",
                        lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert models.local_path("org/llm").endswith("snapshots/rev1")
    assert progress[-1][1] == progress[-1][2]
