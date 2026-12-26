#!/usr/bin/env python3
"""
bot_commands.py – v18.5.0 نظام أوامر البوت الكامل (50 أمراً — دمج وتفعيل أساسي).

الطلب الحرفي للمالك (2026-12-17):
  «هذا البوت الان @alzariqi711r_bot … وهذه قائمة الأوامر …
   اريد منك دمج وتفعيل الأوامر وتفعيلها في البوت بشكل صحيح وأساسي»

القائمة كانت مسجلة على البوت (BotFather) كملصقات فقط — الضغط عليها لا
يفعل شيئاً لأن لا معالجات. هذه الوحدة هي التنفيذ الحقيقي:

التصميم (لا اختراع فوق البنية القائمة):
  * سجل واحد COMMANDS — نفس أوامر المالك وترتيبها وأوصافها حرفياً؛
    بنيته تُغذّي setMyCommands (قائمة تيليجرام) و/dhelp معاً من مصدر واحد
    (لا انزياح بين القائمة والدليل أبداً).
  * CommandContext — حاوية مراجع حية (db/bot/alert_bot/alert_ui/…) تُبنى
    في main.initialize. كل معالج يقرأ من الأنظمة الفرعية الفعلية: DB
    (EnhancedDatabase)، المراقبين، الفلتر، مكافحة الإزعاج، الـdedup،
    سجل التدقيق، ميزات الميزات، الحسابات المفوَّضة الديناميكية (app_settings).
  * الحوكمة (قرار المالك v18.4.2 الممتد للأوامر): المالك 8131176720 +
    ADMIN_USER_IDS فوريان؛ المشرف المفوَّض ديناميكياً عبر /addadmin يُقرأ
    من app_settings؛ أي عضو فعلي في قناة المشرفين مصرح (فحص عضوية عبر
    العميل الحي مع كاش TTL) — فشل الفحص = رفض صادق (فشل-مغلق).
    أوامر عامة فقط (start/help/about/version/report) تتجاوز الحوكمة.
  * كل معالج فشل-آمن: يستوعب استثناءاته ويعيد رسالة صادقة — لا صمت ولا
    انهيار، ومسار الأعضاء غير مسّ إطلاقاً (قراءة عرضية + عمليات صريحة).
  * عمليات الكتابة (حظر/حذف/إعادة إرسال/إيقاف…) تسجّل audit_logs
    وnotifications — نفس عقد بقية المشروع.
"""

from __future__ import annotations

import contextvars
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from loguru import logger

# ═══════════════════════════════════════════════════════════════════════════
# سجل الأوامر — المصدر الوحيد للقائمة والدليل (نفس أوامر المالك حرفياً)
# ═══════════════════════════════════════════════════════════════════════════

# (الأمر، الوصف) — الوصف ≤ 256 حرفاً (حد تيليجرام)، الأمر ≤ 32 حرفاً صغيراً.
COMMANDS: Tuple[Tuple[str, str], ...] = (
    ("start", "تشغيل البوت"),
    ("help", "عرض دليل الاستخدام"),
    ("panel", "لوحة التحكم الرئيسية"),
    ("status", "حالة النظام والتشغيل"),
    ("health", "فحص صحة النظام"),
    ("stats", "الإحصائيات العامة"),
    ("logs", "سجل العمليات والأحداث"),
    ("alerts", "إدارة التنبيهات"),
    ("recent", "عرض أحدث التنبيهات"),
    ("search", "البحث عن تنبيه"),
    ("alertinfo", "تفاصيل تنبيه محدد"),
    ("resend", "إعادة إرسال تنبيه"),
    ("deletealert", "حذف تنبيه"),
    ("testalert", "إرسال تنبيه تجريبي"),
    ("channels", "إدارة القنوات"),
    ("addchannel", "إضافة قناة تنبيهات"),
    ("removechannel", "حذف قناة"),
    ("listchannels", "عرض القنوات المرتبطة"),
    ("channelinfo", "معلومات القناة"),
    ("testchannel", "اختبار إرسال القناة"),
    ("users", "إدارة الأعضاء"),
    ("adduser", "إضافة عضو"),
    ("removeuser", "حذف عضو"),
    ("listusers", "عرض قائمة الأعضاء"),
    ("userinfo", "معلومات عضو"),
    ("blockuser", "حظر عضو"),
    ("unblockuser", "إلغاء حظر عضو"),
    ("admins", "إدارة المشرفين"),
    ("addadmin", "إضافة مشرف"),
    ("removeadmin", "إزالة مشرف"),
    ("listadmins", "عرض المشرفين"),
    ("admininfo", "معلومات المشرف"),
    ("filter", "إعدادات فلترة الرسائل"),
    ("setfilter", "تعديل شروط الفلترة"),
    ("filterstatus", "حالة الفلترة"),
    ("blockedwords", "إدارة الكلمات المحظورة"),
    ("whitelist", "إدارة القائمة البيضاء"),
    ("blacklist", "إدارة القائمة السوداء"),
    ("duplicates", "إدارة الرسائل المكررة"),
    ("antispam", "إعدادات مكافحة الإزعاج"),
    ("senderinfo", "معلومات المرسل"),
    ("report", "الإبلاغ عن مشكلة"),
    ("settings", "إعدادات البوت"),
    ("notifications", "إعدادات الإشعارات"),
    ("templates", "قوالب التنبيهات"),
    ("backup", "النسخ الاحتياطي"),
    ("maintenance", "وضع الصيانة"),
    ("restart", "إعادة تشغيل النظام"),
    ("about", "معلومات البوت"),
    ("version", "إصدار النظام"),
)

# تجميع دليل الاستخدام — نفس الترتيب أعلاه.
COMMAND_SECTIONS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("🚀 البدء", ("start", "help", "panel")),
    ("📊 النظام", ("status", "health", "stats", "logs")),
    ("🚨 التنبيهات", ("alerts", "recent", "search", "alertinfo",
                     "resend", "deletealert", "testalert")),
    ("📡 القنوات", ("channels", "addchannel", "removechannel", "listchannels",
                    "channelinfo", "testchannel")),
    ("👥 الأعضاء", ("users", "adduser", "removeuser", "listusers", "userinfo",
                    "blockuser", "unblockuser")),
    ("🛡 المشرفون", ("admins", "addadmin", "removeadmin", "listadmins",
                     "admininfo")),
    ("🔍 الفلترة", ("filter", "setfilter", "filterstatus", "blockedwords",
                    "whitelist", "blacklist")),
    ("🧹 التشغيل", ("duplicates", "antispam", "senderinfo", "report")),
    ("⚙️ الإعدادات", ("settings", "notifications", "templates", "backup",
                      "maintenance", "restart")),
    ("ℹ️ معلومات", ("about", "version")),
)

# أوامر عامة لا تحتاج حوكمة (أي شخص في خاص البوت).
PUBLIC_COMMANDS = frozenset({"start", "help", "about", "version", "report"})

# v19.0.0 (R4): أوامر المستوى الأعلى — المالك ومشرفو البيئة (ADMIN_USER_IDS) حصراً.
# قبلها كان أي عضو في قناة المشرفين قادراً على /addadmin لنفسه أو لغيره، ويبقى
# التفويض في DB حتى بعد مغادرته القناة (تصعيد صلاحيات دائم).
OWNER_TIER_COMMANDS = frozenset({"addadmin", "removeadmin", "restart", "backup"})

try:  # v19.1.0 (R14): مصدر واحد في config
    from config import OWNER_USER_ID
except Exception:  # pragma: no cover - config غير متاح
    OWNER_USER_ID = 8131176720
_EXTRA_ADMINS_KEY = "bot_extra_admin_ids"
_CURRENT_SENDER: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "br7_cmd_sender", default=None)
_MAINTENANCE_KEY = "bot_maintenance_mode"
_MEMBERSHIP_TTL = 300.0  # ثوان — كاش عضوية قناة المشرفين للأوامر

_RIYADH = timezone(timedelta(hours=3))
_MISSING = "—"

# @botsuffix اختياري في المجموعات: /help@alzariqi711r_bot — لا يدخل الأمر.
_CMD_RE = re.compile(
    r"^/([A-Za-z0-9_]{1,32})(?:@[A-Za-z0-9_]{1,64})?(?:\s+([\s\S]*))?$"
)


def esc(value: Any) -> str:
    """تهريب HTML لقيمة نصية (نفس عقد البطاقات — parse_mode=HTML)."""
    try:
        s = str(value if value is not None else "")
    except Exception:
        s = ""
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;"))


def riyadh_dt(ts: Any) -> str:
    """طابع زمني بتوقيت الرياض «2026-12-16 14:03» — غياب → «—»."""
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


def ago(ts: Any) -> str:
    """«قبل 12ث / 3د / ساعتين / 5 أيام» — نفس أسلوب بطاقة المشرفين."""
    try:
        v = float(ts or 0)
    except Exception:
        return _MISSING
    if v <= 0:
        return _MISSING
    s = max(0, int(time.time() - v))
    if s < 60:
        return f"قبل {s}ث"
    m = s // 60
    if m < 60:
        return f"قبل {m}د"
    h = s // 3600
    if h < 24:
        return f"قبل {h}س"
    return f"قبل {s // 86400}ي"


def commands_for_menu() -> List[Dict[str, str]]:
    """قائمة setMyCommands من السجل — حقلّ BotCommand ({command, description})."""
    return [{"command": c, "description": d} for c, d in COMMANDS]


def parse_command(text: Any) -> Optional[Tuple[str, str]]:
    """تحليل سطر أمر «/cmd args» — None لغير الأمر. يتسامح مع @username
    الملاحق في المجموعات (/help@alzariqi711r_bot)."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw.startswith("/"):
        return None
    m = _CMD_RE.match(raw)
    if not m:
        return None
    cmd = m.group(1).lower()  # /HELP → help
    args = (m.group(2) or "").strip()
    return cmd, args


def arg_token(args: str, idx: int = 0) -> str:
    """أول كلمة من الوسائط — «» عند غيابها."""
    try:
        parts = str(args or "").split()
        return parts[idx] if idx < len(parts) else ""
    except Exception:
        return ""


def arg_rest(args: str, idx: int = 0) -> str:
    """بقية الوسائط بعد الكلمة رقم idx (نص حر للملاحظات/الإبلاغ)."""
    try:
        parts = str(args or "").split(None, idx + 1)
        return parts[idx + 1] if idx + 1 < len(parts) else ""
    except Exception:
        return ""


# ═══════════════════════════════════════════════════════════════════════════
# الحوكمة — نفس قرار المالك v18.4.2 ممتداً من الأزرار إلى الأوامر
# ═══════════════════════════════════════════════════════════════════════════

class CommandAuth:
    """حوكمة الأوامر: المالك/القائمة فوريان، المفوَّضون ديناميكياً من DB،
    أعضاء قناة المشرفين عبر فحص عضوية حي بكاش TTL — فشل-مغلق."""

    def __init__(self) -> None:
        self._membership_cache: Dict[int, Tuple[float, bool]] = {}

    def invalidate_membership(self) -> None:
        self._membership_cache.clear()

    def admin_ids(self) -> Tuple[int, ...]:
        """قائمة المشرفين من CFG (المالك مضاف دائماً في config)."""
        try:
            from config import CFG
            ids = tuple(int(a) for a in (getattr(CFG, "ADMIN_USER_IDS", ()) or ()))
            return tuple(a for a in ids if a > 0)
        except Exception:
            return (OWNER_USER_ID,)

    def is_instant_admin(self, sender_id: Any) -> bool:
        try:
            sid = int(sender_id or 0)
        except Exception:
            return False
        return sid in self.admin_ids()

    async def extra_admins(self, db: Any) -> Tuple[int, ...]:
        """المشرفون المفوَّضون ديناميكياً (/addadmin) — من app_settings."""
        if db is None:
            return ()
        try:
            raw = await db.get_app_setting(_EXTRA_ADMINS_KEY)
            if not raw:
                return ()
            data = json.loads(raw)
            if isinstance(data, list):
                return tuple(int(a) for a in data if int(a) > 0)
        except Exception as e:
            logger.debug(f"extra_admins read skipped: {type(e).__name__}")
        return ()

    async def is_channel_member(self, client: Any, sender_id: Any) -> bool:
        """عضوية فعلية في قناة المشرفين — كاش TTL، فشل = رفض (فشل-مغلق).

        client قد يكون AlertBotClient (غلاف) أو TelegramClient مباشرة —
        العميل الخام المستخرج من الغلاف هو من يستدعى دائماً.
        """
        try:
            from config import CFG
            dest = int(getattr(CFG, "SUPERVISORS_CHANNEL_ID", 0) or 0)
        except Exception:
            dest = 0
        if dest >= 0 or client is None:
            return False
        try:
            sid = int(sender_id or 0)
        except Exception:
            return False
        if sid <= 0:
            return False
        now = time.monotonic()
        cached = self._membership_cache.get(sid)
        if cached is not None and now < cached[0]:
            return cached[1]
        ok = False
        try:
            raw_client = getattr(client, "client", None) or client
            perm = await raw_client.get_permissions(dest, sid)
            ok = bool(perm is not None
                      and not getattr(perm, "has_left", True)
                      and not getattr(perm, "is_banned", False))
        except Exception as e:
            logger.debug(
                f"cmd membership check failed: {type(e).__name__} — deny")
            ok = False
        self._membership_cache[sid] = (now + _MEMBERSHIP_TTL, ok)
        return ok

    async def is_authorized(
        self, sender_id: Any, db: Any = None, client: Any = None,
    ) -> bool:
        """قرار الحوكمة الكامل — المالك/القائمة/المفوَّضون/عضوية القناة."""
        if self.is_instant_admin(sender_id):
            return True
        if await self.extra_admins(db):
            try:
                if int(sender_id or 0) in await self.extra_admins(db):
                    return True
            except Exception:
                pass
        return await self.is_channel_member(client, sender_id)

    async def authorize_with_reason(
        self, sender_id: Any, db: Any = None, client: Any = None,
    ) -> Tuple[bool, str]:
        """مثل is_authorized لكنه يشرح السبب (للاختبارات والرسائل)."""
        if self.is_instant_admin(sender_id):
            return True, "admin_list"
        ext = await self.extra_admins(db)
        try:
            if ext and int(sender_id or 0) in ext:
                return True, "dynamic_admin"
        except Exception:
            pass
        if await self.is_channel_member(client, sender_id):
            return True, "channel_member"
        return False, "not_authorized"


# ═══════════════════════════════════════════════════════════════════════════
# سياق الأوامر — المراجع الحية تُبنى في main.initialize
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class CommandContext:
    """المراجع الحية للمعالجات — كلها Optional فشل-آمن."""
    db: Any = None                      # EnhancedDatabase
    bot: Any = None                     # EnhancedTelegramBot (monitors/health/…)
    alert_bot: Any = None               # AlertBot (Bot API)
    alert_ui: Any = None                # AlertBotClient (عميل البوت الحي)
    admin_bot: Any = None               # بوت الإدارة (قناة المشرفين)
    auth: CommandAuth = field(default_factory=CommandAuth)
    started_at: float = field(default_factory=time.monotonic)
    ops: Dict[str, Callable[..., Awaitable[Any]]] = field(default_factory=dict)
    # ops: نقاط تمديد اختيارية يوفرها main (مثال: "send_test_alert",
    # "run_backup", "request_restart") — غيابها يرجع رسالة صادقة.

    @property
    def uptime_seconds(self) -> int:
        return int(time.monotonic() - self.started_at)


def _cfg(name: str, default: Any = None) -> Any:
    try:
        from config import CFG
        return getattr(CFG, name, default)
    except Exception:
        return default


def _bot_version() -> str:
    return str(_cfg("BOT_VERSION", "20.2.0"))  # v20.2.0: مواءمة الاحتياطي


def _monitors(ctx: CommandContext) -> List[Any]:
    try:
        return list(getattr(ctx.bot, "monitors", None) or [])
    except Exception:
        return []


def _audit(ctx: CommandContext, action: str, detail: str = "",
           object_type: str = "command", object_id: str = "",
           actor: str = "bot_commands", severity: str = "info") -> Awaitable[None]:
    """تدقيق عملية كتابة — يعيد كوروتين يُنتظر من المعالج (فشل-آمن).

    record_audit(actor, action, object_type, object_id, old_value,
    new_value, …) — التفاصيل تُكتب في new_value (لا حقل detail في المخطط).
    """

    async def _run() -> None:
        db = ctx.db
        if db is None:
            return
        try:
            await db.record_audit(actor, action, object_type=object_type,
                                  object_id=object_id,
                                  new_value=str(detail)[:500],
                                  source="bot_commands")
        except Exception as e:
            logger.debug(f"cmd audit skipped: {type(e).__name__}: {e}")

    return _run()


def _notify(ctx: CommandContext, title: str, body: str = "",
            ntype: str = "command", severity: str = "info") -> Awaitable[None]:
    """إشعار مركزي — يعيد كوروتين يُنتظر من المعالج (فشل-آمن)."""

    async def _run() -> None:
        db = ctx.db
        if db is None:
            return
        try:
            await db.record_notification(ntype=ntype, title=title, body=body,
                                         severity=severity)
        except Exception:
            try:
                await db.record_notification(ntype=ntype, title=title,
                                             body=body)
            except Exception:
                pass

    return _run()


# ═══════════════════════════════════════════════════════════════════════════
# المعالجات — كل واحدة تقرأ من الأنظمة الحقيقية
# ═══════════════════════════════════════════════════════════════════════════

def build_welcome(version: str = "") -> str:
    """نص الترحيب الموحد — أمر /start وغير المصرح له في _handle_bot_start
    يشاركان نفس الرسالة (مصدر واحد)."""
    return (
        "👋 <b>أهلاً بك في بوت الإدارة والتنبيهات</b>\n"
        f"🤖 <b>Telegram_BR7</b> — الإصدار {esc(version or _bot_version())}\n\n"
        "هذا البوت يراقب قنوات الطلبات، يفلتر الرسائل، ويرسل بطاقات "
        "تنبيه منظمة إلى قناة الأعضاء وقناة المشرفين مع أزرار عمل "
        "حقيقية (استلام، مراسلة، تصنيف، ملاحظة).\n\n"
        "📌 <b>الأوامر:</b>\n"
        "• <code>/help</code> — دليل الاستخدام الكامل\n"
        "• <code>/panel</code> — لوحة التحكم المختصرة\n"
        "• <code>/status</code> — حالة الحسابات والتشغيل\n\n"
        "🔒 أوامر الإدارة متاحة للمالك والمشرفين المصرح لهم وأعضاء "
        "قناة المشرفين فقط."
    )


class CommandRouter:
    """مفوّض الأوامر — جدول واحد، معالجات فشل-آمنة، HTML ثابت."""

    def __init__(self, ctx: CommandContext) -> None:
        self.ctx = ctx
        self._table: Dict[str, Callable[[str], Awaitable[str]]] = {
            "start": self.cmd_start,
            "help": self.cmd_help,
            "panel": self.cmd_panel,
            "status": self.cmd_status,
            "health": self.cmd_health,
            "stats": self.cmd_stats,
            "logs": self.cmd_logs,
            "alerts": self.cmd_alerts,
            "recent": self.cmd_recent,
            "search": self.cmd_search,
            "alertinfo": self.cmd_alertinfo,
            "resend": self.cmd_resend,
            "deletealert": self.cmd_deletealert,
            "testalert": self.cmd_testalert,
            "channels": self.cmd_channels,
            "addchannel": self.cmd_addchannel,
            "removechannel": self.cmd_removechannel,
            "listchannels": self.cmd_listchannels,
            "channelinfo": self.cmd_channelinfo,
            "testchannel": self.cmd_testchannel,
            "users": self.cmd_users,
            "adduser": self.cmd_adduser,
            "removeuser": self.cmd_removeuser,
            "listusers": self.cmd_listusers,
            "userinfo": self.cmd_userinfo,
            "blockuser": self.cmd_blockuser,
            "unblockuser": self.cmd_unblockuser,
            "admins": self.cmd_admins,
            "addadmin": self.cmd_addadmin,
            "removeadmin": self.cmd_removeadmin,
            "listadmins": self.cmd_listadmins,
            "admininfo": self.cmd_admininfo,
            "filter": self.cmd_filter,
            "setfilter": self.cmd_setfilter,
            "filterstatus": self.cmd_filterstatus,
            "blockedwords": self.cmd_blockedwords,
            "whitelist": self.cmd_whitelist,
            "blacklist": self.cmd_blacklist,
            "duplicates": self.cmd_duplicates,
            "antispam": self.cmd_antispam,
            "senderinfo": self.cmd_senderinfo,
            "report": self.cmd_report,
            "settings": self.cmd_settings,
            "notifications": self.cmd_notifications,
            "templates": self.cmd_templates,
            "backup": self.cmd_backup,
            "maintenance": self.cmd_maintenance,
            "restart": self.cmd_restart,
            "about": self.cmd_about,
            "version": self.cmd_version,
        }

    # ── البنية ──
    @property
    def known_commands(self) -> Tuple[str, ...]:
        return tuple(self._table.keys())

    def has(self, cmd: str) -> bool:
        return cmd in self._table

    async def dispatch(self, text: Any) -> str:
        """خط الأنابيب الكامل: تحليل → توجيه → رد HTML فشل-آمن."""
        parsed = parse_command(text)
        if parsed is None:
            return ("أرسل أمراً بصيغة <code>/الأمر</code> — "
                    "<code>/help</code> لعرض الدليل الكامل.")
        cmd, args = parsed
        if not self.has(cmd):
            return (f"❌ أمر غير معروف <code>/{esc(cmd)}</code>\n"
                    "استخدم <code>/help</code> لعرض الأوامر المتاحة.")
        handler = self._table[cmd]
        try:
            reply = await handler(args)
            return reply if isinstance(reply, str) and reply.strip() else "…"
        except Exception as e:
            logger.warning(f"command /{cmd} handler error: "
                           f"{type(e).__name__}: {str(e)[:160]}")
            return (f"⚠️ حدث خطأ أثناء تنفيذ <code>/{esc(cmd)}</code> — "
                    f"({esc(type(e).__name__)})\nحاول مجدداً أو استخدم "
                    "<code>/health</code> للفحص.")

    # ── 1) البدء ──
    async def cmd_start(self, args: str) -> str:
        return build_welcome(_bot_version())

    async def cmd_help(self, args: str) -> str:
        desc = {c: d for c, d in COMMANDS}
        lines = ["📚 <b>دليل استخدام البوت — كل الأوامر</b>\n"]
        for title, cmds in COMMAND_SECTIONS:
            lines.append(f"<b>{title}</b>")
            for c in cmds:
                lines.append(f"  <code>/{c}</code> — {esc(desc.get(c, ''))}")
            lines.append("")
        lines.append("💡 الأوامر تعمل في خاص البوت وفي قناة المشرفين.")
        return "\n".join(lines)

    async def cmd_panel(self, args: str) -> str:
        ctx, db = self.ctx, self.ctx.db
        lines = ["🎛 <b>لوحة التحكم الرئيسية</b>\n"]
        # الحسابات
        mons = _monitors(ctx)
        conn = sum(1 for m in mons if getattr(m, "is_connected", False))
        lines.append(f"📱 الحسابات: <b>{conn}/{len(mons)}</b> متصلة")
        # الطابور + قاعدة البيانات
        if db is not None:
            try:
                q = await db.queue_size()
                lines.append(f"🗂 الطابور: <b>{q}</b> | "
                             f"قاعدة البيانات: {'✅' if db.db_healthy else '⚠️'}")
            except Exception:
                lines.append("🗂 الطابور: —")
        # التنبيهات آخر ساعة
        try:
            st = await db.get_stats()
            lines.append(f"🚨 تنبيهات آخر ساعة: <b>{st.get('alerts_last_hour', 0)}</b>"
                         f" | إجمالي: <b>{st.get('alerts_sent', 0):,}</b>")
        except Exception:
            pass
        # الصيانة
        maint = "🔧 مفعّل" if await get_maintenance_mode(db) else "✅ لا"
        lines.append(f"🔧 وضع الصيانة: {maint}")
        # ⚡ الأداء (v18.7.0) — لقطة التقاط ← تنبيه (فشل-آمن)
        try:
            from monitors import alert_latency as _al
            _tot = (_al.snapshot().get("total_lag_ms") or {})
            if _tot:
                lines.append(
                    f"⚡ الأداء: وسيط {int(_tot.get('p50') or 0)}ms · "
                    f"p90 {int(_tot.get('p90') or 0)}ms (التقاط ← تنبيه)"
                )
        except Exception:
            pass
        # 🎛 رابط لوحة التحكم (v18.7.0) — من RENDER_EXTERNAL_URL حصراً
        try:
            from config import CFG as _cfg
            _base = str(getattr(_cfg, "RENDER_EXTERNAL_URL", "") or "").strip().rstrip("/")
        except Exception:
            _base = ""
        if _base.startswith("https://") and " " not in _base:
            lines.append(
                f"\n🎛 لوحة التحكم: <a href=\"{esc(_base)}/admin\">فتح اللوحة (/admin)</a>"
            )
        else:
            lines.append("\n🎛 لوحة التحكم: — (RENDER_EXTERNAL_URL غير مضبوط)")
        # توجيه
        lines.append(
            "\n<b>اختصارات:</b> <code>/status</code> · <code>/health</code> · "
            "<code>/stats</code> · <code>/recent</code> · <code>/alerts</code>"
        )
        return "\n".join(lines)

    # ── 2) النظام ──
    async def cmd_status(self, args: str) -> str:
        ctx = self.ctx
        mons = _monitors(ctx)
        if not mons:
            return "📱 لا مراقبين مسجلين — راجع متغيرات الجلسات في البيئة."
        conn = sum(1 for m in mons if getattr(m, "is_connected", False))
        lines = [f"📱 <b>حالة الحسابات ({conn}/{len(mons)})</b>\n"]
        for m in mons:
            icon = "✅" if getattr(m, "is_connected", False) else "❌"
            acc = getattr(m, "account", {}) or {}
            name = esc(acc.get("name") or m.__class__.__name__)
            lines.append(f"{icon} <b>{name}</b> — "
                         f"تنبيهات: {getattr(m, 'alerts_sent', 0)} | "
                         f"أخطاء: {getattr(m, 'errors', 0)}")
        return "\n".join(lines)

    async def cmd_health(self, args: str) -> str:
        bot = self.ctx.bot
        lines = ["🏥 <b>فحص صحة النظام</b>\n"]
        if bot is not None and getattr(bot, "health", None) is not None:
            try:
                health = await bot.health.check()
                status = "✅ صحي" if health.is_healthy else "⚠️ غير صحي"
                lines.append(f"الحالة العامة: <b>{status}</b>\n")
                for check, value in (health.checks or {}).items():
                    lines.append(f"• {esc(check)}: {esc(value)}")
            except Exception as e:
                lines.append(f"⚠️ فحص الصحة فشل: {esc(type(e).__name__)}")
        else:
            lines.append("⚠️ فاحص الصحة غير متاح في هذا السياق.")
        db = self.ctx.db
        if db is not None:
            lines.append(f"• db_healthy: {'true' if db.db_healthy else 'false'}")
        return "\n".join(lines)

    async def cmd_stats(self, args: str) -> str:
        ctx = self.ctx
        db = ctx.db
        lines = ["📊 <b>الإحصائيات العامة</b>\n"]
        if db is None:
            return lines[0] + "\n⚠️ قاعدة البيانات غير متاحة."
        try:
            st = await db.get_stats()
        except Exception as e:
            return lines[0] + f"\n⚠️ فشل قراءة الإحصائيات: {esc(type(e).__name__)}"
        up = int(st.get("uptime", 0))
        h, rem = divmod(up, 3600)
        lines.append(f"⏱ التشغيل: {h}س {rem // 60}د")
        lines.append(f"📨 الرسائل: {st.get('total_messages', 0):,}")
        lines.append(f"🚨 التنبيهات: {st.get('alerts_sent', 0):,} "
                     f"(آخر ساعة: {st.get('alerts_last_hour', 0)})")
        lines.append(f"👥 مرسِلون فريدون: {st.get('unique_senders', 0):,}")
        lines.append(f"📡 محادثات فريدة: {st.get('unique_chats', 0):,}")
        lines.append(f"🚫 محظورون: {st.get('blocked_senders', 0)} مرسل، "
                     f"{st.get('blocked_chats', 0)} محادثة")
        try:
            q = await db.queue_size()
            lines.append(f"🗂 الطابور: {q} (استبعاد: {st.get('queue_evictions', 0)})")
        except Exception:
            pass
        lines.append(f"🗄 قاعدة البيانات: {'✅ سليمة' if db.db_healthy else '⚠️'}")
        # ══ ⚡ قسم الأداء (v18.7.0) — من تتبع alert_latency الفعلي ══
        try:
            from monitors import alert_latency as _al
            _snap = _al.snapshot()
            _recv = _snap.get("receive_lag_ms") or {}
            _tot = _snap.get("total_lag_ms") or {}
            if _tot:
                lines.append(f"\n⚡ <b>الأداء (التقاط ← تنبيه)</b> — {_snap.get('samples', 0)} عينة:")
                lines.append(
                    f"• وسيط: {int(_tot.get('p50') or 0)}ms · "
                    f"p90: {int(_tot.get('p90') or 0)}ms · "
                    f"p99: {int(_tot.get('p99') or 0)}ms"
                )
                if _recv:
                    lines.append(
                        f"• تأخر الاستقبال من تيليجرام: وسيط {int(_recv.get('p50') or 0)}ms · "
                        f"p90: {int(_recv.get('p90') or 0)}ms"
                    )
            _age = _snap.get("last_alert_age_s")
            if _age is not None:
                lines.append(f"• آخر تنبيه أُرسل: قبل {int(_age)}ث")
        except Exception:
            pass
        return "\n".join(lines)

    async def cmd_logs(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        rows = await db.get_audit_logs(limit=12)
        if not rows:
            return "📜 لا عمليات مسجلة بعد في سجل التدقيق."
        lines = ["📜 <b>سجل العمليات والأحداث — آخر 12</b>\n"]
        for r in rows:
            lines.append(
                f"• <code>{esc(r.get('action') or '')}</code> — "
                f"{esc((r.get('detail') or '') or (r.get('object_type') or ''))[:80]} "
                f"— {esc(r.get('actor') or '')} · {riyadh_dt(r.get('created_at') or r.get('timestamp'))}"
            )
        return "\n".join(lines)

    # ── 3) التنبيهات ──
    async def cmd_alerts(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        lines = ["🚨 <b>إدارة التنبيهات — نظرة عامة</b>\n"]
        try:
            st = await db.get_stats()
            lines.append(f"إجمالي المرسلة: <b>{st.get('alerts_sent', 0):,}</b> "
                         f"| آخر ساعة: <b>{st.get('alerts_last_hour', 0)}</b>")
            for key in sorted(st.keys()):
                if key.startswith("decision_"):
                    lines.append(f"• {esc(key.replace('decision_', ''))}: {st[key]}")
        except Exception:
            pass
        try:
            ts = await db.get_supervisor_task_stats()
            if ts:
                lines.append(f"\n🛡 مهام المشرفين: {ts.get('total', 0)} "
                             f"(جديدة: {ts.get('new', 0)} | مستلمة: {ts.get('claimed', 0)})")
        except Exception:
            pass
        lines.append("\n<b>عمليات:</b> <code>/recent</code> أحدث · "
                     "<code>/search كلمة</code> بحث · "
                     "<code>/alertinfo رقم</code> تفاصيل · "
                     "<code>/resend رقم</code> إعادة · "
                     "<code>/deletealert رقم</code> حذف · "
                     "<code>/testalert</code> تجريبي")
        return "\n".join(lines)

    async def cmd_recent(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        try:
            n = max(1, min(int(arg_token(args) or 10), 20))
        except Exception:
            n = 10
        rows = await db.list_recent_alerts(limit=n)
        if not rows:
            return "📭 لا تنبيهات محفوظة بعد."
        lines = [f"🚨 <b>أحدث التنبيهات ({len(rows)})</b>\n"]
        for r in rows:
            text = esc((r.get("alert_text") or "")[:90])
            lines.append(
                f"• <b>#{r.get('id')}</b> — {text}…\n"
                f"   {esc(r.get('sender_display') or r.get('sender_username') or r.get('sender_id'))} "
                f"· {ago(r.get('timestamp'))}"
            )
        return "\n".join(lines)

    async def cmd_search(self, args: str) -> str:
        db = self.ctx.db
        q = str(args or "").strip()
        if not q:
            return ("🔍 الاستخدام: <code>/search كلمة أو رقم مرسل</code>\n"
                    "يبحث في نص التنبيه، الكلمة المفتاحية، واسم المرسل.")
        if len(q) < 2:
            return "🔍 اكتب حرفين على الأقل للبحث."
        rows = await db.search_alerts(q, limit=10)
        if not rows:
            return f"📭 لا نتائج لـ«{esc(q)}»."
        lines = [f"🔍 <b>نتائج البحث عن «{esc(q)}» ({len(rows)})</b>\n"]
        for r in rows:
            lines.append(
                f"• <b>#{r.get('id')}</b> — {esc((r.get('alert_text') or '')[:80])}… "
                f"· {ago(r.get('timestamp'))}"
            )
        lines.append("\nℹ️ التفاصيل: <code>/alertinfo رقم</code>")
        return "\n".join(lines)

    async def cmd_alertinfo(self, args: str) -> str:
        db = self.ctx.db
        aid = _parse_int(arg_token(args))
        if aid is None:
            return "ℹ️ الاستخدام: <code>/alertinfo رقم_التنبيه</code> (مثال: <code>/alertinfo 42</code>)"
        row = await db.get_alert_by_id(aid) if db else None
        if not row:
            return f"❌ لا تنبيه بالرقم <b>#{aid}</b>."
        lines = [f"🚨 <b>تفاصيل التنبيه #{aid}</b>\n"]
        lines.append(f"📤 المرسل: <b>{esc(row.get('sender_display') or '—')}</b>"
                     + (f" (@{esc(row.get('sender_username'))})" if row.get('sender_username') else ""))
        lines.append(f"🆔 معرف المرسل: <code>{row.get('sender_id', 0)}</code>")
        lines.append(f"💬 المحادثة: <code>{row.get('chat_id', 0)}</code>"
                     + (f" (@{esc(row.get('chat_username'))})" if row.get('chat_username') else ""))
        lines.append(f"🔑 الكلمة: {esc(row.get('keyword') or '—')}")
        lines.append(f"⚖️ القرار: {esc(row.get('decision') or '—')} "
                     f"| الثقة: {row.get('confidence', 0)}")
        lines.append(f"🕓 الوقت: {riyadh_dt(row.get('timestamp'))}")
        if row.get("msg_link"):
            lines.append(f"🔗 الرسالة: {esc(row.get('msg_link'))}")
        txt = esc((row.get("alert_text") or "")[:600])
        lines.append(f"\n📝 <b>نص التنبيه:</b>\n{txt}")
        return "\n".join(lines)

    async def cmd_resend(self, args: str) -> str:
        db = self.ctx.db
        aid = _parse_int(arg_token(args))
        if aid is None:
            return "🔁 الاستخدام: <code>/resend رقم_التنبيه</code>"
        row = await db.get_alert_by_id(aid) if db else None
        if not row:
            return f"❌ لا تنبيه بالرقم <b>#{aid}</b> — لا شيء لإعادة الإرسال."
        op = self.ctx.ops.get("resend_alert")
        if op is None:
            return ("⚠️ مسار إعادة الإرسال غير متصل في هذا التشغيل — "
                    "أعد الإرسال من اللوحة أو أعد التشغيل.")
        ok, detail = await op(row)
        await _audit(self.ctx, "alert_resend", f"alert#{aid} → {detail}",
               object_type="alert", object_id=str(aid))
        if ok:
            await _notify(self.ctx, "إعادة إرسال تنبيه",
                    f"التنبيه #{aid} أعيد إرساله ({detail})", ntype="alert")
            return f"✅ أعيد إرسال التنبيه <b>#{aid}</b> — {esc(detail)}"
        return f"❌ فشلت إعادة إرسال <b>#{aid}</b> — {esc(detail)}"

    async def cmd_deletealert(self, args: str) -> str:
        db = self.ctx.db
        aid = _parse_int(arg_token(args))
        if aid is None:
            return ("🗑 الاستخدام: <code>/deletealert رقم_التنبيه</code>\n"
                    "⚠️ الحذف نهائي — يستحسن التفاصيل أولاً: <code>/alertinfo رقم</code>")
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        ok = await db.delete_alert(aid)
        await _audit(self.ctx, "alert_delete", f"alert#{aid} ok={ok}",
               object_type="alert", object_id=str(aid), severity="warning")
        if ok:
            return (f"🗑 حُذف التنبيه <b>#{aid}</b> نهائياً "
                    "(مع نسخ بطاقة المشرفين المرتبطة إن وجدت).")
        return f"❌ لم يُحذف التنبيه <b>#{aid}</b> — لا صف بهذا الرقم."

    async def cmd_testalert(self, args: str) -> str:
        op = self.ctx.ops.get("send_test_alert")
        if op is None:
            return ("⚠️ مسار التنبيه التجريبي غير متصل في هذا التشغيل — "
                    "يتطلب ALERT_BOT_TOKEN وقناة هدف مضبوطة.")
        ok, detail = await op()
        await _audit(self.ctx, "test_alert", f"ok={ok} {detail}")
        if ok:
            await _notify(self.ctx, "تنبيه تجريبي", detail, ntype="alert")
            return f"✅ أُرسل التنبيه التجريبي بنجاح — {esc(detail)}"
        return f"❌ فشل التنبيه التجريبي — {esc(detail)}"

    # ── 4) القنوات ──
    async def cmd_channels(self, args: str) -> str:
        db = self.ctx.db
        lines = ["📡 <b>إدارة القنوات</b>\n"]
        try:
            sources = await db.list_sources() if db else []
            on = sum(1 for s in sources if s.get("enabled"))
            lines.append(f"المصادر المراقبة: <b>{len(sources)}</b> "
                         f"(مفعّلة: {on})")
            tg = _cfg("TARGET_GROUP_ID", 0)
            sv = _cfg("SUPERVISORS_CHANNEL_ID", 0)
            lines.append(f"🎯 قناة التنبيهات (الأعضاء): <code>{tg or '—'}</code>")
            lines.append(f"🛡 قناة المشرفين: <code>{sv or '—'}</code>")
        except Exception:
            lines.append("⚠️ تعذر قراءة القنوات.")
        lines.append("\n<b>عمليات:</b> <code>/listchannels</code> · "
                     "<code>/addchannel معرف</code> · "
                     "<code>/removechannel معرف</code> · "
                     "<code>/channelinfo معرف</code> · "
                     "<code>/testchannel معرف</code>")
        return "\n".join(lines)

    async def cmd_addchannel(self, args: str) -> str:
        db = self.ctx.db
        token = arg_token(args)
        if not token or db is None:
            return ("➕ الاستخدام: <code>/addchannel معرف_القناة أو @اسمها</code>\n"
                    "يفضل الرقمي السالب (مثل <code>-1001234567890</code>) — "
                    "يجب أن يكون البوت عضواً في القناة أولاً.")
        chat_id, username = _resolve_channel_token(token)
        if chat_id is None:
            return ("❌ معرف غير صالح — استخدم رقم سالب يبدأ بـ-100 أو "
                    "@username وسيُحل لاحقاً عند أول رسالة.")
        title = arg_rest(args, 0)
        ok = await db.add_source(chat_id, username=username,
                                 title=title, added_by="command")
        await _audit(self.ctx, "source_add", f"{chat_id} ok={ok}",
               object_type="source", object_id=str(chat_id))
        if ok:
            await _notify(self.ctx, "إضافة قناة مراقبة",
                    f"أضيفت القناة <code>{chat_id}</code>", ntype="channel")
            return (f"✅ أضيفت القناة <code>{chat_id}</code> لمصادر المراقبة.\n"
                    "⚠️ تأكد أن أحد حسابات المراقبة عضو فيها — وإلا لن تصل "
                    "رسائلها أصلاً.")
        return f"❌ فشل إضافة <code>{chat_id}</code> — راجع السجلات."

    async def cmd_removechannel(self, args: str) -> str:
        db = self.ctx.db
        token = arg_token(args)
        if not token or db is None:
            return "➖ الاستخدام: <code>/removechannel معرف_القناة</code>"
        chat_id, _ = _resolve_channel_token(token)
        if chat_id is None:
            return "❌ معرف غير صالح — استخدم الرقم السالب للقناة."
        ok = await db.remove_source(chat_id)
        await _audit(self.ctx, "source_remove", f"{chat_id} ok={ok}",
               object_type="source", object_id=str(chat_id), severity="warning")
        if ok:
            await _notify(self.ctx, "حذف قناة مراقبة",
                    f"حُذفت القناة <code>{chat_id}</code>", ntype="channel",
                    severity="warning")
            return f"✅ حُذفت القناة <code>{chat_id}</code> من مصادر المراقبة."
        return f"❌ لا قناة <code>{chat_id}</code> في القائمة."

    async def cmd_listchannels(self, args: str) -> str:
        db = self.ctx.db
        sources = await db.list_sources() if db else []
        if not sources:
            return "📭 لا قنوات مراقبة مسجلة — أضف الأولى بـ<code>/addchannel</code>."
        lines = [f"📡 <b>القنوات المراقبة ({len(sources)})</b>\n"]
        for s in sources[:30]:
            icon = "🟢" if s.get("enabled") else "⚪️"
            title = esc(s.get("title") or s.get("username") or "")
            lines.append(f"{icon} <code>{s.get('chat_id')}</code> {title}")
        if len(sources) > 30:
            lines.append(f"… و{len(sources) - 30} أخرى")
        return "\n".join(lines)

    async def cmd_channelinfo(self, args: str) -> str:
        db = self.ctx.db
        token = arg_token(args)
        if not token or db is None:
            return "ℹ️ الاستخدام: <code>/channelinfo معرف_القناة</code>"
        chat_id, _ = _resolve_channel_token(token)
        if chat_id is None:
            return "❌ معرف غير صالح."
        src = await db.get_source(chat_id)
        if not src:
            return f"❌ لا قناة <code>{chat_id}</code> في المصادر."
        lines = [f"📡 <b>معلومات القناة {esc(chat_id)}</b>\n"]
        lines.append(f"العنوان: {esc(src.get('title') or '—')}")
        if src.get("username"):
            lines.append(f"المعرف: @{esc(src.get('username'))}")
        lines.append(f"النوع: {esc(src.get('type') or '—')} | "
                     f"مفعّلة: {'✅' if src.get('enabled') else '⛔'}")
        lines.append(f"أضيفت بواسطة: {esc(src.get('added_by') or '—')}")
        if src.get("notes"):
            lines.append(f"ملاحظات: {esc(src.get('notes'))[:200]}")
        return "\n".join(lines)

    async def cmd_testchannel(self, args: str) -> str:
        token = arg_token(args)
        ab = self.ctx.alert_bot
        if not token:
            return ("🧪 الاستخدام: <code>/testchannel معرف_القناة</code>\n"
                    "بدون معرف → تُختبر قناة الأعضاء الافتراضية.")
        chat_id, _ = _resolve_channel_token(token)
        if chat_id is None:
            return "❌ معرف غير صالح — استخدم الرقم السالب للقناة."
        if ab is None:
            return "⚠️ AlertBot غير مفعّل (لا ALERT_BOT_TOKEN) — لا إرسال اختباري."
        text = ("🧪 رسالة اختبار من Telegram_BR7 — "
                f"{riyadh_dt(time.time())} بتوقيت الرياض.")
        ok, reason = await ab.send_plain(text, chat_id=chat_id, silent=False)
        await _audit(self.ctx, "channel_test", f"{chat_id} ok={ok} {reason}",
               object_type="source", object_id=str(chat_id))
        if ok:
            return f"✅ وصلت الرسالة الاختبارية إلى <code>{chat_id}</code>."
        return (f"❌ فشل الإرسال إلى <code>{chat_id}</code> — "
                f"{esc(reason)} (غالباً البوت ليس عضواً/مشرفاً فيها).")

    # ── 5) الأعضاء ──
    async def cmd_users(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        try:
            ov = await db.people_overview()
        except Exception:
            ov = {}
        try:
            bo = await db.blocked_overview()
        except Exception:
            bo = {}
        lines = ["👥 <b>إدارة الأعضاء</b>\n"]
        lines.append(f"مسجلون: <b>{ov.get('total', 0)}</b> | "
                     f"محظورون: <b>{bo.get('senders', bo.get('blocked', 0))}</b> مرسل، "
                     f"<b>{bo.get('chats', 0)}</b> محادثة")
        lines.append("\n<b>عمليات:</b> <code>/listusers</code> · "
                     "<code>/userinfo معرف</code> · <code>/adduser معرف</code> · "
                     "<code>/removeuser معرف</code> · "
                     "<code>/blockuser معرف</code> · "
                     "<code>/unblockuser معرف</code>")
        return "\n".join(lines)

    async def cmd_adduser(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None or uid <= 0:
            return ("➕ الاستخدام: <code>/adduser معرف_العضو [اسم]</code>\n"
                    "يسجّل العضو في دفتر جهات الاتصال الموثوق (whitelist "
                    "مراسلة + بحث أسرع).")
        name = arg_rest(args, 0)
        await db.upsert_sender_contact({
            "sender_id": uid,
            "first_name": name or "",
            "username": "",
            "note": "added via /adduser",
        })
        await _audit(self.ctx, "user_add", f"{uid} «{name}»",
               object_type="sender", object_id=str(uid))
        return f"✅ سُجّل العضو <code>{uid}</code>" + (f" بالاسم «{esc(name)}»" if name else "") + "."

    async def cmd_removeuser(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None:
            return "➖ الاستخدام: <code>/removeuser معرف_العضو</code>"
        ok = await db.remove_sender_contact(uid)
        await _audit(self.ctx, "user_remove", f"{uid} ok={ok}",
               object_type="sender", object_id=str(uid), severity="warning")
        if ok:
            return f"✅ حُذف العضو <code>{uid}</code> من دفتر الأعضاء."
        return f"❌ لا عضو <code>{uid}</code> في الدفتر."

    async def cmd_listusers(self, args: str) -> str:
        db = self.ctx.db
        people = await db.list_people(limit=20) if db else []
        if not people:
            return "📭 لا أعضاء مسجلون بعد — يُسجلون تلقائياً مع أول رسالة."
        lines = [f"👥 <b>الأعضاء (أول {len(people)})</b>\n"]
        for p in people:
            name = esc(p.get("first_name") or p.get("username") or "")
            icon = "🚫" if p.get("blocked") else "•"
            lines.append(f"{icon} <code>{p.get('sender_id')}</code> {name}")
        lines.append("\nℹ️ التفاصيل: <code>/userinfo معرف</code>")
        return "\n".join(lines)

    async def cmd_userinfo(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None:
            return "ℹ️ الاستخدام: <code>/userinfo معرف_العضو</code>"
        contact = await db.get_sender_contact(uid)
        rep = await db.get_sender_reputation(uid)
        blocked = await db.is_blocked_sender(uid)
        lines = [f"👤 <b>معلومات العضو <code>{uid}</code></b>\n"]
        if contact:
            name = " ".join(str(contact.get(k) or "") for k in
                            ("first_name", "last_name")).strip()
            if name:
                lines.append(f"الاسم: {esc(name)}")
            if contact.get("username"):
                lines.append(f"المعرف: @{esc(contact.get('username'))}")
            if contact.get("note"):
                lines.append(f"ملاحظة: {esc(contact.get('note'))[:120]}")
        else:
            lines.append("ℹ️ غير موجود في دفتر جهات الاتصال بعد.")
        try:
            act = await db.get_user_activity(uid, 0)
            if act:
                lines.append(f"الرسائل: {act.get('total', 0)} | "
                             f"آخر نشاط: {riyadh_dt(act.get('last_ts'))}")
        except Exception:
            pass
        lines.append(f"السمعة: <b>{rep:.0f}/100</b> | "
                     f"الحالة: {'🚫 محظور' if blocked else '✅ نشط'}")
        try:
            label = await db.get_sender_label(uid)
            if label and label.get("label"):
                lines.append(f"التصنيف: {esc(label.get('label'))}")
        except Exception:
            pass
        return "\n".join(lines)

    async def cmd_blockuser(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None or uid <= 0:
            return "🚫 الاستخدام: <code>/blockuser معرف_العضو [سبب]</code>"
        reason = arg_rest(args, 0) or "blockuser command"
        await db.block_sender(uid, reason=reason, by="command")
        await _audit(self.ctx, "user_block", f"{uid} «{reason}»",
               object_type="sender", object_id=str(uid), severity="warning")
        await _notify(self.ctx, "حظر عضو", f"حُظر المرسل <code>{uid}</code>",
                ntype="moderation", severity="warning")
        return f"🚫 حُظر العضو <code>{uid}</code> — رسائله ستُتجاهل."

    async def cmd_unblockuser(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None or uid <= 0:
            return "✅ الاستخدام: <code>/unblockuser معرف_العضو</code>"
        await db.unblock_sender(uid)
        await _audit(self.ctx, "user_unblock", str(uid),
               object_type="sender", object_id=str(uid))
        return f"✅ رُفع الحظر عن العضو <code>{uid}</code>."

    # ── 6) المشرفون ──
    async def cmd_admins(self, args: str) -> str:
        return await self.cmd_listadmins(args)

    async def cmd_addadmin(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None or uid <= 0:
            return ("➕ الاستخدام: <code>/addadmin معرف_المشرف</code>\n"
                    "يُضاف للمشرفين المفوَّضين (يُحفظ في قاعدة البيانات "
                    "ويبقى بعد إعادة التشغيل).")
        if uid == OWNER_USER_ID:
            return "ℹ️ المالك مصرح دائماً — لا حاجة لإضافته."
        env_ids = CommandAuth().admin_ids()
        if uid in env_ids:
            return f"ℹ️ <code>{uid}</code> مصرح أصلاً من قائمة البيئة (ADMIN_USER_IDS)."
        ok = await add_dynamic_admin(db, uid)
        await _audit(self.ctx, "admin_add", f"{uid} ok={ok}",
               object_type="admin", object_id=str(uid))
        if ok:
            await _notify(self.ctx, "إضافة مشرف", f"فُوّض <code>{uid}</code> مشرفاً",
                    ntype="moderation")
            return (f"✅ فُوّض <code>{uid}</code> مشرفاً بكل الميزات "
                    "(مفوَّض ديناميكي — محفوظ في DB).")
        return f"❌ فشل التفويض — راجع السجلات."

    async def cmd_removeadmin(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        if uid is None or db is None:
            return "➖ الاستخدام: <code>/removeadmin معرف_المشرف</code>"
        if uid == OWNER_USER_ID:
            return "🛑 لا يمكن إزالة المالك — مصرح دائماً بالتصميم."
        env_ids = CommandAuth().admin_ids()
        if uid in env_ids:
            return ("ℹ️ هذا المشرف من قائمة البيئة ADMIN_USER_IDS — "
                    "أزله من متغيرات البيئة على Render ثم أعد التشغيل.")
        ok = await remove_dynamic_admin(db, uid)
        await _audit(self.ctx, "admin_remove", f"{uid} ok={ok}",
               object_type="admin", object_id=str(uid), severity="warning")
        if ok:
            return f"✅ أُزيل <code>{uid}</code> من المشرفين المفوَّضين."
        return f"❌ لا مشرف مفوَّض بالمعرف <code>{uid}</code>."

    async def cmd_listadmins(self, args: str) -> str:
        ctx, db = self.ctx, self.ctx.db
        env_ids = CommandAuth().admin_ids()
        extra = await CommandAuth().extra_admins(db) if db else ()
        lines = ["🛡 <b>المشرفون المصرح لهم</b>\n"]
        lines.append(f"👑 المالك: <code>{OWNER_USER_ID}</code>")
        env_extra = [a for a in env_ids if a != OWNER_USER_ID]
        if env_extra:
            lines.append(f"⚙️ من البيئة: {', '.join(f'<code>{a}</code>' for a in env_extra)}")
        if extra:
            lines.append(f"🗄 مفوَّضون (DB): {', '.join(f'<code>{a}</code>' for a in extra)}")
        if not env_extra and not extra:
            lines.append("ℹ️ لا مشرفين إضافيين — المالك فقط + أعضاء قناة المشرفين.")
        sv = _cfg("SUPERVISORS_CHANNEL_ID", 0)
        if sv and int(sv) < 0:
            lines.append(f"\n🤝 أي عضو فعلي في قناة المشرفين "
                         f"<code>{sv}</code> مصرح بكل الميزات (قرار المالك).")
        return "\n".join(lines)

    async def cmd_admininfo(self, args: str) -> str:
        db = self.ctx.db
        uid = _parse_int(arg_token(args))
        auth = CommandAuth()
        if uid is None:
            return "ℹ️ الاستخدام: <code>/admininfo معرف_المشرف</code>"
        lines = [f"🛡 <b>حالة المشرف <code>{uid}</code></b>\n"]
        if uid == OWNER_USER_ID:
            lines.append("👑 المالك — مصرح دائماً.")
        elif uid in auth.admin_ids():
            lines.append("⚙️ مصرح من قائمة البيئة ADMIN_USER_IDS.")
        elif db is not None and uid in await auth.extra_admins(db):
            lines.append("🗄 مفوَّض ديناميكياً عبر /addadmin (محفوظ في DB).")
        else:
            ok, reason = await auth.authorize_with_reason(uid, db,
                                                          self.ctx.alert_ui)
            lines.append("🤝 عضو فعلي في قناة المشرفين — مصرح."
                         if ok else f"❌ غير مصرح ({esc(reason)}) — ليس مالكاً، "
                         "ولا في قائمة البيئة، ولا مفوَّضاً، ولا عضو قناة المشرفين.")
        return "\n".join(lines)

    # ── 7) الفلترة ──
    async def cmd_filter(self, args: str) -> str:
        db = self.ctx.db
        lines = ["🔍 <b>إعدادات فلترة الرسائل</b>\n"]
        try:
            feats = await db.list_features() if db else []
            for f in feats:
                if f.get("category") == "filtering":
                    icon = "✅" if f.get("enabled") else "⛔"
                    lines.append(f"{icon} {esc(f.get('label') or f.get('key'))} "
                                 f"(<code>{esc(f.get('key'))}</code>)")
        except Exception:
            pass
        try:
            n = await db.count_rules() if db else 0
            lines.append(f"📏 القواعد المخصصة: <b>{n}</b>")
        except Exception:
            pass
        lines.append("\n<b>عمليات:</b> <code>/filterstatus</code> · "
                     "<code>/setfilter</code> · <code>/blockedwords</code> · "
                     "<code>/whitelist</code> · <code>/blacklist</code>")
        return "\n".join(lines)

    async def cmd_setfilter(self, args: str) -> str:
        db = self.ctx.db
        key = arg_token(args).lower()
        val = arg_token(args, 1).lower()
        valid = {"allowlist", "rule_engine", "sources_scope"}
        if not key:
            return ("⚙️ الاستخدام: <code>/setfilter مفتاح on|off</code>\n"
                    "المفاتيح: <code>allowlist</code>، <code>rule_engine</code>، "
                    "<code>sources_scope</code>\nمثال: "
                    "<code>/setfilter allowlist off</code>")
        if key not in valid:
            return f"❌ مفتاح غير معروف <code>{esc(key)}</code> — المفاتيح: {', '.join(f'<code>{k}</code>' for k in sorted(valid))}"
        if val not in ("on", "off"):
            return "❌ القيمة يجب أن تكون <code>on</code> أو <code>off</code>."
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        ok = await db.set_feature_enabled(key, val == "on", by="command")
        await _audit(self.ctx, "filter_feature", f"{key}={val} ok={ok}",
               object_type="feature", object_id=key)
        await _notify(self.ctx, "تعديل فلترة", f"{key} → {val}", ntype="settings")
        return (f"✅ {esc(key)} = <b>{val}</b> "
                "(يُطبق على الرسائل الجديدة فوراً).")

    async def cmd_filterstatus(self, args: str) -> str:
        bot = self.ctx.bot
        lines = ["📈 <b>حالة الفلترة — القياسات الحية</b>\n"]
        flt = getattr(bot, "filter", None)
        if flt is None:
            return lines[0] + "\n⚠️ محرك الفلترة غير متصل."
        try:
            tele = await flt.get_telemetry()
            for k, v in (tele or {}).items():
                lines.append(f"• {esc(k)}: {esc(v)}")
        except Exception as e:
            lines.append(f"⚠️ تعذر قراءة القياسات: {esc(type(e).__name__)}")
        try:
            from unified_alerts.stats import get_unified_stats
            st = get_unified_stats().snapshot()
            rel = {k: v for k, v in st.items()
                   if k.startswith(("filter_", "policy_"))}
            if rel:
                lines.append("\n<b>بوابة الموحدة:</b>")
                lines.extend(f"• {esc(k)}: {v}" for k, v in sorted(rel.items()))
        except Exception:
            pass
        # v19.4.0: سجل القرارات — لكل رفض مرحلته وسببه (/filterstatus رفض)
        try:
            from unified_alerts.decision_trace import get_decision_trace
            tr = get_decision_trace()
            counts = sorted(tr.counts().items(), key=lambda kv: -kv[1])[:15]
            if counts:
                lines.append("\n<b>أسباب الرفض/الكتم (منذ الإقلاع):</b>")
                lines.extend(f"• {esc(k)}: {v}" for k, v in counts)
            if arg_token(args).lower() in ("رفض", "rejections", "r"):
                recent = tr.recent(limit=12)
                if recent:
                    lines.append("\n<b>آخر القرارات:</b>")
                    for e in reversed(recent):
                        lines.append(
                            f"• [{esc(e.get('stage'))}:{esc(e.get('reason'))}] "
                            f"«{esc(str(e.get('text') or '')[:60])}»"
                            + (" ⏱متأخر" if e.get("late") else ""))
        except Exception:
            pass
        return "\n".join(lines)

    async def cmd_blockedwords(self, args: str) -> str:
        sub = arg_token(args).lower()
        bot = self.ctx.bot
        flt = getattr(bot, "filter", None)
        if sub == "reload":
            if flt is None:
                return "⚠️ محرك الفلترة غير متصل."
            try:
                flt.reload_keywords()
                await _audit(self.ctx, "keywords_reload", "via /blockedwords reload")
                return "✅ أُعيد تحميل keywords.json — القوائم الجديدة تعمل الآن."
            except Exception as e:
                return f"❌ فشل إعادة التحميل: {esc(type(e).__name__)}"
        counts: Dict[str, Any] = {}
        try:
            if flt is not None:
                for attr in ("ADVERTISER_TERMS", "ad_terms", "blocked_terms"):
                    v = getattr(flt, attr, None)
                    if isinstance(v, (set, frozenset, list, tuple)) and v:
                        counts[attr] = len(v)
        except Exception:
            pass
        lines = ["🚷 <b>الكلمات المحظورة (إشارات الإعلان والسبام)</b>\n"]
        if counts:
            for k, v in counts.items():
                lines.append(f"• {esc(k)}: <b>{v}</b> مصطلحاً")
        else:
            lines.append("• القوائم تُحمَّل من keywords.json (إعلانات/سبام/معاوقة).")
        lines.append("\nℹ️ التعديل: حرر keywords.json ثم "
                     "<code>/blockedwords reload</code> — بدون إعادة نشر.")
        return "\n".join(lines)

    async def cmd_whitelist(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        sub = arg_token(args).lower()
        if sub in ("add", "remove"):
            etype = arg_token(args, 1).lower() or "sender"
            uid = _parse_int(arg_token(args, 2))
            if uid is None or etype not in ("sender", "chat"):
                return ("الاستخدام: <code>/whitelist add sender معرف</code> أو "
                        "<code>/whitelist remove chat معرف</code>")
            if sub == "add":
                ok = await db.add_allowed_entity(etype, uid,
                                                 note="via /whitelist")
                await _audit(self.ctx, "whitelist_add", f"{etype}:{uid} ok={ok}",
                       object_type="whitelist", object_id=str(uid))
                return (f"✅ أُضيف {esc(etype)} <code>{uid}</code> للقائمة "
                        "البيضاء — يُعامل كمصدر موثوق.") if ok else "❌ فشلت الإضافة."
            ok = await db.remove_allowed_entity(etype, uid)
            await _audit(self.ctx, "whitelist_remove", f"{etype}:{uid} ok={ok}",
                   object_type="whitelist", object_id=str(uid))
            return (f"✅ أُزيل {esc(etype)} <code>{uid}</code> من القائمة "
                    "البيضاء.") if ok else "❌ لا إدخال بهذا المعرف."
        ents = await db.list_allowed_entities(limit=30)
        if not ents:
            return ("📋 القائمة البيضاء فارغة.\n"
                    "إضافة: <code>/whitelist add sender معرف</code>")
        lines = ["📋 <b>القائمة البيضاء (أول 30)</b>\n"]
        for e in ents:
            lines.append(f"• {esc(e.get('entity_type'))}: "
                         f"<code>{e.get('entity_id')}</code> "
                         f"{esc(e.get('note') or '')}")
        return "\n".join(lines)

    async def cmd_blacklist(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        sub = arg_token(args).lower()
        if sub in ("sender", "chat"):
            rows = await db.list_blocked(sub, limit=30)
            if not rows:
                return f"📋 لا محظورين من نوع {esc(sub)}."
            lines = [f"📋 <b>القائمة السوداء — {esc(sub)} ({len(rows)})</b>\n"]
            for r in rows:
                rid = r.get("sender_id") or r.get("chat_id") or ""
                lines.append(f"• <code>{rid}</code> — "
                             f"{esc(r.get('reason') or '')[:60]} "
                             f"· {riyadh_dt(r.get('blocked_at'))}")
            return "\n".join(lines)
        try:
            bo = await db.blocked_overview()
        except Exception:
            bo = {}
        lines = ["📋 <b>القائمة السوداء</b>\n",
                 f"مرسلون محظورون: <b>{bo.get('senders', 0)}</b>",
                 f"محادثات محظورة: <b>{bo.get('chats', 0)}</b>",
                 "\nالعرض: <code>/blacklist sender</code> أو "
                 "<code>/blacklist chat</code>",
                 "الحظر: <code>/blockuser معرف</code> · "
                 "الرفع: <code>/unblockuser معرف</code>"]
        return "\n".join(lines)

    # ── 8) التشغيل ──
    async def cmd_duplicates(self, args: str) -> str:
        try:
            from dedup import get_dedup_snapshot
            snap = get_dedup_snapshot()
        except Exception:
            snap = {}
        db = self.ctx.db
        lines = ["♻️ <b>إدارة الرسائل المكررة</b>\n"]
        if snap:
            lines.append(f"الحالة: {'✅ مفعّل' if snap.get('enabled') else '⛔ معطّل'}")
            lines.append(f"نافذة التكرار: {snap.get('window_seconds', 0)}ث | "
                         f"ذاكرة: {snap.get('mem_size', 0)}/{snap.get('mem_max', 0)}")
            lines.append(f"محجوزات نشطة: {snap.get('claimed', 0)} | "
                         f"تكرارات ممنوعة: {snap.get('blocked', 0)} | "
                         f"منتهية: {snap.get('expired', 0)}")
            if snap.get("db_errors"):
                lines.append(f"⚠️ أخطاء DB: {snap.get('db_errors')}")
        try:
            n = await db.dedup_row_count() if db else 0
            lines.append(f"صفوف بصمات DB: {n}")
        except Exception:
            pass
        return "\n".join(lines)

    async def cmd_antispam(self, args: str) -> str:
        try:
            from antispam import get_antispam_snapshot
            snap = get_antispam_snapshot()
        except Exception:
            snap = {}
        db = self.ctx.db
        lines = ["🛡 <b>مكافحة الإزعاج</b>\n"]
        if snap:
            lines.append(f"الحالة: {'✅ مفعّل' if snap.get('enabled') else '⛔ معطّل'}")
            lines.append(f"تحت المراقبة: {snap.get('active_watch', 0)} | "
                         f"تجاهل دائم: {snap.get('permanently_ignored', 0)}")
            lines.append(f"إجمالي المراقبة: {snap.get('watch_added', 0)} | "
                         f"تأكيدات سبام: {snap.get('spam_confirmed', 0)}")
        else:
            lines.append("⚠️ محرك الإزعاج غير متصل.")
        try:
            ignored = await db.get_spam_ignored(limit=8) if db else []
            if ignored:
                lines.append("\n<b>تجاهل دائم (آخر 8):</b>")
                for u in ignored:
                    lines.append(f"• <code>{u.get('sender_id')}</code> — "
                                 f"{esc(u.get('reason') or '')[:70]}")
        except Exception:
            pass
        return "\n".join(lines)

    async def cmd_senderinfo(self, args: str) -> str:
        uid = _parse_int(arg_token(args))
        if uid is None:
            return "ℹ️ الاستخدام: <code>/senderinfo معرف_المرسل</code>"
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        contact = await db.get_sender_contact(uid)
        rep = await db.get_sender_reputation(uid)
        blocked = await db.is_blocked_sender(uid)
        lines = [f"📤 <b>ملف المرسل <code>{uid}</code></b>\n"]
        if contact:
            name = " ".join(str(contact.get(k) or "") for k in
                            ("first_name", "last_name")).strip()
            lines.append(f"الاسم: {esc(name or '—')}")
            if contact.get("username"):
                lines.append(f"المعرف: @{esc(contact.get('username'))}")
            lines.append(f"وسيلة الاتصال: {esc(contact.get('contact_url') or '—')}")
        else:
            lines.append("ℹ️ لا ملف اتصال — المرسل لم يُرصد بعد أو حذفت بياناته.")
        lines.append(f"السمعة: <b>{rep:.0f}/100</b> | "
                     f"الحالة: {'🚫 محظور' if blocked else '✅'}")
        try:
            recents = await db.list_recent_sender_alerts(uid, limit=5)
            if recents:
                lines.append("\n<b>آخر تنبيهاته:</b>")
                for r in recents:
                    lines.append(f"• #{r.get('id')} — "
                                 f"{esc((r.get('alert_text') or '')[:60])}… "
                                 f"· {ago(r.get('timestamp'))}")
        except Exception:
            pass
        return "\n".join(lines)

    async def cmd_report(self, args: str) -> str:
        text = str(args or "").strip()
        if not text:
            return ("📮 الاستخدام: <code>/report وصف المشكلة</code>\n"
                    "مثال: <code>/report التنبيهات تصل متأخرة منذ ساعة</code>\n"
                    "بلاغك يُسجَّل ويُحوَّل لقناة المشرفين فوراً.")
        if len(text) < 5:
            return "✍️ اكتب وصفاً أوضح (5 أحرف على الأقل)."
        db = self.ctx.db
        await _notify(self.ctx, "بلاغ مشكلة من المستخدم", text[:500],
                ntype="report", severity="warning")
        await _audit(self.ctx, "user_report", text[:200], object_type="report")
        # تحويل البلاغ لقناة المشرفين إن وُجد بوت الإدارة
        forwarded = False
        ab = self.ctx.admin_bot or self.ctx.alert_bot
        try:
            from config import CFG
            dest = int(getattr(CFG, "SUPERVISORS_CHANNEL_ID", 0) or 0)
        except Exception:
            dest = 0
        if ab is not None and dest < 0:
            # v19.1.0: send_plain نص خام بلا parse_mode — الوسوم كانت تظهر حرفياً
            body = (f"📮 بلاغ مشكلة\n"
                    f"من: {_CURRENT_SENDER.get() or getattr(self.ctx, 'reporter_id', 0) or 'مستخدم'}\n"
                    f"{text[:400]}")
            try:
                ok, _ = await ab.send_plain(body, chat_id=dest, silent=False)
                forwarded = bool(ok)
            except Exception:
                forwarded = False
        ack = "✅ سُجّل بلاغك — شكراً لك."
        if forwarded:
            ack += " ووصل فوراً لقناة المشرفين."
        else:
            ack += " وسيُراجع من سجل الإشعارات."
        return ack

    # ── 9) الإعدادات ──
    async def cmd_settings(self, args: str) -> str:
        lines = ["⚙️ <b>إعدادات البوت (غير الحساسة)</b>\n"]
        tg = _cfg("TARGET_GROUP_ID", 0)
        sv = _cfg("SUPERVISORS_CHANNEL_ID", 0)
        lines.append(f"🎯 قناة الأعضاء: <code>{tg or '—'}</code>")
        lines.append(f"🛡 قناة المشرفين: <code>{sv or '—'}</code>")
        lines.append(f"🤖 بوت التنبيهات: "
                     f"{'✅ مفعّل' if _cfg('ALERT_BOT_ENABLED', True) and (_cfg('ALERT_BOT_TOKEN') or _cfg('BOT_TOKEN')) else '⛔'}")
        lines.append(f"🛢 التوزيع المزدوج: "
                     f"{'✅' if _cfg('DUAL_ALERTS_ENABLED', True) else '⛔'}")
        try:
            db = self.ctx.db
            feats = await db.list_features() if db else []
            on = sum(1 for f in feats if f.get("enabled"))
            lines.append(f"🎛 الميزات: {on}/{len(feats)} مفعّلة")
        except Exception:
            pass
        lines.append(f"🔧 الصيانة: {'مفعّلة' if await get_maintenance_mode(self.ctx.db) else 'لا'}")
        return "\n".join(lines)

    async def cmd_notifications(self, args: str) -> str:
        db = self.ctx.db
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        sub = arg_token(args).lower()
        if sub == "read":
            n = await db.mark_all_notifications_read()
            return f"✅ عُلّمت {n} إشعاراً كمقروءة."
        try:
            unread = await db.count_unread_notifications()
            rows = await db.get_notifications(limit=10)
        except Exception as e:
            return f"⚠️ تعذر قراءة الإشعارات: {esc(type(e).__name__)}"
        lines = [f"🔔 <b>الإشعارات — غير المقروءة: {unread}</b>\n"]
        if not rows:
            lines.append("لا إشعارات بعد.")
        for r in rows:
            icon = "🔵" if not r.get("read") else "⚪️"
            lines.append(f"{icon} {esc(r.get('title') or '')} — "
                         f"{esc((r.get('body') or '')[:70])} "
                         f"· {riyadh_dt(r.get('created_at') or r.get('timestamp'))}")
        lines.append("\nℹ️ تعليم الكل مقروء: <code>/notifications read</code>")
        return "\n".join(lines)

    async def cmd_templates(self, args: str) -> str:
        try:
            from config import get_contact_templates
            templates = get_contact_templates()
        except Exception:
            templates = []
        lines = ["📨 <b>قوالب التنبيهات — الرسائل الجاهزة</b>\n"]
        if not templates:
            lines.append("لا قوالب مضبوطة (CONTACT_TEMPLATES_JSON).")
        for i, t in enumerate(templates, 1):
            lines.append(f"{i}. {esc(t)}")
        lines.append("\nℹ️ التعديل عبر CONTACT_TEMPLATES_JSON في البيئة "
                     "ثم إعادة التشغيل.")
        return "\n".join(lines)

    async def cmd_backup(self, args: str) -> str:
        db = self.ctx.db
        op = self.ctx.ops.get("run_backup")
        if op is not None:
            ok, detail = await op()
            await _audit(self.ctx, "backup_run", f"ok={ok} {detail}")
            if ok:
                return f"💾 {esc(detail)}"
            return f"❌ فشل النسخ الاحتياطي — {esc(detail)}"
        # بدون عملية متصلة: تقرير صادق عن الحماية القائمة
        has_pg = bool(_cfg("DATABASE_URL"))
        has_upload = bool(_cfg("BACKUP_UPLOAD_URL"))
        lines = ["💾 <b>النسخ الاحتياطي</b>\n"]
        lines.append(f"قاعدة البيانات: {'PostgreSQL دائم ✅' if has_pg else 'SQLite ⚠️'}")
        lines.append(f"رفع تلقائي للنسخ: {'✅ مضبوط' if has_upload else '⛔ غير مضبوط'}")
        lines.append("النسخ الدوري يعمل تلقائياً داخل البوت (حلقة النسخ).")
        lines.append("تصدير يدوي للبيانات الحرجة متاح عبر /health/full على الخدمة.")
        return "\n".join(lines)

    async def cmd_maintenance(self, args: str) -> str:
        db = self.ctx.db
        sub = arg_token(args).lower()
        if sub not in ("on", "off"):
            cur = await get_maintenance_mode(db)
            return (
                f"🔧 وضع الصيانة: <b>{'مفعّل' if cur else 'معطّل'}</b>\n"
                "التفعيل يوقف معالجة الرسائل الجديدة مؤقتاً (تُحفظ في "
                "الطابور وتُعالج فور الإيقاف).\n"
                "الاستخدام: <code>/maintenance on</code> أو "
                "<code>/maintenance off</code>"
            )
        if db is None:
            return "⚠️ قاعدة البيانات غير متاحة."
        on = sub == "on"
        ok = await set_maintenance_mode(db, on)
        await _audit(self.ctx, "maintenance_mode", f"on={on} ok={ok}",
               object_type="settings", severity="warning")
        if not ok:
            return "❌ تعذر حفظ الحالة — راجع السجلات."
        if on:
            return ("🔧 <b>وضع الصيانة مفعّل</b> — الرسائل الجديدة تُحفظ في "
                    "الطابور ولا تُعالج. أوقفه بـ<code>/maintenance off</code>.")
        return ("✅ <b>وضع الصيانة معطّل</b> — المعالجة تعمل طبيعياً، "
                "وما تراكم في الطابور سيُعالج تدريجياً.")

    async def cmd_restart(self, args: str) -> str:
        bot = self.ctx.bot
        op = self.ctx.ops.get("request_restart")
        if op is not None:
            ok, detail = await op()
        elif bot is not None and hasattr(bot, "request_safe_restart"):
            ok = bool(bot.request_safe_restart("command /restart"))
            detail = "restart scheduled" if ok else "restart refused"
        else:
            ok, detail = False, "لا آلية إعادة تشغيل متصلة"
        await _audit(self.ctx, "restart_request", str(detail), severity="warning")
        if ok:
            return ("🔄 <b>أُجدولت إعادة التشغيل</b> — سيعود البوت خلال "
                    "دقيقة تقريباً. أعد إرسال /status للتحقق.")
        return f"❌ لم تُجدول إعادة التشغيل — {esc(detail)}"

    # ── 10) معلومات ──
    async def cmd_about(self, args: str) -> str:
        ctx = self.ctx
        v = _bot_version()
        uname = ""
        try:
            uname = f"@{getattr(ctx.alert_ui, 'bot_username', '') or ''}"
        except Exception:
            uname = ""
        up = ctx.uptime_seconds
        h, rem = divmod(up, 3600)
        return (
            "ℹ️ <b>عن البوت</b>\n"
            f"🤖 Telegram_BR7 {esc(uname)}\n"
            f"🏷 الإصدار: {esc(v)}\n"
            f"⏱ يعمل منذ: {h}س {rem // 60}د\n\n"
            "بوت فلترة وتنبيهات: يراقب قنوات الطلبات التعليمية، يفلتر "
            "الرسائل ذكائياً، ويرسل بطاقات تنبيه منظمة — بطاقة أعضاء "
            "مختصرة لقناة الأعضاء وبطاقة إدارية غنية بأزرار عمل لقناة "
            "المشرفين.\n"
            "📖 الأوامر: <code>/help</code>"
        )

    async def cmd_version(self, args: str) -> str:
        v = _bot_version()
        fe = ""
        try:
            from filter_engine import FILTER_ENGINE_VERSION
            fe = str(FILTER_ENGINE_VERSION or "")
        except Exception:
            fe = ""
        lines = [f"🏷 <b>إصدار النظام: {esc(v)}</b>\n"]
        try:
            import telethon
            lines.append(f"• Telethon: {getattr(telethon, '__version__', '?')}")
        except Exception:
            pass
        if fe:
            lines.append(f"• Filter Engine: {esc(fe)}")
        lines.append("• Command System: v18.5.0 (50 أمراً مفعّلة)")
        return "\n".join(lines)


def _parse_int(value: str) -> Optional[int]:
    try:
        return int(str(value or "").strip())
    except Exception:
        return None


def _resolve_channel_token(token: str) -> Tuple[Optional[int], str]:
    """تحليل معرف القناة: رقمي (يفضل -100…) أو @username."""
    token = str(token or "").strip()
    if token.startswith("@"):
        return None, token[1:]
    try:
        cid = int(token)
    except Exception:
        return None, ""
    return cid, ""


# ═══════════════════════════════════════════════════════════════════════════
# الصيانة والمشرفون الديناميكيون — فوق app_settings الموجودة
# ═══════════════════════════════════════════════════════════════════════════

async def get_maintenance_mode(db: Any) -> bool:
    if db is None:
        return False
    try:
        raw = await db.get_app_setting(_MAINTENANCE_KEY)
        return str(raw or "").strip() == "1"
    except Exception:
        return False


class MaintenanceGate:
    """بوابة الصيانة لحلقة الاستهلاك — كاش TTL فوق app_settings.

    main.py يستدعي on() في كل دورة المنتج: قراءة DB واحدة كل 15 ثانية
    أثناء الصيانة، وصفر بعد انتهاء الكاش عند عدمها. فشل القراءة = مسار
    مفتوح (فشل-آمن — الصيانة لا تتحول أبداً لعلبة سوداء تبتلع الرسائل).
    """

    def __init__(self, db: Any, ttl: float = 15.0) -> None:
        self.db = db
        self.ttl = max(1.0, float(ttl))
        self._until = 0.0
        self._on = False

    async def on(self) -> bool:
        now = time.monotonic()
        if now < self._until:
            return self._on
        self._on = await get_maintenance_mode(self.db)
        self._until = now + self.ttl
        return self._on


async def set_maintenance_mode(db: Any, on: bool) -> bool:
    if db is None:
        return False
    try:
        return bool(await db.set_app_setting(_MAINTENANCE_KEY, "1" if on else "0"))
    except Exception:
        return False


async def add_dynamic_admin(db: Any, admin_id: int) -> bool:
    """تفويض مشرف ديناميكي — JSON في app_settings، ذرّي بالقراءة-التعديل."""
    if db is None or int(admin_id or 0) <= 0:
        return False
    try:
        raw = await db.get_app_setting(_EXTRA_ADMINS_KEY)
        cur: List[int] = []
        if raw:
            data = json.loads(raw)
            if isinstance(data, list):
                cur = [int(a) for a in data if int(a) > 0]
        if admin_id in cur:
            return True
        cur.append(int(admin_id))
        return bool(await db.set_app_setting(_EXTRA_ADMINS_KEY,
                                             json.dumps(cur)))
    except Exception as e:
        logger.warning(f"add_dynamic_admin failed: {type(e).__name__}")
        return False


async def remove_dynamic_admin(db: Any, admin_id: int) -> bool:
    if db is None:
        return False
    try:
        raw = await db.get_app_setting(_EXTRA_ADMINS_KEY)
        if not raw:
            return False
        data = json.loads(raw)
        if not isinstance(data, list):
            return False
        cur = [int(a) for a in data if int(a) > 0]
        if admin_id not in cur:
            return False
        cur.remove(int(admin_id))
        return bool(await db.set_app_setting(_EXTRA_ADMINS_KEY,
                                             json.dumps(cur)))
    except Exception as e:
        logger.warning(f"remove_dynamic_admin failed: {type(e).__name__}")
        return False


# ═══════════════════════════════════════════════════════════════════════════
# نقطة الدخول لمعالج alert_ui — الحوكمة ثم التوجيه
# ═══════════════════════════════════════════════════════════════════════════

async def handle_bot_command(
    ctx: CommandContext, sender_id: Any, text: Any,
    channel_post: bool = False,
) -> Tuple[bool, str]:
    """معالجة أمر كامل مع الحوكمة — يعيد (مُعالج؟, الرد).

    * غير أمر (لا يبدأ بـ/) → (False, "") — المعالج يسمح للرسائل الأخرى بتمرّر.
    * أمر عام (start/help/about/version/report) → مفتوح للجميع.
    * أمر إداري → حوكمة المالك/القائمة/المفوَّض/عضوية القناة؛ الرفض صادق.
    """
    parsed = parse_command(text)
    if parsed is None:
        return False, ""
    cmd, _args = parsed
    router = _router_for(ctx)
    # الأمر غير المعروف: لا تلمسه إلا وهو مصرح (الرفض يشرح) — الصمت للأغlab.
    is_public = cmd in PUBLIC_COMMANDS
    if cmd in OWNER_TIER_COMMANDS and not ctx.auth.is_instant_admin(sender_id):
        await _audit(ctx, "cmd_denied", f"/{cmd} by {sender_id} (owner_tier)",
               severity="warning")
        return True, (
            "🔒 هذا الأمر للمالك ومشرفي البيئة (<code>ADMIN_USER_IDS</code>) فقط.\n"
            "إدارة المشرفين وإعادة التشغيل والنسخ الاحتياطي لا تُتاح لأعضاء القناة."
        )
    if not is_public and channel_post:
        # v19.1.0 (R12): منشور باسم قناة المشرفين نفسها = مشرف القناة
        await _audit(ctx, "cmd_channel_post", f"/{cmd} as channel {sender_id}")
    elif not is_public:
        ok, reason = await ctx.auth.authorize_with_reason(
            sender_id, ctx.db, ctx.alert_ui)
        if not ok:
            await _audit(ctx, "cmd_denied", f"/{cmd} by {sender_id} ({reason})",
                   severity="warning")
            return True, (
                "🔒 هذا الأمر للإدارة فقط.\n"
                "المصرح لهم: المالك، مشرفو البيئة، المشرفون المفوَّضون "
                "(<code>/addadmin</code>)، وأعضاء قناة المشرفين.\n"
                "للإبلاغ عن مشكلة استخدم <code>/report وصف</code>."
            )
    if not router.has(cmd):
        return True, (f"❌ أمر غير معروف <code>/{esc(cmd)}</code>\n"
                      "استخدم <code>/help</code> لعرض الأوامر المتاحة.")
    # v19.0.0 (R10): المبلِّغ عبر ContextVar لكل مهمة — كان يُكتب على سياق
    # مشترك فيتبادل أمرا /report متزامنان هوية المبلِّغ.
    token = _CURRENT_SENDER.set(sender_id)
    try:
        reply = await router.dispatch(text)
    finally:
        _CURRENT_SENDER.reset(token)
    return True, reply


_router_cache: Dict[int, CommandRouter] = {}


def _router_for(ctx: CommandContext) -> CommandRouter:
    """راوتر واحد لكل سياق — الجدول ثابت والسياق حي بالمرجع."""
    key = id(ctx)
    r = _router_cache.get(key)
    if r is None:
        r = CommandRouter(ctx)
        _router_cache[key] = r
    return r
