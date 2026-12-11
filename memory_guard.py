"""
memory_guard.py — RSS Enforcement Layer v14.5.1 (HARDENED EDITION)

المشكلة التي يحلها هذا الملف:
  * Render Free/Starter = 512MB (لكل عملية). البوت مع 6 حسابات Telethon
    + طبقة NLP + طبقات الكاش قد يتجاوز 400-500MB، وحين يتخطى حد الحاوية
    يقتل Render العملية بعلامة OOM دون أي فرصة لتنظيف مكتوب — فيفقد
    الطابور الدائم حالة in_flight ويبدأ دورة إعادة تشغيل صاخبة.
  * MemoryMonitor في main.py طبقة تشخيص فقط (log + tracemalloc + gc) —
    لا يتخذ أي قرار. هذا الملف هو طبقة الإنفاذ: يراقب RSS كل 30 ثانية
    ويتصاعد: تحذير عند 70%، Soft Reset عند 85%، Hard Reset عند 95%.

التصميم — ثلاث عتبات فوق سقف واحد:
  * السقف: MEMORY_LIMIT_MB (افتراضي 480MB — تحت سقف الحاوية بهامش).
  * 70%: logger.warning مرة واحدة (rate-limit 5 دقائق بين التحذيرات).
  * 85% — SOFT RESET (بلا فقدان بيانات):
      إلغاء المهام العابرة (task_util.cancel_all) → تفريغ batch الكتابة
      (db._flush) → إغلاق DB (db.close) → مسح كل الكاشات في db و monitors
      → gc.collect() → إعادة اتصال (db.connect). القسم الحرج
      (إغلاق→مسح→إعادة اتصال) محمي بـ asyncio.shield + قفل asyncio.Lock
      حتى لا يُترك DB مقفلاً لو أُلغيت مهمة المراقبة في منتصف العملية.
  * 95% — HARD RESET (عملية جديدة):
      علامة في system_health (component='memory', status='hard_reset')
      → db._flush بحد 3 ثوانٍ → db.close بحد 3 ثوانٍ → os._exit(1).
      Render يعيد تشغيل العملية تلقائياً — الذاكرة تُسترد بالكامل.

فشل-آمن:
  * أي خطأ في أي خطوة يسجل ولا يرفع — مهمة المراقبة لا تموت أبداً
    بسبب فشل إعادة تعيين (الدورة التالية تعيد المحاولة).
  * psutil غير متوفر؟ RSS من resource.getrusage (Linux) — لا تعطيل.
  * ملاحظة T3.2: علم _accepting_events غير موجود في المشروع (لا يوجد
    مستقبل أحداث بمثل هذا العلم) — الخطوة المذكورة في المواصفة سُجّلت
    هنا كغير قابلة للتطبيق وأُسقطت من التنفيذ عمداً.

ملاحظة T4 (تسريبات المهام):
  * مهمة المراقبة تُنشأ بـ asyncio.create_task لكن مرجعها محفوظ في
    _guard_task (عالمي بالوحدة) وتُلغى عبر stop_memory_guard() في
    main.stop() قبل db.close() — لا تسريب ولا مهمة يتيمة.
  * عمداً ليست عبر task_util.spawn_bg: الـSoft Reset ينادي
    task_util.cancel_all() بنفسها، ولو كانت مهمة المراقبة في _tasks
    لألغت نفسها في منتصف إعادة التعيين (db مغلق بلا إعادة اتصال).

v14.5.1 — الجزء T3 من بوابة الاستقرار (memory guard + DB hygiene).

v18.0.0 — طبقة الذكاء (طلب المالك: معالجة تنبيهات الذاكرة المتكررة):
  * التشخيص المباشر: RSS الثابت (~284MB) مع عتبة تنبيه اللوحة 256MB
    كانت أسفل الاستهلاك الأساسي → تنبيه كل 10 دقائق بلا أي إجراء، لأن
    عتبات الإنفاذ (408/456MB فوق سقف 480MB) أبعد من الواقع. البوت سليم
    بلا تسريب (صفر soft/hard resets خلال 8.8 يوم uptime).
  * تنظيف آمن مبكر (70..85%): مسح الكاشات + gc فقط — بلا إغلاق DB —
    مرة كل 15 دقيقة كحد أقصى، لتأخير/منع الوصول إلى Soft Reset.
  * مضاد دوامة الإعادة: لا Soft Reset كامل مرتين خلال 15 دقيقة —
    التجاوز بعد إعادة قريبة يعالَج بالتنظيف الآمن أولاً.
  * مضاد تذبذب التحذير: عينتان متتاليتان فوق 70% قبل إصدار التحذير.
  * تصنيف الاتجاه: stable/rising/falling + اشتباه تسريب (نمو مستمر
    غير متناقص فوق التحذير) — تشخيص سجلات فقط، لا يغيّر الإجراءات.
  * تسجيل الأسباب: عند كل إجراء يُدوَّن سطر MEM CAUSE بأحجام كل
    الكاشات المعروفة (db/monitors/dedup/fast_capture/bg_tasks).
  * حقول /health/full الجديدة إضافية فقط (trend, leak_suspected,
    precleans, last_preclean) — لا كسر لأي قارئ قديم.
"""

from __future__ import annotations

import asyncio
import gc
import os
import time
from collections import deque
from typing import Any, Dict, List, Optional

import psutil
from loguru import logger

__version__ = "18.0.0"

# ═══════════════════════════════════════════════════════════════════════
# العتبات (كلها كنسب من السقف)
# ═══════════════════════════════════════════════════════════════════════
MEMORY_CHECK_INTERVAL = 30          # ثانية بين كل فحص RSS
MEMORY_REPORT_EVERY = 300           # سطر MEM: الحالة كل 5 دقائق
MEMORY_WARN_RATIO = 0.70            # تحذير عند 70%
MEMORY_SOFT_RATIO = 0.85            # Soft Reset عند 85%
MEMORY_HARD_RATIO = 0.95            # Hard Reset عند 95%
MEMORY_WARN_COOLDOWN = 300          # 5 دقائق بين تحذيرات 70%
_MEMORY_LIMIT_MB_DEFAULT = 480

# ═══ v18.0.0: طبقة ذكاء إضافية فوق العتبات الثلاثة ═══
# 1) تنظيف آمن مبكر: في النطاق 70..85% تُمسح الكاشات فقط (بلا إغلاق
#    DB إطلاقاً — لا يقطع الكتابة) مرة كل 15 دقيقة كحد أقصى، لتأخير
#    الوصول إلى Soft Reset بدل انتظار 85% بلا فعل.
MEMORY_PRECLEAN_MIN_INTERVAL = 900
# 2) مضاد دوامة الإعادة: لا Soft Reset كامل مرتين خلال 15 دقيقة —
#    التجاوز المتكرر بعد إعادة قريبة يعالَج بالتنظيف الآمن أولاً
#    (إغلاق/فتح DB المتكرر كان يسبب churn + أرضية RSS متذبذبة).
MEMORY_SOFT_RESET_MIN_INTERVAL = 900
# 3) مضاد التذبذب في التحذيرات: عينتان متتاليتان فوق 70% قبل إصدار
#    التحذير — الذروة العابرة (فحص/إرسال) لا تُنذر أحداً.
MEMORY_WARN_SUSTAIN_SAMPLES = 2
# 4) تصنيف الاتجاه: نافذة 10 عينات (5 دقائق) × 2 — يفرّق بين الذروة
#    العابرة والنمو المستمر (اشتباه تسريب) بلا ادعاءات سابقة لأوانها.
MEMORY_TREND_WINDOW = 10

# قفل إعادة التعيين — يمنع تداخل Soft Reset مع دورة أخرى
_RESET_LOCK = asyncio.Lock()

# مرجع المهمة المحفوظ (منع GC + نقطة الإلغاء النظيف)
_guard_task: Optional[asyncio.Task] = None
_guard_started_at: float = 0.0
# ═══ v15.7.1: نسخة الحارس الحية — للتنظيف اليدوي من لوحة التحكم ═══
# تُخزَّن عند start_memory_guard وتُصفَّر عند stop_memory_guard. إن لم
# يبدأ الحارس أصلاً (psutil مفقود) فالتنظيف اليدوي يبني نسخة مؤقتة
# خفيفة بدلها — لا حلقة مراقبة، لا مؤقتات.
_guard_instance: Optional["MemoryGuard"] = None

# ═══ v14.5.5-diag: إحصاءات حية للكشف عبر /health/full ═══
# تُحدَّث في كل دورة فحص وعند كل إجراء — فشل-آمنة تماماً.
_stats: Dict[str, Any] = {
    "running": False,
    "soft_resets": 0,
    "hard_resets": 0,
    "manual_cleanups": 0,
    "last_rss_mb": 0.0,
    "last_check_ts": 0.0,
    "last_action": "",
    "last_action_ts": 0.0,
    "limit_mb": None,
    # ═══ v18.0.0: حقول ذكاء إضافية (إضافية فقط — لا كسر لأي قارئ قديم) ═══
    "trend": "unknown",          # sampling/stable/rising/falling
    "leak_suspected": False,     # نمو مستمر فوق التحذير — تشخيص فقط
    "precleans": 0,              # عدد عمليات التنظيف الآمن المبكر
    "last_preclean": None,       # {rss_before_mb, rss_after_mb, freed_mb, reason, ts}
}


def snapshot() -> Dict[str, Any]:
    """لقطة من إحصاءات الحارس للتشخيص البعيد (تُستدعى من /health/full)."""
    try:
        return dict(_stats)
    except Exception:
        return {}


def _limit_mb() -> int:
    """السقف بالـMB — قابل للتجاوز عبر MEMORY_LIMIT_MB (افتراضي 480)."""
    try:
        return max(256, int(os.getenv("MEMORY_LIMIT_MB", "") or _MEMORY_LIMIT_MB_DEFAULT))
    except Exception:
        return _MEMORY_LIMIT_MB_DEFAULT


def _rss_mb() -> float:
    """RSS الحالي بالـMB — psutil أولاً ثم resource (Linux) ثم 0."""
    try:
        return psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        pass
    try:
        import resource
        # ru_maxrss: KiB على Linux — قيمة أقصى لا لحظية، تقريب مقبول في
        # بيئة بلا psutil (أفضل من صفر مطلق).
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    except Exception:
        return 0.0


class MemoryGuard:
    """حارس الذاكرة — دورة واحدة، عتبات ثلاثة، إجراءان (soft/hard)."""

    def __init__(self, db: Any, monitors_ref: Any = None) -> None:
        self._db = db
        # مرجع حي لقائمة المراقبين (تُملأ بعد start_memory_guard في
        # initialize — القائمة نفسها تُمرر بالمرجع فيتزاها المتغير لاحقاً)
        self._monitors_ref = monitors_ref if monitors_ref is not None else []
        self._last_report = 0.0
        self._last_warn = 0.0
        self._soft_resets = 0
        self._hard_resets = 0
        # ═══ v18.0.0 ═══
        self._rss_history: "deque[float]" = deque(maxlen=MEMORY_TREND_WINDOW * 4)
        self._warn_streak = 0
        self._last_preclean_ts = 0.0
        self._last_soft_reset_ts = 0.0
        self._precleans = 0

    # ── v18.0.0: تصنيف الاتجاه — ذروة عابرة أم نمو مستمر؟ ──────────────
    def _classify_trend(self, rss: float, warn_mb: float) -> "tuple[str, bool]":
        """نافذتان متتاليتان (كل منهما MEMORY_TREND_WINDOW عينة):
        العائد (trend, leak_suspected):
          ("sampling", False)   — النافذة لم تكتمل بعد بعد الإقلاع
          ("stable", False)     — التغيّر < ±2% بين النافذتين
          ("rising"/"falling")  — اتجاه واضح ≥ ±2%
          leak_suspected = rising + كل العينات الحديثة غير متناقصة + فوق التحذير
        تشخيص فقط — لا يغيّر أي إجراء (الإجراءات عتبة-based كما كانت).
        """
        try:
            self._rss_history.append(float(rss))
            hist = list(self._rss_history)
            w = MEMORY_TREND_WINDOW
            if len(hist) < w * 2:
                return "sampling", False
            recent = hist[-w:]
            prior = hist[-2 * w:-w]
            avg_recent = sum(recent) / len(recent)
            avg_prior = sum(prior) / len(prior)
            if avg_prior <= 0:
                return "stable", False
            if avg_recent > avg_prior * 1.02:
                trend = "rising"
            elif avg_recent < avg_prior * 0.98:
                trend = "falling"
            else:
                trend = "stable"
            leak = (
                trend == "rising"
                and recent[-1] >= warn_mb
                and all(b >= a * 0.995 for a, b in zip(recent, recent[1:]))
            )
            return trend, bool(leak)
        except Exception:
            return "unknown", False

    # ── v18.0.0: تسجيل أسباب ارتفاع الذاكرة في السجل ───────────────────
    def _log_cause(self, stage: str) -> None:
        """سطر MEM CAUSE واحد بأحجام كل الكاشات/الهياكل المعروفة —
        بلا I/O ولا استثناءات (فشل-آمن كلياً). الهدف: عند أي إجراء
        يكون السجل قد دوّن ما كان يحمل الذاكرة فعلاً."""
        try:
            parts: List[str] = []
            db = self._db
            if db is not None:
                for attr in (
                    "message_cache",
                    "_blocked_senders_cache",
                    "_blocked_chats_cache",
                    "_can_send_alert_cache",
                    "_features_cache",
                ):
                    try:
                        obj = getattr(db, attr, None)
                        if obj is not None and hasattr(obj, "__len__"):
                            parts.append(f"{attr}={len(obj)}")
                    except Exception:
                        pass
            for mon in list(self._monitors_ref or []):
                try:
                    acct = getattr(mon, "account", None)
                    name = acct.get("name", "?") if isinstance(acct, dict) else "?"
                    cache = getattr(mon, "_entity_cache", None)
                    if cache is not None and hasattr(cache, "__len__"):
                        parts.append(f"{name}.entity={len(cache)}")
                except Exception:
                    pass
            try:
                from dedup import get_dedup_snapshot
                parts.append(f"dedup={int(get_dedup_snapshot().get('mem_size', 0))}")
            except Exception:
                pass
            try:
                from monitors import get_capture_snapshot
                parts.append(f"fast_capture={int(get_capture_snapshot().get('size', 0))}")
            except Exception:
                pass
            try:
                from task_util import pending_count as _pc
                parts.append(f"bg_tasks={_pc()}")
            except Exception:
                pass
            logger.warning(
                f"MEM CAUSE [{stage}]: rss={_rss_mb():.1f}MB | "
                + (" ".join(parts) if parts else "no cache introspection available")
            )
        except Exception:
            pass

    # ── v18.0.0: التنظيف الآمن المبكر (بلا إغلاق DB) ───────────────────
    async def _safe_preclean(self, reason: str) -> None:
        """مسح الكاشات + gc — نفس مسار manual_cleanup لكن تلقائي ومقيّد
        زمنياً (مرة كل MEMORY_PRECLEAN_MIN_INTERVAL). لا يلمس DB ولا
        المهام العابرة — آمن ليُستدعى في النطاق 70..85% قبل الحاجة إلى
        Soft Reset الثقيل."""
        async with _RESET_LOCK:
            rss0 = _rss_mb()
            self._clear_caches()
            gc_n = 0
            try:
                gc_n = gc.collect()
            except Exception:
                pass
            rss1 = _rss_mb()
            self._precleans += 1
            self._last_preclean_ts = time.monotonic()
            freed = max(0.0, rss0 - rss1)
            try:
                _stats["precleans"] = self._precleans
                _stats["last_preclean"] = {
                    "rss_before_mb": round(rss0, 1),
                    "rss_after_mb": round(rss1, 1),
                    "freed_mb": round(freed, 1),
                    "gc_objects": int(gc_n),
                    "reason": str(reason),
                    "ts": time.time(),
                }
                _stats["last_action"] = f"safe_preclean:{reason}"
                _stats["last_action_ts"] = time.time()
                if rss1 > 0:
                    _stats["last_rss_mb"] = round(rss1, 1)
            except Exception:
                pass
            logger.info(
                f"MEMORY SAFE PRECLEAN #{self._precleans} ({reason}): "
                f"rss {rss0:.1f}→{rss1:.1f}MB (freed {freed:.1f}MB, gc {gc_n})"
            )

    # ── الحلقة الرئيسية ────────────────────────────────────────────────
    async def run_loop(self) -> None:
        limit_mb = _limit_mb()
        soft_mb = limit_mb * MEMORY_SOFT_RATIO
        hard_mb = limit_mb * MEMORY_HARD_RATIO
        warn_mb = limit_mb * MEMORY_WARN_RATIO
        _stats["running"] = True
        _stats["limit_mb"] = limit_mb
        logger.info(
            f"memory_guard started: check every {MEMORY_CHECK_INTERVAL}s, "
            f"limit {limit_mb}MB (warn {warn_mb:.0f} / soft {soft_mb:.0f} / hard {hard_mb:.0f})"
        )
        try:
            while True:
                try:
                    await asyncio.sleep(MEMORY_CHECK_INTERVAL)
                except asyncio.CancelledError:
                    logger.info("memory_guard loop cancelled — stopping cleanly")
                    raise

                rss = _rss_mb()
                now = time.monotonic()
                # v14.5.5-diag: تحديث اللقطة الحية (فشل-آمن — لا يرفع أبداً)
                try:
                    _stats["last_rss_mb"] = round(float(rss), 1)
                    _stats["last_check_ts"] = time.time()
                except Exception:
                    pass

                # v18.0.0: تصنيف الاتجاه (عابر/مستقر/متصاعد) — تشخيص فقط
                trend, leak_suspected = self._classify_trend(rss, warn_mb)
                try:
                    _stats["trend"] = trend
                    _stats["leak_suspected"] = bool(leak_suspected)
                except Exception:
                    pass
                if leak_suspected:
                    logger.warning(
                        f"MEM: sustained growth suspected — {rss:.1f}MB, trend {trend} "
                        f"(non-decreasing across {MEMORY_TREND_WINDOW} samples, "
                        f"above warn {warn_mb:.0f}MB)"
                    )
                    self._log_cause("leak_suspected")

                # سطر الحالة الدوري — دائماً بمستوى info كل 5 دقائق
                if now - self._last_report >= MEMORY_REPORT_EVERY:
                    self._last_report = now
                    logger.info(f"MEM: {rss:.1f}MB / limit {limit_mb}MB — trend {trend}")

                try:
                    if rss >= hard_mb:
                        self._log_cause(f"hard reset: {rss:.1f}MB >= {hard_mb:.0f}MB")
                        await self._hard_reset(f"{rss:.1f}MB >= {hard_mb:.0f}MB")
                        return  # os._exit لا يعود أصلاً — احتياط إن فشل
                    if rss >= soft_mb:
                        # v18.0.0: مضاد دوامة الإعادة — Soft Reset قريب جداً
                        # يعني أن إغلاق/فتح DB لن يعيد الذاكرة الآن؛ التنظيف
                        # الآمن أولاً والدورة التالية (بعد انقضاء النافذة)
                        # تعيد Soft Reset الكامل. Hard Reset يبقى صمام الأمان.
                        since_soft = now - self._last_soft_reset_ts
                        if self._last_soft_reset_ts and since_soft < MEMORY_SOFT_RESET_MIN_INTERVAL:
                            logger.warning(
                                f"MEM: {rss:.1f}MB >= soft {soft_mb:.0f}MB but soft reset ran "
                                f"{int(since_soft)}s ago (< {MEMORY_SOFT_RESET_MIN_INTERVAL}s) — "
                                "safe preclean instead (reset churn guard)"
                            )
                            self._log_cause("soft_churn_guard")
                            await self._safe_preclean(reason="soft_churn_guard")
                            continue
                        logger.warning(
                            f"MEM: {rss:.1f}MB >= soft threshold {soft_mb:.0f}MB — soft reset scheduled"
                        )
                        self._log_cause(f"soft reset: {rss:.1f}MB >= {soft_mb:.0f}MB")
                        self._last_soft_reset_ts = time.monotonic()
                        await self._soft_reset()
                        continue
                    if rss >= warn_mb:
                        # v18.0.0: تنظيف آمن مبكر في النطاق 70..85% — كاشات
                        # فقط بلا أي إغلاق DB، مرة كل 15 دقيقة كحد أقصى.
                        since_preclean = now - self._last_preclean_ts
                        if not self._last_preclean_ts or since_preclean >= MEMORY_PRECLEAN_MIN_INTERVAL:
                            self._log_cause(
                                f"preclean: {rss:.1f}MB in warn band "
                                f"{warn_mb:.0f}..{soft_mb:.0f}MB"
                            )
                            await self._safe_preclean(reason="warn_band")
                        # v18.0.0: تحذير مضاد للتذبذب — عينتان متتاليتان فوق
                        # 70% قبل التحذير، ثم rate-limit كما كان (5 دقائق).
                        self._warn_streak += 1
                        if (
                            self._warn_streak >= MEMORY_WARN_SUSTAIN_SAMPLES
                            and now - self._last_warn >= MEMORY_WARN_COOLDOWN
                        ):
                            self._last_warn = now
                            logger.warning(
                                f"MEM: {rss:.1f}MB >= 70% of {limit_mb}MB — "
                                f"trend {trend} ({self._warn_streak} sustained samples), watching"
                            )
                    else:
                        if self._warn_streak:
                            logger.info(
                                f"MEM: back below warn ({rss:.1f}MB < {warn_mb:.0f}MB) — "
                                f"high-memory episode ended (trend {trend})"
                            )
                        self._warn_streak = 0
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    # فشل-آمن: أي خطأ في الإجراء لا يموت به مهمة المراقبة
                    logger.error(f"memory_guard action error: {type(e).__name__}: {e}")
        finally:
            _stats["running"] = False

    # ── Soft Reset (85%) — بلا فقدان بيانات ────────────────────────────
    async def _soft_reset(self) -> None:
        async with _RESET_LOCK:
            self._soft_resets += 1
            try:
                _stats["soft_resets"] = self._soft_resets
                _stats["last_action"] = "soft_reset"
                _stats["last_action_ts"] = time.time()
            except Exception:
                pass
            logger.critical(
                f"MEMORY SOFT RESET triggered (#{self._soft_resets}): flushing, "
                "closing DB, clearing caches, reconnecting"
            )
            # الخطوة 1 من المواصفة (علم _accepting_events): غير موجود في
            # المشروع — سُجّل في docstring الملف وأُسقط عمداً.

            # الخطوة 2: إلغاء المهام العابرة (كتب write-behind معلقة إلخ).
            # هذه المهمة ليست في task_util._tasks عمداً — انظر docstring T4.
            try:
                import task_util
                n = await task_util.cancel_all(timeout=5.0)
                if n:
                    logger.info(f"memory_guard soft reset: cancelled {n} transient task(s)")
            except Exception as e:
                logger.warning(f"memory_guard soft reset: cancel_all skipped: {type(e).__name__}: {e}")

            # القسم الحرج: إغلاق → مسح → إعادة اتصال. محمي بـshield حتى لا
            # يبقى DB مقفلاً لو أُلغيت هذه المهمة في منتصف الطريق.
            core = asyncio.ensure_future(self._soft_reset_core())
            try:
                await asyncio.shield(core)
            except asyncio.CancelledError:
                logger.warning(
                    "memory_guard: guard task cancelled mid-soft-reset — "
                    "waiting (bounded 10s) for reconnect to finish"
                )
                try:
                    await asyncio.wait_for(asyncio.shield(core), timeout=10.0)
                except Exception:
                    logger.error(
                        "memory_guard: reconnect completion failed after cancel — "
                        "DB layer self-heals on next write; hard reset may follow"
                    )
                raise

    async def _soft_reset_core(self) -> None:
        # الخطوة 3: تفريغ batch الكتابة المعلق إلى القرص قبل الإغلاق
        try:
            await self._db._flush()
        except Exception as e:
            logger.warning(f"memory_guard soft reset: pre-close flush skipped: {type(e).__name__}: {e}")
        # الخطوة 4: إغلاق DB (يُلغي writer/backup tasks داخلياً)
        try:
            await self._db.close()
        except Exception as e:
            logger.warning(f"memory_guard soft reset: db.close error: {type(e).__name__}: {e}")
        # الخطوة 5: مسح كاشات db + monitors (المواصفة — خطوة 6 فيها)
        self._clear_caches()
        # الخطوة 6: استرداد الذاكرة من الحلقات الميتة
        gc.collect()
        # الخطوة 7: إعادة اتصال — إن فشل نسجل ولا نرفع (الدورة التالية
        # ستعيد المحاولة؛ db.connect يبني pool/conn من جديد)
        try:
            ok = await self._db.connect()
            if ok:
                logger.info("MEMORY SOFT RESET complete — DB reconnected")
            else:
                logger.error("MEMORY SOFT RESET: db.connect returned False — retry on next cycle")
        except Exception as e:
            logger.error(f"MEMORY SOFT RESET: reconnect failed: {type(e).__name__}: {e}")

    def _clear_caches(self) -> None:
        db = self._db
        # كاشات قابلة للاستدعاء clear() (dict/deque)
        for attr in (
            "message_cache",
            "_blocked_senders_cache",
            "_blocked_chats_cache",
            "_can_send_alert_cache",
            "_features_cache",
        ):
            try:
                obj = getattr(db, attr, None)
                if obj is not None and hasattr(obj, "clear"):
                    obj.clear()
            except Exception:
                pass
        # كاشات tuple-or-None (تُبنى من جديد عند أول قراءة)
        for attr in ("_sources_cache", "_rules_cache", "_allowed_cache"):
            try:
                if hasattr(db, attr):
                    setattr(db, attr, None)
            except Exception:
                pass
        # كاش الكيانات في كل مراقب (أكبر مستهلك بعد Telethon نفسه) —
        # تحت قفل المراقب حتى لا تُقرأ أثناء المسح
        try:
            monitors: List[Any] = list(self._monitors_ref or [])
        except Exception:
            monitors = []
        for mon in monitors:
            try:
                cache = getattr(mon, "_entity_cache", None)
                if cache is None:
                    continue
                lock = getattr(mon, "_cache_lock", None)
                if lock is not None and lock.locked():
                    # أحد المهام يحمل القفل الآن — لا تنظيف هذا الدورة
                    # (clear() متزامن بلا await، ونسخة الكاش تُبنى من
                    # get_entity عند أول حاجة بعد المسح)
                    continue
                cache.clear()
            except Exception:
                pass
        # v14.7.0: كاشات محرك الفلترة (_text_cache 5000 + _hash_cache
        # 10000) كانت لاصقة — لا تنظيفها في 294 إعادة ناعمة كان يرفع
        # أرضية RSS باستمرار. كل المراقبين يتشاركون نفس نسخة الفلتر —
        # التنظيف مرة واحدة عبر أول مراقب.
        try:
            _flt_seen: List[int] = []
            for mon in monitors:
                flt = getattr(mon, "filter", None)
                if flt is None or id(flt) in _flt_seen:
                    continue
                _flt_seen.append(id(flt))
                for fattr in ("_text_cache", "_hash_cache"):
                    try:
                        fcache = getattr(flt, fattr, None)
                        if fcache is not None and hasattr(fcache, "clear"):
                            fcache.clear()
                    except Exception:
                        pass
        except Exception:
            pass

    # ── v15.7.1: تنظيف يدوي خفيف عند الطلب من لوحة التحكم ──────────────
    async def manual_cleanup(self) -> Dict[str, Any]:
        """══ تنظيف ذاكرة يدوي — المسار الخفيف الآمن ══

        يفعل بالضبط ما تفعله خطوة مسح الكاشات في Soft Reset:
        1) مسح كاشات db القابلة للتنظيف (blocked/features/message_cache...)
        2) مسح كاش الكيانات في كل مراقب (_entity_cache — أكبر مستهلك
           بعد Telethon نفسه) تحت قفل المراقب
        3) مسح كاشات محرك الفلترة (_text_cache/_hash_cache — اللاصقة)
        4) gc.collect() كامل

        ما لا يفعله عمداً (هذا عمل Soft Reset الثقيل وليس زر لوحة):
        - إلغاء المهام العابرة (write-behind معلق)
        - إغلاق/إعادة اتصال DB — لأن الزر يُضغط أثناء التشغيل الطبيعي
          ويجب ألا يُقاطع الكتابة إطلاقاً.

        محمي بـ _RESET_LOCK حتى لا يتداخل مع Soft Reset حقيقي يجري
        بالتزامن — لو دخل soft_reset أولاً ينتظر التنظيف اليدوي دوره.

        العائد: إحصاءات صادقة (RSS قبل/بعد، كائنات gc). ملاحظة فنية:
        المُخصص قد يحتفظ بالصفحات بعد gc — انخفاض RSS الفعلي قد يتأخر
        أو يكون جزئياً؛ هذا يُعرض للوحة كما هو بلا تضخيم.
        """
        async with _RESET_LOCK:
            rss0 = _rss_mb()
            self._clear_caches()
            gc_n = 0
            try:
                gc_n = gc.collect()
            except Exception:
                pass
            rss1 = _rss_mb()
            self._manual_cleanups = getattr(self, "_manual_cleanups", 0) + 1
            try:
                _stats["manual_cleanups"] = self._manual_cleanups
                _stats["last_action"] = "manual_cleanup"
                _stats["last_action_ts"] = time.time()
                if rss1 > 0:
                    _stats["last_rss_mb"] = round(rss1, 1)
            except Exception:
                pass
            logger.info(
                f"MEMORY MANUAL CLEANUP #{self._manual_cleanups}: "
                f"rss {rss0:.1f}→{rss1:.1f} MB, gc freed {gc_n} objects"
            )
            return {
                "rss_before_mb": round(rss0, 1),
                "rss_after_mb": round(rss1, 1),
                "freed_mb": round(max(0.0, rss0 - rss1), 1),
                "gc_objects": int(gc_n),
                "manual_cleanups": self._manual_cleanups,
            }

    # ── Hard Reset (95%) — عملية جديدة عبر إعادة تشغيل Render ──────────
    async def _hard_reset(self, reason: str) -> None:
        self._hard_resets += 1
        try:
            _stats["hard_resets"] = self._hard_resets
            _stats["last_action"] = f"hard_reset: {reason}"
            _stats["last_action_ts"] = time.time()
        except Exception:
            pass
        logger.critical("MEMORY HARD RESET — exiting for supervisor restart")
        db = self._db
        # علامة في system_health إن أمكن (component='memory', status='hard_reset')
        try:
            execute = getattr(db, "_execute", None)
            if callable(execute):
                await execute(
                    "INSERT INTO system_health (component, status, details) "
                    "VALUES ('memory', 'hard_reset', ?)",
                    (f"rss exceeded hard threshold: {reason}",),
                )
        except Exception as e:
            logger.debug(f"memory_guard: system_health marker skipped: {type(e).__name__}: {e}")
        # تفريغ بحد 3 ثوانٍ — لا أكثر
        try:
            flush = getattr(db, "_flush", None)
            if callable(flush):
                await asyncio.wait_for(flush(), timeout=3.0)
        except Exception as e:
            logger.debug(f"memory_guard: hard reset flush skipped: {type(e).__name__}: {e}")
        # إغلاق بحد 3 ثوانٍ — لا أكثر
        try:
            close = getattr(db, "close", None)
            if callable(close):
                await asyncio.wait_for(close(), timeout=3.0)
        except Exception as e:
            logger.debug(f"memory_guard: hard reset close skipped: {type(e).__name__}: {e}")
        # Render يعيد تشغيل العملية تلقائياً بعد الخروج
        os._exit(1)


def _on_guard_done(task: asyncio.Task) -> None:
    """استرجاع الاستثناء من مهمة المراقبة (لا "Task exception was never
    retrieved") + تفريغ المرجع العالمي عند الانتهاء."""
    global _guard_task
    if _guard_task is task:
        _guard_task = None
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except (asyncio.CancelledError, asyncio.InvalidStateError):
        return
    if exc is not None:
        logger.opt(exception=exc).error("memory_guard loop raised unexpectedly")


async def start_memory_guard(db: Any, monitors_ref: Any = None) -> bool:
    """تشغيل حارس الذاكرة (استدعاء واحد من main.initialize بعد db.connect).

    يعيد True إن بدأ فعلاً، False إن كان يعمل أصلاً أو psutil مفقود
    والـRSS غير قابل للقياس إطلاقاً (لا معنى لحارس أعمى).
    """
    global _guard_task, _guard_started_at, _guard_instance
    if _guard_task is not None and not _guard_task.done():
        logger.debug("memory_guard already running — start request ignored")
        return False
    if _rss_mb() <= 0.0:
        logger.warning("memory_guard NOT started: RSS measurement unavailable (no psutil/resource)")
        return False
    _guard_started_at = time.monotonic()
    guard = MemoryGuard(db, monitors_ref)
    _guard_instance = guard  # v15.7.1: للتنظيف اليدوي من اللوحة
    _guard_task = asyncio.ensure_future(guard.run_loop(), loop=asyncio.get_running_loop())
    _guard_task.set_name("memory_guard")
    _guard_task.add_done_callback(_on_guard_done)
    return True


async def stop_memory_guard() -> None:
    """إلغاء نظيف — يُستدعى من main.stop() قبل db.close()."""
    global _guard_task, _guard_instance
    task = _guard_task
    _guard_task = None
    _guard_instance = None  # v15.7.1: نسخة الحارس انتهت مع الحلقة
    if task is None or task.done():
        return
    task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
    except asyncio.CancelledError:
        pass
    except asyncio.TimeoutError:
        logger.warning("memory_guard did not stop within 5s — leaving to loop cleanup")
    except Exception as e:
        logger.debug(f"memory_guard stop: {type(e).__name__}: {e}")
    logger.info("memory_guard stopped")


# ═══ v15.7.1: التنظيف اليدوي من لوحة التحكم ═══════════════════════════
async def manual_cleanup(db: Any = None, monitors_ref: Any = None) -> Dict[str, Any]:
    """تنظيف يدوي خفيف عند الطلب من اللوحة — المسار الآمن فقط.

    يستخدم نسخة الحارس الحية إن كانت تعمل (نفس الكاشات التي يراها)،
    وإلا يبني نسخة مؤقتة خفيفة من المراجع المُمرّرة — الحارس قد لا
    يبدأ أصلاً على بيئة بلا psutil، والتنظيف اليدوي يبقى متاحاً.
    لا حلقة مراقبة تُنشأ ولا تُلغى هنا إطلاقاً.
    """
    g = _guard_instance
    if g is not None:
        return await g.manual_cleanup()
    temp = MemoryGuard(db, monitors_ref)
    return await temp.manual_cleanup()
