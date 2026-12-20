"""Laya in MLX: entscheidet, ob ein Diktat ein Prompt für eine KI ist (Auto-Modus).

Portierung des selbst trainierten Laya-Klassifikators (voxprompt-laya-data,
mmBERT-base-Encoder + Laya-Entscheidungskopf) auf MLX, damit die App ohne PyTorch
auskommt. Das Modellverzeichnis erzeugt `voxprompt-laya-data/scripts/convert_mlx.py`:
config.json, weights.safetensors (fp16), tokenizer.json, reference.jsonl.

Eingabe ist derselbe Zustand wie im Training:
    {"app": "<Ziel-App>", "language": "de|en|mixed", "dictation": "<Transkript>"}
Ausgabe: Wahrscheinlichkeit, dass das Diktat ein Prompt ist (wie Laya `noul`,
temperaturskaliert).

Rechnet mit Batchgröße 1 ohne Padding; die Gewichte bleiben bis auf die große
Embedding-Tabelle in fp32 (Genauigkeit vor Speicher, zusammen ~0,9 GB).

Gerechnet wird standardmäßig auf der CPU: Auf dem M5 multipliziert die GPU fp32-Matrizen
nur auf ~1e-3 genau, über die 22 Encoder-Schichten weicht das Ergebnis dann um bis zu
0,85 Logit vom Original ab. Auf der CPU stimmt es auf 3e-4 (gemessen an 341 Testdiktaten,
voxprompt-laya-data reference.jsonl) bei ~60 ms pro Diktat, und die GPU bleibt für
Spracherkennung und Sprachmodell frei.

Herkunft: Modellaufbau und Entscheidungskopf (u. a. der Aufbau von Frage, [MASK]-Markern
und Optionen, vgl. `laya.common.build_head`) sind aus Laya von Convai Innovations
übertragen, https://github.com/NandhaKishorM/laya, lizenziert unter der Apache License 2.0
(Text: LICENSES/Apache-2.0.txt). Geändert: Neuimplementierung in MLX, nur Inferenz.
Der übrige Code dieser Datei steht wie die App unter der GPLv3.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn


# ---------------------------------------------------------------- Encoder (ModernBERT)
class _Embeddings(nn.Module):
    def __init__(self, vocab: int, d: int, eps: float) -> None:
        super().__init__()
        self.tok_embeddings = nn.Embedding(vocab, d)
        self.norm = nn.LayerNorm(d, eps=eps, bias=False)

    def __call__(self, ids: mx.array) -> mx.array:
        return self.norm(self.tok_embeddings(ids).astype(mx.float32))


class _Attention(nn.Module):
    def __init__(self, d: int, heads: int, theta: float, sliding: bool) -> None:
        super().__init__()
        self.Wqkv = nn.Linear(d, 3 * d, bias=False)
        self.Wo = nn.Linear(d, d, bias=False)
        self.heads, self.theta, self.sliding = heads, theta, sliding

    def __call__(self, x: mx.array, masks: dict) -> mx.array:
        B, L, D = x.shape
        hd = D // self.heads
        qkv = self.Wqkv(x).reshape(B, L, 3, self.heads, hd)
        q, k, v = (qkv[:, :, i].transpose(0, 2, 1, 3) for i in range(3))
        q = mx.fast.rope(q, hd, traditional=False, base=self.theta, scale=1.0, offset=0)
        k = mx.fast.rope(k, hd, traditional=False, base=self.theta, scale=1.0, offset=0)
        mask = masks["sliding"] if self.sliding else None
        o = mx.fast.scaled_dot_product_attention(q, k, v, scale=hd ** -0.5, mask=mask)
        return self.Wo(o.transpose(0, 2, 1, 3).reshape(B, L, D))


class _MLP(nn.Module):
    def __init__(self, d: int, inter: int) -> None:
        super().__init__()
        self.Wi = nn.Linear(d, 2 * inter, bias=False)
        self.Wo = nn.Linear(inter, d, bias=False)

    def __call__(self, x: mx.array) -> mx.array:
        a, g = mx.split(self.Wi(x), 2, axis=-1)
        return self.Wo(nn.gelu(a) * g)


class _EncoderLayer(nn.Module):
    def __init__(self, idx: int, cfg: dict) -> None:
        super().__init__()
        d, eps = cfg["hidden_size"], cfg["norm_eps"]
        kind = cfg["layer_types"][idx]
        # Wie ModernBERT: die erste Schicht hat keine attn_norm (Identity).
        self.attn_norm = nn.LayerNorm(d, eps=eps, bias=False) if idx > 0 else None
        self.attn = _Attention(d, cfg["num_attention_heads"], float(cfg["rope_theta"][kind]),
                               kind == "sliding_attention")
        self.mlp_norm = nn.LayerNorm(d, eps=eps, bias=False)
        self.mlp = _MLP(d, cfg["intermediate_size"])

    def __call__(self, x: mx.array, masks: dict) -> mx.array:
        h = self.attn_norm(x) if self.attn_norm is not None else x
        x = x + self.attn(h, masks)
        return x + self.mlp(self.mlp_norm(x))


class _Encoder(nn.Module):
    def __init__(self, cfg: dict) -> None:
        super().__init__()
        self.embeddings = _Embeddings(cfg["vocab_size"], cfg["hidden_size"], cfg["norm_eps"])
        self.layers = [_EncoderLayer(i, cfg) for i in range(len(cfg["layer_types"]))]
        self.final_norm = nn.LayerNorm(cfg["hidden_size"], eps=cfg["norm_eps"], bias=False)
        self.window = int(cfg["sliding_window"])

    def __call__(self, ids: mx.array) -> mx.array:
        L = ids.shape[1]
        masks = {"sliding": None}
        if L > self.window + 1:
            # bidirektionales Fenster: |i - j| <= sliding_window (wie transformers)
            pos = mx.arange(L)
            allowed = mx.abs(pos[:, None] - pos[None, :]) <= self.window
            masks["sliding"] = mx.where(allowed, 0.0, -mx.inf).astype(mx.float32)
        x = self.embeddings(ids)
        for layer in self.layers:
            x = layer(x, masks)
        return self.final_norm(x)


# ---------------------------------------------------------------- Laya-Kopf
class _HeadAttention(nn.Module):
    """nn.MultiheadAttention (gepackte in_proj-Gewichte), wie in torch."""

    def __init__(self, d: int, heads: int) -> None:
        super().__init__()
        self.in_proj_weight = mx.zeros((3 * d, d))
        self.in_proj_bias = mx.zeros((3 * d,))
        self.out_proj = nn.Linear(d, d)
        self.heads = heads

    def __call__(self, x: mx.array) -> mx.array:
        B, L, D = x.shape
        hd = D // self.heads
        qkv = x @ self.in_proj_weight.T + self.in_proj_bias
        q, k, v = (t.reshape(B, L, self.heads, hd).transpose(0, 2, 1, 3) for t in mx.split(qkv, 3, axis=-1))
        o = mx.fast.scaled_dot_product_attention(q, k, v, scale=hd ** -0.5)
        return self.out_proj(o.transpose(0, 2, 1, 3).reshape(B, L, D))


class _HeadLayer(nn.Module):
    """nn.TransformerEncoderLayer(norm_first=True, activation=relu)."""

    def __init__(self, d: int, heads: int) -> None:
        super().__init__()
        self.self_attn = _HeadAttention(d, heads)
        self.linear1 = nn.Linear(d, 4 * d)
        self.linear2 = nn.Linear(4 * d, d)
        self.norm1 = nn.LayerNorm(d, eps=1e-5)
        self.norm2 = nn.LayerNorm(d, eps=1e-5)

    def __call__(self, x: mx.array) -> mx.array:
        x = x + self.self_attn(self.norm1(x))
        return x + self.linear2(nn.relu(self.linear1(self.norm2(x))))


class _DecisionModel(nn.Module):
    def __init__(self, cfg: dict) -> None:
        super().__init__()
        enc = cfg["encoder"]
        d = enc["hidden_size"]
        self.encoder = _Encoder(enc)
        self.type_emb = nn.Embedding(3, d)
        self.head = [_HeadLayer(d, max(1, d // 64)) for _ in range(cfg["head_layers"])]
        self.scorer = nn.Sequential(nn.LayerNorm(d, eps=1e-5), nn.Linear(d, d), nn.GELU(), nn.Linear(d, 1))
        self.qtype = int(cfg["qtype"])

    def __call__(self, ids: mx.array, markers: mx.array) -> mx.array:
        h = self.encoder(ids) + self.type_emb.weight[self.qtype]
        for layer in self.head:
            h = layer(h)
        return self.scorer(h[0, markers]).squeeze(-1)  # Logits pro Option


# ---------------------------------------------------------------- Laufzeit
class Laya:
    """Lädt das MLX-Laya und beantwortet: ist dieses Diktat ein Prompt?"""

    def __init__(self, model_dir: str | Path, device: str = "cpu") -> None:
        from voxprompt import mlxmem

        mlxmem.limit_cache()
        from tokenizers import Tokenizer

        self.device = mx.cpu if device == "cpu" else mx.gpu

        self.dir = Path(model_dir).expanduser()
        self.cfg = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        if self.cfg.get("format") != "voxprompt-laya-mlx":
            raise ValueError(f"{self.dir} ist kein voxprompt-laya-mlx-Modell")
        self.tok = Tokenizer.from_file(str(self.dir / "tokenizer.json"))
        self.model = _DecisionModel(self.cfg)
        weights = mx.load(str(self.dir / "weights.safetensors"))
        weights = {k: v if "tok_embeddings" in k else v.astype(mx.float32) for k, v in weights.items()}
        self.model.load_weights(list(weights.items()), strict=True)
        self.model.eval()
        mx.eval(self.model.parameters())
        self._head_ids, self._markers = self._build_head()
        self._lock = threading.Lock()

    def _encode(self, text: str, max_length: int | None = None) -> list[int]:
        ids = self.tok.encode(text, add_special_tokens=False).ids
        return ids[:max_length] if max_length else ids

    def _build_head(self) -> tuple[list[int], list[int]]:
        """[CLS] <Frage> [SEP] [MASK] opt0 [MASK] opt1 [SEP] — wie laya.common.build_head."""
        t = self.cfg["tokens"]
        mask_text = t["mask_text"]
        head_max = self.cfg["head_max_len"]
        head = self._encode(self.cfg["question_text"].replace(mask_text, " "))
        opts = [[t["mask"]] + self._encode(" " + o.replace(mask_text, " "), 48) for o in self.cfg["options"]]
        budget = head_max - sum(len(o) for o in opts)
        if budget < 16:
            per = max(4, (head_max - 16) // max(1, len(opts)))
            opts = [o[:per] for o in opts]
            budget = head_max - sum(len(o) for o in opts)
        ids = [t["cls"]] + head[: max(8, budget)] + [t["sep"]]
        markers = []
        for o in opts:
            markers.append(len(ids))
            ids.extend(o)
        ids.append(t["sep"])
        return ids, markers

    def serialize_state(self, app: str, language: str, dictation: str) -> str:
        values = {"app": app, "language": language, "dictation": dictation}
        state = {k: values[k] for k in self.cfg.get("state_keys", list(values))}
        return json.dumps(state, ensure_ascii=False)

    def encode_state(self, state_text: str) -> tuple[list[int], list[int]]:
        t = self.cfg["tokens"]
        max_len = self.cfg["max_len"]
        room = max(0, max_len - len(self._head_ids) - 1)
        st = self._encode(state_text.replace(t["mask_text"], " "))[:room]
        return (self._head_ids + st + [t["sep"]])[:max_len], list(self._markers)

    def logits(self, ids: list[int], markers: list[int]) -> list[float]:
        # mx.stream statt set_default_device: gilt nur hier, nicht für die anderen
        # MLX-Nutzer im Prozess (Spracherkennung, Sprachmodell).
        with self._lock, mx.stream(self.device):
            out = self.model(mx.array([ids]), mx.array(markers))
            mx.eval(out)
        return [float(x) for x in out.tolist()]

    def p_prompt(self, app: str, language: str, dictation: str) -> float:
        """Wahrscheinlichkeit (0..1), dass das Diktat als Prompt an eine KI gemeint ist."""
        ids, markers = self.encode_state(self.serialize_state(app, language, dictation))
        z = [x / self.cfg["temperature"] for x in self.logits(ids, markers)]
        m = max(z)
        e = [pow(2.718281828459045, x - m) for x in z]
        return e[1] / sum(e)


# App-Name, mit dem Laya v2 „ohne App“ trainiert ist (voxprompt-laya-data, scripts/build_v2.py).
UNKNOWN_APP = "unbekannt"


def blend(p_app: float, p_text: float, app_weight: float) -> float:
    """Mischt Laya mit App und Laya ohne App: app_weight = Anteil der App an der Entscheidung.

    Gemischt wird in Logits (Log-Odds), nicht in Wahrscheinlichkeiten: Ist Laya ohne App sicher
    (p_text nahe 0 oder 1), kann die App die Entscheidung nur kippen, wenn sie selbst ebenso
    sicher ist und ihr Anteil groß genug. 1.0 = nur mit App (bisheriges Verhalten), 0.0 = nur Text.
    """
    import math

    w = min(1.0, max(0.0, app_weight))

    def logit(p: float) -> float:
        p = min(1 - 1e-6, max(1e-6, p))
        return math.log(p / (1 - p))

    return 1 / (1 + math.exp(-(w * logit(p_app) + (1 - w) * logit(p_text))))
