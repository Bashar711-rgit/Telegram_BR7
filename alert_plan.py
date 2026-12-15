#!/usr/bin/env python3
"""
alert_plan.py — مخطط التنبيه (مواصفة المالك §3 — الحزمة ب)
==========================================================

منطق خالص بلا I/O ولا شبكة ولا async — يُبنى منه AlertSpec وما يتفرع
منه من مرشّحي الأزرار ومدقّق الروابط ومصنّف أخطاء Bot API. يعتمده:

* alert_delivery.py (حزمة ج) — نقطة دخول deliver_alert واحدة.
* الـshadow mode (ALERT_DELIVERY_V2=shadow) — يسجّل ماذا كان سيفعل
  المحرك الجديد بجانب المسار القديم بلا إرسال.

المرجعية (قاعدة «اتبع الشيفرة التي تعمل»):
* صيغ الروابط = message_context.py (المصدر الوحيد لروابط تيليجرام).
* سلّم المرسل الأساسي = contact_candidates في message_context.
* GENERIC_BUTTON_ERRORS = alert_bot.py:285.
* مدقّق الأزرار الفعلي على السلك = unified_alerts.card.is_safe_button_url.

المصنف يجيب عن «لماذا فشل الإرسال؟» بصنف مقروء آلياً — والمرشّحون
يحملون reach_class (universal/direct_id/member_only/...) الذي يحدد
لمن يعمل الزر فعلاً في القناة الهدف (مواصفة §4 ر1).

v17.5 — إضافي فقط: لا يحذف ولا يعدّل أي سلوك قائم؛ كل الاستهلاك
خلف أعلام config (§9).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

__version__ = "17.5.0"

# ═══════════════════════════════════════════════════════════════════
# مدقّق الروابط الصارم (مواصفة §3 ب4) — قبل أي إرسال
# ═══════════════════════════════════════════════════════════════════

# username لصيغة https://t.me/<username> — مواصفة ب4 حرفياً {3,31}
_PLAN_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")

_T_ME_USER_RE = re.compile(r"^https://t\.me/([A-Za-z][A-Za-z0-9_]{3,31})$")
# رابط رسالة داخل مصدر عام — الصيغة المرجعية للزر «عرض الرسالة»/«👤 عبر
# الرسالة»: t.me/<u>/<mid> أو t.me/<u>/<topic>/<mid> (General=1 بلا معامل)
_T_ME_PUBLIC_MSG_RE = re.compile(r"^https://t\.me/([A-Za-z][A-Za-z0-9_]{3,31})(/\d+){0,2}$")
_T_ME_C_RE = re.compile(r"^https://t\.me/c/(\d+)(/\d+){0,2}$")
_TG_USER_RE = re.compile(r"^tg://user\?id=(\d+)$")
_T_ME_INVITE_RE = re.compile(r"^https://t\.me/\+([A-Za-z0-9_-]{10,64})$")
_JOINCHAT_RE = re.compile(r"^https://t\.me/joinchat/([A-Za-z0-9_-]{10,64})$")
# إضافات موثقة (worklog): الصيغ البديلة التي ينتجها message_context.py فعلاً
# (fallback BUTTON_URL_INVALID) و is_safe_button_url يقبلها على السلك منذ v17.
_TG_RESOLVE_RE = re.compile(r"^tg://resolve\?domain=([A-Za-z][A-Za-z0-9_]{3,31})(&post=\d+)?(&topic=\d+)?$")
_TG_PRIVATEPOST_RE = re.compile(r"^tg://privatepost\?channel=(\d+)(&post=\d+)?(&topic=\d+)?$")
_TG_OPENMESSAGE_RE = re.compile(r"^tg://openmessage\?user_id=(\d+)$")

_REJECT_BAD_SHAPE = "bad_shape"
_REJECT_TOO_LONG = "too_long"
_REJECT_EMPTY = "empty"


def _max_url_len() -> int:
    try:
        from config import CFG
        return max(64, int(getattr(CFG, "ALERT_BUTTON_URL_MAX_LEN", 512) or 512))
    except Exception:
        return 512


def validate_button_url(url: Any) -> Tuple[bool, str]:
    """مدقّق الروابط الصارم (مواصفة §3 ب4).

    الصيغ المسموحة:
      * https://t.me/<username>   (username يطابق [A-Za-z][A-Za-z0-9_]{3,31})
      * https://t.me/c/\\d+(/\\d+){0,2}
      * tg://user?id=\\d+
      * https://t.me/+<invite> | https://t.me/joinchat/<invite>
    + الصيغ البديلة الموثقة للبديل BUTTON_URL_INVALID (tg://resolve?
      domain، tg://privatepost، tg://openmessage) — المنتَجة فعلاً من
      message_context.py والمقبولة في بوابة is_safe_button_url.

    أي رابط يفشل يُستبعد من الترشيح مع السبب (بلا تخمين).
    """
    u = str(url or "").strip()
    if not u:
        return (False, _REJECT_EMPTY)
    if len(u) > _max_url_len():
        return (False, _REJECT_TOO_LONG)
    for rx in (
        _T_ME_USER_RE, _T_ME_PUBLIC_MSG_RE, _T_ME_C_RE, _TG_USER_RE,
        _T_ME_INVITE_RE, _JOINCHAT_RE, _TG_RESOLVE_RE, _TG_PRIVATEPOST_RE,
        _TG_OPENMESSAGE_RE,
    ):
        if rx.match(u):
            return (True, "")
    return (False, _REJECT_BAD_SHAPE)


def clean_candidate_username(value: Any) -> str:
    """تنظيف مرشّح username (@/مسافات) — نفس قواعد message_context."""
    raw = str(value or "").strip().lstrip("@").strip()
    return raw or ""


# ═══════════════════════════════════════════════════════════════════
# صنف الأخطاء (مواصفة §3 ب5) — جدول مثبّت بالاختبارات لا يُخمَّن
# ═══════════════════════════════════════════════════════════════════

CLASS_USER_BUTTON = "USER_BUTTON"
CLASS_URL_BUTTON = "URL_BUTTON"
CLASS_MARKUP_GENERIC = "MARKUP_GENERIC"
CLASS_PARSE_ENTITIES = "PARSE_ENTITIES"
CLASS_NOT_MEMBER = "NOT_MEMBER"
CLASS_RATE_LIMIT = "RATE_LIMIT"
CLASS_TRANSIENT = "TRANSIENT"
CLASS_PERMANENT = "PERMANENT"

# نفس ثوابت alert_bot (مُعادة هنا بلا استيراد دائري — النصوص مثبّتة باختبار)
_BUTTON_USER_INVALID = "BUTTON_USER_INVALID"
_BUTTON_USER_PRIVACY = "BUTTON_USER_PRIVACY_RESTRICTED"
_BUTTON_URL_INVALID = "BUTTON_URL_INVALID"
_GENERIC_BUTTON_ERRORS = (
    "BUTTON_DATA_INVALID",
    "BUTTON_TYPE_INVALID",
    "BUTTON_TEXT_INVALID",
    "REPLY_MARKUP_INVALID",
)
_NOT_MEMBER_MARKERS = (
    "not a member",
    "bot was kicked",
    "bot was blocked",
    "chat not found",
    "bot is not a member",
    "have no rights to send",
)
_TRANSIENT_MARKERS = (
    "timeout",
    "timed out",
    "network",
    "connection",
    "bad gateway",
    "internal server error",
    "service unavailable",
    "gateway timed out",
)

# أولوية الفحص (الأسبقية — مثبتة بجدول اختبارات test_alert_planner.py):
#   429(رقمي) → USER_BUTTON → URL_BUTTON → MARKUP_GENERIC →
#   PARSE_ENTITIES → NOT_MEMBER → RATE_LIMIT(نص) → TRANSIENT → PERMANENT
_ERROR_PRIORITY: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (CLASS_USER_BUTTON, (_BUTTON_USER_INVALID, _BUTTON_USER_PRIVACY)),
    (CLASS_URL_BUTTON, (_BUTTON_URL_INVALID,)),
    (CLASS_MARKUP_GENERIC, _GENERIC_BUTTON_ERRORS),
    (CLASS_PARSE_ENTITIES, ("can't parse entities",)),
    (CLASS_NOT_MEMBER, _NOT_MEMBER_MARKERS),
    (CLASS_RATE_LIMIT, ("too many requests", "flood")),
    (CLASS_TRANSIENT, _TRANSIENT_MARKERS),
)


def classify_send_error(status: Any = None, description: Any = None) -> Tuple[str, str]:
    """يحوّل وصف Bot API إلى صنف مقروء آلياً (مواصفة §3 ب5).

    يعيد (class, matched_marker). الأسبقية مثبتة بجدول الاختبارات.
    """
    desc = str(description or "").lower()
    try:
        status_int = int(status)
    except (TypeError, ValueError):
        status_int = 0
    if status_int == 429:
        return (CLASS_RATE_LIMIT, "status_429")
    if 500 <= status_int <= 599:
        return (CLASS_TRANSIENT, f"status_{status_int}")
    if not desc:
        return (CLASS_PERMANENT, "no_description")
    for cls, markers in _ERROR_PRIORITY:
        for marker in markers:
            if marker and marker.lower() in desc:
                return (cls, marker)
    return (CLASS_PERMANENT, "unmatched")


# ═══════════════════════════════════════════════════════════════════
# AlertSpec (مواصفة §3 ب1) — dataclass غير قابل للتغيير، يُسلسَل JSON
# ═══════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class ChatSpec:
    id: int = 0
    username: str = ""
    title: str = ""
    is_public: bool = False
    invite_link: str = ""
    link_quality: str = "none"  # public | member_only | none | uncertain


@dataclass(frozen=True)
class SenderSpec:
    id: int = 0
    usernames: Tuple[str, ...] = ()
    name: str = ""
    type: str = ""  # user | bot | channel | deleted | anonymous | ""
    access_hash: Optional[int] = None


@dataclass(frozen=True)
class AlertSpec:
    """مواصفة التنبيه القابلة للتسلسل — تُحفظ في alerts.spec_json وتُعاد
    قراءتها للإصلاح/إعادة الإرسال دون إعادة اشتقاق من نص معروض."""
    message_hash: str = ""
    chat: ChatSpec = field(default_factory=ChatSpec)
    sender: SenderSpec = field(default_factory=SenderSpec)
    message_id: int = 0
    topic_id: int = 0
    card_html: str = ""
    card_plain: str = ""
    keyword: str = ""
    analysis_summary: str = ""
    created_ts: float = field(default_factory=time.time)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def from_json(raw: Any) -> Optional["AlertSpec"]:
        try:
            # v18.0.1: تقبل dict مباشرة (get_alert_spec يعيد dict مفكوكاً —
            # json.loads(str(dict)) يفشل لأن repr باقتباسات مفردة) — بدون
            # هذا كان أي صف outbox يملك spec_json يُحوّل لـ None ثم spec
            # افتراضي فارغ بدل المواصفة المحفوظة.
            if isinstance(raw, dict):
                data = raw
            else:
                data = json.loads(str(raw or ""))
            if not isinstance(data, dict):
                return None
            chat = ChatSpec(**{k: v for k, v in (data.get("chat") or {}).items()
                               if k in ChatSpec.__dataclass_fields__})
            sender = SenderSpec(
                **{k: v for k, v in (data.get("sender") or {}).items()
                   if k in SenderSpec.__dataclass_fields__}
            )
            sender = SenderSpec(
                id=int(sender.id or 0),
                usernames=tuple(sender.usernames or ()),
                name=sender.name or "",
                type=sender.type or "",
                access_hash=sender.access_hash,
            )
            known = {f for f in AlertSpec.__dataclass_fields__}
            payload = {k: v for k, v in data.items() if k in known}
            payload["chat"] = chat
            payload["sender"] = sender
            return AlertSpec(**payload)
        except Exception:
            return None


# ═══════════════════════════════════════════════════════════════════
# مرشّحو الأزرار (مواصفة §3 ب2/ب3 + تصحيحات §4 ر1)
# ═══════════════════════════════════════════════════════════════════

REACH_UNIVERSAL = "universal"      # يفتح الوجهة لكل من يرى الزر
REACH_DIRECT_ID = "direct_id"      # tg://user?id — لمن يعرف المرسل مسبقاً فقط
REACH_MEMBER_ONLY = "member_only"  # t.me/c/… أو دعوة — لأعضاء المصدر فقط
REACH_PHONE = "phone"
REACH_OPENMESSAGE = "openmessage"  # Desktop فقط
REACH_NONE = "none"

VIA_MESSAGE_LABEL = "👤 عبر الرسالة"
CONTACT_LABEL = "مراسلة"

# أنواع المرسل التي لا يُبنى لها زر مراسلة مباشر إطلاقاً (مواصفة ب2.3:
# tg://user?id للمستخدمين فقط — لا للقنوات ولا للمحذوفين؛ البوتات
# مستخدمون فعلاً في تيليجرام فتبقى مؤهلة).
_NON_USER_SENDER_TYPES = frozenset({"channel", "deleted", "none", "anonymous"})


@dataclass(frozen=True)
class ButtonCandidate:
    """مرشّح زر واحد — url مُتحقَّق + reach_class + التسمية المرئية."""
    url: str
    label: str
    reach_class: str
    kind: str  # username | selected | tg_user | via_message | invite | group_public | group_private
    note: str = ""

    @property
    def valid(self) -> bool:
        ok, _ = validate_button_url(self.url)
        return ok


def _public_message_url(chat: ChatSpec, message_id: int, topic_id: int) -> Optional[str]:
    """https://t.me/<u>/<topic?/<mid>> — General(1) بلا معامل (message_context)."""
    uname = clean_candidate_username(chat.username)
    if not uname or not _PLAN_USERNAME_RE.match(uname) or int(message_id or 0) <= 0:
        return None
    seg = str(int(message_id))
    if int(topic_id or 0) > 1:
        seg = f"{int(topic_id)}/{seg}"
    return f"https://t.me/{uname}/{seg}"


def _private_message_url(chat_id: int, message_id: int, topic_id: int) -> Optional[str]:
    """https://t.me/c/<inner>/<topic?/<mid>> — inner يُجرد من -100."""
    s = str(int(chat_id or 0))
    if int(message_id or 0) <= 0 or not s.startswith("-100"):
        return None
    inner = s[4:]
    if not inner.isdigit() or int(inner) <= 0:
        return None
    seg = str(int(message_id))
    if int(topic_id or 0) > 1:
        seg = f"{int(topic_id)}/{seg}"
    return f"https://t.me/c/{inner}/{seg}"


def message_link_for(spec: AlertSpec) -> Tuple[Optional[str], str]:
    """رابط الرسالة الأصلية + reach_class له — أساس زر «عرض الرسالة»
    وزر «👤 عبر الرسالة» (مواصفة §4 ر1)."""
    url = _public_message_url(spec.chat, spec.message_id, spec.topic_id)
    if url:
        return (url, REACH_UNIVERSAL)
    url = _private_message_url(spec.chat.id, spec.message_id, spec.topic_id)
    if url:
        return (url, REACH_MEMBER_ONLY)
    return (None, REACH_NONE)


def sender_button_candidates(
    spec: AlertSpec,
    *,
    selected_url: Optional[str] = None,
    selected_kind: str = "",
) -> List[ButtonCandidate]:
    """سلّم مرشّحي زر «مراسلة» — الصيغة الحصرية (v17.9 — مواصفة المالك):

    * صيغة واحدة حصراً للمرسل مستخدم حقيقي:
          tg://openmessage?user_id={USER_ID}
      بالمعرّف الحقيقي الموثّق — بلا اشتراط يوزرنيم، وبلا tg://user?id=
      وبلا t.me/{username} في زر «مراسلة» إطلاقاً، وبلا معرّف BR7 الداخلي.
      (selected_url/selected_kind معلما توافق خلفيان — لا يضيفان مرشّحاً.)
    * «👤 عبر الرسالة» يبقى مرشّحاً تخطيطياً مستقلاً بتسميته الخاصة (ليس
      زر «مراسلة») كما كان — بلا تغيير.
    * كل مرشّح يمر على المدقّق الصارم — الفاشل يُستبعد مع سببه في note.
    """
    del selected_url, selected_kind
    cands: List[ButtonCandidate] = []

    def _add(url: Optional[str], label: str, reach: str, kind: str, note: str = "") -> None:
        u = str(url or "").strip()
        if not u:
            return
        ok, reason = validate_button_url(u)
        if not ok:
            cands.append(ButtonCandidate(url=u, label=label, reach_class=REACH_NONE,
                                         kind=kind, note=f"rejected:{reason}"))
            return
        cands.append(ButtonCandidate(url=u, label=label, reach_class=reach, kind=kind, note=note))

    sender_is_user = (
        int(spec.sender.id or 0) > 0
        and (spec.sender.type or "").lower() not in _NON_USER_SENDER_TYPES
    )
    # v17.9: مراسلة = openmessage حصراً بمعرّف تيليجرام الحقيقي (المعرّف
    # نفسه يُستبدل تلقائياً في الصيغة) — المحذوف/القناة/بلا معرّف لا مرشّح.
    om_url = (
        f"tg://openmessage?user_id={int(spec.sender.id)}" if sender_is_user else None
    )
    _add(om_url, CONTACT_LABEL, REACH_OPENMESSAGE, "openmessage")

    msg_url, msg_reach = message_link_for(spec)
    if msg_url:
        _add(msg_url, VIA_MESSAGE_LABEL, msg_reach, "via_message")
    return cands


def group_button_candidates(spec: AlertSpec) -> List[ButtonCandidate]:
    """سلّم مرشّحي زر المجموعة/الرسالة داخلها (مواصفة §3 ب3):

    invite_link ← https://t.me/<u>/<topic?/<mid>> (universal)
    ← https://t.me/c/<inner>/… (member_only) ← لا شيء.
    ملاحظة موثقة: رابط الدعوة لا يحمل مرجع رسالة — يقود جذر المجموعة.
    """
    cands: List[ButtonCandidate] = []

    def _add(url: Optional[str], reach: str, kind: str, note: str = "") -> None:
        u = str(url or "").strip()
        if not u:
            return
        ok, reason = validate_button_url(u)
        if not ok:
            cands.append(ButtonCandidate(url=u, label="عرض الرسالة", reach_class=REACH_NONE,
                                         kind=kind, note=f"rejected:{reason}"))
            return
        cands.append(ButtonCandidate(url=u, label="عرض الرسالة", reach_class=reach, kind=kind, note=note))

    invite = str(spec.chat.invite_link or "").strip()
    if invite and invite != "#":
        _add(invite, REACH_MEMBER_ONLY, "invite", note="invite_leads_to_group_root")
    msg_url, msg_reach = message_link_for(spec)
    if msg_url:
        kind = "group_public" if msg_reach == REACH_UNIVERSAL else "group_private"
        _add(msg_url, msg_reach, kind)
    return cands


def view_button_decision(spec: AlertSpec, *, mode: str = "fallback") -> Tuple[bool, str]:
    """قرار زر «عرض الرسالة» (مواصفة §3 ب3):

    * fallback (الافتراضي — السلوك الحالي): يظهر فقط حين لا يوجد رابط
      مجموعة (وإلا يغني عنه زر المجموعة).
    * always: ثلاثة أزرار في الصف عند توفر الروابط — يتطلب موافقة
      المالك على التخطيط.
    يعيد (show?, reason).
    """
    msg_url, _reach = message_link_for(spec)
    if not msg_url:
        return (False, "no_message_link")
    group = group_button_candidates(spec)
    has_group = any(c.valid and c.kind in ("group_public", "group_private") for c in group)
    if str(mode or "fallback").lower() == "always":
        return (True, "mode_always")
    if has_group:
        return (False, "group_link_exists")
    return (True, "no_group_link")


def summarize_reach(cands: List[ButtonCandidate]) -> str:
    """ملخص reach للسطر الموحد [DELIVERY] — أول reach_class صالح."""
    for c in cands:
        if c.valid and c.reach_class != REACH_NONE:
            return c.reach_class
    return REACH_NONE
