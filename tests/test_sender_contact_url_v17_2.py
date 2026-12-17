"""الميزة الإلزامية v17.2 — رابط تواصل ديناميكي مع مرسل كل تنبيه.

المواصفة (طلب المالك) — محدثة لمواصفة «بطاقة التنبيه (2026-12-17)» v18.4.0:
  1. الدالة المركزية الموحدة build_sender_contact_url(sender_id, username=None):
       username صالح → https://t.me/USERNAME (بلا @، الشكل يُتحقق)
       بلا username  → tg://user?id=USER_ID
       بيانات ناقصة  → لا رابط وهمي، لا معرف افتراضي، السبب يُسجَّل.
     موحدة لكل مسارات إرسال التنبيهات — لا تكرار منطق الروابط.
  2. سلّم زر «مراسلة» (v18.4.0 — يلغي حصرية v17.9) عبر contact_candidates:
       (a) https://t.me/{username} عند يوزرنيم صالح نشط،
       (b) وإلا tg://openmessage?user_id={USER_ID} بالمعرّف الحقيقي،
       (c) وإلا زر callback الاحتياطي «مراسلة» (نافذة «لا تتوفر وسيلة
           مراسلة لهذا المرسل») — لا يُختلق رابط أبداً.
  3. ترتيب الأزرار المعتمد v18.4.0: [ مراسلة ] [ عرض الرسالة ] —
     زر «مراسلة» لا يعتمد على اسم المرسل الظاهر (حرف واحد/مختصر/غير متوفر).
  4. بطاقة الأعضاء v18.4.0 = سطران وزران: سطر الاسم («أحمد الزهراني
     (كذاب)» — القوسان فقط عند تصنيف مشرفين) + النص الأصلي حرفياً.
     بلا إيموجي ولا وقت ولا حالة ولا رقم طلب ولا حقول إدارية ولا سطر ID.
  5. حفظ وعرض: الاسم المعروض، Username إن وجد، User ID، رابط التواصل،
     رابط الرسالة الأصلية، معرف المجموعة/القناة — بلا قيم وهمية @None/@Unknown.
  6. S_boot وB_Bot ممنوعان من نص التنبيه/الترويسة/بيانات المرسل المعروضة
     (أسماء جهات إرسال/استقبال — ليست بيانات الرسالة الأصلية).
  7. توافق تيليجرام: روابط رسمية فقط (https://t.me وtg://openmessage في
     سلّم «مراسلة» v18.4.0)؛ لا خلط معرف المجموعة بمعرف المستخدم؛
     الخصوصية حد خارجي (سلّم BUTTON_USER_*).
  8. الاختبارات الإلزامية: مصفوفة الحالات 1-10 هنا (آلياً بالكامل)؛
     الحالتان 11 (Android) و12 (Desktop) تتطلبان عميل تيليجرام حقيقياً —
     تُوثَّق يدوياً (لا يمكن أتمتتها في بيئة الاختبار دون شبكة/أجهزة).

كل التفاعلات شبكية مُزيفة — لا اتصال بالشبكة إطلاقاً.
"""

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest
from contact_target import strip_alert_direction_marks as _strip_rtl  # v17.8 RTL compat

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import alert_bot as ab
from alert_bot import (
    BTN_CONTACT,
    BTN_GROUP,
    BTN_VIEW,
    build_alert_buttons,
    build_alert_html,
    _emit_alert_log,
)
from contact_target import build_alert_entity_pack, escape_alert_body
from message_context import (
    build_sender_contact_url,
    contact_candidates,
    is_forbidden_identity_name,
)

# v18.4.0 (بطاقة التنبيه): سطر اسم بطاقة الأعضاء — من الوحدة المنطقية
# الخالصة supervisor_card (نفس المصدر الذي يستخدمه build_alert_html).
from supervisor_card import member_name_line as _member_name_line

# أمثلة المواصفة الحرفية
SPEC_USERNAME = "NADA_SALEH_AL_ATEEQ2"
SPEC_USERNAME_ID = 5852068780
SPEC_ID_ONLY = 2046424818
SPEC_CHAT = "KFU_P5"
SPEC_MSG_ID = 160721
SPEC_CHAT_ID = -1001234567890
# v17.4: نص الرسالة الأصلي المرجعي — التنبيه = نصه الحرفي (مُهرَّب)
SPEC_TEXT = "عندي عرض مشروع ناجح ومضمون"


def _expected_card_text(display: str, body: str = SPEC_TEXT) -> str:
    """v18.4: نص بطاقة الأعضاء = سطر الاسم + سطر النص الأصلي (سطران).

    تُعاد بدون محارف تثبيت الاتجاه (strip لوسوم RTL v17.8) — المحتوى
    الظاهر فقط. بلا تصنيف مشرفين في هذه المصفوفة → القوسان لا يظهران.
    """
    return f"{_member_name_line(display, '', 'full')}\n{escape_alert_body(body)}"


def _row_of(built: Dict[str, Any]) -> List[Dict[str, Any]]:
    kb = built.get("buttons") or []
    return list(kb[0]) if kb else []


def _contact_btn(built: Dict[str, Any]) -> Dict[str, Any]:
    for b in _row_of(built):
        if b.get("text") == BTN_CONTACT:
            return b
    return {}


def _view_btn(built: Dict[str, Any]) -> Dict[str, Any]:
    for b in _row_of(built):
        if b.get("text") == BTN_VIEW:
            return b
    return {}


def _data(**over: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "sender_id": SPEC_USERNAME_ID,
        "sender_username": SPEC_USERNAME,
        "sender_display": "ام تهاني",
        "chat_id": SPEC_CHAT_ID,
        "message_id": SPEC_MSG_ID,
        "chat_username": SPEC_CHAT,
        "text": "عندي عرض مشروع ناجح ومضمون",
    }
    base.update(over)
    return base


def _visible(text: str) -> str:
    """النص كما يراه المستخدم — نزع وسوم HTML وحل الكيانات المهربة (v17.3)."""
    import html as _h
    import re as _re
    return _h.unescape(_re.sub(r"<[^>]+>", "", text))


# ════════════════════════════════════════════════════════════════════════
# 1) الدالة المركزية الموحدة — الحالات الثلاث
# ════════════════════════════════════════════════════════════════════════

class TestBuildSenderContactUrl:
    def test_case1_valid_username_wins(self):
        """الحالة 1: username صالح → https://t.me/USERNAME بلا @."""
        assert build_sender_contact_url(
            SPEC_USERNAME_ID, "@" + SPEC_USERNAME
        ) == f"https://t.me/{SPEC_USERNAME}"

    def test_case1_username_even_without_id(self):
        """الحالة 1: يوزرنيم صالح يكفي — المعرف غير مطلوب لبناء الرابط."""
        assert build_sender_contact_url(
            0, SPEC_USERNAME
        ) == f"https://t.me/{SPEC_USERNAME}"

    def test_case2_no_username_numeric_id(self):
        """الحالة 2: بلا username → tg://user?id=USER_ID (مثال المواصفة)."""
        assert build_sender_contact_url(
            SPEC_ID_ONLY, None
        ) == f"tg://user?id={SPEC_ID_ONLY}"

    def test_case2_invalid_username_falls_to_id(self):
        """username غير صالح + معرف صالح → tg://user?id (لا اختلاق يوزرنيم)."""
        assert build_sender_contact_url(
            SPEC_ID_ONLY, "not valid user!"
        ) == f"tg://user?id={SPEC_ID_ONLY}"

    def test_case3_incomplete_data_no_fake_link(self):
        """الحالة 3: لا معرف صالح ولا يوزرنيم صالح → None — لا رابط وهمي."""
        assert build_sender_contact_url(0, None) is None
        assert build_sender_contact_url(None, None) is None
        assert build_sender_contact_url("", "") is None
        assert build_sender_contact_url(-5, "@@") is None
        assert build_sender_contact_url(0, "bad name!") is None

    def test_case3_reason_logged(self, caplog):
        """الحالة 3: سبب عدم توفر الرابط يُسجَّل في اللوغ."""
        import logging
        with caplog.at_level(logging.INFO, logger="message_context"):
            build_sender_contact_url(0, None)
        assert any("no sender contact url" in r.message for r in caplog.records)

    def test_string_id_accepted(self):
        """المعرف نصي رقمي حقيقي يُقبل (بيانات محفوظة قد تأتي نصاً)."""
        assert build_sender_contact_url("2046424818", "") == \
            f"tg://user?id={SPEC_ID_ONLY}"

    def test_never_returns_openmessage(self):
        """tg://openmessage ليست صيغة مضمونة — لا نتائج الدالة المركزية أبداً."""
        for uid, uname in ((SPEC_ID_ONLY, None), (SPEC_USERNAME_ID, SPEC_USERNAME)):
            url = build_sender_contact_url(uid, uname)
            assert url is None or not url.startswith("tg://openmessage")


# ════════════════════════════════════════════════════════════════════════
# 2) المصدر الوحيد — contact_candidates وcontact_target عبر الدالة المركزية
# ════════════════════════════════════════════════════════════════════════

class TestSingleSourceLadder:
    def test_ladder_username_first_then_openmessage(self):
        """v18.4.0: سلّم المراسلة — t.me/{username} أولاً عند يوزرنيم صالح
        نشط، ثم tg://openmessage?user_id بالمعرّف الحقيقي (يلغي حصرية
        v17.9 — المساران معاً في القائمة بترتيب المواصفة)."""
        cands = contact_candidates(SPEC_USERNAME_ID, [SPEC_USERNAME], False)
        assert cands == [
            f"https://t.me/{SPEC_USERNAME}",
            f"tg://openmessage?user_id={SPEC_USERNAME_ID}",
        ]
    def test_ladder_id_only(self):
        cands = contact_candidates(SPEC_ID_ONLY, [], False)
        assert cands == [f"tg://openmessage?user_id={SPEC_ID_ONLY}"]
    def test_ladder_deleted_hidden_channel_empty(self):
        """محذوف/مخفي/هوية قناة → [] — لا مرشح إطلاقاً."""
        assert contact_candidates(SPEC_ID_ONLY, [SPEC_USERNAME], True) == []
        assert contact_candidates(SPEC_ID_ONLY, [SPEC_USERNAME], False,
                                  sender_type="channel") == []
        assert contact_candidates(SPEC_ID_ONLY, [SPEC_USERNAME], False,
                                  sender_type="deleted") == []

    def test_ladder_no_id_no_username_empty(self):
        """sender_id<=0 وبلا يوزرنيم صالح → [] (الحالة 3)."""
        assert contact_candidates(0, [], False) == []
        assert contact_candidates(0, ["bad user!"], False) == []

    def test_ladder_username_only_without_id(self):
        """v18.4.0: بلا معرّف تيليجرام حقيقي → لا رابط إطلاقاً حتى مع
        يوزرنيم صالح — no_valid_sender_id يسبق السلّم (لا يوزرنيم وهمي
        ولا بديل؛ زر callback الاحتياطي يتكفل بالتواصل عند الضغط)."""
        assert contact_candidates(0, [SPEC_USERNAME], False) == []
    def test_contact_target_uses_central_function(self):
        """resolve_contact_target: selected_url يعكس الزر الفعلي (v17.9:
        openmessage أولاً) وتبقى الحقول الأخرى بيانات للتوافق واللوج."""
        from contact_target import resolve_contact_target
        t = resolve_contact_target(sender_id=SPEC_ID_ONLY, username=None)
        assert t.user_id_url == f"tg://user?id={SPEC_ID_ONLY}"
        assert t.openmessage_url == f"tg://openmessage?user_id={SPEC_ID_ONLY}"
        assert t.selected_url == f"tg://openmessage?user_id={SPEC_ID_ONLY}"
        t2 = resolve_contact_target(sender_id=SPEC_USERNAME_ID, username=SPEC_USERNAME)
        assert t2.username_url == f"https://t.me/{SPEC_USERNAME}"
        assert t2.selected_url == f"tg://openmessage?user_id={SPEC_USERNAME_ID}"
class TestMandatoryButtons:
    def test_labels_and_order(self):
        """الترتيب المعتمد v18.4.0 (مواصفة بطاقة التنبيه):
        [ مراسلة ] [ عرض الرسالة ] — المراسلة أولاً على بطاقة الأعضاء."""
        built = build_alert_html(_data())
        row = _row_of(built)
        assert [b["text"] for b in row] == [BTN_CONTACT, BTN_VIEW]
        assert BTN_VIEW == "عرض الرسالة"
        assert BTN_CONTACT == "مراسلة"

    def test_contact_button_label_never_depends_on_display_name(self):
        """زر «مراسلة» لا يعتمد على اسم المرسل الظاهر (حرف واحد/مختصر)."""
        for name in ("F", "ام تهاني", "A" * 100, ""):
            built = build_alert_html(_data(sender_display=name))
            btn = _contact_btn(built)
            assert btn.get("text") == BTN_CONTACT

    def test_case1_contact_url_with_username(self):
        """v18.4.0: أول السلّم — https://t.me/{username} عند يوزرنيم صالح
        نشط (الدرجة الثانية tg://openmessage تُغطى في test_ladder_*)."""
        built = build_alert_html(_data())
        assert _contact_btn(built)["url"] == f"https://t.me/{SPEC_USERNAME}"
    def test_case2_contact_url_with_id_only(self):
        """v17.9: مثال الصيغة — tg://openmessage?user_id=2046424818."""
        built = build_alert_html(_data(sender_id=SPEC_ID_ONLY,
                                       sender_username=None))
        assert _contact_btn(built)["url"] == f"tg://openmessage?user_id={SPEC_ID_ONLY}"
    def test_case8_no_identity_no_contact_button_no_fake(self):
        """معرف مفقود/غير صالح + بلا يوزرنيم → لا زر مراسلة ولا رابط وهمي."""
        built = build_alert_html(_data(sender_id=0, sender_username=None))
        assert _contact_btn(built) == {}
        all_urls = [b.get("url") for b in _row_of(built)]
        assert all(not u or not u.startswith("tg://") for u in all_urls)

    def test_view_button_is_message_link(self):
        """«عرض الرسالة» يفتح رابط الرسالة الأصلية — v17.4: الرابط في الزر
        حصراً (لا يظهر نصاً في التنبيه)."""
        built = build_alert_html(_data())
        expected = f"https://t.me/{SPEC_CHAT}/{SPEC_MSG_ID}"
        assert _view_btn(built)["url"] == expected
        assert expected not in built["text"]  # v17.4: لا رابط ظاهر في النص

    def test_view_button_root_fallback_without_msg_id(self):
        """غياب msg_id → جذر القروب بدل الحذف (v17.1 محفوظ)."""
        built = build_alert_html(_data(message_id=0))
        assert _view_btn(built)["url"] == f"https://t.me/{SPEC_CHAT}"

    def test_view_button_deleted_without_any_link(self):
        """بلا أي رابط إطلاقاً → يُحذف الزر (لا روابط وهمية)."""
        built = build_alert_html(_data(
            message_id=0, chat_username=None, chat_id=12345))
        assert _view_btn(built) == {}

    def test_callback_fallback_button(self):
        """نُفدت المرشحات → زر callback «مراسلة» الاحتياطي (sid حقيقي)."""
        row = build_alert_buttons(
            sender_id=SPEC_ID_ONLY, sender_username=None,
            sender_type="deleted", force_contact_callback=True,
        )
        assert row[0][0]["text"] == BTN_CONTACT
        assert row[0][0]["callback_data"] == f"contactinfo_{SPEC_ID_ONLY}"

    def test_official_schemes_only(self):
        """توافق تيليجرام: روابط InlineKeyboardButton الرسمية فقط
        (v18.4.0: سلّم «مراسلة» = https://t.me ثم tg://openmessage?user_id
        + https://t.me لروابط العرض/الرسالة)."""
        for built in (
            build_alert_html(_data()),
            build_alert_html(_data(sender_id=SPEC_ID_ONLY, sender_username=None)),
            build_alert_html(_data(sender_id=0, sender_username=None)),
        ):
            for b in _row_of(built):
                u = b.get("url") or ""
                if u:
                    assert u.startswith(
                        ("https://t.me/", "tg://openmessage?user_id=")), \
                        f"non-official scheme: {u}"
class TestMandatorySenderMatrix:
    def test_case1_sender_with_username_and_id(self):
        """v18.4.0: بطاقة الأعضاء = سطر الاسم + النص الأصلي (سطران) —
        الهوية كلها في الخلفية (button_kwargs + الأزرار). السلّم:
        t.me/{username} أولاً عند يوزرنيم صالح نشط."""
        built = build_alert_html(_data())
        assert _strip_rtl(built["text"]) == _expected_card_text("ام تهاني")
        assert f"ID {SPEC_USERNAME_ID}" not in built["text"]
        assert built["button_kwargs"]["sender_id"] == SPEC_USERNAME_ID
        assert _contact_btn(built)["url"] == f"https://t.me/{SPEC_USERNAME}"
    def test_case2_sender_without_username_with_id(self):
        """v18.4.0: بلا يوزرنيم → الدرجة الثانية من السلّم
        tg://openmessage?user_id بالمعرّف الحقيقي."""
        built = build_alert_html(_data(sender_id=SPEC_ID_ONLY,
                                       sender_username=None))
        assert _strip_rtl(built["text"]) == _expected_card_text("ام تهاني")
        assert _contact_btn(built)["url"] == f"tg://openmessage?user_id={SPEC_ID_ONLY}"
    def test_case3_single_char_name(self):
        """اسم حرف واحد — بلا قيم وهمية؛ سطر الاسم يظهر كما هو (v18.4)."""
        built = build_alert_html(_data(sender_display="F", sender_username=None))
        assert _strip_rtl(built["text"]) == _expected_card_text("F")
        assert "ID " not in _visible(built["text"])
        assert "@None" not in built["text"] and "@Unknown" not in built["text"]
        assert _contact_btn(built)["url"] == f"tg://openmessage?user_id={SPEC_USERNAME_ID}"
    def test_case4_arabic_name(self):
        built = build_alert_html(_data(sender_display="ام تهاني",
                                       sender_username=None))
        assert _strip_rtl(built["text"]) == _expected_card_text("ام تهاني")
        assert _contact_btn(built)["url"] == f"tg://openmessage?user_id={SPEC_USERNAME_ID}"
    def test_case5_english_name(self):
        built = build_alert_html(_data(sender_display="Um Tahani",
                                       sender_username=None))
        assert _strip_rtl(built["text"]) == _expected_card_text("Um Tahani")
        assert _contact_btn(built)["url"] == f"tg://openmessage?user_id={SPEC_USERNAME_ID}"
    def test_case6_username_letters_digits_underscore(self):
        """v18.4.0: يوزرنيم صالح نشط → رابط t.me/{username} أول السلّم
        (اليوزرنيم أصبح شرط الدرجة الأولى في المواصفة الجديدة)."""
        for u in ("NADA_SALEH_AL_ATEEQ2", "qiiwuii", "user_99X"):
            built = build_alert_html(_data(sender_username=u))
            assert _contact_btn(built)["url"] == f"https://t.me/{u}"
    def test_case7_missing_or_invalid_username(self):
        """يوزرنيم مفقود/غير صالح → لا درجة t.me — tg://openmessage بالمعرّف
        الحقيقي (بلا @None/@Unknown ولا يوزرنيم مُختلَق)."""
        built = build_alert_html(_data(sender_username=None))
        assert _strip_rtl(built["text"]) == _expected_card_text("ام تهاني")
        assert "@None" not in built["text"]
        built2 = build_alert_html(_data(sender_username="bad user!"))
        assert "@bad user!" not in built2["text"]
        assert _contact_btn(built2)["url"] == f"tg://openmessage?user_id={SPEC_USERNAME_ID}"
    def test_case8_missing_or_invalid_id(self):
        built = build_alert_html(_data(sender_id=0, sender_username=None))
        # v17.3: بلا معرف → لا زر مراسلة ولا أي معرف مُختلَق معروض
        assert "ID " not in _visible(built["text"])
        assert _contact_btn(built) == {}

    def test_case9_two_senders_two_links(self):
        """تنبيهان من شخصين مختلفين → رابطان مختلفان من السلّم حسب هوية
        كل مرسل (t.me باليوزرنيم أو openmessage بالمعرّف الحقيقي)."""
        b1 = build_alert_html(_data())
        b2 = build_alert_html(_data(sender_id=999887766,
                                    sender_username=None))
        assert _contact_btn(b1)["url"] == f"https://t.me/{SPEC_USERNAME}"
        assert _contact_btn(b2)["url"] == "tg://openmessage?user_id=999887766"
        assert _contact_btn(b1)["url"] != _contact_btn(b2)["url"]
    def test_case10_same_sender_twice_same_binding(self):
        """تنبيهان من الشخص نفسه → نفس بيانات المرسل الصحيحة في كل تنبيه
        (نفس أول درجة من السلّم — الربط عبر الخلفية/الأزرار)."""
        b1 = build_alert_html(_data(message_id=1))
        b2 = build_alert_html(_data(message_id=2))
        assert _contact_btn(b1)["url"] == _contact_btn(b2)["url"]
        assert _contact_btn(b1)["url"] == f"https://t.me/{SPEC_USERNAME}"
        assert b1["button_kwargs"]["sender_id"] == SPEC_USERNAME_ID
        assert b2["button_kwargs"]["sender_id"] == SPEC_USERNAME_ID
class TestSenderIdentityPreserved:
    def test_card_shows_name_username_id_link_chat(self):
        """حفظ داخلي كامل: الاسم + Username + المعرفات + رابط الرسالة —
        v18.4.0: بطاقة الأعضاء تعرض سطر الاسم حصراً (بلا يوزرنيم ولا ID
        ولا معرف المحادثة) + النص الأصلي حرفياً؛ باقي الهوية في الخلفية
        (button_kwargs/الأزرار/قاعدة البيانات)."""
        built = build_alert_html(_data())
        t = built["text"]
        # v18.4: سطر الاسم ثم النص الأصلي حرفياً (سطران حصراً)
        assert _strip_rtl(t) == _expected_card_text("ام تهاني")
        assert "@NADA_SALEH_AL_ATEEQ2" not in t    # بلا يوزرنيم ظاهر
        assert f"ID {SPEC_USERNAME_ID}" not in t   # بلا عرض ID
        assert "المحادثة : " not in t              # بلا عرض معرف المحادثة
        # والخلفية تحمل المعرفات كاملة (button_kwargs — مصدر الأزرار والسجل)
        assert built["button_kwargs"]["sender_id"] == SPEC_USERNAME_ID
        assert built["msg_link"] == f"https://t.me/{SPEC_CHAT}/{SPEC_MSG_ID}"

    def test_card_without_username_shows_name_and_id_naturally(self):
        """بلا username → سطر الاسم الظاهر بلا @None/@Unknown في النص ولا
        في القيم المشتقة."""
        built = build_alert_html(_data(sender_username=None))
        t = built["text"]
        assert _strip_rtl(t) == _expected_card_text("ام تهاني")
        assert "@None" not in t and "@Unknown" not in t
        assert "UNAVAILABLE" not in t and "NOT_APPLICABLE" not in t
        assert built["button_kwargs"]["sender_id"] == SPEC_USERNAME_ID

    def test_chat_id_line_absent_without_chat_id(self):
        built = build_alert_html(_data(chat_id=None))
        assert "المحادثة :" not in built["text"]

    def test_name_not_anchored_contact_via_button_ladder(self):
        """v18.4: بلا مرساة اسم في النص (سطر الاسم نص عادي) — الوصول للمرسل
        عبر زر «مراسلة» بسلّم المواصفة: t.me باليوزرنيم ثم openmessage
        بالمعرّف الحقيقي."""
        built = build_alert_html(_data())
        assert "<a " not in built["text"]
        assert _contact_btn(built)["url"] == f"https://t.me/{SPEC_USERNAME}"
        built2 = build_alert_html(_data(sender_id=SPEC_ID_ONLY,
                                        sender_username=None))
        assert "<a " not in built2["text"]
        assert _contact_btn(built2)["url"] == f"tg://openmessage?user_id={SPEC_ID_ONLY}"
    def test_entity_pack_same_header_and_chat_line(self):
        """مسار MTProto الاحتياطي: نفس النص الأدنى (v17.4) — المعرفات
        كلها بالخلفية ولا شيء يُعرض."""
        built = build_alert_html(_data())
        pack = build_alert_entity_pack(
            built["display"], "نص", built["contact_target"],
            sender_id=SPEC_USERNAME_ID,
            msg_link=built["msg_link"],
            header_name=built["header_name"],
            chat_id=SPEC_CHAT_ID,
        )
        assert _strip_rtl(pack["plain_text"]) == "نص"
        assert "👤" not in pack["plain_text"]
        assert f"المحادثة : " not in pack["plain_text"]
        assert f"ID {SPEC_USERNAME_ID}" not in pack["plain_text"]


# ════════════════════════════════════════════════════════════════════════
# 6) S_boot / B_Bot ممنوعان من قالب التنبيه
# ════════════════════════════════════════════════════════════════════════

class TestForbiddenIdentityNames:
    def test_detector(self):
        assert is_forbidden_identity_name("S_boot")
        assert is_forbidden_identity_name("B_Bot")
        assert is_forbidden_identity_name("@S_boot")
        assert is_forbidden_identity_name("b_bot")
        assert not is_forbidden_identity_name("ام تهاني")
        assert not is_forbidden_identity_name("S_Boots")   # ليس تطابقاً تاماً
        assert not is_forbidden_identity_name("")
        assert not is_forbidden_identity_name(None)

    def test_s_boot_never_displayed_as_sender(self):
        """اسم قناة الاستقبال لا يظهر في نص التنبيه إطلاقاً (v17.4) —
        v18.4: سطر الاسم يصبح «مرسل غير محدد» الصادق بدل الاسم المحذوف."""
        built = build_alert_html(_data(sender_display="S_boot",
                                       sender_username=None))
        assert "S_boot" not in built["text"]
        assert _strip_rtl(built["text"]) == _expected_card_text("مرسل غير محدد")
    def test_b_bot_never_displayed_as_sender(self):
        built = build_alert_html(_data(sender_display="B_Bot",
                                       sender_username=None))
        assert "B_Bot" not in built["text"]

    def test_forbidden_username_never_becomes_contact_link(self):
        """هوية القناة المتسربة كيوزرنيم لا تتحول لرابط مراسلة."""
        built = build_alert_html(_data(sender_username="S_boot",
                                       sender_display="ام تهاني"))
        row_urls = [b.get("url") or "" for b in _row_of(built)]
        assert all("t.me/S_boot" not in u for u in row_urls)
        assert "t.me/S_boot" not in built["text"]

    def test_forbidden_names_in_entity_pack(self):
        pack = build_alert_entity_pack("S_boot", "نص", None, sender_id=0)
        assert "S_boot" not in pack["plain_text"]


# ════════════════════════════════════════════════════════════════════════
# 7) اللوغ — contact= من زر «مراسلة» المرفق فعلياً
# ════════════════════════════════════════════════════════════════════════

class TestAlertLogClassification:
    def _built(self, **btn: Any) -> Dict[str, Any]:
        return {"buttons": [btn and [btn] or []], "msg_link": None,
                "display": "", "contact_target": None}

    def test_contact_username(self):
        line = _emit_alert_log(self._built(
            text=BTN_CONTACT, url=f"https://t.me/{SPEC_USERNAME}"), "username")
        assert "contact=username" in line

    def test_contact_user_id(self):
        line = _emit_alert_log(self._built(
            text=BTN_CONTACT, url=f"tg://user?id={SPEC_ID_ONLY}"), "mention_button")
        assert "contact=user_id" in line

    def test_contact_callback(self):
        line = _emit_alert_log(self._built(
            text=BTN_CONTACT, callback_data=f"contactinfo_{SPEC_ID_ONLY}"),
            "text_only")
        assert "contact=callback" in line

    def test_contact_none(self):
        line = _emit_alert_log(self._built(
            text=BTN_VIEW, url=f"https://t.me/{SPEC_CHAT}/{SPEC_MSG_ID}"),
            "text_only")
        assert "contact=none" in line

    def test_group_link_states(self):
        """group_link=public|private|topic|root — من زر عرض الرسالة."""
        cases = {
            f"https://t.me/{SPEC_CHAT}/{SPEC_MSG_ID}": "public",
            f"https://t.me/c/1234567890/{SPEC_MSG_ID}": "private",
            f"https://t.me/{SPEC_CHAT}/5/{SPEC_MSG_ID}": "topic",
            f"https://t.me/{SPEC_CHAT}": "root",
            f"https://t.me/c/1234567890": "root",
            "tg://resolve?domain=g&post=1": "fallback",
        }
        for url, state in cases.items():
            line = _emit_alert_log(self._built(text=BTN_VIEW, url=url), "text_only")
            assert f"group_link={state}" in line, f"{url} → {state}"


# ════════════════════════════════════════════════════════════════════════
# 8) الحالتان 11/12 (Android/Desktop) — توثيق الحد الخارجي
# ════════════════════════════════════════════════════════════════════════

class TestClientCompatibilityLimit:
    """الحالتان 11 و12 (الضغط من تطبيق Android/Telegram Desktop) تتطلبان
    عميل تيليجرام حقيقياً على جهاز حقيقي — لا يمكن أتمتتهما في بيئة اختبار
    بلا شبكة/أجهزة. ما يمكن إثباته آلياً: الأزرار تُبنى بالروابط الرسمية
    الموثقة فقط (https://t.me وtg://user?id)، والنقر يفتح حساب المرسل
    الصحيح شكلاً (رابط المرسل ≠ رابط الرسالة ≠ معرف المجموعة).

    الحد الخارجي الموثق (خصوصية تيليجرام — لا يمكن تجاوزه بإنشاء رابط):
    tg://user?id يفتح الملف/المحادثة لدى من يشترك مع المرسل في مجموعة
    (العميل يعرف هويته) — عند رفض Bot API للزر (BUTTON_USER_*) يتقدم
    السلّم للمرشح التالي ثم حذف زر المراسلة فقط ثم callback، فلا يفشل
    التنبيه أبداً ولا يُعرض زر معطل.
    """

    def test_contact_url_is_sender_not_message_or_group(self):
        """رابط المرسل ≠ رابط الرسالة ≠ معرف المجموعة (لا خلط)."""
        built = build_alert_html(_data())
        contact = _contact_btn(built)["url"]
        view = _view_btn(built)["url"]
        assert contact != view
        assert str(SPEC_CHAT_ID) not in contact       # لا خلط معرف القروب بالمستخدم
        assert str(SPEC_MSG_ID) not in str(contact)
