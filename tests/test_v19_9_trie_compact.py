# -*- coding: utf-8 -*-
"""v19.9.0: WeightedTrie المضغوطة ≡ شجرة TrieNode الأصلية.

الأصل يبني عقدة TrieNode + dict أبناء لكل محرف من كل متغير كلمة
(~48MB مع ملف الكلمات v16.3.0). المضغوطة قائمة مرتبة بنفس كائنات
الكلمات + bisect. هذه الاختبارات تثبت التطابق التام لـ search_all
وsearch_first (القيم والترتيب وهوية كائن الكلمة) على كل أشجار المحرك
الحي وعلى حالات حدّية مصطنعة (كلمات > 60 حرفاً، نص > 1000 حرف،
بادئات عربية > 3 أحرف، أوزان، مجموعة فارغة)، ثم أن TRIE_COMPACT=false
يعيد الشجرة الأصلية.
"""
import asyncio
import json
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import filter_engine as FE  # noqa: E402
from filter_engine import WeightedTrie  # noqa: E402


def _legacy(words, weights=None, monkeypatch=None):
    monkeypatch.setattr(FE, "_trie_compact_enabled", lambda: False)
    t = WeightedTrie(words, weights)
    monkeypatch.undo()
    assert t._compact is False and (t._root.children or not any(words))
    return t


def _compact(words, weights=None):
    t = WeightedTrie(words, weights)
    assert t._compact is True and not t._root.children
    return t


def _same(a, b):
    """نفس القيم والترتيب ونفس كائن الكلمة (هوية) — لا مجرد تساوٍ."""
    if a is None or b is None:
        return a is b
    if isinstance(a, tuple):
        return a == b and a[0] is b[0]
    return a == b and all(x[0] is y[0] for x, y in zip(a, b))


@pytest.fixture(scope="module")
def live_tries():
    flt = FE.EnhancedFilter()
    tries = {k: v for k, v in vars(flt).items() if isinstance(v, WeightedTrie)}
    assert len(tries) >= 15
    return tries


def _texts_for(words, rng, n_words=400):
    ws = sorted(w for w in words if w)
    if not ws:
        return []
    pick = rng.sample(ws, min(n_words, len(ws)))
    out = []
    for w in pick:
        out += [w, "و" + w, "ال" + w, "فال" + w, "وبال" + w, "كتاب" + w,  # بادئة > 3 أحرف
                w + "ه", w + " " + rng.choice(ws), rng.choice(ws) + w,
                w[:-1], w[1:], w[: len(w) // 2], " " + w + " ؟",
                w.replace("ا", "أ", 1), w[::-1]]
        if len(w) > 2:
            i = rng.randrange(1, len(w) - 1)
            out += [w[:i] + w[i + 1:], w[:i] + "ـ" + w[i:]]
    return out


def _corpus(rng):
    kw = json.load(open(os.path.join(ROOT, "keywords.json"), encoding="utf-8"))
    tc = kw.get("test_cases") or {}
    base = [c["text"] for g in ("positive", "negative", "borderline") for c in tc.get(g, [])
            if isinstance(c, dict) and isinstance(c.get("text"), str)]
    base += ["ابي احد يحل لي واجب رياضيات ضروري اليوم", "مين يعرف مدرس فيزياء خصوصي؟",
             "خدمات طلابية حل واجبات بحوث مشاريع تواصل واتساب", "", "ا", "؟", "a b c"]
    pool = "ابتثجحخدذرزسشصضطظعغفقكلمنهويةءىأإآؤئ" + "abcxyz0123 ._-@/:؟،" + "پچژگکی"
    rand = ["".join(rng.choice(pool) for _ in range(rng.randint(1, 120))) for _ in range(600)]
    return base + rand


def test_compact_equals_legacy_on_all_live_tries(live_tries, monkeypatch):
    rng = random.Random(19_9)
    corpus = _corpus(rng)
    n_checked = 0
    for name, tc in live_tries.items():
        words = tc._words
        tl = _legacy(words, tc._weights or None, monkeypatch)
        assert tl._max_word_len == tc._max_word_len, name
        texts = corpus + _texts_for(words, rng)
        # نص طويل > 1000 حرف يضم كلمات الشجرة (سقف 1000 بداية)
        sample = [w for w in sorted(w for w in words if w)][:200]
        texts.append(" ".join(sample * 3))
        for t in texts:
            a, b = tl.search_all(t), tc.search_all(t)
            assert _same(a, b), (name, t[:80], a[:5], b[:5])
            fa, fb = tl.search_first(t), tc.search_first(t)
            assert _same(fa, fb), (name, t[:80], fa, fb)
            n_checked += 1
    assert n_checked > 20_000


def test_edge_cases_long_words_weights_empty(monkeypatch):
    rng = random.Random(3)
    long_w = "ب" * 70                          # > سقف العمق 60 ⇒ لا تطابق في الحالتين
    words = {"ابي", "ابيه", "ا", "اب", "ابي احد", long_w, "ب" * 59, "ب" * 60, "x", "xy", "", "مساعده",
             "مساعدة", "حل", "حلول", "حل واجب"}
    weights = {"ابي": 2.5, "حل": 0.7, "x": 3.0}
    for ws in (words, set(), {""}, {"ا"}, {long_w}):
        tl = _legacy(ws, weights if ws is words else None, monkeypatch)
        tc = _compact(ws, weights if ws is words else None)
        texts = ["ابي احد يساعدني", "ابيه", "اباب", "ب" * 80, "ب" * 61, "x xy xyz", "حل واجب حلول",
                 "وابي", "والابي", "كتابابي", "ا" * 1500 + " ابي", "", "مساعده مساعدة"]
        texts += ["".join(rng.choice("ابيحلوxy ") for _ in range(rng.randint(0, 90))) for _ in range(500)]
        for t in texts:
            assert _same(tl.search_all(t), tc.search_all(t)), (sorted(ws)[:3], t[:40])
            assert _same(tl.search_first(t), tc.search_first(t)), (sorted(ws)[:3], t[:40])
    tc = _compact(words, weights)
    assert ("ابي", 2.5, 0) in tc.search_all("ابي")
    assert tc.search_all("ب" * 70) and all(len(w) <= 60 for w, _, _ in tc.search_all("ب" * 70))


def test_compact_holds_same_word_objects_and_no_nodes(live_tries):
    for name, t in live_tries.items():
        ids = {id(w) for w in t._words if w}
        assert all(id(w) in ids for w in t._sorted), name   # لا نسخ للنصوص
        assert t._sorted == sorted(t._sorted)
        assert not t._root.children                          # لا عقد TrieNode


def test_disable_flag_restores_original_trie(monkeypatch):
    monkeypatch.setenv("TRIE_COMPACT", "false")
    t = WeightedTrie({"حل", "حلول"})
    assert t._compact is False and "ح" in t._root.children and not t._sorted
    assert t.search_all("حلول") == [("حل", 1.0, 0), ("حلول", 1.0, 0)]
    monkeypatch.setenv("TRIE_COMPACT", "true")
    t2 = WeightedTrie({"حل", "حلول"})
    assert t2._compact is True and t2.search_all("حلول") == [("حل", 1.0, 0), ("حلول", 1.0, 0)]


def test_filter_decisions_identical_both_modes(monkeypatch):
    """القرار النهائي للمحرك نفسه على نصوص الاختبار بالوضعين."""
    kw = json.load(open(os.path.join(ROOT, "keywords.json"), encoding="utf-8"))
    tc = kw.get("test_cases") or {}
    texts = [c["text"] for g in ("positive", "negative", "borderline") for c in tc.get(g, [])
             if isinstance(c, dict) and isinstance(c.get("text"), str)]
    assert len(texts) > 30
    # متغيرات مشتقة: تحية/ذيل/إدراج كلمات من أشجار المحرك (مسارات قبول ورفض)
    rng = random.Random(11)
    probe = FE.EnhancedFilter()
    pool = sorted(w for w in probe._request_trie._words | probe._context_trie._words
                  | probe._ignore_trie._words | probe._ad_trie._words if w and " " not in w)
    extra = []
    for t in texts:
        extra += ["السلام عليكم " + t, t + " ضروري الله يعافيكم", t.replace(" ", "  "),
                  t + " " + rng.choice(pool), rng.choice(pool) + " " + t]
    extra += [" ".join(rng.sample(pool, 3)) for _ in range(150)]
    texts = texts + extra
    assert len(texts) > 300

    def decide(flag):
        monkeypatch.setenv("TRIE_COMPACT", flag)
        flt = FE.EnhancedFilter()
        out = []

        def _strip(o):
            # إزالة الحقول الزمنية فقط — كل ما عداها يُقارن: *_ms و«anomaly»
            # (علم شذوذ زمن التحليل z-score في analyze؛ لا يقرأه أي مسار قرار،
            # ويتبدل بين تشغيلين بنفس الوضع حسب توقيت الجهاز)
            if isinstance(o, dict):
                return {k: _strip(v) for k, v in o.items()
                        if not str(k).endswith("_ms") and k != "anomaly"}
            if isinstance(o, (list, tuple)):
                return [_strip(v) for v in o]
            return o

        async def run():
            for t in texts:
                out.append(_strip(await flt.analyze(t)))
        asyncio.run(run())
        return out
    a, b = decide("false"), decide("true")
    assert a == b
