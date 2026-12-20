"""Fachwörter: unscharfer Abgleich und Liste im Systemprompt."""

from voxprompt import glossary, modes
from voxprompt.modes import Mode

TERMS = ["DeepSeek", "Claude", "Laya", "Parakeet", "VoxPrompt", "Qwen", "MLX", "GGUF", "OpenRouter",
         "LoRA", "Hugging Face", "Whisper", "Unsloth"]


def fix(text):
    return glossary.apply_fuzzy(text, TERMS)[0]


def test_fast_gleich_geschriebene_namen_werden_angeglichen():
    assert fix("vom neuesten DeepSeag Modell") == "vom neuesten DeepSeek Modell"
    assert fix("die ich schon von Quen habe") == "die ich schon von Qwen habe"
    assert fix("Parakit und Deepseq und Wisper") == "Parakeet und DeepSeek und Whisper"


def test_wortgruppen_und_schreibweise():
    assert fix("mache ich das über Open Router?") == "mache ich das über OpenRouter?"
    assert fix("Deep Seek ist gut") == "DeepSeek ist gut"
    assert fix("mit Hugging face und mlx") == "mit Hugging Face und MLX"


def test_normale_woerter_bleiben():
    # nur ähnlich klingend: entscheidet E4B aus dem Zusammenhang
    for text in ("mit Cloud bearbeitet", "mein Layer Modell", "in den Unsel Laden", "Die Lage ist ernst"):
        assert fix(text) == text


def test_gebeugte_formen_und_kurze_woerter_bleiben():
    assert fix("Wir haben Parakeets Stärken") == "Wir haben Parakeets Stärken"
    assert fix("Whisperer und Kim") == "Whisperer und Kim"
    assert fix("MLS statt MLX") == "MLS statt MLX"


def test_satzzeichen_bleiben_und_aenderungen_werden_gemeldet():
    text, changes = glossary.apply_fuzzy("Nimm Deepseq, nicht Quen.", TERMS)
    assert text == "Nimm DeepSeek, nicht Qwen."
    assert changes == [("Deepseq", "DeepSeek"), ("Quen", "Qwen")]


def test_leere_liste_aendert_nichts():
    assert glossary.apply_fuzzy("Deepseq", []) == ("Deepseq", [])


def test_liste_laden(tmp_path):
    p = tmp_path / "f.txt"
    p.write_text("# Kommentar\nDeepSeek\n\nClaude  # KI\nDeepSeek\n", encoding="utf-8")
    assert glossary.load(str(p)) == ["DeepSeek", "Claude"]
    assert glossary.load(str(tmp_path / "fehlt.txt")) == []


def test_vorlage_ohne_aktive_eintraege(tmp_path):
    p = glossary.ensure_file(str(tmp_path / "neu" / "f.txt"))
    assert glossary.load(p) == []


class _LLM:
    def complete(self, system_prompt, user_text, model=None, **kw):
        self.system = system_prompt
        return "ok"


def test_systemprompt_mit_fachwoertern_nur_fuer_trainierten_satz():
    llm = _LLM()
    modes.process(Mode.CLEANUP, "hallo", llm, prompt_set="e4b-v3c", glossary=["DeepSeek", "Claude"])
    base = modes.load_prompt("e4b_clean")
    assert llm.system == base + glossary.system_suffix(["DeepSeek", "Claude"])
    assert llm.system.endswith("fügst du nicht ein.")
    assert "Fachwörter des Sprechers: DeepSeek, Claude." in llm.system
    modes.process(Mode.CLEANUP, "hallo", llm, prompt_set="e4b-v3c", glossary=[])
    assert llm.system == base
    modes.process(Mode.CLEANUP, "hallo", llm, prompt_set="e4b-v24", glossary=["DeepSeek"])
    assert llm.system == base


def test_suffix_gleich_wie_im_training():
    import pathlib

    # Datenrepo liegt neben dem App-Repo; fehlt es (z. B. CI), wird nicht geprüft.
    src = pathlib.Path(__file__).resolve().parents[2] / "voxprompt-e4b-data" / "scripts" / "gen_glossar.py"
    if not src.exists():
        return
    text = src.read_text(encoding="utf-8")
    start = text.index("GLOSSAR_SUFFIX = (")
    ns: dict = {}
    exec(text[start:text.index(")\n", start) + 1], ns)
    assert ns["GLOSSAR_SUFFIX"] == glossary.SUFFIX


def test_nur_passende_fachwoerter_in_den_systemprompt():
    terms = ["DeepSeek", "Claude", "Laya", "Parakeet", "GGUF", "OpenRouter"]
    assert glossary.relevant_terms("Nah, dear, dead.", terms) == []
    assert glossary.relevant_terms("den Treiber in Linden statt INSD", terms) == []
    assert glossary.relevant_terms("mit Cloed bearbeitet", terms) == ["Claude"]
    assert glossary.relevant_terms("von MLX auf DGUF umstellen", terms) == ["GGUF"]
    assert glossary.relevant_terms("über Open Router", terms) == ["OpenRouter"]
    assert glossary.relevant_terms("", terms) == []


def test_fenster_speichert_atomar(tmp_path):
    from voxprompt import glossary_window

    p = tmp_path / "sub" / "Fachwoerter.txt"
    glossary_window.save_text(str(p), "DeepSeek\nClaude")
    assert p.read_text(encoding="utf-8") == "DeepSeek\nClaude\n"
    assert glossary.load(str(p)) == ["DeepSeek", "Claude"]
    glossary_window.save_text(str(p), "DeepSeek\nClaude\nLaya\n")
    assert glossary.load(str(p)) == ["DeepSeek", "Claude", "Laya"]
    assert [f.name for f in p.parent.iterdir()] == ["Fachwoerter.txt"]   # keine Reste
