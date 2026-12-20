"""
unified_alerts/review_registry.py — حزام MEDIUM (v19.4.0)

قرار المحرك `review` (ثقة بين عتبتي المراجعة والقبول) كان يُحذف بصمت.
الآن يُرسل كبطاقة «بانتظار المراجعة» لقناة المشرفين فقط، ويُحفظ هنا
مُرسِل مؤجَّل (closure) يعيد استخدام مسار _send_alert الكامل (dedup/تشابه/
بطاقة الأعضاء) عند ضغط المشرف «📤 إرسال للأعضاء».

ذاكرة فقط مع TTL وسقف حجم — بعد إعادة التشغيل يبقى للمشرف خيار المراسلة
اليدوية من البطاقة نفسها (الزر يجيب بصدق «انتهت صلاحية الترقية»).
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Awaitable, Callable, Optional, Tuple

_TTL_SECONDS = 6 * 3600
_MAX_ENTRIES = 2000

Sender = Callable[[], Awaitable[bool]]


class ReviewRegistry:
    def __init__(self, ttl: int = _TTL_SECONDS, max_entries: int = _MAX_ENTRIES) -> None:
        self._ttl = ttl
        self._max = max_entries
        self._lock = threading.Lock()
        self._items: "OrderedDict[str, Tuple[float, Sender]]" = OrderedDict()
        self.registered = 0
        self.promoted = 0
        self.expired = 0

    def _gc(self, now: float) -> None:
        while self._items:
            k, (ts, _fn) = next(iter(self._items.items()))
            if now - ts <= self._ttl and len(self._items) <= self._max:
                break
            self._items.popitem(last=False)
            self.expired += 1

    def register(self, msg_hash: str, sender: Sender) -> None:
        if not msg_hash:
            return
        now = time.time()
        with self._lock:
            self._items.pop(msg_hash, None)
            self._items[msg_hash] = (now, sender)
            self.registered += 1
            self._gc(now)

    def pop(self, msg_hash: str) -> Optional[Sender]:
        now = time.time()
        with self._lock:
            self._gc(now)
            item = self._items.pop(str(msg_hash or ""), None)
        if item is None:
            return None
        self.promoted += 1
        return item[1]

    def __contains__(self, msg_hash: str) -> bool:
        with self._lock:
            return str(msg_hash or "") in self._items

    def snapshot(self) -> dict:
        with self._lock:
            return {"pending": len(self._items), "registered": self.registered,
                    "promoted": self.promoted, "expired": self.expired}


_REG: Optional[ReviewRegistry] = None


def get_review_registry() -> ReviewRegistry:
    global _REG
    if _REG is None:
        _REG = ReviewRegistry()
    return _REG
