#!/usr/bin/env python3
"""
alert_delivery.py — محرك تسليم التنبيهات (مواصفة المالك §5 — الحزمة ج)
======================================================================

نقطة دخول واحدة deliver_alert(spec, ...) -> DeliveryReceipt تحل محل نداء
AlertBot.send المباشر في _send_alert، خلف ALERT_DELIVERY_V2:

* off    — لا تُستدعى أصلاً (المسار القديم حرفياً).
* shadow — الافتراضي: المخطط الجديد يعمل بجانب القديم ويسجّل الفروق
           ([DELIVERY-SHADOW] في monitors) بلا إرسال فعلي.
* on     — المحرك الجديد يرسل فعلاً ويكتب الإيصالات.

السلّم (مواصفة §5.4): (أ) Bot API ← (ب) عميل MTProto للبوت ← إمهال ←
(ج) بطاقة نصية عبر حسابات المستخدمين بروابط قابلة للنقر بلا أزرار —
(أ)+(ب) داخليتان في AlertBot.send (T1..T6 المثبتة)، و(ج) في مسار
الحسابات الاحتياطي القائم في monitors — deliver_alert ينسّق والسياسات
والإيصالات.

ميزانيات منفصلة (مواصفة §5.2 — عيب P7):
  rate_limit_waits ≤ 3 (كل انتظار ≤30ث) | transient_retries ≤ 3
  (0.5 ثم 1.5 ثم 4ث + jitter) | repair_resends ≤ 3 — لا عدّاد مشترك.

مصنّف الأخطاء و reach_class من alert_plan (الحزمة ب) — بلا إعادة تنفيذ.

v17.5 — إضافي فقط؛ كل السلوك خلف ALERT_DELIVERY_V2/ALERT_RECEIPTS_ENABLED.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

from alert_plan import (
    AlertSpec,
    classify_send_error,
    CLASS_NOT_MEMBER,
    CLASS_PERMANENT,
    CLASS_PARSE_ENTITIES,
    CLASS_RATE_LIMIT,
    CLASS_TRANSIENT,
    CLASS_URL_BUTTON,
    CLASS_USER_BUTTON,
    CLASS_MARKUP_GENERIC,
)

__version__ = "17.5.0"

# ══ حالات الـoutbox (مواصفة §5.8) ══
STATE_PLANNED = "PLANNED"
STATE_SENDING = "SENDING"
STATE_DELIVERED_FULL = "DELIVERED_FULL"
STATE_DELIVERED_PARTIAL = "DELIVERED_PARTIAL"
STATE_HELD_NO_BOT = "HELD_NO_BOT"
STATE_RETRY_WAIT = "RETRY_WAIT"
STATE_FAILED_FINAL = "FAILED_FINAL"

_DELIVERY_RETRY_AFTER_RE = re.compile(r"retry\s+after\s+(\d+)", re.IGNORECASE)
_FLOOD_WAIT_RE = re.compile(r"(?:flood|wait)\D{0,12}(\d+)", re.IGNORECASE)


def _cfg_val(name: str, default: Any) -> Any:
    try:
        from config import CFG
        return getattr(CFG, name, default)
    except Exception:
        return default


# ══ ذاكرة رفض tg://user?id (مواصفة §5.3 — USER_BUTTON) ══
# الخصوصية 6 ساعات / العابرة 5 دقائق (ALERT_TG_USER_BLOCK_TTL_*) —
# مرجعية مشتركة للقرار «هل tg://user?id مرشّح معقول لهذا المرسل الآن؟».
_tg_user_block_memory: Dict[str, Tuple[float, str]] = {}


def mark_tg_user_blocked(sender_id: Any, error_class: str) -> float:
    """تسجيل رفض tg://user?id لمرسل — يعيد ثانية انتهاء المنع."""
    try:
        if error_class == CLASS_USER_BUTTON:
            ttl = int(_cfg_val("ALERT_TG_USER_BLOCK_TTL_PRIVACY_S", 21600) or 21600)
        else:
            ttl = int(_cfg_val("ALERT_TG_USER_BLOCK_TTL_TRANSIENT_S", 300) or 300)
        until = time.time() + ttl
        _tg_user_block_memory[str(int(sender_id or 0))] = (until, error_class)
        return until
    except Exception:
        return time.time()


def tg_user_is_blocked(sender_id: Any) -> bool:
    try:
        entry = _tg_user_block_memory.get(str(int(sender_id or 0)))
        if not entry:
            return False
        until, _cls = entry
        if time.time() >= until:
            _tg_user_block_memory.pop(str(int(sender_id or 0)), None)
            return False
        return True
    except Exception:
        return False


# ══ الإيصال ══

@dataclass
class DeliveryReceipt:
    """إيصال تسليم مقروء آلياً — 100% من التنبيهات لها إيصال وسبب
    مقروء آلياً لأي تنبيه بلا أزرار (مواصفة §12)."""
    ok: bool = False
    state: str = STATE_FAILED_FINAL
    transport: str = "bot_api"
    tier: str = ""
    error_class: str = ""
    error_text: str = ""
    bot_message_id: Optional[int] = None
    buttons_delivered: int = 0
    delivered_keyboard: str = ""
    attempts: int = 0
    hold_ms: int = 0
    rate_limit_waits: int = 0
    transient_retries: int = 0
    degraded: bool = False
    degraded_reason: str = ""
    sender_button_state: str = ""
    group_button_state: str = ""
    view_button_state: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0.0

    def to_log_line(self, message_hash: str = "") -> str:
        state = self.state.replace("DELIVERED_", "")
        return (
            f"[DELIVERY] hash={message_hash} state={state} "
            f"transport={self.transport} tier={self.tier or '-'} "
            f"attempts={self.attempts} hold_ms={self.hold_ms} "
            f"err={self.error_class or '-'}"
        )


def _parse_retry_after(text: Any) -> Optional[int]:
    try:
        s = str(text or "")
        m = _DELIVERY_RETRY_AFTER_RE.search(s) or _FLOOD_WAIT_RE.search(s)
        if m:
            return max(1, min(3600, int(m.group(1))))
    except Exception:
        pass
    return None


# ══ v17.6 (المرحلة 3): التعلّم من الإنتاج — كتابة نتيجة المسار ══
# وسياق الروابط في DB بعد كل محاولة إرسال — فشل-آمن بالكامل: أي خطأ
# هنا لا يؤثر على التسليم ولا على الإيصال القائم (مواصفة §5 نقاط الربط).
async def _v176_record_db_outcomes(db: Any, spec: AlertSpec, data: Dict[str, Any], alert_bot: Any, error_class: str = "") -> None:
    if db is None:
        return
    # ── أ) نتيجة المسار الفعلي → sender_route_health ──
    try:
        outcomes = getattr(alert_bot, "last_route_outcomes", None) or {}
        sid = int(outcomes.get("sender_id") or getattr(spec.sender, "id", 0) or 0)
        if sid > 0:
            for _f in (outcomes.get("failed") or []):
                try:
                    _route, _err = (_f if isinstance(_f, tuple) else (str(_f), ""))
                    await db.record_sender_route_outcome(
                        sid, str(_route), False, error_class=str(_err or "")[:80])
                except Exception:
                    pass
            _ok_route = str(outcomes.get("ok") or "")
            if _ok_route and _ok_route not in ("none",):
                await db.record_sender_route_outcome(sid, _ok_route, True)
    except Exception as e:
        logger.debug(f"v176 route outcome record skipped: {type(e).__name__}")
    # ── ب) سياق الروابط الفعلي → alerts ──
    lc: Dict[str, Any] = {}
    try:
        lc = dict(getattr(alert_bot, "last_link_context", None) or {})
    except Exception:
        lc = {}
    try:
        fields: Dict[str, Any] = {"link_builder_version": "17.6"}
        if data.get("sender_type"):
            fields["sender_type"] = data.get("sender_type")
        if data.get("sender_chat_id") is not None:
            fields["sender_chat_id"] = data.get("sender_chat_id")
        if lc.get("contact_route"):
            fields["contact_route"] = lc.get("contact_route")
        if lc.get("contact_candidates") is not None:
            fields["contact_candidates_json"] = lc.get("contact_candidates")
        if lc.get("msg_link_kind"):
            fields["msg_link_kind"] = lc.get("msg_link_kind")
        if lc.get("msg_link_fallback"):
            fields["msg_link_fallback"] = lc.get("msg_link_fallback")
        if lc.get("group_link_fallback"):
            fields["group_link_fallback"] = lc.get("group_link_fallback")
        if lc.get("sender_type") and not fields.get("sender_type"):
            fields["sender_type"] = lc.get("sender_type")
        if lc:
            await db.update_alert_link_context(spec.message_hash, **fields)
    except Exception as e:
        logger.debug(f"v176 alert link context skipped: {type(e).__name__}")
    # ── ج) مسار التسليم → alert_deliveries (آخر محاولة) ──
    try:
        if lc:
            await db.update_alert_delivery_routes(
                spec.message_hash,
                contact_route=lc.get("contact_route") or None,
                link_kind=lc.get("msg_link_kind") or None,
                link_used=lc.get("link_used") or None,
                contact_error_class=(str(error_class or "")[:80] or None),
            )
    except Exception as e:
        logger.debug(f"v176 delivery routes skipped: {type(e).__name__}")


async def _optional_timeout_dup_check(bot_message_lookup, spec: AlertSpec) -> bool:
    """فحص مكرر اختياري بعد مهلة غامضة (مواصفة §5.3 TRANSIENT) — خلف
    ALERT_TIMEOUT_DUP_CHECK (افتراضي false): يبحث في آخر رسائل الهدف عن
    سطر «رابط الرساله» الفريد قبل إعادة الإرسال. يعيد True إن وُجدت
    رسالة مطابقة (فلا إعادة). bot_message_lookup هو callable متوفر من
    المستدعي (monitors) إن أمكن — بغيره لا فحص (False)."""
    if not bool(_cfg_val("ALERT_TIMEOUT_DUP_CHECK", False)):
        return False
    if bot_message_lookup is None:
        return False
    try:
        return bool(await bot_message_lookup(spec))
    except Exception as e:
        logger.debug(f"timeout dup-check skipped: {type(e).__name__}")
        return False


async def deliver_alert(
    spec: AlertSpec,
    *,
    alert_bot: Any,
    data: Dict[str, Any],
    analysis: Optional[Dict[str, Any]] = None,
    send_kwargs: Optional[Dict[str, Any]] = None,
    db: Any = None,
    account_name: str = "",
    dup_check: Any = None,
) -> DeliveryReceipt:
    """نقطة دخول التسليم الواحدة (مواصفة §5.1).

    يستدعي AlertBot.send (السلّم (أ)+(ب) الداخلي المثبت T1..T6) ويطبّق
    سياسات الأصناف بميزانيات منفصلة، ويكتب الإيصالات عند توفر db خلف
    ALERT_RECEIPTS_ENABLED، ويسجّل السطر الموحد [DELIVERY].
    """
    started = time.time()
    receipt = DeliveryReceipt(started_at=started)
    send_kwargs = dict(send_kwargs or {})
    rate_waits = 0
    transient_retries = 0
    attempts = 0
    max_total = 1 + 3 + 3  # إرسال أساسي + ميزانيتا الانتظار/التراجع

    async def _record_attempt(status: str, error_class: str = "", error_text: str = "") -> None:
        if db is None or not bool(_cfg_val("ALERT_RECEIPTS_ENABLED", False)):
            return
        try:
            await db.record_delivery_attempt(
                spec.message_hash,
                attempt_no=max(1, attempts),
                transport=receipt.transport, tier=receipt.tier,
                started_at=started, finished_at=time.time(),
                status=status[:30], error_class=error_class[:40],
                error_text=error_text[:500],
                bot_message_id=int(receipt.bot_message_id or 0),
                planned_keyboard=json.dumps(
                    (send_kwargs or {}).get("_planned_keyboard") or [],
                    ensure_ascii=False, separators=(",", ":"))[:2000],
                delivered_keyboard=receipt.delivered_keyboard[:2000],
                sender_button_state=receipt.sender_button_state[:30],
                group_button_state=receipt.group_button_state[:30],
                view_button_state=receipt.view_button_state[:30],
                degraded=receipt.degraded,
            )
        except Exception as e:
            logger.debug(f"delivery attempt record skipped: {type(e).__name__}")

    while attempts < max_total:
        attempts += 1
        receipt.attempts = attempts
        if alert_bot is None or not getattr(alert_bot, "enabled", False):
            receipt.state = STATE_HELD_NO_BOT
            receipt.transport = "none"
            receipt.degraded = True
            receipt.degraded_reason = "no_bot_transport"
            hold_s = int(_cfg_val("ALERT_BOT_HOLD_SECONDS", 180) or 180)
            receipt.hold_ms = int(hold_s * 1000)
            await _record_attempt("held", "NO_TRANSPORT", "alert_bot disabled")
            break
        try:
            ok, method, reason = await alert_bot.send(data, analysis, **send_kwargs)
        except Exception as e:
            ok, method, reason = False, None, f"{type(e).__name__}: {str(e)[:200]}"
        # v19.5.0: ختم قبول تيليجرام (قياس e2e) + انتظار صف PLANNED الموازي
        # قبل أي تسجيل لاحق يمسه.
        if ok:
            try:
                _m = data.setdefault("_lat", {})
                _m.setdefault("tg_ok", time.time())
            except Exception:
                pass
        _pt = data.get("_planned_task") if isinstance(data, dict) else None
        if _pt is not None:
            try:
                await asyncio.shield(_pt)
            except Exception:
                pass
        # ══ v17.6 (المرحلة 3): التعلّم من الإنتاج بعد كل محاولة — فشل-آمن ══
        _v176_cls, _ = classify_send_error(None, reason) if not ok else ("", "")
        try:
            await _v176_record_db_outcomes(db, spec, data, alert_bot, error_class=_v176_cls)
        except Exception as _v176_err:
            logger.debug(f"v176 db outcomes skipped: {type(_v176_err).__name__}")
        receipt.tier = str(getattr(alert_bot, "last_tier", "") or receipt.tier or "")
        receipt.transport = "bot_api"
        if ok:
            receipt.ok = True
            receipt.state = STATE_DELIVERED_FULL
            try:
                receipt.bot_message_id = int(
                    data.get("_alert_message_id")
                    or getattr(alert_bot, "last_alert_message_id", None) or 0
                ) or None
            except Exception:
                receipt.bot_message_id = None
            kb_raw = getattr(alert_bot, "last_delivered_keyboard", None)
            if kb_raw:
                receipt.delivered_keyboard = str(kb_raw)[:2000]
                try:
                    kb = json.loads(kb_raw)
                    receipt.buttons_delivered = sum(
                        len(row) for row in (kb or []) if isinstance(row, list))
                except Exception:
                    receipt.buttons_delivered = 0
            else:
                receipt.buttons_delivered = 0
            receipt.finished_at = time.time()
            await _record_attempt("ok", "", "")
            logger.info(receipt.to_log_line(spec.message_hash))
            return receipt

        # ── فشل → تصنيف وسياسة (مواصفة §5.3) ──
        error_class, marker = classify_send_error(None, reason)
        receipt.error_class = error_class
        receipt.error_text = str(reason or "")[:500]
        logger.warning(
            f"[DELIVERY] hash={spec.message_hash} attempt={attempts} "
            f"class={error_class} marker={marker} err={str(reason or '')[:120]}")

        if error_class == CLASS_RATE_LIMIT:
            retry_after = _parse_retry_after(reason) or (2 ** rate_waits)
            wait_s = min(max(1, retry_after), 30)
            if rate_waits < 3:
                rate_waits += 1
                receipt.rate_limit_waits = rate_waits
                logger.info(
                    f"[DELIVERY] rate-limit wait {wait_s}s (budget {rate_waits}/3) "
                    f"hash={spec.message_hash}")
                await asyncio.sleep(wait_s + random.uniform(0.1, 0.4))
                receipt.state = STATE_RETRY_WAIT
                await _record_attempt("retry", error_class, str(reason or ""))
                continue
            receipt.state = STATE_FAILED_FINAL
            await _record_attempt("failed", error_class, str(reason or ""))
            break

        if error_class == CLASS_TRANSIENT:
            dup_found = await _optional_timeout_dup_check(dup_check, spec)
            if dup_found:
                logger.info(
                    f"[DELIVERY] timeout dup-check: message already present in "
                    f"target — NOT resending hash={spec.message_hash}")
                receipt.ok = True
                receipt.state = STATE_DELIVERED_PARTIAL
                receipt.finished_at = time.time()
                await _record_attempt("verified_dup", error_class, "found_in_target")
                break
            if transient_retries < 3:
                delay = (0.5, 1.5, 4.0)[transient_retries]
                delay += random.uniform(0, 0.25)  # jitter
                transient_retries += 1
                receipt.transient_retries = transient_retries
                logger.info(
                    f"[DELIVERY] transient retry #{transient_retries} in {delay:.2f}s "
                    f"hash={spec.message_hash} ({str(reason or '')[:80]})")
                receipt.state = STATE_RETRY_WAIT
                await _record_attempt("retry", error_class, str(reason or ""))
                await asyncio.sleep(delay)
                continue
            receipt.state = STATE_FAILED_FINAL
            await _record_attempt("failed", error_class, str(reason or ""))
            break

        if error_class == CLASS_NOT_MEMBER:
            # الإصلاح الذاتي الحالي + الانتقال إلى الإمهال (مواصفة §5.3/§5.5)
            try:
                heal = getattr(alert_bot, "_notify_membership_lost", None)
                if heal is not None:
                    await heal()
            except Exception as e:
                logger.debug(f"membership heal trigger skipped: {type(e).__name__}")
            hold_s = int(_cfg_val("ALERT_BOT_HOLD_SECONDS", 180) or 180)
            receipt.state = STATE_HELD_NO_BOT
            receipt.degraded = True
            receipt.degraded_reason = "membership_lost"
            receipt.hold_ms = int(hold_s * 1000)
            receipt.finished_at = time.time()
            await _record_attempt("held", error_class, str(reason or ""))
            logger.warning(receipt.to_log_line(spec.message_hash))
            return receipt

        # USER_BUTTON / URL_BUTTON / MARKUP_GENERIC / PARSE_ENTITIES /
        # PERMANENT — سلالم الإصلاح الداخلية المثبتة (BUTTON_USER_* ladder
        # + t.me-only sanitize + card repair) نفدت عند وصول الفشل هنا؛
        # خارجياً: تسجيل صنف + ذاكرة رفض tg_user + فشل نهائي صادق.
        if error_class == CLASS_USER_BUTTON and spec.sender.id:
            try:
                if "PRIVACY" in str(reason or "").upper():
                    mark_tg_user_blocked(spec.sender.id, CLASS_USER_BUTTON)
                else:
                    mark_tg_user_blocked(spec.sender.id, CLASS_TRANSIENT)
            except Exception:
                pass
        receipt.state = STATE_FAILED_FINAL
        receipt.finished_at = time.time()
        await _record_attempt("failed", error_class, str(reason or ""))
        logger.error(receipt.to_log_line(spec.message_hash))
        return receipt

    receipt.finished_at = time.time()
    return receipt


async def finalize_receipt(
    receipt: DeliveryReceipt,
    *,
    db: Any,
    message_hash: str,
    record_stats: bool = True,
) -> None:
    """إنهاء حالة صف PLANNED وفق الإيصال (HELD/RETRY تُحدَّث هنا —
    إرسال ناجح يُنهى عبر add_alert_immediate في مسار الإيصال القائم)."""
    if db is None or not bool(_cfg_val("ALERT_RECEIPTS_ENABLED", False)):
        return
    if receipt.state in (STATE_HELD_NO_BOT, STATE_RETRY_WAIT):
        try:
            hold_s = int(_cfg_val("ALERT_BOT_HOLD_SECONDS", 180) or 180)
            await db.finalize_alert_delivery(
                message_hash,
                delivery_state=receipt.state,
                final_transport=receipt.transport,
                bot_message_id=receipt.bot_message_id,
                buttons_delivered=receipt.buttons_delivered,
                last_error_class=receipt.error_class or None,
                attempts_delta=0,
            )
        except Exception as e:
            logger.debug(f"finalize receipt (hold) skipped: {type(e).__name__}")
    elif receipt.state == STATE_FAILED_FINAL:
        try:
            await db.finalize_alert_delivery(
                message_hash,
                delivery_state=STATE_FAILED_FINAL,
                final_transport=receipt.transport,
                bot_message_id=receipt.bot_message_id,
                buttons_delivered=receipt.buttons_delivered,
                last_error_class=receipt.error_class or None,
            )
        except Exception as e:
            logger.debug(f"finalize receipt (failed) skipped: {type(e).__name__}")


# ══ v19.6.1: معالجة صف الـoutbox بأمان (إصلاح عامل إعادة التسليم) ═══════

OUTBOX_EXPIRED = "OUTBOX_EXPIRED"
HOLD_EXPIRED_NO_BOT = "HOLD_EXPIRED_NO_BOT"


def _bot_available(alert_bot: Any) -> bool:
    return bool(alert_bot is not None and getattr(alert_bot, "enabled", False)
                and getattr(alert_bot, "membership_ok", None) is not False)


async def process_outbox_row(
    row: Dict[str, Any],
    *,
    db: Any,
    alert_bot: Any,
    grace_s: float,
    max_age_s: float,
    now: Optional[float] = None,
) -> str:
    """صف مسحوب من الـoutbox (claim_alerts_for_delivery) → نتيجة مقروءة.

    الترتيب مقصود:
    1. صف أقدم من max_age_s لا يُرسل أبداً: FAILED_FINAL بسبب مقروء وقابل
       لإعادة الإرسال من اللوحة (التنبيه المتأخر ضار — معيار المالك؛ كان صف
       واحد عالقاً 3 أيام وسيُرسل للقناة لو أُصلح الاستيراد وحده).
    2. PLANNED ضمن عمر الأمان: يُعاد PLANNED كما كان (المسار المتزامن حي).
    3. HELD_NO_BOT والبوت غائب: يُعاد HELD_NO_BOT ويُنتظر حتى انتهاء العمر.
    4. غير ذلك: تسليم عبر deliver_alert بالمواصفة المحفوظة.
    الحالة السابقة تُقرأ من `_prev_state` (السحب يحوّلها إلى SENDING).
    """
    msg_hash = str(row.get("message_hash") or "")
    if not msg_hash:
        return "skip_no_hash"
    now = time.time() if now is None else float(now)
    prev = str(row.get("_prev_state") or row.get("delivery_state") or "")
    try:
        age = now - float(row.get("timestamp") or 0.0)
    except Exception:
        age = float("inf")
    bot_ok = _bot_available(alert_bot)

    if age > float(max_age_s):
        err = HOLD_EXPIRED_NO_BOT if (prev == STATE_HELD_NO_BOT and not bot_ok) else OUTBOX_EXPIRED
        await db.finalize_alert_delivery(
            msg_hash, delivery_state=STATE_FAILED_FINAL,
            final_transport="none", last_error_class=err)
        logger.warning(
            f"[DELIVERY] hash={msg_hash} state=FAILED_FINAL err={err} "
            f"age={age:.0f}s prev={prev or '-'} — not sent (stale > {float(max_age_s):.0f}s); "
            f"resendable from dashboard")
        return "expired"

    if prev == STATE_PLANNED and age < float(grace_s):
        await db.finalize_alert_delivery(
            msg_hash, delivery_state=STATE_PLANNED, final_transport=None,
            last_error_class=row.get("last_error_class") or None)
        return "planned_in_grace"

    if prev == STATE_HELD_NO_BOT and not bot_ok:
        await db.finalize_alert_delivery(
            msg_hash, delivery_state=STATE_HELD_NO_BOT,
            final_transport=row.get("final_transport") or None,
            last_error_class=row.get("last_error_class") or None)
        return "held_waiting"

    spec: Optional[AlertSpec] = None
    spec_raw = await db.get_alert_spec(msg_hash)
    if spec_raw:
        spec = AlertSpec.from_json(spec_raw)
    if spec is None:
        spec = AlertSpec(message_hash=msg_hash)
    elif not getattr(spec, "message_hash", ""):
        import dataclasses as _dc
        spec = _dc.replace(spec, message_hash=msg_hash)
    data = {k: v for k, v in row.items() if k != "_prev_state"}
    receipt = await deliver_alert(
        spec,
        alert_bot=alert_bot,
        data=data,
        analysis=None,
        send_kwargs=dict(
            msg_link=row.get("msg_link") or None,
            group_link=row.get("group_link") or None,
            chat_username=row.get("chat_username") or None,
            sender_username=row.get("sender_username") or None,
        ),
        db=db,
        account_name="outbox",
    )
    if receipt.ok:
        await db.finalize_alert_delivery(
            msg_hash,
            delivery_state=STATE_DELIVERED_FULL,
            final_transport=receipt.transport,
            bot_message_id=receipt.bot_message_id,
            buttons_delivered=receipt.buttons_delivered,
        )
        return "delivered"
    # HELD/RETRY/FAILED تُكتب كما هي (كان HELD يبقى SENDING حتى انتهاء القفل)
    await finalize_receipt(receipt, db=db, message_hash=msg_hash)
    return f"not_delivered_{str(receipt.state or '').lower()}"
