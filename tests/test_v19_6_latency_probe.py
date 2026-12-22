"""v19.6.0 — مجسات قياس المسار الحرج (رصد فقط، لا تغيير سلوك)."""

import asyncio
import socket
import time
from types import SimpleNamespace

import pytest

import latency_probe as lp


def test_reservoir_percentiles_not_average():
    r = lp.Reservoir(maxlen=1000)
    for v in range(1, 101):
        r.add(v)
    s = r.snapshot()
    assert s["n"] == 100 and s["count"] == 100
    assert s["p50"] == 51 and s["p95"] == 96 and s["p99"] == 100 and s["max"] == 100


def test_reservoir_ring_keeps_count():
    r = lp.Reservoir(maxlen=10)
    for v in range(50):
        r.add(v)
    s = r.snapshot()
    assert s["n"] == 10 and s["count"] == 50 and s["max"] == 49


def test_detect_accumulator_counts_outer_scan_only():
    lp.detect_begin()
    t_outer = lp.detect_enter()
    t_inner = lp.detect_enter()
    assert t_inner is None  # المتداخل لا يُحسب مرتين
    time.sleep(0.005)
    lp.detect_exit(t_inner)
    lp.detect_exit(t_outer)
    ms = lp.detect_end()
    assert 4.0 <= ms < 200.0
    # خارج نافذة التجميع: لا أثر ولا استثناء
    assert lp.detect_enter() is None


def test_tcp_rtt_on_real_socket_is_safe():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    c = socket.create_connection(srv.getsockname())
    a, _ = srv.accept()
    try:
        c.sendall(b"x")
        a.recv(1)
        v = lp.tcp_rtt_ms(c)
        assert v is None or (isinstance(v, float) and 0 <= v < 1000)
        assert lp.tcp_rtt_ms(None) is None
    finally:
        for s in (a, c, srv):
            s.close()


async def test_rx_stamp_marks_inner_updates_and_is_idempotent():
    client = SimpleNamespace(_updates_queue=asyncio.Queue())
    assert lp.install_rx_stamp(client) is True
    assert lp.install_rx_stamp(client) is False  # مرة واحدة لكل طابور
    inner = SimpleNamespace()
    container = SimpleNamespace(updates=[inner])
    t0 = time.time()
    client._updates_queue.put_nowait(container)
    got = await client._updates_queue.get()
    assert got is container
    assert t0 <= inner._br7_rx <= time.time()
    ev = SimpleNamespace(original_update=inner)
    assert lp.event_rx_ts(ev) == inner._br7_rx
    assert lp.event_rx_ts(SimpleNamespace(original_update=None)) is None


def test_http_finish_splits_network_and_telegram():
    lp.reset()
    d = {"t_start": 10.000, "t_sent": 10.002, "t_headers": 10.102, "t_done": 10.103,
         "rtt_ms": 95.0, "conn": "reused"}
    out = lp.http_finish(d, "sendMessage")
    assert out["conn"] == "reused" and out["conn_wait_ms"] == 0.0
    assert out["send_to_headers_ms"] == pytest.approx(100.0, abs=0.01)
    assert out["tg_server_est_ms"] == pytest.approx(5.0, abs=0.01)
    snap = lp.snapshot()
    assert snap["counters"]["net_conn_reused"] == 1
    assert "tg_server_est_ms" in snap["reservoirs_ms"]


def test_stage_latency_reports_percentiles_and_categories():
    import monitors as mon
    sl = mon.StageLatency()
    base = 1_000_000.0
    for i in range(20):
        data = {
            "msg_date_ts": base - 1.0,
            "_lat": {"rx": base, "recv": base + 0.002, "decided": base + 0.004,
                     "analyzed": base + 0.050, "http_start": base + 0.060,
                     "tg_ok": base + 0.160 + i / 1000.0},
            "_net": {"conn_wait_ms": 0.0, "tcp_rtt_ms": 95.0, "tg_server_est_ms": 4.0},
        }
        sl.record(data)
    snap = sl.snapshot()
    assert snap["samples"] == 20
    c1 = snap["cat1_receive_in_app"]
    assert set(c1) >= {"n", "p50", "p95", "p99", "max"}
    assert c1["p50"] == pytest.approx(2.0, abs=0.01)
    assert snap["cat4_recv_to_decided"]["p50"] == pytest.approx(2.0, abs=0.01)
    assert snap["cat5_handoff_to_send"]["p50"] == pytest.approx(10.0, abs=0.01)
    assert snap["cat6_network_wait"]["p50"] == pytest.approx(95.0, abs=0.01)
    assert snap["cat7_tg_accept"]["max"] == pytest.approx(119.0, abs=0.01)
    assert snap["cat8_e2e_msg_to_alert"]["p50"] >= 1160.0


async def test_analyzer_records_text_detect_decide():
    from filter_engine import EnhancedFilter
    lp.reset()
    flt = EnhancedFilter()
    await flt.analyze("ابي احد يساعدني في حل واجب الرياضيات اليوم")
    res = lp.snapshot()["reservoirs_ms"]
    for k in ("an_text_ms", "an_core_ms", "an_detect_ms", "an_decide_ms", "an_total_ms"):
        assert res.get(k, {}).get("n", 0) >= 1, k


async def test_alert_bot_post_traces_connection_and_rtt(monkeypatch):
    """خادم aiohttp محلي حقيقي: إشارات التتبع موجودة في الإصدار المثبت."""
    from aiohttp import web
    import alert_bot as ab

    async def handler(request):
        await request.json()
        return web.json_response({"ok": True, "result": {"message_id": 7}})

    app = web.Application()
    app.router.add_post("/bot{token}/{method}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setattr(ab, "BOT_API_BASE", f"http://127.0.0.1:{port}")
    bot = ab.AlertBot(token="123:ABC", chat_id=-1001234567890)
    try:
        lp.reset()
        st1, body1 = await bot._post("sendMessage", {"chat_id": 1, "text": "x"})
        first = dict(bot._last_http)
        st2, body2 = await bot._post("sendMessage", {"chat_id": 1, "text": "y"})
        second = dict(bot._last_http)
        assert st1 == 200 and body1["ok"] and st2 == 200
        assert first["conn"] == "new" and second["conn"] == "reused"
        assert first["conn_wait_ms"] > 0 and second["conn_wait_ms"] == 0.0
        assert "http_total_ms" in second and "send_to_headers_ms" in second
        assert second.get("tcp_rtt_ms") is None or second["tcp_rtt_ms"] >= 0
        cnt = lp.snapshot()["counters"]
        assert cnt.get("net_conn_new") == 1 and cnt.get("net_conn_reused") == 1
    finally:
        await bot.aclose()
        await runner.cleanup()


async def test_loop_lag_and_cpu_snapshot_are_safe():
    lp.reset()
    t = asyncio.ensure_future(lp.loop_lag_monitor(0.01))
    await asyncio.sleep(0.08)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass
    assert lp.snapshot()["reservoirs_ms"]["loop_lag_ms"]["n"] >= 3
    snap = lp.snapshot()
    assert "crypto_backend" in snap["env"] and "event_loop" in snap["env"]
    assert isinstance(snap["cpu"], dict)


async def test_selftest_runs_without_db_or_network():
    from filter_engine import EnhancedFilter
    from fast_gate import ensure_fast_gate
    flt = EnhancedFilter()
    ensure_fast_gate(flt)
    out = await lp.run_selftest(flt, burst=8, rounds=1, tag="unit")
    assert out["corpus"] > 10
    assert out["serial_ms"]["n"] == out["corpus"]
    assert out["burst_completion_ms"]["n"] == 8
    assert lp.snapshot()["selftest"]["unit"]["tag"] == "unit"


async def test_unstamped_live_event_lag_recorded_separately():
    """حدث حي بلا ختم مقبس (سد فجوات/UpdateShort*) يُعد ويُقاس تأخره من
    ختم الرسالة في مخزن منفصل، ولا يلوّث مخزن الدفع الحي."""
    import datetime
    import monitors

    lp.reset()
    mon = monitors.EnhancedAccountMonitor.__new__(monitors.EnhancedAccountMonitor)
    mon.account = {"name": "t"}
    md = datetime.datetime.fromtimestamp(time.time() - 3.0, tz=datetime.timezone.utc)
    ev = SimpleNamespace(original_update=SimpleNamespace(), out=True,
                         message=SimpleNamespace(date=md, id=1), chat_id=1)
    await mon._ingest_event(ev)
    snap = lp.snapshot()
    res = snap.get("reservoirs_ms") or {}
    assert (snap.get("counters") or {}).get("rx_unstamped") == 1
    assert "tg_stamp_to_rx_ms" not in res
    u = res.get("tg_stamp_to_handler_unstamped_ms") or {}
    assert u.get("n") == 1 and 2500 <= u.get("p50", 0) <= 10000
