#!/usr/bin/env python3
"""v17.7 — اختبارات الحل اللحظي للهوية قبل بناء زر «مراسلة» (طلب المالك)

(1) مرسل بلا يوزرنيم → الحل الحي يملأ اليوزرنيم في البيانات + كتابة لحظية
    في DB (sender_contacts/sender_usernames) + إعادة قراءة facts
(2) الكيان min → لا اعتماد يوزرنيم منه (لا تخمين) ولا كتابة يوزرنيم
(3) فشل/مهلة الحل → صمت تام، البيانات كما هي، لا استثناء
(4) يوزرنيم صالح جاهز في facts → لا استدعاء حل حي إطلاقاً (توفير API)
(5) الهوية المخفية (channel/anonymous_admin) والمحذوفة → تخطّي
(6) العلم REALTIME_SENDER_RESOLVE_ENABLED=false → تخطّي كامل
(7) فشل DB أثناء الكتابة → لا استثناء، وتحديث الذاكرة يتم
(8) مرسل حل حيًا بيهوزرنيم → سلّم المرشحين يبدأ برابط t.me (الضمان)
"""
import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

os.environ.setdefault("TARGET_GROUP_ID", "-1001234567890")
os.environ.setdefault("DB_TYPE", "sqlite")
os.environ["DB_FILE"] = str(PROJECT_DIR / "tests" / "_test_v177_realtime.db")

import pytest  # noqa: E402

import database  # noqa: E402
database.start_writer = lambda *a, **k: None  # noqa: E305

import sender_resolver  # noqa: E402
_ORIG_RESOLVE = sender_resolver.sender_intel.resolve_entity
from message_context import contact_candidates  # noqa: E402
from monitors import EnhancedAccountMonitor  # noqa: E402


@pytest.fixture(autouse=True)
def _v177_fresh_db_file():
    _base = str(database.CFG.DB_FILE)
    for _suf in ("", "-wal", "-shm"):
        try:
            Path(_base + _suf).unlink(missing_ok=True)
        except OSError:
            pass
    yield
    # استعادة العلم الافتراضي بعد كل اختبار (CFG مجمدة slots)
    try:
        object.__setattr__(database.CFG, "REALTIME_SENDER_RESOLVE_ENABLED", True)
        object.__setattr__(database.CFG, "REALTIME_SENDER_RESOLVE_TIMEOUT_S", 3.0)
    except Exception:
        pass
    # استعادة الحل الأصلي إن استُبدل
    try:
        sender_resolver.sender_intel.resolve_entity = _ORIG_RESOLVE
    except Exception:
        pass


async def _open():
    d = database.EnhancedDatabase()
    assert await d.connect()
    return d


def _monitor(db, client):
    """مراقب مبسط عبر object.__new__ — بلا Telethon ولا فلتر."""
    m = object.__new__(EnhancedAccountMonitor)
    m.db = db
    m.client = client
    m.account = {"name": "acc1"}
    return m


class _Entity:
    def __init__(self, uid, usernames, access_hash=222, min_=False):
        self.id = uid
        self.username = usernames[0] if usernames else None
        self.usernames = [
            SimpleNamespace(username=u, active=True, editable=False) for u in usernames[1:]
        ] if len(usernames) > 1 else None
        self.access_hash = access_hash
        self.min = min_
        self.first_name = "مرسل"
        self.contact = False
        self.mutual_contact = False
        self.deleted = False


def _mk_resolve(result=None, error=None, calls=None):
    """استبدال الحل في المفرد مباشرة — الاستعادة عبر fixture الخروج."""
    async def fake_resolve(client, sid, **kw):
        if calls is not None:
            calls.append((client, sid, kw))
        if error is not None:
            raise error
        return result
    sender_resolver.sender_intel.resolve_entity = fake_resolve


# ─────────── (1) الحل اللحظي يملأ اليوزرنيم ويكتب DB لحظياً ───────────

def test_realtime_resolve_fills_username_and_writes_db():
    async def go():
        db = await _open()
        try:
            calls = []
            res = SimpleNamespace(ok=True, entity=_Entity(4100, ["fresh_user7", "alt_name77"]),
                                  method="input_peer", attempts=1)
            _mk_resolve(result=res, calls=calls)
            m = _monitor(db, client=object())
            data = {"sender_id": 4100, "chat_id": -1002001, "message_id": 31,
                    "sender_type": "user", "owner_account": "acc1"}
            await m._v177_realtime_resolve(data)
            assert len(calls) == 1 and calls[0][1] == 4100
            # البيانات لحظياً
            assert data.get("sender_username") == "fresh_user7"
            assert data.get("sender_usernames", [])[0] == "fresh_user7"
            # الكتابة اللحظية في DB
            c = await db.get_sender_contact(4100)
            assert c and c["username"] == "fresh_user7"
            names = await db.get_sender_usernames(4100)
            assert "fresh_user7" in names and "alt_name77" in names
            # إعادة قراءة facts — الحقائق الجديدة تعرف اليوزرنيم
            f = data.get("_v176_contact_facts") or {}
            assert "fresh_user7" in (f.get("usernames") or [])
            assert f.get("reachability") == "username"
            # v18.4.0: الحل اللحظي يثري السجل فقط — زر «مراسلة» يتبع سلّم
            # المواصفة: اليوزرنيم النشط المكتشف يتصدر (https://t.me/…) ثم
            # openmessage بالمعرّف الحقيقي
            cands = contact_candidates(
                4100, data.get("sender_usernames"), False, sender_type="user",
                route_order=f.get("route_order"), blocked_routes=f.get("blocked_routes"),
                facts_usernames=f.get("usernames"),
            )
            assert cands == ["https://t.me/fresh_user7",
                             "tg://openmessage?user_id=4100"]
        finally:
            await db.close()
    asyncio.run(go())


def test_realtime_resolve_writes_access_hash():
    async def go():
        db = await _open()
        try:
            res = SimpleNamespace(ok=True, entity=_Entity(4101, [], access_hash=987),
                                  method="sender_id", attempts=1)
            _mk_resolve(result=res)
            m = _monitor(db, client=object())
            data = {"sender_id": 4101, "chat_id": -1002001, "message_id": 32,
                    "sender_type": "user"}
            await m._v177_realtime_resolve(data)
            # بلا يوزرنيم — لكن access_hash صالح مكتوب لحظياً
            row = await db._fetchone(
                "SELECT access_hash, is_min FROM sender_access WHERE sender_id=4101")
            assert row and row["access_hash"] == 987 and row["is_min"] == 0
            assert data.get("sender_access_hash") == 987
            # facts تُعد القراءة — resolvable
            f = data.get("_v176_contact_facts") or {}
            assert f.get("reachability") == "resolvable"
        finally:
            await db.close()
    asyncio.run(go())


# ─────────── (2) الكيان min → لا تخمين ───────────

def test_min_entity_never_trusted():
    async def go():
        db = await _open()
        try:
            res = SimpleNamespace(ok=True,
                                  entity=_Entity(4102, ["min_user9"], min_=True),
                                  method="input_peer", attempts=1)
            _mk_resolve(result=res)
            m = _monitor(db, client=object())
            data = {"sender_id": 4102, "chat_id": -1002001, "message_id": 33,
                    "sender_type": "user"}
            await m._v177_realtime_resolve(data)
            # لا يوزرنيم في البيانات ولا في sender_contacts (لا تخمين من min)
            assert not data.get("sender_username")
            c = await db.get_sender_contact(4102)
            assert not (c or {}).get("username")
        finally:
            await db.close()
    asyncio.run(go())


# ─────────── (3) فشل/مهلة الحل → صمت تام ───────────

def test_resolve_failure_is_silent():
    async def go():
        db = await _open()
        try:
            # استثناء داخل الحل
            _mk_resolve(error=RuntimeError("network down"))
            m = _monitor(db, client=object())
            data = {"sender_id": 4103, "chat_id": -1002001, "message_id": 34,
                    "sender_type": "user"}
            await m._v177_realtime_resolve(data)  # لا استثناء
            assert not data.get("sender_username")
            # نتيجة غير ناجحة (reason فقط)
            _mk_resolve(result=SimpleNamespace(ok=False, reason="not_found"))
            await m._v177_realtime_resolve(data)
            assert not data.get("sender_username")
            # مهلة wait_for
            async def slow_resolve(client, sid, **kw):
                await asyncio.sleep(30)
            _mk_resolve()
            sender_resolver.sender_intel.resolve_entity = slow_resolve
            try:
                object.__setattr__(database.CFG, "REALTIME_SENDER_RESOLVE_TIMEOUT_S", 0.5)
            except Exception:
                pass
            import time as _t
            _t0 = _t.time()
            await m._v177_realtime_resolve(data)
            assert _t.time() - _t0 < 5  # السقف يمنع التعليق
            assert not data.get("sender_username")
        finally:
            await db.close()
            object.__setattr__(database.CFG, "REALTIME_SENDER_RESOLVE_TIMEOUT_S", 3.0)
    asyncio.run(go())


# ─────────── (4) يوزرنيم جاهز → لا استدعاء حل ───────────

def test_valid_username_skips_resolve():
    async def go():
        db = await _open()
        try:
            calls = []
            _mk_resolve(calls=calls)
            m = _monitor(db, client=object())
            data = {"sender_id": 4104, "chat_id": -1002001, "message_id": 35,
                    "sender_type": "user", "sender_username": "already_ok1"}
            await m._v177_realtime_resolve(data)
            assert calls == []  # لا استدعاء API
            assert data.get("sender_username") == "already_ok1"
            # facts فيها يوزرنيم أيضاً تكفي
            data2 = {"sender_id": 4105, "chat_id": -1002001, "message_id": 36,
                     "sender_type": "user",
                     "_v176_contact_facts": {"usernames": ["facts_nm77"]}}
            await m._v177_realtime_resolve(data2)
            assert calls == []
        finally:
            await db.close()
    asyncio.run(go())


# ─────────── (5) الهوية المخفية/المحذوفة → تخطّي ───────────

def test_hidden_and_deleted_types_skip():
    async def go():
        db = await _open()
        try:
            calls = []
            _mk_resolve(calls=calls)
            m = _monitor(db, client=object())
            for sid, st, deleted in ((4200, "channel", False),
                                     (4201, "anonymous_admin", False),
                                     (4202, "user", True),
                                     (4203, "deleted", False)):
                data = {"sender_id": sid, "chat_id": -1002001, "message_id": 40,
                        "sender_type": st, "sender_is_deleted": deleted}
                await m._v177_realtime_resolve(data)
            assert calls == []  # لا استدعاء لأي حالة
        finally:
            await db.close()
    asyncio.run(go())


# ─────────── (6) العلم مغلق → تخطّي كامل ───────────

def test_disabled_flag_skips_everything():
    async def go():
        db = await _open()
        try:
            calls = []
            _mk_resolve(calls=calls)
            object.__setattr__(database.CFG, "REALTIME_SENDER_RESOLVE_ENABLED", False)
            m = _monitor(db, client=object())
            data = {"sender_id": 4300, "chat_id": -1002001, "message_id": 41,
                    "sender_type": "user"}
            await m._v177_realtime_resolve(data)
            assert calls == []
        finally:
            await db.close()
            object.__setattr__(database.CFG, "REALTIME_SENDER_RESOLVE_ENABLED", True)
    asyncio.run(go())


# ─────────── (7) فشل DB أثناء الكتابة → لا استثناء وتحديث الذاكرة يتم ───────────

class _WriteFailDB:
    """DB يفشل في الكتابة فقط — القراءة (facts) تعمل."""

    def __init__(self, inner):
        self._inner = inner

    async def upsert_sender_contact(self, *a, **k):
        raise RuntimeError("db write boom")

    async def record_sender_access_detail(self, *a, **k):
        raise RuntimeError("db write boom")

    async def get_contact_facts(self, sid, **k):
        return await self._inner.get_contact_facts(sid)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_db_write_failure_does_not_stop_resolve():
    async def go():
        db = await _open()
        try:
            res = SimpleNamespace(ok=True, entity=_Entity(4400, ["wfail_nm1"]),
                                  method="input_peer", attempts=1)
            _mk_resolve(result=res)
            m = _monitor(db=_WriteFailDB(db), client=object())
            data = {"sender_id": 4400, "chat_id": -1002001, "message_id": 42,
                    "sender_type": "user"}
            await m._v177_realtime_resolve(data)  # لا استثناء رغم فشل الكتابة
            # تحديث الذاكرة يتم (التنبيه يستفيد لحظياً رغم فشل DB)
            assert data.get("sender_username") == "wfail_nm1"
            # facts تقرأ DB الفعلي — الكتابة فشلت فلا اليوزرنيم فيها (صدق DB)
            f = data.get("_v176_contact_facts") or {}
            assert "wfail_nm1" not in (f.get("usernames") or [])
        finally:
            await db.close()
    asyncio.run(go())


# ─────────── (8) الحل مع access_hash من حساب آخر (ربط قاعدة لحظية) ───────────

def test_db_lookup_bridge_cross_account():
    async def go():
        db = await _open()
        try:
            # حساب آخر رأى المرسل وسجّل hashه — يُستخدم في الحل الحي
            await db.record_sender_access_detail(4500, "accOther", access_hash=123456, verified=True)
            captured = {}

            async def fake_resolve(client, sid, *, access_hash=None, db_lookup=None, **kw):
                row = await db_lookup() if db_lookup else None
                captured["row"] = row
                captured["access_hash_param"] = access_hash
                return SimpleNamespace(ok=False, reason="not_resolvable")

            sender_resolver.sender_intel.resolve_entity = fake_resolve
            m = _monitor(db, client=object())
            data = {"sender_id": 4500, "chat_id": -1002001, "message_id": 43,
                    "sender_type": "user"}
            await m._v177_realtime_resolve(data)
            # الجسر قرأ hash الحساب الآخر من sender_access
            assert captured["row"]["access_hash"] == 123456
        finally:
            await db.close()
    asyncio.run(go())
