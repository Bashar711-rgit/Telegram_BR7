"""message_context.py — v14.5.1: طبقة توحيد جمع معلومات المرسل/المحادثة/الرسالة.

المهمة الهندسية §3: طبقة مركزية واحدة تجمع البيانات مرة واحدة ثم تمررها
إلى بناء التنبيه والأزرار — بدل أن تعيد كل دالة الاستخراج المستقل.

v14.5.1 — correction pass:
  * _USERNAME_RE aligned to {4,31} (5-32 chars) matching nav_resolver
    v14.5.1 and sender_resolver v14.5.1. The previous {3,31} accepted
    4-char shapes; when nav_resolver import fails and this fallback kicks
    in, the two validators disagreed on short usernames.
  * sender["is_bot"] now uses a proper truthy-coercion helper. The old
    `bool(_bot)` turned the string "false" into True (rare but real when
    event data passes through a serialization layer that yields strings).
    Mirrors contact_target._is_truthy's shape.
  * _TG_USER_BLOCKED eviction now drops by OLDEST TIMESTAMP (not by
    insertion order). Re-marked sids (refreshed) stayed at the front of
    the dict and were evicted first — a minor cache-ineffectiveness under
    sustained load. Fixed with a single min() over the map (only runs
    when the cap is hit, which is rare).
  * _COLLECTOR_VERSION = "14.5.1" (was "1.0.0"; docstring said v11.7.1 —
    three numbers coexisted).
  * build_contact_action: unused `ContactTarget as _CT` import removed.

التصميم (حاكم):
  * غلاف رقيق فوق الوحدات القائمة حصراً (_event_to_dict data /
    sender_resolver / contact_target / nav_resolver / alert_bot.
    build_message_link) — لا منطق موازٍ ولا إعادة كتابة.
  * أربع حالات صريحة لكل حقل: قيمة مؤكدة | UNAVAILABLE (تعذر الجلب)
    | NOT_APPLICABLE (لا ينطبق) | مفقود مسجل في missing[].
  * user_id=0 وuser_id=None ليسا هوية (قاعدة الدقة رقم 1) — لا هوية
    افتراضية ولا خلط user_id/chat_id/message_id.
  * بلا شبكة لكل حقل: بيانات الحدث والكاش فقط؛ الطلب الوحيد المسموح
    (get_sender للحدث الحي) بمهلة قصيرة محصورة 1.5s.
  * لا هواتف ولا عناوين IP ولا بيانات جلسات — أبداً.
  * الجامع لا يرفع استثناءً أبداً: فشل أي مصدر يعزل نفسه ويبقَى بقية
    البيانات — نقص معلومة لا يُسقط تنبيهاً (§9).

الواجهة العامة:
  collect_message_context(event, *, analysis=None, account_name="",
                          overrides=None) -> dict
  UNAVAILABLE / NOT_APPLICABLE               ثوابت تمثيل الحالات
  is_tg_user_blocked(sid) / mark_tg_user_blocked(sid) / reset_tg_user_blocked()
      ذاكرة سلبية لرفض tg://user (BUTTON_USER_INVALID) — TTL 6 ساعات.
  build_sender_link(ctx) / build_message_link_result(ctx) /
  build_contact_action(ctx)                  دوال اختيار الوجهة (§4)
  context_from_contact_target(target)        توافق مع مسار ContactTarget
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Dict, List, Optional

# v14.8.0 (F-27): regex اسم المستخدم الموحّد — الثابت الوحيد في task_util؛
# كان النمط مكرراً حرفياً في ثلاث وحدات (message_context/nav_resolver/
# sender_resolver) وأي تعديل مستقبلي يتطلب تعديل ثلاث نقاط.
from task_util import TELEGRAM_USERNAME_RE as _USERNAME_RE

logger = logging.getLogger(__name__)

# ══ ثوابت تمثيل حالات البيانات (§3.4) ══════════════════════════════════
UNAVAILABLE = "UNAVAILABLE"          # تعذر الجلب (فشل مصدر/غياب بيانات)
NOT_APPLICABLE = "NOT_APPLICABLE"    # لا ينطبق على هذا النوع

_COLLECTOR_VERSION = "14.5.1"
_LIVE_SENDER_TIMEOUT = 1.5           # الطلب الوحيد المسموح — مهلة قصوى

# ══ v11.7.1: ذاكرة سلبية tg://user (إصلاح 3 من بروتوكول المهلة) ════════
# BUTTON_USER_INVALID = قيد Telegram حقيقي (البوت لا يشارك الجلسة مع
# المرسل) — إعادة المحاولة نفسها كل تنبيه هدر (إرسال + تعديل). الذاكرة
# تجعل التنبيه التالي لنفس المرسل يبدأ مباشرة برابط الرسالة المصدر.
_TG_USER_BLOCKED_TTL = 6 * 3600      # 6 ساعات
_TG_USER_BLOCKED_MAX = 8192          # سقف مقيد (LRU بسيط)
_TG_USER_BLOCKED: Dict[int, float] = {}


# ── v11.8.2 (F-18): استمرارية الذاكرة السلبية عبر إعادة التشغيل ──
# L1 هو هذه الخريطة نفسها (قراءة متزامنة كما هي)؛ الترطيب عند الإقلاع
# + تفريغ مؤجل عند كل mark. أي فشل DB = تجاهل صامت (فشل-آمن).
try:
    import negative_memory as _negmem

    def _tg_user_blocked_snapshot() -> Dict[str, Any]:
        now = time.time()
        return {
            str(k): v for k, v in _TG_USER_BLOCKED.items()
            if now - v <= _TG_USER_BLOCKED_TTL
        }

    def _tg_user_blocked_hydrate(data: Any) -> None:
        now = time.time()
        if not isinstance(data, dict):
            return
        for k, v in data.items():
            try:
                sid = int(k)
                ts = float(v)
            except (TypeError, ValueError):
                continue
            if sid <= 0 or now - ts > _TG_USER_BLOCKED_TTL:
                continue
            cur = _TG_USER_BLOCKED.get(sid)
            if cur is None or ts > cur:
                _TG_USER_BLOCKED[sid] = ts  # الأحدث يفوز

    _negmem.register_store("tg_user_blocked",
                           _tg_user_blocked_snapshot,
                           _tg_user_blocked_hydrate)
except Exception:  # pragma: no cover — الوحدة اختيارية (فشل-آمن)
    _negmem = None


def _is_truthy(value: Any) -> bool:
    """v14.5.1: تطبيع أشكال 'الصواب' إلى True.

    يقبل: True, 1, "1", "true", "yes", "on".
    يرفض: False, 0, "0", "false", "no", "off", None, "".
    يستخدمه `sender["is_bot"]` — بديل `bool(_bot)` الذي حوّل `"false"`
    نصياً إلى True (خطأ نادر لكن حقيقي عبر طبقات serialization).
    """
    if value is True:
        return True
    if value is False or value is None:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return False


def mark_tg_user_blocked(sender_id: Any) -> bool:
    """سجّل رفض tg://user لهذا المعرّف (TTL 6h). لا يرفع استثناءً."""
    try:
        sid = int(sender_id or 0)
    except Exception:
        return False
    if sid <= 0:
        return False  # 0/سالب ليست هوية مستخدم — لا تُخزَّن
    now = time.time()
    _TG_USER_BLOCKED[sid] = now
    if len(_TG_USER_BLOCKED) > _TG_USER_BLOCKED_MAX:
        # Phase 1: purge expired
        for k in [k for k, v in _TG_USER_BLOCKED.items()
                  if now - v > _TG_USER_BLOCKED_TTL]:
            _TG_USER_BLOCKED.pop(k, None)
        # Phase 2 (v14.5.1): لو ما زال فوق السقف، أسقط الأقدم بالطابع
        # الزمني — لا بترتيب الإدخال. يتجنب إخلاء سجلات طازجة أُعيد
        # تسجيلها بعد سجلات أقدم منها زمنياً.
        while len(_TG_USER_BLOCKED) > _TG_USER_BLOCKED_MAX:
            oldest_k = min(_TG_USER_BLOCKED.items(), key=lambda kv: kv[1])[0]
            _TG_USER_BLOCKED.pop(oldest_k, None)
    if _negmem is not None:
        try:
            _negmem.mark_dirty("tg_user_blocked")
        except Exception:
            pass
    return True


def is_tg_user_blocked(sender_id: Any) -> bool:
    """هل رُفض tg://user لهذا المعرّف خلال TTL؟ (قراءة نظيفة بلا تأثير)"""
    try:
        sid = int(sender_id or 0)
    except Exception:
        return False
    if sid <= 0:
        return False
    ts = _TG_USER_BLOCKED.get(sid)
    if ts is None:
        return False
    if time.time() - ts > _TG_USER_BLOCKED_TTL:
        _TG_USER_BLOCKED.pop(sid, None)
        return False
    return True


def reset_tg_user_blocked() -> None:
    """للاختبارات — تصفير كامل للذاكرة السلبية."""
    _TG_USER_BLOCKED.clear()


# ══ أدوات داخلية آمنة ══════════════════════════════════════════════════
def _is_missing(v: Any) -> bool:
    """هل القيمة «غير متاحة/لا تنطبق/غائبة»؟ (لا UNAVAILABLE تسرّب للاستهلاك)"""
    if v is None:
        return True
    if isinstance(v, str) and v in (UNAVAILABLE, NOT_APPLICABLE):
        return True
    return False


def _safe_call(fn: Any, what: str) -> Any:
    """استدعاء معزول — فشل حقل واحد لا يلمس بقية الحقول (§3.5)."""
    try:
        return fn()
    except Exception as e:
        logger.debug(f"[CTX] {what} failed: {type(e).__name__}")
        return None


# v14.5.1: {4,31} = 5-32 chars — يطابق nav_resolver v14.5.1 /
# sender_resolver v14.5.1. كان {3,31} (4-32) في fallback فقط، فيختلف عن
# المسار الأساسي (nav_resolver) الذي يرفض 4-char usernames.
# (v14.8.0 F-27: التعريف انتقل إلى الاستيراد الموحّد أعلاه من task_util)


def is_valid_username(value: Any) -> bool:
    """غلاف آمن حول nav_resolver.is_valid_username — فشل الاستيراد لا يكسر."""
    u = str(value or "").strip().lstrip("@")
    if not u:
        return False
    try:
        from nav_resolver import is_valid_username as _nav_valid
        return bool(_nav_valid(u))
    except Exception:
        return bool(_USERNAME_RE.match(u))


def is_valid_tme_url_safe(url: Any) -> bool:
    """غلاف آمن حول nav_resolver.is_valid_tme_url — فشل الاستيراد لا يكسر."""
    try:
        from nav_resolver import is_valid_tme_url
        return bool(is_valid_tme_url(url))
    except Exception:
        u = str(url or "")
        return u.startswith("https://t.me/")


def _ctx_val(section: Any, key: str) -> Any:
    """قراءة حقل من قسم السياق — UNAVAILABLE/NOT_APPLICABLE تعني None."""
    try:
        v = (section or {}).get(key)
    except Exception:
        return None
    if _is_missing(v):
        return None
    return v


def _ctx_sid(sender: Any) -> int:
    """معرّف مستخدم صالح فقط (>0) — 0/None/سالب ليست هوية (قاعدة 3.5)."""
    v = _ctx_val(sender or {}, "user_id")
    try:
        sid = int(v or 0)
    except Exception:
        return 0
    return sid if sid > 0 else 0


def _sender_type_from_obj(obj: Any) -> str:
    """نوع المرسل من كيان Telethon — بلا استنتاج من نصوص."""
    if obj is None:
        return "none"
    try:
        from telethon.tl.types import User as TgUser, Channel as TgChannel
    except Exception:
        TgUser = TgChannel = None  # نوع بالأسماء (mocks/اختبارات)
    name = type(obj).__name__
    if TgUser is not None and isinstance(obj, TgUser):
        if getattr(obj, "bot", False):
            return "bot"
        return "user"
    if TgChannel is not None and isinstance(obj, TgChannel):
        return "channel"
    if "User" in name:
        if getattr(obj, "bot", False):
            return "bot"
        return "user"
    if "Channel" in name:
        return "channel"
    if "Deleted" in name:
        return "deleted"
    if not hasattr(obj, "first_name") and hasattr(obj, "title"):
        return "channel"
    return "other"


def _media_type_of(media_obj: Any) -> Optional[str]:
    """نوع الوسائط — telethon types أولاً ثم استنشاق اسم الصنف (mocks)."""
    if media_obj is None:
        return None
    try:
        from telethon.tl.types import (
            MessageMediaPhoto,
            MessageMediaDocument,
            MessageMediaWebPage,
        )
        if isinstance(media_obj, MessageMediaPhoto):
            return "photo"
        if isinstance(media_obj, MessageMediaWebPage):
            return "webpage"
        if isinstance(media_obj, MessageMediaDocument):
            names = set()
            doc = getattr(media_obj, "document", None)
            for a in (getattr(doc, "attributes", None) or []):
                names.add(type(a).__name__)
            if any(("Video" in n) or ("Gif" in n) for n in names):
                return "video"
            if any(("Audio" in n) or ("Voice" in n) for n in names):
                return "audio"
            if any("Sticker" in n for n in names):
                return "sticker"
            return "document"
    except Exception:
        pass
    name = type(media_obj).__name__
    if "Photo" in name:
        return "photo"
    if "WebPage" in name:
        return "webpage"
    if "Document" in name:
        return "document"
    return "other"


# ══ الجامع المركزي (§3.2) ══════════════════════════════════════════════
async def collect_message_context(
    event: Any,
    *,
    analysis: Optional[Dict[str, Any]] = None,
    account_name: str = "",
    overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """اجمع سياق الرسالة الموحد — مرة واحدة، بلا إعادة استخراج لاحق.

    يقبل:
      * dict — بيانات _event_to_dict كما هي (مسار monitors الطبيعي).
      * حدث Telethon حي (NewMessage.Event أو ما يشابهه) — قراءة سمات
        آمنة + محاولة get_sender واحدة بمهلة 1.5s عند الغياب.

    لا يرسل تنبيهاً ولا يبني أزراراً ولا يقرر حظراً — جمع فقط (§3.2).
    لا يرفع استثناءً أبداً: الفشل يعيد سياقاً مصغّراً صادقاً (§9).
    """
    ctx: Dict[str, Any] = {
        "sender": {}, "chat": {}, "message": {},
        "classification": {}, "missing": [],
        "meta": {
            "account_name": str(account_name or ""),
            "collector_version": _COLLECTOR_VERSION,
            "collected_at": time.time(),
            "identity_rule": "user_id=0/None ليست هوية (v11.7.1)",
        },
    }
    try:
        if isinstance(event, dict):
            ev_data: Dict[str, Any] = dict(event)
            live_event: Any = None
        else:
            ev_data = {}
            live_event = event
        if overrides:
            try:
                ev_data.update(dict(overrides))
            except Exception as e:
                logger.debug(f"[CTX] overrides merge failed: {type(e).__name__}")

        msg: Any = None
        sender_obj: Any = None
        chat_obj: Any = None
        if live_event is not None:
            msg = _safe_call(lambda: getattr(live_event, "message", None),
                             "event.message") or live_event
            sender_obj = _safe_call(lambda: getattr(live_event, "sender", None),
                                    "event.sender")
            chat_obj = _safe_call(lambda: getattr(live_event, "chat", None),
                                  "event.chat")
            _raw_sid = _safe_call(
                lambda: getattr(live_event, "sender_id", None), "event.sender_id")
            if sender_obj is None and _raw_sid:
                try:
                    sender_obj = await asyncio.wait_for(
                        live_event.get_sender(), timeout=_LIVE_SENDER_TIMEOUT)
                except Exception as e:
                    logger.debug(f"[CTX] event.get_sender failed: {type(e).__name__}")
                    sender_obj = None
            # دمج الحقول المتاحة من الحدث الحي في ev_data (مصدر واحد للبناء)
            if _raw_sid is not None:
                ev_data.setdefault("sender_id", _raw_sid)
            _mid = _safe_call(lambda: getattr(msg, "id", None), "msg.id")
            if _mid is not None:
                ev_data.setdefault("message_id", _mid)
            _txt = _safe_call(lambda: getattr(msg, "text", None), "msg.text")
            _cap = _safe_call(lambda: getattr(msg, "message", None), "msg.message")
            _full = (_txt if _txt is not None else (_cap or ""))
            if _full:
                ev_data.setdefault("text", _full)
            _mt = _safe_call(lambda: _media_type_of(getattr(msg, "media", None)),
                             "msg.media")
            if _mt is not None:
                ev_data.setdefault("media_type", _mt)
            _cu = _safe_call(lambda: getattr(chat_obj, "username", None), "chat.username")
            if _cu:
                ev_data.setdefault("chat_username", _cu)
            _ct = _safe_call(lambda: getattr(chat_obj, "title", None), "chat.title")
            if _ct:
                ev_data.setdefault("chat_title", _ct)
            _rt = _safe_call(lambda: getattr(msg, "reply_to", None), "msg.reply_to")
            _rid = _safe_call(
                lambda: (getattr(_rt, "reply_to_msg_id", None)
                         or getattr(_rt, "reply_to_top_id", None)), "reply id")
            if _rid:
                ev_data.setdefault("reply_to_message_id", int(_rid))
            _topic = None
            if _rt is not None and _safe_call(
                    lambda: bool(getattr(_rt, "forum_topic", False)), "forum_topic"):
                _topic = _rid or None
            if _topic:
                ev_data.setdefault("topic_id", int(_topic))
            _dt = _safe_call(lambda: getattr(msg, "date", None), "msg.date")
            if _dt is not None:
                try:
                    ev_data.setdefault("message_date_iso", _dt.isoformat())
                except Exception:
                    pass

        missing = ctx["missing"]
        _reg = missing.append  # تسجيل كل حقل غير متاح

        # ── 1) المرسل (§3.3-A) ────────────────────────────────────────
        sender = ctx["sender"]
        raw_sid = ev_data.get("sender_id")
        try:
            sid = int(raw_sid) if raw_sid is not None else None
        except Exception:
            sid = None
        if sid is not None and sid > 0:
            sender["user_id"] = sid
            sender["identity_available"] = True
        else:
            # قاعدة الدقة: 0/None/سالب ليست هوية — لا قيمة افتراضية
            sender["user_id"] = UNAVAILABLE
            sender["identity_available"] = False
            _reg("user_id")

        stype = str(ev_data.get("sender_type") or "").strip().lower()
        if not stype and sender_obj is not None:
            stype = _sender_type_from_obj(sender_obj)
        sender["sender_type"] = stype or "none"

        _fn = ev_data.get("sender_first_name")
        if _fn:
            sender["first_name"] = str(_fn)
        else:
            sender["first_name"] = (
                _safe_call(lambda: getattr(sender_obj, "first_name", None),
                           "sender.first_name") or UNAVAILABLE)
            if _is_missing(sender["first_name"]):
                _reg("first_name")

        _ln = ev_data.get("sender_last_name")
        if _ln:
            sender["last_name"] = str(_ln)
        else:
            sender["last_name"] = (
                _safe_call(lambda: getattr(sender_obj, "last_name", None),
                           "sender.last_name") or UNAVAILABLE)
            if _is_missing(sender["last_name"]):
                _reg("last_name")

        full = f"{_ctx_val(sender, 'first_name') or ''} {_ctx_val(sender, 'last_name') or ''}".strip()
        sender["display_name"] = full or UNAVAILABLE
        if not full:
            _reg("display_name")

        _u = ev_data.get("sender_username")
        if not _u and sender_obj is not None:
            _u = _safe_call(lambda: getattr(sender_obj, "username", None),
                            "sender.username")
        _u = str(_u or "").strip().lstrip("@") or None
        sender["username"] = _u if _u else UNAVAILABLE
        if not _u:
            _reg("username")

        _us = ev_data.get("sender_usernames")
        _us_out: Optional[List[str]] = None
        try:
            _ul: List[str] = []
            for x in (_us or []):
                _xn = str(x if isinstance(x, str) else getattr(x, "username", "")).lstrip("@")
                if _xn and _xn not in _ul:
                    _ul.append(_xn)
            _us_out = _ul or None
        except Exception as e:
            # عزل الاستثناء: فشل حقل usernames لا يُسقط بقية الأقسام (§3.5)
            logger.debug(f"[CTX] sender_usernames extract failed: {type(e).__name__}")
            _us_out = None
        sender["usernames"] = _us_out or NOT_APPLICABLE

        if _u and is_valid_username(_u):
            sender["profile_link"] = f"https://t.me/{_u}"
        else:
            sender["profile_link"] = UNAVAILABLE
            _reg("profile_link")

        _bot = ev_data.get("sender_is_bot")
        if _bot is None and sender_obj is not None:
            _bot = _safe_call(lambda: getattr(sender_obj, "bot", None), "sender.bot")
        # v14.5.1: _is_truthy بدل bool(_bot) — يقبل True/1/"1"/"true"/"yes"
        # ويرفض False/0/"0"/"false"/"no"/None/"" بشكل صحيح.
        sender["is_bot"] = _is_truthy(_bot) if _bot is not None else False

        # مصدر الهوية — توثيق صادق لمكان المعلومات
        if (sid or 0) > 0:
            if ev_data.get("sender_access_hash") is not None or sender_obj is not None:
                sender["identity_source"] = (
                    "event_entity" if sender_obj is not None else "event_data")
            else:
                sender["identity_source"] = "id_only"
        else:
            sender["identity_source"] = NOT_APPLICABLE

        # عضوية المجموعة/الاسم اللغوي: تُجمع فقط إن كانت متاحة محليًا
        # (بلا طلب شبكة) — حقل لهذا الإصدار: غير مطبق = NOT_APPLICABLE.
        sender["group_membership"] = NOT_APPLICABLE
        # v11.7.1 (تصحيح صدق): لا مصدر في المشروع يوفر لغة حساب المرسل،
        # ولا تُستنتج من لغة الرسالة (قاعدة 3.5) — القيمة الصادقة إذن
        # NOT_APPLICABLE. اسم حساب المراقبة في ctx["meta"]["account_name"]
        # ولا يُحشى في حقل لغة (كان يُعرض كأنه لغة — تضليل للمستهلك).
        sender["account_language"] = (
            str(ev_data.get("account_language")) if ev_data.get("account_language")
            else NOT_APPLICABLE
        )
        # لغة الحساب: لا تُستنتج من لغة الرسالة (قاعدة 5) — الاسم في meta فقط.

        # ── 2) المحادثة (§3.3-B) ─────────────────────────────────────
        chat = ctx["chat"]
        raw_cid = None
        if live_event is not None:
            raw_cid = _safe_call(lambda: getattr(live_event, "chat_id", None),
                                 "event.chat_id")
        if raw_cid is None and msg is not None:
            raw_cid = _safe_call(lambda: getattr(msg, "chat_id", None), "msg.chat_id")
        if raw_cid is None:
            raw_cid = ev_data.get("chat_id")
        try:
            cid = int(raw_cid) if raw_cid is not None else None
        except Exception:
            cid = None
        chat["chat_id"] = cid if cid is not None else UNAVAILABLE
        if cid is None:
            _reg("chat_id")

        _title = ev_data.get("chat_title")
        chat["chat_title"] = str(_title) if _title else UNAVAILABLE
        if not _title:
            _reg("chat_title")

        _cu = ev_data.get("chat_username")
        _cu = str(_cu or "").strip().lstrip("@") or None
        chat["chat_username"] = _cu if _cu else UNAVAILABLE
        if not _cu:
            _reg("chat_username")

        _ctype = ev_data.get("chat_type")
        if not _ctype and chat_obj is not None:
            _ctype = _safe_call(
                lambda: ("channel" if _sender_type_from_obj(chat_obj) == "channel"
                         else "chat"), "chat.type")
        chat["chat_type"] = str(_ctype) if _ctype else UNAVAILABLE
        if not _ctype:
            _reg("chat_type")

        if _cu and is_valid_username(_cu):
            chat["chat_link"] = f"https://t.me/{_cu}"
        else:
            chat["chat_link"] = UNAVAILABLE
            _reg("chat_link")

        _forum = _safe_call(lambda: bool(getattr(chat_obj, "forum", False)),
                            "chat.forum")
        chat["is_forum"] = bool(_forum)

        _topic = ev_data.get("topic_id")
        try:
            _topic = int(_topic) if _topic is not None else None
        except Exception:
            _topic = None
        chat["topic_id"] = _topic if _topic is not None else UNAVAILABLE
        if _topic is None:
            _reg("topic_id")

        # ── 3) الرسالة (§3.3-C) ──────────────────────────────────────
        message = ctx["message"]
        raw_mid = ev_data.get("message_id")
        try:
            mid = int(raw_mid) if raw_mid is not None else None
        except Exception:
            mid = None
        message["message_id"] = mid if mid is not None else UNAVAILABLE
        if mid is None:
            _reg("message_id")

        _d_iso = ev_data.get("message_date_iso")
        if not _d_iso and ev_data.get("msg_date_ts") is not None:
            try:
                import datetime as _dtm
                _d_iso = _dtm.datetime.fromtimestamp(
                    float(ev_data["msg_date_ts"])).isoformat()
            except Exception:
                _d_iso = None
        message["message_date"] = _d_iso if _d_iso else UNAVAILABLE
        if not _d_iso:
            _reg("message_date")

        _txt = ev_data.get("text")
        message["message_text"] = str(_txt) if _txt else UNAVAILABLE
        if not _txt:
            _reg("message_text")

        _mt = ev_data.get("media_type")
        message["media_type"] = str(_mt) if _mt else UNAVAILABLE
        if not _mt:
            _reg("media_type")

        _mt_val = _ctx_val(message, "media_type")
        if _mt_val and not _ctx_val(message, "message_text"):
            # وسائط بلا نص: التسمية التوضيحية غير منفصلة في بيانات الحدث
            message["caption"] = UNAVAILABLE
            _reg("caption")
        elif not _mt_val:
            message["caption"] = NOT_APPLICABLE  # نص خالص — لا caption
        else:
            message["caption"] = UNAVAILABLE
            _reg("caption")

        _rid = ev_data.get("reply_to_message_id")
        try:
            _rid = int(_rid) if _rid is not None else None
        except Exception:
            _rid = None
        message["reply_to_message_id"] = _rid if _rid is not None else UNAVAILABLE
        if _rid is None:
            _reg("reply_to_message_id")

        message["message_link"] = UNAVAILABLE  # يُحسم من بناء الوجهة (§4.2)
        _fwd = ev_data.get("forward_origin")
        if not _fwd and msg is not None:
            _fwd_src = _safe_call(lambda: getattr(msg, "fwd_from", None), "fwd")
            if _fwd_src is not None:
                _otype = type(_fwd_src).__name__
                _ftype = ("user" if "User" in _otype
                          else "channel" if "Channel" in _otype
                          else "hidden" if "Hidden" in _otype else "other")
                _fwd = {"type": _ftype}
        message["forward_origin"] = _fwd if _fwd else NOT_APPLICABLE

        # ── 4) التصنيف (§3.3-D) — لا حساب درجات هنا إطلاقاً ─────────
        cls = ctx["classification"]
        if isinstance(analysis, dict) and analysis:
            _mk = (analysis.get("matched_keywords")
                   or analysis.get("keywords") or NOT_APPLICABLE)
            _ms = (analysis.get("match_score")
                   if analysis.get("match_score") is not None
                   else analysis.get("confidence"))
            _fr = (analysis.get("filter_result")
                   or analysis.get("classification") or NOT_APPLICABLE)
            cls["matched_keywords"] = _mk
            cls["match_score"] = _ms if _ms is not None else NOT_APPLICABLE
            cls["filter_result"] = _fr
        else:
            cls["matched_keywords"] = NOT_APPLICABLE
            cls["match_score"] = NOT_APPLICABLE
            cls["filter_result"] = NOT_APPLICABLE

        return ctx
    except Exception as e:
        # الجامع نقطة فشل واحدة لا يكون أبداً (§9) — سياق مصغر صادق
        logger.warning(f"[CTX] collector degraded: {type(e).__name__}")
        ctx.setdefault("sender", {})
        ctx.setdefault("chat", {})
        ctx.setdefault("message", {})
        ctx.setdefault("classification", {})
        ctx.setdefault("missing", ["collector_degraded"])
        ctx.setdefault("meta", {"collector_version": _COLLECTOR_VERSION,
                                "degraded": True})
        ctx["meta"]["degraded"] = True
        ctx["meta"]["degraded_reason"] = type(e).__name__
        return ctx


# ══ دوال اختيار الوجهة (§4) ════════════════════════════════════════════
def build_sender_link(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """رابط اسم المرسل — الأولويات (بروتوكول المهلة 4.1):

        1. username صالح            → https://t.me/<u>       kind=username
        2. user_id>0 + مستخدم/بوت
           + tg://user غير محجوب    → tg://user?id=<uid>     kind=tg_user
                                     (بتوثيق القيد: قد يرفضه Bot API
                                      BUTTON_USER_INVALID — القرار
                                      يعتمد على الذاكرة والتحقق بعد الإرسال)
        3. رابط الرسالة المصدر      → kind=message_source
                                     (أقصى ما تسمح به تيليجرام لمن لا
                                      username — فتح الملف باللمس على الصورة)
        4. لا شيء موثوق            → kind=none (الاسم نص عادي)

    القناة/المجهول/بلا هوية: لا رابط مستخدم من معرّف الكيان (قاعدة 4.1.5)
    — ينتقل مباشرة للمصدر/النص العادي. يعيد الواجهة نفسها التي يعيد
    resolve_contact_target اختيارها عبر kind.
    """
    out = {"url": None, "kind": "none", "reason_if_none": ""}
    try:
        sender = ctx.get("sender") or {}
        message = ctx.get("message") or {}
        sid = _ctx_sid(sender)
        uname = _ctx_val(sender, "username")
        stype = str(_ctx_val(sender, "sender_type") or "").strip().lower()

        # (1) username صالح — يعمل للجميع
        if uname and is_valid_username(uname):
            out["url"] = f"https://t.me/{uname}"
            out["kind"] = "username"
            return out

        # (5) قناة/مجموعة/محذوف: معرّف الكيان ليس معرّف مستخدم
        if stype in ("channel", "deleted"):
            out["reason_if_none"] = f"sender_type_{stype}_not_a_user"
            return out

        # (2) tg://user?id — بلا ضمان عالمي؛ الذاكرة تحسم ما عُرف برفضه
        if sid > 0 and stype in ("user", "bot", "assumed_user", "", "none"):
            if not is_tg_user_blocked(sid):
                out["url"] = f"tg://user?id={sid}"
                out["kind"] = "tg_user"
                out["reason_if_none"] = ""
                return out
            out["reason_if_none"] = "tg_user_blocked_memory"

        # (3) رابط الرسالة المصدر — الأفضل الموثوق المتبقي
        ml = _ctx_val(message, "message_link")
        if ml and is_valid_tme_url_safe(ml):
            out["url"] = ml
            out["kind"] = "message_source"
            out["reason_if_none"] = ""
            return out

        if not sid:
            out["reason_if_none"] = "no_sender_identity"
        elif not ml:
            out["reason_if_none"] = out["reason_if_none"] or "no_message_link"
        return out
    except Exception as e:
        out["url"] = None
        out["kind"] = "none"
        out["reason_if_none"] = f"error:{type(e).__name__}"
        return out


def build_message_link_result(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """رابط الرسالة — الأولويات (بروتوكول المهلة 4.2) عبر build_group_urls
    (المصدر الوحيد — v17.0.0، بلا غلاف على alert_bot):

        1. message_link المؤكد (من المحلّل/الحدث)          kind=confirmed
        2. مجموعة عامة (username + message_id) → t.me/u/id  kind=public
        3. مجموعة خاصة -100 → t.me/c/<inner>/<id>           kind=private
           (يعمل لأعضائها فقط — لا يُقدَّم كرابط عام)
        4. موضوع: t.me/u/<topic>/<id> أو t.me/c/…/<topic>/<id> عند توفر topic_id
        5. forward_origin معلومة فقط — لا يستبدل الرابط الأصلي
        6. تعذر الرابط: أعد السبب — لا رابط غير موثوق
    """
    out: Dict[str, Any] = {"url": None, "kind": "none", "reason_if_none": "",
                           "fallback_url": None}
    try:
        message = ctx.get("message") or {}
        chat = ctx.get("chat") or {}

        # (1) رابط مؤكد مُمرر من المحلّل
        confirmed = _ctx_val(message, "message_link")
        if confirmed and is_valid_tme_url_safe(confirmed):
            out["url"] = confirmed
            out["kind"] = "confirmed"
            return out

        # اتساق المعرفات قبل الاعتماد على أي بناء (قاعدة 4.2.7)
        mid = _ctx_val(message, "message_id")
        cid = _ctx_val(chat, "chat_id")
        try:
            mid_i = int(mid) if mid is not None else 0
        except Exception:
            mid_i = 0
        if mid_i <= 0:
            out["reason_if_none"] = "no_message_id"
            return out

        # (2)+(3)+(4) البناء الموحد — build_group_urls يحسم عام/خاص/موضوع
        primary, fb = build_group_urls(chat, cid, {"message_id": mid_i})
        if primary:
            p = parse_tme_message_link(primary) or {}
            if p.get("kind") == "private":
                out["kind"] = "private_topic" if p.get("topic") else "private"
            else:
                out["kind"] = "public_topic" if p.get("topic") else "public"
            out["url"] = primary
            out["fallback_url"] = fb
            out["reason_if_none"] = ""
            return out

        out["reason_if_none"] = "no_public_username_and_not_supergroup"
        return out
    except Exception as e:
        out["url"] = None
        out["kind"] = "none"
        out["reason_if_none"] = f"error:{type(e).__name__}"
        return out


def build_contact_action(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """وسيلة المراسلة — الصيغة الحصرية (v17.9) عبر contact_candidates
    (المصدر الوحيد — نفس مصدر زر «مراسلة» في alert_bot):

        1. مستخدم/بوت بمعرّف حقيقي → tg://openmessage?user_id={USER_ID}
           kind=openmessage — لا اشتراط يوزرنيم ولا tg://user?id=
        2. قناة/محذوف/أدمن مجهول/بلا معرّف → لا رابط          kind=none
           (+ سبب داخلي موجز — لا زر معطل ولا قيم وهمية)
        3. مسار openmessage محظور (sender_route_health) أو الذاكرة
           السلبية لرفض الزر → kind=none + سبب — الصيغة الحصرية لا بديل
           لها، والحالة تُسجَّل.
    """
    out = {"url": None, "kind": "none", "reason_if_none": ""}
    try:
        sender = ctx.get("sender") or {}
        sid = _ctx_sid(sender)
        stype = str(_ctx_val(sender, "sender_type") or "").strip().lower()

        # usernames الكاملة (الأساسي أولاً) — لا username وحده (المواصفة 2-1)
        uname_list: List[str] = []
        _u = _ctx_val(sender, "username")
        if _u:
            uname_list.append(str(_u))
        _us = sender.get("usernames")
        if isinstance(_us, list):
            uname_list.extend([str(x) for x in _us if x])

        if stype in ("channel",):
            out["reason_if_none"] = "sender_type_channel_not_contactable"
            return out
        if sid <= 0:
            out["reason_if_none"] = "no_sender_identity"
            return out

        blocked = is_tg_user_blocked(sid)
        for cand in contact_candidates(sid, uname_list, stype == "deleted",
                                       sender_type=stype):
            if cand.startswith("tg://") and blocked:
                # الذاكرة السلبية: tg:// رُفض سابقاً لهذا المرسل — المرشّح التالي
                out["reason_if_none"] = "tg_user_blocked_memory"
                continue
            out["url"] = cand
            if cand.startswith("https://t.me/"):
                out["kind"] = "username"
            elif cand.startswith("tg://user?id="):
                out["kind"] = "tg_user"
            else:
                out["kind"] = "openmessage"
            out["reason_if_none"] = ""
            return out

        if not out["reason_if_none"]:
            out["reason_if_none"] = "no_reachable_candidate"
        return out
    except Exception as e:
        out["url"] = None
        out["kind"] = "none"
        out["reason_if_none"] = f"error:{type(e).__name__}"
        return out


# ════════════════════════════════════════════════════════════════════════
# v17.0.0 — المصدر الوحيد لروابط المراسلة/القروب/الرسالة (مواصفة المالك)
#
# كل الأجزاء (زر «مراسلة»، زر «جروب»، الاسم القابل للنقر، رابط الرسالة
# في النص) تستدعي هذه الدوال حصراً — لا يبني أي ملف آخر رابطاً يدوياً.
#
# القواعد الحاكمة (v17.9 — الصيغة الحصرية من المالك):
#   * زر «مراسلة» صيغة واحدة حصرياً: tg://openmessage?user_id={USER_ID}
#     بمعرّف تيليجرام الحقيقي الموثّق للمرسل — بلا اشتراط يوزرنيم،
#     وبلا tg://user?id= ولا t.me/{username} في الزر إطلاقاً، وبلا
#     معرّف BR7 الداخلي ولا قيمة افتراضية — المحذوف/المخفي/بلا معرّف
#     لا مرشّح له إطلاقاً ([]).
#   * رفض Bot API لزر المراسلة لا يوقف التنبيه: يُسجّل الرفض في
#     sender_route_health والذاكرة السلبية ← زر callback الاحتياطي
#     «مراسلة» مع بقاء زر «عرض الرسالة» كما هو دون أي تعديل.
# ════════════════════════════════════════════════════════════════════════

_CONTACT_CB_PREFIX = "contactinfo_"   # زر callback الاحتياطي «مراسلة» (خطوة 4)


def get_contact_callback_prefix() -> str:
    """بادئة callback_data لزر «مراسلة» الاحتياطي — يستهلكها alert_ui."""
    return _CONTACT_CB_PREFIX


def _ctx_or_none(v: Any) -> Any:
    """قيمة سياق أو None — ثوابت الحالة (UNAVAILABLE/NOT_APPLICABLE) ليست قيمًا
    حقيقية (يوزرنيم «UNAVAILABLE» ليس يوزرنيم — قاعدة الدقة)."""
    if v is None:
        return None
    if isinstance(v, str) and v in (UNAVAILABLE, NOT_APPLICABLE):
        return None
    return v


def clean_candidate_username(value: Any) -> str:
    """@u / ' u ' / None → 'u' — بلا @ ولا مسافات (بلا استثناءات).
    ثوابت الحالة UNAVAILABLE/NOT_APPLICABLE → '' (ليست يوزرنيم)."""
    try:
        v = _ctx_or_none(value)
        return str(v or "").strip().lstrip("@").strip()
    except Exception:
        return ""


def is_active_username(value: Any) -> bool:
    """شكل يوزرنيم نشط صالح: ^[A-Za-z][A-Za-z0-9_]{4,31}$ بعد إزالة @/المسافات.

    regex الموحد نفسه (task_util.TELEGRAM_USERNAME_RE) المطلوب في المواصفة —
    مصدر واحد للتحقق الشكلي في كل البناة."""
    return bool(_USERNAME_RE.match(clean_candidate_username(value)))


# ══ الميزة الإلزامية v17.2 — الدالة المركزية الموحدة لرابط تواصل المرسل ══
# «يجب أن تكون الدالة موحدة وتستخدمها جميع مسارات إرسال التنبيهات، دون
# تكرار منطق إنشاء الروابط في ملفات متعددة» (مواصفة المالك):
#   1) username صالح  → https://t.me/{username}   (@ تُزال والشكل يُتحقق)
#   2) بلا username   → tg://user?id={sender_id}  (المعرف الرقمي الحقيقي)
#   3) بيانات ناقصة   → None — لا رابط وهمي، لا معرف افتراضي، والسبب يُسجَّل.
# ملاحظةtg://openmessage ليست صيغة مضمونة (مواصفة المالك) — تبقى مرشّحاً
# احتياطياً أخيراً في contact_candidates فقط، لا نتائج هذه الدالة أبداً.
_FORBIDDEN_IDENTITY_NAMES = frozenset({"s_boot", "b_bot"})


def is_forbidden_identity_name(value: Any) -> bool:
    """True لأسماء جهات الإرسال/الاستقبال الممنوعة من بيانات المرسل المعروضة
    (S_boot = هوية قناة التنبيهات، B_Bot = هوية البوت) — ليست جزءاً من
    بيانات الرسالة الأصلية ولا تُعرض ابداً كاسم مرسل أصلي."""
    try:
        return str(value or "").strip().lstrip("@").lower() in _FORBIDDEN_IDENTITY_NAMES
    except Exception:
        return False


def build_sender_contact_url(sender_id: Any = None, username: Any = None) -> Optional[str]:
    """══ رابط تواصل المرسل — الدالة المركزية الوحيدة (الميزة الإلزامية) ══

    build_sender_contact_url(sender_id, username=None):

      1. username صالح (regex الموحد بعد إزالة @/المسافات)
             → "https://t.me/{username}"
      2. لا username (أو شكله غير صالح) + sender_id رقمي حقيقي > 0
             → "tg://user?id={sender_id}"
      3. لا اسم صالح ولا معرف صالح
             → None — بلا رابط وهمي، بلا معرف افتراضي، والسبب يُسجَّل في اللوغ.

    أمثلة موثقة:
      build_sender_contact_url(2046424818, None)        → "tg://user?id=2046424818"
      build_sender_contact_url(5852068780, "@NADA_..2") → "https://t.me/NADA_..2"
      build_sender_contact_url(0, None)                 → None (+سبب مُسجَّل)

    مسار tg://user?id يُسلَّم عبر مسار MTProto-first القائم (Bot API وحده
    قد يرفضه BUTTON_USER_* فيتقدّم سلّم المرشّحين — معالجة alert_bot)."""
    u = clean_candidate_username(username)
    if u and _USERNAME_RE.match(u):
        return f"https://t.me/{u}"
    try:
        sid = int(sender_id or 0)
    except Exception:
        sid = 0
    if sid > 0:
        return f"tg://user?id={sid}"
    # الحالة 3: بيانات غير مكتملة — لا رابط وهمي ولا معرف افتراضي + تسجيل السبب
    if u or (username is not None and str(username).strip()):
        reason = "invalid_username_and_no_valid_sender_id"
    else:
        reason = "no_username_and_no_valid_sender_id"
    try:
        logger.info(
            f"[CONTACT] no sender contact url | reason={reason} "
            f"sender_id={sender_id!r} username={username!r}"
        )
    except Exception:
        pass
    return None


def contact_candidates(
    sender_id: Any,
    usernames: Any,
    deleted: Any,
    *,
    sender_type: Any = "",
    route_order: Any = None,
    blocked_routes: Any = None,
    facts_usernames: Any = None,
) -> List[str]:
    """قائمة مرشّحي زر «مراسلة» — سلّم المواصفة الجديدة (v18.4.0).

    سلّم المواصفة (بطاقة التنبيه 2026-12-17 — يلغي حصرية v17.9):
        1) https://t.me/{username}   — عند يوزرنيم صالح نشط
        2) tg://openmessage?user_id={USER_ID} — معرّف تيليجرام الحقيقي
        3) (في alert_bot) زر callback الاحتياطي — نافذة «لا تتوفر وسيلة
           مراسلة لهذا المرسل» — لا يُختلق رابط أبداً.

    * {USER_ID} = معرّف تيليجرام الحقيقي الموثّق للمرسل. لا معرّف BR7
      الداخلي ولا قيمة افتراضية ولا يوزرنيم وهمي.
    * محذوف/مخفي (هوية قناة/أدمن مجهول) أو sid <= 0 → قائمة فارغة — لا
      رابط وهمي والسبب يُسجَّل في اللوغ (زر callback الاحتياطي يتكفّل
      بخيار التواصل في alert_bot عند وجود معرّف مستخدم).
    * blocked_routes: المسار المرفوض من الإنتاج (sender_route_health)
      يُحذف من السلّم فقط — المسار الآخر يبقى (بعد v18.4.0).

    المعامل route_order أُبقي في التوقيع للتوافق الخلفي مع مستدعي v17.6
    — لا يؤثر على الناتج.

    القائمة أيضاً سلّم إعادة الإرسال عند رفض الزر: BUTTON_USER_* ثم
    نُفدت المرشّحات → زر callback الاحتياطي «مراسلة» (التنبيه لا يتوقف).
    """
    del route_order
    st = str(sender_type or "").strip().lower()
    try:
        sid = int(sender_id or 0)
    except Exception:
        sid = 0
    # المواصفة: محذوف/مخفي → لا مرشّح إطلاقاً (الزر يُحذف) — معرّف القناة
    # ليس معرّف مستخدم قابل للمراسلة (anonymous_admin مثبت صراحة).
    if deleted or st in ("channel", "deleted", "anonymous_admin"):
        return []

    _blocked: set = set()
    try:
        _blocked = {str(r or "").strip().lower() for r in (blocked_routes or []) if r}
    except Exception:
        _blocked = set()
    if sid <= 0:
        # بيانات ناقصة — لا رابط وهمي ولا معرف افتراضي + تسجيل السبب
        try:
            logger.info(
                "[CONTACT] no contact link | reason=no_valid_sender_id "
                f"sender_id={sender_id!r} sender_type={st or 'unknown'}"
            )
        except Exception:
            pass
        return []

    cands: List[str] = []

    # ══ 1) يوزرنيم صالح نشط → https://t.me/{username} (أولوية المواصفة) ══
    _un_ok = ""
    try:
        for _u in (usernames or []):
            if isinstance(_u, dict):
                _u = _u.get("username")
            un = str(_u or "").strip().lstrip("@")
            if un and is_active_username(un) \
                    and not is_forbidden_identity_name(un):
                _un_ok = un
                break
    except Exception:
        _un_ok = ""
    if _un_ok and "username" not in _blocked:
        cands.append(f"https://t.me/{_un_ok}")
        try:
            logger.info(
                "[CONTACT] username link created (v18.4.0 priority) | "
                f"sender_id={sid} route=username"
            )
        except Exception:
            pass

    # ══ 2) tg://openmessage?user_id={USER_ID} — معرّف تيليجرام الحقيقي ══
    if "openmessage" not in _blocked:
        cands.append(f"tg://openmessage?user_id={sid}")
        try:
            logger.info(
                "[CONTACT] openmessage link created (v18.4.0 ladder) | "
                f"sender_id={sid} route=openmessage"
            )
        except Exception:
            pass

    if not cands:
        try:
            _why = ("openmessage_route_blocked" if "openmessage" in _blocked
                    else "no_valid_route")
            logger.info(
                f"[CONTACT] no contact link | reason={_why} sender_id={sid}"
            )
        except Exception:
            pass
    return cands


def parse_tme_message_link(link: Any) -> Optional[Dict[str, Any]]:
    """حلّل رابط رسالة t.me إلى مكوّناته — أساس البناة كلها.

    يعيد None لأي شكل آخر (ليس رابط رسالة صالحاً):
      {"kind": "public",  "username": str, "topic": int|None, "mid": int}
      {"kind": "private", "inner": int,    "topic": int|None, "mid": int}
    الأشكال: t.me/{u}/{mid} | t.me/{u}/{topic}/{mid} |
             t.me/c/{inner}/{mid} | t.me/c/{inner}/{topic}/{mid}
    """
    try:
        s = str(link or "").strip()
        if not s.startswith("https://t.me/"):
            return None
        parts = s[len("https://t.me/"):].strip("/").split("/")
        if not parts or not all(parts):
            return None
        if parts[0] == "c":
            if len(parts) < 3:
                return None
            inner, nums = parts[1], parts[2:]
        else:
            if not _USERNAME_RE.match(parts[0]):
                return None
            inner, nums = None, parts[1:]
        if not nums or len(nums) > 2 or not all(p.isdigit() for p in nums):
            return None
        mid = int(nums[-1])
        if mid <= 0:
            return None
        out: Dict[str, Any] = {
            "topic": int(nums[0]) if len(nums) == 2 else None,
            "mid": mid,
        }
        if inner is not None:
            if not inner.isdigit() or int(inner) <= 0:
                return None
            out["kind"] = "private"
            out["inner"] = int(inner)
        else:
            out["kind"] = "public"
            out["username"] = parts[0]
        return out
    except Exception:
        return None


def build_group_urls(
    chat: Any = None,
    chat_id: Any = None,
    message: Any = None,
    *,
    link_facts: Any = None,
) -> Tuple[Optional[str], Optional[str]]:
    """══ (primary, fallback) لزر «جروب»/سطر «رابط الرساله» (الخطوة 3) ══

    chat:    dict فيه chat_username|username و topic_id (سياق
             collect_message_context أو مفاتيح data مباشرة).
    chat_id: معرّف المحادثة (int أو نص "-100...") — يفوق قيمة chat dict.
    message: dict فيه message_id.
    link_facts: اختياري v17.6 — حقائق DB من get_message_link_facts
             (username المُحلول من resolve_chat_username، topic_id،
             internal_id) — تُستخدم فقط عند غياب القيمة في chat dict
             (فشل الحل الحي أو غياب اليوزرنيم).

    يعيد (primary, fallback) أو (None, None):
      1) قروب عام (يوزرنيم نشط)  → https://t.me/{u}[/{topic}/{mid}]
         fallback: tg://resolve?domain={u}&post={mid}[&topic={topic}]
      2) قروب خاص (chat_id -100) → https://t.me/c/{inner}[/{topic}/{mid}]
         fallback: tg://privatepost?channel={inner}&post={mid}[&topic={topic}]
      3) قروب فيه Topics → topic_id يُحقن قبل msg_id — الموضوع العام
         General (1) لا يحتاج topic فلا يُضاف.
      4) v17.6: بلا msg_id صالح مع وجود رابط للقروب (يوزرنيم أو -100)
         → جذر القروب (t.me/{u} أو t.me/c/{inner}) بدل الحذف —
         group_link=root في اللوغ (تحديث المالك v17.1 مكتمل المصدر).
      5) قروب عادي قديم (بلا -100 وبلا username) → (None, None) —
         ويُحذف الزر فقط إن لم يوجد أي رابط إطلاقاً.

    الرابط لا يُبنى من عنوان القروب أبداً (username/ids حصراً)."""
    try:
        ch = chat or {}
        ms = message or {}
        try:
            mid = int(_ctx_or_none(ms.get("message_id")) or 0)
        except Exception:
            mid = 0
        try:
            topic = int(_ctx_or_none(ch.get("topic_id")) or 0)
        except Exception:
            topic = 0
        _facts = link_facts if isinstance(link_facts, dict) else {}
        if not topic:
            try:
                topic = int(_facts.get("topic_id") or 0)
            except Exception:
                topic = 0
        # الموضوع العام General (1) لا يُضاف — بقية المواضيع قبل msg_id
        topic_seg = str(topic) if (topic and topic > 1) else ""
        _uname_raw = (ch.get("chat_username")
                      if ch.get("chat_username") is not None
                      else ch.get("username"))
        uname = clean_candidate_username(_uname_raw)
        # v17.6: تعويض فشل الحل الحي — اليوزرنيم المُحلول من DB
        # (resolve_chat_username عبر get_message_link_facts) عند غيابه.
        if not uname:
            uname = clean_candidate_username(_facts.get("username"))
        if uname and _USERNAME_RE.match(uname):
            if mid <= 0:
                # v17.6: جذر القروب بدل الحذف (group_link=root)
                return (f"https://t.me/{uname}", None)
            mid_seg = f"{topic_seg}/{mid}" if topic_seg else f"{mid}"
            fb = f"tg://resolve?domain={uname}&post={mid}"
            if topic_seg:
                fb += f"&topic={topic_seg}"
            return (f"https://t.me/{uname}/{mid_seg}", fb)
        raw_cid = _ctx_or_none(chat_id if chat_id not in (None, "") else ch.get("chat_id"))
        s = str(raw_cid or "")
        if not s.startswith("-100") and _facts.get("internal_id"):
            s = f"-100{_facts['internal_id']}"
        if s.startswith("-100"):
            inner = s[4:]
            if inner.isdigit() and int(inner) > 0:
                if mid <= 0:
                    # v17.6: جذر القروب الخاص بدل الحذف (group_link=root)
                    return (f"https://t.me/c/{inner}", None)
                mid_seg = f"{topic_seg}/{mid}" if topic_seg else f"{mid}"
                fb = f"tg://privatepost?channel={inner}&post={mid}"
                if topic_seg:
                    fb += f"&topic={topic_seg}"
                return (f"https://t.me/c/{inner}/{mid_seg}", fb)
        # قروب عادي قديم (بلا -100) أو معرّف غير قياسي → لا رابط
        return (None, None)
    except Exception:
        return (None, None)


def fallback_for_link(link: Any) -> Optional[str]:
    """tg:// deep link مطابق لرابط رسالة t.me معروض — سلّم إعادة الإرسال
    عند BUTTON_URL_INVALID (نفس الوجهة بمخطط بديل). بلا تحليل → None."""
    p = parse_tme_message_link(link)
    if not p:
        return None
    try:
        if p["kind"] == "public":
            fb = f"tg://resolve?domain={p['username']}&post={p['mid']}"
        else:
            fb = f"tg://privatepost?channel={p['inner']}&post={p['mid']}"
        if p.get("topic"):
            fb += f"&topic={p['topic']}"
        return fb
    except Exception:
        return None


def inject_topic(link: Any, topic_id: Any) -> str:
    """حقن topic_id في رابط رسالة مؤكد قبل msg_id (المواصفة 3-3).
    الموضوع العام (1) أو رابط فيه موضوع بالفعل أو رابط غير رسالة → كما هو."""
    try:
        t = int(topic_id or 0)
    except Exception:
        t = 0
    link_s = str(link or "")
    if t <= 1:
        return link_s
    p = parse_tme_message_link(link_s)
    if not p or p.get("topic"):
        return link_s
    try:
        if p["kind"] == "public":
            return f"https://t.me/{p['username']}/{t}/{p['mid']}"
        return f"https://t.me/c/{p['inner']}/{t}/{p['mid']}"
    except Exception:
        return link_s


def build_group_root_url(
    chat: Any = None,
    chat_id: Any = None,
    invite_link: Any = None,
) -> Optional[str]:
    """جذر القروب — للسجلات/اللوج فقط، ليس وجهة زر «جروب» بعد v17
    (زر «جروب» يقود الرسالة داخل القروب حصراً — مواصفة الخطوة 3).

    الترتيب: دعوة متاحة ← username نشط ← t.me/c/{inner} — بلا شيء → None.
    الرابط لا يُبنى من عنوان القروب أبداً."""
    try:
        il = str(invite_link or "").strip()
        if il and il != "#":
            return il  # سلوك تاريخي متسامح — المستدعي الوحيد يمرر روابط تيليجرام
        ch = chat or {}
        _uname_raw = (ch.get("chat_username")
                      if ch.get("chat_username") is not None
                      else ch.get("username"))
        uname = clean_candidate_username(_uname_raw)
        if uname and _USERNAME_RE.match(uname):
            return f"https://t.me/{uname}"
        raw_cid = _ctx_or_none(chat_id if chat_id not in (None, "") else ch.get("chat_id"))
        s = str(raw_cid or "")
        if s.startswith("-100"):
            inner = s[4:]
            if inner.isdigit() and int(inner) > 0:
                return f"https://t.me/c/{inner}"
        return None
    except Exception:
        return None


def context_from_contact_target(target: Optional[Any]) -> Dict[str, Any]:
    """حوّل ContactTarget جاهزاً إلى نتيجة وجهة موحدة (للتوافق مع المسار
    الذي حلّ المرسل عبر monitors/nav_resolver قبل تكوين السياق)."""
    if target is None:
        return {"url": None, "kind": "none", "reason_if_none": "no_target"}
    url = target.selected_url
    kind = {"username": "username", "user_id": "tg_user",
            "openmessage": "openmessage"}.get(target.target_type, "none")
    return {"url": url, "kind": kind if url else "none",
            "reason_if_none": "" if url else "no_reachable_target"}
