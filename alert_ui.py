#!/usr/bin/env python3
"""
alert_ui.py – v14.5.1 Alert UI Client — عميل بوت تنبيهات حي (Telethon Bot Client).

v14.5.1 — correction pass:
  * _name_entity_present now also recognizes MessageEntityTextMention
    (in addition to MessageEntityTextUrl). The previous check only knew
    TextUrl, so a sender the bot DOES know (whose tg://user?id anchor
    succeeds as a TextMention — Telethon's normal representation for
    that case) was judged as a FAILED anchor and destroyed by
    _heal_name_entity: the name link was rewritten from the sender's
    profile to the source message. This is the same bug that alert_bot.py
    v11.7.1 fixed on the Bot API path — alert_ui.py had not been aligned
    with it. Users with public/mutual usernames saw one extra hop
    (name → message → sender) for no reason.

الهدف (طلب المستخدم: «أزرار حقيقية وليست وهمية — أزرار عملية»):
  * AlertBot (alert_bot.py) يرسل الأزرار عبر Bot API HTTP — أزرار حقيقية
    فعلاً (URL تفتح روابط حقيقية + copy_text ينسخ للحافظة فعلياً)، لكنه
    استدعاء HTTP عابر **لا يستقبل أي Callbacks**.
  * هذا الملف يشغّل عميل Telethon بنفس توكن البوت (ALERT_BOT_TOKEN أو
    BOT_TOKEN) يبقى متصلاً 24/7 فيستقبل CallbackQuery فعلياً (معالج
    «copy_» يجيب بنص التنبيه من DB في نافذة منبثقة)، ويعمل **طبقة إرسال
    احتياطية بالأزرار** إن فشل Bot API — فيصل التنبيه بأزراره العملية
    دائماً: Bot API ← عميل البوت الحي ← حسابات المستخدمين (نص فقط).

الاستخدام (ربط تلقائي في main.initialize — بلا أي تدخل يدوي):
    self.alert_ui_client = AlertBotClient(api_id, api_hash, token, db, target)
    if await self.alert_ui_client.start():          # False بلا توكن (بلا أعطال)
        self.alert_bot.set_client(self.alert_ui_client)   # سلّم الإرسال
  والإيقاف في stop(): await self.alert_ui_client.stop()

حدود تيليجرام المعلنة بصدق (لا تحايل عليها ولا هذا الملف):
  * tg://user?id= زر يُرفض من السيرفر لمرسل تخفيه خصوصيته (BUTTON_USER_*)
    ولا يفتح إلا لدى عميل يعرف المستخدم — وهذا قيد من تيليجرام نفسه.
  * روابط t.me/c/... تفتح لأعضاء المجموعة المصدر فقط.

توافق Telethon: طبقة الأزرار أُعيدت هيكلتها في الإصدارات الحديثة
(KeyboardInlineButton + InlineButtonType*) — الدعم هنا للجيلين معاً،
والاختيار وقت الاستيراد.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import json

from dataclasses import dataclass

from loguru import logger
from telethon import TelegramClient, events
from telethon.errors import RPCError
from telethon.sessions import StringSession

# v11.3: فحص قابلية نقر اسم المرسل + الإصلاح الذاتي — المصدر الموحد للموضع
# (contact_target) حتى لا يتشعب حساب الإزاحة في ملفات متعددة.
from contact_target import SENDER_LABEL, metric_inc, utf16_len  # noqa: E402
# v17.0.0: تسميات البطاقة المجمدة — تحليل معلومات زر «مراسلة» الاحتياطي
from contact_target import (  # noqa: E402
    CARD_NAME_PREFIX,
    MSG_LINK_LABEL,
    SENDER_ID_LABEL,
)
# v16.3.0: بوابة السلك — نفس عقد شكل الروابط المستخدم في Bot API ومسار
# الحسابات (unified_alerts.card) كي لا يصل رابط مشوّه إلى MTProto أبداً.
from unified_alerts.card import is_safe_button_url  # noqa: E402
# v18.3.0 (بطاقة المشرفين): منطق خالص للتحليل/الصفوف/الصلاحية — بلا شبكة.
import supervisor_card  # noqa: E402

try:  # Telethon ≥ 1.45 — طبقة الأزرار المُعاد هيكلتها
    from telethon.tl.types import (
        InlineButtonTypeCallback,
        InlineButtonTypeCopy,
        InlineButtonTypeUrl,
        KeyboardInlineButton,
        KeyboardInlineButtonRow,
        ReplyInlineMarkup,
    )

    _MODERN_TL = True
except ImportError:  # أجيال Telethon الأقدم (KeyboardButton*)
    from telethon.tl.types import (  # type: ignore  # noqa: F401
        KeyboardButtonCallback,
        KeyboardButtonCopy,
        KeyboardButtonRow,
        KeyboardButtonUrl,
        ReplyInlineMarkup,
    )

    _MODERN_TL = False

# أخطاء الأزرار التي يعاد الإرسال بعدها بدون أزرار (النص يبقى بروابطه
# القابلة للنقر في الترويسة) — التنبيه لا يضيع بسبب زر أبداً.
_BUTTON_RETRY_ERRORS = (
    "BUTTON_USER_PRIVACY_RESTRICTED",
    "BUTTON_USER_INVALID",
    "BUTTON_URL_INVALID",
    "BUTTON_DATA_INVALID",
    "BUTTON_TYPE_INVALID",
    "BUTTON_TEXT_INVALID",
    "REPLY_MARKUP_INVALID",
)


def _mk_url_button(text: str, url: str) -> Any:
    if _MODERN_TL:
        return KeyboardInlineButton(text, type=InlineButtonTypeUrl(url=url))
    return KeyboardButtonUrl(text, url)  # type: ignore[name-defined]  # noqa: F821


def _mk_copy_button(text: str, value: str) -> Any:
    if _MODERN_TL:
        return KeyboardInlineButton(text, type=InlineButtonTypeCopy(copy_text=value))
    return KeyboardButtonCopy(text, value)  # type: ignore[name-defined]  # noqa: F821


def _mk_callback_button(text: str, payload: bytes) -> Any:
    if _MODERN_TL:
        return KeyboardInlineButton(text, type=InlineButtonTypeCallback(data=payload))
    return KeyboardButtonCallback(text, payload)  # type: ignore[name-defined]  # noqa: F821


def _mk_row(buttons: List[Any]) -> Any:
    if _MODERN_TL:
        return KeyboardInlineButtonRow(buttons=buttons)
    return KeyboardButtonRow(buttons)  # type: ignore[name-defined]  # noqa: F821


def _markup_json(rows: Any) -> str:
    """تسلسل اللوحة المسلّمة فعلاً إلى JSON للإيصال (فشل-آمن)."""
    try:
        clean = []
        for row in (rows or []):
            r = []
            for b in (row or []):
                item = {}
                if isinstance(b, dict):
                    item = {"text": str(b.get("text") or "")[:64],
                            "url": str(b.get("url") or "")[:512]}
                else:
                    item = {"text": str(getattr(b, "text", "") or "")[:64],
                            "url": str(getattr(b, "url", "") or "")[:512]}
                r.append(item)
            if r:
                clean.append(r)
        return json.dumps(clean, ensure_ascii=False, separators=(",", ":"))[:2000]
    except Exception:
        return ""


@dataclass(slots=True)
class SendReceipt:
    """v17.5 (مواصفة §5.9): إيصال إرسال — message_id + اللوحة المسلّمة
    فعلاً بدل bool. التوافق الخلفي: __bool__ مطابق للسلوك القديم، فكل
    استدعاء يقارن بالصدق يعمل كما كان."""
    ok: bool = False
    message_id: int = 0
    markup_json: str = ""

    def __bool__(self) -> bool:
        return bool(self.ok)


class AlertBotClient:
    """عميل بوت التنبيهات الحي — يستقبل Callbacks ويرسل أزراراً حقيقية.

    * بلا توكن → start() تعيد False بلا أي استثناء (السلوك القديم محفوظ).
    * المعالج الحي 1: CallbackQuery بنمط ^copy_ → نافذة منبثقة بنص التنبيه
      الأصلي من DB (get_alert_text_by_hash ← get_message_text_by_hash).
    * المعالج الحي 2 (v17.0.0 — مواصفة الخطوة 4): CallbackQuery بنمط
      ^contactinfo_ → زر «مراسلة» الاحتياطي (غياب أي رابط) — يرد البوت
      برسالة فيها المتاح (يوزرنيم، ID، رابط الرسالة) كنص قابل للنسخ.
    * send_buttons(): إرسال HTML + صفوف أزرار (نفس بنية build_alert_buttons:
      {"text","url"} | {"text","callback_data"} | {"text","copy_text"}) عبر
      MTProto — طبقة الإرسال الاحتياطية لسلّم alert_bot. زر بلا نوع معروف
      يُحذف بصدق (لا زر ميت).
    """

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        token: Optional[str],
        db: Any,
        target_chat_id: Any = 0,
    ) -> None:
        self.api_id = int(api_id or 0)
        self.api_hash = str(api_hash or "")
        self.token = str(token or "").strip()
        self.db = db
        try:
            self.target_chat_id = int(target_chat_id) if target_chat_id else 0
        except Exception:
            self.target_chat_id = 0
        self.client: Optional[TelegramClient] = None
        self.bot_username: Optional[str] = None
        self.bot_id: Optional[int] = None
        self._started = False

    # ── الحالة ──
    @property
    def is_alive(self) -> bool:
        return bool(self._started and self.client is not None and self.client.is_connected())

    # ── الإقلاع/الإيقاف ──
    async def start(self) -> bool:
        """يشغّل عميل البوت ويسجّل معالجات الأزرار. False بلا توكن/فشل (بلا أعطال)."""
        if not self.token:
            logger.warning(
                "⚠️ BOT_TOKEN/ALERT_BOT_TOKEN غير مضبوط — عميل أزرار التنبيهات "
                "لا يعمل، والإرسال عبر Bot API كما هو (الأزرار URL/copy_text "
                "تعمل دون هذا العميل)"
            )
            return False
        if not self.api_id or not self.api_hash:
            logger.warning("⚠️ api_id/api_hash مفقود — عميل أزرار التنبيهات معطّل")
            return False
        try:
            self.client = TelegramClient(StringSession(), self.api_id, self.api_hash)
            await self.client.start(bot_token=self.token)
            self._register_handlers(self.client)
            me = await self.client.get_me()
            self.bot_username = getattr(me, "username", None)
            self.bot_id = getattr(me, "id", None)
            self._started = True
            logger.info(
                f"✅ AlertBotClient جاهز: @{self.bot_username} — يستقبل Callbacks "
                "ويعمل طبقة إرسال احتياطية بالأزرار (v11.0)"
            )
            return True
        except Exception as e:
            logger.warning(
                f"⚠️ فشل تشغيل AlertBotClient ({type(e).__name__}: {e}) — "
                "الإرسال يستمر عبر Bot API وبوت حسابات المستخدمين كما هو"
            )
            self.client = None
            self._started = False
            return False

    async def stop(self) -> None:
        """فصل نظيف — لا يرفع استثناءً أبداً."""
        try:
            if self.client is not None:
                await self.client.disconnect()
        except Exception:
            pass
        self._started = False
        self.client = None

    # ── المعالجات الحية (أزرار عملية — استقبال فعلي للأحداث) ──
    def _register_handlers(self, client: TelegramClient) -> None:
        @client.on(events.CallbackQuery(pattern=rb"^copy_"))
        async def _copy_cb(event: Any) -> None:  # pragma: no cover - wiring only
            await self._handle_copy_callback(event)

        # v17.0.0 (مواصفة الخطوة 4): زر «مراسلة» الاحتياطي — عند الضغط يرد
        # البوت برسالة فيها المتاح (يوزرنيم، ID، رابط الرسالة) كنص قابل للنسخ.
        @client.on(events.CallbackQuery(pattern=rb"^contactinfo_"))
        async def _contactinfo_cb(event: Any) -> None:  # pragma: no cover - wiring only
            await self._handle_contactinfo_callback(event)

        # v18.3.0 (المرحلة ب — بطاقة المشرفين): أزرار العمل على البطاقة
        # الإدارية (استلام/تصنيف/تقييم/متقدم) — آلة حالات supervisor_tasks.
        @client.on(events.CallbackQuery(pattern=rb"^sv_"))
        async def _supervisor_cb(event: Any) -> None:  # pragma: no cover - wiring only
            await self._handle_supervisor_callback(event)

    @staticmethod
    def _same_chat(a: Any, b: Any) -> bool:
        """v11.8.2 (F-26): مقارنة معرّف محادثة متسامحة مع الصيغتين
        (-100…) والداخلية — أي صيغة لا تُقارن (None/غير رقمي) = غير متطابق."""
        def inner(x: Any):
            try:
                v = int(x)
            except (TypeError, ValueError):
                return None
            s = str(v)
            if s.startswith("-100") and len(s) > 4:
                return int(s[4:])
            return v
        ia, ib = inner(a), inner(b)
        return ia is not None and ia == ib

    async def _handle_copy_callback(self, event: Any) -> None:
        """نافذة منبثقة بنص التنبيه الأصلي — استجابة حقيقية لضغطة الزر.

        v11.8.2 (F-26): فحص هوية المحادثة المستقبِلة قبل كشف أي محتوى —
        أزرار copy_ تُولد حصراً على تنبيهات مجموعة الهدف؛ أي ضغطة من
        محادثة أخرى (إعادة توجيه/دردشة أخرى/زر مصنوع) تجيب رفضاً عاماً
        بلا أي نص من قاعدة البيانات."""
        try:
            if not self._same_chat(getattr(event, "chat_id", None), self.target_chat_id):
                logger.warning(
                    "copy_ callback from UNEXPECTED chat "
                    f"(chat_id={getattr(event, 'chat_id', '?')}) — denied (F-26)"
                )
                await event.answer("غير متاح هنا", alert=True)
                return
            h = bytes(event.data).decode("utf-8", "ignore").split("_", 1)[1]
            text = None
            if self.db is not None:
                text = await self.db.get_alert_text_by_hash(h)
                if not text:
                    text = await self.db.get_message_text_by_hash(h)
            await event.answer((text or "النص غير متوفر")[:200], alert=True)
        except Exception as e:
            logger.debug(f"copy callback error: {type(e).__name__}")
            try:
                await event.answer("حدث خطأ", alert=True)
            except Exception:
                pass

    async def _handle_contactinfo_callback(self, event: Any) -> None:
        """v17.1 (تحديث المالك): زر «مراسلة» الاحتياطي — عند الضغط يجيب البوت
        منبثقاً answer(alert=True) بالمعلومات المتاحة (يوزرنيم، ID، رابط
        الرسالة).

        * النص ≤ ~200 حرف → نافذة منبثقة alert=True (فوري، بلا رسالة).
        * أطول من ذلك → رسالة خاصة لمن ضغط (parse_mode=None — قابل للنسخ).
        * تعذر الخاص → نسخة مختصرة في القناة (سطر واحد بالمتاح فقط).
        * تعذر كل ذلك → رفض منبثق صادق — بلا استثناء يصلع أبداً.
        * المعلومات تُقرأ من نص البطاقة المرفقة بالزر نفسه (الصيغة المرجعية
          المجمدة v14.9.3: 👤 … / المرسل : ID … / رابط الرساله : …) — بلا
          أي طلب شبكة وبلا كشف بيانات خارج مجموعة الهدف.
        * حارس المحادثة (نفس F-26): أي ضغطة من محادثة أخرى تُرفض عاماً."""
        try:
            if not self._same_chat(getattr(event, "chat_id", None), self.target_chat_id):
                logger.warning(
                    "contactinfo_ callback from UNEXPECTED chat "
                    f"(chat_id={getattr(event, 'chat_id', '?')}) — denied (F-26)"
                )
                await event.answer("غير متاح هنا", alert=True)
                return
            # المعرّف من الحمولة (احتياط إن تعذر قراءة البطاقة)
            # (لا إجابة مبكرة هنا — أول إجابة تفوز على تيليجرام والإجابة
            #  المنبثقة/الصامتة تُقرر لاحقاً حسب طول النص والمسار)
            _sid_txt = ""
            try:
                _sid_txt = bytes(event.data).decode("utf-8", "ignore").split("_", 1)[1]
            except Exception:
                _sid_txt = ""
            username = ""
            sender_id = _sid_txt
            msg_link = ""
            card = ""
            try:
                msg = getattr(event, "message", None)
                card = str(getattr(msg, "raw_text", "") or "")
            except Exception:
                card = ""
            for line in card.splitlines():
                ls = line.strip()
                if not username and ls.startswith(CARD_NAME_PREFIX):
                    _head = ls[len(CARD_NAME_PREFIX):].strip()
                    if _head.startswith("@"):
                        username = _head.split()[0] if _head.split() else ""
                if not sender_id and ls.startswith(SENDER_ID_LABEL):
                    _idv = ls[len(SENDER_ID_LABEL):].strip()
                    if _idv.startswith("ID "):
                        sender_id = _idv[3:].strip()
                if not msg_link and ls.startswith(MSG_LINK_LABEL):
                    _lv = ls[len(MSG_LINK_LABEL):].strip()
                    if _lv.startswith(("https://t.me/", "http://t.me/")):
                        msg_link = _lv.split()[0] if _lv.split() else ""
            lines = ["معلومات المرسل — للنسخ:"]
            if username:
                lines.append(f"اليوزرنيم: {username}")
            if sender_id:
                lines.append(f"المعرف: ID {sender_id}")
            if msg_link:
                lines.append(f"رابط الرسالة: {msg_link}")
            # ══ v17.6 (المرحلة 2-د/3-هـ): إكمال اليوزرنيم من DB عند غيابه في
            # البطاقة — get_contact_facts (الأسماء النشطة الصالحة) ثم
            # resolve_sender_username (سلّم المصادر). درجة الثقة low لا
            # تُعرض كحقيقة — تُستبعد (مواصفة المالك). فشل-آمن بالكامل.
            if not username and sender_id:
                try:
                    _sid_str = str(sender_id).strip()
                    if _sid_str.upper().startswith("ID"):
                        _sid_str = _sid_str[2:].strip()
                    _sid_i = int(_sid_str or 0)
                except Exception:
                    _sid_i = 0
                if _sid_i > 0:
                    try:
                        _facts = await self.db.get_contact_facts(_sid_i)
                        _names = (_facts or {}).get("usernames") or []
                        if _names:
                            username = str(_names[0])
                    except Exception as _f_err:
                        logger.debug(f"contactinfo facts failed: {type(_f_err).__name__}")
                    if not username:
                        try:
                            _res = await self.db.resolve_sender_username(_sid_i)
                            if _res and _res.get("username") \
                                    and _res.get("confidence") in ("high", "medium"):
                                username = str(_res["username"])
                        except Exception as _r_err:
                            logger.debug(f"contactinfo resolve failed: {type(_r_err).__name__}")
                    if username and "اليوزرنيم:" not in "\n".join(lines):
                        lines.append(f"اليوزرنيم: {username}")
            if len(lines) == 1:
                lines.append("(لا توجد معلومات متاحة)")
            info_text = "\n".join(lines)
            # v17.1 (تحديث المالك): منبثق alert=True عندما يكتوي النص في
            # الحد (~200 حرفاً — سقف تيليجرام للنافذة المنبثقة)؛ أطول من ذلك
            # → رسالة خاصة لمن ضغط؛ وإن تعذر إرسال الخاص → نسخة مختصرة في
            # القناة؛ وإن تعذر ذلك أيضاً → رفض منبثق صادق. بلا استثناء يصلع.
            if len(info_text) <= 200:
                try:
                    await event.answer(info_text, alert=True)
                    return
                except Exception as e:
                    logger.debug(f"contactinfo alert answer failed: {type(e).__name__}")
            else:
                try:
                    await event.answer()
                except Exception as e:
                    logger.debug(f"contactinfo silent answer failed: {type(e).__name__}")
            # المسار الطويل — رسالة خاصة لمن ضغط (الضغط على زر البوت يجعل
            # المحادثة الخاصة متاحة له؛ فشلها محتمل فالسقوط للقناة مضمون).
            _answered = False
            try:
                _clid = getattr(event, "sender_id", None)
                if _clid:
                    await event.client.send_message(_clid, info_text, parse_mode=None)
                    _answered = True
            except Exception as e:
                logger.debug(f"contactinfo private send failed: {type(e).__name__}")
            if _answered:
                # إخفاء مؤشر التحميل عند من ضغط (إجابة ثانية بلا ضرر)
                try:
                    await event.answer()
                except Exception:
                    pass
                return
            # نسخة مختصرة في القناة — سطر واحد بالمتاح فقط
            _parts = [
                p.strip() for p in lines[1:]
                if p.strip() and p.strip() != "(لا توجد معلومات متاحة)"
            ]
            short_copy = ("معلومات المرسل: " + " — ".join(_parts)) if _parts \
                else "معلومات المرسل: غير متاحة"
            if len(short_copy) > 200:
                short_copy = short_copy[:197].rstrip() + "…"
            try:
                await event.respond(short_copy, parse_mode=None)
                try:
                    await event.answer()
                except Exception:
                    pass
            except Exception as e:
                logger.debug(f"contactinfo respond failed: {type(e).__name__}")
                try:
                    await event.answer("تعذر إرسال المعلومات", alert=True)
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"contactinfo callback error: {type(e).__name__}")
            try:
                await event.answer("حدث خطأ", alert=True)
            except Exception:
                pass

    # ══ v18.3.0 (المرحلة ب — بطاقة المشرفين): معالج أزرار العمل ═════════════
    # العقد الأمني (لا استثناء):
    #   1) بادئة sv_ حصراً + تفكيك صارم (parse_callback) — غير المعروف رفض.
    #   2) حارس المحادثة: الضغطة من وجهة الإدارة نفسها فقط (F-26 نفسه).
    #   3) حارس الصلاحية: DM ⇒ صاحب المحادثة فقط؛ قناة/مجموعة ⇒ مشرف فعلي
    #      (get_permissions) — تعذر التحقق = رفض صادق (لا ثقة صامتة).
    #   4) كل انتقال حالة يُسجل في supervisor_task_events (تدقيق كامل).
    # فشل-آمن: أي خطأ هنا لا يمس مسار الأعضاء ولا الإرسال إطلاقاً.
    async def _sv_admin_dest(self) -> int:
        """وجهة الإدارة الفعلية من CFG (ADMIN_ALERT_CHAT_ID المشترقة) — 0 بلا قيمة."""
        try:
            from config import CFG
            return int(getattr(CFG, "ADMIN_ALERT_CHAT_ID", 0) or 0)
        except Exception:
            return 0

    async def _sv_check_access(
        self, event: Any, dest: int,
    ) -> Tuple[bool, str]:
        """حارسا المحادثة والصلاحية معاً — (مسموح، سبب)."""
        chat_id = getattr(event, "chat_id", None)
        if not self._same_chat(chat_id, dest):
            return False, "wrong_chat"
        sender_id = getattr(event, "sender_id", None)
        if dest > 0:
            # محادثة خاصة مع البوت — صاحبها فقط (لا نظام صلاحيات هنا)
            return supervisor_card.is_privileged_press(dest, sender_id, None)
        perm = None
        try:
            perm = await event.client.get_permissions(dest, sender_id)
        except Exception as e:
            logger.debug(
                f"sv perm check failed: {type(e).__name__} — deny honestly")
            perm = None
        return supervisor_card.is_privileged_press(dest, sender_id, perm)

    async def _sv_edit_rows(self, event: Any, rows: List[List[Dict[str, Any]]]) -> None:
        """تحديث لوحة البطاقة فقط (النص يبقى) — MessageNotModified تجاهل صادق."""
        try:
            await event.edit(buttons=self._convert_markup(rows))
        except Exception as e:
            name = type(e).__name__
            if "MessageNotModified" in name or "NotModified" in name:
                return
            logger.debug(f"sv edit failed: {name}")

    async def _sv_actor_name(self, event: Any) -> Tuple[str, int]:
        """اسم من ضغط (للعرض والتدقيق) — الكاش المحلي فقط بلا شبكة."""
        sender_id = int(getattr(event, "sender_id", 0) or 0)
        name = ""
        try:
            sender = getattr(event, "sender", None)
            if sender is not None:
                fn = str(getattr(sender, "first_name", "") or "").strip()
                ln = str(getattr(sender, "last_name", "") or "").strip()
                un = str(getattr(sender, "username", "") or "").strip()
                name = fn or (f"@{un}" if un else "")
                if ln and fn:
                    name += f" {ln}"
        except Exception:
            name = ""
        if not name and sender_id:
            name = f"ID {sender_id}"
        return (name or "مجهول")[:48], sender_id

    async def _handle_supervisor_callback(self, event: Any) -> None:
        """المنفذ الفعلي لأزرار بطاقة المشرفين — كل مسار يجيب الضغطة."""
        from unified_alerts.stats import get_unified_stats as _gus
        try:
            parsed = supervisor_card.parse_callback(getattr(event, "data", None))
            if parsed is None:
                _gus().inc("supervisor_cb_denied")
                await event.answer("زر غير صالح", alert=True)
                return
            dest = await self._sv_admin_dest()
            if not dest:
                _gus().inc("supervisor_cb_denied")
                await event.answer("بطاقة المشرفين غير مفعلة", alert=True)
                return
            allowed, reason = await self._sv_check_access(event, dest)
            if not allowed:
                _gus().inc("supervisor_cb_denied")
                logger.warning(
                    f"sv callback denied ({reason}) chat={getattr(event, 'chat_id', '?')} "
                    f"sender={getattr(event, 'sender_id', '?')}")
                await event.answer("للمشرفين فقط", alert=True)
                return
            db = self.db
            if db is None:
                _gus().inc("supervisor_cb_errors")
                await event.answer("الخدمة غير متاحة حالياً", alert=True)
                return
            task = await db.get_supervisor_task(parsed["task_id"])
            if not task:
                _gus().inc("supervisor_cb_errors")
                await event.answer("المهمة غير موجودة", alert=True)
                return
            tid = parsed["task_id"]
            action = parsed["action"]
            key = parsed["key"]
            actor, actor_id = await self._sv_actor_name(event)

            # ── زر الحالة: منبثق صادق بلا تغيير ──
            if action == supervisor_card.ACT_STATE:
                _gus().inc("supervisor_cb_ok")
                await event.answer(supervisor_card.state_summary(task), alert=True)
                return

            # ── الاستلام ──
            if action == supervisor_card.ACT_CLAIM:
                if str(task.get("state") or "new") != supervisor_card.STATE_NEW:
                    _gus().inc("supervisor_cb_ok")
                    prev = str(task.get("claimed_by") or "مشرف آخر")
                    await event.answer(f"مستلمة سابقاً بواسطة {prev}", alert=True)
                    return
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_CLAIMED,
                    claimed_by=actor, claimed_by_id=actor_id)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ الاستلام", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "claim", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_claimed")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(
                    {**task, "state": supervisor_card.STATE_CLAIMED,
                     "claimed_by": actor}))
                await event.answer("✅ استلمت الطلب", alert=True)
                return

            # ── القوائم ──
            if action == supervisor_card.ACT_CLASSIFY_MENU:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(
                    task, menu="classify"))
                await event.answer()
                return
            if action == supervisor_card.ACT_RATE_MENU:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(
                    task, menu="rate"))
                await event.answer()
                return
            if action == supervisor_card.ACT_ADV_MENU:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(
                    task, menu="advanced"))
                await event.answer()
                return
            if action == supervisor_card.ACT_BLOCK_CONFIRM:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(
                    task, menu="block_confirm"))
                await event.answer()
                return
            if action == supervisor_card.ACT_BACK:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(task))
                await event.answer()
                return

            # ── التصنيف ──
            if action == supervisor_card.ACT_CLASSIFY:
                label = supervisor_card.CLASSIFY_LABELS.get(key)
                if label is None:
                    _gus().inc("supervisor_cb_denied")
                    await event.answer("خيار غير معروف", alert=True)
                    return
                val = "" if key == "none" else key
                ok_set = await db.set_supervisor_task(tid, classification=val)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ التصنيف", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, f"classify:{key}", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_classified")
                fresh = {**task, "classification": val}
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(fresh))
                await event.answer(f"التصنيف: {label}", alert=True)
                return

            # ── التقييم ──
            if action == supervisor_card.ACT_RATE:
                label = supervisor_card.RATING_LABELS.get(key)
                if label is None:
                    _gus().inc("supervisor_cb_denied")
                    await event.answer("خيار غير معروف", alert=True)
                    return
                ok_set = await db.set_supervisor_task(tid, rating=key)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ التقييم", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, f"rate:{key}", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_rated")
                fresh = {**task, "rating": key}
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(fresh))
                await event.answer(f"التقييم: {label}", alert=True)
                return

            # ── رفض الطلب (متقدم) ──
            if action == supervisor_card.ACT_REJECT:
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_REJECTED,
                    classification="rej")
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ الرفض", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "reject", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                fresh = {**task, "state": supervisor_card.STATE_REJECTED,
                         "classification": "rej"}
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(fresh))
                await event.answer("🚫 تم رفض الطلب", alert=True)
                return

            # ── حظر المرسل (متقدم — بعد تأكيد) ──
            if action == supervisor_card.ACT_BLOCK:
                try:
                    sid = int(task.get("sender_id") or 0)
                except Exception:
                    sid = 0
                if sid <= 0:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("لا يوجد مرسل قابل للحظر", alert=True)
                    return
                try:
                    await db.block_sender(sid, reason="supervisor_card", by=actor)
                except Exception as e:
                    _gus().inc("supervisor_cb_errors")
                    logger.debug(f"sv block failed: {type(e).__name__}")
                    await event.answer("تعذر الحظر", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "block", actor=actor, actor_id=actor_id, detail=f"id={sid}")
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_blocked")
                await self._sv_edit_rows(event, supervisor_card.supervisor_rows(task))
                await event.answer(f"🚫 تم حظر المرسل ID {sid}", alert=True)
                return

            # ── معلومات المرسل (منبثق — من DB بلا شبكة) ──
            if action == supervisor_card.ACT_INFO:
                try:
                    sid = int(task.get("sender_id") or 0)
                except Exception:
                    sid = 0
                lines = ["معلومات المرسل:"]
                if sid > 0:
                    lines.append(f"المعرف: ID {sid}")
                    try:
                        facts = await db.get_contact_facts(sid) or {}
                        names = (facts.get("usernames") or [])
                        if names:
                            lines.append(f"اليوزرنيم: @{names[0]}")
                    except Exception:
                        pass
                else:
                    lines.append("(مرسل مخفي/بلا معرف)")
                lines.append(f"المرسل في: chat {int(task.get('chat_id') or 0)} / "
                             f"msg {int(task.get('message_id') or 0)}")
                _gus().inc("supervisor_cb_ok")
                await event.answer("\n".join(lines)[:200], alert=True)
                return

            # إجراء غير معروف — رفض صادق (أزرار قديمة/مصنوعة)
            _gus().inc("supervisor_cb_denied")
            await event.answer("زر غير معروف", alert=True)
        except Exception as e:
            _gus().inc("supervisor_cb_errors")
            logger.debug(f"sv callback error: {type(e).__name__}: {str(e)[:120]}")
            try:
                await event.answer("حدث خطأ", alert=True)
            except Exception:
                pass

    # ── تحويل الأزرار (بنية build_alert_buttons ← كائنات Telethon) ──
    @staticmethod
    def _convert_row(row: List[Dict[str, Any]]) -> List[Any]:
        """زر بلا بيانات صالحة يُحذف بصدق — لا أزرار ميتة أبداً.

        v16.3.0: بوابة السلك (is_safe_button_url) — رابط لا يطابق شكل
        تيليجرام يُحذف هنا أيضاً (طبقة MTProto) بدل رفض الإرسال من الخادم،
        والتكرار (نص، رابط) من إعادة بناء اللوحة يُزال عند التحويل."""
        out: List[Any] = []
        seen: set = set()
        for b in row or []:
            text = str(b.get("text") or "").strip()
            if not text:
                continue
            url = str(b.get("url") or "").strip()
            if url:
                if not is_safe_button_url(url):
                    continue  # رابط مشوّه → حذف صادق (لا زر ميت يُرفض كلياً)
                key = (text, url)
                if key in seen:
                    continue  # منع تكرار الزر عند إعادة بناء/إرسال البطاقة
                seen.add(key)
                out.append(_mk_url_button(text, url))
                continue
            copy_spec = b.get("copy_text")
            if isinstance(copy_spec, dict) and str(copy_spec.get("text") or "").strip():
                out.append(_mk_copy_button(text, str(copy_spec["text"])))
                continue
            data = b.get("callback_data")
            if data:
                payload = data if isinstance(data, bytes) else str(data).encode()
                out.append(_mk_callback_button(text, payload[:64]))
            # بلا url/copy/callback → الزر يُسقط (لا وهمي)
        return out

    @staticmethod
    def _convert_markup(buttons: List[List[Dict[str, Any]]]) -> Optional[ReplyInlineMarkup]:
        rows = [_mk_row(r) for r in (AlertBotClient._convert_row(row) for row in buttons or []) if r]
        return ReplyInlineMarkup(rows=rows) if rows else None

    # ── الإرسال (طبقة احتياطية بالأزرار — v11.0 / فحص الاسم v11.3) ──
    async def send_buttons(
        self,
        text_html: str,
        buttons: List[List[Dict[str, Any]]],
        target: Any = None,
        formatting_entities: Optional[List[Any]] = None,
        heal_pack: Optional[Tuple[str, Optional[List[Any]]]] = None,
    ) -> "SendReceipt":
        """يرسل HTML + أزراراً حقيقية عبر عميل البوت. قيمة صادقة = سلّم المسار
        التالي (حسابات المستخدمين). خطأ زر → إعادة بدون أزرار (النص بروابطه
        يبقى) قبل الاستسلام.

        v17.5 (مواصفة §5.9): يعيد SendReceipt (message_id + اللوحة المسلّمة)
        بدل bool — truthiness متوافق، فالمستدعيات القائمة تعمل كما هي.

        v11.3: heal_pack=(نص, كيانات) — إن أُسقط كيان رابط الاسم
        (tg://user?id) من الخادم لأن البوت لا يعرف المرسل، يُعدّل التنبيه
        فوراً برابط الرسالة المصدر مكان رابط الاسم (يفتح دائماً)."""
        if not self.is_alive:
            return False
        chat = int(target) if target else self.target_chat_id
        if not chat:
            return False
        markup = self._convert_markup(buttons)
        try:
            if formatting_entities:
                # v11.2: كيانات جاهزة من contact_target — تجاوز HTML parse
                # الذي يحذف tg://user?id صامتاً (السبب الجذري لفقدان النقر)
                sent = await self.client.send_message(
                    chat, text_html, buttons=markup,
                    formatting_entities=formatting_entities, link_preview=False,
                )
            else:
                sent = await self.client.send_message(
                    chat, text_html, parse_mode="html", buttons=markup, link_preview=False
                )
            # v11.3: استجابة الخادم تحمل الكيانات الناجية فعلاً — غياب
            # text_link عند موضع الاسم = الاسم وصل نصاً عادياً → إصلاح فوري.
            if heal_pack is not None:
                await self._heal_name_entity(chat, sent, markup, heal_pack)
            return SendReceipt(ok=True, message_id=int(getattr(sent, "id", 0) or 0),
                               markup_json=_markup_json(buttons))
        except RPCError as e:
            msg = (getattr(e, "message", "") or type(e).__name__).upper()
            if any(code in msg for code in _BUTTON_RETRY_ERRORS) and markup is not None:
                # v11.6: لا إسقاط صامت للوحة — أولاً إعادة بلوحة t.me فقط
                # (أزرار tg:// هي المشتبه الأرجح)، والنسخة النصية آخر منفذ
                # موثق بعد رفض اللوحة المصقولة أيضاً (لوج + عداد صادق).
                try:
                    rows = [
                        [b for b in row
                         if str(b.get("url") or "").startswith("https://t.me/")]
                        for row in (buttons or [])
                    ]
                    rows = [r for r in rows if r]
                    sanitized = self._convert_markup(rows) if rows else None
                except Exception:
                    sanitized = None
                if sanitized is not None:
                    logger.warning(
                        f"⚠️ AlertBotClient button rejected ({msg[:80]}) — "
                        "إعادة بلوحة t.me فقط (بدون أزرار tg://)"
                    )
                    try:
                        if formatting_entities:
                            await self.client.send_message(
                                chat, text_html, buttons=sanitized,
                                formatting_entities=formatting_entities,
                                link_preview=False,
                            )
                        else:
                            await self.client.send_message(
                                chat, text_html, parse_mode="html",
                                buttons=sanitized, link_preview=False
                            )
                        return SendReceipt(ok=True,
                                           message_id=0,
                                           markup_json=_markup_json(rows))
                    except Exception:
                        pass  # اللوحة المصقولة رُفضت أيضاً → النص أدناه
                metric_inc("user_buttons_dropped")
                logger.warning(
                    f"[ALERT] buttons=dropped (AlertBotClient) reason={msg[:80]} "
                    "— إعادة نصاً مع روابط الترويسة (قيد تيليجرام الموثق)"
                )
                try:
                    if formatting_entities:
                        await self.client.send_message(
                            chat, text_html, buttons=None,
                            formatting_entities=formatting_entities, link_preview=False,
                        )
                    else:
                        await self.client.send_message(
                            chat, text_html, parse_mode="html", buttons=None, link_preview=False
                        )
                    return SendReceipt(ok=True, message_id=0, markup_json="")
                except Exception:
                    return False
            logger.debug(f"AlertBotClient send failed: {type(e).__name__}: {str(e)[:120]}")
            return False
        except Exception as e:
            logger.debug(f"AlertBotClient send error: {type(e).__name__}: {str(e)[:120]}")
            return False

    # ── v11.3: فحص كيان الاسم + إصلاح ذاتي (رابط الرسالة المصدر) ──
    @staticmethod
    def _name_entity_present(sent_msg: Any) -> bool:
        """هل وصل كيان رابط لاسم المرسل داخل الرسالة المرسلة فعلاً؟

        v14.5.1: نتعرّف على MessageEntityTextUrl وMessageEntityTextMention
        معاً. إغفال TextMention سابقاً كان يُشغّل heal زائفاً على مرسل
        معروف للبوت (Telethon يُعيد TextMention لـ tg://user?id حين
        يعرف البوت المستخدم) فيُنزل رابط الاسم من "محادثة المرسل" إلى
        "عرض الرسالة" — نفس الإصلاح الذي طُبِّق في alert_bot.py v11.7.1
        على مسار Bot API.

        فشل القراءة لا يُعاقب عليه (True) — الفحص ميزة لا حكم."""
        try:
            ents = getattr(sent_msg, "entities", None) or []
            off = utf16_len(SENDER_LABEL)
            for e in ents:
                # v14.5.1: كلا نوعي الكيان يُعتبران نجاحاً
                if type(e).__name__ in (
                    "MessageEntityTextUrl",
                    "MessageEntityTextMention",
                ):
                    if (
                        int(getattr(e, "offset", -1)) == off
                        and int(getattr(e, "length", 0)) > 0
                    ):
                        return True
        except Exception:
            return True
        return False

    async def _heal_name_entity(
        self,
        chat: int,
        sent_msg: Any,
        markup: Any,
        heal_pack: Tuple[str, Optional[List[Any]]],
    ) -> None:
        """كيان الاسم أُسقط من الخادم → edit فوري بنفس النص/الأزرار ورابط
        الاسم = رابط الرسالة المصدر (يفتح دائماً لكل من يرى التنبيه).
        لا ترفع استثناءً أبداً — الإصلاح ميزة، فشله لا يكسر الإرسال."""
        try:
            if sent_msg is None or self._name_entity_present(sent_msg):
                return
            heal_text, heal_entities = heal_pack
            msg_id = getattr(sent_msg, "id", None)
            if not msg_id or not heal_text:
                return
            await self.client.edit_message(
                chat, message=msg_id, text=heal_text,
                formatting_entities=heal_entities, buttons=markup, link_preview=False,
            )
            logger.warning(
                "[SENDER] clickable_name=FAILED (server dropped the name entity) "
                "→ healed via source-message link (AlertBotClient)"
            )
        except Exception as e:
            logger.debug(f"name-entity heal failed: {type(e).__name__}: {str(e)[:100]}")
