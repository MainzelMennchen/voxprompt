"""Modell-Verwaltung der App: eigener Modellordner, Übernahme per Klon, fortsetzbarer Download.

Die Modelle liegen in einem eigenen Ordner der App (MODELS_DIR, unter
~/Library/Application Support/voxprompt/Modelle), nicht im Hugging-Face-Cache:

    Modelle/<org>--<name>/<Commit-ID>/...          die Dateien des Repos (bzw. Unterordners)
    Modelle/<org>--<name>/<Commit-ID>/.vollständig  erst nach geprüfter Vollständigkeit

Ein Modell wird über eine Angabe "org/name[/unterordner][@commit]" bestimmt. Mit Commit
ist der Modellstand fest an die App-Version gebunden (eine geänderte Modellkarte auf dem
Hub ändert nichts). Installiert wird Datei für Datei aus der günstigsten Quelle:

1. schon im eigenen Ordner (fertig)         -> nichts zu tun
2. im Hugging-Face-Cache (gleiche Prüfsumme) -> APFS-Klon (kein Platz, kein Download)
3. in einer älteren Fassung im eigenen Ordner -> Klon
4. sonst                                     -> fortsetzbarer Download vom Hub

Jede Datei wird gegen ihre Prüfsumme geprüft (SHA-256 bei LFS-Dateien, Git-SHA-1 sonst),
auch geklonte. Der Hugging-Face-Cache wird nur gelesen, nie verändert: er kann anderen
Programmen gehören.

Welche Modelle nötig sind, hängt vom Backend ab: Whisper immer; das Sprachmodell
nur im "inprocess"-Backend (im "endpoint"-Betrieb lädt es der Server selbst).
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import importlib
import json
import os
import shutil
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable

import httpx
from huggingface_hub import HfApi, hf_hub_url
from huggingface_hub.constants import HF_HUB_CACHE
from huggingface_hub.utils import build_hf_headers

DEFAULT_WHISPER = "mlx-community/whisper-large-v3-mlx"

# Eigener Modellordner der App (in Tests ersetzbar).
MODELS_DIR = os.path.expanduser("~/Library/Application Support/voxprompt/Modelle")
_MARKER = ".vollständig"
# Präfix für Fassungen, die gerade gelöscht werden (erst umbenennen, dann löschen).
_TRASH = ".löschen-"
# So oft wird beim Download erzwungen, dass das Geladene wirklich auf der Platte steht.
_SYNC_EVERY = 64 << 20
# Puffer über dem reinen Download-Bedarf, damit die Platte nicht randvoll wird.
_SPACE_RESERVE = 1 << 30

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


def parse_spec(spec: str) -> tuple[str, str, str | None]:
    """Zerlegt "org/name[/unterordner][@commit]" in (Repo-ID, Unterordner, Commit oder None).

    HF-Repo-IDs haben genau einen Schrägstrich; alles danach ist ein Ordner im Repo.
    So lässt sich nur ein Teil eines Repos laden (z. B. die MLX-Fassung von Laya).
    """
    spec, _, revision = spec.strip().partition("@")
    parts = spec.strip("/").split("/")
    return "/".join(parts[:2]), "/".join(parts[2:]), (revision or None)


def split_repo(spec: str) -> tuple[str, str]:
    """(Repo-ID, Unterordner) einer Modellangabe, ohne Commit."""
    repo, subdir, _ = parse_spec(spec)
    return repo, subdir


def _model_root(repo: str) -> str:
    """Eigener Ordner eines Repos: <MODELS_DIR>/org--name."""
    return os.path.join(MODELS_DIR, repo.replace("/", "--"))


def _marker_name(subdir: str) -> str:
    return _MARKER + ("-" + subdir.replace("/", "_") if subdir else "")


def local_path(spec: str) -> str:
    """Ordner eines vollständig installierten Modells (ohne Netz); wirft, wenn es fehlt.

    Lokale Ordner (Entwicklung) gelten wie angegeben. Sonst zählt nur der eigene
    Modellordner, und nur mit Vollständigkeits-Markierung: ein abgebrochener Download
    darf nie als vorhanden gelten. Mit Commit genau diese Fassung (Präfix genügt),
    ohne Commit die zuletzt installierte.
    """
    if is_local_path(spec):
        return os.path.expanduser(spec)
    repo, subdir, revision = parse_spec(spec)
    root = _model_root(repo)
    marker = _marker_name(subdir)
    found = []
    if os.path.isdir(root):
        for name in os.listdir(root):
            if name.startswith(".") or (revision and not name.startswith(revision)):
                continue
            m = os.path.join(root, name, marker)
            if os.path.isfile(m):
                found.append((os.path.getmtime(m), os.path.join(root, name)))
    if not found:
        raise FileNotFoundError(f"{spec}: nicht (vollständig) installiert")
    rev_dir = max(found)[1]
    return os.path.join(rev_dir, subdir) if subdir else rev_dir


def has_partial_download(spec: str) -> bool:
    """True, wenn schon Teile des Modells im eigenen Ordner liegen (abgebrochen).

    Ein erneuter Anlauf setzt dort fort: fertige Dateien bleiben, *.part wird weitergeladen.
    """
    if is_local_path(spec):
        return False
    root = _model_root(split_repo(spec)[0])
    return any(files for _r, _d, files in os.walk(root))


def available_in_hf_cache(spec: str) -> bool:
    """True, wenn das Modell vollständig im Hugging-Face-Cache liegt (dann meist ohne Download).

    Bewusst ohne Commit: übernommen wird per Prüfsumme, auch aus einer anderen Fassung.
    """
    if is_local_path(spec):
        return False
    repo, subdir, _revision = parse_spec(spec)
    return _hf_snapshot(repo, subdir, None) is not None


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


def is_cached(spec: str) -> bool:
    """True, wenn das Modell einsatzbereit ist (lokaler Ordner oder vollständig installiert)."""
    try:
        local_path(spec)
        return True
    except Exception:
        return False


def missing_models(config: dict) -> list[tuple[str, str]]:
    """[(Anzeigename, Modellangabe)] der Modelle, die noch nicht installiert sind."""
    return [(name, spec) for name, spec in required_models(config).items() if not is_cached(spec)]


# --- Hugging-Face-Cache (nur lesen) ---


def _repo_cache_dir(spec: str) -> str:
    """HF-Cache-Verzeichnis eines Repos: <HF_HUB_CACHE>/models--org--name."""
    repo, _ = split_repo(spec)
    return os.path.join(HF_HUB_CACHE, "models--" + repo.replace("/", "--"))


def _hf_snapshot(repo: str, subdir: str, revision: str | None) -> str | None:
    """Vollständige Fassung im HF-Cache: der Commit, sonst (ohne Commit) main oder die neueste."""
    snaps = os.path.join(_repo_cache_dir(repo), "snapshots")
    if not os.path.isdir(snaps):
        return None
    names = os.listdir(snaps)
    if revision:
        names = [n for n in names if n.startswith(revision)]
    else:
        try:
            with open(os.path.join(_repo_cache_dir(repo), "refs", "main")) as f:
                main = f.read().strip()
            names.sort(key=lambda n: (n == main, os.path.getmtime(os.path.join(snaps, n))))
        except OSError:
            names.sort(key=lambda n: os.path.getmtime(os.path.join(snaps, n)))
    for name in reversed(names):
        snap = os.path.join(snaps, name)
        if _looks_complete(os.path.join(snap, subdir) if subdir else snap):
            return snap
    return None


def _hf_blob(repo: str, entry: "FileEntry") -> str | None:
    """Datei im HF-Cache mit derselben Prüfsumme (dort heißen Blobs nach ihr), sonst None."""
    blob = os.path.join(_repo_cache_dir(repo), "blobs", entry.digest)
    return blob if os.path.isfile(blob) and os.path.getsize(blob) == entry.size else None


# --- Haltbar schreiben (Stromausfall) ---
#
# macOS hält Geschriebenes zunächst im Speicher; erst F_FULLFSYNC garantiert, dass es
# auf der Platte steht. Ohne das könnte nach einem Stromausfall eine Datei schon unter
# ihrem endgültigen Namen liegen (oder die Markierung schon da sein), ihr Inhalt aber nicht.


def _fullsync_fd(fd: int) -> None:
    try:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    except (AttributeError, OSError):
        os.fsync(fd)


def _fsync(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        _fullsync_fd(fd)
    finally:
        os.close(fd)


def _durable_replace(src: str, dst: str) -> None:
    """src haltbar machen, atomar nach dst umbenennen, die Umbenennung haltbar machen."""
    _fsync(src)
    os.replace(src, dst)
    _fsync(os.path.dirname(dst))


def _write_durable(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        _fullsync_fd(f.fileno())
    _durable_replace(tmp, path)


# --- Dateien, Prüfsummen, Klonen ---


@dataclass(frozen=True)
class FileEntry:
    path: str     # relativ zum Repo, z. B. "mlx/model.safetensors"
    size: int
    kind: str     # "sha256" (LFS) oder "git-sha1" (normale Git-Datei)
    digest: str


def _entry_from_sibling(s) -> FileEntry:
    if s.lfs is not None:
        return FileEntry(s.rfilename, s.lfs.size or s.size, "sha256", s.lfs.sha256)
    return FileEntry(s.rfilename, s.size, "git-sha1", s.blob_id)


def _digest(path: str, kind: str) -> str:
    h = hashlib.sha256() if kind == "sha256" else hashlib.sha1()
    if kind == "git-sha1":
        h.update(b"blob %d\0" % os.path.getsize(path))
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _verify(path: str, entry: FileEntry) -> bool:
    return os.path.getsize(path) == entry.size and _digest(path, entry.kind) == entry.digest


_libc = None


def _clone(src: str, dst: str) -> None:
    """APFS-Klon (teilt die Blöcke, belegt keinen Platz); anderes Volume -> echte Kopie."""
    global _libc
    try:
        import ctypes
        import ctypes.util

        if _libc is None:
            _libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        if _libc.clonefile(os.fsencode(os.path.realpath(src)), os.fsencode(dst), 0) == 0:
            return
    except (OSError, AttributeError):
        pass
    shutil.copyfile(src, dst)


def _same_volume(a: str, b: str) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


# --- Download: fortsetzbar, mit Hänger-Timeout und Wiederholungen ---
#
# huggingface_hub (1.x) kann einen abgebrochenen Download einer Datei nicht fortsetzen
# (jeder Versuch schreibt in eine Temp-Datei mit Zufallsnamen und löscht sie beim Fehler),
# und der Xet-Downloader hat keinen Timeout (hängt bei schlechtem WLAN beliebig lange).
# Deshalb lädt die App selbst: per HTTP-Range in eine bleibende Teil-Datei <datei>.part,
# die über Versuche und App-Neustarts hinweg weiterwächst.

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


def _safe_size(part: str) -> int:
    """Wie viel von `part` nachweislich auf der Platte steht (Begleitdatei .sicher)."""
    try:
        with open(part + ".sicher", encoding="utf-8") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def _resumable_get(url: str, part: str, size: int) -> None:
    """Lädt `url` nach `part`, bis die Datei `size` Bytes hat; setzt vorhandene Bytes fort.

    Alle _SYNC_EVERY Bytes wird erzwungen, dass das Geladene auf der Platte steht, und
    der Stand in `part`.sicher vermerkt. Beim Fortsetzen wird `part` auf diesen Stand
    gekürzt: was nach einem Stromausfall dahinter liegt, kann fehlen oder Nullen sein.
    """
    fails = 0
    if os.path.exists(part):
        safe = min(_safe_size(part), os.path.getsize(part))
        with open(part, "r+b") as f:
            f.truncate(safe)
    while True:
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have == size:
            return
        if have > size:  # passt nicht zur erwarteten Datei -> von vorn
            os.remove(part)
            have = 0
        headers = build_hf_headers()
        headers["Accept-Encoding"] = "identity"  # Bytes exakt wie auf dem Hub (Range + Prüfsumme)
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
                written = have if mode == "ab" else 0
                unsynced = 0
                with open(part, mode) as f:
                    try:
                        for chunk in r.iter_bytes():  # so wie es ankommt: bei Abbruch geht nichts verloren
                            f.write(chunk)
                            got += len(chunk)
                            written += len(chunk)
                            unsynced += len(chunk)
                            if unsynced >= _SYNC_EVERY:
                                f.flush()
                                _fullsync_fd(f.fileno())
                                _write_durable(part + ".sicher", str(written))
                                unsynced = 0
                    finally:
                        f.flush()
                        _fullsync_fd(f.fileno())
                        _write_durable(part + ".sicher", str(written))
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


def _retry(fn, what: str, attempts: int = MAX_ATTEMPTS_WITHOUT_PROGRESS):
    """Führt fn mit Wiederholungen bei Netzfehlern aus (für Metadaten und kleine Dateien)."""
    from huggingface_hub.errors import (
        GatedRepoError,
        RepositoryNotFoundError,
        RevisionNotFoundError,
    )

    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except (RepositoryNotFoundError, RevisionNotFoundError, GatedRepoError) as exc:
            raise PermanentDownloadError(f"{what}: {exc}") from exc
        except Exception as exc:
            if attempt == attempts:
                raise
            print(f"[voxprompt] {what} fehlgeschlagen ({exc}), neuer Versuch", flush=True)
            _sleep(_BACKOFF_S[min(attempt, len(_BACKOFF_S)) - 1])


# --- Installation ---


def _remote_files(repo: str, subdir: str, revision: str | None, name: str,
                  attempts: int = MAX_ATTEMPTS_WITHOUT_PROGRESS) -> tuple[str, list[FileEntry]]:
    """Dateiliste des Commits vom Hub (Größe + Prüfsumme je Datei)."""
    info = _retry(
        lambda: HfApi().model_info(repo, revision=revision, files_metadata=True),
        f"{name}: Dateiliste", attempts=attempts,
    )
    files = [_entry_from_sibling(s) for s in (info.siblings or [])
             if not subdir or s.rfilename.startswith(subdir + "/")]
    if not files:
        raise PermanentDownloadError(f"{name}: keine Dateien in {repo}/{subdir}")
    return info.sha, files


def _cached_files(repo: str, subdir: str, revision: str | None) -> tuple[str, list[FileEntry]] | None:
    """Dateiliste aus einer vollständigen Fassung im HF-Cache (für die Übernahme ohne Netz).

    Die Blobs heißen dort nach ihrer Prüfsumme: 64 Zeichen = SHA-256, 40 = Git-SHA-1.
    """
    snap = _hf_snapshot(repo, subdir, revision)
    if snap is None:
        return None
    files = []
    base = os.path.join(snap, subdir) if subdir else snap
    for root, _dirs, names in os.walk(base):
        for n in names:
            full = os.path.join(root, n)
            digest = os.path.basename(os.path.realpath(full))
            kind = {64: "sha256", 40: "git-sha1"}.get(len(digest))
            if kind is None:
                return None  # kein üblicher HF-Cache-Aufbau -> lieber laden
            files.append(FileEntry(os.path.relpath(full, snap), os.path.getsize(full), kind, digest))
    return os.path.basename(snap), files


def _dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for n in files:
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
    return total


def _local_sources(repo: str, rev_dir: str, entry: FileEntry) -> list[str]:
    """Vorhandene Dateien, die dieselbe sein könnten: HF-Cache, ältere eigene Fassungen."""
    found = []
    blob = _hf_blob(repo, entry)
    if blob:
        found.append(blob)
    root = os.path.dirname(rev_dir)
    if os.path.isdir(root):
        for other in os.listdir(root):
            cand = os.path.join(root, other, entry.path)
            if (not other.startswith(".") and os.path.join(root, other) != rev_dir
                    and os.path.isfile(cand)
                    and os.path.getsize(cand) == entry.size):
                found.append(cand)
    return found


def _check_space(repo: str, rev_dir: str, files: list[FileEntry]) -> None:
    """Vorab: reicht der Platz für das, was weder da ist noch geklont werden kann?"""
    need = 0
    for e in files:
        if os.path.isfile(os.path.join(rev_dir, e.path)):
            continue
        sources = _local_sources(repo, rev_dir, e)
        if sources and _same_volume(sources[0], rev_dir):
            continue  # Klon kostet nichts
        part = os.path.join(rev_dir, e.path + ".part")
        need += e.size - (os.path.getsize(part) if os.path.exists(part) else 0)
    free = shutil.disk_usage(rev_dir).free
    if need and free < need + _SPACE_RESERVE:
        raise PermanentDownloadError(
            f"Nicht genug Speicherplatz: {need / 1e9:.1f} GB nötig, {free / 1e9:.1f} GB frei"
        )


def _install_file(repo: str, revision: str, rev_dir: str, entry: FileEntry,
                  online: bool) -> str:
    """Legt eine Datei geprüft in den eigenen Ordner. Rückgabe: "da", "klon" oder "download"."""
    target = os.path.join(rev_dir, entry.path)
    if os.path.isfile(target) and os.path.getsize(target) == entry.size:
        return "da"  # liegt nur dort, wenn sie schon geprüft wurde
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".klon"
    for src in _local_sources(repo, rev_dir, entry):
        with contextlib.suppress(FileNotFoundError):
            os.remove(tmp)
        try:
            _clone(src, tmp)
        except OSError as exc:
            print(f"[voxprompt] Übernahme von {src} fehlgeschlagen: {exc}", flush=True)
            continue
        if _verify(tmp, entry):
            _durable_replace(tmp, target)
            return "klon"
        print(f"[voxprompt] {src}: Prüfsumme passt nicht, nicht übernommen", flush=True)
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp)
    if not online:
        raise ConnectionError(f"{entry.path}: nicht im Cache und kein Netz")
    part = target + ".part"
    url = hf_hub_url(repo, entry.path, revision=revision)
    for _attempt in (1, 2):
        _resumable_get(url, part, entry.size)
        if _verify(part, entry):
            _durable_replace(part, target)
            with contextlib.suppress(FileNotFoundError):
                os.remove(part + ".sicher")
            return "download"
        os.remove(part)  # beschädigt -> einmal komplett neu
        with contextlib.suppress(FileNotFoundError):
            os.remove(part + ".sicher")
        print(f"[voxprompt] Prüfsumme falsch: {entry.path}, lade neu", flush=True)
    raise PermanentDownloadError(f"{entry.path}: Prüfsumme stimmt nach zwei Downloads nicht")


def _remove_other_revisions(root: str, keep: str) -> None:
    """Ältere Fassungen im EIGENEN Ordner löschen, sobald die neue vollständig ist.

    Erst umbenennen (ein Schritt), dann löschen: bricht das Löschen ab, bleibt kein
    halb gelöschter Ordner liegen, der wie eine Fassung aussieht. Reste räumt
    cleanup_leftovers() beim nächsten Start weg.
    """
    for name in os.listdir(root):
        path = os.path.join(root, name)
        if path == keep or not os.path.isdir(path) or name.startswith("."):
            continue
        trash = os.path.join(root, f"{_TRASH}{name}")
        os.replace(path, trash)
        shutil.rmtree(trash, ignore_errors=True)
        print(f"[voxprompt] alte Modellfassung entfernt: {path}", flush=True)


def cleanup_leftovers() -> list[str]:
    """Reste abgebrochener Vorgänge entfernen (beim App-Start): halb gelöschte alte
    Fassungen und halbe Klone. Angefangene Downloads (*.part) bleiben zum Fortsetzen."""
    removed = []
    if not os.path.isdir(MODELS_DIR):
        return removed
    for repo_dir in os.listdir(MODELS_DIR):
        root = os.path.join(MODELS_DIR, repo_dir)
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            if name.startswith(_TRASH):
                shutil.rmtree(os.path.join(root, name), ignore_errors=True)
                removed.append(os.path.join(root, name))
        for dirpath, _dirs, files in os.walk(root):
            for n in files:
                if n.endswith((".klon", ".tmp")):
                    with contextlib.suppress(OSError):
                        os.remove(os.path.join(dirpath, n))
                        removed.append(os.path.join(dirpath, n))
    return removed


# --- Selbstreparatur ---


def _read_marker(rev_dir: str, subdir: str) -> dict | None:
    try:
        with open(os.path.join(rev_dir, _marker_name(subdir)), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def verify_installed(spec: str) -> list[str]:
    """Prüft ein installiertes Modell erneut gegen die Prüfsummen aus seiner Markierung.

    Rückgabe: die fehlerhaften Dateien (leer = alles in Ordnung oder nicht prüfbar).
    Findet sich ein Fehler, werden die kaputten Dateien und die Markierung entfernt:
    das Modell fehlt dann, und der nächste Installationslauf repariert genau diese
    Dateien (der Rest bleibt). Dauert einige Sekunden pro GB, nur bei Ladefehlern nötig.
    """
    if is_local_path(spec):
        return []
    try:
        path = local_path(spec)
    except FileNotFoundError:
        return []
    _repo, subdir, _rev = parse_spec(spec)
    rev_dir = path[: -len(subdir) - 1] if subdir else path
    marker = _read_marker(rev_dir, subdir)
    if not marker or "entries" not in marker:
        return []
    bad = []
    for e in marker["entries"]:
        entry = FileEntry(e["path"], e["size"], e["kind"], e["digest"])
        target = os.path.join(rev_dir, entry.path)
        if not (os.path.isfile(target) and _verify(target, entry)):
            bad.append(entry.path)
    if bad:
        os.remove(os.path.join(rev_dir, _marker_name(subdir)))
        for rel in bad:
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(rev_dir, rel))
        print(f"[voxprompt] {spec}: beschädigt ({', '.join(bad)}), wird repariert", flush=True)
    return bad


def download_model(name: str, spec: str, on_progress: ProgressCb) -> dict[str, int]:
    """Installiert ein Modell in den eigenen Ordner; Rückgabe: Bytes je Quelle.

    Bevorzugt vorhandene Dateien (HF-Cache, ältere Fassung) per Klon, lädt den Rest
    fortsetzbar. Ohne Netz geht es nur, wenn der HF-Cache die Fassung vollständig hat.
    Bricht die Verbindung ab, bleibt Geladenes erhalten (ConnectionError; der nächste
    Anlauf setzt fort). Erst wenn alle Dateien geprüft sind, gilt das Modell als
    vollständig (Markierung).
    """
    if is_local_path(spec):
        return {}
    repo, subdir, revision = parse_spec(spec)
    online = True
    cached = _cached_files(repo, subdir, revision)
    try:
        # Liegt das Modell vollständig im HF-Cache, nur EIN Versuch beim Hub: ohne Netz
        # sofort übernehmen statt erst eine Minute lang Wiederholungen abzuwarten.
        revision, files = _remote_files(repo, subdir, revision, name,
                                        attempts=1 if cached else MAX_ATTEMPTS_WITHOUT_PROGRESS)
    except PermanentDownloadError:
        raise
    except Exception as exc:
        if cached is None:
            raise
        print(f"[voxprompt] {name}: Hub nicht erreichbar ({exc}), übernehme aus dem HF-Cache",
              flush=True)
        revision, files = cached
        online = False
    rev_dir = os.path.join(_model_root(repo), revision)
    os.makedirs(rev_dir, exist_ok=True)
    _check_space(repo, rev_dir, files)
    total = sum(e.size for e in files)
    stop = threading.Event()

    def poll() -> None:
        while not stop.is_set():
            on_progress(name, min(_dir_size(rev_dir), total), total)
            stop.wait(0.5)

    poller = threading.Thread(target=poll, daemon=True)
    poller.start()
    stats = {"da": 0, "klon": 0, "download": 0}
    try:
        for e in files:
            stats[_install_file(repo, revision, rev_dir, e, online)] += e.size
    finally:
        stop.set()
        poller.join(timeout=1)
    # Markierung zuletzt und haltbar: erst jetzt gilt das Modell als installiert. Sie
    # enthält die Prüfsummen, damit verify_installed() es später erneut prüfen kann.
    _write_durable(os.path.join(rev_dir, _marker_name(subdir)), json.dumps({
        "repo": repo, "subdir": subdir, "revision": revision, "bytes": total,
        "entries": [asdict(e) for e in files],
    }, ensure_ascii=False, indent=1))
    _remove_other_revisions(_model_root(repo), rev_dir)
    on_progress(name, total, total)  # sicher 100 %
    print(f"[voxprompt] {name} installiert: {stats['klon'] / 1e9:.2f} GB übernommen, "
          f"{stats['download'] / 1e9:.2f} GB geladen", flush=True)
    return stats


def download_models(models: list[tuple[str, str]], on_progress: ProgressCb) -> None:
    """Installiert mehrere Modelle nacheinander."""
    for name, spec in models:
        download_model(name, spec, on_progress)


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
