#!/usr/bin/env python3
"""
tests/test_v19_0_security.py — v19.0.0: إصلاحات الأمن من تقرير التدقيق الشامل.

العقود المختبرة:
  R1  /health/full: النسخة العامة بلا أرقام هواتف كاملة ولا معرّفات محادثات/
      مرسلين؛ الكاملة تتطلب HEALTH_FULL_TOKEN في ترويسة (زمن-ثابت)، ولا قبول
      للتوكن في الرابط.
  حرج كلمة مرور اللوحة: لا قيمة افتراضية؛ القيمة المسرّبة المعروفة والقصيرة
      تُرفض (فتُعطَّل استعادة المالك من env بدل أن تصبح بوابة استيلاء).
  R4  addadmin/removeadmin/restart/backup للمالك ومشرفي البيئة حصراً — عضو
      القناة المصرح للأوامر العادية يُرفض هنا.
  R5  أوامر main.py القديمة المغيِّرة للحالة (block/unblock/purge/unspam)
      تتطلب هوية مشرف بيئة.
  R10 هوية المبلِّغ في /report لكل مهمة (ContextVar) — لا تتبادل بين المهام.
  R11 /start@bot و/start <param> يطابقان معالج البدء.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot_commands as bc  # noqa: E402
import main as main_mod  # noqa: E402
from tests.test_bot_commands_v18_5 import FakeDB, make_ctx  # noqa: E402

OWNER = 8131176720


# ═══════════════════════════════════════════════════════════════════
# R1 — /health/full
# ═══════════════════════════════════════════════════════════════════

def _payload():
    return {
        "status": "ok",
        "monitor_detail": [
            {"name": "Account 1", "row_id": 3, "phone": "+966500001234",
             "last_event_chat_id": -100555, "last_event_sender_id": 777,
             "connected": True, "needs_relogin": False},
            {"name": "Account 2", "row_id": None, "phone": None,
             "connected": False, "needs_relogin": True},
        ],
        "activity": {"last_real_chat_id": -100999, "real_events": 5},
    }


class TestHealthRedaction:
    def test_redacted_hides_phone_and_ids(self):
        out = main_mod._redact_health_payload(_payload())
        md = out["monitor_detail"]
        assert md[0]["phone"] == "••••1234"
        assert md[1]["phone"] is None
        for row in md:
            assert "last_event_chat_id" not in row
            assert "last_event_sender_id" not in row
        assert "last_real_chat_id" not in out["activity"]
        assert out["activity"]["real_events"] == 5
        assert out["redacted"] is True
        # لا رقم من 8 خانات فأكثر في أي مكان
        assert not re.search(r"\d{8,}", repr(out))

    def test_redaction_does_not_mutate_snapshot(self):
        p = _payload()
        main_mod._redact_health_payload(p)
        assert p["monitor_detail"][0]["phone"] == "+966500001234"
        assert p["activity"]["last_real_chat_id"] == -100999

    def test_reconcile_fields_survive(self):
        out = main_mod._redact_health_payload(_payload())
        row = out["monitor_detail"][0]
        for k in ("name", "row_id", "connected", "needs_relogin"):
            assert k in row

    @pytest.mark.parametrize("headers,ok", [
        ({"Authorization": "Bearer s3cret-token"}, True),
        ({"authorization": "bearer s3cret-token"}, False),  # dict عادي حساس للحالة
        ({"X-Health-Token": "s3cret-token"}, True),
        ({"Authorization": "Bearer wrong"}, False),
        ({"Authorization": "s3cret-token"}, False),  # بلا Bearer
        ({}, False),
    ])
    def test_token_check(self, headers, ok):
        assert main_mod._health_token_ok(headers, "s3cret-token") is ok

    def test_no_token_configured_means_never_full(self):
        assert main_mod._health_token_ok({"Authorization": "Bearer x"}, "") is False

    def test_mask_phone_edge_cases(self):
        assert main_mod._mask_phone("") is None
        assert main_mod._mask_phone(None) is None
        assert main_mod._mask_phone("123") == "••••"
        assert main_mod._mask_phone("+1 (555) 000-9876") == "••••9876"


# ═══════════════════════════════════════════════════════════════════
# حرج — كلمة مرور اللوحة
# ═══════════════════════════════════════════════════════════════════

class TestDashboardPassword:
    def test_unset_means_empty(self, monkeypatch):
        import config
        monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
        assert config._dashboard_env_password() == ""

    def test_leaked_default_rejected(self, monkeypatch):
        import config
        leaked = "bashar" + "123r"  # القيمة المنشورة سابقاً في git
        monkeypatch.setenv("DASHBOARD_PASSWORD", leaked)
        assert config._is_leaked_dashboard_password(leaked)
        assert config._dashboard_env_password() == ""

    def test_short_rejected(self, monkeypatch):
        import config
        monkeypatch.setenv("DASHBOARD_PASSWORD", "abc123")
        assert config._dashboard_env_password() == ""

    def test_strong_accepted(self, monkeypatch):
        import config
        monkeypatch.setenv("DASHBOARD_PASSWORD", "Str0ng-and-l0ng!")
        assert config._dashboard_env_password() == "Str0ng-and-l0ng!"

    def test_no_plaintext_default_in_source(self):
        src = (Path(__file__).resolve().parent.parent / "config.py").read_text("utf-8")
        assert ("bashar" + "123r") not in src

    def test_smoke_script_has_no_credentials(self):
        src = (Path(__file__).resolve().parent.parent / "scripts" /
               "br7_panel_smoke.sh").read_text("utf-8")
        assert ("bashar" + "123r") not in src
        assert "/home/z/" not in src


# ═══════════════════════════════════════════════════════════════════
# R4 — أوامر المستوى الأعلى
# ═══════════════════════════════════════════════════════════════════

class FakeMemberClient:
    def __init__(self, members):
        self.members = set(members)

    async def get_permissions(self, dest, sid):
        return SimpleNamespace(has_left=(sid not in self.members), is_banned=False)


class TestOwnerTier:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("cmd", ["addadmin 999", "removeadmin 999",
                                      "restart", "backup"])
    async def test_channel_member_denied(self, cmd):
        db = FakeDB()
        ctx = make_ctx(db, alert_ui=FakeMemberClient({555}))
        ctx.auth.invalidate_membership()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817,
                "ADMIN_USER_IDS": (OWNER,)})())
            # عضو القناة مصرح للأوامر العادية…
            ok, _ = await ctx.auth.authorize_with_reason(555, db, ctx.alert_ui)
            assert ok is True
            # …لكن ليس لأوامر المستوى الأعلى
            handled, reply = await bc.handle_bot_command(ctx, 555, f"/{cmd}")
        assert handled is True and "🔒" in reply
        assert bc._EXTRA_ADMINS_KEY not in db.settings
        assert any(a["action"] == "cmd_denied" for a in db.audit)
        ctx.auth.invalidate_membership()

    @pytest.mark.asyncio
    async def test_owner_can_addadmin(self):
        db = FakeDB()
        ctx = make_ctx(db)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {"ADMIN_USER_IDS": (OWNER,)})())
            handled, reply = await bc.handle_bot_command(ctx, OWNER, "/addadmin 999")
        assert handled is True and "✅" in reply
        assert "999" in db.settings[bc._EXTRA_ADMINS_KEY]

    @pytest.mark.asyncio
    async def test_dynamic_admin_cannot_escalate(self):
        db = FakeDB()
        db.settings[bc._EXTRA_ADMINS_KEY] = "[777]"
        ctx = make_ctx(db)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {"ADMIN_USER_IDS": (OWNER,)})())
            handled, reply = await bc.handle_bot_command(ctx, 777, "/addadmin 888")
        assert "🔒" in reply
        assert "888" not in db.settings[bc._EXTRA_ADMINS_KEY]


# ═══════════════════════════════════════════════════════════════════
# R5 — أوامر main.py القديمة
# ═══════════════════════════════════════════════════════════════════

class TestLegacyAdminCommands:
    def test_is_env_admin(self, monkeypatch):
        monkeypatch.setattr(main_mod, "CFG", SimpleNamespace(ADMIN_USER_IDS=(OWNER, 42)))
        assert main_mod._is_env_admin(OWNER)
        assert main_mod._is_env_admin("42")
        assert not main_mod._is_env_admin(43)
        assert not main_mod._is_env_admin(None)
        assert not main_mod._is_env_admin(-100123)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", ["/purge", "/block 123", "/unblock 123", "/unspam 5"])
    async def test_stranger_cannot_mutate(self, monkeypatch, text):
        monkeypatch.setattr(main_mod, "CFG", SimpleNamespace(ADMIN_USER_IDS=(OWNER,)))
        calls = []

        class DB:
            async def purge_queue(self):
                calls.append("purge"); return 9

            async def block_sender(self, *a, **k):
                calls.append("block")

            async def unblock_sender(self, *a, **k):
                calls.append("unblock")

        replies = []

        class Ev:
            sender_id = 12345
            message = SimpleNamespace(text=text)

            async def reply(self, t, **k):
                replies.append(t)

        bot = main_mod.EnhancedTelegramBot.__new__(main_mod.EnhancedTelegramBot)
        bot.db = DB()
        await bot._handle_admin_command(Ev())
        assert calls == []
        assert replies and "🔒" in replies[0]

    @pytest.mark.asyncio
    async def test_owner_can_purge(self, monkeypatch):
        monkeypatch.setattr(main_mod, "CFG", SimpleNamespace(ADMIN_USER_IDS=(OWNER,)))

        class DB:
            async def purge_queue(self):
                return 9

        replies = []

        class Ev:
            sender_id = OWNER
            message = SimpleNamespace(text="/purge")

            async def reply(self, t, **k):
                replies.append(t)

        bot = main_mod.EnhancedTelegramBot.__new__(main_mod.EnhancedTelegramBot)
        bot.db = DB()
        await bot._handle_admin_command(Ev())
        assert replies and "9" in replies[0]


# ═══════════════════════════════════════════════════════════════════
# R10 — هوية المبلِّغ لكل مهمة
# ═══════════════════════════════════════════════════════════════════

class TestReporterIsolation:
    @pytest.mark.asyncio
    async def test_concurrent_reports_keep_own_sender(self):
        db = FakeDB()

        class SlowBot:
            def __init__(self):
                self.bodies = []

            async def send_plain(self, body, chat_id=None, silent=False):
                await asyncio.sleep(0.01)  # يُجبر تداخل المهمتين
                self.bodies.append(body)
                return True, "ok"

        ab = SlowBot()
        ctx = make_ctx(db, alert_bot=ab)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817})())
            await asyncio.gather(
                bc.handle_bot_command(ctx, 111, "/report مشكلة أ"),
                bc.handle_bot_command(ctx, 222, "/report مشكلة ب"),
            )
        bodies = ab.bodies
        a = next(b for b in bodies if "مشكلة أ" in b)
        b = next(b for b in bodies if "مشكلة ب" in b)
        assert "111" in a and "222" not in a
        assert "222" in b and "111" not in b


# ═══════════════════════════════════════════════════════════════════
# R11 — /start بكل أشكاله
# ═══════════════════════════════════════════════════════════════════

class TestStartPattern:
    @pytest.mark.parametrize("text,ok", [
        ("/start", True), ("/start abc", True), ("/start@alzariqi711r_bot", True),
        ("/start@bot payload_1", True), ("/startx", False), ("/starts", False),
        ("/help", False),
    ])
    def test_pattern(self, text, ok):
        import alert_ui
        assert bool(re.match(alert_ui.START_PATTERN, text)) is ok


# ═══════════════════════════════════════════════════════════════════
# R17/R18 — الرفض المبكر قبل الطابور
# ═══════════════════════════════════════════════════════════════════

import fast_gate as fg_mod  # noqa: E402
import monitors as mon  # noqa: E402


class _Gate:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    def evaluate(self, text):
        self.calls += 1
        return self.verdict, {}


class _DB:
    def __init__(self, senders=(), chats=(), allow_rules=False):
        self.senders, self.chats, self.allow_rules = set(senders), set(chats), allow_rules

    async def is_sender_allowed(self, sid):
        return sid in self.senders

    async def is_chat_allowed(self, cid):
        return cid in self.chats

    async def has_enabled_allow_rules(self):
        return self.allow_rules


def _mon(db):
    m = mon.EnhancedAccountMonitor.__new__(mon.EnhancedAccountMonitor)
    m.db = db
    m.account = {"name": "t"}
    return m


def _ev(**kw):
    d = {"text": "اعلان بيع سيارة", "has_media": False, "sender_id": 5, "chat_id": -100, "message_id": 1}
    d.update(kw)
    return d


class TestEarlyReject:
    @pytest.fixture(autouse=True)
    def _cfg(self, monkeypatch):
        monkeypatch.setattr(mon, "CFG", SimpleNamespace(
            EARLY_FAST_REJECT_ENABLED=True, ALLOWLIST_ENABLED=True,
            RULE_ENGINE_ENABLED=True, ANTISPAM_ENABLED=False))

    @pytest.mark.asyncio
    async def test_rejects_when_gate_rejects(self, monkeypatch):
        monkeypatch.setattr(fg_mod, "_fast_gate", _Gate("reject"))
        assert await _mon(_DB())._early_fast_reject(_ev()) is True

    @pytest.mark.asyncio
    async def test_keeps_when_gate_analyzes(self, monkeypatch):
        monkeypatch.setattr(fg_mod, "_fast_gate", _Gate("analyze"))
        assert await _mon(_DB())._early_fast_reject(_ev()) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("db", [
        _DB(senders={5}), _DB(chats={-100}), _DB(allow_rules=True)])
    async def test_allow_paths_bypass(self, monkeypatch, db):
        gate = _Gate("reject")
        monkeypatch.setattr(fg_mod, "_fast_gate", gate)
        assert await _mon(db)._early_fast_reject(_ev()) is False
        assert gate.calls == 0  # لا مسح أصلاً

    @pytest.mark.asyncio
    @pytest.mark.parametrize("ev", [_ev(has_media=True), _ev(text=""), _ev(text=None)])
    async def test_media_or_empty_never_early(self, monkeypatch, ev):
        monkeypatch.setattr(fg_mod, "_fast_gate", _Gate("reject"))
        assert await _mon(_DB())._early_fast_reject(ev) is False

    @pytest.mark.asyncio
    async def test_no_gate_or_flag_off(self, monkeypatch):
        monkeypatch.setattr(fg_mod, "_fast_gate", None)
        assert await _mon(_DB())._early_fast_reject(_ev()) is False
        monkeypatch.setattr(fg_mod, "_fast_gate", _Gate("reject"))
        monkeypatch.setattr(mon, "CFG", SimpleNamespace(EARLY_FAST_REJECT_ENABLED=False))
        assert await _mon(_DB())._early_fast_reject(_ev()) is False

    @pytest.mark.asyncio
    async def test_db_without_rule_checker_is_safe(self, monkeypatch):
        class OldDB(_DB):
            has_enabled_allow_rules = None
        monkeypatch.setattr(fg_mod, "_fast_gate", _Gate("reject"))
        assert await _mon(OldDB())._early_fast_reject(_ev()) is False

    @pytest.mark.asyncio
    async def test_has_enabled_allow_rules_sqlite(self, tmp_path):
        from database import EnhancedDatabase
        import inspect
        db = EnhancedDatabase.__new__(EnhancedDatabase)
        db._rules_cache = None

        async def lr(limit=200):
            return [{"enabled": 1, "action": "tag"}, {"enabled": 0, "action": "allow"}]
        db.list_rules = lr
        assert await db.has_enabled_allow_rules() is False
        db._rules_cache = None

        async def lr2(limit=200):
            return [{"enabled": 1, "action": "ALLOW"}]
        db.list_rules = lr2
        assert await db.has_enabled_allow_rules() is True


# ═══════════════════════════════════════════════════════════════════
# R19 — السبب الجذري: أعمدة معرفات int4 على PostgreSQL
# ═══════════════════════════════════════════════════════════════════

class TestBigintV190:
    def _db(self, types):
        from database import EnhancedDatabase
        db = EnhancedDatabase.__new__(EnhancedDatabase)
        db.db_type = "postgresql"
        db.executed = []

        async def fa(sql, params=()):
            return [{"table_name": t, "column_name": c, "data_type": d}
                    for (t, c), d in types.items()]

        async def ex(sql, params=()):
            db.executed.append(sql)

        async def cm():
            return None
        db._fetchall, db._execute, db._commit = fa, ex, cm
        return db

    @pytest.mark.asyncio
    async def test_widens_only_int4_existing(self):
        db = self._db({
            ("supervisor_tasks", "admin_chat_id"): "integer",
            ("supervisor_tasks", "claimed_by_id"): "integer",
            ("supervisor_tasks", "chat_id"): "bigint",
        })
        await db._migrate_bigint_ids_v190()
        assert db.executed == [
            "ALTER TABLE supervisor_tasks ALTER COLUMN claimed_by_id TYPE BIGINT",
            "ALTER TABLE supervisor_tasks ALTER COLUMN admin_chat_id TYPE BIGINT",
        ]

    @pytest.mark.asyncio
    async def test_sqlite_noop(self):
        db = self._db({("supervisor_tasks", "admin_chat_id"): "integer"})
        db.db_type = "sqlite"
        await db._migrate_bigint_ids_v190()
        assert db.executed == []

    @pytest.mark.asyncio
    async def test_supervisor_ddl_has_no_int4_ids_on_pg(self):
        from database import EnhancedDatabase
        db = EnhancedDatabase.__new__(EnhancedDatabase)
        db.db_type = "postgresql"
        captured = []

        async def ex(sql, params=()):
            captured.append(sql)

        async def cm():
            return None
        db._execute, db._commit = ex, cm
        await db._migrate_supervisor_tasks_v183()
        ddl = "\n".join(captured)
        for col in ("chat_id", "sender_id", "claimed_by_id", "admin_chat_id", "actor_id"):
            m = re.search(rf"\b{col}\s+(\w+)", ddl)
            assert m and m.group(1) == "BIGINT", (col, m and m.group(1))

    def test_supervisors_channel_id_exceeds_int4(self):
        # توثيق سبب العطل: هذه القيم لا تدخل int4 (±2147483647)
        assert abs(-1005786934817) > 2**31 - 1
        assert 8131176720 > 2**31 - 1

    def test_warn_limited(self, caplog):
        from database import EnhancedDatabase
        db = EnhancedDatabase.__new__(EnhancedDatabase)
        for _ in range(5):
            db._warn_limited("k", "boom")
        assert db._warn_state["k"][1] == 4  # تحذير واحد ثم عدّ صامت
