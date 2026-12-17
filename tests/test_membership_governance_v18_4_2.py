"""
v18.4.2 — قرار المالك الحي (2026-12-17): «أي عضو في قناة المشرفين يعتبر
مشرفاً مصرحاً له بكل الميزات» + «التنبيه في قناة المشرفين ببطاقة المشرفين
لا بطاقة الأعضاء».

العقود المختبرة هنا:
* alert_ui._sv_check_access: الضاغط خارج ADMIN_USER_IDS لكنه عضو فعلي في
  قناة المشرفين (has_left=False وis_banned=False) ⇒ مصرح بكل الميزات.
  غادر/محظور/فشل فحص العضوية ⇒ رفض صادق (فشل-مغلق — لا ثقة صامتة).
  عضو القائمة يبقى تصريحاً فورياً بلا شبكة (وحتى بلا عميل فحص).
* monitors: القالب الغني لا يهبط صامتاً إلى legacy — عند غياب المهمة أو
  فشل السياق يُبنى القالب من صف alerts مباشرة (get_alert_row_basic —
  بيانات موثقة حصراً)، مع فك هروب alert_text (لا هروب مزدوج)، ورمز فضاء
  منفصل (10M+alerts.id) بلا تصادم مع أرقام supervisor_tasks، وتحذير
  legacy ظاهر عند الاستحالة الكاملة.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from config import SecretManager
import supervisor_card as sv

SV_CHANNEL = -1005786934817  # Telegram_BR7 | الإدارة والمشرفين


# ═══════════════════════════════════════════════════════════════════
# أدوات — نفس نمط test_supervisors_channel_v18_4_1.py المعتمد
# ═══════════════════════════════════════════════════════════════════
def _make_client():
    from alert_ui import AlertBotClient
    return AlertBotClient(api_id=1, api_hash="h", token="1:t",
                          db=None, target_chat_id=-1001234567890)


class _FakeClient:
    """عميل تيليجرام وهمي — يتحكم في نتيجة فحص العضوية."""

    def __init__(self, *, member: bool = True,
                 banned: bool = False, raise_err: bool = False):
        self._member = member
        self._banned = banned
        self._raise = raise_err
        self.calls = 0

    async def get_permissions(self, dest, sender_id):
        self.calls += 1
        if self._raise:
            raise RuntimeError("network_down")
        return SimpleNamespace(
            has_left=not self._member,
            is_banned=self._banned,
            is_admin=False, is_creator=False,
        )


class _FakeEvent:
    def __init__(self, client, chat_id=SV_CHANNEL, sender_id=999):
        self.chat_id = chat_id
        self.sender_id = sender_id
        self.client = client


# ═══════════════════════════════════════════════════════════════════
# الحوكمة — عضوية قناة المشرفين (قرار المالك v18.4.2)
# ═══════════════════════════════════════════════════════════════════
class TestMembershipGovernance:

    def _cfg(self, monkeypatch):
        import config as config_mod
        monkeypatch.setattr(
            config_mod, "CFG",
            SimpleNamespace(SUPERVISORS_CHANNEL_ID=SV_CHANNEL,
                            ADMIN_USER_IDS=(8131176720,),
                            ADMIN_ALERT_CHAT_ID=0))

    async def test_member_outside_list_allowed(self, monkeypatch):
        """العضو الفعلي خارج القائمة ⇒ مصرح بكل الميزات (قرار المالك)."""
        self._cfg(monkeypatch)
        c = _make_client()
        cl = _FakeClient(member=True)
        allowed, why = await c._sv_check_access(
            _FakeEvent(cl, sender_id=999), SV_CHANNEL)
        assert allowed is True and why == "channel_member"
        assert cl.calls == 1

    async def test_left_user_denied(self, monkeypatch):
        """الغادر من القناة ⇒ رفض صادق."""
        self._cfg(monkeypatch)
        c = _make_client()
        cl = _FakeClient(member=False)
        allowed, why = await c._sv_check_access(
            _FakeEvent(cl, sender_id=999), SV_CHANNEL)
        assert allowed is False and why == "not_admin_list"

    async def test_banned_user_denied(self, monkeypatch):
        """المحظور من القناة ⇒ رفض صادق."""
        self._cfg(monkeypatch)
        c = _make_client()
        cl = _FakeClient(member=True, banned=True)
        allowed, _ = await c._sv_check_access(
            _FakeEvent(cl, sender_id=999), SV_CHANNEL)
        assert allowed is False

    async def test_membership_api_failure_denied(self, monkeypatch):
        """تعذر فحص العضوية + خارج القائمة ⇒ رفض (فشل-مغلق — لا ثقة صامتة)."""
        self._cfg(monkeypatch)
        c = _make_client()
        cl = _FakeClient(raise_err=True)
        allowed, _ = await c._sv_check_access(
            _FakeEvent(cl, sender_id=999), SV_CHANNEL)
        assert allowed is False

    async def test_list_member_instant_no_network(self, monkeypatch):
        """عضو القائمة ⇒ تصريح فوري بلا أي فحص شبكة (client=None)."""
        self._cfg(monkeypatch)
        c = _make_client()
        ev = _FakeEvent(None, sender_id=8131176720)
        allowed, _ = await c._sv_check_access(ev, SV_CHANNEL)
        assert allowed is True

    async def test_no_client_fail_closed(self, monkeypatch):
        """بلا عميل فحص + خارج القائمة ⇒ رفض (سلوك v18.4.1 المحفوظ)."""
        self._cfg(monkeypatch)
        c = _make_client()
        allowed, why = await c._sv_check_access(
            _FakeEvent(None, sender_id=999), SV_CHANNEL)
        assert allowed is False and why == "not_admin_list"

    async def test_wrong_chat_denied_before_anything(self, monkeypatch):
        """ضغطة من محادثة أخرى ⇒ رفض عام قبل أي فحص (حارس المحادثة)."""
        self._cfg(monkeypatch)
        c = _make_client()
        cl = _FakeClient(member=True)
        allowed, why = await c._sv_check_access(
            _FakeEvent(cl, chat_id=-1009999999999), SV_CHANNEL)
        assert allowed is False and why == "wrong_chat"
        assert cl.calls == 0


# ═══════════════════════════════════════════════════════════════════
# القالب الغني لا يهبط صامتاً — بناء احتياطي من صف alerts
# ═══════════════════════════════════════════════════════════════════
class TestRichCardResilience:

    async def test_get_alert_row_basic(self, db):
        from database import AlertRecord
        await db.insert_alert_planned(AlertRecord(
            message_hash="h-422", chat_id=-100111, sender_id=77,
            account_name="Main", keyword="واجب", alert_text="ابغي واجب",
            timestamp=time.time(), sender_display="أحمد",
            sender_username="ahmad"))
        row = await db.get_alert_row_basic("h-422")
        assert row is not None
        assert row["sender_id"] == 77 and row["sender_display"] == "أحمد"
        assert await db.get_alert_row_basic("h-missing") is None

    def test_fallback_ctx_renders_rich_card_not_members_card(self):
        """سياق الاحتياطي ينتج بطاقة المشرفين الغنية (🛡 طلب #…) — لا بطاقة
        الأعضاء (وهذا عقد «ليست بنفس البطاقة» حرفياً)."""
        from supervisor_card import admin_card_html, request_code
        ctx = {
            "task_id": 10_000_000 + 42,
            "state": "new",
            "age_s": 12,
            "display": "أحمد الزهراني",
            "username": "ahmad",
            "sender_id": 123456,
            "keyword": "واجب",
            "confidence": 0.92,
            "account_name": "Main",
            "body_text": "ابغي حل واجب محاسبة وتسليمه",
        }
        html = admin_card_html(ctx)
        assert "🛡 طلب" in html
        assert "#0" in html or request_code(10_000_000 + 42) in html
        assert "أحمد الزهراني" in html
        assert "السمعة" in html or "حظر" in html  # صفوف الإدارة الحصرية
        # لا تشابه مع بطاقة الأعضاء (سطران فقط)
        assert len(html.splitlines()) > 4

    def test_fallback_code_space_no_collision_with_tasks(self):
        """فضاء رموز الاحتياطي لا يصادم مع أرقام supervisor_tasks الصغيرة."""
        assert sv.request_code(10_000_000 + 5) != sv.request_code(5)
        assert sv.request_code(10_000_000 + 1) != sv.request_code(1)

    def test_double_escape_prevented(self):
        """alert_text مخزّن مهرَّب (مخرج v17.4) — فك الهروب قبل القالب ⇒
        هروب واحد صحيح لا مزدوج."""
        from html import escape, unescape
        stored = escape("ابغي <حل> & واجب")  # كما يُخزَّن فعلاً
        raw = unescape(stored)
        html = sv.admin_card_html({"task_id": 10_000_000 + 7,
                                   "state": "new", "body_text": raw})
        assert "&lt;حل&gt;" in html           # هروب واحد
        assert "&amp;lt;" not in html          # لا هروب مزدوج

    async def test_admin_card_html_with_minimal_ctx(self):
        """قلب البطاقة الغنية يعمل بأقل سياق ممكن — «—» للناقص لا اختراع."""
        html = sv.admin_card_html({"task_id": 10_000_000 + 9,
                                   "state": "new", "age_s": 5})
        assert "🛡 طلب" in html and "قبل 5ث" in html
