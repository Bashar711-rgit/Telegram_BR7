#!/usr/bin/env python3
"""
alert_bot.py - v17.1 Alert Bot - نظام مراسلة المرسل + واجهة التنبيهات الموحدة.

v17.9 — الصيغة الحصرية لزر «مراسلة» (مواصفة المالك — تعمل على كل التنبيهات):
  * message_context.py هو المصدر الوحيد لكل روابط تيليجرام:
      - contact_candidates(sender_id, usernames, deleted) — زر «مراسلة»
        صيغة واحدة حصراً:
            tg://openmessage?user_id={USER_ID}
        بمعرّف تيليجرام الحقيقي الموثّق للمرسل — بلا اشتراط يوزرنيم،
        وبلا tg://user?id= وبلا t.me/{username} في الزر إطلاقاً، وبلا
        معرّف BR7 الداخلي ولا قيم افتراضية (محذوف/مخفي/sid=0 → لا رابط
        والسبب يُسجَّل).
      - build_group_urls(chat, chat_id, message) — (primary, fallback) لزر
        «عرض الرسالة»: عام t.me/{u}/{mid} (fallback
        tg://resolve?domain={u}&post={mid})، خاص -100 t.me/c/{inner}/{mid}
        (fallback tg://privatepost?channel={inner}&post={mid})، topics قبل
        msg (General=1 لا يُضاف)، قروب قديم/بلا msg → (None, None).
  * زر «مراسلة» (v17.9): openmessage حصراً — يُسلّم عبر مسار MTProto-first
    القائم (العميل الحي يخزّن الزر كما هو) ثم Bot API. رفض الزر
    (BUTTON_USER_*/BUTTON_URL_INVALID لأجل زر المراسلة) → زر callback
    الاحتياطي «مراسلة» + تسجيل الرفض — والتنبيه لا يتوقف أبداً. المحذوف/
    المخفي/بلا معرّف لا مرشّح رابط له (زر callback عند وجود معرّف).
  * زر «عرض الرسالة» كما هو دون أي تعديل (v17.9 — طلب المالك): رابط
    الرسالة الأصلية حصراً — بلا تغيير في بنايته ولا في تنفيذه.
  * زر callback احتياطي «مراسلة» (غياب أي مرشّح رابط أو نُفدت المرشّحات
    عند رفض الزر): عند الضغط يجيب البوت منبثقاً alert=True؛ وإن
    زاد النص عن ~200 حرف أُرسل رسالة خاصة لمن ضغط؛ وإن تعذر ذلك وصلت
    نسخة مختصرة في القناة (alert_ui). المرسل المخفي (هوية قناة) بلا زر.
  * الإرسال الآمن: رفض زر المراسلة → إعادة فورية بزر callback الاحتياطي
    (الصيغة الحصرية لا مرشّح آخر) + تسجيل الرفض؛ BUTTON_URL_INVALID لأجل
    روابط العرض → إعادة فورية بالـ fallback (tg://resolve/tg://privatepost
    للجروب)؛ فشل → إرسال التنبيه بدون الأزرار المعطوبة. لا استثناء
    يوقف التنبيه أبداً.
  * اللوغ: contact=openmessage|callback|none و
    group_link=public|private|topic|root|fallback|none (سجل [ALERT] واحد).
    group_link=public|private|topic|root|fallback|none (سجل [ALERT] واحد).

v15.0.0 — الأزرار فعّالة لكل تنبيه (طلب المالك):
  * فحص عضوية استباقي قبل الإرسال (_pre_send_membership_check, TTL-driven
    عبر ALERT_BOT_MEMBERSHIP_TTL_S=300) — فقدان عضوية البوت في قناة
    الهدف يُكتشف **قبل** أول تنبيه بلا أزرار لا بعده.
  * إصلاح فوري (حدثي): اكتشاف فقدان العضوية (استباقياً أو عبر 403)
    يستدعي on_membership_lost → main يطلق heal حالاً بدل انتظار دورة
    الـwatchdog (60s) — مع احترام cooldown نفسه.
  * مقياس t5_buttons_delivered: يثبت في /health أن أزرار التنبيه
    تنجح حتى عبر مسار MTProto الاحتياطي للبوت.

v14.9.3 — الصيغة المرجعية الموحدة (طلب المالك 21-11: «كامل التنبيهات بهذا
الشكل ودون تكرار او اعاده تحويل او اعاده توجيه»):
  * نص البطاقة صار حرفياً بالصيغة المرجعية:

        👤 {@username | الاسم}
        المرسل : ID {sender_id}
        نص الرساله :
        {النص الأصلي كاملاً}
        رابط الرساله : {رابط حقيقي فقط — بلا رابط يُحذف السطر}

    - B_Bot مُخفى نهائياً من نص البطاقة (طلب المالك) — هوية المرسِل تأتي
      من تيليجرام عند النشر بهوية القناة الهدف.
    - الاسم الظاهر = @username عند توفره وإلا اسم المرسل (نفس اللقطة:
      👤 @qiiwuii / 👤 F) — والاسم نفسه يبقى رابطاً قابلاً للنقر.
    - سطر المعرف «المرسل : ID …» بمعرف المرسل الحقيقي؛ بلا معرف →
      «غير معروف» — لا اختلاق.
    - سطر «رابط الرساله :» يظهر فقط برابط رسالة حقيقي (عام t.me/{u}/{id}
      أو خاص t.me/c/{inner}/{id}) — بلا روابط مختلقة أبداً.
  * زر المرسل في اللوحة: «@username» ثم إن لم يوجد username اسم المرسل
    الظاهر (مثل «F») بنفس وسيلة الوصول — «مراسلة» آخر احتياط بلا اسم.
  * لا تكرار ولا إعادة تحويل: تُلغي هذه النسخة أي مسار يرسل الرسالة
    الأصلية (forward supplement) أو رسالة ردّ زائدة (reply_fix «👤»
    المنفصلة) — كل تنبيه = رسالة واحدة فقط بالصيغة أعلاه.

v14.9.2 — التخطيط المرجعي للمستخدم (لقطة القناة الهدف 21-11):
  * لوحة الأزرار صارت بالتسمية المرجعية:

        [ @username ] [ جروب ]

    - زر المرسل: مع username يُسمّى «@username» ويفتح الملف/المحادثة عبر
      https://t.me/{username} — زر URL عالمي يعمل على كل العملاء (لا
      tg:// قابلة للرفض). بلا username يبقى زر «مراسلة» بأفضل وسيلة
      وصول (contact_url ← tg://user?id) كما كان — لا اختلاق روابط.
    - زر القروب: يُسمّى «جروب» ويفتح المجموعة المصدر (دعوة ← t.me/{u} ←
      t.me/c/{inner}). بلا رابط قروب يبقى زر «عرض الرسالة» برابط
      الرسالة إن وجد — بلا روابط وهمية أبداً.
  * _emit_alert_log: تصنيف contact من الزر الأول المطابق (@…/مراسلة)
  * الأزرار تصل فقط عبر Bot API (بوت عضو في قناة الهدف) — حسابات
    المستخدمين لا ترفق أزراراً (قيد منصة)؛ انظر v14.9.1 Buttons Heal.

v14.5.1 — correction pass:
  * _fill_from_context treats `0` as "missing" for numeric fields
    (sender_id / message_id / chat_id / topic_id). Previously
    `merged.get("sender_id") in (None, "", "#")` evaluated to False for
    `0` — so a caller that put sender_id=0 in data (meaning "unknown")
    blocked the fill-from-context path even when context.sender.user_id
    knew the sender. Result: alerts lost the "مراسلة" button for no
    reason. Now 0 is correctly treated as absent for numeric keys.
  * _get_session is guarded by an asyncio.Lock. Two concurrent send()
    calls hitting a cold session used to each create a ClientSession,
    leaking one. The double-checked lock closes that.
  * asyncio.TimeoutError now surfaces as "timeout" instead of the
    misleading "timeout_attempt_N" (attempt is always 1 — we return
    immediately on the first timeout, so the suffix suggested a retry
    that did not exist).
  * Header button-order comment aligned with the actual output
    [ مراسلة ] [ عرض الرسالة ] (the v14.5.1 code and docstrings used
    this order; only the header said the opposite).

v11.2 (طلب المستخدم — نظام مراسلة المرسل): ContactTarget هو المصدر الوحيد
لاختيار رابط المرسل (username ← user_id ← لا شيء) — الاسم والزر يشتركان في
نفس selected_url، وزر «مراسلة» يعمل حتى بلا username عبر tg://user?id،
والقنوات/المحذوفون لا تُخترق لهم وسيلة وصول، وطبقة الإرسال الاحتياطية
(MTProto) تمرر الكيانات جاهزة عبر formatting_entities فيبقى الاسم قابلًا
للنقر بعد أن كان تيليثون يحذف tg://user?id صامتاً عند الـparse.

القالب (v14.9.3 — الصيغة المرجعية الموحدة من لقطة المالك، الأزرار المرجعية):

    👤 {@username | اسم المرسل قابل للنقر}
    المرسل : ID {sender_id}
    نص الرساله :
    {النص الأصلي كاملاً - بلا حذف أجزاء وبلا إطار/اقتباس}
    رابط الرساله : {رابط حقيقي فقط}

    [ @username | الاسم ] [ جروب ]   ← لوحة Inline فعلية أسفل التنبيه

  * النص الأصلي يظهر كما ورد (الأسطر واللغة والرموز التعبيرية والروابط)،
    مهرباً HTML فقط كي تُعرض وسوم المستخدم كنص عادي ولا تتلف بنية التنبيه.
  * النص الأصلي يُحفظ كاملاً (لا truncate(400)) - التقصير الوحيد المسموح
    هو حاجز حد تيليجرام 4096 حرفاً للرسالة كلها (مع "…" وتحذير في اللوج).
  * SENDER: username -> <a href="https://t.me/U">الاسم</a>؛ بدونه
    <a href="tg://user?id=ID">الاسم الكامل</a>.
  * v11.3 — إصلاح «الاسم غير قابل للنقر»: بعد كل 200 من Bot API يُفحص
    result.entities — غياب text_link عند موضع الاسم (أُسقط لأن البوت لا
    يعرف المرسل) → editMessageText فوري برابط الرسالة المصدر مكان
    tg://user — الاسم يفتح دائماً شيئاً حقيقياً (الرسالة ← ملف المرسل).
    نفس الفحص/الإصلاح في AlertBotClient.send_buttons عبر edit_message.

الأزرار - Inline Keyboard في صف واحد (الدالة المركزية build_alert_buttons -
لا يُبنى أي زر يدوياً في أي مكان آخر):

    [ @username ] [ جروب ]

  * @username/مراسلة: فتح محادثة المستخدم فعلياً - username -> https://t.me/U؛
    بدونه أفضل رابط مباشر متاح (tg://user?id=ID). يُحذف الزر إن لم يوجد
    أي منهما.
  * عرض الرسالة: رابط الرسالة الحقيقي (t.me/{u}/{id} للعام،
    t.me/c/{inner}/{id} للخاص - ومع topics t.me/{u}/{topic}/{id})؛ إن
    تعذر رابط مباشر -> أفضل آلية متاحة (رابط القروب) بدل رابط وهمي؛
    بلا أي رابط -> يُحذف الزر.
  * v11.1: حُذف زرا «نسخ» و«القروب» من الصف حسب المواصفة الجديدة -
    النسخ بالضغط على نص الرسالة (quote -> Copy Text).

طريقة الإرسال:
  POST https://api.telegram.org/bot{TOKEN}/sendMessage
  json: chat_id=TARGET_GROUP_ID, text, parse_mode="HTML",
        link_preview_options={"is_disabled": true},
        reply_markup={"inline_keyboard": [[صف الزرين]]}

معالجة الأخطاء:
  * 429 -> انتظار retry_after ثم إعادة المحاولة (بحد أقصى 3).
  * BUTTON_USER_INVALID أو BUTTON_USER_PRIVACY_RESTRICTED -> إعادة
    الإرسال بدون زر «مراسلة» فقط (يبقى رابط الاسم في النص وتبقى بقية
    الأزرار) - الرسالة لا تضيع.
  * v11.0: أخطاء أزرار عامة (BUTTON_URL/TYPE/DATA/TEXT_INVALID،
    REPLY_MARKUP_INVALID) -> إعادة الإرسال بدون أزرار إطلاقاً - النص
    يبقى بروابطه القابلة للنقر.
  * أي فشل آخر أو عدم وجود ALERT_BOT_TOKEN -> العودة لمسار الإرسال من
    حساب المستخدم (fallback في monitors.py) بنفس القالب الموحد بدون
    أزرار مع تسجيل السبب في اللوج.

المراقبون (حسابات المستخدمين) يستمرون في الاستماع وبناء البيانات فقط -
الإرسال كله يمر عبر AlertBot.send(data, analysis) من _send_alert، مع
الحفاظ على مرور الرسالة عبر rate_limiter والـ circuit breaker.

شروط بيئية: البوت يجب أن يكون عضواً (يفضل أدمن) في TARGET_GROUP_ID -
check_membership() (getChatMember) تسجل تحذيراً واضحاً عند الإقلاع إن
لم يكن عضواً.

تسجيل النتيجة: alerts.contact_method = username | mention_button |
text_only (عمود موجودة منذ v10.7 - قيم بنفس العقد <=20 حرفاً).
v11.1: تُسجل أيضاً حالة الإرسال وروابط الأزرار في أعمدة alerts الجديدة
(alert_status/alert_sent_at/alerted_to/notification_attempts/
notification_error/button_message_url/button_user_url).

حفاظاً على الميزات: سطر «🏷 قاعدة: …» (محرك القواعد) يُلاحق في نهاية
التنبيه عند وجوده فقط.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from loguru import logger

import latency_probe as _lp  # v19.6.0: قياس فقط
import hotpath as _hp  # v19.6.0
import os as _os_v196

# v15.0: CFG لقراءة سقف TTL الفحص الاستباقي للعضوية
# (ALERT_BOT_MEMBERSHIP_TTL_S) — كان الملف بلا وصول للإعدادات إطلاقاً.
from config import CFG, InputSanitizer  # noqa: E402
# v12.0 unified_alerts: عقد سلامة البطاقة — فحص/إصلاح قبل كل إرسال Bot API
from unified_alerts.card import (  # noqa: E402
    is_safe_button_url,
    sanitize_alert_buttons,
    validate_and_repair_card,
)
# v15.0: spawn_bg للإصلاح الحدوي الفوري عند فقدان عضوية البوت.
from task_util import spawn_bg  # noqa: E402
# v11.2: نظام مراسلة المرسل — المصدر الوحيد لاختيار رابط المرسل (spec #8).
# لا يُبنى رابط مرسل يدوياً في هذا الملف ولا في أي ملف آخر — ContactTarget
# يقرر (username ← user_id ← لا شيء) ويستخدم الاسم والزر نفس selected_url.
from contact_target import (  # noqa: E402
    CARD_NAME_PREFIX,
    CHAT_ID_LABEL,
    ID_UNKNOWN_TEXT,
    MSG_LINK_LABEL,
    MSG_TEXT_LABEL,
    SENDER_ID_LABEL,
    ContactTarget,
    SENDER_LABEL,
    apply_alert_rtl_layout as _apply_alert_rtl,  # v17.8: اتجاه RTL الموحد
    build_alert_entity_pack,
    build_username_suffix,
    build_username_suffix_linked,
    escape_alert_body,
    metric_inc as _contact_metric,
    resolve_alert_body_text,
    resolve_contact_target as _resolve_contact_target,
    utf16_len,
)
# v11.3: إصلاح ذاتي لقابلية نقر الاسم — نفس جراحة الروابط الموثوقة لمسار
# حسابات المستخدمين (v10.6) أصبحت تُستخدم لمسار البوت أيضاً.
from nav_resolver import harden_sender_anchor  # noqa: E402

# v11.7.1 (إصلاح 3): الذاكرة السلبية لـ tg://user — BUTTON_USER_INVALID قيد
# تيليجرام حقيقي؛ التذكّر 6 ساعات يجعل التنبيه التالي لنفس المرسل يبدأ
# من رابط الرسالة المصدر مباشرة (pre-heal) بدل إرسال/تعديل مهدورين.
from message_context import (  # noqa: E402
    is_tg_user_blocked as _tg_user_is_blocked,
    mark_tg_user_blocked as _mark_tg_user_blocked,
)
# v17.0.0 (مواصفة المالك): المصدر الوحيد لروابط المراسلة/القروب/الرسالة —
# لا يبني هذا الملف أي رابط يدوياً بعد الآن؛ كل الأشكال تمر من message_context.
from message_context import (  # noqa: E402
    build_group_root_url as _mc_build_group_root_url,
    build_group_urls as _mc_build_group_urls,
    clean_candidate_username as _mc_clean_username,
    contact_candidates as _mc_contact_candidates,
    fallback_for_link as _mc_fallback_for_link,
    get_contact_callback_prefix as _contact_cb_prefix,
    inject_topic as _mc_inject_topic,
    is_active_username as _mc_is_active_username,
    is_forbidden_identity_name as _mc_is_forbidden_identity_name,
    parse_tme_message_link as _mc_parse_tme_link,
)

# v18.4.0 (بطاقة التنبيه): سطر اسم بطاقة الأعضاء + القوسان (التصنيف)
# — الوحدة المنطقية الخالصة، بلا شبكة ولا DB.
from supervisor_card import (  # noqa: E402
    member_name_line as _sc_member_name_line,
)

BOT_API_BASE = "https://api.telegram.org"
# حد تيليجرام الأقصى لنص الرسالة — الحاجز الوحيد المسموح لتقصير المحتوى.
# ملاحظة v14.5.1: هذا حدّ تيليجرام الصلب؛ طبقة unified_alerts/card.py قد
# تقصّ أكثر إلى CFG.ALERT_CARD_MAX_CHARS (افتراضي 4000) قبل أي إرسال.
TELEGRAM_MAX_TEXT_LEN = 4096

# ══ القالب الموحد — نصوص ثابتة (لا تُغيَّر: عقد واجهة) ══
# v11.5 (مواصفة المستخدم §7): «👤: الاسم» ثم (فارغ) ثم «💬:» ثم النص الأصلي
# داخل blockquote — الاسم نفسه رابط داخلي، والنسخ بالضغط على النص.
MSG_LINK_UNAVAILABLE = "غير متاح"  # محتفظ به للتوافق الخلفي (لم يعد في النص)

# نصوص أزرار اللوحة — صف واحد بالترتيب الحرفي للمواصفة:
#     v11.6:  [ مراسلة ] [ عرض الرسالة ]
#     v14.9.2 (مواصفة الصورة المرجعية): [ @username ] [ جروب ]
#     v17.2 (الميزة الإلزامية — مواصفة المالك): [ عرض الرسالة ] [ مراسلة ]
BTN_CONTACT = "مراسلة"   # زر المراسلة — تسمية ثابتة لا تعتمد على اسم المرسل
BTN_VIEW = "عرض الرسالة"  # زر رابط الرسالة الأصلية — التسمية المعتمدة v17.2
BTN_GROUP = "جروب"        # تسمية تاريخية — تصنيف اللوغ/توافق الاختبارات فقط

# أخطاء زر tg://user — يُعاد الإرسال بالمرشّح التالي من contact_candidates،
# وإن نُفدت المرشّحات يُحذف زر «مراسلة» (بقية الأزرار تبقى، ورابط الاسم
# يبقى في النص).
BUTTON_USER_ERRORS = ("BUTTON_USER_INVALID", "BUTTON_USER_PRIVACY_RESTRICTED")

# v11.6: أخطاء أزرار عامة أخرى — **لا يُعاد إرسال نسخة نصية بلا أزرار
# باعتبارها نجاحاً** (مواصفة v11.6 §5.7). المحاولات بالترتيب:
#   1) إعادة الإرسال بلوحة أزرار خالية من tg:// (t.me فقط — صالحة عالمياً)
#   2) إن رُفضت هي الأخرى: فشل مؤكد → سلّم الإرسال الاحتياطي (AlertBotClient
#      MTProto بالأزرار ثم حسابات المستخدمين) — التنبيه لا يضيع والأزرار
#      لا تُسقط صامتة كنتيجة "نجاح".
# v17.0.0: BUTTON_URL_INVALID حُذف من هذه المجموعة — صار له سلّم خاص
# (مواصفة الخطوة 4): إعادة فورية بالـ fallback ثم إرسال بلا أزرار معطوبة.
GENERIC_BUTTON_ERRORS = (
    "BUTTON_DATA_INVALID",
    "BUTTON_TYPE_INVALID",
    "BUTTON_TEXT_INVALID",
    "REPLY_MARKUP_INVALID",
)

# v17.0.0 (مواصفة الخطوة 4): رفض URL → إعادة فورية بالـ fallback
# (tg://resolve/tg://privatepost بدل t.me) ثم إرسال بلا أزرار معطوبة.
URL_INVALID_ERROR = "BUTTON_URL_INVALID"

# أنواع المرسل التي لا يُبنى لها زر tg://user?id إطلاقاً (spec #18 —
# لا اختلاق معلومات: قناة/محذوف/بلا هوية ليسوا مستخدمين reachable).
# ملاحظة: sender_type فاضي أو "none" مع sender_id يصبح assumed_user في
# resolve_contact_target — فزر tg://user?id يبقى متاحاً للمسار التاريخي.
_NO_USER_BUTTON_TYPES = ("channel", "deleted")

_TG_URL = "https://t.me/"
_PARTIAL_ENTITY_RE = re.compile(r"&[a-zA-Z#0-9]{0,10}$")


def _clean_username(value: Any) -> str:
    """@User / user / None → 'user' (نظيف، بلا @)."""
    try:
        return str(value or "").strip().lstrip("@")
    except Exception:
        return ""


def _tme_inner_id(chat_id: Any) -> Optional[str]:
    """الرقم الداخلي لمجموعة خاصة -100xxx (نفس حارس v10.5 — المجموعات
    العادية والأرقام غير القياسية تعيد None ولا تُبنى روابط ميتة)."""
    s = str(chat_id or "")
    if not s.startswith("-100"):
        return None
    inner = s[4:]
    return inner if inner.isdigit() else None


def build_message_link(data: Dict[str, Any], chat_username: Optional[str] = None) -> Optional[str]:
    """رابط الرسالة الحقيقي — v17.0.0: غلاف على message_context.build_group_urls
    (المصدر الوحيد): عام → t.me/{u}/{id}؛ خاص -100 → t.me/c/{inner}/{id}؛
    topics → t.me/{u}/{topic}/{id} و t.me/c/{inner}/{topic}/{id} — والموضوع
    العام General (1) لا يُضاف. اليوزرنيم يُقبَل فقط بشكله الصالح، وmsg_id
    غير الصالح/القروب القديم → None (لا روابط ميتة).
    v17.6: حقائق DB (data["_v176_link_facts"]) تعوّض غياب اليوزرنيم —
    وبلا msg_id صالح يعيد جذر القروب (root) بدل None."""
    primary, _fb = _mc_build_group_urls(
        {"chat_username": chat_username if chat_username is not None
         else (data or {}).get("chat_username"),
         "topic_id": (data or {}).get("topic_id")},
        (data or {}).get("chat_id"),
        {"message_id": (data or {}).get("message_id")},
        link_facts=(data or {}).get("_v176_link_facts"),
    )
    return primary


def build_group_link(data: Dict[str, Any], chat_username: Optional[str] = None,
                     invite_link: Optional[str] = None) -> Optional[str]:
    """رابط جذر المجموعة — v17.0.0: غلاف على message_context.build_group_root_url
    (المصدر الوحيد). للسجلات/اللوج فقط — ليس وجهة زر «جروب» بعد v17
    (الزر يقود الرسالة داخل القروب حصراً — مواصفة الخطوة 3).
    v17.6: اليوزرنيم المُحلول من DB (حقائق _v176_link_facts) يُستخدم عند
    غياب اليوزرنيم الحي — نفس سلّم resolve_chat_username."""
    _facts = (data or {}).get("_v176_link_facts") if isinstance(data, dict) else None
    _resolved = None
    try:
        if isinstance(_facts, dict) and _facts.get("username"):
            _resolved = _facts["username"]
    except Exception:
        _resolved = None
    _built = _mc_build_group_root_url(
        {"chat_username": chat_username if chat_username is not None
         else (data or {}).get("chat_username")},
        (data or {}).get("chat_id"),
        invite_link,
    )
    if _built:
        return _built
    if _resolved:
        # تعويض DB — نفس بوابة الشكل (يوزرنيم صالح فقط عبر البناء المركزي)
        _r2 = _mc_build_group_root_url(
            {"chat_username": _resolved},
            (data or {}).get("chat_id"),
            invite_link,
        )
        return _r2
    return None


def build_alert_buttons(
    sender_id: Any = 0,
    sender_username: Any = None,
    sender_name: str = "",
    msg_link: Optional[str] = None,
    group_link: Optional[str] = None,
    include_user_button: bool = True,
    copy_text: Optional[str] = None,
    contact_url: Optional[str] = None,
    sender_type: Optional[str] = None,
    contact_candidates: Optional[List[str]] = None,
    contact_candidate_index: int = 0,
    group_url_fallback: Optional[str] = None,
    force_contact_callback: bool = False,
) -> List[List[Dict[str, Any]]]:
    """══ الدالة المركزية الوحيدة لبناء أزرار التنبيه (v17.2 — مواصفة المالك) ══

    صف واحد بالتخطيط المعتمد (الميزة الإلزامية v17.2):

        [ عرض الرسالة ] [ مراسلة ]

    * زر «مراسلة» — الصيغة الحصرية (v17.9 — مواصفة المالك): الرابط من
      contact_candidates حصراً (المصدر الوحيد message_context)، وأول
      مرشّح يُستخدم — صيغة واحدة فقط:
          tg://openmessage?user_id={USER_ID}
      بمعرّف تيليجرام الحقيقي الموثّق للمرسل — لا اشتراط يوزرنيم، ولا
      t.me/{username}، ولا tg://user?id=، ولا معرّف BR7 الداخلي ولا قيمة
      افتراضية. محذوف/مخفي (هوية قناة)/بلا معرّف → لا مرشّح — ويظهر **زر
      callback الاحتياطي «مراسلة»** إن وُجد معرّف مستخدم: عند الضغط يرد
      البوت بالمتاح (يوزرنيم، ID، رابط الرسالة).
      التسمية «مراسلة» ثابتة دائماً — لا تعتمد على اسم المرسل الظاهر (قد
      يكون حرفاً واحداً أو مختصراً أو غير متوفر) — الميزة الإلزامية v17.2.
      force_contact_callback=True بعد رفض زر openmessage عند BUTTON_USER_*/
      BUTTON_URL_INVALID — يُستبدل زر المراسلة (URL) بزر callback الاحتياطي
      (بقية الأزرار و«عرض الرسالة» تبقى كما هي) — التنبيه لا يتوقف.
    * group_url_fallback: محجوز لسلّم إرسال AlertBot عند BUTTON_URL_INVALID
      (الخطوة 4) — ليس وجهة زر هنا أبداً؛ الزر يُبنى من msg_link حصراً.
    * زر «عرض الرسالة» — الخطوة 3: رابط الرسالة الأصلية حصراً —
      t.me/{u}/{id} أو t.me/c/{inner}/{id}[/{topic}] — يفتح المجموعة
      **ويقفز إلى الرسالة نفسها** (نفس وجهة سطر «رابط الرساله» في
      البطاقة — الرابط في الزر = الرابط في النص).
      v17.1 (تحديث المالك): غياب msg_id صالح → الزر يرجع لجذر القروب
      (group_link — دعوة/username/t.me/c/{inner}) بدل الحذف، ويُسجّل
      group_link=root؛ ويُحذف الزر فقط إن لم يوجد أي رابط إطلاقاً.
    * include_user_button=False بعد رفض مرشّحات المراسلة كلها بدون callback
      — يُسقط زر «مراسلة» فقط ويبقى زر «عرض الرسالة».
    * copy_text: معامل محفوظ للتوافق الخلفي (v10.9.1) — مُتجاهَل منذ v11.1.
    * كل رابط يُتحقق من شكله قبل قرار الزر (is_safe_button_url) — الرابط
      المشوّه = غير موجود، والزر المكرر (نص، رابط) يُزال.
    * كل تنبيه جديد مستقبلاً يستخدم هذه الدالة تلقائياً — لا تُبنى أزرار
      يدوياً في أي مسار آخر.
    """
    row: List[Dict[str, Any]] = []
    username = _mc_clean_username(sender_username)
    # ══ المواصفة الخطوة 2: اليوزرنيم يُقبَل فقط بشكله الصالح ══
    if username and not _mc_is_active_username(username):
        username = ""
    try:
        sid = int(sender_id or 0)
    except Exception:
        sid = 0

    # ══ 1) زر المراسلة — مرشّحو contact_candidates (المصدر الوحيد) ══
    #    v17.2 (الميزة الإلزامية): التسمية «مراسلة» ثابتة دائماً — لا تعتمد
    #    على اسم المرسل الظاهر إطلاقاً (قد يكون حرفاً واحداً أو مختصراً أو
    #    غير متوفر)؛ الرابط من الدالة المركزية build_sender_contact_url
    #    (عبر contact_candidates) لا من اسم المرسل المعروض.
    contact_btn: Optional[Dict[str, Any]] = None
    if include_user_button:
        cands: List[str] = []
        if contact_candidates is not None:
            cands = [str(c or "").strip() for c in contact_candidates
                     if str(c or "").strip()]
        else:
            # مسار مستدعي مباشر (لوحة/اختبار): الاشتقاق من المصدر الوحيد
            cands = _mc_contact_candidates(
                sid, [username] if username else [], False,
                sender_type=str(sender_type or ""))
        idx = contact_candidate_index if contact_candidate_index > 0 else 0
        url: Optional[str] = None
        if idx < len(cands):
            cand = cands[idx]
            if is_safe_button_url(cand):
                url = cand
        if url:
            contact_btn = {"text": BTN_CONTACT, "url": url}
        elif (
            (force_contact_callback or not cands)
            and sid > 0
            and str(sender_type or "").strip().lower() != "channel"
        ):
            # ══ زر callback الاحتياطي «مراسلة» — غياب أي رابط (خطوة 4) ══
            # حساب محذوف/بلا مرشّح معرّف مستخدم: الرد عند الضغط يعرض المتاح
            # (يوزرنيم، ID، رابط الرسالة) — handler في alert_ui.
            # المرسل المخفي (هوية قناة) بلا زر إطلاقاً (مواصفة 2-3: يُحذف —
            # معرّفه ليس معرّف مستخدم قابل للمراسلة).
            contact_btn = {
                "text": BTN_CONTACT,
                "callback_data": f"{_contact_cb_prefix()}{sid}",
            }

    # ══ 2) زر عرض الرسالة — رابط الرسالة الأصلية حصراً (الخطوة 3) ══
    #    نفس الرابط المعروض في سطر «رابط الرساله :» — الرابط في الزر =
    #    الرابط في النص. v17.2: التسمية المعتمدة «عرض الرسالة».
    #    v17.1 (تحديث المالك): غياب msg_id صالح → جذر القروب بدل الحذف
    #    (group_link=root)؛ الحذف فقط إن لم يوجد أي رابط إطلاقاً.
    #    v16.3.0: كل رابط يُتحقق من شكله قبل قرار الزر — الرابط المشوّه
    #    = غير موجود، فلا يصل السلك رابط ميت يرفضه Bot API مع الحمولة
    #    كلها (BUTTON_URL_INVALID) أبداً.
    view_btn: Optional[Dict[str, Any]] = None
    msg_url = str(msg_link or "").strip()
    if msg_url in ("", "#"):
        msg_url = ""
    if msg_url and not is_safe_button_url(msg_url):
        msg_url = ""
    if msg_url:
        view_btn = {"text": BTN_VIEW, "url": msg_url}
    else:
        # v17.1: جذر القروب بدل الحذف — دعوة/username/t.me/c/{inner}
        # من message_context حصراً (group_link الوارد من build_alert_html
        # — من عنوان القروب لا يُبنى رابط أبداً). بلا أي رابط → لا زر.
        _root_url = str(group_link or "").strip()
        if _root_url in ("", "#"):
            _root_url = ""
        if _root_url and is_safe_button_url(_root_url):
            view_btn = {"text": BTN_VIEW, "url": _root_url}

    # ══ الترتيب المعتمد (v18.4.0 — مواصفة بطاقة التنبيه): [ مراسلة ][ عرض الرسالة ] ══
    # (كان [عرض الرسالة][مراسلة] في v17.2 — المواصفة الجديدة تُظهر
    # المراسلة أولاً على بطاقة الأعضاء.)
    for _b in (contact_btn, view_btn):
        if _b:
            row.append(_b)

    # v16.3.0: منع تكرار الأزرار (نص، رابط/callback) — أي مسار إعادة بناء/
    # إعادة إرسال يمر من هنا فلا يتضاعف زر مهما كان مصدر التكرار.
    _seen: set = set()
    deduped: List[Dict[str, Any]] = []
    for _b in row:
        _key = (_b.get("text"), _b.get("url"), _b.get("callback_data"))
        if _key in _seen:
            continue
        _seen.add(_key)
        deduped.append(_b)

    return [deduped] if deduped else []


def _has_tg_user_button(built: Dict[str, Any]) -> bool:
    """هل صف الأزرار يحتوي زر «مراسلة» بنمط tg://user أو tg://openmessage؟

    v14.6.0 fix: v14.5.2 نقل زر مراسلة المرسل إلى tg://openmessage?user_id
    (بلا روابط وهمية) لكن هذا الكاشف ظل يتعرف على tg://user?id حصراً —
    فصار مسار «إعادة الإرسال بدون زر عند BUTTON_USER_*» ميتاً: أي رفض
    لزر المراسلة كان يذهب مباشرة إلى فشل كلي بدل إعادة الإرسال النصية.
    كلا النمطين tg:// قابلان للرفض من تيليجرام — العقد (alert_bot.py:79)
    يظل: رفض زر المراسلة → إعادة بلا زر، النص ورابط الاسم يبقيان.
    """
    kb = built.get("buttons") or []
    if not kb:
        return False
    return any(
        str(b.get("url") or "").startswith(
            ("tg://user?id=", "tg://openmessage?user_id=")
        )
        for b in kb[0]
    )


# ══ v11.3: التحقق الفعلي من قابلية نقر اسم المرسل + الإصلاح الذاتي ══
# السبب الجذري للشكوى «الاسم غير قابل للنقر»: Bot API يقبل الرسالة (200)
# لكن كيان tg://user?id=text_link قد يُسقط قبل التخزين حين لا يعرف البوت
# المرسل (لم يتفاعل معه ولا يشاركه مجموعة) — فيصل الاسم نصاً عادياً غير
# قابل للنقر. استجابة sendMessage نفسها تحمل الكيانات الناجية
# (result.entities): غياب text_link عند موضع الاسم بالضبط = الاسم وصل
# بلا رابط → إصلاح ذاتي فوري بـeditMessageText (رابط الاسم = رابط الرسالة
# المصدر — يفتح دائماً لكل من يرى التنبيه، ومنها يُفتح ملف المرسل).
_NAME_OFFSET_UTF16 = utf16_len(SENDER_LABEL)  # 👤 وحدتا UTF-16 + ": " → 4


def _name_entity_missing(entities: Any) -> bool:
    """True = لا يوجد كيان رابط عند موضع اسم المرسل (وصل نصاً عادياً).

    v11.7.1 (إصلاح جذر موثّق): Bot API يعيد text_mention — وليس text_link
    — لوسم tg://user?id حين يعرف البوت المستخدم. الكود القديم كان يعدّ
    الاسم الناجح فاشلاً ويدمّره editMessageText برابط الرسالة (السبب
    الجذري الأرجح لشكوى «المشكلة ما زالت قائمة» لمن تفاعل مع البوت).

    فشل قراءة الاستجابة لا يُعاقب عليه (False) — الفحص ميزة لا حكم."""
    try:
        for e in entities or []:
            if str(e.get("type") or "") in ("text_link", "text_mention"):
                if (
                    int(e.get("offset") or -1) == _NAME_OFFSET_UTF16
                    and int(e.get("length") or 0) > 0
                ):
                    return False
    except Exception:
        return False
    return True


def _sync_built_buttons(built: Dict[str, Any], payload: Dict[str, Any]) -> None:
    """v11.7.1 (إصلاح 4): built["buttons"] يُزامن مع اللوحة الفعلية بعد كل
    إعادة بناء حمولة — [ALERT] يعرض العدد المسلَّم فعلاً (1/2 لا 2/2 عند
    إسقاط زر) لا المتوقع قبل البناء."""
    try:
        kb = ((payload or {}).get("reply_markup") or {}).get("inline_keyboard") or []
        built["buttons"] = kb
    except Exception:
        pass


def _has_tg_scheme_button(built: Dict[str, Any]) -> bool:
    """v16.4.0: هل تحتوي اللوحة المبنية زر tg:// (مراسلة بلا username)؟

    القرار الحصري لمسار MTProto أولاً — زر tg://user?id يُرفض من Bot API
    لأي مرسل لم يره البوت (BUTTON_USER_INVALID) بينما MTProto يخزّنه كما
    هو. فشل القراءة = False (السلّم الحالي كما هو — فشل-آمن)."""
    try:
        for row in (built.get("buttons") or []):
            for b in (row or []):
                if str((b or {}).get("url") or "").startswith("tg://"):
                    return True
    except Exception:
        pass
    return False


# ══ v11.5 (مواصفة §16): سجل [ALERT] الموحد + عدادات السلالم ══
# لوج تشخيصي واحد لكل تنبيه ناجح — يوضح أي مستوى من كل سلّم استُخدم.
# بلا بيانات حساسة (لا هويات ولا روابط خام). فشل التسجيل لا يُسقط شيئاً.
def _emit_alert_log(
    built: Dict[str, Any],
    method: str,
    *,
    sender_dropped: bool = False,
    buttons_dropped: bool = False,
    via_client: bool = False,
    reply_fix: str = "PENDING",
    mtproto_first: bool = False,
) -> str:
    """يصنّف السلالم (T/N/B/V) من الحمولة الفعلية ويزيد العدادات ويسجل السطر.

    تعيين صادق لواقع v11.5 (T6 منذ v16.4.0 — ضمان الزرين):
      tier: T1 أول محاولة | T2 بعد إسقاط زر المراسلة | T3 بعد إسقاط
            الأزرار كافة | T5 عبر العميل الحي (فشل Bot API) | T6 عبر
            العميل الحي أولاً (زر tg://user محفوظ — بلا فشل Bot API).
      name: N1 username | N2 tg://user (Bot API anchor) | N4 openmessage
            | N5 نص عادي.
      contact (v17.1 — من زر «مراسلة» المرفق فعلياً — مواصفة الخطوة 4):
            username | user_id | openmessage | callback | none.
            user_id = زر tg://user?id (سلّم MTProto-first).
      group_link (v17.1 — من زر «جروب» المرفق فعلياً):
            public | private | topic | root | fallback | none.
            root = جذر القروب عند غياب msg_id صالح (تحديث المالك v17.1).
      buttons: «n/2» — الزران الهدفان (@username/مراسلة)+جروب.
    """
    try:
        tgt = built.get("contact_target")
        name = "N5"
        if tgt is not None:
            if getattr(tgt, "username_url", None):
                name = "N1"
            elif getattr(tgt, "user_id_url", None):
                name = "N2"
            elif getattr(tgt, "openmessage_url", None):
                name = "N4"
        if mtproto_first:
            tier = "T6"
        elif via_client:
            tier = "T5"
        elif buttons_dropped:
            tier = "T3"
        elif sender_dropped:
            tier = "T2"
        else:
            tier = "T1"

        msg_link = str(built.get("msg_link") or "").strip()
        # ══ v17.0.0 (مواصفة الخطوة 4): التصنيف من الأزرار المرفقة فعلياً ══
        # contact=username|openmessage|callback|none — من زر المرسل:
        #   * يطابق النص الثلاثي (@… / اسم المرسل / «مراسلة») لتجنب تصنيف
        #     زر جروب عند إسقاط زر المرسل.
        #   * tg://user?id لا يُبنى في الأزرار بعد v17 — إن ظهر (مسار
        #     قديم/خارجي) يُصنف ضمن عائلة openmessage المباشرة.
        _btn_url: Optional[str] = None
        _btn_cb: Optional[str] = None
        try:
            _disp = str(built.get("display") or "").strip()
            for _row in (built.get("buttons") or []):
                for _b in (_row or []):
                    _t = str((_b or {}).get("text") or "")
                    if _t == BTN_CONTACT or _t.startswith("@") or (_disp and _t == _disp):
                        _btn_url = str((_b or {}).get("url") or "").strip() or None
                        _cb_raw = (_b or {}).get("callback_data")
                        _btn_cb = (
                            _cb_raw.decode("utf-8", "ignore") if isinstance(_cb_raw, bytes)
                            else str(_cb_raw or "")
                        ).strip() or None
                        break
                if _btn_url or _btn_cb:
                    break
        except Exception:
            _btn_url = None
            _btn_cb = None
        if _btn_url and _btn_url.startswith("https://t.me/") \
                and not _btn_url.startswith("https://t.me/+"):
            contact = "username"
        elif _btn_url and _btn_url.startswith("tg://user?id="):
            # v17.1: زر tg://user?id (سلّم MTProto-first) — صنف صادق خاص
            contact = "user_id"
        elif _btn_url and _btn_url.startswith("tg://"):
            contact = "openmessage"
        elif _btn_cb:
            contact = "callback"
        elif method == "username":
            contact = "username"
        elif method == "mention_button":
            contact = "openmessage"
        elif msg_link and msg_link != "#":
            contact = "none"
        else:
            contact = "none"

        # ══ group_link=public|private|topic|fallback|none — من زر «جروب»
        # المرفق فعلياً (رابط الرسالة نفسه المعروض في سطر النص)؛ fallback =
        # tg://resolve/tg://privatepost بعد إعادة الإرسال بالـ fallback.
        _group_btn_url = ""
        try:
            for _row in (built.get("buttons") or []):
                for _b in (_row or []):
                    # v17.2: زر «عرض الرسالة» (التسمية المعتمدة) أو «جروب»
                    # (تسمية تاريخية في بطاقات قديمة) — نفس الوجهة.
                    if str((_b or {}).get("text") or "") in (BTN_VIEW, BTN_GROUP):
                        _group_btn_url = str((_b or {}).get("url") or "").strip()
                        break
                if _group_btn_url:
                    break
        except Exception:
            _group_btn_url = ""
        if _group_btn_url.startswith(("tg://resolve?", "tg://privatepost?")):
            group_link_state = "fallback"
        elif _group_btn_url.startswith("https://t.me/c/"):
            _gparts = _group_btn_url[len("https://t.me/c/"):].rstrip("/").split("/")
            # v17.1: بلا msg_id → جذر القروب (root) — تحديث المالك
            if len(_gparts) == 1:
                group_link_state = "root"
            else:
                group_link_state = "topic" if len(_gparts) > 2 else "private"
        elif _group_btn_url.startswith("https://t.me/"):
            _gparts = _group_btn_url[len("https://t.me/"):].rstrip("/").split("/")
            # v17.1: root = جذر (username وحده أو دعوة +hash/joinchat)
            if len(_gparts) == 1 or _gparts[0].startswith("+") \
                    or _gparts[0] == "joinchat":
                group_link_state = "root"
            else:
                group_link_state = "topic" if len(_gparts) > 2 else "public"
        elif msg_link and msg_link != "#" and _mc_parse_tme_link(msg_link):
            group_link_state = "none"
        else:
            group_link_state = "none"

        kb = ((built.get("buttons") or []) or [[]])
        buttons_count = len(kb[0]) if kb else 0

        # v11.5: عدادات reply_fix_* تصدر من وحدة reply_fix نفسها بعد جريها
        # (وليس من لحظة الإرسال) — هنا السطر التوضيحي فقط.
        # v17.0.0: مفاتيح العدادات الجديدة contact_username/openmessage/
        # callback وgroup_link_public/private/topic/fallback.
        for key in (f"tier_{tier}", f"name_{name}", f"contact_{contact}",
                    f"group_link_{group_link_state}"):
            if key.split("_")[-1] != "none":
                _contact_metric(key)
        line = (
            f"[ALERT] tier={tier} name={name} contact={contact} "
            f"group_link={group_link_state} "
            f"buttons={buttons_count}/2 reply_fix={reply_fix}"
        )
        # ══ v17.8: حقل rtl_lines في اللوج الموحد — عدد الأسطر التي ثُبّت
        # اتجاهها RLM في هذا التنبيه (0 = إنجليزي صرف). الحقل اختياري:
        # المسارات التي تمرر built بلا rtl_lines (MTProto الاحتياطي) لا تضيفه.
        try:
            if built.get("rtl_lines") is not None:
                line += f" rtl_lines={int(built.get('rtl_lines') or 0)}"
        except Exception:
            pass
        logger.info(line)
        return line
    except Exception:
        return ""


def _ctxv(section: Any, key: str) -> Any:
    """قراءة حقل من قسم السياق — UNAVAILABLE/NOT_APPLICABLE تعني None
    (لا قيم تمثيلية تتسرب إلى التنبيه)."""
    try:
        v = (section or {}).get(key)
    except Exception:
        return None
    if v is None or (isinstance(v, str) and v in ("UNAVAILABLE", "NOT_APPLICABLE")):
        return None
    return v


def _fill_from_context(data: Dict[str, Any], context: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """v11.7.1 (المهمة §5.3): املأ مفاتيح data الغائبة من كائن السياق —
    fill-if-absent حصراً: المستدعون القدامى بلا سياق كما هم، والحقول
    الموجودة في data تبقى المرجع (القيم المحلّلة تتفوق).

    v14.5.1: للـحقول الرقمية (sender_id / message_id / chat_id / topic_id)
    القيمة 0 تعني "غائب" — كانت تُعتبر موجودة فيمنع التعبئة من السياق،
    فيخسر المرسل زر المراسلة رغم أن السياق يعرفه. الآن 0 يُعامَل كـ None
    لهذه المفاتيح فقط.
    """
    if not isinstance(context, dict):
        return data
    try:
        s = context.get("sender") or {}
        m = context.get("message") or {}
        c = context.get("chat") or {}
        merged = dict(data)
        pairs = (
            ("sender_id", _ctxv(s, "user_id")),
            ("sender_username", _ctxv(s, "username")),
            ("sender_first_name", _ctxv(s, "first_name")),
            ("sender_last_name", _ctxv(s, "last_name")),
            ("sender_type", _ctxv(s, "sender_type")),
            ("text", _ctxv(m, "message_text")),
            ("message_id", _ctxv(m, "message_id")),
            ("chat_id", _ctxv(c, "chat_id")),
            ("chat_username", _ctxv(c, "chat_username")),
            ("topic_id", _ctxv(c, "topic_id")),
        )
        # v14.5.1: المفاتيح الرقمية تُعامِل 0 كـ "غائب"
        _numeric_keys = ("sender_id", "message_id", "chat_id", "topic_id")
        for k, v in pairs:
            if v is None:
                continue
            existing = merged.get(k)
            if k in _numeric_keys:
                missing = (
                    existing is None
                    or existing == ""
                    or (isinstance(existing, (int, float)) and existing == 0)
                )
            else:
                missing = existing is None or existing == "" or existing == "#"
            if missing:
                merged[k] = v
        return merged
    except Exception:
        return data


def build_alert_html(
    data: Dict[str, Any],
    analysis: Optional[Dict[str, Any]] = None,
    *,
    msg_link: Optional[str] = None,
    group_link: Optional[str] = None,
    chat_username: Optional[str] = None,
    sender_username: Optional[str] = None,
    contact_target: Optional[ContactTarget] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """يبني القالب الموحد للتنبيه (HTML) + الأزرار الأربعة (صف واحد).

    يعيد dict:
      text           — نص التنبيه الكامل (parse_mode="HTML") بالبطاقة
      buttons        — Inline keyboard كامل: [[صف الأزرار الأربعة]] | []
      button_kwargs  — معاملات build_alert_buttons (لإعادة البناء بدون
                       زر «مراسلة» عند رفض tg://user)
      contact_method — username | mention_button | text_only
      msg_link       — رابط الرسالة المستخدم | None
      display        — الاسم المعروض للمرسل

    القيم الواردة من msg_link/group_link/chat_username/sender_username
    تتفوق على قيم data (هي نتيجة محلل v10.5 المُحسَّن). لا يرفع استثناء
    أبداً — فشل-آمن: بيانات ناقصة تعني أزراراً محذوفة بصدق.
    """
    try:
        data = _fill_from_context(data, context)
    except Exception:
        pass
    try:
        sender_id = int(data.get("sender_id") or 0)
    except Exception:
        sender_id = 0

    # ── username المرسل: قيمة المحلّل أولاً ثم الحدث ثم usernames المتعددة ──
    username = _clean_username(sender_username) or _clean_username(data.get("sender_username"))
    if not username:
        for _ru in (data.get("sender_usernames") or []):
            _raw = _ru if isinstance(_ru, str) else getattr(_ru, "username", None)
            _c = _clean_username(_raw)
            if _c:
                username = _c
                break

    # ══ v17.2 (الميزة الإلزامية): أسماء جهات الإرسال/الاستقبال (S_boot/B_Bot)
    # ليست بيانات الرسالة الأصلية ولا اسم مرسل أصلي — لا تُعرض ترويسةً ولا
    # بيانات معروضة ولا تُبنى منها روابط مراسلة (لا خلط قناة الاستقبال
    # بالمرسل الأصلي — المصدر: هوية القناة/البوت تتسرب عبر بيانات المرسل).
    if _mc_is_forbidden_identity_name(username):
        username = ""

    # ── v11.2: ContactTarget — الحل المركزي الوحيد لرابط المرسل (spec #7/#8) ──
    # الطرق الثلاث تُبنى هنا داخلياً عند عدم تمرير هدف جاهز من monitors
    # (المرسل هناك قد حلّ عبر nav resolver: حدث ← كاش الكيانات ← DB).
    # الاسم والزر سيستخدمان نفس selected_url حصراً (spec #16).
    target = contact_target
    if target is None:
        target = _resolve_contact_target(
            sender_id=sender_id,
            username=username,
            usernames=data.get("sender_usernames"),
            first_name=data.get("sender_first_name"),
            last_name=data.get("sender_last_name"),
            display=data.get("sender_display"),
            sender_type=data.get("sender_type") or "",
            is_bot=data.get("sender_is_bot"),
            is_deleted=data.get("sender_is_deleted"),
        )

    # ── الاسم المعروض (سقف 128 حرفاً — حماية حد 4096) ──
    # ── الاسم المعروض (spec #17) — الأولوية: display ← أول+أخير ←
    #    username ← fallback؛ سقف 128 حرفاً حمايةً لحد 4096 ──
    # v14.9.3 (الصيغة المرجعية الموحدة): الاسم الظاهر في البطاقة = 
    # «@username» عند توفره وإلا اسم المرسل — مطابق للقناة المرجعية
    # (👤 @qiiwuii / 👤 F). B_Bot مُخفى نهائياً من نص البطاقة — هوية
    # المرسِل تأتي من تيليجرام نفسه عند النشر بهوية القناة الهدف.
    display = (
        str(data.get("sender_display") or "").strip()
        or (target.display_name or "").strip()
        or "مرسل غير محدد"
    )
    # v17.2: أسماء جهات الإرسال/الاستقبال لا تُعرض كاسم المرسل الأصلي —
    # والاسم الظاهر بلا username يبقى الاسم والID بصورة طبيعية (بلا قيم
    # وهمية @None/@Unknown).
    if _mc_is_forbidden_identity_name(display):
        display = ""
    if len(display) > 128:
        display = display[:127] + "…"
    display = display.strip() or "مرسل غير محدد"
    # v17.2 (الميزة الإلزامية): حفظ وعرض الاسم + Username إن وجد — بلا
    # إخفاء الاسم عند وجود يوزرنيم؛ بلا username → الاسم فقط، وبلا اسم
    # → @username فقط، وبلا الاثنين → «مرسل غير محدد» (بلا قيم وهمية).
    # اليوزرنيم يُعرض فقط بشكله الصالح (المواصفة 7: يوزرنيم غير صالح لا
    # يُعرض — لا قيم مضللة) — نفس regex الموحد.
    if username and _mc_is_active_username(username) \
            and display != "مرسل غير محدد" \
            and display.lstrip("@").lower() != username.lower():
        header_name = f"{display} — @{username}"
    elif username and _mc_is_active_username(username):
        header_name = f"@{username}"
    else:
        header_name = display

    # ── سطرا البطاقة (v14.9.3 — الصيغة المرجعية حرفياً) ──
    # ══ v17.4 (طلب المالك — القالب الأدنى الإلزامي): نص التنبيه = النص
    # الأصلي كما ورد حرفياً فقط + الزران. حُذفت نهائياً من نص التنبيه
    # الظاهر: ترويسة اسم المرسل (👤 ...)، «نص الرساله :»، «رابط الرساله :»
    # والرابط كنص ظاهر، معرف المرسل، أسماء قنوات التنبيهات (S_boot/B_Bot)،
    # «🏷 قاعدة:» — وأي ترويسة أو تسمية أخرى.
    # البيانات كلها تبقى عاملة في الخلفية: contact_method والأزرار أدناه
    # تُبنى من button_kwargs، وقاعدة البيانات (v17.3) تحفظ كل بيانات كل
    # تنبيه، والروابط تبقى في الزرين «مراسلة»/«عرض الرسالة» حصراً.
    if target.username_url:
        contact_method = "username"
    elif target.user_id_url:
        contact_method = "mention_button"
    else:
        contact_method = "text_only"
    # ══ v17.3 (طلب المالك): معرف المرسل ومعرف المجموعة لا يُعرَضا في نص
    # التنبيه — يبقيان عاملين في الخلفية حصراً (بناء الأزرار، أعمدة قاعدة
    # البيانات الجديدة v17.3، اللوغ، ردّ callback الاحتياطي). لا سطر
    # «المرسل : ID» ولا سطر «المحادثة :» في البطاقة المعروضة إطلاقاً —
    # sender_id يُمرر للخلفية عبر button_kwargs وchat_id عبر بناء روابط
    # القروب أدناه.
    # v17.4: سطر «🏷 قاعدة:» حُذف من نص التنبيه أيضاً (أي تسمية ممنوعة) —
    # rule_tag يبقى في الخلفية (entity pack/اللوق) من analysis مباشرة.

    # ── روابط الرسالة/القروب الحقيقية (المصدر الوحيد v17.0.0) ──
    # الخطوة 3 (المواصفة): الرابط في الزر = الرابط في سطر «رابط الرساله»
    # في النص حرفياً. رابط محلّل nav (مؤكد) يُقبَل بعد حقن الموضوع فيه،
    # وإلا يُبنى من ids عبر message_context.build_group_urls — ومن عنوان
    # القروب لا يُبنى رابط أبداً. fallback tg:// يُشتق من الرابط المعروض
    # نفسه (سلّم إعادة الإرسال عند BUTTON_URL_INVALID — الخطوة 4).
    link = str(msg_link or "").strip()
    if link in ("", "#"):
        link = ""
    if link:
        # مواصفة 3-3: الموضوع يُحقن في الرابط المؤكد أيضاً (General لا يُضاف)
        link = _mc_inject_topic(link, data.get("topic_id"))
        # رابط غير صالح الشكل (ليس رابط رسالة t.me) = لا رابط
        if not _mc_parse_tme_link(link):
            link = ""
    if not link:
        _primary, _fb = _mc_build_group_urls(
            {"chat_username": chat_username
             if chat_username is not None else data.get("chat_username"),
             "topic_id": data.get("topic_id")},
            data.get("chat_id"),
            {"message_id": data.get("message_id")},
            # v17.6: حقائق DB تعوّض فشل الحل الحي/غياب اليوزرنيم
            # (resolve_chat_username عبر get_message_link_facts)، وبلا
            # msg_id صالح → جذر القروب (root) بدل حذف الزر.
            link_facts=data.get("_v176_link_facts"),
        )
        link = _primary or ""
    fb_link = _mc_fallback_for_link(link) if link else None
    # جذر القروب — v17.1 (تحديث المالك): وجهة زر «جروب» عند غياب msg_id
    # صالح (group_link=root بدل الحذف)؛ يُحذف الزر فقط إن لم يوجد أي رابط.
    glink = build_group_link(data, chat_username) or ""
    if not glink:
        # v17.1: جذر مُحلول من المستدعي (nav_resolver — دعوات/يوزرنيم حي)
        # يُحترم حين يخفق البناء الداخلي — بوابة الشكل قبل أي استخدام.
        _gl_param = str(group_link or "").strip()
        if _gl_param and _gl_param != "#" and is_safe_button_url(_gl_param):
            glink = _gl_param

    # ── جسم التنبيه — النص الأصلي كما ورد حرفياً (الأسطر واللغة والرموز
    # والروابط)، مهرباً HTML فقط كي لا تُفسد وسوم المستخدم الشكل. الحاجز
    # الوحيد: حد تيليجرام 4096 للرسالة كلها (قص مع "…" وتحذير لوج).
    # v17.4: بلا نص (وسائط/فارغ) → وصف واضح صادق — لا تنبيه فارغ ولا تعطيل.
    # ══ v17.8 (طلب المالك): اتجاه RTL الموحد — المعالج المركزي الوحيد
    # (contact_target.apply_alert_rtl_layout) يثبّت اتجاه كل سطر عربي بمحرف
    # RLM غير المرئي في بداية السطر حصراً — صفر تغيير في المحتوى الظاهر
    # (الروابط/الأرقام/المعرفات بقيمها الحرفية)، والأسطر الإنجليزية كما هي.
    # يُطبّق على النص الخام قبل التهراب (كشف أول-قوي على المحارف الأصلية)
    # وقبل القص (تحسب المحارف المضافة في حد 4096 تلقائياً).
    # ══ v18.4.0 (مواصفة بطاقة التنبيه): بطاقة الأعضاء = سطران وزران —
    # سطر 1: اسم المرسل + القوسان عند وجود تصنيف مشرفين («أحمد الزهراني
    # (كذاب)») — بلا إيموجي ولا وقت ولا حالة ولا رقم طلب ولا حقول إدارية.
    # MEMBERS_LABEL_DISPLAY: full/soft/off (من data عبر monitors من CFG).
    # سطر 2: النص الأصلي حرفياً كما كان (لا تغيير في جمع الرسائل).
    _label_key = str(data.get("_sender_label") or "")
    _label_mode = str(data.get("_members_label_display") or "full")
    _name_line_raw = _sc_member_name_line(display, _label_key, _label_mode)
    raw_body = resolve_alert_body_text(data.get("text"), data.get("media_type"))
    _rtl_stats: Dict[str, int] = {}
    raw_body = _apply_alert_rtl(raw_body, stats_out=_rtl_stats)
    _name_line_rtl = _apply_alert_rtl(_name_line_raw)

    overhead = 16 + min(len(_name_line_rtl) + 1, 160)  # سطر الاسم + فاصل
    budget = max(TELEGRAM_MAX_TEXT_LEN - overhead, 256)
    safe_text = escape_alert_body(raw_body)
    if len(safe_text) > budget:
        cut = safe_text[: budget - 1].rstrip()
        cut = _PARTIAL_ENTITY_RE.sub("", cut)
        safe_text = cut + "…"
        logger.warning(
            f"⚠️ alert text truncated to Telegram 4096 limit "
            f"(escaped_len={len(safe_text)} budget={budget})"
        )
    text = escape_alert_body(_name_line_rtl) + "\n" + safe_text

    # ── v17.1: مرشّحو زر «مراسلة» من المصدر الوحيد (الخطوة 2) ──
    # usernames الكاملة (الأساسي أولاً) — لا username وحده؛ ثم tg://user?id
    # (عبر مسار MTProto-first) ثم tg://openmessage. contact_url القديم
    # (target.selected_url) لم يعد يُمرر للزر مباشرة؛ المرساة نفسها تبقى
    # mention في نص HTML مع fallback للنص العادي (heal بالضغط).
    _cand_usernames: List[str] = []
    if username:
        _cand_usernames.append(username)
    try:
        for _ru in (data.get("sender_usernames") or []):
            if isinstance(_ru, str):
                _cn = _mc_clean_username(_ru)
            elif isinstance(_ru, dict):
                _cn = _mc_clean_username(_ru.get("username"))
            else:
                _cn = _mc_clean_username(getattr(_ru, "username", None))
            if _cn and _cn != username and _cn not in _cand_usernames \
                    and not _mc_is_forbidden_identity_name(_cn):
                _cand_usernames.append(_cn)
    except Exception:
        pass
    _facts_v176: Dict[str, Any] = {}
    try:
        _rf = data.get("_v176_contact_facts")
        if isinstance(_rf, dict):
            _facts_v176 = _rf
    except Exception:
        _facts_v176 = {}
    contact_candidates_v17 = _mc_contact_candidates(
        sender_id, _cand_usernames,
        bool(data.get("sender_is_deleted")),
        sender_type=str(target.sender_type or data.get("sender_type") or ""),
        # v17.6: سلّم المسارات من حقائق DB — المسارات المحظورة مستبعدة،
        # والأسماء النشطة الصالحة (الأساسي أولاً) تُدمج أولاً. غياب facts
        # = السلوك القديم حرفياً (بلا تغيير).
        route_order=_facts_v176.get("route_order"),
        blocked_routes=_facts_v176.get("blocked_routes"),
        facts_usernames=_facts_v176.get("usernames"),
    )

    button_kwargs: Dict[str, Any] = {
        "sender_id": sender_id,
        "sender_username": username or None,
        "sender_name": display,
        "msg_link": link or None,
        # للتوافق/اللوج فقط — ليس وجهة زر «جروب» بعد v17 (الخطوة 3.4).
        "group_link": glink or None,
        # v17.0.0: سلّم مرشحي المراسلة + fallback رابط الرسالة (الخطوة 4).
        "contact_candidates": contact_candidates_v17,
        "group_url_fallback": fb_link,
        "sender_type": target.sender_type,
    }
    buttons = build_alert_buttons(**button_kwargs)

    return {
        "text": text,
        "buttons": buttons,
        "button_kwargs": button_kwargs,
        "contact_method": contact_method,
        "msg_link": link or None,
        "display": display,
        # v18.4.0 (بطاقة التنبيه): سطر اسم بطاقة الأعضاء الخام (قبل معالجة
        # RTL والتهراب) — يُمرر لمسار MTProto/T5 (build_alert_entity_pack)
        # كي تبقى بطاقة الأعضاء سطرين على كل المسارات حرفياً.
        "name_line": _name_line_raw,
        # v17.8: عدد أسطر التنبيه التي ثُبّت اتجاهها RTL (لللوج الموحد) —
        # 0 = معالج بلا أسطر عربية (إنجليزي صرف).
        "rtl_lines": int(_rtl_stats.get("lines", 0)),
        # v17.2: الاسم النهائي المعتمد (الاسم + « — @username») — يُمرّر
        # لمسار MTProto الاحتياطي (build_alert_entity_pack) لتوحيد الترويسة.
        "header_name": header_name,
        "contact_target": target,
    }


def _route_of_candidate(url: Any) -> str:
    """v17.6: مرشّح مراسلة → اسم مسار sender_route_health (لا تخمين)."""
    u = str(url or "").strip()
    if u.startswith("tg://openmessage"):
        return "openmessage"
    if u.startswith("tg://user?id="):
        return "user_id"
    if u.startswith("https://t.me/"):
        return "username"
    return "callback"


def _error_class_of(desc: str, default: str = "BUTTON_USER_INVALID") -> str:
    """أول رمز BUTTON_* من وصف خطأ تيليجرام — وإلا الافتراضي المُمرر."""
    try:
        m = re.search(r"BUTTON_[A-Z_]+", str(desc or "").upper())
        return m.group(0)[:60] if m else default
    except Exception:
        return default


class AlertBot:
    """مُرسِل التنبيهات عبر Telegram Bot API (aiohttp).

    * بلا توكن → enabled=False → مسار حسابات المستخدمين (fallback) يعمل
      كما هو بلا أعطال (شرط القبول رقم 6).
    * كل استدعاء send() يبني الحمولة من بيانات الرسالة نفسها عبر الدالة
      المركزية build_alert_buttons ويُرسل sendMessage بـ parse_mode="HTML"
      + link_preview_options معطّل + صف الأزرار الأربعة في صف واحد.
    """

    def __init__(
        self,
        token: Optional[str] = None,
        chat_id: Any = None,
        timeout: float = 12.0,
        max_retries: int = 3,
        db: Any = None,
    ) -> None:
        self.token = str(token or "").strip()
        try:
            self.chat_id = int(chat_id) if chat_id else 0
        except Exception:
            self.chat_id = 0
        self.timeout = float(timeout or 12.0)
        self.max_retries = max(1, int(max_retries or 3))
        # v17.6 (المرحلة 3): db اختياري — فحص الحظر الدائم من DB
        # (sender_route_health) بجليزة 60 ثانية فوق الذاكرة RAM القديمة
        # (واجهتها بلا تغيير)، وتتبّع نتيجة المسار الفعلي لكل إرسال.
        self.db = db
        self._v176_block_cache: Dict[Tuple[int, str], Tuple[float, bool]] = {}
        self.last_route_outcomes: Dict[str, Any] = {}
        self.last_link_context: Dict[str, Any] = {}
        self.bot_id: Optional[int] = None
        self.bot_username: Optional[str] = None
        self.last_error: Optional[str] = None
        # v11.5: مستوى السلّم الفعلي لآخر إرسال ناجح (يقرؤه monitors للتوثيق)
        self.last_tier: Optional[str] = None
        # v11.5: message_id لآخر تنبيه ناجح عبر Bot API — يستخدمه الرد التعويضي F
        self.last_alert_message_id: Optional[int] = None
        # v17.5 (مواصفة §5.6): اللوحة المسلّمة فعلاً من استجابة sendMessage
        # (result.reply_markup.inline_keyboard) بدل المتوقعة — أساس التحقق
        # الفعلي في الإيصالات.
        self.last_delivered_keyboard: Optional[str] = None
        # v11.0: عميل البوت الحي (alert_ui.AlertBotClient) — طبقة إرسال
        # احتياطية بالأزرار عند فشل Bot API. يُربط من main.initialize.
        self._client: Any = None
        # v11.8.1 (F-24): جلسة HTTP دائمة — كانت _post تفتح TLS handshake
        # جديداً لكل استدعاء (getMe/sendMessage/...) — إهدار زمن ومآخذ.
        self._session: Optional[Any] = None
        # v14.5.1: قفل إنشاء الجلسة — استدعاءان متزامنان على جلسة باردة
        # كانا يُنشئان جلستين ويُسرّبان واحدة.
        self._session_lock = asyncio.Lock()
        # ══ v14.9.1: حالة عضوية البوت في قناة الهدف — مصدر حالة الأزرار ══
        # زرا «مراسلة» و«عرض الرسالة» يُرفقان عبر Bot API حصراً؛ حسابات
        # المستخدمين تُسقط الأزرار (قيد منصة موثق — silent_drop).
        # None=لم يُفحص بعد | True=عضو (الأزرار تعمل) | False=غير عضو
        # (تنبيهات Bot API ستفشل 403 وتُسلّم بلا أزرار عبر fallback).
        self.membership_ok: Optional[bool] = None
        self.membership_status: str = ""
        self.membership_error: str = ""
        self._membership_last_check_ts: float = 0.0
        # إشارة طلب إصلاح ذاتي — يرفعها send() عند 403 not-member ويلتقطها
        # حلقة المراقبة في main (alertbot_membership watchdog).
        self._heal_requested: bool = False
        # ══ v15.0: استباقية الأزرار لكل تنبيه ══
        # callback اختياري يمثله main — يُستدعى فور اكتشاف فقدان عضوية
        # البوت (فحص استباقي قبل الإرسال أو 403 أثناء الإرسال) لإطلاق
        # الإصلاح الذاتي **حالياً** بدل انتظار دورة المراقبة (60s).
        self.on_membership_lost: Optional[Any] = None

    # ══ v17.6 (المرحلة 3-أ): فحص الحظر الدائم من DB بجليزة 60 ثانية ══
    # الذاكرة السلبية RAM القديمة (_TG_USER_BLOCKED) بقيّت كما هي — هذه
    # طبقة قراءة إضافية من sender_route_health (فشلان متتاليان = 6 ساعات)
    # فشل-آمنة بلا شبكة ولا استثناء.
    async def _v176_is_route_blocked(self, sid: int, route: str) -> bool:
        db = getattr(self, "db", None)
        if db is None or not sid or int(sid) <= 0:
            return False
        try:
            _key = (int(sid), str(route))
        except Exception:
            return False
        now = time.time()
        if _hp.cp_v2():
            # v19.6.0: لقطة الحظر في الذاكرة — لا استعلام DB قبل الإرسال
            try:
                _fast = db.route_blocked_fast(int(sid), str(route))
            except Exception:
                _fast = None
            if _fast is not None:
                _lp.inc("send_route_check_mem")
                return bool(_fast)
        try:
            c = self._v176_block_cache.get(_key)
            if c and (now - c[0]) < 60.0:
                _lp.inc("send_route_check_cache_hit")
                return bool(c[1])
        except Exception:
            pass
        blocked = False
        _t_rb = time.perf_counter()
        try:
            blocked = bool(await db.is_sender_route_blocked(int(sid), str(route)))
        except Exception:
            blocked = False
        _lp.rec("send_route_check_db_ms", (time.perf_counter() - _t_rb) * 1000.0, maxlen=1000)
        _lp.inc("send_route_check_db_miss")
        try:
            self._v176_block_cache[_key] = (now, bool(blocked))
            if len(self._v176_block_cache) > 4096:
                self._v176_block_cache.clear()
        except Exception:
            pass
        return blocked

    def _v176_note_route_failure(self, built: Dict[str, Any], idx: int, desc: str) -> None:
        """v17.6 (المرحلة 3-أ): سجّل رفض مرشّح مراسلة (BUTTON_USER_*) لمساره
        الفعلي — يُكتب لاحقاً إلى sender_route_health بواسطة deliver_alert."""
        try:
            bk = built.get("button_kwargs") or {}
            cands = list(bk.get("contact_candidates") or [])
            route = _route_of_candidate(cands[idx]) if 0 <= idx < len(cands) else "user_id"
            prev = dict(getattr(self, "last_route_outcomes", {}) or {})
            failed = list(prev.get("failed") or [])
            failed.append((route, _error_class_of(desc)))
            self.last_route_outcomes = {
                "sender_id": int(bk.get("sender_id") or 0),
                "ok": str(prev.get("ok") or ""),
                "failed": failed,
            }
        except Exception as _e:
            logger.debug(f"v176 route failure note skipped: {type(_e).__name__}")

    def _v176_capture_success_context(
        self, built: Dict[str, Any], method: str, idx: int, url_fallback_used: bool
    ) -> None:
        """v17.6 (المرحلة 3-ب): نتيجة المسار الناجح + سياق الروابط الفعلي
        (المستخدم للبناء) — يُكتب لاحقاً إلى alerts/alert_deliveries."""
        try:
            bk = built.get("button_kwargs") or {}
            cands = list(bk.get("contact_candidates") or [])
            if method == "username":
                route = "username"
            elif method == "mention_button":
                route = _route_of_candidate(cands[idx]) if 0 <= idx < len(cands) else "callback"
            else:
                route = ""
            prev = dict(getattr(self, "last_route_outcomes", {}) or {})
            self.last_route_outcomes = {
                "sender_id": int(bk.get("sender_id") or 0),
                "ok": route,
                "failed": list(prev.get("failed") or []),
            }
            ml = str(bk.get("msg_link") or "").strip() or None
            mlk = ""
            if ml:
                p = _mc_parse_tme_link(ml) or {}
                mlk = (str(p.get("kind") or "none") + ("_topic" if p.get("topic") else "")) or "none"
            self.last_link_context = {
                "contact_candidates": cands,
                "contact_route": route or "none",
                "msg_link": ml,
                "msg_link_kind": mlk or "none",
                "msg_link_fallback": bk.get("group_url_fallback") or None,
                "group_link_fallback": bk.get("group_url_fallback") or None,
                "link_used": ("fallback" if url_fallback_used else ("primary" if ml else "none")),
                "sender_type": str(bk.get("sender_type") or ""),
            }
        except Exception as _e:
            logger.debug(f"v176 success context capture skipped: {type(_e).__name__}")

    async def _get_session(self) -> Any:
        """جلسة مشتركة معاد استخدامها (F-24) — يُعاد إنشاؤها إن أُغلقت.

        v14.5.1: فحص مزدوج تحت قفل — race سابق بين async send() calls
        كان يُنشئ جلستين متزامنتين ويُسرّب واحدة.
        """
        if self._session is None or self._session.closed:
            async with self._session_lock:
                if self._session is None or self._session.closed:
                    _tc = _lp.make_aiohttp_trace()
                    _conn = None
                    if _hp.cp_v2():
                        # v19.6.0: الافتراضي 15 ث يغلق الاتصال بين التنبيهات
                        # المتباعدة فيدفع كل تنبيه مصافحة TCP+TLS جديدة
                        # (~2 RTT إضافية). اتصال دافئ = رحلة واحدة للإرسال.
                        try:
                            _ka = float(_os_v196.getenv("ALERT_HTTP_KEEPALIVE_S", "120") or 120)
                        except Exception:
                            _ka = 120.0
                        _conn = aiohttp.TCPConnector(keepalive_timeout=max(15.0, _ka),
                                                     ttl_dns_cache=600)
                    self._session = aiohttp.ClientSession(
                        connector=_conn,
                        timeout=aiohttp.ClientTimeout(total=self.timeout),
                        trace_configs=[_tc] if _tc is not None else None,
                    )
        return self._session

    def start_keepwarm(self) -> None:
        """v19.6.0: getMe خفيف عند الخمول ليبقى اتصال Bot API دافئاً."""
        if not _hp.cp_v2() or not self.token:
            return
        try:
            period = float(_os_v196.getenv("ALERT_HTTP_KEEPWARM_S", "40") or 40)
        except Exception:
            period = 40.0
        if period <= 0:
            return
        t = getattr(self, "_keepwarm_task", None)
        if t is not None and not t.done():
            return

        async def _loop() -> None:
            while True:
                await asyncio.sleep(period / 2.0)
                try:
                    if time.time() - float(getattr(self, "_last_http_at", 0.0) or 0.0) >= period:
                        await self._post("getMe", {})
                        _lp.inc("http_keepwarm")
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

        self._keepwarm_task = asyncio.get_running_loop().create_task(_loop(), name="alert_keepwarm")

    async def aclose(self) -> None:
        """إغلاق الجلسة الدائمة — يُستدعى من main.stop."""
        _kw = getattr(self, "_keepwarm_task", None)
        if _kw is not None and not _kw.done():
            _kw.cancel()
        if self._session is not None and not self._session.closed:
            try:
                await self._session.close()
            except Exception:
                pass
        self._session = None

    # ── الحالة ──
    @property
    def enabled(self) -> bool:
        """توكن + قناة هدف = البوت جاهز. غير ذلك → fallback مباشرة."""
        return bool(self.token) and bool(self.chat_id)

    def set_client(self, client: Any) -> None:
        """v11.0: ربط عميل البوت الحي (AlertBotClient) كطبقة إرسال احتياطية
        بالأزرار — يُستدعى من main.initialize بعد start() الناجح فقط."""
        self._client = client

    # ── v14.9.1: حالة العضوية (أزرار التنبيهات) ──
    def _note_membership(
        self, ok: bool, status: str = "", error: str = ""
    ) -> None:
        """تحديث حالة العضوية — القيم تُعرض في /health/full عبر status_snapshot."""
        self.membership_ok = bool(ok)
        self.membership_status = str(status or "")[:40]
        self.membership_error = str(error or "")[:160]
        self._membership_last_check_ts = time.time()

    # ── v15.0: استباقية العضوية (أزرار فعّالة لكل تنبيه) ──
    def _notify_membership_lost(self) -> None:
        """إطلاق الإصلاح الفوري (حدثي) عند فقدان العضوية — بلا انتظار
        دورة الـwatchdog. يشغّل callback الخاص بـmain إن وُجد، ويترك
        _heal_requested=True كضمانة إضافية للـwatchdog.
        بلا استثناءات — فشل الـcallback لا يؤثر على الإرسال."""
        self._heal_requested = True
        _contact_metric("membership_precheck_heal")
        cb = self.on_membership_lost
        if cb is None:
            return
        try:
            result = cb()
            if asyncio.iscoroutine(result):
                spawn_bg(result, name="alertbot_heal_membership_lost")
        except Exception as e:
            logger.debug(
                f"[ALERT] membership_lost callback error: {type(e).__name__}"
            )

    async def _pre_send_membership_check(self) -> None:
        """فحص عضوية استباقي قبل الإرسال (TTL-driven) — للحالة المعروفة بفقدها.

        v15.0 — طلب المالك «الأزرار فعّالة لكل تنبيه»: كان فقدان العضوية
        يُكتشف فقط بعد فشل أول تنبيه (403) — الآن عندما تكون الحالة
        membership_ok=False (غير عضو — مُثبت من فحص سابق) وانتهى TTL
        الفحص (ALERT_BOT_MEMBERSHIP_TTL_S، افتراضي 300s) يُعاد الفحص
        قبل الإرسال مباشرة: قد يكون البوت أُعيد يدوياً للقناة — يُصبح
        Bot API متاحاً بالأزرار من أول تنبيه، وإذا ما زال مفقوداً يُطلق
        الإصلاح الفوري قبل الإرسال لا بعده.

        الحالة None (غير مُفحوصة) تبقى مسؤولية فحص الإقلاع
        (check_membership في _alert_bot_boot_check) — والفشل السريع 403
        أثناء الإرسال يطلق الإصلاح الفوري (_notify_membership_lost)
        فتُغطى دورة كاملة بلا فحص زائد في المسار الساخن.
        فحص HTTP واحد فقط عند انتهاء TTL — فشل-آمن تماماً."""
        try:
            if self.membership_ok is not False:
                # True → الأزرار تعمل | None → غير مُفحوص (فحص الإقلاع يملكه،
                # و403 أثناء الإرسال يطلق الإصلاح الفوري فوراً).
                return
            ttl = max(30, int(getattr(CFG, "ALERT_BOT_MEMBERSHIP_TTL_S", 300) or 300))
            if (time.time() - self._membership_last_check_ts) < ttl:
                return
            _contact_metric("membership_precheck_run")
            await self.check_membership()
            if self.membership_ok is False:
                logger.warning(
                    "[ALERT] membership PRE-SEND check: bot NOT member — "
                    "triggering instant heal before send "
                    "(v15.0 proactive buttons guarantee)"
                )
                self._notify_membership_lost()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(
                f"[ALERT] pre-send membership check skipped: {type(e).__name__}"
            )

    def status_snapshot(self) -> Dict[str, Any]:
        """لقطة حالة أزرار التنبيهات (عضوية البوت) — تُعرض في /health/full.

        مفاتيح ثابتة وبلا أسرار إطلاقاً (اسم البوت وحالة العضوية فقط).
        فشل-آمن: أي خلل يعيد لقطة صادقة بدل استثناء."""
        try:
            age: Optional[float] = None
            if self._membership_last_check_ts:
                age = round(time.time() - self._membership_last_check_ts, 1)
            return {
                "enabled": bool(self.enabled),
                "bot_username": self.bot_username,
                "membership_ok": self.membership_ok,
                "membership_status": self.membership_status or None,
                "membership_error": self.membership_error or None,
                "membership_last_check_age_s": age,
                "heal_requested": bool(self._heal_requested),
            }
        except Exception:
            return {"enabled": bool(self.enabled), "membership_ok": None}

    # ── Bot API primitives ──
    async def _post(self, method: str, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """POST واحد إلى Bot API — يعيد (http_status, json_body).
        الرد غير-JSON لا يرفع استثناء (يُغلف في description)."""
        url = f"{BOT_API_BASE}/bot{self.token}/{method}"
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        session = await self._get_session()  # v11.8.1 (F-24): reuse TLS
        _tctx: Dict[str, Any] = {}
        async with session.post(url, json=payload, timeout=timeout,
                                trace_request_ctx=_tctx) as resp:
            # v19.6.0: RTT النواة للاتصال قبل قراءة الجسم (الاتصال ما زال مرتبطاً)
            try:
                _conn = getattr(resp, "connection", None)
                _tr = getattr(_conn, "transport", None) if _conn is not None else None
                _tctx["rtt_ms"] = _lp.tcp_rtt_ms(
                    _tr.get_extra_info("socket") if _tr is not None else None)
            except Exception:
                pass
            try:
                body = await resp.json(content_type=None)
                if not isinstance(body, dict):
                    body = {"description": str(body)[:200]}
            except Exception:
                try:
                    raw = await resp.text()
                except Exception:
                    raw = ""
                body = {"description": raw[:200]}
            _tctx["t_done"] = time.perf_counter()
            self._last_http = _lp.http_finish(_tctx, method)
            self._last_http_at = time.time()
            return resp.status, body

    async def send_plain(
        self,
        text: str,
        chat_id: Optional[int] = None,
        silent: bool = True,
    ) -> Tuple[bool, str]:
        """v14.6.0 Activity Maintenance: إرسال رسالة نصية بسيطة بهوية B_Bot.

        رسالة النشاط الدورية + التحذيرات الإدارية — بلا قوالب ولا أزرار ولا
        parse_mode (النص كما هو). محاولة واحدة فقط (رسالة النشاط تكرارية
        بالتصميم — فشلها يعاد تلقائياً في الدورة التالية بعد backoff).
        لا ترمي استثناءات؛ يعيد (ok, reason) ويحدّث last_error.

        * chat_id=None → chat_id الافتراضي للبوت (TARGET_GROUP_ID).
        * silent=True → disable_notification (رسالة النشاط لا تُزعج الأعضاء
          بالإشعارات لكنها تظهر في القناة وتحافظ على النشاط).
        """
        if not self.enabled:
            return False, "no_alert_bot_token"
        try:
            target = int(chat_id) if chat_id else self.chat_id
        except Exception:
            target = 0
        if not target:
            return False, "no_target_chat"
        payload: Dict[str, Any] = {
            "chat_id": target,
            "text": str(text or "").strip()[:4000] or "\u200f",
            "disable_notification": bool(silent),
            "link_preview_options": {"is_disabled": True},
        }
        try:
            status, body = await self._post("sendMessage", payload)
            if status == 200 and isinstance(body, dict) and body.get("ok"):
                return True, "ok"
            desc = ""
            try:
                desc = str(body.get("description") or "")[:120]
            except Exception:
                pass
            reason = f"http_{status}:{desc}" if desc else f"http_{status}"
            self.last_error = reason
            return False, reason
        except Exception as e:
            reason = f"{type(e).__name__}: {str(e)[:120]}"
            self.last_error = reason
            return False, reason

    async def send_bots_relay_card(
        self,
        html_text: str,
        button: Optional[Tuple[str, str]] = None,
        chat_id: Optional[int] = None,
        silent: bool = False,
    ) -> Tuple[bool, str]:
        """v18.6 محوّل بوتات الطلبات: بطاقة HTML (بزر اختياري) إلى قناة التنبيهات.

        رسالة واحدة بلا إعادة محاولة داخلية — الإعادات مسؤولية المستدعي
        (_relay_send_with_retry في monitors.py). يعيد (ok, reason) ولا يرمي
        استثناءات، ويحدّث last_error عند الفشل. الزر المعطوب لا يمنع
        إرسال البطاقة نفسها.
        """
        if not self.enabled:
            return False, "no_alert_bot_token"
        try:
            target = int(chat_id) if chat_id else self.chat_id
        except Exception:
            target = 0
        if not target:
            return False, "no_target_chat"
        payload: Dict[str, Any] = {
            "chat_id": target,
            "text": str(html_text or "").strip()[:4000] or "\u200f",
            "parse_mode": "HTML",
            "disable_notification": bool(silent),
            "link_preview_options": {"is_disabled": True},
        }
        try:
            if button and len(button) >= 2 and str(button[0]).strip() and str(button[1]).strip():
                payload["reply_markup"] = {
                    "inline_keyboard": [
                        [{"text": str(button[0])[:64], "url": str(button[1])}]
                    ]
                }
        except Exception:
            pass  # زر معطوب لا يمنع البطاقة
        try:
            status, body = await self._post("sendMessage", payload)
            if status == 200 and isinstance(body, dict) and body.get("ok"):
                return True, "ok"
            desc = ""
            try:
                desc = str(body.get("description") or "")[:120]
            except Exception:
                pass
            reason = f"http_{status}:{desc}" if desc else f"http_{status}"
            self.last_error = reason
            return False, reason
        except Exception as e:
            reason = f"{type(e).__name__}: {str(e)[:120]}"
            self.last_error = reason
            return False, reason

    async def get_me(self) -> Optional[Dict[str, Any]]:
        """getMe — يتحقق من صلاحية التوكن ويخزّن هوية البوت (id/username)."""
        if not self.token:
            return None
        try:
            status, body = await self._post("getMe", {})
            if status == 200 and body.get("ok"):
                result = body.get("result") or {}
                self.bot_id = result.get("id")
                self.bot_username = result.get("username")
                return result
            self.last_error = f"getMe_{status}:{str(body.get('description') or '')[:120]}"
            logger.warning(f"⚠️ AlertBot getMe failed: {self.last_error}")
        except Exception as e:
            self.last_error = f"getMe_error:{type(e).__name__}"
            logger.warning(f"⚠️ AlertBot getMe error: {type(e).__name__}: {e}")
        return None

    async def register_commands(self) -> bool:
        """v18.5.0: تسجيل قائمة أوامر البوت عبر Bot API (setMyCommands).

        المصدر الوحيد bot_commands.COMMANDS (نفس أوامر المالك حرفياً) —
        نطاق افتراضي + نطاق عربي. مسار موازٍ لتسجيل alert_ui (Telethon
        SetBotCommands) — كلاهما متماثل ومتكرر بلا ضرر، فتُسجّل القائمة
        حتى لو تعطل أحد المسارين. يعيد True عند نجاح المسارين أو أحدهما.
        """
        if not self.enabled:
            return False
        try:
            from bot_commands import commands_for_menu
            cmds = commands_for_menu()
        except Exception as e:
            logger.warning(f"⚠️ commands_for_menu unavailable: "
                           f"{type(e).__name__} — قائمة الأوامر لن تُحدَّث")
            return False
        ok_any = False
        for lang in ("", "ar"):
            try:
                status, body = await self._post(
                    "setMyCommands",
                    {"commands": cmds, "language_code": lang},
                )
                if status == 200 and isinstance(body, dict) and body.get("ok"):
                    ok_any = True
                else:
                    desc = str((body or {}).get("description") or "")[:120]
                    logger.warning(
                        f"⚠️ setMyCommands(lang={lang or 'default'}) failed: "
                        f"http_{status} {desc}")
            except Exception as e:
                logger.warning(f"⚠️ setMyCommands(lang={lang or 'default'}) "
                               f"error: {type(e).__name__}: {str(e)[:120]}")
        if ok_any:
            logger.info(f"✅ قائمة أوامر البوت مسجلة عبر Bot API: "
                        f"{len(cmds)} أمراً (default + ar)")
        return ok_any

    async def check_membership(self) -> Optional[str]:
        """فحص عضوية البوت في TARGET_GROUP_ID عبر getChatMember.

        يُستدعى عند الإقلاع: البوت غير العضو سيفشل sendMessage — يُسجَّل
        تحذير واضح (أضف البوت للقناة، يفضل أدمن). لا يرفع استثناءً
        ولا يوقف الإقلاع أبداً. يعيد status العضوية أو None."""
        if not self.enabled:
            return None
        if self.bot_id is None:
            if await self.get_me() is None:
                logger.warning(
                    "⚠️ ALERT_BOT_TOKEN غير صالح — بوت التنبيهات معطّل وستُرسل "
                    "التنبيهات من حسابات المستخدمين (fallback) بدون أزرار"
                )
                return None
        try:
            status, body = await self._post(
                "getChatMember", {"chat_id": self.chat_id, "user_id": self.bot_id}
            )
            if status == 200 and body.get("ok"):
                st = str((body.get("result") or {}).get("status") or "")
                if st in ("member", "administrator", "creator"):
                    self._note_membership(True, st, "")
                    logger.info(
                        f"✅ alert-bot membership ok: @{self.bot_username} عضو في "
                        f"قناة الهدف (status={st})"
                    )
                else:
                    self._note_membership(False, st, f"status={st or 'unknown'}")
                    logger.warning(
                        f"⚠️ بوت التنبيهات @{self.bot_username} ليس عضواً في "
                        f"TARGET_GROUP_ID ({self.chat_id}) — status={st or 'unknown'}. "
                        f"أضف البوت إلى قناة الهدف (يفضل رفعه أدمن) وإلا ستفشل "
                        "تنبيهاته وسيُستخدم مسار حسابات المستخدمين بدون أزرار."
                    )
                return st or None
            desc = str(body.get("description") or "")[:120]
            if "not a member" in desc.lower():
                # ══ v14.9.1: رفض حقيقي من تيليجرام — البوت غير عضو ══
                self._note_membership(False, "", f"http_{status}:{desc}")
            elif self.membership_ok is None:
                # لم يتحقق أي فحص سابق ناجح — نعلم الحالة بصدق
                self._note_membership(False, "", f"http_{status}:{desc}")
            else:
                # فشل عابر (شبكة/مهلة) بعد تحقق ناجح سابق — نحفظ السبب
                # دون قلب آخر حالة مثبتة.
                self.membership_error = f"http_{status}:{desc}"
                self._membership_last_check_ts = time.time()
            logger.warning(
                f"⚠️ alert-bot membership check failed: HTTP {status} "
                f"{desc} — تأكد أن البوت "
                "عضو في TARGET_GROUP_ID (يفضل أدمن)"
            )
        except Exception as e:
            logger.warning(f"⚠️ alert-bot membership check error: {type(e).__name__}: {e}")
            if self.membership_ok is None:
                self._note_membership(False, "", f"error:{type(e).__name__}")
        return None

    # ── الإرسال ──
    def _build_payload(
        self,
        built: Dict[str, Any],
        include_user_button: bool = True,
        sanitize_tg: bool = False,
        contact_candidate_index: int = 0,
        use_group_fallback: bool = False,
        no_buttons: bool = False,
        force_contact_callback: bool = False,
        extra_rows: Optional[List[List[Dict[str, Any]]]] = None,
        chat_id: Optional[int] = None,
        card_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """حمولة sendMessage — الدالة المركزية build_alert_buttons تبني
        صف الأزرار الموحد [ @username|مراسلة ][ جروب ] (v14.9.2).
        الزر بلا بيانات لا يُعرض إطلاقاً؛ include_user_button=False بعد
        رفض مرشّحات المراسلة كلها (يسقط زر المرسل فقط)؛ sanitize_tg=True
        بعد رفض عام للوحة (يحذف أزرار tg:// ويبقي t.me الصالحة عالمياً).
        v17.0.0 (مواصفة الخطوة 4): contact_candidate_index>0 يستخدم المرشّح
        التالي من contact_candidates؛ use_group_fallback=True يستبدل رابط
        الرسالة بالـ tg:// fallback (tg://resolve/tg://privatepost)؛
        no_buttons=True يبني نسخة نصية بلا لوحة (آخر مقعد — الأزرار المعطوبة
        تُحذف والتنبيه يصل نصاً بروابطه القابلة للنقر)؛
        v17.1: force_contact_callback=True بعد نُفد مرشّحات المراسلة عند
        BUTTON_USER_* — زر callback الاحتياطي «مراسلة» يحلّ محلّ زر URL."""
        kwargs = dict(built.get("button_kwargs") or {})
        _fb = kwargs.pop("group_url_fallback", None)
        if use_group_fallback and _fb:
            kwargs["msg_link"] = _fb
        idx = int(contact_candidate_index or 0)
        if idx > 0:
            kwargs["contact_candidate_index"] = idx
            # التسمية الصادقة للمرشّح المتقدم — @username كان مرشّح مرفوض
            kwargs["sender_username"] = None
        kb = build_alert_buttons(
            include_user_button=include_user_button,
            force_contact_callback=force_contact_callback, **kwargs)
        if sanitize_tg:
            kb = [
                [b for b in row if not str(b.get("url") or "").startswith("tg://")]
                for row in kb
            ]
            kb = [row for row in kb if row]
        if no_buttons:
            kb = []
        # ══ v16.3.0: بوابة السلك — آخر حاجز قبل Bot API ══
        # زر برابط لا يطابق شكل تيليجرام (فراغ/مخطط/بنية مكسورة) يُحذف بصدق
        # هنا بدل رفض الحمولة كلها (BUTTON_URL_INVALID → إعادة إرسال)،
        # والتكرار (نص، رابط) من مسارات إعادة البناء يُزال. الأزرار الصالحة
        # تبقى كما هي حرفياً — لا أثر على التنبيه السليم.
        try:
            kb, _gate_dropped = sanitize_alert_buttons(kb)
            if _gate_dropped:
                logger.warning(
                    f"[ALERT] buttons_gate dropped={_gate_dropped} "
                    "(unsafe_or_duplicate_url) — الصالح باقٍ والتنبيه يُرسل"
                )
        except Exception:
            pass
        # ══ v18.3.0 (المرحلة ب — بطاقة المشرفين): صفوف إضافية تُلحق بعد بوابة
        # السلك — callback-only حصراً من supervisor_card.supervisor_rows
        # (بلا url/copy) فلا تتأثر بوابة الروابط ولا سلّم المرشّحات، وتُسحق
        # دفاعياً على 64 بايت هنا أيضاً (نفس سقف _convert_row).
        if extra_rows:
            try:
                _sv_rows: List[List[Dict[str, Any]]] = []
                for _row in extra_rows:
                    _r = [
                        {"text": str(b.get("text") or ""),
                         "callback_data": str(b.get("callback_data") or "")[:64]}
                        for b in (_row or [])
                        if str(b.get("text") or "").strip()
                        and str(b.get("callback_data") or "").strip()
                    ]
                    if _r:
                        _sv_rows.append(_r)
                if _sv_rows:
                    kb = kb + _sv_rows
            except Exception as _sv_err:
                logger.debug(f"extra_rows attach skipped: {type(_sv_err).__name__}")
        payload: Dict[str, Any] = {
            # v18.4.0/18.4.1: chat_id اختياري — نسخة قناة المشرفين (سالب)
            # أو خاص مشرف (موجب) على البوت نفسه، None ⇒ الوجهة الافتراضية
            # (TARGET_GROUP_ID للأعضاء أو ADMIN_ALERT_CHAT_ID للتوافق
            # الخلفي).
            "chat_id": int(chat_id) if chat_id else self.chat_id,
            # v18.4.0: card_text — قالب بطاقة المشرفين الكامل يغطي القالب
            # الموحد للأعضاء (build_alert_html بني الأزرار نفسها).
            "text": str(card_text) if card_text else built["text"],
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if kb:
            payload["reply_markup"] = {"inline_keyboard": kb}
        return payload

    async def send(
        self,
        data: Dict[str, Any],
        analysis: Optional[Dict[str, Any]] = None,
        *,
        msg_link: Optional[str] = None,
        group_link: Optional[str] = None,
        chat_username: Optional[str] = None,
        sender_username: Optional[str] = None,
        contact_target: Optional[ContactTarget] = None,
        context: Optional[Dict[str, Any]] = None,
        extra_rows: Optional[List[List[Dict[str, Any]]]] = None,
        chat_id: Optional[int] = None,
        card_html: Optional[str] = None,
    ) -> Tuple[bool, str, str]:
        """يرسل تنبيهاً واحداً عبر Bot API بالقالب الموحد.

        v11.7.1: context اختياري (كائن collect_message_context) —
        fill-if-absent في build_alert_html؛ المستدعون القدامى كما هم.

        v18.4.0/18.4.1 (بطاقة التنبيه):
        * chat_id: وجهة بديلة — قناة المشرفين (سالب، v18.4.1 قرار المالك:
          نسخة واحدة في «الإدارة والمشرفين») أو خاص مشرف (موجب، وضع
          التوافق). القناة تمر بفحص العضوية الاستباقي (_dest < 0) — البوت
          مشرف فيها؛ فشل 403 (البوت ليس مشرفاً/لم يضغط مشرف Start في وضع
          الخاص) يعود فشلاً صادقاً للمستدعي الذي يسجل ويتابع — لا توقف.
        * card_html: قالب بطاقة المشرفين الكامل يغطي نص القالب الموحد
          (الأزرار تُبنى من build_alert_html نفسها). مع card_html تُعطّل
          مسارا MTProto-first/T5 (حزم الكيانات تبني نصاً مختلفاً).

        يعيد (ok, contact_method, reason):
          ok=True  → contact_method = username | mention_button | text_only
                     (username: زر @username برابط t.me؛ mention_button: زر
                      tg://user مُقبل؛ text_only: أُعيد الإرسال بدون زر
                      المرسل بسبب الخصوصية أو لا يوجد مرسل قابل للزر)
          ok=False → reason = سبب الفشل (المستدعي يعود لمسار حسابات
                     المستخدمين بنفس القالب بدون أزرار ويُسجل السبب).
        """
        if not self.enabled:
            return False, "", "no_alert_bot_token"
        # v18.4.0: الوجهة الفعلية — نسخة لكل مشرف أو الوجهة الافتراضية.
        try:
            _dest = int(chat_id) if chat_id else int(self.chat_id or 0)
        except Exception:
            _dest = int(self.chat_id or 0)
        # v11.8 (F-08): invalidate the SHARED last_alert_message_id at the
        # start of EVERY call — the T5 fallback path (Telethon client) never
        # sets it, so a stale id from a PREVIOUS alert made reply_fix (F)
        # reply to the WRONG message. After this reset, a T5 delivery
        # leaves None (reply-fix runs unthreaded — reply_fix.py handles
        # None safely) and a Bot API delivery sets its own id below.
        self.last_alert_message_id = None
        # v17.5 (مواصفة §5.6): إعادة ضبط اللوحة المسلّمة لكل استدعاء —
        # نفس منطق F-08 (لا قيمة قديمة من تنبيه سابق).
        self.last_delivered_keyboard = None
        # v17.6 (المرحلة 3): إعادة ضبط تتبّع نتيجة المسار وسياق الروابط لكل إرسال
        self.last_route_outcomes = {}
        self.last_link_context = {}
        # ══ v15.0: فحص عضوية استباقي قبل الإرسال ══
        # (طلب المالك: الأزرار فعّالة لكل تنبيه) — يكتشف فقدان العضوية
        # قبل أول تنبيه فاشل، ويطلق الإصلاح الفوري حالاً. TTL-driven:
        # بلا طلبات زائدة، وفشل-آمن تماماً (لا يؤخر ولا يمنع الإرسال).
        # v18.4.0/18.4.1: قناة المشرفين (سالب) تمر بفحص عضوية القناة
        # الاستباقي — البوت يجب أن يكون مشرفاً فيها. DM موجب (نسخة مشرف
        # في وضع التوافق) يتجاوز الفحص — لا قناة.
        if _dest < 0:
            await self._pre_send_membership_check()
        try:
            built = build_alert_html(
                data, analysis,
                msg_link=msg_link, group_link=group_link,
                chat_username=chat_username, sender_username=sender_username,
                contact_target=contact_target, context=context,
            )
        except Exception as e:
            return False, "", f"build_error:{type(e).__name__}"
        # v18.4.0: قالب بطاقة المشرفين الكامل يغطي نص بطاقة الأعضاء.
        if card_html:
            built["text"] = str(card_html)

        # ══ v12.0 unified_alerts: عقد سلامة البطاقة (مسار Bot API) ══
        # قبل أي payload: نص فارغ → فشل صادق (المستدعي يسجل ويسقط)؛
        # وسوم/طول/أزرار → إصلاح ذاتي في built نفسه قبل البناء.
        try:
            _card = validate_and_repair_card(
                built.get("text"), built.get("buttons"))
            if not _card.ok:
                logger.warning(
                    f"[ALERT] card contract failed (bot path) — dropped honestly | "
                    f"reasons={_card.reasons} (unified_alerts)"
                )
                return False, "", "card_contract_failed"
            if _card.repaired_text:
                built["text"] = _card.repaired_text
                logger.info(
                    f"[ALERT] card repaired (bot path) | reasons={_card.reasons} "
                    f"(unified_alerts)"
                )
            if _card.repaired_buttons is not None:
                built["buttons"] = _card.repaired_buttons
        except Exception as _card_err:  # فشل-آمن: خلل الفحص لا يمنع الإرسال
            logger.debug(f"card contract skipped: {type(_card_err).__name__}")

        base_method = built["contact_method"]
        sender_dropped = False
        buttons_dropped = False
        # v17.0.0 (مواصفة الخطوة 4): حالة سلّم إعادة الإرسال —
        # _contact_idx: المرشّح الحالي من contact_candidates (المرشّح
        # التالي عند رفض الزر)؛ _url_fallback_used: هل جُرّب tg://
        # fallback لرابط الرسالة عند BUTTON_URL_INVALID.
        _contact_idx = 0
        _url_fallback_used = False

        # ══ v16.4.0: ضمان الزرين «مراسلة» + «قروب» على كل تنبيه ══
        # مرسل بلا username → زر المرسل tg://user?id → Bot API يرفض الحمولة
        # (BUTTON_USER_INVALID — البوت لم يرَ المرسل قط) فكان التنبيه يُعاد
        # بلا زر «مراسلة» (T2/B4 — 65 من 68 تنبيه في الإنتاج قبل الإصلاح).
        # عميل البوت الحي (MTProto بنفس توكن البوت) يخزّن keyboardButtonUrl
        # كما هي بلا فحص «هل رأى البوت المرسل» — يُرسل التنبيه بنفس النص
        # والزرين أولاً؛ النقر يحل هوية المرسل لدى من يشترك معه بمجموعة
        # (المالك وكل أعضاء المجموعات المرصودة).
        # فشل MTProto (عميل غير حي/رفض/استثناء) → السلّم الحالي كما هو
        # حرفياً: Bot API → إعادة بلا زر المرسل → حسابات المستخدمين.
        try:
            _mt_first = _has_tg_scheme_button(built)
        except Exception:
            _mt_first = False
        # ══ v18.3.0/v18.4.0: البطاقة الإدارية (extra_rows أو card_html)
        # تتخطى mtproto-first — مسار T5 يبني لوحته ونصه من built ويفتقد
        # صفوف/قالب المشرفين؛ بدل بطاقتين مختلفتين لوحيتين، نذهب مباشرة
        # لسلّم Bot API الذي يلحق الصفوف والقالب على كل إعادة بناء
        # (فشل-آمن وموحد).
        if extra_rows or card_html:
            _mt_first = False
        if _mt_first and self._client is not None:
            try:
                _tgt = built.get("contact_target")
                _rule = (analysis or {}).get("rule_tag") if isinstance(analysis, dict) else None
                _pack = build_alert_entity_pack(
                    built.get("header_name") or built.get("display") or "",
                    str(data.get("text") or ""),
                    _tgt,
                    rule_tag=_rule,
                    sender_id=((built.get("button_kwargs") or {}).get("sender_id") or 0),
                    msg_link=built.get("msg_link"),
                    chat_id=(data or {}).get("chat_id"),
                    media_type=(data or {}).get("media_type"),
                    # v18.4.0: سطر اسم بطاقة الأعضاء — القالب موحد بين
                    # Bot API وT5 حرفياً (بطاقة سطرين على كل المسارات).
                    name_line=built.get("name_line"),
                )
                # v17.4: بلا مرساة اسم في القالب الأدنى → لا كيان يُسقطه
                # الخادم ولا حزمة heal — الإرسال نصاً نظيفاً والأزرار كما هي.
                # (تُبنى heal_pack فقط عند وجود كيانات فعلاً — توافق مستقبلي.)
                _heal_pack = None
                if _pack.get("formatting_entities"):
                    _heal_url = str(built.get("msg_link") or "").strip()
                    if _heal_url and _heal_url != "#":
                        _hpack = build_alert_entity_pack(
                            built.get("header_name") or built.get("display") or "",
                            str(data.get("text") or ""),
                            _tgt,
                            rule_tag=_rule,
                            name_url_override=_heal_url,
                            sender_id=((built.get("button_kwargs") or {}).get("sender_id") or 0),
                            msg_link=built.get("msg_link"),
                            chat_id=(data or {}).get("chat_id"),
                            media_type=(data or {}).get("media_type"),
                            name_line=built.get("name_line"),
                        )
                        _heal_pack = (_hpack["plain_text"], _hpack.get("formatting_entities"))
                try:
                    if isinstance(data, dict):
                        _lm = data.setdefault("_lat", {})
                        if isinstance(_lm, dict):
                            _lm.setdefault("http_start", time.time())
                        data.setdefault("_net", {"route": "mtproto_first"})
                except Exception:
                    pass
                if await self._client.send_buttons(
                    _pack["plain_text"], built.get("buttons") or [],
                    formatting_entities=_pack.get("formatting_entities"),
                    heal_pack=_heal_pack,
                ):
                    # الزران وصلا معاً (زر tg://user محفوظ) — بلا فشل Bot API
                    _contact_metric("t5_buttons_delivered")
                    _contact_metric("mtproto_first_delivered")
                    method = base_method
                    _contact_metric(
                        "contact_button_success" if method in ("username", "mention_button")
                        else "contact_button_failure"
                    )
                    self.last_tier = "T6"
                    _emit_alert_log(built, method, via_client=True, mtproto_first=True)
                    logger.info(
                        "🤖 Alert delivered via AlertBotClient (mtproto-first, "
                        "buttons guarantee v16.4.0 — tg:// contact button "
                        f"preserved) | contact_method={method}"
                    )
                    return True, method, ""
            except Exception as _mf_err:
                logger.debug(
                    f"mtproto-first skipped: {type(_mf_err).__name__} — "
                    "falling back to the Bot API ladder unchanged"
                )

        # ══ v11.7.1 (إصلاح 3): pre-heal عبر الذاكرة السلبية ══
        # BUTTON_USER_INVALID معروف مسبقاً لهذا المرسل → لا إرسال مهدور:
        # نبدأ بلا زر «مراسلة» والاسم مُرسيٌّ على رابط الرسالة المصدر مباشرة.
        try:
            _psid = int((built.get("button_kwargs") or {}).get("sender_id") or 0)
        except Exception:
            _psid = 0
        _preheal = bool(
            _psid
            and (
                _tg_user_is_blocked(_psid)
                # v17.6: الحظر الدائم من DB (sender_route_health) — جليزة 60s
                or await self._v176_is_route_blocked(_psid, "openmessage")
            )
        )
        if _preheal:
            sender_dropped = True
            _ph_url = str(built.get("msg_link") or "").strip()
            if _ph_url and _ph_url != "#":
                _hardened = harden_sender_anchor(built["text"], _psid, _ph_url)
                if _hardened != built["text"]:
                    built["text"] = _hardened
            # v17.1: الذاكرة السلبية = كل مرشّحات URL المراسلة رُفضت لهذا
            # المرسل → نبدأ مباشرة بزر callback الاحتياطي (لا إرسال مهدور
            # ولا حذف كامل لخيار التواصل). الفهرس بعد آخر مرشّح كي لا يُختار
            # URL مرفوض — (مسار MTProto-first سبق وحاول زر tg://user?id).
            payload = self._build_payload(
                built, include_user_button=True,
                contact_candidate_index=len(
                    list(((built.get("button_kwargs") or {}).get("contact_candidates")) or [])),
                force_contact_callback=True,
                extra_rows=extra_rows,
                chat_id=_dest,
                card_text=str(card_html) if card_html else None)
            logger.info(
                "[SENDER] tg_user_blocked=PREHEAL start=source_link "
                "contact_button=callback (memory ttl=6h)"
            )
        else:
            payload = self._build_payload(built, include_user_button=True,
                                          extra_rows=extra_rows,
                                          chat_id=_dest,
                                          card_text=str(card_html) if card_html else None)
        _sync_built_buttons(built, payload)

        try:
            if isinstance(data, dict):
                _lm = data.setdefault("_lat", {})
                if isinstance(_lm, dict):
                    _now_m = time.time()
                    _lm.setdefault("route_check", _now_m)
                    _lm.setdefault("http_start", _now_m)
        except Exception:
            pass
        for attempt in range(1, self.max_retries + 1):
            try:
                status, body = await self._post("sendMessage", payload)
                try:
                    if isinstance(data, dict) and "_net" not in data:
                        data["_net"] = dict(getattr(self, "_last_http", {}) or {})
                except Exception:
                    pass
            except asyncio.TimeoutError:
                # v14.5.1: الرسالة السابقة كانت f"timeout_attempt_{attempt}"
                # رغم أن return فوري (attempt دائماً 1) — توحي بإعادة محاولة
                # غير موجودة.
                return False, "", "timeout"
            except Exception as e:
                return False, "", f"network_error:{type(e).__name__}"

            if status == 200 and body.get("ok"):
                # v11.5: حفظ message_id التنبيه — يلزمه الرد التعويضي F (reply_to)
                # v11.8 (F-08): الختم داخل data يجعل القيمة لكل استدعاء
                # (race-free) — المستدعي يقرأ ختمه الخاص فور عودة await.
                try:
                    self.last_alert_message_id = int(
                        ((body.get("result") or {}).get("message_id") or 0) or 0
                    ) or None
                except Exception:
                    self.last_alert_message_id = None
                # v17.5 (مواصفة §5.6): قراءة reply_markup من الاستجابة —
                # الأزرار المسلّمة فعلاً (delivered_keyboard) لا المتوقعة.
                try:
                    _rm = ((body.get("result") or {}).get("reply_markup") or {})
                    _kb_rows = _rm.get("inline_keyboard")
                    self.last_delivered_keyboard = (
                        json.dumps(_kb_rows, ensure_ascii=False, separators=(",", ":"))[:2000]
                        if _kb_rows else None
                    )
                except Exception:
                    self.last_delivered_keyboard = None
                if self.last_alert_message_id is not None:
                    try:
                        data["_alert_message_id"] = self.last_alert_message_id
                    except Exception:
                        pass
                # ══ v17.4 (القالب الأدنى): فحص قابلية نقر الاسم بعد الوصول
                # أُلغي — القالب بلا ترويسة اسم ولا مرساة رابط في النص
                # (_name_entity_missing كان سيحكم زائفاً على كل تنبيه).
                # النقر كله في الزرين «مراسلة»/«عرض الرسالة» المرفقين،
                # ولا editMessageText إطلاقاً — لا إعادة كتابة لنص نظيف.
                method = "text_only" if (sender_dropped or buttons_dropped) else base_method
                # v11.2 (spec #23): نتيجة زر المراسلة الفعلية — مرة واحدة لكل تنبيه
                _contact_metric(
                    "contact_button_success" if method in ("username", "mention_button")
                    else "contact_button_failure"
                )
                # v11.5 (spec §16): سجل [ALERT] الموحد — يصنّف السلالم فعلياً
                # v14.9.1: نجاح الإرسال إلى قناة الهدف يثبت العضوية فعلياً
                if self.membership_ok is not True:
                    self._note_membership(True, "verified_by_send", "")
                self.last_tier = ("T3" if buttons_dropped else "T2" if sender_dropped else "T1")
                # v17.6: نتيجة المسار الفعلي + سياق الروابط (تكتبها deliver_alert)
                self._v176_capture_success_context(built, method, _contact_idx, _url_fallback_used)
                _emit_alert_log(
                    built, method,
                    sender_dropped=sender_dropped,
                    buttons_dropped=buttons_dropped,
                )
                return True, method, ""

            desc = str(body.get("description") or "")

            # ── 429: انتظار retry_after الفعلي ثم إعادة المحاولة (≤3) ──
            if status == 429:
                try:
                    retry_after = int((body.get("parameters") or {}).get("retry_after") or 1)
                except Exception:
                    retry_after = 1
                logger.warning(
                    f"⏳ AlertBot 429 — انتظار {retry_after}s "
                    f"(المحاولة {attempt}/{self.max_retries})"
                )
                if attempt < self.max_retries:
                    await asyncio.sleep(min(max(retry_after, 1), 30) + 0.3)
                    continue
                self.last_error = f"rate_limited_after_{self.max_retries}_attempts"
                return False, "", self.last_error

            # ── v17.0.0 (مواصفة الخطوة 4): زر المراسلة مرفوض
            # (BUTTON_USER_INVALID / BUTTON_USER_PRIVACY_RESTRICTED) →
            # إعادة فورية بالمرشّح التالي من contact_candidates؛ إن نُفدت
            # المرشّحات يُحذف زر «مراسلة» فقط — بقية الأزرار تبقى ورابط
            # الاسم يبقى في النص، ولا استثناء يوقف التنبيه.
            # (الخطآن يخصان زر المراسلة تعريفياً — v17 يرقّي المرشّح التالي
            #  حتى لو كان اللوحة الحالية ت.me — سلّم contact_candidates موحّد)
            # v17.9: رفض زر «مراسلة» (BUTTON_USER_*) — أو رفض
            # BUTTON_URL_INVALID لأجل زر openmessage تحديداً (زر tg:// هو
            # المشتبه الأول حين يعرض الصف زر tg://openmessage) → إعادة
            # فورية بزر callback الاحتياطي «مراسلة» مع بقاء زر «عرض
            # الرسالة» كما هو + تسجيل الرفض. الصيغة الحصرية لا مرشّح
            # URL آخر لها (v17.9).
            _openmsg_url_invalid = (
                not _url_fallback_used
                and URL_INVALID_ERROR in desc.upper()
                and _has_tg_user_button(built)
            )
            if (
                not sender_dropped
                and (any(b in desc.upper() for b in BUTTON_USER_ERRORS)
                     or _openmsg_url_invalid)
            ):
                _cands = list(((built.get("button_kwargs") or {}).get("contact_candidates")) or [])
                _next_idx = int(_contact_idx) + 1
                if _next_idx < len(_cands):
                    # v17.6: سجّل رفض المرشّح الحالي لمساره الفعلي
                    self._v176_note_route_failure(built, _contact_idx, desc)
                    # المرشّح التالي (سلّم contact_candidates — المصدر الوحيد)
                    _contact_idx = _next_idx
                    payload = self._build_payload(
                        built, include_user_button=True,
                        contact_candidate_index=_contact_idx,
                        extra_rows=extra_rows,
                        chat_id=_dest,
                        card_text=str(card_html) if card_html else None,
                    )
                    _sync_built_buttons(built, payload)
                    logger.warning(
                        f"⚠️ AlertBot sender button rejected ({desc[:80]}) — "
                        f"إعادة الإرسال بالمرشّح التالي "
                        f"({_next_idx + 1}/{len(_cands)} من contact_candidates)"
                    )
                    continue
                sender_dropped = True
                # v17.6: سجّل رفض آخر مرشّح لمساره الفعلي
                self._v176_note_route_failure(built, _contact_idx, desc)
                # v11.7.1 (إصلاح 3): علّم الذاكرة السلبية — التنبيه التالي
                # لنفس المرسل يبدأ من رابط الرسالة المصدر (pre-heal).
                try:
                    _bsid = int((built.get("button_kwargs") or {}).get("sender_id") or 0)
                except Exception:
                    _bsid = 0
                if _bsid and _mark_tg_user_blocked(_bsid):
                    logger.warning(
                        "[SENDER] tg_user_blocked=MARKED ttl=6h "
                        "(future alerts start from source message link)"
                    )
                # v17.1 (تحديث المالك): نُفدت المرشّحات → يُحذف زر
                # المراسلة (URL) فقط ويحلّ مكانه زر callback الاحتياطي
                # «مراسلة» — خيار التواصل يبقى على كل تنبيه لا يُحذف كلياً.
                payload = self._build_payload(
                    built, include_user_button=True,
                    contact_candidate_index=len(_cands),  # بعد آخر مرشّح
                    force_contact_callback=True,
                    extra_rows=extra_rows,
                    chat_id=_dest,
                    card_text=str(card_html) if card_html else None,
                )
                _sync_built_buttons(built, payload)
                logger.warning(
                    f"⚠️ AlertBot sender button rejected ({desc[:80]}) — إعادة "
                    "الإرسال بزر callback الاحتياطي «مراسلة» (نُفدت مرشّحات "
                    "URL — رابط الاسم يبقى في النص وتبقى بقية الأزرار)"
                )
                continue

            # ── v17.0.0 (مواصفة الخطوة 4): BUTTON_URL_INVALID → إعادة
            # فورية بالـ fallback (tg://resolve/tg://privatepost لزر «جروب»
            # والمرشّح التالي لزر «مراسلة»)؛ إن فشل: إرسال التنبيه بدون
            # الأزرار المعطوبة — لا استثناء يوقف التنبيه والنص يبقى
            # بروابطه القابلة للنقر.
            if not buttons_dropped and (URL_INVALID_ERROR in desc.upper()):
                if not _url_fallback_used:
                    _url_fallback_used = True
                    _cands = list(((built.get("button_kwargs") or {}).get("contact_candidates")) or [])
                    if (int(_contact_idx) + 1) < len(_cands):
                        _contact_idx = int(_contact_idx) + 1
                    payload = self._build_payload(
                        built,
                        include_user_button=not sender_dropped,
                        contact_candidate_index=_contact_idx,
                        use_group_fallback=True,
                        extra_rows=extra_rows,
                        chat_id=_dest,
                        card_text=str(card_html) if card_html else None,
                    )
                    _sync_built_buttons(built, payload)
                    logger.warning(
                        f"⚠️ AlertBot BUTTON_URL_INVALID ({desc[:80]}) — إعادة "
                        "الإرسال فوراً بالـ fallback (tg://resolve/privatepost "
                        "للجروب والمرشّح التالي للمراسلة)"
                    )
                    continue
                # الـ fallback رُفض أيضاً → الأزرار المعطوبة تُحذف والتنبيه يصل
                buttons_dropped = True
                payload = self._build_payload(built, no_buttons=True,
                                              extra_rows=extra_rows,
                                              chat_id=_dest,
                                              card_text=str(card_html) if card_html else None)
                _sync_built_buttons(built, payload)
                logger.warning(
                    f"⚠️ AlertBot BUTTON_URL_INVALID بعد الـ fallback "
                    f"({desc[:80]}) — إرسال التنبيه بدون الأزرار المعطوبة "
                    "(النص يبقى بروابطه القابلة للنقر)"
                )
                continue

            # ── v11.6: خطأ زر عام (نوع/markup) — لا نسخة نصية بلا
            # أزرار كنتيجة نجاح (مواصفة §5.7). أولاً: إعادة بلوحة t.me فقط
            # (أزرار tg:// هي المشتبه الأرجح). إن رُفضت هي الأخرى: فشل
            # مؤكد → سلّم الإرسال الاحتياطي (AlertBotClient MTProto
            # بالأزرار ثم حسابات المستخدمين) — التنبيه لا يضيع.
            # (BUTTON_URL_INVALID صار له سلّم خاص أعلاه — v17.0.0)
            if not buttons_dropped and any(b in desc.upper() for b in GENERIC_BUTTON_ERRORS):
                _kb_now = built.get("buttons") or []
                _has_tg = any(
                    str(b.get("url") or "").startswith("tg://")
                    for row in _kb_now for b in row
                )
                if _has_tg and not sender_dropped:
                    sender_dropped = True  # إسقاط أزرار tg:// فقط — يبقى t.me
                    payload = self._build_payload(built, sanitize_tg=True,
                                                  extra_rows=extra_rows,
                                                  chat_id=_dest,
                                                  card_text=str(card_html) if card_html else None)
                    _sync_built_buttons(built, payload)
                    logger.warning(
                        f"⚠️ AlertBot button rejected ({desc[:80]}) — إعادة الإرسال "
                        "بلوحة t.me فقط (بدون أزرار tg://)"
                    )
                    continue
                buttons_dropped = True  # t.me فقط رُفضت أيضاً → فشل مؤكد أدناه

            self.last_error = f"bot_api_{status}:{desc[:120]}"
            # ══ v14.9.1: 403 not-member = البوت ليس عضواً في قناة الهدف ══
            # كل محاولات Bot API ستفشل وتصل التنبيهات بلا أزرار عبر حسابات
            # المستخدمين. نحدّث الحالة (تظهر في /health/full) ونطلب إصلاحاً
            # ذاتياً من حلقة المراقبة في main.
            if "not a member" in desc.lower():
                self._note_membership(False, "", self.last_error)
                # ══ v15.0: إصلاح فوري (حدثي) — بلا انتظار دورة الـwatchdog ══
                self._notify_membership_lost()
            # ── v11.0: طبقة الإرسال الاحتياطية بالأزرار — عميل البوت الحي
            # (Telethon) بنفس النص والأزرار قبل الاستسلام لحسابات المستخدمين.
            # v18.4.0: card_html (بطاقة المشرفين) تتخطى T5 — حزمة الكيانات
            # تبني نصاً مختلفاً؛ فشل Bot API للبطاقة الإدارية = فشل صادق.
            if self._client is not None and not card_html:
                try:
                    # v11.2 (سبب جذري): تمرير الكيانات جاهزة عبر
                    # formatting_entities يتجاوز مسار HTML parse الذي يحذف
                    # روابط tg://user?id صامتاً في Telethon 1.45 عند فشل حلّ
                    # المرسل من كاش الجلسة — الاسم يبقى قابلاً للنقر في
                    # الطبقة الاحتياطية أيضاً (spec #14).
                    _tgt = built.get("contact_target")
                    _rule = (analysis or {}).get("rule_tag") if isinstance(analysis, dict) else None
                    # v17.4/v18.4.0: البطاقة بلا ترويسة إيموجي/تسميات/روابط
                    # ظاهرة — سطر الاسم (من build_alert_html) + النص الأصلي؛
                    # المعرفات والروابط في الخلفية والأزرار.
                    _pack = build_alert_entity_pack(
                        built.get("header_name") or built.get("display") or "",
                        str(data.get("text") or ""),
                        _tgt,
                        rule_tag=_rule,
                        sender_id=((built.get("button_kwargs") or {}).get("sender_id") or 0),
                        msg_link=built.get("msg_link"),
                        chat_id=(data or {}).get("chat_id"),
                        media_type=(data or {}).get("media_type"),
                        # v18.4.0: سطر اسم بطاقة الأعضاء — القالب موحد بين
                        # Bot API وT5 حرفياً (بطاقة سطرين على كل المسارات).
                        name_line=built.get("name_line"),
                    )
                    # v17.4: بلا مرساة اسم → لا heal_pack (لا كيان يُسقط).
                    _heal_pack = None
                    if _pack.get("formatting_entities"):
                        _heal_url = str(built.get("msg_link") or "").strip()
                        if _heal_url and _heal_url != "#":
                            _hpack = build_alert_entity_pack(
                                built.get("header_name") or built.get("display") or "",
                                str(data.get("text") or ""),
                                _tgt,
                                rule_tag=_rule,
                                name_url_override=_heal_url,
                                sender_id=((built.get("button_kwargs") or {}).get("sender_id") or 0),
                                msg_link=built.get("msg_link"),
                                chat_id=(data or {}).get("chat_id"),
                                media_type=(data or {}).get("media_type"),
                                name_line=built.get("name_line"),
                            )
                            _heal_pack = (_hpack["plain_text"], _hpack.get("formatting_entities"))
                    if await self._client.send_buttons(
                        _pack["plain_text"], built.get("buttons") or [],
                        formatting_entities=_pack.get("formatting_entities"),
                        heal_pack=_heal_pack,
                    ):
                        # ══ v15.0: عدّاد إثبات — تنبيه عبر مسار MTProto الاحتياطي
                        # للبوت مع أزرار فعلية (الأزرار محفوظة حتى عند فشل Bot API). ══
                        _contact_metric("t5_buttons_delivered")
                        method = "text_only" if (sender_dropped or buttons_dropped) else base_method
                        _contact_metric(
                            "contact_button_success" if method in ("username", "mention_button")
                            else "contact_button_failure"
                        )
                        logger.info(
                            "🤖 Alert delivered via AlertBotClient (Bot API failed) | "
                            f"contact_method={method} | bot_api_reason={self.last_error[:80]}"
                        )
                        # v11.5: العميل الحي = T5 (سلّم فشل Bot API كامل)
                        self.last_tier = "T5"
                        # v17.6: نتيجة المسار الفعلي + سياق الروابط (تكتبها deliver_alert)
                        self._v176_capture_success_context(built, method, _contact_idx, _url_fallback_used)
                        _emit_alert_log(built, method, via_client=True)
                        return True, method, ""
                except Exception as _cl_err:
                    logger.debug(
                        f"AlertBotClient fallback error: {type(_cl_err).__name__}"
                    )
            return False, "", self.last_error

        return False, "", "exhausted_retries"
