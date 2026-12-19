/**
 * render-url.ts — مصدر واحد لعنوان محرك البوت على Render (v19.0.0، R3).
 *
 * قبل v19.0.0 كانت أربع وحدات تحمل احتياطاً مكتوباً لخدمة Render القديمة
 * (7oyu) ووحدة خامسة لعنوان ثالث، فإذا غاب RENDER_URL ذهبت الطلبات لخدمة ميتة.
 * الآن: RENDER_URL من البيئة أولاً، ثم الخدمة الحية الحالية.
 */
export const DEFAULT_RENDER_URL = 'https://telegram-br7-21kn.onrender.com';

export function RENDER_URL(): string {
  return (process.env.RENDER_URL || DEFAULT_RENDER_URL).replace(/\/+$/, '');
}

/**
 * ترويسات /health/full: إن ضُبط HEALTH_FULL_TOKEN على Vercel تُرسل فتعود
 * الحمولة الكاملة، وإلا يعيد المحرك نسخة منقّحة (هواتف مخفية) — كلاهما صالح.
 */
export function healthFullHeaders(): Record<string, string> {
  const t = process.env.HEALTH_FULL_TOKEN;
  return t ? { Authorization: `Bearer ${t}` } : {};
}
