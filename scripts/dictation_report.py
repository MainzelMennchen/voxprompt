#!/usr/bin/env python3
"""Auswertung des Diktat-Protokolls (~/voxprompt_data/dictations.jsonl).

  uv run python scripts/dictation_report.py            # Übersicht
  uv run python scripts/dictation_report.py --days 7   # nur die letzten 7 Tage
  uv run python scripts/dictation_report.py --show 30  # mehr Korrekturen/Markierungen zeigen

Zeigt: Umfang und Status, Laya-Entscheidungen und Korrekturquote pro Kategorie,
Apps/Webseiten ohne eigene Kategorie (Kandidaten für neue Zuordnungen oder
Kategorien), die letzten Korrekturen und markierten Ergebnisse, Laufzeiten.
"""

from __future__ import annotations

import argparse
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from voxprompt import dictlog  # noqa: E402
from voxprompt.context import GENERIC_BROWSER  # noqa: E402

DEFAULT_LOG = "~/voxprompt_data/dictations.jsonl"


def _short(text: str | None, n: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.0f} %" if b else "–"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--days", type=int, default=0, help="nur die letzten N Tage (0 = alles)")
    ap.add_argument("--show", type=int, default=15, help="wie viele Korrekturen/Markierungen zeigen")
    args = ap.parse_args()

    path = Path(args.log).expanduser()
    events = dictlog.read(path)
    if args.days:
        since = datetime.now().astimezone() - timedelta(days=args.days)
        events = [e for e in events if datetime.fromisoformat(e["ts"]) >= since]
    rows = dictlog.merged(events)
    if not rows:
        print(f"Keine Diktate in {path}.")
        return

    status = Counter(r.get("status") for r in rows)
    ok = [r for r in rows if r.get("status") in ("ok", "llm_error")]
    print(f"Diktat-Protokoll: {path}")
    print(f"Zeitraum: {rows[0]['ts'][:16]} bis {rows[-1]['ts'][:16]}")
    print(f"Diktate: {len(rows)} | " + ", ".join(f"{k}: {v}" for k, v in status.most_common()))
    audio_dir = path.parent / "audio"
    if audio_dir.exists():
        files = list(audio_dir.glob("*.wav"))
        print(f"Audio: {len(files)} Dateien, {sum(f.stat().st_size for f in files) / 1e6:.0f} MB")

    decided = [r for r in ok if r.get("laya") and r["laya"].get("p_prompt") is not None]
    corrected = [r for r in ok if r["corrections"]]
    flagged = [r for r in ok if r["flagged"]]
    print(f"\nLaya: {len(decided)} Entscheidungen, davon Prompt {_pct(sum(r['mode'] == 'prompt' for r in decided), len(decided))}"
          f" | korrigiert: {len(corrected)} ({_pct(len(corrected), len(ok))})"
          f" | markiert: {len(flagged)} ({_pct(len(flagged), len(ok))})")
    # Labels für Laya v2: endgültige Entscheidung (nach Korrektur)
    final = Counter(r["final_mode"] for r in ok)
    print(f"Endgültig (nach Korrekturen): Prompt {final.get('prompt', 0)}, Bereinigt {final.get('cleanup', 0)}")

    by_cat: dict[str, list] = defaultdict(list)
    for r in ok:
        by_cat[(r.get("target") or {}).get("category") or "?"].append(r)
    print(f"\n{'Kategorie':22s} {'n':>4s} {'Prompt':>7s} {'korr.':>6s} {'mark.':>6s} {'p median':>9s}")
    for cat, rs in sorted(by_cat.items(), key=lambda kv: -len(kv[1])):
        ps = [r["laya"]["p_prompt"] for r in rs if r.get("laya") and r["laya"].get("p_prompt") is not None]
        print(f"{cat:22s} {len(rs):4d} {_pct(sum(r['mode'] == 'prompt' for r in rs), len(rs)):>7s}"
              f" {sum(1 for r in rs if r['corrections']):6d} {sum(r['flagged'] for r in rs):6d}"
              f" {statistics.median(ps) if ps else float('nan'):9.2f}")

    # Kandidaten für neue Zuordnungen/Kategorien: alles, was bei „Browser (allgemein)“ landet
    unknown = Counter()
    for r in by_cat.get(GENERIC_BROWSER, []):
        t = r.get("target") or {}
        label = f"Webseite {t['url_host']}" if t.get("url_host") else (
            f"App {t.get('name')} ({t.get('bundle_id')})" if t.get("bundle_id") else "unbekannt")
        unknown[label] += 1
    if unknown:
        print(f"\nOhne eigene Kategorie (landen bei „{GENERIC_BROWSER}“):")
        for label, n in unknown.most_common(20):
            print(f"  {n:4d}  {label}")

    if corrected:
        print(f"\nKorrekturen (letzte {args.show}): Laya -> du")
        for r in corrected[-args.show:]:
            cat = (r.get("target") or {}).get("category", "?")
            p = (r.get("laya") or {}).get("p_prompt")
            print(f"  {r['ts'][:16]}  {cat:20s} {r['mode']:>7s} -> {r['final_mode']:7s} p={p}  „{_short(r['transcript'])}“")

    if flagged:
        print(f"\nMarkiert als schlecht (letzte {args.show}):")
        for r in flagged[-args.show:]:
            print(f"  {r['ts'][:16]}  {r['final_mode']}  „{_short(r['transcript'], 70)}“")
            print(f"  {'':16s}  -> „{_short(r['final_output'], 70)}“")

    def med(key: str) -> str:
        vals = [r["timings"][key] for r in ok if key in (r.get("timings") or {})]
        return f"{statistics.median(vals):.2f} s" if vals else "–"

    print(f"\nZeiten (Median): Erkennung {med('transcribe_s')}, Laya {med('decide_s')}, "
          f"Sprachmodell {med('llm_s')}, gesamt {med('total_s')}")


if __name__ == "__main__":
    main()
