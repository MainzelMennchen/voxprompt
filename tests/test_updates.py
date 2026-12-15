"""Tests für den Update-Hinweis (kein Self-Update): Versions-Tags und Feed.

Deterministisch über httpx.MockTransport — kein Netz, kein GitHub nötig.
"""

from __future__ import annotations

import httpx
import pytest

from voxprompt import updates
from voxprompt.updates import UpdateInfo, check, check_for_update, is_newer


@pytest.mark.parametrize(
    "latest, current, expected",
    [
        ("v1.2.0", "1.1.0", True),
        ("1.1.0", "1.1.0", False),
        ("v1.0.0", "1.1.0", False),
        ("1.2", "1.2.0", False),      # gleich, nur andere Länge
        ("1.2.1", "1.2", True),       # 1.2.1 > 1.2(.0)
        ("2.0", "1.9.9", True),
        ("v0.10.0", "0.9.0", True),   # numerisch, nicht alphabetisch
        ("kaputt", "1.0.0", False),   # nicht parsebar -> kein Update
        ("1.0.0", "kaputt", False),
    ],
)
def test_is_newer(latest, current, expected) -> None:
    assert is_newer(latest, current) is expected


def _transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _tags(*names: str):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/o/r/tags"
        return httpx.Response(200, json=[{"name": n} for n in names])
    return handler


def _status(handler, **kw) -> updates.CheckResult:
    return check("o/r", current="1.0.0", transport=_transport(handler), **kw)


# --- Versions-Tags (selbst gebaute App) ---


def test_neuester_tag_ist_update_zum_neu_bauen() -> None:
    result = _status(_tags("v0.9.0", "v1.10.0", "v1.2.0"))
    assert result.status == "update"
    assert result.info == UpdateInfo(
        version="1.10.0", tag="v1.10.0",
        url="https://github.com/o/r/tree/v1.10.0", kind="source",
    )


def test_gleicher_tag_ist_aktuell() -> None:
    assert _status(_tags("v1.0.0", "v0.9.0")).status == "current"


def test_vorabversionen_und_fremde_tags_zaehlen_nicht() -> None:
    assert _status(_tags("v2.0.0-rc1", "nightly", "v1.0.0")).status == "current"


def test_ohne_versions_tag_noch_nichts_veroeffentlicht() -> None:
    assert _status(_tags()).status == "no_release"
    assert _status(_tags("experiment", "v3.0-beta")).status == "no_release"


def test_fehler_bei_tags() -> None:
    def missing(request):
        return httpx.Response(404, json={"message": "Not Found"})

    def rate_limit(request):
        return httpx.Response(403, json={"message": "rate limit"})

    def broken(request):
        return httpx.Response(200, content=b"<html>")

    def offline(request):
        raise httpx.ConnectError("kein Netz", request=request)

    def timeout(request):
        raise httpx.ReadTimeout("zu langsam", request=request)

    assert (_status(missing).status, _status(missing).detail) == ("error", "Repo nicht gefunden")
    assert (_status(rate_limit).status, _status(rate_limit).detail) == ("error", "HTTP 403")
    assert _status(broken).status == "error"
    assert _status(offline).status == "offline"
    assert _status(timeout).status == "offline"


# --- Feed (gekaufte App) ---

FEED = "https://voxprompt.example/latest.json"


def _feed(payload=None, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == FEED  # Feed hat Vorrang, GitHub wird nicht gefragt
        if payload is None:
            return httpx.Response(status)
        return httpx.Response(status, json=payload)
    return handler


def test_feed_mit_neuer_version_ist_download() -> None:
    result = _status(_feed({"version": "1.1.0", "url": "https://voxprompt.example/v.dmg"}),
                     feed_url=FEED)
    assert result.status == "update"
    assert result.info == UpdateInfo("1.1.0", "1.1.0", "https://voxprompt.example/v.dmg", "download")


def test_feed_faelle() -> None:
    assert _status(_feed({"version": "1.0.0", "url": "https://x/v.dmg"}), feed_url=FEED).status \
        == "current"
    assert _status(_feed(status=404), feed_url=FEED).status == "no_release"
    assert _status(_feed(status=500), feed_url=FEED).detail == "HTTP 500"
    assert _status(_feed({"version": "1.1.0"}), feed_url=FEED).status == "error"  # url fehlt
    # nur https-Links öffnen (der Menüpunkt öffnet die URL im Browser)
    assert _status(_feed({"version": "2.0", "url": "http://x/v.dmg"}), feed_url=FEED).status \
        == "error"
    assert _status(_feed({"version": "neu", "url": "https://x/v.dmg"}), feed_url=FEED).status \
        == "error"


def test_ohne_quelle_ist_fehler() -> None:
    assert check("", current="1.0.0").status == "error"


def test_kurzform_liefert_nur_info() -> None:
    assert check_for_update("o/r", current="1.0.0", transport=_transport(_tags("v1.0.0"))) is None
    info = check_for_update("o/r", current="1.0.0", transport=_transport(_tags("v1.1")))
    assert info is not None and info.version == "1.1"


def test_default_current_ist_paketversion() -> None:
    from voxprompt import __version__

    assert check("o/r", transport=_transport(_tags(f"v{__version__}"))).status == "current"
