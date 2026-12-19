"""
tests/test_v19_3_db_migrate.py — v19.3.0: نقل القاعدة إلى Supabase أوهايو.

اختبارات وحدة بلا شبكة + اختبار تكامل كامل على PostgreSQL محلي حين يتوفر
BR7_TEST_PG_OLD/BR7_TEST_PG_NEW (يُتخطى غير ذلك).
"""
from __future__ import annotations

import os

import pytest

import db_migrate


def test_mask_dsn_hides_secrets():
    m = db_migrate.mask_dsn(
        "postgresql://postgres.ref:SuperSecret@aws-0-us-east-2.pooler.supabase.com:5432/postgres")
    assert "SuperSecret" not in m and "postgres.ref" not in m
    assert m.endswith("pooler.supabase.com")
    assert db_migrate.mask_dsn(None) == "?"


def test_skip_defaults(monkeypatch):
    monkeypatch.setenv("DB_MIGRATE_SKIP_TABLES", "a, b")
    s = db_migrate._skip_set()
    assert {"processing_queue", "a", "b"} <= s


async def test_no_new_url_is_noop(monkeypatch):
    monkeypatch.delenv("NEW_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@h/db")

    async def _never():
        raise AssertionError("must not build")
    r = await db_migrate.maybe_migrate(_never, None)
    assert r == {"active": "old", "reason": "no_new_url"}
    assert os.environ["DATABASE_URL"] == "postgresql://x@h/db"


async def test_unreachable_target_stays_old(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@127.0.0.1:1/old")
    monkeypatch.setenv("NEW_DATABASE_URL", "postgresql://x@127.0.0.1:1/new")

    async def _never():
        raise AssertionError("must not build")
    r = await db_migrate.maybe_migrate(_never, None)
    assert r["active"] == "old" and r["reason"] == "target_unreachable"
    assert os.environ["DATABASE_URL"] == "postgresql://x@127.0.0.1:1/old"


async def test_schema_failure_restores_old(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@h/old")
    monkeypatch.setenv("NEW_DATABASE_URL", "postgresql://x@h/new")

    class _Conn:
        async def close(self):
            pass

    async def _fake_connect(dsn, ssl):
        return _Conn()

    async def _not_done(conn):
        return False

    monkeypatch.setattr(db_migrate, "_connect", _fake_connect)
    monkeypatch.setattr(db_migrate, "marker_done", _not_done)

    async def _fail():
        return False
    r = await db_migrate.maybe_migrate(_fail, None)
    assert r["active"] == "old" and r["reason"] == "schema_failed"
    assert os.environ["DATABASE_URL"] == "postgresql://x@h/old"


async def test_marker_done_switches(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@h/old")
    monkeypatch.setenv("NEW_DATABASE_URL", "postgresql://x@h/new")

    class _Conn:
        async def close(self):
            pass

    async def _fake_connect(dsn, ssl):
        return _Conn()

    async def _done(conn):
        return True

    monkeypatch.setattr(db_migrate, "_connect", _fake_connect)
    monkeypatch.setattr(db_migrate, "marker_done", _done)
    r = await db_migrate.maybe_migrate(None, None)
    assert r == {"active": "new", "reason": "marker_done"}
    assert os.environ["DATABASE_URL"] == "postgresql://x@h/new"


@pytest.mark.skipif(not (os.getenv("BR7_TEST_PG_OLD") and os.getenv("BR7_TEST_PG_NEW")),
                    reason="local PostgreSQL not configured")
async def test_copy_all_roundtrip():
    import asyncpg
    old, new = os.environ["BR7_TEST_PG_OLD"], os.environ["BR7_TEST_PG_NEW"]
    for dsn in (old, new):
        c = await asyncpg.connect(dsn)
        await c.execute("DROP TABLE IF EXISTS t_copy")
        await c.execute("CREATE TABLE t_copy (id BIGSERIAL PRIMARY KEY, v TEXT, n INT)")
        await c.close()
    c = await asyncpg.connect(old)
    await c.executemany("INSERT INTO t_copy (v, n) VALUES ($1, $2)",
                        [(f"ق,\"{i}\"\n", i) for i in range(500)])
    await c.close()
    rep = await db_migrate.copy_all(old, new, None)
    assert rep["tables"]["t_copy"] == 500 and not rep["errors"]
    c = await asyncpg.connect(new)
    assert await c.fetchval("SELECT v FROM t_copy WHERE n = 7") == 'ق,"7"\n'
    nid = await c.fetchval("INSERT INTO t_copy (v, n) VALUES ('z', 1) RETURNING id")
    assert nid == 501  # التسلسل ضُبط
    await c.close()
