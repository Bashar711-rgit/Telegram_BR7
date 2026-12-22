"""محاكاة المسار الحرج الكامل بالكود الحقيقي للبوت.

event_data (ناتج _event_to_dict) → الرفض المبكر → التحليل عند الالتقاط →
المسار السريع → التحقق → الحفظ → التحليل → بوابات DB → _send_alert →
AlertBot.send الحقيقي → خادم محلي يمثل Bot API.

* إعدادات الإنتاج تُقرأ من render.yaml (القيم غير السرية فقط).
* زمن DB مُحقَن قبل كل استعلام (_fetchone/_fetchall/_execute*) لمحاكاة
  قاعدة بعيدة؛ زمن شبكة Telegram مُحقَن في العميل الوهمي والخادم المحلي.
* لا Telegram حقيقي، لا قاعدة إنتاج، لا أسرار.

الاستخدام: python tools/perf/bench_hotpath.py <db_ms> <net_ms> <n_alerts> <mode:serial|burst> <tag>
بحصة Render (0.15 vCPU): sudo sh tools/perf/run_cg.sh python tools/perf/bench_hotpath.py 400 90 30 serial A
CRITICAL_PATH_V2=false لقياس السلوك القديم على الكود نفسه. النتائج في $BENCH_OUT.
"""
import asyncio
import json
import os
import re
import sys
import time
from types import SimpleNamespace

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRATCH = os.getenv("BENCH_OUT") or os.path.join(__import__("tempfile").gettempdir(), "br7_bench")
os.makedirs(SCRATCH, exist_ok=True)


def load_render_env() -> dict:
    env, key = {}, None
    secret = set()
    lines = open(os.path.join(PROJECT, "render.yaml"), encoding="utf-8").read().splitlines()
    for ln in lines:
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


_ENV = load_render_env()
for k, v in _ENV.items():
    os.environ[k] = v
sys.path.insert(0, PROJECT)
os.chdir(PROJECT)
os.environ.setdefault("TARGET_GROUP_ID", "-1001234567890")
os.environ.setdefault("ADMIN_CHAT_ID", "654321")
os.environ["DB_TYPE"] = "sqlite"
os.environ.pop("DATABASE_URL", None)
os.environ["DB_FILE"] = os.path.join(SCRATCH, "_hotpath.db")
os.environ["LOG_FILE"] = os.path.join(SCRATCH, "_hotpath.log")
os.environ["ALERT_BOT_TOKEN"] = ""
for _f in ("_hotpath.db", "_hotpath.db-wal", "_hotpath.db-shm"):
    try:
        os.unlink(os.path.join(SCRATCH, _f))
    except FileNotFoundError:
        pass


def pct(vals):
    v = sorted(x for x in vals if x is not None)
    n = len(v)
    if not n:
        return None
    f = lambda q: round(v[min(n - 1, int(q * n))], 2)
    return {"n": n, "p50": f(0.5), "p95": f(0.95), "p99": f(0.99), "max": round(v[-1], 2)}


async def main(db_ms: float, net_ms: float, n_alerts: int, mode: str, tag: str):
    from loguru import logger
    logger.remove()
    logger.add(os.path.join(SCRATCH, f"_hotpath_{tag}.log"), level="WARNING")
    import database
    import monitors
    import alert_bot as ab
    import sender_resolver
    import latency_probe as lp
    from filter_engine import EnhancedFilter
    from fast_gate import ensure_fast_gate
    from aiohttp import web
    from telethon.tl import types as T

    net = net_ms / 1000.0
    dbl = db_ms / 1000.0

    # ── خادم Bot API محلي (زمن رحلة Telegram مُحقَن) ──
    received = []

    async def handler(request):
        body = await request.json()
        await asyncio.sleep(net)  # RTT + معالجة Telegram
        received.append((time.time(), request.match_info["method"]))
        return web.json_response({"ok": True, "result": {
            "message_id": len(received), "date": int(time.time()),
            "chat": {"id": body.get("chat_id"), "type": "supergroup"}}})

    app = web.Application()
    app.router.add_post("/bot{token}/{method}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    ab.BOT_API_BASE = f"http://127.0.0.1:{port}"

    # ── قاعدة SQLite حقيقية بزمن رحلة مُحقَن ──
    print('step: db connect', flush=True)
    db = database.EnhancedDatabase()
    assert await db.connect()
    if os.getenv("HP_PROD_STATE", "").strip() in ("1", "true"):
        # حالة DB المؤثرة على الإنتاج (لا تأتي من env): نطاق المصادر مفعّل
        # ومجموعات الحمل مصادر مفعّلة — اكتُشفت بقياس Render (enriched>validated).
        await db.set_feature_enabled("sources_scope", True, by="harness")
        for _k in range(7):
            await db.add_source(-1001000000000 - _k, title=f"g{_k}")
    db_calls = []

    def wrap(name):
        orig = getattr(db, name)

        async def w(*a, **k):
            t0 = time.time()
            if dbl > 0:
                await asyncio.sleep(dbl)
            try:
                return await orig(*a, **k)
            finally:
                sql = str(a[0])[:70] if a else ""
                db_calls.append((t0, time.time(), name, sql))
        setattr(db, name, w)

    for nm in ("_fetchone", "_fetchall", "_execute", "_execute_affected", "_executemany"):
        if hasattr(db, nm):
            wrap(nm)

    # ── عميل Telegram وهمي (كل نداء شبكي = net) ──
    class FakeClient:
        def __init__(self):
            self._calls = 0

        def is_connected(self):
            return True

        async def _net(self):
            self._calls += 1
            if net > 0:
                await asyncio.sleep(net)

        async def get_entity(self, x):
            await self._net()
            return T.Channel(id=abs(int(getattr(x, "channel_id", 0) or 0)) or 1,
                             title="مجموعة اختبار", photo=T.ChatPhotoEmpty(),
                             date=None, access_hash=1, username=None)

        async def get_input_entity(self, x):
            await self._net()
            return T.InputPeerChannel(channel_id=1, access_hash=1)

        async def get_messages(self, *a, **k):
            await self._net()
            return []

        async def get_permissions(self, *a, **k):
            await self._net()
            return SimpleNamespace(is_admin=False)

        async def __call__(self, req, *a, **k):
            await self._net()
            return SimpleNamespace(users=[], chats=[])

        async def send_message(self, *a, **k):
            await self._net()
            return SimpleNamespace(id=1)

    async def fake_resolve(client, sid, **kw):
        if net > 0:
            await asyncio.sleep(net)
        return SimpleNamespace(ok=False, entity=None, reason="harness_cold")

    sender_resolver.sender_intel.resolve_entity = fake_resolve

    try:
        import hotpath as _hpx
        if _hpx.cp_v2() and hasattr(db, "warm_hot_caches"):
            print("warm:", await db.warm_hot_caches(), flush=True)
    except Exception as _e:
        print("warm err", _e)
    print('step: filter', flush=True)
    flt = EnhancedFilter()
    ensure_fast_gate(flt)
    import hotpath as _hpy
    if _hpy.cp_v2():
        for _wt in ("ابي احد يحل لي واجب رياضيات ضروري اليوم",
                    "السلام عليكم ورحمة الله", "مين يعرف مدرس فيزياء خصوصي؟",
                    "هذا رابط الملف https://example.com/file مين يساعدني"):
            await flt.analyze(_wt)
    acc = {"name": "H1", "api_id": 1, "api_hash": "x", "phone": "+1", "session": "h1", "priority": 1}
    print('step: monitor', flush=True)
    mon = monitors.EnhancedAccountMonitor(acc, db, flt)
    client = FakeClient()
    mon.client = client
    alert = ab.AlertBot(token="1:HARNESS", chat_id=-1001234567890, db=db)
    alert.membership_ok = True

    def fast_dispatch(ev, prio):
        ev["_fast_lane"] = True
        asyncio.get_running_loop().create_task(mon.process_event_from_queue(ev))
        return True

    import main as _main
    from config import CFG as _CFG
    rate_limiter = _main.AdaptiveRateLimiter(
        _CFG.MAX_ALERTS_PER_MINUTE, _CFG.MAX_ALERTS_PER_HOUR,
        burst_size=max(1, int(getattr(_CFG, "ALERT_BURST_SIZE", 20))))
    bot_ref = SimpleNamespace(
        rate_limiter=rate_limiter, alert_bot=alert, admin_alert_bot=None, monitors=[mon], main_client=client,
        alert_sender_client=None, drain_mode=False, fast_dispatch=fast_dispatch,
        note_real_activity=lambda *a, **k: None, is_running=True)
    mon._bot_ref = bot_ref
    try:
        mon.is_connected = True
    except Exception:
        pass
    mon.started_at = time.time() - 10

    kw = json.load(open("keywords.json", encoding="utf-8"))
    req_texts = [c["text"] for c in kw["test_cases"]["positive"] if 6 <= len(c["text"]) <= 220]

    # تسخين: اتصال HTTP + لقطات الذاكرة
    print('step: warm getMe', flush=True)
    await alert._post("getMe", {})
    await asyncio.sleep(0.5)

    done = asyncio.Event()
    finished = []
    orig_record = monitors.stage_latency.record

    def rec_hook(data):
        row = orig_record(data)
        finished.append((data, row))
        if len(finished) >= n_alerts:
            done.set()
        return row

    monitors.stage_latency.record = rec_hook

    async def ingest_tail(i: int):
        text = req_texts[i % len(req_texts)]
        now = time.time()
        ed = {
            "chat_id": -1001000000000 - (i % 7), "message_id": 1000 + i,
            "sender_id": 700000 + i, "text": text, "has_text": True, "has_media": False,
            "media_type": None, "timestamp": now, "msg_date_ts": float(int(now)),
            "account_name": "H1", "owner_account": "H1",
            "sender_username": None if i % 3 == 0 else f"user_{i}",
            "sender_first_name": "طالب", "sender_last_name": "", "sender_type": "user",
            "sender_access_hash": 1234 + i,
            # مجموعات الإنتاج عامة (username) → _chat_info يحدّث بروفايلها كل تنبيه
            "chat_username": (f"studygroup{i % 7}" if os.getenv("HP_PROD_STATE") else None),
            "chat_title": "مجموعة",
            "chat_access_hash": 99, "topic_id": None, "receive_lag_ms": 0,
            "_lat": {"rx": now - 0.001, "recv": now},
        }
        # ذيل _ingest_event الحقيقي بالترتيب نفسه
        _t0 = time.perf_counter()
        if await mon._early_fast_reject(ed):
            return "early_reject"
        _t1 = time.perf_counter()
        if await mon._pre_analyze_reject(ed):
            return "pre_reject"
        _t2 = time.perf_counter()
        if (_t2 - _t0) > 0.05:
            print(f"SLOW ev={i} early={(_t1-_t0)*1000:.1f}ms pre={(_t2-_t1)*1000:.1f}ms text={text[:30]!r}", flush=True)
        monitors._lat_mark(ed, "decided")
        await mon.db.queue_size()
        monitors._lat_mark(ed, "capture")
        ed["_lat"]["capture"] = ed["timestamp"]
        monitors._lat_mark(ed, "dispatch")
        fast_dispatch(ed, 8)
        return "dispatched"

    print('step: ingest', flush=True)
    t_all = time.time()
    if mode == "burst":
        res = await asyncio.gather(*(ingest_tail(i) for i in range(n_alerts)))
    else:
        res = []
        for i in range(n_alerts):
            res.append(await ingest_tail(i))
            await asyncio.sleep(0.6 + net * 3)
    print("ingest results:", res, flush=True)
    try:
        await asyncio.wait_for(done.wait(), timeout=float(os.getenv("HP_WAIT", "40")))
    except asyncio.TimeoutError:
        print("TIMEOUT waiting; finished=", len(finished), "sends=", len(received), flush=True)
        try:
            from unified_alerts.decision_trace import get_decision_trace
            tr = get_decision_trace()
            ring = list(tr._ring)[-25:]
            print("trace counts:", dict(tr._counts), flush=True)
            for e in ring:
                print("  tr", e.get("stage"), e.get("reason"), e.get("message_id"),
                      {k: v for k, v in e.items() if k not in ("ts", "stage", "reason", "chat_id", "message_id", "sender_id", "account", "text")}, flush=True)
        except Exception as e:
            print("trace err", e)
        print("mon stats:", {k: v for k, v in mon._stats.items() if v}, flush=True)
    await asyncio.sleep(1.0)

    rows = [r for _, r in finished if r]
    keys = sorted({k for r in rows for k in r})
    out = {"tag": tag, "loop": type(asyncio.get_running_loop()).__module__ + "." + type(asyncio.get_running_loop()).__name__, "db_ms": db_ms, "net_ms": net_ms, "mode": mode, "n": n_alerts,
           "dispatched": res.count("dispatched"), "rows": len(rows),
           "tg_sends": sum(1 for _, m in received if m == "sendMessage"),
           "stages": {k: pct([r.get(k) for r in rows]) for k in keys}}
    # استعلامات DB المتسلسلة داخل المسار الحرج: من recv حتى http_start لكل تنبيه
    per_alert = []
    for data, row in finished:
        lat = data.get("_lat") or {}
        a, b = lat.get("recv"), lat.get("http_start")
        if a and b:
            per_alert.append(sum(1 for (t0, t1, nm, sql) in db_calls if t0 >= a and t1 <= b))
    out["db_calls_recv_to_http_start"] = pct(per_alert)
    # زمن الحجب على DB = اتحاد فترات الاستعلامات داخل النافذة (المتوازي لا يُحسب مرتين)
    union_ms, sample = [], None
    for data, row in finished:
        lat = data.get("_lat") or {}
        a, b = lat.get("recv"), lat.get("http_start")
        if not (a and b):
            continue
        iv = sorted((max(t0, a), min(t1, b), nm, sql) for (t0, t1, nm, sql) in db_calls if t1 > a and t0 < b)
        tot, cur_s, cur_e = 0.0, None, None
        for s0, e0, _, _ in iv:
            if cur_e is None or s0 > cur_e:
                if cur_e is not None:
                    tot += cur_e - cur_s
                cur_s, cur_e = s0, e0
            else:
                cur_e = max(cur_e, e0)
        if cur_e is not None:
            tot += cur_e - cur_s
        union_ms.append(tot * 1000.0)
        if sample is None:
            marks = sorted((v, k) for k, v in lat.items() if isinstance(v, (int, float)))
            sample = {"marks": [(k, round((v - a) * 1000, 1)) for v, k in marks],
                      "db": [(round((s0 - a) * 1000, 1), round((e0 - s0) * 1000, 1), nm, sql) for s0, e0, nm, sql in iv]}
    out["db_blocked_union_ms"] = pct(union_ms)
    out["sample_alert"] = sample
    if os.getenv("HP_SHOW_SAMPLE"):
        print("marks:", sample and sample["marks"])
        for r in (sample or {}).get("db", []):
            print("   db", r)
    out["analyzer"] = {k: v for k, v in lp.snapshot()["reservoirs_ms"].items() if k.startswith("an_")}
    json.dump(out, open(os.path.join(SCRATCH, f"hotpath_{tag}.json"), "w"), ensure_ascii=False, indent=1)
    s = out["stages"]
    show = ["cat4_recv_to_decided", "cat4_recv_to_accept", "cat5_handoff_to_send",
            "internal_recv_to_http_start", "cat7_tg_accept", "pipeline>enriched", "enriched>validated",
            "stored>reanalyzed", "reanalyzed>cooldown", "cooldown>label", "send_start>facts",
            "facts>resolved", "claimed>chat_info", "chat_info>nav", "built>route_check"]
    print(f"[{tag}] db={db_ms}ms net={net_ms}ms mode={mode} n={n_alerts} rows={len(rows)} "
          f"sends={out['tg_sends']} db_calls(recv→http_start)={out['db_calls_recv_to_http_start']} db_blocked_union={out['db_blocked_union_ms']}")
    for k in show:
        if s.get(k):
            print(f"   {k:30s} {s[k]}")
    await alert.aclose()
    sys.stdout.flush()
    os._exit(0)


import faulthandler
faulthandler.dump_traceback_later(240, exit=True)
if __name__ == "__main__":
    a = sys.argv
    if os.getenv("HP_UVLOOP", "").strip() in ("1", "true"):
        import uvloop
        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
    asyncio.run(main(float(a[1]), float(a[2]), int(a[3]), a[4], a[5]))
