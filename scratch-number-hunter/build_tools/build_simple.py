"""صيّاد الأرقام: simplified sixth-grade version (no clones, no state variable)."""
import hashlib
import json
import re
import sys
import zipfile

import textpath as tp
tp.set_fonts("CairoBold.ttf", "CairoSemi.ttf")
import art
import sounds
from blocks import *  # noqa

OUT = sys.argv[1] if len(sys.argv) > 1 else "number_hunter_simple.sb3"
assets = {}

# ------------------------------------------------------------------ names
V_SCORE, V_TIME, V_LIVES, V_SPEED = "النقاط", "الوقت", "القلوب", "السرعة"
V_N1, V_N2, V_ANS, V_PLACE = "العدد الأول", "العدد الثاني", "الجواب", "مكان الصحيح"
GLOBALS = {V_SCORE: 0, V_TIME: 60, V_LIVES: 3, V_SPEED: 1.5, V_N1: 2, V_N2: 2, V_ANS: 4, V_PLACE: 1}
global_ids = {n: f"var_{i}" for i, n in enumerate(GLOBALS)}

B_START, B_NEWQ, B_SHOW = "ابدأ اللعب", "سؤال جديد", "أظهر النجوم"
B_RIGHT, B_WRONG, B_MISSED, B_WIN, B_LOSE = "إجابة صحيحة", "إجابة خاطئة", "فاتتك الإجابة", "فوز", "خسارة"
BROADCASTS = [B_START, B_NEWQ, B_SHOW, B_RIGHT, B_WRONG, B_MISSED, B_WIN, B_LOSE]
bc_ids = {n: f"bc_{i}" for i, n in enumerate(BROADCASTS)}
SHIP = "المركبة"


def stop_others():
    return Blk("control_stop", fields={"STOP_OPTION": "other scripts in sprite"},
               mutation={"tagName": "mutation", "children": [], "hasnext": "true"})


# ------------------------------------------------------------------ assets
def svg_costume(name, svgtext, cx=None, cy=None):
    data = svgtext.encode("utf-8")
    md5 = hashlib.md5(data).hexdigest()
    assets[f"{md5}.svg"] = data
    w = float(re.search(r'width="([\d.]+)"', svgtext).group(1))
    h = float(re.search(r'height="([\d.]+)"', svgtext).group(1))
    return {"name": name, "bitmapResolution": 1, "dataFormat": "svg", "assetId": md5,
            "md5ext": f"{md5}.svg", "rotationCenterX": w / 2 if cx is None else cx,
            "rotationCenterY": h / 2 if cy is None else cy}


def wav_sound(name, gen):
    data, n = gen()
    md5 = hashlib.md5(data).hexdigest()
    assets[f"{md5}.wav"] = data
    return {"name": name, "assetId": md5, "dataFormat": "wav", "format": "", "rate": sounds.RATE,
            "sampleCount": n, "md5ext": f"{md5}.wav"}


def make_target(name, scripts, costumes, snds, local_vars=None, is_stage=False, layer=0,
                visible=False, x=0, y=0, size=100):
    local_vars = local_vars or {}
    local_ids = {n: f"lv_{name}_{i}" for i, n in enumerate(local_vars)}
    ctx = Ctx(global_ids, local_ids, bc_ids)
    ypos = 0
    for s in scripts:
        ctx.script(s, 0, ypos)
        ypos += count(s) * 48 + 80
    variables = ({global_ids[n]: [n, v] for n, v in GLOBALS.items()} if is_stage
                 else {local_ids[n]: [n, v] for n, v in local_vars.items()})
    t = {"isStage": is_stage, "name": name, "variables": variables, "lists": {},
         "broadcasts": {bc_ids[n]: n for n in BROADCASTS} if is_stage else {},
         "blocks": ctx.blocks, "comments": ctx.comments, "currentCostume": 0,
         "costumes": costumes, "sounds": snds, "volume": 100, "layerOrder": layer}
    if is_stage:
        t.update({"tempo": 60, "videoTransparency": 50, "videoState": "on", "textToSpeechLanguage": None})
    else:
        t.update({"visible": visible, "x": x, "y": y, "size": size, "direction": 90,
                  "draggable": False, "rotationStyle": "don't rotate"})
    return t


def end_scripts(*extra):
    """When the game ends (win or lose): hide and stop this sprite's other scripts."""
    return [[when_recv(B_WIN), hide(), *extra, stop_others()],
            [when_recv(B_LOSE), hide(), *extra, stop_others()]]


# ================================================================== STAGE
stage_scripts = [
    [commented(when_flag(), "عند الضغط على العلم الأخضر تظهر شاشة البداية"),
     backdrop("البداية"), hide_var(V_SCORE), hide_var(V_TIME), stop_sounds()],
    [commented(when_recv(B_START), "بداية اللعب: تجهيز المتغيرات ثم العد التنازلي للوقت"),
     backdrop("اللعب"), set_var(V_SCORE, 0), set_var(V_LIVES, 3), set_var(V_TIME, 60), set_var(V_SPEED, 1.5),
     show_var(V_SCORE), show_var(V_TIME), broadcast(B_NEWQ),
     repeat_until(eq(Var(V_TIME), 0), [wait(1), change_var(V_TIME, -1)]),
     broadcast(B_LOSE)],
    [commented(when_recv(B_START), "موسيقى الخلفية أثناء اللعب"),
     forever([play_wait("موسيقى")])],
    [commented(when_recv(B_WIN), "شاشة الفوز (إيقاف المؤقت والموسيقى)"),
     stop_others(), stop_sounds(), backdrop("الفوز"), hide_var(V_TIME), play("فوز")],
    [commented(when_recv(B_LOSE), "شاشة الخسارة"),
     stop_others(), stop_sounds(), backdrop("الخسارة"), hide_var(V_TIME), play("خسارة")],
]
stage = make_target(
    "Stage", stage_scripts,
    [svg_costume("البداية", art.backdrop_start(), 240, 180),
     svg_costume("اللعب", art.backdrop_play(), 240, 180),
     svg_costume("الفوز", art.backdrop_win(), 240, 180),
     svg_costume("الخسارة", art.backdrop_lose(), 240, 180)],
    [wav_sound("موسيقى", sounds.music), wav_sound("فوز", sounds.win), wav_sound("خسارة", sounds.lose)],
    is_stage=True)

# ================================================================== SHIP
ship_scripts = [
    [when_flag(), hide()],
    [commented(when_recv(B_START), "التحكم بالمركبة: الأسهم، أو الضغط والسحب بالفأرة أو بالإصبع على الهاتف"),
     goto(0, -128), show(),
     forever([
         if_(mouse_down(), [set_x(mouse_x())]),
         if_(key("right arrow"), [change_x(7)]),
         if_(key("left arrow"), [change_x(-7)]),
         if_(gt(x_pos(), 200), [set_x(200)]),
         if_(lt(x_pos(), -200), [set_x(-200)]),
     ])],
    [when_recv(B_RIGHT), play("صح")],
    [when_recv(B_WRONG), play("خطأ")],
    [when_recv(B_MISSED), play("خطأ")],
] + end_scripts()
ship = make_target(SHIP, ship_scripts, [svg_costume("المركبة", art.ship(0))],
                   [wav_sound("صح", sounds.correct), wav_sound("خطأ", sounds.wrong)],
                   layer=5, x=0, y=-128)

# ================================================================== QUESTION BOARD
board_scripts = [
    [when_flag(), hide()],
    [when_recv(B_START), goto(0, 145), set_size(80), show()],
    [commented(when_recv(B_NEWQ), "سؤال ضرب عشوائي، واختيار مكان عشوائي للإجابة الصحيحة (1 أو 2 أو 3)"),
     set_var(V_N1, rand(2, 9)), set_var(V_N2, rand(2, 9)),
     set_var(V_ANS, mul(Var(V_N1), Var(V_N2))),
     set_var(V_PLACE, rand(1, 3)),
     broadcast(B_SHOW)],
] + end_scripts()
board = make_target("لوحة السؤال", board_scripts, [svg_costume("اللوحة", art.board())], [],
                    layer=6, x=0, y=145, size=80)


def digit_sprite(name, var, x, layer):
    scripts = [
        [when_flag(), hide()],
        [commented(when_recv(B_SHOW), "رقم المظهر يساوي العدد، فيظهر العدد على اللوحة"),
         costume(Var(var)), goto(x, 145), show()],
    ] + end_scripts()
    return make_target(name, scripts, [svg_costume(str(n), art.digit(n)) for n in range(1, 10)], [],
                       layer=layer, x=x, y=145, size=80)


digit1 = digit_sprite("الرقم الأول", V_N1, -66, 7)
digit2 = digit_sprite("الرقم الثاني", V_N2, 1, 8)

# ================================================================== 3 STARS
MINE = "رقمي"
STAR_STYLES = [("#fff3a8", "#ffb800", "#c26d00"), ("#ffd1e3", "#ff5d8f", "#b0204f"), ("#c9f6ff", "#2bb6e0", "#1b6f8f")]


def star_sprite(k, x, wrong_value, layer):
    name = f"النجمة {k}"
    fall = [
        commented(when_recv(B_SHOW),
                  f"النجمة {k}: إذا كان مكان الصحيح = {k} تحمل الجواب الصحيح، وإلا تحمل إجابة خاطئة. ثم تسقط للأسفل"),
        if_else(eq(Var(V_PLACE), k), [set_var(MINE, Var(V_ANS))], [set_var(MINE, wrong_value)]),
        goto(x, 60), show(), say(Var(MINE)),
        repeat_until(lt(y_pos(), -150), [
            change_y(mul(Var(V_SPEED), -1)),
            if_(touching(SHIP), [
                hide(),
                if_else(eq(Var(MINE), Var(V_ANS)), [
                    change_var(V_SCORE, 10), change_var(V_SPEED, 0.25),
                    if_else(eq(Var(V_SCORE), 100), [broadcast(B_WIN)],
                            [broadcast(B_RIGHT), broadcast(B_NEWQ)]),
                ], [
                    change_var(V_LIVES, -1), broadcast(B_WRONG),
                    if_(eq(Var(V_LIVES), 0), [broadcast(B_LOSE)]),
                ]),
                stop_this(),
            ]),
        ]),
        hide(),
        if_(eq(Var(MINE), Var(V_ANS)), [
            change_var(V_LIVES, -1), broadcast(B_MISSED),
            if_else(eq(Var(V_LIVES), 0), [broadcast(B_LOSE)], [broadcast(B_NEWQ)]),
        ]),
    ]
    c1, c2, edge = STAR_STYLES[k - 1]
    scripts = [[when_flag(), hide()], fall] + end_scripts()
    return make_target(name, scripts, [svg_costume("نجمة", art.plain_star(c1, c2, edge))], [],
                       {MINE: 0}, layer=layer, x=x, y=60, size=70)


star1 = star_sprite(1, -150, add(Var(V_ANS), Var(V_N2)), 2)   # (العدد الأول + 1) × العدد الثاني
star2 = star_sprite(2, 0, sub(Var(V_ANS), Var(V_N2)), 3)      # (العدد الأول − 1) × العدد الثاني
star3 = star_sprite(3, 150, add(Var(V_ANS), 1), 4)            # الجواب + 1

# ================================================================== HEARTS
hearts_scripts = [
    [when_flag(), hide()],
    [commented(when_recv(B_START), "عرض صورة القلوب المتبقية: اسم المظهر = قلب + عدد القلوب"),
     goto(-178, 95), show(), forever([costume(join("قلب", Var(V_LIVES)))])],
] + end_scripts()
hearts = make_target("عداد القلوب", hearts_scripts,
                     [svg_costume(f"قلب{n}", art.hearts(n)) for n in range(4)], [],
                     layer=1, x=-178, y=95)

# ================================================================== ROBOT
robot_scripts = [
    [commented(when_flag(), "روبو: الشخصية المساعدة التي تشجّع اللاعبة"),
     goto(-195, -133), set_size(85), costume("عادي"), say(""), show()],
    [when_recv(B_START), goto(208, 130), set_size(58), costume("عادي"), say("")],
    [when_recv(B_RIGHT), say_for("أحسنتِ", 1)],
    [when_recv(B_WRONG), say_for("انتبهي، إجابة خاطئة", 1)],
    [when_recv(B_MISSED), say_for("فاتتكِ الإجابة الصحيحة", 1)],
    [when_recv(B_WIN), goto(-190, -130), set_size(90), costume("سعيد"), say("رائع، أنتِ بطلة الأرقام")],
    [when_recv(B_LOSE), goto(-190, -130), set_size(90), costume("عادي"), say("تدرّبي أكثر وستنجحين")],
]
robot = make_target("روبو", robot_scripts, [svg_costume("عادي", art.robot(False)), svg_costume("سعيد", art.robot(True))],
                    [], layer=9, visible=True, x=-195, y=-133, size=85)

# ================================================================== SCORE CARD
card_scripts = [
    [when_flag(), hide()],
    [commented(when_recv(B_WIN), "عرض مجموع النقاط في النهاية: اسم المظهر = نتيجة + النقاط"),
     goto(0, 15), costume(join("نتيجة", Var(V_SCORE))), show()],
    [when_recv(B_LOSE), goto(0, 15), costume(join("نتيجة", Var(V_SCORE))), show()],
    [when_recv(B_START), hide()],
]
card = make_target("بطاقة النتيجة", card_scripts,
                   [svg_costume(f"نتيجة{s}", art.score_card(s)) for s in range(0, 101, 10)], [],
                   layer=10, x=0, y=15)

# ================================================================== BUTTON
button_scripts = [
    [commented(when_flag(), "زر البدء يكبر عندما يلمسه مؤشر الفأرة"),
     costume("ابدأ"), goto(0, -135), show(),
     forever([if_else(touching("_mouse_"), [set_size(110)], [set_size(100)])])],
    [commented(when_clicked(), "عند الضغط على الزر تبدأ اللعبة"), play("نقرة"), hide(), broadcast(B_START)],
    [when_recv(B_WIN), costume("إعادة"), wait(1), show()],
    [when_recv(B_LOSE), costume("إعادة"), wait(1), show()],
]
button = make_target("زر البدء", button_scripts,
                     [svg_costume("ابدأ", art.button("ابدئي اللعب", "#4be08f", "#169c52")),
                      svg_costume("إعادة", art.button("العبي مرة أخرى", "#ffae5c", "#e8651a"))],
                     [wav_sound("نقرة", sounds.click)], layer=11, visible=True, x=0, y=-135)


def monitor(name, x, y):
    return {"id": global_ids[name], "mode": "default", "opcode": "data_variable",
            "params": {"VARIABLE": name}, "spriteName": None, "value": GLOBALS[name],
            "width": 0, "height": 0, "x": x, "y": y, "visible": False,
            "sliderMin": 0, "sliderMax": 100, "isDiscrete": True}


project = {
    "targets": [stage, star1, star2, star3, ship, board, digit1, digit2, hearts, robot, card, button],
    "monitors": [monitor(V_SCORE, 5, 5), monitor(V_TIME, 5, 33)],
    "extensions": [],
    "meta": {"semver": "3.0.0", "vm": "0.2.0", "agent": ""},
}
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("project.json", json.dumps(project, ensure_ascii=False))
    for n, data in assets.items():
        z.writestr(n, data)
print("wrote", OUT, "sprites:", len(project["targets"]) - 1, "costumes:", sum(len(t["costumes"]) for t in project["targets"]),
      "blocks (without menus):", sum(1 for t in project["targets"] for b in t["blocks"].values() if not b["shadow"]))
