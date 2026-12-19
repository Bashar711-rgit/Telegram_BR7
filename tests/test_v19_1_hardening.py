#!/usr/bin/env python3
"""
tests/test_v19_1_hardening.py — v19.1.0: الدفعة الثانية من تقرير التدقيق.

العقود المختبرة:
  R8  تشفير أسرار اللوحة (dashboard/crypto.py — Fernet): ذهاب-إياب، رفض
      الفارغ، توكن تالف/مفتاح خاطئ يرفع PanelCryptoError بلا كشف السر،
      وإخفاء الهاتف/آخر 4.
  R8  TOTP (dashboard/auth/totp.py): رمز اللحظة صالح، الخاطئ مرفوض، نافذة
      الانحراف، ورموز الاسترداد تُستهلك مرة واحدة وتُخزّن sha256 حصراً.
  R12 منشور باسم قناة المشرفين نفسها (قناة بث/مشرف مجهول) يُقبل للأوامر
      العادية ولا يُقبل لأوامر المستوى الأعلى.
  R14 معرّف المالك من مصدر واحد (config.OWNER_USER_ID) مع تجاوز env رقمي.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot_commands as bc  # noqa: E402
from tests.test_bot_commands_v18_5 import FakeDB, make_ctx  # noqa: E402


# ═══════════════════════════════════════════════════════════════════
# R8 — تشفير Fernet لأسرار اللوحة
# ═══════════════════════════════════════════════════════════════════

@pytest.fixture
def fresh_fernet(monkeypatch):
    from cryptography.fernet import Fernet
    import config
    monkeypatch.setattr(config.SecretManager, "_fernet", Fernet(Fernet.generate_key()))
    return config.SecretManager


class TestPanelCrypto:
    def test_roundtrip(self, fresh_fernet):
        from dashboard import crypto
        secret = "1BQANOTEuMTA4LjU2LjEz-session-string"
        token = crypto.encrypt_secret(secret)
        assert token and secret not in token
        assert crypto.decrypt_secret(token) == secret

    def test_tokens_are_randomized(self, fresh_fernet):
        from dashboard import crypto
        assert crypto.encrypt_secret("same") != crypto.encrypt_secret("same")

    @pytest.mark.parametrize("fn", ["encrypt_secret", "decrypt_secret"])
    def test_empty_rejected(self, fresh_fernet, fn):
        from dashboard import crypto
        with pytest.raises(crypto.PanelCryptoError):
            getattr(crypto, fn)("")

    def test_tampered_token_fails_closed(self, fresh_fernet):
        from dashboard import crypto
        token = crypto.encrypt_secret("api-hash-value")
        bad = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
        with pytest.raises(crypto.PanelCryptoError) as ei:
            crypto.decrypt_secret(bad)
        assert "api-hash-value" not in str(ei.value)

    def test_wrong_key_fails_closed(self, fresh_fernet, monkeypatch):
        from cryptography.fernet import Fernet
        from dashboard import crypto
        import config
        token = crypto.encrypt_secret("secret-1")
        monkeypatch.setattr(config.SecretManager, "_fernet", Fernet(Fernet.generate_key()))
        with pytest.raises(crypto.PanelCryptoError):
            crypto.decrypt_secret(token)

    def test_masking_helpers(self):
        from dashboard import crypto
        assert crypto.mask_phone("+966 50 000 1234") == "+" + "*" * 9 + "234"
        assert crypto.mask_phone("12") == "+**"
        assert crypto.safe_last4("abcdef") == "cdef"
        assert crypto.safe_last4("ab") == "**"
        assert crypto.safe_last4(None) == ""


# ═══════════════════════════════════════════════════════════════════
# R8 — TOTP ورموز الاسترداد
# ═══════════════════════════════════════════════════════════════════

totp = pytest.importorskip("dashboard.auth.totp")
pyotp = pytest.importorskip("pyotp")


class TestTotp:
    def test_lib_available(self):
        assert totp.LIB_AVAILABLE is True

    def test_current_code_valid_wrong_rejected(self):
        s = totp.generate_secret()
        assert len(s) >= 16
        now = pyotp.TOTP(s).now()
        assert totp.verify(s, now) is True
        assert totp.verify(s, f"{now[:3]} {now[3:]}") is True  # المسافات تُنظَّف
        wrong = f"{(int(now) + 1) % 1_000_000:06d}"
        assert totp.verify(s, wrong) is False

    def test_window(self):
        s = totp.generate_secret()
        prev = pyotp.TOTP(s).at(time.time() - 30)
        assert totp.verify(s, prev, window=1) is True
        old = pyotp.TOTP(s).at(time.time() - 300)
        assert totp.verify(s, old, window=1) is False

    @pytest.mark.parametrize("secret,code", [("", "123456"), ("JBSWY3DPEHPK3PXP", ""), ("not base32!!", "123456")])
    def test_bad_inputs_fail_closed(self, secret, code):
        assert totp.verify(secret, code) is False

    def test_provisioning_uri(self):
        s = totp.generate_secret()
        uri = totp.provisioning_uri(s, "owner")
        assert uri.startswith("otpauth://totp/") and "BR7" in uri and s in uri
        assert totp.provisioning_uri("", "owner") == ""

    def test_recovery_codes_single_use_and_hashed(self):
        codes = totp.generate_recovery_codes()
        assert len(codes) == totp.RECOVERY_COUNT and len(set(codes)) == len(codes)
        stored = totp.hash_recovery_codes(codes)
        for c in codes:
            assert c not in stored and c.replace("-", "") not in stored
        ok, new_json, left = totp.consume_recovery_code(stored, codes[2].upper())
        assert ok and left == len(codes) - 1
        ok2, same, left2 = totp.consume_recovery_code(new_json, codes[2])
        assert ok2 is False and same is None and left2 == left

    @pytest.mark.parametrize("stored", ["", "not json", json.dumps({"a": 1})])
    def test_recovery_bad_storage(self, stored):
        ok, new_json, _ = totp.consume_recovery_code(stored, "abcd-ef01")
        assert ok is False and new_json is None


# ═══════════════════════════════════════════════════════════════════
# R12 — منشورات قناة المشرفين باسم القناة
# ═══════════════════════════════════════════════════════════════════

CHANNEL = -1005786934817


class TestChannelPost:
    @pytest.mark.asyncio
    async def test_channel_identity_allowed_for_regular(self):
        db = FakeDB()
        ctx = make_ctx(db)
        handled, reply = await bc.handle_bot_command(
            ctx, CHANNEL, "/stats", channel_post=True)
        assert handled is True and "🔒" not in reply
        assert any(a["action"] == "cmd_channel_post" for a in db.audit)

    @pytest.mark.asyncio
    async def test_channel_identity_denied_owner_tier(self):
        db = FakeDB()
        ctx = make_ctx(db)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {"ADMIN_USER_IDS": (8131176720,)})())
            handled, reply = await bc.handle_bot_command(
                ctx, CHANNEL, "/addadmin 999", channel_post=True)
        assert "🔒" in reply
        assert bc._EXTRA_ADMINS_KEY not in db.settings

    @pytest.mark.asyncio
    async def test_without_flag_channel_id_is_stranger(self):
        db = FakeDB()
        ctx = make_ctx(db)
        ctx.auth.invalidate_membership()
        handled, reply = await bc.handle_bot_command(ctx, CHANNEL, "/stats")
        assert "🔒" in reply
        ctx.auth.invalidate_membership()

    @pytest.mark.asyncio
    async def test_alert_ui_sets_flag_only_for_channel_identity(self, monkeypatch):
        import alert_ui
        seen = []

        async def fake_handle(ctx, sid, raw, channel_post=False):
            seen.append((sid, channel_post))
            return True, ""

        monkeypatch.setattr(alert_ui.bot_commands, "handle_bot_command", fake_handle)
        monkeypatch.setattr("config.CFG", SimpleNamespace(SUPERVISORS_CHANNEL_ID=CHANNEL))
        ui = alert_ui.AlertBotClient.__new__(alert_ui.AlertBotClient)
        ui.commands_ctx = make_ctx(FakeDB())
        ui.db = None

        def ev(sender, chat, private=False):
            return SimpleNamespace(raw_text="/stats", sender_id=sender, chat_id=chat,
                                   is_private=private)

        await ui._handle_command_event(ev(CHANNEL, CHANNEL))       # باسم القناة
        await ui._handle_command_event(ev(5786934817, CHANNEL))    # صيغة داخلية للمعرّف
        await ui._handle_command_event(ev(12345, CHANNEL))         # عضو عادي
        await ui._handle_command_event(ev(12345, 12345, True))     # الخاص
        assert seen == [(CHANNEL, True), (5786934817, True), (12345, False), (12345, False)]


# ═══════════════════════════════════════════════════════════════════
# R14 — معرّف المالك من مصدر واحد
# ═══════════════════════════════════════════════════════════════════

class TestOwnerId:
    def test_single_source(self, monkeypatch):
        import config
        assert bc.OWNER_USER_ID == config.OWNER_USER_ID
        monkeypatch.delenv("OWNER_USER_ID", raising=False)
        assert config._owner_user_id() == 8131176720  # الافتراضي بلا env

    @pytest.mark.parametrize("raw,expected", [
        ("", 8131176720), ("abc", 8131176720), ("-5", 8131176720),
        ("0", 8131176720), ("123456789", 123456789)])
    def test_env_override(self, monkeypatch, raw, expected):
        import config
        monkeypatch.setenv("OWNER_USER_ID", raw)
        assert config._owner_user_id() == expected


# ═══════════════════════════════════════════════════════════════════
# R20 — تذكير الحسابات التي تحتاج إعادة دخول
# ═══════════════════════════════════════════════════════════════════

import main as main_mod  # noqa: E402


def _bot_with(monitors, hours=24):
    b = main_mod.EnhancedTelegramBot.__new__(main_mod.EnhancedTelegramBot)
    b.monitors = monitors
    return b


def _m(name, err=None, phone="+966500001234"):
    return SimpleNamespace(account={"name": name, "phone": phone}, _terminal_error=err)


class TestReloginReminder:
    @pytest.fixture(autouse=True)
    def _cfg(self, monkeypatch):
        monkeypatch.setattr(main_mod, "CFG", SimpleNamespace(RELOGIN_REMINDER_HOURS=24))

    def test_none_when_all_healthy(self):
        b = _bot_with([_m("A"), _m("B")])
        assert b._relogin_reminder_text(1000.0) is None

    def test_lists_names_without_phones(self):
        b = _bot_with([_m("Account 5", "AuthKeyUnregistered"), _m("A"),
                       _m("Account 7", "Session expired")])
        t = b._relogin_reminder_text(1000.0)
        assert "2 من 3" in t and "Account 5" in t and "Account 7" in t
        assert "AuthKeyUnregistered" in t
        assert "966500001234" not in t and "<" not in t

    def test_dedup_then_daily_then_change(self):
        b = _bot_with([_m("Account 5", "x")])
        assert b._relogin_reminder_text(1000.0) is not None
        assert b._relogin_reminder_text(1000.0 + 3600) is None          # نفس المجموعة
        assert b._relogin_reminder_text(1000.0 + 24 * 3600) is not None  # بعد يوم
        b.monitors.append(_m("Account 7", "y"))
        assert b._relogin_reminder_text(1000.0 + 24 * 3600 + 60) is not None  # تغيّر

    def test_recovery_resets_state(self):
        b = _bot_with([_m("Account 5", "x")])
        assert b._relogin_reminder_text(1000.0)
        b.monitors[0]._terminal_error = None
        assert b._relogin_reminder_text(1100.0) is None
        b.monitors[0]._terminal_error = "x"
        assert b._relogin_reminder_text(1200.0) is not None  # عودة المشكلة = تذكير فوري


class TestReportForwardPlain:
    @pytest.mark.asyncio
    async def test_report_body_has_no_html_tags(self):
        class Bot:
            def __init__(self):
                self.bodies = []

            async def send_plain(self, body, chat_id=None, silent=False):
                self.bodies.append(body)
                return True, "ok"

        ab = Bot()
        ctx = make_ctx(FakeDB(), alert_bot=ab)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {"SUPERVISORS_CHANNEL_ID": CHANNEL})())
            await bc.handle_bot_command(ctx, 4242, "/report <b>نص</b> & شيء")
        assert ab.bodies and "<code>" not in ab.bodies[0] and "📮 بلاغ مشكلة" in ab.bodies[0]
        assert "4242" in ab.bodies[0] and "<b>نص</b> & شيء" in ab.bodies[0]
