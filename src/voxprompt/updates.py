"""Update-Check gegen die GitHub-Releases-API.

Option 1 der Update-Strategie (siehe CLAUDE.md): ein reiner HINWEIS, kein
Self-Update. Die App fragt das neueste Release ab, vergleicht dessen Tag mit
`__version__` und meldet, ob eine neuere Version verfügbar ist. Der Nutzer lädt
das DMG dann selbst von der Release-Seite und ersetzt die App in /Applications —
die App ersetzt sich NICHT selbst (kein Sparkle nötig, keine Signatur-Fallen).

Alle Funktionen sind fehler-tolerant und werfen nie (der Update-Check darf das
Diktieren nie stören). `check()` sagt dabei ehrlich, was los ist: Update da,
aktuell, noch kein Release veröffentlicht, keine Verbindung oder anderer Fehler.
Früher hieß all das gleichermaßen "ist aktuell".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from voxprompt import __version__

# GitHub-REST-API: neuestes veröffentlichtes Release (ohne Drafts/Prereleases).
GITHUB_LATEST = "https://api.github.com/repos/{repo}/releases/latest"


@dataclass(frozen=True)
class UpdateInfo:
    """Ein verfügbares Update, das neuer ist als die laufende Version."""

    version: str  # normalisierte Version des Release ("1.2.0")
    tag: str      # Original-Tag aus GitHub ("v1.2.0")
    url: str      # HTML-URL der Release-Seite (im Browser zu öffnen)


def _parse_version(text: str) -> tuple[int, ...] | None:
    """'v1.2.3' / '1.2' -> (1, 2, 3) / (1, 2). None, wenn keine Zahl gefunden."""
    match = re.search(r"(\d+(?:\.\d+)*)", text or "")
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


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


@dataclass(frozen=True)
class CheckResult:
    """Ergebnis einer Update-Prüfung.

    status: "update"     -> info ist gesetzt
            "current"    -> die laufende Version ist die neueste
            "no_release" -> auf GitHub ist noch kein Release veröffentlicht (404)
            "offline"    -> keine Verbindung (kein Netz, DNS, Timeout)
            "error"      -> sonstiger Fehler (detail z. B. "HTTP 403")
    """

    status: str
    info: UpdateInfo | None = None
    detail: str = ""


def check(
    repo: str,
    current: str = __version__,
    *,
    timeout: float = 8.0,
    transport: httpx.BaseTransport | None = None,
) -> CheckResult:
    """Fragt GitHub nach dem neuesten Release von `repo` ("owner/name").

    `transport` nur für Tests (httpx.MockTransport). Wirft nie.
    """
    if not repo:
        return CheckResult("error", detail="kein Repo konfiguriert")
    try:
        with httpx.Client(
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "voxprompt-updater",
            },
        ) as client:
            resp = client.get(GITHUB_LATEST.format(repo=repo))
    except httpx.TransportError as exc:
        return CheckResult("offline", detail=type(exc).__name__)
    except Exception as exc:
        return CheckResult("error", detail=type(exc).__name__)
    if resp.status_code == 404:
        return CheckResult("no_release")
    if resp.status_code != 200:
        return CheckResult("error", detail=f"HTTP {resp.status_code}")
    try:
        data = resp.json()
        tag = data.get("tag_name") or ""
    except Exception:
        return CheckResult("error", detail="unlesbare Antwort")
    # /releases/latest liefert nie Drafts/Prereleases; zur Sicherheit trotzdem prüfen.
    if data.get("draft") or data.get("prerelease"):
        return CheckResult("current")
    if not tag:
        return CheckResult("error", detail="Release ohne Tag")
    if not is_newer(tag, current):
        return CheckResult("current")
    parsed = _parse_version(tag)
    version = ".".join(str(p) for p in parsed) if parsed else tag
    url = data.get("html_url") or f"https://github.com/{repo}/releases/latest"
    return CheckResult("update", UpdateInfo(version=version, tag=tag, url=url))


def check_for_update(
    repo: str,
    current: str = __version__,
    *,
    timeout: float = 8.0,
    transport: httpx.BaseTransport | None = None,
) -> UpdateInfo | None:
    """Kurzform von check(): UpdateInfo, wenn ein neueres Release da ist, sonst None."""
    return check(repo, current, timeout=timeout, transport=transport).info
