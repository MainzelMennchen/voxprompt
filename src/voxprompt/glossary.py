"""Fachwörter des Sprechers (eigene Wortliste), damit Namen wie DeepSeek oder Claude richtig ankommen.

Zwei Stufen:
1. `apply_fuzzy`: nach der Spracherkennung werden Wörter und Wortgruppen (bis 3 Wörter), die einem Fachwort
   in Schreibweise und Klang sehr ähneln, ersetzt („DeepSeag“ → DeepSeek, „Open Router“ → OpenRouter,
   „Quen“ → Qwen). Nach dem Vorbild von Handy: normierte Levenshtein-Distanz, Soundex als Klang-Bonus,
   Längen-Sperre, Schwelle 0,18; strenger als Handy höchstens jeder vierte Buchstabe anders, damit normale
   Wörter wie „Cloud“ stehen bleiben (das entscheidet E4B aus dem Zusammenhang). Fachwörter unter 4 Buchstaben werden nur in der Schreibweise angeglichen
   („mlx“ → MLX), nie unscharf.
2. `system_suffix`: die Liste wird an den Systemprompt von E4B gehängt. Das Modell ist darauf trainiert
   (voxprompt-e4b-data, scripts/gen_glossar.py, GLOSSAR_SUFFIX byte-gleich): ein falsch gehörtes Fachwort
   richtig schreiben, wenn es gemeint ist („Cloud“ → Claude, wenn von der KI die Rede ist), ein normales Wort
   stehen lassen und nichts einfügen, was nicht gemeint ist.

Die Liste ist eine Textdatei, ein Fachwort pro Zeile, „#“ leitet einen Kommentar ein.
"""

from __future__ import annotations

import difflib
import os
import re
import tempfile
import threading
import unicodedata

DEFAULT_FILE = os.path.expanduser("~/Library/Application Support/voxprompt/Fachwoerter.txt")
DEFAULT_THRESHOLD = 0.18
MAX_TERMS = 200          # mehr würde den Systemprompt aufblähen
MAX_NGRAM = 3
MIN_FUZZY_LEN = 4

# Byte-gleich mit voxprompt-e4b-data/scripts/gen_glossar.py (GLOSSAR_SUFFIX): das Modell erwartet genau
# diesen Text.
SUFFIX = ("\n\nFachwörter des Sprechers: {terms}. Die Spracherkennung schreibt sie manchmal falsch, nach dem "
          "Klang. Ist eines davon gemeint, schreibe es genau so. Ein normales Wort, das nur ähnlich klingt, "
          "bleibt stehen, und ein Fachwort, das nicht gemeint ist, fügst du nicht ein.")

TEMPLATE = """# Fachwörter für VoxPrompt: ein Wort oder Name pro Zeile, genau so geschrieben, wie es erscheinen soll.
"""

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, list[str]]] = {}


def load(path: str = DEFAULT_FILE) -> list[str]:
    """Liest die Liste (gecacht nach Änderungszeit). Fehlt die Datei: leere Liste."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    with _cache_lock:
        hit = _cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
    terms: list[str] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            t = line.split("#", 1)[0].strip()
            if t and t not in terms:
                terms.append(t)
    terms = terms[:MAX_TERMS]
    with _cache_lock:
        _cache[path] = (mtime, terms)
    return terms


def ensure_file(path: str = DEFAULT_FILE) -> str:
    """Legt die Datei mit Erklärung an, falls sie fehlt, und gibt den Pfad zurück."""
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(TEMPLATE)
    return path


def system_suffix(terms: list[str]) -> str:
    return SUFFIX.format(terms=", ".join(terms)) if terms else ""


# --- unscharfer Abgleich -------------------------------------------------------------------------

def _fold(s: str) -> str:
    """Kleinbuchstaben ohne Akzente und ohne Nicht-Buchstaben/Ziffern („Open-Router“ → „openrouter“)."""
    s = unicodedata.normalize("NFKD", s.lower().replace("ß", "ss"))
    return "".join(c for c in s if c.isalnum() and not unicodedata.combining(c))


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


_SOUNDEX = {c: d for d, letters in {"1": "bfpv", "2": "cgjkqsxz", "3": "dt", "4": "l", "5": "mn", "6": "r"}.items()
            for c in letters}


def _soundex(s: str) -> str:
    s = "".join(c for c in s if "a" <= c <= "z")
    if not s:
        return ""
    out, last = s[0].upper(), _SOUNDEX.get(s[0], "")
    for c in s[1:]:
        code = _SOUNDEX.get(c, "")
        if code and code != last:
            out += code
        if c not in "hw":
            last = code
    return (out + "000")[:4]


MAX_RAW = 0.25   # höchstens jeder vierte Buchstabe anders, auch bei gleichem Klang („Cloud“ ≠ „Claude“)


def _score(cand: str, term: str) -> float:
    """0 = gleich, 1 = ganz anders (normierte Levenshtein-Distanz, Klang-Bonus durch Soundex)."""
    if cand == term:
        return 0.0
    if cand.startswith(term) and len(cand) - len(term) <= 3:
        return 1.0   # gebeugte Form eines richtig geschriebenen Fachworts („Parakeets“), nicht anfassen
    longer = max(len(cand), len(term))
    if abs(len(cand) - len(term)) > max(longer // 4, 2):
        return 1.0
    score = _levenshtein(cand, term) / longer
    if score > MAX_RAW:
        return 1.0
    if _soundex(cand) and _soundex(cand) == _soundex(term):
        score *= 0.3
    return score


_TOKEN = re.compile(r"\S+")
_EDGE = re.compile(r"^(\W*)(.*?)(\W*)$", re.S)


def apply_fuzzy(text: str, terms: list[str], threshold: float = DEFAULT_THRESHOLD) -> tuple[str, list[tuple[str, str]]]:
    """Ersetzt Wörter/Wortgruppen, die einem Fachwort sehr ähneln. Gibt (Text, [(alt, neu), …]) zurück."""
    if not terms or not text:
        return text, []
    folded = [(t, _fold(t)) for t in terms if _fold(t)]
    tokens = [(m.start(), m.end()) for m in _TOKEN.finditer(text)]
    out, changes, i, pos = [], [], 0, 0
    while i < len(tokens):
        best = None   # (score, n, term)
        for n in range(min(MAX_NGRAM, len(tokens) - i), 0, -1):
            start, end = tokens[i][0], tokens[i + n - 1][1]
            lead, core, trail = _EDGE.match(text[start:end]).groups()
            cand = _fold(core)
            if not cand or (n > 1 and not re.fullmatch(r"[\w\s\-'’]+", core)):
                continue
            for term, ft in folded:
                if len(ft) < MIN_FUZZY_LEN or len(cand) < MIN_FUZZY_LEN:
                    s = 0.0 if cand == ft and n == 1 else 1.0
                else:
                    s = _score(cand, ft)
                if s < threshold and (best is None or s < best[0] or (s == best[0] and n > best[1])):
                    best = (s, n, term, lead, core, trail)
        if best is None:
            i += 1
            continue
        _, n, term, lead, core, trail = best
        start, end = tokens[i][0], tokens[i + n - 1][1]
        if core != term:
            out.append(text[pos:start] + lead + term + trail)
            changes.append((core, term))
        else:
            out.append(text[pos:end])
        pos = end
        i += n
    out.append(text[pos:])
    return "".join(out), changes


# --- Auswahl für den Systemprompt -----------------------------------------------------------------
# Nur Fachwörter, die im Diktat (vielleicht falsch geschrieben) vorkommen könnten, gehen an E4B. Mit der
# ganzen Liste erfindet das Modell bei kurzen oder unverständlichen Diktaten sonst Fachwörter dazu
# („Nah, dear, dead.“ → „Erkläre mir den Unterschied zwischen DeepSeek und Claude.“).
REL_MAX = 0.40     # Wortgruppe höchstens so verschieden vom Fachwort (normierte Levenshtein-Distanz)
REL_SOUND = 0.50   # bei gleichem Klang (Soundex) darf es etwas mehr sein


def relevant_terms(text: str, terms: list[str]) -> list[str]:
    """Die Fachwörter, denen ein Wort oder eine Wortgruppe (bis MAX_NGRAM Wörter) im Text ähnelt."""
    if not terms or not text:
        return []
    toks = [t for t in (_fold(w) for w in text.split()) if t]
    grams = {"".join(toks[i:i + n]) for n in range(1, MAX_NGRAM + 1) for i in range(len(toks) - n + 1)}
    out = []
    for term in terms:
        ft = _fold(term)
        if not ft:
            continue
        for g in grams:
            if abs(len(g) - len(ft)) > max(len(ft) // 2, 2):
                continue
            r = _levenshtein(g, ft) / max(len(g), len(ft))
            if r <= REL_MAX or (r <= REL_SOUND and _soundex(g) == _soundex(ft)):
                out.append(term)
                break
    return out


# --- Speichern und Lernen aus Korrekturen ------------------------------------------------------------

def save_text(path: str, text: str) -> None:
    """Schreibt atomar: Leser sehen die alte oder die neue Datei, nie eine halbe."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".Fachwoerter-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") or not text else text + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def add_terms(path: str, new_terms: list[str]) -> list[str]:
    """Hängt Fachwörter an die Liste an (ohne Doppelte). Gibt die wirklich neuen zurück."""
    ensure_file(path)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    have = {t.casefold() for t in load(path)}
    added = []
    for t in new_terms:
        t = " ".join(t.split())
        if t and t.casefold() not in have:
            have.add(t.casefold())
            added.append(t)
    if added:
        save_text(path, text.rstrip("\n") + "\n" + "\n".join(added) + "\n")
    return added


_EDGE_PUNCT = "\"'„“”‚‘’«»()[]{}.,;:!?…"
SUGGEST_MAX = 3


def _looks_like_term(phrase: str) -> bool:
    """Name/Fachwort statt normalem Wort: Großbuchstabe im Wort, Ziffer oder ganz groß („LoRA“, „E4B“, „MLX“)."""
    letters = [c for c in phrase if c.isalpha()]
    if not letters:
        return False
    word_inner_caps = any(w[1:] != w[1:].lower() for w in phrase.split() if len(w) > 1)
    has_digit = any(c.isdigit() for c in phrase)
    all_caps = len(letters) >= 2 and all(c.isupper() for c in letters)
    return word_inner_caps or has_digit or all_caps


def suggest_terms(before: str, after: str, existing: list[str]) -> list[tuple[str, bool]]:
    """Fachwort-Vorschläge aus einer Korrektur: (Wort, vorausgewählt).

    Ersetzte Stellen mit höchstens MAX_NGRAM Wörtern werden vorgeschlagen; vorausgewählt nur,
    was wie ein Name aussieht. Ein normales Wort („Maus“ → „Haus“) erscheint, ist aber nicht
    angehakt. Eingefügte Wörter nur, wenn sie wie ein Name aussehen.
    """
    clean = lambda w: w.strip(_EDGE_PUNCT)  # noqa: E731
    a = [clean(w) for w in before.split()]
    b = [clean(w) for w in after.split()]
    have = {t.casefold() for t in existing}
    out: list[tuple[str, bool]] = []
    # Exakt verglichen: auch reine Groß/klein-Änderungen („deepseek“ → „DeepSeek“) zählen.
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for op, i1, i2, j1, j2 in ops:
        if op not in ("replace", "insert") or not 0 < j2 - j1 <= MAX_NGRAM:
            continue
        if op == "replace" and i2 - i1 > MAX_NGRAM:
            continue
        phrase = " ".join(w for w in b[j1:j2] if w)
        if len(phrase) < 2 or not any(c.isalpha() for c in phrase) or phrase.casefold() in have:
            continue
        term_like = _looks_like_term(phrase)
        if op == "insert" and not term_like:
            continue
        if any(phrase == p for p, _ in out):
            continue
        out.append((phrase, term_like))
    return out[:SUGGEST_MAX]
