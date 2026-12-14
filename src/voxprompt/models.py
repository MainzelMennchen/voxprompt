"""Modell-Verwaltung für die verteilbare App (Phase 2, Schritt 2).

- prüft, ob die benötigten Modelle im Hugging-Face-Cache liegen,
- lädt fehlende beim ersten Start herunter (mit Fortschritts-Callback),
- sorgt dafür, dass geladene Modelle für die Session im Speicher bleiben
  (Whisper-Loader wird gecacht; das LLM hält InProcessLLM bereits selbst).

Welche Modelle nötig sind, hängt vom Backend ab: Whisper immer; das Sprachmodell
nur im "inprocess"-Backend (im "endpoint"-Betrieb lädt es der Server selbst).
"""

from __future__ import annotations

import functools
import hashlib
import importlib
import os
import threading
import time
from typing import Callable

import httpx
from huggingface_hub import HfApi, hf_hub_url, snapshot_download
from huggingface_hub.constants import HF_HUB_CACHE
from huggingface_hub.utils import build_hf_headers

DEFAULT_WHISPER = "mlx-community/whisper-large-v3-mlx"

# Callback: (label, done_bytes, total_bytes). total kann 0 sein (unbekannt).
ProgressCb = Callable[[str, int, int], None]


def required_models(config: dict) -> dict[str, str]:
    """Liefert {Anzeigename: HF-Repo} der für das aktuelle Setup nötigen Modelle.

    Whisper immer. Sprachmodelle nur, soweit sie in-process über MLX laufen — die
    muss die App lokal vorhalten. Was über HTTP an einen Server geht (Unsloth
    Desktop, LM Studio), lädt dieser Server selbst und zählt hier nicht.

    Das Backend wird pro Modus bestimmt: `cleanup_backend`/`prompt_backend` mit
    `llm_backend` als Default. Dadurch wird auch der Mischbetrieb korrekt erfasst
    (Bereinigen über HTTP, Prompt in-process). Doppelte Repos nur einmal.
    """
    transcription = config.get("transcription", {})
    llm = config.get("llm", {})
    models = {"Spracherkennung": transcription.get("whisper_model", DEFAULT_WHISPER)}
    default_backend = llm.get("llm_backend", "endpoint")
    entries = (
        ("Sprachmodell", llm.get("llm_model"), default_backend),
        ("Sprachmodell (Bereinigen)", llm.get("cleanup_model"),
         llm.get("cleanup_backend") or default_backend),
        ("Sprachmodell (Prompt)", llm.get("prompt_model"),
         llm.get("prompt_backend") or default_backend),
    )
    seen: set[str] = set()
    for label, repo, backend in entries:
        if backend == "inprocess" and repo and repo not in seen:
            models[label] = repo
            seen.add(repo)
    # Laya aus dem Hub nur, wenn kein lokaler Ordner (model_dir) angegeben ist.
    laya = config.get("laya", {})
    if not laya.get("model_dir") and laya.get("model_repo"):
        models["Entscheidungsmodell"] = laya["model_repo"]
    return models


def split_repo(spec: str) -> tuple[str, str]:
    """Zerlegt "org/name" oder "org/name/unterordner" in (Repo-ID, Unterordner).

    HF-Repo-IDs haben genau einen Schrägstrich; alles danach ist ein Ordner im Repo.
    So lässt sich nur ein Teil eines Repos laden (z. B. die MLX-Fassung von Laya).
    """
    parts = spec.strip("/").split("/")
    return "/".join(parts[:2]), "/".join(parts[2:])


def _patterns(subdir: str) -> list[str] | None:
    return [f"{subdir}/*"] if subdir else None


def local_path(spec: str) -> str:
    """Lokales Verzeichnis eines vollständig geladenen Modells (ohne Netz).

    Wirft FileNotFoundError, wenn es fehlt oder nur teilweise geladen ist. Ein
    abgebrochener Download hinterlässt eine Fassung mit Config und Tokenizer, aber
    ohne (alle) Gewichte; snapshot_download(local_files_only=True) liefert sie
    trotzdem. Sie darf nicht als vorhanden gelten, sonst lädt die App nie nach und
    jedes Diktat scheitert am Sprachmodell.
    """
    if is_local_path(spec):
        return os.path.expanduser(spec)
    repo, subdir = split_repo(spec)
    try:
        root = snapshot_download(repo, allow_patterns=_patterns(subdir), local_files_only=True)
    except Exception:
        root = None
    if root is None or not _looks_complete(os.path.join(root, subdir) if subdir else root):
        # "main" fehlt, zeigt auf eine neuere Fassung, zu der (noch) nichts geladen ist
        # (z. B. nach einer geänderten Modellkarte), oder der Download war unvollständig.
        # Dann eine bereits vollständig geladene ältere Fassung nehmen.
        root = _cached_snapshot_with(repo, subdir)
        if root is None:
            raise FileNotFoundError(f"{spec}: nicht (vollständig) im Hugging-Face-Cache")
    return os.path.join(root, subdir) if subdir else root


def has_partial_download(spec: str) -> bool:
    """True, wenn schon Teile des Modells im Cache liegen (abgebrochener Download).

    Ein erneuter Download setzt dort fort: fertige Dateien überspringt
    snapshot_download, angefangene (*.incomplete) lädt es weiter.
    """
    if is_local_path(spec):
        return False
    blobs = os.path.join(_repo_cache_dir(spec), "blobs")
    return os.path.isdir(blobs) and any(os.scandir(blobs))


def _cached_snapshot_with(repo: str, subdir: str) -> str | None:
    """Neueste Fassung im Cache, die den Unterordner (bzw. überhaupt Dateien) enthält."""
    snaps = os.path.join(_repo_cache_dir(repo), "snapshots")
    if not os.path.isdir(snaps):
        return None
    found = []
    for name in os.listdir(snaps):
        target = os.path.join(snaps, name, subdir) if subdir else os.path.join(snaps, name)
        if _looks_complete(target):
            found.append((os.path.getmtime(os.path.join(snaps, name)), os.path.join(snaps, name)))
    return max(found)[1] if found else None


def _looks_complete(model_dir: str) -> bool:
    """Ein Modellordner gilt als vollständig mit config.json und allen Gewichten.

    Bei aufgeteilten Gewichten (model.safetensors.index.json) müssen alle Teile da sein,
    sonst reicht eine *.safetensors- oder *.npz-Datei (Whisper). Ein Ordner mit nur
    README oder LICENSE (geänderte Modellkarte) zählt nicht.
    """
    import json

    if not os.path.isfile(os.path.join(model_dir, "config.json")):
        return False
    index = os.path.join(model_dir, "model.safetensors.index.json")
    if os.path.isfile(index):
        try:
            with open(index, encoding="utf-8") as f:
                shards = set(json.load(f)["weight_map"].values())
        except (OSError, ValueError, KeyError):
            return False
        return all(os.path.isfile(os.path.join(model_dir, s)) for s in shards)
    return any(n.endswith((".safetensors", ".npz")) and os.path.isfile(os.path.join(model_dir, n))
               for n in os.listdir(model_dir))


def is_local_path(repo: str) -> bool:
    """True, wenn `repo` ein lokales Modellverzeichnis ist statt einer HF-Repo-ID.

    Per-Modus-Modelle dürfen auf lokale Ordner zeigen (z. B. das fusionierte
    prompt-tuner-Finetune). Solche Pfade gibt es nicht auf dem Hub — sie dürfen
    weder als „fehlend" gelten noch einen Download auslösen.
    """
    if not repo:
        return False
    return os.path.isdir(os.path.expanduser(repo))


def is_cached(repo: str) -> bool:
    """True, wenn das Modell lokal verfügbar ist (kein Netz).

    Lokaler Ordner -> vorhanden. Sonst: liegt der vollständige HF-Snapshot im Cache?
    """
    if is_local_path(repo):
        return True
    try:
        local_path(repo)
        return True
    except Exception:
        return False


def missing_models(config: dict) -> list[tuple[str, str]]:
    """[(Anzeigename, Repo)] der Modelle, die noch nicht lokal vorhanden sind."""
    return [(name, repo) for name, repo in required_models(config).items() if not is_cached(repo)]


def _repo_cache_dir(spec: str) -> str:
    """Cache-Verzeichnis eines Repos: <HF_HUB_CACHE>/models--org--name."""
    repo, _ = split_repo(spec)
    return os.path.join(HF_HUB_CACHE, "models--" + repo.replace("/", "--"))


def _blobs_size(repo: str) -> int:
    """Bisher heruntergeladene Bytes = Größe des blobs/-Verzeichnisses (echte Daten,
    keine Symlinks). Erfasst auch *.incomplete-Teildateien während des Downloads."""
    blobs = os.path.join(_repo_cache_dir(repo), "blobs")
    total = 0
    for root, _dirs, files in os.walk(blobs):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


# --- Download: fortsetzbar, mit Hänger-Timeout und Wiederholungen ---
#
# huggingface_hub (1.x) kann einen abgebrochenen Download einer Datei nicht fortsetzen:
# jeder Versuch schreibt in eine Temp-Datei mit Zufallsnamen und löscht sie beim Fehler,
# und der Xet-Downloader hat keinen Timeout (hängt bei schlechtem WLAN beliebig lange).
# Deshalb laden wir die großen LFS-Dateien (Gewichte, Tokenizer) selbst: per HTTP-Range
# in eine bleibende Teil-Datei blobs/<sha256>.part, die über Versuche und App-Neustarts
# hinweg weiterwächst, und prüfen am Ende die SHA-256. Die kleinen Dateien (Config,
# README, …) lädt weiter snapshot_download.

# Kommt so lange kein Byte an, gilt die Verbindung als hängend -> neuer Versuch.
STALL_TIMEOUT_S = 30
# So viele Versuche in Folge ganz OHNE Fortschritt, dann gibt download_model auf
# (die App startet später automatisch neu; die Teil-Datei bleibt erhalten).
MAX_ATTEMPTS_WITHOUT_PROGRESS = 6
_BACKOFF_S = (2, 5, 10, 20, 30)
_sleep = time.sleep  # in Tests ersetzbar


class PermanentDownloadError(Exception):
    """Fehler, bei dem ein erneuter Versuch nichts bringt (Repo fehlt, kein Zugriff, Platte voll)."""


def _http_client() -> httpx.Client:
    return httpx.Client(
        follow_redirects=True,
        timeout=httpx.Timeout(STALL_TIMEOUT_S, connect=20),
    )


def _is_permanent_status(code: int) -> bool:
    return 400 <= code < 500 and code not in (408, 429)


def _resumable_get(url: str, part: str, size: int) -> None:
    """Lädt `url` nach `part`, bis die Datei `size` Bytes hat; setzt vorhandene Bytes fort."""
    fails = 0
    while True:
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have == size:
            return
        if have > size:  # passt nicht zur erwarteten Datei -> von vorn
            os.remove(part)
            have = 0
        headers = build_hf_headers()
        if have:
            headers["Range"] = f"bytes={have}-"
        got = 0
        try:
            with _http_client() as client, client.stream("GET", url, headers=headers) as r:
                if r.status_code == 416:  # Range passt nicht (Datei geändert) -> von vorn
                    os.remove(part)
                    continue
                r.raise_for_status()
                # Ignoriert der Server den Range-Header (200 statt 206), kommt die ganze Datei.
                mode = "ab" if have and r.status_code == 206 else "wb"
                with open(part, mode) as f:
                    for chunk in r.iter_bytes():  # so wie es ankommt: bei Abbruch geht nichts verloren
                        f.write(chunk)
                        got += len(chunk)
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if _is_permanent_status(code):
                raise PermanentDownloadError(f"{url}: HTTP {code}") from exc
            print(f"[voxprompt] Download: HTTP {code}, neuer Versuch", flush=True)
        except httpx.TransportError as exc:  # Timeout (hängt), Verbindung weg, DNS, …
            print(f"[voxprompt] Download unterbrochen ({type(exc).__name__}), setze fort", flush=True)
        except OSError as exc:
            raise PermanentDownloadError(f"Schreiben fehlgeschlagen: {exc}") from exc
        if got:
            fails = 0
            continue
        fails += 1
        if fails >= MAX_ATTEMPTS_WITHOUT_PROGRESS:
            raise ConnectionError(
                f"Download kommt nicht voran ({fails} Versuche ohne Daten); "
                "bereits Geladenes bleibt erhalten"
            )
        _sleep(_BACKOFF_S[min(fails, len(_BACKOFF_S)) - 1])


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _fetch_large(repo_id: str, revision: str, filename: str, size: int, sha256: str) -> None:
    """Lädt eine LFS-Datei fortsetzbar in den HF-Cache (Blob + Snapshot-Link wie hf es tut)."""
    cache = _repo_cache_dir(repo_id)
    blob = os.path.join(cache, "blobs", sha256)
    link = os.path.join(cache, "snapshots", revision, filename)
    os.makedirs(os.path.dirname(blob), exist_ok=True)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    if not (os.path.isfile(blob) and os.path.getsize(blob) == size):
        part = blob + ".part"
        url = hf_hub_url(repo_id, filename, revision=revision)
        for attempt in (1, 2):
            _resumable_get(url, part, size)
            if _sha256(part) == sha256:
                break
            os.remove(part)  # beschädigt -> einmal komplett neu
            print(f"[voxprompt] Prüfsumme falsch: {filename}, lade neu", flush=True)
        else:
            raise PermanentDownloadError(f"{filename}: Prüfsumme stimmt nach zwei Downloads nicht")
        os.replace(part, blob)
    if os.path.islink(link) or os.path.exists(link):
        os.remove(link)
    os.symlink(os.path.relpath(blob, os.path.dirname(link)), link)


def _retry(fn, what: str):
    """Führt fn mit Wiederholungen bei Netzfehlern aus (für Metadaten und kleine Dateien)."""
    from huggingface_hub.errors import (
        GatedRepoError,
        RepositoryNotFoundError,
        RevisionNotFoundError,
    )

    for attempt in range(1, MAX_ATTEMPTS_WITHOUT_PROGRESS + 1):
        try:
            return fn()
        except (RepositoryNotFoundError, RevisionNotFoundError, GatedRepoError) as exc:
            raise PermanentDownloadError(f"{what}: {exc}") from exc
        except Exception as exc:
            if attempt == MAX_ATTEMPTS_WITHOUT_PROGRESS:
                raise
            print(f"[voxprompt] {what} fehlgeschlagen ({exc}), neuer Versuch", flush=True)
            _sleep(_BACKOFF_S[min(attempt, len(_BACKOFF_S)) - 1])


def download_model(name: str, repo: str, on_progress: ProgressCb) -> None:
    """Lädt ein Modell von Hugging Face und meldet den Fortschritt über on_progress.

    Bricht die Verbindung ab oder hängt sie (STALL_TIMEOUT_S ohne Daten), wird an der
    Abbruchstelle fortgesetzt; auch nach einem App-Neustart, weil die Teil-Datei im
    Cache bleibt. Gibt erst nach MAX_ATTEMPTS_WITHOUT_PROGRESS Versuchen ohne jeden
    Fortschritt auf (ConnectionError). Danach wird geprüft, ob das Modell vollständig
    ist (sonst FileNotFoundError statt „Modelle bereit“).

    Fortschritt: ein Poller misst die wachsende blobs/-Größe (inkl. Teil-Dateien) gegen
    die Gesamtgröße.
    """
    repo_id, subdir = split_repo(repo)
    info = _retry(lambda: HfApi().model_info(repo_id, files_metadata=True), f"{name}: Metadaten")
    revision = info.sha
    files = [s for s in (info.siblings or [])
             if not subdir or s.rfilename.startswith(subdir + "/")]
    large = [s for s in files if s.lfs is not None]
    total = sum((s.size or 0) for s in files)
    stop = threading.Event()

    def poll() -> None:
        while not stop.is_set():
            done = _blobs_size(repo)
            on_progress(name, min(done, total) if total else done, total)
            stop.wait(0.5)

    poller = threading.Thread(target=poll, daemon=True)
    poller.start()
    try:
        _retry(lambda: snapshot_download(
            repo_id, revision=revision, allow_patterns=_patterns(subdir),
            ignore_patterns=[s.rfilename for s in large] or None,
        ), f"{name}: kleine Dateien")
        for s in large:
            _fetch_large(repo_id, revision, s.rfilename, s.size, s.lfs.sha256)
        # Wie snapshot_download mit revision="main": main zeigt auf die geladene Fassung.
        refs = os.path.join(_repo_cache_dir(repo_id), "refs")
        os.makedirs(refs, exist_ok=True)
        with open(os.path.join(refs, "main"), "w") as f:
            f.write(revision)
    finally:
        stop.set()
        poller.join(timeout=1)
    local_path(repo)  # wirft, wenn trotz Download etwas fehlt
    final = total or _blobs_size(repo)
    on_progress(name, final, final)  # sicher 100 %


def download_models(models: list[tuple[str, str]], on_progress: ProgressCb) -> None:
    """Lädt mehrere Modelle nacheinander herunter."""
    for name, repo in models:
        download_model(name, repo, on_progress)


_session_caches_installed = False


def install_session_caches() -> None:
    """Hält das Whisper-Modell über mehrere transcribe-Aufrufe im Speicher.

    mlx_whisper lädt das Modell sonst bei JEDEM Aufruf neu. Wir wrappen den Loader
    einmalig mit lru_cache (lazy: lädt beim ersten Diktat, danach gecacht).
    Das LLM hält InProcessLLM bereits selbst im Speicher.
    """
    global _session_caches_installed
    if _session_caches_installed:
        return
    mod = importlib.import_module("mlx_whisper.transcribe")
    mod.load_model = functools.lru_cache(maxsize=2)(mod.load_model)
    _session_caches_installed = True
