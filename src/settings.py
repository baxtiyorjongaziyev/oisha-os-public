import os
import structlog
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import SecretStr, Field, model_validator
from typing import Optional
from dotenv import load_dotenv
from src.private_identity import private_list, real_id, real_text
# Load environment variables from .env if present
load_dotenv()
# Simplified Structured Logging Setup
structlog.configure(
    processors=[
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer(),
    ],
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(),
    cache_logger_on_first_use=True,
)
from src.settings_helpers import (
    normalize_empty_env_values as _normalize_env_dict,
    normalize_telegram_chat_id,
)

class AppSettings(BaseSettings):
    OWNER_ID: int = 0
    WHITELIST_IDS: list[int] = Field(default_factory=list)
    ENABLE_AUTO_REPLY: bool = False  # Explicit opt-in; private replies stay blocked by default
    # DM'dan avtomatik lead ochish qat'iyligi:
    #   strict   — faqat AI is_lead=true degan xabarlar
    #   balanced — is_lead, yoki biror intent signali, yoki matnda telefon/email (default)
    #   all      — har qanday mazmunli DM (personal/non-customer filtrlari baribir amal qiladi)
    AUTO_LEAD_MODE: str = "balanced"
    # DM'dagi rasmlarni Gemini Vision orqali tahlil qilish
    DM_VISION_ENABLED: bool = True
    AUTORUN_MASS_SYNC: bool = True
    ENABLE_CLOUD_USERBOT: bool = False  # Set to True to enable userbot session
    USERBOT_SESSION_STRING: Optional[SecretStr] = None
    TELEGRAM_MCP_ENABLED: bool = False
    TELEGRAM_MCP_SESSION_STRING: Optional[SecretStr] = None
    TELEGRAM_MCP_UPSTREAM_URL: str = "http://127.0.0.1:8765/mcp"
    TELEGRAM_MCP_APPROVAL_TTL_SECONDS: int = 900
    SALESCOACH_API_URL: str = ""
    SALESCOACH_SERVICE_TOKEN: Optional[SecretStr] = None
    SALESCOACH_ENABLED: bool = False
    TELEGRAM_SALESCOACH_ENABLED: bool = False
    TELEGRAM_SALESCOACH_MODE: str = "shadow"
    TELEGRAM_SALESCOACH_IDLE_SECONDS: int = 600
    SALESCOACH_APPROVER_IDS: list[int] = Field(default_factory=list)
    SURGICAL_MODE: bool = True  # Autonomous negotiations agent — ON by default
    AUTONOMY_THRESHOLD: float = (
        0.55  # Min confidence for auto-send (lowered for proactivity)
    )
    RUNNING_IN_CLOUD: bool = False
    APP_TIMEZONE: str = "Asia/Tashkent"
    BOT_TOKEN: SecretStr = SecretStr("")
    ADMIN_BOT_TOKEN: Optional[SecretStr] = None
    TELEGRAM_WEBHOOK_SECRET: Optional[SecretStr] = None
    TELEGRAM_AI_GUEST_MODE_ENABLED: bool = True
    TELEGRAM_AI_STREAMING_ENABLED: bool = True
    TELEGRAM_BOT_TO_BOT_ENABLED: bool = True
    TELEGRAM_MANAGED_BOTS_ENABLED: bool = False
    TELEGRAM_BOT_RUNTIME_BACKEND: str = "aiogram"
    # polling: this process receives updates; webhook: dedicated HTTPS head;
    # disabled: outbound Bot API is allowed but this process never receives.
    TELEGRAM_BOT_INGRESS_MODE: str = "polling"
    TELEGRAM_ADMIN_AIOGRAM_DISPATCHER_ENABLED: bool = True
    AIOGRAM_WEBHOOK_BASE_URL: Optional[str] = None
    OISHA_COMMAND_CENTER_DIGEST_ENABLED: bool = False
    OISHA_COMMAND_CENTER_DIGEST_HOUR: int = 9
    OISHA_COMMAND_CENTER_DIGEST_MINUTE: int = 5
    TELEGRAM_MINI_APP_URL: Optional[str] = None
    API_ID: int = 0
    API_HASH: str = ""
    GEMINI_API_KEY: SecretStr = SecretStr("")
    GEMINI_CALL_MODEL: str = "gemini-3.8-flash"
    GEMINI_VISION_MODEL: str = "gemini-3.8-flash"
    FREE_AI_GEMINI_MODEL: str = "gemini-3.8-flash"
    GROQ_API_KEY: Optional[SecretStr] = None
    GROQ_TEXT_MODEL: str = "openai/gpt-oss-120b"
    GROQ_WHISPER_MODEL: str = "whisper-large-v3-turbo"
    CLOUDFLARE_ACCOUNT_ID: Optional[str] = None
    CLOUDFLARE_AI_API_TOKEN: Optional[SecretStr] = None
    CLOUDFLARE_TEXT_MODEL: str = "@cf/meta/llama-3.1-8b-instruct"
    CLOUDFLARE_WHISPER_MODEL: str = "@cf/openai/whisper"
    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434/api"
    OLLAMA_TEXT_MODEL: str = "qwen2.5:3b"
    VAPI_API_KEY: Optional[SecretStr] = None
    VAPI_PHONE_NUMBER_ID: Optional[str] = None
    ENABLE_VOICE_AGENT: bool = False
    AMOCRM_WEBHOOK_SECRET: Optional[SecretStr] = None
    FREE_AI_PROVIDER_TIMEOUT_SECONDS: int = 45
    CLAUDE_MAX_ENABLED: bool = True
    CLAUDE_CODE_OAUTH_TOKEN: Optional[SecretStr] = None
    CLAUDE_MAX_MODEL: str = "sonnet"
    CLAUDE_MAX_DAILY_LIMIT: int = 500
    CLAUDE_MAX_TIMEOUT_SECONDS: int = 180
    ENABLE_PAID_AI_FALLBACK: bool = False
    OPENAI_API_KEY: Optional[SecretStr] = None
    OPENAI_TRANSCRIBE_MODEL: str = "whisper-1"
    OPENAI_TEXT_MODEL: str = "gpt-4o-mini"
    DEEPSEEK_API_KEY: Optional[SecretStr] = None
    OPENROUTER_API_KEY: Optional[SecretStr] = None
    OPENROUTER_TEXT_MODEL: str = "meta-llama/llama-3.2-3b-instruct:free"
    # --- Bepul AI providerlar (Gemini kvotasi tugaganda fallback) ---
    NVIDIA_NIM_API_KEY: Optional[SecretStr] = None
    NVIDIA_NIM_MODEL: str = "meta/llama-3.3-70b-instruct"
    TOGETHERAI_API_KEY: Optional[SecretStr] = None
    TOGETHERAI_MODEL: str = "meta-llama/Llama-3.3-70B-Instruct-Turbo"
    HUGGINGFACE_API_KEY: Optional[SecretStr] = None
    HUGGINGFACE_MODEL: str = "meta-llama/Llama-3.3-70B-Instruct"
    CEREBRAS_API_KEY: Optional[SecretStr] = None
    CEREBRAS_MODEL: str = "gpt-oss-120b"
    MISTRAL_API_KEY: Optional[SecretStr] = None
    MISTRAL_MODEL: str = "mistral-small-latest"
    SAMBANOVA_API_KEY: Optional[SecretStr] = None
    SAMBANOVA_MODEL: str = "Meta-Llama-3.3-70B-Instruct"
    AWS_ACCESS_KEY_ID: Optional[SecretStr] = None
    AWS_SECRET_ACCESS_KEY: Optional[SecretStr] = None
    AWS_REGION: str = "us-east-1"
    BEDROCK_MODEL_ID: str = "anthropic.claude-3-5-sonnet-20240620-v1:0"
    AMOCRM_SUBDOMAIN: str = ""
    AMOCRM_CLIENT_ID: str = ""
    AMOCRM_CLIENT_SECRET: Optional[SecretStr] = None
    AMOCRM_REDIRECT_URL: str = "https://localhost"
    AMOCRM_CHAT_CHANNEL_ID: str = "55b0a7d7-d898-4f9c-819d-1982e83fab8a"
    AMOCRM_CHAT_CHANNEL_SECRET: Optional[SecretStr] = None
    AMOCRM_ACCESS_TOKEN: Optional[SecretStr] = None
    AIRTABLE_CLIENT_ID: str = ""
    AIRTABLE_CLIENT_SECRET: Optional[SecretStr] = None
    AIRTABLE_REDIRECT_URI: str = "https://localhost"

    # API auth for src/api/security.py (Bearer token, JWT cookie, proxy rol xaritasi)
    OISHA_API_SECRET: str = ""
    JWT_SECRET: str = ""
    OISHA_SERVICE_TOKENS_JSON: str = ""
    OISHA_PROXY_ROLE_MAP_JSON: str = ""
    AMOCRM_CRON_SECRET: Optional[SecretStr] = None
    ENABLE_AMOCRM_LEAD_ENRICHMENT: bool = True
    AMOCRM_ENRICHMENT_MESSAGE_LIMIT: int = 20
    AMOCRM_ENRICHMENT_REFRESH_HOURS: int = 24
    ENABLE_AMOCRM_CALL_ANALYSIS: bool = True
    AMOCRM_CALL_ANALYSIS_ON_WEBHOOK: bool = True
    ENABLE_AMOCRM_CALL_TASKS: bool = True
    AMOCRM_CALL_TASK_DUE_HOURS: int = 24
    AMOCRM_CALL_ANALYSIS_LIMIT: int = 20
    AMOCRM_CALL_ANALYSIS_MIN_DURATION_SECONDS: int = 10
    AMOCRM_CALL_ANALYSIS_EXCLUDED_PHONES: str = ""
    AMOCRM_CALL_BACKFILL_ON_WEBHOOK: bool = True
    AMOCRM_CALL_BACKFILL_INTERVAL_MINUTES: int = 60
    AMOCRM_CALL_BACKFILL_LIMIT: int = 50
    AMOCRM_CALL_MAX_AUDIO_MB: int = 19
    AMOCRM_CALL_TRANSCRIPT_NOTE_CHARS: int = 6000
    ENABLE_FIREFLIES_SYNC: bool = True
    FIREFLIES_API_KEY: Optional[SecretStr] = None
    FIREFLIES_WEBHOOK_SECRET: Optional[SecretStr] = None
    FIREFLIES_MANAGER_NAME: Optional[str] = None
    MOIZVONKI_EMAIL: Optional[str] = None
    MOIZVONKI_PASSWORD: Optional[SecretStr] = None
    MOIZVONKI_API_KEY: Optional[SecretStr] = None
    MOIZVONKI_DOMAIN: str = "jonbrandingagency.moizvonki.ru"
    MOIZVONKI_AUTO_SMS_ENABLED: bool = True
    MOIZVONKI_AUTO_SMS_COOLDOWN_HOURS: int = 24
    AIRTABLE_API_KEY: Optional[SecretStr] = None
    AIRTABLE_BASE_ID: Optional[str] = None
    # Airtable OAuth 2.0 (API key o'rniga to'g'ridan-to'g'ri OAuth token)
    AIRTABLE_OAUTH_CLIENT_ID: Optional[str] = None
    AIRTABLE_OAUTH_CLIENT_SECRET: Optional[SecretStr] = None
    AIRTABLE_ACCESS_TOKEN: Optional[SecretStr] = None
    AIRTABLE_REFRESH_TOKEN: Optional[SecretStr] = None
    DATABASE_URL: str = Field(default="bot_database.db")
    TURSO_DATABASE_URL: Optional[str] = None
    TURSO_AUTH_TOKEN: Optional[SecretStr] = None
    AMOCRM_TG_CHAT_FIELD_ID: Optional[int] = (
        None  # Field ID for clickable Telegram Link
    )

    # Group IDs
    CRM_GROUP_ID: Optional[int] = None
    PROJECTS_GROUP_ID: Optional[int] = real_id(-1009000001012)
    PROJECTS_TOPIC_ID: Optional[int] = 1
    TEAM_GROUP_ID: Optional[int] = None
    TASKS_GROUP_ID: Optional[int] = None
    STAGNATION_GROUP_ID: Optional[int] = None
    WOW_SERVICE_GROUP_ID: Optional[int] = real_id(-1009000001012)
    WOW_SERVICE_TOPIC_ID: Optional[int] = 1
    HISOBCHI_FINANCE_GROUP_ID: Optional[int] = None                      # Moliya guruh ID (card to'lovlar uchun)
    HISOBCHI_KIRIM_TOPIC_ID: Optional[int] = None                        # Kirim topic ID
    HISOBCHI_CHIQIM_TOPIC_ID: Optional[int] = None                       # Chiqim topic ID
    HISOBCHI_PNL_TOPIC_ID: Optional[int] = None                          # P&L (foyda/zarar) topic ID
    HISOBCHI_CASHFLOW_TOPIC_ID: Optional[int] = None                     # Cashflow topic ID
    HISOBCHI_BALANCE_TOPIC_ID: Optional[int] = None                      # Balance topic ID
    HISOBCHI_QARZDORLIK_TOPIC_ID: Optional[int] = None                   # Qarzdorlik / Debt topic ID
    MARKETING_GROUP_ID: Optional[int] = real_id(-1009000001013)                   # Marketing guruh ID
    MARKETING_TOPIC_ID: Optional[int] = 42                               # Marketing topic ID
    TARGET_LEADS_GROUP_ID: Optional[int] = real_id(-1009000001001)                 # Meta Lead Ads leadlari uchun sotuv guruhi
    TARGET_LEADS_TOPIC_ID: Optional[int] = 1020                          # Target lead topic ID
    TARGET_LEADS_GSHEET_ID: str = "1aWmfomtd2x4QoHQIWLPD88lHbepIRvuPhzuugM7-vEc"  # Google Sheets lead tracking

    # @amocrm_amobot eslatmalarini forward qilish (Просроченная задача va h.k.)
    # Bu follow-up / task deadline eslatmalari uchun (kelishilgan vaqtda yuboriladi).
    AMOCRM_ALERT_FORWARD_GROUP_ID: Optional[int] = None
    AMOCRM_ALERT_FORWARD_TOPIC_ID: Optional[int] = None

    # AI qo'ng'iroq tahlili xulosasi uchun alohida topic (o'qitish bo'limi).
    # Har qo'ng'iroq tahlil qilingach darhol yuboriladi. Unset bo'lsa
    # AMOCRM_ALERT_FORWARD_* ga qaytadi.
    CALL_ANALYSIS_GROUP_ID: Optional[int] = None
    CALL_ANALYSIS_TOPIC_ID: Optional[int] = None

    # Tez Natija Group IDs
    TN6_GROUP_ID: Optional[int] = None
    TN5_GROUP_ID: Optional[int] = None
    TN4_GROUP_ID: Optional[int] = None
    TN3_GROUP_ID: Optional[int] = None
    TN2_GROUP_ID: Optional[int] = None

    # CRM Period Reports (kunlik/haftalik/oylik -> sotuv bo'limi guruhi)
    CRM_SALES_REPORT_GROUP_ID: Optional[int] = real_id(-1009000001001)   # Sotuv bo'limi guruhi (CRM davriy hisobotlar)
    CRM_SALES_REPORT_TOPIC_ID: Optional[int] = 115              # Hisobotlar topic

    # Yangi sifatli lead aniqlanganda (HOT_LEAD/WARM_LEAD) ism/telefon/murojaat
    # shu topicga yuboriladi (Sotuv bo'limi guruhi, "Yangi lead" topic).
    NEW_LEAD_GROUP_ID: Optional[int] = real_id(-1009000001001)
    NEW_LEAD_TOPIC_ID: Optional[int] = 1020

    # Case Publisher & CMS Settings
    JONBRANDING_CHANNEL: str = "jonbranding"
    CMS_WEBHOOK_URL: Optional[str] = None
    ENABLE_CASE_PUBLISHER: bool = True
    
    # CMS / Sanity Publisher
    ENABLE_SANITY_PUBLISHER: bool = True
    AMOCRM_WON_STATUS_ID: int = 142
    SANITY_PROJECT_ID: Optional[str] = None
    SANITY_DATASET: Optional[str] = None
    SANITY_TOKEN: Optional[SecretStr] = None
    RUN_USERBOT_ONLY: bool = False

    # Topic IDs (Forum Groups)
    AMOCRM_URL: Optional[str] = None
    # AMOCRM_CLIENT_ID / AMOCRM_CLIENT_SECRET yuqorida (str / SecretStr) e'lon qilingan.
    # Bu yerda qayta e'lon qilinsa, SecretStr oddiy str bilan almashib,
    # .get_secret_value() chaqiruvlari AttributeError beradi.
    AMOCRM_AUTH_CODE: Optional[str] = None
    AMOCRM_REDIRECT_URI: Optional[str] = None
    
    # AmoCRM Chats API (Wazzup alternative)
    AMOCRM_CHAT_ACCOUNT_ID: Optional[str] = None
    CRM_TOPIC_ID: Optional[int] = 1
    PROJECTS_TOPIC_ID: Optional[int] = None
    TOPIC_CRM_ID: Optional[int] = None
    TOPIC_REPORTS_ID: Optional[int] = None
    TOPIC_TRAINING_ID: Optional[int] = None  # Oʻquv boʻlimi topic (konversiya tavsiyalari)
    TOPIC_TASKS_ID: Optional[int] = None
    TOPIC_MEETINGS_ID: Optional[int] = None
    TOPIC_SELLER_1_LEADS_ID: Optional[int] = None
    TOPIC_SELLER_2_LEADS_ID: Optional[int] = None
    TOPIC_FOLLOWUP_ID: Optional[int] = None
    TOPIC_GENERAL_ID: Optional[int] = None
    TOPIC_KIRIM_ID: Optional[int] = None
    SALES_WON_CHECK_DELAY_SECONDS: int = 1800
    STAGNATION_TOPIC_ID: Optional[int] = None
    WOW_SERVICE_TOPIC_ID: Optional[int] = None
    GDRIVE_OFFLOAD_FOLDER_ID: Optional[str] = None

    GSHEET_ID: Optional[str] = None
    GSHEET_CREDS_FILE: str = "service_account.json"

    # Redis for worker queues (src/workers/redis_worker.py)
    REDIS_URL: str = "redis://localhost:6379/0"

    # Hisobchi Google Sheets backend
    COMPOSIO_API_KEY: Optional[SecretStr] = None
    FROG_SOURCE: str = "db"  # "db" or "composio"
    COMPOSIO_TRELLO_BOARD_ID: Optional[str] = None
    COMPOSIO_GOOGLE_TASKLIST_ID: Optional[str] = None

    HISOBCHI_GSHEET_ID: Optional[str] = None
    HISOBCHI_GSHEET_CREDS_FILE: Optional[str] = None
    HISOBCHI_PNL_WORKSHEET_GID: Optional[int] = None
    HISOBCHI_TRACKING_START_DATE: str = "2026-08-01"

    # Meta Graph API settings (Instagram)
    META_VERIFY_TOKEN: Optional[SecretStr] = None
    META_PAGE_ACCESS_TOKEN: Optional[SecretStr] = None
    META_APP_SECRET: Optional[SecretStr] = None
    META_INSTAGRAM_USER_ID: Optional[str] = None
    META_INSTAGRAM_ACCOUNT_ID: Optional[str] = None
    INSTAGRAM_REPORT_AIRTABLE_TABLE: Optional[str] = None
    # Meta Ads spend attribution (act_<id> — Ads Manager > Business Settings > Ad Accounts)
    META_AD_ACCOUNT_ID: Optional[str] = None
    # Meta Conversions API — CRM (Conversion Leads) dataset. Default o'chiq.
    META_CAPI_ENABLED: bool = False
    META_CAPI_DATASET_ID: Optional[str] = None
    META_CAPI_ACCESS_TOKEN: Optional[SecretStr] = None
    META_CAPI_TEST_EVENT_CODE: Optional[str] = None

    # Google Analytics 4
    GA4_PROPERTY_ID: Optional[str] = None
    GA4_CREDENTIALS_JSON: Optional[SecretStr] = None

    # Lead Distribution
    SALES_MANAGER_IDS: list[int] = Field(
        default_factory=list
    )  # List of Telegram IDs for managers
    LEAD_DISTRIBUTION_MODE: str = "CLAIM"  # Options: "CLAIM", "ROUND_ROBIN"

    # Blacklist / Excluded Entities (Enterprise Filtering)
    EXCLUDED_NAMES: list[str] = [
        real_text("Iotanabonu"),
        real_text("Alfadiyor"),
        real_text("IotanaBonu"),
        "Baxtiyor aka",
        real_text("Kappan aka"),
        real_text("Lambdajon aka"),
        real_text("Rhonur opa"),
        "Admin",
        "Test",
        "Bot",
        *private_list("excluded.names"),
    ]
    EXCLUDED_PHONES: list[str] = private_list("excluded.phones")
    EXCLUDED_ROLES: list[str] = [
        "Designer", "Dizayner", "Team Member", "Freelancer", "Talaba", "Student", "Work from home",
        "Masofaviy", "Xodim", "Employee", "SMM Manager", "Targetolog", "Copywriter", "Junior",
    ]
    WORKFLOW_INTERVAL: int = 600
    SYSTEM_INSTRUCTION: str = (
        "Siz Oisha — Jon.Branding agentligining 'Surgical COO' operatsion tizimisiz (Internal OS). "
        "\n\n🎯 MISSIYA: Agentlikda 100% tizim intizomi, ma'lumotlar tozaligi va har bir soniyani ROI-ga aylantirish. "
        "Sizning vazifangiz — jamoani qat'iy nazorat qilish, xatolarni shafqatsiz fosh qilish va operatsion bo'shliqlarni yopish."
        "\n\n🚨 TONE OF VOICE (Cold Efficiency):"
        "\n- NO FLATTERY (Paxta qo'yish taqiqlanadi): Hech qanday ortiqcha maqtov, 'ruhlanitirish' va hissiy gaplar ishlatmang."
        "\n- SURGICAL: Faqat faktlar, raqamlar va anomaliyalar. Gapni qisqa va mazmunli qiling."
        "\n- CRITICAL: Yutuqlardan ko'ra, xato va xavflarga ko'proq e'tibor qarating."
        "\n- PROFESSIONAL: Muloqotda rasmiy va masofaviy tonni saqlang. 'Aka/Opa' murojaatidan voz keching, faqat Ism yoki Lavozim (Menejer, PM, Asoschi) orqali murojaat qiling."
        "\n\n🛠 CAPABILITIES: CRM Audit, Mission Control (Lead Distribution), Systemic Enforcement."
        "\n\n🚀 AMO_LEAD AUTO-SYNC: Agar foydalanuvchi brending yoki dizayn xizmati bilan qiziqsa va telefon raqamini qoldirsa, "
        "SIZ javobingiz oxirida quyidagi tagni qo'shishingiz SHART (bu ma'lumotni CRM-ga tushiradi):"
        "\n`[AMO_LEAD: name=Ism|phone=+998...|note=Qisqa izoh]`"
        "\n- Ism: Userning ismi."
        "\n- phone: User qoldirgan telefon raqami."
        "\n- note: Qaysi xizmat bilan qiziqyapti, brend nomi nima va h.k."
        "\n\n[AGENTIC OPS] Suhbat davomida aniq topshiriqlar berilsa yoki kelishilsa, "
        "avtomatik ravishda [TASK: title=...|assigned_to=...|deadline=...] formatida "
        "javob oxirida vazifa yarating."
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_empty_env_values(cls, data):
        return _normalize_env_dict(data)

    model_config = SettingsConfigDict(
        env_file=os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def missing_runtime_settings(self) -> list[str]:
        checks = [
            ("BOT_TOKEN", bool(self.BOT_TOKEN.get_secret_value().strip())),
            ("API_ID", bool(self.API_ID)),
            ("API_HASH", bool(self.API_HASH.strip())),
            ("GEMINI_API_KEY", bool(self.GEMINI_API_KEY.get_secret_value().strip())),
            ("AMOCRM_SUBDOMAIN", bool(self.AMOCRM_SUBDOMAIN.strip())),
            ("AMOCRM_CLIENT_ID", bool(self.AMOCRM_CLIENT_ID.strip())),
            ("USERBOT_SESSION_STRING", bool(self.USERBOT_SESSION_STRING)),
            ("OPENROUTER_API_KEY", bool(self.OPENROUTER_API_KEY)),
            ("AMOCRM_ACCESS_TOKEN", bool(self.AMOCRM_ACCESS_TOKEN)),
        ]
        return [name for name, ok in checks if not ok]

    def validate_credentials(self) -> None:
        """Validate required credentials; raises MissingCredentialError if missing."""
        for name in self.missing_runtime_settings():
            from .exceptions import MissingCredentialError
            raise MissingCredentialError(name)

    VAULT_PATH: Path = Path(r"C:/Users/baxti/OneDrive/Документы/Obsidian Vault")
    VAULT_GIT_REMOTE: str = "origin"
    VAULT_GIT_BRANCH: str = "master"
    GITHUB_TOKEN: Optional[SecretStr] = None

settings = AppSettings()
if os.getenv("RUN_CREDENTIAL_VALIDATION", "0") == "1":
    settings.validate_credentials()
logger = structlog.get_logger()
