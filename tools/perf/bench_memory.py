"""حمل التقاط واسع بالكود الحقيقي للبوت: نمو الذاكرة وزمن المعالجة.

يمرّر عشرات آلاف الأحداث الحقيقية البنية (telethon types.Message +
events.NewMessage.Event) عبر monitors._ingest_event الحقيقي لعدة حسابات،
ويكرر قبل كل حدث ما يفعله Telethon لكل تحديث في _preprocess_updates
(_mb_entity_cache.extend + session.process_entities). بعد كل مرحلة ينتظر
تفريغ مهام الخلفية ثم يقيس:

* RSS، وكتل pymalloc المخصصة (sys.getallocatedblocks)، وmallinfo2 (glibc)؛
* مهام الخلفية الجارية، وأحجام كيانات جلسات Telethon؛
* أكبر الحاويات طويلة العمر في وحدات المشروع (dict/list/set/deque)؛
* اختيارياً أعلى مواقع النمو بين المراحل (tracemalloc).

لا Telegram حقيقي، لا قاعدة إنتاج، لا أسرار (القيم غير السرية من render.yaml
فقط)، ولا تشغيل لـ main.py.

الاستخدام:
  python tools/perf/bench_memory.py --events 60000 --phases 6 [--accounts 3]
      [--senders 20000] [--chats 300] [--db-ms 0] [--rate 0] [--trim]
      [--tracemalloc] [--tag NAME]
النتائج: $BENCH_OUT/memory_<tag>.json (افتراضياً مجلد مؤقت).
"""
import argparse
import asyncio
import ctypes
import datetime
import gc
import json
import os
import random
import re
import sys
import time
from types import SimpleNamespace

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRATCH = os.getenv("BENCH_OUT") or os.path.join(__import__("tempfile").gettempdir(), "br7_bench")
os.makedirs(SCRATCH, exist_ok=True)


def load_render_env() -> dict:
    """القيم غير السرية فقط من render.yaml (نفس مرشّح bench_hotpath)."""
    env, key, secret = {}, None, set()
    for ln in open(os.path.join(PROJECT, "render.yaml"), encoding="utf-8").read().splitlines():
        m = re.match(r"\s*-\s*key:\s*(\S+)", ln)
        if m:
            key = m.group(1)
            continue
        if key:
            m = re.match(r"\s*value:\s*\"?([^\"#]*)\"?", ln)
            if m:
                env[key] = m.group(1).strip()
                key = None
                continue
            if re.match(r"\s*sync:\s*false", ln):
                secret.add(key)
                key = None
    for k in list(env):
        if k in secret or any(s in k for s in ("TOKEN", "HASH", "SESSION", "DATABASE_URL", "PASSWORD", "SECRET", "KEY")):
            env.pop(k, None)
    return env


for _k, _v in load_render_env().items():
    os.environ[_k] = _v
# تجاوزات القياس فقط: BENCH_SET_<اسم>=<قيمة> تُطبَّق بعد قيم render.yaml
# (مثلاً رفع حدود الإسقاط الزمني لمقارنة مجموعات التنبيهات بين تشغيلين)
for _k in [k for k in os.environ if k.startswith("BENCH_SET_")]:
    os.environ[_k[len("BENCH_SET_"):]] = os.environ[_k]
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)
os.environ.setdefault("TARGET_GROUP_ID", "-1001234567890")
os.environ.setdefault("ADMIN_CHAT_ID", "654321")
os.environ["DB_TYPE"] = "sqlite"
os.environ.pop("DATABASE_URL", None)
os.environ["DB_FILE"] = os.path.join(SCRATCH, "_memory.db")
os.environ["LOG_FILE"] = os.path.join(SCRATCH, "_memory.log")
os.environ["ALERT_BOT_TOKEN"] = ""
for _f in ("_memory.db", "_memory.db-wal", "_memory.db-shm"):
    try:
        os.unlink(os.path.join(SCRATCH, _f))
    except FileNotFoundError:
        pass


# ── glibc: mallinfo2 + malloc_trim (لينكس فقط؛ فشل-آمن) ──
class _MallInfo2(ctypes.Structure):
    _fields_ = [(n, ctypes.c_size_t) for n in (
        "arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks", "fsmblks",
        "uordblks", "fordblks", "keepcost")]


try:
    _LIBC = ctypes.CDLL("libc.so.6")
    _LIBC.mallinfo2.restype = _MallInfo2
except Exception:  # pragma: no cover
    _LIBC = None


def mallinfo() -> dict:
    if _LIBC is None:
        return {}
    try:
        mi = _LIBC.mallinfo2()
        return {"heap_mb": round(mi.arena / 1e6, 1), "mmap_mb": round(mi.hblkhd / 1e6, 1),
                "in_use_mb": round(mi.uordblks / 1e6, 1), "free_in_heap_mb": round(mi.fordblks / 1e6, 1)}
    except Exception:
        return {}


def smaps_breakdown() -> dict:
    """RSS حسب نوع المنطقة: [heap] (ساحة glibc الرئيسية)، ساحات خيوط glibc
    (مناطق مجهولة ~64MB محجوزة)، مناطق مجهولة أخرى (ساحات pymalloc ومخصصات
    mmap كبيرة)، مكدسات، وملفات (مكتبات)."""
    out = {"heap": 0, "thread_arenas": 0, "anon_other": 0, "stack": 0, "file": 0, "n_thread_arenas": 0}
    try:
        cur = None
        for ln in open("/proc/self/smaps"):
            parts = ln.split()
            if not parts:
                continue
            if "-" in parts[0] and len(parts) >= 5 and not parts[0].endswith(":"):
                a, b = parts[0].split("-")
                size_kb = (int(b, 16) - int(a, 16)) // 1024
                name = parts[5] if len(parts) >= 6 else ""
                if name == "[heap]":
                    cur = "heap"
                elif name.startswith("[stack"):
                    cur = "stack"
                elif name.startswith("/"):
                    cur = "file"
                elif name == "":
                    # ساحة خيط glibc: محاذاة 64MB (HEAP_MAX) — المناطق المتجاورة بحجم ≤64MB
                    cur = "thread_arenas" if size_kb in (65536, 65532) or (int(a, 16) % (64 << 20) == 0 and size_kb <= 65536 and size_kb >= 1024) else "anon_other"
                    if cur == "thread_arenas":
                        out["n_thread_arenas"] += 1
                else:
                    cur = "anon_other"
            elif parts[0] == "Rss:" and cur:
                out[cur] += int(parts[1])
        return {k: (round(v / 1024, 1) if k != "n_thread_arenas" else v) for k, v in out.items()}
    except Exception as e:
        return {"error": str(e)}


def malloc_trim() -> bool:
    try:
        return bool(_LIBC and _LIBC.malloc_trim(0))
    except Exception:
        return False


def rss_mb() -> float:
    import psutil
    return round(psutil.Process().memory_info().rss / 1e6, 1)


def big_containers(min_len: int = 500) -> dict:
    """أكبر الحاويات طويلة العمر: متغيرات وحدات المشروع وسماتها المباشرة."""
    out = {}
    kinds = (dict, list, set, frozenset, tuple, bytes, str)
    import collections
    kinds = kinds + (collections.deque, collections.OrderedDict, collections.defaultdict)
    for mname, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None) or ""
        if not f.startswith(PROJECT) or "/tests/" in f or "/tools/" in f:
            continue
        for an, av in list(vars(mod).items()):
            if an.startswith("__"):
                continue
            objs = [(f"{mname}.{an}", av)]
            d = getattr(av, "__dict__", None)
            if isinstance(d, dict) and not isinstance(av, type) and not hasattr(av, "__file__"):
                objs += [(f"{mname}.{an}.{k}", v) for k, v in list(d.items())]
            for sl in getattr(type(av), "__slots__", ()) or ():
                try:
                    objs.append((f"{mname}.{an}.{sl}", getattr(av, sl)))
                except Exception:
                    pass
            for path, o in objs:
                if isinstance(o, kinds) and not isinstance(o, (str, bytes)):
                    try:
                        n = len(o)
                    except Exception:
                        continue
                    if n >= min_len:
                        out[path] = n
    return out


def walk_containers(roots: dict, min_len: int = 500, max_depth: int = 4) -> dict:
    """حاويات كبيرة يمكن الوصول إليها من جذور معروفة، بأسماء مسارات مقروءة."""
    import collections
    kinds = (dict, list, set, frozenset, collections.deque)
    seen, out = set(), {}
    own = lambda o: (getattr(type(o), "__module__", "") or "").split(".")[0] in _OWN_MODS

    def visit(path, o, depth):
        if id(o) in seen or depth > max_depth:
            return
        seen.add(id(o))
        if isinstance(o, kinds):
            try:
                n = len(o)
            except Exception:
                n = 0
            if n >= min_len:
                out[path] = n
            # لا ننزل داخل الحاويات الكبيرة (عناصرها بيانات لا هياكل)
            if isinstance(o, dict) and n < min_len:
                for k, v in list(o.items())[:200]:
                    if not isinstance(v, (int, float, str, bytes, bool, type(None))):
                        visit(f"{path}[{k!r}]"[:160], v, depth + 1)
            return
        if isinstance(o, type) or callable(o) and not hasattr(o, "__dict__"):
            return
        if hasattr(o, "__file__") or not (own(o) or depth == 0):
            return
        d = getattr(o, "__dict__", None)
        items = list(d.items()) if isinstance(d, dict) else []
        for sl in getattr(type(o), "__slots__", ()) or ():
            try:
                items.append((sl, getattr(o, sl)))
            except Exception:
                pass
        for k, v in items:
            if not isinstance(v, (int, float, str, bytes, bool, type(None))):
                visit(f"{path}.{k}", v, depth + 1)

    for name, o in roots.items():
        visit(name, o, 0)
    return out


_OWN_MODS = set()


def type_histogram() -> dict:
    """عدد كائنات GC (غير المجمدة) لكل نوع — بعد gc.freeze يساوي نمو ما بعد الإقلاع."""
    h = {}
    for o in gc.get_objects():
        t = type(o)
        k = f"{t.__module__}.{t.__qualname__}"
        h[k] = h.get(k, 0) + 1
    return h


def backref_chain(obj, max_depth: int = 6, roots_ids=None, ignore_ids=None) -> str:
    """أقصر سلسلة مراجع خلفية حتى وحدة أو كائن جذر (على نمط objgraph)."""
    import types as _t
    seen = {id(obj)}
    frontier = [(obj, [])]
    ignore = {id(frontier)} | set(ignore_ids or ())
    for _ in range(max_depth):
        nxt = []
        for o, path in frontier:
            for r in gc.get_referrers(o):
                if id(r) in seen or id(r) in ignore or isinstance(r, _t.FrameType):
                    continue
                if r is frontier or r is nxt:
                    continue
                seen.add(id(r))
                label = type(r).__name__
                if isinstance(r, dict):
                    # اسم المفتاح الذي يشير إلى o
                    for k, v in list(r.items())[:5000]:
                        if v is o:
                            label = f"dict[{str(k)[:40]!r}]"
                            break
                    else:
                        label = "dict(value-not-found)"
                if isinstance(r, _t.ModuleType):
                    return " <- ".join([r.__name__] + list(reversed(path)))
                if roots_ids and id(r) in roots_ids:
                    return " <- ".join([roots_ids[id(r)]] + list(reversed(path)))
                nxt.append((r, path + [label]))
        frontier = nxt[:2000]
        if not frontier:
            break
    return "(لم يُعثر على جذر خلال العمق)"


def pct(vals):
    v = sorted(x for x in vals if x is not None)
    n = len(v)
    if not n:
        return None
    f = lambda q: round(v[min(n - 1, int(q * n))], 2)
    return {"n": n, "p50": f(0.5), "p95": f(0.95), "p99": f(0.99), "max": round(v[-1], 2)}


# ── نصوص واقعية: طلبات/حدّية/سلبيات من keywords.json + دردشة + رسائل طويلة ──
_CHATTER = [
    "السلام عليكم", "وعليكم السلام ورحمة الله", "صباح الخير", "مساء النور", "شكرا لك",
    "الله يعطيك العافية", "تم", "ههههههه", "اوكي", "تمام", "جزاك الله خير", "مين معي؟",
    "متى الاختبار؟", "وش صار؟", "الله يوفق الجميع", "يعطيكم العافية", "😂😂", "👍",
    "حياكم الله", "بالتوفيق للجميع", "كم باقي على الاجازة", "الرابط ما يفتح عندي",
    "احد عنده رقم المكتب؟", "اليوم دوام؟", "الجو حلو اليوم", "منو معي في الشعبة",
]


def corpus(rng: random.Random):
    kw = json.load(open(os.path.join(PROJECT, "keywords.json"), encoding="utf-8"))
    tc = kw.get("test_cases") or {}
    pick = lambda k: [c["text"] for c in tc.get(k, []) if isinstance(c, dict) and 4 <= len(c.get("text", "")) <= 130]
    pos, neg, mid = pick("positive"), pick("negative"), pick("borderline")
    longs = [" ".join(rng.choice(_CHATTER) for _ in range(14)) for _ in range(200)]

    def gen():
        r = rng.random()
        if r < 0.03 and pos:
            return rng.choice(pos)
        if r < 0.08 and mid:
            return rng.choice(mid)
        if r < 0.20 and neg:
            return rng.choice(neg)
        if r < 0.30:
            return rng.choice(longs)
        t = rng.choice(_CHATTER)
        return t if rng.random() < 0.7 else f"{t} {rng.choice(_CHATTER)}"
    return gen


async def main(args):
    from loguru import logger
    logger.remove()
    logger.add(os.path.join(SCRATCH, f"_memory_{args.tag}.log"), level="WARNING")
    import database
    import monitors
    import alert_bot as ab
    import sender_resolver
    import task_util
    from filter_engine import EnhancedFilter
    from fast_gate import ensure_fast_gate
    from aiohttp import web
    from telethon import events, utils
    from telethon.tl import types as T
    from telethon._updates.entitycache import EntityCache
    from session_state import PersistentStringSession

    rng = random.Random(args.seed)
    dbl = args.db_ms / 1000.0

    # ── خادم Bot API محلي ──
    sent = []
    alert_keys = []  # هوية كل تنبيه (رابط الرسالة الأصلية في جسم الطلب) لمقارنة المجموعات بين تشغيلين
    _key_re = re.compile(r"t\.me/(?:c/)?([A-Za-z0-9_]+)/(\d+)")

    async def handler(request):
        body = await request.json()
        sent.append(request.match_info["method"])
        if request.match_info["method"] in ("sendMessage", "sendPhoto", "sendDocument", "copyMessage"):
            ks = sorted(set(_key_re.findall(json.dumps(body, ensure_ascii=False))))
            alert_keys.append("|".join(f"{a}/{b}" for a, b in ks) or "nokey")
        return web.json_response({"ok": True, "result": {
            "message_id": len(sent), "date": int(time.time()),
            "chat": {"id": body.get("chat_id"), "type": "supergroup"}}})

    app = web.Application()
    app.router.add_post("/bot{token}/{method}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    ab.BOT_API_BASE = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    db = database.EnhancedDatabase()
    assert await db.connect()
    if dbl > 0:
        for nm in ("_fetchone", "_fetchall", "_execute", "_execute_affected", "_executemany"):
            if hasattr(db, nm):
                orig = getattr(db, nm)

                async def w(*a, _o=orig, **k):
                    await asyncio.sleep(dbl)
                    return await _o(*a, **k)
                setattr(db, nm, w)

    class FakeClient:
        """عميل بلا شبكة بحالة Telethon الحقيقية التي تنمو مع التحديثات."""

        def __init__(self, self_id: int):
            self._self_id = self_id
            from telethon.extensions import markdown as _md
            self.parse_mode = _md  # افتراضي TelegramClient
            self._mb_entity_cache = EntityCache()
            self.session = PersistentStringSession()

        def is_connected(self):
            return True

        async def get_entity(self, x):
            return T.Channel(id=1, title="g", photo=T.ChatPhotoEmpty(), date=None, access_hash=1, username=None)

        async def get_input_entity(self, x):
            return T.InputPeerChannel(channel_id=1, access_hash=1)

        async def get_messages(self, *a, **k):
            return []

        async def get_permissions(self, *a, **k):
            return SimpleNamespace(is_admin=False)

        async def __call__(self, req, *a, **k):
            return SimpleNamespace(users=[], chats=[])

        async def send_message(self, *a, **k):
            return SimpleNamespace(id=1)

    async def fake_resolve(client, sid, **kw):
        return SimpleNamespace(ok=False, entity=None, reason="harness_cold")

    sender_resolver.sender_intel.resolve_entity = fake_resolve

    flt = EnhancedFilter()
    ensure_fast_gate(flt)
    import main as _main  # تعريفات فقط (AdaptiveRateLimiter) — لا تشغيل
    from config import CFG as _CFG
    alert = ab.AlertBot(token="1:HARNESS", chat_id=-1001234567890, db=db)
    alert.membership_ok = True
    rate_limiter = _main.AdaptiveRateLimiter(
        _CFG.MAX_ALERTS_PER_MINUTE, _CFG.MAX_ALERTS_PER_HOUR,
        burst_size=max(1, int(getattr(_CFG, "ALERT_BURST_SIZE", 20))))

    for _mn, _m in list(sys.modules.items()):
        _f = getattr(_m, "__file__", None) or ""
        if _f.startswith(PROJECT) and "/tools/" not in _f and "/tests/" not in _f:
            _OWN_MODS.add(_mn.split(".")[0])
    _OWN_MODS.update({"cachetools", "telethon", "session_state"})
    fast_tasks = set()
    mons = []
    for a in range(args.accounts):
        acc = {"name": f"H{a}", "api_id": 1, "api_hash": "x", "phone": "+1", "session": f"h{a}", "priority": a + 1}
        mon = monitors.EnhancedAccountMonitor(acc, db, flt)
        mon.client = FakeClient(9_000_000 + a)
        mon.is_connected = True
        mon.started_at = time.time() - 10
        mons.append(mon)

    def fast_dispatch(ev, prio):
        ev["_fast_lane"] = True
        owner = next((m for m in mons if m.account["name"] == ev.get("account_name")), mons[0])
        t = asyncio.get_running_loop().create_task(owner.process_event_from_queue(ev))
        fast_tasks.add(t)
        t.add_done_callback(fast_tasks.discard)
        return True

    bot_ref = SimpleNamespace(
        rate_limiter=rate_limiter, alert_bot=alert, admin_alert_bot=None, monitors=mons,
        main_client=mons[0].client, alert_sender_client=None, drain_mode=False,
        fast_dispatch=fast_dispatch, note_real_activity=lambda *a, **k: None, is_running=True)
    for m in mons:
        m._bot_ref = bot_ref
    await alert._post("getMe", {})

    # ── كيانات: مستخدمون (نسبة min كما في المجموعات الكبيرة) ومجموعات ──
    AR = "ابتثجحخدذرزسشصضطظعغفقكلمنهوي"
    nm = lambda n: "".join(rng.choice(AR) for _ in range(n))
    users = [T.User(id=50_000_000 + i, access_hash=rng.getrandbits(62) + 1, first_name=nm(rng.randint(3, 9)),
                    last_name=(nm(rng.randint(3, 8)) if i % 2 else None),
                    username=(f"u{i}x{nm(2)}" if i % 3 == 0 else None), min=(rng.random() < args.min_ratio),
                    bot=False) for i in range(args.senders)]
    chans = [T.Channel(id=1_400_000_000 + i, title=f"مجموعة {i}", photo=T.ChatPhotoEmpty(), date=None,
                       access_hash=rng.getrandbits(62) + 1, megagroup=True,
                       username=(f"grp{i}" if i % 2 else None)) for i in range(args.chats)]
    # نشاط غير متساوٍ: قلة كثيرة الكتابة (زيبف تقريبي)
    weights = [1.0 / (1 + i) ** 0.8 for i in range(args.senders)]
    next_mid = {c.id: 1000 for c in chans}
    gen = corpus(rng)

    async def deliver(i: int, lat_out: list):
        u = rng.choices(users, weights)[0] if args.senders > 1 else users[0]
        c = rng.choice(chans)
        next_mid[c.id] += 1
        text = gen()
        k = 1 if args.accounts == 1 else rng.choice([1, 1, 2, 2, 3])
        for mon in rng.sample(mons, min(k, len(mons))):
            cl = mon.client
            msg = T.Message(id=next_mid[c.id], peer_id=T.PeerChannel(c.id),
                            date=datetime.datetime.now(datetime.timezone.utc), message=text,
                            from_id=T.PeerUser(u.id))
            # ما يفعله Telethon لكل دفعة تحديثات (_preprocess_updates)
            cl._mb_entity_cache.extend([u], [c])
            cl.session.process_entities(T.contacts.ResolvedPeer(None, [u], [c]))
            ev = events.NewMessage.Event(msg)
            ev._entities = {utils.get_peer_id(u): u, utils.get_peer_id(c): c}
            ev._set_client(cl)
            t0 = time.perf_counter()
            await mon._ingest_event(ev)
            lat_out.append((time.perf_counter() - t0) * 1000.0)

    async def drain(timeout: float = 60.0):
        t_end = time.time() + timeout
        while time.time() < t_end:
            if task_util.pending_count() == 0 and not fast_tasks:
                return True
            await asyncio.sleep(0.2)
        return False

    if args.warm_langdetect:
        try:
            from langdetect import detect as _ld
            _ld("warm up text مرحبا")
        except Exception:
            pass
    gc_stats = {0: [], 1: [], 2: []}
    _gc_t = {}

    _manual = [False]

    def _gc_cb(phase, info):
        if _manual[0]:
            return  # جمع يدوي من الحزمة عند حدود المراحل — لا يُحسب
        g = info.get("generation", 0)
        if phase == "start":
            _gc_t[g] = (time.perf_counter(), time.process_time())
        elif g in _gc_t:
            w0, c0 = _gc_t.pop(g)
            gc_stats[g].append(((time.perf_counter() - w0) * 1000.0, (time.process_time() - c0) * 1000.0))
    gc.callbacks.append(_gc_cb)
    if args.gc_threshold:
        gc.set_threshold(*[int(x) for x in args.gc_threshold.split(",")])
    gc.collect()
    if not args.no_freeze:
        gc.freeze()  # كما في main.py بعد الإقلاع
    if args.tracemalloc:
        import tracemalloc
        tracemalloc.start(max(1, args.tm_frames))
    per_phase = max(1, args.events // args.phases)
    phases, snaps = [], []
    t_start = time.time()
    for p in range(args.phases + 1):
        if p > 0:
            lat = []
            t_ph = time.time()
            for i in range(per_phase):
                await deliver(i, lat)
                if args.rate > 0:
                    await asyncio.sleep(1.0 / args.rate)
                elif i % 20 == 0:
                    await asyncio.sleep(0)
            ingest_s = time.time() - t_ph
        else:
            lat, ingest_s = [], 0.0
        drained = await drain()
        _manual[0] = True
        gc.collect()
        _manual[0] = False
        trimmed = malloc_trim() if args.trim else None
        row = {
            "phase": p, "events_total": p * per_phase, "rss_mb": rss_mb(),
            "py_blocks": sys.getallocatedblocks(), "gc_objects": len(gc.get_objects()),
            "malloc": mallinfo(), "trimmed": trimmed, "drained": drained, "smaps": smaps_breakdown(),
            "threads": __import__("threading").active_count(),
            "pending_bg": task_util.pending_count(), "all_tasks": len(asyncio.all_tasks()),
            "session_rows": [len(m.client.session._entities) for m in mons],
            "entity_cache": [len(m.client._mb_entity_cache.hash_map) for m in mons],
            "ingest_ms": pct(lat), "ingest_rate_eps": round(per_phase / ingest_s, 1) if ingest_s else None,
            "containers": {**big_containers(), **walk_containers(
                {"mon0": mons[0], "db": db, "flt": flt, "alert": alert, "rl": rate_limiter,
                 "client0": mons[0].client})},
            "alerts_sent": sent.count("sendMessage"),
            "modules": len(sys.modules),
            "gc_frozen": gc.get_freeze_count(),
            "gc": {f"gen{g}": {"n": len(v), "wall": pct([x[0] for x in v]), "cpu": pct([x[1] for x in v]),
                               "wall_total_ms": round(sum(x[0] for x in v), 1)} for g, v in gc_stats.items()},
        }
        if args.types:
            th = type_histogram()
            row["types_top"] = dict(sorted(th.items(), key=lambda kv: -kv[1])[:40])
            row["_types_full"] = th
        if args.tracemalloc:
            import tracemalloc
            cur, peak = tracemalloc.get_traced_memory()
            row["traced_mb"] = round(cur / 1e6, 1)
            snaps.append(tracemalloc.take_snapshot())
        if args.types and p == 0:
            ids0 = {id(o) for o in gc.get_objects()}
        if args.types and p == 1:
            import collections as _c
            new1 = [o for o in gc.get_objects() if id(o) not in ids0]
            lists_new = [o for o in new1 if type(o) is list]
            shp = _c.Counter((min(len(o), 9), type(o[0]).__name__ if o else "-") for o in lists_new)
            row["new_lists_shape"] = {f"len{k[0]}:{k[1]}": v for k, v in shp.most_common(10)}
            print("── أشكال القوائم الجديدة بعد التسخين ──", row["new_lists_shape"])
            # عيّنات من القوائم الجديدة الأكثر شيوعاً شكلاً
            top_shape = shp.most_common(1)[0][0] if shp else None
            rnd = random.Random(5)
            cands = [o for o in lists_new if (min(len(o), 9), type(o[0]).__name__ if o else "-") == top_shape]
            sample = rnd.sample(cands, min(4, len(cands)))
            print("   عيّنة:", [repr(x)[:120] for x in sample[:2]])
            roots_ids2 = {id(mons[0]): "mon0", id(db): "db", id(flt): "flt", id(alert): "alert"}
            ignore_ids = {id(new1), id(lists_new), id(cands), id(sample)}
            row["new_list_chains"] = []
            for o in sample:
                c = backref_chain(o, roots_ids=roots_ids2, max_depth=10, ignore_ids=ignore_ids)
                row["new_list_chains"].append(c)
                print("   NEWLIST:", c[:500])
            del new1, lists_new, cands, sample
        phases.append(row)
        for _g in gc_stats:
            gc_stats[_g] = []
        print(f"[{args.tag}] phase {p}: events={row['events_total']} rss={row['rss_mb']}MB "
              f"blocks={row['py_blocks']} gc_obj={row['gc_objects']} malloc={row['malloc']} "
              f"bg={row['pending_bg']} sess={row['session_rows']} ingest={row['ingest_ms']} "
              f"gc2={row['gc']['gen2']['n']}x p50={(row['gc']['gen2']['wall'] or {}).get('p50')}ms "
              f"gc1={row['gc']['gen1']['n']}x gc0={row['gc']['gen0']['n']}x smaps={row['smaps']} thr={row['threads']}", flush=True)

    out = {"tag": args.tag, "args": vars(args), "elapsed_s": round(time.time() - t_start, 1), "phases": phases,
           "alert_keys": sorted(alert_keys)}
    # النمو بين أول مرحلة محمّلة وآخر مرحلة (المرحلة 1 تمتص التسخين والكاشات المحدودة)
    if len(phases) >= 3:
        a, b = phases[1], phases[-1]
        ev = max(1, b["events_total"] - a["events_total"])
        out["growth_after_warmup"] = {
            "events": ev,
            "rss_mb": round(b["rss_mb"] - a["rss_mb"], 1),
            "py_blocks_per_1k_events": round((b["py_blocks"] - a["py_blocks"]) * 1000 / ev, 1),
            "gc_objects_per_1k_events": round((b["gc_objects"] - a["gc_objects"]) * 1000 / ev, 1),
            "rss_bytes_per_event": round((b["rss_mb"] - a["rss_mb"]) * 1e6 / ev, 1),
        }
        grew = {}
        for k, v in b["containers"].items():
            v0 = a["containers"].get(k, 0)
            if v - v0 >= 200:
                grew[k] = [v0, v]
        out["containers_grew"] = dict(sorted(grew.items(), key=lambda kv: -(kv[1][1] - kv[1][0]))[:30])
        if args.types and "_types_full" in a and "_types_full" in b:
            ta, tb = a["_types_full"], b["_types_full"]
            diff = {k: tb.get(k, 0) - ta.get(k, 0) for k in set(ta) | set(tb)}
            grow = dict(sorted(((k, v) for k, v in diff.items() if v > 0), key=lambda kv: -kv[1])[:30])
            out["types_grew"] = grow
            print("── أنواع كائنات GC الأكثر نمواً بعد التسخين ──")
            for k, v in grow.items():
                print(f"   +{v:>8}  {k}")
            # سلاسل مراجع لعينات من أكثر 6 أنواع نمواً (كائنات حديثة: آخر القائمة)
            roots_ids = {id(mons[0]): "mon0", id(db): "db", id(flt): "flt", id(alert): "alert",
                         id(mons[0].client): "client0", id(mons[0].client.session): "session0"}
            for m_i, m in enumerate(mons[1:], 1):
                roots_ids[id(m)] = f"mon{m_i}"
                roots_ids[id(m.client)] = f"client{m_i}"
                roots_ids[id(m.client.session)] = f"session{m_i}"
            chains = {}
            objs = gc.get_objects()
            for tname in list(grow)[:6]:
                sample = [o for o in objs[-200000:] if f"{type(o).__module__}.{type(o).__qualname__}" == tname][-3:]
                chains[tname] = [backref_chain(o, roots_ids=roots_ids) for o in sample]
            del objs
            out["backref_chains"] = chains
            print("── سلاسل المراجع (من الجذر إلى الكائن) ──")
            for k, v in chains.items():
                for c in v:
                    print(f"   {k}: {c[:300]}")
        if args.types and "_types_full" in phases[0] and "_types_full" in a:
            t0, t1 = phases[0]["_types_full"], a["_types_full"]
            wd = {k: t1.get(k, 0) - t0.get(k, 0) for k in set(t0) | set(t1)}
            out["types_warmup"] = dict(sorted(((k, v) for k, v in wd.items() if v > 0), key=lambda kv: -kv[1])[:25])
            print("── أنواع التسخين (المرحلة 0→1) ──")
            for k, v in out["types_warmup"].items():
                print(f"   +{v:>8}  {k}")
        if args.types:
            # المهام المحتجزة: توزيع دوال الكوروتين للمهام المنتهية التي ما زالت حية
            import collections as _c
            done_by = _c.Counter()
            pend_by = _c.Counter()
            for o in gc.get_objects():
                if isinstance(o, asyncio.Task):
                    try:
                        q = o.get_coro().__qualname__
                    except Exception:
                        q = "?"
                    (done_by if o.done() else pend_by)[q] += 1
            out["tasks_done_alive"] = dict(done_by.most_common(15))
            out["tasks_pending"] = dict(pend_by.most_common(15))
            print("── مهام منتهية ما زالت محتجزة (حسب الكوروتين) ──")
            for k, v in done_by.most_common(15):
                print(f"   {v:>6}  {k}")
            print("── مهام جارية ──")
            for k, v in pend_by.most_common(10):
                print(f"   {v:>6}  {k}")
            # القوائم: توزيع (الطول، نوع أول عنصر) لأحدث 120 ألف كائن
            lst = _c.Counter()
            for o in gc.get_objects()[-300000:]:
                if type(o) is list:
                    lst[(min(len(o), 9), type(o[0]).__name__ if o else "-")] += 1
            out["lists_shape"] = {f"len{k[0]}:{k[1]}": v for k, v in lst.most_common(12)}
            print("── أشكال القوائم ──", out["lists_shape"])
            # سلاسل مراجع لعينات المهام المنتهية وأحدث القوائم
            roots_ids2 = {id(mons[0]): "mon0", id(db): "db", id(flt): "flt", id(alert): "alert"}
            smp = [o for o in gc.get_objects() if isinstance(o, asyncio.Task) and o.done()][-3:]
            out["task_chains"] = [backref_chain(o, roots_ids=roots_ids2, max_depth=8) for o in smp]
            for c in out["task_chains"]:
                print("   TASK:", c[:400])
            smp = [o for o in gc.get_objects()[-300000:] if type(o) is list][-3:]
            out["list_chains"] = [backref_chain(o, roots_ids=roots_ids2, max_depth=8) for o in smp]
            for c in out["list_chains"]:
                print("   LIST:", c[:400])
        for _r in phases:
            _r.pop("_types_full", None)
        if snaps:
            wtop = snaps[1].compare_to(snaps[0], "lineno")[:25]
            out["tracemalloc_warmup_top"] = [
                {"site": f"{s.traceback[0].filename.replace(PROJECT + '/', '')}:{s.traceback[0].lineno}",
                 "size_diff_kb": round(s.size_diff / 1024, 1), "count_diff": s.count_diff} for s in wtop]
            print("── أعلى مواقع الذاكرة في المرحلة الأولى (التسخين) ──")
            for r in out["tracemalloc_warmup_top"][:15]:
                print(f"   {r['size_diff_kb']:>9} KB  {r['count_diff']:>8}  {r['site']}")
            def _site(tb):
                inner = f"{tb[0].filename.replace(PROJECT + '/', '').split('site-packages/')[-1]}:{tb[0].lineno}"
                projs = [fr for fr in tb if fr.filename.startswith(PROJECT) and "/tools/" not in fr.filename]
                caller = f"{projs[0].filename.replace(PROJECT + '/', '')}:{projs[0].lineno}" if projs else "-"
                return inner, caller
            top = snaps[-1].compare_to(snaps[1], "traceback")[:40]
            out["tracemalloc_top"] = []
            for st in top:
                inner, caller = _site(st.traceback)
                out["tracemalloc_top"].append({"site": inner, "project_caller": caller,
                                               "size_diff_kb": round(st.size_diff / 1024, 1),
                                               "count_diff": st.count_diff})
            print("── أعلى مواقع النمو (tracemalloc، بعد التسخين) ──")
            for r in out["tracemalloc_top"][:25]:
                print(f"   {r['size_diff_kb']:>9} KB  {r['count_diff']:>8}  {r['site']}  <=  {r['project_caller']}")
        print("growth_after_warmup:", out["growth_after_warmup"])
        print("containers_grew:", out["containers_grew"])
    json.dump(out, open(os.path.join(SCRATCH, f"memory_{args.tag}.json"), "w"), ensure_ascii=False, indent=1)
    await alert.aclose()
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=60000)
    ap.add_argument("--phases", type=int, default=6)
    ap.add_argument("--accounts", type=int, default=3)
    ap.add_argument("--senders", type=int, default=20000)
    ap.add_argument("--chats", type=int, default=300)
    ap.add_argument("--min-ratio", type=float, default=0.5)
    ap.add_argument("--db-ms", type=float, default=0.0)
    ap.add_argument("--rate", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--trim", action="store_true")
    ap.add_argument("--tracemalloc", action="store_true")
    ap.add_argument("--tag", default="run")
    ap.add_argument("--gc-threshold", default="", help="مثل 700,10,10")
    ap.add_argument("--no-freeze", action="store_true")
    ap.add_argument("--tm-frames", type=int, default=1)
    ap.add_argument("--warm-langdetect", action="store_true", help="تحميل langdetect قبل المرحلة 0 (عزل أثره)")
    ap.add_argument("--types", action="store_true", help="مدرج أنواع GC + سلاسل مراجع")
    a = ap.parse_args()
    if os.getenv("HP_UVLOOP", "1").strip() in ("1", "true"):
        try:
            import uvloop
            asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
        except Exception:
            pass
    try:
        asyncio.run(main(a))
    except BaseException:
        import traceback
        traceback.print_exc()
        sys.stdout.flush()
        os._exit(1)  # خيوط aiosqlite/loguru تمنع الخروج الطبيعي بعد استثناء
