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


def test_install_session_caches_cached_und_idempotent() -> None:
    models.install_session_caches()
    mod = importlib.import_module("mlx_whisper.transcribe")
    assert hasattr(mod.load_model, "cache_info")  # ist jetzt lru_cache
    loader = mod.load_model
    models.install_session_caches()  # zweiter Aufruf darf nicht erneut wrappen
    assert mod.load_model is loader


def test_parse_spec_mit_commit() -> None:
    assert models.parse_spec("org/name") == ("org/name", "", None)
    assert models.parse_spec("org/name/mlx@abc123") == ("org/name", "mlx", "abc123")
    assert models.split_repo("org/name/mlx@abc123") == ("org/name", "mlx")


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
    """Die Verteil-Config zeigt auf E4B v3 (4 Bit) und Laya, alle Modelle an einen Commit gebunden."""
    import tomllib
    from pathlib import Path

    cfg = tomllib.loads((Path(__file__).parent.parent / "packaging" / "config.toml").read_text())
    req = models.required_models(cfg)
    assert {k: models.split_repo(v) for k, v in req.items()} == {
        "Spracherkennung": ("mlx-community/whisper-large-v3-mlx", ""),
        "Sprachmodell": ("MainzelMennchen/voxprompt-e4b", "4bit"),
        "Entscheidungsmodell": ("MainzelMennchen/LayaVoxprompt", "mlx"),
    }
    for spec in req.values():  # fester Modellstand je App-Version
        assert len(models.parse_spec(spec)[2] or "") == 40, spec
    assert cfg["llm"]["system_prompts"] == "e4b-v24"
    assert cfg["logging"]["dictation_log"] == "" and cfg["logging"]["training_log"] == ""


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
    (tmp_path / "x.part.sicher").write_text("2000")  # so viel stand sicher auf der Platte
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
    (tmp_path / "x.part.sicher").write_text("100")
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




# --- Eigener Modellordner: Installation, Übernahme per Klon ---

from types import SimpleNamespace as NS

GEWICHTE = bytes(range(256)) * 40          # 10240 Bytes, "LFS"
CONFIG = b'{"model_type": "test"}'           # normale Git-Datei


def _git_sha1(data: bytes) -> str:
    return _hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _sha256(data: bytes) -> str:
    return _hashlib.sha256(data).hexdigest()


def _repo_files(files: dict[str, bytes], lfs=("model.safetensors",)):
    sib = []
    for name, data in files.items():
        if name.split("/")[-1] in lfs:
            sib.append(NS(rfilename=name, size=len(data), blob_id="x",
                          lfs=NS(sha256=_sha256(data), size=len(data))))
        else:
            sib.append(NS(rfilename=name, size=len(data), blob_id=_git_sha1(data), lfs=None))
    return sib


def _hub(monkeypatch, files: dict[str, bytes], rev="rev1", offline=False, plan=None):
    """Fake-Hub: Dateiliste per HfApi, Inhalte per HTTP (mit Range). Gibt die
    angefragten Dateipfade zurück."""
    def model_info(repo, revision=None, files_metadata=False):
        if offline:
            raise httpx.ConnectError("kein Netz")
        return NS(sha=rev, siblings=_repo_files(files))

    monkeypatch.setattr(models, "HfApi", lambda: NS(model_info=model_info))
    seen = []
    plan = list(plan or [])

    def handler(request):
        path = request.url.path.split("/resolve/", 1)[1].split("/", 1)[1]
        seen.append(path)
        data = files[path]
        rng = request.headers.get("range")
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        if plan and plan[0][0] == path:
            _p, cut = plan.pop(0)
            def gen():
                yield data[start:start + cut]
                raise httpx.ReadTimeout("hängt", request=request)
            return httpx.Response(206 if rng else 200, content=gen())
        return httpx.Response(206 if rng else 200, content=data[start:])

    monkeypatch.setattr(models, "_http_client",
                        lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(models, "_sleep", lambda _s: None)
    return seen


def _hf_cache(files: dict[str, bytes], repo="org/llm", rev="rev1", lfs=("model.safetensors",)):
    """Legt einen HF-Cache an wie huggingface_hub: blobs/<prüfsumme> + Snapshot-Links."""
    base = os.path.join(models.HF_HUB_CACHE, "models--" + repo.replace("/", "--"))
    for name, data in files.items():
        digest = _sha256(data) if name.split("/")[-1] in lfs else _git_sha1(data)
        blob = os.path.join(base, "blobs", digest)
        os.makedirs(os.path.dirname(blob), exist_ok=True)
        with open(blob, "wb") as f:
            f.write(data)
        link = os.path.join(base, "snapshots", rev, name)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(os.path.relpath(blob, os.path.dirname(link)), link)
    os.makedirs(os.path.join(base, "refs"), exist_ok=True)
    with open(os.path.join(base, "refs", "main"), "w") as f:
        f.write(rev)
    return base


MODELL = {"config.json": CONFIG, "model.safetensors": GEWICHTE}


def test_git_sha1_wie_git() -> None:
    assert _git_sha1(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_neuer_nutzer_laedt_alles_in_den_eigenen_ordner(monkeypatch) -> None:
    seen = _hub(monkeypatch, MODELL)
    assert models.is_cached("org/llm@rev1") is False
    stats = models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    path = models.local_path("org/llm@rev1")
    assert path == os.path.join(models.MODELS_DIR, "org--llm", "rev1")
    assert open(os.path.join(path, "model.safetensors"), "rb").read() == GEWICHTE
    assert sorted(seen) == ["config.json", "model.safetensors"]
    assert stats["download"] == len(CONFIG) + len(GEWICHTE) and stats["klon"] == 0
    assert not os.path.exists(models.HF_HUB_CACHE)  # HF-Cache bleibt unberührt


def test_uebernahme_aus_hf_cache_ohne_download(monkeypatch) -> None:
    base = _hf_cache(MODELL)
    vorher = sorted(os.listdir(os.path.join(base, "blobs")))
    seen = _hub(monkeypatch, MODELL)
    assert models.available_in_hf_cache("org/llm@rev1") is True
    stats = models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert seen == []                                   # nichts geladen
    assert stats["klon"] == len(CONFIG) + len(GEWICHTE)
    path = models.local_path("org/llm@rev1")
    ziel = os.path.join(path, "model.safetensors")
    assert not os.path.islink(ziel) and open(ziel, "rb").read() == GEWICHTE
    assert sorted(os.listdir(os.path.join(base, "blobs"))) == vorher  # HF-Cache unverändert


def test_uebernahme_aus_anderer_hf_fassung_per_pruefsumme(monkeypatch) -> None:
    """Gleiche Dateien unter einem anderen Commit im HF-Cache zählen auch (z. B. nur README neu)."""
    _hf_cache(MODELL, rev="alt")
    seen = _hub(monkeypatch, MODELL, rev="neu")
    models.download_model("LLM", "org/llm@neu", lambda *a: None)
    assert seen == []
    assert models.local_path("org/llm@neu").endswith("neu")


def test_teilweise_im_hf_cache_rest_wird_geladen(monkeypatch) -> None:
    _hf_cache({"config.json": CONFIG})  # Gewichte fehlen (abgebrochener hf-Download)
    assert models.available_in_hf_cache("org/llm") is False
    seen = _hub(monkeypatch, MODELL)
    stats = models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert seen == ["model.safetensors"]
    assert stats == {"da": 0, "klon": len(CONFIG), "download": len(GEWICHTE)}


def test_beschaedigte_datei_im_hf_cache_wird_nicht_uebernommen(monkeypatch) -> None:
    base = _hf_cache(MODELL)
    blob = os.path.join(base, "blobs", _sha256(GEWICHTE))
    with open(blob, "r+b") as f:  # gleiche Größe, anderer Inhalt
        f.write(b"\xff" * 10)
    seen = _hub(monkeypatch, MODELL)
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert seen == ["model.safetensors"]
    path = models.local_path("org/llm@rev1")
    assert open(os.path.join(path, "model.safetensors"), "rb").read() == GEWICHTE


def test_ohne_netz_aus_hf_cache(monkeypatch) -> None:
    _hf_cache(MODELL)
    _hub(monkeypatch, MODELL, offline=True)
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert models.is_cached("org/llm@rev1")


def test_ohne_netz_und_ohne_cache_scheitert_neu_versuchbar(monkeypatch) -> None:
    _hub(monkeypatch, MODELL, offline=True)
    with pytest.raises(httpx.ConnectError):  # kein PermanentDownloadError -> App versucht es später
        models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert models.is_cached("org/llm@rev1") is False


def test_abbruch_dann_fortsetzen_ohne_markierung_dazwischen(monkeypatch) -> None:
    n = models.MAX_ATTEMPTS_WITHOUT_PROGRESS
    # erst 3000 Bytes, dann bricht das Netz ganz weg
    _hub(monkeypatch, MODELL, plan=[("model.safetensors", 3000)] + [("model.safetensors", 0)] * n)
    with pytest.raises(ConnectionError):
        models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert models.is_cached("org/llm@rev1") is False          # nie halb fertig "vorhanden"
    assert models.has_partial_download("org/llm@rev1") is True
    part = os.path.join(models.MODELS_DIR, "org--llm", "rev1", "model.safetensors.part")
    assert os.path.getsize(part) == 3000
    seen = _hub(monkeypatch, MODELL)                          # Netz wieder da
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert seen == ["model.safetensors"]                      # config.json lag schon
    assert models.is_cached("org/llm@rev1")


def test_unterordner_nur_dessen_dateien(monkeypatch) -> None:
    files = {"README.md": b"x", "mlx/config.json": CONFIG, "mlx/model.safetensors": GEWICHTE}
    seen = _hub(monkeypatch, files)
    models.download_model("Laya", "org/laya/mlx@rev1", lambda *a: None)
    assert sorted(seen) == ["mlx/config.json", "mlx/model.safetensors"]
    assert models.local_path("org/laya/mlx@rev1").endswith(os.path.join("rev1", "mlx"))
    assert models.is_cached("org/laya@rev1") is False  # ganzes Repo ist nicht installiert


def test_app_update_klont_unveraenderte_dateien_und_raeumt_auf(monkeypatch) -> None:
    _hub(monkeypatch, MODELL, rev="rev1")
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    neu = {"config.json": b'{"model_type": "neu"}', "model.safetensors": GEWICHTE}
    seen = _hub(monkeypatch, neu, rev="rev2")
    stats = models.download_model("LLM", "org/llm@rev2", lambda *a: None)
    assert seen == ["config.json"]                       # Gewichte aus rev1 geklont
    assert stats["klon"] == len(GEWICHTE)
    assert os.listdir(os.path.join(models.MODELS_DIR, "org--llm")) == ["rev2"]
    with pytest.raises(FileNotFoundError):
        models.local_path("org/llm@rev1")


def test_local_path_commit_praefix_und_ohne_commit(monkeypatch) -> None:
    _hub(monkeypatch, MODELL, rev="abcdef1234")
    models.download_model("LLM", "org/llm", lambda *a: None)  # ohne Commit: aktueller Stand
    assert models.local_path("org/llm@abcdef").endswith("abcdef1234")
    assert models.local_path("org/llm").endswith("abcdef1234")
    with pytest.raises(FileNotFoundError):
        models.local_path("org/llm@ffff")


def test_zu_wenig_platz_wird_vorher_gemeldet(monkeypatch) -> None:
    _hub(monkeypatch, MODELL)
    monkeypatch.setattr(models.shutil, "disk_usage", lambda _p: NS(free=100))
    with pytest.raises(models.PermanentDownloadError, match="Speicherplatz"):
        models.download_model("LLM", "org/llm@rev1", lambda *a: None)


def test_platzpruefung_zaehlt_klone_nicht(monkeypatch) -> None:
    _hf_cache(MODELL)
    _hub(monkeypatch, MODELL)
    monkeypatch.setattr(models.shutil, "disk_usage", lambda _p: NS(free=100))
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)  # alles per Klon -> kein Platz nötig


def test_missing_models_mit_eigenem_ordner(monkeypatch) -> None:
    cfg = {"transcription": {"whisper_model": models.DEFAULT_WHISPER},
           "llm": {"llm_backend": "inprocess", "llm_model": "org/llm@rev1"}}
    assert models.missing_models(cfg) == [("Sprachmodell", "org/llm@rev1")]  # Whisper: conftest
    _hub(monkeypatch, MODELL)
    models.download_models(models.missing_models(cfg), lambda *a: None)
    assert models.missing_models(cfg) == []


def test_fortschritt_endet_bei_100_prozent(monkeypatch) -> None:
    _hub(monkeypatch, MODELL)
    progress = []
    models.download_model("LLM", "org/llm@rev1", lambda *a: progress.append(a))
    assert progress[-1] == ("LLM", len(CONFIG) + len(GEWICHTE), len(CONFIG) + len(GEWICHTE))


# --- Absicherung gegen Stromausfall, Selbstreparatur, Aufräumen ---


def test_fortsetzen_nur_ab_sicher_geschriebenem_stand(tmp_path, monkeypatch) -> None:
    """Nach einem Stromausfall kann hinter dem gesicherten Stand Unsinn stehen: verwerfen."""
    part = tmp_path / "x.part"
    part.write_bytes(DATA[:1500] + b"\0" * 500)   # 500 Bytes nie wirklich geschrieben
    (tmp_path / "x.part.sicher").write_text("1500")
    seen = _server(monkeypatch, [])
    models._resumable_get("https://hub/x", str(part), len(DATA))
    assert seen == ["bytes=1500-"] and part.read_bytes() == DATA


def test_teil_datei_ohne_vermerk_beginnt_neu(tmp_path, monkeypatch) -> None:
    part = tmp_path / "x.part"
    part.write_bytes(DATA[:700])
    seen = _server(monkeypatch, [])
    models._resumable_get("https://hub/x", str(part), len(DATA))
    assert seen == [None] and part.read_bytes() == DATA


def test_vermerk_waechst_beim_download(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(models, "_SYNC_EVERY", 512)
    _server(monkeypatch, [("cut", 1300), ("dead", None)] + [("dead", None)] * 10)
    part = tmp_path / "x.part"
    with pytest.raises(ConnectionError):
        models._resumable_get("https://hub/x", str(part), len(DATA))
    assert (tmp_path / "x.part.sicher").read_text() == "1300"  # beim Abbruch gesichert
    assert part.stat().st_size == 1300


def test_selbstreparatur_ersetzt_nur_die_kaputte_datei(monkeypatch) -> None:
    _hub(monkeypatch, MODELL)
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    path = models.local_path("org/llm@rev1")
    with open(os.path.join(path, "model.safetensors"), "r+b") as f:
        f.write(b"\xff" * 10)                    # Inhalt kaputt, Größe gleich
    assert models.verify_installed("org/llm@rev1") == ["model.safetensors"]
    assert models.is_cached("org/llm@rev1") is False  # fehlt jetzt -> App lädt nach
    seen = _hub(monkeypatch, MODELL)
    stats = models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert seen == ["model.safetensors"] and stats["da"] == len(CONFIG)
    assert models.verify_installed("org/llm@rev1") == []


def test_ohne_netz_sofort_aus_hf_cache(monkeypatch) -> None:
    _hf_cache(MODELL)
    calls = []
    _hub(monkeypatch, MODELL, offline=True)
    orig = models.HfApi
    monkeypatch.setattr(models, "HfApi", lambda: (calls.append(1), orig())[1])
    monkeypatch.setattr(models, "_sleep", lambda s: pytest.fail("darf nicht warten"))
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert len(calls) == 1 and models.is_cached("org/llm@rev1")


def test_ohne_hf_cache_weiter_mit_wiederholungen(monkeypatch) -> None:
    calls = []
    _hub(monkeypatch, MODELL, offline=True)
    orig = models.HfApi
    monkeypatch.setattr(models, "HfApi", lambda: (calls.append(1), orig())[1])
    with pytest.raises(httpx.ConnectError):
        models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    assert len(calls) == models.MAX_ATTEMPTS_WITHOUT_PROGRESS


def test_aufraeumen_entfernt_reste_behaelt_teil_downloads() -> None:
    root = os.path.join(models.MODELS_DIR, "org--llm")
    os.makedirs(os.path.join(root, ".löschen-alt"))
    with open(os.path.join(root, ".löschen-alt", models._MARKER), "w") as f:
        f.write("{}")
    os.makedirs(os.path.join(root, "rev1"))
    for n in ("a.klon", "b.part", "b.part.sicher", ".vollständig.tmp"):
        with open(os.path.join(root, "rev1", n), "w") as f:
            f.write("x")
    with pytest.raises(FileNotFoundError):  # halb gelöschte Fassung zählt nie
        models.local_path("org/llm")
    models.cleanup_leftovers()
    assert sorted(os.listdir(root)) == ["rev1"]
    assert sorted(os.listdir(os.path.join(root, "rev1"))) == ["b.part", "b.part.sicher"]


def test_markierung_enthaelt_pruefsummen(monkeypatch) -> None:
    import json
    _hub(monkeypatch, MODELL)
    models.download_model("LLM", "org/llm@rev1", lambda *a: None)
    m = json.load(open(os.path.join(models.local_path("org/llm@rev1"), models._MARKER)))
    assert {e["path"]: e["digest"] for e in m["entries"]} == {
        "config.json": _git_sha1(CONFIG), "model.safetensors": _sha256(GEWICHTE)}
