"""Fachwort-Bonus in der Spracherkennung (phrase_boost.py), mit einem kleinen Spielzeug-Vokabular."""

import numpy as np

from voxprompt.phrase_boost import PhraseBoost

VOCAB = ["▁Deep", "Se", "ek", "ag", "▁Cl", "aude", "oud", "▁the", "▁Handy", "▁de"]


def _logits(**vals):
    x = np.full(len(VOCAB) + 1, -10.0, dtype=np.float32)
    for piece, v in vals.items():
        x[VOCAB.index(piece.replace("_", "▁"))] = v
    return x


def test_erstes_stueck_ohne_bonus():
    b = PhraseBoost(["DeepSeek"], VOCAB)
    # ohne offenen Treffer bleibt die Wahl des Modells
    assert b.choose([], _logits(_the=1.0, _Deep=0.5), VOCAB.index("▁the")) == VOCAB.index("▁the")


def test_angefangenes_wort_wird_zu_ende_geschrieben():
    b = PhraseBoost(["DeepSeek"], VOCAB, score=2.0)
    s = b.advance([], VOCAB.index("▁Deep"))
    assert s and s[0][2] == 0.0
    # „Se“ liegt knapp hinter „ag“, bekommt aber +2
    assert b.choose(s, _logits(Se=0.0, ag=1.0), VOCAB.index("ag")) == VOCAB.index("Se")
    s = b.advance(s, VOCAB.index("Se"))
    assert s[0][2] == 2.0
    assert b.choose(s, _logits(ek=0.0, ag=1.5), VOCAB.index("ag")) == VOCAB.index("ek")
    assert b.advance(s, VOCAB.index("ek")) == []   # fertig


def test_blank_bleibt_ausgenommen_und_abbruch_kostet_bonus():
    b = PhraseBoost(["Claude"], VOCAB, score=2.0)
    s = b.advance([], VOCAB.index("▁Cl"))
    x = _logits(aude=0.0, oud=1.0)
    x[-1] = 5.0   # blank
    assert b.choose(s, x, VOCAB.index("oud")) == VOCAB.index("aude")
    # weit abgeschlagen: das Modell behält seine Wahl, der Treffer ist danach weg
    assert b.choose(s, _logits(aude=-8.0, oud=1.0), VOCAB.index("oud")) == VOCAB.index("oud")
    assert b.advance(s, VOCAB.index("oud")) == []


def test_ein_stueck_lange_fachwoerter_und_klein_geschrieben():
    b = PhraseBoost(["Handy", "deepseek"], VOCAB)
    assert b.advance([], VOCAB.index("▁Handy")) == []       # nur ein Stück: kein Bonus
    assert b.advance([], VOCAB.index("▁Deep"))              # „Deepseek“ als Variante mit großem D
    assert not PhraseBoost([" ", ""], VOCAB)
