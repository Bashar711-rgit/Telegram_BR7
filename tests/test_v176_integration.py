#!/usr/bin/env python3
"""v17.6 — اختبارات تكامل «الوصول للمرسل وللرسالة» (مواصفة المرحلة 4، بلا شبكة)

(1) الترتيب الجديد للمرشحين مع facts وحظر المسارات
(2) رجوع «جروب» لجذر القروب عند غياب msg_id
(3) تسجيل نتيجة المسار بعد الإرسال وحظره بعد فشلين (DB + جليزة AlertBot)
(4) resolve_chat_username يعوّض فشل الحل الحي
(5) فشل أي استدعاء DB لا يوقف التنبيه (استثناء في كل دالة جديدة)
(6) is_min لا يستبدل hash صالحًا
(7) callback منبثق ثم خاص ثم قناة (+ الثقة low لا تُعرض كحقيقة)

تكيف محلي: config.py الحالي dataclass مجمدة — نفس نمط v17.5 (حذف ملف
قاعدة الاختبار +wal/shm قبل كل اختبار عبر fixture autouse).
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
os.environ["DB_FILE"] = str(PROJECT_DIR / "tests" / "_test_v176_integration.db")

import pytest  # noqa: E402

import database  # noqa: E402
database.start_writer = lambda *a, **k: None  # noqa: E305

from message_context import contact_candidates, build_group_urls  # noqa: E402


@pytest.fixture(autouse=True)
def _v176_fresh_db_file():
    _base = str(database.CFG.DB_FILE)
    for _suf in ("", "-wal", "-shm"):
        try:
            Path(_base + _suf).unlink(missing_ok=True)
        except OSError:
            pass
    yield


async def _open():
    d = database.EnhancedDatabase()
    assert await d.connect()
    return d


# ═══════════ (1) الترتيب الجديد للمرشحين مع facts وحظر المسارات ═══════════

def test_candidate_order_with_facts_and_blocks():
    # v18.4.0 (كان الصيغة الحصرية v17.9): facts/route_order لا تغيّر السلّم؛
    # حظر openmessage الموثّق يحذف المسار المرفوض فقط — رابط اليوزرنيم يبقى
    cands = contact_candidates(
        777, ["live_old"], False, sender_type="user",
        route_order=["username", "user_id", "openmessage"],
        blocked_routes=["openmessage"],
        facts_usernames=["fresh_nm1"],
    )
    assert cands == ["https://t.me/live_old"]

    cands2 = contact_candidates(
        777, ["live_old"], False, sender_type="user",
        route_order=["username", "user_id", "openmessage"],
        facts_usernames=["fresh_nm1"],
    )
    assert cands2 == ["https://t.me/live_old", "tg://openmessage?user_id=777"]


def test_candidate_order_respects_route_order():
    # v17.9: route_order معلمة توافق — الناتج الصيغة الحصرية فقط
    cands = contact_candidates(
        778, [], False, sender_type="user",
        route_order=["openmessage", "user_id"],
    )
    assert cands == ["tg://openmessage?user_id=778"]


def test_candidates_no_facts_ladder_username_first():
    # v18.4.0 (كان «legacy_behavior_unchanged» في v17.9): بلا facts — نفس
    # سلّم المواصفة: يوزرنيم نشط صالح يتصدر ثم openmessage بالمعرّف الحقيقي
    cands = contact_candidates(779, ["legacy_nm"], False, sender_type="")
    assert cands == ["https://t.me/legacy_nm", "tg://openmessage?user_id=779"]


def test_candidates_hidden_and_invalid_excluded():
    assert contact_candidates(780, ["x_nm11"], False, sender_type="anonymous_admin") == []
    assert contact_candidates(781, [], True, sender_type="user") == []
    assert contact_candidates(0, [], False) == []
    assert contact_candidates(782, ["bad"], False, sender_type="channel") == []


# ═══════════ (2) رجوع «جروب» لجذر القروب عند غياب msg_id ═══════════

def test_group_root_fallback_when_no_msg_id():
    # يوزرنيم من facts فقط + بلا msg_id صالح → جذر عام
    primary, fb = build_group_urls(
        {}, -1001234567890, {"message_id": 0},
        link_facts={"username": "resolved_grp", "topic_id": 0},
    )
    assert primary == "https://t.me/resolved_grp" and fb is None
    # خاص -100 بلا يوزرنيم وبلا msg_id → جذر خاص
    primary, fb = build_group_urls(
        {}, "-1001234567891", {"message_id": None}, link_facts={},
    )
    assert primary == "https://t.me/c/1234567891" and fb is None
    # قروب قديم بلا أي رابط → (None, None) — يُحذف الزر فقط هنا
    assert build_group_urls({}, -5551234, {"message_id": 0}) == (None, None)


def test_group_link_compensation_from_facts():
    # msg_id صالح + يوزرنيم من facts (فشل الحل الحي) → رابط رسالة كامل + موضوع
    primary, fb = build_group_urls(
        {"chat_username": ""}, -1001234567890, {"message_id": 55},
        link_facts={"username": "resolved_grp", "topic_id": 7, "internal_id": 1234567890},
    )
    assert primary == "https://t.me/resolved_grp/7/55"
    assert fb == "tg://resolve?domain=resolved_grp&post=55&topic=7"
    # topics/internal_id من facts عند غيابهما في chat dict
    primary, fb = build_group_urls(
        {}, -1001234567890, {"message_id": 55},
        link_facts={"username": "", "topic_id": 7, "internal_id": 1234567890},
    )
    assert primary == "https://t.me/c/1234567890/7/55"
    assert fb == "tg://privatepost?channel=1234567890&post=55&topic=7"


def test_group_link_live_username_wins_over_facts():
    # اليوزرنيم الحي يفوق حقائق DB — compensation فقط عند الغياب
    primary, _ = build_group_urls(
        {"chat_username": "live_grp"}, -1001234567890, {"message_id": 9},
        link_facts={"username": "resolved_grp", "topic_id": 0},
    )
    assert primary == "https://t.me/live_grp/9"


# ═══════════ (3) نتيجة المسار بعد الإرسال + الحظر بعد فشلين ═══════════

def test_route_outcome_blocks_after_two_failures():
    async def go():
        db = await _open()
        try:
            assert await db.record_sender_route_outcome(
                900, "user_id", False, error_class="BUTTON_USER_INVALID")
            assert not await db.is_sender_route_blocked(900, "user_id")
            await db.record_sender_route_outcome(
                900, "user_id", False, error_class="BUTTON_USER_INVALID")
            # فشلان متتاليان → حظر 6 ساعات
            assert await db.is_sender_route_blocked(900, "user_id")
            # facts تستبعد المسار المحظور من السلّم
            await db.upsert_sender_contact({"sender_id": 900, "chat_id": -1001, "message_id": 1})
            f = await db.get_contact_facts(900)
            assert "user_id" in f["blocked_routes"]
            assert "user_id" not in f["route_order"]
            # نجاح واحد يزيل الحظر (consecutive_fail=0)
            await db.record_sender_route_outcome(900, "user_id", True)
            assert not await db.is_sender_route_blocked(900, "user_id")
        finally:
            await db.close()
    asyncio.run(go())


def test_alertbot_db_block_bridge_and_cache():
    from alert_bot import AlertBot

    async def go():
        db = await _open()
        try:
            bot = AlertBot(token="", chat_id=0, db=db)
            # بلا حظر → False
            assert await bot._v176_is_route_blocked(999, "user_id") is False
            # فشلان → حظر؛ فحص جديد (بعد تصفير الجليزة) يقرأ DB
            await db.record_sender_route_outcome(999, "user_id", False)
            await db.record_sender_route_outcome(999, "user_id", False)
            bot._v176_block_cache.clear()
            assert await bot._v176_is_route_blocked(999, "user_id") is True
            # الجليزة 60 ثانية: القيمة مخزنة — تحديث DB لا يظهر فوراً
            await db.record_sender_route_outcome(999, "user_id", True)
            assert await bot._v176_is_route_blocked(999, "user_id") is True
            # بلا db → False دائماً (توافق خلفي)
            bot_legacy = AlertBot(token="", chat_id=0)
            assert await bot_legacy._v176_is_route_blocked(999, "user_id") is False
        finally:
            await db.close()
    asyncio.run(go())


# ═══════════ (4) resolve_chat_username يعوّض فشل الحل الحي ═══════════

def test_resolve_chat_username_chain_compensates():
    async def go():
        db = await _open()
        try:
            cid = -1007777777777
            # بلا أي مصدر → None (لا تخمين)
            assert await db.resolve_chat_username(cid) is None
            # الحل الحي القديم في sources → medium
            await db._execute(
                "INSERT INTO sources (chat_id, username) VALUES (?, 'live_src_nm')", (cid,))
            await db._commit()
            r = await db.resolve_chat_username(cid)
            assert r["source"] == "sources" and r["confidence"] == "medium"
            # بروفايل من مرصد المرحلة 1 → high يتفوق
            await db.upsert_chat_profile(cid, username="profile_nm9")
            r = await db.resolve_chat_username(cid)
            assert r == {"username": "profile_nm9", "source": "chat_profiles",
                         "confidence": "high"}
            # حقائق بناء الرابط تجمع كل شيء (تعويض كامل)
            f = await db.get_message_link_facts(cid, topic_id=2, message_id=10)
            assert f["username"] == "profile_nm9"
            assert f["link_kind"] == "public_topic"
            assert f["username_source"] == "chat_profiles"
        finally:
            await db.close()
    asyncio.run(go())


# ═══════════ (5) فشل أي استدعاء DB لا يوقف التنبيه ═══════════

class _BoomDB:
    """DB يستثني في كل دالة v17.6 — التكامل يجب أن يتحمله كلياً (فشل-آمن)."""

    async def get_contact_facts(self, *a, **k): raise RuntimeError("boom")
    async def get_message_link_facts(self, *a, **k): raise RuntimeError("boom")
    async def record_sender_route_outcome(self, *a, **k): raise RuntimeError("boom")
    async def update_alert_link_context(self, *a, **k): raise RuntimeError("boom")
    async def update_alert_delivery_routes(self, *a, **k): raise RuntimeError("boom")
    async def is_sender_route_blocked(self, *a, **k): raise RuntimeError("boom")
    async def upsert_chat_profile(self, *a, **k): raise RuntimeError("boom")
    async def record_chat_access(self, *a, **k): raise RuntimeError("boom")
    async def upsert_chat_topic(self, *a, **k): raise RuntimeError("boom")
    async def set_group_message_link_context(self, *a, **k): raise RuntimeError("boom")
    async def record_sender_access_detail(self, *a, **k): raise RuntimeError("boom")
    async def prune_link_access_v176(self, *a, **k): raise RuntimeError("boom")
    async def upsert_sender_contact(self, *a, **k): raise RuntimeError("boom")
    async def upsert_sender_access(self, *a, **k): raise RuntimeError("boom")


def test_db_failure_never_stops_alert_paths():
    from alert_bot import AlertBot
    from alert_delivery import _v176_record_db_outcomes
    from monitors import EnhancedAccountMonitor

    async def go():
        boom = _BoomDB()
        bot = AlertBot(token="", chat_id=0, db=boom)
        # فحص الحظر من DB المفشول → False (لا استثناء، الإرسال يمضي)
        assert await bot._v176_is_route_blocked(1234, "user_id") is False
        # كتابة النتائج على DB المفشول → لا استثناء (spec/data مبسطة)
        spec = SimpleNamespace(message_hash="h1", sender=SimpleNamespace(id=5))
        bot.last_route_outcomes = {"sender_id": 5, "ok": "username",
                                   "failed": [("user_id", "BUTTON_USER_INVALID")]}
        bot.last_link_context = {"contact_route": "username",
                                 "contact_candidates": ["https://t.me/abcde"]}
        await _v176_record_db_outcomes(boom, spec, {"sender_type": "user"}, bot,
                                       error_class="X")
        # مرصد المرحلة 1 على DB المفشول → لا استثناء (event بلا كيانات)
        m = object.__new__(EnhancedAccountMonitor)
        m._v176_obs_lock = asyncio.Lock()
        m._v176_chat_ts = {}
        m._v176_topic_seen = set()
        m.db = boom
        m.account = {"name": "acc1"}
        await m._v176_chat_observability(
            SimpleNamespace(chat=None, sender=None),
            {"chat_id": -1001, "message_id": 1, "sender_id": 5,
             "sender_access_hash": 42, "topic_id": None},
        )
        # تصنيف sender_type في كتلة الحفظ — بلا سبات يُحصّل الفشل
        # (المنطق داخل try/except مستقل — يتحقق هنا ببساطة أن السمات غائبة آمنة)

    asyncio.run(go())


def test_broken_facts_do_not_break_builders():
    # facts مشوّهة الأنواع (من استثناء/تلف) — البنّاءان يعيدان سلوكاً سليماً
    # v18.4.0: السلّم لا يتأثر بجودة facts إطلاقاً — t.me ثم openmessage
    cands = contact_candidates(
        1300, ["ok_nm123"], False, sender_type="user",
        route_order="garbage", blocked_routes=77, facts_usernames=99,
    )
    assert cands == ["https://t.me/ok_nm123", "tg://openmessage?user_id=1300"]
    primary, fb = build_group_urls(
        {}, -1001234567890, {"message_id": 5}, link_facts="garbage",
    )
    assert primary == "https://t.me/c/1234567890/5" and fb is not None


# ═══════════ (6) is_min لا يستبدل hash صالحًا ═══════════

def test_is_min_never_replaces_valid_hash():
    async def go():
        db = await _open()
        try:
            assert await db.record_sender_access_detail(
                1200, "acc", access_hash=111, is_min=False, verified=True)
            # min لا يستبدل صالحاً
            assert await db.record_sender_access_detail(
                1200, "acc", access_hash=999, is_min=True)
            row = await db._fetchone(
                "SELECT access_hash, is_min FROM sender_access WHERE sender_id=1200")
            assert row["access_hash"] == 111 and row["is_min"] == 0
            # صالح جديد يستبدل min لحساب بلا نسخة صالحة
            assert await db.record_sender_access_detail(
                1200, "acc2", access_hash=555, is_min=True)
            assert await db.record_sender_access_detail(
                1200, "acc2", access_hash=777, is_min=False)
            row2 = await db._fetchone(
                "SELECT access_hash, is_min FROM sender_access "
                "WHERE sender_id=1200 AND account_name='acc2'")
            assert row2["access_hash"] == 777 and row2["is_min"] == 0
            # الوصول لا يحسب min ضمن الصالحة
            assert await db.get_best_access(1200) is not None
        finally:
            await db.close()
    asyncio.run(go())


# ═══════════ (7) callback منبثق ثم خاص ثم قناة ═══════════

CARD_POPUP = (
    "👤 @popup_user\n"
    "المرسل : ID 4242\n"
    "رابط الرساله : https://t.me/g/12"
)
CARD_NO_USERNAME = (
    "👤 محدب\n"
    "المرسل : ID 5152\n"
    "رابط الرساله : https://t.me/g/13"
)


class _CbDB:
    """stub db لكولباك «مراسلة» — facts/resolve قابلان للتحكم."""

    def __init__(self, facts_username="", resolve_result=None):
        self._facts_username = facts_username
        self._resolve_result = resolve_result

    async def get_contact_facts(self, sid, **k):
        return {"usernames": ([self._facts_username] if self._facts_username else [])}

    async def resolve_sender_username(self, sid, **k):
        return self._resolve_result


class _FakeEvent:
    def __init__(self, chat_id, payload, card, *, private_fails=False):
        self.chat_id = chat_id
        self.data = payload
        self.sender_id = 31337
        self.message = SimpleNamespace(raw_text=card)
        self.answers = []
        self.responds = []
        self.private_sends = []
        self._private_fails = private_fails
        self.client = self

    async def answer(self, text=None, alert=False):
        self.answers.append((text or "", bool(alert)))

    async def respond(self, text, **kw):
        self.responds.append(text)

    async def send_message(self, peer, text, **kw):
        if self._private_fails:
            raise RuntimeError("private blocked")
        self.private_sends.append((peer, text))


def _client(db):
    from alert_ui import AlertBotClient
    return AlertBotClient(api_id=1, api_hash="x", token=None, db=db,
                          target_chat_id=-1001234567890)


def test_callback_popup_with_available_info():
    async def go():
        c = _client(_CbDB())
        ev = _FakeEvent(-1001234567890, b"^contactinfo_4242", CARD_POPUP)
        await c._handle_contactinfo_callback(ev)
        assert len(ev.answers) == 1
        text, alert = ev.answers[0]
        assert alert is True
        assert "@popup_user" in text and "ID 4242" in text and "t.me/g/12" in text
        assert not ev.private_sends and not ev.responds
    asyncio.run(go())


def test_callback_username_completed_from_facts():
    async def go():
        c = _client(_CbDB(facts_username="facts_nm1"))
        ev = _FakeEvent(-1001234567890, b"^contactinfo_5152", CARD_NO_USERNAME)
        await c._handle_contactinfo_callback(ev)
        text, alert = ev.answers[0]
        assert alert is True
        assert "facts_nm1" in text  # مُكمل من facts (نشط صالح — أساسي أولاً)
    asyncio.run(go())


def test_callback_low_confidence_not_shown_as_fact():
    async def go():
        c = _client(_CbDB(resolve_result={"username": "stale_nm", "confidence": "low"}))
        ev = _FakeEvent(-1001234567890, b"^contactinfo_5152", CARD_NO_USERNAME)
        await c._handle_contactinfo_callback(ev)
        text, alert = ev.answers[0]
        assert alert is True
        assert "stale_nm" not in text  # الثقة low لا تُعرض كحقيقة
        assert "ID 5152" in text
    asyncio.run(go())


def test_callback_long_text_private_then_channel():
    long_name = "n" * 300  # يدفع النص فوق ~200 حرف
    async def go():
        # خاص ينجح → الرسالة الخاصة تصل لمن ضغط
        c1 = _client(_CbDB(facts_username=long_name))
        ev1 = _FakeEvent(-1001234567890, b"^contactinfo_5152", CARD_NO_USERNAME)
        await c1._handle_contactinfo_callback(ev1)
        assert ev1.private_sends and ev1.private_sends[0][0] == 31337
        assert long_name in ev1.private_sends[0][1]
        assert not ev1.responds
        # خاص يفشل → نسخة مختصرة في القناة
        c2 = _client(_CbDB(facts_username=long_name))
        ev2 = _FakeEvent(-1001234567890, b"^contactinfo_5152", CARD_NO_USERNAME,
                         private_fails=True)
        await c2._handle_contactinfo_callback(ev2)
        assert not ev2.private_sends
        assert len(ev2.responds) == 1
        assert len(ev2.responds[0]) <= 201
    asyncio.run(go())


def test_callback_denied_from_other_chat():
    async def go():
        c = _client(_CbDB())
        ev = _FakeEvent(-99999, b"^contactinfo_4242", CARD_POPUP)
        await c._handle_contactinfo_callback(ev)
        assert ev.answers == [("غير متاح هنا", True)]
    asyncio.run(go())
