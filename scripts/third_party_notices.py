"""Erzeugt THIRD_PARTY_NOTICES.txt für das .app-Bundle.

MIT, BSD, Apache, MPL und LGPL verlangen, dass ihr Lizenztext mitgeliefert wird, wenn
die Software als Programm weitergegeben wird. Dieses Skript schaut nach, was im fertigen
Bundle wirklich steckt (Pakete in lib/python3.x und in python3xx.zip), ordnet die
Import-Namen den installierten Distributionen der Build-Umgebung zu und schreibt deren
Lizenzangabe und Lizenztexte in eine Datei. Dazu kommen Python selbst und die
mitgelieferten nativen Bibliotheken (libsndfile, PortAudio).

Aufruf (macht build_app.sh nach dem Build):
    uv run python scripts/third_party_notices.py dist/voxprompt.app [Ausgabedatei]
"""

from __future__ import annotations

import importlib.metadata as md
import sys
import sysconfig
import zipfile
from pathlib import Path

LICENSE_HINTS = ("LICEN", "COPYING", "NOTICE", "AUTHORS")

# Die App selbst steht unter der GPL (LICENSE im Repo); Build-Werkzeuge gehören nicht dazu.
SKIP = {"voxprompt", "py2app", "pip"}

# Natives, das nicht über eine Python-Distribution erfasst wird.
EXTRA_NATIVE = [
    ("libsndfile (in _soundfile_data, über soundfile)", "LGPL-2.1-or-later", "_soundfile_data/COPYING"),
    ("PortAudio (in _sounddevice_data, über sounddevice)", "MIT", "_sounddevice_data/portaudio-binaries/README.md"),
]


# Pakete, die ihren Lizenztext nicht mitliefern: Lizenz laut Projekt und Rechteinhaber.
FALLBACK = {
    "pyobjc-framework-ApplicationServices": ("MIT", "Copyright 2002-2026 Ronald Oussoren and the PyObjC contributors"),
    "sentencepiece": ("Apache-2.0", "Copyright Google LLC"),
    "tokenizers": ("Apache-2.0", "Copyright The Hugging Face team"),
}

MIT_TEXT = """Permission is hereby granted, free of charge, to any person obtaining a copy of this software
and associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE."""


def apache_text() -> str:
    """Vollständiger Apache-2.0-Text aus einem Paket, das ihn mitliefert (huggingface-hub)."""
    for f in md.distribution("huggingface-hub").files or []:
        if "LICENSE" in f.name.upper():
            text = Path(f.locate()).read_text(encoding="utf-8").strip()
            if "Apache License" in text:
                return text
    raise SystemExit("Apache-2.0-Text nicht gefunden (huggingface-hub ohne LICENSE?)")


def fallback_text(name: str) -> str | None:
    if name not in FALLBACK:
        return None
    spdx, holder = FALLBACK[name]
    if spdx == "MIT":
        return f"MIT License\n\n{holder}\n\n{MIT_TEXT}"
    return f"{holder}\n\nLicensed under the Apache License, Version 2.0:\n\n{apache_text()}"


def bundle_lib_dir(app: Path) -> Path:
    libs = sorted((app / "Contents" / "Resources" / "lib").glob("python3.*"))
    dirs = [p for p in libs if p.is_dir()]
    if not dirs:
        raise SystemExit(f"Kein lib/python3.x im Bundle {app}")
    return dirs[0]


def top_level_names(lib: Path) -> set[str]:
    """Import-Namen der obersten Ebene im Bundle (Ordner, Module, Einträge im Zip)."""
    names: set[str] = set()
    for p in lib.iterdir():
        names.add(p.name.split(".")[0])
    for z in lib.parent.glob("python3*.zip"):
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                first = n.split("/")[0]
                if not first.endswith(".dist-info"):
                    names.add(first.split(".")[0])
    return names


def license_of(dist: md.Distribution) -> str:
    meta = dist.metadata
    expr = meta.get("License-Expression")
    if expr:
        return expr
    lic = (meta.get("License") or "").strip()
    if lic and len(lic) < 80 and "\n" not in lic:
        return lic
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or []
                   if c.startswith("License ::")]
    return "; ".join(classifiers) or "siehe Lizenztext"


def license_texts(dist: md.Distribution) -> list[tuple[str, str]]:
    out = []
    for f in dist.files or []:
        name = f.name.upper()
        if any(h in name for h in LICENSE_HINTS) and not name.endswith((".PY", ".PYC")):
            try:
                text = Path(f.locate()).read_text(encoding="utf-8", errors="replace")
            except (OSError, FileNotFoundError):
                continue
            if text.strip():
                out.append((str(f), text.strip()))
    if not out:
        # Ältere Pakete: vollständiger Lizenztext steht im Metadatenfeld License.
        lic = (dist.metadata.get("License") or "").strip()
        if "\n" in lic or len(lic) >= 80:
            out.append(("METADATA: License", lic))
    return out


def python_license() -> str:
    for base in (Path(sysconfig.get_paths()["stdlib"]), Path(sys.base_prefix)):
        for cand in (base / "LICENSE.txt", base / "LICENSE"):
            if cand.is_file():
                return cand.read_text(encoding="utf-8", errors="replace").strip()
    return "Python Software Foundation License Version 2 (https://docs.python.org/3/license.html)"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    app = Path(sys.argv[1])
    lib = bundle_lib_dir(app)
    out_path = Path(sys.argv[2]) if len(sys.argv) > 2 else app / "Contents" / "Resources" / "THIRD_PARTY_NOTICES.txt"

    names = top_level_names(lib)
    mapping = md.packages_distributions()
    dist_names: set[str] = set()
    for n in names:
        for d in mapping.get(n, []):
            dist_names.add(d)
    # mlx ist ein Namespace-Paket; die nativen Teile liefert mlx-metal mit.
    if "mlx" in names:
        dist_names.update(d for d in ("mlx", "mlx-metal") if _installed(d))
    dist_names = {d for d in dist_names if d.lower() not in SKIP}

    dists = sorted((md.distribution(d) for d in dist_names), key=lambda d: d.metadata["Name"].lower())
    missing: list[str] = []
    parts: list[str] = []
    summary: list[str] = []
    for d in dists:
        name, ver, lic = d.metadata["Name"], d.version, license_of(d)
        summary.append(f"  {name} {ver}: {lic}")
        texts = license_texts(d)
        if not texts and (fb := fallback_text(name)):
            texts = [("Lizenz laut Projekt", fb)]
        if not texts:
            missing.append(name)
        body = "\n\n".join(f"--- {fn} ---\n{t}" for fn, t in texts) or f"(kein Lizenztext im Paket; Lizenz: {lic})"
        parts.append(f"{'=' * 78}\n{name} {ver}\nLizenz: {lic}\n{'=' * 78}\n\n{body}\n")

    for title, lic, rel in EXTRA_NATIVE:
        p = lib / rel
        summary.append(f"  {title}: {lic}")
        text = p.read_text(encoding="utf-8", errors="replace").strip() if p.is_file() else f"(Lizenz: {lic})"
        parts.append(f"{'=' * 78}\n{title}\nLizenz: {lic}\n{'=' * 78}\n\n{text}\n")

    summary.append(f"  Python {sys.version.split()[0]}: PSF-2.0")
    parts.append(f"{'=' * 78}\nPython {sys.version.split()[0]}\nLizenz: PSF-2.0\n{'=' * 78}\n\n{python_license()}\n")

    header = (
        "VoxPrompt – Lizenzen der mitgelieferten Software\n"
        "VoxPrompt itself: GNU General Public License v3.0, https://github.com/MainzelMennchen/voxprompt\n\n"
        "Die Sprachmodelle werden beim ersten Start getrennt von Hugging Face geladen und stehen unter\n"
        "eigenen Lizenzen (siehe die Modellkarten). Spracherkennung: NVIDIA Parakeet TDT 0.6B v3\n"
        "(https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3), CC BY 4.0\n"
        "(https://creativecommons.org/licenses/by/4.0/), MLX-Umwandlung von mlx-community.\n\n"
        "This app bundles the following third-party software:\n\n"
        + "\n".join(summary) + "\n\n"
    )
    out_path.write_text(header + "\n".join(parts), encoding="utf-8")
    print(f"{out_path}: {len(dists)} Pakete + {len(EXTRA_NATIVE)} native Bibliotheken + Python")
    if missing:
        print("Ohne Lizenzdatei im Paket (nur Lizenzangabe):", ", ".join(missing))


def _installed(name: str) -> bool:
    try:
        md.distribution(name)
        return True
    except md.PackageNotFoundError:
        return False


if __name__ == "__main__":
    main()
