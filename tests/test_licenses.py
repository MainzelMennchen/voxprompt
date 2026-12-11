"""Tests für den Menüpunkt „Lizenzen …"."""

from __future__ import annotations


def test_lizenz_menue_oeffnet_notices_im_bundle(tmp_path, monkeypatch) -> None:
    """Im Bundle öffnet „Lizenzen …" die THIRD_PARTY_NOTICES.txt, sonst die Lizenz im Repo."""
    from voxprompt import app as app_mod

    opened: list = []
    monkeypatch.setattr(app_mod.subprocess, "Popen", lambda args: opened.append(("open", args)))
    monkeypatch.setattr(app_mod.webbrowser, "open", lambda url: opened.append(("web", url)))

    monkeypatch.delenv("RESOURCEPATH", raising=False)
    app_mod.VoxPromptApp._on_licenses(None)
    assert opened[-1] == ("web", app_mod.LICENSE_URL)

    (tmp_path / "THIRD_PARTY_NOTICES.txt").write_text("x")
    monkeypatch.setenv("RESOURCEPATH", str(tmp_path))
    app_mod.VoxPromptApp._on_licenses(None)
    assert opened[-1] == ("open", ["open", "-e", str(tmp_path / "THIRD_PARTY_NOTICES.txt")])
