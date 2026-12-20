"""
session_state.py — حفظ حالة تحديثات تيليجرام بين الإقلاعات (v19.4.0)

REQUEST_CAPTURE_ENGINE_AUDIT §7.1: الحسابات تستخدم StringSession (يرث
MemorySession) فحالة التحديثات (pts/qts/date/seq + pts لكل قناة) تعيش في
الذاكرة فقط. بعد أي إعادة تشغيل لا يجد catch_up=True نقطة يستأنف منها،
فيضيع كل ما نُشر أثناء التوقف.

الحل (بلا تغيير مخطط DB):
  * PersistentStringSession يرث StringSession ويُحمَّل مسبقاً بلقطة محفوظة
    (الحالة العامة + حالات القنوات + كيانات القنوات اللازمة لاستدعاء
    getChannelDifference) قبل client.connect() — فيستدعي Telethon
    getDifference تلقائياً ويسلّم الرسائل الفائتة كأحداث NewMessage.
  * Telethon نفسه يستدعي set_update_state كل دقيقة وعند قطع الاتصال؛
    نعلّم اللقطة «متسخة» ويحفظها المراقب في app_settings
    (المفتاح tg_state:<account>) دورياً — كتابة واحدة صغيرة كل دقيقة كحد أقصى.

فشل-آمن: أي خلل في التحميل/الحفظ = سلوك StringSession القديم حرفياً.
"""

from __future__ import annotations

import datetime
import json
from typing import Any, Dict, List, Optional

from telethon.sessions import StringSession
from telethon.tl import types

SNAPSHOT_VERSION = 1
# أقصى عدد كيانات قنوات محفوظة (حماية حجم الإعداد)
_MAX_ENTITIES = 3000


def app_setting_key(account_name: str) -> str:
    return f"tg_state:{account_name}"


def cursor_setting_key(account_name: str) -> str:
    return f"tg_cursors:{account_name}"


def _marked_channel_ids(channel_id: int) -> List[int]:
    cid = abs(int(channel_id))
    return [cid, -cid, int(f"-100{cid}")]


class PersistentStringSession(StringSession):
    """StringSession بحالة تحديثات قابلة للحفظ والاستعادة."""

    def __init__(self, string: Optional[str] = None, snapshot: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(string)
        self.br7_dirty = False
        self.br7_loaded_states = 0
        if snapshot:
            try:
                self.br7_loaded_states = self._br7_load(snapshot)
            except Exception:
                self.br7_loaded_states = 0

    # ── Telethon hooks ──
    def set_update_state(self, entity_id, state):  # noqa: D401 — توقيع Telethon
        super().set_update_state(entity_id, state)
        self.br7_dirty = True

    # ── التحميل ──
    def _br7_load(self, snap: Dict[str, Any]) -> int:
        if int(snap.get("v") or 0) != SNAPSHOT_VERSION:
            return 0
        n = 0
        for row in snap.get("entities") or []:
            try:
                eid, ehash, uname, phone, name = row
                self._entities.add((int(eid), int(ehash), uname, phone, name))
            except Exception:
                continue
        for key, vals in (snap.get("states") or {}).items():
            try:
                eid = int(key)
                pts, qts, date_ts, seq = vals
                st = types.updates.State(
                    pts=int(pts), qts=int(qts),
                    date=datetime.datetime.fromtimestamp(float(date_ts), tz=datetime.timezone.utc),
                    seq=int(seq), unread_count=0,
                )
                self._update_states[eid] = st
                n += 1
            except Exception:
                continue
        return n

    # ── التصدير ──
    def export_snapshot(self) -> Dict[str, Any]:
        states: Dict[str, List[Any]] = {}
        channel_ids: List[int] = []
        for eid, st in list(self._update_states.items()):
            try:
                date_ts = st.date.timestamp() if st.date else 0.0
                states[str(int(eid))] = [int(st.pts), int(st.qts), float(date_ts), int(st.seq)]
                if int(eid) != 0:
                    channel_ids.append(int(eid))
            except Exception:
                continue
        wanted = set()
        for cid in channel_ids:
            wanted.update(_marked_channel_ids(cid))
        entities = []
        for row in list(self._entities):
            try:
                if int(row[0]) in wanted:
                    entities.append([int(row[0]), int(row[1]), row[2], row[3], row[4]])
            except Exception:
                continue
            if len(entities) >= _MAX_ENTITIES:
                break
        return {"v": SNAPSHOT_VERSION, "states": states, "entities": entities}


def dumps_snapshot(snap: Dict[str, Any]) -> str:
    return json.dumps(snap, ensure_ascii=False, separators=(",", ":"))


def loads_snapshot(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None
