# -*- coding: utf-8 -*-
"""v20.0.0: إطار الطلب («مَن يخدم مَن؟») ودمجه في محرك الفلترة.

المقصود حماية القواعد البنيوية لا قائمة جمل: التصريف، الدور، نقاط الدمج في
النواة، تكافؤ البوابة السريعة، ومفتاح الرجوع.
"""
import asyncio
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import filter_engine as FE  # noqa: E402
from filter_engine import EnhancedFilter, valid_starts, valid_word_boundary  # noqa: E402
from fast_gate import FastGate  # noqa: E402


@pytest.fixture(autouse=True, scope="module")
def _production_thresholds():
    """اختبارات اللوحة تغيّر العتبات حياً على CFG المشترك؛ نثبّت قيم الإنتاج هنا."""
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
    assert g.build_from_filter(flt)
    return g


def _run(flt, text):
    return asyncio.run(flt.analyze(text))


def _frame(flt, text):
    return flt._frames.analyze(flt._clean(text)[0])


# ── التصريف ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("token,person,benefit", [
    ("يحل", 3, ""), ("يسويلي", 3, "S"), ("يشرحها", 3, ""), ("تشرحلي", 3, "S"),
    ("يحلهالي", 3, "S"), ("احل", 1, ""), ("نحل", 1, ""), ("احلها", 1, ""),
    ("نسويلكم", 1, "Y"), ("يحلكم", 3, "Y"), ("يسويله", 3, "O"), ("يسوون", 3, ""),
])
def test_verb_person_and_beneficiary(flt, token, person, benefit):
    v = flt._frames._verb(token)
    assert v is not None and (v[0], v[2]) == (person, benefit)


@pytest.mark.parametrize("token", ["واجب", "بعد", "جامعه", "احد", "يعرف", "كتاب", "اختبار", "الان"])
def test_non_service_words_are_not_verbs(flt, token):
    assert flt._frames._verb(token) is None


# ── الدور: نفس الكلمات تقريباً، علاقة مختلفة ─────────────────────────────
@pytest.mark.parametrize("text,role", [
    ("ابي احد يحل لي الواجب", "request"),
    ("تبون احد يحل لكم الواجب", "offer"),
    ("اللي يقدر يحل واجب الاحصاء يكلمني", "request"),
    ("اللي يبي حل واجب الاحصاء يكلمني", "offer"),
    ("اختي تبي احد يدرسها فيزياء", "request"),
    ("مو لي لاختي، تبي احد يحل لها واجب الكيمياء", "request"),
    ("تبي احد يدرسك فيزياء", "offer"),
    ("احل لك الواجب", "offer"),
    ("ما عرفت احل الواجب", "request"),
    ("محتاج احد يحل عنك؟", "offer"),
    ("مين عنده واجب ويبي احد يحله له؟", "offer"),
    ("ابي اشتري جوال جديد", "self"),
    ("احد يعرف متى الاختبار", "info"),
    ("المعلمه اللي تشرح الرياضيات غايبه", ""),
    ("ما ابي احد يسوي بحثي", ""),
    ("لقيت احد يسوي البحث", ""),
])
def test_roles(flt, text, role):
    assert _frame(flt, text).role == role


# ── القرار الكامل لكل سبب جذري ───────────────────────────────────────────
@pytest.mark.parametrize("text", [
    # كلمة موضوع غير دراسي خارج الطلب أو داخل عنوان البحث
    "انا في سكن الجامعه وابي احد يدرسني رياضيات",
    "عندي حفله بكره وما حليت الواجب، احد يحله لي؟",
    "ابي بحث عن السيارات الكهربائية مع المراجع",
    # النفي يخص الحاجة الأولى فقط
    "ما ابي مكاتب، ابي طالبه تشرح لي المحاسبه",
    # طلب مكتمل البنية بلا عبارة محفوظة
    "رشحوا لي مدرسه انجليزي", "اخوي يدور مدرس كيمياء",
    "كم سعر حل واجب محاسبه؟", "حدا يساعدني بواجب الرياضيات",
    # كلمة تواصل/سعر واحدة من الطالب نفسه
    "اللي يعرف يسوي بوربوينت يكلمني خاص", "ابي مدرس رياضيات بسعر مناسب",
    # «بيع» ليست «بيعرف»
    "مين بيعرف يعمل بوربوينت؟",
    # طلب جديد مكتمل بعد حل طلب سابق
    "لقيت مدرس للفيزياء بس ابي مدرس كيمياء بعد",
])
def test_requests_now_accepted(flt, gate, text):
    r = _run(flt, text)
    assert r["decision"] == "accept", (text, r["confidence"], r["reasons"])
    assert r["valid"] is True and r["keyword"]
    assert gate.evaluate(text)[0] == "analyze"


@pytest.mark.parametrize("text", [
    "تبون احد يحل لكم الواجبات؟ انا موجود", "مو فاهم الدرس؟ اشرح لك اونلاين",
    "احل كويزات واختبارات الي محتاج خاص", "مين عنده واجب ويبي احد يحله له؟",
    "ابي اعرف متى تسليم الواجب", "ابي احذف ماده الاحصاء", "ابي اشتري جوال جديد",
    "شباب متى الاختبار؟", "ما ابي احد يسوي بحثي شكرا",
    "ابي شقه قريبه من الجامعه", "مين يساعد في نقل العفش اليوم",
])
def test_non_requests_ignored(flt, text):
    assert _run(flt, text)["decision"] == "ignore"


def test_request_without_any_topic_goes_to_review(flt):
    # «ما فهمت محاضرة اليوم» و«مساعده في الاحصاء» تُقبلان منذ v20.3.0 (test_v20_3_study_need.py)
    assert _run(flt, "ابي احد يساعدني")["decision"] == "review"


def test_topic_word_with_its_own_need_still_vetoes(flt):
    assert _run(flt, "ابي احد يسوي لي بحث وابي سواق")["decision"] == "ignore"


def test_place_is_not_a_service_object(flt):
    assert _run(flt, "ابي مطعم زين قريب من الجامعه")["decision"] != "accept"


def test_english_subject_is_not_urgent(flt):
    assert _run(flt, "ابي مدرس الانجليزي لاخوي")["urgent"] is False
    assert _run(flt, "ابي مدرس انجليزي الان")["urgent"] is True


# ── المسافة بالكلمات من نهاية العبارة ────────────────────────────────────
def test_distance_is_measured_in_words_from_phrase_end(flt):
    text = "ابي احد يساعدني في الفيزياء"
    end, obj = len("ابي احد يساعدني"), text.index("فيزياء")
    assert flt._object_distance(text, 0, end, obj, 6) == 1.0
    assert flt._calculate_distance_score(0, obj, len(text)) < 0.5  # القياس القديم بالحروف


def test_weighted_confidence_bounds():
    w = EnhancedFilter._weighted_confidence
    assert w(0, 0, 0, 0, False, 0) == 0.0
    assert w(1.5, 1, 1, 1, True, 9) == 1.0
    assert w(1, 0, 0, 0, False, 0) < w(1, 1, 0, 0, False, 0)


# ── البوابة: رفضها ⊆ تجاهل المحرك ────────────────────────────────────────
_WORDS = (
    "ابي احد يحل لي الواجب مين يعرف مدرس فيزياء اللي يقدر يسوي بحث يكلمني خاص ما فهمت "
    "الدرس كم سعر المشروع رشحوا لي معلمه اختي تحتاج شرح بكره ضروري الجامعه متى الاختبار "
    "شباب لقيت خلاص كيف احل السؤال ممكن ملخص الماده عندي لكن ، ؟ تبون لكم نسوي سياره"
).split()


def test_gate_never_rejects_what_engine_surfaces(flt, gate):
    rnd = random.Random(20)
    texts = [" ".join(rnd.choices(_WORDS, k=rnd.randint(2, 10))) for _ in range(1500)]

    async def _all():
        return [(await flt.analyze(t))["decision"] for t in texts]

    lost = [t for t, d in zip(texts, asyncio.run(_all()))
            if d != "ignore" and gate.evaluate(t)[0] == "reject"]
    assert lost == []


def test_analyzer_never_raises_internally(flt):
    """analyze() فشل-آمن فيخفي الأخطاء؛ نفحص المسار الداخلي مباشرة."""
    rnd = random.Random(7)
    odd = ["", " ", "؟", "بس", "و", "ف ف", "كم", "ممكن", "اللي", "123", "abc ؟ لكن", "ل" * 130]
    for t in odd + [" ".join(rnd.choices(_WORDS, k=rnd.randint(1, 14))) for _ in range(3000)]:
        c = flt._clean(t)[0]
        if c:
            flt._frames._analyze(c)


# ── البحث من المواضع الصالحة ≡ البحث ثم الترشيح ──────────────────────────
@pytest.mark.parametrize("compact", [True, False])
def test_search_valid_equals_filtered_search_all(flt, monkeypatch, compact):
    monkeypatch.setattr(FE, "_trie_compact_enabled", lambda: compact)
    rnd = random.Random(3)
    texts = ["والواجب وللاختبار بالبحث فالمشروع", "x" * 1005 + " واجب", "كالواجب،احد"] + [
        "".join(rnd.choices("ابوفلكهمن يحت،? a1", k=rnd.randint(1, 60))) for _ in range(300)
    ] + [" ".join(rnd.choices(_WORDS, k=8)) for _ in range(150)]
    for name in ("_request_trie", "_context_trie", "_ignore_trie"):
        src = getattr(flt, name, None)
        if src is None:
            continue
        trie = FE.WeightedTrie(set(src._words))
        for t in texts:
            want = [m for m in trie.search_all(t) if valid_word_boundary(t, m[2])]
            assert trie.search_valid(t) == want
            assert trie.search_valid(t, first_only=True) == want[:1]
    for t in texts:
        assert list(valid_starts(t)) == [i for i in range(min(len(t), 1000)) if valid_word_boundary(t, i)]


# ── مفتاح الرجوع ─────────────────────────────────────────────────────────
def test_switch_off_restores_previous_decisions(monkeypatch):
    monkeypatch.setenv("REQUEST_FRAME", "false")
    old = EnhancedFilter()
    g = FastGate()
    g.build_from_filter(old)
    assert old._frame_on is False
    # قرارات v19.9.0 كما قيست قبل التعديل
    for text, decision in [
        ("انا في سكن الجامعه وابي احد يدرسني رياضيات", "ignore"),
        ("رشحوا لي مدرسه انجليزي", "ignore"),
        ("ابي مدرس رياضيات بسعر مناسب", "review"),
        ("تبون احد يحل لكم الواجبات؟ انا موجود", "accept"),
        ("ابي احذف ماده الاحصاء", "accept"),
        ("ابي احد يحل لي الواجب", "accept"),
    ]:
        assert _run(old, text)["decision"] == decision, text
    assert g.evaluate("رشحوا لي مدرسه انجليزي")[0] == "reject"


def test_reload_rebuilds_analyzer(flt):
    before = flt._frames
    flt.reload_keywords()
    assert flt._frames is not before and flt._frames._stems == before._stems


# ═══════════════════════ v20.1.0 ═══════════════════════
def test_constants_are_in_normalized_form(flt):
    """كلمة لا تخرج من التطبيع بصيغتها لا تُطابَق أبداً («اسئله» تصير «اسيله»)."""
    import request_frame as RF
    dead = {
        (name, w) for name, words in vars(RF).items()
        if isinstance(words, frozenset) and name != "_PUNCT"
        for w in words if flt._clean(w)[0] != w
    }
    assert not dead


@pytest.mark.parametrize("raw,clean", [
    ("اااابي", "ابي"), ("ضروووري", "ضروري"), ("رياضياات", "رياضيات"), ("بهالواجب", "بالواجب"),
    ("لهالماده", "للماده"), ("تعيين", "تعيين"), ("الله", "الله"), ("ممكن", "ممكن"),
])
def test_noisy_spelling_is_normalized(flt, raw, clean):
    assert flt._clean(raw)[0] == clean


@pytest.mark.parametrize("text,role", [
    ("مافهمت الدرس", "request"), ("مابي احد يحل بحثي", ""),       # النافي الملتصق
    ("امي معلمه وتساعدني بالواجب", ""),                           # هي، لا أنتِ
    ("احد زملائي يشرح افضل من الدكتور", ""),                      # واحد من معلومين
    ("احد يعطي دروس تقويه احياء", "request"),
    ("في ناس تدفع لاحد يسوي مشروعها", "chatter"),                 # عمل لغائب
    ("اللي مزنوق بمشروع يراسلني", "offer"),
    ("احتاج دكتور اسنان", "other"),
    ("وين احصل قهوه مختصه", "info"),                              # رأس الاسم قهوه
    ("احد يشرح لي وش صار بالمباراه", ""),
    ("شنو احسن مدرس كيمياء عندكم؟", "request"),
    ("محد يعرف يحل هالمسأله؟", "request"),
    ("ما عرفنا متى الاختبار", ""),                               # معلومة لا عجز دراسي
])
def test_roles_v20_1(flt, text, role):
    assert _frame(flt, text).role == role


@pytest.mark.parametrize("text", [
    "ااابي احد يحل الواجب", "ممكن احد يساعدني بهالواجب",
    "urgent ابي احد يسوي assignment",                             # العربية تحمل الطلب
    "احد يحل فيزيا؟ ابي احد يشرحها",                               # همزة ساقطة
    "عندنا عزيمه اليوم وباقي علي التقرير، احد يكمله عني؟",          # الضمير يعود على عمل سابق
    "ما فهمت الفرق بين المتوسط والوسيط احد يوضح لي",
    "صورت الاسئلة بالقروب، احد يحلها؟",
    "ابغى بحث جاهز بسعر رمزي", "احد يشتغل على spss هنا؟",
])
def test_requests_accepted_v20_1(flt, gate, text):
    r = _run(flt, text)
    assert r["decision"] == "accept", (text, r["confidence"], r["reasons"])
    assert gate.evaluate(text)[0] == "analyze"


@pytest.mark.parametrize("text", [
    "ابي احد يصلح لابتوبي",           # «لاب» داخل كلمة أخرى ليست موضوعاً
    "ابغى مصمم ديكور لغرفتي", "احتاج دكتور اسنان شاطر بالرياض",
    "احد زملائي يشرح افضل من الدكتور", "امي معلمه وتساعدني بالواجب",
    "في ناس تدفع لاحد يسوي مشروعها وهذا غلط", "وين احصل قهوه مختصه",
    "احد يشرح لي وش صار بالمباراه امس", "اللي مزنوق بمشروع يراسلني",
    "بحث جاهز بسعر رمزي للتواصل واتساب", "حياكم خاص للبحوث",
])
def test_not_accepted_v20_1(flt, text):
    assert _run(flt, text)["decision"] != "accept"


def test_academic_struggle_is_never_dropped(flt):
    # كانت مراجعة؛ بقرار المالك في v20.3.0 تصل للأعضاء
    r = _run(flt, "مو قادر استوعب درس الكسور")
    assert r["decision"] == "accept" and r["valid"] and "request_class" not in r


def test_fully_english_policy_unchanged(flt):
    assert _run(flt, "need help in statistics project")["decision"] == "ignore"


def test_gate_scan_limit_uses_raw_length(gate):
    """التنظيف يقلّص الحرف المكرر؛ النص الضخم يبقى خارج مسح البوابة."""
    assert gate.evaluate("ا" * 20000)[0] == "analyze"


# ═══════════════════════ v20.2.0: critical_priority_requests ═══════════════════════
CRITICAL = EnhancedFilter.CRITICAL_CLASS
OWNER_50 = [
    "أبي أحد يحل لي واجب.",
    "ابغى أحد يحل لي واجب.",
    "ابغا احد يساعدني في الواجب.",
    "من يعرف شخص يسوي واجبات؟",
    "من يعرف شخص يحل تكاليف؟",
    "عندي بحث أريد أحد يسويه.",
    "عندي بحث أبغي أحد يساعدني فيه.",
    "عندي بحث أبغي مختص.",
    "عندي بحث أبغي شخص يسويه.",
    "عندي بحث أبغا أحد يشتغل عليه.",
    "عندي مشروع أبي أحد يسويه.",
    "عندي مشروع أبغي أحد ينفذه.",
    "عندي تكليف أبي أحد يحله.",
    "عندي واجب أبغى أحد يحله.",
    "عندي اسايمنت أبي أحد يسويه.",
    "عندي تقرير أبي أحد يكتبه.",
    "عندي بوربوينت أبي أحد يجهزه.",
    "عندي عرض أبي أحد يسويه.",
    "عندي مشروع تخرج أبي أحد يساعدني فيه.",
    "عندي ملف أبي أحد يشتغل عليه.",
    "من يعرف أحد يحل واجبات؟",
    "من يعرف شخص يسوي بحث؟",
    "من يعرف أحد يكتب تقارير؟",
    "من يعرف مختص في البحوث؟",
    "من يعرف شخص يسوي مشاريع؟",
    "من يعرف أحد يحل اسايمنت؟",
    "من يعرف شخص يضبط بوربوينت؟",
    "من يعرف أحد يسوي تحليل إحصائي؟",
    "من يعرف مبرمج يساعدني؟",
    "من يعرف شخص يشتغل على Excel؟",
    "أبي شخص متخصص في البحوث.",
    "أبغي أحد فاهم في المشاريع.",
    "ابغا شخص يحل لي التكليف.",
    "أبي أحد يستلم مني البحث.",
    "أبغي أحد ينجز لي المشروع.",
    "أحتاج شخص يسوي لي الواجب.",
    "محتاج أحد يكتب لي البحث.",
    "أبي مختص يشتغل على مشروعي.",
    "أبغى شخص يساعدني في حل التكليف.",
    "أحتاج أحد يتولى إعداد التقرير.",
    "عندي واجب وأبي له حل.",
    "عندي مشروع وأبي أحد يمسكه.",
    "عندي تكليف وأبغي شخص ينجزه.",
    "عندي بحث وأحتاج أحد يتولاه.",
    "عندي شغل جامعة أبي أحد يسويه.",
    "عندي كم واجب أبي أحد يحلها.",
    "عندي مشروع برمجة أبي أحد ينفذه.",
    "عندي تحليل بيانات أبي أحد يسويه.",
    "عندي مادة وأبي أحد يحل لي تكاليفها.",
    "عندي طلب جامعي وأبي شخص متخصص فيه.",
]


def test_owner_list_is_complete():
    assert len(set(OWNER_50)) == 50


@pytest.mark.parametrize("text", OWNER_50)
def test_owner_patterns_are_critical(flt, gate, text):
    r = _run(flt, text)
    assert r["decision"] == "accept", (text, r["confidence"], r["reasons"])
    assert r.get("request_class") == CRITICAL
    assert gate.evaluate(text)[0] == "analyze"


@pytest.mark.parametrize("text", [
    # «من يعرف شخص» وحدها، أو مع مهمة غير دراسية
    "من يعرف شخص", "من يعرف شخص يصلح مكيفات؟", "من يعرف احد يسوي كيك؟", "من يعرف شخص ينقل عفش",
    # «عندي مهمة» مع دعاء أو كلام آخر (وحدها تُقبل منذ v20.3.0 بلا وسم أولوية قصوى)
    "عندي بحث بكره الله يعين", "عندي اختبار الاحد دعواتكم", "عندي مشروع تخرج وتعبت منه", "عندي سياره ابي احد يغسلها",
    # مقدّم خدمة
    "عندي شخص يسوي بحوث اللي يبي يكلمني", "اعرف شخص يحل واجبات ممتاز اللي يبيه خاص",
    "نوفر شخص مختص لكل ماده", "من يبي شخص يسوي له بحث؟", "عندك بحث وتبي احد يسويه؟",
])
def test_one_condition_alone_is_not_enough(flt, text):
    r = _run(flt, text)
    assert r["decision"] != "accept" and "request_class" not in r, (text, r["reasons"])


@pytest.mark.parametrize("text", [
    "عندي واجب ومتوهق فيه", "عندي واجب فيزياء ما اعرف احله", "عندي بحث ومدري كيف اسويه",
])
def test_possession_with_struggle_still_accepted(flt, text):
    assert _run(flt, text)["decision"] == "accept"


def test_critical_class_is_counted_and_only_a_label():
    f = EnhancedFilter()
    assert f._stats[CRITICAL] == 0
    _run(f, "عندي مشروع أبي أحد يسويه.")
    _run(f, "عندي مشروع بكره")
    assert f._stats[CRITICAL] == 1
