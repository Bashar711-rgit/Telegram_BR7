# -*- coding: utf-8 -*-
"""v19.9.0: إصلاحات الذاكرة — مخازن الجلب المسبق بالعمر + memory_diag.

* مخازن _rr_prefetch/_facts_prefetch كانت تحتفظ بمهام منتهية لكل رسائل
  الخط (≈97-99% لا تُرسل) حتى سقف 500 لكل حساب. الآن: طرد بالعمر (>120s)
  أو السقف، مع إلغاء غير المنتهي، ونفس دلالة السحب عند الإرسال.
* /health/full → memory_diag: أحجام الهياكل طويلة العمر (len فقط).
"""
import asyncio
import os
import sys
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import monitors  # noqa: E402
from monitors import EnhancedAccountMonitor  # noqa: E402


def _mon():
    m = EnhancedAccountMonitor.__new__(EnhancedAccountMonitor)
    m.account = {"name": "T"}
    return m


def test_prefetch_put_and_pop_roundtrip():
    async def run():
        m = _mon()
        fut = asyncio.get_running_loop().create_future()
        m._prefetch_put("_facts_prefetch", (1, 2), fut)
        assert (1, 2) in m.__dict__["_facts_prefetch"]
        assert m._prefetch_pop("_facts_prefetch", (1, 2)) is fut
        assert m._prefetch_pop("_facts_prefetch", (1, 2)) is None
        assert m._prefetch_pop("_rr_prefetch", (9, 9)) is None  # مخزن غير موجود
        fut.cancel()
    asyncio.run(run())


def test_prefetch_evicts_by_age_and_cancels_pending(monkeypatch):
    async def run():
        m = _mon()
        loop = asyncio.get_running_loop()
        clock = [1000.0]
        monkeypatch.setattr(monitors.time, "monotonic", lambda: clock[0])
        old_pending = loop.create_future()
        old_done = loop.create_future()
        old_done.set_result(None)
        m._prefetch_put("_rr_prefetch", ("a", 1), old_pending)
        m._prefetch_put("_rr_prefetch", ("a", 2), old_done)
        clock[0] += monitors._PREFETCH_TTL_S - 1.0
        fresh = loop.create_future()
        m._prefetch_put("_rr_prefetch", ("a", 3), fresh)
        assert len(m.__dict__["_rr_prefetch"]) == 3  # لا طرد قبل انقضاء العمر
        clock[0] += 2.0  # الأقدمان تجاوزا 120s، الثالث لا
        newest = loop.create_future()
        m._prefetch_put("_rr_prefetch", ("a", 4), newest)
        store = m.__dict__["_rr_prefetch"]
        assert list(store.keys()) == [("a", 3), ("a", 4)]
        assert old_pending.cancelled()          # غير المنتهي المطرود يُلغى
        assert not fresh.cancelled() and not newest.cancelled()
        for f in (fresh, newest):
            f.cancel()
    asyncio.run(run())


def test_prefetch_cap_still_applies(monkeypatch):
    async def run():
        m = _mon()
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(monitors.time, "monotonic", lambda: 5.0)  # الكل حديث
        futs = []
        for i in range(monitors._PREFETCH_MAX + 7):
            f = loop.create_future()
            futs.append(f)
            m._prefetch_put("_facts_prefetch", (0, i), f)
        store = m.__dict__["_facts_prefetch"]
        assert len(store) == monitors._PREFETCH_MAX
        assert (0, 0) not in store and (0, monitors._PREFETCH_MAX + 6) in store
        assert all(f.cancelled() for f in futs[:7])
        for f in futs[7:]:
            f.cancel()
    asyncio.run(run())


def test_prefetch_facts_skips_duplicate_key(monkeypatch):
    async def run():
        m = _mon()
        calls = []

        async def fake_load(holder, sender_id, chat_id):
            calls.append((sender_id, chat_id))
            holder["_v176_contact_facts"] = {"ok": True}

        m._load_v176_facts = fake_load
        data = {"has_text": True, "chat_id": -100, "message_id": 7, "sender_id": 5}
        m._prefetch_facts(data)
        m._prefetch_facts(data)  # نفس المفتاح ⇒ لا مهمة ثانية
        task = m._prefetch_pop("_facts_prefetch", (-100, 7))
        got = await task
        assert got["_v176_contact_facts"] == {"ok": True}
        assert calls == [(5, -100)]
    asyncio.run(run())


def test_await_facts_consumes_prefetched_result(monkeypatch):
    async def run():
        m = _mon()

        async def fake_load(holder, sender_id, chat_id):
            holder["_v176_contact_facts"] = {"c": 1}
            holder["_v176_link_facts"] = {"l": 2}

        m._load_v176_facts = fake_load
        data = {"has_text": True, "chat_id": -1, "message_id": 3, "sender_id": 4}
        m._prefetch_facts(data)
        await asyncio.sleep(0)  # يكتمل الجلب قبل الإرسال
        await asyncio.sleep(0)
        await m._await_facts(data, sender_id=4, chat_id=-1)
        assert data.get("_v176_contact_facts") == {"c": 1}
        assert data.get("_v176_link_facts") == {"l": 2}
        assert (-1, 3) not in (m.__dict__.get("_facts_prefetch") or {})
    asyncio.run(run())


def test_memory_diag_snapshot_shape():
    from main import EnhancedTelegramBot
    bot = EnhancedTelegramBot.__new__(EnhancedTelegramBot)
    sess = SimpleNamespace(_entities={(1, 2, None, None, "x")})
    client = SimpleNamespace(session=sess, _mb_entity_cache=SimpleNamespace(hash_map={1: 2, 3: 4}),
                             _updates_queue=asyncio.Queue())
    mon = SimpleNamespace(is_connected=True, client=client)
    mon.__dict__["_rr_prefetch"] = {"k": 1}
    bot.monitors = [mon]
    bot.db = SimpleNamespace(_sender_label_cache={1: None}, message_cache=[1, 2, 3])
    bot.filter = SimpleNamespace(_text_cache={}, _hash_cache={1: 1})

    async def run():
        return bot._memory_diag_snapshot()
    snap = asyncio.run(run())
    acc = snap["accounts"][0]
    assert acc["acc"] == 0 and acc["session_entities"] == 1 and acc["entity_cache"] == 2
    assert acc["updates_queue"] == 0 and acc["rr_prefetch"] == 1
    assert "account" not in acc and "name" not in acc  # لا أسماء حسابات في مسار عام
    assert snap["caches"]["db.sender_label_cache"] == 1
    assert snap["caches"]["db.message_cache"] == 3
    assert snap["caches"]["filter.hash_cache"] == 1
    assert "frozen" in snap["gc"] and "tasks" in snap
    assert "lang_compact" in snap


# ── v19.9.0: MemoryMonitor — هضبة مسطحة ليست تسرباً + جمع قسري محدود ──
def _mm(baseline_mb=160):
    from main import MemoryMonitor
    m = MemoryMonitor(sustained_samples=5, growth_ratio=1.5)
    m._baseline = baseline_mb * 1024 * 1024
    return m


def _feed(m, values_mb):
    seq = iter(v * 1024 * 1024 for v in values_mb)
    m._current_rss = lambda: next(seq)
    out = None
    for _ in values_mb:
        out = m.check()
    return out


def test_flat_plateau_is_not_leak_suspected():
    # الإنتاج: 380MB ثابتة فوق 1.5×162 — كانت leak_suspected=True للأبد
    out = _feed(_mm(162), [380, 380, 380, 380, 380, 380])
    assert out["rss_elevated"] is True
    assert out["leak_suspected"] is False


def test_real_growth_is_still_leak_suspected():
    out = _feed(_mm(162), [300, 304, 308, 312, 316])  # +5.3% عبر النافذة
    assert out["leak_suspected"] is True
    out2 = _feed(_mm(162), [300, 301, 301, 302, 302])  # +0.7% — ليس نمواً حقيقياً
    assert out2["leak_suspected"] is False


def test_memory_monitor_tick_rate_limits_forced_gc(monkeypatch):
    from main import EnhancedTelegramBot
    import main as main_mod
    bot = EnhancedTelegramBot.__new__(EnhancedTelegramBot)
    calls = []
    rss = [380]

    class _MM:
        _sustained_samples = 5

        def force_gc(self):
            calls.append(1)
            return rss[0] * 1024 * 1024
    bot.memory_monitor = _MM()
    warns = []
    monkeypatch.setattr(main_mod.logger, "warning", lambda msg, *a, **k: warns.append(msg))
    mem = {"current_mb": 380, "baseline_mb": 162, "peak_mb": 380, "leak_suspected": True}
    t = 10_000.0
    assert bot._memory_monitor_tick(mem, t) is True          # أول مرة: جمع
    assert bot._memory_monitor_tick(mem, t + 60) is False    # كان: جمع كل 60s
    assert bot._memory_monitor_tick(mem, t + 899) is False
    # لم يحرر شيئاً ⇒ تباعد 1800s
    assert bot._memory_monitor_tick(mem, t + 1801) is True
    assert bot.__dict__["_mm_gc_backoff"] == 3600.0  # تضاعف حتى السقف
    assert len(calls) == 2
    assert len(warns) == 2  # تحذير كل 15 دقيقة على الأكثر (t، t+1801)
    # تحرير ≥5MB ⇒ يعود التباعد إلى 900s
    rss[0] = 370
    assert bot._memory_monitor_tick(mem, t + 1801 + 3600) is True
    assert bot.__dict__["_mm_gc_backoff"] == 900.0


# ── v19.9.0: cleanup_alert_fingerprints على Postgres (وسم الحالة نصاً) ──
def test_cleanup_alert_fingerprints_handles_pg_status_tag():
    import database

    class _Pool:
        def __init__(self):
            self.sql = []

        async def execute(self, sql, *params):
            self.sql.append(sql)
            return "DELETE 7"

    db = database.EnhancedDatabase.__new__(database.EnhancedDatabase)
    db.db_type = "postgresql"
    db._pool = _Pool()

    async def _commit():
        return None
    db._commit = _commit
    n = asyncio.run(db.cleanup_alert_fingerprints(3600))
    assert n == 7
    assert "DELETE FROM alert_dedup" in db._pool.sql[0]
