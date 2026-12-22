"""
tests/test_v19_4_capture_engine.py — v19.4.0: إصلاحات تقرير محرك الالتقاط.

* سجل القرارات (decision_trace): عدّ بلا حلقة، حلقة بمقتطف، لقطة بلا نصوص.
* سجل المراجعة (review_registry): تسجيل/ترقية/انتهاء.
* بوابة الحدث المتأخر: يمر موسوماً _late بدل الإسقاط ضمن السقف.
* PersistentStringSession: حفظ/استعادة حالة التحديثات.
* antispam: تجاهل بمدة صلاحية.
* submit_bg_write: سقف المعلّق.
* B1/B2/B3/B7: فحوص هيكلية على monitors.
* القاموس: مصطلحات v19.4 موجودة وغير مكررة.
"""
from __future__ import annotations

import asyncio
import datetime
import inspect
import json
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg_set():
    """CFG مجمّد — تعديل مؤقت عبر object.__setattr__ واستعادة بعد الاختبار."""
    from config import CFG

    saved = {}

    def _set(name, value):
        if name not in saved:
            saved[name] = getattr(CFG, name, None)
        object.__setattr__(CFG, name, value)

    yield _set
    for k, v in saved.items():
        object.__setattr__(CFG, k, v)


# ══ decision_trace ═══════════════════════════════════════════════════════════

def test_decision_trace_counts_and_ring():
    from unified_alerts.decision_trace import DecisionTrace

    tr = DecisionTrace(size=60)
    data = {"chat_id": -1001, "message_id": 5, "sender_id": 9, "text": "x" * 200, "_late": True}
    tr.record("validate", "length", data, extra_note="a")
    tr.record("capture", "no_acceptance_term", data, ring=False)
    c = tr.counts()
    assert c["validate:length"] == 1
    assert c["capture:no_acceptance_term"] == 1
    recent = tr.recent(10)
    assert len(recent) == 1  # ring=False لا يدخل الحلقة
    e = recent[0]
    assert e["message_id"] == 5 and e["late"] is True
    assert len(e["text"]) == 80 and e["len"] == 200
    snap = tr.snapshot()
    assert snap["recorded"] == 2
    assert "text" not in json.dumps(snap)  # اللقطة العامة بلا نصوص


def test_decision_trace_never_raises():
    from unified_alerts.decision_trace import trace

    trace("x", "y", None)
    trace("x", "y", {"text": object()})  # نص غير صالح لا يرفع


# ══ review_registry ══════════════════════════════════════════════════════════

async def test_review_registry_promote_once():
    from unified_alerts.review_registry import ReviewRegistry

    reg = ReviewRegistry(ttl=60, max_entries=10)
    calls = []

    async def _send():
        calls.append(1)
        return True

    reg.register("h1", _send)
    assert "h1" in reg
    fn = reg.pop("h1")
    assert fn is not None and await fn() is True
    assert reg.pop("h1") is None  # لا ترقية مزدوجة
    assert calls == [1]
    assert reg.snapshot()["promoted"] == 1


def test_review_registry_ttl_and_cap():
    from unified_alerts.review_registry import ReviewRegistry

    reg = ReviewRegistry(ttl=0, max_entries=2)

    async def _s():
        return True

    reg.register("a", _s)
    time.sleep(0.01)
    assert reg.pop("a") is None
    reg2 = ReviewRegistry(ttl=3600, max_entries=2)
    for k in ("a", "b", "c"):
        reg2.register(k, _s)
    assert "a" not in reg2 and "c" in reg2


# ══ بوابة الحدث المتأخر ══════════════════════════════════════════════════════

def _gate_with(cfg_set, *, late: bool, late_max: int = 21600, limit: int = 1800):
    from unified_alerts.gate import UnifiedAlertGate

    cfg_set("MAX_EVENT_AGE_SECONDS", limit)
    cfg_set("LATE_EVENTS_ENABLED", late)
    cfg_set("LATE_EVENT_MAX_AGE_SECONDS", late_max)
    return UnifiedAlertGate()


def test_late_event_dropped_when_disabled(cfg_set):
    g = _gate_with(cfg_set, late=False)
    data = {"msg_date_ts": time.time() - 4000}
    d = g.evaluate_event(data, stage="pipeline")
    assert d.allowed is False
    assert not data.get("_late")


def test_late_event_allowed_and_marked(cfg_set):
    g = _gate_with(cfg_set, late=True)
    data = {"msg_date_ts": time.time() - 4000}
    d = g.evaluate_event(data, stage="pipeline")
    assert d.allowed is True and d.reason == "late_event"
    assert data["_late"] is True


def test_late_event_beyond_cap_still_dropped(cfg_set):
    g = _gate_with(cfg_set, late=True, late_max=3600)
    data = {"msg_date_ts": time.time() - 9000}
    assert g.evaluate_event(data, stage="pipeline").allowed is False


def test_late_capture_by_arrival(cfg_set):
    g = _gate_with(cfg_set, late=True)
    now = time.time()
    data = {"msg_date_ts": now - 5000, "timestamp": now}
    d = g.evaluate_event(data, stage="capture")
    assert d.allowed is True and d.reason == "late_by_arrival"
    assert data["_late"] is True


# ══ PersistentStringSession ══════════════════════════════════════════════════

def test_persistent_session_snapshot_roundtrip():
    from telethon.tl import types
    from session_state import PersistentStringSession, dumps_snapshot, loads_snapshot

    s = PersistentStringSession()
    assert s.br7_dirty is False
    st = types.updates.State(pts=111, qts=2, date=datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc),
                             seq=7, unread_count=0)
    s.set_update_state(0, st)
    s.set_update_state(123456, types.updates.State(pts=55, qts=0, date=datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc),
                                                   seq=0, unread_count=0))
    s._entities.add((-100123456, 999, "chan", None, "Chan"))
    s._entities.add((42, 1, "user", None, "U"))  # ليس قناة لها حالة → لا يُصدَّر
    assert s.br7_dirty is True
    raw = dumps_snapshot(s.export_snapshot())
    snap = loads_snapshot(raw)
    assert set(snap["states"]) == {"0", "123456"}
    assert [e[0] for e in snap["entities"]] == [-100123456]

    s2 = PersistentStringSession(snapshot=snap)
    assert s2.br7_loaded_states == 2
    assert s2.get_update_state(0).pts == 111
    assert s2.get_update_state(123456).pts == 55
    assert s2.br7_dirty is False


def test_persistent_session_bad_snapshot_is_safe():
    from session_state import PersistentStringSession, loads_snapshot

    assert loads_snapshot("{not json") is None
    assert loads_snapshot(None) is None
    s = PersistentStringSession(snapshot={"v": 999, "states": {"0": [1, 2, 3, 4]}})
    assert s.br7_loaded_states == 0


# ══ antispam TTL ═════════════════════════════════════════════════════════════

def test_antispam_ignore_ttl(cfg_set):
    import antispam

    cfg_set("ANTISPAM_IGNORE_TTL_DAYS", 0)
    assert antispam._ignore_value_for("2020-01-01 00:00:00") is True  # دائم (القديم)

    cfg_set("ANTISPAM_IGNORE_TTL_DAYS", 7)
    now = time.time()
    assert antispam._ignore_value_for("2020-01-01 00:00:00", now=now) is None  # منتهٍ
    exp = antispam._ignore_value_for(None, now=now)
    assert abs(exp - (now + 7 * 86400)) < 2
    fresh = datetime.datetime.fromtimestamp(now - 86400, tz=datetime.timezone.utc).replace(tzinfo=None)
    exp2 = antispam._ignore_value_for(fresh, now=now)
    assert exp2 and exp2 > now


def test_antispam_ignored_live_expiry():
    import antispam

    obj = antispam.AntiSpamEngine.__new__(antispam.AntiSpamEngine)
    obj._ignored = {1: True, 2: time.time() + 100, 3: time.time() - 1}
    obj.stats = {}
    assert obj._ignored_live(1) is True
    assert obj._ignored_live(2) is True
    assert obj._ignored_live(3) is False
    assert 3 not in obj._ignored
    assert obj.stats["ignore_expired"] == 1
    assert obj._ignored_live(4) is False


# ══ submit_bg_write ══════════════════════════════════════════════════════════

async def test_submit_bg_write_cap(db, cfg_set):
    cfg_set("BG_WRITE_MAX_PENDING", 2)
    gate = asyncio.Event()
    created = []

    async def _slow():
        await gate.wait()

    def _factory():
        created.append(1)
        return _slow()

    db.__dict__.pop("_bg_write_stats", None)
    assert db.submit_bg_write(_factory, kind="t") is True
    assert db.submit_bg_write(_factory, kind="t") is True
    assert db.submit_bg_write(_factory, kind="t") is False  # فوق السقف
    st = db.bg_write_stats()
    assert st["dropped"] == 1 and st["pending"] == 2
    gate.set()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if db.bg_write_stats()["pending"] == 0:
            break
    st = db.bg_write_stats()
    assert st["pending"] == 0 and st["done"] == 2
    assert len(created) == 2  # لا coroutine يتيم للمرفوضة


# ══ فحوص هيكلية على monitors (B1/B2/B3/B7) ═══════════════════════════════════

def _src(name):
    import monitors

    return inspect.getsource(getattr(monitors.EnhancedAccountMonitor, name))


def test_b1_dlq_retry_marked_recovered():
    s = _src("_dlq_reprocess")
    assert 'event_data["_recovered"] = 1' in s
    assert "return await self.process_event_from_queue" in s


def test_b2_rate_limit_pushes_alert_resend_payload():
    import monitors

    s = inspect.getsource(monitors)
    assert '_rl_payload["_dlq_kind"] = "alert_resend"' in s
    assert 'data["_defer_ack"] = True' in s


def test_b3_handler_locals_initialised():
    s = _src("_ingest_event")
    head = s[: s.index("try:")] if "try:" in s else s[:2000]
    assert "_event_queued = False" in head
    assert "event_data: Optional[Dict[str, Any]] = None" in head


def test_b7_early_dedup_released_on_failure():
    s = _src("_ingest_event")
    assert "_early_delivery_dedup.pop" in s


def test_process_event_from_queue_returns_bool():
    s = _src("process_event_from_queue")
    assert "return True" in s and "return False" in s


async def test_edited_handler_skips_outgoing_and_unedited():
    import monitors
    from types import SimpleNamespace

    mon = monitors.EnhancedAccountMonitor.__new__(monitors.EnhancedAccountMonitor)
    called = []

    async def _ingest(ev, *, source="live"):
        called.append(source)

    mon._ingest_event = _ingest
    mon.account = {"name": "t"}
    # رسالة صادرة
    await mon._handle_edited_event(SimpleNamespace(message=SimpleNamespace(text="x", edit_date=1), out=True))
    # غير معدّلة
    await mon._handle_edited_event(SimpleNamespace(message=SimpleNamespace(text="x", edit_date=None, date=None), out=False))
    # نص فارغ
    await mon._handle_edited_event(SimpleNamespace(message=SimpleNamespace(text="  ", edit_date=1), out=False))
    assert called == []


# ══ القاموس ══════════════════════════════════════════════════════════════════

def test_v19_4_keywords_present_and_unique():
    from filter_engine import EnhancedFilter

    kw = json.loads((ROOT / "keywords.json").read_text(encoding="utf-8"))
    ao = kw["academic_objects"]
    for grp in ("translation_transcription", "thesis_publishing", "school_admin_files", "cv_portfolio",
                "engineering", "data_analysis", "subjects_majors", "generic_ambiguous"):
        assert grp in ao and ao[grp]["terms"], grp
    assert ao["generic_ambiguous"]["_weight_hint"] < 0.5
    norm = EnhancedFilter._normalize_term if isinstance(
        inspect.getattr_static(EnhancedFilter, "_normalize_term"), staticmethod) else None
    flt = None
    if norm is None:
        flt = EnhancedFilter()
        norm = flt._normalize_term
    seen = {}
    dups = []
    for g, data in ao.items():
        if not isinstance(data, dict):
            continue
        for t in data.get("terms", []):
            n = norm(t)
            if n in seen and seen[n] != g:
                dups.append((t, seen[n], g))
            seen.setdefault(n, g)
    # المصطلحات الجديدة لا تكرر أي مصطلح موجود في مجموعة أخرى
    new_groups = {"translation_transcription", "thesis_publishing", "school_admin_files", "cv_portfolio",
                  "engineering", "data_analysis", "subjects_majors", "generic_ambiguous"}
    assert not [d for d in dups if d[2] in new_groups], dups[:10]
    for t in ("ملف إنجاز", "تفريغ محاضرات صوتية", "فحص التشابه", "بورتفوليو", "علم النفس"):
        assert norm(t) in seen


def test_dashboard_custom_keywords_get_new_base_terms():
    from dashboard.api import merge_base_keywords

    base = {"_meta": {"version": "16.1.0"},
            "academic_objects": {"a": {"_weight_hint": 1.0, "terms": ["x", "y"]},
                                 "new": {"_weight_hint": 0.5, "terms": ["z"]}}}
    custom = {"_meta": {"version": "16.0.0"},
              "academic_objects": {"a": {"_weight_hint": 1.0, "terms": ["x", "custom"]}}}
    out = merge_base_keywords(custom, base)
    assert out["academic_objects"]["a"]["terms"] == ["x", "custom", "y"]
    assert out["academic_objects"]["new"]["terms"] == ["z"]
    assert out["_meta"]["version"] == "16.1.0"
    assert custom["academic_objects"]["a"]["terms"] == ["x", "custom"]  # لا تعديل في المكان
    # نفس الإصدار → لا دمج (حذف المشرف يبقى محذوفاً)
    out["academic_objects"]["a"]["terms"].remove("y")
    again = merge_base_keywords(out, base)
    assert "y" not in again["academic_objects"]["a"]["terms"]


async def test_app_setting_long_value_not_truncated(db):
    big = json.dumps({"v": 1, "states": {str(i): [i, 0, 0.0, 0] for i in range(800)}})
    assert len(big) > 4000
    assert await db.set_app_setting("tg_state:t", big, max_len=400_000)
    raw = await db.get_app_setting("tg_state:t")
    assert json.loads(raw)["states"]["799"][0] == 799
    # الافتراضي باقٍ 4000 للإعدادات العادية
    assert await db.set_app_setting("plain", "x" * 5000)
    assert len(await db.get_app_setting("plain")) == 4000


async def test_queue_newest_first_within_priority(db, cfg_set):
    cfg_set("QUEUE_NEWEST_FIRST", True)
    old = await db.add_to_queue({"chat_id": -1, "message_id": 1, "text": "old"}, priority=8)
    await asyncio.sleep(1.1)
    new = await db.add_to_queue({"chat_id": -1, "message_id": 2, "text": "new"}, priority=8)
    low = await db.add_to_queue({"chat_id": -1, "message_id": 3, "text": "recovered"}, priority=6)
    rows = await db.pop_batch_from_queue(1)
    assert rows and rows[0]["_queue_id"] == new
    rows = await db.pop_batch_from_queue(5)
    ids = [r["_queue_id"] for r in rows]
    assert ids == [old, low]


class _StubDB:
    def __init__(self, allowed_sender=False):
        self.allowed_sender = allowed_sender

    async def is_feature_enabled(self, key):
        return key == "allowlist"

    async def is_sender_allowed(self, sid):
        return self.allowed_sender

    async def is_chat_allowed(self, cid):
        return False

    async def apply_rules(self, *a, **k):
        return None


def _pre_mon(db):
    import monitors
    from filter_engine import EnhancedFilter

    mon = monitors.EnhancedAccountMonitor.__new__(monitors.EnhancedAccountMonitor)
    mon.filter = EnhancedFilter()
    mon.db = db
    mon.account = {"name": "t"}
    stats = {}

    async def _inc(name, n=1):
        stats[name] = stats.get(name, 0) + n

    mon._inc_stat = _inc
    return mon, stats


async def test_pre_analyze_rejects_non_request(cfg_set):
    cfg_set("PRE_ANALYZE_AT_CAPTURE", True)
    cfg_set("ALLOWLIST_ENABLED", True)
    mon, stats = _pre_mon(_StubDB())
    ev = {"has_text": True, "text": "عرض خاص على الجوالات اليوم فقط", "sender_id": 5, "chat_id": -100}
    assert await mon._pre_analyze_reject(ev) is True
    assert stats.get("pre_analyze_rejected") == 1


async def test_pre_analyze_keeps_request(cfg_set):
    cfg_set("PRE_ANALYZE_AT_CAPTURE", True)
    mon, _ = _pre_mon(_StubDB())
    ev = {"has_text": True, "text": "ابي احد يساعدني بإنتاج فيديو باستخدام ai", "sender_id": 5, "chat_id": -100}
    assert await mon._pre_analyze_reject(ev) is False
    ev2 = {"has_text": True, "text": "ابغى احد يسوي لي ملف إنجاز المديرة", "sender_id": 5, "chat_id": -100}
    assert await mon._pre_analyze_reject(ev2) is False
    assert ev2["_pre_decision"] in ("accept", "review")


async def test_pre_analyze_respects_allowlist_and_flag(cfg_set):
    cfg_set("PRE_ANALYZE_AT_CAPTURE", True)
    cfg_set("ALLOWLIST_ENABLED", True)
    mon, _ = _pre_mon(_StubDB(allowed_sender=True))
    ev = {"has_text": True, "text": "عرض خاص على الجوالات اليوم فقط", "sender_id": 5, "chat_id": -100}
    assert await mon._pre_analyze_reject(ev) is False  # مسموح ⇒ للمسار الكامل
    cfg_set("PRE_ANALYZE_AT_CAPTURE", False)
    mon2, _ = _pre_mon(_StubDB())
    assert await mon2._pre_analyze_reject(dict(ev)) is False


async def test_await_capped_returns_at_cap_even_if_cancel_is_slow():
    import monitors

    done = []

    async def _slow_uncancellable():
        try:
            await asyncio.sleep(0.6)
        except asyncio.CancelledError:  # يحاكي استعلام DB لا يُلغى فوراً
            await asyncio.sleep(0.6)
            raise
        done.append(1)
        return "late"

    t0 = time.perf_counter()
    with pytest.raises(asyncio.TimeoutError):
        await monitors.EnhancedAccountMonitor._await_capped(_slow_uncancellable(), 0.1)
    assert time.perf_counter() - t0 < 0.35  # السقف حقيقي
    await asyncio.sleep(0.7)
    assert done == [1]  # المهمة أكملت خلفياً
    assert await monitors.EnhancedAccountMonitor._await_capped(asyncio.sleep(0, "ok"), 1.0) == "ok"
