"""Einstiegspunkt: rumps-Menüleisten-App und zentraler Status (Modus, Aufnahme).

Verdrahtet in späteren Schritten die gesamte Pipeline:
Hotkey (hotkeys) -> Aufnahme (audio) -> Transkription (transcribe)
-> Modus-Dispatch (modes) -> Ausgabe (output).

Schritt 6 (aktuell): alle drei Modi sind aktiv und umschaltbar — über das
Menüleisten-Menü (aktueller Modus mit Häkchen) und über getrennte Hotkeys aus der
Config (Default ⌘⇧1/2/3). Der gewählte Modus wird im App-State gehalten; die
nächste Aufnahme läuft im aktiven Modus. Modus 3 ("Prompt-optimiert") baut aus
einem Gedanken-Dump einen Prompt, beantwortet ihn aber nicht (siehe prompt_builder.md).
"""

from __future__ import annotations

import atexit
import contextlib
import gc
import os
import queue
import signal
import threading
import time
import tomllib
import webbrowser
from pathlib import Path

import rumps

from voxprompt import __version__, audio, context, datalog, login_item, models, modes, output, transcribe, updates
from voxprompt.audio import Recorder
from voxprompt.hotkeys import HotkeyListener
from voxprompt.llm import LLMError, create_llm
from voxprompt.modes import Mode, ProcessingPhase
from voxprompt.server import LLMServerManager, build_command

IDLE_TITLE = "🎙"
REC_TITLE = "🔴"
BUSY_TITLE = "💭"
DL_TITLE = "⬇"  # mit Prozent während des Modell-Downloads

DEFAULT_WHISPER_MODEL = "mlx-community/whisper-large-v3-mlx"
DEFAULT_LANGUAGE = "de"

# Notbremse gegen hängende Aufnahmen: geht das 'release'-Event verloren (macOS hat
# den Event-Tap deaktiviert, Tastendruck von einer anderen App geschluckt), liefe die
# Aufnahme sonst unbegrenzt weiter — rotes Icon, nichts wird verarbeitet.
DEFAULT_MAX_RECORDING_SECONDS = 120.0

# Menü-Beschriftung + Reihenfolge der Sprachen.
LANGUAGE_LABELS: dict[str, str] = {"de": "DE", "en": "EN"}
# Config-Schlüssel für die Direkt-Hotkeys je Sprache.
LANGUAGE_HOTKEY_KEYS = ("lang_de", "lang_en")

# Menü-Beschriftung + Reihenfolge der Modi.
MODE_LABELS: dict[Mode, str] = {
    Mode.AUTO: "Auto",
    Mode.RAW: "Roh",
    Mode.CLEANUP: "Bereinigt",
    Mode.PROMPT: "Prompt",
}
# Config-Schlüssel für die Direkt-Hotkeys je Modus.
MODE_HOTKEY_KEYS: dict[Mode, str] = {
    Mode.AUTO: "mode_auto",
    Mode.RAW: "mode_raw",
    Mode.CLEANUP: "mode_cleanup",
    Mode.PROMPT: "mode_prompt",
}


def _resource_dir() -> Path | None:
    """Resources-Verzeichnis im py2app-Bundle (setzt RESOURCEPATH), sonst None."""
    res = os.environ.get("RESOURCEPATH")
    return Path(res) if res else None


def _load_config() -> dict:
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


def _menubar_icon_path() -> str | None:
    """Pfad zum Menüleisten-Template-Icon, falls vorhanden (sonst Emoji-Fallback)."""
    candidates = []
    if (res := _resource_dir()) is not None:
        candidates.append(res / "assets" / "menubar_template.png")
    candidates += [
        Path.cwd() / "assets" / "menubar_template.png",
        Path(__file__).resolve().parents[2] / "assets" / "menubar_template.png",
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
        icon_path = _menubar_icon_path()
        self._idle_title = "" if icon_path else IDLE_TITLE
        self._icon_path = icon_path  # für dynamischen Wechsel in _refresh_ui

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
        hotkeys = config.get("hotkeys", {})
        transcription = config.get("transcription", {})
        audio_cfg = config.get("audio", {})
        output_cfg = config.get("output", {})
        llm_cfg = config.get("llm", {})
        updates_cfg = config.get("updates", {})

        self._whisper_model = transcription.get("whisper_model", DEFAULT_WHISPER_MODEL)
        self._language = transcription.get("primary_language", DEFAULT_LANGUAGE)
        self._vad_aggressiveness = audio_cfg.get("vad_aggressiveness", 2)
        self._min_speech_ms = audio_cfg.get("min_speech_ms", 200)
        self._max_recording_seconds = float(
            audio_cfg.get("max_recording_seconds", DEFAULT_MAX_RECORDING_SECONDS)
        )
        self._auto_paste = bool(output_cfg.get("auto_paste", False))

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

        # Satz der System-Prompts: "default" (prompts/cleanup*.md, prompt_builder.md)
        # oder "e4b" (Trainings-Prompts des Gemma-E4B-Finetunes, siehe modes.py).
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

        # Update-Hinweis (Option 1): GitHub-Release gegen __version__ prüfen und im
        # Menü melden — kein Self-Update, der Nutzer lädt das DMG selbst. Leeres
        # repo = Feature aus (kein Menüpunkt). check_interval_hours=0 = nur beim
        # Start und manuell.
        self._update_repo = updates_cfg.get("repo", "")
        self._check_updates_on_start = bool(updates_cfg.get("check_on_start", True))
        self._update_interval = float(updates_cfg.get("check_interval_hours", 24)) * 3600.0
        self._pending_update: updates.UpdateInfo | None = None
        self._update_checking = False
        self._last_update_check = time.monotonic()

        self._mode = self._parse_mode(config.get("modes", {}).get("default_mode", "cleanup"))

        # Auto-Modus: Laya (MLX) entscheidet pro Diktat zwischen Bereinigt und Prompt.
        # Geladen wird erst bei Bedarf (bzw. vorab im Hintergrund, wenn Auto aktiv ist).
        laya_cfg = config.get("laya", {})
        self._laya_dir = os.path.expanduser(laya_cfg.get("model_dir", ""))
        self._laya_threshold = float(laya_cfg.get("threshold", 0.5))
        self._laya_device = laya_cfg.get("device", "cpu")
        self._laya = None
        self._laya_error: str | None = None
        self._laya_lock = threading.Lock()
        # Vordergrund-App beim Aufnahmestart (Ziel des Diktats, Signal für Laya).
        self._recording_app: context.FrontApp | None = None

        # Leerlauf: nach N Minuten ohne Diktat Whisper, Sprachmodell und Laya entladen
        # (RAM/Metal-Speicher zurück ans System); das nächste Diktat lädt sie neu.
        # 0 = nie entladen.
        mem_cfg = config.get("memory", {})
        self._unload_after_s = max(0.0, float(mem_cfg.get("unload_after_minutes", 5))) * 60
        self._last_activity = time.monotonic()
        self._idle_unloaded = False
        self._idle_timer = rumps.Timer(self._check_idle_unload, 15)

        # Whisper-Loader cachen, damit das Modell über Aufrufe im Speicher bleibt.
        models.install_session_caches()
        self._missing_models = models.missing_models(config)
        self._models_ready = not self._missing_models
        self._downloading = False
        self._dl_progress = 0.0  # 0..1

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

        # Menü: Sprache-Item (DE/EN), drei Modi (aktueller mit Häkchen), Login-Item-Schalter, Quit.
        self._language_items: dict[str, rumps.MenuItem] = {
            lang: rumps.MenuItem(LANGUAGE_LABELS[lang], callback=self._make_language_callback(lang))
            for lang in LANGUAGE_LABELS
        }
        self._mode_items: dict[Mode, rumps.MenuItem] = {
            mode: rumps.MenuItem(MODE_LABELS[mode], callback=self._make_mode_callback(mode))
            for mode in MODE_LABELS
        }
        self._login_item = rumps.MenuItem(
            "Beim Anmelden starten", callback=self._toggle_login_item
        )
        # Update-Menüpunkt nur, wenn ein Repo konfiguriert ist. Titel/Callback
        # wechseln je nach Zustand (siehe _sync_update_item / _on_update_menu).
        self._update_item = (
            rumps.MenuItem("Auf Updates prüfen …", callback=self._on_update_menu)
            if self._update_repo
            else None
        )
        menu = [self._language_items[l] for l in LANGUAGE_LABELS] + [None]
        menu += [self._mode_items[m] for m in MODE_LABELS] + [None]
        if self._update_item is not None:
            menu.append(self._update_item)
        menu += [self._login_item, None, rumps.MenuItem("Quit", callback=self._on_quit)]
        self.menu = menu
        self._sync_mode_menu()
        self._sync_login_item()

        # Direkt-Hotkeys je Sprache und Modus (z. B. ⌘⌥D/E + ⌘⇧1/2/3) -> Umschaltung.
        # Laufen im SELBEN Listener wie Push-to-Talk (zwei pynput-Listener crashen auf macOS).
        combos = {
            spec: self._make_mode_callback(mode, sender=False)
            for mode in MODE_HOTKEY_KEYS
            if (spec := hotkeys.get(MODE_HOTKEY_KEYS[mode]))
        }
        # Sprach-Hotkeys nicht als Combos (kein Moduswechsel), sondern direkt.
        combos.update({
            spec: self._make_language_callback(lang, sender=False)
            for lang in LANGUAGE_HOTKEY_KEYS
            if (spec := hotkeys.get(lang))
        })

        self._recorder = Recorder()
        # Zähler statt Flag: bei zwei kurz aufeinanderfolgenden Diktaten würde der
        # zuerst fertige Worker sonst das Icon auf "idle" zurücksetzen, obwohl der
        # zweite noch läuft.
        self._processing_count = 0
        self._processing_lock = threading.Lock()
        self._processing_phase: ProcessingPhase | None = None  # Phase der Nachbearbeitungspipeline
        # Notifications sind Cocoa-Aufrufe: aus Worker-Threads einreihen und vom
        # Timer auf dem Main-Thread zustellen.
        self._notifications: queue.SimpleQueue = queue.SimpleQueue()
        self._listener = HotkeyListener(
            push_to_talk=hotkeys.get("push_to_talk", "<alt_r>"),
            on_press=self._start_recording,
            on_release=self._stop_recording,
            mode=hotkeys.get("push_to_talk_mode", "hold"),
            combos=combos,
            on_tap_recovered=self._on_tap_recovered,
        )

        # Icon-/Menü-Status main-thread-sicher aktualisieren: die Hotkey-Callbacks
        # laufen im pynput-Thread, UI-Updates müssen aber auf den Main-Thread.
        self._status_timer = rumps.Timer(self._refresh_ui, 0.2)

    @staticmethod
    def _parse_mode(value: str) -> Mode:
        try:
            return Mode(value)
        except ValueError:
            print(f"[voxprompt] unbekannter Modus {value!r} — nutze 'cleanup'", flush=True)
            return Mode.CLEANUP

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
        if self._update_repo and self._check_updates_on_start:
            self._start_update_check(notify_if_current=False)
        # Laya vorladen, damit das erste Auto-Diktat nicht auf das Laden wartet.
        if self._mode == Mode.AUTO:
            threading.Thread(target=self._get_laya, daemon=True).start()
        if self._unload_after_s:
            self._idle_timer.start()
        self._register_exit_hooks()
        super().run()

    # --- First-Run: Modelle laden ---

    def _first_run_check(self, timer: "rumps.Timer") -> None:
        timer.stop()  # nur einmal
        names = ", ".join(name for name, _ in self._missing_models)
        rumps.alert(
            title="voxprompt – Modelle werden geladen",
            message=(
                f"Beim ersten Start lädt voxprompt die benötigten Modelle "
                f"({names}, mehrere GB) von Hugging Face. Das dauert einmalig ein paar "
                f"Minuten; der Fortschritt erscheint im Menüleisten-Icon (⬇ %). "
                f"Danach kannst du normal diktieren."
            ),
            ok="Jetzt laden",
        )
        self._downloading = True
        threading.Thread(target=self._download_models, daemon=True).start()

    def _download_models(self) -> None:
        try:
            models.download_models(self._missing_models, self._on_dl_progress)
            self._models_ready = True
            self._missing_models = []
            print("[voxprompt] Modelle geladen", flush=True)
            self._notify("Modelle bereit", "Du kannst jetzt diktieren.")
        except Exception as exc:
            print(f"[voxprompt] Modell-Download fehlgeschlagen: {exc}", flush=True)
            self._notify("Modell-Download fehlgeschlagen", str(exc))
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
            self._notify("LLM-Server", f"Start fehlgeschlagen: {exc}")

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

    # --- Modus-Umschaltung ---

    def _make_mode_callback(self, mode: Mode, sender: bool = True):
        """Callback-Fabrik: Menü-Callbacks bekommen einen sender-Arg, Hotkeys nicht."""
        if sender:
            return lambda _sender: self._set_mode(mode)
        return lambda: self._set_mode(mode)

    def _set_mode(self, mode: Mode) -> None:
        if mode == self._mode:
            return
        self._mode = mode
        print(f"[voxprompt] Modus: {mode.value}", flush=True)
        self._notify("Modus", MODE_LABELS[mode])
        if mode == Mode.AUTO and self._laya is None:
            threading.Thread(target=self._get_laya, daemon=True).start()
        # Häkchen wird vom Timer (Main-Thread) synchronisiert.

    # --- Auto-Modus (Laya) ---

    def _get_laya(self):
        """Lädt Laya einmalig (thread-sicher). None, wenn es nicht verfügbar ist."""
        with self._laya_lock:
            if self._laya is not None or self._laya_error is not None:
                return self._laya
            if not self._laya_dir:
                self._laya_error = "kein [laya] model_dir in config.toml"
            else:
                try:
                    from voxprompt.laya import Laya

                    t0 = time.monotonic()
                    self._laya = Laya(self._laya_dir, device=self._laya_device)
                    print(f"[voxprompt] Laya geladen ({time.monotonic() - t0:.1f}s)", flush=True)
                except Exception as exc:
                    self._laya_error = str(exc)
            if self._laya_error:
                print(f"[voxprompt] Laya nicht verfügbar: {self._laya_error}", flush=True)
                self._notify("Auto-Modus: Laya nicht verfügbar", "Diktate werden nur bereinigt.")
            return self._laya

    def _decide_mode(self, text: str, language: str, app: "context.FrontApp | None") -> tuple[Mode, str]:
        """Auto-Modus: Laya entscheidet zwischen Bereinigt und Prompt.

        Rückgabe: (Modus, kurze Begründung fürs Log). Ohne Laya -> Bereinigt (die
        harmlose Wahl: ein bereinigter Text ist nie falsch, ein ungewollter Prompt schon).
        """
        laya = self._get_laya()
        if laya is None:
            return Mode.CLEANUP, "Laya nicht verfügbar"
        app_name = context.laya_app_name(app)
        lang = context.detect_language(text, fallback=language)
        p = laya.p_prompt(app_name, lang, text)
        mode = Mode.PROMPT if p >= self._laya_threshold else Mode.CLEANUP
        front = f"{app.name} ({app.bundle_id})" if app else "?"
        reason = f"p_prompt={p:.3f}, app={app_name!r} [{front}], sprache={lang}"
        return mode, reason

    def _sync_mode_menu(self) -> None:
        for mode, item in self._mode_items.items():
            item.state = 1 if mode == self._mode else 0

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
        self._notify("Sprache", LANGUAGE_LABELS[lang])
        # Häkchen wird vom Timer (Main-Thread) synchronisiert.

    def _sync_language_menu(self) -> None:
        for lang, item in self._language_items.items():
            item.state = 1 if lang == self._language else 0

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
            self._notify(
                "Start beim Anmelden",
                "Funktioniert nur in der installierten voxprompt.app.",
            )
            self._sync_login_item()
            return
        try:
            want = not login_item.is_enabled()
            login_item.set_enabled(want)
            print(f"[voxprompt] Login-Item {'aktiviert' if want else 'deaktiviert'}", flush=True)
            self._notify(
                "Start beim Anmelden",
                "aktiviert" if want else "deaktiviert",
            )
        except Exception as exc:
            print(f"[voxprompt] Login-Item-Fehler: {exc}", flush=True)
            self._notify("Start beim Anmelden – Fehler", str(exc))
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
        """Gibt Whisper, In-Process-Sprachmodell und Laya frei. Rückgabe: was entladen wurde.

        Hält dabei den Processing-Lock: läuft gerade ein Diktat, wird nichts entladen,
        und ein neues Diktat wartet die paar Millisekunden ab, bis das Entladen fertig
        ist, und lädt dann neu.
        """
        with self._processing_lock:
            if self._processing_count or self._recorder.is_recording:
                return []
            freed = []
            if transcribe.unload():
                freed.append("Whisper")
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
            msg = "Modelle werden noch geladen …" if self._downloading else "Modelle nicht bereit"
            print(f"[voxprompt] {msg} — Aufnahme verschoben", flush=True)
            self._notify("Noch nicht bereit", msg)
            return
        # Ziel-App merken, solange sie noch vorne ist (nur für den Auto-Modus).
        self._recording_app = context.frontmost_app() if self._mode == Mode.AUTO else None
        try:
            self._recorder.start()
            print("[voxprompt] Aufnahme läuft …", flush=True)
        except Exception as exc:
            self._notify("Aufnahme-Fehler", str(exc))
            print(f"[voxprompt] Aufnahme-Start fehlgeschlagen: {exc}", flush=True)

    def _stop_recording(self) -> None:
        self._begin_processing()  # Sofort UI auf Processing schalten (kein Idle-Flash)
        try:
            wav_path = self._recorder.stop()
        except Exception as exc:
            self._end_processing()  # Fehler → zurück zu Idle
            self._notify("Aufnahme-Fehler", str(exc))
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
        # Transkription ist langsam -> in eigenem Thread, damit der Hotkey-Worker
        # frei bleibt und das Icon "verarbeitet" anzeigen kann.
        threading.Thread(
            target=self._process, args=(wav_path, mode, language, target_app), daemon=True
        ).start()

    def _on_tap_recovered(self) -> None:
        """Der Event-Tap wurde reaktiviert — evtl. hängende Aufnahme aufräumen.

        Beim Timeout gehen Tastenevents verloren; fehlt das 'release', läuft die
        Aufnahme weiter. Sie wird hier normal beendet und verarbeitet, statt sie
        zu verwerfen — das Gesagte ist ja aufgezeichnet.
        """
        self._notify("Hotkey wiederhergestellt", "macOS hatte die Tastenerkennung deaktiviert.")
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
        self._notify(
            "Aufnahme automatisch beendet",
            f"Maximaldauer ({self._max_recording_seconds:.0f}s) erreicht.",
        )
        # Nicht auf dem UI-Timer blockieren: stop() schreibt die WAV-Datei.
        threading.Thread(target=self._stop_recording, daemon=True).start()

    def _process(
        self, wav_path: str, mode: Mode, language: str, target_app: "context.FrontApp | None" = None
    ) -> None:
        """Pipeline: VAD -> Transkription -> Halluzinations-Guard -> Modus -> Ausgabe.

        Jede Stufe fängt ihre Fehler ab und meldet sie als Notification, statt die
        App abstürzen zu lassen. Die aktuelle Phase wird in _processing_phase gesetzt,
        damit _refresh_ui() phasen-spezifische Emoji-Titel anzeigen kann.
        `mode`/`language` sind beim Aufnahmestopp festgehalten worden.
        """
        try:
            # 1. VAD: stille/leere Aufnahme gar nicht erst transkribieren.
            self._processing_phase = ProcessingPhase.TRANSCRIBING
            if not audio.contains_speech(
                wav_path, self._vad_aggressiveness, self._min_speech_ms
            ):
                print("[voxprompt] Stille erkannt — übersprungen", flush=True)
                self._notify("Stille", "Keine Sprache erkannt — nichts transkribiert.")
                return

            # 2. Transkription.
            try:
                print("[voxprompt] transkribiere …", flush=True)
                raw = transcribe.transcribe(
                    wav_path, model=self._whisper_model, language=language
                )
            except Exception as exc:
                print(f"[voxprompt] Transkription fehlgeschlagen: {exc}", flush=True)
                self._notify("Transkription fehlgeschlagen", str(exc))
                return

            # 3. Halluzinations-Guard: leeres/unsicheres Transkript verwerfen.
            if not raw or transcribe.looks_like_hallucination(raw):
                print(f"[voxprompt] verworfen (Halluzination/leer): {raw!r}", flush=True)
                self._notify("Verworfen", "Unsicheres oder leeres Transkript verworfen.")
                return

            # 3b. Auto-Modus: Laya wählt Bereinigt oder Prompt (Ziel-App + Sprache + Text).
            auto_label = ""
            if mode == Mode.AUTO:
                self._processing_phase = ProcessingPhase.DECIDING
                try:
                    mode, reason = self._decide_mode(raw, language, target_app)
                except Exception as exc:
                    mode, reason = Mode.CLEANUP, f"Fehler: {exc}"
                print(f"[voxprompt] Auto -> {mode.value} ({reason})", flush=True)
                auto_label = f" (Auto: {MODE_LABELS[mode]})"

            # 4. Nachbearbeitung im aktiven Modus; LLM-Fehler -> Rohtext-Fallback.
            self._processing_phase = {
                Mode.RAW: ProcessingPhase.RAW_DONE,
                Mode.CLEANUP: ProcessingPhase.CLEANING,
                Mode.PROMPT: ProcessingPhase.PROMPTING,
            }[mode]
            try:
                model_for_mode = self._mode_models.get(mode)
                final = modes.process(
                    mode,
                    raw,
                    self._mode_llms.get(mode, self._llm),
                    language=language,
                    model_override=model_for_mode,
                    request_overrides=self._mode_request_overrides.get(mode),
                    prompt_set=self._prompt_set,
                )
                title = f"Text bereit{auto_label} – einfügen mit ⌘V"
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
                print(f"[voxprompt] LLM-Fehler, nutze Rohtext: {exc}", flush=True)
                self._notify("LLM nicht verfügbar – Rohtext kopiert", str(exc))
                final = raw
                title = f"Rohtext bereit{auto_label} – einfügen mit ⌘V"
            except Exception as exc:
                print(f"[voxprompt] Nachbearbeitung fehlgeschlagen: {exc}", flush=True)
                self._notify("Nachbearbeitung fehlgeschlagen", str(exc))
                return

            # 5. Ausgabe.
            self._deliver(final, title, mode)
        finally:
            self._processing_phase = None
            self._mark_activity()  # Leerlauf zählt ab dem Ende des Diktats
            self._end_processing()
            # Temporäre WAV wegräumen — sonst sammeln sie sich unbegrenzt in TMPDIR an.
            with contextlib.suppress(OSError):
                os.unlink(wav_path)

    def _deliver(self, text: str, title: str, mode: Mode) -> None:
        """Text in die Zwischenablage; optional Auto-Paste; Notification."""
        output.to_clipboard(text)
        print(f"[voxprompt] Ergebnis ({mode.value}) in Zwischenablage: {text}", flush=True)
        if self._auto_paste:
            try:
                output.paste()
                print("[voxprompt] auto-paste ausgeführt", flush=True)
            except Exception as exc:
                print(f"[voxprompt] Auto-Paste fehlgeschlagen: {exc}", flush=True)
                self._notify("Auto-Paste fehlgeschlagen", f"{exc} (Text liegt in der Zwischenablage)")
        preview = text if len(text) <= 80 else text[:77] + "…"
        self._notify(title, preview)

    # --- Update-Hinweis (Option 1: melden, kein Self-Update) ---

    def _start_update_check(self, notify_if_current: bool) -> None:
        """Startet einen Update-Check im Hintergrund (mehrfach-aufruf-sicher)."""
        if self._update_checking or not self._update_repo:
            return
        self._update_checking = True
        threading.Thread(
            target=self._check_updates, args=(notify_if_current,), daemon=True
        ).start()

    def _check_updates(self, notify_if_current: bool) -> None:
        """Fragt GitHub ab; bei neuerer Version -> Notification + Menü-Hinweis."""
        try:
            info = updates.check_for_update(self._update_repo)
            if info is not None:
                self._pending_update = info
                print(f"[voxprompt] Update verfügbar: {info.version} ({info.url})", flush=True)
                self._notify(
                    "Update verfügbar",
                    f"voxprompt {info.version} ist verfügbar — im Menü herunterladen.",
                )
            elif notify_if_current:
                self._notify("Kein Update", f"voxprompt {__version__} ist aktuell.")
        except Exception as exc:  # updates.* wirft eigentlich nie
            print(f"[voxprompt] Update-Check fehlgeschlagen: {exc}", flush=True)
        finally:
            self._update_checking = False

    def _on_update_menu(self, _sender) -> None:  # noqa: ANN001
        """Menü-Klick: bei bekanntem Update die Release-Seite öffnen, sonst prüfen."""
        if self._pending_update is not None:
            webbrowser.open(self._pending_update.url)
            return
        self._notify("Update-Prüfung", "Suche nach Updates …")
        self._start_update_check(notify_if_current=True)

    def _sync_update_item(self) -> None:
        """Menü-Titel an den Update-Status angleichen (läuft auf dem Main-Thread)."""
        if self._update_item is None:
            return
        if self._pending_update is not None:
            want = f"⬆︎ Update auf {self._pending_update.version} laden"
        else:
            want = "Auf Updates prüfen …"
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

        # Titel + Icon bestimmen — Emoji-Titel für alle Nicht-Idle-Zustände.
        if self._downloading:
            desired = f"{DL_TITLE}{int(self._dl_progress * 100)}%"
            want_icon = None

        elif self._recorder.is_recording:
            # Recording: roter Punkt als Titel (Emoji), kein Icon.
            desired = REC_TITLE
            want_icon = None

        elif self._processing:
            # Processing: phasen-spezifisches Emoji als Titel.
            phase_emoji = {
                ProcessingPhase.TRANSCRIBING: "⏳",
                ProcessingPhase.DECIDING: "🤔",
                ProcessingPhase.CLEANING: "🧹",
                ProcessingPhase.PROMPTING: "✏️",
                ProcessingPhase.RAW_DONE: BUSY_TITLE,
            }.get(self._processing_phase, BUSY_TITLE)
            desired = phase_emoji
            want_icon = None

        else:
            # Idle-Zustand.
            desired = self._idle_title  # "" wenn Icon da, sonst "🎙"
            want_icon = self._icon_path

        # UI aktualisieren wenn nötig.
        if self.title != desired or self.icon != want_icon:
            self.icon = want_icon
            self.title = desired

        self._sync_mode_menu()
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


def main() -> None:
    """Konsolen-/Skript-Einstiegspunkt (`uv run voxprompt`)."""
    VoxPromptApp().run()


if __name__ == "__main__":
    main()
