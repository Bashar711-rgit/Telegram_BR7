"""
unified_alerts/decision_trace.py — سجل القرارات (v19.4.0)

REQUEST_CAPTURE_ENGINE_AUDIT §6/§15: «لا إسقاط صامت». كل خروج لرسالة من
مسار التنبيه (رفض/كتم/تأجيل) يُسجَّل هنا بمرحلته وسببه:

  * عدّاد مجمّع لكل (stage, reason) — آمن للعرض في /health/full (بلا
    نصوص ولا معرفات).
  * حلقة ذاكرة بآخر N قرار (DECISION_TRACE_SIZE) بمقتطف نص قصير ومعرفات —
    للمشرفين فقط عبر أمر البوت، لا تُعرض على نقطة الصحة العامة.

تزامني خالص بلا I/O وبلا await — آمن للاستدعاء من المسار الحرج. أي
استثناء داخلي يُبتلع (فشل-آمن: السجل لا يمكن أن يُسقط رسالة).
"""

from __future__ import annotations

import threading
import time
from collections import Counter, deque
from typing import Any, Deque, Dict, List, Optional

_EXCERPT_CHARS = 80


class DecisionTrace:
    def __init__(self, size: int = 500) -> None:
        self._lock = threading.Lock()
        self._ring: Deque[Dict[str, Any]] = deque(maxlen=max(50, int(size)))
        self._counts: Counter = Counter()

    def resize(self, size: int) -> None:
        with self._lock:
            size = max(50, int(size))
            if size != self._ring.maxlen:
                self._ring = deque(self._ring, maxlen=size)

    def record(
        self,
        stage: str,
        reason: str,
        data: Optional[Dict[str, Any]] = None,
        *,
        ring: bool = True,
        **extra: Any,
    ) -> None:
        try:
            key = f"{stage}:{reason}"
            if not ring:
                with self._lock:
                    self._counts[key] += 1
                return
            entry: Dict[str, Any] = {"ts": time.time(), "stage": stage, "reason": reason}
            if isinstance(data, dict):
                entry["chat_id"] = data.get("chat_id")
                entry["message_id"] = data.get("message_id")
                entry["sender_id"] = data.get("sender_id")
                entry["account"] = data.get("account_name")
                txt = data.get("text") or ""
                if isinstance(txt, str) and txt:
                    entry["text"] = txt[:_EXCERPT_CHARS]
                    entry["len"] = len(txt)
                if data.get("_late"):
                    entry["late"] = True
            for k, v in extra.items():
                if v is not None:
                    entry[k] = v
            with self._lock:
                self._counts[key] += 1
                if ring:
                    self._ring.append(entry)
        except Exception:
            pass

    def counts(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._counts)

    def recent(self, limit: int = 20, stage: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._ring)
        if stage:
            items = [e for e in items if e.get("stage") == stage]
        return items[-max(1, int(limit)):]

    def snapshot(self) -> Dict[str, Any]:
        """لقطة آمنة للعرض العام: عدادات فقط."""
        with self._lock:
            return {
                "size": self._ring.maxlen,
                "recorded": sum(self._counts.values()),
                "by_reason": dict(self._counts.most_common(40)),
            }

    def clear(self) -> None:
        with self._lock:
            self._ring.clear()
            self._counts.clear()


_TRACE: Optional[DecisionTrace] = None


def get_decision_trace() -> DecisionTrace:
    global _TRACE
    if _TRACE is None:
        size = 500
        try:
            from config import CFG

            size = int(getattr(CFG, "DECISION_TRACE_SIZE", 500) or 500)
        except Exception:
            pass
        _TRACE = DecisionTrace(size)
    return _TRACE


def trace(stage: str, reason: str, data: Optional[Dict[str, Any]] = None,
          *, ring: bool = True, **extra: Any) -> None:
    """اختصار فشل-آمن."""
    try:
        get_decision_trace().record(stage, reason, data, ring=ring, **extra)
    except Exception:
        pass
