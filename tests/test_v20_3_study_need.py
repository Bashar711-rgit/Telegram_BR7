# -*- coding: utf-8 -*-
"""v20.3.0: قرار المالك في ما كان يذهب إلى المراجعة.

حاجة دراسية ناقصة الصياغة («مساعده في الاحصاء»، «عندي كويز») تصل للأعضاء بلا وسم
أولوية قصوى، ومطلوب غير دراسي («ابغى قهوه») لا يصل لأحد، ولا حتى للمراجعة.
"""
import asyncio
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import filter_engine as FE  # noqa: E402
from fast_gate import FastGate  # noqa: E402
from filter_engine import EnhancedFilter  # noqa: E402


@pytest.fixture(autouse=True, scope="module")
def _production_thresholds():
    want = {"CONFIDENCE_ACCEPT_THRESHOLD": 0.65, "CONFIDENCE_REVIEW_THRESHOLD": 0.40}
    saved = {k: getattr(FE.CFG, k) for k in want}
    for k, v in want.items():
        object.__setattr__(FE.CFG, k, v)
    yield
    for k, v in saved.items():
        object.__setattr__(FE.CFG, k, v)


@pytest.fixture(scope="module")
def flt():
    return EnhancedFilter()


@pytest.fixture(scope="module")
def gate(flt):
    g = FastGate()
    g.build_from_filter(flt)
    return g


def _run(flt, text):
    return asyncio.run(flt.analyze(text))


TASKS = ("كويز", "اختبار", "ميد", "فاينل", "فاينال", "واجب", "تكليف", "بروجكت", "تقرير", "مشروع", "بحث", "امتحان")
FRAGMENTS = (
    "مساعده في الاحصاء", "مساعدة في الاحصاء", "مساعده اختبار", "ما فهمت محاضرة اليوم", "مافهمت الدرس",
    "مو فاهم المحاضره", "ما عرفت احل الواجب", "ما قدرت احل السؤال الثالث", "ما لقيت حل للواجب",
    # مواد أسماؤها كلمات عامة أو غير موجودة في keywords.json
    "مساعده في الاحياء", "مساعده بالعلوم", "ما فهمت الفقه", "محتاج مساعده في النحو", "عندي اختبار عربي",
)
OWN = (
    "عندي كويز بكره", "عندي فاينال فيزياء بكره", "بنات عندي كويز بكره", "السلام عليكم عندي واجب محاسبه",
    "عندي بحث لازم اسلمه الخميس", "عندي واجب ما خلصته", "عندي بحث عن السيارات", "عندي اختبارين بنفس اليوم",
    "خلصت المشروع لكن عندي اختبار بكرة",
)


@pytest.mark.parametrize("text", [f"عندي {t}" for t in TASKS] + list(FRAGMENTS) + list(OWN))
def test_incomplete_study_need_reaches_members(flt, gate, text):
    assert gate.evaluate(text)[0] != "reject"
    r = _run(flt, text)
    assert r["decision"] == "accept", (text, r["confidence"], r["reasons"])
    # شرط المالك: الأولوية القصوى تحتاج طلب منفّذ مع المهمة، لا المهمة وحدها
    assert "request_class" not in r


@pytest.mark.parametrize("text", [
    "عندي بحث وسلمته الحمدلله", "عندي تقرير وخلصته امس", "عندي كويز وخلصته", "عندي واجب حليته",
    "عندي واجب بروح احله", "عندي واجب بس بسويه بكره", "عندي بحث بكتبه بنفسي",
    "عندي اختبار الاحد دعواتكم", "عندي فاينل ادعوا لي", "عندي بحث بكره الله يعين",
    "عندي حلول واجبات للبيع", "ما قدرت احضر المحاضره", "ما قدرت اسجل الماده",
])
def test_settled_or_personal_is_dropped(flt, text):
    r = _run(flt, text)
    assert r["decision"] == "ignore", (text, r["reasons"])


@pytest.mark.parametrize("text", [
    "عندي مشروع مع قروب ثاني", "عندي اختبار ونعسانه", "عندي تقرير طبي", "عندي اختبار سياقه", "ما لقيت حل",
])
def test_unexplained_words_stay_in_review(flt, text):
    assert _run(flt, text)["decision"] == "review"


@pytest.mark.parametrize("text", [
    "ابغى قهوه", "ابي قهوة", "ابي عرس", "ابي خطبة", "ابي ملابس", "ابي افراح", "ابي خرجات", "محتاجه عبايه",
    "ابغى جوال", "احتاج سباك", "ابي اطلب عشاء وش تنصحوني", "من يعرف مشغل حلو", "مين يعرف قاعه افراح",
    "احد يعرف كوفي قريب", "تعرفون محل ورد قريب؟", "مين يعرف خياطه شاطره",
    # الكلمة الدراسية وقت أو مناسبة لا موضوع
    "ابغى قهوه قبل المحاضره", "نبي خرجه بعد الاختبارات", "ابي فستان تخرج", "ابي بوكيه ورد للتخرج",
])
def test_non_study_wish_reaches_nobody(flt, text):
    r = _run(flt, text)
    assert r["decision"] == "ignore", (text, r["reasons"])


@pytest.mark.parametrize("text", [
    # لا مطلوب مسمّى، أو شخص/مهمة مبهمة: يراها المشرف
    "احتاج مساعده", "احد يساعدني", "محتاج مساعده ضروري", "ابي حل", "احتاج دكتور", "ابي نشره عن السكري",
    "محتاج مساعده في موضوع غريب",
    # الموضوع غير دراسي لكن المطلوب نفسه دراسي
    "ابي بحث عن القهوه", "احتاج دراسه جدوى لكوفي", "ابي توقعات الاختبار", "ابي مراجعه قبل الاختبار",
    "ابي احد للاختبار", "من يعرف مكتب للبحوث", "محتاج حل ضروررري كويز بعد ساعه",
])
def test_possible_study_request_is_not_lost(flt, text):
    r = _run(flt, text)
    assert r["decision"] != "ignore", (text, r["reasons"])


def test_switch_off_restores_old_routing(monkeypatch):
    monkeypatch.setenv("REQUEST_FRAME", "false")
    f = EnhancedFilter()
    assert _run(f, "ابغى قهوه")["decision"] == "review"
    assert "own_task" not in _run(f, "عندي كويز")["reasons"]
