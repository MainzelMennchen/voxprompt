"""LLM-Backends für die Nachbearbeitung (Schritt 4 + Phase 2/1).

Zwei umschaltbare Backends mit identischem `complete(system_prompt, user_text)`:
- `LLMClient` ("endpoint"): OpenAI-kompatibler HTTP-Client (lokaler MLX-Server).
  Für die eigene Entwicklung — braucht einen laufenden Server.
- `InProcessLLM` ("inprocess"): lädt das Modell über die mlx_lm-Python-API direkt
  in den Prozess (kein HTTP, kein Server). Für die verteilbare App.

`create_llm(config)` wählt anhand von `[llm] llm_backend` aus. `modes.py` sieht nur
das gemeinsame `LLMBackend`-Protokoll und merkt nichts vom konkreten Backend.
"""

from __future__ import annotations

import gc
import json
import os
import re
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

import httpx

# Inline-Thinking-Block (manche Modelle schreiben <think>…</think> in content).
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def resolve_api_key(llm_config: dict) -> str:
    """Ermittelt den API-Key: bevorzugt aus `api_key_file`, sonst aus `api_key`.

    `config.toml` liegt in einem ÖFFENTLICHEN Repo — ein Key gehört da nicht hinein.
    `api_key_file` zeigt daher auf eine Datei außerhalb des Repos (z. B.
    `~/.config/voxprompt/unsloth.key`). Bewusst eine Datei und keine
    Umgebungsvariable: die als Login-Item über SMAppService gestartete Menüleisten-App
    erbt die Shell-Umgebung nicht und würde `$UNSLOTH_API_KEY` nie sehen.

    Fehlt die Datei, gibt es einen leeren Key und eine deutliche Konsolenmeldung —
    kein Absturz beim App-Start. Der Server antwortet dann mit 401, was als
    LLMError sauber in der Menüleiste landet.
    """
    path = (llm_config.get("api_key_file") or "").strip()
    if not path:
        return llm_config.get("api_key", "")
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        print(
            f"[voxprompt] API-Key-Datei nicht lesbar ({path}): {exc} — "
            "Anfragen ohne Key werden vom Server evtl. mit 401 abgelehnt.",
            flush=True,
        )
        return llm_config.get("api_key", "")


class LLMError(Exception):
    """Klartext-Fehler aus der LLM-Stufe — geeignet für eine Menüleisten-Notification."""


@runtime_checkable
class LLMBackend(Protocol):
    """Gemeinsame Schnittstelle beider Backends (was modes.py braucht)."""

    def complete(
        self,
        system_prompt: str,
        user_text: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        reasoning_effort: str | None = None,
        adapter: str | None = None,
    ) -> str: ...

    def close(self) -> None: ...


class LLMClient:
    """Client für /chat/completions auf einem OpenAI-kompatiblen Endpoint.

    base_url/model/api_key sind bewusst Konstruktor-Parameter, damit sich das Ziel
    (lokaler MLX-Server vs. anderer Anbieter) leicht umschalten lässt.
    """

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout_seconds: int = 60,
        max_tokens: int = 2000,
        disable_thinking: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_tokens = max_tokens
        self.disable_thinking = disable_thinking
        self._endpoint = f"{self.base_url}/chat/completions"

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        # Vollständige URL wird pro Request gesetzt (kein base_url-Join -> keine
        # Überraschungen mit dem /v1-Pfad). transport ist v. a. für Tests gedacht.
        self._client = httpx.Client(
            timeout=timeout_seconds,
            headers=headers,
            transport=transport,
        )

    @classmethod
    def from_config(cls, config: dict) -> "LLMClient":
        """Baut den Client aus dem [llm]-Abschnitt der config.toml."""
        llm = config.get("llm", {})
        return cls(
            base_url=llm.get("llm_endpoint", "http://127.0.0.1:8080/v1"),
            model=llm.get("llm_model", ""),
            api_key=resolve_api_key(llm),
            timeout_seconds=llm.get("timeout_seconds", 60),
            max_tokens=llm.get("max_tokens", 2000),
            disable_thinking=llm.get("disable_thinking", True),
        )

    def complete(
        self,
        system_prompt: str,
        user_text: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        reasoning_effort: str | None = None,
        adapter: str | None = None,
    ) -> str:
        """Schickt System- + User-Message und gibt den Antworttext zurück.

        Die optionalen Parameter überschreiben die Konstruktor-Defaults für diesen
        einen Request (per-Modus Overrides): `model` das Modell, `temperature` die
        Sampling-Temperatur (ohne Angabe entscheidet der Server), `max_tokens` das
        Antwort-Budget, `timeout` die Wartezeit in Sekunden, `reasoning_effort` die
        Denktiefe von Reasoning-Modellen ("low"/"medium"/"xhigh" bei Qwen3.x).

        Zu `reasoning_effort`: LM Studio reicht `chat_template_kwargs.enable_thinking`
        NICHT ans Chat-Template durch, `reasoning_effort` dagegen schon (gemessen an
        Qwen3.8-27B: xhigh-Default ~380 Reasoning-Tokens/30 s, "low" ~190/16 s bei
        gleichem Ergebnis). Für Thinking-Modelle am endpoint-Backend ist das der
        einzige per API wirksame Hebel gegen unnötige Denkzeit.

        Wirft bei jedem Problem (Endpoint nicht erreichbar, Timeout, HTTP-Fehler,
        unerwartete Antwort) ein LLMError mit klarer Meldung — kein stiller Absturz.

        `adapter` (Bearbeiten-Modus) geht nur in-process: ein Server kann den Adapter nicht wechseln.
        """
        if adapter:
            raise LLMError("Bearbeiten braucht das In-Process-Sprachmodell (llm_backend = \"inprocess\").")
        payload = {
            "model": model or self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_text},
            ],
            "stream": False,
            "max_tokens": max_tokens or self.max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort
        if self.disable_thinking:
            # Reasoning-/Thinking-Modelle (z. B. Qwen3.x) verbrauchen sonst das ganze
            # Token-Budget fürs Denken und liefern leeren content. Schaltet das Denken
            # ab (von mlx_lm / Qwen unterstützt; andere Server ignorieren das Feld).
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        effective_timeout = timeout if timeout is not None else self.timeout_seconds
        try:
            response = self._client.post(
                self._endpoint, json=payload, timeout=effective_timeout
            )
            response.raise_for_status()
        except httpx.ConnectError as exc:
            raise LLMError(
                f"LLM-Endpoint nicht erreichbar ({self.base_url}). Läuft der Server?"
            ) from exc
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"LLM-Zeitüberschreitung nach {effective_timeout}s ({self.base_url})."
            ) from exc
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text.strip()[:200]
            raise LLMError(
                f"LLM-Fehler {exc.response.status_code}: {detail or 'keine Details'}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM-Anfrage fehlgeschlagen: {exc}") from exc

        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"].get("content") or ""
            finish_reason = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError(
                f"Unerwartete LLM-Antwort: {response.text.strip()[:200]}"
            ) from exc

        content = _THINK_BLOCK.sub("", content).strip()
        if not content:
            # Typisch bei Reasoning-Modellen: das Token-Budget ging fürs Denken drauf.
            hint = (
                " (max_tokens erschöpft — erhöhen oder disable_thinking=true setzen)"
                if finish_reason == "length"
                else ""
            )
            raise LLMError(f"LLM lieferte keinen Text{hint}.")
        return content

    def close(self) -> None:
        """Schließt den zugrunde liegenden HTTP-Client."""
        self._client.close()

    def __enter__(self) -> "LLMClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _cached_path(model_id: str) -> str:
    """Lokaler Ordner des vollständig geladenen Modells; wirft, wenn es fehlt.

    mlx_lm.load(<Repo-ID>) fragt bei jedem Laden online nach der neuesten Fassung. Mit dem
    lokalen Pfad läuft das Laden ohne Netz und ohne Anfrage an Hugging Face, und eine
    geänderte Modellkarte im Repo kann das Laden nicht stören.

    Fehlt das Modell oder ist es nur teilweise geladen, wird NICHT die Repo-ID an mlx_lm
    durchgereicht: mlx_lm würde dann mitten im Diktat mehrere GB laden. Stattdessen
    FileNotFoundError; die App erkennt das und setzt den Download selbst fort.
    """
    from voxprompt import models

    return models.local_path(model_id)


# Unterordner eines Modellordners mit einem getrennt gespeicherten LoRA-Adapter (adapter_config.json
# + adapters.safetensors). Das 4-bit-E4B ist so gebaut: Grundmodell + Adapter. Einschmelzen würde
# beim erneuten Runden auf 4 Bit die Wirkung des Adapters zerstören.
ADAPTER_SUBDIR = "adapter"


def adapter_dir(model_dir: str) -> str | None:
    """Ordner des mitgelieferten Adapters, falls das Modell einen hat, sonst None."""
    path = os.path.join(model_dir, ADAPTER_SUBDIR)
    return path if os.path.isfile(os.path.join(path, "adapter_config.json")) else None


def _check_adapter_applied(model, adapter: str) -> None:
    """Prüft, dass jedes Gewicht des Adapters im Modell angekommen ist.

    mlx_lm lädt Adaptergewichte mit strict=False: passen die Namen nicht (z. B. nach einem
    mlx-lm-Update), liefe sonst still das untrainierte Grundmodell, das beim E4B seinen
    Denkprozess ausgibt statt zu antworten. Dann lieber ein klarer Fehler.
    """
    import mlx.core as mx
    from mlx.utils import tree_flatten

    adapter_keys = set(mx.load(os.path.join(adapter, "adapters.safetensors")).keys())
    model_keys = {k for k, _ in tree_flatten(model.parameters())}
    missing = sorted(adapter_keys - model_keys)
    if not adapter_keys or missing:
        raise RuntimeError(f"Adapter {adapter} passt nicht zum Modell "
                           f"({len(missing)} von {len(adapter_keys)} Gewichten fehlen, z. B. {missing[:2]})")


def _adapter_shape(adapter: str) -> tuple:
    """Was zwei Adapter gemeinsam haben müssen, damit man sie im geladenen Modell tauschen kann."""
    with open(os.path.join(adapter, "adapter_config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    lora = cfg.get("lora_parameters") or {}
    return (cfg.get("fine_tune_type", "lora"), cfg.get("num_layers"), lora.get("rank"), lora.get("scale"),
            tuple(sorted(lora.get("keys") or ())))


def _load_model(path: str):
    """mlx_lm.load für einen lokalen Modellordner, mit Adapter, wenn einer darin liegt."""
    from mlx_lm import load  # Import hier, damit der App-Start nicht wartet

    from voxprompt import mlxmem

    mlxmem.limit_cache()

    adapter = adapter_dir(path)
    if adapter is None:
        return load(path)
    model, tokenizer = load(path, adapter_path=adapter)
    _check_adapter_applied(model, adapter)
    return model, tokenizer


class InProcessLLM:
    """LLM-Backend ohne Server: lädt Modelle über mlx_lm direkt in den Prozess.

    Es ist immer genau EIN Modell im Speicher (lazy beim ersten `complete()`
    geladen, App-Start bleibt schnell). Fordert ein Aufruf per `model`-Override
    ein anderes Modell an (per-Modus-Modelle), wird das aktuelle entladen und
    das angeforderte geladen — ein Moduswechsel kostet damit einmalig die
    Ladezeit (~10 s bei 9B-4bit), hält den RAM-Bedarf aber bei einem Modell.
    """

    def __init__(
        self,
        model: str,
        max_tokens: int = 2000,
        disable_thinking: bool = True,
    ) -> None:
        self.model_id = model
        self.max_tokens = max_tokens
        self.disable_thinking = disable_thinking
        self._model = None
        self._tokenizer = None
        self._loaded_id: str | None = None
        self._model_dir: str | None = None
        # Adapterwechsel (Bearbeiten-Modus): welcher Adapter-Unterordner gerade im Modell steckt, und die
        # schon gelesenen Adaptergewichte (je ~26 MB). Das Grundmodell bleibt beim Wechsel geladen.
        self._active_adapter: str | None = None
        self._adapter_weights: dict[str, dict] = {}
        # Ein Modell, ein Rechenauftrag zur Zeit: sonst könnte ein Adapterwechsel mitten in eine
        # laufende Antwort fallen.
        self._lock = threading.RLock()

    @classmethod
    def from_config(cls, config: dict) -> "InProcessLLM":
        """Baut das Backend aus dem [llm]-Abschnitt der config.toml."""
        llm = config.get("llm", {})
        return cls(
            model=llm.get("llm_model", ""),
            max_tokens=llm.get("max_tokens", 2000),
            # Eigener Schalter für in-process: das Gemma-E4B-Finetune wurde mit dem
            # Standard-Template trainiert (bei Gemma 4 inkl. <|think|>-Marker) und
            # antwortet trotzdem direkt. enable_thinking=false entfernt den Marker und
            # weicht damit vom Trainingsformat ab -> dort inprocess_disable_thinking = false.
            # Ohne Angabe gilt disable_thinking (wichtig für Qwen-Thinking-Modelle).
            disable_thinking=llm.get("inprocess_disable_thinking", llm.get("disable_thinking", True)),
        )

    def _ensure_loaded(self, model_id: str) -> None:
        """Stellt sicher, dass genau `model_id` geladen ist (entlädt ggf. das alte)."""
        if self._model is not None and self._loaded_id == model_id:
            return
        if self._model is not None:
            print(
                f"[voxprompt] Modellwechsel: entlade {self._loaded_id}, lade {model_id} …",
                flush=True,
            )
            self._unload()
        path = _cached_path(model_id)
        self._model, self._tokenizer = _load_model(path)
        self._loaded_id = model_id
        self._model_dir = path
        self._active_adapter = ADAPTER_SUBDIR if adapter_dir(path) else None

    def _ensure_adapter(self, name: str | None) -> None:
        """Stellt sicher, dass der Adapter `name` (Unterordner des Modells) im Modell steckt.

        None = der mitgelieferte Adapter ("adapter", Bereinigen/Prompt). Gewechselt werden nur die kleinen
        LoRA-Gewichte (~1 ms); beide Adapter müssen dieselbe Form haben (Rang, Schichten, Skalierung).
        """
        want = name or ADAPTER_SUBDIR
        if want == self._active_adapter:
            return
        base = adapter_dir(self._model_dir or "")
        if base is None:
            raise RuntimeError("Das Modell hat keinen getrennten Adapter (adapter/), ein Wechsel geht nicht")
        path = os.path.join(self._model_dir, want)
        if not os.path.isfile(os.path.join(path, "adapters.safetensors")):
            raise FileNotFoundError(f"Adapter fehlt: {path}")
        if want != ADAPTER_SUBDIR and _adapter_shape(path) != _adapter_shape(base):
            raise RuntimeError(f"Adapter {want} passt nicht zum Adapter des Modells (andere Form)")
        import mlx.core as mx

        weights = self._adapter_weights.get(want)
        if weights is None:
            weights = mx.load(os.path.join(path, "adapters.safetensors"))
            base_keys = set(mx.load(os.path.join(base, "adapters.safetensors")).keys())
            if set(weights) != base_keys:
                raise RuntimeError(f"Adapter {want} hat andere Gewichte als der Adapter des Modells")
            self._adapter_weights[want] = weights
        self._model.load_weights(list(weights.items()), strict=False)
        mx.eval(self._model.parameters())
        print(f"[voxprompt] Adapter: {self._active_adapter} -> {want}", flush=True)
        self._active_adapter = want

    def _unload(self) -> None:
        """Gibt das aktuell geladene Modell frei (inkl. Metal-Buffer)."""
        self._model = None
        self._tokenizer = None
        self._loaded_id = None
        self._model_dir = None
        self._active_adapter = None
        self._adapter_weights = {}
        gc.collect()
        try:
            import mlx.core as mx

            mx.clear_cache()  # gibt die Metal-Buffer wirklich ans System zurück
        except Exception:
            pass

    def complete(
        self,
        system_prompt: str,
        user_text: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
        reasoning_effort: str | None = None,
        adapter: str | None = None,
    ) -> str:
        """Erzeugt die Antwort lokal über mlx_lm — identische Semantik wie LLMClient.

        `model` wählt das Modell für diesen Aufruf (per-Modus-Modelle): weicht es
        vom aktuell geladenen ab, wird gewechselt (entladen + laden, ~10 s).
        Ohne Angabe läuft self.model_id. `max_tokens` überschreibt das Budget;
        `temperature` setzt den mlx_lm-Sampler (ohne Angabe: greedy);
        `reasoning_effort` geht (falls gesetzt) als Chat-Template-Argument mit —
        hier greift zusätzlich `enable_thinking=false`, weil mlx_lm das Template
        selbst rendert. `timeout` wird ignoriert (synchrone Generierung).
        `adapter`: Unterordner eines anderen Adapters (Bearbeiten-Modus, modes.EDIT_ADAPTER); ohne Angabe
        läuft der mitgelieferte Adapter. Gewechselt wird im geladenen Modell, ohne neu zu laden.
        """
        with self._lock:
            return self._complete(system_prompt, user_text, model=model, temperature=temperature,
                                  max_tokens=max_tokens, reasoning_effort=reasoning_effort, adapter=adapter)

    def _complete(self, system_prompt: str, user_text: str, *, model, temperature, max_tokens,
                  reasoning_effort, adapter) -> str:
        from mlx_lm import generate

        try:
            self._ensure_loaded(model or self.model_id)
            if adapter or self._active_adapter not in (None, ADAPTER_SUBDIR):
                self._ensure_adapter(adapter)
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_text},
            ]
            template_kwargs = {}
            if self.disable_thinking:
                # Spiegelt chat_template_kwargs.enable_thinking=false des HTTP-Backends.
                template_kwargs["enable_thinking"] = False
            elif reasoning_effort:
                # Nur sinnvoll, wenn überhaupt gedacht wird (bei enable_thinking=false
                # ignoriert das Qwen-Template den Wert ohnehin).
                template_kwargs["reasoning_effort"] = reasoning_effort
            prompt = self._tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=False,
                **template_kwargs,
            )
            gen_kwargs = {}
            if temperature is not None:
                # mlx_lm generiert sonst gierig (temp=0). Der prompt-tuner wurde mit
                # temperature 0.2 trainiert und validiert — ohne Sampler liefe er
                # hier anders als in der Trainings-/LM-Studio-Umgebung.
                try:
                    from mlx_lm.sample_utils import make_sampler

                    gen_kwargs["sampler"] = make_sampler(temp=float(temperature))
                except Exception as exc:
                    print(
                        f"[voxprompt] Sampler nicht setzbar ({exc}) — greedy decoding",
                        flush=True,
                    )
            output = generate(
                self._model,
                self._tokenizer,
                prompt=prompt,
                max_tokens=max_tokens or self.max_tokens,
                verbose=False,
                **gen_kwargs,
            )
        except Exception as exc:
            raise LLMError(f"In-Process-LLM fehlgeschlagen: {exc}") from exc

        content = _THINK_BLOCK.sub("", output or "").strip()
        if not content:
            raise LLMError("In-Process-LLM lieferte keinen Text.")
        return content

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def unload(self) -> bool:
        """Entlädt das Modell (Leerlauf); das nächste `complete()` lädt es neu.

        True, wenn eins geladen war.
        """
        with self._lock:
            if self._model is None:
                return False
            self._unload()
            return True

    def close(self) -> None:
        """Gibt das geladene Modell frei (für die nächste Session neu laden)."""
        with self._lock:
            self._unload()


def create_llm(config: dict, backend: str | None = None) -> LLMBackend:
    """Baut ein Backend: "endpoint" (HTTP) oder "inprocess" (MLX im Prozess).

    Ohne `backend` entscheidet `[llm] llm_backend`. Explizit gesetzt wird es für
    die per-Modus-Backends gebraucht: Bereinigen läuft über HTTP gegen Unsloth
    Desktop (GGUF/llama.cpp), der Prompt-Modus in-process über MLX — das
    prompt-tuner-Finetune liegt nur als MLX vor und ist für llama.cpp nicht ladbar.
    """
    if backend is None:
        backend = config.get("llm", {}).get("llm_backend", "endpoint")
    if backend == "inprocess":
        return InProcessLLM.from_config(config)
    return LLMClient.from_config(config)
