#!/usr/bin/env python3
"""
config.py – Configuration Manager v14.5.1 (IntentEngine-NLP Edition, HARDENED)
Supports: SQLite, PostgreSQL (via DATABASE_URL)
Compatible with: keywords.json v14.0.x, filter_engine.py v14.5.1,
                 monitors.py v9.7 (hardened)

v14.5.1 (this pass) — correction pass aligned with filter_engine.py v14.5.1:
  * Added 9 config fields that filter_engine.py v14.5.x has always read
    via `_cfg(...)` fallbacks but which were never declared in _ConfigData:
        FUZZY_SCORE_CUTOFF, REGEX_TIMEOUT_S, REGEX_GUARD_WORKERS,
        FILTER_EXECUTOR_WORKERS, METRICS_WINDOW, METRICS_Z_THRESHOLD,
        METRICS_ENABLED, ADAPTIVE_ALPHA, HELP_ANCHOR_INTENT_WEIGHT.
    All were silently running at their hard-coded defaults. Each is now
    env-driven with the SAME default as the previous fallback → identical
    out-of-the-box behavior, full runtime tunability from now on.
  * DATABASE_URL: `sslmode=` in the query string is now parsed and exposed
    as CFG.DATABASE_SSL. Previously the entire query string was dropped,
    so a provider that FORCES SSL (Render, Heroku, DO) could either fail
    to connect or connect without TLS. Default = None → identical to
    asyncpg's own default when sslmode is absent (no behavior change).
  * MIN_ARABIC_CONFIDENCE is now the real gate in filter_engine's
    `_is_arabic` (see one-line patch in filter_engine.py changelog).
    Previously the field existed here but NOTHING read it — the filter
    hard-coded 0.12. Its DEFAULT is changed 0.7 → 0.12 so that wiring it
    in does not silently flip the effective threshold from "12% Arabic
    letters" to "70% Arabic letters" and reject every mixed message
    ("ابي حل assignment 2" = ratio 0.33 → would have been killed).
    Operators who had (pointlessly) set MIN_ARABIC_CONFIDENCE=0.7 in
    the environment keep their value — and it now actually does what the
    name says.
  * FUZZY_SCORE_CUTOFF now defaults to float(FUZZY_MATCH_THRESHOLD) so
    the legacy integer and the new float can never silently diverge.
    Setting FUZZY_MATCH_THRESHOLD=90 still works end-to-end.
  * BOT_VERSION and boot log lines now report "14.5.1", synchronized
    with FILTER_ENGINE_VERSION. Previous BOT_VERSION "14.0.0" made every
    deploy carry three contradictory version strings.
  * DEFAULT_CONTACT_TEMPLATES no longer embed the operator's phone number.
    Templates use a {phone} placeholder filled at load time from the
    CONTACT_PHONE env var (accounts.env). If unset, a WARNING is logged
    at boot and the placeholder renders as "—". The number previously in
    this file is still in git history and MUST be rotated by the operator.

v13.1 (previous pass):
  * _KW_CATEGORIES now includes "templates" and "template_patterns" — the
    two top-level keys keywords.json v14.0.x uses for Template-Driven
    Pattern Generation data. Without them the entire Template-Boost
    mechanism was dead on arrival, silently.
  * load_keywords() logs template counts explicitly so a future
    "silently empty category" regression is visible at boot.

v13.0 and earlier: see git history.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Final, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from loguru import logger

# =============================================================================
# Project root (absolute) — every file path below is anchored here so the app
# behaves identically no matter what the current working directory is.
# =============================================================================
PROJECT_DIR: Final[Path] = Path(__file__).resolve().parent

# =============================================================================
# JSON fallback (orjson if available)
# =============================================================================
try:
    import orjson

    def json_loads(s: str | bytes) -> Any:
        return orjson.loads(s)

    def json_dumps(obj: Any, **kw: Any) -> str:
        option = orjson.OPT_NON_STR_KEYS
        if kw.get("indent"):
            option |= orjson.OPT_INDENT_2
        return orjson.dumps(obj, option=option).decode("utf-8")

    def json_load(fp: Any, **kw: Any) -> Any:
        return orjson.loads(fp.read())

    JSON_AVAILABLE = "orjson"
except ImportError:
    import json as _json

    json_loads = _json.loads
    json_dumps = _json.dumps
    json_load = _json.load
    JSON_AVAILABLE = "stdlib"

# =============================================================================
# DATABASE_URL Parser
# =============================================================================
def parse_database_url(url: str) -> Dict[str, Any]:
    """Parse a PostgreSQL DATABASE_URL into connection parameters.

    v14.5.1: `sslmode=` in the query string is now extracted and mapped to
    the asyncpg `ssl` value (None/"require"/"verify-ca"/"verify-full").
    Legacy `postgres://` scheme is normalised; percent-encoded credentials
    are decoded; secrets are never logged.
    """
    raw = (url or "").strip()
    if raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://"):]

    parsed = urlparse(raw)
    if parsed.scheme != "postgresql":
        raise ValueError(
            "Invalid DATABASE_URL format (expected postgresql:// or postgres://)"
        )
    if not parsed.hostname:
        raise ValueError("Invalid DATABASE_URL: missing host")

    database = (parsed.path or "").lstrip("/")
    if not database:
        raise ValueError("Invalid DATABASE_URL: missing database name")

    # v14.5.1: sslmode extraction
    qs = parse_qs(parsed.query or "")
    sslmode_raw = (qs.get("sslmode", [""])[0] or "").lower()
    ssl_param: Optional[str] = None
    if sslmode_raw in ("require", "verify-ca", "verify-full"):
        ssl_param = sslmode_raw
    elif sslmode_raw in ("disable", "allow", "prefer"):
        # asyncpg default (sslmode unset) = prefer (try plain, fall back to TLS).
        # For "disable" we could map to ssl=False explicitly, but leaving it
        # None lets asyncpg use its default — which is exactly what a URL
        # WITHOUT sslmode= produces today, so both paths behave identically
        # unless the operator specifically asked for strict TLS.
        ssl_param = None

    return {
        "user": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "database": database,
        "ssl": ssl_param,           # v14.5.1 — was dropped entirely before
        "sslmode_raw": sslmode_raw, # kept for logging / diagnostics only
    }

# =============================================================================
# Loguru Configuration
# =============================================================================
def setup_logging(
    log_file: str = "bot.log",
    level: str = "INFO",
    rotation: str = "10 MB",
    retention: str = "7 days",
) -> None:
    logger.remove()
    plain_format = "{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{line} | {message}"
    console_format = (
        "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | "
        "<level>{level: <8}</level> | "
        "<cyan>{name}</cyan>:<cyan>{line}</cyan> | "
        "<level>{message}</level>"
    )
    try:
        logger.add(
            sys.stdout,
            level=level,
            format=console_format,
            colorize=True,
            enqueue=True,
        )
    except ValueError:
        logger.add(
            sys.stdout,
            level=level,
            format=plain_format,
            colorize=False,
            enqueue=True,
        )

    # v14.5.1: diagnose_enabled is now defined BEFORE the try block so it
    # is always bound even if logger.add fails; the final log line can no
    # longer raise NameError under any reordering.
    _is_production = (
        os.getenv("RENDER", "").lower() in ("1", "true", "yes")
        or os.getenv("ENVIRONMENT", "").lower() in ("prod", "production")
    )
    _diagnose = os.getenv("LOG_DIAGNOSE", "").lower() in ("1", "true", "yes")
    if _diagnose:
        diagnose_enabled = True
    elif _is_production:
        diagnose_enabled = False
    else:
        diagnose_enabled = True

    try:
        logger.add(
            log_file,
            level="DEBUG",
            format=plain_format,
            rotation=rotation,
            retention=retention,
            compression="gz",
            enqueue=True,
            backtrace=True,
            diagnose=diagnose_enabled,
        )
    except (ValueError, OSError) as e:
        logger.warning(f"File log sink disabled: {e}")
    logger.info(f"Logging initialized (JSON: {JSON_AVAILABLE}, diagnose: {diagnose_enabled})")

# =============================================================================
# Secret Manager (Fernet Encryption)
# =============================================================================
# ══ v19.0.0 (أمن حرج): كلمة مرور اللوحة ══
# قبل v19.0.0 كانت لـ DASHBOARD_PASSWORD قيمة افتراضية مكتوبة في الكود (ومنشورة
# في تاريخ git). ولأن مسار «استعادة المالك» يعيد تعيين كلمة مرور المالك لكل من
# يعرف كلمة مرور env، فالقيمة المنشورة = استيلاء كامل على اللوحة. الآن: لا قيمة
# افتراضية، وأي قيمة مسرّبة معروفة تُرفض (مقارنة بالبصمة لا بالنص).
_LEAKED_DASHBOARD_PASSWORD_SHA256 = frozenset({
    "750bc3f7934b1f749d26d05d879e828101ddb4ddd88f414d0201b5cc4411f573",
})


def _is_leaked_dashboard_password(pw: str) -> bool:
    import hashlib
    return hashlib.sha256(str(pw or "").encode("utf-8")).hexdigest() in _LEAKED_DASHBOARD_PASSWORD_SHA256


def _dashboard_env_password() -> str:
    """DASHBOARD_PASSWORD من البيئة، أو "" إن غابت أو كانت قيمة مسرّبة/قصيرة."""
    raw = str(os.getenv("DASHBOARD_PASSWORD", "") or "")
    if not raw:
        return ""
    if _is_leaked_dashboard_password(raw) or len(raw) < 8:
        import logging
        logging.getLogger(__name__).critical(
            "DASHBOARD_PASSWORD مرفوضة (قيمة مسرّبة معروفة أو أقصر من 8) — "
            "استعادة المالك من env معطّلة حتى تُضبط كلمة مرور جديدة قوية على Render"
        )
        return ""
    return raw


# ══ v19.1.0 (R14): معرّف المالك — مصدر واحد لكل الوحدات ══
# كان مكتوباً في ثلاثة مواضع (config/bot_commands/main) فتغييره يتطلب تعديلها
# كلها ونشراً. OWNER_USER_ID من env يتجاوزه (قيمة رقمية موجبة فقط).
def _owner_user_id() -> int:
    raw = str(os.getenv("OWNER_USER_ID", "") or "").strip()
    try:
        v = int(raw)
        if v > 0:
            return v
    except ValueError:
        pass
    return 8131176720


OWNER_USER_ID: int = _owner_user_id()


class SecretManager:
    _cache: Dict[str, Any] = {}
    _fernet: Optional[Fernet] = None

    @classmethod
    def _get_fernet(cls) -> Fernet:
        if cls._fernet is None:
            env_key = os.getenv("SECRET_KEY_OVERRIDE")
            if env_key:
                try:
                    cls._fernet = Fernet(env_key.encode())
                    logger.info("Loaded Fernet key from SECRET_KEY_OVERRIDE")
                    return cls._fernet
                except Exception as e:
                    logger.warning(f"Invalid SECRET_KEY_OVERRIDE: {e}, falling back to file")

            key_file = PROJECT_DIR / ".secret_key"
            if key_file.exists():
                key = key_file.read_bytes()
            else:
                key = Fernet.generate_key()
                key_file.write_bytes(key)
                key_file.chmod(0o600)
                logger.info("Generated new Fernet secret key")
            cls._fernet = Fernet(key)
        return cls._fernet

    @classmethod
    def encrypt_session(cls, session_path: str, output_path: str) -> bool:
        try:
            data = Path(session_path).read_bytes()
            encrypted = cls._get_fernet().encrypt(data)
            Path(output_path).write_bytes(encrypted)
            logger.info(f"Session encrypted: {session_path} -> {output_path}")
            return True
        except Exception as e:
            logger.error(f"Session encryption failed: {e}")
            return False

    @classmethod
    def decrypt_session(cls, encrypted_path: str, output_path: str) -> bool:
        try:
            data = Path(encrypted_path).read_bytes()
            decrypted = cls._get_fernet().decrypt(data)
            Path(output_path).write_bytes(decrypted)
            return True
        except Exception as e:
            logger.error(f"Session decryption failed: {e}")
            return False

    @classmethod
    def encrypt_text(cls, plain: str) -> Optional[str]:
        """v14.10.0: تشفير نص سرّي (Session String / API Hash للوحة التحكم)
        → Fernet token نصي يُخزَّن في DB. فشل → None (لا استثناءات للوحة)."""
        try:
            return cls._get_fernet().encrypt(plain.encode()).decode()
        except Exception as e:
            logger.error(f"SecretManager.encrypt_text failed: {type(e).__name__}")
            return None

    @classmethod
    def decrypt_text(cls, token: str) -> Optional[str]:
        """v14.10.0: فك تشفير سرّي مخزّن — None عند الفشل (فشل-آمن)."""
        try:
            return cls._get_fernet().decrypt(token.encode()).decode()
        except Exception as e:
            logger.error(f"SecretManager.decrypt_text failed: {type(e).__name__}")
            return None

    @classmethod
    def get(cls, key: str, default: Any = None, required: bool = True) -> Any:
        if key in cls._cache:
            return cls._cache[key]
        value = os.getenv(key, default)
        if required and value is None:
            raise EnvironmentError(
                f"[FATAL] Required env-var '{key}' is missing.\n"
                f"        Add it to accounts.env:  {key}=<value>"
            )
        cls._cache[key] = value
        return value

    @classmethod
    def get_int(cls, key: str, default: Optional[int] = None, required: bool = True) -> int:
        raw = cls.get(key, default=str(default) if default is not None else None, required=required)
        if raw is None:
            return 0
        try:
            return int(raw)
        except ValueError:
            raise ValueError(f"Env-var '{key}' must be an integer, got: {raw!r}")

    @classmethod
    def get_float(cls, key: str, default: Optional[float] = None, required: bool = True) -> float:
        raw = cls.get(key, default=str(default) if default is not None else None, required=required)
        if raw is None:
            return 0.0
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"Env-var '{key}' must be a float, got: {raw!r}")

    @classmethod
    def get_bool(cls, key: str, default: bool = False) -> bool:
        raw = cls.get(key, default=str(default).lower(), required=False)
        return str(raw).lower() in ("true", "1", "yes", "on")

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()

# =============================================================================
# Load .env — anchored to the project directory, not the CWD
# =============================================================================
load_dotenv(PROJECT_DIR / "accounts.env")

# =============================================================================
# Core Config Dataclass v14.5.1 – جميع المتغيرات
# =============================================================================
@dataclass(frozen=True, slots=True)
class _ConfigData:
    # ── Telegram ──
    TARGET_GROUP_ID: int
    ADMIN_CHAT_ID: int

    # ── v18.2.0 (المرحلة أ — التوزيع المزدوج، مواصفة المالك §4) ──
    # ADMIN_ALERT_CHAT_ID: وجهة بطاقات الطلبات الإدارية — الغياب/0 يعني
    # الاشتقاق من ADMIN_CHAT_ID (قاعدة التوافق §4 حرفياً).
    # DUAL_ALERTS_ENABLED/ADMIN_CARD_ENABLED: أعلام قابلة للإيقاف من البيئة
    # بلا نشر كود (قاطع طوارئ). الإرسال المزدوج لنفس المحادثة ممنوع —
    # تساوي الوجهتين ⇒ تعطيل قسري بخطأ واضح (يُسجل عند الإقلاع).
    ADMIN_ALERT_CHAT_ID: int
    DUAL_ALERTS_ENABLED: bool
    ADMIN_CARD_ENABLED: bool
    ADMIN_SEND_MAX_RETRIES: int

    # ── v18.3.0 (المرحلة ب — بطاقة المشرفين) ──
    # ADMIN_TASKS_ENABLED: أزرار العمل التفاعلية (استلام/تصنيف/تقييم/متقدم)
    # على البطاقة الإدارية — آلة حالات supervisor_tasks + callbacks. الافتراضي
    # مفعّل (أحدث رسالة صريحة من المالك «فعيل كل الميزات»). قاطع طوارئ
    # بلا نشر كود: false يعيد البطاقة الإدارية لقالب المرحلة أ حرفياً.
    ADMIN_TASKS_ENABLED: bool

    # ── v18.4.0/18.4.1 (بطاقة التنبيه — التوزيع المزدوج الكامل) ──
    # v18.4.1 (قرار المالك الحي): SUPERVISORS_CHANNEL_ID = وجهة بطاقة
    # المشرفين — قناة «Telegram_BR7 | الإدارة والمشرفين» (-1005786934817
    # افتراضياً من مواصفة المالك). نسخة واحدة من كل بطاقة في القناة،
    # والقيمة غير الرقمية/الصفرية تعيد الوضع القديم (خاص كل مشرف من
    # ADMIN_USER_IDS ثم ADMIN_ALERT_CHAT_ID) — فشل-آمن بلا انهيار.
    # ADMIN_USER_IDS: معرفات المشرفين المصرح لهم — الحوكمة فقط (لم تعد
    # وجهات): أزرار بطاقة المشرفين تعمل لهم حصراً (فحص from_user.id داخل
    # معالج الأزرار). المالك 8131176720 مضاف دائماً حتى لو كان ENV فارغاً
    # (مواصفة بطاقة التنبيه حرفياً). القائمة فارغة ⇒ السلوك القديم
    # (DM صاحبها / قناة مشرفها الفعلي عبر get_permissions).
    ADMIN_USER_IDS: tuple
    SUPERVISORS_CHANNEL_ID: int
    # MEMBERS_LABEL_DISPLAY: عرض تصنيف المشرفين على بطاقة الأعضاء —
    # full (الافتراضية) = التصنيفات الخمسة، soft = «طالب / يجب الحذر /
    # انتباه» فقط، off = إخفاء. أي قيمة أخرى تعامل كـ full (فشل-آمن).
    MEMBERS_LABEL_DISPLAY: str

    # ── Paths ──
    LOG_FILE: str
    DB_TYPE: str
    DB_FILE: str
    DB_HOST: Optional[str]
    DB_PORT: int
    DB_NAME: Optional[str]
    DB_USER: Optional[str]
    DB_PASSWORD: Optional[str]
    # v14.5.1: SSL mode extracted from DATABASE_URL's ?sslmode=... query.
    # None = asyncpg default (tries plain then TLS). "require" / "verify-ca"
    # / "verify-full" = strict TLS. Cloud providers that force SSL need
    # "require" at minimum — was dropped entirely before v14.5.1.
    DATABASE_SSL: Optional[str]
    DB_POOL_MIN: int
    DB_POOL_MAX: int

    DOWNLOAD_PATH: Path
    SESSIONS_DIR: Path
    SECURE_SESSIONS: bool

    # ── Message limits ──
    MAX_MESSAGE_LENGTH: int
    MIN_MESSAGE_LENGTH: int
    MAX_WORDS_COUNT: int

    # ── Cache & Queue ──
    MAX_CACHE_SIZE: int
    MESSAGE_QUEUE_SIZE: int
    PROCESSING_WORKERS: int
    PRODUCER_WORKERS: int
    # v15.4.1: سقف انتظار الطابور للأحداث الطازجة عند الوصول — الهجر
    # المرضي فقط (افتراضي 600s، 0 = معطّل). النضارة نفسها تُقاس عند
    # الالتقاط (MAX_EVENT_AGE_SECONDS) لا عند المعالجة.
    MAX_QUEUE_WAIT_SECONDS: int
    # ══ v15.5.0 Fresh-First Stability — كسر حلقة موت FIFO ══
    # المشكلة الحية (2026-11-22): الطابور يسحب الأقدم أولاً ومع تراكم
    # 1300+ صف كل رسالة طازجة كانت تموت انتظاراً (>600s) ثم تُرمى عند
    # البوابة — صفر تنبيهات دائم. الحل: الطازج يدخل بأولوية أعلى فيسحب
    # أولاً قبل العتيق (العتيق محكوم عليه تنظيفاً دورياً بلا خسارة).
    QUEUE_FRESH_PRIORITY: int
    # صمام قبول عند الالتقاط: عمق الطابور ≥ هذا الحد → الحدث الجديد يُسقط
    # فوراً عند الالتقاط (تكلفة صفر) بدل إطعام طابور لا يُلحق معالجته —
    # يمنع انفجار الذاكرة (hard_reset ×3 عند 456MB) وحلقة الإسقاط الشاملة.
    # 0 = معطّل.
    QUEUE_ADMISSION_MAX: int
    # v19.0.0 (R17/R18): رفض FastGate المبكر قبل طابور DB (بضمانات allowlist/allow rules)
    EARLY_FAST_REJECT_ENABLED: bool
    # v19.1.0 (R20): تذكير تيليجرام بالحسابات التي تحتاج إعادة دخول
    RELOGIN_REMINDER_ENABLED: bool
    RELOGIN_REMINDER_HOURS: int
    # تخفيف الحمل التلقائي (drain mode): عمق الطابور ≥ هذا الحد → fuzzy
    # يُعطّل مؤقتاً (exact/regex فقط) وإثراء المرسل عبر تيليجرام يتوقف —
    # الطاقة كلها للتنبيهات. يعود كل شيء تلقائياً تحت حد التعافي (hysteresis).
    # 0 = معطّل.
    FUZZY_DEGRADE_QUEUE_DEPTH: int
    FUZZY_RECOVER_QUEUE_DEPTH: int
    # سحب الطابور دفعة واحدة (صفوف لكل سحبة) — يخفض تنافس قفل SQLite
    # والعدد الهائل من الالتزامات (كان commit لكل رسالة ×12 مهمة).
    PRODUCER_POP_BATCH: int
    # ══ v15.6.0: البوابة السرعة + السقف التكيفي لانتظار الطابور ══
    # FastGate: رفض فوري (Aho-Corasick على مصادر القبول فقط) مكافئ لـ
    # no_keyword — يوفر 15-20 مسح شجرة لكل رسالة مرفوضة. false = كل
    # الرسائل تتحلل كاملاً كما v15.5.0.
    FAST_GATE_ENABLED: bool
    # الطبقة الاحتياطية: fallback الضبابي الحقيقي للمحرك قبل أي رفض فوري
    # (يغطي أي حافة رياضية نادرة لم تغطها متغيرات التحرير-1).
    FAST_GATE_RESCUE_FUZZY: bool
    # تحت الضغط (drain_mode أو طابور ≥ 50% من صمام القبول) يرفع سقف
    # انتظار الطابور MAX_QUEUE_WAIT_SECONDS — الحدث الطازج يُسلّم
    # متأخراً بدل إسقاطه (متأخر دقائق أفضل من أبدًا — فلسفة المالك).
    ADAPTIVE_QUEUE_WAIT_ENABLED: bool
    ADAPTIVE_QUEUE_WAIT_MULTIPLIER: int
    ADAPTIVE_QUEUE_WAIT_MAX_SECONDS: int
    CACHE_TTL: int
    MAX_RECENT_HASHES: int

    # ── Database Batch ──
    DB_BATCH_SIZE: int
    DB_BATCH_INTERVAL: int
    SQLITE_CACHE_SIZE: int
    DB_POOL_SIZE: int

    # ── Filter Engine (Legacy) ──
    FUZZY_MATCH_THRESHOLD: int
    SPAM_SCORE_THRESHOLD: float
    ALERT_COOLDOWN: int
    LANGUAGE_FILTER: bool
    MIN_ARABIC_CONFIDENCE: float
    BLOOM_FILTER_SIZE: int
    BLOOM_FILTER_FP: float

    # ── Scoring (Legacy) ──
    SCORE_DIRECT_MATCH: int
    SCORE_CONTEXT_MAX: int
    SCORE_INDIRECT: int
    SCORE_URGENCY: int
    SCORE_MIN_VALID: int

    # ── Resilience ──
    MAX_RETRIES: int
    RETRY_DELAY: int
    RETRY_BACKOFF: float
    FLOOD_WAIT_MULTIPLIER: float
    MAX_RECONNECT_BACKOFF: int
    RECONNECT_CHECK_INTERVAL: int
    MAX_WORKER_RESTARTS: int

    # ── Rate Limiting ──
    MAX_ALERTS_PER_MINUTE: int
    MAX_ALERTS_PER_HOUR: int
    ALERT_BURST_SIZE: int

    # ── Intervals ──
    STATS_INTERVAL: int
    CLEANUP_INTERVAL: int
    HEALTH_CHECK_INTERVAL: int
    HEALTH_MIN_MONITORS_RATIO: float
    SESSION_BACKUP_INTERVAL: int

    # ── v9.28-1: سياسات الاحتفاظ ──
    RETENTION_MESSAGES_DAYS: int
    RETENTION_AUDIT_DAYS: int
    RETENTION_NOTIFICATIONS_DAYS: int

    # ── Alert send behaviour ──
    ATTACH_GROUP_PHOTO: bool

    # ── Admin Bot ──
    ADMIN_BOT_ENABLED: bool
    ADMIN_BOT_TOKEN: Optional[str]

    # ── Alerts ──
    ALERT_WITH_BUTTONS: bool
    ALERT_SHOW_SCORE: bool
    ALERT_MAX_TEXT_LEN: int
    ALERT_WITH_COPY_BUTTON: bool
    ALERT_WITH_CONTACT_BUTTON: bool
    MAX_EVENT_AGE_SECONDS: int
    ALERT_CARD_MAX_CHARS: int
    QUEUE_STALE_PURGE_SECONDS: int
    QUEUE_INFLIGHT_MAX_AGE_SECONDS: int
    QUEUE_INFLIGHT_MAX_ATTEMPTS: int
    QUEUE_RECOVER_INTERVAL_SECONDS: int
    REPLY_FIX_ENABLED: bool
    REPLY_FIX_HOURLY_PER_USER: int
    REPLY_FIX_DAILY_CAP: int
    REPLY_FIX_JITTER_MIN: float
    REPLY_FIX_JITTER_MAX: float
    ALERT_BUTTONS_ENABLED: bool
    ALERT_FORWARD_FALLBACK: bool
    TARGET_MEMBERSHIP_CHECK: bool

    # ── v10.8 Alert Bot ──
    ALERT_BOT_TOKEN: Optional[str]
    ALERT_BOT_ENABLED: bool
    ALERT_BOT_TIMEOUT: float
    ALERT_BOT_MAX_RETRIES: int

    # ── Anti-Spam ──
    ANTISPAM_ENABLED: bool
    RULE_ENGINE_ENABLED: bool
    ALLOWLIST_ENABLED: bool
    ANTISPAM_WATCH_DURATION_SECONDS: int
    ANTISPAM_BURST_MESSAGES: int
    ANTISPAM_BURST_WINDOW_SECONDS: int
    ANTISPAM_SIMILARITY_THRESHOLD: float
    ANTISPAM_SIMILARITY_WINDOW_SECONDS: int
    ANTISPAM_CATEGORY_WINDOW_SECONDS: int
    ANTISPAM_DIRECT_SPAM_GROUPS: int
    ANTISPAM_DIRECT_SPAM_WINDOW_SECONDS: int
    ANTISPAM_CONFIRM_WINDOW_SECONDS: int
    ANTISPAM_CONFIRM_MESSAGES: int
    ANTISPAM_CONFIRM_GROUPS: int
    ANTISPAM_CONFIRM_ACTIVITY_WINDOW_SECONDS: int
    ANTISPAM_CONFIRM_SPAM_INDICATOR_REQUIRED: bool
    ANTISPAM_MEMORY_PER_USER: int
    ANTISPAM_MAX_TRACKED_USERS: int

    # ── Memory Limits ──
    ENTITY_CACHE_MAX_SIZE: int
    PROCESSED_HASHES_MAX_SIZE: int
    GC_INTERVAL: int
    # v18.0.0: عتبة التنبيه الإداري للذاكرة (MB).
    #   0 = تلقائي (مستحسن) — يُشتق من حد memory_guard × نسبة التحذير 70%
    #   (480×0.70 = 336MB) بحيث يتوافق التنبيه مع طبقة الإنفاذ الحقيقية
    #   دائماً. القيمة القديمة 256 كانت تحت الاستهلاك الأساسي الثابت
    #   (~284MB) فتسببت بتنبيهات كل 10 دقائق بلا أي إجراء فعلي.
    #   قيمة موجبة صريحة من env تُحترم كما هي (override يدوي).
    MEMORY_THRESHOLD_MB: int

    # ── Dead Letter ──
    DEAD_LETTER_MAX_RETRIES: int
    DEAD_LETTER_RETRY_DELAY: float
    DEAD_LETTER_CLEANUP_DAYS: int

    # ── Connection ──
    CONNECTION_TIMEOUT: int
    SESSION_REFRESH_INTERVAL: int

    # ── Fast Capture ──
    FAST_CAPTURE_ENABLED: bool
    CAPTURE_BUFFER_SIZE: int
    CAPTURE_TTL_SECONDS: int

    # ══ v15.0 Instant Capture ══
    # CAPTURE_FROM_BOTS: التقاط الرسائل الصادرة عن حسابات البوتات الأخرى في
    # مجموعات المراقبة (طلب المالك). الحماية من حلقة الصدى تبقى مفعّلة عبر
    # is_self_sender (بوت التنبيهات + حسابات المراقبة) وecho guard البطاقات.
    CAPTURE_FROM_BOTS: bool
    # سقوف جلب كيانات المرسل في المسار الحرج للالتقاط (ثوانٍ float).
    # الكيانات المخزنة تُعاد فورا (<5ms) — السقف يخص الجلب البارد فقط.
    CAPTURE_SENDER_TIMEOUT_S: float
    CAPTURE_INPUT_TIMEOUT_S: float
    # فحص عضوية بوت التنبيهات الاستباقي قبل الإرسال (TTL بالثواني) —
    # يضمن اكتشاف فقدان العضوية قبل أول تنبيه بلا أزرار لا بعده.
    ALERT_BOT_MEMBERSHIP_TTL_S: int

    # ══ v17.5 موثوقية أزرار التنبيهات (مواصفة المالك — إضافي فقط) ══
    # كل سلوك جديد خلف علم؛ بإطفاء الأعلام يعود النظام لسلوكه السابق حرفياً.
    # إصلاحات مدخلات الروابط (_chat_info usernames/event username + link_quality
    # + انتظار إثراء المرسل + زر «👤 عبر الرسالة» للمرسل بلا username).
    ALERT_LINK_FIXES_ENABLED: bool
    # إيصالات التسليم: إدراج صف alerts بحالة PLANNED قبل الإرسال + أعمدة
    # delivery_* + جدول alert_deliveries + الاحتفاظ ALERT_DELIVERY_RETENTION_DAYS.
    ALERT_RECEIPTS_ENABLED: bool
    # محرك التسليم الجديد: off = المسار القديم فقط | shadow = المخطط الجديد
    # يعمل بجانب القديم ويسجّل الفروق بلا إرسال | on = المحرك الجديد يرسل فعلاً.
    # v18.0.1: الافتراضي shadow → on (طلب المالك «فعيل كل الميزات») — المراقبة
    # الظلية رافقنا من v17.5 إلى v18 وجرى التحقق الحي (430/430). لإرجاع السلوك
    # القديم فوراً: ALERT_DELIVERY_V2=shadow أو off في env (env يتجاوز الافتراضي).
    ALERT_DELIVERY_V2: str
    # الإمهال عند فقدان عضوية البوت قبل التسليم المتدهور (ثوانٍ).
    ALERT_BOT_HOLD_SECONDS: int
    # زر «عرض الرسالة»: fallback = يظهر فقط حين لا يوجد رابط مجموعة (الحالي) |
    # always = ثلاثة أزرار في الصف عند توفر الروابط (يتطلب موافقة المالك على التخطيط).
    ALERT_VIEW_BUTTON_MODE: str
    # ══ v17.7 الحل اللحظي للهوية (طلب المالك) ══
    # قبل بناء زر «مراسلة»: مرسل بلا يوزرنيم يُحلّ حيًا عبر MTProto
    # (حساب المراقبة الذي رأى الرسالة + access_hash من sender_access)
    # ويُكتب في DB لحظةً — يوزرنيم نشط = رابط t.me يعمل عند أي ناقر
    # (ضمان الفتح)، وإلا يبقى tg://user عبر MTProto-first + callback.
    REALTIME_SENDER_RESOLVE_ENABLED: bool
    REALTIME_SENDER_RESOLVE_TIMEOUT_S: float
    ALERT_FACTS_WAIT_S: float
    ALERT_NAV_TIMEOUT_S: float
    # ══ v19.2.0 المسار السريع في الذاكرة (طلب المالك: تنبيه لحظي) ══
    # FAST_LANE_ENABLED: الالتقاط النصي يُعالج فوراً من الذاكرة بعمال مخصصين
    # والحفظ الدائم (in_flight) بالتوازي. false = المسار القديم حرفياً.
    FAST_LANE_ENABLED: bool
    FAST_LANE_WORKERS: int
    FAST_LANE_MAX: int
    FAST_LANE_MAX_BACKLOG: int
    # تحديث بطاقة الأعضاء فور تصنيف المشرف (قبل كتابات DB الإدارية)
    INSTANT_LABEL_SYNC: bool
    # ══ v19.4.0 محرك الالتقاط الموثوق (REQUEST_CAPTURE_ENGINE_AUDIT) ══
    # الأحداث المتأخرة (بعد انقطاع/إعادة تشغيل/تشبع) تمر موسومة بدل الإسقاط
    LATE_EVENTS_ENABLED: bool
    QUEUE_NEWEST_FIRST: bool
    PRE_ANALYZE_AT_CAPTURE: bool
    CHAT_INFO_TIMEOUT_S: float
    REALTIME_RESOLVE_PREFETCH: bool
    PIPELINE_ENRICH_DB_TIMEOUT_S: float
    QUEUE_RECOVERED_PRIORITY: int
    LATE_EVENT_MAX_AGE_SECONDS: int
    # تهدئة 10s لكل مرسل (false = يُعتمد على dedup المحتوى + بوابة التشابه)
    SENDER_COOLDOWN_ENABLED: bool
    # سقف الكتابات الخلفية المعلّقة (إثراء/تحليلات) — الفائض يُسقط ويُحصى
    BG_WRITE_MAX_PENDING: int
    # حزام MEDIUM (قرار review) → بطاقة مراجعة لقناة المشرفين بدل الحذف
    REVIEW_TO_SUPERVISORS: bool
    # التقاط الرسائل المعدّلة
    CAPTURE_EDITED_ENABLED: bool
    EDIT_MAX_AGE_SECONDS: int
    # حفظ حالة تحديثات تيليجرام (pts/qts) في DB كي يعمل catch_up بعد الإقلاع
    UPDATE_STATE_PERSIST: bool
    # استرجاع السجل عند الإقلاع (iter_messages min_id) للمحادثات النشطة
    BACKFILL_ON_BOOT: bool
    BACKFILL_MAX_CHATS: int
    BACKFILL_PER_CHAT: int
    BACKFILL_MAX_AGE_SECONDS: int
    BACKFILL_DELAY_S: float
    # مدة التجاهل التلقائي لمكافحة السبام بالأيام (0 = دائم، السلوك القديم)
    ANTISPAM_IGNORE_TTL_DAYS: int
    # حجم سجل القرارات في الذاكرة (لكل رفض سببه ومرحلته)
    DECISION_TRACE_SIZE: int
    # ══ v17.8 توحيد تصميم التنبيهات — اتجاه RTL (طلب المالك) ══
    # تثبيت الاتجاه الأساسي لكل سطر عربي بمحرف RLM غير المرئي (U+200F)
    # فيبدأ النص العربي من اليمين وتحاذى الفقاعة يميناً قدر إمكانات المنصة.
    # صفر تغيير في المحتوى الظاهر — المحرف في بداية السطر حصراً، والأسطر
    # الإنجليزية تبقى كما هي. false يعيد سلوك v17.7 حرفياً.
    ALERT_RTL_FORMAT: bool
    # تصدير روابط الدعوة للمصادر الخاصة (false حتى موافقة المالك — عمليات حية).
    ALERT_INVITE_EXPORT_ENABLED: bool
    # سقف انتظار إثراء المرسل قبل بناء زر «مراسلة» (ملّي ثانية) في مسار الإرسال.
    ALERT_SENDER_WAIT_MS: int
    # v18.8.0: سقف إثراء المرسل في الـpipeline (ثوانٍ) — كان بلا سقف فيضرب
    # سلالة العمال؛ 0 يعطل السقف (السلوك القديم حرفياً).
    PIPELINE_ENRICH_TIMEOUT_S: float
    # ذاكرة رفض tg://user?id: خصوصية 6 ساعات / عابرة 5 دقائق.
    ALERT_TG_USER_BLOCK_TTL_PRIVACY_S: int
    ALERT_TG_USER_BLOCK_TTL_TRANSIENT_S: int
    # فحص التكرار الاختياري بعد مهلة غامضة (يبحث آخر رسائل الهدف عن سطر فريد).
    ALERT_TIMEOUT_DUP_CHECK: bool
    # إصلاح المتدهور (editMessageReplyMarkup) وإعادة الإرسال من اللوحة.
    ALERT_REPAIR_ENABLED: bool
    # احتفاظ صفوف alert_deliveries وspec_json القديمة (أيام) — دون حذف صف التنبيه.
    ALERT_DELIVERY_RETENTION_DAYS: int
    # إضافي موثّق (worklog): موضوع إرسال التنبيهات في الهدف إن كان منتدى —
    # 0 = السلوك الحالي (General)؛ >1 يضيف message_thread_id لحِمْل Bot API.
    ALERT_TARGET_TOPIC_ID: int
    # كاناري العضوية الدوري (getChatMember للبوت كل 60 ث بلا رسائل اختبار).
    ALERT_MEMBERSHIP_CANARY: bool
    # معدل جولة عامل الـoutbox (ثوانٍ) وحد كل دفعة وعمر الأمان لصفوف PLANNED.
    ALERT_OUTBOX_POLL_SECONDS: int
    ALERT_OUTBOX_BATCH_LIMIT: int
    ALERT_OUTBOX_PLANNED_GRACE_S: int
    # سقف طول رابط زر مُتحقَّق (محافظ) — أي أطول يُستبعد من الترشيح.
    ALERT_BUTTON_URL_MAX_LEN: int

    # ══ v15.1.0 Lightweight Control Dashboard ══
    # لوحة التحكم الخفيفة على نفس خادم aiohttp (صفر deps، صفر خيوط جديدة).
    # v19.0.0: لا كلمة مرور افتراضية — DASHBOARD_PASSWORD من env حصراً
    # (بدونها تُعطَّل استعادة المالك وإنشاؤه من env). اسم المستخدم الافتراضي bashar. الجلسات HttpOnly
    # SameSite=Strict + CSRF + Rate Limit + قفل محاولات. الأسرار (Session
    # Strings / API Hash / Bot Token) لا تُعرض في الواجهة أبداً.
    DASHBOARD_ENABLED: bool
    DASHBOARD_USERNAME: str
    DASHBOARD_PASSWORD: str
    DASHBOARD_SESSION_TTL_MINUTES: int
    DASHBOARD_MAX_SESSIONS: int
    DASHBOARD_API_RATE_PER_MIN: int
    DASHBOARD_LOGIN_RATE_PER_MIN: int
    DASHBOARD_LOGIN_LOCKOUT_SECONDS: int
    DASHBOARD_STALENESS_MINUTES: int
    DASHBOARD_BRIDGE_TIMEOUT_S: float
    DASHBOARD_OVERVIEW_TTL_S: int

    # ── Alert Dedup ──
    DEDUP_ENABLED: bool
    DEDUP_WINDOW_SECONDS: int
    DEDUP_RECOVERY_STEAL_MIN_AGE_SECONDS: int

    # ── v10.0 Precision ──
    CLAUSE_RESCORE_ENABLED: bool

    # ── Similarity gate ──
    SIMILARITY_ENABLED: bool
    SIMILARITY_THRESHOLD: float
    SIMILARITY_WINDOW_SECONDS: int

    # ── Daily digest ──
    DIGEST_ENABLED: bool
    DIGEST_HOUR_UTC: int

    # ── Sender Intelligence / Resolver ──
    SENDER_INTEL_ENABLED: bool
    SENDER_ENTITY_CACHE_SIZE: int
    SENDER_ENTITY_CACHE_TTL: int
    SENDER_RESOLVE_MAX_RETRIES: int
    SENDER_RESOLVE_BACKOFF_BASE: float
    SENDER_RESOLVE_BACKOFF_MAX: float
    SENDER_FLOOD_MAX_SLEEP: int

    # ── v10.4 Sender Mention Intelligence ──
    SENDER_MENTION_FIX_ENABLED: bool
    MENTION_NEG_TTL_SECONDS: int
    MENTION_MAX_TIERS_PER_CANDIDATE: int

    # ── v10.5 Alert Navigation Resolver ──
    NAV_EXPORT_LINK_ENABLED: bool
    NAV_USER_DISCOVERY_ENABLED: bool
    TELEGRAM_CATCH_UP: bool
    QUEUE_EVENT_WAKE: bool
    ALERT_LATENCY_LOG_EVERY: int
    WARMUP_CHAT_CACHE: bool

    # ── Prefilter ──
    PREFILTER_ENABLED: bool
    PREFILTER_MIN_WORDS: int
    PREFILTER_MAX_EMOJIS: int

    # ── Monitoring ──
    PROMETHEUS_ENABLED: bool
    PROMETHEUS_PORT: int
    SENTRY_DSN: Optional[str]

    # ═══════════════════════════════════════════════════════════════════
    # ── Confidence Thresholds ──
    CONFIDENCE_ACCEPT_THRESHOLD: float
    CONFIDENCE_REVIEW_THRESHOLD: float

    # ── Feature Toggles ──
    NEGATION_ENABLED: bool
    FUZZY_MATCHING_ENABLED: bool
    DISTANCE_SCORING_ENABLED: bool
    AD_DETECTION_ENABLED: bool

    # ── Fuzzy Matching ──
    FUZZY_MAX_EDIT_DISTANCE: int
    FUZZY_MIN_TOKEN_LENGTH: int
    FUZZY_SIMILARITY_THRESHOLD: float
    # v14.5.1: the effective cutoff that filter_engine._fuzzy_intent_fallback
    # reads. Defaults to float(FUZZY_MATCH_THRESHOLD) so setting the legacy
    # integer flows here automatically. Explicit FUZZY_SCORE_CUTOFF wins.
    FUZZY_SCORE_CUTOFF: float

    # ── Negation ──
    NEGATION_CLAUSE_BOUNDARIES_ENABLED: bool

    # ── Distance Thresholds ──
    DISTANCE_CLOSE_THRESHOLD: int
    DISTANCE_MEDIUM_THRESHOLD: int
    DISTANCE_FAR_THRESHOLD: int
    DISTANCE_VERY_FAR_THRESHOLD: int

    # ── Length Modifiers ──
    LENGTH_MODIFIER_SHORT: float
    LENGTH_MODIFIER_MEDIUM: float
    LENGTH_MODIFIER_LONG: float
    LENGTH_MODIFIER_VERY_LONG: float

    # ── Scoring Weights ──
    SCORE_WEIGHT_INTENT: float
    SCORE_WEIGHT_ACADEMIC: float
    SCORE_WEIGHT_GRAMMAR: float
    SCORE_WEIGHT_DISTANCE: float
    SCORE_WEIGHT_URGENCY: float
    SCORE_WEIGHT_CONTEXT: float

    # ── Ad Detection ──
    AD_WEAK_PROVIDER_THRESHOLD: int
    AD_EMOJI_THRESHOLD: int

    # ── Cache ──
    TEXT_CACHE_SIZE: int
    TEXT_CACHE_TTL: int

    # ═══════════════════════════════════════════════════════════════════
    # ── v14.5.1 Execution / Regex Guard (filter_engine + security) ──
    # REGEX_TIMEOUT_S: watchdog timeout per regex call inside SafeRegexExecutor.
    # REGEX_GUARD_WORKERS: dedicated thread pool size for the regex guard.
    # FILTER_EXECUTOR_WORKERS: dedicated CPU-bound filter pipeline executor.
    REGEX_TIMEOUT_S: float
    REGEX_GUARD_WORKERS: int
    FILTER_EXECUTOR_WORKERS: int

    # ── v14.5.1 Metrics (BoundedMetrics used by filter_engine) ──
    METRICS_WINDOW: int
    METRICS_Z_THRESHOLD: float
    METRICS_ENABLED: bool

    # ── v14.5.1 Adaptive weights + Help anchor ──
    # ADAPTIVE_ALPHA: learning rate for AdaptiveWeights (feedback-driven).
    # HELP_ANCHOR_INTENT_WEIGHT: intent weight assigned when a bare help
    # verb ("ساعدوني") anchors the intent with no explicit request verb.
    ADAPTIVE_ALPHA: float
    HELP_ANCHOR_INTENT_WEIGHT: float

    # ═══════════════════════════════════════════════════════════════════
    # ── v14.6.0 Activity Maintenance System (unified_alerts/activity.py) ──
    # رسالة النشاط الدورية + حارس الخدمة — كلها قابلة للضبط من البيئة.
    # ACTIVITY_CHANNEL_ID: قناة مخصصة للنشاط/الصحة (افتراضي 0 = غير محددة).
    # إن غابت وACTIVITY_MESSAGE_FALLBACK_MAIN=true فرسالة النشاط تذهب إلى
    # قناة الطلبات نفسها بعلامة داخلية (monitors.is_activity_message) تُستثنيها
    # من كل الفلاتر والإحصائيات قبل أي عدّ.
    ACTIVITY_MESSAGE_ENABLED: bool
    ACTIVITY_MESSAGE_INTERVAL_SECONDS: int
    ACTIVITY_MESSAGE_TEXT: str
    ACTIVITY_CHANNEL_ID: int
    ACTIVITY_MESSAGE_FALLBACK_MAIN: bool
    ACTIVITY_MESSAGE_SILENT: bool
    ACTIVITY_CHECK_INTERVAL_SECONDS: int
    ACTIVITY_WATCHDOG_INTERVAL_SECONDS: int
    ACTIVITY_ADMIN_ALERTS_ENABLED: bool
    ACTIVITY_IDLE_ALERT_MINUTES: int
    ACTIVITY_ADMIN_ALERT_COOLDOWN_SECONDS: int
    # v18.0.0: فاصل التذكير أثناء بقاء حالة الذاكرة العالية (بعد تنبيه
    # الدخول) — يمنع تكرار التنبيه كل 10 دقائق ويستبدله بتذكير ساعي
    # ما دامت الحالة مستمرة بلا تغيّرseverity.
    ACTIVITY_MEMORY_ALERT_REMINDER_SECONDS: int

    # ═══════════════════════════════════════════════════════════════
    # ── v17.8 محوّل تنبيهات بوتات الطلبات الثلاثة (S-bot / Engazz / طلبات) ──
    # طلب المالك: «اريده ايضا يحول تنبيهات هذه البوتات الثلاثه قناة
    # التنبيهات فور وصولها». أي رسالة تصل من أحد هذه البوتات إلى أي
    # حساب مراقَب تُنقل فوراً إلى قناة التنبيهات — خارج طابور الفلترة
    # كلياً (بلا كلمات مفتاحية ولا انتظار صف).
    # BOTS_RELAY_BOTS: قائمة مفصولة بفواصل، كل عنصر يدعم:
    #   id:123456   → مطابقة بالمعرّف الرقمي مباشرة
    #   @username   → مطابقة بيوزر البوت (بلا حساسية حالة)
    #   اسم عرض     → مطابقة بـ first_name/title (تطبيع عربي بلا حساسية حالة)
    # BOTS_RELAY_CHANNEL_ID: وجهة التحويل (0 = قناة التنبيهات الافتراضية
    #   TARGET_GROUP_ID). BOTS_RELAY_SKIP_PIPELINE=true يمنع التكرار:
    #   الرسالة المحوَّلة لا تدخل طابور الفلترة أصلاً. BOTS_RELAY_DEDUP_TTL
    #   يكتم تكرار نفس نص البوت عبر الحسابات المتعددة داخل المهلة.
    BOTS_RELAY_ENABLED: bool
    BOTS_RELAY_BOTS: str
    BOTS_RELAY_CHANNEL_ID: int
    BOTS_RELAY_DEDUP_TTL_SECONDS: int
    BOTS_RELAY_SKIP_PIPELINE: bool
    BOTS_RELAY_SILENT: bool

# =============================================================================
# Config Builder v14.5.1
# =============================================================================
class Config:
    _instance: Optional[_ConfigData] = None

    @classmethod
    def build(cls) -> _ConfigData:
        if cls._instance is not None:
            return cls._instance

        setup_logging(
            log_file=SecretManager.get("LOG_FILE", "bot.log", required=False),
            level=SecretManager.get("LOG_LEVEL", "INFO", required=False),
        )

        tg_raw = SecretManager.get("TARGET_GROUP_ID", None, required=False)
        admin_raw = SecretManager.get("ADMIN_CHAT_ID", None, required=False)
        if tg_raw is None or admin_raw is None:
            logger.critical(
                "TARGET_GROUP_ID/ADMIN_CHAT_ID missing at boot — running in "
                "idle mode (no monitoring/alerts, health server only). If this "
                "is a normal deploy, verify the Render environment variables."
            )
            tg = int(tg_raw) if tg_raw is not None else 0
            admin = int(admin_raw) if admin_raw is not None else 0
        else:
            tg = int(tg_raw)
            admin = int(admin_raw)
            if tg == 0 or admin == 0:
                raise ValueError("TARGET_GROUP_ID and ADMIN_CHAT_ID must be non-zero")

        # ══ v18.2.0 (المرحلة أ — التوزيع المزدوج، مواصفة المالك §4) ══
        # وجهة بطاقات الطلبات الإدارية: ADMIN_ALERT_CHAT_ID تغلب إن وُجدت،
        # وإلا تُشتق من ADMIN_CHAT_ID (قاعدة التوافق §4 حرفياً). أي قيمة
        # غير رقمية تُتجاهل بتحذير ولا تُسقط التحميل (فشل-آمن).
        _admin_alert_raw = str(
            SecretManager.get("ADMIN_ALERT_CHAT_ID", None, required=False) or ""
        ).strip()
        try:
            admin_alert = int(_admin_alert_raw) if _admin_alert_raw else 0
        except Exception:
            logger.warning(
                f"ADMIN_ALERT_CHAT_ID non-numeric ({_admin_alert_raw[:8]}…) — "
                "ignored, deriving admin destination from ADMIN_CHAT_ID"
            )
            admin_alert = 0
        admin_alert_dest = admin_alert if admin_alert else admin
        # v18.4.1: الافتراضي True كما هو منذ v18.2.0 — قاطع طوارئ من البيئة
        # فقط (DUAL_ALERTS_ENABLED=false). قلب الافتراضي إلى false كان سيعطّل
        # بطاقة المشرفين بصمت عند أي نشر جديد لو كان الإنتاج يعتمد الافتراضي
        # (تسليم 3/3 موثق حياً) — التوافق الخلفي أولاً بلا مفاجآت نشر.
        dual_alerts_enabled = SecretManager.get_bool("DUAL_ALERTS_ENABLED", True)
        # v18.4.0: قائمة المشرفين المصرح لهم — ADMIN_USER_IDS (مفصولة بفواصل)
        # + المالك 8131176720 مضاف دائماً (مواصفة حرفية). قيم غير رقمية
        # تُتجاهل بتحذير، والمكرر يُزال مع حفظ الترتيب.
        _admin_ids: list = []
        _admin_ids_raw = str(
            SecretManager.get("ADMIN_USER_IDS", None, required=False) or ""
        ).strip()
        if _admin_ids_raw:
            for _chunk in _admin_ids_raw.replace(";", ",").split(","):
                _c = _chunk.strip().lstrip("@")
                if not _c:
                    continue
                try:
                    _v = int(_c)
                except Exception:
                    logger.warning(
                        f"ADMIN_USER_IDS non-numeric entry ignored: {_c[:8]}…"
                    )
                    continue
                if _v > 0 and _v not in _admin_ids:
                    _admin_ids.append(_v)
        _OWNER_ADMIN_ID = OWNER_USER_ID  # v19.1.0 (R14): مصدر واحد
        if _OWNER_ADMIN_ID not in _admin_ids:
            _admin_ids.append(_OWNER_ADMIN_ID)
        admin_user_ids = tuple(_admin_ids)
        # v18.4.1 (قرار المالك الحي): وجهة بطاقة المشرفين = قناة
        # «الإدارة والمشرفين» — الافتراضي -1005786934817 (المعرّف الذي
        # وثّقه المالك بإعادة توجيه رسالة من القناة نفسها). القيمة غير
        # الرقمية تُتجاهل بتحذير ⇒ 0 (الوضع القديم: خاص كل مشرف)، والقيمة
        # الصفرية الصريحة تعطّل وضع القناة عمداً (توافق خلفي موثق).
        _SV_CHANNEL_DEFAULT = -1005786934817
        _sv_ch_raw = str(
            SecretManager.get("SUPERVISORS_CHANNEL_ID", None, required=False)
            or ""
        ).strip()
        if not _sv_ch_raw:
            supervisors_channel_id = _SV_CHANNEL_DEFAULT
        else:
            try:
                supervisors_channel_id = int(_sv_ch_raw.lstrip("@"))
            except Exception:
                logger.warning(
                    f"SUPERVISORS_CHANNEL_ID non-numeric "
                    f"({_sv_ch_raw[:8]}…) — وضع القناة معطل، "
                    "الوجهة القديمة (خاص كل مشرف) مستخدمة"
                )
                supervisors_channel_id = 0
        # v18.4.0: عرض التصنيفات على بطاقة الأعضاء — full/soft/off.
        _mld_raw = str(
            SecretManager.get("MEMBERS_LABEL_DISPLAY", "full", required=False)
            or "full"
        ).strip().lower()
        if _mld_raw not in ("full", "soft", "off"):
            logger.warning(
                f"MEMBERS_LABEL_DISPLAY={_mld_raw!r} غير صالح — full مستخدمة"
            )
            _mld_raw = "full"
        members_label_display = _mld_raw
        admin_card_enabled = SecretManager.get_bool("ADMIN_CARD_ENABLED", True)
        admin_send_max_retries = max(1, SecretManager.get_int(
            "ADMIN_SEND_MAX_RETRIES", 5, required=False) or 5)
        # منع الإرسال المزدوج (مواصفة §4): الوجهتان نفس المحادثة ⇒ تعطيل قسري
        # للوجهة الإدارية بخطأ واضح — لا تُرسل البطاقتان للمكان نفسه أبداً.
        if (dual_alerts_enabled and admin_card_enabled
                and admin_alert_dest and admin_alert_dest == tg):
            logger.error(
                "DUAL ALERTS REFUSED: members destination == admin destination "
                f"({admin_alert_dest}) — admin card disabled to prevent double-send"
            )
            admin_card_enabled = False

        # ══ v18.3.0 (المرحلة ب — بطاقة المشرفين) ══
        admin_tasks_enabled = SecretManager.get_bool("ADMIN_TASKS_ENABLED", True)

        # v15.4.0 (طلب المالك — «معالجة الرسائل بنفس الوقت»): 3 → 8 عمال
        # متوازيين للمعالجة — الطابور الداخلي asyncio.Queue، كل عالٍ يعالج
        # حدثاً مستقلاً (_pipeline_sem سقف 20 لكل مراقب يبقى الحاجز الفعلي).
        workers = SecretManager.get_int("PROCESSING_WORKERS", 8, required=False)
        if workers < 1:
            raise ValueError("PROCESSING_WORKERS must be >= 1")
        # v15.4.0: منتجات متوازية لسحب الطابور الدائم — سحب واحد تسلسلي
        # كان عنق زجاجة انفجار 60 رسالة/دقيقة (60 دورة DB متتالية).
        producer_workers = SecretManager.get_int("PRODUCER_WORKERS", 4, required=False)
        if producer_workers < 1:
            producer_workers = 1

        spam = SecretManager.get_float("SPAM_SCORE_THRESHOLD", 0.7, required=False)
        if not 0 < spam <= 1:
            raise ValueError("SPAM_SCORE_THRESHOLD must be in (0, 1]")

        # v14.5.1: fetch legacy fuzzy int ONCE so FUZZY_SCORE_CUTOFF can
        # default from it without two independent reads that could diverge.
        legacy_fuzzy = SecretManager.get_int("FUZZY_MATCH_THRESHOLD", 85, required=False)

        download_path = Path(SecretManager.get("DOWNLOAD_PATH", "downloads", required=False))
        sessions_dir = Path(SecretManager.get("SESSIONS_DIR", "sessions", required=False))
        if not download_path.is_absolute():
            download_path = PROJECT_DIR / download_path
        if not sessions_dir.is_absolute():
            sessions_dir = PROJECT_DIR / sessions_dir
        download_path.mkdir(parents=True, exist_ok=True)
        sessions_dir.mkdir(parents=True, exist_ok=True)

        db_type = SecretManager.get("DB_TYPE", "sqlite", required=False).lower()
        if db_type not in ("sqlite", "postgresql"):
            logger.warning(f"Unknown DB_TYPE '{db_type}', falling back to sqlite")
            db_type = "sqlite"

        db_host = None
        db_port = 5432
        db_name = None
        db_user = None
        db_password = None
        db_ssl: Optional[str] = None  # v14.5.1

        database_url = (os.getenv("DATABASE_URL") or "").strip()
        if database_url:
            try:
                parsed = parse_database_url(database_url)
                if db_type != "postgresql":
                    logger.warning(
                        f"DATABASE_URL is set but DB_TYPE={db_type!r} — "
                        "switching DB_TYPE to 'postgresql' (DATABASE_URL takes precedence)"
                    )
                    db_type = "postgresql"
                db_host = parsed["host"]
                db_port = parsed["port"]
                db_name = parsed["database"]
                db_user = parsed["user"]
                db_password = parsed["password"]
                db_ssl = parsed.get("ssl")  # v14.5.1
                _sslmode = parsed.get("sslmode_raw") or "unset"
                logger.info(f"Database config loaded from DATABASE_URL (sslmode={_sslmode})")
            except Exception as e:
                logger.error(
                    f"Failed to parse DATABASE_URL: {e} — keeping DB_TYPE={db_type!r} "
                    "and falling back to individual DB_* vars if set"
                )
                db_host = SecretManager.get("DB_HOST", None, required=False)
                db_port = SecretManager.get_int("DB_PORT", 5432, required=False)
                db_name = SecretManager.get("DB_NAME", None, required=False)
                db_user = SecretManager.get("DB_USER", None, required=False)
                db_password = SecretManager.get("DB_PASSWORD", None, required=False)
        else:
            db_host = SecretManager.get("DB_HOST", None, required=False)
            db_port = SecretManager.get_int("DB_PORT", 5432, required=False)
            db_name = SecretManager.get("DB_NAME", None, required=False)
            db_user = SecretManager.get("DB_USER", None, required=False)
            db_password = SecretManager.get("DB_PASSWORD", None, required=False)

        # v14.6.0: قناة النشاط المخصصة (اختيارية) — قبول الصيغ الرقمية بما فيها
        # -100... ; أي قيمة غير رقمية تعامل كغير محددة (فشل-آمن بلا انهيار إقلاع).
        act_channel_raw = str(
            SecretManager.get("ACTIVITY_CHANNEL_ID", None, required=False) or ""
        ).strip()
        try:
            act_channel = int(act_channel_raw) if act_channel_raw else 0
        except Exception:
            act_channel = 0

        # v17.8: قناة محوّل بوتات الطلبات (اختيارية) — نفس نمط قناة النشاط:
        # أي قيمة غير رقمية تُعامل كغير محددة (فشل-آمن بلا انهيار إقلاع)،
        # و0 = التحويل إلى قناة التنبيهات الافتراضية TARGET_GROUP_ID.
        bots_relay_channel_raw = str(
            SecretManager.get("BOTS_RELAY_CHANNEL_ID", None, required=False) or ""
        ).strip()
        try:
            bots_relay_channel = int(bots_relay_channel_raw) if bots_relay_channel_raw else 0
        except Exception:
            bots_relay_channel = 0

        log_file_raw = SecretManager.get("LOG_FILE", "bot.log", required=False)
        db_file_raw = SecretManager.get("DB_FILE", "telegram_bot.db", required=False)
        log_file_path = str(PROJECT_DIR / log_file_raw) if not os.path.isabs(log_file_raw) else log_file_raw
        db_file_path = str(PROJECT_DIR / db_file_raw) if not os.path.isabs(db_file_raw) else db_file_raw

        cfg = _ConfigData(
            # ========== الأساسيات ==========
            TARGET_GROUP_ID=tg,
            ADMIN_CHAT_ID=admin,
            ADMIN_ALERT_CHAT_ID=admin_alert_dest,
            DUAL_ALERTS_ENABLED=dual_alerts_enabled,
            ADMIN_CARD_ENABLED=admin_card_enabled,
            ADMIN_SEND_MAX_RETRIES=admin_send_max_retries,
            ADMIN_TASKS_ENABLED=admin_tasks_enabled,
            ADMIN_USER_IDS=admin_user_ids,
            SUPERVISORS_CHANNEL_ID=supervisors_channel_id,
            MEMBERS_LABEL_DISPLAY=members_label_display,
            LOG_FILE=log_file_path,
            DB_TYPE=db_type,
            DB_FILE=db_file_path,
            DB_HOST=db_host,
            DB_PORT=db_port,
            DB_NAME=db_name,
            DB_USER=db_user,
            DB_PASSWORD=db_password,
            DATABASE_SSL=db_ssl,  # v14.5.1
            DB_POOL_MIN=SecretManager.get_int("DB_POOL_MIN", 2, required=False),
            DB_POOL_MAX=SecretManager.get_int("DB_POOL_MAX", 10, required=False),
            DOWNLOAD_PATH=download_path,
            SESSIONS_DIR=sessions_dir,
            SECURE_SESSIONS=SecretManager.get_bool("SECURE_SESSIONS", False),
            # ========== الرسائل ==========
            # v11.5 (مواصفة المستخدم 2026-10 — فلترة الطول): القاعدة المركزية
            # "6 <= len(text) <= 65" على النص الأصلي. NOTE: filter_engine.py's
            # analyzer-local FILTER_MIN_MESSAGE_CHARS (3) is intentionally
            # looser and only applies on the branch where FilterPolicy
            # import fails; the canonical gate is FilterPolicy.check() which
            # reads MIN_MESSAGE_LENGTH from here.
            MAX_MESSAGE_LENGTH=SecretManager.get_int("MAX_MESSAGE_LENGTH", 65, required=False),
            MIN_MESSAGE_LENGTH=SecretManager.get_int("MIN_MESSAGE_LENGTH", 6, required=False),
            MAX_WORDS_COUNT=SecretManager.get_int("MAX_WORDS_COUNT", 20, required=False),
            # ========== الكاش والطابور ==========
            # v14.5.1 (T3.5): 10000 → 5000 — Render Free/Starter 512MB:
            # 5K يكفي لنافذة التكرار ويوفر عشرات الـMB تحت الضغط
            # (memory_guard يمسح الكاش نفسه في Soft Reset عند 85%).
            MAX_CACHE_SIZE=SecretManager.get_int("MAX_CACHE_SIZE", 5000, required=False),
            MESSAGE_QUEUE_SIZE=SecretManager.get_int("MESSAGE_QUEUE_SIZE", 1000, required=False),
            PROCESSING_WORKERS=workers,
            PRODUCER_WORKERS=producer_workers,
            CACHE_TTL=SecretManager.get_int("CACHE_TTL", 300, required=False),
            MAX_RECENT_HASHES=SecretManager.get_int("MAX_RECENT_HASHES", 500, required=False),
            # ========== قاعدة البيانات ==========
            DB_BATCH_SIZE=SecretManager.get_int("DB_BATCH_SIZE", 50, required=False),
            DB_BATCH_INTERVAL=SecretManager.get_int("DB_BATCH_INTERVAL", 5, required=False),
            SQLITE_CACHE_SIZE=SecretManager.get_int("SQLITE_CACHE_SIZE", -8000, required=False),
            DB_POOL_SIZE=SecretManager.get_int("DB_POOL_SIZE", 2, required=False),
            # ========== الفلترة القديمة (للتوافق) ==========
            FUZZY_MATCH_THRESHOLD=legacy_fuzzy,
            SPAM_SCORE_THRESHOLD=spam,
            # v15.4.0 (طلب المالك): كل التنبيهات الصالحة تُرسل — تنبيهات نفس
            # المرسل المتتالية (محتوى مختلف) لا تُكتم بعد 30 ثانية.
            ALERT_COOLDOWN=SecretManager.get_int("ALERT_COOLDOWN", 10, required=False),
            # v15.4.0 (طلب المالك — «لا معالجة للرسائل التي مر عليها دقيقة»):
            # 1800 → 60 ثانية — الأقدم من ذلك يُسقط عند بوابتي pipeline/send.
            MAX_EVENT_AGE_SECONDS=SecretManager.get_int("MAX_EVENT_AGE_SECONDS", 60, required=False),
            ALERT_CARD_MAX_CHARS=SecretManager.get_int("ALERT_CARD_MAX_CHARS", 4000, required=False),
            # v15.4.1: 7200 → 600 — صفوف الطابور الأقدم من سقف انتظار الطابور
            # محكوم عليها بالبوابة أصلاً (ختم الطازج يُهجر عند 600s، والقديم
            # بلا ختم يُسقط عند العمر الأصلي) — تطهيرها = صفر فقدان، يفرغ
            # التراكم فوراً بدل إهدار العمال عليه ساعات.
            QUEUE_STALE_PURGE_SECONDS=SecretManager.get_int("QUEUE_STALE_PURGE_SECONDS", 600, required=False),
            QUEUE_INFLIGHT_MAX_AGE_SECONDS=SecretManager.get_int("QUEUE_INFLIGHT_MAX_AGE_SECONDS", 600, required=False),
            QUEUE_INFLIGHT_MAX_ATTEMPTS=SecretManager.get_int("QUEUE_INFLIGHT_MAX_ATTEMPTS", 3, required=False),
            QUEUE_RECOVER_INTERVAL_SECONDS=SecretManager.get_int("QUEUE_RECOVER_INTERVAL_SECONDS", 120, required=False),
            LANGUAGE_FILTER=SecretManager.get_bool("LANGUAGE_FILTER", True),
            # v14.5.1: default changed 0.7 → 0.12 to match the effective
            # threshold filter_engine hard-coded before this pass. Now that
            # _is_arabic actually reads this field, keeping the old default
            # would silently REJECT every mixed Arabic/Latin message.
            MIN_ARABIC_CONFIDENCE=SecretManager.get_float("MIN_ARABIC_CONFIDENCE", 0.12, required=False),
            BLOOM_FILTER_SIZE=SecretManager.get_int("BLOOM_FILTER_SIZE", 50000, required=False),
            BLOOM_FILTER_FP=SecretManager.get_float("BLOOM_FILTER_FP", 0.001, required=False),
            # ========== التسجيل القديم ==========
            SCORE_DIRECT_MATCH=SecretManager.get_int("SCORE_DIRECT_MATCH", 60, required=False),
            SCORE_CONTEXT_MAX=SecretManager.get_int("SCORE_CONTEXT_MAX", 20, required=False),
            SCORE_INDIRECT=SecretManager.get_int("SCORE_INDIRECT", 25, required=False),
            SCORE_URGENCY=SecretManager.get_int("SCORE_URGENCY", 15, required=False),
            SCORE_MIN_VALID=SecretManager.get_int("SCORE_MIN_VALID", 50, required=False),
            # ========== التحمل ==========
            MAX_RETRIES=SecretManager.get_int("MAX_RETRIES", 3, required=False),
            RETRY_DELAY=SecretManager.get_int("RETRY_DELAY", 5, required=False),
            RETRY_BACKOFF=SecretManager.get_float("RETRY_BACKOFF", 2.0, required=False),
            FLOOD_WAIT_MULTIPLIER=SecretManager.get_float("FLOOD_WAIT_MULTIPLIER", 1.5, required=False),
            MAX_RECONNECT_BACKOFF=SecretManager.get_int("MAX_RECONNECT_BACKOFF", 300, required=False),
            RECONNECT_CHECK_INTERVAL=SecretManager.get_int("RECONNECT_CHECK_INTERVAL", 15, required=False),
            MAX_WORKER_RESTARTS=SecretManager.get_int("MAX_WORKER_RESTARTS", 10, required=False),
            # ========== تحديد المعدل ==========
            # v15.4.0 (طلب المالك — «لو 60 رسالة وكلها تنبيهات مطلوبة تُعالج
            # وتُرسل»): 12/دقيقة → 60/دقيقة و120/ساعة → 3600/ساعة + دفعة
            # ابتدائية 20 توكن لانفجار الرسائل المتزامن.
            MAX_ALERTS_PER_MINUTE=SecretManager.get_int("MAX_ALERTS_PER_MINUTE", 60, required=False),
            MAX_ALERTS_PER_HOUR=SecretManager.get_int("MAX_ALERTS_PER_HOUR", 3600, required=False),
            ALERT_BURST_SIZE=SecretManager.get_int("ALERT_BURST_SIZE", 20, required=False),
            # ══ v15.5.0 Fresh-First Stability ══
            QUEUE_FRESH_PRIORITY=SecretManager.get_int("QUEUE_FRESH_PRIORITY", 8, required=False),
            QUEUE_ADMISSION_MAX=SecretManager.get_int("QUEUE_ADMISSION_MAX", 400, required=False),
            EARLY_FAST_REJECT_ENABLED=SecretManager.get_bool("EARLY_FAST_REJECT_ENABLED", True),
            RELOGIN_REMINDER_ENABLED=SecretManager.get_bool("RELOGIN_REMINDER_ENABLED", True),
            RELOGIN_REMINDER_HOURS=SecretManager.get_int("RELOGIN_REMINDER_HOURS", 24, required=False),
            FUZZY_DEGRADE_QUEUE_DEPTH=SecretManager.get_int("FUZZY_DEGRADE_QUEUE_DEPTH", 200, required=False),
            FUZZY_RECOVER_QUEUE_DEPTH=SecretManager.get_int("FUZZY_RECOVER_QUEUE_DEPTH", 100, required=False),
            PRODUCER_POP_BATCH=SecretManager.get_int("PRODUCER_POP_BATCH", 16, required=False),
            # v15.4.1: سقف انتظار الطابور — ما وصل طازجاً (عمره عند الالتقاط
            # <= MAX_EVENT_AGE_SECONDS) لا يُرمى لأنه انتظر في طابورنا؛
            # يُهجر فقط إن تجاوز انتظاره هذا السقف (افتراضي 600s).
            MAX_QUEUE_WAIT_SECONDS=SecretManager.get_int("MAX_QUEUE_WAIT_SECONDS", 600, required=False),
            # ══ v15.6.0: البوابة السرعة + السقف التكيفي ══
            FAST_GATE_ENABLED=SecretManager.get_bool("FAST_GATE_ENABLED", True),
            FAST_GATE_RESCUE_FUZZY=SecretManager.get_bool("FAST_GATE_RESCUE_FUZZY", True),
            ADAPTIVE_QUEUE_WAIT_ENABLED=SecretManager.get_bool("ADAPTIVE_QUEUE_WAIT_ENABLED", True),
            ADAPTIVE_QUEUE_WAIT_MULTIPLIER=SecretManager.get_int("ADAPTIVE_QUEUE_WAIT_MULTIPLIER", 3, required=False),
            ADAPTIVE_QUEUE_WAIT_MAX_SECONDS=SecretManager.get_int("ADAPTIVE_QUEUE_WAIT_MAX_SECONDS", 1800, required=False),
            # ========== الفترات ==========
            STATS_INTERVAL=SecretManager.get_int("STATS_INTERVAL", 3600, required=False),
            CLEANUP_INTERVAL=SecretManager.get_int("CLEANUP_INTERVAL", 86400, required=False),
            HEALTH_CHECK_INTERVAL=SecretManager.get_int("HEALTH_CHECK_INTERVAL", 60, required=False),
            HEALTH_MIN_MONITORS_RATIO=SecretManager.get_float("HEALTH_MIN_MONITORS_RATIO", 0.5, required=False),
            SESSION_BACKUP_INTERVAL=SecretManager.get_int("SESSION_BACKUP_INTERVAL", 3600, required=False),
            RETENTION_MESSAGES_DAYS=SecretManager.get_int("RETENTION_MESSAGES_DAYS", 7, required=False),
            RETENTION_AUDIT_DAYS=SecretManager.get_int("RETENTION_AUDIT_DAYS", 90, required=False),
            RETENTION_NOTIFICATIONS_DAYS=SecretManager.get_int("RETENTION_NOTIFICATIONS_DAYS", 30, required=False),
            # ========== Alert send behaviour ==========
            ATTACH_GROUP_PHOTO=SecretManager.get_bool("ATTACH_GROUP_PHOTO", False),
            # ========== Admin Bot ==========
            ADMIN_BOT_ENABLED=SecretManager.get_bool("ADMIN_BOT_ENABLED", False),
            ADMIN_BOT_TOKEN=SecretManager.get("ADMIN_BOT_TOKEN", None, required=False),
            # ========== التنبيهات ==========
            ALERT_WITH_BUTTONS=SecretManager.get_bool("ALERT_WITH_BUTTONS", True),
            ALERT_BUTTONS_ENABLED=SecretManager.get_bool("ALERT_BUTTONS_ENABLED", False),
            # v14.9.3: إعادة تحويل الرسالة الأصلية للقناة أُلغيت نهائياً
            # (طلب المالك 21-11: «دون تكرار او اعاده تحويل او اعاده توجيه»)
            # — كل تنبيه رسالة واحدة بالصيغة المرجعية. القيمة الافتراضية
            # False والمسار محذوف من monitors أصلاً.
            ALERT_FORWARD_FALLBACK=SecretManager.get_bool("ALERT_FORWARD_FALLBACK", False),
            TARGET_MEMBERSHIP_CHECK=SecretManager.get_bool("TARGET_MEMBERSHIP_CHECK", True),
            # ══ v10.8 Alert Bot ══
            ALERT_BOT_TOKEN=SecretManager.get("ALERT_BOT_TOKEN", None, required=False),
            ALERT_BOT_ENABLED=SecretManager.get_bool("ALERT_BOT_ENABLED", True),
            ALERT_BOT_TIMEOUT=SecretManager.get_float("ALERT_BOT_TIMEOUT", 12.0, required=False),
            ALERT_BOT_MAX_RETRIES=SecretManager.get_int("ALERT_BOT_MAX_RETRIES", 3, required=False),
            ALERT_SHOW_SCORE=SecretManager.get_bool("ALERT_SHOW_SCORE", True),
            ALERT_MAX_TEXT_LEN=SecretManager.get_int("ALERT_MAX_TEXT_LEN", 350, required=False),
            ALERT_WITH_COPY_BUTTON=SecretManager.get_bool("ALERT_WITH_COPY_BUTTON", True),
            ALERT_WITH_CONTACT_BUTTON=SecretManager.get_bool("ALERT_WITH_CONTACT_BUTTON", True),
            # v14.9.3: الرد التعويضي «👤» المنفصل أُلغي — الاسم داخل البطاقة
            # نفسها بالصيغة المرجعية، ورسالة ردّ إضافية = تكرار رفضه المالك.
            REPLY_FIX_ENABLED=SecretManager.get_bool("REPLY_FIX_ENABLED", False),
            REPLY_FIX_HOURLY_PER_USER=SecretManager.get_int("REPLY_FIX_HOURLY_PER_USER", 1, required=False),
            REPLY_FIX_DAILY_CAP=SecretManager.get_int("REPLY_FIX_DAILY_CAP", 100, required=False),
            REPLY_FIX_JITTER_MIN=SecretManager.get_float("REPLY_FIX_JITTER_MIN", 2.0, required=False),
            REPLY_FIX_JITTER_MAX=SecretManager.get_float("REPLY_FIX_JITTER_MAX", 5.0, required=False),
            # ========== مكافحة السبام ==========
            ANTISPAM_ENABLED=SecretManager.get_bool("ANTISPAM_ENABLED", True),
            RULE_ENGINE_ENABLED=SecretManager.get_bool("RULE_ENGINE_ENABLED", True),
            ALLOWLIST_ENABLED=SecretManager.get_bool("ALLOWLIST_ENABLED", True),
            ANTISPAM_WATCH_DURATION_SECONDS=SecretManager.get_int("ANTISPAM_WATCH_DURATION_SECONDS", 600, required=False),
            ANTISPAM_BURST_MESSAGES=SecretManager.get_int("ANTISPAM_BURST_MESSAGES", 2, required=False),
            ANTISPAM_BURST_WINDOW_SECONDS=SecretManager.get_int("ANTISPAM_BURST_WINDOW_SECONDS", 60, required=False),
            ANTISPAM_SIMILARITY_THRESHOLD=SecretManager.get_float("ANTISPAM_SIMILARITY_THRESHOLD", 0.80, required=False),
            ANTISPAM_SIMILARITY_WINDOW_SECONDS=SecretManager.get_int("ANTISPAM_SIMILARITY_WINDOW_SECONDS", 300, required=False),
            ANTISPAM_CATEGORY_WINDOW_SECONDS=SecretManager.get_int("ANTISPAM_CATEGORY_WINDOW_SECONDS", 300, required=False),
            ANTISPAM_DIRECT_SPAM_GROUPS=SecretManager.get_int("ANTISPAM_DIRECT_SPAM_GROUPS", 4, required=False),
            ANTISPAM_DIRECT_SPAM_WINDOW_SECONDS=SecretManager.get_int("ANTISPAM_DIRECT_SPAM_WINDOW_SECONDS", 300, required=False),
            ANTISPAM_CONFIRM_WINDOW_SECONDS=SecretManager.get_int("ANTISPAM_CONFIRM_WINDOW_SECONDS", 300, required=False),
            ANTISPAM_CONFIRM_MESSAGES=SecretManager.get_int("ANTISPAM_CONFIRM_MESSAGES", 5, required=False),
            ANTISPAM_CONFIRM_GROUPS=SecretManager.get_int("ANTISPAM_CONFIRM_GROUPS", 3, required=False),
            ANTISPAM_CONFIRM_ACTIVITY_WINDOW_SECONDS=SecretManager.get_int("ANTISPAM_CONFIRM_ACTIVITY_WINDOW_SECONDS", 600, required=False),
            ANTISPAM_CONFIRM_SPAM_INDICATOR_REQUIRED=SecretManager.get_bool("ANTISPAM_CONFIRM_SPAM_INDICATOR_REQUIRED", False),
            ANTISPAM_MEMORY_PER_USER=SecretManager.get_int("ANTISPAM_MEMORY_PER_USER", 50, required=False),
            ANTISPAM_MAX_TRACKED_USERS=SecretManager.get_int("ANTISPAM_MAX_TRACKED_USERS", 5000, required=False),
            # ========== الذاكرة ==========
            ENTITY_CACHE_MAX_SIZE=SecretManager.get_int("ENTITY_CACHE_MAX_SIZE", 1500, required=False),
            PROCESSED_HASHES_MAX_SIZE=SecretManager.get_int("PROCESSED_HASHES_MAX_SIZE", 8000, required=False),
            GC_INTERVAL=SecretManager.get_int("GC_INTERVAL", 60, required=False),
            # v18.0.0: 0 = تلقائي — العتبة تُشتق من memory_guard (limit×0.70)
            # بدل قيمة 256 الثابتة التي كانت تحت الاستهلاك الأساسي (~284MB)
            # فتطلق تنبيهاً كل 10 دقائق بلا سبب فعلي. env صريح يُحترم.
            MEMORY_THRESHOLD_MB=SecretManager.get_int("MEMORY_THRESHOLD_MB", 0, required=False),
            # ========== Dead Letter ==========
            DEAD_LETTER_MAX_RETRIES=SecretManager.get_int("DEAD_LETTER_MAX_RETRIES", 5, required=False),
            DEAD_LETTER_RETRY_DELAY=SecretManager.get_float("DEAD_LETTER_RETRY_DELAY", 2.0, required=False),
            DEAD_LETTER_CLEANUP_DAYS=SecretManager.get_int("DEAD_LETTER_CLEANUP_DAYS", 7, required=False),
            # ========== الاتصال ==========
            CONNECTION_TIMEOUT=SecretManager.get_int("CONNECTION_TIMEOUT", 30, required=False),
            SESSION_REFRESH_INTERVAL=SecretManager.get_int("SESSION_REFRESH_INTERVAL", 43200, required=False),
            # ========== Fast Capture ==========
            # v14.7.0: الافتراضي true — الالتقاط السريع مخزن ذاكرة فقط
            # (صفر تكلفة زمن) وينقذ نص الرسالة المحذوفة أثناء التجميع.
            # كان false افتراضياً والقيمة true في render.yaml لم تصل env
            # الإنتاج — حماية افتراضية الآن بلا اعتماد على env.
            FAST_CAPTURE_ENABLED=SecretManager.get_bool("FAST_CAPTURE_ENABLED", True),
            # ══ v15.0 Instant Capture ══
            CAPTURE_FROM_BOTS=SecretManager.get_bool("CAPTURE_FROM_BOTS", True),
            CAPTURE_SENDER_TIMEOUT_S=SecretManager.get_float("CAPTURE_SENDER_TIMEOUT_S", 0.4, required=False),
            CAPTURE_INPUT_TIMEOUT_S=SecretManager.get_float("CAPTURE_INPUT_TIMEOUT_S", 0.25, required=False),
            ALERT_BOT_MEMBERSHIP_TTL_S=SecretManager.get_int("ALERT_BOT_MEMBERSHIP_TTL_S", 300, required=False),
            # ══ v17.5 موثوقية أزرار التنبيهات — الأعلام (مواصفة المالك §9) ══
            ALERT_LINK_FIXES_ENABLED=SecretManager.get_bool("ALERT_LINK_FIXES_ENABLED", True),
            ALERT_RECEIPTS_ENABLED=SecretManager.get_bool("ALERT_RECEIPTS_ENABLED", True),
            ALERT_DELIVERY_V2=str(SecretManager.get("ALERT_DELIVERY_V2", "on", required=False) or "on").strip().lower(),
            ALERT_BOT_HOLD_SECONDS=SecretManager.get_int("ALERT_BOT_HOLD_SECONDS", 180, required=False),
            ALERT_VIEW_BUTTON_MODE=str(SecretManager.get("ALERT_VIEW_BUTTON_MODE", "fallback", required=False) or "fallback").strip().lower(),
            ALERT_INVITE_EXPORT_ENABLED=SecretManager.get_bool("ALERT_INVITE_EXPORT_ENABLED", False),
            ALERT_SENDER_WAIT_MS=SecretManager.get_int("ALERT_SENDER_WAIT_MS", 600, required=False),
            # ══ v18.8.0 سقف إثراء المرسل في الـpipeline (فلترة أسرع) ══
            # كان بلا سقف (إعادة محاولات + FloodWait حتى 5s يضرب سلالة العمال)؛
            # السقف يبقي زمن التقاط ← تنبيه ضيقاً والحل اللحظي في مسار الإرسال
            # (v17.7) يبقى محاولة الجودة الكاملة. 0 = تعطيل السقف (سلوك قديم).
            PIPELINE_ENRICH_TIMEOUT_S=SecretManager.get_float("PIPELINE_ENRICH_TIMEOUT_S", 1.5, required=False),
            # ══ v17.7 الحل اللحظي للهوية (طلب المالك) ══
            REALTIME_SENDER_RESOLVE_ENABLED=SecretManager.get_bool("REALTIME_SENDER_RESOLVE_ENABLED", True),
            REALTIME_SENDER_RESOLVE_TIMEOUT_S=SecretManager.get_float("REALTIME_SENDER_RESOLVE_TIMEOUT_S", 1.2, required=False),
            ALERT_FACTS_WAIT_S=SecretManager.get_float("ALERT_FACTS_WAIT_S", 0.3, required=False),
            ALERT_NAV_TIMEOUT_S=SecretManager.get_float("ALERT_NAV_TIMEOUT_S", 0.6, required=False),
            # افتراضي false حتى نقل DB إلى منطقة Render (القياس الحي: مع رحلة
            # DB >1s المسار السريع لا يرفع الإنتاجية).
            FAST_LANE_ENABLED=SecretManager.get_bool("FAST_LANE_ENABLED", False),
            FAST_LANE_MAX_BACKLOG=max(0, SecretManager.get_int("FAST_LANE_MAX_BACKLOG", 4, required=False)),
            FAST_LANE_WORKERS=max(1, min(32, SecretManager.get_int("FAST_LANE_WORKERS", 8, required=False))),
            FAST_LANE_MAX=max(50, SecretManager.get_int("FAST_LANE_MAX", 500, required=False)),
            INSTANT_LABEL_SYNC=SecretManager.get_bool("INSTANT_LABEL_SYNC", True),
            LATE_EVENTS_ENABLED=SecretManager.get_bool("LATE_EVENTS_ENABLED", False),
            QUEUE_NEWEST_FIRST=SecretManager.get_bool("QUEUE_NEWEST_FIRST", True),
            PRE_ANALYZE_AT_CAPTURE=SecretManager.get_bool("PRE_ANALYZE_AT_CAPTURE", True),
            CHAT_INFO_TIMEOUT_S=SecretManager.get_float("CHAT_INFO_TIMEOUT_S", 15.0, required=False),
            REALTIME_RESOLVE_PREFETCH=SecretManager.get_bool("REALTIME_RESOLVE_PREFETCH", True),
            PIPELINE_ENRICH_DB_TIMEOUT_S=SecretManager.get_float("PIPELINE_ENRICH_DB_TIMEOUT_S", 0.0, required=False),
            QUEUE_RECOVERED_PRIORITY=SecretManager.get_int("QUEUE_RECOVERED_PRIORITY", 6, required=False),
            LATE_EVENT_MAX_AGE_SECONDS=max(0, SecretManager.get_int("LATE_EVENT_MAX_AGE_SECONDS", 21600, required=False)),
            SENDER_COOLDOWN_ENABLED=SecretManager.get_bool("SENDER_COOLDOWN_ENABLED", True),
            BG_WRITE_MAX_PENDING=max(50, SecretManager.get_int("BG_WRITE_MAX_PENDING", 2000, required=False)),
            REVIEW_TO_SUPERVISORS=SecretManager.get_bool("REVIEW_TO_SUPERVISORS", False),
            CAPTURE_EDITED_ENABLED=SecretManager.get_bool("CAPTURE_EDITED_ENABLED", False),
            EDIT_MAX_AGE_SECONDS=max(60, SecretManager.get_int("EDIT_MAX_AGE_SECONDS", 3600, required=False)),
            UPDATE_STATE_PERSIST=SecretManager.get_bool("UPDATE_STATE_PERSIST", False),
            BACKFILL_ON_BOOT=SecretManager.get_bool("BACKFILL_ON_BOOT", False),
            BACKFILL_MAX_CHATS=max(0, min(500, SecretManager.get_int("BACKFILL_MAX_CHATS", 40, required=False))),
            BACKFILL_PER_CHAT=max(1, min(100, SecretManager.get_int("BACKFILL_PER_CHAT", 30, required=False))),
            BACKFILL_MAX_AGE_SECONDS=max(60, SecretManager.get_int("BACKFILL_MAX_AGE_SECONDS", 10800, required=False)),
            BACKFILL_DELAY_S=max(0.2, SecretManager.get_float("BACKFILL_DELAY_S", 1.5, required=False)),
            ANTISPAM_IGNORE_TTL_DAYS=max(0, SecretManager.get_int("ANTISPAM_IGNORE_TTL_DAYS", 0, required=False)),
            DECISION_TRACE_SIZE=max(50, min(5000, SecretManager.get_int("DECISION_TRACE_SIZE", 500, required=False))),
            ALERT_RTL_FORMAT=SecretManager.get_bool("ALERT_RTL_FORMAT", True),
            ALERT_TG_USER_BLOCK_TTL_PRIVACY_S=SecretManager.get_int("ALERT_TG_USER_BLOCK_TTL_PRIVACY_S", 21600, required=False),
            ALERT_TG_USER_BLOCK_TTL_TRANSIENT_S=SecretManager.get_int("ALERT_TG_USER_BLOCK_TTL_TRANSIENT_S", 300, required=False),
            ALERT_TIMEOUT_DUP_CHECK=SecretManager.get_bool("ALERT_TIMEOUT_DUP_CHECK", False),
            ALERT_REPAIR_ENABLED=SecretManager.get_bool("ALERT_REPAIR_ENABLED", True),
            ALERT_DELIVERY_RETENTION_DAYS=SecretManager.get_int("ALERT_DELIVERY_RETENTION_DAYS", 14, required=False),
            ALERT_TARGET_TOPIC_ID=SecretManager.get_int("ALERT_TARGET_TOPIC_ID", 0, required=False),
            ALERT_MEMBERSHIP_CANARY=SecretManager.get_bool("ALERT_MEMBERSHIP_CANARY", True),
            ALERT_OUTBOX_POLL_SECONDS=SecretManager.get_int("ALERT_OUTBOX_POLL_SECONDS", 10, required=False),
            ALERT_OUTBOX_BATCH_LIMIT=SecretManager.get_int("ALERT_OUTBOX_BATCH_LIMIT", 10, required=False),
            ALERT_OUTBOX_PLANNED_GRACE_S=SecretManager.get_int("ALERT_OUTBOX_PLANNED_GRACE_S", 120, required=False),
            ALERT_BUTTON_URL_MAX_LEN=SecretManager.get_int("ALERT_BUTTON_URL_MAX_LEN", 512, required=False),
            # ══ v15.1.0 Control Dashboard ══
            DASHBOARD_ENABLED=SecretManager.get_bool("DASHBOARD_ENABLED", True),
            DASHBOARD_USERNAME=str(SecretManager.get("DASHBOARD_USERNAME", "bashar", required=False) or "bashar"),
            DASHBOARD_PASSWORD=_dashboard_env_password(),  # v19.0.0: بلا قيمة افتراضية
            DASHBOARD_SESSION_TTL_MINUTES=SecretManager.get_int("DASHBOARD_SESSION_TTL_MINUTES", 480, required=False),
            DASHBOARD_MAX_SESSIONS=SecretManager.get_int("DASHBOARD_MAX_SESSIONS", 10, required=False),
            DASHBOARD_API_RATE_PER_MIN=SecretManager.get_int("DASHBOARD_API_RATE_PER_MIN", 120, required=False),
            DASHBOARD_LOGIN_RATE_PER_MIN=SecretManager.get_int("DASHBOARD_LOGIN_RATE_PER_MIN", 5, required=False),
            DASHBOARD_LOGIN_LOCKOUT_SECONDS=SecretManager.get_int("DASHBOARD_LOGIN_LOCKOUT_SECONDS", 900, required=False),
            DASHBOARD_STALENESS_MINUTES=SecretManager.get_int("DASHBOARD_STALENESS_MINUTES", 30, required=False),
            DASHBOARD_BRIDGE_TIMEOUT_S=SecretManager.get_float("DASHBOARD_BRIDGE_TIMEOUT_S", 25.0, required=False),
            DASHBOARD_OVERVIEW_TTL_S=SecretManager.get_int("DASHBOARD_OVERVIEW_TTL_S", 15, required=False),
            CAPTURE_BUFFER_SIZE=SecretManager.get_int("CAPTURE_BUFFER_SIZE", 1000, required=False),
            CAPTURE_TTL_SECONDS=SecretManager.get_int("CAPTURE_TTL_SECONDS", 30, required=False),
            # ========== Dedup ==========
            DEDUP_ENABLED=SecretManager.get_bool("DEDUP_ENABLED", True),
            DEDUP_WINDOW_SECONDS=SecretManager.get_int("DEDUP_WINDOW_SECONDS", 86400, required=False),
            DEDUP_RECOVERY_STEAL_MIN_AGE_SECONDS=SecretManager.get_int(
                "DEDUP_RECOVERY_STEAL_MIN_AGE_SECONDS", 120, required=False),
            # ========== Precision ==========
            CLAUSE_RESCORE_ENABLED=SecretManager.get_bool("CLAUSE_RESCORE_ENABLED", True),
            SIMILARITY_ENABLED=SecretManager.get_bool("SIMILARITY_ENABLED", True),
            SIMILARITY_THRESHOLD=SecretManager.get_float("SIMILARITY_THRESHOLD", 0.88, required=False),
            # v15.4.0: 3600 → 900 — العتبة 0.88 (شبه متطابق) تبقى صارمة،
            # لكن قفل المرسل يتحرر بعد 15 دقيقة بدل ساعة كاملة.
            SIMILARITY_WINDOW_SECONDS=SecretManager.get_int("SIMILARITY_WINDOW_SECONDS", 900, required=False),
            DIGEST_ENABLED=SecretManager.get_bool("DIGEST_ENABLED", True),
            DIGEST_HOUR_UTC=SecretManager.get_int("DIGEST_HOUR_UTC", 20, required=False),
            # ========== Sender Intelligence ==========
            SENDER_INTEL_ENABLED=SecretManager.get_bool("SENDER_INTEL_ENABLED", True),
            SENDER_ENTITY_CACHE_SIZE=SecretManager.get_int("SENDER_ENTITY_CACHE_SIZE", 2000, required=False),
            SENDER_ENTITY_CACHE_TTL=SecretManager.get_int("SENDER_ENTITY_CACHE_TTL", 900, required=False),
            SENDER_RESOLVE_MAX_RETRIES=SecretManager.get_int("SENDER_RESOLVE_MAX_RETRIES", 3, required=False),
            SENDER_RESOLVE_BACKOFF_BASE=SecretManager.get_float("SENDER_RESOLVE_BACKOFF_BASE", 0.5, required=False),
            SENDER_RESOLVE_BACKOFF_MAX=SecretManager.get_float("SENDER_RESOLVE_BACKOFF_MAX", 8.0, required=False),
            SENDER_FLOOD_MAX_SLEEP=SecretManager.get_int("SENDER_FLOOD_MAX_SLEEP", 5, required=False),
            SENDER_MENTION_FIX_ENABLED=SecretManager.get_bool("SENDER_MENTION_FIX_ENABLED", True),
            MENTION_NEG_TTL_SECONDS=SecretManager.get_int("MENTION_NEG_TTL_SECONDS", 300, required=False),
            MENTION_MAX_TIERS_PER_CANDIDATE=SecretManager.get_int("MENTION_MAX_TIERS_PER_CANDIDATE", 3, required=False),
            NAV_EXPORT_LINK_ENABLED=SecretManager.get_bool("NAV_EXPORT_LINK_ENABLED", True),
            NAV_USER_DISCOVERY_ENABLED=SecretManager.get_bool("NAV_USER_DISCOVERY_ENABLED", True),
            TELEGRAM_CATCH_UP=SecretManager.get_bool("TELEGRAM_CATCH_UP", True),
            QUEUE_EVENT_WAKE=SecretManager.get_bool("QUEUE_EVENT_WAKE", True),
            ALERT_LATENCY_LOG_EVERY=SecretManager.get_int("ALERT_LATENCY_LOG_EVERY", 100, required=False),
            WARMUP_CHAT_CACHE=SecretManager.get_bool("WARMUP_CHAT_CACHE", True),
            # ══════════ v14.6.0 Activity Maintenance System ══════════
            ACTIVITY_MESSAGE_ENABLED=SecretManager.get_bool("ACTIVITY_MESSAGE_ENABLED", True),
            ACTIVITY_MESSAGE_INTERVAL_SECONDS=SecretManager.get_int(
                "ACTIVITY_MESSAGE_INTERVAL_SECONDS", 90, required=False
            ),
            ACTIVITY_MESSAGE_TEXT=SecretManager.get(
                "ACTIVITY_MESSAGE_TEXT",
                "انظر : بوت Engazz - S-bot - طلبات",
                required=False,
            ),
            ACTIVITY_CHANNEL_ID=act_channel,
            ACTIVITY_MESSAGE_FALLBACK_MAIN=SecretManager.get_bool(
                "ACTIVITY_MESSAGE_FALLBACK_MAIN", True
            ),
            ACTIVITY_MESSAGE_SILENT=SecretManager.get_bool("ACTIVITY_MESSAGE_SILENT", True),
            ACTIVITY_CHECK_INTERVAL_SECONDS=SecretManager.get_int(
                "ACTIVITY_CHECK_INTERVAL_SECONDS", 15, required=False
            ),
            ACTIVITY_WATCHDOG_INTERVAL_SECONDS=SecretManager.get_int(
                "ACTIVITY_WATCHDOG_INTERVAL_SECONDS", 30, required=False
            ),
            ACTIVITY_ADMIN_ALERTS_ENABLED=SecretManager.get_bool(
                "ACTIVITY_ADMIN_ALERTS_ENABLED", True
            ),
            ACTIVITY_IDLE_ALERT_MINUTES=SecretManager.get_int(
                "ACTIVITY_IDLE_ALERT_MINUTES", 15, required=False
            ),
            ACTIVITY_ADMIN_ALERT_COOLDOWN_SECONDS=SecretManager.get_int(
                "ACTIVITY_ADMIN_ALERT_COOLDOWN_SECONDS", 600, required=False
            ),
            ACTIVITY_MEMORY_ALERT_REMINDER_SECONDS=SecretManager.get_int(
                "ACTIVITY_MEMORY_ALERT_REMINDER_SECONDS", 3600, required=False
            ),
            # ══════════ v18.6 محوّل تنبيهات بوتات الطلبات الثلاثة ══════════
            # الافتراضي = أسماء العرض الثلاثة الواردة في رسالة النشاط
            # «انظر : بوت Engazz - S-bot - طلبات» — والمالك يستطيع استبدالها
            # بيوزرات/معرّفات دقيقة من بيئة Render دون تعديل كود.
            BOTS_RELAY_ENABLED=SecretManager.get_bool("BOTS_RELAY_ENABLED", True),
            BOTS_RELAY_BOTS=SecretManager.get(
                "BOTS_RELAY_BOTS", "S-bot,Engazz,طلبات", required=False
            ),
            BOTS_RELAY_CHANNEL_ID=bots_relay_channel,
            BOTS_RELAY_DEDUP_TTL_SECONDS=SecretManager.get_int(
                "BOTS_RELAY_DEDUP_TTL_SECONDS", 120, required=False
            ),
            BOTS_RELAY_SKIP_PIPELINE=SecretManager.get_bool("BOTS_RELAY_SKIP_PIPELINE", True),
            BOTS_RELAY_SILENT=SecretManager.get_bool("BOTS_RELAY_SILENT", False),
            # ========== Prefilter ==========
            PREFILTER_ENABLED=SecretManager.get_bool("PREFILTER_ENABLED", True),
            PREFILTER_MIN_WORDS=SecretManager.get_int("PREFILTER_MIN_WORDS", 1, required=False),
            PREFILTER_MAX_EMOJIS=SecretManager.get_int("PREFILTER_MAX_EMOJIS", 5, required=False),
            # ========== المراقبة ==========
            PROMETHEUS_ENABLED=SecretManager.get_bool("PROMETHEUS_ENABLED", False),
            PROMETHEUS_PORT=SecretManager.get_int("PROMETHEUS_PORT", 9090, required=False),
            SENTRY_DSN=SecretManager.get("SENTRY_DSN", None, required=False),
            # ═══════════════════════════════════════════════════════════════
            # ========== عتبات الثقة ==========
            CONFIDENCE_ACCEPT_THRESHOLD=SecretManager.get_float("CONFIDENCE_ACCEPT_THRESHOLD", 0.65, required=False),
            CONFIDENCE_REVIEW_THRESHOLD=SecretManager.get_float("CONFIDENCE_REVIEW_THRESHOLD", 0.40, required=False),
            # ========== تشغيل/إيقاف الميزات ==========
            NEGATION_ENABLED=SecretManager.get_bool("NEGATION_ENABLED", True),
            FUZZY_MATCHING_ENABLED=SecretManager.get_bool("FUZZY_MATCHING_ENABLED", True),
            DISTANCE_SCORING_ENABLED=SecretManager.get_bool("DISTANCE_SCORING_ENABLED", True),
            AD_DETECTION_ENABLED=SecretManager.get_bool("AD_DETECTION_ENABLED", True),
            # ========== المطابقة الضبابية ==========
            FUZZY_MAX_EDIT_DISTANCE=SecretManager.get_int("FUZZY_MAX_EDIT_DISTANCE", 1, required=False),
            FUZZY_MIN_TOKEN_LENGTH=SecretManager.get_int("FUZZY_MIN_TOKEN_LENGTH", 5, required=False),
            FUZZY_SIMILARITY_THRESHOLD=SecretManager.get_float("FUZZY_SIMILARITY_THRESHOLD", 0.92, required=False),
            # v14.5.1: effective cutoff consumed by filter_engine. Defaults
            # to float(FUZZY_MATCH_THRESHOLD) so the legacy int still drives
            # the actual matching when only that is set. Explicit env wins.
            FUZZY_SCORE_CUTOFF=SecretManager.get_float(
                "FUZZY_SCORE_CUTOFF", float(legacy_fuzzy), required=False
            ),
            # ========== النفي ==========
            NEGATION_CLAUSE_BOUNDARIES_ENABLED=SecretManager.get_bool("NEGATION_CLAUSE_BOUNDARIES_ENABLED", True),
            # ========== المسافة ==========
            DISTANCE_CLOSE_THRESHOLD=SecretManager.get_int("DISTANCE_CLOSE_THRESHOLD", 3, required=False),
            DISTANCE_MEDIUM_THRESHOLD=SecretManager.get_int("DISTANCE_MEDIUM_THRESHOLD", 7, required=False),
            DISTANCE_FAR_THRESHOLD=SecretManager.get_int("DISTANCE_FAR_THRESHOLD", 10, required=False),
            DISTANCE_VERY_FAR_THRESHOLD=SecretManager.get_int("DISTANCE_VERY_FAR_THRESHOLD", 15, required=False),
            # ========== معامل الطول ==========
            LENGTH_MODIFIER_SHORT=SecretManager.get_float("LENGTH_MODIFIER_SHORT", 0.75, required=False),
            LENGTH_MODIFIER_MEDIUM=SecretManager.get_float("LENGTH_MODIFIER_MEDIUM", 0.9, required=False),
            LENGTH_MODIFIER_LONG=SecretManager.get_float("LENGTH_MODIFIER_LONG", 1.0, required=False),
            LENGTH_MODIFIER_VERY_LONG=SecretManager.get_float("LENGTH_MODIFIER_VERY_LONG", 0.9, required=False),
            # ========== أوزان التسجيل ==========
            SCORE_WEIGHT_INTENT=SecretManager.get_float("SCORE_WEIGHT_INTENT", 0.30, required=False),
            SCORE_WEIGHT_ACADEMIC=SecretManager.get_float("SCORE_WEIGHT_ACADEMIC", 0.25, required=False),
            SCORE_WEIGHT_GRAMMAR=SecretManager.get_float("SCORE_WEIGHT_GRAMMAR", 0.15, required=False),
            SCORE_WEIGHT_DISTANCE=SecretManager.get_float("SCORE_WEIGHT_DISTANCE", 0.15, required=False),
            SCORE_WEIGHT_URGENCY=SecretManager.get_float("SCORE_WEIGHT_URGENCY", 0.05, required=False),
            SCORE_WEIGHT_CONTEXT=SecretManager.get_float("SCORE_WEIGHT_CONTEXT", 0.10, required=False),
            # ========== كشف الإعلانات ==========
            AD_WEAK_PROVIDER_THRESHOLD=SecretManager.get_int("AD_WEAK_PROVIDER_THRESHOLD", 2, required=False),
            AD_EMOJI_THRESHOLD=SecretManager.get_int("AD_EMOJI_THRESHOLD", 3, required=False),
            # ========== الكاش ==========
            TEXT_CACHE_SIZE=SecretManager.get_int("TEXT_CACHE_SIZE", 5000, required=False),
            TEXT_CACHE_TTL=SecretManager.get_int("TEXT_CACHE_TTL", 300, required=False),
            # ========== v14.5.1 Execution / Regex Guard ==========
            REGEX_TIMEOUT_S=SecretManager.get_float("REGEX_TIMEOUT_S", 0.25, required=False),
            REGEX_GUARD_WORKERS=SecretManager.get_int("REGEX_GUARD_WORKERS", 6, required=False),
            FILTER_EXECUTOR_WORKERS=SecretManager.get_int("FILTER_EXECUTOR_WORKERS", 6, required=False),
            # ========== v14.5.1 Metrics ==========
            METRICS_WINDOW=SecretManager.get_int("METRICS_WINDOW", 2000, required=False),
            METRICS_Z_THRESHOLD=SecretManager.get_float("METRICS_Z_THRESHOLD", 3.5, required=False),
            METRICS_ENABLED=SecretManager.get_bool("METRICS_ENABLED", True),
            # ========== v14.5.1 Adaptive + Help anchor ==========
            ADAPTIVE_ALPHA=SecretManager.get_float("ADAPTIVE_ALPHA", 0.05, required=False),
            HELP_ANCHOR_INTENT_WEIGHT=SecretManager.get_float("HELP_ANCHOR_INTENT_WEIGHT", 0.65, required=False),
        )

        # v14.1 (تدقيق 2-a): fail-fast — REVIEW يجب أن يكون أدنى من ACCEPT حصراً.
        if not (0 < cfg.CONFIDENCE_REVIEW_THRESHOLD < cfg.CONFIDENCE_ACCEPT_THRESHOLD <= 1.0):
            raise ValueError(
                "CONFIDENCE_REVIEW_THRESHOLD must be > 0 and "
                "< CONFIDENCE_ACCEPT_THRESHOLD <= 1.0 "
                f"(got review={cfg.CONFIDENCE_REVIEW_THRESHOLD}, "
                f"accept={cfg.CONFIDENCE_ACCEPT_THRESHOLD})"
            )

        # v14.5.1: fail-fast on Arabic-ratio sanity — a value > 1.0 or
        # negative makes `_is_arabic` behave unpredictably.
        if not (0.0 < cfg.MIN_ARABIC_CONFIDENCE <= 1.0):
            raise ValueError(
                "MIN_ARABIC_CONFIDENCE must be in (0, 1] "
                f"(got {cfg.MIN_ARABIC_CONFIDENCE})"
            )

        cls._instance = cfg
        logger.info(
            f"Config v14.5.1 built: DB={db_type} | "
            f"PROCESSING_WORKERS={workers} | "
            f"FUZZY={'ON' if cfg.FUZZY_MATCHING_ENABLED else 'OFF'} | "
            f"NEGATION={'ON' if cfg.NEGATION_ENABLED else 'OFF'} | "
            f"AD_DETECTION={'ON' if cfg.AD_DETECTION_ENABLED else 'OFF'} | "
            f"METRICS={'ON' if cfg.METRICS_ENABLED else 'OFF'}"
        )
        return cfg

    @classmethod
    def reload(cls) -> _ConfigData:
        SecretManager.clear_cache()
        load_dotenv(PROJECT_DIR / "accounts.env", override=True)
        cls._instance = None
        return cls.build()

# =============================================================================
# Bot version — single source of truth
# =============================================================================
# v14.5.1: aligned with FILTER_ENGINE_VERSION. Other modules (monitors.py
# v9.7, etc.) may carry their own older version strings until their own
# correction pass lands; BOT_VERSION here tracks the config+filter batch.
# v14.6.0: Activity Maintenance System — رسالة النشاط الدورية + حارس الخدمة.
# v14.6.1: Liveness Decoupling — خادم الصحة في thread مستقل + لقطة مخبأة
# (كسر حلقة انهيار SIGTERM: فشل فحص Render تحت تشبع event loop).
# v14.7.0: Instant Delivery & Buttons Repair — إزالة طبقة temporary_link
# المكسورة (TypeError 77/77)، سلّم مراسلة صادق (user_id قبل openmessage)،
# حالة نهائية حقيقية لـ AuthKeyDuplicated (needs_relogin)، لا إسقاط صامت
# لحارس المعدل، مسار طابور أخف (بلا SELECT استباقي)، لقطة ذكاء على
# الخلفية، tracemalloc اختياري، fast_capture افتراضياً ON.
# v14.8.0: Audit Closure — إغلاق بقايا دليل الترقية (تدقيق 27 أكتوبر على
# v11.7.1): سجل أسماء المستخدمين (P6.2) + أعمدة sources (P6.3) +
# db_latency_ms في /health/full (P7) + توحيد regex المستخدم (F-27) +
# تنظيف render.yaml (P3) + اختبار دخان PG (P2.3) + CI (P8.4).
# v14.9.0: Filter Precision — كشف العروض التجارية المنتحلة شكل طلب (F-01:
# commercial_offer_score + قاعدة تجاهل صارمة عند >=2)، أرضية مراجعة
# للطلبات غير المباشرة القصيرة (F-04)، مطابقة إشارات الإعلان بحدود
# كلمات بدل substring (F-15)، وspawn_bg لمهمة persist_account_hash (F-17).
# v14.9.1: Buttons Heal — حالة عضوية بوت التنبيهات (membership_ok) في
# /health/full، إصلاح ذاتي (إعادة إضافة البوت لقناة الهدف بصلاحية نشر
# الرسائل فقط عبر حساب مشرف) + حلقة مراقبة + تحذير إداري بخطوات يدوية
# عند تعذر الإصلاح (حادثة: تنبيهات بلا أزرار بسبب 403 not-member).
# v14.9.2: التخطيط المرجعي للأزرار — لوحة [@username][جروب] بنفس صيغة
# لقطة المستخدم للقناة الهدف: زر المرسل يُسمّى @username (زر URL عالمي
# t.me — لا tg:// قابلة للرفض) وزر القروب يُسمّى «جروب» ويفتح المجموعة
# المصدر؛ البدائل الصادقة بلا username/رابط قروب: مراسلة/عرض الرسالة.
# v15.0.0: Instant Capture & Universal Buttons — التقاط رسائل البوتات
# (CAPTURE_FROM_BOTS افتراضي ON)، فك انسداد المسار الحرج (جلب كيانات
# موازٍ ~0.4s بدل 0.95s+)، فحص عضوية استباقي فوري + شفاء event-driven.
# v15.1.0: Lightweight Control Dashboard — لوحة تحكم خفيفة على خادم aiohttp
# نفسه (/admin، صفر deps، صفر خيوط جديدة): مركز مراقبة + حسابات + كلمات
# (Filter Playground بالمحرك الحقيقي) + مجموعات + تنبيهات + إعدادات.
# فصل تام عن مسار استقبال الرسائل: جسر run_coroutine_threadsafe، كاش
# single-flight، مفاتيح إيقاف فحص-ذاكرة في المسار الحرج، جلسات
# HttpOnly+CSRF+RateLimit، سجل تدقيق على audit_logs الموجود.
# v15.2.0: Panel Accounts — ربط حساب تيليجرام جديد من تبويب الحسابات في
# /admin (رقم ← رمز ← 2FA عند الحاجة ← تحقق get_me ← حفظ جلسة مشفّرة
# Fernet في panel_accounts ← تفعيل مراقب حي دون إعادة نشر). جلسات
# Telethon المؤقتة تُدار مركزياً (linking/waiting_code/waiting_password/
# verifying/ready/active/error)، حدود محاولات+FloodWait، محو أسرار فوري،
# منع حذف آخر حساب نشط، ودمج حسابات DB مع env عند الإقلاع. محرك Telethon
# والفلترة لا يُلمسان.
# v15.3.0: Target Identity Silence — «إخفاء B_bot من بطاقة التنبيهات
# بالكامل» (طلب المالك): هوية القناة الهدف لا تولّد تنبيهات إطلاقاً —
# بوابة _target_identity_match (توحيد صيغ -100…/المجرّد) في ثلاث طبقات
# (event_sender_gate عند الالتقاط، _validate_event قبل أي DB، _send_alert
# عاقبة أخيرة قبل claim الـdedup)، ونصوص تنبيهات النظام بلا «B_Bot:»
# (تنبيه نظام: بدلاً منها). توقيعات echo التاريخية للبطاقات القديمة باقية.
# v15.4.0: Instant Throughput — «رفع سرعة الالتقاط ومعالجة الرسائل بنفس
# الوقت، لا معالجة للرسائل القديمة التي مر عليها دقيقة، وكل التنبيهات
# الصالحة تُعالج وتُرسل حتى 60/دقيقة» (طلب المالك 2026-11-23):
#   * PROCESSING_WORKERS 3 → 8 + PRODUCER_WORKERS الجديدة = 4 (سحب متوازي).
#   * MAX_ALERTS_PER_MINUTE 12 → 60، MAX_ALERTS_PER_HOUR 120 → 3600،
#     ALERT_BURST_SIZE الجديدة = 20 (توكن الدفعة الابتدائية).
#   * ALERT_COOLDOWN 300 → 10 (أرضية database.py 30 → 10) — تنبيهات
#     المرسل نفسه بمحتوى مختلف لا تُكتم.
#   * MAX_EVENT_AGE_SECONDS 1800 → 60 (بوابة العمر pipeline/send — القديم
#     يُسقط فوراً قبل الإثراء وقبل أي DB write).
#   * SIMILARITY_WINDOW_SECONDS 3600 → 900 (العتبة 0.88 كما هي).
# تُطبَّق من env في Render إن وُجدت (المصدر الرسمي) — القيم هنا الافتراضات.
#
# ── v15.6.0 (طلب المالك: «الفلترة بشكل متزامن — سرعة وكفاءة ودقة والتقاط
#    الرسائل من البوتات») ──
#   * توازي بوابة التحقق: فحوص DB الخمسة في _validate_event كانت متسلسلة
#     (0.4-1.2s لكل رسالة على Supabase) — أصبحت جولة واحدة متزامنة
#     (asyncio.gather) بقرارات وإحصاءات وعدّ استعلامات مطابقة للأصل.
#   * FILTER_EXECUTOR_WORKERS 4 → 6 وREGEX_GUARD_WORKERS 4 → 6 —
#     تعميق تجمع خيوط الفلترة المتزامنة (rapidfuzz يحرر GIL أثناء
#     الحساب فتتداخل الخيوط فعلياً) — قابل للضبط من env.
#   * التقاط البوتات: CAPTURE_FROM_BOTS=true وFAST_CAPTURE_ENABLED=true
#     (احفظ أولاً ضد بوتات الحذف) — أُضيفت صراحة في render.yaml؛ إن وُجدت
#     قيمة false في env على Render فهي تتجاوز هذه الافتراضات وتُلغي الميزة.
#   * FastGate (fast_gate.py): بوابة رفض فوري بأتمتة Aho-Corasick مبنية
#     من «مصادر القبول فقط» في المحرك (request/indirect/implicit/
#     help_anchor + F-04 توكنات + متغيرات fuzzy تحرير-1 المطابقة لعتبة
#     rapidfuzz 85) — القرار reject مكافئ رياضياً لمسار no_keyword
#     (كل مسار قبول يحتاج keyword من هذه المصادر — filter_engine
#     L1826-1830/L1797-1808). 98.6% من الحركة رافضة → توفير 15-20
#     مسح شجرة Python + fuzzy + 7 passes regex لكل رسالة مرفوضة،
#     الذاكرة ≤25MB، فشل-آمن نحو التحليل الكامل دائماً، وبناء خلفي
#     عند reload_keywords إدارياً.
#   * السقف التكيفي لانتظار الطابور: تحت الضغط (drain_mode أو ≥50%
#     من صمام القبول) يُرفع MAX_QUEUE_WAIT_SECONDS ×3 (حتى 1800s) —
#     الحدث الطازج يُسلّم متأخراً بدل إسقاطه (قتل نمط stale_dropped_
#     queue_wait=285 أسقاط من بوت حي). فوق التشبع يبقى صمام القبول
#     عند الالتقاط هو الحارس (تكلفة صفر كما v15.4.1).
BOT_VERSION: Final = "19.9.0"
BOT_CODENAME: Final = "الدفعة الثانية (v19.1.0): أوامر قناة المشرفين باسم القناة + معرّف المالك من مصدر واحد + تذكير تيليجرام بالحسابات المتوقفة + بلاغات /report بنص نظيف + اختبارات التشفير وTOTP على قاعدة إصلاح شامل أمني وأداء (v19.0.0): /health/full منقّح بلا أرقام هواتف + إزالة كلمة مرور اللوحة الافتراضية المسرّبة + أوامر المستوى الأعلى للمالك فقط + رفض FastGate المبكر قبل طابور DB + إصلاح جذري لأعمدة int4 التي عطّلت بطاقة المشرفين على PostgreSQL على قاعدة ربط الحساب بتطبيق API مخصص (v18.9.0): معالج ربط الحسابات يقبل api_id/api_hash صريحة لكل حساب (توصية تيليجرام: تطبيق لكل حساب) عبر اللوحة الداخلية وبوابة الخدمة معاً — فحص شكل مسبق قبل أي اتصال بشبكة تيليجرام (API_ID رقم موجب وAPI_HASH 32 حرفاً سداسي عشري) وخطأ عربي واضح api_creds_invalid بلا تسجيل كبداية فاشلة — الحفظ والتفعيل آليان (الصف يخزن اعتماديات التطبيق مشفرة Fernet) — توافق خلفي حرفي: بلا حقول صريحة يُستخدم PANEL_API_* ثم أول حساب env كما v18.8.0 على قاعدة زمن وصول Telegram الحقيقي (v18.8.0): بطاقة المشرفين تعرض «قبل X» و«🕐 الوصول بتوقيت الرياض» من msg_date_ts بدل وقت معالجة البوت + فلترة أسرع: قراءة حقائق الوصول بالتوازي (gather)، منع محاولة الحل الشبكية المكررة (_v177_resolve_attempted)، وسقف إثراء المرسل في الـpipeline (PIPELINE_ENRICH_TIMEOUT_S=1.5s) على قاعدة بطاقة المشرفين (v18.3.0): المرحلة ب من التوزيع المزدوج — كل بطاقة إدارية تحمل أزرار العمل التفاعلية (استلام/تصنيف/تقييم/متقدم) بآلة حالات supervisor_tasks + callbacks خلف ADMIN_TASKS_ENABLED (فشل-آمن لا يمس مسار الأعضاء ولا المرحلة أ) على قاعدة المرحلة أ (v18.2.0): كل بطاقة طلب تُرسل لوجهتين مستقلتين (الأعضاء عبر المسار القائم حرفياً + الإدارة عبر بوت إداري مستقل خلف DUAL_ALERTS_ENABLED/ADMIN_CARD_ENABLED بفشل-آمن لا يمس مسار الأعضاء) على قاعدة النسخة المكتملة الموحّدة (v18.1.0): أزرار 100% بإيصالات كاملة + محرك تسليم V2 حي (deliver_alert/outbox ذرّي) + وصول المرسل من جذوره (link-access v17.6) + الحل اللحظي للهوية (v17.7) + اتجاه عربي RTL موحّد (v17.8) + صيغة openmessage الحصرية للمراسلة (v17.9) + حارس ذاكرة ذكي بعتبة موحّدة (v18.0.0) + إصلاحات إنتاج الجذرية الستة (v18.0.1) + خط أساس اختباري مصفّر (1552/1552 صفر فشل)"

# =============================================================================
# Pre-built config instance
# =============================================================================
CFG = Config.build()

# =============================================================================
# Regex Patterns (compiled once, module-level)
# =============================================================================
PHONE_PATTERN: Final = re.compile(
    r"(\+?\d{1,3}[.\-\s]?)?\d{3}[.\-\s]?\d{3}[.\-\s]?\d{4}"
)
URL_PATTERN: Final = re.compile(
    r"https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+|wa\.me/\S+"
    r"|bit\.ly/\S+|tinyurl\.com/\S+|goo\.gl/\S+|linktr\.ee/\S+"
)
EMAIL_PATTERN: Final = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
EMOJI_PATTERN: Final = re.compile(
    "["
    "\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F\U0001F780-\U0001F7FF\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF\U0001FA00-\U0001FA6F\U0001FA70-\U0001FAFF"
    "\U00002702-\U000027B0\U000024C2-\U0001F251"
    "]+",
    flags=re.UNICODE,
)
HTML_ESCAPE: Final = str.maketrans({'"': '&quot;', '&': '&amp;', '<': '&lt;', '>': '&gt;'})
WS_PATTERN: Final = re.compile(r"\s+")
ARABIC_CHARS_PATTERN: Final = re.compile(r"[\u0600-\u06FF]")

# =============================================================================
# Input Sanitizer
# =============================================================================
class InputSanitizer:
    @staticmethod
    def escape_html(text: Optional[str]) -> str:
        if not text:
            return ""
        return text.translate(HTML_ESCAPE)

    @staticmethod
    def truncate(text: str, n: int = 300) -> str:
        if len(text) <= n:
            return text
        return text[: n - 1] + "..."

    @staticmethod
    def validate_message_text(text: Any) -> Optional[str]:
        if not isinstance(text, str):
            return None
        text = text.strip()
        if CFG.MIN_MESSAGE_LENGTH <= len(text) <= CFG.MAX_MESSAGE_LENGTH:
            return text
        return None

    @staticmethod
    def normalize(text: str) -> str:
        return WS_PATTERN.sub(" ", text.lower().strip())

    @staticmethod
    def contains_dangerous_html(text: str) -> bool:
        dangerous = re.compile(r"<\s*(script|iframe|object|embed|form|input)", re.IGNORECASE)
        return bool(dangerous.search(text))

# =============================================================================
# Keyword Loader v14.5.1 – متوافق مع keywords.json v14.0.x
# =============================================================================
_KW_CATEGORIES: Final[List[str]] = [
    # الفئات القديمة (للتوافق)
    "request", "advertisement", "ignore", "emoji_advertisement",
    "education_providers", "ad_blockers", "request_context",
    "indirect_request", "urgency", "spam_patterns",
    # الفئات v13.0
    "intent_verbs", "academic_objects", "request_phrases",
    "urgency_markers", "negation", "advertisement_signals",
    "spam_categories", "emoji_signals", "ignore_signals",
    "dialect_mapping", "university_context", "distance_scoring_config",
    "length_modifier", "scoring_weights", "explainability",
    "conversation_history_config", "test_cases", "learning_feedback",
    "high_confidence_boost_patterns", "action_verbs", "subject_markers",
    "implicit_request_patterns", "solve_actions", "help_expressions",
    # v14.0.x Template-Driven Pattern Generation
    "templates", "template_patterns",
]

def load_keywords(path: Optional[str] = None) -> Dict[str, Any]:
    """Load keywords.json (absolute by default, anchored to PROJECT_DIR)."""
    if path is None:
        path = str(PROJECT_DIR / "keywords.json")
    elif not os.path.isabs(path):
        path = str(PROJECT_DIR / path)
    default: Dict[str, Any] = {c: {} for c in _KW_CATEGORIES}
    if not os.path.exists(path):
        logger.warning(f"Keywords file not found: {path} - using empty defaults")
        return default
    try:
        with open(path, "rb") as f:
            data = json_load(f)
        if not isinstance(data, dict):
            logger.error("Invalid keywords.json: root must be a JSON object")
            return default
        result: Dict[str, Any] = {}
        for key in _KW_CATEGORIES:
            raw = data.get(key, {})
            if isinstance(raw, list):
                result[key] = raw
            elif isinstance(raw, dict):
                result[key] = raw
            else:
                result[key] = {}
        total = sum(len(v) if isinstance(v, (list, dict)) else 0 for v in result.values())
        logger.info(f"Keywords loaded: {total} total across {len(_KW_CATEGORIES)} categories")

        # Dedicated visibility for the template engine — a future regression
        # shows up immediately in boot logs.
        templates_data = result.get("templates", {})
        template_patterns_data = result.get("template_patterns", {})
        templates_count = len(templates_data) if isinstance(templates_data, (list, dict)) else 0
        template_patterns_count = len(template_patterns_data) if isinstance(template_patterns_data, (list, dict)) else 0
        if templates_count == 0 and template_patterns_count == 0:
            logger.warning(
                "Template-Boost engine: 'templates'/'template_patterns' are EMPTY in "
                f"{path} - template_boost pattern generation will produce zero patterns. "
                "If keywords.json is expected to define templates, check the key names."
            )
        else:
            logger.info(
                f"Template-Boost engine: templates={templates_count} entries, "
                f"template_patterns={template_patterns_count} entries loaded from {path}"
            )
        return result
    except Exception as e:
        logger.error(f"Error loading keywords: {e}")
        return default

KEYWORDS: Final[Dict[str, Any]] = load_keywords()

# =============================================================================
# Account Loader – Dynamic discovery (MAIN + ACCOUNT_1..N)
# =============================================================================
def load_accounts() -> List[Dict[str, Any]]:
    accounts: List[Dict[str, Any]] = []

    def _diagnose_partial(prefix: str) -> None:
        present: List[str] = []
        for suffix in ("API_HASH", "PHONE", "SESSION_NAME", "SESSION_STRING", "PRIORITY"):
            if SecretManager.get(f"{prefix}_{suffix}", None, required=False):
                present.append(f"{prefix}_{suffix}")
        if present:
            logger.warning(
                f"Account {prefix} SKIPPED: {prefix}_API_ID is missing, but "
                f"{len(present)} other var(s) are set ({', '.join(present)}). "
                f"Set {prefix}_API_ID (and {prefix}_API_HASH / {prefix}_PHONE "
                f"if missing) to activate this account."
            )

    def _try_load(prefix: str, is_main: bool, default_priority: int) -> None:
        enabled_key = f"{prefix}_ENABLED"
        raw_enabled = SecretManager.get(enabled_key, "true", required=False) or "true"
        if raw_enabled.lower() == "false":
            logger.info(f"Skipping disabled account: {prefix}")
            return
        api_id_str = SecretManager.get(f"{prefix}_API_ID", None, required=False)
        if not api_id_str:
            _diagnose_partial(prefix)
            return
        try:
            acc: Dict[str, Any] = {
                "id": len(accounts) + 1,
                "prefix": prefix,
                "name": prefix.replace("_", " ").title(),
                "api_id": int(api_id_str),
                "api_hash": SecretManager.get(f"{prefix}_API_HASH", required=True),
                "phone": SecretManager.get(f"{prefix}_PHONE", required=True),
                "session": SecretManager.get(f"{prefix}_SESSION_NAME", required=True),
                "session_string": SecretManager.get(f"{prefix}_SESSION_STRING", None, required=False),
                "priority": SecretManager.get_int(f"{prefix}_PRIORITY", default_priority, required=False),
                "is_main": is_main,
                "enabled": True,
                "retry_count": 0,
                "last_error": None,
            }
            accounts.append(acc)
            phone = str(acc["phone"])
            masked_phone = ("*" * max(0, len(phone) - 4)) + phone[-4:] if phone else ""
            logger.debug(
                f"Account loaded: {acc['name']} (phone={masked_phone}) "
                f"session_string={'YES' if acc['session_string'] else 'NO'}"
            )
        except (EnvironmentError, ValueError) as e:
            logger.error(f"Skipping account {prefix}: {e}")

    _try_load("MAIN", is_main=True, default_priority=10)

    for i in range(1, 21):
        prefix = f"ACCOUNT_{i}"
        api_id = SecretManager.get(f"{prefix}_API_ID", None, required=False)
        if api_id is None:
            later: List[str] = []
            for j in range(i + 1, 21):
                if SecretManager.get(f"ACCOUNT_{j}_API_ID", None, required=False):
                    later.append(f"ACCOUNT_{j}")
            if later:
                logger.warning(
                    f"Account discovery stopped at {prefix} (missing "
                    f"{prefix}_API_ID) but later accounts are configured: "
                    f"{', '.join(later)}. ACCOUNT_N keys must be contiguous — "
                    f"renumber them so discovery reaches all of them."
                )
            break
        _try_load(prefix, is_main=False, default_priority=10 - i)

    logger.info(f"Accounts discovered: {len(accounts)}")
    return accounts

ACCOUNTS: Final[List[Dict[str, Any]]] = load_accounts()

# =============================================================================
# Retry Decorators
# =============================================================================
def async_retry(
    max_retries: int = 3,
    delay: float = 1.0,
    backoff: float = 2.0,
    exceptions: Tuple[type, ...] = (Exception,),
    on_retry: Any = None,
):
    def decorator(coro: Any) -> Any:
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            last_exception: Optional[Exception] = None
            current_delay = delay
            for attempt in range(1, max_retries + 1):
                try:
                    return await coro(*args, **kwargs)
                except exceptions as e:
                    last_exception = e
                    if attempt == max_retries:
                        raise
                    if on_retry:
                        try:
                            on_retry(attempt, e, current_delay)
                        except Exception:
                            pass
                    logger.warning(
                        f"Retry {attempt}/{max_retries} for {coro.__name__}: {e} | "
                        f"next in {current_delay:.1f}s"
                    )
                    await asyncio.sleep(current_delay)
                    current_delay *= backoff
            raise last_exception  # type: ignore[misc]
        return wrapper
    return decorator

# =============================================================================
# Utility: fast_hash
# =============================================================================
def fast_hash(data: str) -> str:
    return hashlib.blake2b(data.encode("utf-8"), digest_size=16).hexdigest()

# =============================================================================
# الرسائل الجاهزة — زر «تواصل مع المرسل»
# =============================================================================
# v14.5.1: the operator's phone number is NO LONGER embedded here. Templates
# use a {phone} placeholder filled at load time from CONTACT_PHONE env var
# (accounts.env). The number previously in this file remains in git history
# and MUST be rotated by the operator — it is public.
DEFAULT_CONTACT_TEMPLATES: Final[List[str]] = [
    "السلام عليكم، إذا تبي أحد يسوي لك بحث، أرسل الموضوع وتفاصيل البحث وتبشر بأمور تبيض الوجه، والدفع بعد الإنجاز.",
    "السلام عليكم، إذا تبي أحد يسوي لك CV ثقة والدفع بعد الإنجاز: {phone}",
    "السلام عليكم، إذا تبي مختص يحل لك الواجبات: {phone}",
    "السلام عليكم، تبي مختص ثقة يحل واجبات: {phone}",
    "السلام عليكم، ما يهمك نسوي لك مشروعك والدفع بعد الإنجاز وشغل يبيض الوجه.",
]

CONTACT_TEMPLATE_LABELS: Final[List[str]] = ["بحث", "CV", "واجبات", "واجبات", "مشروع"]


def get_contact_templates() -> List[str]:
    """قائمة الرسائل الجاهزة (CONTACT_TEMPLATES_JSON override + CONTACT_PHONE)."""
    raw = (os.getenv("CONTACT_TEMPLATES_JSON") or "").strip()
    templates: List[str]
    if raw:
        try:
            import json as _json
            data = _json.loads(raw)
            if (
                isinstance(data, list)
                and data
                and all(isinstance(x, str) and x.strip() for x in data)
            ):
                templates = [x.strip() for x in data][:8]
            else:
                templates = list(DEFAULT_CONTACT_TEMPLATES)
        except Exception as e:
            logger.warning(f"CONTACT_TEMPLATES_JSON invalid, using defaults: {e}")
            templates = list(DEFAULT_CONTACT_TEMPLATES)
    else:
        templates = list(DEFAULT_CONTACT_TEMPLATES)

    # v14.5.1: fill {phone} placeholder from env.
    phone = (os.getenv("CONTACT_PHONE") or "").strip()
    if not phone and any("{phone}" in t for t in templates):
        logger.warning(
            "CONTACT_PHONE not set in accounts.env — contact templates will "
            "show '—' where a phone number is expected. Add "
            "CONTACT_PHONE=<number> to restore working contact links."
        )

    out: List[str] = []
    for t in templates:
        if "{phone}" in t:
            t = t.replace("{phone}", phone if phone else "—")
        out.append(t)
    return out


def contact_template_labels(count: int) -> List[str]:
    """تسميات أزرار القائمة — افتراضية أو عامة عند تجاوز عدد القوالب."""
    labels = list(CONTACT_TEMPLATE_LABELS)
    out: List[str] = []
    for i in range(max(1, count)):
        out.append(labels[i] if i < len(labels) else f"رسالة {i + 1}")
    return out

# =============================================================================
# Score bar utility
# =============================================================================
def score_bar(score: int, max_score: int = 100, width: int = 10) -> str:
    filled = min(width, round(score / max_score * width))
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}] {score}"

# =============================================================================
# Memory info utility
# =============================================================================
try:
    import psutil
    PSUTIL_AVAILABLE = True
except ImportError:
    PSUTIL_AVAILABLE = False

def get_memory_info() -> Dict[str, Any]:
    if PSUTIL_AVAILABLE:
        try:
            mem = psutil.Process().memory_info()
            return {
                "rss_mb": mem.rss // (1024 * 1024),
                "vms_mb": mem.vms // (1024 * 1024),
                "percent": psutil.Process().memory_percent(),
            }
        except Exception:
            pass
    return {"rss_mb": 0, "vms_mb": 0, "percent": 0.0}

# =============================================================================
# Boot diagnostics
# =============================================================================
# v14.5.1: warn at boot if CONTACT_PHONE is unset — a one-line visibility
# win so operators can't ship a bot whose contact templates are empty
# by accident.
if not (os.getenv("CONTACT_PHONE") or "").strip():
    logger.warning(
        "CONTACT_PHONE not set — contact templates will show placeholder '—'. "
        "Set CONTACT_PHONE=<number> in accounts.env to restore live contact links."
    )

logger.info(
    f"config.py {BOT_VERSION} loaded | Accounts: {len(ACCOUNTS)} | Workers: {CFG.PROCESSING_WORKERS} | "
    f"DB_URL: {'YES' if os.getenv('DATABASE_URL') else 'NO'} | "
    f"DB_SSL: {CFG.DATABASE_SSL or 'default'} | "
    f"INTENT_ENGINE: v14.5.1 (full correction batch)"
)
