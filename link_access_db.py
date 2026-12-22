#!/usr/bin/env python3
"""
link_access_db.py — v17.6 — طبقة بيانات «الوصول للمرسل وللرسالة» لـ Telegram_BR7
=================================================================================

مكمّل لـ database.py (v17.5) عبر Mixin — يُضاف بأربعة أسطر فقط في database.py
(انظر database_v17_6.patch). لا يغيّر أي دالة قائمة ولا أي توقيع.

الهدف (طلب المالك):
  1) تحسين وصول زر «مراسلة» للمحادثة مع المرسل.
  2) ضمان وتحسين وصول زر «جروب» للرسالة داخل القروب.

المبادئ المستمدة من التقرير التقني (1 ديسمبر 2026):
  * لا تخمين: القيمة غير المتاحة تُترك NULL/'' — لا تُملأ باستنتاج.
  * مصدر كل قيمة: source_kind ∈ {bot_update, mtproto_client, api_enrichment,
    derived, manual} + observed_at.
  * لا هاتف/IP: لا يُبنى أي رابط من رقم هاتف، ولا يُخزَّن أي عنوان IP.
  * access_hash خاص بالحساب الذي رآه، ونسخة «min» منه غير صالحة للحل —
    تُخزَّن بعلامة is_min ولا تستبدل أبداً نسخة صالحة.
  * هذه الوحدة تخزّن «حقائق» فقط؛ بناء الروابط يبقى حصراً في
    message_context.contact_candidates / build_group_urls (مصدر واحد للحقيقة).
  * كل دالة fail-safe: لا استثناء يتسرّب ولا يؤثر على مسار التنبيه.

المحركان: SQLite و PostgreSQL — SQL موحّد (BIGINT / DOUBLE PRECISION / INTEGER 0-1).
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger

LINK_ACCESS_SCHEMA_VERSION = "17.6.0"

# ─── مفردات القيم (المرجع: DATA_DICTIONARY_v17_6.md) ─────────────────────
SOURCE_KINDS = frozenset(
    {"bot_update", "mtproto_client", "desktop_export", "api_enrichment", "derived", "manual"}
)
SENDER_TYPES = frozenset({"user", "bot", "channel", "anonymous_admin", "deleted", "unknown"})
CHAT_KINDS = frozenset({"basic_group", "supergroup", "forum", "gigagroup", "channel", "unknown"})
LINK_KINDS = frozenset({"public", "private", "public_topic", "private_topic", "none"})
CONTACT_ROUTES = frozenset({"username", "user_id", "openmessage", "callback", "none"})
REACHABILITY = frozenset({"username", "resolvable", "id_only", "unreachable"})
VERIFY_STATUSES = frozenset(
    {"unknown", "ok", "min", "not_found", "privacy", "forbidden", "flood", "error"}
)
CHAT_ROLES = frozenset({"creator", "admin", "member", "left", "banned", "none", "unknown"})

# regex اسم المستخدم الحرفي من مواصفة المالك (الخطوة 2)
_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
GENERAL_TOPIC_ID = 1  # موضوع General في المنتديات — لا يُضاف للرابط


# ═══════════════════════════════════════════════════════════════════════
# دوال نقية (بلا DB) — قابلة للاستيراد والاختبار مباشرة
# ═══════════════════════════════════════════════════════════════════════
def clean_username(value: Any) -> str:
    """@x / ' x ' → x — بلا @ ولا مسافات (لا تحقق شكلي)."""
    try:
        return str(value or "").strip().lstrip("@").strip()
    except Exception:
        return ""


def is_valid_username(value: Any) -> bool:
    return bool(_USERNAME_RE.match(clean_username(value)))


def internal_chat_id(chat_id: Any) -> Optional[int]:
    """-1001234567890 → 1234567890 (للسوبرجروب/القناة). غير ذلك → None."""
    try:
        s = str(int(chat_id))
    except Exception:
        return None
    if s.startswith("-100") and s[4:].isdigit() and int(s[4:]) > 0:
        return int(s[4:])
    return None


def classify_chat_kind(
    chat_id: Any,
    *,
    is_megagroup: Optional[bool] = None,
    is_broadcast: Optional[bool] = None,
    is_gigagroup: Optional[bool] = None,
    is_forum: Optional[bool] = None,
) -> str:
    """نوع المحادثة من أعلام Telethon (Channel.megagroup/broadcast/gigagroup/forum).
    القروب العادي القديم (بلا -100) لا يملك روابط رسائل إطلاقاً."""
    if internal_chat_id(chat_id) is None:
        return "basic_group"
    if is_forum:
        return "forum"
    if is_gigagroup:
        return "gigagroup"
    if is_megagroup:
        return "supergroup"
    if is_broadcast:
        return "channel"
    return "supergroup" if any(
        v is not None for v in (is_megagroup, is_broadcast, is_gigagroup, is_forum)
    ) else "unknown"


def link_kind_for(
    chat_id: Any, username: Any = None, topic_id: Any = None, message_id: Any = None
) -> str:
    """نوع رابط الرسالة المتوقع — public/private/*_topic/none (للتخزين واللوغ فقط)."""
    try:
        mid = int(message_id) if message_id is not None else 1
    except Exception:
        mid = 0
    if mid <= 0:
        return "none"
    try:
        topic = int(topic_id or 0)
    except Exception:
        topic = 0
    with_topic = topic > GENERAL_TOPIC_ID
    if is_valid_username(username):
        return "public_topic" if with_topic else "public"
    if internal_chat_id(chat_id) is not None:
        return "private_topic" if with_topic else "private"
    return "none"


def _norm_enum(value: Any, allowed: frozenset, default: str = "unknown") -> str:
    v = str(value or "").strip().lower()
    return v if v in allowed else default


def _b(value: Any) -> Optional[int]:
    if value is None:
        return None
    return 1 if value else 0


def _f(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except Exception:
        return None


def _i(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except Exception:
        return None


def _t(value: Any, limit: int = 500) -> Optional[str]:
    if value is None:
        return None
    return str(value).strip()[:limit]


def normalize_usernames(raw: Any, primary: Any = None) -> List[Dict[str, Any]]:
    """يحوّل أي شكل (list[str] / list[dict] / list[Username] / JSON نص) إلى
    [{username, active, editable}] بلا تكرار (غير حساس للحالة) والأساسي أولاً."""
    items: List[Any] = []
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "ignore")
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            try:
                items = list(json.loads(s))
            except Exception:
                items = []
        elif s:
            items = [s]
    elif isinstance(raw, dict):
        items = [raw]
    elif isinstance(raw, Iterable):
        items = list(raw)
    out: List[Dict[str, Any]] = []
    seen = set()

    def _push(name: Any, active: Any = True, editable: Any = False) -> None:
        u = clean_username(name)
        if not u or u.lower() in seen:
            return
        seen.add(u.lower())
        out.append({"username": u, "active": bool(active), "editable": bool(editable)})

    pri = clean_username(primary)
    if pri:
        _push(pri, True, True)
    for it in items:
        if isinstance(it, dict):
            _push(it.get("username"), it.get("active", True), it.get("editable", False))
        elif isinstance(it, str):
            _push(it)
        else:  # كائن Telethon Username(username, editable, active)
            _push(
                getattr(it, "username", None),
                getattr(it, "active", True),
                getattr(it, "editable", False),
            )
    return out


# ═══════════════════════════════════════════════════════════════════════
# الأعمدة الإضافية (ALTER … ADD COLUMN idempotent)
# ═══════════════════════════════════════════════════════════════════════
_SENDER_CONTACT_V176_COLUMNS = [
    ("sender_type", "TEXT DEFAULT ''"),
    ("sender_chat_id", "BIGINT"),
    ("reachability", "TEXT DEFAULT ''"),
    ("preferred_route", "TEXT DEFAULT ''"),
    ("reachability_checked_at", "DOUBLE PRECISION"),
    ("primary_username_active", "INTEGER"),
    ("usernames_checked_at", "DOUBLE PRECISION"),
    ("first_seen_chat_id", "BIGINT"),
    ("access_hash_is_min", "INTEGER DEFAULT 0"),
    ("deleted_checked_at", "DOUBLE PRECISION"),
    ("profile_source_kind", "TEXT DEFAULT ''"),
    ("profile_observed_at", "DOUBLE PRECISION"),
]

_SENDER_ACCESS_V176_COLUMNS = [
    ("is_min", "INTEGER DEFAULT 0"),
    ("is_contact", "INTEGER DEFAULT 0"),
    ("is_mutual_contact", "INTEGER DEFAULT 0"),
    ("source_kind", "TEXT DEFAULT ''"),
    ("seen_in_chat_id", "BIGINT"),
    ("last_verified_at", "DOUBLE PRECISION"),
    ("verify_status", "TEXT DEFAULT ''"),
    ("verify_error_class", "TEXT DEFAULT ''"),
]

_ALERT_V176_COLUMNS = [
    ("sender_type", "TEXT DEFAULT ''"),
    ("sender_chat_id", "BIGINT"),
    ("contact_route", "TEXT DEFAULT ''"),
    ("contact_candidates_json", "TEXT DEFAULT ''"),
    ("msg_link_kind", "TEXT DEFAULT ''"),
    ("msg_link_fallback", "TEXT DEFAULT ''"),
    ("group_link_fallback", "TEXT DEFAULT ''"),
    ("chat_kind", "TEXT DEFAULT ''"),
    ("topic_title", "TEXT DEFAULT ''"),
    ("link_builder_version", "TEXT DEFAULT ''"),
]

_ALERT_DELIVERY_V176_COLUMNS = [
    ("contact_route", "TEXT DEFAULT ''"),
    ("contact_error_class", "TEXT DEFAULT ''"),
    ("link_kind", "TEXT DEFAULT ''"),
    ("link_used", "TEXT DEFAULT ''"),
]

_GROUP_MESSAGES_V176_COLUMNS = [
    ("topic_id", "BIGINT"),
    ("thread_top_id", "BIGINT"),
    ("sender_chat_id", "BIGINT"),
    ("link_kind", "TEXT DEFAULT ''"),
]

_V176_COLUMN_PLAN = (
    ("sender_contacts", _SENDER_CONTACT_V176_COLUMNS),
    ("sender_access", _SENDER_ACCESS_V176_COLUMNS),
    ("alerts", _ALERT_V176_COLUMNS),
    ("alert_deliveries", _ALERT_DELIVERY_V176_COLUMNS),
    ("group_messages", _GROUP_MESSAGES_V176_COLUMNS),
)

# ═══════════════════════════════════════════════════════════════════════
# الجداول الجديدة (SQL موحّد للمحركين)
# ═══════════════════════════════════════════════════════════════════════
_V176_TABLES: Tuple[str, ...] = (
    # أسماء المستخدمين الحالية لكل مرسل (قد يملك عدة — Collectible) + حالة التحقق
    """CREATE TABLE IF NOT EXISTS sender_usernames (
        user_id BIGINT NOT NULL,
        username_lc TEXT NOT NULL,
        username TEXT NOT NULL,
        is_active INTEGER DEFAULT 1,
        is_editable INTEGER DEFAULT 0,
        is_primary INTEGER DEFAULT 0,
        shape_valid INTEGER DEFAULT 1,
        first_seen_at DOUBLE PRECISION,
        last_seen_at DOUBLE PRECISION,
        last_verified_at DOUBLE PRECISION,
        source_kind TEXT DEFAULT '',
        source_account TEXT DEFAULT '',
        PRIMARY KEY (user_id, username_lc)
    )""",
    # صحة كل مسار مراسلة لكل مرسل — يحل محل الذاكرة السلبية المؤقتة في RAM
    """CREATE TABLE IF NOT EXISTS sender_route_health (
        sender_id BIGINT NOT NULL,
        route TEXT NOT NULL,
        ok_count INTEGER DEFAULT 0,
        fail_count INTEGER DEFAULT 0,
        consecutive_fail INTEGER DEFAULT 0,
        last_ok_at DOUBLE PRECISION,
        last_fail_at DOUBLE PRECISION,
        last_error_class TEXT DEFAULT '',
        blocked_until DOUBLE PRECISION,
        updated_at DOUBLE PRECISION,
        PRIMARY KEY (sender_id, route)
    )""",
    # البروفايل القانوني للمحادثة (يشمل غير المرصودة) — sources يبقى مرآة
    """CREATE TABLE IF NOT EXISTS chat_profiles (
        chat_id BIGINT PRIMARY KEY,
        internal_id BIGINT,
        chat_kind TEXT DEFAULT '',
        title TEXT DEFAULT '',
        username TEXT DEFAULT '',
        usernames_json TEXT DEFAULT '',
        is_public INTEGER,
        is_forum INTEGER,
        is_megagroup INTEGER,
        is_broadcast INTEGER,
        is_gigagroup INTEGER,
        join_request INTEGER,
        linked_chat_id BIGINT,
        member_count INTEGER,
        invite_link TEXT DEFAULT '',
        invite_checked_at DOUBLE PRECISION,
        message_link_capable INTEGER DEFAULT 0,
        default_link_kind TEXT DEFAULT '',
        source_kind TEXT DEFAULT '',
        source_account TEXT DEFAULT '',
        observed_at DOUBLE PRECISION,
        updated_at DOUBLE PRECISION
    )""",
    # وصول كل حساب مرصود لكل محادثة (access_hash + الدور + حالة التحقق)
    """CREATE TABLE IF NOT EXISTS chat_access (
        chat_id BIGINT NOT NULL,
        account_name TEXT NOT NULL,
        access_hash BIGINT,
        role TEXT DEFAULT 'unknown',
        is_member INTEGER,
        can_read INTEGER,
        joined_at DOUBLE PRECISION,
        last_verified_at DOUBLE PRECISION,
        verify_status TEXT DEFAULT '',
        verify_error_class TEXT DEFAULT '',
        source_kind TEXT DEFAULT '',
        updated_at DOUBLE PRECISION,
        PRIMARY KEY (chat_id, account_name)
    )""",
    # مواضيع المنتديات (topic_id → العنوان/الحالة) — رابط الرسالة داخل الموضوع
    """CREATE TABLE IF NOT EXISTS chat_topics (
        chat_id BIGINT NOT NULL,
        topic_id BIGINT NOT NULL,
        title TEXT DEFAULT '',
        is_general INTEGER DEFAULT 0,
        is_closed INTEGER,
        is_hidden INTEGER,
        icon_emoji_id TEXT DEFAULT '',
        source_kind TEXT DEFAULT '',
        updated_at DOUBLE PRECISION,
        PRIMARY KEY (chat_id, topic_id)
    )""",
)

_V176_INDEXES: Tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_sender_usernames_lc ON sender_usernames (username_lc)",
    "CREATE INDEX IF NOT EXISTS idx_sender_usernames_active ON sender_usernames (user_id, is_active)",
    "CREATE INDEX IF NOT EXISTS idx_route_health_blocked ON sender_route_health (blocked_until)",
    "CREATE INDEX IF NOT EXISTS idx_chat_profiles_username ON chat_profiles (username)",
    "CREATE INDEX IF NOT EXISTS idx_chat_access_account ON chat_access (account_name, is_member)",
    "CREATE INDEX IF NOT EXISTS idx_sender_access_verify ON sender_access (verify_status, last_verified_at)",
    "CREATE INDEX IF NOT EXISTS idx_alerts_contact_route ON alerts (contact_route)",
)

# أعمدة مسموحة للتحديث الجزئي (قائمة بيضاء — لا SQL من مدخلات)
_ALLOWED_CONTACT_EXTRAS = frozenset(c for c, _ in _SENDER_CONTACT_V176_COLUMNS)
_ALLOWED_ALERT_FIELDS = frozenset(c for c, _ in _ALERT_V176_COLUMNS)
_ALLOWED_DELIVERY_FIELDS = frozenset(c for c, _ in _ALERT_DELIVERY_V176_COLUMNS)
_ALLOWED_GROUP_MSG_FIELDS = frozenset(c for c, _ in _GROUP_MESSAGES_V176_COLUMNS)

# ترتيب المسارات الافتراضي (الأفضل أولاً) — يطابق ترتيب مواصفة المالك المحدّث
_DEFAULT_ROUTE_ORDER = ("username", "user_id", "openmessage", "callback")
_BLOCK_AFTER_CONSECUTIVE_FAILS = 2
_DEFAULT_BLOCK_SECONDS = 6 * 3600


class LinkAccessMixin:
    """يفترض وجود: db_type, _execute, _fetchone, _fetchall, _commit (من EnhancedDatabase)."""

    # ─── مساعدات داخلية ────────────────────────────────────────────────
    async def _v176_columns(self, table: str) -> set:
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                (table,),
            )
            return {r["column_name"] for r in rows}
        rows = await self._fetchall(f"PRAGMA table_info({table})", ())
        return {r["name"] for r in rows}

    async def _v176_upsert(self, table: str, pk: Tuple[str, ...], row: Dict[str, Any]) -> None:
        cols = list(row.keys())
        placeholders = ", ".join(["?"] * len(cols))
        updates = [c for c in cols if c not in pk]
        set_clause = ", ".join(f"{c} = excluded.{c}" for c in updates)
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT ({', '.join(pk)}) DO "
            + (f"UPDATE SET {set_clause}" if set_clause else "NOTHING")
        )
        await self._execute(sql, tuple(row[c] for c in cols))
        await self._commit()

    async def _v176_update(
        self, table: str, where: Dict[str, Any], fields: Dict[str, Any], allowed: frozenset
    ) -> bool:
        sets = [(k, v) for k, v in fields.items() if k in allowed and v is not None]
        if not sets or not where:
            return False
        sql = (
            f"UPDATE {table} SET " + ", ".join(f"{k} = ?" for k, _ in sets)
            + " WHERE " + " AND ".join(f"{k} = ?" for k in where)
        )
        n = await self._execute_affected(sql, tuple(v for _, v in sets) + tuple(where.values()))
        await self._commit()
        return n > 0

    # ─── الهجرة (تُستدعى من connect() بعد _migrate_panel_auth) ─────────
    async def _migrate_link_access_v176(self) -> None:
        """v17.6 — idempotent على المحركين، إضافية فقط (لا حذف ولا تغيير دلالات)."""
        added = 0
        for stmt in _V176_TABLES:
            try:
                await self._execute(stmt)
            except Exception as e:
                logger.warning(f"v17.6 table skipped: {type(e).__name__}: {str(e)[:120]}")
        await self._commit()
        for table, columns in _V176_COLUMN_PLAN:
            try:
                existing = await self._v176_columns(table)
            except Exception as e:
                logger.warning(f"v17.6 inspect {table} skipped: {type(e).__name__}: {str(e)[:120]}")
                continue
            if not existing:  # الجدول غير موجود (مثلاً group_messages على نسخة قديمة)
                continue
            for name, decl in columns:
                if name in existing:
                    continue
                try:
                    if self.db_type == "postgresql":
                        await self._execute(
                            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}"
                        )
                    else:
                        await self._execute(
                            f"ALTER TABLE {table} ADD COLUMN {name} "
                            f"{decl.replace('DOUBLE PRECISION', 'REAL')}"
                        )
                    added += 1
                except Exception as e:
                    logger.warning(
                        f"v17.6 column {table}.{name} skipped: "
                        f"{type(e).__name__}: {str(e)[:120]}"
                    )
        for stmt in _V176_INDEXES:
            try:
                await self._execute(stmt)
            except Exception as e:
                logger.debug(f"v17.6 index skipped: {type(e).__name__}: {str(e)[:120]}")
        await self._commit()
        logger.info(
            f"Database migration v{LINK_ACCESS_SCHEMA_VERSION}: link-access layer "
            f"(+{added} columns, {len(_V176_TABLES)} tables)"
        )

    # ═══════════════════════════════════════════════════════════════════
    # المرسل — أسماء المستخدمين
    # ═══════════════════════════════════════════════════════════════════
    async def upsert_sender_usernames(
        self,
        user_id: int,
        usernames: Any,
        *,
        primary: Any = None,
        complete: bool = True,
        source_kind: str = "mtproto_client",
        source_account: str = "",
        observed_at: Optional[float] = None,
    ) -> int:
        """يسجّل أسماء المستخدم الحالية للمرسل. complete=True تعني أن القائمة هي
        المجموعة الكاملة الحالية → ما غاب عنها يُعلَّم is_active=0 (لا يُحذف).
        يرجع عدد الأسماء المسجّلة."""
        try:
            uid = int(user_id)
            if uid <= 0:
                return 0
            items = normalize_usernames(usernames, primary=primary)
            if not items:
                return 0
            now = float(observed_at or time.time())
            kind = _norm_enum(source_kind, SOURCE_KINDS, "mtproto_client")
            first_active = next((x["username"].lower() for x in items if x["active"]), "")
            pri = clean_username(primary).lower() or first_active
            existing = {
                r["username_lc"]: r
                for r in await self._fetchall(
                    "SELECT username_lc, first_seen_at FROM sender_usernames WHERE user_id = ?",
                    (uid,),
                )
            }
            for it in items:
                lc = it["username"].lower()
                await self._v176_upsert(
                    "sender_usernames",
                    ("user_id", "username_lc"),
                    {
                        "user_id": uid,
                        "username_lc": lc,
                        "username": it["username"][:64],
                        "is_active": 1 if it["active"] else 0,
                        "is_editable": 1 if it["editable"] else 0,
                        "is_primary": 1 if lc == pri and it["active"] else 0,
                        "shape_valid": 1 if is_valid_username(it["username"]) else 0,
                        "first_seen_at": (existing.get(lc) or {}).get("first_seen_at") or now,
                        "last_seen_at": now,
                        "last_verified_at": now,
                        "source_kind": kind,
                        "source_account": str(source_account or "")[:64],
                    },
                )
            if complete:
                keep = {x["username"].lower() for x in items}
                for lc in existing:
                    if lc not in keep:
                        await self._execute(
                            "UPDATE sender_usernames SET is_active = 0, is_primary = 0, "
                            "last_seen_at = ? WHERE user_id = ? AND username_lc = ?",
                            (now, uid, lc),
                        )
                await self._commit()
            await self._v176_update(
                "sender_contacts",
                {"sender_id": uid},
                {
                    "usernames_checked_at": now,
                    "primary_username_active": 1 if first_active else 0,
                },
                _ALLOWED_CONTACT_EXTRAS,
            )
            return len(items)
        except Exception as e:
            logger.debug(f"upsert_sender_usernames skipped: {type(e).__name__}: {str(e)[:120]}")
            return 0

    async def get_sender_usernames(
        self, user_id: int, *, active_only: bool = True, valid_only: bool = True
    ) -> List[str]:
        """الأساسي أولاً ثم الأحدث رؤية. valid_only يطبّق regex المواصفة."""
        try:
            sql = "SELECT username, is_active, shape_valid FROM sender_usernames WHERE user_id = ?"
            if active_only:
                sql += " AND is_active = 1"
            if valid_only:
                sql += " AND shape_valid = 1"
            sql += " ORDER BY is_primary DESC, last_seen_at DESC"
            return [r["username"] for r in await self._fetchall(sql, (int(user_id),))]
        except Exception:
            return []

    async def resolve_sender_username(self, sender_id: int) -> Optional[Dict[str, Any]]:
        """أفضل اسم مستخدم معروف بترتيب الثقة — مع المصدر ومستوى الثقة.
        high   = تحقق API حديث (sender_usernames نشط)
        medium = مسجّل في sender_contacts (قد يكون قديماً)
        low    = من تاريخ التنبيهات/التغييرات (قد يكون تغيّر) — لا يُعتمد وحده."""
        try:
            sid = int(sender_id)
            if sid <= 0:
                return None
            names = await self.get_sender_usernames(sid)
            if names:
                return {"username": names[0], "source": "sender_usernames", "confidence": "high"}
            row = await self.get_sender_contact(sid)
            if row and is_valid_username(row.get("username")):
                return {
                    "username": clean_username(row["username"]),
                    "source": "sender_contacts",
                    "confidence": "medium",
                }
            a = await self._fetchone(
                "SELECT sender_username FROM alerts WHERE sender_id = ? AND "
                "sender_username IS NOT NULL AND sender_username <> '' "
                "ORDER BY timestamp DESC LIMIT 1",
                (sid,),
            )
            if a and is_valid_username(a.get("sender_username")):
                return {
                    "username": clean_username(a["sender_username"]),
                    "source": "alerts",
                    "confidence": "low",
                }
            h = await self._fetchone(
                "SELECT username FROM telegram_usernames_history WHERE user_id = ? "
                "ORDER BY changed_at DESC LIMIT 1",
                (sid,),
            )
            if h and is_valid_username(h.get("username")):
                return {
                    "username": clean_username(h["username"]),
                    "source": "telegram_usernames_history",
                    "confidence": "low",
                }
            return None
        except Exception as e:
            logger.debug(f"resolve_sender_username skipped: {type(e).__name__}")
            return None

    # ═══════════════════════════════════════════════════════════════════
    # المرسل — access_hash لكل حساب (+ علامة min)
    # ═══════════════════════════════════════════════════════════════════
    async def record_sender_access_detail(
        self,
        sender_id: int,
        account_name: str,
        *,
        access_hash: Optional[int] = None,
        is_min: Optional[bool] = None,
        is_contact: Optional[bool] = None,
        is_mutual_contact: Optional[bool] = None,
        source_kind: str = "mtproto_client",
        seen_in_chat_id: Optional[int] = None,
        verify_status: Optional[str] = None,
        verify_error_class: Optional[str] = None,
        verified: bool = False,
    ) -> bool:
        """يكتب/يحدّث صف (مرسل × حساب) بتفاصيله. قاعدة حرجة (التقرير §4):
        نسخة «min» من access_hash غير صالحة للحل — لا تستبدل أبداً نسخة صالحة
        (is_min=0) موجودة؛ وإن لم توجد صالحة تُخزَّن بعلامة is_min=1."""
        try:
            sid, acc = int(sender_id), str(account_name or "").strip()
            if sid <= 0 or not acc:
                return False
            now = time.time()
            cur = await self._fetchone(
                "SELECT * FROM sender_access WHERE sender_id = ? AND account_name = ?",
                (sid, acc),
            )
            new_hash = int(access_hash) if isinstance(access_hash, int) and access_hash != 0 else None
            min_flag = _b(is_min)
            row: Dict[str, Any] = dict(cur) if cur else {}
            cur_valid = bool(cur and int(cur.get("access_hash") or 0) != 0 and not int(cur.get("is_min") or 0))
            if new_hash is not None:
                if min_flag == 1 and cur_valid:
                    pass  # لا تستبدل صالحاً بـ min
                else:
                    row["access_hash"] = new_hash
                    row["is_min"] = 1 if min_flag == 1 else 0
            if not row.get("access_hash"):
                return False  # NOT NULL — لا صف بلا access_hash
            if is_contact is not None:
                row["is_contact"] = _b(is_contact)
            if is_mutual_contact is not None:
                row["is_mutual_contact"] = _b(is_mutual_contact)
            row["source_kind"] = _norm_enum(source_kind, SOURCE_KINDS, "mtproto_client")
            if seen_in_chat_id is not None:
                row["seen_in_chat_id"] = _i(seen_in_chat_id)
            if verify_status is not None:
                row["verify_status"] = _norm_enum(verify_status, VERIFY_STATUSES)
            if verify_error_class is not None:
                row["verify_error_class"] = _t(verify_error_class, 80)
            if verified:
                row["last_verified_at"] = now
            row["sender_id"], row["account_name"], row["updated_at"] = sid, acc, now
            keep = (
                "sender_id", "account_name", "access_hash", "updated_at", "is_min",
                "is_contact", "is_mutual_contact", "source_kind", "seen_in_chat_id",
                "last_verified_at", "verify_status", "verify_error_class",
            )
            await self._v176_upsert(
                "sender_access", ("sender_id", "account_name"),
                {k: row.get(k) for k in keep if k in row},
            )
            return True
        except Exception as e:
            logger.debug(f"record_sender_access_detail skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_best_access(
        self, sender_id: int, prefer_account: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """أفضل access_hash صالح (غير min) — حساب مفضّل أولاً ثم الأحدث تحققاً.
        يستبعد ما حُكم عليه not_found/forbidden."""
        try:
            rows = await self._fetchall(
                "SELECT * FROM sender_access WHERE sender_id = ? AND access_hash <> 0 "
                "AND COALESCE(is_min, 0) = 0 "
                "AND COALESCE(verify_status, '') NOT IN ('not_found', 'forbidden') "
                "ORDER BY COALESCE(last_verified_at, updated_at) DESC",
                (int(sender_id),),
            )
            if not rows:
                return None
            if prefer_account:
                for r in rows:
                    if r.get("account_name") == prefer_account:
                        return r
            return rows[0]
        except Exception:
            return None

    # ═══════════════════════════════════════════════════════════════════
    # المرسل — صحة مسارات المراسلة (ذاكرة سلبية دائمة)
    # ═══════════════════════════════════════════════════════════════════
    async def record_sender_route_outcome(
        self,
        sender_id: int,
        route: str,
        ok: bool,
        *,
        error_class: str = "",
        block_seconds: Optional[float] = None,
    ) -> bool:
        """يسجّل نتيجة محاولة مسار (username/user_id/openmessage/callback).
        الفشل المتتالي ≥ 2 يحظر المسار لهذا المرسل مؤقتاً (افتراضي 6 ساعات)."""
        try:
            sid = int(sender_id)
            r = str(route or "").strip().lower()
            if sid <= 0 or r not in CONTACT_ROUTES or r == "none":
                return False
            now = time.time()
            cur = await self._fetchone(
                "SELECT * FROM sender_route_health WHERE sender_id = ? AND route = ?", (sid, r)
            ) or {}
            row = {
                "sender_id": sid,
                "route": r,
                "ok_count": int(cur.get("ok_count") or 0),
                "fail_count": int(cur.get("fail_count") or 0),
                "consecutive_fail": int(cur.get("consecutive_fail") or 0),
                "last_ok_at": cur.get("last_ok_at"),
                "last_fail_at": cur.get("last_fail_at"),
                "last_error_class": cur.get("last_error_class") or "",
                "blocked_until": cur.get("blocked_until"),
                "updated_at": now,
            }
            if ok:
                row.update(ok_count=row["ok_count"] + 1, consecutive_fail=0,
                           last_ok_at=now, blocked_until=None)
            else:
                row.update(fail_count=row["fail_count"] + 1,
                           consecutive_fail=row["consecutive_fail"] + 1,
                           last_fail_at=now, last_error_class=str(error_class or "")[:80])
                secs = _DEFAULT_BLOCK_SECONDS if block_seconds is None else float(block_seconds)
                if secs > 0 and row["consecutive_fail"] >= _BLOCK_AFTER_CONSECUTIVE_FAILS:
                    row["blocked_until"] = now + secs
            await self._v176_upsert("sender_route_health", ("sender_id", "route"), row)
            # v19.6.0: كتابة متزامنة في لقطة الحظر (فحص الإرسال بلا DB)
            try:
                snap = getattr(self, "_route_block_snap", None)
                if snap is not None:
                    bu = _f(row.get("blocked_until"))
                    if bu and bu > now:
                        snap[(sid, r)] = bu
                    else:
                        snap.pop((sid, r), None)
            except Exception:
                pass
            return True
        except Exception as e:
            logger.debug(f"record_sender_route_outcome skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_sender_route_health(self, sender_id: int) -> Dict[str, Dict[str, Any]]:
        try:
            rows = await self._fetchall(
                "SELECT * FROM sender_route_health WHERE sender_id = ?", (int(sender_id),)
            )
            return {r["route"]: r for r in rows}
        except Exception:
            return {}

    async def load_route_block_snapshot(self) -> int:
        """v19.6.0: لقطة المسارات المحظورة حالياً في الذاكرة (المجموعة صغيرة)."""
        now = time.time()
        rows = await self._fetchall(
            "SELECT sender_id, route, blocked_until FROM sender_route_health "
            "WHERE blocked_until > ?", (now,))
        snap: Dict[Tuple[int, str], float] = {}
        for r in rows or []:
            bu = _f(r.get("blocked_until"))
            if bu and bu > now:
                snap[(int(r["sender_id"]), str(r["route"]))] = bu
        self._route_block_snap = snap
        self._route_block_loaded_at = now
        return len(snap)

    def route_blocked_fast(self, sender_id: int, route: str) -> Optional[bool]:
        """v19.6.0: فحص من الذاكرة. None = لا لقطة بعد (المتصل يعود لـ DB).

        التحديث خلفي كل 60 ث (نفس عمر كاش المرسل السابق) + كتابة متزامنة
        عند كل نتيجة مسار في هذه العملية → حداثة مساوية أو أفضل.
        """
        snap = getattr(self, "_route_block_snap", None)
        if snap is None:
            return None
        now = time.time()
        if now - float(getattr(self, "_route_block_loaded_at", 0.0) or 0.0) > 60.0:
            try:
                import hotpath as _hp
                _hp.swr_spawn("route_blocks", self.load_route_block_snapshot)
            except Exception:
                pass
        until = snap.get((int(sender_id), str(route)))
        return bool(until and until > now)

    async def is_sender_route_blocked(self, sender_id: int, route: str) -> bool:
        try:
            row = await self._fetchone(
                "SELECT blocked_until FROM sender_route_health WHERE sender_id = ? AND route = ?",
                (int(sender_id), str(route)),
            )
            until = _f((row or {}).get("blocked_until"))
            return bool(until and until > time.time())
        except Exception:
            return False

    # ═══════════════════════════════════════════════════════════════════
    # المرسل — حقائق الوصول (للاستهلاك من message_context / alert_bot)
    # ═══════════════════════════════════════════════════════════════════
    async def update_sender_contact_extras(self, sender_id: int, **fields: Any) -> bool:
        """تحديث جزئي لأعمدة v17.6 في sender_contacts (قائمة بيضاء)."""
        try:
            f: Dict[str, Any] = {}
            for k, v in fields.items():
                if k not in _ALLOWED_CONTACT_EXTRAS or v is None:
                    continue
                if k == "sender_type":
                    v = _norm_enum(v, SENDER_TYPES)
                elif k == "reachability":
                    v = _norm_enum(v, REACHABILITY)
                elif k == "preferred_route":
                    v = _norm_enum(v, CONTACT_ROUTES, "none")
                elif k == "profile_source_kind":
                    v = _norm_enum(v, SOURCE_KINDS, "mtproto_client")
                elif k in ("sender_chat_id", "first_seen_chat_id"):
                    v = _i(v)
                elif k in ("primary_username_active", "access_hash_is_min"):
                    v = _b(v)
                else:
                    v = _f(v)
                f[k] = v
            return await self._v176_update(
                "sender_contacts", {"sender_id": int(sender_id)}, f, _ALLOWED_CONTACT_EXTRAS
            )
        except Exception:
            return False

    async def get_contact_facts(self, sender_id: int) -> Dict[str, Any]:
        """حقائق مجمّعة عن قابلية الوصول للمرسل — لا روابط (الروابط من message_context).

        الإرجاع:
          reachability: username | resolvable | id_only | unreachable
          route_order : المسارات الصالحة الآن بالترتيب (المحظورة مستبعدة)
          usernames   : أسماء نشطة صالحة (الأساسي أولاً)
          has_valid_access_hash / access_accounts / blocked_routes / sender_type / deleted"""
        facts: Dict[str, Any] = {
            "sender_id": 0, "reachability": "unreachable", "route_order": ["none"],
            "usernames": [], "has_valid_access_hash": False, "access_accounts": [],
            "blocked_routes": [], "sender_type": "unknown", "deleted": False,
        }
        try:
            sid = int(sender_id)
            facts["sender_id"] = sid
            if sid <= 0:
                return facts
            contact = await self.get_sender_contact(sid) or {}
            stype = _norm_enum(contact.get("sender_type"), SENDER_TYPES, "unknown")
            deleted = bool(contact.get("is_deleted")) or stype == "deleted"
            if stype == "unknown" and contact.get("is_bot"):
                stype = "bot"
            facts.update(sender_type=stype, deleted=deleted)
            health = await self.get_sender_route_health(sid)
            now = time.time()
            blocked = [
                r for r, h in health.items()
                if _f(h.get("blocked_until")) and _f(h.get("blocked_until")) > now
            ]
            facts["blocked_routes"] = sorted(blocked)
            names = await self.get_sender_usernames(sid)
            if not names and is_valid_username(contact.get("username")):
                names = [clean_username(contact["username"])]
            facts["usernames"] = names
            hashes = await self._fetchall(
                "SELECT account_name FROM sender_access WHERE sender_id = ? AND access_hash <> 0 "
                "AND COALESCE(is_min, 0) = 0 "
                "AND COALESCE(verify_status, '') NOT IN ('not_found', 'forbidden')",
                (sid,),
            )
            facts["access_accounts"] = [h["account_name"] for h in hashes]
            facts["has_valid_access_hash"] = bool(hashes)
            if deleted or stype in ("channel", "anonymous_admin"):
                facts["reachability"], facts["route_order"] = "unreachable", ["callback"] if not deleted else ["none"]
                return facts
            if names:
                reach = "username"
            elif hashes:
                reach = "resolvable"
            else:
                reach = "id_only"
            facts["reachability"] = reach
            order = [r for r in _DEFAULT_ROUTE_ORDER if r not in blocked]
            if reach != "username":
                order = [r for r in order if r != "username"]
            facts["route_order"] = order or ["callback"]
            return facts
        except Exception as e:
            logger.debug(f"get_contact_facts skipped: {type(e).__name__}: {str(e)[:120]}")
            return facts

    async def refresh_sender_reachability(self, sender_id: int) -> Optional[Dict[str, Any]]:
        """يحسب get_contact_facts ويخزّن reachability/preferred_route في sender_contacts."""
        try:
            facts = await self.get_contact_facts(sender_id)
            first = (facts.get("route_order") or ["none"])[0]
            await self.update_sender_contact_extras(
                int(sender_id),
                reachability=facts["reachability"],
                preferred_route=first,
                reachability_checked_at=time.time(),
            )
            return facts
        except Exception:
            return None

    async def _v176_after_contact_upsert(self, data: Dict[str, Any]) -> None:
        """يُستدعى من upsert_sender_contact (hook) — صفر تغيير على نقاط الاستدعاء."""
        sid = _i(data.get("sender_id")) or 0
        if sid <= 0:
            return
        acct = str(data.get("owner_account") or "")
        usernames = data.get("usernames")
        if usernames or data.get("username"):
            await self.upsert_sender_usernames(
                sid, usernames or [], primary=data.get("username"),
                complete=bool(usernames), source_account=acct,
                source_kind=str(data.get("source_kind") or "mtproto_client"),
            )
        extras: Dict[str, Any] = {}
        for k in ("sender_type", "sender_chat_id", "profile_source_kind"):
            if data.get(k) is not None:
                extras[k] = data[k]
        extras.setdefault("profile_source_kind", str(data.get("source_kind") or "mtproto_client"))
        extras["profile_observed_at"] = time.time()
        if data.get("is_deleted") is not None:
            extras["deleted_checked_at"] = time.time()
        await self.update_sender_contact_extras(sid, **extras)
        if data.get("chat_id") is not None:
            await self._execute_affected(
                "UPDATE sender_contacts SET first_seen_chat_id = ? "
                "WHERE sender_id = ? AND first_seen_chat_id IS NULL",
                (_i(data.get("chat_id")), sid),
            )
            await self._commit()

    # ═══════════════════════════════════════════════════════════════════
    # المحادثة — البروفايل والوصول والمواضيع
    # ═══════════════════════════════════════════════════════════════════
    async def upsert_chat_profile(
        self,
        chat_id: int,
        *,
        title: Optional[str] = None,
        username: Optional[str] = None,
        usernames: Any = None,
        is_public: Optional[bool] = None,
        is_forum: Optional[bool] = None,
        is_megagroup: Optional[bool] = None,
        is_broadcast: Optional[bool] = None,
        is_gigagroup: Optional[bool] = None,
        join_request: Optional[bool] = None,
        linked_chat_id: Optional[int] = None,
        member_count: Optional[int] = None,
        invite_link: Optional[str] = None,
        invite_checked_at: Optional[float] = None,
        source_kind: str = "mtproto_client",
        source_account: str = "",
    ) -> bool:
        """دمج (COALESCE) — لا تمسح قيمة معروفة بـ None. يحسب تلقائياً:
        internal_id, chat_kind, message_link_capable, default_link_kind.
        يعكس username/is_public/invite_link على sources عبر update_chat_profile القائم."""
        try:
            cid = int(chat_id)
            now = time.time()
            cur = await self._fetchone("SELECT * FROM chat_profiles WHERE chat_id = ?", (cid,)) or {}

            def pick(new: Any, key: str) -> Any:
                return new if new is not None else cur.get(key)

            uname = clean_username(username) if username is not None else None
            if uname is not None and uname and not is_valid_username(uname):
                uname = ""  # شكل غير صالح لا يُعتمد (لا تخمين)
            names = normalize_usernames(usernames, primary=uname) if usernames is not None else None
            uname_final = (
                uname if uname else (
                    next((x["username"] for x in (names or []) if x["active"] and is_valid_username(x["username"])), None)
                )
            )
            username_val = uname_final if uname_final is not None else (cur.get("username") or "")
            if is_public is None and uname_final:
                is_public = True
            flags = {
                "is_forum": _b(pick(is_forum, "is_forum")),
                "is_megagroup": _b(pick(is_megagroup, "is_megagroup")),
                "is_broadcast": _b(pick(is_broadcast, "is_broadcast")),
                "is_gigagroup": _b(pick(is_gigagroup, "is_gigagroup")),
            }
            kind = classify_chat_kind(
                cid,
                is_megagroup=None if flags["is_megagroup"] is None else bool(flags["is_megagroup"]),
                is_broadcast=None if flags["is_broadcast"] is None else bool(flags["is_broadcast"]),
                is_gigagroup=None if flags["is_gigagroup"] is None else bool(flags["is_gigagroup"]),
                is_forum=None if flags["is_forum"] is None else bool(flags["is_forum"]),
            )
            internal = internal_chat_id(cid)
            row: Dict[str, Any] = {
                "chat_id": cid,
                "internal_id": internal,
                "chat_kind": kind,
                "title": _t(title, 255) if title is not None else (cur.get("title") or ""),
                "username": username_val,
                "usernames_json": (
                    json.dumps(names, ensure_ascii=False) if names is not None
                    else (cur.get("usernames_json") or "")
                ),
                "is_public": _b(pick(is_public, "is_public")),
                **flags,
                "join_request": _b(pick(join_request, "join_request")),
                "linked_chat_id": _i(pick(linked_chat_id, "linked_chat_id")),
                "member_count": _i(pick(member_count, "member_count")),
                "invite_link": _t(invite_link, 500) if invite_link is not None else (cur.get("invite_link") or ""),
                "invite_checked_at": _f(pick(invite_checked_at, "invite_checked_at")),
                "message_link_capable": 1 if internal is not None else 0,
                "default_link_kind": link_kind_for(cid, username_val),
                "source_kind": _norm_enum(source_kind, SOURCE_KINDS, "mtproto_client"),
                "source_account": str(source_account or cur.get("source_account") or "")[:64],
                "observed_at": now,
                "updated_at": now,
            }
            await self._v176_upsert("chat_profiles", ("chat_id",), row)
            try:  # مرآة sources (تحديث فقط — لا يُنشئ صفاً)
                await self.update_chat_profile(
                    cid,
                    chat_username=username_val or None,
                    is_public=None if row["is_public"] is None else bool(row["is_public"]),
                    invite_link=row["invite_link"] or None,
                    invite_checked_at=row["invite_checked_at"],
                )
            except Exception:
                pass
            return True
        except Exception as e:
            logger.debug(f"upsert_chat_profile skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_chat_profile(self, chat_id: int) -> Optional[Dict[str, Any]]:
        try:
            return await self._fetchone("SELECT * FROM chat_profiles WHERE chat_id = ?", (int(chat_id),))
        except Exception:
            return None

    async def resolve_chat_username(self, chat_id: int) -> Optional[Dict[str, Any]]:
        """أفضل اسم مستخدم معروف للمحادثة (يجعل رابط t.me/<u>/<id> متاحاً عند فشل الحل الحي):
        chat_profiles → sources → group_memberships → alerts. يحترم is_public=0 الصريح."""
        try:
            cid = int(chat_id)
            prof = await self.get_chat_profile(cid)
            if prof:
                if is_valid_username(prof.get("username")):
                    return {"username": clean_username(prof["username"]),
                            "source": "chat_profiles", "confidence": "high"}
                if prof.get("is_public") == 0 and not prof.get("username"):
                    return None  # محقَّق أنها خاصة
            src = await self._fetchone("SELECT username FROM sources WHERE chat_id = ?", (cid,))
            if src and is_valid_username(src.get("username")):
                return {"username": clean_username(src["username"]),
                        "source": "sources", "confidence": "medium"}
            gm = await self._fetchone(
                "SELECT chat_username FROM group_memberships WHERE chat_id = ? AND "
                "chat_username IS NOT NULL AND chat_username <> '' "
                "ORDER BY updated_at DESC LIMIT 1", (cid,),
            )
            if gm and is_valid_username(gm.get("chat_username")):
                return {"username": clean_username(gm["chat_username"]),
                        "source": "group_memberships", "confidence": "medium"}
            al = await self._fetchone(
                "SELECT chat_username FROM alerts WHERE chat_id = ? AND "
                "chat_username IS NOT NULL AND chat_username <> '' "
                "ORDER BY timestamp DESC LIMIT 1", (cid,),
            )
            if al and is_valid_username(al.get("chat_username")):
                return {"username": clean_username(al["chat_username"]),
                        "source": "alerts", "confidence": "low"}
            return None
        except Exception:
            return None

    async def upsert_chat_topic(
        self,
        chat_id: int,
        topic_id: int,
        *,
        title: Optional[str] = None,
        is_closed: Optional[bool] = None,
        is_hidden: Optional[bool] = None,
        icon_emoji_id: Optional[Any] = None,
        source_kind: str = "mtproto_client",
    ) -> bool:
        try:
            cid, tid = int(chat_id), int(topic_id)
            if tid <= 0:
                return False
            cur = await self._fetchone(
                "SELECT * FROM chat_topics WHERE chat_id = ? AND topic_id = ?", (cid, tid)
            ) or {}
            await self._v176_upsert(
                "chat_topics", ("chat_id", "topic_id"),
                {
                    "chat_id": cid, "topic_id": tid,
                    "title": _t(title, 255) if title is not None else (cur.get("title") or ""),
                    "is_general": 1 if tid == GENERAL_TOPIC_ID else 0,
                    "is_closed": _b(is_closed) if is_closed is not None else cur.get("is_closed"),
                    "is_hidden": _b(is_hidden) if is_hidden is not None else cur.get("is_hidden"),
                    "icon_emoji_id": str(icon_emoji_id) if icon_emoji_id is not None else (cur.get("icon_emoji_id") or ""),
                    "source_kind": _norm_enum(source_kind, SOURCE_KINDS, "mtproto_client"),
                    "updated_at": time.time(),
                },
            )
            return True
        except Exception as e:
            logger.debug(f"upsert_chat_topic skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_chat_topic(self, chat_id: int, topic_id: int) -> Optional[Dict[str, Any]]:
        try:
            return await self._fetchone(
                "SELECT * FROM chat_topics WHERE chat_id = ? AND topic_id = ?",
                (int(chat_id), int(topic_id)),
            )
        except Exception:
            return None

    async def record_chat_access(
        self,
        chat_id: int,
        account_name: str,
        *,
        access_hash: Optional[int] = None,
        role: Optional[str] = None,
        is_member: Optional[bool] = None,
        can_read: Optional[bool] = None,
        joined_at: Optional[float] = None,
        verify_status: Optional[str] = None,
        verify_error_class: Optional[str] = None,
        source_kind: str = "mtproto_client",
        verified: bool = False,
    ) -> bool:
        try:
            cid, acc = int(chat_id), str(account_name or "").strip()
            if not acc:
                return False
            now = time.time()
            cur = await self._fetchone(
                "SELECT * FROM chat_access WHERE chat_id = ? AND account_name = ?", (cid, acc)
            ) or {}
            row = {
                "chat_id": cid,
                "account_name": acc,
                "access_hash": (int(access_hash) if isinstance(access_hash, int) and access_hash else cur.get("access_hash")),
                "role": _norm_enum(role, CHAT_ROLES) if role is not None else (cur.get("role") or "unknown"),
                "is_member": _b(is_member) if is_member is not None else cur.get("is_member"),
                "can_read": _b(can_read) if can_read is not None else cur.get("can_read"),
                "joined_at": _f(joined_at) if joined_at is not None else cur.get("joined_at"),
                "last_verified_at": now if verified else cur.get("last_verified_at"),
                "verify_status": _norm_enum(verify_status, VERIFY_STATUSES) if verify_status is not None else (cur.get("verify_status") or ""),
                "verify_error_class": _t(verify_error_class, 80) if verify_error_class is not None else (cur.get("verify_error_class") or ""),
                "source_kind": _norm_enum(source_kind, SOURCE_KINDS, "mtproto_client"),
                "updated_at": now,
            }
            await self._v176_upsert("chat_access", ("chat_id", "account_name"), row)
            return True
        except Exception as e:
            logger.debug(f"record_chat_access skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def list_chat_accounts(self, chat_id: int, *, only_members: bool = True) -> List[Dict[str, Any]]:
        """الحسابات القادرة على قراءة المحادثة (لاختيار حساب جلب/تحقق من الرسالة)."""
        try:
            sql = "SELECT * FROM chat_access WHERE chat_id = ?"
            if only_members:
                sql += " AND COALESCE(is_member, 0) = 1 AND COALESCE(can_read, 1) = 1"
            sql += " ORDER BY COALESCE(last_verified_at, updated_at) DESC"
            return await self._fetchall(sql, (int(chat_id),))
        except Exception:
            return []

    async def get_message_link_facts(
        self, chat_id: int, topic_id: Optional[int] = None, message_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """حقائق بناء رابط الرسالة — لا رابط (الرابط من message_context.build_group_urls)."""
        facts: Dict[str, Any] = {
            "chat_id": 0, "internal_id": None, "username": "", "username_source": "",
            "chat_kind": "unknown", "message_link_capable": False, "is_forum": False,
            "topic_id": 0, "topic_title": "", "link_kind": "none", "member_accounts": 0,
        }
        try:
            cid = int(chat_id)
            facts.update(chat_id=cid, internal_id=internal_chat_id(cid))
            prof = await self.get_chat_profile(cid) or {}
            res = await self.resolve_chat_username(cid)
            uname = (res or {}).get("username", "")
            facts.update(
                username=uname, username_source=(res or {}).get("source", ""),
                chat_kind=prof.get("chat_kind") or classify_chat_kind(cid),
                message_link_capable=bool(facts["internal_id"] or uname),
                is_forum=bool(prof.get("is_forum")),
            )
            tid = _i(topic_id) or 0
            if tid > GENERAL_TOPIC_ID:
                facts["topic_id"] = tid
                topic = await self.get_chat_topic(cid, tid)
                facts["topic_title"] = (topic or {}).get("title", "")
            facts["link_kind"] = link_kind_for(cid, uname, tid, message_id)
            facts["member_accounts"] = len(await self.list_chat_accounts(cid))
            return facts
        except Exception:
            return facts

    # ═══════════════════════════════════════════════════════════════════
    # التنبيهات / التسليم / أرشيف الرسائل — حقول سياق الروابط
    # ═══════════════════════════════════════════════════════════════════
    async def update_alert_link_context(self, message_hash: str, **fields: Any) -> bool:
        """يحفظ على alerts ما استُخدم فعلاً لبناء الأزرار (للتشخيص والإصلاح)."""
        try:
            f: Dict[str, Any] = {}
            for k, v in fields.items():
                if k not in _ALLOWED_ALERT_FIELDS or v is None:
                    continue
                if k == "sender_type":
                    v = _norm_enum(v, SENDER_TYPES)
                elif k == "contact_route":
                    v = _norm_enum(v, CONTACT_ROUTES, "none")
                elif k == "msg_link_kind":
                    v = _norm_enum(v, LINK_KINDS, "none")
                elif k == "chat_kind":
                    v = _norm_enum(v, CHAT_KINDS)
                elif k == "sender_chat_id":
                    v = _i(v)
                elif k == "contact_candidates_json" and not isinstance(v, str):
                    v = json.dumps(list(v), ensure_ascii=False)
                else:
                    v = _t(v, 2000)
                f[k] = v
            return await self._v176_update(
                "alerts", {"message_hash": str(message_hash)}, f, _ALLOWED_ALERT_FIELDS
            )
        except Exception:
            return False

    async def update_alert_delivery_routes(
        self, message_hash: str, attempt_no: Optional[int] = None, **fields: Any
    ) -> bool:
        """يحدّث آخر محاولة تسليم (أو attempt_no) بالمسار المستخدم ونوع الرابط."""
        try:
            if attempt_no is None:
                row = await self._fetchone(
                    "SELECT MAX(attempt_no) AS n FROM alert_deliveries WHERE message_hash = ?",
                    (str(message_hash),),
                )
                attempt_no = _i((row or {}).get("n"))
            if attempt_no is None:
                return False
            f: Dict[str, Any] = {}
            for k, v in fields.items():
                if k not in _ALLOWED_DELIVERY_FIELDS or v is None:
                    continue
                if k == "contact_route":
                    v = _norm_enum(v, CONTACT_ROUTES, "none")
                elif k == "link_kind":
                    v = _norm_enum(v, LINK_KINDS, "none")
                elif k == "link_used":
                    v = v if v in ("primary", "fallback", "none") else "none"
                else:
                    v = _t(v, 80)
                f[k] = v
            return await self._v176_update(
                "alert_deliveries",
                {"message_hash": str(message_hash), "attempt_no": int(attempt_no)},
                f, _ALLOWED_DELIVERY_FIELDS,
            )
        except Exception:
            return False

    async def set_group_message_link_context(self, chat_id: int, message_id: int, **fields: Any) -> bool:
        try:
            f: Dict[str, Any] = {}
            for k, v in fields.items():
                if k not in _ALLOWED_GROUP_MSG_FIELDS or v is None:
                    continue
                f[k] = _norm_enum(v, LINK_KINDS, "none") if k == "link_kind" else _i(v)
            return await self._v176_update(
                "group_messages",
                {"chat_id": int(chat_id), "message_id": int(message_id)},
                f, _ALLOWED_GROUP_MSG_FIELDS,
            )
        except Exception:
            return False

    # ═══════════════════════════════════════════════════════════════════
    # صيانة
    # ═══════════════════════════════════════════════════════════════════
    async def prune_link_access_v176(self, route_health_days: int = 30) -> int:
        """يحذف صفوف sender_route_health القديمة غير المحظورة حالياً — يرجع العدد."""
        try:
            cutoff = time.time() - max(1, int(route_health_days)) * 86400
            n = await self._execute_affected(
                "DELETE FROM sender_route_health WHERE updated_at < ? "
                "AND (blocked_until IS NULL OR blocked_until < ?)",
                (cutoff, time.time()),
            )
            await self._commit()
            return n
        except Exception:
            return 0
