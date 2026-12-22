#!/usr/bin/env bash
# Baut die eigenständige dist/voxprompt.app mit py2app (Phase 2, Schritt 4).
# Eigener Build mit der Dev-Config (lokale Modelle, Auto-Modus):
#   VOXPROMPT_BUNDLE_CONFIG=config.toml ./scripts/build_app.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# Icons sicherstellen (App-Icon + Menüleisten-Template).
if [[ ! -f assets/voxprompt.icns ]]; then
  echo "==> Icons fehlen, erzeuge sie ..."
  "$ROOT/scripts/make_icons.sh"
fi

echo "==> Sauberer Build (build/ und dist/ entfernen) ..."
rm -rf build dist

echo "==> py2app-Build (das dauert einige Minuten, kopiert native MLX-Libs) ..."
uv run python setup.py py2app

# mlx ist ein Namespace-Paket (kein __init__.py) und wird von modulegraph nicht
# erfasst -> hier verbatim ins Bundle kopieren (inkl. lib/*.dylib + mlx.metallib).
echo "==> Kopiere mlx (Namespace-Paket, native Libs + Metal-Shader) ins Bundle ..."
SITEPKG="$(uv run python -c 'import os,mlx_lm; print(os.path.dirname(os.path.dirname(mlx_lm.__file__)))')"
LIBDIR="$(echo "$ROOT"/dist/voxprompt.app/Contents/Resources/lib/python3.*)"
if [[ ! -d "$SITEPKG/mlx" ]]; then echo "FEHLER: mlx nicht in $SITEPKG"; exit 1; fi
if [[ ! -d "$LIBDIR" ]]; then echo "FEHLER: Bundle-lib-Verzeichnis nicht gefunden: $LIBDIR"; exit 1; fi
cp -R "$SITEPKG/mlx" "$LIBDIR/mlx"
# Metal-Shader-Datei muss vorhanden sein, sonst läuft keine GPU-Inferenz.
if [[ ! -f "$LIBDIR/mlx/lib/mlx.metallib" ]]; then
  echo "FEHLER: mlx.metallib fehlt im Bundle!"; exit 1
fi
echo "    mlx kopiert nach $LIBDIR/mlx (metallib vorhanden)."

# Lizenztexte aller mitgelieferten Pakete (MIT/BSD/Apache/LGPL verlangen das bei der
# Weitergabe als Programm). Liegt in Resources, das Menü „Lizenzen …" öffnet sie.
echo "==> Erzeuge THIRD_PARTY_NOTICES.txt ..."
uv run python scripts/third_party_notices.py dist/voxprompt.app

# py2app signiert das Bundle, BEVOR mlx und die Lizenztexte hineinkopiert werden ->
# die Signatur passt danach nicht mehr ("a sealed resource is missing or invalid").
# Aus dem Internet geladen meldet macOS so eine App als "beschädigt". Deshalb zum
# Schluss neu versiegeln (ohne Apple-Zertifikat; mit Developer ID signiert danach
# scripts/sign_app.sh) und das Ergebnis prüfen.
#
# Gibt es im Schlüsselbund ein lokales Signierzertifikat (Name in VOXPROMPT_SIGN_IDENTITY, Standard
# "voxprompt Lokal", selbst signiert, verlässt den Mac nie), wird damit signiert. Dann erkennt macOS
# jeden neuen Build als dieselbe App, und Bedienungshilfen/Mikrofon/Eingabeüberwachung bleiben erteilt.
# Ad hoc hängt die Freigabe am Hash des einzelnen Builds und ist nach jedem Build weg.
IDENTITY_NAME="${VOXPROMPT_SIGN_IDENTITY:-voxprompt Lokal}"
IDENTITY=$(security find-identity -p codesigning 2>/dev/null \
  | awk -v n="\"$IDENTITY_NAME\"" 'index($0, n) {print $2; exit}')
if [ -n "$IDENTITY" ]; then
  echo "==> Versiegle das Bundle neu (lokales Zertifikat \"$IDENTITY_NAME\") ..."
  codesign --force --deep --sign "$IDENTITY" dist/voxprompt.app
else
  echo "==> Versiegle das Bundle neu (Ad-hoc-Signatur; Berechtigungen nach dem Build neu erteilen) ..."
  codesign --force --deep --sign - dist/voxprompt.app
fi
codesign --verify --deep --strict dist/voxprompt.app
echo "    Signatur gültig."

echo
echo "==> Fertig: $ROOT/dist/voxprompt.app"
du -sh dist/voxprompt.app 2>/dev/null || true
