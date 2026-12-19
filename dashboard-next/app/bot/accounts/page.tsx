'use client';

/**
 * إدارة حسابات Telegram — وحدة إدارة احترافية كاملة.
 * - القراءة كلها من مسارات /api/bot/accounts/* الجديدة التي تلف بوابة الخدمة على المحرك
 *   (overview / detail / activity / stats / export) — المتصفح لا يتصل بالمحرك مباشرة أبداً.
 * - المعالج الحقيقي للربط (start/code/password) محفوظ كما هو بنفس منطقه ونداءاته.
 * - حالة المحرك النائم تُدار بصدق: بطاقة «المحرك غير متاح» + عرض مبسط من قاعدة البيانات.
 * - لا بيانات وهمية: كل رقم من API فعلي (المحرك أو Supabase).
 */
import React from 'react';
import { api, useApi, useMe, Card, Btn, Modal, Gate, Input, Select, Badge, TextArea } from '@/components/ui';
import { ModeBadge, ContractNote, OkText, ErrorText, Row, Stat, fmtUptime } from '@/components/bot';
import type {
  AccountActionName,
  AccountDetailData,
  AccountItem,
  AccountActionResultData,
  AccountsExportData,
  AccountsOverviewData,
  AccountsStats24Data,
} from '@/lib/bot/accounts-flow';
import {
  ActivityBars,
  ConnCell,
  DetailSection,
  DistributionBar,
  PerAccountBars,
  StatusBadge,
  deriveDistribution,
  deriveStats,
  fmtEpoch,
  isActiveStatus,
  itemKey,
  relAge,
  relFromEpoch,
  sortDistribution,
} from './_parts';
import ActivityPanel from './_activity';

// ── صف قاعدة البيانات (المصدر الموثوق للتعديل/الحذف — نفس أعمدة السماحية الموجودة) ──
type DbAccount = {
  id: number;
  phone: string;
  display_name: string | null;
  username: string | null;
  tg_user_id: number | null;
  status: string | null;
  monitoring_enabled: number;
  priority: number | null;
  is_main: number;
  last_error: string | null;
  last_error_at: string | null;
  created_at: string;
  updated_at: string;
};

// ── أنواع معالج الربط الحقيقي (محفوظ كما هو) ──
type LinkOp = {
  op_id: string;
  state: string;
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

type WStep = 'phone' | 'code' | 'password' | 'done';

/** ربط الحساب يدخل المحرك مباشرة عند نجاح المصادقة — لقطة ناجحة تعود من link_manager. */
function terminalState(s?: string | null): boolean {
  return s === 'ready' || s === 'active';
}

// ── فلاتر وترتيب العرض (client-side على items الحية) ──
type FilterKey =
  | 'all'
  | 'active'
  | 'inactive'
  | 'connected'
  | 'disconnected'
  | 'needs_relogin'
  | 'errors'
  | 'mon_on'
  | 'mon_off'
  | 'main';

type SortKey = 'priority' | 'created' | 'activity' | 'connection' | 'errors';

const FILTERS: Array<{ key: FilterKey; label: string }> = [
  { key: 'all', label: 'الجميع' },
  { key: 'active', label: 'النشطة' },
  { key: 'inactive', label: 'غير النشطة' },
  { key: 'connected', label: 'المتصلة' },
  { key: 'disconnected', label: 'غير المتصلة' },
  { key: 'needs_relogin', label: 'تحتاج إعادة مصادقة' },
  { key: 'errors', label: 'بها أخطاء' },
  { key: 'mon_on', label: 'المراقبة مفعّلة' },
  { key: 'mon_off', label: 'المراقبة متوقفة' },
  { key: 'main', label: 'الرئيسية' },
];

const STATUS_RANK: Record<string, number> = { error: 0, needs_relogin: 1, stopped: 2, disabled: 3, ready: 4, active: 5 };

function applyFilter(it: AccountItem, f: FilterKey): boolean {
  switch (f) {
    case 'all':
      return true;
    case 'active':
      return isActiveStatus(it.status);
    case 'inactive':
      return !isActiveStatus(it.status);
    case 'connected':
      return it.connected;
    case 'disconnected':
      return !it.connected;
    case 'needs_relogin':
      return it.status === 'needs_relogin';
    case 'errors':
      return it.errors > 0 || Boolean(it.last_error);
    case 'mon_on':
      return it.monitoring_enabled === true;
    case 'mon_off':
      return it.monitoring_enabled !== true;
    case 'main':
      return it.is_main;
  }
}

function applySort(items: AccountItem[], s: SortKey): AccountItem[] {
  const arr = [...items];
  switch (s) {
    case 'priority':
      arr.sort(
        (a, b) =>
          Number(b.is_main) - Number(a.is_main) ||
          (b.priority ?? 0) - (a.priority ?? 0) ||
          a.name.localeCompare(b.name),
      );
      break;
    case 'created':
      arr.sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0));
      break;
    case 'activity':
      arr.sort((a, b) => (b.last_active_at ?? 0) - (a.last_active_at ?? 0));
      break;
    case 'connection':
      arr.sort(
        (a, b) =>
          Number(b.connected) - Number(a.connected) ||
          (STATUS_RANK[a.status] ?? 9) - (STATUS_RANK[b.status] ?? 9) ||
          a.name.localeCompare(b.name),
      );
      break;
    case 'errors':
      arr.sort((a, b) => b.errors - a.errors || b.send_errors - a.send_errors);
      break;
  }
  return arr;
}

// ── أهداف النوافذ ──
type EditTarget = {
  rowId: number;
  phoneLabel: string;
  origDisplayName: string | null;
  origStatus: string | null;
  origPriority: number | null;
  origMonitoring: number;
  origIsMain: number;
  origDescription: string | null;
  form: { displayName: string; status: string; priority: string; monitoring: string; isMain: string; description: string };
};

type DeleteTarget = { id: number; phone: string; status: string | null };

type ConfirmSpec = {
  title: string;
  body: React.ReactNode;
  confirmLabel: string;
  danger?: boolean;
  run: () => Promise<unknown> | void;
};

/** زر داخل القائمة المنسدلة للإجراءات. */
function MenuBtn({
  children,
  onClick,
  disabled,
  busy,
  danger,
}: {
  children: React.ReactNode;
  onClick: () => void;
  disabled?: boolean;
  busy?: boolean;
  danger?: boolean;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={`w-full rounded-lg px-3 py-2 text-right text-xs transition disabled:cursor-not-allowed disabled:opacity-40 ${
        danger ? 'text-panel-bad hover:bg-panel-bad/10' : 'text-panel-text hover:bg-panel-border/40'
      }`}
    >
      {busy ? 'جارٍ التنفيذ…' : children}
    </button>
  );
}

const PAGE_SIZE = 10;

const ACT_LABEL: Record<AccountActionName, string> = {
  toggle: 'تغيير المراقبة',
  stop: 'الإيقاف المؤقت',
  reconnect: 'إعادة الاتصال',
  test: 'اختبار الاتصال',
  set_main: 'تعيين رئيسي',
  set_priority: 'تعيين الأولوية',
  set_description: 'حفظ الوصف',
};

export default function BotAccounts() {
  const { me } = useMe();
  const canEdit = me ? ['admin', 'super_admin'].includes(me.role) : false;
  const isSuper = me?.role === 'super_admin';

  // ── البيانات الحية: نظرة شاملة + إحصائيات 24 ساعة + قاعدة البيانات (احتياط/تعديل) ──
  const [auto, setAuto] = React.useState(true);
  const ov = useApi<AccountsOverviewData>('/api/bot/accounts/overview', auto ? 30000 : undefined);
  const s24 = useApi<AccountsStats24Data>('/api/bot/accounts/stats', auto ? 30000 : undefined);
  const dbq = useApi<{ table: string; pk: string; rows: DbAccount[] }>('/api/db/panel_accounts?limit=100', auto ? 30000 : undefined);
  const [lastUpdate, setLastUpdate] = React.useState<Date | null>(null);
  React.useEffect(() => {
    if (ov.data) setLastUpdate(new Date());
  }, [ov.data]);

  const refreshAll = () => {
    ov.reload();
    s24.reload();
    dbq.reload();
  };

  // ── حالة المحرك النائم/غير المتاح — إدارة صادقة ──
  const ovError = ov.error || '';
  const engineDown = !ov.data && /service_disabled|engine_unreachable/.test(ovError);

  // ── البحث الفوري (debounce) والفلاتر والترتيب والصفحات ──
  const [searchRaw, setSearchRaw] = React.useState('');
  const [search, setSearch] = React.useState('');
  React.useEffect(() => {
    const t = setTimeout(() => setSearch(searchRaw.trim().toLowerCase()), 300);
    return () => clearTimeout(t);
  }, [searchRaw]);
  const [filter, setFilter] = React.useState<FilterKey>('all');
  const [sortKey, setSortKey] = React.useState<SortKey>('priority');
  const [page, setPage] = React.useState(1);
  React.useEffect(() => {
    setPage(1);
  }, [search, filter, sortKey]);

  const items = ov.data?.items ?? [];
  const stats = ov.data?.stats ?? deriveStats(items);
  const distribution = s24.data?.distribution?.length ? sortDistribution(s24.data.distribution) : deriveDistribution(items);

  const filteredSorted = React.useMemo(() => {
    const matched = items.filter((it) => {
      if (!applyFilter(it, filter)) return false;
      if (!search) return true;
      const hay = [
        it.phone_masked,
        it.name,
        it.username || '',
        it.kind === 'panel' ? String(it.row_id ?? '') : it.prefix || '',
        it.tg_user_id !== null && it.tg_user_id !== undefined ? String(it.tg_user_id) : '',
      ]
        .join(' ')
        .toLowerCase();
      return hay.includes(search);
    });
    return applySort(matched, sortKey);
  }, [items, filter, search, sortKey]);

  const totalPages = Math.max(1, Math.ceil(filteredSorted.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const pageItems = filteredSorted.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  // ── رسائل عامة وحالات الانشغال ──
  const [okMsg, setOkMsg] = React.useState<string | null>(null);
  const [errMsg, setErrMsg] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [busyKey, setBusyKey] = React.useState<string | null>(null);

  // ── القائمة المنسدلة للإجراءات (fixed position حتى لا تقصها حاوية الجدول) ──
  const [menu, setMenu] = React.useState<{ item: AccountItem; top: number; right: number } | null>(null);
  const toggleMenu = (it: AccountItem, el: HTMLElement) => {
    if (menu && itemKey(menu.item) === itemKey(it)) {
      setMenu(null);
      return;
    }
    const r = el.getBoundingClientRect();
    const width = 240;
    const right = Math.max(8, Math.min(window.innerWidth - r.right, window.innerWidth - width - 8));
    setMenu({ item: it, top: Math.max(8, Math.min(r.bottom + 4, window.innerHeight - 220)), right });
  };

  // ── نافذة التأكيد العامة ──
  const [confirming, setConfirming] = React.useState<ConfirmSpec | null>(null);
  const [confirmBusy, setConfirmBusy] = React.useState(false);

  // ── نافذة التفاصيل الموسعة ──
  const [detailFor, setDetailFor] = React.useState<AccountItem | null>(null);
  const [detailData, setDetailData] = React.useState<AccountDetailData | null>(null);
  const [detailErr, setDetailErr] = React.useState<string | null>(null);
  const [detailLoading, setDetailLoading] = React.useState(false);
  const [detailShowLog, setDetailShowLog] = React.useState(false);

  const openDetail = async (it: AccountItem) => {
    setDetailFor(it);
    setDetailData(null);
    setDetailErr(null);
    setDetailShowLog(false);
    setDetailLoading(true);
    const q =
      it.kind === 'panel'
        ? `kind=panel&row_id=${it.row_id ?? 0}`
        : `kind=env&prefix=${encodeURIComponent(it.prefix || '')}`;
    const r = await api<AccountDetailData>(`/api/bot/accounts/detail?${q}`);
    setDetailLoading(false);
    if (r.ok) setDetailData(r.data);
    else setDetailErr(r.error);
  };

  // ── سجل النشاط (نافذة مستقلة) والتصدير ──
  const [activityFor, setActivityFor] = React.useState<AccountItem | null>(null);
  const [expOpen, setExpOpen] = React.useState(false);
  const [expTitle, setExpTitle] = React.useState('');
  const [expText, setExpText] = React.useState('');
  const [expBusy, setExpBusy] = React.useState(false);

  const doExport = async (title: string, kind: 'panel' | 'all', rowId?: number) => {
    setExpTitle(title);
    setExpText('');
    setExpOpen(true);
    setExpBusy(true);
    const q = kind === 'panel' ? `kind=panel&row_id=${rowId ?? 0}` : 'kind=all';
    const r = await api<AccountsExportData>(`/api/bot/accounts/export?${q}`);
    setExpBusy(false);
    if (r.ok) setExpText(JSON.stringify(r.data, null, 2));
    else setExpText(`تعذر التصدير: ${r.error}`);
  };

  const copyExport = async () => {
    try {
      await navigator.clipboard.writeText(expText);
      setOkMsg('نُسخ JSON التصدير إلى الحافظة');
    } catch {
      setErrMsg('فشل النسخ التلقائي — حدد النص وانسخه يدوياً');
    }
  };

  const downloadExport = () => {
    const url = URL.createObjectURL(new Blob([expText], { type: 'application/json;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = `br7_accounts_export_${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  // ══ الأفعال التشغيلية عبر /api/bot/accounts/action ══
  const runAccountAction = async (
    it: AccountItem,
    action: AccountActionName,
    extra: { enable?: boolean; value?: number | string } = {},
  ): Promise<boolean> => {
    const key = `${itemKey(it)}:${action}`;
    setBusyKey(key);
    setErrMsg(null);
    setOkMsg(null);
    const r = await api<AccountActionResultData>('/api/bot/accounts/action', {
      method: 'POST',
      body: JSON.stringify({
        kind: it.kind,
        ...(it.kind === 'panel' ? { row_id: it.row_id } : { prefix: it.prefix }),
        action,
        ...(extra.enable !== undefined ? { enable: extra.enable } : {}),
        ...(extra.value !== undefined ? { value: extra.value } : {}),
      }),
    });
    setBusyKey(null);
    if (!r.ok) {
      setErrMsg(`فشل «${ACT_LABEL[action]}»: ${r.error}`);
      return false;
    }
    if (!r.data.success) {
      setErrMsg(`«${ACT_LABEL[action]}»: ${r.data.message}`);
      return false;
    }
    setOkMsg(`«${ACT_LABEL[action]}»: ${r.data.message}`);
    ov.reload();
    s24.reload();
    return true;
  };

  const runFromMenu = async (it: AccountItem, action: AccountActionName, extra?: { enable?: boolean; value?: number | string }) => {
    await runAccountAction(it, action, extra ?? {});
    setMenu(null);
  };

  // ══ تعديل الحساب (النافذة الحالية موسّعة: الاسم/الحالة/الأولوية/الرئيسي/المراقبة + الوصف) ══
  const [editing, setEditing] = React.useState<EditTarget | null>(null);

  const openEditItem = (it: AccountItem) => {
    setEditing({
      rowId: it.row_id ?? 0,
      phoneLabel: it.phone_masked,
      origDisplayName: it.name || '',
      origStatus: it.status || '',
      origPriority: it.priority ?? 0,
      origMonitoring: it.monitoring_enabled ? 1 : 0,
      origIsMain: it.is_main ? 1 : 0,
      origDescription: it.description ?? null,
      form: {
        displayName: it.name || '',
        status: it.status || '',
        priority: String(it.priority ?? 0),
        monitoring: it.monitoring_enabled ? '1' : '0',
        isMain: it.is_main ? '1' : '0',
        description: it.description || '',
      },
    });
    setOkMsg(null);
    setErrMsg(null);
  };

  const openEditDb = (a: DbAccount) => {
    setEditing({
      rowId: a.id,
      phoneLabel: a.phone,
      origDisplayName: a.display_name,
      origStatus: a.status,
      origPriority: a.priority,
      origMonitoring: a.monitoring_enabled ?? 1,
      origIsMain: a.is_main ?? 0,
      origDescription: null,
      form: {
        displayName: a.display_name || '',
        status: a.status || '',
        priority: String(a.priority ?? 0),
        monitoring: String(a.monitoring_enabled ?? 1),
        isMain: String(a.is_main ?? 0),
        description: '',
      },
    });
    setOkMsg(null);
    setErrMsg(null);
  };

  const saveEdit = async () => {
    if (!editing) return;
    setBusy(true);
    setErrMsg(null);
    const f = editing.form;
    // نفس منطق الحفظ الحالي: PATCH على panel_accounts + toggle المراقبة على المحرك
    const body: Record<string, unknown> = {};
    if (f.displayName !== (editing.origDisplayName || '')) body.display_name = f.displayName || null;
    if (Number(f.priority) !== (editing.origPriority ?? 0)) body.priority = Number(f.priority);
    if (f.status !== (editing.origStatus || '')) body.status = f.status || null;
    if (Number(f.isMain) !== (editing.origIsMain ?? 0)) body.is_main = Number(f.isMain);
    let patchOk = true;
    if (Object.keys(body).length) {
      const r = await fetch(`/api/db/panel_accounts/${editing.rowId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const j = (await r.json()) as { ok: boolean; error?: string };
      patchOk = j.ok;
      if (!j.ok) setErrMsg(`فشل حفظ البيانات: ${j.error || r.status}`);
    }
    let toggleOk = true;
    const monChanged = Number(f.monitoring) !== (editing.origMonitoring ?? 1);
    if (monChanged) {
      const r = await fetch('/api/bot/accounts/row', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ row_id: editing.rowId, action: 'toggle', enable: Number(f.monitoring) === 1 }),
      });
      const j = (await r.json()) as { ok: boolean; error?: string };
      toggleOk = j.ok;
      if (!j.ok) setErrMsg((m) => `${m ? m + ' — ' : ''}فشل تطبيق المراقبة على المحرك: ${j.error || r.status}`);
    }
    // الوصف الجديد: يُحفظ على المحرك عبر action=set_description (ليس عموداً مكشوفاً في DB API)
    let descOk = true;
    const descChanged = editing.origDescription !== null && (f.description || '') !== (editing.origDescription || '');
    if (descChanged) {
      const r = await api<AccountActionResultData>('/api/bot/accounts/action', {
        method: 'POST',
        body: JSON.stringify({ kind: 'panel', row_id: editing.rowId, action: 'set_description', value: f.description || '' }),
      });
      descOk = r.ok && r.data.success;
      if (!descOk) setErrMsg((m) => `${m ? m + ' — ' : ''}فشل حفظ الوصف على المحرك: ${r.ok ? r.data.message : r.error}`);
    }
    setBusy(false);
    if (patchOk && toggleOk && descOk) {
      setOkMsg(
        monChanged
          ? 'حُفظ فعلياً وطُبّقت المراقبة فوراً على المحرك (spawn/stop)'
          : descChanged
            ? 'حُفظ فعلياً في panel_accounts + وصف الحساب على المحرك'
            : 'حُفظ فعلياً في panel_accounts',
      );
      setEditing(null);
      refreshAll();
    }
  };

  // ══ الحذف — النافذة الحالية كما هي عبر /api/bot/accounts/row delete (super_admin) ══
  const [deleting, setDeleting] = React.useState<DeleteTarget | null>(null);

  const deleteRow = async () => {
    if (!deleting) return;
    setBusy(true);
    const r = await fetch('/api/bot/accounts/row', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ row_id: deleting.id, action: 'delete' }),
    });
    const j = (await r.json()) as { ok: boolean; error?: string; data?: { monitorStop?: string } };
    setBusy(false);
    if (j.ok) {
      const stop = j.data?.monitorStop;
      setOkMsg(
        stop === 'deferred_engine_asleep'
          ? `حُذف الحساب #${deleting.id} فعلياً من panel_accounts — المحرك نائم حالياً فيتوقف مراقبه تلقائياً عند استيقاظه`
          : `حُذف الحساب #${deleting.id} فعلياً من panel_accounts وأُوقفت مراقبته على المحرك`,
      );
      setDeleting(null);
      refreshAll();
    } else {
      setErrMsg(`فشل الحذف: ${j.error || r.status}`);
      setDeleting(null);
    }
  };

  // ══ معالج الربط الحقيقي — محفوظ كما هو (نفس النداءات والمنطق) ══
  const [wizard, setWizard] = React.useState(false);
  const [wStep, setWStep] = React.useState<WStep>('phone');
  const [wPhone, setWPhone] = React.useState('');
  // v18.9.0: api_id/api_hash مخصّصة اختيارية — تطبيق API الخاص بالحساب (BR7Manager)
  const [wApiId, setWApiId] = React.useState('');
  const [wApiHash, setWApiHash] = React.useState('');
  const [wOpId, setWOpId] = React.useState<string | null>(null);
  const [wCode, setWCode] = React.useState('');
  const [wPassword, setWPassword] = React.useState('');
  const [wBusy, setWBusy] = React.useState(false);
  const [wErr, setWErr] = React.useState<string | null>(null);
  const [wInfo, setWInfo] = React.useState<string | null>(null);
  const [wMe, setWMe] = React.useState<{ id: number; name: string; username?: string | null; phone: string } | null>(null);
  const [wRowId, setWRowId] = React.useState<number | null>(null);

  const resetWizard = () => {
    setWStep('phone');
    setWPhone('');
    setWApiId('');
    setWApiHash('');
    setWOpId(null);
    setWCode('');
    setWPassword('');
    setWBusy(false);
    setWErr(null);
    setWInfo(null);
    setWMe(null);
    setWRowId(null);
  };

  const openWizard = () => {
    resetWizard();
    setWizard(true);
  };

  /** إعادة مصادقة حساب يحتاجها: المعالج نفسه معبأً بالرقم المقنّع كإرشاد فقط. */
  const openReAuth = (it: AccountItem) => {
    resetWizard();
    setWPhone(it.phone_masked);
    setWInfo('إعادة مصادقة: الرقم أعلاه مقنَّع للإرشاد فقط — استبدله بالرقم الكامل بنفس الصيغة ثم أرسل رمز التأكيد');
    setWizard(true);
  };

  const callLink = async (body: Record<string, unknown>) => {
    const r = await fetch('/api/bot/accounts/link', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return (await r.json()) as { ok: boolean; data?: { op?: LinkOp | null; cancelled?: boolean | null }; error?: string };
  };

  /** بعد انقطاع الاستجابة (مهلة Vercel أثناء التفعيل) — نستعلم الحقيقة من المحرك بدل افتراض فشل. */
  const pollStatus = async (opId: string): Promise<LinkOp | null> => {
    const r = await fetch(`/api/bot/accounts/link?op_id=${encodeURIComponent(opId)}`);
    const j = (await r.json()) as { ok: boolean; data?: { op?: LinkOp | null }; error?: string };
    return j.ok ? j.data?.op || null : null;
  };

  const startLink = async () => {
    setWBusy(true);
    setWErr(null);
    setWInfo(null);
    // v18.9.0: API المخصصة اختيارية — تُرسل فقط إن امتلكت الاثنان معاً
    const apiIdTrim = wApiId.trim();
    const apiHashTrim = wApiHash.trim();
    const extra: Record<string, string> = {};
    if (apiIdTrim || apiHashTrim) {
      if (!apiIdTrim || !apiHashTrim) {
        setWBusy(false);
        setWErr('للتطبيق المخصص أدخل API_ID وAPI_HASH معاً — أو اترك الحقلين فارغين');
        return;
      }
      extra.api_id = apiIdTrim;
      extra.api_hash = apiHashTrim;
    }
    const j = await callLink({ action: 'start', phone: wPhone.trim(), ...extra });
    setWBusy(false);
    if (j.ok && j.data?.op) {
      if (j.data.op.state === 'waiting_code') {
        setWOpId(j.data.op.op_id);
        setWStep('code');
        setWInfo(`أُرسل رمز التأكيد إلى ${j.data.op.phone || wPhone} عبر تيليجرام — TTL العملية 15 دقيقة`);
      } else {
        setWErr(j.data.op.error_message || j.data.op.error_code || 'فشل غير محدد');
      }
    } else {
      setWErr(j.error || 'فشل غير محدد');
    }
  };

  const finishLink = (op: LinkOp | null) => {
    if (op && terminalState(op.state)) {
      setWMe(op.me || null);
      setWRowId(op.account_row_id ?? null);
      setWStep('done');
      dbq.reload();
      ov.reload();
      s24.reload();
      return true;
    }
    return false;
  };

  const submitCode = async () => {
    if (!wOpId) return;
    setWBusy(true);
    setWErr(null);
    setWInfo('جارٍ التحقق وإنشاء الجلسة المشفرة… قد يستغرق حتى دقيقة');
    let j = await callLink({ action: 'code', op_id: wOpId, code: wCode.trim() });
    let op = j.ok ? j.data?.op || null : null;
    // مهلة الوسيط أثناء تفعيل المراقبة لا تعني فشل المصادقة — الحقيقة من المحرك
    if (!j.ok && (j.error || '').includes('engine_unreachable') && wOpId) {
      op = await pollStatus(wOpId);
    }
    setWBusy(false);
    setWInfo(null);
    if (op && finishLink(op)) return;
    if (op?.state === 'waiting_password') {
      setWStep('password');
      setWInfo('الحساب محمي بكلمة مرور 2FA — أدخلها لإكمال الربط');
      return;
    }
    if (op?.state === 'waiting_code') {
      setWErr(`الرمز غير صحيح — المحاولات المتبقية: ${op.attempts_left_code ?? 0}`);
      return;
    }
    setWErr(j.error || op?.error_message || op?.error_code || 'فشل غير محدد');
  };

  const submitPassword = async () => {
    if (!wOpId) return;
    setWBusy(true);
    setWErr(null);
    setWInfo('جارٍ التحقق وإنشاء الجلسة المشفرة… قد يستغرق حتى دقيقة');
    let j = await callLink({ action: 'password', op_id: wOpId, password: wPassword });
    let op = j.ok ? j.data?.op || null : null;
    if (!j.ok && (j.error || '').includes('engine_unreachable') && wOpId) {
      op = await pollStatus(wOpId);
    }
    setWBusy(false);
    setWInfo(null);
    if (op && finishLink(op)) return;
    if (op?.state === 'waiting_password') {
      setWErr(`كلمة المرور غير صحيحة — المحاولات المتبقية: ${op.attempts_left_password ?? 0}`);
      return;
    }
    setWErr(j.error || op?.error_message || op?.error_code || 'فشل غير محدد');
  };

  const cancelWizard = async () => {
    if (wOpId) {
      await callLink({ action: 'cancel', op_id: wOpId });
    }
    setWizard(false);
    resetWizard();
  };

  // ══ قائمة الإجراءات لكل صف ══
  const renderMenuItems = (it: AccountItem) => {
    const k = itemKey(it);
    const busyOf = (a: AccountActionName) => busyKey === `${k}:${a}`;
    return (
      <>
        {canEdit &&
          (it.monitoring_enabled ? (
            <MenuBtn
              onClick={() => {
                setMenu(null);
                setConfirming({
                  title: `إيقاف المراقبة — ${it.name}`,
                  body: (
                    <>
                      سيُوقف مراقبة الحساب <b>{it.phone_masked}</b> فوراً على المحرك (stop للمراقب) وتُحدّث حالة الصف.
                      يمكنك إعادة تفعيلها لاحقاً من القائمة نفسها.
                    </>
                  ),
                  confirmLabel: 'إيقاف المراقبة',
                  danger: true,
                  run: () => runAccountAction(it, 'toggle', { enable: false }),
                });
              }}
            >
              إيقاف المراقبة
            </MenuBtn>
          ) : (
            <MenuBtn
              onClick={() => runFromMenu(it, 'toggle', { enable: true })}
              disabled={busyOf('toggle')}
              busy={busyOf('toggle')}
            >
              تفعيل المراقبة
            </MenuBtn>
          ))}
        {canEdit && (
          <MenuBtn
            onClick={() => {
              setMenu(null);
              setConfirming({
                title: `إيقاف مؤقت — ${it.name}`,
                body: (
                  <>
                    سيُرسل أمر الإيقاف المؤقت إلى المحرك للحساب <b>{it.phone_masked}</b>. الرد الفعلي (نجاح/رفض/رسالة
                    السبب) يعود من المحرك ويُعرض كما هو.
                  </>
                ),
                confirmLabel: 'إيقاف مؤقت',
                danger: true,
                run: () => runAccountAction(it, 'stop'),
              });
            }}
            disabled={busyOf('stop')}
          >
            إيقاف مؤقت
          </MenuBtn>
        )}
        {canEdit && (
          <MenuBtn onClick={() => runFromMenu(it, 'reconnect')} disabled={busyOf('reconnect')} busy={busyOf('reconnect')}>
            إعادة اتصال
          </MenuBtn>
        )}
        {canEdit && (
          <MenuBtn onClick={() => runFromMenu(it, 'test')} disabled={busyOf('test')} busy={busyOf('test')}>
            اختبار اتصال
          </MenuBtn>
        )}
        {canEdit && !it.is_main && (
          <MenuBtn
            onClick={() => {
              setMenu(null);
              setConfirming({
                title: `تعيين رئيسي — ${it.name}`,
                body: (
                  <>
                    سيُعيَّن الحساب <b>{it.phone_masked}</b> كحساب رئيسي على المحرك — قد يُلغي رئاسة حساب آخر حسب منطق
                    المحرك. الرد الفعلي يعود من المحرك.
                  </>
                ),
                confirmLabel: 'تعيين رئيسي',
                run: () => runAccountAction(it, 'set_main'),
              });
            }}
            disabled={busyOf('set_main')}
          >
            تعيين رئيسي
          </MenuBtn>
        )}
        {canEdit && it.kind === 'panel' && it.status === 'needs_relogin' && (
          <MenuBtn
            onClick={() => {
              setMenu(null);
              openReAuth(it);
            }}
          >
            إعادة مصادقة (فتح معالج الربط)
          </MenuBtn>
        )}
        <MenuBtn
          onClick={() => {
            setMenu(null);
            setActivityFor(it);
          }}
        >
          سجل النشاط
        </MenuBtn>
        {canEdit && it.kind === 'panel' && (
          <MenuBtn
            onClick={() => {
              setMenu(null);
              doExport(`الحساب #${it.row_id}`, 'panel', it.row_id);
            }}
          >
            تصدير JSON لهذا الحساب
          </MenuBtn>
        )}
        {isSuper && it.kind === 'panel' && (
          <MenuBtn
            danger
            onClick={() => {
              setMenu(null);
              setDeleting({ id: it.row_id ?? 0, phone: it.phone_masked, status: it.status });
            }}
          >
            حذف نهائي
          </MenuBtn>
        )}
      </>
    );
  };

  const renderActions = (it: AccountItem) => {
    const isMenuOpen = Boolean(menu && itemKey(menu.item) === itemKey(it));
    return (
      <div className="flex items-center gap-1">
        <Btn variant="ghost" onClick={() => openDetail(it)}>
          تفاصيل
        </Btn>
        {it.kind === 'panel' && canEdit && (
          <Btn variant="ghost" onClick={() => openEditItem(it)}>
            تعديل
          </Btn>
        )}
        <button
          type="button"
          onClick={(e) => toggleMenu(it, e.currentTarget)}
          aria-expanded={isMenuOpen}
          className="rounded-lg border border-panel-border px-3 py-2 text-sm font-medium text-panel-text transition hover:bg-panel-border/40"
        >
          ⋮ إجراءات
        </button>
      </div>
    );
  };

  const rows = pageItems;
  const dbRows = dbq.data?.rows || [];

  return (
    <div className="space-y-4">
      {/* ══ ترويسة الوحدة ══ */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-lg font-black">إدارة حسابات Telegram — وحدة إدارة متكاملة</h1>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-panel-muted">آخر تحديث: {lastUpdate ? lastUpdate.toLocaleTimeString('ar') : '—'}</span>
          <Btn variant={auto ? 'ok' : 'ghost'} onClick={() => setAuto((v) => !v)}>
            التحديث التلقائي: {auto ? 'مفعّل (30 ثانية)' : 'موقوف'}
          </Btn>
          <Gate role={me?.role} min="admin">
            <Btn onClick={openWizard}>إضافة حساب</Btn>
          </Gate>
          <Gate role={me?.role} min="admin">
            <Btn variant="ghost" onClick={() => doExport('كل الحسابات (panel + env)', 'all')}>
              تصدير الكل
            </Btn>
          </Gate>
          <Btn variant="ghost" onClick={refreshAll}>
            تحديث
          </Btn>
        </div>
      </div>

      {dbq.error && <div className="text-sm text-panel-bad">خطأ قراءة قاعدة البيانات: {dbq.error}</div>}
      {ovError && !engineDown && <ErrorText>{`فشل جلب النظرة الشاملة من المحرك: ${ovError}`}</ErrorText>}
      <OkText>{okMsg}</OkText>
      <ErrorText>{errMsg}</ErrorText>

      {engineDown && (
        <>
          <Card className="border-panel-warn/40">
            <div className="text-sm font-bold text-panel-warn">
              المحرك غير متاح حالياً — الإحصائيات الحية متوقفة، بيانات قاعدة البيانات تبقى متاحة
            </div>
            <div className="mt-1 text-xs text-panel-muted">
              السبب الفني: {ovError} — تُعاد المحاولة {auto ? 'تلقائياً كل 30 ثانية' : 'عند الضغط على «تحديث»'}.
            </div>
          </Card>
          <Card title={`الحسابات من قاعدة البيانات (${dbRows.length}) — عرض مبسط بدون المحرك`}>
            {dbq.loading && !dbq.data ? (
              <div className="text-sm text-panel-muted">جارٍ التحميل…</div>
            ) : dbRows.length === 0 ? (
              <div className="text-sm text-panel-muted">لا حسابات في panel_accounts بعد</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr className="text-panel-muted">
                      <th className="p-2 text-right">#</th>
                      <th className="p-2 text-right">الهاتف</th>
                      <th className="p-2 text-right">الاسم</th>
                      <th className="p-2 text-right">المعرف</th>
                      <th className="p-2 text-right">الحالة</th>
                      <th className="p-2 text-right">المراقبة</th>
                      <th className="p-2 text-right">الأولوية</th>
                      <th className="p-2 text-right">رئيسي</th>
                      <th className="p-2 text-right">آخر خطأ</th>
                      <th className="p-2"></th>
                    </tr>
                  </thead>
                  <tbody>
                    {dbRows.map((a) => (
                      <tr key={a.id} className="border-t border-panel-border/40 hover:bg-panel-border/20">
                        <td className="p-2">{a.id}</td>
                        <td className="p-2 font-bold" dir="ltr">{a.phone}</td>
                        <td className="p-2">{a.display_name || '—'}</td>
                        <td className="p-2" dir="ltr">{a.username || a.tg_user_id || '—'}</td>
                        <td className="p-2">
                          <StatusBadge status={a.status || '—'} />
                        </td>
                        <td className="p-2">
                          {a.monitoring_enabled === 1 ? <Badge tone="ok">مفعّلة</Badge> : <Badge tone="warn">موقوفة</Badge>}
                        </td>
                        <td className="p-2">{a.priority ?? '—'}</td>
                        <td className="p-2">{a.is_main === 1 ? <Badge tone="ok">رئيسي</Badge> : ''}</td>
                        <td className="p-2 max-w-40 truncate text-panel-bad" title={a.last_error || undefined}>{a.last_error || '—'}</td>
                        <td className="p-2">
                          <div className="flex gap-1">
                            <Gate role={me?.role} min="admin">
                              <Btn variant="ghost" onClick={() => openEditDb(a)}>تعديل</Btn>
                            </Gate>
                            <Gate role={me?.role} min="super_admin">
                              <Btn variant="ghost" onClick={() => setDeleting({ id: a.id, phone: a.phone, status: a.status })}>حذف</Btn>
                            </Gate>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}

      {!engineDown && (
        <>
          {/* ══ لوحة الإحصائيات (من overview.stats) + توزيع الحالات ══ */}
          <Card
            title={`إحصائيات الحسابات — حية من المحرك${
              ov.data?.engine ? ` · ${ov.data.engine.version} · يعمل منذ ${fmtUptime(ov.data.engine.uptime_s)}` : ''
            }`}
          >
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
              <Stat label="إجمالي الحسابات" value={stats.total} hint="panel + env" />
              <Stat label="النشطة" value={stats.active} tone="ok" />
              <Stat label="المتصلة" value={stats.connected} tone="ok" />
              <Stat label="غير المتصلة" value={stats.disconnected} tone="warn" />
              <Stat
                label="تحتاج تدخل"
                value={stats.need_attention}
                tone="bad"
                hint={`إعادة مصادقة: ${stats.needs_relogin} · أخطاء: ${stats.error}`}
              />
              <Stat label="المراقبة مفعّلة عليها" value={stats.monitoring_on} hint={`متوقفة: ${Math.max(0, stats.total - stats.monitoring_on)}`} />
            </div>
            <div className="mt-4">
              <div className="mb-2 text-xs text-panel-muted">
                توزيع الحالات{!s24.data?.distribution?.length && items.length > 0 ? ' — مشتق صادقاً من القائمة الحية (stats24 غير متاح الآن)' : ''}
              </div>
              <DistributionBar dist={distribution} />
            </div>
          </Card>

          {/* ══ مخططات سريعة من stats24 ══ */}
          <div className="grid gap-3 lg:grid-cols-2">
            <Card title="نشاط آخر 24 ساعة — متصلة/انقطاعات/تنبيهات/أخطاء (SVG)">
              {s24.data ? (
                <ActivityBars buckets={s24.data.activity24} />
              ) : s24.error ? (
                <div className="text-xs text-panel-bad">إحصائيات 24 ساعة غير متاحة الآن: {s24.error}</div>
              ) : (
                <div className="text-xs text-panel-muted">جارٍ التحميل…</div>
              )}
            </Card>
            <Card title="أعلى الحسابات نشاطاً (أحداث مستلمة)">
              {s24.data ? (
                <PerAccountBars rows={s24.data.per_account} />
              ) : s24.error ? (
                <div className="text-xs text-panel-bad">بيانات كل حساب غير متاحة الآن: {s24.error}</div>
              ) : (
                <div className="text-xs text-panel-muted">جارٍ التحميل…</div>
              )}
            </Card>
          </div>

          {/* ══ الجدول الرئيسي: بحث + فلاتر + ترتيب + pagination ══ */}
          <Card title={`الحسابات (${filteredSorted.length}) — قائمة حية من المحرك`}>
            <div className="space-y-2">
              <Input
                placeholder="بحث فوري: هاتف / اسم / معرف / رقم الصف أو prefix / Telegram ID"
                value={searchRaw}
                onChange={(e) => setSearchRaw(e.target.value)}
              />
              <div className="flex flex-wrap gap-1.5">
                {FILTERS.map((f) => (
                  <button
                    key={f.key}
                    type="button"
                    onClick={() => setFilter(f.key)}
                    aria-pressed={filter === f.key}
                    className={`rounded-full border px-3 py-1 text-xs transition ${
                      filter === f.key
                        ? 'border-panel-accent bg-panel-accent/15 text-panel-accent'
                        : 'border-panel-border text-panel-muted hover:text-panel-text'
                    }`}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-panel-muted">ترتيب:</span>
                <Select className="w-56" value={sortKey} onChange={(e) => setSortKey(e.target.value as SortKey)} aria-label="ترتيب القائمة">
                  <option value="priority">الأولوية والرئاسة</option>
                  <option value="created">تاريخ الإضافة</option>
                  <option value="activity">آخر نشاط</option>
                  <option value="connection">حالة الاتصال</option>
                  <option value="errors">عدد الأخطاء</option>
                </Select>
              </div>
            </div>

            {ov.loading && !ov.data ? (
              <div className="mt-3 text-sm text-panel-muted">جارٍ التحميل…</div>
            ) : filteredSorted.length === 0 ? (
              <div className="mt-3 text-sm text-panel-muted">
                لا حسابات مطابقة — عدّل البحث/الفلاتر أو افتح «إضافة حساب» لربط أول حساب عبر تيليجرام
              </div>
            ) : (
              <>
                {/* جدول كامل على الشاشات المتوسطة فأعلى */}
                <div className="mt-3 hidden overflow-x-auto sm:block">
                  <table className="w-full min-w-[980px] text-xs">
                    <thead>
                      <tr className="text-panel-muted">
                        <th className="p-2 text-right"># الداخلي</th>
                        <th className="p-2 text-right">الهاتف</th>
                        <th className="p-2 text-right">الاسم</th>
                        <th className="p-2 text-right">Username</th>
                        <th className="p-2 text-right">Telegram ID</th>
                        <th className="p-2 text-right">الحالة</th>
                        <th className="p-2 text-right">الاتصال</th>
                        <th className="p-2 text-right">الجلسة</th>
                        <th className="p-2 text-right">المراقبة</th>
                        <th className="p-2 text-right">الأولوية</th>
                        <th className="p-2 text-right">رئيسي</th>
                        <th className="p-2 text-right">آخر نشاط</th>
                        <th className="p-2 text-right">آخر خطأ</th>
                        <th className="p-2">إجراءات</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((it) => (
                        <tr key={itemKey(it)} className="border-t border-panel-border/40 hover:bg-panel-border/20">
                          <td className="p-2 text-panel-muted">
                            {it.kind === 'panel' ? `#${it.row_id}` : <span dir="ltr">{it.prefix || 'env'}</span>}
                          </td>
                          <td className="p-2 font-bold" dir="ltr">{it.phone_masked}</td>
                          <td className="p-2">{it.name}</td>
                          <td className="p-2" dir="ltr">{it.username || '—'}</td>
                          <td className="p-2" dir="ltr">{it.tg_user_id ?? '—'}</td>
                          <td className="p-2">
                            <StatusBadge status={it.status} />
                          </td>
                          <td className="p-2">
                            <ConnCell connected={it.connected} />
                          </td>
                          <td className="p-2 text-panel-muted">{it.session_state || '—'}</td>
                          <td className="p-2">
                            {it.monitoring_enabled ? <Badge tone="ok">مفعّلة</Badge> : <Badge tone="warn">موقوفة</Badge>}
                          </td>
                          <td className="p-2">{it.priority ?? '—'}</td>
                          <td className="p-2">{it.is_main ? <Badge tone="ok">رئيسي</Badge> : '—'}</td>
                          <td className="p-2">
                            {it.last_active_at
                              ? relFromEpoch(it.last_active_at)
                              : it.last_event_age_s !== null && it.last_event_age_s !== undefined
                                ? relAge(it.last_event_age_s)
                                : '—'}
                          </td>
                          <td
                            className="max-w-40 truncate text-panel-bad"
                            title={it.last_error ? `${it.last_error}${it.last_error_at ? ` — ${fmtEpoch(it.last_error_at)}` : ''}` : undefined}
                          >
                            {it.last_error || '—'}
                          </td>
                          <td className="p-2">{renderActions(it)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {/* بطاقات بديلة على الشاشات الضيقة */}
                <div className="mt-3 space-y-2 sm:hidden">
                  {rows.map((it) => (
                    <div key={itemKey(it)} className="rounded-xl border border-panel-border bg-panel-bg p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs text-panel-muted">
                          {it.kind === 'panel' ? `#${it.row_id}` : <span dir="ltr">{it.prefix}</span>}
                        </span>
                        <StatusBadge status={it.status} />
                      </div>
                      <div className="mt-1 text-sm font-bold text-panel-text">
                        {it.name} {it.is_main && <Badge tone="ok">رئيسي</Badge>}
                      </div>
                      <div className="mt-0.5 text-xs text-panel-muted" dir="ltr">
                        {it.phone_masked} · {it.username || '—'} · {it.tg_user_id ?? '—'}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
                        <ConnCell connected={it.connected} />
                        {it.monitoring_enabled ? <Badge tone="ok">مراقبة</Badge> : <Badge tone="warn">بلا مراقبة</Badge>}
                        <span className="text-panel-muted">أولوية: {it.priority ?? '—'}</span>
                        <span className="text-panel-muted">الجلسة: {it.session_state || '—'}</span>
                      </div>
                      <div className="mt-1 text-xs text-panel-muted">
                        آخر نشاط:{' '}
                        {it.last_active_at
                          ? relFromEpoch(it.last_active_at)
                          : it.last_event_age_s !== null && it.last_event_age_s !== undefined
                            ? relAge(it.last_event_age_s)
                            : '—'}
                        {it.last_error ? ` · خطأ: ${it.last_error.slice(0, 40)}` : ''}
                      </div>
                      <div className="mt-2">{renderActions(it)}</div>
                    </div>
                  ))}
                </div>

                <div className="mt-3 flex items-center justify-between gap-2">
                  <Btn variant="ghost" disabled={safePage <= 1} onClick={() => setPage(safePage - 1)}>
                    السابق
                  </Btn>
                  <span className="text-xs text-panel-muted">
                    صفحة {safePage} / {totalPages} — {filteredSorted.length} حساب ({PAGE_SIZE} لكل صفحة)
                  </span>
                  <Btn variant="ghost" disabled={safePage >= totalPages} onClick={() => setPage(safePage + 1)}>
                    التالي
                  </Btn>
                </div>
              </>
            )}
          </Card>
        </>
      )}

      {/* ══ قدرات الوحدة — نصوص محدثة تعكس المنفذ فعلاً ══ */}
      <Card title="قدرات وحدة الحسابات — الصدق أولاً">
        <div className="space-y-2 text-xs">
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> نظرة شاملة حية من المحرك: قائمة الحسابات (panel و env) + إحصائيات + معلومات العملية — تحديث تلقائي 30 ثانية</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> إحصائيات 24 ساعة: توزيع الحالات + نشاط بالساعة (متصلة/انقطاعات/تنبيهات/أخطاء) + نشاط كل حساب</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> تفاصيل كاملة لكل حساب بأقسام ديناميكية (أساسي/اتصال/تشغيل/إحصائيات) — من /service/accounts/detail</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> سجل نشاط حقيقي لكل حساب مع pagination من جانب المحرك (limit ≤ 50)</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> أفعال تشغيلية فورية: تفعيل/إيقاف المراقبة، إيقاف مؤقت، إعادة اتصال، اختبار، تعيين رئيسي، أولوية، وصف — كلها بتدقيق في audit_logs</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> تصدير JSON آمن (أعمدة آمنة فقط) لحساب واحد أو للكل — admin فقط</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> إضافة حساب حقيقية: هاتف → OTP → 2FA → جلسة مشفرة Fernet → حفظ دائم + تفعيل فوري على المحرك (§3.3)</div>
          <div className="flex items-center gap-2"><ModeBadge mode="live" /> تعديل بيانات الصف (الاسم/الحالة/الأولوية/الرئيسي/المراقبة) على panel_accounts + حذف بمسار مزدوج (super_admin)</div>
          <div className="flex items-center gap-2"><ModeBadge mode="contract" /> إعادة مصادقة آلية مجدولة — الإعادة حالياً يدوية عبر المعالج عند حالة needs_relogin</div>
        </div>
        <ContractNote>
          حماية الجلسات: session_encrypted/api_hash_encrypted غير قابلة للقراءة من اللوحة (سماحية أعمدة على الخادم) — لا Session String يظهر أبداً،
          وOTP/كلمة 2FA تعيشان في ذاكرة المحرك حصراً ولا يُسجَّلان. الهاتف يُعرض مقنَّعاً في القائمة الحية من المحرك.
        </ContractNote>
      </Card>

      {/* ══ نافذة التفاصيل الموسعة — 5 أقسام + سجل الأحداث داخلها ══ */}
      <Modal
        open={detailFor !== null}
        title={`تفاصيل الحساب — ${detailFor?.name || ''}`}
        onClose={() => setDetailFor(null)}
        className="max-w-2xl"
      >
        <div className="max-h-[70vh] space-y-3 overflow-y-auto pe-1">
          {detailFor && (
            <>
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={detailFor.status} />
                <ConnCell connected={detailFor.connected} />
                {detailFor.is_main && <Badge tone="ok">رئيسي</Badge>}
                {detailFor.monitoring_enabled ? <Badge tone="ok">المراقبة مفعّلة</Badge> : <Badge tone="warn">المراقبة موقوفة</Badge>}
                <span className="text-[11px] text-panel-muted">
                  {detailFor.kind === 'panel' ? `صف panel_accounts #${detailFor.row_id}` : `حساب env — ${detailFor.prefix}`}
                </span>
              </div>
              <div className="rounded-xl border border-panel-border bg-panel-bg p-3">
                <Row k="الهاتف (مقنَّع)"><span dir="ltr">{detailFor.phone_masked}</span></Row>
                <Row k="الاسم">{detailFor.name}</Row>
                <Row k="آخر نشاط">
                  {detailFor.last_active_at
                    ? `${fmtEpoch(detailFor.last_active_at)} (${relFromEpoch(detailFor.last_active_at)})`
                    : detailFor.last_event_age_s !== null && detailFor.last_event_age_s !== undefined
                      ? relAge(detailFor.last_event_age_s)
                      : '—'}
                </Row>
                <Row k="أُضيف في">{fmtEpoch(detailFor.created_at)}</Row>
                {detailFor.last_error && (
                  <Row k="آخر خطأ">
                    {detailFor.last_error}
                    {detailFor.last_error_at ? ` — ${fmtEpoch(detailFor.last_error_at)}` : ''}
                  </Row>
                )}
              </div>
              {detailLoading && <div className="text-xs text-panel-muted">جارٍ جلب التفاصيل الحية من المحرك…</div>}
              {detailErr && <ErrorText>{detailErr}</ErrorText>}
              {detailData && (
                <>
                  <DetailSection title="أ. المعلومات الأساسية" data={detailData.sections.basic} />
                  <DetailSection title="ب. حالة الاتصال" data={detailData.sections.connection} />
                  <DetailSection title="ج. إعدادات التشغيل" data={detailData.sections.runtime} />
                  <DetailSection title="د. إحصائيات الحساب" data={detailData.sections.stats} />
                  {Object.keys(detailData.sections)
                    .filter((k) => !['basic', 'connection', 'runtime', 'stats'].includes(k))
                    .map((k) => (
                      <DetailSection key={k} title={`هـ. ${k}`} data={detailData.sections[k]} />
                    ))}
                  <div className="pt-1">
                    <Btn variant="ghost" onClick={() => setDetailShowLog((v) => !v)}>
                      {detailShowLog ? 'إخفاء سجل الأحداث' : 'سجل الأحداث'}
                    </Btn>
                  </div>
                  {detailShowLog && <ActivityPanel item={detailFor} limit={10} heightClass="max-h-64" />}
                </>
              )}
              <ContractNote>
                القيم أعلاه قادمة حرفياً من المحرك بصيغة {'{label:value}'} ديناميكية — الجلسة المشفرة لا تعود أبداً من /detail.
              </ContractNote>
            </>
          )}
        </div>
      </Modal>

      {/* ══ نافذة سجل النشاط المستقلة ══ */}
      <Modal
        open={activityFor !== null}
        title={`سجل نشاط الحساب — ${activityFor?.name || ''}`}
        onClose={() => setActivityFor(null)}
        className="max-w-2xl"
      >
        {activityFor && <ActivityPanel item={activityFor} limit={20} heightClass="max-h-96" />}
      </Modal>

      {/* ══ نافذة التصدير — JSON قابل للنسخ/التنزيل ══ */}
      <Modal open={expOpen} title={`تصدير JSON — ${expTitle}`} onClose={() => setExpOpen(false)} className="max-w-2xl">
        <div className="space-y-2">
          {expBusy && <div className="text-xs text-panel-muted">جارٍ جلب التصدير الآمن من المحرك…</div>}
          <TextArea readOnly rows={12} dir="ltr" value={expText} className="font-mono text-[11px]" />
          {!expBusy && expText && !expText.startsWith('تعذر') && (
            <div className="flex justify-end gap-2">
              <Btn variant="ghost" onClick={copyExport}>نسخ إلى الحافظة</Btn>
              <Btn variant="ghost" onClick={downloadExport}>تنزيل كملف</Btn>
            </div>
          )}
          <ContractNote>
            التصدير يمر عبر /api/bot/accounts/export (admin فقط) ويُلف export المحرك — أعمدة آمنة فقط: لا جلسات ولا
            api_hash ولا أسرار. التصدير يُسجَّل باسمك في سجل التدقيق.
          </ContractNote>
        </div>
      </Modal>

      {/* ══ نافذة تعديل الحساب — الموسّعة ══ */}
      <Modal open={editing !== null} title={`تعديل الحساب #${editing?.rowId ?? ''}${editing ? ` — ${editing.phoneLabel}` : ''}`} onClose={() => setEditing(null)}>
        {editing && (
          <div className="space-y-2">
            <label className="block text-xs text-panel-muted">الاسم المعروض
              <Input
                value={editing.form.displayName}
                onChange={(e) => setEditing({ ...editing, form: { ...editing.form, displayName: e.target.value } })}
                maxLength={64}
              />
            </label>
            <label className="block text-xs text-panel-muted">الحالة
              <Input
                value={editing.form.status}
                onChange={(e) => setEditing({ ...editing, form: { ...editing.form, status: e.target.value } })}
                placeholder="active | disabled | ..."
                maxLength={30}
              />
            </label>
            <label className="block text-xs text-panel-muted">الأولوية
              <Input
                type="number"
                min={0}
                max={100}
                value={editing.form.priority}
                onChange={(e) => setEditing({ ...editing, form: { ...editing.form, priority: e.target.value } })}
              />
            </label>
            {editing.origDescription !== null && (
              <label className="block text-xs text-panel-muted">الوصف — يُحفظ على المحرك عبر set_description
                <TextArea
                  rows={2}
                  maxLength={500}
                  value={editing.form.description}
                  onChange={(e) => setEditing({ ...editing, form: { ...editing.form, description: e.target.value } })}
                  placeholder="وصف تشغيلي للحساب (اختياري)"
                />
              </label>
            )}
            <label className="block text-xs text-panel-muted">المراقبة — تُطبَّق فوراً على المحرك
              <Select
                value={editing.form.monitoring}
                onChange={(e) => setEditing({ ...editing, form: { ...editing.form, monitoring: e.target.value } })}
              >
                <option value="1">مفعّلة</option>
                <option value="0">موقوفة</option>
              </Select>
            </label>
            <label className="block text-xs text-panel-muted">الحساب الرئيسي
              <Select
                value={editing.form.isMain}
                onChange={(e) => setEditing({ ...editing, form: { ...editing.form, isMain: e.target.value } })}
              >
                <option value="0">لا</option>
                <option value="1">نعم</option>
              </Select>
            </label>
            {errMsg && <ErrorText>{errMsg}</ErrorText>}
            <div className="flex justify-end gap-2 pt-2">
              <Btn variant="ghost" onClick={() => setEditing(null)}>إلغاء</Btn>
              <Btn disabled={busy} onClick={saveEdit}>{busy ? 'جارٍ الحفظ…' : 'حفظ فعلي'}</Btn>
            </div>
          </div>
        )}
      </Modal>

      {/* ══ نافذة تأكيد الحذف — كما هي عبر /api/bot/accounts/row ══ */}
      <Modal open={deleting !== null} title={`تأكيد حذف الحساب #${deleting?.id ?? ''}`} onClose={() => setDeleting(null)}>
        {deleting && (
          <div className="space-y-3">
            <div className="text-sm">
              سيُحذف الصف <b>{deleting.phone}</b> نهائياً من panel_accounts. الحذف يتم من اللوحة مباشرة: إن كان المحرك مستيقظاً يُوقَف مراقبه فوراً، وإن كان نائماً يتوقف مراقبه تلقائياً عند استيقاظه.
              {deleting.status === 'needs_relogin' && (
                <div className="mt-2 rounded-lg border border-panel-border bg-panel-bg p-2 text-xs text-panel-muted">
                  هذا الحساب حالته needs_relogin (جلسته غير قابلة لفك التشفير) — حذفه ثم إعادة إضافته عبر المعالج أعلاه هو مسار الإصلاح الصحيح، كله من اللوحة بلا خروج.
                </div>
              )}
            </div>
            <ContractNote>الحذف لا يلمس جلسات env (ACCOUNT_*) — وهي تُدار من صفحة Render في القائمة الرئيسية (إضافة/تعديل/حذف/استعادة مع حفظ مزدوج على Render وSupabase).</ContractNote>
            <div className="flex justify-end gap-2">
              <Btn variant="ghost" onClick={() => setDeleting(null)}>إلغاء</Btn>
              <Btn variant="danger" disabled={busy} onClick={deleteRow}>{busy ? 'جارٍ الحذف…' : 'حذف نهائي'}</Btn>
            </div>
          </div>
        )}
      </Modal>

      {/* ══ نافذة التأكيد العامة (الإيقاف/الرئاسة/أي فعل حساس) ══ */}
      {confirming && (
        <Modal open title={confirming.title} onClose={() => setConfirming(null)}>
          <div className="space-y-3">
            <div className="text-sm">{confirming.body}</div>
            <div className="flex justify-end gap-2">
              <Btn variant="ghost" onClick={() => setConfirming(null)}>إلغاء</Btn>
              <Btn
                variant={confirming.danger ? 'danger' : 'primary'}
                disabled={confirmBusy}
                onClick={async () => {
                  setConfirmBusy(true);
                  await confirming.run();
                  setConfirmBusy(false);
                  setConfirming(null);
                }}
              >
                {confirmBusy ? 'جارٍ التنفيذ…' : confirming.confirmLabel}
              </Btn>
            </div>
          </div>
        </Modal>
      )}

      {/* ══ خلفية إغلاق القائمة المنسدلة + القائمة نفسها (fixed حتى لا تُقص داخل الجدول) ══ */}
      {menu && (
        <>
          <div className="fixed inset-0 z-30" onClick={() => setMenu(null)} />
          <div
            className="fixed z-40 w-60 rounded-xl border border-panel-border bg-panel-surface p-1 shadow-2xl"
            style={{ top: menu.top, right: menu.right }}
            role="menu"
            aria-label="إجراءات الحساب"
          >
            {renderMenuItems(menu.item)}
          </div>
        </>
      )}

      {/* ══ معالج الربط الحقيقي — كما هو ══ */}
      <Modal open={wizard} title="إضافة حساب تيليجرام — تدفق حقيقي على المحرك" onClose={() => setWizard(false)}>
        <div className="space-y-3">
          {wStep === 'phone' && (
            <>
              <label className="block text-xs text-panel-muted">رقم الهاتف بالصيغة الدولية
                <Input
                  value={wPhone}
                  onChange={(e) => setWPhone(e.target.value)}
                  placeholder="+9665XXXXXXXX"
                  dir="ltr"
                  maxLength={24}
                />
              </label>
              <details className="text-xs text-panel-muted">
                <summary className="cursor-pointer opacity-75">متقدم — بيانات API الخاصة بهذا الحساب (اختياري)</summary>
                <div className="mt-2 grid grid-cols-1 gap-2">
                  <label className="block">API_ID
                    <Input
                      value={wApiId}
                      onChange={(e) => setWApiId(e.target.value.replace(/[^0-9]/g, ''))}
                      placeholder="32307661"
                      dir="ltr"
                      maxLength={10}
                    />
                  </label>
                  <label className="block">API_HASH
                    <Input
                      value={wApiHash}
                      onChange={(e) => setWApiHash(e.target.value.trim())}
                      placeholder="32 حرفاً سداسي عشري"
                      dir="ltr"
                      maxLength={32}
                    />
                  </label>
                  <div className="opacity-70">تُوصي تيليجرام بتطبيق API مستقل لكل حساب. اتركه فارغاً لاستخدام الاعتماد الموحّد للنظام (PANEL_API).</div>
                </div>
              </details>
              <div className="text-xs text-panel-muted">
                سيُرسل تيليجرام رمز تأكيد إلى هذا الرقم (تطبيق تيليجرام أو SMS). الجلسة تُحفظ مشفرة في قاعدة البيانات ولا تعرض أبداً.
              </div>
              {wErr && <ErrorText>{wErr}</ErrorText>}
              <div className="flex justify-end gap-2">
                <Btn variant="ghost" onClick={cancelWizard}>إلغاء</Btn>
                <Btn disabled={wBusy || wPhone.trim().length < 8 || wPhone.includes('*')} onClick={startLink}>{wBusy ? 'جارٍ الإرسال…' : 'إرسال رمز التأكيد'}</Btn>
              </div>
            </>
          )}

          {wStep === 'code' && (
            <>
              <div className="text-xs text-panel-muted">رمز التأكيد المرسل إلى <b dir="ltr">{wPhone}</b></div>
              <Input value={wCode} onChange={(e) => setWCode(e.target.value.replace(/\D/g, ''))} placeholder="12345" dir="ltr" maxLength={10} />
              {wInfo && <div className="text-xs text-panel-muted">{wInfo}</div>}
              {wErr && <ErrorText>{wErr}</ErrorText>}
              <div className="flex justify-end gap-2">
                <Btn variant="ghost" onClick={cancelWizard}>إلغاء العملية</Btn>
                <Btn disabled={wBusy || wCode.trim().length < 4} onClick={submitCode}>{wBusy ? 'جارٍ التحقق…' : 'تحقق وإكمال الربط'}</Btn>
              </div>
            </>
          )}

          {wStep === 'password' && (
            <>
              <div className="text-xs text-panel-muted">كلمة مرور التحقق بخطوتين (2FA) لحساب <b dir="ltr">{wPhone}</b></div>
              <Input type="password" value={wPassword} onChange={(e) => setWPassword(e.target.value)} dir="ltr" maxLength={128} />
              {wInfo && <div className="text-xs text-panel-muted">{wInfo}</div>}
              {wErr && <ErrorText>{wErr}</ErrorText>}
              <ContractNote>كلمة المرور تمر كنص عابر إلى المحرك وتعيش في ذاكرته لحظياً — لا تُسجَّل ولا تُخزَّن في أي مكان.</ContractNote>
              <div className="flex justify-end gap-2">
                <Btn variant="ghost" onClick={cancelWizard}>إلغاء العملية</Btn>
                <Btn disabled={wBusy || !wPassword} onClick={submitPassword}>{wBusy ? 'جارٍ التحقق…' : 'تحقق وإكمال الربط'}</Btn>
              </div>
            </>
          )}

          {wStep === 'done' && (
            <>
              <div className="rounded-lg border border-panel-border bg-panel-bg p-3 text-sm">
                <div className="font-bold">تم ربط الحساب وفعّال الآن</div>
                {wMe && (
                  <div className="mt-2 space-y-1 text-xs">
                    <Row k="الاسم">{wMe.name}</Row>
                    <Row k="Username">{wMe.username || '—'}</Row>
                    <Row k="الهاتف"><span dir="ltr">{wMe.phone}</span></Row>
                    <Row k="Telegram ID">{wMe.id}</Row>
                    <Row k="صف الحساب">{wRowId ? `#${wRowId}` : '—'}</Row>
                  </div>
                )}
                <div className="mt-2 text-xs text-panel-muted">
                  حُفظت الجلسة مشفرة (Fernet) في panel_accounts — تبقى صالحة عبر النشرات وإعادة التشغيل،
                  وبدأ المراقب يعمل على الحلقة الرئيسية دون إعادة تشغيل المحرك.
                </div>
              </div>
              <div className="flex justify-end">
                <Btn onClick={() => { setWizard(false); resetWizard(); }}>إغلاق</Btn>
              </div>
            </>
          )}
        </div>
      </Modal>
    </div>
  );
}
