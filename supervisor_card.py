#!/usr/bin/env python3
"""
supervisor_card.py — بطاقتا التنبيه (v18.4.0 — التوزيع المزدوج الكامل)
=====================================================================

مواصفة «بطاقة التنبيه» (2026-12-17):

* بطاقة الأعضاء (قناة الأعضاء حصراً): سطران وزران —
      أحمد الزهراني (كذاب)
      ابغي حل واجب محاسبة 1 وتسليمه قبل الخميس
      [ مراسلة ]   [ عرض الرسالة ]
  بلا إيموجي ولا وقت ولا حالة ولا رقم طلب ولا حقول إدارية. القوسان
  يظهران فقط عند وجود تصنيف مشرفين، ويخضعان لـ MEMBERS_LABEL_DISPLAY
  (full/soft/off).

* بطاقة المشرفين (قناة المشرفين «الإدارة والمشرفين» — v18.4.1 قرار
  المالك: نسخة واحدة في القناة بدل خاص كل مشرف؛ ADMIN_USER_IDS بقيت
  حوكمة أزرار فقط): القالب الكامل بالإيموجي —
      🛡 طلب #A7K2 · 🟢 جديد · قبل 12ث
      ━━━━━━━━━━━━━━━
      👤 الاسم · @username · 🆔 123456
      🏷 التصنيف: كذاب (@admin1 · قبل 3 أيام)
      ⭐ السمعة 78/100 · 📋 14 طلباً · 🚫 0 حظر
      🕒 أول ظهور: قبل 9 أيام · 🔁 مكرر: لا
      📂 واجب/محاسبة · ثقة 92%
      📍 المصدر: «اسم القروب» · حساب #3
      ⚡ الأداء: وسيط 123ms · p90 456ms (التقاط ← تنبيه)   [v18.7.0 — اختياري]
      🕐 الوصول: 2026-12-17 16:03 بتوقيت الرياض            [v18.8.0 — arrival_ts الحقيقي، وإلا مشتق من age_s]
      ━━━━━━━━━━━━━━━
      💬 نص الرسالة…
      🔑 كلمات: …   🎯 النية: …
      📝 الملاحظة: —   🔒 المستلم: —   🕓 الاستلام: 2026-12-16 14:03
      [ 🎛 لوحة التحكم ]                                    [v18.7.0 — اختياري]
  الحقل بلا بيانات يُكتب «—» أو يُحذف — لا قيم مُختلقة. الأوقات بتوقيت
  الرياض (UTC+3 ثابت — لا توقيت صيفي).

* التصنيف على المرسل (sender_id) لا على الاسم: sender_labels — طالب/
  انتباه/يجب الحذر/كذاب/سارق + إزالة، مع من صنّف ومتى، ويظهر في كل
  طلباته القادمة.

* آلة حالة الطلب: new → claimed → completed (+ deferred/rejected/closed)
  — الاستلام ذرّي (UPDATE WHERE state='new' في DB)، وبعد الإنجاز تبقى
  أزرار السجل/التصنيف/المتقدم مع إعادة الفتح.

* صلاحية الأزرار: 7 أيام من إنشاء البطاقة ثم كل الأزرار ميتة (سجل فقط).

* callback_data صيغتها  sv_<action>[_<key>]_<task_id>  — بحد تيليجرام
  64 بايت (task_id رقمي قصير من جدول supervisor_tasks لا msg_hash الطويل).

* الوحدة منطق خالص بلا شبكة ولا DB — قابلة للاختبار مباشرة؛ الأثر الفعلي
  (DB/callbacks) في alert_ui.py وmonitors.py وdatabase.py.
* فشل-آمن: أي مدخل تالف يعيد None/قائمة فارغة — لا استثناء يصلع مساراً.
"""

from __future__ import annotations

import html as _html
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

__version__ = "18.4.0"

# ══ أسماء الإجراءات في callback_data ══
ACT_STATE = "st"          # زر الحالة — منبثق بملخص الطلب
ACT_CLAIM = "a"           # ✋ استلام الطلب (ذري)
ACT_COMPLETE = "fin"      # ✅ إنجاز
ACT_RELEASE = "rel"       # ↩️ تحرير (يعيد الطلب جديداً)
ACT_TRANSFER = "tr"       # 🔀 تحويل (مسح الاستلام + نسخ جديدة لبقية المشرفين)
ACT_REOPEN = "rop"        # 🔓 إعادة فتح بعد الإنجاز
ACT_CLASSIFY_MENU = "c"   # 🏷 قائمة تصنيف المرسل
ACT_CLASSIFY = "cm"       # تصنيف بقيمة (طالب/انتباه/يجب الحذر/كذاب/سارق/إزالة)
ACT_RATE_MENU = "r"       # ⭐ قائمة التقييم
ACT_RATE = "rm"           # تقييم بقيمة
ACT_QUALITY_GOOD = "qg"   # 🎯 طلب دقيق (علامة جودة)
ACT_QUALITY_BAD = "qb"    # ⚠️ تنبيه خاطئ (علامة جودة)
ACT_NOTE = "nt"           # 📝 ملاحظة — البوت يطلب النص ويحفظ الرد التالي
ACT_LOG = "lg"            # 📋 السجل (منبثق من supervisor_task_events)
ACT_ADV_MENU = "x"        # ⚙️ متقدم
ACT_BLOCK_CONFIRM = "xb"  # تأكيد حظر المرسل
ACT_BLOCK = "xbx"         # تنفيذ الحظر
ACT_INFO = "xi"           # معلومات المرسل (منبثق)
ACT_DIAG = "xd"           # 🔍 تشخيص (منبثق من حقائق التسليم)
ACT_REANALYZE = "xa"      # 🔄 إعادة تحليل
ACT_WHITELIST = "xw"      # ✅ قائمة بيضاء (محادثة المرسل)
ACT_FP = "xf"             # ❌ إيجابي خاطئ — يغذي negative_memory
ACT_MUTE = "xm"           # 🔇 كتم كلمة (أول كلمة مطابقة لهذا الطلب)
ACT_DEFER = "xs"          # ⏸ تأجيل
ACT_ESCALATE = "xe"       # 🚨 تصعيد لبقية المشرفين
ACT_EXPORT = "xj"         # 📤 تصدير JSON بلا بيانات حساسة
ACT_CANNED = "xc"         # 📨 ردود جاهزة (تأكيد قبل الإرسال)
ACT_CANNED_GO = "xcg"     # إرسال الرد الجاهز بعد التأكيد
ACT_BACK = "back"         # رجوع للصفوف الرئيسية
ACT_PROMOTE = "pm"        # 📤 إرسال للأعضاء (بطاقات حزام المراجعة MEDIUM — v19.4.0)

PREFIX = "sv_"
_MAX_CB = 64  # حد تيليجرام لcallback_data

# ══ قيم الحالة (مفاتيح قصيرة تُخزن في DB وتُعرض بالعربية) ══
STATE_NEW = "new"
STATE_CLAIMED = "claimed"
STATE_COMPLETED = "completed"
STATE_DEFERRED = "deferred"
STATE_REJECTED = "rejected"
STATE_CLOSED = "closed"

STATE_BADGES: Dict[str, str] = {
    STATE_NEW: "🟢 جديد",
    STATE_CLAIMED: "🖐 مستلم",
    STATE_COMPLETED: "✅ منجز",
    STATE_DEFERRED: "⏸ مؤجل",
    STATE_REJECTED: "🚫 مرفوض",
    STATE_CLOSED: "🔒 مغلق",
}

# ══ تصنيف المرسل (sender_labels) — على sender_id لا الاسم ══
# (key, label) — "none" = إزالة التصنيف.
LABEL_CHOICES: Tuple[Tuple[str, str], ...] = (
    ("stud", "🧑‍🎓 طالب"),
    ("warn", "⚠️ انتباه"),
    ("care", "🚸 يجب الحذر"),
    ("liar", "🤥 كذاب"),
    ("thief", "🥷 سارق"),
    ("none", "🧹 إزالة التصنيف"),
)
LABEL_AR: Dict[str, str] = {
    "stud": "طالب",
    "warn": "انتباه",
    "care": "يجب الحذر",
    "liar": "كذاب",
    "thief": "سارق",
}
# MEMBERS_LABEL_DISPLAY=soft — القيم الثلاث التي تظهر فقط على بطاقة الأعضاء
LABELS_SOFT: frozenset = frozenset({"stud", "care", "warn"})

# تقييم الطلب (آلة v18.3 المحفوظة على المهمة)
RATING_CHOICES: Tuple[Tuple[str, str], ...] = (
    ("hi", "🔥 ممتاز"),
    ("mid", "⭐ جيد"),
    ("low", "🕓 ضعيف"),
)
RATING_LABELS: Dict[str, str] = {k: lbl for k, lbl in RATING_CHOICES}

# علامات الجودة (طلب دقيق/تنبيه خاطئ)
QUALITY_LABELS: Dict[str, str] = {
    "precise": "🎯 طلب دقيق",
    "wrong": "⚠️ تنبيه خاطئ",
}

# ردود جاهزة (بتأكيد قبل الإرسال عبر خاص البوت — يُرسل فقط إن بدأ المرسل
# البوت، وإلا فشل صادق 403 يُعرض للمشرف).
CANNED_REPLIES: Tuple[str, ...] = (
    "مرحباً بك 👋 تم استلام طلبك وسيتم الرد عليك قريباً بإذن الله.",
    "تم تسجيل طلبك ✅ يرجى الانتظار قليلاً وسنتواصل معك.",
)

# ══ صلاحية الأزرار — 7 أيام ══
BUTTONS_TTL_SECONDS = 7 * 24 * 3600

_SEP = "━━━━━━━━━━━━━━━"
_RIYADH = timezone(timedelta(hours=3))  # توقيت الرياض — ثابت بلا توقيت صيفي
_MISSING = "—"


def cb(action: str, task_id: int, key: str = "") -> str:
    """بناء callback_data — sv_<action>[_<key>]_<task_id> بحد 64 بايت.

    key يُسبق task_id دائماً (sv_cm_12_liar) كي يبقى التجزئة بسيطة:
    الأجزاء قبل الأخير إجراء/مفتاح، والأخير معرف المهمة الرقمي.
    """
    try:
        tid = int(task_id)
    except Exception:
        tid = 0
    a = str(action or "").strip()
    a = a[2:] if a.startswith(PREFIX) else a  # لا بادئة مزدوجة أبداً
    body = f"{PREFIX}{a}"
    if key:
        body += f"_{str(key)}"
    raw = f"{body}_{max(0, tid)}"
    if len(raw.encode("utf-8", "ignore")) > _MAX_CB:
        raw = f"{PREFIX}{a}_{max(0, tid)}"
    return raw


def parse_callback(data: Any) -> Optional[Dict[str, Any]]:
    """تفكيك callback_data supervisor — None لأي مدخل غير تابع للبطاقة.

    يعيد {"action": str, "key": str, "task_id": int} — أو None:
      * بادئة غير sv_ أو بيانات غير نصية/فارغة.
      * task_id غير رقمي (آخر جزء).
    الإجراء نفسه لا يُتحقق من قائمة هنا — المستقبل يقرر (فصل القرار عن
    التحليل يسهل الاختبار ويحمي من انكشاف الأزرار المصنوعة يدوياً).
    """
    try:
        if isinstance(data, (bytes, bytearray)):
            s = bytes(data).decode("utf-8", "ignore")
        else:
            s = str(data or "")
        if not s.startswith(PREFIX):
            return None
        parts = s[len(PREFIX):].split("_")
        if len(parts) < 2:
            return None
        tid_raw = parts[-1]
        try:
            tid = int(tid_raw)
        except Exception:
            return None
        if tid <= 0:
            return None
        action = parts[0]
        key = parts[1] if len(parts) > 2 else ""
        return {"action": action, "key": key, "task_id": tid}
    except Exception:
        return None


def _btn(text: str, action: str, task_id: int, key: str = "") -> Dict[str, Any]:
    return {"text": str(text), "callback_data": cb(action, task_id, key)}


def _url_btn(text: str, url: str) -> Dict[str, Any]:
    return {"text": str(text), "url": str(url)}


# ══ صلاحية الأزرار — 7 أيام ══
def is_expired(task: Any, now: Optional[float] = None) -> bool:
    """هل انتهت صلاحية أزرار البطاقة (7 أيام من الإنشاء)؟

    بلا created_at صالح → غير منتهية (فشل-آمن للبطاقات القديمة المهمّلة).
    """
    try:
        created = float((task or {}).get("created_at") or 0)
    except Exception:
        return False
    if created <= 0:
        return False
    try:
        current = float(now) if now is not None else datetime.now(
            timezone.utc).timestamp()
    except Exception:
        return False
    return (current - created) > BUTTONS_TTL_SECONDS


# ══ بوابة المشرفين — ADMIN_USER_IDS ══
def is_admin_member(sender_id: Any, admin_ids: Any) -> bool:
    """هل الضاغط ضمن قائمة المشرفين المصرّح لهم؟

    admin_ids فارغة → False (القائمة هي المرجع عندما تكون مضبوطة).
    """
    try:
        sid = int(sender_id or 0)
    except Exception:
        return False
    if sid <= 0:
        return False
    try:
        for a in (admin_ids or ()):
            try:
                if int(a) == sid:
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def is_privileged_press(
    dest_chat_id: Any,
    sender_id: Any,
    permission_obj: Any = None,
    admin_ids: Any = None,
) -> Tuple[bool, str]:
    """قرار الصلاحية لضغطة زر المشرفين — منطق خالص قابل للاختبار.

    * ADMIN_USER_IDS مضبوطة (غير فارغة): الضاغط يجب أن يكون ضمن القائمة
      حصراً (من from_user.id داخل معالج الأزرار — مواصفة بطاقة التنبيه).
    * القائمة فارغة (توافق خلفي): DM ⇒ صاحب المحادثة فقط (sender == dest)؛
      قناة/مجموعة ⇒ permission_obj (get_permissions) — تعذر التحقق ⇒ رفض
      صادق — لا ثقة صامتة.
    يعيد (مسموح؟, سبب مختصر للرفض).
    """
    try:
        d = int(dest_chat_id or 0)
    except Exception:
        d = 0
    try:
        s = int(sender_id or 0)
    except Exception:
        s = 0
    if d == 0:
        return False, "no_dest"
    try:
        ids = list(admin_ids or ())
    except Exception:
        ids = []
    if ids:
        return (True, "") if is_admin_member(s, ids) else (False, "not_admin_list")
    if d > 0:
        return (s == d), "dm_owner_only"
    if s <= 0:
        return False, "no_sender"
    if permission_obj is None:
        return False, "perm_unknown"
    is_admin = bool(getattr(permission_obj, "is_admin", False))
    if is_admin:
        return True, ""
    status = str(getattr(permission_obj, "status", "") or "").lower()
    if status in ("administrator", "creator"):
        return True, ""
    return False, "not_admin"


# ══ بطاقة الأعضاء — سطر الاسم والتصنيف ══
def visible_label(label_key: Any, mode: Any = "full") -> str:
    """التصنيف المرئي على بطاقة الأعضاء وفق MEMBERS_LABEL_DISPLAY.

    full → كل التصنيفات الخمسة؛ soft → طالب/يجب الحذر/انتباه فقط؛
    off → لا شيء. أي مفتاح غير معروف → لا شيء (لا اختراع).
    """
    m = str(mode or "full").strip().lower()
    k = str(label_key or "").strip()
    if m == "off" or not k or k == "none":
        return ""
    if k not in LABEL_AR:
        return ""
    if m == "soft" and k not in LABELS_SOFT:
        return ""
    return LABEL_AR[k]


def member_name_line(display: Any, label_key: Any, mode: Any = "full") -> str:
    """سطر اسم المرسل على بطاقة الأعضاء — «أحمد الزهراني (كذاب)».

    القوسان فقط عند وجود تصنيف مرئي (visible_label) — بلا تصنيف لا يُكتب
    شيء بعد الاسم. بلا اسم → «مرسل غير محدد» (صادق بلا قيم وهمية).
    """
    name = str(display or "").strip() or "مرسل غير محدد"
    lbl = visible_label(label_key, mode)
    if lbl:
        return f"{name} ({lbl})"
    return name


def member_card_edit_text(old_text: Any, new_name_line_escaped: Any) -> str:
    """نص بطاقة الأعضاء بعد تغيير سطر الاسم (تعديل التصنيف خلال ثانيتين).

    بطاقة v18.4 = سطر الاسم ثم النص — نستبدل السطر الأول فقط ونحفظ جسم
    الرسالة حرفياً. بطاقة قديمة بسطر واحد → السطر الجديد + الجسم نفسه.
    new_name_line_escaped جاهز للسلك (مهرَّب HTML من المستدعي).
    """
    body = str(old_text or "")
    if "\n" in body:
        body = body.split("\n", 1)[1]
    else:
        body = ""
    new_line = str(new_name_line_escaped or "").strip()
    if body:
        return f"{new_line}\n{body}"
    return new_line


# ══ أرقام وأوقات العرض ══
_B36_ALPHABET = "0123456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # بلا I/O للإبهاز


def request_code(task_id: Any) -> str:
    """رمز الطلب القصير #A7K2 — حتمي من task_id (base34 على أبجدية واضحة)."""
    try:
        n = int(task_id or 0)
    except Exception:
        n = 0
    if n <= 0:
        return "0000"
    s = ""
    while n > 0:
        s = _B36_ALPHABET[n % len(_B36_ALPHABET)] + s
        n //= len(_B36_ALPHABET)
    return s.rjust(4, "0")[:6]


def time_ago(seconds: Any) -> str:
    """«قبل 12ث / قبل 5 دقائق / قبل 3 ساعات / قبل 9 أيام» — صادق بالأدنى."""
    try:
        s = int(abs(float(seconds or 0)))
    except Exception:
        return _MISSING
    if s < 60:
        return f"قبل {s}ث"
    m = s // 60
    if m < 60:
        return f"قبل {m} دقيقة" if m <= 2 else f"قبل {m} دقائق"
    h = s // 3600
    if h < 24:
        return f"قبل {h} ساعة" if h <= 2 else f"قبل {h} ساعات"
    d = s // 86400
    return f"قبل {d} يوم" if d <= 2 else f"قبل {d} أيام"


def riyadh_dt(ts: Any) -> str:
    """طابع زمني بتوقيت الرياض — «2026-12-16 14:03»؛ غياب → «—»."""
    try:
        v = float(ts or 0)
    except Exception:
        return _MISSING
    if v <= 0:
        return _MISSING
    try:
        return datetime.fromtimestamp(v, _RIYADH).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return _MISSING


def state_badge(state: Any) -> str:
    """وسم الحالة الرسمي «🟢 جديد» — أي حالة غير معروفة → وسم الجديد؟ لا:
    الصادق هو الوسم الجديد فقط لحالة new، وغيرها نص خام محايد."""
    s = str(state or STATE_NEW)
    return STATE_BADGES.get(s) or str(s)


def _esc(value: Any) -> str:
    """تهريب HTML لقيمة نصية — بطاقة المشرفين تُرسل parse_mode=HTML."""
    return _html.escape(str(value if value is not None else ""))


def _fmt_requests(n: Any) -> str:
    """«14 طلباً / طلب واحد / طلبان / 0 طلب» — صياغة عربية صادقة."""
    try:
        v = int(n or 0)
    except Exception:
        v = 0
    if v == 0:
        return "0 طلب"
    if v == 1:
        return "طلب واحد"
    if v == 2:
        return "طلبان"
    if v <= 10:
        return f"{v} طلبات"
    return f"{v} طلباً"


def admin_card_html(ctx: Dict[str, Any]) -> str:
    """بطاقة المشرفين الكاملة (HTML) — مواصفة بطاقة التنبيه حرفياً.

    ctx (كلها اختيارية — غياب = «—» أو حذف السطر، لا قيم مُختلقة):
      code, state, age_s, arrival_ts, quality,
      display, username, sender_id,
      label, label_by, label_ago_s,
      reputation(0-100), total_requests, blocked_count,
      first_seen_s, repeated(bool/None),
      category, confidence(0-1),
      source_title, account_name, account_no,
      body_text, keywords(list|str), intent,
      note, claimed_by, claimed_at_ts
    """
    c = ctx or {}
    # ══ v18.8.0: زمن وصول Telegram الحقيقي (arrival_ts = msg_date_ts من
    # كائن الرسالة نفسه) — تفضيلاً على وقت معالجة البوت. الصادق: «قبل X»
    # و«🕐 الوصول» يشيران إلى لحظة وصول الرسالة إلى Telegram فعلاً؛
    # غياب arrival_ts يعيد السلوك السابق حرفياً (age_s من معالجة البوت).
    try:
        _arrival = float(c.get("arrival_ts") or 0)
    except Exception:
        _arrival = 0.0
    code = str(c.get("code") or request_code(c.get("task_id")))
    badge = state_badge(c.get("state") or STATE_NEW)
    if _arrival > 0:
        age = time_ago(max(0.0, time.time() - _arrival))
    else:
        age = time_ago(c.get("age_s")) if c.get("age_s") is not None else _MISSING
    head = f"🛡 طلب <b>#{_esc(code)}</b> · {badge} · {age}"
    quality = QUALITY_LABELS.get(str(c.get("quality") or ""))
    if quality:
        head += f" · {quality}"

    # 👤 المرسل — الاسم · @username · 🆔
    parts_u: List[str] = []
    display = str(c.get("display") or "").strip()
    if display:
        parts_u.append(_esc(display))
    username = str(c.get("username") or "").strip().lstrip("@")
    if username:
        parts_u.append(f"@{_esc(username)}")
    try:
        sid = int(c.get("sender_id") or 0)
    except Exception:
        sid = 0
    if sid > 0:
        parts_u.append(f"🆔 {sid}")
    line_user = "👤 " + (" · ".join(parts_u) if parts_u else _MISSING)

    # 🏷 التصنيف — يُحذف السطر كلياً بلا تصنيف (لا «—» لغياب تصنيف)
    label_key = str(c.get("label") or "").strip()
    line_label = ""
    if label_key and label_key != "none" and label_key in LABEL_AR:
        seg = [f"<b>{_esc(LABEL_AR[label_key])}</b>"]
        by = str(c.get("label_by") or "").strip()
        if by:
            seg.append(_esc(by))
        if c.get("label_ago_s") is not None:
            seg.append(time_ago(c.get("label_ago_s")))
        line_label = "🏷 التصنيف: " + " (".join(
            [seg[0], " · ".join(seg[1:]) + ")"] if len(seg) > 1 else [seg[0]]
        )

    # ⭐ السمعة · 📋 الطلبات · 🚫 الحظر — السمعة من sender_stats
    # (معادلة موثقة: افتراضي 50، صالح +2 حتى 100، غير صالح −1 حتى 0).
    rep = None
    try:
        rep = int(round(float(c.get("reputation"))))
    except Exception:
        rep = None
    parts_s: List[str] = []
    if rep is not None:
        parts_s.append(f"⭐ السمعة {max(0, min(100, rep))}/100")
    if c.get("total_requests") is not None:
        parts_s.append(f"📋 {_fmt_requests(c.get('total_requests'))}")
    try:
        blocked = int(c.get("blocked_count") or 0)
    except Exception:
        blocked = 0
    parts_s.append(f"🚫 {blocked} حظر")
    line_stats = " · ".join(parts_s)

    # 🕒 أول ظهور · 🔁 مكرر
    parts_f: List[str] = []
    if c.get("first_seen_s") is not None:
        parts_f.append(f"🕒 أول ظهور: {time_ago(c.get('first_seen_s'))}")
    rep_flag = c.get("repeated")
    if rep_flag is not None:
        parts_f.append("🔁 مكرر: " + ("نعم" if rep_flag else "لا"))
    line_first = " · ".join(parts_f)

    # 📂 التصنيف الموضوعي · الثقة
    parts_cat: List[str] = []
    category = str(c.get("category") or "").strip()
    if category:
        parts_cat.append(f"📂 {_esc(category)}")
    conf = c.get("confidence")
    try:
        conf_v = float(conf)
        if 0 < conf_v <= 1:
            parts_cat.append(f"ثقة {int(round(conf_v * 100))}%")
        elif 1 < conf_v <= 100:
            parts_cat.append(f"ثقة {int(round(conf_v))}%")
    except Exception:
        pass
    line_cat = " · ".join(parts_cat)

    # ⚡ الأداء (v18.7.0): لقطة زمن التقاط ← تنبيه من تتبع alert_latency
    # (p50/p90 لآخر 2000 تنبيه) — تُمررها الوحدات المستدعية في السياق؛
    # غيابها يحذف السطر كلياً (لا أرقام مُختلقة). القيم بالميلي ثانية.
    parts_perf: List[str] = []
    for _pk, _pl in (("perf_total_p50_ms", "وسيط"), ("perf_total_p90_ms", "p90")):
        try:
            _pv = float(c.get(_pk))
            if _pv > 0:
                parts_perf.append(f"{_pl} {int(round(_pv))}ms")
        except Exception:
            pass
    line_perf = ("⚡ الأداء: " + " · ".join(parts_perf) + " (التقاط ← تنبيه)") \
        if parts_perf else ""

    # 🕐 الوصول (v18.8.0): الوقت المطلق لاستلام الرسالة بتوقيت الرياض —
    # مصدره الحقيقيarrival_ts (msg_date_ts من Telegram) عند توفره؛
    # وإلا مشتق من عمر الطلب (age_s) كما في v18.7.0؛ غيابهما يحذف السطر.
    if _arrival > 0:
        line_arrival = f"🕐 الوصول: {riyadh_dt(_arrival)} بتوقيت الرياض"
    else:
        line_arrival = ""
        try:
            _age = float(c.get("age_s"))
            if _age >= 0:
                line_arrival = f"🕐 الوصول: {riyadh_dt(time.time() - _age)} بتوقيت الرياض"
        except Exception:
            pass

    # 📍 المصدر
    parts_src: List[str] = []
    src_title = str(c.get("source_title") or "").strip()
    if src_title:
        parts_src.append(f"«{_esc(src_title)}»")
    account = str(c.get("account_name") or "").strip()
    if account:
        parts_src.append(_esc(account))
    elif c.get("account_no") is not None:
        parts_src.append(f"حساب #{_esc(c.get('account_no'))}")
    line_src = "📍 المصدر: " + (" · ".join(parts_src) if parts_src else _MISSING)

    # 💬 النص — اقتطاع صادق بإشارة …
    body = _esc(str(c.get("body_text") or "").strip())
    if len(body) > 800:
        body = body[:799].rstrip() + "…"
    line_body = f"💬 {body}" if body else f"💬 {_MISSING}"

    # 🔑 الكلمات · 🎯 النية
    kw_raw = c.get("keywords")
    kws: List[str] = []
    if isinstance(kw_raw, (list, tuple)):
        kws = [str(k).strip() for k in kw_raw if str(k or "").strip()]
    else:
        kws = [str(kw_raw).strip()] if str(kw_raw or "").strip() else []
    parts_kw: List[str] = []
    if kws:
        parts_kw.append("🔑 كلمات: " + " · ".join(_esc(k) for k in kws[:6]))
    intent = str(c.get("intent") or "").strip()
    if intent:
        parts_kw.append(f"🎯 النية: {_esc(intent)}")
    line_kw = "   ".join(parts_kw)

    note = str(c.get("note") or "").strip()
    line_note = f"📝 الملاحظة: {_esc(note[:200]) if note else _MISSING}"
    claimed_by = str(c.get("claimed_by") or "").strip()
    line_claim = f"🔒 المستلم: {_esc(claimed_by[:48]) if claimed_by else _MISSING}"
    line_claim_time = f"🕓 الاستلام: {riyadh_dt(c.get('claimed_at_ts'))}"

    lines = [head, _SEP]
    if line_user:
        lines.append(line_user)
    if line_label:
        lines.append(line_label)
    if line_stats:
        lines.append(line_stats)
    if line_first:
        lines.append(line_first)
    if line_cat:
        lines.append(line_cat)
    if line_src:
        lines.append(line_src)
    if line_perf:
        lines.append(line_perf)
    if line_arrival:
        lines.append(line_arrival)
    lines.append(_SEP)
    lines.append(line_body)
    if line_kw:
        lines.append(line_kw)
    lines.append(line_note)
    lines.append(line_claim)
    lines.append(line_claim_time)
    return "\n".join(lines)


# ══ صفوف أزرار بطاقة المشرفين ══
def _state_label(task: Dict[str, Any]) -> str:
    """سطر حالة الطلب كما يظهر على زر الحالة — صادق بلا مبالغة."""
    state = str(task.get("state") or STATE_NEW)
    classification = str(task.get("classification") or "")
    rating = str(task.get("rating") or "")
    claimed_by = str(task.get("claimed_by") or "").strip()
    if state == STATE_CLAIMED and claimed_by:
        base = f"✅ مستلمة بواسطة {claimed_by[:24]}"
    elif state == STATE_REJECTED:
        base = "🚫 مرفوضة"
    elif state == STATE_CLOSED:
        base = "🔒 منتهية"
    elif state == STATE_COMPLETED:
        base = "✅ منجزة"
    elif state == STATE_DEFERRED:
        base = "⏸ مؤجلة"
    elif state == STATE_CLAIMED:
        base = "✅ مستلمة"
    else:
        base = "🆕 طلب جديد"
    extras: List[str] = []
    if classification and classification in LABEL_AR:
        extras.append(LABEL_AR[classification])
    if rating and rating in RATING_LABELS:
        extras.append(f"تقييم: {RATING_LABELS[rating]}")
    if extras:
        base += " — " + " · ".join(extras)
    return base[:64]


def _contact_view_row(links: Optional[Dict[str, Any]], task_id: int) -> List[Dict[str, Any]]:
    """صف [ 💬 مراسلة ][ 👁 عرض الرسالة ] — من الروابط الحقيقية فقط.

    links: {"contact": {"text","url"| "callback_data"}|None,
            "view": {"text","url"}|None} — بلا رابط صالح لا زر (لا اختراع).
    """
    row: List[Dict[str, Any]] = []
    links = links or {}
    contact = links.get("contact")
    if isinstance(contact, dict):
        if contact.get("url") and str(contact.get("text") or "").strip():
            row.append(_url_btn(contact["text"], contact["url"]))
        elif contact.get("callback_data"):
            row.append({"text": str(contact.get("text") or "💬 مراسلة"),
                        "callback_data": str(contact["callback_data"])[:64]})
    view = links.get("view")
    if isinstance(view, dict) and view.get("url") and str(view.get("text") or "").strip():
        row.append(_url_btn(view["text"], view["url"]))
    return row


def _dashboard_btn_row() -> List[List[Dict[str, Any]]]:
    """صف [ 🎛 لوحة التحكم ] (v18.7.0) — رابط حقيقي حصراً.

    المصدر: RENDER_EXTERNAL_URL من config (Render تحقنه تلقائياً).
    غيابه أو شكله غير الآمن = قائمة فارغة (لا زر — لا اختراع).
    """
    try:
        from config import CFG as _cfg
        base = str(getattr(_cfg, "RENDER_EXTERNAL_URL", "") or "").strip().rstrip("/")
    except Exception:
        return []
    if not base or not base.startswith("https://") or " " in base:
        return []
    return [[_url_btn("🎛 لوحة التحكم", base + "/admin")]]


def supervisor_rows(
    task: Dict[str, Any],
    *,
    menu: str = "",
    links: Optional[Dict[str, Any]] = None,
) -> List[List[Dict[str, Any]]]:
    """صفوف بطاقة المشرفين وفق حالة المهمة (والقائمة المفتوحة menu).

    task: صف supervisor_tasks (dict) — الحقول المستخدمة: task_id/state/
    claimed_by/classification/rating/note/quality. أي حقل مفقود = حالة
    جديدة افتراضية.
    menu: "" | "classify" | "rate" | "advanced" | "block_confirm" | "canned".
    links: روابط مراسلة/عرض حقيقية (اختيارية) — بلا روابط يُحذف الصف.

    التخطيط المعتمد (مواصفة بطاقة التنبيه):
        [ ✋ استلام الطلب ]                          (حالة new)
        [ ✅ إنجاز ][ ↩️ تحرير ][ 🔀 تحويل ]          (حالة claimed/deferred)
        [ 🔓 إعادة فتح ]                             (حالة completed)
        [ 💬 مراسلة ][ 👁 عرض الرسالة ]
        [ 🏷 تصنيف المرسل ][ 🎯 طلب دقيق ][ ⚠️ تنبيه خاطئ ]
        [ ⭐ تقييم ][ 📝 ملاحظة ][ 📋 السجل ]
        [ ⚙️ متقدم ]
    بعد الإنجاز: تبقى السجل/التصنيف/المتقدم + 🔓 إعادة فتح (حرفياً).
    """
    try:
        tid = int(task.get("task_id") or 0)
    except Exception:
        tid = 0
    if tid <= 0:
        return []

    state = str(task.get("state") or STATE_NEW)
    classification = str(task.get("classification") or "")
    rating = str(task.get("rating") or "")

    if menu == "classify":
        return [
            [_btn(lbl, ACT_CLASSIFY, tid, k) for k, lbl in LABEL_CHOICES],
            [_btn("↩️ رجوع", ACT_BACK, tid)],
        ]
    if menu == "rate":
        return [
            [_btn(lbl, ACT_RATE, tid, k) for k, lbl in RATING_CHOICES],
            [_btn("↩️ رجوع", ACT_BACK, tid)],
        ]
    if menu == "block_confirm":
        return [
            [_btn("🚫 نعم — حظر المرسل نهائياً", ACT_BLOCK, tid),
             _btn("↩️ تراجع", ACT_BACK, tid)],
        ]
    if menu == "canned":
        rows: List[List[Dict[str, Any]]] = [
            [_btn(f"📨 رد جاهز {i + 1}", ACT_CANNED_GO, tid, str(i)),
             ] for i in range(len(CANNED_REPLIES))]
        rows.append([_btn("↩️ رجوع", ACT_BACK, tid)])
        return rows
    if menu == "advanced":
        return [
            [_btn("🔍 تشخيص", ACT_DIAG, tid), _btn("🔄 إعادة تحليل", ACT_REANALYZE, tid)],
            [_btn("🚫 حظر المرسل", ACT_BLOCK_CONFIRM, tid),
             _btn("✅ قائمة بيضاء", ACT_WHITELIST, tid)],
            [_btn("❌ إيجابي خاطئ", ACT_FP, tid), _btn("🔇 كتم كلمة", ACT_MUTE, tid)],
            [_btn("⏸ تأجيل", ACT_DEFER, tid), _btn("🚨 تصعيد", ACT_ESCALATE, tid)],
            [_btn("📤 تصدير JSON", ACT_EXPORT, tid),
             _btn("📨 ردود جاهزة", ACT_CANNED, tid)],
            [_btn("↩️ رجوع", ACT_BACK, tid)],
        ]

    # ══ الصفوف الرئيسية ══
    rows: List[List[Dict[str, Any]]] = []

    # صف الحالة/الإجراء الأول — حسب الحالة
    if state == STATE_NEW:
        rows.append([_btn(_state_label(task), ACT_STATE, tid)])
        rows.append([_btn("✋ استلام الطلب", ACT_CLAIM, tid)])
    elif state in (STATE_CLAIMED, STATE_DEFERRED):
        rows.append([_btn(_state_label(task), ACT_STATE, tid)])
        rows.append([
            _btn("✅ إنجاز", ACT_COMPLETE, tid),
            _btn("↩️ تحرير", ACT_RELEASE, tid),
            _btn("🔀 تحويل", ACT_TRANSFER, tid),
        ])
    elif state == STATE_COMPLETED:
        rows.append([_btn(_state_label(task), ACT_STATE, tid)])
        rows.append([_btn("🔓 إعادة فتح", ACT_REOPEN, tid)])
    else:  # rejected/closed — سجل وقراءة فقط
        rows.append([_btn(_state_label(task), ACT_STATE, tid)])

    # صف المراسلة/العرض — روابط حقيقية فقط
    cv_row = _contact_view_row(links, tid)
    if cv_row:
        rows.append(cv_row)

    # بعد الإنجاز (مواصفة حرفية): السجل + التصنيف + المتقدم فقط
    if state == STATE_COMPLETED:
        rows.append([_btn("📋 السجل", ACT_LOG, tid),
                     _btn("🏷 تصنيف المرسل", ACT_CLASSIFY_MENU, tid)])
        rows.append([_btn("⚙️ متقدم", ACT_ADV_MENU, tid)])
        rows.extend(_dashboard_btn_row())
        return rows

    if state in (STATE_REJECTED, STATE_CLOSED):
        rows.append([_btn("📋 السجل", ACT_LOG, tid),
                     _btn("🏷 تصنيف المرسل", ACT_CLASSIFY_MENU, tid)])
        rows.append([_btn("⚙️ متقدم", ACT_ADV_MENU, tid)])
        rows.extend(_dashboard_btn_row())
        return rows

    # الحالات النشطة (new/claimed/deferred) — الصفوف الكاملة
    rows.append([
        _btn("🏷 تصنيف المرسل", ACT_CLASSIFY_MENU, tid),
        _btn("🎯 طلب دقيق", ACT_QUALITY_GOOD, tid),
        _btn("⚠️ تنبيه خاطئ", ACT_QUALITY_BAD, tid),
    ])
    rows.append([
        _btn("⭐ تقييم", ACT_RATE_MENU, tid),
        _btn("📝 ملاحظة", ACT_NOTE, tid),
        _btn("📋 السجل", ACT_LOG, tid),
    ])
    rows.append([_btn("⚙️ متقدم", ACT_ADV_MENU, tid)])
    rows.extend(_dashboard_btn_row())
    return rows


def state_summary(task: Dict[str, Any]) -> str:
    """ملخص منبثق لزر الحالة — نص قصير صادق (بلا أسرار ولا معرفات حساسة)."""
    label = _state_label(task)
    claimed_by = str(task.get("claimed_by") or "").strip()
    lines = [f"حالة الطلب: {label}"]
    if claimed_by:
        lines.append(f"المستلم: {claimed_by[:40]}")
    classification = str(task.get("classification") or "")
    if classification in LABEL_AR:
        lines.append(f"التصنيف: {LABEL_AR[classification]}")
    quality = QUALITY_LABELS.get(str(task.get("quality") or ""))
    if quality:
        lines.append(f"الجودة: {quality}")
    note = str(task.get("note") or "").strip()
    if note:
        lines.append(f"الملاحظة: {note[:60]}")
    rating = str(task.get("rating") or "")
    if rating in RATING_LABELS:
        lines.append(f"التقييم: {RATING_LABELS[rating]}")
    return "\n".join(lines)[:200]
