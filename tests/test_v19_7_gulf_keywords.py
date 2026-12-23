"""
tests/test_v19_7_gulf_keywords.py — v19.7.0 / keywords.json v16.2.0

* اعتماد ملف v16.1 + إثراء خليجي (سعودي/كويتي/إماراتي/قطري/بحريني/عماني) تعليمي:
  عينات طلبات تُقبل، وغير طلبات/إعلانات لا تُقبل.
* استثناءات التجاهل (ignore_signals._exceptions): «جامعه الملك سعود»، «كم السعر»…
  تُخفى قبل فحص مُشغّلات التجاهل فقط — أي كلمة تجاهل أخرى تبقى فعّالة.
* عبارة الحل المسبوقة بنافٍ/شرط لا تُحتسب حلاً، والطلب الواقع داخل عبارة الحل مفعولٌ لها.
* سابقة «هال» الخليجية (هالواجب/هالبحث).
* سلامة الملف: الإصدار، لا تكرار، حدود اللوحة، FastGate، خرائط اللهجة الحرجة فعّالة.
* merge_base_keywords: نسخة الإنتاج بلا _meta تُدمج فعلاً، إضافات المشرف تبقى،
  غير القابل للتحرير يأتي من الأساس، ولا دمج متكرر بعد ختم الإصدار.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
KW_PATH = ROOT / "keywords.json"

_AR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ئ": "ي", "ؤ": "و"})


def _n(s: str) -> str:
    return " ".join(str(s).lower().translate(_AR).split())


def _kw() -> dict:
    return json.loads(KW_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def flt():
    # يُبنى من الملف مباشرة: اختبارات اللوحة تعدّل config.KEYWORDS في مكانها.
    from filter_engine import EnhancedFilter

    f = EnhancedFilter()
    f._load_keyword_sets(_kw())
    return f


async def _decision(flt, text: str) -> str:
    return (await flt.analyze(text))["decision"]


# ═══════════════════════════════════════════════════════════════════════
# سلامة الملف
# ═══════════════════════════════════════════════════════════════════════
def test_keywords_version_and_adopted_v16_1_content():
    kw = _kw()
    ver = tuple(int(x) for x in kw["_meta"]["version"].split("."))
    assert ver >= (16, 2, 0)                                  # v16.3.0 (v19.8.0) يبني فوقه
    assert any("v16.1.0" in str(x) for x in kw["_meta"]["fixes_changelog"])
    ao = kw["academic_objects"]
    for grp in ("video_editing", "translation_writing", "subjects_english",       # من v16.1
                "tutoring_gulf", "gulf_standard_tests", "explain_solve_phrases"):  # v16.2
        assert grp in ao and ao[grp]["terms"], grp
    assert len(kw["request_phrases"]["english_requests"]) >= 30
    exams = ao["exams_quizzes"]["terms"]
    assert "final exam" in exams and "mid exam" in exams
    assert not any("_" in t for t in exams), "مدخلات بشرطة سفلية لا تطابق نصاً حقيقياً"
    assert len(kw["university_context"]["gulf_universities"]) >= 80
    # الغامض من v16.1 موجّه لـ generic_ambiguous (وزن < 0.5) لا لمجموعته
    gen = {_n(t) for t in ao["generic_ambiguous"]["terms"]}
    for t in ("فيديو", "شرح", "بزنس", "design", "paper"):
        assert _n(t) in gen, t


def test_keywords_no_duplicates_within_lists():
    dups = []

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if k != "test_cases":
                    walk(v, f"{path}.{k}")
        elif isinstance(node, list) and node and all(isinstance(x, str) for x in node):
            seen = set()
            for x in node:
                if _n(x) in seen:
                    dups.append((path, x))
                seen.add(_n(x))

    walk(_kw(), "")
    assert not dups, dups[:10]


def test_new_academic_groups_do_not_duplicate_other_groups():
    """آخر مجموعة في الترتيب تحسم الوزن — مصطلح مكرر في مجموعة جديدة يغيّر وزن القديم."""
    ao = _kw()["academic_objects"]
    new_groups = {"video_editing", "translation_writing", "subjects_english", "tutoring_gulf",
                  "gulf_standard_tests", "explain_solve_phrases"}
    first = {}
    clashes = []
    for grp, data in ao.items():
        if not isinstance(data, dict):
            continue
        for t in data.get("terms", []):
            k = _n(t)
            if k in first and first[k] != grp and (grp in new_groups or first[k] in new_groups):
                clashes.append((t, first[k], grp))
            first.setdefault(k, grp)
    assert not clashes, clashes[:10]


def test_keywords_fit_dashboard_limits():
    from config import load_keywords
    from dashboard import api

    filtered = load_keywords(str(KW_PATH))  # ما يحفظه keywords_save فعلاً (فئات config فقط)
    units = api._iter_units(filtered)
    assert len(units) <= api.MAX_UNITS
    assert max(len(v) for v in units.values()) <= api.MAX_ENTRIES_PER_UNIT
    assert all(len(t) <= api.MAX_ENTRY_LENGTH for v in units.values() for t in v)
    assert len(json.dumps(filtered, ensure_ascii=False).encode("utf-8")) < api.MAX_IMPORT_BYTES
    # مفتاح الاستثناءات وصفي (_) فلا يظهر كوحدة قابلة للتحرير
    assert not any("_exceptions" in p for p in units)


def test_fast_gate_builds_within_limits(flt):
    import fast_gate

    g = fast_gate.FastGate()
    assert g.build_from_filter(flt)
    assert 5000 < g.source_terms
    assert g.patterns_count < fast_gate._MAX_PATTERNS


def test_critical_dialect_mappings_stay_active(flt):
    """مصدر الخريطة يُعطَّل إن احتواه مصطلح معروف — هذه يجب أن تبقى فعّالة."""
    pat = flt._dialect_pattern.pattern
    active = {k for k in flt._dialect_map if re.escape(k) in pat}
    for src in ("الحين", "بكره", "الليله", "ابغا", "ابغاه", "يكتبلي", "يحللي",
                "يفزع", "تورطت", "توهقت", "مزنوق", "مو قادر"):
        assert src in active, src


# ═══════════════════════════════════════════════════════════════════════
# عينات خليجية (قرار المحرك الكامل)
# ═══════════════════════════════════════════════════════════════════════
GULF_REQUESTS = [
    "منو يعرف يحل واجب الاقتصاد؟",                     # كويتي
    "ياجماعه الخير اكو احد يدرس رياضيات؟",
    "شي حد يعرف يسوي تقرير؟",                          # إماراتي
    "في حد يعرف يحل واجب الكيمياء؟",
    "حد فاضي يساعدني بالمشروع؟",
    "مين تعرف معلمه خصوصيه في جده؟",
    "بغيت حد يساعدني في الاسايمنت",
    "باغي حد يسوي لي بحث عن التلوث",
    "يبيلي احد يشرح لي الفيزياء",
    "تكفين ساعديني في الواجب",
    "ممكن تساعدوني بحل الواجب؟",
    "عندي ميد باجر ومافهمت شي، احد يشرح لي اونلاين",
    "وايد صعب الواجب، منو يعرف يحله؟",
    "مب عارفه احل الواجب، حد يساعدني",
    "محتاجه معلمه تاسيس لولدي",
    "ابغى دروس خصوصيه قدرات",
    "احد عنده ملزمه الاحصاء؟",
    "مين يعرف يحل مسائل الكالكولس",
    "ابا حد يسوي لي البريزنتيشن",
    "مين يسوي تقرير تدريب تعاوني؟",
    "فكوني من هالواجب احد يحله؟",                       # سابقة «هال»
    "ما لقيت احد يساعدني في البحث",                     # نفي + عبارة حل = المشكلة قائمة
    "اذا لقيت احد يسوي الواجب بلغوني",                  # شرط + عبارة حل
    "مين فاضي يساعدني بالواجب",
    "احد يسويلي بحث عن التلوث",
    "مين يكتب لي تقرير عن التدريب",
    "ممكن احد يشرح لي الدرس الرابع؟",
    "اكو احد يعرف يسوي بوربوينت عن الذكاء الاصطناعي",
    "منو فاضي يساعدني بالواجب الليلة",
]


@pytest.mark.parametrize("text", GULF_REQUESTS)
async def test_gulf_requests_accepted(flt, text):
    assert await _decision(flt, text) == "accept"


GULF_NON_REQUESTS = [
    "صباح الخير يا شباب",
    "ابي احد يوصلني للجامعه كل يوم",                    # توصيل لا خدمة تعليمية
    "احد رايح الجامعه بكره؟ ابي اروح معه",
    "ابي مشوار للمطار باجر",
    "شقه للايجار قريب من الجامعه",
    "يا ليت الاختبار يتأجل",                            # تمنٍّ لا طلب
    "تم الحل شكرا للجميع",
    "الحمدلله خلصت الترم",
    "ابي سياره للبيع رخيصه",
]


@pytest.mark.parametrize("text", GULF_NON_REQUESTS)
async def test_gulf_non_requests_not_accepted(flt, text):
    assert await _decision(flt, text) != "accept"


GULF_ADS = [
    "نسوي لكم جميع الواجبات والبحوث بأسعار رمزيه تواصلوا واتساب",
    "حل واجبات واختبارات وكويزات مضمون الدرجه الكامله راسلونا",
    "معلمه تأسيس خبره بالقراءه والكتابه حياكم الخاص",
    "متوفر حل جميع اسايمنتات البرمجه بايثون جافا، الدفع بعد التسليم",
    "نسويلكم سيرة ذاتيه احترافيه بسعر حلو",
]


@pytest.mark.parametrize("text", GULF_ADS)
async def test_gulf_provider_ads_ignored(flt, text):
    assert await _decision(flt, text) == "ignore"


# ═══════════════════════════════════════════════════════════════════════
# استثناءات التجاهل
# ═══════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("text", [
    "ابي احد يسوي لي مشروع تخرج نظم معلومات جامعة الملك سعود",
    "ابي بحث عن الملكيه الفكريه ضروري",
    "ابي بحث عن السياحه في المملكه",
    "ابي احد يحل لي الواجب وكم السعر؟",
    "محتاج احد يسوي البحث مقابل مبلغ",
])
async def test_ignore_exceptions_do_not_kill_requests(flt, text):
    assert await _decision(flt, text) == "accept"


@pytest.mark.parametrize("text", [
    "ابي اخبار الملك اليوم",                                       # سياسة: يبقى تجاهلاً
    "ابي احد يسوي لي بحث جامعة الملك سعود وابي سواق",           # كلمة تجاهل أخرى خارج العبارة
])
async def test_ignore_exceptions_keep_other_ignore_triggers(flt, text):
    assert await _decision(flt, text) == "ignore"


def test_ignore_exception_masking_is_local(flt):
    masked = flt._mask_ignore_exceptions("ابي مشروع جامعه الملك سعود والملك")
    assert "جامعه الملك سعود" not in masked
    assert masked.rstrip().endswith("والملك")  # خارج العبارة لا يُمس
    assert len(masked) == len("ابي مشروع جامعه الملك سعود والملك")  # المواضع ثابتة


def test_ignore_exceptions_absent_is_noop():
    from filter_engine import EnhancedFilter

    kw = _kw()
    kw["ignore_signals"].pop("_exceptions", None)
    f = EnhancedFilter()
    f._load_keyword_sets(kw)
    assert f._ignore_exc_re is None
    assert f._mask_ignore_exceptions("جامعه الملك سعود") == "جامعه الملك سعود"


# ═══════════════════════════════════════════════════════════════════════
# عبارات الحل
# ═══════════════════════════════════════════════════════════════════════
def test_negated_before(flt):
    assert flt._negated_before("ما لقيت حل", 3)
    assert flt._negated_before("دورت وما لقيت احد", 9)
    assert flt._negated_before("ما قد لقيت حل", 6)
    assert flt._negated_before("اذا لقيت احد", 4)
    assert not flt._negated_before("خلاص لقيت احد", 5)
    assert not flt._negated_before("لقيت حل", 0)


async def test_negated_resolution_is_not_resolution(flt):
    # كان يُتجاهل قبل v19.7.0 («لقيت حل» تُحتسب حلاً رغم «ما»)
    assert await _decision(flt, "احد يساعدني ما لقيت حل للواجب") == "accept"
    assert await _decision(flt, "ما خلصت البحث واحتاج احد يساعدني") == "accept"


async def test_request_inside_resolution_phrase_is_resolved(flt):
    assert await _decision(flt, "خلاص لقيت احد يسوي البحث شكرا") == "ignore"
    assert await _decision(flt, "تم الحل شكرا للجميع") == "ignore"


# ═══════════════════════════════════════════════════════════════════════
# سابقة «هال»
# ═══════════════════════════════════════════════════════════════════════
def test_hal_demonstrative_prefix():
    from filter_engine import valid_word_boundary

    assert valid_word_boundary("هالواجب", 3)
    assert valid_word_boundary("بالواجب", 3)          # السوابق القديمة كما هي
    assert not valid_word_boundary("تشرح", 1)          # «ت» ليست سابقة
    assert not valid_word_boundary("وهالواجب", 4)      # 4 أحرف > الحد


# ═══════════════════════════════════════════════════════════════════════
# دمج نسخة اللوحة مع الأساس
# ═══════════════════════════════════════════════════════════════════════
def _merge_fixture():
    base = {
        "_meta": {"version": "16.2.0"},
        "academic_objects": {
            "a": {"_weight_hint": 1.0, "terms": ["x", "y"]},
            "new": {"_weight_hint": 0.8, "terms": ["z"]},
        },
        "help_expressions": ["فزعه", "ساعدوني", "مساله"],
        "negation": {"resolution_phrases": ["تم الحل", "لقيت احد"]},
        "dialect_mapping": {"intent": {"ابا": "ابي", "باغي": "ابي"}},
    }
    # نسخة إنتاج قديمة: بلا _meta (config.KEYWORDS لا يحملها) + تعديلات المشرف
    custom = {
        "academic_objects": {
            "a": {"_weight_hint": 0.5, "terms": ["x", "مخصص"]},
            "old": {"_weight_hint": 0.9, "terms": ["x", "قديم مخصص"]},
        },
        "help_expressions": ["فزعه", "استغاثه", "مسأله"],
        "negation": {"resolution_phrases": ["تم الحل"]},
        "dialect_mapping": {"intent": {"ابا": "ابي"}},
    }
    return base, custom


def test_merge_unversioned_production_copy():
    import copy

    from dashboard.api import merge_base_keywords

    base, custom = _merge_fixture()
    before = copy.deepcopy(custom)
    out = merge_base_keywords(custom, base)
    ao = out["academic_objects"]
    assert ao["a"]["terms"] == ["x", "مخصص", "y"]          # إضافة المشرف تبقى + الجديد
    assert ao["a"]["_weight_hint"] == 1.0                    # الوزن غير قابل للتحرير → الأساس
    assert ao["new"]["terms"] == ["z"]
    assert ao["old"] == {"_weight_hint": 0.9, "terms": ["قديم مخصص"]}  # المخصص فقط يُستعاد
    assert out["help_expressions"] == ["فزعه", "استغاثه", "مسأله", "ساعدوني"]  # تطبيع: مسأله=مساله
    assert out["negation"]["resolution_phrases"] == ["تم الحل", "لقيت احد"]   # غير قابل للتحرير
    assert out["dialect_mapping"]["intent"] == {"ابا": "ابي", "باغي": "ابي"}
    meta = out["_meta"]
    assert meta["version"] == "16.2.0" and meta["merged_over"] == "unversioned"
    assert meta["merged_from_base"] == 2 and meta["custom_units_restored"] == 1
    assert custom == before                                 # لا تعديل في المكان
    assert merge_base_keywords(out, base) is out             # نفس الإصدار → لا دمج


def test_merge_reads_base_version_from_file(monkeypatch):
    import config
    from dashboard.api import _base_keywords_version, merge_base_keywords

    assert _base_keywords_version() == _kw()["_meta"]["version"]
    fresh = config.load_keywords(str(KW_PATH))
    assert "_meta" not in fresh                              # سبب العطل الأصلي
    monkeypatch.setattr(config, "KEYWORDS", fresh)
    custom = {"help_expressions": ["فزعه", "استغاثه مخصصه"]}
    out = merge_base_keywords(custom)                        # base=None → config + نسخة الملف
    assert out is not custom
    assert out["_meta"]["version"] == _kw()["_meta"]["version"]
    assert "استغاثه مخصصه" in out["help_expressions"]
    avail = {_n(t) for t in out["implicit_request_patterns"]["availability_question"]}
    assert _n("منو يعرف") in avail                           # مصطلحات الأساس الجديدة وصلت


def test_stamp_base_version_on_saved_copy():
    from dashboard.api import _stamp_base_version

    kw = {"help_expressions": ["فزعه"]}
    _stamp_base_version(kw)
    assert kw["_meta"]["version"] == _kw()["_meta"]["version"]
    kw2 = {"_meta": {"version": "1.0.0", "other": 1}}
    _stamp_base_version(kw2)
    assert kw2["_meta"] == {"version": _kw()["_meta"]["version"], "other": 1}


async def test_hydrate_merges_unversioned_copy_and_syncs_config(db, monkeypatch, tmp_path):
    """الإقلاع: نسخة اللوحة القديمة (بلا _meta) تُدمج مع الأساس، ويُحدَّث config.KEYWORDS
    لتعرض اللوحة ما يعمل به المحرك فعلاً (كان يعرض الأساس الخام بعد كل إعادة تشغيل)."""
    import types

    import config
    from dashboard import api

    fresh = config.load_keywords(str(KW_PATH))
    monkeypatch.setattr(config, "KEYWORDS", fresh)              # يُستعاد بعد الاختبار
    monkeypatch.setattr(api, "KW_FILE", tmp_path / "keywords_dashboard.json")
    old_copy = json.loads(json.dumps(fresh))
    old_copy["help_expressions"] = ["فزعه", "استغاثه من اللوحه"]  # تعديل مشرف قديم
    await db._execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?)",
        (api.KEYWORDS_KEY, json.dumps(old_copy, ensure_ascii=False)),
    )
    await db._commit()

    reloaded = []
    bot = types.SimpleNamespace(db=db, filter=types.SimpleNamespace(reload_keywords=reloaded.append))
    await api.hydrate_dashboard(bot)

    assert reloaded == [str(api.KW_FILE)]
    written = json.loads(api.KW_FILE.read_text(encoding="utf-8"))
    assert written["_meta"]["version"] == _kw()["_meta"]["version"]
    assert "استغاثه من اللوحه" in written["help_expressions"]     # إضافة المشرف باقية
    base_help = {_n(t) for t in _kw()["help_expressions"]}
    assert base_help <= {_n(t) for t in written["help_expressions"]}  # والأساس الجديد وصل
    assert config.KEYWORDS["_meta"]["version"] == _kw()["_meta"]["version"]  # اللوحة = المحرك
    assert "استغاثه من اللوحه" in config.KEYWORDS["help_expressions"]
