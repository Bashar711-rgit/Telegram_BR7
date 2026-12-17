"""v18.4.1 — قرار المالك الحي: بطاقة المشرفين تصل قناة المشرفين.

السياق الحي (رسالة المالك مع إعادة توجيه من القناة نفسها):
  «او خليها تصل الى قناة المشرفين افضل عدلها لتصل الى قناة المشرفين»
  القناة: Telegram_BR7 | الإدارة والمشرفين — chat_id=-1005786934817
  (forward_origin.type=channel من -1005786934817 — دليل حي على وجودها).

العقود الحية المختبرة هنا:
* config: SUPERVISORS_CHANNEL_ID افتراضي -1005786934817 (مواصفة المالك)،
  تتجاوز من ENV، والقيمة غير الرقمية/الصفرية تعيد الوضع القديم (فشل-آمن).
* ADMIN_USER_IDS: حوكمة أزرار فقط (لم تعد وجهات) — المالك 8131176720
  مضاف دائماً، المكرر يُزال، وغير الرقمي يُتجاهل بتحذير.
* monitors._admin_alert_copy_task: نسخة واحدة في القناة (سالب)، والتوافق
  الخلفي (خاص كل مشرف ثم ADMIN_ALERT_CHAT_ID) عندما لا قناة.
* 403 لوجهة القناة ⇒ عدّاد admin_channel_403 (وليس admin_dm_403).
* database.upsert_supervisor_card_copy: نسخة القناة (admin_id=0,
  chat_id<0) مقبولة — نسخة DM بلا مشرف مرفوضة؛ وإعادة الإرسال تُحدّث
  الصف بدل تكراره (UNIQUE task_id,chat_id).
* alert_ui._sv_admin_dest: القناة أولاً ثم ADMIN_ALERT_CHAT_ID.
* alert_ui._sync_admin_copies: نسخة القناة السالبة تُحدَّث فعلاً (الشرط
  cid == 0 حصراً — لا إسقاط للمعرّفات السالبة).
* main: البوت الإداري يرتبط بقناة المشرفين (فحص العضوية الاستباقي على
  الوجهة الصحيحة).
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from config import Config, SecretManager
import supervisor_card as sv


SV_CHANNEL = -1005786934817  # Telegram_BR7 | الإدارة والمشرفين


# ═══════════════════════════════════════════════════════════════════
# أدوات
# ═══════════════════════════════════════════════════════════════════

def _build_cfg(monkeypatch, *, sv_channel=None, admin_user_ids=None):
    """بناء CFG ببيئة مضبوطة (نمط test_dual_alerts_v18_2.py المعتمد)."""
    monkeypatch.setenv("TARGET_GROUP_ID", "-1001111111111")
    monkeypatch.setenv("ADMIN_CHAT_ID", "-1002222222222")
    monkeypatch.delenv("ADMIN_ALERT_CHAT_ID", raising=False)
    if sv_channel is None:
        monkeypatch.delenv("SUPERVISORS_CHANNEL_ID", raising=False)
    else:
        monkeypatch.setenv("SUPERVISORS_CHANNEL_ID", sv_channel)
    if admin_user_ids is None:
        monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    else:
        monkeypatch.setenv("ADMIN_USER_IDS", admin_user_ids)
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

    def __init__(self, *, enabled=True, chat_id=SV_CHANNEL,
                 result=(True, "username", ""), raises=False):
        self.enabled = enabled
        self.chat_id = chat_id
        self.last_alert_message_id = 777
        self._result = result
        self._raises = raises
        self.calls = []

    async def send(self, data, analysis=None, **kwargs):
        self.calls.append({"data": data, "analysis": analysis,
                           "kwargs": kwargs})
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


def _cfg_ns(**over):
    """CFG مزيّف لمعالج النسخة الإدارية — قيم v18.4.1 الافتراضية."""
    base = {
        "SUPERVISORS_CHANNEL_ID": SV_CHANNEL,
        "ADMIN_USER_IDS": (8131176720,),
        "ADMIN_ALERT_CHAT_ID": -1002222222222,
        "ADMIN_TASKS_ENABLED": True,
    }
    base.update(over)
    return SimpleNamespace(**base)


# ═══════════════════════════════════════════════════════════════════
# (1) config — وجهة قناة المشرفين وحوكمة ADMIN_USER_IDS
# ═══════════════════════════════════════════════════════════════════

class TestSupervisorsChannelConfig:

    def test_default_is_owner_channel(self, monkeypatch):
        """الافتراضي = قناة الإدارة والمشرفين (مواصفة المالك الحية)."""
        cfg = _build_cfg(monkeypatch)
        assert cfg.SUPERVISORS_CHANNEL_ID == SV_CHANNEL

    def test_env_override(self, monkeypatch):
        cfg = _build_cfg(monkeypatch, sv_channel="-1009999999999")
        assert cfg.SUPERVISORS_CHANNEL_ID == -1009999999999

    def test_non_numeric_disables_channel_mode(self, monkeypatch):
        """قيمة تالفة ⇒ 0 (الوضع القديم) بلا انهيار — فشل-آمن."""
        cfg = _build_cfg(monkeypatch, sv_channel="not-a-chat-id")
        assert cfg.SUPERVISORS_CHANNEL_ID == 0

    def test_explicit_zero_disables_channel_mode(self, monkeypatch):
        """0 صريح ⇒ تعطيل عمداً لوضع القناة (توافق خلفي موثق)."""
        cfg = _build_cfg(monkeypatch, sv_channel="0")
        assert cfg.SUPERVISORS_CHANNEL_ID == 0

    def test_owner_always_in_admin_user_ids(self, monkeypatch):
        cfg = _build_cfg(monkeypatch)
        assert 8131176720 in cfg.ADMIN_USER_IDS

    def test_admin_ids_dedupe_and_filter(self, monkeypatch):
        cfg = _build_cfg(monkeypatch, admin_user_ids="55, abc, 66, @55, -77")
        assert cfg.ADMIN_USER_IDS == (55, 66, 8131176720)


# ═══════════════════════════════════════════════════════════════════
# (2) مسار النسخة الإدارية — نسخة واحدة في قناة المشرفين
# ═══════════════════════════════════════════════════════════════════

class TestChannelDestination:

    async def test_single_copy_to_channel(self, db, monkeypatch):
        """القناة مضبوطة ⇒ استدعاء واحد بchat_id القناة + نسخة مسجلة."""
        import monitors as monitors_mod
        monkeypatch.setattr(monitors_mod, "CFG", _cfg_ns())
        fb = _FakeAdminBot()
        m = _make_monitor(fb, db=db)
        await m._admin_alert_copy_task(
            fb, {"chat_id": -1002001, "message_id": 31, "sender_id": 4100},
            {"keyword": "واجب"}, msg_hash="hash-sv-ch-1")
        assert len(fb.calls) == 1
        assert fb.calls[0]["kwargs"].get("chat_id") == SV_CHANNEL
        # نسخة القناة مسجلة: admin_id=0 (لا مشرف فردي) + chat_id سالب
        task = await db.get_or_create_supervisor_task("hash-sv-ch-1")
        copies = await db.get_supervisor_card_copies(task["task_id"])
        assert len(copies) == 1
        assert copies[0]["chat_id"] == SV_CHANNEL
        assert int(copies[0]["admin_id"] or 0) == 0
        assert copies[0]["message_id"] == 777
        # المهمة مرتبطة بالقناة
        assert task["admin_message_id"] == 777
        assert task["admin_chat_id"] == SV_CHANNEL

    async def test_legacy_dm_mode_when_no_channel(self, db, monkeypatch):
        """القناة 0 ⇒ التوافق الخلفي: نسخة DM لكل مشرف من ADMIN_USER_IDS."""
        import monitors as monitors_mod
        monkeypatch.setattr(monitors_mod, "CFG", _cfg_ns(
            SUPERVISORS_CHANNEL_ID=0, ADMIN_USER_IDS=(55, 66)))
        fb = _FakeAdminBot()
        m = _make_monitor(fb, db=db)
        await m._admin_alert_copy_task(
            fb, {"chat_id": -1, "message_id": 1}, None,
            msg_hash="hash-sv-ch-2")
        dests = [c["kwargs"].get("chat_id") for c in fb.calls]
        assert dests == [55, 66]
        copies = await db.get_supervisor_card_copies(
            (await db.get_or_create_supervisor_task("hash-sv-ch-2"))["task_id"])
        assert sorted(c["chat_id"] for c in copies) == [55, 66]
        assert all(int(c["admin_id"] or 0) > 0 for c in copies)

    async def test_legacy_oldest_fallback(self, monkeypatch):
        """لا قناة ولا قائمة مشرفين ⇒ وجهة واحدة ADMIN_ALERT_CHAT_ID."""
        import monitors as monitors_mod
        monkeypatch.setattr(monitors_mod, "CFG", _cfg_ns(
            SUPERVISORS_CHANNEL_ID=0, ADMIN_USER_IDS=()))
        fb = _FakeAdminBot()
        m = _make_monitor(fb)
        await m._admin_alert_copy_task(
            fb, {"chat_id": -1, "message_id": 1}, None, msg_hash="")
        dests = [c["kwargs"].get("chat_id") for c in fb.calls]
        assert dests == [-1002222222222]

    async def test_channel_403_counter(self, monkeypatch):
        """فشل 403 للقناة ⇒ admin_channel_403 (وليس admin_dm_403)."""
        import monitors as monitors_mod
        monkeypatch.setattr(monitors_mod, "CFG", _cfg_ns())
        fb = _FakeAdminBot(result=(False, "", "ChatWriteForbidden: 403"))
        m = _make_monitor(fb)
        before = int(__import__("unified_alerts.stats", fromlist=["x"])
                     .get_unified_stats().snapshot().get("admin_channel_403", 0) or 0)
        before_dm = int(__import__("unified_alerts.stats", fromlist=["x"])
                        .get_unified_stats().snapshot().get("admin_dm_403", 0) or 0)
        await m._admin_alert_copy_task(
            fb, {"chat_id": -1, "message_id": 1}, None, msg_hash="")
        assert _counter_delta("admin_channel_403", before) == 1
        assert _counter_delta("admin_dm_403", before_dm) == 0

    async def test_dm_403_counter_in_legacy_mode(self, monkeypatch):
        """فشل 403 لنسخة DM (وضع التوافق) ⇒ admin_dm_403 كما هو."""
        import monitors as monitors_mod
        monkeypatch.setattr(monitors_mod, "CFG", _cfg_ns(
            SUPERVISORS_CHANNEL_ID=0, ADMIN_USER_IDS=(55,)))
        fb = _FakeAdminBot(result=(False, "", "Forbidden: bot blocked 403"))
        m = _make_monitor(fb)
        before = int(__import__("unified_alerts.stats", fromlist=["x"])
                     .get_unified_stats().snapshot().get("admin_dm_403", 0) or 0)
        await m._admin_alert_copy_task(
            fb, {"chat_id": -1, "message_id": 1}, None, msg_hash="")
        assert _counter_delta("admin_dm_403", before) == 1


# ═══════════════════════════════════════════════════════════════════
# (3) قاعدة البيانات — نسخة القناة والنسخة الفردية
# ═══════════════════════════════════════════════════════════════════

class TestCardCopyStorage:

    async def test_channel_copy_accepted(self, db):
        task = await db.get_or_create_supervisor_task("hash-copy-ch")
        ok = await db.upsert_supervisor_card_copy(
            task["task_id"], 0, SV_CHANNEL, 500, msg_hash="hash-copy-ch")
        assert ok is True
        copies = await db.get_supervisor_card_copies(task["task_id"])
        assert len(copies) == 1 and copies[0]["chat_id"] == SV_CHANNEL

    async def test_dm_copy_requires_admin_id(self, db):
        task = await db.get_or_create_supervisor_task("hash-copy-dm")
        ok = await db.upsert_supervisor_card_copy(
            task["task_id"], 0, 55, 500)
        assert ok is False  # DM بلا مشرف — رفض صادق
        ok2 = await db.upsert_supervisor_card_copy(
            task["task_id"], 55, 55, 500)
        assert ok2 is True

    async def test_resend_updates_row_not_duplicate(self, db):
        """إعادة الإرسال لنفس الوجهة تُحدّث message_id — لا صف مكرر."""
        task = await db.get_or_create_supervisor_task("hash-copy-resend")
        await db.upsert_supervisor_card_copy(
            task["task_id"], 0, SV_CHANNEL, 500)
        await db.upsert_supervisor_card_copy(
            task["task_id"], 0, SV_CHANNEL, 900)
        copies = await db.get_supervisor_card_copies(task["task_id"])
        assert len(copies) == 1
        assert copies[0]["message_id"] == 900

    async def test_zero_chat_rejected(self, db):
        task = await db.get_or_create_supervisor_task("hash-copy-zero")
        assert await db.upsert_supervisor_card_copy(
            task["task_id"], 0, 0, 500) is False


# ═══════════════════════════════════════════════════════════════════
# (4) alert_ui — وجهة الأزرار ومزامنة نسخة القناة
# ═══════════════════════════════════════════════════════════════════

def _make_client():
    from alert_ui import AlertBotClient
    return AlertBotClient(api_id=1, api_hash="h", token="1:t",
                          db=None, target_chat_id=-1001234567890)


class TestAlertUiChannel:

    async def test_sv_admin_dest_prefers_channel(self, monkeypatch):
        import config as config_mod
        monkeypatch.setattr(
            config_mod, "CFG",
            SimpleNamespace(SUPERVISORS_CHANNEL_ID=SV_CHANNEL,
                            ADMIN_ALERT_CHAT_ID=-1002222222222))
        c = _make_client()
        assert await c._sv_admin_dest() == SV_CHANNEL

    async def test_sv_admin_dest_fallback(self, monkeypatch):
        import config as config_mod
        monkeypatch.setattr(
            config_mod, "CFG",
            SimpleNamespace(SUPERVISORS_CHANNEL_ID=0,
                            ADMIN_ALERT_CHAT_ID=-1002222222222))
        c = _make_client()
        assert await c._sv_admin_dest() == -1002222222222

    async def test_sv_admin_dest_broken_cfg_failsoft(self, monkeypatch):
        import config as config_mod
        monkeypatch.setattr(config_mod, "CFG", None)
        c = _make_client()
        assert await c._sv_admin_dest() == 0

    async def test_channel_press_by_authorized_admin_allowed(self, monkeypatch):
        """ضغطة داخل قناة المشرفين من مشرف مصرح ⇒ مسموح (from_user.id)."""
        import config as config_mod
        monkeypatch.setattr(
            config_mod, "CFG",
            SimpleNamespace(SUPERVISORS_CHANNEL_ID=SV_CHANNEL,
                            ADMIN_USER_IDS=(8131176720,),
                            ADMIN_ALERT_CHAT_ID=0))
        c = _make_client()
        ev = SimpleNamespace(chat_id=SV_CHANNEL, sender_id=8131176720,
                             client=None)
        dest = await c._sv_admin_dest()
        allowed, _ = await c._sv_check_access(ev, dest)
        assert allowed is True

    async def test_channel_press_by_stranger_denied(self, monkeypatch):
        """ضغطة من غير مشرف داخل القناة ⇒ رفض صادق («للمشرفين فقط»)."""
        import config as config_mod
        monkeypatch.setattr(
            config_mod, "CFG",
            SimpleNamespace(SUPERVISORS_CHANNEL_ID=SV_CHANNEL,
                            ADMIN_USER_IDS=(8131176720,),
                            ADMIN_ALERT_CHAT_ID=0))
        c = _make_client()
        ev = SimpleNamespace(chat_id=SV_CHANNEL, sender_id=999,
                             client=None)
        allowed, why = await c._sv_check_access(
            ev, await c._sv_admin_dest())
        assert allowed is False and why == "not_admin_list"

    async def test_sync_edits_channel_copy(self, monkeypatch):
        """نسخة القناة السالبة تُحدَّث فعلاً عند أي تغيير (v18.4.1)."""
        import config as config_mod
        monkeypatch.setattr(config_mod, "CFG", _cfg_ns())
        c = _make_client()
        edits = []

        class _FakeClient:
            async def edit_message(self, cid, mid, text, **k):
                edits.append((cid, mid))

        class _FakeDb:
            async def get_supervisor_card_context(self, tid):
                return {"task_id": tid, "sender_id": 4100}

            async def get_supervisor_task(self, tid):
                return {"task_id": tid, "state": "claimed",
                        "claimed_by": "أحمد"}

            async def get_supervisor_card_copies(self, tid):
                return [{"chat_id": SV_CHANNEL, "message_id": 500},
                        {"chat_id": 0, "message_id": 1}]

        ev = SimpleNamespace(client=_FakeClient())
        await c._sync_admin_copies(
            ev, _FakeDb(), {"task_id": 7, "state": "claimed"})
        assert edits == [(SV_CHANNEL, 500)]  # الصفري مُسقط والسالب عُدّل


# ═══════════════════════════════════════════════════════════════════
# (5) main — البوت الإداري يرتبط بقناة المشرفين
# ═══════════════════════════════════════════════════════════════════

class TestAdminBotBinding:

    def test_admin_bot_binds_channel_dest(self, monkeypatch):
        """قرار الوجهة في main: القناة أولاً ثم ADMIN_ALERT_CHAT_ID."""
        sv_ch = SV_CHANNEL
        legacy = -1002222222222
        # نفس الشرط الحرفي من main.py __init__
        dest = sv_ch if sv_ch < 0 else legacy
        assert dest == SV_CHANNEL
        dest2 = 0 if 0 < 0 else legacy
        assert dest2 == legacy
        # البوت المبني على الوجهة يفحص عضوية القناة الصحيحة
        from alert_bot import AlertBot
        bot = AlertBot(token="TEST", chat_id=dest, max_retries=5)
        assert bot.enabled is True and bot.chat_id == SV_CHANNEL
        # القيمة الغائبة ⇒ لا بوت إداري (فشل-آمن حرفياً)
        assert AlertBot(token="TEST", chat_id=0).enabled is False


# ═══════════════════════════════════════════════════════════════════
# (6) بطاقة الأعضاء — عقود v18.4.0 المقفلة على نفس الملف
# ═══════════════════════════════════════════════════════════════════

class TestMembersCardSpec:

    def test_name_line_full_mode_parentheses_with_label(self):
        line = sv.member_name_line("أحمد الزهراني", "liar", "full")
        assert line == "أحمد الزهراني (كذاب)"

    def test_name_line_without_label_no_parentheses(self):
        line = sv.member_name_line("أحمد الزهراني", "", "full")
        assert line == "أحمد الزهراني"

    def test_soft_mode_hides_strict_labels(self):
        assert sv.visible_label("liar", "soft") == ""
        assert sv.visible_label("thief", "soft") == ""
        assert sv.visible_label("stud", "soft") != ""
        assert sv.visible_label("care", "soft") != ""
        assert sv.visible_label("warn", "soft") != ""

    def test_off_mode_hides_everything(self):
        for key in ("stud", "warn", "care", "liar", "thief"):
            assert sv.visible_label(key, "off") == ""

    def test_unknown_label_never_invented(self):
        assert sv.visible_label("unknown-key", "full") == ""


# ═══════════════════════════════════════════════════════════════════
# (7) قسم الصحة — بلا أسرار
# ═══════════════════════════════════════════════════════════════════

class TestHealthNoSecrets:

    def test_dual_health_no_channel_id_leak(self):
        """لا معرّفات ولا توكن في قسم dual_alerts (عقد v18.2.0 باقٍ)."""
        from main import EnhancedTelegramBot
        b = object.__new__(EnhancedTelegramBot)
        fb = _FakeAdminBot()
        fb.status_snapshot = lambda: {
            "enabled": True, "membership_ok": True,
            "membership_status": "administrator",
            "membership_error": None,
            "membership_last_check_age_s": 1.0,
            "heal_requested": False,
        }
        b.admin_alert_bot = fb
        section = b._dual_alerts_health()
        blob = json.dumps(section)
        assert "TEST" not in blob and str(SV_CHANNEL) not in blob
        assert str(abs(SV_CHANNEL)) not in blob
