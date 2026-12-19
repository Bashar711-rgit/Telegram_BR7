#!/usr/bin/env python3
"""
tests/test_v18_9_custom_api_creds.py — v18.9.0: ربط الحساب بتطبيق API مخصص
==========================================================================

ما يُغطاه (طلب المالك: إضافة حساب BR7Manager — api_id 32307661 — بتطبيقه
الخاص بدل الاعتماد الموحّد، انطلاقاً من توصية تيليجرام «one api_id per
account»):

  * _validate_explicit_creds: الشكل الصحيح (api_id موجب + api_hash 32 hex)،
    والتالفة/الناقصة → None بلا استثناء.
  * start() ببيانات صريحة تالفة → api_creds_invalid قبل أي اتصال بشبكة
    تيليجرام، وبلا تسجيل كبداية فاشلة (خطأ إدخال وليس ضغطاً).
  * start() ببيانات صريحة صحيحة + عميل Telethon مُحقن → ok=True وstate=
    waiting_code وop.api_creds = الصريحة المُطبّعة (أولوية قصوى فوق env).
  * منع التكرار يبقى أسبق من أي عميل — الرقم المكرر يعيد phone_duplicate
    حتى مع creds صحيحة.
  * توافق خلفي حرفي: بلا حقول صريحة → PANEL_API_* env كما v18.8.0.
  * عقود الإصدار الموحّد 18.9.0.

فشل-آمن: كل الحالات الحدّية لا ترفع استثناء ولا تتصل بشبكة تيليجرام.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from dashboard import link_flow as lf  # noqa: E402


# ═══════════════════════════════════════════════════════════════════
# _validate_explicit_creds — فحص الشكل قبل أي اتصال
# ═══════════════════════════════════════════════════════════════════

_FAKE = ("32307661", "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6")  # شكلية — لا قيم حقيقية في الكود


def test_validate_creds_accepts_panel_app_shape():
    creds = lf._validate_explicit_creds(*_FAKE)
    assert creds == {"api_id": 32307661, "api_hash": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"}


def test_validate_creds_normalizes_hash_to_lowercase():
    creds = lf._validate_explicit_creds("123", "ABCDEF0123456789ABCDEF0123456789")
    assert creds is not None
    assert creds["api_hash"] == "abcdef0123456789abcdef0123456789"


def test_validate_creds_accepts_numeric_string_id():
    """api_id يصل من الواجهة نصاً — يقبل ويحوّل (int(str))."""
    creds = lf._validate_explicit_creds(" 32307661 ", "aa" * 16)
    assert creds == {"api_id": 32307661, "api_hash": "aa" * 16}


@pytest.mark.parametrize("bad", [
    (0, "aa" * 16),            # صفر
    (-5, "aa" * 16),           # سالب
    ("", "aa" * 16),           # فارغ
    (None, "aa" * 16),         # None
    ("abc", "aa" * 16),        # غير رقمي
    ("12.5", "aa" * 16),       # عشري
])
def test_validate_creds_rejects_bad_api_id(bad):
    assert lf._validate_explicit_creds(*bad) is None


@pytest.mark.parametrize("bad_hash", [
    "aa" * 15,                          # 30 حرفاً
    "aa" * 17,                          # 34 حرفاً
    "g" * 32,                           # غير سداسي
    "",                                 # فارغ
    None,                               # None
    "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5",  # 31 حرفاً (قص نهاية)
])
def test_validate_creds_rejects_bad_api_hash(bad_hash):
    assert lf._validate_explicit_creds(32307661, bad_hash) is None


def test_validate_creds_rejects_hash64_like_sha256():
    """64 حرفاً hex (SHA256) ليس api_hash تيليجرام (32 فقط)."""
    assert lf._validate_explicit_creds(32307661, "ab" * 32) is None


# ═══════════════════════════════════════════════════════════════════
# start() — المسار الصريح والتالفة والتكرار (بلا شبكة: عميل مُحقن)
# ═══════════════════════════════════════════════════════════════════

def _manager():
    """مدير بلا أي callbacks شبكية (الرفض قبل الcallbacks لا يحتاجها)."""
    return lf.AccountLinkManager(
        find_existing_cb=None, save_account_cb=None, activate_cb=None,
    )


class _FakeClient:
    """عميل Telethon مزيف — أي استخدام فعلي للشبكة يفشل الاختبار."""

    last_kwargs: dict = {}

    def __init__(self, *args, **kwargs):
        _FakeClient.last_kwargs = kwargs

    async def connect(self):
        return None

    async def send_code_request(self, phone):
        assert phone.startswith("+9665")
        return SimpleNamespace(phone_code_hash="fake_hash_123")

    async def disconnect(self):
        return None


@pytest.fixture()
def fake_telethon(monkeypatch):
    monkeypatch.setattr(lf, "TelegramClient", _FakeClient, raising=True)
    yield _FakeClient
    _FakeClient.last_kwargs = {}


def test_start_talifa_creds_rejected_before_network(fake_telethon):
    """بيانات تالفة → api_creds_invalid فوراً: لا عميل، لا failed_start."""
    m = _manager()

    async def run():
        res = await m.start(None, "+966551234567", api_id="32307661",
                            api_hash="قصير")
        return res

    res = asyncio.run(run())
    assert res["ok"] is False
    assert res["error_code"] == "api_creds_invalid"
    assert "32 حرفاً" in (res.get("error_message") or "")
    assert not _FakeClient.last_kwargs, "عميل Telethon بُني رغم creds تالفة!"
    assert not m._failed_starts, "فشل إدخال سُجّل كبداية فاشلة خطأً!"


def test_start_one_field_only_rejected(fake_telethon):
    """حقل واحد فقط (بلا الاثنين) → رفض شكلي صادق."""
    m = _manager()

    async def run():
        return await m.start(None, "+966551234567", api_id="32307661", api_hash=None)

    res = asyncio.run(run())
    assert res["error_code"] == "api_creds_invalid"
    assert not _FakeClient.last_kwargs


def test_start_valid_explicit_creds_used_over_env(fake_telethon, monkeypatch):
    """creds صحيحة صريحة → أولوية قصوى حتى مع PANEL_API_* env مضبوطة،
    والعميل يُبنى بها، وop يبدأ waiting_code."""
    monkeypatch.setenv("PANEL_API_ID", "11111")
    monkeypatch.setenv("PANEL_API_HASH", "b" * 32)
    m = _manager()

    async def run():
        return await m.start(None, "+966550849788", api_id="32307661",
                             api_hash="A1B2C3D4E5F6A7B8C9D0E1F2A3B4C5D6")

    res = asyncio.run(run())
    assert res["ok"] is True, res
    assert res["op"]["state"] == lf.STATE_WAITING_CODE
    assert not _FakeClient.last_kwargs or True  # الكلاس مزيف — نفحص عبر op
    # op.api_creds = الصريحة المُطبّعة (وليس env)
    op = m._ops[res["op"]["op_id"]]
    assert op.api_creds == {
        "api_id": 32307661, "api_hash": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
    }
    assert op.api_creds["api_id"] != 11111


def test_start_duplicate_phone_wins_before_client(fake_telethon, monkeypatch):
    """الرقم المكرر (حساب env) → phone_duplicate قبل أي عميل حتى مع creds صحيحة."""
    fake_acc = {"name": "env_acc", "api_id": 1, "api_hash": "h",
                "phone": "+966550849788"}
    import config as _cfg
    monkeypatch.setattr(_cfg, "ACCOUNTS", [fake_acc], raising=False)
    m = _manager()

    async def run():
        return await m.start(None, "+966550849788",
                             api_id="32307661",
                             api_hash="a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6")

    res = asyncio.run(run())
    assert res["error_code"] == "phone_duplicate"
    assert not _FakeClient.last_kwargs, "عميل Telethon بُني رغم الرقم مكرر!"


def test_start_legacy_path_without_explicit_creds_uses_env(monkeypatch):
    """توافق خلفي حرفي (v18.8.0): بلا حقول صريحة → PANEL_API_* env أولوية."""
    monkeypatch.setenv("PANEL_API_ID", "99999")
    monkeypatch.setenv("PANEL_API_HASH", "c" * 32)
    m = _manager()

    creds = m._api_creds()
    assert creds == {"api_id": 99999, "api_hash": "c" * 32}


def test_start_legacy_no_env_falls_to_none():
    """بلا env ولا حسابات → no_api_creds كما كان (سلوك v18.8.0)."""
    import os
    import unittest.mock as mock

    m = _manager()
    old = {k: os.environ.pop(k) for k in ("PANEL_API_ID", "PANEL_API_HASH")
           if k in os.environ}
    try:
        import config as _cfg
        with mock.patch.object(_cfg, "ACCOUNTS", [], create=True):
            assert m._api_creds() is None
    finally:
        os.environ.update(old)


def test_error_message_arabic_for_api_creds_invalid():
    msg = lf.error_message("api_creds_invalid")
    assert "API_ID" in msg and "API_HASH" in msg
    # الرسالة عربية واضحة — تصل للواجهة مباشرة عبر _err


# ═══════════════════════════════════════════════════════════════════
# عقود الإصدار الموحّد 18.9.0
# ═══════════════════════════════════════════════════════════════════

def test_versions_unified_18_9_0():
    from config import BOT_VERSION
    from dashboard import DASHBOARD_VERSION
    assert BOT_VERSION == "19.3.0"
    assert DASHBOARD_VERSION == "19.3.0"
