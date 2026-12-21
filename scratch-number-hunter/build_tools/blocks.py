"""Tiny DSL that compiles nested Python objects to Scratch 3 project.json blocks."""
import itertools

_ids = itertools.count(1)


def new_id(prefix="b"):
    return f"{prefix}{next(_ids):04d}"


BOOLEAN_OPS = {"operator_gt", "operator_lt", "operator_equals", "operator_and", "operator_or",
               "operator_not", "sensing_touchingobject", "sensing_keypressed", "sensing_mousedown"}


class Blk:
    def __init__(self, opcode, inputs=None, fields=None, shadow=False, mutation=None):
        self.opcode = opcode
        self.inputs = inputs or {}
        self.fields = fields or {}
        self.shadow = shadow
        self.mutation = mutation
        self.comment = None


class Var:  # variable reporter
    def __init__(self, name):
        self.name = name


class Bc:  # broadcast literal
    def __init__(self, name):
        self.name = name


class Menu:  # shadow menu block, optionally covered by a reporter
    def __init__(self, opcode, field, value, cover=None):
        self.opcode, self.field, self.value, self.cover = opcode, field, value, cover


class FVar:  # variable field
    def __init__(self, name):
        self.name = name


class Ctx:
    def __init__(self, globals_, locals_, broadcasts):
        self.globals, self.locals, self.broadcasts = globals_, locals_, broadcasts
        self.blocks = {}
        self.comments = {}

    def var_id(self, name):
        if name in self.locals:
            return self.locals[name]
        return self.globals[name]

    # ------------------------------------------------------------------
    def compile_input(self, value, parent):
        if isinstance(value, list):  # substack
            return [2, self.stack(value, parent)]
        if isinstance(value, Var):
            return [3, [12, value.name, self.var_id(value.name)], [10, ""]]
        if isinstance(value, Bc):
            return [1, [11, value.name, self.broadcasts[value.name]]]
        if isinstance(value, Menu):
            sid = new_id("m")
            self.blocks[sid] = {"opcode": value.opcode, "next": None, "parent": parent, "inputs": {},
                                "fields": {value.field: [value.value, None]}, "shadow": True, "topLevel": False}
            if isinstance(value.cover, Var):
                return [3, [12, value.cover.name, self.var_id(value.cover.name)], sid]
            if value.cover is not None:
                rid = self.emit(value.cover, parent)
                return [3, rid, sid]
            return [1, sid]
        if isinstance(value, Blk):
            bid = self.emit(value, parent)
            if value.opcode in BOOLEAN_OPS:
                return [2, bid]
            return [3, bid, [10, ""]]
        if isinstance(value, (int, float)):
            return [1, [4, str(value)]]
        return [1, [10, str(value)]]

    def compile_field(self, value):
        if isinstance(value, FVar):
            return [value.name, self.var_id(value.name)]
        if isinstance(value, Bc):
            return [value.name, self.broadcasts[value.name]]
        return [value, None]

    def emit(self, blk, parent, top=None):
        bid = new_id()
        rec = {"opcode": blk.opcode, "next": None, "parent": parent, "inputs": {}, "fields": {},
               "shadow": blk.shadow, "topLevel": top is not None}
        if top is not None:
            rec["x"], rec["y"] = top
        self.blocks[bid] = rec
        for k, v in blk.inputs.items():
            rec["inputs"][k] = self.compile_input(v, bid)
        for k, v in blk.fields.items():
            rec["fields"][k] = self.compile_field(v)
        if blk.mutation:
            rec["mutation"] = blk.mutation
        if blk.comment:
            cid = new_id("c")
            rec["comment"] = cid
            x, y = top if top else (0, 0)
            self.comments[cid] = {"blockId": bid, "x": x + 760, "y": y, "width": 330, "height": 120,
                                  "minimized": False, "text": blk.comment}
        return bid

    def stack(self, blks, parent, top=None):
        first = prev = None
        for i, b in enumerate(blks):
            bid = self.emit(b, prev if prev else parent, top if i == 0 else None)
            if prev:
                self.blocks[prev]["next"] = bid
            else:
                first = bid
            prev = bid
        return first

    def script(self, blks, x, y):
        self.stack(blks, None, (x, y))


def count(blks):
    """Rough number of rows a script occupies (for editor layout)."""
    n = 0
    for b in blks:
        n += 1
        for v in b.inputs.values():
            if isinstance(v, list):
                n += count(v) + 1
    return n


# ---------------------------------------------------------------- helpers
def when_flag(): return Blk("event_whenflagclicked")
def when_clicked(): return Blk("event_whenthisspriteclicked")
def when_recv(name): return Blk("event_whenbroadcastreceived", fields={"BROADCAST_OPTION": Bc(name)})
def broadcast(name): return Blk("event_broadcast", {"BROADCAST_INPUT": Bc(name)})
def when_clone(): return Blk("control_start_as_clone")
def delete_clone(): return Blk("control_delete_this_clone")
def create_clone(): return Blk("control_create_clone_of", {"CLONE_OPTION": Menu("control_create_clone_of_menu", "CLONE_OPTION", "_myself_")})
def forever(body): return Blk("control_forever", {"SUBSTACK": body})
def repeat(n, body): return Blk("control_repeat", {"TIMES": n, "SUBSTACK": body})
def repeat_until(cond, body): return Blk("control_repeat_until", {"CONDITION": cond, "SUBSTACK": body})
def if_(cond, body): return Blk("control_if", {"CONDITION": cond, "SUBSTACK": body})
def if_else(cond, a, b): return Blk("control_if_else", {"CONDITION": cond, "SUBSTACK": a, "SUBSTACK2": b})
def wait(s): return Blk("control_wait", {"DURATION": s})
def stop_this(): return Blk("control_stop", fields={"STOP_OPTION": "this script"},
                            mutation={"tagName": "mutation", "children": [], "hasnext": "false"})
def goto(x, y): return Blk("motion_gotoxy", {"X": x, "Y": y})
def change_x(d): return Blk("motion_changexby", {"DX": d})
def change_y(d): return Blk("motion_changeyby", {"DY": d})
def set_x(v): return Blk("motion_setx", {"X": v})
def x_pos(): return Blk("motion_xposition")
def y_pos(): return Blk("motion_yposition")
def show(): return Blk("looks_show")
def hide(): return Blk("looks_hide")
def costume(name_or_reporter):
    if isinstance(name_or_reporter, (Blk, Var)):
        return Blk("looks_switchcostumeto", {"COSTUME": Menu("looks_costume", "COSTUME", "", cover=name_or_reporter)})
    return Blk("looks_switchcostumeto", {"COSTUME": Menu("looks_costume", "COSTUME", name_or_reporter)})
def backdrop(name): return Blk("looks_switchbackdropto", {"BACKDROP": Menu("looks_backdrops", "BACKDROP", name)})
def say(msg): return Blk("looks_say", {"MESSAGE": msg})
def say_for(msg, s): return Blk("looks_sayforsecs", {"MESSAGE": msg, "SECS": s})
def set_size(v): return Blk("looks_setsizeto", {"SIZE": v})
def change_size(v): return Blk("looks_changesizeby", {"CHANGE": v})
def set_effect(eff, v): return Blk("looks_seteffectto", {"VALUE": v}, {"EFFECT": eff})
def clear_effects(): return Blk("looks_cleargraphiceffects")
def front(): return Blk("looks_gotofrontback", fields={"FRONT_BACK": "front"})
def play(snd): return Blk("sound_play", {"SOUND_MENU": Menu("sound_sounds_menu", "SOUND_MENU", snd)})
def play_wait(snd): return Blk("sound_playuntildone", {"SOUND_MENU": Menu("sound_sounds_menu", "SOUND_MENU", snd)})
def stop_sounds(): return Blk("sound_stopallsounds")
def set_volume(v): return Blk("sound_setvolumeto", {"VOLUME": v})
def touching(obj): return Blk("sensing_touchingobject", {"TOUCHINGOBJECTMENU": Menu("sensing_touchingobjectmenu", "TOUCHINGOBJECTMENU", obj)})
def key(k): return Blk("sensing_keypressed", {"KEY_OPTION": Menu("sensing_keyoptions", "KEY_OPTION", k)})
def add(a, b): return Blk("operator_add", {"NUM1": a, "NUM2": b})
def sub(a, b): return Blk("operator_subtract", {"NUM1": a, "NUM2": b})
def mul(a, b): return Blk("operator_multiply", {"NUM1": a, "NUM2": b})
def div(a, b): return Blk("operator_divide", {"NUM1": a, "NUM2": b})
def rand(a, b): return Blk("operator_random", {"FROM": a, "TO": b})
def gt(a, b): return Blk("operator_gt", {"OPERAND1": a, "OPERAND2": b})
def lt(a, b): return Blk("operator_lt", {"OPERAND1": a, "OPERAND2": b})
def eq(a, b): return Blk("operator_equals", {"OPERAND1": a, "OPERAND2": b})
def and_(a, b): return Blk("operator_and", {"OPERAND1": a, "OPERAND2": b})
def or_(a, b): return Blk("operator_or", {"OPERAND1": a, "OPERAND2": b})
def not_(a): return Blk("operator_not", {"OPERAND": a})
def join(a, b): return Blk("operator_join", {"STRING1": a, "STRING2": b})
def set_var(name, v): return Blk("data_setvariableto", {"VALUE": v}, {"VARIABLE": FVar(name)})
def change_var(name, v): return Blk("data_changevariableby", {"VALUE": v}, {"VARIABLE": FVar(name)})
def show_var(name): return Blk("data_showvariable", fields={"VARIABLE": FVar(name)})
def hide_var(name): return Blk("data_hidevariable", fields={"VARIABLE": FVar(name)})


def commented(blk, text):
    blk.comment = text
    return blk

def mouse_down(): return Blk("sensing_mousedown")
def mouse_x(): return Blk("sensing_mousex")
