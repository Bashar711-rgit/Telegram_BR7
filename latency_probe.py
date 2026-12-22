"""v19.6.0 — قياس زمن المسار الحرج (للرصد فقط — لا يغيّر أي سلوك).

يوفّر لكل مرحلة P50/P95/P99/Max (لا المتوسط) عبر خزانات حلقية محدودة:

* استلام الحدث داخل التطبيق: ختم لحظة وصول التحديث من مقبس Telethon
  (``_updates_queue.put_nowait`` بعد فك التشفير) حتى دخول معالجنا.
* تحليل النص / اكتشاف الطلب / قرار القبول داخل المحلل.
* تأخر حلقة الأحداث، توقفات جامع القمامة، خنق CPU من cgroup.
* تفصيل طلب الإرسال لـ Bot API: انتظار الاتصال، RTT من نواة TCP
  (TCP_INFO)، زمن معالجة Telegram المقدّر، الزمن الكلي.

كل دالة هنا فشل-آمن: أي خطأ يُبتلع ولا يمس مسار التنبيه.
"""

from __future__ import annotations

import asyncio
import gc
import os
import socket
import struct
import threading
import time
from collections import deque
from typing import Any, Dict, Optional

# ───────────────────────── خزانات المئينات ─────────────────────────


class Reservoir:
    """آخر ``maxlen`` قيمة (ms) + العدّ الكلي — مئينات حقيقية لا متوسط."""

    __slots__ = ("_buf", "count")

    def __init__(self, maxlen: int = 2000) -> None:
        self._buf: "deque[float]" = deque(maxlen=maxlen)
        self.count = 0

    def add(self, value_ms: float) -> None:
        self._buf.append(float(value_ms))
        self.count += 1

    def snapshot(self) -> Dict[str, Any]:
        vals = sorted(self._buf)
        n = len(vals)
        if not n:
            return {"n": 0, "count": self.count}

        def q(p: float) -> float:
            return round(vals[min(n - 1, int(p * n))], 3)

        return {"n": n, "count": self.count, "p50": q(0.50), "p95": q(0.95),
                "p99": q(0.99), "max": round(vals[-1], 3)}


_RES: Dict[str, Reservoir] = {}
_CNT: Dict[str, int] = {}
_RES_LOCK = threading.Lock()


def rec(name: str, value_ms: Optional[float], maxlen: int = 2000) -> None:
    if value_ms is None:
        return
    try:
        r = _RES.get(name)
        if r is None:
            with _RES_LOCK:
                r = _RES.get(name)
                if r is None:
                    r = _RES[name] = Reservoir(maxlen)
        r.add(value_ms)
    except Exception:
        pass


def inc(name: str, delta: int = 1) -> None:
    try:
        _CNT[name] = _CNT.get(name, 0) + delta
    except Exception:
        pass


def reset() -> None:
    """للاختبارات فقط."""
    _RES.clear()
    _CNT.clear()


# ───────────────────── المحلل: اكتشاف مقابل قرار ─────────────────────
# مجمّع لكل خيط: زمن مسح القواميس (WeightedTrie.search_all + fuzzy) داخل
# _analyze_core_sync — الباقي من زمن النواة = منطق القرار (تسجيل/عتبات).
_TLS = threading.local()


def detect_begin() -> None:
    _TLS.acc = 0.0
    _TLS.depth = 0


def detect_enter() -> Optional[float]:
    try:
        d = getattr(_TLS, "depth", None)
        if d is None:
            return None
        _TLS.depth = d + 1
        return time.perf_counter() if d == 0 else None
    except Exception:
        return None


def detect_exit(t0: Optional[float]) -> None:
    try:
        d = getattr(_TLS, "depth", None)
        if d is None:
            return
        _TLS.depth = max(0, d - 1)
        if t0 is not None:
            _TLS.acc = getattr(_TLS, "acc", 0.0) + (time.perf_counter() - t0)
    except Exception:
        pass


def detect_end() -> float:
    """يعيد زمن الاكتشاف (ms) ويوقف التجميع لهذا الخيط."""
    try:
        acc = float(getattr(_TLS, "acc", 0.0) or 0.0)
    except Exception:
        acc = 0.0
    _TLS.depth = None
    _TLS.acc = 0.0
    return acc * 1000.0


# ───────────────────────── حلقة الأحداث / GC ─────────────────────────


async def loop_lag_monitor(interval_s: float = 0.1) -> None:
    """تأخر الحلقة = التجاوز فوق مدة النوم المطلوبة (يشمل خنق CPU)."""
    loop = asyncio.get_running_loop()
    while True:
        t0 = loop.time()
        await asyncio.sleep(interval_s)
        lag = (loop.time() - t0 - interval_s) * 1000.0
        rec("loop_lag_ms", max(0.0, lag), maxlen=6000)


_gc_t0: Dict[int, float] = {}


def _gc_cb(phase: str, info: Dict[str, Any]) -> None:
    try:
        gen = int(info.get("generation", -1))
        if phase == "start":
            _gc_t0[gen] = time.perf_counter()
        else:
            t0 = _gc_t0.pop(gen, None)
            if t0 is not None:
                rec(f"gc_gen{gen}_pause_ms", (time.perf_counter() - t0) * 1000.0, maxlen=1000)
    except Exception:
        pass


def install_gc_probe() -> None:
    try:
        if _gc_cb not in gc.callbacks:
            gc.callbacks.append(_gc_cb)
    except Exception:
        pass


# ───────────────────────── خنق CPU (cgroup) ─────────────────────────

_CPU_PATHS = ("/sys/fs/cgroup/cpu.stat", "/sys/fs/cgroup/cpu/cpu.stat",
              "/sys/fs/cgroup/cpu,cpuacct/cpu.stat")


def read_cpu_stat() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for p in _CPU_PATHS:
        try:
            with open(p, "r") as f:
                for line in f:
                    k, _, v = line.strip().partition(" ")
                    if v.isdigit():
                        out[k] = int(v)
            out["_path"] = p
            break
        except Exception:
            continue
    try:
        with open("/sys/fs/cgroup/cpu.max", "r") as f:
            q, _, per = f.read().strip().partition(" ")
            out["quota_us"] = None if q == "max" else int(q)
            out["period_us"] = int(per or 100000)
    except Exception:
        try:
            with open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us") as f:
                q = int(f.read().strip())
            with open("/sys/fs/cgroup/cpu/cpu.cfs_period_us") as f:
                per = int(f.read().strip())
            out["quota_us"] = None if q < 0 else q
            out["period_us"] = per
        except Exception:
            pass
    return out


_cpu_state: Dict[str, Any] = {"windows": deque(maxlen=60), "boot": None}


async def cpu_sampler(interval_s: float = 10.0) -> None:
    prev = read_cpu_stat()
    _cpu_state["boot"] = prev
    prev_proc = time.process_time()
    prev_t = time.monotonic()
    while True:
        await asyncio.sleep(interval_s)
        cur = read_cpu_stat()
        proc = time.process_time()
        now = time.monotonic()
        try:
            dt = max(1e-6, now - prev_t)
            w: Dict[str, Any] = {"cpu_used": round((proc - prev_proc) / dt, 4)}
            if "nr_periods" in cur and "nr_periods" in prev:
                dp = cur["nr_periods"] - prev["nr_periods"]
                dthr = cur.get("nr_throttled", 0) - prev.get("nr_throttled", 0)
                if "throttled_usec" in cur:
                    dus = cur["throttled_usec"] - prev.get("throttled_usec", 0)
                else:
                    dus = (cur.get("throttled_time", 0) - prev.get("throttled_time", 0)) / 1000.0
                w["throttled_pct_of_periods"] = round(100.0 * dthr / dp, 2) if dp > 0 else 0.0
                w["throttled_ms"] = round(dus / 1000.0, 1)
                rec("cpu_throttled_ms_per_window", w["throttled_ms"], maxlen=360)
            rec("cpu_used_cores", w["cpu_used"] * 1000.0, maxlen=360)  # ملّي-نواة
            _cpu_state["windows"].append(w)
        except Exception:
            pass
        prev, prev_proc, prev_t = cur, proc, now


def cpu_snapshot() -> Dict[str, Any]:
    cur = read_cpu_stat()
    out: Dict[str, Any] = {"quota_cores": None}
    try:
        if cur.get("quota_us") and cur.get("period_us"):
            out["quota_cores"] = round(cur["quota_us"] / cur["period_us"], 3)
        boot = _cpu_state.get("boot") or {}
        if "nr_periods" in cur and "nr_periods" in boot:
            dp = cur["nr_periods"] - boot["nr_periods"]
            dthr = cur.get("nr_throttled", 0) - boot.get("nr_throttled", 0)
            out["since_boot_throttled_pct_of_periods"] = round(100.0 * dthr / dp, 2) if dp > 0 else 0.0
            if "throttled_usec" in cur:
                out["since_boot_throttled_s"] = round(
                    (cur["throttled_usec"] - boot.get("throttled_usec", 0)) / 1e6, 2)
        out["cgroup_stat"] = cur.get("_path")
        ws = list(_cpu_state["windows"])[-6:]
        out["last_windows_10s"] = ws
    except Exception:
        pass
    return out


# ───────────────────────── بيئة التشغيل ─────────────────────────


def crypto_backend() -> str:
    try:
        from telethon.crypto import aes as _aes
        if getattr(_aes, "cryptg", None) is not None:
            return "cryptg"
        from telethon.crypto import libssl as _ls
        if getattr(_ls, "encrypt_ige", None) and getattr(_ls, "decrypt_ige", None):
            return "libssl"
        return "pyaes(pure-python)"
    except Exception as e:  # noqa: BLE001
        return f"unknown:{type(e).__name__}"


def loop_impl() -> str:
    try:
        loop = asyncio.get_running_loop()
        return f"{type(loop).__module__}.{type(loop).__name__}"
    except Exception:
        return "unknown"


# ───────────────────────── TCP RTT (TCP_INFO) ─────────────────────────

_TCP_INFO = getattr(socket, "TCP_INFO", 11)


def tcp_rtt_ms(sock: Any) -> Optional[float]:
    """RTT المصقول من النواة (tcpi_rtt، ميكروثانية) — Linux فقط."""
    try:
        if sock is None:
            return None
        raw = sock.getsockopt(socket.IPPROTO_TCP, _TCP_INFO, 104)
        if not raw or len(raw) < 76:
            return None
        rtt_us = struct.unpack_from("I", raw, 68)[0]
        return round(rtt_us / 1000.0, 3) if rtt_us else None
    except Exception:
        return None


# ───────────────────── تتبع aiohttp لطلب الإرسال ─────────────────────


def make_aiohttp_trace() -> Any:
    try:
        import aiohttp
    except Exception:
        return None
    tc = aiohttp.TraceConfig()

    def _ctx(params_ctx: Any) -> Optional[Dict[str, Any]]:
        d = getattr(params_ctx, "trace_request_ctx", None)
        return d if isinstance(d, dict) else None

    async def on_request_start(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None:
            d["t_start"] = time.perf_counter()

    async def on_connection_queued_start(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None:
            d["t_q0"] = time.perf_counter()

    async def on_connection_queued_end(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None and "t_q0" in d:
            d["queued_ms"] = (time.perf_counter() - d["t_q0"]) * 1000.0

    async def on_connection_create_start(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None:
            d["t_c0"] = time.perf_counter()

    async def on_connection_create_end(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None and "t_c0" in d:
            d["connect_ms"] = (time.perf_counter() - d["t_c0"]) * 1000.0
            d["conn"] = "new"

    async def on_connection_reuseconn(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None:
            d["conn"] = "reused"

    async def on_request_chunk_sent(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None:
            d["t_sent"] = time.perf_counter()

    async def on_request_end(session, ctx, params):  # noqa: ANN001
        d = _ctx(ctx)
        if d is not None:
            d["t_headers"] = time.perf_counter()

    tc.on_request_start.append(on_request_start)
    tc.on_connection_queued_start.append(on_connection_queued_start)
    tc.on_connection_queued_end.append(on_connection_queued_end)
    tc.on_connection_create_start.append(on_connection_create_start)
    tc.on_connection_create_end.append(on_connection_create_end)
    tc.on_connection_reuseconn.append(on_connection_reuseconn)
    tc.on_request_chunk_sent.append(on_request_chunk_sent)
    tc.on_request_end.append(on_request_end)
    return tc


def http_finish(d: Dict[str, Any], method: str = "") -> Dict[str, Any]:
    """يحوّل أختام الطلب إلى مكوّنات (ms) ويسجلها في الخزانات."""
    out: Dict[str, Any] = {}
    try:
        t_start = d.get("t_start")
        t_sent = d.get("t_sent")
        t_hdr = d.get("t_headers")
        t_done = d.get("t_done")
        conn_wait = float(d.get("queued_ms", 0.0)) + float(d.get("connect_ms", 0.0))
        out["conn"] = d.get("conn") or "unknown"
        out["conn_wait_ms"] = round(conn_wait, 3)
        if t_start and t_hdr:
            out["http_total_ms"] = round((t_hdr - t_start) * 1000.0, 3)
        if t_sent and t_hdr:
            out["send_to_headers_ms"] = round((t_hdr - t_sent) * 1000.0, 3)
        if t_hdr and t_done:
            out["body_read_ms"] = round((t_done - t_hdr) * 1000.0, 3)
        rtt = d.get("rtt_ms")
        if rtt is not None:
            out["tcp_rtt_ms"] = rtt
            if "send_to_headers_ms" in out:
                out["tg_server_est_ms"] = round(max(0.0, out["send_to_headers_ms"] - rtt), 3)
        if method == "sendMessage":
            rec("net_conn_wait_ms", out["conn_wait_ms"], maxlen=1000)
            if out.get("conn") == "new":
                inc("net_conn_new")
            elif out.get("conn") == "reused":
                inc("net_conn_reused")
            for k_src, k_dst in (("tcp_rtt_ms", "net_tcp_rtt_ms"),
                                 ("send_to_headers_ms", "tg_send_to_headers_ms"),
                                 ("tg_server_est_ms", "tg_server_est_ms"),
                                 ("http_total_ms", "tg_http_total_ms")):
                if k_src in out:
                    rec(k_dst, out[k_src], maxlen=1000)
    except Exception:
        pass
    return out


# ───────────────────── ختم الاستلام داخل Telethon ─────────────────────


def install_rx_stamp(client: Any) -> bool:
    """يختم كل تحديث بلحظة وصوله من المقبس (``_br7_rx``، time.time()).

    نقطة التثبيت: ``client._updates_queue.put_nowait`` — يستدعيها
    MTProtoSender فور فك التشفير والتحليل. التحديثات القادمة من
    getDifference (سد الفجوات) لا تمر بها — تُعد «بلا ختم» (مؤشر مفيد).
    """
    try:
        q = getattr(client, "_updates_queue", None)
        if q is None or getattr(q, "_br7_rx_wrapped", False):
            return False
        orig = q.put_nowait

        def put_nowait(item: Any, _orig: Any = orig) -> Any:
            try:
                t = time.time()
                try:
                    item._br7_rx = t
                except Exception:
                    pass
                ups = getattr(item, "updates", None)
                if ups:
                    for u in ups:
                        try:
                            u._br7_rx = t
                        except Exception:
                            pass
                else:
                    u = getattr(item, "update", None)
                    if u is not None:
                        try:
                            u._br7_rx = t
                        except Exception:
                            pass
            except Exception:
                pass
            return _orig(item)

        q.put_nowait = put_nowait
        q._br7_rx_wrapped = True
        return True
    except Exception:
        return False


def event_rx_ts(event: Any) -> Optional[float]:
    try:
        u = getattr(event, "original_update", None)
        t = getattr(u, "_br7_rx", None)
        return float(t) if t else None
    except Exception:
        return None


# ───────────────────────── اللقطة الموحدة ─────────────────────────


def _cp_flag() -> Any:
    try:
        import hotpath as _hp
        return _hp.cp_v2()
    except Exception:
        return None


def snapshot() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        out["env"] = {
            "crypto_backend": crypto_backend(),
            "event_loop": loop_impl(),
            "gc_threshold": list(gc.get_threshold()),
            "gc_frozen": gc.get_freeze_count() if hasattr(gc, "get_freeze_count") else None,
            "pid_threads": threading.active_count(),
            "critical_path_v2": _cp_flag(),
        }
        out["cpu"] = cpu_snapshot()
        out["reservoirs_ms"] = {k: r.snapshot() for k, r in sorted(_RES.items())}
        out["counters"] = dict(sorted(_CNT.items()))
        if _SELFTEST:
            out["selftest"] = selftest_snapshot()
    except Exception:
        pass
    return out


# ───────────────── اختبار حمل اصطناعي آمن (بلا DB وبلا إرسال) ─────────────────

_SELFTEST: Dict[str, Any] = {}


def _selftest_corpus() -> list:
    import json as _json
    texts: list = []
    try:
        with open("keywords.json", encoding="utf-8") as f:
            kw = _json.load(f)
        for g in ("positive", "negative", "borderline"):
            texts += [str(c.get("text") or "") for c in kw.get("test_cases", {}).get(g, [])]
    except Exception:
        pass
    return [t for t in texts if t]


async def _capture_decision(filter_obj: Any, text: str, *, inline: bool) -> str:
    """مسار قرار الالتقاط نفسه: سياسة الطول → FastGate → المحلل الكامل."""
    from unified_alerts.filter_policy import FilterPolicy as _FP
    v = _FP.check(text)
    if not v.ok:
        return "length"
    try:
        from fast_gate import get_fast_gate
        fg = get_fast_gate()
    except Exception:
        fg = None
    if fg is not None:
        if inline:
            verdict, _ = fg.evaluate(v.stripped_text)
        else:
            verdict, _ = await asyncio.to_thread(fg.evaluate, v.stripped_text)
        if verdict == "reject":
            return "fast_reject"
    a = await filter_obj.analyze(v.stripped_text)
    return str((a or {}).get("decision", "ignore"))


async def run_selftest(filter_obj: Any, *, burst: int = 64, rounds: int = 2,
                       tag: str = "before") -> Dict[str, Any]:
    """قياس على آلة الإنتاج نفسها: تسلسلي ثم دفقة متزامنة (حمل مرتفع).

    لا DB، لا Telegram، لا كتابة — المحلل في الذاكرة فقط. يُشغَّل مرة
    واحدة عند تفعيل LATENCY_SELFTEST_AT_BOOT.
    """
    texts = _selftest_corpus()
    if not texts:
        return {"error": "no_corpus"}
    out: Dict[str, Any] = {"tag": tag, "corpus": len(texts), "burst": burst,
                           "rounds": rounds, "started": time.time()}
    serial = Reservoir(5000)
    for _ in range(rounds):
        for t in texts:
            try:
                filter_obj._text_cache.clear()
            except Exception:
                pass
            t0 = time.perf_counter()
            await _capture_decision(filter_obj, t, inline=False)
            serial.add((time.perf_counter() - t0) * 1000.0)
            await asyncio.sleep(0)
    out["serial_ms"] = serial.snapshot()
    burst_res = Reservoir(5000)
    lag_before = _RES.get("loop_lag_ms").snapshot() if _RES.get("loop_lag_ms") else {}
    for r in range(rounds):
        batch = [texts[(r * burst + i) % len(texts)] for i in range(burst)]
        try:
            filter_obj._text_cache.clear()
        except Exception:
            pass
        t0 = time.perf_counter()

        async def one(tx: str) -> None:
            await _capture_decision(filter_obj, tx, inline=False)
            burst_res.add((time.perf_counter() - t0) * 1000.0)

        await asyncio.gather(*(one(tx) for tx in batch))
        await asyncio.sleep(1.0)
    out["burst_completion_ms"] = burst_res.snapshot()
    out["loop_lag_before"] = lag_before
    out["loop_lag_after"] = _RES.get("loop_lag_ms").snapshot() if _RES.get("loop_lag_ms") else {}
    out["cpu_after"] = cpu_snapshot().get("last_windows_10s")
    out["finished"] = time.time()
    _SELFTEST[tag] = out
    return out


def selftest_snapshot() -> Dict[str, Any]:
    return dict(_SELFTEST)
