#!/usr/bin/env python3
"""
supervisor_card.py — بطاقة المشرفين التفاعلية (v18.3.0 — المرحلة ب)
====================================================================

الاستكمال المتدرج للتوزيع المزدوج (المرحلة أ = v18.2.0 أرسلت القالب
الموحد لوجهة الإدارة). هذه المرحلة تضيف على البطاقة الإدارية صفوف أزرار
العمل التفاعلية «بطاقة المشرفين»:

    [ حالة الطلب ]          — زر حالة (ضغطة تعرض ملخصاً منبثقاً)
    [ 🏷 تصنيف ] [ ⭐ تقييم ]
    [ ⚙️ متقدم ]

آلة الحالة (بسيطة غير حصرية — كل حقول الحالة مستقلة):
    state:        new → claimed → (rejected/closed)  — الاستلام
    classification: done | rejected | follow | ""    — التصنيف
    rating:         hi | mid | low | ""              — التقييم

* callback_data صيغتها  sv_<action>[_<key>]_<task_id>  — بحد تيليجرام
  64 بايت (task_id رقمي قصير من جدول supervisor_tasks لا msg_hash الطويل).
* كل الصفوف callback-only (بلا روابط) — آمنة على Bot API دائماً، وتُسحق
  على 64 بايت دفاعياً.
* الوحدة منطق خالص بلا شبكة ولا DB — قابلة للاختبار مباشرة؛ الأثر الفعلي
  (DB/callbacks) في alert_ui.py وmonitors.py وdatabase.py.
* فشل-آمن: أي مدخل تالف يعيد None/قائمة فارغة — لا استثناء يصلع مساراً.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

__version__ = "18.3.0"

# ══ أسماء الإجراءات في callback_data ══
ACT_STATE = "st"          # زر الحالة — منبثق بملخص الطلب
ACT_CLAIM = "a"           # استلام
ACT_CLASSIFY_MENU = "c"   # قائمة التصنيف
ACT_CLASSIFY = "cm"       # تصنيف بقيمة
ACT_RATE_MENU = "r"       # قائمة التقييم
ACT_RATE = "rm"           # تقييم بقيمة
ACT_ADV_MENU = "x"        # قائمة متقدم
ACT_BLOCK_CONFIRM = "xb"  # تأكيد حظر المرسل
ACT_BLOCK = "xbx"         # تنفيذ الحظر
ACT_INFO = "xi"           # معلومات المرسل (منبثق)
ACT_REJECT = "xr"         # رفض الطلب (تصنيف مرفوض + إغلاق)
ACT_BACK = "back"         # رجوع للصفوف الرئيسية

PREFIX = "sv_"
_MAX_CB = 64  # حد تيليجرام لcallback_data

# ══ قيم الحالة والخيارات (مفاتيح قصيرة تُخزن في DB وتُعرض بالعربية) ══
STATE_NEW = "new"
STATE_CLAIMED = "claimed"
STATE_REJECTED = "rejected"
STATE_CLOSED = "closed"

CLASSIFY_CHOICES: Tuple[Tuple[str, str], ...] = (   # (key, label)
    ("done", "✅ منجز"),
    ("rej", "🚫 مرفوض"),
    ("follow", "🔁 بحاجة متابعة"),
    ("none", "🧹 بدون تصنيف"),
)
RATING_CHOICES: Tuple[Tuple[str, str], ...] = (
    ("hi", "🔥 ممتاز"),
    ("mid", "⭐ جيد"),
    ("low", "🕓 ضعيف"),
)

CLASSIFY_LABELS: Dict[str, str] = {k: lbl for k, lbl in CLASSIFY_CHOICES}
RATING_LABELS: Dict[str, str] = {k: lbl for k, lbl in RATING_CHOICES}

_BTN_TASK = "task"
_BTN_CLAIMED = "claimed"
_BTN_CLASSIFY = "classify"
_BTN_RATE = "rate"
_BTN_ADVANCED = "advanced"
_BTN_BACK = "back"
_BTN_CHOICE = "choice"
_BTN_CONFIRM = "confirm"


def cb(action: str, task_id: int, key: str = "") -> str:
    """بناء callback_data — sv_<action>[_<key>]_<task_id> بحد 64 بايت.

    key يُسبق task_id دائماً (sv_cm_12_done) كي يبقى التجزئة بسيطة:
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
    elif state == STATE_CLAIMED:
        base = "✅ مستلمة"
    else:
        base = "🆕 طلب جديد"
    extras: List[str] = []
    if classification and classification in CLASSIFY_LABELS:
        extras.append(CLASSIFY_LABELS[classification])
    if rating and rating in RATING_LABELS:
        extras.append(f"تقييم: {RATING_LABELS[rating]}")
    if extras:
        base += " — " + " · ".join(extras)
    return base[:64]


def supervisor_rows(
    task: Dict[str, Any],
    *,
    menu: str = "",
) -> List[List[Dict[str, Any]]]:
    """صفوف بطاقة المشرفين وفق حالة المهمة (والقائمة المفتوحة menu).

    task: صف supervisor_tasks (dict) — الحقول المستخدمة: task_id/state/
    claimed_by/classification/rating. أي حقل مفقود = حالة جديدة افتراضية.
    menu: "" | "classify" | "rate" | "advanced" | "block_confirm".

    كل الصفوف callback-only — بلا url/copy إطلاقاً (أمان السلك).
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
            [_btn(lbl, ACT_CLASSIFY, tid, k) for k, lbl in CLASSIFY_CHOICES],
            [_btn("↩️ رجوع", ACT_BACK, tid)],
        ]
    if menu == "rate":
        return [
            [_btn(lbl, ACT_RATE, tid, k) for k, lbl in RATING_CHOICES],
            [_btn("↩️ رجوع", ACT_BACK, tid)],
        ]
    if menu == "block_confirm":
        return [
            [_btn("🚫 نعم — حظر المرسل", ACT_BLOCK, tid),
             _btn("↩️ تراجع", ACT_BACK, tid)],
        ]
    if menu == "advanced":
        return [
            [_btn("🚫 حظر المرسل", ACT_BLOCK_CONFIRM, tid),
             _btn("ℹ️ معلومات المرسل", ACT_INFO, tid)],
            [_btn("🚫 رفض الطلب", ACT_REJECT, tid),
             _btn("↩️ رجوع", ACT_BACK, tid)],
        ]

    # ══ الصفوف الرئيسية — زر الحالة أولاً (صادق مع الحالة الحالية) ══
    rows: List[List[Dict[str, Any]]] = []
    rows.append([_btn(_state_label(task), ACT_STATE, tid)])
    action_row: List[Dict[str, Any]] = []
    if state == STATE_NEW:
        action_row.append(_btn("✅ استلام", ACT_CLAIM, tid))
    action_row.append(_btn("🏷 تصنيف", ACT_CLASSIFY_MENU, tid))
    action_row.append(_btn("⭐ تقييم", ACT_RATE_MENU, tid))
    rows.append(action_row)
    adv_row: List[Dict[str, Any]] = []
    if classification or rating:
        adv_row.append(_btn("🧹 تصفير", ACT_CLASSIFY, tid, "none"))
    adv_row.append(_btn("⚙️ متقدم", ACT_ADV_MENU, tid))
    rows.append(adv_row)
    return rows


def state_summary(task: Dict[str, Any]) -> str:
    """ملخص منبثق لزر الحالة — نص قصير صادق (بلا أسرار ولا معرفات حساسة)."""
    label = _state_label(task)
    claimed_by = str(task.get("claimed_by") or "").strip()
    lines = [f"حالة الطلب: {label}"]
    if claimed_by:
        lines.append(f"المستلم: {claimed_by[:40]}")
    classification = str(task.get("classification") or "")
    if classification in CLASSIFY_LABELS:
        lines.append(f"التصنيف: {CLASSIFY_LABELS[classification]}")
    rating = str(task.get("rating") or "")
    if rating in RATING_LABELS:
        lines.append(f"التقييم: {RATING_LABELS[rating]}")
    return "\n".join(lines)[:200]


def is_privileged_press(
    dest_chat_id: Any,
    sender_id: Any,
    permission_obj: Any = None,
) -> Tuple[bool, str]:
    """قرار الصلاحية لضغطة زر المشرفين — منطق خالص قابل للاختبار.

    * وجهة إدارة موجبة (>0 = محادثة خاصة مع البوت): المرسل المسموح
      هو صاحب المحادثة نفسه فقط (sender_id == dest).
    * وجهة سالبة (قناة/مجموعة): تُقبل إن كان الضاغط مشرفاً (permission_obj
      كائن get_permissions — is_admin أو status administrator/creator).
      permission_obj=None (تعذر التحقق) ⇒ رفض صادق — لا ثقة صامتة.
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
