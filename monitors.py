#!/usr/bin/env python3
"""
monitors.py – Account Monitor v15.6.0 (v9.10.0 LINE, aligned to the v15.0 stack)

v15.6.0 — Concurrent Gate (طلب المالك: «الفلترة بشكل متزامن — سرعة وكفاءة
  ودقة والتقاط الرسائل من البوتات»):
  * _validate_event: فحوص DB الخمسة (blocked_sender/blocked_chat/
    sources_scope/antispam) كانت جولات متتابعة 0.4-1.2s لكل رسالة على
    Supabase — الآن asyncio.gather واحدة (~جولة DB واحدة). القرارات
    والإحصاءات وترتيبها وعدّ الاستعلامات مطابقة للأصل حرفياً، والفشل
    ينتشر كالسابق إلى DLQ.
  * التقاط البوتات (v15.0) يبقى معياراً: CAPTURE_FROM_BOTS=true افتراضي،
    وبوابة event_sender_gate تلتقط بوتات خارجية وتتخطى هويتنا الذاتية
    فقط، وFAST_CAPTURE_ENABLED (احفظ أولاً ضد بوتات الحذف) افتراضه true
    في الكود وrender.yaml — قيمة env=false على Render تتجاوزهما.

v15.0.0 — Instant Capture (طلب المالك: «الالتقاط حتى من البوتات + استقبال فوري»):
  * CAPTURE_FROM_BOTS=true (افتراضي): رسائل البوتات الأخرى تُلتقط الآن
    مثل أي مرسل. الحارس القديم `sender.bot → return` أُزيل من المعالج
    واستُبدل ببوابة event_sender_gate(): هوية ذاتية → تخطٍّ (حاجز
    الصدى الذاتي)، بوت خارجي → التقاط. الحارس الثاني باقٍ في
    _validate_event (echo guard البطاقات + is_self_sender + activity).
  * التقاط input_sender في المسار الحرج صار خلفياً (spawn_bg) — كان
    await بسقف 0.5s يعطّل استقبال أحداث الحسابات الأخرى على الكيانات
    الباردة. سلّم الذكر عند الإرسال يملك بدائل جاهزة — صفر فقدان وظيفة.
  * _event_to_dict: input_sender من الكاش حصراً (خاصية بلا شبكة)،
    والجلب البارد للمرسل + input بالتوازي (asyncio.gather) بسقوفين
    قابلين للضبط CAPTURE_SENDER_TIMEOUT_S=0.4 / CAPTURE_INPUT_TIMEOUT_S=0.25.
    أسوأ حالة 0.4s بدل 0.95s+0.5s متتالية سابقاً — والحالة المخزنة
    (الغالبية) صفر انتظار شبكي.

v14.5.2 (طلب المستخدم — توسيع وسائل الوصول للمرسل):
  * _send_alert() now passes TWO new optional parameters to
    contact_target.resolve_contact_target():
        phone                — data["sender_phone"] (raw phone number)
        temporary_link_url   — a https://t.me/+<token> URL fetched via
                               sender_resolver.sender_intel.export_temporary_link()
                               (which uses contacts.exportContactToken under the hood).
    The contact_target v14.5.2 prioritizes:
        username > temporary_link > phone > openmessage > user_id > none
    so the alert's "مراسلة" button works even when the sender has no
    username AND hides their phone — via a Telegram-official temporary
    link (expires server-side ~7 days, cached in-process 6 hours to
    eliminate redundant API calls across alerts and accounts).
  * The temporary-link fetch is gated on "no username in ANY source"
    (nav_sender_username OR sender_username OR data["sender_username"]).
    When a username exists, the fetch is skipped entirely — zero API
    cost, zero added latency for the common case.
  * Failure-safe: any error from export_temporary_link() is swallowed
    (returns None), and the priority ladder falls through to the next
    option. The alert is NEVER dropped or delayed by this addition.

v14.5.1 (سابق — correction pass):
  * _is_current_card_header matches SENDER_LABEL from contact_target
    v14.5.1 (which emits "المرسل: " — the B_Bot line was removed per
    user request, see contact_target v14.5.1). The check now accepts
    all three historical shapes:
        v14.5.1+      المرسل: ... (B_Bot hidden)
        v11.2-14.5.0  B_Bot\nالمرسل: ...
        pre-v12       المرسل: ... (no bot line ever)
  * _enrich_sender_via_resolver unwraps ResolveResult.entity (was
    treated as a raw User; all fields ended up None).
  * Both _enrich_sender_via_resolver and _spawn_recovery_task project
    extract_sender() output into event_data's "sender_<key>" keys
    (was calling meta_to_contact_fields on data that lacked those keys).
  * build_telegram_links validates usernames before building.
  * _send_alert returns bool explicitly.
  * Removed Button from telethon import.
  * Text-artifact regexes compiled once at class definition.

The v9.x – v11.x changelog that follows is preserved verbatim — every
behavior documented there still holds.

──────────────────────────────────────────────────────────────────────
Account Monitor v9.10.0 (STABLE 24/7 EDITION, HARDENED + FAST CAPTURE + SENDER INTELLIGENCE + CROSS-ACCOUNT DEDUP + DYNAMIC BUTTONS)
- إصلاح تدوير الجلسة (إعادة تسجيل المعالج)
- تحسين إعادة الاتصال واكتشاف العميل الميت
- دعم كامل لـ IntentEngine

v9.7 (this pass) — targeted reliability fixes, monitors.py ONLY:
  * DeadLetterQueue._retry now genuinely re-submits failed events through the
    existing processing pipeline instead of sleeping and discarding them.
  * FloodWaitError is now honored using the exact Telegram-provided wait
    duration, gated per-account via the existing CircuitBreaker (no global
    lock, no guessed durations, no stacking).
  * Media events no longer run their full pipeline synchronously inside the
    Telethon event handler; they are offloaded to a tracked background task
    bounded by the existing pipeline semaphore, so the handler stays light
    and subsequent events for the same account are not blocked.
  * _rotate_session now reuses the exact same TelegramClient configuration
    as connect() (timeout / retries / auto_reconnect / device metadata),
    connects+authorizes the new client before tearing down the old one, and
    is guarded by the existing connection lock to avoid overlapping clients.
  * All background tasks created by this module (DLQ retries, media
    offloading) are tracked in bounded sets, have their exceptions captured
    via done-callbacks, and are cancelled/awaited cleanly on disconnect().
  * Previously silent `except Exception: pass` blocks now log at DEBUG/
    WARNING without ever logging session strings, API hashes, or tokens.

v9.7.1 (this fix) — alert gating fix:
  * Alerts are now sent ONLY when the filter's final decision is "accept".
    Previously `_analyze_and_alert` used `analysis.get("valid")`, which could
    be True even for "review" decisions, causing false alerts for generic
    short messages like "ابي" or "بنات". Now we explicitly check
    `decision == "accept"` in addition to `valid`.

v9.8 (this fix) — Fast Capture: protection against deletion bots:
  * المبدأ: "احفظ أولاً، حلل ثانياً". Admin deletion bots can remove a group
    message within milliseconds of it being posted. If our own processing
    (queue handoff, DB writes, filter analysis, any later re-fetch) is ever
    interrupted, the text would be gone. FastCaptureBuffer now persists the
    raw text SYNCHRONOUSLY (zero awaits) as the first pipeline step after
    the cheap sync early-return checks, keyed by (chat_id, msg_id) with a
    TTL + maxsize cap.
  * A MessageDeleted handler claims each deletion notice exactly once
    (shared buffer across all account clients), logs the captured text for
    diagnostics, and — if the message was never handed to the normal
    pipeline (handler crash between capture and add_to_queue) — re-submits
    a rebuilt event through the standard pipeline, where the existing
    message_hash dedup guarantees no duplicate alerts.
  * Fallback at alert time: if the pipeline's copy of the text is empty but
    the capture holds it, the captured text is used (length-bounded).
  * Gated by CFG.FAST_CAPTURE_ENABLED (env FAST_CAPTURE_ENABLED, default
    false; production rollout sets true in Render env — documented kill
    switch). Buffer sizing via CAPTURE_BUFFER_SIZE / CAPTURE_TTL_SECONDS.

v9.9 (this pass) — Sender Intelligence / Sender Contact Resolver:
  * Backend-ONLY enrichment layer (sender_resolver.py). The alert contract
    is untouched.
  * FastCaptureBuffer entries now also carry the full sender snapshot.
  * _event_to_dict() keeps every existing key with the same values and
    ADDS sender_* metadata keys (additive, backward compatible).
  * Recovery/DLQ rebuilt events now reuse the captured sender fields and
    fall back to sender_contacts in the DB — they NEVER blank sender data
    to None when the original values exist.

v9.10 (this pass) — Cross-Account Dedup + Dynamic Alert Buttons:
  * منع تكرار التنبيهات بالكامل (dedup.py): same sender + same text =
    one alert, cross-account, in-memory LRU + DB alert_dedup table.
  * Dedup claim is released on every failure path so DLQ retries work.

See the accompanying engineering report for the full list of changes,
the retry_count propagation fix (process_event_from_queue / _send_alert),
and documented FOLLOW-UP items for other files.
"""
from __future__ import annotations
import asyncio
import html
import json
import os
import re
import secrets
import time
from collections import defaultdict, deque, OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Set
from cachetools import LRUCache, TTLCache
import copy
# v19.6.0: تحليل الالتقاط يُعاد استخدامه في _analyze_and_alert (مفتاح chat,msg)
_PRE_ANALYSIS: TTLCache = TTLCache(maxsize=4096, ttl=300)
import latency_probe as _lp  # v19.6.0: قياس المسار الحرج فقط
import hotpath as _hp  # v19.6.0: مفتاح المسار الحرج
from loguru import logger
from telethon import TelegramClient, events
from telethon.errors import (
    FloodWaitError,
    SessionPasswordNeededError,
    AuthKeyDuplicatedError,
    ChatWriteForbiddenError,
    ChannelPrivateError,
    UserBannedInChannelError,
)
try:
    # v18.0.1: حساب مجمّد (frozen) — GetParticipantRequest ممنوع له
    # ويُرفع FrozenMethodInvalidError؛ نلتقطه لتفعيل فحص العضوية البديل.
    from telethon.errors import FrozenMethodInvalidError
except Exception:  # pragma: no cover — telethon قديم بلا هذا الخطأ
    class FrozenMethodInvalidError(Exception): pass
try:
    # v10.4: RPC errors raised when a mention InputUser is not valid for
    # the SENDING account — the mention ladder advances immediately.
    from telethon.errors import UserIDInvalidError, EntityMentionUserInvalidError
except Exception:  # pragma: no cover — extremely old Telethon fallback
    class UserIDInvalidError(Exception): pass
    class EntityMentionUserInvalidError(Exception): pass
_MENTION_INVALID_ERRORS = (UserIDInvalidError, EntityMentionUserInvalidError)
from telethon.tl.types import (
    MessageMediaPhoto,
    MessageMediaDocument,
    MessageMediaWebPage,
    InputPeerChannel,
    InputPeerUser,
    InputPeerUserFromMessage,
    InputUser,
    # v10.7: sender-type detection + post-send mention verification
    Channel as TgChannel,
    User as TgUser,
    MessageEntityMentionName,
)
from config import CFG, InputSanitizer, fast_hash, BOT_VERSION
from filter_engine import FILTER_ENGINE_VERSION
from task_util import spawn_bg
from database import EnhancedDatabase, MessageRecord, AlertRecord, DeadLetterRecord
from filter_engine import EnhancedFilter
from dedup import content_fingerprint, get_deduplicator, normalize_for_fingerprint
from similarity import get_similarity_gate
from unified_alerts.decision_trace import trace as _dtrace
from antispam import get_antispam
from unified_alerts import get_alert_gate, validate_and_repair_card
# v15.1.0: مفاتيح التشغيل الجارية للوحة (فحص ذاكرة صفرية التكلفة في المسار
# الحرج — dashboard.state بلا aiohttp/telethon/DB فاستيراده خفيف دائماً)
from dashboard.state import DASH as _DASH
# v17.7: مدقق شكل اليوزرنيم الموحد من طبقة الوصول (regex المواصفة)
from link_access_db import is_valid_username as _la_is_valid_username  # noqa: E402
from sender_resolver import (
    extract_flat as _sender_extract_flat,
    extract_sender as _sender_extract,
    meta_to_contact_fields as _sender_meta_to_contact,
    sender_intel,
    account_hash_store,
    mention_negative,
    build_mention_entities as _build_mention_entities,
    input_user_from_input_peer as _input_user_from_input_peer,
    input_user_from_message_context as _input_user_from_message_context,
    get_mention_intel_snapshot,
)
from nav_resolver import nav_resolver as _nav_resolver
from nav_resolver import is_valid_username as _nav_valid_username
# v17.0.0: المصدر الوحيد لروابط تيليجرام — build_telegram_links غلاف فقط
from message_context import (  # noqa: E402
    build_group_root_url as _mc_build_group_root_url,
    build_group_urls as _mc_build_group_urls,
    clean_candidate_username as _mc_clean_username,
)
from nav_resolver import private_supergroup_inner_id as _nav_inner_id
from nav_resolver import harden_sender_anchor as _nav_harden_anchor
from alert_bot import build_alert_buttons as _mc_build_alert_buttons
from alert_bot import build_alert_html as _build_alert_v108
from contact_target import (
    resolve_contact_target as _resolve_contact_target,
    log_sender_resolution as _log_sender_resolution,
    metric_inc as _contact_metric,
    BOT_NAME_LINE as _CARD_BOT_NAME_LINE,
    SENDER_LABEL as _SENDER_LABEL,
)
from reply_fix import get_reply_fixer as _get_reply_fixer

_SELF_SENDER_IDS: set = set()


def register_self_sender(sender_id) -> bool:
    if isinstance(sender_id, bool):
        return False
    try:
        sid = int(sender_id)
    except (TypeError, ValueError):
        return False
    if isinstance(sender_id, float) and float(sender_id) != float(sid):
        return False
    if sid <= 0:
        return False
    _SELF_SENDER_IDS.add(sid)
    return True


def is_self_sender(sender_id) -> bool:
    try:
        return int(sender_id or 0) in _SELF_SENDER_IDS
    except Exception:
        return False


# ══ v15.3.0 (طلب المالك — «إخفاء B_bot من بطاقة التنبيهات بالكامل») ══
# هوية القناة الهدف نفسها لا تصلح مصدر تنبيه أبداً: أي حدث داخل القناة
# الهدف أو منسوب إليها (نشر يدوي، تنبيهات النظام، صدى البطاقات) يُسقط
# مبكراً — فلا يُبنى تنبيه تظهر هوية «اسم القناة الهدف» في بطاقته.
# المطابقة توحّد الصيغ (-100… / المجرّد) كي تغطي كل العملاء (Telethon
# يعيد المعرّفات بصيغتين حسب الإصدار والسياق).
def _target_identity_match(pid) -> bool:
    """هل هذا المعرّف هو هوية القناة الهدف بأي صيغة؟ (بلا I/O، فشل-آمن)

    معرّفات القنوات/المجموعات سالبة (-100…) ومعرّفات المستخدمين موجبة —
    الرفض هنا للقيم غير الصالحة (0/None/غير رقمي) فقط، والصيغ تُوحَّد
    بإزالة البادئة -100 من الطرفين قبل المقارنة.
    """
    try:
        v = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if v == 0:
        return False
    try:
        t = int(getattr(CFG, "TARGET_GROUP_ID", 0) or 0)
    except Exception:
        return False
    if t == 0:
        return False
    if v == t:
        return True
    vs, ts = str(v), str(t)
    if vs.startswith("-100"):
        vs = vs[4:]
    if ts.startswith("-100"):
        ts = ts[4:]
    return bool(vs) and vs == ts


def event_sender_gate(sender_id, sender=None, chat_id=None) -> bool:
    """v15.0 — بوابة هوية المرسل في معالج الأحداث (قابلة للاختبار الوحدوي).

    يعيد True عند «تخطي» الحدث، False عند «الالتقاط»:
      * هوية ذاتية (بوت التنبيهات/حسابات المراقبة المسجلة) → تخطٍّ
        (حاجز حلقة الصدى الذاتي — v11.5.2).
      * v15.3.0: هوية القناة الهدف (كمرسِل أو كمحادثة) → تخطٍّ — رسائل
        القناة الهدف نفسها لا تولّد تنبيهات إطلاقاً (طلب المالك).
      * رسائل البوتات الأخرى → **التقاط** (طلب المالك v15.0 — كانت تُهمل
        كلياً قبلاً). التبديل اليدوي CAPTURE_FROM_BOTS=false يستعيد
        السلوك القديم داخل هذه الدالة أيضاً.
      * المرسلون الآخرون (مستخدمون/قنوات مجهولة) → التقاط.
    بلا I/O وبلا استثناءات — فشل-آمن دائماً نحو الالتقاط.
    """
    if chat_id is not None and _target_identity_match(chat_id):
        return True
    try:
        sid = int(sender_id or 0)
    except Exception:
        sid = 0
    if sid and (is_self_sender(sid) or _target_identity_match(sid)):
        return True
    if not bool(getattr(CFG, "CAPTURE_FROM_BOTS", True)):
        if sender is not None and bool(getattr(sender, "bot", False)):
            return True
    return False


# ═══════════════════════════════════════════════════════════════════════
# ══ v18.6 محوّل تنبيهات بوتات الطلبات الثلاثة (طلب المالك — «اريده ايضا
#    يحول تنبيهات هذه البوتات الثلاثه قناة التنبيهات فور وصولها») ══
# البوتات الثلاثة المسمّاة في رسالة النشاط «انظر : بوت Engazz - S-bot -
# طلبات» تُراقَب الآن مباشرة: أي رسالة تصل من أحدها إلى أي حساب مراقَب
# تُبنى بطاقتها وتُرسل فوراً إلى قناة التنبيهات عبر AlertBot (Bot API) —
# خارج طابور الفلترة كلياً. كل الدوال هنا بلا I/O وقابلة للاختبار
# الوحدوي، وفشل المحوّل لا يمسّ مسار التنبيهات الأساسي إطلاقاً (فشل-آمن).
# ═══════════════════════════════════════════════════════════════════════

_RIYADH_TZ = timezone(timedelta(hours=3))  # الرياض: UTC+3 بلا توقيت صيفي
_BOTS_RELAY_TEXT_MAX = 3000               # اقتطاع نص الرسالة في البطاقة
_BOTS_RELAY_DEDUP_MAX = 4096              # سقف ذاكرة الكتم قبل التنظيف
_BOTS_RELAY_DEDUP: Dict[Tuple[int, str], float] = {}

# علامات الاتجاه/العرض + محارف لا تُرى — نفس فكرة تطبيع is_activity_message
_RELAY_ZW_RE = re.compile(r"[\u200b\u200c\u200d\u200e\u200f\u2066-\u2069\ufeff]")


def normalize_relay_name(value) -> str:
    """تطبيع اسم عرض/يوزر للمطابقة: بلا علامات اتجاه، بلا حالة، بلا مسافات زائدة."""
    try:
        s = _RELAY_ZW_RE.sub("", str(value or ""))
    except Exception:
        return ""
    return s.replace("\u00a0", " ").strip().lower()


def parse_bots_relay_spec(raw) -> Dict[str, Set[str]]:
    """يفكّ قائمة البوتات المراقَبة من BOTS_RELAY_BOTS إلى ثلاث مجموعات مطابقة.

    الصيغ المدعومة لكل عنصر (الفاصلة «,» فاصلة):
      * id:123456   → مطابقة بالمعرّف الرقمي مباشرة (>0 فقط)
      * @username   → مطابقة بيوزر البوت حصراً (تُخزّن بلا @ وبلا حالة)
      * اسم عرض     → يُطابق first_name/title بعد التطبيع؛ والكلمة اللاتينية
                      الصرفة (بلا @) تُضاف أيضاً لليوزرات — قبول الصيغتين.
    قائمة فارغة أو None → مواصفة فارغة (المحوّل لا يطابق شيئاً — فشل-آمن).
    """
    ids: Set[str] = set()
    usernames: Set[str] = set()
    names: Set[str] = set()
    for token in str(raw or "").split(","):
        t = token.strip()
        if not t:
            continue
        low = t.lower()
        if low.startswith("id:"):
            tid = t[3:].strip().lstrip("@")
            if tid.isdigit() and int(tid) > 0:
                ids.add(str(int(tid)))
            continue
        u = t.lstrip("@").strip() if t.startswith("@") else ""
        if u and re.fullmatch(r"[A-Za-z0-9_]{2,64}", u):
            usernames.add(u.lower())
            continue
        n = normalize_relay_name(t)
        if n:
            names.add(n)
            # الكلمة اللاتينية الصرفة قد تكون يوزراً بلا @ — قَبِل الصيغتين
            if re.fullmatch(r"[A-Za-z0-9_]{2,64}", n):
                usernames.add(n)
    return {"ids": ids, "usernames": usernames, "names": names}


_BOTS_RELAY_SPEC: Optional[Tuple[str, Dict[str, Set[str]]]] = None


def _bots_relay_spec() -> Dict[str, Set[str]]:
    """مواصفة البوتات المراقَبة مع كاش مربوط بنص env (تغيير CFG يُحدّث الكاش)."""
    global _BOTS_RELAY_SPEC
    raw = str(getattr(CFG, "BOTS_RELAY_BOTS", "") or "")
    cached = _BOTS_RELAY_SPEC
    if cached is not None and cached[0] == raw:
        return cached[1]
    spec = parse_bots_relay_spec(raw)
    _BOTS_RELAY_SPEC = (raw, spec)
    return spec


def bots_relay_match(sender, sender_id) -> Optional[str]:
    """هل هذا المرسل أحد بوتات الطلبات المراقَبة؟ يعيد وسم البوت أو None.

    ترتيب المطابقة: المعرف الرقمي ← اليوزر ← اسم العرض. بلا I/O وبلا
    استثناءات — None عند أي شك (فشل-آمن نحو عدم التحويل).
    """
    if not bool(getattr(CFG, "BOTS_RELAY_ENABLED", True)):
        return None
    spec = _bots_relay_spec()
    if not (spec["ids"] or spec["usernames"] or spec["names"]):
        return None
    try:
        sid = int(sender_id or 0)
    except Exception:
        sid = 0
    if sid > 0 and str(sid) in spec["ids"]:
        return f"id:{sid}"
    if sender is None:
        return None
    u = str(getattr(sender, "username", "") or "").strip().lstrip("@").lower()
    if u and u in spec["usernames"]:
        return f"@{u}"
    raw_name = getattr(sender, "first_name", None) or getattr(sender, "title", None)
    n = normalize_relay_name(raw_name)
    if n and n in spec["names"]:
        return str(raw_name) if raw_name else n
    return None


def bots_relay_dedup_check(bot_id, text_norm: str, ttl_seconds: int, now: Optional[float] = None) -> bool:
    """كتم التكرار الفوري للمحوّل — True يعني «مكرر، سُكِت».

    المفتاح = (معرّف البوت، النص المطبّع المقتطع) — يكتم نسخ البوت الواحدة
    المتطابقة عبر حسابات المراقبة المتعددة داخل المهلة (بوتات الطلبات تبثّ
    نفس الطلب لكل الحسابات المسجلة). ttl_seconds<=0 يعطّل الكتم. بلا قفل:
    الكتابة ذرّية عملياً تحت GIL والوظيفة تحسين تجميلي لا عقد صحة.
    """
    ttl = int(ttl_seconds or 0)
    if ttl <= 0:
        return False
    ts = float(now if now is not None else time.time())
    try:
        bid = int(bot_id or 0)
    except Exception:
        bid = 0
    key = (bid, str(text_norm or "")[:512])
    last = _BOTS_RELAY_DEDUP.get(key)
    if last is not None and (ts - last) < ttl:
        return True
    _BOTS_RELAY_DEDUP[key] = ts
    if len(_BOTS_RELAY_DEDUP) > _BOTS_RELAY_DEDUP_MAX:
        cutoff = ts - ttl
        for k in [k for k, v in _BOTS_RELAY_DEDUP.items() if v < cutoff]:
            _BOTS_RELAY_DEDUP.pop(k, None)
        # ما زال فوق السقف → أسقط الأقدم حتى تحت السقف (المكتوم النشط يبقى)
        if len(_BOTS_RELAY_DEDUP) > _BOTS_RELAY_DEDUP_MAX:
            overflow = len(_BOTS_RELAY_DEDUP) - _BOTS_RELAY_DEDUP_MAX
            for k, _ in sorted(_BOTS_RELAY_DEDUP.items(), key=lambda kv: kv[1])[:overflow]:
                _BOTS_RELAY_DEDUP.pop(k, None)
    return False


def riyadh_time_str(ts: Optional[float] = None) -> str:
    """ساعة الرياض (UTC+3) بصيغة HH:MM:SS — بلا اعتماد tzdata خارجي."""
    try:
        if ts is None:
            dt = datetime.now(tz=_RIYADH_TZ)
        else:
            dt = datetime.fromtimestamp(float(ts), tz=_RIYADH_TZ)
        return dt.strftime("%H:%M:%S")
    except Exception:
        return "--:--:--"


def build_bots_relay_card_html(
    bot_label: str,
    bot_username: str,
    text: str,
    account_name: str,
    msg_ts: Optional[float] = None,
) -> str:
    """بناء بطاقة التحويل الفوري (HTML) — بلا I/O، هروب كامل، اقتطاع «…».

    البطاقة: سطر الترويسة (اسم البوت + رابط اليوزر إن وجد) ثم نص الرسالة
    بين فاصلين، ثم سطر الختام (وقت الرياض + الحساب المستقبِل). النص الفارغ
    يظهر كـ «—» بلا اختلاق، والهروب HTML يمنع أي حقن من نص البوت.
    """
    label = html.escape(str(bot_label or "بوت").strip()[:64] or "بوت")
    head = f"\U0001F916 <b>تنبيه فوري من بوت:</b> {label}"
    u = str(bot_username or "").strip().lstrip("@")
    if u and _nav_valid_username(u):
        head += f' — <a href="https://t.me/{u}">@{html.escape(u)}</a>'
    t = html.escape(str(text or "").strip())
    if not t:
        t = "—"
    if len(t) > _BOTS_RELAY_TEXT_MAX:
        t = t[:_BOTS_RELAY_TEXT_MAX] + "…"
    hhmm = riyadh_time_str(msg_ts)
    acc = html.escape(str(account_name or "").strip()[:48] or "—")
    return (
        f"{head}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"نص الرسالة:\n{t}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"\U0001F550 {hhmm} بتوقيت الرياض · الحساب المستقبِل: {acc}"
    )


_ALERT_CARD_HEADER = "المرسل:"
_ALERT_CARD_NAME_LINE = _CARD_BOT_NAME_LINE
_ALERT_CARD_MSG_LABEL = "نص الرساله :"      # v14.9.3 (صيغة الصورة المرجعية)
_LEGACY_MSG_LABELS = ("نص الرسالة:", "نص الرساله :")  # توقيعات تاريخية + جديدة
_ECHO_SCAN_WINDOW = 300
_LEGACY_CARD_HEADER = "👤:"
_LEGACY_CARD_MSG_LABEL = "💬:"


def _is_current_card_header(t: str) -> bool:
    """v14.9.3: توقيعات مقبولة (جديدة + تاريخية لبطاقات القناة القديمة):
      * v14.9.3+      : "👤 ..."                ← الصيغة المرجعية الموحدة
      * v14.5.1-14.9.2: "B_Bot\\nالمرسل: "      ← توقيع سابق
      * v14.5.0       : "B_Bot\\n\\nالمرسل: "    ← قديم قبل ضم السطرين
      * pre-v12       : "المرسل: "              ← أقدم (بلا B_Bot)
    """
    if not t:
        return False
    if t.startswith(_SENDER_LABEL):
        return True
    if t.startswith(f"{_ALERT_CARD_NAME_LINE}\n\n{_ALERT_CARD_HEADER}"):
        return True
    if t.startswith(f"{_ALERT_CARD_NAME_LINE}\n{_ALERT_CARD_HEADER}"):
        return True
    return t.startswith(_ALERT_CARD_HEADER)


def is_alert_card_echo(text) -> bool:
    if not text:
        return False
    t = str(text).lstrip()
    if _is_current_card_header(t):
        window = t[:_ECHO_SCAN_WINDOW]
        return any(lbl in window for lbl in _LEGACY_MSG_LABELS)
    if t.startswith(_LEGACY_CARD_HEADER):
        return _LEGACY_CARD_MSG_LABEL in t[:64]
    return False


# ═══ v14.6.0 Activity Maintenance — علامة رسالة النشاط الدورية ═══
# رسالة النشاط تُرسل بهوية B_Bot (Bot API) إلى قناة النشاط/الطلبات. هذه الدالة
# هي «العلامة الداخلية» المطلوبة في المواصفة §ثانياً: أي نص مطابق يُستثنى من
# كل الفلاتر والعدّ والإحصائيات قبل أي معالجة (echo guard في المعالج + حارس
# مبكر في معالج الأحداث) — فلا تُحسب طلباً ولا تدخل الكلمات المفتاحية ولا
# تُعيد معالجة نفسها بلا حدود.
# تُطبَّع المقارنة: إزالة علامات الاتجاه/العرض + تطبيع المسافات + strip —
# حتى لا تعتمد المطابقة على صيغة المرسل (رسالة مفصولة بـ LRM/RTL mark).
_ZW_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\u200e\u200f\u2066-\u2069\ufeff]")


def _activity_message_normalized() -> str:
    """النص المرجعي لرسالة النشاط — يقرأ CFG حياً (قابل للضبط من البيئة)."""
    try:
        return _ZW_CHARS_RE.sub("", str(getattr(CFG, "ACTIVITY_MESSAGE_TEXT", "") or "")).strip()
    except Exception:
        return ""


def is_activity_message(text) -> bool:
    """هل هذا النص هو رسالة النشاط الدورية؟ (فشل-آمن، بلا استثناءات)"""
    try:
        if not text:
            return False
        ref = _activity_message_normalized()
        if not ref:
            return False
        cand = _ZW_CHARS_RE.sub("", str(text)).strip()
        # تطبيع المسافات المتعددة إلى مسافة واحدة (توحيد سلوك المرسلين)
        cand = " ".join(cand.split())
        ref = " ".join(ref.split())
        return bool(cand) and cand == ref
    except Exception:
        return False


def unknown_send_result_policy(reason: str, has_verifier: bool) -> str:
    r = str(reason or "")
    if not (r.startswith("timeout") or r.startswith("network_error")):
        return "fallback"
    if has_verifier:
        return "verify"
    return "stop" if r.startswith("timeout") else "fallback"


def visible_card_text(card_text: str) -> str:
    import html as _html_mod
    return _html_mod.unescape(_TAG_STRIP_RE.sub("", str(card_text or "")))


_TAG_STRIP_RE: "re.Pattern[str]" = re.compile(r"<[^>]+>")


async def resolve_chat_entity(client: TelegramClient, data: Dict[str, Any]) -> Any:
    username = data.get("username") or data.get("chat_username")
    if username:
        try:
            return await client.get_entity(username)
        except Exception as e:
            logger.debug(f"resolve_chat_entity: get_entity(username) failed: {e}")
    access_hash = data.get("chat_access_hash") or data.get("access_hash")
    chat_id = data.get("chat_id")
    if access_hash and chat_id and str(chat_id).startswith("-100"):
        try:
            inner_id = int(str(chat_id)[4:])
            peer = InputPeerChannel(channel_id=inner_id, access_hash=access_hash)
            return await client.get_entity(peer)
        except Exception as e:
            logger.debug(f"resolve_chat_entity: get_entity(peer) failed: {e}")
    if chat_id:
        try:
            async for dialog in client.iter_dialogs(limit=200):
                if dialog.id == chat_id:
                    return dialog.entity
        except Exception as e:
            logger.debug(f"resolve_chat_entity: iter_dialogs failed: {e}")
        try:
            return await client.get_entity(chat_id)
        except Exception as e:
            logger.debug(f"resolve_chat_entity: get_entity(chat_id) failed: {e}")
    return None


def build_telegram_links(chat_id: int, message_id: int, username: str = None) -> Dict[str, str]:
    """v17.0.0: غلاف على message_context (المصدر الوحيد لروابط تيليجرام) —
    message = رابط الرسالة (زر «جروب»/سطر «رابط الرساله»)، group = جذر
    القروب (للسجلات). بلا يوزرنيم نشط ولا -100 → "#" حرفياً (لا روابط ميتة)."""
    links = {"group": "#", "message": "#"}
    primary, _fb = _mc_build_group_urls(
        {"chat_username": username}, chat_id, {"message_id": message_id})
    root = _mc_build_group_root_url({"chat_username": username}, chat_id)
    if primary:
        links["message"] = primary
    if root:
        links["group"] = root
    return links


def _verify_mention_entity(sent_msg: Any, sender_id: int) -> Tuple[bool, str]:
    try:
        ents = getattr(sent_msg, "entities", None) or []
        for e in ents:
            try:
                if isinstance(e, MessageEntityMentionName) and int(getattr(e, "user_id", 0) or 0) == int(sender_id):
                    return True, ""
            except Exception:
                continue
        if not ents:
            return False, "no_entities_in_response"
        return False, "mention_entity_missing"
    except Exception as e:
        return False, f"verify_error:{type(e).__name__}"


class FastCaptureBuffer:
    __slots__ = ("_buf", "_maxsize", "_ttl", "_last_gc", "_stats")

    _GC_EVERY = 5.0

    def __init__(self, maxsize: int = 1000, ttl: int = 30):
        self._buf: "OrderedDict[Tuple[int, int], Dict[str, Any]]" = OrderedDict()
        self._maxsize = max(1, int(maxsize))
        self._ttl = max(1, int(ttl))
        self._last_gc: float = 0.0
        self._stats: Dict[str, int] = defaultdict(int)

    @property
    def enabled(self) -> bool:
        return bool(getattr(CFG, "FAST_CAPTURE_ENABLED", False))

    def save(
        self,
        chat_id: Optional[int],
        msg_id: int,
        text: str,
        sender_id: int = 0,
        sender_name: str = "",
        account: str = "",
        sender_meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        self._gc(now)
        key = (int(chat_id or 0), int(msg_id or 0))
        prev = self._buf.get(key)
        meta = sender_meta or {}
        if prev is not None:
            prev["text"] = text
            if sender_id:
                prev["sender_id"] = sender_id
            if sender_name:
                prev["sender_name"] = sender_name
            for f in ("sender_username", "sender_first_name", "sender_last_name"):
                v = meta.get(f)
                if v:
                    prev[f] = v
            if meta.get("sender_access_hash") is not None:
                prev["sender_access_hash"] = meta["sender_access_hash"]
            if meta.get("sender_meta_full") is not None:
                prev["sender_meta_full"] = meta["sender_meta_full"]
            self._stats["saved"] += 1
            return
        self._buf[key] = {
            "text": text,
            "sender_id": int(sender_id or 0),
            "sender_name": sender_name,
            "sender_username": meta.get("sender_username"),
            "sender_first_name": meta.get("sender_first_name"),
            "sender_last_name": meta.get("sender_last_name"),
            "sender_access_hash": meta.get("sender_access_hash"),
            "sender_meta_full": meta.get("sender_meta_full"),
            "chat_id": key[0],
            "msg_id": key[1],
            "ts": now,
            "account": account,
            "queued": False,
            "alerted": False,
            "deleted_claimed": False,
            "recovered": False,
        }
        self._stats["saved"] += 1
        while len(self._buf) > self._maxsize:
            self._buf.popitem(last=False)
            self._stats["evicted"] += 1

    def get(self, chat_id: Optional[int], msg_id: int) -> Optional[Dict[str, Any]]:
        key = (int(chat_id or 0), int(msg_id or 0))
        entry = self._buf.get(key)
        if entry is None:
            return None
        if time.time() - entry["ts"] > self._ttl:
            del self._buf[key]
            self._stats["expired"] += 1
            return None
        return entry

    def find_by_msg_id(self, msg_id: int) -> Optional[Dict[str, Any]]:
        msg_id = int(msg_id or 0)
        for key, entry in self._buf.items():
            if entry["msg_id"] == msg_id:
                if time.time() - entry["ts"] > self._ttl:
                    del self._buf[key]
                    self._stats["expired"] += 1
                    return None
                return entry
        return None

    def lookup(self, chat_id: Optional[int], msg_id: int) -> Optional[Dict[str, Any]]:
        if chat_id is not None:
            return self.get(chat_id, msg_id)
        return self.find_by_msg_id(msg_id)

    def mark_queued(self, chat_id: Optional[int], msg_id: int) -> None:
        entry = self.lookup(chat_id, msg_id)
        if entry is not None:
            entry["queued"] = True

    def mark_alerted(self, chat_id: Optional[int], msg_id: int) -> None:
        entry = self.lookup(chat_id, msg_id)
        if entry is not None:
            entry["alerted"] = True

    def claim_deleted(self, chat_id: Optional[int], msg_id: int) -> Optional[Dict[str, Any]]:
        entry = self.lookup(chat_id, msg_id)
        if entry is None or entry.get("deleted_claimed"):
            return None
        entry["deleted_claimed"] = True
        return entry

    def inc(self, name: str, delta: int = 1) -> None:
        self._stats[name] += delta

    def _gc(self, now: float) -> None:
        if now - self._last_gc < self._GC_EVERY:
            return
        self._last_gc = now
        expired = [k for k, v in self._buf.items() if now - v["ts"] > self._ttl]
        for k in expired:
            del self._buf[k]
            self._stats["expired"] += 1

    def size(self) -> int:
        return len(self._buf)

    def stats(self) -> Dict[str, int]:
        return dict(self._stats)

    def clear(self) -> None:
        self._buf.clear()


_capture = FastCaptureBuffer(
    maxsize=getattr(CFG, "CAPTURE_BUFFER_SIZE", 1000),
    ttl=getattr(CFG, "CAPTURE_TTL_SECONDS", 30),
)
logger.info(
    f"Fast Capture Buffer initialized | enabled={_capture.enabled} | "
    f"maxsize={_capture._maxsize} | ttl={_capture._ttl}s"
)

try:
    _EARLY_DELIVERY_DEDUP_SIZE = max(
        1000,
        int(__import__("os").getenv("EARLY_DELIVERY_DEDUP_SIZE", "8000")),
    )
except Exception:
    _EARLY_DELIVERY_DEDUP_SIZE = 8000
_early_delivery_dedup: LRUCache = LRUCache(maxsize=_EARLY_DELIVERY_DEDUP_SIZE)
# v19.4.0: (chat_id, message_id) لكل رسالة نُبِّه عليها — يمنع تنبيهاً ثانياً
# عند تعديل رسالة سبق التنبيه عليها (قاعدة «لا تكرار»).
_alerted_messages: LRUCache = LRUCache(maxsize=20000)


_RECENT_INPUT_SENDERS_MAX = 500
_RECENT_INPUT_SENDERS_TTL = 600.0
# v19.9.0: مخازن الجلب المسبق (_rr_prefetch/_facts_prefetch) تُستهلك فقط عند
# الإرسال (~1-3% من رسائل الخط) — الباقي كان يبقى حتى سقف 500 لكل حساب
# (مهام منتهية + نتائجها يتتبعها GC). الطرد الآن بالعمر أيضاً: لا مدخل أقدم
# من 120s يمكن استهلاكه (الطابور يُسقط ما انتظر > MAX_QUEUE_WAIT_SECONDS=60).
_PREFETCH_TTL_S = 120.0
_PREFETCH_MAX = 500
_recent_input_senders: "OrderedDict[Tuple[int, int], Dict[str, Any]]" = OrderedDict()
_post_capable_accounts: Set[str] = set()
_target_membership_warned: Set[str] = set()


class AlertLatencyTracker:
    def __init__(self, maxlen: int = 2000):
        self._recv: "deque[float]" = deque(maxlen=maxlen)
        self._total: "deque[float]" = deque(maxlen=maxlen)
        self._n = 0
        # v14.6.0: آخر تنبيه ناجح أُرسل إلى القناة (لـ /health/full)
        self.last_alert_ts: float = 0.0

    def record(self, receive_lag_ms: Any, msg_date_ts: Any) -> None:
        try:
            self.last_alert_ts = time.time()
            if receive_lag_ms is not None:
                self._recv.append(max(0.0, float(receive_lag_ms)))
            if msg_date_ts:
                self._total.append(max(0.0, (time.time() - float(msg_date_ts)) * 1000.0))
            self._n += 1
            every = int(getattr(CFG, "ALERT_LATENCY_LOG_EVERY", 100) or 0)
            if every > 0 and self._n % every == 0:
                logger.info(f"⏱️ alert latency percentiles (n={self._n}) | {self.snapshot()}")
        except Exception:
            pass

    @staticmethod
    def _pcts(values: "deque") -> Dict[str, float]:
        if not values:
            return {}
        ordered = sorted(values)
        n = len(ordered)

        def pct(p: float) -> float:
            idx = min(n - 1, max(0, int(round(p * (n - 1)))))
            return round(ordered[idx], 1)

        return {"p50": pct(0.50), "p90": pct(0.90), "p99": pct(0.99)}

    def snapshot(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"samples": self._n}
        # v14.6.0: عمر آخر تنبيه ناجح (مفتاح ثابت دائماً)
        out["last_alert_age_s"] = (
            round(time.time() - self.last_alert_ts, 1) if self.last_alert_ts else None
        )
        if self._recv:
            out["receive_lag_ms"] = self._pcts(self._recv)
        if self._total:
            out["total_lag_ms"] = self._pcts(self._total)
        return out


alert_latency = AlertLatencyTracker()


def _lat_mark(data: Any, stage: str) -> None:
    """v19.2.0: علامة زمنية لمرحلة من خط التنبيه (للقياس الحي فقط)."""
    try:
        if isinstance(data, dict):
            marks = data.get("_lat")
            if not isinstance(marks, dict):
                marks = {}
                data["_lat"] = marks
            marks.setdefault(stage, time.time())
    except Exception:
        pass


class StageLatency:
    """v19.2.0/v19.6.0: تفصيل زمن خط التنبيه بين المراحل (ms) — آخر 1000 تنبيه.

    v19.6.0: مئينات P50/P95/P99/Max لكل مرحلة (لا المتوسط) + الفئات الثماني
    المطلوبة محسوبة لكل تنبيه:
      cat1_receive_in_app   وصول التحديث من مقبس Telethon → دخول المعالج
      cat4_recv_to_decided  دخول المعالج → قرار المحلل عند الالتقاط
      cat4_recv_to_accept   دخول المعالج → القرار النهائي (بعد بوابات DB)
      cat5_handoff_to_send  القرار النهائي → بدء طلب Telegram
      cat6_network_wait     انتظار الاتصال + RTT النواة لطلب الإرسال
      cat7_tg_accept        بدء طلب Telegram → قبول Telegram
      cat8_e2e_msg_to_alert ختم الرسالة الأصلي → قبول Telegram (دقة ثانية)
    (تحليل النص/الاكتشاف/القرار داخل المحلل في latency_probe لكل رسالة.)
    """

    ORDER = ("rx", "recv", "capture", "decided", "dispatch", "pipeline",
             "enriched", "validated", "stored", "reanalyzed", "cooldown",
             "label", "analyzed", "send_start", "facts", "resolved", "claimed",
             "chat_info", "nav", "built", "route_check", "http_start", "tg_ok",
             "wire_sent")

    def __init__(self, maxlen: int = 1000) -> None:
        self._rows: "deque[Dict[str, float]]" = deque(maxlen=maxlen)

    @staticmethod
    def _d(marks: Dict[str, Any], a: str, b: str) -> Optional[float]:
        ta, tb = marks.get(a), marks.get(b)
        if ta is None or tb is None:
            return None
        return round((float(tb) - float(ta)) * 1000.0, 3)

    def record(self, data: Dict[str, Any]) -> Optional[Dict[str, float]]:
        try:
            marks = data.get("_lat") if isinstance(data, dict) else None
            if not isinstance(marks, dict) or not marks:
                return None
            row: Dict[str, float] = {}
            prev_name, prev_t = None, None
            for name in self.ORDER:
                t = marks.get(name)
                if t is None:
                    continue
                if prev_t is not None:
                    row[f"{prev_name}>{name}"] = round((float(t) - prev_t) * 1000.0, 3)
                prev_name, prev_t = name, float(t)
            first = min(float(v) for v in marks.values())
            last = max(float(v) for v in marks.values())
            row["total"] = round((last - first) * 1000.0, 3)
            # v19.5.0: المعيار الذي يراه المالك — من ختم الرسالة الأصلي في
            # تيليجرام حتى قبول تيليجرام لبطاقة التنبيه (ختم الرسالة بدقة ثانية).
            try:
                _tg = marks.get("tg_ok")
                _md = float(data.get("msg_date_ts") or 0)
                if _tg is not None and _md > 0:
                    row["e2e_msg_to_alert"] = round((float(_tg) - _md) * 1000.0, 1)
                    row["cat8_e2e_msg_to_alert"] = row["e2e_msg_to_alert"]
            except Exception:
                pass
            for key, a, b in (("cat1_receive_in_app", "rx", "recv"),
                              ("cat4_recv_to_decided", "recv", "decided"),
                              ("cat4_recv_to_accept", "recv", "analyzed"),
                              ("cat5_handoff_to_send", "analyzed", "http_start"),
                              ("cat7_tg_accept", "http_start", "tg_ok"),
                              ("internal_recv_to_http_start", "recv", "http_start")):
                v = self._d(marks, a, b)
                if v is not None:
                    row[key] = v
            try:
                net = data.get("_net") if isinstance(data, dict) else None
                if isinstance(net, dict):
                    cw = net.get("conn_wait_ms")
                    rtt = net.get("tcp_rtt_ms")
                    if cw is not None:
                        row["cat6_conn_wait"] = float(cw)
                    if rtt is not None:
                        row["cat6_tcp_rtt"] = float(rtt)
                    if cw is not None or rtt is not None:
                        row["cat6_network_wait"] = round(float(cw or 0.0) + float(rtt or 0.0), 3)
                    if net.get("tg_server_est_ms") is not None:
                        row["cat7_tg_server_est"] = float(net["tg_server_est_ms"])
                    if net.get("conn") == "new":
                        row["net_conn_new"] = 1.0
            except Exception:
                pass
            self._rows.append(row)
            return row
        except Exception:
            return None

    def snapshot(self) -> Dict[str, Any]:
        keys: Dict[str, List[float]] = {}
        for r in self._rows:
            for k, v in r.items():
                keys.setdefault(k, []).append(v)
        out: Dict[str, Any] = {"samples": len(self._rows)}
        for k, vals in keys.items():
            vals.sort()
            n = len(vals)

            def q(p: float) -> float:
                return vals[min(n - 1, int(p * n))]

            out[k] = {"n": n, "p50": q(0.50), "p95": q(0.95), "p99": q(0.99), "max": vals[-1]}
        return out


stage_latency = StageLatency()


def get_capture_snapshot() -> Dict[str, Any]:
    try:
        base = {
            "saved": 0, "expired": 0, "evicted": 0,
            "deleted_captured": 0, "deleted_recovered": 0, "fallback_used": 0,
        }
        return {
            "enabled": _capture.enabled,
            "size": _capture.size(),
            **{**base, **_capture.stats()},
        }
    except Exception:
        return {"enabled": False, "size": 0}


class CircuitState:
    CLOSED = "closed"; OPEN = "open"; HALF_OPEN = "half_open"


class CircuitBreakerOpen(Exception): pass


class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 5, recovery_timeout: float = 60.0):
        self.name = name; self._threshold = failure_threshold; self._recovery = recovery_timeout
        self._failures = 0; self._successes = 0; self._last_fail: Optional[float] = None
        self._state = CircuitState.CLOSED; self._half_open_reqs = 0; self._lock = asyncio.Lock()
        self._flood_wait_until: Optional[float] = None
        self._flood_seconds_last: float = 0.0

    async def call(self, coro_factory):
        await self._check()
        try:
            result = await coro_factory(); await self._success(); return result
        except FloodWaitError as e:
            await self._flood_failure(getattr(e, "seconds", 0) or 0)
            raise
        except Exception:
            await self._failure()
            raise

    async def _check(self):
        async with self._lock:
            now = time.monotonic()
            if self._flood_wait_until is not None:
                if now < self._flood_wait_until:
                    remaining = self._flood_wait_until - now
                    raise CircuitBreakerOpen(
                        f"'{self.name}' FLOOD_WAIT active, {remaining:.1f}s remaining"
                    )
                logger.info(f"Circuit '{self.name}' FloodWait window expired, entering HALF_OPEN")
                self._flood_wait_until = None
                self._state = CircuitState.HALF_OPEN
                self._half_open_reqs = 0
            if self._state == CircuitState.OPEN:
                if now - (self._last_fail or 0) > self._recovery:
                    self._state = CircuitState.HALF_OPEN; self._half_open_reqs = 0
                    logger.info(f"Circuit '{self.name}' HALF_OPEN")
                else:
                    raise CircuitBreakerOpen(f"'{self.name}' OPEN")
            if self._state == CircuitState.HALF_OPEN:
                self._half_open_reqs += 1
                if self._half_open_reqs > 2:
                    raise CircuitBreakerOpen(f"'{self.name}' HALF_OPEN limit")

    async def _success(self):
        async with self._lock:
            self._successes += 1
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.CLOSED; self._failures = 0; self._half_open_reqs = 0

    async def _failure(self):
        async with self._lock:
            self._failures += 1; self._last_fail = time.monotonic()
            if self._state == CircuitState.HALF_OPEN: self._state = CircuitState.OPEN
            elif self._state == CircuitState.CLOSED and self._failures >= self._threshold:
                self._state = CircuitState.OPEN; logger.warning(f"Circuit '{self.name}' OPEN ({self._failures} failures)")

    async def _flood_failure(self, seconds: float):
        async with self._lock:
            self._failures += 1
            self._last_fail = time.monotonic()
            wait = max(0.0, float(seconds))
            candidate_until = time.monotonic() + wait
            if self._flood_wait_until is None or candidate_until > self._flood_wait_until:
                self._flood_wait_until = candidate_until
            self._flood_seconds_last = wait
            self._state = CircuitState.OPEN
            logger.warning(
                f"FloodWait on circuit '{self.name}': must wait {wait:.0f}s before next attempt"
            )

    @property
    def state(self): return self._state
    @property
    def failures(self): return self._failures
    @property
    def flood_wait_remaining(self) -> float:
        if self._flood_wait_until is None:
            return 0.0
        return max(0.0, self._flood_wait_until - time.monotonic())


async def _bg_db_write(db: Any, coro: Any) -> Any:
    """v19.2.0: كتابة خلفية تحت سقف تزامن DB إن توفر (وإلا مباشرة)."""
    runner = getattr(db, "run_bg_write", None)
    if runner is not None and asyncio.iscoroutinefunction(runner):
        return await runner(coro)
    return await coro


class DeadLetterQueue:
    def __init__(
        self,
        db: EnhancedDatabase,
        max_retries: int = 3,
        reprocess_callback: Optional[Callable[[Dict[str, Any], int], Awaitable[None]]] = None,
        account_name: str = "unknown",
    ):
        self.db = db
        self.max_retries = max_retries
        self._reprocess = reprocess_callback
        self._account_name = account_name
        self._lock = asyncio.Lock()
        self._retry_tasks: Set[asyncio.Task] = set()
        self._task_lock = asyncio.Lock()
        self._stats: Dict[str, int] = defaultdict(int)
        self._stopping = False
        self._scheduled_keys: Set[str] = set()

    @staticmethod
    def _event_key(event_data: Dict[str, Any]) -> str:
        chat_id = event_data.get("chat_id")
        message_id = event_data.get("message_id")
        return f"{chat_id}:{message_id}"

    async def push(self, event_data: Dict[str, Any], error: Exception, retry_count: int = 0) -> None:
        if self._stopping:
            await self._persist_dead_letter(event_data, error, retry_count)
            return

        if retry_count >= self.max_retries:
            await self._persist_dead_letter(event_data, error, retry_count)
            return

        key = self._event_key(event_data)
        async with self._lock:
            if key in self._scheduled_keys:
                logger.debug(
                    f"DLQ[{self._account_name}]: retry already scheduled for {key}, skipping duplicate push"
                )
                return
            self._scheduled_keys.add(key)

        delay = min(2 ** retry_count, 60)
        try:
            _re = re
            _flood = int(getattr(error, "seconds", 0) or 0)
            if _flood <= 0:
                _m = _re.search(r"FLOOD_WAIT active,\s*([\d.]+)s remaining", str(error or ""))
                if _m:
                    _flood = int(float(_m.group(1))) + 1
            if _flood > 0:
                delay = max(delay, min(_flood, 900))
        except Exception:
            pass
        logger.warning(
            f"DLQ[{self._account_name}]: scheduling retry {retry_count + 1}/{self.max_retries} "
            f"for event {key} in {delay}s (reason: {type(error).__name__}: {str(error)[:150]})"
        )
        self._stats["retry_scheduled"] += 1

        task = asyncio.create_task(
            self._retry(event_data, retry_count + 1, delay, key),
            name=f"dlq_retry_{self._account_name}_{key}_{retry_count + 1}",
        )
        async with self._task_lock:
            self._retry_tasks.add(task)
        task.add_done_callback(self._on_retry_task_done)

    def _on_retry_task_done(self, task: asyncio.Task) -> None:
        self._retry_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(f"DLQ[{self._account_name}]: unhandled exception in retry task: {exc}")

    async def _retry(self, event_data: Dict[str, Any], retry_count: int, delay: float, key: str) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            async with self._lock:
                self._scheduled_keys.discard(key)
            raise

        async with self._lock:
            self._scheduled_keys.discard(key)

        self._stats["retry_started"] += 1
        logger.info(
            f"DLQ[{self._account_name}]: retrying event {key} (attempt {retry_count}/{self.max_retries})"
        )

        if self._reprocess is None:
            logger.error(
                f"DLQ[{self._account_name}]: no reprocess callback configured, "
                f"persisting event {key} as dead letter"
            )
            await self._persist_dead_letter(event_data, RuntimeError("no reprocess callback"), retry_count)
            return

        try:
            _res = await self._reprocess(event_data, retry_count)
            if _res is False:
                # v19.4.0: المعالجة فشلت مجدداً — process_event_from_queue
                # أعاد جدولتها بنفسه (أو حفظها dead-letter) — ليست نجاحاً.
                self._stats["retry_failed"] += 1
                return
            self._stats["retry_succeeded"] += 1
            logger.info(f"DLQ[{self._account_name}]: retry succeeded for event {key}")
            await self._ack_source_row(event_data)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._stats["retry_failed"] += 1
            logger.warning(
                f"DLQ[{self._account_name}]: retry {retry_count}/{self.max_retries} "
                f"failed for event {key}: {type(e).__name__}: {str(e)[:150]}"
            )
            if retry_count >= self.max_retries:
                await self._persist_dead_letter(event_data, e, retry_count)

    async def _ack_source_row(self, event_data: Dict[str, Any]) -> None:
        """v19.4.0: حذف صف processing_queue المصدر بعد بلوغ حالة نهائية.

        العامل لا يُقِرّ (ack) الحدث الفاشل بعد الآن — الصف يبقى in_flight
        (شبكة أمان دائمة عبر recover_stale_inflight إن أعيد التشغيل) حتى
        تنجح إعادة المحاولة أو يُحفظ في dead_letters.
        """
        qid = event_data.get("_queue_id") if isinstance(event_data, dict) else None
        if qid is None:
            return
        try:
            await self.db.ack_queue_event(qid)
        except Exception as e:
            logger.debug(f"DLQ[{self._account_name}]: source row ack failed: {type(e).__name__}")

    async def _persist_dead_letter(self, event_data: Dict[str, Any], error: Exception, retry_count: int) -> None:
        try:
            await self.db.add_dead_letter(
                DeadLetterRecord(
                    event_data=event_data,
                    error_text=f"{type(error).__name__}: {str(error)[:300]}",
                    retry_count=retry_count,
                    resolved=False,
                    timestamp=time.time(),
                )
            )
            self._stats["dead_lettered"] += 1
            logger.error(
                f"DLQ[{self._account_name}]: event {self._event_key(event_data)} "
                f"moved to dead-letter storage after {retry_count} attempt(s)"
            )
            _dtrace("dlq", "dead_letter", event_data, error=str(error)[:120])
            await self._ack_source_row(event_data)
        except Exception as e:
            logger.critical(
                f"DLQ[{self._account_name}]: FAILED to persist dead letter "
                f"(event may be lost): {e} | event_key={self._event_key(event_data)}"
            )

    async def get_stats(self) -> Dict[str, int]:
        return dict(self._stats)

    async def stop(self) -> None:
        self._stopping = True
        async with self._task_lock:
            tasks = list(self._retry_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.error(f"DLQ[{self._account_name}]: error awaiting cancelled retry task: {e}")
        async with self._task_lock:
            self._retry_tasks.clear()
        async with self._lock:
            self._scheduled_keys.clear()


class ReconnectionManager:
    def __init__(self, monitor: "EnhancedAccountMonitor"):
        self._mon = monitor; self._backoff = 5.0; self._task: Optional[asyncio.Task] = None
        self._running = False; self._shutdown_event = asyncio.Event()
        self._last_error: Optional[str] = None; self._consecutive_failures = 0
        self._max_consecutive_failures = 10
        self._heartbeat_interval = max(
            30.0,
            float(__import__("os").getenv("HEARTBEAT_INTERVAL_SECONDS", "90")),
        )
        self._last_heartbeat_ts: float = 0.0
        # ═══ v14.6.0: عدادات الاتصال الصادقة لـ /health/full ═══
        # (محاولات إعادة الاتصال، آخر AuthKeyDuplicated، آخر FloodWait)
        self.attempts: int = 0
        self.last_attempt_ts: float = 0.0
        self.last_success_ts: float = 0.0
        self.last_authkey_dup_ts: float = 0.0
        self.last_flood_wait_ts: float = 0.0
        self.last_flood_wait_s: float = 0.0

    def snapshot(self) -> Dict[str, Any]:
        """لقطة حالة مدير إعادة الاتصال — فشل-آمن (لـ /health/full)."""
        try:
            now = time.time()
            return {
                "running": bool(self._running),
                "attempts": int(self.attempts),
                "backoff_s": round(float(self._backoff), 1),
                "consecutive_failures": int(self._consecutive_failures),
                "last_attempt_age_s": (
                    round(now - self.last_attempt_ts, 1) if self.last_attempt_ts else None
                ),
                "last_success_age_s": (
                    round(now - self.last_success_ts, 1) if self.last_success_ts else None
                ),
                "last_authkey_dup_age_s": (
                    round(now - self.last_authkey_dup_ts, 1) if self.last_authkey_dup_ts else None
                ),
                "last_flood_wait_age_s": (
                    round(now - self.last_flood_wait_ts, 1) if self.last_flood_wait_ts else None
                ),
                "last_flood_wait_s": (
                    round(self.last_flood_wait_s, 1) if self.last_flood_wait_s else None
                ),
                "last_error": str(self._last_error or "")[:160],
            }
        except Exception:
            return {"running": bool(getattr(self, "_running", False)), "attempts": 0}

    async def start(self):
        if self._running: return
        self._running = True; self._shutdown_event.clear()
        self._task = asyncio.create_task(self._loop(), name=f"reconnect_{self._mon.account['name']}")

    async def stop(self):
        self._running = False; self._shutdown_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try: await self._task
            except asyncio.CancelledError: pass

    async def reset(self):
        self._backoff = 5.0; self._consecutive_failures = 0; self._last_error = None

    async def _loop(self):
        while not self._shutdown_event.is_set():
            try:
                await asyncio.sleep(CFG.RECONNECT_CHECK_INTERVAL)
                if not self._mon.is_connected:
                    now_ts = time.time()
                    if self._mon._connect_flood_until and now_ts < self._mon._connect_flood_until:
                        remaining = self._mon._connect_flood_until - now_ts
                        # v14.6.0: توثيق آخر FloodWait (لـ /health/full)
                        self.last_flood_wait_ts = now_ts
                        self.last_flood_wait_s = max(self.last_flood_wait_s, remaining)
                        logger.debug(
                            f"Reconnect paused for {self._mon.account['name']} - "
                            f"FloodWait {remaining:.0f}s remaining"
                        )
                        continue
                    if self._mon._connect_flood_until and now_ts >= self._mon._connect_flood_until:
                        self._mon._connect_flood_until = 0.0
                    last_error = self._mon._last_connect_error or ""
                    _UNRECOVERABLE_CONNECT_ERRORS = (
                        # v14.7.0: كانت "AuthKeyDuplicatedError" ولا تطابق
                        # القيمة المخزنة فعلياً ("AuthKeyDuplicated") — الحالة
                        # النهائية ظلت ميتة و230+ محاولة فاشلة في الإنتاج.
                        "AuthKeyDuplicated",
                        "SessionPasswordNeededError",
                        "Session expired",
                        "AuthKeyUnregistered",
                        "UserDeactivatedError",
                    )
                    if any(x in last_error for x in _UNRECOVERABLE_CONNECT_ERRORS):
                        # v14.6.0: توثيق آخر AuthKeyDuplicated (لـ /health/full)
                        if "AuthKeyDuplicated" in last_error:
                            self.last_authkey_dup_ts = now_ts
                        # ══ v14.7.0: حالة نهائية حقيقية ══
                        # وسم نهائي + إشعار واحد + إنهاء المشرف نهائياً
                        # (سابقاً: sleep(3600)+continue بلا نهاية).
                        self._mon._terminal_error = str(last_error)[:120]
                        logger.error(
                            f"Unrecoverable error for {self._mon.account['name']} "
                            f"({self._mon._terminal_error}) — supervisor stopped, "
                            f"manual re-login required (needs_relogin=true)"
                        )
                        self._mon._last_connect_error = f"Unrecoverable: {last_error[:100]}"
                        if not self._mon._relogin_notified:
                            self._mon._relogin_notified = True
                            try:
                                await self._mon.db.record_notification(
                                    ntype="account_needs_relogin",
                                    title=f"الحساب {self._mon.account['name']} يحتاج إعادة دخول",
                                    body=f"توقفت محاولات إعادة الاتصال تلقائياً ({str(last_error)[:120]}). أعد تسجيل الدخول من صفحة الحسابات.",
                                    severity="warn",
                                    object_type="account",
                                    object_id=str(self._mon.account.get("name", "")),
                                )
                            except Exception:
                                pass
                        self._running = False
                        return
                    self._consecutive_failures += 1
                    # v14.5.5-fix: إشعار واحد للإدارة عند تكرار الجلسة
                    # (AuthKeyDuplicated المستمر = المفتاح ملغى من تيليجرام
                    # بسبب اصطدام نسختين بنفس الجلسة، أو نسخة موازية تعمل
                    # بجلسة الحساب على جهاز آخر). الحلقة كانت تعيد المحاولة
                    # بصمت بلا أي إشعار — فتبقى الحساب ميتاً بلا علم أحد.
                    # الإشعار مرة واحدة عند الفشل السادس (لا سبام).
                    if (
                        self._consecutive_failures == 6
                        and "AuthKeyDuplicated" in (self._mon._last_connect_error or "")
                    ):
                        try:
                            await self._mon.db.record_notification(
                                ntype="account_needs_relogin",
                                title=f"الحساب {self._mon.account['name']} يحتاج توليد جلسة جديدة",
                                body=(
                                    "فشل الاتصال المتكرر بخطأ AuthKeyDuplicated — جلسة "
                                    "الحساب مستخدمة من نسخة أخرى أو ملغاة من تيليجرام. "
                                    "ولّد SESSION_STRING جديداً للحساب وحدّث متغير البيئة "
                                    "المقابل ثم أعد نشر الخدمة."
                                ),
                                severity="warn",
                                object_type="account",
                                object_id=str(self._mon.account.get("name", "")),
                            )
                        except Exception:
                            pass
                    if self._consecutive_failures > self._max_consecutive_failures:
                        logger.error(f"Too many failures for {self._mon.account['name']}, marking as dead")
                        self._mon.is_connected = False; self._mon._last_connect_error = "Too many failures"
                        await asyncio.sleep(300); self._consecutive_failures = 0; continue
                    jitter = secrets.randbelow(3000) / 1000
                    sleep = min(self._backoff + jitter, CFG.MAX_RECONNECT_BACKOFF)
                    logger.info(f"Reconnecting {self._mon.account['name']} in {sleep:.1f}s (attempt {self._consecutive_failures})")
                    await asyncio.sleep(sleep)
                    # v14.6.0: عدّاد المحاولات الصادق (كل محاولة اتصال فعليّة)
                    self.attempts += 1
                    self.last_attempt_ts = time.time()
                    ok = await self._mon.connect()
                    if ok:
                        await self.reset()
                        self.last_success_ts = time.time()
                        self._mon.last_connect_success_ts = self.last_success_ts
                        logger.info(f"Reconnected: {self._mon.account['name']}")
                    else: self._backoff = min(self._backoff * CFG.RETRY_BACKOFF, CFG.MAX_RECONNECT_BACKOFF)
                else:
                    now_ts = time.time()
                    if (now_ts - self._last_heartbeat_ts) < self._heartbeat_interval:
                        continue
                    self._last_heartbeat_ts = now_ts
                    if self._mon.client:
                        try:
                            await asyncio.wait_for(self._mon.client.get_me(), timeout=15)
                            self._consecutive_failures = 0
                            if self._mon._handler_func is None:
                                logger.warning(f"Handler missing for {self._mon.account['name']}, re-registering...")
                                await self._mon._register_handler()
                        except Exception as e:
                            logger.warning(f"Heartbeat failed for {self._mon.account['name']}: {e}")
                            self._mon.is_connected = False; self._last_error = str(e)
            except asyncio.CancelledError: break
            except Exception as e:
                logger.error(f"Reconnect loop error [{self._mon.account['name']}]: {e}")
                await asyncio.sleep(min(self._backoff, 30))


def _supervisor_card_html_from_ctx(
    ctx: Optional[Dict[str, Any]],
    analysis: Optional[Dict[str, Any]],
) -> Optional[str]:
    """قالب بطاقة المشرفين الكامل من سياق الجداول القائمة + التحليل.

    إثراء فقط — لا حساب درجات: category من classifier (subject/type)
    أو الكلمة المطابقة، الكلمات/النية من التحليل، والسمعة تبقى من
    sender_stats كما هي (معادلة موثقة في database.py).
    """
    try:
        if not isinstance(ctx, dict) or not ctx:
            return None
        from supervisor_card import admin_card_html, request_code
        c = dict(ctx)
        # ══ v18.7.0: إثراء الأداء — لقطة تتبع التقاط ← تنبيه (فشل-آمن):
        # p50/p90 من alert_latency (تُملأ عند كل إرسال تنبيه ناجح). غياب
        # العينات يحذف سطر ⚡ من البطاقة كلياً — لا أرقام مُختلقة.
        try:
            _snap = alert_latency.snapshot()
            _tot = _snap.get("total_lag_ms") or {}
            if _tot.get("p50") is not None:
                c["perf_total_p50_ms"] = _tot.get("p50")
            if _tot.get("p90") is not None:
                c["perf_total_p90_ms"] = _tot.get("p90")
        except Exception:
            pass
        an = analysis if isinstance(analysis, dict) else {}
        subject = str(c.get("subject") or an.get("subject") or "").strip()
        type_tag = str(c.get("type_tag") or an.get("type_tag") or "").strip()
        category = "/".join(p for p in (subject, type_tag) if p) \
            or str(c.get("keyword") or "").strip()
        c["category"] = category
        kws = an.get("matched_keywords") or an.get("keywords") \
            or c.get("keyword") or ""
        c["keywords"] = kws
        c["intent"] = str(c.get("intent") or an.get("intent_verb") or "").strip()
        if c.get("confidence") is None:
            c["confidence"] = an.get("confidence")
        c["code"] = request_code(c.get("task_id"))
        return admin_card_html(c)
    except Exception as e:
        try:
            logger.debug(f"admin card html build failed: {type(e).__name__}")
        except Exception:
            pass
        return None


class EnhancedAccountMonitor:
    def __init__(self, account: Dict[str, Any], db: EnhancedDatabase, flt: EnhancedFilter, main_client: Optional[TelegramClient] = None):
        self.account = account; self.db = db; self.filter = flt; self.main_client = main_client
        self.client: Optional[TelegramClient] = None; self.is_connected = False; self.started_at: float = 0.0
        # v14.10.0: هوية الحساب الحي (get_me عند الاتصال فقط) — تقرأها اللوحة
        # بلا أي استدعاءات Telegram لكل طلب عرض (Lightweight Dashboard).
        self.me_info: Dict[str, Any] = {}
        # ═══ v14.6.0 Activity Maintenance: آخر نشاط استقبال حقيقي لكل مراقب ═══
        # تحديث ذرّي من معالج الأحداث (بلا I/O) — يُقرأ من /health/full
        self.last_event_ts: float = 0.0
        self.last_event_chat_id: int = 0
        self.last_event_sender_id: int = 0
        self.events_received: int = 0
        self.last_connect_success_ts: float = 0.0
        # ══ v14.7.0: الحالة النهائية للاتصال ══
        # _terminal_error يُضبط مرة واحدة عند خطأ غير قابل للاسترداد
        # (AuthKeyDuplicated/2FA/...). المراقب بهذا الوسم لا يُسلّح له
        # مشرف إعادة اتصال جديد (watchdog/boot) — إعادة الدخول يدوية.
        self._terminal_error: Optional[str] = None
        self._relogin_notified: bool = False
        self._connect_lock = asyncio.Lock(); self._reconnect = ReconnectionManager(self)
        self._send_cb = CircuitBreaker(f"send_{account['name']}", failure_threshold=5, recovery_timeout=60.0)
        self._entity_cb = CircuitBreaker(f"entity_{account['name']}", failure_threshold=3, recovery_timeout=30.0)
        self._bot_ref: Any = None; self._handler_func = None
        self._deleted_handler_func: Optional[Callable] = None
        # v19.4.0: الرسائل المعدّلة + حفظ حالة التحديثات + مؤشرات المحادثات
        self._edited_handler_func: Optional[Callable] = None
        self._state_task: Optional[asyncio.Task] = None
        self._backfill_done = False
        self._chat_cursors: "OrderedDict[int, Tuple[int, float]]" = OrderedDict()
        self._cursors_dirty = False
        self._stats: Dict[str, Any] = {
            "messages_processed": 0, "alerts_sent": 0, "errors": 0, "duplicates": 0, "rate_limited": 0,
            "echo_skipped": 0,
            "activity_echo_skipped": 0,  # v14.6.0: رسائل النشاط المستثناة قبل أي عدّ
            "source_skipped": 0, "spam_skipped": 0, "length_rejected": 0,
            "send_errors": 0, "queue_processed": 0, "media_processed": 0, "avg_processing_time_ms": 0.0,
            "total_processing_time_ms": 0.0, "last_error": None, "last_alert_time": 0.0,
            "connect_attempts": 0, "reconnect_attempts": 0,
            "accepted": 0, "reviewed": 0, "ignored": 0, "avg_confidence": 0.0, "total_confidence": 0.0, "decisions_count": 0,
            "queue_insert_failed": 0, "queue_backpressure": 0,
            "bots_relay_sent": 0, "bots_relay_failed": 0, "bots_relay_deduped": 0,  # v18.6
        }
        self._stats_lock = asyncio.Lock()
        self._entity_cache: TTLCache = TTLCache(maxsize=CFG.ENTITY_CACHE_MAX_SIZE, ttl=600)
        self._entity_negative_cache: TTLCache = TTLCache(
            maxsize=CFG.ENTITY_CACHE_MAX_SIZE, ttl=30,
        )
        # v17.5 (أ2): بروفايل المحادثة — chat_username/is_public/invite_link
        # من sources ثم يُحدّث عند أول رسالة — يعتمد عليه عند فشل الحلّ الحيّ.
        self._chat_profile_cache: TTLCache = TTLCache(
            maxsize=CFG.ENTITY_CACHE_MAX_SIZE, ttl=1800,
        )
        self._cache_lock = asyncio.Lock()
        self._processed_hashes: LRUCache = LRUCache(maxsize=CFG.PROCESSED_HASHES_MAX_SIZE)
        self._processed_lock = asyncio.Lock()
        self._get_entity_sem = asyncio.Semaphore(5); self._pipeline_sem = asyncio.Semaphore(20)
        # v15.4.1: خانق سجل الإسقاط — كان فيض اللوج يخنق المخرجات (سطر لكل إسقاط)
        self._stale_log_seq = 0
        self._dlq = DeadLetterQueue(
            db,
            max_retries=CFG.DEAD_LETTER_MAX_RETRIES,
            reprocess_callback=self._dlq_reprocess,
            account_name=account["name"],
        )
        self._connect_attempts = 0; self._last_connect_error: Optional[str] = None
        self._connect_flood_until: float = 0.0
        self._processing_times: List[float] = []; self._max_processing_times = 100
        self._session_rotate_task: Optional[asyncio.Task] = None; self._last_rotation = 0.0
        self._media_tasks: Set[asyncio.Task] = set()
        self._media_task_lock = asyncio.Lock()
        self._user_buttons_kb_rejected: bool = False
        # v17.6: مثبّتات مرصد «الوصول للمرسل وللرسالة» — كتابة facts فقط،
        # خارج المسار الحرج وفشل-آمن: بروفايل المحادثة/العضوية كل 6 ساعات،
        # وموضوع المنتدى عند أول ظهور لكل (chat_id, topic_id).
        self._v176_obs_lock = asyncio.Lock()
        self._v176_chat_ts: Dict[int, float] = {}
        self._v176_topic_seen: Set[Tuple[int, int]] = set()

    def set_bot(self, bot: Any) -> None: self._bot_ref = bot

    # ══ v18.6 محوّل بوتات الطلبات: مسار الإرسال الفوري (خارج الطابور) ══

    def _alert_bot_ref(self):
        """مرجع AlertBot من EnhancedTelegramBot — بلا استثناءات، None عند الغياب."""
        br = getattr(self, "_bot_ref", None)
        return getattr(br, "alert_bot", None) if br is not None else None

    async def _relay_send_with_retry(
        self, html_text: str, button: Optional[Tuple[str, str]], chat_id: int
    ) -> Tuple[bool, str]:
        """إرسال بطاقة التحويل مع 3 محاولات (backoff 0s/0.8s/2s) — بلا رمي استثناءات.

        الإعادات هنا (لا داخل AlertBot) كي تبقى send_bots_relay_card بسيطة
        أحادية المحاولة مثل send_plain. الفشل الثلاثي يعيد (False, آخر سبب).
        """
        ab = self._alert_bot_ref()
        if ab is None or not bool(getattr(ab, "enabled", False)):
            return False, "no_alert_bot"
        delays = (0.0, 0.8, 2.0)
        reason = "unknown"
        silent = bool(getattr(CFG, "BOTS_RELAY_SILENT", False))
        for d in delays:
            if d:
                await asyncio.sleep(d)
            try:
                ok, reason = await ab.send_bots_relay_card(
                    html_text, button=button, chat_id=chat_id, silent=silent
                )
            except Exception as e:
                reason = f"{type(e).__name__}: {str(e)[:120]}"
                ok = False
            if ok:
                return True, reason
        return False, reason

    async def _relay_bot_message(self, bot_label: str, event) -> None:
        """تحويل رسالة بوت مراقَب إلى قناة التنبيهات فوراً — فشل-آمن بالكامل.

        المسار: استخراج النص/اليوزر/الوقت ← كتم التكرار العابر للحسابات ←
        بناء البطاقة ← إرسال بإعادات ← عدّادات. أي خطأ غير متوقع يُبتلع
        ويُعدّ — لا يرتقي أبداً إلى المعالج الأصلي.
        """
        try:
            sender = getattr(event, "sender", None)
            sender_id = int(getattr(event, "sender_id", 0) or 0)
            msg = getattr(event, "message", None)
            text = str(
                getattr(msg, "message", "") or getattr(event, "raw_text", "") or ""
            ).strip()
            if not text:
                text = "📎 رسالة وسائط بلا نص"
            username = str(getattr(sender, "username", "") or "").strip().lstrip("@")
            msg_ts: Optional[float] = None
            try:
                _d = getattr(msg, "date", None)
                msg_ts = _d.timestamp() if _d else None
            except Exception:
                msg_ts = None
            # مفتاح مكرر فريد للبوت حتى بلا sender_id (مطابقة باسم عرض)
            _bot_key = sender_id
            if not _bot_key:
                try:
                    _bot_key = abs(hash(str(bot_label))) % 10_000_000
                except Exception:
                    _bot_key = 0
            ttl = int(getattr(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 120) or 0)
            if bots_relay_dedup_check(_bot_key, normalize_relay_name(text), ttl):
                await self._inc_stat("bots_relay_deduped")
                return
            html_card = build_bots_relay_card_html(
                bot_label, username, text, str(self.account.get("name", "")), msg_ts
            )
            button = ("محادثة البوت", f"https://t.me/{username}") if username else None
            chat_id = int(getattr(CFG, "BOTS_RELAY_CHANNEL_ID", 0) or 0)
            ok, reason = await self._relay_send_with_retry(html_card, button, chat_id)
            if ok:
                await self._inc_stat("bots_relay_sent")
                logger.info(
                    f"\U0001F916 bots_relay [{self.account['name']}] ← {bot_label} "
                    f"(msg={getattr(msg, 'id', 0)}) → قناة التنبيهات"
                )
            else:
                await self._inc_stat("bots_relay_failed")
                logger.warning(
                    f"bots_relay send failed [{self.account['name']}] ← {bot_label}: {reason}"
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            try:
                await self._inc_stat("bots_relay_failed")
            except Exception:
                pass
            logger.debug(
                f"bots_relay error [{self.account['name']}]: {type(e).__name__}: {str(e)[:120]}"
            )

    async def _inc_stat(self, name: str, delta: int = 1):
        async with self._stats_lock:
            if name in self._stats: self._stats[name] += delta

    async def _update_avg_time(self, time_ms: float):
        async with self._stats_lock:
            self._processing_times.append(time_ms)
            if len(self._processing_times) > self._max_processing_times: self._processing_times.pop(0)
            self._stats["avg_processing_time_ms"] = sum(self._processing_times) / len(self._processing_times) if self._processing_times else 0.0

    async def _update_decision_stats(self, decision: str, confidence: float):
        async with self._stats_lock:
            if decision == "accept": self._stats["accepted"] += 1
            elif decision == "review": self._stats["reviewed"] += 1
            else: self._stats["ignored"] += 1
            self._stats["total_confidence"] += confidence; self._stats["decisions_count"] += 1
            if self._stats["decisions_count"] > 0: self._stats["avg_confidence"] = self._stats["total_confidence"] / self._stats["decisions_count"]

    def _client_kwargs(self) -> Dict[str, Any]:
        return dict(
            api_id=self.account["api_id"],
            api_hash=self.account["api_hash"],
            device_model="Render Cloud", system_version="Linux", app_version="14.5.2",
            timeout=CFG.CONNECTION_TIMEOUT, connection_retries=5, retry_delay=5,
            auto_reconnect=False,
            sequential_updates=False,
            catch_up=bool(getattr(CFG, "TELEGRAM_CATCH_UP", True)),
        )

    async def _chat_info(self, client: TelegramClient, chat_id: int, message_id: int, chat_access_hash: Optional[int] = None, chat_username: Optional[str] = None, chat_title: Optional[str] = None) -> Dict[str, Any]:
        cache_key = chat_id; entity = None
        async with self._cache_lock: entity = self._entity_cache.get(cache_key)
        _v2_bg = False
        if entity is None and _hp.cp_v2() and getattr(CFG, "ALERT_LINK_FIXES_ENABLED", False):
            # v19.6.0: لا حل شبكي على مسار الإرسال — عنوان/يوزرنيم الحدث
            # يكفيان للبطاقة والروابط؛ الكيان يُحل في الخلفية للكاش (600 ث).
            _v2_bg = True
            if self._entity_negative_cache.get(cache_key) is None and cache_key not in self.__dict__.setdefault("_chat_bg_inflight", set()):
                self._chat_bg_inflight.add(cache_key)
                _lp.inc("v2_chat_info_bg")

                async def _ci_bg(_k=cache_key):
                    try:
                        _e = await asyncio.wait_for(self._entity_cb.call(
                            lambda: resolve_chat_entity(
                                client, {"chat_id": chat_id, "chat_access_hash": chat_access_hash,
                                         "username": chat_username})), timeout=15.0)
                        if _e is not None:
                            async with self._cache_lock:
                                self._entity_cache[_k] = _e
                    except Exception:
                        pass
                    finally:
                        self._chat_bg_inflight.discard(_k)
                spawn_bg(_ci_bg(), name="chat_info_bg")
        if entity is None and not _v2_bg:
            neg_cached = self._entity_negative_cache.get(cache_key)
            if neg_cached is None:
                # v19.5.0: سقف قابل للضبط (CHAT_INFO_TIMEOUT_S، افتراضي 15s كما
                # كان). تجاوزه لا يحجب التنبيه: يُبنى بالروابط الاحتياطية ويكمل
                # الحل خلفياً ليملأ الكاش للتنبيه التالي من نفس المحادثة.
                try:
                    _ci_to = float(getattr(CFG, "CHAT_INFO_TIMEOUT_S", 15.0) or 15.0)
                except Exception:
                    _ci_to = 15.0
                _ci_task = asyncio.ensure_future(self._entity_cb.call(
                    lambda: resolve_chat_entity(
                        client,
                        {"chat_id": chat_id, "chat_access_hash": chat_access_hash, "username": chat_username},
                    )
                ))
                _ci_timed_out = False
                try:
                    entity = await asyncio.wait_for(asyncio.shield(_ci_task), timeout=_ci_to)
                except asyncio.TimeoutError:
                    _ci_timed_out = True
                    logger.info(f"Entity resolution exceeded {_ci_to:.1f}s [{self.account['name']}] chat={chat_id} — alert built with fallback links; resolving in background")
                    entity = None

                    async def _ci_finish(_t=_ci_task, _k=cache_key):
                        try:
                            _e = await asyncio.wait_for(_t, timeout=15.0)
                            if _e is not None:
                                async with self._cache_lock:
                                    self._entity_cache[_k] = _e
                        except Exception:
                            pass
                    spawn_bg(_ci_finish(), name="chat_info_bg")
                except CircuitBreakerOpen as e:
                    logger.debug(f"Entity resolution circuit open [{self.account['name']}]: {e}")
                    entity = None
                except FloodWaitError as e:
                    logger.warning(f"FloodWait resolving entity [{self.account['name']}]: {e.seconds}s")
                    entity = None
                except Exception as e:
                    logger.debug(f"Entity resolution failed [{self.account['name']}]: {e}")
                    entity = None
                if entity is not None:
                    async with self._cache_lock: self._entity_cache[cache_key] = entity
                elif not _ci_timed_out:
                    self._entity_negative_cache[cache_key] = True
        if not getattr(CFG, "ALERT_LINK_FIXES_ENABLED", False):
            # ══ المسار القديم حرفياً (الأعلام مطفأة) ══
            uname = getattr(entity, "username", None) if entity else None
            links = build_telegram_links(chat_id, message_id, username=uname)
            title = None
            if entity: title = getattr(entity, "title", None) or getattr(entity, "first_name", None)
            return {"entity": entity, "title": title, "group_link": links["group"], "msg_link": links["message"]}
        # ══ v17.5 (أ1): مرشّحو username — entity.username ← أول username نشط
        # في entity.usernames ← chat_username القادم من الحدث ← بروفايل
        # المحادثة (أ2). فشل الحلّ لا يُلغي اسماً صالحاً جاء من الحدث —
        # تخرج روابط t.me/c/… (للأعضاء فقط) لمجموعة عامة رغم أن الحدث
        # يحمل chat_username صالحاً (P1/P18).
        profile: Optional[Dict[str, Any]] = self._chat_profile_cache.get(chat_id)
        title = None
        cand = ""
        if entity:
            title = getattr(entity, "title", None) or getattr(entity, "first_name", None)
            cand = _mc_clean_username(getattr(entity, "username", None))
            if not cand:
                try:
                    for _ru in (getattr(entity, "usernames", None) or []):
                        if getattr(_ru, "active", True):
                            _cu = _mc_clean_username(getattr(_ru, "username", None))
                            if _cu:
                                cand = _cu
                                break
                except Exception:
                    pass
        if not title and _v2_bg:
            title = chat_title or (profile or {}).get("title") or None
        if not cand:
            cand = _nav_valid_username(chat_username) and _mc_clean_username(chat_username) or ""
        if not cand and profile:
            cand = _nav_valid_username(profile.get("chat_username")) and _mc_clean_username(profile.get("chat_username")) or ""
        links = build_telegram_links(chat_id, message_id, username=cand or None)
        msg_link = links.get("message") or "#"
        group_link = links.get("group") or "#"
        # link_quality — يدخل الإيصال لاحقاً (مواصفة أ1):
        # public (username نشط) | member_only (t.me/c/…) | none | uncertain
        if cand:
            link_quality = "public"
        elif msg_link.startswith("https://t.me/c/"):
            link_quality = "member_only"
        elif int(message_id or 0) > 0 and msg_link == "#":
            # (أ4): سلوك غير مؤكد — توجد رسالة لكن لا يمكن بناء رابط
            # (مجموعة عادية بلا username / منتدى بلا معلومات كافية) —
            # يُسجل uncertain بدل اختلاق رابط (مواصفة أ4).
            link_quality = "uncertain"
        else:
            link_quality = "none"
        # (أ4): مواضيع المنتديات — General(1) بلا معامل؛ أي topic_id>1
        # يُدرج قبل msg في الصيغة المرجعية (message_context يفعل ذلك) —
        # الصيغة موثقة باختبار test_alert_link_inputs.py.
        # (أ2): بروفايل المحادثة — تحديث عند أول رسالة + حفظ DB خلفياً.
        try:
            if cand or title:
                _prof = dict(profile or {})
                if cand:
                    _prof["chat_username"] = cand
                if title:
                    _prof["title"] = title
                _prof["is_public"] = bool(cand)
                self._chat_profile_cache[chat_id] = _prof
                if cand:
                    from task_util import spawn_bg as _sp
                    _sp(
                        self.db.update_chat_profile(int(chat_id), chat_username=cand, is_public=True),
                        name=f"chat_profile_{self.account['name']}_{chat_id}",
                    )
        except Exception:
            pass
        return {"entity": entity, "title": title, "group_link": group_link, "msg_link": msg_link,
                "username": cand or None, "link_quality": link_quality, "invite_link": None}

    async def _ensure_invite_link(self, client: TelegramClient, chat_id: int) -> Optional[str]:
        """v17.5 (أ3) — روابط الدعوة للمصادر الخاصة، خلف
        ALERT_INVITE_EXPORT_ENABLED (افتراضي false حتى موافقة المالك).

        * مرة لكل مصدر خاص خارج المسار الساخن (نتيجة تُحفظ على sources).
        * تفضيل الرابط الأساسي الموجود (GetFullChannel.exported_invite) —
          لا إنشاء رابط جديد إلا إن سمحت الصلاحية (can_invite_users).
        * فشل الصلاحية يُخزّن سلبياً 24 ساعة (invite_checked_at) ولا
          يُعاد في كل تنبيه.
        * لا تصدير للمجموعات العامة إطلاقاً.
        """
        if not getattr(CFG, "ALERT_INVITE_EXPORT_ENABLED", False):
            return None
        s_cid = str(int(chat_id or 0))
        if not s_cid.startswith("-100"):
            return None  # لا تصدير للمجموعات العامة إطلاقاً
        now = time.time()
        try:
            src = None
            try:
                src = await self.db.get_source(int(chat_id))
            except Exception:
                src = None
            if src:
                il = str(src.get("invite_link") or "").strip()
                if il:
                    return il
                checked = src.get("invite_checked_at")
                if checked and (now - float(checked)) < 86400:
                    return None  # فحص سابق (سلبي/عاجز) — لا إعادة كل تنبيه
        except Exception:
            pass
        try:
            from telethon.tl.functions.channels import GetFullChannelRequest
            from telethon.tl.types import InputChannel
            full = await client(GetFullChannelRequest(InputChannel(int(s_cid[4:]), 0)))
            fc = getattr(full, "full_chat", None)
            link = ""
            for inv in (getattr(fc, "exported_invite", None) or []):
                link = str(getattr(inv, "link", "") or "")
                break
            if not link:
                link = str(getattr(fc, "invite_link", "") or "")
            can_invite = bool(getattr(fc, "can_invite_users", False)) or bool(link)
            if link and not can_invite:
                link = ""
            try:
                await self.db.update_chat_profile(
                    int(chat_id), invite_link=link or None, invite_checked_at=now)
            except Exception:
                pass
            if link:
                logger.info(f"[ALERT] invite link ready for private source chat={chat_id} (owner-approved export)")
            else:
                logger.debug(f"[ALERT] invite export: no usable primary link for chat={chat_id} (can_invite={can_invite})")
            return link or None
        except Exception as e:
            # فشل الصلاحية/الشبكة → سلبي 24 ساعة بلا إعادة كل تنبيه
            try:
                await self.db.update_chat_profile(int(chat_id), invite_checked_at=now)
            except Exception:
                pass
            logger.debug(f"ensure_invite_link failed chat={chat_id}: {type(e).__name__}: {str(e)[:120]}")
            return None

    def _build_alert(self, sender: Dict, chat: Dict, keyword: str, text: str, analysis: Dict = None, contact_target: Any = None, context: Any = None) -> Tuple[str, Optional[List]]:
        data_view = {
            "sender_id": sender.get("id", 0) or 0,
            "sender_username": sender.get("username"),
            "sender_usernames": sender.get("usernames"),
            "sender_display": sender.get("display"),
            "text": text,
            "chat_id": chat.get("id"),
            "message_id": chat.get("message_id"),
            "chat_username": chat.get("username"),
        }
        built = _build_alert_v108(
            data_view, analysis,
            msg_link=chat.get("msg_link"),
            group_link=chat.get("group_link"),
            contact_target=contact_target,
            context=context,
        )
        return built["text"], built["buttons"]

    async def connect(self) -> bool:
        async with self._connect_lock:
            if self.is_connected and self.client and self._is_client_alive(self.client): return True
            await self._cleanup_old_client()
            self._connect_attempts += 1; self._stats["connect_attempts"] += 1
            account = self.account; session_name = account["session"]
            for attempt in range(1, 4):
                client: Optional[TelegramClient] = None
                try:
                    logger.info(f"Connecting {account['name']} (attempt {attempt}/3)")
                    from telethon.sessions import StringSession
                    session_string = (account.get("session_string") or "").strip()
                    secure_path = f"{session_name}.session.enc"
                    plain_path = str(CFG.SESSIONS_DIR / f"{session_name}.session")
                    if CFG.SECURE_SESSIONS and os.path.exists(secure_path):
                        from config import SecretManager; SecretManager.decrypt_session(secure_path, plain_path)
                    client_kwargs = self._client_kwargs()
                    if session_string:
                        client = TelegramClient(await self._make_session(session_string), **client_kwargs)
                    elif os.path.exists(plain_path) or os.path.exists(f"{session_name}.session"):
                        session_ref = plain_path if os.path.exists(plain_path) else session_name
                        client = TelegramClient(session=session_ref, **client_kwargs)
                    else:
                        logger.error(
                            f"No session for {account['name']} - set its *_SESSION_STRING env var "
                            f"in Render (generate a StringSession locally via telethon)"
                        )
                        self._last_connect_error = "No session - set *_SESSION_STRING env var"
                        self._stats["last_error"] = "No session - set *_SESSION_STRING env var"
                        return False
                    await client.connect()
                    if not await client.is_user_authorized():
                        logger.error(
                            f"Session for {account['name']} is expired/revoked - "
                            f"generate a fresh StringSession and update its *_SESSION_STRING env var in Render"
                        )
                        try: await client.disconnect()
                        except Exception: pass
                        self._last_connect_error = "Session expired - update *_SESSION_STRING env var"
                        self._stats["last_error"] = "Session expired - update *_SESSION_STRING env var"
                        return False
                    me = await client.get_me()
                    register_self_sender(getattr(me, "id", 0))
                    # v14.10.0: تخزين هوية الحساب للوحة (قراءة خاملة لاحقاً)
                    try:
                        _first = (getattr(me, "first_name", None) or "").strip()
                        _last = (getattr(me, "last_name", None) or "").strip()
                        self.me_info = {
                            "id": int(getattr(me, "id", 0) or 0) or None,
                            "username": getattr(me, "username", None),
                            "name": (_first + (" " + _last if _last else "")).strip() or None,
                            "phone": getattr(me, "phone", None),
                        }
                    except Exception:
                        pass
                    logger.info(f"Connected {account['name']} as @{me.username or me.id}")
                    self.client = client; self.is_connected = True; self.started_at = time.time()
                    self._last_connect_error = None; self._stats["last_error"] = None
                    await self._register_handler()
                    self._start_state_services()
                    await self._reconnect.start()
                    self._start_session_rotation()
                    if getattr(CFG, "TARGET_MEMBERSHIP_CHECK", True):
                        try:
                            spawn_bg(self.check_target_membership(), name=f"membership_check_{self.account['name']}")
                        except Exception:
                            pass
                    return True
                except SessionPasswordNeededError:
                    logger.error(f"2FA required for {account['name']} - skipping")
                    if client: await client.disconnect()
                    self._last_connect_error = "2FA required"; self._stats["last_error"] = "2FA required"; return False
                except AuthKeyDuplicatedError:
                    logger.error(f"Session duplicated for {account['name']} - another active session is using the same key")
                    if client: await client.disconnect()
                    import time as _time_mod
                    _ts = int(_time_mod.time())
                    for p in (f"{session_name}.session", str(CFG.SESSIONS_DIR / f"{session_name}.session")):
                        try:
                            quarantined = f"{p}.duplicated-{_ts}"
                            os.rename(p, quarantined)
                            logger.warning(f"Quarantined duplicated session: {p} -> {quarantined}")
                        except FileNotFoundError:
                            pass
                        except OSError as qe:
                            logger.warning(f"Quarantine failed for {p}: {qe} (leaving in place)")
                    self._last_connect_error = "AuthKeyDuplicated"; self._stats["last_error"] = "AuthKeyDuplicated"; return False
                except FloodWaitError as e:
                    wait = max(0, int(getattr(e, "seconds", 0) or 0))
                    self._connect_flood_until = time.time() + wait
                    self._last_connect_error = f"FloodWait {wait}s"
                    self._stats["last_error"] = f"FloodWait {wait}s"
                    logger.warning(
                        f"FloodWait while connecting {account['name']}: must wait {wait}s "
                        f"(recovery ~{time.strftime('%H:%M:%S', time.localtime(self._connect_flood_until))})"
                    )
                    if client:
                        try: await client.disconnect()
                        except Exception: pass
                    return False
                except Exception as e:
                    error_msg = str(e); self._last_connect_error = error_msg[:200]; self._stats["last_error"] = error_msg[:200]
                    logger.error(f"Connect error {account['name']} [{attempt}/3]: {type(e).__name__}: {error_msg[:150]}")
                    if client:
                        try: await client.disconnect()
                        except Exception: pass
                    if attempt < 3: await asyncio.sleep(5 * attempt)
            return False

    async def _cleanup_old_client(self):
        if self.client:
            if self._handler_func is not None:
                try: self.client.remove_event_handler(self._handler_func)
                except Exception as e: logger.debug(f"remove_event_handler failed [{self.account['name']}]: {e}")
            self._handler_func = None
            if self._deleted_handler_func is not None:
                try: self.client.remove_event_handler(self._deleted_handler_func)
                except Exception as e: logger.debug(f"remove deleted-handler failed [{self.account['name']}]: {e}")
            self._deleted_handler_func = None
            try: await self.client.disconnect()
            except Exception as e: logger.debug(f"disconnect during cleanup failed [{self.account['name']}]: {e}")
            self.client = None
        self.is_connected = False

    async def _register_handler(self):
        if self._handler_func is not None and self.client:
            try: self.client.remove_event_handler(self._handler_func)
            except Exception as e: logger.debug(f"remove_event_handler (pre-register) failed [{self.account['name']}]: {e}")
        if self._deleted_handler_func is not None and self.client:
            try: self.client.remove_event_handler(self._deleted_handler_func)
            except Exception as e: logger.debug(f"remove deleted-handler (pre-register) failed [{self.account['name']}]: {e}")
            self._deleted_handler_func = None

        @self.client.on(events.NewMessage())
        async def _handler(event: events.NewMessage.Event):
            await self._ingest_event(event)
        self._handler_func = _handler
        # v19.6.0: ختم لحظة وصول التحديث من المقبس (قياس فقط)
        _lp.install_rx_stamp(self.client)

        @self.client.on(events.MessageDeleted())
        async def _deleted_handler(event: events.MessageDeleted.Event):
            await self._handle_deleted_event(event)
        self._deleted_handler_func = _deleted_handler

        # ══ v19.4.0: الرسائل المعدّلة (كانت لا تُلتقط إطلاقاً) ══
        if self._edited_handler_func is not None:
            try: self.client.remove_event_handler(self._edited_handler_func)
            except Exception: pass
            self._edited_handler_func = None
        if bool(getattr(CFG, "CAPTURE_EDITED_ENABLED", False)):
            @self.client.on(events.MessageEdited())
            async def _edited_handler(event: events.MessageEdited.Event):
                await self._handle_edited_event(event)
            self._edited_handler_func = _edited_handler
        logger.info(f"Event handler registered for {self.account['name']}")

    async def _ingest_event(self, event: Any, *, source: str = "live") -> None:
        """v19.4.0: جسم معالج الالتقاط (كان مضمَّناً في _handler).

        source: "live" (NewMessage) أو "edited" (MessageEdited) أو
        "backfill" (استرجاع السجل عند الإقلاع) — المسار واحد للجميع.
        """
        start_time = time.perf_counter()
        _t_recv = time.time()
        _rx = _lp.event_rx_ts(event) if source == "live" else None
        # v19.4.0 (B3): تهيئة مبكرة — كان معالج الاستثناء يقرأ هذين
        # الاسمين قبل تعريفهما فيرفع NameError ويضيع الحدث بصمت.
        _event_queued = False
        event_data: Optional[Dict[str, Any]] = None
        try:
            if source == "live":
                if _rx is not None:
                    _lp.rec("rx_to_handler_ms", (_t_recv - _rx) * 1000.0, maxlen=4000)
                    try:
                        _md0 = event.message.date
                        if _md0 is not None:
                            _lp.rec("tg_stamp_to_rx_ms",
                                    (_rx - _md0.timestamp()) * 1000.0, maxlen=4000)
                    except Exception:
                        pass
                else:
                    # بلا ختم = لم يمر بـ _updates_queue (سد فجوات getDifference
                    # أو تحويل UpdateShort*) — تأخره من ختم الرسالة يُقاس منفصلاً
                    # ليُفصل تأخر الدفع الحي عن تأخر الاسترداد في المجموع.
                    _lp.inc("rx_unstamped")
                    try:
                        _md1 = event.message.date
                        if _md1 is not None:
                            _lp.rec("tg_stamp_to_handler_unstamped_ms",
                                    (_t_recv - _md1.timestamp()) * 1000.0, maxlen=4000)
                    except Exception:
                        pass
            if event.out: return
            if event.chat_id == CFG.ADMIN_CHAT_ID: return
            # ══ v15.0 (طلب المالك — «الالتقاط حتى من البوتات») ══
            # الحارس القديم كان يهمل كل رسائل البوتات كلياً. الآن:
            # البوتات تُلتقط مثل أي مرسل، وحماية حلقة الصدى الذاتية
            # عبر is_self_sender (بوت التنبيهات + حسابات المراقبة
            # المسجلة عند الاتصال) قبل أي عدّ أو التقاط — والحارس
            # الثاني باقٍ في _validate_event (echo guard البطاقات).
            if event_sender_gate(
                getattr(event, "sender_id", 0), event.sender,
                chat_id=getattr(event, "chat_id", None),
            ):
                return
            # ══ v15.6.0: عدّاد التقاط البوتات — صدق الرصد في /health/full ══
            # رسائل البوتات الخارجية تُلتقط منذ v15.0 (CAPTURE_FROM_BOTS=true
            # افتراضي) — العدّاد يجعل الميزة مرئية قابلة للتحقق لا افتراضية.
            try:
                if event.sender is not None and bool(getattr(event.sender, "bot", False)):
                    self._stats["bot_messages_captured"] = self._stats.get("bot_messages_captured", 0) + 1
            except Exception:
                pass
            # ══ v18.6 (طلب المالك — «يحول تنبيهات البوتات الثلاثة فور وصولها») ══
            # محوّل فوري خارج الطابور: رسائل S-bot/Engazz/طلبات تُبنى بطاقتها
            # وتُرسل إلى قناة التنبيهات لحظة الوصول عبر AlertBot — بلا انتظار
            # طابور ولا كلمات مفتاحية. يعمل حتى مع CAPTURE_FROM_BOTS=false
            # (ميزة مستقلة)، والرسالة المحوَّلة لا تدخل الطابور (منع تكرار
            # البطاقة نفسها في القناة). الطوارئ الجديدة (catch_up) لا تُحوَّل.
            try:
                _relay_label = bots_relay_match(
                    event.sender, getattr(event, "sender_id", 0)
                )
            except Exception:
                _relay_label = None
            if _relay_label:
                _relay_msg = event.message
                _relay_date = getattr(_relay_msg, "date", None)
                _relay_fresh = (
                    not _relay_date
                    or self.started_at <= 0
                    or _relay_date.timestamp() >= self.started_at - 5
                )
                if _relay_fresh:
                    spawn_bg(
                        self._relay_bot_message(_relay_label, event),
                        name=f"bots_relay_{self.account['name']}_{getattr(_relay_msg, 'id', 0)}",
                    )
                    if bool(getattr(CFG, "BOTS_RELAY_SKIP_PIPELINE", True)):
                        processing_time = (time.perf_counter() - start_time) * 1000
                        await self._update_avg_time(processing_time)
                        await self._inc_stat("messages_processed")
                        return
            if not bool(getattr(CFG, "CAPTURE_FROM_BOTS", True)):
                # بديل التبديل اليدوي: استعادة سلوك التجاهل القديم
                # بلا نشر جديد (CAPTURE_FROM_BOTS=false).
                if event.sender and getattr(event.sender, "bot", False): return
            msg_date = event.message.date
            _pre_late = False
            if source == "edited":
                # الرسالة المعدّلة تُقاس بلحظة التعديل لا بتاريخها الأصلي
                msg_date = getattr(event.message, "edit_date", None) or msg_date
            if msg_date and self.started_at > 0:
                if msg_date.timestamp() < self.started_at - 5:
                    # v19.4.0: كانت كل رسالة أقدم من لحظة الاتصال تُرمى بلا
                    # أي أثر (فقد كامل بعد إعادة التشغيل/الاتصال). مع
                    # LATE_EVENTS_ENABLED تمر موسومة متأخرة وتحكمها بوابة
                    # العمر الموحدة (سقف LATE_EVENT_MAX_AGE_SECONDS).
                    if not bool(getattr(CFG, "LATE_EVENTS_ENABLED", False)):
                        _dtrace("capture", "before_connect", {
                            "chat_id": event.chat_id,
                            "message_id": getattr(event.message, "id", None)}, ring=False)
                        return
                    _pre_late = True
            if _capture.enabled and source != "edited":
                self._fast_capture(event)
            early_key = (event.chat_id, event.message.id)
            if source == "edited":
                early_key = (event.chat_id, event.message.id, "e",
                             fast_hash(str(getattr(event.message, "message", "") or "")))
            if early_key in _early_delivery_dedup:
                await self._inc_stat("duplicates")
                return
            # ═══ v14.6.0: رسالة النشاط الدورية — استثناء مبكر قبل أي عدّ ═══
            # (لا تُحسب طلباً، ولا مكرراً، ولا تدخل الطابور أصلاً)
            try:
                if is_activity_message(event.message.message if event.message else ""):
                    await self._inc_stat("activity_echo_skipped")
                    return
            except Exception:
                pass
            # ═══ v14.6.0 Activity Maintenance: تسجيل النشاط الحقيقي فور قبول الحدث ═══
            # قبل أي فلترة دلالية — أي رسالة جديدة من مجموعة مراقَبة تعني أن الاستقبال حي.
            # تعيينات ذرّية بلا I/O — لا تحجب event loop ولا تعيد ترتيب المسار الساخن.
            self.last_event_ts = time.time()
            self.last_event_chat_id = int(event.chat_id or 0)
            self.last_event_sender_id = int(getattr(event, "sender_id", 0) or 0)
            self.events_received += 1
            try:
                br = getattr(self, "_bot_ref", None)
                if br is not None and getattr(br, "note_real_activity", None):
                    br.note_real_activity(
                        self.account["name"], self.last_event_chat_id, self.last_event_sender_id
                    )
            except Exception:
                pass
            _early_delivery_dedup[early_key] = True
            if CFG.SENDER_MENTION_FIX_ENABLED:
                try:
                    _snd = getattr(event, "sender", None)
                    _sid = getattr(event, "sender_id", None)
                    if _snd is not None and _sid and not bool(getattr(_snd, "min", False)):
                        _ah = getattr(_snd, "access_hash", None)
                        if isinstance(_ah, int) and _ah != 0:
                            if account_hash_store.record(self.account["name"], int(_sid), _ah):
                                spawn_bg(
                                    self._persist_account_hash(int(_sid), _ah),
                                    name=f"persist_hash_{self.account['name']}_{_sid}",
                                )
                except Exception as cap_err:
                    logger.debug(f"account_hash capture [{self.account['name']}]: {type(cap_err).__name__}")
                try:
                    _fid = getattr(event.message, "from_id", None)
                    if isinstance(_fid, (InputPeerUser, InputPeerUserFromMessage)):
                        # ══ v15.0: التقاط input_sender خلفياً — صفر انتظار
                        # في المسار الحرج للالتقاط. كان await بسقف 0.5s
                        # على كيان بارد يؤخر دخول الرسالة للطابور ويعطّل
                        # استقبال أحداث الحسابات الأخرى. سلّم الذكر عند
                        # الإرسال يملك بدائل جاهزة إذا لم يصل الالتقاط
                        # الخلفي بعد (InputUserFromMessage/own_view/
                        # hash-store) — فلا فقدان وظيفة إطلاقاً.
                        spawn_bg(
                            self._capture_recent_input_sender(event),
                            name=f"input_sender_cap_{self.account['name']}_{getattr(event.message, 'id', 0)}",
                        )
                except Exception as ins_err:
                    logger.debug(f"input_sender capture [{self.account['name']}]: {type(ins_err).__name__}")
            _t_td = time.perf_counter()
            _snd_missing = getattr(event, "sender", None) is None and bool(getattr(event, "sender_id", None))
            event_data = await self._event_to_dict(event)
            _td_ms = (time.perf_counter() - _t_td) * 1000.0
            _lp.rec("cap_to_dict_ms", _td_ms, maxlen=4000)
            if _snd_missing:
                _lp.inc("cap_sender_missing")
                _lp.rec("cap_sender_fetch_wait_ms", _td_ms, maxlen=1000)
            try:
                _lm = event_data.setdefault("_lat", {})
                if _rx is not None:
                    _lm.setdefault("rx", _rx)
                _lm.setdefault("recv", _t_recv)
            except Exception:
                pass
            if source != "live":
                event_data["_source"] = source
            if source == "edited":
                try:
                    _ed = getattr(event.message, "edit_date", None)
                    if _ed is not None:
                        event_data["msg_date_ts"] = float(_ed.timestamp())
                    event_data["_edited"] = True
                except Exception:
                    pass
            if _pre_late:
                event_data["_late"] = True
                await self._inc_stat("late_captured")
            if source != "edited":
                self._note_cursor(event_data.get("chat_id"), event_data.get("message_id"),
                                  event_data.get("msg_date_ts"))
            # ══ v17.6: مرصد «الوصول للمرسل وللرسالة» — spawn_bg خارج
            # المسار الحرج: بروفايل المحادثة (أول رسالة ثم ≤6 ساعات)،
            # موضوع المنتدى عند أول ظهور، عضوية الحساب، تفاصيل
            # access_hash للمرسل. فشل-آمن بالكامل — لا يؤثر على
            # الالتقاط ولا على التنبيه إطلاقاً.
            spawn_bg(
                self._v176_chat_observability(event, event_data),
                name=f"v176_obs_{self.account['name']}_{event_data.get('message_id')}",
            )
            # ══ v15.4.1: بوابة الندرة عند لحظة الوصول — القديم لا يدخل
            # الطابور أصلاً (بلا صف DB ولا إخلاء ولا هدر عمال). فيض
            # catch_up يحذف هنا بتكلفة صفر بدل تشبع الطابور. ما وصل
            # طازجاً يُختم "_fresh_at_capture" ولا يُعاقب لاحقاً على
            # انتظار الطابور (إصلاح حلقة الموت: صفر تنبيهات دائم).
            _cap_gate_dec = get_alert_gate().evaluate_event(event_data, stage="capture")
            if not _cap_gate_dec.allowed:
                self._stale_log_seq += 1
                if self._stale_log_seq <= 3 or self._stale_log_seq % 100 == 0:
                    _cm = _cap_gate_dec.meta or {}
                    logger.info(
                        f"⏳ stale event dropped [capture] | chat={_cm.get('chat_id')} "
                        f"msg={_cm.get('message_id')} | age={_cm.get('age_seconds')}s "
                        f"> limit={_cm.get('limit_seconds')}s (v15.4.1 arrival-freshness, "
                        f"never queued, dropped#{self._stale_log_seq})"
                    )
                await self._inc_stat("stale_capture_dropped")
                _dtrace("capture", "stale", event_data,
                        age_s=(_cap_gate_dec.meta or {}).get("age_seconds"))
                processing_time = (time.perf_counter() - start_time) * 1000
                await self._update_avg_time(processing_time)
                return
            # ══ v19.0.0 (R17/R18): الرفض المبكر قبل الطابور ══
            # كانت كل رسالة تمر بطابور DB بعيد (~400ms لكل رحلة) قبل أن
            # تُرفض بالبوابة السريعة في العامل — فيمتلئ الطابور بما سيُرفض
            # حتماً ويُسقط صمام القبول رسائل حقيقية. الآن: نفس قرار
            # FastGate (مكافئ no_keyword) يُطبق هنا أولاً، بضمانات تمنع
            # فقدان أي تنبيه (allowlist وقواعد allow تُعطّله).
            try:
                _t_er = time.perf_counter()
                _er_hit = await self._early_fast_reject(event_data)
                _lp.rec("cap_early_reject_ms", (time.perf_counter() - _t_er) * 1000.0, maxlen=4000)
                if _er_hit:
                    await self._inc_stat("early_fast_rejected")
                    _dtrace("capture", "no_acceptance_term", event_data, ring=False)
                    try:
                        from unified_alerts.stats import get_unified_stats as _gus
                        _gus().inc("capture_early_fast_rejected")
                    except Exception:
                        pass
                    processing_time = (time.perf_counter() - start_time) * 1000
                    await self._update_avg_time(processing_time)
                    await self._inc_stat("messages_processed")
                    return
            except Exception as _er_err:
                logger.debug(f"early reject skipped [{self.account['name']}]: {type(_er_err).__name__}")
            # ══ v19.5.0: تحليل كامل لحظة الالتقاط (طلب المالك: التنبيه ≤ 5 ثوانٍ) ══
            # قياس حي: ~1100 رسالة/13 دقيقة دخلت المسار الثقيل (4–6 رحلات DB
            # لكل منها) ليخرج منها ~10 تنبيهات فقط — غير الطلبات كانت تخنق مجمع
            # DB فيتأخر الطلب الحقيقي دقائق. المحلل نفسه (ذاكرة، ~1.3ms) يحكم
            # هنا: ignore ⇒ لا طابور ولا DB إطلاقاً؛ accept/review ⇒ يمضي فوراً.
            # لا يُسقط ما قد يرقّيه المسار الكامل: قائمة السماح وقواعد allow
            # (كلاهما مخزّن بالذاكرة) تُفحص قبل الرفض.
            try:
                _t_pa = time.perf_counter()
                _pa_hit = await self._pre_analyze_reject(event_data)
                _lp.rec("cap_pre_analyze_ms", (time.perf_counter() - _t_pa) * 1000.0, maxlen=4000)
                if not _pa_hit:
                    _lat_mark(event_data, "decided")
                    _lp.rec("cap_recv_to_decided_ms", (time.time() - _t_recv) * 1000.0, maxlen=2000)
                if _pa_hit:
                    processing_time = (time.perf_counter() - start_time) * 1000
                    await self._update_avg_time(processing_time)
                    await self._inc_stat("messages_processed")
                    return
            except Exception as _pa_err:
                logger.debug(f"pre-analyze skipped [{self.account['name']}]: {type(_pa_err).__name__}")
            # ══ v15.5.0: صمام قبول عند الالتقاط — لا إطعام طابور محكوم عليه ══
            # عمق الطابور ≥ QUEUE_ADMISSION_MAX → الرسالة لن تُعالج ضمن
            # سقف انتظار 600s أبداً (المعدل التاريخي أثبت ذلك: 15266
            # stale_dropped_queue_wait) — تسقط هنا بتكلفة صفر (بلا صف
            # DB بلا ذاكرة بلا عمال) بدل أن تتضخم الطابور وتنفجر الذاكرة
            # (hard_reset ×3). القراءة سريعة (mirror بلا DB hit).
            try:
                _adm_max = int(getattr(CFG, "QUEUE_ADMISSION_MAX", 400) or 0)
                # الوسائط مستثناة: مسارها (_spawn_media_task) لا يغذي
                # processing_queue أصلاً — الصمام للنص/الطابور فقط.
                if _adm_max > 0 and not event_data.get("has_media") and int(await self.db.queue_size()) >= _adm_max:
                    from unified_alerts.stats import get_unified_stats as _gus
                    _gus().inc("capture_rejected_queue_full")
                    _dtrace("capture", "queue_full", event_data)
                    self._stale_log_seq += 1
                    if self._stale_log_seq <= 3 or self._stale_log_seq % 100 == 0:
                        logger.warning(
                            f"🚦 admission valve [{self.account['name']}] | "
                            f"chat={event_data.get('chat_id')} msg={event_data.get('message_id')} | "
                            f"queue>={_adm_max} — dropped at capture (never queued, "
                            f"dropped#{self._stale_log_seq})"
                        )
                    processing_time = (time.perf_counter() - start_time) * 1000
                    await self._update_avg_time(processing_time)
                    await self._inc_stat("messages_processed")
                    return
            except Exception:
                pass  # فشل-آمن: فشل قياس العمق لا يمنع الالتقاط
            _event_queued = False
            if event_data.get("has_media"):
                media = event.message.media
                event_data["media_object"] = media if event_data["media_type"] in ("photo", "document") else None
                await self._spawn_media_task(event_data)
                if _capture.enabled:
                    _capture.mark_queued(event_data.get("chat_id"), event_data.get("message_id"))
                processing_time = (time.perf_counter() - start_time) * 1000
                await self._update_avg_time(processing_time)
                await self._inc_stat("media_processed"); await self._inc_stat("messages_processed")
                return
            # v15.5.0 Fresh-First: الطازج بأولوية أعلى من كل التراكم القديم
            # (5 افتراضي / 7 نص قديم / 9 إعادة إدراج نظامية) — السحبة
            # priority DESC تلتقطه فوراً بدل أن يموت انتظاراً خلف تراكم
            # محكوم عليه. القديم المتبقي تنظيفه دوريّ بلا خسارة (v15.4.1).
            priority = int(getattr(CFG, "QUEUE_FRESH_PRIORITY", 8) or 8) if event_data.get("has_text") else 3
            # v19.4.1: المسترد (سحب الإقلاع/المعدّل/المتأخر) أدنى من الحي كي لا يؤخره
            if event_data.get("has_text") and (event_data.get("_source") or event_data.get("_late")):
                priority = min(priority, int(getattr(CFG, "QUEUE_RECOVERED_PRIORITY", 6) or 6))
            # ══ v19.2.0: المسار السريع — معالجة فورية من الذاكرة ══
            # النص الطازج يُسلَّم لعمال المسار السريع في اللحظة نفسها
            # (الحفظ الدائم يجري بالتوازي كصف in_flight). أي تعذر
            # (معطل/ممتلئ) → المسار الدائم القديم حرفياً.
            _fast_ok = False
            try:
                _lat_mark(event_data, "capture")
                event_data["_lat"]["capture"] = float(event_data.get("timestamp") or time.time())
            except Exception:
                pass
            _lat_mark(event_data, "dispatch")
            if event_data.get("has_text"):
                try:
                    _fd = getattr(self._bot_ref, "fast_dispatch", None)
                    if _fd is not None:
                        _fast_ok = bool(_fd(event_data, priority))
                except Exception as _fd_err:
                    logger.debug(f"fast lane skipped [{self.account['name']}]: {type(_fd_err).__name__}")
                    _fast_ok = False
            if _fast_ok:
                queue_result = 1
            else:
                queue_result = await self.db.add_to_queue(event_data, priority=priority)
            _event_queued = queue_result > 0
            if queue_result > 0:
                await self._inc_stat("queue_processed")
            elif queue_result == -2:
                logger.warning(
                    f"add_to_queue backpressure [{self.account['name']}] "
                    f"chat={event_data.get('chat_id')} msg={event_data.get('message_id')} "
                    f"— DB unhealthy, routing to DLQ"
                )
                await self._inc_stat("queue_backpressure")
                await self._dlq.push(
                    event_data,
                    RuntimeError("add_to_queue: db_unhealthy (backpressure)"),
                    retry_count=0,
                )
            else:
                logger.error(
                    f"add_to_queue failed [{self.account['name']}] "
                    f"chat={event_data.get('chat_id')} msg={event_data.get('message_id')} "
                    f"result={queue_result} — routing to DLQ"
                )
                await self._inc_stat("queue_insert_failed")
                await self._dlq.push(
                    event_data,
                    RuntimeError(f"add_to_queue: insert failed (result={queue_result})"),
                    retry_count=0,
                )
            if _capture.enabled:
                _capture.mark_queued(event_data.get("chat_id"), event_data.get("message_id"))
            processing_time = (time.perf_counter() - start_time) * 1000
            await self._update_avg_time(processing_time)
            await self._inc_stat("messages_processed")
        except Exception as e:
            logger.error(f"Handler error [{self.account['name']}]: {e}")
            await self._inc_stat("errors"); self._stats["last_error"] = str(e)
            # v19.4.0 (B7): الحدث لم يُحفظ — حرّر مفتاح التكرار المبكر كي
            # تُعالج نسخة الحساب الآخر من نفس الرسالة بدل رميها كمكرر.
            if not _event_queued:
                try:
                    _ek = (getattr(event, "chat_id", None), getattr(getattr(event, "message", None), "id", None))
                    _early_delivery_dedup.pop(_ek, None)
                except Exception:
                    pass
            _dtrace("capture", "handler_error", event_data, error=type(e).__name__)
            try:
                if (not _event_queued) and event_data:
                    await self._dlq.push(
                        event_data,
                        RuntimeError(f"handler_crash: {type(e).__name__}: {str(e)[:150]}"),
                        retry_count=0,
                    )
            except Exception as dlq_e:
                logger.debug(f"DLQ push after handler crash failed: {dlq_e}")

    # ══════════════ v19.4.0: حالة التحديثات / الاسترجاع / المعدّلة ══════════════
    async def _make_session(self, session_string: str, snapshot: Optional[Dict[str, Any]] = None) -> Any:
        """جلسة StringSession — بحالة تحديثات محفوظة عند UPDATE_STATE_PERSIST."""
        from telethon.sessions import StringSession
        if not bool(getattr(CFG, "UPDATE_STATE_PERSIST", False)):
            return StringSession(session_string)
        try:
            from session_state import (PersistentStringSession, app_setting_key,
                                       loads_snapshot)
            if snapshot is None:
                raw = await self.db.get_app_setting(app_setting_key(self.account["name"]))
                snapshot = loads_snapshot(raw)
            sess = PersistentStringSession(session_string, snapshot)
            if sess.br7_loaded_states:
                logger.info(
                    f"♻️ update state restored [{self.account['name']}] | "
                    f"states={sess.br7_loaded_states} — catch_up سيسترجع الرسائل الفائتة")
                self._stats["update_states_restored"] = sess.br7_loaded_states
            return sess
        except Exception as e:
            logger.warning(f"update state restore skipped [{self.account['name']}]: {type(e).__name__}: {e}")
            return StringSession(session_string)

    def _start_state_services(self) -> None:
        persist = bool(getattr(CFG, "UPDATE_STATE_PERSIST", False))
        backfill = bool(getattr(CFG, "BACKFILL_ON_BOOT", False))
        if (persist or backfill) and (self._state_task is None or self._state_task.done()):
            self._state_task = asyncio.create_task(
                self._state_flush_loop(), name=f"state_flush_{self.account['name']}")
        if backfill and not self._backfill_done:
            self._backfill_done = True
            spawn_bg(self._backfill_recent(), name=f"backfill_{self.account['name']}")

    async def _state_flush_loop(self) -> None:
        while self.is_connected:
            try:
                await asyncio.sleep(30)
                await self._flush_state()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"state flush loop [{self.account['name']}]: {type(e).__name__}")

    async def _flush_state(self, force: bool = False) -> None:
        name = self.account["name"]
        from session_state import app_setting_key, cursor_setting_key, dumps_snapshot
        sess = getattr(self.client, "session", None) if self.client else None
        exp = getattr(sess, "export_snapshot", None)
        if exp is not None and (force or getattr(sess, "br7_dirty", False)):
            try:
                if force:
                    # اطلب من Telethon كتابة أحدث pts في الجلسة أولاً
                    _sse = getattr(self.client, "_save_states_and_entities", None)
                    if _sse is not None:
                        await _sse()
            except Exception:
                pass
            snap = exp()
            if snap.get("states"):
                if await self.db.set_app_setting(app_setting_key(name), dumps_snapshot(snap), max_len=400_000):
                    sess.br7_dirty = False
                    self._stats["update_state_saved"] = self._stats.get("update_state_saved", 0) + 1
        if self._cursors_dirty and bool(getattr(CFG, "BACKFILL_ON_BOOT", False)):
            payload = {str(k): [int(v[0]), int(v[1])] for k, v in list(self._chat_cursors.items())[-500:]}
            if await self.db.set_app_setting(cursor_setting_key(name), json.dumps(payload, separators=(",", ":")), max_len=200_000):
                self._cursors_dirty = False

    def _note_cursor(self, chat_id: Any, message_id: Any, ts: Any) -> None:
        try:
            cid = int(chat_id or 0); mid = int(message_id or 0)
            if not cid or not mid:
                return
            prev = self._chat_cursors.pop(cid, None)
            if prev is not None and prev[0] > mid:
                mid = prev[0]
            self._chat_cursors[cid] = (mid, float(ts or time.time()))
            while len(self._chat_cursors) > 2000:
                self._chat_cursors.popitem(last=False)
            self._cursors_dirty = True
        except Exception:
            pass

    async def _backfill_recent(self) -> None:
        """استرجاع السجل بعد الإقلاع: لكل محادثة نشطة حديثاً، الرسائل بعد آخر
        message_id معالج (iter_messages min_id) بسقف عدد/عمر/معدّل — يكمل
        catch_up عند differenceTooLong أو غياب حالة قناة. التكرار مع
        catch_up يُصد بمفتاح الالتقاط المبكر (chat_id, message_id)."""
        name = self.account["name"]
        try:
            await asyncio.sleep(5)
            from session_state import cursor_setting_key
            raw = await self.db.get_app_setting(cursor_setting_key(name))
            try:
                cursors = json.loads(raw) if raw else {}
            except ValueError:
                cursors = {}  # v19.4.1: قيمة قديمة مقصوصة (حد 4000) — تُستبدل في الحفظ التالي
            if not isinstance(cursors, dict):
                cursors = {}
            if not isinstance(cursors, dict) or not cursors:
                return
            max_age = int(getattr(CFG, "BACKFILL_MAX_AGE_SECONDS", 10800) or 10800)
            per_chat = int(getattr(CFG, "BACKFILL_PER_CHAT", 30) or 30)
            max_chats = int(getattr(CFG, "BACKFILL_MAX_CHATS", 40) or 40)
            delay = float(getattr(CFG, "BACKFILL_DELAY_S", 1.5) or 1.5)
            now = time.time()
            items = []
            for k, v in cursors.items():
                try:
                    cid = int(k); last_id, ts = int(v[0]), float(v[1])
                except Exception:
                    continue
                if now - ts <= max_age:
                    items.append((ts, cid, last_id))
            items.sort(reverse=True)
            fetched = 0
            for _ts, cid, last_id in items[:max_chats]:
                if not self.is_connected or not self.client:
                    break
                try:
                    batch = []
                    async for msg in self.client.iter_messages(cid, min_id=last_id, limit=per_chat):
                        if msg is None or getattr(msg, "date", None) is None:
                            continue
                        if now - msg.date.timestamp() > max_age:
                            continue
                        batch.append(msg)
                    for msg in reversed(batch):  # الأقدم أولاً
                        ev = events.NewMessage.Event(msg)
                        ev._set_client(self.client)
                        await self._ingest_event(ev, source="backfill")
                        fetched += 1
                except FloodWaitError as fw:
                    logger.warning(f"backfill flood wait [{name}] {fw.seconds}s — stopping backfill")
                    break
                except Exception as e:
                    logger.debug(f"backfill chat {cid} skipped [{name}]: {type(e).__name__}: {e}")
                await asyncio.sleep(delay)
            self._stats["backfill_messages"] = self._stats.get("backfill_messages", 0) + fetched
            logger.info(f"🔁 backfill done [{name}] | chats={min(len(items), max_chats)} messages={fetched}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"backfill failed [{name}]: {type(e).__name__}: {e}")

    async def _handle_edited_event(self, event: Any) -> None:
        """رسالة معدّلة: تُعالج كرسالة جديدة بشرط ألا يكون قد نُبِّه على
        أصلها، وأن يكون التعديل حديثاً، وألا يكون المرسل بوتاً (البوتات
        تعدّل رسائلها باستمرار)، وأن يتغير النص فعلاً."""
        try:
            msg = getattr(event, "message", None)
            if msg is None or getattr(event, "out", False):
                return
            txt = getattr(msg, "message", "") or ""
            if not txt.strip() or getattr(msg, "edit_date", None) is None:
                return
            if getattr(msg, "date", None) is not None and \
                    time.time() - msg.date.timestamp() > int(getattr(CFG, "EDIT_MAX_AGE_SECONDS", 3600) or 3600):
                return
            snd = getattr(event, "sender", None)
            if snd is not None and bool(getattr(snd, "bot", False)):
                return
            key = (event.chat_id, msg.id)
            if key in _alerted_messages:
                _dtrace("edited", "already_alerted", {"chat_id": event.chat_id, "message_id": msg.id}, ring=False)
                return
            await self._inc_stat("edited_seen")
            await self._ingest_event(event, source="edited")
        except Exception as e:
            logger.debug(f"edited handler [{self.account['name']}]: {type(e).__name__}: {e}")

    async def _pre_analyze_reject(self, event_data: Dict[str, Any]) -> bool:
        """v19.5.0: True = الرسالة ليست طلباً بحكم المحلل الكامل ⇒ تُسقط عند الالتقاط.

        فشل-آمن: أي خطأ/غموض ⇒ False (تمضي للمسار الكامل كما كانت).
        """
        if not bool(getattr(CFG, "PRE_ANALYZE_AT_CAPTURE", True)):
            return False
        if not event_data.get("has_text") or event_data.get("has_media"):
            return False
        if _DASH.ops.filtering_paused:
            return False
        text = event_data.get("text") or ""
        from unified_alerts.filter_policy import FilterPolicy as _FP
        _v = _FP.check(text)
        if not _v.ok:
            _dtrace("capture", "pre_length", event_data, ring=False)
            await self._inc_stat("length_rejected")
            return True
        analysis = await self.filter.analyze(_v.stripped_text)
        decision = (analysis or {}).get("decision", "ignore")
        if decision != "ignore":
            event_data["_pre_decision"] = decision
            if _hp.cp_v2() and isinstance(analysis, dict):
                # v19.6.0: نفس الدالة على نفس النص (FilterPolicy نفسها) ⇒ النتيجة
                # متطابقة؛ تُعاد في _analyze_and_alert بدل تحليل ثانٍ كامل.
                try:
                    _PRE_ANALYSIS[(event_data.get("chat_id"), event_data.get("message_id"))] = (
                        _v.stripped_text, copy.deepcopy(analysis))
                except Exception:
                    pass
            return False
        sender_id = event_data.get("sender_id", 0)
        chat_id = event_data.get("chat_id", 0)
        try:
            if CFG.ALLOWLIST_ENABLED and await self.db.is_feature_enabled("allowlist"):
                if await self.db.is_sender_allowed(sender_id) or await self.db.is_chat_allowed(chat_id):
                    return False
            if CFG.RULE_ENGINE_ENABLED and await self.db.is_feature_enabled("rule_engine"):
                _rr = await self.db.apply_rules(_v.stripped_text, source_chat_id=chat_id,
                                                sender_id=sender_id,
                                                confidence=analysis.get("confidence", 0.0))
                if _rr is not None and _rr.get("action") == "allow":
                    return False
        except Exception:
            return False
        # antispam يرصد كل الرسائل (كشف التكرار عبر المجموعات) — خلفياً
        if CFG.ANTISPAM_ENABLED:
            try:
                spawn_bg(get_antispam().observe(sender_id, chat_id, _v.stripped_text,
                                                ts=event_data.get("timestamp")),
                         name="aspam_observe_pre")
            except Exception:
                pass
        await self._inc_stat("pre_analyze_rejected")
        _dtrace("capture", f"pre_ignore:{analysis.get('reason') or 'no_keyword'}", event_data, ring=False)
        return True

    async def _early_fast_reject(self, event_data: Dict[str, Any]) -> bool:
        """v19.0.0: True إذا كانت الرسالة مرفوضة حتماً قبل دخول الطابور.

        الشروط كلها (أي شك = False = المسار الكامل كما قبل):
          * EARLY_FAST_REJECT_ENABLED مفعّل، ونص بلا وسائط.
          * المرسل والمحادثة خارج allowlist (القبول بلا كلمة مفتاحية).
          * لا قاعدة allow مفعّلة في محرك القواعد.
          * FastGate يحكم reject (لا مصطلح قبول ولا إنقاذ ضبابي).
        مكافحة السبام تُغذّى خلفياً بنفس الرسالة حتى لا تفقد عدّاداتها.
        """
        if not bool(getattr(CFG, "EARLY_FAST_REJECT_ENABLED", True)):
            return False
        if event_data.get("has_media"):
            return False
        text = event_data.get("text") or ""
        if not isinstance(text, str) or not text.strip():
            return False
        try:
            from fast_gate import get_fast_gate as _get_fg
            fg = _get_fg()
        except Exception:
            return False
        if fg is None:
            return False
        sender_id = event_data.get("sender_id") or 0
        chat_id = event_data.get("chat_id") or 0
        db = self.db
        if getattr(CFG, "ALLOWLIST_ENABLED", True):
            try:
                if await db.is_sender_allowed(sender_id) or await db.is_chat_allowed(chat_id):
                    return False
            except Exception:
                return False
        if getattr(CFG, "RULE_ENGINE_ENABLED", True):
            checker = getattr(db, "has_enabled_allow_rules", None)
            if checker is None:
                return False
            if await checker():
                return False
        if _hp.cp_v2():
            # v19.6.0: مسح Aho-Corasick خطي (0.06ms) — مباشرة بدل قفزة خيط (0.24ms)
            verdict, _meta = fg.evaluate(text)
        else:
            verdict, _meta = await asyncio.to_thread(fg.evaluate, text)
        if verdict != "reject":
            return False
        if getattr(CFG, "ANTISPAM_ENABLED", True):
            try:
                from task_util import spawn_bg as _spawn_bg
                _spawn_bg(
                    get_antispam().observe(sender_id, chat_id, text, ts=event_data.get("timestamp")),
                    name=f"early_antispam_{self.account['name']}_{event_data.get('message_id')}",
                )
            except Exception:
                pass
        return True

    async def _spawn_media_task(self, event_data: Dict[str, Any]) -> None:
        async def _run():
            async with self._pipeline_sem:
                try:
                    await self._process_event_pipeline(event_data)
                    await self._inc_stat("queue_processed")
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(
                        f"Media pipeline error [{self.account['name']}] "
                        f"chat={event_data.get('chat_id')} msg={event_data.get('message_id')}: {e}"
                    )
                    await self._inc_stat("errors"); self._stats["last_error"] = str(e)
                    await self._dlq.push(event_data, e, retry_count=0)

        task = asyncio.create_task(
            _run(), name=f"media_{self.account['name']}_{event_data.get('message_id')}"
        )
        async with self._media_task_lock:
            self._media_tasks.add(task)
        task.add_done_callback(self._on_media_task_done)

    def _on_media_task_done(self, task: asyncio.Task) -> None:
        self._media_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(f"Unhandled media task exception [{self.account['name']}]: {exc}")

    async def _capture_recent_input_sender(self, event: events.NewMessage.Event) -> None:
        """v15.0: التقاط input_sender خلفياً إلى _recent_input_senders.

        يعمل خارج المسار الحرج (spawn_bg) — يغذي سلّم بناء mention عند
        الإرسال. أي فشل صامت: السلّم عند الإرسال يملك بدائل جاهزة
        (InputUserFromMessage / own_view_from_message / account_hash_store)."""
        try:
            _ins = await asyncio.wait_for(
                event.get_input_sender(),
                timeout=max(0.05, float(getattr(CFG, "CAPTURE_INPUT_TIMEOUT_S", 0.25) or 0.25)),
            )
            if _ins is None:
                return
            _recent_input_senders[(event.chat_id, event.message.id)] = {
                "account": self.account["name"],
                "input_sender": _ins,
                "ts": time.time(),
            }
            while len(_recent_input_senders) > _RECENT_INPUT_SENDERS_MAX:
                _recent_input_senders.popitem(last=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _event_to_dict(self, event: events.NewMessage.Event) -> Dict[str, Any]:
        # ══ v15.0: مسار التقاط فوري ══
        # * input_sender من الكاش حصراً (خاصية بلا شبكة) بدل await دائم.
        # * الجلب البارد (مرسل غير مخزن) يجري **بالتوازي** وبسقوفين قصيرين
        #   قابلين للضبط (CAPTURE_SENDER_TIMEOUT_S/CAPTURE_INPUT_TIMEOUT_S):
        #   أسوأ حالة ≈ 0.4s بدل 0.95s+0.5s المتتالية سابقاً.
        # * الحالة المخزنة (الغالبية الساحقة): صفر انتظار شبكي.
        # * المرسل البارد الذي لم يصل في السقف: الإثراء اللاحق
        #   (_enrich_sender_via_resolver + DB) يكمل الهوية في مسار العامل
        #   — بلا فقدان هوية (عقد v14.7.0 باقٍ كما هو).
        sender = event.sender
        _inp = getattr(event, "input_sender", None)
        if sender is None and bool(getattr(event, "sender_id", None)):
            _t_send = max(0.05, float(getattr(CFG, "CAPTURE_SENDER_TIMEOUT_S", 0.4) or 0.4))
            _t_inp = max(0.05, float(getattr(CFG, "CAPTURE_INPUT_TIMEOUT_S", 0.25) or 0.25))

            async def _f_sender() -> Any:
                try:
                    return await asyncio.wait_for(event.get_sender(), timeout=_t_send)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return None

            async def _f_input() -> Any:
                try:
                    return await asyncio.wait_for(event.get_input_sender(), timeout=_t_inp)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return None

            try:
                _s2, _i2 = await asyncio.gather(_f_sender(), _f_input())
            except asyncio.CancelledError:
                raise
            except Exception:
                _s2, _i2 = None, None
            if _s2 is not None:
                sender = _s2
            if _inp is None and _i2 is not None:
                _inp = _i2
            if sender is None:
                # ربما وصل من الكاش أثناء الجلب البارد
                sender = event.sender
        _inp_hash: Optional[int] = None
        if isinstance(_inp, InputPeerUser):
            _ih = getattr(_inp, "access_hash", None)
            if isinstance(_ih, int) and _ih != 0:
                _inp_hash = _ih
        _sender_hash = _inp_hash if _inp_hash is not None else getattr(sender, "access_hash", None)
        _sender_type = "none"
        if sender is not None:
            if isinstance(sender, TgUser):
                _sender_type = "user"
            elif isinstance(sender, TgChannel) or (
                not hasattr(sender, "first_name") and hasattr(sender, "title")
            ):
                _sender_type = "channel"
        _sender_usernames: Optional[List[str]] = None
        if sender is not None:
            try:
                _ul: List[str] = []
                _u0 = (getattr(sender, "username", None) or "").strip().lstrip("@")
                if _u0:
                    _ul.append(_u0)
                for _ru in (getattr(sender, "usernames", None) or []):
                    _rn = (getattr(_ru, "username", None) or "").strip().lstrip("@")
                    if _rn and getattr(_ru, "active", True) and _rn not in _ul:
                        _ul.append(_rn)
                _sender_usernames = _ul or None
            except Exception:
                _sender_usernames = None
        chat = event.chat
        text = event.message.text or ""; caption = getattr(event.message, "message", "") or ""
        full_text = (text or caption).strip()
        media = event.message.media; media_type = self._get_media_type(media)
        has_media = media_type in ("photo", "document")
        chat_username = getattr(chat, "username", None) if chat else None
        _msg_date = getattr(event.message, "date", None)
        _msg_ts = None
        _recv_lag = None
        try:
            if _msg_date is not None:
                _msg_ts = _msg_date.timestamp()
                _recv_lag = round(max(0.0, (time.time() - _msg_ts) * 1000.0), 1)
        except Exception:
            _msg_ts = None
            _recv_lag = None
        _topic_id: Optional[int] = None
        try:
            _rt = getattr(event.message, "reply_to", None)
            if _rt is not None and getattr(_rt, "forum_topic", False):
                _topic_id = (
                    getattr(_rt, "reply_to_top_id", None)
                    or getattr(_rt, "reply_to_msg_id", None)
                )
        except Exception:
            _topic_id = None
        event_data = {
            "chat_id": event.chat_id, "message_id": event.message.id,
            "sender_id": getattr(event, "sender_id", 0) or 0,
            "sender_username": getattr(sender, "username", None), "sender_first_name": getattr(sender, "first_name", None),
            "sender_last_name": getattr(sender, "last_name", None), "sender_access_hash": _sender_hash,
            "chat_access_hash": getattr(chat, "access_hash", None), "chat_username": chat_username,
            "chat_title": getattr(chat, "title", None),
            "text": full_text, "has_text": bool(full_text), "has_media": has_media, "media_type": media_type,
            "account_name": self.account["name"], "timestamp": time.time(),
            "msg_date_ts": _msg_ts, "receive_lag_ms": _recv_lag,
            "topic_id": _topic_id,
            "_sender_needs_enrichment": sender is None and bool(getattr(event, "sender_id", None)),
        }
        if CFG.SENDER_INTEL_ENABLED and sender is not None:
            try:
                event_data.update(_sender_extract_flat(sender))
            except Exception as e:
                logger.debug(f"sender_flat_extract [{self.account['name']}]: {type(e).__name__}")
        event_data.update({
            "owner_account": self.account["name"],
            "sender_type": _sender_type,
            "sender_phone": getattr(sender, "phone", None) if _sender_type == "user" else None,
            "sender_usernames": _sender_usernames,
        })
        try:
            _rt = getattr(event.message, "reply_to", None)
            if _rt is not None:
                _rt_id = (getattr(_rt, "reply_to_msg_id", None)
                          or getattr(_rt, "reply_to_top_id", None))
                if _rt_id:
                    event_data["reply_to_message_id"] = int(_rt_id)
        except Exception:
            pass
        return event_data

    @staticmethod
    def _get_media_type(media: Any) -> Optional[str]:
        if media is None: return None
        if isinstance(media, MessageMediaPhoto): return "photo"
        if isinstance(media, MessageMediaDocument): return "document"
        if isinstance(media, MessageMediaWebPage): return "webpage"
        return "other"

    def _fast_capture(self, event: events.NewMessage.Event) -> None:
        if not _capture.enabled:
            return
        try:
            msg = event.message
            text = (getattr(msg, "text", None) or getattr(msg, "message", None) or "")
            if not text:
                return
            sender = getattr(event, "sender", None)
            sender_meta: Optional[Dict[str, Any]] = None
            if CFG.SENDER_INTEL_ENABLED and sender is not None:
                try:
                    meta = _sender_extract(sender)
                    if meta:
                        sender_meta = {
                            "sender_username": meta.get("username"),
                            "sender_first_name": meta.get("first_name"),
                            "sender_last_name": meta.get("last_name"),
                            "sender_access_hash": meta.get("access_hash"),
                            "sender_meta_full": meta,
                        }
                except Exception as meta_err:
                    logger.debug(f"capture_sender_meta_error [{self.account['name']}]: {meta_err}")
            _capture.save(
                chat_id=event.chat_id,
                msg_id=msg.id,
                text=text.strip(),
                sender_id=getattr(event, "sender_id", 0) or 0,
                sender_name=(getattr(sender, "first_name", None) or "") if sender else "",
                account=self.account["name"],
                sender_meta=sender_meta,
            )
        except Exception as cap_err:
            logger.debug(f"capture_save_error [{self.account['name']}]: {cap_err}")

    async def _handle_deleted_event(self, event: events.MessageDeleted.Event) -> None:
        if not _capture.enabled:
            return
        try:
            chat_id = getattr(event, "chat_id", None)
            deleted_ids = getattr(event, "deleted_ids", None)
            if deleted_ids is None:
                single = getattr(event, "deleted_id", None)
                deleted_ids = [single] if single is not None else []
            deleted_ids = list(deleted_ids or [])
            if not deleted_ids:
                return
            for msg_id in deleted_ids:
                entry = _capture.claim_deleted(chat_id, msg_id)
                if entry is None:
                    continue
                text_len = len(entry.get("text", "") or "")
                logger.info(
                    f"🗑️ deleted_captured | chat={entry['chat_id']} | msg={entry['msg_id']} | "
                    f"sender={entry['sender_name']} | queued={entry['queued']} | "
                    f"alerted={entry['alerted']} | text_len={text_len}"
                )
                _capture.inc("deleted_captured")
                if not entry["queued"] and not entry["alerted"] and not entry["recovered"]:
                    entry["recovered"] = True
                    _capture.inc("deleted_recovered")
                    await self._spawn_recovery_task(dict(entry))
        except Exception as e:
            logger.debug(f"deleted-event handling error [{self.account['name']}]: {e}")

    async def _spawn_recovery_task(self, entry: Dict[str, Any]) -> None:
        entry_sender_id = entry.get("sender_id", 0) or 0
        event_data: Dict[str, Any] = {
            "chat_id": entry.get("chat_id"),
            "message_id": entry.get("msg_id"),
            "sender_id": entry_sender_id,
            "sender_username": entry.get("sender_username"),
            "sender_first_name": entry.get("sender_first_name") or entry.get("sender_name"),
            "sender_last_name": entry.get("sender_last_name"),
            "sender_access_hash": entry.get("sender_access_hash"),
            "chat_access_hash": None,
            "chat_username": None,
            "text": entry.get("text", ""),
            "has_text": bool(entry.get("text")),
            "has_media": False,
            "media_type": None,
            "account_name": entry.get("account") or self.account["name"],
            "timestamp": entry.get("ts") or time.time(),
            "_fast_capture_recovery": True,
        }
        meta_full = entry.get("sender_meta_full")
        if isinstance(meta_full, dict) and meta_full:
            for key in (
                "phone", "is_bot", "is_verified", "is_premium", "is_scam",
                "is_fake", "is_restricted", "restriction_reason", "status",
                "lang_code", "is_deleted", "photo_available", "is_contact",
                "is_mutual_contact", "usernames", "is_min", "bot_info_version",
            ):
                if meta_full.get(key) is not None:
                    event_data[f"sender_{key}"] = meta_full[key]
        await self._enrich_sender_from_db(event_data)

        async def _run():
            async with self._pipeline_sem:
                try:
                    logger.info(
                        f"♻️ capture_recovery | chat={event_data['chat_id']} | "
                        f"msg={event_data['message_id']} [{self.account['name']}] — "
                        f"re-submitting captured text through the pipeline"
                    )
                    await self.process_event_from_queue(event_data)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"capture_recovery error [{self.account['name']}]: {e}")
                    await self._dlq.push(event_data, e, retry_count=0)

        task = asyncio.create_task(
            _run(),
            name=f"capture_recovery_{self.account['name']}_{event_data.get('message_id')}",
        )
        async with self._media_task_lock:
            self._media_tasks.add(task)
        task.add_done_callback(self._on_media_task_done)

    async def _enrich_sender_from_db(self, data: Dict[str, Any]) -> None:
        try:
            sender_id = data.get("sender_id")
            if not sender_id or not self.db or not CFG.SENDER_INTEL_ENABLED:
                return
            missing_identity = (
                not data.get("sender_username")
                or data.get("sender_access_hash") is None
                or not data.get("sender_first_name")
            )
            if not missing_identity:
                return
            row = await self.db.get_sender_contact(int(sender_id))
            if not row:
                return
            if not data.get("sender_username"):
                data["sender_username"] = row.get("username")
            if data.get("sender_access_hash") is None:
                try:
                    _own_hash = await self.db.get_sender_access_hash(
                        str(self.account.get("name") or ""), int(sender_id)
                    )
                except Exception:
                    _own_hash = None
                if _own_hash is not None:
                    data["sender_access_hash"] = _own_hash
            if not data.get("sender_first_name"):
                data["sender_first_name"] = row.get("first_name")
            if not data.get("sender_last_name"):
                data["sender_last_name"] = row.get("last_name")
        except Exception as e:
            logger.debug(f"sender_db_enrich error [{self.account['name']}]: {type(e).__name__}")

    async def _enrich_sender_via_resolver(self, data: Dict[str, Any]) -> None:
        if not data.pop("_sender_needs_enrichment", False):
            return
        if not CFG.SENDER_INTEL_ENABLED or not self.client:
            return
        sender_id = data.get("sender_id")
        if not sender_id:
            return
        try:
            from sender_resolver import sender_intel as _si
            result = await _si.resolve_entity(self.client, int(sender_id))
            if result is None or not getattr(result, "ok", False):
                return
            entity = getattr(result, "entity", None)
            if entity is None:
                return
            if not data.get("sender_username"):
                u = getattr(entity, "username", None)
                if u:
                    data["sender_username"] = u
            if data.get("sender_access_hash") is None:
                ah = getattr(entity, "access_hash", None)
                if ah is not None:
                    data["sender_access_hash"] = ah
            if not data.get("sender_first_name"):
                fn = getattr(entity, "first_name", None)
                if fn:
                    data["sender_first_name"] = fn
            if not data.get("sender_last_name"):
                ln = getattr(entity, "last_name", None)
                if ln:
                    data["sender_last_name"] = ln
            try:
                _meta = _sender_extract(entity)
                if _meta:
                    for key, val in _meta.items():
                        if key in ("sender_id", "access_hash", "username",
                                   "first_name", "last_name", "usernames"):
                            continue
                        if val is not None and not data.get(f"sender_{key}"):
                            data[f"sender_{key}"] = val
                    if _meta.get("usernames") and not data.get("sender_usernames"):
                        data["sender_usernames"] = _meta["usernames"]
            except Exception:
                pass
        except Exception as e:
            logger.debug(f"sender_resolver_enrich [{self.account['name']}]: {type(e).__name__}: {e}")

    async def _enrich_sender_bounded(
        self, data: Dict[str, Any], *, draining: bool = False,
    ) -> None:
        """v18.8.0: إثراء المرسل في الـpipeline بسقف زمني صادق.

        PIPELINE_ENRICH_TIMEOUT_S (افتراضي 1.5s) — حل كيان بارد كان بلا
        سقف (إعادة محاولات داخلية + FloodWait حتى 5s) يضرب سلالة العمال
        بلا مقابل؛ السقف يُبقي الفلترة سريعة والبناء بما توفر، والحل اللحظي
        في مسار الإرسال (v17.7) يبقى محاولة الجودة الكاملة. تجاوز السقف =
        متابعة عادية (فشل-آمن) — والقيمة 0 تعطل السقف كلياً (سلوك قديم
        حرفي). حالة التفريغ (drain) تتخطى الحل الحي كما في v15.5.0."""
        if not draining:
            _cap = max(0.0, float(
                getattr(CFG, "PIPELINE_ENRICH_TIMEOUT_S", 1.5) or 1.5))
            try:
                if _cap > 0:
                    await self._await_capped(
                        self._enrich_sender_via_resolver(data), _cap)
                else:
                    await self._enrich_sender_via_resolver(data)
            except asyncio.TimeoutError:
                logger.debug(
                    f"pipeline sender enrich cap exceeded "
                    f"[{self.account['name']}] cap={_cap:.2f}s — متابعة بما توفر")
            except Exception as e:
                logger.debug(
                    f"deferred sender enrich skipped [{self.account['name']}]: {e}")
        await self._enrich_sender_from_db_capped(data)

    async def _enrich_sender_from_db_capped(self, data: Dict[str, Any]) -> None:
        """v19.5.0: قراءة هوية المرسل من DB بسقف (PIPELINE_ENRICH_DB_TIMEOUT_S،
        0 = بلا سقف) — إثراء عرض فقط، ولا ينتظره التنبيه أكثر من السقف."""
        try:
            _cap = float(getattr(CFG, "PIPELINE_ENRICH_DB_TIMEOUT_S", 0) or 0)
        except Exception:
            _cap = 0.0
        try:
            if _cap > 0:
                await self._await_capped(self._enrich_sender_from_db(data), _cap)
            else:
                await self._enrich_sender_from_db(data)
        except Exception:
            pass

    def _prefetch_realtime_resolve(self, data: Dict[str, Any]) -> None:
        """v19.5.0: إطلاق _v177_realtime_resolve خلفياً على data نفسها.

        الدالة تكتب حقول الهوية فقط (sender_username/usernames/access_hash/
        _v176_contact_facts) ولها مهلتها الداخلية؛ مسار الإرسال ينتظر
        المهمة نفسها بدل تشغيلها من جديد. المسترد يبقى على المسار القديم.
        """
        try:
            if not bool(getattr(CFG, "REALTIME_RESOLVE_PREFETCH", True)):
                return
            if not data.get("has_text") or data.get("_recovered"):
                return
            key = (data.get("chat_id"), data.get("message_id"))
            store = self.__dict__.get("_rr_prefetch")
            if store is not None and key in store:
                return
            self._prefetch_put("_rr_prefetch", key,
                               asyncio.ensure_future(self._v177_realtime_resolve(data)))
        except Exception:
            pass

    def _prefetch_put(self, name: str, key: Any, task: "asyncio.Future") -> None:
        """v19.9.0: إدراج مهمة جلب مسبق مع طرد الأقدم بالعمر (>120s) أو السقف.

        القيمة (وقت الإدراج، المهمة)؛ الإدراج بترتيب الزمن فالأقدم في المقدمة.
        المطرود غير المنتهي يُلغى (كالسابق عند تجاوز السقف).
        """
        store = self.__dict__.get(name)
        if store is None:
            store = self.__dict__[name] = OrderedDict()
        now = time.monotonic()
        store[key] = (now, task)
        while store:
            _k0, ent0 = next(iter(store.items()))
            if len(store) > _PREFETCH_MAX or now - ent0[0] > _PREFETCH_TTL_S:
                store.popitem(last=False)
                if not ent0[1].done():
                    ent0[1].cancel()
            else:
                break

    def _prefetch_pop(self, name: str, key: Any) -> Optional["asyncio.Future"]:
        """v19.9.0: سحب مهمة جلب مسبق (أو None) — نفس دلالة store.pop القديمة."""
        store = self.__dict__.get(name)
        if not store:
            return None
        ent = store.pop(key, None)
        return ent[1] if ent is not None else None

    def _prefetch_facts(self, data: Dict[str, Any]) -> None:
        """v19.2.0: إطلاق _load_v176_facts خلفياً على نسخة بيانات منفصلة."""
        try:
            if not data.get("has_text") or data.get("_recovered"):
                return
            key = (data.get("chat_id"), data.get("message_id"))
            store = self.__dict__.get("_facts_prefetch")
            if store is not None and key in store:
                return
            holder: Dict[str, Any] = {"topic_id": data.get("topic_id"),
                                      "message_id": data.get("message_id")}

            async def _job() -> Dict[str, Any]:
                await self._load_v176_facts(
                    holder, sender_id=int(data.get("sender_id") or 0),
                    chat_id=int(data.get("chat_id") or 0))
                return holder

            self._prefetch_put("_facts_prefetch", key, asyncio.ensure_future(_job()))
        except Exception:
            pass

    async def _await_facts(self, data: Dict[str, Any], *, sender_id: int,
                           chat_id: int) -> None:
        """v19.2.0: حقائق الوصول بسقف انتظار قصير — الحقائق اختيارية
        (غيابها = سلوك v17.5 حرفياً)، فلا تحجب إرسال التنبيه."""
        task = self._prefetch_pop("_facts_prefetch", (data.get("chat_id"), data.get("message_id")))
        try:
            cap = max(0.0, float(getattr(CFG, "ALERT_FACTS_WAIT_S", 0.3) or 0.0))
        except Exception:
            cap = 0.3
        if _hp.cp_v2() and not data.get("_recovered"):
            # v19.6.0: الحقائق اختيارية — تُستخدم إن اكتملت، ولا انتظار
            # (القياس الحي: كانت تبلغ سقف 100ms في كل تنبيه تقريباً).
            if task is not None and not task.done():
                _lp.inc("v2_facts_pending_at_send")
            cap = 0.0
        if task is None:
            if data.get("_recovered"):
                await self._load_v176_facts(data, sender_id=sender_id, chat_id=chat_id)
                return
            holder: Dict[str, Any] = {"topic_id": data.get("topic_id"),
                                      "message_id": data.get("message_id")}
            task = asyncio.ensure_future(self._load_v176_facts(
                holder, sender_id=sender_id, chat_id=chat_id))
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=cap)
            except Exception:
                return
            got = holder
        else:
            try:
                got = await asyncio.wait_for(asyncio.shield(task), timeout=cap)
            except Exception:
                try:
                    from unified_alerts.stats import get_unified_stats as _gus
                    _gus().inc("facts_wait_timeout")
                except Exception:
                    pass
                return
        for k in ("_v176_contact_facts", "_v176_link_facts"):
            if isinstance(got, dict) and isinstance(got.get(k), dict):
                data[k] = got[k]

    async def _load_v176_facts(
        self, data: Dict[str, Any], *, sender_id: int, chat_id: int,
    ) -> None:
        """v18.8.0: قراءة حقائق الوصول (v17.6) بالتوازي — gather بدل تسلسل.

        نفس دلالات المسار المتسلسل القديم حرفياً: كل قراءة مستقلة فشل-آمنة
        (فشل/غياب أحد الفصين لا يمس الآخر ولا الإرسال إطلاقاً) — التغيير
        زمني حصراً: خصم عرض شبكة DB التسلسلي من المسار الحرج للإرسال."""
        try:
            _facts = await asyncio.gather(
                self.db.get_contact_facts(int(sender_id or 0)),
                self.db.get_message_link_facts(
                    int(chat_id or 0),
                    topic_id=data.get("topic_id"),
                    message_id=int(data.get("message_id") or 0) or None,
                ),
                return_exceptions=True,
            )
        except Exception as _g_err:
            logger.debug(
                f"v176 facts gather skipped [{self.account['name']}]: "
                f"{type(_g_err).__name__}")
            return
        _cf = _facts[0] if len(_facts) > 0 else None
        _lf = _facts[1] if len(_facts) > 1 else None
        if isinstance(_cf, dict):
            data["_v176_contact_facts"] = _cf
        elif isinstance(_cf, Exception):
            logger.debug(
                f"v176 contact_facts skipped [{self.account['name']}]: "
                f"{type(_cf).__name__}")
        if isinstance(_lf, dict):
            data["_v176_link_facts"] = _lf
        elif isinstance(_lf, Exception):
            logger.debug(
                f"v176 link_facts skipped [{self.account['name']}]: "
                f"{type(_lf).__name__}")

    def _recover_captured_text(self, data: Dict[str, Any]) -> Optional[str]:
        if not _capture.enabled:
            return None
        if data.get("text"):
            return None
        if data.get("has_media") and not data.get("media_object"):
            return None
        entry = _capture.lookup(data.get("chat_id"), data.get("message_id"))
        if not entry:
            return None
        cap_text = entry.get("text") or ""
        if not cap_text:
            return None
        try:
            from unified_alerts.filter_policy import FilterPolicy
            _fpv = FilterPolicy.check(cap_text)
            if _fpv.ok:
                logger.info(
                    f"fast_capture fallback | chat={data.get('chat_id')} | "
                    f"msg={data.get('message_id')} — text recovered from capture buffer"
                )
                _capture.inc("fallback_used")
                return _fpv.stripped_text
        except Exception:
            cap_text = cap_text.strip()
            if CFG.MIN_MESSAGE_LENGTH <= len(cap_text) <= CFG.MAX_MESSAGE_LENGTH:
                logger.info(
                    f"fast_capture fallback | chat={data.get('chat_id')} | "
                    f"msg={data.get('message_id')} — text recovered from capture buffer"
                )
                _capture.inc("fallback_used")
                return cap_text
        return None

    # ═════════════════════════════════════════════════════════════════
    # v17.6: مرصد «الوصول للمرسل وللرسالة» — كتابة facts حصراً
    # ═════════════════════════════════════════════════════════════════
    # كل استدعاء هنا fail-safe مستقل: فشله لا يوقف الالتقاط ولا التنبيه
    # ولا يغيّر أي قرار — يملأ فقط sender_usernames/sender_access_detail/
    # chat_profiles/chat_topics/chat_access/sender_route_health (المصدر:
    # DATA_DICTIONARY_v17_6.md §5 نقاط الربط).
    _V176_OBS_INTERVAL_S: float = 6 * 3600.0  # أول رسالة ثم ≤6 ساعات

    async def _v176_chat_observability(self, event: Any, data: Dict[str, Any]) -> None:
        chat_id = 0
        try:
            chat_id = int(data.get("chat_id") or 0)
            if not chat_id or not self.db:
                return
            now = time.time()
            async with self._v176_obs_lock:
                _chat_due = (now - self._v176_chat_ts.get(chat_id, 0.0)) >= self._V176_OBS_INTERVAL_S
                _tid_raw = data.get("topic_id")
                try:
                    _tid = int(_tid_raw) if _tid_raw else 0
                except Exception:
                    _tid = 0
                _topic_due = bool(_tid) and (chat_id, _tid) not in self._v176_topic_seen
                if not _chat_due and not _topic_due:
                    return
                self._v176_chat_ts[chat_id] = now
                if _topic_due:
                    self._v176_topic_seen.add((chat_id, _tid))
                    if len(self._v176_topic_seen) > 4096:
                        self._v176_topic_seen.clear()  # ذاكرة RAM محدودة — إعادة تعلّم بلا ضجيج
            # ── 1) بروفايل المحادثة من كيان Telethon (قيم الكيان فقط — لا تخمين) ──
            if _chat_due:
                chat = getattr(event, "chat", None)
                if chat is not None:
                    try:
                        _usernames = None
                        _raw_un = getattr(chat, "usernames", None)
                        if _raw_un:
                            try:
                                _usernames = [
                                    getattr(u, "username", None) or str(u) for u in _raw_un
                                    if getattr(u, "username", None) or str(u)
                                ] or None
                            except Exception:
                                _usernames = None
                        await self.db.upsert_chat_profile(
                            chat_id,
                            title=getattr(chat, "title", None),
                            username=getattr(chat, "username", None),
                            usernames=_usernames,
                            is_megagroup=getattr(chat, "megagroup", None),
                            is_broadcast=getattr(chat, "broadcast", None),
                            is_forum=getattr(chat, "forum", None),
                            is_gigagroup=getattr(chat, "gigagroup", None),
                            join_request=getattr(chat, "join_request", None),
                            # linked_chat_id/member_count غير متوفرين على الكيان
                            # (ChannelFull حصراً) — None ولا تخمين.
                            linked_chat_id=None,
                            member_count=None,
                            source_account=str(self.account.get("name") or ""),
                        )
                    except Exception as _prof_err:
                        logger.debug(f"v176 chat_profile skipped [{self.account['name']}]: {type(_prof_err).__name__}")
                # ── 2) عضوية الحساب عند الرصد — رسالة حية تعني قارئ عضو ──
                try:
                    await self.db.record_chat_access(
                        chat_id,
                        str(self.account.get("name") or ""),
                        access_hash=data.get("chat_access_hash"),
                        role=None,  # لا يُعرف admin/member من NewMessage — لا تخمين
                        is_member=True,
                        can_read=True,
                        verified=True,
                    )
                except Exception as _acc_err:
                    logger.debug(f"v176 chat_access skipped [{self.account['name']}]: {type(_acc_err).__name__}")
            # ── 3) موضوع المنتدى عند أول ظهور + topic_id في group_messages ──
            if _topic_due:
                try:
                    await self.db.upsert_chat_topic(chat_id, _tid)
                except Exception as _tp_err:
                    logger.debug(f"v176 chat_topic skipped [{self.account['name']}]: {type(_tp_err).__name__}")
                try:
                    await self.db.set_group_message_link_context(
                        chat_id, int(data.get("message_id") or 0) or None, topic_id=_tid,
                    )
                except Exception as _gm_err:
                    logger.debug(f"v176 group_msg_topic skipped [{self.account['name']}]: {type(_gm_err).__name__}")
            # ── 4) تفاصيل access_hash للمرسل المُحلول عبر Telethon (is_min/is_contact) ──
            sender = getattr(event, "sender", None)
            sid = int(data.get("sender_id") or 0)
            _ah = data.get("sender_access_hash")
            if sender is not None and sid > 0 and isinstance(_ah, int) and _ah != 0:
                try:
                    await self.db.record_sender_access_detail(
                        sid,
                        str(self.account.get("name") or ""),
                        access_hash=int(_ah),
                        is_min=bool(getattr(sender, "min", False)) if getattr(sender, "min", None) is not None else None,
                        is_contact=bool(getattr(sender, "contact", False)) if getattr(sender, "contact", None) is not None else None,
                        is_mutual_contact=bool(getattr(sender, "mutual_contact", False)) if getattr(sender, "mutual_contact", None) is not None else None,
                        seen_in_chat_id=chat_id,
                        verified=True,
                    )
                except Exception as _sad_err:
                    logger.debug(f"v176 sender_access_detail skipped [{self.account['name']}]: {type(_sad_err).__name__}")
        except Exception as _obs_err:
            logger.debug(f"v176 observability skipped [{self.account['name']}]: {type(_obs_err).__name__}")

    # ═════════════════════════════════════════════════════════════════
    # v17.7: الحل اللحظي للهوية قبل بناء زر «مراسلة» (طلب المالك)
    # ═════════════════════════════════════════════════════════════════
    async def _v177_realtime_resolve(self, data: Dict[str, Any]) -> None:
        """الخوارزمية اللحظية (طلب المالك): مرسل بلا يوزرنيم يُحلّ حيًا عبر
        MTProto لحظة بناء التنبيه (حساب المراقبة الذي رأى الرسالة +
        access_hash من sender_access لأي حساب)، ويُكتب فورًا في قاعدة
        البيانات (sender_contacts/sender_usernames/sender_access)، ثم
        تُعاد قراءة facts — فيصبح زر «مراسلة» رابط t.me يعمل عند أي ناقر
        إن كان للمرسل أي يوزرنيم متاح (الضمان الكامل للفتح)، وإلا يبقى
        سلّم tg://user عبر MTProto-first + callback الاحتياطي.

        فشل-آمن بالكامل: أي خطأ أو مهلة (سقف REALTIME_SENDER_RESOLVE_TIMEOUT_S)
        لا تؤخر التنبيه أكثر من السقف ولا توقفه — الكيان min لا يُعتمد منه
        يوزرنيم (لا تخمين)."""
        try:
            if not bool(getattr(CFG, "REALTIME_SENDER_RESOLVE_ENABLED", True)):
                return
            sid = int(data.get("sender_id") or 0)
            if sid <= 0 or not self.client or not self.db:
                return
            # الهوية المخفية/المحذوفة/البوت: لا يوزرنيم قابل للاستخراج
            _st = str(data.get("sender_type") or "").strip().lower()
            if data.get("sender_is_deleted") or _st in ("channel", "anonymous_admin", "deleted"):
                return
            # يوزرنيم صالح جاهز (الحدث أو facts) → لا حاجة للحل الحي
            try:
                _facts0 = data.get("_v176_contact_facts") or {}
                if _la_is_valid_username(str(data.get("sender_username") or "")):
                    return
                for _n in (_facts0.get("usernames") or []):
                    if _la_is_valid_username(str(_n or "")):
                        return
            except Exception:
                pass
            from sender_resolver import sender_intel as _si_rt

            _acc = str(self.account.get("name") or "")
            _contact_metric("realtime_resolve_runs")
            # v18.8.0: علماً صادقًا — محاولة حل حي حصلت فعلًا لهذا الحدث؛
            # كي لا يُكرر مسار الإرسال محاولة شبكية ثانية عبثًا (خصم من الكمون).
            data["_v177_resolve_attempted"] = True

            async def _db_lookup():
                try:
                    best = await self.db.get_best_access(sid, prefer_account=_acc)
                    if best and best.get("access_hash"):
                        return {"access_hash": int(best["access_hash"]), "username": None}
                except Exception:
                    pass
                return None

            _to = max(0.5, float(getattr(CFG, "REALTIME_SENDER_RESOLVE_TIMEOUT_S", 1.2) or 1.2))
            try:
                result = await asyncio.wait_for(
                    _si_rt.resolve_entity(
                        self.client, sid,
                        access_hash=data.get("sender_access_hash"),
                        db_lookup=_db_lookup,
                    ),
                    timeout=_to,
                )
            except asyncio.CancelledError:
                raise
            except Exception as _rt_err:
                logger.debug(f"v177 realtime resolve error [{_acc}] sid={sid}: {type(_rt_err).__name__}")
                return
            if result is None or not getattr(result, "ok", False):
                logger.debug(f"v177 realtime resolve miss [{_acc}] sid={sid}")
                return
            entity = getattr(result, "entity", None)
            if entity is None or bool(getattr(entity, "min", False)):
                # كيان min — لا يوزرنيم موثوق منه (لا تخمين)
                return
            _contact_metric("realtime_resolve_found")
            _method = str(getattr(result, "method", "") or "")
            _unames: List[str] = []
            _u0 = str(getattr(entity, "username", None) or "").strip().lstrip("@")
            if _u0:
                _unames.append(_u0)
            try:
                for _ru in (getattr(entity, "usernames", None) or []):
                    _rn = str(getattr(_ru, "username", None) or "").strip().lstrip("@")
                    if _rn and _rn not in _unames:
                        _unames.append(_rn)
            except Exception:
                pass
            _ah = getattr(entity, "access_hash", None)
            _valid = [u for u in _unames if _la_is_valid_username(u)]
            if _valid:
                _contact_metric("realtime_resolve_usernames", len(_valid))
                _contact_metric("realtime_resolve_username_btn")
            # ── الكتابة اللحظية في DB (فشل-آمن مستقل) ──
            async def _v177_persist(_ent=entity, _unames=list(_unames), _u0=_u0, _ah=_ah):
                try:
                    await self.db.upsert_sender_contact({
                        "sender_id": sid,
                        "username": (_u0 or None),
                        "usernames": (_unames or None),
                        "chat_id": data.get("chat_id"),
                        "message_id": data.get("message_id"),
                        "owner_account": data.get("owner_account") or data.get("account_name", _acc),
                    })
                except Exception as _w_err:
                    logger.debug(f"v177 db write skipped [{_acc}]: {type(_w_err).__name__}")
                try:
                    if isinstance(_ah, int) and _ah != 0:
                        await self.db.record_sender_access_detail(
                            sid, _acc, access_hash=int(_ah),
                            is_min=(bool(getattr(_ent, "min", False))
                                    if getattr(_ent, "min", None) is not None else None),
                            is_contact=(bool(getattr(_ent, "contact", False))
                                        if getattr(_ent, "contact", None) is not None else None),
                            is_mutual_contact=(bool(getattr(_ent, "mutual_contact", False))
                                               if getattr(_ent, "mutual_contact", None) is not None else None),
                            seen_in_chat_id=int(data.get("chat_id") or 0) or None,
                            verified=True,
                        )
                except Exception as _w2_err:
                    logger.debug(f"v177 access write skipped [{_acc}]: {type(_w2_err).__name__}")

            # الكتابة متسلسلة قبل إعادة قراءة facts (زر t.me يعتمد عليها)؛
            # v19.5.0: كلفتها خارج المسار الحرج لأن الحل كله يبدأ مبكراً
            # بالتوازي مع التحقق (_prefetch_realtime_resolve).
            await _v177_persist()
            # ── تحديث بيانات التنبيه وإعادة قراءة facts (نفس اللحظة) ──
            if _valid:
                if not str(data.get("sender_username") or "").strip():
                    data["sender_username"] = _valid[0]
                _existing = data.get("sender_usernames") or []
                _merged = list(_valid) + [
                    x for x in (_existing if isinstance(_existing, list) else [])
                    if x not in _valid
                ]
                data["sender_usernames"] = _merged
            if isinstance(_ah, int) and _ah != 0 and data.get("sender_access_hash") is None:
                data["sender_access_hash"] = _ah
            try:
                _cf = await self.db.get_contact_facts(sid)
                if isinstance(_cf, dict):
                    data["_v176_contact_facts"] = _cf
            except Exception:
                pass
            logger.info(
                f"v177 realtime resolve [{_acc}] sid={sid} method={_method} "
                f"usernames={len(_unames)} valid={len(_valid)}"
            )
        except Exception as _e:
            logger.debug(f"v177 realtime resolve skipped [{self.account.get('name')}]: {type(_e).__name__}")

    def _start_session_rotation(self):
        if self._session_rotate_task and not self._session_rotate_task.done(): return
        self._session_rotate_task = asyncio.create_task(self._session_rotate_loop())

    async def _session_rotate_loop(self):
        while self.is_connected:
            await asyncio.sleep(CFG.SESSION_REFRESH_INTERVAL)
            if self.is_connected and self.client:
                try: await self._rotate_session()
                except Exception as e: logger.error(f"Session rotation error [{self.account['name']}]: {e}")

    async def _rotate_session(self) -> bool:
        async with self._connect_lock:
            if not self.client or not self.is_connected:
                return False
            account_name = self.account["name"]
            old_client = self.client
            old_handler = self._handler_func
            try:
                logger.info(f"Rotating session for {account_name}")
                session_string = self.client.session.save()
                # v19.4.0: نقل حالة التحديثات للعميل الجديد — كان التدوير يبدأ
                # بلا pts فتضيع رسائل نافذة التبديل.
                _snap = None
                try:
                    _exp = getattr(self.client.session, "export_snapshot", None)
                    _snap = _exp() if _exp else None
                except Exception:
                    _snap = None
                new_client = TelegramClient(
                    await self._make_session(session_string, snapshot=_snap), **self._client_kwargs())
                await new_client.connect()
                if not await new_client.is_user_authorized():
                    logger.error(f"Session rotation: new client unauthorized for {account_name}, aborting rotation")
                    try: await new_client.disconnect()
                    except Exception: pass
                    return False
                if old_handler:
                    try: old_client.remove_event_handler(old_handler)
                    except Exception as e: logger.debug(f"remove_event_handler during rotation failed [{account_name}]: {e}")
                if self._deleted_handler_func:
                    try: old_client.remove_event_handler(self._deleted_handler_func)
                    except Exception as e: logger.debug(f"remove deleted-handler during rotation failed [{account_name}]: {e}")
                    self._deleted_handler_func = None
                try: await old_client.disconnect()
                except Exception as e: logger.debug(f"old client disconnect during rotation failed [{account_name}]: {e}")
                self.client = new_client
                self._handler_func = None
                self.is_connected = True
                self._last_rotation = time.time()
                await self._register_handler()
                logger.info(f"Session rotated successfully for {account_name}")
                return True
            except Exception as e:
                logger.error(f"Session rotation failed for {account_name}: {e}")
                self.client = old_client if (old_client and self._is_client_alive(old_client)) else None
                self.is_connected = self.client is not None
                if not self.is_connected:
                    self._handler_func = None
                    try:
                        if old_client: await old_client.disconnect()
                    except Exception:
                        pass
                return False

    async def _dlq_reprocess(self, event_data: Dict[str, Any], retry_count: int) -> Optional[bool]:
        if event_data.get("_dlq_kind") == "alert_resend":
            event_data.pop("_defer_ack", None)
            await self._retry_send_alert(event_data, retry_count)
            # أُعيدت جدولتها مجدداً (معدّل/فشل إرسال) → ليست حالة نهائية
            return not bool(event_data.pop("_defer_ack", False))
        # v19.4.0 (B1): إعادة المحاولة كانت تصطدم بعلامة الجِدة في الذاكرة
        # (_processed_hashes) فتُعامل «مكرراً» وتضيع بصمت. وسم _recovered
        # يجعل المسار يتحقق من إيصال التنبيه (alert_exists) بدلاً منها:
        # أُرسل سابقاً → تخطٍّ بلا تكرار، لم يُرسل → إعادة تحليل وإرسال.
        event_data["_recovered"] = 1
        event_data["_dlq_retry"] = int(retry_count)
        return await self.process_event_from_queue(event_data, retry_count=retry_count)

    async def _retry_send_alert(self, event_data: Dict[str, Any], retry_count: int) -> None:
        keyword = event_data.get("_dlq_keyword") or "طلب"
        text = event_data.get("_dlq_text") or ""
        msg_hash = event_data.get("_dlq_msg_hash") or ""
        analysis = event_data.get("_dlq_analysis") or {}
        try:
            if await self.db.alert_exists(msg_hash):
                logger.info(
                    f"DLQ[{self.account['name']}]: alert resend SKIPPED — receipt "
                    f"exists for msg_hash={msg_hash} (v13 RC-3, duplicate prevented)"
                )
                return
        except Exception as _rcpt_err:
            logger.debug(f"DLQ receipt check skipped: {type(_rcpt_err).__name__}")
        logger.info(
            f"DLQ[{self.account['name']}]: retrying alert send for msg_hash={msg_hash} (attempt {retry_count})"
        )
        await self._send_alert(
            event_data, keyword=keyword, text=text, msg_hash=msg_hash, analysis=analysis, retry_count=retry_count
        )

    # ══ v18.2.0 (المرحلة أ — التوزيع المزدوج، مواصفة المالك §4/§11) ══
    # نسخة إدارية مستقلة لكل بطاقة تنبيه ناجحة على وجهة الأعضاء:
    # * تستدعى فقط بعد تأكيد تسليم الأعضاء — لا تؤخر ولا تمنع ولا تعكس
    #   نتيجة مسار الأعضاء إطلاقاً (استقلال الوجهتين §4 بند 4).
    # * مهمة خلفية عبر spawn_bg (بلا حجب للخط الأساسي) وفشلها يُسجل فقط
    #   مع عدّادات موحّدة (admin_card_sent/admin_card_failed).
    # * نفس القالب الموحد (build_alert_html/build_alert_buttons) — بطاقة
    #   كاملة بالأزرار لوجهة الإدارة، بفحص عضوية مستقل داخل النسخة
    #   الإدارية من AlertBot (chat_id = وجهة الإدارة).
    # * الاستدعاءات المباشرة لوجهة الأعضاء لا تتغير حرفياً — لا قيمة
    #   إدارية تمر عبر مسار الأعضاء (حصرية القناة §7 محفوظة).
    # ══ v18.3.0 (المرحلة ب — بطاقة المشرفين) ══
    # * msg_hash يمرر من مسار التنبيه — إنشاء/قراءة صف supervisor_tasks
    #   وبناء صفوف أزرار العمل (استلام/تصنيف/تقييم/متقدم) خلف
    #   ADMIN_TASKS_ENABLED — فشل أي خطوة من هذه يعني بطاقة إدارية
    #   بلا صفوف إضافية (قالب المرحلة أ حرفياً) بلا أي أثر على الأعضاء.
    def _maybe_send_admin_alert(
        self,
        data: Dict[str, Any],
        *,
        analysis: Optional[Dict[str, Any]] = None,
        msg_hash: str = "",
    ) -> None:
        """إطلاق النسخة الإدارية (فشل-آمن متزامن — يقرأ الحالة فقط)."""
        try:
            from unified_alerts.stats import get_unified_stats as _gus
            bot_ref = getattr(self, "_bot_ref", None)
            admin_bot = getattr(bot_ref, "admin_alert_bot", None) if bot_ref is not None else None
            if admin_bot is None or not getattr(admin_bot, "enabled", False):
                return  # التوزيع المزدوج معطل أو بلا وجهة — صمت مقصود موثق
            _gus().inc("admin_card_attempted")
            spawn_bg(
                self._admin_alert_copy_task(admin_bot, data, analysis, msg_hash=msg_hash),
                name=f"admin-alert-copy-{self.account.get('name', '?')}"
            )
        except Exception as _dual_err:
            logger.debug(
                f"[ADMIN-CARD] dispatch skipped: {type(_dual_err).__name__}: {str(_dual_err)[:120]}"
            )

    async def _admin_alert_copy_task(
        self,
        admin_bot: Any,
        data: Dict[str, Any],
        analysis: Optional[Dict[str, Any]],
        msg_hash: str = "",
    ) -> None:
        """توزيع بطاقة المشرفين — فشلها لوج وعدّاد فقط (لا يمس الأعضاء).

        v18.4.1 (قرار المالك الحي):
        * الوجهة: قناة المشرفين SUPERVISORS_CHANNEL_ID حصراً — نسخة واحدة
          من كل بطاقة في «Telegram_BR7 | الإدارة والمشرفين»
          (-1005786934817 افتراضياً). البوت الإداري يجب أن يكون مشرفاً
          في القناة؛ فشل الإرسال (403/قناة غير موجودة) يُسجل ولا يوقف
          بقية المسار (لا يمس تسليم الأعضاء).
        * نسخة القناة: (alert_id, chat_id, message_id) في
          supervisor_card_copies — تحديث النسخة مع أي تغيير؛ إعادة
          الإرسال تُحدّث الصف بدل تكراره (لا تكرار عند إعادة المحاولة).
        * القالب الكامل للبطاقة الإدارية (عكس قالب الأعضاء المبسط).
        * القناة غير مضبوطة (0/غير رقمية) ⇒ التوافق الخلفي: خاص كل مشرف
          (ADMIN_USER_IDS) ثم وجهة واحدة ADMIN_ALERT_CHAT_ID.
        """
        from unified_alerts.stats import get_unified_stats as _gus
        _t0 = time.perf_counter()
        try:
            # ══ صف مهمة + صفوف أزرار العمل (آلة v18.3 كما هي) ══
            extra_rows = None
            task = None
            _db = getattr(self, "db", None)
            _tasks_on = bool(getattr(CFG, "ADMIN_TASKS_ENABLED", False))
            if msg_hash and _tasks_on and _db is not None:
                try:
                    # v18.8.0: زمن وصول Telegram الحقيقي يُخزّن مع صف المهمة
                    # (msg_date_ts من كائن الرسالة) — البطاقة وأي إعادة بناء
                    # لاحقة تقرأ اللحظة الحقيقية لا وقت معالجة البوت.
                    task = await _db.get_or_create_supervisor_task(
                        msg_hash,
                        chat_id=int(data.get("chat_id") or 0),
                        message_id=int(data.get("message_id") or 0),
                        sender_id=int(data.get("sender_id") or 0),
                        admin_chat_id=int(getattr(admin_bot, "chat_id", 0) or 0),
                        msg_date_ts=float(data.get("msg_date_ts") or 0),
                    )
                    if task and int(task.get("task_id") or 0) > 0:
                        from supervisor_card import supervisor_rows as _sv_rows
                        extra_rows = _sv_rows(task)
                except Exception as _sv_err:
                    extra_rows = None
                    _gus().inc("supervisor_rows_errors")
                    logger.warning(
                        f"[ADMIN-CARD] supervisor rows skipped: "
                        f"{type(_sv_err).__name__}: {str(_sv_err)[:120]} — "
                        "بطاقة بلا صفوف عمل تُرسل كما هي (فشل-آمن)"
                    )
            # ══ v18.4.0: قالب بطاقة المشرفين الكامل (من الجداول القائمة) ══
            card_html = None
            _template_reason = ""
            if _db is not None and task and int(task.get("task_id") or 0) > 0:
                try:
                    _ctx = await _db.get_supervisor_card_context(
                        int(task["task_id"])) or {}
                    # v18.8.0: الأولوية للزمن الحي من الحدث نفسه (msg_date_ts)،
                    # ثم المخزن في صف المهمة (اتساق إعادة البناء لاحقاً).
                    _arrival_live = float(data.get("msg_date_ts") or 0)
                    if _arrival_live > 0:
                        _ctx["arrival_ts"] = _arrival_live
                    card_html = _supervisor_card_html_from_ctx(_ctx, analysis)
                except Exception as _card_err:
                    card_html = None
                    _template_reason = f"ctx:{type(_card_err).__name__}"
                    _gus().inc("admin_card_template_errors")
                    logger.debug(
                        f"admin card template skipped: "
                        f"{type(_card_err).__name__}: {str(_card_err)[:120]}"
                    )
            # ══ v18.4.2 — «بنفس البطاقة» ممنوع: القالب الغني لا يهبط صامتاً
            # إلى legacy (قرار المالك: بطاقة المشرفين في قناة المشرفين حرفياً).
            # task مفقود (ADMIN_TASKS_ENABLED=false أو فشل إنشاء الصف) أو
            # السياق فشل ⇒ بناء القالب من صف alerts مباشرة (بيانات موثقة
            # حصراً — لا قيم مُختلقة). legacy يبقى فقط عند غياب الصف ذاته.
            if card_html is None and _db is not None and msg_hash:
                try:
                    _arow = await _db.get_alert_row_basic(msg_hash)
                    if _arow:
                        _now = time.time()
                        _ts = float(_arow.get("timestamp") or 0) or _now
                        # alert_text مخزّن مهرَّب HTML (مخرج build_alert_html
                        # v17.4) — فك الهروب كي لا يهرب القالب مرتين.
                        from html import unescape as _html_unesc
                        _raw_body = _html_unesc(
                            str(_arow.get("alert_text") or "")).strip()
                        # الرمز القصير: من المهمة إن وُجدت (اتساق مع الأزرار)،
                        # وإلا فضاء منفصل بلا تصادم مع أرقام supervisor_tasks.
                        if task and int(task.get("task_id") or 0) > 0:
                            _code_id = int(task["task_id"])
                            _fb_state = str(task.get("state") or "new")
                        else:
                            _code_id = 10_000_000 + int(_arow.get("id") or 0)
                            _fb_state = "new"
                        _fallback_ctx = {
                            "task_id": _code_id,
                            "state": _fb_state,
                            "age_s": max(0, int(_now - _ts)),
                            # v18.8.0: الزمن الحقيقي من alerts.msg_date_ts إن
                            # وُجد، وإلا من الحدث الحي؛ غيابهما = السلوك القديم.
                            "arrival_ts": (float(_arow.get("msg_date_ts") or 0)
                                           or float(data.get("msg_date_ts") or 0))
                                           or None,
                            "display": str(_arow.get("sender_display") or ""),
                            "username": str(_arow.get("sender_username") or ""),
                            "sender_id": int(_arow.get("sender_id") or 0),
                            "keyword": str(_arow.get("keyword") or ""),
                            "confidence": _arow.get("confidence"),
                            "account_name": str(_arow.get("account_name") or ""),
                            "body_text": _raw_body,
                            "contact_url": str(_arow.get("sender_contact_url") or ""),
                            "msg_link": str(_arow.get("msg_link") or ""),
                        }
                        card_html = _supervisor_card_html_from_ctx(
                            _fallback_ctx, analysis)
                        if card_html:
                            _template_reason = _template_reason or "task_missing"
                except Exception as _fb_err:
                    _template_reason = _template_reason or \
                        f"fallback:{type(_fb_err).__name__}"
            if card_html is None and msg_hash:
                # هبوط legacy صادق — تحذير ظاهر لا صمت (سبب مقروء)
                _gus().inc("admin_card_legacy_fallback")
                logger.warning(
                    f"[ADMIN-CARD] legacy fallback hash={str(msg_hash)[:16]} "
                    f"reason={_template_reason or 'no_alert_row'} — "
                    "بطاقة الأعضاء تُرسل للإدارة كما هي (فشل-آمن)")
            # ══ الوجهات (v18.4.1 — قرار المالك): قناة المشرفين أولاً ══
            # نسخة واحدة في القناة؛ غيابها يعيد وضع v18.4.0 (خاص كل
            # مشرف من ADMIN_USER_IDS) ثم التوافق الأقدم (وجهة واحدة).
            try:
                _sv_channel = int(
                    getattr(CFG, "SUPERVISORS_CHANNEL_ID", 0) or 0)
            except Exception:
                _sv_channel = 0
            if _sv_channel < 0:
                _admins = [_sv_channel]
            else:
                try:
                    _admins = [int(a) for a in (
                        getattr(CFG, "ADMIN_USER_IDS", ()) or ())]
                except Exception:
                    _admins = []
                _admins = [a for a in _admins if a > 0]
                if not _admins:
                    # التوافق الأقدم: وجهة واحدة ADMIN_ALERT_CHAT_ID — قد
                    # تكون قناة (سالب) أو DM (موجب)؛ الصفر يعني غائبة.
                    _legacy = int(getattr(CFG, "ADMIN_ALERT_CHAT_ID", 0) or 0)
                    _admins = [_legacy] if _legacy != 0 else [
                        int(getattr(admin_bot, "chat_id", 0) or 0)]
            # نسخة سطحية من البيانات — مسار الإدارة لا يعدّل مدخلات الأعضاء
            payload = dict(data)
            if analysis and analysis.get("review_band"):
                # v19.4.0: بطاقة حزام MEDIUM — ترويسة صريحة + زر ترقية للأعضاء
                _rv_head = "🟡 طلب محتمل — بانتظار المراجعة (لم يُرسل للأعضاء)"
                payload["text"] = f"{_rv_head}\n{payload.get('text') or ''}"
                if card_html:
                    card_html = f"<b>{_rv_head}</b>\n{card_html}"
                try:
                    from supervisor_card import ACT_PROMOTE as _ACT_PM, _btn as _sv_btn
                    _tid_rv = int((task or {}).get("task_id") or 0)
                    if _tid_rv > 0:
                        extra_rows = [[_sv_btn("📤 إرسال للأعضاء", _ACT_PM, _tid_rv)]] + list(extra_rows or [])
                except Exception as _pm_err:
                    logger.debug(f"review promote button skipped: {type(_pm_err).__name__}")
            _sent = 0
            for _admin in _admins:
                try:
                    ok, method, reason = await admin_bot.send(
                        payload, analysis=analysis, extra_rows=extra_rows,
                        chat_id=_admin, card_html=card_html)
                except Exception as _send_err:
                    ok, method, reason = False, "", \
                        f"error:{type(_send_err).__name__}"
                if ok:
                    _sent += 1
                    _gus().inc("admin_card_sent")
                    if extra_rows:
                        _gus().inc("supervisor_card_sent")
                    # v18.4.0/18.4.1: تسجيل النسخة (alert_id, chat_id,
                    # message_id) — نسخة القناة بلا admin_id فردي (0).
                    if _db is not None and task and int(task.get("task_id") or 0) > 0:
                        try:
                            _amid = int(getattr(admin_bot, "last_alert_message_id", 0) or 0)
                            if _amid:
                                await _db.upsert_supervisor_card_copy(
                                    int(task["task_id"]),
                                    _admin if _admin > 0 else 0,
                                    _admin, _amid,
                                    msg_hash=str(msg_hash or ""))
                                await _db.set_supervisor_task(
                                    int(task["task_id"]), admin_chat_id=_admin,
                                    admin_message_id=_amid)
                        except Exception as _link_err:
                            logger.debug(
                                f"supervisor copy link skipped: "
                                f"{type(_link_err).__name__}")
                else:
                    # مواصفة حرفية: فشل الإرسال للوجهة (403 — البوت ليس
                    # مشرفاً في قناة المشرفين / لم يضغط مشرف Start في وضع
                    # الخاص، أو حظر) يُسجل ولا يوقف بقية المسار.
                    _gus().inc("admin_card_failed")
                    if "403" in str(reason or ""):
                        _gus().inc("admin_channel_403" if _admin < 0
                                   else "admin_dm_403")
                    logger.warning(
                        f"[ADMIN-CARD] FAILED dest={_admin} "
                        f"reason={reason or 'unknown'} — بقية المشرفين "
                        "يتابعون (fail-soft)، تسليم الأعضاء غير متأثر"
                    )
            _ms = (time.perf_counter() - _t0) * 1000.0
            if _sent:
                logger.info(
                    f"[ADMIN-CARD] distributed copies={_sent}/{len(_admins)} "
                    f"template={'full' if card_html else 'legacy'} "
                    f"latency_ms={_ms:.0f}"
                )
        except Exception as e:
            _gus().inc("admin_card_failed")
            logger.warning(
                f"[ADMIN-CARD] error dest={getattr(admin_bot, 'chat_id', '?')}: "
                f"{type(e).__name__}: {str(e)[:150]} — members delivery unaffected"
            )

    async def process_event_from_queue(self, event_data: Dict[str, Any], retry_count: int = 0) -> bool:
        """True = بلغ الحدث حالة نهائية (أُرسل/رُفض بسبب مسجّل)، False = فشل
        وأُعيدت جدولته عبر DLQ (v19.4.0: العامل لا يُقِرّ الصف عندها)."""
        start_time = time.perf_counter()
        _lat_mark(event_data, "pipeline")
        async with self._pipeline_sem:
            try:
                await self._process_event_pipeline(event_data)
                processing_time = (time.perf_counter() - start_time) * 1000
                await self._update_avg_time(processing_time); await self._inc_stat("queue_processed")
                return True
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(
                    f"process_event_from_queue error [{self.account['name']}] "
                    f"chat={event_data.get('chat_id')} msg={event_data.get('message_id')} "
                    f"(retry_count={retry_count}): {e}"
                )
                await self._inc_stat("errors"); self._stats["last_error"] = str(e)
                _dtrace("pipeline", "error_retry", event_data,
                        error=f"{type(e).__name__}: {str(e)[:80]}", attempt=retry_count)
                await self._dlq.push(event_data, e, retry_count=retry_count)
                return False

    async def _process_event_pipeline(self, data: Dict[str, Any]):
        try:
            _gate_dec = get_alert_gate().evaluate_event(data, stage="pipeline")
            if not _gate_dec.allowed:
                _m = _gate_dec.meta or {}
                self._stale_log_seq += 1
                # v15.4.1: throttle — أول 3 إسقاطات ثم كل 100 (كان فيض سجل يخنق المخرجات)
                if self._stale_log_seq <= 3 or self._stale_log_seq % 100 == 0:
                    logger.info(
                        f"⏳ stale event dropped [pipeline] | chat={_m.get('chat_id')} "
                        f"msg={_m.get('message_id')} | {_gate_dec.reason} | "
                        f"age={_m.get('age_seconds')}s > limit={_m.get('limit_seconds')}s "
                        f"(unified_alerts gate, dropped#{self._stale_log_seq})"
                    )
                return
        except Exception as _gate_err:
            logger.debug(f"unified gate pipeline skipped: {type(_gate_err).__name__}")
        # v15.5.0: في وضع التفريغ (drain) يتوقف إثراء المرسل عبر تيليجرام —
        # 27 فشلاً مقابل صفر نجاح تحت الحمل (sender_resolve_failure=27 /
        # success=0) — انتظار كيان بارد يضرب سلالة العمال بلا مقابل.
        _draining = bool(getattr(getattr(self, "_bot_ref", None), "drain_mode", False))
        # v19.2.0: جلب حقائق الوصول مبكراً بالتوازي مع التحقق/التحليل —
        # تكون جاهزة (أو شبه جاهزة) لحظة بناء البطاقة بدل رحلة DB متسلسلة.
        self._prefetch_facts(data)
        # v19.5.0: الحل اللحظي للهوية يبدأ الآن بالتوازي مع التحقق/التحليل
        # (كان يبدأ بعدهما ويستهلك ~0.5s متسلسلة في مسار الإرسال).
        self._prefetch_realtime_resolve(data)
        if data.get("_sender_needs_enrichment"):
            # v18.8.0: إثراء مقيّد بسقف (كان بلا سقف) + fallback DB كما هو
            await self._enrich_sender_bounded(data, draining=_draining)
        elif data.get("sender_id") and not data.get("sender_username"):
            if _hp.cp_v2() and not data.get("_recovered"):
                # v19.6.0: إثراء عرض فقط — خلفي على data نفسها (إن اكتمل قبل
                # البناء ظهر في البطاقة). القياس: كان يبلغ سقف 200ms على DB بعيد.
                spawn_bg(self._enrich_sender_from_db(data), name="enrich_db_bg")
                _lp.inc("v2_enrich_db_bg")
            else:
                await self._enrich_sender_from_db_capped(data)
        _lat_mark(data, "enriched")
        if not await self._validate_event(data): return
        _lat_mark(data, "validated")
        msg_hash, validated_text, is_new = await self._store_message(data)
        _lat_mark(data, "stored")
        if not is_new:
            if data.get("_recovered"):
                try:
                    _receipt = await self.db.alert_exists(msg_hash)
                except Exception:
                    _receipt = False
                if _receipt:
                    from unified_alerts.stats import get_unified_stats as _gus
                    _gus().inc("recovered_dupe_skip")
                    logger.info(
                        f"♻️ recovered event has alert receipt — skip "
                        f"[chat={data.get('chat_id')} msg={data.get('message_id')}] "
                        f"(unified_alerts inflight)"
                    )
                    return
                logger.warning(
                    f"♻️ recovered event WITHOUT alert receipt — re-sending "
                    f"[chat={data.get('chat_id')} msg={data.get('message_id')}] "
                    f"(unified_alerts inflight: previous attempt crashed before send)"
                )
                if validated_text is None:
                    validated_text = self._recover_captured_text(data)
                await self._analyze_and_alert(data, msg_hash, validated_text)
                return
            await self._inc_stat("duplicates"); return
        if validated_text is None:
            validated_text = self._recover_captured_text(data)
        await self._analyze_and_alert(data, msg_hash, validated_text)

    async def _validate_event(self, data: Dict[str, Any]) -> bool:
        sender_id = data.get("sender_id", 0); chat_id = data.get("chat_id", 0)
        # ══ v15.3.0: هوية القناة الهدف لا تولّد تنبيهات أبداً ══
        # (نشر يدوي بالقناة / تنبيهات النظام / أي صدى — يُسقط قبل أي
        # استعلام DB كي لا تظهر هوية القناة الهدف في بطاقة تنبيه)
        if _target_identity_match(chat_id) or _target_identity_match(sender_id):
            await self._inc_stat("echo_skipped")
            return False
        # ══ v15.6.0: الفحوص المتسلسلة أصبحت متزامنة (طلب المالك: «الفلترة
        # بشكل متزامن») ══
        # الكود القديم كان ينتظر 4-5 جولات DB متتابعة لكل رسالة
        # (is_blocked_sender → is_blocked_chat → is_feature_enabled →
        # is_source_allowed → is_ignored_async) — على Supabase كل جولة
        # 100-300ms أي 0.4-1.2s تأخير مُضاف لكل حدث على الحد. الآن تُطلق
        # كلها معاً (asyncio.gather) وتُقيَّم نتائجها **بالترتيب الأصلي
        # نفسه** فيُحفظ قرار كل فحص وعدّ إحصاءاته بالضبط. عدّ الاستعلامات
        # ثابت أيضاً: فحصا sources_scope وantispam ملفوفان بحيث لا يُطلق
        # الاستعلام الداخلي إلا إذا وصل إليه المسار الأصلي. الاستثناءات
        # تنتشر كما قبلها (بلا return_exceptions) — فشل DB يذهب للـDLQ.
        aspam = get_antispam()

        async def _scope_pair() -> Tuple[bool, bool]:
            # (feature_enabled, allowed) — نفس شرط الاستعلام الأصلي حرفياً
            if await self.db.is_feature_enabled("sources_scope"):
                return (True, await self.db.is_source_allowed(chat_id))
            return (False, True)

        async def _aspam_pair() -> Tuple[bool, bool]:
            # (sync_ignored, async_ignored) — الفحص المتزامن (ذاكرة) أولاً
            # كما في الأصل، والاستعلام اللامتزامن لا يُطلق إلا إن لم يُحسم
            if aspam.is_ignored(sender_id):
                return (True, False)
            return (False, bool(await aspam.is_ignored_async(sender_id)))

        blocked_sender, blocked_chat, (scope_on, scope_ok), (aspam_sync, aspam_async) = await asyncio.gather(
            self.db.is_blocked_sender(sender_id),
            self.db.is_blocked_chat(chat_id),
            _scope_pair(),
            _aspam_pair(),
        )
        if blocked_sender:
            _dtrace("validate", "blocked_sender", data, ring=False)
            return False
        if blocked_chat:
            _dtrace("validate", "blocked_chat", data, ring=False)
            return False
        if scope_on and not scope_ok:
            await self._inc_stat("source_skipped")
            _dtrace("validate", "source_scope", data, ring=False)
            return False
        if aspam_sync or aspam_async:
            await self._inc_stat("spam_skipped")
            _dtrace("validate", "spam_ignored_sender", data)
            return False
        text = data.get("text", "")
        if is_self_sender(sender_id) or is_alert_card_echo(text) or is_activity_message(text):
            await self._inc_stat("echo_skipped")
            return False
        if text:
            try:
                from unified_alerts.filter_policy import FilterPolicy as _FP
                if not _FP.quick_ok(text):
                    await self._inc_stat("length_rejected")
                    _dtrace("validate", "length", data)
                    return False
            except Exception:
                _stripped = str(text).strip()
                try:
                    _cfg_min_len = int(getattr(CFG, "MIN_MESSAGE_LENGTH", 6) or 6)
                except Exception:
                    _cfg_min_len = 6
                try:
                    _cfg_max_len = int(getattr(CFG, "MAX_MESSAGE_LENGTH", 65) or 65)
                except Exception:
                    _cfg_max_len = 65
                if not (_cfg_min_len <= len(_stripped) <= _cfg_max_len):
                    await self._inc_stat("length_rejected"); return False
        return True

    async def _store_message(self, data: Dict[str, Any]) -> Tuple[str, Optional[str], bool]:
        text = data.get("text", ""); chat_id = data.get("chat_id", 0); message_id = data.get("message_id", 0)
        media_type = data.get("media_type", "media"); timestamp = data.get("timestamp", time.time())
        try:
            from unified_alerts.filter_policy import FilterPolicy as _FP
            _v = _FP.check(text)
            validated_text = _v.stripped_text if _v.ok else None
        except Exception:
            validated_text = None
        norm = (text or "").lower().strip(); msg_hash = fast_hash(f"{chat_id}_{message_id}_{norm}")
        async with self._processed_lock:
            if msg_hash in self._processed_hashes:
                return msg_hash, validated_text, False
            self._processed_hashes[msg_hash] = True
            # v15.5.0 سقف ذاكرة: القاموس غير المحدود كان ينمو مع عمر العملية
            # (16k حدث/يوم × 8 أيام ≈ 130k مُدخل) — جزء من انفجار RSS 456MB.
            # التقليم نادر (مرة كل ~100k حدث) وتكلفته ميلي‌ثوانٍ.
            if len(self._processed_hashes) > 100000:
                for _k in list(self._processed_hashes.keys())[:20000]:
                    self._processed_hashes.pop(_k, None)
        rec = MessageRecord(message_hash=msg_hash, chat_id=chat_id, sender_id=data.get("sender_id", 0),
            message_text=validated_text or f"[{media_type}]", timestamp=timestamp)
        # v19.2.0: المسار السريع — قرار الجِدة من الذاكرة والكتابة خلفية
        # v19.4.0: كل حدث طازج (لا المسترد) يقرر الجِدة من الذاكرة والكتابة
        # خلفية — كانت رحلتا DB متزامنتان (messages + sender_stats) لكل رسالة.
        _bg_ins = getattr(self.db, "try_insert_message_bg", None) \
            if (data.get("_fast_lane") or bool(getattr(CFG, "BG_MESSAGE_INSERT", True))) \
            and not data.get("_recovered") else None
        if _bg_ins is not None and asyncio.iscoroutinefunction(_bg_ins):
            is_new = await _bg_ins(rec)
        else:
            is_new = await self.db.try_insert_message(rec)
        return msg_hash, validated_text, is_new

    async def _analyze_and_alert(self, data: Dict[str, Any], msg_hash: str, validated_text: Optional[str]):
        # ══ v15.1.0: إيقاف الفلترة مؤقتاً (من لوحة التحكم) ══
        # فحص ذاكرة خالص (bool) — الرسالة ما تزال تُلتقط وتُحفظ في messages
        # لكن لا تُحلل ولا تُحسم ولا تُنبه حتى إعادة التفعيل. يُحفظ المفتاح
        # في app_settings فيبقى بعد إعادة التشغيل (إيقاف صريح لا يُنسى).
        if _DASH.ops.filtering_paused:
            self._stats["ops_paused_filter_msgs"] = self._stats.get("ops_paused_filter_msgs", 0) + 1
            _DASH.ops.bump("paused_filter_msgs")
            return
        sender_id = data.get("sender_id", 0); has_media = bool(data.get("media_object"))
        start_time = time.perf_counter()
        # ══ v14.7.0: لقطة الذكاء على الخلفية ══
        # 4 كتابات DB متسلسلة (~0.4-1.2s على Supabase) كانت تحجب تحليل
        # كل رسالة — الآن تنطلق خلفياً (spawn_bg) ومتوازية (gather داخلها)
        # — لا تعتمدية read-your-writes في مسار التنبيه الحالي، ورفع الحدث
        # التالي نفسه يستفيد من الكتابات المكتملة في الإثراء من DB.
        try:
            from task_util import spawn_bg as _spawn_bg
            _spawn_bg(
                self._record_intel_snapshot(
                    data, msg_hash,
                    validated_text if validated_text is not None else (data.get("text") or None)),
                name=f"intel_{self.account['name']}_{data.get('chat_id')}_{data.get('message_id')}",
            )
        except Exception as _ie_err:
            logger.debug(f"intel snapshot skipped [{self.account['name']}]: {type(_ie_err).__name__}")
        if validated_text:
            # ══ v15.6.0: البوابة السريعة (FastGate — Aho-Corasick) ══
            # مسح واحد O(len) على «مصادر القبول فقط» — القرار reject
            # مكافئ رياضياً لمسار no_keyword في المحرك (صفر خسارة تنبيه،
            # مع rescue-fuzzy احتياطي). الرفض هنا يوفر 15-20 مسح شجرة
            # Python + fuzzy + 7 passes regex لكل رسالة مرفوضة (98.6%
            # من الحركة) — فشل-آمن: أي خلل → تحليل كامل كما اليوم.
            _fg_skip = False
            _reused = None
            if _hp.cp_v2():
                try:
                    _pre = _PRE_ANALYSIS.pop((data.get("chat_id"), data.get("message_id")), None)
                    if _pre is not None and _pre[0] == validated_text:
                        _reused = _pre[1]
                except Exception:
                    _reused = None
            if _reused is not None:
                analysis = _reused
                _fg_skip = True
                _lp.inc("v2_analysis_reused")
            try:
                from fast_gate import get_fast_gate as _get_fg
                _fg = _get_fg() if _reused is None else None
                if _fg is not None and _hp.cp_v2():
                    _fg_verdict, _fg_meta = _fg.evaluate(validated_text)
                elif _fg is not None:
                    _fg_verdict, _fg_meta = await asyncio.to_thread(_fg.evaluate, validated_text)
                if _fg is not None:
                    if _fg_verdict == "reject":
                        _fg_skip = True
                        self._stats["fast_gate_rejected"] = self._stats.get("fast_gate_rejected", 0) + 1
                        analysis = {
                            "valid": False,
                            "decision": "ignore",
                            "reason": "no_keyword_fast_gate",
                            "keyword": None,
                            "intent_verb": None,
                            "academic_object": None,
                            "confidence": 0.0,
                            "score": 0.0,
                            "reasons": [],
                            "urgent": False,
                            "spam_score": 0.0,
                            "analysis_time_ms": _fg_meta.get("scan_ms"),
                            "fast_gate": True,
                        }
            except Exception as _fg_err:
                logger.debug(f"fast gate skipped [{self.account['name']}]: {type(_fg_err).__name__}")
            if not _fg_skip:
                analysis = await self.filter.analyze(validated_text)
            _lat_mark(data, "reanalyzed")
            decision = analysis.get("decision", "ignore"); confidence = analysis.get("confidence", 0.0)
            reasons = analysis.get("reasons", [])
            intent_verb = analysis.get("intent_verb"); academic_object = analysis.get("academic_object")
            keyword = analysis.get("keyword")
            if isinstance(keyword, (tuple, list)): keyword = keyword[0] if keyword else None
            if isinstance(intent_verb, (tuple, list)): intent_verb = intent_verb[0] if intent_verb else None
            if isinstance(academic_object, (tuple, list)): academic_object = academic_object[0] if academic_object else None
            analysis.update({"decision": decision, "confidence": confidence, "reasons": reasons,
                             "intent_verb": intent_verb, "academic_object": academic_object, "msg_hash": msg_hash})
            await self._update_decision_stats(decision, confidence)
            if analysis.get("valid") and has_media: analysis["has_media"] = True
            elif has_media: analysis = {"valid": False, "reason": "media_only_no_text", "keyword": None, "decision": "ignore"}
        else:
            analysis = {"valid": False, "reason": "no_content", "keyword": None, "decision": "ignore"}
        if CFG.ANTISPAM_ENABLED:
            try:
                spam_action, _spam_info = await get_antispam().observe(
                    sender_id, data.get("chat_id"), validated_text or "", ts=data.get("timestamp")
                )
                if spam_action == "spam":
                    await self._inc_stat("spam_blocked")
                    _dtrace("analyze", "spam", data,
                            decision=analysis.get("decision"), ring=analysis.get("decision") != "ignore")
                    return
            except Exception as e:
                logger.debug(f"antispam observe skipped [{self.account['name']}]: {e}")
        chat_id_rule = data.get("chat_id", 0)
        allowlist_hit = False
        if CFG.ALLOWLIST_ENABLED and await self.db.is_feature_enabled("allowlist"):
            try:
                allowlist_hit = (
                    await self.db.is_sender_allowed(sender_id)
                    or await self.db.is_chat_allowed(chat_id_rule)
                )
                if allowlist_hit:
                    await self._inc_stat("allowlist_hits")
            except Exception as _al_err:
                logger.debug(f"allowlist check skipped [{self.account['name']}]: {_al_err}")
        rule_result = None
        if not allowlist_hit and CFG.RULE_ENGINE_ENABLED and await self.db.is_feature_enabled("rule_engine"):
            try:
                rule_result = await self.db.apply_rules(
                    validated_text or "", source_chat_id=chat_id_rule,
                    sender_id=sender_id, confidence=analysis.get("confidence", 0.0),
                )
                if rule_result is not None:
                    action = rule_result.get("action")
                    if action == "block":
                        await self._inc_stat("rules_blocked")
                        _dtrace("analyze", "rule_block", data)
                        return
                    if action == "tag" and rule_result.get("action_value"):
                        analysis["rule_tag"] = str(rule_result["action_value"])[:120]
            except Exception as _rule_err:
                logger.debug(f"rule engine skipped [{self.account['name']}]: {_rule_err}")
        if validated_text and analysis.get("keyword") is not None:
            try:
                from classifier import classify_text as _classify_text
                _cls = _classify_text(validated_text)
                analysis["subject"] = _cls.get("subject", "")
                analysis["subject_key"] = _cls.get("subject_key", "")
                analysis["type_tag"] = _cls.get("type", "")
                analysis["classified"] = bool(_cls.get("classified"))
            except Exception as _cls_err:
                logger.debug(f"classify skipped [{self.account['name']}]: {_cls_err}")
            try:
                from classifier import extract_deadline as _extract_deadline
                analysis["deadline"] = _extract_deadline(validated_text)
            except Exception as _dl_err:
                logger.debug(f"deadline extract skipped [{self.account['name']}]: {_dl_err}")
        decision = analysis.get("decision", "ignore")
        is_valid = (
            (analysis.get("valid", False) and decision == "accept")
            or allowlist_hit
            or (rule_result is not None and rule_result.get("action") == "allow")
        )
        if validated_text and analysis.get("keyword") is not None:
            # v19.2.0: سجل التحليل كتابة تدقيق فقط — خلفية بلا حجب التنبيه
            from task_util import spawn_bg as _spawn_bg_ma
            try:
                _decision_v11 = analysis.get("decision", "ignore")
                _reasons_v11 = analysis.get("reasons") or []
                _kw_v11 = analysis.get("keyword")
                _ma_payload = ({
                    "chat_id": chat_id_rule, "message_id": data.get("message_id"),
                    "user_id": sender_id, "msg_hash": msg_hash,
                    "intent": str(analysis.get("intent_verb") or "") or None,
                    "intent_confidence": float(analysis.get("confidence") or 0.0),
                    "matched_keywords": json.dumps([str(_kw_v11)]) if _kw_v11 is not None else None,
                    "matched_patterns": json.dumps([str(r) for r in _reasons_v11[:8]]) if _reasons_v11 else None,
                    "academic_context": str(analysis.get("academic_object") or "") or None,
                    "urgency_score": 1.0 if analysis.get("urgent") else 0.0,
                    "final_score": float(analysis.get("score")) if isinstance(analysis.get("score"), (int, float)) else None,
                    "classification": str(_decision_v11),
                    "accepted": _decision_v11 == "accept",
                    "rejected": _decision_v11 != "accept",
                    "rejection_reason": (None if _decision_v11 == "accept"
                                         else ("; ".join(str(r) for r in _reasons_v11[:8])
                                               or str(analysis.get("reason") or "") or None)),
                    "detection_reason": str(_kw_v11) if _kw_v11 is not None else None,
                    "processing_time_ms": round((time.perf_counter() - start_time) * 1000, 3),
                    "engine_version": str(BOT_VERSION),
                    "filter_version": f"intent-engine-v{FILTER_ENGINE_VERSION}",
                })
                _subm = getattr(self.db, "submit_bg_write", None)
                if _subm is not None:
                    _subm(lambda _p=_ma_payload: self.db.record_message_analysis(_p), kind="msg_analysis")
                else:
                    _spawn_bg_ma(_bg_db_write(self.db, self.db.record_message_analysis(_ma_payload)),
                                 name="msg_analysis")
            except Exception as _ma_err:
                logger.debug(f"message_analysis log skipped [{self.account['name']}]: {type(_ma_err).__name__}")
        # v19.2.0: تحديث السمعة خلفياً — لا يؤثر على قرار هذه الرسالة
        # (can_send_alert يقرأ last_alert_time المكتوب بعد الإرسال لا السمعة
        # اللحظية) — يوفّر رحلة DB كاملة على المسار الحرج لكل تنبيه.
        try:
            from task_util import spawn_bg as _spawn_bg_rep

            async def _rep_job(_sid=sender_id, _ok=is_valid) -> None:
                try:
                    await _bg_db_write(self.db, self.db.update_sender_reputation(_sid, _ok))
                except Exception as e:
                    logger.warning(f"update_sender_reputation failed [{self.account['name']}]: {e}")
            _spawn_bg_rep(_rep_job(), name="sender_rep")
        except Exception as e:
            logger.debug(f"sender reputation bg skipped: {type(e).__name__}")
        # ══ v19.4.0: حزام MEDIUM + تهدئة صادقة ══
        if not is_valid:
            _dec_v194 = analysis.get("decision", "ignore")
            if _dec_v194 == "review":
                _dtrace("analyze", "review_band", data,
                        confidence=analysis.get("confidence"))
                if bool(getattr(CFG, "REVIEW_TO_SUPERVISORS", False)) and validated_text:
                    self._dispatch_review_card(data, analysis, msg_hash, validated_text)
            elif analysis.get("keyword") is not None:
                _dtrace("analyze", f"ignore:{str(analysis.get('reason') or 'low_score')[:40]}",
                        data, confidence=analysis.get("confidence"))
        _cooldown_ok = True
        if is_valid and bool(getattr(CFG, "SENDER_COOLDOWN_ENABLED", True)):
            _cooldown_ok = await self.db.can_send_alert(sender_id)
            _lat_mark(data, "cooldown")
            if not _cooldown_ok:
                # كان كتماً بلا أي أثر — الآن عدّاد + سجل قرار
                await self._inc_stat("cooldown_suppressed")
                _dtrace("analyze", "sender_cooldown", data)
        if is_valid and _cooldown_ok:
            if data.get("_recovered"):
                try:
                    from unified_alerts.stats import get_unified_stats as _gus
                    _gus().inc("recovered_resend")
                except Exception:
                    pass
            # ══ v18.4.0 (مواصفة بطاقة التنبيه): البطاقتان في اللحظة نفسها
            # وبشكل مستقل — بطاقة المشرفين تُطلق خلفيةً هنا (فشلها لا يمس
            # الأعضاء) وبطاقة الأعضاء تُرسل مباشرة بعدها بلا حجب متبادل.
            # v18.2.0 كان يشترط تأكيد تسليم الأعضاء أولاً — أُلغي الشرط
            # (فشل إحداهما لا يعطّل الأخرى، ولا تتكرر عند إعادة المحاولة).
            # v18.4.0: تصنيف المرسل الحي (sender_labels) يُحقن في البيانات
            # كي يظهر القوسان على سطر اسم بطاقة الأعضاء خلال ثوانٍ.
            try:
                if sender_id > 0:
                    _lbl = await self.db.get_sender_label(sender_id)
                    if _lbl and str(_lbl.get("label") or "").strip():
                        data["_sender_label"] = str(_lbl["label"]).strip()
            except Exception as _lbl_err:
                logger.debug(
                    f"[CARD-LABEL] read skipped [{self.account.get('name', '?')}]: "
                    f"{type(_lbl_err).__name__}")
            _lat_mark(data, "label")
            try:
                data["_members_label_display"] = str(
                    getattr(CFG, "MEMBERS_LABEL_DISPLAY", "full") or "full")
            except Exception:
                pass
            _lat_mark(data, "analyzed")
            self._maybe_send_admin_alert(data, analysis=analysis, msg_hash=msg_hash)
            _delivered = await self._send_alert(data, keyword=analysis.get("keyword") or "طلب", text=validated_text or "",
                                   msg_hash=msg_hash, analysis=analysis)
            if _delivered:
                await self._inc_stat("alerts_sent")
                async with self._stats_lock: self._stats["last_alert_time"] = time.time()
        # v19.4.0: كتابات الإثراء (جهة الاتصال/الوصول) خلفية بسقف معلّق —
        # كانت 3 رحلات DB متزامنة لكل رسالة (حتى المرفوضة) تحجز العامل
        # وتخنق مجمع الاتصالات فيتشبع الطابور ويُسقط صمام القبول طلبات.
        _bg_submit = getattr(self.db, "submit_bg_write", None)
        if _bg_submit is not None and bool(getattr(CFG, "BG_ENRICH_WRITES", True)):
            try:
                _bg_submit(lambda _d=data, _s=sender_id: self._write_sender_enrichment(_d, _s),
                           kind="sender_enrichment")
            except Exception as _bge:
                logger.debug(f"bg enrichment submit failed: {type(_bge).__name__}")
        else:
            await self._write_sender_enrichment(data, sender_id)
        processing_time = (time.perf_counter() - start_time) * 1000
        await self._update_avg_time(processing_time)

    def _dispatch_review_card(self, data: Dict[str, Any], analysis: Dict[str, Any],
                              msg_hash: str, text: str) -> None:
        """v19.4.0: بطاقة «بانتظار المراجعة» للمشرفين + مُرسِل ترقية مؤجَّل."""
        try:
            from unified_alerts.review_registry import get_review_registry

            _data = dict(data)
            _an = dict(analysis)
            _kw = _an.get("keyword") or "طلب"

            async def _promote() -> bool:
                _an2 = dict(_an)
                _an2.pop("review_band", None)
                _an2["promoted_by_supervisor"] = True
                return bool(await self._send_alert(
                    dict(_data), keyword=_kw, text=text, msg_hash=msg_hash, analysis=_an2))

            get_review_registry().register(msg_hash, _promote)
            _an_card = dict(_an)
            _an_card["review_band"] = True
            self._maybe_send_admin_alert(data, analysis=_an_card, msg_hash=msg_hash)
            from unified_alerts.stats import get_unified_stats as _gus
            _gus().inc("review_cards_dispatched")
        except Exception as e:
            logger.debug(f"review card dispatch skipped: {type(e).__name__}")

    async def _write_sender_enrichment(self, data: Dict[str, Any], sender_id: Any) -> None:
        """كتابات جهة اتصال المرسل وتفاصيل الوصول (كانت مضمّنة في _analyze_and_alert)."""
        try:
            _fb_links = build_telegram_links(
                data.get("chat_id"), data.get("message_id"), username=data.get("chat_username")
            )
            _msg_link = data.get("_alert_msg_link") or _fb_links.get("message") or "#"
            _group_link = data.get("_alert_group_link") or _fb_links.get("group") or "#"
            contact = {
                "sender_id": sender_id, "access_hash": data.get("sender_access_hash"),
                "username": data.get("sender_username"), "first_name": data.get("sender_first_name"),
                "last_name": data.get("sender_last_name"), "chat_id": data["chat_id"], "message_id": data["message_id"],
                "msg_link": _msg_link if _msg_link != "#" else None,
                "group_link": _group_link if _group_link != "#" else None,
                "phone": data.get("sender_phone"),
                "usernames": data.get("sender_usernames"),
                "owner_account": data.get("owner_account") or data.get("account_name", self.account["name"]),
            }
            if CFG.SENDER_INTEL_ENABLED:
                contact.update(_sender_meta_to_contact(data))
            # ══ v17.6 (مواصفة المرحلة 1-ب): هوية المرسل النهائية ──
            # user|bot|deleted من السمات الصريحة؛ المرسل الخفي: كيانه
            # المحادثة نفسها (sender_chat_id == chat_id) = anonymous_admin،
            # وإن اختلف = channel (منشور قناة داخل المحادثة). الـhook في
            # upsert_sender_contact يعبّئ sender_contacts/sender_usernames
            # تلقائياً — القيم غير المتاحة تبقى None ولا تخمين.
            try:
                _st_raw = str(data.get("sender_type") or "").strip().lower()
                _ctype = _st_raw if _st_raw in ("user", "channel") else ""
                if data.get("sender_is_deleted"):
                    _ctype = "deleted"
                elif data.get("sender_is_bot"):
                    _ctype = "bot"
                elif _st_raw in ("channel", "none") or (
                    not _ctype and sender_id and int(sender_id) == int(data.get("chat_id") or 0)
                ):
                    _sid_c = int(sender_id or 0)
                    _ctype = (
                        "anonymous_admin"
                        if _sid_c and _sid_c == int(data.get("chat_id") or 0)
                        else "channel"
                    )
                    if _sid_c:
                        contact["sender_chat_id"] = _sid_c
                if _ctype:
                    contact["sender_type"] = _ctype
            except Exception as _st_err:
                logger.debug(f"v176 sender_type classify skipped [{self.account['name']}]: {type(_st_err).__name__}")
            await self.db.upsert_sender_contact(contact)
        except Exception as e: logger.warning(f"upsert_sender_contact failed [{self.account['name']}]: {e}")
        try:
            _sa_hash = data.get("sender_access_hash")
            if sender_id and isinstance(_sa_hash, int) and _sa_hash != 0:
                _sa_account = data.get("owner_account") or data.get("account_name", self.account["name"])
                await self.db.upsert_sender_access(
                    int(sender_id),
                    _sa_account,
                    int(_sa_hash),
                )
                # ══ v17.6 (المرحلة 1-أ): بالتوازي مع upsert_sender_access
                # القائم (يبقى كما هو) — التفاصيل: is_min/is_contact/
                # is_mutual_contact من السمات المسطحة عند توفرها، None
                # غير ذلك. fail-safe مستقل — لا يؤثر على التنبيه.
                try:
                    await self.db.record_sender_access_detail(
                        int(sender_id),
                        str(_sa_account),
                        access_hash=int(_sa_hash),
                        is_min=(bool(data.get("sender_is_min"))
                                if data.get("sender_is_min") is not None else None),
                        is_contact=(bool(data.get("sender_is_contact"))
                                    if data.get("sender_is_contact") is not None else None),
                        is_mutual_contact=(bool(data.get("sender_is_mutual_contact"))
                                           if data.get("sender_is_mutual_contact") is not None else None),
                        seen_in_chat_id=int(data.get("chat_id") or 0) or None,
                        verified=True,
                    )
                except Exception as _sad_err:
                    logger.debug(f"v176 sender_access_detail skipped [{self.account['name']}]: {type(_sad_err).__name__}")
        except Exception as e:
            logger.debug(f"upsert_sender_access failed [{self.account['name']}]: {type(e).__name__}")

    _URL_RE: "re.Pattern[str]" = re.compile(r"https?://\S+|www\.\S+|t\.me/\S+")
    _MENTION_RE: "re.Pattern[str]" = re.compile(r"@[A-Za-z][A-Za-z0-9_]{4,31}")
    _HASHTAG_RE: "re.Pattern[str]" = re.compile(r"#\S{1,80}")
    _PHONE_RE: "re.Pattern[str]" = re.compile(r"\+\d{7,15}\b")

    @classmethod
    def _extract_text_artifacts(cls, text: Optional[str]) -> Dict[str, Optional[str]]:
        if not text:
            return {"urls": None, "mentions": None, "hashtags": None, "phone_numbers": None}
        try:
            urls = sorted(set(cls._URL_RE.findall(text)))[:20]
            mentions = sorted(set(cls._MENTION_RE.findall(text)))[:20]
            hashtags = sorted(set(cls._HASHTAG_RE.findall(text)))[:20]
            phones = sorted(set(cls._PHONE_RE.findall(text)))[:20]
            return {
                "urls": json.dumps(urls) if urls else None,
                "mentions": json.dumps(mentions) if mentions else None,
                "hashtags": json.dumps(hashtags) if hashtags else None,
                "phone_numbers": json.dumps(phones) if phones else None,
            }
        except Exception:
            return {"urls": None, "mentions": None, "hashtags": None, "phone_numbers": None}

    async def _record_intel_snapshot(self, data: Dict[str, Any], msg_hash: str,
                                     text: Optional[str]) -> None:
        # ══ v14.7.0: الكتابات الأربع متوازية (gather) بدل التسلسل ══
        # مستقلة تماماً (upserts بلا تبعية ترتيب) — زمن اللقطة الكلي
        # = أبطأ كتابة بدلاً من مجموع الأربع (~0.4-1.2s → ~0.1-0.3s).
        db = self.db
        sender_id = data.get("sender_id") or 0
        chat_id = data.get("chat_id") or 0
        ts = data.get("timestamp") or time.time()
        message_id = data.get("message_id")

        async def _w_users() -> None:
            if not sender_id:
                return
            await db.upsert_tg_user({
                "user_id": int(sender_id),
                "access_hash": data.get("sender_access_hash"),
                "first_name": data.get("sender_first_name"),
                "last_name": data.get("sender_last_name"),
                "username": data.get("sender_username"),
                "phone": data.get("sender_phone"),
                "is_bot": data.get("sender_is_bot"),
                "is_verified": data.get("sender_is_verified"),
                "is_premium": data.get("sender_is_premium"),
                "is_scam": data.get("sender_is_scam"),
                "is_fake": data.get("sender_is_fake"),
                "is_deleted": data.get("sender_is_deleted"),
                "status": data.get("sender_status"),
            })

        async def _w_membership() -> None:
            if not (chat_id and sender_id):
                return
            await db.upsert_group_membership({
                "chat_id": int(chat_id), "user_id": int(sender_id),
                "chat_title": data.get("chat_title"),
                "chat_username": data.get("chat_username"),
                "chat_type": data.get("chat_type"),
                "is_member": True,
            })

        async def _w_message() -> None:
            if not (chat_id and message_id):
                return
            artifacts = self._extract_text_artifacts(text)
            await db.record_group_message({
                "chat_id": int(chat_id), "message_id": int(message_id),
                "user_id": int(sender_id) if sender_id else None,
                "message_text": text,
                "message_date": ts,
                "message_link": build_telegram_links(
                    chat_id, message_id, username=data.get("chat_username")
                ).get("message"),
                "reply_to_message_id": data.get("reply_to_message_id"),
                "is_reply": bool(data.get("reply_to_message_id")),
                "is_forward": bool(data.get("is_forward")),
                "media_type": data.get("media_type"),
                "msg_hash": msg_hash,
                **artifacts,
            })

        async def _w_activity() -> None:
            if not (chat_id and sender_id):
                return
            await db.record_user_activity(int(sender_id), int(chat_id),
                                          message_id, ts)

        results = await asyncio.gather(
            _w_users(), _w_membership(), _w_message(), _w_activity(),
            return_exceptions=True,
        )
        for _r in results:
            if isinstance(_r, Exception) and not isinstance(_r, asyncio.CancelledError):
                logger.debug(f"intel snapshot write skipped: {type(_r).__name__}")

    def _account_name_for_client(self, client: Optional[TelegramClient]) -> Optional[str]:
        if client is None:
            return None
        if client is self.client:
            return self.account["name"]
        ref = self._bot_ref
        if ref is not None:
            for mon in getattr(ref, "monitors", []) or []:
                if getattr(mon, "client", None) is client:
                    return mon.account["name"]
        return None

    def _note_post_capable(self, client: Optional[TelegramClient]) -> None:
        name = self._account_name_for_client(client)
        if name:
            _post_capable_accounts.add(name)

    async def _persist_account_hash(self, sender_id: int, access_hash: int) -> None:
        try:
            if self.db is not None:
                await self.db.upsert_sender_account_hash(self.account["name"], int(sender_id), int(access_hash))
        except Exception as e:
            logger.debug(f"persist_account_hash [{self.account['name']}]: {type(e).__name__}")

    async def _resolve_mention_input_users(
        self, c: TelegramClient, data: Dict[str, Any]
    ) -> List[Tuple[str, Any]]:
        out: List[Tuple[str, Any]] = []
        if not CFG.SENDER_MENTION_FIX_ENABLED:
            return out
        sender_id = int(data.get("sender_id") or 0)
        if not sender_id:
            return out
        sending_account = self._account_name_for_client(c) or ""
        src_account = data.get("account_name") or ""
        max_tiers = max(1, int(getattr(CFG, "MENTION_MAX_TIERS_PER_CANDIDATE", 3)))

        def _ok(tier: str) -> bool:
            return not mention_negative.blocked(sending_account or "?", sender_id, tier)

        def _add(tier: str, iu: Any) -> None:
            if iu is not None and _ok(tier):
                out.append((tier, iu))

        if sending_account == src_account:
            ah = data.get("sender_access_hash")
            if isinstance(ah, int) and ah != 0:
                try:
                    _add("event_sender_hash", InputUser(user_id=sender_id, access_hash=ah))
                except Exception:
                    pass

        cap_entry = _recent_input_senders.get((data.get("chat_id"), data.get("message_id")))
        if cap_entry and (time.time() - float(cap_entry.get("ts", 0))) > _RECENT_INPUT_SENDERS_TTL:
            _recent_input_senders.pop((data.get("chat_id"), data.get("message_id")), None)
            cap_entry = None
        if cap_entry and cap_entry.get("account") == src_account and sending_account == src_account:
            isp = cap_entry.get("input_sender")
            iu = _input_user_from_input_peer(isp)
            if iu is not None:
                _add("captured_input_sender", iu)
            elif isinstance(isp, InputPeerUserFromMessage):
                _add(
                    "captured_input_from_message",
                    _input_user_from_message_context(isp.peer, getattr(isp, "msg_id", data.get("message_id")), sender_id),
                )

        chat_id = data.get("chat_id")
        message_id = data.get("message_id")
        if chat_id and message_id and _ok("own_view_from_message"):
            try:
                peer = await asyncio.wait_for(c.get_input_entity(int(chat_id)), timeout=1.5)
                _add("own_view_from_message", _input_user_from_message_context(peer, message_id, sender_id))
            except Exception as e:
                logger.debug(f"mention tier3 [{sending_account}]: {type(e).__name__}")

        ah4 = account_hash_store.get(sending_account, sender_id)
        if ah4 is None and self.db is not None and sending_account:
            try:
                ah4 = await asyncio.wait_for(
                    self.db.get_sender_account_hash(sending_account, sender_id), timeout=1.0
                )
            except Exception:
                ah4 = None
        if isinstance(ah4, int) and ah4 != 0:
            try:
                _add("account_hash", InputUser(user_id=sender_id, access_hash=ah4))
            except Exception:
                pass

        uname = data.get("sender_username")
        if uname and _ok("username"):
            try:
                ent = await asyncio.wait_for(
                    c.get_input_entity("@" + str(uname).lstrip("@")), timeout=1.5
                )
                iu = _input_user_from_input_peer(ent)
                if iu is not None:
                    _add("username", iu)
            except Exception as e:
                logger.debug(f"mention tier5 [{sending_account}]: {type(e).__name__}")

        return out[:max_tiers]

    async def _resolve_send_clients(self, data: Optional[Dict[str, Any]] = None) -> List[TelegramClient]:
        ref = self._bot_ref
        ordered: List[TelegramClient] = []
        sticky = getattr(ref, "alert_sender_client", None) if ref else None
        if sticky is not None and self._is_client_alive(sticky):
            ordered.append(sticky)
        if data and ref:
            src = data.get("account_name")
            if src and src in _post_capable_accounts:
                for mon in getattr(ref, "monitors", []) or []:
                    if (
                        mon.account.get("name") == src
                        and mon.client is not None
                        and self._is_client_alive(mon.client)
                    ):
                        ordered.append(mon.client)
                        break
        mc = ref.main_client if ref else None
        if mc and self._is_client_alive(mc):
            ordered.append(mc)
        if self.client and self._is_client_alive(self.client):
            ordered.append(self.client)
        if ref:
            for mon in ref.monitors:
                if mon is self:
                    continue
                if mon.client and mon.is_connected and self._is_client_alive(mon.client):
                    ordered.append(mon.client)
        seen: Set[int] = set()
        uniq: List[TelegramClient] = []
        for c in ordered:
            if id(c) not in seen:
                seen.add(id(c))
                uniq.append(c)
        return uniq

    async def _resolve_send_client(self) -> Optional[TelegramClient]:
        clients = await self._resolve_send_clients()
        return clients[0] if clients else None

    @staticmethod
    def _is_client_alive(client: TelegramClient) -> bool:
        try:
            attr = getattr(client, "is_connected", None)
            return bool(attr() if callable(attr) else attr)
        except Exception: return False

    def _capturing_client(self, data: Optional[Dict[str, Any]] = None) -> Optional[TelegramClient]:
        ref = self._bot_ref
        src = (data or {}).get("account_name")
        if ref is not None and src:
            for mon in getattr(ref, "monitors", []) or []:
                if mon.account.get("name") == src and mon.client is not None and self._is_client_alive(mon.client):
                    return mon.client
        if self._is_client_alive(self.client):
            return self.client
        return None

    async def check_target_membership(self) -> Optional[str]:
        name = self.account.get("name", "?")
        if name in _target_membership_warned:
            return None
        if not self.client or not self._is_client_alive(self.client) or not CFG.TARGET_GROUP_ID:
            return None
        result: Optional[str]
        try:
            perms = await asyncio.wait_for(
                self.client.get_permissions(CFG.TARGET_GROUP_ID, "me"), timeout=20
            )
            is_member = bool(getattr(perms, "is_member", True))
            if is_member:
                logger.info(f"✅ target-membership ok [{name}] — الحساب عضو في قناة الهدف")
                result = "ok"
            else:
                logger.warning(
                    f"⚠️ target-membership MISSING [{name}] — الحساب ليس عضواً في "
                    f"TARGET_GROUP_ID ({CFG.TARGET_GROUP_ID}): انشر تنبيهات هذا الحساب "
                    "سيفشل (ChatWriteForbidden) ولا يمكنه بناء mention للمرسلين — "
                    "أضف الحساب إلى قناة الهدف."
                )
                result = "missing"
        except asyncio.TimeoutError:
            logger.debug(f"target-membership check timeout [{name}]")
            result = "timeout"
        except FrozenMethodInvalidError:
            # v18.0.1: الحساب مجمّد — GetParticipantRequest غير متاح له، لكن قراءة
            # الحوارات تعمل: نفحص وجود قناة الهدف في قائمة الحوارات بدلاً منه
            # بدل إطلاق تحذير مخيف لا يميز بين مجمّد/فاشل فعلاً.
            result = await self._membership_via_dialogs(name)
        except Exception as e:
            logger.warning(
                f"⚠️ target-membership check failed [{name}]: {type(e).__name__}: "
                f"{str(e)[:120]} — إذا كان الحساب غير عضو في TARGET_GROUP_ID فستفشل تنبيهاته"
            )
            result = "error"
        finally:
            _target_membership_warned.add(name)
        return result

    async def _membership_via_dialogs(self, name: str) -> str:
        """v18.0.1: فحص عضوية بديل للحسابات المجمّدة — عبر قائمة الحوارات.

        الخلفية: الحساب المجمّد (frozen) يُمنع من GetParticipantRequest
        (FrozenMethodInvalidError) رغم أن الاتصال واستقبال التحديثات يعملان.
        قراءة الحوارات (iter_dialogs) وصف قرائية متاحة، ووجود قناة الهدف
        في القائمة دليل عضوية كافٍ — لأن الحاوية تظهر في الحوارات ما دام
        الحساب عضواً فيها (حتى وهي مؤرشفة).
        """
        try:
            target_id = int(str(CFG.TARGET_GROUP_ID).strip())
        except (TypeError, ValueError):
            return "unknown"
        try:
            found = False
            async for d in self.client.iter_dialogs(limit=500):
                if int(getattr(d, "id", 0) or 0) == target_id:
                    found = True
                    break
            if found:
                logger.info(
                    f"✅ target-membership ok [{name}] (frozen-safe dialogs probe) "
                    "— الحساب مجمّد لكنه عضو في قناة الهدف"
                )
                return "ok"
            logger.warning(
                f"⚠️ target-membership MISSING [{name}] (frozen) — قناة الهدف "
                f"({CFG.TARGET_GROUP_ID}) غير موجودة في حوارات الحساب المجمّد: "
                "انشر تنبيهات هذا الحساب سيفشل — أضف الحساب إلى قناة الهدف يدوياً."
            )
            return "missing"
        except Exception as e:
            logger.debug(
                f"target-membership dialogs probe failed [{name}]: "
                f"{type(e).__name__}: {str(e)[:120]} — تُعتبر العضوية غير معلومة"
            )
            return "unknown"

    async def _verify_alertbot_delivery(self, ui_client: Any, expected_norm_prefix: str) -> bool:
        if ui_client is None:
            return False
        try:
            msgs = await ui_client.get_messages(CFG.TARGET_GROUP_ID, limit=25)
        except Exception:
            return False
        now = time.time()
        try:
            for m in (msgs or []):
                if not getattr(m, "out", False):
                    continue
                raw = str(getattr(m, "message", "") or "")
                _raw_stripped = raw.lstrip()
                _signed = bool(
                    _is_current_card_header(_raw_stripped)
                    or _raw_stripped.startswith(_LEGACY_CARD_HEADER)
                )
                dt = getattr(m, "date", None)
                if dt is not None and (now - dt.timestamp()) > 300:
                    continue
                # v17.4 (القالب الأدنى): بطاقتنا بلا ترويسة نصية — المطابقة
                # بالمحتوى (out=True حصراً = رسائل البوت نفسه). بلا بادئة
                # متوقعة: البطاقات الموقّعة تاريخياً تكفي وحدها (فشل-آمن).
                if not expected_norm_prefix:
                    if _signed:
                        return True
                    continue
                visible = visible_card_text(raw)
                if expected_norm_prefix in normalize_for_fingerprint(visible):
                    return True
        except Exception:
            return False
        return False

    async def _send_alert(
        self,
        data: Dict[str, Any],
        keyword: str,
        text: str,
        msg_hash: str,
        analysis: Dict[str, Any],
        retry_count: int = 0,
    ) -> bool:
        """Send one alert; return True only on confirmed delivery.

        v14.5.2: expanded the contact_target call to pass `phone` and
        `temporary_link_url` — see the changelog at the top of the module.
        Both are populated here (the temporary link is fetched via
        exportContactToken only when no username exists anywhere), then
        handed to resolve_contact_target() which applies its own priority
        ladder. Failure-safe: any error fetching the temporary link is
        swallowed and the ladder falls through.
        """
        if not self._bot_ref:
            return False
        # ══ v15.3.0: عاقبة أخيرة — بطاقة من/عن هوية القناة الهدف لا تُرسل ══
        # دفاع عمق بعد البوابتين (event_sender_gate + _validate_event):
        # لا يصل القناة الهدف أبداً تنبيه تحمل هويتها هي (اسم القناة في
        # سطر المرسل). قبل طلب العملاء وقبل claim الـdedup بلا استهلاك.
        if _target_identity_match(data.get("chat_id")) or _target_identity_match(data.get("sender_id")):
            logger.warning("⛔ v15.3.0: تنبيه بهوية القناة الهدف أُسقط (target identity silence)")
            return False
        # ══ v15.1.0: إيقاف إرسال التنبيهات مؤقتاً (من لوحة التحكم) ══
        # الفلترة والتقاط مستمران — فقط التسليم للقناة الهدف يتوقف. الفحص
        # قبل طلب العملاء وقبل claim الـdedup حتى لا تُستهلك بصمة تنبيه
        # لن يُرسل فعلياً (لا خسارة تنبيهات بعد إعادة التفعيل لهذا الحدث).
        if _DASH.ops.alerts_paused:
            self._stats["ops_paused_alert_msgs"] = self._stats.get("ops_paused_alert_msgs", 0) + 1
            _DASH.ops.bump("paused_alert_msgs")
            return False
        try:
            _send_gate_dec = get_alert_gate().evaluate_event(data, stage="send")
            if not _send_gate_dec.allowed:
                _sm = _send_gate_dec.meta or {}
                self._stale_log_seq += 1
                if self._stale_log_seq <= 3 or self._stale_log_seq % 100 == 0:
                    logger.info(
                        f"⏳ stale alert blocked [send] | chat={data.get('chat_id')} "
                        f"msg={data.get('message_id')} | {_send_gate_dec.reason} | "
                        f"age={_sm.get('age_seconds')}s > limit={_sm.get('limit_seconds')}s "
                        f"(unified_alerts gate, dropped#{self._stale_log_seq})"
                    )
                return False
        except Exception as _send_gate_err:
            logger.debug(f"unified gate send skipped: {type(_send_gate_err).__name__}")
        _lat_mark(data, "send_start")
        account_name = data.get("account_name", self.account["name"])
        chat_id = data["chat_id"]; message_id = data["message_id"]; sender_id = data["sender_id"]
        sender_username = data.get("sender_username"); sender_first_name = data.get("sender_first_name")
        sender_last_name = data.get("sender_last_name"); sender_access_hash = data.get("sender_access_hash")

        # ══ v17.6 (المرحلة 2): حقائق الوصول قبل بناء الأزرار — فشل-آمن ══
        # يقرأ ما تعلّمه مرصد المرحلة 1 (sender_usernames/sender_route_health/
        # chat_profiles/chat_topics): سلّم المسارات الصالحة والمحظورة،
        # الأسماء النشطة، ويوزرنيم المحادثة المُحلول عند فشل الحل الحي.
        # غياب facts = السلوك القديم حرفياً — لا يؤثر على الإرسال إطلاقاً.
        # ══ v18.8.0: القراءتان متوازيتان (asyncio.gather) بدل تسلسلهما —
        # خصم صافٍ من زمن التقاط ← تنبيه بلا أي تغيير في الدلالات.
        await self._await_facts(data, sender_id=sender_id, chat_id=chat_id)
        _lat_mark(data, "facts")

        # ══ v17.7 (طلب المالك): الحل اللحظي للهوية — مرسل بلا يوزرنيم
        # يُحلّ حيًا عبر MTProto لحظة البناء ويُكتب في DB ثم تُعاد قراءة
        # facts (ضمان زر مراسلة يفتح محادثة فعلاً — t.me عند توفر أي
        # يوزرنيم، وإلا سلّم tg://user المعتاد). فشل-آمن بمهلة سقفية.
        try:
            _rr_task = self._prefetch_pop("_rr_prefetch", (data.get("chat_id"), data.get("message_id")))
            if _hp.cp_v2() and not data.get("_recovered"):
                # v19.6.0: يُستخدم الحل إن اكتمل؛ وإلا يُكمل في الخلفية
                # (يكتب الهوية في DB/الكاش للتنبيهات التالية) بلا حجب الإرسال.
                if _rr_task is None:
                    _rr_task = spawn_bg(self._v177_realtime_resolve(data), name="rr_bg")
                if _rr_task is not None and not _rr_task.done():
                    _lp.inc("v2_rr_pending_at_send")
                    _had_u = bool(data.get("sender_username"))

                    def _rr_late(_t, _d=data, _had=_had_u):
                        try:
                            if not _had and _d.get("sender_username"):
                                _lp.inc("v2_rr_late_username")
                        except Exception:
                            pass
                    _rr_task.add_done_callback(_rr_late)
            elif _rr_task is not None:
                try:
                    _rr_cap = max(0.5, float(getattr(CFG, "REALTIME_SENDER_RESOLVE_TIMEOUT_S", 1.2) or 1.2))
                except Exception:
                    _rr_cap = 1.2
                await asyncio.wait_for(asyncio.shield(_rr_task), timeout=_rr_cap + 0.5)
            else:
                await self._v177_realtime_resolve(data)
        except Exception as _rr_err:
            logger.debug(f"v177 realtime resolve wrapper skipped [{self.account['name']}]: {type(_rr_err).__name__}")
        _lat_mark(data, "resolved")
        chat_access_hash = data.get("chat_access_hash"); chat_username = data.get("chat_username")
        display_name = f"{sender_first_name or ''} {sender_last_name or ''}".strip()
        send_clients = await self._resolve_send_clients(data)
        send_client = send_clients[0] if send_clients else None
        if not send_client:
            logger.error(f"No available client to send alert [{account_name}]"); await self._inc_stat("send_errors"); return False
        dedup_fp = content_fingerprint(sender_id, text, chat_id=chat_id,
                                       media_kind=data.get("media_type"))
        if data.get("_recovered"):
            try:
                _receipt_pre = await self.db.alert_exists(msg_hash)
            except Exception:
                _receipt_pre = False
            if _receipt_pre:
                from unified_alerts.stats import get_unified_stats as _gus
                _gus().inc("recovered_dupe_skip_send")
                await self._inc_stat("duplicates")
                logger.info(
                    f"♻️ recovered event has alert receipt — skip BEFORE claim release "
                    f"[chat={chat_id} msg={message_id}] (v12.4 duplicate-proof)"
                )
                return False
        _dd = get_deduplicator()
        _fast_claim = getattr(_dd, "check_and_claim_fast", None) \
            if not data.get("_recovered") else None
        if _fast_claim is not None:
            # v19.2.0: حجز الذاكرة فوري والحجز الدائم في DB خلفي
            claimed = bool(_fast_claim(dedup_fp))
        else:
            claimed = await _dd.check_and_claim(dedup_fp)
        if not claimed and data.get("_recovered"):
            _steal_min_age = 120.0
            try:
                _steal_min_age = float(max(
                    1, int(getattr(CFG, "DEDUP_RECOVERY_STEAL_MIN_AGE_SECONDS", 120))))
            except Exception:
                pass
            _stolen = False
            try:
                _stolen = await get_deduplicator().steal_if_stale(
                    dedup_fp, min_age_seconds=_steal_min_age
                )
            except Exception as _steal_err:
                logger.debug(
                    f"dedup steal skipped [{account_name}]: {type(_steal_err).__name__}")
            if _stolen:
                claimed = await get_deduplicator().check_and_claim(dedup_fp)
                if claimed:
                    logger.warning(
                        f"♻️ recovered event took over STALE dedup claim "
                        f"[{account_name}] | msg_hash={msg_hash} | "
                        f"min_age={_steal_min_age:.0f}s "
                        f"(v13 CAS steal — previous attempt crashed pre-send)"
                    )
                else:
                    logger.info(
                        f"Recovered steal re-claim lost [{account_name}] "
                        f"(another worker owns the claim) — no duplicate"
                    )
            else:
                logger.info(
                    f"Recovered duplicate blocked on FRESH claim [{account_name}] "
                    f"| msg_hash={msg_hash} (active worker is sending — no duplicate)"
                )
        _lat_mark(data, "claimed")
        if not claimed:
            await self._inc_stat("duplicates")
            logger.info(
                f"Duplicate alert blocked [{account_name}] | msg_hash={msg_hash} | "
                f"sender={sender_id} | fp={dedup_fp[:12]} (cross-account/re-send dedup)"
            )
            return False
        # ══ v14.7.0: حارس المعدل لا يُسقط التنبيه صامتاً ══
        # سابقاً: نفاد التوكن كان يُسقط التنبيه نهائياً (فقدان إشعار).
        # الآن: انتظار محدود لتوكن متاح (wait_for_token)، وعند استنفاد
        # الميزانية يُعاد التنبيه عبر DLQ (سلّم إعادة محاولة مؤكد) بدل
        # الإسقاط الصامت — «لا تنبيه مفقود بسبب throttle داخلي».
        _rl = getattr(self._bot_ref, "rate_limiter", None)
        _rate_ok = False
        if _rl is not None:
            try:
                _rate_ok = bool(await _rl.can_proceed(account_name))
            except Exception:
                _rate_ok = False
            if not _rate_ok:
                _wait_fn = getattr(_rl, "wait_for_token", None)
                if _wait_fn is not None:
                    try:
                        # v15.4.0: سقف انتظار التوكن 35 → 90 ثانية — بميزانية
                        # 60/دقيقة يتجدد التوكن 1/ثانية، انفجار 60 تنبيهاً
                        # يُصرف خلال ~45 ثانية فلا يذهب تنبيه صالح إلى DLQ.
                        _rate_ok = bool(await _wait_fn(account_name, max_wait_s=90))
                    except Exception:
                        _rate_ok = False
        if not _rate_ok:
            await self._inc_stat("rate_limited")
            await get_deduplicator().release(dedup_fp)
            try:
                # v19.4.0 (B2): كان يُدفع `data` الخام فيعود للمسار الكامل ثم
                # يُرفض «مكرراً» (B1) — فقد صامت في الذروات. الآن حمولة
                # إعادة إرسال صريحة (نفس _retry_payload أدناه).
                _rl_payload = dict(data)
                _rl_payload["_dlq_kind"] = "alert_resend"
                _rl_payload["_dlq_keyword"] = keyword
                _rl_payload["_dlq_text"] = text
                _rl_payload["_dlq_msg_hash"] = msg_hash
                _rl_payload["_dlq_analysis"] = analysis
                _dtrace("send", "rate_limited_deferred", data)
                await self._dlq.push(
                    _rl_payload,
                    RuntimeError("rate_limit_budget_exhausted"),
                    retry_count=0,
                )
                data["_defer_ack"] = True
                logger.warning(
                    f"Rate budget exhausted [{account_name}] | msg_hash={msg_hash} "
                    f"— re-scheduled via DLQ (no silent drop)"
                )
            except Exception as _dlq_err:
                logger.warning(
                    f"Rate budget exhausted [{account_name}] | DLQ push failed: "
                    f"{type(_dlq_err).__name__} — alert re-claimable on next pipeline pass"
                )
            return False
        _sim_hit = get_similarity_gate().check_and_record(sender_id, text)
        if _sim_hit is not None:
            await self._inc_stat("similar_blocked")
            logger.info(
                f"Similar alert blocked [{account_name}] | msg_hash={msg_hash} | "
                f"sender={sender_id} | score={_sim_hit.get('score')} | "
                f"age={_sim_hit.get('age_seconds')}s | "
                f"matched={str(_sim_hit.get('matched_excerpt', ''))[:40]}"
            )
            return False
        chat_info = await self._chat_info(send_client, chat_id, message_id, chat_access_hash=chat_access_hash, chat_username=chat_username)
        if _hp.cp_v2() and not chat_info.get("title") and data.get("chat_title"):
            # v19.6.0: الكيان يُحل في الخلفية — عنوان الحدث نفسه للبطاقة
            chat_info["title"] = data.get("chat_title")
        chat_info["id"] = chat_id
        chat_info["message_id"] = message_id
        chat_info["username"] = chat_username
        _lat_mark(data, "chat_info")
        # ══ v17.5 (أ3): رابط دعوة للمصادر الخاصة — خلف ALERT_INVITE_EXPORT_ENABLED
        # (افتراضي false) — خارج المسار الساخن فعلياً: مرة لكل مصدر، النتيجة
        # على sources، والفشل سلبي 24 ساعة. لا تصدير للعامة إطلاقاً.
        try:
            _cu_probe = _mc_clean_username(chat_info.get("username") or chat_username)
            if (getattr(CFG, "ALERT_INVITE_EXPORT_ENABLED", False)
                    and not _cu_probe and str(int(chat_id or 0)).startswith("-100")):
                _invite = await self._ensure_invite_link(send_client, int(chat_id))
                if _invite:
                    chat_info["invite_link"] = _invite
                    data["invite_link"] = _invite
        except Exception as _inv_err:
            logger.debug(f"invite export skipped [{account_name}]: {type(_inv_err).__name__}")
        analysis["msg_hash"] = msg_hash
        nav_sender_username: Optional[str] = None
        try:
            _nav_coro = _nav_resolver.enrich_alert_navigation(
                monitor=self, data=data, chat_info=chat_info,
                event_chat_username=chat_username, send_client=send_client,
            )
            if _hp.cp_v2() and not data.get("_recovered"):
                # v19.6.0: القياس الحي — الإثراء الملاحي بلغ سقف 250ms في كل
                # تنبيه تقريباً (خطوة DB/شبكة لا تكتمل) فلم يصل أثره للبطاقة.
                # على المسار: يوزرنيم الحدث أو كاش الكيانات (ذاكرة)، والإثراء
                # الكامل يُكمل في الخلفية (يتعلّم للتنبيهات التالية).
                try:
                    from sender_resolver import sender_intel as _si_nav
                    nav_sender_username = (_mc_clean_username(sender_username)
                                           or _mc_clean_username(_si_nav.cached_username(sender_id)))
                except Exception:
                    nav_sender_username = None
                nav_sender_username = nav_sender_username or None
                if nav_sender_username and not data.get("sender_username"):
                    data["sender_username"] = nav_sender_username
                spawn_bg(_nav_coro, name="nav_bg")
                _lp.inc("v2_nav_bg")
            elif not data.get("_recovered"):
                # v19.2.0: سقف للإثراء الملاحي — المهلة تسقط إلى verify_navigation
                nav_sender_username = await self._await_capped(
                    _nav_coro,
                    max(0.1, float(getattr(CFG, "ALERT_NAV_TIMEOUT_S", 0.6) or 0.6)))
            else:
                nav_sender_username = await _nav_coro
        except Exception as nav_err:
            logger.debug(f"nav_resolver skipped [{account_name}]: {type(nav_err).__name__}")
            try:
                _nav_resolver.verify_navigation(chat_info, sender_username, sender_id)
            except Exception:
                pass

        # ══ v14.7.0: طبقة temporary_link حُذفت نهائياً ══
        # contacts.exportContactToken لا يقبل وسيطاً في Telethon 1.45
        # (TypeError دائماً — 77/77 فشل)، والرابط الناتج (لو نجح) يعود
        # لحساب المراقب لا للمرسل. الحذف يوفر أيضاً حتى 3 ثوانٍ من
        # الانتظار الداخلي لكل تنبيه بلا username (مهلة 3.0s كانت تُدفع
        # في المسار الحرج للإرسال).
        # ══ v17.5 (ر1.أ): سقف انتظار إثراء المرسل في مسار الإرسال ══
        # ALERT_SENDER_WAIT_MS (افتراضي 600ms) — إن غاب المرسل عن الحدث
        # ولم يُكمل الإثراء في الـpipeline، محاولة أخيرة بسقف قصير عبر
        # sender_resolver ثم البناء بما توفر (لا حجب طويل، فشل-آمن).
        # ══ v18.8.0: تُتخطى كلياً إذا كانت _v177_realtime_resolve قد جرّبت
        # الحل الحي فعلاً لهذا الحدث (_v177_resolve_attempted) — محاولة
        # شبكية واحدة مقيدة لكل تنبيه بدل اثنتين متتاليتين بلا قيمة.
        if (getattr(CFG, "ALERT_LINK_FIXES_ENABLED", False)
                and not (_hp.cp_v2() and not data.get("_recovered"))
                and not data.get("_v177_resolve_attempted")
                and int(sender_id or 0) > 0
                and not (sender_username or data.get("sender_username")
                         or data.get("sender_usernames"))
                and (data.get("sender_type") or "").lower() not in ("channel", "anonymous")):
            _sw_s = max(0.0, int(getattr(CFG, "ALERT_SENDER_WAIT_MS", 600) or 600)) / 1000.0
            if _sw_s > 0:
                try:
                    from sender_resolver import sender_intel as _si_wait
                    _sw_res = await self._await_capped(
                        _si_wait.resolve_entity(send_client, int(sender_id)), _sw_s)
                    if _sw_res is not None and getattr(_sw_res, "ok", False):
                        _sw_u = _mc_clean_username(getattr(getattr(_sw_res, "entity", None), "username", None))
                        if _sw_u and not (sender_username or data.get("sender_username")):
                            sender_username = _sw_u
                            data["sender_username"] = _sw_u
                            logger.info(
                                f"[ALERT] sender enrichment succeeded in send path "
                                f"[{account_name}] sender={sender_id} username={_sw_u} "
                                f"(wait_cap={_sw_s:.2f}s)")
                except Exception as _sw_err:
                    logger.debug(f"sender wait skipped [{account_name}]: {type(_sw_err).__name__}")
        _lat_mark(data, "nav")
        sender_target = _resolve_contact_target(
            sender_id=sender_id,
            username=nav_sender_username or sender_username or data.get("sender_username"),
            usernames=data.get("sender_usernames"),
            first_name=sender_first_name, last_name=sender_last_name,
            sender_type=data.get("sender_type") or "",
            is_bot=data.get("sender_is_bot"),
            is_deleted=data.get("sender_is_deleted"),
            phone=data.get("sender_phone"),                # v14.5.2
        )
        if not display_name:
            display_name = sender_target.display_name or "مرسل غير محدد"
        try:
            _contact_metric(
                "clickable_sender_success" if sender_target.reachable
                else "clickable_sender_failure"
            )
        except Exception:
            pass
        sender = {"id": sender_id, "display": display_name,
                  "username": nav_sender_username or sender_username,
                  "access_hash": sender_access_hash,
                  "usernames": data.get("sender_usernames")}
        _ctx: Optional[Dict[str, Any]] = None
        try:
            from message_context import collect_message_context as _collect_ctx
            _ctx = await _collect_ctx(
                data, analysis=analysis, account_name=account_name,
                overrides={"sender_username": (
                    nav_sender_username or sender_username
                    or data.get("sender_username"))},
            )
        except Exception as _ctx_err:
            logger.debug(
                f"message_context collect skipped [{account_name}]: "
                f"{type(_ctx_err).__name__}"
            )
            _ctx = None
        alert_text, buttons = self._build_alert(sender, chat_info, keyword, text, analysis,
                                                contact_target=sender_target, context=_ctx)
        _lat_mark(data, "built")
        try:
            _card = validate_and_repair_card(alert_text, buttons)
            if not _card.ok:
                logger.warning(
                    f"[ALERT] card contract failed — alert dropped honestly "
                    f"[{account_name}] | reasons={_card.reasons} (unified_alerts)"
                )
                try:
                    await self.db.mark_alert_dispatched(
                        msg_hash, status="failed", error="card_contract_failed")
                except Exception:
                    pass
                return False
            if _card.repaired_text:
                alert_text = _card.repaired_text
                logger.info(
                    f"[ALERT] card repaired [{account_name}] | "
                    f"reasons={_card.reasons} (unified_alerts)"
                )
            if _card.repaired_buttons is not None:
                buttons = _card.repaired_buttons
        except Exception as _card_err:
            logger.debug(f"card contract check skipped: {type(_card_err).__name__}")
        try:
            _log_sender_resolution(
                sender_target,
                message_id=message_id, chat_id=chat_id, sender_id=sender_id,
                resolution=("nav" if nav_sender_username
                            else ("event" if sender_username else "none")),
                clickable=sender_target.reachable,
                contact_button=sender_target.reachable,
            )
        except Exception:
            pass
        try:
            _ml = chat_info.get("msg_link"); _gl = chat_info.get("group_link")
            if _ml and _ml != "#": data["_alert_msg_link"] = _ml
            if _gl and _gl != "#": data["_alert_group_link"] = _gl
        except Exception:
            pass
        sender_type = (data.get("sender_type") or "").strip().lower()
        mention_allowed = bool(sender_id) and sender_type != "channel"
        outcome: Dict[str, Any] = {"method": None, "forward_done": False, "verify_fail_reason": None}
        _harden_url = chat_info.get("msg_link")
        if _harden_url == "#":
            _harden_url = None
        _hardened_cache: Optional[str] = None

        def _hardened_alert_text() -> str:
            nonlocal _hardened_cache
            if _hardened_cache is None:
                _hardened_cache = _nav_harden_anchor(alert_text, sender_id, _harden_url)
            return _hardened_cache

        user_media = data.get("media_object")

        def _looks_like_button_error(e: Exception) -> bool:
            try:
                name = type(e).__name__.lower()
                msg = str(e).lower()
                return any(
                    k in name or k in msg
                    for k in ("button", "reply_markup", "keyboard", "markup")
                )
            except Exception:
                return False

        def _kb_for_this_send() -> Optional[List]:
            if not buttons:
                return None
            if getattr(self, "_user_buttons_kb_rejected", False):
                return None
            return buttons

        def _note_user_buttons_dropped(why: str) -> None:
            try:
                self._user_buttons_kb_rejected = True
            except Exception:
                pass
            try:
                _contact_metric("user_buttons_dropped")
            except Exception:
                pass
            logger.warning(
                f"[ALERT] buttons=dropped (user-account tier) reason={why} — "
                "التنبيه سُلّم نصاً بروابط الترويسة؛ تيليجرام رفض لوحة الأزرار "
                "من حساب مستخدم (قيد منصة موثق) — لاحقاً سيرسل هذا الحساب بلا "
                "محاولة أزرار"
            )

        async def _send_alert_payload(
            c: TelegramClient,
            entities: Optional[Tuple[str, List[Any]]],
        ):
            if entities is not None:
                wire_text, wire_ents = entities
            else:
                wire_text, wire_ents = _hardened_alert_text(), None
            kb = _kb_for_this_send()
            if user_media is not None:
                try:
                    if wire_ents is not None:
                        return await c.send_file(CFG.TARGET_GROUP_ID, file=user_media, caption=wire_text, buttons=kb, formatting_entities=wire_ents, link_preview=False)
                    return await c.send_file(CFG.TARGET_GROUP_ID, file=user_media, caption=wire_text, buttons=kb, parse_mode="html", link_preview=False)
                except FloodWaitError:
                    raise
                except Exception as e:
                    if kb is not None and _looks_like_button_error(e):
                        _note_user_buttons_dropped(f"{type(e).__name__}: {str(e)[:80]}")
                        kb = None
                        if wire_ents is not None:
                            return await c.send_file(CFG.TARGET_GROUP_ID, file=user_media, caption=wire_text, buttons=None, formatting_entities=wire_ents, link_preview=False)
                        return await c.send_file(CFG.TARGET_GROUP_ID, file=user_media, caption=wire_text, buttons=None, parse_mode="html", link_preview=False)
                    logger.debug(f"User media send failed: {e}")
            if CFG.ATTACH_GROUP_PHOTO:
                chat_entity = chat_info.get("entity")
                if chat_entity and getattr(chat_entity, 'id', 0) != 0:
                    try:
                        result = await c.get_profile_photos(chat_entity, limit=1)
                        if result and hasattr(result, 'photos') and len(result.photos) > 0:
                            if wire_ents is not None:
                                return await c.send_file(CFG.TARGET_GROUP_ID, file=result.photos[0], caption=wire_text, buttons=kb, formatting_entities=wire_ents, link_preview=False)
                            return await c.send_file(CFG.TARGET_GROUP_ID, file=result.photos[0], caption=wire_text, buttons=kb, parse_mode="html", link_preview=False)
                    except FloodWaitError:
                        raise
                    except Exception as e:
                        logger.debug(f"Chat photo fallback send failed [{account_name}]: {e}")
            try:
                if wire_ents is not None:
                    sent_msg = await c.send_message(CFG.TARGET_GROUP_ID, wire_text, buttons=kb, formatting_entities=wire_ents, link_preview=False)
                else:
                    sent_msg = await c.send_message(CFG.TARGET_GROUP_ID, wire_text, buttons=kb, parse_mode="html", link_preview=False)
            except FloodWaitError:
                raise
            except Exception as e:
                if kb is not None and _looks_like_button_error(e):
                    _note_user_buttons_dropped(f"{type(e).__name__}: {str(e)[:80]}")
                    if wire_ents is not None:
                        return await c.send_message(CFG.TARGET_GROUP_ID, wire_text, buttons=None, formatting_entities=wire_ents, link_preview=False)
                    return await c.send_message(CFG.TARGET_GROUP_ID, wire_text, buttons=None, parse_mode="html", link_preview=False)
                raise
            if kb is not None and getattr(sent_msg, "reply_markup", None) is None:
                _note_user_buttons_dropped("silent_drop_no_reply_markup")
            return sent_msg

        def _sticky(c: TelegramClient) -> None:
            if self._bot_ref is not None:
                try:
                    self._bot_ref.alert_sender_client = c
                except Exception:
                    pass
            self._note_post_capable(c)

        alert_bot = getattr(self._bot_ref, "alert_bot", None) if self._bot_ref is not None else None

        # ══ v17.5 (حزمة ج shadow + حزمة د إيصالات) ══
        # بناء AlertSpec (منطق خالص من alert_plan) — أساس: الإيصالات
        # (spec_json على صف PLANNED) والسطر الظلّي [DELIVERY-SHADOW]
        # والسطر الموحد [DELIVERY]. صفر I/O — بناء dict فقط.
        _spec = None
        _delivery_mode = str(getattr(CFG, "ALERT_DELIVERY_V2", "off") or "off").strip().lower()
        _receipts_on = bool(getattr(CFG, "ALERT_RECEIPTS_ENABLED", False))
        if (_spec is None and (_receipts_on or _delivery_mode in ("shadow", "on"))):
            try:
                from alert_plan import AlertSpec as _AS, ChatSpec as _CS, SenderSpec as _SS
                _cu_final = _mc_clean_username(chat_username or chat_info.get("username") or "")
                _spec = _AS(
                    message_hash=msg_hash,
                    chat=_CS(
                        id=int(chat_id or 0),
                        username=_cu_final,
                        title=str(chat_info.get("title") or ""),
                        is_public=bool(_cu_final),
                        invite_link=str(chat_info.get("invite_link") or data.get("invite_link") or ""),
                        link_quality=str(chat_info.get("link_quality")
                                         or ("public" if _cu_final else "none")),
                    ),
                    sender=_SS(
                        id=int(sender_id or 0),
                        usernames=tuple(str(u) for u in (data.get("sender_usernames") or []) if str(u).strip()),
                        name=str(display_name or ""),
                        type=str(data.get("sender_type") or ""),
                        access_hash=(int(sender_access_hash) if sender_access_hash is not None else None),
                    ),
                    message_id=int(message_id or 0),
                    topic_id=int(data.get("topic_id") or 0),
                    card_html=alert_text or "",
                    card_plain=visible_card_text(alert_text or ""),
                    keyword=str(keyword or ""),
                    analysis_summary=str((analysis or {}).get("summary") or "")[:500],
                )
            except Exception as _spec_err:
                logger.debug(f"alert spec build skipped [{account_name}]: {type(_spec_err).__name__}")
                _spec = None

        def _delivery_log(state: str, transport: str, err: str = "-") -> None:
            """v17.5 (حزمة و): السطر الموحد [DELIVERY] — يحل محل buttons=n/2
            في إيصالات المسار هنا؛ حالة سلسلة التسليم كاملة بحقل واحد."""
            try:
                _lq = str(chat_info.get("link_quality")
                          or ("public" if _mc_clean_username(chat_username or chat_info.get("username"))
                              else ("member_only" if str(int(chat_id or 0)).startswith("-100") else "none")))
                _su = "username" if _mc_clean_username(sender.get("username") or "") else (
                    "tg_user" if sender_target.user_id_url else "none")
                logger.info(
                    f"[DELIVERY] hash={msg_hash} state={state} transport={transport} "
                    f"sender={_su} group={_lq} err={str(err or '-')[:60]}")
            except Exception:
                pass

        # ══ (حزمة ج shadow): ماذا كان سيفعل المحرك الجديد — بلا إرسال ══
        if _delivery_mode == "shadow" and _spec is not None:
            try:
                from alert_plan import (sender_button_candidates as _sbc,
                                        group_button_candidates as _gbc,
                                        summarize_reach as _sumr)
                _sc = _sbc(_spec, selected_url=sender_target.selected_url,
                           selected_kind=sender_target.target_type)
                _gc = _gbc(_spec)
                logger.info(
                    f"[DELIVERY-SHADOW] hash={msg_hash} "
                    f"sender_first={(_sc[0].url if _sc and _sc[0].valid else 'none')} "
                    f"reach={_sumr(_sc)} "
                    f"group_first={(_gc[0].url if _gc and _gc[0].valid else 'none')} "
                    f"link_quality={_spec.chat.link_quality} "
                    f"candidates={sum(1 for x in _sc if x.valid)}/{len(_sc)}")
            except Exception as _shadow_err:
                logger.debug(f"delivery shadow skipped: {type(_shadow_err).__name__}")

        # ══ (حزمة د): إدراج صف التنبيه قبل الإرسال بحالة PLANNED ══
        # كي يوجد صف لكل تنبيه فاشل (كان الإدراج بعد الإرسال حصراً).
        # v19.5.0: الإدراج يجري بالتوازي مع الإرسال (رحلة DB ~0.4s كانت قبل
        # الإرسال مباشرة)، ويُنتظر اكتماله فور عودة الإرسال وقبل أي تحديث
        # للصف (mark_alert_dispatched/_record_sent_alert) — نفس الترتيب الدائم.
        _planned_task = None
        if _receipts_on and _spec is not None:
            try:
                _rec_ml = chat_info.get("msg_link")
                _rec_ml = _rec_ml if _rec_ml and _rec_ml != "#" else ""
                _rec_gl = chat_info.get("group_link")
                _rec_gl = _rec_gl if _rec_gl and _rec_gl != "#" else ""
                _rec_u = _mc_clean_username(sender.get("username") or "")
                _rec_buttons_json = ""
                try:
                    _rb = _mc_build_alert_buttons(
                        sender_id=sender_id,
                        sender_username=_rec_u or None,
                        msg_link=_rec_ml or None,
                        group_link=_rec_gl or None,
                        contact_url=sender_target.selected_url or None,
                    )
                    _rec_buttons_json = json.dumps(
                        _rb, ensure_ascii=False, separators=(",", ":"))[:2000]
                except Exception:
                    pass
                _planned_task = data["_planned_task"] = asyncio.ensure_future(self.db.insert_alert_planned(
                    AlertRecord(
                        message_hash=msg_hash,
                        chat_id=int(chat_id or 0),
                        sender_id=int(sender_id or 0),
                        account_name=account_name,
                        keyword=str(keyword or ""),
                        alert_text=alert_text or "",
                        timestamp=time.time(),
                        msg_date_ts=float(data.get("msg_date_ts") or 0),  # v18.8.0
                        contact_method=(sender_target.target_type or "")[:20],
                        sender_username=_rec_u,
                        sender_display=str(display_name or "")[:255],
                        sender_contact_url=(sender_target.selected_url or "")[:500],
                        message_id=int(data.get("message_id") or 0),
                        msg_link=_rec_ml[:500],
                        group_link=_rec_gl[:500],
                        chat_username=_mc_clean_username(chat_username or chat_info.get("username") or ""),
                        topic_id=int(data.get("topic_id") or 0),
                        buttons_json=_rec_buttons_json,
                    ),
                    spec_json=_spec.to_json(),
                ))
            except Exception as _pl_err:
                logger.debug(f"planned insert skipped [{account_name}]: {type(_pl_err).__name__}")

        if alert_bot is not None and getattr(alert_bot, "enabled", False):
            _receipt_v2 = None
            try:
                if _delivery_mode == "on" and _spec is not None:
                    # ══ v17.5 (حزمة ج — ALERT_DELIVERY_V2=on): نقطة الدخول
                    # الواحدة deliver_alert — السلّم (أ) Bot API ← (ب) عميل
                    # البوت MTProto (داخليان في AlertBot.send) + ميزانيات
                    # منفصلة + إيصالات + تحقق اللوحة الفعلية. shadow/off
                    # يكملان النداء المباشر القديم حرفياً.
                    from alert_delivery import (
                        deliver_alert as _da,
                        finalize_receipt as _fr,
                        STATE_HELD_NO_BOT as _ST_HELD,
                    )
                    _receipt_v2 = await _da(
                        _spec,
                        alert_bot=alert_bot,
                        data=data,
                        analysis=analysis,
                        send_kwargs=dict(
                            msg_link=chat_info.get("msg_link"),
                            group_link=chat_info.get("group_link"),
                            chat_username=chat_username,
                            sender_username=sender.get("username"),
                            contact_target=sender_target,
                            context=_ctx,
                        ),
                        db=self.db,
                        account_name=account_name,
                    )
                    await self._await_planned(_planned_task, data)
                    if _receipt_v2.ok:
                        _ok, _method, _reason = True, "bot_delivery", ""
                    elif _receipt_v2.state == _ST_HELD:
                        # (مواصفة §5.5): الإمهال — الـoutbox يملك التسليم
                        # لاحقاً (بأزرار كاملة عند عودة البوت أو متدهوراً).
                        logger.info(
                            f"[DELIVERY] hash={msg_hash} state=HELD_NO_BOT — "
                            f"hold_ms={_receipt_v2.hold_ms} (outbox owns delivery)")
                        return True
                    else:
                        await _fr(_receipt_v2, db=self.db, message_hash=msg_hash)
                        _ok, _method, _reason = False, None, _receipt_v2.error_text
                        logger.warning(
                            f"AlertBot failed (delivery-v2 class={_receipt_v2.error_class}) "
                            f"→ user-account fallback [{account_name}]")
                        _delivery_log("RETRY", "bot_api", _receipt_v2.error_class)
                else:
                    _ok, _method, _reason = await alert_bot.send(
                        data, analysis,
                        msg_link=chat_info.get("msg_link"),
                        group_link=chat_info.get("group_link"),
                        chat_username=chat_username,
                        sender_username=sender.get("username"),
                        contact_target=sender_target,
                        context=_ctx,
                    )
                    await self._await_planned(_planned_task, data)
                    if _ok:
                        _lat_mark(data, "tg_ok")
                if _ok:
                    logger.info(
                        f"🤖 Alert delivered via AlertBot [{account_name}] | "
                        f"sender={sender_id} | contact_method={_method} | "
                        f"tier={getattr(alert_bot, 'last_tier', None)}"
                    )
                    # v14.9.3: الرد التعويضي «👤» المنفصل أُلغي — الاسم ومعه
                    # وسيلة الوصول داخل البطاقة نفسها (صيغة الصورة المرجعية)،
                    # ورسالة ردّ إضافية في القناة = تكرار رفضه المالك صراحة.
                    _delivery_log("FULL", "bot_api")
                    _bmsg_v11 = chat_info.get("msg_link")
                    _bmsg_v11 = _bmsg_v11 if _bmsg_v11 and _bmsg_v11 != "#" else None
                    _busr_v11 = sender_target.selected_url or None
                    try:
                        await self._record_sent_alert(
                            None, data, msg_hash, account_name, keyword, alert_text,
                            chat_id, sender_id, display_name, contact_method=_method,
                            button_message_url=_bmsg_v11, button_user_url=_busr_v11,
                            bot_message_id=((_receipt_v2.bot_message_id if _receipt_v2 else None)
                                            or data.get("_alert_message_id")
                                            or getattr(alert_bot, "last_alert_message_id", None)),
                            buttons_delivered=(_receipt_v2.buttons_delivered if _receipt_v2 is not None
                                               else (len(buttons) if buttons else 0)),
                            final_transport="bot_api",
                        )
                    except Exception as _bot_rec_err:
                        from unified_alerts.stats import get_unified_stats as _gus_r
                        try: _gus_r().inc("record_after_send_failed")
                        except Exception: pass
                        logger.error(
                            f"Alert WAS delivered via AlertBot but post-send recording failed "
                            f"[{account_name}] msg_hash={msg_hash}: "
                            f"{type(_bot_rec_err).__name__}: {str(_bot_rec_err)[:150]} — NOT resending (v13 RC-2)"
                        )
                    return True
                if _receipt_v2 is None:
                    # (shadow/off فقط): سياسة النتيجة المجهولة القائمة —
                    # في on التصنيف والسياسات تمت داخل deliver_alert.
                    try:
                        await self.db.mark_alert_dispatched(
                            msg_hash, status="failed", error=str(_reason or "")[:300])
                    except Exception:
                        pass
                _unk_reason = str(_reason or "")
                _ui = getattr(self._bot_ref, "alert_ui_client", None) if self._bot_ref is not None else None
                _policy = unknown_send_result_policy(_unk_reason, _ui is not None) if _receipt_v2 is None else "resend"
                if _policy == "verify":
                    _expected = normalize_for_fingerprint(
                        visible_card_text(alert_text or ""))[:48]
                    _verified = False
                    try:
                        _verified = await self._verify_alertbot_delivery(_ui, _expected)
                    except Exception as _ver_err:
                        logger.debug(f"alert delivery verify error [{account_name}]: {type(_ver_err).__name__}")
                    if _verified:
                        logger.info(
                            f"AlertBot {_unk_reason.split(':')[0]} but delivery VERIFIED via AlertUI "
                            f"[{account_name}] — no fallback resend (duplicate prevented)"
                        )
                        try:
                            await self.db.mark_alert_dispatched(
                                msg_hash, status="delivered", error="verified_after_unknown")
                        except Exception:
                            pass
                        _delivery_log("FULL", "bot_api", "verified_after_unknown")
                        try:
                            await self._record_sent_alert(
                                None, data, msg_hash, account_name, keyword, alert_text,
                                chat_id, sender_id, display_name,
                                contact_method="bot_verified",
                                bot_message_id=data.get("_alert_message_id"),
                                buttons_delivered=(len(buttons) if buttons else 0),
                                final_transport="bot_api",
                            )
                        except Exception as _ver_rec_err:
                            from unified_alerts.stats import get_unified_stats as _gus_r
                            try: _gus_r().inc("record_after_send_failed")
                            except Exception: pass
                            logger.error(
                                f"Alert VERIFIED-delivered but post-send recording failed "
                                f"[{account_name}] msg_hash={msg_hash}: "
                                f"{type(_ver_rec_err).__name__}: {str(_ver_rec_err)[:150]} — NOT resending (v13 RC-2)"
                            )
                        return True
                    logger.info(
                        f"AlertBot {_unk_reason.split(':')[0]} and NOT found in target "
                        f"[{account_name}] — confirmed failure → user-account fallback"
                    )
                elif _policy == "stop":
                    logger.warning(
                        f"AlertBot timeout with no AlertUI verifier [{account_name}] — "
                        f"NOT resending (unknown result; blind-resend forbidden)"
                    )
                    try:
                        await self.db.mark_alert_dispatched(
                            msg_hash, status="unknown", error="timeout_no_verifier")
                    except Exception:
                        pass
                    return False
                logger.warning(
                    f"AlertBot failed → user-account fallback [{account_name}] "
                    f"(msg_hash={msg_hash}): {_reason}"
                )
                _delivery_log("RETRY", "bot_api", _reason)
            except Exception as _ab_err:
                try:
                    await self.db.mark_alert_dispatched(
                        msg_hash, status="failed",
                        error=f"{type(_ab_err).__name__}: {str(_ab_err)[:250]}")
                except Exception:
                    pass
                logger.warning(
                    f"AlertBot error → user-account fallback [{account_name}]: "
                    f"{type(_ab_err).__name__}: {str(_ab_err)[:150]}"
                )

        async def do_send():
            await self._await_planned(_planned_task, data)
            last_exc: Optional[Exception] = None
            if sender.get("username"):
                for idx, c in enumerate(send_clients):
                    try:
                        sent_msg = await _send_alert_payload(c, None)
                        _sticky(c)
                        outcome["method"] = "username"
                        if idx > 0:
                            logger.info(
                                f"✅ Alert send succeeded with candidate #{idx + 1} "
                                f"[{account_name}] after rotation (sticky sender updated)"
                            )
                        return sent_msg
                    except (FloodWaitError, CircuitBreakerOpen):
                        raise
                    except Exception as e:
                        last_exc = e
                        logger.warning(
                            f"Send candidate #{idx + 1} failed [{account_name}]: "
                            f"{type(e).__name__}: {str(e)[:120]} — trying next client"
                        )
                raise last_exc if last_exc else RuntimeError("no send candidate succeeded")
            escalate_msg: Any = None
            if mention_allowed and CFG.SENDER_MENTION_FIX_ENABLED:
                escalate = False
                for idx, c in enumerate(send_clients):
                    if escalate:
                        break
                    try:
                        try:
                            mention_users = await self._resolve_mention_input_users(c, data)
                        except Exception as mu_err:
                            logger.debug(f"mention plan error [{account_name}]: {type(mu_err).__name__}")
                            mention_users = []
                        for tier_name, input_user in mention_users:
                            built = _build_mention_entities(alert_text, sender_id, input_user)
                            if built is None:
                                continue
                            try:
                                sent_msg = await _send_alert_payload(c, built)
                            except _MENTION_INVALID_ERRORS as mie:
                                mention_negative.mark(
                                    self._account_name_for_client(c) or "?", sender_id, tier_name
                                )
                                logger.info(
                                    f"mention tier '{tier_name}' invalid for [{account_name}] "
                                    f"sender={sender_id}: {type(mie).__name__} — next tier"
                                )
                                continue
                            if tier_name == "username" and getattr(input_user, "access_hash", None):
                                account_hash_store.record(
                                    self._account_name_for_client(c) or "", sender_id,
                                    int(getattr(input_user, "access_hash")),
                                )
                                # v14.9.0 (F-17): spawn_bg بدل create_task عارٍ —
                                # Python لا يضمن بقاء Task بدون مرجع (GC قد يجمعها
                                # قبل اكتمالها)، وspawn_bg يضيف done_callback يسترجع
                                # الاستثناء ويوّثقه بدل تحذير asyncio الصامت.
                                spawn_bg(
                                    self._persist_account_hash(
                                        sender_id, int(getattr(input_user, "access_hash"))
                                    ),
                                    name=f"persist_account_hash_{sender_id}",
                                )
                            verified, why = _verify_mention_entity(sent_msg, sender_id)
                            _sticky(c)
                            if verified:
                                outcome["method"] = "mention"
                                logger.info(
                                    f"🔗 real mention entity VERIFIED [{account_name}] "
                                    f"via tier={tier_name} (sender={sender_id}) — visual format unchanged"
                                )
                                return sent_msg
                            outcome["verify_fail_reason"] = f"{tier_name}:{why}"
                            outcome["method"] = "link"
                            escalate_msg = sent_msg
                            escalate = True
                            logger.warning(
                                f"⚠️ mention entity NOT verified after send [{account_name}] "
                                f"tier={tier_name} sender={sender_id}: {why} — "
                                "بطاقة واحدة فقط (v14.9.3: لا forward supplement)"
                            )
                            break
                    except (FloodWaitError, CircuitBreakerOpen):
                        raise
                    except Exception as e:
                        last_exc = e
                        logger.warning(
                            f"Send candidate #{idx + 1} failed [{account_name}]: "
                            f"{type(e).__name__}: {str(e)[:120]} — trying next client"
                        )
                # v14.9.3: لا إعادة تحويل — البطاقة المرسلة هي الوحيدة التي
                # تصل القناة الهدف (mention غير موثّق يعالجه الإصلاح الذاتي
                # في alert_ui بلا رسائل إضافية). بلا إرسال mention إطلاقاً
                # نكمل مسار الإرسال HTML الطبيعي كما كان.
                if escalate_msg is not None:
                    return escalate_msg
            sent_msg: Any = None
            sent_via: Optional[TelegramClient] = None
            html_exc: Optional[Exception] = None
            for idx, c in enumerate(send_clients):
                try:
                    sent_msg = await _send_alert_payload(c, None)
                    sent_via = c
                    _sticky(c)
                    if outcome["method"] is None:
                        outcome["method"] = "link"
                    break
                except (FloodWaitError, CircuitBreakerOpen):
                    raise
                except Exception as e:
                    html_exc = e
                    last_exc = e
                    logger.warning(
                        f"Send candidate #{idx + 1} failed [{account_name}]: "
                        f"{type(e).__name__}: {str(e)[:120]} — trying next client"
                    )
            if sent_msg is None:
                raise html_exc if html_exc else RuntimeError("no send candidate succeeded")
            # v14.9.3: لا forward supplement — رسالة واحدة لكل تنبيه (طلب
            # المالك: «دون تكرار او اعاده تحويل او اعاده توجيه»).
            if idx > 0:
                logger.info(
                    f"✅ Alert send succeeded with candidate #{idx + 1} "
                    f"[{account_name}] after rotation (sticky sender updated)"
                )
            return sent_msg

        def _retry_payload() -> Dict[str, Any]:
            payload = dict(data); payload.pop("_planned_task", None)
            payload["_dlq_kind"] = "alert_resend"
            payload["_dlq_keyword"] = keyword
            payload["_dlq_text"] = text
            payload["_dlq_msg_hash"] = msg_hash
            payload["_dlq_analysis"] = analysis
            return payload

        async def _push_alert_to_dlq(exc: Exception) -> None:
            try:
                await get_deduplicator().release(dedup_fp)
            except Exception as rel_err:
                logger.debug(f"dedup release on DLQ push failed [{account_name}]: {rel_err}")
            try:
                await self._dlq.push(_retry_payload(), exc, retry_count=retry_count)
                # v19.4.0: الصف المصدر يبقى in_flight حتى تنجح إعادة الإرسال
                data["_defer_ack"] = True
            except Exception as push_err:
                logger.error(f"DLQ push failed [{account_name}]: {push_err}")
            _dtrace("send", "send_failed_retry", data, error=type(exc).__name__)
            await self._inc_stat("send_errors")

        try:
            sent_msg = await self._send_cb.call(do_send)
        except (FloodWaitError, CircuitBreakerOpen) as e:
            logger.warning(
                f"Alert send throttled [{account_name}] msg_hash={msg_hash}: {type(e).__name__}: {e}"
            )
            await _push_alert_to_dlq(e)
            raise
        except Exception as e:
            logger.error(f"Send alert error [{account_name}]: {e} - trying fallback")
            fallback_sent_msg = None
            fb_client = None
            if self._bot_ref is not None and self._is_client_alive(getattr(self._bot_ref, "alert_sender_client", None)):
                fb_client = self._bot_ref.alert_sender_client
            elif send_clients:
                fb_client = send_clients[0]
            try:
                if fb_client is None:
                    raise RuntimeError("لا يوجد عميل متاح للإرسال الاحتياطي")
                try:
                    fallback_sent_msg = await fb_client.send_message(CFG.TARGET_GROUP_ID, _hardened_alert_text(), buttons=_kb_for_this_send(), parse_mode="html", link_preview=False)
                except Exception as _fb_html_err:
                    logger.debug(f"Fallback html send failed [{account_name}]: {type(_fb_html_err).__name__} — plain-text fallback")
                    fallback_sent_msg = await fb_client.send_message(CFG.TARGET_GROUP_ID, alert_text, buttons=_kb_for_this_send(), parse_mode=None, link_preview=False)
                if outcome.get("method") is None:
                    outcome["method"] = "link"
            except Exception as fe:
                logger.error(f"Fallback failed [{account_name}]: {fe}")
                admin_id = getattr(CFG, "ADMIN_CHAT_ID", None)
                admin_client = fb_client
                if admin_id and admin_client is not None:
                    try:
                        admin_text = (
                            "⚠️ <b>تنبيه — تعذّر النشر في القناة الهدف</b>\n"
                            "(فشل الإرسال من كل الحسابات — راجع صلاحيات القناة)\n"
                            "─────────────────\n"
                            f"{alert_text}"
                        )
                        await admin_client.send_message(int(admin_id), admin_text, parse_mode=None, link_preview=False)
                        logger.warning(
                            f"✉️ Alert delivered to ADMIN DM instead [{account_name}] "
                            "(all target-channel candidates failed)"
                        )
                        await self._inc_stat("send_errors")
                        return True
                    except Exception as ae:
                        logger.error(f"Admin DM fallback failed [{account_name}]: {ae}")
                await _push_alert_to_dlq(fe)
                return False
            try:
                await self._record_sent_alert(
                    fallback_sent_msg, data, msg_hash, account_name, keyword, alert_text,
                    chat_id, sender_id, display_name,
                    contact_method=(outcome.get("method") or "link"),
                    bot_message_id=getattr(fallback_sent_msg, "id", None),
                    buttons_delivered=0,  # حسابات المستخدمين لا ترسل أزرار inline (قيد منصة)
                    final_transport="user_account",
                )
            except Exception as _fb_rec_err:
                from unified_alerts.stats import get_unified_stats as _gus_r
                try: _gus_r().inc("record_after_send_failed")
                except Exception: pass
                logger.error(
                    f"Alert WAS delivered via fallback but post-send recording failed "
                    f"[{account_name}] msg_hash={msg_hash}: "
                    f"{type(_fb_rec_err).__name__}: {str(_fb_rec_err)[:150]} — NOT resending (v13 RC-2)"
                )
            _delivery_log("FULL", "user_account")
            return True
        _delivery_log("FULL", "user_account")
        try:
            await self._record_sent_alert(
                sent_msg, data, msg_hash, account_name, keyword, alert_text, chat_id, sender_id, display_name,
                contact_method=(outcome.get("method") or "link"),
                bot_message_id=getattr(sent_msg, "id", None),
                buttons_delivered=0,  # حسابات المستخدمين لا ترسل أزرار inline (قيد منصة)
                final_transport="user_account",
            )
        except Exception as _rec_err:
            from unified_alerts.stats import get_unified_stats as _gus_r
            try: _gus_r().inc("record_after_send_failed")
            except Exception: pass
            logger.error(
                f"Alert WAS delivered but post-send recording failed "
                f"[{account_name}] msg_hash={msg_hash}: "
                f"{type(_rec_err).__name__}: {str(_rec_err)[:150]} — NOT resending (v13 RC-2)"
            )
        return True

    def _schedule_reply_fix(
        self,
        *,
        data: Dict[str, Any],
        sender: Dict[str, Any],
        account_name: str,
        target_chat_id: int,
        alert_msg_id: Optional[int],
    ) -> None:
        fixer = _get_reply_fixer()
        sender_type = str(data.get("sender_type") or "").strip().lower()
        if sender_type not in ("", "user", "bot"):
            _contact_metric("reply_fix_skipped")
            logger.debug(f"[ALERT] reply_fix=SKIP reason=sender_kind:{sender_type}")
            return
        if sender.get("username"):
            _contact_metric("reply_fix_skipped")
            logger.debug("[ALERT] reply_fix=SKIP reason=username_present")
            return
        sender_id = int(sender.get("id") or 0)
        access_hash = sender.get("access_hash")
        if sender_id <= 0:
            _contact_metric("reply_fix_skipped")
            logger.debug("[ALERT] reply_fix=SKIP reason=no_id_or_hash")
            return
        if not target_chat_id:
            _contact_metric("reply_fix_skipped")
            logger.debug("[ALERT] reply_fix=SKIP reason=no_target")
            return
        client = self.client
        if client is None:
            _contact_metric("reply_fix_skipped")
            logger.debug("[ALERT] reply_fix=SKIP reason=no_client")
            return

        async def _run() -> None:
            try:
                ladder: List[Tuple[str, Any]] = []
                try:
                    ladder = await self._resolve_mention_input_users(client, data)
                except Exception as _ladder_err:
                    logger.debug(
                        f"reply_fix ladder resolve failed: "
                        f"{type(_ladder_err).__name__}"
                    )
                    ladder = []
                _sending_account = ""
                try:
                    _sending_account = self._account_name_for_client(client) or ""
                except Exception:
                    _sending_account = ""

                def _on_tier_fail(tier: str, err_name: str) -> None:
                    try:
                        mention_negative.mark(_sending_account or "?", sender_id, tier)
                    except Exception:
                        pass
                    logger.debug(
                        f"[ALERT] reply_fix tier_fail tier={tier} err={err_name}"
                    )

                await fixer.run(
                    client,
                    chat_id=int(target_chat_id),
                    reply_to_msg_id=alert_msg_id,
                    user_id=sender_id,
                    access_hash=access_hash,
                    owner_account=account_name,
                    ladder=ladder or None,
                    on_tier_fail=_on_tier_fail,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"reply_fix task error: {type(e).__name__}: {str(e)[:100]}")

        task = asyncio.create_task(_run())

        def _swallow(t: asyncio.Task) -> None:
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.debug(f"reply_fix task crashed: {type(exc).__name__}")

        task.add_done_callback(_swallow)

    @staticmethod
    async def _await_capped(coro: Any, timeout: float) -> Any:
        """v19.5.0: انتظار بسقف حقيقي — عند التجاوز يُرفع TimeoutError فوراً
        وتكمل المهمة خلفياً (asyncio.wait_for كان ينتظر اكتمال الإلغاء، أي
        نهاية استعلام DB الجاري، فيتجاوز السقف 0.25s إلى ~0.9s حياً)."""
        task = asyncio.ensure_future(coro)
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except asyncio.TimeoutError:
            def _swallow(t: "asyncio.Future") -> None:
                try:
                    t.exception()
                except BaseException:
                    pass
            task.add_done_callback(_swallow)
            raise

    @staticmethod
    async def _await_planned(task: Any, data: Optional[Dict[str, Any]] = None) -> None:
        """v19.5.0: انتظار إدراج صف PLANNED (إن وُجد) — idempotent وفشل-آمن.
        يُزال المرجع من data (كائن Task لا يُسلسل في DLQ/الطابور)."""
        if isinstance(data, dict):
            data.pop("_planned_task", None)
        if task is None:
            return
        try:
            await asyncio.shield(task)
        except Exception as e:
            logger.debug(f"planned insert skipped: {type(e).__name__}")

    async def _record_sent_alert(
        self,
        sent_msg: Any,
        data: Dict[str, Any],
        msg_hash: str,
        account_name: str,
        keyword: Any,
        alert_text: str,
        chat_id: int,
        sender_id: int,
        display_name: str,
        contact_method: str = "",
        button_message_url: Optional[str] = None,
        button_user_url: Optional[str] = None,
        alert_status: str = "sent",
        notification_error: Optional[str] = None,
        bot_message_id: Optional[int] = None,
        buttons_delivered: Optional[int] = None,
        final_transport: str = "bot_api",
    ) -> None:
        if _capture.enabled:
            _capture.mark_alerted(data.get("chat_id"), data.get("message_id"))
        try:
            _alerted_messages[(data.get("chat_id"), data.get("message_id"))] = True
        except Exception:
            pass
        try:
            alert_latency.record(data.get("receive_lag_ms"), data.get("msg_date_ts"))
            _lat_mark(data, "wire_sent")
            _row = stage_latency.record(data)
            if _row:
                logger.info(f"⏱️ [LATENCY] {_row}")
        except Exception:
            pass
        # v19.2.0: موضع بطاقة الأعضاء في الذاكرة — تصنيف المشرف يعدّلها فوراً
        try:
            _rm = getattr(self.db, "remember_member_card", None)
            if _rm is not None and bot_message_id:
                _rm(msg_hash, bot_message_id, sender_id, display_name)
        except Exception:
            pass
        if sent_msg is not None and self._bot_ref is not None:
            try:
                note = getattr(self._bot_ref, "_note_alert_message", None)
                if note is not None:
                    note(getattr(sent_msg, "id", None), msg_hash)
            except Exception:
                pass
        safe_keyword = keyword
        if isinstance(safe_keyword, (tuple, list)): safe_keyword = safe_keyword[0] if safe_keyword else ""
        if not isinstance(safe_keyword, str): safe_keyword = str(safe_keyword) if safe_keyword is not None else ""
        # ══ v17.3 (طلب المالك): كل تنبيه يُحفظ بكل بياناته في قاعدة البيانات
        # — الأزرار تُبنى لاحقاً دائماً من صف التنبيه المحفوظ (يوزرنيم، اسم
        # المرسل، رابط المراسلة، رابط الرسالة، رابط القروب، المعرفات) — لا
        # إعادة اشتقاق من نص معروض ولا من لقطة أخيرة.
        _rec_username = ""
        try:
            _rec_username = _mc_clean_username(data.get("sender_username"))
            if not _rec_username:
                for _ru in (data.get("sender_usernames") or []):
                    _raw_u = _ru if isinstance(_ru, str) else getattr(_ru, "username", None)
                    _cu = _mc_clean_username(_raw_u)
                    if _cu:
                        _rec_username = _cu
                        break
        except Exception:
            _rec_username = ""
        try:
            _rec_mid = int(data.get("message_id") or 0)
        except Exception:
            _rec_mid = 0
        try:
            _rec_topic = int(data.get("topic_id") or 0)
        except Exception:
            _rec_topic = 0
        _rec_chat_username = ""
        try:
            _rec_chat_username = _mc_clean_username(
                data.get("chat_username") if data.get("chat_username") is not None
                else data.get("username")
            )
        except Exception:
            _rec_chat_username = ""
        _rec_msg_link = str(button_message_url or "").strip()
        if _rec_msg_link == "#":
            _rec_msg_link = ""
        _rec_contact_url = str(button_user_url or "").strip()
        if _rec_contact_url == "#":
            _rec_contact_url = ""
        _rec_group_link = ""
        try:
            _rec_group_link = _mc_build_group_root_url(
                data, data.get("chat_id"), data.get("invite_link")
            ) or ""
        except Exception:
            _rec_group_link = ""
        _rec_buttons_json = ""
        try:
            _rec_buttons = _mc_build_alert_buttons(
                sender_id=sender_id,
                sender_username=_rec_username or None,
                msg_link=_rec_msg_link or None,
                group_link=_rec_group_link or None,
                contact_url=_rec_contact_url or None,
            )
            _rec_buttons_json = json.dumps(
                _rec_buttons, ensure_ascii=False, separators=(",", ":")
            )[:2000]
        except Exception:
            _rec_buttons_json = ""
        try:
            await self.db.add_alert_immediate(AlertRecord(message_hash=msg_hash, chat_id=chat_id, sender_id=sender_id,
                account_name=account_name, keyword=safe_keyword, alert_text=alert_text, timestamp=time.time(),
                msg_date_ts=float(data.get("msg_date_ts") or 0),  # v18.8.0 زمن وصول Telegram الحقيقي
                contact_method=(contact_method or "")[:20],
                sender_username=_rec_username,
                sender_display=str(display_name or "")[:255],
                sender_contact_url=_rec_contact_url[:500],
                message_id=_rec_mid,
                msg_link=_rec_msg_link[:500],
                group_link=_rec_group_link[:500],
                chat_username=_rec_chat_username,
                topic_id=_rec_topic,
                buttons_json=_rec_buttons_json),
                bot_message_id=(int(bot_message_id) if bot_message_id else None),
                buttons_delivered=(int(buttons_delivered) if buttons_delivered is not None else None),
                final_transport=final_transport,
            )
        except Exception as _air_err:
            logger.debug(f"immediate receipt failed [{account_name}]: {type(_air_err).__name__}")
        try:
            _target_v11 = str(getattr(CFG, "TARGET_GROUP_ID", "") or "") or None
            await self.db.mark_alert_dispatched(
                msg_hash, status=alert_status, alerted_to=_target_v11,
                error=notification_error, attempts=1,
                button_message_url=button_message_url,
                button_user_url=button_user_url,
            )
        except Exception as _md_err:
            logger.debug(f"mark_alert_dispatched failed [{account_name}]: {type(_md_err).__name__}")
        try:
            self.db._invalidate_can_send_alert(sender_id)  # noqa: SLF001
        except Exception:
            pass
        logger.info(
            f"Alert sent by {account_name} | kw={keyword!r} | sender={display_name} | "
            f"contact_method={contact_method or 'link'}"
        )

    async def disconnect(self):
        async with self._connect_lock:
            self.is_connected = False
            # v19.4.0: حفظ أخير لحالة التحديثات والمؤشرات قبل الإغلاق
            if self._state_task is not None:
                self._state_task.cancel()
                try: await self._state_task
                except (asyncio.CancelledError, Exception): pass
                self._state_task = None
            try:
                await self._flush_state(force=True)
            except Exception as _fs_err:
                logger.debug(f"final state flush failed [{self.account['name']}]: {type(_fs_err).__name__}")
            if self.client and self._edited_handler_func is not None:
                try: self.client.remove_event_handler(self._edited_handler_func)
                except Exception: pass
                self._edited_handler_func = None
            await self._reconnect.stop(); await self._dlq.stop()
            if self._session_rotate_task:
                self._session_rotate_task.cancel()
                try: await self._session_rotate_task
                except asyncio.CancelledError: pass
            async with self._media_task_lock:
                media_tasks = list(self._media_tasks)
            for t in media_tasks:
                if not t.done(): t.cancel()
            for t in media_tasks:
                try: await t
                except asyncio.CancelledError: pass
                except Exception as e:
                    logger.error(f"Media task error during shutdown [{self.account['name']}]: {e}")
            async with self._media_task_lock:
                self._media_tasks.clear()
            self._entity_cache.clear(); self._entity_negative_cache.clear(); self._processed_hashes.clear(); self._processing_times.clear()
            if self.client:
                if self._handler_func:
                    try: self.client.remove_event_handler(self._handler_func)
                    except Exception as e: logger.debug(f"remove_event_handler during disconnect failed [{self.account['name']}]: {e}")
                self._handler_func = None
                if self._deleted_handler_func:
                    try: self.client.remove_event_handler(self._deleted_handler_func)
                    except Exception as e: logger.debug(f"remove deleted-handler during disconnect failed [{self.account['name']}]: {e}")
                self._deleted_handler_func = None
                if CFG.SECURE_SESSIONS:
                    try:
                        session_path = f"{self.account['session']}.session"
                        secure_path = f"{self.account['session']}.session.enc"
                        if os.path.exists(session_path):
                            from config import SecretManager
                            SecretManager.encrypt_session(session_path, secure_path); os.remove(session_path)
                    except Exception as e: logger.error(f"Session encrypt error: {e}")
                try: await self.client.disconnect()
                except Exception as e: logger.debug(f"disconnect failed [{self.account['name']}]: {e}")
            self.client = None
            logger.info(f"Disconnected {self.account['name']}")

    async def get_stats(self) -> Dict[str, Any]:
        async with self._stats_lock:
            stats = dict(self._stats)
        return {
            "name": self.account["name"], "phone": self.account["phone"], "connected": self.is_connected,
            "priority": self.account.get("priority", 0), "send_cb_state": self._send_cb.state,
            "send_cb_failures": self._send_cb.failures, "entity_cb_state": self._entity_cb.state,
            "entity_cb_failures": self._entity_cb.failures, "connect_attempts": self._connect_attempts,
            "last_error": self._last_connect_error, "messages_processed": stats.get("messages_processed", 0),
            "alerts_sent": stats.get("alerts_sent", 0), "errors": stats.get("errors", 0),
            "duplicates": stats.get("duplicates", 0), "rate_limited": stats.get("rate_limited", 0),
            "echo_skipped": stats.get("echo_skipped", 0),
            "send_errors": stats.get("send_errors", 0), "queue_processed": stats.get("queue_processed", 0),
            "media_processed": stats.get("media_processed", 0), "avg_processing_time_ms": round(stats.get("avg_processing_time_ms", 0), 2),
            "last_alert_time": stats.get("last_alert_time", 0), "dlq_stats": await self._dlq.get_stats(),
            "cache_size": len(self._entity_cache), "processed_hashes_size": len(self._processed_hashes),
            "accepted": stats.get("accepted", 0), "reviewed": stats.get("reviewed", 0), "ignored": stats.get("ignored", 0),
            "avg_confidence": round(stats.get("avg_confidence", 0.0), 2), "decisions_count": stats.get("decisions_count", 0),
        }


class HealthStatus:
    def __init__(self, is_healthy: bool, checks: Dict[str, Any], details: Optional[Dict[str, Any]] = None):
        self.is_healthy = is_healthy; self.checks = checks; self.details = details or {}; self.timestamp = time.monotonic()


class HealthMonitor:
    def __init__(self, bot_ref: Any = None): self._bot = bot_ref; self._consecutive_fail = 0
    @staticmethod
    async def client_ok(client: Any) -> bool:
        if client is None: return False
        try:
            attr = getattr(client, "is_connected", None)
            return bool(attr() if callable(attr) else attr)
        except Exception: return False
    async def check(self) -> HealthStatus:
        checks = {}; details = {}
        if self._bot:
            try:
                if self._bot.db.is_connected:
                    await self._bot.db._ping(); checks["database"] = "ok"
                else: checks["database"] = "disconnected"
                up = sum(1 for m in self._bot.monitors if m.is_connected); total = len(self._bot.monitors)
                checks["monitors_up"] = up; checks["monitors_total"] = total
                monitors_stats = []
                for m in self._bot.monitors:
                    s = await m.get_stats(); monitors_stats.append({"name": s.get("name"), "connected": s.get("connected"),
                        "messages_processed": s.get("messages_processed", 0), "alerts_sent": s.get("alerts_sent", 0),
                        "errors": s.get("errors", 0), "avg_time": s.get("avg_processing_time_ms", 0), "last_error": s.get("last_error"),
                        "accepted": s.get("accepted", 0), "reviewed": s.get("reviewed", 0), "ignored": s.get("ignored", 0), "avg_confidence": s.get("avg_confidence", 0)})
                details["monitors"] = monitors_stats
                checks["monitors_ok"] = up >= max(1, total * CFG.HEALTH_MIN_MONITORS_RATIO)
                main_ok = await self.client_ok(self._bot.main_client); checks["main_client"] = "up" if main_ok else "down"
                qsize = await self._bot.db.queue_size(); checks["queue_size"] = qsize; checks["queue_ok"] = qsize < CFG.MESSAGE_QUEUE_SIZE
                filter_tele = await self._bot.filter.get_telemetry(); checks["filter_processed"] = filter_tele.get("processed", 0)
                checks["filter_valid"] = filter_tele.get("valid", 0); checks["filter_accepted"] = filter_tele.get("accepted", 0); checks["filter_review"] = filter_tele.get("review", 0)
            except Exception as e: checks["database"] = f"error: {e}"
        is_healthy = checks.get("database") == "ok" and checks.get("monitors_ok", False) and checks.get("main_client") == "up"
        self._consecutive_fail = 0 if is_healthy else self._consecutive_fail + 1
        details["consecutive_unhealthy"] = self._consecutive_fail
        return HealthStatus(is_healthy=is_healthy, checks=checks, details=details)