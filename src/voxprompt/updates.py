"""Update-Hinweis: prüft, ob es eine neuere Version gibt (kein Self-Update).

Zwei Quellen, je nach Art der App:

- **Feed** (`[updates] feed_url`, für die gekaufte, signierte App): eine kleine
  JSON-Datei auf der eigenen Website,
      {"version": "0.3.0", "url": "https://…/voxprompt-0.3.0.dmg"}
  Ein Update öffnet `url` zum Herunterladen.
- **Versions-Tags im GitHub-Repo** (`[updates] repo`, für selbst gebaute Apps):
  Auf GitHub gibt es bewusst keine fertigen Downloads (Releases), nur den
  Quellcode. Der neueste Tag wie `v0.3.0` zeigt, dass es eine neue Version im
  Quellcode gibt; der Hinweis lautet dann "neu bauen" statt "herunterladen".

Ist feed_url gesetzt, gilt nur der Feed. Die App ersetzt sich nie selbst.

Alle Funktionen werfen nie (der Update-Check darf das Diktieren nie stören) und
sagen ehrlich, was los ist: Update da, aktuell, noch keine Version veröffentlicht,
keine Verbindung oder anderer Fehler.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from voxprompt import __version__

GITHUB_TAGS = "https://api.github.com/repos/{repo}/tags?per_page=100"
GITHUB_TAG_PAGE = "https://github.com/{repo}/tree/{tag}"

# Nur echte Versionen ("v0.3.0", "1.2"), keine Vorabversionen ("v0.3.0-rc1").
_RELEASE_TAG = re.compile(r"^v?\d+(\.\d+)*$")


@dataclass(frozen=True)
class UpdateInfo:
    """Ein verfügbares Update, das neuer ist als die laufende Version."""

    version: str  # normalisierte Version ("1.2.0")
    tag: str      # Original-Bezeichnung ("v1.2.0")
    url: str      # was der Menüpunkt öffnet: Download (Feed) oder Code-Stand (Tag)
    kind: str = "download"  # "download" (Feed) | "source" (neu bauen)


@dataclass(frozen=True)
class CheckResult:
    """Ergebnis einer Update-Prüfung.

    status: "update"     -> info ist gesetzt
            "current"    -> die laufende Version ist die neueste
            "no_release" -> noch keine Version veröffentlicht (kein Tag / kein Feed)
            "offline"    -> keine Verbindung (kein Netz, DNS, Timeout)
            "error"      -> sonstiger Fehler (detail z. B. "HTTP 403")
    """

    status: str
    info: UpdateInfo | None = None
    detail: str = ""


def _parse_version(text: str) -> tuple[int, ...] | None:
    """'v1.2.3' / '1.2' -> (1, 2, 3) / (1, 2). None, wenn keine Zahl gefunden."""
    match = re.search(r"(\d+(?:\.\d+)*)", text or "")
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _normalized(text: str) -> str:
    parsed = _parse_version(text)
    return ".".join(str(p) for p in parsed) if parsed else text


def is_newer(latest: str, current: str) -> bool:
    """True, wenn `latest` eine höhere Version als `current` ist (semver-artig).

    Vergleicht die Zahl-Tupel komponentenweise, auf gleiche Länge aufgefüllt
    ('1.2' == '1.2.0'). Nicht parsebare Eingaben -> False (kein Update melden).
    """
    lv, cv = _parse_version(latest), _parse_version(current)
    if lv is None or cv is None:
        return False
    length = max(len(lv), len(cv))
    lv += (0,) * (length - len(lv))
    cv += (0,) * (length - len(cv))
    return lv > cv


def _get(url: str, timeout: float, transport: httpx.BaseTransport | None):
    """GET mit festen Headern. Liefert (Antwort, None) oder (None, CheckResult)."""
    try:
        with httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={
                "Accept": "application/vnd.github+json, application/json",
                "User-Agent": "voxprompt-updater",
            },
        ) as client:
            return client.get(url), None
    except httpx.TransportError as exc:
        return None, CheckResult("offline", detail=type(exc).__name__)
    except Exception as exc:
        return None, CheckResult("error", detail=type(exc).__name__)


def _from_feed(feed_url, current, timeout, transport) -> CheckResult:
    resp, failed = _get(feed_url, timeout, transport)
    if failed:
        return failed
    if resp.status_code == 404:
        return CheckResult("no_release")
    if resp.status_code != 200:
        return CheckResult("error", detail=f"HTTP {resp.status_code}")
    try:
        data = resp.json()
        version, url = str(data["version"]), str(data["url"])
    except Exception:
        return CheckResult("error", detail="Feed unlesbar")
    if _parse_version(version) is None or not url.startswith("https://"):
        return CheckResult("error", detail="Feed unvollständig")
    if not is_newer(version, current):
        return CheckResult("current")
    return CheckResult("update", UpdateInfo(_normalized(version), version, url, "download"))


def _from_tags(repo, current, timeout, transport) -> CheckResult:
    resp, failed = _get(GITHUB_TAGS.format(repo=repo), timeout, transport)
    if failed:
        return failed
    if resp.status_code == 404:
        return CheckResult("error", detail="Repo nicht gefunden")
    if resp.status_code != 200:
        return CheckResult("error", detail=f"HTTP {resp.status_code}")
    try:
        names = [str(t["name"]) for t in resp.json()]
    except Exception:
        return CheckResult("error", detail="unlesbare Antwort")
    versions = [n for n in names if _RELEASE_TAG.match(n)]
    if not versions:
        return CheckResult("no_release")
    newest = max(versions, key=lambda n: _parse_version(n) or ())
    if not is_newer(newest, current):
        return CheckResult("current")
    url = GITHUB_TAG_PAGE.format(repo=repo, tag=newest)
    return CheckResult("update", UpdateInfo(_normalized(newest), newest, url, "source"))


def check(
    repo: str,
    current: str = __version__,
    *,
    feed_url: str = "",
    timeout: float = 8.0,
    transport: httpx.BaseTransport | None = None,
) -> CheckResult:
    """Prüft auf eine neuere Version: über `feed_url`, falls gesetzt, sonst über die
    Versions-Tags von `repo` ("owner/name"). `transport` nur für Tests. Wirft nie."""
    try:
        if feed_url:
            return _from_feed(feed_url, current, timeout, transport)
        if repo:
            return _from_tags(repo, current, timeout, transport)
        return CheckResult("error", detail="keine Update-Quelle konfiguriert")
    except Exception as exc:  # Sicherheitsnetz: nie werfen
        return CheckResult("error", detail=type(exc).__name__)


def check_for_update(
    repo: str,
    current: str = __version__,
    *,
    feed_url: str = "",
    timeout: float = 8.0,
    transport: httpx.BaseTransport | None = None,
) -> UpdateInfo | None:
    """Kurzform von check(): UpdateInfo, wenn eine neuere Version da ist, sonst None."""
    return check(repo, current, feed_url=feed_url, timeout=timeout, transport=transport).info
