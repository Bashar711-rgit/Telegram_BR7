#!/usr/bin/env python3
"""
tests/test_v18_7_perf_panel.py — v18.7.0: بطاقة المشرفين المحسّنة + زر اللوحة
============================================================================

ما يُغطاه:
  * admin_card_html: سطر ⚡ الأداء يظهر فقط عند توفر perf_total_p50_ms/p90
    في السياق (فشل-آمن — لا سطر بلا بيانات)، وسطر 🕐 الوصول يُشتق صدقاً من
    age_s ويغيب بغيابه.
  * supervisor_rows: زر «🎛 لوحة التحكم» يُضاف عند توفر RENDER_EXTERNAL_URL
    صالح (https) ويغيب بغيابه — ولا يُضاف في قوائم menu الفرعية.
  * _dashboard_btn_row: صيغة الرابط https حصراً + /admin.

فشل-آمن: كل الحالات الحدّية (سياق فارغ/قيم تالفة) لا ترفع استثناء.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import supervisor_card as sv  # noqa: E402


# ═══════════════════════════════════════════════════════════════════
# سطر ⚡ الأداء في بطاقة المشرفين
# ═══════════════════════════════════════════════════════════════════

def _base_ctx(**extra):
    ctx = {
        "task_id": 10_000_000 + 7,
        "state": "new",
        "age_s": 12,
        "display": "أحمد",
        "sender_id": 123456,
        "source_title": "قروب الطلبات",
        "body_text": "ابغي حل واجب",
    }
    ctx.update(extra)
    return ctx


def test_admin_card_perf_line_present_when_data():
    html = sv.admin_card_html(_base_ctx(perf_total_p50_ms=123.4, perf_total_p90_ms=456.9))
    assert "⚡ الأداء:" in html
    assert "وسيط 123ms" in html
    assert "p90 457ms" in html
    assert "(التقاط ← تنبيه)" in html


def test_admin_card_perf_line_absent_without_data():
    html = sv.admin_card_html(_base_ctx())
    assert "⚡ الأداء:" not in html


def test_admin_card_perf_line_partial_p50_only():
    html = sv.admin_card_html(_base_ctx(perf_total_p50_ms=88.2))
    assert "وسيط 88ms" in html
    assert "p90" not in html.split("⚡")[1].split("\n")[0]


def test_admin_card_perf_line_garbage_values_fail_safe():
    html = sv.admin_card_html(_base_ctx(perf_total_p50_ms="abc", perf_total_p90_ms=None))
    assert "⚡ الأداء:" not in html


def test_admin_card_perf_line_zero_negative_dropped():
    html = sv.admin_card_html(_base_ctx(perf_total_p50_ms=0, perf_total_p90_ms=-5))
    assert "⚡ الأداء:" not in html


# ═══════════════════════════════════════════════════════════════════
# سطر 🕐 الوصول — مشتق من age_s صدقاً
# ═══════════════════════════════════════════════════════════════════

def test_admin_card_arrival_line_present_with_age():
    html = sv.admin_card_html(_base_ctx(age_s=30))
    m = re.search(r"🕐 الوصول: (.+?) بتوقيت الرياض", html)
    assert m, "سطر الوصول مفقود رغم توفر age_s"
    assert "—" not in m.group(1)


def test_admin_card_arrival_line_absent_without_age():
    html = sv.admin_card_html(_base_ctx(age_s=None))
    assert "🕐 الوصول:" not in html


def test_admin_card_arrival_garbage_age_fail_safe():
    html = sv.admin_card_html(_base_ctx(age_s="nan?"))
    assert "🕐 الوصول:" not in html


# ═══════════════════════════════════════════════════════════════════
# زر 🎛 لوحة التحكم في supervisor_rows
# ═══════════════════════════════════════════════════════════════════

def _rows_texts(rows):
    return [b.get("text", "") for row in rows for b in row]


def _with_cfg_url(monkeypatch, url):
    # CFG قد يكون frozen dataclass — نستبدل خاصية الوحدة كاملة (بسيطة وآمنة)
    # وsupervisor_card تستورد CFG داخل الدالة عند كل استدعاء فتقرأ المستبدل.
    import config as _cfg_mod
    monkeypatch.setattr(
        _cfg_mod, "CFG", SimpleNamespace(RENDER_EXTERNAL_URL=url), raising=True
    )


def test_supervisor_rows_dashboard_btn_with_url(monkeypatch):
    _with_cfg_url(monkeypatch, "https://example.onrender.com")
    task = {"task_id": 42, "state": "new"}
    rows = sv.supervisor_rows(task)
    texts = _rows_texts(rows)
    assert any("لوحة التحكم" in t for t in texts)
    urls = [b.get("url", "") for row in rows for b in row if isinstance(b, dict)]
    assert any(u == "https://example.onrender.com/admin" for u in urls)


def test_supervisor_rows_dashboard_btn_absent_without_url(monkeypatch):
    _with_cfg_url(monkeypatch, "")
    task = {"task_id": 42, "state": "new"}
    rows = sv.supervisor_rows(task)
    assert not any("لوحة التحكم" in t for t in _rows_texts(rows))


def test_supervisor_rows_dashboard_btn_rejects_non_https(monkeypatch):
    _with_cfg_url(monkeypatch, "http://insecure.example.com")
    task = {"task_id": 42, "state": "new"}
    rows = sv.supervisor_rows(task)
    assert not any("لوحة التحكم" in t for t in _rows_texts(rows))


def test_supervisor_rows_dashboard_btn_on_completed_and_rejected(monkeypatch):
    _with_cfg_url(monkeypatch, "https://example.onrender.com")
    for state in ("completed", "rejected", "closed", "claimed"):
        rows = sv.supervisor_rows({"task_id": 42, "state": state})
        assert any("لوحة التحكم" in t for t in _rows_texts(rows)), f"state={state}"


def test_supervisor_rows_menus_have_no_dashboard_btn(monkeypatch):
    _with_cfg_url(monkeypatch, "https://example.onrender.com")
    for menu in ("classify", "rate", "advanced", "block_confirm", "canned"):
        rows = sv.supervisor_rows({"task_id": 42, "state": "new"}, menu=menu)
        assert not any("لوحة التحكم" in t for t in _rows_texts(rows)), f"menu={menu}"


def test_supervisor_rows_existing_buttons_intact(monkeypatch):
    _with_cfg_url(monkeypatch, "")
    rows = sv.supervisor_rows({"task_id": 42, "state": "new"})
    texts = _rows_texts(rows)
    for expected in ("استلام", "تصنيف المرسل", "تقييم", "متقدم"):
        assert any(expected in t for t in texts), expected


# ═══════════════════════════════════════════════════════════════════
# عقود الإصدار
# ═══════════════════════════════════════════════════════════════════

def test_versions_unified_18_8_0():
    from config import BOT_VERSION
    from dashboard import DASHBOARD_VERSION
    assert BOT_VERSION == "19.9.0"
    assert DASHBOARD_VERSION == "19.9.0"
