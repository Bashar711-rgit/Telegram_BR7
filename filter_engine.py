#!/usr/bin/env python3
"""
filter_engine.py — v14.5.1

v14.5.1 — correction pass (fixes for regressions found in v14.5.0):
* Analyzer stats: every early-exit path now increments `rejected` +
  (`ignored` or `review`) — previously only `processed` grew for the vast
  majority of group messages, breaking telemetry.
* Success path: `language` / `lang_conf` / `match_score` are now populated
  (were always "unknown" / 0.0 / 0.0 for ACCEPTED messages).
* Exact-match cache hit returns `copy.deepcopy(cached)` — the previous
  `dict(cached)` was a shallow copy sharing mutable `reasons` /
  `key_phrases` / `score_details` with the cache.
* `_fuzzy_intent_fallback`: symmetric length window (`+/-delta`).
* `Prefilter.check`: `arabic_ratio` numerator restricted to `isalpha()`
  Arabic letters (was including Arabic-Indic digits, could exceed 1.0).
* `_normalize_term` now applies the same 4+→3 repeat collapse and the
  Arabic-Indic digit translation used in `_clean`.
* `_search_first_valid` stops at the first valid match (lazy).
* `reload_keywords` is guarded by a `threading.Event`: in-flight analyses
  wait for the reload to finish before reading trie/weight state.
* `_is_arabic` now reads its Arabic-ratio threshold from
  CFG.MIN_ARABIC_CONFIDENCE (default 0.12) instead of hard-coding 0.12.
  Default = 0.12 → identical out-of-the-box behavior; the field is now
  actually enforceable via Render/accounts.env.

v14.5.0 — performance + normalization pass (بدون أي تغيير في دلالات القرار):
* EARLY EXIT («Fail Fast»): الرسائل بلا كلمة مفتاحية تخرج فوراً.
* WeightedTrie skip: تخطي مواضع البداية المستحيلة.
* _clean يضيف: تقليص تكرار الحروف العربية (4+ → 3) وتوحيد الأرقام.
* _spam_score: نمط التكرار ثابت صنفي.

v14.4.0 — accuracy overhaul (precision + recall):
* Word-boundary validation for ALL precision tries.
* Negation rebuilt on full-token regex.
* Fuzzy fallback is token-level.
* Best-match selection by HIGHEST-WEIGHT.
* Implicit availability questions scored on the weighted pipeline alone.

Retained all previous fixes (v14.3.2):
  * result.valid always synchronized with the final decision.
  * Original text preserved (original_text field).
  * Keywords normalized on load.
  * Clause-level negation.
  * Fuzzy settings read from keywords.json/CFG.
  * Thread-safe and stable.

Compatibility: FilterResult, TrieNode, WeightedTrie, OptimizedBloomFilter,
ShardedLRUCache (removed), Prefilter, EnhancedFilter, ModerationService.
"""

from __future__ import annotations

import asyncio
import copy                     # v14.5.1 — deep copy cache hits
import os
from bisect import bisect_left as _bisect_left  # v19.9.0: الشجرة المضغوطة
import hashlib
import math
import re
import threading              # v14.5.1 — reload barrier
import time
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, Final, List, Optional, Set, Tuple

from cachetools import LRUCache, TTLCache
from loguru import logger

from config import (
    CFG,
    KEYWORDS,
    InputSanitizer,
    PHONE_PATTERN,
    URL_PATTERN,
    EMAIL_PATTERN,
    EMOJI_PATTERN,
    WS_PATTERN,
)

from security import (
    safe_search,
    safe_findall,
    safe_search_async,
    safe_findall_async,
    SafeRegexExecutor,
    MAX_REGEX_INPUT_LEN,
)
from metrics import BoundedMetrics
import latency_probe as _lp  # v19.6.0: قياس فقط
import hotpath as _hp  # v19.6.0: مفتاح المسار الحرج
from adaptive import AdaptiveWeights
from request_frame import (  # v20.0.0: مَن يخدم مَن
    CAMPUS_LIFE, CAMPUS_PEOPLE, Frame, RequestFrameAnalyzer, _noun as _bare_noun, is_subject,
)

FILTER_ENGINE_VERSION: Final[str] = "14.5.1"

try:
    from rapidfuzz import fuzz, process as rf_process
    RAPIDFUZZ_AVAILABLE = True
except ImportError:
    RAPIDFUZZ_AVAILABLE = False
    logger.warning("rapidfuzz not installed – fuzzy matching disabled")

try:
    from langdetect import DetectorFactory
    DetectorFactory.seed = 0
    try:
        # v19.9.0: نفس قرار langdetect بت-ببت بذاكرة ≈19MB بدل ≈64MB (مقاس)
        # وبلا 87.6 ألف قائمة يتتبعها GC — يسقط للأصلي حرفياً عند أي فشل.
        from lang_compact import detect
    except Exception:  # pragma: no cover — مسار احتياطي
        from langdetect import detect
    LANGDETECT_AVAILABLE = True
except ImportError:
    LANGDETECT_AVAILABLE = False

try:
    from pyarabic import araby
    PYARABIC_AVAILABLE = True
except ImportError:
    PYARABIC_AVAILABLE = False

_FALLBACK_TASHKEEL_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")


# --------------------------------------------------------------------------
# Config accessors with safe defaults.
# --------------------------------------------------------------------------
def _cfg(name: str, default: Any) -> Any:
    return getattr(CFG, name, default)


_PREFIX_CLITICS: Final[frozenset] = frozenset({
    "و", "ف", "ب", "ل", "ك",
    "ال", "وال", "بال", "فال", "كال", "لل", "ولل",
    # v19.7.0: اسم الإشارة الخليجي «ها+ال» — «هالواجب»، «هالبحث»، «هالماده».
    # ثلاثة أحرف = ضمن _MAX_CLITIC_LEN فلا يغيّر حدود البحث.
    "هال",
})

_SENTINEL_CHARS: Final[frozenset] = frozenset(
    " \t\r\n.,!?؟،؛:;()[]{}\"'“”«»…-_/\\|=+*&^%$#@~`<>%0123456789"
)

_MAX_CLITIC_LEN: Final[int] = 3

_AR_REPEAT_4PLUS: Final = re.compile(r"([\u0621-\u064A])\1{3,}")
# v20.1.0: التمطيط («محتاااج»، «تكفووون») يُرد إلى أصل الكلمة. «ه» مستثناة (ههه ضحك
# وموجودة في قوائم التجاهل)، و«ل» إلى حرفين («الله»)، و«م» أول الكلمة («ممكن»).
_AR_FINAL_HAMZA: Final = re.compile(r"اء(?!\w)")
_AR_ELONGATED: Final = re.compile(
    r"(?<!\w)م{3,}|ل{3,}|([\u0621-\u0643\u0645\u0646\u0648-\u064A])\1{2,}"
    r"|(ا)ا|(ي)ي(?!\w)"   # حرفان يكفيان هنا: «رياضياات»، «ابيي» — بخلاف «تعيين»
)
# «بهالواجب» = «بالواجب»: اسم الإشارة بعد حرف جر/عطف
_AR_HAL: Final = re.compile(r"(?<!\w)([وف]?)([بلك]?)هال(?=[\u0621-\u064A]{3})")
_AR_DIGIT_MAP: Final = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _is_arabic_letter(ch: str) -> bool:
    return "\u0621" <= ch <= "\u064a"


def valid_word_boundary(text: str, start: int) -> bool:
    """True when ``text[start:]`` begins a word (or follows Arabic clitics)."""
    j = start
    while j > 0 and _is_arabic_letter(text[j - 1]):
        j -= 1
    if j == start:
        return True
    return text[j:start] in _PREFIX_CLITICS


def _run_of_arabic_before(text: str, start: int) -> int:
    """v14.5: طول الـ run الحروف العربية مباشرة قبل ``start``."""
    j = start
    count = 0
    while j > 0 and _is_arabic_letter(text[j - 1]):
        j -= 1
        count += 1
        if count > _MAX_CLITIC_LEN:
            return count
    return count


@lru_cache(maxsize=64)  # النصوص المتداولة لرسالة واحدة (المنظّف + المقنّع + البنود)
def valid_starts(text: str) -> Tuple[int, ...]:
    """v20.0.0: كل المواضع التي يصدق فيها valid_word_boundary، بمسحة واحدة.

    كان كل بحث (حتى 14 بحثاً للرسالة) يمشي في الشجرة من كل حرف ثم يرفض معظم
    النتائج بفحص الحد. المواضع نفسها تُحسب الآن مرة وتُشارك بين كل الأشجار.
    السقف 1000 هو سقف WeightedTrie.search_all نفسه.
    """
    out: List[int] = []
    run = 0  # عدد الحروف العربية المتصلة قبل الموضع الحالي
    for i, ch in enumerate(text[:1000]):
        if run == 0 or (run <= _MAX_CLITIC_LEN and text[i - run:i] in _PREFIX_CLITICS):
            out.append(i)
        run = run + 1 if "\u0621" <= ch <= "\u064a" else 0
    return tuple(out)


_NEG_DELIMS = r"[\s.,!?؟،؛:;()\-/\"'«»…]"

_NEG_PUNCT_BOUNDARY_RE = re.compile(r"[.,!?؟،؛:;()\-/\"'«»…]")


_NO_FRAME: Final = Frame()  # v20.0.0: REQUEST_FRAME=false ⇒ لا أدلة ⇒ القرار السابق


def _boundary_regex(negs: List[str], conj: bool = False) -> Optional[re.Pattern]:
    """Compile a full-token alternation for negator phrases.

    conj (v20.0.0): يقبل واو/فاء العطف الملتصقة — «فما احتاج احد»، «وما ابي»."""
    negs = sorted({n for n in negs if n}, key=len, reverse=True)
    if not negs:
        return None
    body = "|".join(re.escape(n) for n in negs)
    try:
        return re.compile(
            r"(?:(?<=^)|(?<=" + _NEG_DELIMS + r"))" + ("[وف]?" if conj else "") + "(?:"
            + body + r")(?=$|" + _NEG_DELIMS + r")"
        )
    except re.error as exc:
        logger.error("Failed to compile negation pattern: {}", exc)
        return None


def _expand_al_variants(terms: Set[str]) -> Set[str]:
    """v14.4: Arabic attaches "ال" to EACH word of a phrase."""
    out: Set[str] = set(terms)
    for term in terms:
        words = term.split(" ")
        if len(words) < 2 or len(words) > 4:
            continue
        options: List[Set[str]] = []
        expandable = 0
        for w in words:
            if len(w) >= 3 and not w.startswith("ال"):
                options.append({w, "ال" + w})
                expandable += 1
            else:
                options.append({w})
        if expandable == 0 or expandable > 3:
            continue
        import itertools
        for combo in itertools.product(*options):
            out.add(" ".join(combo))
    return out


@dataclass(slots=True)
class FilterResult:
    valid: bool = False
    reason: str = ""
    keyword: Optional[str] = None
    score: int = 0
    match_score: float = 0.0
    spam_score: float = 0.0
    language: str = "unknown"
    lang_conf: float = 0.0
    word_count: int = 0
    context_boost: int = 0
    indirect: bool = False
    urgent: bool = False
    context_type: str = "general"
    context_confidence: float = 0.5
    analysis_time_ms: float = 0.0

    decision: str = "ignore"
    confidence: float = 0.0
    reasons: List[str] = field(default_factory=list)
    score_details: Dict[str, float] = field(default_factory=dict)
    intent_verb: Optional[str] = None
    academic_object: Optional[str] = None
    urgency_marker: Optional[str] = None
    negation_detected: bool = False
    advert_score: float = 0.0

    key_phrases: List[str] = field(default_factory=list)
    fuzzy_matched: bool = False
    anomaly: bool = False

    original_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "valid": self.valid,
            "reason": self.reason,
            "keyword": self.keyword,
            "score": self.score,
            "match_score": self.match_score,
            "spam_score": self.spam_score,
            "language": self.language,
            "lang_conf": self.lang_conf,
            "word_count": self.word_count,
            "context_boost": self.context_boost,
            "indirect": self.indirect,
            "urgent": self.urgent,
            "context_type": self.context_type,
            "context_confidence": self.context_confidence,
            "analysis_time_ms": self.analysis_time_ms,
            "decision": self.decision,
            "confidence": self.confidence,
            "reasons": self.reasons,
            "score_details": self.score_details,
            "intent_verb": self.intent_verb,
            "academic_object": self.academic_object,
            "urgency_marker": self.urgency_marker,
            "negation_detected": self.negation_detected,
            "advert_score": self.advert_score,
            "key_phrases": self.key_phrases,
            "fuzzy_matched": self.fuzzy_matched,
            "anomaly": self.anomaly,
            "original_text": self.original_text,
        }


async def _await_all(*coros: Any) -> List[Any]:
    """v20.0.0: الأنماط الثابتة تُنفَّذ مباشرة في المسار السريع (cp_v2) بلا أي تعليق،
    فإنشاء مهمة لكل نمط عبر gather كان 6 مهام ودورات حلقة زائدة لكل رسالة."""
    if _hp.cp_v2():
        return [await c for c in coros]
    return list(await asyncio.gather(*coros))


class Prefilter:
    """Prefilter with lowered default min_words to allow short high-signal requests."""

    @staticmethod
    async def check(
        text: str,
        min_words: int = 1,
        max_emojis: int = 5,
        emoji_exempt: Optional[Set[str]] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        metadata = {
            "word_count": 0,
            "emoji_count": 0,
            "arabic_ratio": 0.0,
            "has_url": False,
            "has_phone": False,
        }

        if not text or len(text.strip()) < 2:
            return False, "empty_or_too_short", metadata

        words = text.split()
        word_count = len(words)
        metadata["word_count"] = word_count

        if word_count < min_words:
            return False, f"too_few_words_{word_count}", metadata

        exempt = emoji_exempt or set()
        emojis_raw = await safe_findall_async(EMOJI_PATTERN, text)
        emojis = [e for e in emojis_raw if e not in exempt]
        emoji_count = len(emojis)
        metadata["emoji_count"] = emoji_count

        if emoji_count > max_emojis:
            return False, f"too_many_emojis_{emoji_count}", metadata

        # v14.5.1: عدّ الحروف العربية isalpha فقط — كان يشمل الأرقام
        # العربية-الهندية فيتجاوز النسبة 1.0 عند خلط حروف وأرقام.
        arabic_chars = sum(
            1 for c in text if c.isalpha() and '\u0600' <= c <= '\u06FF'
        )
        letter_chars = sum(1 for c in text if c.isalpha())
        arabic_ratio = (arabic_chars / letter_chars) if letter_chars else 0.0
        metadata["arabic_ratio"] = arabic_ratio

        if arabic_ratio < 0.1:
            return False, "low_arabic_ratio", metadata

        has_url_match, has_phone_match = await _await_all(
            safe_search_async(URL_PATTERN, text),
            safe_search_async(PHONE_PATTERN, text),
        )
        metadata["has_url"] = bool(has_url_match)
        metadata["has_phone"] = bool(has_phone_match)

        return True, "ok", metadata


class OptimizedBloomFilter:
    """Same as v14.3, with corrected variable names."""

    __slots__ = ("_size", "_hash_count", "_bit_array", "_lock", "_hash_cache",
                 "_added_count", "_reset_threshold")

    def __init__(self, expected_items: int = 100_000, fp_rate: float = 0.001) -> None:
        self._size = self._optimal_size(expected_items, fp_rate)
        self._hash_count = self._optimal_hash_count(self._size, expected_items)
        self._bit_array = bytearray(self._size // 8 + 1)
        self._lock = asyncio.Lock()
        self._hash_cache: LRUCache = LRUCache(maxsize=10_000)
        self._added_count = 0
        self._reset_threshold = expected_items * 2

    @staticmethod
    def _optimal_size(n: int, p: float) -> int:
        return max(1024, int(-n * math.log(p) / (math.log(2) ** 2)))

    @staticmethod
    def _optimal_hash_count(m: int, n: int) -> int:
        return max(1, int(m / n * math.log(2)))

    def _hashes(self, item: str) -> List[int]:
        cached = self._hash_cache.get(item)
        if cached is not None:
            return cached
        h = hashlib.sha256(item.encode()).hexdigest()
        h1, h2 = int(h[:16], 16), int(h[16:32], 16)
        hashes = [(h1 + i * h2) % self._size for i in range(self._hash_count)]
        self._hash_cache[item] = hashes
        return hashes

    async def add(self, item: str) -> None:
        async with self._lock:
            for pos in self._hashes(item):
                self._bit_array[pos // 8] |= 1 << (pos % 8)
            self._added_count += 1
            if self._added_count > self._reset_threshold:
                self._bit_array = bytearray(self._size // 8 + 1)
                self._hash_cache.clear()
                self._added_count = 0

    async def contains(self, item: str) -> bool:
        async with self._lock:
            return all(
                self._bit_array[pos // 8] & (1 << (pos % 8))
                for pos in self._hashes(item)
            )

    async def clear(self) -> None:
        async with self._lock:
            self._bit_array = bytearray(self._size // 8 + 1)
            self._hash_cache.clear()
            self._added_count = 0


class TrieNode:
    __slots__ = ("children", "is_end", "word", "weight")

    def __init__(self) -> None:
        self.children: Dict[str, "TrieNode"] = {}
        self.is_end: bool = False
        self.word: Optional[str] = None
        self.weight: float = 1.0


def _request_frame_enabled() -> bool:
    """v20.0.0: REQUEST_FRAME=false يعيد قرارات v19.9 حرفياً (الإطار + المسافة + النفي)."""
    return os.getenv("REQUEST_FRAME", "true").strip().lower() not in ("0", "false", "no", "off")


def _trie_compact_enabled() -> bool:
    """v19.9.0: TRIE_COMPACT=false يعيد شجرة TrieNode الأصلية حرفياً."""
    return os.getenv("TRIE_COMPACT", "true").strip().lower() not in ("0", "false", "no", "off")


class WeightedTrie:
    """Unchanged matching algorithm, with variable names corrected.

    v19.9.0 — تمثيل مضغوط بنفس الخوارزمية ونفس النتائج:
    كانت كل محرف من كل متغير كلمة عقدة TrieNode + dict أبناء (~300 بايت
    للعقدة؛ ~160 ألف عقدة مع ملف v16.3.0 ≈ 47.8MB، و~23.8MB مع v16.1). الآن:
    قائمة مرتبة بنفس كائنات الكلمات + جدول الحرف الأول → نطاق، والتقدم
    حرفاً حرفاً بنفس شرطي الشجرة بالضبط:
      * «استمر» ⇔ توجد كلمة تبدأ بـ text[s:s+d]  (عقدة موجودة)
      * «طابق»  ⇔ text[s:s+d] كلمة               (is_end)
    في قائمة مرتبة، أصغر كلمة ≥ P (bisect_left) تبدأ بـ P إن وُجدت أي كلمة
    تبدأ بـ P، وتساويها إن كانت P كلمة — فالترتيب والنتائج والكائنات
    المعادة (word) مطابقة للأصل. السقوف (1000 بداية، 60 عمقاً، بادئة ≤3
    حروف عربية) كما هي.
    """

    def __init__(self, words: Set[str], weights: Optional[Dict[str, float]] = None) -> None:
        self._root = TrieNode()
        self._max_word_len = 0
        self._words = words
        self._weights = weights or {}
        self._compact = _trie_compact_enabled()
        self._sorted: List[str] = []
        self._first: Dict[str, Tuple[int, int]] = {}
        self._wsnap: Optional[Dict[str, float]] = None
        if self._compact:
            self._build_compact()
        else:
            self._build()

    def _build(self) -> None:
        for word in self._words:
            if not word:
                continue
            node = self._root
            for ch in word:
                if ch not in node.children:
                    node.children[ch] = TrieNode()
                node = node.children[ch]
            node.is_end = True
            node.word = word
            node.weight = self._weights.get(word, 1.0)
            self._max_word_len = max(self._max_word_len, len(word))

    def _build_compact(self) -> None:
        # نفس كائنات الكلمات (لا نسخ) — مرتبة بنقطة الترميز كما يقارن str
        ws = sorted({w for w in self._words if w})
        self._sorted = ws
        self._max_word_len = max(map(len, ws), default=0)
        # الوزن لقطة وقت البناء كما في الأصل (node.weight)
        self._wsnap = {w: self._weights.get(w, 1.0) for w in ws} if self._weights else None
        first: Dict[str, List[int]] = {}
        for idx, w in enumerate(ws):
            r = first.get(w[0])
            if r is None:
                first[w[0]] = [idx, idx + 1]
            else:
                r[1] = idx + 1
        self._first = {c: (r[0], r[1]) for c, r in first.items()}

    def _weight_of(self, word: str) -> float:
        snap = self._wsnap
        return 1.0 if snap is None else snap.get(word, 1.0)

    def _walk_compact(self, text: str, start: int, end_limit: int,
                      out: Optional[List[Tuple[str, float, int]]]) -> Optional[Tuple[str, float, int]]:
        """مسير بداية واحدة. out=None ⇒ أول تطابق (search_first)، وإلا تُلحق كل التطابقات.

        ثابت الحلقة: w = أصغر كلمة تبدأ بـ text[start:start+d] (d العمق الحالي).
        """
        r = self._first.get(text[start])
        if r is None:
            return None
        lo, hi = r
        W = self._sorted
        w = W[lo]
        d = 1
        while True:
            if len(w) == d:                     # w == text[start:start+d] ⇒ is_end
                if out is None:
                    return (w, self._weight_of(w), start)
                out.append((w, self._weight_of(w), start))
            if start + d >= end_limit:          # نفس سقف range(start, end_limit)
                return None
            c = text[start + d]
            if len(w) > d:
                wc = w[d]
                if wc == c:                     # w تبقى الأصغر للبادئة الأطول
                    d += 1
                    continue
                if wc > c:                      # لا كلمة تبدأ بـ P+c (كانت ستسبق w)
                    return None
            p = text[start:start + d + 1]
            lo = _bisect_left(W, p, lo + 1, hi)
            if lo >= hi:
                return None
            w = W[lo]
            if not w.startswith(p):             # لا عقدة ابن ⇒ break
                return None
            d += 1

    def search_first(self, text: str) -> Optional[Tuple[str, float, int]]:
        limit = min(len(text), 1000)
        max_depth = min(self._max_word_len + 1, 60)
        if self._compact:
            first = self._first
            if not first:
                return None
            n = len(text)
            for start in range(limit):
                # فحص الجدول قبل دالة البادئة (كلاهما نقي — الترتيب لا يغير النتيجة)
                if text[start] not in first:
                    continue
                if _run_of_arabic_before(text, start) > _MAX_CLITIC_LEN:
                    continue
                hit = self._walk_compact(text, start, min(start + max_depth, n), None)
                if hit is not None:
                    return hit
            return None
        for start in range(limit):
            if _run_of_arabic_before(text, start) > _MAX_CLITIC_LEN:
                continue
            node = self._root
            for i in range(start, min(start + max_depth, len(text))):
                ch = text[i]
                if ch not in node.children:
                    break
                node = node.children[ch]
                if node.is_end:
                    return (node.word, node.weight, start)
        return None

    def search_all(self, text: str) -> List[Tuple[str, float, int]]:
        _t_det = _lp.detect_enter()
        try:
            return self._search_all_impl(text)
        finally:
            _lp.detect_exit(_t_det)

    def search_valid(self, text: str, first_only: bool = False) -> List[Tuple[str, float, int]]:
        """v20.0.0: = [m for m in search_all(text) if valid_word_boundary(text, m[2])]
        بنفس الترتيب والكائنات، لكن المسير يبدأ من المواضع الصالحة وحدها.
        first_only ⇒ أول مطابقة فقط (قائمة من عنصر أو فارغة)."""
        _t_det = _lp.detect_enter()
        try:
            if not self._compact:
                hits = (m for m in self._search_all_impl(text) if valid_word_boundary(text, m[2]))
                if first_only:
                    m = next(hits, None)
                    return [] if m is None else [m]
                return list(hits)
            results: List[Tuple[str, float, int]] = []
            first = self._first
            if not first:
                return results
            n = len(text)
            max_depth = min(self._max_word_len + 1, 60)
            out = None if first_only else results
            for start in valid_starts(text):
                if text[start] in first:
                    hit = self._walk_compact(text, start, min(start + max_depth, n), out)
                    if hit is not None:
                        return [hit]
            return results
        finally:
            _lp.detect_exit(_t_det)

    def _search_all_impl(self, text: str) -> List[Tuple[str, float, int]]:
        results: List[Tuple[str, float, int]] = []
        limit = min(len(text), 1000)
        max_depth = min(self._max_word_len + 1, 60)
        if self._compact:
            first = self._first
            if not first:
                return results
            n = len(text)
            for start in range(limit):
                if text[start] not in first:
                    continue
                if _run_of_arabic_before(text, start) > _MAX_CLITIC_LEN:
                    continue
                self._walk_compact(text, start, min(start + max_depth, n), results)
            return results
        for start in range(limit):
            if _run_of_arabic_before(text, start) > _MAX_CLITIC_LEN:
                continue
            node = self._root
            for i in range(start, min(start + max_depth, len(text))):
                ch = text[i]
                if ch not in node.children:
                    break
                node = node.children[ch]
                if node.is_end:
                    results.append((node.word, node.weight, start))
        return results


class EnhancedFilter:
    ARABIC_CHARS: Final[Set[str]] = set("ابتثجحخدذرزسشصضطظعغفقكلمنهويأإؤئآة")
    ARABIC_NORMALIZE: Final[Dict[int, int]] = str.maketrans(
        {"أ": "ا", "إ": "ا", "آ": "ا", "ة": "ه", "ى": "ي", "ئ": "ي", "ؤ": "و"}
    )
    NEGATION_SCOPE_TOKENS: Final[int] = 6

    _POST_CLAUSE_WANT_NEGATORS: Final[Tuple[str, ...]] = (
        "ما ابي", "ما ابغى", "ما اريد", "ما احتاج",
        "ما عاد ابي", "ما عاد اريد",
    )

    # ═══ v14.9.0 (F-01): العروض التجارية على شكل طلب ═══
    # نمط «فريق يقدّم خدمات» ينتحل شكل الطلب («نحل واجبات، تواصل واتس»). الدرجات:
    # فعل عرض + اسم أكاديمي خلال 1-4 كلمات بعده = +2، كل CTA مبيعات = +1.
    # offer>=2 → تجاهل صارم (تجاهل عرض تجاري) بغض النظر عن الثقة المحسوبة.
    # الصيغ هنا مُطبّعة مسبقاً (ا بدون أ/إ، ه بدون ة) لتطابق مخرجات _clean().
    _OFFER_VERBS: Final[Tuple[str, ...]] = (
        "نقدم", "نوفر", "نسوي", "نحل", "نكتب",
    )
    _OFFER_CTA: Final[Tuple[str, ...]] = (
        "تواصل", "للتواصل", "خاص", "واتس", "واتساب", "اسعار", "سعر",
    )
    # مطابقة الفعلي: عندنا/لدينا غير موجودة في قوائم الإعلانات في keywords.json
    # لأنها صفة جماعية للطلاب ("عندنا واجب ما عرفناه" طلب حقيقي) — لذا تُحتسب
    # فقط مع أسماء "الحلول" (عندنا حلول جاهزة) لا أسماء "الواجبات".
    _OFFER_SOLUTION_ONLY_VERBS: Final[Tuple[str, ...]] = ("عندنا", "لدينا")
    _OFFER_SOLUTION_NOUNS: Final[Tuple[str, ...]] = (
        "حل", "حلول", "بحوث", "بحث", "تقارير", "تلخيص", "ملخصات",
    )
    _OFFER_ALL_NOUNS: Final[Tuple[str, ...]] = (
        "حل", "حلول", "واجب", "واجبات", "بحوث", "بحث", "تقارير",
        "مشاريع", "تلخيص", "ملخصات",
    )
    # حارس النافي: نافٍ مباشرة قبل فعل العرض ("ما نحل واجبات هنا" طالب يرفض) يلغيه.
    _OFFER_NEGATOR_TOKENS: Final[Tuple[str, ...]] = (
        "ما", "مو", "مش", "مب", "لا", "لم", "لن",
    )
    # حارس الجماعة الاحتياجية: "نحتاج نسوي بحث تخرج" مجموعة طلاب تخطط — الفعل
    # بعدها وصف لخطة الجماعة لا عرض خدمات ("نسوي بحث لكم" هو الإعلان).
    _COLLECTIVE_NEED_TOKENS: Final[Tuple[str, ...]] = (
        "نحتاج", "نبي", "نريد", "نبغي", "نحس", "نبحث",
    )
    # حارس سياق الطلب الشخصي: "نسوي بحث واحتاج مساعدة في التنسيق" طالب يوصف
    # وضعه بصيغة الجماعة — الأفعال هنا وصف لا عرض؛ الإعلان المقنّع بهذا
    # السياق يحمل CTA دائماً، والCTA يظل محتسباً.
    _PERSONAL_REQUEST_TOKENS: Final[Tuple[str, ...]] = (
        "ابغى", "ابي", "احتاج", "اريد", "محتاج",
    )
    _HELP_SEEK_TOKENS: Final[Tuple[str, ...]] = (
        "مساعده", "يساعدني", "تساعدني", "يسعفني", "فزعه", "فزعتكم",
        "ساعدوني", "ساعدني", "يحل", "يحلها", "يسويلي", "يكتبلي",
    )

    # ═══ v14.9.0 (F-04): علامات طلب غير مباشر + أفعال مساعدة على مستوى كلمة ═══
    # لرفع الرسائل القصيرة (3-6 كلمات) مثل «احد يقدر يساعدني بالحل» إلى review.
    _REQUEST_MARKERS: Final[Tuple[str, ...]] = (
        "احد", "من", "مين", "فيه", "تكفون", "تكفى",
    )
    _HELP_VERB_TOKENS: Final[Tuple[str, ...]] = (
        "يساعدني", "تساعدني", "يسعفني", "يحل", "يحلها", "يسويلي", "يكتبلي",
    )
    FILTER_MIN_MESSAGE_CHARS: Final[int] = 3

    _PATTERNS: Dict[str, re.Pattern] = {
        "phone": PHONE_PATTERN,
        "url": URL_PATTERN,
        "email": EMAIL_PATTERN,
        "emoji": EMOJI_PATTERN,
    }

    # v20.2.0: فئة مستقلة بطلب المالك — ثلاثة شروط مجتمعة (انظر _is_critical)
    CRITICAL_CLASS: Final = "critical_priority_requests"

    def __init__(self) -> None:
        self._stats: Dict[str, int] = {
            "processed": 0,
            "valid": 0,
            "rejected": 0,
            "spam": 0,
            "cache_hits": 0,
            "bloom_hits": 0,
            "fast_path": 0,
            "fuzzy_path": 0,
            "prefilter_rejected": 0,
            "accepted": 0,
            "review": 0,
            "ignored": 0,
            "total_time_ms": 0,
            "avg_time_ms": 0,
            "max_time_ms": 0,
            "min_time_ms": 999999,
            "template_patterns_generated": 0,
            "keyword_reloads": 0,
            "feedback_events": 0,
            "anomalies_detected": 0,
            self.CRITICAL_CLASS: 0,
        }
        self._stats_lock = asyncio.Lock()
        self._last_stats_reset = time.time()
        self._raw_keywords: Dict[str, Any] = KEYWORDS

        fuzzy_data = self._raw_keywords.get("fuzzy_matching", {})
        self._fuzzy_enabled = (
            _cfg("FUZZY_MATCHING_ENABLED", fuzzy_data.get("enabled", True))
            and RAPIDFUZZ_AVAILABLE
        )
        self._fuzzy_score_cutoff = _cfg("FUZZY_SCORE_CUTOFF", 85.0)
        self._fuzzy_max_edit_distance = _cfg("FUZZY_MAX_EDIT_DISTANCE", fuzzy_data.get("max_edit_distance", 1))
        self._fuzzy_min_token_length = _cfg("FUZZY_MIN_TOKEN_LENGTH", fuzzy_data.get("minimum_token_length", 5))
        self._fuzzy_only_for = fuzzy_data.get("only_for", [])

        self._load_keyword_sets()
        self._build_tries()

        self._bloom = OptimizedBloomFilter(CFG.BLOOM_FILTER_SIZE, CFG.BLOOM_FILTER_FP)
        self._text_cache = TTLCache(maxsize=CFG.TEXT_CACHE_SIZE, ttl=CFG.TEXT_CACHE_TTL)
        self._cache_lock = asyncio.Lock()
        # v14.5.1: barrier لتماسك الحالة بين reload_keywords (إداري نادر)
        # والتحليلات الجارية على threads.
        self._reload_event = threading.Event()
        self._reload_event.set()

        self._regex_guard = SafeRegexExecutor(
            timeout_s=_cfg("REGEX_TIMEOUT_S", 0.25),
            max_workers=_cfg("REGEX_GUARD_WORKERS", 4),
        )
        from concurrent.futures import ThreadPoolExecutor
        self._filter_executor = ThreadPoolExecutor(
            max_workers=max(1, _cfg("FILTER_EXECUTOR_WORKERS", 4)),
            thread_name_prefix="filter-core",
        )
        self._metrics = BoundedMetrics(
            window=_cfg("METRICS_WINDOW", 2000),
            z_threshold=_cfg("METRICS_Z_THRESHOLD", 3.5),
            enabled=_cfg("METRICS_ENABLED", True),
        )
        self._adaptive_intent = AdaptiveWeights(self._intent_weights, alpha=_cfg("ADAPTIVE_ALPHA", 0.05))
        self._adaptive_academic = AdaptiveWeights(self._academic_weights, alpha=_cfg("ADAPTIVE_ALPHA", 0.05))

        logger.info(
            "Filter v14.5.1 ready | intent_verbs={} | academic_objects={} | negation={} | boost_patterns={} | "
            "distance_scoring={} | fuzzy_fallback={}",
            len(self._intent_verbs_all),
            len(self._academic_objects_all),
            len(self._negation_all),
            len(self._boost_patterns),
            "ON" if CFG.DISTANCE_SCORING_ENABLED else "OFF",
            "ON" if self._fuzzy_enabled else "OFF",
        )

    def _normalize_term(self, term: str) -> str:
        """v14.5.1: تطبيع مطابق لـ _clean — كان الاختلاف يُيتّم أي keyword
        يحوي 4+ تكرار حرف عربي أو رقماً عربياً-هندياً بعد v14.5."""
        term = term.lower()
        term = self._normalize_arabic(term)
        if _AR_REPEAT_4PLUS.search(term):
            term = _AR_REPEAT_4PLUS.sub(r"\1\1\1", term)
        term = term.translate(_AR_DIGIT_MAP)
        return term

    def _generate_template_patterns(self, kw: Dict[str, Any]) -> Set[str]:
        generated: Set[str] = set()
        templates_data = kw.get("templates", {})
        if not templates_data or not isinstance(templates_data, dict):
            return generated

        template_patterns_list = kw.get("template_patterns", [])
        if not template_patterns_list or not isinstance(template_patterns_list, list):
            return generated

        need: List[str] = templates_data.get("need", [])
        person: List[str] = templates_data.get("person", [])
        action: List[str] = templates_data.get("action", [])
        expert: List[str] = templates_data.get("expert", [])
        availability: List[str] = templates_data.get("availability", [])

        if not isinstance(need, list):
            need = []
        if not isinstance(person, list):
            person = []
        if not isinstance(action, list):
            action = []
        if not isinstance(expert, list):
            expert = []
        if not isinstance(availability, list):
            availability = []

        need = [self._normalize_term(t) for t in need]
        person = [self._normalize_term(t) for t in person]
        action = [self._normalize_term(t) for t in action]
        expert = [self._normalize_term(t) for t in expert]
        availability = [self._normalize_term(t) for t in availability]

        for pattern in template_patterns_list:
            if not isinstance(pattern, str):
                continue
            parts = pattern.strip().split()
            if len(parts) == 2:
                tag1, tag2 = parts[0], parts[1]
                if tag1 == "<need>" and tag2 == "<person>":
                    for n in need:
                        for p in person:
                            generated.add(f"{n} {p}")
                elif tag1 == "<need>" and tag2 == "<expert>":
                    for n in need:
                        for e in expert:
                            generated.add(f"{n} {e}")
                elif tag1 == "<availability>" and tag2 == "<person>":
                    for a in availability:
                        for p in person:
                            generated.add(f"{a} {p}")
                elif tag1 == "<availability>" and tag2 == "<action>":
                    for a in availability:
                        for act in action:
                            generated.add(f"{a} {act}")
                elif tag1 == "<availability>" and tag2 == "<expert>":
                    for a in availability:
                        for e in expert:
                            generated.add(f"{a} {e}")
            elif len(parts) == 3:
                tag1, tag2, tag3 = parts[0], parts[1], parts[2]
                if tag1 == "<need>" and tag2 == "<person>" and tag3 == "<action>":
                    for n in need:
                        for p in person:
                            for act in action:
                                generated.add(f"{n} {p} {act}")
                elif tag1 == "<availability>" and tag2 == "<person>" and tag3 == "<action>":
                    for a in availability:
                        for p in person:
                            for act in action:
                                generated.add(f"{a} {p} {act}")

        logger.info(
            "Template engine generated {} boost patterns from {} template(s)",
            len(generated), len(template_patterns_list)
        )
        return generated

    def _load_keyword_sets(self, keywords_data: Optional[Dict[str, Any]] = None) -> None:
        kw = keywords_data if keywords_data is not None else KEYWORDS

        def _norm_set(terms: Any) -> Set[str]:
            if not isinstance(terms, list):
                return set()
            return {self._normalize_term(t) for t in terms if isinstance(t, str)}

        def _norm_list(terms: Any) -> List[str]:
            if not isinstance(terms, list):
                return []
            return [self._normalize_term(t) for t in terms if isinstance(t, str)]

        # Intent verbs
        self._intent_verbs: Dict[str, Dict[str, Any]] = kw.get("intent_verbs", {})
        self._intent_verbs_all: Set[str] = set()
        self._intent_weights: Dict[str, float] = {}
        for tier, data in self._intent_verbs.items():
            if isinstance(data, dict) and "terms" in data:
                weight = data.get("_weight_hint", 0.7)
                for term in data.get("terms", []):
                    term = self._normalize_term(term)
                    self._intent_verbs_all.add(term)
                    self._intent_weights[term] = weight

        # Academic objects
        self._academic_objects: Dict[str, Dict[str, Any]] = kw.get("academic_objects", {})
        self._academic_objects_all: Set[str] = set()
        self._academic_weights: Dict[str, float] = {}
        for obj_type, data in self._academic_objects.items():
            if isinstance(data, dict) and "terms" in data:
                weight = data.get("_weight_hint", 0.7)
                for term in data.get("terms", []):
                    term = self._normalize_term(term)
                    self._academic_objects_all.add(term)
                    self._academic_weights[term] = weight

        # Request phrases
        request_phrases_data = kw.get("request_phrases", {})
        self._request_phrases_all: Set[str] = set()
        for category, phrases in request_phrases_data.items():
            if isinstance(phrases, list):
                self._request_phrases_all.update(_norm_set(phrases))

        # Indirect request
        self._indirect_request: List[str] = _norm_list(kw.get("indirect_request", []))
        self._indirect_request_all: Set[str] = set(self._indirect_request)

        # Urgency
        urgency_data = kw.get("urgency_markers", {})
        self._urgency_all: Set[str] = set()
        for category, markers in urgency_data.items():
            if isinstance(markers, list):
                self._urgency_all.update(_norm_set(markers))

        # Negation
        self._negation: Dict[str, Any] = kw.get("negation", {})
        self._negation_all: Set[str] = set()
        self._negation_exceptions: Set[str] = set()
        self._resolution_phrases: Set[str] = set()

        pre_verb = self._negation.get("pre_verb_negators", {})
        if isinstance(pre_verb, dict) and "terms" in pre_verb:
            self._negation_all.update(_norm_set(pre_verb.get("terms", [])))

        post_clause = self._negation.get("post_clause_negators", [])
        if isinstance(post_clause, list):
            self._negation_all.update(_norm_set(post_clause))

        exceptions = self._negation.get("negation_exceptions", [])
        if isinstance(exceptions, list):
            self._negation_exceptions.update(_norm_set(exceptions))

        resolution = self._negation.get("resolution_phrases", [])
        if isinstance(resolution, list):
            self._resolution_phrases.update(_norm_set(resolution))

        # Boost patterns
        boost_data = kw.get("high_confidence_boost_patterns", {})
        self._boost_patterns: Set[str] = set()
        if isinstance(boost_data, dict):
            patterns = boost_data.get("patterns", [])
            if isinstance(patterns, list):
                self._boost_patterns.update(_norm_set(patterns))

        template_generated = self._generate_template_patterns(kw)
        self._boost_patterns.update(template_generated)
        self._stats["template_patterns_generated"] = len(template_generated)

        # Ad signals
        self._ad_signals: Dict[str, Any] = kw.get("advertisement_signals", {})
        for key in ["hard_signals", "medium_signals", "cta_signals", "institution_terms"]:
            if key in self._ad_signals and isinstance(self._ad_signals[key], list):
                self._ad_signals[key] = _norm_list(self._ad_signals[key])
        provider = self._ad_signals.get("provider_profile", {})
        for pkey in ["strong_provider", "weak_provider", "individual_provider"]:
            if pkey in provider and isinstance(provider[pkey], list):
                provider[pkey] = _norm_list(provider[pkey])
        if "price_signals" in self._ad_signals:
            ps = self._ad_signals["price_signals"]
            if "payment_methods" in ps and "terms" in ps["payment_methods"]:
                if isinstance(ps["payment_methods"]["terms"], list):
                    ps["payment_methods"]["terms"] = _norm_list(ps["payment_methods"]["terms"])

        # ═══ v14.9.0 (F-15): مطابقة إشارات الإعلان بحدود كلمات ═══
        # substring الخام (signal in text) يلتقط «بحث» داخل «بحثت» و«تواصل»
        # داخل «التواصل» — كل قائمة تُجمَّع الآن في regex واحد بحدود \w
        # (يدعم العربية لأن \w يطابق حروف العربية في Python). البدائل
        # الأطول أولاً حتى تفوز «حلول دراسيه» على أي تقاطع جزئي.
        def _signal_boundary_re(terms: Any) -> Optional["re.Pattern[str]"]:
            alts: List[str] = []
            if isinstance(terms, list):
                for _t in terms:
                    if isinstance(_t, str) and _t.strip():
                        alts.append(re.escape(_t))
            if not alts:
                return None
            alts.sort(key=len, reverse=True)
            try:
                # v14.9.0: Arabic conjunction prefixes attach to the first word
                # ("w-nihal"/"w-nusawi"/"al-tawasul") — optional prefixes before the term
                # with word boundaries before and after.
                prefix = r"(?:وال|فال|بال|كال|لل|ال|و|ف|ك|ل|ب)?"
                return re.compile(
                    r"(?<!\w)" + prefix + "(?:" + "|".join(alts) + r")(?!\w)"
                )
            except re.error:
                return None

        self._ad_hard_re = _signal_boundary_re(self._ad_signals.get("hard_signals"))
        self._ad_medium_re = _signal_boundary_re(self._ad_signals.get("medium_signals"))
        self._ad_cta_re = _signal_boundary_re(self._ad_signals.get("cta_signals"))
        self._ad_institution_re = _signal_boundary_re(self._ad_signals.get("institution_terms"))
        _prov_re = self._ad_signals.get("provider_profile", {})
        self._ad_strong_re = _signal_boundary_re(
            (_prov_re.get("strong_provider") or []) + (_prov_re.get("individual_provider") or [])
        )
        self._ad_weak_re = _signal_boundary_re(_prov_re.get("weak_provider"))
        _pm_re = self._ad_signals.get("price_signals", {}).get("payment_methods", {})
        self._ad_payment_re = _signal_boundary_re(_pm_re.get("terms"))

        # Spam categories
        self._spam_categories: Dict[str, List[str]] = kw.get("spam_categories", {})
        self._spam_all: Set[str] = set()
        for category, terms in self._spam_categories.items():
            if isinstance(terms, list):
                self._spam_all.update(_norm_set(terms))

        # Emoji signals
        emoji_data = kw.get("emoji_signals", {})
        self._ad_emoji: Set[str] = set(emoji_data.get("ad_style_emoji", []))
        self._neutral_emoji: Set[str] = set(emoji_data.get("neutral_emoji", []))

        # Ad blockers
        self._ad_blockers: Set[str] = set(kw.get("ad_blockers", []))
        self._ad_blockers = {b.lower() for b in self._ad_blockers if isinstance(b, str)}

        _hard_terms: Set[str] = set()
        _hs = self._ad_signals.get("hard_signals", [])
        if isinstance(_hs, list):
            _hard_terms.update(_hs)
        _provider = self._ad_signals.get("provider_profile", {})
        if isinstance(_provider, dict):
            for pkey in ("strong_provider", "individual_provider"):
                plist = _provider.get(pkey, [])
                if isinstance(plist, list):
                    _hard_terms.update(plist)
        _hard_terms.update(self._ad_blockers)
        self._ad_hard_trie = WeightedTrie(_hard_terms)

        _ignore_weak_keys = {"greetings", "thanks", "affirmations", "wellbeing", "reactions"}
        ignore_data = kw.get("ignore_signals", {})
        self._ignore_all: Set[str] = set()
        self._ignore_weak: Set[str] = set()
        self._ignore_strong: Set[str] = set()
        for category, terms in ignore_data.items():
            if isinstance(terms, list):
                normed = _norm_set(terms)
                self._ignore_all.update(normed)
                if category in _ignore_weak_keys:
                    self._ignore_weak.update(normed)
                else:
                    self._ignore_strong.update(normed)

        # Help expressions
        self._help_expressions: Set[str] = _norm_set(kw.get("help_expressions", []))
        self._help_trie = WeightedTrie(self._help_expressions)

        # Action verbs
        action_verbs_data = kw.get("action_verbs", {})
        self._action_verbs: Set[str] = set()
        for key in ["core", "suffixed_forms", "imperative_forms"]:
            if isinstance(action_verbs_data.get(key), list):
                self._action_verbs.update(_norm_set(action_verbs_data.get(key, [])))

        _help_anchor_terms: Set[str] = _norm_set(
            {"يساعدني", "تساعدني", "يسعفني", "فزعوا لي", "فزعوا"}
        )
        for _imp in (action_verbs_data.get("imperative_forms") or []):
            if isinstance(_imp, str):
                _help_anchor_terms.add(self._normalize_term(_imp))
        self._help_anchor_trie = WeightedTrie(_help_anchor_terms)

        # Subject markers
        subject_data = kw.get("subject_markers", {})
        self._subject_markers: Set[str] = set()
        for key in ["student_pronouns", "student_question_subject"]:
            if isinstance(subject_data.get(key), list):
                self._subject_markers.update(_norm_set(subject_data.get(key, [])))

        # Implicit request patterns
        implicit_data = kw.get("implicit_request_patterns", {})
        self._implicit_request_all: Set[str] = set()
        for key in ["availability_question", "problem_state"]:
            if isinstance(implicit_data.get(key), list):
                self._implicit_request_all.update(_norm_set(implicit_data.get(key, [])))

        # Solve actions
        solve_data = kw.get("solve_actions", {})
        self._solve_academic: Set[str] = set()
        self._technical_problem_terms: Set[str] = set()
        if isinstance(solve_data.get("academic_solution"), list):
            self._solve_academic.update(_norm_set(solve_data.get("academic_solution", [])))
        if isinstance(solve_data.get("technical_problem_terms"), list):
            self._technical_problem_terms.update(_norm_set(solve_data.get("technical_problem_terms", [])))

        # Dialect mapping
        self._dialect_map: Dict[str, str] = {}
        dialect_data = kw.get("dialect_mapping", {})
        for category, mapping in dialect_data.items():
            if isinstance(mapping, dict):
                for k, v in mapping.items():
                    nk = self._normalize_term(k)
                    nv = self._normalize_term(v)
                    self._dialect_map[nk] = nv

        # University context
        self._university_context: Set[str] = set()
        university_data = kw.get("university_context", {})
        for key, value in university_data.items():
            if isinstance(value, list):
                self._university_context.update(_norm_set(value))

        for strong_key in ("academic_departments", "academic_levels"):
            for term in _norm_list(university_data.get(strong_key, [])):
                self._academic_weights.setdefault(term, 1.0)
                self._academic_objects_all.add(term)

        if _request_frame_enabled():
            # العامية تُسقط همزة آخر الاسم («فيزيا»، «كيميا»): صيغة مشتقة لا كلمة جديدة
            for term, weight in list(self._academic_weights.items()):
                short = _AR_FINAL_HAMZA.sub("ا", term)
                if short != term and len(short) >= 4:
                    self._academic_weights.setdefault(short, weight)
                    self._academic_objects_all.add(short)

        self._expert_words: Set[str] = {"خبير", "متخصص", "مختص", "فاهم", "شاطر", "محترف"}
        roles = university_data.get("university_roles", [])
        if isinstance(roles, list):
            self._expert_words.update(_norm_set(roles))

        # Distance config
        self._distance_config: Dict[str, Any] = kw.get("distance_scoring_config", {})

        # Length modifier
        self._length_modifier: Dict[Tuple[int, int], float] = {}
        length_data = kw.get("length_modifier", {})
        for key, value in length_data.items():
            if isinstance(key, str) and "_to_" in key:
                parts = key.split("_to_")
                try:
                    start = int(parts[0])
                    end = int(parts[1])
                    self._length_modifier[(start, end)] = float(value)
                except Exception:
                    pass

        # Scoring weights
        self._scoring_weights: Dict[str, float] = {}
        weights_data = kw.get("scoring_weights", {})
        positive_modules = weights_data.get("positive_modules", {})
        if isinstance(positive_modules, dict):
            for key, value in positive_modules.items():
                self._scoring_weights[key] = float(value)

        # Clause boundaries
        self._clause_boundaries: Set[str] = set()
        boundaries = self._negation.get("clause_boundaries", [])
        if isinstance(boundaries, list):
            self._clause_boundaries.update(_norm_set(boundaries))

        pre_verb_terms = []
        if isinstance(pre_verb, dict):
            pre_verb_terms = [t for t in pre_verb.get("terms", []) if isinstance(t, str)]
        _conj = _request_frame_enabled()
        self._pre_verb_pattern = _boundary_regex(pre_verb_terms, _conj)
        post_clause_terms = post_clause if isinstance(post_clause, list) else []
        self._post_clause_pattern = _boundary_regex(post_clause_terms, _conj)

        # Build final sets
        self.request_words: Set[str] = set(self._intent_verbs_all).union(self._request_phrases_all)
        self.context_words: Set[str] = set(self._academic_objects_all).union(self._university_context)
        self.indirect_words: Set[str] = set(self._indirect_request_all).union(self._implicit_request_all)
        self.urgency_words: Set[str] = self._urgency_all
        self.ignore_words: Set[str] = self._ignore_all

        self.request_words = _expand_al_variants(self.request_words)
        self.context_words = _expand_al_variants(self.context_words)
        self.indirect_words = _expand_al_variants(self.indirect_words)
        self.urgency_words = _expand_al_variants(self.urgency_words)
        self.implicit_words_variants = _expand_al_variants(self._implicit_request_all)

        self.advertisement_words: Set[str] = set()
        for signal_list in ["hard_signals", "medium_signals"]:
            signals = self._ad_signals.get(signal_list, [])
            if isinstance(signals, list):
                self.advertisement_words.update(signals)
        self.education_words: Set[str] = set(self._ad_signals.get("institution_terms", []))
        self.emoji_advertisement: Set[str] = self._ad_emoji
        self.ad_blockers: Set[str] = self._ad_blockers
        self.spam_patterns: Set[str] = self._spam_all

        # Legacy flat keys
        old_request = _norm_set(kw.get("request", []))
        old_context = _norm_set(kw.get("request_context", []))
        old_indirect = _norm_set(kw.get("indirect_request", []))
        old_urgency = _norm_set(kw.get("urgency", []))
        old_ignore = _norm_set(kw.get("ignore", []))
        old_ad = _norm_set(kw.get("advertisement", []))
        old_edu = _norm_set(kw.get("education_providers", []))
        old_emoji = set(kw.get("emoji_advertisement", []))
        old_blockers = set(kw.get("ad_blockers", []))
        old_spam = _norm_set(kw.get("spam_patterns", []))

        self.request_words.update(old_request)
        self.context_words.update(old_context)
        self.indirect_words.update(old_indirect)
        self.urgency_words.update(old_urgency)
        self.ignore_words.update(old_ignore)
        self.advertisement_words.update(old_ad)
        self.education_words.update(old_edu)
        self.emoji_advertisement.update(old_emoji)
        self.ad_blockers.update(old_blockers)
        self.spam_patterns.update(old_spam)

        self.request_words = set(self.request_words)
        self.context_words = set(self.context_words)
        self.indirect_words = set(self.indirect_words)
        self.urgency_words = set(self.urgency_words)
        self.ignore_words = set(self.ignore_words)
        self.advertisement_words = set(self.advertisement_words)
        self.education_words = set(self.education_words)
        self.emoji_advertisement = set(self.emoji_advertisement)
        self.ad_blockers = set(self.ad_blockers)
        self.spam_patterns = set(self.spam_patterns)
        self._boost_patterns = set(self._boost_patterns)

        # Build tries
        self._request_trie = WeightedTrie(self.request_words)
        self._context_trie = WeightedTrie(self.context_words)
        self._indirect_trie = WeightedTrie(self.indirect_words)
        self._urgency_trie = WeightedTrie(self.urgency_words)
        self._ignore_trie = WeightedTrie(self.ignore_words)
        self._ignore_strong_trie = WeightedTrie(self._ignore_strong)
        self._ad_trie = WeightedTrie(self.advertisement_words)
        self._education_trie = WeightedTrie(self.education_words)

        self._negation_trie = WeightedTrie(self._negation_all)
        self._resolution_trie = WeightedTrie(self._resolution_phrases)
        self._boost_trie = WeightedTrie(self._boost_patterns)
        self._implicit_trie = WeightedTrie(self.implicit_words_variants)
        self._spam_trie = WeightedTrie(self._spam_all)
        self._ad_blocker_trie = WeightedTrie(self._ad_blockers)

        self._subject_markers_trie = WeightedTrie(self._subject_markers)
        self._action_verbs_trie = WeightedTrie(self._action_verbs)

        # Fuzzy candidate terms
        fuzzy_terms_set = set()
        only_for = getattr(self, "_fuzzy_only_for", []) or ["intent_verbs"]
        if "intent_verbs" in only_for:
            fuzzy_terms_set.update(self._intent_verbs_all)
        if "request_phrases" in only_for:
            fuzzy_terms_set.update(self._request_phrases_all)
        if "high_confidence_boost_patterns" in only_for:
            fuzzy_terms_set.update(self._boost_patterns)
        self._all_fuzzy_terms: List[str] = list(fuzzy_terms_set)

        self._fuzzy_terms_by_len: Dict[int, List[str]] = {}
        for term in self._all_fuzzy_terms:
            if term and " " not in term:
                self._fuzzy_terms_by_len.setdefault(len(term), []).append(term)

        self._raw_keywords = kw

        self._dialect_pattern = None
        self._build_dialect_pattern()
        # v19.7.0: استثناءات التجاهل — تُبنى بعد خريطة اللهجات لتطابق النص المنظّف
        self._build_ignore_exceptions(kw)
        # v20.0.0: إطار الطلب — جذوع الأفعال من الملف نفسه، فتتوسع معه
        self._frame_on = _request_frame_enabled()
        self._frames = RequestFrameAnalyzer(kw, self._normalize_term)

    def _build_ignore_exceptions(self, kw: Dict[str, Any]) -> None:
        """v19.7.0: ignore_signals._exceptions — عبارات تحوي كلمة تجاهل قوية لكنها ليست
        موضوعاً اجتماعياً/سياسياً («جامعه الملك سعود»، «المملكه»، «كم السعر»).
        تُخفى قبل فحص مُشغّلات التجاهل فقط؛ لا تمس أي مطابقة أخرى. أي كلمة تجاهل
        أخرى خارج العبارة تبقى فعّالة («سياره ... جامعه الملك» يُتجاهل كما كان)."""
        self._ignore_exc_re = None
        sig = kw.get("ignore_signals") if isinstance(kw, dict) else None
        data = sig.get("_exceptions") if isinstance(sig, dict) else None
        terms = data.get("terms") if isinstance(data, dict) else None
        if not isinstance(terms, list):
            return
        variants: Set[str] = set()
        for t in terms:
            if not isinstance(t, str):
                continue
            n = " ".join(self._normalize_term(t).split())
            if n:
                variants.add(n)
                variants.add(" ".join(self._apply_dialect_mapping(n).split()))
        variants.discard("")
        if not variants:
            return
        try:
            self._ignore_exc_re = re.compile(
                "|".join(re.escape(v) for v in sorted(variants, key=len, reverse=True))
            )
        except re.error as exc:
            logger.error("Failed to compile ignore exceptions: {}", exc)

    def _mask_ignore_exceptions(self, text: str) -> str:
        rx = getattr(self, "_ignore_exc_re", None)
        if rx is None or not text:
            return text
        return rx.sub(lambda m: " " * len(m.group(0)), text)

    # ------------------------------------------------------------------
    # v14.4 boundary-aware search helpers
    # ------------------------------------------------------------------
    def _search_all_valid(self, trie: WeightedTrie, text: str) -> List[Tuple[str, float, int]]:
        """All trie matches that start at a word boundary (or after clitics)."""
        return trie.search_valid(text)

    def _search_first_valid(self, trie: WeightedTrie, text: str) -> Optional[Tuple[str, float, int]]:
        # v14.5.1: توقّف عند أول مطابقة صالحة بدل تجميع كل النتائج.
        hit = trie.search_valid(text, first_only=True)
        return hit[0] if hit else None

    # v20.0.0: لواحق (ضمير/جمع) تبقى معها الكلمة هي نفسها
    _WORD_SUFFIXES: Final = frozenset({
        "ه", "ها", "هم", "ي", "نا", "ك", "كم", "ين", "ون", "ات", "ان",
    })

    def _search_whole_word(self, trie: WeightedTrie, text: str) -> List[Tuple[str, float, int]]:
        """مطابقات ككلمات كاملة (مع لاحقة ضمير/جمع) — لقوائم التجاهل والاستعجال.

        الشجرة تتحقق من بداية الكلمة فقط؛ فكانت «بيع» تطابق «بيعرف» و«ذهب» تطابق
        «ذهبت» و«لا» تطابق «لازم» فتُرفض الرسالة بـignore_pattern، وكانت «الان»
        تطابق «الانجليزي» فيُعلَّم كل طلب إنجليزي «مستعجل».
        """
        if not self._frame_on:
            return trie.search_valid(text, first_only=True)
        out = []
        for hit in trie.search_valid(text):
            if self._ends_word(text, hit[2] + len(hit[0]), len(hit[0]) > 2):
                out.append(hit)
        return out

    def _ends_word(self, text: str, end: int, suffix_ok: bool = True) -> bool:
        """هل تنتهي الكلمة عند end، أو بلاحقة ضمير/جمع؟ (مع تكرار الحرف الأخير: «بحثث»)"""
        while end < len(text) and text[end] == text[end - 1]:
            end += 1
        i = end
        while i < len(text) and "\u0621" <= text[i] <= "\u064a":
            i += 1
        return i == end or (suffix_ok and text[end:i] in self._WORD_SUFFIXES)

    @staticmethod
    def _search_best(
        trie: WeightedTrie,
        text: str,
        weight_of,
    ) -> Optional[Tuple[str, float, int]]:
        """Highest-weight boundary-valid match (ties → earliest position)."""
        best: Optional[Tuple[str, float, int]] = None
        best_key: Optional[Tuple[float, int]] = None
        seen: Set[str] = set()
        for word, _static_weight, pos in trie.search_valid(text):
            if word in seen:
                continue
            seen.add(word)
            key = (weight_of(word), -pos)
            if best_key is None or key > best_key:
                best, best_key = (word, weight_of(word), pos), key
        return best

    def _search_best_context(
        self, text: str, intent_pos: Optional[int]
    ) -> Tuple[Optional[Tuple[str, float, int]], List[Tuple[str, float, int]]]:
        candidates = []
        seen: Set[str] = set()
        for word, _w, pos in self._context_trie.search_valid(text):
            # جذع قصير داخل كلمة أخرى: «لاب» في «لابتوبي»، «طب» في «طبخ»
            if self._frame_on and len(word) <= 3 and not self._ends_word(text, pos + len(word)):
                continue
            if word in seen:
                continue
            seen.add(word)
            candidates.append((word, self._adaptive_academic.get(word, 0.7), pos))
        if not candidates:
            return None, []
        if intent_pos is None:
            best = max(candidates, key=lambda c: (c[1], -c[2]))
        else:
            best = max(candidates, key=lambda c: (c[1], -abs(c[2] - intent_pos)))
        return best, candidates

    def _build_tries(self) -> None:
        pass

    def reload_keywords(self, path: str = "keywords.json") -> None:
        from config import load_keywords
        # v14.5.1: أغلق الحاجز قبل بناء الحالة — التحليلات الجارية تنتظر
        # انتهاء إعادة التحميل قبل قراءة tries/weights.
        self._reload_event.clear()
        try:
            fresh = load_keywords(path)
            fuzzy_data = fresh.get("fuzzy_matching", {})
            self._fuzzy_enabled = (
                _cfg("FUZZY_MATCHING_ENABLED", fuzzy_data.get("enabled", True))
                and RAPIDFUZZ_AVAILABLE
            )
            self._fuzzy_score_cutoff = _cfg("FUZZY_SCORE_CUTOFF", 85.0)
            self._fuzzy_max_edit_distance = _cfg("FUZZY_MAX_EDIT_DISTANCE", fuzzy_data.get("max_edit_distance", 1))
            self._fuzzy_min_token_length = _cfg("FUZZY_MIN_TOKEN_LENGTH", fuzzy_data.get("minimum_token_length", 5))
            self._fuzzy_only_for = fuzzy_data.get("only_for", [])

            self._load_keyword_sets(fresh)
            try:
                self._text_cache.clear()
            except Exception:
                pass
            if hasattr(self, "_adaptive_intent"):
                self._adaptive_intent = self._reseed_adaptive(self._adaptive_intent, self._intent_weights)
                self._adaptive_academic = self._reseed_adaptive(self._adaptive_academic, self._academic_weights)
            self._stats["keyword_reloads"] = self._stats.get("keyword_reloads", 0) + 1
            logger.info(
                "Filter keyword sets reloaded from {} | templates={} entries | boost_patterns_total={}",
                path, len(fresh.get("templates", {})), len(self._boost_patterns),
            )
        finally:
            # v14.5.1: افتح الحاجز دائماً — حتى لو فشل التحميل —
            # تحليل عالق للأبد أسوأ بكثير من حالة جزئية.
            self._reload_event.set()

    @staticmethod
    def _reseed_adaptive(existing: AdaptiveWeights, static_defaults: Dict[str, float]) -> AdaptiveWeights:
        merged = dict(static_defaults)
        if hasattr(existing, "weights"):
            for term, learned in existing.weights.items():
                if term in merged:
                    merged[term] = learned
        alpha = getattr(existing, "alpha", 0.05)
        return AdaptiveWeights(merged, alpha=alpha)

    _build_keyword_sets = reload_keywords

    def _build_dialect_pattern(self) -> None:
        if not self._dialect_map:
            self._dialect_pattern = None
            return
        known = (
            getattr(self, "request_words", set())
            | getattr(self, "context_words", set())
            | getattr(self, "indirect_words", set())
            | getattr(self, "_boost_patterns", set())
        )
        sources = [
            src
            for src in self._dialect_map
            if src
            and not any(k != src and src in k for k in known)
        ]
        variants = sorted(sources, key=len, reverse=True)
        escaped = [re.escape(v) for v in variants if v]
        if not escaped:
            self._dialect_pattern = None
            return
        boundary = r"(?:(?<=^)|(?<=[\s.,!?؟،]))(%s)(?=$|[\s.,!?؟،])"
        try:
            self._dialect_pattern = re.compile(boundary % "|".join(escaped))
        except re.error as exc:
            logger.error("Failed to compile dialect pattern: {}", exc)
            self._dialect_pattern = None

    def _normalize_arabic(self, text: str) -> str:
        text = text.translate(self.ARABIC_NORMALIZE)
        if PYARABIC_AVAILABLE:
            try:
                text = araby.strip_tashkeel(text)
                text = araby.strip_tatweel(text)
            except Exception as exc:
                logger.debug("pyarabic normalization failed: {}", exc)
        else:
            text = _FALLBACK_TASHKEEL_RE.sub("", text)
        return text

    def _apply_dialect_mapping(self, text: str) -> str:
        if not self._dialect_pattern:
            return text

        def _sub(match: "re.Match") -> str:
            return self._dialect_map.get(match.group(1), match.group(1))

        capped = text if len(text) <= MAX_REGEX_INPUT_LEN else text[:MAX_REGEX_INPUT_LEN]
        try:
            return self._dialect_pattern.sub(_sub, capped)
        except re.error:
            return capped

    @staticmethod
    def _demonstrative(m: "re.Match") -> str:
        conj, prep = m.group(1), m.group(2)
        if not conj and not prep:
            return m.group(0)          # «هالواجب» وحدها يعرفها _PREFIX_CLITICS
        return conj + ("لل" if prep == "ل" else prep + "ال")

    def _clean(self, text: str) -> Tuple[str, str]:
        """Returns (cleaned_for_matching, original_preserved)."""
        original = text
        cleaned = WS_PATTERN.sub(" ", text).strip()
        cleaned = cleaned.lower()
        cleaned = self._normalize_arabic(cleaned)
        if self._frame_on:
            cleaned = _AR_ELONGATED.sub(
                lambda m: m.group(1) or m.group(2) or m.group(3) or m.group(0)[:2], cleaned)
            if "هال" in cleaned:
                cleaned = _AR_HAL.sub(self._demonstrative, cleaned)
        if _AR_REPEAT_4PLUS.search(cleaned):
            cleaned = _AR_REPEAT_4PLUS.sub(r"\1\1\1", cleaned)
        cleaned = cleaned.translate(_AR_DIGIT_MAP)
        cleaned = self._apply_dialect_mapping(cleaned)
        return cleaned, original

    def _is_arabic(self, text: str) -> Tuple[bool, float]:
        """v14.5.1: عتبة النسبة العربية أصبحت من CFG (MIN_ARABIC_CONFIDENCE)
        بدلاً من 0.12 المضمّنة. الافتراضي في config.py = 0.12 → نفس السلوك
        القديم حرفياً إلا إذا ضبط المشغّل الحقل صراحةً في accounts.env/Render.
        """
        if not text:
            return False, 0.0
        arabic_count = sum(1 for c in text if c in self.ARABIC_CHARS)
        if arabic_count == 0:
            return False, 0.0
        letter_count = sum(1 for c in text if c.isalpha())
        ratio = arabic_count / max(letter_count, 1)
        # v14.5.1: عتبة من CFG — تقبل الضبط عبر MIN_ARABIC_CONFIDENCE
        threshold = _cfg("MIN_ARABIC_CONFIDENCE", 0.12)
        if ratio >= threshold:
            return True, ratio
        if LANGDETECT_AVAILABLE:
            try:
                lang = detect(text)
                return lang == "ar", (0.85 if lang == "ar" else ratio)
            except Exception as exc:
                logger.debug("langdetect failed: {}", exc)
        return ratio >= threshold, ratio

    _REPEAT_CHARS_PATTERN: Final = re.compile(r"(.)\1{4,}")

    async def _spam_score(self, text: str) -> float:
        score = 0.0
        if not text:
            return score
        phone_m, urls, emojis, repeat_m = await _await_all(
            safe_search_async(PHONE_PATTERN, text),
            safe_findall_async(URL_PATTERN, text),
            safe_findall_async(EMOJI_PATTERN, text),
            safe_search_async(self._REPEAT_CHARS_PATTERN, text),
        )
        if phone_m:
            score += 0.3
        url_count = len(urls)
        score += min(0.4, url_count * 0.2)
        emoji_count = len(emojis)
        score += min(0.2, emoji_count * 0.04)
        if repeat_m:
            score += 0.15
        return min(score, 1.0)

    @staticmethod
    def _strip_conj_token(t: str) -> str:
        """v14.9.0: إزالة بادئة العطف (و/ف) من الكلمة —
        "ونسوي"/"واحتاج" → "نسوي"/"احتاج". الو/الف فقط والتوكن أطول من
        حرفين؛ فحص الصيغتين (خام + مجردة) معاً يحمي الكلمات الأصلية
        مثل "واجبات" من أي تأثير جانبي."""
        return t[1:] if len(t) > 2 and t[0] in "وف" else t

    def commercial_offer_score(self, norm_text: str) -> int:
        """v14.9.0 (F-01): درجة العرض التجاري على شكل طلب.

        يقيس «فريق يقدّم خدمات» («نحل واجبات وتقارير، تواصل واتس») — نمط
        ينتحل شكل الطلب لكنه إعلان. المطابقة على مستوى كلمة (token) بعد
        التطبيع، لا substring، حتى لا يلتقط «بحث» داخل «بحثت»:
          * فعل عرض (_OFFER_VERBS) يليه خلال 1-4 كلمات اسم أكاديمي
            (_OFFER_NOUNS) → +2
          * كل كلمة CTA مبيعات (_OFFER_CTA) → +1
        عتبة التجاهل الصارم: offer_score >= 2 (تطبَّق في classify()).
        """
        if not norm_text:
            return 0
        # v14.9.0: تطبيع دفاعي — العقد أن norm_text مُطبّع من _clean()، لكن
        # المسار الدفاعي يضمن ة→ه وأ→ا لأي مستدعٍ مستقبلي يمرر نصاً خاماً.
        norm_text = self._normalize_arabic(norm_text.lower())
        tokens = norm_text.split()
        if not tokens:
            return 0
        # البادئات العربية للعطف (w/f) تلحق بأول كلمة: "w-ahtaj" = و+احتاج،
        # لكن "واجبات" كلمة أصلية تبدأ بو — نفحص الصيغتين (خام + مجردة) معاً.
        forms = [(t, self._strip_conj_token(t)) for t in tokens]

        def _any_in(terms) -> bool:
            return any((t in terms) or (b in terms) for t, b in forms)

        # حارس سياق الطلب الشخصي الصادق: مزيج "ابغى/احتاج… + مساعدة/يساعدني…"
        # = طالب يوصف وضعه بصيغة الجماعة — الأفعال الجماعية وصف لا عرض.
        personal_frame = (
            _any_in(self._PERSONAL_REQUEST_TOKENS)
            and _any_in(self._HELP_SEEK_TOKENS)
        )
        score = 0
        for i, (tok, bare) in enumerate(forms):
            if tok in self._OFFER_CTA or bare in self._OFFER_CTA:
                score += 1
                continue
            is_solution_only = (
                tok in self._OFFER_SOLUTION_ONLY_VERBS
                or bare in self._OFFER_SOLUTION_ONLY_VERBS
            )
            is_verb = (
                tok in self._OFFER_VERBS
                or bare in self._OFFER_VERBS
                or is_solution_only
            )
            if not is_verb:
                continue
            # حارس النافي: "ما نحل واجبات هنا" — نافٍ مباشرة قبل الفعل يلغيه
            # (نفحص الصيغتين للكلمة السابقة: "وما" → "ما").
            prev_tok, prev_bare = forms[i - 1]
            if i > 0 and (
                prev_tok in self._OFFER_NEGATOR_TOKENS
                or prev_bare in self._OFFER_NEGATOR_TOKENS
                or prev_tok in self._COLLECTIVE_NEED_TOKENS
                or prev_bare in self._COLLECTIVE_NEED_TOKENS
            ):
                continue
            if personal_frame:
                continue
            window = forms[i + 1:i + 5]
            nouns = (
                self._OFFER_SOLUTION_NOUNS if is_solution_only
                else self._OFFER_ALL_NOUNS
            )
            if any((w in nouns) or (wb in nouns) for w, wb in window):
                score += 2
        return score

    def _detect_advertisement(
        self, text: str, offer_score: Optional[int] = None
    ) -> Tuple[float, List[str]]:
        if not getattr(CFG, "AD_DETECTION_ENABLED", True):
            return (0.0, [])
        ad_score = 0.0
        reasons = []

        # v14.9.0 (F-15): مطابقة بحدود كلمات عبر regex مجمّعة لكل قائمة
        if self._ad_hard_re is not None:
            for m in self._ad_hard_re.finditer(text):
                ad_score += 0.4
                reasons.append(f"hard_ad_signal: {m.group(0)}")

        if self._ad_medium_re is not None:
            for m in self._ad_medium_re.finditer(text):
                ad_score += 0.2
                reasons.append(f"medium_ad_signal: {m.group(0)}")

        strong_hits: List[str] = (
            [m.group(0) for m in self._ad_strong_re.finditer(text)]
            if self._ad_strong_re is not None else []
        )
        weak_hits: List[str] = (
            [m.group(0) for m in self._ad_weak_re.finditer(text)]
            if self._ad_weak_re is not None else []
        )
        strong_count = len(strong_hits)
        weak_count = len(weak_hits)

        if strong_count > 0:
            ad_score += 0.3
            reasons.append("provider_detected")
        elif weak_count >= _cfg("AD_WEAK_PROVIDER_THRESHOLD", 2):
            ad_score += 0.25
            reasons.append("weak_provider_multiple")

        if self._ad_cta_re is not None:
            for m in self._ad_cta_re.finditer(text):
                ad_score += 0.1
                reasons.append(f"cta_signal: {m.group(0)}")

        if self._ad_payment_re is not None and strong_count > 0:
            for m in self._ad_payment_re.finditer(text):
                ad_score += 0.1
                reasons.append(f"payment_signal: {m.group(0)}")

        if self._ad_institution_re is not None:
            for m in self._ad_institution_re.finditer(text):
                ad_score += 0.15
                reasons.append(f"institution_term: {m.group(0)}")

        if weak_count > 0 and strong_count == 0:
            commercial_context = any(
                r.startswith(("medium_ad_signal", "cta_signal", "payment_signal",
                              "institution_term", "url_signal"))
                for r in reasons
            )
            if commercial_context:
                # v14.9.0: weak_hits مأخوذة أصلاً من regex بحدود كلمات —
                # فحص الحدود اليدوي السابق أصبح مضمّناً في المطابقة نفسها.
                _collective_guard = any(
                    g in text for g in (
                        "نحتاج", "مع بعض", "مع بعضنا", "مشروعنا", "واجبنا",
                        "بحثنا", "قروبنا", "مجموعتنا",
                    )
                )
                if weak_hits and not _collective_guard:
                    ad_score += 0.4
                    reasons.append("commercial_prefix")

        for pattern in self._ad_blockers:
            if pattern in text:
                ad_score += 0.2
                reasons.append(f"url_signal: {pattern}")

        ad_emoji_count = sum(1 for emoji in self._ad_emoji if emoji in text)
        if ad_emoji_count >= _cfg("AD_EMOJI_THRESHOLD", 3):
            ad_score += 0.2
            reasons.append(f"ad_emoji_count: {ad_emoji_count}")

        # ═══ v14.9.0 (F-01): دمج درجة العرض التجاري في كشف الإعلان ═══
        if offer_score is None:
            offer_score = self.commercial_offer_score(text)
        if offer_score >= 2:
            ad_score += 0.45
            reasons.append(f"commercial_offer: {offer_score}")
        elif offer_score == 1:
            ad_score += 0.2
            reasons.append("commercial_offer: 1")

        return min(ad_score, 1.0), reasons

    # v19.7.0: كلمات تسبق فعل الحل مباشرة فتلغي معناه: نوافٍ («ما لقيت»، «ماني لاقي»)
    # وأدوات شرط («اذا لقيت احد يسوي الواجب بلغوني»، «لو حصلت احد»).
    _RESOLUTION_NEGATORS = frozenset({
        "ما", "مو", "مش", "لم", "لن", "مب", "ماني", "مانيب", "ماقد", "ماعمري", "اذا", "لو",
    })

    def _negated_before(self, text: str, pos: int) -> bool:
        """True إذا كانت الكلمة السابقة مباشرة لـ pos نافياً أو أداة شرط (مع «و/ف» و«ما قد»)."""
        toks = text[:pos].split()
        if not toks:
            return False
        tok = toks[-1]
        if tok == "قد" and len(toks) >= 2:
            tok = toks[-2]
        if tok in self._RESOLUTION_NEGATORS:
            return True
        return len(tok) > 2 and tok[0] in "وف" and tok[1:] in self._RESOLUTION_NEGATORS

    def _detect_negation(self, text: str, intent_pos: Optional[int]) -> Tuple[bool, float, List[str]]:
        if not getattr(CFG, "NEGATION_ENABLED", True):
            return (False, 0.0, [])
        exception_positions: List[int] = []
        for word, _w, pos in self._search_all_valid(self._resolution_trie, text):
            exception_positions.append(pos)
        for ex in self._negation_exceptions:
            start = text.find(ex)
            if start != -1 and valid_word_boundary(text, start):
                exception_positions.append(start)

        def _exception_near(pos: int) -> bool:
            for ex_pos in exception_positions:
                if abs(pos - ex_pos) <= (self.NEGATION_SCOPE_TOKENS + 1) * 3:
                    return True
            return False

        # 1) Resolution phrases
        # v19.7.0: عبارة الحل المسبوقة مباشرة بنافٍ («ما لقيت حل»، «وما خلصت»، «للحين
        # ما لقيت احد») تعني أن المشكلة قائمة — لا تُحتسب حلاً. بقية السلوك كما هو:
        # أول مطابقة صالحة (غير منفية) بترتيب الموضع.
        _res_hits = [
            (_rw, _rwt, _rpos)
            for _rw, _rwt, _rpos in self._search_all_valid(self._resolution_trie, text)
            if not self._negated_before(text, _rpos)
        ]
        resolution_match = _res_hits[0] if _res_hits else None
        if resolution_match:
            res_phrase, _, res_pos = resolution_match
            # v19.7.0: «الطلب» الواقع داخل عبارة حل («لقيت احد يسوي البحث») مفعولٌ للحل
            # وليس طلباً جديداً → حل كامل.
            _inside_res = intent_pos is not None and any(
                _p <= intent_pos < _p + len(_w) for _w, _x, _p in _res_hits
            )
            if intent_pos is not None and intent_pos > res_pos and not _inside_res:
                logger.debug("Resolution phrase '{}' found but intent appears later; not fully negated", res_phrase)
                return True, 0.2, [f"resolution_phrase_with_new_request: {res_phrase}"]
            return True, 1.0, [f"resolution_phrase: {res_phrase}"]

        # 2) post_clause negators
        if self._post_clause_pattern is not None:
            for m in self._post_clause_pattern.finditer(text):
                neg_pos = m.start()
                if _exception_near(neg_pos):
                    continue
                if intent_pos is not None and intent_pos > neg_pos:
                    between = text[neg_pos:intent_pos]
                    _same_clause = not any(
                        b in between for b in self._clause_boundaries
                    ) and not _NEG_PUNCT_BOUNDARY_RE.search(between)
                    if (
                        _same_clause
                        and any(
                            w in m.group()
                            for w in self._POST_CLAUSE_WANT_NEGATORS
                        )
                        and self._token_distance(text, neg_pos, intent_pos)
                        <= self.NEGATION_SCOPE_TOKENS
                    ):
                        _tail = text[intent_pos:]
                        _later_intent = False
                        for b in self._clause_boundaries:
                            p = _tail.find(b)
                            if p != -1 and self._search_first_valid(
                                self._request_trie, _tail[p + len(b):]
                            ):
                                _later_intent = True
                                break
                        if not _later_intent:
                            return True, 0.8, [
                                f"post_clause_negates_object: {m.group()}"
                            ]
                    return True, 0.2, [f"post_clause_with_new_request: {m.group()}"]
                return True, 0.8, [f"post_clause_negator: {m.group()}"]

        # 3) pre_verb negators
        if self._pre_verb_pattern is not None:
            for m in self._pre_verb_pattern.finditer(text):
                neg_pos = m.start()
                if _exception_near(neg_pos):
                    continue
                if intent_pos is not None:
                    between = text[neg_pos:intent_pos]
                    if any(b in between for b in self._clause_boundaries):
                        continue
                    if _NEG_PUNCT_BOUNDARY_RE.search(between):
                        continue
                    dist = self._token_distance(text, neg_pos, intent_pos)
                    if dist > self.NEGATION_SCOPE_TOKENS:
                        continue
                    if dist > 1 and m.group()[0] in "وف":
                        # v20.0.0: «وما ذاكرت ابي ملخص» — النفي على «ذاكرت» لا على «ابي»
                        continue
                    neg_score = 0.8 if dist <= 1 else 0.25
                    return True, neg_score, [f"pre_verb_negator: {m.group()}"]
                return True, 0.8, [f"pre_verb_negator: {m.group()}"]

        return False, 0.0, []

    @staticmethod
    def _token_distance(text: str, pos_a: int, pos_b: int) -> int:
        lo, hi = sorted((pos_a, pos_b))
        return text.count(" ", lo, hi)

    def _calculate_distance_score(self, intent_pos: int, academic_pos: int, text_len: int) -> float:
        distance = abs(intent_pos - academic_pos)
        thresholds = self._distance_config.get("thresholds", {})

        for range_str, data in thresholds.items():
            if "_to_" in range_str:
                try:
                    start_str, end_str = range_str.split("_to_")
                    start, end = int(start_str), int(end_str)
                    if start <= distance <= end:
                        return float(data.get("score_multiplier", 1.0))
                except Exception:
                    continue
            elif range_str == "16_plus":
                if distance >= 16:
                    return float(data.get("score_multiplier", 0.15))

        if text_len > 100:
            if distance <= 10:
                return 0.9
            elif distance <= 20:
                return 0.7
            else:
                return 0.4
        else:
            if distance <= 5:
                return 1.0
            elif distance <= 10:
                return 0.8
            else:
                return 0.5

    @staticmethod
    def _weighted_confidence(
        intent: float, academic: float, grammar: float,
        distance: float, urgent: bool, context_hits: int,
    ) -> float:
        """v20.0.0: المعادلة الموزونة في مكان واحد — كانت منسوخة في النواة وفي
        _clause_rescore، فأي تعديل على إحداهما كان يفصل المسارين بصمت."""
        parts = (
            (intent, CFG.SCORE_WEIGHT_INTENT),
            (academic, CFG.SCORE_WEIGHT_ACADEMIC),
            (grammar, CFG.SCORE_WEIGHT_GRAMMAR),
            (distance, CFG.SCORE_WEIGHT_DISTANCE),
            (1.0 if urgent else 0.0, CFG.SCORE_WEIGHT_URGENCY),
            (min(context_hits / 3.0, 1.0), CFG.SCORE_WEIGHT_CONTEXT),
        )
        total = sum(w for _v, w in parts) or 1.0
        return max(0.0, min(1.0, sum(v * w for v, w in parts) / total))

    def _object_distance(self, text: str, start: int, end: int, obj_pos: int, obj_len: int) -> float:
        """v20.0.0: القرب بين عبارة النية [start,end) والاسم الأكاديمي.

        عتبات keywords.json (0-3 / 4-7 / … / 16+) وحدتها الكلمات، بينما كان القياس
        بالحروف ومن بداية العبارة إلى بداية الاسم؛ فعبارة نية من 16 حرفاً
        («ابي احد يساعدني») كانت تأخذ 0.15 حتى والاسم يليها مباشرة.
        """
        if not self._frame_on:
            return self._calculate_distance_score(start, obj_pos, len(text))
        lo, hi = (end, obj_pos) if obj_pos >= start else (obj_pos + obj_len, start)
        gap = text.count(" ", lo, hi) if hi > lo else 0
        return self._calculate_distance_score(0, gap, len(text))

    def _get_length_modifier(self, token_count: int) -> float:
        for (start, end), value in self._length_modifier.items():
            if start <= token_count <= end:
                return value
        return 0.9

    def _fuzzy_intent_fallback(self, cleaned: str) -> Optional[Tuple[str, float, int]]:
        _t_det = _lp.detect_enter()
        try:
            return self._fuzzy_intent_fallback_impl(cleaned)
        finally:
            _lp.detect_exit(_t_det)

    def _fuzzy_intent_fallback_impl(self, cleaned: str) -> Optional[Tuple[str, float, int]]:
        if not self._fuzzy_enabled or not cleaned.strip():
            return None
        if not getattr(self, "_fuzzy_terms_by_len", {}):
            return None

        max_dist = max(1, int(self._fuzzy_max_edit_distance))
        best: Optional[Tuple[str, float, int]] = None
        best_score = 0.0
        offset = 0
        for token in cleaned.split():
            token_start = offset
            offset += len(token) + 1
            if len(token) < self._fuzzy_min_token_length:
                continue
            candidates: List[str] = list(self._fuzzy_terms_by_len.get(len(token), []))
            # v14.5.1: نافذة متناظرة — كان +/- delta يجمع الكلمات الأطول فقط
            # فيضيّع حالات «الطالب كتب أطول من الكلمة المفتاحية» (FN).
            for delta in range(1, max_dist + 1):
                candidates.extend(self._fuzzy_terms_by_len.get(len(token) + delta, []))
                if len(token) - delta >= self._fuzzy_min_token_length:
                    candidates.extend(self._fuzzy_terms_by_len.get(len(token) - delta, []))
            for term in candidates:
                scored = rf_process.extractOne(
                    token, [term], scorer=fuzz.ratio, score_cutoff=self._fuzzy_score_cutoff
                )
                if scored and scored[1] > best_score:
                    weight = self._adaptive_intent.get(term, self._intent_weights.get(term, 0.7)) * 0.85
                    best, best_score = (term, weight, token_start), scored[1]
        return best

    # «قريب من الجامعه»: الاسم الأكاديمي هنا مكان لا موضوع
    _LOCATIVE_RE: Final = re.compile(
        r"(?:قريب|قريبه|قريبين|قرب|جنب|بجنب|حول|حوالين|قدام|مقابل|يم|صوب)(?: من| ل)? (?:ال)?$"
    )
    _ABOUT_TOPIC_RE: Final = re.compile(
        r"(?<!\w)(?:بحث|تقرير|مقال|مقاله|عرض|بوربوينت|بروجكت|مشروع|برزنتيشن|بوستر|ملخص|موضوع|تعبير)"
        r"(?: \w+){0,2} عن (?=\w)"
    )
    _TIME_OF_RE: Final = re.compile(r"(?<!\w)(?:قبل|بعد|عقب|وقت|ايام|اثنا|خلال) (?:ال)?$")
    _INSTITUTION_WORDS: Final = frozenset({"جامعه", "الجامعه", "كليه", "الكليه", "مدرسه", "المدرسه", "معهد"})
    _LOCATIVE_FACTOR: Final[float] = 0.3

    # v20.0.0 — دمج إطار الطلب (request_frame) في الدرجات
    _FRAME_INTENT_WEIGHT: Final[Dict[int, float]] = {1: 0.3, 2: 0.85, 3: 0.95}
    _IMPLIED_OBJECT_WEIGHT: Final[float] = 0.7
    _NON_REQUEST_ROLES: Final = frozenset({"self", "info", "chatter", "other"})

    def _intent_weight_of(self, term: str) -> float:
        return self._adaptive_intent.get(term, self._intent_weights.get(term, 0.7))

    def _is_place(self, text: str, word: str, pos: int) -> bool:
        """«قريب من الجامعه» / «حقيبه للجامعه»: مكان أو وجهة، لا موضوع خدمة."""
        before = text[:pos]
        return self._LOCATIVE_RE.search(before) is not None or (
            word in self._INSTITUTION_WORDS and before.endswith(("لل", "لل ")))

    def _study_term(self, word: str) -> bool:
        # جذع قصير داخل كلمة أخرى («طب» في «طبي») لا يكفي
        return any(len(hit) > 3 or hit == w for w in (word, _bare_noun(word))
                   for hit, _w, _p in self._context_trie.search_valid(w))

    def _frame_has_object(self, frame: Frame, cleaned: str) -> bool:
        """هل للطلب موضوع دراسي؟ اسم أكاديمي، أو مقدّم خدمة، أو فعل أكاديمي بطبيعته."""
        if frame.names_provider or frame.study or frame.explicit or (frame.inherent and frame.strength >= 2):
            return True
        return self._search_first_valid(self._context_trie, cleaned) is not None

    def frame_requests(self, cleaned: str) -> bool:
        """للبوابة السريعة: هل يفتح إطار الطلب مدخلاً للمحرك بلا كلمة من القوائم؟"""
        if not self._frame_on:
            return False
        frame = self._frames.analyze(cleaned)
        return frame.own_task is not None or (
            frame.role == "request" and self._frame_has_object(frame, cleaned))

    def _asks_in_arabic(self, cleaned: str) -> bool:
        """«urgent ابي احد يسوي assignment»: الطلب عربي والمصطلح إنجليزي. مرشح اللغة
        يعدّ الحروف فيرفضها؛ الإطار العربي المكتمل دليل أقوى من نسبة الحروف.
        الرسائل الإنجليزية بالكامل لا إطار فيها فتبقى سياستها كما هي."""
        if not self._frame_on:
            return False
        frame = self._frames.analyze(cleaned)
        return frame.role == "request" and frame.strength >= 2

    @staticmethod
    def _covers_message(hits: List[Tuple[str, float, int]], text: str) -> bool:
        """هل كلمات المجاملة/الرد هي الرسالة نفسها، أم كلمة عابرة داخلها؟
        «تسلم الله يعطيك العافيه» نعم؛ «مافهمت ولا كلمه من الشرح» لا."""
        words = {i for w, _x, pos in hits
                 for i in range(text.count(" ", 0, pos), text.count(" ", 0, pos + len(w)) + 1)}
        return 2 * len(words) >= text.count(" ") + 1

    def _request_outside_topic(self, frame: Frame, masked: str, cleaned: str) -> bool:
        """v20.0.0: كلمة موضوع غير دراسي (سكن/حفله/سياره) لا تُسقط رسالة فيها طلب
        دراسي مكتمل، ما دامت الكلمة خارج الطلب نفسه: قبله، أو بعد اسمه الأكاديمي
        («بحث عن السيارات»). «ابي شقه قريبه من الجامعه» يبقى مرفوضاً: لا إطار فيه."""
        if frame.role not in ("", "request"):
            return False
        topics = [pos for _w, _x, pos in self._search_whole_word(self._ignore_strong_trie, masked)]
        named = frame.need or frame.own_task is not None or frame.role == "request"
        about = self._ABOUT_TOPIC_RE.search(masked) if named else None
        if about is not None and topics and min(topics) > about.start() and not (
            _NEG_PUNCT_BOUNDARY_RE.search(masked[about.start():max(topics)])
        ):
            return True   # «ابي بحث عن السيارات»: الكلمة موضوع البحث نفسه
        if frame.role != "request":
            # «احتاج دراسه جدوى لكوفي»: المطلوب نفسه دراسي والموضوع بعده
            return frame.need and bool(topics) and self._need_is_study(cleaned) and (
                self._frames.wanted(cleaned)[1] < min(topics))
        if frame.strength < 2 and not frame.study_need:
            return False
        objects = [
            p for w, _w, p in self._search_all_valid(self._context_trie, cleaned)
            if self._academic_weights.get(w, 0.0) >= self._IMPLIED_OBJECT_WEIGHT
        ]
        if not objects and not (frame.inherent and frame.strength >= 3):
            return False
        for pos in topics:
            if pos <= frame.pos:
                continue
            if not any(frame.pos <= p < pos for p in objects):
                return False
            if self._frames.needs_next(masked[:pos]):   # «… وابي سواق»: طلب آخر غير دراسي
                return False
        return True

    def _need_is_study(self, cleaned: str) -> bool:
        """هل رأس المطلوب نفسه دراسي أو محتمل الدراسة؟ «ابي ملخص …» نعم، «ابي فستان تخرج» لا."""
        head, pos, after = self._frames.wanted(cleaned)
        # «نشره عن السكري»: ما يُطلب «عن» موضوع محتوى مكتوب، ولو كان اسمه غير معروف
        return self._frames.may_be_study(head) or after == "عن" or any(
            p <= pos + 2 and pos < p + len(w) and _bare_noun(w) not in CAMPUS_LIFE
            for w, _w, p in self._search_all_valid(self._context_trie, cleaned))

    def _off_study(self, frame: Frame, cleaned: str, academic: List[Tuple[str, float, int]], helped: bool) -> bool:
        """المطلوب مسمّى وليس دراسياً: «ابغى قهوه»، «احد يعرف مشغل»، «ابي بشت تخرج»."""
        if frame.study or helped:
            return False
        if not self._frames.wanted(cleaned)[0]:       # «يا بنات وش تلبسون بالعزيمه»
            return not academic and not self._frames.names_nothing(cleaned)
        if self._need_is_study(cleaned):
            return False
        # الاسم الدراسي مناسبة أو وقت لمطلوب آخر: «فستان تخرج»، «قهوه قبل المحاضره»
        return all(_bare_noun(w) in CAMPUS_LIFE or self._TIME_OF_RE.search(cleaned[:p]) for w, _w, p in academic)

    async def analyze(self, text: str) -> Dict[str, Any]:
        start = time.perf_counter()
        original_text = text

        try:
            if not isinstance(text, str):
                return self._result("ignore", 0.0, ["invalid_input"], original_text=original_text)
            try:
                from unified_alerts.filter_policy import FilterPolicy as _FP
                _v = _FP.check(text)
                if not _v.ok:
                    return self._result(
                        "ignore", 0.0, [_v.reason], original_text=original_text)
                validated = _v.stripped_text
            except Exception:
                if len(text) > CFG.MAX_MESSAGE_LENGTH:
                    return self._result("ignore", 0.0, ["too_long"], original_text=original_text)
                validated = text.strip()
                if len(validated) < self.FILTER_MIN_MESSAGE_CHARS:
                    return self._result("ignore", 0.0, ["too_short"], original_text=original_text)

            cleaned, original = self._clean(validated)
            cache_key = hashlib.blake2b(cleaned.encode(), digest_size=16).hexdigest()[:32]

            if CFG.PREFILTER_ENABLED:
                ok, reason, metadata = await Prefilter.check(
                    cleaned, _cfg("PREFILTER_MIN_WORDS", 1), CFG.PREFILTER_MAX_EMOJIS,
                    emoji_exempt=getattr(self, "_neutral_emoji", set()),
                )
                if not ok:
                    async with self._stats_lock:
                        self._stats["prefilter_rejected"] += 1
                    return self._result("ignore", 0.0, [reason], original_text=original_text)

            async with self._cache_lock:
                cached_result = self._text_cache.get(cache_key)
            if cached_result is not None:
                async with self._stats_lock:
                    self._stats["cache_hits"] += 1
                # v14.5.1: deepcopy — dict(...) نسخة سطحية تُشارك reasons
                # وkey_phrases وscore_details مع الكاش (تعديل مستهلك خارجي
                # كان سيُسمّم كل ردود لاحقة لنفس النص).
                result = copy.deepcopy(cached_result)
                result["analysis_time_ms"] = round((time.perf_counter() - start) * 1000, 2)
                return result

            if await self._bloom.contains(cache_key):
                async with self._stats_lock:
                    self._stats["bloom_hits"] += 1

            await self._bloom.add(cache_key)

            async with self._stats_lock:
                self._stats["processed"] += 1

            is_arabic, arabic_ratio = self._is_arabic(cleaned)
            if CFG.LANGUAGE_FILTER and not is_arabic and not self._asks_in_arabic(cleaned):
                return self._result("ignore", 0.0, ["non_arabic"], original_text=original_text)

            spam_score = await self._spam_score(cleaned)
            if spam_score > CFG.SPAM_SCORE_THRESHOLD:
                async with self._stats_lock:
                    self._stats["spam"] += 1
                return self._result("ignore", 0.0, ["spam_detected"], original_text=original_text)

            _t_pre = time.perf_counter()
            _lp.rec("an_text_ms", (_t_pre - start) * 1000.0)
            loop = asyncio.get_running_loop()
            _t_hop0 = time.perf_counter()
            if _hp.cp_v2():
                # v19.6.0: النواة مباشرة على الحلقة — GIL يمنع أي توازٍ فعلي،
                # والقفزة للخيط كانت تكلفة صرفة (p50 0.18ms، p99 0.56ms) مع
                # تبديل سياق إضافي على 0.15 vCPU. النواة p99≈1.6ms محلياً.
                core_result, _core_ms, _det_ms = self._analyze_core_timed(
                    cleaned, original, original_text, is_arabic, arabic_ratio, start)
            else:
                core_result, _core_ms, _det_ms = await loop.run_in_executor(
                    self._filter_executor,
                    self._analyze_core_timed,
                    cleaned,
                    original,
                    original_text,
                    is_arabic,
                    arabic_ratio,
                    start,
                )
            _hop_ms = (time.perf_counter() - _t_hop0) * 1000.0
            _lp.rec("an_core_ms", _core_ms)
            _lp.rec("an_detect_ms", _det_ms)
            _lp.rec("an_decide_ms", max(0.0, _core_ms - _det_ms))
            _lp.rec("an_exec_hop_ms", max(0.0, _hop_ms - _core_ms))
            result_dict, stats_to_inc, elapsed_ms, anomaly_value = core_result

            if anomaly_value is not None:
                anomaly_report = await self._metrics.record(anomaly_value)
                if anomaly_report and anomaly_report.is_anomaly:
                    result_dict["anomaly"] = True
                    logger.warning(
                        "analyze_latency_anomaly | value_ms={} mean_ms={} z={} n={}",
                        anomaly_report.value, round(anomaly_report.mean, 2),
                        round(anomaly_report.z_score, 2), anomaly_report.sample_size,
                    )
                    stats_to_inc["anomalies_detected"] = stats_to_inc.get("anomalies_detected", 0) + 1

            if elapsed_ms is not None:
                result_dict["analysis_time_ms"] = elapsed_ms

            async with self._stats_lock:
                for k, v in stats_to_inc.items():
                    self._stats[k] = self._stats.get(k, 0) + v
                if elapsed_ms is not None:
                    self._stats["fast_path"] += 1
                    self._stats["total_time_ms"] += elapsed_ms
                    self._stats["avg_time_ms"] = self._stats["total_time_ms"] / max(self._stats["processed"], 1)
                    self._stats["max_time_ms"] = max(self._stats["max_time_ms"], elapsed_ms)
                    self._stats["min_time_ms"] = min(self._stats["min_time_ms"], elapsed_ms)

            if elapsed_ms is not None:
                async with self._cache_lock:
                    self._text_cache[cache_key] = result_dict

            _lp.rec("an_total_ms", (time.perf_counter() - start) * 1000.0)
            return result_dict

        except Exception as e:
            logger.exception("Filter.analyze error")
            return self._result("ignore", 0.0, [f"internal_error: {str(e)[:50]}"], original_text=original_text)

    def _mark_rejected(
        self, stats_inc: Dict[str, int], decision: str = "ignore"
    ) -> Dict[str, int]:
        """v14.5.1: كل مسار خروج مبكر يجب أن يعدّ rejected/ignored
        (أو review). قبل التصحيح كان processed ينمو لكل رسالة لكن
        rejected/ignored لا تنمو لأي رسالة سلكت Early Exit."""
        stats_inc["rejected"] = stats_inc.get("rejected", 0) + 1
        if decision == "review":
            stats_inc["review"] = stats_inc.get("review", 0) + 1
        else:
            stats_inc["ignored"] = stats_inc.get("ignored", 0) + 1
        return stats_inc

    def _analyze_core_timed(self, *args: Any) -> Tuple[Any, float, float]:
        """v19.6.0: النواة نفسها حرفياً + زمنها وزمن الاكتشاف داخلها (ms)."""
        _lp.detect_begin()
        _t0 = time.perf_counter()
        try:
            res = self._analyze_core_sync(*args)
        finally:
            _core_ms = (time.perf_counter() - _t0) * 1000.0
            _det_ms = _lp.detect_end()
        return res, _core_ms, _det_ms

    def _analyze_core_sync(
        self,
        cleaned: str,
        original: str,
        original_text: str,
        is_arabic: bool,
        arabic_ratio: float,
        start: float,
    ) -> Tuple[Dict[str, Any], Dict[str, int], Optional[float], Optional[float]]:

        # v14.5.1: انتظار انتهاء أي reload جارٍ (نادر) قبل قراءة
        # tries/weights — نمنع "torn read" على التحليل الواحد.
        self._reload_event.wait(timeout=5.0)

        if self._search_first_valid(self._spam_trie, cleaned):
            return (
                self._convert_result(
                    self._result("ignore", 0.0, ["spam_pattern"], original_text=original_text),
                    is_arabic, arabic_ratio, 0.0, start,
                ),
                self._mark_rejected({"spam": 1}),
                None, None,
            )

        # v20.0.0: دور الرسالة (طلب/عرض/فعل ذاتي/استعلام) من تصريف الأفعال والضمائر
        frame = self._frames.analyze(cleaned) if self._frame_on else _NO_FRAME
        asks = frame.role == "request"

        _ign_text = self._mask_ignore_exceptions(cleaned)
        if (
            self._search_whole_word(self._ignore_strong_trie, _ign_text)
            and not self._request_outside_topic(frame, _ign_text, cleaned)
        ):
            return (
                self._convert_result(
                    self._result("ignore", 0.0, ["ignore_pattern"], original_text=original_text),
                    is_arabic, arabic_ratio, 0.0, start,
                ),
                self._mark_rejected({}),
                None, None,
            )

        if self._search_first_valid(self._ad_blocker_trie, cleaned):
            return (
                self._convert_result(
                    self._result("ignore", 0.0, ["ad_blocker"], original_text=original_text),
                    is_arabic, arabic_ratio, 0.0, start,
                ),
                self._mark_rejected({}),
                None, None,
            )

        if frame.role == "offer" and frame.strength >= 2:
            # «تبون احد يحل لكم؟» / «احل لك»: الشكل طلب والمستفيد هو القارئ ⇒ إعلان
            return (
                self._convert_result(
                    self._result("ignore", 0.0, [f"commercial_offer: {frame.tags[0]}"],
                                 original_text=original_text),
                    is_arabic, arabic_ratio, 1.0, start,
                ),
                self._mark_rejected({}),
                None, None,
            )

        intent_match = self._search_best(self._request_trie, cleaned, self._intent_weight_of)
        fuzzy_used = False
        stats_inc: Dict[str, int] = {}
        if intent_match is None:
            fuzzy = self._fuzzy_intent_fallback(cleaned)
            if fuzzy is not None:
                intent_match = fuzzy
                fuzzy_used = True
                stats_inc["fuzzy_path"] = 1

        indirect_match = self._search_first_valid(self._indirect_trie, cleaned)
        implicit_match = self._search_first_valid(self._implicit_trie, cleaned)

        intent_word = intent_match[0] if intent_match else None
        intent_pos = intent_match[2] if intent_match else None
        intent_weight = (
            self._adaptive_intent.get(intent_word, 0.7) if intent_word and not fuzzy_used
            else (intent_match[1] if fuzzy_used and intent_match else 0.0)
        )

        is_implicit = implicit_match is not None
        if is_implicit and not intent_word:
            intent_weight = 0.7
            intent_pos = implicit_match[2]

        # ── Early exit ───────────────────────────────────────────────
        keyword = intent_word or (
            indirect_match[0] if indirect_match else None
        ) or (
            implicit_match[0] if implicit_match else None
        )
        own_task = frame.own_task
        if own_task is not None and not keyword:
            keyword, intent_pos, is_implicit, intent_weight = frame.trigger, frame.pos, True, 0.7
        if asks and not keyword and self._frame_has_object(frame, cleaned):
            # عبارة طلب كاملة البنية لا تغطيها قوائم العبارات: «اللي يعرف يسوي
            # بوربوينت يكلمني»، «رشحوا لي مدرسه»، «كم سعر حل واجب»
            keyword = frame.trigger
            intent_pos = frame.pos
            is_implicit = True
            # الدليل الناقص (strength 1) وزنه خفيف: يُدخل الرسالة للتقييم والموضوع يحسم
            intent_weight = self._FRAME_INTENT_WEIGHT[frame.strength]
        if keyword and frame.role in ("self", "info", "chatter") and frame.strength >= 2:
            # «ابي اشتري جوال» / «احد يعرف متى الاختبار»: كلمة طلب بلا طلب خدمة
            return (
                self._convert_result(
                    self._result("ignore", 0.0, [f"non_request: {frame.tags[0]}"],
                                 original_text=original_text),
                    is_arabic, arabic_ratio, 0.0, start,
                ),
                self._mark_rejected(stats_inc),
                None, None,
            )
        help_anchored = False
        if not keyword:
            result = FilterResult()
            result.original_text = original
            _chat = self._search_whole_word(self._ignore_trie, _ign_text)
            if _chat and (not self._frame_on or self._covers_message(_chat, _ign_text)):
                result.valid = False
                result.reason = "ignore_pattern"
                return (
                    self._convert_result(result, is_arabic, arabic_ratio, 0.0, start),
                    self._mark_rejected(stats_inc),
                    None, None,
                )
            help_anchor = self._search_first_valid(self._help_anchor_trie, cleaned)
            if help_anchor is not None:
                keyword = help_anchor[0]
                intent_pos = help_anchor[2]
                intent_weight = _cfg("HELP_ANCHOR_INTENT_WEIGHT", 0.65)
                is_implicit = True
                help_anchored = True
            else:
                # ═══ v14.9.0 (F-04): rescue of short indirect requests ═══
                # Messages like "can anyone help me with the solution" die at no_keyword
                # before reaching any review floor — the rescue here: request marker +
                # help verb + 3-6 words + no commercial offer → review (0.42).
                _tokens = cleaned.split()
                _tok_forms = set(_tokens)
                _tok_forms |= {self._strip_conj_token(t) for t in _tokens}
                if (
                    3 <= len(_tokens) <= 6
                    and (_tok_forms & set(self._REQUEST_MARKERS))
                    and (_tok_forms & set(self._HELP_VERB_TOKENS))
                    and self.commercial_offer_score(cleaned) == 0
                ):
                    # v14.9.0: بلا _convert_result — هو يجبر decision على
                    # ignore/accept فقط (عقد المسارات المبكرة binary)، والمراجعة
                    # تحتاج decision="review" مع valid=False كالمسار الكامل.
                    _res = self._result(
                        "review", 0.42, ["f04: short_request_floor"],
                        original_text=original_text,
                    )
                    _res["language"] = "ar" if is_arabic else "unknown"
                    _res["lang_conf"] = arabic_ratio
                    _res["spam_score"] = 0.0
                    _res["analysis_time_ms"] = round(
                        (time.perf_counter() - start) * 1000, 2
                    )
                    return (
                        _res,
                        self._mark_rejected(stats_inc, "review"),
                        None, None,
                    )
                result.valid = False
                result.reason = "no_keyword"
                return (
                    self._convert_result(result, is_arabic, arabic_ratio, 0.0, start),
                    self._mark_rejected(stats_inc),
                    None, None,
                )

        # ── مسار كامل ────────────────────────────────────────────────
        urgency_match = next(iter(self._search_whole_word(self._urgency_trie, cleaned)), None)
        boost_match = self._search_first_valid(self._boost_trie, cleaned)
        help_match = self._search_first_valid(self._help_trie, cleaned)

        urgency_marker = urgency_match[0] if urgency_match else None
        urgent = urgency_match is not None

        academic_match, context_matches = self._search_best_context(cleaned, intent_pos)
        academic_word = academic_match[0] if academic_match else None
        academic_pos = academic_match[2] if academic_match else None
        academic_weight = self._adaptive_academic.get(academic_word, 0.7) if academic_word else 0.0

        if self._frame_on and academic_word and self._is_place(cleaned, academic_word, academic_pos):
            academic_weight *= self._LOCATIVE_FACTOR

        is_negated, neg_score, neg_reasons = self._detect_negation(cleaned, intent_pos)
        # «لقيت مدرس للفيزياء بس ابي مدرس كيمياء»: طلب جديد مكتمل في بند لاحق
        new_request = asks and frame.strength >= 2 and frame.survives_negation and frame.later_clause
        if is_negated and new_request and neg_reasons[0].startswith("resolution_phrase_with_new_request"):
            neg_score = 0.0
        if is_negated and asks and (frame.stuck or frame.strength >= 2 and frame.survives_negation) and not (
            neg_reasons[0].startswith(("resolution_phrase", "post_clause_with_new_request"))
        ):
            # «ما ابي مكاتب، ابي طالبه تشرح لي»: النفي يخص الحاجة الأولى لا الطلب
            neg_reasons = [f"negation_scoped: {neg_reasons[0]}"]
            if neg_score > 0.7:
                intent_pos = frame.pos
            is_negated, neg_score = False, 0.0
        if is_negated and neg_score > 0.7:
            return (
                self._convert_result(
                    self._result("ignore", 1.0 - neg_score, neg_reasons, original_text=original_text),
                    is_arabic, arabic_ratio, 0.0, start,
                ),
                self._mark_rejected(stats_inc),
                None, None,
            )

        # v14.9.0 (F-01): تُحسب مرة واحدة وتُمرَّر لكل نقاط الدمج
        offer_score = self.commercial_offer_score(cleaned)
        if offer_score == 1 and asks and frame.strength >= 2:
            # كلمة تواصل/سعر واحدة داخل طلب مكتمل («اللي يقدر يحل يجي خاص») هي
            # وسيلة رد الطالب؛ العرض يظهر في الفاعل والمستفيد وقد خلا منهما الإطار
            offer_score = 0
        ad_score, ad_reasons = self._detect_advertisement(cleaned, offer_score=offer_score)
        # «ابي مدرس بسعر مناسب» / «ابغى بحث بسعر رمزي»: ميزانية الطالب لا سعر معلن
        budget = asks and frame.strength >= 2 and all(
            r.startswith(("medium_ad_signal", "cta_signal")) or
            (frame.need and r.startswith(("hard_ad_signal: بسعر", "hard_ad_signal: سعر"))) or
            # «ابغى بحث جاهز»: العبارة نفسها مفعول الحاجة
            (frame.tags[0] == "need_work" and r.startswith(f"hard_ad_signal: {frame.trigger}"))
            for r in ad_reasons
        )
        if budget and ad_score <= 0.6:
            ad_score = 0.0
        if ad_score > 0.6:
            return (
                self._convert_result(
                    self._result("ignore", 1.0 - ad_score, ad_reasons, original_text=original_text),
                    is_arabic, arabic_ratio, ad_score, start,
                ),
                self._mark_rejected(stats_inc),
                None, None,
            )

        result = FilterResult()
        result.original_text = original

        if self._is_blocked(cleaned, result, ad_score) and not budget:
            return (
                self._convert_result(result, is_arabic, arabic_ratio, ad_score, start),
                self._mark_rejected(stats_inc),
                None, None,
            )

        intent_end = (intent_pos or 0) + len(keyword or "")
        implied_object = False
        if asks and not academic_word and (
            frame.names_provider or frame.study or frame.explicit
            or (frame.inherent and frame.strength >= 3)
        ):
            # «احد يشرح لي؟» / «ابي معلمه لولدي»: الإطار نفسه يحمل الموضوع
            academic_weight = self._IMPLIED_OBJECT_WEIGHT
            implied_object = True
        if asks and frame.strength >= 2:
            # الإطار المكتمل (منفّذ + فعل خدمة + مستفيد) دليل نية أقوى من كلمة مفردة،
            # والقرب يُقاس من نهاية الإطار لا من أول كلمة نية في الرسالة
            intent_weight = max(intent_weight, self._FRAME_INTENT_WEIGHT[frame.strength])
            if intent_pos is None or frame.pos >= intent_pos:
                intent_end = max(intent_end, frame.end)

        score = CFG.SCORE_DIRECT_MATCH if intent_word else 0
        context_boost = min(len(context_matches) * 5, CFG.SCORE_CONTEXT_MAX)
        score += context_boost

        if urgent:
            score += CFG.SCORE_URGENCY

        if (indirect_match or is_implicit) and not intent_word:
            score += CFG.SCORE_INDIRECT
            result.indirect = True

        result.valid = score >= CFG.SCORE_MIN_VALID
        result.keyword = keyword
        result.score = score
        result.context_boost = context_boost
        result.urgent = urgent
        result.fuzzy_matched = fuzzy_used
        result.reason = (
            "keyword_found" if intent_word
            else ("indirect_request" if indirect_match
                  else ("implicit_request" if is_implicit else "no_keyword"))
        )
        result.context_type = (
            "academic_request" if context_matches
            else ("urgent_request" if urgent else "direct_request")
        )
        result.context_confidence = 0.90 if context_matches else (0.85 if urgent else 0.75)

        legacy_confidence = score / 100.0
        weighted_confidence: Optional[float] = None
        distance_score = 0.0
        grammar_score = 0.0
        if CFG.DISTANCE_SCORING_ENABLED:
            grammar_match = (
                self._search_first_valid(self._subject_markers_trie, cleaned)
                or self._search_first_valid(self._action_verbs_trie, cleaned)
                or help_match
            )
            grammar_score = 1.0 if grammar_match or (asks and frame.strength >= 2) else 0.0
            if intent_pos is not None and academic_pos is not None:
                distance_score = self._object_distance(
                    cleaned, intent_pos, intent_end, academic_pos, len(academic_word))
            elif implied_object:
                distance_score = 1.0
            elif intent_word:
                distance_score = 0.5
            weighted_confidence = self._weighted_confidence(
                intent_weight, academic_weight, grammar_score, distance_score,
                urgent, len(context_matches),
            )

        if weighted_confidence is not None and not intent_word and is_implicit:
            result.confidence = weighted_confidence
        else:
            result.confidence = (
                (legacy_confidence + weighted_confidence) / 2.0
                if weighted_confidence is not None else legacy_confidence
            )

        result.intent_verb = intent_word
        result.academic_object = academic_word
        result.urgency_marker = urgency_marker
        result.negation_detected = is_negated
        result.advert_score = ad_score
        result.reasons = []
        key_phrases: List[str] = []
        if intent_word:
            result.reasons.append(f"intent_verb: {intent_word}")
            key_phrases.append(intent_word)
        if academic_word:
            result.reasons.append(f"academic_object: {academic_word}")
            key_phrases.append(academic_word)
        if urgency_marker:
            result.reasons.append(f"urgency: {urgency_marker}")
        if is_implicit:
            result.reasons.append("implicit_request")
        if help_anchored:
            result.reasons.append("help_anchor")
        if help_match:
            result.reasons.append(f"help_expression: {help_match[0]}")
        if is_negated:
            result.reasons.extend(neg_reasons)
        if ad_score > 0.3:
            result.reasons.extend(ad_reasons)
        if boost_match:
            result.reasons.append(f"template_boost: {boost_match[0]}")
            key_phrases.append(boost_match[0])
        result.key_phrases = key_phrases

        token_count = len(cleaned.split())
        length_modifier = self._get_length_modifier(token_count)
        if academic_word:
            relief = max(0.0, min(1.0, (academic_weight - 0.5) / 0.5))
            length_modifier = length_modifier + (1.0 - length_modifier) * relief
        if asks and frame.strength >= 2 and (academic_word or implied_object):
            # خصم القِصر سببه غموض الرسالة؛ إطار مكتمل بموضوع معروف أزال الغموض.
            # «ابي احد يساعدني» بلا موضوع يبقى مخصوماً (مراجعة).
            length_modifier = 1.0
        result.confidence *= length_modifier

        if is_negated:
            result.confidence *= (1 - neg_score * 0.7)
        result.confidence *= (1 - ad_score * 1.1)

        boost = 0.0
        # v14.9.0 (F-01): أي عرض تجاري (حتى offer=1) يلغي الـboost
        _ad_evidence = offer_score > 0 or ad_score >= 0.2 or any(
            r.startswith(("commercial_prefix", "provider_detected",
                          "weak_provider_multiple"))
            for r in ad_reasons
        )
        if boost_match and not _ad_evidence:
            specific = (
                self._academic_weights.get(academic_word, 0.0) >= 0.75
                if academic_word else False
            )
            boost = 0.25 if specific else 0.10
            result.confidence += boost

        result.confidence = max(0.0, min(1.0, result.confidence))

        result.score_details = {
            "legacy_score": round(legacy_confidence, 4),
            "weighted_score": round(weighted_confidence, 4) if weighted_confidence is not None else 0.0,
            "intent_weight": round(intent_weight, 4),
            "academic_weight": round(academic_weight, 4),
            "grammar_score": round(grammar_score, 4),
            "distance_score": round(distance_score, 4),
            "length_modifier": round(length_modifier, 4),
            "boost": round(boost, 3),
            "negation_score": round(neg_score, 3),
            "ad_score": round(ad_score, 3),
            "offer_score": offer_score,  # v14.9.0 (F-01)
        }

        if result.confidence >= CFG.CONFIDENCE_ACCEPT_THRESHOLD:
            result.decision = "accept"
        elif result.confidence >= CFG.CONFIDENCE_REVIEW_THRESHOLD:
            result.decision = "review"
        else:
            result.decision = "ignore"

        if (
            result.decision != "accept"
            and not academic_word
            and (
                token_count <= 2
                or (token_count == 3 and (help_match is not None or help_anchored))
                or (intent_word is None and is_implicit and token_count <= 4)
            )
        ):
            result.confidence = max(result.confidence, _cfg("CONFIDENCE_REVIEW_THRESHOLD", 0.40) + 0.05)
            result.decision = "review"
        # ═══ v14.9.0 (F-04): أرضية مراجعة للطلبات غير المباشرة القصيرة ═══
        # «احد يقدر يساعدني بالحل» (4 كلمات) كان يسقط في ignore — الآن:
        # علامة طلب + فعل مساعدة + 3-6 كلمات + لا عرض تجاري → review (0.42).
        if (
            offer_score == 0
            and result.decision != "accept"
            and 3 <= token_count <= 6
            and (
                implicit_match is not None
                or indirect_match is not None
                or any(_mk in cleaned.split() for _mk in self._REQUEST_MARKERS)
            )
            and (
                help_match is not None
                or any(_hv in cleaned.split() for _hv in self._HELP_VERB_TOKENS)
            )
        ):
            result.confidence = max(result.confidence, 0.42)
            result.decision = "review"
            result.reasons.append("f04: short_request_floor")
        if result.decision == "ignore" and asks and frame.stuck and offer_score == 0 and (
            academic_word or frame.study
        ):
            # «مو قادر استوعب درس الكسور»: عجز دراسي صريح لا يُهمل، ولا يكفي وحده للقبول
            result.confidence = max(result.confidence, 0.42)
            result.decision = "review"
            result.reasons.append("stuck_review_floor")
        clean_need = offer_score == 0 and ad_score == 0.0 and not is_negated
        if (
            result.decision != "accept" and asks and frame.study_need and clean_need
            and (frame.study or academic_word
                 and _bare_noun(academic_word) not in CAMPUS_LIFE | CAMPUS_PEOPLE)
        ):
            # «ما فهمت محاضره اليوم» / «مساعده في الاحصاء»: صياغة ناقصة لحاجة دراسية
            # معروفة الموضوع. تصل للأعضاء؛ وبلا موضوع تبقى في المراجعة
            result.confidence = max(result.confidence, CFG.CONFIDENCE_ACCEPT_THRESHOLD)
            result.decision = "accept"
            result.reasons.append("study_need")
        elif (
            result.decision == "accept"
            and academic_word in getattr(self, "_expert_words", set())
            and not (self._academic_weights.get(academic_word, 0.0) >= 0.75)
            and not (asks and frame.serves)   # «نبي احد يشرح لنا المحاضره» خدمة لا بحث عن شخص
        ):
            result.decision = "review"
            result.reasons.append("capped: expert_only_context")
        if result.decision == "accept" and not new_request and any(
            r.startswith(("resolution_phrase_with_new_request", "post_clause_with_new_request"))
            for r in result.reasons
        ):
            result.decision = "review"
            result.reasons.append("capped: resolution_with_new_request")

        if frame.role in self._NON_REQUEST_ROLES and not (
            frame.role == "other" and frame.strength < 2 and academic_word
        ):
            # دليل غير قاطع على أنها ليست طلباً ⇒ تخفيض درجة واحدة لا حذف
            if result.decision != "ignore":
                result.decision = "review" if result.decision == "accept" else "ignore"
                result.reasons.append(f"capped: non_request_{frame.role}")
        elif CFG.CLAUSE_RESCORE_ENABLED and result.decision != "accept":
            _up = self._clause_rescore(cleaned)
            if _up is not None:
                up_conf, up_reasons = _up
                if up_conf > result.confidence:
                    result.confidence = min(1.0, up_conf)
                    result.decision = "accept"
                    result.reasons.extend(up_reasons)
                    result.score_details["clause_rescore"] = round(up_conf, 4)
                    if not new_request and any(
                        r.startswith((
                            "resolution_phrase_with_new_request",
                            "post_clause_with_new_request",
                        ))
                        for r in result.reasons
                    ):
                        result.decision = "review"
                        result.reasons.append(
                            "capped: rescore_respects_resolution_ceiling"
                        )

        if own_task is not None and clean_need and all(is_subject(w) or self._study_term(w) for w in own_task):
            # «عندي كويز بكره» / «عندي فاينال فيزياء»: مهمة قائمة بلا كلام آخر
            result.confidence = max(result.confidence, CFG.CONFIDENCE_ACCEPT_THRESHOLD)
            result.decision = "accept"
            result.reasons.append("own_task")
        elif (
            result.decision == "accept" and self._frame_on and not asks and not help_match
            and (own_task is not None or not intent_word and implicit_match is not None
                 and implicit_match[0].startswith("عندي"))
        ):
            # «عندي مشروع مع قروب ثاني»: في الرسالة كلام آخر قد يعني أنها ليست طلباً
            result.decision = "review"
            result.reasons.append("capped: possession_only")
        elif (
            result.decision != "ignore" and self._frame_on and own_task is None
            and (not asks or frame.tags[0] == "agent_skilled" and not frame.need)
            and self._off_study(frame, cleaned, context_matches, help_match is not None)
        ):
            result.decision = "ignore"
            result.reasons.append("non_study_object")

        # ═══ v14.9.0 (F-01): القاعدة الصارمة — عرض تجاري صريح يتجاوز الثقة ═══
        # تُطبّق بعد كل مسارات الرفع (review floor + clause_rescore) حتى لا
        # يعيد أي مسار رفع decision=accept لرسالة عرض تجاري (offer>=2).
        if offer_score >= 2 and result.decision != "ignore":
            result.decision = "ignore"
            result.reasons.append("capped: commercial_offer")
            result.score_details["commercial_offer_override"] = True

        result.valid = (result.decision == "accept")

        # v14.5.1: ضبط الحقول التي كانت تفقد قيمتها في المسار الناجح.
        result.language = "ar" if is_arabic else "unknown"
        result.lang_conf = arabic_ratio
        result.match_score = result.confidence

        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        result.analysis_time_ms = elapsed_ms

        if result.valid:
            stats_inc["valid"] = stats_inc.get("valid", 0) + 1
            stats_inc["accepted"] = stats_inc.get("accepted", 0) + 1
        else:
            self._mark_rejected(stats_inc, result.decision)

        result_dict = result.to_dict()
        result_dict["valid"] = result.valid
        if result.valid and asks and frame.seeks_agent and (academic_word or implied_object) and (
            offer_score == 0 and ad_score == 0.0 and not is_negated
        ):
            # منفّذ مطلوب + مهمة دراسية + لا أثر لمقدّم خدمة. «من يعرف شخص» أو
            # «عندي بحث» وحدها لا تكفي. وسم وعدّاد فقط: لا يرفع قراراً ولا يتخطى فحصاً.
            result_dict["request_class"] = self.CRITICAL_CLASS
            stats_inc[self.CRITICAL_CLASS] = 1
        return result_dict, stats_inc, elapsed_ms, elapsed_ms

    # ── v10.0 Precision: clause re-scoring ────────────────────────────────
    def _clause_rescore(
        self, cleaned: str
    ) -> Optional[Tuple[float, List[str]]]:
        try:
            from clauses import split_clauses

            parts = split_clauses(cleaned)
            if len(parts) <= 1:
                return None

            accept_th = _cfg("CONFIDENCE_ACCEPT_THRESHOLD", 0.65)
            best_conf = 0.0
            best_reasons: List[str] = []

            for clause in parts:
                try:
                    if not clause or len(clause) < 4:
                        continue
                    _ign_clause = self._mask_ignore_exceptions(clause)
                    if (
                        self._search_whole_word(self._ignore_strong_trie, _ign_clause)
                        or self._search_first_valid(self._spam_trie, clause)
                        or self._search_whole_word(self._ignore_trie, _ign_clause)
                    ):
                        continue

                    c_match = self._search_best(self._request_trie, clause, self._intent_weight_of)
                    if c_match is None:
                        c_match = self._fuzzy_intent_fallback(clause)
                    if c_match is None:
                        continue

                    c_intent_word = c_match[0]
                    c_intent_pos = c_match[2]
                    c_intent_weight = (
                        self._adaptive_intent.get(c_intent_word, c_match[1])
                        if not c_match[1] or c_match[1] <= 1.0
                        else c_match[1]
                    )

                    c_neg, c_neg_score, _ = self._detect_negation(clause, c_intent_pos)
                    if c_neg and c_neg_score > 0.5:
                        continue

                    c_ad, _ = self._detect_advertisement(clause)
                    if c_ad > 0.5:
                        continue

                    c_academic, c_ctx = self._search_best_context(clause, c_intent_pos)
                    c_acad_word = c_academic[0] if c_academic else None
                    c_acad_weight = (
                        self._adaptive_academic.get(c_acad_word, 0.7)
                        if c_acad_word else 0.0
                    )

                    if (
                        c_acad_word in getattr(self, "_expert_words", set())
                        and not (self._academic_weights.get(c_acad_word, 0.0) >= 0.75)
                    ):
                        continue

                    c_grammar = 1.0 if (
                        self._search_first_valid(self._subject_markers_trie, clause)
                        or self._search_first_valid(self._action_verbs_trie, clause)
                    ) else 0.0

                    if c_intent_pos is not None and c_academic is not None:
                        c_distance = self._object_distance(
                            clause, c_intent_pos, c_intent_pos + len(c_intent_word),
                            c_academic[2], len(c_acad_word),
                        )
                    else:
                        c_distance = 0.5

                    c_urgent = bool(self._search_whole_word(self._urgency_trie, clause))
                    conf = self._weighted_confidence(
                        c_intent_weight, c_acad_weight, c_grammar, c_distance,
                        c_urgent, len(c_ctx),
                    )

                    c_tokens = len(clause.split())
                    c_len_mod = self._get_length_modifier(c_tokens)
                    if c_acad_word:
                        relief = max(0.0, min(1.0, (c_acad_weight - 0.5) / 0.5))
                        c_len_mod = c_len_mod + (1.0 - c_len_mod) * relief
                    conf *= c_len_mod
                    conf *= 1.0 - c_ad * 0.9
                    conf = max(0.0, min(1.0, conf))

                    if c_tokens <= 2 and not c_acad_word:
                        continue

                    if conf >= accept_th and conf > best_conf:
                        best_conf = conf
                        best_reasons = [
                            f"clause_rescore: {clause[:40]}",
                            f"clause_intent: {c_intent_word}",
                        ]
                        if c_acad_word:
                            best_reasons.append(f"clause_object: {c_acad_word}")
                except Exception:
                    continue

            if best_conf > 0.0 and best_reasons:
                return best_conf, best_reasons
            return None
        except Exception:
            return None

    async def record_feedback(self, term: str, term_kind: str, was_correct: bool) -> float:
        if term_kind == "intent":
            weight = await self._adaptive_intent.record_feedback(term, was_correct)
        elif term_kind == "academic":
            weight = await self._adaptive_academic.record_feedback(term, was_correct)
        else:
            raise ValueError(f"Unknown term_kind: {term_kind!r} (expected 'intent' or 'academic')")
        async with self._cache_lock:
            self._text_cache.clear()
        async with self._stats_lock:
            self._stats["feedback_events"] += 1
        return weight

    def _is_blocked(self, text: str, result: FilterResult, ad_score: float = 0.0) -> bool:
        if getattr(CFG, "AD_DETECTION_ENABLED", True):
            if self._search_first_valid(self._ad_hard_trie, text):
                result.reason = "advertisement"
                return True
            if ad_score >= 0.3 and self._search_first_valid(self._education_trie, text):
                result.reason = "education_provider"
                return True
        return False

    def _convert_result(self, result, is_arabic: bool, arabic_ratio: float,
                        ad_score: float, start: float) -> Dict[str, Any]:
        # v14.5.4-fix: المسارات المبكرة (negation/spam_pattern/ignore_pattern)
        # تُرجع dict من _result() بينما المسار الكامل يمرر FilterResult.
        # الإسناد result.language على dict كان يرفع AttributeError فيسقط
        # تحليل الحدث بأكمله (Filter.analyze error) بلا تنبيه ولا ignore.
        lang = "ar" if is_arabic else "unknown"
        analysis_time = round((time.perf_counter() - start) * 1000, 2)
        if isinstance(result, dict):
            result["language"] = lang
            result["lang_conf"] = arabic_ratio
            result["spam_score"] = ad_score
            result["analysis_time_ms"] = analysis_time
            result["decision"] = "ignore" if not result.get("valid") else "accept"
            result["confidence"] = (int(result.get("score") or 0)) / 100.0
            return result
        result.language = lang
        result.lang_conf = arabic_ratio
        result.spam_score = ad_score
        result.analysis_time_ms = analysis_time
        result.decision = "ignore" if not result.valid else "accept"
        result.confidence = result.score / 100.0
        return result.to_dict()

    def _result(self, decision: str, confidence: float, reasons: List[str],
                original_text: str = "") -> Dict[str, Any]:
        return {
            "valid": decision == "accept",
            "reason": reasons[0] if reasons else decision,
            "keyword": None,
            "score": int(confidence * 100),
            "match_score": confidence,
            "spam_score": 0.0,
            "language": "unknown",
            "lang_conf": 0.0,
            "word_count": 0,
            "context_boost": 0,
            "indirect": False,
            "urgent": False,
            "context_type": "general",
            "context_confidence": confidence,
            "analysis_time_ms": 0.0,
            "decision": decision,
            "confidence": confidence,
            "reasons": reasons,
            "score_details": {},
            "intent_verb": None,
            "academic_object": None,
            "urgency_marker": None,
            "negation_detected": False,
            "advert_score": 0.0,
            "key_phrases": [],
            "fuzzy_matched": False,
            "anomaly": False,
            "original_text": original_text,
        }

    async def get_telemetry(self) -> Dict[str, Any]:
        async with self._stats_lock:
            stats = dict(self._stats)
            stats["uptime"] = int(time.time() - self._last_stats_reset)
            stats["cache_size"] = len(self._text_cache)
        stats["latency_percentiles"] = await self._metrics.snapshot()
        stats["adaptive_feedback_count"] = self._adaptive_intent.feedback_count + self._adaptive_academic.feedback_count
        return stats

    async def clear_cache(self) -> None:
        await self._bloom.clear()
        async with self._cache_lock:
            self._text_cache.clear()
        logger.info("Filter v14.5.1 caches cleared")

    def shutdown(self) -> None:
        self._regex_guard.shutdown()
        try:
            self._filter_executor.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass


class ModerationService:
    """Unified façade over EnhancedFilter (same as v14.5.0)."""

    def __init__(self, filter_: Optional[EnhancedFilter] = None,
                 timeout_s: float = 2.0, max_concurrency: int = 32) -> None:
        self.filter = filter_ or EnhancedFilter()
        self._timeout_s = timeout_s
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def analyze(self, text: str, timeout_s: Optional[float] = None) -> Dict[str, Any]:
        budget = timeout_s if timeout_s is not None else self._timeout_s
        try:
            return await asyncio.wait_for(self.filter.analyze(text), timeout=budget)
        except asyncio.TimeoutError:
            logger.warning("analyze_timeout | budget_s={} text_len={}", budget, len(text))
            return self.filter._result("ignore", 0.0, ["analysis_timeout"])  # noqa: SLF001
        except Exception:
            logger.exception("analyze_unexpected_error")
            return self.filter._result("ignore", 0.0, ["internal_error"])  # noqa: SLF001

    async def analyze_batch(self, texts: List[str], timeout_s: Optional[float] = None) -> List[Dict[str, Any]]:
        async def _guarded(t: str) -> Dict[str, Any]:
            async with self._semaphore:
                return await self.analyze(t, timeout_s=timeout_s)
        return await asyncio.gather(*(_guarded(t) for t in texts))

    async def get_telemetry(self) -> Dict[str, Any]:
        return await self.filter.get_telemetry()

    async def clear_cache(self) -> None:
        await self.filter.clear_cache()

    def reload_keywords(self, path: str = "keywords.json") -> None:
        self.filter.reload_keywords(path)

    async def record_feedback(self, term: str, term_kind: str, was_correct: bool) -> float:
        return await self.filter.record_feedback(term, term_kind, was_correct)

    def shutdown(self) -> None:
        self.filter.shutdown()


# v19.6.0: الأنماط الثابتة الخطية تُنفَّذ مباشرة (security.register_inline_safe)
try:
    from security import register_inline_safe as _reg_inline
    from config import PHONE_PATTERN as _P1, URL_PATTERN as _P2, EMOJI_PATTERN as _P3
    _reg_inline(_P1, _P2, _P3, EnhancedFilter._REPEAT_CHARS_PATTERN)
except Exception:  # pragma: no cover
    pass
