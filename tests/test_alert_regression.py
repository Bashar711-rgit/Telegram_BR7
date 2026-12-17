"""Alert regression tests (engineering brief requirement #41).

🚨 THE CONTRACT: the user-facing alert output must be stable across
deploys. These tests pin the EXACT expected text/buttons produced by
the current code.

⚠️ v18.4.0 (2026) — GOLDEN UPDATED BY OWNER SPEC «بطاقة التنبيه
(2026-12-17)» — بطاقة الأعضاء سطران وزران (parse_mode=HTML):

    أحمد الزهراني (كذاب)            ← سطر الاسم (القوسان فقط عند وجود
                                      تصنيف مشرفين؛ بلا اسم → «مرسل غير محدد»)
    {النص الأصلي كما ورد حرفياً}    ← بلا أي ترويسة إيموجي أو تسمية أو معرف

ممنوع ظهور أي من: ترويسة اسم المرسل (👤 …)، «نص الرساله :»، «رابط الرساله :»
والرابط كنص ظاهر، معرف المرسل، أسماء قنوات التنبيهات (S_boot/B_Bot)،
«🏷 قاعدة:» — وأي ترويسة أخرى.

البيانات كلها تبقى داخلياً عاملة: المعرفات/الروابط تُبنى منها الأزرار،
وقاعدة البيانات (v17.3) تحفظ كل بيانات كل تنبيه.

    [ مراسلة ] [ عرض الرسالة ]     ← التخطيط المعتمد (v18.4.0)

سلّم زر «مراسلة» (v18.4.0): https://t.me/{username} عند يوزرنيم صالح نشط،
وإلا tg://openmessage?user_id بالمعرّف الحقيقي، وإلا زر callback الاحتياطي
— لا يُختلق رابط أبداً.

الأزرار (التخطيط المعتمد): Inline Keyboard صف واحد أسفل كل تنبيه مباشرة.
تُبنى حصراً عبر الدالة المركزية alert_bot.build_alert_buttons وترسل عبر
بوت التنبيهات (Bot API). حسابات المستخدمين لا ترسل أزراراً — _build_alert
يعيد buttons=None دائماً. النسخ بالضغط على نص الرسالة.
الزر الذي تنعدم بياناته يُحذف (لا روابط وهمية ولا أزرار معطلة).

If ANY of these tests fail, the alert format changed and the release
must be considered broken. Labels, order and URLs are all verified.
"""

import os
import sys
from pathlib import Path
from contact_target import strip_alert_direction_marks as _strip_rtl  # v17.8 RTL compat

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from config import CFG  # noqa: E402
from contact_target import escape_alert_body  # noqa: E402
from monitors import EnhancedAccountMonitor  # noqa: E402
from alert_bot import build_alert_html  # noqa: E402

import pytest  # noqa: E402


# ── GOLDEN OUTPUT (v18.4.0 — بطاقة الأعضاء: سطرا الاسم والجسم + الأزرار) ──
TEXT = "أبي مساعدة في واجب الاحصاء ضروري"
BODY_ESC = escape_alert_body(TEXT)
GOLDEN = {
    "S1_username_chat": {
        # v18.4: سطر الاسم ثم النص الأصلي حرفياً (سطران حصراً)
        "alert": "أحمد محمد\n" + BODY_ESC,
        # أزرار بوت التنبيهات: صف واحد بالتخطيط المعتمد v18.4.0 —
        # سلّم المراسلة يبدأ بـ t.me/{username}
        "bot_buttons": [
            {"text": "مراسلة", "url": "https://t.me/ahmed_99"},
            {"text": "عرض الرسالة", "url": "https://t.me/mygroup/123"},
        ],
    },
    "S2_private_chat": {
        "alert": "سارة\n" + BODY_ESC,
        "bot_buttons": [
            # بلا username: الدرجة الثانية من السلّم tg://openmessage
            {"text": "مراسلة", "url": "tg://openmessage?user_id=777000222"},
            {"text": "عرض الرسالة", "url": "https://t.me/c/1234567890/456"},
        ],
    },
    "S3_no_username_hash": {
        "alert": "خالد\n" + BODY_ESC,
        # بلا روابط → تُحذف أزرار التنقل بصدق (لا روابط وهمية)
        "bot_buttons": [
            {"text": "مراسلة", "url": "tg://openmessage?user_id=888000333"},
        ],
    },
    "S4_unknown_title": {
        "alert": "مستخدم\n" + BODY_ESC,
        "bot_buttons": [
            {"text": "مراسلة", "url": "https://t.me/user_x"},
            {"text": "عرض الرسالة", "url": "https://t.me/eng_group/789"},
        ],
    },
}


@pytest.fixture(scope="module")
def monitor():
    account = {
        "name": "GoldenAcc", "api_id": 12345, "api_hash": "h",
        "phone": "+90000000000", "session": "golden", "priority": 1,
    }
    return EnhancedAccountMonitor(account, db=None, flt=None)


def _buttons_row_of(built):
    return built["buttons"][0] if built["buttons"] else []


class TestAlertRegression:
    """EXPECTED_ALERT == ACTUAL_ALERT at 100% (brief #41).

    v10.9: القالب الموحد عبر alert_bot.build_alert_html. حسابات
    المستخدمين لا ترسل أزراراً (buttons=None) — الأزرار الأربعة من بوت
    التنبيهات.
    """

    @pytest.mark.asyncio
    async def test_s1_username_chat(self, monitor):
        sender = {"id": 555000111, "display": "أحمد محمد", "username": "ahmed_99", "access_hash": 7234567890123}
        # _send_alert يضيف id/message_id/username إلى chat_info —
        # الاختبار يحاكي نفس البنية الفعلية بعد الدمج.
        chat = {
            "group_link": "https://t.me/mygroup", "title": "مجموعة الطلاب", "msg_link": "https://t.me/mygroup/123",
            "id": -1001234567890, "message_id": 123, "username": "mygroup",
        }
        alert, buttons = monitor._build_alert(sender, chat, "واجب", TEXT, {"msg_hash": "abc123"})
        assert _strip_rtl(alert) == GOLDEN["S1_username_chat"]["alert"]
        # v11.6: أزرار حقيقية من الدالة المركزية — لكل المسارات
        assert buttons == [GOLDEN["S1_username_chat"]["bot_buttons"]]
        built = build_alert_html(
            {"sender_id": 555000111, "sender_username": "ahmed_99", "sender_display": "أحمد محمد", "text": TEXT,
             "chat_id": -1001234567890, "message_id": 123, "chat_username": "mygroup"},
            msg_link="https://t.me/mygroup/123", group_link="https://t.me/mygroup",
        )
        assert _buttons_row_of(built) == GOLDEN["S1_username_chat"]["bot_buttons"]

    @pytest.mark.asyncio
    async def test_s2_private_chat(self, monitor):
        sender = {"id": 777000222, "display": "سارة", "username": None, "access_hash": None}
        chat = {
            "group_link": "https://t.me/c/1234567890", "title": "مجموعة خاصة", "msg_link": "https://t.me/c/1234567890/456",
            "id": -1001234567890, "message_id": 456, "username": None,
        }
        alert, buttons = monitor._build_alert(sender, chat, "واجب", TEXT, {"msg_hash": "abc123"})
        assert _strip_rtl(alert) == GOLDEN["S2_private_chat"]["alert"]
        assert buttons == [GOLDEN["S2_private_chat"]["bot_buttons"]]
        built = build_alert_html(
            {"sender_id": 777000222, "sender_username": None, "sender_display": "سارة", "text": TEXT,
             "chat_id": -1001234567890, "message_id": 456, "chat_username": None},
            msg_link="https://t.me/c/1234567890/456", group_link="https://t.me/c/1234567890",
        )
        assert _buttons_row_of(built) == GOLDEN["S2_private_chat"]["bot_buttons"]

    @pytest.mark.asyncio
    async def test_s3_no_username_hash(self, monitor):
        sender = {"id": 888000333, "display": "خالد", "username": None, "access_hash": 9998877766655}
        chat = {"group_link": "#", "title": None, "msg_link": "#"}
        alert, buttons = monitor._build_alert(sender, chat, "واجب", TEXT, {"msg_hash": "abc123"})
        assert _strip_rtl(alert) == GOLDEN["S3_no_username_hash"]["alert"]
        # بلا روابط → زر «عرض الرسالة» يختفي بصدق ويبقى مراسلة فقط
        assert buttons == [GOLDEN["S3_no_username_hash"]["bot_buttons"]]
        # بلا chat_id/message_id في chat → لا رابط قروب → الزران يُحذفان بصدق
        built = build_alert_html(
            {"sender_id": 888000333, "sender_username": None, "sender_display": "خالد", "text": TEXT},
        )
        assert _buttons_row_of(built) == GOLDEN["S3_no_username_hash"]["bot_buttons"]

    @pytest.mark.asyncio
    async def test_s4_unknown_title(self, monitor):
        sender = {"id": 999000444, "display": "مستخدم", "username": "user_x", "access_hash": 111222333}
        chat = {
            "group_link": "https://t.me/eng_group", "title": "غير معروف", "msg_link": "https://t.me/eng_group/789",
            "id": -1009876543210, "message_id": 789, "username": "eng_group",
        }
        alert, buttons = monitor._build_alert(sender, chat, "واجب", TEXT, {"msg_hash": "abc123"})
        assert _strip_rtl(alert) == GOLDEN["S4_unknown_title"]["alert"]
        assert buttons == [GOLDEN["S4_unknown_title"]["bot_buttons"]]
        built = build_alert_html(
            {"sender_id": 999000444, "sender_username": "user_x", "sender_display": "مستخدم", "text": TEXT,
             "chat_id": -1009876543210, "message_id": 789, "chat_username": "eng_group"},
            msg_link="https://t.me/eng_group/789", group_link="https://t.me/eng_group",
        )
        assert _buttons_row_of(built) == GOLDEN["S4_unknown_title"]["bot_buttons"]

    @pytest.mark.asyncio
    async def test_sender_intel_does_not_leak_into_alert(self, monitor):
        """The enriched sender dict (extra keys) must render the SAME alert:
        the resolver feeds data through existing keys only."""
        sender_rich = {
            "id": 555000111, "display": "أحمد محمد", "username": "ahmed_99",
            "access_hash": 7234567890123,
            # extra keys that v9.9 internals may add — must be ignored by _build_alert
            "is_premium": True, "is_verified": True, "phone": "+966500000000",
        }
        chat = {
            "group_link": "https://t.me/mygroup", "title": "مجموعة الطلاب", "msg_link": "https://t.me/mygroup/123",
            "id": -1001234567890, "message_id": 123, "username": "mygroup",
        }
        alert, _ = monitor._build_alert(sender_rich, chat, "واجب", TEXT, {"msg_hash": "abc123"})
        assert _strip_rtl(alert) == GOLDEN["S1_username_chat"]["alert"]

    @pytest.mark.asyncio
    async def test_alerts_never_carry_buttons_from_user_accounts(self, monitor):
        """v10.9: حُذف Button.inline/Button.url (cnt_/copy_) من بناء
        التنبيه بالكامل — حسابات المستخدمين لا ترسل أزراراً مهما كانت
        المفاتيح (الأزرار حصراً من بوت التنبيهات عبر Bot API)."""
        old = getattr(CFG, "ALERT_BUTTONS_ENABLED", False)
        try:
            object.__setattr__(CFG, "ALERT_BUTTONS_ENABLED", True)
            sender = {"id": 555000111, "display": "أحمد محمد", "username": "ahmed_99", "access_hash": 7234567890123}
            chat = {
                "group_link": "https://t.me/mygroup", "title": "مجموعة الطلاب", "msg_link": "https://t.me/mygroup/123",
                "id": -1001234567890, "message_id": 123, "username": "mygroup",
            }
            alert, buttons = monitor._build_alert(
                sender, chat, "واجب", TEXT,
                {"msg_hash": "abc123", "rule_tag": "قاعدة"},
            )
            assert buttons == [GOLDEN["S1_username_chat"]["bot_buttons"]]
            assert "cnt_abc123" not in alert
            assert "copy_abc123" not in alert
            # v17.4: سطر «🏷 قاعدة:» حُذف من النص الظاهر نهائياً (أي تسمية ممنوعة)
            assert "🏷 قاعدة:" not in alert
            # v18.4: بطاقة الأعضاء سطرا الاسم والجسم حرفياً
            assert _strip_rtl(alert) == GOLDEN["S1_username_chat"]["alert"]
        finally:
            object.__setattr__(CFG, "ALERT_BUTTONS_ENABLED", old)

    @pytest.mark.asyncio
    async def test_bot_api_payload_shape(self, monitor):
        """حمولة Bot API: parse_mode=HTML + link_preview_options disabled
        + صف أزرار واحد [مراسلة][عرض الرسالة] بترتيب v18.4.0
        (طريقة الإرسال المطلوبة حرفياً)."""
        from alert_bot import AlertBot

        class _CaptureBot(AlertBot):
            def __init__(self):
                super().__init__(token="1:t", chat_id=int(CFG.TARGET_GROUP_ID))
                self.captured = None

            async def _post(self, method, payload):
                self.captured = (method, payload)
                # استجابة واقعية: كيان text_link عند موضع الاسم (offset الترويسة)
                from contact_target import SENDER_LABEL as _SL, utf16_len as _u16
                return 200, {"ok": True, "result": {"message_id": 11, "entities": [
                    {"text": "مراسلة", "url": "tg://openmessage?user_id=555000111"},  # v17.9
                ]}}

        bot = _CaptureBot()
        ok, method, reason = await bot.send(
            {"sender_id": 555000111, "sender_username": "ahmed_99", "sender_display": "أحمد محمد",
             "text": TEXT, "chat_id": -1001234567890, "message_id": 123, "chat_username": "mygroup"},
            msg_link="https://t.me/mygroup/123", group_link="https://t.me/mygroup",
        )
        assert ok is True and method == "username" and reason == ""
        m, payload = bot.captured
        assert m == "sendMessage"
        assert payload["chat_id"] == int(CFG.TARGET_GROUP_ID)
        assert payload["parse_mode"] == "HTML"
        assert payload["link_preview_options"] == {"is_disabled": True}
        kb = payload["reply_markup"]["inline_keyboard"]
        assert len(kb) == 1 and kb[0] == GOLDEN["S1_username_chat"]["bot_buttons"]

    @pytest.mark.asyncio
    async def test_bot_api_never_edits_minimal_template(self, monitor):
        """v17.4 (القالب الأدنى): بلا ترويسة اسم في القالب → فحص قابلية
        نقر الاسم أُلغي نهائياً — لا editMessageText إطلاقاً حتى مع استجابة
        بلا كيانات، ولا إعادة كتابة لنص نظيف (النقر كله في الزرين)."""
        from alert_bot import AlertBot

        class _DroppingBot(AlertBot):
            def __init__(self):
                super().__init__(token="1:t", chat_id=int(CFG.TARGET_GROUP_ID))
                self.methods = []

            async def _post(self, method, payload):
                self.methods.append((method, dict(payload)))
                # استجابة بدون أي كيانات — بلا مرساة اسم لا يهم الأمر
                return 200, {"ok": True, "result": {"message_id": 22, "entities": []}}

        bot = _DroppingBot()
        ok, method, reason = await bot.send(
            {"sender_id": 777000222, "sender_display": "سارة",
             "text": TEXT, "chat_id": -1001234567890, "message_id": 456},
            msg_link="https://t.me/c/1234567890/456", group_link="https://t.me/c/1234567890",
        )
        assert ok is True and reason == ""
        # القالب الأدنى: بلا مرساة اسم → method يبقى الحقيقي (زر tg://user مرفق)
        assert method == "mention_button"
        # لا editMessageText — التنبيه النظيف لا يُعاد كتابته أبداً
        methods = [m for m, _ in bot.methods]
        assert methods == ["sendMessage"]
        sent_payload = bot.methods[0][1]
        # بطاقة الأعضاء v18.4: سطر الاسم («سارة») ثم النص الأصلي حرفياً
        assert _strip_rtl(sent_payload["text"]) == "سارة\n" + escape_alert_body(TEXT)
        assert "نص الرساله :" not in sent_payload["text"]
        assert "👤" not in sent_payload["text"]
        assert "<blockquote>" not in sent_payload["text"]
        row = sent_payload["reply_markup"]["inline_keyboard"][0]
        # v18.4.0: [ مراسلة openmessage بالمعرّف الحقيقي ] [ عرض الرسالة ]
        # (بلا يوزرنيم → الدرجة الثانية من السلّم)
        assert row[0]["text"] == "مراسلة"
        assert row[0]["url"] == "tg://openmessage?user_id=777000222"
        assert "https://t.me/c/1234567890/456" in [b["url"] for b in row]
        assert row[1]["text"] == "عرض الرسالة"

    @pytest.mark.asyncio
    async def test_bot_api_no_edit_when_name_entity_present(self, monitor):
        """v11.3: وصول كيان الاسم = لا edit إطلاقاً (لا طلبات زائدة)."""
        from alert_bot import AlertBot

        class _HealthyBot(AlertBot):
            def __init__(self):
                super().__init__(token="1:t", chat_id=int(CFG.TARGET_GROUP_ID))
                self.methods = []

            async def _post(self, method, payload):
                self.methods.append(method)
                from contact_target import SENDER_LABEL as _SL, utf16_len as _u16
                return 200, {"ok": True, "result": {"message_id": 33, "entities": [
                    {"text": "مراسلة", "url": "tg://openmessage?user_id=777000222"},  # v17.9
                ]}}

        bot = _HealthyBot()
        ok, method, _ = await bot.send(
            {"sender_id": 777000222, "sender_display": "سارة",
             "text": TEXT, "chat_id": -1001234567890, "message_id": 456},
            msg_link="https://t.me/c/1234567890/456",
        )
        assert ok is True and method == "mention_button"
        assert bot.methods == ["sendMessage"]


@pytest.mark.asyncio
async def test_buttons_contract_config():
    """The alert-button contract flags must be consistent (v9.11).
    v10.9: الأزرار عبر بوت التنبيهات — مفاتيح الأزرار القديمة محفوظة
    بقيمها التاريخية (تؤثر فقط على build_dynamic_buttons المحفوظ)."""
    assert getattr(CFG, "ALERT_BUTTONS_ENABLED", None) is False
    assert CFG.ALERT_WITH_BUTTONS is True
    assert CFG.ALERT_WITH_COPY_BUTTON is True
    assert CFG.ALERT_WITH_CONTACT_BUTTON is True


@pytest.mark.asyncio
async def test_alert_bot_config_contract():
    """v10.8: مفاتيح بوت التنبيهات — التوكن اختياري والمفتاح الافتراضي
    مفعّل (غياب التوكن = fallback فقط، بلا أعطال)."""
    # v11.5.1: falsy-check بدل is None — بيئة الاختبار يجب ألا تحتوي توكناً
    # فعّالاً (None أو "" كلاهما = بوت معطّل، وكل المستهلكين يعاملان الاثنين
    # بنفس الطريقة عبر fallback). أقوى من السابق: يرفض أي توكن حقيقي تسرب.
    assert not getattr(CFG, "ALERT_BOT_TOKEN", None)
    assert getattr(CFG, "ALERT_BOT_ENABLED", None) is True
    assert getattr(CFG, "ALERT_BOT_MAX_RETRIES", None) == 3
