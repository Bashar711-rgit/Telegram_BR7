"""Arabic-aware text -> SVG path conversion (HarfBuzz shaping + font outlines).

Text is turned into vector paths so that the costumes look identical on every
computer, whether or not it has an Arabic font installed.
"""
import re
import uharfbuzz as hb
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen

_FONTS = {}


def _font(path):
    if path not in _FONTS:
        blob = hb.Blob.from_file_path(path)
        face = hb.Face(blob)
        hbfont = hb.Font(face)
        tt = TTFont(path)
        _FONTS[path] = (hbfont, tt, tt.getGlyphSet(), face.upem)
    return _FONTS[path]


BOLD = None
SEMI = None


def set_fonts(bold, semi):
    global BOLD, SEMI
    BOLD, SEMI = bold, semi


_LTR_RUN = re.compile(r"[0-9A-Za-z]+(?:[.,][0-9]+)*")


def _runs(text):
    """Split a line into (string, direction) runs in *logical* order."""
    runs, pos = [], 0
    for m in _LTR_RUN.finditer(text):
        if m.start() > pos:
            runs.append((text[pos:m.start()], "rtl"))
        runs.append((m.group(), "ltr"))
        pos = m.end()
    if pos < len(text):
        runs.append((text[pos:], "rtl"))
    has_arabic = any(d == "rtl" and re.search(r"[\u0600-\u06FF]", s) for s, d in runs)
    if not has_arabic:
        return [(text, "ltr")], "ltr"
    return runs, "rtl"


def _shape(text, direction, fontpath):
    hbfont, tt, gs, upem = _font(fontpath)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.direction = direction
    buf.script = "Arab" if direction == "rtl" else "Latn"
    buf.language = "ar"
    hb.shape(hbfont, buf, {"kern": True, "liga": True})
    order = tt.getGlyphOrder()
    out = []
    for info, p in zip(buf.glyph_infos, buf.glyph_positions):
        out.append((order[info.codepoint], p.x_advance, p.x_offset, p.y_offset))
    return out


def layout(text, size, fontpath=None):
    fontpath = fontpath or BOLD
    _, _, _, upem = _font(fontpath)
    runs, base = _runs(text)
    if base == "rtl":
        runs = list(reversed(runs))
    glyphs = []
    for s, d in runs:
        glyphs.extend(_shape(s, d, fontpath))
    scale = size / upem
    width = sum(g[1] for g in glyphs) * scale
    return glyphs, scale, width


def text_width(text, size, fontpath=None):
    return layout(text, size, fontpath)[2]


def text_d(text, x, y, size, anchor="middle", fontpath=None):
    """Return SVG path data of `text` with its baseline at y."""
    fontpath = fontpath or BOLD
    _, _, gs, _ = _font(fontpath)
    glyphs, scale, width = layout(text, size, fontpath)
    if anchor == "middle":
        cx = x - width / 2
    elif anchor == "end":
        cx = x - width
    else:
        cx = x
    pen = SVGPathPen(gs)
    for name, adv, xo, yo in glyphs:
        tp = TransformPen(pen, (scale, 0, 0, -scale, cx + xo * scale, y - yo * scale))
        gs[name].draw(tp)
        cx += adv * scale
    return pen.getCommands()


def text_svg(text, x, y, size, fill="#fff", stroke=None, stroke_w=0,
             anchor="middle", fontpath=None, extra=""):
    d = text_d(text, x, y, size, anchor, fontpath)
    parts = []
    if stroke:
        parts.append(f'<path d="{d}" fill="{stroke}" stroke="{stroke}" '
                     f'stroke-width="{stroke_w}" stroke-linejoin="round" {extra}/>')
    parts.append(f'<path d="{d}" fill="{fill}" {extra}/>')
    return "".join(parts)
