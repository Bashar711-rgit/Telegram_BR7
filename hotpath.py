"""v19.6.0 — أدوات المسار الحرج: مفتاح التفعيل والتحديث الخلفي للكاش.

المبدأ: «الرسالة تصل، تُفحص في الذاكرة، يُتخذ القرار، ويبدأ الإرسال فوراً».
الكاشات المشتركة (الميزات/المصادر/القواعد/القائمة المسموحة/حظر المسارات)
لا تنتظر DB على المسار الساخن بعد أول تحميل: القيمة المنتهية تُخدم فوراً
ويُحدَّث المفتاح بمهمة خلفية واحدة (stale-while-revalidate، single-flight).
الإبطال الصريح بعد تعديل إداري يبقى حاجباً كما كان (قيمة حديثة فوراً).

CRITICAL_PATH_V2=false يعيد السلوك القديم حرفياً (مقارنة A/B وتراجع فوري).
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, Awaitable, Callable, Dict

from loguru import logger

import latency_probe as _lp


def _env_on(name: str, default: str = "true") -> bool:
    return str(os.getenv(name, default)).strip().lower() in ("1", "true", "yes", "on")


_V2 = _env_on("CRITICAL_PATH_V2", "true")


def cp_v2() -> bool:
    return _V2


def set_cp_v2(on: bool) -> None:
    """للاختبارات فقط."""
    global _V2
    _V2 = bool(on)


_TASKS: Dict[str, "asyncio.Task[Any]"] = {}


def swr_spawn(key: str, factory: Callable[[], Awaitable[Any]]) -> bool:
    """تحديث خلفي واحد لكل مفتاح. False إن كان هناك تحديث جارٍ أو لا حلقة."""
    t = _TASKS.get(key)
    if t is not None and not t.done():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False

    async def _run() -> None:
        try:
            await factory()
            _lp.inc("swr_refresh_ok")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # فشل-آمن: القيمة القديمة تبقى
            _lp.inc("swr_refresh_err")
            logger.debug(f"swr refresh {key} failed: {type(e).__name__}: {str(e)[:100]}")

    _TASKS[key] = loop.create_task(_run(), name=f"swr:{key}")
    _lp.inc("swr_stale_served")
    return True


def pending_refreshes() -> int:
    return sum(1 for t in _TASKS.values() if not t.done())
