"""Vector artwork (SVG) for the game 'صيّاد الأرقام'."""
import math
import random
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen
import textpath as tp

NAVY = "#0b1d51"
PURPLE = "#3a1c71"
DARK = "#1b0f3b"
YELLOW = "#ffd23f"
PINK = "#ff5d8f"
CYAN = "#3ddcff"
GREEN = "#36d07a"
ORANGE = "#ff8c32"


def svg(w, h, body, defs=""):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}"><defs>{defs}</defs>{body}</svg>')


def text_bounds(text, size, fontpath=None):
    fontpath = fontpath or tp.BOLD
    _, _, gs, _ = tp._font(fontpath)
    glyphs, scale, width = tp.layout(text, size, fontpath)
    pen = BoundsPen(gs)
    cx = 0
    for name, adv, xo, yo in glyphs:
        gs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, cx + xo * scale, -yo * scale)))
        cx += adv * scale
    return pen.bounds  # xmin, ymin, xmax, ymax relative to (left, baseline)


def centered_text(text, cx, cy, size, fill="#fff", stroke=None, stroke_w=0, fontpath=None):
    """Draw text whose ink bounding box is centred on (cx, cy)."""
    xmin, ymin, xmax, ymax = text_bounds(text, size, fontpath)
    x = cx - (xmin + xmax) / 2
    y = cy - (ymin + ymax) / 2
    return tp.text_svg(text, x, y, size, fill, stroke, stroke_w, anchor="start", fontpath=fontpath)


def starfield(w, h, n, seed, ymax=None):
    rnd = random.Random(seed)
    ymax = ymax or h
    out = []
    for _ in range(n):
        x, y = rnd.uniform(0, w), rnd.uniform(0, ymax)
        r = rnd.choice([0.7, 1, 1, 1.3, 1.8])
        o = rnd.uniform(0.45, 1)
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="#fff" opacity="{o:.2f}"/>')
    # a few sparkles
    for _ in range(6):
        x, y = rnd.uniform(20, w - 20), rnd.uniform(10, ymax - 10)
        s = rnd.uniform(4, 7)
        out.append(sparkle(x, y, s, "#fff7c2"))
    return "".join(out)


def sparkle(x, y, s, color):
    pts = [(x, y - s), (x + s * .25, y - s * .25), (x + s, y), (x + s * .25, y + s * .25),
           (x, y + s), (x - s * .25, y + s * .25), (x - s, y), (x - s * .25, y - s * .25)]
    return '<polygon points="%s" fill="%s"/>' % (" ".join(f"{a:.1f},{b:.1f}" for a, b in pts), color)


def star_points(cx, cy, ro, ri, n=5, rot=-90):
    pts = []
    for i in range(n * 2):
        r = ro if i % 2 == 0 else ri
        a = math.radians(rot + i * 180 / n)
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return " ".join(f"{a:.1f},{b:.1f}" for a, b in pts)


def ringed_planet(cx, cy, r, c1, c2, ring):
    gid = f"pl{int(cx)}{int(cy)}"
    defs = (f'<radialGradient id="{gid}" cx="35%" cy="30%" r="75%">'
            f'<stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/></radialGradient>')
    body = (f'<ellipse cx="{cx}" cy="{cy}" rx="{r*1.9}" ry="{r*0.45}" fill="none" stroke="{ring}" '
            f'stroke-width="5" opacity="0.55" transform="rotate(-15 {cx} {cy})"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="url(#{gid})"/>'
            f'<path d="M{cx-r*1.9:.1f},{cy:.1f} A{r*1.9:.1f},{r*0.45:.1f} 0 0 0 {cx+r*1.9:.1f},{cy:.1f}" '
            f'fill="none" stroke="{ring}" stroke-width="5" transform="rotate(-15 {cx} {cy})"/>')
    return defs, body


def bg_gradient(gid, top, bottom):
    return (f'<linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="{top}"/><stop offset="1" stop-color="{bottom}"/></linearGradient>')


# ------------------------------------------------------------------ backdrops
def backdrop_start(h=360):
    dy = (h - 360) / 2
    defs = bg_gradient("bg", "#0a1446", "#4b1f7a")
    d2, planet = ringed_planet(420, 52, 30, "#ffb37a", "#d9534f", "#ffe0a3")
    defs += d2
    body = f'<rect width="480" height="{h}" fill="url(#bg)"/>'
    body += starfield(480, h, int(90 * h / 360), 7)
    body += f'<g transform="translate(0,{dy})">'
    body += planet
    body += '<circle cx="40" cy="330" r="70" fill="#8e7cc3" opacity="0.35"/>'
    body += '<circle cx="62" cy="300" r="9" fill="#6a5aa8" opacity="0.5"/><circle cx="30" cy="285" r="6" fill="#6a5aa8" opacity="0.5"/>'
    # title
    body += tp.text_svg("صيّاد الأرقام", 240, 80, 56, YELLOW, DARK, 10)
    body += tp.text_svg("مغامرة جدول الضرب في الفضاء", 240, 112, 19, "#ffffff", DARK, 5, fontpath=tp.SEMI)
    # instructions panel
    body += '<rect x="58" y="124" width="364" height="152" rx="18" fill="#ffffff" fill-opacity="0.12" stroke="#3ddcff" stroke-width="2.5"/>'
    body += tp.text_svg("طريقة اللعب", 240, 150, 19, CYAN, DARK, 4)
    lines = [
        "حرّكي المركبة بالأسهم أو اسحبي بإصبعك على الشاشة",
        "التقطي النجمة التي تحمل ناتج الضرب الصحيح",
        "كل إجابة صحيحة تمنحكِ 10 نقاط",
        "اجمعي 100 نقطة قبل انتهاء 60 ثانية لتفوزي",
        "لديكِ 3 قلوب، والإجابة الخاطئة تُفقدكِ قلبًا",
    ]
    for i, line in enumerate(lines):
        y = 175 + i * 22
        body += f'<polygon points="{star_points(398, y - 5, 6.5, 2.8)}" fill="{YELLOW}"/>'
        body += tp.text_svg(line, 386, y, 14.5, "#ffffff", anchor="end", fontpath=tp.SEMI)
    body += '</g>'
    return svg(480, h, body, defs)


def backdrop_play(h=360):
    dy = h - 360
    defs = bg_gradient("bg", "#071036", "#2c1460")
    defs += ('<linearGradient id="gr" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#7b5cc4"/>'
             '<stop offset="1" stop-color="#3d2780"/></linearGradient>')
    d2, planet = ringed_planet(455, 250, 16, "#7ee8fa", "#2d7dd2", "#c8f4ff")
    defs += d2
    body = f'<rect width="480" height="{h}" fill="url(#bg)"/>'
    body += starfield(480, h, int(110 * h / 360), 21, h - 40)
    body += f'<circle cx="30" cy="{235 + dy * 0.6:.0f}" r="11" fill="#ff9e7a" opacity="0.8"/>'
    if dy:
        body += f'<circle cx="400" cy="{150 + dy * 0.35:.0f}" r="7" fill="#ffd23f" opacity="0.55"/>'
    body += f'<g transform="translate(0,{dy})">'
    body += planet
    # moon ground
    body += '<path d="M0,330 Q120,305 240,318 T480,322 L480,360 L0,360 Z" fill="url(#gr)"/>'
    for cx, cy, r in [(60, 340, 9), (170, 333, 6), (300, 344, 11), (410, 336, 7), (235, 352, 5)]:
        body += f'<ellipse cx="{cx}" cy="{cy}" rx="{r}" ry="{r*0.45}" fill="#2e1d66" opacity="0.7"/>'
    body += '</g>'
    return svg(480, h, body, defs)


def trophy(cx, cy, s=1.0):
    return (f'<g transform="translate({cx},{cy}) scale({s})">'
            '<path d="M-38,-40 H38 V-22 C38,2 20,14 0,14 C-20,14 -38,2 -38,-22 Z" fill="#ffd23f" stroke="#b8860b" stroke-width="3"/>'
            '<path d="M-38,-34 q-26,0 -22,20 q4,16 26,14" fill="none" stroke="#ffd23f" stroke-width="7"/>'
            '<path d="M38,-34 q26,0 22,20 q-4,16 -26,14" fill="none" stroke="#ffd23f" stroke-width="7"/>'
            '<rect x="-8" y="14" width="16" height="18" fill="#e0a800"/>'
            '<rect x="-26" y="30" width="52" height="12" rx="3" fill="#8b5a2b"/>'
            f'<polygon points="{star_points(0, -18, 13, 5.5)}" fill="#fff6c7"/>'
            '</g>')


def backdrop_win(h=360):
    dy = (h - 360) / 2
    defs = bg_gradient("bg", "#3a0f6e", "#c2185b")
    body = f'<rect width="480" height="{h}" fill="url(#bg)"/>'
    body += starfield(480, h, int(50 * h / 360), 33)
    rnd = random.Random(5)
    colors = [YELLOW, CYAN, GREEN, "#ffffff", ORANGE, "#b388ff"]
    for _ in range(int(70 * h / 360)):
        x, y = rnd.uniform(0, 480), rnd.uniform(0, h)
        if 70 < x < 410 and 30 + dy < y < 125 + dy:
            continue
        cw, ch = rnd.uniform(4, 9), rnd.uniform(8, 14)
        body += (f'<rect x="{x:.1f}" y="{y:.1f}" width="{cw:.1f}" height="{ch:.1f}" rx="1.5" '
                 f'fill="{rnd.choice(colors)}" transform="rotate({rnd.randint(0,180)} {x:.1f} {y:.1f})"/>')
    body += f'<g transform="translate(0,{dy})">'
    body += tp.text_svg("أحسنتِ! لقد فزتِ", 240, 78, 50, YELLOW, DARK, 10)
    body += tp.text_svg("أنتِ بطلة جدول الضرب", 240, 112, 22, "#ffffff", DARK, 5)
    body += trophy(405, 288, 1.0)
    body += '</g>'
    return svg(480, h, body, defs)


def backdrop_lose(h=360):
    dy = (h - 360) / 2
    defs = bg_gradient("bg", "#08122e", "#1f3b5a")
    body = f'<rect width="480" height="{h}" fill="url(#bg)"/>'
    body += starfield(480, h, int(80 * h / 360), 44)
    body += f'<g transform="translate(0,{dy})">'
    body += '<circle cx="420" cy="300" r="42" fill="#5d6d8c"/><circle cx="405" cy="288" r="9" fill="#4a5873"/>'
    body += '<circle cx="436" cy="314" r="12" fill="#4a5873"/><circle cx="428" cy="278" r="5" fill="#4a5873"/>'
    body += tp.text_svg("انتهت اللعبة", 240, 78, 52, "#ff8fa3", DARK, 10)
    body += tp.text_svg("لا بأس، حاولي مرة أخرى وستنجحين", 240, 112, 21, "#ffffff", DARK, 5)
    body += '</g>'
    return svg(480, h, body, defs)


# ------------------------------------------------------------------ sprites
def ship(tilt=0):
    """Player space-ship (110 x 90)."""
    defs = ('<linearGradient id="hull" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#e8ecf7"/>'
            '<stop offset="1" stop-color="#8f9bbf"/></linearGradient>'
            '<radialGradient id="dome" cx="40%" cy="35%" r="70%"><stop offset="0" stop-color="#c9f6ff"/>'
            '<stop offset="1" stop-color="#2bb6e0"/></radialGradient>')
    g = (f'<g transform="rotate({tilt} 55 50)">'
         '<path d="M40,68 L30,84 M70,68 L80,84" stroke="#5a6488" stroke-width="5" stroke-linecap="round"/>'
         '<path d="M28,40 a27,27 0 0 1 54,0 z" fill="url(#dome)" stroke="#1b6f8f" stroke-width="2.5"/>'
         '<circle cx="47" cy="30" r="6" fill="#ffffff" opacity="0.8"/>'
         '<ellipse cx="55" cy="52" rx="52" ry="16" fill="url(#hull)" stroke="#4b5580" stroke-width="3"/>'
         '<rect x="20" y="42" width="70" height="7" rx="3.5" fill="#ff5d8f"/>'
         '<circle cx="25" cy="56" r="4.5" fill="#ffd23f"/><circle cx="55" cy="60" r="4.5" fill="#3ddcff"/>'
         '<circle cx="85" cy="56" r="4.5" fill="#36d07a"/>'
         '</g>')
    return svg(110, 90, g, defs)


def number_star(n):
    defs = ('<radialGradient id="sg" cx="45%" cy="40%" r="65%"><stop offset="0" stop-color="#fff3a8"/>'
            '<stop offset="1" stop-color="#ffb800"/></radialGradient>')
    body = f'<polygon points="{star_points(48, 50, 46, 22)}" fill="url(#sg)" stroke="#c26d00" stroke-width="3" stroke-linejoin="round"/>'
    body += centered_text(str(n), 48, 53, 30 if n < 10 else 27, "#3a1c71", "#ffffff", 5)
    return svg(96, 96, body, defs)


def board():
    body = ('<rect x="3" y="3" width="250" height="78" rx="16" fill="#1b0f3b" fill-opacity="0.88" stroke="#3ddcff" stroke-width="3"/>'
            '<rect x="19" y="14" width="52" height="56" rx="10" fill="#ffffff" fill-opacity="0.1"/>'
            '<rect x="103" y="14" width="52" height="56" rx="10" fill="#ffffff" fill-opacity="0.1"/>')
    body += centered_text("×", 87, 42, 38, "#ff5d8f")
    body += centered_text("=", 172, 42, 38, "#ffffff")
    body += '<rect x="189" y="14" width="56" height="56" rx="10" fill="#ffd23f" fill-opacity="0.18" stroke="#ffd23f" stroke-width="2" stroke-dasharray="6 4"/>'
    body += centered_text("؟", 217, 42, 40, "#ffd23f")
    return svg(256, 84, body)


def digit(n):
    body = centered_text(str(n), 26, 28, 44, "#ffffff", "#3a1c71", 4)
    return svg(52, 56, body)


def robot(happy=False):
    """Helper robot 'روبو' (90 x 110)."""
    defs = ('<linearGradient id="rb" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#7fe3a6"/>'
            '<stop offset="1" stop-color="#25a45b"/></linearGradient>')
    body = ('<line x1="45" y1="14" x2="45" y2="4" stroke="#4b5580" stroke-width="3"/>'
            '<circle cx="45" cy="5" r="5" fill="#ff5d8f"/>'
            '<rect x="17" y="14" width="56" height="42" rx="14" fill="url(#rb)" stroke="#16683a" stroke-width="3"/>'
            '<rect x="25" y="22" width="40" height="24" rx="10" fill="#0f2a3f"/>')
    if happy:
        body += ('<path d="M31,36 q5,-7 10,0" stroke="#7ff7ff" stroke-width="3.5" fill="none" stroke-linecap="round"/>'
                 '<path d="M49,36 q5,-7 10,0" stroke="#7ff7ff" stroke-width="3.5" fill="none" stroke-linecap="round"/>')
    else:
        body += '<circle cx="36" cy="33" r="5.5" fill="#7ff7ff"/><circle cx="54" cy="33" r="5.5" fill="#7ff7ff"/>'
        body += '<circle cx="37.5" cy="31.5" r="2" fill="#fff"/><circle cx="55.5" cy="31.5" r="2" fill="#fff"/>'
    body += ('<path d="M38,50 q7,5 14,0" stroke="#16683a" stroke-width="3" fill="none" stroke-linecap="round"/>'
             '<rect x="25" y="60" width="40" height="34" rx="10" fill="url(#rb)" stroke="#16683a" stroke-width="3"/>'
             '<circle cx="45" cy="77" r="7" fill="#ffd23f" stroke="#b8860b" stroke-width="2"/>')
    if happy:
        body += ('<path d="M25,66 L10,48" stroke="#25a45b" stroke-width="7" stroke-linecap="round"/>'
                 '<path d="M65,66 L80,48" stroke="#25a45b" stroke-width="7" stroke-linecap="round"/>')
    else:
        body += ('<path d="M25,68 L13,84" stroke="#25a45b" stroke-width="7" stroke-linecap="round"/>'
                 '<path d="M65,68 L77,84" stroke="#25a45b" stroke-width="7" stroke-linecap="round"/>')
    body += ('<rect x="30" y="94" width="10" height="12" rx="3" fill="#4b5580"/>'
             '<rect x="50" y="94" width="10" height="12" rx="3" fill="#4b5580"/>')
    return svg(90, 110, body, defs)


def heart_path(cx, cy, s):
    return (f'M{cx},{cy+s*0.9} C{cx-s*1.6},{cy-s*0.1} {cx-s*0.9},{cy-s*1.3} {cx},{cy-s*0.45} '
            f'C{cx+s*0.9},{cy-s*1.3} {cx+s*1.6},{cy-s*0.1} {cx},{cy+s*0.9} Z')


def hearts(n):
    body = '<rect x="1" y="1" width="118" height="38" rx="12" fill="#1b0f3b" fill-opacity="0.75" stroke="#ff5d8f" stroke-width="2"/>'
    for i in range(3):
        cx = 25 + i * 35
        if i < n:
            body += f'<path d="{heart_path(cx, 21, 12)}" fill="#ff3b6b" stroke="#ffffff" stroke-width="2"/>'
        else:
            body += f'<path d="{heart_path(cx, 21, 12)}" fill="#4a3a6b" stroke="#8a7aa8" stroke-width="2"/>'
    return svg(120, 40, body)


def score_card(score):
    defs = ('<linearGradient id="sc" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#3ddcff"/>'
            '<stop offset="1" stop-color="#7b5cc4"/></linearGradient>')
    body = '<rect x="3" y="3" width="274" height="74" rx="20" fill="url(#sc)" stroke="#ffffff" stroke-width="3"/>'
    body += tp.text_svg(f"مجموع نقاطكِ: {score}", 140, 51, 30, "#ffffff", DARK, 6)
    return svg(280, 80, body, defs)


def button(label, c1, c2):
    defs = (f'<linearGradient id="bt" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{c1}"/>'
            f'<stop offset="1" stop-color="{c2}"/></linearGradient>')
    body = ('<rect x="4" y="8" width="192" height="52" rx="26" fill="#000" opacity="0.25"/>'
            '<rect x="4" y="3" width="192" height="52" rx="26" fill="url(#bt)" stroke="#ffffff" stroke-width="3"/>')
    body += centered_text(label, 100, 29, 25, "#ffffff", DARK, 5)
    return svg(200, 62, body, defs)


def plain_star(c1, c2, edge):
    """Answer star without a number (the number is shown with a 'say' block)."""
    defs = (f'<radialGradient id="sg" cx="45%" cy="40%" r="65%"><stop offset="0" stop-color="{c1}"/>'
            f'<stop offset="1" stop-color="{c2}"/></radialGradient>')
    body = (f'<polygon points="{star_points(48, 50, 46, 22)}" fill="url(#sg)" stroke="{edge}" '
            'stroke-width="3" stroke-linejoin="round"/>'
            '<circle cx="38" cy="44" r="4" fill="#3a1c71"/><circle cx="58" cy="44" r="4" fill="#3a1c71"/>'
            '<path d="M39,56 q9,8 18,0" stroke="#3a1c71" stroke-width="3" fill="none" stroke-linecap="round"/>')
    return svg(96, 96, body, defs)
