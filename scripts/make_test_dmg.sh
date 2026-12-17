#!/usr/bin/env bash
# Baut aus dist/voxprompt.app ein Test-DMG mit Datensammlung für Tester (nicht zum
# Veröffentlichen): Kopie der App, in deren gebündelter config.toml das Diktat-Protokoll
# mit Audio (~/voxprompt_data) und das Markier-Kürzel ⌃⌥F eingeschaltet sind, dazu
# packaging/Testversion-Liesmich.txt. dist/voxprompt.app und das Repo bleiben unverändert.
#
# Voraussetzung: ./scripts/build_app.sh und create-dmg (brew install create-dmg).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

APP="dist/voxprompt.app"
DMG="dist/voxprompt-test-datensammlung.dmg"
README="packaging/Testversion-Liesmich.txt"
[[ -d "$APP" ]] || { echo "FEHLER: $APP fehlt, zuerst ./scripts/build_app.sh"; exit 1; }
command -v create-dmg >/dev/null || { echo "FEHLER: create-dmg fehlt"; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/"
cp "$README" "$STAGE/Liesmich.txt"
CFG="$STAGE/voxprompt.app/Contents/Resources/config.toml"

uv run python - "$CFG" <<'EOF'
import sys, tomllib
p = sys.argv[1]
s = open(p, encoding="utf-8").read()
repl = {
    '# Diktat-Protokoll: in der verteilten App aus (enthält alles Diktierte).\ndictation_log = ""':
        '# Diktat-Protokoll: in DIESER Testversion eingeschaltet, nur lokal auf diesem Mac.\n'
        'dictation_log = "~/voxprompt_data/dictations.jsonl"\n'
        '# Aufnahmen zusätzlich als WAV in ~/voxprompt_data/audio/ (gut 30 KB pro Sekunde).\n'
        'save_audio = true',
    'flag_last = ""': 'flag_last = "<ctrl>+<alt>+f"  # Testversion: Markieren eingeschaltet',
}
for old, new in repl.items():
    if s.count(old) != 1:
        sys.exit(f"FEHLER: Stelle nicht eindeutig in config.toml: {old[:50]!r}")
    s = s.replace(old, new)
open(p, "w", encoding="utf-8").write(s)
c = tomllib.loads(s)
assert c["logging"]["dictation_log"] and c["logging"]["save_audio"] is True
assert c["hotkeys"]["flag_last"] == "<ctrl>+<alt>+f"
print("config.toml der Testversion:", c["logging"])
EOF

codesign --force --deep --sign - "$STAGE/voxprompt.app"
codesign --verify --deep --strict "$STAGE/voxprompt.app"

rm -f "$DMG"
create-dmg --volname "voxprompt" --volicon assets/voxprompt.icns \
  --window-pos 200 120 --window-size 640 440 --icon-size 110 \
  --icon "voxprompt.app" 160 180 --hide-extension "voxprompt.app" \
  --app-drop-link 480 180 --icon "Liesmich.txt" 320 330 \
  --no-internet-enable "$DMG" "$STAGE" || echo "Hinweis: create-dmg meldete einen Fehlercode, prüfe Ergebnis ..."
[[ -f "$DMG" ]] || { echo "FEHLER: DMG wurde nicht erzeugt."; exit 1; }
hdiutil verify "$DMG" >/dev/null
echo
echo "==> Fertig: $ROOT/$DMG (nicht veröffentlichen, nur direkt an Tester geben)"
du -sh "$DMG"
