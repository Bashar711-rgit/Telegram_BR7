"""Alert Bot — اختبارات القبول والوحدات (النمط الموحد — بطاقة التنبيه v18.4.0).

المواصفة v18.4.0 — «بطاقة التنبيه (2026-12-17)» (parse_mode=HTML):
      بطاقة الأعضاء = سطران وزران:
      سطر 1: اسم المرسل («أحمد الزهراني (كذاب)» — القوسان فقط عند وجود
             تصنيف مشرفين؛ بلا اسم → «مرسل غير محدد» الصادق)
      سطر 2: النص الأصلي كما ورد حرفياً (مُهرَّب HTML فقط — لا truncate(400)،
             الحاجز الوحيد حد تيليجرام 4096 مع «…»)
      الزران بترتيب v18.4.0: [ مراسلة ] [ عرض الرسالة ]
    تُبنى حصراً عبر الدالة المركزية build_alert_buttons — الزر الذي
    تنعدم بياناته يُحذف (لا روابط وهمية أبداً).
  * سلّم زر «مراسلة» (v18.4.0 — يلغي حصرية v17.9):
      (a) https://t.me/{username} عند يوزرنيم صالح نشط،
      (b) وإلا tg://openmessage?user_id={USER_ID} بالمعرّف الحقيقي،
      (c) وإلا زر callback الاحتياطي «مراسلة» — لا يُختلق رابط أبداً.
  * الإرسال عبر Bot API sendMessage بـ aiohttp + link_preview_options
    disabled؛ 429 → retry_after (≤3)؛ BUTTON_USER_* → التقدّم في سلّم
    contact_candidates ثم زر callback الاحتياطي؛ أي فشل/غياب
    ALERT_BOT_TOKEN → fallback لحسابات المستخدمين بنفس القالب.
  * contact_method = username | mention_button | text_only.

كل تفاعلات الشبكة مُزيفة — لا نداءات حقيقية إطلاقاً.
"""

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from contact_target import strip_alert_direction_marks as _strip_rtl  # v17.8 RTL compat

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import alert_bot as ab
from alert_bot import AlertBot, build_alert_html, MSG_LINK_UNAVAILABLE
from contact_target import MEDIA_ONLY_PLACEHOLDER, escape_alert_body

import monitors as mon
from config import CFG
from database import AlertRecord

SENDER_ID = 6079171409
CHAT_ID = -100111222333
INNER = "111222333"
MSG_ID = 4242
TARGET = int(CFG.TARGET_GROUP_ID)

# v18.4.0: نص الرسالة الأصلي المرجعي (حرفي كما ورد) + سطر اسم المرسل
# الافتراضي على بطاقة الأعضاء (من الاسم الأول والأخير في _data()).
BODY = "عندي    مشروع حلو وعمل ممتاز من يبي يدخل خاص"
DEFAULT_NAME_LINE = "هناء العنزي"


def _expected_card(name_line: str = DEFAULT_NAME_LINE, body: str = BODY) -> str:
    """v18.4: نص بطاقة الأعضاء = سطر الاسم + سطر النص الأصلي (سطران).

    السطران مُهرَّبان HTML كما يفعل build_alert_html، وتُعاد بدون محارف
    تثبيت الاتجاه (بعد strip لوسوم RTL v17.8).
    """
    return f"{escape_alert_body(name_line)}\n{escape_alert_body(body)}"


@pytest.fixture(autouse=True)
def _clean_shared_module_state():
    yield
    mon._post_capable_accounts.clear()
    try:
        from dedup import get_deduplicator as _gd
        _gd()._mem.clear()
    except Exception:
        pass
    try:
        from similarity import get_similarity_gate as _gs
        _gs()._recent.clear()
    except Exception:
        pass
    try:
        from message_context import reset_tg_user_blocked as _rtg
        _rtg()
    except Exception:
        pass


def _data(**kw) -> Dict[str, Any]:
    base = {
        "chat_id": CHAT_ID, "message_id": MSG_ID, "sender_id": SENDER_ID,
        "sender_username": None, "sender_first_name": "هناء", "sender_last_name": "العنزي",
        "sender_access_hash": 7234567890123, "chat_access_hash": 4242,
        "chat_username": None, "chat_title": "مجموعة الطلاب",
        "text": "عندي    مشروع حلو وعمل ممتاز من يبي يدخل خاص",
        "account_name": "Account 1", "owner_account": "Account 1",
        "sender_type": "user", "sender_phone": None, "sender_usernames": None,
        "msg_date_ts": time.time(), "receive_lag_ms": 120.0,
    }
    base.update(kw)
    return base


# ═════════════════ build_alert_html — البناء (القالب الموحد v10.9) ═════════════════

def _row_of(built):
    return built["buttons"][0] if built["buttons"] else []


class TestBuildAlertHtml:
    def test_acceptance_1_username_sender(self):
        """v18.4.0: مرسل بـ username — بطاقة الأعضاء سطران + سلّم «مراسلة»
        يبدأ بـ https://t.me/{username} (الدرجة الأولى من المواصفة)."""
        built = build_alert_html(
            _data(sender_username="Lara507", chat_username="sultanu1999"),
            msg_link="https://t.me/sultanu1999/531011",
            group_link="https://t.me/sultanu1999",
        )
        assert built["contact_method"] == "username"
        # v18.4 (بطاقة الأعضاء): سطر الاسم ثم النص الأصلي حرفياً
        assert _strip_rtl(built["text"]) == _expected_card()
        assert "👤" not in built["text"]
        assert "نص الرساله :" not in built["text"]
        assert "💬" not in built["text"]
        assert "<blockquote>" not in built["text"]
        assert "https://t.me/sultanu1999/531011" not in built["text"]  # الرابط في الزر حصراً
        # v18.4.0: التخطيط المعتمد [ مراسلة ] [ عرض الرسالة ]
        assert built["buttons"] == [[
            {"text": "مراسلة", "url": "https://t.me/Lara507"},
            {"text": "عرض الرسالة", "url": "https://t.me/sultanu1999/531011"},
        ]]
    def test_acceptance_2_no_username_name_button(self):
        """v18.4.0: مرسل بلا username — بطاقة الأعضاء سطران + زر «مراسلة»
        بالدرجة الثانية من السلّم openmessage بالمعرّف الحقيقي."""
        built = build_alert_html(_data(), msg_link=None, group_link=None)
        assert built["contact_method"] == "mention_button"
        # v18.4: سطر الاسم ثم النص الأصلي حرفياً — بلا لاحقة @
        assert _strip_rtl(built["text"]) == _expected_card()
        assert "— @" not in built["text"]
        # _data() لديه chat_id=-100111222333 وmessage_id=4242 → روابط خاصة صالحة
        assert built["buttons"] == [[
            # v18.4.0: [ مراسلة بالدرجة الثانية من السلّم ] [ عرض الرسالة ]
            {"text": "مراسلة", "url": f"tg://openmessage?user_id={SENDER_ID}"},
            {"text": "عرض الرسالة", "url": f"https://t.me/c/{INNER}/{MSG_ID}"},
        ]]
    def test_acceptance_3_private_group_message_link(self):
        """قروب خاص (id يبدأ -100): زر «جروب» يقود t.me/c/{inner}/{id} —
        يفتح المجموعة ويقفز إلى الرسالة نفسها (v16.5.0)."""
        built = build_alert_html(_data())  # بلا username للقروب، بلا overrides
        assert built["msg_link"] == f"https://t.me/c/{INNER}/{MSG_ID}"
        assert {"text": "عرض الرسالة", "url": f"https://t.me/c/{INNER}/{MSG_ID}"} in _row_of(built)
        
    def test_public_group_message_link(self):
        built = build_alert_html(_data(chat_username="mygroup", message_id=789))
        assert {"text": "عرض الرسالة", "url": "https://t.me/mygroup/789"} in _row_of(built)  # v16.5.0
        
    def test_acceptance_4_no_link_unavailable_no_group_button(self):
        """قروب بلا رابط: يختفي زرا «عرض» و«القروب» بصدق (لا روابط وهمية)
        وبطاقة الأعضاء سطران (v18.4)."""
        built = build_alert_html(_data(chat_id=-987654321))  # مجموعة عادية
        row = _row_of(built)
        # v18.4.0: زر «مراسلة» بتسمية ثابتة — openmessage بالمعرّف الحقيقي
        # (بلا يوزرنيم → الدرجة الثانية من السلّم)
        assert {"text": "مراسلة",
                "url": f"tg://openmessage?user_id={SENDER_ID}"} in row
        assert all(b["text"] != "عرض الرسالة" for b in row)
        assert built["msg_link"] is None
        assert "رابط الرساله :" not in built["text"]
        assert "\nنص الرساله :\n" not in built["text"]
        assert _strip_rtl(built["text"]) == _expected_card()
        assert "<blockquote>" not in built["text"]
    def test_view_button_falls_back_to_group_root(self):
        """v17.1 (تحديث المالك): غياب msg_id → زر «جروب» يرجع لجذر القروب
        بدل الحذف (group_link=root)، ويُحذف فقط إن لم يوجد أي رابط إطلاقاً."""
        built = build_alert_html(
            _data(message_id=None, chat_id=-987654321),
            msg_link=None, group_link="https://t.me/g_only",
        )
        row = _row_of(built)
        assert {"text": "عرض الرسالة", "url": "https://t.me/g_only"} in row

    def test_view_button_deleted_only_without_any_link(self):
        """لا رابط رسالة ولا جذر إطلاقاً (قروب قديم بلا يوزرنيم) → لا زر جروب."""
        built = build_alert_html(
            _data(message_id=None, chat_id=-987654321),
            msg_link=None, group_link=None,
        )
        row = _row_of(built)
        assert all(b["text"] != "جروب" for b in row)

    def test_full_text_no_400_truncate(self):
        """v18.4: النص الأصلي كاملاً في سطر البطاقة الثاني — لا truncate(400).
        سطر الاسم الأول يظل فوقه (بطاقة الأعضاء سطران)."""
        long_text = "ع" * 600
        built = build_alert_html(_data(text=long_text))
        assert _strip_rtl(built["text"]) == _expected_card(body=long_text)
        esc = build_alert_html(_data(text="<b>خط & إهمال</b>"))
        assert "&lt;b&gt;خط &amp; إهمال&lt;/b&gt;" in esc["text"]
        # وسوم المستخدم تظهر نصاً عادياً — لا تُفسد بنية التنبيه
        assert "<b>خط" not in esc["text"]

    def test_telegram_4096_guard(self):
        """الحاجز الوحيد المسموح: حد تيليجرام 4096 — يُقص فقط عند التجاوز
        مع «…» (v17.4: النص كله = التنبيه)."""
        built = build_alert_html(_data(text="ع" * 6000))
        assert len(built["text"]) <= 4096
        assert built["text"].endswith("…")

    def test_html_escaping_in_display_name(self):
        """v18.4: سطر الاسم يُعرض مُهرَّباً HTML — وسوم الاسم تظهر نصاً
        عادياً ولا تُفسد بنية التنبيه، والنص الأصلي حرفياً بعده."""
        built = build_alert_html(_data(sender_first_name="<سك>rip", sender_last_name=None))
        assert _strip_rtl(built["text"]) == _expected_card(name_line="<سك>rip")
        assert "<سك>rip" not in built["text"]  # مهرب — لا وسوم خام في السلك
        # v17.2: تسمية الزر «مراسلة» ثابتة — لا تعتمد على اسم المرسل الظاهر
        assert {"text": "مراسلة",
                "url": f"tg://openmessage?user_id={SENDER_ID}"} in _row_of(built)
    def test_sender_usernames_fallback(self):
        """v18.4.0: بلا username أساسي → أول يوزرنيم صالح نشط من usernames
        يبني الدرجة الأولى من السلّم https://t.me/{username}."""
        ru = SimpleNamespace(username="fallback_u", active=True)
        built = build_alert_html(_data(sender_usernames=[ru]))
        assert built["contact_method"] == "username"
        assert {"text": "مراسلة",
                "url": "https://t.me/fallback_u"} in _row_of(built)
    def test_multiple_active_usernames(self):
        """v18.4.0: يوزرنيمات متعددة → الأساسي أولاً في السلّم (الدرجة
        الأولى t.me باليوزرنيم الأساسي — البقية لا تضاعف الأزرار)."""
        ru1 = SimpleNamespace(username="main_u", active=True)
        ru2 = SimpleNamespace(username="second_u", active=True)
        built = build_alert_html(_data(sender_username="main_u", sender_usernames=[ru1, ru2]))
        assert {"text": "مراسلة",
                "url": "https://t.me/main_u"} in _row_of(built)
    def test_rule_tag_feature_preserved(self):
        """v17.4: سطر «🏷 قاعدة:» حُذف من النص الظاهر (أي تسمية ممنوعة) —
        rule_tag يبقى في الخلفية (entity pack/اللوق). بطاقة الأعضاء v18.4
        سطران: الاسم ثم النص الأصلي."""
        built = build_alert_html(_data(), {"rule_tag": "قاعدة تجريبية"})
        assert "🏷" not in built["text"]
        assert "قاعدة تجريبية" not in built["text"]
        assert _strip_rtl(built["text"]) == _expected_card()

    def test_no_rule_tag_by_default(self):
        built = build_alert_html(_data(), {"rule_tag": None})
        assert "🏷" not in built["text"]

    def test_never_raises_on_garbage(self):
        """v17.4: بيانات ناقصة → سطر الاسم «مرسل غير محدد» الصادق + وصف
        الوسائط الصادق (بلا تنبيه فارغ مرفوض من تيليجرام) وبلا تسميات."""
        built = build_alert_html({"sender_id": "x", "chat_id": None, "message_id": None, "text": None})
        assert _strip_rtl(built["text"]) == _expected_card(name_line="مرسل غير محدد",
                                                           body=MEDIA_ONLY_PLACEHOLDER)
        assert "رابط الرساله :" not in built["text"]
        assert "👤" not in built["text"]
        # لا مرسل ولا روابط → كل الأزرار تُحذف بصدق (لا أزرار معطلة)
        assert built["buttons"] == []


# ═════════════════ build_alert_buttons — الدالة المركزية ═════════════════

class TestBuildAlertButtons:
    def test_full_row_order_v13(self):
        """التخطيط المعتمد v18.4.0: [ مراسلة ] [ عرض الرسالة ] — سلّم
        المراسلة يبدأ بـ t.me/{username} عند يوزرنيم صالح نشط."""
        from alert_bot import build_alert_buttons
        kb = build_alert_buttons(
            sender_id=777, sender_username="user_77",
            msg_link="https://t.me/g/9", group_link="https://t.me/g",
        )
        assert kb == [[
            {"text": "مراسلة", "url": "https://t.me/user_77"},
            {"text": "عرض الرسالة", "url": "https://t.me/g/9"},
        ]]
    def test_contact_only_without_username(self):
        """v11.1: بلا username وبدون رابط → زر مراسلة فقط (النسخ بالضغط على
        النص). v17.9: رابط الزر openmessage بالمعرّف الحقيقي حصراً."""
        from alert_bot import build_alert_buttons
        kb = build_alert_buttons(sender_id=555)
        assert kb == [[
            {"text": "مراسلة", "url": "tg://openmessage?user_id=555"},
        ]]
    def test_include_user_button_false_drops_only_contact(self):
        """بعد رفض tg://user (خصوصية): يُسقط زر المرسل فقط ويبقى «جروب»
        برابط الرسالة (v16.5.0)."""
        from alert_bot import build_alert_buttons
        kb = build_alert_buttons(
            sender_id=777, msg_link="https://t.me/g/9",
            group_link="https://t.me/g", include_user_button=False,
        )
        assert kb == [[
            {"text": "عرض الرسالة", "url": "https://t.me/g/9"},
        ]]

    def test_empty_when_no_data(self):
        from alert_bot import build_alert_buttons
        assert build_alert_buttons(sender_id=0) == []


# ═════════════════ AlertBot — الإرسال عبر Bot API ═════════════════

class _FakeAlertBot(AlertBot):
    """AlertBot مع _post مزيّف — قائمة ردود (status, body) بالترتيب."""

    def __init__(self, responses: List[Tuple[int, Dict[str, Any]]], **kw):
        super().__init__(token="123456:TEST-TOKEN", chat_id=TARGET, **kw)
        self._responses = list(responses)
        self.calls: List[Dict[str, Any]] = []

    async def _post(self, method: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        self.calls.append({"method": method, "payload": payload})
        if self._responses:
            status, body = self._responses.pop(0)
        else:
            status, body = 200, {"ok": True, "result": {"message_id": 777}}
        # v11.3 (v11.6): استجابة صحية افتراضياً — كيان text_link عند موضع
        # الاسم (offset ترويسة القالب من المصدر الموحد) حتى لا ينطلق
        # الإصلاح الذاتي في اختبارات لا تعنيه (اختبارات إسقاط الكيان/
        # الإصلاح لها بوتات مزيّفة خاصة).
        if status == 200 and body.get("ok") and method == "sendMessage":
            from contact_target import SENDER_LABEL as _SL, utf16_len as _u16
            result = body.setdefault("result", {})
            result.setdefault("entities", [
                {"type": "text_link", "offset": _u16(_SL), "length": 8, "url": "https://t.me/test"}
            ])
        return status, body


def _buttons_of(payload: Dict[str, Any]) -> List[Dict[str, str]]:
    rm = payload.get("reply_markup") or {}
    kb = rm.get("inline_keyboard") or []
    return kb[0] if kb else []


class TestAlertBotSend:
    @pytest.mark.asyncio
    async def test_send_message_payload_shape(self):
        """حمولة sendMessage: chat_id/text/parse_mode=HTML/link_preview_options
        disabled + صف زرين واحد بترتيب v18.4.0 — سلّم المراسلة يبدأ
        بـ t.me/{username}."""
        bot = _FakeAlertBot([(200, {"ok": True})])
        ok, method, reason = await bot.send(
            _data(sender_username="Lara507", chat_username="sultanu1999"),
            msg_link="https://t.me/sultanu1999/531011",
            group_link="https://t.me/sultanu1999",
        )
        assert ok is True and method == "username" and reason == ""
        assert len(bot.calls) == 1
        p = bot.calls[0]["payload"]
        assert p["chat_id"] == TARGET
        assert p["parse_mode"] == "HTML"
        assert p["link_preview_options"] == {"is_disabled": True}
        kb = _buttons_of(p)
        assert kb == [
            {"text": "مراسلة", "url": "https://t.me/Lara507"},
            {"text": "عرض الرسالة", "url": "https://t.me/sultanu1999/531011"},
        ]  # v18.4.0: [ مراسلة بالدرجة الأولى من السلّم ] [ عرض الرسالة ]
        assert bot.calls[0]["method"] == "sendMessage"
    async def test_429_retry_then_success(self, monkeypatch):
        sleeps: List[float] = []

        async def _fake_sleep(s):
            sleeps.append(s)

        monkeypatch.setattr(ab.asyncio, "sleep", _fake_sleep)
        bot = _FakeAlertBot([
            (429, {"ok": False, "description": "Too Many Requests",
                   "parameters": {"retry_after": 2}}),
            (200, {"ok": True}),
        ])
        ok, method, reason = await bot.send(_data(sender_username="user1"))
        assert ok is True and method == "username"
        assert len(bot.calls) == 2 and sleeps == [2.3]

    @pytest.mark.asyncio
    async def test_429_exhausted_returns_failure(self, monkeypatch):
        async def _fake_sleep(s):
            pass

        monkeypatch.setattr(ab.asyncio, "sleep", _fake_sleep)
        bot = _FakeAlertBot([(429, {"ok": False, "parameters": {"retry_after": 1}})] * 3)
        ok, method, reason = await bot.send(_data(sender_username="user1"))
        assert ok is False and reason == "rate_limited_after_3_attempts"
        assert len(bot.calls) == 3

    @pytest.mark.asyncio
    async def test_username_sender_rejection_falls_through_ladder_to_callback(self):
        """v18.4.0: رفض BUTTON_USER_* → التقدّم في سلّم contact_candidates
        (t.me ثم openmessage) ثم عند نُفاد المرشّحات زر callback الاحتياطي
        «مراسلة» — التنبيه يُسلَّم ولا يضيع ولا يُختلق رابط."""
        bot = _FakeAlertBot([
            (400, {"ok": False, "description": "Bad Request: BUTTON_USER_INVALID"}),
            (400, {"ok": False, "description": "Bad Request: BUTTON_USER_INVALID"}),
            (200, {"ok": True}),
        ])
        ok, method, reason = await bot.send(_data(sender_username="user1", chat_id=-987654321))
        assert ok is True and method == "text_only"  # نُفدت مرشّحات URL — صادق
        kb1 = bot.calls[1]["payload"]["reply_markup"]["inline_keyboard"][0]
        # الدرجة الثانية من السلّم: tg://openmessage بالمعرّف الحقيقي
        assert {"text": "مراسلة",
                "url": f"tg://openmessage?user_id={SENDER_ID}"} in kb1
        kb2 = bot.calls[2]["payload"]["reply_markup"]["inline_keyboard"][0]
        # نُفدت المرشّحات → زر callback الاحتياطي «مراسلة» (بلا رابط مُختلَق)
        assert {"text": "مراسلة",
                "callback_data": f"contactinfo_{SENDER_ID}"} in kb2
    async def test_other_failure_returns_reason_for_fallback(self):
        bot = _FakeAlertBot([
            (403, {"ok": False, "description": "Bad Request: bot was blocked"}),
        ])
        ok, method, reason = await bot.send(_data(sender_username="user1"))
        assert ok is False and method == "" and reason == "bot_api_403:Bad Request: bot was blocked"

    @pytest.mark.asyncio
    async def test_network_error_returns_reason(self):
        class _Broken(AlertBot):
            async def _post(self, method, payload):
                raise ConnectionError("no network")

        bot = _Broken(token="1:t", chat_id=TARGET)
        ok, method, reason = await bot.send(_data(sender_username="user1"))
        assert ok is False and reason == "network_error:ConnectionError"

    @pytest.mark.asyncio
    async def test_no_token_send_returns_not_ok(self):
        bot = AlertBot(token=None, chat_id=TARGET)
        assert bot.enabled is False
        ok, method, reason = await bot.send(_data(sender_username="user1"))
        assert ok is False and method == "" and reason == "no_alert_bot_token"

    @pytest.mark.asyncio
    async def test_no_chat_id_disabled(self):
        bot = AlertBot(token="1:t", chat_id=0)
        assert bot.enabled is False


# ═════════════════ AlertBot — فحص العضوية عند الإقلاع ═════════════════

class TestAlertBotMembershipCheck:
    @pytest.mark.asyncio
    async def test_member_status_ok(self, caplog):
        bot = _FakeAlertBot([
            (200, {"ok": True, "result": {"status": "administrator"}}),
        ])
        bot.bot_id = 123456
        bot.bot_username = "alzariqi711r_bot"
        st = await bot.check_membership()
        assert st == "administrator"
        assert bot.calls[0]["payload"] == {"chat_id": TARGET, "user_id": 123456}

    @pytest.mark.asyncio
    async def test_left_status_warns(self):
        bot = _FakeAlertBot([
            (200, {"ok": True, "result": {"status": "left"}}),
        ])
        bot.bot_id = 123456
        bot.bot_username = "alzariqi711r_bot"
        st = await bot.check_membership()
        assert st == "left"

    @pytest.mark.asyncio
    async def test_failed_check_does_not_raise(self):
        class _Broken(AlertBot):
            async def _post(self, method, payload):
                raise RuntimeError("boom")

        bot = _Broken(token="1:t", chat_id=TARGET)
        bot.bot_id = 1
        assert await bot.check_membership() is None

    @pytest.mark.asyncio
    async def test_get_me_failure_warns_and_skips(self):
        bot = _FakeAlertBot([
            (401, {"ok": False, "description": "Unauthorized"}),
        ])
        st = await bot.check_membership()
        assert st is None
        assert bot.calls[0]["method"] == "getMe"


# ═════════════════ التكامل: _send_alert → AlertBot → fallback ═════════════════

class _FakeClient:
    """عميل تيليجرام مزيّف لمسار الـfallback (نفس نمط اختبارات v10.7)."""

    def __init__(self, name: str = "Account 1"):
        self.name = name
        self.is_connected = True
        self.calls: List[Dict[str, Any]] = []
        self.forward_calls: List[Dict[str, Any]] = []
        self._chat_entities: Dict[int, Any] = {}

    def set_chat(self, chat_id: int, peer: Any) -> None:
        self._chat_entities[int(chat_id)] = peer

    async def get_input_entity(self, key: Any):
        if isinstance(key, int) and key in self._chat_entities:
            return self._chat_entities[key]
        raise ValueError(f"unresolvable: {key!r}")

    async def send_message(self, entity, message, **kwargs):
        self.calls.append({"kind": "message", "text": message, **kwargs})
        return SimpleNamespace(id=999, chat_id=entity, entities=[])

    async def send_file(self, entity, file=None, caption=None, **kwargs):
        self.calls.append({"kind": "file", "text": caption, **kwargs})
        return SimpleNamespace(id=998, chat_id=entity, entities=[])

    async def forward_messages(self, entity, message_id, *, from_peer=None, **kwargs):
        self.forward_calls.append({"to": entity, "msg_id": message_id, "from_peer": from_peer})
        return SimpleNamespace(id=1000, chat_id=entity)


class _RecordingBot(SimpleNamespace):
    """bot_ref يحمل AlertBot مزيّفاً + rate_limiter + مرشحي إرسال."""


def _monitor(db, name: str, client: Optional[_FakeClient]) -> mon.EnhancedAccountMonitor:
    account = {
        "id": 1, "prefix": "ACCOUNT_1", "name": name, "session": f"s_{name}",
        "api_id": 12345, "api_hash": "h" * 32, "phone": "+966500000000", "priority": 20,
    }
    m = mon.EnhancedAccountMonitor(account, db, None)
    m.client = client
    m.is_connected = True
    return m


def _wire(db, m, client, alert_bot=None):
    async def _can_proceed(account_name):
        return True

    m._bot_ref = _RecordingBot(
        alert_sender_client=None,
        main_client=client,
        monitors=[],
        rate_limiter=SimpleNamespace(can_proceed=_can_proceed),
        _note_alert_message=lambda *a, **k: None,
        alert_bot=alert_bot,
    )
    m._bot_ref.monitors.append(
        SimpleNamespace(account={"name": m.account["name"]}, client=client, is_connected=True)
    )

    async def _fake_chat_info(cl, chat_id, message_id, chat_access_hash=None, chat_username=None):
        return {"entity": None, "title": "مجموعة الطلاب", "group_link": "#", "msg_link": "#"}

    m._chat_info = _fake_chat_info


class _StubAlertBot:
    """بديل كامل عن AlertBot للتكامل — بلا شبكة."""

    def __init__(self, result: Tuple[bool, str, str], enabled: bool = True):
        self._result = result
        self._enabled = enabled
        self.calls: List[Dict[str, Any]] = []

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def send(self, data, analysis=None, **nav) -> Tuple[bool, str, str]:
        self.calls.append({"data": data, "analysis": analysis, **nav})
        return self._result


class TestMonitorIntegration:
    @pytest.mark.asyncio
    async def test_bot_success_short_circuits_user_accounts(self, db):
        """نجاح البوت → لا إرسال من حسابات المستخدمين + contact_method مُسجّل."""
        m = _monitor(db, "Account 1", _FakeClient("Account 1"))
        stub = _StubAlertBot((True, "mention_button", ""))
        _wire(db, m, m.client, alert_bot=stub)
        await m._send_alert(
            _data(), keyword="طلب", text=_data()["text"],
            msg_hash="h_v109_ok", analysis={"valid": True, "decision": "accept"},
        )
        assert len(stub.calls) == 1
        # بيانات البوت تحمل روابط المحلّل (فارغة هنا من _fake_chat_info)
        assert "msg_link" in stub.calls[0]
        await db._flush()  # add_alert دفعي — الصف يظهر بعد flush
        row = await db._fetchone(
            "SELECT contact_method FROM alerts WHERE message_hash = 'h_v109_ok'"
        )
        # v18.0.1 (مواصفة §5.4 لمحرك التسليم V2): الوسيط on افتراضياً —
        # نجاح deliver_alert يسجل contact_method=bot_delivery الموثق حصراً،
        # وقيمة السلّم الداخلية للـstub (mention_button) تبقى تفاصيل داخلية.
        assert row is not None and row["contact_method"] == "bot_delivery"
        # الحسابات لم تُرسل شيئاً (المراقب يبني البيانات فقط)
        assert m.client.calls == []

    @pytest.mark.asyncio
    async def test_bot_failure_falls_back_to_user_account(self, db):
        """فشل البوت → fallback لحساب المستخدم بنفس القالب الموحد v11.6
        مع محاولة إرفاق نفس لوحة الأزرار (v11.6 §5.6 — لا إسقاط reply_markup
        في المسارات البديلة؛ الرفض الصامت من الخادم يُسجل بصدق)."""
        m = _monitor(db, "Account 1", _FakeClient("Account 1"))
        stub = _StubAlertBot((False, "", "bot_api_400:test"))
        _wire(db, m, m.client, alert_bot=stub)
        await m._send_alert(
            _data(), keyword="طلب", text=_data()["text"],
            msg_hash="h_v109_fb", analysis={"valid": True, "decision": "accept"},
        )
        assert len(stub.calls) == 1
        assert len(m.client.calls) >= 1  # أُرسل من حساب المستخدم
        call = m.client.calls[0]
        # v11.6: اللوحة تُحاول فعلاً في المسار الاحتياطي — الزران الهدفان
        assert call.get("buttons"), "لوحة الأزرار يجب أن تُحاول في المسار الاحتياطي"
        kb0 = (call.get("buttons") or [[]])[0]
        # v18.4.0: التخطيط المعتمد [ مراسلة ] [ عرض الرسالة ] — بلا يوزرنيم
        # هنا → مراسلة openmessage، وروابط الرسالة تُشتق من ids البيانات
        assert [b.get("text") for b in kb0] == ["مراسلة", "عرض الرسالة"]
        # القالب الموحد v18.4 (بطاقة الأعضاء): سطر الاسم ثم النص الأصلي حرفياً
        assert _strip_rtl(call["text"]) == _expected_card()
        assert "💬" not in call["text"]
        await db._flush()  # add_alert دفعي — الصف يظهر بعد flush
        row = await db._fetchone(
            "SELECT contact_method FROM alerts WHERE message_hash = 'h_v109_fb'"
        )
        assert row is not None

    @pytest.mark.asyncio
    async def test_no_alert_bot_ref_falls_back_cleanly(self, db):
        """غياب alert_bot من bot_ref تماماً → مسار الحسابات كما هو."""
        m = _monitor(db, "Account 1", _FakeClient("Account 1"))
        _wire(db, m, m.client, alert_bot=None)
        await m._send_alert(
            _data(), keyword="طلب", text=_data()["text"],
            msg_hash="h_v109_none", analysis={"valid": True, "decision": "accept"},
        )
        assert len(m.client.calls) >= 1

    @pytest.mark.asyncio
    async def test_bot_success_with_media_no_forward_no_duplicate(self, db):
        """تنبيه بوسائط عبر البوت → رسالة واحدة فقط (v14.9.3: forward
        supplement حُذف — لا إعادة توجيه ولا تكرار؛ الوسائط تبقى مع التنبيه)."""
        m = _monitor(db, "Account 1", _FakeClient("Account 1"))
        stub = _StubAlertBot((True, "username", ""))
        _wire(db, m, m.client, alert_bot=stub)
        data = _data(sender_username="u_media", media_object=object())
        await m._send_alert(
            data, keyword="طلب", text=data["text"],
            msg_hash="h_v109_media", analysis={"valid": True, "decision": "accept"},
        )
        assert len(stub.calls) == 1
        # v14.9.3: بلا إعادة توجيه إطلاقاً — كل تنبيه رسالة واحدة
        assert m.client.forward_calls == []
        assert m.client.calls == []

    @pytest.mark.asyncio
    async def test_alertbot_exception_falls_back(self, db):
        """استثناء من AlertBot نفسه → الـfallback يعمل والتنبيه لا يضيع."""
        m = _monitor(db, "Account 1", _FakeClient("Account 1"))

        class _Boom:
            enabled = True

            async def send(self, *a, **k):
                raise RuntimeError("boom")

        _wire(db, m, m.client, alert_bot=_Boom())
        await m._send_alert(
            _data(), keyword="طلب", text=_data()["text"],
            msg_hash="h_v109_boom", analysis={"valid": True, "decision": "accept"},
        )
        assert len(m.client.calls) >= 1
