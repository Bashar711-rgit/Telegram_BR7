"""Builds 'صياد الأرقام' (Number Hunter) as a Scratch 3 .sb3 project."""
import hashlib
import json
import sys
import zipfile

import textpath as tp
tp.set_fonts("CairoBold.ttf", "CairoSemi.ttf")
import art
import sounds
from blocks import *  # noqa

OUT = sys.argv[1] if len(sys.argv) > 1 else "number_hunter.sb3"
assets = {}

# ------------------------------------------------------------------ names
PLAYING, START, OVER = "اللعب", "البداية", "النهاية"
V_SCORE, V_TIME, V_LIVES = "النقاط", "الوقت", "القلوب"
V_ANS, V_N1, V_N2, V_STATE, V_SPEED = "الجواب", "العدد الأول", "العدد الثاني", "حالة اللعبة", "السرعة"
V_H = "نصف الارتفاع"
B_START, B_NEWQ, B_LAUNCH = "ابدأ اللعب", "سؤال جديد", "أطلق النجوم"
B_RIGHT, B_WRONG, B_MISSED, B_WIN, B_LOSE = "إجابة صحيحة", "إجابة خاطئة", "فاتتك الإجابة", "فوز", "خسارة"
SHIP, STAR = "المركبة", "النجمة"

GLOBALS = {V_SCORE: 0, V_TIME: 60, V_LIVES: 3, V_ANS: 0, V_N1: 0, V_N2: 0, V_STATE: START, V_SPEED: 2, V_H: 180}
global_ids = {n: f"var_{i}" for i, n in enumerate(GLOBALS)}
BROADCASTS = [B_START, B_NEWQ, B_LAUNCH, B_RIGHT, B_WRONG, B_MISSED, B_WIN, B_LOSE]
bc_ids = {n: f"bc_{i}" for i, n in enumerate(BROADCASTS)}

playing = lambda: eq(Var(V_STATE), PLAYING)  # noqa
H = lambda: Var(V_H)  # noqa  (half of the stage height: 180 in normal Scratch)
top = lambda d: sub(H(), d)  # noqa  y measured down from the top edge
bottom = lambda d: sub(0, sub(H(), d))  # noqa  y measured up from the bottom edge


def bd(name):
    """Switch to the tall version of a backdrop when the stage is taller than normal."""
    return if_else(gt(H(), 180), [backdrop(name + " طويل")], [backdrop(name)])


# ------------------------------------------------------------------ assets
def svg_costume(name, svgtext, cx=None, cy=None):
    data = svgtext.encode("utf-8")
    md5 = hashlib.md5(data).hexdigest()
    assets[f"{md5}.svg"] = data
    import re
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


# ------------------------------------------------------------------ targets
def make_target(name, scripts, costumes, snds, local_vars=None, is_stage=False, layer=0,
                visible=False, x=0, y=0, size=100):
    local_vars = local_vars or {}
    local_ids = {n: f"lv_{name}_{i}" for i, n in enumerate(local_vars)}
    ctx = Ctx(global_ids, local_ids, bc_ids)
    ypos = 0
    for s in scripts:
        ctx.script(s, 0, ypos)
        ypos += count(s) * 48 + 80
    if is_stage:
        variables = {global_ids[n]: [n, v] for n, v in GLOBALS.items()}
    else:
        variables = {local_ids[n]: [n, v] for n, v in local_vars.items()}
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


# ================================================================== STAGE
stage_scripts = [
    [commented(when_flag(), "المنصة: تجهيز شاشة البداية عند الضغط على العلم الأخضر"),
     set_var(V_STATE, START), bd("البداية"), hide_var(V_SCORE), hide_var(V_TIME),
     stop_sounds(), set_volume(80)],
    [commented(when_flag(), "موسيقى الخلفية تعمل فقط أثناء اللعب"),
     forever([if_(playing(), [play_wait("موسيقى")])])],
    [commented(when_recv(B_START), "بداية جولة جديدة: تصفير النقاط وضبط الوقت والقلوب ثم تشغيل المؤقت"),
     bd("اللعب"), set_var(V_SCORE, 0), set_var(V_LIVES, 3), set_var(V_TIME, 60),
     show_var(V_SCORE), show_var(V_TIME), broadcast(B_NEWQ),
     repeat_until(not_(playing()), [
         wait(1),
         if_(playing(), [
             change_var(V_TIME, -1),
             if_(lt(Var(V_TIME), 1), [set_var(V_STATE, OVER), broadcast(B_LOSE)]),
         ]),
     ])],
    [commented(when_recv(B_WIN), "شاشة الفوز"),
     hide_var(V_TIME), hide_var(V_SCORE), bd("الفوز"), stop_sounds(), play("فوز")],
    [commented(when_recv(B_LOSE), "شاشة الخسارة (انتهاء الوقت أو القلوب)"),
     hide_var(V_TIME), hide_var(V_SCORE), bd("الخسارة"), stop_sounds(), play("خسارة")],
]
stage = make_target(
    "Stage", stage_scripts,
    [svg_costume("البداية", art.backdrop_start(), 240, 180),
     svg_costume("اللعب", art.backdrop_play(), 240, 180),
     svg_costume("الفوز", art.backdrop_win(), 240, 180),
     svg_costume("الخسارة", art.backdrop_lose(), 240, 180),
     svg_costume("البداية طويل", art.backdrop_start(640), 240, 320),
     svg_costume("اللعب طويل", art.backdrop_play(640), 240, 320),
     svg_costume("الفوز طويل", art.backdrop_win(640), 240, 320),
     svg_costume("الخسارة طويل", art.backdrop_lose(640), 240, 320)],
    [wav_sound("موسيقى", sounds.music), wav_sound("فوز", sounds.win), wav_sound("خسارة", sounds.lose)],
    is_stage=True)

# ================================================================== STAR (answers)
L_MINE, L_CLONE, L_W1, L_W2, L_LANE, L_GOOD, L_WN = "قيمتي", "نسخة", "خطأ1", "خطأ2", "المسار", "المسار الصحيح", "رقم الخطأ"
lose_life_check = if_(lt(Var(V_LIVES), 1), [set_var(V_STATE, OVER), broadcast(B_LOSE)])
star_scripts = [
    [commented(when_flag(), "النجمة الأصلية تبقى مخفية، وتصنع نسخًا تحمل الإجابات"),
     hide(), set_var(L_CLONE, 0), set_size(85)],
    [commented(when_recv(B_LAUNCH), "اختيار إجابتين خاطئتين مختلفتين، ثم توزيع 3 نجوم على 3 مسارات بترتيب عشوائي"),
     if_(eq(Var(L_CLONE), 0), [
         set_var(L_W1, Var(V_ANS)),
         repeat_until(and_(not_(eq(Var(L_W1), Var(V_ANS))), gt(Var(L_W1), 0)), [
             set_var(L_W1, add(Var(V_ANS), rand(-10, 10)))]),
         set_var(L_W2, Var(V_ANS)),
         repeat_until(and_(and_(not_(eq(Var(L_W2), Var(V_ANS))), not_(eq(Var(L_W2), Var(L_W1)))),
                           gt(Var(L_W2), 0)), [
             set_var(L_W2, add(Var(V_ANS), rand(-10, 10)))]),
         set_var(L_GOOD, rand(1, 3)), set_var(L_LANE, 1), set_var(L_WN, 1),
         repeat(3, [
             if_else(eq(Var(L_LANE), Var(L_GOOD)), [set_var(L_MINE, Var(V_ANS))], [
                 if_else(eq(Var(L_WN), 1), [set_var(L_MINE, Var(L_W1))], [set_var(L_MINE, Var(L_W2))]),
                 change_var(L_WN, 1)]),
             goto(sub(mul(Var(L_LANE), 150), 300), top(85)),
             create_clone(),
             change_var(L_LANE, 1),
         ]),
     ])],
    [commented(when_clone(), "كل نسخة تسقط للأسفل؛ إذا لمست المركبة نفحص هل رقمها هو الجواب الصحيح"),
     set_var(L_CLONE, 1), costume(Var(L_MINE)), set_effect("COLOR", mul(rand(0, 5), 30)), show(),
     repeat_until(or_(lt(y_pos(), bottom(15)), not_(playing())), [
         change_y(sub(0, Var(V_SPEED))),
         if_(touching(SHIP), [
             if_else(eq(Var(L_MINE), Var(V_ANS)), [
                 change_var(V_SCORE, 10),
                 if_else(gt(Var(V_SCORE), 99), [set_var(V_STATE, OVER), broadcast(B_WIN)],
                         [broadcast(B_RIGHT), broadcast(B_NEWQ)]),
             ], [
                 change_var(V_LIVES, -1), broadcast(B_WRONG), lose_life_check,
             ]),
             delete_clone(),
         ]),
     ]),
     if_(and_(eq(Var(L_MINE), Var(V_ANS)), playing()), [
         change_var(V_LIVES, -1), broadcast(B_MISSED),
         if_else(lt(Var(V_LIVES), 1), [set_var(V_STATE, OVER), broadcast(B_LOSE)], [broadcast(B_NEWQ)]),
     ]),
     delete_clone()],
    [commented(when_recv(B_NEWQ), "عند ظهور سؤال جديد تُحذف نجوم السؤال السابق"),
     if_(eq(Var(L_CLONE), 1), [delete_clone()])],
    [when_recv(B_WIN), if_else(eq(Var(L_CLONE), 1), [delete_clone()], [hide()])],
    [when_recv(B_LOSE), if_else(eq(Var(L_CLONE), 1), [delete_clone()], [hide()])],
]
star = make_target(STAR, star_scripts, [svg_costume(str(n), art.number_star(n)) for n in range(1, 100)], [],
                   {L_MINE: 0, L_CLONE: 0, L_W1: 0, L_W2: 0, L_LANE: 1, L_GOOD: 1, L_WN: 1},
                   layer=2, x=0, y=95, size=85)

# ================================================================== SHIP (player)
ship_scripts = [
    [when_flag(), hide()],
    [commented(when_recv(B_START), "التحكم بالمركبة: اللمس أو السحب بالفأرة يضع المركبة تحت الإصبع مباشرة (يعمل على الهاتف)، أو السهم الأيمن والأيسر. مع منعها من الخروج من الشاشة"),
     goto(0, bottom(52)), costume("عادي"), set_size(100), clear_effects(), show(),
     repeat_until(not_(playing()), [
         if_else(mouse_down(), [set_x(mouse_x()), costume("عادي")], [
             if_else(key("right arrow"), [change_x(7), costume("يمين")], [
                 if_else(key("left arrow"), [change_x(-7), costume("يسار")], [costume("عادي")])])]),
         if_(gt(x_pos(), 200), [set_x(200)]),
         if_(lt(x_pos(), -200), [set_x(-200)]),
     ])],
    [commented(when_recv(B_RIGHT), "مؤثر صوتي وحركي عند الإجابة الصحيحة"),
     play("صح"), set_size(115), wait(0.15), set_size(100)],
    [commented(when_recv(B_WRONG), "مؤثر صوتي ووميض عند الإجابة الخاطئة"),
     play("خطأ"), repeat(3, [set_effect("GHOST", 60), wait(0.08), set_effect("GHOST", 0), wait(0.08)])],
    [when_recv(B_MISSED), play("خطأ")],
    [when_recv(B_WIN), hide()],
    [when_recv(B_LOSE), hide()],
]
ship = make_target(SHIP, ship_scripts,
                   [svg_costume("عادي", art.ship(0)), svg_costume("يمين", art.ship(8)),
                    svg_costume("يسار", art.ship(-8))],
                   [wav_sound("صح", sounds.correct), wav_sound("خطأ", sounds.wrong)],
                   layer=3, x=0, y=-128)

# ================================================================== QUESTION BOARD
board_scripts = [
    [when_flag(), hide(), goto(0, 135)],
    [when_recv(B_START), goto(0, top(45)), show()],
    [commented(when_recv(B_NEWQ), "توليد سؤال ضرب عشوائي وحساب الجواب. تزداد السرعة كلما زادت النقاط، وتتناسب مع ارتفاع الساحة (نصف الارتفاع = 180 في Scratch العادي)"),
     if_(playing(), [
         set_var(V_N1, rand(2, 9)), set_var(V_N2, rand(1, 9)),
         set_var(V_ANS, mul(Var(V_N1), Var(V_N2))),
         set_var(V_SPEED, mul(add(1.5, div(Var(V_SCORE), 40)), add(1, div(sub(H(), 180), 220)))),
         broadcast(B_LAUNCH)])],
    [when_recv(B_WIN), hide()],
    [when_recv(B_LOSE), hide()],
]
board = make_target("لوحة السؤال", board_scripts, [svg_costume("اللوحة", art.board())], [],
                    layer=4, x=0, y=135)


def digit_sprite(name, var, x, layer):
    scripts = [
        [when_flag(), hide(), goto(x, 135)],
        [commented(when_recv(B_LAUNCH), "إظهار الرقم على لوحة السؤال (رقم المظهر = قيمة المتغير)"),
         costume(Var(var)), goto(x, top(45)), set_size(140), show(), repeat(8, [change_size(-5)])],
        [when_recv(B_WIN), hide()],
        [when_recv(B_LOSE), hide()],
    ]
    return make_target(name, scripts, [svg_costume(str(n), art.digit(n)) for n in range(1, 10)], [],
                       layer=layer, x=x, y=135)


digit1 = digit_sprite("الرقم الأول", V_N1, -83, 5)
digit2 = digit_sprite("الرقم الثاني", V_N2, 1, 6)

# ================================================================== HEARTS
hearts_scripts = [
    [when_flag(), hide(), goto(-178, 70)],
    [commented(when_recv(B_START), "عرض عدد القلوب المتبقية باستخدام دمج النص مع المتغير"),
     goto(-178, top(110)), show(), repeat_until(not_(playing()), [costume(join("قلب", Var(V_LIVES)))]), hide()],
]
hearts = make_target("عداد القلوب", hearts_scripts, [svg_costume(f"قلب{n}", art.hearts(n)) for n in range(4)], [],
                     layer=1, x=-178, y=70)

# ================================================================== ROBOT helper
robot_scripts = [
    [commented(when_flag(), "روبو: الشخصية المساعدة التي تشجع اللاعب"),
     goto(-195, -133), set_size(85), costume("عادي"), say(""), show(),
     forever([if_(eq(Var(V_STATE), START), [costume("سعيد"), wait(0.6), costume("عادي"), wait(0.6)])])],
    [when_recv(B_START), say(""), goto(208, top(52)), set_size(58), costume("عادي")],
    [when_recv(B_RIGHT), costume("سعيد"), say_for("أحسنت", 1), if_(playing(), [costume("عادي")])],
    [when_recv(B_WRONG), say_for("انتبه، إجابة خاطئة", 1)],
    [when_recv(B_MISSED), say_for("فاتتك الإجابة الصحيحة", 1.2)],
    [when_recv(B_WIN), goto(-190, -130), set_size(90), costume("سعيد"), say("رائع، أنت بطل الأرقام")],
    [when_recv(B_LOSE), goto(-190, -130), set_size(90), costume("عادي"), say("تدرّب أكثر وستنجح")],
]
robot = make_target("روبو", robot_scripts, [svg_costume("عادي", art.robot(False)), svg_costume("سعيد", art.robot(True))],
                    [], layer=7, visible=True, x=-195, y=-133, size=85)

# ================================================================== SCORE CARD
card_anim = [costume(join("نتيجة", Var(V_SCORE))), set_size(20), show(), repeat(8, [change_size(10)])]
card_scripts = [
    [when_flag(), hide(), goto(0, 15)],
    [commented(when_recv(B_WIN), "عرض مجموع النقاط في نهاية اللعبة"), wait(0.3)] + card_anim,
    [when_recv(B_LOSE), wait(0.3)] + [costume(join("نتيجة", Var(V_SCORE))), set_size(20), show(),
                                      repeat(8, [change_size(10)])],
    [when_recv(B_START), hide()],
]
card = make_target("بطاقة النتيجة", card_scripts,
                   [svg_costume(f"نتيجة{s}", art.score_card(s)) for s in range(0, 101, 10)], [],
                   layer=8, x=0, y=15)

# ================================================================== BUTTON
btn_end = [costume("إعادة"), goto(0, -135), wait(1.5), show(), Blk("looks_gotofrontback", fields={"FRONT_BACK": "front"})]
button_scripts = [
    [commented(when_flag(), "زر البدء يكبر قليلًا عند مرور الفأرة فوقه"),
     costume("ابدأ"), goto(0, -135), set_size(100), show(), front(),
     forever([if_else(touching("_mouse_"), [set_size(110)], [set_size(100)])])],
    [commented(when_clicked(), "عند الضغط: تبدأ الجولة"),
     play("نقرة"), set_var(V_STATE, PLAYING), hide(), broadcast(B_START)],
    [when_recv(B_WIN)] + btn_end,
    [when_recv(B_LOSE), costume("إعادة"), goto(0, -135), wait(1.5), show(), front()],
]
button = make_target("زر البدء", button_scripts,
                     [svg_costume("ابدأ", art.button("ابدأ اللعب", "#4be08f", "#169c52")),
                      svg_costume("إعادة", art.button("العب مرة أخرى", "#ffae5c", "#e8651a"))],
                     [wav_sound("نقرة", sounds.click)], layer=9, visible=True, x=0, y=-135)


# ================================================================== monitors
def monitor(name, x, y):
    return {"id": global_ids[name], "mode": "default", "opcode": "data_variable",
            "params": {"VARIABLE": name}, "spriteName": None, "value": GLOBALS[name],
            "width": 0, "height": 0, "x": x, "y": y, "visible": False,
            "sliderMin": 0, "sliderMax": 100, "isDiscrete": True}


project = {
    "targets": [stage, hearts, star, ship, board, digit1, digit2, robot, card, button],
    "monitors": [monitor(V_SCORE, 5, 5), monitor(V_TIME, 5, 33)],
    "extensions": [],
    "meta": {"semver": "3.0.0", "vm": "0.2.0", "agent": "number-hunter-builder"},
}

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("project.json", json.dumps(project, ensure_ascii=False))
    for name, data in assets.items():
        z.writestr(name, data)
print("wrote", OUT, "assets:", len(assets), "blocks:", sum(len(t["blocks"]) for t in project["targets"]))
