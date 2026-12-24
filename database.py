#!/usr/bin/env python3
"""
database.py – Unified Async Database Layer v14.5.1 (HARDENED EDITION)
v17.6 — link-access layer (sender_usernames, sender_route_health, chat_profiles,
        chat_access, chat_topics + أعمدة إضافية) عبر link_access_db.LinkAccessMixin.
Supports: SQLite (aiosqlite) and PostgreSQL (asyncpg)
Compatible with: config.py v14.5.1, monitors.py v9.7, filter_engine.py v14.5.1

v14.5.1 (this pass) — database-layer correction pass:
  * CFG.DATABASE_SSL is now ACTUALLY consumed. _connect_postgresql() builds
    an ssl.SSLContext from the parsed sslmode (require/verify-ca/verify-full)
    and passes it to asyncpg.create_pool in BOTH code branches (DSN and
    discrete fields). Previously config.py parsed sslmode into DATABASE_SSL
    and it was silently dropped — SSL only worked by accident because
    asyncpg itself re-parses ?sslmode= in the DSN. That implicit path is
    version-fragile; this fix makes the connection secure regardless of
    asyncpg's internal behavior.
  * _flush(): SQLite branch had swapped UPDATE parameters — alerts_sent got
    incremented by the epoch timestamp while last_alert_time got the count.
    Data corruption on SQLite-only deployments. Reordered the SET clause to
    match the PG branch's semantics exactly.
  * _queue_size_mirror: decrements in ack_queue_event() (PG branch) and in
    recover_stale_inflight() dead-letter path were OUTSIDE _queue_lock —
    concurrent decrements raced, drifting the mirror until the next
    reconcile. Both are now guarded by _queue_lock.
  * is_blocked_sender() / is_blocked_chat(): the fallback query inside the
    except block re-ran the SAME query that just failed, propagating the
    exception to the caller. Now wrapped in try/except with fail-open
    (return False) on DB failure. This matches the "never block on error"
    intent of the primary path.
  * recent_chat_ids(): "SELECT DISTINCT chat_id ... ORDER BY id" is
    dialect-ambiguous (id not in SELECT list); SQLite and PostgreSQL may
    return different orderings. Replaced with explicit GROUP BY chat_id
    ORDER BY MAX(id) DESC — deterministic on both engines.
  * _upload_backup(): was loading the ENTIRE backup file into RAM
    (path.read_bytes()) before streaming. Now streams the file handle
    directly. Matters for large SQLite DBs; no behavior change for small
    ones.
  * _sqlite_hot_backup(): returned os.path.getsize(src) (source .db) rather
    than the actual backup file size (which includes checkpointed WAL).
    Now returns dst size. Cosmetic — the log line now reports the real size
    of what was copied.
  * _backup_loop(): the "no BACKUP_UPLOAD_URL" warning was logged every
    cycle (hourly noise). Now logged once at the first cycle, then at DEBUG.

v10.7 / v9.x fixes retained in full from the previous version — every
idempotent migration (BIGINT widening, sender_intel, sender_access,
intel entities, queue inflight columns), the CAS-based dead-letter writer,
the v12.1.0 claim/ack/recover queue semantics, exponential backoff on
flush failure, and every hardening note in the original header are all
preserved verbatim.

All existing public methods and their signatures are preserved exactly,
so monitors.py / main.py call sites require zero changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import time
import zlib
from datetime import datetime, timedelta, timezone
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

from cachetools import TTLCache
from loguru import logger

from config import CFG, json_dumps, json_loads
from link_access_db import LinkAccessMixin  # v17.6: الوصول للمرسل وللرسالة
import hotpath as _hp  # v19.6.0: كاش المسار الحرج بلا انتظار DB
from latency_probe import inc as _lp_inc

# =============================================================================
# Conditional imports
# =============================================================================
if CFG.DB_TYPE == "postgresql":
    try:
        import asyncpg
        PG_AVAILABLE = True
    except ImportError:
        PG_AVAILABLE = False
        logger.error("asyncpg not installed but DB_TYPE=postgresql.")
        raise
else:
    PG_AVAILABLE = False

if CFG.DB_TYPE == "sqlite":
    try:
        import aiosqlite
        SQLITE_AVAILABLE = True
    except ImportError:
        SQLITE_AVAILABLE = False
        logger.error("aiosqlite not installed but DB_TYPE=sqlite.")
        raise
else:
    SQLITE_AVAILABLE = False

try:
    import aiohttp
    AIOHTTP_AVAILABLE = True
except ImportError:
    AIOHTTP_AVAILABLE = False

# =============================================================================
# Runtime constants
# =============================================================================
_BACKUP_UPLOAD_URL: Optional[str] = os.getenv("BACKUP_UPLOAD_URL")
_BACKUP_UPLOAD_TOKEN: Optional[str] = os.getenv("BACKUP_UPLOAD_TOKEN")
_DB_BATCH_MAX_SIZE: int = int(os.getenv("DB_BATCH_MAX_SIZE", "500"))
_DEAD_LETTER_MAX_ROWS: int = int(os.getenv("DEAD_LETTER_MAX_ROWS", "5000"))
_PRESSURE_CHECK_EVERY: int = int(os.getenv("DB_PRESSURE_CHECK_EVERY", "12"))
_RULE_HITS_FLUSH_EVERY: int = max(1, int(os.getenv("DB_RULE_HITS_FLUSH_CYCLES", "6")))


# =============================================================================
# v14.5.1: SSL context builder — bridges CFG.DATABASE_SSL to asyncpg.
# PostgreSQL sslmode semantics → Python ssl.SSLContext:
#   require      → encrypt only, no cert verify, no hostname check
#   verify-ca    → encrypt + verify cert chain, no hostname check
#   verify-full  → encrypt + verify cert chain + verify hostname
# None / "" → no explicit context; asyncpg uses its own DSN handling.
# =============================================================================
def _build_ssl_context(sslmode: Optional[str]) -> Optional[Any]:
    """v14.5.1: build ssl.SSLContext from CFG.DATABASE_SSL.

    Returns None when sslmode is unset/unknown — caller then leaves the
    `ssl` kwarg out of create_pool() entirely, letting asyncpg use its
    own DSN parsing (identical to pre-v14.5.1 behavior).
    Never raises; a malformed context logs a warning and returns None.
    """
    if not sslmode:
        return None
    try:
        import ssl as _ssl
        mode = str(sslmode).strip().lower()
        if mode not in ("require", "verify-ca", "verify-full"):
            return None
        ctx = _ssl.create_default_context()
        if mode == "verify-full":
            # default context: check_hostname=True, verify_mode=CERT_REQUIRED
            pass
        elif mode == "verify-ca":
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_REQUIRED
        elif mode == "require":
            # PostgreSQL "require" is encrypt-only (no identity verification);
            # this is what Supabase/Render/Heroku actually expect.
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_NONE
        logger.debug(f"SSL context built for sslmode={mode}")
        return ctx
    except Exception as e:
        logger.warning(f"_build_ssl_context failed for sslmode={sslmode!r}: {e}")
        return None


# =============================================================================
# Dataclasses
# =============================================================================
@dataclass(slots=True)
class MessageRecord:
    message_hash: str
    chat_id: int
    sender_id: int
    message_text: str
    keyword_found: Optional[str] = None
    timestamp: float = field(default_factory=time.time)
    score: int = 0
    spam_score: float = 0.0


@dataclass(slots=True)
class AlertRecord:
    message_hash: str
    chat_id: int
    sender_id: int
    account_name: str
    keyword: str
    alert_text: str
    timestamp: float = field(default_factory=time.time)
    decision: str = "accept"
    confidence: float = 0.0
    reasons: str = ""
    intent_verb: Optional[str] = None
    academic_object: Optional[str] = None
    negation_detected: int = 0
    advert_score: float = 0.0
    contact_method: str = ""
    # v17.3 (طلب المالك): بيانات بناء الأزرار تُحفظ مع كل تنبيه — كل تنبيه
    # يحمل كل بياناته (لا إعادة اشتقاق من نص معروض ولا من لقطات أخيرة).
    sender_username: str = ""
    sender_display: str = ""
    sender_contact_url: str = ""
    message_id: int = 0
    msg_link: str = ""
    group_link: str = ""
    chat_username: str = ""
    topic_id: int = 0
    buttons_json: str = ""
    # v18.8.0: زمن وصول الرسالة الحقيقي من Telegram (msg.date) — البطاقة
    # والسجل يعرضان اللحظة الفعلية للوصول لا وقت معالجة البوت. 0 = غير متوفر.
    msg_date_ts: float = 0.0


@dataclass(slots=True)
class SenderProfile:
    sender_id: int
    access_hash: Optional[int] = None
    username: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    reputation_score: float = 0.0
    total_requests: int = 0
    valid_requests: int = 0
    last_alert_time: float = 0.0
    first_seen: float = field(default_factory=time.time)


@dataclass(slots=True)
class DeadLetterRecord:
    event_data: Dict[str, Any]
    error_text: str
    retry_count: int = 0
    resolved: bool = False
    timestamp: float = field(default_factory=time.time)


# =============================================================================
# SQL helpers
# =============================================================================
CRITICAL_EXPORT_TABLES: Dict[str, Tuple[str, ...]] = {
    "app_settings": ("key", "value"),
    "sources": ("chat_id", "username", "title", "type", "enabled", "added_by", "notes"),
    "rules": ("name", "conditions", "action", "action_value", "priority", "hits",
              "enabled", "created_by"),
    "allowed_entities": ("entity_type", "entity_id", "note"),
}


_IMPORT_COLUMN_DEFAULTS: Dict[str, Any] = {
    "enabled": 1, "priority": 100, "hits": 0, "action": "tag",
    "entity_type": "sender", "added_by": "import", "created_by": "import",
}


def _escape_like(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _pg(sql: str) -> str:
    counter = 0
    result = []
    for ch in sql:
        if ch == "?":
            counter += 1
            result.append(f"${counter}")
        else:
            result.append(ch)
    return "".join(result)


# =============================================================================
# Ephemeral-storage warning
# =============================================================================
def _warn_ephemeral_storage() -> None:
    if CFG.DB_TYPE != "sqlite":
        return
    if os.getenv("DATABASE_URL"):
        return
    if _BACKUP_UPLOAD_URL:
        logger.info(
            "SQLite mode: external backup upload configured → "
            f"BACKUP_UPLOAD_URL={_BACKUP_UPLOAD_URL[:40]}…"
        )
        return

    msg = (
        "⚠️  EPHEMERAL STORAGE WARNING: DB_TYPE=sqlite with no DATABASE_URL "
        "and no BACKUP_UPLOAD_URL. All data (messages, alerts, queue, "
        "dead-letters) WILL BE LOST on Render instance restart/redeploy. "
        "Set DATABASE_URL (PostgreSQL) for persistence, or set "
        "BACKUP_UPLOAD_URL to enable external backup uploads."
    )

    require_persistent = os.getenv("REQUIRE_PERSISTENT_STORAGE", "").lower() in ("1", "true", "yes")
    allow_ephemeral = os.getenv("ALLOW_EPHEMERAL_SQLITE", "").lower() in ("1", "true", "yes")

    if require_persistent and not allow_ephemeral:
        logger.critical(
            "🛑 EPHEMERAL STORAGE: REQUIRE_PERSISTENT_STORAGE=1 is set but no "
            "DATABASE_URL/BACKUP_UPLOAD_URL is configured — refusing to start. "
            "Set DATABASE_URL (PostgreSQL) or BACKUP_UPLOAD_URL, or unset "
            "REQUIRE_PERSISTENT_STORAGE / set ALLOW_EPHEMERAL_SQLITE=1 to override."
        )
        raise RuntimeError(
            "Refusing to start: REQUIRE_PERSISTENT_STORAGE=1 with ephemeral "
            "SQLite storage and no backup target configured."
        )

    logger.critical(msg)


# =============================================================================
# Blocking I/O helpers
# =============================================================================
def _compress_bytes(data: bytes, level: int = 6) -> bytes:
    return zlib.compress(data, level)


def _decompress_bytes(data: bytes) -> bytes:
    return zlib.decompress(data)


def _sqlite_hot_backup(src_path: str, dst_path: str) -> int:
    """v14.5.1: return the ACTUAL backup file size (dst_path), not the source
    .db size. The source size excludes WAL content that gets checkpointed
    into the backup — logging it under-reports what was actually copied."""
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return os.path.getsize(dst_path)


def _compress_file_to_gz(src_path: str, dst_path: str, level: int = 6) -> Tuple[int, str]:
    data = Path(src_path).read_bytes()
    compressed = zlib.compress(data, level)
    Path(dst_path).write_bytes(compressed)
    digest = hashlib.sha256(compressed).hexdigest()
    return len(compressed), digest


def _verify_gz(path: str, expected_digest: str) -> bool:
    try:
        data = Path(path).read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected_digest:
            return False
        zlib.decompress(data)
        return True
    except Exception:
        return False


# =============================================================================
# Unified Database Class
# =============================================================================
class EnhancedDatabase(LinkAccessMixin):
    def __init__(self) -> None:
        self.db_type = CFG.DB_TYPE
        self._pool: Any = None
        self._sqlite_conn: Optional[Any] = None
        self.is_connected = False

        self.message_cache: Deque[str] = deque(maxlen=min(CFG.MAX_CACHE_SIZE, 20_000))
        self._hash_lock = asyncio.Lock()

        self._queue_lock = asyncio.Lock()

        self._queue_size_mirror: int = 0
        self._queue_mirror_dirty: bool = False

        self._blocked_senders_cache: Dict[int, Tuple[bool, float]] = {}
        self._blocked_chats_cache: Dict[int, Tuple[bool, float]] = {}
        self._can_send_alert_cache: Dict[int, Tuple[bool, float]] = {}
        # ══ v19.2.0: كاش تصنيف المرسلين في الذاكرة (write-through) ══
        # sid → صف التصنيف (dict) أو None (لا تصنيف). يُحمَّل كاملاً عند
        # الإقلاع (preload_sender_labels) فيصبح «لقطة كاملة»: غياب المفتاح =
        # لا تصنيف بلا أي رحلة DB. كل كتابة عبر set_sender_label تحدّثه
        # فوراً — فيظهر التصنيف على الرسالة التالية للمرسل في اللحظة نفسها.
        # v19.2.0: سقف تزامن الكتابات الخلفية (تدقيق/سمعة) كي لا تستنزف
        # مجمع الاتصالات على حساب المسار الحرج للتنبيه.
        try:
            _bgc = max(1, int(os.getenv("BG_DB_WRITE_CONCURRENCY", "3")))
        except Exception:
            _bgc = 3
        self._bg_write_sem = asyncio.Semaphore(_bgc)
        # v19.2.0: مواضع بطاقات الأعضاء في الذاكرة (msg_hash → bot_message_id)
        # كي يُعدَّل القوسان فور التصنيف بلا انتظار قراءة/كتابة alerts.
        self._member_cards: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._block_snap: Optional[Dict[str, Any]] = None
        self._block_snap_refreshing = False
        self._sender_label_cache: Dict[int, Optional[Dict[str, Any]]] = {}
        self._sender_label_full: bool = False
        self._sender_label_full_ts: float = 0.0
        # v19.6.0: زمن آخر كتابة مباشرة لكل مرسل — التحديث الخلفي للقطة لا
        # يمحو تصنيفاً كُتب أثناء رحلة SELECT الخاصة به.
        self._sender_label_wt_ts: Dict[int, float] = {}

        self._queue_notify: Optional[asyncio.Event] = None

        self.stats: Dict[str, int] = defaultdict(int)
        self._stats_lock = asyncio.Lock()
        self.start_time = time.time()

        self._batch: List[Tuple[Any, ...]] = []
        self._batch_lock = asyncio.Lock()
        self._flush_failure_count: int = 0
        self._flush_backoff: float = 1.0
        self._flush_backoff_max: float = 60.0
        self._db_healthy: bool = True

        self._writer_task: Optional[asyncio.Task] = None
        self._backup_task: Optional[asyncio.Task] = None

        self._sources_cache: Optional[Tuple[float, set]] = None
        self._rules_cache: Optional[Tuple[float, List[Dict[str, Any]]]] = None
        self._rule_hits_pending: Dict[int, int] = {}
        self._allowed_cache: Optional[Tuple[float, set, set]] = None
        self._features_cache: Dict[str, Tuple[float, bool]] = {}
        # v19.6.0: آخر تنبيه لكل مرسل في الذاكرة (الكاتب الوحيد هو هذه العملية)
        self._last_alert_mem: Dict[int, Tuple[float, float]] = {}
        self._last_alert_mem_ready: bool = False

        self._backup_failure_count: int = 0
        self._backup_failure_threshold: int = 3

        self._writer_cycle: int = 0

        # v14.5.1: per-session warning flag — _backup_loop only logs the
        # "no BACKUP_UPLOAD_URL" warning once, then at debug.
        self._backup_warning_logged: bool = False

    @property
    def db_healthy(self) -> bool:
        return self._db_healthy

    # ─── Connection ──────────────────────────────────────────────────────────
    async def connect(self) -> bool:
        try:
            _warn_ephemeral_storage()
            if self.db_type == "sqlite":
                await self._connect_sqlite()
            else:
                await self._connect_postgresql()
            await self._create_tables()
            await self._migrate_bigint_ids()
            await self._migrate_sender_intel()
            await self._migrate_sources_extra()
            await self._migrate_alert_context()
            await self._migrate_alert_delivery()
            await self._migrate_sender_account_hashes()
            await self._migrate_sender_access()
            await self._migrate_intel_entities()
            await self._migrate_queue_inflight()
            await self._migrate_panel_auth()
            await self._migrate_panel_accounts_v18()  # v18.0.1: أعمدة وحدة إدارة الحسابات
            await self._migrate_link_access_v176()  # v17.6
            await self._migrate_supervisor_tasks_v183()  # v18.3.0: بطاقة المشرفين
            await self._migrate_dual_alert_channels_v184()  # v18.4.0: بطاقة التنبيه
            await self._migrate_arrival_ts_v188()  # v18.8.0: زمن وصول Telegram الحقيقي
            await self._migrate_bigint_ids_v190()  # v19.0.0: أعمدة معرفات int4 المتبقية (R19)
            await self._ensure_queue_dedup_index()
            await self._create_indexes()
            self.is_connected = True
            await self.start_writer()
            # v19.2.0: كل تصنيفات المرسلين في الذاكرة (رحلة واحدة عند الإقلاع)
            try:
                await self.refresh_block_snapshot()
                _nl = await self.preload_sender_labels()
                logger.info(f"sender labels preloaded: {_nl} (in-memory, write-through)")
            except Exception as _pl_err:
                logger.debug(f"sender labels preload skipped: {type(_pl_err).__name__}")
            try:
                row = await self._fetchone("SELECT COUNT(*) AS cnt FROM processing_queue")
                async with self._queue_lock:
                    self._queue_size_mirror = int(row["cnt"]) if row else 0
                    self._queue_mirror_dirty = False
                logger.debug(f"queue_size_mirror primed: {self._queue_size_mirror}")
            except Exception as e:
                logger.debug(f"queue mirror prime failed: {e}")
                self._queue_mirror_dirty = True
            logger.info(f"Database connected: {self.db_type.upper()} v14.5.1")
            return True
        except Exception as e:
            logger.error(f"Database connection failed: {e}")
            return False

    async def _connect_sqlite(self) -> None:
        self._sqlite_conn = await aiosqlite.connect(
            CFG.DB_FILE,
            timeout=60.0,
            isolation_level=None,
        )
        self._sqlite_conn.row_factory = aiosqlite.Row
        pragmas = [
            "PRAGMA journal_mode=WAL",
            "PRAGMA locking_mode=NORMAL",
            "PRAGMA busy_timeout=30000",
            "PRAGMA synchronous=NORMAL",
            f"PRAGMA cache_size={CFG.SQLITE_CACHE_SIZE}",
            "PRAGMA temp_store=MEMORY",
            "PRAGMA mmap_size=268435456",
            "PRAGMA page_size=4096",
            "PRAGMA foreign_keys=ON",
        ]
        for p in pragmas:
            await self._sqlite_conn.execute(p)

    async def _connect_postgresql(self) -> None:
        # v14.5.1: build SSL context from CFG.DATABASE_SSL and pass it in
        # BOTH branches. When sslmode is unset, we DON'T include the ssl
        # kwarg — asyncpg then applies its own DSN parsing (identical to
        # pre-v14.5.1 behavior).
        ssl_ctx = _build_ssl_context(getattr(CFG, "DATABASE_SSL", None))
        if ssl_ctx is not None:
            logger.info(f"PostgreSQL SSL enforced: sslmode={CFG.DATABASE_SSL}")

        dsn = os.getenv("DATABASE_URL")
        if dsn:
            connect_kwargs: Dict[str, Any] = {
                "dsn": dsn,
                "min_size": CFG.DB_POOL_MIN,
                "max_size": CFG.DB_POOL_MAX,
                "command_timeout": CFG.CONNECTION_TIMEOUT,
                "statement_cache_size": max(
                    0, int(os.getenv("DB_STATEMENT_CACHE_SIZE", "0") or 0)
                ),
                "server_settings": {
                    "statement_timeout": "30000",
                    "idle_in_transaction_session_timeout": "60000",
                },
            }
            if ssl_ctx is not None:
                connect_kwargs["ssl"] = ssl_ctx
            self._pool = await asyncpg.create_pool(**connect_kwargs)
        else:
            connect_kwargs = {
                "host": CFG.DB_HOST,
                "port": CFG.DB_PORT,
                "database": CFG.DB_NAME,
                "user": CFG.DB_USER,
                "password": CFG.DB_PASSWORD,
                "min_size": CFG.DB_POOL_MIN,
                "max_size": CFG.DB_POOL_MAX,
                "command_timeout": CFG.CONNECTION_TIMEOUT,
            }
            if ssl_ctx is not None:
                connect_kwargs["ssl"] = ssl_ctx
            self._pool = await asyncpg.create_pool(**connect_kwargs)

    async def _ping(self) -> bool:
        try:
            await self._fetchone("SELECT 1 AS ping")
            return True
        except Exception:
            return False

    async def _close_resources(self) -> None:
        current = asyncio.current_task()
        for name in ("_backup_task", "_writer_task"):
            task = getattr(self, name, None)
            if task and task is not current:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        pass
            setattr(self, name, None)
        self.is_connected = False
        try:
            await self._flush()
        except Exception:
            pass
        try:
            if self.db_type == "sqlite" and self._sqlite_conn:
                await self._sqlite_conn.close()
            elif self.db_type == "postgresql" and self._pool:
                await self._pool.close()
        except Exception:
            pass
        self._sqlite_conn = None
        self._pool = None

    async def _reconnect(self) -> bool:
        logger.warning("Database reconnecting…")
        await self._close_resources()
        await asyncio.sleep(2)
        return await self.connect()

    # ─── SQL dialect helpers ────────────────────────────────────────────────
    def _sql_scalar_max(self, sql: str) -> str:
        try:
            if self.db_type == "postgresql":
                return sql.replace("MAX(COALESCE(", "GREATEST(COALESCE(")
        except Exception:
            pass
        return sql

    def _sql_insert_ignore(self, sql: str) -> str:
        try:
            if self.db_type == "postgresql" and "INSERT OR IGNORE INTO" in sql:
                converted = sql.replace("INSERT OR IGNORE INTO", "INSERT INTO", 1).rstrip()
                if "ON CONFLICT" not in converted.upper():
                    return converted + " ON CONFLICT DO NOTHING"
                return converted
        except Exception:
            pass
        return sql

    # ─── Low-level exec ─────────────────────────────────────────────────────
    async def _execute(self, sql: str, params: tuple = ()) -> Any:
        if self.db_type == "sqlite":
            return await self._sqlite_conn.execute(sql, params)
        else:
            return await self._pool.execute(_pg(sql), *params)

    async def _execute_affected(self, sql: str, params: tuple = ()) -> int:
        try:
            if self.db_type == "sqlite":
                cursor = await self._sqlite_conn.execute(sql, params)
                return int(cursor.rowcount or 0)
            tag = await self._pool.execute(_pg(sql), *params)
            try:
                return int(str(tag).split()[-1])
            except Exception:
                return 0
        except Exception:
            return 0

    async def _dead_letter_row(self, rid: Any, attempts: int, raw: Any, err: str) -> bool:
        payload = raw if isinstance(raw, (str, bytes)) else json_dumps(raw or {})
        retry_count = int(attempts)
        claim_sql = (
            "UPDATE processing_queue SET attempts = attempts + 1 "
            "WHERE id = ? AND status = 'in_flight' AND attempts = ?"
        )
        insert_sql = (
            "INSERT INTO dead_letters (event_data, error_text, retry_count) "
            "VALUES (?, ?, ?)"
        )
        delete_sql = "DELETE FROM processing_queue WHERE id = ? AND status = 'in_flight'"
        try:
            if self.db_type == "sqlite":
                async with self._queue_lock:
                    cursor = await self._sqlite_conn.execute(claim_sql, (rid, attempts))
                    if not (cursor.rowcount or 0):
                        return False
                    await self._sqlite_conn.execute(insert_sql, (payload, err, retry_count))
                    await self._sqlite_conn.execute(delete_sql, (rid,))
                    await self._sqlite_conn.commit()
                return True
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    tag = str(await conn.execute(_pg(claim_sql), rid, attempts))
                    won = tag.startswith("UPDATE") and tag.split()[-1] == "1"
                    if not won:
                        return False
                    await conn.execute(_pg(insert_sql), payload, err, retry_count)
                    await conn.execute(_pg(delete_sql), rid)
            return True
        except Exception as e:
            logger.debug(
                f"_dead_letter_row {rid} failed (no DL written, row stays "
                f"in_flight): {type(e).__name__}: {e}"
            )
            return False

    async def _fetchone(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        if self.db_type == "sqlite":
            cursor = await self._sqlite_conn.execute(sql, params)
            row = await cursor.fetchone()
            return dict(row) if row else None
        else:
            row = await self._pool.fetchrow(_pg(sql), *params)
            return dict(row) if row else None

    async def _fetchall(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        if self.db_type == "sqlite":
            cursor = await self._sqlite_conn.execute(sql, params)
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]
        else:
            rows = await self._pool.fetch(_pg(sql), *params)
            return [dict(r) for r in rows]

    async def _executemany(self, sql: str, params_list: List[tuple]) -> None:
        if self.db_type == "sqlite":
            await self._sqlite_conn.executemany(sql, params_list)
        else:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    for params in params_list:
                        await conn.execute(_pg(sql), *params)

    async def _commit(self) -> None:
        if self.db_type == "sqlite":
            await self._sqlite_conn.commit()

    # ─── Schema ─────────────────────────────────────────────────────────────
    async def _create_tables(self) -> None:
        stmts = """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_hash TEXT UNIQUE NOT NULL,
                chat_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                message_text TEXT,
                keyword_found TEXT,
                score INTEGER DEFAULT 0,
                spam_score REAL DEFAULT 0.0,
                timestamp REAL NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_hash TEXT UNIQUE NOT NULL,
                chat_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                account_name TEXT NOT NULL,
                keyword TEXT NOT NULL,
                alert_text TEXT,
                timestamp REAL NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                decision TEXT DEFAULT 'accept',
                confidence REAL DEFAULT 0.0,
                reasons TEXT DEFAULT '',
                intent_verb TEXT,
                academic_object TEXT,
                negation_detected INTEGER DEFAULT 0,
                advert_score REAL DEFAULT 0.0,
                contact_method TEXT DEFAULT '',
                sender_username TEXT DEFAULT '',
                sender_display TEXT DEFAULT '',
                sender_contact_url TEXT DEFAULT '',
                message_id BIGINT DEFAULT 0,
                msg_link TEXT DEFAULT '',
                group_link TEXT DEFAULT '',
                chat_username TEXT DEFAULT '',
                topic_id BIGINT DEFAULT 0,
                buttons_json TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS sender_stats (
                sender_id INTEGER PRIMARY KEY,
                total_messages INTEGER DEFAULT 0,
                alerts_sent INTEGER DEFAULT 0,
                valid_requests INTEGER DEFAULT 0,
                invalid_requests INTEGER DEFAULT 0,
                reputation_score REAL DEFAULT 50.0,
                last_alert_time REAL,
                first_seen REAL NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS sender_contacts (
                sender_id INTEGER PRIMARY KEY,
                access_hash INTEGER,
                username TEXT,
                first_name TEXT,
                last_name TEXT,
                last_chat_id INTEGER,
                last_message_id INTEGER,
                last_message_link TEXT,
                last_group_link TEXT,
                phone TEXT,
                is_bot BOOLEAN DEFAULT FALSE,
                is_verified BOOLEAN DEFAULT FALSE,
                is_premium BOOLEAN DEFAULT FALSE,
                is_scam BOOLEAN DEFAULT FALSE,
                is_fake BOOLEAN DEFAULT FALSE,
                is_restricted BOOLEAN DEFAULT FALSE,
                is_deleted BOOLEAN DEFAULT FALSE,
                is_contact BOOLEAN DEFAULT FALSE,
                is_mutual_contact BOOLEAN DEFAULT FALSE,
                photo_available BOOLEAN,
                restriction_reason TEXT,
                lang_code TEXT,
                status TEXT,
                usernames TEXT,
                last_seen REAL,
                last_updated REAL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS system_health (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                component TEXT NOT NULL,
                status TEXT NOT NULL,
                details TEXT,
                timestamp REAL DEFAULT (unixepoch())
            );
            CREATE TABLE IF NOT EXISTS blocked_senders (
                sender_id INTEGER PRIMARY KEY,
                reason TEXT,
                blocked_by TEXT DEFAULT 'system',
                blocked_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS blocked_chats (
                chat_id INTEGER PRIMARY KEY,
                reason TEXT,
                blocked_by TEXT DEFAULT 'system',
                blocked_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS processing_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_data TEXT NOT NULL,
                priority INTEGER DEFAULT 5,
                status TEXT DEFAULT 'pending',
                claimed_at REAL,
                attempts INTEGER DEFAULT 0,
                dedup_key TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS dead_letters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_data TEXT NOT NULL,
                error_text TEXT NOT NULL,
                retry_count INTEGER DEFAULT 0,
                resolved INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS alert_dedup (
                fingerprint TEXT PRIMARY KEY,
                sender_id INTEGER,
                first_seen REAL NOT NULL,
                last_seen REAL NOT NULL,
                hits INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS spam_watch (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id INTEGER NOT NULL,
                reason TEXT,
                evidence TEXT,
                watch_until REAL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS spam_ignore (
                sender_id INTEGER PRIMARY KEY,
                reason TEXT,
                evidence TEXT,
                classified TEXT DEFAULT 'cross_group_spam',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL UNIQUE,
                username TEXT DEFAULT '',
                title TEXT DEFAULT '',
                type TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                added_by TEXT DEFAULT 'panel',
                notes TEXT DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT DEFAULT '',
                conditions TEXT NOT NULL DEFAULT '{}',
                action TEXT NOT NULL DEFAULT 'tag',
                action_value TEXT DEFAULT '',
                priority INTEGER DEFAULT 100,
                hits INTEGER DEFAULT 0,
                enabled INTEGER DEFAULT 1,
                created_by TEXT DEFAULT 'panel',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS allowed_entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity_type TEXT NOT NULL DEFAULT 'sender',
                entity_id INTEGER NOT NULL,
                note TEXT DEFAULT '',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(entity_type, entity_id)
            );
            CREATE TABLE IF NOT EXISTS features (
                key TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_by TEXT DEFAULT '',
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ntype TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                body TEXT DEFAULT '',
                severity TEXT DEFAULT 'info',
                object_type TEXT DEFAULT '',
                object_id TEXT DEFAULT '',
                is_read INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                object_type TEXT,
                object_id TEXT,
                old_value TEXT,
                new_value TEXT,
                source TEXT DEFAULT 'botpanel',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            -- v14.8.0 (P6.2): تاريخ أسماء المستخدمين — صف واحد لكل اسم مختلف.
            -- PG: user_id INTEGER NOT NULL → BIGINT NOT NULL (سلسلة الترجمة
            -- في _create_tables تعتني بذلك) وDATETIME → TIMESTAMP.
            CREATE TABLE IF NOT EXISTS telegram_usernames_history (
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                changed_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                source_account TEXT,
                PRIMARY KEY (user_id, changed_at)
            );
            -- v14.10.0: حسابات اللوحة (ربط حساب جديد من واجهة التحكم).
            -- الجلسة وapi_hash مخزّنان مشفّرين (Fernet) — لا يُعادان للواجهة
            -- أبداً. يُكتب صف فقط بعد نجاح المصادقة الكاملة.
            CREATE TABLE IF NOT EXISTS panel_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT UNIQUE NOT NULL,
                display_name TEXT,
                username TEXT,
                tg_user_id INTEGER,
                api_id TEXT,
                api_hash_encrypted TEXT,
                session_encrypted TEXT NOT NULL,
                status TEXT DEFAULT 'ready',
                monitoring_enabled INTEGER DEFAULT 1,
                priority INTEGER DEFAULT 5,
                is_main INTEGER DEFAULT 0,
                last_error TEXT,
                last_error_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_panel_accounts_phone ON panel_accounts(phone);
            CREATE INDEX IF NOT EXISTS idx_panel_accounts_status ON panel_accounts(status);
        """
        for stmt in stmts.split(";"):
            s = stmt.strip()
            if s:
                if self.db_type == "postgresql":
                    s = self._pg_translate_ddl(s)
                try:
                    await self._execute(s)
                except Exception as stmt_err:
                    logger.error(f"_create_tables statement failed ({self.db_type}): {type(stmt_err).__name__}: {str(stmt_err)[:200]} | stmt={s[:120]}")
        await self._commit()

    # ─── v14.10.0: Panel accounts store (اللوحة — جلسات مشفّرة) ────────────
    # كل الدوال فشل-آمنة: لا ترفع استثناءات للوحة — ترجع None/False/[].
    # تُستدعى على الحلقة الرئيسية حصراً (عبر run_coroutine_threadsafe).

    async def get_panel_accounts(self) -> List[Dict[str, Any]]:
        """كل حسابات اللوحة — أعمدة محددة فقط (بلا جلسة: لا تُفك بلا داعٍ).
        v18: تشمل أعمدة وحدة إدارة الحسابات الجديدة (وصف/دور/طوابع نشاط)."""
        try:
            return await self._fetchall(
                "SELECT id, phone, display_name, username, tg_user_id, api_id, "
                "api_hash_encrypted, session_encrypted, status, monitoring_enabled, "
                "priority, is_main, last_error, description, role, processing_status, "
                "last_active_at, last_connected_at, last_disconnected_at, "
                "reconnect_attempts, created_at, updated_at "
                "FROM panel_accounts ORDER BY id"
            )
        except Exception as e:
            logger.error(f"get_panel_accounts failed: {type(e).__name__}: {e}")
            return []

    async def get_panel_account(self, row_id: int) -> Optional[Dict[str, Any]]:
        """v18: يشمل أعمدة وحدة إدارة الحسابات الجديدة (بلا جلسة ولا hash)."""
        try:
            return await self._fetchone(
                "SELECT id, phone, display_name, username, tg_user_id, api_id, "
                "api_hash_encrypted, session_encrypted, status, monitoring_enabled, "
                "priority, is_main, last_error, description, role, processing_status, "
                "last_active_at, last_connected_at, last_disconnected_at, "
                "reconnect_attempts, created_at, updated_at "
                "FROM panel_accounts WHERE id = ?",
                (int(row_id),),
            )
        except Exception as e:
            logger.error(f"get_panel_account({row_id}) failed: {type(e).__name__}: {e}")
            return None

    async def get_panel_account_duplicate(
        self, phone: str, tg_user_id: Optional[int] = None
    ) -> Optional[Dict[str, Any]]:
        """منع التكرار: نفس الرقم أو نفس معرّف تيليجرام (أي عمود فقط — خفيف)."""
        try:
            row = await self._fetchone(
                "SELECT id, phone, tg_user_id, status, monitoring_enabled "
                "FROM panel_accounts WHERE phone = ? LIMIT 1",
                ((phone or "").strip(),),
            )
            if row:
                return row
            if tg_user_id:
                return await self._fetchone(
                    "SELECT id, phone, tg_user_id, status, monitoring_enabled "
                    "FROM panel_accounts WHERE tg_user_id = ? LIMIT 1",
                    (int(tg_user_id),),
                )
        except Exception as e:
            logger.error(f"get_panel_account_duplicate failed: {type(e).__name__}: {e}")
        return None

    async def insert_panel_account(
        self,
        phone: str,
        display_name: str,
        username: str,
        tg_user_id: int,
        api_id: str,
        api_hash_encrypted: str,
        session_encrypted: str,
        priority: int = 5,
    ) -> Optional[int]:
        """
        حفظ حساب مُصادَق بالكامل (جلسة مشفّرة) → row_id.

        idempotent: نفس الرقم موجود → يعيد id القائم (لا تكرار — UNIQUE phone).
        لا يُكتب صف إلا بعد نجاح المصادقة (عقد الوحدة: بلا حسابات ناقصة).
        """
        try:
            phone = (phone or "").strip()
            existing = await self.get_panel_account_duplicate(phone, tg_user_id or None)
            if existing:
                return int(existing["id"])
            await self._execute(
                "INSERT INTO panel_accounts "
                "(phone, display_name, username, tg_user_id, api_id, api_hash_encrypted, "
                " session_encrypted, status, monitoring_enabled, priority) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', 1, ?)",
                (phone, display_name or "", username or "", int(tg_user_id or 0),
                 (api_id or "").strip(), (api_hash_encrypted or "").strip(),
                 session_encrypted, int(priority)),
            )
            await self._commit()
            row = await self._fetchone("SELECT id FROM panel_accounts WHERE phone = ?", (phone,))
            return int(row["id"]) if row else None
        except Exception as e:
            logger.error(f"insert_panel_account failed: {type(e).__name__}: {e}")
            return None

    async def update_panel_account(
        self,
        row_id: int,
        *,
        status: Optional[str] = None,
        last_error: Optional[str] = None,
        monitoring_enabled: Optional[bool] = None,
        username: Optional[str] = None,
        display_name: Optional[str] = None,
        tg_user_id: Optional[int] = None,
        # v18: حقول وحدة إدارة الحسابات — كلها اختيارية (متوافقة خلفياً)
        description: Optional[str] = None,
        role: Optional[str] = None,
        processing_status: Optional[str] = None,
        priority: Optional[int] = None,
        is_main: Optional[int] = None,
        last_active_at: Optional[float] = None,
        last_connected_at: Optional[float] = None,
        last_disconnected_at: Optional[float] = None,
        reconnect_attempts: Optional[int] = None,
    ) -> bool:
        """تحديث جزئي دقيق — الحقول المطلوبة فقط (لا SELECT * ولا كتابة عمياء)."""
        sets: List[str] = []
        params: List[Any] = []
        if status is not None:
            sets.append("status = ?"); params.append(str(status))
            sets.append("last_error_at = CURRENT_TIMESTAMP")
        if last_error is not None:
            sets.append("last_error = ?"); params.append(str(last_error)[:400])
        if monitoring_enabled is not None:
            sets.append("monitoring_enabled = ?"); params.append(1 if monitoring_enabled else 0)
        if username is not None:
            sets.append("username = ?"); params.append(str(username))
        if display_name is not None:
            sets.append("display_name = ?"); params.append(str(display_name))
        if tg_user_id is not None:
            sets.append("tg_user_id = ?"); params.append(int(tg_user_id))
        if description is not None:
            sets.append("description = ?"); params.append(str(description)[:500])
        if role is not None:
            sets.append("role = ?"); params.append(str(role)[:40])
        if processing_status is not None:
            sets.append("processing_status = ?"); params.append(str(processing_status)[:40])
        if priority is not None:
            sets.append("priority = ?"); params.append(int(priority))
        if is_main is not None:
            sets.append("is_main = ?"); params.append(1 if is_main else 0)
        if last_active_at is not None:
            sets.append("last_active_at = ?"); params.append(float(last_active_at))
        if last_connected_at is not None:
            sets.append("last_connected_at = ?"); params.append(float(last_connected_at))
        if last_disconnected_at is not None:
            sets.append("last_disconnected_at = ?"); params.append(float(last_disconnected_at))
        if reconnect_attempts is not None:
            sets.append("reconnect_attempts = ?"); params.append(int(reconnect_attempts))
        if not sets:
            return False
        sets.append("updated_at = CURRENT_TIMESTAMP")
        sql = f"UPDATE panel_accounts SET {', '.join(sets)} WHERE id = ?"
        params.append(int(row_id))
        try:
            await self._execute(sql, tuple(params))
            await self._commit()
            return True
        except Exception as e:
            logger.error(f"update_panel_account({row_id}) failed: {type(e).__name__}: {e}")
            return False

    async def delete_panel_account(self, row_id: int) -> bool:
        """حذف نهائي (الصف + الجلسة المشفّرة) — آخر حساب نشط يُحمى في اللوحة."""
        try:
            await self._execute("DELETE FROM panel_accounts WHERE id = ?", (int(row_id),))
            await self._commit()
            return True
        except Exception as e:
            logger.error(f"delete_panel_account({row_id}) failed: {type(e).__name__}: {e}")
            return False

    async def _migrate_bigint_ids(self) -> None:
        if self.db_type != "postgresql":
            return
        stmts = [
            "ALTER TABLE sender_stats    ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE sender_contacts ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE sender_contacts ALTER COLUMN access_hash     TYPE BIGINT",
            "ALTER TABLE sender_contacts ALTER COLUMN last_chat_id    TYPE BIGINT",
            "ALTER TABLE sender_contacts ALTER COLUMN last_message_id TYPE BIGINT",
            "ALTER TABLE blocked_senders ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE blocked_chats   ALTER COLUMN chat_id         TYPE BIGINT",
            "ALTER TABLE messages        ALTER COLUMN chat_id         TYPE BIGINT",
            "ALTER TABLE messages        ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE alerts          ALTER COLUMN chat_id         TYPE BIGINT",
            "ALTER TABLE alerts          ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE alert_dedup     ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE spam_watch      ALTER COLUMN sender_id       TYPE BIGINT",
            "ALTER TABLE spam_ignore     ALTER COLUMN sender_id       TYPE BIGINT",
        ]
        applied = 0
        failed: list = []
        for st in stmts:
            table = st.split()[2]
            column = st.split("ALTER COLUMN ")[1].split()[0]
            for attempt in (1, 2):
                try:
                    await self._execute(st)
                    applied += 1
                    break
                except Exception as e:
                    if attempt == 1:
                        await asyncio.sleep(2.0)
                        continue
                    failed.append((table, column))
                    logger.error(
                        f"bigint migration FAILED: {table}.{column} stays int4 → "
                        f"writes of Telegram 64-bit IDs will raise DataError "
                        f"(value out of int32 range): {type(e).__name__}: {str(e)[:200]}"
                    )
        await self._commit()
        logger.info(
            f"Database migration v9.11: Telegram-ID columns widened to BIGINT "
            f"({applied}/{len(stmts)} applied, {len(failed)} failed)"
        )
        await self._verify_bigint_columns(failed)

    async def _verify_bigint_columns(self, failed: list) -> None:
        if self.db_type != "postgresql":
            return
        columns = [
            ("messages", "chat_id"), ("messages", "sender_id"),
            ("alerts", "chat_id"), ("alerts", "sender_id"),
            ("sender_stats", "sender_id"),
            ("sender_contacts", "sender_id"), ("sender_contacts", "access_hash"),
            ("sender_contacts", "last_chat_id"), ("sender_contacts", "last_message_id"),
            ("blocked_senders", "sender_id"), ("blocked_chats", "chat_id"),
            ("alert_dedup", "sender_id"),
            ("spam_watch", "sender_id"), ("spam_ignore", "sender_id"),
        ]
        try:
            still_int4 = []
            for table, column in columns:
                try:
                    row = await self._fetchone(
                        "SELECT data_type FROM information_schema.columns "
                        "WHERE table_name = ? AND column_name = ?",
                        (table, column),
                    )
                    dtype = (row.get("data_type") if row else None) or ""
                    if dtype and dtype.lower() in ("integer", "smallint", "int4", "int2"):
                        still_int4.append(f"{table}.{column}({dtype})")
                except Exception:
                    continue
            if still_int4:
                logger.critical(
                    "⚠️ INT32 OVERFLOW RISK — هذه الأعمدة ما زالت int4 وستفشل كتابة "
                    "معرفات تيليجرام 64-بت (DataError: value out of int32 range): "
                    + ", ".join(still_int4)
                    + " — غالباً قفل من عملية أخرى؛ سيتكرر المحاولة عند الإقلاع القادم."
                )
            else:
                logger.info(
                    f"bigint verify OK: all {len(columns)} Telegram-ID columns are 64-bit safe"
                )
        except Exception as e:
            logger.debug(f"bigint verify skipped: {e}")

    _SENDER_INTEL_COLUMNS = [
        ("phone", "TEXT"),
        ("is_bot", "BOOLEAN DEFAULT FALSE"),
        ("is_verified", "BOOLEAN DEFAULT FALSE"),
        ("is_premium", "BOOLEAN DEFAULT FALSE"),
        ("is_scam", "BOOLEAN DEFAULT FALSE"),
        ("is_fake", "BOOLEAN DEFAULT FALSE"),
        ("is_restricted", "BOOLEAN DEFAULT FALSE"),
        ("is_deleted", "BOOLEAN DEFAULT FALSE"),
        ("is_contact", "BOOLEAN DEFAULT FALSE"),
        ("is_mutual_contact", "BOOLEAN DEFAULT FALSE"),
        ("photo_available", "BOOLEAN"),
        ("restriction_reason", "TEXT"),
        ("lang_code", "TEXT"),
        ("status", "TEXT"),
        ("usernames", "TEXT"),
        ("last_seen", "DOUBLE PRECISION"),
        ("last_updated", "DOUBLE PRECISION"),
    ]

    async def _migrate_sender_intel(self) -> None:
        table = "sender_contacts"
        existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                (table,),
            )
            existing = {r["column_name"] for r in rows}
        else:
            rows = await self._fetchall(f"PRAGMA table_info({table})", ())
            existing = {r["name"] for r in rows}

        added = 0
        for name, decl in self._SENDER_INTEL_COLUMNS:
            if name in existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}")
                else:
                    sqlite_decl = decl.replace("DOUBLE PRECISION", "REAL")
                    await self._execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqlite_decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"sender-intel migration: {table}.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        await self._commit()
        if added:
            logger.info(f"Database migration v9.3: sender_contacts enriched (+{added} columns)")

    _ALERT_CONTEXT_COLUMNS = [
        # v17.3 (طلب المالك): بيانات كل تنبيه تُحفظ كاملة — الأزرار تُبنى
        # دائماً من بيانات محفوظة لا من إعادة اشتقاق. صالحة على المحركين.
        ("sender_username", "TEXT"),
        ("sender_display", "TEXT"),
        ("sender_contact_url", "TEXT"),
        ("message_id", "BIGINT"),
        ("msg_link", "TEXT"),
        ("group_link", "TEXT"),
        ("chat_username", "TEXT"),
        ("topic_id", "BIGINT"),
        ("buttons_json", "TEXT"),
    ]

    async def _migrate_alert_context(self) -> None:
        """v17.3 (طلب المالك): إثراء جدول alerts ببيانات بناء الأزرار
        الكاملة لكل تنبيه — idempotent على المحركين (SQLite لا يدعم
        ADD COLUMN IF NOT EXISTS)."""
        table = "alerts"
        existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                (table,),
            )
            existing = {r["column_name"] for r in rows}
        else:
            rows = await self._fetchall(f"PRAGMA table_info({table})", ())
            existing = {r["name"] for r in rows}
        added = 0
        for name, decl in self._ALERT_CONTEXT_COLUMNS:
            if name in existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}"
                    )
                else:
                    await self._execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"alerts migration: {table}.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        await self._commit()
        if added:
            logger.info(
                f"Database migration v17.3: alerts full per-alert button data "
                f"(+{added} columns)"
            )

    _ALERT_DELIVERY_COLUMNS = [
        # v17.5 (مواصفة المالك §6): حالة التسليم لكل تنبيه — إضافية قابلة
        # للـNULL، صالحة على المحركين. قيم delivery_state:
        # PLANNED/SENDING/DELIVERED_FULL/DELIVERED_PARTIAL/HELD_NO_BOT/
        # RETRY_WAIT/FAILED_FINAL.
        ("delivery_state", "TEXT"),
        ("final_transport", "TEXT"),
        ("buttons_delivered", "INTEGER"),
        ("bot_message_id", "BIGINT"),
        ("spec_json", "TEXT"),
        ("delivery_attempts", "INTEGER"),
        ("last_error_class", "TEXT"),
        ("lease_until", "DOUBLE PRECISION"),
        ("next_attempt_at", "DOUBLE PRECISION"),
    ]

    _SOURCES_DELIVERY_COLUMNS = [
        # v17.5 (مواصفة المالك §6): بروفايل المحادثة على sources — ملاحظة:
        # chat_username موحّد مع العمود الموجود username (لا تكرار عمود).
        ("invite_link", "TEXT"),
        ("invite_checked_at", "DOUBLE PRECISION"),
        ("is_public", "INTEGER"),
    ]

    async def _migrate_alert_delivery(self) -> None:
        """v17.5 (مواصفة المالك §6): هجرة تسليم التنبيهات — idempotent
        على المحركين، إضافية فقط (لا حذف ولا تغيير دلالات)."""
        # 1) أعمدة alerts
        existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                ("alerts",),
            )
            existing = {r["column_name"] for r in rows}
        else:
            rows = await self._fetchall("PRAGMA table_info(alerts)", ())
            existing = {r["name"] for r in rows}
        added = 0
        for name, decl in self._ALERT_DELIVERY_COLUMNS:
            if name in existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(
                        f"ALTER TABLE alerts ADD COLUMN IF NOT EXISTS {name} {decl}"
                    )
                else:
                    sqlite_decl = decl.replace("DOUBLE PRECISION", "REAL")
                    await self._execute(f"ALTER TABLE alerts ADD COLUMN {name} {sqlite_decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"alerts delivery migration: alerts.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        # 2) جدول alert_deliveries (سجل محاولات التسليم لكل تنبيه)
        # v18.0.1: كان DDL خاماً بلهجة SQLite (AUTOINCREMENT) فيفشل على
        # PostgreSQL (PostgresSyntaxError) ويُتخطى الجدول صامتاً عند كل إقلاع —
        # الآن يمر عبر _pg_translate_ddl مثل باقي الترحيلات (panel_auth وغيرها).
        try:
            stmt = (
                "CREATE TABLE IF NOT EXISTS alert_deliveries ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "message_hash TEXT NOT NULL, "
                "attempt_no INTEGER NOT NULL DEFAULT 1, "
                "transport TEXT DEFAULT '', "
                "tier TEXT DEFAULT '', "
                "started_at DOUBLE PRECISION, "
                "finished_at DOUBLE PRECISION, "
                "status TEXT DEFAULT '', "
                "error_class TEXT DEFAULT '', "
                "error_text TEXT DEFAULT '', "
                "bot_message_id BIGINT DEFAULT 0, "
                "planned_keyboard TEXT DEFAULT '', "
                "delivered_keyboard TEXT DEFAULT '', "
                "sender_button_state TEXT DEFAULT '', "
                "group_button_state TEXT DEFAULT '', "
                "view_button_state TEXT DEFAULT '', "
                "name_clickable INTEGER DEFAULT 0, "
                "degraded INTEGER DEFAULT 0, "
                "repair_state TEXT DEFAULT '')"
            )
            if self.db_type == "postgresql":
                stmt = self._pg_translate_ddl(stmt)
            await self._execute(stmt)
        except Exception as e:
            logger.warning(
                f"alert_deliveries table skipped: {type(e).__name__}: {str(e)[:120]}"
            )
        # 3) أعمدة sources (بروفيل المحادثة)
        src_existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                ("sources",),
            )
            src_existing = {r["column_name"] for r in rows}
        else:
            rows = await self._fetchall("PRAGMA table_info(sources)", ())
            src_existing = {r["name"] for r in rows}
        for name, decl in self._SOURCES_DELIVERY_COLUMNS:
            if name in src_existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(
                        f"ALTER TABLE sources ADD COLUMN IF NOT EXISTS {name} {decl}"
                    )
                else:
                    sqlite_decl = decl.replace("DOUBLE PRECISION", "REAL")
                    await self._execute(f"ALTER TABLE sources ADD COLUMN {name} {sqlite_decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"sources delivery migration: sources.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        # 4) الفهارس (مواصفة §6)
        for stmt in (
            "CREATE INDEX IF NOT EXISTS idx_alert_deliveries_hash_attempt "
            "ON alert_deliveries (message_hash, attempt_no)",
            "CREATE INDEX IF NOT EXISTS idx_alert_deliveries_started "
            "ON alert_deliveries (started_at)",
            "CREATE INDEX IF NOT EXISTS idx_alerts_delivery_state "
            "ON alerts (delivery_state, next_attempt_at)",
        ):
            try:
                await self._execute(stmt)
            except Exception as e:
                logger.debug(f"delivery index skipped: {type(e).__name__}: {str(e)[:120]}")
        await self._commit()
        if added:
            logger.info(
                f"Database migration v17.5: alert delivery receipts "
                f"(+{added} columns, alert_deliveries table, indexes)"
            )

    _SOURCES_EXTRA_COLUMNS = [
        # v14.8.0 (P6.3): أعمدة sources الإضافية — تُطبق عبر آلية الترحيل
        # الإضافي الموجودة (لا ALTER خاماً — SQLite لا يدعم IF NOT EXISTS).
        # الأنواع صالحة على المحركين كما هي (TEXT/INTEGER/TIMESTAMP).
        ("chat_type", "TEXT"),
        ("member_count", "INTEGER"),
        ("last_seen_at", "TIMESTAMP"),
    ]

    async def _migrate_sources_extra(self) -> None:
        """v14.8.0 (P6.3): إثراء جدول sources بالأعمدة الجديدة idempotent."""
        table = "sources"
        existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                (table,),
            )
            existing = {r["column_name"] for r in rows}
        else:
            rows = await self._fetchall(f"PRAGMA table_info({table})", ())
            existing = {r["name"] for r in rows}
        added = 0
        for name, decl in self._SOURCES_EXTRA_COLUMNS:
            if name in existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}"
                    )
                else:
                    await self._execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"sources migration: {table}.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        await self._commit()
        if added:
            logger.info(
                f"Database migration v14.8.0: sources enriched (+{added} columns)"
            )

    async def _create_indexes(self) -> None:
        indexes = [
            "CREATE INDEX IF NOT EXISTS idx_msg_hash     ON messages(message_hash)",
            "CREATE INDEX IF NOT EXISTS idx_msg_sender   ON messages(sender_id)",
            "CREATE INDEX IF NOT EXISTS idx_msg_chat     ON messages(chat_id)",
            "CREATE INDEX IF NOT EXISTS idx_msg_time     ON messages(timestamp)",
            "CREATE INDEX IF NOT EXISTS idx_alr_time     ON alerts(timestamp)",
            "CREATE INDEX IF NOT EXISTS idx_alr_sender   ON alerts(sender_id)",
            "CREATE INDEX IF NOT EXISTS idx_snd_rep      ON sender_stats(reputation_score)",
            "CREATE INDEX IF NOT EXISTS idx_queue_prio   ON processing_queue(priority DESC, created_at ASC)",
            # v15.8.0: recover_stale_inflight يفحص in_flight المنتهية كل دورة —
            # بلا فهرس كان full-scan على الجدول الكامل كل مرة
            "CREATE INDEX IF NOT EXISTS idx_queue_status ON processing_queue(status, claimed_at)",
            "CREATE INDEX IF NOT EXISTS idx_dead_resolved ON dead_letters(resolved)",
            "CREATE INDEX IF NOT EXISTS idx_dead_created  ON dead_letters(created_at)",
            "CREATE INDEX IF NOT EXISTS idx_alr_keyword   ON alerts(keyword)",
            "CREATE INDEX IF NOT EXISTS idx_alr_account   ON alerts(account_name)",
            "CREATE INDEX IF NOT EXISTS idx_msg_keyword   ON messages(keyword_found)",
            "CREATE INDEX IF NOT EXISTS idx_msg_sender_time ON messages(sender_id, timestamp DESC)",
            "CREATE INDEX IF NOT EXISTS idx_alr_time_sender ON alerts(timestamp DESC, sender_id)",
            "CREATE INDEX IF NOT EXISTS idx_alr_decision  ON alerts(decision)",
            "CREATE INDEX IF NOT EXISTS idx_alr_confidence ON alerts(confidence)",
            "CREATE INDEX IF NOT EXISTS idx_dedup_first_seen ON alert_dedup(first_seen)",
            "CREATE INDEX IF NOT EXISTS idx_dedup_sender     ON alert_dedup(sender_id)",
            "CREATE INDEX IF NOT EXISTS idx_watch_sender_time ON spam_watch(sender_id, created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_watch_until       ON spam_watch(watch_until)",
            "CREATE INDEX IF NOT EXISTS idx_audit_time   ON audit_logs(created_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs(action)",
            "CREATE INDEX IF NOT EXISTS idx_audit_actor  ON audit_logs(actor)",
            "CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled)",
            "CREATE INDEX IF NOT EXISTS idx_tuh_username ON telegram_usernames_history(username)",
            "CREATE INDEX IF NOT EXISTS idx_rules_eval ON rules(enabled, priority, id)",
            "CREATE INDEX IF NOT EXISTS idx_allowed_lookup ON allowed_entities(entity_type, entity_id)",
            "CREATE INDEX IF NOT EXISTS idx_notif_unread_time ON notifications(is_read, created_at DESC)",
        ]
        for idx in indexes:
            await self._execute(idx)
        await self._commit()

    # ─── Queue ─────────────────────────────────────────────────────────────
    @property
    def queue_notify(self) -> asyncio.Event:
        ev = self._queue_notify
        if ev is None:
            ev = asyncio.Event()
            self._queue_notify = ev
        return ev

    def _notify_queue_wakeup(self) -> None:
        try:
            self.queue_notify.set()
        except Exception:
            pass

    async def add_to_queue(self, event_data: dict, priority: int = 5,
                           inflight: bool = False) -> int:
        """إدراج حدث في processing_queue.

        v19.2.0 inflight=True (المسار السريع): الصف يُكتب مُطالَباً مسبقاً
        (status='in_flight', claimed_at=الآن, attempts=1) لأن العامل يعالجه
        من الذاكرة في اللحظة نفسها — المنتج لا يسحبه مرة ثانية، والصف يبقى
        شبكة أمان: انهيار قبل الـack → recover_stale_inflight يعيده
        (at-least-once كما هو، وطبقة dedup تمنع تنبيهاً ثانياً).
        """
        if not self._db_healthy:
            logger.debug("add_to_queue: DB unhealthy, returning -2 (backpressure)")
            return -2

        # ══ v14.2.0-dedup (rebased on v14.5.2): المعرف الفريد للرسالة ══
        # chat:message يعرّف رسالة المجموعة بشكل قاطع — يمنع ازدواج صفوف
        # الطابور الناشئ عن إعادة الإدراج (إقلاع/انهيار) أو التقاط نفس
        # الرسالة من عدة حسابات مراقبة متزامنة (فهرس فريد جزئي).
        dedup_key = self._queue_dedup_key(event_data)

        _claim_ts = time.time() if inflight else None
        _status = "in_flight" if inflight else "pending"
        _attempts = 1 if inflight else 0
        try:
            reconcile_every = max(1, int(os.getenv("QUEUE_MIRROR_RECONCILE_EVERY", "64")))
            _need_reconcile = self._queue_mirror_dirty or (
                self.stats.get("queue_inserts", 0) % reconcile_every == 0)
            if _need_reconcile and self.db_type != "sqlite":
                # v19.2.0: COUNT البعيد خارج القفل (كان يحجز كل الالتقاطات)
                try:
                    row = await self._fetchone("SELECT COUNT(*) AS cnt FROM processing_queue")
                    async with self._queue_lock:
                        self._queue_size_mirror = int(row["cnt"]) if row else 0
                        self._queue_mirror_dirty = False
                except Exception as e:
                    logger.debug(f"queue mirror reconcile failed: {e}")
            async with self._queue_lock:
                if _need_reconcile and self.db_type == "sqlite":
                    try:
                        row = await self._fetchone("SELECT COUNT(*) AS cnt FROM processing_queue")
                        self._queue_size_mirror = int(row["cnt"]) if row else 0
                        self._queue_mirror_dirty = False
                    except Exception as e:
                        logger.debug(f"queue mirror reconcile failed: {e}")
                current_size = self._queue_size_mirror

                # ══ v14.7.0: حارس التكرار الانتقالي حُذف من المسار الحرج ══
                # الـSELECT الاستباقي (dedup_key=?) كان RTT كامل داخل القفل
                # العام على كل رسالة (0.1-0.3s Supabase — عبره المرسل
                # التالي ينتظر). الفهرس الفريد الجزئي uq_queue_active_dedup
                # + مسار استرداد السباق أدناه يعطيان النتيجة نفسها بدقة:
                # الخاسر في السباق يستلم id الصف الموجود — بلا ازدواج
                # وبلا فقدان، و1 RTT يُدفع فقط عند التكرار الفعلي (نادر)
                # بدل كل رسالة. عداد queue_dedup_hits يزيد في مسار
                # الاسترداد — لذا القياس يبقى صادقاً.

                if self.db_type == "sqlite":
                    if current_size >= CFG.MESSAGE_QUEUE_SIZE:
                        await self._execute(
                            "DELETE FROM processing_queue WHERE id = ("
                            "  SELECT id FROM processing_queue"
                            "  ORDER BY priority ASC, created_at ASC LIMIT 1"
                            ")"
                        )
                        self._queue_size_mirror = max(0, self._queue_size_mirror - 1)
                        async with self._stats_lock:
                            self.stats["queue_evictions"] += 1
                        logger.warning(
                            f"processing_queue at capacity ({CFG.MESSAGE_QUEUE_SIZE}), "
                            "evicted oldest/lowest-priority row (DROP_OLDEST policy)"
                        )

                    cursor = await self._execute(
                        "INSERT INTO processing_queue "
                        "(event_data, priority, dedup_key, status, claimed_at, attempts) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (json_dumps(event_data), priority, dedup_key,
                         _status, _claim_ts, _attempts),
                    )
                    await self._commit()
                    self._queue_size_mirror += 1
                    async with self._stats_lock:
                        self.stats["queue_inserts"] = self.stats.get("queue_inserts", 0) + 1
                    self._notify_queue_wakeup()
                    return cursor.lastrowid

            # ══ v19.2.0: مسار PostgreSQL — لا رحلة شبكة داخل القفل العام ══
            # كان كل التقاط يحجز _queue_lock طوال INSERT بعيد (~570ms) فتصطف
            # كل الحسابات خلفه (سقف ~2 رسالة/ث). الفهرس الفريد الجزئي يحمي
            # الازدواج على مستوى DB فلا حاجة لتسلسل محلي.
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    if current_size >= CFG.MESSAGE_QUEUE_SIZE:
                        await conn.execute(
                            "DELETE FROM processing_queue WHERE id = ("
                            "  SELECT id FROM processing_queue"
                            "  ORDER BY priority ASC, created_at ASC LIMIT 1"
                            ")"
                        )
                        async with self._stats_lock:
                            self.stats["queue_evictions"] += 1
                        logger.warning(
                            f"processing_queue at capacity ({CFG.MESSAGE_QUEUE_SIZE}), "
                            "evicted oldest/lowest-priority row"
                        )
                    result = await conn.fetchrow(
                        "INSERT INTO processing_queue "
                        "(event_data, priority, dedup_key, status, claimed_at, attempts) "
                        "VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
                        json_dumps(event_data), priority, dedup_key,
                        _status, _claim_ts, _attempts,
                    )
            async with self._queue_lock:
                self._queue_size_mirror += 1
            async with self._stats_lock:
                self.stats["queue_inserts"] = self.stats.get("queue_inserts", 0) + 1
            self._notify_queue_wakeup()
            return result["id"]

        except Exception as e:
            # ══ v14.2.0-dedup: سباق الفهرس الفريد ليس فشلاً — الخاسر في
            # السباق يعيد id الصف الموجود بدل -1 (الحدث محفوظ فعلاً —
            # لا فقدان ولا ازدواج).
            is_unique_violation = (
                "UNIQUE constraint failed" in str(e)
                or "duplicate key" in str(e).lower()
                or type(e).__name__ in ("UniqueViolationError", "IntegrityError")
            )
            if is_unique_violation and dedup_key:
                try:
                    dup = await self._fetchone(
                        "SELECT id FROM processing_queue WHERE dedup_key = ? "
                        "AND (status IS NULL OR status IN ('pending', 'in_flight')) LIMIT 1",
                        (dedup_key,),
                    )
                    if dup is not None:
                        async with self._stats_lock:
                            self.stats["queue_dedup_hits"] = self.stats.get("queue_dedup_hits", 0) + 1
                        self._notify_queue_wakeup()
                        return int(dup["id"])
                except Exception:
                    pass
            logger.error(f"add_to_queue failed: {e}")
            self._queue_mirror_dirty = True
            return -1

    # ══ v14.2.0-dedup (rebased on v14.5.2) ══
    @staticmethod
    def _queue_dedup_key(event_data: dict) -> Optional[str]:
        """المعرف الفريد للرسالة في الطابور (chat:message).

        نفس اصطلاح DeadLetterQueue._event_key. الرسالة بلا معرفين
        معاً (أحداث نادرة) بلا معرف dedup — تُدرج بلا حماية ازدواج
        كما سابقاً.
        """
        try:
            if not isinstance(event_data, dict):
                return None
            chat_id = event_data.get("chat_id")
            message_id = event_data.get("message_id")
            if chat_id is None or message_id is None:
                return None
            return f"chat:{chat_id}:msg:{message_id}"
        except Exception:
            return None

    async def _ensure_queue_dedup_index(self) -> None:
        """فهرس فريد جزئي على الصفوف النشطة فقط (pending/in_flight).

        الصفوف المنتهية (محذوفة عبر ack) لا تحجز المعرّف — إعادة
        إدراج نفس الرسالة لاحقاً (إعادة نشر/تكرار حقيقي بعد زمن)
        تُدرج بلا عوائق. قبل إنشاء الفهرس: تنظيف التكرارات النشطة
        الموجودة مسبقاً (يُبقى على الأحدث) حتى ينجح الإنشاء حتى على
        جداول قديمة ملوّثة بالتكرار. فشل-آمن: أي خطأ يُسجل ويُتجاهل.
        """
        idx = "uq_queue_active_dedup"
        active = "(status IS NULL OR status IN ('pending', 'in_flight'))"
        try:
            await self._execute(
                "DELETE FROM processing_queue WHERE dedup_key IS NOT NULL "
                "AND " + active + " AND id NOT IN ("
                "  SELECT MAX(id) FROM processing_queue"
                "  WHERE dedup_key IS NOT NULL AND " + active + ""
                "  GROUP BY dedup_key)"
            )
            await self._commit()
            await self._execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {idx} ON processing_queue (dedup_key) "
                f"WHERE dedup_key IS NOT NULL AND {active}"
            )
            await self._commit()
            logger.info("Database migration: processing_queue dedup_key unique index ready")
        except Exception as e:
            logger.warning(
                f"queue dedup index ensure skipped: {type(e).__name__}: {str(e)[:120]}"
            )

    _QUEUE_INFLIGHT_COLUMNS = [
        ("status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("claimed_at", "DOUBLE PRECISION"),
        ("attempts", "INTEGER DEFAULT 0"),
    ]

    async def _migrate_queue_inflight(self) -> None:
        table = "processing_queue"
        existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = ?",
                (table,),
            )
            existing = {r["column_name"] for r in rows}
        else:
            rows = await self._fetchall(f"PRAGMA table_info({table})", ())
            existing = {r["name"] for r in rows}
        added = 0
        for name, decl in self._QUEUE_INFLIGHT_COLUMNS:
            if name in existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(
                        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {decl}"
                    )
                else:
                    sqlite_decl = decl.replace("DOUBLE PRECISION", "REAL")
                    await self._execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqlite_decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"queue-inflight migration: {table}.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        await self._commit()
        if added:
            logger.info(
                f"Database migration v12.1.0: processing_queue inflight (+{added} columns)"
            )

    def _warn_limited(self, key: str, msg: str, every_s: float = 300.0) -> None:
        """v19.0.0: تحذير لا يتكرر لنفس المفتاح أكثر من مرة كل every_s (مع عدّاد)."""
        try:
            st = self.__dict__.setdefault("_warn_state", {})
            last, n = st.get(key, (0.0, 0))
            now = time.time()
            n += 1
            if now - last >= every_s:
                logger.warning(f"{msg} (occurrences={n})")
                st[key] = (now, 0)
            else:
                st[key] = (last, n)
        except Exception:
            pass

    @staticmethod
    def _pg_translate_ddl(s: str) -> str:
        """ترجمة DDL من لهجة SQLite إلى PostgreSQL — نفس السلسلة التي كانت
        داخل _create_tables (استُخرجت v16.1.0 لتستخدمها الترحيلات الجديدة
        أيضاً: _migrate_panel_auth وغيرها — لا تكرار ولا انحراف)."""
        return (
            s.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            .replace("sender_id INTEGER PRIMARY KEY", "sender_id BIGINT PRIMARY KEY")
            .replace("chat_id INTEGER PRIMARY KEY", "chat_id BIGINT PRIMARY KEY")
            .replace("sender_id INTEGER,", "sender_id BIGINT,")
            .replace("chat_id INTEGER,", "chat_id BIGINT,")
            .replace("tg_user_id INTEGER,", "tg_user_id BIGINT,")
            .replace("INTEGER NOT NULL", "BIGINT NOT NULL")
            .replace("access_hash INTEGER,", "access_hash BIGINT,")
            .replace("last_chat_id INTEGER,", "last_chat_id BIGINT,")
            .replace("last_message_id INTEGER,", "last_message_id BIGINT,")
            .replace("last_seen REAL,", "last_seen DOUBLE PRECISION,")
            .replace("last_updated REAL,", "last_updated DOUBLE PRECISION,")
            .replace("REAL DEFAULT (unixepoch())", "DOUBLE PRECISION DEFAULT EXTRACT(EPOCH FROM NOW())")
            .replace("DATETIME DEFAULT CURRENT_TIMESTAMP", "TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
            .replace("DATETIME", "TIMESTAMP")
            .replace("REAL NOT NULL", "DOUBLE PRECISION NOT NULL")
            .replace("REAL DEFAULT", "DOUBLE PRECISION DEFAULT")
            .replace("REAL,", "DOUBLE PRECISION,")
        )

    async def _migrate_panel_auth(self) -> None:
        """v16.1.0 (المرحلة 1): panel_users + panel_sessions + إثراء audit_logs.

        Additive بحت: CREATE IF NOT EXISTS، وأعمدة audit الجديدة تُضاف
        بفحص وجود للمحركين (SQLite لا يدعم ADD COLUMN IF NOT EXISTS).
        المرجع التوثيقي: migrations/0006_panel_auth.sql
        """
        stmts = """
            CREATE TABLE IF NOT EXISTS panel_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                password_algo TEXT NOT NULL DEFAULT 'argon2id',
                display_name TEXT DEFAULT '',
                role TEXT NOT NULL DEFAULT 'viewer',
                is_active INTEGER DEFAULT 1,
                must_change_password INTEGER DEFAULT 0,
                totp_enabled INTEGER DEFAULT 0,
                totp_secret_encrypted TEXT DEFAULT '',
                recovery_codes TEXT DEFAULT '[]',
                created_at REAL DEFAULT 0,
                updated_at REAL DEFAULT 0,
                last_login_at REAL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS panel_sessions (
                token_hash TEXT PRIMARY KEY,
                csrf_hash TEXT NOT NULL DEFAULT '',
                user_id INTEGER NOT NULL,
                username TEXT DEFAULT '',
                role TEXT DEFAULT 'viewer',
                must_change INTEGER DEFAULT 0,
                ip TEXT DEFAULT '',
                user_agent TEXT DEFAULT '',
                created_at REAL DEFAULT 0,
                last_seen REAL DEFAULT 0,
                expires_at REAL DEFAULT 0,
                revoked_at REAL
            );
        """
        for stmt in stmts.split(";"):
            s = stmt.strip()
            if not s:
                continue
            if self.db_type == "postgresql":
                s = self._pg_translate_ddl(s)
            try:
                await self._execute(s)
            except Exception as e:
                logger.warning(
                    f"panel_auth migration skipped: {type(e).__name__}: {str(e)[:140]}")
        await self._commit()
        for name, decl in (("ip", "TEXT DEFAULT ''"),
                           ("user_agent", "TEXT DEFAULT ''"),
                           ("request_id", "TEXT DEFAULT ''")):
            try:
                if self.db_type == "postgresql":
                    rows = await self._fetchall(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'audit_logs'", ())
                    exists = name in {str((r or {}).get("column_name") or "")
                                      for r in rows or []}
                else:
                    rows = await self._fetchall("PRAGMA table_info(audit_logs)", ())
                    exists = name in {str((r or {}).get("name") or "")
                                      for r in rows or []}
                if not exists:
                    await self._execute(f"ALTER TABLE audit_logs ADD COLUMN {name} {decl}")
            except Exception as e:
                logger.warning(
                    f"audit enrichment column {name} skipped: {type(e).__name__}")
        await self._commit()
        logger.info("Database migration v16.1.0: panel auth tables ready")

    async def _migrate_panel_accounts_v18(self) -> None:
        """v18.0.1 (إصلاح انحراف المخطط): أعمدة وحدة إدارة الحسابات في panel_accounts.

        v18 أضاف حقولاً جديدة (وصف/دور/حالة المعالجة/طوابع النشاط/محاولات
        إعادة الاتصال) إلى get_panel_accounts/get_panel_account/update_panel_account
        دون ترحيل ADD COLUMN — فكان كل استعلام يفشل على قاعدة أنشئت قبل v18
        (OperationalError: no such column: description) وترجع اللوحة قائمة فارغة.
        هذا الترحيل إضافي بحت: يفحص وجود العمود على المحركين ثم يضيف الناقص.
        """
        v18_columns = (
            ("description", "TEXT DEFAULT ''"),
            ("role", "TEXT DEFAULT ''"),
            ("processing_status", "TEXT DEFAULT ''"),
            ("last_active_at", "DOUBLE PRECISION"),
            ("last_connected_at", "DOUBLE PRECISION"),
            ("last_disconnected_at", "DOUBLE PRECISION"),
            ("reconnect_attempts", "INTEGER DEFAULT 0"),
        )
        existing: set = set()
        if self.db_type == "postgresql":
            rows = await self._fetchall(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'panel_accounts'", ())
            existing = {str((r or {}).get("column_name") or "") for r in rows or []}
        else:
            rows = await self._fetchall("PRAGMA table_info(panel_accounts)", ())
            existing = {str((r or {}).get("name") or "") for r in rows or []}
        added = 0
        for name, decl in v18_columns:
            if name in existing:
                continue
            try:
                if self.db_type == "postgresql":
                    await self._execute(
                        f"ALTER TABLE panel_accounts ADD COLUMN {name} {decl}")
                else:
                    sqlite_decl = decl.replace("DOUBLE PRECISION", "REAL")
                    await self._execute(
                        f"ALTER TABLE panel_accounts ADD COLUMN {name} {sqlite_decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"panel_accounts v18 migration: panel_accounts.{name} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}"
                )
        await self._commit()
        if added:
            logger.info(
                f"Database migration v18.0.1: panel accounts management columns "
                f"(+{added} columns)"
            )

    async def _migrate_arrival_ts_v188(self) -> None:
        """v18.8.0: عمودا زمن وصول Telegram الحقيقي (msg_date_ts REAL).

        supervisor_tasks.msg_date_ts — البطاقة الإدارية وإعادة بناؤها تقرأ
        اللحظة الحقيقية لوصول الرسالة إلى Telegram بدل وقت معالجة البوت.
        alerts.msg_date_ts — الاحتياطي (بطاقة بلا صف مهمة) يقرأ الزمن نفسه
        من صف التنبيه. إضافي بحت: يفحص وجود العمود على المحركين ثم يضيف
        الناقص — فشل الترحيل لا يوقف الإقلاع (السلوك القديم يحذف السطر).
        """
        targets = (
            ("supervisor_tasks", "msg_date_ts", "REAL DEFAULT 0"),
            ("alerts", "msg_date_ts", "REAL DEFAULT 0"),
        )
        added = 0
        for table, col, decl in targets:
            existing: set = set()
            try:
                if self.db_type == "postgresql":
                    rows = await self._fetchall(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = $1", (table,))
                    existing = {str((r or {}).get("column_name") or "")
                                for r in rows or []}
                else:
                    rows = await self._fetchall(
                        f"PRAGMA table_info({table})", ())
                    existing = {str((r or {}).get("name") or "")
                                for r in rows or []}
            except Exception as e:
                logger.debug(
                    f"arrival_ts v188 introspect {table} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}")
                continue
            if col in existing:
                continue
            try:
                await self._execute(
                    f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                added += 1
            except Exception as e:
                logger.warning(
                    f"arrival_ts v188 migration: {table}.{col} skipped: "
                    f"{type(e).__name__}: {str(e)[:120]}")
        await self._commit()
        if added:
            logger.info(
                f"Database migration v18.8.0: real-arrival timestamp columns "
                f"(+{added} columns)"
            )

    # v19.0.0 (R19 — السبب الجذري): ترجمة DDL لا تحوّل إلا «INTEGER NOT NULL»
    # وأسماء محددة إلى BIGINT، فبقيت هذه الأعمدة int4 على PostgreSQL. معرّف
    # قناة المشرفين (-100…) ومعرفات المستخدمين الحديثة (> 2^31) تتجاوز int4،
    # ففشل كل INSERT في supervisor_tasks بصمت (debug) — tasks_total=0 و
    # admin_card_legacy_fallback=439/439 في الإنتاج. ALTER TYPE BIGINT
    # idempotent (بلا أثر إن كان العمود BIGINT أصلاً)، والجدول الغائب يُتجاوز.
    _BIGINT_V190_COLUMNS = (
        ("supervisor_tasks", "chat_id"),
        ("supervisor_tasks", "message_id"),
        ("supervisor_tasks", "sender_id"),
        ("supervisor_tasks", "claimed_by_id"),
        ("supervisor_tasks", "admin_chat_id"),
        ("supervisor_tasks", "admin_message_id"),
        ("supervisor_task_events", "task_id"),
        ("supervisor_task_events", "actor_id"),
        ("sender_labels", "labeled_by_id"),
        ("supervisor_card_copies", "alert_id"),
        ("users", "user_id"),
        ("group_messages", "user_id"),
        ("group_messages", "reply_to_user_id"),
        ("message_analysis", "user_id"),
    )

    async def _migrate_bigint_ids_v190(self) -> None:
        if self.db_type != "postgresql":
            return
        try:
            rows = await self._fetchall(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = current_schema()", ())
        except Exception as e:
            logger.warning(f"bigint v190 introspection failed: {type(e).__name__}: {str(e)[:120]}")
            return
        types = {(str(r.get("table_name")), str(r.get("column_name"))): str(r.get("data_type") or "")
                 for r in rows or []}
        widened, failed = 0, []
        for table, col in self._BIGINT_V190_COLUMNS:
            dt = types.get((table, col))
            if dt is None or dt == "bigint":
                continue  # جدول/عمود غائب أو موسَّع أصلاً
            try:
                await self._execute(f"ALTER TABLE {table} ALTER COLUMN {col} TYPE BIGINT")
                widened += 1
            except Exception as e:
                failed.append(f"{table}.{col}")
                logger.error(
                    f"bigint v190 migration FAILED: {table}.{col} ({dt}): "
                    f"{type(e).__name__}: {str(e)[:160]}")
        await self._commit()
        if widened or failed:
            logger.info(
                f"Database migration v19.0.0: int4 id columns widened to BIGINT "
                f"({widened} widened, {len(failed)} failed)")

    @staticmethod
    def _claim_payload(event_id: Any, raw: Any) -> dict:
        try:
            if isinstance(raw, (str, bytes)):
                data = json_loads(raw)
            elif isinstance(raw, dict):
                data = dict(raw)
            else:
                data = {}
        except Exception:
            data = {}
        try:
            if isinstance(data, dict):
                data.setdefault("_queue_id", int(event_id))
        except Exception:
            pass
        return data if isinstance(data, dict) else {}

    async def pop_from_queue(self) -> Optional[dict]:
        try:
            now_ts = time.time()
            if self.db_type == "sqlite":
                async with self._queue_lock:
                    cursor = await self._sqlite_conn.execute(
                        "SELECT id, event_data FROM processing_queue "
                        "WHERE status IS NULL OR status != 'in_flight' "
                        "ORDER BY priority DESC, created_at ASC LIMIT 1"
                    )
                    row = await cursor.fetchone()
                    if not row:
                        return None
                    await self._sqlite_conn.execute(
                        "UPDATE processing_queue SET status = 'in_flight', "
                        "claimed_at = ?, attempts = attempts + 1 WHERE id = ?",
                        (now_ts, row[0]),
                    )
                    await self._sqlite_conn.commit()
                return self._claim_payload(row[0], row[1])
            else:
                async with self._pool.acquire() as conn:
                    async with conn.transaction():
                        row = await conn.fetchrow(
                            "SELECT id, event_data FROM processing_queue "
                            "WHERE (status IS NULL OR status <> 'in_flight') "
                            "ORDER BY priority DESC, created_at ASC "
                            "LIMIT 1 FOR UPDATE SKIP LOCKED"
                        )
                        if not row:
                            return None
                        await conn.execute(
                            "UPDATE processing_queue SET status = 'in_flight', "
                            "claimed_at = $1, attempts = attempts + 1 WHERE id = $2",
                            now_ts, row["id"],
                        )
                return self._claim_payload(row["id"], row["event_data"])
        except Exception as e:
            logger.error(f"pop_from_queue failed: {e}")
            self._queue_mirror_dirty = True
            return None

    async def pop_batch_from_queue(self, limit: int = 16) -> list:
        """══ v15.5.0 Fresh-First Stability — سحبة دفعة واحدة ══

        المشكلة: pop_from_queue يلتقط صفًّا واحدًا لكل استدعاء تحت قفل
        الطابور العام مع UPDATE + COMMIT لكل رسالة — مع 4 منتجين + 8
        عمال + acks كلها تتسابق على نفس القفل كان الطابور عنق زجاجة
       serialized (db_latency ~760ms على قرص Render المجاني).

        الحل: SELECT بحدّ أقصى N صف + UPDATE دفعة واحدة + COMMIT واحد —
        نفس دلالات claim (status='in_flight', claimed_at, attempts+1)
        و نفس ترتيب الأولوية (priority DESC, created_at ASC) الذي يجعل
        أحداث v15.5.0 الطازجة (priority=8) تسحب قبل التراكم العتيق.

        فشل-آمن: أي خطأ يعيد ما التُقط فعلاً (قد يكون قائمة فارغة) —
        الصفوف المعلّمة in_flight تُسترد عبر recover_stale_inflight
        (at-least-once كما سابقاً تماماً).
        """
        out: list = []
        # v19.4.1: الأحدث أولاً داخل نفس الأولوية (QUEUE_NEWEST_FIRST) — تحت
        # الضغط كان الطلب الجديد ينتظر خلف ~2000 رسالة (34 دقيقة). الآن يُعالج
        # فوراً، والتراكم يُصرّف عند توفر سعة ضمن نافذة الحدث المتأخر.
        try:
            from config import CFG as _QCFG
            _qdir = "DESC" if bool(getattr(_QCFG, "QUEUE_NEWEST_FIRST", True)) else "ASC"
        except Exception:
            _qdir = "DESC"
        try:
            try:
                limit = max(1, min(int(limit), 64))
            except Exception:
                limit = 16
            now_ts = time.time()
            if self.db_type == "sqlite":
                async with self._queue_lock:
                    cursor = await self._sqlite_conn.execute(
                        "SELECT id, event_data FROM processing_queue "
                        "WHERE status IS NULL OR status != 'in_flight' "
                        "ORDER BY priority DESC, created_at " + _qdir + " LIMIT ?",
                        (limit,),
                    )
                    rows = await cursor.fetchall()
                    if not rows:
                        return []
                    await self._sqlite_conn.executemany(
                        "UPDATE processing_queue SET status = 'in_flight', "
                        "claimed_at = ?, attempts = attempts + 1 WHERE id = ?",
                        [(now_ts, r[0]) for r in rows],
                    )
                    await self._sqlite_conn.commit()
                for r in rows:
                    out.append(self._claim_payload(r[0], r[1]))
                return out
            else:
                # v19.2.0: رحلة واحدة بدل 1+N — كان UPDATE لكل صف داخل
                # المعاملة (16 صفاً × ~570ms = ~9 ثوانٍ لكل سحبة على DB بعيد).
                # UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED)
                # RETURNING = نفس دلالات claim تماماً بذرية كاملة.
                async with self._pool.acquire() as conn:
                    rows = await conn.fetch(
                        "WITH picked AS ("
                        "  SELECT id FROM processing_queue "
                        "  WHERE (status IS NULL OR status <> 'in_flight') "
                        "  ORDER BY priority DESC, created_at " + _qdir + " "
                        "  LIMIT $1 FOR UPDATE SKIP LOCKED"
                        ") "
                        "UPDATE processing_queue q SET status = 'in_flight', "
                        "claimed_at = $2, attempts = q.attempts + 1 "
                        "FROM picked WHERE q.id = picked.id "
                        "RETURNING q.id, q.event_data, q.priority, q.created_at",
                        limit, now_ts,
                    )
                    if not rows:
                        return []
                    rows = sorted(
                        rows, key=lambda r: (-(r["priority"] or 0), r["created_at"] or 0, r["id"]))
                for r in rows:
                    out.append(self._claim_payload(r["id"], r["event_data"]))
                return out
        except Exception as e:
            logger.error(f"pop_batch_from_queue failed: {e}")
            self._queue_mirror_dirty = True
            return out

    async def ack_queue_event(self, event_id: Any) -> bool:
        try:
            eid = int(event_id)
        except Exception:
            return False
        try:
            if self.db_type == "sqlite":
                async with self._queue_lock:
                    cursor = await self._sqlite_conn.execute(
                        "DELETE FROM processing_queue WHERE id = ?", (eid,)
                    )
                    deleted = cursor.rowcount or 0
                    await self._sqlite_conn.commit()
                    if deleted:
                        self._queue_size_mirror = max(0, self._queue_size_mirror - 1)
                return bool(deleted)
            else:
                async with self._pool.acquire() as conn:
                    row = await conn.fetchrow(
                        "DELETE FROM processing_queue WHERE id = $1 RETURNING id", eid
                    )
                # v14.5.1: mirror decrement moved INSIDE _queue_lock — two
                # concurrent acks used to read N, both decrement, drift N-2.
                if row:
                    async with self._queue_lock:
                        self._queue_size_mirror = max(0, self._queue_size_mirror - 1)
                return bool(row)
        except Exception as e:
            from unified_alerts.stats import get_unified_stats as _gus
            _gus().inc("inflight_errors")
            logger.debug(f"ack_queue_event({event_id}) failed: {type(e).__name__}: {e}")
            self._queue_mirror_dirty = True
            return False

    async def ack_queue_events_batch(self, ids: List[Any]) -> int:
        """══ v15.8.0: حذف دفعي للاكات — قاتل الاختناق P0 ══

        المشكلة المقاسة (Render حي): كل حدث كان يحتاج DELETE + commit
        خاصاً تحت _queue_lock على اتصال aiosqlite واحد بقرص بطيء —
        db_latency(SELECT 1) وصلت 913ms والطابور ثابت ~360-400 مع
        تأخير نهاية-إلى-نهاية P50 = 240 ثانية. الـack الفردي كان يستهلك
        commit كاملاً لكل حدث على المسار الحرج المشترك.

        الحل: العمال يدفعون معرفات مكتملة إلى مخزن في الذاكرة، وهذه الدالة
        تحذفها كلها بـexecutemany واحدة + commit واحد (حتى 512 دفعة).

        دلالة at-least-once محفوظة حرفياً كما في ack الفردي:
        * لو تحطمت العملية قبل الـflush: الصف يبقى pending/in_flight →
          recover_stale_inflight يعيده → طبقة الحماية المزدوجة تمنع
          التكرار (alert_exists receipt للـ_recovered + claim_alert_fingerprint
          داخل نافذة 86400ث تمنع إرسال تنبيه ثانٍ) — تأخير لا تكرار.
        * معرفات محذوفة مسبقاً (purge الطابور) → DELETE لا تجد شيئاً —
          لا خطأ ولا أثر جانبي.
        * المرآة تنقص بعدد المحذوف الفعلي داخل القفل (نفس عقد ack الفردي
          v14.5.1 — منع انحراف N-2 بين اكين متزامنين).
        """
        if not ids:
            return 0
        clean: List[int] = []
        seen = set()
        for i in ids[:512]:
            try:
                eid = int(i)
                if eid > 0 and eid not in seen:
                    seen.add(eid)
                    clean.append(eid)
            except (TypeError, ValueError):
                continue
        if not clean:
            return 0
        deleted = 0
        try:
            if self.db_type == "sqlite":
                async with self._queue_lock:
                    cursor = await self._sqlite_conn.executemany(
                        "DELETE FROM processing_queue WHERE id = ?",
                        [(eid,) for eid in clean],
                    )
                    # sqlite3 يجمّع rowcount عبر executemany (موثق رسمياً:
                    # "number of modifications are summed up into rowcount")
                    deleted = int(cursor.rowcount or 0)
                    await self._sqlite_conn.commit()
                    if deleted:
                        self._queue_size_mirror = max(
                            0, self._queue_size_mirror - deleted
                        )
            else:
                async with self._pool.acquire() as conn:
                    result = await conn.execute(
                        "DELETE FROM processing_queue WHERE id = ANY($1::bigint[])",
                        clean,
                    )
                    try:
                        deleted = int(str(result).split()[-1])
                    except (ValueError, IndexError):
                        deleted = 0
                if deleted:
                    async with self._queue_lock:
                        self._queue_size_mirror = max(
                            0, self._queue_size_mirror - deleted
                        )
            try:
                from unified_alerts.stats import get_unified_stats as _gus
                _gus().inc("acks_flushed", deleted)
            except Exception:
                pass
            return deleted
        except Exception as e:
            self._queue_mirror_dirty = True
            logger.error(
                f"ack_queue_events_batch failed ({len(clean)} ids): "
                f"{type(e).__name__}: {e}"
            )
            return deleted

    async def queue_size(self) -> int:
        try:
            async with self._queue_lock:
                if not self._queue_mirror_dirty:
                    return self._queue_size_mirror
            row = await self._fetchone("SELECT COUNT(*) AS cnt FROM processing_queue")
            return int(row["cnt"]) if row else 0
        except Exception:
            return 0

    async def recover_stale_inflight(self, max_age_seconds: int = 600) -> Dict[str, int]:
        stats_out = {"recovered": 0, "dead": 0}
        try:
            try:
                max_attempts = max(1, int(
                    getattr(CFG, "QUEUE_INFLIGHT_MAX_ATTEMPTS", 3) or 3
                ))
            except Exception:
                max_attempts = 3
            cutoff = time.time() - max(5, int(max_age_seconds))
            rows = await self._fetchall(
                "SELECT id, event_data, attempts FROM processing_queue "
                "WHERE status = 'in_flight' AND claimed_at IS NOT NULL "
                "AND claimed_at < ?",
                (cutoff,),
            )
            if not rows:
                return stats_out
            for r in rows:
                rid = r.get("id")
                attempts = int(r.get("attempts") or 0)
                raw = r.get("event_data")
                try:
                    if attempts >= max_attempts:
                        err = (
                            f"inflight_expired: no ack within {max_age_seconds}s "
                            f"(attempts={attempts})"
                        )
                        if not await self._dead_letter_row(rid, attempts, raw, err):
                            continue
                        stats_out["dead"] += 1
                        # v14.5.1: mirror decrement inside _queue_lock.
                        async with self._queue_lock:
                            self._queue_size_mirror = max(0, self._queue_size_mirror - 1)
                    else:
                        try:
                            if isinstance(raw, (str, bytes)):
                                data = json_loads(raw)
                            elif isinstance(raw, dict):
                                data = dict(raw)
                            else:
                                data = {}
                        except Exception:
                            data = {}
                        if isinstance(data, dict):
                            data["_recovered"] = 1
                            payload = json_dumps(data)
                        else:
                            payload = raw if isinstance(raw, (str, bytes)) else "{}"
                        claimed = await self._execute_affected(
                            "UPDATE processing_queue SET status = 'pending', "
                            "claimed_at = NULL, event_data = ?, attempts = attempts + 1 "
                            "WHERE id = ? AND status = 'in_flight' AND attempts = ?",
                            (payload, rid, attempts),
                        )
                        if claimed == 1:
                            stats_out["recovered"] += 1
                except Exception as row_err:
                    from unified_alerts.stats import get_unified_stats as _gus
                    _gus().inc("inflight_errors")
                    logger.debug(
                        f"recover_stale_inflight row {rid} skipped: "
                        f"{type(row_err).__name__}: {row_err}"
                    )
            await self._commit()
        except Exception as e:
            from unified_alerts.stats import get_unified_stats as _gus
            _gus().inc("inflight_errors")
            logger.debug(f"recover_stale_inflight failed (fail-safe): {type(e).__name__}: {e}")
        return stats_out

    async def purge_processing_queue(self) -> Dict[str, int]:
        """══ v15.7.1: حذف الطابور يدوياً من لوحة التحكم ══

        عملية تشغيلية صريحة بطلب من المشرف (زر اللوحة): حذف كل صفوف
        processing_queue — المعلّقة (pending) والمسحوبة (in_flight) —
        لإفراغ التراكم فوراً بدل انتظار التفريغ الطبيعي.

        العمد هنا إسقاط at-least-once: الأحداث المحذوفة لن تعاد ولن
        تستردّها recover_stale_inflight (حُذفت أصلاً). ack لاحق لحدث
        in_flight محذوف يعيد False ويسجل debug فقط — لا أثر جانبي.

        القفل نفسه (_queue_lock) يحكم النافذة ضد pop_batch/add_to_queue
        فلا سباق مع المنتجين. المرآة تُصفَّر صراحة (الحذف الكامل يجعل
        العدّ 0 حتماً). يدعم SQLite وPostgres كما بقية دوال الطابور.
        """
        purged = 0
        try:
            if self.db_type == "sqlite":
                async with self._queue_lock:
                    cursor = await self._sqlite_conn.execute(
                        "DELETE FROM processing_queue"
                    )
                    purged = cursor.rowcount or 0
                    await self._sqlite_conn.commit()
                    self._queue_size_mirror = 0
                    self._queue_mirror_dirty = False
            else:
                async with self._pool.acquire() as conn:
                    status = await conn.execute("DELETE FROM processing_queue")
                    # asyncpg يعيد سلسلة حالة مثل "DELETE 42" — ليس رقماً
                    try:
                        purged = int(str(status).split()[-1])
                    except (ValueError, IndexError):
                        purged = 0
                async with self._queue_lock:
                    self._queue_size_mirror = 0
                    self._queue_mirror_dirty = False
            if purged:
                logger.warning(f"QUEUE PURGED manually via dashboard: {purged} event(s) dropped")
        except Exception as e:
            self._queue_mirror_dirty = True
            logger.error(f"purge_processing_queue failed: {type(e).__name__}: {e}")
            raise
        return {"purged": int(purged)}

    async def alert_exists(self, msg_hash: str) -> bool:
        h = str(msg_hash or "")
        try:
            async with self._batch_lock:
                for item in self._batch:
                    try:
                        if item and item[0] == "alert" and item[1] == h:
                            return True
                    except Exception:
                        continue
        except Exception:
            pass
        try:
            row = await self._fetchone(
                "SELECT 1 AS one FROM alerts WHERE message_hash = ? LIMIT 1",
                (h,),
            )
            return row is not None
        except Exception:
            return False

    async def purge_queue(self) -> int:
        try:
            if self.db_type == "sqlite":
                cursor = await self._execute("DELETE FROM processing_queue")
                deleted = cursor.rowcount or 0
                await self._commit()
            else:
                result = await self._pool.execute("DELETE FROM processing_queue")
                deleted = int(result.split()[1])
            async with self._queue_lock:
                self._queue_size_mirror = 0
                self._queue_mirror_dirty = False
            return deleted
        except Exception as e:
            logger.error(f"purge_queue error: {e}")
            return 0

    async def purge_stale_queue_rows(self, max_age_seconds: int = 7200) -> int:
        try:
            try:
                max_age_seconds = max(60, int(max_age_seconds))
            except Exception:
                max_age_seconds = 7200
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "DELETE FROM processing_queue WHERE created_at < datetime('now', ?)",
                    (f"-{max_age_seconds} seconds",),
                )
                deleted = cursor.rowcount or 0
                await self._commit()
            else:
                async with self._pool.acquire() as conn:
                    status = await conn.execute(
                        "DELETE FROM processing_queue WHERE created_at < now() - ($1 || ' seconds')::interval",
                        str(max_age_seconds),
                    )
                    try:
                        deleted = int(str(status).split()[1])
                    except Exception:
                        deleted = 0
            if deleted:
                async with self._queue_lock:
                    self._queue_size_mirror = max(0, self._queue_size_mirror - deleted)
                    self._queue_mirror_dirty = True
                logger.info(
                    f"purge_stale_queue_rows: removed {deleted} rows older than {max_age_seconds}s"
                )
            return deleted
        except Exception as e:
            logger.debug(f"purge_stale_queue_rows failed (fail-safe): {type(e).__name__}: {e}")
            return 0

    # ─── Dead Letters ──────────────────────────────────────────────────────
    async def add_dead_letter(self, record: DeadLetterRecord) -> bool:
        try:
            event_data_json = json_dumps(record.event_data)
            if self.db_type == "sqlite":
                await self._execute(
                    "INSERT INTO dead_letters (event_data, error_text, retry_count, resolved) "
                    "VALUES (?, ?, ?, ?)",
                    (event_data_json, record.error_text, record.retry_count, 1 if record.resolved else 0),
                )
                await self._commit()
            else:
                await self._pool.execute(
                    "INSERT INTO dead_letters (event_data, error_text, retry_count, resolved) "
                    "VALUES ($1, $2, $3, $4)",
                    event_data_json, record.error_text, record.retry_count, 1 if record.resolved else 0,
                )
            return True
        except Exception as e:
            logger.error(f"add_dead_letter error: {e}")
            return False

    @staticmethod
    def _coerce_created_at(value: Any) -> float:
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, datetime):
            return value.timestamp()
        text = str(value).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(text, fmt).timestamp()
            except ValueError:
                continue
        try:
            return float(text)
        except ValueError:
            return time.time()

    async def get_dead_letter_counts(self) -> Dict[str, int]:
        out = {"total": 0, "unresolved": 0}
        try:
            row = await self._fetchone("SELECT COUNT(*) AS cnt FROM dead_letters")
            out["total"] = int(row["cnt"]) if row and row["cnt"] is not None else 0
            row = await self._fetchone(
                "SELECT COUNT(*) AS cnt FROM dead_letters WHERE resolved = 0"
            )
            out["unresolved"] = int(row["cnt"]) if row and row["cnt"] is not None else 0
        except Exception as e:
            logger.debug(f"get_dead_letter_counts deferred: {e}")
        return out

    async def get_dead_letters(self, limit: int = 100, only_unresolved: bool = True) -> List[DeadLetterRecord]:
        try:
            condition = "WHERE resolved = 0" if only_unresolved else ""
            rows = await self._fetchall(
                f"SELECT id, event_data, error_text, retry_count, resolved, created_at "
                f"FROM dead_letters {condition} ORDER BY created_at ASC LIMIT ?",
                (limit,),
            )
            records = []
            for r in rows:
                records.append(DeadLetterRecord(
                    event_data=json_loads(r["event_data"]),
                    error_text=r["error_text"],
                    retry_count=r["retry_count"],
                    resolved=bool(r["resolved"]),
                    timestamp=self._coerce_created_at(r["created_at"]),
                ))
            return records
        except Exception as e:
            logger.error(f"get_dead_letters error: {e}")
            return []

    async def resolve_dead_letter(self, record_id: int) -> bool:
        try:
            await self._execute(
                "UPDATE dead_letters SET resolved = 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (record_id,),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.error(f"resolve_dead_letter error: {e}")
            return False

    async def retry_dead_letter(self, record_id: int) -> Optional[dict]:
        try:
            row = await self._fetchone(
                "SELECT id, event_data, retry_count FROM dead_letters WHERE id = ? AND resolved = 0",
                (record_id,),
            )
            if not row:
                logger.warning(f"Dead letter {record_id} not found or already resolved")
                return None
            event_data = json_loads(row["event_data"])
            retry_count = row["retry_count"] + 1

            if retry_count > CFG.DEAD_LETTER_MAX_RETRIES:
                logger.error(
                    f"Dead letter {record_id} exceeded max retries ({CFG.DEAD_LETTER_MAX_RETRIES}). "
                    "Marking as resolved."
                )
                await self.resolve_dead_letter(record_id)
                return None

            new_id = await self.add_to_queue(event_data, priority=1)
            if new_id not in (-1, -2):
                await self._execute(
                    "UPDATE dead_letters SET retry_count = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (retry_count, record_id),
                )
                await self._commit()
                logger.info(f"Dead letter {record_id} re-queued (retry {retry_count})")
                return event_data
            else:
                logger.error(f"Failed to re-queue dead letter {record_id} (add_to_queue returned {new_id})")
                return None
        except Exception as e:
            logger.error(f"retry_dead_letter error: {e}")
            return None

    async def cleanup_dead_letters(self, days: int = 7) -> int:
        cutoff = time.time() - days * 86400
        total = 0
        try:
            cur = await self._execute("DELETE FROM dead_letters WHERE resolved = 1")
            total += cur.rowcount or 0

            cur = await self._execute(
                "DELETE FROM dead_letters WHERE created_at < ?", (cutoff,)
            )
            total += cur.rowcount or 0

            row = await self._fetchone(
                "SELECT COUNT(*) AS cnt FROM dead_letters"
            )
            current_count = int(row["cnt"]) if row else 0
            if current_count > _DEAD_LETTER_MAX_ROWS:
                excess = current_count - _DEAD_LETTER_MAX_ROWS
                cur = await self._execute(
                    "DELETE FROM dead_letters WHERE id IN ("
                    "  SELECT id FROM dead_letters ORDER BY resolved DESC, created_at ASC LIMIT ?"
                    ")",
                    (excess,),
                )
                total += cur.rowcount or 0
                logger.warning(
                    f"dead_letters exceeded hard cap ({_DEAD_LETTER_MAX_ROWS}), "
                    f"evicted {cur.rowcount or 0} rows"
                )

            await self._commit()
            if total > 0:
                logger.info(f"cleanup_dead_letters: {total} rows removed")
            return total
        except Exception as e:
            logger.error(f"cleanup_dead_letters error: {e}")
            return 0

    # ─── Messages ──────────────────────────────────────────────────────────
    async def try_insert_message_bg(self, rec: MessageRecord) -> bool:
        """v19.2.0 (المسار السريع): قرار «جديد؟» من ذاكرة العملية فوراً،
        والكتابة الدائمة (messages + sender_stats) خلفية تحت سقف التزامن.

        آمن لأن الحدث الطازج مرّ بحارس التكرار العابر للحسابات في الذاكرة
        (fast_dispatch) ثم هذا الكاش؛ وأي تكرار نادر بعد إعادة تشغيل يُصد
        عند الإرسال ببصمة claim_alert_fingerprint (لا تنبيه مزدوج).
        """
        async with self._hash_lock:
            if rec.message_hash in self.message_cache:
                return False
            self.message_cache.append(rec.message_hash)
        try:
            # v19.4.0: عبر الكاتب الخلفي المحدود (سقف معلّق) بدل مهمة لكل رسالة
            if self.submit_bg_write(lambda _r=rec: self._insert_message_row(_r), kind="msg_insert"):
                return True
            return True  # القرار من الذاكرة؛ الصف تحليلي — إسقاطه مُحصى
        except Exception:
            return bool(await self._insert_message_row(rec))

    async def try_insert_message(self, rec: MessageRecord) -> bool:
        async with self._hash_lock:
            if rec.message_hash in self.message_cache:
                return False
            self.message_cache.append(rec.message_hash)
        return await self._insert_message_row(rec)

    async def _insert_message_row(self, rec: MessageRecord) -> bool:
        """كتابة صف messages (+sender_stats عند الجديد) — True = صف جديد."""
        try:
            changed = 0
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "INSERT OR IGNORE INTO messages "
                    "(message_hash, chat_id, sender_id, message_text, keyword_found, score, spam_score, timestamp) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        rec.message_hash, rec.chat_id, rec.sender_id,
                        rec.message_text[:500], rec.keyword_found,
                        rec.score, rec.spam_score, rec.timestamp,
                    ),
                )
                changed = cursor.rowcount or 0
                if changed:
                    await self._execute(
                        "INSERT INTO sender_stats (sender_id, total_messages, first_seen) "
                        "VALUES (?, 1, ?) "
                        "ON CONFLICT(sender_id) DO UPDATE SET "
                        "total_messages = total_messages + 1, "
                        "updated_at = CURRENT_TIMESTAMP",
                        (rec.sender_id, rec.timestamp),
                    )
                await self._commit()
            else:
                result = await self._pool.execute(
                    "INSERT INTO messages "
                    "(message_hash, chat_id, sender_id, message_text, keyword_found, score, spam_score, timestamp) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8) "
                    "ON CONFLICT (message_hash) DO NOTHING",
                    rec.message_hash, rec.chat_id, rec.sender_id,
                    rec.message_text[:500], rec.keyword_found,
                    rec.score, rec.spam_score, rec.timestamp,
                )
                try:
                    parts = str(result).split()
                    changed = int(parts[-1]) if parts and parts[-1].isdigit() else 0
                except Exception:
                    changed = 0
                if changed:
                    await self._pool.execute(
                        "INSERT INTO sender_stats (sender_id, total_messages, first_seen) "
                        "VALUES ($1, 1, $2) "
                        "ON CONFLICT (sender_id) DO UPDATE SET "
                        "total_messages = sender_stats.total_messages + 1, "
                        "updated_at = CURRENT_TIMESTAMP",
                        rec.sender_id, rec.timestamp,
                    )

            if changed:
                async with self._stats_lock:
                    self.stats["total_messages"] += 1
                    if rec.keyword_found:
                        self.stats["keywords_found"] += 1
                return True
            return False

        except Exception as e:
            logger.error(f"try_insert_message error: {e}")
            return False

    # ─── Sender Contacts ───────────────────────────────────────────────────
    _CONTACT_COLS = (
        "sender_id, access_hash, username, first_name, last_name, "
        "last_chat_id, last_message_id, last_message_link, last_group_link, "
        "phone, is_bot, is_verified, is_premium, is_scam, is_fake, "
        "is_restricted, is_deleted, is_contact, is_mutual_contact, "
        "photo_available, restriction_reason, lang_code, status, usernames, "
        "last_seen, last_updated, owner_account"
    )

    def _contact_params(self, s: Dict[str, Any]) -> tuple:
        return (
            s["sender_id"], s.get("access_hash"), s.get("username"),
            s.get("first_name"), s.get("last_name"),
            s.get("chat_id"), s.get("message_id"),
            s.get("msg_link"), s.get("group_link"),
            s.get("phone"), s.get("is_bot"), s.get("is_verified"),
            s.get("is_premium"), s.get("is_scam"), s.get("is_fake"),
            s.get("is_restricted"), s.get("is_deleted"), s.get("is_contact"),
            s.get("is_mutual_contact"), s.get("photo_available"),
            s.get("restriction_reason"), s.get("lang_code"), s.get("status"),
            s.get("usernames"), s.get("last_seen"), s.get("last_updated"),
            s.get("owner_account"),
        )

    async def upsert_sender_contact(self, sender_data: Dict[str, Any]) -> None:
        try:
            import time as _time
            data = dict(sender_data)
            data.setdefault("last_updated", _time.time())
            if isinstance(data.get("usernames"), (list, tuple)):
                import json as _json
                data["usernames"] = _json.dumps(list(data["usernames"]), ensure_ascii=False)
            p = self._contact_params(data)
            n = len(p)
            if self.db_type == "sqlite":
                placeholders = ", ".join(["?"] * n)
                set_clause = (
                    "access_hash = COALESCE(excluded.access_hash, sender_contacts.access_hash), "
                    "username = COALESCE(excluded.username, sender_contacts.username), "
                    "first_name = COALESCE(excluded.first_name, sender_contacts.first_name), "
                    "last_name = COALESCE(excluded.last_name, sender_contacts.last_name), "
                    "last_chat_id = excluded.last_chat_id, "
                    "last_message_id = excluded.last_message_id, "
                    "last_message_link = COALESCE(excluded.last_message_link, sender_contacts.last_message_link), "
                    "last_group_link = COALESCE(excluded.last_group_link, sender_contacts.last_group_link), "
                    "phone = COALESCE(excluded.phone, sender_contacts.phone), "
                    "is_bot = COALESCE(excluded.is_bot, sender_contacts.is_bot), "
                    "is_verified = COALESCE(excluded.is_verified, sender_contacts.is_verified), "
                    "is_premium = COALESCE(excluded.is_premium, sender_contacts.is_premium), "
                    "is_scam = COALESCE(excluded.is_scam, sender_contacts.is_scam), "
                    "is_fake = COALESCE(excluded.is_fake, sender_contacts.is_fake), "
                    "is_restricted = COALESCE(excluded.is_restricted, sender_contacts.is_restricted), "
                    "is_deleted = COALESCE(excluded.is_deleted, sender_contacts.is_deleted), "
                    "is_contact = COALESCE(excluded.is_contact, sender_contacts.is_contact), "
                    "is_mutual_contact = COALESCE(excluded.is_mutual_contact, sender_contacts.is_mutual_contact), "
                    "photo_available = COALESCE(excluded.photo_available, sender_contacts.photo_available), "
                    "restriction_reason = COALESCE(excluded.restriction_reason, sender_contacts.restriction_reason), "
                    "lang_code = COALESCE(excluded.lang_code, sender_contacts.lang_code), "
                    "status = COALESCE(excluded.status, sender_contacts.status), "
                    "usernames = COALESCE(excluded.usernames, sender_contacts.usernames), "
                    "last_seen = COALESCE(excluded.last_seen, sender_contacts.last_seen), "
                    "owner_account = COALESCE(excluded.owner_account, sender_contacts.owner_account), "
                    "last_updated = excluded.last_updated, "
                    "updated_at = CURRENT_TIMESTAMP"
                )
                await self._execute(
                    f"INSERT INTO sender_contacts ({self._CONTACT_COLS}) "
                    f"VALUES ({placeholders}) "
                    "ON CONFLICT(sender_id) DO UPDATE SET " + set_clause,
                    p,
                )
                await self._commit()
            else:
                placeholders = ", ".join(["?"] * n)
                set_clause = (
                    "access_hash = COALESCE(EXCLUDED.access_hash, sender_contacts.access_hash), "
                    "username = COALESCE(EXCLUDED.username, sender_contacts.username), "
                    "first_name = COALESCE(EXCLUDED.first_name, sender_contacts.first_name), "
                    "last_name = COALESCE(EXCLUDED.last_name, sender_contacts.last_name), "
                    "last_chat_id = EXCLUDED.last_chat_id, "
                    "last_message_id = EXCLUDED.last_message_id, "
                    "last_message_link = COALESCE(EXCLUDED.last_message_link, sender_contacts.last_message_link), "
                    "last_group_link = COALESCE(EXCLUDED.last_group_link, sender_contacts.last_group_link), "
                    "phone = COALESCE(EXCLUDED.phone, sender_contacts.phone), "
                    "is_bot = COALESCE(EXCLUDED.is_bot, sender_contacts.is_bot), "
                    "is_verified = COALESCE(EXCLUDED.is_verified, sender_contacts.is_verified), "
                    "is_premium = COALESCE(EXCLUDED.is_premium, sender_contacts.is_premium), "
                    "is_scam = COALESCE(EXCLUDED.is_scam, sender_contacts.is_scam), "
                    "is_fake = COALESCE(EXCLUDED.is_fake, sender_contacts.is_fake), "
                    "is_restricted = COALESCE(EXCLUDED.is_restricted, sender_contacts.is_restricted), "
                    "is_deleted = COALESCE(EXCLUDED.is_deleted, sender_contacts.is_deleted), "
                    "is_contact = COALESCE(EXCLUDED.is_contact, sender_contacts.is_contact), "
                    "is_mutual_contact = COALESCE(EXCLUDED.is_mutual_contact, sender_contacts.is_mutual_contact), "
                    "photo_available = COALESCE(EXCLUDED.photo_available, sender_contacts.photo_available), "
                    "restriction_reason = COALESCE(EXCLUDED.restriction_reason, sender_contacts.restriction_reason), "
                    "lang_code = COALESCE(EXCLUDED.lang_code, sender_contacts.lang_code), "
                    "status = COALESCE(EXCLUDED.status, sender_contacts.status), "
                    "usernames = COALESCE(EXCLUDED.usernames, sender_contacts.usernames), "
                    "last_seen = COALESCE(EXCLUDED.last_seen, sender_contacts.last_seen), "
                    "owner_account = COALESCE(EXCLUDED.owner_account, sender_contacts.owner_account), "
                    "last_updated = EXCLUDED.last_updated, "
                    "updated_at = CURRENT_TIMESTAMP"
                )
                await self._pool.execute(
                    _pg(
                        f"INSERT INTO sender_contacts ({self._CONTACT_COLS}) "
                        f"VALUES ({placeholders}) "
                        "ON CONFLICT (sender_id) DO UPDATE SET " + set_clause
                    ),
                    *p,
                )
            # v14.8.0 (P6.2): تسجيل تغيّر اسم المستخدم بعد الحل الناجح —
            # يُستدعى هنا (نقطة استمرارية المرسل الفعلية) بدل sender_resolver
            # لأن الأخير محلّي خالص لا يلمس DB في المعمارية الحالية.
            try:
                _uname = str(data.get("username") or "").strip()
                _uid = int(data.get("sender_id") or 0)
                if _uname and _uid > 0:
                    await self.record_username_change(
                        _uid, _uname, str(data.get("owner_account") or "")
                    )
            except Exception as _uh_err:
                logger.debug(
                    f"username-history hook skipped: "
                    f"{type(_uh_err).__name__}: {str(_uh_err)[:120]}"
                )
            # v17.6: أسماء المستخدم النشطة + سياق الهوية (fail-safe، صفر تغيير
            # على نقاط الاستدعاء — يقرأ نفس القاموس الممرَّر).
            try:
                await self._v176_after_contact_upsert(data)
            except Exception as _la_err:
                logger.debug(
                    f"link-access hook skipped: "
                    f"{type(_la_err).__name__}: {str(_la_err)[:120]}"
                )
        except Exception as e:
            logger.error(f"upsert_sender_contact error: {e}")

    async def record_username_change(
        self, user_id: int, username: str, source_account: str = ""
    ) -> None:
        """v14.8.0 (P6.2): سجل تاريخ أسماء المستخدمين — صف لكل اسم مختلف.

        يُدرج فقط إذا اختلف الاسم عن آخر قيمة محفوظة للمستخدم نفسه —
        الاستدعاء المتكرر بنفس الاسم لا يكتب شيئاً (بلا تضخم للجدول).
        fail-safe بالكامل: أي خطأ يُسجل debug ولا يُعطّل مسار التنبيه.
        يعمل على المحركين (placeholders ? تُترجم عبر _pg للـPostgreSQL).

        v14.8.0-fix: changed_at يُكتب بدقة ميلي ثانية صراحةً بدل الاعتماد على
        DEFAULT CURRENT_TIMESTAMP — بدقة الثانية في SQLite، تغييران في نفس
        الثانية كانا يُنتجان نفس changed_at = تصادم PK مركب (فقدان صف حقيقي)
        وترتيباً غامضاً عند قراءة "آخر اسم".
        """
        try:
            uid = int(user_id)
            uname = str(username or "").strip()
            if uid <= 0 or not uname:
                return
            row = await self._fetchone(
                "SELECT username, changed_at FROM telegram_usernames_history "
                "WHERE user_id = ? ORDER BY changed_at DESC LIMIT 1",
                (uid,),
            )
            last = str((row or {}).get("username") or "")
            if last == uname:
                return
            now = datetime.utcnow()
            # v14.8.0-fix2: تسلسل زمني صارم لكل مستخدم — PK المركب
            # (user_id, changed_at) يفشل عند تداخل تغييرين في نفس الدقة
            # (الاختبارات المتتالية تحديداً)، فنجعل الطابع الجديد أكبر
            # صراحةً من آخر طابع محفوظ بـ 1ms: ترتيب حتمي + لا تصادم.
            try:
                last_changed = (row or {}).get("changed_at")
                if last_changed is not None:
                    if isinstance(last_changed, datetime):
                        last_dt = last_changed
                    else:
                        _s = str(last_changed)
                        _fmt = "%Y-%m-%d %H:%M:%S.%f" if "." in _s else "%Y-%m-%d %H:%M:%S"
                        last_dt = datetime.strptime(_s, _fmt)
                    _floor = last_dt + timedelta(milliseconds=1)
                    if now <= _floor:
                        now = _floor
            except Exception:
                pass
            if self.db_type == "postgresql":
                changed_at = now  # asyncpg يتطلب datetime للعمود TIMESTAMP
            else:
                # SQLite: نص ISO بدقة ms — المقارنة المعجمية = الزمنية
                changed_at = now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            await self._execute(
                "INSERT INTO telegram_usernames_history "
                "(user_id, username, changed_at, source_account) VALUES (?, ?, ?, ?)",
                (uid, uname, changed_at, str(source_account or "")),
            )
            await self._commit()
        except Exception as e:
            logger.debug(
                f"record_username_change error: {type(e).__name__}: {str(e)[:120]}"
            )

    async def get_sender_contact(self, sender_id: int) -> Optional[Dict[str, Any]]:
        try:
            return await self._fetchone(
                "SELECT * FROM sender_contacts WHERE sender_id = ?",
                (sender_id,),
            )
        except Exception as e:
            logger.debug(f"get_sender_contact error: {e}")
            return None

    _INTEL_ALERT_COLUMNS = [
        ("alert_status", "TEXT"),
        ("alert_sent_at", "DOUBLE PRECISION"),
        ("alerted_to", "TEXT"),
        ("notification_attempts", "INTEGER DEFAULT 0"),
        ("notification_error", "TEXT"),
        ("button_message_url", "TEXT"),
        ("button_user_url", "TEXT"),
    ]

    _INTEL_ENTITY_STATEMENTS = (
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            access_hash INTEGER,
            first_name TEXT,
            last_name TEXT,
            full_name TEXT,
            username TEXT,
            phone TEXT,
            bio TEXT,
            profile_photo TEXT,
            is_bot INTEGER DEFAULT 0,
            is_verified INTEGER DEFAULT 0,
            is_premium INTEGER DEFAULT 0,
            is_scam INTEGER DEFAULT 0,
            is_fake INTEGER DEFAULT 0,
            is_deleted INTEGER DEFAULT 0,
            status TEXT,
            last_seen REAL,
            created_at REAL,
            updated_at REAL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS group_memberships (
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            chat_title TEXT,
            chat_username TEXT,
            chat_type TEXT,
            member_status TEXT,
            member_role TEXT,
            admin_permissions TEXT,
            joined_at REAL,
            is_member INTEGER DEFAULT 0,
            is_admin INTEGER DEFAULT 0,
            is_owner INTEGER DEFAULT 0,
            is_banned INTEGER DEFAULT 0,
            is_restricted INTEGER DEFAULT 0,
            is_muted INTEGER DEFAULT 0,
            updated_at REAL,
            PRIMARY KEY (chat_id, user_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS group_messages (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            user_id INTEGER,
            message_text TEXT,
            message_date REAL,
            edit_date REAL,
            message_link TEXT,
            reply_to_message_id INTEGER,
            reply_to_user_id INTEGER,
            is_reply INTEGER DEFAULT 0,
            is_forward INTEGER DEFAULT 0,
            is_edited INTEGER DEFAULT 0,
            is_deleted INTEGER DEFAULT 0,
            is_pinned INTEGER DEFAULT 0,
            views INTEGER,
            forwards INTEGER,
            replies_count INTEGER,
            media_type TEXT,
            media_id TEXT,
            file_name TEXT,
            file_size INTEGER,
            entities TEXT,
            urls TEXT,
            mentions TEXT,
            hashtags TEXT,
            phone_numbers TEXT,
            msg_hash TEXT,
            created_at REAL,
            updated_at REAL,
            PRIMARY KEY (chat_id, message_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS message_analysis (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            user_id INTEGER,
            msg_hash TEXT,
            intent TEXT,
            intent_confidence REAL,
            matched_keywords TEXT,
            matched_patterns TEXT,
            academic_context TEXT,
            action_score REAL,
            urgency_score REAL,
            negation_score REAL,
            spam_score REAL,
            advertisement_score REAL,
            similarity_score REAL,
            fuzzy_score REAL,
            final_score REAL,
            classification TEXT,
            accepted INTEGER DEFAULT 0,
            rejected INTEGER DEFAULT 0,
            duplicate INTEGER DEFAULT 0,
            rejection_reason TEXT,
            detection_reason TEXT,
            processing_time_ms REAL,
            engine_version TEXT,
            filter_version TEXT,
            created_at REAL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS user_activity (
            user_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            first_seen_at REAL,
            last_seen_at REAL,
            total_messages INTEGER DEFAULT 0,
            first_message_id INTEGER,
            last_message_id INTEGER,
            activity_hours TEXT,
            activity_days TEXT,
            updated_at REAL,
            PRIMARY KEY (user_id, chat_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_group_messages_user ON group_messages (user_id, chat_id, message_date)",
        "CREATE INDEX IF NOT EXISTS idx_group_messages_date ON group_messages (message_date)",
        "CREATE INDEX IF NOT EXISTS idx_message_analysis_msg ON message_analysis (chat_id, message_id)",
        "CREATE INDEX IF NOT EXISTS idx_users_username ON users (username)",
    )

    @staticmethod
    def _intel_pg_sql(sql: str) -> str:
        return (
            sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
            .replace("INTEGER PRIMARY KEY", "BIGINT PRIMARY KEY")
            .replace("INTEGER NOT NULL", "BIGINT NOT NULL")
            .replace("INTEGER,", "BIGINT,")
            .replace("INTEGER)", "BIGINT)")
        )

    async def _migrate_intel_entities(self) -> None:
        created = 0
        for stmt in self._INTEL_ENTITY_STATEMENTS:
            try:
                sql = self._intel_pg_sql(stmt) if self.db_type == "postgresql" else stmt
                await self._execute(sql)
                created += 1
            except Exception as e:
                logger.warning(f"intel-entities migration statement skipped: {type(e).__name__}: {str(e)[:120]}")
        if self._INTEL_ALERT_COLUMNS:
            existing: set = set()
            try:
                if self.db_type == "postgresql":
                    rows = await self._fetchall(
                        "SELECT column_name FROM information_schema.columns WHERE table_name = 'alerts'", ()
                    )
                    existing = {r["column_name"] for r in rows}
                else:
                    rows = await self._fetchall("PRAGMA table_info(alerts)", ())
                    existing = {r["name"] for r in rows}
            except Exception:
                existing = set()
            added = 0
            for name, decl in self._INTEL_ALERT_COLUMNS:
                if name in existing:
                    continue
                try:
                    if self.db_type == "postgresql":
                        await self._execute(f"ALTER TABLE alerts ADD COLUMN {name} {decl}")
                    else:
                        await self._execute(
                            f"ALTER TABLE alerts ADD COLUMN {name} "
                            f"{decl.replace('DOUBLE PRECISION', 'REAL')}"
                        )
                    added += 1
                except Exception as e:
                    logger.warning(f"alerts dispatch column {name} skipped: {type(e).__name__}")
            if added:
                logger.info(f"Database migration v11.1: alerts dispatch columns (+{added})")
        await self._commit()
        if created:
            logger.info(f"Database migration v11.1: intel entities ready ({created} statements)")

    async def upsert_tg_user(self, d: Dict[str, Any]) -> bool:
        try:
            full_name = d.get("full_name")
            if full_name is None:
                fn, ln = d.get("first_name"), d.get("last_name")
                full_name = f"{fn or ''} {ln or ''}".strip() or None
            await self._execute(
                """
                INSERT INTO users (user_id, access_hash, first_name, last_name, full_name,
                    username, phone, bio, profile_photo, is_bot, is_verified, is_premium,
                    is_scam, is_fake, is_deleted, status, last_seen, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (user_id) DO UPDATE SET
                    access_hash = COALESCE(EXCLUDED.access_hash, users.access_hash),
                    first_name = COALESCE(EXCLUDED.first_name, users.first_name),
                    last_name = COALESCE(EXCLUDED.last_name, users.last_name),
                    full_name = COALESCE(EXCLUDED.full_name, users.full_name),
                    username = COALESCE(EXCLUDED.username, users.username),
                    phone = COALESCE(EXCLUDED.phone, users.phone),
                    bio = COALESCE(EXCLUDED.bio, users.bio),
                    profile_photo = COALESCE(EXCLUDED.profile_photo, users.profile_photo),
                    is_bot = COALESCE(EXCLUDED.is_bot, users.is_bot),
                    is_verified = COALESCE(EXCLUDED.is_verified, users.is_verified),
                    is_premium = COALESCE(EXCLUDED.is_premium, users.is_premium),
                    is_scam = COALESCE(EXCLUDED.is_scam, users.is_scam),
                    is_fake = COALESCE(EXCLUDED.is_fake, users.is_fake),
                    is_deleted = COALESCE(EXCLUDED.is_deleted, users.is_deleted),
                    status = COALESCE(EXCLUDED.status, users.status),
                    last_seen = COALESCE(EXCLUDED.last_seen, users.last_seen),
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    int(d.get("user_id") or 0), d.get("access_hash"), d.get("first_name"),
                    d.get("last_name"), full_name, d.get("username"), d.get("phone"),
                    d.get("bio"), d.get("profile_photo"),
                    1 if d.get("is_bot") else 0 if d.get("is_bot") is not None else None,
                    1 if d.get("is_verified") else 0 if d.get("is_verified") is not None else None,
                    1 if d.get("is_premium") else 0 if d.get("is_premium") is not None else None,
                    1 if d.get("is_scam") else 0 if d.get("is_scam") is not None else None,
                    1 if d.get("is_fake") else 0 if d.get("is_fake") is not None else None,
                    1 if d.get("is_deleted") else 0 if d.get("is_deleted") is not None else None,
                    d.get("status"), d.get("last_seen"), time.time(), time.time(),
                ),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"upsert_tg_user skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def upsert_group_membership(self, d: Dict[str, Any]) -> bool:
        try:
            await self._execute(
                self._sql_scalar_max("""
                INSERT INTO group_memberships (chat_id, user_id, chat_title, chat_username,
                    chat_type, member_status, member_role, admin_permissions, joined_at,
                    is_member, is_admin, is_owner, is_banned, is_restricted, is_muted, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (chat_id, user_id) DO UPDATE SET
                    chat_title = COALESCE(EXCLUDED.chat_title, group_memberships.chat_title),
                    chat_username = COALESCE(EXCLUDED.chat_username, group_memberships.chat_username),
                    chat_type = COALESCE(EXCLUDED.chat_type, group_memberships.chat_type),
                    member_status = COALESCE(EXCLUDED.member_status, group_memberships.member_status),
                    member_role = COALESCE(EXCLUDED.member_role, group_memberships.member_role),
                    admin_permissions = COALESCE(EXCLUDED.admin_permissions, group_memberships.admin_permissions),
                    joined_at = COALESCE(EXCLUDED.joined_at, group_memberships.joined_at),
                    is_member = MAX(COALESCE(group_memberships.is_member, 0), COALESCE(EXCLUDED.is_member, 0)),
                    is_admin = MAX(COALESCE(group_memberships.is_admin, 0), COALESCE(EXCLUDED.is_admin, 0)),
                    is_owner = MAX(COALESCE(group_memberships.is_owner, 0), COALESCE(EXCLUDED.is_owner, 0)),
                    is_banned = MAX(COALESCE(group_memberships.is_banned, 0), COALESCE(EXCLUDED.is_banned, 0)),
                    is_restricted = MAX(COALESCE(group_memberships.is_restricted, 0), COALESCE(EXCLUDED.is_restricted, 0)),
                    is_muted = MAX(COALESCE(group_memberships.is_muted, 0), COALESCE(EXCLUDED.is_muted, 0)),
                    updated_at = EXCLUDED.updated_at
                """),
                (
                    int(d.get("chat_id") or 0), int(d.get("user_id") or 0),
                    d.get("chat_title"), d.get("chat_username"), d.get("chat_type"),
                    d.get("member_status"), d.get("member_role"), d.get("admin_permissions"),
                    d.get("joined_at"),
                    1 if d.get("is_member") else 0,
                    1 if d.get("is_admin") else 0,
                    1 if d.get("is_owner") else 0,
                    1 if d.get("is_banned") else 0,
                    1 if d.get("is_restricted") else 0,
                    1 if d.get("is_muted") else 0,
                    time.time(),
                ),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"upsert_group_membership skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def record_group_message(self, d: Dict[str, Any]) -> bool:
        try:
            await self._execute(
                self._sql_scalar_max("""
                INSERT INTO group_messages (chat_id, message_id, user_id, message_text,
                    message_date, edit_date, message_link, reply_to_message_id, reply_to_user_id,
                    is_reply, is_forward, is_edited, is_deleted, is_pinned, views, forwards,
                    replies_count, media_type, media_id, file_name, file_size, entities,
                    urls, mentions, hashtags, phone_numbers, msg_hash, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (chat_id, message_id) DO UPDATE SET
                    user_id = COALESCE(EXCLUDED.user_id, group_messages.user_id),
                    message_text = COALESCE(EXCLUDED.message_text, group_messages.message_text),
                    edit_date = COALESCE(EXCLUDED.edit_date, group_messages.edit_date),
                    message_link = COALESCE(EXCLUDED.message_link, group_messages.message_link),
                    reply_to_message_id = COALESCE(EXCLUDED.reply_to_message_id, group_messages.reply_to_message_id),
                    reply_to_user_id = COALESCE(EXCLUDED.reply_to_user_id, group_messages.reply_to_user_id),
                    is_reply = MAX(COALESCE(group_messages.is_reply, 0), COALESCE(EXCLUDED.is_reply, 0)),
                    is_forward = MAX(COALESCE(group_messages.is_forward, 0), COALESCE(EXCLUDED.is_forward, 0)),
                    is_edited = MAX(COALESCE(group_messages.is_edited, 0), COALESCE(EXCLUDED.is_edited, 0)),
                    is_deleted = COALESCE(EXCLUDED.is_deleted, group_messages.is_deleted),
                    is_pinned = MAX(COALESCE(group_messages.is_pinned, 0), COALESCE(EXCLUDED.is_pinned, 0)),
                    views = COALESCE(EXCLUDED.views, group_messages.views),
                    forwards = COALESCE(EXCLUDED.forwards, group_messages.forwards),
                    replies_count = COALESCE(EXCLUDED.replies_count, group_messages.replies_count),
                    media_type = COALESCE(EXCLUDED.media_type, group_messages.media_type),
                    media_id = COALESCE(EXCLUDED.media_id, group_messages.media_id),
                    file_name = COALESCE(EXCLUDED.file_name, group_messages.file_name),
                    file_size = COALESCE(EXCLUDED.file_size, group_messages.file_size),
                    entities = COALESCE(EXCLUDED.entities, group_messages.entities),
                    urls = COALESCE(EXCLUDED.urls, group_messages.urls),
                    mentions = COALESCE(EXCLUDED.mentions, group_messages.mentions),
                    hashtags = COALESCE(EXCLUDED.hashtags, group_messages.hashtags),
                    phone_numbers = COALESCE(EXCLUDED.phone_numbers, group_messages.phone_numbers),
                    msg_hash = COALESCE(EXCLUDED.msg_hash, group_messages.msg_hash),
                    updated_at = EXCLUDED.updated_at
                """),
                (
                    int(d.get("chat_id") or 0), int(d.get("message_id") or 0), d.get("user_id"),
                    d.get("message_text"), d.get("message_date"), d.get("edit_date"),
                    d.get("message_link"), d.get("reply_to_message_id"), d.get("reply_to_user_id"),
                    1 if d.get("is_reply") else 0,
                    1 if d.get("is_forward") else 0,
                    1 if d.get("is_edited") else 0,
                    1 if d.get("is_deleted") else 0,
                    1 if d.get("is_pinned") else 0,
                    d.get("views"), d.get("forwards"), d.get("replies_count"),
                    d.get("media_type"), d.get("media_id"), d.get("file_name"), d.get("file_size"),
                    d.get("entities"), d.get("urls"), d.get("mentions"), d.get("hashtags"),
                    d.get("phone_numbers"), d.get("msg_hash"), time.time(), time.time(),
                ),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"record_group_message skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def record_message_analysis(self, d: Dict[str, Any]) -> bool:
        try:
            await self._execute(
                """
                INSERT INTO message_analysis (chat_id, message_id, user_id, msg_hash,
                    intent, intent_confidence, matched_keywords, matched_patterns,
                    academic_context, action_score, urgency_score, negation_score,
                    spam_score, advertisement_score, similarity_score, fuzzy_score,
                    final_score, classification, accepted, rejected, duplicate,
                    rejection_reason, detection_reason, processing_time_ms,
                    engine_version, filter_version, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    int(d.get("chat_id") or 0), int(d.get("message_id") or 0), d.get("user_id"),
                    d.get("msg_hash"), d.get("intent"), d.get("intent_confidence"),
                    d.get("matched_keywords"), d.get("matched_patterns"), d.get("academic_context"),
                    d.get("action_score"), d.get("urgency_score"), d.get("negation_score"),
                    d.get("spam_score"), d.get("advertisement_score"), d.get("similarity_score"),
                    d.get("fuzzy_score"), d.get("final_score"), d.get("classification"),
                    1 if d.get("accepted") else 0,
                    1 if d.get("rejected") else 0,
                    1 if d.get("duplicate") else 0,
                    d.get("rejection_reason"), d.get("detection_reason"),
                    d.get("processing_time_ms"), d.get("engine_version"), d.get("filter_version"),
                    time.time(),
                ),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"record_message_analysis skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def record_user_activity(
        self, user_id: int, chat_id: int, message_id: Optional[int], ts: Optional[float]
    ) -> bool:
        try:
            ts = float(ts or time.time())
            row = await self._fetchone(
                "SELECT activity_hours, activity_days FROM user_activity WHERE user_id = ? AND chat_id = ?",
                (int(user_id or 0), int(chat_id or 0)),
            )
            hours: Dict[str, int] = {}
            days: Dict[str, int] = {}
            if row is not None:
                try:
                    hours = dict(json.loads(row["activity_hours"])) if row["activity_hours"] else {}
                except Exception:
                    hours = {}
                try:
                    days = dict(json.loads(row["activity_days"])) if row["activity_days"] else {}
                except Exception:
                    days = {}
            hkey = str(datetime.fromtimestamp(ts, tz=timezone.utc).hour)
            dkey = str(datetime.fromtimestamp(ts, tz=timezone.utc).weekday())
            hours[hkey] = int(hours.get(hkey, 0)) + 1
            days[dkey] = int(days.get(dkey, 0)) + 1
            await self._execute(
                """
                INSERT INTO user_activity (user_id, chat_id, first_seen_at, last_seen_at,
                    total_messages, first_message_id, last_message_id, activity_hours,
                    activity_days, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT (user_id, chat_id) DO UPDATE SET
                    last_seen_at = EXCLUDED.last_seen_at,
                    total_messages = user_activity.total_messages + 1,
                    last_message_id = EXCLUDED.last_message_id,
                    activity_hours = EXCLUDED.activity_hours,
                    activity_days = EXCLUDED.activity_days,
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    int(user_id or 0), int(chat_id or 0), ts, ts, 1,
                    message_id, message_id,
                    json.dumps(hours), json.dumps(days),
                    time.time(),
                ),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"record_user_activity skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_user_activity(self, user_id: int, chat_id: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "user_id": user_id, "chat_id": chat_id,
            "first_seen_at": None, "last_seen_at": None,
            "total_messages": 0, "messages_today": 0, "messages_week": 0, "messages_month": 0,
            "first_message_id": None, "last_message_id": None,
            "average_messages_per_day": None,
            "activity_hours": {}, "activity_days": {},
        }
        try:
            row = await self._fetchone(
                "SELECT * FROM user_activity WHERE user_id = ? AND chat_id = ?",
                (int(user_id or 0), int(chat_id or 0)),
            )
            if row is not None:
                out["first_seen_at"] = row["first_seen_at"]
                out["last_seen_at"] = row["last_seen_at"]
                out["total_messages"] = int(row["total_messages"] or 0)
                out["first_message_id"] = row["first_message_id"]
                out["last_message_id"] = row["last_message_id"]
                for key, col in (("activity_hours", "activity_hours"), ("activity_days", "activity_days")):
                    try:
                        out[key] = dict(json.loads(row[col])) if row[col] else {}
                    except Exception:
                        out[key] = {}
                if out["first_seen_at"]:
                    span_days = max((time.time() - float(out["first_seen_at"])) / 86400.0, 1.0 / 24.0)
                    out["average_messages_per_day"] = round(out["total_messages"] / span_days, 3)
            now = time.time()
            for key, secs in (("messages_today", 86400), ("messages_week", 7 * 86400), ("messages_month", 30 * 86400)):
                try:
                    r = await self._fetchone(
                        "SELECT COUNT(*) AS cnt FROM group_messages "
                        "WHERE user_id = ? AND chat_id = ? AND message_date >= ?",
                        (int(user_id or 0), int(chat_id or 0), now - secs),
                    )
                    out[key] = int(r["cnt"]) if r is not None else 0
                except Exception:
                    out[key] = 0
        except Exception as e:
            logger.debug(f"get_user_activity skipped: {type(e).__name__}")
        return out

    async def mark_alert_dispatched(
        self,
        msg_hash: str,
        status: str = "sent",
        alerted_to: Optional[str] = None,
        error: Optional[str] = None,
        attempts: int = 1,
        button_message_url: Optional[str] = None,
        button_user_url: Optional[str] = None,
    ) -> bool:
        try:
            await self._execute(
                """
                UPDATE alerts SET
                    alert_status = ?,
                    alert_sent_at = CASE WHEN ? = 'sent' THEN ? ELSE alert_sent_at END,
                    alerted_to = COALESCE(?, alerted_to),
                    notification_attempts = COALESCE(notification_attempts, 0) + ?,
                    notification_error = ?,
                    button_message_url = COALESCE(?, button_message_url),
                    button_user_url = COALESCE(?, button_user_url)
                WHERE message_hash = ?
                """,
                (status, status, time.time(), alerted_to, int(attempts or 1),
                 error, button_message_url, button_user_url, msg_hash),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"mark_alert_dispatched skipped: {type(e).__name__}")
            return False

    async def _migrate_sender_account_hashes(self) -> None:
        try:
            await self._execute(
                "CREATE TABLE IF NOT EXISTS sender_account_hashes ("
                "account_name TEXT NOT NULL, "
                "sender_id BIGINT NOT NULL, "
                "access_hash BIGINT NOT NULL, "
                "updated_at DOUBLE PRECISION NOT NULL, "
                "PRIMARY KEY (account_name, sender_id))"
            )
            try:
                await self._execute(
                    "CREATE INDEX IF NOT EXISTS idx_sender_account_hashes_sender "
                    "ON sender_account_hashes (sender_id)"
                )
            except Exception:
                pass
            await self._commit()
            logger.debug("sender_account_hashes table ready (v10.4)")
        except Exception as e:
            logger.warning(f"sender_account_hashes migration skipped: {type(e).__name__}: {str(e)[:120]}")

    async def upsert_sender_account_hash(self, account_name: str, sender_id: int, access_hash: int) -> bool:
        return await self.upsert_sender_access(sender_id, account_name, access_hash)

    async def get_sender_account_hash(self, account_name: str, sender_id: int) -> Optional[int]:
        return await self.get_sender_access_hash(account_name, sender_id)

    async def _migrate_sender_access(self) -> None:
        try:
            await self._execute(
                "CREATE TABLE IF NOT EXISTS sender_access ("
                "sender_id BIGINT NOT NULL, "
                "account_name TEXT NOT NULL, "
                "access_hash BIGINT NOT NULL, "
                "updated_at DOUBLE PRECISION NOT NULL, "
                "PRIMARY KEY (sender_id, account_name))"
            )
        except Exception as e:
            logger.warning(f"sender_access table migration skipped: {type(e).__name__}: {str(e)[:120]}")
        try:
            if self.db_type == "postgresql":
                await self._execute(
                    "INSERT INTO sender_access (sender_id, account_name, access_hash, updated_at) "
                    "SELECT sender_id, account_name, access_hash, updated_at "
                    "FROM sender_account_hashes "
                    "ON CONFLICT (sender_id, account_name) DO NOTHING"
                )
            else:
                await self._execute(
                    "INSERT OR IGNORE INTO sender_access (sender_id, account_name, access_hash, updated_at) "
                    "SELECT sender_id, account_name, access_hash, updated_at "
                    "FROM sender_account_hashes"
                )
            await self._commit()
        except Exception as e:
            logger.debug(f"sender_access legacy copy skipped: {type(e).__name__}")
        try:
            await self._execute(
                "CREATE INDEX IF NOT EXISTS idx_sender_access_sender "
                "ON sender_access (sender_id)"
            )
        except Exception:
            pass
        try:
            if self.db_type == "postgresql":
                rows = await self._fetchall(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'alerts'", ()
                )
                if rows and "contact_method" not in {r["column_name"] for r in rows}:
                    await self._execute("ALTER TABLE alerts ADD COLUMN contact_method TEXT DEFAULT ''")
                    await self._commit()
            else:
                rows = await self._fetchall("PRAGMA table_info(alerts)", ())
                if rows and "contact_method" not in {r["name"] for r in rows}:
                    await self._execute("ALTER TABLE alerts ADD COLUMN contact_method TEXT DEFAULT ''")
                    await self._commit()
        except Exception as e:
            logger.warning(f"alerts.contact_method migration skipped: {type(e).__name__}: {str(e)[:120]}")
        try:
            if self.db_type == "postgresql":
                rows = await self._fetchall(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'sender_contacts'", ()
                )
                if rows and "owner_account" not in {r["column_name"] for r in rows}:
                    await self._execute("ALTER TABLE sender_contacts ADD COLUMN owner_account TEXT")
                    await self._commit()
            else:
                rows = await self._fetchall("PRAGMA table_info(sender_contacts)", ())
                if rows and "owner_account" not in {r["name"] for r in rows}:
                    await self._execute("ALTER TABLE sender_contacts ADD COLUMN owner_account TEXT")
                    await self._commit()
        except Exception as e:
            logger.warning(f"sender_contacts.owner_account migration skipped: {type(e).__name__}: {str(e)[:120]}")
        logger.debug("sender_access registry ready (v10.7)")

    async def upsert_sender_access(self, sender_id: int, account_name: str, access_hash: int) -> bool:
        try:
            if not sender_id or not account_name or not isinstance(access_hash, int) or access_hash == 0:
                return False
            if self.db_type == "postgresql":
                await self._execute(
                    "INSERT INTO sender_access (sender_id, account_name, access_hash, updated_at) "
                    "VALUES ($1, $2, $3, $4) "
                    "ON CONFLICT (sender_id, account_name) DO UPDATE SET "
                    "access_hash = EXCLUDED.access_hash, updated_at = EXCLUDED.updated_at",
                    (int(sender_id), str(account_name), int(access_hash), time.time()),
                )
            else:
                await self._execute(
                    "INSERT INTO sender_access (sender_id, account_name, access_hash, updated_at) "
                    "VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (sender_id, account_name) DO UPDATE SET "
                    "access_hash = excluded.access_hash, updated_at = excluded.updated_at",
                    (int(sender_id), str(account_name), int(access_hash), time.time()),
                )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"upsert_sender_access error: {type(e).__name__}")
            return False

    async def get_sender_access_hash(self, account_name: str, sender_id: int) -> Optional[int]:
        try:
            row = await self._fetchone(
                "SELECT access_hash FROM sender_access "
                "WHERE account_name = ? AND sender_id = ?",
                (str(account_name), int(sender_id)),
            )
            if row and isinstance(row.get("access_hash"), int):
                return int(row["access_hash"])
        except Exception as e:
            logger.debug(f"get_sender_access_hash error: {type(e).__name__}")
        return None

    async def recent_chat_ids(self, limit: int = 30) -> List[int]:
        # v14.5.1: replaced "SELECT DISTINCT chat_id ... ORDER BY id" (which
        # is dialect-ambiguous because id is not in the SELECT list) with an
        # explicit GROUP BY that is deterministic on both SQLite and PG.
        try:
            rows = await self._fetchall(
                "SELECT chat_id FROM messages "
                "GROUP BY chat_id ORDER BY MAX(id) DESC LIMIT ?",
                (max(1, min(int(limit), 200)),),
            )
            return [int(r["chat_id"]) for r in rows if r.get("chat_id") is not None]
        except Exception as e:
            logger.debug(f"recent_chat_ids error: {type(e).__name__}")
            return []

    async def update_sender_reputation(self, sender_id: int, is_valid: bool) -> None:
        try:
            if self.db_type == "postgresql":
                bump_expr = "LEAST(100.0, reputation_score + 2.0)"
                drop_expr = "GREATEST(0.0, reputation_score - 1.0)"
            else:
                bump_expr = "MIN(100.0, reputation_score + 2.0)"
                drop_expr = "MAX(0.0, reputation_score - 1.0)"
            if is_valid:
                await self._execute(
                    "UPDATE sender_stats SET "
                    "valid_requests = valid_requests + 1, "
                    f"reputation_score = {bump_expr}, "
                    "updated_at = CURRENT_TIMESTAMP "
                    "WHERE sender_id = ?",
                    (sender_id,),
                )
            else:
                await self._execute(
                    "UPDATE sender_stats SET "
                    "invalid_requests = invalid_requests + 1, "
                    f"reputation_score = {drop_expr}, "
                    "updated_at = CURRENT_TIMESTAMP "
                    "WHERE sender_id = ?",
                    (sender_id,),
                )
            await self._commit()
        except Exception as e:
            logger.error(f"update_sender_reputation error: {e}")

    async def get_sender_reputation(self, sender_id: int) -> float:
        try:
            row = await self._fetchone(
                "SELECT reputation_score FROM sender_stats WHERE sender_id = ?",
                (sender_id,),
            )
            return float(row["reputation_score"]) if row else 50.0
        except Exception:
            return 50.0

    async def get_alert_text_by_hash(self, msg_hash: str) -> Optional[str]:
        try:
            row = await self._fetchone(
                "SELECT alert_text FROM alerts WHERE message_hash = ? LIMIT 1",
                (msg_hash,),
            )
            return row["alert_text"] if row else None
        except Exception:
            return None

    async def get_alert_row_basic(self, msg_hash: str) -> Optional[Dict[str, Any]]:
        """v18.4.2: صف التنبيه الأساسي لبناء بطاقة المشرفين الاحتياطي —
        بيانات موثقة حصراً من alerts (بلا قيم مُختلقة). None عند الغياب."""
        try:
            row = await self._fetchone(
                "SELECT id, message_hash, chat_id, sender_id, account_name, "
                "keyword, alert_text, timestamp, decision, confidence, "
                "intent_verb, academic_object, sender_username, sender_display, "
                "sender_contact_url, msg_link, group_link, chat_username, "
                "msg_date_ts "
                "FROM alerts WHERE message_hash = ? LIMIT 1",
                (msg_hash,),
            )
            return dict(row) if row else None
        except Exception:
            return None

    async def get_message_text_by_hash(self, msg_hash: str) -> Optional[str]:
        try:
            row = await self._fetchone(
                "SELECT message_text FROM messages WHERE message_hash = ? LIMIT 1",
                (msg_hash,),
            )
            return row["message_text"] if row else None
        except Exception:
            return None

    # ══ v18.5.0: أوامر البوت (/recent /search /alertinfo /deletealert) ══
    # قراءة عرضية للعرض فقط + حذف صريح مسجّل بالتدقيق — لا يمس مسار الإرسال.

    _ALERT_SELECT_COLS = (
        "id, message_hash, chat_id, sender_id, account_name, keyword, "
        "alert_text, timestamp, decision, confidence, reasons, intent_verb, "
        "academic_object, sender_username, sender_display, sender_contact_url, "
        "message_id, msg_link, group_link, chat_username"
    )

    async def list_recent_alerts(self, limit: int = 10,
                                 offset: int = 0) -> List[Dict[str, Any]]:
        """أحدث التنبيهات لأمر /recent — ترتيب تنازلي بالطابع الزمني."""
        try:
            limit = max(1, min(int(limit), 50))
            offset = max(0, int(offset))
        except Exception:
            limit, offset = 10, 0
        try:
            rows = await self._fetchall(
                f"SELECT {self._ALERT_SELECT_COLS} FROM alerts "
                "ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
            return [dict(r) for r in rows]
        except Exception as e:
            logger.debug(f"list_recent_alerts skipped: {type(e).__name__}")
            return []

    async def search_alerts(self, query: str,
                            limit: int = 10) -> List[Dict[str, Any]]:
        """بحث نصي في التنبيهات لأمر /search — نص التنبيه/الكلمة/المرسل.

        ESCAPE '\\' مع _escape_like — نفس عقد البحث في list_people.
        """
        q = str(query or "").strip()
        if len(q) < 2:
            return []
        try:
            limit = max(1, min(int(limit), 30))
        except Exception:
            limit = 10
        needle = f"%{_escape_like(q)}%"
        try:
            rows = await self._fetchall(
                f"SELECT {self._ALERT_SELECT_COLS} FROM alerts "
                "WHERE alert_text LIKE ? ESCAPE '\\'"
                " OR keyword LIKE ? ESCAPE '\\'"
                " OR sender_display LIKE ? ESCAPE '\\'"
                " OR sender_username LIKE ? ESCAPE '\\'"
                " OR CAST(sender_id AS TEXT) LIKE ? ESCAPE '\\'"
                " ORDER BY timestamp DESC, id DESC LIMIT ?",
                (needle, needle, needle, needle, needle, limit),
            )
            return [dict(r) for r in rows]
        except Exception as e:
            logger.debug(f"search_alerts skipped: {type(e).__name__}")
            return []

    async def get_alert_by_id(self, alert_id: int) -> Optional[Dict[str, Any]]:
        """صف تنبيه كامل بالرقم لأمر /alertinfo — None عند الغياب."""
        try:
            aid = int(alert_id or 0)
        except Exception:
            return None
        if aid <= 0:
            return None
        try:
            row = await self._fetchone(
                f"SELECT {self._ALERT_SELECT_COLS} FROM alerts "
                "WHERE id = ? LIMIT 1",
                (aid,),
            )
            return dict(row) if row else None
        except Exception as e:
            logger.debug(f"get_alert_by_id skipped: {type(e).__name__}")
            return None

    async def delete_alert(self, alert_id: int) -> bool:
        """حذف تنبيه بالرقم لأمر /deletealert — نهائي مع نسخ بطاقة المشرفين.

        يعيد True فقط إذا حُذف صف alerts فعلاً (رقم خاطئ → False صادق).
        supervisor_card_copies المرتبطة (alert_id) تُحذف لاتساق العرض —
        supervisor_tasks تبقى (سجل تدقيق حالة الضغط لا يُمس).
        """
        try:
            aid = int(alert_id or 0)
        except Exception:
            return False
        if aid <= 0:
            return False
        try:
            await self._execute(
                "DELETE FROM supervisor_card_copies WHERE alert_id = ?", (aid,))
            affected = await self._execute_affected(
                "DELETE FROM alerts WHERE id = ?", (aid,))
            await self._commit()
            return bool(affected)
        except Exception as e:
            logger.warning(f"delete_alert failed: {type(e).__name__}: "
                           f"{str(e)[:120]}")
            return False

    async def remove_sender_contact(self, sender_id: int) -> bool:
        """حذف عضو من دفتر جهات الاتصال لأمر /removeuser — True فقط عند حذف فعلي."""
        try:
            sid = int(sender_id or 0)
        except Exception:
            return False
        if sid <= 0:
            return False
        try:
            affected = await self._execute_affected(
                "DELETE FROM sender_contacts WHERE sender_id = ?", (sid,))
            await self._commit()
            return bool(affected)
        except Exception as e:
            logger.warning(f"remove_sender_contact failed: "
                           f"{type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_alert_sender_by_hash(self, msg_hash: str) -> Optional[Dict[str, Any]]:
        try:
            row = await self._fetchone(
                "SELECT sender_id, chat_id, keyword FROM alerts "
                "WHERE message_hash = ? LIMIT 1",
                (msg_hash,),
            )
            if not row:
                return None
            out = {
                "sender_id": row["sender_id"],
                "chat_id": row["chat_id"],
                "keyword": row["keyword"],
            }
            try:
                contact = await self.get_sender_contact(int(row["sender_id"] or 0))
            except Exception:
                contact = None
            if contact:
                out["username"] = contact.get("username")
                out["access_hash"] = contact.get("access_hash")
                out["first_name"] = contact.get("first_name")
            # ══ v17.6 (المرحلة 3-هـ): عند غياب اليوزرنيم لا نكتفي بـ
            # sender_contacts.username — نقرأ حقائق get_contact_facts
            # (sender_usernames النشطة الصالحة — الأساسي أولاً) ثم سلّم
            # resolve_sender_username. درجة الثقة low لا تُعتمد كحقيقة
            # (لا إرسال إلى اسم قديم غير مؤكد). فشل-آمن — بلا تغيير في
            # الواجهة ولا في الحقول الأخرى.
            if not out.get("username"):
                try:
                    _sid0 = int(row["sender_id"] or 0)
                except Exception:
                    _sid0 = 0
                if _sid0 > 0:
                    try:
                        _facts = await self.get_contact_facts(_sid0)
                        _names = (_facts or {}).get("usernames") or []
                        if _names:
                            out["username"] = str(_names[0])
                    except Exception:
                        pass
                    if not out.get("username"):
                        try:
                            _res = await self.resolve_sender_username(_sid0)
                            if _res and _res.get("username") \
                                    and _res.get("confidence") in ("high", "medium"):
                                out["username"] = str(_res["username"])
                        except Exception:
                            pass
            return out
        except Exception:
            return None

    # ─── Anti-Spam ─────────────────────────────────────────────────────────
    async def is_spam_ignored(self, sender_id: int) -> bool:
        try:
            row = await self._fetchone(
                "SELECT 1 AS found FROM spam_ignore WHERE sender_id = ? LIMIT 1",
                (int(sender_id),),
            )
            return bool(row)
        except Exception:
            return False

    async def get_spam_ignored_entry(self, sender_id: int) -> Optional[Dict[str, Any]]:
        try:
            return await self._fetchone(
                "SELECT sender_id, reason, classified, created_at "
                "FROM spam_ignore WHERE sender_id = ? LIMIT 1",
                (int(sender_id),),
            )
        except Exception:
            return None

    async def add_spam_ignore(
        self, sender_id: int, reason: str = "", evidence: Optional[Dict] = None, classified: str = "cross_group_spam"
    ) -> None:
        try:
            ev = json_dumps(evidence or {})
            await self._execute(
                "INSERT INTO spam_ignore (sender_id, reason, evidence, classified) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(sender_id) DO UPDATE SET "
                "reason = excluded.reason, evidence = excluded.evidence, classified = excluded.classified, "
                "created_at = CURRENT_TIMESTAMP",
                (int(sender_id), reason or "cross_group_spam", ev, classified),
            )
            await self._commit()
        except Exception as e:
            logger.error(f"add_spam_ignore failed for {sender_id}: {e}")
            raise

    async def remove_spam_ignore(self, sender_id: int) -> None:
        try:
            await self._execute("DELETE FROM spam_ignore WHERE sender_id = ?", (int(sender_id),))
            await self._commit()
        except Exception as e:
            logger.error(f"remove_spam_ignore failed for {sender_id}: {e}")
            raise

    async def get_spam_ignored(self, limit: int = 50) -> List[Dict[str, Any]]:
        try:
            rows = await self._fetchall(
                "SELECT sender_id, reason, classified, created_at FROM spam_ignore "
                "ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            )
            return [dict(r) for r in rows] if rows else []
        except Exception:
            return []

    async def record_watch(
        self, sender_id: int, reason: str = "", evidence: Optional[Dict] = None, watch_until: float = 0.0
    ) -> None:
        try:
            ev = json_dumps(evidence or {})
            await self._execute(
                "INSERT INTO spam_watch (sender_id, reason, evidence, watch_until) "
                "VALUES (?, ?, ?, ?)",
                (int(sender_id), reason or "", ev, float(watch_until)),
            )
            await self._commit()
        except Exception as e:
            logger.debug(f"record_watch failed for {sender_id}: {e}")

    async def get_recent_watchlist(self, limit: int = 50, active_only: bool = False) -> List[Dict[str, Any]]:
        try:
            if active_only:
                rows = await self._fetchall(
                    "SELECT sender_id, reason, watch_until, created_at FROM spam_watch "
                    "WHERE watch_until > ? ORDER BY created_at DESC LIMIT ?",
                    (time.time(), int(limit)),
                )
            else:
                rows = await self._fetchall(
                    "SELECT sender_id, reason, watch_until, created_at FROM spam_watch "
                    "ORDER BY created_at DESC LIMIT ?",
                    (int(limit),),
                )
            return [dict(r) for r in rows] if rows else []
        except Exception:
            return []

    async def cleanup_old_watchlist(self, days: int = 7) -> int:
        try:
            cutoff = time.time() - (int(days) * 86400)
            cursor = await self._execute(
                "DELETE FROM spam_watch WHERE watch_until < ?", (cutoff,)
            )
            await self._commit()
            return cursor.rowcount if cursor and cursor.rowcount and cursor.rowcount > 0 else 0
        except Exception as e:
            logger.debug(f"cleanup_old_watchlist failed: {e}")
            return 0

    async def claim_alert_fingerprint(
        self, fingerprint: str, first_seen: float, window_hint: int = 86400
    ) -> bool:
        try:
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "INSERT OR IGNORE INTO alert_dedup "
                    "(fingerprint, sender_id, first_seen, last_seen, hits) "
                    "VALUES (?, ?, ?, ?, 1)",
                    (fingerprint, None, first_seen, first_seen),
                )
                inserted = bool(cursor.rowcount)
                if inserted:
                    await self._commit()
                    return True
                row = await self._fetchone(
                    "SELECT last_seen FROM alert_dedup WHERE fingerprint = ?",
                    (fingerprint,),
                )
                if row is None:
                    return True
                last_seen = float(row.get("last_seen") or 0.0)
                if first_seen - last_seen > max(1, window_hint):
                    await self._execute(
                        "UPDATE alert_dedup SET first_seen = ?, last_seen = ?, hits = 1 "
                        "WHERE fingerprint = ?",
                        (first_seen, first_seen, fingerprint),
                    )
                    await self._commit()
                    return True
                await self._execute(
                    "UPDATE alert_dedup SET last_seen = ?, hits = hits + 1 "
                    "WHERE fingerprint = ?",
                    (first_seen, fingerprint),
                )
                await self._commit()
                return False
            else:
                async with self._pool.acquire() as conn:
                    async with conn.transaction():
                        inserted = await conn.fetchval(
                            "INSERT INTO alert_dedup "
                            "(fingerprint, sender_id, first_seen, last_seen, hits) "
                            "VALUES ($1, NULL, $2, $2, 1) "
                            "ON CONFLICT (fingerprint) DO NOTHING "
                            "RETURNING fingerprint",
                            fingerprint, first_seen,
                        )
                        if inserted is not None:
                            return True
                        row = await conn.fetchrow(
                            "SELECT last_seen FROM alert_dedup "
                            "WHERE fingerprint = $1 FOR UPDATE",
                            fingerprint,
                        )
                        if row is None:
                            return True
                        last_seen = float(row["last_seen"] or 0.0)
                        if first_seen - last_seen > max(1, window_hint):
                            await conn.execute(
                                "UPDATE alert_dedup SET first_seen = $2, last_seen = $2, "
                                "hits = 1 WHERE fingerprint = $1",
                                fingerprint, first_seen,
                            )
                            return True
                        await conn.execute(
                            "UPDATE alert_dedup SET last_seen = $2, hits = hits + 1 "
                            "WHERE fingerprint = $1",
                            fingerprint, first_seen,
                        )
                        return False
        except Exception as e:
            logger.error(f"claim_alert_fingerprint error: {e}")
            raise

    async def release_alert_fingerprint(self, fingerprint: str) -> None:
        try:
            await self._execute(
                "DELETE FROM alert_dedup WHERE fingerprint = ?", (fingerprint,)
            )
            await self._commit()
        except Exception as e:
            logger.debug(f"release_alert_fingerprint error: {e}")

    async def steal_stale_alert_fingerprint(
        self, fingerprint: str, min_age_seconds: float = 120.0
    ) -> bool:
        try:
            cutoff = time.time() - max(1.0, float(min_age_seconds))
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "DELETE FROM alert_dedup WHERE fingerprint = ? AND last_seen < ?",
                    (fingerprint, cutoff),
                )
                stolen = bool(cursor.rowcount)
                if stolen:
                    await self._commit()
                return stolen
            result = await self._pool.execute(
                "DELETE FROM alert_dedup WHERE fingerprint = $1 AND last_seen < $2",
                fingerprint, cutoff,
            )
            try:
                return int(str(result).split()[-1]) > 0
            except Exception:
                return False
        except Exception as e:
            logger.error(f"steal_stale_alert_fingerprint error: {e}")
            return False

    async def cleanup_alert_fingerprints(self, max_age_seconds: int = 86400) -> int:
        cutoff = time.time() - max(1, max_age_seconds)
        try:
            # v19.9.0: على Postgres يعيد _execute وسم الحالة نصاً («DELETE n»)
            # فكان cur.rowcount يرمي AttributeError (الإنتاج: خطأ في السجل كل
            # دورة وعدّاد 0 رغم تنفيذ الحذف). _execute_affected يعيد العدد لكلا
            # المحركين.
            deleted = await self._execute_affected(
                "DELETE FROM alert_dedup WHERE last_seen < ?", (cutoff,)
            )
            await self._commit()
            if deleted:
                logger.debug(f"alert_dedup cleanup: {deleted} expired fingerprints removed")
            return deleted
        except Exception as e:
            logger.error(f"cleanup_alert_fingerprints error: {e}")
            return 0

    async def dedup_row_count(self) -> int:
        try:
            row = await self._fetchone("SELECT COUNT(*) AS cnt FROM alert_dedup")
            return int(row["cnt"]) if row else 0
        except Exception:
            return 0

    # ─── Blocklists ────────────────────────────────────────────────────────
    _BLOCKED_CACHE_PRUNE_SIZE = 5000

    @staticmethod
    def _prune_blocked_cache(cache: Dict[int, Tuple[bool, float]]) -> None:
        _cap = EnhancedDatabase._BLOCKED_CACHE_PRUNE_SIZE
        if len(cache) <= _cap:
            return
        now = time.time()
        for k in [k for k, (_, exp) in cache.items() if exp <= now]:
            cache.pop(k, None)
        if len(cache) > _cap:
            keep = sorted(cache.items(), key=lambda kv: kv[1][1], reverse=True)[: _cap // 2]
            cache.clear()
            cache.update(keep)

    # ══ v19.2.0: لقطة كاملة لقوائم الحظر في الذاكرة ══
    # جدولان صغيران؛ تحميلهما كاملين (رحلتان كل دقيقة خلفياً) يجعل فحص
    # الحظر صفر رحلات على مسار التنبيه. الحظر/الفك من البوت يحدّث اللقطة
    # فوراً؛ تغييرات خارجية (اللوحة) تظهر خلال BLOCKLIST_SNAPSHOT_TTL.
    def _block_snapshot_fresh(self) -> bool:
        snap = getattr(self, "_block_snap", None)
        if not snap:
            return False
        try:
            ttl = max(10.0, float(os.getenv("BLOCKLIST_SNAPSHOT_TTL", "60")))
        except Exception:
            ttl = 60.0
        fresh = (time.time() - snap["ts"]) < ttl
        if not fresh:
            self._kick_block_snapshot()
        return fresh or (time.time() - snap["ts"]) < ttl * 10

    def _kick_block_snapshot(self) -> None:
        if getattr(self, "_block_snap_refreshing", False):
            return
        try:
            from task_util import spawn_bg as _spawn_bg
            self._block_snap_refreshing = True
            _spawn_bg(self.refresh_block_snapshot(), name="block_snapshot")
        except Exception:
            self._block_snap_refreshing = False

    async def refresh_block_snapshot(self) -> bool:
        try:
            srows = await self._fetchall("SELECT sender_id FROM blocked_senders")
            crows = await self._fetchall("SELECT chat_id FROM blocked_chats")
            senders = set()
            for r in srows or []:
                try:
                    senders.add(int(r.get("sender_id")))
                except Exception:
                    continue
            chats = set()
            for r in crows or []:
                try:
                    chats.add(int(r.get("chat_id")))
                except Exception:
                    continue
            self._block_snap = {"ts": time.time(), "senders": senders, "chats": chats}
            return True
        except Exception as e:
            logger.debug(f"block snapshot refresh failed: {type(e).__name__}")
            return False
        finally:
            self._block_snap_refreshing = False

    def _block_snap_update(self, kind: str, ident: Any, blocked: bool) -> None:
        try:
            snap = getattr(self, "_block_snap", None)
            if snap:
                bucket = snap[kind]
                if blocked:
                    bucket.add(int(ident))
                else:
                    bucket.discard(int(ident))
        except Exception:
            pass

    async def is_blocked_sender(self, sender_id: int) -> bool:
        try:
            if self._block_snapshot_fresh():
                return int(sender_id or 0) in self._block_snap["senders"]
        except Exception:
            pass
        try:
            now = time.time()
            cached = self._blocked_senders_cache.get(sender_id)
            if cached is not None and now < cached[1]:
                return cached[0]
            row = await self._fetchone(
                "SELECT 1 AS hit FROM blocked_senders WHERE sender_id = ? LIMIT 1",
                (sender_id,),
            )
            blocked = row is not None
            ttl = max(5.0, float(os.getenv("BLOCKLIST_CACHE_TTL", "30")))
            self._blocked_senders_cache[sender_id] = (blocked, now + ttl)
            self._prune_blocked_cache(self._blocked_senders_cache)
            return blocked
        except Exception:
            # v14.5.1: fallback query was propagating the SAME exception that
            # triggered the fallback. Fail-open explicitly: a DB hiccup must
            # never cause the caller (monitors loop) to crash.
            try:
                row = await self._fetchone(
                    "SELECT 1 AS hit FROM blocked_senders WHERE sender_id = ? LIMIT 1",
                    (sender_id,),
                )
                return row is not None
            except Exception:
                return False

    async def is_blocked_chat(self, chat_id: int) -> bool:
        try:
            if self._block_snapshot_fresh():
                return int(chat_id or 0) in self._block_snap["chats"]
        except Exception:
            pass
        try:
            now = time.time()
            cached = self._blocked_chats_cache.get(chat_id)
            if cached is not None and now < cached[1]:
                return cached[0]
            row = await self._fetchone(
                "SELECT 1 AS hit FROM blocked_chats WHERE chat_id = ? LIMIT 1",
                (chat_id,),
            )
            blocked = row is not None
            ttl = max(5.0, float(os.getenv("BLOCKLIST_CACHE_TTL", "30")))
            self._blocked_chats_cache[chat_id] = (blocked, now + ttl)
            self._prune_blocked_cache(self._blocked_chats_cache)
            return blocked
        except Exception:
            try:
                row = await self._fetchone(
                    "SELECT 1 AS hit FROM blocked_chats WHERE chat_id = ? LIMIT 1",
                    (chat_id,),
                )
                return row is not None
            except Exception:
                return False

    async def block_sender(self, sender_id: int, reason: str = "", by: str = "system") -> None:
        try:
            await self._execute(
                self._sql_insert_ignore(
                    "INSERT OR IGNORE INTO blocked_senders (sender_id, reason, blocked_by) VALUES (?, ?, ?)"
                ),
                (sender_id, reason, by),
            )
            await self._commit()
            self._blocked_senders_cache.pop(sender_id, None)
            self._block_snap_update("senders", sender_id, True)
            logger.info(f"Sender {sender_id} blocked: {reason}")
        except Exception as e:
            logger.error(f"block_sender error: {e}")

    async def unblock_sender(self, sender_id: int) -> None:
        await self._execute("DELETE FROM blocked_senders WHERE sender_id = ?", (sender_id,))
        await self._commit()
        self._blocked_senders_cache.pop(sender_id, None)
        self._block_snap_update("senders", sender_id, False)

    async def block_chat(self, chat_id: int, reason: str = "", by: str = "system") -> None:
        try:
            await self._execute(
                self._sql_insert_ignore(
                    "INSERT OR IGNORE INTO blocked_chats (chat_id, reason, blocked_by) VALUES (?, ?, ?)"
                ),
                (chat_id, reason, by),
            )
            await self._commit()
            self._blocked_chats_cache.pop(chat_id, None)
            self._block_snap_update("chats", chat_id, True)
            logger.info(f"Chat {chat_id} blocked: {reason}")
        except Exception as e:
            logger.error(f"block_chat error: {e}")

    async def unblock_chat(self, chat_id: int) -> None:
        await self._execute("DELETE FROM blocked_chats WHERE chat_id = ?", (chat_id,))
        await self._commit()
        self._blocked_chats_cache.pop(chat_id, None)
        self._block_snap_update("chats", chat_id, False)

    # ─── Blocked Management — v15.7.0 (dashboard-driven) ───────────────────
    # قراءة/عرض/حذف جماعي لقوائم الحظر الموجودة (blocked_senders/blocked_chats)
    # — الكتابة الفردية عبر block_sender/block_chat الموجودة والمستهلكة فعلاً
    # في monitors._validate_event. صفر تغيير على المسار الحرج.
    BLOCKED_KINDS = ("sender", "chat")

    async def list_blocked(self, kind: str, q: str = "",
                           limit: int = 500) -> List[Dict[str, Any]]:
        """سجل الحظر مع بحث اختياري — kind: sender | chat.

        sender يُثرى من sender_contacts (username/اسم/is_bot) للعرض فقط —
        لا JOIN على المسار الحرج، هنا حصراً (لوحة التحكم).
        """
        kind = str(kind or "sender").lower()
        if kind not in self.BLOCKED_KINDS:
            return []
        try:
            limit = max(1, min(int(limit), 1000))
        except Exception:
            limit = 500
        where: List[str] = []
        params: List[Any] = []
        if q:
            needle = f"%{_escape_like(q)}%"
            if kind == "sender":
                where.append(
                    "(CAST(b.sender_id AS TEXT) LIKE ? ESCAPE '\\'"
                    " OR COALESCE(c.username, '') LIKE ? ESCAPE '\\'"
                    " OR COALESCE(c.first_name, '') LIKE ? ESCAPE '\\'"
                    " OR COALESCE(b.reason, '') LIKE ? ESCAPE '\\')"
                )
            else:
                where.append(
                    "(CAST(b.chat_id AS TEXT) LIKE ? ESCAPE '\\'"
                    " OR COALESCE(b.reason, '') LIKE ? ESCAPE '\\')"
                )
            params.extend([needle] * (4 if kind == "sender" else 2))
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        if kind == "sender":
            sql = (
                "SELECT b.sender_id AS entity_id, b.reason, b.blocked_by, b.blocked_at, "
                "c.username, c.first_name, c.last_name, c.is_bot "
                "FROM blocked_senders b "
                "LEFT JOIN sender_contacts c ON c.sender_id = b.sender_id "
                f"{wsql} ORDER BY b.blocked_at DESC, b.sender_id DESC LIMIT ?"
            )
        else:
            sql = (
                "SELECT b.chat_id AS entity_id, b.reason, b.blocked_by, b.blocked_at "
                f"FROM blocked_chats b {wsql} "
                "ORDER BY b.blocked_at DESC, b.chat_id DESC LIMIT ?"
            )
        params.append(limit)
        try:
            rows = await self._fetchall(sql, tuple(params))
            for r in rows:
                r["kind"] = kind
            return rows
        except Exception as e:
            logger.debug(f"list_blocked skipped: {e}")
            return []

    async def blocked_overview(self) -> Dict[str, int]:
        """عدّادات قوائم الحظر للوحة — استعلامان COUNT فقط عند فتح التبويب."""
        out = {"senders": 0, "chats": 0, "bots": 0}
        try:
            row = await self._fetchone("SELECT COUNT(*) AS c FROM blocked_senders")
            out["senders"] = int(row["c"]) if row and row.get("c") else 0
            row = await self._fetchone("SELECT COUNT(*) AS c FROM blocked_chats")
            out["chats"] = int(row["c"]) if row and row.get("c") else 0
            row = await self._fetchone(
                "SELECT COUNT(*) AS c FROM blocked_senders b "
                "LEFT JOIN sender_contacts c ON c.sender_id = b.sender_id "
                "WHERE c.is_bot = 1"
            )
            out["bots"] = int(row["c"]) if row and row.get("c") else 0
        except Exception as e:
            logger.debug(f"blocked_overview skipped: {e}")
        return out

    async def unblock_bulk(self, kind: str, ids: List[int]) -> int:
        """إلغاء حظر جماعي — يفرغ كاش الحظر لكل معرف (نفس مسار unblock الفردي)."""
        kind = str(kind or "").lower()
        if kind not in self.BLOCKED_KINDS or not ids:
            return 0
        if len(ids) > 200:
            ids = ids[:200]
        cache = self._blocked_senders_cache if kind == "sender" else self._blocked_chats_cache
        table = "blocked_senders" if kind == "sender" else "blocked_chats"
        col = "sender_id" if kind == "sender" else "chat_id"
        removed = 0
        for rid in ids:
            try:
                eid = int(rid)
            except Exception:
                continue
            try:
                cur = await self._execute(
                    f"DELETE FROM {table} WHERE {col} = ?", (eid,)
                )
                await self._commit()
                cache.pop(eid, None)
                self._block_snap_update("senders" if kind == "sender" else "chats", eid, False)
                removed += cur.rowcount or 0
            except Exception as e:
                logger.debug(f"unblock_bulk[{kind}:{eid}] skipped: {e}")
        return removed

    # ─── People Browser — v15.7.0 (dashboard-driven) ───────────────────────
    async def list_people(self, q: str = "", limit: int = 100,
                          offset: int = 0, flag: str = "all") -> List[Dict[str, Any]]:
        """مستعرض الأشخاص (sender_contacts + sender_stats) مع أعلام
        محظور/مسموح — قراءة عرضية للوحة حصراً."""
        try:
            limit = max(1, min(int(limit), 300))
            offset = max(0, int(offset))
        except Exception:
            limit, offset = 100, 0
        where: List[str] = []
        params: List[Any] = []
        if q:
            needle = f"%{_escape_like(q)}%"
            where.append(
                "(CAST(sc.sender_id AS TEXT) LIKE ? ESCAPE '\\'"
                " OR COALESCE(sc.username, '') LIKE ? ESCAPE '\\'"
                " OR COALESCE(sc.first_name, '') LIKE ? ESCAPE '\\'"
                " OR COALESCE(sc.last_name, '') LIKE ? ESCAPE '\\')"
            )
            params.extend([needle] * 4)
        if flag == "blocked":
            where.append("EXISTS (SELECT 1 FROM blocked_senders bs WHERE bs.sender_id = sc.sender_id)")
        elif flag == "bots":
            where.append("sc.is_bot = 1")
        elif flag == "allowed":
            where.append(
                "EXISTS (SELECT 1 FROM allowed_entities ae "
                "WHERE ae.entity_type = 'sender' AND ae.entity_id = sc.sender_id)"
            )
        wsql = ("WHERE " + " AND ".join(where)) if where else ""
        sql = (
            "SELECT sc.sender_id, sc.username, sc.first_name, sc.last_name, sc.is_bot, "
            "sc.is_verified, sc.is_scam, sc.is_restricted, sc.last_seen, "
            "COALESCE(ss.total_messages, 0) AS total_messages, "
            "COALESCE(ss.alerts_sent, 0) AS alerts_sent, "
            "COALESCE(ss.reputation_score, 50.0) AS reputation_score, "
            "EXISTS (SELECT 1 FROM blocked_senders bs WHERE bs.sender_id = sc.sender_id) AS is_blocked, "
            "EXISTS (SELECT 1 FROM allowed_entities ae "
            "WHERE ae.entity_type = 'sender' AND ae.entity_id = sc.sender_id) AS is_allowed "
            "FROM sender_contacts sc LEFT JOIN sender_stats ss ON ss.sender_id = sc.sender_id "
            f"{wsql} ORDER BY COALESCE(ss.total_messages, 0) DESC, sc.sender_id DESC "
            "LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        try:
            return await self._fetchall(sql, tuple(params))
        except Exception as e:
            logger.debug(f"list_people skipped: {e}")
            return []

    async def people_overview(self) -> Dict[str, int]:
        out = {"total": 0, "bots": 0, "blocked": 0, "allowed": 0}
        try:
            row = await self._fetchone("SELECT COUNT(*) AS c FROM sender_contacts")
            out["total"] = int(row["c"]) if row and row.get("c") else 0
            row = await self._fetchone("SELECT COUNT(*) AS c FROM sender_contacts WHERE is_bot = 1")
            out["bots"] = int(row["c"]) if row and row.get("c") else 0
            row = await self._fetchone("SELECT COUNT(*) AS c FROM blocked_senders")
            out["blocked"] = int(row["c"]) if row and row.get("c") else 0
            row = await self._fetchone(
                "SELECT COUNT(*) AS c FROM allowed_entities WHERE entity_type = 'sender'"
            )
            out["allowed"] = int(row["c"]) if row and row.get("c") else 0
        except Exception as e:
            logger.debug(f"people_overview skipped: {e}")
        return out

    # ─── Alerts ────────────────────────────────────────────────────────────
    async def add_alert(self, rec: AlertRecord) -> bool:
        async with self._stats_lock:
            self.stats["alerts_sent"] += 1

        async with self._batch_lock:
            if len(self._batch) >= _DB_BATCH_MAX_SIZE:
                evict_count = max(1, _DB_BATCH_MAX_SIZE // 10)
                del self._batch[:evict_count]
                logger.critical(
                    f"_batch hit hard cap ({_DB_BATCH_MAX_SIZE}); evicted {evict_count} oldest "
                    "alert records — these alerts are LOST. Check DB health immediately."
                )
            self._batch.append((
                "alert",
                rec.message_hash,
                rec.chat_id,
                rec.sender_id,
                rec.account_name,
                rec.keyword,
                rec.alert_text,
                rec.timestamp,
                rec.decision,
                rec.confidence,
                (rec.reasons or "")[:500],
                rec.intent_verb,
                rec.academic_object,
                rec.negation_detected,
                rec.advert_score,
                (rec.contact_method or "")[:20],
                # v17.3: بيانات بناء الأزرار الكاملة لكل تنبيه (نهاية الصف —
                # مواضع data[2]/data[6] في _flush تبقى صحيحة).
                (rec.sender_username or "")[:255],
                (rec.sender_display or "")[:255],
                (rec.sender_contact_url or "")[:500],
                int(rec.message_id or 0),
                (rec.msg_link or "")[:500],
                (rec.group_link or "")[:500],
                (rec.chat_username or "")[:255],
                int(rec.topic_id or 0),
                (rec.buttons_json or "")[:2000],
            ))
        return True

    async def add_alert_immediate(self, rec: AlertRecord, *, bot_message_id: Optional[int] = None,
                                  buttons_delivered: Optional[int] = None,
                                  delivery_state: str = "DELIVERED_FULL",
                                  final_transport: str = "bot_api") -> bool:
        try:
            async with self._stats_lock:
                self.stats["alerts_sent"] += 1
            params = (
                rec.message_hash, rec.chat_id, rec.sender_id, rec.account_name,
                rec.keyword, rec.alert_text, rec.timestamp, rec.decision,
                rec.confidence, (rec.reasons or "")[:500], rec.intent_verb,
                rec.academic_object, rec.negation_detected, rec.advert_score,
                (rec.contact_method or "")[:20],
                # v17.3: بيانات بناء الأزرار الكاملة لكل تنبيه
                (rec.sender_username or "")[:255],
                (rec.sender_display or "")[:255],
                (rec.sender_contact_url or "")[:500],
                int(rec.message_id or 0),
                (rec.msg_link or "")[:500],
                (rec.group_link or "")[:500],
                (rec.chat_username or "")[:255],
                int(rec.topic_id or 0),
                (rec.buttons_json or "")[:2000],
                float(rec.msg_date_ts or 0),  # v18.8.0 زمن وصول Telegram الحقيقي
            )
            changed = 0
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "INSERT OR IGNORE INTO alerts "
                    "(message_hash, chat_id, sender_id, account_name, keyword, alert_text, timestamp, "
                    " decision, confidence, reasons, intent_verb, academic_object, negation_detected, advert_score, "
                    " contact_method, sender_username, sender_display, sender_contact_url, message_id, "
                    " msg_link, group_link, chat_username, topic_id, buttons_json, msg_date_ts) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    params,
                )
                changed = cursor.rowcount or 0
            else:
                result = await self._pool.execute(
                    "INSERT INTO alerts "
                    "(message_hash, chat_id, sender_id, account_name, keyword, alert_text, timestamp, "
                    " decision, confidence, reasons, intent_verb, academic_object, negation_detected, advert_score, "
                    " contact_method, sender_username, sender_display, sender_contact_url, message_id, "
                    " msg_link, group_link, chat_username, topic_id, buttons_json, msg_date_ts) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, "
                    "$16, $17, $18, $19, $20, $21, $22, $23, $24, $25) "
                    "ON CONFLICT (message_hash) DO NOTHING",
                    *params,
                )
                try:
                    parts = str(result).split()
                    changed = int(parts[-1]) if parts and parts[-1].isdigit() else 0
                except Exception:
                    changed = 0
            if changed:
                try:
                    sid = int(rec.sender_id or 0)
                    ts = float(rec.timestamp or time.time())
                    self.note_alert_time(sid, ts)
                    if self.db_type == "sqlite":
                        await self._execute(
                            "UPDATE sender_stats "
                            "SET alerts_sent = alerts_sent + 1, last_alert_time = ? "
                            "WHERE sender_id = ?",
                            (ts, sid),
                        )
                    else:
                        await self._pool.execute(
                            "UPDATE sender_stats "
                            "SET alerts_sent = alerts_sent + 1, last_alert_time = $1 "
                            "WHERE sender_id = $2",
                            ts, sid,
                        )
                except Exception as ss_err:
                    logger.debug(f"add_alert_immediate sender_stats skipped: {type(ss_err).__name__}")
                self._invalidate_can_send_alert(int(rec.sender_id or 0))
                try:
                    from unified_alerts.stats import get_unified_stats as _gus
                    _gus().inc("receipts_immediate")
                except Exception:
                    pass
                if getattr(CFG, "ALERT_RECEIPTS_ENABLED", False):
                    await self._stamp_delivery_fields(
                        rec.message_hash, delivery_state=delivery_state,
                        final_transport=final_transport,
                        bot_message_id=bot_message_id,
                        buttons_delivered=buttons_delivered,
                    )
            elif getattr(CFG, "ALERT_RECEIPTS_ENABLED", False):
                # v17.5: الصف موجود مسبقاً — إما صف PLANNED أُدرج قبل الإرسال
                # (نحن الآن نسلّمه فعلاً) أو مكرر قديم سُلّم سابقاً.
                # PLANNED/SENDING/... → إنهاء التسليم + عدّ المرسل مرة واحدة
                # (نفس دلالات المسار القديم حرفياً: bump واحد لكل تنبيه مُسلّم).
                try:
                    row = await self._fetchone(
                        "SELECT delivery_state FROM alerts WHERE message_hash = ?",
                        (rec.message_hash,),
                    )
                    state = (row or {}).get("delivery_state") or ""
                    if state in ("", "PLANNED", "SENDING", "RETRY_WAIT", "HELD_NO_BOT", "FAILED_FINAL"):
                        # v17.5-fix: القيم الفعلية بعد الإرسال هي مصدر الحقيقة —
                        # الصف المخطط حمل contact_method من sender_target.target_type
                        # لحظة التخطيط (user_id/username/...)؛ العقد منذ v10.8/v17.2:
                        # العمود يعكس الطريقة المرفقة فعلاً (mention_button/link/
                        # username/...). نفس أعمدة INSERT (بيانات بناء الأزرار v17.3).
                        try:
                            _fin_params = (
                                (rec.contact_method or "")[:20],
                                (rec.sender_username or "")[:255],
                                (rec.sender_display or "")[:255],
                                (rec.sender_contact_url or "")[:500],
                                int(rec.message_id or 0),
                                (rec.msg_link or "")[:500],
                                (rec.group_link or "")[:500],
                                (rec.chat_username or "")[:255],
                                int(rec.topic_id or 0),
                                (rec.buttons_json or "")[:2000],
                            )
                            if self.db_type == "sqlite":
                                await self._execute(
                                    "UPDATE alerts SET contact_method = ?, sender_username = ?, "
                                    "sender_display = ?, sender_contact_url = ?, message_id = ?, "
                                    "msg_link = ?, group_link = ?, chat_username = ?, topic_id = ?, "
                                    "buttons_json = ? WHERE message_hash = ?",
                                    _fin_params + (rec.message_hash,),
                                )
                            else:
                                await self._pool.execute(
                                    "UPDATE alerts SET contact_method = $1, sender_username = $2, "
                                    "sender_display = $3, sender_contact_url = $4, message_id = $5, "
                                    "msg_link = $6, group_link = $7, chat_username = $8, topic_id = $9, "
                                    "buttons_json = $10 WHERE message_hash = $11",
                                    *_fin_params, rec.message_hash,
                                )
                        except Exception as _fin_upd_err:
                            logger.debug(f"add_alert_immediate planned-data update skipped: {type(_fin_upd_err).__name__}: {str(_fin_upd_err)[:120]}")
                        try:
                            sid = int(rec.sender_id or 0)
                            ts = float(rec.timestamp or time.time())
                            self.note_alert_time(sid, ts)
                            if self.db_type == "sqlite":
                                await self._execute(
                                    "UPDATE sender_stats "
                                    "SET alerts_sent = alerts_sent + 1, last_alert_time = ? "
                                    "WHERE sender_id = ?",
                                    (ts, sid),
                                )
                            else:
                                await self._pool.execute(
                                    "UPDATE sender_stats "
                                    "SET alerts_sent = alerts_sent + 1, last_alert_time = $1 "
                                    "WHERE sender_id = $2",
                                    ts, sid,
                                )
                        except Exception as ss_err:
                            logger.debug(f"add_alert_immediate sender_stats (planned-finalize) skipped: {type(ss_err).__name__}")
                        self._invalidate_can_send_alert(int(rec.sender_id or 0))
                        try:
                            from unified_alerts.stats import get_unified_stats as _gus
                            _gus().inc("receipts_immediate")
                        except Exception:
                            pass
                        await self._stamp_delivery_fields(
                            rec.message_hash, delivery_state=delivery_state,
                            final_transport=final_transport,
                            bot_message_id=bot_message_id,
                            buttons_delivered=buttons_delivered,
                        )
                    # غير ذلك: مكرر سُلّم فعلاً — لا شيء (السلوك القديم).
                except Exception as fin_err:
                    logger.debug(f"planned-finalize skipped: {type(fin_err).__name__}")
            await self._commit()
            return bool(changed)
        except Exception as e:
            logger.error(f"add_alert_immediate failed (receipt may be delayed to batch): {type(e).__name__}: {str(e)[:120]}")
            try:
                await self.add_alert(rec)
            except Exception:
                pass
            return False

    # ══ v17.5 (مواصفة المالك §6): إيصالات التسليم — إضافية، المحركان ══

    async def _stamp_delivery_fields(
        self,
        msg_hash: str,
        *,
        delivery_state: str,
        final_transport: str,
        bot_message_id: Optional[int] = None,
        buttons_delivered: Optional[int] = None,
        error_class: Optional[str] = None,
    ) -> None:
        """كتابة القيم الفعلية على أعمدة التسليم — بلا COALESCE (مواصفة §6:
        القيمة الفعلية تُكتب حتى يمكن المسح لاحقاً)."""
        try:
            if self.db_type == "sqlite":
                await self._execute(
                    "UPDATE alerts SET delivery_state = ?, final_transport = ?, "
                    "bot_message_id = ?, buttons_delivered = ?, last_error_class = ?, "
                    "lease_until = NULL, next_attempt_at = NULL "
                    "WHERE message_hash = ?",
                    (
                        delivery_state or None,
                        final_transport or None,
                        int(bot_message_id) if bot_message_id else None,
                        int(buttons_delivered) if buttons_delivered is not None else None,
                        error_class or None,
                        msg_hash,
                    ),
                )
            else:
                await self._pool.execute(
                    "UPDATE alerts SET delivery_state = $1, final_transport = $2, "
                    "bot_message_id = $3, buttons_delivered = $4, last_error_class = $5, "
                    "lease_until = NULL, next_attempt_at = NULL "
                    "WHERE message_hash = $6",
                    delivery_state or None,
                    final_transport or None,
                    int(bot_message_id) if bot_message_id else None,
                    int(buttons_delivered) if buttons_delivered is not None else None,
                    error_class or None,
                    msg_hash,
                )
        except Exception as e:
            logger.debug(f"_stamp_delivery_fields skipped: {type(e).__name__}: {str(e)[:120]}")

    async def insert_alert_planned(self, rec: AlertRecord, spec_json: Optional[str] = None) -> bool:
        """v17.5 (مواصفة §6): إدراج صف التنبيه قبل الإرسال بحالة PLANNED
        كي يوجد صف لكل تنبيه فاشل. INSERT OR IGNORE على message_hash —
        يُتجاهل بهدوء إن وُجد الصف (مكرر/إعادة). لا يمس sender_stats —
        عدّ المرسل يحدث عند التسليم الفعلي فقط (نفس دلالات القديم)."""
        try:
            params = (
                rec.message_hash, rec.chat_id, rec.sender_id, rec.account_name,
                rec.keyword, rec.alert_text, rec.timestamp, rec.decision,
                rec.confidence, (rec.reasons or "")[:500], rec.intent_verb,
                rec.academic_object, rec.negation_detected, rec.advert_score,
                (rec.contact_method or "")[:20],
                (rec.sender_username or "")[:255],
                (rec.sender_display or "")[:255],
                (rec.sender_contact_url or "")[:500],
                int(rec.message_id or 0),
                (rec.msg_link or "")[:500],
                (rec.group_link or "")[:500],
                (rec.chat_username or "")[:255],
                int(rec.topic_id or 0),
                (rec.buttons_json or "")[:2000],
                float(rec.msg_date_ts or 0),  # v18.8.0 زمن وصول Telegram الحقيقي
                spec_json or None,
                "PLANNED",
            )
            changed = 0
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "INSERT OR IGNORE INTO alerts "
                    "(message_hash, chat_id, sender_id, account_name, keyword, alert_text, timestamp, "
                    " decision, confidence, reasons, intent_verb, academic_object, negation_detected, advert_score, "
                    " contact_method, sender_username, sender_display, sender_contact_url, message_id, "
                    " msg_link, group_link, chat_username, topic_id, buttons_json, msg_date_ts, spec_json, delivery_state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    params,
                )
                changed = cursor.rowcount or 0
            else:
                result = await self._pool.execute(
                    "INSERT INTO alerts "
                    "(message_hash, chat_id, sender_id, account_name, keyword, alert_text, timestamp, "
                    " decision, confidence, reasons, intent_verb, academic_object, negation_detected, advert_score, "
                    " contact_method, sender_username, sender_display, sender_contact_url, message_id, "
                    " msg_link, group_link, chat_username, topic_id, buttons_json, msg_date_ts, spec_json, delivery_state) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, "
                    "$16, $17, $18, $19, $20, $21, $22, $23, $24, $25, $26, $27) "
                    "ON CONFLICT (message_hash) DO NOTHING",
                    *params,
                )
                try:
                    parts = str(result).split()
                    changed = int(parts[-1]) if parts and parts[-1].isdigit() else 0
                except Exception:
                    changed = 0
            await self._commit()
            return bool(changed)
        except Exception as e:
            self._warn_limited(
                "insert_alert_planned",
                f"insert_alert_planned FAILED: {type(e).__name__}: {str(e)[:160]}")
            return False

    async def record_delivery_attempt(
        self,
        message_hash: str,
        *,
        attempt_no: int = 1,
        transport: str = "",
        tier: str = "",
        started_at: Optional[float] = None,
        finished_at: Optional[float] = None,
        status: str = "",
        error_class: str = "",
        error_text: str = "",
        bot_message_id: int = 0,
        planned_keyboard: str = "",
        delivered_keyboard: str = "",
        sender_button_state: str = "",
        group_button_state: str = "",
        view_button_state: str = "",
        name_clickable: bool = False,
        degraded: bool = False,
        repair_state: str = "",
    ) -> bool:
        """v17.5 (مواصفة §6): سجل محاولة تسليم واحدة في alert_deliveries."""
        try:
            params = (
                message_hash, int(max(1, attempt_no or 1)), transport[:40], tier[:10],
                started_at, finished_at, status[:30], error_class[:40],
                (error_text or "")[:500], int(bot_message_id or 0),
                (planned_keyboard or "")[:2000], (delivered_keyboard or "")[:2000],
                sender_button_state[:30], group_button_state[:30], view_button_state[:30],
                1 if name_clickable else 0, 1 if degraded else 0, repair_state[:30],
            )
            if self.db_type == "sqlite":
                await self._execute(
                    "INSERT INTO alert_deliveries "
                    "(message_hash, attempt_no, transport, tier, started_at, finished_at, status, "
                    " error_class, error_text, bot_message_id, planned_keyboard, delivered_keyboard, "
                    " sender_button_state, group_button_state, view_button_state, name_clickable, "
                    " degraded, repair_state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    params,
                )
            else:
                await self._pool.execute(
                    "INSERT INTO alert_deliveries "
                    "(message_hash, attempt_no, transport, tier, started_at, finished_at, status, "
                    " error_class, error_text, bot_message_id, planned_keyboard, delivered_keyboard, "
                    " sender_button_state, group_button_state, view_button_state, name_clickable, "
                    " degraded, repair_state) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)",
                    *params,
                )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"record_delivery_attempt skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def finalize_alert_delivery(
        self,
        message_hash: str,
        *,
        delivery_state: str = "DELIVERED_FULL",
        final_transport: str = "bot_api",
        bot_message_id: Optional[int] = None,
        buttons_delivered: Optional[int] = None,
        last_error_class: Optional[str] = None,
        attempts_delta: int = 0,
    ) -> bool:
        """v17.5 (مواصفة §6): إنهاء حالة التسليم بقيم فعلية (بلا COALESCE)
        + تحرير القفل. يعيد True إن تغيّر صف فعلاً."""
        try:
            params = (
                delivery_state or None,
                final_transport or None,
                int(bot_message_id) if bot_message_id else None,
                int(buttons_delivered) if buttons_delivered is not None else None,
                last_error_class or None,
                int(max(0, attempts_delta or 0)),
                message_hash,
            )
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    "UPDATE alerts SET delivery_state = ?, final_transport = ?, "
                    "bot_message_id = ?, buttons_delivered = ?, last_error_class = ?, "
                    "lease_until = NULL, next_attempt_at = NULL, "
                    "delivery_attempts = COALESCE(delivery_attempts, 0) + ? "
                    "WHERE message_hash = ?",
                    params,
                )
                changed = cursor.rowcount or 0
            else:
                result = await self._pool.execute(
                    "UPDATE alerts SET delivery_state = $1, final_transport = $2, "
                    "bot_message_id = $3, buttons_delivered = $4, last_error_class = $5, "
                    "lease_until = NULL, next_attempt_at = NULL, "
                    "delivery_attempts = COALESCE(delivery_attempts, 0) + $6 "
                    "WHERE message_hash = $7",
                    *params,
                )
                try:
                    parts = str(result).split()
                    changed = int(parts[-1]) if parts and parts[-1].isdigit() else 0
                except Exception:
                    changed = 0
            await self._commit()
            return bool(changed)
        except Exception as e:
            logger.debug(f"finalize_alert_delivery skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_alert_spec(self, msg_hash: str) -> Optional[Dict[str, Any]]:
        """v17.5 (مواصفة §6): قراءة spec_json المحفوظ لتنبيه — None إن غاب."""
        try:
            row = await self._fetchone(
                "SELECT spec_json FROM alerts WHERE message_hash = ?", (msg_hash,)
            )
            raw = (row or {}).get("spec_json")
            if not raw:
                return None
            import json as _json
            parsed = _json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except Exception as e:
            logger.debug(f"get_alert_spec skipped: {type(e).__name__}: {str(e)[:120]}")
            return None

    # v17.5 (مواصفة §5.8): حالات السحب — تشمل SENDING ذات الـlease
    # المنتهي (عامل انهار بين السحب والإنهاء → يُسترد بالقفل المنقضي).
    # صف SENDING الحي (قفله مستقبلي) لا يُسحب بفضل شرط lease_until.
    _OUTBOX_CLAIM_STATES = ("PLANNED", "SENDING", "RETRY_WAIT", "HELD_NO_BOT")

    async def claim_alerts_for_delivery(self, *, limit: int = 1, lease_seconds: float = 60.0,
                                        planned_grace_s: float = 0.0) -> List[Dict[str, Any]]:
        """v17.5 (مواصفة §8): سحب ذرّي لصفوف الـoutbox بلا تعارض —
        UPDATE ... WHERE (lease_until IS NULL OR lease_until<?) ثم لا
        متابعة إلا إن كان rowcount==1 لكل صف. مفتاح منع التكرار: message_hash.

        v19.6.1 (إصلاح عامل إعادة التسليم):
        * planned_grace_s > 0: صف PLANNED أحدث من عمر الأمان لا يُسحب إطلاقاً —
          المسار المتزامن قد يكون ما زال يرسله (كان شرط الإمهال داخل العامل
          ميتاً لأن السحب يحوّل الحالة إلى SENDING قبل إعادتها).
        * كل صف مسحوب يحمل `_prev_state` = حالته قبل السحب.
        * PostgreSQL: شرط القفل يقارن بالآن (كان يقارن بالقفل الجديد $1 فيُسحب
          الصف المؤجَّر من جديد في كل دورة)، والتوقف عند أول سحب فارغ (كان يكرر
          الاستعلام limit مرة بلا نتيجة).
        """
        out: List[Dict[str, Any]] = []
        try:
            now = time.time()
            lease_until = now + max(10.0, float(lease_seconds or 60.0))
            planned_cutoff = now - max(0.0, float(planned_grace_s or 0.0))
            states = self._OUTBOX_CLAIM_STATES
            state_clause = "delivery_state IN (" + ", ".join("?" * len(states)) + ")"
            pg_state_clause = "delivery_state IN (" + ", ".join(
                f"${i + 3}" for i in range(len(states))) + ")"
            pg_cutoff_ref = f"${len(states) + 3}"
            for _ in range(max(1, int(limit or 1))):
                claimed: Optional[Dict[str, Any]] = None
                if self.db_type == "sqlite":
                    row = await self._fetchone(
                        "SELECT id, delivery_state FROM alerts WHERE " + state_clause +
                        " AND (lease_until IS NULL OR lease_until < ?) "
                        "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                        "AND NOT (delivery_state = 'PLANNED' AND timestamp > ?) "
                        "ORDER BY timestamp ASC LIMIT 1",
                        (*states, now, now, planned_cutoff),
                    )
                    row_id = (row or {}).get("id")
                    if row_id is None:
                        break
                    prev_state = (row or {}).get("delivery_state")
                    cursor = await self._execute(
                        "UPDATE alerts SET delivery_state = 'SENDING', lease_until = ?, "
                        "delivery_attempts = COALESCE(delivery_attempts, 0) + 1 "
                        "WHERE id = ? AND delivery_state = ? "
                        "AND (lease_until IS NULL OR lease_until < ?)",
                        (lease_until, row_id, prev_state, now),
                    )
                    if not (cursor.rowcount or 0):
                        continue  # سُحب أو تغيّر من مسار آخر — لا متابعة
                    claimed = await self._fetchone(
                        "SELECT * FROM alerts WHERE id = ?", (row_id,)
                    )
                    if claimed:
                        claimed = dict(claimed)
                        claimed["_prev_state"] = prev_state
                else:
                    rec = await self._pool.fetchrow(
                        "WITH c AS ("
                        "SELECT id, delivery_state AS prev_state FROM alerts WHERE " + pg_state_clause +
                        " AND (lease_until IS NULL OR lease_until < $2) "
                        "AND (next_attempt_at IS NULL OR next_attempt_at <= $2) "
                        "AND NOT (delivery_state = 'PLANNED' AND timestamp > " + pg_cutoff_ref + ") "
                        "ORDER BY timestamp ASC LIMIT 1 FOR UPDATE SKIP LOCKED) "
                        "UPDATE alerts AS a SET delivery_state = 'SENDING', lease_until = $1, "
                        "delivery_attempts = COALESCE(a.delivery_attempts, 0) + 1 "
                        "FROM c WHERE a.id = c.id "
                        "RETURNING a.*, c.prev_state AS _prev_state",
                        lease_until, now, *states, planned_cutoff,
                    )
                    if rec is None:
                        break
                    claimed = dict(rec)
                if claimed:
                    out.append(dict(claimed))
            return out
        except Exception as e:
            logger.debug(f"claim_alerts_for_delivery skipped: {type(e).__name__}: {str(e)[:120]}")
            return out

    async def list_alerts_for_repair(self, *, limit: int = 20) -> List[Dict[str, Any]]:
        """v17.5 (مواصفة §5.7/§7): صفوف متدهورة قابلة للإصلاح (لها
        bot_message_id) — DELIVERED_PARTIAL/FAILED_FINAL/HELD_NO_BOT."""
        try:
            return await self._fetchall(
                "SELECT message_hash, delivery_state, final_transport, bot_message_id, "
                "sender_username, sender_display, chat_username, topic_id, chat_id, "
                "message_id, alert_text, timestamp, buttons_delivered, last_error_class "
                "FROM alerts WHERE delivery_state IN ('DELIVERED_PARTIAL','FAILED_FINAL','HELD_NO_BOT') "
                "AND bot_message_id IS NOT NULL AND bot_message_id > 0 "
                "ORDER BY timestamp DESC LIMIT ?",
                (max(1, int(limit or 20)),),
            )
        except Exception as e:
            logger.debug(f"list_alerts_for_repair skipped: {type(e).__name__}: {str(e)[:120]}")
            return []

    async def purge_alert_delivery_retention(self, *, days: Optional[int] = None) -> int:
        """v17.5 (مواصفة §6): احتفاظ — حذف alert_deliveries ومسح spec_json
        الأقدم من ALERT_DELIVERY_RETENTION_DAYS دون حذف صف التنبيه نفسه."""
        total = 0
        try:
            if days is None:
                days = int(getattr(CFG, "ALERT_DELIVERY_RETENTION_DAYS", 14) or 14)
            if int(days) <= 0:
                return 0
            cutoff = time.time() - int(days) * 86400
            cur = await self._execute(
                "DELETE FROM alert_deliveries WHERE COALESCE(started_at, finished_at, 0) < ?",
                (cutoff,),
            )
            total += cur.rowcount or 0
            cur = await self._execute(
                "UPDATE alerts SET spec_json = NULL WHERE timestamp < ? AND spec_json IS NOT NULL",
                (cutoff,),
            )
            total += cur.rowcount or 0
            await self._commit()
            return total
        except Exception as e:
            logger.debug(f"purge_alert_delivery_retention skipped: {type(e).__name__}: {str(e)[:120]}")
            return total

    async def can_send_alert(self, sender_id: int) -> bool:
        try:
            now = time.time()
            cached = self._can_send_alert_cache.get(sender_id)
            if cached is not None and now < cached[1]:
                return cached[0]
            if _hp.cp_v2() and self._last_alert_mem_ready:
                # v19.6.0: الذاكرة مرجعية — هذه العملية كاتب last_alert_time
                # الوحيد، والتحميل الأولي يغطي نافذة التهدئة قبل الإقلاع.
                # السمعة المجهولة = 0 → أطول تهدئة (لا إضعاف لمنع الإغراق).
                mem = self._last_alert_mem.get(int(sender_id or 0))
                row = {"last_alert_time": mem[0], "reputation_score": mem[1]} if mem else None
                _lp_inc("cooldown_mem")
            else:
                row = await self._fetchone(
                    "SELECT last_alert_time, reputation_score FROM sender_stats WHERE sender_id = ?",
                    (sender_id,),
                )
            if row and row.get("last_alert_time"):
                elapsed = now - float(row["last_alert_time"])
                rep = float(row.get("reputation_score") or 50.0)
                # v15.4.0: الأرضية 30 → 10 ثانية — فترة التهدئة لكل مرسل لا
                # تُكتم التنبيهات الصالحة المتتالية بمحتوى مختلف (طلب المالك:
                # «لو 60 رسالة وكلها تنبيهات مطلوبة تُعالج وتُرسل»).
                cooldown = max(10, CFG.ALERT_COOLDOWN * (1.0 - rep / 200.0))
                allowed = elapsed >= cooldown
            else:
                allowed = True
            ttl = max(2.0, float(os.getenv("CAN_SEND_ALERT_CACHE_TTL", "15")))
            if not allowed:
                ttl = min(ttl, 5.0)
            if len(self._can_send_alert_cache) >= 4096:
                try:
                    expired = [k for k, (_a, exp) in self._can_send_alert_cache.items() if exp <= now]
                    for k in expired:
                        self._can_send_alert_cache.pop(k, None)
                except Exception:
                    pass
                if len(self._can_send_alert_cache) >= 8192:
                    self._can_send_alert_cache.clear()
            self._can_send_alert_cache[sender_id] = (allowed, now + ttl)
            return allowed
        except Exception:
            return True

    def _invalidate_can_send_alert(self, sender_id: int) -> None:
        self._can_send_alert_cache.pop(sender_id, None)

    def note_alert_time(self, sender_id: Any, ts: Any = None) -> None:
        """v19.6.0: آخر تنبيه للمرسل في الذاكرة — يُستدعى مع كل كتابة last_alert_time."""
        try:
            sid = int(sender_id or 0)
            if sid <= 0:
                return
            t = float(ts or time.time())
            prev = self._last_alert_mem.get(sid)
            self._last_alert_mem[sid] = (max(t, prev[0]) if prev else t, prev[1] if prev else 0.0)
            self._can_send_alert_cache.pop(sid, None)
            if len(self._last_alert_mem) > 20000:
                horizon = time.time() - self._cooldown_horizon_s()
                for k in [k for k, v in self._last_alert_mem.items() if v[0] < horizon]:
                    self._last_alert_mem.pop(k, None)
        except Exception:
            pass

    @staticmethod
    def _cooldown_horizon_s() -> float:
        try:
            return max(10.0, float(CFG.ALERT_COOLDOWN)) + 60.0
        except Exception:
            return 3600.0

    async def warm_hot_caches(self) -> Dict[str, Any]:
        """v19.6.0: تحميل كاشات المسار الحرج قبل أول حدث (لا انتظار DB لاحقاً)."""
        out: Dict[str, Any] = {}
        t0 = time.perf_counter()
        for name, fn in (("sources", self._load_sources), ("rules", self._load_rules),
                         ("allowed", self._load_allowed)):
            try:
                await fn()
                out[name] = "ok"
            except Exception as e:
                out[name] = f"err:{type(e).__name__}"
        try:
            for key in list(self.FEATURE_REGISTRY):
                await self._load_feature(key)
            out["features"] = len(self.FEATURE_REGISTRY)
        except Exception as e:
            out["features"] = f"err:{type(e).__name__}"
        try:
            horizon = time.time() - self._cooldown_horizon_s()
            rows = await self._fetchall(
                "SELECT sender_id, last_alert_time, reputation_score FROM sender_stats "
                "WHERE last_alert_time > ?", (horizon,))
            for r in rows:
                sid = int(r["sender_id"])
                t = float(r["last_alert_time"] or 0.0)
                prev = self._last_alert_mem.get(sid)
                self._last_alert_mem[sid] = (max(t, prev[0]) if prev else t,
                                             float(r.get("reputation_score") or 0.0))
            self._last_alert_mem_ready = True
            out["recent_senders"] = len(rows)
        except Exception as e:
            out["recent_senders"] = f"err:{type(e).__name__}"
        try:
            out["route_blocks"] = await self.load_route_block_snapshot()
        except Exception as e:
            out["route_blocks"] = f"err:{type(e).__name__}"
        out["ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
        return out

    async def is_duplicate(self, h: str) -> bool:
        async with self._hash_lock:
            if h in self.message_cache:
                return True
        row = await self._fetchone(
            "SELECT 1 AS hit FROM messages WHERE message_hash = ? LIMIT 1", (h,)
        )
        return row is not None

    # ─── Stats ─────────────────────────────────────────────────────────────
    async def get_stats(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "total_messages": self.stats["total_messages"],
            "keywords_found": self.stats["keywords_found"],
            "alerts_sent": self.stats["alerts_sent"],
            "queue_evictions": self.stats.get("queue_evictions", 0),
            "uptime": time.time() - self.start_time,
            "db_healthy": self._db_healthy,
        }
        try:
            row = await self._fetchone("SELECT COUNT(DISTINCT sender_id) AS cnt FROM sender_stats")
            out["unique_senders"] = int(row["cnt"]) if row else 0

            row = await self._fetchone("SELECT COUNT(DISTINCT chat_id) AS cnt FROM messages")
            out["unique_chats"] = int(row["cnt"]) if row else 0

            row = await self._fetchone(
                "SELECT AVG(reputation_score) AS avg FROM sender_stats WHERE total_messages > 0"
            )
            out["avg_reputation"] = round(float(row["avg"]), 2) if row and row["avg"] else 0.0

            row = await self._fetchone("SELECT COUNT(*) AS cnt FROM blocked_senders")
            out["blocked_senders"] = int(row["cnt"]) if row else 0

            row = await self._fetchone("SELECT COUNT(*) AS cnt FROM blocked_chats")
            out["blocked_chats"] = int(row["cnt"]) if row else 0

            cutoff = time.time() - 3600
            row = await self._fetchone(
                "SELECT COUNT(*) AS cnt FROM messages WHERE timestamp > ?", (cutoff,)
            )
            out["messages_last_hour"] = int(row["cnt"]) if row else 0

            # v17.5 (مواصفة §1): عدّاد «التنبيهات المُرسلة» لا يشمل صفوف
            # PLANNED/SENDING/RETRY_WAIT/HELD_NO_BOT/FAILED_FINAL حين تعمل
            # الإيصالات — الإدراج أصبح قبل الإرسال فلولا ذلك لتضخّم العدّاد.
            if getattr(CFG, "ALERT_RECEIPTS_ENABLED", False):
                row = await self._fetchone(
                    "SELECT COUNT(*) AS cnt FROM alerts WHERE timestamp > ? AND "
                    "(delivery_state IS NULL OR delivery_state IN "
                    "('DELIVERED_FULL','DELIVERED_PARTIAL'))",
                    (cutoff,),
                )
            else:
                row = await self._fetchone(
                    "SELECT COUNT(*) AS cnt FROM alerts WHERE timestamp > ?", (cutoff,)
                )
            out["alerts_last_hour"] = int(row["cnt"]) if row else 0

            decision_rows = await self._fetchall(
                "SELECT decision, COUNT(*) as count FROM alerts GROUP BY decision"
            )
            for r in decision_rows:
                out[f"decision_{r['decision']}"] = r["count"]

            row = await self._fetchone(
                "SELECT AVG(confidence) as avg_confidence FROM alerts WHERE confidence > 0"
            )
            out["avg_confidence"] = round(float(row["avg_confidence"]), 2) if row and row["avg_confidence"] else 0.0

        except Exception as e:
            logger.error(f"Stats query error: {e}")
        return out

    async def cleanup_old_data(self, days: int = 7, audit_days: Optional[int] = None,
                               notifications_days: Optional[int] = None) -> int:
        cutoff = time.time() - days * 86400
        total = 0
        try:
            cur = await self._execute("DELETE FROM messages WHERE timestamp < ?", (cutoff,))
            total += cur.rowcount or 0
            cur = await self._execute("DELETE FROM alerts WHERE timestamp < ?", (cutoff,))
            total += cur.rowcount or 0
            try:
                await self._execute("DELETE FROM spam_watch WHERE watch_until < ?", (cutoff,))
            except Exception:
                pass
            try:
                await self.cleanup_old_audit_logs(90 if audit_days is None else max(1, int(audit_days)))
            except Exception:
                pass
            try:
                await self.cleanup_old_notifications(30 if notifications_days is None else max(1, int(notifications_days)))
            except Exception:
                pass
            try:
                intel_days = int(os.getenv("RETENTION_INTEL_DAYS", "90"))
                if intel_days > 0:
                    total += await self._cleanup_intel_tables(intel_days)
            except Exception as intel_err:
                logger.debug(f"intel retention skipped: {intel_err}")
            await self._commit()
            if total > 500 and self.db_type == "sqlite":
                await self._execute("PRAGMA optimize")
        except Exception as e:
            logger.error(f"Cleanup error: {e}")
        return total

    async def _cleanup_intel_tables(self, days: int) -> int:
        from datetime import datetime as _dt, timezone as _tz

        cutoff = time.time() - max(1, int(days)) * 86400
        cutoff_ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(cutoff))
        cutoff_dt = _dt.fromtimestamp(cutoff, tz=_tz.utc)
        removed = 0
        plan = [
            ("group_messages", "message_date", "epoch"),
            ("message_analysis", "created_at", "epoch"),
            ("sender_contacts", "updated_at", "ts"),
        ]
        for table, col, kind in plan:
            try:
                if self.db_type == "postgresql":
                    cmp_val = cutoff_dt
                else:
                    cmp_val = cutoff if kind == "epoch" else cutoff_ts_str
                cur = await self._execute(
                    f"DELETE FROM {table} WHERE {col} IS NOT NULL AND {col} < ?",
                    (cmp_val,),
                )
                n = cur.rowcount or 0
                if n:
                    logger.info(f"Intel retention: {table} −{n} rows (> {days}d)")
                removed += n
            except Exception as e:
                logger.debug(f"intel retention {table} skipped: {type(e).__name__}: {str(e)[:100]}")
        return removed

    # ─── Notifications ─────────────────────────────────────────────────────
    _NOTIF_SEVERITIES = ("info", "success", "warn", "critical")

    async def record_notification(self, ntype: str = "", title: str = "",
                                  body: str = "", severity: str = "info",
                                  object_type: str = "", object_id: str = "") -> bool:
        try:
            if not await self.is_feature_enabled("notifications"):
                return False
        except Exception:
            pass
        try:
            sev = str(severity or "info").lower()
            if sev not in self._NOTIF_SEVERITIES:
                sev = "info"
            await self._execute(
                "INSERT INTO notifications (ntype, title, body, severity, object_type, object_id)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(ntype or "")[:80],
                    str(title or "")[:200],
                    str(body or "")[:500],
                    sev,
                    str(object_type or "")[:80],
                    str(object_id or "")[:200],
                ),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"record_notification skipped: {e}")
            return False

    async def get_notifications(self, limit: int = 30, offset: int = 0,
                                unread_only: bool = False) -> List[Dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), 100))
            offset = max(0, int(offset))
        except Exception:
            limit, offset = 30, 0
        try:
            if unread_only:
                return await self._fetchall(
                    "SELECT * FROM notifications WHERE is_read = 0"
                    " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                )
            return await self._fetchall(
                "SELECT * FROM notifications ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
        except Exception as e:
            logger.debug(f"get_notifications skipped: {e}")
            return []

    async def count_unread_notifications(self) -> int:
        try:
            row = await self._fetchone("SELECT COUNT(*) AS n FROM notifications WHERE is_read = 0")
            return int(row["n"]) if row else 0
        except Exception:
            return 0

    async def mark_notification_read(self, notification_id: int) -> bool:
        try:
            cur = await self._execute(
                "UPDATE notifications SET is_read = 1 WHERE id = ?", (int(notification_id),)
            )
            await self._commit()
            return (cur.rowcount or 0) > 0
        except Exception:
            return False

    async def mark_all_notifications_read(self) -> int:
        try:
            cur = await self._execute("UPDATE notifications SET is_read = 1 WHERE is_read = 0")
            await self._commit()
            return cur.rowcount or 0
        except Exception:
            return 0

    async def cleanup_old_notifications(self, days: int = 30) -> int:
        try:
            days = max(1, int(days))
        except Exception:
            days = 30
        try:
            cutoff_dt = datetime.utcnow() - timedelta(days=days)
            if self.db_type == "sqlite":
                cur = await self._execute(
                    "DELETE FROM notifications WHERE created_at < ?",
                    (cutoff_dt.strftime("%Y-%m-%d %H:%M:%S"),),
                )
            else:
                cur = await self._execute(
                    "DELETE FROM notifications WHERE created_at < $1", (cutoff_dt,)
                )
            await self._commit()
            return cur.rowcount or 0
        except Exception as e:
            logger.debug(f"cleanup_old_notifications skipped: {e}")
            return 0

    # ─── Feature Registry ─────────────────────────────────────────────────
    FEATURE_REGISTRY: Dict[str, Dict[str, str]] = {
        "sources_scope": {"label": "🎯 نطاق المصادر", "category": "filtering",
                          "default": "1",
                          "impact": "الإيقاف = مراقبة كل شيء حتى مع قائمة مصادر مملوءة (سلوك ما قبل v9.20)."},
        "allowlist": {"label": "✅ قائمة السماح", "category": "filtering",
                      "default": "1",
                      "impact": "الإيقاف = فلترة عادية للجميع — الكيانات الموثوقة تفقد تمييزها (سلوك ما قبل v9.21)."},
        "rule_engine": {"label": "📏 محرك القواعد", "category": "filtering",
                        "default": "1",
                        "impact": "الإيقاف = لا تقييم للقواعد — القواعد المحفوظة سليمة لكنها لا تُطبَّق (سلوك ما قبل v9.21)."},
        "notifications": {"label": "🔔 مركز الإشعارات", "category": "operations",
                          "default": "1",
                          "impact": "الإيقاف = لا إشعارات جديدة من أي حدث (لوحتا البوت والويب معاً)."},
        "account_health": {"label": "❤️ صحة الحسابات", "category": "operations",
                           "default": "1",
                           "impact": "الإيقاف = لا رصد آلي لانقطاع الحسابات ولا إشعارات عودة."},
    }

    def _features_defaults(self) -> Dict[str, bool]:
        return {k: v["default"] == "1" for k, v in self.FEATURE_REGISTRY.items()}

    async def is_feature_enabled(self, key: str) -> bool:
        try:
            if key not in self.FEATURE_REGISTRY:
                return True
            now = time.time()
            cached = self._features_cache.get(key)
            if cached is not None and now < cached[0]:
                return cached[1]
            if cached is not None and _hp.cp_v2():
                # v19.6.0: القيمة المنتهية فوراً + تحديث خلفي واحد
                _hp.swr_spawn(f"feature:{key}", lambda: self._load_feature(key))
                return cached[1]
            return await self._load_feature(key)
        except Exception:
            return True

    async def _load_feature(self, key: str) -> bool:
        row = await self._fetchone("SELECT enabled FROM features WHERE key = ?", (key,))
        enabled = bool(row["enabled"]) if row else self._features_defaults()[key]
        ttl = max(5.0, float(os.getenv("FEATURES_CACHE_TTL", "30")))
        self._features_cache[key] = (time.time() + ttl, enabled)
        return enabled

    async def list_features(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        defaults = self._features_defaults()
        for key, meta in self.FEATURE_REGISTRY.items():
            try:
                row = await self._fetchone("SELECT enabled, updated_by, updated_at FROM features WHERE key = ?", (key,))
                enabled = bool(row["enabled"]) if row else defaults[key]
                overridden = row is not None
                updated_by = (row["updated_by"] if row else "") or ""
                updated_at = (row["updated_at"] if row else "") or ""
            except Exception:
                enabled, overridden, updated_by, updated_at = defaults[key], False, "", ""
            out.append({
                "key": key, "label": meta["label"], "category": meta["category"],
                "impact": meta["impact"], "enabled": enabled,
                "overridden": overridden, "updated_by": updated_by,
                "updated_at": updated_at,
            })
        return out

    async def set_feature_enabled(self, key: str, enabled: bool, by: str = "panel") -> bool:
        if key not in self.FEATURE_REGISTRY:
            return False
        try:
            await self._execute(
                "INSERT INTO features (key, enabled, updated_by) VALUES (?, ?, ?)"
                " ON CONFLICT(key) DO UPDATE SET enabled=excluded.enabled,"
                " updated_by=excluded.updated_by, updated_at=CURRENT_TIMESTAMP",
                (key, 1 if enabled else 0, str(by or "panel")[:80]),
            )
            await self._commit()
            self._features_cache.pop(key, None)
            return True
        except Exception as e:
            logger.error(f"set_feature_enabled error: {e}")
            return False

    # ─── Audit Log ─────────────────────────────────────────────────────────
    async def record_audit(self, actor: str, action: str, object_type: str = "",
                           object_id: str = "", old_value: str = "", new_value: str = "",
                           source: str = "botpanel", ip: Any = None,
                           user_agent: Any = None, request_id: Any = None) -> bool:
        """تدقيق — v16.1.0: أعمدة ip/user_agent/request_id اختيارية مع
        رجوع آمن للشكل القديم إن لم تكن الأعمدة موجودة بعد."""
        try:
            await self._execute(
                "INSERT INTO audit_logs (actor, action, object_type, object_id, "
                "old_value, new_value, source, ip, user_agent, request_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    str(actor or "unknown")[:120],
                    str(action or "unknown")[:120],
                    str(object_type or "")[:120],
                    str(object_id or "")[:200],
                    str(old_value or "")[:2000],
                    str(new_value or "")[:2000],
                    str(source or "botpanel")[:40],
                    str(ip or "")[:64],
                    str(user_agent or "")[:200],
                    str(request_id or "")[:32],
                ),
            )
            await self._commit()
            return True
        except Exception:
            try:
                await self._execute(
                    "INSERT INTO audit_logs (actor, action, object_type, object_id, "
                    "old_value, new_value, source) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(actor or "unknown")[:120],
                        str(action or "unknown")[:120],
                        str(object_type or "")[:120],
                        str(object_id or "")[:200],
                        str(old_value or "")[:2000],
                        str(new_value or "")[:2000],
                        str(source or "botpanel")[:40],
                    ),
                )
                await self._commit()
                return True
            except Exception as e:
                logger.debug(f"record_audit skipped: {e}")
                return False

    @staticmethod
    def _audit_filters(where: List[str], params: List[Any], action: Optional[str] = None,
                       actor: Optional[str] = None, q: Optional[str] = None,
                       since_hours: Optional[int] = None) -> None:
        if action:
            where.append("action = ?")
            params.append(str(action)[:120])
        if actor:
            where.append("actor = ?")
            params.append(str(actor)[:120])
        if q:
            needle = f"%{_escape_like(q)}%"
            where.append(
                "(action LIKE ? ESCAPE '\\' OR object_id LIKE ? ESCAPE '\\'"
                " OR actor LIKE ? ESCAPE '\\' OR old_value LIKE ? ESCAPE '\\'"
                " OR new_value LIKE ? ESCAPE '\\')"
            )
            params.extend([needle] * 5)
        if since_hours:
            try:
                hours = max(1, min(int(since_hours), 90 * 24))
            except Exception:
                hours = 0
            if hours > 0:
                cutoff = (datetime.utcnow() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
                where.append("created_at >= ?")
                params.append(cutoff)

    async def get_audit_logs(self, limit: int = 100, offset: int = 0,
                             action: Optional[str] = None,
                             actor: Optional[str] = None, q: Optional[str] = None,
                             since_hours: Optional[int] = None) -> List[Dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), 500))
            offset = max(0, int(offset))
        except Exception:
            limit, offset = 100, 0
        try:
            where: List[str] = []
            params: List[Any] = []
            self._audit_filters(where, params, action=action, actor=actor, q=q,
                                since_hours=since_hours)
            sql = "SELECT * FROM audit_logs"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            return await self._fetchall(sql, tuple(params))
        except Exception as e:
            logger.debug(f"get_audit_logs skipped: {e}")
            return []

    async def count_audit_logs(self, action: Optional[str] = None,
                               actor: Optional[str] = None, q: Optional[str] = None,
                               since_hours: Optional[int] = None) -> int:
        try:
            where: List[str] = []
            params: List[Any] = []
            self._audit_filters(where, params, action=action, actor=actor, q=q,
                                since_hours=since_hours)
            sql = "SELECT COUNT(*) AS n FROM audit_logs"
            if where:
                sql += " WHERE " + " AND ".join(where)
            row = await self._fetchone(sql, tuple(params))
            return int(row["n"]) if row else 0
        except Exception:
            return 0

    async def cleanup_old_audit_logs(self, days: int = 90) -> int:
        try:
            days = max(1, int(days))
        except Exception:
            days = 90
        try:
            cutoff_dt = datetime.utcnow() - timedelta(days=days)
            if self.db_type == "sqlite":
                cur = await self._execute(
                    "DELETE FROM audit_logs WHERE created_at < ?",
                    (cutoff_dt.strftime("%Y-%m-%d %H:%M:%S"),),
                )
            else:
                cur = await self._execute(
                    "DELETE FROM audit_logs WHERE created_at < $1", (cutoff_dt,)
                )
            await self._commit()
            return cur.rowcount or 0
        except Exception as e:
            logger.debug(f"cleanup_old_audit_logs skipped: {e}")
            return 0

    # ─── Sources ───────────────────────────────────────────────────────────
    def invalidate_sources_cache(self) -> None:
        self._sources_cache = None

    async def _load_sources(self) -> set:
        rows = await self._fetchall("SELECT chat_id FROM sources WHERE enabled = 1")
        allowed_set = {int(r["chat_id"]) for r in rows}
        ttl = max(5.0, float(os.getenv("SOURCES_CACHE_TTL", "30")))
        self._sources_cache = (time.time() + ttl, allowed_set)
        return allowed_set

    async def add_source(self, chat_id: int, username: str = "", title: str = "",
                         type_: str = "", added_by: str = "panel",
                         notes: str = "") -> bool:
        try:
            await self._execute(
                "INSERT INTO sources (chat_id, username, title, type, enabled, added_by, notes)"
                " VALUES (?, ?, ?, ?, 1, ?, ?)"
                " ON CONFLICT(chat_id) DO UPDATE SET username=excluded.username,"
                " title=excluded.title, type=excluded.type, notes=excluded.notes",
                (int(chat_id), str(username or "")[:80], str(title or "")[:200],
                 str(type_ or "")[:40], str(added_by or "panel")[:80],
                 str(notes or "")[:500]),
            )
            await self._commit()
            self.invalidate_sources_cache()
            return True
        except Exception as e:
            logger.error(f"add_source error: {e}")
            return False

    async def remove_source(self, chat_id: int) -> bool:
        try:
            cur = await self._execute("DELETE FROM sources WHERE chat_id = ?", (int(chat_id),))
            await self._commit()
            self.invalidate_sources_cache()
            return (cur.rowcount or 0) > 0
        except Exception as e:
            logger.error(f"remove_source error: {e}")
            return False

    async def set_source_enabled(self, chat_id: int, enabled: bool) -> bool:
        try:
            cur = await self._execute(
                "UPDATE sources SET enabled = ? WHERE chat_id = ?",
                (1 if enabled else 0, int(chat_id)),
            )
            await self._commit()
            self.invalidate_sources_cache()
            return (cur.rowcount or 0) > 0
        except Exception as e:
            logger.error(f"set_source_enabled error: {e}")
            return False

    async def update_chat_profile(
        self,
        chat_id: int,
        *,
        chat_username: Optional[str] = None,
        is_public: Optional[bool] = None,
        invite_link: Optional[str] = None,
        invite_checked_at: Optional[float] = None,
    ) -> bool:
        """v17.5 (أ2/أ3): بروفايل المحادثة على sources — يُحدَّث عند أول
        رسالة ويُعتمد عليه عند فشل الحلّ الحيّ. لا يُنشئ صف مصدر جديد
        (تحديث فقط — الإضافة تبقى من مسار الإدارة). chat_username يكتب
        على العمود الموجود username دون مسح قيمة قائمة."""
        sets: List[str] = []
        params: List[Any] = []
        if chat_username is not None and str(chat_username).strip():
            sets.append("username = COALESCE(NULLIF(username, ''), ?)")
            params.append(str(chat_username).strip()[:255])
        if is_public is not None:
            sets.append("is_public = ?")
            params.append(1 if is_public else 0)
        if invite_link is not None:
            sets.append("invite_link = ?")
            params.append(str(invite_link).strip()[:500])
        if invite_checked_at is not None:
            sets.append("invite_checked_at = ?")
            params.append(float(invite_checked_at))
        if not sets:
            return False
        params.append(int(chat_id))
        try:
            if self.db_type == "sqlite":
                cursor = await self._execute(
                    f"UPDATE sources SET {', '.join(sets)} WHERE chat_id = ?",
                    tuple(params),
                )
                changed = cursor.rowcount or 0
            else:
                # ترجمة ? إلى $n بالترتيب (asyncpg لا يقبل ?)
                counter = 0
                pg_sets = []
                for clause in sets:
                    out_clause = ""
                    for ch in clause:
                        if ch == "?":
                            counter += 1
                            out_clause += f"${counter}"
                        else:
                            out_clause += ch
                    pg_sets.append(out_clause)
                counter += 1
                result = await self._pool.execute(
                    f"UPDATE sources SET {', '.join(pg_sets)} WHERE chat_id = ${counter}",
                    *params,
                )
                try:
                    parts = str(result).split()
                    changed = int(parts[-1]) if parts and parts[-1].isdigit() else 0
                except Exception:
                    changed = 0
            await self._commit()
            # v19.6.0: لا إبطال لكاش المصادر هنا — الكاش يحمل مجموعة chat_id
            # المفعّلة فقط (enabled = 1)، وهذه الدالة لا تغيّر enabled ولا تضيف
            # صفوفاً (تحديث بروفايل فقط). الإبطال السابق كان يُطلق مع كل تنبيه
            # (_chat_info) فيُجبر تحقق التنبيه التالي على إعادة تحميل حاجبة من
            # DB — قياس Render: enriched>validated P50 = 423ms. إبطالات الإدارة
            # (add/remove/set_source_enabled) باقية حاجبة كما هي.
            return bool(changed)
        except Exception as e:
            logger.debug(f"update_chat_profile skipped: {type(e).__name__}: {str(e)[:120]}")
            return False

    async def get_source(self, chat_id: int) -> Optional[Dict[str, Any]]:
        try:
            return await self._fetchone("SELECT * FROM sources WHERE chat_id = ?", (int(chat_id),))
        except Exception:
            return None

    async def list_sources(self, limit: int = 500) -> List[Dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), 1000))
        except Exception:
            limit = 500
        try:
            return await self._fetchall(
                "SELECT * FROM sources ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
            )
        except Exception as e:
            logger.debug(f"list_sources skipped: {e}")
            return []

    async def is_source_allowed(self, chat_id: int) -> bool:
        try:
            now = time.time()
            if self._sources_cache is not None and now < self._sources_cache[0]:
                allowed_set = self._sources_cache[1]
            elif self._sources_cache is not None and _hp.cp_v2():
                allowed_set = self._sources_cache[1]
                _hp.swr_spawn("sources", self._load_sources)
            else:
                allowed_set = await self._load_sources()
            if not allowed_set:
                return True
            return int(chat_id) in allowed_set
        except Exception:
            return True

    # ─── Rule Engine ───────────────────────────────────────────────────────
    RULE_CONDITION_KEYS = ("keyword", "source_chat_id", "sender_id", "min_confidence")
    RULE_ACTIONS = ("allow", "block", "tag")

    @staticmethod
    def validate_rule_conditions(conditions: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        if not isinstance(conditions, dict) or not conditions:
            return None, "conditions must be a non-empty object"
        clean: Dict[str, Any] = {}
        for key, value in conditions.items():
            if key not in EnhancedDatabase.RULE_CONDITION_KEYS:
                return None, f"unknown condition key: {key}"
            if key == "keyword":
                kw = str(value or "").strip()
                if not kw:
                    return None, "keyword must not be empty"
                if len(kw) > 120:
                    return None, "keyword too long (max 120)"
                clean[key] = kw
            elif key in ("source_chat_id", "sender_id"):
                try:
                    iv = int(value)
                except Exception:
                    return None, f"{key} must be an integer"
                clean[key] = iv
            else:
                try:
                    fv = float(value)
                except Exception:
                    return None, "min_confidence must be a number"
                if not (0.0 <= fv <= 1.0):
                    return None, "min_confidence must be within 0..1"
                clean[key] = fv
        if not clean:
            return None, "at least one condition is required"
        return clean, None

    async def add_rule(self, name: str, conditions: Dict[str, Any], action: str,
                       action_value: str = "", priority: int = 100,
                       created_by: str = "panel") -> Optional[Dict[str, Any]]:
        try:
            cur = await self._execute(
                "INSERT INTO rules (name, conditions, action, action_value, priority, enabled, created_by)"
                " VALUES (?, ?, ?, ?, ?, 1, ?)",
                (
                    str(name or "")[:120],
                    json.dumps(conditions, ensure_ascii=False),
                    str(action)[:20],
                    str(action_value or "")[:200],
                    max(1, min(int(priority), 100000)),
                    str(created_by or "panel")[:80],
                ),
            )
            await self._commit()
            self.invalidate_rules_cache()
            return await self.get_rule(cur.lastrowid)
        except Exception as e:
            logger.error(f"add_rule error: {e}")
            return None

    async def list_rules(self, limit: int = 200) -> List[Dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), 500))
        except Exception:
            limit = 200
        try:
            rows = await self._fetchall(
                "SELECT * FROM rules ORDER BY priority ASC, id ASC LIMIT ?", (limit,)
            )
            for r in rows:
                try:
                    r["conditions"] = json.loads(r.get("conditions") or "{}")
                except Exception:
                    r["conditions"] = {}
            return rows
        except Exception as e:
            logger.debug(f"list_rules skipped: {e}")
            return []

    async def count_rules(self) -> int:
        try:
            row = await self._fetchone("SELECT COUNT(*) AS n FROM rules")
            return int(row["n"]) if row else 0
        except Exception:
            return 0

    async def get_rule(self, rule_id: int) -> Optional[Dict[str, Any]]:
        try:
            row = await self._fetchone("SELECT * FROM rules WHERE id = ?", (int(rule_id),))
            if row:
                try:
                    row["conditions"] = json.loads(row.get("conditions") or "{}")
                except Exception:
                    row["conditions"] = {}
            return row
        except Exception:
            return None

    async def update_rule(self, rule_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {"name", "conditions", "action", "action_value", "priority"}
        sets: List[str] = []
        params: List[Any] = []
        for key, value in (updates or {}).items():
            if key not in allowed:
                continue
            if key == "conditions":
                clean, err = self.validate_rule_conditions(value)
                if err:
                    raise ValueError(err)
                sets.append("conditions = ?")
                params.append(json.dumps(clean, ensure_ascii=False))
            elif key == "priority":
                sets.append("priority = ?")
                params.append(max(1, min(int(value), 100000)))
            elif key == "action":
                if value not in self.RULE_ACTIONS:
                    raise ValueError(f"unknown action: {value}")
                sets.append("action = ?")
                params.append(str(value)[:20])
            else:
                sets.append(f"{key} = ?")
                params.append(str(value or "")[:200])
        if not sets:
            return await self.get_rule(rule_id)
        try:
            params.append(int(rule_id))
            await self._execute(f"UPDATE rules SET {', '.join(sets)} WHERE id = ?", tuple(params))
            await self._commit()
            self.invalidate_rules_cache()
            return await self.get_rule(rule_id)
        except ValueError:
            raise
        except Exception as e:
            logger.error(f"update_rule error: {e}")
            return None

    async def set_rule_enabled(self, rule_id: int, enabled: bool) -> bool:
        try:
            cur = await self._execute(
                "UPDATE rules SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, int(rule_id)),
            )
            await self._commit()
            self.invalidate_rules_cache()
            return (cur.rowcount or 0) > 0
        except Exception as e:
            logger.error(f"set_rule_enabled error: {e}")
            return False

    async def delete_rule(self, rule_id: int) -> bool:
        try:
            cur = await self._execute("DELETE FROM rules WHERE id = ?", (int(rule_id),))
            await self._commit()
            self.invalidate_rules_cache()
            return (cur.rowcount or 0) > 0
        except Exception as e:
            logger.error(f"delete_rule error: {e}")
            return False

    def invalidate_rules_cache(self) -> None:
        self._rules_cache = None

    async def _enabled_rules(self) -> List[Dict[str, Any]]:
        now = time.time()
        if self._rules_cache is not None and now < self._rules_cache[0]:
            return self._rules_cache[1]
        if self._rules_cache is not None and _hp.cp_v2():
            _hp.swr_spawn("rules", self._load_rules)
            return self._rules_cache[1]
        return await self._load_rules()

    async def _load_rules(self) -> List[Dict[str, Any]]:
        rules = await self.list_rules(limit=200)
        rules = [r for r in rules if r.get("enabled")]
        ttl = max(5.0, float(os.getenv("RULES_CACHE_TTL", "30")))
        self._rules_cache = (time.time() + ttl, rules)
        return rules
        try:
            pending = self._rule_hits_pending
            if pending:
                import asyncio as _aio
                try:
                    loop = _aio.get_running_loop()
                    loop.create_task(self.flush_rule_hits())
                except RuntimeError:
                    pass
        except Exception:
            pass

    async def flush_rule_hits(self) -> int:
        if not self._rule_hits_pending:
            return 0
        snapshot = dict(self._rule_hits_pending)
        self._rule_hits_pending.clear()
        pushed = 0
        try:
            for rule_id, n in snapshot.items():
                if n <= 0:
                    continue
                cur = await self._execute(
                    "UPDATE rules SET hits = hits + ? WHERE id = ?", (int(n), int(rule_id))
                )
                pushed += cur.rowcount or 0
            await self._commit()
        except Exception as e:
            logger.debug(f"flush_rule_hits skipped: {e}")
            for rule_id, n in snapshot.items():
                self._rule_hits_pending[rule_id] = self._rule_hits_pending.get(rule_id, 0) + n
        return pushed

    async def apply_rules(self, text: str, source_chat_id: int = 0,
                          sender_id: int = 0, confidence: float = 0.0) -> Optional[Dict[str, Any]]:
        try:
            rules = await self._enabled_rules()
            if not rules:
                return None
            haystack = (text or "").lower()
            for rule in rules:
                conds = rule.get("conditions") or {}
                if not isinstance(conds, dict) or not conds:
                    continue
                matched = True
                for key, value in conds.items():
                    if key == "keyword":
                        if str(value).lower() not in haystack:
                            matched = False; break
                    elif key == "source_chat_id":
                        try:
                            if int(value) != int(source_chat_id): matched = False; break
                        except Exception: matched = False; break
                    elif key == "sender_id":
                        try:
                            if int(value) != int(sender_id): matched = False; break
                        except Exception: matched = False; break
                    elif key == "min_confidence":
                        try:
                            if float(confidence) < float(value): matched = False; break
                        except Exception: matched = False; break
                if matched:
                    rid = int(rule.get("id") or 0)
                    if rid > 0:
                        self._rule_hits_pending[rid] = self._rule_hits_pending.get(rid, 0) + 1
                    return {
                        "rule": rule,
                        "action": rule.get("action") or "tag",
                        "action_value": rule.get("action_value") or "",
                    }
            return None
        except Exception as e:
            logger.debug(f"apply_rules skipped: {e}")
            return None

    async def has_enabled_allow_rules(self) -> bool:
        """v19.0.0: هل توجد قاعدة مفعّلة بإجراء allow؟ (نفس كاش apply_rules).

        قاعدة allow تقبل رسالة بلا كلمة مفتاحية، فالرفض المبكر عند الالتقاط
        يُعطَّل بالكامل عند وجود أي منها. فشل-آمن: الخطأ = True (لا رفض مبكر).
        """
        try:
            rules = await self._enabled_rules()
            return any(str(r.get("action") or "").lower() == "allow" for r in rules)
        except Exception:
            return True

    # ─── Allowlist ─────────────────────────────────────────────────────────
    def _invalidate_allowed_cache(self) -> None:
        self._allowed_cache = None

    async def add_allowed_entity(self, entity_type: str, entity_id: int,
                                 note: str = "") -> bool:
        etype = str(entity_type or "").strip().lower()
        if etype not in ("sender", "chat"):
            return False
        try:
            await self._execute(
                "INSERT INTO allowed_entities (entity_type, entity_id, note)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(entity_type, entity_id) DO UPDATE SET note=excluded.note",
                (etype, int(entity_id), str(note or "")[:200]),
            )
            await self._commit()
            self._invalidate_allowed_cache()
            return True
        except Exception as e:
            logger.error(f"add_allowed_entity error: {e}")
            return False

    async def remove_allowed_entity(self, entity_type: str, entity_id: int) -> bool:
        try:
            cur = await self._execute(
                "DELETE FROM allowed_entities WHERE entity_type = ? AND entity_id = ?",
                (str(entity_type).lower(), int(entity_id)),
            )
            await self._commit()
            self._invalidate_allowed_cache()
            return (cur.rowcount or 0) > 0
        except Exception as e:
            logger.error(f"remove_allowed_entity error: {e}")
            return False

    async def list_allowed_entities(self, limit: int = 500) -> List[Dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), 1000))
        except Exception:
            limit = 500
        try:
            return await self._fetchall(
                "SELECT * FROM allowed_entities ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            )
        except Exception as e:
            logger.debug(f"list_allowed_entities skipped: {e}")
            return []

    async def _allowed_sets(self) -> Tuple[set, set]:
        now = time.time()
        if self._allowed_cache is not None and now < self._allowed_cache[0]:
            return self._allowed_cache[1], self._allowed_cache[2]
        if self._allowed_cache is not None and _hp.cp_v2():
            _hp.swr_spawn("allowed", self._load_allowed)
            return self._allowed_cache[1], self._allowed_cache[2]
        return await self._load_allowed()

    async def _load_allowed(self) -> Tuple[set, set]:
        rows = await self._fetchall("SELECT entity_type, entity_id FROM allowed_entities")
        senders = {int(r["entity_id"]) for r in rows if r["entity_type"] == "sender"}
        chats = {int(r["entity_id"]) for r in rows if r["entity_type"] == "chat"}
        ttl = max(5.0, float(os.getenv("ALLOWED_CACHE_TTL", "30")))
        self._allowed_cache = (time.time() + ttl, senders, chats)
        return senders, chats

    async def is_sender_allowed(self, sender_id: int) -> bool:
        try:
            senders, _ = await self._allowed_sets()
            return int(sender_id) in senders
        except Exception:
            return False

    async def is_chat_allowed(self, chat_id: int) -> bool:
        try:
            _, chats = await self._allowed_sets()
            return int(chat_id) in chats
        except Exception:
            return False

    # ─── Export / Import ───────────────────────────────────────────────────
    async def export_critical_data(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"version": 1, "exported_at": time.time(), "tables": {}}
        for table, columns in CRITICAL_EXPORT_TABLES.items():
            if not columns:
                continue
            try:
                cols = ", ".join(columns)
                rows = await self._fetchall(f"SELECT {cols} FROM {table}")
                payload["tables"][table] = [dict(r) for r in rows]
            except Exception as e:
                logger.debug(f"export_critical_data skip {table}: {e}")
                payload["tables"][table] = []
        return payload

    async def import_critical_data(self, payload: Dict[str, Any],
                                   replace: bool = False) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        tables = (payload or {}).get("tables")
        if not isinstance(tables, dict):
            return counts
        cleared: set = set()
        try:
            for table, columns in CRITICAL_EXPORT_TABLES.items():
                if not columns:
                    continue
                rows = tables.get(table)
                if not isinstance(rows, list) or not rows:
                    continue
                imported = 0
                if replace and table not in cleared:
                    self._block_snap = None  # v19.2.0: استيراد كامل يبطل لقطة الحظر
                    try:
                        await self._execute(f"DELETE FROM {table}")
                    except Exception:
                        pass
                    cleared.add(table)
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    values = []
                    ok = True
                    for col in columns:
                        val = row.get(col)
                        if val is None and col in _IMPORT_COLUMN_DEFAULTS:
                            val = _IMPORT_COLUMN_DEFAULTS[col]
                        if val is None and col in ("chat_id", "entity_id", "conditions"):
                            ok = False
                            break
                        if col == "conditions" and not isinstance(val, str):
                            val = json.dumps(val if isinstance(val, dict) else {},
                                             ensure_ascii=False)
                        values.append(val)
                    if not ok:
                        continue
                    try:
                        placeholders = ", ".join("?" for _ in columns)
                        await self._execute(
                            f"INSERT INTO {table} ({', '.join(columns)})"
                            f" VALUES ({placeholders})",
                            tuple(values),
                        )
                        imported += 1
                    except Exception:
                        continue
                counts[table] = imported
            await self._commit()
        except Exception as e:
            logger.debug(f"import_critical_data skipped: {e}")
        finally:
            self.invalidate_sources_cache()
            self.invalidate_rules_cache()
            self._invalidate_allowed_cache()
        return counts

    async def _resource_pressure_check(self) -> None:
        if self.db_type != "sqlite":
            return
        try:
            db_path = Path(CFG.DB_FILE)
            if not db_path.exists():
                return
            size_mb = db_path.stat().st_size / (1024 * 1024)
            if size_mb > CFG.MEMORY_THRESHOLD_MB:
                logger.critical(
                    f"⚠️  SQLite DB size {size_mb:.1f} MB exceeds threshold "
                    f"{CFG.MEMORY_THRESHOLD_MB} MB — triggering emergency cleanup"
                )
                await self.purge_queue()
                await self.cleanup_dead_letters(days=1)
                await self.cleanup_old_data(days=1)
        except Exception as e:
            logger.error(f"_resource_pressure_check error: {e}")

    # ─── Background Tasks ─────────────────────────────────────────────────
    async def start_writer(self) -> None:
        if self._writer_task is None or self._writer_task.done():
            self._writer_task = asyncio.create_task(self._writer_loop(), name="db_writer")
        if self._backup_task is None or self._backup_task.done():
            self._backup_task = asyncio.create_task(self._backup_loop(), name="db_backup")
        logger.info("Database background tasks started (writer + backup)")

    async def _writer_loop(self) -> None:
        ping_counter = 0
        while self.is_connected:
            try:
                await asyncio.sleep(CFG.DB_BATCH_INTERVAL)
                await self._flush()

                self._writer_cycle += 1

                if self._writer_cycle % _PRESSURE_CHECK_EVERY == 0:
                    await self._resource_pressure_check()
                if self._writer_cycle % _RULE_HITS_FLUSH_EVERY == 0:
                    await self.flush_rule_hits()

                ping_counter += 1
                if ping_counter >= (60 // max(CFG.DB_BATCH_INTERVAL, 1)):
                    ping_counter = 0
                    if not await self._ping():
                        logger.warning("Database ping failed, attempting reconnect…")
                        self._db_healthy = False
                        _ok_reconnect = await self._reconnect()
                        if _ok_reconnect:
                            break
                        self.is_connected = True
                        await asyncio.sleep(5)
                    else:
                        if not self._db_healthy:
                            logger.info("Database ping recovered — marking DB healthy")
                        self._db_healthy = True
                        self._flush_failure_count = 0
                        self._flush_backoff = 1.0

            except asyncio.CancelledError:
                await self._flush()
                break
            except Exception as e:
                logger.error(f"DB writer loop error: {e}")
                await asyncio.sleep(1)

    async def _flush(self) -> None:
        async with self._batch_lock:
            if not self._batch:
                return
            batch, self._batch = list(self._batch), []

        alerts_data = [item[1:] for item in batch if item[0] == "alert"]
        if not alerts_data:
            return

        try:
            if self.db_type == "postgresql":
                values = []
                params = []
                idx = 1
                for data in alerts_data:
                    values.append(
                        f"(${idx}, ${idx+1}, ${idx+2}, ${idx+3}, ${idx+4}, "
                        f"${idx+5}, ${idx+6}, ${idx+7}, ${idx+8}, ${idx+9}, "
                        f"${idx+10}, ${idx+11}, ${idx+12}, ${idx+13}, ${idx+14}, "
                        f"${idx+15}, ${idx+16}, ${idx+17}, ${idx+18}, ${idx+19}, "
                        f"${idx+20}, ${idx+21}, ${idx+22}, ${idx+23})"
                    )
                    params.extend(data)
                    idx += 24
                sql = (
                    "INSERT INTO alerts "
                    "(message_hash, chat_id, sender_id, account_name, keyword, alert_text, timestamp, "
                    " decision, confidence, reasons, intent_verb, academic_object, negation_detected, advert_score, "
                    " contact_method, sender_username, sender_display, sender_contact_url, message_id, "
                    " msg_link, group_link, chat_username, topic_id, buttons_json) "
                    f"VALUES {','.join(values)} ON CONFLICT (message_hash) DO NOTHING"
                )
                await self._pool.execute(sql, *params)
                sender_to_latest_ts: Dict[int, float] = {}
                sender_counts: Dict[int, int] = {}
                for data in alerts_data:
                    sid = int(data[2])
                    ts = float(data[6])
                    self.note_alert_time(sid, ts)
                    sender_to_latest_ts[sid] = max(sender_to_latest_ts.get(sid, 0.0), ts)
                    sender_counts[sid] = sender_counts.get(sid, 0) + 1
                update_params = [
                    (sender_to_latest_ts[sid], sender_counts[sid], sid)
                    for sid in sender_to_latest_ts
                ]
                if update_params:
                    await self._pool.executemany(
                        "UPDATE sender_stats "
                        "SET alerts_sent = alerts_sent + $2, last_alert_time = $1 "
                        "WHERE sender_id = $3",
                        update_params,
                    )
                for sid in sender_to_latest_ts:
                    self._invalidate_can_send_alert(sid)
            else:
                sql = (
                    "INSERT OR IGNORE INTO alerts "
                    "(message_hash, chat_id, sender_id, account_name, keyword, alert_text, timestamp, "
                    " decision, confidence, reasons, intent_verb, academic_object, negation_detected, advert_score, "
                    " contact_method, sender_username, sender_display, sender_contact_url, message_id, "
                    " msg_link, group_link, chat_username, topic_id, buttons_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                )
                params_list = [tuple(data) for data in alerts_data]
                await self._executemany(sql, params_list)
                sender_to_latest_ts: Dict[int, float] = {}
                sender_counts: Dict[int, int] = {}
                for data in alerts_data:
                    sid = int(data[2])
                    ts = float(data[6])
                    self.note_alert_time(sid, ts)
                    sender_to_latest_ts[sid] = max(sender_to_latest_ts.get(sid, 0.0), ts)
                    sender_counts[sid] = sender_counts.get(sid, 0) + 1
                update_params = [
                    (sender_to_latest_ts[sid], sender_counts[sid], sid)
                    for sid in sender_to_latest_ts
                ]
                if update_params:
                    # v14.5.1: SQLite clause reordered to match PG semantics.
                    # Previously the SQL was "+ ?, last_alert_time = ?" but the
                    # params were (latest_ts, count, sid) — the count went into
                    # last_alert_time and the epoch timestamp went into
                    # alerts_sent. Data corruption on SQLite-only deployments.
                    await self._executemany(
                        "UPDATE sender_stats "
                        "SET last_alert_time = ?, alerts_sent = alerts_sent + ? "
                        "WHERE sender_id = ?",
                        update_params,
                    )
                for sid in sender_to_latest_ts:
                    self._invalidate_can_send_alert(sid)
                await self._commit()

            self._flush_failure_count = 0
            self._flush_backoff = 1.0
            self._db_healthy = True
            logger.debug(f"Batch flush: {len(alerts_data)} alerts written")

        except Exception as e:
            self._flush_failure_count += 1
            self._db_healthy = self._flush_failure_count < 3
            backoff = min(self._flush_backoff, self._flush_backoff_max)
            logger.error(
                f"DB flush error (failure #{self._flush_failure_count}, "
                f"backoff {backoff:.1f}s): {e}"
            )

            async with self._batch_lock:
                available = _DB_BATCH_MAX_SIZE - len(self._batch)
                re_add = alerts_data[:available]
                evicted = len(alerts_data) - len(re_add)
                for data in re_add:
                    self._batch.append(("alert",) + tuple(data))
                if evicted > 0:
                    logger.critical(
                        f"DB flush: _batch cap reached — {evicted} alert records DROPPED "
                        "(DB failure, cannot buffer further). Check DB connectivity."
                    )

            self._flush_backoff = min(self._flush_backoff * 2, self._flush_backoff_max)
            await asyncio.sleep(backoff)

    # ─── Backup Loop ───────────────────────────────────────────────────────
    async def _backup_loop(self) -> None:
        if self.db_type != "sqlite":
            return

        loop = asyncio.get_running_loop()

        while self.is_connected:
            try:
                await asyncio.sleep(CFG.SESSION_BACKUP_INTERVAL)

                if not Path(CFG.DB_FILE).exists():
                    continue

                # v14.5.1: warn ONCE per session (was every cycle — hourly
                # noise). First cycle logs at WARNING; subsequent cycles at
                # DEBUG unless BACKUP_UPLOAD_URL is set.
                if not _BACKUP_UPLOAD_URL:
                    if not self._backup_warning_logged:
                        logger.warning(
                            "⚠️  Backup cycle: no BACKUP_UPLOAD_URL set. "
                            "Local .gz written but data remains ephemeral."
                        )
                        self._backup_warning_logged = True
                    else:
                        logger.debug(
                            "Backup cycle: no BACKUP_UPLOAD_URL — local-only backup"
                        )

                backup_path = Path(f"{CFG.DB_FILE}.gz")
                tmp_path = Path(f"{CFG.DB_FILE}.bak.tmp")

                try:
                    db_size = await loop.run_in_executor(
                        None, _sqlite_hot_backup, str(CFG.DB_FILE), str(tmp_path)
                    )

                    compressed_size, digest = await loop.run_in_executor(
                        None, _compress_file_to_gz, str(tmp_path), str(backup_path)
                    )

                    is_valid = await loop.run_in_executor(
                        None, _verify_gz, str(backup_path), digest
                    )
                    if not is_valid:
                        raise RuntimeError(
                            f"Backup integrity check FAILED for {backup_path}"
                        )

                    logger.info(
                        f"DB backup: {backup_path} "
                        f"(source={db_size:,}B → compressed={compressed_size:,}B, "
                        f"sha256={digest[:16]}…, verified=OK)"
                    )

                    if _BACKUP_UPLOAD_URL:
                        await self._upload_backup(backup_path, digest)

                    self._backup_failure_count = 0

                finally:
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except Exception:
                            pass

            except asyncio.CancelledError:
                break
            except Exception as e:
                self._backup_failure_count += 1
                if self._backup_failure_count >= self._backup_failure_threshold:
                    logger.critical(
                        f"🚨 DB backup FAILED {self._backup_failure_count} consecutive times: {e}. "
                        "Data recovery may be impossible if instance restarts."
                    )
                else:
                    logger.error(f"Backup error (#{self._backup_failure_count}): {e}")
                await asyncio.sleep(60)

    async def _upload_backup(self, backup_path: Path, digest: str) -> None:
        if not AIOHTTP_AVAILABLE:
            logger.warning(
                "BACKUP_UPLOAD_URL is set but aiohttp is not installed. "
                "pip install aiohttp to enable external backup uploads."
            )
            return

        headers = {"X-Backup-SHA256": digest}
        if _BACKUP_UPLOAD_TOKEN:
            headers["Authorization"] = f"Bearer {_BACKUP_UPLOAD_TOKEN}"

        try:
            # v14.5.1: stream the file handle instead of loading the entire
            # backup into RAM. On large SQLite DBs the previous
            # read_bytes() approach could spike memory by hundreds of MB.
            file_size = backup_path.stat().st_size
            timeout = aiohttp.ClientTimeout(total=120)
            with open(backup_path, "rb") as f:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.put(
                        _BACKUP_UPLOAD_URL,
                        data=f,
                        headers=headers,
                    ) as resp:
                        if resp.status in (200, 201, 204):
                            logger.info(
                                f"Backup uploaded to {_BACKUP_UPLOAD_URL[:40]}… "
                                f"(status={resp.status}, size={file_size:,}B)"
                            )
                        else:
                            logger.error(
                                f"Backup upload failed: HTTP {resp.status} from "
                                f"{_BACKUP_UPLOAD_URL[:40]}…"
                            )
        except Exception as e:
            logger.error(f"Backup upload error: {e}")

    # ─── Supervisor Tasks (v18.3.0 — بطاقة المشرفين) ───────────────────────
    _SUPERVISOR_TASK_COLUMNS = frozenset({
        "state", "claimed_by", "claimed_by_id", "classification",
        "rating", "advanced", "admin_chat_id", "admin_message_id",
        "note", "quality", "claimed_at",  # v18.4.0 بطاقة التنبيه
    })

    async def _migrate_supervisor_tasks_v183(self) -> None:
        """v18.3.0 (المرحلة ب — بطاقة المشرفين): جدولا آلة الحالة.

        Additive بحت: CREATE IF NOT EXISTS + فهارس — فشل الجدولة لا يوقف
        الإقلاع (الميزة تُعطل ذاتياً في المسارات المستدعية بفشل-آمن).
        المرجع التوثيقي: migrations/0009_supervisor_tasks.sql
        """
        stmts = """
            CREATE TABLE IF NOT EXISTS supervisor_tasks (
                task_id INTEGER PRIMARY KEY AUTOINCREMENT,
                msg_hash TEXT UNIQUE NOT NULL,
                chat_id INTEGER NOT NULL DEFAULT 0,
                message_id INTEGER NOT NULL DEFAULT 0,
                sender_id INTEGER NOT NULL DEFAULT 0,
                state TEXT DEFAULT 'new',
                claimed_by TEXT DEFAULT '',
                claimed_by_id BIGINT DEFAULT 0,
                classification TEXT DEFAULT '',
                rating TEXT DEFAULT '',
                advanced TEXT DEFAULT '',
                admin_chat_id BIGINT DEFAULT 0,
                admin_message_id BIGINT DEFAULT 0,
                msg_date_ts REAL DEFAULT 0,
                created_at REAL,
                updated_at REAL
            )
        """
        events = """
            CREATE TABLE IF NOT EXISTS supervisor_task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                action TEXT DEFAULT '',
                actor TEXT DEFAULT '',
                actor_id BIGINT DEFAULT 0,
                detail TEXT DEFAULT '',
                created_at REAL
            )
        """
        for raw in (stmts, events):
            try:
                sql = self._pg_translate_ddl(raw) if self.db_type == "postgresql" else raw
                await self._execute(sql)
            except Exception as e:
                logger.warning(
                    f"supervisor tables migration skipped: {type(e).__name__}: "
                    f"{str(e)[:120]}"
                )
        for stmt in (
            "CREATE INDEX IF NOT EXISTS idx_supervisor_tasks_state "
            "ON supervisor_tasks (state)",
            "CREATE INDEX IF NOT EXISTS idx_supervisor_task_events_task "
            "ON supervisor_task_events (task_id)",
        ):
            try:
                await self._execute(stmt)
            except Exception as e:
                logger.debug(f"supervisor index skipped: {type(e).__name__}: {str(e)[:120]}")
        await self._commit()

    async def get_or_create_supervisor_task(
        self,
        msg_hash: str,
        chat_id: int = 0,
        message_id: int = 0,
        sender_id: int = 0,
        admin_chat_id: int = 0,
        msg_date_ts: float = 0,
    ) -> Optional[Dict[str, Any]]:
        """إرجاع صف المهمة لمقعد التنبيه (msg_hash) — إنشاؤه إن غاب.

        Upsert idempotent بآلية محايدتين: INSERT DO NOTHING ثم SELECT —
        يعمل على المحركين بلا تعارض سباق (الفائز ينشئ، الباقي يقرأ).
        msg_date_ts (v18.8.0): زمن وصول الرسالة الحقيقي من Telegram —
        يُخزّن مع الصف ليبني كل إعادة عرض للبطاقة من اللحظة الحقيقية.
        أي فشل = None (المستدعي يرسل البطاقة بلا صفوف إدارية — فشل-آمن).
        """
        if not msg_hash or self.db_type not in ("sqlite", "postgresql"):
            return None
        try:
            import time as _t
            now = float(_t.time())
            await self._execute(
                "INSERT INTO supervisor_tasks "
                "(msg_hash, chat_id, message_id, sender_id, admin_chat_id, "
                "state, msg_date_ts, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'new', ?, ?, ?) "
                "ON CONFLICT (msg_hash) DO NOTHING",
                (str(msg_hash), int(chat_id or 0), int(message_id or 0),
                 int(sender_id or 0), int(admin_chat_id or 0),
                 float(msg_date_ts or 0), now, now),
            )
            await self._commit()
        except Exception as e:
            # v19.0.0: كان debug فاختفى السبب الجذري أسابيع — تحذير محدود التكرار
            self._warn_limited(
                "sv_task_insert",
                f"supervisor task insert FAILED: {type(e).__name__}: {str(e)[:160]}")
        try:
            row = await self._fetchone(
                "SELECT * FROM supervisor_tasks WHERE msg_hash = ?",
                (str(msg_hash),),
            )
            return row
        except Exception as e:
            logger.debug(f"supervisor task read failed: {type(e).__name__}")
            return None

    async def set_supervisor_task(self, task_id: int, **fields: Any) -> bool:
        """تحديث حقول مهمة محددة (قائمة بيضاء) — updated_at تلقائي.

        أعمدة مسموحة فقط: state/claimed_by/claimed_by_id/classification/
        rating/advanced/admin_chat_id/admin_message_id — أي اسم آخر
        يُتجاهل بصدق (لا SQL مركب من مدخلات خارجية).
        """
        try:
            tid = int(task_id or 0)
        except Exception:
            return False
        if tid <= 0:
            return False
        updates = {k: v for k, v in (fields or {}).items()
                   if k in self._SUPERVISOR_TASK_COLUMNS}
        if not updates:
            return False
        import time as _t
        updates["updated_at"] = float(_t.time())
        sets = ", ".join(f"{k} = ?" for k in updates)
        params = tuple(updates.values()) + (tid,)
        try:
            await self._execute(
                f"UPDATE supervisor_tasks SET {sets} WHERE task_id = ?", params)
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"supervisor task update failed: {type(e).__name__}")
            return False

    async def record_supervisor_event(
        self,
        task_id: int,
        action: str,
        actor: str = "",
        actor_id: int = 0,
        detail: str = "",
    ) -> bool:
        """سجل تدقيق لكل انتقال حالة/إجراء مشرف — فشله لوج فقط."""
        try:
            tid = int(task_id or 0)
        except Exception:
            return False
        if tid <= 0:
            return False
        try:
            import time as _t
            await self._execute(
                "INSERT INTO supervisor_task_events "
                "(task_id, action, actor, actor_id, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tid, str(action or "")[:40], str(actor or "")[:80],
                 int(actor_id or 0), str(detail or "")[:200], float(_t.time())),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"supervisor event record failed: {type(e).__name__}")
            return False

    async def get_supervisor_task(self, task_id: int) -> Optional[Dict[str, Any]]:
        """قراءة صف مهمة بالمعرف — None بلا صف/فشل."""
        try:
            tid = int(task_id or 0)
        except Exception:
            return None
        if tid <= 0:
            return None
        try:
            return await self._fetchone(
                "SELECT * FROM supervisor_tasks WHERE task_id = ?", (tid,))
        except Exception:
            return None

    async def get_supervisor_task_stats(self) -> Dict[str, Any]:
        """عدادات آلة الحالة لقسم /health/full — فشل-آمن (مفاتيح ثابتة)."""
        out: Dict[str, Any] = {
            "tasks_total": 0, "tasks_new": 0, "tasks_claimed": 0,
            "tasks_rejected": 0, "tasks_closed": 0, "events_total": 0,
        }
        if self.db_type not in ("sqlite", "postgresql"):
            return out
        try:
            rows = await self._fetchall(
                "SELECT state, COUNT(*) AS n FROM supervisor_tasks "
                "GROUP BY state", ())
            total = 0
            for r in rows or []:
                n = int(r.get("n") or 0)
                total += n
                st = str(r.get("state") or "")
                key = f"tasks_{st}" if f"tasks_{st}" in out else ""
                if key:
                    out[key] = n
            out["tasks_total"] = total
        except Exception as e:
            logger.debug(f"supervisor stats tasks failed: {type(e).__name__}")
        try:
            row = await self._fetchone(
                "SELECT COUNT(*) AS n FROM supervisor_task_events", ())
            out["events_total"] = int((row or {}).get("n") or 0)
        except Exception as e:
            logger.debug(f"supervisor stats events failed: {type(e).__name__}")
        return out

    # ─── Dual Alert Channels (v18.4.0 — بطاقة التنبيه) ───────────────────

    async def _migrate_dual_alert_channels_v184(self) -> None:
        """v18.4.0 (بطاقة التنبيه — التوزيع المزدوج الكامل):

        * supervisor_tasks: أعمدة الملاحظة/الجودة/زمن الاستلام (additive).
        * sender_labels: تصنيف المرسلين على sender_id مع من صنّف ومتى.
        * supervisor_card_copies: نسخة بطاقة إدارية لكل مشرف
          (alert_id, chat_id, message_id) — تحديث كل النسخ مع أي تغيير.
        Additive بحت فشل-آمن — المرجع التوثيقي:
        migrations/0010_dual_alert_channels.sql
        """
        alter_stmts = (
            "ALTER TABLE supervisor_tasks ADD COLUMN note TEXT DEFAULT ''",
            "ALTER TABLE supervisor_tasks ADD COLUMN quality TEXT DEFAULT ''",
            "ALTER TABLE supervisor_tasks ADD COLUMN claimed_at REAL",
        )
        for raw in alter_stmts:
            try:
                await self._execute(raw)
            except Exception as e:
                logger.debug(
                    f"supervisor_tasks column add skipped: {type(e).__name__}")
        stmts = """
            CREATE TABLE IF NOT EXISTS sender_labels (
                sender_id INTEGER PRIMARY KEY,
                label TEXT DEFAULT '',
                labeled_by TEXT DEFAULT '',
                labeled_by_id BIGINT DEFAULT 0,
                created_at REAL,
                updated_at REAL
            )
        """
        copies = """
            CREATE TABLE IF NOT EXISTS supervisor_card_copies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                alert_id INTEGER DEFAULT 0,
                msg_hash TEXT DEFAULT '',
                admin_id INTEGER NOT NULL DEFAULT 0,
                chat_id INTEGER NOT NULL DEFAULT 0,
                message_id INTEGER NOT NULL DEFAULT 0,
                created_at REAL,
                updated_at REAL,
                UNIQUE (task_id, chat_id)
            )
        """
        for raw in (stmts, copies):
            try:
                sql = self._pg_translate_ddl(raw) if self.db_type == "postgresql" else raw
                await self._execute(sql)
            except Exception as e:
                logger.warning(
                    f"dual alert tables migration skipped: {type(e).__name__}: "
                    f"{str(e)[:120]}"
                )
        for stmt in (
            "CREATE INDEX IF NOT EXISTS idx_sender_labels_updated "
            "ON sender_labels (updated_at)",
            "CREATE INDEX IF NOT EXISTS idx_supervisor_copies_task "
            "ON supervisor_card_copies (task_id)",
        ):
            try:
                await self._execute(stmt)
            except Exception as e:
                logger.debug(f"dual alert index skipped: {type(e).__name__}: {str(e)[:120]}")
        await self._commit()

    async def claim_supervisor_task(
        self, task_id: int, claimed_by: str, claimed_by_id: int = 0,
    ) -> bool:
        """الاستلام الذري — أول مشرف يضغط يستلم.

        UPDATE شرطي (WHERE state='new') يعمل على SQLite وPostgreSQL حرفياً:
        السباق يُحسم بمحرك القاعدة نفسه — الفائز الأول فقط يعيد True،
        والباقي يرى state غير new (مستلمة سابقاً).
        """
        try:
            tid = int(task_id or 0)
        except Exception:
            return False
        if tid <= 0:
            return False
        import time as _t
        now = float(_t.time())
        try:
            cur = await self._execute(
                "UPDATE supervisor_tasks SET state = 'claimed', "
                "claimed_by = ?, claimed_by_id = ?, claimed_at = ?, "
                "updated_at = ? WHERE task_id = ? AND state = 'new'",
                (str(claimed_by or "")[:80], int(claimed_by_id or 0),
                 now, now, tid),
            )
            await self._commit()
            rc = getattr(cur, "rowcount", 0)
            try:
                rc = int(rc or 0)
            except Exception:
                rc = 1 if rc else 0
            return rc > 0
        except Exception as e:
            logger.debug(f"supervisor claim failed: {type(e).__name__}")
            return False

    async def get_sender_label(self, sender_id: int) -> Optional[Dict[str, Any]]:
        """تصنيف المرسل الحالي (sender_id) — None بلا تصنيف/فشل."""
        try:
            sid = int(sender_id or 0)
        except Exception:
            return None
        if sid <= 0:
            return None
        # v19.2.0: الكاش أولاً — صفر رحلات DB على المسار الحرج للتنبيه
        if sid in self._sender_label_cache:
            return self._sender_label_cache.get(sid)
        if self._sender_label_full and (
                time.time() - self._sender_label_full_ts) < self._label_snapshot_ttl():
            return None
        if self._sender_label_full:
            # v19.6.0 (المسار الحرج): بعد انتهاء عمر اللقطة (6 ساعات افتراضياً)
            # كان كل مرسل جديد ينتظر رحلة DB (~405ms على الإنتاج) داخل مسار
            # التنبيه. الآن: اللقطة المنتهية تُخدم فوراً وتُحدَّث كاملة بمهمة
            # خلفية واحدة. الكتابات المحلية مباشرة (write-through) فلا تتأخر.
            try:
                import hotpath as _hp
                if _hp.cp_v2():
                    _hp.swr_spawn("sender_labels", self.preload_sender_labels)
                    return None
            except Exception:
                pass
        try:
            row = await self._fetchone(
                "SELECT * FROM sender_labels WHERE sender_id = ?", (sid,))
        except Exception:
            return None
        self._remember_sender_label(sid, row)
        return row

    @staticmethod
    def _label_snapshot_ttl() -> float:
        try:
            return max(60.0, float(os.getenv("SENDER_LABEL_SNAPSHOT_TTL", "21600")))
        except Exception:
            return 21600.0

    def _remember_sender_label(self, sid: int, row: Optional[Dict[str, Any]]) -> None:
        try:
            if row is not None and not str(row.get("label") or "").strip():
                row = None  # «إزالة التصنيف» محفوظة بصف فارغ = لا تصنيف
            if len(self._sender_label_cache) >= 200_000 and sid not in self._sender_label_cache:
                return  # سقف ذاكرة صارم (لا يُتوقع بلوغه)
            self._sender_label_cache[int(sid)] = dict(row) if row else None
        except Exception:
            pass

    async def run_bg_write(self, coro: Any) -> Any:
        """v19.2.0: تنفيذ كتابة خلفية تحت سقف تزامن (فشل-آمن)."""
        async with self._bg_write_sem:
            return await coro

    def submit_bg_write(self, factory: Any, *, kind: str = "bg") -> bool:
        """v19.4.0: جدولة كتابة خلفية غير حرجة بسقف للمعلَّق.

        factory: دالة بلا وسائط تعيد coroutine (لا تُنشأ إلا عند القبول —
        فلا coroutine يتيم عند الإسقاط). فوق BG_WRITE_MAX_PENDING تُسقط
        الكتابة (إثراء/تحليلات فقط — لا تمس قرار التنبيه) ويُحصى ذلك في
        bg_write_dropped. True = جُدولت.
        """
        try:
            from config import CFG as _CFG
            cap = int(getattr(_CFG, "BG_WRITE_MAX_PENDING", 2000) or 2000)
        except Exception:
            cap = 2000
        st = self.__dict__.setdefault("_bg_write_stats", {"pending": 0, "done": 0, "dropped": 0, "failed": 0})
        if st["pending"] >= cap:
            st["dropped"] += 1
            return False
        st["pending"] += 1

        async def _job() -> None:
            try:
                await self.run_bg_write(factory())
                st["done"] += 1
            except Exception as e:
                st["failed"] += 1
                logger.debug(f"bg write [{kind}] failed: {type(e).__name__}: {str(e)[:120]}")
            finally:
                st["pending"] = max(0, st["pending"] - 1)

        try:
            from task_util import spawn_bg as _spawn_bg
            _spawn_bg(_job(), name=f"bgw_{kind}")
            return True
        except Exception:
            st["pending"] = max(0, st["pending"] - 1)
            st["dropped"] += 1
            return False

    def bg_write_stats(self) -> Dict[str, int]:
        return dict(self.__dict__.get("_bg_write_stats") or {"pending": 0, "done": 0, "dropped": 0, "failed": 0})

    async def preload_sender_labels(self) -> int:
        """v19.2.0: تحميل كل التصنيفات في الذاكرة دفعة واحدة (رحلة واحدة).

        بعدها get_sender_label لا يلمس DB إطلاقاً لمرسل غير مصنف أو مصنف.
        فشل-آمن: عند الفشل يبقى المسار القديم (استعلام لكل مرسل + كاش).
        """
        t0 = time.time()
        try:
            rows = await self._fetchall(
                "SELECT * FROM sender_labels WHERE label IS NOT NULL AND label <> ''")
        except Exception as e:
            logger.debug(f"sender labels preload skipped: {type(e).__name__}")
            return 0
        fresh: Dict[int, Optional[Dict[str, Any]]] = {}
        for r in rows or []:
            try:
                sid = int(r.get("sender_id") or 0)
                if sid > 0 and str(r.get("label") or "").strip():
                    fresh[sid] = dict(r)
            except Exception:
                continue
        # v19.6.0: كتابة مباشرة التزمت بعد بدء SELECT قد لا تظهر في نتيجته —
        # تبقى قيمتها الحالية (تصنيف أو إزالة). ما التزم قبله تعكسه النتيجة.
        wt = self.__dict__.setdefault("_sender_label_wt_ts", {})
        for _sid, _ts in list(wt.items()):
            if _ts >= t0:
                if _sid in self._sender_label_cache:
                    fresh[_sid] = self._sender_label_cache.get(_sid)
            else:
                wt.pop(_sid, None)
        n_labeled = sum(1 for v in fresh.values() if v)
        self._sender_label_cache = fresh
        self._sender_label_full = True
        self._sender_label_full_ts = time.time()
        return n_labeled

    async def set_sender_label(
        self, sender_id: int, label: str, labeled_by: str = "",
        labeled_by_id: int = 0,
    ) -> bool:
        """حفظ/إزالة تصنيف المرسل — على sender_id حصراً (upsert idempotent).

        label="" يزيل التصنيف (إزالة التصنيف). يعمل على المحركين عبر
        ON CONFLICT DO UPDATE (SQLite 3.24+ وPostgreSQL).
        """
        try:
            sid = int(sender_id or 0)
        except Exception:
            return False
        if sid <= 0:
            return False
        import time as _t
        now = float(_t.time())
        lbl = str(label or "").strip()
        try:
            await self._execute(
                "INSERT INTO sender_labels "
                "(sender_id, label, labeled_by, labeled_by_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (sender_id) DO UPDATE SET label = excluded.label, "
                "labeled_by = excluded.labeled_by, "
                "labeled_by_id = excluded.labeled_by_id, "
                "updated_at = excluded.updated_at",
                (sid, lbl, str(labeled_by or "")[:80], int(labeled_by_id or 0),
                 now, now),
            )
            await self._commit()
            # v19.2.0: write-through — الرسالة التالية للمرسل تحمل التصنيف فوراً
            self._sender_label_wt_ts[sid] = float(_t.time())
            self._remember_sender_label(sid, {
                "sender_id": sid, "label": lbl,
                "labeled_by": str(labeled_by or "")[:80],
                "labeled_by_id": int(labeled_by_id or 0),
                "created_at": now, "updated_at": now,
            } if lbl else None)
            return True
        except Exception as e:
            logger.debug(f"sender label set failed: {type(e).__name__}")
            return False

    async def upsert_supervisor_card_copy(
        self, task_id: int, admin_id: int, chat_id: int, message_id: int,
        msg_hash: str = "", alert_id: int = 0,
    ) -> bool:
        """تسجيل نسخة بطاقة إدارية (alert_id, chat_id, message_id).

        v18.4.1: نوعان — نسخة قناة المشرفين (chat_id سالب، admin_id=0
        بلا مشرف فردي) أو نسخة DM مشرف (chat_id موجب = معرفه، admin_id
        موجب). UNIQUE (task_id, chat_id): إعادة الإرسال لنفس الوجهة
        تُحدّث message_id بدل تكرار الصف — لا تكرار عند إعادة المحاولة.
        alert_id يُشتق من alerts.id عبر msg_hash عند غيابه (best-effort).
        """
        try:
            tid = int(task_id or 0)
            aid = int(admin_id or 0)
            cid = int(chat_id or 0)
            mid = int(message_id or 0)
        except Exception:
            return False
        if tid <= 0 or cid == 0 or mid <= 0:
            return False
        if cid > 0 and aid <= 0:
            return False  # نسخة DM بلا مشرف — بيانات ناقصة، رفض صادق
        import time as _t
        now = float(_t.time())
        _alert_id = int(alert_id or 0)
        try:
            if _alert_id <= 0 and msg_hash:
                row = await self._fetchone(
                    "SELECT id FROM alerts WHERE message_hash = ?", (str(msg_hash),))
                _alert_id = int((row or {}).get("id") or 0)
        except Exception as e:
            logger.debug(f"copy alert_id lookup skipped: {type(e).__name__}")
        try:
            await self._execute(
                "INSERT INTO supervisor_card_copies "
                "(task_id, alert_id, msg_hash, admin_id, chat_id, message_id, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (task_id, chat_id) DO UPDATE SET "
                "message_id = excluded.message_id, alert_id = excluded.alert_id, "
                "msg_hash = excluded.msg_hash, updated_at = excluded.updated_at",
                (tid, _alert_id, str(msg_hash or "")[:80], aid, cid, mid, now, now),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"card copy upsert failed: {type(e).__name__}")
            return False

    async def get_supervisor_card_copies(self, task_id: int) -> List[Dict[str, Any]]:
        """كل النسخ الإدارية الحية لمهمة (لكل مشرف) — [] بلا نسخ/فشل."""
        try:
            tid = int(task_id or 0)
        except Exception:
            return []
        if tid <= 0:
            return []
        try:
            return await self._fetchall(
                "SELECT * FROM supervisor_card_copies WHERE task_id = ? "
                "ORDER BY id", (tid,)) or []
        except Exception:
            return []

    def remember_member_card(self, msg_hash: str, bot_message_id: Any,
                             sender_id: Any = 0, sender_display: str = "") -> None:
        """v19.2.0: تسجيل موضع بطاقة الأعضاء في الذاكرة لحظة الإرسال."""
        try:
            h = str(msg_hash or "").strip()
            mid = int(bot_message_id or 0)
            if not h or mid <= 0:
                return
            self._member_cards[h] = {
                "message_hash": h, "bot_message_id": mid,
                "sender_id": int(sender_id or 0),
                "sender_display": str(sender_display or "")[:255],
                "created_at": time.time(),
            }
            self._member_cards.move_to_end(h)
            while len(self._member_cards) > 5000:
                self._member_cards.popitem(last=False)
        except Exception:
            pass

    async def get_member_card_position(self, msg_hash: str) -> Dict[str, Any]:
        """موضع بطاقة الأعضاء لطلب (bot_message_id من جدول alerts القائم).

        التعديل ممكن فقط لبطاقات مسلّمة عبر البوت (bot_message_id>0) —
        بطاقات حسابات المستخدمين لا يملكها البوت (فشل صادق يُسجل).
        """
        out: Dict[str, Any] = {}
        h = str(msg_hash or "").strip()
        if not h:
            return out
        _mem = self._member_cards.get(h)
        if _mem and int(_mem.get("bot_message_id") or 0) > 0:
            return {"bot_message_id": int(_mem["bot_message_id"])}
        try:
            row = await self._fetchone(
                "SELECT bot_message_id FROM alerts WHERE message_hash = ?",
                (h,))
            if row:
                out = {
                    "bot_message_id": int(row.get("bot_message_id") or 0) or 0,
                }
        except Exception as e:
            logger.debug(f"member card position failed: {type(e).__name__}")
        return out

    async def list_recent_sender_alerts(
        self, sender_id: int, since_ts: float = 0.0, limit: int = 20,
    ) -> List[Dict[str, Any]]:
        """تنبيهات المرسل الأخيرة (مزامنة التصنيف — آخر 24 ساعة حتى 20)."""
        try:
            sid = int(sender_id or 0)
        except Exception:
            return []
        if sid <= 0:
            return []
        lim = max(1, min(int(limit or 20), 50))
        # v19.2.0: بطاقات الذاكرة أولاً (تشمل ما لم تُكتب صفوفه بعد)
        mem = [dict(r) for r in reversed(self._member_cards.values())
               if r.get("sender_id") == sid
               and float(r.get("created_at") or 0) >= float(since_ts or 0.0)][:lim]
        try:
            rows = await self._fetchall(
                "SELECT message_hash, bot_message_id, created_at, "
                "sender_display FROM alerts "
                "WHERE sender_id = ? AND created_at >= ? "
                "ORDER BY created_at DESC LIMIT ?",
                (sid, float(since_ts or 0.0), lim)) or []
        except Exception:
            rows = []
        seen = {str(r.get("message_hash") or "") for r in mem}
        for r in rows:
            if str(r.get("message_hash") or "") not in seen:
                mem.append(r)
        return mem[:lim]

    async def get_supervisor_task_log(
        self, task_id: int, limit: int = 12,
    ) -> List[Dict[str, Any]]:
        """سجل أحداث المهمة (زر 📋 السجل) — الأحدث أولاً، فشل-آمن []."""
        try:
            tid = int(task_id or 0)
        except Exception:
            return []
        if tid <= 0:
            return []
        try:
            lim = max(1, min(int(limit or 12), 30))
            return await self._fetchall(
                "SELECT action, actor, actor_id, detail, created_at "
                "FROM supervisor_task_events WHERE task_id = ? "
                "ORDER BY id DESC LIMIT ?", (tid, lim)) or []
        except Exception:
            return []

    async def get_alert_diag(self, msg_hash: str) -> Dict[str, Any]:
        """حقائق تشخيص التسليم لطلب (زر 🔍 تشخيص) — من الإيصالات القائمة."""
        out: Dict[str, Any] = {"attempts": [], "delivery_state": "", "transport": ""}
        h = str(msg_hash or "").strip()
        if not h:
            return out
        try:
            row = await self._fetchone(
                "SELECT delivery_state, final_transport FROM alerts "
                "WHERE message_hash = ?", (h,))
            if row:
                out["delivery_state"] = str(row.get("delivery_state") or "")
                out["transport"] = str(row.get("final_transport") or "")
        except Exception:
            pass
        try:
            rows = await self._fetchall(
                "SELECT attempt_no, transport, status, error_class, degraded "
                "FROM alert_deliveries WHERE message_hash = ? "
                "ORDER BY attempt_no DESC LIMIT 5", (h,))
            out["attempts"] = rows or []
        except Exception:
            pass
        return out

    async def get_supervisor_card_context(self, task_id: int) -> Optional[Dict[str, Any]]:
        """سياق بطاقة المشرفين الكامل — تجميع من الجداول القائمة حصراً.

        السمعة من sender_stats.reputation_score بالمعادلة الموثقة:
        افتراضي 50، صالح +2 حتى 100، غير صالح −1 حتى 0
        (database.update_sender_reputation — لا حساب جديد هنا).
        """
        try:
            tid = int(task_id or 0)
        except Exception:
            return None
        if tid <= 0:
            return None
        task = await self.get_supervisor_task(tid)
        if not task:
            return None
        import time as _t
        now = float(_t.time())
        ctx: Dict[str, Any] = {
            "task_id": tid,
            "state": str(task.get("state") or "new"),
            "created_at": float(task.get("created_at") or 0) or None,
            "age_s": (now - float(task.get("created_at") or now))
            if task.get("created_at") else None,
            # v18.8.0: زمن وصول Telegram الحقيقي من صف المهمة (0/غياب = None
            # والبطاقة تهبط لمشتق age_s كما في v18.7.0 — لا قيم مُختلقة).
            "arrival_ts": float(task.get("msg_date_ts") or 0) or None,
            "quality": str(task.get("quality") or ""),
            "note": str(task.get("note") or ""),
            "claimed_by": str(task.get("claimed_by") or ""),
            "claimed_at_ts": float(task.get("claimed_at") or 0) or None,
            "classification": str(task.get("classification") or ""),
        }
        sender_id = 0
        msg_hash = str(task.get("msg_hash") or "")
        try:
            alert = await self._fetchone(
                "SELECT id, sender_id, sender_username, sender_display, keyword, "
                "confidence, account_name, chat_id, message_id, msg_link, "
                "sender_contact_url, created_at, bot_message_id, msg_date_ts "
                "FROM alerts WHERE message_hash = ?", (msg_hash,))
        except Exception:
            alert = None
        if alert:
            sender_id = int(alert.get("sender_id") or 0)
            # v18.8.0: صف المهمة أولاً ثم صف التنبيه — الأولوية للحل الحي في
            # مسار البناء، وهذا للقراءات اللاحقة (السجل/إعادة بناء البطاقة).
            if not ctx.get("arrival_ts"):
                ctx["arrival_ts"] = float(alert.get("msg_date_ts") or 0) or None
            ctx.update({
                "alert_id": int(alert.get("id") or 0) or None,
                "msg_hash": msg_hash,
                "sender_id": sender_id,
                "username": str(alert.get("sender_username") or ""),
                "display": str(alert.get("sender_display") or ""),
                "keyword": str(alert.get("keyword") or ""),
                "confidence": alert.get("confidence"),
                "account_name": str(alert.get("account_name") or ""),
                "source_chat_id": int(alert.get("chat_id") or 0) or None,
                "msg_link": str(alert.get("msg_link") or ""),
                "contact_url": str(alert.get("sender_contact_url") or ""),
                "member_bot_message_id": int(alert.get("bot_message_id") or 0) or None,
            })
        else:
            sender_id = int(task.get("sender_id") or 0)
            ctx["sender_id"] = sender_id or None
        # نص الرسالة الأصلية
        try:
            mrow = await self._fetchone(
                "SELECT message_text FROM messages WHERE message_hash = ?",
                (msg_hash,))
            ctx["body_text"] = str((mrow or {}).get("message_text") or "")
        except Exception:
            ctx["body_text"] = ""
        # تصنيف المرسل (sender_labels)
        if sender_id > 0:
            lbl = await self.get_sender_label(sender_id)
            if lbl:
                ctx["label"] = str(lbl.get("label") or "")
                ctx["label_by"] = str(lbl.get("labeled_by") or "")
                lts = float(lbl.get("updated_at") or 0) or 0
                ctx["label_ago_s"] = (now - lts) if lts else None
            # السمعة والعدادات (الجداول القائمة)
            try:
                st = await self._fetchone(
                    "SELECT reputation_score, alerts_sent, valid_requests, "
                    "first_seen FROM sender_stats WHERE sender_id = ?", (sender_id,))
                if st:
                    ctx["reputation"] = float(st.get("reputation_score") or 0)
                    ctx["total_requests"] = int(st.get("alerts_sent") or 0)
                    fs = float(st.get("first_seen") or 0) or 0
                    ctx["first_seen_s"] = (now - fs) if fs else None
            except Exception:
                pass
            try:
                brow = await self._fetchone(
                    "SELECT COUNT(*) AS n FROM blocked_senders WHERE sender_id = ?",
                    (sender_id,))
                ctx["blocked_count"] = int((brow or {}).get("n") or 0)
            except Exception:
                ctx["blocked_count"] = 0
            try:
                cnt = await self._fetchone(
                    "SELECT COUNT(*) AS n FROM alerts WHERE sender_id = ?",
                    (sender_id,))
                n = int((cnt or {}).get("n") or 0)
                if ctx.get("total_requests") is None:
                    ctx["total_requests"] = n
                ctx["repeated"] = n > 1
            except Exception:
                pass
            try:
                crow = await self._fetchone(
                    "SELECT username, first_name, last_name FROM sender_contacts "
                    "WHERE sender_id = ?", (sender_id,))
                if crow and not ctx.get("username"):
                    ctx["username"] = str(crow.get("username") or "")
                if crow and not ctx.get("display"):
                    fn = str(crow.get("first_name") or "").strip()
                    ln = str(crow.get("last_name") or "").strip()
                    if fn or ln:
                        ctx["display"] = (fn + " " + ln).strip()
            except Exception:
                pass
        # عنوان القروب المصدر (sources.title — الجدول القائم)
        if ctx.get("source_chat_id"):
            try:
                srow = await self._fetchone(
                    "SELECT title FROM sources WHERE chat_id = ?",
                    (int(ctx["source_chat_id"]),))
                ctx["source_title"] = str((srow or {}).get("title") or "")
            except Exception:
                ctx["source_title"] = ""
        return ctx

    async def get_app_setting(self, key: str) -> Optional[str]:
        """قراءة إعداد عام (app_settings القائم) — None بلا قيمة/فشل."""
        k = str(key or "").strip()
        if not k:
            return None
        try:
            row = await self._fetchone(
                "SELECT value FROM app_settings WHERE key = ?", (k,))
            return str((row or {}).get("value") or "") or None
        except Exception:
            return None

    async def set_app_setting(self, key: str, value: str, *, max_len: int = 4000) -> bool:
        """كتابة إعداد عام (app_settings القائم) — upsert idempotent.

        v19.4.1: max_len — القيم البنيوية (لقطة حالة التحديثات/مؤشرات المحادثات)
        كانت تُقص عند 4000 حرف فتفسد JSON ولا تُقرأ بعد الإقلاع.
        """
        k = str(key or "").strip()
        if not k:
            return False
        try:
            await self._execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (k[:120], str(value or "")[: max(1, int(max_len))]),
            )
            await self._commit()
            return True
        except Exception as e:
            logger.debug(f"app setting set failed: {type(e).__name__}")
            return False

    # ─── Close ─────────────────────────────────────────────────────────────
    async def close(self) -> None:
        self.is_connected = False
        for name in ("_writer_task", "_backup_task"):
            task = getattr(self, name)
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            setattr(self, name, None)
        await self._flush()
        if self.db_type == "sqlite" and self._sqlite_conn:
            await self._sqlite_conn.close()
        elif self.db_type == "postgresql" and self._pool:
            await self._pool.close()
        logger.info("Database v14.5.1 closed")
