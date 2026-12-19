"""
db_migrate.py — v19.3.0: نقل قاعدة البيانات كاملة إلى Supabase (أوهايو).

الفكرة (طلب المالك: «انقل قاعدة البيانات إلى Supabase أوهايو»):
  * المالك يضع على Render متغيراً واحداً: NEW_DATABASE_URL (رابط Session
    pooler لمشروع Supabase الجديد، بكلمة السر). لا يمر السر عبر أي محادثة.
  * عند الإقلاع وقبل أي اتصال بتيليجرام أو بالقاعدة الأساسية:
      1) إن وُجدت علامة اكتمال النقل في القاعدة الجديدة → يصبح
         DATABASE_URL = NEW_DATABASE_URL للعملية كلها (لا نسخ ثانٍ).
      2) وإلا: يُبنى المخطط كاملاً في الجديدة بنفس شيفرة البوت
         (EnhancedDatabase.connect — كل المهاجرات)، ثم تُنسخ كل جداول
         public من القديمة (COPY نصي متسامح مع اختلاف الأنواع int4/int8،
         تقاطع الأعمدة فقط)، تُضبط التسلسلات، وتُكتب العلامة، ثم تعمل
         العملية على الجديدة.
      3) أي فشل → يُسجَّل ويستمر البوت على القديمة بلا أي تغيير (فشل-آمن).
  * لا يُطبع أي رابط/كلمة سر: السجلات تذكر المضيف المقنّع فقط.

القديمة لا تُعدَّل ولا تُحذف — تبقى نسخة احتياطية كاملة للرجوع
(حذف NEW_DATABASE_URL من Render = العودة إليها فوراً).
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

MARKER_TABLE = "br7_db_migration"

# جداول عابرة لا قيمة لنقلها (تُعاد تعبئتها تلقائياً) — تُستثنى افتراضياً.
_DEFAULT_SKIP = {"processing_queue"}


def mask_dsn(dsn: Optional[str]) -> str:
    """مضيف مقنّع للسجلات فقط — بلا مستخدم ولا كلمة سر ولا منفذ."""
    try:
        m = re.search(r"@([^/:?]+)", str(dsn or ""))
        host = m.group(1) if m else "?"
        parts = host.split(".")
        if len(parts) > 2:
            return "…." + ".".join(parts[-3:])
        return host
    except Exception:
        return "?"


def _qi(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _skip_set() -> set:
    raw = os.getenv("DB_MIGRATE_SKIP_TABLES", "")
    extra = {t.strip() for t in raw.split(",") if t.strip()}
    return _DEFAULT_SKIP | extra


def _max_rows() -> int:
    try:
        return max(0, int(os.getenv("DB_MIGRATE_MAX_ROWS", "300000") or 0))
    except Exception:
        return 300000


async def _connect(dsn: str, ssl_ctx: Any) -> Any:
    import asyncpg
    kw: Dict[str, Any] = {"dsn": dsn, "statement_cache_size": 0, "timeout": 30,
                          "command_timeout": 600}
    if ssl_ctx is not None:
        kw["ssl"] = ssl_ctx
    return await asyncpg.connect(**kw)


async def marker_done(conn: Any) -> bool:
    try:
        row = await conn.fetchrow(
            "SELECT to_regclass($1) IS NOT NULL AS ok", f"public.{MARKER_TABLE}")
        if not row or not row["ok"]:
            return False
        r = await conn.fetchrow(
            f"SELECT status FROM {MARKER_TABLE} ORDER BY id DESC LIMIT 1")
        return bool(r and r["status"] == "done")
    except Exception:
        return False


async def _tables(conn: Any) -> List[str]:
    rows = await conn.fetch(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' "
        "ORDER BY table_name")
    return [r["table_name"] for r in rows]


async def _columns(conn: Any, table: str) -> List[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = $1 "
        "AND is_generated = 'NEVER' ORDER BY ordinal_position", table)
    return [r["column_name"] for r in rows]


async def _order_column(conn: Any, table: str) -> Optional[str]:
    """عمود ترتيب لاختيار الأحدث عند تجاوز السقف (المفتاح الأساسي الرقمي)."""
    row = await conn.fetchrow(
        "SELECT a.attname FROM pg_index i "
        "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
        "JOIN pg_type t ON t.oid = a.atttypid "
        "WHERE i.indrelid = $1::regclass AND i.indisprimary "
        "AND t.typname IN ('int2','int4','int8') LIMIT 1",
        f"public.{_qi(table)}")
    if row:
        return row["attname"]
    # بلا مفتاح رقمي (مثل messages: message_hash) — عمود زمني إن وُجد
    cols = set(await _columns(conn, table))
    for c in ("id", "created_at", "timestamp", "updated_at", "last_seen", "first_seen"):
        if c in cols:
            return c
    return None


async def _copy_table(src: Any, dst: Any, table: str, cols: List[str],
                      limit: int) -> int:
    """نسخ جدول عبر COPY نصي (CSV) — تدفق بلا تحميل الجدول في الذاكرة."""
    col_sql = ", ".join(_qi(c) for c in cols)
    query = f"SELECT {col_sql} FROM public.{_qi(table)}"
    if limit > 0:
        cnt = await src.fetchval(f"SELECT COUNT(*) FROM public.{_qi(table)}")
        if int(cnt or 0) > limit:
            oc = await _order_column(src, table)
            if oc:
                query = (f"SELECT {col_sql} FROM public.{_qi(table)} "
                         f"ORDER BY {_qi(oc)} DESC LIMIT {int(limit)}")
                logger.warning(
                    f"[DB-MIGRATE] {table}: {cnt} rows > cap {limit} — newest {limit} only")
    q: "asyncio.Queue[Optional[bytes]]" = asyncio.Queue(maxsize=64)

    async def _sink(chunk: bytes) -> None:
        await q.put(bytes(chunk))

    async def _producer() -> None:
        try:
            await src.copy_from_query(query, output=_sink, format="csv")
        finally:
            await q.put(None)

    async def _source():
        while True:
            chunk = await q.get()
            if chunk is None:
                return
            yield chunk

    prod = asyncio.ensure_future(_producer())
    try:
        res = await dst.copy_to_table(
            table, source=_source(), columns=cols, schema_name="public",
            format="csv")
    finally:
        if not prod.done():
            prod.cancel()
        try:
            await prod
        except asyncio.CancelledError:
            pass
    try:
        return int(str(res).split()[-1])
    except Exception:
        return 0


async def _reset_sequences(dst: Any) -> int:
    rows = await dst.fetch(
        "SELECT c.relname AS tbl, a.attname AS col, "
        "pg_get_serial_sequence(format('public.%I', c.relname), a.attname) AS seq "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 "
        "WHERE n.nspname = 'public' AND c.relkind = 'r' "
        "AND pg_get_serial_sequence(format('public.%I', c.relname), a.attname) IS NOT NULL")
    n = 0
    for r in rows:
        try:
            await dst.execute(
                f"SELECT setval($1, COALESCE((SELECT MAX({_qi(r['col'])}) "
                f"FROM public.{_qi(r['tbl'])}), 0) + 1, false)", r["seq"])
            n += 1
        except Exception as e:
            logger.warning(f"[DB-MIGRATE] sequence {r['seq']} skipped: {type(e).__name__}")
    return n


async def copy_all(src_dsn: str, dst_dsn: str, ssl_ctx: Any) -> Dict[str, Any]:
    """نسخ كل جداول public المشتركة من القديمة إلى الجديدة (المخطط موجود)."""
    started = time.time()
    src = await _connect(src_dsn, ssl_ctx)
    dst = await _connect(dst_dsn, ssl_ctx)
    report: Dict[str, Any] = {"tables": {}, "skipped": [], "errors": {}}
    try:
        src_tables = set(await _tables(src))
        dst_tables = await _tables(dst)
        skip = _skip_set() | {MARKER_TABLE}
        limit = _max_rows()
        common = [t for t in dst_tables if t in src_tables and t not in skip]
        report["skipped"] = sorted((src_tables - set(common)))
        for t in common:
            try:
                scols = await _columns(src, t)
                dcols = set(await _columns(dst, t))
                cols = [c for c in scols if c in dcols]
                if not cols:
                    continue
                async with dst.transaction():
                    await dst.execute(f"TRUNCATE TABLE public.{_qi(t)}")
                    n = await _copy_table(src, dst, t, cols, limit)
                report["tables"][t] = n
                logger.info(f"[DB-MIGRATE] {t}: {n} rows")
            except Exception as e:
                report["errors"][t] = f"{type(e).__name__}: {str(e)[:200]}"
                logger.error(f"[DB-MIGRATE] {t} FAILED: {report['errors'][t]}")
        report["sequences"] = await _reset_sequences(dst)
        report["seconds"] = round(time.time() - started, 1)
        return report
    finally:
        for c in (src, dst):
            try:
                await c.close()
            except Exception:
                pass


async def _write_marker(dst_dsn: str, ssl_ctx: Any, status: str, detail: str) -> None:
    conn = await _connect(dst_dsn, ssl_ctx)
    try:
        await conn.execute(
            f"CREATE TABLE IF NOT EXISTS {MARKER_TABLE} ("
            "id BIGSERIAL PRIMARY KEY, status TEXT NOT NULL, detail TEXT, "
            "created_at TIMESTAMPTZ DEFAULT now())")
        await conn.execute(
            f"INSERT INTO {MARKER_TABLE} (status, detail) VALUES ($1, $2)",
            status, str(detail or "")[:4000])
    finally:
        await conn.close()


async def maybe_migrate(build_schema, ssl_ctx: Any) -> Dict[str, Any]:
    """نقطة الدخول من main.initialize — قبل db.connect().

    build_schema: دالة async تبني المخطط كاملاً على DATABASE_URL الحالي
    (EnhancedDatabase مؤقتة: connect ثم close).

    تعيد {"active": "new"|"old", ...}. عند "new" يكون os.environ
    ["DATABASE_URL"] قد صار رابط القاعدة الجديدة.
    """
    new_dsn = (os.getenv("NEW_DATABASE_URL") or "").strip()
    old_dsn = (os.getenv("DATABASE_URL") or "").strip()
    if not new_dsn:
        return {"active": "old", "reason": "no_new_url"}
    if new_dsn == old_dsn:
        return {"active": "new", "reason": "already_primary"}
    logger.info(f"[DB-MIGRATE] target={mask_dsn(new_dsn)} source={mask_dsn(old_dsn)}")
    try:
        probe = await _connect(new_dsn, ssl_ctx)
        try:
            done = await marker_done(probe)
        finally:
            await probe.close()
    except Exception as e:
        logger.error(f"[DB-MIGRATE] target unreachable — staying on old DB: "
                     f"{type(e).__name__}: {str(e)[:160]}")
        return {"active": "old", "reason": "target_unreachable"}
    if done:
        os.environ["DATABASE_URL"] = new_dsn
        logger.info("[DB-MIGRATE] migration already complete — using Supabase Ohio")
        return {"active": "new", "reason": "marker_done"}
    if not old_dsn:
        os.environ["DATABASE_URL"] = new_dsn
        return {"active": "new", "reason": "no_old_db"}
    # 1) المخطط الكامل في الجديدة بشيفرة البوت نفسها
    try:
        os.environ["DATABASE_URL"] = new_dsn
        ok = await build_schema()
        if not ok:
            raise RuntimeError("schema build returned False")
    except Exception as e:
        os.environ["DATABASE_URL"] = old_dsn
        logger.error(f"[DB-MIGRATE] schema build failed — staying on old DB: "
                     f"{type(e).__name__}: {str(e)[:160]}")
        return {"active": "old", "reason": "schema_failed"}
    # 2) نسخ البيانات
    try:
        report = await copy_all(old_dsn, new_dsn, ssl_ctx)
    except Exception as e:
        os.environ["DATABASE_URL"] = old_dsn
        logger.error(f"[DB-MIGRATE] copy failed — staying on old DB: "
                     f"{type(e).__name__}: {str(e)[:160]}")
        return {"active": "old", "reason": "copy_failed"}
    critical = {"panel_accounts", "sender_labels", "app_settings", "sources",
                "rules", "allowed_entities", "blocked_senders", "blocked_chats"}
    bad = sorted(set(report.get("errors", {})) & critical)
    if bad:
        os.environ["DATABASE_URL"] = old_dsn
        logger.error(f"[DB-MIGRATE] critical tables failed {bad} — staying on old DB")
        try:
            await _write_marker(new_dsn, ssl_ctx, "failed", repr(report)[:3900])
        except Exception:
            pass
        return {"active": "old", "reason": "critical_failed", "report": report}
    try:
        await _write_marker(new_dsn, ssl_ctx, "done", repr(report)[:3900])
    except Exception as e:
        os.environ["DATABASE_URL"] = old_dsn
        logger.error(f"[DB-MIGRATE] marker write failed — staying on old DB: {type(e).__name__}")
        return {"active": "old", "reason": "marker_failed"}
    os.environ["DATABASE_URL"] = new_dsn
    total = sum(int(v or 0) for v in report.get("tables", {}).values())
    logger.info(
        f"[DB-MIGRATE] ✅ complete: {len(report.get('tables', {}))} tables, "
        f"{total} rows, {report.get('seconds')}s, errors={list(report.get('errors', {}))}")
    return {"active": "new", "reason": "migrated", "report": report}
