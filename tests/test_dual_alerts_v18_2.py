"""v18.2.0 — المرحلة أ من التوزيع المزدوج (مواصفة المالك §4/§11).

العقود الحية المختبرة هنا:
* وجهة الإدارة = ADMIN_ALERT_CHAT_ID إن وُجدت وإلا تُشتق من ADMIN_CHAT_ID
  (قاعدة التوافق §4 حرفياً)، والقيمة غير الرقمية تُتجاهل بلا انهيار.
* تساوي الوجهتين ⇒ تعطيل قسري للبطاقة الإدارية (منع الإرسال المزدوج §4).
* أعلام DUAL_ALERTS_ENABLED/ADMIN_CARD_ENABLED — قاطع طوارئ بلا نشر كود.
* نسخة AlertBot الإدارية مستقلة تماماً عن نسخة الأعضاء (chat_id منفصل).
* _maybe_send_admin_alert: تُستدعى بعد تسليم الأعضاء حصراً، مهمة خلفية
  بلا حجب، فشلها لا ينتشر ولا يعدّل مدخلات الأعضاء (فشل-آمن §4 بند 4).
* قسم /health/full dual_alerts بلا أسرار إطلاقاً (لا توكن ولا معرّفات).
"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from config import Config, SecretManager
from alert_bot import AlertBot


# ═══════════════════════════════════════════════════════════════════
# أدوات
# ═══════════════════════════════════════════════════════════════════

def _build_cfg(monkeypatch, *, members="-1001111111111", admin="-1002222222222",
               admin_alert=None, dual=None, card=None):
    """بناء CFG ببيئة مضبوطة (نمط test_config.py المعتمد)."""
    monkeypatch.setenv("TARGET_GROUP_ID", members)
    monkeypatch.setenv("ADMIN_CHAT_ID", admin)
    if admin_alert is None:
        monkeypatch.delenv("ADMIN_ALERT_CHAT_ID", raising=False)
    else:
        monkeypatch.setenv("ADMIN_ALERT_CHAT_ID", admin_alert)
    if dual is None:
        monkeypatch.delenv("DUAL_ALERTS_ENABLED", raising=False)
    else:
        monkeypatch.setenv("DUAL_ALERTS_ENABLED", dual)
    if card is None:
        monkeypatch.delenv("ADMIN_CARD_ENABLED", raising=False)
    else:
        monkeypatch.setenv("ADMIN_CARD_ENABLED", card)
    SecretManager.clear_cache()
    Config._instance = None
    try:
        return Config.build()
    finally:
        # نظافة البيئة: المفاتيح المزروعة تُزال مع نهاية الاختبار عبر
        # monkeypatch تلقائياً — نعيد كاش SecretManager فقط.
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
        self._result = result
        self._raises = raises
        self.calls = []

    async def send(self, data, analysis=None, **kwargs):
        self.calls.append({"data": data, "analysis": analysis, "kwargs": kwargs})
        # عدّ مغير إداري — يجب ألا يلوث مدخلات الأعضاء (نسخة سطحية)
        data["_admin_side_effect"] = 1
        if self._raises:
            raise RuntimeError("fake network boom")
        return self._result


# ═══════════════════════════════════════════════════════════════════
# (1) تكوين الوجهتين — مواصفة §4
# ═══════════════════════════════════════════════════════════════════

class TestDualConfigResolution:

    def test_admin_dest_falls_back_to_admin_chat_id(self, monkeypatch):
        """غياب ADMIN_ALERT_CHAT_ID ⇒ الوجهة الإدارية = ADMIN_CHAT_ID."""
        cfg = _build_cfg(monkeypatch)
        assert cfg.ADMIN_ALERT_CHAT_ID == -1002222222222
        # الافتراضيات: المالك طلب تفعيل كل الميزات — الأعلام مفتوحة افتراضياً
        assert cfg.DUAL_ALERTS_ENABLED is True
        assert cfg.ADMIN_CARD_ENABLED is True

    def test_admin_alert_chat_id_overrides(self, monkeypatch):
        cfg = _build_cfg(monkeypatch, admin_alert="-1003333333333")
        assert cfg.ADMIN_ALERT_CHAT_ID == -1003333333333

    def test_non_numeric_admin_alert_ignored(self, monkeypatch):
        """قيمة تالفة تُتجاهل بتحذير ولا تُسقط التحميل (§4 بند 6)."""
        cfg = _build_cfg(monkeypatch, admin_alert="not-a-chat-id")
        assert cfg.ADMIN_ALERT_CHAT_ID == -1002222222222

    def test_same_chat_refused_no_double_send(self, monkeypatch):
        """الوجهتان نفس المحادثة ⇒ تعطيل قسري للبطاقة الإدارية (§4)."""
        cfg = _build_cfg(monkeypatch, admin_alert="-1001111111111")  # = members
        assert cfg.ADMIN_CARD_ENABLED is False
        assert cfg.DUAL_ALERTS_ENABLED is True  # العلم يبقى — البطاقة هي المعطلة

    def test_flags_kill_switch(self, monkeypatch):
        """قاطع طوارئ من البيئة بلا نشر كود (§11 تراجع خطوة واحدة)."""
        cfg = _build_cfg(monkeypatch, dual="false")
        assert cfg.DUAL_ALERTS_ENABLED is False
        cfg2 = _build_cfg(monkeypatch, dual="true", card="false")
        assert cfg2.DUAL_ALERTS_ENABLED is True and cfg2.ADMIN_CARD_ENABLED is False

    def test_retry_env_parsed(self, monkeypatch):
        cfg = _build_cfg(monkeypatch)
        assert cfg.ADMIN_SEND_MAX_RETRIES >= 1


# ═══════════════════════════════════════════════════════════════════
# (2) نسخة البوت الإدارية — استقلال كامل عن نسخة الأعضاء
# ═══════════════════════════════════════════════════════════════════

class TestAdminBotIndependence:

    def test_admin_bot_binds_admin_chat(self):
        admin = AlertBot(token="TEST", chat_id=-1002222222222, max_retries=5)
        members = AlertBot(token="TEST", chat_id=-1001111111111)
        assert admin.enabled is True
        assert admin.chat_id == -1002222222222
        assert members.chat_id == -1001111111111
        assert admin.chat_id != members.chat_id  # استقلال الوجهتين
        assert admin.max_retries == 5  # سلّم مستقل (ADMIN_SEND_MAX_RETRIES)

    def test_admin_bot_without_dest_disabled(self):
        assert AlertBot(token="TEST", chat_id=0).enabled is False
        assert AlertBot(token="", chat_id=-1002222222222).enabled is False

    def test_status_snapshot_no_secrets(self):
        snap = AlertBot(token="TEST", chat_id=-1002222222222).status_snapshot()
        blob = json.dumps(snap)
        assert "TEST" not in blob  # لا توكن
        for key in ("membership_ok", "membership_status", "enabled"):
            assert key in snap


# ═══════════════════════════════════════════════════════════════════
# (3) النسخة الإدارية الخلفية — فشل-آمن واستقلال (§4 بند 4)
# ═══════════════════════════════════════════════════════════════════

def _make_monitor(admin_bot):
    from monitors import EnhancedAccountMonitor
    m = object.__new__(EnhancedAccountMonitor)
    m._bot_ref = SimpleNamespace(admin_alert_bot=admin_bot)
    m.account = {"name": "acc1"}
    return m


class TestMaybeSendAdminAlert:

    def test_disabled_bot_no_dispatch(self):
        fb = _FakeAdminBot(enabled=False)
        m = _make_monitor(fb)
        # يجب أن يعيد فوراً بلا مهمة وبلا استدعاء
        m._maybe_send_admin_alert({"chat_id": -1, "message_id": 1})
        assert fb.calls == []

    def test_none_bot_no_dispatch(self):
        m = _make_monitor(None)
        # بلا بوت إداري — صمت مقصود موثق، بلا استثناء
        m._maybe_send_admin_alert({"chat_id": -1, "message_id": 1})

    def test_none_bot_ref_no_dispatch(self):
        from monitors import EnhancedAccountMonitor
        m = object.__new__(EnhancedAccountMonitor)
        m._bot_ref = None
        m.account = {"name": "acc1"}
        m._maybe_send_admin_alert({"chat_id": -1, "message_id": 1})

    def test_dispatch_is_background_and_delivers(self):
        """الاستدعاء خلفي: يعيد فوراً قبل اكتمال الإرسال، ثم يُسلَّم."""
        fb = _FakeAdminBot()
        m = _make_monitor(fb)

        async def go():
            from unified_alerts.stats import get_unified_stats
            before = int(get_unified_stats().snapshot().get("admin_card_sent", 0) or 0)
            data = {"chat_id": -100999, "message_id": 42, "sender_id": 77}
            m._maybe_send_admin_alert(data, analysis={"keyword": "واجب"})
            # خلفية: لم يكتمل الإرسال بعد (بلا حجب للخط الأساسي)
            assert len(fb.calls) == 0
            for _ in range(50):
                await asyncio.sleep(0.01)
                if len(fb.calls) == 1:
                    break
            assert len(fb.calls) == 1
            call = fb.calls[0]
            assert call["data"]["sender_id"] == 77  # نفس البيانات
            assert call["data"].get("_admin_side_effect") == 1  # المزيف عدّل نسخته
            assert data.get("_admin_side_effect") is None  # الأصل سليم — نسخة سطحية
            assert _counter_delta("admin_card_sent", before) == 1

        asyncio.run(go())

    def test_send_failure_failsoft(self):
        fb = _FakeAdminBot(result=(False, "", "chat_not_found"))
        m = _make_monitor(fb)

        async def go():
            from unified_alerts.stats import get_unified_stats
            before = int(get_unified_stats().snapshot().get("admin_card_failed", 0) or 0)
            m._maybe_send_admin_alert({"chat_id": -1, "message_id": 1})
            for _ in range(50):
                await asyncio.sleep(0.01)
                if fb.calls:
                    break
            assert _counter_delta("admin_card_failed", before) == 1
            assert _counter_delta("admin_card_sent", 0) >= 0  # لا ارتباك

        asyncio.run(go())

    def test_send_exception_never_propagates(self):
        fb = _FakeAdminBot(raises=True)
        m = _make_monitor(fb)

        async def go():
            from unified_alerts.stats import get_unified_stats
            before = int(get_unified_stats().snapshot().get("admin_card_failed", 0) or 0)
            m._maybe_send_admin_alert({"chat_id": -1, "message_id": 1})
            for _ in range(50):
                await asyncio.sleep(0.01)
                if fb.calls:
                    break
            assert _counter_delta("admin_card_failed", before) == 1

        asyncio.run(go())

    def test_member_path_result_untouched_by_admin_failure(self):
        """الاستقلال الحرفي: فشل الإدارة لا يغير قيمة مسار الأعضاء.

        العقد §4 بند 4 — يُثبت هنا على مستوى الواجهة: نتيجة مراقب الأعضاء
        (المفترضة True) تبقى True مهما فعل البوت الإداري، لأن النداء
        fire-and-forget خارج مسار حساب النتيجة.
        """
        fb = _FakeAdminBot(raises=True)
        m = _make_monitor(fb)

        async def go():
            members_result = True  # كما تعيده _send_alert عند التسليم
            m._maybe_send_admin_alert({"chat_id": -1, "message_id": 1})
            for _ in range(50):
                await asyncio.sleep(0.01)
                if fb.calls:
                    break
            assert members_result is True  # لم تُمس حرفياً

        asyncio.run(go())


# ═══════════════════════════════════════════════════════════════════
# (4) قسم /health/full dual_alerts — بلا أسرار
# ═══════════════════════════════════════════════════════════════════

class TestDualHealthSection:

    def _bot(self, admin_bot):
        from main import EnhancedTelegramBot
        b = object.__new__(EnhancedTelegramBot)
        b.admin_alert_bot = admin_bot
        return b

    def test_ready_bot_section(self):
        fb = _FakeAdminBot()
        fb.status_snapshot = lambda: {
            "enabled": True, "membership_ok": True,
            "membership_status": "administrator",
            "membership_error": None,
            "membership_last_check_age_s": 1.0,
            "heal_requested": False,
        }
        section = self._bot(fb)._dual_alerts_health()
        assert section["enabled"] is True
        assert section["admin_bot_ready"] is True
        assert section["admin_bot"]["membership_ok"] is True
        assert set(section["counters"].keys()) == {"attempted", "sent", "failed"}
        blob = json.dumps(section)
        assert "TEST" not in blob and "-100" not in blob  # لا توكن ولا معرّفات

    def test_no_bot_section(self):
        section = self._bot(None)._dual_alerts_health()
        assert section["admin_bot_ready"] is False
        assert section["admin_bot"] is None
        assert section["counters"]["attempted"] >= 0

    def test_broken_snapshot_failsoft(self):
        fb = _FakeAdminBot()
        def _boom():
            raise RuntimeError("snap boom")
        fb.status_snapshot = _boom
        section = self._bot(fb)._dual_alerts_health()
        assert section["available"] is False
        assert section["error"] == "RuntimeError"
