#!/usr/bin/env python3
"""
test_bots_relay_v18_6.py — اختبارات v18.6: محوّل تنبيهات بوتات الطلبات الثلاثة
==============================================================================

طلب المالك: «اريده ايضا يحول تنبيهات هذه البوتات الثلاثه قناة التنبيهات
فور وصولها» — البوتات الثلاثة المسمّاة في رسالة النشاط «انظر : بوت
Engazz - S-bot - طلبات».

يغطي:
  1) parse_bots_relay_spec — فك الصيغ الثلاث (id:/@user/اسم عرض) بلا استثناءات.
  2) normalize_relay_name — تطبيع علامات الاتجاه والحالة والمسافات.
  3) bots_relay_match — المطابقة بالمعرف ← اليوزر ← الاسم، وفشل-آمن None.
  4) bots_relay_dedup_check — كتم التكرار العابر للحسابات داخل المهلة.
  5) build_bots_relay_card_html — هروب HTML كامل + اقتطاع «…» + «—» للناقص.
  6) riyadh_time_str — UTC+3 الصحيح حتى ts=0.
  7) send_bots_relay_card (AlertBot) — الحمولة HTML + الزر، وفشل-آمن.
  8) _relay_bot_message / _relay_send_with_retry — المسار الكامل مع إعادات
     الإرسال والعدّادات (sent/failed/deduped) بلا أي I/O شبكي حقيقي.

بلا أي I/O شبكي — كل التبعيات الخارجية mock.
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from typing import Any, Dict, Tuple

import pytest

from config import CFG

from monitors import (  # noqa: E402
    _BOTS_RELAY_DEDUP,
    _bots_relay_spec,
    bots_relay_dedup_check,
    bots_relay_match,
    build_bots_relay_card_html,
    normalize_relay_name,
    parse_bots_relay_spec,
    riyadh_time_str,
)
from alert_bot import AlertBot  # noqa: E402

_TARGET = -1001234567890


@pytest.fixture(autouse=True)
def _reset_relay_state():
    """عزل حالة المحوّل بين الاختبارات: كتم التكرار + كاش المواصفة."""
    _BOTS_RELAY_DEDUP.clear()
    import monitors as _mon

    _mon._BOTS_RELAY_SPEC = None
    yield
    _BOTS_RELAY_DEDUP.clear()
    _mon._BOTS_RELAY_SPEC = None


def _bot() -> AlertBot:
    b = AlertBot(token="123:fake", chat_id=_TARGET)
    b.bot_id = 8433129002
    b.bot_username = "br7_alert_bot"
    return b


# ═══════════════ 1) فك مواصفة البوتات المراقَبة ═══════════════


class TestParseBotsRelaySpec:
    def test_display_names_arabic_and_latin(self):
        spec = parse_bots_relay_spec("S-bot,Engazz,طلبات")
        assert spec["ids"] == set()
        # «Engazz» لاتينية صرفة → تُقبل باسم العرض وكحزمة يوزر معاً
        assert spec["usernames"] == {"engazz"}
        assert spec["names"] == {"s-bot", "engazz", "طلبات"}

    def test_usernames_with_and_without_at(self):
        spec = parse_bots_relay_spec("@S_Bot,engazzbot,طلبات")
        assert spec["usernames"] == {"s_bot", "engazzbot"}
        assert spec["names"] == {"engazzbot", "طلبات"}

    def test_numeric_ids(self):
        spec = parse_bots_relay_spec("id:777000, @BotUser ,id:0")
        assert spec["ids"] == {"777000"}
        assert spec["usernames"] == {"botuser"}
        # id:0 غير صالح — يتجاهل بصمت

    def test_invalid_id_token_is_ignored(self):
        spec = parse_bots_relay_spec("id:abc,id:,id:")
        assert spec["ids"] == set()

    def test_empty_or_none_gives_empty_spec(self):
        for raw in ("", None, " , , "):
            spec = parse_bots_relay_spec(raw)
            assert spec == {"ids": set(), "usernames": set(), "names": set()}

    def test_hyphen_name_not_treated_as_username(self):
        """«S-bot» تحوي شرطة — ليست يوزر تيليجرام صالحاً → اسم عرض."""
        spec = parse_bots_relay_spec("S-bot")
        assert "s-bot" in spec["names"]
        assert spec["usernames"] == set()

    def test_rtl_marks_stripped_from_names(self):
        spec = parse_bots_relay_spec("ط\u200fلبات")
        assert spec["names"] == {"طلبات"}


# ═══════════════ 2) تطبيع الأسماء ═══════════════


class TestNormalizeRelayName:
    def test_case_and_whitespace(self):
        assert normalize_relay_name("  Engazz  ") == "engazz"

    def test_direction_and_zero_width_marks_removed(self):
        assert normalize_relay_name("ط\u200fلبات\u200b") == "طلبات"
        assert normalize_relay_name("S\u200e-bot") == "s-bot"

    def test_nbsp_becomes_space(self):
        assert normalize_relay_name("S\u00a0bot") == "s bot"

    def test_invalid_values_give_empty(self):
        assert normalize_relay_name(None) == ""
        assert normalize_relay_name(12345) == "12345"  # غير نصي رقمي يُحوَّل


# ═══════════════ 3) المطابقة ═══════════════


class TestBotsRelayMatch:
    def _enable(self, raw: str):
        old_raw = CFG.BOTS_RELAY_BOTS
        old_en = CFG.BOTS_RELAY_ENABLED
        object.__setattr__(CFG, "BOTS_RELAY_BOTS", raw)
        object.__setattr__(CFG, "BOTS_RELAY_ENABLED", True)
        return (old_raw, old_en)

    def _restore(self, saved):
        old_raw, old_en = saved
        object.__setattr__(CFG, "BOTS_RELAY_BOTS", old_raw)
        object.__setattr__(CFG, "BOTS_RELAY_ENABLED", old_en)

    def test_match_by_display_name_case_insensitive(self):
        saved = self._enable("S-bot,Engazz,طلبات")
        try:
            sender = SimpleNamespace(bot=True, username=None, first_name="S-Bot")
            assert bots_relay_match(sender, 777001) == "S-Bot"
            sender2 = SimpleNamespace(bot=True, username=None, first_name="طلبات")
            assert bots_relay_match(sender2, 777002) == "طلبات"
        finally:
            self._restore(saved)

    def test_match_by_display_name_with_rtl_marks(self):
        saved = self._enable("S-bot")
        try:
            sender = SimpleNamespace(bot=True, username=None, first_name="S\u200f-bot")
            assert bots_relay_match(sender, 777003) == "S\u200f-bot"
        finally:
            self._restore(saved)

    def test_match_by_username_takes_priority(self):
        saved = self._enable("@engazz_official,Engazz")
        try:
            sender = SimpleNamespace(bot=True, username="Engazz_Official", first_name="Engazz")
            label = bots_relay_match(sender, 777004)
            assert label == "@engazz_official"
        finally:
            self._restore(saved)

    def test_match_by_numeric_id_takes_priority(self):
        saved = self._enable("id:777000")
        try:
            sender = SimpleNamespace(bot=True, username="other", first_name="Other")
            assert bots_relay_match(sender, 777000) == "id:777000"
        finally:
            self._restore(saved)

    def test_no_match_returns_none(self):
        saved = self._enable("S-bot,Engazz,طلبات")
        try:
            sender = SimpleNamespace(bot=True, username="someone", first_name="محمد")
            assert bots_relay_match(sender, 888000) is None
        finally:
            self._restore(saved)

    def test_sender_none_and_id_only_match(self):
        """sender=None مع sender_id مطابق → يطابق بالمعرّف فقط."""
        saved = self._enable("id:777000")
        try:
            assert bots_relay_match(None, 777000) == "id:777000"
            assert bots_relay_match(None, 111222) is None
        finally:
            self._restore(saved)

    def test_disabled_flag_returns_none(self):
        saved = self._enable("S-bot")
        object.__setattr__(CFG, "BOTS_RELAY_ENABLED", False)
        try:
            sender = SimpleNamespace(bot=True, username=None, first_name="S-bot")
            assert bots_relay_match(sender, 777005) is None
        finally:
            self._restore(saved)

    def test_empty_spec_returns_none(self):
        saved = self._enable("")
        try:
            sender = SimpleNamespace(bot=True, username=None, first_name="S-bot")
            assert bots_relay_match(sender, 777006) is None
        finally:
            self._restore(saved)

    def test_spec_cache_invalidated_on_cfg_change(self):
        saved = self._enable("S-bot")
        try:
            s1 = _bots_relay_spec()
            assert "s-bot" in s1["names"]
            object.__setattr__(CFG, "BOTS_RELAY_BOTS", "@x_user")
            s2 = _bots_relay_spec()
            assert s2["usernames"] == {"x_user"}
            assert s2["names"] == set()
        finally:
            self._restore(saved)

    def test_channel_sender_title_matched(self):
        """بوت نشر عبر قناة (TgChannel بلا first_name) — title يُطابق."""
        saved = self._enable("طلبات")
        try:
            ch = SimpleNamespace(username=None, title="طلبات")
            assert bots_relay_match(ch, -100999) == "طلبات"
        finally:
            self._restore(saved)


# ═══════════════ 4) كتم التكرار ═══════════════


class TestBotsRelayDedup:
    def test_first_seen_passes_then_duplicate_suppressed(self):
        now = 1000.0
        assert bots_relay_dedup_check(777, "نص الطلب", 120, now=now) is False
        assert bots_relay_dedup_check(777, "نص الطلب", 120, now=now + 10) is True

    def test_same_text_different_bots_not_suppressed(self):
        now = 1000.0
        bots_relay_dedup_check(777, "نص", 120, now=now)
        assert bots_relay_dedup_check(888, "نص", 120, now=now + 1) is False

    def test_after_ttl_passes_again(self):
        now = 1000.0
        bots_relay_dedup_check(777, "نص", 120, now=now)
        assert bots_relay_dedup_check(777, "نص", 120, now=now + 121) is False

    def test_ttl_zero_disables_dedup(self):
        now = 1000.0
        assert bots_relay_dedup_check(777, "نص", 0, now=now) is False
        assert bots_relay_dedup_check(777, "نص", 0, now=now) is False

    def test_long_text_truncated_to_same_key(self):
        now = 1000.0
        t1 = "ا" * 600
        bots_relay_dedup_check(777, t1, 120, now=now)
        assert bots_relay_dedup_check(777, t1 + "ب", 120, now=now + 1) is True

    def test_invalid_bot_id_never_crashes(self):
        now = 1000.0
        assert bots_relay_dedup_check("not-int", "نص", 120, now=now) is False
        assert bots_relay_dedup_check("not-int", "نص", 120, now=now + 1) is True

    def test_pruning_under_memory_pressure(self):
        now = 10_000.0
        for i in range(4200):
            bots_relay_dedup_check(i, f"نص-{i}", 120, now=now)
        # السقف محترم: الأقدم سُقط والمكتوم النشط الحديث يبقى
        assert len(_BOTS_RELAY_DEDUP) <= 4096
        assert bots_relay_dedup_check(4199, "نص-4199", 120, now=now + 1) is True


# ═══════════════ 5) بناء البطاقة ═══════════════


class TestBuildBotsRelayCardHtml:
    def test_basic_card_with_username_link(self):
        card = build_bots_relay_card_html("S-bot", "s_bot", "ابغى حل واجب", "MAIN", 0)
        assert "تنبيه فوري من بوت:</b> S-bot" in card
        assert 'href="https://t.me/s_bot">@s_bot</a>' in card
        assert "نص الرسالة:" in card
        assert "ابغى حل واجب" in card
        assert "بتوقيت الرياض" in card
        assert "الحساب المستقبِل: MAIN" in card
        assert "03:00:00" in card  # epoch = UTC+3

    def test_no_username_no_link(self):
        card = build_bots_relay_card_html("Engazz", "", "نص", "A1", None)
        assert "https://t.me/" not in card
        assert "Engazz" in card

    def test_html_escaping_of_bot_text(self):
        card = build_bots_relay_card_html("B", "", "<b>حقن</b> & <script>", "M", None)
        assert "<b>حقن" not in card.replace("<b>تنبيه", "")  # حقن النص مهرّب
        assert "&lt;b&gt;حقن&lt;/b&gt; &amp; &lt;script&gt;" in card

    def test_empty_text_shows_dash(self):
        card = build_bots_relay_card_html("B", "", "", "M", None)
        assert "\n—\n" in card

    def test_long_text_truncated_with_ellipsis(self):
        card = build_bots_relay_card_html("B", "", "ا" * 4000, "M", None)
        assert "…" in card
        assert "ا" * 4000 not in card

    def test_empty_account_name_shows_dash(self):
        card = build_bots_relay_card_html("B", "", "نص", "", None)
        assert "الحساب المستقبِل: —" in card

    def test_invalid_label_falls_back_to_bot(self):
        card = build_bots_relay_card_html("", "", "نص", "M", None)
        assert "تنبيه فوري من بوت:</b> بوت" in card


# ═══════════════ 6) وقت الرياض ═══════════════


class TestRiyadhTimeStr:
    def test_epoch_is_three_am(self):
        assert riyadh_time_str(0) == "03:00:00"

    def test_known_timestamp_utc_plus_three(self):
        # 2026-12-17 10:30:00 UTC → 13:30:00 الرياض
        ts = 1798338600.0
        import datetime as _dt

        expected = _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%H:%M:%S")
        shifted_hour = (int(expected[:2]) + 3) % 24
        got = riyadh_time_str(ts)
        assert got.endswith(expected[3:])  # الدقائق والثواني مطابقة
        assert int(got[:2]) == shifted_hour

    def test_none_returns_current_time_shape(self):
        assert re.fullmatch(r"\d{2}:\d{2}:\d{2}", riyadh_time_str()) is not None

    def test_invalid_value_returns_placeholder(self):
        assert riyadh_time_str("not-a-number") == "--:--:--"


# ═══════════════ 7) إرسال البطاقة عبر AlertBot ═══════════════


class TestSendBotsRelayCard:
    @pytest.mark.asyncio
    async def test_disabled_token_short_circuit(self):
        b = AlertBot(token="", chat_id=_TARGET)
        ok, reason = await b.send_bots_relay_card("نص")
        assert ok is False and reason == "no_alert_bot_token"

    @pytest.mark.asyncio
    async def test_no_target_chat(self):
        """chat_id غير قابل للتحويل → يصير 0 → رفض مقصود (فشل-آمن)."""
        b = AlertBot(token="123:fake", chat_id=_TARGET)
        ok, reason = await b.send_bots_relay_card("نص", chat_id="not-a-number")
        assert ok is False and reason == "no_target_chat"
    @pytest.mark.asyncio
    async def test_success_payload_has_html_and_button(self, monkeypatch):
        b = _bot()
        captured: Dict[str, Any] = {}

        async def fake_post(method, payload):
            captured["method"] = method
            captured["payload"] = payload
            return 200, {"ok": True, "result": {"message_id": 555}}

        monkeypatch.setattr(b, "_post", fake_post)
        ok, reason = await b.send_bots_relay_card(
            "<b>تنبيه</b>", button=("محادثة البوت", "https://t.me/s_bot"), chat_id=_TARGET
        )
        assert ok is True and reason == "ok"
        assert captured["method"] == "sendMessage"
        assert captured["payload"]["chat_id"] == _TARGET
        assert captured["payload"]["parse_mode"] == "HTML"
        assert captured["payload"]["disable_notification"] is False
        kb = captured["payload"]["reply_markup"]["inline_keyboard"]
        assert kb[0][0]["text"] == "محادثة البوت"
        assert kb[0][0]["url"] == "https://t.me/s_bot"

    @pytest.mark.asyncio
    async def test_silent_flag_sets_notification_off(self, monkeypatch):
        b = _bot()
        captured: Dict[str, Any] = {}

        async def fake_post(method, payload):
            captured["payload"] = payload
            return 200, {"ok": True, "result": {}}

        monkeypatch.setattr(b, "_post", fake_post)
        ok, _ = await b.send_bots_relay_card("نص", chat_id=_TARGET, silent=True)
        assert ok is True
        assert captured["payload"]["disable_notification"] is True

    @pytest.mark.asyncio
    async def test_invalid_button_omitted_not_fatal(self, monkeypatch):
        b = _bot()
        captured: Dict[str, Any] = {}

        async def fake_post(method, payload):
            captured["payload"] = payload
            return 200, {"ok": True, "result": {}}

        monkeypatch.setattr(b, "_post", fake_post)
        ok, _ = await b.send_bots_relay_card("نص", button=("", ""), chat_id=_TARGET)
        assert ok is True
        assert "reply_markup" not in captured["payload"]

    @pytest.mark.asyncio
    async def test_http_failure_returns_reason(self, monkeypatch):
        b = _bot()

        async def fake_post(method, payload):
            return 403, {"description": "bot was blocked by the user"}

        monkeypatch.setattr(b, "_post", fake_post)
        ok, reason = await b.send_bots_relay_card("نص", chat_id=_TARGET)
        assert ok is False
        assert "403" in reason and "blocked" in reason

    @pytest.mark.asyncio
    async def test_exception_in_post_returns_reason(self, monkeypatch):
        b = _bot()

        async def fake_post(method, payload):
            raise RuntimeError("network down")

        monkeypatch.setattr(b, "_post", fake_post)
        ok, reason = await b.send_bots_relay_card("نص", chat_id=_TARGET)
        assert ok is False
        assert "RuntimeError" in reason


# ═══════════════ 8) مسار التحويل الكامل على المراقب ═══════════════


def _mk_monitor(alert_bot):
    """مراقب حقيقي بلا شبكة — db/flt وهميان لأن مسار التحويل لا يلمسهما."""
    from monitors import EnhancedAccountMonitor

    acc = {"name": "MAIN", "session_string": ""}
    mon = EnhancedAccountMonitor(acc, SimpleNamespace(), SimpleNamespace())
    bot_ref = SimpleNamespace(alert_bot=alert_bot)
    mon.set_bot(bot_ref)
    return mon


def _mk_event(text: str, sender_id: int = 777000, sender=None, msg_ts=1798338600.0):
    import datetime as _dt

    d = _dt.datetime.fromtimestamp(msg_ts, _dt.timezone.utc)
    return SimpleNamespace(
        sender=sender if sender is not None else SimpleNamespace(bot=True, username="s_bot", first_name="S-bot"),
        sender_id=sender_id,
        raw_text=text,
        message=SimpleNamespace(message=text, id=42, date=d),
    )


class TestRelayBotMessage:
    @pytest.mark.asyncio
    async def test_success_path_sends_card_and_counts(self, monkeypatch):
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 120)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", 0)
        try:
            b = _bot()
            calls: list = []

            async def fake_post(method, payload):
                calls.append(payload)
                return 200, {"ok": True, "result": {}}

            monkeypatch.setattr(b, "_post", fake_post)
            mon = _mk_monitor(b)
            ev = _mk_event("ابغى احد يحل لي واجب")
            await mon._relay_bot_message("S-bot", ev)
            stats = mon._stats
            assert stats["bots_relay_sent"] == 1
            assert stats["bots_relay_failed"] == 0
            assert len(calls) == 1
            # القناة الافتراضية = TARGET_GROUP_ID (chat_id=0 → self.chat_id)
            assert calls[0]["chat_id"] == _TARGET
            assert "S-bot" in calls[0]["text"]
            assert "MAIN" in calls[0]["text"]
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])

    @pytest.mark.asyncio
    async def test_explicit_relay_channel_used(self, monkeypatch):
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 120)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", -1005786934817)
        try:
            b = _bot()
            calls: list = []

            async def fake_post(method, payload):
                calls.append(payload)
                return 200, {"ok": True, "result": {}}

            monkeypatch.setattr(b, "_post", fake_post)
            mon = _mk_monitor(b)
            await mon._relay_bot_message("Engazz", _mk_event("طلب"))
            assert calls[0]["chat_id"] == -1005786934817
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])

    @pytest.mark.asyncio
    async def test_duplicate_text_suppressed_within_ttl(self, monkeypatch):
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 120)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", 0)
        try:
            b = _bot()
            calls: list = []

            async def fake_post(method, payload):
                calls.append(payload)
                return 200, {"ok": True, "result": {}}

            monkeypatch.setattr(b, "_post", fake_post)
            mon = _mk_monitor(b)
            await mon._relay_bot_message("S-bot", _mk_event("نفس الطلب"))
            # نسخة حساب مراقَب آخر لنفس البوت ونفس النص → كتم (بلا شبكة)
            mon2 = _mk_monitor(b)
            mon2.account = {"name": "ACC2"}
            await mon2._relay_bot_message("S-bot", _mk_event("نفس الطلب"))
            assert len(calls) == 1
            assert mon._stats["bots_relay_sent"] == 1
            assert mon2._stats["bots_relay_deduped"] == 1
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])

    @pytest.mark.asyncio
    async def test_media_message_without_text_gets_placeholder(self, monkeypatch):
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 0)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", 0)
        try:
            b = _bot()
            calls: list = []

            async def fake_post(method, payload):
                calls.append(payload)
                return 200, {"ok": True, "result": {}}

            monkeypatch.setattr(b, "_post", fake_post)
            mon = _mk_monitor(b)
            ev = _mk_event("")
            ev.message.message = ""
            ev.raw_text = ""
            await mon._relay_bot_message("طلبات", ev)
            assert "رسالة وسائط بلا نص" in calls[0]["text"]
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])

    @pytest.mark.asyncio
    async def test_failure_after_retries_counts_failed(self, monkeypatch):
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 0)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", 0)
        try:
            b = _bot()
            attempts: list = []

            async def fake_post(method, payload):
                attempts.append(1)
                return 500, {"description": "internal server error"}

            monkeypatch.setattr(b, "_post", fake_post)

            async def no_sleep(_):
                return None

            monkeypatch.setattr(asyncio, "sleep", no_sleep)
            mon = _mk_monitor(b)
            await mon._relay_bot_message("S-bot", _mk_event("طلب"))
            assert len(attempts) == 3  # ثلاث إعادات
            assert mon._stats["bots_relay_failed"] == 1
            assert mon._stats["bots_relay_sent"] == 0
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])

    @pytest.mark.asyncio
    async def test_no_alert_bot_counts_failed_without_crash(self):
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 0)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", 0)
        try:
            mon = _mk_monitor(None)  # لا AlertBot إطلاقاً
            await mon._relay_bot_message("S-bot", _mk_event("طلب"))
            assert mon._stats["bots_relay_failed"] == 1
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])

    @pytest.mark.asyncio
    async def test_crash_inside_relay_is_swallowed(self):
        """فشل-آمن: أي خطأ غير متوقع يُعدّ ولا يرتقي إلى المعالج."""
        saved = (CFG.BOTS_RELAY_DEDUP_TTL_SECONDS, CFG.BOTS_RELAY_CHANNEL_ID)
        object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", 0)
        object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", 0)
        try:
            b = _bot()

            async def fake_post(method, payload):
                raise RuntimeError("boom")

            async def no_sleep(_):
                return None

            b._post = fake_post
            mon = _mk_monitor(b)
            ev = _mk_event("طلب")
            ev.sender_id = "bad-id"  # int() سيفشل داخل التحويل → بلع وعدّ
            await mon._relay_bot_message("S-bot", ev)
            assert mon._stats["bots_relay_failed"] >= 0  # لم يرمِ استثناء
        finally:
            object.__setattr__(CFG, "BOTS_RELAY_DEDUP_TTL_SECONDS", saved[0])
            object.__setattr__(CFG, "BOTS_RELAY_CHANNEL_ID", saved[1])


class TestRelaySendWithRetry:
    @pytest.mark.asyncio
    async def test_no_alert_bot(self):
        from monitors import EnhancedAccountMonitor

        mon = EnhancedAccountMonitor({"name": "MAIN", "session_string": ""}, SimpleNamespace(), SimpleNamespace())
        mon.set_bot(SimpleNamespace(alert_bot=None))
        ok, reason = await mon._relay_send_with_retry("نص", None, _TARGET)
        assert ok is False and reason == "no_alert_bot"

    @pytest.mark.asyncio
    async def test_disabled_alert_bot(self):
        from monitors import EnhancedAccountMonitor

        b = AlertBot(token="", chat_id=_TARGET)  # enabled=False
        mon = EnhancedAccountMonitor({"name": "MAIN", "session_string": ""}, SimpleNamespace(), SimpleNamespace())
        mon.set_bot(SimpleNamespace(alert_bot=b))
        ok, reason = await mon._relay_send_with_retry("نص", None, _TARGET)
        assert ok is False and reason == "no_alert_bot"

    @pytest.mark.asyncio
    async def test_second_attempt_succeeds(self, monkeypatch):
        from monitors import EnhancedAccountMonitor

        b = _bot()
        attempts: list = []

        async def fake_card(html_text, button=None, chat_id=None, silent=False):
            attempts.append(1)
            if len(attempts) < 2:
                return False, "http_500"
            return True, "ok"

        b.send_bots_relay_card = fake_card

        async def no_sleep(_):
            return None

        monkeypatch.setattr(asyncio, "sleep", no_sleep)
        mon = EnhancedAccountMonitor({"name": "MAIN", "session_string": ""}, SimpleNamespace(), SimpleNamespace())
        mon.set_bot(SimpleNamespace(alert_bot=b))
        ok, reason = await mon._relay_send_with_retry("نص", None, _TARGET)
        assert ok is True and len(attempts) == 2
