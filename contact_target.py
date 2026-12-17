#!/usr/bin/env python3
"""
contact_target.py — ContactTarget v14.5.2 — تجريد وسيلة الوصول إلى المرسل
============================================================================

v14.5.2 (طلب المستخدم — توسيع وسائل الوصول):
  * ContactTarget now carries two new optional fields:
        phone_url            — https://t.me/+<phone>  (from sender_phone)
        temporary_link_url   — https://t.me/+<token>  (from exportContactToken)
    Both are HTTPS (Bot API accepts them as inline button URLs), and
    both work when the sender has NO username. They sit between username
    and openmessage in the priority ladder:
        username > temporary_link > phone > openmessage > user_id > none
  * resolve_contact_target() gained two optional params:
        phone               — raw phone value (passed to build_phone_url)
        temporary_link_url  — pre-computed by the caller (async API call)
    phone is pure-sync (built here); temporary_link_url is optional and
    provided as-is (the exportContactToken call is async, so it lives
    in sender_resolver.export_temporary_link and the caller invokes it
    BEFORE resolve_contact_target — see monitors.py activation note).
  * build_phone_url() imported from sender_resolver — same validation
    for both call paths (no duplicated logic).
  * validate_contact_target() now also accepts tg://openmessage? URLs
    (they are a legit last-resort fallback even if Bot API may reject
    them; callers must handle rejection with the existing sanitize path).
  * Logging (log_sender_resolution) shows phone_target / temporary_target
    availability per alert — same shape as user_id_target / openmessage.

v14.5.1 (سابق):
  * is_bot now recognizes 1, "1", "yes", "on" (via _is_truthy helper).
  * B_Bot removed from the card header (SENDER_LABEL starts with "المرسل:").
  * __version__ = "14.5.1".

الطرق المحفوظة داخليًا (spec #4–#8):
    1. username         → https://t.me/{username}             (الأفضل)
    2. user_id          → tg://user?id={id}                    (يعمل لدى من يشترك مع المرسل)
    3. openmessage      → tg://openmessage?user_id={id}        (ديسكتوب فقط)

v16.5.0: مسار phone (https://t.me/+{phone}) أُزيل من سلسلة الاختيار —
تصادم شكلي مع رابط الدعوة t.me/+{hash} يجعله زراً ميتاً («رابط دعوة
غير صالح»/لا شيء عند النقر) — الحقل يبقى للتوافق/اللوج فقط."""

from __future__ import annotations

import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

try:
    from telethon.tl.types import MessageEntityTextUrl
    _TL_OK = True
except Exception:
    MessageEntityTextUrl = None
    _TL_OK = False

from nav_resolver import clean_username as _clean_username  # noqa: E402
from nav_resolver import is_valid_username as _is_valid_username  # noqa: E402
# v14.5.2: نفس منطق تطبيع رقم الهاتف المستخدم في sender_resolver.
from sender_resolver import build_phone_url as _build_phone_url  # noqa: E402
# v17.2 (الميزة الإلزامية): بناء روابط المراسلة عبر الدالة المركزية الوحيدة
# build_sender_contact_url (message_context) — لا تكرار لمنطق الروابط.
from message_context import (  # noqa: E402
    build_sender_contact_url as _central_contact_url,
    is_forbidden_identity_name as _mc_forbidden_identity,
)

__version__ = "18.4.1"  # موحّدة مع BOT_VERSION — بطاقة التنبيه — قناة المشرفين (آخر تغيير خوارزمي للوحدة: v16.5.0)

_TG_URL = "https://t.me/"

# ═══════════════════════════════════════════════════════════════════════
# v14.9.3 — الصيغة المرجعية الموحدة (لقطة المالك للقناة الهدف 21-11):
#
#     👤 {@username | الاسم}
#     المرسل : ID {sender_id}
#     نص الرساله :
#     [النص الأصلي كاملاً]
#     رابط الرساله : {رابط حقيقي فقط — بلا روابط مختلقة}
#
#     [ زر المرسل (@username|الاسم) ] [ جروب ]
#
# * B_Bot مُخفى من نص البطاقة نهائياً (طلب المالك — هوية القناة تأتي
#   من تيليجرام نفسه عند الإرسال بهوية القناة، لا من نص البطاقة).
# * CARD_NAME_PREFIX هو قاعدة إزاحة كيان اسم المرسل (utf16_len = 3:
#   👤 وحدتا UTF-16 + مسافة واحدة) — كل الإزاحات المشتقة تُحسب منه.
# * التوقيعات القديمة (B_Bot/المرسل:) تبقى مقبولة في echo guard
#   (monitors) للبطاقات التاريخية الموجودة في القناة فقط.
# ═══════════════════════════════════════════════════════════════════════
# ═══════════════════════════════════════════════════════════════════════
# v16.5.0 — الزر يوصل فعلاً (شكوى المالك 24-11: «الأزرار موجودة لكن لا
# توصلني إلى المحادثة مع الشخص»):
#
#     [ زر المرسل (@username|الاسم) ] [ جروب → الرسالة داخل القروب ]
#
# * سلّم اختيار مراسلة: username > user_id > openmessage — مسار phone
#   أُزيل من الاختيار نهائياً: https://t.me/+{digits} تصادم شكلي مع رابط
#   الدعوة t.me/+{hash} — تيليجرام يعالجه كدعوة فاشلة («رابط دعوة غير
#   صالح»/لا شيء) = زر ميت يمنع مسار tg://user?id الأفضل؛ الحقل يبقى
#   مُبنىً للتوافق واللوج فقط ولا يُختار أبداً.
# * الحد المتبقي الموثق: tg://user?id يفتح الملف/المحادثة لدى من يشترك
#   مع المرسل في مجموعة (العميل يعرف هويته) — قيد تيليجرام لا بديل
#   له بلا username (خصوصية المنصة، لا اختلاق روابط).
# ═══════════════════════════════════════════════════════════════════════
BOT_NAME_LINE = "B_Bot"  # توقيع تاريخي — echo guard فقط (ليس في البطاقات الجديدة)
CARD_NAME_PREFIX = "👤 "          # v14.9.3: السطر الأول للبطاقة
SENDER_LABEL = CARD_NAME_PREFIX   # قاعدة إزاحة كيان الاسم (توافق المُستدعين)
SENDER_ID_LABEL = "المرسل : "     # سطر معرف المرسل (صيغة الصورة المرجعية)
CHAT_ID_LABEL = "المحادثة : "     # v17.2: سطر معرف المجموعة/القناة المصدر
MSG_TEXT_LABEL = "نص الرساله :"   # صيغة الصورة المرجعية حرفياً
MSG_LINK_LABEL = "رابط الرساله : "  # سطر رابط الرسالة (حقيقي فقط)
SENDER_DASH = " — "               # توقيع تاريخي — اختبارات/توافق فقط
ID_UNKNOWN_TEXT = "غير معروف"     # بلا معرف حقيقي — لا اختلاق

# ══ v17.4 (طلب المالك — قالب التنبيه الأدنى): رسالة وسائط/نص فارغ ══
# تيليجرام يرفض رسالة فارغة؛ الوصف الواضح الصادق هو الآلية المعتمدة —
# لا تنبيه فارغ ولا تعطّل للنظام. النوع يُشتق من media_type عند توفره.
MEDIA_ONLY_PLACEHOLDER = "📎 رسالة وسائط بلا نص"
_MEDIA_BODY_ICONS = {"photo": "📷", "document": "📄", "webpage": "🔗", "other": "📎"}
_MEDIA_BODY_NAMES = {"photo": "صورة", "document": "مرفق", "webpage": "رابط", "other": "وسائط"}

# ═══════════════════════════════════════════════════════════════════════
# ══ v17.8 — توحيد تصميم التنبيهات: اتجاه عربي RTL (طلب المالك) ══
# ═══════════════════════════════════════════════════════════════════════
# الحدود الصادقة (مواصفة المالك §9): Bot API لا يسمح بفرض محاذاة يمينية
# حقيقية لفقاعة الرسالة ولا بموضعها على الشاشة — أفضل ما داخل حدود
# تيليجرام هو تثبيت «الاتجاه الأساسي» لكل سطر عربي بمحرف الاتجاه غير
# المرئي RLM (U+200F) فيبدأ النص العربي من اليمين وتحاذى الفقاعة يميناً
# عند العرض (سلوك العملاء للأسطر RTL). قواعد إلزامية:
#   * المحرف يُضاف في بداية السطر حصراً — صفر تغيير في المحتوى الظاهر:
#     الروابط والمعرفات والأرقام والنصوص داخل السطر بقيمها الحرفية.
#   * الأسطر الإنجليزية/الرقمية الصرفة تبقى كما هي (اتجاهها الطبيعي LTR).
#   * معالج مركزي واحد (apply_alert_rtl_layout) تستهلكه كل مسارات البناء —
#     لا محارف اتجاه عشوائية ولا منطق اتجاه مكرر في ملفات متعددة.
RTL_MARK = "\u200f"  # RIGHT-TO-LEFT MARK

# نطاقات الحروف القوية RTL (عربي/عبراني + أشكال العرض العربية)
_RTL_STRONG_RE = re.compile(
    r"[\u0590-\u05FF\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
# نطاقات الحروف القوية LTR (لاتيني أساسي + ممتد + يوناني + سيريلي)
_LTR_STRONG_RE = re.compile(r"[A-Za-z\u00C0-\u024F\u0370-\u03FF\u0400-\u04FF]")


def _line_first_strong(line: str) -> Optional[str]:
    """اتجاه أول حرف قوي في السطر (heuristic أول-قوي UAX #9 مبسّط):
    المحايدات (مسافات/ترقيم/أرقام/إيموجي/محارف تهيئة) تُتخطى — أول حرف
    عربي/عبراني → rtl، أول حرف لاتيني/يوناني/سيريلي → ltr، بلا حرف قوي → None."""
    try:
        for ch in line:
            if _RTL_STRONG_RE.match(ch):
                return "rtl"
            if _LTR_STRONG_RE.match(ch):
                return "ltr"
    except Exception:
        return None
    return None


def _rtl_enabled() -> bool:
    """علم ALERT_RTL_FORMAT (افتراضي true) — استيراد كسول: لا دورة
    استيراد، والفشل يرجع الافتراضي المُفعّل (فشل-آمن)."""
    try:
        from config import CFG  # noqa: PLC0415 — كسول عمداً
        return bool(getattr(CFG, "ALERT_RTL_FORMAT", True))
    except Exception:
        return True


def apply_alert_rtl_layout(
    text: Any, *, stats_out: Optional[Dict[str, int]] = None
) -> str:
    """v17.8 — المعالج المركزي الموحد لاتجاه نص التنبيه (كل المسارات).

    * كل سطر يبدأ أول حروفه القوية عربياً يُسبق بمحرف RLM غير المرئي —
      يعرض تيليجرام السطر RTL بمحاذاة يمينية قدر إمكانات المنصة.
    * الأسطر الإنجليزية/الرقمية الصرفة تبقى كما هي حرفياً (بلا علامات).
    * صفر تغيير في المحتوى الظاهر: المحرف في بداية السطر حصراً — الروابط
      والمعرفات والأرقام داخل السطر تبقى بقيمها الحرفية إطلاقاً.
    * idempotent: سطر مثبت من تمريرة سابقة لا يُضاعف محرفه.
    * فشل-آمن: أي خطأ يعيد النص الأصلي كما هو + عداد rtl_format_errors.
    * stats_out: dict اختياري يُملأ بـ {"lines": عدد الأسطر المثبتة}.
    """
    try:
        raw = str(text if text is not None else "")
        if not raw or not raw.strip():
            if stats_out is not None:
                stats_out["lines"] = 0
            return raw
        if not _rtl_enabled():
            # العلم المغلق = سلوك v17.7 حرفياً (بلا معالجة ولا عدادات)
            if stats_out is not None:
                stats_out["lines"] = 0
            return raw
        marked = 0
        out_lines: List[str] = []
        for ln in raw.split("\n"):
            if ln.startswith(RTL_MARK):
                out_lines.append(ln)  # مثبت من تمريرة سابقة — لا تكرار
                continue
            if _line_first_strong(ln) == "rtl":
                out_lines.append(RTL_MARK + ln)
                marked += 1
            else:
                out_lines.append(ln)
        result = "\n".join(out_lines)
        if stats_out is not None:
            stats_out["lines"] = marked
        try:
            metric_inc("rtl_messages_processed")
            if marked:
                metric_inc("rtl_lines_marked", marked)
        except Exception:
            pass
        return result
    except Exception:
        try:
            metric_inc("rtl_format_errors")
        except Exception:
            pass
        try:
            return str(text or "")
        except Exception:
            return ""


def strip_alert_direction_marks(text: Any) -> str:
    """إزالة محارف الاتجاه المضافة (RLM وأسرته) — للتوافق والاختبارات
    ومطابقة البصمة. لا تُستخدم في بناء نص التنبيه إطلاقاً."""
    try:
        return re.sub(
            r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", str(text or "")
        )
    except Exception:
        return str(text or "")


# v17.4: نص القالب يُرسل عبر parse_mode="html" في كل المسارات الحالية —
# نفس خرائط التهراب في config.HTML_ESCAPE (لا استيراد دائري).
_HTML_ESCAPE_MAP = str.maketrans({'"': "&quot;", "&": "&amp;", "<": "&lt;", ">": "&gt;"})


def escape_alert_body(text: Any) -> str:
    """تهريب HTML لنص جسم التنبيه — نفس خرائط config.InputSanitizer."""
    try:
        return str(text or "").translate(_HTML_ESCAPE_MAP)
    except Exception:
        return ""


def resolve_alert_body_text(message_text: Any, media_type: Any = None) -> str:
    """v17.4 — جسم التنبيه: النص الأصلي كما ورد حرفياً (عربي/إنجليزي/أرقام/
    رموز/أسطر)؛ بلا نص (رسالة وسائط أو نص فارغ) → وصف واضح صادق بدل تنبيه
    فارغ مرفوض من تيليجرام — بلا اختلاق محتوى وبلا تعطيل للنظام."""
    try:
        raw = str(message_text or "")
    except Exception:
        raw = ""
    if raw.strip():
        return raw
    _mt = str(media_type or "").strip().lower()
    if _mt in _MEDIA_BODY_NAMES:
        return f"{_MEDIA_BODY_ICONS[_mt]} رسالة {_MEDIA_BODY_NAMES[_mt]} بلا نص"
    return MEDIA_ONLY_PLACEHOLDER


def build_username_suffix(username: Any = None) -> str:
    try:
        u = str(username or "").strip().lstrip("@")
    except Exception:
        return ""
    if not u or not _is_valid_username(u):
        return ""
    return f"{SENDER_DASH}@{u}"


def build_username_suffix_linked(username: Any = None, url: Any = None) -> str:
    try:
        u = str(username or "").strip().lstrip("@")
        link = str(url or "").strip()
    except Exception:
        return ""
    if not u or not _is_valid_username(u):
        return ""
    if not (link.startswith("https://") or link.startswith("http://")
            or link.startswith("tg://")):
        return ""
    return f'{SENDER_DASH}<a href="{link}">@{u}</a>'


_USER_ID_CAPABLE_TYPES = frozenset({"user", "bot", "assumed_user"})


def _is_truthy(value: Any) -> bool:
    if value is True:
        return True
    if value is False or value is None:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) == 1
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return False


_CONTACT_METRICS: Dict[str, int] = defaultdict(int)

_METRIC_KEYS = (
    "sender_resolution_success",
    "sender_resolution_failure",
    "username_available",
    "user_id_fallback",
    "temporary_link_used",      # v14.5.2
    "phone_fallback",            # v14.5.2
    "openmessage_fallback",      # v14.5.2
    "clickable_sender_success",
    "clickable_sender_failure",
    "contact_button_success",
    "contact_button_failure",
    "name_N1", "name_N2", "name_N3", "name_N4", "name_N5",
    "tier_T1", "tier_T2", "tier_T3", "tier_T4", "tier_T5",
    "contact_B1", "contact_B2", "contact_B3", "contact_B4", "contact_B5",
    "view_V1", "view_V2", "view_V3", "view_V4",
    # ══ v17.0.0: تصنيف اللوج الجديد (مواصفة الخطوة 4) ══
    "contact_username", "contact_openmessage", "contact_callback",
    # ══ v17.6: المساران المتبقيان من عقد اللوج الموحد — بدون هما لا تُحسب
    # مقاييس تغطية «مراسلة» عبر MTProto-first (T6) وغياب أي مسار ══
    "contact_user_id", "contact_none",
    "group_link_public", "group_link_private", "group_link_topic",
    "group_link_fallback",
    "reply_fix_success", "reply_fix_failure", "reply_fix_skipped",
    "user_buttons_dropped",
    # ══ v15.0: استباقية أزرار التنبيهات ══
    "membership_precheck_run",      # فحوصات العضوية الاستباقية قبل الإرسال
    "membership_precheck_heal",     # مرات فقدان العضوية المكتشفة → إصلاح فوري
    "t5_buttons_delivered",         # تنبيهات سلّم T5 (MTProto البوت) بأزرار فعلية
    # ══ v16.4.0: ضمان الزرين — MTProto أولاً لمرسل بلا username ══
    "mtproto_first_delivered",      # تنبيهات T6 — الزران معاً بلا فشل Bot API
    "tier_T6",                      # عداد سلّم T6 (MTProto أولاً)
    # ══ v17.7: الخوارزمية اللحظية للهوية (طلب المالك) ══
    "realtime_resolve_runs",        # مرات تشغيل الحل اللحظي قبل بناء الأزرار
    "realtime_resolve_found",       # مرات العثور على مرسل كامل (غير min)
    "realtime_resolve_usernames",   # مجموع اليوزرات النشطة الصالحة المستخرجة لحظياً
    "realtime_resolve_username_btn", # تنبيهات صار زر «مراسلة» فيها t.me بفضل الحل اللحظي
    # ══ v17.8: توحيد تصميم التنبيهات — اتجاه RTL (طلب المالك) ══
    "rtl_messages_processed",       # تنبيهات مُعالجة بالمعالج المركزي RTL
    "rtl_lines_marked",             # مجموع أسطر عربية ثُبّت اتجاهها RLM
    "rtl_format_errors",            # فشل معالجة الاتجاه (النص يمر كما هو)
)


def metric_inc(name: str, by: int = 1) -> None:
    try:
        if name in _METRIC_KEYS:
            _CONTACT_METRICS[name] += int(by)
    except Exception:
        pass


def get_contact_metrics_snapshot() -> Dict[str, Any]:
    snap: Dict[str, Any] = {"enabled": True, "version": __version__}
    for key in _METRIC_KEYS:
        snap[key] = int(_CONTACT_METRICS.get(key, 0))
    return snap


def utf16_len(value: str) -> int:
    try:
        return len(value.encode("utf-16-le")) // 2
    except Exception:
        return len(value or "")


def build_display_name(
    first_name: Any = None,
    last_name: Any = None,
    username: Any = None,
    user_id: Any = 0,
    display: Any = None,
) -> str:
    if display and str(display).strip():
        return str(display).strip()
    full = f"{first_name or ''} {last_name or ''}".strip()
    if full:
        return full
    uname = _clean_username(username)
    if uname:
        return uname
    return "مرسل غير محدد"


@dataclass(slots=True)
class ContactTarget:
    user_id: int = 0
    username: Optional[str] = None
    usernames: Optional[List[str]] = None
    display_name: str = ""
    sender_type: str = "none"
    username_url: Optional[str] = None
    user_id_url: Optional[str] = None
    openmessage_url: Optional[str] = None
    # v14.5.2: مسارات HTTPS إضافية تعمل حتى بلا username
    phone_url: Optional[str] = None
    # v14.7.0: temporary_link_url أُوقفت — contacts.exportContactToken لا
    # يقبل أي وسيط في Telethon 1.45 (TypeError دائماً — 77/77 فشل في
    # الإنتاج)، وحتى لو نجح فالرابط يعود لحساب المراقب نفسه لا للمرسل
    # (تسريب حساب). الحقل محفوظ للتوافق الخلفي فقط — لا يُختار أبداً.
    temporary_link_url: Optional[str] = None
    selected_url: Optional[str] = None
    target_type: str = "none"
    resolution_status: str = "failed"
    reasons: List[str] = field(default_factory=list)

    @property
    def reachable(self) -> bool:
        return bool(self.selected_url)

    def to_log_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id or None,
            "username": self.username,
            "display_name": self.display_name,
            "sender_type": self.sender_type,
            "selected_url": self.selected_url,
            "target_type": self.target_type,
            "targets_available": ",".join(
                [k for k, v in (
                    ("username", self.username_url),
                    ("temporary", self.temporary_link_url),
                    ("phone", self.phone_url),
                    ("openmessage", self.openmessage_url),
                    ("user_id", self.user_id_url),
                ) if v]
            ) or "none",
            "resolution_status": self.resolution_status,
            "reasons": ",".join(self.reasons) or "-",
        }


def resolve_contact_target(
    sender_id: Any = 0,
    username: Any = None,
    usernames: Any = None,
    first_name: Any = None,
    last_name: Any = None,
    display: Any = None,
    sender_type: Any = "",
    is_bot: Any = None,
    is_deleted: Any = None,
    phone: Any = None,                       # v14.5.2: NEW
    temporary_link_url: Optional[str] = None, # v14.5.2: NEW
) -> ContactTarget:
    """
    يبني ContactTarget من بيانات المرسل الملتقطة — **بلا أي I/O**.
    """
    started = time.perf_counter()
    reasons: List[str] = []
    try:
        sid = int(sender_id or 0)
    except Exception:
        sid = 0
    if sid < 0:
        reasons.append("negative_sender_id")
        sid = 0

    uname = _clean_username(username) or None
    all_unames: Optional[List[str]] = None
    if not uname and usernames:
        try:
            for ru in (usernames or []):
                name = ru if isinstance(ru, str) else getattr(ru, "username", None)
                clean = _clean_username(name)
                if clean and _is_valid_username(clean):
                    uname = clean
                    break
        except Exception:
            pass
    if uname and not _is_valid_username(uname):
        reasons.append("invalid_username_shape")
        uname = None
    if uname:
        all_unames = [uname]
        try:
            for ru in (usernames or []):
                name = ru if isinstance(ru, str) else getattr(ru, "username", None)
                clean = _clean_username(name)
                if clean and clean != uname and clean not in all_unames:
                    all_unames.append(clean)
        except Exception:
            pass

    st = str(sender_type or "").strip().lower()
    if st in ("", "unknown", "none"):
        st = "assumed_user" if sid else "none"
    if _is_truthy(is_deleted):
        st = "deleted"
    elif st in ("user", "assumed_user") and _is_truthy(is_bot):
        st = "bot"
    if st == "channel":
        reasons.append("channel_sender_no_user_id")

    # ── المسارات المتاحة ──
    # v17.2 (الميزة الإلزامية): الروابط عبر الدالة المركزية الوحيدة
    # build_sender_contact_url — username صالح → t.me؛ بلا username →
    # tg://user?id؛ بيانات ناقصة → None (لا روابط وهمية).
    username_url = _central_contact_url(None, uname) if uname else None

    # v14.7.0: طبقة temporary_link أزيلت من المسار — الطلب نفسه يرفع
    # TypeError في Telethon 1.45 (requests بلا وسائط) والرابط الناتج
    # (لو نجح) يعود لحساب المراقب لا للمرسل. الحقل يبقى للتوافق الخلفي
    # ويُحفظ كما هو إن مُرّر لكنه لا يدخل سلسلة الاختيار أبداً.
    temp_url: Optional[str] = None
    if temporary_link_url:
        _t = str(temporary_link_url).strip()
        if _t.startswith("https://t.me/"):
            temp_url = _t

    # v14.5.2: phone → https://t.me/+<phone> (HTTPS، يعمل بلا username).
    phone_url: Optional[str] = _build_phone_url(phone) if phone else None

    # openmessage: مقيَّد بنفس قيد user_id_url (لا للقنوات/المحذوفين).
    openmessage_url = (
        f"tg://openmessage?user_id={sid}"
        if (sid and st in _USER_ID_CAPABLE_TYPES)
        else None
    )
    # v17.2: tg://user?id عبر الدالة المركزية الوحيدة (sender_id حقيقي > 0).
    user_id_url = (
        _central_contact_url(sid, None)
        if (sid and st in _USER_ID_CAPABLE_TYPES)
        else None
    )

    # ── الاختيار (v16.5.0): username > user_id > openmessage ──
    # v16.5.0: مسار phone أُزيل من الاختيار — https://t.me/+{digits} تصادم
    # شكلي مع رابط الدعوة t.me/+{hash}؛ تيليجرام يعالجه كدعوة فاشلة = زر
    # ميت لا يفتح المحادثة ويمنع tg://user?id الأفضل. الحقل يبقى للتوافق
    # واللوج فقط ولا يدخل سلسلة الاختيار أبداً.
    # v14.7.0: tg://user?id={sid} يُختار قبل tg://openmessage —
    # openmessage مخطط تيليجرام-ديسكتوب فقط (ميت على Android/iOS —
    # 74 زراً ميتاً في الإنتاج)، بينما tg://user?id مخطط موثّق تدعمه
    # كل العملاء حين تعرف هوية المرسل؛ ورفض Bot API له (خصوصية)
    # مُعالَج بسلامة كاملة (إعادة إرسال بلا زر مراسلة + ذاكرة سلبية
    # + رابط اسم يتحول لرابط الرسالة المصدر).
    # ══ v17.9 (الصيغة الحصرية من المالك): openmessage أولاً ══
    # selected_url/target_type يعكسان الزر الفعلي المُرسل في كل تنبيه
    # (tg://openmessage?user_id={USER_ID} بالمعرّف الحقيقي) — الإيصالات
    # واللوج صادقة مع زر «مراسلة». tg://user?id= لا يُختار أبداً بدلاً
    # منها؛ username_url/user_id_url يبقيان حقول بيانات للتوافق واللوج
    # ولا يدخلان الاختيار إلا عند غياب معرّف المستخدم كلياً.
    if openmessage_url:
        selected_url, target_type = openmessage_url, "openmessage"
    elif username_url:
        selected_url, target_type = username_url, "username"
    elif user_id_url:
        selected_url, target_type = user_id_url, "user_id"
    else:
        selected_url, target_type = None, "none"

    if uname:
        metric_inc("username_available")
    if target_type == "user_id":
        metric_inc("user_id_fallback")
    if target_type == "temporary_link":
        metric_inc("temporary_link_used")
    if target_type == "openmessage":
        metric_inc("openmessage_fallback")

    if selected_url:
        status = "resolved"
        metric_inc("sender_resolution_success")
    elif sid or uname:
        status = "partial"
        metric_inc("sender_resolution_failure")
        if not reasons:
            reasons.append("no_reachable_target")
    else:
        status = "failed"
        metric_inc("sender_resolution_failure")
        if not reasons:
            reasons.append("no_sender_identity")

    target = ContactTarget(
        user_id=sid,
        username=uname,
        usernames=all_unames,
        display_name=build_display_name(first_name, last_name, uname, sid, display),
        sender_type=st,
        username_url=username_url,
        user_id_url=user_id_url,
        openmessage_url=openmessage_url,
        phone_url=phone_url,
        temporary_link_url=temp_url,
        selected_url=selected_url,
        target_type=target_type,
        resolution_status=status,
        reasons=reasons,
    )
    try:
        logger.debug(
            f"contact_target resolved in {(time.perf_counter() - started) * 1000:.2f}ms | "
            + " ".join(f"{k}={v}" for k, v in target.to_log_dict().items())
        )
    except Exception:
        pass
    return target


def validate_contact_target(target: Optional[ContactTarget]) -> Tuple[bool, str]:
    if target is None:
        return False, "no_target"
    if target.sender_type in ("channel", "deleted", "none") and not target.username_url:
        return False, f"sender_type_{target.sender_type}_not_linkable"
    if not (target.display_name or "").strip():
        return False, "no_display_name"
    if not target.selected_url:
        return False, "no_reachable_target"
    # v14.5.2: مسموح أيضاً tg://openmessage? (احتياطي أخير قد يقبله Bot API
    # أو يُرفض — alert_bot يعالجه بالـsanitize).
    if not (
        target.selected_url.startswith("https://t.me/")
        or target.selected_url.startswith("tg://user?id=")
        or target.selected_url.startswith("tg://openmessage?")
    ):
        return False, "unknown_url_shape"
    if MessageEntityTextUrl is None:
        return False, "entity_class_unavailable"
    return True, ""


def build_alert_entity_pack(
    display_name: str,
    message_text: str,
    target: Optional[ContactTarget],
    *,
    rule_tag: Optional[str] = None,
    plain_budget: int = 3800,
    name_url_override: Optional[str] = None,
    sender_id: Any = 0,
    msg_link: Optional[str] = None,
    header_name: Optional[str] = None,
    chat_id: Any = None,
    media_type: Any = None,
    name_line: Optional[str] = None,
) -> Dict[str, Any]:
    """يبني نص البطاقة — مواصفة «بطاقة التنبيه» v18.4.0 (بطاقة الأعضاء):

        أحمد الزهراني (كذاب)        ← سطر الاسم عند تمرير name_line فقط
        {النص الأصلي كما ورد حرفياً}

    * العناصر المحذوفة نهائياً من نص التنبيه: ترويسة إيموجي،
      «نص الرساله :»، «رابط الرساله :»، الرابط كنص ظاهر، معرف المرسل،
      أسماء قنوات التنبيهات (S_boot/B_Bot)، «🏷 قاعدة:» — وأي ترويسة
      أو تسمية أخرى.
    * v18.4.0: name_line (سطر اسم بطاقة الأعضاء من build_alert_html —
      «member_name_line») يُعالج بنفس المعالج المركزي ثم يُلحق أعلى الجسم
      كي تبقى بطاقة الأعضاء سطرين على كل المسارات (Bot API وMTProto/T5)
      حرفياً. غيابه (مستدعو v17.4 القدامى) = جسم حصراً — توافق خلفي.
    * البيانات تبقى داخلياً عاملة: sender_id/username/روابط المراسلة
      والرسالة/chat_id/msg_id — في الأزرار وقاعدة البيانات واللوج.
    * display_name/rule_tag/name_url_override/sender_id/msg_link/header_name
      بقيت في التوقيع لتوافق المستدعين — لم تعد تُكوّن نصاً ظاهراً.
    * النص المُعاد مُهرَّب HTML (parse_mode="html" في كل المسارات الحالية
      لأن formatting_entities=None دائماً بعد إزالة مرساة الاسم).
    """
    del display_name, rule_tag, name_url_override, sender_id, msg_link, header_name, chat_id
    raw = resolve_alert_body_text(message_text, media_type)
    # ══ v17.8: اتجاه RTL الموحد — على النص الخام قبل التهراب والقص (حتى
    # يكون كشف أول-قوي على المحارف الأصلية) وبنفس المعالج المركزي لمسار
    # Bot API — القالب موحد بين المسارين حرفياً.
    raw = apply_alert_rtl_layout(raw)
    if len(raw) > max(64, int(plain_budget)):
        raw = raw[: max(64, int(plain_budget)) - 1].rstrip() + "…"

    plain_text = escape_alert_body(raw)
    # ══ v18.4.0: سطر الاسم يُعالج بنفس خط المعالجة (RTL ثم escape) ويُلحق
    # أعلى الجسم — تطابق حرفي مع نص مسار Bot API (سطرا الاسم والجسم).
    # apply_alert_rtl_layout idempotent — سطر مُثبّت من المستدعِ لا يتضاعف.
    _nl = str(name_line or "").strip()
    if _nl:
        plain_text = escape_alert_body(apply_alert_rtl_layout(_nl)) + "\n" + plain_text

    # v17.4: بلا مرساة اسم في القالب → لا كيانات formatting إطلاقاً
    # (clickable=False صادق — النقر يأتي من الأزرار المرفقة لا من النص).
    entities: List[Any] = []

    return {
        "plain_text": plain_text,
        "formatting_entities": entities or None,
        "clickable": False,
    }


def log_sender_resolution(
    target: Optional[ContactTarget],
    *,
    message_id: Any = None,
    chat_id: Any = None,
    sender_id: Any = None,
    resolution: str = "event",
    clickable: Optional[bool] = None,
    contact_button: Optional[bool] = None,
) -> None:
    try:
        t = target or ContactTarget()
        fields = [
            f"[SENDER] message_id={message_id if message_id is not None else '-'}",
            f"chat_id={chat_id if chat_id is not None else '-'}",
            f"sender_id={sender_id if sender_id is not None else (t.user_id or '-')}",
            f"username={t.username or 'None'}",
            f"display_name={t.display_name or '-'}",
            f"resolution={resolution}",
            "user_id_target=" + ("AVAILABLE" if t.user_id_url else "UNAVAILABLE"),
            "openmessage_target=" + ("AVAILABLE" if t.openmessage_url else "UNAVAILABLE"),
            # v14.5.2: مسارات جديدة في اللوج
            "phone_target=" + ("AVAILABLE" if t.phone_url else "UNAVAILABLE"),
            "temporary_target=" + ("AVAILABLE" if t.temporary_link_url else "UNAVAILABLE"),
            f"selected_target={t.target_type}",
        ]
        if clickable is not None:
            fields.append("clickable_name=" + ("SUCCESS" if clickable else "FAILED"))
        if contact_button is not None:
            fields.append("contact_button=" + ("SUCCESS" if contact_button else "FAILED"))
        fields.append(f"status={t.resolution_status}")
        if t.reasons:
            fields.append(f"reason={t.reasons[0]}")
        line = " ".join(fields)
        if clickable is False:
            logger.warning(line)
        else:
            logger.info(line)
    except Exception:
        pass
