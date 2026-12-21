"""Tests für den LLM-Client (Schritt 4).

Deterministisch über httpx.MockTransport — kein laufender Server nötig.
"""

from __future__ import annotations

from voxprompt.llm import resolve_api_key


def test_api_key_aus_datei_hat_vorrang(tmp_path) -> None:
    """Der Key kommt aus einer Datei außerhalb des Repos — config.toml ist öffentlich."""
    key_file = tmp_path / "unsloth.key"
    key_file.write_text("sk-geheim-123\n", encoding="utf-8")
    cfg = {"api_key": "steht-im-repo", "api_key_file": str(key_file)}
    assert resolve_api_key(cfg) == "sk-geheim-123"  # getrimmt, Datei gewinnt


def test_api_key_ohne_datei_faellt_auf_config_zurueck() -> None:
    assert resolve_api_key({"api_key": "direkt"}) == "direkt"
    assert resolve_api_key({"api_key": "direkt", "api_key_file": ""}) == "direkt"
    assert resolve_api_key({}) == ""


def test_fehlende_key_datei_stuerzt_nicht_ab(tmp_path, capsys) -> None:
    """Fehlt die Datei, startet die App trotzdem — der Server meldet dann 401."""
    cfg = {"api_key": "", "api_key_file": str(tmp_path / "gibtsnicht.key")}
    assert resolve_api_key(cfg) == ""
    assert "nicht lesbar" in capsys.readouterr().out

import json

import httpx
import pytest

from voxprompt.llm import InProcessLLM, LLMClient, LLMError, create_llm


def test_create_llm_waehlt_backend() -> None:
    endpoint = create_llm({"llm": {"llm_backend": "endpoint", "llm_model": "m"}})
    assert isinstance(endpoint, LLMClient)
    endpoint.close()
    # inprocess: nur konstruieren, NICHT das Modell laden
    inproc = create_llm({"llm": {"llm_backend": "inprocess", "llm_model": "m"}})
    assert isinstance(inproc, InProcessLLM)
    assert inproc._model is None  # lazy, noch nichts geladen
    # Default ohne Feld -> endpoint
    assert isinstance(create_llm({"llm": {}}), LLMClient)


def _client(handler, **kwargs) -> LLMClient:
    return LLMClient(
        base_url="http://127.0.0.1:8080/v1",
        model="test-model",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_complete_sendet_messages_und_liest_antwort() -> None:
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "  Hallo Welt  "}}]},
        )

    with _client(handler) as client:
        result = client.complete("system-prompt", "user-text")

    assert result == "Hallo Welt"  # getrimmt
    # korrekter Pfad (kein verschluckter /v1)
    assert captured["url"] == "http://127.0.0.1:8080/v1/chat/completions"
    assert "system-prompt" in captured["body"]
    assert "user-text" in captured["body"]
    assert "test-model" in captured["body"]


def test_api_key_setzt_authorization_header() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    with _client(handler, api_key="secret123") as client:
        client.complete("s", "u")

    assert seen["auth"] == "Bearer secret123"


def test_endpoint_nicht_erreichbar_wirft_llmerror() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with _client(handler) as client:
        with pytest.raises(LLMError, match="nicht erreichbar"):
            client.complete("s", "u")


def test_http_500_wirft_llmerror() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with _client(handler) as client:
        with pytest.raises(LLMError, match="500"):
            client.complete("s", "u")


def test_unerwartete_antwort_wirft_llmerror() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": "shape"})

    with _client(handler) as client:
        with pytest.raises(LLMError, match="Unerwartete"):
            client.complete("s", "u")


def test_model_override_ersetzt_default() -> None:
    """Per-Request model-Override landet im Payload."""
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.read().decode()
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    with _client(handler) as client:
        # Ohne Override: nutzt self.model ("test-model")
        client.complete("s", "u")
        assert '"model":"test-model"' in captured["body"]

        # Mit Override: nutzt den übergebenen Modellnamen
        client.complete("s", "u", model="override-model")
        assert '"model":"override-model"' in captured["body"]


def test_request_parameter_overrides_im_payload() -> None:
    """temperature/max_tokens-Overrides landen im Request-Payload."""
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.read())
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    with _client(handler) as client:
        # Ohne Overrides: Konstruktor-Defaults, temperature wird nicht gesendet.
        client.complete("s", "u")
        assert "temperature" not in captured["json"]
        assert captured["json"]["max_tokens"] == 2000

        client.complete("s", "u", temperature=0.2, max_tokens=800)
        assert captured["json"]["temperature"] == 0.2
        assert captured["json"]["max_tokens"] == 800


def test_model_override_leer_fallt_zuruck() -> None:
    """Leerer String als model-Override fällt auf self.model zurück."""
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = request.read().decode()
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    with _client(handler) as client:
        client.complete("s", "u", model="")
        assert '"model":"test-model"' in captured["body"]


def test_inprocess_wechselt_modell_pro_aufruf(monkeypatch) -> None:
    """InProcessLLM lädt pro angefordertem Modell und entlädt beim Wechsel."""
    import mlx_lm

    loads: list[str] = []

    class FakeTokenizer:
        def apply_chat_template(self, messages, **kwargs) -> str:
            return "PROMPT"

    def fake_load(model_id: str):
        loads.append(model_id)
        return object(), FakeTokenizer()

    def fake_generate(model, tokenizer, *, prompt, max_tokens, verbose):
        return "antwort"

    monkeypatch.setattr(mlx_lm, "load", fake_load)
    monkeypatch.setattr(mlx_lm, "generate", fake_generate)
    from voxprompt import llm as llm_mod

    monkeypatch.setattr(llm_mod, "_cached_path", lambda model_id: model_id)  # alles „im Cache“

    llm = InProcessLLM(model="default-model")
    llm.complete("s", "u")                          # lädt default
    llm.complete("s", "u", model="default-model")   # gleiches Modell -> kein Reload
    llm.complete("s", "u", model="tuner")           # Wechsel -> entladen + laden
    assert llm._loaded_id == "tuner"
    llm.complete("s", "u", model="tuner")           # kein Reload
    llm.complete("s", "u")                          # zurück zum Default -> Wechsel
    assert loads == ["default-model", "tuner", "default-model"]

    llm.close()
    assert llm._model is None and llm._loaded_id is None


def test_inprocess_disable_thinking_eigener_schalter() -> None:
    from voxprompt.llm import InProcessLLM

    # ohne eigenen Schalter gilt disable_thinking
    assert InProcessLLM.from_config({"llm": {"disable_thinking": True}}).disable_thinking is True
    # eigener Schalter hat Vorrang (E4B-Finetune: Trainingsformat mit <|think|>-Marker)
    cfg = {"llm": {"disable_thinking": True, "inprocess_disable_thinking": False}}
    assert InProcessLLM.from_config(cfg).disable_thinking is False


def test_inprocess_laedt_aus_dem_cache_statt_online(monkeypatch, tmp_path) -> None:
    """Liegt das Modell im Cache, bekommt mlx_lm den lokalen Pfad.

    Fehlt es oder ist es unvollständig, darf mlx_lm nicht selbst laden (GB-Download
    mitten im Diktat): dann ein Fehler, aus dem complete() einen LLMError macht.
    """
    import pytest

    from voxprompt import llm as llm_mod
    from voxprompt import models

    monkeypatch.setattr(models, "local_path", lambda spec: str(tmp_path) if spec == "org/da" else (_ for _ in ()).throw(FileNotFoundError()))
    assert llm_mod._cached_path("org/da") == str(tmp_path)
    with pytest.raises(FileNotFoundError):
        llm_mod._cached_path("org/fehlt")

    llm = llm_mod.InProcessLLM("org/fehlt")
    with pytest.raises(llm_mod.LLMError):
        llm.complete("system", "text")


def test_adapter_dir_nur_mit_adapter_config(tmp_path) -> None:
    from voxprompt import llm as llm_mod

    assert llm_mod.adapter_dir(str(tmp_path)) is None
    (tmp_path / "adapter").mkdir()
    assert llm_mod.adapter_dir(str(tmp_path)) is None          # leerer Ordner zählt nicht
    (tmp_path / "adapter" / "adapter_config.json").write_text("{}")
    assert llm_mod.adapter_dir(str(tmp_path)) == str(tmp_path / "adapter")


def test_load_model_mit_und_ohne_adapter(monkeypatch, tmp_path) -> None:
    """Liegt ein Adapter im Modellordner, wird er mitgeladen und geprüft; sonst normal geladen."""
    import mlx_lm

    from voxprompt import llm as llm_mod

    calls: list[tuple] = []
    monkeypatch.setattr(mlx_lm, "load", lambda path, **kw: (calls.append((path, kw)), ("M", "T"))[1])
    checked: list[str] = []
    monkeypatch.setattr(llm_mod, "_check_adapter_applied", lambda model, adapter: checked.append(adapter))

    assert llm_mod._load_model(str(tmp_path)) == ("M", "T")
    assert calls == [(str(tmp_path), {})] and checked == []

    (tmp_path / "adapter").mkdir()
    (tmp_path / "adapter" / "adapter_config.json").write_text("{}")
    llm_mod._load_model(str(tmp_path))
    assert calls[-1] == (str(tmp_path), {"adapter_path": str(tmp_path / "adapter")})
    assert checked == [str(tmp_path / "adapter")]


def test_adapter_pruefung_erkennt_fremde_gewichte(tmp_path) -> None:
    """Passen die Adaptergewichte nicht zum Modell, Fehler statt still ohne Adapter weiter."""
    import mlx.core as mx
    import mlx.nn as nn
    import pytest

    from voxprompt import llm as llm_mod

    class Tiny(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.proj = nn.Linear(4, 4)

    model = Tiny()
    mx.save_safetensors(str(tmp_path / "adapters.safetensors"), {"proj.weight": mx.zeros((4, 4))})
    llm_mod._check_adapter_applied(model, str(tmp_path))         # passt
    mx.save_safetensors(str(tmp_path / "adapters.safetensors"), {"other.lora_a": mx.zeros((4, 4))})
    with pytest.raises(RuntimeError, match="passt nicht"):
        llm_mod._check_adapter_applied(model, str(tmp_path))


def _adapter(dir_, weights, rank=8):
    import json

    import mlx.core as mx

    dir_.mkdir(parents=True)
    (dir_ / "adapter_config.json").write_text(json.dumps(
        {"fine_tune_type": "lora", "num_layers": 16, "lora_parameters": {"rank": rank, "scale": 20.0}}))
    mx.save_safetensors(str(dir_ / "adapters.safetensors"), weights)


def test_inprocess_tauscht_den_adapter_im_geladenen_modell(tmp_path) -> None:
    """Bearbeiten-Adapter: nur die LoRA-Gewichte wechseln, Grundmodell bleibt; danach zurück."""
    import mlx.core as mx
    import mlx.nn as nn
    import pytest

    from voxprompt import llm as llm_mod

    class Tiny(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.proj = nn.Linear(2, 2)

    _adapter(tmp_path / "adapter", {"proj.weight": mx.ones((2, 2))})
    _adapter(tmp_path / "edit_adapter", {"proj.weight": mx.full((2, 2), 7.0)})
    _adapter(tmp_path / "anders", {"proj.weight": mx.ones((2, 2))}, rank=16)
    _adapter(tmp_path / "fremd", {"x.lora_a": mx.ones((2, 2))})

    llm = llm_mod.InProcessLLM("m")
    llm._model, llm._model_dir, llm._active_adapter = Tiny(), str(tmp_path), "adapter"
    llm._ensure_adapter("edit_adapter")
    assert llm._active_adapter == "edit_adapter" and llm._model.proj.weight.tolist() == [[7.0, 7.0]] * 2
    llm._ensure_adapter(None)                       # zurück zum mitgelieferten Adapter
    assert llm._active_adapter == "adapter" and llm._model.proj.weight.tolist() == [[1.0, 1.0]] * 2
    with pytest.raises(RuntimeError, match="andere Form"):
        llm._ensure_adapter("anders")
    with pytest.raises(RuntimeError, match="andere Gewichte"):
        llm._ensure_adapter("fremd")
    with pytest.raises(FileNotFoundError):
        llm._ensure_adapter("fehlt")
    assert llm._active_adapter == "adapter"
    llm.close()
    assert llm._active_adapter is None and llm._adapter_weights == {}


def test_inprocess_complete_mit_adapter_und_zurueck(monkeypatch) -> None:
    """complete(adapter=…) wechselt vor der Antwort; der nächste Aufruf ohne Adapter wechselt zurück."""
    import mlx_lm

    from voxprompt import llm as llm_mod

    class FakeTokenizer:
        def apply_chat_template(self, messages, **kwargs) -> str:
            return "P"

    monkeypatch.setattr(mlx_lm, "load", lambda *a, **k: (object(), FakeTokenizer()))
    monkeypatch.setattr(mlx_lm, "generate", lambda *a, **k: "antwort")
    monkeypatch.setattr(llm_mod, "_cached_path", lambda m: m)
    llm = llm_mod.InProcessLLM("m")
    seen: list = []
    monkeypatch.setattr(llm, "_ensure_adapter", lambda name: (seen.append(name),
                        setattr(llm, "_active_adapter", name or "adapter")))
    assert llm.complete("s", "u", adapter="edit_adapter") == "antwort"
    assert llm.complete("s", "u") == "antwort"
    assert llm.complete("s", "u") == "antwort"     # schon zurück: kein weiterer Wechsel
    assert seen == ["edit_adapter", None]


def test_endpoint_backend_kann_keinen_adapter() -> None:
    import pytest

    from voxprompt.llm import LLMClient, LLMError

    with pytest.raises(LLMError, match="In-Process"):
        LLMClient("http://127.0.0.1:1/v1", "m").complete("s", "u", adapter="edit_adapter")
