# تقرير التدقيق الشامل — بوت Telegram_BR7

> **نوع الفحص:** قراءة فقط (READ-ONLY). لم يُعدَّل أي ملف من ملفات المستودع، ولم يُنفَّذ commit ولا push، ولم يُشغَّل البوت، ولم يُتَّصل بشبكة تيليجرام.
> **الفرع:** `claude/loving-cray-g211p5`. **آخر commit:** `4386b37` (v18.9.0). **تاريخ الفحص:** 2026-12-19.
> **الاختبارات** شُغِّلت على **نسخة معزولة** من الشيفرة (`git archive HEAD` داخل مجلد مؤقت) في بيئة Python 3.11 منفصلة، وبعدها بقي `git status` نظيفاً تماماً (0 تغييرات).
> **الأسرار:** كل قيمة حساسة مكتوبة `[REDACTED]`. أرقام الهواتف والتوكنات وAPI_HASH وDATABASE_URL لم تُنسخ إلى هذا التقرير.
> **قاعدة الدليل:** كل ادعاء مُسنَد إلى `المسار:السطر` أو إلى مخرج أمر نُفِّذ فعلاً (الملحق 15-ج). ما لم يُتحقق منه مكتوب: **«غير محسوم — يحتاج تأكيداً»**.

---

## 0) حالة المعالجة بعد التدقيق (تحديث 2026-12-19 — الإصداران v19.0.0 وv19.1.0)

> هذا القسم أُضيف **بعد** التدقيق. أقسام التقرير 1–15 تصف الحالة عند `4386b37` (v18.9.0) كما فُحصت، والجدول أدناه يبيّن ما عولج منها. v19.0.0 منشور ومُتحقَّق منه حياً على Render؛ v19.1.0 يُنشر مع هذا التحديث.

| البند | الحالة | الإصلاح والدليل |
|---|---|---|
| **جديد — حرج** | ✅ عولج (v19.0.0) | كلمة مرور اللوحة الافتراضية كانت مكتوبة في `config.py` ومسار «استعادة المالك» يعيد تعيين كلمة مرور المالك لمن يعرفها. أُزيلت القيمة الافتراضية وتُرفض القيمة المسرّبة بالبصمة. سجل إقلاع الإنتاج لم يُظهر رفضاً، أي أن القيمة على Render ليست المسرّبة |
| R1 | ✅ عولج ومُتحقَّق حياً | `/health/full` العام يُخفي الهواتف (آخر 4) ويحذف معرّفات المحادثات/المرسلين؛ الكامل بـ `HEALTH_FULL_TOKEN` في ترويسة فقط. فحص حي: 8/8 هواتف مخفية وصفر أرقام هواتف في الرد |
| R2 / R16 | ✅ عولج (القيم تبقى في تاريخ git) | أُزيلت من `scripts/br7_panel_smoke.sh` وتُقرأ من البيئة |
| R3 | ✅ عولج | مصدر واحد `dashboard-next/lib/bot/render-url.ts` يشير إلى `21kn`، و`vercel.json` محدّث |
| R4 | ✅ عولج | `addadmin/removeadmin/restart/backup` للمالك و`ADMIN_USER_IDS` فقط |
| R5 | ✅ عولج | أوامر `main.py` المغيّرة للحالة تتطلب مشرف بيئة |
| R6 | ⚠️ خُفّف | رسالة جاهزة واحدة لكل طلب (لا إغراق)؛ فحص هوية الراد لم يُضف لأن نوع مجموعة الهدف غير محسوم |
| R7 | ✅ عولج | `requirements.lock` يضم argon2-cffi وpyotp وpyahocorasick. بناء Render ما زال من `requirements.txt` |
| R8 | ⚠️ جزئي (v19.1.0) | اختبارات جديدة لتشفير Fernet وTOTP ورموز الاسترداد. `adaptive.py` والحلقات الخلفية و`dashboard-next` ما زالت بلا اختبارات |
| R9 | ✅ عولج | `render.yaml` يعرّف المفاتيح الناقصة، وأُزيل تكرار `PANEL_API_*` |
| R10 / R11 | ✅ عولج | ContextVar لمبلِّغ `/report`؛ `/start@bot` و`/start <param>` |
| R12 | ✅ عولج (v19.1.0) | منشور باسم قناة المشرفين نفسها يُقبل للأوامر العادية فقط |
| R13 / R21 / R22 | ⏳ قائم | الخطة المجانية وحدود الذاكرة وزمن DB البعيد (~400ms) — قرارات بنية/تكلفة لدى المالك |
| R14 | ✅ عولج (v19.1.0) | `config.OWNER_USER_ID` مصدر واحد مع تجاوز env |
| R15 | ⏳ قائم | رقم هاتف في تاريخ git العام — إزالته تتطلب إعادة كتابة التاريخ (قرار المالك) |
| R17 / R18 | ⚠️ خُفّف ومُقاس | رفض FastGate المبكر قبل طابور DB. حياً بعد النشر: 262 رسالة رُفضت مبكراً وصفر إسقاط بسبب امتلاء الطابور خلال الدقائق الأولى. أثره على زمن التنبيه يحتاج قياساً لساعات |
| R19 | ✅ عولج ومُتحقَّق حياً | السبب الجذري: أعمدة int4 على PostgreSQL لا تتسع لمعرّف قناة المشرفين. ترحيل BIGINT (6 أعمدة، صفر فشل)، وكل البطاقات بعد النشر `template=full` و`tasks_total` بدأ يرتفع |
| R20 | ⚠️ خُفّف (v19.1.0) | تذكير تيليجرام لـ `ADMIN_CHAT_ID` بالحسابات المتوقفة. إعادة الدخول نفسها يدوية (رمز تحقق على هاتف الحساب) |
| ملاحظة بنية | ⏳ قائم | مشروع Supabase الوحيد في الحساب متوقف مؤقتاً (INACTIVE) وليس قاعدة البوت؛ ما يعتمد عليه في لوحة Vercel لا يعمل |

---

## 1) بطاقة تعريف البوت

| البند | القيمة | الدليل |
|---|---|---|
| الاسم | Telegram_BR7 (بوت المراقبة والتنبيهات) | `bot_commands.py:429` (نص الترحيب) |
| الإصدار في الشيفرة | **18.9.0** | `config.py:1577` (`BOT_VERSION: Final = "18.9.0"`) |
| الإصدار الحي (`/health/full → restarts.version`) | **18.9.0** (مطابق للشيفرة). `boot_count=113`، و `uptime=68573` ث (نحو 19 ساعة)، وقت الالتقاط 2026-12-19T21:32Z. أول محاولة حجبها وكيل الشبكة، ثم سُمح بالمضيف وأُعيد الطلب | الملحق 15-ج، الأوامر 30 و 35 و 36 |
| اللغة ووقت التشغيل | Python 3.11.9 | `runtime.txt:1`، `.python-version:1` |
| الاعتماديات الرئيسية | Telethon==1.45.0 (مثبَّتة)، aiohttp، aiosqlite، asyncpg، cryptography (Fernet)، argon2-cffi، pyotp، rapidfuzz، pyahocorasick، uvloop، loguru، psutil | `requirements.txt:11-50` |
| الاستضافة | خدمة Render من نوع web: `python main.py`، فحص الصحة `/health`، `autoDeploy: true`، المنطقة frankfurt، الخطة `free` في المخطط | `render.yaml:49-57` |
| الخدمة الحية (حسب worklog) | `telegram-br7-21kn.onrender.com` (الخدمة `Telegram_BR7` بعد الانتقال إلى حساب Render جديد) | `worklog.md:1749`، `worklog.md:1841` |
| الحسابات (MTProto userbots) | يُكتشف حساب `MAIN` ثم `ACCOUNT_1..ACCOUNT_20` بالتتابع، إضافةً إلى حسابات اللوحة المشفّرة في جدول `panel_accounts`. المخطط يعرّف 6 خانات (MAIN و ACCOUNT_1..5). **الحي:** `accounts_loaded=8`، منها 6 متصلة، و **2 تحتاج إعادة تسجيل** (Account 5 و Account 7: «Session expired»)، و 4 منها مصدرها اللوحة (`source=panel`) | `config.py:1774-1793`، `render.yaml:709-798`، `worklog.md:1490`، `worklog.md:1` |
| دور الحسابات | كل حساب يستقبل `NewMessage` من المجموعات المراقبة، والحساب الرئيسي (`is_main`) يصبح `main_client` | `monitors.py:1906`، `main.py:3067-3069` |
| القنوات | قناة الأعضاء `TARGET_GROUP_ID`، وقناة المشرفين `SUPERVISORS_CHANNEL_ID` (ويُرجَع إلى `ADMIN_ALERT_CHAT_ID` عند غيابها)، ومحادثة الإدارة القديمة `ADMIN_CHAT_ID`. **المعرّفات غير موجودة في المستودع** (`sync: false`)، فهي **غير محسومة** | `config.py:856-925`، `render.yaml:92-96` |
| البوتات المستخدمة | بوت التنبيهات `@alzariqi711r_bot` يعمل بمسارين: Bot API عبر `AlertBot`، و MTProto bot عبر `AlertBotClient`. وتُحوَّل رسائل بوتات الطلبات الافتراضية «S-bot، Engazz، طلبات» | `bot_commands.py:6`، `alert_bot.py:1140`، `alert_ui.py:171`، `config.py:1378-1379` |
| لوحتا التحكم | لوحة داخلية على `/admin` (aiohttp)، ولوحة Next.js مستقلة `dashboard-next` على Vercel | `dashboard/server.py:1369`، `dashboard-next/package.json:1-19` |
| قاعدة البيانات | SQLite محلياً (الافتراضي `DB_TYPE=sqlite`) و PostgreSQL/Supabase في الإنتاج عبر `DATABASE_URL` | `config.py:996`، `docs/operations/SUPABASE_STATE.md` |

---

## 2) الملخص التنفيذي

1. البوت يراقب مجموعات تيليجرام من عدة حسابات مستخدمين (MTProto). يلتقط طلبات المساعدة الطلابية ويصفّيها بمحرك نوايا عربي، ثم يرسل بطاقة تنبيه إلى **قناة الأعضاء**، ونسخة إدارية تفاعلية إلى **قناة المشرفين** (التوزيع المزدوج v18.2+).
2. خط الرسالة متعدد البوابات: بوابة المرسل والصدى، ومحوّل البوتات، وبوابة الحداثة، وصمام الطابور، وطابور DB دائم، و FastGate، والفلتر الكامل، و antispam، و dedup عابر للحسابات، وبوابة تشابه، وحدود المعدل، ثم سلّم تسليم V2 بـ outbox وإيصالات.
3. بطاقة المشرفين فيها **24 فعلاً** (استلام ذري، إنجاز، تحويل، تصنيف، تقييم، ملاحظة، حظر، تصدير…) فوق آلة حالات `supervisor_tasks` مع سجل أحداث كامل (`supervisor_card.py:65-93`).
4. نظام أوامر بوت فيه **50 أمراً** (العدد محسوب بالكود ويطابق جدول التوجيه وأقسام الدليل)، وحوكمته أربع طبقات: المالك، وADMIN_USER_IDS، والمفوَّضون الديناميكيون، وعضوية قناة المشرفين.
5. لوحة `/admin` فيها **73 مساراً**، و**20 مسار خدمة** `/service/*`، ومساران للصحة (**95 مساراً HTTP**). المصادقة Argon2id مع TOTP و RBAC بأربعة أدوار و CSRF مزدوج. لوحة Next.js فيها 52 مسار API و 24 صفحة.
6. **الاختبارات:** 79 ملفاً، و 1744 دالة `def test_`، و **1829 حالة مجمَّعة، كلها نجحت (1829 passed in 71.68s)** في التشغيل المحلي المعزول.
7. **من الفحص الحي (`/health/full`):**
   - الخدمة سليمة: `status=ok`، و DB سليمة، وتسليم 507/507 بطاقة كاملة في 24 ساعة، و 439/439 بطاقة إدارية.
   - صمام القبول أسقط **76,413 حدثاً** مقابل 163,927 حدثاً حقيقياً منذ الإقلاع.
   - زمن «الالتقاط إلى التنبيه» الوسيط **≈ 5.8 دقائق** (p50 = 349,278ms).
   - حسابان من ثمانية بجلسة منتهية.
   - أزرار بطاقة المشرفين (v18.3) **غير فعّالة حياً**: `tasks_total=0`، و `admin_card_legacy_fallback=439`.
8. **أبرز الملاحظات الخطِرة:**
   - `/health/full` **عام فعلاً في الإنتاج** (أجاب HTTP 200 بلا توكن) ويكشف أرقام هواتف الحسابات الثمانية كاملة دون إخفاء.
   - ملف smoke مُتتبَّع في git يحوي اسم مستخدم وكلمة مرور للوحة كنص صريح.
   - `vercel.json` وعناوين الاحتياط في `dashboard-next` ما زالت تشير إلى خدمة Render القديمة `7oyu` بعد الانتقال إلى `21kn`.
   - `/addadmin` متاح لكل عضو في قناة المشرفين، والتفويض يبقى في DB حتى بعد مغادرة القناة.
   - `requirements.lock` الذي يستخدمه CI ينقصه argon2-cffi و pyotp و pyahocorasick.
9. **ملاحظات توثيقية:** الملفان `channel_rate.py` و `delivery_latency.py` المذكوران في البرومبت **غير موجودين**. سجل worklog لا يبدأ بقيود مستقلة من v10، وأقدم قيد مستقل فيه يخص v11.5.

---

## 3) المعمارية وتدفق الرسالة

```mermaid
flowchart TD
  G[مجموعة مراقبة] -->|NewMessage| M[EnhancedAccountMonitor._handler<br/>monitors.py:1906]
  M -->|event.out / ADMIN_CHAT_ID| X0[إسقاط]
  M -->|event_sender_gate صدى/ذات| X1[إسقاط monitors.py:302]
  M -->|bots_relay_match| R[_relay_bot_message → قناة التنبيهات<br/>monitors.py:409,1494]
  R -->|BOTS_RELAY_SKIP_PIPELINE=true| END1[انتهاء بلا طابور]
  M --> FC[_fast_capture monitors.py:2352]
  FC --> GATE1[UnifiedAlertGate stage=capture<br/>monitors.py:2034]
  GATE1 -->|قديم| X2[stale_capture_dropped]
  GATE1 --> ADM[صمام القبول QUEUE_ADMISSION_MAX=400<br/>monitors.py:2049]
  ADM -->|ممتلئ| X3[capture_rejected_queue_full]
  ADM --> Q[(processing_queue<br/>database.py:1529)]
  Q --> C[_consumer_loop producers/workers<br/>main.py:661,851]
  C --> MG{MaintenanceGate<br/>main.py:694}
  MG --> P[_process_event_pipeline monitors.py:3269]
  P --> GATE2[Gate stage=pipeline] --> V[_validate_event monitors.py:3329<br/>حظر/مصدر/سبام/طول/allowlist/rules]
  V --> S[_store_message → بصمة جديدة؟]
  S --> A[_analyze_and_alert monitors.py:3425<br/>FastGate→EnhancedFilter.analyze→antispam→classifier]
  A -->|decision==accept & can_send_alert| SA[_send_alert monitors.py:4079]
  SA --> D[dedup.check_and_claim monitors.py:4174] --> SIM[SimilarityGate monitors.py:4257]
  SIM --> PLAN[alert_plan: أزرار المرسل/القروب/العرض]
  PLAN --> DLV[deliver_alert V2 alert_delivery.py:241<br/>Bot API ← AlertBotClient ← حسابات]
  DLV --> TC[(قناة الأعضاء TARGET_GROUP_ID)]
  DLV --> OB[(outbox + alert_deliveries)]
  SA --> ADMC[_maybe_send_admin_alert monitors.py:3011]
  ADMC --> SV[(قناة المشرفين SUPERVISORS_CHANNEL_ID<br/>بطاقة + أزرار sv_)]
  SV -->|CallbackQuery sv_| CB[alert_ui._handle_supervisor_callback<br/>alert_ui.py:979]
  CB --> ST[(supervisor_tasks / events / labels)]
  SA --> REC[_record_sent_alert monitors.py:5148 → alerts]
  REC --> DASH[/admin + dashboard-next/]
```

**شرح المراحل وبوابات الإسقاط (لماذا قد لا يتحول تنبيه؟):**

| # | المرحلة | الملف:السطر | بوابة الإسقاط / السبب |
|---|---|---|---|
| 1 | الالتقاط | `monitors.py:1906-1912` | رسالة صادرة (`event.out`)، أو مصدرها `ADMIN_CHAT_ID` |
| 2 | بوابة المرسل | `monitors.py:302`، `monitors.py:1918-1922` | المرسل هو البوت نفسه أو أحد حسابات المراقبة (منع حلقة الصدى) |
| 3 | محوّل البوتات | `monitors.py:1937-1960` | رسالة من بوت طلبات مُسمّى تُحوَّل فوراً **ولا تدخل الطابور** إذا كان `BOTS_RELAY_SKIP_PIPELINE=true` (الافتراضي، `config.py:1385`) |
| 4 | بوابة الحداثة (capture) | `monitors.py:2034-2048`، `unified_alerts/gate.py:69` | عمر الحدث تجاوز الحد، فيُحسب `stale_capture_dropped` |
| 5 | صمام القبول | `monitors.py:2049-2066` | عمق الطابور ≥ `QUEUE_ADMISSION_MAX` (400)، فيُحسب `capture_rejected_queue_full` |
| 6 | الطابور الدائم | `database.py:1529`، `monitors.py:2077-2090` | DB غير سليمة، فيعود `-2` وتذهب الرسالة إلى DLQ |
| 7 | الصيانة | `main.py:694-695`، `bot_commands.py:1662` | `/maintenance on`: يتوقف المنتج عن السحب والأحداث تبقى في الطابور |
| 8 | بوابة الحداثة (pipeline) | `monitors.py:3271-3283` | الحدث تقادم أثناء انتظاره في الطابور |
| 9 | التحقق | `monitors.py:3329-3540` | صدى، أو مرسل/محادثة محظوران، أو خارج نطاق المصادر، أو سبام مؤكد، أو طول خارج الحدود، أو قاعدة حظر |
| 10 | التكرار في التخزين | `monitors.py:3297-3322` | البصمة موجودة سابقاً، فيُحسب `duplicates` (إلا لحدث مُستعاد بلا إيصال) |
| 11 | التحليل | `monitors.py:3485-3560`، `filter_engine.py:1628` | القرار ليس `accept`، أو antispam أعاد إجراء حجب |
| 12 | حد المعدل | `monitors.py:3589`، `database.py:4810` | `can_send_alert` يعيد false (تبريد/حدود بالدقيقة والساعة) |
| 13 | dedup عابر للحسابات | `monitors.py:4174-4215` | بصمة محجوزة من حساب آخر |
| 14 | بوابة التشابه | `monitors.py:4257-4260` | نص شبيه من نفس المرسل، فيُحسب `similar_blocked` |
| 15 | التسليم | `alert_delivery.py:241`، `main.py:2018` | فشل كل درجات السلّم، فيُعاد المحاولة عبر outbox / DLQ (`monitors.py:4963`) |

---

## 4) مصفوفة الميزات الكاملة (الجدول الأم)

> عمود «النسخة»: ما ورد صراحة في worklog أو في تعليق داخل الشيفرة. ما لم يرد له رقم مكتوب «غير محسوم». عمود «الاختبارات»: ملفات `tests/` المرتبطة (عدد دوال `def test_` بين قوسين).

| # | الميزة | الوصف العملي | النسخة | الملفات | الاختبارات | الدليل |
|---|---|---|---|---|---|---|
| 1 | مراقبة متعددة الحسابات | اكتشاف MAIN ثم ACCOUNT_1..20 بالتتابع، مع تحذير عند وجود فجوة في الترقيم | غير محسوم (قبل نطاق worklog) | config.py, main.py | test_config (18) | `config.py:1774-1793`، `main.py:3056-3083` |
| 2 | دمج حسابات اللوحة المشفّرة مع حسابات env | صفوف `panel_accounts` (جلسة وAPI_HASH مشفّران) تُدمج مع حسابات البيئة عند الإقلاع | v14.10.0 | main.py, database.py | test_dashboard_v15_7 (49) | `main.py:3010-3016`، `database.py:888-905` |
| 3 | استبعاد حسابات env نهائياً | أرقام مستبعدة تُحفظ في app_settings وتبقى عبر النشرات | v16.2.0 | main.py | test_dashboard_v15_7 | `main.py:581-582`، `main.py:3015` |
| 4 | مدير إعادة الاتصال | حلقة إعادة اتصال لكل حساب، تُسلَّح حتى لو فشل الإقلاع | v14.5.5-fix | monitors.py, main.py | test_monitors (9) | `monitors.py:1147`، `monitors.py:1199`، `main.py:3085-3090` |
| 5 | تدوير الجلسة | حلقة دورية كل `SESSION_REFRESH_INTERVAL` (افتراضياً 43200 ث) | غير محسوم | monitors.py | لا اختبار مباشر | `monitors.py:2913-2917`، `config.py:1255` |
| 6 | بوابة المرسل ومنع الصدى | إسقاط رسائل البوت وحسابات المراقبة قبل أي عدّ | v15.0 | monitors.py | test_echo_guard_v11_5_2 (28) | `monitors.py:302`، `monitors.py:1913-1922` |
| 7 | التقاط رسائل البوتات | البوتات الخارجية تُلتقط (`CAPTURE_FROM_BOTS`) مع عدّاد `bot_messages_captured` | v15.0 / v15.6.0 | monitors.py | test_fast_capture (31) | `monitors.py:1923-1930` |
| 8 | محوّل تنبيهات بوتات الطلبات | مطابقة بالمعرّف أو اليوزر أو الاسم، وتحويل فوري، وكتم التكرار بـ TTL، وتخطي الطابور | v18.6.0 | monitors.py, config.py | test_bots_relay_v18_6 (56) | `monitors.py:409`، `monitors.py:1494`، `config.py:1377-1386` |
| 9 | مخزن الالتقاط السريع | FastCaptureBuffer لتتبع الحالة (queued/alerted) | v15.x | monitors.py | test_fast_capture (31)، test_v15_instant_capture (22) | `monitors.py:670`، `monitors.py:806` |
| 10 | بوابة الحداثة الموحّدة | تقييم عمر الحدث في مرحلتي capture و pipeline | v12.1.0 / v15.4.1 | unified_alerts/gate.py, monitors.py | test_unified_v12_1 (27) | `unified_alerts/gate.py:69`، `monitors.py:2034`، `monitors.py:3271` |
| 11 | صمام قبول الطابور | رفض الالتقاط عند امتلاء الطابور | v15.x (غير محسوم بدقة) | monitors.py | test_queue_v15_8 (11) | `monitors.py:2049-2066` |
| 12 | طابور معالجة دائم بأولوية | `processing_queue` في DB، والنص الحديث بأولوية `QUEUE_FRESH_PRIORITY` | v12.1.0 | database.py, monitors.py | test_queue_v15_8, test_database (18) | `database.py:770`، `database.py:1529`، `monitors.py:2076` |
| 13 | استرداد الأحداث العالقة (in-flight) | إعادة الأحداث المحجوزة التي لم تُكتمل، مع منع إعادة الإرسال إذا وُجد إيصال | v12.1.0 | main.py, unified_alerts/maintenance.py | test_unified_v12_1 | `main.py:1978`، `unified_alerts/maintenance.py:147`، `monitors.py:3299-3317` |
| 14 | المستهلك (منتجون وعمّال) | `PRODUCER_WORKERS` و `PROCESSING_WORKERS` مع ack flusher | غير محسوم | main.py | test_v15_instant_capture | `main.py:661`، `main.py:851-880` |
| 15 | تخفيف الحمل (drain) | إيقاف إثراء المرسل و fuzzy عند تشبّع الطابور | v15.5.0 | main.py, monitors.py | test_validate_event_parallel_v15_6 (15) | `main.py:909-914`، `monitors.py:3287` |
| 16 | محدّد معدل تكيّفي | AdaptiveRateLimiter مع حالة تُعرض في `/stats` القديم | غير محسوم | main.py | لا اختبار مباشر | `main.py:272`، `main.py:2488` |
| 17 | FastGate (Aho-Corasick) | مطابقة أنماط سريعة بمحرك C إن توفر، وإلا Python | v15.6 / v15.8.0 | fast_gate.py | test_fast_gate_v15_6 (18) | `fast_gate.py:192`، `fast_gate.py:441`، `requirements.txt:30-35` |
| 18 | Prefilter و Bloom | ترشيح أولي (حد الكلمات/الإيموجي) و Bloom filter | غير محسوم | filter_engine.py | test_filter_engine (18) | `filter_engine.py:273`، `filter_engine.py:332` |
| 19 | محرك النوايا EnhancedFilter | التحليل الكامل: قرار وثقة وأسباب وكلمة | v13.0 / v14.5.1 | filter_engine.py | test_filter_accuracy (26)، test_precision_upgrade (37)، test_intent_fixes_v11_8 (21) | `filter_engine.py:457`، `filter_engine.py:1628` |
| 20 | إعادة التقييم على مستوى الجملة والنفي | تقسيم إلى جمل ونفي على مستوى الجملة | v11.8 | filter_engine.py, clauses.py | test_intent_fixes_v11_8_1 (11) | `filter_engine.py:44`، `filter_engine.py:2128`، `clauses.py:92` |
| 21 | كشف الإعلانات المنتحلة شكل طلب | F-01 و F-04 و F-15 و F-17 | v14.9.0 | filter_engine.py | test_v14_9_0_filter_precision (21) | `worklog.md:258-260` |
| 22 | فلترة الطول | حدود الطول مع `length_rejected` | v11.5 | monitors.py | test_length_filter_v11_5 (18) | `monitors.py:3385-3397`، `worklog.md:356-358` |
| 23 | المصنِّف والموعد النهائي | `classify_text` و `extract_deadline` و `priority_tier` | غير محسوم | classifier.py | test_classifier (27) | `classifier.py:321`، `classifier.py:346`، `classifier.py:378` |
| 24 | مكافحة الإزعاج | مراقبة، وتأكيد سبام، وتجاهل دائم | غير محسوم | antispam.py | test_antispam_edges (12) | `antispam.py:164`، `monitors.py:3502-3507` |
| 25 | dedup عابر للحسابات | بصمة محتوى وحجز ذري و steal للحجز القديم | v12.4 / v13 | dedup.py, monitors.py | test_dedup (18)، test_v12_4_dedup_hardening (26)، test_v13_dedup_and_card (39) | `dedup.py:120`، `dedup.py:157`، `monitors.py:4158-4215` |
| 26 | بوابة التشابه | Jaccard shingles لكل مرسل | غير محسوم | similarity.py | 6 ملفات تشير إليها | `similarity.py:139`، `monitors.py:4257` |
| 27 | قوائم الحظر | `blocked_senders` و `blocked_chats` | غير محسوم | database.py | test_database | `database.py:758`، `database.py:764`، `monitors.py:3369-3370` |
| 28 | القائمة البيضاء، والقواعد، ومفاتيح الميزات | `allowed_entities` و `rules` و `features` تُدار من الأوامر واللوحة | v15.x | database.py | test_rules (22)، test_features (6) | `database.py:822-846`، `database.py:5148`، `database.py:5492` |
| 29 | نطاق المصادر | جدول `sources` ومفتاح `sources_scope` | غير محسوم | database.py | test_v176_integration (18) | `database.py:811`، `bot_commands.py:1203` |
| 30 | حدود معدل التنبيهات | `can_send_alert` (`MAX_ALERTS_PER_MINUTE` و `MAX_ALERTS_PER_HOUR` و `ALERT_COOLDOWN`) | غير محسوم | database.py | test_database | `database.py:4810` |
| 31 | الذاكرة السلبية | علامة إيجابي خاطئ وكتم كلمة، مع flush مؤجل إلى app_settings | v11.8.2 | negative_memory.py | ملف واحد يشير إليها | `negative_memory.py:316`، `negative_memory.py:353` |
| 32 | حل هوية المرسل | sender_resolver مع الحل اللحظي v17.7 وسقف إثراء 1.5 ث | v17.7 / v18.8.0 | sender_resolver.py, monitors.py | test_sender_resolver (48)، test_v177_realtime (9) | `monitors.py:2553`، `monitors.py:2770` |
| 33 | محلّل الروابط | روابط canonical للرسالة والمجموعة | غير محسوم | nav_resolver.py | test_nav_resolver (46) | `nav_resolver.py:239`، `nav_resolver.py:280` |
| 34 | هدف التواصل | ContactTarget وسلّم المرشّحين | v11.2 | contact_target.py | test_contact_target_v11_2 (57) | `contact_target.py:396` |
| 35 | طبقة الوصول للمرسل وللرسالة | 5 جداول للوصول وأسماء المستخدمين وصحة المسارات | v17.6 | link_access_db.py | test_link_access_v176 (25) | `link_access_db.py:280-351`، `link_access_db.py:387` |
| 36 | سياق الرسالة | `collect_message_context` و `build_sender_link` | غير محسوم | message_context.py | test_message_context (47) | `message_context.py:321`، `message_context.py:686` |
| 37 | زر «مراسلة» بصيغة openmessage | الصيغة الحصرية `tg://openmessage?user_id=` | v17.9 | alert_bot.py | test_v17_9_openmessage_contact (15) | `alert_bot.py:9`، `worklog.md:72` |
| 38 | اتجاه عربي RTL | ترتيب أسطر البطاقة RTL | v17.8 | contact_target.py | test_alert_rtl_v17_8 (29) | `contact_target.py:173` |
| 39 | قالب بطاقة الأعضاء | نص الرسالة الأصلي والزرّان، والمعرّفات في الخلفية | v17.3 / v17.4 | alert_bot.py | test_alert_template_v11_6 (25)، test_v17_buttons_spec (53) | `alert_bot.py:841`، `worklog.md:161`، `worklog.md:182` |
| 40 | مخطط الأزرار | مرشّحو زر المرسل والقروب وقرار زر العرض | v17.5 | alert_plan.py | test_alert_planner (19) | `alert_plan.py:333`، `alert_plan.py:381`، `alert_plan.py:411` |
| 41 | محرك التسليم V2 و outbox | `deliver_alert` ذري وعامل outbox دوري | v17.5 | alert_delivery.py, main.py | test_alert_outbox (4)، test_alert_delivery_ladder (8) | `alert_delivery.py:241`، `main.py:2018`، `main.py:3292` |
| 42 | التحقق من البطاقة وإصلاحها | HTML متوازن، وطول UTF-16، وأزرار آمنة | v12.1.0 | unified_alerts/card.py | test_unified_v12_1 | `unified_alerts/card.py:252`، `unified_alerts/card.py:375` |
| 43 | AlertBot عبر Bot API | الإرسال المحوري و `send_plain` و `setMyCommands` | v10.8 | alert_bot.py | test_alert_bot_v10_8 (36) | `alert_bot.py:1140`، `alert_bot.py:1443`، `alert_bot.py:1565`، `alert_bot.py:1759` |
| 44 | AlertBotClient عبر MTProto bot | استقبال CallbackQuery والأوامر الحية | v11.0 | alert_ui.py | test_alert_ui_v11 (25) | `alert_ui.py:171`، `alert_ui.py:274-312` |
| 45 | فحص العضوية وكاناري | عضوية البوت في الهدف والكاناري الدوري | v10.8 / v17.5 | main.py, monitors.py | test_alertbot_membership_state (20) | `main.py:2125`، `monitors.py:3965` |
| 46 | إيصالات التسليم | جدول `alert_deliveries` لكل محاولة (المخطط والمُسلَّم وحالة الأزرار) | v17.5 / v18.0.1 | database.py | test_alert_db_receipts (6) | `database.py:1313`، `database.py:1352` |
| 47 | التوزيع المزدوج (بطاقة الإدارة) | نسخة AlertBot مستقلة لوجهة المشرفين بأسلوب فشل-آمن | v18.2.0 | main.py, monitors.py | test_dual_alerts_v18_2 (19) | `main.py:549-567`، `monitors.py:3011` |
| 48 | أزرار بطاقة المشرفين وآلة الحالات | 24 فعلاً و 6 حالات وانتهاء صلاحية بعد 7 أيام | v18.3.0 | supervisor_card.py, alert_ui.py, database.py | test_supervisor_card_v18_3 (34) | `supervisor_card.py:65-104`، `supervisor_card.py:227`، `alert_ui.py:979` |
| 49 | قناة المشرفين وجهةً | `SUPERVISORS_CHANNEL_ID` أولاً ثم `ADMIN_ALERT_CHAT_ID` | v18.4.1 | main.py, config.py | test_supervisors_channel_v18_4_1 (28) | `main.py:551-553`، `config.py:925` |
| 50 | حوكمة العضوية | كل عضو فعلي في قناة المشرفين مصرّح بأسلوب فشل-مغلق | v18.4.2 | alert_ui.py, bot_commands.py | test_membership_governance_v18_4_2 (12) | `alert_ui.py:595-643`، `bot_commands.py:265-300` |
| 51 | تدفق الملاحظات | زر 📝 ثم الرد التالي في الخاص (TTL 600 ث) | v18.4.0 | alert_ui.py | test_supervisor_card_v18_3 | `alert_ui.py:923-960`، `alert_ui.py:1273-1283` |
| 52 | زمن الوصول الحقيقي | `msg_date_ts` في supervisor_tasks و alerts، مع «قبل X» و«الوصول بتوقيت الرياض» | v18.8.0 | database.py, supervisor_card.py | test_v18_8_realtime_arrival (20) | `database.py:1889-1898`، `database.py:6167` |
| 53 | سطر الأداء ورابط اللوحة | p50/p90 من `alert_latency` وزر `/admin` من `RENDER_EXTERNAL_URL` | v18.7.0 | monitors.py, bot_commands.py | test_v18_7_perf_panel (15) | `monitors.py:832`، `bot_commands.py:568-588` |
| 54 | نظام الأوامر (50 أمراً) | سجل واحد للقائمة والدليل، وحوكمة، وتدقيق | v18.5.0 | bot_commands.py, alert_ui.py | test_bot_commands_v18_5 (68) | `bot_commands.py:47-98`، `bot_commands.py:1740` |
| 55 | أوامر الإدارة القديمة (userbot) | 13 أمراً في `ADMIN_CHAT_ID` عبر main_client | غير محسوم (قديم) | main.py | لا اختبار مباشر | `main.py:2457-2477` |
| 56 | قائمة الرسائل الجاهزة للتواصل | أزرار `tpl{i}_` و `cnx_`، والرد بـ «تواصل» أو رقم في مجموعة الهدف | v9.11 | main.py, config.py | لا اختبار مباشر | `main.py:1137-1290`، `config.py:1858` |
| 57 | وضع الصيانة | مفتاح `bot_maintenance_mode` في app_settings، و MaintenanceGate بكاش 15 ث | v18.5.0 | bot_commands.py, main.py | test_bot_commands_v18_5 | `bot_commands.py:1652-1692`، `main.py:694` |
| 58 | المشرفون الديناميكيون | JSON في app_settings عبر `/addadmin` و `/removeadmin` | v18.5.0 | bot_commands.py | test_bot_commands_v18_5 | `bot_commands.py:1694-1738` |
| 59 | الرد التعويضي (reply_fix) | رد تعويضي بحدود يومية ولكل مستخدم مع jitter | v11.5 | reply_fix.py, monitors.py | test_reply_fix_v11_5 (16) | `reply_fix.py:101`، `monitors.py:5061` |
| 60 | رسالة النشاط وحارس الخدمة | ActivityWatchdog: تأخر الحلقة، وتسليح إعادة الاتصال، وكشف توقف الطابور | v14.6.0 | unified_alerts/activity.py, main.py | test_v14_6_activity (44) | `unified_alerts/activity.py:70`، `main.py:3254` |
| 61 | خادم صحة في خيط مستقل ولقطة | `/health` liveness و `/health/full` من لقطة كل 10 ث | v14.6.1 | main.py | test_v14_6_1_liveness (7) | `main.py:1671-1680`، `main.py:1715-1767` |
| 62 | عدّاد إعادة التشغيل | `boot_count` مع العمر والإصدار في `restarts` | v14.6.0 | main.py | test_v14_6_activity | `main.py:2413-2445`، `main.py:1658` |
| 63 | حارس الذاكرة | فحص كل 30 ث: تحذير 70%، و Soft Reset عند 85%، و Hard Reset عند 95% (`os._exit`) | v14.5.1 / v18.0.0 | memory_guard.py | test_dashboard_v15_8 (التنظيف اليدوي فقط) | `memory_guard.py:80-84`، `memory_guard.py:167`، `memory_guard.py:716` |
| 64 | Keep-alive | ping ذاتي دوري (`KEEP_ALIVE_INTERVAL_SECONDS`، افتراضياً 600) | غير محسوم | main.py | لا اختبار مباشر | `main.py:1820`، `main.py:1856` |
| 65 | التقرير اليومي | ملخص يومي للإدارة (`DIGEST_HOUR_UTC=20`) | v10.0 | main.py | **لا اختبار** | `main.py:2208`، `config.py:1321-1322` |
| 66 | النسخ الاحتياطي | نسخ SQLite ساخن، ورفع اختياري إلى `BACKUP_UPLOAD_URL`، وأمر `/backup`، وتصدير من اللوحة | غير محسوم | database.py, main.py, dashboard/api.py | test_data_backup (6) | `database.py:320`، `database.py:6035`، `main.py:3878`، `dashboard/api.py:1785` |
| 67 | محرّكا قاعدة البيانات | SQLite و PostgreSQL، مع ترجمة DDL وترحيلات إضافية idempotent | v14.5.1 فأحدث | database.py | test_database (18) | `database.py:1094-1460`، `config.py:996` |
| 68 | لوحة `/admin` الخفيفة | 57 مساراً في server.py و 16 في auth، تمر عبر جسر إلى الحلقة الرئيسية | v15.1.0 | dashboard/server.py, dashboard/api.py | test_dashboard_v15_1 (53)، test_dashboard_v15_7 (49)، test_dashboard_v15_8 (20) | `dashboard/server.py:1368-1581`، `main.py:1771-1779` |
| 69 | مصادقة اللوحة | Argon2id (واحتياط scrypt)، و TOTP، و RBAC بأربعة أدوار، و CSRF مزدوج، وحد معدل | v16.1.0 | dashboard/auth/* | test_auth_guard_retention (4)، اختبارات اللوحة؛ **TOTP بلا اختبار** | `dashboard/auth/passwords.py:26`، `dashboard/auth/totp.py:48`، `dashboard/auth/permissions.py:22-49`، `dashboard/server.py:1263-1320` |
| 70 | معالج ربط حساب تيليجرام | رقم ثم رمز ثم 2FA ثم جلسة مشفّرة ثم تفعيل حي | v14.10.0 / v15.2.0 | dashboard/link_flow.py | test_dashboard_v15_7 | `dashboard/link_flow.py:158`، `dashboard/link_flow.py:199`، `dashboard/link_flow.py:344` |
| 71 | API مخصص لكل حساب | api_id/api_hash صريحة مع فحص شكل قبل الشبكة وخطأ `api_creds_invalid` | v18.9.0 | dashboard/link_flow.py | test_v18_9_custom_api_creds (14 دالة، 24 حالة) | `dashboard/link_flow.py:82`، `dashboard/link_flow.py:274`، `dashboard/link_flow.py:374` |
| 72 | بوابة الخدمة `/service/*` | سر مشترك `x-br7-command-secret` بأسلوب فشل-مغلق (503 بدون السر) | v16.6.0 | dashboard/server.py | test_dashboard_v15_7 | `dashboard/server.py:434-459` |
| 73 | مركز التحكم Next.js | 24 صفحة و 52 مسار API (Render و Vercel و GitHub و Supabase) | v16.5.0 | dashboard-next/ | **لا اختبارات** (لا سكربت test في package.json) | `dashboard-next/package.json:5-9`، `worklog.md:1192` |
| 74 | تقوية Supabase | سكربتات RLS والصلاحيات والنسخ والترحيل من SQLite | v16.3.0 | scripts/ | لا (سكربتات تشغيلية) | `scripts/supabase_rls_v16.sql:41`، `scripts/supabase_backup.py:50`، `worklog.md:1085` |
| 75 | منفّذ Regex آمن | سقف زمني لعمليات regex (`REGEX_TIMEOUT_S`) | غير محسوم | security.py | ملفّا اختبار يشيران إليه | `security.py:131`، `security.py:352` |
| 76 | تحديد IP العميل خلف وكلاء موثوقين | `TRUSTED_PROXIES` لحدود المعدل والتدقيق | غير محسوم | security.py, dashboard/server.py | test_client_ip_security (13) | `security.py:387-401` |
| 77 | مولّد الجلسات | أداة محلية لبناء StringSession | غير محسوم | generate_session.py | **لا اختبار** | `generate_session.py:22` |

**عدد الصفوف:** 77 ميزة (يغطي كل ما استخرجته الأوامر في الملحق 15-ج).

---

## 5) جرد الأوامر الكامل

**التحقق العددي:** `COMMANDS` = **50** (محسوب بـ `ast` وبالاستيراد الفعلي)، وجدول التوجيه `CommandRouter._table` = **50**، وأقسام الدليل `COMMAND_SECTIONS` = **50**، والفرق بين الثلاثة = ∅.
أمر الحساب: `python -c "import bot_commands as b; r=b.CommandRouter(b.CommandContext()); print(len(b.COMMANDS), len(r.known_commands))"`، ومخرجه: `COMMANDS 50 unique 50 router 50`، `missing_in_router set() extra set()`، `sections 50 diff set()`.
**عدد الأوامر في هذا الجدول: 50 = 50.**

**الصلاحية:**
- «عام»: الأوامر في `PUBLIC_COMMANDS` (`bot_commands.py:121`).
- «إداري»: يتطلب واحداً مما يلي: المالك أو ADMIN_USER_IDS، أو مفوَّض ديناميكي، أو عضو فعلي في قناة المشرفين (`bot_commands.py:302-314`، `bot_commands.py:1757-1767`).

**النطاق:** خاص البوت وقناة المشرفين فقط، وقناة الأعضاء لا تجيب (`alert_ui.py:872-887`). الأمر `/start` له معالج مستقل مطابق لـ `^/start$` (`alert_ui.py:294`)، وباقي الأوامر تمر عبر `^/(?!start\b)` (`alert_ui.py:303`).

| # | الأمر | الوصف الرسمي | الصلاحية | النطاق | الوظيفة الفعلية من الكود |
|---|---|---|---|---|---|
| 1 | /start | تشغيل البوت | عام | خاص البوت | معالج خاص يوثّق تفعيل المشرف (`alert_ui.py:800`). في الراوتر يعيد `build_welcome` (`bot_commands.py:530`) |
| 2 | /help | عرض دليل الاستخدام | عام | خاص البوت + قناة المشرفين | يطبع الأقسام العشرة من `COMMAND_SECTIONS` (`bot_commands.py:533`) |
| 3 | /panel | لوحة التحكم الرئيسية | إداري | خاص البوت + قناة المشرفين | الحسابات المتصلة، والطابور، وصحة DB، وتنبيهات آخر ساعة، والصيانة، وسطر p50/p90، ورابط `/admin` (`bot_commands.py:544`) |
| 4 | /status | حالة النظام والتشغيل | إداري | خاص البوت + قناة المشرفين | لكل مراقب: متصل أم لا، وعدد التنبيهات والأخطاء (`bot_commands.py:600`) |
| 5 | /health | فحص صحة النظام | إداري | خاص البوت + قناة المشرفين | `bot.health.check()` مع `db_healthy` (`bot_commands.py:616`) |
| 6 | /stats | الإحصائيات العامة | إداري | خاص البوت + قناة المشرفين | `db.get_stats()` والطابور وقسم ⚡ p50/p90/p99 (`bot_commands.py:635`) |
| 7 | /logs | سجل العمليات والأحداث | إداري | خاص البوت + قناة المشرفين | آخر 12 صفاً من `audit_logs` (`bot_commands.py:686`) |
| 8 | /alerts | إدارة التنبيهات | إداري | خاص البوت + قناة المشرفين | الإجمالي وتوزيع `decision_*` وإحصاء مهام المشرفين (`bot_commands.py:703`) |
| 9 | /recent | عرض أحدث التنبيهات | إداري | خاص البوت + قناة المشرفين | `list_recent_alerts(n)` بحد 1 إلى 20 (`bot_commands.py:732`) |
| 10 | /search | البحث عن تنبيه | إداري | خاص البوت + قناة المشرفين | `search_alerts(q, 10)` بحد أدنى حرفان (`bot_commands.py:753`) |
| 11 | /alertinfo | تفاصيل تنبيه محدد | إداري | خاص البوت + قناة المشرفين | صف التنبيه كاملاً: المرسل والمحادثة والقرار والرابط (`bot_commands.py:773`) |
| 12 | /resend | إعادة إرسال تنبيه | إداري | خاص البوت + قناة المشرفين | `ctx.ops["resend_alert"]` مع تدقيق وإشعار (`bot_commands.py:797`) |
| 13 | /deletealert | حذف تنبيه | إداري | خاص البوت + قناة المشرفين | `db.delete_alert(id)` نهائياً مع تدقيق warning (`bot_commands.py:818`) |
| 14 | /testalert | إرسال تنبيه تجريبي | إداري | خاص البوت + قناة المشرفين | `ctx.ops["send_test_alert"]` (`bot_commands.py:834`) |
| 15 | /channels | إدارة القنوات | إداري | خاص البوت + قناة المشرفين | عدد المصادر ومعرّفا قناتي الأعضاء والمشرفين (`bot_commands.py:847`) |
| 16 | /addchannel | إضافة قناة تنبيهات | إداري | خاص البوت + قناة المشرفين | يضيف **مصدر مراقبة** عبر `db.add_source` (وليس وجهة تنبيه، رغم نص الوصف) (`bot_commands.py:868`) |
| 17 | /removechannel | حذف قناة | إداري | خاص البوت + قناة المشرفين | `db.remove_source` (`bot_commands.py:892`) |
| 18 | /listchannels | عرض القنوات المرتبطة | إداري | خاص البوت + قناة المشرفين | أول 30 مصدراً (`bot_commands.py:910`) |
| 19 | /channelinfo | معلومات القناة | إداري | خاص البوت + قناة المشرفين | `db.get_source(id)` (`bot_commands.py:924`) |
| 20 | /testchannel | اختبار إرسال القناة | إداري | خاص البوت + قناة المشرفين | `alert_bot.send_plain` إلى المعرّف (`bot_commands.py:946`). نص الاستخدام يعد بقناة افتراضية عند غياب المعرّف، لكن الكود يعيد رسالة الاستخدام فقط |
| 21 | /users | إدارة الأعضاء | إداري | خاص البوت + قناة المشرفين | `people_overview` و `blocked_overview` (`bot_commands.py:968`) |
| 22 | /adduser | إضافة عضو | إداري | خاص البوت + قناة المشرفين | `upsert_sender_contact` في دفتر جهات الاتصال (`bot_commands.py:991`) |
| 23 | /removeuser | حذف عضو | إداري | خاص البوت + قناة المشرفين | `remove_sender_contact` (`bot_commands.py:1009`) |
| 24 | /listusers | عرض قائمة الأعضاء | إداري | خاص البوت + قناة المشرفين | `list_people(20)` (`bot_commands.py:1021`) |
| 25 | /userinfo | معلومات عضو | إداري | خاص البوت + قناة المشرفين | جهة الاتصال والسمعة والحظر والنشاط والتصنيف (`bot_commands.py:1034`) |
| 26 | /blockuser | حظر عضو | إداري | خاص البوت + قناة المشرفين | `block_sender`، فتُتجاهل رسائله في `_validate_event` (`bot_commands.py:1071`) |
| 27 | /unblockuser | إلغاء حظر عضو | إداري | خاص البوت + قناة المشرفين | `unblock_sender` (`bot_commands.py:1084`) |
| 28 | /admins | إدارة المشرفين | إداري | خاص البوت + قناة المشرفين | اسم بديل لـ `/listadmins` (`bot_commands.py:1095`) |
| 29 | /addadmin | إضافة مشرف | إداري | خاص البوت + قناة المشرفين | تفويض ديناميكي في app_settings (`bot_commands.py:1098`، `bot_commands.py:1694`) |
| 30 | /removeadmin | إزالة مشرف | إداري | خاص البوت + قناة المشرفين | يرفض إزالة المالك ومشرفي env (`bot_commands.py:1120`) |
| 31 | /listadmins | عرض المشرفين | إداري | خاص البوت + قناة المشرفين | المالك ومشرفو env والمفوَّضون، مع ملاحظة قناة المشرفين (`bot_commands.py:1138`) |
| 32 | /admininfo | معلومات المشرف | إداري | خاص البوت + قناة المشرفين | يشرح مصدر التصريح، أو يفحص العضوية (`bot_commands.py:1157`) |
| 33 | /filter | إعدادات فلترة الرسائل | إداري | خاص البوت + قناة المشرفين | ميزات فئة filtering وعدد القواعد (`bot_commands.py:1179`) |
| 34 | /setfilter | تعديل شروط الفلترة | إداري | خاص البوت + قناة المشرفين | `set_feature_enabled` لأحد ثلاثة مفاتيح فقط: allowlist أو rule_engine أو sources_scope (`bot_commands.py:1201-1222`) |
| 35 | /filterstatus | حالة الفلترة | إداري | خاص البوت + قناة المشرفين | `filter.get_telemetry()` وإحصاءات `filter_*` و `policy_*` (`bot_commands.py:1224`) |
| 36 | /blockedwords | إدارة الكلمات المحظورة | إداري | خاص البوت + قناة المشرفين | عدّ قوائم الإعلان، والأمر الفرعي `reload` يعيد تحميل keywords.json (`bot_commands.py:1248`) |
| 37 | /whitelist | إدارة القائمة البيضاء | إداري | خاص البوت + قناة المشرفين | عرض القائمة أو `add` أو `remove` لـ sender أو chat (`bot_commands.py:1280`) |
| 38 | /blacklist | إدارة القائمة السوداء | إداري | خاص البوت + قناة المشرفين | ملخص، أو `list_blocked(sender|chat)` (`bot_commands.py:1314`) |
| 39 | /duplicates | إدارة الرسائل المكررة | إداري | خاص البوت + قناة المشرفين | لقطة dedup وعدد صفوف البصمات (`bot_commands.py:1344`) |
| 40 | /antispam | إعدادات مكافحة الإزعاج | إداري | خاص البوت + قناة المشرفين | لقطة antispam وآخر 8 في التجاهل الدائم (قراءة فقط) (`bot_commands.py:1368`) |
| 41 | /senderinfo | معلومات المرسل | إداري | خاص البوت + قناة المشرفين | ملف المرسل وآخر 5 تنبيهات له (`bot_commands.py:1395`) |
| 42 | /report | الإبلاغ عن مشكلة | عام | خاص البوت + قناة المشرفين | إشعار وتدقيق، وتحويل إلى قناة المشرفين إن أمكن (`bot_commands.py:1429`) |
| 43 | /settings | إعدادات البوت | إداري | خاص البوت + قناة المشرفين | القنوات وحالة البوت والتوزيع والميزات والصيانة (`bot_commands.py:1466`) |
| 44 | /notifications | إعدادات الإشعارات | إداري | خاص البوت + قناة المشرفين | آخر 10 إشعارات، والأمر الفرعي `read` يعلّم الكل مقروءاً (`bot_commands.py:1486`) |
| 45 | /templates | قوالب التنبيهات | إداري | خاص البوت + قناة المشرفين | يعرض `CONTACT_TEMPLATES_JSON` (قراءة فقط) (`bot_commands.py:1510`) |
| 46 | /backup | النسخ الاحتياطي | إداري | خاص البوت + قناة المشرفين | `ops["run_backup"]`، أو تقرير صادق عن الحماية القائمة (`bot_commands.py:1525`، `main.py:3878`) |
| 47 | /maintenance | وضع الصيانة | إداري | خاص البوت + قناة المشرفين | تشغيل أو إيقاف (on/off) `bot_maintenance_mode` (`bot_commands.py:1544`) |
| 48 | /restart | إعادة تشغيل النظام | إداري | خاص البوت + قناة المشرفين | `ops["request_restart"]` أو `request_safe_restart` (`bot_commands.py:1570`، `main.py:3904`) |
| 49 | /about | معلومات البوت | عام | خاص البوت + قناة المشرفين | الإصدار واسم البوت ومدة التشغيل (`bot_commands.py:1587`) |
| 50 | /version | إصدار النظام | عام | خاص البوت + قناة المشرفين | BOT_VERSION وإصدار Telethon وإصدار Filter Engine (`bot_commands.py:1609`) |

**نظام أوامر ثانٍ قديم (خارج COMMANDS):** معالج على `main_client` (حساب مستخدم) مقيَّد بـ `chats=CFG.ADMIN_CHAT_ID`، ونمطه:
`/(stats|status|help|block|unblock|purge|accounts|health|filter_stats|spam|unspam|contact|dashboard)`، أي **13 أمراً** (`main.py:2466-2469`، والفروع في `main.py:2484-2610`). **لا يوجد فحص لهوية المرسل** داخل المعالج، والتقييد الوحيد هو المحادثة نفسها.

---

## 6) الأزرار والتفاعلات

| الزر / النمط | يُنشأ في | المعالج | الإجراء الناتج | من يُسمح له |
|---|---|---|---|---|
| زر «مراسلة» برابط URL `tg://openmessage?user_id=` أو `https://t.me/<user>` | `alert_bot.py:9`، `alert_plan.py:333` | لا callback (رابط) | يفتح محادثة المرسل | أي عضو في القناة |
| زر «قروب / عرض الرسالة» برابط URL | `alert_plan.py:381`، `alert_plan.py:411` | لا callback (رابط) | يفتح الرسالة الأصلية أو المجموعة | أي عضو |
| `contactinfo_{sid}` (البادئة من `get_contact_callback_prefix`) | `alert_bot.py:484`، `alert_ui.py:573` | `alert_ui.py:281` ← `_handle_contactinfo_callback` (`alert_ui.py:358`) | منبثق بالمعلومات المتاحة عن المرسل (يوزرنيم، ID، رابط) | غير محسوم (لم يُرصد فحص صلاحية خاص في سطور التسجيل) |
| `copy_{hash}` في AlertBotClient | **لا منتِج في الشيفرة الحالية** (بحث `copy_` لم يجد مُنشئاً) | `alert_ui.py:275` | منبثق بنص التنبيه، مع فحص أن المحادثة هي الهدف (F-26) | ضغطات قادمة من محادثة الهدف فقط |
| `copy_` على main_client | لا منتِج | `main.py:1054` | منبثق بنص التنبيه، **بلا فحص محادثة** | غير مقيَّد (ويبدو المعالج ميتاً، انظر §14) |
| `cnt_{hash}` | **لا منتِج** | `main.py:1206` | يعرض قائمة الرسائل الجاهزة | غير مقيَّد |
| `tpl{i}_{hash}` | `main.py:1184` | `main.py:1228` | **يرسل رسالة جاهزة من حساب المراقبة إلى صاحب الطلب** | غير مقيَّد بهوية الضاغط |
| `cnx_{hash}` | `main.py:1190` | `main.py:1249` | حذف القائمة | غير مقيَّد |
| رد «تواصل/قائمة/رسائل» أو رقم على تنبيه في مجموعة الهدف | — | `main.py:1265-1285` | يعرض القائمة أو يرسل الرسالة الجاهزة رقم N | أي من يستطيع الرد في `TARGET_GROUP_ID` |
| `sv_st_{tid}` | `supervisor_card.py:65`، `supervisor_card.py:164-183` | `alert_ui.py:1035` | منبثق بملخص الحالة | مشرف مصرّح (`alert_ui.py:595`) |
| `sv_a_{tid}` استلام | 〃 | `alert_ui.py:1041` | استلام ذري عبر `claim_supervisor_task` (UPDATE شرطي) | 〃 |
| `sv_fin_` إنجاز، `sv_rel_` تحرير، `sv_tr_` تحويل، `sv_rop_` إعادة فتح | 〃 | `alert_ui.py:1070`، `alert_ui.py:1093`، `alert_ui.py:1112`، `alert_ui.py:1131` | انتقالات آلة الحالات مع سجل أحداث | 〃 |
| `sv_c_` و `sv_cm_{key}` تصنيف المرسل | 〃 | `alert_ui.py:1151`، `alert_ui.py:1183` | تصنيف (طالب، انتباه، يجب الحذر، كذاب، سارق، إزالة) في `sender_labels` | 〃 |
| `sv_r_` و `sv_rm_{key}` تقييم | 〃 | `alert_ui.py:1156`، `alert_ui.py:1231` | تقييم الطلب | 〃 |
| `sv_qg_` و `sv_qb_` علامة جودة | 〃 | `alert_ui.py:1254` | precise أو wrong | 〃 |
| `sv_nt_` ملاحظة | 〃 | `alert_ui.py:1273` ثم `alert_ui.py:923` | طلب نص، وحفظ الرد التالي في الخاص | 〃 |
| `sv_lg_` السجل | 〃 | `alert_ui.py:1284` | منبثق من `supervisor_task_events` | 〃 |
| `sv_x_` متقدم، `sv_back_` رجوع | 〃 | `alert_ui.py:1161`، `alert_ui.py:1176` | تبديل قوائم الأزرار | 〃 |
| `sv_xb_` ثم `sv_xbx_` حظر المرسل بتأكيد | 〃 | `alert_ui.py:1166`، `alert_ui.py:1302` | `block_sender` بعد التأكيد | 〃 |
| `sv_xi_` معلومات، `sv_xd_` تشخيص | 〃 | `alert_ui.py:1328`، `alert_ui.py:1352` | منبثقات المرسل وحقائق التسليم | 〃 |
| `sv_xa_` إعادة تحليل | 〃 | `alert_ui.py:1369` | إعادة تشغيل الفلتر على النص | 〃 |
| `sv_xw_` قائمة بيضاء | 〃 | `alert_ui.py:1389` | إضافة محادثة المرسل إلى القائمة البيضاء | 〃 |
| `sv_xf_` إيجابي خاطئ | 〃 | `alert_ui.py:1417` | `negative_memory.mark_false_positive` | 〃 |
| `sv_xm_` كتم كلمة | 〃 | `alert_ui.py:1429` | `mute_word` لأول كلمة مطابقة | 〃 |
| `sv_xs_` تأجيل، `sv_xe_` تصعيد | 〃 | `alert_ui.py:1452`، `alert_ui.py:1470` | الحالة deferred، أو نسخ للمشرفين الآخرين | 〃 |
| `sv_xj_` تصدير JSON | 〃 | `alert_ui.py:1498` | تصدير بلا بيانات حساسة | 〃 |
| `sv_xc_` ثم `sv_xcg_` ردود جاهزة | 〃 | `alert_ui.py:1171`، `alert_ui.py:1531` | إرسال رد جاهز بعد التأكيد | 〃 |
| زر «🎛 لوحة التحكم» برابط URL | البطاقة الإدارية و `/panel` | لا callback | يفتح `RENDER_EXTERNAL_URL/admin` (https فقط) | أي من يرى البطاقة (والدخول نفسه محمي بالمصادقة) |

**قاعدة صلاحية أزرار `sv_`:** فحص المحادثة أولاً (يجب أن تكون هي الوجهة). بعدها: إذا كانت ADMIN_USER_IDS مضبوطة فوجود الضاغط فيها يكفي، وإلا يُفحص كونه عضواً فعلياً في قناة المشرفين، وفشل الفحص يعني الرفض (`alert_ui.py:595-643`). انتهاء الصلاحية بعد 7 أيام (`alert_ui.py:1022-1027`، `supervisor_card.py:227`). عدد الأفعال: **24 ثابت ACT** (`supervisor_card.py:65-93`)، ولكل ثابت فرع معالجة (`alert_ui.py:1035-1531`).

---

## 7) الإعدادات ومتغيرات البيئة

**الجرد الآلي:** **301 اسماً ثابتاً** تُقرأ عبر `SecretManager.get*` أو `os.getenv` أو `os.environ` في ملفات المشروع (خارج `tests/`)، إضافةً إلى مفاتيح ديناميكية للحسابات: `MAIN_*` و `ACCOUNT_{1..20}_{API_ID,API_HASH,PHONE,ENABLED,SESSION_STRING,SESSION_NAME}` (`config.py:1774-1782`، `dashboard/api.py:1658`). لوحة Next.js تقرأ **17 متغيراً** آخر عبر `process.env` (§12). القائمة الكاملة بالأسماء في الملحق 15-ج (الأمر 18). `render.yaml` يعرّف **192 مفتاحاً**، منها 39 بقيمة `sync: false`. **لا توجد أي قيمة سرية مكتوبة في render.yaml** (فحص آلي: كل مفاتيح TOKEN/HASH/PASSWORD/SESSION_STRING/DATABASE_URL إما `sync: false` أو `generateValue`).

### 7-أ) الأسرار (لا قيمة في المستودع)

| المتغير | الدور | المصدر |
|---|---|---|
| `ALERT_BOT_TOKEN` (و `BOT_TOKEN` احتياطاً) | توكن بوت التنبيهات | `render.yaml:616`، `main.py:556` |
| `MAIN_API_HASH`، `MAIN_SESSION_STRING`، `ACCOUNT_n_API_HASH`، `ACCOUNT_n_SESSION_STRING` | اعتماديات الحسابات [REDACTED] | `render.yaml:709-798` |
| `PANEL_API_HASH` / `PANEL_API_ID` | تطبيق API الافتراضي لمعالج ربط الحسابات | `render.yaml:801-808` |
| `DATABASE_URL` (و `DB_PASSWORD` بديلاً) | PostgreSQL / Supabase | `render.yaml:105`، `config.py:1035` |
| `SECRET_KEY_OVERRIDE` | مفتاح Fernet (يُولَّد على Render) | `render.yaml:144`، `dashboard/crypto.py:6` |
| `DASHBOARD_PASSWORD` | كلمة مرور المالك للوحة (مسار الاستعادة v16.2.0) | `render.yaml:684`، `dashboard/server.py:1362-1363` |
| `ENGINE_COMMAND_SECRET` | سر بوابة `/service/*` | `dashboard/server.py:440` (**غير معرَّف في render.yaml**) |
| `HEALTH_FULL_TOKEN` | حماية `/health/full` | `main.py:1745` (**غير معرَّف في render.yaml**) |
| `BACKUP_UPLOAD_TOKEN` | رفع النسخ | `render.yaml:138` |
| `SENTRY_DSN` | **بلا أثر** (مقبول ولكنه no-op) | `requirements.txt:41-47`، `config.py:1394` |
| `BR7_APPLY_DSN` | DSN لسكربت تطبيق مخطط br7 فقط | `migrations/README.md` |

### 7-ب) الإعدادات العامة الأساسية

| المتغير | الافتراضي | الأثر العملي | الدليل |
|---|---|---|---|
| `TARGET_GROUP_ID` | لا يوجد | وجهة بطاقة الأعضاء. غيابها يعني وضع الخمول (لا مراقبة ولا تنبيهات) | `config.py:856`، `worklog.md:1407` |
| `ADMIN_CHAT_ID` | لا يوجد | محادثة الأوامر القديمة، ورسائلها مستثناة من الالتقاط | `config.py:857`، `monitors.py:1911` |
| `SUPERVISORS_CHANNEL_ID` | لا يوجد | قناة المشرفين: وجهة البطاقة الإدارية ونطاق الأوامر وأساس حوكمة العضوية | `config.py:925` |
| `ADMIN_ALERT_CHAT_ID` | لا يوجد | الوجهة الإدارية البديلة | `config.py:877` |
| `ADMIN_USER_IDS` | فارغ، والمالك يُضاف دائماً | تصريح فوري للأوامر والأزرار | `config.py:898-916` |
| `DB_TYPE` | sqlite | sqlite أو postgresql | `config.py:996` |
| `PORT` | 10000 | منفذ خادم الصحة واللوحة | `main.py:1782` |
| `RENDER_EXTERNAL_URL` | لا يوجد | رابط زر اللوحة في `/panel` والبطاقة (https فقط) | `bot_commands.py:580-588` |
| `MEMORY_LIMIT_MB` | "" (تلقائي) | أساس نسب حارس الذاكرة | `memory_guard.py:147` |
| `PROCESSING_WORKERS` / `PRODUCER_WORKERS` | 8 عمّال (حسب سجل التحميل) | التوازي | `main.py:851-854`، سجل pytest: «Workers: 8» |
| `QUEUE_ADMISSION_MAX` | 400 | صمام القبول | `monitors.py:2050` |
| `MAX_ALERTS_PER_MINUTE` / `MAX_ALERTS_PER_HOUR` / `ALERT_COOLDOWN` | انظر config.py | حدود المعدل | `database.py:4810` |
| `CONTACT_TEMPLATES_JSON` / `CONTACT_PHONE` | فارغ | الرسائل الجاهزة (`/templates` وقائمة tpl) | `config.py:1858-1942` |
| `HEALTH_SNAPSHOT_INTERVAL_SECONDS` | 10 | حداثة لقطة الصحة | `main.py:1680` |
| `KEEP_ALIVE_INTERVAL_SECONDS` | 600 | ping ذاتي | `main.py:1856` |
| `DIGEST_HOUR_UTC` | 20 | موعد التقرير اليومي | `config.py:1322` |
| `TRUSTED_PROXIES` | — | تحديد IP الحقيقي خلف الوكيل | `security.py:387`، `render.yaml:86` |
| `REQUIRE_PERSISTENT_STORAGE` / `ALLOW_EPHEMERAL_SQLITE` | غير مضبوطين | رفض الإقلاع على SQLite مؤقت | `database.py:291-302` |

### 7-ج) مفاتيح الميزات (Feature Flags) وأثر كل منها

| المفتاح | الافتراضي | الأثر عند التغيير | الدليل |
|---|---|---|---|
| `DUAL_ALERTS_ENABLED` | True | false: لا بطاقة إدارية (مسار الأعضاء فقط) | `config.py:892`، `main.py:550` |
| `ADMIN_CARD_ENABLED` | True | false: لا بطاقة إدارية | `config.py:951`، `main.py:550` |
| `ADMIN_TASKS_ENABLED` | انظر config.py | أزرار العمل على البطاقة الإدارية | `config.py` (الوصف في `config.py:1578`) |
| `BOTS_RELAY_ENABLED` | True | يشغّل أو يوقف محوّل البوتات | `config.py:1377` |
| `BOTS_RELAY_BOTS` | "S-bot,Engazz,طلبات" | قائمة البوتات المحوَّلة | `config.py:1378-1379` |
| `BOTS_RELAY_SKIP_PIPELINE` | True | false: الرسالة تُحوَّل **وتدخل الطابور أيضاً** (خطر تكرار) | `config.py:1385`، `monitors.py:1955` |
| `BOTS_RELAY_DEDUP_TTL_SECONDS` | 120 | نافذة كتم التكرار بين الحسابات | `config.py:1382-1383` |
| `BOTS_RELAY_SILENT` | False | إرسال صامت | `config.py:1386` |
| `CAPTURE_FROM_BOTS` | True (حسب التعليق) | التقاط البوتات الخارجية | `monitors.py:1924-1926` |
| `FAST_CAPTURE_ENABLED` / `FAST_GATE_ENABLED` | — | مسارا الالتقاط السريع و FastGate | الجرد 15-ج |
| `ALERT_DELIVERY_V2` | — | محرك deliver_alert و outbox | `main.py:3290-3292` |
| `ALERT_MEMBERSHIP_CANARY` | — | كاناري العضوية الدوري | `main.py:3294` |
| `ALERT_RTL_FORMAT` | — | تخطيط RTL | `contact_target.py:163` |
| `REALTIME_SENDER_RESOLVE_ENABLED` | — | الحل اللحظي للهوية (v17.7) | `monitors.py:2770` |
| `DEDUP_ENABLED` / `SIMILARITY_ENABLED` / `ANTISPAM_ENABLED` / `NEGATION_ENABLED` / `CLAUSE_RESCORE_ENABLED` / `FUZZY_MATCHING_ENABLED` / `PREFILTER_ENABLED` / `AD_DETECTION_ENABLED` / `RULE_ENGINE_ENABLED` / `ALLOWLIST_ENABLED` | — | تشغيل أو إيقاف بوابات الخط المقابلة | الجرد 15-ج، `filter_engine.py:2128` |
| `REPLY_FIX_ENABLED` | — | الرد التعويضي | `reply_fix.py:101` |
| `DASHBOARD_ENABLED` | True | تركيب `/admin` | `main.py:1771` |
| `ACTIVITY_MESSAGE_ENABLED` | — | رسالة النشاط الدورية | `main.py:3254` |
| `DIGEST_ENABLED` | True | التقرير اليومي | `config.py:1321` |
| `METRICS_ENABLED` | True | مقاييس داخلية | `config.py:1446` |
| `PROMETHEUS_ENABLED` / `SENTRY_DSN` | False / None | **no-op موثَّق** | `requirements.txt:41-47` |

### 7-د) متغيرات مقروءة في config.py وغير مستهلكة في أي مكان آخر

**39 اسماً** لا يظهر أي منها خارج `config.py` (بحث `grep -rlw` على كل ملفات `.py` خارج tests). بعضها يُستعمل داخل config.py نفسه (LOG_LEVEL، LOG_DIAGNOSE، ENVIRONMENT، DOWNLOAD_PATH، CONTACT_PHONE، FUZZY_MATCH_THRESHOLD)، والباقي مرشّح لأن يكون **إعداداً ميتاً**:

`ADMIN_BOT_ENABLED, ADMIN_BOT_TOKEN, ALERT_BUTTONS_ENABLED, ALERT_FORWARD_FALLBACK, ALERT_MAX_TEXT_LEN, ALERT_SHOW_SCORE, ALERT_TARGET_TOPIC_ID, ALERT_VIEW_BUTTON_MODE, ALERT_WITH_CONTACT_BUTTON, CACHE_TTL, DASHBOARD_OVERVIEW_TTL_S, DB_BATCH_SIZE, DB_POOL_SIZE, DEAD_LETTER_RETRY_DELAY, DISTANCE_{CLOSE,MEDIUM,FAR,VERY_FAR}_THRESHOLD, FLOOD_WAIT_MULTIPLIER, FUZZY_SIMILARITY_THRESHOLD, LENGTH_MODIFIER_{SHORT,MEDIUM,LONG,VERY_LONG}, MAX_RECENT_HASHES, MAX_RETRIES, MAX_WORDS_COUNT, MAX_WORKER_RESTARTS, NEGATION_CLAUSE_BOUNDARIES_ENABLED, PROMETHEUS_ENABLED, PROMETHEUS_PORT, RETRY_DELAY, SENTRY_DSN`.

مثال مؤكَّد: `ADMIN_BOT_TOKEN` يُقرأ (`config.py:1196`)، لكن بوت الإدارة يُبنى بتوكن بوت التنبيهات نفسه (`main.py:556`).

---

## 8) نموذج البيانات

### 8-أ) المحرّكان
- **SQLite** (الافتراضي محلياً) عبر aiosqlite، و **PostgreSQL** عبر asyncpg عند وجود `DATABASE_URL`. الـ DDL يُكتب بلهجة SQLite ثم يُترجم بـ `_pg_translate_ddl` (`database.py:1371-1373`).
- **قاعدة الترحيلات الإضافية الـ idempotent:** دوال `_migrate_*` تضيف أعمدة بـ `ALTER TABLE … ADD COLUMN IF NOT EXISTS` على PostgreSQL، مع معالجة «duplicate column» على SQLite. الدوال: `_migrate_bigint_ids` (`database.py:1094`)، و `_migrate_sender_intel` (`database.py:1201`)، و `_migrate_alert_context` (`database.py:1249`)، و `_migrate_alert_delivery` (`database.py:1313`)، و `_migrate_sources_extra` (`database.py:1438`)، و `_migrate_queue_inflight` (`database.py:1700`)، و `_migrate_panel_auth` (`database.py:1763`)، وترحيل `msg_date_ts` في v18.8.0 (`database.py:1889-1898`)، و `_migrate_intel_entities` (`database.py:2974`)، و `_migrate_sender_account_hashes` (`database.py:3329`)، و `_migrate_sender_access` (`database.py:3357`).

### 8-ب) جداول التشغيل في المخطط public (40 جدولاً: 35 في database.py و 5 في link_access_db.py)

| المجموعة | الجداول (موضع الإنشاء) | أعمدة / قيود مهمة |
|---|---|---|
| الرسائل والتنبيهات | `messages` (`database.py:671`)، `alerts` (`database.py:683`) | `alerts.message_hash UNIQUE NOT NULL`، و decision و confidence و reasons، و 9 أعمدة سياق من v17.3 (sender_username، sender_display، sender_contact_url، message_id، msg_link، group_link، chat_username، topic_id، buttons_json)، و msg_date_ts |
| الطابور والفشل | `processing_queue` (`database.py:770`)، `dead_letters` (`database.py:780`)، `alert_dedup` (`database.py:789`) | in-flight (v12.1)، وبصمات dedup |
| التسليم | `alert_deliveries` (`database.py:1352`) | message_hash و attempt_no و transport و tier و status و error_class و bot_message_id و planned/delivered_keyboard وحالات الأزرار الثلاثة و degraded و repair_state |
| المرسلون | `sender_stats` (711)، `sender_contacts` (722)، `blocked_senders` (758)، `blocked_chats` (764)، `spam_watch` (796)، `spam_ignore` (804)، `telegram_usernames_history` (878)، `sender_account_hashes` (3332)، `sender_access` (3360)، `sender_labels` (6392) | سمعة، وحظر، وهاشات وصول لكل حساب، وتصنيف المشرفين |
| الذكاء والسياق | `users` (2834)، `group_memberships` (2857)، `group_messages` (2878)، `message_analysis` (2912)، `user_activity` (2944) | intent، و intent_confidence، و spam_score، و advertisement_score… |
| الإعدادات والحوكمة | `sources` (811)، `rules` (822)، `allowed_entities` (834)، `features` (842)، `notifications` (848)، `audit_logs` (859)، `app_settings` (870)، `system_health` (751) | app_settings تحفظ: المفوَّضين، والصيانة، والمستبعدات، وعدّاد الإقلاع، والذاكرة السلبية |
| اللوحة | `panel_accounts` (888)، `panel_users` (1771)، `panel_sessions` (1787) | `panel_accounts`: phone UNIQUE، و api_hash_encrypted، و session_encrypted NOT NULL (Fernet). `panel_users`: password_hash و password_algo و role و totp_secret_encrypted و recovery_codes |
| المشرفون | `supervisor_tasks` (6167)، `supervisor_task_events` (6187)، `supervisor_card_copies` (6402) | task_id و msg_hash و state و claimed_by و classification و rating و admin_chat_id/admin_message_id و msg_date_ts |
| طبقة الوصول v17.6 | `sender_usernames` (`link_access_db.py:280`)، `sender_route_health` (296)، `chat_profiles` (310)، `chat_access` (335)، `chat_topics` (351) | صحة المسارات و blocked_until، والوصول لكل حساب |

### 8-ج) الترحيلات المتسلسلة (`migrations/`)

| الملف | المحتوى |
|---|---|
| `0002_unified_alerts.sql` | جداول التنبيهات الموحّدة |
| `0003_queue_inflight.sql` | أعمدة in-flight للطابور |
| `0004_remove_dashboard.sql` | 3 عبارات `DROP TABLE` (v14.0 «No Dashboard») |
| `0005_remove_dashboard_br7.sql` | 5 عبارات `DROP TABLE` لجداول dashboard في مخطط br7 |
| `0006_panel_auth.sql` | `panel_users` و `panel_sessions` |
| `0007_alert_delivery.sql` | `alert_deliveries` |
| `0008_link_access.sql` | 5 جداول الوصول، مع 5 أوامر `ENABLE ROW LEVEL SECURITY` |
| `0009_supervisor_tasks.sql` | `supervisor_tasks` و `supervisor_task_events` |
| `0010_dual_alert_channels.sql` | `sender_labels` و `supervisor_card_copies` |
| `br7_schema_v1.sql` | مخطط مستقبلي `br7` فيه **39 جدولاً** في الملف الحالي، إضافةً إلى `public.schema_migrations`. README يذكر 44 جدولاً وقت التطبيق، والفرق هو جداول dashboard الخمسة التي تحذفها 0005. **لا تستخدمه شيفرة البوت** (الملف الوحيد الذي يشير إليه هو `scripts/apply_br7_schema.py`) |

### 8-د) قواعد الأمان (RLS)
- `br7_schema_v1.sql:1261-1262`: حلقة تفعّل RLS على كل جداول br7 بلا policies، أي رفض افتراضي لغير المالك. الصلاحيات لـ `service_role` فقط (`migrations/README.md`).
- `scripts/supabase_rls.sql:34` و `scripts/supabase_rls_v16.sql:41`: تفعيل RLS على جداول public عبر حلقة.
- `migrations/0008_link_access.sql`: خمسة أوامر RLS.
- **ما إذا كانت هذه السكربتات مطبَّقة فعلياً على Supabase الإنتاجي: غير محسوم — يحتاج تأكيداً** (لم يُتصل بـ Supabase في هذا الفحص).

---

## 9) الأمن والحوكمة

| المحور | الآلية | الدليل |
|---|---|---|
| من هو «المالك»؟ | ثابت `OWNER_USER_ID` مكتوب في الشيفرة ويُضاف دائماً إلى ADMIN_USER_IDS حتى لو كانت فارغة | `bot_commands.py:123`، `config.py:914` |
| ADMIN_USER_IDS | تصريح فوري للأوامر والأزرار بلا شبكة | `bot_commands.py:234-248` |
| المفوَّضون الديناميكيون | قائمة JSON في `app_settings[bot_extra_admin_ids]` عبر `/addadmin` | `bot_commands.py:124`، `bot_commands.py:1694-1738` |
| عضوية قناة المشرفين | `get_permissions(dest, sid)`: ليس `has_left` وليس `is_banned`، مع كاش TTL مدته 300 ث، وفشل الفحص يعني الرفض | `bot_commands.py:126`، `bot_commands.py:265-300`، `alert_ui.py:621-633` |
| الأوامر العامة | start و help و about و version و report تتجاوز الحوكمة | `bot_commands.py:121` |
| تدقيق الرفض | كل أمر مرفوض يُسجَّل `cmd_denied` في audit_logs | `bot_commands.py:1760-1762` |
| جلسات اللوحة | توكن عشوائي يُخزَّن **هاشه** فقط، و TTL قابل للضبط، وحد أقصى للجلسات، وإبطال | `dashboard/auth/sessions.py:30-40`، `dashboard/auth/sessions.py:57-166` |
| كلمات المرور | Argon2id (time_cost=3، memory=64MiB، parallelism=4)، واحتياط scrypt بـ n=2^14 | `dashboard/auth/passwords.py:21-61` |
| كلمة المرور الافتراضية | الجلسة بعلم `must_change` تُمنع من كل المسارات إلا تغيير كلمة المرور (HTTP 428) | `dashboard/server.py:1288-1295` |
| TOTP | pyotp بنافذة ±1، ورموز استرداد. غياب المكتبة يعطّل التفعيل برسالة واضحة | `dashboard/auth/totp.py:20-59` |
| RBAC | owner ⊃ admin ⊃ operator ⊃ viewer، مع تسع صلاحيات تُفحص على الـ backend | `dashboard/auth/permissions.py:22-60`، `dashboard/server.py:82-96`، `dashboard/server.py:1312-1318` |
| CSRF | double-submit (كوكي وترويسة) مع هاش مخزَّن في الجلسة ومقارنة زمن ثابت | `dashboard/server.py:1296-1310` |
| حد المعدل | لكل IP على `/admin/api` (يشمل المسارات العامة)، وحد خاص لتسجيل الدخول مع قفل | `dashboard/server.py:1271-1279`، الجرد 15-ج (`DASHBOARD_LOGIN_*`) |
| ترويسات | `X-Content-Type-Options: nosniff`، و `X-Frame-Options: DENY`، و CSP صارمة لـ `/admin` | `dashboard/server.py:1325-1331` |
| بوابة الخدمة | `hmac.compare_digest` على `x-br7-command-secret`، وفشل-مغلق (503)، و 15 محاولة فاشلة في الدقيقة لكل IP | `dashboard/server.py:440-459` |
| التشفير (Fernet) | جلسات الحسابات و API_HASH مشفّرة بمفتاح `SECRET_KEY_OVERRIDE` عبر SecretManager، ولا تُعرض ولا تُسجَّل | `dashboard/crypto.py:1-50`، `database.py:888-905` |
| `/admin/api/ops/env` | يعيد أسماء المتغيرات وحالتها فقط، ويعرض القيم لقائمة بيضاء غير سرية | `dashboard/api.py:1633-1680` |
| حماية `/health` | `/health`: حالة فقط (ok/degraded/starting) بلا بيانات حساسة | `main.py:1723-1741` |
| حماية `/health/full` | **توكن اختياري**: بدون `HEALTH_FULL_TOKEN` يكون المسار عاماً، والمقارنة `!=` ليست زمن-ثابتة، والتوكن مقبول في query string. والحمولة تحوي `phone` كاملاً و `last_event_sender_id` | `main.py:1745-1750`، `main.py:1611-1623` |
| لوحة Next.js | middleware بوابة UX فقط، والتحقق الكامل HMAC-SHA256 مع `timingSafeEqual` في الخادم | `dashboard-next/middleware.ts:1-20`، `dashboard-next/lib/session.ts:20-35` |

---

## 10) التشغيل 24/7 والنشر

| البند | التفاصيل | الدليل |
|---|---|---|
| Render | web service، و `startCommand: python main.py`، و `healthCheckPath: /health`، و `autoDeploy: true`، والمنطقة frankfurt، و `plan: free` في المخطط (والتعليق يوصي بـ starter/standard لتشغيل 24/7 حقيقي). **الخطة الحية غير محسومة** | `render.yaml:49-57` |
| البناء | `pip install -r requirements.txt` (نطاقات نسخ، **لا** يستخدم requirements.lock) | `render.yaml:54` |
| ترتيب الإقلاع | (1) uvloop → (2) `EnhancedTelegramBot()` → (3) `initialize()`: حلقة رئيسية ثم **خادم الصحة أولاً في خيط مستقل** → (4) `db.connect()` (**فشلها يعني الخروج** `return False`) → (5) حارس الذاكرة → (6) ترطيب الذاكرة السلبية و dedup وصيانة الإقلاع → (7) عدّاد الإقلاع → (8) keep-alive → (9) دمج حسابات env واللوحة، ثم ربط تسلسلي بمهلة 120 ث لكل حساب و 3 ث بين الحسابات → (10) تسليح إعادة الاتصال → (11) عضوية بوت التنبيهات → (12) AlertBotClient وسياق الأوامر → (13) المعالجات (الأوامر القديمة، copy، التواصل) → (14) النشاط → (15) الحلقات الدورية → (16) outbox وكاناري → (17) `_boot_complete=True` → (18) `gc.freeze` | `main.py:4026-4045`، `main.py:2918-3305`، `main.py:2942-2944`، `main.py:3056-3083` |
| بوابات الفشل | فشل DB يعني «Initialization failed» و `sys.exit(1)`. وغياب الحسابات يعني تحذيراً فقط («monitoring disabled») مع استمرار الخدمة. وأي استثناء قاتل تُكتب بصمته في `system_health` قبل الخروج | `main.py:4041-4061`، `main.py:3044-3049` |
| حارس الذاكرة | فحص كل 30 ث، وتحذير عند 70%، و Soft Reset عند 85% (تفريغ ثم إغلاق DB ثم مسح الكاشات ثم إعادة الاتصال)، و Hard Reset عند 95% (`os._exit(1)` فيعيد Render التشغيل)، مع فواصل دنيا 900 ث | `memory_guard.py:80-99`، `memory_guard.py:316-324` |
| عدّاد إعادة التشغيل | `boot_count` و `prev_boot_ts` والإصدار في `/health/full → restarts` | `main.py:2413-2445`، `main.py:1658-1668` |
| الحلقات والمهام الدورية | انظر الجدول التالي | — |
| CI | GitHub Actions على كل push و PR: Python 3.11، وتثبيت `requirements.lock` و `requirements-dev.txt`، و `compileall`، و `pytest -q`، ومهلة 30 دقيقة | `.github/workflows/ci.yml:1-31` |
| نتيجة الاختبارات المحلية | **1829 passed in 71.68s** (Python 3.11، تثبيت `requirements.txt` و `requirements-dev.txt`) | الملحق 15-ج، الأمر 27 |

**الحلقات والمهام الدورية:**

| المهمة | الفترة / المحرك | الوظيفة | الدليل |
|---|---|---|---|
| consumer (المنتجون والعمّال و ack_flusher) | مستمر، و `sleep(1.0)` عند الفراغ | سحب الطابور ومعالجته | `main.py:661`، `main.py:851-880` |
| load_shed | تقريباً 10 إلى 30 ث | تخفيف الحمل (drain) | `main.py:909` |
| health snapshot | كل 10 ث (`HEALTH_SNAPSHOT_INTERVAL_SECONDS`) | بناء حمولة `/health/full` | `main.py:1671-1680` |
| keep_alive | كل 600 ث | ping ذاتي ضد السبات | `main.py:1820`، `main.py:1856` |
| stats reporter | `STATS_INTERVAL`=3600 | تقرير إحصاءات | `main.py:1889`، `config.py:1184` |
| cleanup | `CLEANUP_INTERVAL`=86400 | تنظيف الاحتفاظ | `main.py:1936`، `config.py:1185` |
| inflight recovery | `QUEUE_RECOVER_INTERVAL_SECONDS`=120 | استرداد العالق | `main.py:1978`، `config.py:1137` |
| alert outbox | `ALERT_OUTBOX_POLL_SECONDS`=10 | تسليم معلّق وإعادة محاولة | `main.py:2018`، `config.py:1291` |
| membership canary | `ALERT_MEMBERSHIP_CANARY_INTERVAL_S`=60 | فحص عضوية البوت | `main.py:2125-2132` |
| dedup cleanup | `DEDUP_CLEANUP_INTERVAL_SECONDS`=3600 | حذف بصمات منتهية | `main.py:2150-2158` |
| v17.6 prune | يومي (`sleep(86400)`) | صيانة طبقة الوصول | `main.py:2178` |
| daily digest | يومي عند `DIGEST_HOUR_UTC`=20 | تقرير للإدارة | `main.py:2208` |
| health check | `HEALTH_CHECK_INTERVAL`=60 | فحص الصحة | `main.py:2290`، `config.py:1186` |
| main client watchdog | `HEALTH_CHECK_INTERVAL` | ترقية main_client عند السقوط وإعادة تسجيل المعالجات | `main.py:2304`، `main.py:2353-2355` |
| memory monitor | `GC_INTERVAL`=60 | GC ومراقبة | `main.py:2359`، `config.py:1244` |
| memory guard | 30 ث | انظر أعلاه | `memory_guard.py:80` |
| db writer / db backup | مستمر و `SESSION_BACKUP_INTERVAL`=3600 | دفعات الكتابة والنسخ | `database.py:5869-5871`، `database.py:6035-6044` |
| reconnect (لكل حساب) | `RECONNECT_CHECK_INTERVAL`=15 | إعادة الاتصال | `monitors.py:1199`، `config.py:1158` |
| heartbeat (لكل حساب) | `HEARTBEAT_INTERVAL_SECONDS`=90 | نبض | `monitors.py:1155` |
| session rotate | `SESSION_REFRESH_INTERVAL`=43200 | تدوير الجلسة | `monitors.py:2913-2917` |
| مزامنة أعضاء المشرفين | كل 24 ساعة | `sv-member-sync-24h` | `alert_ui.py:794` |
| chat cache warmup / alert_bot boot check | مرة عند الإقلاع | تسخين الكاش وفحص البوت | `main.py:3287`، `main.py:3318` |

---

## 11) المراقبة والقياس

### 11-أ) أقسام `/health/full` (من الشيفرة)
الحمولة تُبنى كل 10 ث وتُقدَّم من اللقطة (`main.py:1671`، `main.py:1757-1765`). المفاتيح المرصودة في الكود:

| القسم | ماذا يقيس | القيمة الآن | الدلالة التشغيلية | الدليل |
|---|---|---|---|---|
| `status` / `boot_complete` | حالة الإقلاع | `ok`، و `uptime=68573` ث | `starting` قبل اكتمال الإقلاع | `main.py:1751-1756` |
| `restarts` | boot_count، والإصدار، و prev_boot_ts، و prev_boot_age_s | `version=18.9.0`، و `boot_count=113`، والإقلاع السابق 2026-12-19T01:25:58Z | كثرة الإقلاعات تعني حلقة انهيار | `main.py:1658-1668` |
| `accounts_loaded` / `monitor_detail` | لكل حساب: connected، و last_error، و flood_wait_s، و last_event_age_s، و events_received، و needs_relogin، و terminal_error، و phone، و row_id، و source | 8 محمّلة، و `monitors=6` متصلة، و 2 بحالة `needs_relogin=true` («Session expired»)، و **8/8 أرقام هواتف غير مُخفاة** [REDACTED] | حساب ميت أو محظور. **يحوي phone كاملاً** | `main.py:1611-1630` |
| `main_client_connected` | اتصال الحساب الرئيسي | `true` | ضروري للمعالجات القديمة | `main.py` (مفاتيح payload) |
| `db_latency_ms` | زمن DB | 401.98ms (مرتفع نسبياً، و PostgreSQL بعيد) | بطء التخزين | 〃 |
| `rss_mb` / `mem_guard` | الذاكرة وحالة الحارس | 291.2MB من حد 480MB، و `trend=stable`، و `soft_resets=0`، و `hard_resets=0` منذ الإقلاع | الاقتراب من Soft أو Hard Reset | `memory_guard.py:136` |
| `activity` | حارس الخدمة ورسالة النشاط | `real_events_total=163927`، و `last_real_activity_age_s=0.4` | تأخر الحلقة أو توقف الطابور | `unified_alerts/activity.py:70` |
| `system_health` | آخر أحداث المكونات (c، s، d، t)، ومنها بصمات الانهيار | 3 صفوف `memory/hard_reset` («rss ≥ 456MB») بتواريخ 2026-11-19 (مرتان) و 2026-11-20 | سبب آخر إعادة تشغيل | `main.py:1587-1590`، `main.py:4052-4058` |

**أقسام إضافية رُصدت في الاستجابة الحية** (32 مفتاحاً في الجذر):

| القسم | القيمة الآن | الدلالة التشغيلية |
|---|---|---|
| `checks` | `monitors_up=6/8`، و `main_client=up`، و `filter_processed=16860`، و `filter_accepted=429`، و `filter_review=1098` | نسبة القبول نحو 2.5% من الرسائل المحلَّلة |
| `alert_bot` | `bot_username=alzariqi711r_bot`، و `membership_status=administrator`، و `membership_ok=true` | البوت مشرف في قناة الهدف |
| `alert_delivery` | آخر ساعة 24/24 كاملة، وآخر 24 ساعة 507/507 (`full_rate=100.0`)، و `outbox.depth=0` | لا تسليم جزئي ولا تراكم في outbox |
| `alert_latency` | `samples=406`، و receive_lag p50/p90/p99 = 1566 / 4530 / 12279 ms، و **total_lag p50/p90/p99 = 349,278 / 791,465 / 1,085,052 ms** | الاستقبال من تيليجرام سريع (≈1.6 ث)، لكن الالتقاط إلى التنبيه يستغرق **≈5.8 / 13.2 / 18 دقيقة** |
| `unified_gate` | `capture_rejected_queue_full=76,413`، و `stale_dropped_queue_wait=5,476`، و `adaptive_wait_extension_used=14,808`، و `admin_card_sent=439`، و `admin_card_legacy_fallback=439` | فقد كبير عند صمام القبول، والبطاقة الإدارية تمر بالمسار القديم كلياً |
| `load_shed` | `admission_max=400`، و `degrade_at=200`، و `recover_at=100`، و `drain_mode=false` | لحظة الالتقاط لم يكن في حالة drain |
| `queue_size` | جذر الاستجابة = 54، و `checks.queue_size` = 0 | قيمتان من لحظتين مختلفتين داخل نفس اللقطة |
| `dual_alerts` | `enabled=true`، و `admin_bot_ready=true`، و attempted/sent/failed = 439/439/0 | التوزيع المزدوج يعمل |
| `supervisor_cards` | `tasks_total=0`، و `cards_with_rows=0`، وكل عدّادات callback = 0 | أزرار `sv_` لا تُرفق حياً. السبب المرجَّح علم `ADMIN_TASKS_ENABLED` مطفأ، لكنه **غير محسوم** |
| `fast_gate` | `engine=pyahocorasick`، و `patterns=7935`، و `checked=26677`، و `fast_rejected=9732` | محرك C فعّال في الإنتاج (خلافاً لبيئة CI، انظر R7) |
| `dedup` | `window_seconds=86400`، و `claimed=409`، و `blocked=30`، و `db_errors=0` | التكرار العابر للحسابات يعمل |
| `antispam` | `tracked_users=564`، و `spam_confirmed=731`، و `permanently_ignored=19678` | قائمة تجاهل دائم كبيرة |
| `fast_capture` | `saved=266956`، و `expired=159126`، و `deleted_recovered=11850` | — |

> **ملاحظة منهجية:** هذه العدّادات تبدو عدّادات العملية الحالية منذ آخر إقلاع (uptime ≈ 19 ساعة). كونها تراكمية عبر الإقلاعات **غير محسوم**. لم تُطبع أي قيمة حساسة: الأرقام الطويلة استُبدلت آلياً بـ `[REDACTED]`.

### 11-ب) زمن التسليم
- `AlertLatencyTracker` (`monitors.py:832`، والمثيل في `monitors.py:880`): يسجّل `receive_lag_ms` (تيليجرام إلى البوت) و `total_lag_ms` (الالتقاط إلى التنبيه) عند كل تنبيه (`monitors.py:5170-5172`)، ويعرض p50 و p90 و p99 وعدد العينات و `last_alert_age_s` في `/stats` و `/panel` والبطاقة الإدارية (`bot_commands.py:568-575`، `bot_commands.py:663-682`).
- **ملاحظة:** البرومبت ذكر p50/p95، والكود يعرض **p50/p90/p99** ولا يعرض p95.

### 11-ج) outbox وإعادة المحاولة وبوابة التكرار لكل وجهة
- **outbox:** `deliver_alert` يكتب الإيصال، والتسليم المؤجل يملكه عامل outbox (`monitors.py:4656-4690`، `main.py:2018`)، والسحب ذري بلا تعارض (`database.py:4709`).
- **إعادة المحاولة:** `_retry_send_alert` (`monitors.py:2974`)، و DLQ مع تحرير بصمة dedup عند الفشل (`monitors.py:4963-4965`)، و `ADMIN_SEND_MAX_RETRIES` لبوت الإدارة (`main.py:559`).
- **بوابة التكرار لكل وجهة:** بوت الإدارة نسخة مستقلة بفحص عضوية وسلّم مستقلين (`main.py:540-567`)، و `supervisor_card_copies` لكل نسخة إدارية (`database.py:6402`)، و `EARLY_DELIVERY_DEDUP_SIZE` و `ALERT_TIMEOUT_DUP_CHECK` (`alert_delivery.py:224`).

---

## 12) التكاملات الخارجية

| التكامل | الاستخدام | الدليل |
|---|---|---|
| Telegram MTProto (Telethon 1.45.0) | حسابات المراقبة، و AlertBotClient، ومعالج ربط الحسابات | `requirements.txt:11`، `monitors.py:1906`، `alert_ui.py:171`، `dashboard/link_flow.py:199` |
| Telegram Bot API | AlertBot (`send` و `send_plain` و `setMyCommands`) | `alert_bot.py:1140-1800` |
| Render | استضافة المحرك. ولوحة Next.js تستدعي Render API (deploy، env، restart، service) عبر `RENDER_API_KEY` و `RENDER_SERVICE_ID` | `render.yaml`، `dashboard-next/app/api/render/*`، متغيرات `process.env` |
| Vercel | استضافة dashboard-next، و rewrites في `vercel.json`، ومسارات deploy و webhooks | `vercel.json:1-36`، `dashboard-next/app/api/vercel/*` |
| Supabase / PostgreSQL | قاعدة الإنتاج (`DATABASE_URL`)، و `@supabase/ssr` في اللوحة، وسكربتات RLS والنسخ والترحيل | `dashboard-next/package.json:11-13`، `dashboard-next/lib/supabase.ts`، `scripts/supabase_*.py` |
| GitHub | CI (Actions)، ولوحة Next.js تستعمل `@octokit/rest` (commits، releases، runs، rerun، tag، secrets) | `.github/workflows/ci.yml`، `dashboard-next/app/api/github/*` |
| متغيرات dashboard-next | `ENGINE_COMMAND_SECRET, GITHUB_OWNER, GITHUB_REPO, GITHUB_TOKEN, LOG_LEVEL, NEXT_PUBLIC_SUPABASE_ANON_KEY, NEXT_PUBLIC_SUPABASE_URL, PREVIEW_ALLOW_MUTATIONS, RENDER_API_KEY, RENDER_SERVICE_ID, RENDER_URL, SESSION_SECRET, SUPABASE_SERVICE_ROLE_KEY, VERCEL_ENV, VERCEL_PROJECT_ID, VERCEL_TOKEN, WEBHOOK_SECRET` (17) | `grep process.env` (الملحق 15-ج) |
| رفع النسخ الاحتياطية | `BACKUP_UPLOAD_URL` و `BACKUP_UPLOAD_TOKEN` (اختياري) | `database.py:113`، `database.py:276-285` |

---

## 13) سجل الإصدارات المختصر (من worklog.md)

> **ملاحظة صادقة:** worklog.md (2120 سطراً) **غير مرتّب زمنياً**، وكثير من النسخ (مثل v10.x و v12.3 و v14.2 إلى v14.5 و v15.2 و v15.5 إلى v15.8 و v16.0 إلى v16.2) **لا قيد مستقلاً لها**، وإنما تُذكر داخل قيود أخرى أو في تعليقات الشيفرة. الجدول يسرد القيود الفعلية بأسطرها. سجل git المتاح (استنساخ سطحي، 81 commit) يبدأ من 2026-11-25.

| النسخة | ما أضافته (سطر واحد) | worklog:السطر |
|---|---|---|
| v11.5 | فلترة الطول 6..65، وتوحيد القالب، والرد التعويضي F | 356 |
| (Task 3) | دفع النشر وعزل الاختبارات ومطابقة v11.5 | 377 |
| v11.5.2 | حاجز صدى التنبيهات ضد التكرار والبطاقات الفارغة | 400 |
| v11.5.3 | تفعيل عميل أزرار التنبيهات من تحليل لوج الإنتاج | 420 |
| v11.6.0 | إصلاح شامل للقالب وروابط المرسل والأزرار | 439 |
| v11.6.0 (اختبار حي) | دفع واختبار حقيقي بالتوكنين | 461 |
| v11.7.0 | فحص شامل بثلاثة وكلاء وإصلاحات | 485 |
| v11.7.1 | إعادة بناء كاملة بعد إعادة تعيين البيئة، وأول دفع ناجح | 505 |
| (Task 16 و 17) | PR #1 مدموج، و Render live، والتحقق الحي من v11.7.1 | 523، 538 |
| v12.1.0 | التزامن الصلب، ومحرك الفلترة الموحّد، وصيغة الصورة المرجعية | 551 |
| v12.2.0 | تدقيق كامل، وإصلاح أمني S-1، ومرونة فلترة F-14 | 600 |
| v12.3.0 | نشر v12.2.0 وإغلاق P2 | 637 |
| v13.0 | إصلاح جذري لتكرار التنبيهات وتوحيد البطاقة | 659 |
| v14.0 | «No Dashboard»: فصل لوحة التحكم وحذفها | 674 |
| v14.0.2 | تنظيف بقايا اللوحة والدفع | 338 |
| v14.1.0 | فحص مزدوج للفلترة والتنبيهات وإصلاح العيوب | 313 |
| v14.1.1 | آخر دوال اللوحة الميتة والتعليقات الخادعة | 297 |
| v14.6.0 | نظام صيانة النشاط: رسالة النشاط وحارس الخدمة و `/health/full` | 691 |
| v14.6.1 | فصل الحيوية لكسر حلقة انهيار SIGTERM | 719 |
| v14.7.0 | التسليم الفوري: إصلاح الأزرار والكمون والحالات النهائية | 277 |
| v14.8.0 | إغلاق بقايا دليل الترقية، وتأجيل ملف CI | 742، 764 |
| v14.9.0 | دقة الفلترة F-01 و F-04 و F-15 و F-17 | 258 |
| v14.9.1 | استعادة أزرار التنبيهات وتصحيح سلّم الإصلاح الذاتي | 774، 821 |
| v14.9.2 | التخطيط المرجعي للأزرار | 832 |
| v14.9.3 | الصيغة المرجعية الموحّدة بلا تكرار | 863 |
| v14.10.0 | ربط حساب تيليجرام جديد من اللوحة | 228 |
| v15.1.0 | لوحة التحكم الخفيفة `/admin` | 905 |
| v15.2.0 | ربط الحسابات من تبويب «الحسابات» في `/admin` | 200 |
| v15.3.0 | إخفاء هوية B_bot من البطاقة | 965 |
| v15.4.0 | سرعة الالتقاط والمعالجة المتزامنة | 994 |
| v16.3.0 | بوابة السلك لأزرار البطاقة، وتقوية Supabase (تجهيز ثم تنفيذ حي) | 1047، 1085، 1110 |
| v16.4.0 | مستوى التحكم في اللوحة والدمج في main، وضمان الزرّين | 1127، 1184، 1556 |
| v16.5.0 | مركز التحكم الكامل على Vercel مع الدمج | 1192، 1220 |
| v16.6.0 | تفعيل إضافة الحسابات الحقيقية والعمل الدائم | 1239، 1261 |
| v17.0.0 | «لوحة عملاقة» بحفظ مزدوج Render و Supabase | 1280 |
| v17.1.0 | طبقة المزامنة واختبارات E2E | 1304 |
| v17.2.0 | التنفيذ الفوري على العملية الحارة | 1341 |
| (2026-11-27/28) | فحص طارئ، واستعادة TARGET/ADMIN، وعودة PostgreSQL، والحسابات 3/3، ووحدة الحسابات «v18» | 1397 إلى 1513 |
| v17.1 / v17.2 | توحيد روابط الأزرار ورابط تواصل ديناميكي مع المرسل | 1598، 1576 |
| v17.3 | المعرّفات في الخلفية وحفظ كل بيانات التنبيه في DB | 182 |
| v17.4 | القالب الأدنى: النص الأصلي والزرّان | 161 |
| v17.5 | موثوقية الأزرار ومحرك التسليم V2 و outbox | 1620، 1645، 1675 |
| v17.6 | طبقة الوصول للمرسل وللرسالة | 134 |
| v17.7 | الخوارزمية اللحظية للهوية | 101 |
| v17.8 | اتجاه عربي RTL | 1700 |
| v17.9 | صيغة `tg://openmessage` الحصرية | 72 |
| v18.0.0 | عتبة ذاكرة موحّدة وحارس ذكي | 1724 |
| v18.0.1 | إصلاح انحراف المخطط وفحص عضوية آمن | 1746 |
| (2026-12-17) | تصفير خط الأساس: من 53 فشلاً إلى صفر (1552 ناجحاً) | 1792 |
| v18.1.0 | النسخة المكتملة الموحّدة | 1817 |
| v18.2.0 | التوزيع المزدوج، المرحلة أ | 1849 |
| v18.3.0 | بطاقة المشرفين، المرحلة ب: أزرار العمل | 1886 |
| v18.4.1 | قناة الإدارة والمشرفين وجهةً | 1926 |
| v18.4.2 | حوكمة العضوية | 1970 |
| v18.5.0 | نظام الأوامر الخمسين | 1987 |
| v18.6.0 | محوّل تنبيهات بوتات الطلبات، والرفع الحقيقي | 2033، 2062 |
| v18.7.0 | بطاقة المشرفين المحسّنة والأداء ورابط اللوحة ودخول المالك | 2081 |
| v18.8.0 | زمن وصول تيليجرام الحقيقي وفلترة أسرع | 39 |
| v18.9.0 | API مخصص لكل حساب، وإضافة حساب BR7Manager | 1 |

---

## 14) المخاطر والملاحظات والفجوات

### 14-أ) سجل المخاطر

| # | الخطورة | الملاحظة | الدليل |
|---|---|---|---|
| R1 | **عالٍ (مؤكَّد حياً)** | `/health/full` يُرجع رقم هاتف كل حساب مراقبة **كاملاً بلا إخفاء**، ومعه `last_event_sender_id` و `last_event_chat_id` و `last_real_chat_id`. المسار **عام في الإنتاج الآن**: أجاب HTTP 200 بلا أي توكن، و 8/8 أرقام غير مُخفاة. `HEALTH_FULL_TOKEN` غير معرَّف في render.yaml. إضافةً إلى ذلك: المقارنة `!=` ليست زمن-ثابتة، والتوكن مقبول عبر `?token=` في الرابط فيظهر في سجلات الوكلاء | `main.py:1615`، `main.py:1622-1623`، `main.py:1745-1750`، `render.yaml` (لا مفتاح HEALTH_FULL_TOKEN) |
| R2 | **عالٍ** | ملف مُتتبَّع في git يحوي `DASHBOARD_USERNAME` و `DASHBOARD_PASSWORD` بقيم نصية صريحة [REDACTED]. إذا طابقت بيانات الإنتاج فهذا اختراق كامل للوحة. **المطابقة غير محسومة** | `scripts/br7_panel_smoke.sh:22-23` |
| R3 | متوسط | `vercel.json` يعيد توجيه `/admin/api/*` إلى خدمة Render **القديمة** `telegram-br7-7oyu.onrender.com`، وأربع وحدات في dashboard-next تستخدمها احتياطاً عند غياب `RENDER_URL`، بينما الخدمة الحية بحسب worklog هي `21kn`. ضبط `RENDER_URL` على Vercel **غير محسوم** | `vercel.json:10`، `dashboard-next/lib/bot/engine.ts:10`، `dashboard-next/lib/bot/engine-gateway.ts:15`، `dashboard-next/lib/bot/accounts-flow.ts:15`، `dashboard-next/lib/bot/reconcile.ts:22`، `worklog.md:1749` |
| R4 | متوسط | `/addadmin` مسموح لكل «مصرّح»، والتصريح يشمل **أي عضو في قناة المشرفين**. التفويض يُحفظ في DB **ويبقى بعد مغادرة القناة**، فعضو مؤقت يستطيع منح نفسه أو غيره صلاحية دائمة | `bot_commands.py:302-314`، `bot_commands.py:1098-1119`، `bot_commands.py:1694-1713` |
| R5 | متوسط | الأوامر القديمة على `main_client` في `ADMIN_CHAT_ID` (`/purge` و `/block` و `/unblock` و `/unspam` …) **بلا فحص لهوية المرسل**، وأي عضو في تلك المحادثة يستطيع تفريغ الطابور | `main.py:2466-2476`، `main.py:2555-2572` |
| R6 | متوسط | مسار الرد في مجموعة الهدف: من يرد على تنبيه بـ «تواصل» أو برقم يجعل **حساب المراقبة يرسل رسالة جاهزة إلى صاحب الطلب**، دون فحص لهوية الراد. الخطر يعتمد على كون الهدف قناة (لا ردود) أو مجموعة: **غير محسوم** | `main.py:1265-1285`، `main.py:1228-1240` |
| R7 | متوسط | `requirements.lock` (الذي يثبّته CI) **ينقصه** argon2-cffi و pyotp و pyahocorasick، فيختبر CI مسارات الاحتياط (scrypt، و TOTP معطّل، و AC بلغة Python) لا مسار الإنتاج. وفي المقابل يبني Render من `requirements.txt` بنطاقات، فالبناء غير قابل للتكرار | `requirements.lock`، `.github/workflows/ci.yml:21-23`، `render.yaml:54` |
| R8 | متوسط | فجوات في الاختبارات لميزات أمنية وتشغيلية حية: **TOTP** و **تشفير Fernet** (`dashboard/crypto.py`) و `adaptive.py` و `_digest_loop` و `_membership_canary_loop` و `_v176_prune_loop` و `generate_session.py` و **dashboard-next كله** بلا أي اختبار | §14-ج |
| R9 | منخفض | `render.yaml` لا يعرّف `SUPERVISORS_CHANNEL_ID` ولا `ADMIN_USER_IDS` ولا `ENGINE_COMMAND_SECRET` ولا `HEALTH_FULL_TOKEN` ولا `DUAL_ALERTS_ENABLED` ولا `ADMIN_TASKS_ENABLED`، فالمخطط لا يعكس التشغيل الفعلي (انحراف blueprint) | `render.yaml` (عدّ آلي = 0 لكل منها) |
| R10 | منخفض | `ctx.reporter_id` يُكتب على سياق مشترك بين كل الأوامر، فأمرا `/report` متزامنان قد يتبادلان هوية المبلِّغ | `bot_commands.py:1771-1775` (السطر 1773) |
| R11 | منخفض | `/start <param>` (رابط عميق) لا يطابق `^/start$` ومستثنى من `^/(?!start\b)`، فلا رد | `alert_ui.py:294`، `alert_ui.py:303` |
| R12 | منخفض | الأوامر في قناة المشرفين: إذا كانت قناة بثّ (broadcast) فمنشوراتها تحمل هوية القناة لا هوية المشرف، فيفشل فحص الحوكمة. **غير محسوم** (يعتمد على نوع المحادثة) | `alert_ui.py:872-887`، `bot_commands.py:302-314` |
| R13 | منخفض | `render.yaml` يحدد `plan: free`، ويعتمد التشغيل الدائم على keep-alive. الخطة الحية **غير محسومة** | `render.yaml:52`، `main.py:1820` |
| R14 | ملاحظة | ثابت معرّف المالك مكتوب في الشيفرة في ثلاثة مواضع (منها ثابت في `main.py:3863` لرسالة اختبار)، وتغييره يتطلب نشراً | `bot_commands.py:123`، `config.py:914`، `main.py:3863` |
| R15 | ملاحظة | رسالة commit و worklog لـ v18.9.0 تحويان رقم هاتف حساب مراقبة كاملاً (بيانات شخصية في تاريخ git العام) [REDACTED] | `worklog.md:17`، `worklog.md:34`، رسالة commit `4386b37` |
| R16 | ملاحظة | `scripts/br7_panel_smoke.sh` يحوي `MAIN_API_HASH` بشكل 32 سداسي عشري [REDACTED]. مع `MAIN_API_ID` الوهمي يبدو قيمة اختبار، لكن **ذلك غير محسوم** | `scripts/br7_panel_smoke.sh:17-18` |

| R17 | **عالٍ (حي)** | صمام القبول أسقط **76,413 حدثاً** (`capture_rejected_queue_full`) و 5,476 حدثاً قديماً في انتظار الطابور، مقابل 163,927 حدثاً حقيقياً منذ الإقلاع. جزء كبير من الرسائل لا يدخل الفلترة أصلاً، وأي طلب حقيقي بينها يضيع بصمت. نسبة الطلبات الحقيقية بين المُسقَط **غير محسومة** | `/health/full → unified_gate`، `monitors.py:2049-2066` |
| R18 | **عالٍ (حي)** | زمن الالتقاط إلى التنبيه p50 ≈ **5.8 دقائق**، و p90 ≈ 13.2، و p99 ≈ 18، بينما تأخر الاستقبال من تيليجرام p50 ≈ 1.6 ث فقط. الاختناق داخلي (الطابور والعمّال و `adaptive_wait_extension_used=14,808`)، وهو يناقض هدف «التنبيه الفوري» | `/health/full → alert_latency`، `monitors.py:832` |
| R19 | متوسط (حي) | ميزة v18.3.0 (أزرار العمل على بطاقة المشرفين) **غير مفعّلة في الإنتاج**: `supervisor_cards.tasks_total=0` و `admin_card_legacy_fallback=439/439`. السبب **غير محسوم** (المرجَّح أن `ADMIN_TASKS_ENABLED` مطفأ) | `/health/full → supervisor_cards`، `unified_gate` |
| R20 | متوسط (حي) | حسابا مراقبة (Account 5 و Account 7) بجلسة منتهية (`needs_relogin=true`)، فالتغطية الفعلية 6/8 | `/health/full → monitor_detail` |
| R21 | منخفض (حي) | سُجّلت 3 إعادات تشغيل قسرية بسبب الذاكرة (`rss ≥ 456MB`، الحد 480MB × 0.95) في 2026-11-19 و 2026-11-20. لا شيء منذ الإقلاع الحالي (`hard_resets=0`، و `trend=stable`) | `/health/full → system_health`، `memory_guard.py:84` |
| R22 | منخفض (حي) | `db_latency_ms ≈ 402ms` لقاعدة PostgreSQL بعيدة، وهي تضيف زمناً لكل عملية طابور | `/health/full → db_latency_ms` |

### 14-ب) سجل التناقضات (التحقق المتقاطع — المرحلة ج)

| # | الفحص | النتيجة | الدليل |
|---|---|---|---|
| C1 | ملفات مذكورة في البرومبت | `channel_rate.py` و `delivery_latency.py` **غير موجودين**. أقرب بديل: `AdaptiveRateLimiter` (`main.py:272`) و `AlertLatencyTracker` (`monitors.py:832`) | `ls` (الملحق، الأمر 21) |
| C2 | «worklog من v10 حتى اليوم» | أقدم قيد مستقل هو v11.5 (`worklog.md:356`)، و v10.x مذكورة عرضاً فقط | §13 |
| C3 | كل أمر موثَّق له معالج؟ | نعم: 50 في COMMANDS، و 50 في الراوتر، و 50 في الأقسام، والفرق ∅ | §5 |
| C4 | كل معالج له أمر؟ | الراوتر مطابق. لكن هناك **13 أمراً قديماً** في `main.py:2468` خارج COMMANDS، وغير مسجّلة في قائمة BotFather، ومعروضة في `/help` القديم فقط | `main.py:2466-2485` |
| C5 | كل زر له معالج؟ | أزرار `sv_*` الأربعة والعشرون لكل منها فرع، و `tpl`/`cnx` لهما معالجان. **العكس:** معالجات `cnt_` (`main.py:1206`) و `copy_` (`main.py:1054`، `alert_ui.py:275`) **بلا منتِج** في الشيفرة الحالية (بحث `cnt_`/`copy_` لم يجد مُنشئاً) | §6 |
| C6 | معالجات CallbackQuery على حساب مستخدم | `copy_` و `cnt_` و `tpl` و `cnx` مسجّلة على `main_client` وهو userbot. تيليجرام يسلّم CallbackQuery للبوت مالك الرسالة فقط، فهذه المعالجات تعمل فقط إذا أُرسلت الأزرار من الحساب نفسه. **غير محسوم ما إذا كانت قابلة للوصول** | `main.py:1054`، `main.py:1206-1249`، `main.py:1196-1203` |
| C7 | كل متغير بيئة مستخدَم؟ | **39 متغيراً** يُقرأ في config.py ولا يُستهلك في أي مكان آخر (§7-د)، منها `ADMIN_BOT_TOKEN` | §7-د |
| C8 | نص الأمر مقابل وظيفته | `/addchannel` موصوف «إضافة قناة تنبيهات» بينما يضيف **مصدر مراقبة**. و `/testchannel` يعد بقناة افتراضية لا يُنفّذها | `bot_commands.py:63`، `bot_commands.py:868-890`، `bot_commands.py:946-952` |
| C9 | عدد جداول br7 | README الترحيل: 44، والملف الحالي: 39. الفرق جداول dashboard الخمسة المحذوفة (0005)، **متّسق** بعد التحليل | `migrations/README.md`، `migrations/0005_remove_dashboard_br7.sql` |
| C10 | عدد الاختبارات | worklog يقول «1829/1829». الفحص: 1744 دالة `def test_` تتمدد بـ parametrize إلى **1829 مجمَّعة و 1829 ناجحة**، **متطابق** | `worklog.md:1` (رسالة commit)، الملحق 15-ج |
| C11 | نُسخ داخلية قديمة | `__version__` في alert_plan.py و alert_delivery.py = 17.5.0، و dedup و reply_fix = 14.5.1، و task_util = 14.8.0، و memory_guard = 18.0.0. و `/version` يعرض «Command System: v18.5.0». هذه نسخ وحدات لا تتناقض وظيفياً، لكنها قد تُربك القارئ | `alert_plan.py:35`، `alert_delivery.py:54`، `dedup.py:87`، `task_util.py:47`، `memory_guard.py:75`، `bot_commands.py:1625` |
| C12 | p95 في البرومبت | الكود يحسب p50 و p90 و p99 فقط | `bot_commands.py:663-672` |
| C13 | ملفات يتيمة أو ميتة | `br7_schema_v1.sql` غير مستخدم من البوت (تصميم مقصود). ومعالجات `cnt_` و `copy_` بلا منتِج (C5). ولم يُرصد ملف `.py` يتيم آخر (كل وحدات الجذر مستوردة، و `generate_session.py` أداة مستقلة) | `migrations/README.md`، §6 |

### 14-ج) خريطة فجوات الاختبار

| ميزة حية | هل يوجد اختبار؟ | الدليل (بحث في tests/) |
|---|---|---|
| TOTP (`dashboard/auth/totp.py`) | **لا** | `grep -l totp tests/` لم يُرجع أي ملف |
| تشفير Fernet (`dashboard/crypto.py`، `encrypt_text/decrypt_text`) | **لا** | لا مطابقة |
| `adaptive.py` (AdaptiveWeights) | **لا** | لا مطابقة |
| التقرير اليومي `_digest_loop` | **لا** | لا مطابقة |
| كاناري العضوية `_membership_canary_loop` | **لا** (حالة العضوية مختبرة، والحلقة غير مختبرة) | لا مطابقة للاسم |
| `_v176_prune_loop` | **لا** | لا مطابقة |
| `generate_session.py` | **لا** | لا مطابقة |
| الأوامر القديمة `_handle_admin_command` وقائمة tpl | **لا اختبار مباشر** رُصد | — |
| حارس الذاكرة (Soft/Hard Reset) | جزئي: التنظيف اليدوي فقط | `tests/test_dashboard_v15_8.py:122-141` |
| dashboard-next (TypeScript) | **لا** (لا سكربت test) | `dashboard-next/package.json:5-9` |

---

## 15) الملاحق

### 15-أ) مسرد المصطلحات
- **MTProto:** البروتوكول الأصلي لتيليجرام الذي تستخدمه Telethon للحسابات والبوت.
- **Bot API:** واجهة HTTP الرسمية للبوتات.
- **Userbot:** حساب مستخدم يُدار برمجياً (حسابات المراقبة).
- **Outbox:** طابور تسليم دائم يضمن إعادة المحاولة.
- **Dedup (إزالة التكرار):** منع تنبيه مكرر عبر بصمة محتوى.
- **Idempotent:** تكرار التنفيذ لا يغيّر النتيجة (ترحيلات `IF NOT EXISTS`).
- **RLS (Row Level Security):** أمان على مستوى الصف في PostgreSQL.
- **RBAC:** تحكم بالوصول حسب الدور.
- **CSRF:** تزوير الطلبات عبر المواقع.
- **TOTP:** رمز لمرة واحدة مبني على الوقت.
- **Fernet:** تشفير متماثل موثَّق من مكتبة cryptography.
- **Aho-Corasick:** خوارزمية مطابقة أنماط متعددة دفعة واحدة.
- **Bloom filter:** بنية احتمالية للعضوية.
- **p50/p90:** الوسيط والمئين التسعون للكمون.
- **Liveness:** فحص «العملية حيّة».
- **Fail-safe / Fail-closed:** عند الفشل، إما يستمر المسار الآمن، أو يُرفض الطلب.

### 15-ب) قائمة الملفات بالأحجام (أكبر 50 ملف Python، عدد الأسطر)
```
6854 database.py            1099 tests/test_bot_commands_v18_5.py  
5383 monitors.py             996 sender_resolver.py
4072 main.py                 955 nav_resolver.py
2901 dashboard/api.py        951 dashboard/auth/routes.py
2446 filter_engine.py        939 tests/test_dashboard_v15_1.py
2311 alert_bot.py            858 supervisor_card.py
1952 config.py               847 tests/test_nav_resolver.py
1793 alert_ui.py             778 tests/test_contact_target_v11_2.py
1790 bot_commands.py         763 antispam.py
1595 dashboard/server.py     742 tests/test_dashboard_v15_7.py
1310 message_context.py      736 contact_target.py
1287 link_access_db.py       728 memory_guard.py
 702 dashboard/link_flow.py  677 tests/test_bots_relay_v18_6.py
 665 tests/test_alert_bot_v10_8.py   661 tests/test_sender_mention_v2.py
 649 tests/test_sender_access_v10_7.py 635 tests/test_sender_resolver.py
 625 tests/test_v14_6_activity.py   609 tests/test_v17_buttons_spec.py
 597 unified_alerts/activity.py     583 tests/test_message_context.py
 550 tests/test_v12_4_dedup_hardening.py 546 tests/test_sender_contact_url_v17_2.py
 527 security.py             524 tests/test_v13_dedup_and_card.py
 506 reply_fix.py            501 tests/test_v18_8_realtime_arrival.py
 495 tests/test_supervisor_card_v18_3.py 495 tests/test_alertbot_membership_state.py
 472 fast_gate.py            471 tests/test_alert_template_v11_6.py
 468 alert_delivery.py       465 unified_alerts/card.py
 460 tests/test_alert_ui_v11.py 457 tests/test_link_access_v176.py
 452 classifier.py           446 tests/test_v176_integration.py
 440 tests/test_supervisors_channel_v18_4_1.py 437 alert_plan.py
 425 negative_memory.py      408 tests/test_fast_capture.py
```
الإجمالي: 143 ملف `.py` و **77,188 سطراً**؛ منها 50,432 سطراً خارج `tests/` و 26,756 سطراً في `tests/`. وملفات غير بايثون كبيرة: `worklog.md` (2120 سطراً)، و `README.md` (374)، و `render.yaml` (39,258 بايت)، و `keywords.json` (80,119 بايت).

### 15-ج) أوامر الفحص المنفذة فعلاً (مختصرة)
1. `find . -name "*.py" | xargs wc -l | sort -rn | head -60` (جدول الأحجام، الإجمالي 77188)
2. `cat requirements.txt runtime.txt pytest.ini .python-version requirements-dev.txt .github/workflows/ci.yml`
3. `grep -nE "^## |^# " worklog.md` و `grep -nE "^Task ID" worklog.md` (فهرسة القيود)
4. `grep -rnE "^(BOT_)?VERSION\s*=|__version__" --include=*.py .`
5. `grep -nE "add_event_handler|events\.(NewMessage|CallbackQuery)|router\.add_|async def main" …` (نقاط الدخول)
6. `grep -cE "r\.add_(get|post)\(" dashboard/server.py dashboard/auth/routes.py`، ومخرجه 77 و 16، ومعهما مساران للصحة، فالمجموع 95
7. قراءة `dashboard/server.py:425-470` و `dashboard/server.py:1263-1331` (البوابات والوسيط)
8. `python3 -c "ast…COMMANDS"`، ومخرجه `COMMANDS count = 50`
9. `sed -n 220,1790p bot_commands.py` (قراءة كل المعالجات)
10. `grep … handle_bot_command|MaintenanceGate|SetBotCommands` و `sed -n 260,340p alert_ui.py` و `sed -n 860,960p alert_ui.py`
11. `grep -nE "^ACT_|^STATE_|PREFIX" supervisor_card.py` و `grep -nE "action ==" alert_ui.py`
12. `grep -rnE "Button\.(inline|url)|callback_data" --include=*.py .` و `grep … cnt_|copy_`
13. `sed -n 1040,1290p main.py` و `sed -n 2457-2620p main.py` (المعالجات القديمة)
14. سكربت Python لاستخراج متغيرات البيئة بمطابقة متعددة الأسطر، ومخرجه **301** اسماً (`env_all.tsv`)
15. `grep -oE "\{prefix\}_[A-Z_]+"` (مفاتيح الحسابات الديناميكية)
16. سكربت فحص render.yaml للمفاتيح الحساسة (بلا طباعة قيم)، ومخرجه: كلها `sync:false` أو `generateValue`
17. سكربت مسح أنماط الأسرار في الملفات المتتبَّعة (مواقع فقط)، ومخرجه: `scripts/br7_panel_smoke.sh:18`، وعناوين PG وهمية في tests
18. حلقة `grep -rlw` لكل متغير مقروء في config.py فقط، ومخرجها **39** متغيراً غير مستهلك
19. `grep -nE "CREATE TABLE" database.py link_access_db.py migrations/*.sql`، ومخرجه 35 و 5 جداول تشغيل، و 39 جدولاً في br7
20. `grep -c "ENABLE ROW LEVEL SECURITY" …` و `grep -c DROP TABLE migrations/0004* migrations/0005*`
21. `ls channel_rate.py delivery_latency.py`، ومخرجه: No such file or directory
22. `grep -nE "_track_task\(|spawn_bg\(" …` واستخراج `sleep(...)` لكل حلقة
23. `grep -E "^(CLEANUP_INTERVAL|…)" env_all.tsv` (الافتراضيات)
24. `ls tests/test_*.py | wc -l`، ومخرجه **79**، و `grep -hcE "def test_" tests/*.py | paste -sd+ | bc`، ومخرجه **1744**
25. `git archive HEAD | tar -x` إلى مجلد مؤقت، ثم `uv venv -p 3.11`، ثم `uv pip install -r requirements.txt -r requirements-dev.txt`
26. `pytest --collect-only -qq` (مجموع 1829)
27. `pytest -o addopts="" -q -p no:cacheprovider -W ignore`، ومخرجه **`1829 passed in 71.68s (0:01:11)`**
28. `git status --short | wc -l`، ومخرجه **0** (المستودع لم يُمس)
29. سكربت Python للتحقق من تطابق COMMANDS والراوتر والأقسام، ومخرجه 50/50/50 والفرق ∅
30. `curl -sS -m 30 https://telegram-br7-21kn.onrender.com/health` و `/health/full`، ومخرجه `CONNECT tunnel failed, response 403` (المضيف غير مسموح في سياسة الشبكة)
31. `grep -rhoE "process\.env\.[A-Z0-9_]+" dashboard-next`، ومخرجه 17 متغيراً، و `find dashboard-next/app -name route.ts | wc -l` = 52، و `page.tsx` = 24
32. `grep -rnE "telegram-br7-(21kn|7oyu)"`، ومخرجه 7oyu ×10 مواضع و 21kn ×2
33. `sed -n 1590,1660p main.py` (حمولة monitor_detail، ومنها حقل phone)
34. `git rev-list --count HEAD`، ومخرجه 81، و `git log` لاستخراج النسخ
35. (بعد السماح بالمضيف عبر بطاقة تعديل البيئة) `curl https://telegram-br7-21kn.onrender.com/health`، ومخرجه `HTTP 200 {"status":"ok","database":"ok","db_healthy":true,...}`
36. `curl https://telegram-br7-21kn.onrender.com/health/full` **بلا توكن**، ومخرجه `HTTP 200` و 13,687 بايت و 32 مفتاحاً. حُلِّل بسكربت Python يطبع الأعداد فقط، ويستبدل كل رقم من 9 خانات فأكثر بـ `[REDACTED]`، ويعدّ الهواتف غير المُخفاة دون طباعتها (8)
37. تحويل الطوابع الزمنية لصفوف `system_health` إلى UTC

---

### تحقق تعريف الاكتمال
- [x] جداول الأقسام 4 إلى 12 ممتلئة، والخانات غير المؤكدة معلَّمة «غير محسوم» صراحة (بلا TODO).
- [x] عدد الأوامر = **50** = `COMMANDS` المحسوب (الأمر 8 و 29).
- [x] كل صف في مصفوفة الميزات يحمل `file:line` فُتح أو استُخرج بالأوامر.
- [x] سجل التناقضات مملوء (C1 إلى C13).
- [x] كل ما لم يُتحقق منه معلَّم «غير محسوم»: الخطة الحية، والمعرّفات، وتطبيق RLS، و RENDER_URL على Vercel، وسبب تعطّل أزرار المشرفين. الإصدار الحي وعدد الحسابات **تحققا حياً** (المرحلة د).
