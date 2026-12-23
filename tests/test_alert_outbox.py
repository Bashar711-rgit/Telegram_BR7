#!/usr/bin/env python3
"""v17.5 — test_alert_outbox.py (مواصفة §11)

الـoutbox (الحزمة ج §5.8): claim ذرّي بlease (لا متابعة إلا rowcount==1)،
حالات الحياة PLANNED→SENDING→DELIVERED، منع السحب المزدوج.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

os.environ.setdefault("TARGET_GROUP_ID", "-1001234567890")
os.environ.setdefault("DB_TYPE", "sqlite")
os.environ["DB_FILE"] = str(PROJECT_DIR / "tests" / "_test_outbox.db")
for _f in Path(PROJECT_DIR / "tests").glob("_test_outbox.db*"):
    _f.unlink(missing_ok=True)

import database  # noqa: E402
database.start_writer = lambda *a, **k: None  # noqa: E305

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _v175_fresh_db_file():
    """v17.5-fix: الملفات تشارك ملف قاعدة الاختبار الفعلي (CFG.DB_FILE —
    يُقرأ مرة واحدة عند استيراد config عبر conftest، فلا تأثير لتغيير
    DB_FILE في رأس الملف). حذف الملف (+wal/shm) قبل كل اختبار يعزل
    الاختبار عما تبقى في الملف من اختبارات أخرى — بلا تلوث صفوف PLANNED."""
    _base = str(database.CFG.DB_FILE)
    for _suf in ("", "-wal", "-shm"):
        try:
            Path(_base + _suf).unlink(missing_ok=True)
        except OSError:
            pass
    yield

from database import EnhancedDatabase, AlertRecord  # noqa: E402


def test_claim_atomicity_and_lease():
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            rec = AlertRecord(message_hash="out1", chat_id=-1001, sender_id=5,
                              account_name="acc", keyword="k", alert_text="t",
                              timestamp=time.time())
            assert await db.insert_alert_planned(rec, spec_json='{}')
            claimed = await db.claim_alerts_for_delivery(limit=5, lease_seconds=60)
            assert len(claimed) == 1
            row = await db._fetchone(
                "SELECT delivery_state, lease_until FROM alerts WHERE message_hash=?",
                ("out1",))
            assert row["delivery_state"] == "SENDING" and row["lease_until"]
            # صف مؤجَّر → لا سحب ثانٍ (لا متابعة إلا rowcount==1)
            claimed2 = await db.claim_alerts_for_delivery(limit=5, lease_seconds=60)
            assert len(claimed2) == 0
            # تحرير القفل (lease منتهي) → سحب ناجح
            await db._execute("UPDATE alerts SET lease_until = ? WHERE message_hash=?",
                              (time.time() - 1, "out1"))
            await db._commit()
            claimed3 = await db.claim_alerts_for_delivery(limit=5, lease_seconds=60)
            assert len(claimed3) == 1
        finally:
            await db.close()
    asyncio.run(run())


def test_planned_to_delivered_lifecycle():
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            rec = AlertRecord(message_hash="out2", chat_id=-1001, sender_id=6,
                              account_name="acc", keyword="k", alert_text="t2",
                              timestamp=time.time())
            await db.insert_alert_planned(rec)
            await db.finalize_alert_delivery(
                "out2", delivery_state="DELIVERED_FULL", final_transport="bot_api",
                bot_message_id=500, buttons_delivered=2)
            row = await db._fetchone(
                "SELECT delivery_state, bot_message_id, buttons_delivered, lease_until "
                "FROM alerts WHERE message_hash=?", ("out2",))
            assert row["delivery_state"] == "DELIVERED_FULL"
            assert row["bot_message_id"] == 500 and row["buttons_delivered"] == 2
            assert row["lease_until"] is None  # القفل محرر بعد الإنهاء
        finally:
            await db.close()
    asyncio.run(run())


def test_held_no_bot_claimable():
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            rec = AlertRecord(message_hash="out3", chat_id=-1001, sender_id=7,
                              account_name="acc", keyword="k", alert_text="t3",
                              timestamp=time.time())
            await db.insert_alert_planned(rec)
            await db.finalize_alert_delivery("out3", delivery_state="HELD_NO_BOT",
                                             final_transport="bot_api",
                                             last_error_class="NOT_MEMBER")
            claimed = await db.claim_alerts_for_delivery(limit=5, lease_seconds=60)
            hashes = [r["message_hash"] for r in claimed]
            assert "out3" in hashes  # HELD_NO_BOT من حالات السحب (مواصفة §5.8)
        finally:
            await db.close()
    asyncio.run(run())


def test_failed_final_not_claimed():
    """FAILED_FINAL ليست من حالات السحب — الإصلاح من اللوحة فقط."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            rec = AlertRecord(message_hash="out4", chat_id=-1001, sender_id=8,
                              account_name="acc", keyword="k", alert_text="t4",
                              timestamp=time.time())
            await db.insert_alert_planned(rec)
            await db.finalize_alert_delivery("out4", delivery_state="FAILED_FINAL",
                                             final_transport="bot_api",
                                             last_error_class="PERMANENT")
            claimed = await db.claim_alerts_for_delivery(limit=5, lease_seconds=60)
            assert "out4" not in [r["message_hash"] for r in claimed]
        finally:
            await db.close()
    asyncio.run(run())


# ══ v19.6.1: إصلاح عامل إعادة التسليم بالطريقة الآمنة ══════════════════

import json  # noqa: E402


class _FakeBot:
    enabled = True
    last_tier = "t1"
    last_alert_message_id = 777
    last_delivered_keyboard = None

    def __init__(self, ok=True, membership_ok=True):
        self.ok = ok
        self.membership_ok = membership_ok
        self.calls = []

    async def send(self, data, analysis, **kw):
        self.calls.append(data.get("message_hash"))
        return (self.ok, "bot_api", "" if self.ok else "boom")


async def _mk(db, h, *, state="PLANNED", age=0.0, spec=True, lease=None):
    rec = AlertRecord(message_hash=h, chat_id=-1001, sender_id=9, account_name="acc",
                      keyword="k", alert_text="t", timestamp=time.time() - age)
    spec_json = json.dumps({"message_hash": h, "chat": {}, "sender": {}}) if spec else None
    assert await db.insert_alert_planned(rec, spec_json=spec_json)
    if state != "PLANNED" or lease is not None:
        await db._execute("UPDATE alerts SET delivery_state = ?, lease_until = ? WHERE message_hash = ?",
                          (state, lease, h))
        await db._commit()


async def _row(db, h):
    return await db._fetchone(
        "SELECT delivery_state, lease_until, last_error_class FROM alerts WHERE message_hash=?", (h,))


def _app(db, bot):
    from main import EnhancedTelegramBot
    app = object.__new__(EnhancedTelegramBot)
    app.db = db
    app.alert_bot = bot
    return app


_POLL = dict(batch=10, lease_seconds=60, grace_s=120, max_age_s=180)


def test_claim_skips_inflight_planned_and_reports_prev_state():
    """صف PLANNED ضمن عمر الأمان لا يُسحب (المسار المتزامن قد يكون يرسله)،
    والحالة السابقة تُعاد مع كل صف مسحوب."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "g1", age=1)                       # قيد الإرسال
            await _mk(db, "g2", age=150)                     # PLANNED عالق بعد انهيار
            await _mk(db, "g3", state="RETRY_WAIT", age=5)
            claimed = await db.claim_alerts_for_delivery(limit=10, lease_seconds=60,
                                                         planned_grace_s=120)
            got = {r["message_hash"]: r["_prev_state"] for r in claimed}
            assert got == {"g2": "PLANNED", "g3": "RETRY_WAIT"}
            r1 = await _row(db, "g1")
            assert r1["delivery_state"] == "PLANNED" and r1["lease_until"] is None
        finally:
            await db.close()
    asyncio.run(run())


def test_outbox_poll_delivers_row_with_saved_spec():
    """الصف الذي له مواصفات محفوظة (الحالة الطبيعية) كان يرمي UnboundLocalError
    ويبقى SENDING إلى الأبد — الآن يُسلَّم مرة واحدة ويُنهى DELIVERED_FULL."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "d1", state="RETRY_WAIT", age=5)
            bot = _FakeBot()
            out = await _app(db, bot)._alert_outbox_poll_once(**_POLL)
            assert out == {"delivered": 1}
            assert bot.calls == ["d1"]
            r = await _row(db, "d1")
            assert r["delivery_state"] == "DELIVERED_FULL" and r["lease_until"] is None
            assert await _app(db, bot)._alert_outbox_poll_once(**_POLL) == {}
            assert bot.calls == ["d1"]                          # لا إعادة
        finally:
            await db.close()
    asyncio.run(run())


def test_outbox_expires_stale_stuck_row_without_sending():
    """الصف العالق منذ أيام (حالة الإنتاج) لا يُرسل للقناة: FAILED_FINAL بسبب
    مقروء، قابل لإعادة الإرسال من اللوحة، ويختفي من عمق الـoutbox."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "s1", state="SENDING", age=3 * 86400, lease=time.time() - 5)
            bot = _FakeBot()
            out = await _app(db, bot)._alert_outbox_poll_once(**_POLL)
            assert out == {"expired": 1}
            assert bot.calls == []
            r = await _row(db, "s1")
            assert r["delivery_state"] == "FAILED_FINAL"
            assert r["last_error_class"] == "OUTBOX_EXPIRED"
            assert (await db.claim_alerts_for_delivery(limit=5)) == []
        finally:
            await db.close()
    asyncio.run(run())


def test_outbox_never_resends_inflight_planned():
    """تنبيه قيد الإرسال في المسار الأساسي (صف PLANNED حديث بلا قفل) لا يلمسه
    العامل — لا بطاقة مكررة في القناة."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "p1", age=2)
            bot = _FakeBot()
            assert await _app(db, bot)._alert_outbox_poll_once(**_POLL) == {}
            assert bot.calls == []
            r = await _row(db, "p1")
            assert r["delivery_state"] == "PLANNED" and r["lease_until"] is None
        finally:
            await db.close()
    asyncio.run(run())


def test_outbox_held_waits_for_bot_then_expires():
    """HELD_NO_BOT والبوت غائب: ينتظر بلا محاولة إرسال، ثم FAILED_FINAL
    (HOLD_EXPIRED_NO_BOT) بعد نافذة الإمهال — كما صُمم في v17.5."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "h1", state="HELD_NO_BOT", age=10)
            bot = _FakeBot(membership_ok=False)
            app = _app(db, bot)
            assert await app._alert_outbox_poll_once(**_POLL) == {"held_waiting": 1}
            r = await _row(db, "h1")
            assert r["delivery_state"] == "HELD_NO_BOT" and r["lease_until"] is None
            await db._execute("UPDATE alerts SET timestamp = ? WHERE message_hash = ?",
                              (time.time() - 200, "h1"))
            await db._commit()
            assert await app._alert_outbox_poll_once(**_POLL) == {"expired": 1}
            r = await _row(db, "h1")
            assert r["delivery_state"] == "FAILED_FINAL"
            assert r["last_error_class"] == "HOLD_EXPIRED_NO_BOT"
            assert bot.calls == []
        finally:
            await db.close()
    asyncio.run(run())


def test_outbox_held_delivered_when_bot_back():
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "h2", state="HELD_NO_BOT", age=10)
            bot = _FakeBot()
            assert await _app(db, bot)._alert_outbox_poll_once(**_POLL) == {"delivered": 1}
            assert bot.calls == ["h2"]
        finally:
            await db.close()
    asyncio.run(run())


def test_outbox_max_age_override_never_sends_late():
    """ALERT_OUTBOX_MAX_AGE_S=60 (معيار الدقيقة): صف أقدم من 60s لا يُرسل."""
    async def run():
        db = EnhancedDatabase()
        assert await db.connect()
        try:
            await _mk(db, "m1", state="RETRY_WAIT", age=90)
            bot = _FakeBot()
            out = await _app(db, bot)._alert_outbox_poll_once(
                batch=10, lease_seconds=60, grace_s=120, max_age_s=60)
            assert out == {"expired": 1} and bot.calls == []
        finally:
            await db.close()
    asyncio.run(run())


class _CountingPool:
    """وسيط يعدّ استعلامات fetchrow على مجمع asyncpg (اختبار PostgreSQL)."""

    def __init__(self, pool):
        self._p = pool
        self.fetchrow_calls = 0

    async def fetchrow(self, *a, **k):
        self.fetchrow_calls += 1
        return await self._p.fetchrow(*a, **k)

    def __getattr__(self, name):
        return getattr(self._p, name)


@pytest.mark.skipif(not os.getenv("BR7_PG_TEST_DSN"),
                    reason="PostgreSQL محلي غير متاح (BR7_PG_TEST_DSN)")
def test_postgres_claim_grace_prev_state_and_live_lease(monkeypatch):
    """استعلام السحب على PostgreSQL الحقيقي (محرك الإنتاج):
    عمر الأمان + الحالة السابقة + القفل الحي لا يُسحب (كان يُقارن بالقفل الجديد)
    + التوقف عند أول سحب فارغ (كان limit استعلاماً بلا نتيجة في كل دورة)."""
    monkeypatch.setenv("DATABASE_URL", os.environ["BR7_PG_TEST_DSN"])
    import asyncpg  # الاستيراد الشرطي في database.py يتبع DB_TYPE وقت الاستيراد
    monkeypatch.setattr(database, "asyncpg", asyncpg, raising=False)

    async def run():
        db = EnhancedDatabase.__new__(EnhancedDatabase)
        EnhancedDatabase.__init__(db)
        db.db_type = "postgresql"
        assert await db.connect()
        try:
            await db._pool.execute("DELETE FROM alerts WHERE message_hash LIKE 'pg_%'")
            now = time.time()
            for h, state, age, lease in (
                ("pg_fresh", "PLANNED", 1, None),
                ("pg_stuck_planned", "PLANNED", 150, None),
                ("pg_retry", "RETRY_WAIT", 5, None),
                ("pg_live_lease", "SENDING", 50, now + 30),
                ("pg_old_sending", "SENDING", 3 * 86400, now - 5),
            ):
                rec = AlertRecord(message_hash=h, chat_id=-1001, sender_id=9,
                                  account_name="acc", keyword="k", alert_text="t",
                                  timestamp=now - age)
                assert await db.insert_alert_planned(
                    rec, spec_json=json.dumps({"message_hash": h, "chat": {}, "sender": {}}))
                await db._pool.execute(
                    "UPDATE alerts SET delivery_state = $1, lease_until = $2 WHERE message_hash = $3",
                    state, lease, h)
            claimed = await db.claim_alerts_for_delivery(limit=10, lease_seconds=60,
                                                         planned_grace_s=120)
            got = {r["message_hash"]: r["_prev_state"] for r in claimed}
            assert got == {"pg_stuck_planned": "PLANNED", "pg_retry": "RETRY_WAIT",
                           "pg_old_sending": "SENDING"}, got
            st = {r["message_hash"]: (r["delivery_state"], r["lease_until"]) for r in await db._pool.fetch(
                "SELECT message_hash, delivery_state, lease_until FROM alerts WHERE message_hash LIKE 'pg_%'")}
            assert st["pg_fresh"] == ("PLANNED", None)
            assert st["pg_live_lease"][0] == "SENDING" and abs(st["pg_live_lease"][1] - (now + 30)) < 1
            assert st["pg_retry"][0] == "SENDING" and st["pg_retry"][1] > now + 50
            # الكل مؤجَّر الآن → سحب فارغ باستعلام واحد فقط (لا 10)
            cp = _CountingPool(db._pool)
            db._pool = cp
            assert await db.claim_alerts_for_delivery(limit=10, lease_seconds=60,
                                                      planned_grace_s=120) == []
            assert cp.fetchrow_calls == 1
            db._pool = cp._p
            # دورة العامل كاملة على PostgreSQL: القديم يُنهى بلا إرسال، والحديث يُسلَّم
            await db._pool.execute(
                "UPDATE alerts SET lease_until = NULL, delivery_state = 'RETRY_WAIT' "
                "WHERE message_hash = 'pg_retry'")
            await db._pool.execute(
                "UPDATE alerts SET lease_until = $1 WHERE message_hash = 'pg_old_sending'", now - 1)
            bot = _FakeBot()
            out = await _app(db, bot)._alert_outbox_poll_once(**_POLL)
            assert out == {"delivered": 1, "expired": 1}, out
            assert bot.calls == ["pg_retry"]
            fin = {r["message_hash"]: (r["delivery_state"], r["last_error_class"]) for r in await db._pool.fetch(
                "SELECT message_hash, delivery_state, last_error_class FROM alerts "
                "WHERE message_hash IN ('pg_retry', 'pg_old_sending')")}
            assert fin["pg_retry"][0] == "DELIVERED_FULL"
            assert fin["pg_old_sending"] == ("FAILED_FINAL", "OUTBOX_EXPIRED")
        finally:
            try:
                await db._pool.execute("DELETE FROM alerts WHERE message_hash LIKE 'pg_%'")
            except Exception:
                pass
            await db.close()
    asyncio.run(run())
