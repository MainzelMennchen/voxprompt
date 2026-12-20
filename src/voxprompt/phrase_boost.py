"""Fachwörter direkt in der Spracherkennung: Parakeet TDT schreibt Wörter der Liste lieber zu Ende.

Wie transcribe.cpp (die Engine von Handy, PR #221), nachgebaut für parakeet-mlx, das nur bei der
langsamen Strahlsuche boosten kann:

- Gierige Dekodierung wie bisher. Ob an einer Stelle überhaupt ein Zeichen kommt oder „blank“
  (nichts), entscheidet allein das Modell. Nur wenn es ohnehin ein Wortstück schreiben will, wird
  unter den Wortstücken neu gewählt.
- Das erste Stück eines Fachworts bekommt keinen Bonus: Das Modell muss das Wort selbst anfangen.
  Danach bekommt jedes Stück, das das angefangene Fachwort fortsetzt, +SCORE (natürlicher Log).
  Alle anderen Stücke bekommen den bis dahin verdienten Bonus abgezogen. Bricht das Modell trotzdem
  ab, ist der Bonus weg.
- Ein Fachwort aus nur einem Wortstück bekommt nie einen Bonus.

Damit kann ein Fachwort weder in Stille noch mitten in ein normales Wort hineingeraten. Was das
Modell falsch anfängt („Cloud“ statt „Claude“), korrigiert danach E4B mit der Fachwortliste.
"""

from __future__ import annotations

import numpy as np

SCORE = 2.0   # transcribe.cpp nimmt 3,0; an echten Aufnahmen schrieb 3,0 bei Kauderwelsch schon „linear“ hinein


def _flip_first(term: str) -> str | None:
    for i, c in enumerate(term):
        if c.isalpha():
            flipped = c.lower() if c.isupper() else c.upper()
            return None if flipped == c else term[:i] + flipped + term[i + 1:]
    return None


class PhraseBoost:
    """Fachwortliste für ein Parakeet-Vokabular (Liste der Wortstücke, „▁“ = Wortanfang)."""

    def __init__(self, terms: list[str], vocabulary: list[str], score: float = SCORE):
        self.vocab = vocabulary
        self.blank = len(vocabulary)
        self.score = score
        forms = []
        for term in terms:
            term = " ".join(term.split())
            if not term:
                continue
            for t in (term, _flip_first(term)):
                if t:
                    f = "▁" + t.replace(" ", "▁")
                    if f not in forms:
                        forms.append(f)
        self.forms = forms
        # Wortstücke, mit denen ein Fachwort anfangen kann: (Stück-ID, Form, Länge)
        self._starts: dict[int, list[tuple[int, int]]] = {}
        for tid, piece in enumerate(vocabulary):
            if not piece.startswith("▁"):
                continue
            for fi, f in enumerate(forms):
                if len(piece) < len(f) and f.startswith(piece):
                    self._starts.setdefault(tid, []).append((fi, len(piece)))
        self._ext: dict[tuple[int, int], np.ndarray] = {}

    def __bool__(self) -> bool:
        return bool(self.forms)

    def extending(self, fi: int, k: int) -> np.ndarray:
        """IDs der Wortstücke, die Form fi ab Zeichen k fortsetzen."""
        key = (fi, k)
        ids = self._ext.get(key)
        if ids is None:
            rest = self.forms[fi][k:]
            ids = np.array([tid for tid, p in enumerate(self.vocab) if p and rest.startswith(p)], dtype=np.int64)
            self._ext[key] = ids
        return ids

    # Zustand: Liste offener Treffer (Form, Zeichen bisher, verdienter Bonus)

    def choose(self, state: list[tuple[int, int, float]], logits: np.ndarray, top: int) -> int:
        """Wortstück nach Bonus; `top` ist die Wahl des Modells ohne Bonus (kein blank)."""
        if not state:
            return top
        bias = np.full(logits.shape[0], -max(e for _f, _k, e in state), dtype=np.float32)
        for fi, k, _e in state:
            bias[self.extending(fi, k)] = self.score
        bias[self.blank] = -np.inf
        return int(np.argmax(logits + bias))

    def advance(self, state: list[tuple[int, int, float]], token: int) -> list[tuple[int, int, float]]:
        piece = self.vocab[token]
        new = []
        for fi, k, e in state:
            if self.forms[fi][k:].startswith(piece) and piece:
                k2 = k + len(piece)
                if k2 < len(self.forms[fi]):
                    new.append((fi, k2, e + self.score))
        for fi, n in self._starts.get(token, ()):
            new.append((fi, n, 0.0))
        return new


def decode_greedy_boosted(model, features, length: int, boost: PhraseBoost):
    """Wie ParakeetTDT.decode_greedy (parakeet-mlx 0.8) für eine Aufnahme, mit Fachwort-Bonus."""
    import mlx.core as mx
    from parakeet_mlx import tokenizer
    from parakeet_mlx.alignment import AlignedToken

    vocab_size = len(model.vocabulary)
    hypothesis, state = [], []
    last_token, hidden_state = None, None
    step = new_symbols = 0
    while step < length:
        decoder_out, (hidden, cell) = model.decoder(
            mx.array([[last_token]]) if last_token is not None else None, hidden_state)
        decoder_out = decoder_out.astype(features.dtype)
        decoder_hidden = (hidden.astype(features.dtype), cell.astype(features.dtype))
        joint_out = model.joint(features[:, step:step + 1], decoder_out)
        token_logits = joint_out[0, 0, :, :vocab_size + 1]
        pred_token = int(mx.argmax(token_logits))
        if pred_token != vocab_size and state:
            pred_token = boost.choose(state, np.array(token_logits.astype(mx.float32)).reshape(-1), pred_token)
        token_probs = mx.softmax(token_logits, axis=-1)
        entropy = -mx.sum(token_probs * mx.log(token_probs + 1e-10), axis=-1)
        confidence = float(1.0 - (entropy / mx.log(mx.array(vocab_size + 1, dtype=token_probs.dtype))))
        decision = int(mx.argmax(joint_out[0, 0, :, vocab_size + 1:]))
        if pred_token != vocab_size:
            hypothesis.append(AlignedToken(
                pred_token, start=step * model.time_ratio,
                duration=model.durations[decision] * model.time_ratio,
                confidence=confidence, text=tokenizer.decode([pred_token], model.vocabulary)))
            last_token = pred_token
            hidden_state = decoder_hidden
            state = boost.advance(state, pred_token)
        step += model.durations[decision]
        new_symbols += 1
        if model.durations[decision] != 0:
            new_symbols = 0
        elif model.max_symbols is not None and model.max_symbols <= new_symbols:
            step += 1
            new_symbols = 0
    return hypothesis
