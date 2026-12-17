"""v18.3.0 — المرحلة ب من التوزيع المزدوج: بطاقة المشرفين.

العقود الحية المختبرة هنا:
* supervisor_card (منطق خالص): تحليل callback_data صارم (بادئة sv_ حصراً
  بحد 64 بايت)، صفوف الحالة/القوائم callback-only، ملخص الحالة الصادق،
  وقرار الصلاحية (DM ⇒ صاحب المحادثة فقط؛ قناة ⇒ مشرف فعلي أو رفض).
* ADMIN_TASKS_ENABLED: افتراضي مفعّل، قاطع طوارئ بلا نشر كود.
* supervisor_tasks في DB: upsert idempotent على msg_hash، قائمة بيضاء
  للتحديث، سجل أحداث، وعدادات آلة الحالة لـ/health/full.
* _build_payload: الصفوف الإدارية تُلحق بعد بوابة السلك على كل إعادة بناء
  (فحتى سلّم الرفض يحفظ أزرار المشرفين) وتبقى عند no_buttons (المقصود).
* مسار النسخة الإدارية: msg_hash يُمرر، الصفوف تُبنى خلف العلم، فشلها
  لا يمس مسار الأعضاء (فشل-آمن حرفياً — نفس عقد المرحلة أ).
* قسم /health/full supervisor_cards بلا أسرار إطلاقاً.
"""

import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest

from config import Config, SecretManager
from alert_bot import AlertBot
import supervisor_card as sv


# ═══════════════════════════════════════════════════════════════════
# أدوات
# ═══════════════════════════════════════════════════════════════════

def _build_cfg(monkeypatch, *, tasks=None, admin="-1002222222222"):
    """بناء CFG ببيئة مضبوطة (نمط test_dual_alerts_v18_2.py المعتمد)."""
    monkeypatch.setenv("TARGET_GROUP_ID", "-1001111111111")
    monkeypatch.setenv("ADMIN_CHAT_ID", admin)
    monkeypatch.delenv("ADMIN_ALERT_CHAT_ID", raising=False)
    if tasks is None:
        monkeypatch.delenv("ADMIN_TASKS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("ADMIN_TASKS_ENABLED", tasks)
    SecretManager.clear_cache()
    Config._instance = None
    try:
        return Config.build()
    finally:
        SecretManager.clear_cache()
        Config._instance = None


def _counter_delta(key: str, before: int) -> int:
    from unified_alerts.stats import get_unified_stats
    return int(get_unified_stats().snapshot().get(key, 0) or 0) - before


class _FakeAdminBot:
    """بوت إداري مزيف — يسجل الاستدعاءات بلا شبكة."""

    def __init__(self, *, enabled=True, chat_id=-1002222222222,
                 result=(True, "username", ""), raises=False):
        self.enabled = enabled
        self.chat_id = chat_id
        self.last_alert_message_id = 555
        self._result = result
        self._raises = raises
        self.calls = []

    async def send(self, data, analysis=None, **kwargs):
        self.calls.append({"data": data, "analysis": analysis, "kwargs": kwargs})
        if self._raises:
            raise RuntimeError("fake network boom")
        return self._result


def _make_monitor(admin_bot, db=None):
    from monitors import EnhancedAccountMonitor
    m = object.__new__(EnhancedAccountMonitor)
    m._bot_ref = SimpleNamespace(admin_alert_bot=admin_bot)
    m.account = {"name": "acc1"}
    m.db = db
    return m


def _task(**over):
    base = {"task_id": 7, "state": "new", "claimed_by": "",
            "classification": "", "rating": "", "sender_id": 4100,
            "chat_id": -1002001, "message_id": 31}
    base.update(over)
    return base


# ═══════════════════════════════════════════════════════════════════
# (1) callback_data — تحليل وبناء
# ═══════════════════════════════════════════════════════════════════

class TestCallbackData:

    def test_build_and_parse_roundtrip(self):
        d = sv.cb(sv.ACT_CLAIM, 42)
        assert d == "sv_a_42"
        p = sv.parse_callback(d)
        assert p == {"action": sv.ACT_CLAIM, "key": "", "task_id": 42}
        # bytes أيضاً (Telethon يرسل بايتات)
        assert sv.parse_callback(d.encode())["task_id"] == 42

    def test_keyed_callbacks_roundtrip(self):
        for action, key in ((sv.ACT_CLASSIFY, "done"), (sv.ACT_RATE, "hi"),
                            (sv.ACT_CLASSIFY, "none")):
            d = sv.cb(action, 9, key)
            p = sv.parse_callback(d)
            assert p["action"] == action and p["key"] == key and p["task_id"] == 9

    def test_limit_64_bytes(self):
        d = sv.cb(sv.ACT_CLASSIFY, 123456789, "done")
        assert len(d.encode()) <= 64
        # task_id ضخم يُقص لصيغة قصيرة تحت السقف
        huge = sv.cb(sv.ACT_CLASSIFY, 10**40, "done")
        assert len(huge.encode()) <= 64
        assert sv.parse_callback(huge)["task_id"] > 0

    def test_invalid_callbacks_rejected(self):
        assert sv.parse_callback("copy_abc") is None
        assert sv.parse_callback("sv_") is None
        assert sv.parse_callback("sv_a_notid") is None
        assert sv.parse_callback("sv_a_0") is None      # task_id <= 0 مرفوض
        assert sv.parse_callback("sv_a_-5") is None
        assert sv.parse_callback("") is None
        assert sv.parse_callback(None) is None
        assert sv.parse_callback(b"\xff\xfe\x00") is None


# ═══════════════════════════════════════════════════════════════════
# (2) الصفوف وآلة الحالة
# ═══════════════════════════════════════════════════════════════════

def _all_buttons(rows):
    return [b for row in rows for b in row]


class TestSupervisorRows:

    def test_new_task_rows(self):
        rows = sv.supervisor_rows(_task())
        assert rows, "بلا صفوف = بطاقة ميتة"
        texts = [b["text"] for b in _all_buttons(rows)]
        assert any("استلام" in t for t in texts)
        assert any("تصنيف" in t for t in texts)
        assert any("تقييم" in t for t in texts)
        assert any("متقدم" in t for t in texts)
        assert any("طلب جديد" in t for t in texts)

    def test_all_buttons_callback_only_and_valid(self):
        rows = sv.supervisor_rows(_task(), menu="classify")
        rows += sv.supervisor_rows(_task(), menu="rate")
        rows += sv.supervisor_rows(_task(), menu="advanced")
        rows += sv.supervisor_rows(_task(), menu="block_confirm")
        for b in _all_buttons(rows):
            assert b.get("callback_data", "").startswith("sv_")
            assert "url" not in b and "copy_text" not in b  # callback-only
            assert sv.parse_callback(b["callback_data"]) is not None

    def test_claimed_task_state_and_no_claim_button(self):
        rows = sv.supervisor_rows(_task(state="claimed", claimed_by="بشار"))
        texts = [b["text"] for b in _all_buttons(rows)]
        assert not any("استلام" in t for t in texts)  # الاستلام مرة واحدة
        assert any("مستلمة بواسطة بشار" in t for t in texts)

    def test_menus_have_back_and_choices(self):
        # v18.4.0: التصنيف على المرسل (sender_labels) — LABEL_CHOICES خمسة
        # + إزالة، بدل CLASSIFY_CHOICES القديمة (done/rejected/...).
        c = sv.supervisor_rows(_task(), menu="classify")
        assert len(c[0]) == len(sv.LABEL_CHOICES)
        assert any("إزالة التصنيف" in b["text"] for b in c[0])
        assert c[-1][0]["text"].startswith("↩️")
        r = sv.supervisor_rows(_task(), menu="rate")
        assert len(r[0]) == len(sv.RATING_CHOICES)
        a = sv.supervisor_rows(_task(), menu="advanced")
        flat = " ".join(b["text"] for b in _all_buttons(a))
        # v18.4.0: قائمة متقدم بدون «معلومات المرسل»/«رفض الطلب» —
        # الحظر والتصعيد والقائمة البيضاء هي العمود الفقري.
        assert "حظر" in flat and "قائمة بيضاء" in flat and "تصعيد" in flat
        bc = sv.supervisor_rows(_task(), menu="block_confirm")
        flat_bc = " ".join(b["text"] for b in _all_buttons(bc))
        assert "نعم" in flat_bc and "تراجع" in flat_bc

    def test_zeroed_task_invalid_id(self):
        assert sv.supervisor_rows(_task(task_id=0)) == []
        assert sv.supervisor_rows({}) == []

    def test_reset_row_present_when_classified(self):
        # v18.4.0: التصنيف على المرسل — الإزالة من قائمة التصنيف نفسها
        # (خيار «🧹 إزالة التصنيف») لا زر تصفير على الصفوف الرئيسية.
        rows = sv.supervisor_rows(_task(classification="liar", rating="hi"))
        texts = [b["text"] for b in _all_buttons(rows)]
        assert any("تصنيف المرسل" in t for t in texts)  # التصنيف متاح دائماً
        menu = sv.supervisor_rows(_task(), menu="classify")
        flat = " ".join(b["text"] for b in _all_buttons(menu))
        assert "إزالة التصنيف" in flat  # مسار الإزالة موجود
        # بلا تصنيف — نفس القائمة (الإزالة idempotent بلا أثر)
        rows2 = sv.supervisor_rows(_task())
        assert any("تصنيف المرسل" in b["text"] for b in _all_buttons(rows2))


class TestStateSummary:

    def test_summary_honest(self):
        # v18.4.0: التصنيف مفتاح من LABEL_AR (liar=كذاب) — لا done/rejected.
        s = sv.state_summary(_task(state="claimed", claimed_by="بشار",
                                   classification="liar", rating="hi"))
        assert "مستلمة بواسطة بشار" in s
        assert "كذاب" in s and "ممتاز" in s

    def test_new_task_summary(self):
        s = sv.state_summary(_task())
        assert "طلب جديد" in s


# ═══════════════════════════════════════════════════════════════════
# (3) الصلاحية — قرار خالص
# ═══════════════════════════════════════════════════════════════════

class TestPrivilegeDecision:

    def test_dm_owner_only(self):
        ok, _ = sv.is_privileged_press(777, 777, None)
        assert ok is True
        ok2, why = sv.is_privileged_press(777, 999, None)
        assert ok2 is False and why == "dm_owner_only"

    def test_channel_admin_allowed(self):
        admin = SimpleNamespace(is_admin=True, status="administrator")
        ok, _ = sv.is_privileged_press(-100333, 555, admin)
        assert ok is True
        creator = SimpleNamespace(is_admin=False, status="creator")
        ok2, _ = sv.is_privileged_press(-100333, 555, creator)
        assert ok2 is True

    def test_channel_member_denied(self):
        member = SimpleNamespace(is_admin=False, status="member")
        ok, why = sv.is_privileged_press(-100333, 555, member)
        assert ok is False and why == "not_admin"

    def test_unknown_permission_denied(self):
        ok, why = sv.is_privileged_press(-100333, 555, None)
        assert ok is False and why == "perm_unknown"

    def test_bad_inputs_denied(self):
        assert sv.is_privileged_press(0, 555, None)[0] is False
        assert sv.is_privileged_press(-100333, 0, None)[0] is False
        assert sv.is_privileged_press("x", 555, None)[0] is False


# ═══════════════════════════════════════════════════════════════════
# (4) التكوين — العلم الافتراضي وقاطع الطوارئ
# ═══════════════════════════════════════════════════════════════════

class TestAdminTasksConfig:

    def test_default_enabled(self, monkeypatch):
        cfg = _build_cfg(monkeypatch)
        assert cfg.ADMIN_TASKS_ENABLED is True

    def test_kill_switch(self, monkeypatch):
        cfg = _build_cfg(monkeypatch, tasks="false")
        assert cfg.ADMIN_TASKS_ENABLED is False


# ═══════════════════════════════════════════════════════════════════
# (5) DB — آلة الحالة الفعلية
# ═══════════════════════════════════════════════════════════════════

class TestSupervisorTasksDB:

    async def test_get_or_create_idempotent(self, db):
        t1 = await db.get_or_create_supervisor_task(
            "hash-sv-1", chat_id=-1002001, message_id=31,
            sender_id=4100, admin_chat_id=-1002222222222)
        assert t1 and t1["task_id"] > 0 and t1["state"] == "new"
        t2 = await db.get_or_create_supervisor_task("hash-sv-1")
        assert t2["task_id"] == t1["task_id"]  # نفس الصف — لا ازدواج

    async def test_set_whitelist_and_audit(self, db):
        t = await db.get_or_create_supervisor_task("hash-sv-2")
        tid = t["task_id"]
        assert await db.set_supervisor_task(
            tid, state="claimed", claimed_by="بشار", claimed_by_id=777,
            evil_column="DROP") is True
        row = await db.get_supervisor_task(tid)
        assert row["state"] == "claimed" and row["claimed_by"] == "بشار"
        assert row.get("evil_column") is None  # القائمة البيضاء رفضت العمود
        assert await db.set_supervisor_task(tid, not_a_column=1) is False
        assert await db.record_supervisor_event(tid, "claim", actor="بشار",
                                                actor_id=777) is True
        stats = await db.get_supervisor_task_stats()
        assert stats["tasks_total"] >= 1 and stats["tasks_claimed"] >= 1
        assert stats["events_total"] >= 1

    async def test_missing_task_none(self, db):
        assert await db.get_supervisor_task(999999) is None
        assert await db.set_supervisor_task(0, state="x") is False
        assert await db.get_or_create_supervisor_task("") is None


# ═══════════════════════════════════════════════════════════════════
# (6) الحمولة — الصفوف الإدارية على Bot API
# ═══════════════════════════════════════════════════════════════════

def _built():
    from alert_bot import build_alert_html
    data = {"chat_id": -1002001, "message_id": 31, "sender_id": 4100,
            "text": "طلب مساعدة في الواجب", "sender_first_name": "أحمد",
            "sender_username": "", "sender_type": "user"}
    return build_alert_html(data, {"keyword": "واجب"})


class TestPayloadExtraRows:

    def test_rows_appended_after_gate(self):
        bot = AlertBot(token="TEST", chat_id=-100333)
        payload = bot._build_payload(
            _built(), include_user_button=True,
            extra_rows=sv.supervisor_rows(_task()))
        kb = payload.get("reply_markup", {}).get("inline_keyboard", [])
        assert len(kb) >= 4  # صف الأعضاء + صفوف المشرفين الثلاثة
        sv_texts = [b["text"] for row in kb for b in row]
        assert any("استلام" in t for t in sv_texts)

    def test_rows_survive_no_buttons_ladder(self):
        """سلّم آخر مقعد (حذف أزرار URL) لا يمس أزرار المشرفين (callback)."""
        bot = AlertBot(token="TEST", chat_id=-100333)
        payload = bot._build_payload(
            _built(), no_buttons=True,
            extra_rows=sv.supervisor_rows(_task()))
        kb = payload.get("reply_markup", {}).get("inline_keyboard", [])
        assert kb and all(b.get("callback_data", "").startswith("sv_")
                          for row in kb for b in row)

    def test_malformed_rows_dropped_honestly(self):
        bot = AlertBot(token="TEST", chat_id=-100333)
        payload = bot._build_payload(
            _built(), extra_rows=[
                [{"text": "", "callback_data": "sv_a_7"}],       # بلا نص
                [{"text": "⭐ تقييم", "callback_data": ""}],      # بلا data
                [{"text": "✅ استلام", "callback_data": "sv_a_7"}],
            ])
        kb = payload.get("reply_markup", {}).get("inline_keyboard", [])
        sv_rows = [row for row in kb
                   if any(b.get("callback_data", "").startswith("sv_") for b in row)]
        assert len(sv_rows) == 1

    def test_send_signature_accepts_extra_rows(self):
        sig = inspect.signature(AlertBot.send)
        assert "extra_rows" in sig.parameters


class TestSendSkipsMtprotoFirst:

    def test_extra_rows_skip_t5_path(self, monkeypatch):
        """extra_rows ⇒ mtproto-first متخطى (T5 يفتقد صفوف المشرفين) —
        السلّم يذهب لBot API الذي يلحق الصفوف على كل إعادة بناء."""
        import alert_bot as ab_mod
        bot = AlertBot(token="TEST", chat_id=-100333, max_retries=1)
        client_calls = []

        class _FakeClient:
            async def send_buttons(self, *a, **k):
                client_calls.append(1)
                return True

        bot._client = _FakeClient()
        monkeypatch.setattr(ab_mod, "_has_tg_scheme_button", lambda b: True)

        async def fake_post(method, payload):
            return 200, {"ok": True, "result": {
                "message_id": 5,
                "reply_markup": {"inline_keyboard": payload.get(
                    "reply_markup", {}).get("inline_keyboard", [])},
            }}

        monkeypatch.setattr(bot, "_post", fake_post)
        bot._pre_send_membership_check = lambda: asyncio.sleep(0)

        async def go():
            return await bot.send(
                {"chat_id": -1002001, "message_id": 31, "sender_id": 4100,
                 "text": "طلب مساعدة", "sender_first_name": "أحمد",
                 "sender_type": "user"},
                {"keyword": "واجب"},
                extra_rows=sv.supervisor_rows(_task()))

        ok, method, reason = asyncio.run(go())
        assert ok is True
        assert client_calls == []  # mtproto-first لم يُستدعَ — الصفوف محفوظة


# ═══════════════════════════════════════════════════════════════════
# (7) مسار النسخة الإدارية — بطاقة المشرفين خلف العلم
# ═══════════════════════════════════════════════════════════════════

class TestAdminCopyTaskSupervisor:

    async def test_rows_passed_when_enabled(self, db):
        fb = _FakeAdminBot()
        m = _make_monitor(fb, db=db)
        data = {"chat_id": -1002001, "message_id": 31, "sender_id": 4100}
        before = int(__import__("unified_alerts.stats", fromlist=["x"])
                     .get_unified_stats().snapshot().get("supervisor_card_sent", 0) or 0)
        await m._admin_alert_copy_task(fb, data, {"keyword": "واجب"},
                                       msg_hash="hash-sv-live-1")
        assert len(fb.calls) == 1
        kwargs = fb.calls[0]["kwargs"]
        rows = kwargs.get("extra_rows")
        assert rows and any("استلام" in b["text"] for row in rows for b in row)
        assert _counter_delta("supervisor_card_sent", before) == 1
        # ربط message_id البطاقة بالمهمة
        t = await db.get_or_create_supervisor_task("hash-sv-live-1")
        assert t["admin_message_id"] == 555

    async def test_flag_off_no_rows(self, db, monkeypatch):
        fb = _FakeAdminBot()
        m = _make_monitor(fb, db=db)
        # المرجع الفعلي في monitors (استيراد مباشر: from config import CFG)
        import monitors as monitors_mod
        monkeypatch.setattr(monitors_mod, "CFG",
                            SimpleNamespace(ADMIN_TASKS_ENABLED=False))
        await m._admin_alert_copy_task(fb, {"chat_id": -1, "message_id": 1},
                                       None, msg_hash="hash-sv-off")
        assert len(fb.calls) == 1
        assert fb.calls[0]["kwargs"].get("extra_rows") is None

    async def test_db_failure_failsoft(self, monkeypatch):
        """فشل DB ⇒ بطاقة المرحلة أ حرفياً (بلا صفوف) بلا استثناء."""
        class _BoomDB:
            async def get_or_create_supervisor_task(self, *a, **k):
                raise RuntimeError("db boom")

        fb = _FakeAdminBot()
        m = _make_monitor(fb, db=_BoomDB())
        before_r = int(__import__("unified_alerts.stats", fromlist=["x"])
                       .get_unified_stats().snapshot().get("supervisor_rows_errors", 0) or 0)
        before_f = int(__import__("unified_alerts.stats", fromlist=["x"])
                       .get_unified_stats().snapshot().get("admin_card_failed", 0) or 0)
        await m._admin_alert_copy_task(fb, {"chat_id": -1, "message_id": 1},
                                       None, msg_hash="hash-sv-boom")
        assert len(fb.calls) == 1  # البطاقة أُرسلت بلا صفوف
        assert fb.calls[0]["kwargs"].get("extra_rows") is None
        assert _counter_delta("supervisor_rows_errors", before_r) == 1
        assert _counter_delta("admin_card_failed", before_f) == 0  # الإرسال نجح

    async def test_no_msg_hash_no_rows(self, db):
        fb = _FakeAdminBot()
        m = _make_monitor(fb, db=db)
        await m._admin_alert_copy_task(fb, {"chat_id": -1, "message_id": 1}, None,
                                       msg_hash="")
        assert len(fb.calls) == 1
        assert fb.calls[0]["kwargs"].get("extra_rows") is None


# ═══════════════════════════════════════════════════════════════════
# (8) قسم /health/full supervisor_cards — بلا أسرار
# ═══════════════════════════════════════════════════════════════════

class TestSupervisorHealthSection:

    def _bot(self, db):
        from main import EnhancedTelegramBot
        b = object.__new__(EnhancedTelegramBot)
        b.db = db
        return b

    async def test_section_with_db(self, db):
        await db.get_or_create_supervisor_task("hash-sv-health-1")
        section = await self._bot(db)._supervisor_cards_health()
        assert section["enabled"] is True
        assert section["tasks"]["tasks_total"] >= 1
        assert set(section["counters"].keys()) == {
            "cards_with_rows", "rows_errors", "callback_ok",
            "callback_denied", "callback_errors", "claimed",
            "classified", "rated", "blocked"}
        blob = json.dumps(section)
        assert "TEST" not in blob and "-100" not in blob  # لا توكن ولا معرّفات

    async def test_section_without_db_failsoft(self):
        section = await self._bot(None)._supervisor_cards_health()
        assert section["tasks"] is None
        assert section["counters"]["callback_ok"] >= 0

    async def test_section_db_error_failsoft(self):
        class _BoomDB:
            is_connected = True
            async def get_supervisor_task_stats(self):
                raise RuntimeError("stats boom")

        section = await self._bot(_BoomDB())._supervisor_cards_health()
        assert section["tasks"] == {"error": "RuntimeError"}
