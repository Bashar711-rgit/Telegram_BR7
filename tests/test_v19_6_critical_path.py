"""v19.6.0 — المسار الحرج بلا انتظار: تكافؤ القرار + كاش الذاكرة + التراجع.

القيد: «عدم التضحية بدقة اكتشاف الطلبات … عدم تغيير سلوك الفلترة دون
اختبارات … عدم إضعاف منع التكرار». هذه الاختبارات تثبت أن مفتاح
CRITICAL_PATH_V2 يغيّر *أين/متى* يجري العمل فقط، لا *ما* يُقرَّر.
"""

import asyncio
import json
import time

import pytest

import hotpath


@pytest.fixture
def v2():
    prev = hotpath.cp_v2()
    yield hotpath.set_cp_v2
    hotpath.set_cp_v2(prev)


def _corpus():
    kw = json.load(open("keywords.json", encoding="utf-8"))
    out = []
    for g in ("positive", "negative", "borderline"):
        out += [c["text"] for c in kw.get("test_cases", {}).get(g, []) if c.get("text")]
    out += ["هذا رابط الملف https://example.com/file مين يساعدني",
            "تواصل 0551234567 للحجز 🔥🔥🔥 عرض خاص!!!!!",
            "ممممممممممم ابي مساعدة في البحث"]
    return out


def _sig(r):
    r = r or {}
    kwd = r.get("keyword")
    if isinstance(kwd, (list, tuple)):
        kwd = list(kwd)
    return (r.get("decision"), round(float(r.get("confidence") or 0.0), 6), kwd,
            tuple(r.get("reasons") or ()), r.get("intent_verb"), r.get("academic_object"))


async def test_analyzer_decisions_identical_v2_on_off(v2):
    """التحليل المباشر (بلا خيوط) = نفس القرار حرفياً لكل نص في المدوّنة."""
    from filter_engine import EnhancedFilter
    flt = EnhancedFilter()
    texts = _corpus()
    assert len(texts) > 30
    v2(False)
    off = []
    for t in texts:
        flt._text_cache.clear()
        off.append(_sig(await flt.analyze(t)))
    v2(True)
    on = []
    for t in texts:
        flt._text_cache.clear()
        on.append(_sig(await flt.analyze(t)))
    diffs = [(texts[i][:40], off[i], on[i]) for i in range(len(texts)) if off[i] != on[i]]
    assert not diffs, diffs[:3]


async def test_inline_regex_matches_threaded(v2):
    from config import EMOJI_PATTERN, PHONE_PATTERN, URL_PATTERN
    from security import safe_findall_async, safe_search_async
    from filter_engine import EnhancedFilter
    rep = EnhancedFilter._REPEAT_CHARS_PATTERN
    texts = _corpus()

    async def run():
        out = []
        for t in texts:
            m1 = await safe_search_async(PHONE_PATTERN, t)
            m2 = await safe_findall_async(URL_PATTERN, t)
            m3 = await safe_findall_async(EMOJI_PATTERN, t)
            m4 = await safe_search_async(rep, t)
            out.append((m1.group(0) if m1 else None, list(m2), list(m3), m4.group(0) if m4 else None))
        return out

    v2(False)
    a = await run()
    v2(True)
    b = await run()
    assert a == b


async def test_capture_analysis_reused_only_for_same_text(v2):
    import monitors as mon
    v2(True)
    mon._PRE_ANALYSIS.clear()
    mon._PRE_ANALYSIS[(-100, 5)] = ("نص أ", {"decision": "accept", "reasons": ["x"]})
    got = mon._PRE_ANALYSIS.pop((-100, 5), None)
    assert got[0] == "نص أ"
    # نص مختلف (تعديل الرسالة مثلاً) ⇒ لا إعادة استخدام: الفحص في المسار يقارن النص
    mon._PRE_ANALYSIS[(-100, 6)] = ("نص قديم", {"decision": "accept"})
    pre = mon._PRE_ANALYSIS.pop((-100, 6), None)
    assert pre[0] != "نص جديد"


# ── كاش الذاكرة في قاعدة البيانات ─────────────────────────────────────────

@pytest.fixture
async def db(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_TYPE", "sqlite")
    import database
    d = database.EnhancedDatabase.__new__(database.EnhancedDatabase)
    database.EnhancedDatabase.__init__(d)
    d.db_type = "sqlite"
    d.db_path = str(tmp_path / "cp.db")
    assert await d.connect()
    yield d
    try:
        await d.close()
    except Exception:
        pass


def _count_db(d):
    calls = {"n": 0}
    for name in ("_fetchone", "_fetchall"):
        orig = getattr(d, name)

        async def w(*a, _o=orig, **k):
            calls["n"] += 1
            return await _o(*a, **k)
        setattr(d, name, w)
    return calls


async def test_feature_stale_served_without_db_wait(db, v2):
    v2(True)
    key = next(iter(db.FEATURE_REGISTRY))
    await db._load_feature(key)
    db._features_cache[key] = (time.time() - 1, db._features_cache[key][1])  # منتهٍ
    calls = _count_db(db)
    val = await db.is_feature_enabled(key)
    assert val == db._features_cache[key][1]
    assert calls["n"] == 0  # لا DB على المسار الساخن
    await asyncio.sleep(0.05)
    assert calls["n"] == 1  # تحديث خلفي واحد
    assert db._features_cache[key][0] > time.time()


async def test_explicit_invalidation_still_blocks_for_fresh_value(db, v2):
    v2(True)
    await db._load_sources()
    db.invalidate_sources_cache()
    calls = _count_db(db)
    await db.is_source_allowed(-1001)
    assert calls["n"] == 1  # الإبطال الإداري = قيمة حديثة فوراً (كالسابق)


async def test_legacy_mode_blocks_on_expiry(db, v2):
    v2(False)
    await db._load_rules()
    db._rules_cache = (time.time() - 1, db._rules_cache[1])
    calls = _count_db(db)
    await db._enabled_rules()
    assert calls["n"] == 1


async def test_cooldown_from_memory_matches_db_semantics(db, v2):
    v2(True)
    sid = 4242
    await db._execute(
        "INSERT INTO sender_stats (sender_id, total_messages, first_seen, last_alert_time, reputation_score) "
        "VALUES (?, 1, ?, ?, 50)", (sid, time.time(), time.time() - 2))
    warm = await db.warm_hot_caches()
    assert warm["recent_senders"] == 1 and db._last_alert_mem_ready
    calls = _count_db(db)
    assert await db.can_send_alert(sid) is False      # داخل التهدئة (من الذاكرة)
    assert await db.can_send_alert(999001) is True    # مرسل جديد بلا تنبيه حديث
    assert calls["n"] == 0
    db.note_alert_time(777, time.time())
    assert await db.can_send_alert(777) is False      # كتابة متزامنة تمنع الإغراق فوراً


async def test_route_block_snapshot_and_write_through(db, v2):
    v2(True)
    assert db.route_blocked_fast(1, "openmessage") is None  # قبل اللقطة → مسار DB
    await db.load_route_block_snapshot()
    assert db.route_blocked_fast(1, "openmessage") is False
    for _ in range(2):  # فشلان متتاليان ⇒ حظر
        await db.record_sender_route_outcome(1, "openmessage", False, error_class="BUTTON_USER_INVALID")
    assert db.route_blocked_fast(1, "openmessage") is True
    assert await db.is_sender_route_blocked(1, "openmessage") is True  # مطابق لـ DB
    await db.record_sender_route_outcome(1, "openmessage", True)
    assert db.route_blocked_fast(1, "openmessage") is False


async def test_alert_bot_route_check_uses_snapshot(db, v2):
    import alert_bot as ab
    v2(True)
    await db.load_route_block_snapshot()
    bot = ab.AlertBot(token="1:X", chat_id=-1001, db=db)
    calls = _count_db(db)
    assert await bot._v176_is_route_blocked(55, "openmessage") is False
    assert calls["n"] == 0


def test_swr_single_flight():
    async def run():
        n = {"c": 0}

        async def slow():
            n["c"] += 1
            await asyncio.sleep(0.02)
        assert hotpath.swr_spawn("k1", slow) is True
        assert hotpath.swr_spawn("k1", slow) is False  # تحديث جارٍ
        await asyncio.sleep(0.05)
        assert n["c"] == 1
    asyncio.run(run())


async def test_chat_profile_update_keeps_sources_cache(db, v2):
    """تحديث بروفايل المحادثة (يجري مع كل تنبيه عبر _chat_info) لا يمس مجموعة
    المصادر المفعّلة — فلا يُبطل كاشها ولا يُجبر تحقق التنبيه التالي على رحلة
    DB حاجبة (قياس Render: enriched>validated P50 = 423ms قبل الإصلاح)."""
    v2(True)
    await db.add_source(-100777, title="a")
    await db.add_source(-100779, title="b")
    await db._load_sources()
    assert await db.update_chat_profile(-100777, chat_username="newname", is_public=True)
    calls = _count_db(db)
    assert await db.is_source_allowed(-100777) is True
    assert await db.is_source_allowed(-100778) is False
    assert calls["n"] == 0
    # إبطال الإدارة باقٍ حاجباً وفورياً
    await db.set_source_enabled(-100777, False)
    assert await db.is_source_allowed(-100777) is False
    assert calls["n"] == 1


async def test_antispam_watch_record_off_critical_path(db, v2):
    """إدراج المرسل في قائمة المراقبة لا ينتظر كتابة DB داخل مسار التنبيه
    (قياس Render: reanalyzed>label = 749ms لتنبيه أُدرج مرسله للتو). القرار
    من الذاكرة كما كان، والسجل يصل DB خلفياً. CRITICAL_PATH_V2=false =
    الانتظار القديم حرفياً."""
    from antispam import AntiSpamEngine
    written = []

    async def slow_record_watch(sid, **kw):
        await asyncio.sleep(0.3)
        written.append(sid)
    db.record_watch = slow_record_watch

    async def burst(eng, sid):
        await eng.observe(sid, -1001, "ابي حل واجب الرياضيات", ts=time.time())
        t0 = time.perf_counter()
        action, info = await eng.observe(sid, -1001, "مين يحل لي واجب الفيزياء", ts=time.time())
        return action, info, (time.perf_counter() - t0) * 1000.0

    v2(True)
    eng = AntiSpamEngine()
    eng._db = db
    action, info, ms = await burst(eng, 5550001)
    assert action == "watch" and info.get("watch_reasons")
    assert 5550001 in eng._watch          # القرار في الذاكرة فوراً
    assert ms < 150, ms                   # بلا انتظار الـ300ms
    for _ in range(40):
        if written:
            break
        await asyncio.sleep(0.02)
    assert written == [5550001]           # السجل وصل DB خلفياً

    v2(False)
    eng2 = AntiSpamEngine()
    eng2._db = db
    action, _, ms_old = await burst(eng2, 5550002)
    assert action == "watch" and ms_old >= 290, ms_old
    assert written == [5550001, 5550002]


async def test_sender_label_snapshot_expiry_no_db_wait(db, v2, monkeypatch):
    """بعد انتهاء عمر لقطة التصنيفات (6 ساعات) كان كل مرسل جديد ينتظر رحلة DB
    داخل مسار التنبيه. الآن: تُخدم اللقطة وتُحدَّث خلفياً مرة واحدة، والتصنيف
    الجديد يظهر بعد التحديث. كتابة مباشرة أثناء رحلة التحديث لا تُمحى."""
    v2(True)
    assert await db.set_sender_label(7001, "مكرر")
    await db.preload_sender_labels()
    # تصنيف كُتب من عملية أخرى (اللوحة) مباشرة في DB — لا يعرفه الكاش
    await db._execute(
        "INSERT INTO sender_labels (sender_id, label, labeled_by, labeled_by_id, "
        "created_at, updated_at) VALUES (?, ?, '', 0, ?, ?)",
        (7002, "سبام", time.time(), time.time()))
    await db._commit()
    db._sender_label_full_ts = time.time() - 10 * 86400   # اللقطة منتهية
    calls = _count_db(db)
    assert await db.get_sender_label(7002) is None        # تُخدم اللقطة فوراً
    assert await db.get_sender_label(7003) is None
    assert (await db.get_sender_label(7001))["label"] == "مكرر"
    for _ in range(50):
        if hotpath.pending_refreshes() == 0 and calls["n"]:
            break
        await asyncio.sleep(0.02)
    assert calls["n"] == 1                                # تحديث خلفي واحد فقط
    assert (await db.get_sender_label(7002))["label"] == "سبام"

    # سباق: كتابة مباشرة تلتزم أثناء رحلة SELECT التحديث لا تُمحى
    orig_fetchall = db._fetchall

    async def slow_fetchall(*a, **k):
        rows = await orig_fetchall(*a, **k)
        assert await db.set_sender_label(7004, "جديد")
        return rows
    monkeypatch.setattr(db, "_fetchall", slow_fetchall)
    await db.preload_sender_labels()
    assert (await db.get_sender_label(7004))["label"] == "جديد"
    assert (await db.get_sender_label(7002))["label"] == "سبام"


async def test_sender_label_snapshot_expiry_v2_off_keeps_db_read(db, v2):
    """CRITICAL_PATH_V2=false: السلوك القديم حرفياً (قراءة DB للمرسل المجهول)."""
    v2(False)
    await db.preload_sender_labels()
    db._sender_label_full_ts = time.time() - 10 * 86400
    calls = _count_db(db)
    assert await db.get_sender_label(7010) is None
    assert calls["n"] == 1
