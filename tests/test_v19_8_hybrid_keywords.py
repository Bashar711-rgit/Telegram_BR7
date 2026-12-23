"""
tests/test_v19_8_hybrid_keywords.py — v19.8.0 / keywords.json v16.3.0

* الهجين المقاس (KEYWORDS_COMPARISON_STUDY.md): ملف v16.2.0 − 41 مصطلحاً فخاً/ملوثاً من
  تدقيق الملف المرسل (بنود 2–5) + 3 صيغ مصحّحة؛ «بنات/شباب» باقيتان.
* «اطلب» المفردة خرجت من أفعال الطلب (تطابق داخل دعوة البائع «اطلبي الحين»).
* «تسوي/تسويلي» (المؤنث) في قوالب الخدمة: «مين تسوي لي…» كانت مراجعة بلا تنبيه. بقية أفعال
  المؤنث مؤجلة عمداً: كل فعل في القوالب يتضاعف تركيبياً (+12.7MB للـ15 فعلاً، مقاس) وذاكرة
  الإنتاج 380/480MB — اختبار ميزانية الأنماط يمنع تضخمها دون قرار.
* كلمات المالك (ملفات وسجلات المدرسة): موجودة مرة واحدة، طلباتها تُنبّه، والمفردتان
  العامتان «حقيبه/حقائب» (= شنطة) ليستا كلمتين؛ صيغها التعليمية المركبة موجودة.
* آلية المحذوفات (_meta.removed_terms) في merge_base_keywords: الاتحاد لا يعيد ما حذفه
  الأساس عمداً إلى نسخة لوحة أقدم، ولا يمس ما أعاده المشرف بعد الحذف.
كل قرار هنا عبر مسار الإنتاج: FastGate ثم المحرك.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
KW_PATH = ROOT / "keywords.json"

_AR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ئ": "ي", "ؤ": "و"})


def _n(s: str) -> str:
    return " ".join(str(s).lower().translate(_AR).split())


def _kw() -> dict:
    return json.loads(KW_PATH.read_text(encoding="utf-8"))


def _get(d: dict, path: str):
    for k in path.split("."):
        d = d[k]
    return d


def _ver(v: str) -> tuple:
    return tuple(int(x) for x in str(v).split(".")[:3])


def _index(kw: dict) -> dict:
    """مصطلح مطبّع → مسارات القوائم التي تحويه (بلا مفاتيح _ ولا test_cases)."""
    idx: dict = {}

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if not k.startswith("_") and k != "test_cases":
                    walk(v, path + (k,))
        elif isinstance(node, list) and all(isinstance(x, str) for x in node):
            for x in node:
                idx.setdefault(_n(x), []).append(".".join(path))

    walk(kw, ())
    return idx


@pytest.fixture(scope="module")
def eng():
    # يُبنى من الملف مباشرة (اختبارات اللوحة تعدّل config.KEYWORDS في مكانها).
    import fast_gate
    from filter_engine import EnhancedFilter

    f = EnhancedFilter()
    f._load_keyword_sets(_kw())
    g = fast_gate.FastGate()
    assert g.build_from_filter(f)
    return f, g


async def _decision(eng, text: str) -> str:
    f, g = eng
    gate, _ = g.evaluate(text)
    if gate == "reject":
        return "ignore"
    return (await f.analyze(text))["decision"]


# ═══════════════════════════════════════════════════════════════════════
# الملف: الهجين المقاس
# ═══════════════════════════════════════════════════════════════════════
AUDIT_REMOVED = {
    "negation.resolution_phrases": ["تزوجت المشروع", "باص خط", "زبون", "محل عبايات", "تم الزواج", "زواجتي",
                                    "تم الخطوبة", "سلمت الخدمة", "حليت", "خلصت", "سلمت", "انتهيت",
                                    "تم الحل الواجب", "ما عاد ليها داعي"],
    "templates.action": ["يوجد", "يساعدكم"],
    "templates.availability": ["مين يساعد", "مين يحل"],
    "spam_categories.irrelevant_commercial": ["اجهزه", "الكترونيات", "بروتين", "مكملات غذائيه", "روشته"],
    "spam_categories.social_farming": ["تعليقات", "مشاهدات", "views", "likes", "followers", "follow"],
    "ignore_signals.social_topics": ["مقابل", "ريال", "سعر"],
    "academic_objects.general_academic.terms": ["حل"],
    "advertisement_signals.hard_signals": ["تيليجرام", "انستقرام", "خصم خاص", "عرض خاص"],
    "implicit_request_patterns.problem_state": ["عندي سكليف"],
    "request_phrases.direct_requests": ["احتاج دكتور"],
    "academic_objects.presentations.terms": ["ماب مايند"],
    "university_context.academic_departments": ["هندسه كهربايه"],
    "intent_verbs.tier_2_medium.terms": ["اطلب"],
}
AUDIT_FIXED = {
    "negation.resolution_phrases": ["تم حل الواجب", "ما عاد لها داعي"],
    "university_context.academic_departments": ["هندسه كهرباييه"],
}


def test_version_changelog_and_engine_note():
    meta = _kw()["_meta"]
    assert meta["version"] == "16.3.0"
    assert str(meta["fixes_changelog"][0]).startswith("== v16.3.0")
    assert "v19.8.0" in meta["engine_compatibility"]


def test_audit_removals_and_fixes_applied():
    kw = _kw()
    assert sum(len(v) for v in AUDIT_REMOVED.values()) == 42           # 41 تدقيق + «اطلب»
    for path, terms in AUDIT_REMOVED.items():
        have = {_n(x) for x in _get(kw, path)}
        assert not ({_n(t) for t in terms} & have), path
    for path, terms in AUDIT_FIXED.items():
        have = {_n(x) for x in _get(kw, path)}
        assert {_n(t) for t in terms} <= have, path
    medium = {_n(x) for x in kw["advertisement_signals"]["medium_signals"]}
    assert {_n("خصم خاص"), _n("عرض خاص")} <= medium                    # إعلان متوسط لا صلب
    social = {_n(x) for x in kw["request_phrases"]["social_address"]}
    assert {_n("بنات"), _n("شباب")} <= social                           # لم يُنقل حذفهما


def test_feminine_service_verb_in_templates():
    act = {_n(x) for x in _kw()["templates"]["action"]}
    assert {_n("تسوي"), _n("تسويلي")} <= act
    assert len(act) == len(_kw()["templates"]["action"])                 # بلا تكرار مطبّع


def test_pattern_budget_not_above_v16_2(eng):
    """ذاكرة المحرك تتبع أنماط التعزيز (ضرب القوالب) وبوابة FastGate. v16.2.0 = 33118/26194
    (65.5MB محلياً). v16.3.0 أقل منهما (31906/25835، 62.8MB) — لا تضخم دون قياس وقرار."""
    f, g = eng
    assert len(f._boost_patterns) <= 33_118
    assert g.patterns_count <= 26_194


def test_removed_terms_tombstones_consistent():
    from dashboard import api

    kw = _kw()
    rt = kw["_meta"]["removed_terms"]
    assert rt.get("_note")
    versions = [v for v in rt if not v.startswith("_")]
    assert "16.3.0" in versions
    for ver in versions:
        assert _ver(ver) <= _ver(kw["_meta"]["version"])
        for path, terms in rt[ver].items():
            lst = _get(kw, path)
            assert isinstance(lst, list) and terms, path
            assert not ({_n(t) for t in terms} & {_n(x) for x in lst}), path   # غائبة عن الأساس
    # كل حذف من قائمة قابلة للتحرير مسجّل — وإلا يعيده الاتحاد من نسخة اللوحة المحفوظة
    editable = set(api._iter_units(kw))
    for path, terms in AUDIT_REMOVED.items():
        if path in editable:
            assert {_n(t) for t in terms} <= {_n(t) for t in rt["16.3.0"].get(path, [])}, path


# ═══════════════════════════════════════════════════════════════════════
# كلمات المالك (ملفات وسجلات المدرسة)
# ═══════════════════════════════════════════════════════════════════════
OWNER_TERMS = [  # كما أرسلها المالك (بتكراراتها)
    "ملف الأداء الوظيفي", "ملف نافس", "ملف التوجيه الطلابي", "ملف الإرشاد الطلابي", "ملف الوكيلة",
    "ملف الشراكة", "ملف انجاز الطالب", "ملف رائد النشاط", "ملف انجاز ورقي", "ملف انجاز الكتروني",
    "ملف انجاز مساعد اداري", "ملف المجلس واللجان", "ملف التحصيل", "ملف انجاز الطالب", "ملف التقويم",
    "ملف الموهوبات", "ملف الموهوبين", "ملف الانظباط", "ملف الإرشاد", "ملف ارشاد", "ملف التحصيل",
    "ملف التقويم", "جدول الحصص", "خطط علاجية", "خطة علاجية", "خطة اثرائية", "خطط النشاط الطلابي",
    "سجل رائد", "سجل الموجه الطلابي", "سجل الموجه الصحي", "سجل العمل", "تحليل نتايج", "تحليل نتائج",
    "مطويه", "مطويات", "تحليل نتائج", "شهادة شكر", "شهادات", "تصميم حقيبه", "حقائب", "حقيبه",
    "ملف سد الفجوه",
]
BARE_BAG = ("حقيبه", "حقائب")            # = شنطة يومياً: تنبيه كاذب مقاس «ابي حقيبه سفر كبيره»
EDU_FORMS = ("حقيبه تدريبيه", "حقائب تدريبيه", "حقيبه تعليميه", "حقائب تعليميه", "تصميم حقيبه",
             "تصميم حقائب", "اعداد حقيبه تدريبيه", "ملف الانضباط", "ملف رائدة النشاط")


def test_owner_terms_present_exactly_once():
    kw = _kw()
    idx = _index(kw)
    unique = {_n(t) for t in OWNER_TERMS}
    assert len(unique) == 37
    for n in unique - {_n(t) for t in BARE_BAG}:
        assert n in idx, n
    for t in BARE_BAG:
        assert _n(t) not in idx, t
    for t in EDU_FORMS:
        assert idx.get(_n(t)) == ["academic_objects.school_admin_files.terms"], t
    school = kw["academic_objects"]["school_admin_files"]["terms"]
    assert len({_n(x) for x in school}) == len(school)
    new_in_16_3 = [t for t in school if _n(t) in unique | {_n(x) for x in EDU_FORMS}]
    for t in new_in_16_3:
        assert len(idx[_n(t)]) == 1, (t, idx[_n(t)])                    # لا تكرار في أي قائمة أخرى


OWNER_REQUESTS = [
    "ابي احد يسوي لي ملف نافس",
    "احتاج احد يجهز لي ملف الارشاد الطلابي",
    "ابغى احد يسوي لي ملف الوكيلة",
    "مين يعرف يسوي ملف الشراكة",
    "محتاجه احد يسوي لي ملف انجاز الطالب",
    "ابي احد يجهز لي ملف رائد النشاط",
    "ابي احد يسوي لي ملف انجاز الكتروني",
    "احد يسوي ملف المجلس واللجان؟",
    "ابي احد يجهز لي ملف التحصيل",
    "ابي احد يسوي لي ملف الانضباط",
    "تكفون ابي احد يسوي لي جدول الحصص",
    "محتاجه احد يكتب لي خطة علاجية للطالبات",
    "مين يسوي خطط النشاط الطلابي",
    "ابي احد يسوي لي سجل العمل",
    "مين يسوي لي تحليل نتائج الاختبار",
    "ابي احد يصمم لي مطويه عن التنمر",
    "محتاجه احد يسوي لي مطويات للاذاعه",
    "ابي احد يسوي لي شهادة شكر للطالبات",
    "مين يصمم لي شهادات تخرج للروضه",
    "ابي احد يسوي لي تصميم حقيبه تدريبيه",
    "مين يعرف يسوي حقائب تدريبيه",
    "ابي احد يسوي لي ملف سد الفجوه",
    "محتاجه احد يسوي لي ملف الموهوبين",
    "ابي احد يسوي لي حقيبه تعليميه للصف الاول",
    "ابي اطلب احد يسوي لي ملف نافس",
    # صيغة المؤنث «تسوي» (كانت مراجعة بلا تنبيه قبل v16.3.0)
    "مين تسوي لي ملف الموهوبات؟",
    "مين تسوي ملف التقويم للمدرسه",
    "مين تعرف تسوي ملف الاداء الوظيفي للمعلمات",
    "احد تعرف تسوي مايند ماب؟",
    "بنات احد تعرف تسوي مايند ماب؟",
    "فيه وحده تصمم لي شهادات شكر؟",
    "مين تحل لي الواجب الثاني؟",
]


@pytest.mark.parametrize("text", OWNER_REQUESTS)
async def test_owner_school_requests_alert(eng, text):
    assert await _decision(eng, text) == "accept", text


OWNER_NON_REQUESTS = [
    "ابي حقيبه جديده للجامعه وين القى",
    "وين القى حقائب مدرسيه رخيصه",
    "متى تنزل الشهادات؟",
    "ابي اشتري حقيبه لاب توب",
    "مبروك للجميع استلمنا الشهادات",
    "ابي اعرف متى تطلع الشهادات",
    "ابي حقيبه سفر كبيره",
    "نسيت حقيبتي في الفصل احد شافها؟",
    "جدول الحصص تغير اليوم؟",
    "وزعوا الشهادات اليوم الحمدلله",
    "وش احسن محل حقائب في الرياض",
    "خلاص سويت ملف نافس الحمدلله",
    "وزعت المطويات على الطالبات اليوم",
    "الحمدلله خلصت ملف الانجاز وسلمته",
    "عندنا اجتماع بخصوص ملف الموهوبات بكره",
]
OWNER_ADS = [
    "نصمم ملفات الانجاز وملف نافس باسعار رمزيه تواصلي واتساب",
    "متوفر تصميم شهادات شكر وحقائب تدريبيه للتواصل خاص",
    "نسوي جميع ملفات المدرسه ملف الموهوبات ملف الانضباط خطط علاجيه حياكم",
    "تصميم مطويات وشهادات باحترافيه اطلبي الحين",
    "نصمم ملف انجاز باحترافيه للتواصل خاص",
    "نصمم مطويات وشهادات شكر وملفات انجاز للتواصل واتساب",
    "خدمات تصميم ملف نافس وملف الاداء الوظيفي باسعار مناسبه",
    "متوفر عمل جميع السجلات سجل رائد النشاط سجل الموجه الطلابي للطلب خاص",
    "اطلبي الحين ملف الانجاز الالكتروني جاهز",
    "اطلبي الحين تصميم سجل انجاز باحترافية",
]


@pytest.mark.parametrize("text", OWNER_NON_REQUESTS + OWNER_ADS)
async def test_owner_words_non_requests_and_ads_no_alert(eng, text):
    assert await _decision(eng, text) != "accept", text


FEMININE_EVERYDAY = [  # صيغ المؤنث/المخاطب في كلام يومي — لا تنبيه
    "مين تسوي العشا اليوم؟",
    "ممكن تكتب اسمك هنا؟",
    "اللي تكتب في القروب لازم تحترم",
    "ممكن تساعدني افتح الباب؟",
    "من تحل محلها في الدوام بكره؟",
    "ممكن تشرح لي وش صار امس؟",
    "مين تسوي معي رجيم؟",
    "ممكن ترتب الغرفه قبل الضيوف؟",
    "من تنسق حفلة التخرج؟",
    "ممكن تعدل موعد الاجتماع؟",
    "مين تجهز الفطور بكره؟",
    "اللي تحل الواجب قبل الكل تعطينا الجواب",
    "المعلمه اللي تشرح الرياضيات غايبه اليوم",
    "مين تكتب المحضر اليوم؟",
    "ممكن تلخص لي اللي صار في المحاضره؟",
]


@pytest.mark.parametrize("text", FEMININE_EVERYDAY)
async def test_feminine_everyday_sentences_no_alert(eng, text):
    assert await _decision(eng, text) != "accept", text


# ═══════════════════════════════════════════════════════════════════════
# سلوك تعديلات التدقيق (فخاخ التجاهل/الحل) — مع بقاء السبام والإعلان مكشوفين
# ═══════════════════════════════════════════════════════════════════════
TRAP_REQUESTS = [
    "محتاج احد يحل لي واجب الاحصاء بمقابل 100 ريال",
    "ابي احد يسوي لي البحث بمقابل مادي ضروري",
    "عندي مشروع في مادة الكترونيات ومحتاج احد يساعدني في الدائرة",
    "عندي بحث عن دور البروتين في الجسم ومحتاج احد يراجعه",
    "الدكتور كتب تعليقات على بحثي ومحتاج احد يساعدني اعدلها",
    "ابي احد يسوي لي تقرير عن اجهزة القياس في المختبر",
    "محتاج احد يكتب لي تقرير المختبر من مشاهدات التجربة",
    "ابي احد يسوي لي بحث عن استخدام تيليجرام في التعليم",
    "عندي تقرير عن التسويق في انستقرام ومحتاج احد يساعدني فيه",
    "مشروع تخرجي عن رضا الزبون ومحتاج احد يحلل الاستبيان",
    # فعل إنهاء مفرد + طلب جديد = طلب (لم يعد «حل»)
    "خلصت المحاضرة وما فهمت شي احد يشرح لي الدرس",
    "حليت نص الواجب وباقي سؤالين احد يساعدني فيهم",
    "سلمت التقرير الاول وباقي الثاني ابي احد يسويه لي",
    "انتهيت من الفصل الاول وابي احد يكمل لي البحث",
]


@pytest.mark.parametrize("text", TRAP_REQUESTS)
async def test_audit_trap_requests_now_alert(eng, text):
    assert await _decision(eng, text) == "accept", text


STILL_NO_ALERT = [
    # دقة: بلا كائن أكاديمي
    "يا بنات وش رايكم في هالفستان للتخرج",
    "بنات مين جايه الحفله بكره",
    "احتاج دكتور اسنان شاطر بالرياض",
    "عندي سكليف لبكره الحمدلله",
    "شباب وش افضل جوال بالسوق الحين",
    "مين يعرف مطعم حلو قريب من الجامعة",
    "ابي بوست حلو لحسابي في السناب",
    "مين عنده فيديو التخرج حق الدفعة يرسله",
    # سبام وإعلان مسعّر — باقٍ مكشوفاً بعد حذف كلماته العامة
    "تبي زيادة متابعين ومشاهدات ولايكات؟ تواصل معنا",
    "محتاج بروتين ومكملات غذائية اصلية؟ عندنا باقل سعر",
    "ابي احد يزيد لي متابعين ولايكات في حسابي",
    "مين يبي اجهزة الكترونيات مستعملة نظيفة للبيع",
    "خصم خاص على جميع الاجهزة لفترة محدودة اطلب الحين",
    "تعليقات ومشاهدات حقيقية لحسابك في التيك توك",
    "ملخصات جميع المواد ب 20 ريال بس تواصل خاص",
    "نحل الواجبات بسعر رمزي 30 ريال راسلني",
    "حل واجبات بمقابل رمزي للتواصل واتساب",
    "سعر البحث 150 ريال والتقرير 80 ريال للطلب خاص",
    "نسوي البحوث بمقابل مادي بسيط حياكم",
    "نسويلكم البحوث والتقارير بأسعار رمزية حياكم الخاص",
    "متوفر حل واجبات جميع المواد الدفع بعد التسليم",
    # حلّ حقيقي
    "خلاص لقيت احد يسوي البحث شكرا",
    "تم حل الواجب شكرا للجميع",
]


@pytest.mark.parametrize("text", STILL_NO_ALERT)
async def test_precision_spam_and_ads_kept(eng, text):
    assert await _decision(eng, text) != "accept", text


# ═══════════════════════════════════════════════════════════════════════
# آلية المحذوفات في دمج اللوحة (v19.8.0)
# ═══════════════════════════════════════════════════════════════════════
def _tomb_base(version: str = "16.3.0") -> dict:
    return {
        "_meta": {"version": version, "removed_terms": {
            "_note": "test",
            "16.3.0": {"ignore_signals.social_topics": ["ريال", "سعر", "خطوبه"],
                       "advertisement_signals.hard_signals": ["تيليجرام"],
                       "ignore_signals.old_topics": ["مقابل"]},
        }},
        "ignore_signals": {"social_topics": ["زواج", "مباراه"]},
        "advertisement_signals": {"hard_signals": ["سناب ادفع"], "medium_signals": ["خصم خاص"]},
    }


def test_tombstones_drop_base_removed_terms_from_unversioned_copy():
    import copy

    from dashboard.api import merge_base_keywords

    custom = {"ignore_signals": {"social_topics": ["زواج", "ريال", "سعر", "خطوبة", "كلمة مشرف"],
                                 "old_topics": ["مقابل", "قديم مخصص"]},
              "advertisement_signals": {"hard_signals": ["سناب ادفع", "تيليجرام"]}}
    before = copy.deepcopy(custom)
    out = merge_base_keywords(custom, _tomb_base())
    assert out["ignore_signals"]["social_topics"] == ["زواج", "كلمة مشرف", "مباراه"]  # «خطوبة» مطبّعة
    assert out["advertisement_signals"]["hard_signals"] == ["سناب ادفع"]
    assert out["ignore_signals"]["old_topics"] == ["قديم مخصص"]          # الوحدة المستعادة أيضاً
    assert out["advertisement_signals"]["medium_signals"] == ["خصم خاص"]
    meta = out["_meta"]
    assert meta["tombstoned"] == 5 and meta["custom_terms_kept"] == 2
    assert meta["version"] == "16.3.0" and meta["merged_over"] == "unversioned"
    assert custom == before                                             # لا تعديل في المكان


def test_tombstones_respect_copy_version():
    from dashboard.api import merge_base_keywords

    def copy_at(ver):
        c = {"ignore_signals": {"social_topics": ["زواج", "ريال"]}}
        if ver:
            c["_meta"] = {"version": ver}
        return c

    newer = _tomb_base("16.4.0")
    # نسخة مختومة بإصدار الحذف أو بعده: «ريال» إعادة مشرف واعية → تبقى
    kept = merge_base_keywords(copy_at("16.3.0"), newer)
    assert "ريال" in kept["ignore_signals"]["social_topics"] and kept["_meta"]["tombstoned"] == 0
    # نسخة أقدم من الحذف أو بلا إصدار → تُطرح
    for ver in ("16.2.0", None):
        out = merge_base_keywords(copy_at(ver), newer)
        assert "ريال" not in out["ignore_signals"]["social_topics"], ver
        assert out["_meta"]["tombstoned"] == 1
    # لا دمج إطلاقاً إن كانت النسخة ≥ الأساس
    same = copy_at("16.4.0")
    assert merge_base_keywords(same, newer) is same


def test_removed_terms_between_bounds():
    from dashboard.api import _removed_terms_between as rtb

    rm = {"_note": "x", "16.3.0": {"a.b": ["ريال"]}, "16.5.0": {"a.b": ["سعر"], "c.d": ["مقابل"]},
          "bad": {"a.b": ["x"]}, "16.4.0": "not-a-dict"}
    assert rtb(rm, None, "16.5.0") == {"a.b": {"ريال", "سعر"}, "c.d": {"مقابل"}}
    assert rtb(rm, "16.3.0", "16.5.0") == {"a.b": {"سعر"}, "c.d": {"مقابل"}}
    assert rtb(rm, "16.2.0", "16.4.0") == {"a.b": {"ريال"}}
    assert rtb(rm, "16.5.0", "16.5.0") == {}
    assert rtb(None, None, "16.5.0") == {} and rtb([], None, "16.5.0") == {}


def test_production_merge_reads_tombstones_from_file(monkeypatch):
    """الإنتاج: الأساس = config.KEYWORDS بلا _meta → الإصدار والمحذوفات من الملف الخام."""
    import config
    from dashboard.api import merge_base_keywords

    fresh = config.load_keywords(str(KW_PATH))
    assert "_meta" not in fresh
    monkeypatch.setattr(config, "KEYWORDS", fresh)
    custom = json.loads(json.dumps(fresh))                              # نسخة لوحة قديمة بلا _meta
    custom["ignore_signals"]["social_topics"] += ["ريال", "سعر", "مقابل", "كلمة مشرف"]
    custom["academic_objects"]["general_academic"]["terms"].append("حل")
    custom["advertisement_signals"]["hard_signals"] += ["تيليجرام", "انستقرام", "خصم خاص", "عرض خاص"]
    out = merge_base_keywords(custom)
    topics = {_n(x) for x in out["ignore_signals"]["social_topics"]}
    assert not ({_n("ريال"), _n("سعر"), _n("مقابل")} & topics)
    assert "كلمة مشرف" in out["ignore_signals"]["social_topics"]
    assert _n("حل") not in {_n(x) for x in out["academic_objects"]["general_academic"]["terms"]}
    hard = {_n(x) for x in out["advertisement_signals"]["hard_signals"]}
    assert not ({_n("تيليجرام"), _n("انستقرام"), _n("خصم خاص"), _n("عرض خاص")} & hard)
    assert out["_meta"]["tombstoned"] == 8
    assert out["_meta"]["version"] == _kw()["_meta"]["version"]


async def test_hydrate_applies_tombstones_and_logs(db, monkeypatch, tmp_path):
    import types

    import config
    from loguru import logger

    from dashboard import api

    fresh = config.load_keywords(str(KW_PATH))
    monkeypatch.setattr(config, "KEYWORDS", fresh)
    monkeypatch.setattr(api, "KW_FILE", tmp_path / "keywords_dashboard.json")
    old_copy = json.loads(json.dumps(fresh))
    old_copy["ignore_signals"]["social_topics"] += ["ريال", "كلمة مشرف"]
    await db._execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?)",
        (api.KEYWORDS_KEY, json.dumps(old_copy, ensure_ascii=False)),
    )
    await db._commit()
    lines: list = []
    sink = logger.add(lambda m: lines.append(str(m)), level="INFO")
    try:
        bot = types.SimpleNamespace(db=db, filter=types.SimpleNamespace(reload_keywords=lambda p: None))
        await api.hydrate_dashboard(bot)
    finally:
        logger.remove(sink)
    written = json.loads(api.KW_FILE.read_text(encoding="utf-8"))
    topics = written["ignore_signals"]["social_topics"]
    assert "ريال" not in topics and "كلمة مشرف" in topics
    assert written["_meta"]["tombstoned"] == 1
    assert any("1 removed by base tombstones" in ln for ln in lines), lines[-3:]
