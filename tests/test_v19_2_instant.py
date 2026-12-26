"""
tests/test_v19_2_instant.py — v19.2.0: التنبيه اللحظي والتصنيف الفوري.

* المسار السريع في الذاكرة (fast_dispatch): تسليم فوري، حارس تكرار عابر
  للحسابات، صف دائم in_flight لا يسحبه المنتج، ack بعد الحفظ.
* add_to_queue(inflight=True) + pop_batch_from_queue (SQLite).
* كاش تصنيف المرسلين: تحميل مسبق، write-through، صفر رحلات DB.
* مواضع بطاقات الأعضاء في الذاكرة + دمج الذاكرة مع DB.
* try_insert_message_bg: قرار الجِدة من الذاكرة.
* تعديل بطاقة الأعضاء يحفظ الأزرار ويزيح كيانات التنسيق.
* StageLatency: تفصيل زمن المراحل.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from types import SimpleNamespace

import pytest

import alert_ui
from database import MessageRecord
from monitors import StageLatency, _lat_mark


# ══ add_to_queue(inflight) ══════════════════════════════════════════════════

async def test_inflight_row_not_popped_by_producer(db):
    qid = await db.add_to_queue(
        {"chat_id": -1001, "message_id": 7, "text": "x"}, priority=8, inflight=True)
    assert qid > 0
    row = await db._fetchone(
        "SELECT status, attempts, claimed_at FROM processing_queue WHERE id = ?", (qid,))
    assert row["status"] == "in_flight"
    assert int(row["attempts"]) == 1
    assert float(row["claimed_at"]) > 0
    # المنتج لا يسحب صفاً مُطالباً مسبقاً
    assert await db.pop_batch_from_queue(16) == []
    # والـack يحذفه
    assert await db.ack_queue_events_batch([qid]) == 1


async def test_pending_row_still_popped(db):
    qid = await db.add_to_queue({"chat_id": -1001, "message_id": 8, "text": "y"}, priority=8)
    got = await db.pop_batch_from_queue(16)
    assert [g.get("_queue_id") for g in got] == [qid]


async def test_inflight_dedup_key_conflict_returns_existing(db):
    ev = {"chat_id": -1001, "message_id": 9, "text": "z"}
    a = await db.add_to_queue(dict(ev), inflight=True)
    b = await db.add_to_queue(dict(ev), inflight=True)
    assert a > 0 and a == b


# ══ كاش التصنيف ══════════════════════════════════════════════════════════════

async def test_label_write_through_and_zero_db(db):
    assert await db.set_sender_label(555, "liar", labeled_by="m", labeled_by_id=1)
    calls = {"n": 0}
    orig = db._fetchone

    async def _count(*a, **k):
        calls["n"] += 1
        return await orig(*a, **k)

    db._fetchone = _count
    row = await db.get_sender_label(555)
    assert row and row["label"] == "liar"
    assert calls["n"] == 0  # من الذاكرة
    # الإزالة تنعكس فوراً
    assert await db.set_sender_label(555, "")
    assert await db.get_sender_label(555) is None
    assert calls["n"] == 0


async def test_preload_makes_unknown_senders_free(db):
    await db.set_sender_label(777, "warn")
    db._sender_label_cache.clear()
    n = await db.preload_sender_labels()
    assert n == 1
    calls = {"n": 0}

    async def _boom(*a, **k):
        calls["n"] += 1
        raise AssertionError("no DB expected")

    db._fetchone = _boom
    assert (await db.get_sender_label(777))["label"] == "warn"
    assert await db.get_sender_label(123456) is None  # لقطة كاملة
    assert calls["n"] == 0


async def test_label_cache_miss_queries_once(db):
    await db.set_sender_label(888, "stud")
    db._sender_label_cache.clear()
    db._sender_label_full = False
    assert (await db.get_sender_label(888))["label"] == "stud"
    assert 888 in db._sender_label_cache


# ══ مواضع بطاقات الأعضاء ═════════════════════════════════════════════════════

async def test_member_card_position_from_memory(db):
    db.remember_member_card("h1", 4242, sender_id=99, sender_display="أحمد")

    async def _boom(*a, **k):
        raise AssertionError("no DB expected")

    orig = db._fetchone
    db._fetchone = _boom
    assert await db.get_member_card_position("h1") == {"bot_message_id": 4242}
    db._fetchone = orig
    rows = await db.list_recent_sender_alerts(99, since_ts=time.time() - 60)
    assert rows and rows[0]["bot_message_id"] == 4242
    assert rows[0]["sender_display"] == "أحمد"


async def test_member_card_memory_bounded(db):
    for i in range(5100):
        db.remember_member_card(f"h{i}", i + 1, sender_id=1)
    assert len(db._member_cards) == 5000
    db.remember_member_card("bad", 0)
    assert "bad" not in db._member_cards


# ══ try_insert_message_bg ════════════════════════════════════════════════════

async def test_bg_insert_decides_from_memory_and_persists(db):
    rec = MessageRecord(message_hash="mh-1", chat_id=-1001, sender_id=5,
                        message_text="نص", timestamp=time.time())
    assert await db.try_insert_message_bg(rec) is True
    assert await db.try_insert_message_bg(rec) is False  # مكرر فوري
    for _ in range(50):
        await asyncio.sleep(0.01)
        row = await db._fetchone(
            "SELECT message_hash FROM messages WHERE message_hash = ?", ("mh-1",))
        if row:
            break
    assert row is not None


# ══ المسار السريع (fast_dispatch) ═══════════════════════════════════════════

class _FakeDB:
    def __init__(self):
        self.inserted = []
        self.gate = asyncio.Event()

    @staticmethod
    def _queue_dedup_key(ev):
        return f"chat:{ev.get('chat_id')}:msg:{ev.get('message_id')}"

    async def add_to_queue(self, ev, priority=5, inflight=False):
        await self.gate.wait()
        self.inserted.append((dict(ev), priority, inflight))
        return 100 + len(self.inserted)


def _bot():
    import main
    bot = main.EnhancedTelegramBot.__new__(main.EnhancedTelegramBot)
    bot.db = _FakeDB()
    bot.is_running = True
    bot._fast_lane_ready = True
    bot._fast_queue = asyncio.Queue(maxsize=3)
    bot._fast_seen = {}
    bot._fast_seq = 0
    bot._fast_persist = {}
    bot._fast_stats = {"dispatched": 0, "processed": 0, "dup": 0, "persist_errors": 0}
    bot._fast_lat = deque(maxlen=500)
    bot._pending_acks = deque()
    bot._ack_wake = asyncio.Event()
    return bot


async def test_fast_dispatch_immediate_and_dedup():
    bot = _bot()
    ev = {"chat_id": -1001, "message_id": 1, "text": "ابي حل", "account_name": "A"}
    assert bot.fast_dispatch(ev, 8) is True
    assert bot._fast_queue.qsize() == 1  # في الطابور قبل أي كتابة DB
    assert bot.db.inserted == []
    # نفس الرسالة من حساب آخر = مكرر (لا معالجة ثانية)
    assert bot.fast_dispatch(dict(ev, account_name="B"), 8) is True
    assert bot._fast_queue.qsize() == 1
    assert bot._fast_stats["dup"] == 1
    bot.db.gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert bot.db.inserted and bot.db.inserted[0][2] is True  # in_flight


async def test_fast_lane_ack_after_persist():
    bot = _bot()
    ev = {"chat_id": -1001, "message_id": 2, "text": "t"}
    assert bot.fast_dispatch(ev, 8)
    item = bot._fast_queue.get_nowait()
    bot._fast_lane_ack(item)  # المعالجة انتهت قبل الحفظ
    assert list(bot._pending_acks) == []
    bot.db.gate.set()
    for _ in range(5):
        await asyncio.sleep(0)
    assert list(bot._pending_acks) == [101]
    assert bot._fast_stats["processed"] == 1
    st = bot.fast_lane_stats()
    assert st["enabled"] is True and st["process_ms"]["samples"] == 1


async def test_fast_dispatch_fallbacks():
    bot = _bot()
    bot._fast_lane_ready = False
    assert bot.fast_dispatch({"chat_id": 1, "message_id": 1}, 8) is False
    bot = _bot()
    for i in range(3):
        assert bot.fast_dispatch({"chat_id": 1, "message_id": i}, 8)
    assert bot._fast_queue.full()
    # ممتلئ → المسار الدائم القديم
    assert bot.fast_dispatch({"chat_id": 1, "message_id": 99}, 8) is False
    bot.db.gate.set()
    await asyncio.sleep(0)


def test_fast_snapshot_is_detached():
    async def _run():
        bot = _bot()
        ev = {"chat_id": 1, "message_id": 5, "text": "a"}
        bot.fast_dispatch(ev, 8)
        ev["_sender_label"] = "liar"  # تعديل العامل لاحقاً
        bot.db.gate.set()
        for _ in range(3):
            await asyncio.sleep(0)
        assert "_sender_label" not in bot.db.inserted[0][0]
    asyncio.run(_run())


# ══ تعديل بطاقة الأعضاء ══════════════════════════════════════════════════════

class _Ent:
    def __init__(self, offset, length):
        self.offset = offset
        self.length = length


def test_shift_entities_body_only():
    old = "أحمد\nرابط https://x.y"
    new = "أحمد (كذاب)\nرابط https://x.y"
    body_ent = _Ent(old.index("https"), 11)
    name_ent = _Ent(0, 4)
    out = alert_ui._shift_card_entities([name_ent, body_ent], old, new)
    assert out == [body_ent]
    assert body_ent.offset == new.index("https")


def test_shift_entities_none():
    assert alert_ui._shift_card_entities(None, "a\nb", "c\nb") is None


async def test_edit_member_card_keeps_buttons():
    calls = []

    class _Client:
        async def edit_message(self, chat, mid, text, **kw):
            calls.append((chat, mid, text, kw))

    markup = object()
    msg = SimpleNamespace(reply_markup=markup, entities=None)
    await alert_ui._edit_member_card(_Client(), -100, 7, msg, "أ\nنص", "أ (طالب)\nنص")
    chat, mid, text, kw = calls[0]
    assert kw["buttons"] is markup  # الأزرار لا تسقط
    assert kw["parse_mode"] is None
    assert text == "أ (طالب)\nنص"


# ══ StageLatency ════════════════════════════════════════════════════════════

def test_stage_latency_breakdown():
    sl = StageLatency()
    d = {}
    _lat_mark(d, "capture")
    d["_lat"]["capture"] = 100.0
    d["_lat"]["dispatch"] = 100.010
    d["_lat"]["pipeline"] = 100.020
    d["_lat"]["wire_sent"] = 100.500
    row = sl.record(d)
    assert row["capture>dispatch"] == pytest.approx(10.0, abs=0.5)
    assert row["total"] == pytest.approx(500.0, abs=0.5)
    snap = sl.snapshot()
    assert snap["samples"] == 1 and "total" in snap


def test_lat_mark_first_wins():
    d = {}
    _lat_mark(d, "x")
    t = d["_lat"]["x"]
    _lat_mark(d, "x")
    assert d["_lat"]["x"] == t
    _lat_mark(None, "x")  # فشل-آمن


def test_version_19_2():
    from config import BOT_VERSION, CFG
    assert BOT_VERSION in ("19.2.0", "19.3.0", "19.4.0", "19.9.0", "20.0.0", "20.1.0", "20.2.0", "20.2.1", "20.3.0")
    assert CFG.FAST_LANE_ENABLED is False  # حتى نقل DB
    assert CFG.FAST_LANE_MAX_BACKLOG >= 0
    assert CFG.INSTANT_LABEL_SYNC is True
    import inspect
    import config as _c
    assert '"REALTIME_SENDER_RESOLVE_TIMEOUT_S", 1.2' in inspect.getsource(_c)


# ══ الجولة الثانية: لقطات الحظر/التجاهل + حجز التكرار السريع ═══════════════

async def test_block_snapshot_zero_db(db):
    await db.block_sender(4242, "x")
    await db.block_chat(-100777, "y")
    assert await db.refresh_block_snapshot()

    async def _boom(*a, **k):
        raise AssertionError("no DB expected")

    orig = db._fetchone
    db._fetchone = _boom
    assert await db.is_blocked_sender(4242) is True
    assert await db.is_blocked_sender(1) is False
    assert await db.is_blocked_chat(-100777) is True
    db._fetchone = orig
    await db.unblock_sender(4242)
    db._fetchone = _boom
    assert await db.is_blocked_sender(4242) is False  # تحديث فوري للقطة
    db._fetchone = orig


async def test_block_snapshot_absent_falls_back(db):
    db._block_snap = None
    await db.block_sender(99, "x")
    db._blocked_senders_cache.clear()
    assert await db.is_blocked_sender(99) is True


def test_dedup_fast_claim_memory_first():
    from dedup import AlertDeduplicator
    d = AlertDeduplicator(db=None)
    if not d.enabled or d.window_seconds <= 0:
        pytest.skip("dedup disabled in this config")
    assert d.check_and_claim_fast("fp-1") is True
    assert d.check_and_claim_fast("fp-1") is False


async def test_antispam_complete_list_skips_db():
    from antispam import AntiSpamEngine

    class _DB:
        calls = 0

        async def get_spam_ignored(self, limit=0):
            return [{"sender_id": 5}]

        async def get_spam_ignored_entry(self, sid):
            _DB.calls += 1
            return None

    eng = AntiSpamEngine()
    await eng.setup(_DB())
    assert await eng.is_ignored_async(5) is True
    assert await eng.is_ignored_async(6) is False
    assert _DB.calls == 0


async def test_fast_dispatch_backlog_overflow_falls_back(monkeypatch):
    from config import CFG
    object.__setattr__(CFG, "FAST_LANE_MAX_BACKLOG", 1)
    try:
        bot = _bot()
        assert bot.fast_dispatch({"chat_id": 1, "message_id": 1}, 8) is True
        # طابور غير فارغ = لا سعة → المسار الدائم
        assert bot.fast_dispatch({"chat_id": 1, "message_id": 2}, 8) is False
        assert bot._fast_stats["overflow"] == 1
        bot.db.gate.set()
        await asyncio.sleep(0)
    finally:
        object.__setattr__(CFG, "FAST_LANE_MAX_BACKLOG", 4)
