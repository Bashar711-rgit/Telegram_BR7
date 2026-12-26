#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/test_bot_commands_v18_5.py — v18.5.0 نظام أوامر البوت الكامل.

الطلب الحرفي للمالك (2026-12-17):
  «هذا البوت الان @alzariqi711r_bot … اريد منك دمج وتفعيل الأوامر وتفعيلها
   في البوت بشكل صحيح وأساسي»

العقود المختبرة هنا:
  1. السجل: 50 أمراً بلا تكرار/فراغ، نفس أوامر المالك وأوصافها وترتيبها
     حرفياً — ويغذي setMyCommands و/help من مصدر واحد.
  2. التحليل: /cmd و/cmd@bot و/cmd args — غير الأوامر None، الأحرف الكبيرة
     توطن، الوسائط تُقتطع صحيحاً.
  3. الحوكمة: المالك/قائمة البيئة فوريان؛ المفوَّض الديناميكي من app_settings؛
     عضو قناة المشرفين مصرح (فحص حي بكاش TTL)؛ الغريب مرفوض — والأوامر
     العامة (start/help/about/version/report) تتجاوز الحوكمة.
  4. المعالجات الحقيقية: كل أمر يقرأ من الأنظمة الفرعية الموكّلة (fakes
     تحاكي عقد EnhancedDatabase حرفياً) — لا أمر وهمي ولا قيمة مُختلقة.
  5. العمليات الكتابية: blockuser/block/unblock/حذف تنبيه/تفويض مشرف —
     تلمس DB بالعقد الصحيح وتُسجَّل تدقيقاً وإشعاراً.
  6. الصيانة: وضع on/off عبر app_settings + بوابة MaintenanceGate بكاش TTL
     (فشل القراءة = مسار مفتوح فشل-آمن).
  7. القائمة: commands_for_menu تعيد شكل Bot API BotCommand حرفياً.
  8. alert_ui: _command_scope_ok (خاص + قناة المشرفين فقط — قناة الأعضاء
     لا تجيب) و_register_command_menu تستدعي SetBotCommands بنفس السجل.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

import bot_commands as bc


# ═══════════════════════════════════════════════════════════════════════════
# Fake DB — يحاكي عقد EnhancedDatabase المستخدم هنا حرفياً (بلا شبكة)
# ═══════════════════════════════════════════════════════════════════════════

class FakeDB:
    def __init__(self) -> None:
        self.settings: Dict[str, str] = {}
        self.audit: List[Dict[str, Any]] = []
        self.notifications: List[Dict[str, Any]] = []
        self.blocked: Dict[int, str] = {}
        self.unblocked: List[int] = []
        self.sources: Dict[int, Dict[str, Any]] = {}
        self.allowed: Dict[Tuple[str, int], str] = {}
        self.contacts: Dict[int, Dict[str, Any]] = {}
        self.alerts: Dict[int, Dict[str, Any]] = {}
        self.deleted_copies: List[int] = []
        self.reputation: float = 78.0

    # ── app_settings ──
    async def get_app_setting(self, key: str) -> Optional[str]:
        return self.settings.get(key)

    async def set_app_setting(self, key: str, value: str) -> bool:
        self.settings[key] = value
        return True

    # ── تدقيق/إشعارات ──
    async def record_audit(self, actor: str, action: str,
                           object_type: str = "", object_id: str = "",
                           old_value: str = "", new_value: str = "",
                           source: str = "botpanel", ip: Any = None,
                           user_agent: Any = None, request_id: Any = None) -> bool:
        self.audit.append({"actor": actor, "action": action,
                           "object_type": object_type, "object_id": object_id,
                           "new_value": new_value})
        return True

    async def record_notification(self, ntype: str = "", title: str = "",
                                  body: str = "", severity: str = "info",
                                  object_type: str = "", object_id: str = "") -> bool:
        self.notifications.append({"ntype": ntype, "title": title,
                                   "body": body, "severity": severity})
        return True

    async def get_audit_logs(self, limit: int = 100, offset: int = 0,
                             action: Any = None, actor: Any = None,
                             q: Any = None, since_hours: Any = None) -> List[Dict[str, Any]]:
        return list(self.audit[:limit])

    async def get_notifications(self, limit: int = 30, offset: int = 0,
                                **kw) -> List[Dict[str, Any]]:
        return [{"title": n["title"], "body": n["body"], "read": 0}
                for n in self.notifications[:limit]]

    async def count_unread_notifications(self) -> int:
        return len(self.notifications)

    async def mark_all_notifications_read(self) -> int:
        n = len(self.notifications)
        self.notifications = []
        return n

    # ── حظر ──
    async def block_sender(self, sender_id: int, reason: str = "",
                           by: str = "system") -> None:
        self.blocked[int(sender_id)] = reason

    async def unblock_sender(self, sender_id: int) -> None:
        self.blocked.pop(int(sender_id), None)
        self.unblocked.append(int(sender_id))

    async def is_blocked_sender(self, sender_id: int) -> bool:
        return int(sender_id) in self.blocked

    async def blocked_overview(self) -> Dict[str, int]:
        return {"senders": len(self.blocked), "chats": 0, "bots": 0}

    async def list_blocked(self, kind: str, q: str = "",
                           limit: int = 500) -> List[Dict[str, Any]]:
        return [{"sender_id": sid, "reason": r, "blocked_at": time.time()}
                for sid, r in self.blocked.items()]

    # ── الأعضاء ──
    async def people_overview(self) -> Dict[str, int]:
        return {"total": len(self.contacts), "bots": 0,
                "blocked": len(self.blocked), "allowed": len(self.allowed)}

    async def upsert_sender_contact(self, data: Dict[str, Any]) -> None:
        self.contacts[int(data["sender_id"])] = dict(data)

    async def remove_sender_contact(self, sender_id: int) -> bool:
        return self.contacts.pop(int(sender_id), None) is not None

    async def list_people(self, q: str = "", limit: int = 100,
                          offset: int = 0, flag: str = "all") -> List[Dict[str, Any]]:
        return [{"sender_id": sid,
                 "first_name": (c.get("first_name") or ""),
                 "username": (c.get("username") or ""),
                 "blocked": sid in self.blocked}
                for sid, c in self.contacts.items()][:limit]

    async def get_sender_contact(self, sender_id: int) -> Optional[Dict[str, Any]]:
        return self.contacts.get(int(sender_id))

    async def get_sender_reputation(self, sender_id: int) -> float:
        return self.reputation

    async def get_sender_label(self, sender_id: int) -> Optional[Dict[str, Any]]:
        return None

    async def get_user_activity(self, user_id: int, chat_id: int) -> Dict[str, Any]:
        return {"total": 3, "last_ts": time.time()}

    async def list_recent_sender_alerts(self, sender_id: int,
                                        since_ts: float = 0.0,
                                        limit: int = 20) -> List[Dict[str, Any]]:
        return []

    # ── قائمة السماح ──
    async def add_allowed_entity(self, entity_type: str, entity_id: int,
                                 note: str = "") -> bool:
        if entity_type not in ("sender", "chat"):
            return False
        self.allowed[(entity_type, int(entity_id))] = note
        return True

    async def remove_allowed_entity(self, entity_type: str,
                                    entity_id: int) -> bool:
        return self.allowed.pop((entity_type, int(entity_id)), None) is not None

    async def list_allowed_entities(self, limit: int = 500) -> List[Dict[str, Any]]:
        return [{"entity_type": t, "entity_id": i, "note": n}
                for (t, i), n in self.allowed.items()]

    # ── القنوات ──
    async def add_source(self, chat_id: int, username: str = "",
                         title: str = "", type_: str = "",
                         added_by: str = "panel", notes: str = "") -> bool:
        self.sources[int(chat_id)] = {"chat_id": int(chat_id),
                                      "username": username, "title": title,
                                      "type": type_, "enabled": 1,
                                      "added_by": added_by, "notes": notes}
        return True

    async def remove_source(self, chat_id: int) -> bool:
        return self.sources.pop(int(chat_id), None) is not None

    async def list_sources(self, limit: int = 500) -> List[Dict[str, Any]]:
        return list(self.sources.values())[:limit]

    async def get_source(self, chat_id: int) -> Optional[Dict[str, Any]]:
        return self.sources.get(int(chat_id))

    # ── التنبيهات ──
    async def list_recent_alerts(self, limit: int = 10,
                                 offset: int = 0) -> List[Dict[str, Any]]:
        rows = sorted(self.alerts.values(),
                      key=lambda r: r["timestamp"], reverse=True)
        return rows[offset:offset + limit]

    async def search_alerts(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        q = str(query or "").lower()
        return [r for r in self.alerts.values()
                if q in (r.get("alert_text") or "").lower()
                or q in (r.get("keyword") or "").lower()][:limit]

    async def get_alert_by_id(self, alert_id: int) -> Optional[Dict[str, Any]]:
        return self.alerts.get(int(alert_id))

    async def delete_alert(self, alert_id: int) -> bool:
        return self.alerts.pop(int(alert_id), None) is not None

    async def get_stats(self) -> Dict[str, Any]:
        return {"total_messages": 120, "alerts_sent": 30,
                "alerts_last_hour": 2, "unique_senders": 9,
                "unique_chats": 3, "blocked_senders": len(self.blocked),
                "blocked_chats": 0, "queue_evictions": 0, "uptime": 3600.0}

    async def queue_size(self) -> int:
        return 0

    async def get_supervisor_task_stats(self) -> Dict[str, Any]:
        return {"total": 4, "new": 1, "claimed": 2}

    async def count_rules(self) -> int:
        return 0

    async def list_features(self) -> List[Dict[str, Any]]:
        return [{"key": "allowlist", "label": "✅ قائمة السماح",
                 "category": "filtering", "enabled": True},
                {"key": "notifications", "label": "🔔 مركز الإشعارات",
                 "category": "operations", "enabled": False}]

    async def set_feature_enabled(self, key: str, enabled: bool,
                                  by: str = "panel") -> bool:
        return True

    async def get_spam_ignored(self, limit: int = 50) -> List[Dict[str, Any]]:
        return []

    async def dedup_row_count(self) -> int:
        return 7

    def db_healthy(self) -> bool:
        return True


class FakeAlertBot:
    def __init__(self, ok: bool = True, reason: str = "ok") -> None:
        self.ok = ok
        self.reason = reason
        self.calls: List[Tuple[str, int]] = []

    async def send_plain(self, text: str, chat_id=None, silent=True):
        self.calls.append(("send_plain", chat_id or 0))
        return self.ok, self.reason

    async def send(self, data, *a, **kw):
        self.calls.append(("send", int((data or {}).get("chat_id") or 0)))
        return self.ok, "username", ("" if self.ok else "http_403: Forbidden")


class FakePerm:
    def __init__(self, has_left: bool = False, is_banned: bool = False) -> None:
        self.has_left = has_left
        self.is_banned = is_banned


class FakeClient:
    """عميل حي وهمي — يفحص عضوية قناة المشرفين فقط."""

    def __init__(self, members: Tuple[int, ...] = ()) -> None:
        self.members = set(members)
        self.queries = 0

    async def get_permissions(self, dest: int, sid: int) -> FakePerm:
        self.queries += 1
        return FakePerm(has_left=(sid not in self.members))


def make_ctx(db: Optional[FakeDB] = None, **kw) -> bc.CommandContext:
    return bc.CommandContext(db=db if db is not None else FakeDB(),
                             started_at=time.monotonic() - 3700, **kw)


async def _seed_alert(db: FakeDB, aid: int = 42, **kw) -> Dict[str, Any]:
    row = {
        "id": aid, "message_hash": f"hash{aid}", "chat_id": -100111,
        "sender_id": 555, "account_name": "acc1", "keyword": "محتاج",
        "alert_text": "محتاج ملخص مادة الرياضيات",
        "timestamp": time.time(), "decision": "accept", "confidence": 0.91,
        "reasons": "", "intent_verb": "محتاج", "academic_object": "ملخص",
        "sender_username": "ahmed_z", "sender_display": "أحمد الزهراني",
        "sender_contact_url": "https://t.me/ahmed_z", "message_id": 77,
        "msg_link": "https://t.me/c/111/77", "group_link": "",
        "chat_username": "edu_requests",
    }
    row.update(kw)
    db.alerts[aid] = row
    return row


# ═══════════════════════════════════════════════════════════════════════════
# 1) السجل — نفس أوامر المالك حرفياً
# ═══════════════════════════════════════════════════════════════════════════

class TestCommandCatalog:
    def test_owner_command_list_verbatim(self):
        """قائمة المالك الحرفية وترتيبها — بلا إضافة/حذف/إعادة ترتيب."""
        expected = [
            ("start", "تشغيل البوت"), ("help", "عرض دليل الاستخدام"),
            ("panel", "لوحة التحكم الرئيسية"), ("status", "حالة النظام والتشغيل"),
            ("health", "فحص صحة النظام"), ("stats", "الإحصائيات العامة"),
            ("logs", "سجل العمليات والأحداث"), ("alerts", "إدارة التنبيهات"),
            ("recent", "عرض أحدث التنبيهات"), ("search", "البحث عن تنبيه"),
            ("alertinfo", "تفاصيل تنبيه محدد"), ("resend", "إعادة إرسال تنبيه"),
            ("deletealert", "حذف تنبيه"), ("testalert", "إرسال تنبيه تجريبي"),
            ("channels", "إدارة القنوات"), ("addchannel", "إضافة قناة تنبيهات"),
            ("removechannel", "حذف قناة"), ("listchannels", "عرض القنوات المرتبطة"),
            ("channelinfo", "معلومات القناة"), ("testchannel", "اختبار إرسال القناة"),
            ("users", "إدارة الأعضاء"), ("adduser", "إضافة عضو"),
            ("removeuser", "حذف عضو"), ("listusers", "عرض قائمة الأعضاء"),
            ("userinfo", "معلومات عضو"), ("blockuser", "حظر عضو"),
            ("unblockuser", "إلغاء حظر عضو"), ("admins", "إدارة المشرفين"),
            ("addadmin", "إضافة مشرف"), ("removeadmin", "إزالة مشرف"),
            ("listadmins", "عرض المشرفين"), ("admininfo", "معلومات المشرف"),
            ("filter", "إعدادات فلترة الرسائل"), ("setfilter", "تعديل شروط الفلترة"),
            ("filterstatus", "حالة الفلترة"), ("blockedwords", "إدارة الكلمات المحظورة"),
            ("whitelist", "إدارة القائمة البيضاء"), ("blacklist", "إدارة القائمة السوداء"),
            ("duplicates", "إدارة الرسائل المكررة"), ("antispam", "إعدادات مكافحة الإزعاج"),
            ("senderinfo", "معلومات المرسل"), ("report", "الإبلاغ عن مشكلة"),
            ("settings", "إعدادات البوت"), ("notifications", "إعدادات الإشعارات"),
            ("templates", "قوالب التنبيهات"), ("backup", "النسخ الاحتياطي"),
            ("maintenance", "وضع الصيانة"), ("restart", "إعادة تشغيل النظام"),
            ("about", "معلومات البوت"), ("version", "إصدار النظام"),
        ]
        assert bc.COMMANDS == tuple(expected)

    def test_no_duplicates_nonempty(self):
        cmds = [c for c, _ in bc.COMMANDS]
        assert len(cmds) == len(set(cmds)) == 50
        assert all(c and c == c.lower() and len(c) <= 32 for c in cmds)
        assert all(d and len(d) <= 256 for _, d in bc.COMMANDS)

    def test_menu_shape_bot_api(self):
        menu = bc.commands_for_menu()
        assert len(menu) == 50
        assert menu[0] == {"command": "start", "description": "تشغيل البوت"}
        assert all(set(m.keys()) == {"command", "description"} for m in menu)

    def test_sections_cover_every_command(self):
        covered = [c for _, secs in bc.COMMAND_SECTIONS for c in secs]
        assert sorted(covered) == sorted(c for c, _ in bc.COMMANDS)


# ═══════════════════════════════════════════════════════════════════════════
# 2) التحليل
# ═══════════════════════════════════════════════════════════════════════════

class TestParsing:
    def test_plain_command(self):
        assert bc.parse_command("/help") == ("help", "")
        assert bc.parse_command("/stats  ") == ("stats", "")

    def test_command_with_args(self):
        assert bc.parse_command("/alertinfo 42") == ("alertinfo", "42")
        assert bc.parse_command("/report مشكلة في الإرسال") == \
            ("report", "مشكلة في الإرسال")

    def test_bot_suffix_and_case(self):
        assert bc.parse_command("/HELP@alzariqi711r_bot")[0] == "help"
        assert bc.parse_command("/Stats")[0] == "stats"

    def test_non_commands(self):
        assert bc.parse_command("hello") is None
        assert bc.parse_command("") is None
        assert bc.parse_command(None) is None
        assert bc.parse_command("/") is None
        assert bc.parse_command("/#bad") is None

    def test_arg_tokens(self):
        assert bc.arg_token("a b c", 0) == "a"
        assert bc.arg_token("a b c", 2) == "c"
        assert bc.arg_token("a", 1) == ""
        assert bc.arg_rest("add sender 123", 0) == "sender 123"
        assert bc.arg_rest("one", 0) == ""


# ═══════════════════════════════════════════════════════════════════════════
# 3) الحوكمة
# ═══════════════════════════════════════════════════════════════════════════

class TestGovernance:
    def test_owner_instant(self):
        auth = bc.CommandAuth()
        assert auth.is_instant_admin(8131176720) is True
        assert auth.is_instant_admin("8131176720") is True

    @pytest.mark.asyncio
    async def test_dynamic_admin_persisted(self):
        db = FakeDB()
        assert await bc.add_dynamic_admin(db, 777001) is True
        assert await bc.add_dynamic_admin(db, 777001) is True  # idempotent
        raw = db.settings[bc._EXTRA_ADMINS_KEY]
        assert json.loads(raw) == [777001]
        auth = bc.CommandAuth()
        ok, reason = await auth.authorize_with_reason(777001, db, None)
        assert ok is True and reason == "dynamic_admin"
        # إزالة
        assert await bc.remove_dynamic_admin(db, 777001) is True
        ok2, _ = await auth.authorize_with_reason(777001, db, None)
        assert ok2 is False
        assert await bc.remove_dynamic_admin(db, 777001) is False

    @pytest.mark.asyncio
    async def test_channel_member_authorized_with_cache(self):
        auth = bc.CommandAuth()
        auth.invalidate_membership()
        client = FakeClient(members=(555,))
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817})())
            ok, reason = await auth.authorize_with_reason(555, None, client)
            assert ok is True and reason == "channel_member"
            q1 = client.queries
            ok2, _ = await auth.authorize_with_reason(555, None, client)
            assert client.queries == q1  # الكاش منع الاستعلام الثاني
        auth.invalidate_membership()

    @pytest.mark.asyncio
    async def test_non_member_and_left_denied(self):
        auth = bc.CommandAuth()
        auth.invalidate_membership()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817})())
            outsider = FakeClient(members=())
            ok, _ = await auth.authorize_with_reason(999, None, outsider)
            assert ok is False
            leaver = FakeClient(members=(888,))
            async def left_perm(dest, sid):
                return FakePerm(has_left=True)
            leaver.get_permissions = left_perm
            ok2, _ = await auth.authorize_with_reason(888, None, leaver)
            assert ok2 is False
        auth.invalidate_membership()

    @pytest.mark.asyncio
    async def test_membership_check_fail_closed(self):
        auth = bc.CommandAuth()
        auth.invalidate_membership()
        class BoomClient:
            async def get_permissions(self, dest, sid):
                raise RuntimeError("network down")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817})())
            ok, _ = await auth.authorize_with_reason(555, None, BoomClient())
            assert ok is False  # فشل-مغلق — لا ثقة صامتة
        auth.invalidate_membership()

    @pytest.mark.asyncio
    async def test_handle_bot_command_denies_stranger(self):
        db = FakeDB()
        ctx = make_ctx(db)
        auth = ctx.auth
        auth.invalidate_membership()
        handled, reply = await bc.handle_bot_command(ctx, 12345, "/stats")
        assert handled is True
        assert "🔒" in reply and "/report" in reply
        auth.invalidate_membership()

    @pytest.mark.asyncio
    async def test_public_commands_bypass_governance(self):
        db = FakeDB()
        ctx = make_ctx(db)
        for cmd in ("start", "help", "about", "version", "report"):
            handled, reply = await bc.handle_bot_command(ctx, 12345, f"/{cmd}")
            assert handled is True
            assert "هذا الأمر للإدارة فقط" not in reply, cmd

    @pytest.mark.asyncio
    async def test_owner_full_access(self):
        db = FakeDB()
        ctx = make_ctx(db)
        handled, reply = await bc.handle_bot_command(ctx, 8131176720, "/stats")
        assert handled is True and "الإحصائيات" in reply

    @pytest.mark.asyncio
    async def test_unknown_command_for_admin(self):
        db = FakeDB()
        ctx = make_ctx(db)
        handled, reply = await bc.handle_bot_command(ctx, 8131176720, "/bogus")
        assert handled is True and "غير معروف" in reply


# ═══════════════════════════════════════════════════════════════════════════
# 4) المعالجات القرائية — من الأنظمة الموكّلة
# ═══════════════════════════════════════════════════════════════════════════

class TestReadOnlyHandlers:
    @pytest.mark.asyncio
    async def test_help_lists_all_50(self):
        r = await bc.CommandRouter(make_ctx()).dispatch("/help")
        for c, _ in bc.COMMANDS:
            assert f"/{c}" in r

    @pytest.mark.asyncio
    async def test_stats_reads_db(self):
        db = FakeDB()
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/stats")
        assert "120" in r and "30" in r

    @pytest.mark.asyncio
    async def test_logs_reads_audit(self):
        db = FakeDB()
        await db.record_audit("x", "user_block", new_value="555")
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/logs")
        assert "user_block" in r

    @pytest.mark.asyncio
    async def test_alerts_overview(self):
        db = FakeDB()
        await _seed_alert(db)
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/alerts")
        assert "30" in r and "/recent" in r

    @pytest.mark.asyncio
    async def test_recent_and_search(self):
        db = FakeDB()
        await _seed_alert(db, 1, alert_text="محتاج ملخص مادة الرياضيات")
        await _seed_alert(db, 2, alert_text="أبحث عن شابتر الفيزياء",
                          timestamp=time.time() + 5)
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/recent")
        assert "#2" in r and "#1" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/search فيزياء")
        assert "#2" in r2 and "#1" not in r2
        r3 = await bc.CommandRouter(make_ctx(db)).dispatch("/search x")
        assert "حرفين" in r3

    @pytest.mark.asyncio
    async def test_alertinfo_details(self):
        db = FakeDB()
        await _seed_alert(db, 42)
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/alertinfo 42")
        assert "أحمد الزهراني" in r and "@ahmed_z" in r
        assert "t.me/c/111/77" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/alertinfo 999")
        assert "لا تنبيه" in r2
        r3 = await bc.CommandRouter(make_ctx(db)).dispatch("/alertinfo")
        assert "الاستخدام" in r3

    @pytest.mark.asyncio
    async def test_health_uses_live_checker(self):
        class FakeHealth:
            async def check(self):
                class H:
                    is_healthy = True
                    checks = {"db": "ok"}
                return H()
        class FakeBot:
            health = FakeHealth()
        ctx = make_ctx()
        ctx.bot = FakeBot()
        r = await bc.CommandRouter(ctx).dispatch("/health")
        assert "صحي" in r and "db" in r

    @pytest.mark.asyncio
    async def test_status_no_monitors_honest(self):
        ctx = make_ctx()
        ctx.bot = type("B", (), {"monitors": []})()
        r = await bc.CommandRouter(ctx).dispatch("/status")
        assert "لا مراقبين" in r

    @pytest.mark.asyncio
    async def test_channels_overview_and_list(self):
        db = FakeDB()
        await db.add_source(-100123, username="edu1", title="قناة1")
        ctx = make_ctx(db)
        r = await bc.CommandRouter(ctx).dispatch("/channels")
        assert "المصادر" in r
        r2 = await bc.CommandRouter(ctx).dispatch("/listchannels")
        assert "-100123" in r2 and "قناة1" in r2

    @pytest.mark.asyncio
    async def test_channelinfo(self):
        db = FakeDB()
        await db.add_source(-100123, username="edu1", title="قناة1")
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/channelinfo -100123")
        assert "قناة1" in r and "@edu1" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/channelinfo -999")
        assert "لا قناة" in r2

    @pytest.mark.asyncio
    async def test_users_overview(self):
        db = FakeDB()
        await db.upsert_sender_contact({"sender_id": 555, "first_name": "أحمد"})
        db.blocked[555] = "spam"
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/users")
        assert "مسجلون: <b>1</b>" in r and "1</b> مرسل" in r

    @pytest.mark.asyncio
    async def test_listusers_and_userinfo(self):
        db = FakeDB()
        await db.upsert_sender_contact({"sender_id": 555, "first_name": "أحمد",
                                        "username": "ahmed_z"})
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/listusers")
        assert "555" in r and "أحمد" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/userinfo 555")
        assert "أحمد" in r2 and "78/100" in r2

    @pytest.mark.asyncio
    async def test_admins_listing(self):
        db = FakeDB()
        await bc.add_dynamic_admin(db, 777001)
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/listadmins")
        assert "8131176720" in r and "777001" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/admins")
        assert "8131176720" in r2

    @pytest.mark.asyncio
    async def test_admininfo_states(self):
        db = FakeDB()
        ctx = make_ctx(db)
        router = bc.CommandRouter(ctx)
        r1 = await router.dispatch("/admininfo 8131176720")
        assert "👑" in r1
        await bc.add_dynamic_admin(db, 777001)
        r2 = await router.dispatch("/admininfo 777001")
        assert "مفوَّض ديناميكياً" in r2
        r3 = await router.dispatch("/admininfo 12345")
        assert "غير مصرح" in r3

    @pytest.mark.asyncio
    async def test_filter_overview_and_status(self):
        db = FakeDB()
        ctx = make_ctx(db)
        r = await bc.CommandRouter(ctx).dispatch("/filter")
        assert "allowlist" in r and "قواعد" in r

    @pytest.mark.asyncio
    async def test_blacklist_and_whitelist_views(self):
        db = FakeDB()
        db.blocked[555] = "spam reason"
        await db.add_allowed_entity("sender", 777, note="vip")
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/blacklist")
        assert "1</b>" in r  # نظرة عامة بالعدّادات
        r1 = await bc.CommandRouter(make_ctx(db)).dispatch("/blacklist sender")
        assert "555" in r1 and "spam reason" in r1
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/whitelist")
        assert "777" in r2 and "vip" in r2

    @pytest.mark.asyncio
    async def test_duplicates_and_antispam(self):
        db = FakeDB()
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/duplicates")
        assert "المكررة" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/antispam")
        assert "الإزعاج" in r2

    @pytest.mark.asyncio
    async def test_senderinfo(self):
        db = FakeDB()
        await db.upsert_sender_contact({"sender_id": 555, "first_name": "أحمد",
                                        "username": "ahmed_z"})
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/senderinfo 555")
        assert "أحمد" in r and "78/100" in r

    @pytest.mark.asyncio
    async def test_settings_and_notifications(self):
        db = FakeDB()
        await db.record_notification("report", "بلاغ", "نص")
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/notifications")
        assert "بلاغ" in r
        r2 = await bc.CommandRouter(make_ctx(db)).dispatch("/notifications read")
        assert "1" in r2

    @pytest.mark.asyncio
    async def test_templates(self):
        r = await bc.CommandRouter(make_ctx()).dispatch("/templates")
        assert "الرسائل الجاهزة" in r

    @pytest.mark.asyncio
    async def test_backup_honest_report(self):
        r = await bc.CommandRouter(make_ctx()).dispatch("/backup")
        assert "النسخ الاحتياطي" in r

    @pytest.mark.asyncio
    async def test_about_and_version(self):
        r = await bc.CommandRouter(make_ctx()).dispatch("/about")
        assert "عن البوت" in r and "Telegram_BR7" in r
        r2 = await bc.CommandRouter(make_ctx()).dispatch("/version")
        assert "20.2.1" in r2

    @pytest.mark.asyncio
    async def test_panel_summary(self):
        db = FakeDB()
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/panel")
        assert "لوحة التحكم" in r and "الصيانة" in r


# ═══════════════════════════════════════════════════════════════════════════
# 5) العمليات الكتابية — تلمس DB وتُسجَّل
# ═══════════════════════════════════════════════════════════════════════════

class TestWriteHandlers:
    @pytest.mark.asyncio
    async def test_blockuser_unblockuser(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/blockuser 555 سبام متكرر")
        assert "🚫" in r and db.blocked[555] == "سبام متكرر"
        assert any(a["action"] == "user_block" for a in db.audit)
        assert any(n["ntype"] == "moderation" for n in db.notifications)
        r2 = await router.dispatch("/unblockuser 555")
        assert "✅" in r2 and 555 not in db.blocked

    @pytest.mark.asyncio
    async def test_adduser_removeuser(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/adduser 555 أحمد")
        assert "سُجّل" in r and db.contacts[555]["first_name"] == "أحمد"
        r2 = await router.dispatch("/removeuser 555")
        assert "✅" in r2 and 555 not in db.contacts
        r3 = await router.dispatch("/removeuser 555")
        assert "لا عضو" in r3

    @pytest.mark.asyncio
    async def test_add_remove_channel(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/addchannel -100123 قناة تجريبية")
        assert "أضيفت" in r and -100123 in db.sources
        r2 = await router.dispatch("/removechannel -100123")
        assert "حُذفت" in r2 and -100123 not in db.sources
        r3 = await router.dispatch("/addchannel @username_only")
        assert "❌" in r3  # غير رقمي → رفض صادق

    @pytest.mark.asyncio
    async def test_deletealert(self):
        db = FakeDB()
        await _seed_alert(db, 42)
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/deletealert 42")
        assert "حُذف" in r and 42 not in db.alerts
        assert any(a["action"] == "alert_delete" for a in db.audit)
        r2 = await router.dispatch("/deletealert 42")
        assert "لم يُحذف" in r2
        r3 = await router.dispatch("/deletealert")
        assert "الاستخدام" in r3

    @pytest.mark.asyncio
    async def test_resend_via_ops(self):
        db = FakeDB()
        await _seed_alert(db, 42)
        ab = FakeAlertBot(ok=True)
        ctx = make_ctx(db, alert_bot=ab)
        sent: List[Tuple[str, Dict[str, Any]]] = []

        async def op(row):
            sent.append(("send", row))
            return True, "username"

        ctx.ops = {"resend_alert": op}
        r = await bc.CommandRouter(ctx).dispatch("/resend 42")
        assert "أعيد إرسال" in r and sent and sent[0][1]["id"] == 42

        async def op_fail(row):
            return False, "http_403: Forbidden"

        ctx.ops = {"resend_alert": op_fail}
        r2 = await bc.CommandRouter(ctx).dispatch("/resend 42")
        assert "فشلت" in r2 and "403" in r2

        ctx.ops = {}
        r3 = await bc.CommandRouter(ctx).dispatch("/resend 42")
        assert "غير متصل" in r3

    @pytest.mark.asyncio
    async def test_testalert_via_ops(self):
        ctx = make_ctx()
        async def op():
            return True, "username"
        ctx.ops = {"send_test_alert": op}
        r = await bc.CommandRouter(ctx).dispatch("/testalert")
        assert "أُرسل" in r
        async def op_fail():
            return False, "no_target_chat"
        ctx.ops = {"send_test_alert": op_fail}
        r2 = await bc.CommandRouter(ctx).dispatch("/testalert")
        assert "فشل" in r2

    @pytest.mark.asyncio
    async def test_addadmin_removeadmin(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/addadmin 777001")
        assert "فُوّض" in r
        assert json.loads(db.settings[bc._EXTRA_ADMINS_KEY]) == [777001]
        r2 = await router.dispatch("/addadmin 8131176720")
        assert "المالك" in r2
        r3 = await router.dispatch("/removeadmin 777001")
        assert "أُزيل" in r3
        r4 = await router.dispatch("/removeadmin 8131176720")
        assert "لا يمكن" in r4

    @pytest.mark.asyncio
    async def test_setfilter_toggles(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/setfilter allowlist off")
        assert "off" in r
        r2 = await router.dispatch("/setfilter bogus off")
        assert "غير معروف" in r2
        r3 = await router.dispatch("/setfilter allowlist maybe")
        assert "on" in r3 and "off" in r3

    @pytest.mark.asyncio
    async def test_whitelist_add_remove(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r = await router.dispatch("/whitelist add sender 777")
        assert "أُضيف" in r
        r2 = await router.dispatch("/whitelist remove sender 777")
        assert "أُزيل" in r2

    @pytest.mark.asyncio
    async def test_testchannel(self):
        ab = FakeAlertBot(ok=True)
        r = await bc.CommandRouter(make_ctx(alert_bot=ab)).dispatch(
            "/testchannel -100123")
        assert "وصلت" in r and ab.calls[0][1] == -100123
        ab2 = FakeAlertBot(ok=False, reason="http_403: Forbidden")
        r2 = await bc.CommandRouter(make_ctx(alert_bot=ab2)).dispatch(
            "/testchannel -100123")
        assert "فشل" in r2 and "403" in r2

    @pytest.mark.asyncio
    async def test_report_records_and_forwards(self):
        db = FakeDB()
        ab = FakeAlertBot(ok=True)
        ctx = make_ctx(db, alert_bot=ab)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817})())
            r = await bc.handle_bot_command(ctx, 12345, "/report التنبيهات متأخرة")
        assert r[0] is True and "سُجّل" in r[1]
        assert any(n["ntype"] == "report" for n in db.notifications)
        assert ab.calls and ab.calls[0][1] == -1005786934817
        # بلا وصف → دليل الاستخدام
        r2 = await bc.CommandRouter(ctx).dispatch("/report")
        assert "الاستخدام" in r2

    @pytest.mark.asyncio
    async def test_restart_via_ops_or_fallback(self):
        ctx = make_ctx()
        async def op():
            return True, "restart scheduled"
        ctx.ops = {"request_restart": op}
        r = await bc.CommandRouter(ctx).dispatch("/restart")
        assert "أُجدولت" in r


# ═══════════════════════════════════════════════════════════════════════════
# 6) الصيانة — وضع + بوابة كاش
# ═══════════════════════════════════════════════════════════════════════════

class TestMaintenance:
    @pytest.mark.asyncio
    async def test_maintenance_toggle_roundtrip(self):
        db = FakeDB()
        router = bc.CommandRouter(make_ctx(db))
        r0 = await router.dispatch("/maintenance")
        assert "معطّل" in r0
        r1 = await router.dispatch("/maintenance on")
        assert "مفعّل" in r1 and "معطّل" not in r1
        assert await bc.get_maintenance_mode(db) is True
        r2 = await router.dispatch("/maintenance off")
        assert "معطّل" in r2
        assert await bc.get_maintenance_mode(db) is False

    @pytest.mark.asyncio
    async def test_gate_reads_db_with_ttl(self):
        db = FakeDB()
        gate = bc.MaintenanceGate(db, ttl=1.0)
        assert await gate.on() is False
        await bc.set_maintenance_mode(db, True)
        # الكاش يخفي التغيير حتى انتهاء TTL
        assert await gate.on() is False
        gate._until = 0.0  # فرض انتهاء الكاش
        assert await gate.on() is True

    @pytest.mark.asyncio
    async def test_gate_fail_open(self):
        class BoomDB:
            async def get_app_setting(self, key):
                raise RuntimeError("db down")
        gate = bc.MaintenanceGate(BoomDB(), ttl=1.0)
        assert await gate.on() is False  # فشل القراءة = مسار مفتوح

    @pytest.mark.asyncio
    async def test_maintenance_no_db_honest(self):
        ctx = bc.CommandContext(db=None)
        r = await bc.CommandRouter(ctx).dispatch("/maintenance on")
        assert "غير متاحة" in r


# ═══════════════════════════════════════════════════════════════════════════
# 7) الفشل-الأمان
# ═══════════════════════════════════════════════════════════════════════════

class TestFailSafety:
    @pytest.mark.asyncio
    async def test_handler_exception_becomes_honest_reply(self):
        class BoomDB:
            db_healthy = True
            async def get_stats(self):
                raise RuntimeError("boom")
        # معالج stats يلتقط استثناءه داخلياً ويرد رداً صادقاً باسم النوع
        r = await bc.CommandRouter(make_ctx(BoomDB())).dispatch("/stats")
        assert "فشل قراءة الإحصائيات" in r and "RuntimeError" in r
        # غلاف dispatch العام: معالج بلا التقاط داخلي يصبح رد خطأ صادق
        ctx = make_ctx()
        router = bc.CommandRouter(ctx)
        async def explode(args):
            raise RuntimeError("boom3")
        router._table["stats"] = explode
        r2 = await router.dispatch("/stats")
        assert "خطأ" in r2 and "RuntimeError" in r2

    @pytest.mark.asyncio
    async def test_non_command_hint(self):
        r = await bc.CommandRouter(make_ctx()).dispatch("رسالة عادية")
        assert "/help" in r

    @pytest.mark.asyncio
    async def test_html_escaped(self):
        db = FakeDB()
        await _seed_alert(db, 42, sender_display="<script>alert(1)</script>")
        r = await bc.CommandRouter(make_ctx(db)).dispatch("/alertinfo 42")
        assert "<script>" not in r and "&lt;script&gt;" in r

    @pytest.mark.asyncio
    async def test_router_cached_per_ctx(self):
        ctx = make_ctx()
        r1 = bc._router_for(ctx)
        r2 = bc._router_for(ctx)
        assert r1 is r2


# ═══════════════════════════════════════════════════════════════════════════
# 8) ربط alert_ui — النطاق والتسجيل
# ═══════════════════════════════════════════════════════════════════════════

class FakeUI:
    """غلاف خفيف فوق AlertBotClient بدون Telethon — نفس المنطق المعني."""

    def __init__(self) -> None:
        from alert_ui import AlertBotClient
        self.cls = AlertBotClient

    def make(self) -> Any:
        return self.cls(api_id=0, api_hash="", token=None, db=FakeDB())


class TestAlertUIWiring:
    def test_command_scope_private(self):
        ui = FakeUI().make()
        ev = type("E", (), {"is_private": True})()
        assert ui._command_scope_ok(ev) is True

    def test_command_scope_supervisors_channel(self):
        ui = FakeUI().make()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("config.CFG", type("C", (), {
                "SUPERVISORS_CHANNEL_ID": -1005786934817})())
            ev = type("E", (), {"is_private": False,
                                "chat_id": -1005786934817})()
            assert ui._command_scope_ok(ev) is True
            ev_members = type("E", (), {"is_private": False,
                                        "chat_id": -1009999999999})()
            assert ui._command_scope_ok(ev_members) is False

    @pytest.mark.asyncio
    async def test_handle_command_event_private_reply(self):
        ui = FakeUI().make()
        replies: List[str] = []

        class Ev:
            is_private = True
            sender_id = 8131176720
            raw_text = "/version"
            chat_id = 12345

            async def respond(self, text, **kw):
                replies.append(text)

        await ui._handle_command_event(Ev())
        assert replies and "20.2.1" in replies[0]

    @pytest.mark.asyncio
    async def test_handle_command_event_min_ctx_created(self):
        ui = FakeUI().make()
        assert ui.commands_ctx is None

        class Ev:
            is_private = True
            sender_id = 8131176720
            raw_text = "/about"
            chat_id = 12345

            async def respond(self, text, **kw):
                pass

        await ui._handle_command_event(Ev())
        assert ui.commands_ctx is not None
        assert ui.commands_ctx.alert_ui is ui

    @pytest.mark.asyncio
    async def test_command_menu_registers_via_telethon(self):
        """التسجيل عبر Telethon يستدعي SetBotCommands بنفس سجل المالك."""
        ui = FakeUI().make()
        calls: List[Tuple[str, Any]] = []

        class FakeTL:
            def __init__(self, client) -> None:
                self.client = client

            async def __call__(self, req) -> None:
                calls.append(("SetBotCommands", req))

        import telethon.tl as tl
        real_functions = tl.functions

        class FakeFunctionsNs:
            class bots:
                class SetBotCommandsRequest:  # noqa: N801
                    def __init__(self, **kw) -> None:
                        self.__dict__.update(kw)

        class FakeTypesNs:
            class BotCommand:
                def __init__(self, command="", description="") -> None:
                    self.command = command
                    self.description = description

            class BotCommandScopeDefault:
                pass

        ui.client = FakeTL(None)
        import sys
        mod = type(sys)("telethon_shim")
        mod.functions = FakeFunctionsNs
        mod.types = FakeTypesNs
        with pytest.MonkeyPatch.context() as mp:
            mp.setitem(sys.modules, "telethon.tl", mod)
            await ui._register_command_menu()
        assert len(calls) == 2  # default + ar
        req = calls[0][1]
        assert len(req.commands) == 50
        assert req.commands[0].command == "start"

    def test_alert_bot_register_commands_posts_menu(self):
        """مسار Bot API — setMyCommands بالسجل نفسه (default + ar)."""
        from alert_bot import AlertBot

        class RecordingBot(AlertBot):
            # enabled property على AlertBot — نسألها عبر تعريف صفّي
            enabled = True

            def __init__(self) -> None:
                self.token = "x"
                self.chat_id = -100
                self.timeout = 5
                self.max_retries = 1
                self.db = None
                self.calls: List[Tuple[str, Dict[str, Any]]] = []

            async def _post(self, method, payload):
                self.calls.append((method, payload))
                return 200, {"ok": True}

        async def run():
            bot = RecordingBot()
            ok = await bot.register_commands()
            return ok, bot

        ok, bot = asyncio.run(run())
        assert ok is True
        assert [m for m, _ in bot.calls] == ["setMyCommands", "setMyCommands"]
        langs = {p.get("language_code") for _, p in bot.calls}
        assert langs == {"", "ar"}
        assert len(bot.calls[0][1]["commands"]) == 50

    def test_alert_bot_register_commands_disabled(self):
        from alert_bot import AlertBot
        bot = AlertBot(token=None, chat_id=0)
        assert asyncio.run(bot.register_commands()) is False
