"""Erzeugt Icon-Assets für voxprompt (Phase 2, Schritt 3).

- `placeholder`: ein 1024x1024 App-Icon (weißes Mikrofon auf farbigem Rounded-Square),
  nur als Platzhalter, falls noch kein eigenes assets/icon.png existiert.
- `template`: das monochrome Menüleisten-Template-Icon (schwarzes Mikrofon + Alpha,
  transparenter Hintergrund) als assets/menubar_*_template.tiff (1x + 2x in einer Datei).

Nutzt Pillow (Dev-Abhängigkeit). Aufruf: `python scripts/gen_assets.py <placeholder|template>`.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def _draw_microphone(img: Image.Image, color: tuple[int, int, int, int]) -> None:
    """Zeichnet ein zentriertes Mikrofon-Glyph in der Bildmitte (skaliert mit der Größe)."""
    w, h = img.size
    s = min(w, h)
    cx = w / 2
    d = ImageDraw.Draw(img)
    lw = max(2, round(s * 0.045))

    # Mikrofonkörper (Kapsel)
    body_w = s * 0.26
    body_h = s * 0.42
    top = h * 0.16
    d.rounded_rectangle(
        [cx - body_w / 2, top, cx + body_w / 2, top + body_h],
        radius=body_w / 2,
        fill=color,
    )

    # Bügel (U-Bogen) um den unteren Teil des Körpers
    arc_w = s * 0.46
    arc_top = top + body_h * 0.18
    arc_bot = top + body_h * 1.06
    d.arc(
        [cx - arc_w / 2, arc_top, cx + arc_w / 2, arc_bot],
        start=20,
        end=160,
        fill=color,
        width=lw,
    )

    # Ständer (Linie nach unten) + Fuß
    stem_top = arc_bot - lw / 2
    stem_bot = stem_top + s * 0.13
    d.line([cx, stem_top, cx, stem_bot], fill=color, width=lw)
    foot_w = s * 0.24
    d.line([cx - foot_w / 2, stem_bot, cx + foot_w / 2, stem_bot], fill=color, width=lw)


def _draw_waveform(img: Image.Image, color: tuple[int, int, int, int]) -> None:
    """Aufnahme: fünf abgerundete Pegelbalken (wie die macOS-Diktier-Anzeige)."""
    w, h = img.size
    s = min(w, h)
    d = ImageDraw.Draw(img)
    bar_w = s * 0.12
    gap = s * 0.065
    heights = (0.30, 0.56, 0.74, 0.56, 0.30)
    total = len(heights) * bar_w + (len(heights) - 1) * gap
    x = (w - total) / 2
    for rel in heights:
        bh = s * rel
        top = (h - bh) / 2
        d.rounded_rectangle([x, top, x + bar_w, top + bh], radius=bar_w / 2, fill=color)
        x += bar_w + gap


def _draw_thought_cloud(img: Image.Image, color: tuple[int, int, int, int]) -> None:
    """Verarbeitung: Denkwolke (Wolke aus Kreisen + zwei kleine Blasen unten links)."""
    w, h = img.size
    s = min(w, h)
    d = ImageDraw.Draw(img)

    def circle(cx: float, cy: float, r: float) -> None:
        d.ellipse([(cx - r) * s, (cy - r) * s, (cx + r) * s, (cy + r) * s], fill=color)

    # Wolkenkörper: flacher Sockel + drei Bögen oben
    d.rounded_rectangle([0.20 * s, 0.38 * s, 0.86 * s, 0.62 * s], radius=0.12 * s, fill=color)
    circle(0.36, 0.40, 0.14)
    circle(0.55, 0.32, 0.17)
    circle(0.72, 0.43, 0.13)
    # Gedankenblasen
    circle(0.25, 0.73, 0.065)
    circle(0.14, 0.85, 0.04)


def _center(img: Image.Image) -> Image.Image:
    """Schiebt den sichtbaren Teil des Glyphs genau in die Bildmitte.

    macOS zentriert das ganze Bild in der Menüleiste, nicht das Glyph darin: sitzt das
    Glyph im Bild zu hoch (das Mikrofon hatte oben 3, unten 5 px Rand), steht es
    auch in der Leiste zu hoch. Maßgeblich ist der Begrenzungsrahmen des Glyphs.
    """
    box = img.getchannel("A").getbbox()
    if box is None:
        return img
    left, top, right, bottom = box
    dx = round((img.width - (left + right)) / 2)
    dy = round((img.height - (top + bottom)) / 2)
    if not dx and not dy:
        return img
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.paste(img, (dx, dy))
    return out


def _render(draw, size: int, color=(0, 0, 0, 255), oversample: int = 8) -> Image.Image:
    """Zeichnet in hoher Auflösung, zentriert und verkleinert (glatte Kanten wie Systemsymbole).

    Zentriert wird in der hohen Auflösung, also auf 1/oversample Pixel genau.
    """
    big = Image.new("RGBA", (size * oversample, size * oversample), (0, 0, 0, 0))
    draw(big, color)
    return _center(big).resize((size, size), Image.LANCZOS)


def make_placeholder() -> None:
    size = 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # Vertikaler Verlauf (Indigo -> Violett) auf abgerundetem Quadrat.
    top_c = (99, 102, 241)   # indigo-500
    bot_c = (139, 92, 246)   # violet-500
    grad = Image.new("RGBA", (1, size))
    for y in range(size):
        t = y / (size - 1)
        grad.putpixel(
            (0, y),
            (
                round(top_c[0] + (bot_c[0] - top_c[0]) * t),
                round(top_c[1] + (bot_c[1] - top_c[1]) * t),
                round(top_c[2] + (bot_c[2] - top_c[2]) * t),
                255,
            ),
        )
    grad = grad.resize((size, size))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=round(size * 0.225), fill=255
    )
    img.paste(grad, (0, 0), mask)
    _draw_microphone(img, (255, 255, 255, 255))
    out = ASSETS / "icon.png"
    img.save(out)
    print(f"Platzhalter-App-Icon: {out}")


MENUBAR_PT = 20   # rumps zeigt Menüleisten-Icons mit 20 x 20 Punkt an


def make_template() -> None:
    """Menüleisten-Templates: je ein TIFF mit 1x- (20 px) und 2x-Fassung (40 px, Retina).

    rumps lädt genau eine Datei und skaliert sie auf 20 x 20 Punkt. Ein PNG mit 22 px wurde auf Retina-Displays
    deshalb hochskaliert und wirkte pixelig; die @2x-PNGs nutzte rumps nie. Ein TIFF mit beiden Auflösungen
    (tiffutil -cathidpicheck) lässt macOS die passende wählen. Schwarzes Glyph + Alpha; macOS färbt
    Template-Bilder selbst um. Gezeichnet wird 8-fach überabgetastet, damit die Kanten glatt sind.
    """
    import subprocess
    import tempfile

    for stem, draw in (("menubar_template", _draw_microphone),
                       ("menubar_recording_template", _draw_waveform),
                       ("menubar_thinking_template", _draw_thought_cloud)):
        with tempfile.TemporaryDirectory() as tmp:
            one, two = Path(tmp) / f"{stem}.png", Path(tmp) / f"{stem}@2x.png"
            _render(draw, MENUBAR_PT).save(one, dpi=(72, 72))
            _render(draw, MENUBAR_PT * 2).save(two, dpi=(144, 144))
            out = ASSETS / f"{stem}.tiff"
            subprocess.run(["tiffutil", "-cathidpicheck", str(one), str(two), "-out", str(out)],
                           check=True, capture_output=True)
        print(f"Menüleisten-Template ({MENUBAR_PT} + {MENUBAR_PT * 2} px): {out}")


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "placeholder":
        make_placeholder()
    elif what == "template":
        make_template()
    else:
        sys.exit("Aufruf: gen_assets.py <placeholder|template>")


if __name__ == "__main__":
    main()
