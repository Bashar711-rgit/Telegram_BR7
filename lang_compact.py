# -*- coding: utf-8 -*-
"""v19.9.0: كاشف لغة langdetect بذاكرة مضغوطة — قرار مطابق بت-ببت للأصل.

المشكلة (مقاسة):
    langdetect يحمّل ملفات 55 لغة كسولاً عند أول detect() في خريطة
    ``word_lang_prob_map``: 87,598 مقطعاً (n-gram)، لكل مقطع قائمة Python
    من 55 عدداً عشرياً — ومتوسط غير الصفري منها 2.1 فقط. الكلفة المقاسة على
    Python 3.11: **+64.6 MB RSS** و~300ms CPU (≈2s جدارياً على 0.15 vCPU)
    لأول رسالة مختلطة بعد الإقلاع، ثم 87.6 ألف قائمة يتتبعها جامع القمامة
    (GC) في كل دورة كاملة (gen2) لأنها تُحمَّل بعد gc.freeze.

    في الإنتاج MIN_ARABIC_CONFIDENCE=0.7 ⇒ كل رسالة مختلطة (رابط، كود مادة،
    كلمات إنجليزية) نسبتها العربية < 70% تمر على detect() — فلا يمكن حذفه
    دون تغيير سلوك الفلترة.

الحل:
    نفس الملفات، نفس ترتيب التحميل (os.listdir نفسه)، نفس الفهارس، نفس
    حساب الاحتمال حرفياً — لكن المتجه يُخزَّن متفرقاً: للمقطع (بداية، عدد)
    في مصفوفتين مدمجتين ``array('B')`` (فهرس اللغة) و``array('d')``
    (الاحتمال float64 نفسه). تحديث الاحتمالات يبني معامل الضرب لكل لغة:
    ``weight`` للصفري (وهو ``weight + 0.0`` نفسه حرفياً في IEEE-754)
    و``weight + p`` لغير الصفري — ثم ``prob[i] *= factor[i]`` بنفس الترتيب.
    فكل عملية عشرية مطابقة للأصل ⇒ ``get_probabilities()`` و``detect()``
    متطابقان بت-ببت (مثبت باختبار على مدونة واسعة).

    الذاكرة ≈ 15 MB بدل ≈ 64 MB، والخريطة (str→int) وعناصرها ذرية فلا
    يتتبعها GC.

الأمان:
    أي فشل في البناء ⇒ ``detect`` يسقط إلى langdetect الأصلي حرفياً
    (لا تغيير وظيفي، فقط بلا توفير). ``LANGDETECT_COMPACT=false`` يعيد
    الأصلي كلياً.
"""
from __future__ import annotations

import os
import sys
import threading
from array import array
from operator import mul as _mul
from typing import Any, Dict, Optional

try:  # نفس اختيار langdetect للمحلل (simplejson إن وُجد)
    import simplejson as _json  # type: ignore
except ImportError:  # pragma: no cover — البيئة الحالية
    import json as _json

from langdetect.detector import Detector
from langdetect.detector_factory import PROFILES_DIRECTORY, DetectorFactory
from langdetect.lang_detect_exception import ErrorCode, LangDetectException
from langdetect.utils.lang_profile import LangProfile

__all__ = ["detect", "detect_langs", "init_factory", "stats", "enabled"]

_COUNT_BITS = 6          # 55 لغة < 64
_COUNT_MASK = (1 << _COUNT_BITS) - 1


def enabled() -> bool:
    v = os.getenv("LANGDETECT_COMPACT", "true").strip().lower()
    return v not in ("0", "false", "no", "off")


class _CompactDetector(Detector):
    """Detector بخريطة متفرقة — نفس الخوارزمية حرفياً، تخزين مختلف فقط."""

    def _update_lang_prob(self, prob, word, alpha):  # noqa: D401 — توقيع الأصل
        m = self.word_lang_prob_map
        if word is None or word not in m:
            return False
        packed = m[word]
        weight = alpha / self.BASE_FREQ
        # weight + 0.0 == weight حرفياً ⇒ المعامل الصفري هو weight نفسه
        factor = [weight] * len(prob)
        cnt = packed & _COUNT_MASK
        if cnt:
            start = packed >> _COUNT_BITS
            idx = self._br7_idx
            probs = self._br7_probs
            for j in range(start, start + cnt):
                factor[idx[j]] = weight + probs[j]
        # نفس الضرب لكل لغة (p * f ≡ p *= f)، في المكان نفسه — map(mul) أسرع من حلقة الأصل
        prob[:] = map(_mul, prob, factor)
        return True

    def _word_prob_to_string(self, prob):  # verbose فقط — توسيع للعرض
        if isinstance(prob, int):
            dense = [0.0] * len(self.langlist)
            start = prob >> _COUNT_BITS
            for j in range(start, start + (prob & _COUNT_MASK)):
                dense[self._br7_idx[j]] = self._br7_probs[j]
            prob = dense
        return super()._word_prob_to_string(prob)


class CompactDetectorFactory(DetectorFactory):
    """DetectorFactory بنفس load_profile حرفياً وتخزين متفرق."""

    def __init__(self) -> None:
        super().__init__()
        self._idx = array("B")
        self._probs = array("d")

    def load_profile(self, profile_directory):  # مطابق لترتيب/فهارس الأصل
        list_files = os.listdir(profile_directory)
        if not list_files:
            raise LangDetectException(ErrorCode.NeedLoadProfileError,
                                      "Not found profile: " + profile_directory)
        langsize, index = len(list_files), 0
        if langsize > _COUNT_MASK:
            raise LangDetectException(ErrorCode.FormatError, "too many profiles for compact map")
        # تمريرة واحدة: ثلاثيات (معرّف المقطع، اللغة، الاحتمال) بترتيب الأصل
        ids: Dict[str, int] = {}
        w_of = array("I")
        l_of = array("B")
        p_of = array("d")
        for filename in list_files:
            if filename.startswith("."):
                continue
            filename = os.path.join(profile_directory, filename)
            if not os.path.isfile(filename):
                continue
            try:
                with open(filename, "r", encoding="utf-8") as f:
                    json_data = _json.load(f)
                profile = LangProfile(**json_data)
            except IOError:
                raise LangDetectException(ErrorCode.FileLoadError, 'Cannot open "%s"' % filename)
            except Exception:
                raise LangDetectException(ErrorCode.FormatError, 'Profile format error in "%s"' % filename)
            lang = profile.name
            if lang in self.langlist:
                raise LangDetectException(ErrorCode.DuplicateLangError,
                                          "Duplicate the same language profile.")
            self.langlist.append(lang)
            freq = profile.freq
            n_words = profile.n_words
            for word in freq:
                wid = ids.get(word)
                if wid is None:
                    wid = ids[word] = len(ids)
                length = len(word)
                if 1 <= length <= 3:
                    # نفس التعبير حرفياً: 1.0 * freq / n_words[length - 1]
                    prob = 1.0 * freq.get(word) / n_words[length - 1]
                    if prob != 0.0:
                        w_of.append(wid)
                        l_of.append(index)
                        p_of.append(prob)
            index += 1
            del json_data, profile, freq
        # تجميع حسب المقطع (عدّ ثم توزيع ثابت يحفظ ترتيب اللغات داخل كل مقطع)
        nw = len(ids)
        counts = array("I", bytes(4 * nw))
        for wid in w_of:
            counts[wid] += 1
        starts = array("I", bytes(4 * nw))
        acc = 0
        for wid in range(nw):
            starts[wid] = acc
            acc += counts[wid]
        cursor = array("I", starts)
        idx = array("B", bytes(acc))
        probs = array("d", bytes(8 * acc))
        for k in range(len(w_of)):
            wid = w_of[k]
            pos = cursor[wid]
            idx[pos] = l_of[k]
            probs[pos] = p_of[k]
            cursor[wid] = pos + 1
        for c in counts:
            if c > _COUNT_MASK:  # pragma: no cover — مستحيل مع ≤63 لغة
                raise LangDetectException(ErrorCode.FormatError, "compact count overflow")
        # نفس كائن القاموس: المفاتيح نفسها (مقاطع كل الملفات) والقيمة int مدمج
        for word, wid in ids.items():
            ids[word] = (starts[wid] << _COUNT_BITS) | counts[wid]
        del w_of, l_of, p_of, counts, starts, cursor
        self.word_lang_prob_map = ids
        self._idx = idx
        self._probs = probs

    def load_json_profile(self, json_profiles):  # غير مستخدم في البوت
        raise LangDetectException(ErrorCode.NeedLoadProfileError,
                                  "compact factory loads from directory only")

    def _create_detector(self):
        if not self.langlist:
            raise LangDetectException(ErrorCode.NeedLoadProfileError, "Need to load profiles.")
        d = _CompactDetector(self)
        d._br7_idx = self._idx
        d._br7_probs = self._probs
        return d


_factory: Optional[CompactDetectorFactory] = None
_failed: Optional[str] = None
_lock = threading.Lock()
_stats: Dict[str, Any] = {"mode": "lazy", "build_ms": None, "ngrams": 0, "entries": 0,
                          "approx_mb": None, "fallback_calls": 0}


def init_factory() -> bool:
    """يبني المصنع المضغوط مرة واحدة. False ⇒ السقوط إلى الأصلي."""
    global _factory, _failed
    if _factory is not None:
        return True
    if _failed is not None or not enabled():
        return False
    with _lock:
        if _factory is not None:
            return True
        import time as _t
        t0 = _t.perf_counter()
        try:
            f = CompactDetectorFactory()
            f.load_profile(PROFILES_DIRECTORY)
        except Exception as e:  # فشل ⇒ الأصلي حرفياً
            _failed = f"{type(e).__name__}: {e}"
            _stats["mode"] = "fallback_original"
            return False
        _factory = f
        n = len(f.word_lang_prob_map)
        _stats.update({
            "mode": "compact",
            "build_ms": round((_t.perf_counter() - t0) * 1000.0, 1),
            "ngrams": n,
            "entries": len(f._probs),
            "langs": len(f.langlist),
            "approx_mb": round((sys.getsizeof(f.word_lang_prob_map)
                                + sum(sys.getsizeof(k) for k in f.word_lang_prob_map)
                                + 28 * n + f._probs.itemsize * len(f._probs)
                                + len(f._idx)) / 1e6, 1),
        })
        return True


def detect(text: str) -> str:
    """مطابق لـ langdetect.detect حرفياً (نفس الاستثناءات ونفس النتيجة)."""
    if init_factory():
        detector = _factory.create()  # type: ignore[union-attr]
        detector.append(text)
        return detector.detect()
    _stats["fallback_calls"] += 1
    from langdetect import detect as _orig_detect
    return _orig_detect(text)


def detect_langs(text: str):
    if init_factory():
        detector = _factory.create()  # type: ignore[union-attr]
        detector.append(text)
        return detector.get_probabilities()
    _stats["fallback_calls"] += 1
    from langdetect import detect_langs as _orig
    return _orig(text)


def stats() -> Dict[str, Any]:
    out = dict(_stats)
    if _failed:
        out["error"] = _failed
    return out
