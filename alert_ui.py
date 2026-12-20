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

import asyncio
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


def _shift_card_entities(entities: Any, old_text: str, new_text: str) -> Optional[list]:
    """v19.2.0: نقل كيانات التنسيق (روابط/غامق) بعد تغيير سطر الاسم.

    بطاقة الأعضاء = سطر الاسم ثم الجسم؛ التعديل يغيّر السطر الأول فقط،
    فكل كيان في الجسم يُزاح بفرق طول السطر (UTF-16 كما يعدّه تيليجرام)،
    وأي كيان يمس السطر الأول يُسقط (السطر الجديد نص خام بلا تنسيق).
    None = لا كيانات (تعديل نص خام كما سابقاً).
    """
    if not entities:
        return None
    try:
        old_first = old_text.split("\n", 1)[0]
        new_first = new_text.split("\n", 1)[0]
        boundary = utf16_len(old_first)
        delta = utf16_len(new_first) - boundary
        out = []
        for ent in entities:
            off = int(getattr(ent, "offset", 0) or 0)
            if off <= boundary:
                continue
            try:
                ent.offset = off + delta
            except Exception:
                continue
            out.append(ent)
        return out or None
    except Exception:
        return None


async def _edit_member_card(client: Any, chat: int, mid: int, msg: Any,
                            old_text: str, new_text: str) -> None:
    """v19.2.0: تعديل سطر الاسم مع الحفاظ على أزرار البطاقة وتنسيقها.

    editMessage بلا reply_markup يُسقط لوحة الأزرار — فتُمرر كما هي.
    """
    markup = getattr(msg, "reply_markup", None) if msg is not None else None
    ents = _shift_card_entities(
        list(getattr(msg, "entities", None) or []) if msg is not None else None,
        old_text, new_text)
    kwargs: Dict[str, Any] = {"link_preview": False}
    if markup is not None:
        kwargs["buttons"] = markup
    if ents:
        kwargs["formatting_entities"] = ents
    else:
        kwargs["parse_mode"] = None
    await client.edit_message(chat, mid, new_text, **kwargs)
# v18.5.0 (نظام الأوامر): سجل الأوامر + الحوكمة + المفوّض — وحدة خالصة
# بلا أي شبكة في الاستيراد (فشل استيرادها = الأوامر تعطّل بصدق بلا انهيار).
try:
    import bot_commands  # noqa: E402
except Exception as _bc_err:  # pragma: no cover - defensive
    bot_commands = None  # type: ignore[assignment]
    logger.warning(f"bot_commands import skipped: {type(_bc_err).__name__}")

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



# v19.0.0 (R11): /start بكل أشكاله — المعالج العام يستثني ^/start\b أصلاً
START_PATTERN = r"^/start(?:@\w+)?(?:\s+\S.*)?$"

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
        # ══ v18.4.0 (بطاقة التنبيه) ══
        # مرجع بوت الإدارة (نسخة AlertBot الإدارية) — يضبطه main.initialize
        # لأزرار التصعيد/الردود الجاهزة/التصدير؛ غيابه يعطّلها بصدق.
        self.admin_bot_ref: Any = None
        # تدفق ملاحظة المشرف: sender_id → {"task_id", "at"} (TTL 10 دقائق)
        self._sv_note_pending: Dict[int, Dict[str, Any]] = {}
        # تأكيد الرد الجاهز: admin_chat_id → {"task_id", "idx", "at"}
        self._canned_pending: Dict[int, Dict[str, Any]] = {}
        # ══ v18.5.0 (نظام الأوامر): سياق الأوامر الحي — يضبطه main.initialize
        # بعد الإقلاع (مراجع db/bot/alert_bot)؛ غيابه يبني سياقاً مصغراً
        # عند أول أمر (db فقط) — الأوامر القرائية تعمل، العمليات الحيّة
        # ترد برسالة صادقة عن غياب الاتصال.
        self.commands_ctx: Any = None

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
            # v18.5.0: تسجيل قائمة الأوامر الرسمية على تيليجرام — فشلها
            # تحذير فقط (القائمة تُكمل آلياً في إقلاع قادم؛ بلا انهيار).
            await self._register_command_menu()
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

        # ══ v18.4.0 (بطاقة التنبيه): /start في خاص البوت ══
        # على كل مشرف أن يضغط Start أولاً (مواصفة حرفية) — الرد يوثّق
        # التفعيل ويخبر المشرف بحالته من ADMIN_USER_IDS.
        # v19.0.0 (R11): يقبل أيضاً /start@bot و/start <param> (روابط t.me/bot?start=…)
        @client.on(events.NewMessage(pattern=START_PATTERN, incoming=True))
        async def _bot_start(ev: Any) -> None:  # pragma: no cover - wiring only
            await self._handle_bot_start(ev)

        # ══ v18.5.0 (نظام الأوامر): كل أوامر البوت تعمل فعلياً ══
        # خاص البوت + قناة المشرفين — حوكمة المالك/المشرفين/أعضاء القناة.
        # /start مستثناة (معالجها المخصص أدناه يحتفظ بعقد تفعيل المشرفين)
        # — باقي الأوامر تمر عبر bot_commands.handle_bot_command.
        if bot_commands is not None:
            @client.on(events.NewMessage(pattern=r"^/(?!start\b)", incoming=True))
            async def _bot_command(ev: Any) -> None:  # pragma: no cover - wiring only
                await self._handle_command_event(ev)

        # ══ v18.4.0: تدفق نص الملاحظة — زر 📝 ملاحظة يطلب النص ويتتبع
        # رد المشرف التالي في الخاص (TTL 10 دقائق) ثم يُحفظ في البطاقة.
        @client.on(events.NewMessage(incoming=True))
        async def _bot_note_text(ev: Any) -> None:  # pragma: no cover - wiring only
            await self._handle_note_text(ev)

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
        """وجهة بطاقة المشرفين من CFG — 0 بلا قيمة.

        v18.4.1 (قرار المالك): قناة المشرفين SUPERVISORS_CHANNEL_ID
        أولاً (سالب)؛ غيابها يعيد ADMIN_ALERT_CHAT_ID المشترقة (توافق
        خلفي موثق).
        """
        try:
            from config import CFG
            ch = int(getattr(CFG, "SUPERVISORS_CHANNEL_ID", 0) or 0)
            if ch < 0:
                return ch
            return int(getattr(CFG, "ADMIN_ALERT_CHAT_ID", 0) or 0)
        except Exception:
            return 0

    def _sv_admin_ids(self) -> Tuple[int, ...]:
        """قائمة المشرفين المصرح لهم من CFG — () عند غياب الإعداد.

        المالك 8131176720 مضاف دائماً في config (مواصفة بطاقة التنبيه).
        """
        try:
            from config import CFG
            ids = tuple(int(a) for a in (getattr(CFG, "ADMIN_USER_IDS", ()) or ()))
            return tuple(a for a in ids if a > 0)
        except Exception:
            return ()

    def _sv_member_links_from_ctx(self, ctx: Any) -> Dict[str, Any]:
        """روابط صف [ مراسلة ][ عرض الرسالة ] من السياق الحقيقي حصراً.

        يوزرنيم صالح → t.me؛ وإلا contact_url الموثق؛ وإلا callback
        الاحتياطي (نافذة المتاح)؛ بلا رابط عرض صالح → لا زر (لا اختراع).
        """
        links: Dict[str, Any] = {}
        if not isinstance(ctx, dict):
            return links
        try:
            sid = int(ctx.get("sender_id") or 0)
            username = str(ctx.get("username") or "").strip().lstrip("@")
            contact: Optional[Dict[str, Any]] = None
            if username:
                try:
                    from message_context import is_active_username
                    if is_active_username(username):
                        contact = {"text": "💬 مراسلة",
                                   "url": f"https://t.me/{username}"}
                except Exception:
                    contact = None
            if contact is None:
                curl = str(ctx.get("contact_url") or "").strip()
                if curl and is_safe_button_url(curl):
                    contact = {"text": "💬 مراسلة", "url": curl}
            if contact is None and sid > 0:
                contact = {"text": "💬 مراسلة",
                           "callback_data": f"contactinfo_{sid}"}
            if contact:
                links["contact"] = contact
            ml = str(ctx.get("msg_link") or "").strip()
            if ml and ml != "#" and is_safe_button_url(ml):
                links["view"] = {"text": "👁 عرض الرسالة", "url": ml}
        except Exception:
            pass
        return links

    def _admin_card_html_from_ctx(self, ctx: Any) -> Optional[str]:
        """قالب بطاقة المشرفين الكامل من سياق DB (منطق monitors نفسه)."""
        try:
            if not isinstance(ctx, dict) or not ctx:
                return None
            from supervisor_card import admin_card_html, request_code
            c = dict(ctx)
            c["code"] = str(c.get("code") or request_code(c.get("task_id")))
            return admin_card_html(c)
        except Exception:
            return None

    async def _sv_check_access(
        self, event: Any, dest: int,
    ) -> Tuple[bool, str]:
        """حارسا المحادثة والصلاحية معاً — (مسموح، سبب).

        v18.4.0 (مواصفة حرفية): ADMIN_USER_IDS مضبوطة ⇒ الضاغط ضمن القائمة
        حصراً — التحقق من from_user.id داخل معالج الأزرار.
        v18.4.2 (قرار المالك الحي 2026-12-17): «أي عضو في قناة المشرفين
        يعتبر مشرفاً مصرحاً له بكل الميزات» — الضغط من قناة المشرفين من
        خارج القائمة يُفحص عضوياً: participant فعلي (بلا has_left/banned)
        = مصرح. خارج القناة أو فشل الفحص ⇒ رفض صادق (فشل-مغلق).
        القائمة تبقى تجاوزاً فورياً بلا شبكة (ويعمل حتى لو تعطل فحص العضوية).
        """
        chat_id = getattr(event, "chat_id", None)
        if not self._same_chat(chat_id, dest):
            return False, "wrong_chat"
        sender_id = getattr(event, "sender_id", None)
        ids = self._sv_admin_ids()
        if ids:
            ok, reason = supervisor_card.is_privileged_press(
                dest, sender_id, None, admin_ids=ids)
            if ok:
                return True, ""
            # ══ v18.4.2 — حوكمة العضوية (قرار المالك): خارج القائمة لكنه
            # عضو فعلي في قناة المشرفين ⇒ مصرح بكل الميزات.
            if dest < 0 and sender_id:
                try:
                    perm = await event.client.get_permissions(dest, sender_id)
                except Exception as e:
                    logger.debug(
                        f"sv membership check failed: {type(e).__name__} "
                        "— deny honestly (fail-closed)")
                    perm = None
                if perm is not None \
                        and not bool(getattr(perm, "has_left", True)) \
                        and not bool(getattr(perm, "is_banned", False)):
                    return True, "channel_member"
            return False, reason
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

    # ══ v18.4.0 — مزامنة النسخ وبطاقة الأعضاء ═══════════════════════════

    async def _sync_admin_copies(
        self, event: Any, db: Any, task: Dict[str, Any],
        exclude_chat: int = 0,
    ) -> None:
        """تحديث كل النسخ الإدارية (القناة/كل مشرف) نصاً وأزراراً مع أي تغيير.

        (alert_id, chat_id, message_id) من supervisor_card_copies — التعديل
        عبر عميل البوت الحي (MTProto) للرسالة التي أرسلها البوت نفسه.
        v18.4.1: chat_id سالب = نسخة قناة المشرفين — تُحدّث كما هي
        (الشرط cid == 0 حصراً وليس cid <= 0).
        فشل أي نسخة لوج فقط — لا يوقف بقية النسخ.
        """
        try:
            tid = int(task.get("task_id") or 0)
        except Exception:
            return
        if tid <= 0 or db is None:
            return
        try:
            ctx = await db.get_supervisor_card_context(tid) or {}
            html = self._admin_card_html_from_ctx(ctx)
            fresh = await db.get_supervisor_task(tid) or task
            rows = supervisor_card.supervisor_rows(
                fresh, links=self._sv_member_links_from_ctx(ctx))
            copies = await db.get_supervisor_card_copies(tid) or []
            for copy in copies:
                try:
                    cid = int(copy.get("chat_id") or 0)
                    mid = int(copy.get("message_id") or 0)
                except Exception:
                    continue
                if cid == 0 or mid <= 0 or cid == exclude_chat:
                    continue
                try:
                    await event.client.edit_message(
                        cid, mid, html or "", parse_mode="html",
                        buttons=self._convert_markup(rows))
                except Exception as e:
                    name = type(e).__name__
                    if "NotModified" not in name:
                        logger.debug(
                            f"sv copy edit failed ({cid}): {name}")
        except Exception as e:
            logger.debug(f"sv copies sync skipped: {type(e).__name__}")

    async def _sync_member_card_now(
        self, event: Any, db: Any, task: Dict[str, Any],
        label_val: str, display: str,
    ) -> bool:
        """تعديل بطاقة الأعضاء لنفس الطلب خلال ثانيتين (سطر الاسم فقط).

        بطاقة مسلّمة عبر البوت فقط (bot_message_id من alerts) — بطاقات
        حسابات المستخدمين لا يملكها البوت (فشل صادق يُسجل).
        """
        try:
            from config import CFG
            msg_hash = str(task.get("msg_hash") or "")
            pos = await db.get_member_card_position(msg_hash) or {}
            mid = int(pos.get("bot_message_id") or 0)
            if mid <= 0:
                return False
            tgt = int(getattr(CFG, "TARGET_GROUP_ID", 0) or 0)
            if tgt <= 0:
                return False
            msg = await event.client.get_messages(tgt, ids=mid)
            old_text = str(getattr(msg, "message", "") or "") if msg is not None else ""
            if not old_text:
                return False
            mode = str(getattr(CFG, "MEMBERS_LABEL_DISPLAY", "full") or "full")
            # تعديل عبر MTProto نص خام — بلا تهريب HTML هنا
            name_line = supervisor_card.member_name_line(display, label_val, mode)
            new_text = supervisor_card.member_card_edit_text(old_text, name_line)
            if new_text != old_text:
                await _edit_member_card(event.client, tgt, mid, msg, old_text, new_text)
            return True
        except Exception as e:
            logger.debug(f"member card sync skipped: {type(e).__name__}")
            return False

    def _spawn_member_sync_24h(
        self, event: Any, db: Any, sender_id: int, label_val: str,
        skip_hash: str = "",
    ) -> None:
        """مزامنة بطاقات المرسل في آخر 24 ساعة (حتى 20) — مهمة خلفية."""
        async def _job() -> None:
            try:
                import time as _t
                from config import CFG
                rows = await db.list_recent_sender_alerts(
                    int(sender_id or 0), since_ts=_t.time() - 86400, limit=20)
                tgt = int(getattr(CFG, "TARGET_GROUP_ID", 0) or 0)
                if tgt <= 0:
                    return
                mode = str(getattr(CFG, "MEMBERS_LABEL_DISPLAY", "full") or "full")
                for r in rows or []:
                    try:
                        if skip_hash and str(r.get("message_hash") or "") == skip_hash:
                            continue  # عُدّلت لحظياً للتو
                        mid = int(r.get("bot_message_id") or 0)
                        if mid <= 0:
                            continue
                        msg = await event.client.get_messages(tgt, ids=mid)
                        old_text = str(getattr(msg, "message", "") or "") \
                            if msg is not None else ""
                        if not old_text:
                            continue
                        display = str(r.get("sender_display") or "") or "مرسل غير محدد"
                        name_line = supervisor_card.member_name_line(
                            display, label_val, mode)
                        new_text = supervisor_card.member_card_edit_text(
                            old_text, name_line)
                        if new_text != old_text:
                            await _edit_member_card(
                                event.client, tgt, mid, msg, old_text, new_text)
                    except Exception as e:
                        logger.debug(
                            f"member 24h sync row skipped: {type(e).__name__}")
            except Exception as e:
                logger.debug(f"member 24h sync skipped: {type(e).__name__}")
        try:
            from task_util import spawn_bg
            spawn_bg(_job(), name="sv-member-sync-24h")
        except Exception:
            pass

    # ══ v18.4.0 — /start وتدفق الملاحظة ═════════════════════════════════

    async def _handle_bot_start(self, event: Any) -> None:
        """رد /start في خاص البوت — توثيق تفعيل المشرف (فشل-آمن).

        v18.5.0: غير المصرح له يحصل على رسالة الترحيب الرسمية (نفس نص
        أمر /start في نظام الأوامر — مصدر واحد) بدل جملة الرفض المجردة؛
        المشرف المصرح له يبقى بهذه الرسالة كما هي (عقد التفعيل).
        """
        try:
            if not getattr(event, "is_private", False):
                return
            ids = self._sv_admin_ids()
            sid = int(getattr(event, "sender_id", 0) or 0)
            if ids:
                if supervisor_card.is_admin_member(sid, ids):
                    await event.respond(
                        "🛡 أهلاً بك في بطاقة المشرفين.\n"
                        "بطاقات الطلبات ستصلك هنا — اضغط Start كان مفعلّاً. "
                        "الأزرار تعمل للمشرفين المصرّح لهم فقط.")
                else:
                    # v18.5.0: ترحيب كامل + حوكمة الأوامر شرح صادق
                    # (أعضاء قناة المشرفين مصرحون بالحوكمة الحية — هنا
                    # الفحص القائمة فقط لتكلفة صفرية، الفحص الحي في الأوامر).
                    try:
                        v = str(getattr(__import__("config").CFG,
                                        "BOT_VERSION", ""))
                    except Exception:
                        v = ""
                    if bot_commands is not None:
                        await event.respond(
                            bot_commands.build_welcome(v), parse_mode="html")
                    else:
                        await event.respond(
                            "أهلاً بك. هذا البوت لتنبيهات المشرفين — "
                            "أنت غير مدرج في قائمة المشرفين.")
            else:
                await event.respond(
                    "🛡 أهلاً بك في بطاقة المشرفين — بطاقات الطلبات "
                    "ستصل هنا.")
        except Exception as e:
            logger.debug(f"bot start reply skipped: {type(e).__name__}")

    # ══ v18.5.0 (نظام الأوامر) ════════════════════════════════════════════

    async def _register_command_menu(self) -> None:
        """تسجيل قائمة الأوامر الرسمية على تيليجرام (SetBotCommands).

        المصدر الوحيد: bot_commands.COMMANDS (نفس أوامر المالك وأوصافها
        وترتيبها) — نطاق افتراضي + نطاق عربي. الفشل = تحذير فقط:
        البوت يعمل بلا قائمة (الأوامر تُرسل يدوياً وتُجاب كما هي).
        """
        if self.client is None or bot_commands is None:
            return
        try:
            from telethon.tl import functions, types
            cmds = [types.BotCommand(command=c, description=d)
                    for c, d in bot_commands.COMMANDS]
            await self.client(functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(), lang_code="",
                commands=cmds))
            await self.client(functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(), lang_code="ar",
                commands=cmds))
            logger.info(
                f"✅ قائمة أوامر البوت مسجلة: {len(cmds)} أمراً "
                "(default + ar) — من bot_commands.COMMANDS"
            )
        except Exception as e:
            logger.warning(
                f"⚠️ تسجيل قائمة الأوامر فشل ({type(e).__name__}: "
                f"{str(e)[:120]}) — البوت يعمل والقائمة تُعاد في الإقلاع التالي"
            )

    def _command_scope_ok(self, event: Any) -> bool:
        """نطاق الأوامر: خاص البوت أو قناة المشرفين حصراً.

        قناة الأعضاء (TARGET_GROUP_ID) لا تجيب أي أمر — وجهة تنبيهات
        للعرض فقط، وأي رد إداري فيها ضوضاء على الأعضاء.
        """
        if getattr(event, "is_private", False):
            return True
        try:
            from config import CFG
            sv = int(getattr(CFG, "SUPERVISORS_CHANNEL_ID", 0) or 0)
        except Exception:
            sv = 0
        if sv < 0 and self._same_chat(getattr(event, "chat_id", None), sv):
            return True
        return False

    async def _handle_command_event(self, event: Any) -> None:
        """تنفيذ أمر البوت فعلياً — حوكمة ثم رد HTML فشل-آمن.

        * النطاق: خاص البوت + قناة المشرفين (قرار المالك v18.4.2 ممتد).
        * غير المصرح له: أوامر الإدارة ترفض برسالة صادقة؛ الأوامر العامة
          (start/help/about/version/report) تعمل للجميع.
        * أي فشل = تسجيل وتجاهل صامت — لا يمس مسار الأعضاء إطلاقاً.
        """
        if bot_commands is None:
            return
        try:
            if not self._command_scope_ok(event):
                return
            raw = str(getattr(event, "raw_text", "") or "").strip()
            if not raw.startswith("/"):
                return
            sid = getattr(event, "sender_id", None)
            ctx = self.commands_ctx
            if ctx is None:
                # سياق مصغر فشل-آمن — يُستبدل بالسياق الكامل من main.initialize
                ctx = bot_commands.CommandContext(db=self.db, alert_ui=self)
                self.commands_ctx = ctx
            # v19.1.0 (R12): منشور قناة البث يحمل هوية القناة لا هوية المشرف —
            # وفي قناة البث (أو باسم المجموعة كمشرف مجهول) لا ينشر إلا المشرفون،
            # فيُعامل كمشرف مصرح للأوامر العادية (لا لأوامر المستوى الأعلى).
            channel_post = bool(
                not getattr(event, "is_private", False)
                and sid is not None
                and self._same_chat(sid, getattr(event, "chat_id", None))
            )
            handled, reply = await bot_commands.handle_bot_command(
                ctx, sid, raw, channel_post=channel_post)
            if handled and reply:
                try:
                    await event.respond(reply, parse_mode="html",
                                        link_preview=False)
                except Exception as reply_err:
                    logger.debug(
                        f"cmd reply failed: {type(reply_err).__name__}")
        except Exception as e:
            logger.debug(f"command handler skipped: {type(e).__name__}: "
                         f"{str(e)[:120]}")

    async def _handle_note_text(self, event: Any) -> None:
        """التقاط نص الملاحظة بعد زر 📝 — رد المشرف التالي في الخاص."""
        try:
            raw = getattr(event, "raw_text", "") or ""
            if not raw or str(raw).strip().startswith("/"):
                return
            if not getattr(event, "is_private", False):
                return
            sid = int(getattr(event, "sender_id", 0) or 0)
            pend = self._sv_note_pending.pop(sid, None)
            if not pend:
                return
            import time as _t
            if _t.time() - float(pend.get("at") or 0) > 600:
                try:
                    await event.respond("⏳ انتهت مدة إدخال الملاحظة — اضغط الزر مجدداً.")
                except Exception:
                    pass
                return
            db = self.db
            tid = int(pend.get("task_id") or 0)
            task = await db.get_supervisor_task(tid) if db is not None else None
            if db is None or not task:
                try:
                    await event.respond("المهمة غير موجودة — تم إلغاء الملاحظة.")
                except Exception:
                    pass
                return
            note = str(raw).strip()[:500]
            actor, actor_id = await self._sv_actor_name(event)
            ok_set = await db.set_supervisor_task(tid, note=note)
            if ok_set:
                await db.record_supervisor_event(
                    tid, "note", actor=actor, actor_id=actor_id,
                    detail=note[:120])
            try:
                await event.respond(
                    "✅ تم حفظ الملاحظة في البطاقة." if ok_set
                    else "تعذر حفظ الملاحظة — حاول مجدداً.")
            except Exception:
                pass
            if ok_set:
                await self._sync_admin_copies(event, db, task)
        except Exception as e:
            logger.debug(f"note text handler skipped: {type(e).__name__}")

    # ══ v18.3.0/v18.4.0 — معالج أزرار بطاقة المشرفين ════════════════════
    # العقد الأمني (لا استثناء):
    #   1) بادئة sv_ حصراً + تفكيك صارم (parse_callback) — غير المعروف رفض.
    #   2) حارس المحادثة: البطاقة تعيش في قناة المشرفين (v18.4.1 — قرار
    #      المالك) أو خاص كل مشرف في وضع التوافق (F-26 نفسه).
    #   3) حارس الصلاحية: ADMIN_USER_IDS ⇒ from_user.id ضمن القائمة حصراً
    #      (مواصفة بطاقة التنبيه)؛ القائمة فارغة ⇒ السلوك القديم.
    #   4) صلاحية الأزرار: 7 أيام من إنشاء البطاقة ثم كل الأزرار ميتة.
    #   5) كل انتقال حالة يُسجل في supervisor_task_events (تدقيق كامل).
    # فشل-آمن: أي خطأ هنا لا يمس مسار الأعضاء ولا الإرسال إطلاقاً.
    async def _handle_supervisor_callback(self, event: Any) -> None:
        """المنفذ الفعلي لأزرار بطاقة المشرفين — كل مسار يجيب الضغطة."""
        from unified_alerts.stats import get_unified_stats as _gus
        try:
            parsed = supervisor_card.parse_callback(getattr(event, "data", None))
            if parsed is None:
                _gus().inc("supervisor_cb_denied")
                await event.answer("زر غير صالح", alert=True)
                return
            ids = self._sv_admin_ids()
            dest = await self._sv_admin_dest()
            if ids:
                # نسخة البطاقة تعيش في قناة المشرفين (أو خاص كل مشرف في
                # وضع التوافق) — وجهة الضغطة هي المحادثة نفسها
                dest = int(getattr(event, "chat_id", 0) or 0)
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
            # v19.2.0: القراءات الثلاث المستقلة متوازية (كانت متسلسلة —
            # 3 رحلات DB/شبكة قبل أي استجابة للمشرف).
            _task_r, _ctx_r, _actor_r = await asyncio.gather(
                db.get_supervisor_task(parsed["task_id"]),
                db.get_supervisor_card_context(parsed["task_id"]),
                self._sv_actor_name(event),
                return_exceptions=True,
            )
            task = _task_r if isinstance(_task_r, dict) else None
            if not task:
                _gus().inc("supervisor_cb_errors")
                await event.answer("المهمة غير موجودة", alert=True)
                return
            tid = parsed["task_id"]
            action = parsed["action"]
            key = parsed["key"]
            if isinstance(_actor_r, BaseException):
                actor, actor_id = await self._sv_actor_name(event)
            else:
                actor, actor_id = _actor_r

            # ══ صلاحية الأزرار — 7 أيام من إنشاء البطاقة (مواصفة حرفية) ══
            if supervisor_card.is_expired(task):
                _gus().inc("supervisor_cb_expired")
                await event.answer(
                    "⏳ انتهت صلاحية أزرار هذه البطاقة (7 أيام)", alert=True)
                return

            ctx = _ctx_r if isinstance(_ctx_r, dict) else (
                await db.get_supervisor_card_context(tid) or {})
            links = self._sv_member_links_from_ctx(ctx)

            def _rows(t: Dict[str, Any], menu: str = ""):
                return supervisor_card.supervisor_rows(t, menu=menu, links=links)

            # ── v19.4.0: ترقية بطاقة حزام المراجعة إلى قناة الأعضاء ──
            if action == getattr(supervisor_card, "ACT_PROMOTE", "pm"):
                from unified_alerts.review_registry import get_review_registry
                _mh = str(task.get("msg_hash") or "")
                _fn = get_review_registry().pop(_mh) if _mh else None
                if _fn is None:
                    _gus().inc("supervisor_cb_ok")
                    await event.answer(
                        "⏳ انتهت صلاحية الترقية أو أُرسل الطلب مسبقاً — "
                        "يمكنك مراسلة المرسل مباشرة من البطاقة", alert=True)
                    return
                try:
                    _ok_pm = bool(await _fn())
                except Exception as _pm_e:
                    _ok_pm = False
                    logger.warning(f"review promote failed: {type(_pm_e).__name__}: {_pm_e}")
                try:
                    await db.record_supervisor_event(
                        tid, "promote", actor=actor, actor_id=actor_id,
                        detail="ok" if _ok_pm else "failed")
                except Exception:
                    pass
                _gus().inc("supervisor_cb_ok" if _ok_pm else "supervisor_cb_errors")
                await event.answer(
                    "📤 أُرسل الطلب لقناة الأعضاء" if _ok_pm
                    else "تعذر الإرسال (مكرر/مشابه أو خطأ مؤقت)", alert=True)
                return

            # ── زر الحالة: منبثق صادق بلا تغيير ──
            if action == supervisor_card.ACT_STATE:
                _gus().inc("supervisor_cb_ok")
                await event.answer(supervisor_card.state_summary(task), alert=True)
                return

            # ── الاستلام الذري — أول مشرف يضغط يستلم (UPDATE شرطي في DB) ──
            if action == supervisor_card.ACT_CLAIM:
                if str(task.get("state") or "new") != supervisor_card.STATE_NEW:
                    _gus().inc("supervisor_cb_ok")
                    prev = str(task.get("claimed_by") or "مشرف آخر")
                    await event.answer(f"مستلمة سابقاً بواسطة {prev}", alert=True)
                    return
                ok_set = await db.claim_supervisor_task(tid, actor, actor_id)
                if not ok_set:
                    # سباق حقيقي: مشرف آخر استلم بين القراءة والتحديث
                    _gus().inc("supervisor_cb_ok")
                    fresh = await db.get_supervisor_task(tid) or task
                    prev = str(fresh.get("claimed_by") or "مشرف آخر")
                    await event.answer(f"مستلمة سابقاً بواسطة {prev}", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "claim", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_claimed")
                fresh = await db.get_supervisor_task(tid) or {
                    **task, "state": supervisor_card.STATE_CLAIMED,
                    "claimed_by": actor}
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer("✋ استلمت الطلب", alert=True)
                # يظهر لغيره من استلمه — تحديث بقية النسخ
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── الإنجاز ──
            if action == supervisor_card.ACT_COMPLETE:
                if str(task.get("state") or "new") != supervisor_card.STATE_CLAIMED:
                    _gus().inc("supervisor_cb_ok")
                    await event.answer("الطلب ليس في حالة مستلمة", alert=True)
                    return
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_COMPLETED)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ الإنجاز", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "complete", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_completed")
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer("✅ تم إنجاز الطلب", alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── التحرير (يعيد الطلب جديداً) ──
            if action == supervisor_card.ACT_RELEASE:
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_NEW,
                    claimed_by="", claimed_by_id=0, claimed_at=0)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر التحرير", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "release", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer("↩️ أعيد الطلب جديداً", alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── التحويل (مسح الاستلام — الطلب يعود جديداً للجميع) ──
            if action == supervisor_card.ACT_TRANSFER:
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_NEW,
                    claimed_by="", claimed_by_id=0, claimed_at=0)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر التحويل", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "transfer", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer("🔀 تم التحويل — الطلب عاد جديدًا للجميع", alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=0)
                return

            # ── إعادة الفتح بعد الإنجاز ──
            if action == supervisor_card.ACT_REOPEN:
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_CLAIMED,
                    claimed_by=actor, claimed_by_id=actor_id,
                    claimed_at=None)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر إعادة الفتح", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "reopen", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer("🔓 أُعيد فتح الطلب", alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── القوائم ──
            if action == supervisor_card.ACT_CLASSIFY_MENU:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, _rows(task, menu="classify"))
                await event.answer()
                return
            if action == supervisor_card.ACT_RATE_MENU:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, _rows(task, menu="rate"))
                await event.answer()
                return
            if action == supervisor_card.ACT_ADV_MENU:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, _rows(task, menu="advanced"))
                await event.answer()
                return
            if action == supervisor_card.ACT_BLOCK_CONFIRM:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, _rows(task, menu="block_confirm"))
                await event.answer()
                return
            if action == supervisor_card.ACT_CANNED:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, _rows(task, menu="canned"))
                await event.answer()
                return
            if action == supervisor_card.ACT_BACK:
                _gus().inc("supervisor_cb_ok")
                await self._sv_edit_rows(event, _rows(task))
                await event.answer()
                return

            # ── تصنيف المرسل (sender_labels — على sender_id حصراً) ──
            if action == supervisor_card.ACT_CLASSIFY:
                if key not in ("none",) and key not in supervisor_card.LABEL_AR:
                    _gus().inc("supervisor_cb_denied")
                    await event.answer("خيار غير معروف", alert=True)
                    return
                try:
                    sid = int(task.get("sender_id") or 0)
                except Exception:
                    sid = 0
                if sid <= 0:
                    # مواصفة حرفية: المرسل بلا user_id لا يمكن تصنيفه
                    _gus().inc("supervisor_cb_denied")
                    await event.answer(
                        "لا يمكن تصنيف هذا المرسل — ليس لديه معرف مستخدم "
                        "(حساب مخفي/قناة)", alert=True)
                    return
                label_val = "" if key == "none" else key
                display = str(ctx.get("display") or "") or "مرسل غير محدد"
                # ══ v19.2.0: التصنيف اللحظي ══
                # الحفظ الدائم (sender_labels) وتعديل بطاقة الأعضاء يجريان
                # في اللحظة نفسها (gather) — لا ينتظر القوسان أمام الاسم أي
                # كتابة DB. فشل الحفظ → إعادة البطاقة لتصنيفها السابق (صدق).
                from config import CFG as _CFG_L
                _instant = bool(getattr(_CFG_L, "INSTANT_LABEL_SYNC", True))
                if _instant:
                    try:
                        _prev_row = await db.get_sender_label(sid)
                    except Exception:
                        _prev_row = None
                    _prev_label = str((_prev_row or {}).get("label") or "")
                    ok_set, _synced = await asyncio.gather(
                        db.set_sender_label(
                            sid, label_val, labeled_by=actor, labeled_by_id=actor_id),
                        self._sync_member_card_now(event, db, task, label_val, display),
                        return_exceptions=True,
                    )
                    ok_set = ok_set is True
                    if not ok_set and _synced is True and _prev_label != label_val:
                        try:
                            await self._sync_member_card_now(
                                event, db, task, _prev_label, display)
                        except Exception:
                            pass
                else:
                    ok_set = await db.set_sender_label(
                        sid, label_val, labeled_by=actor, labeled_by_id=actor_id)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ التصنيف", alert=True)
                    return
                _gus().inc("supervisor_cb_ok")
                _gus().inc("supervisor_classified")
                lbl_ar = supervisor_card.LABEL_AR.get(label_val)
                await event.answer(
                    f"التصنيف: {lbl_ar}" if lbl_ar else "تمت إزالة التصنيف",
                    alert=True)
                # لقطة على المهمة لعرضها في السطر الإداري (بعد رد المشرف)
                await db.set_supervisor_task(tid, classification=label_val)
                await db.record_supervisor_event(
                    tid, f"label:{key or 'none'}", actor=actor,
                    actor_id=actor_id, detail=f"sender={sid}")
                fresh = await db.get_supervisor_task(tid) or dict(
                    task, classification=label_val)
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                if not _instant:
                    # ══ مزامنة بطاقة الأعضاء — نفس الطلب ══
                    await self._sync_member_card_now(
                        event, db, task, label_val, display)
                # ثم بطاقاته في آخر 24 ساعة (حتى 20) — مهمة خلفية
                self._spawn_member_sync_24h(
                    event, db, sid, label_val,
                    skip_hash=str(task.get("msg_hash") or ""))
                # وتحديث كل النسخ الإدارية (سطر التصنيف يتغير)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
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
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer(f"التقييم: {label}", alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── علامات الجودة (طلب دقيق/تنبيه خاطئ) ──
            if action in (supervisor_card.ACT_QUALITY_GOOD,
                          supervisor_card.ACT_QUALITY_BAD):
                q = "precise" if action == supervisor_card.ACT_QUALITY_GOOD else "wrong"
                ok_set = await db.set_supervisor_task(tid, quality=q)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر حفظ العلامة", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, f"quality:{q}", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer(supervisor_card.QUALITY_LABELS[q], alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── ملاحظة — البوت يطلب النص ويحفظ رد المشرف التالي ──
            if action == supervisor_card.ACT_NOTE:
                import time as _t
                self._sv_note_pending[int(getattr(event, "sender_id", 0) or 0)] = {
                    "task_id": tid, "at": _t.time()}
                _gus().inc("supervisor_cb_ok")
                await event.answer(
                    "📝 أرسل نص الملاحظة الآن في هذه المحادثة (10 دقائق)",
                    alert=True)
                return

            # ── السجل (منبثق من supervisor_task_events) ──
            if action == supervisor_card.ACT_LOG:
                evs = await db.get_supervisor_task_log(tid) or []
                lines = ["📋 سجل الطلب (الأحدث أولاً):"]
                if not evs:
                    lines.append("— لا أحداث بعد")
                for ev_ in evs[:10]:
                    try:
                        import time as _t
                        ts = supervisor_card.riyadh_dt(ev_.get("created_at"))
                        lines.append(
                            f"• {ev_.get('action')} — {ev_.get('actor')} · {ts}")
                    except Exception:
                        continue
                _gus().inc("supervisor_cb_ok")
                await event.answer("\n".join(lines)[:400], alert=True)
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
                await self._sv_edit_rows(event, _rows(task))
                await event.answer(f"🚫 تم حظر المرسل ID {sid} نهائياً", alert=True)
                await self._sync_admin_copies(event, db, task, exclude_chat=int(dest))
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

            # ── تشخيص التسليم (من الإيصالات القائمة) ──
            if action == supervisor_card.ACT_DIAG:
                diag = await db.get_alert_diag(str(task.get("msg_hash") or "")) or {}
                lines = ["🔍 تشخيص التسليم:"]
                lines.append(f"الحالة: {diag.get('delivery_state') or '—'} · "
                             f"النقل: {diag.get('transport') or '—'}")
                atts = diag.get("attempts") or []
                lines.append(f"محاولات مسجّلة: {len(atts)}")
                for a_ in atts[:3]:
                    lines.append(
                        f"• #{a_.get('attempt_no')} {a_.get('status') or '—'} "
                        f"({a_.get('transport') or '—'})"
                        + (f" [{a_.get('error_class')}]" if a_.get("error_class") else ""))
                _gus().inc("supervisor_cb_ok")
                await event.answer("\n".join(lines)[:400], alert=True)
                return

            # ── إعادة تحليل (classifier — قراءة فقط) ──
            if action == supervisor_card.ACT_REANALYZE:
                text_ = str(ctx.get("body_text") or "").strip()
                lines = ["🔄 إعادة التحليل:"]
                if text_:
                    try:
                        from classifier import classify_text as _ct
                        r = _ct(text_)
                        lines.append(f"المادة: {r.get('subject') or '—'} · "
                                     f"النوع: {r.get('type') or '—'}")
                    except Exception as e:
                        lines.append(f"تعذر التحليل: {type(e).__name__}")
                else:
                    lines.append("لا نص محفوظ لهذا الطلب")
                await db.record_supervisor_event(
                    tid, "reanalyze", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                await event.answer("\n".join(lines)[:200], alert=True)
                return

            # ── قائمة بيضاء (سجل قرارات المشرفين) ──
            if action == supervisor_card.ACT_WHITELIST:
                try:
                    sid = int(task.get("sender_id") or 0)
                except Exception:
                    sid = 0
                if sid <= 0:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("لا يوجد مرسل قابل للإضافة", alert=True)
                    return
                import json as _json
                raw = await db.get_app_setting("whitelist_senders") or "[]"
                try:
                    wl = [int(x) for x in _json.loads(raw)]
                except Exception:
                    wl = []
                if sid not in wl:
                    wl.append(sid)
                    await db.set_app_setting(
                        "whitelist_senders", _json.dumps(wl[:500]))
                await db.record_supervisor_event(
                    tid, "whitelist", actor=actor, actor_id=actor_id,
                    detail=f"sender={sid}")
                _gus().inc("supervisor_cb_ok")
                await event.answer(
                    f"✅ أُضيف المرسل {sid} للقائمة البيضاء (السجل)", alert=True)
                return

            # ── إيجابي خاطئ — يغذي negative_memory ──
            if action == supervisor_card.ACT_FP:
                from negative_memory import mark_false_positive as _mfp
                ok_fp = _mfp(str(task.get("msg_hash") or ""))
                await db.record_supervisor_event(
                    tid, "false_positive", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                await event.answer(
                    "❌ وُسم الطلب إيجابياً خاطئاً (أُغذي negative_memory)"
                    if ok_fp else "الطلب بلا معرف قابل للوسم", alert=True)
                return

            # ── كتم كلمة (أول كلمة مطابقة لهذا الطلب) ──
            if action == supervisor_card.ACT_MUTE:
                from negative_memory import mute_word as _mw
                kw = ""
                try:
                    kws = ctx.get("keywords")
                    if isinstance(kws, (list, tuple)) and kws:
                        kw = str(kws[0])
                    else:
                        kw = str(ctx.get("keyword") or "")
                except Exception:
                    kw = ""
                ok_mw = _mw(kw) if kw else False
                await db.record_supervisor_event(
                    tid, "mute_word", actor=actor, actor_id=actor_id,
                    detail=kw[:60])
                _gus().inc("supervisor_cb_ok")
                await event.answer(
                    f"🔇 تم كتم الكلمة «{kw[:24]}» (أُغذي negative_memory)"
                    if ok_mw else "لا كلمة مطابقة قابلة للكتم في هذا الطلب",
                    alert=True)
                return

            # ── تأجيل ──
            if action == supervisor_card.ACT_DEFER:
                ok_set = await db.set_supervisor_task(
                    tid, state=supervisor_card.STATE_DEFERRED)
                if not ok_set:
                    _gus().inc("supervisor_cb_errors")
                    await event.answer("تعذر التأجيل", alert=True)
                    return
                await db.record_supervisor_event(
                    tid, "defer", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                fresh = await db.get_supervisor_task(tid) or task
                await event.edit(buttons=self._convert_markup(_rows(fresh)))
                await event.answer("⏸ تم تأجيل الطلب", alert=True)
                await self._sync_admin_copies(
                    event, db, fresh, exclude_chat=int(dest))
                return

            # ── تصعيد لبقية المشرفين ──
            if action == supervisor_card.ACT_ESCALATE:
                sent_n = 0
                abot = getattr(self, "admin_bot_ref", None)
                if abot is not None and getattr(abot, "enabled", False):
                    code = str(ctx.get("code")
                               or supervisor_card.request_code(tid))
                    for aid in ids:
                        if int(aid) == int(getattr(event, "sender_id", 0) or 0):
                            continue
                        try:
                            ok_e, _, _ = await abot.send_plain(
                                f"🚨 تصعيد: طلب #{code} يحتاج انتباهك — "
                                "راجع بطاقة الطلب.", aid)
                            if ok_e:
                                sent_n += 1
                        except Exception:
                            continue
                await db.record_supervisor_event(
                    tid, "escalate", actor=actor, actor_id=actor_id,
                    detail=f"notified={sent_n}")
                _gus().inc("supervisor_cb_ok")
                await event.answer(
                    f"🚨 تم التصعيد — أُبلغ {sent_n} مشرفاً" if sent_n
                    else "🚨 سُجل التصعيد — لا بوت إدارة متاح لإشعار الآخرين",
                    alert=True)
                return

            # ── تصدير JSON بلا بيانات حساسة ──
            if action == supervisor_card.ACT_EXPORT:
                import json as _json
                code = str(ctx.get("code") or supervisor_card.request_code(tid))
                payload_out = {
                    "code": code,
                    "state": str(ctx.get("state") or ""),
                    "quality": str(ctx.get("quality") or ""),
                    "label": supervisor_card.LABEL_AR.get(
                        str(ctx.get("label") or ""), ""),
                    "category": str(ctx.get("category") or ""),
                    "intent": str(ctx.get("intent") or ""),
                    "confidence": ctx.get("confidence"),
                    "reputation": ctx.get("reputation"),
                    "total_requests": ctx.get("total_requests"),
                    "blocked_count": ctx.get("blocked_count"),
                    "repeated": ctx.get("repeated"),
                    "source_title": str(ctx.get("source_title") or ""),
                    "account_name": str(ctx.get("account_name") or ""),
                    "note": str(ctx.get("note") or ""),
                    "claimed_by": str(ctx.get("claimed_by") or ""),
                    "claim_time": supervisor_card.riyadh_dt(
                        ctx.get("claimed_at_ts")),
                }
                await event.respond(
                    "📤 تصدير الطلب (بلا بيانات حساسة):\n"
                    + _json.dumps(payload_out, ensure_ascii=False, indent=1))
                await db.record_supervisor_event(
                    tid, "export", actor=actor, actor_id=actor_id)
                _gus().inc("supervisor_cb_ok")
                await event.answer()
                return

            # ── ردود جاهزة (بتأكيد قبل الإرسال) ──
            if action == supervisor_card.ACT_CANNED_GO:
                import time as _t
                try:
                    idx = int(key or 0)
                except Exception:
                    idx = -1
                if not (0 <= idx < len(supervisor_card.CANNED_REPLIES)):
                    _gus().inc("supervisor_cb_denied")
                    await event.answer("خيار غير معروف", alert=True)
                    return
                chat_key = int(getattr(event, "chat_id", 0) or 0)
                pend = self._canned_pending.get(chat_key)
                if (not pend or pend.get("task_id") != tid
                        or pend.get("idx") != idx
                        or _t.time() - float(pend.get("at") or 0) > 120):
                    # الضغطة الأولى = طلب تأكيد (مواصفة: بتأكيد قبل الإرسال)
                    self._canned_pending[chat_key] = {
                        "task_id": tid, "idx": idx, "at": _t.time()}
                    _gus().inc("supervisor_cb_ok")
                    await event.answer(
                        "⚠️ اضغط الزر نفسه مرة أخرى لتأكيد إرسال الرد الجاهز",
                        alert=True)
                    return
                self._canned_pending.pop(chat_key, None)
                text_r = supervisor_card.CANNED_REPLIES[idx]
                try:
                    sid = int(task.get("sender_id") or 0)
                except Exception:
                    sid = 0
                abot = getattr(self, "admin_bot_ref", None)
                if sid <= 0 or abot is None or not getattr(abot, "enabled", False):
                    _gus().inc("supervisor_cb_errors")
                    await event.answer(
                        "الإرسال عبر البوت غير متاح حالياً", alert=True)
                    return
                ok_s, _, reason_s = await abot.send_plain(text_r, sid)
                await db.record_supervisor_event(
                    tid, "canned_reply", actor=actor, actor_id=actor_id,
                    detail=f"idx={idx} ok={ok_s}")
                _gus().inc("supervisor_cb_ok")
                if ok_s:
                    await event.answer("📨 أُرسل الرد الجاهز للمرسل", alert=True)
                else:
                    # مواصفة: فشل 403 — لم يبدأ المرسل البوت — يُسجل بصدق
                    await event.answer(
                        f"تعذر الإرسال للمرسل ({'لم يبدأ البوت — 403' if '403' in str(reason_s) else 'خطأ'})",
                        alert=True)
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
