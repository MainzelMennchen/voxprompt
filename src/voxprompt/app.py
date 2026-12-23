"""Einstiegspunkt: rumps-Menüleisten-App und zentraler Status (Modus, Aufnahme).

Verdrahtet in späteren Schritten die gesamte Pipeline:
Hotkey (hotkeys) -> Aufnahme (audio) -> Transkription (transcribe)
-> Modus-Dispatch (modes) -> Ausgabe (output).

Es gibt keine Modus-Auswahl mehr (seit 2026-12-02): jedes Diktat läuft im Auto-Modus,
Laya entscheidet anhand von Text, Ziel-App und Sprache zwischen Bereinigt und Prompt.
Im Menü bleibt nur die Sprachwahl DE/EN.
"""

from __future__ import annotations

import atexit
import contextlib
import gc
import os
import queue
import signal
import subprocess
import threading
import time
import tomllib
import webbrowser
from dataclasses import asdict
from pathlib import Path

import rumps

from voxprompt import __version__, applog, audio, context, datalog, dictlog, glossary, i18n, live, login_item, models, modes, notch, output, transcribe, updates
from voxprompt.audio import Recorder
from voxprompt.hotkeys import DEFAULT_EDIT_HOLD_S, DEFAULT_EDIT_KEY, EditTrigger, HotkeyListener
from voxprompt.llm import InProcessLLM, LLMError, create_llm
from voxprompt.modes import Mode, ProcessingPhase
from voxprompt.server import LLMServerManager, build_command

# Menüleisten-Symbole: monochrome Template-Bilder (macOS färbt sie passend zur Leiste).
# Drei Zustände: bereit (Mikrofon), Aufnahme (Pegelbalken), Verarbeitung (Denkwolke).
# Erzeugt von scripts/gen_assets.py template.
ICON_FILES: dict[str, str] = {
    "idle": "menubar_template.tiff",
    "recording": "menubar_recording_template.tiff",
    "thinking": "menubar_thinking_template.tiff",
}
# Text-Fallback, falls die Bilddateien fehlen.
FALLBACK_TITLES: dict[str, str] = {"idle": "🎙", "recording": "●", "thinking": "…"}
# Pause zwischen zwei Download-Anläufen, wenn das Netz nicht mitspielt.
DOWNLOAD_RETRY_S = 60
DL_TITLE = "↓"  # mit Prozent während des Modell-Downloads (selten, nur beim ersten Start)

DEFAULT_ASR_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
DEFAULT_LANGUAGE = "de"

# Notbremse gegen hängende Aufnahmen: geht das 'release'-Event verloren (macOS hat
# den Event-Tap deaktiviert, Tastendruck von einer anderen App geschluckt), liefe die
# Aufnahme sonst unbegrenzt weiter — rotes Icon, nichts wird verarbeitet.
DEFAULT_MAX_RECORDING_SECONDS = 120.0
# Notch-Anzeige: nach einem Fehler neu aufbauen statt für immer abschalten (z. B. ein
# Aussetzer beim Aufwachen). Pause zwischen den Versuchen; erst nach so vielen Fehlern
# in Folge (ohne gelungene Anzeige dazwischen) bleibt sie bis zum Neustart aus.
ISLAND_RETRY_S = 5.0
ISLAND_MAX_FAILURES = 5
# Selbstprüfung: so lange nach dem Einblenden fragen, ob macOS das Fenster sichtbar meldet;
# sonst neu aufbauen, höchstens einmal je ISLAND_REBUILD_MIN_S.
ISLAND_CHECK_AFTER_S = 0.6
ISLAND_REBUILD_MIN_S = 20.0

# Menü-Beschriftung + Reihenfolge der Sprachen.
LANGUAGE_LABELS: dict[str, str] = {"de": "DE", "en": "EN"}
# Config-Schlüssel für die Direkt-Hotkeys je Sprache.
LANGUAGE_HOTKEY_KEYS = ("lang_de", "lang_en")

# Anzeige der Laya-Entscheidung in der Benachrichtigung (Texte in i18n).
MODE_LABEL_KEYS: dict[Mode, str] = {
    Mode.RAW: "mode.raw",
    Mode.CLEANUP: "mode.cleanup",
    Mode.PROMPT: "mode.prompt",
    Mode.EDIT: "mode.edit",
}


# Lizenz der App (GPLv3) und der Modelle, für den Menüpunkt „Lizenzen …" außerhalb des Bundles.
LICENSE_URL = "https://github.com/MainzelMennchen/voxprompt#license"


def _resource_dir() -> Path | None:
    """Resources-Verzeichnis im py2app-Bundle (setzt RESOURCEPATH), sonst None."""
    res = os.environ.get("RESOURCEPATH")
    return Path(res) if res else None


# Persönliche Einstellungen: liegen außerhalb der App, überleben also jeden Build und
# jedes Update, und gehören nie ins Repo. Enthält nur, was abweichen soll, z. B.
#   [logging]
#   dictation_log = "~/voxprompt_data/dictations.jsonl"
USER_CONFIG = os.path.expanduser("~/Library/Application Support/voxprompt/config.toml")
# Fehler beim Lesen der persönlichen Config (die App meldet ihn einmal beim Start).
_user_config_error: str | None = None


def _merge(base: dict, over: dict) -> dict:
    """Legt `over` über `base`: Tabellen werden zusammengeführt, Werte ersetzt."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _load_config() -> dict:
    """Lädt config.toml (Bundle: Resources, sonst CWD/Projektwurzel) und legt die
    persönliche Config (USER_CONFIG) darüber, falls es sie gibt."""
    global _user_config_error
    config = _load_base_config()
    _user_config_error = None
    if os.path.isfile(USER_CONFIG):
        try:
            with open(USER_CONFIG, "rb") as f:
                personal = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            _user_config_error = str(exc)
            print(f"[voxprompt] persönliche Config ignoriert ({USER_CONFIG}): {exc}", flush=True)
        else:
            config = _merge(config, personal)
            print(f"[voxprompt] persönliche Config: {USER_CONFIG}", flush=True)
    return config


def _load_base_config() -> dict:
    """Lädt config.toml: im Bundle aus Resources, sonst CWD/Projektwurzel."""
    candidates = []
    if (res := _resource_dir()) is not None:
        candidates.append(res / "config.toml")
    candidates += [
        Path.cwd() / "config.toml",
        Path(__file__).resolve().parents[2] / "config.toml",
    ]
    for path in candidates:
        if path.is_file():
            with open(path, "rb") as f:
                return tomllib.load(f)
    print("[voxprompt] keine config.toml gefunden — Defaults werden benutzt", flush=True)
    return {}


def _menubar_icon_path(name: str = ICON_FILES["idle"]) -> str | None:
    """Pfad zu einem Menüleisten-Template-Icon, falls vorhanden (sonst Text-Fallback)."""
    candidates = []
    if (res := _resource_dir()) is not None:
        candidates.append(res / "assets" / name)
    candidates += [
        Path.cwd() / "assets" / name,
        Path(__file__).resolve().parents[2] / "assets" / name,
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


class VoxPromptApp(rumps.App):
    """Menüleisten-App. Hält Aufnahme-/Verarbeitungsstatus und aktiven Modus."""

    def __init__(self) -> None:
        # Monochromes Template-Icon als Statusleisten-Icon; macOS passt es an
        # helle/dunkle Menüleiste an. Ohne Icon-Datei: Emoji-Fallback im Titel.
        self._icons = {state: _menubar_icon_path(name) for state, name in ICON_FILES.items()}
        icon_path = self._icons["idle"]
        self._idle_title = "" if icon_path else FALLBACK_TITLES["idle"]

        # Eigener Quit-Eintrag (statt rumps-Default), damit vor dem Beenden der
        # LLM-Server gestoppt werden kann.
        super().__init__(
            "voxprompt",
            title=self._idle_title,
            icon=icon_path,
            template=bool(icon_path),
            quit_button=None,
        )
        config = _load_config()
        self._config = config  # für die erneute Modellprüfung nach LLM-Fehlern
        hotkeys = config.get("hotkeys", {})
        transcription = config.get("transcription", {})
        audio_cfg = config.get("audio", {})
        output_cfg = config.get("output", {})
        llm_cfg = config.get("llm", {})
        updates_cfg = config.get("updates", {})
        glossary_cfg = config.get("glossary", {})
        # Fachwörter (glossary.py): Liste in einer Textdatei, unscharfer Abgleich nach der Spracherkennung
        # und Liste im Systemprompt von E4B.
        self._glossary_enabled = bool(glossary_cfg.get("enabled", True))
        self._glossary_file = os.path.expanduser(glossary_cfg.get("file") or glossary.DEFAULT_FILE)
        self._glossary_fuzzy = bool(glossary_cfg.get("fuzzy", True))
        # Parakeet schreibt angefangene Fachwörter lieber zu Ende (phrase_boost.py, wie Handy).
        self._glossary_asr = bool(glossary_cfg.get("speech_recognition", True))
        self._glossary_threshold = float(glossary_cfg.get("threshold", glossary.DEFAULT_THRESHOLD))

        # Spracherkennung: Parakeet ("model"); ein alter Eintrag "whisper_model" wird ignoriert.
        self._asr_model = transcription.get("model", DEFAULT_ASR_MODEL)
        self._language = transcription.get("primary_language", DEFAULT_LANGUAGE)
        self._vad_aggressiveness = audio_cfg.get("vad_aggressiveness", 2)
        self._min_speech_ms = audio_cfg.get("min_speech_ms", 200)
        self._max_recording_seconds = float(
            audio_cfg.get("max_recording_seconds", DEFAULT_MAX_RECORDING_SECONDS)
        )
        self._auto_paste = bool(output_cfg.get("auto_paste", False))
        # Prüffenster nach jedem Diktat (review_window.py): korrigieren, mit ↩ einfügen, als richtig
        # speichern, Fachwörter lernen. Live-Text: die Notch zeigt beim Sprechen das bisher Erkannte.
        # Ohne Eintrag aus (wie früher); config.toml und packaging/config.toml schalten beides ein.
        self._review = bool(output_cfg.get("review", False))
        self._live_text = bool(output_cfg.get("live_text", False))
        self._review_lock = threading.Lock()
        self._review_pending: dict | None = None   # wartet auf den Main-Thread
        self._review_close = False                 # neues Diktat: offenes Prüffenster schließen
        self._review_win = None
        self._review_info: dict | None = None
        self._review_replace: dict | None = None   # ⌘K im Prüffenster: neues Ergebnis (anderer Modus)
        self._front_pid: int | None = None         # App, in die eingefügt wird
        # Statusanzeige an der Notch (sichtbar auch bei ausgeblendeter Menüleiste).
        # Das Fenster entsteht erst im UI-Timer (Main-Thread); False = abgeschaltet.
        self._island_model = notch.IslandModel()
        self._island: "notch.NotchIsland | None | bool" = (
            None if output_cfg.get("notch", True) else False
        )
        self._island_failures = 0
        self._island_retry_at = 0.0
        self._island_shown_at: float | None = None  # seit wann sichtbar (für die Prüfung)
        self._island_checked = False
        self._island_last_rebuild = -1e9

        # Nachbearbeitung: LLM-Backend (endpoint|inprocess) + aktiver Modus.
        self._llm = create_llm(config)

        # Backend pro Modus. Default ist das globale llm_backend; einzelne Modi
        # können abweichen, weil die Modelle in verschiedenen Formaten vorliegen:
        # Bereinigen läuft als GGUF über Unsloth Desktop (HTTP), der prompt-tuner
        # existiert nur als MLX und wird deshalb in-process geladen.
        # Backends werden geteilt, wenn zwei Modi dasselbe benutzen — sonst hielte
        # man dasselbe Modell doppelt im Speicher.
        _default_backend = llm_cfg.get("llm_backend", "endpoint")
        self._mode_llms: dict[Mode, object] = {}
        _by_backend: dict[str, object] = {_default_backend: self._llm}
        for mode, key in ((Mode.CLEANUP, "cleanup_backend"), (Mode.PROMPT, "prompt_backend")):
            backend = llm_cfg.get(key) or _default_backend
            if backend not in _by_backend:
                _by_backend[backend] = create_llm(config, backend=backend)
            self._mode_llms[mode] = _by_backend[backend]
        self._llm_backends = list(_by_backend.values())  # für sauberes Schließen

        # Per-Modus Modell-Override aus Config.
        _default_model = llm_cfg.get("llm_model", "")
        self._mode_models: dict[Mode, str | None] = {
            Mode.CLEANUP: (llm_cfg.get("cleanup_model") or _default_model) or None,
            Mode.PROMPT: (llm_cfg.get("prompt_model") or _default_model) or None,
            Mode.RAW: None,
        }

        # Bearbeiten-Modus: rechte ⌘ halten bei markiertem Text, gesprochene Anweisung, eigener Adapter
        # (Unterordner des Prompt-Modells, getauscht im geladenen Modell). Leer = aus.
        self._edit_adapter = (llm_cfg.get("edit_adapter", modes.EDIT_ADAPTER) or "").strip()
        self._edit_text: str | None = None          # markierter Text der laufenden Bearbeiten-Aufnahme
        self._edit_ready_at: tuple[float, bool] = (-1e9, False)   # (geprüft um, Adapter da)
        self._clip_watch = context.ClipboardWatch()

        # Satz der System-Prompts: "default" (prompts/cleanup*.md, prompt_builder.md)
        # oder "e4b" / "e4b-v22" (Trainings-Prompts des Gemma-E4B-Finetunes, siehe modes.py).
        self._prompt_set = llm_cfg.get("system_prompts", "default")
        if self._prompt_set not in modes.PROMPT_SETS:
            print(
                f"[voxprompt] Unbekanntes system_prompts={self._prompt_set!r}, nutze 'default'",
                flush=True,
            )
            self._prompt_set = "default"

        # Per-Modus Request-Parameter: der Prompt-Modus (prompt-tuner-8b) läuft mit
        # den Werten aus dem Finetune-Training (temperature 0.2, knappes Budget).
        # Der Bereinigen-Modus läuft auf einem Stock-Thinking-Modell — dort begrenzt
        # reasoning_effort die Denkzeit (siehe LLMClient.complete).
        # Nur tatsächlich gesetzte Schlüssel werden mitgeschickt: fehlt ein Feld in
        # der Config, soll der Server-Default gelten (bzw. der Konstruktor-Default
        # des Clients), nicht ein hier hartkodierter Wert.
        self._mode_request_overrides: dict[Mode, dict] = {}
        for mode, mapping in (
            (Mode.CLEANUP, {"reasoning_effort": "cleanup_reasoning_effort"}),
            (Mode.PROMPT, {
                "temperature": "prompt_temperature",
                "max_tokens": "prompt_max_tokens",
                "timeout": "prompt_timeout_seconds",
                "reasoning_effort": "prompt_reasoning_effort",
                # eigener Adapter für den Prompt-Modus (Unterordner des Modells wie edit_adapter), nur in-process
                "adapter": "prompt_adapter",
            }),
        ):
            overrides = {
                param: value
                for param, key in mapping.items()
                if (value := llm_cfg.get(key)) not in (None, "")
            }
            if overrides:
                self._mode_request_overrides[mode] = overrides

        # Trainingsdaten-Logging: erfolgreiche Prompt-Modus-Paare für das nächste
        # Finetune (siehe datalog.py). Geloggt wird NUR, wenn das Prompt-Modus-Modell
        # exakt training_source_model ist (der schon trainierte prompt-tuner) —
        # Outputs anderer Modelle würden die Trainingsdaten verunreinigen.
        # Leeres training_source_model = Logging aus. Fallback-Fälle nie loggen.
        log_cfg = config.get("logging", {})
        self._training_log_path = log_cfg.get("training_log", "~/voxprompt_data/log.jsonl")
        self._training_log_label = log_cfg.get("training_log_model", "prompt-tuner-8b-v2")
        self._training_source_model = log_cfg.get("training_source_model", "")
        # Diktat-Protokoll (dictlog.py): jedes Diktat + Korrekturen/Markierungen, lokal.
        # Grundlage, um Laya und das E4B mit echten Diktaten zu verbessern. Leer = aus.
        self._dictlog = dictlog.DictationLog(
            log_cfg.get("dictation_log", ""), save_audio=log_cfg.get("save_audio", False)
        )
        # Letztes fertiges Diktat (für Korrektur-/Markier-Kürzel).
        self._last: dict | None = None

        # Update-Hinweis (Option 1): GitHub-Release gegen __version__ prüfen und im
        # Menü melden — kein Self-Update. Quelle: feed_url (gekaufte App, eigene
        # Website) oder sonst die Versions-Tags von repo (selbst gebaute App).
        # Beides leer = Feature aus (kein Menüpunkt). check_interval_hours=0 = nur
        # beim Start und manuell.
        self._update_repo = updates_cfg.get("repo", "")
        self._update_feed = updates_cfg.get("feed_url", "")
        self._update_enabled = bool(self._update_repo or self._update_feed)
        self._check_updates_on_start = bool(updates_cfg.get("check_on_start", True))
        self._update_interval = float(updates_cfg.get("check_interval_hours", 24)) * 3600.0
        self._pending_update: updates.UpdateInfo | None = None
        self._update_checking = False
        self._last_update_check = time.monotonic()

        # Immer Auto: Laya wählt pro Diktat Bereinigt oder Prompt (keine Auswahl im Menü).
        self._mode = Mode.AUTO

        # Auto-Modus: Laya (MLX) entscheidet pro Diktat zwischen Bereinigt und Prompt.
        # Geladen wird erst bei Bedarf (bzw. vorab im Hintergrund, wenn Auto aktiv ist).
        laya_cfg = config.get("laya", {})
        # Lokaler Ordner (model_dir, Entwicklung) oder Hub-Repo (model_repo, verteilte App;
        # "org/name/unterordner", wird beim ersten Start mit den anderen Modellen geladen).
        self._laya_dir = os.path.expanduser(laya_cfg.get("model_dir", ""))
        self._laya_repo = "" if self._laya_dir else laya_cfg.get("model_repo", "")
        self._laya_threshold = float(laya_cfg.get("threshold", 0.5))
        # Anteil der erkannten App an der Entscheidung (0..1). Unter 1 rechnet Laya ein zweites
        # Mal ohne App (Laya v2 kennt dafür den App-Namen "unbekannt") und mischt beides.
        self._laya_app_weight = float(laya_cfg.get("app_weight", 1.0))
        self._laya_device = laya_cfg.get("device", "cpu")
        self._laya = None
        self._laya_error: str | None = None
        self._laya_lock = threading.Lock()
        # Vordergrund-App beim Aufnahmestart (Ziel des Diktats, Signal für Laya).
        self._recording_app: context.FrontApp | None = None

        # Leerlauf: nach N Minuten ohne Diktat Spracherkennung, Sprachmodell und Laya entladen
        # (RAM/Metal-Speicher zurück ans System); das nächste Diktat lädt sie neu.
        # 0 = nie entladen.
        mem_cfg = config.get("memory", {})
        self._unload_after_s = max(0.0, float(mem_cfg.get("unload_after_minutes", 10))) * 60
        self._last_activity = time.monotonic()
        self._idle_unloaded = False
        self._idle_timer = rumps.Timer(self._check_idle_unload, 15)

        # Reste abgebrochener Vorgänge (Stromausfall, Absturz) wegräumen, bevor irgendein
        # Download startet; angefangene Downloads bleiben zum Fortsetzen liegen.
        with contextlib.suppress(Exception):
            for path in models.cleanup_leftovers():
                print(f"[voxprompt] Rest entfernt: {path}", flush=True)
        self._missing_models = models.missing_models(config)
        self._models_ready = not self._missing_models
        self._downloading = False
        self._dl_progress = 0.0  # 0..1
        self._download_lock = threading.Lock()
        self._dl_waiting = False  # Download pausiert bis zum nächsten Anlauf
        self._verified_models: set[str] = set()  # nach Ladefehler schon nachgeprüft
        self._dl_retry_wait = time.sleep  # in Tests ersetzbar

        # LLM-Server-Lifecycle nur für das endpoint-Backend (inprocess braucht keinen
        # Server). Beim Start hochfahren, beim Quit stoppen.
        self._server: LLMServerManager | None = None
        if llm_cfg.get("llm_backend", "endpoint") == "endpoint" and llm_cfg.get("manage_server", False):
            endpoint = llm_cfg.get("llm_endpoint", "http://127.0.0.1:8080/v1")
            template = llm_cfg.get("server_command", [])
            if template:
                self._server = LLMServerManager(
                    endpoint=endpoint,
                    command=build_command(template, endpoint),
                    startup_timeout=llm_cfg.get("server_startup_timeout", 30),
                )
        self._shut_down = False

        # Menü: Sprache (DE/EN, aktuelle mit Häkchen), Updates, Login-Item-Schalter, Quit.
        self._language_items: dict[str, rumps.MenuItem] = {
            lang: rumps.MenuItem(LANGUAGE_LABELS[lang], callback=self._make_language_callback(lang))
            for lang in LANGUAGE_LABELS
        }
        self._login_item = rumps.MenuItem(
            self._t("menu.login"), callback=self._toggle_login_item
        )
        # Update-Menüpunkt nur, wenn eine Update-Quelle konfiguriert ist. Titel/Callback
        # wechseln je nach Zustand (siehe _sync_update_item / _on_update_menu).
        self._update_item = (
            rumps.MenuItem(self._t("menu.updates"), callback=self._on_update_menu)
            if self._update_enabled
            else None
        )
        menu = [self._language_items[l] for l in LANGUAGE_LABELS] + [None]
        if self._update_item is not None:
            menu.append(self._update_item)
        self._glossary_item = rumps.MenuItem(self._t("menu.glossary"), callback=self._on_glossary)
        self._licenses_item = rumps.MenuItem(self._t("menu.licenses"), callback=self._on_licenses)
        self._quit_item = rumps.MenuItem(self._t("menu.quit"), callback=self._on_quit)
        menu += [self._glossary_item, self._login_item, self._licenses_item, None, self._quit_item]
        self.menu = menu
        self._sync_login_item()

        # Direkt-Hotkeys je Sprache (z. B. ⌃⌥D/E) -> Umschaltung.
        # Laufen im SELBEN Listener wie Push-to-Talk (zwei pynput-Listener crashen auf macOS).
        combos = {
            spec: self._make_language_callback(lang, sender=False)
            for lang in LANGUAGE_HOTKEY_KEYS
            if (spec := hotkeys.get(lang))
        }
        # Korrektur (Laya lag falsch -> anderer Modus) und Markierung (Ergebnis schlecht).
        # Leerer String in der Config schaltet ein Kürzel ab.
        for key, default, callback in (
            ("correct_last", "<ctrl>+<alt>+k", self._correct_last),
            ("flag_last", "<ctrl>+<alt>+f", self._flag_last),
        ):
            if spec := hotkeys.get(key, default):
                combos[spec] = callback
        # ⌘V beobachten (nicht abfangen): blendet "Text bereit" an der Notch aus.
        combos.setdefault("<cmd>+v", self._on_paste_key)

        self._recorder = Recorder()
        self._live = live.LiveTranscriber(
            self._recorder,
            lambda a: transcribe.transcribe_array(a, model=models.local_path(self._asr_model)),
            busy=lambda: self._processing,
        )
        # Zähler statt Flag: bei zwei kurz aufeinanderfolgenden Diktaten würde der
        # zuerst fertige Worker sonst das Icon auf "idle" zurücksetzen, obwohl der
        # zweite noch läuft.
        self._processing_count = 0
        self._processing_lock = threading.Lock()
        self._processing_phase: ProcessingPhase | None = None  # Phase der Nachbearbeitungspipeline
        # Notifications sind Cocoa-Aufrufe: aus Worker-Threads einreihen und vom
        # Timer auf dem Main-Thread zustellen.
        self._notifications: queue.SimpleQueue = queue.SimpleQueue()
        if _user_config_error:
            self._notify(self._t("config.invalid.title"), _user_config_error)
        # Bearbeiten: rechte ⌘ allein halten, während Text markiert ist (config [hotkeys] edit_key,
        # leer = aus). Nur lauschen wie Push-to-Talk, es wird keine Taste abgefangen.
        edit_trigger = None
        if self._edit_adapter and (edit_key := hotkeys.get("edit_key", DEFAULT_EDIT_KEY)):
            edit_trigger = EditTrigger(
                key=edit_key,
                on_start=self._begin_edit,
                on_stop=self._stop_edit,
                hold_s=float(hotkeys.get("edit_hold_seconds", DEFAULT_EDIT_HOLD_S)),
            )
        self._listener = HotkeyListener(
            push_to_talk=hotkeys.get("push_to_talk", "<alt_r>"),
            on_press=self._start_recording,
            on_release=self._stop_recording,
            mode=hotkeys.get("push_to_talk_mode", "hold"),
            combos=combos,
            on_tap_recovered=self._on_tap_recovered,
            edit_trigger=edit_trigger,
        )

        # Icon-/Menü-Status main-thread-sicher aktualisieren: die Hotkey-Callbacks
        # laufen im pynput-Thread, UI-Updates müssen aber auf den Main-Thread.
        self._status_timer = rumps.Timer(self._refresh_ui, 0.2)

    def run(self) -> None:  # type: ignore[override]
        self._status_timer.start()
        self._listener.start()
        # LLM-Server im Hintergrund hochfahren, damit das Icon sofort erscheint.
        if self._server is not None:
            threading.Thread(target=self._start_server, daemon=True).start()
        # First-Run-Modell-Check kurz nach Start (auf dem Main-Thread, damit der
        # Onboarding-Dialog laufen kann). Einmalig.
        if self._missing_models:
            self._firstrun_timer = rumps.Timer(self._first_run_check, 0.5)
            self._firstrun_timer.start()
        # Update-Check im Hintergrund (blockiert den Start nicht).
        if self._update_enabled and self._check_updates_on_start:
            self._start_update_check(notify_if_current=False)
        # Laya vorladen, damit das erste Diktat nicht auf das Laden wartet.
        threading.Thread(target=self._get_laya, daemon=True).start()
        if self._unload_after_s:
            self._idle_timer.start()
        self._register_exit_hooks()
        super().run()

    def _on_glossary(self, _sender=None) -> None:
        """Öffnet die Fachwortliste in einem eigenen Fenster, das beim Tippen selbst speichert."""
        try:
            path = glossary.ensure_file(self._glossary_file)
        except OSError as exc:
            self._notify(self._t("menu.glossary"), str(exc))
            return
        try:
            from voxprompt import glossary_window

            glossary_window.show(
                path, title=self._t("glossary.window.title"), hint=self._t("glossary.window.hint"),
                saved_fmt=self._t("glossary.window.saved"),
                on_error=lambda msg: self._notify(self._t("menu.glossary"), msg))
        except Exception as exc:  # Fenster geht nicht (z. B. ohne AppKit): wie früher TextEdit
            print(f"[voxprompt] Fachwort-Fenster: {exc}", flush=True)
            subprocess.Popen(["open", "-e", path])

    def _glossary_terms(self) -> list[str]:
        if not self._glossary_enabled:
            return []
        try:
            return glossary.load(self._glossary_file)
        except (OSError, UnicodeDecodeError) as exc:
            print(f"[voxprompt] Fachwortliste nicht lesbar: {exc}", flush=True)
            return []

    def _on_licenses(self, _sender=None) -> None:
        """Zeigt die Lizenzen: im Bundle die THIRD_PARTY_NOTICES.txt, sonst die Lizenz im Repo."""
        res = _resource_dir()
        notices = res / "THIRD_PARTY_NOTICES.txt" if res is not None else None
        if notices is not None and notices.is_file():
            subprocess.Popen(["open", "-e", str(notices)])
        else:
            webbrowser.open(LICENSE_URL)

    # --- First-Run: Modelle laden ---

    def _first_run_check(self, timer: "rumps.Timer") -> None:
        timer.stop()  # nur einmal
        names = ", ".join(name for name, _ in self._missing_models)
        if all(models.available_in_hf_cache(spec) for _n, spec in self._missing_models):
            # Alles liegt schon im Hugging-Face-Ordner: per Klon übernehmen, ohne Download
            # und ohne Rückfrage (dauert Sekunden, belegt keinen zusätzlichen Platz).
            print(f"[voxprompt] übernehme aus dem Hugging-Face-Ordner: {names}", flush=True)
            self._notify(self._t("models.import.title"), self._t("models.import.msg", names=names))
            self._downloading = True
            threading.Thread(target=self._download_models, daemon=True).start()
            return
        partial = [name for name, repo in self._missing_models if models.has_partial_download(repo)]
        if partial:
            message = self._t("models.alert.partial", partial=", ".join(partial), names=names)
        else:
            message = self._t("models.alert.first", names=names)
        rumps.alert(title=self._t("models.alert.title"), message=message,
                    ok=self._t("models.alert.ok"))
        self._downloading = True
        threading.Thread(target=self._download_models, daemon=True).start()

    def _recheck_models(self, result: str = "result.raw_copied") -> bool:
        """Nach einem LLM-Fehler: fehlt ein Modell oder ist es unvollständig, nachladen.

        Fängt den Fall ab, dass Dateien erst nach dem Start verschwinden oder ein
        Download beim Start schon kaputt war, aber nicht erkannt wurde. Anders als beim
        ersten Start bleibt Diktieren währenddessen möglich (Rohtext); scheitert der
        Download (z. B. offline), versucht es das nächste Diktat erneut.
        True, wenn ein Download gestartet wurde oder schon läuft (die Meldung dazu
        kommt dann von hier, nicht vom Aufrufer). `result` ist der i18n-Schlüssel
        dessen, was mit dem Diktat passiert ist (z. B. "result.raw_copied").
        """
        with self._download_lock:  # zwei Diktate gleichzeitig: nur ein Download
            return self._recheck_models_locked(result)

    def _recheck_models_locked(self, result_key: str) -> bool:
        result = self._t(result_key)
        if self._downloading:
            self._notify(self._t("models.still_loading.title", result=result),
                         self._t("models.still_loading.msg", pct=int(self._dl_progress * 100)))
            return True
        try:
            missing = models.missing_models(self._config)
            if not missing:
                # Alles gilt als installiert, lädt aber nicht: einmal pro Sitzung gegen die
                # Prüfsummen nachprüfen (z. B. nach einem Stromausfall beschädigte Datei).
                # Kaputte Dateien verlieren dabei ihre Markierung und gelten als fehlend.
                for _name, spec in models.required_models(self._config).items():
                    if spec not in self._verified_models:
                        self._verified_models.add(spec)
                        models.verify_installed(spec)
                missing = models.missing_models(self._config)
        except Exception as exc:
            print(f"[voxprompt] Modellprüfung fehlgeschlagen: {exc}", flush=True)
            return False
        if not missing:
            return False
        names = ", ".join(name for name, _ in missing)
        print(f"[voxprompt] Modelle fehlen/unvollständig: {names} — lade nach", flush=True)
        self._missing_models = missing
        self._downloading = True
        self._notify(self._t("models.incomplete.title", result=result),
                     self._t("models.incomplete.msg", names=names))
        threading.Thread(target=self._download_models, daemon=True).start()
        return True

    def _download_models(self) -> None:
        """Lädt die fehlenden Modelle; bei Netzproblemen automatisch immer wieder.

        Kommt der Download nicht voran (WLAN weg, Verbindung hängt), wartet die App
        DOWNLOAD_RETRY_S und setzt dann fort; Geladenes bleibt erhalten. Gemeldet wird
        nur die erste Unterbrechung, das Menüleisten-Icon zeigt währenddessen ⏸.
        Aufgegeben wird nur bei Fehlern, die ein neuer Versuch nicht behebt.
        """
        try:
            attempt = 0
            while True:
                attempt += 1
                try:
                    models.download_models(self._missing_models, self._on_dl_progress)
                    break
                except models.PermanentDownloadError as exc:
                    print(f"[voxprompt] Modell-Download fehlgeschlagen: {exc}", flush=True)
                    self._notify(self._t("models.failed.title"), str(exc))
                    return
                except Exception as exc:
                    print(f"[voxprompt] Modell-Download unterbrochen (Versuch {attempt}): {exc}",
                          flush=True)
                    if attempt == 1:
                        self._notify(self._t("models.interrupted.title"),
                                     self._t("models.interrupted.msg"))
                    self._dl_waiting = True
                    try:
                        self._dl_retry_wait(DOWNLOAD_RETRY_S)
                    finally:
                        self._dl_waiting = False
            self._models_ready = True
            self._missing_models = []
            print("[voxprompt] Modelle geladen", flush=True)
            threading.Thread(target=self._get_laya, daemon=True).start()
            self._notify(self._t("models.ready.title"), self._t("models.ready.msg"))
        finally:
            self._downloading = False
            self._dl_progress = 0.0

    def _on_dl_progress(self, _label: str, done: int, total: int) -> None:
        self._dl_progress = (done / total) if total else 0.0

    # --- LLM-Server-Lifecycle ---

    def _start_server(self) -> None:
        try:
            result = self._server.ensure_running()
            if result == "started":
                print("[voxprompt] LLM-Server gestartet", flush=True)
            else:
                print("[voxprompt] LLM-Server bereits aktiv — übernommen", flush=True)
        except Exception as exc:
            print(f"[voxprompt] LLM-Server-Start fehlgeschlagen: {exc}", flush=True)
            self._notify(self._t("server.title"), self._t("server.failed.msg", error=exc))

    def _register_exit_hooks(self) -> None:
        """Cleanup bei Quit, Signalen (launchctl unload, kill, Ctrl-C) und Exit."""
        atexit.register(self._shutdown)
        # Der 0.2-s-Timer pumpt den Main-Thread, daher greifen Python-Signalhandler
        # auch während der Cocoa-Eventloop.
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, self._on_signal)
            except (ValueError, OSError):
                pass  # nicht im Main-Thread o. ä.

    def _on_signal(self, _signum, _frame) -> None:  # noqa: ANN001
        self._shutdown()
        rumps.quit_application()

    def _on_quit(self, _sender) -> None:  # noqa: ANN001
        self._shutdown()
        rumps.quit_application()

    def _shutdown(self) -> None:
        """Idempotenter Cleanup: Hotkey-Listener stoppen, eigenen LLM-Server beenden."""
        if self._shut_down:
            return
        self._shut_down = True
        try:
            self._listener.stop()
        except Exception:
            pass
        # Backends schließen — beim In-Process-Backend gibt das die Metal-Buffer
        # des geladenen Modells frei.
        for backend in getattr(self, "_llm_backends", []):
            try:
                backend.close()
            except Exception as exc:
                print(f"[voxprompt] Backend-Close fehlgeschlagen: {exc}", flush=True)
        if self._server is not None:
            try:
                if self._server.owned:
                    print("[voxprompt] stoppe LLM-Server (Modell wird entladen) …", flush=True)
                self._server.shutdown()
            except Exception as exc:
                print(f"[voxprompt] LLM-Server-Stop fehlgeschlagen: {exc}", flush=True)

    # --- Auto-Modus (Laya) ---

    def _get_laya(self):
        """Lädt Laya einmalig (thread-sicher). None, wenn es nicht verfügbar ist."""
        with self._laya_lock:
            if self._laya is not None or self._laya_error is not None:
                return self._laya
            laya_dir = self._laya_dir
            if not laya_dir and self._laya_repo:
                try:
                    laya_dir = models.local_path(self._laya_repo)
                except Exception:
                    # Noch nicht heruntergeladen (erster Start): kein Dauerfehler, beim
                    # nächsten Diktat bzw. nach dem Download erneut versuchen.
                    return None
            if not laya_dir:
                self._laya_error = "kein [laya] model_dir oder model_repo in config.toml"
            else:
                try:
                    from voxprompt.laya import Laya

                    t0 = time.monotonic()
                    self._laya = Laya(laya_dir, device=self._laya_device)
                    print(f"[voxprompt] Laya geladen ({time.monotonic() - t0:.1f}s)", flush=True)
                except Exception as exc:
                    self._laya_error = str(exc)
            if self._laya_error:
                print(f"[voxprompt] Laya nicht verfügbar: {self._laya_error}", flush=True)
                self._notify(self._t("laya.unavailable.title"), self._t("laya.unavailable.msg"))
            return self._laya

    def _decide_mode(
        self, text: str, language: str, app: "context.FrontApp | None"
    ) -> tuple[Mode, str, dict]:
        """Auto-Modus: Laya entscheidet zwischen Bereinigt und Prompt.

        Rückgabe: (Modus, kurze Begründung fürs Konsolen-Log, Details fürs Protokoll).
        Ohne Laya -> Bereinigt (die harmlose Wahl: ein bereinigter Text ist nie falsch,
        ein ungewollter Prompt schon).
        """
        target = context.resolve_target(app, context.browser_url)
        lang = context.detect_language(text, fallback=language)
        info = {
            "target": asdict(target),
            "language": lang,
            "threshold": self._laya_threshold,
            "app_weight": self._laya_app_weight,
            "model": os.path.basename(self._laya_dir.rstrip("/")) or self._laya_repo or None,
            "p_prompt": None,
            "decision": Mode.CLEANUP.value,
        }
        laya = self._get_laya()
        if laya is None:
            info["error"] = self._laya_error or "Laya noch nicht heruntergeladen"
            return Mode.CLEANUP, "Laya nicht verfügbar", info
        p_app = laya.p_prompt(target.category, lang, text)
        p = p_app
        if self._laya_app_weight < 1.0:
            from voxprompt.laya import UNKNOWN_APP, blend

            p_text = laya.p_prompt(UNKNOWN_APP, lang, text)
            p = blend(p_app, p_text, self._laya_app_weight)
            info.update(p_app=round(p_app, 4), p_text=round(p_text, 4))
        mode = Mode.PROMPT if p >= self._laya_threshold else Mode.CLEANUP
        info.update(p_prompt=round(p, 4), decision=mode.value)
        front = f"{app.name} ({app.bundle_id})" if app else "?"
        reason = f"p_prompt={p:.3f}, app={target.category!r} [{front}], sprache={lang}"
        if "p_text" in info:
            reason += f" (mit App {p_app:.3f}, ohne App {info['p_text']:.3f}, App-Anteil {self._laya_app_weight:.0%})"
        return mode, reason, info

    # --- Korrektur & Markierung (Daten für Laya v2 / E4B v2) ---

    def _correct_last(self) -> None:
        """Kürzel: letztes Diktat im anderen Modus neu erzeugen (Laya lag falsch)."""
        last = self._last
        if last is None:
            self._notify(self._t("correct.nothing.title"), self._t("no_dictation.msg"))
            return
        if self._processing:
            self._notify(self._t("busy.title"), self._t("busy.msg"))
            return
        self._begin_processing()
        threading.Thread(target=self._run_correction, args=(last,), daemon=True).start()

    def _run_correction(self, last: dict, in_review: bool = False) -> None:
        """in_review: aus dem Prüffenster (⌘K): Ergebnis ersetzt den Text im offenen Fenster."""
        new_mode = Mode.PROMPT if last["mode"] == Mode.CLEANUP else Mode.CLEANUP
        try:
            self._processing_phase = (
                ProcessingPhase.PROMPTING if new_mode == Mode.PROMPT else ProcessingPhase.CLEANING
            )
            t0 = time.monotonic()
            try:
                final = modes.process(
                    new_mode,
                    last["transcript"],
                    self._mode_llms.get(new_mode, self._llm),
                    language=last["language"],
                    model_override=self._mode_models.get(new_mode),
                    request_overrides=self._mode_request_overrides.get(new_mode),
                    prompt_set=self._prompt_set,
                    glossary=glossary.relevant_terms(last["transcript"], self._glossary_terms()),
                )
            except Exception as exc:
                print(f"[voxprompt] Korrektur fehlgeschlagen: {exc}", flush=True)
                self._notify(self._t("correct.failed.title"), str(exc))
                if in_review:
                    with self._review_lock:
                        self._review_replace = {"id": last["id"], "error": str(exc)}
                return
            print(f"[voxprompt] Korrektur: {last['mode'].value} -> {new_mode.value}", flush=True)
            if in_review:
                self._to_clipboard(final)   # wie bei _deliver: nie etwas verlieren
                with self._review_lock:
                    self._review_replace = {"id": last["id"], "text": final, "mode": new_mode}
            else:
                self._deliver(final, self._t("correct.done.title", label=self._mode_label(new_mode)),
                              new_mode, rec_id=last["id"])
            # Laya lag falsch: Text, App und Laya-Werte stehen im Diktat-Eintrag (ref) -> Trainingsfall
            self._dictlog.write({
                "type": "correction",
                "ref": last["id"],
                "from": last["mode"].value,
                "to": new_mode.value,
                "via": "review" if in_review else "hotkey",
                "output": final,
                "llm_s": round(time.monotonic() - t0, 2),
            })
            cur = self._last
            if cur is not None and cur.get("id") == last["id"]:  # inzwischen kein neues Diktat
                self._last = dict(cur, mode=new_mode, output=final)
        finally:
            self._processing_phase = None
            self._mark_activity()
            self._end_processing()

    def _flag_last(self) -> None:
        """Kürzel: letztes Ergebnis als schlecht markieren (für die nächste Trainingsrunde)."""
        last = self._last
        if last is None:
            self._notify(self._t("flag.nothing.title"), self._t("no_dictation.msg"))
            return
        if not self._dictlog.enabled:
            self._notify(self._t("flag.log_off.title"), self._t("flag.log_off.msg"))
            return
        self._dictlog.write({
            "type": "flag", "ref": last["id"], "mode": last["mode"].value, "output": last["output"],
        })
        print(f"[voxprompt] markiert: {last['id']}", flush=True)
        self._notify(self._t("flag.done.title"), self._t("flag.done.msg"))

    # --- Sprach-Umschaltung ---

    def _make_language_callback(self, lang: str, sender: bool = True):
        """Callback-Fabrik für Sprache-Wechsel."""
        if sender:
            return lambda _sender: self._set_language(lang)
        return lambda: self._set_language(lang)

    def _set_language(self, lang: str) -> None:
        if lang == self._language:
            return
        self._language = lang
        print(f"[voxprompt] Sprache: {lang}", flush=True)
        # Die Oberfläche folgt der Diktatsprache; die Meldung kommt schon in der neuen.
        self._notify(self._t("language.title"), self._t("language.msg"))
        # Häkchen und Menütexte werden vom Timer (Main-Thread) synchronisiert.

    def _sync_language_menu(self) -> None:
        for lang, item in self._language_items.items():
            item.state = 1 if lang == self._language else 0
        # Feste Menütexte in der aktuellen Sprache (der Update-Eintrag folgt in
        # _sync_update_item, weil sein Text auch vom Update-Status abhängt).
        for item, key in ((self._login_item, "menu.login"),
                          (self._glossary_item, "menu.glossary"),
                          (self._licenses_item, "menu.licenses"),
                          (self._quit_item, "menu.quit")):
            want = self._t(key)
            if item.title != want:
                item.title = want

    # --- Texte der Oberfläche (folgen der Diktatsprache) ---

    def _t(self, key: str, **values: object) -> str:
        return i18n.t(self._language, key, **values)

    def _mode_label(self, mode: Mode) -> str:
        return self._t(MODE_LABEL_KEYS[mode])

    # --- Login-Item (Start beim Anmelden) ---

    def _sync_login_item(self) -> None:
        """Häkchen am Login-Item-Menüpunkt an den SMAppService-Status angleichen."""
        try:
            self._login_item.state = 1 if login_item.is_enabled() else 0
        except Exception:
            self._login_item.state = 0

    def _toggle_login_item(self, _sender) -> None:  # noqa: ANN001
        if not login_item.usable():
            # Im Dev-Betrieb (kein .app-Bundle) nicht möglich.
            self._notify(self._t("login.title"), self._t("login.dev_only.msg"))
            self._sync_login_item()
            return
        try:
            want = not login_item.is_enabled()
            login_item.set_enabled(want)
            print(f"[voxprompt] Login-Item {'aktiviert' if want else 'deaktiviert'}", flush=True)
            self._notify(self._t("login.title"),
                         self._t("login.enabled" if want else "login.disabled"))
        except Exception as exc:
            print(f"[voxprompt] Login-Item-Fehler: {exc}", flush=True)
            self._notify(self._t("login.error.title"), str(exc))
        finally:
            self._sync_login_item()

    # --- Prozess-Zähler (mehrere Diktate können sich überlappen) ---

    def _begin_processing(self) -> None:
        with self._processing_lock:
            self._processing_count += 1

    def _end_processing(self) -> None:
        with self._processing_lock:
            self._processing_count = max(0, self._processing_count - 1)

    @property
    def _processing(self) -> bool:
        with self._processing_lock:
            return self._processing_count > 0

    # --- Pipeline-Callbacks (laufen auf dem Hotkey-Worker-Thread) ---

    # --- Leerlauf: Modelle entladen ---

    def _mark_activity(self) -> None:
        self._last_activity = time.monotonic()
        self._idle_unloaded = False

    def _check_idle_unload(self, _timer: "rumps.Timer") -> None:
        """Timer (Main-Thread, alle 15 s): nach der Leerlaufzeit einmal entladen."""
        if self._idle_unloaded or not self._unload_after_s:
            return
        if time.monotonic() - self._last_activity < self._unload_after_s:
            return
        if self._recorder.is_recording or self._processing:
            return
        self._idle_unloaded = True
        threading.Thread(target=self._unload_models, daemon=True).start()

    def _unload_models(self) -> list[str]:
        """Gibt Spracherkennung, In-Process-Sprachmodell und Laya frei. Rückgabe: was entladen wurde.

        Hält dabei den Processing-Lock: läuft gerade ein Diktat, wird nichts entladen,
        und ein neues Diktat wartet die paar Millisekunden ab, bis das Entladen fertig
        ist, und lädt dann neu.
        """
        with self._processing_lock:
            if self._processing_count or self._recorder.is_recording:
                return []
            freed = []
            if transcribe.unload():
                freed.append("Spracherkennung")
            # Liste statt any(): jedes Backend soll entladen werden.
            if any([b.unload() for b in self._llm_backends if hasattr(b, "unload")]):
                freed.append("Sprachmodell")
            with self._laya_lock:
                if self._laya is not None:
                    self._laya = None
                    freed.append("Laya")
            if freed:
                gc.collect()
                with contextlib.suppress(Exception):
                    import mlx.core as mx

                    mx.clear_cache()  # Metal-Buffer wirklich ans System zurückgeben
        if freed:
            minutes = self._unload_after_s / 60
            print(f"[voxprompt] {minutes:g} min ungenutzt — entladen: {', '.join(freed)}", flush=True)
        return freed

    def _start_recording(self) -> None:
        self._mark_activity()
        if not self._models_ready:
            msg = self._t("models.not_ready.loading" if self._downloading
                          else "models.not_ready.missing")
            print(f"[voxprompt] {msg} — Aufnahme verschoben", flush=True)
            self._notify(self._t("models.not_ready.title"), msg)
            return
        # Ziel-App merken, solange sie noch vorne ist (Signal für Laya).
        self._recording_app = context.frontmost_app() if self._mode == Mode.AUTO else None
        self._front_pid = _frontmost_pid()
        with self._review_lock:
            if self._review_win is not None or self._review_pending is not None:
                self._review_close = True   # neues Diktat: altes Prüffenster wie „Abbrechen“
        try:
            self._recorder.start()
            print("[voxprompt] Aufnahme läuft …", flush=True)
            if self._live_text and self._island is not False:
                self._live.start()
        except Exception as exc:
            self._notify(self._t("rec.error.title"), str(exc))
            print(f"[voxprompt] Aufnahme-Start fehlgeschlagen: {exc}", flush=True)

    def _stop_recording(self) -> None:
        edit_text, self._edit_text = self._edit_text, None
        self._begin_processing()  # Sofort UI auf Processing schalten (kein Idle-Flash)
        self._live.stop()         # vor der eigentlichen Erkennung: Parakeet nie von zwei Threads
        try:
            wav_path = self._recorder.stop()
        except Exception as exc:
            self._end_processing()  # Fehler → zurück zu Idle
            self._notify(self._t("rec.error.title"), str(exc))
            print(f"[voxprompt] Aufnahme-Stop fehlgeschlagen: {exc}", flush=True)
            return
        if not wav_path:
            self._end_processing()  # Leere Aufnahme → zurück zu Idle
            print("[voxprompt] keine Aufnahme (leer/kein Audio)", flush=True)
            return
        print(
            f"[voxprompt] WAV: {wav_path} ({self._recorder.last_duration:.1f}s)",
            flush=True,
        )
        # Modus und Sprache jetzt festhalten: schaltet der Nutzer während der
        # Verarbeitung um, soll dieses Diktat trotzdem so fertig werden, wie es
        # aufgenommen wurde (sonst liefe es plötzlich gegen ein anderes Modell).
        mode, language, target_app = self._mode, self._language, self._recording_app
        if edit_text:
            mode = Mode.EDIT
        # Transkription ist langsam -> in eigenem Thread, damit der Hotkey-Worker
        # frei bleibt und das Icon "verarbeitet" anzeigen kann.
        threading.Thread(
            target=self._process,
            args=(wav_path, mode, language, target_app),
            kwargs={"duration_s": self._recorder.last_duration, "edit_text": edit_text},
            daemon=True,
        ).start()

    # --- Bearbeiten: rechte ⌘ halten bei markiertem Text ---

    def _edit_available(self) -> bool:
        """Bearbeiten-Adapter liegt im Ordner des Prompt-Modells (Ergebnis 30 s gemerkt)."""
        now = time.monotonic()
        at, ok = self._edit_ready_at
        if now - at < 30.0:
            return ok
        ok = False
        model = self._mode_models.get(Mode.PROMPT)
        if self._models_ready and model and isinstance(self._mode_llms.get(Mode.PROMPT), InProcessLLM):
            with contextlib.suppress(Exception):
                path = os.path.join(models.local_path(model), self._edit_adapter)
                ok = os.path.isfile(os.path.join(path, "adapters.safetensors"))
        self._edit_ready_at = (now, ok)
        return ok

    def _begin_edit(self) -> None:
        """Bearbeiten-Taste lange genug gehalten (Hotkey-Worker): Markierung holen, Aufnahme starten.

        Geht es nicht, sagt eine Meldung warum (statt still nichts zu tun).
        """
        if self._recorder.is_recording or self._processing:
            return
        if not self._edit_available():
            self._notify(self._t("edit.unavailable.title"), self._t("edit.unavailable.msg"))
            return
        if not context.accessibility_trusted():
            self._notify(self._t("edit.unavailable.title"), self._t("edit.no_access.msg"))
            return
        text, why = context.selected_text(timeout=0.5)
        if not text and why != "eigene App":
            # Programme im Terminal markieren selbst und kopieren beim Loslassen (context.ClipboardWatch). In
            # Cursor/VS Code zählt zuerst ⌘C: dort kann die Zwischenablage auch etwas Älteres aus dem Editor sein.
            terminal, copied = self._terminal_selection()
            text = copied if terminal else None
            if not text:
                text = context.copy_selection()
                why += " -> ⌘C " + ("ok" if text else "leer")
            if not text or text is copied:
                text = copied
                why += " -> vom Programm im Terminal kopiert" if text else ""
        print(f"[voxprompt] Bearbeiten, Markierung: {why}" + (f" ({len(text)} Zeichen)" if text else ""),
              flush=True)
        if not text:
            self._notify(self._t("edit.no_selection.title"), self._t("edit.no_selection.msg"))
            self._island_note("island.no_selection")
            return
        self._start_edit(text)

    def _terminal_selection(self) -> tuple[bool, str | None]:
        """(reine Terminal-App?, Text, den ein Programm darin gerade beim Markieren kopiert hat, sonst None)."""
        front = context.frontmost_app()
        if front is None:
            return False, None
        terminal = context.APP_NAMES.get(front.bundle_id) == "Terminal"
        count, now = context.clipboard_count(), time.monotonic()
        self._clip_watch.tick(count, now)   # die Änderung kann jünger sein als der letzte Takt
        return terminal, context.clipboard_text() if self._clip_watch.fresh(front.bundle_id, count, now) else None

    def _to_clipboard(self, text: str) -> None:
        """Eigenes Ergebnis in die Zwischenablage; es gilt nie als Markierung."""
        output.to_clipboard(text)
        with contextlib.suppress(Exception):
            self._clip_watch.own_write(context.clipboard_count())

    def _start_edit(self, text: str) -> None:
        """Markierung geholt (Hotkey-Worker): Aufnahme der Anweisung starten."""
        if self._recorder.is_recording or self._processing:
            return
        self._edit_text = text
        self._start_recording()
        if not self._recorder.is_recording:
            self._edit_text = None

    def _stop_edit(self) -> None:
        """Bearbeiten-Taste losgelassen (Hotkey-Worker): Aufnahme beenden, Text umschreiben."""
        if self._recorder.is_recording and self._edit_text is not None:
            self._stop_recording()

    def _on_tap_recovered(self) -> None:
        """Der Event-Tap wurde reaktiviert — evtl. hängende Aufnahme aufräumen.

        Beim Timeout gehen Tastenevents verloren; fehlt das 'release', läuft die
        Aufnahme weiter. Sie wird hier normal beendet und verarbeitet, statt sie
        zu verwerfen — das Gesagte ist ja aufgezeichnet.
        """
        self._notify(self._t("hotkey.recovered.title"), self._t("hotkey.recovered.msg"))
        if self._recorder.is_recording:
            print("[voxprompt] hängende Aufnahme nach Tap-Timeout — beende sie", flush=True)
            self._stop_recording()

    def _check_stuck_recording(self) -> None:
        """Beendet eine Aufnahme, die die Maximaldauer überschreitet (Notbremse)."""
        if self._max_recording_seconds <= 0:
            return
        if self._recorder.recording_seconds <= self._max_recording_seconds:
            return
        print(
            f"[voxprompt] Aufnahme länger als {self._max_recording_seconds:.0f}s — "
            "beende sie (verlorenes Loslassen?)",
            flush=True,
        )
        self._notify(self._t("rec.auto_stopped.title"),
                     self._t("rec.auto_stopped.msg", seconds=f"{self._max_recording_seconds:.0f}"))
        # Nicht auf dem UI-Timer blockieren: stop() schreibt die WAV-Datei.
        threading.Thread(target=self._stop_recording, daemon=True).start()

    def _process(
        self,
        wav_path: str,
        mode: Mode,
        language: str,
        target_app: "context.FrontApp | None" = None,
        duration_s: float | None = None,
        edit_text: str | None = None,
    ) -> None:
        """Pipeline: VAD -> Transkription -> Halluzinations-Guard -> Laya -> Modus -> Ausgabe.

        Bearbeiten (mode EDIT, `edit_text` = markierter Text): das Transkript ist die Anweisung; statt Laya
        und Modus schreibt der Bearbeiten-Adapter den markierten Text um (_run_edit).

        Jede Stufe fängt ihre Fehler ab und meldet sie als Notification, statt die
        App abstürzen zu lassen. Die aktuelle Phase wird in _processing_phase gesetzt
        (Menüleisten-Symbol). `mode`/`language` sind beim Aufnahmestopp festgehalten
        worden. Jedes Diktat landet mit Status im Diktat-Protokoll (dictlog.py).
        """
        rec_id = dictlog.new_id()
        t_start = time.monotonic()
        timings: dict[str, float] = {}
        rec: dict = {
            "type": "dictation",
            "id": rec_id,
            "app_version": __version__,
            "status": "error",
            "duration_s": round(duration_s, 2) if duration_s else None,
            "ui_language": language,
            "target": None,
            "transcript": None,
            "laya": None,
            "mode": None,
            "llm": None,
            "output": None,
            "audio": None,
            "timings": timings,
        }
        try:
            # 1. VAD: stille/leere Aufnahme gar nicht erst transkribieren.
            self._processing_phase = ProcessingPhase.TRANSCRIBING
            if not audio.contains_speech(
                wav_path, self._vad_aggressiveness, self._min_speech_ms
            ):
                rec["status"] = "silence"
                print("[voxprompt] Stille erkannt — übersprungen", flush=True)
                self._notify(self._t("silence.title"), self._t("silence.msg"))
                self._island_note("island.no_speech")
                return
            rec["audio"] = self._dictlog.keep_audio(wav_path, rec_id)

            # 2. Transkription.
            t0 = time.monotonic()
            try:
                print("[voxprompt] transkribiere …", flush=True)
                # Parakeet aus dem eigenen Modellordner (bzw. einem lokalen Ordner), nie
                # über die Repo-ID: parakeet-mlx würde sonst in den HF-Cache laden.
                raw = transcribe.transcribe(
                    wav_path, model=models.local_path(self._asr_model),
                    terms=self._glossary_terms() if self._glossary_asr else None)
            except Exception as exc:
                rec.update(status="transcribe_error", error=str(exc))
                print(f"[voxprompt] Transkription fehlgeschlagen: {exc}", flush=True)
                if not (isinstance(exc, FileNotFoundError)
                        and self._recheck_models("result.nothing_transcribed")):
                    self._notify(self._t("transcribe.failed.title"), str(exc))
                self._island_note("island.nothing_transcribed")
                return
            timings["transcribe_s"] = round(time.monotonic() - t0, 2)
            rec["transcript"] = raw

            # 3. Halluzinations-Guard: leeres/unsicheres Transkript verwerfen.
            if not raw or transcribe.looks_like_hallucination(raw):
                rec["status"] = "hallucination"
                print(f"[voxprompt] verworfen (Halluzination/leer): {applog.text_for_log(raw)}",
                      flush=True)
                self._notify(self._t("discarded.title"), self._t("discarded.msg"))
                self._island_note("island.discarded")
                return

            # 3a. Fachwörter: fast gleich geschriebene Namen angleichen („Deepseq“ -> DeepSeek). Was nur
            # ähnlich klingt („Cloud“), entscheidet E4B mit der Liste im Systemprompt.
            terms = self._glossary_terms()
            if terms and self._glossary_fuzzy:
                fixed, changes = glossary.apply_fuzzy(raw, terms, self._glossary_threshold)
                if changes:
                    rec["glossary_changes"] = changes
                    print(f"[voxprompt] Fachwörter angeglichen: {len(changes)}", flush=True)
                    raw = fixed

            if mode == Mode.EDIT and edit_text:
                self._run_edit(rec, edit_text, raw, language, timings)
                return

            # 3b. Auto-Modus: Laya wählt Bereinigt oder Prompt (Ziel-App + Sprache + Text).
            auto_label = ""
            if mode == Mode.AUTO:
                self._processing_phase = ProcessingPhase.DECIDING
                t0 = time.monotonic()
                try:
                    mode, reason, info = self._decide_mode(raw, language, target_app)
                except Exception as exc:
                    mode, reason, info = Mode.CLEANUP, f"Fehler: {exc}", {"error": str(exc)}
                timings["decide_s"] = round(time.monotonic() - t0, 3)
                rec["target"] = info.pop("target", None)
                rec["laya"] = info
                print(f"[voxprompt] Auto -> {mode.value} ({reason})", flush=True)
                auto_label = f" ({self._mode_label(mode)})"
            rec["mode"] = mode.value

            # 4. Nachbearbeitung im aktiven Modus; LLM-Fehler -> Rohtext-Fallback.
            self._processing_phase = {
                Mode.RAW: ProcessingPhase.RAW_DONE,
                Mode.CLEANUP: ProcessingPhase.CLEANING,
                Mode.PROMPT: ProcessingPhase.PROMPTING,
            }[mode]
            model_for_mode = self._mode_models.get(mode)
            rec["llm"] = {"model": model_for_mode, "prompt_set": self._prompt_set}
            if adapter := self._mode_request_overrides.get(mode, {}).get("adapter"):
                rec["llm"]["adapter"] = adapter
            t0 = time.monotonic()
            try:
                final = modes.process(
                    mode,
                    raw,
                    self._mode_llms.get(mode, self._llm),
                    language=language,
                    model_override=model_for_mode,
                    request_overrides=self._mode_request_overrides.get(mode),
                    prompt_set=self._prompt_set,
                    glossary=glossary.relevant_terms(raw, terms),
                )
                rec["status"] = "ok"
                title = self._t("result.ready.title", auto=auto_label)
                kind = "done"
                if (
                    mode == Mode.PROMPT
                    and self._training_source_model
                    and model_for_mode == self._training_source_model
                ):
                    # Erfolgreiches Optimierer-Paar als Trainingsdatum sichern —
                    # nur wenn wirklich der trainierte prompt-tuner geantwortet hat.
                    datalog.append_pair(
                        self._training_log_path, self._training_log_label, raw, final
                    )
            except LLMError as exc:
                rec.update(status="llm_error", error=str(exc))
                print(f"[voxprompt] LLM-Fehler, nutze Rohtext: {exc}", flush=True)
                if not self._recheck_models():
                    self._notify(self._t("llm.unavailable.title"), str(exc))
                final = raw
                title = self._t("result.raw_ready.title", auto=auto_label)
                kind = "raw"
            except Exception as exc:
                rec.update(status="error", error=str(exc))
                print(f"[voxprompt] Nachbearbeitung fehlgeschlagen: {exc}", flush=True)
                self._notify(self._t("post.failed.title"), str(exc))
                self._island_note("island.error")
                return
            timings["llm_s"] = round(time.monotonic() - t0, 2)
            rec["output"] = final

            # 5. Ausgabe.
            self._deliver(final, title, mode, kind, rec_id=rec_id)
            if mode in (Mode.CLEANUP, Mode.PROMPT):
                self._last = {
                    "id": rec_id, "transcript": raw, "language": language,
                    "mode": mode, "output": final,
                }
        finally:
            timings["total_s"] = round(time.monotonic() - t_start, 2)
            self._dictlog.write(rec)
            self._processing_phase = None
            self._mark_activity()  # Leerlauf zählt ab dem Ende des Diktats
            self._end_processing()
            # Temporäre WAV wegräumen — sonst sammeln sie sich unbegrenzt in TMPDIR an.
            with contextlib.suppress(OSError):
                os.unlink(wav_path)

    def _run_edit(self, rec: dict, text: str, instruction: str, language: str,
                  timings: dict[str, float]) -> None:
        """Bearbeiten: markierten Text nach der Anweisung umschreiben und wie ein Diktat ausliefern.

        Bei einem Fehler wird nichts eingefügt (die Anweisung darf die Markierung nie ersetzen).
        """
        rec.update(mode=Mode.EDIT.value, selection=text)
        self._processing_phase = ProcessingPhase.EDITING
        model = self._mode_models.get(Mode.PROMPT)
        rec["llm"] = {"model": model, "adapter": self._edit_adapter}
        t0 = time.monotonic()
        try:
            final = modes.edit(text, instruction, self._mode_llms.get(Mode.PROMPT, self._llm),
                               language=language, model_override=model, adapter=self._edit_adapter)
        except Exception as exc:
            rec.update(status="llm_error", error=str(exc))
            print(f"[voxprompt] Bearbeiten fehlgeschlagen: {exc}", flush=True)
            self._notify(self._t("edit.failed.title"), self._t("edit.failed.msg", error=exc))
            self._island_note("island.error")
            return
        timings["llm_s"] = round(time.monotonic() - t0, 2)
        rec.update(status="ok", output=final)
        print(f"[voxprompt] Bearbeitet ({len(text)} -> {len(final)} Zeichen)", flush=True)
        self._deliver(final, self._t("edit.ready.title"), Mode.EDIT, rec_id=rec["id"])

    def _deliver(self, text: str, title: str, mode: Mode, kind: str = "done",
                 rec_id: str | None = None) -> None:
        """Text in die Zwischenablage; optional Prüffenster oder Auto-Paste; Notification.

        kind: "done" (Haken an der Notch) oder "raw" (Rohtext, LLM ausgefallen).
        """
        self._to_clipboard(text)  # auch mit Prüffenster: so geht nie etwas verloren
        print(f"[voxprompt] Ergebnis ({mode.value}) in Zwischenablage: {applog.text_for_log(text)}",
              flush=True)
        if self._review:
            with self._review_lock:
                self._review_pending = {"text": text, "title": title, "mode": mode, "kind": kind,
                                        "id": rec_id, "pid": self._front_pid}
                self._review_close = False
            return
        self._island_model.result(
            kind, time.monotonic(),
            self._t("island.raw_ready" if kind == "raw" else "island.ready"), "⌘V",
        )
        if self._auto_paste:
            try:
                output.paste()
                self._island_model.pasted(time.monotonic())
                print("[voxprompt] auto-paste ausgeführt", flush=True)
            except Exception as exc:
                print(f"[voxprompt] Auto-Paste fehlgeschlagen: {exc}", flush=True)
                self._notify(self._t("autopaste.failed.title"),
                             self._t("autopaste.failed.msg", error=exc))
        preview = text if len(text) <= 80 else text[:77] + "…"
        self._notify(title, preview)

    # --- Prüffenster (Main-Thread, aus _refresh_ui) ---

    def _service_review(self) -> None:
        with self._review_lock:
            close, self._review_close = self._review_close, False
            pending, self._review_pending = self._review_pending, None
            replace, self._review_replace = self._review_replace, None
        if replace is not None:
            self._apply_review_replace(replace)
        if (close or pending) and self._review_win is not None:
            self._review_win.close()   # ruft _review_done(None, []) auf
        if pending is None or close:
            if pending is not None:    # während der Aufnahme fertig geworden: wie bisher ⌘V
                self._show_ready(pending)
            return
        try:
            from voxprompt import review_window

            orig = pending["text"]
            can_switch = bool(pending.get("id")) and pending["mode"] in (Mode.PROMPT, Mode.CLEANUP)
            win = review_window.ReviewWindow(
                orig,
                header=self._t("review.header", mode=self._mode_label(pending["mode"])),
                hint=self._t("review.hint"),
                suggest_label=self._t("review.suggest"),
                on_done=self._review_done,
                # Vorschläge immer gegen das aktuelle Ergebnis (nach ⌘K das neue)
                suggest=lambda t: glossary.suggest_terms(
                    (self._review_info or {}).get("text", orig), t, self._glossary_terms()),
                switch_label=self._review_switch_label(pending["mode"]) if can_switch else "",
                on_switch=self._review_switch if can_switch else None,
            )
            self._review_info = pending
            self._review_win = win
            win.show()
        except Exception as exc:  # Fenster geht nicht: wie bisher, Text liegt in der Zwischenablage
            print(f"[voxprompt] Prüffenster nicht verfügbar: {exc}", flush=True)
            self._review_win = None
            self._show_ready(pending)

    def _review_switch_label(self, mode: Mode) -> str:
        other = Mode.PROMPT if mode == Mode.CLEANUP else Mode.CLEANUP
        return self._t("review.switch.prompt" if other == Mode.PROMPT else "review.switch.cleanup")

    def _review_switch(self) -> None:
        """⌘K im Prüffenster (Main-Thread): Diktat im anderen Modus neu erzeugen."""
        info, win, last = self._review_info, self._review_win, self._last
        if info is None or win is None or last is None or last.get("id") != info.get("id"):
            return   # Fenster gehört nicht (mehr) zum letzten Diktat
        if self._processing:
            self._notify(self._t("busy.title"), self._t("busy.msg"))
            return
        other = Mode.PROMPT if info["mode"] == Mode.CLEANUP else Mode.CLEANUP
        win.set_busy(self._t("review.switching.prompt" if other == Mode.PROMPT else "review.switching.cleanup"))
        self._begin_processing()
        threading.Thread(target=self._run_correction, args=(dict(last, mode=info["mode"]), True),
                         daemon=True).start()

    def _apply_review_replace(self, rep: dict) -> None:
        info, win = self._review_info, self._review_win
        if info is None or win is None or info.get("id") != rep["id"]:
            return   # Fenster inzwischen zu: Ergebnis liegt in der Zwischenablage
        if "error" in rep:
            win.set_idle(self._t("review.header", mode=self._mode_label(info["mode"])))
            return
        self._review_info = dict(info, text=rep["text"], mode=rep["mode"])
        win.replace(rep["text"], self._t("review.header", mode=self._mode_label(rep["mode"])),
                    self._review_switch_label(rep["mode"]))

    def _show_ready(self, info: dict) -> None:
        """Hinweis „Text bereit · ⌘V“ an der Notch (Text liegt schon in der Zwischenablage)."""
        self._island_model.result(
            info["kind"], time.monotonic(),
            self._t("island.raw_ready" if info["kind"] == "raw" else "island.ready"), "⌘V")

    def _review_done(self, text: str | None, terms: list[str]) -> None:
        """Prüffenster geschlossen: text = übernommene Fassung, None = abgebrochen."""
        info, self._review_info, self._review_win = self._review_info, None, None
        if info is None:
            return
        _refocus(info.get("pid"))
        if not text:
            self._show_ready(info)   # ursprüngliches Ergebnis liegt in der Zwischenablage
            return
        orig = info["text"]
        self._to_clipboard(text)
        added: list[str] = []
        if terms:
            try:
                added = glossary.add_terms(self._glossary_file, terms)
                if added:
                    print(f"[voxprompt] Fachwörter gelernt: {len(added)}", flush=True)
            except OSError as exc:
                self._notify(self._t("menu.glossary"), str(exc))
        if info.get("id"):
            self._dictlog.write({
                "type": "review", "ref": info["id"], "mode": info["mode"].value,
                "changed": text != orig, "output": orig, "edited": text, "glossary_added": added,
            })
            last = self._last
            if last is not None and last.get("id") == info["id"]:
                self._last = dict(last, output=text)
        self._island_model.result(info["kind"], time.monotonic(), self._t("island.ready"), "⌘V")

        def paste_later() -> None:
            time.sleep(0.15)   # Fenster weg, Fokus zurück
            try:
                output.paste()
                self._island_model.pasted(time.monotonic())
            except Exception as exc:
                print(f"[voxprompt] Einfügen fehlgeschlagen: {exc}", flush=True)

        threading.Thread(target=paste_later, daemon=True).start()

    def _island_note(self, key: str) -> None:
        """Kurzer Hinweis an der Notch, wenn ein Diktat nichts ergeben hat (i18n-Schlüssel)."""
        self._island_model.result("nothing", time.monotonic(), self._t(key))

    def _on_paste_key(self) -> None:
        """⌘V wurde gedrückt (Hotkey-Worker-Thread): Hinweis an der Notch ausblenden."""
        self._island_model.pasted(time.monotonic())

    def _render_island(self) -> None:
        """Notch-Anzeige nachführen (Main-Thread, aus _refresh_ui)."""
        if self._island is False:
            return
        if self._island is None:
            if time.monotonic() < self._island_retry_at:
                return
            try:
                self._island = notch.NotchIsland(self._icons)
            except Exception as exc:  # Anzeige ist Zugabe: nie die App mitreißen
                self._island_failed("nicht verfügbar", exc)
                return
        phase = self._processing_phase
        state = self._island_model.state(
            time.monotonic(),
            recording=self._recorder.is_recording,
            rec_seconds=self._recorder.recording_seconds,
            rec_title=self._t("island.recording_edit" if self._edit_text is not None
                              else "island.recording"),
            phase=phase.value if phase else ("transcribing" if self._processing else None),
            live_text=self._live.text if self._recorder.is_recording else "",
        )
        try:
            self._island.render(state)
        except Exception as exc:
            self._island_failed("Fehler beim Zeichnen", exc)
            return
        self._island_failures = 0
        self._check_island(state)

    def _rebuild_island(self, reason: str) -> None:
        """Fenster verwerfen; der nächste UI-Tick baut ein neues auf."""
        print(f"[voxprompt] Notch-Anzeige neu aufgebaut: {reason}", flush=True)
        old, self._island = self._island, None
        with contextlib.suppress(Exception):
            old.close()
        self._island_retry_at = 0.0
        self._island_shown_at = None
        self._island_last_rebuild = time.monotonic()

    def _check_island(self, state) -> None:  # noqa: ANN001
        """Nach Aufwachen/Bildschirmwechsel neu aufbauen; kurz nach dem Einblenden prüfen,
        ob das Fenster wirklich zu sehen ist (sonst neu aufbauen und ins Log schreiben)."""
        island = self._island
        if getattr(island, "needs_rebuild", False):
            if state.kind == "hidden":  # nicht mitten in einer Anzeige
                self._rebuild_island("Aufwachen oder Bildschirmwechsel")
            return
        now = time.monotonic()
        if state.kind == "hidden":
            self._island_shown_at, self._island_checked = None, False
            return
        if self._island_shown_at is None:
            self._island_shown_at = now
        if self._island_checked or now - self._island_shown_at < ISLAND_CHECK_AFTER_S:
            return
        self._island_checked = True
        check = getattr(island, "check", None)
        if check is None:
            return
        ok, info = check()
        if ok and not info:
            return
        front = ""
        with contextlib.suppress(Exception):
            import AppKit

            app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            front = f" vorne={app.localizedName()}"
        if ok:  # nur als verdeckt gemeldet: festhalten, nicht neu bauen
            print(f"[voxprompt] Notch-Anzeige evtl. verdeckt ({info}{front})", flush=True)
        elif now - self._island_last_rebuild >= ISLAND_REBUILD_MIN_S:
            self._rebuild_island(f"nicht auf dem aktuellen Bereich ({info}{front})")
        else:
            print(f"[voxprompt] Notch-Anzeige nicht auf dem aktuellen Bereich ({info}{front}), "
                  "kürzlich schon neu aufgebaut", flush=True)

    def _island_failed(self, what: str, exc: Exception) -> None:
        """Notch-Fehler: altes Fenster weg, nach einer Pause neu aufbauen; bei Dauerfehler aus."""
        import traceback

        old, self._island = self._island, None
        if old not in (None, False):
            with contextlib.suppress(Exception):
                old.close()
        self._island_failures += 1
        print(f"[voxprompt] Notch-Anzeige {what} ({self._island_failures}/{ISLAND_MAX_FAILURES}): "
              f"{exc!r}", flush=True)
        traceback.print_exception(exc)
        if self._island_failures >= ISLAND_MAX_FAILURES:
            print("[voxprompt] Notch-Anzeige bis zum Neustart abgeschaltet", flush=True)
            self._island = False
        else:
            self._island_retry_at = time.monotonic() + ISLAND_RETRY_S

    # --- Update-Hinweis (Option 1: melden, kein Self-Update) ---

    def _start_update_check(self, notify_if_current: bool) -> None:
        """Startet einen Update-Check im Hintergrund (mehrfach-aufruf-sicher)."""
        if self._update_checking or not self._update_enabled:
            return
        self._update_checking = True
        threading.Thread(
            target=self._check_updates, args=(notify_if_current,), daemon=True
        ).start()

    def _check_updates(self, notify_if_current: bool) -> None:
        """Fragt die Update-Quelle ab; bei neuerer Version -> Notification + Menü-Hinweis."""
        try:
            result = updates.check(self._update_repo, feed_url=self._update_feed)
            info = result.info
            print(f"[voxprompt] Update-Prüfung: {result.status} {result.detail}".rstrip(), flush=True)
            if info is not None:
                self._pending_update = info
                print(f"[voxprompt] Update verfügbar: {info.version} ({info.url})", flush=True)
                # Gekaufte App: herunterladen. Selbst gebaut: neu bauen.
                if info.kind == "source":
                    self._notify(self._t("update.source.title"),
                                 self._t("update.source.msg", version=info.version))
                else:
                    self._notify(self._t("update.available.title"),
                                 self._t("update.available.msg", version=info.version))
            elif notify_if_current:
                # Ehrlich melden, statt bei jedem Problem "ist aktuell" zu sagen.
                if result.status == "current":
                    title, msg = "update.current.title", "update.current.msg"
                elif result.status == "no_release":
                    title, msg = "update.no_release.title", "update.no_release.msg"
                elif result.status == "offline":
                    title, msg = "update.failed.title", "update.offline.msg"
                else:
                    title, msg = "update.failed.title", "update.error.msg"
                self._notify(self._t(title),
                             self._t(msg, version=__version__, detail=result.detail))
        except Exception as exc:  # updates.* wirft eigentlich nie
            print(f"[voxprompt] Update-Check fehlgeschlagen: {exc}", flush=True)
        finally:
            self._update_checking = False

    def _on_update_menu(self, _sender) -> None:  # noqa: ANN001
        """Menü-Klick: bei bekanntem Update Download bzw. Code-Stand öffnen, sonst prüfen."""
        if self._pending_update is not None:
            webbrowser.open(self._pending_update.url)
            return
        self._notify(self._t("update.searching.title"), self._t("update.searching.msg"))
        self._start_update_check(notify_if_current=True)

    def _sync_update_item(self) -> None:
        """Menü-Titel an den Update-Status angleichen (läuft auf dem Main-Thread)."""
        if self._update_item is None:
            return
        if self._pending_update is not None:
            key = ("menu.update_source" if self._pending_update.kind == "source"
                   else "menu.update_available")
            want = self._t(key, version=self._pending_update.version)
        else:
            want = self._t("menu.updates")
        if self._update_item.title != want:
            self._update_item.title = want
        # Periodischer Re-Check (nur wenn Intervall gesetzt und kein Update offen).
        if (
            self._update_interval > 0
            and self._pending_update is None
            and not self._update_checking
            and time.monotonic() - self._last_update_check >= self._update_interval
        ):
            self._last_update_check = time.monotonic()
            self._start_update_check(notify_if_current=False)

    # --- UI ---

    def _refresh_ui(self, _timer: "rumps.Timer") -> None:
        idle = not self._downloading and not self._recorder.is_recording and not self._processing
        with contextlib.suppress(Exception):   # nur der Zähler, nie der Inhalt
            self._clip_watch.tick(context.clipboard_count(), time.monotonic())

        # Icon bestimmen: bereit (Mikrofon), Aufnahme (Pegelbalken), Verarbeitung
        # (Denkwolke, für alle Phasen gleich). Nur der seltene Download zeigt Text.
        if self._downloading:
            desired = f"{DL_TITLE}{int(self._dl_progress * 100)}%"
            if self._dl_waiting:
                desired += " ⏸"
            want_icon = None
        else:
            state = (
                "recording" if self._recorder.is_recording
                else "thinking" if self._processing
                else "idle"
            )
            want_icon = self._icons[state]
            desired = "" if want_icon else FALLBACK_TITLES[state]

        # UI aktualisieren wenn nötig.
        if self.title != desired or self.icon != want_icon:
            self.icon = want_icon
            self.title = desired

        self._service_review()
        self._render_island()
        self._sync_language_menu()
        self._sync_update_item()
        self._drain_notifications()
        self._check_stuck_recording()
        # Login-Item-Status seltener prüfen (SMAppService-Aufruf), ~alle 2.4 s.
        self._tick = getattr(self, "_tick", 0) + 1
        if self._tick % 12 == 0:
            self._sync_login_item()

    def _notify(self, title: str, message: str) -> None:
        """Reiht eine Menüleisten-Notification ein (zugestellt auf dem Main-Thread).

        rumps.notification ist ein Cocoa-Aufruf und wird aus Hotkey- und
        Pipeline-Threads gerufen — direkt von dort aufgerufen kann er blockieren
        oder abstürzen. Der 0.2-s-Timer stellt sie auf dem Main-Thread zu.
        """
        self._notifications.put((title, message))

    def _drain_notifications(self) -> None:
        """Stellt eingereihte Notifications zu (läuft auf dem Main-Thread)."""
        while True:
            try:
                title, message = self._notifications.get_nowait()
            except queue.Empty:
                return
            try:
                rumps.notification("voxprompt", title, message)
            except Exception:
                # Dev-Betrieb ohne App-Bundle: Notifications sind dort nicht möglich.
                print(f"[voxprompt] ({title}) {message}", flush=True)


def _frontmost_pid() -> int | None:
    try:
        from AppKit import NSWorkspace

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return int(app.processIdentifier()) if app is not None else None
    except Exception:
        return None


def _refocus(pid: int | None) -> None:
    """Hat sich die App doch nach vorn geschoben, die vorige wieder aktivieren (fürs Einfügen)."""
    try:
        from AppKit import NSApp, NSRunningApplication

        if pid is None or not NSApp.isActive():
            return
        other = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if other is not None:
            other.activateWithOptions_(0)
    except Exception:
        pass


def main() -> None:
    """Konsolen-/Skript-Einstiegspunkt (`uv run voxprompt`)."""
    if applog.in_bundle():
        applog.setup()  # gebaute App: Meldungen nach ~/Library/Logs/voxprompt.log
    VoxPromptApp().run()


if __name__ == "__main__":
    main()
