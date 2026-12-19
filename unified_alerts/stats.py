#!/usr/bin/env python3
"""
unified_alerts/stats.py — العدادات الموحدة (v12.0.0)

عدادات singleton لكل قرارات «التنبيه الموحد». تُقرأ من:
  - /health/full (عبر unified_snapshot)
  - لوحة التحكم (نفس اللقطة عبر dedup-style snapshot)
  - سجل الرصد الدوري

قواعد:
  - بلا I/O — زيادة العدادات عملية ذرّية في الـevent loop (نمط _inc_stat).
  - بلا استثناءات — snapshot يلتقط أي خلل ويعيد قاموساً صالحاً دائماً.
  - المفاتيح ثابتة دائماً (بلا مفاتيح مشروطة) لتوازن اللوحات.
"""

from __future__ import annotations

import threading
from typing import Any, Dict

# ═══ v12.1.0 ═══

_LOCK = threading.Lock()

# العدادات الأساسية — مفاتيح ثابتة (تظهر دائماً في snapshot حتى بصفر)
_BASE: Dict[str, int] = {
    # ══ v15.4.1 — بوابة الندرة عند لحظة الوصول (Arrival-Freshness) ══
    # إسقاطات عند الالتقاط — القديم لا يدخل الطابور أصلاً (تكلفة صفر)
    "stale_dropped_capture": 0,
    # هجر الطابور المرضي — حدث طازج عند الوصول تجاوز MAX_QUEUE_WAIT_SECONDS
    "stale_dropped_queue_wait": 0,
    # ══ v15.6.0 — السقف التكيفي ══
    # أحداث كانت ستُسقط بالسقف القياسي وأنقذها السقف التكيفي (تسلّم متأخر
    # بدل أبدًا) — مقياس القيمة المباشرة للسقف في /health/full
    "adaptive_wait_extension_used": 0,
    # بوابة العمر — إسقاطات في مرحلة pipeline (أقرب نقطة، قبل الإثراء)
    "stale_dropped_pipeline": 0,
    # بوابة العمر — إسقاطات في مرحلة send (الحدث اعتق في الطابور)
    "stale_dropped_send": 0,
    # أحداث بلا ختم زمني (msg_date_ts) — مرت فشل-آمن
    "age_missing_ts": 0,
    # أخطاء بوابة العمر (فشل-آمن: المسار مفتوح)
    "gate_errors": 0,
    # عقد البطاقة
    "card_valid": 0,
    "card_repaired": 0,
    "card_dropped": 0,
    "card_check_errors": 0,
    # الصيانة
    "queue_purged_startup": 0,
    "queue_purged_periodic": 0,
    # ══ v12.1.0 التزامن الصلب (claim/ack/recover) ══
    # أحداث استُرجعت من in-flight بعد انهيار (أعيدت للطابور ثم عولجت)
    "queue_recovered": 0,
    # صفوف in-flight تجاوزت محاولاتها → dead_letters (بصدق لا دورة أبدية)
    "queue_recovered_dead": 0,
    # تنبيهات أُعيد إرسالها فعلاً عبر مسار المسترد (كانت ستُفقد)
    "recovered_resend": 0,
    # أحداث مستردة وصلها إيصال تنبيه سابق (أُرسلت قبل الانهيار) — تخطٍّ صادق
    "recovered_dupe_skip": 0,
    # ══ v12.4.0 سد نافذة التكرار ══
    # أحداث مستردة فُحص إيصالها عند الإرسال (قبل فك الحجز) — إيصال موجود
    # → إسقاط صادق بلا إعادة إرسال (بوابة الإيصال قبل الفك)
    "recovered_dupe_skip_send": 0,
    # إيصالات كُتبت فوراً لحظة نجاح الإرسال (add_alert_immediate)
    "receipts_immediate": 0,
    # أخطاء ack/recover (فشل-آمن)
    "inflight_errors": 0,
    # ══ v12.1.0 سياسة الفلترة الموحدة ══
    "filter_ok": 0,
    "filter_too_short": 0,
    "filter_too_long": 0,
    "filter_invalid": 0,
    "policy_errors": 0,
    # ══ v15.5.0 Fresh-First Stability — تحكم الحمل ══
    # أحداث سقطت عند الالتقاط لأن الطابور تجاوز QUEUE_ADMISSION_MAX
    "capture_rejected_queue_full": 0,
    # v19.0.0: رفض FastGate المبكر قبل الطابور (لا يدخل طابور DB أصلاً)
    "capture_early_fast_rejected": 0,
    # عدّ transitions تخفيف الحمل (تشخيص /health/full)
    "fuzzy_degrade_on": 0,
    "fuzzy_degrade_off": 0,
    # ══ v17.5 موثوقية أزرار التنبيهات (الحزمة و — مواصفة §8) ══
    "delivery_full": 0,
    "delivery_partial": 0,
    "delivery_none": 0,
    "slot_sender_username": 0,
    "slot_sender_phone": 0,
    "slot_sender_tg_user": 0,
    "slot_sender_via_message": 0,
    "slot_sender_none": 0,
    "slot_group_invite": 0,
    "slot_group_public": 0,
    "slot_group_member_only": 0,
    "slot_group_none": 0,
    "reject_USER_BUTTON": 0,
    "reject_URL_BUTTON": 0,
    "reject_MARKUP_GENERIC": 0,
    "reject_PARSE_ENTITIES": 0,
    "reject_NOT_MEMBER": 0,
    "reject_RATE_LIMIT": 0,
    "reject_TRANSIENT": 0,
    "reject_PERMANENT": 0,
    "transport_bot_api": 0,
    "transport_bot_mtproto": 0,
    "transport_user_account": 0,
    "held_total": 0,
    "held_recovered": 0,
    "held_degraded": 0,
    "repair_ok": 0,
    "repair_fail": 0,
    "chat_username_known": 0,
    "chat_username_unknown": 0,
    "entity_resolve_fail": 0,
    "neg_cache_hit": 0,
    "membership_canary_ok": 0,
    "membership_canary_lost": 0,
    "delivery_retention_purged": 0,
    # ══ v18.3.0 بطاقة المشرفين (المرحلة ب) ══
    "supervisor_card_sent": 0,
    "supervisor_rows_errors": 0,
    "supervisor_cb_ok": 0,
    "supervisor_cb_denied": 0,
    "supervisor_cb_errors": 0,
    "supervisor_claimed": 0,
    "supervisor_classified": 0,
    "supervisor_rated": 0,
    "supervisor_blocked": 0,
    # ══ v18.4.0/18.4.1 بطاقة التنبيه (التوزيع المزدوج الكامل) ══
    # فشل 403 لوجهة الإدارة: قناة المشرفين (v18.4.1) أو خاص مشرف
    "admin_dm_403": 0,
    "admin_channel_403": 0,
}


class UnifiedAlertStats:
    """حاوية عدادات موحدة — نفس نمط AlertDeduplicator._stats."""

    def __init__(self) -> None:
        self._counters: Dict[str, int] = dict(_BASE)

    def inc(self, key: str, amount: int = 1) -> None:
        try:
            with _LOCK:
                self._counters[key] = self._counters.get(key, 0) + int(amount)
        except Exception:
            pass

    def snapshot(self) -> Dict[str, Any]:
        try:
            with _LOCK:
                base = dict(_BASE)
                base.update(self._counters)
                return base
        except Exception:
            return dict(_BASE)


_singleton = UnifiedAlertStats()


def get_unified_stats() -> UnifiedAlertStats:
    """يعيد singleton العدادات — مشترك بين كل المراقبين والوحدات."""
    return _singleton


def unified_snapshot() -> Dict[str, Any]:
    """لقطة قراءة-فقط لـ /health/full — لا ترمي استثناءات."""
    try:
        snap = _singleton.snapshot()
        snap["enabled"] = True
        snap["version"] = "12.4.0"
        # v15.4.1: دمج إعدادات البوابة الحية (الدلالة + الحدان) للعرض
        try:
            from unified_alerts.gate import get_alert_gate

            snap.update(get_alert_gate().snapshot())
        except Exception:
            pass
        return snap
    except Exception:
        out = dict(_BASE)
        out["enabled"] = False
        return out
