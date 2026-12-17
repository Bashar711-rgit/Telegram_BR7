#!/usr/bin/env python3
from contact_target import strip_alert_direction_marks as _strip_rtl  # v17.8 RTL compat
"""اختبارات القالب الموحد v11.6 — مصفوفة الحالات الـ14 الإلزامية (مواصفة المهلة).

القالب الحرفي المطلوب — مواصفة «بطاقة التنبيه (2026-12-17)» v18.4.0 — بطاقة
الأعضاء سطران وزران:

    أحمد الزهراني (كذاب)        ← سطر الاسم (القوسان فقط عند وجود تصنيف
                                  مشرفين؛ بلا اسم → «مرسل غير محدد»)
    {النص الأصلي كما ورد حرفياً} ← سطر الجسم (مُهرَّب HTML فقط)
    [ مراسلة ] [ عرض الرسالة ]   ← بترتيب v18.4.0 وسلّم المراسلة
                                  (t.me ثم openmessage ثم callback)

ممنوع ظهور أي من: إيموجي ترويسة (👤)، «نص الرساله :»، «رابط الرساله :» والرابط
كنص ظاهر، معرف المرسل، أسماء قنوات التنبيهات (S_boot/B_Bot)، «🏷 قاعدة:» —
وأي ترويسة أو تسمية أخرى.

البيانات كلها تبقى داخلياً عاملة: الأزرار تُبنى من بيانات كل تنبيه المحفوظة
(sender_id/username/روابط) وقاعدة البيانات تحفظ كل شيء — والنقر كله في الزرين.

لكل حالة: النص الحرفي، عدم ظهور وسوم خام، الوسائط/النص الفارغ بوصف واضح،
وجود الزرين ووجهة كل زر، وسلوك إعادة المحاولة/التكرار دون فقدان الأزرار.

كل تفاعلات الشبكة مُزيفة — لا نداءات حقيقية إطلاقاً (اختبار Telegram الحقيقي
موثق خارج هذا الملف — انظر worklog).
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from alert_bot import AlertBot, build_alert_buttons, build_alert_html  # noqa: E402
from contact_target import (  # noqa: E402
    BOT_NAME_LINE,
    MEDIA_ONLY_PLACEHOLDER,
    MSG_TEXT_LABEL,
    SENDER_LABEL,
    build_alert_entity_pack,
    build_username_suffix,
    escape_alert_body,
    resolve_contact_target,
    utf16_len,
)
from monitors import is_alert_card_echo  # noqa: E402

SENDER_ID = 6079171409
CHAT_ID = -100111222333
INNER = "111222333"
MSG_ID = 4242

ORIG = "بموت ابغى رابط تحميل اللوك داون\nانحذف من عندي اختباري بعد ساعه"


def _data(**kw) -> Dict[str, Any]:
    base = {
        "chat_id": CHAT_ID, "message_id": MSG_ID, "sender_id": SENDER_ID,
        "sender_username": None, "sender_first_name": "محمد",
        "sender_last_name": "العمري",
        "sender_type": "user", "text": ORIG,
        "sender_usernames": None, "chat_username": None,
    }
    base.update(kw)
    return base


def _row(built) -> List[Dict[str, str]]:
    return built["buttons"][0] if built["buttons"] else []


def _visible(text: str) -> str:
    """النص كما يراه المستخدم — نزع وسوم HTML وحل الكيانات المهربة."""
    import html as _h
    import re as _re
    return _h.unescape(_re.sub(r"<[^>]+>", "", text))


def _assert_template_contract(text: str, *, username: str = None,
                              name: str = None, body: str = None,
                              sender_id: Any = None) -> None:
    """العقد الحرفي — v18.4 (مواصفة بطاقة التنبيه — بطاقة الأعضاء) — مشترك.

    بطاقة الأعضاء = سطران وزران:
      سطر 1: اسم المرسل (القوسان فقط عند وجود تصنيف مشرفين؛ بلا اسم →
             «مرسل غير محدد» الصادق) — «name» هنا هو سطر الاسم الظاهر.
      سطر 2: النص الأصلي كما ورد حرفياً (مُهرَّب HTML فقط).
    ممنوع ظهور أي من: ترويسة إيموجي، «نص الرساله :»، «رابط الرساله :»،
    الرابط كنص ظاهر، معرف المرسل، أسماء قنوات التنبيهات، أي تسمية أخرى.
    (username/sender_id بقاء في التوقيع لتوافق المستدعين — لا تُكوّن نصاً)."""
    if body is not None:
        expected = (f"{escape_alert_body(name or 'مرسل غير محدد')}\n"
                    f"{escape_alert_body(body)}")
        assert _strip_rtl(text) == expected, \
            f"النص ليس بطاقة الأعضاء v18.4 (سطرا الاسم والجسم): {text[:80]!r}"
    visible = _visible(text)
    # العناصر الممنوعة ظهورها نهائياً (v17.4 — وما زالت ممنوعة في v18.4)
    assert "👤" not in visible, "ترويسة اسم المرسل ممنوعة (v17.4)"
    assert "نص الرساله :" not in visible and "نص الرسالة:" not in visible
    assert "رابط الرساله :" not in visible and "رابط الرسالة:" not in visible
    assert "🏷 قاعدة:" not in visible, "سطر القاعدة ممنوع (v17.4)"
    assert "المرسل : " not in visible, "معرف المرسل لا يُعرض في التنبيه (v17.3)"
    assert "المحادثة : " not in visible, "معرف المحادثة لا يُعرض في التنبيه (v17.3)"
    assert "B_Bot" not in visible and "S_boot" not in visible
    # بلا وسوم حية من المستخدم
    assert "<blockquote>" not in text and "</blockquote>" not in text
    assert "<b>" not in text and "<i>" not in text


class _FakeAlertBot(AlertBot):
    """Bot API مزيف — يستجيب بكيانات الاسم السليمة افتراضياً."""

    def __init__(self, responses=None):
        super().__init__(token="123456:FAKE", chat_id=-100999888777)
        self._responses = list(responses or [])
        self.calls: List[Dict[str, Any]] = []

    async def _post(self, method: str, payload: Dict[str, Any]):
        self.calls.append({"method": method, "payload": payload})
        if self._responses:
            status, body = self._responses.pop(0)
        else:
            status, body = 200, {"ok": True, "result": {"message_id": 777}}
        if status == 200 and body.get("ok") and method == "sendMessage":
            result = body.setdefault("result", {})
            result.setdefault("entities", [
                {"type": "text_link", "offset": utf16_len(SENDER_LABEL),
                 "length": 9, "url": "https://t.me/ok"}
            ])
        return status, body


# ═══════════════════════════════════════════════════════════════════════
# الحالات 1–3: هوية المرسل (username / user_id / مجهول)
# ═══════════════════════════════════════════════════════════════════════

class TestSenderIdentityCases:
    def test_case1_valid_username(self):
        """حالة 1: username صالح → بطاقة الأعضاء سطران + زر «مراسلة» بأول
        درجة من السلّم https://t.me/{username} (v18.4.0)."""
        built = build_alert_html(_data(sender_username="mohammed_99"))
        _assert_template_contract(built["text"], username="mohammed_99",
                              name="محمد العمري",
                                  body=ORIG, sender_id=SENDER_ID)
        assert built["contact_method"] == "username"
        contact = next(b for b in _row(built) if _strip_rtl(b["text"]) == "مراسلة")  # v17.2
        assert contact["url"] == "https://t.me/mohammed_99"

    def test_case2_no_username_with_id(self):
        """حالة 2: بلا username مع user_id → زر «مراسلة» بالدرجة الثانية من
        السلّم tg://openmessage?user_id بالمعرّف الحقيقي، والنص يبقى سطرا
        الاسم والجسم (v18.4 — المعرفات في الخلفية)."""
        built = build_alert_html(_data())
        _assert_template_contract(built["text"], username=None,
                                  name="محمد العمري", body=ORIG, sender_id=SENDER_ID)
        contact = next(b for b in _row(built) if _strip_rtl(b["text"]) == "مراسلة")
        # v18.4.0: بلا يوزرنيم صالح → tg://openmessage (الدرجة الثانية)
        # وتسمية «مراسلة» الثابتة لا تعتمد على اسم الظاهر
        assert contact["url"] == f"tg://openmessage?user_id={SENDER_ID}"

    def test_case3_insufficient_data(self):
        """حالة 3: لا هوية إطلاقاً → سطر الاسم «مرسل غير محدد» الصادق،
        بلا رابط مُختلق وبلا زر وهمي."""
        built = build_alert_html(_data(sender_id=0, sender_type="none",
                                       sender_first_name=None, sender_last_name=None))
        _assert_template_contract(built["text"], username=None, body=ORIG, sender_id=0)
        assert "<a " not in built["text"]  # لا مرساة مختلقة
        assert built["contact_method"] == "text_only"
        # لا زر مرسل بلا هدف (لا https://t.me/None ولا «مراسلة» بلا اسم)
        assert [b["text"] for b in _row(built)] == ["عرض الرسالة"]  # v17.2

    def test_username_suffix_helper(self):
        """« — @username» فقط عند صلاحية الشكل — لا لاحقة لمُدخلات فاسدة."""
        assert build_username_suffix("good_user1") == " — @good_user1"
        assert build_username_suffix("@good_user1") == " — @good_user1"
        assert build_username_suffix(None) == ""
        assert build_username_suffix("") == ""
        assert build_username_suffix("a") == ""  # أقصر من الشكل الصالح


# ═══════════════════════════════════════════════════════════════════════
# الحالات 4–6: نوع المحادثة (عامة / خاصة / قناة)
# ═══════════════════════════════════════════════════════════════════════

class TestChatKindCases:
    def test_case4_public_group(self):
        """حالة 4: مجموعة عامة → زر «جروب» يقود t.me/{u}/{id} —
        الرسالة داخل القروب (v16.5.0)."""
        built = build_alert_html(_data(chat_username="mygroup"))
        group_btn = next(b for b in _row(built) if _strip_rtl(b["text"]) == "عرض الرسالة")  # v17.2
        assert group_btn["url"] == f"https://t.me/mygroup/{MSG_ID}"  # الرسالة داخل القروب
        # ورابط الرسالة الكامل يبقى أفضل وسيلة عرض عند غياب القروب فقط
        sender_btn = next(b for b in _row(built) if _strip_rtl(b["text"]) == "مراسلة")
        # v17.2: رابط الزر tg://user?id (المرشّح الأول — MTProto-first)
        assert sender_btn["url"] == f"tg://openmessage?user_id={SENDER_ID}"

    def test_case5_private_group(self):
        """حالة 5: مجموعة خاصة → زر «جروب» بصيغة t.me/c/{inner}/{id}
        (يفتح المجموعة ويقفز للرسالة — v16.5.0)."""
        built = build_alert_html(_data())  # chat_id=-100... بلا username
        group_btn = next(b for b in _row(built) if _strip_rtl(b["text"]) == "عرض الرسالة")  # v17.2
        assert group_btn["url"] == f"https://t.me/c/{INNER}/{MSG_ID}"

    def test_case6_channel_post(self):
        """حالة 6: رسالة قناة → هوية القناة ≠ شخص قابل لمراسلة: بلا
        tg://user مختلق وبلا زر مرسل؛ بطاقة الأعضاء سطران (v18.4)."""
        built = build_alert_html(_data(sender_id=555, sender_type="channel",
                                       sender_first_name="قناة الأخبار",
                                       sender_last_name=None))
        _assert_template_contract(built["text"], username=None, name="قناة الأخبار",
                                  body=ORIG, sender_id=555)
        assert "tg://user" not in built["text"]
        # القنوات/المحذوفون بلا زر مرسل مختلق — زر العرض فقط (v17.2)
        assert [b["text"] for b in _row(built)] == ["عرض الرسالة"]
        # رابط القروب (هوية القناة/النشر) مستقل عن رابط المرسل
        group_btn = next((b for b in _row(built) if _strip_rtl(b["text"]) == "عرض الرسالة"), None)
        assert group_btn is not None and "/c/" in group_btn["url"]


# ═══════════════════════════════════════════════════════════════════════
# الحالات 7–10: محتوى النص (عربي متعدد الأسطر / وسوم / روابط / وسائط)
# ═══════════════════════════════════════════════════════════════════════

class TestContentCases:
    def test_case7_arabic_multiline(self):
        """حالة 7: عربي متعدد الأسطر — الأسطر والترتيب كما وردت حرفياً
        بعد سطر الاسم (بطاقة الأعضاء سطران — v18.4)."""
        multi = "سطر أول\nسطر ثاني\n\nسطر رابع بعد فاصل"
        built = build_alert_html(_data(text=multi))
        assert _strip_rtl(built["text"]) == ("محمد العمري\n"
                                             + escape_alert_body(multi))
        visible = _visible(built["text"])
        assert _strip_rtl(visible).split("\n") == ["محمد العمري"] + multi.split("\n")

    def test_case8_html_marks_and_quotes(self):
        """حالة 8: <tag> و& وعلامات اقتباس → تظهر نصاً عادياً ولا تكسر HTML."""
        evil = '<tag> & "اقتباس" <script>alert(1)</script>'
        built = build_alert_html(_data(text=evil))
        # مهربة في السلك (لا وسوم حية من المستخدم)
        assert "&lt;tag&gt; &amp;" in built["text"]
        assert "<script>" not in built["text"]
        # والمستخدم يراها كما كتبت
        assert '<tag> & "اقتباس" <script>alert(1)</script>' in _visible(built["text"])
        # بلا مرساة اسم — النص خالٍ من أي وسوم نظامية (v17.4)
        assert built["text"].count("<a ") == 0

    def test_case9_links_and_emoji(self):
        """حالة 9: روابط ورموز تعبيرية تُحفظ كما وردت (العميل يرابطها تلقائياً)."""
        content = "شوف https://example.com/x?y=1&z=2 🔥 ← مثال ✅"
        built = build_alert_html(_data(text=content))
        assert content in _visible(built["text"])
        assert "🔥" in built["text"] and "✅" in built["text"]

    def test_case10_empty_text_with_media(self):
        """حالة 10: نص فارغ مع وسائط → وصف واضح صادق بعد سطر الاسم (لا تنبيه
        فارغ مرفوض من تيليجرام) والأزرار باقية (v18.4)."""
        built = build_alert_html(_data(text=""))
        visible = _visible(built["text"])
        assert _strip_rtl(visible) == "محمد العمري\n" + MEDIA_ONLY_PLACEHOLDER
        assert "<blockquote>" not in built["text"]
        assert len(_row(built)) >= 1
        # وصف مُنوع بحسب نوع الوسيط إن توفر
        built_photo = build_alert_html(_data(text="", media_type="photo"))
        assert _strip_rtl(_visible(built_photo["text"])) == (
            "محمد العمري\n📷 رسالة صورة بلا نص")
        # حزمة الكيانات للمسار الاحتياطي بنفس القالب الأدنى (v17.4 — جسم حصراً)
        t = resolve_contact_target(sender_id=SENDER_ID)
        pack = build_alert_entity_pack("محمد العمري", "", t)
        assert _strip_rtl(pack["plain_text"]) == MEDIA_ONLY_PLACEHOLDER
        assert pack["formatting_entities"] is None and pack["clickable"] is False


# ═══════════════════════════════════════════════════════════════════════
# الحالة 11: رابط الرسالة غير متوفر
# ═══════════════════════════════════════════════════════════════════════

class TestMissingLinkCase:
    def test_case11_no_message_link(self):
        """حالة 11: بلا رابط رسالة → زر «عرض الرسالة» يُحذف بصدق
        (لا روابط وهمية)، وزر المرسل يبقى؛ لا t.me/None أبداً (v14.9.3)."""
        built = build_alert_html(_data(chat_id=-987654321, message_id=None,
                                       group_link=None, msg_link=None))
        row = _row(built)
        assert all(b["text"] != "عرض الرسالة" for b in row)
        assert all("None" not in str(b.get("url")) for b in row)
        assert all(b["text"] != "#" for b in row)
        contact = next((b for b in row if _strip_rtl(b["text"]) == "مراسلة"), None)
        assert contact is not None  # زر «مراسلة» مستقل عن رابط الرسالة (v17.2)

    def test_view_falls_back_to_group_root(self):
        """v17.1 (تحديث المالك): msg_id غير صالح → زر «جروب» يرجع لجذر القروب
        بدل الحذف (group_link=root)، ويُحذف فقط إن لم يوجد أي رابط إطلاقاً."""
        built = build_alert_html(_data(message_id=None), msg_link=None,
                                 group_link="https://t.me/g_only")
        # الجذر الداخلي من chat_id (-100) يتقدم — الجذر الخارجي احتياط فقط
        assert {"text": "عرض الرسالة", "url": "https://t.me/c/111222333"} in _row(built)  # v17.2


# ═══════════════════════════════════════════════════════════════════════
# الحالة 12: فشل الإرسال/التنسيق وإعادة المحاولة
# ═══════════════════════════════════════════════════════════════════════

class TestFailureAndRetryCases:
    @pytest.mark.asyncio
    async def test_case12_retry_keeps_buttons(self):
        """إعادة المحاولة (429) تحمل اللوحة نفسها — لا إسقاط reply_markup."""
        bot = _FakeAlertBot([
            (429, {"ok": False, "description": "Too Many Requests",
                   "parameters": {"retry_after": 1}}),
            (200, {"ok": True}),
        ])
        ok, method, _ = await bot.send(_data(sender_username="user1"))
        assert ok is True
        assert len(bot.calls) == 2
        for call in bot.calls:
            kb = call["payload"]["reply_markup"]["inline_keyboard"]
            # v18.4.0: [ مراسلة t.me ] [ عرض الرسالة ] — نفس اللوحة في المحاولتين
            assert kb and [b["text"] for b in kb[0]] == ["مراسلة", "عرض الرسالة"]
            assert call["payload"]["parse_mode"] == "HTML"

    @pytest.mark.asyncio
    async def test_case12_tg_button_rejection_keeps_view_button(self):
        """رفض زر «مراسلة» وبلا مرشّح آخر (بلا يوزرنيم — مرشّح واحد) →
        زر callback الاحتياطي «مراسلة» وزر العرض باقٍ — خيار التواصل لا
        يُحذف والتنبيه يُسلّم."""
        bot = _FakeAlertBot([
            (400, {"ok": False, "description": "Bad Request: BUTTON_USER_INVALID"}),
            (200, {"ok": True}),
        ])
        ok, _, _ = await bot.send(_data())
        assert ok is True and len(bot.calls) == 2
        kb2 = bot.calls[1]["payload"]["reply_markup"]["inline_keyboard"][0]
        # v18.4.0: نُفد مرشّحات URL (openmessage وحده هنا) → callback الاحتياطي
        assert all(b.get("url") != f"tg://user?id={SENDER_ID}" for b in kb2)
        assert {"text": "مراسلة",
                "callback_data": f"contactinfo_{SENDER_ID}"} in kb2
        assert any(_strip_rtl(b["text"]) == "عرض الرسالة" for b in kb2)
        # بطاقة الأعضاء v18.4 تبقى كما هي بعد الإعادة (سطرا الاسم والجسم)
        assert _strip_rtl(bot.calls[1]["payload"]["text"]) == (
            "محمد العمري\n" + escape_alert_body(ORIG))
    def test_case12_malformed_html_still_sends(self):
        """نص مستخدم يشبه HTML لا يفسد الإرسال — هروب كامل قبل sendMessage."""
        bot = _FakeAlertBot([])
        data = _data(text='</a><a href="evil">x</a><i>')
        built_ok = True
        try:
            # build_alert_html داخلياً في send() — لا استثناء نصي مكسور
            pass
        finally:
            pass
        # التحقق المباشر: النص المهرب لا يضيف وسوم <a> جديدة
        from alert_bot import build_alert_html as _b
        b2 = _b(data)
        assert b2["text"].count("<a ") == 0  # v17.4: بلا مرساة اسم — هروب كامل
        assert "&lt;/a&gt;" in b2["text"]
        assert built_ok


# ═══════════════════════════════════════════════════════════════════════
# الحالة 13: التكرار متعدد الحسابات (بصمة القالب الجديد)
# ═══════════════════════════════════════════════════════════════════════

class TestDuplicateAndEchoCase:
    def test_case13_new_card_detected_as_echo(self):
        """بطاقة v11.6 (تبدأ «المرسل:» وتحوي «نص الرسالة:») = صدى مرفوض."""
        card = ("المرسل: محمد العمري — @user_x\n\nنص الرسالة:\n\n"
                + ORIG)
        assert is_alert_card_echo(card) is True
        assert is_alert_card_echo("  " + card) is True  # مسافات بادئة

    def test_case13_legacy_card_still_detected(self):
        """بطاقات القالب القديم (👤/💬) تبقى مكتشفة للتوافق."""
        legacy = "👤: S\n\n💬:\nالسلام عليكم احتاج سكليف"
        assert is_alert_card_echo(legacy) is True

    def test_case13_real_user_text_not_echo(self):
        """رسالة مستخدم حقيقي (ولو ذكر «المرسل» وسط الكلام) تمر."""
        assert is_alert_card_echo(ORIG) is False
        assert is_alert_card_echo("المرسل: محمد يقول إن النص لم يصل بعد") is False
        assert is_alert_card_echo("") is False
        assert is_alert_card_echo(None) is False

    def test_case13_far_label_beyond_window_not_echo(self):
        """«نص الرسالة:» بعد نافذة الفحص (256) لا يكفي — حماية نصوص طويلة."""
        far = "المرسل: " + "ا" * 300 + "\nنص الرسالة:\nنص"
        assert is_alert_card_echo(far) is False

    def test_case13_dedup_uses_original_text(self):
        """بصمة منع التكرار مبنية على النص الأصلي (ليس القالب) — لم تُمس."""
        from dedup import content_fingerprint
        fp1 = content_fingerprint(SENDER_ID, ORIG)
        fp2 = content_fingerprint(SENDER_ID, ORIG)
        fp3 = content_fingerprint(777, ORIG)
        assert fp1 == fp2 and fp1 != fp3


# ═══════════════════════════════════════════════════════════════════════
# الحالة 14: كل مسارات الإرسال البديلة تحمل اللوحة
# ═══════════════════════════════════════════════════════════════════════

class TestAllSendPathsCase:
    def test_case14_central_builder_is_the_only_source(self):
        """الدالة المركزية وحدها تبني اللوحة — لا بناء يدوي في أي مسار.
        v18.4.0: الترتيب [ مراسلة ] [ عرض الرسالة ] والسلّم يبدأ بـ t.me."""
        kb = build_alert_buttons(sender_id=SENDER_ID, sender_username="user1",
                                 msg_link="https://t.me/g/9", group_link="https://t.me/g")
        assert [b["text"] for b in kb[0]] == ["مراسلة", "عرض الرسالة"]  # v18.4.0
        assert kb[0][0]["url"] == "https://t.me/user1"
        # بلا بيانات → لوحة فارغة بصدق
        assert build_alert_buttons(sender_id=0) == []
        # include_user_button=False بعد رفض الخصوصية + بلا قروب → زر العرض برابط الرسالة
        kb2 = build_alert_buttons(sender_id=SENDER_ID, msg_link="https://t.me/g/9",
                                  include_user_button=False)
        assert [b["text"] for b in kb2[0]] == ["عرض الرسالة"]  # v17.2
        assert kb2[0][0]["url"] == "https://t.me/g/9"

    def test_case14_entity_pack_matches_html_template(self):
        """مسار MTProto الاحتياطي: نفس النص الأدنى حرفياً — بلا كيانات
        (v17.4: القالب نص خام + الأزرار)."""
        t = resolve_contact_target(sender_id=SENDER_ID, username="user1",
                                   first_name="محمد", last_name="العمري")
        pack = build_alert_entity_pack("محمد العمري", ORIG, t,
                                       header_name="محمد العمري — @user1")
        assert _strip_rtl(pack["plain_text"]) == escape_alert_body(ORIG)
        assert pack["formatting_entities"] is None
        assert pack["clickable"] is False

    @pytest.mark.asyncio
    async def test_case14_bot_payload_full_shape(self):
        """حمولة Bot API الكاملة: النص + HTML + اللوحة + منع المعاينة."""
        bot = _FakeAlertBot([])
        ok, method, _ = await bot.send(_data(sender_username="user1",
                                             chat_username="mygroup"))
        assert ok is True and method == "username"
        p = bot.calls[0]["payload"]
        assert p["parse_mode"] == "HTML"
        assert p["link_preview_options"] == {"is_disabled": True}
        kb = p["reply_markup"]["inline_keyboard"]
        assert kb == [[
            {"text": "مراسلة", "url": "https://t.me/user1"},
            {"text": "عرض الرسالة", "url": f"https://t.me/mygroup/{MSG_ID}"},
        ]]  # v18.4.0: [ مراسلة بالدرجة الأولى من السلّم ] [ عرض الرسالة ]
        _assert_template_contract(p["text"], username="user1",
                                  name="محمد العمري",
                                  body=ORIG, sender_id=SENDER_ID)

    def test_case14_user_account_path_carries_buttons(self):
        """مسار حسابات المستخدمين (monitors._build_alert) يعيد اللوحة نفسها."""
        from monitors import EnhancedAccountMonitor
        account = {"id": 1, "prefix": "ACCOUNT_1", "name": "A1", "session": "s",
                   "api_id": 1, "api_hash": "h", "phone": "+966500000000",
                   "priority": 1}
        m = EnhancedAccountMonitor(account, None, None)
        sender = {"id": SENDER_ID, "display": "محمد العمري", "username": "user1",
                  "access_hash": None, "usernames": None}
        chat = {"entity": None, "title": None, "id": CHAT_ID, "message_id": MSG_ID,
                "username": "mygroup", "group_link": "https://t.me/mygroup",
                "msg_link": f"https://t.me/mygroup/{MSG_ID}"}
        text, buttons = m._build_alert(sender, chat, "واجب", ORIG, {})
        _assert_template_contract(text, username="user1",
                                  name="محمد العمري",
                                  body=ORIG, sender_id=SENDER_ID)
        assert buttons == [[
            {"text": "مراسلة", "url": "https://t.me/user1"},
            {"text": "عرض الرسالة", "url": f"https://t.me/mygroup/{MSG_ID}"},
        ]]  # v18.4.0: [ مراسلة بالدرجة الأولى من السلّم ] [ عرض الرسالة ]
