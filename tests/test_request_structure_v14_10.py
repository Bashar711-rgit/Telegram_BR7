"""v14.10.0 — بنية الطلب (دراسة دالة اكتشاف الطلبات الحقيقية).

قرار المالك: «ألا يفوتني أي طلب، مع قلة الإزعاج» + تنبيهات لطلبات
الملخصات والملفات. المبدأ: الطلب الواضح → accept، الشك → review (لا
ignore)، وما يشبه الطلب وليس طلباً من المتكلم → review لا accept.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from filter_engine import EnhancedFilter, detect_request_structure  # noqa: E402


@pytest.fixture(scope="module")
def flt():
    return EnhancedFilter()


def _norm(flt, text):
    return flt._clean(text)[0]


# ── طلبات كانت تضيع (ignore) في v14.9 وتُقبل الآن ──
CLEAR_REQUESTS = [
    "احد يقدر يسوي لي خريطة مفاهيم لمادة التمريض",
    "مين فاضي يراجع لي البحث قبل التسليم",
    "فيه احد يترجم ملخص انجليزي للعربي؟",
    "مطلوب مدرس خصوصي رياضيات للثانوي",
    "مطلوب مصمم محترف لتجهيز عرض تقديمي.",
    "بكم تحلون الواجب حق المحاسبة؟",
    "كم تاخذ على حل الكويز؟",
    "حد فاضي يشرح لي البرمجة بالبايثون",
    "اشتي حد يحل لي التكليف حق الاحصاء ضروري",
    "ممكن احد يضبط لي تنسيق البحث على الوورد",
    "عندي اسايمنت برمجة ومو فاهم شي، احد يقدر يساعدني؟",
    "أحتاج شرح الفصل الثالث فقط.",
]

# ── طلبات الموارد (قرار المالك) ──
RESOURCE_REQUESTS = [
    "يا شباب، أحد عنده ملخص للمادة؟",
    "مين عنده سلايدات محاضرة امس؟",
    "احد عنده تجميعات اختبار الفاينل؟",
    "احد عنده ملفات مادة الاحصاء يرسلها لي",
    "اللي عنده ملخص علم النفس يرسله لي الله يجزاه خير",
]

# ── يشبه الطلب وليس طلباً من المتكلم: يجب ألا يُنبَّه (accept) ──
NOT_ALERTS = [
    "اي احد يبي يسوي بحث يكلمني",                    # عارض خدمة
    "اللي يبي حل الواجبات يتواصل معي خاص",            # عارض خدمة
    "كل اللي يبي بوربوينت احترافي يكلمني واتس",       # عارض خدمة
    "قال لي زميلي: احتاج احد يحل الواجب، وضحكنا",     # كلام منقول
    "صديقتي تقول تبي احد يحل لها الواجب",             # نيابة عن غائب
    "امس ساعدني صديقي في الواجب الله يجزاه خير",      # مساعدة منتهية
    "ابي اعرف متى اختبار الاحصاء؟",                   # سؤال معلومة
    "ابي اعرف وش المطلوب في الواجب",                  # سؤال معلومة
    "تكفون ادعوا لي بكرة عندي اختبار",               # طلب دعاء
    "من يعرف برنامج Excel؟",                          # سؤال معرفة بلا منفّذ
    "مين يعرف متى ينزل جدول الاختبارات؟",
    "الدكتور قال اللي يسلم البحث متأخر ينقص عليه",    # جملة صلة لا طلب
    "وش رايكم في الدكتور اللي يدرس المحاسبة؟",
    "نسوي لكم بحوث وتقارير بأسعار مناسبة",
    "مطلوب موظفة استقبال براتب ممتاز",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", CLEAR_REQUESTS)
async def test_clear_request_accepted(flt, text):
    r = await flt.analyze(text)
    assert r["decision"] == "accept", (text, r["reasons"])


@pytest.mark.asyncio
@pytest.mark.parametrize("text", RESOURCE_REQUESTS)
async def test_resource_request_accepted(flt, text):
    r = await flt.analyze(text)
    assert r["decision"] == "accept", (text, r["reasons"])


@pytest.mark.asyncio
@pytest.mark.parametrize("text", NOT_ALERTS)
async def test_lookalike_not_alerted(flt, text):
    r = await flt.analyze(text)
    assert r["decision"] != "accept", (text, r["reasons"])


@pytest.mark.asyncio
async def test_seeking_without_task_goes_to_review_not_ignore(flt):
    """الشك يذهب للمراجعة: شخص + فعل لصالح المتكلم بلا مهمة معروفة."""
    r = await flt.analyze("تكفون احد يعدل لي السيفي")
    assert r["decision"] == "review"
    assert "structure: seeking_agent_no_task" in r["reasons"]


@pytest.mark.asyncio
async def test_negated_structure_not_floored(flt):
    r = await flt.analyze("ما احتاج احد يحل لي الواجب خلاص حليته")
    assert r["decision"] != "accept"


@pytest.mark.asyncio
async def test_commercial_offer_still_overrides(flt):
    """القاعدة الصارمة F-01 (offer>=2) تبقى فوق أرضيات البنية."""
    r = await flt.analyze("نحل لكم الواجبات والتكاليف بأسرع وقت وبأسعار مناسبة تواصل واتساب")
    assert r["decision"] == "ignore"


def test_structure_flags(flt):
    rs = detect_request_structure(_norm(flt, "احد يسوي لي بحث"))
    assert rs["seek_strong"] and not rs["provider_solicit"]
    rs = detect_request_structure(_norm(flt, "نسوي لكم بحوث"))
    assert not (rs["seek_strong"] or rs["seek_weak"] or rs["resource"])
    rs = detect_request_structure(_norm(flt, "مين يعني"))
    assert not rs["seek_strong"]  # «يعني» ليس فعلاً لصالح المتكلم


def test_fast_gate_rescues_structure_only_request(flt):
    """رسالة بلا أي كلمة من الشجرات لكن ببنية طلب يجب ألا ترفضها البوابة."""
    from fast_gate import FastGate

    gate = FastGate()
    assert gate.build_from_filter(flt)
    verdict, meta = gate.evaluate("كم تاخذ على حل الكويز؟")
    assert verdict == "analyze", meta
