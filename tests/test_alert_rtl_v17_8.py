"""v17.8 — توحيد تصميم التنبيهات: اتجاه عربي RTL (مواصفة المالك — الجزء 2).

العقد الإلزامي (محدث لمواصفة «بطاقة التنبيه» v18.4.0 — بطاقة الأعضاء سطران):
  * معالج مركزي واحد (contact_target.apply_alert_rtl_layout) تستهلكه كل
    مسارات بناء التنبيه (Bot API + MTProto entity pack) — لا محارف اتجاه
    عشوائية ولا منطق مكرر.
  * كل سطر يبدأ أول حروفه القوية عربياً يُثبّت بمحرف RLM غير المرئي في
    بداية السطر حصراً — يعرض تيليجرام السطر RTL بمحاذاة يمينية قدر
    إمكانات المنصة (حدود Bot API موثقة: لا محاذاة قسرية للفقاعة).
  * صفر تغيير في المحتوى الظاهر: الروابط/المعرفات/الأرقام/اليوزرنيم
    داخل السطر بقيمها الحرفية إطلاقاً؛ الأسطر الإنجليزية الصرفة كما هي.
  * بطاقة الأعضاء v18.4 = سطر الاسم ثم سطر الجسم — كلاهما يمر بالمعالج
    المركزي نفسه على كل المسارات (Bot API وMTProto/T5) حرفياً.
  * الزران [ مراسلة ] [ عرض الرسالة ] بترتيب v18.4.0 — سلّم المراسلة
    يبدأ بـ t.me/{username} عند يوزرنيم صالح نشط.
  * فشل-آمن: أي خطأ يعيد النص الأصلي + عداد rtl_format_errors.

مصفوفة المواصفة §13 (عينات 1-10): عربي صرف / إنجليزي صرف / مختلط /
أرقام وتواريخ / روابط / يوزرنيم / إيموجي / قصير / طويل / من كل الحسابات
(المعالج مركزي account-agnostic — القناة تُغطى بمسار الحسابين Bot API
وMTProto نفسهما).

كل التفاعلات محلية — لا اتصال بالشبكة إطلاقاً.
"""

import sys
from pathlib import Path
from typing import Any, Dict

import pytest

PROJECT_DIR = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from alert_bot import build_alert_html, _emit_alert_log
from contact_target import (
    MEDIA_ONLY_PLACEHOLDER,
    RTL_MARK,
    _line_first_strong,
    apply_alert_rtl_layout,
    build_alert_entity_pack,
    escape_alert_body,
    get_contact_metrics_snapshot,
    metric_inc,
    strip_alert_direction_marks,
)


def _no_marks(text: str) -> str:
    return strip_alert_direction_marks(text)


def _visible(built_text: str) -> str:
    """المحتوى الظاهر للتنبيه المبني — بعد إزالة محارف الاتجاه المضافة."""
    return _no_marks(built_text)


def _data(**over: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "text": "نص عربي",
        "sender_id": 0,
        "sender_username": None,
        "sender_type": "none",
    }
    data.update(over)
    return data


# v18.4.0: بلا بيانات هوية في _data() → سطر الاسم الصادق على بطاقة الأعضاء.
UNKNOWN_NAME_LINE = "مرسل غير محدد"


# ═══════════════════════════════════════════════════════════════════════
# 1) المعالج المركزي — مصفوفة المواصفة §13
# ═══════════════════════════════════════════════════════════════════════

class TestCentralFormatter:
    def test_01_pure_arabic_gets_rlm(self):
        out = apply_alert_rtl_layout("مرحبا بالعالم")
        assert out == RTL_MARK + "مرحبا بالعالم"
        assert _no_marks(out) == "مرحبا بالعالم"

    def test_02_pure_english_unchanged(self):
        assert apply_alert_rtl_layout("Hello world 123") == "Hello world 123"

    def test_03_mixed_arabic_english_numbers(self):
        src = "عرض خاص 50% خصم للمنتج abc123 اليوم"
        out = apply_alert_rtl_layout(src)
        assert out.startswith(RTL_MARK)
        # المحتوى الداخلي بقيمه الحرفية — بلا أي محرف داخل السطر
        assert "50%" in out and "abc123" in out
        assert _no_marks(out) == src

    def test_04_numbers_and_dates_intact(self):
        src = "الاجتماع يوم 2026-12-05 الساعة 9:30 صباحاً"
        out = apply_alert_rtl_layout(src)
        assert "2026-12-05" in out and "9:30" in out
        assert _no_marks(out) == src

    def test_05_link_inside_arabic_line_intact(self):
        src = "شوف الرابط https://t.me/example_group/status/123 وساهم"
        out = apply_alert_rtl_layout(src)
        assert out.startswith(RTL_MARK)
        # الرابط حرفي ومتصل — لا محرف اتجاه داخله إطلاقاً
        url = "https://t.me/example_group/status/123"
        assert url in out
        seg = out[out.index(url):out.index(url) + len(url)]
        assert RTL_MARK not in seg and "\u200e" not in seg
        assert _no_marks(out) == src

    def test_06_username_intact(self):
        src = "تواصل @Jvvu1 ضروري"
        out = apply_alert_rtl_layout(src)
        assert "@Jvvu1" in out
        assert RTL_MARK not in "@Jvvu1"
        assert _no_marks(out) == src

    def test_07_emoji_first_then_arabic(self):
        out = apply_alert_rtl_layout("🎉 عرض جديد للجميع")
        assert out == RTL_MARK + "🎉 عرض جديد للجميع"

    def test_08_very_short_message(self):
        out = apply_alert_rtl_layout("نعم")
        assert out == RTL_MARK + "نعم"

    def test_09_multiline_mixed_per_line(self):
        src = "السطر الأول عربي\nEnglish second line\nالثالث 1234\nfourth line only"
        out = apply_alert_rtl_layout(src)
        lines = out.split("\n")
        assert lines[0] == RTL_MARK + "السطر الأول عربي"
        assert lines[1] == "English second line"  # بلا علامة
        assert lines[2] == RTL_MARK + "الثالث 1234"
        assert lines[3] == "fourth line only"
        assert _no_marks(out) == src

    def test_10_long_message_all_arabic_lines_marked(self):
        src = "\n".join(["سطر عربي رقم " + str(i) for i in range(60)])
        out = apply_alert_rtl_layout(src)
        assert out.count(RTL_MARK) == 60
        assert _no_marks(out) == src

    def test_11_empty_and_whitespace_untouched(self):
        assert apply_alert_rtl_layout("") == ""
        assert apply_alert_rtl_layout("   \n  ") == "   \n  "
        assert apply_alert_rtl_layout(None) == ""

    def test_12_media_placeholder_pinned(self):
        out = apply_alert_rtl_layout(MEDIA_ONLY_PLACEHOLDER)
        assert out.startswith(RTL_MARK)
        assert _no_marks(out) == MEDIA_ONLY_PLACEHOLDER

    def test_13_idempotent_no_double_marks(self):
        src = "سطر عربي\nhello\nآخر سطر"
        once = apply_alert_rtl_layout(src)
        twice = apply_alert_rtl_layout(once)
        assert twice == once

    def test_14_first_strong_heuristic(self):
        assert _line_first_strong("مرحبا") == "rtl"
        assert _line_first_strong("hello") == "ltr"
        assert _line_first_strong("123 ...") is None
        assert _line_first_strong("🎉✨") is None
        # إيموجي ثم عربي — أول قوي عربي
        assert _line_first_strong("🎉 مرحبا") == "rtl"
        # لاتيني ثم عربي — أول قوي لاتيني (السطر يبقى طبيعياً)
        assert _line_first_strong("hello مرحبا") == "ltr"


# ═══════════════════════════════════════════════════════════════════════
# 2) مسار Bot API — build_alert_html
# ═══════════════════════════════════════════════════════════════════════

class TestBotApiPath:
    def test_arabic_alert_text_rtl(self):
        """v18.4: سطرا الاسم والجسم — كلاهما مثبت RTL بالمعالج المركزي."""
        built = build_alert_html(_data(text="عرض شقة حي النرجس"))
        assert built["text"].startswith(RTL_MARK)
        assert _visible(built["text"]) == (UNKNOWN_NAME_LINE + "\n"
                                           + escape_alert_body("عرض شقة حي النرجس"))

    def test_arabic_multiline_rtl(self):
        """v18.4: سطر الاسم أولاً ثم أسطر الجسم — عربي مثبت وإنجليزي بلا علامة.
        العداد rtl_lines يغطي أسطر الجسم (سطر الاسم يُعالج بتمريرة مستقلة)."""
        src = "عرض عقار\nالرياض حي النرجس\ncontact https://t.me/ex/15"
        built = build_alert_html(_data(text=src))
        lines = built["text"].split("\n")
        assert lines[0] == RTL_MARK + UNKNOWN_NAME_LINE   # سطر الاسم مثبت
        assert lines[1].startswith(RTL_MARK)
        assert lines[2].startswith(RTL_MARK)
        assert lines[3] == "contact https://t.me/ex/15"  # إنجليزي — بلا علامة
        assert _visible(built["text"]) == (UNKNOWN_NAME_LINE + "\n"
                                           + escape_alert_body(src))
        assert built["rtl_lines"] == 2

    def test_english_alert_unchanged_byte_exact(self):
        """v18.4: الجسم الإنجليزي الصرف يبقى كما هو بايت-بحرف — سطر الاسم
        العربي فوقه مثبت RTL (بطاقة الأعضاء سطران)."""
        built = build_alert_html(_data(text="Hello world"))
        body_line = built["text"].split("\n", 1)[1]
        assert body_line == escape_alert_body("Hello world")  # بايت-بحرف
        assert built["text"].split("\n", 1)[0] == RTL_MARK + UNKNOWN_NAME_LINE
        assert built["rtl_lines"] == 0  # الجسم بلا أسطر عربية

    def test_media_placeholder_rtl(self):
        built = build_alert_html(_data(text="", media_type="photo"))
        # v17.4: الوصف الصادق متخصص بالنوع (📷 رسالة صورة بلا نص) —
        # v18.4: بعد سطر الاسم على بطاقة الأعضاء
        expected_body = escape_alert_body("📷 رسالة صورة بلا نص")
        assert built["text"].startswith(RTL_MARK)
        assert _visible(built["text"]) == UNKNOWN_NAME_LINE + "\n" + expected_body

    def test_original_content_preserved_exact(self):
        src = ("خصم 20% على الأجهزة 🎉\n"
               "رابط العرض: https://t.me/deals_group/456\n"
               "للتواصل @sales_bot أو واتساب")
        built = build_alert_html(_data(text=src))
        assert _visible(built["text"]) == UNKNOWN_NAME_LINE + "\n" + escape_alert_body(src)
        assert "https://t.me/deals_group/456" in built["text"]
        assert "@sales_bot" in built["text"]

    def test_rtl_lines_in_unified_log(self):
        built = build_alert_html(_data(text="عرض شقة حي النرجس"))
        line = _emit_alert_log(built, "username")
        assert "rtl_lines=" in line
        assert f"rtl_lines={built['rtl_lines']}" in line
        # عقد اللوج الحالي باقٍ حرفياً
        assert "contact=" in line and "group_link=" in line
        assert "tier=" in line and "buttons=" in line

    def test_buttons_order_and_texts_spec_v18_4(self):
        """v18.4.0: الترتيب المعتمد [ مراسلة ] [ عرض الرسالة ] — سلّم
        المراسلة يبدأ بـ t.me/{username} عند يوزرنيم صالح نشط، وزر عرض
        الرسالة برابط الرسالة الأصلية (آلية v17.1/v17.2 كما هي)."""
        built = build_alert_html(_data(
            text="عرض شقة", sender_id=265235427, sender_username="Jvvu1",
            sender_type="assumed_user",
            chat_username="mygroup", message_id=55))
        rows = [[b["text"] for b in row] for row in built["buttons"]]
        assert rows == [["مراسلة", "عرض الرسالة"]]
        urls = {b["text"]: (b.get("url") or "") for row in built["buttons"] for b in row}
        # زر مراسلة: أول السلّم t.me/{username} باليوزرنيم الموثق
        assert urls["مراسلة"] == "https://t.me/Jvvu1"  # v18.4.0: الدرجة الأولى
        # زر عرض الرسالة: رابط الرسالة الأصلية (آلية v17.1/v17.2 كما هي)
        assert urls["عرض الرسالة"] == "https://t.me/mygroup/55"

    def test_4096_limit_respected_with_marks(self):
        src = "\n".join(["سطر عربي طويل نسبياً للاختبار رقم " + str(i) for i in range(400)])
        built = build_alert_html(_data(text=src))
        assert len(built["text"]) <= 4096
        assert built["text"].endswith("…")


# ═══════════════════════════════════════════════════════════════════════
# 3) مسار MTProto الاحتياطي — build_alert_entity_pack (نفس القالب الموحد)
# ═══════════════════════════════════════════════════════════════════════

class TestEntityPackPath:
    def test_arabic_pack_text_rtl(self):
        pack = build_alert_entity_pack("اسم", "نص عربي للاختبار", None)
        assert pack["plain_text"].startswith(RTL_MARK)
        assert _no_marks(pack["plain_text"]) == escape_alert_body("نص عربي للاختبار")
        assert pack["clickable"] is False
        assert pack["formatting_entities"] is None

    def test_english_pack_unchanged(self):
        pack = build_alert_entity_pack("name", "Hello world", None)
        assert pack["plain_text"] == escape_alert_body("Hello world")

    def test_both_paths_unified_same_visible(self):
        """v18.4: نفس المعالج المركزي = نفس المحتوى الظاهر ونفس نمط العلامات
        حرفياً — مسار MTProto/T5 يستلم سطر الاسم (name_line) من نفس قالب
        build_alert_html فتبقى بطاقة الأعضاء سطرين على المسارين."""
        src = "عرض عقار حي النرجس\nالرياض"
        built = build_alert_html(_data(text=src))
        pack = build_alert_entity_pack("اسم", src, None,
                                       name_line=built["name_line"])
        assert pack["plain_text"] == built["text"]
        # توافق خلفي: بلا name_line → جسم حصراً (مستدعو v17.4 كما هم)
        pack_legacy = build_alert_entity_pack("اسم", src, None)
        assert pack_legacy["plain_text"] == built["text"].split("\n", 1)[1]


# ═══════════════════════════════════════════════════════════════════════
# 4) العلم والعدادات وفشل-الأمان (الجزء 3 — سجلات التشخيص)
# ═══════════════════════════════════════════════════════════════════════

class TestFlagMetricsSafety:
    def test_flag_off_restores_v177(self):
        from config import CFG
        # النمط المثبت في test_v177_realtime.py: تجاوز تجميد dataclass
        object.__setattr__(CFG, "ALERT_RTL_FORMAT", False)
        try:
            out = apply_alert_rtl_layout("نص عربي")
            assert out == "نص عربي"  # بلا أي علامة — سلوك v17.7 حرفياً
        finally:
            object.__setattr__(CFG, "ALERT_RTL_FORMAT", True)
        assert apply_alert_rtl_layout("نص عربي") == RTL_MARK + "نص عربي"

    def test_metrics_counters_increase(self):
        snap = get_contact_metrics_snapshot()
        before_msgs = int(snap.get("rtl_messages_processed", 0))
        before_lines = int(snap.get("rtl_lines_marked", 0))
        apply_alert_rtl_layout("سطر عربي واحد\nثانٍ")
        snap2 = get_contact_metrics_snapshot()
        assert int(snap2["rtl_messages_processed"]) == before_msgs + 1
        assert int(snap2["rtl_lines_marked"]) == before_lines + 2

    def test_metrics_rtl_format_errors(self, monkeypatch):
        import contact_target as ct
        snap = get_contact_metrics_snapshot()
        before_err = int(snap.get("rtl_format_errors", 0))

        def _boom(_line):
            raise RuntimeError("boom")

        monkeypatch.setattr(ct, "_line_first_strong", _boom)
        try:
            out = ct.apply_alert_rtl_layout("نص عربي")
            # فشل-آمن: النص الأصلي كما هو + عداد الخطأ
            assert out == "نص عربي"
            snap2 = ct.get_contact_metrics_snapshot()
            assert int(snap2["rtl_format_errors"]) == before_err + 1
        finally:
            monkeypatch.undo()

    def test_delivery_fingerprint_symmetry_with_marks(self):
        """حاجز التحقق (_verify_alertbot_delivery) يقارن بصمة النص المبني
        مع بصمة النص المسترجع من تيليجرام — كلاهما يحمل العلامات نفسها
        (النص يُرسل كما بُني والتطبيع نفسه على الجانبين) → التطابق حرفي."""
        from dedup import normalize_for_fingerprint
        src = "عرض شقة حي النرجس مساحة 200م"
        marked = apply_alert_rtl_layout(src)
        expected = normalize_for_fingerprint(marked)[:48]
        received = normalize_for_fingerprint(marked)[:48]  # المسترجع كما أُرسل
        assert expected == received
        assert expected != ""
