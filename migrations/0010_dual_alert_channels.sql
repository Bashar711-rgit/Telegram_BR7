-- ============================================================================
-- migrations/0010_dual_alert_channels.sql — v18.4.0 — بطاقة التنبيه
-- (التوزيع المزدوج الكامل — فرع feature/dual-alert-channels)
-- ============================================================================
-- idempotent: CREATE ... IF NOT EXISTS + ALTER ADD COLUMN — آمن لإعادة
-- التشغيل. إضافي فقط: لا حذف ولا تغيير دلالات أعمدة قائمة. مولَّد من
-- database.py (_migrate_dual_alert_channels_v184 — نفس التعريفات التي
-- يطبقها الكود تلقائياً عند الإقلاع — التطبيق اليدوي اختياري).
-- ============================================================================

BEGIN;

-- 1) أعمدة بطاقة التنبيه على آلة الحالة القائمة (الملاحظة/الجودة/الاستلام)
ALTER TABLE supervisor_tasks ADD COLUMN IF NOT EXISTS note TEXT DEFAULT '';
ALTER TABLE supervisor_tasks ADD COLUMN IF NOT EXISTS quality TEXT DEFAULT '';
ALTER TABLE supervisor_tasks ADD COLUMN IF NOT EXISTS claimed_at DOUBLE PRECISION;

-- 2) تصنيف المرسلين — على sender_id حصراً (لا الاسم ولا اليوزرنيم)
--    مع من صنّف ومتى؛ يظهر في كل طلباته القادمة حتى بعد إعادة التشغيل.
CREATE TABLE IF NOT EXISTS sender_labels (
        sender_id BIGINT PRIMARY KEY,
        label TEXT DEFAULT '',
        labeled_by TEXT DEFAULT '',
        labeled_by_id BIGINT DEFAULT 0,
        created_at DOUBLE PRECISION,
        updated_at DOUBLE PRECISION
);

-- 3) نسخة بطاقة إدارية — v18.4.1: نسخة واحدة في قناة المشرفين
--    (chat_id سالب، admin_id=0) أو نسخة لكل مشرف في وضع التوافق
--    (chat_id موجب). (alert_id, chat_id, message_id) محفوظة لتحديث
--    النسخة مع أي تغيير؛ إعادة الإرسال لنفس الوجهة تُحدّث الصف بدل
--    تكراره (لا تكرار عند إعادة المحاولة).
CREATE TABLE IF NOT EXISTS supervisor_card_copies (
        id BIGSERIAL PRIMARY KEY,
        task_id BIGINT NOT NULL,
        alert_id BIGINT DEFAULT 0,
        msg_hash TEXT DEFAULT '',
        admin_id BIGINT NOT NULL DEFAULT 0,
        chat_id BIGINT NOT NULL DEFAULT 0,
        message_id BIGINT NOT NULL DEFAULT 0,
        created_at DOUBLE PRECISION,
        updated_at DOUBLE PRECISION,
        UNIQUE (task_id, chat_id)
);

-- 4) الفهارس -----------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_sender_labels_updated ON sender_labels (updated_at);
CREATE INDEX IF NOT EXISTS idx_supervisor_copies_task ON supervisor_card_copies (task_id);

COMMIT;

-- ملاحظة SQLite: ALTER TABLE ADD COLUMN IF NOT EXISTS غير مدعوم هناك —
-- الكود في database.py يمرّر عبارات ALTER واحداً واحداً داخل try/except
-- (وجود العمود = استثناء يُبتلع بصدق)، فالنتيجة مطابقة على المحركين.
