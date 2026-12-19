/**
 * accounts-flow.ts — عميل بوابة الخدمة Vercel→المحرك لتدفق ربط الحسابات الحقيقي.
 *
 * §3.3 منفذ: المحرك (Render) يملك تدفق Telethon الحقيقي عبر AccountLinkManager —
 * هذا الملف مجرد عميل HTTP رقيق فوق بوابة /service/accounts/* المحمية بسر
 * مشترك x-br7-command-secret (ENGINE_COMMAND_SECRET على الطرفين).
 *
 * قواعد صارمة:
 * - كلمة مرور 2FA ورمز OTP يمرّان هنا كنص عابر فقط ولا يُسجَّلان ولا يُخزَّنان.
 * - Session String لا تعود من المحرك أبداً (session_encrypted مخزنة Fernet لديه).
 * - فشل-مغلق: بلا ENGINE_COMMAND_SECRET لا يُرسل أي نداء (service_disabled).
 */
import { fetchJson } from '../http';

const RENDER_URL = () => process.env.RENDER_URL || 'https://telegram-br7-7oyu.onrender.com';

/** لقطة آمنة لعملية الربط تعود من المحرك — بلا عملاء ولا أسرار ولا hash. */
export type LinkOpView = {
  op_id: string;
  state: 'linking' | 'waiting_code' | 'waiting_password' | 'verifying' | 'ready' | 'active' | 'error';
  error_code?: string | null;
  error_message?: string | null;
  flood_wait?: number;
  attempts_left_code?: number;
  attempts_left_password?: number;
  phone?: string;
  me?: { id: number; name: string; username?: string | null; phone: string } | null;
  account_row_id?: number | null;
  age_seconds?: number;
};

export type EngineLinkResult = {
  ok: boolean;
  op?: LinkOpView;
  cancelled?: boolean;
  enable?: boolean;
  error_code?: string;
  error_message?: string;
  flood_wait?: number;
  error?: string;
  note?: string;
};

function secret(): string {
  return String(process.env.ENGINE_COMMAND_SECRET || '').trim();
}

async function engineCall<T = EngineLinkResult>(
  path: string,
  init: { method?: 'GET' | 'POST'; body?: unknown; timeoutMs?: number } = {},
): Promise<{ status: number; data: T | null; error?: string }> {
  const s = secret();
  if (!s) {
    return {
      status: 503,
      data: null,
      error: 'service_disabled: ENGINE_COMMAND_SECRET غير مضبوط على اللوحة',
    };
  }
  return fetchJson<T>(`${RENDER_URL()}${path}`, {
    method: init.method || 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-br7-command-secret': s,
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    timeoutMs: init.timeoutMs ?? 40000,
  });
}

/** الخطوة 1: إرسال رمز التأكيد إلى الرقم (يدعم "+966…" — المحرك يوحّد الصيغة).
 *  v18.9.0: apiId/apiHash مخصّصة اختيارية — تطبيق API الخاص بالحساب
 *  (توصية تيليجرام: تطبيق لكل حساب). تُترك فارغة للاعتماد الموحّد PANEL_API. */
export function linkStart(
  phone: string,
  opts?: { apiId?: string; apiHash?: string },
) {
  const body: Record<string, string> = { phone };
  const apiId = String(opts?.apiId || '').trim();
  const apiHash = String(opts?.apiHash || '').trim();
  if (apiId && apiHash) {
    body.api_id = apiId;
    body.api_hash = apiHash;
  }
  return engineCall('/service/accounts/link_start', { body, timeoutMs: 45000 });
}

/** الخطوة 2: إرسال OTP (يعيش في ذاكرة المحرك حصراً). */
export function linkCode(opId: string, code: string) {
  return engineCall('/service/accounts/link_code', { body: { op_id: opId, code } });
}

/** الخطوة 3 (عند الحاجة): كلمة مرور 2FA — نص عابر، لا تسجيل. */
export function linkPassword(opId: string, password: string) {
  return engineCall('/service/accounts/link_password', { body: { op_id: opId, password } });
}

/** إلغاء عملية الربط وإغلاق العميل المؤقت لدى المحرك. */
export function linkCancel(opId: string) {
  return engineCall('/service/accounts/link_cancel', { body: { op_id: opId } });
}

/** استعلام حالة العملية (TTL 15 دقيقة لدى المحرك). */
export function linkStatus(opId: string) {
  return engineCall<{ ok: boolean; op?: LinkOpView; error?: string }>(
    `/service/accounts/link_status?op_id=${encodeURIComponent(opId)}`,
    { method: 'GET', timeoutMs: 12000 },
  );
}

/** حذف صف حساب من panel_accounts + إيقاف مراقبه على الحلقة الرئيسية. */
export function rowDelete(rowId: number) {
  return engineCall('/service/accounts/row/delete', { body: { row_id: rowId }, timeoutMs: 30000 });
}

/** تفعيل/إيقاف المراقبة فوراً على الحلقة الرئيسية (spawn/stop) + تحديث الصف. */
export function rowToggle(rowId: number, enable: boolean) {
  return engineCall('/service/accounts/row/toggle', {
    body: { row_id: rowId, enable },
    timeoutMs: 150000, // spawn قد يتصل حتى 120 ثانية
  });
}

// ══════════════════════════════════════════════════════════════════════════
// وحدة إدارة الحسابات — عقد /service/accounts الإداري (قراءة + أفعال + تصدير).
// نفس قواعد الصرامة أعلاه: بلا سر → service_disabled، وبلا اتصال → engine_unreachable.
// المتصفح لا يتصل بالمحرك أبداً — كل ما يلي يُستهلك حصراً من مسارات
// /api/bot/accounts/* على اللوحة.
// ══════════════════════════════════════════════════════════════════════════

export type AccountKind = 'panel' | 'env';
export type AccountStatus = 'active' | 'ready' | 'stopped' | 'needs_relogin' | 'error' | 'disabled';
export type AccountActionName =
  | 'toggle'
  | 'stop'
  | 'reconnect'
  | 'test'
  | 'set_main'
  | 'set_priority'
  | 'set_description';

/** لقطة حساب واحدة من المحرك — أعمدة آمنة فقط، لا جلسات ولا api_hash. */
export type AccountItem = {
  kind: AccountKind;
  row_id?: number;
  prefix?: string;
  name: string;
  username?: string | null;
  tg_user_id?: number | null;
  phone_masked: string;
  is_main: boolean;
  priority?: number | null;
  monitoring_enabled?: boolean;
  status: AccountStatus;
  connected: boolean;
  session_state: string;
  events_received: number;
  last_event_age_s?: number | null;
  messages_processed: number;
  alerts_sent: number;
  errors: number;
  send_errors: number;
  duplicates: number;
  rate_limited: number;
  last_error?: string | null;
  last_error_at?: number | null;
  reconnect: { attempts?: number | null; backoff_s?: number | null; running?: boolean | null };
  description?: string | null;
  role?: string | null;
  processing_status?: string | null;
  last_active_at?: number | null;
  last_connected_at?: number | null;
  last_disconnected_at?: number | null;
  reconnect_attempts?: number;
  created_at?: number | null;
  updated_at?: number | null;
  identity?: unknown;
  membership?: unknown;
};

export type EngineInfo = { version: string; uptime_s: number; boot_ts: number };

export type AccountsStats = {
  total: number;
  active: number;
  connected: number;
  disconnected: number;
  stopped: number;
  needs_relogin: number;
  error: number;
  monitoring_on: number;
  need_attention: number;
};

export type AccountsOverviewData = {
  engine: EngineInfo | null;
  items: AccountItem[];
  stats: AccountsStats | null;
};

/** أقسام التفاصيل: مفاتيح نصية {label:value} — الواجهة تعرضها ديناميكياً فلا يكسرها تغير المحتوى. */
export type AccountDetailSections = Record<string, Record<string, string | number | boolean | null>>;

export type AccountDetailData = {
  account: AccountItem;
  sections: AccountDetailSections;
};

export type AccountActivityEvent = {
  id: number;
  event: string;
  detail?: string | null;
  source: string;
  created_at: number;
};

export type AccountActivityData = {
  events: AccountActivityEvent[];
  total: number;
  has_more: boolean;
};

export type Stats24Distribution = { status: string; count: number };
export type Stats24Bucket = { bucket: string; connected: number; disconnected: number; alerts: number; errors: number };
export type Stats24PerAccount = { name: string; events: number; alerts: number; errors: number };

export type AccountsStats24Data = {
  distribution: Stats24Distribution[];
  activity24: Stats24Bucket[];
  per_account: Stats24PerAccount[];
  uptime: { engine_uptime_s: number } | null;
};

export type AccountActionBody = {
  kind: AccountKind;
  row_id?: number;
  prefix?: string;
  action: AccountActionName;
  enable?: boolean;
  value?: number | string;
};

export type AccountActionResultData = {
  success: boolean;
  message: string;
  data?: unknown;
};

export type AccountsExportData = {
  export: { accounts: Array<Record<string, unknown>> };
  generated_at: number;
};

/** ترجمة موحدة لفشل نداء المحرك: service_disabled يبقى كما هو، والباقي engine_unreachable. */
export function engineHttpError(res: { status: number; error?: string }): string | null {
  if (!res.error) return null;
  return res.error.startsWith('service_disabled')
    ? res.error
    : `engine_unreachable: ${res.error || 'timeout'}`;
}

function accountsRefQuery(kind: AccountKind, rowId?: number, prefix?: string): string {
  const p = new URLSearchParams();
  p.set('kind', kind);
  if (kind === 'panel' && rowId !== undefined) p.set('row_id', String(rowId));
  if (kind === 'env' && prefix) p.set('prefix', prefix);
  return p.toString();
}

/** GET /service/accounts/overview — قائمة الحسابات + الإحصائيات + معلومات العملية. */
export function accountsOverview() {
  return engineCall<{
    ok?: boolean;
    engine?: EngineInfo;
    items?: AccountItem[];
    stats?: AccountsStats;
    error?: string;
  }>('/service/accounts/overview', { method: 'GET', timeoutMs: 20000 });
}

/** GET /service/accounts/detail?kind=&row_id|prefix= — تفاصيل كاملة بأقسام ديناميكية. */
export function accountDetail(kind: AccountKind, rowId?: number, prefix?: string) {
  return engineCall<{
    ok?: boolean;
    account?: AccountItem;
    sections?: AccountDetailSections;
    error?: string;
  }>(`/service/accounts/detail?${accountsRefQuery(kind, rowId, prefix)}`, {
    method: 'GET',
    timeoutMs: 20000,
  });
}

/** GET /service/accounts/activity?…&limit=&offset= — سجل أحداث الحساب مع pagination حقيقية. */
export function accountActivity(
  kind: AccountKind,
  rowId: number | undefined,
  prefix: string | undefined,
  limit: number,
  offset: number,
) {
  return engineCall<{
    ok?: boolean;
    events?: AccountActivityEvent[];
    total?: number;
    has_more?: boolean;
    error?: string;
  }>(`/service/accounts/activity?${accountsRefQuery(kind, rowId, prefix)}&limit=${limit}&offset=${offset}`, {
    method: 'GET',
    timeoutMs: 20000,
  });
}

/** GET /service/accounts/stats24 — توزيع الحالات + نشاط 24 ساعة + نشاط كل حساب. */
export function accountsStats24() {
  return engineCall<{
    ok?: boolean;
    distribution?: Stats24Distribution[];
    activity24?: Stats24Bucket[];
    per_account?: Stats24PerAccount[];
    uptime?: { engine_uptime_s: number };
    error?: string;
  }>('/service/accounts/stats24', { method: 'GET', timeoutMs: 20000 });
}

/** POST /service/accounts/action — أفعال تشغيلية فورية على حساب محدد (toggle/reconnect قد يبدآن مراقباً حتى 120 ثانية). */
export function accountAction(body: AccountActionBody) {
  return engineCall<{
    ok?: boolean;
    result?: { success?: boolean; message?: string; data?: unknown };
    error?: string;
  }>('/service/accounts/action', { body, timeoutMs: 150000 });
}

/** GET /service/accounts/export?kind=panel&row_id=… أو kind=all — تصدير JSON بأعمدة آمنة فقط. */
export function accountsExport(kind: 'panel' | 'all', rowId?: number) {
  const p = new URLSearchParams();
  p.set('kind', kind);
  if (kind === 'panel' && rowId !== undefined) p.set('row_id', String(rowId));
  return engineCall<{
    ok?: boolean;
    export?: { accounts: Array<Record<string, unknown>> };
    generated_at?: number;
    error?: string;
  }>(`/service/accounts/export?${p.toString()}`, { method: 'GET', timeoutMs: 30000 });
}
