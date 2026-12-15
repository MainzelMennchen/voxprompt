"""Persönliche Config: liegt außerhalb der App und überschreibt einzelne Werte."""

from __future__ import annotations

from voxprompt import app as app_mod


def _base(monkeypatch, config: dict) -> None:
    monkeypatch.setattr(app_mod, "_load_base_config", lambda: config)


def test_ohne_persoenliche_config_bleibt_alles(monkeypatch) -> None:
    _base(monkeypatch, {"logging": {"dictation_log": ""}})
    assert app_mod._load_config() == {"logging": {"dictation_log": ""}}


def test_ueberschreibt_nur_einzelne_werte(monkeypatch, _keine_persoenliche_config) -> None:
    _base(monkeypatch, {
        "logging": {"dictation_log": "", "training_log": ""},
        "output": {"auto_paste": False, "notch": True},
    })
    _keine_persoenliche_config.write_text(
        '[logging]\ndictation_log = "~/voxprompt_data/dictations.jsonl"\nsave_audio = true\n'
    )
    config = app_mod._load_config()
    assert config["logging"] == {
        "dictation_log": "~/voxprompt_data/dictations.jsonl",
        "training_log": "",          # aus der App-Config, nicht angefasst
        "save_audio": True,
    }
    assert config["output"] == {"auto_paste": False, "notch": True}


def test_fehlerhafte_datei_wird_ignoriert_und_gemeldet(monkeypatch, _keine_persoenliche_config) -> None:
    _base(monkeypatch, {"logging": {"dictation_log": ""}})
    _keine_persoenliche_config.write_text("[logging\nkaputt")
    assert app_mod._load_config() == {"logging": {"dictation_log": ""}}
    assert app_mod._user_config_error

    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    vox = app_mod.VoxPromptApp()
    titles = []
    while not vox._notifications.empty():
        titles.append(vox._notifications.get()[0])
    assert "Persönliche Config fehlerhaft – wird ignoriert" in titles


def test_app_schaltet_protokoll_ueber_persoenliche_config_ein(
        monkeypatch, tmp_path, _keine_persoenliche_config) -> None:
    """Die verteilte App hat das Protokoll aus; die persönliche Config schaltet es ein."""
    import tomllib
    from pathlib import Path

    bundle = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "packaging" / "config.toml").read_text())
    assert bundle["logging"]["dictation_log"] == ""
    _base(monkeypatch, bundle)
    log = tmp_path / "data" / "dictations.jsonl"
    _keine_persoenliche_config.write_text(
        f'[logging]\ndictation_log = "{log}"\nsave_audio = true\n')
    monkeypatch.setattr(app_mod.models, "install_session_caches", lambda: None)
    monkeypatch.setattr(app_mod.models, "missing_models", lambda _c: [])
    vox = app_mod.VoxPromptApp()
    assert vox._dictlog.enabled and vox._dictlog.path == log
    assert vox._dictlog.save_audio_enabled
