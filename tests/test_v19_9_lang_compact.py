# -*- coding: utf-8 -*-
"""v19.9.0: lang_compact — كاشف langdetect بذاكرة مضغوطة ومطابق بت-ببت.

الشرط الحاكم: «عدم تغيير سلوك الفلترة دون اختبارات». في الإنتاج
MIN_ARABIC_CONFIDENCE=0.7، فكل رسالة مختلطة (رابط/كود مادة/كلمات إنجليزية)
يقرر عروبتها detect(). هذه الاختبارات تثبت أن النسخة المضغوطة تعطي **نفس
قائمة الاحتمالات حرفياً** (لغة واحتمال float متساويان بـ ==) ونفس الاستثناء
لمدونة تشمل نصوص الطلبات/السلبيات/الإعلانات ونسخاً مختلطة منها ولغات أخرى
وسلاسل عشوائية — ثم تقيس توفير الذاكرة.
"""
import gc
import json
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

langdetect = pytest.importorskip("langdetect")
from langdetect import DetectorFactory  # noqa: E402
from langdetect.lang_detect_exception import LangDetectException  # noqa: E402

import lang_compact as LC  # noqa: E402

DetectorFactory.seed = 0  # كما يضبطه filter_engine عند الاستيراد

_LATIN = ["https://docs.google.com/document/d/1AbC", "MATH 101", "PHYS201", "assignment", "pdf",
          "word", "excel", "please help", "deadline tomorrow", "zoom", "blackboard",
          "@student_help", "test@mail.com", "www.example.com", "IELTS", "CS 50", "ok", "thanks",
          "lab report", "quiz", "midterm", "final exam"]
_FOREIGN = [
    "Hello everyone, can anyone help me with my calculus homework?",
    "Bonjour, quelqu'un peut m'aider avec mon devoir?",
    "Hola, alguien me puede ayudar con la tarea de matematicas",
    "Merhaba, ödevime yardım edebilecek var mı?",
    "سلام دوستان کسی می‌تونه کمکم کنه تکلیف ریاضی",
    "کیا کوئی میری مدد کر سکتا ہے",
    "this is english with عربي قليل", "need help ابي مساعدة asap", "مرحبا hello 123",
    "تم", "ok", "😂😂😂 هههه", "123 456", "!!!", "", "a", "ب", "hi",
    "هذا رابط الملف https://example.com/file مين يساعدني",
]


def _corpus():
    kw = json.load(open(os.path.join(ROOT, "keywords.json"), encoding="utf-8"))
    tc = kw.get("test_cases") or {}
    base = [c["text"] for g in ("positive", "negative", "borderline") for c in tc.get(g, [])
            if isinstance(c, dict) and isinstance(c.get("text"), str)]
    base += [
        "ابي احد يحل لي واجب رياضيات ضروري اليوم", "مين يعرف مدرس فيزياء خصوصي؟",
        "السلام عليكم ورحمة الله", "ابغى احد يسوي لي بحث عن التلوث", "مطلوب حل واجب كيمياء",
        "عندي اختبار بكرة ابي احد يشرح لي", "تم حل الواجب بنجاح شكراً للجميع",
        "خدمات طلابية حل واجبات بحوث مشاريع تواصل واتساب",
    ]
    rng = random.Random(7)
    mixed = []
    for t in base:
        for k in (1, 3):
            words = t.split() or [t]
            for _ in range(k):
                words.insert(rng.randrange(len(words) + 1), rng.choice(_LATIN))
            mixed.append(" ".join(words))
    pool = "ابتثجحخدذرزسشصضطظعغفقكلمنهويةءى" + "abcdefghijklmnopqrstuvwxyz" + "0123456789 ._-@/:" + "پچژگکی"
    rand = ["".join(rng.choice(pool) for _ in range(rng.randint(1, 70))) for _ in range(400)]
    return base + mixed + _FOREIGN + rand


def _probs(factory, text):
    try:
        d = factory.create()
        d.append(text)
        return [(x.lang, x.prob) for x in d.get_probabilities()], d.detect()
    except LangDetectException as e:
        return ("EXC", getattr(e, "code", str(e))), None


@pytest.fixture(scope="module")
def factories():
    from langdetect import detector_factory as DF
    assert LC.init_factory(), LC.stats()
    DF.init_factory()
    return DF._factory, LC._factory


def test_compact_is_bitwise_identical_to_original(factories):
    orig, comp = factories
    corpus = _corpus()
    assert len(corpus) > 500
    mism = [t for t in corpus if _probs(orig, t) != _probs(comp, t)]
    assert mism == [], f"{len(mism)} نصاً اختلف: {mism[:3]}"


def test_same_language_order_and_ngram_keys(factories):
    orig, comp = factories
    assert comp.langlist == orig.langlist  # نفس ترتيب os.listdir ⇒ نفس الفهارس
    assert comp.word_lang_prob_map.keys() == orig.word_lang_prob_map.keys()
    # المتجه الكثيف المعاد بناؤه = متجه الأصل حرفياً (عيّنة)
    rng = random.Random(3)
    keys = rng.sample(sorted(orig.word_lang_prob_map), 2000)
    for k in keys:
        packed = comp.word_lang_prob_map[k]
        dense = [0.0] * len(orig.langlist)
        s = packed >> LC._COUNT_BITS
        for j in range(s, s + (packed & LC._COUNT_MASK)):
            dense[comp._idx[j]] = comp._probs[j]
        assert dense == orig.word_lang_prob_map[k], k


def test_top_level_detect_matches_and_exceptions_match():
    from langdetect import detect as orig_detect
    for t in ("ابي احد يحل لي واجب https://docs.google.com/x", "need help ابي مساعدة asap",
              "سلام دوستان کسی می‌تونه کمکم کنه", "Hello world"):
        assert LC.detect(t) == orig_detect(t)
    for t in ("123", "!!!", ""):
        with pytest.raises(LangDetectException):
            orig_detect(t)
        with pytest.raises(LangDetectException):
            LC.detect(t)


def test_compact_map_is_atomic_and_small(factories):
    _orig, comp = factories
    m = comp.word_lang_prob_map
    # القيم int والمفاتيح str ⇒ لا قوائم/حاويات يتتبعها GC لكل مقطع
    assert all(type(v) is int for v in list(m.values())[:5000])
    assert len(comp._probs) == len(comp._idx) < 250_000
    st = LC.stats()
    assert st["mode"] == "compact" and st["ngrams"] == len(m)
    assert st["approx_mb"] < 25  # مقابل ≈64MB للأصل (مقاس)


def test_disabled_flag_falls_back_to_original(monkeypatch):
    monkeypatch.setenv("LANGDETECT_COMPACT", "false")
    assert LC.enabled() is False
    monkeypatch.setenv("LANGDETECT_COMPACT", "true")
    assert LC.enabled() is True


def test_filter_engine_uses_compact_detect():
    import filter_engine as fe
    assert fe.LANGDETECT_AVAILABLE is True
    assert fe.detect is LC.detect
    # MIN_ARABIC_CONFIDENCE الإنتاجي 0.7: نص مختلط تحت العتبة يحسمه detect
    flt = fe.EnhancedFilter.__new__(fe.EnhancedFilter)
    from config import CFG
    old = getattr(CFG, "MIN_ARABIC_CONFIDENCE", 0.12)
    try:
        object.__setattr__(CFG, "MIN_ARABIC_CONFIDENCE", 0.7)
    except Exception:
        pytest.skip("CFG غير قابل للتعديل في هذه البيئة")
    try:
        ok, conf = fe.EnhancedFilter._is_arabic(flt, "ابي احد يحل لي واجب https://docs.google.com/document")
        assert ok is True and conf == 0.85
        ok2, _ = fe.EnhancedFilter._is_arabic(flt, "please help me with my homework ابي")
        from langdetect import detect as orig_detect
        assert ok2 is (orig_detect("please help me with my homework ابي") == "ar")
    finally:
        object.__setattr__(CFG, "MIN_ARABIC_CONFIDENCE", old)
