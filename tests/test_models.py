"""Tests für die Modell-Verwaltung (Phase 2, Schritt 2)."""

from __future__ import annotations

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


def test_is_cached_und_missing(monkeypatch) -> None:
    def fake_snapshot(repo, local_files_only=False, **kw):
        if repo == "present":
            return "/cache/present"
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
