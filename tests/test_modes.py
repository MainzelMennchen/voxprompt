"""Tests für die Modus-Verdrahtung (Schritt 5/6).

Nutzt ein Fake-LLM — kein Server nötig. Prüft, dass der richtige System-Prompt
geladen und der Transkript-Text durchgereicht wird.
"""

from __future__ import annotations

from voxprompt.modes import Mode, load_prompt, process


class FakeLLM:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls: list[tuple[str, str, str | None]] = []
        self.kwargs: list[dict] = []

    def complete(
        self, system_prompt: str, user_text: str, *, model: str | None = None, **kwargs
    ) -> str:
        self.calls.append((system_prompt, user_text, model))
        self.kwargs.append(kwargs)
        return self.reply


def test_load_prompt_cleanup() -> None:
    assert "Transkript-Korrektor" in load_prompt("cleanup")


def test_raw_reicht_unveraendert_durch_ohne_llm() -> None:
    llm = FakeLLM("sollte nicht benutzt werden")
    assert process(Mode.RAW, "hallo welt", llm) == "hallo welt"
    assert llm.calls == []  # raw ruft das LLM nicht auf


def test_cleanup_nutzt_cleanup_prompt_und_llm() -> None:
    cleaned = "Ich muss das noch deployen und dann einen commit machen."
    llm = FakeLLM(cleaned)
    messy = "ähm ich muss das noch deployen und dann ein commit machen"
    out = process(Mode.CLEANUP, messy, llm)

    assert out == cleaned
    system_prompt, user_text, _model = llm.calls[0]
    assert "Transkript-Korrektor" in system_prompt  # cleanup.md geladen
    assert user_text == messy  # Transkript unverändert weitergereicht


# Das exakte System-Prompt aus dem prompt-tuner-8b-Training — jede Abweichung
# kostet messbar Qualität. Dieser Test schützt vor versehentlichen Änderungen.
PROMPT_TUNER_SYSTEM = (
    "Du bist ein Prompt-Optimierer. Wandle rohe, diktierte Eingaben in präzise, "
    "strukturierte Prompts um. Behalte die Sprache des Nutzers bei, entferne "
    "Füllwörter, ergänze sinnvolle Struktur und Output-Anforderungen. "
    "Erfinde keine Fakten, die nicht im Input stehen."
)


def test_prompt_mode_nutzt_exaktes_trainings_prompt() -> None:
    llm = FakeLLM("egal")
    process(Mode.PROMPT, "mach mir einen plan", llm)
    system_prompt, _, _model = llm.calls[0]
    assert system_prompt == PROMPT_TUNER_SYSTEM  # prompt_builder.md byte-genau


def test_model_override_wird_durchgereicht() -> None:
    """Per-Modus Modell-Override landet im LLM-Aufruf."""
    llm = FakeLLM("bereinigt")
    process(Mode.CLEANUP, "hallo", llm, model_override="special-model")
    _, _, model = llm.calls[0]
    assert model == "special-model"


def test_model_override_none_ohne_parameter() -> None:
    """Ohne Override ist model=None (Backend nutzt sein Default)."""
    llm = FakeLLM("bereinigt")
    process(Mode.CLEANUP, "hallo", llm)
    _, _, model = llm.calls[0]
    assert model is None


def test_raw_ignoriert_model_override() -> None:
    """Raw-Modus ruft LLM nicht auf — Override ist irrelevant."""
    llm = FakeLLM("sollte nicht kommen")
    result = process(Mode.RAW, "rohtext", llm, model_override="irrelevant")
    assert result == "rohtext"
    assert llm.calls == []


def test_request_overrides_werden_durchgereicht() -> None:
    """Per-Modus Request-Parameter (temperature/max_tokens/timeout) erreichen complete()."""
    llm = FakeLLM("optimiert")
    overrides = {"temperature": 0.2, "max_tokens": 800, "timeout": 30}
    process(Mode.PROMPT, "dump", llm, request_overrides=overrides)
    assert llm.kwargs[0] == overrides


def test_request_overrides_none_ist_leer() -> None:
    """Ohne Overrides bekommt complete() keine Extra-Parameter."""
    llm = FakeLLM("x")
    process(Mode.CLEANUP, "hallo", llm)
    assert llm.kwargs[0] == {}


# --- Sprachvarianten für cleanup ---

def test_load_prompt_cleanup_en_lädt_englischen_prompt() -> None:
    prompt = load_prompt("cleanup_en")
    assert "transcript corrector" in prompt.lower()
    # Englisches Füllwort im Prompt enthalten?
    assert any(word in prompt.lower() for word in ("um", "uh", "like", "you know"))


def test_cleanup_wählt_prompt_nach_sprache() -> None:
    """Cleanup wählt cleanup.md vs cleanup_en.md abhängig von language."""
    llm = FakeLLM("bereinigt")
    process(Mode.CLEANUP, "hallo welt", llm, language="de")
    system_de, _, _ = llm.calls[0]

    llm2 = FakeLLM("cleaned")
    process(Mode.CLEANUP, "hello world", llm2, language="en")
    system_en, _, _ = llm2.calls[0]

    assert system_de != system_en  # unterschiedliche Prompts
    assert "Transkript-Korrektor" in system_de
    # cleanup_en.md muss englischen Inhalt haben


def test_raw_ignoriert_language_parameter() -> None:
    """Raw-Modus ruft LLM nicht auf — language ist irrelevant."""
    llm = FakeLLM("sollte nicht kommen")
    result = process(Mode.RAW, "rohtext", llm, language="en")
    assert result == "rohtext"
    assert llm.calls == []


# --- Prompt-Satz "e4b" (Gemma-E4B-Finetune) -------------------------------------
# Die Texte müssen byte-genau den Trainings-Prompts entsprechen
# (voxprompt-e4b-data/prompts/e4b_*.txt). Geprüft wird hier die Auswahl.


def test_e4b_cleanup_nutzt_einen_prompt_fuer_beide_sprachen() -> None:
    llm = FakeLLM("ok")
    process(Mode.CLEANUP, "ähm hallo", llm, language="de", prompt_set="e4b")
    process(Mode.CLEANUP, "um hello", llm, language="en", prompt_set="e4b")
    assert llm.calls[0][0] == llm.calls[1][0] == load_prompt("e4b_clean")
    assert llm.calls[0][0].startswith("Du bereinigst ein Diktat aus VoxPrompt.")


def test_e4b_prompt_modus_folgt_der_sprachwahl() -> None:
    llm = FakeLLM("ok")
    process(Mode.PROMPT, "mach mir einen plan", llm, language="de", prompt_set="e4b")
    process(Mode.PROMPT, "mach mir einen plan", llm, language="en", prompt_set="e4b")
    assert "Schreibe den Prompt auf Deutsch." in llm.calls[0][0]
    assert "Schreibe den Prompt auf Englisch." in llm.calls[1][0]


def test_e4b_unbekannte_sprache_faellt_auf_deutsch_zurueck() -> None:
    llm = FakeLLM("ok")
    process(Mode.PROMPT, "x", llm, language="fr", prompt_set="e4b")
    assert llm.calls[0][0] == load_prompt("e4b_prompt_de")


def test_e4b_v22_prompt_modus_nutzt_v22_prompts() -> None:
    llm = FakeLLM("ok")
    process(Mode.PROMPT, "mach mir einen plan", llm, language="de", prompt_set="e4b-v22")
    process(Mode.PROMPT, "mach mir einen plan", llm, language="en", prompt_set="e4b-v22")
    process(Mode.PROMPT, "x", llm, language="fr", prompt_set="e4b-v22")
    assert llm.calls[0][0] == llm.calls[2][0] == load_prompt("e4b_v22_prompt_de")
    assert "reine Feststellung" in llm.calls[0][0]
    assert "Schreibe den Prompt auf Englisch." in llm.calls[1][0]


def test_e4b_v22_cleanup_wie_v1() -> None:
    llm = FakeLLM("ok")
    process(Mode.CLEANUP, "ähm hallo", llm, language="de", prompt_set="e4b-v22")
    assert llm.calls[0][0] == load_prompt("e4b_clean")


def test_e4b_v24_prompt_modus_nutzt_v24_prompts() -> None:
    llm = FakeLLM("ok")
    process(Mode.PROMPT, "mach mir einen plan", llm, language="de", prompt_set="e4b-v24")
    process(Mode.PROMPT, "mach mir einen plan", llm, language="en", prompt_set="e4b-v24")
    process(Mode.CLEANUP, "ähm hallo", llm, language="de", prompt_set="e4b-v24")
    assert llm.calls[0][0] == load_prompt("e4b_v24_prompt_de")
    assert "wenn das Diktat es sagt" in llm.calls[0][0]
    assert llm.calls[1][0] == load_prompt("e4b_v24_prompt_en")
    assert llm.calls[2][0] == load_prompt("e4b_clean")


def test_e4b_v3c_lange_prompt_diktate_nutzen_stil_c() -> None:
    llm = FakeLLM("ok")
    lang = " ".join(["wort"] * 25)
    kurz = " ".join(["wort"] * 24)
    process(Mode.PROMPT, lang, llm, language="de", prompt_set="e4b-v3c")
    process(Mode.PROMPT, lang, llm, language="en", prompt_set="e4b-v3c")
    process(Mode.PROMPT, kurz, llm, language="de", prompt_set="e4b-v3c")
    process(Mode.CLEANUP, lang, llm, language="de", prompt_set="e4b-v3c")
    process(Mode.PROMPT, lang, llm, language="fr", prompt_set="e4b-v3c")
    assert llm.calls[0][0] == load_prompt("e4b_v3c_prompt_de")
    assert "Kürze" in llm.calls[0][0] or "kürze" in llm.calls[0][0]
    assert llm.calls[1][0] == load_prompt("e4b_v3c_prompt_en")
    assert "Schreibe den Prompt auf Englisch." in llm.calls[1][0]
    assert llm.calls[2][0] == load_prompt("e4b_v24_prompt_de")
    assert llm.calls[3][0] == load_prompt("e4b_clean")
    assert llm.calls[4][0] == load_prompt("e4b_v3c_prompt_de")


def test_e4b_v4_eigener_prompt_und_adapter_nur_im_prompt_modus() -> None:
    llm = FakeLLM("ok")
    process(Mode.PROMPT, "kurz", llm, language="de", prompt_set="e4b-v4", request_overrides={"adapter": "prompt_adapter"})
    process(Mode.PROMPT, " ".join(["wort"] * 40), llm, language="en", prompt_set="e4b-v4", glossary=["Claude"],
            request_overrides={"adapter": "prompt_adapter"})
    process(Mode.CLEANUP, "ähm hallo", llm, language="de", prompt_set="e4b-v4")
    assert llm.calls[0][0] == load_prompt("e4b_v4_prompt_de")
    assert "Der erste Absatz sagt direkt" in llm.calls[0][0]
    assert llm.calls[1][0].startswith(load_prompt("e4b_v4_prompt_en") + "\n\nFachwörter des Sprechers: Claude.")
    assert llm.calls[2][0] == load_prompt("e4b_clean")
    assert [k.get("adapter") for k in llm.kwargs] == ["prompt_adapter", "prompt_adapter", None]


def test_default_prompt_satz_bleibt_unveraendert() -> None:
    llm = FakeLLM("ok")
    process(Mode.CLEANUP, "x", llm, language="en")
    assert llm.calls[0][0] == load_prompt("cleanup_en")


# --- Bearbeiten-Modus (markierter Text + gesprochene Anweisung, eigener Adapter) ---


def test_edit_nutzt_trainingsformat_und_den_bearbeiten_adapter() -> None:
    from pathlib import Path

    from voxprompt.modes import EDIT_ADAPTER, edit

    llm = FakeLLM("Sehr geehrte Frau Weber, …")
    out = edit("hey anna, passt dir morgen?", "Mach das bitte förmlicher.", llm, language="de")
    assert out == "Sehr geehrte Frau Weber, …"
    system, user, _model = llm.calls[0]
    assert system == load_prompt("e4b_edit_de")
    # Anweisung kleingeschrieben wie im Training (rohe Spracherkennung), Tag der Sprache
    assert user == "<text>\nhey anna, passt dir morgen?\n</text>\n<anweisung>mach das bitte förmlicher.</anweisung>"
    assert llm.kwargs[0]["adapter"] == EDIT_ADAPTER == "edit_adapter"
    assert llm.kwargs[0]["max_tokens"] >= 200
    # byte-genau wie die Trainings-Prompts im Datenrepo (falls vorhanden)
    data = Path.home() / "dev/voxprompt-e4b-data/prompts/edit/e4b_edit_de.txt"
    if data.exists():
        assert system == data.read_text(encoding="utf-8").strip()


def test_edit_englisch_nutzt_instruction_tag() -> None:
    from voxprompt.modes import edit

    llm = FakeLLM("ok")
    edit("Text", "shorter", llm, language="en", model_override="m")
    system, user, model = llm.calls[0]
    assert system == load_prompt("e4b_edit_en") and model == "m"
    assert user.endswith("<instruction>shorter</instruction>")
    edit("Text", "kürzer", llm, language="fr")             # unbekannt -> Deutsch
    assert llm.calls[1][1].endswith("<anweisung>kürzer</anweisung>")
