#!/usr/bin/env python3
"""
tests/test_v18_8_realtime_arrival.py — v18.8.0: زمن وصول Telegram الحقيقي + فلترة أسرع
=====================================================================================

ما يُغطاه:
  * بطاقة المشرفين: arrival_ts (msg_date_ts من Telegram) يقود «قبل X» في
    الترويسة وسطر «🕐 الوصول بتوقيت الرياض» — وغيابه/تلفه يهبط صادقاً
    لمشتق age_s كما في v18.7.0 (توافق خلفي حرفي).
  * قاعدة البيانات: تخزين msg_date_ts في supervisor_tasks وalerts
    (insert_alert_planned / add_alert_immediate) وقراءته في
    get_supervisor_card_context وget_alert_row_basic.
  * الترحيل الإضافي idempotent: أعمدة msg_date_ts تُضاف لمخطط قديم.
  * فلترة أسرع: قراءة حقائق الوصول بالتوازي (gather) فشل-آمنة، وسقف
    إثراء المرسل في الـpipeline، وعلم _v177_resolve_attempted يمنع
    المحاولة الشبكية المكررة.

فشل-آمن: كل الحالات الحدّية لا ترفع استثناء ولا تُختلق قيم.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("TARGET_GROUP_ID", "-1001234567890")
os.environ.setdefault("DB_TYPE", "sqlite")
os.environ["DB_FILE"] = str(Path(__file__).resolve().parent.parent / "tests" / "_test_v188_arrival.db")
for _f in Path(__file__).resolve().parent.parent.glob("tests/_test_v188_arrival.db*"):
    _f.unlink(missing_ok=True)

import database  # noqa: E402
database.start_writer = lambda *a, **k: None  # noqa: E305

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _v188_fresh_db_file():
    _base = str(database.CFG.DB_FILE)
    for _suf in ("", "-wal", "-shm"):
        try:
            Path(_base + _suf).unlink(missing_ok=True)
        except OSError:
            pass
    yield


import supervisor_card as sv  # noqa: E402
from database import EnhancedDatabase, AlertRecord  # noqa: E402


# ═══════════════════════════════════════════════════════════════════
# بطاقة المشرفين — arrival_ts يقود الزمن الحقيقي
# ═══════════════════════════════════════════════════════════════════

def _base_ctx(**extra):
    ctx = {
        "task_id": 10_000_000 + 88,
        "state": "new",
        "age_s": 12,
        "display": "أحمد",
        "sender_id": 123456,
        "source_title": "قروب الطلبات",
        "body_text": "ابغي حل واجب",
    }
    ctx.update(extra)
    return ctx


def test_card_arrival_ts_drives_head_age():
    """arrival_ts = قبل 30ث → الترويسة تحسب العمر من وصول Telegram لا من البوت."""
    html = sv.admin_card_html(_base_ctx(age_s=3600, arrival_ts=time.time() - 30))
    assert "قبل 30ث" in html
    assert "قبل ساعة" not in html


def test_card_arrival_line_uses_real_ts():
    """سطر الوصول يطابق riyadh_dt(arrival_ts) حرفياً — لا اشتقاق من age_s."""
    ts = time.time() - 45
    html = sv.admin_card_html(_base_ctx(arrival_ts=ts))
    m = re.search(r"🕐 الوصول: (.+?) بتوقيت الرياض", html)
    assert m, "سطر الوصول مفقود رغم توفر arrival_ts"
    assert m.group(1) == sv.riyadh_dt(ts)


def test_card_arrival_ts_wins_over_age_s_in_line():
    """arrival_ts حاضر مع age_s متقدم → السطر يعرض زمن الوصول الحقيقي."""
    ts = time.time() - 300  # 5 دقائق
    html = sv.admin_card_html(_base_ctx(age_s=5, arrival_ts=ts))
    m = re.search(r"🕐 الوصول: (.+?) بتوقيت الرياض", html)
    assert m and m.group(1) == sv.riyadh_dt(ts)


def test_card_fallback_without_arrival_ts_is_v18_7_contract():
    """غياب arrival_ts → السلوك القديم حرفياً: الترويسة من age_s والسطر مشتق منه."""
    html = sv.admin_card_html(_base_ctx(age_s=30))
    assert "قبل 30ث" in html
    m = re.search(r"🕐 الوصول: (.+?) بتوقيت الرياض", html)
    assert m and "—" not in m.group(1)


def test_card_garbage_arrival_ts_failsafe():
    """قيم تالفة/صفرية → هبوط صادق بلا استثناء ولا قيم مُختلقة."""
    for bad in (0, None, "nan?", -5.0, "abc"):
        html = sv.admin_card_html(_base_ctx(age_s=30, arrival_ts=bad))
        assert "قبل 30ث" in html, f"bad={bad!r}"
        assert "🕐 الوصول:" in html, f"bad={bad!r}"


def test_card_arrival_ts_future_clamped_honestly():
    """arrival_ts مستقبلي (ساعة الجهاز) → العمر يُقص إلى 0 بصدق («قبل 0ث»)."""
    html = sv.admin_card_html(_base_ctx(arrival_ts=time.time() + 3600))
    assert "قبل 0ث" in html


# ═══════════════════════════════════════════════════════════════════
# قاعدة البيانات — التخزين والقراءة (sqlite)
# ═══════════════════════════════════════════════════════════════════

def test_supervisor_task_stores_msg_date_ts():
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            ts = time.time() - 120
            task = await db.get_or_create_supervisor_task(
                "hash188a", chat_id=-1001, message_id=77,
                sender_id=42, admin_chat_id=-1005786934817,
                msg_date_ts=ts,
            )
            assert task and int(task["task_id"]) > 0
            assert abs(float(task["msg_date_ts"]) - ts) < 1e-6
            ctx = await db.get_supervisor_card_context(int(task["task_id"]))
            assert ctx and abs(float(ctx["arrival_ts"]) - ts) < 1e-6
        finally:
            await db.close()
    asyncio.run(run())


def test_card_context_arrival_from_alerts_when_task_zero():
    """مهمة بلا msg_date_ts (0) + صف تنبيه يحمله → السياق يقرأ من alerts."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            ts = time.time() - 90
            task = await db.get_or_create_supervisor_task("hash188b", msg_date_ts=0)
            rec = AlertRecord(
                message_hash="hash188b", chat_id=-1001, sender_id=42,
                account_name="acc", keyword="k", alert_text="t",
                timestamp=time.time(), msg_date_ts=ts,
            )
            assert await db.insert_alert_planned(rec)
            ctx = await db.get_supervisor_card_context(int(task["task_id"]))
            assert ctx and abs(float(ctx["arrival_ts"]) - ts) < 1e-6
        finally:
            await db.close()
    asyncio.run(run())


def test_alerts_persist_msg_date_ts_both_paths():
    """insert_alert_planned + add_alert_immediate يكتبان msg_date_ts."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            ts1 = time.time() - 60
            rec1 = AlertRecord(
                message_hash="hash188c", chat_id=-1001, sender_id=42,
                account_name="acc", keyword="k", alert_text="t",
                timestamp=time.time(), msg_date_ts=ts1,
            )
            assert await db.insert_alert_planned(rec1)
            row1 = await db.get_alert_row_basic("hash188c")
            assert row1 and abs(float(row1["msg_date_ts"]) - ts1) < 1e-6

            ts2 = time.time() - 30
            rec2 = AlertRecord(
                message_hash="hash188d", chat_id=-1001, sender_id=43,
                account_name="acc", keyword="k", alert_text="t2",
                timestamp=time.time(), msg_date_ts=ts2,
            )
            assert await db.add_alert_immediate(rec2)
            row2 = await db.get_alert_row_basic("hash188d")
            assert row2 and abs(float(row2["msg_date_ts"]) - ts2) < 1e-6

            # الافتراضي صفر (بلا زمن) — لا قيم مُختلقة
            rec3 = AlertRecord(
                message_hash="hash188e", chat_id=-1001, sender_id=44,
                account_name="acc", keyword="k", alert_text="t3",
                timestamp=time.time(),
            )
            assert await db.add_alert_immediate(rec3)
            row3 = await db.get_alert_row_basic("hash188e")
            assert row3 and float(row3["msg_date_ts"] or 0) == 0.0
        finally:
            await db.close()
    asyncio.run(run())


def test_migration_adds_columns_to_legacy_schema():
    """مخطط قديم بلا msg_date_ts → الترحيل الإضافي يضيف العمودين idempotent."""
    import sqlite3
    base = str(database.CFG.DB_FILE)
    for suf in ("", "-wal", "-shm"):
        try:
            Path(base + suf).unlink(missing_ok=True)
        except OSError:
            pass
    con = sqlite3.connect(base)
    try:
        # مخطط alerts القديم الكامل (قبل v18.8.0) — بلا msg_date_ts فقط
        con.execute(
            "CREATE TABLE alerts ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " message_hash TEXT UNIQUE NOT NULL, chat_id INTEGER NOT NULL,"
            " sender_id INTEGER NOT NULL, account_name TEXT NOT NULL,"
            " keyword TEXT NOT NULL, alert_text TEXT, timestamp REAL NOT NULL,"
            " created_at DATETIME DEFAULT CURRENT_TIMESTAMP,"
            " decision TEXT DEFAULT 'accept', confidence REAL DEFAULT 0.0,"
            " reasons TEXT DEFAULT '', intent_verb TEXT, academic_object TEXT,"
            " negation_detected INTEGER DEFAULT 0, advert_score REAL DEFAULT 0.0,"
            " contact_method TEXT DEFAULT '', sender_username TEXT DEFAULT '',"
            " sender_display TEXT DEFAULT '', sender_contact_url TEXT DEFAULT '',"
            " message_id BIGINT DEFAULT 0, msg_link TEXT DEFAULT '',"
            " group_link TEXT DEFAULT '', chat_username TEXT DEFAULT '',"
            " topic_id BIGINT DEFAULT 0, buttons_json TEXT DEFAULT '')")
        # مخطط supervisor_tasks القديم (v18.3.0) — بلا msg_date_ts فقط
        con.execute(
            "CREATE TABLE supervisor_tasks ("
            " task_id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " msg_hash TEXT UNIQUE NOT NULL,"
            " chat_id INTEGER NOT NULL DEFAULT 0,"
            " message_id INTEGER NOT NULL DEFAULT 0,"
            " sender_id INTEGER NOT NULL DEFAULT 0,"
            " state TEXT DEFAULT 'new', claimed_by TEXT DEFAULT '',"
            " claimed_by_id INTEGER DEFAULT 0, classification TEXT DEFAULT '',"
            " rating TEXT DEFAULT '', advanced TEXT DEFAULT '',"
            " admin_chat_id INTEGER DEFAULT 0, admin_message_id INTEGER DEFAULT 0,"
            " created_at REAL, updated_at REAL)")
        con.commit()
    finally:
        con.close()

    async def run():
        db = EnhancedDatabase()
        assert await db.connect()  # الترحيل يعمل تلقائياً داخل connect
        try:
            for table in ("alerts", "supervisor_tasks"):
                cols = await db._fetchall(f"PRAGMA table_info({table})", ())
                names = {str((r or {}).get("name") or "") for r in cols or []}
                assert "msg_date_ts" in names, f"{table} بلا عمود msg_date_ts"
            # idempotent: إعادة connect لا تفشل ولا تكرر
            db2 = EnhancedDatabase()
            assert await db2.connect()
            await db2.close()
        finally:
            await db.close()
    asyncio.run(run())


# ═══════════════════════════════════════════════════════════════════
# فلترة أسرع — القراءات المتوازية وسقف الإثراء وعلم v177
# ═══════════════════════════════════════════════════════════════════

class _FakeDBFacts:
    def __init__(self, cf=None, lf=None, cf_err=None, lf_err=None, delay=0.0):
        self.cf, self.lf, self.cf_err, self.lf_err, self.delay = \
            cf, lf, cf_err, lf_err, delay
        self.calls: list[str] = []

    async def get_contact_facts(self, sender_id):
        self.calls.append(f"cf:{sender_id}")
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.cf_err:
            raise self.cf_err
        return self.cf

    async def get_message_link_facts(self, chat_id, topic_id=None, message_id=None):
        self.calls.append(f"lf:{chat_id}:{message_id}")
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.lf_err:
            raise self.lf_err
        return self.lf


def _fake_monitor(db):
    from monitors import EnhancedAccountMonitor
    m = EnhancedAccountMonitor.__new__(EnhancedAccountMonitor)
    m.account = {"name": "test"}
    m.db = db
    m.client = object()
    return m


def test_load_v176_facts_parallel_sets_both():
    async def run():
        db = _FakeDBFacts(cf={"usernames": ["ahmed"]}, lf={"root": "https://t.me/x"})
        m = _fake_monitor(db)
        data = {"chat_id": -1001, "message_id": 9, "topic_id": 3}
        await m._load_v176_facts(data, sender_id=55, chat_id=-1001)
        assert data["_v176_contact_facts"] == {"usernames": ["ahmed"]}
        assert data["_v176_link_facts"] == {"root": "https://t.me/x"}
        assert "cf:55" in db.calls and "lf:-1001:9" in db.calls
    asyncio.run(run())


def test_load_v176_facts_one_failure_failsafe():
    """فشل إحدى القراءتين لا يمس الأخرى (نفس دلالات المسار القديم)."""
    async def run():
        db = _FakeDBFacts(
            cf_err=RuntimeError("db down"),
            lf={"root": "ok"},
        )
        m = _fake_monitor(db)
        data = {"chat_id": -1001, "message_id": 0}
        await m._load_v176_facts(data, sender_id=7, chat_id=-1001)
        assert "_v176_contact_facts" not in data
        assert data["_v176_link_facts"] == {"root": "ok"}
    asyncio.run(run())


def test_load_v176_facts_none_results_ignored():
    """غياب facts (None) = السلوك القديم حرفياً — لا مفاتيح تُحقن."""
    async def run():
        db = _FakeDBFacts(cf=None, lf=None)
        m = _fake_monitor(db)
        data = {}
        await m._load_v176_facts(data, sender_id=1, chat_id=2)
        assert "_v176_contact_facts" not in data
        assert "_v176_link_facts" not in data
    asyncio.run(run())


def test_enrich_sender_bounded_cap_exceeded(monkeypatch):
    """حل كيان أبطأ من السقف → يُقطع والمتابعة تحدث (فشل-آمن سريع)."""
    async def run():
        m = _fake_monitor(db=None)

        async def slow_resolver(data):
            await asyncio.sleep(1.0)
            data["enriched"] = True

        async def fast_db(data):
            data["db_enriched"] = True

        m._enrich_sender_via_resolver = slow_resolver
        m._enrich_sender_from_db = fast_db
        import monitors as _mon
        monkeypatch.setattr(
            _mon, "CFG", SimpleNamespace(PIPELINE_ENRICH_TIMEOUT_S=0.1),
            raising=False)
        data = {"_sender_needs_enrichment": True}
        t0 = time.perf_counter()
        await m._enrich_sender_bounded(data)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.8, f"السقف لم يعمل: {elapsed:.2f}s"
        assert "enriched" not in data
        assert data["db_enriched"] is True
    asyncio.run(run())


def test_enrich_sender_bounded_within_cap_completes(monkeypatch):
    """حل أسرع من السقف يُكمل عادي (لا قطع زائف)."""
    async def run():
        m = _fake_monitor(db=None)

        async def quick_resolver(data):
            data["enriched"] = True

        async def noop_db(data):
            data["db_enriched"] = True

        m._enrich_sender_via_resolver = quick_resolver
        m._enrich_sender_from_db = noop_db
        import monitors as _mon
        monkeypatch.setattr(
            _mon, "CFG", SimpleNamespace(PIPELINE_ENRICH_TIMEOUT_S=1.5),
            raising=False)
        data = {"_sender_needs_enrichment": True}
        await m._enrich_sender_bounded(data)
        assert data["enriched"] is True and data["db_enriched"] is True
    asyncio.run(run())


def test_enrich_sender_bounded_zero_cap_is_legacy(monkeypatch):
    """السقف 0 = السلوك القديم حرفياً (بلا wait_for)."""
    async def run():
        m = _fake_monitor(db=None)

        async def slow_resolver(data):
            await asyncio.sleep(0.15)
            data["enriched"] = True

        async def noop_db(data):
            pass

        m._enrich_sender_via_resolver = slow_resolver
        m._enrich_sender_from_db = noop_db
        import monitors as _mon
        monkeypatch.setattr(
            _mon, "CFG", SimpleNamespace(PIPELINE_ENRICH_TIMEOUT_S=0),
            raising=False)
        data = {}
        await m._enrich_sender_bounded(data)
        assert data["enriched"] is True
    asyncio.run(run())


def test_enrich_sender_bounded_draining_skips_resolver(monkeypatch):
    """حالة التفريغ (v15.5.0): لا حل حي إطلاقاً — DB فقط."""
    async def run():
        m = _fake_monitor(db=None)

        async def never(data):
            data["enriched"] = True
            raise AssertionError("لا يجب الاستدعاء في drain")

        async def db_only(data):
            data["db_enriched"] = True

        m._enrich_sender_via_resolver = never
        m._enrich_sender_from_db = db_only
        import monitors as _mon
        monkeypatch.setattr(
            _mon, "CFG", SimpleNamespace(PIPELINE_ENRICH_TIMEOUT_S=1.5),
            raising=False)
        data = {}
        await m._enrich_sender_bounded(data, draining=True)
        assert "enriched" not in data and data["db_enriched"] is True
    asyncio.run(run())


def test_v177_flag_blocks_duplicate_sender_wait(monkeypatch):
    """علم _v177_resolve_attempted يُضبط عند المحاولة الفعلية — حتى عند المهلة."""
    async def run():
        m = _fake_monitor(db=None)
        m.db = SimpleNamespace(
            get_best_access=None, upsert_sender_contact=None,
            record_sender_access_detail=None,
        )
        import monitors as _mon
        from sender_resolver import sender_intel as _si  # نفس استيراد monitors.py
        monkeypatch.setattr(
            _mon, "CFG",
            SimpleNamespace(
                REALTIME_SENDER_RESOLVE_ENABLED=True,
                REALTIME_SENDER_RESOLVE_TIMEOUT_S=0.15,
            ),
            raising=False)

        async def slow_resolve(client, sid, **kw):
            await asyncio.sleep(5.0)

        monkeypatch.setattr(_si, "resolve_entity", slow_resolve, raising=False)
        data = {"sender_id": 99, "chat_id": -1001, "message_id": 1}
        t0 = time.perf_counter()
        await m._v177_realtime_resolve(data)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.2, f"السقف لم يعمل: {elapsed:.2f}s"
        assert data.get("_v177_resolve_attempted") is True
    asyncio.run(run())


def test_v177_flag_absent_when_username_already_valid(monkeypatch):
    """يوزرنيم صالح جاهز → لا محاولة شبكية ولا علم (مسار قديم حرفي)."""
    async def run():
        m = _fake_monitor(db=None)
        import monitors as _mon
        monkeypatch.setattr(
            _mon, "CFG",
            SimpleNamespace(
                REALTIME_SENDER_RESOLVE_ENABLED=True,
                REALTIME_SENDER_RESOLVE_TIMEOUT_S=0.15,
            ),
            raising=False)
        data = {"sender_id": 99, "sender_username": "ahmed_ok"}
        await m._v177_realtime_resolve(data)
        assert "_v177_resolve_attempted" not in data
    asyncio.run(run())


# ═══════════════════════════════════════════════════════════════════
# عقود الإصدار
# ═══════════════════════════════════════════════════════════════════

def test_versions_unified_18_8_0():
    from config import BOT_VERSION
    from dashboard import DASHBOARD_VERSION
    assert BOT_VERSION == "20.2.0"
    assert DASHBOARD_VERSION == "20.2.0"
