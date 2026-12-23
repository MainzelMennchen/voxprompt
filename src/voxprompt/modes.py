"""Die drei Nachbearbeitungs-Modi (Schritte 5 & 6).

- raw     : kein LLM, Rohtranskript durchreichen.
- cleanup : Transkript bereinigen (prompts/cleanup.md).
- prompt  : aus Gedanken-Dump einen einsatzbereiten Prompt bauen
            (prompts/prompt_builder.md).
- auto    : Laya (laya.py) entscheidet pro Diktat zwischen cleanup und prompt.
            Wird in app.py aufgelöst, bevor process() läuft.
- edit    : markierten Text nach einer gesprochenen Anweisung umschreiben (edit(), eigener
            LoRA-Adapter, siehe EDIT_ADAPTER). Wird nicht von Laya gewählt, sondern mit der
            gedrückt gehaltenen rechten ⌘ bei markiertem Text gestartet.

Lädt die System-Prompts aus prompts/ und dispatcht den Text über llm.complete().
"""

from __future__ import annotations

from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from voxprompt.llm import LLMBackend

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


class Mode(str, Enum):
    AUTO = "auto"
    RAW = "raw"
    CLEANUP = "cleanup"
    PROMPT = "prompt"
    EDIT = "edit"


class ProcessingPhase(str, Enum):
    """Phasen der Nachbearbeitungspipeline — für UI-Feedback."""

    TRANSCRIBING = "transcribing"
    DECIDING = "deciding"       # auto mode: Laya wählt cleanup/prompt
    CLEANING = "cleaning"       # cleanup mode LLM
    PROMPTING = "prompting"     # prompt mode LLM
    EDITING = "editing"         # edit mode LLM (markierter Text + Anweisung)
    RAW_DONE = "raw_done"       # raw mode (kein LLM)


# Welcher System-Prompt gehört zu welchem Modus (raw braucht keinen).
_PROMPT_FILE = {
    Mode.CLEANUP: "cleanup",
    Mode.PROMPT: "prompt_builder",
}

# Sprachvarianten für cleanup (default="de", alternative="en")
_CLEANUP_LANGUAGE_VARIANTS = {
    "de": "cleanup",
    "en": "cleanup_en",
}

# Prompt-Satz "e4b": die Systemprompts, mit denen das Gemma-E4B-Finetune trainiert
# wurde (voxprompt-e4b-data/prompts/e4b_*.txt, byte-genau kopiert). Das Modell
# erwartet exakt diese Texte — jede Änderung verschlechtert es messbar.
# Bereinigen: ein Prompt für alle Sprachen (die Sprache des Diktats bleibt).
# Prompt-Modus: die Sprachwahl legt fest, in welcher Sprache der Prompt entsteht.
_E4B_PROMPTS = {
    (Mode.CLEANUP, "de"): "e4b_clean",
    (Mode.CLEANUP, "en"): "e4b_clean",
    (Mode.PROMPT, "de"): "e4b_prompt_de",
    (Mode.PROMPT, "en"): "e4b_prompt_en",
}
# Prompt-Satz "e4b-v22": Trainings-Prompts des E4B v2.2 (voxprompt-e4b-data/prompts/v22/,
# byte-genau). Bereinigen ist unverändert, der Prompt-Modus beschreibt Gliederung,
# Nachrichten an Menschen und dass reine Feststellungen nur bereinigt werden.
_E4B_V22_PROMPTS = {
    (Mode.CLEANUP, "de"): "e4b_clean",
    (Mode.CLEANUP, "en"): "e4b_clean",
    (Mode.PROMPT, "de"): "e4b_v22_prompt_de",
    (Mode.PROMPT, "en"): "e4b_v22_prompt_en",
}
# Prompt-Satz "e4b-v24": Trainings-Prompts des E4B v2.4 (voxprompt-e4b-data/prompts/v24/,
# byte-genau). Wie v2.2, nur steht die Form der Antwort lediglich im Prompt, wenn das
# Diktat sie nennt.
_E4B_V24_PROMPTS = {
    (Mode.CLEANUP, "de"): "e4b_clean",
    (Mode.CLEANUP, "en"): "e4b_clean",
    (Mode.PROMPT, "de"): "e4b_v24_prompt_de",
    (Mode.PROMPT, "en"): "e4b_v24_prompt_en",
}
# Prompt-Satz "e4b-v3c" (2026-12-19, Stil C): wie "e4b-v24", aber lange Diktate (ab LONG_WORDS Wörtern)
# bekommen im Prompt-Modus einen Systemprompt, der alles samt Vorgeschichte in ganzen Sätzen und in der
# Reihenfolge des Diktats behält und Stichpunkte nur bei echten Aufzählungen erlaubt. Kurze Diktate bleiben
# beim Trainings-Prompt, weil der lange Prompt bei Fragmenten Aufträge erfindet.
_E4B_V3C_PROMPTS = _E4B_V24_PROMPTS
_E4B_LONG = {
    "e4b-v3c": {(Mode.PROMPT, "de"): "e4b_v3c_prompt_de", (Mode.PROMPT, "en"): "e4b_v3c_prompt_en"},
}
LONG_WORDS = 25
# Prompt-Satz "e4b-v4" (2026-12-23, Stil D): eigener Adapter nur für den Prompt-Modus ([llm] prompt_adapter,
# voxprompt-e4b-data/prompts/v4/, byte-genau): der Auftrag steht vorn, dann Hintergrund und Anforderungen.
# Ein Prompt für alle Längen. Bereinigen bleibt beim mitgelieferten Adapter und seinem Trainings-Prompt.
_E4B_V4_PROMPTS = {
    (Mode.CLEANUP, "de"): "e4b_clean",
    (Mode.CLEANUP, "en"): "e4b_clean",
    (Mode.PROMPT, "de"): "e4b_v4_prompt_de",
    (Mode.PROMPT, "en"): "e4b_v4_prompt_en",
}
_E4B_SETS = {"e4b": _E4B_PROMPTS, "e4b-v22": _E4B_V22_PROMPTS, "e4b-v24": _E4B_V24_PROMPTS,
             "e4b-v3c": _E4B_V3C_PROMPTS, "e4b-v4": _E4B_V4_PROMPTS}
PROMPT_SETS = ("default", *_E4B_SETS)
# Prompt-Sätze, deren Modell mit Fachwortliste im Systemprompt trainiert ist (glossary.SUFFIX).
GLOSSARY_SETS = {"e4b-v3c", "e4b-v4"}


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    """Lädt einen System-Prompt aus dem prompts/-Verzeichnis (gecacht)."""
    path = PROMPTS_DIR / f"{name}.md"
    return path.read_text(encoding="utf-8").strip()


def process(
    mode: Mode,
    transcript: str,
    llm: "LLMBackend",
    *,
    language: str = "de",
    model_override: str | None = None,
    request_overrides: dict | None = None,
    prompt_set: str = "default",
    glossary: list[str] | None = None,
) -> str:
    """Wendet den gewählten Modus auf das Transkript an und gibt das Ergebnis zurück.

    raw: gibt das Transkript unverändert zurück (llm wird nicht benutzt).
    cleanup/prompt: schickt das Transkript mit dem passenden System-Prompt durch
    llm.complete(). Ein LLMError wird durchgereicht — der Aufrufer (app.py) zeigt
    daraus eine Menüleisten-Notification.

    language: Sprache für den Cleanup-Modus ("de" oder "en") → wählt cleanup.md vs cleanup_en.md.
    model_override: optionaler Modellname für diesen Request (nur endpoint-Backend).
    Wenn None, nutzt das Backend sein Default-Modell.
    request_overrides: optionale per-Modus-Parameter für llm.complete()
    (temperature/max_tokens/timeout — z. B. die Trainings-Parameter des Prompt-Tuners).
    prompt_set: "default" (prompts/cleanup*.md, prompt_builder.md), "e4b",
    "e4b-v22" oder "e4b-v24" (die Trainings-Prompts des jeweiligen Gemma-E4B-Finetunes, siehe _E4B_SETS),
    "e4b-v3c" (wie "e4b-v24", lange Prompt-Diktate mit dem Stil-C-Prompt, siehe _E4B_LONG),
    "e4b-v4" (Stil D, braucht den Prompt-Adapter: request_overrides["adapter"], in app.py aus [llm] prompt_adapter).
    glossary: Fachwörter des Sprechers; bei Prompt-Sätzen aus GLOSSARY_SETS an den Systemprompt gehängt.
    """
    if mode == Mode.RAW:
        return transcript
    if mode == Mode.AUTO:
        raise ValueError("Mode.AUTO muss vorher aufgelöst werden (Laya-Entscheidung in app.py)")
    if prompt_set in _E4B_SETS:
        table = _E4B_SETS[prompt_set]
        long_table = _E4B_LONG.get(prompt_set)
        if long_table and (mode, "de") in long_table and len(transcript.split()) >= LONG_WORDS:
            table = long_table
        prompt_name = table.get((mode, language), table[(mode, "de")])
    elif mode == Mode.CLEANUP:
        prompt_name = _CLEANUP_LANGUAGE_VARIANTS.get(language, "cleanup")
    else:
        prompt_name = _PROMPT_FILE[mode]
    system_prompt = load_prompt(prompt_name)
    if glossary and prompt_set in GLOSSARY_SETS:
        from voxprompt import glossary as _glossary

        system_prompt += _glossary.system_suffix(glossary)
    return llm.complete(
        system_prompt, transcript, model=model_override, **(request_overrides or {})
    )


# Bearbeiten-Modus: Trainings-Prompts des Bearbeiten-Adapters (voxprompt-e4b-data/prompts/edit/, byte-genau,
# auf HF unter prompts/edit/). Die Sprache des Prompts folgt der Sprache, in der man spricht (Oberfläche);
# der markierte Text behält seine eigene Sprache.
_EDIT_PROMPTS = {"de": "e4b_edit_de", "en": "e4b_edit_en"}
_EDIT_TAGS = {"de": "anweisung", "en": "instruction"}
# Unterordner des Modellordners mit dem Bearbeiten-Adapter (neben "adapter" = Bereinigen/Prompt).
EDIT_ADAPTER = "edit_adapter"


def edit_message(text: str, instruction: str, language: str = "de") -> str:
    """User-Nachricht im Trainingsformat: <text>…</text> und die Anweisung im Tag der Sprache."""
    tag = _EDIT_TAGS.get(language, "instruction")
    return f"<text>\n{text}\n</text>\n<{tag}>{instruction}</{tag}>"


def edit_max_tokens(text: str) -> int:
    """Antwortbudget: etwa dreimal so viele Tokens wie Wörter im Text (Umformen kann verlängern)."""
    return min(4000, int(len(text.split()) * 3) + 200)


def edit(
    text: str,
    instruction: str,
    llm: "LLMBackend",
    *,
    language: str = "de",
    model_override: str | None = None,
    adapter: str = EDIT_ADAPTER,
) -> str:
    """Schreibt den markierten `text` nach der gesprochenen `instruction` um (Bearbeiten-Adapter).

    Läuft nur mit dem In-Process-Backend, das den Adapter im geladenen Modell wechseln kann
    (llm.InProcessLLM, Parameter `adapter`). Ein LLMError wird durchgereicht.
    """
    lang = language if language in _EDIT_PROMPTS else "de"
    system_prompt = load_prompt(_EDIT_PROMPTS[lang])
    # Trainiert mit Anweisungen wie aus einer rohen Spracherkennung: fast immer kleingeschrieben.
    return llm.complete(
        system_prompt, edit_message(text, instruction.strip().lower(), lang), model=model_override,
        max_tokens=edit_max_tokens(text), adapter=adapter,
    )
