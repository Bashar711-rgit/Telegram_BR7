-- ============================================================================
-- migrations/0009_supervisor_tasks.sql — v18.3.0 — بطاقة المشرفين (PostgreSQL / Supabase)
-- ============================================================================
-- idempotent: CREATE ... IF NOT EXISTS — آمن لإعادة التشغيل.
-- إضافي فقط: لا حذف ولا تغيير دلالات أعمدة قائمة. مولَّد من database.py
-- (_migrate_supervisor_tasks_v183 — نفس التعريفات التي يطبقها الكود
-- تلقائياً عند الإقلاع عبر _pg_translate_ddl — التطبيق اليدوي اختياري).
-- ============================================================================

BEGIN;

-- 1) آلة حالة بطاقة المشرفين (صف لكل تنبيه مقبول موزّع إدارياً) --------------
CREATE TABLE IF NOT EXISTS supervisor_tasks (
        task_id BIGSERIAL PRIMARY KEY,
        msg_hash TEXT UNIQUE NOT NULL,
        chat_id BIGINT NOT NULL DEFAULT 0,
        message_id BIGINT NOT NULL DEFAULT 0,
        sender_id BIGINT NOT NULL DEFAULT 0,
        state TEXT DEFAULT 'new',
        claimed_by TEXT DEFAULT '',
        claimed_by_id BIGINT DEFAULT 0,
        classification TEXT DEFAULT '',
        rating TEXT DEFAULT '',
        advanced TEXT DEFAULT '',
        admin_chat_id BIGINT DEFAULT 0,
        admin_message_id BIGINT DEFAULT 0,
        created_at DOUBLE PRECISION,
        updated_at DOUBLE PRECISION
);

-- 2) سجل تدقيق الأحداث (كل ضغطة زر/انتقال حالة) -----------------------------
CREATE TABLE IF NOT EXISTS supervisor_task_events (
        id BIGSERIAL PRIMARY KEY,
        task_id BIGINT NOT NULL,
        action TEXT DEFAULT '',
        actor TEXT DEFAULT '',
        actor_id BIGINT DEFAULT 0,
        detail TEXT DEFAULT '',
        created_at DOUBLE PRECISION
);

-- 3) الفهارس -----------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_supervisor_tasks_state ON supervisor_tasks (state);
CREATE INDEX IF NOT EXISTS idx_supervisor_task_events_task ON supervisor_task_events (task_id);

COMMIT;
