import os
from pathlib import Path
from typing import Optional
from dotenv import load_dotenv

# Ensure .env is explicitly loaded from project root if present
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(_PROJECT_ROOT / ".env", override=False)

class Settings:
    @staticmethod
    def _normalize_database_url(url: str) -> str:
        """Normalizes postgres:// and postgresql:// URLs to postgresql+psycopg2://."""
        if not url:
            return url
        trimmed = url.strip()
        if trimmed.startswith("postgres://"):
            return trimmed.replace("postgres://", "postgresql+psycopg2://", 1)
        if trimmed.startswith("postgresql://") and not trimmed.startswith("postgresql+"):
            return trimmed.replace("postgresql://", "postgresql+psycopg2://", 1)
        return trimmed

    def __init__(self):
        # Base directories
        self.PROJECT_ROOT = _PROJECT_ROOT
        self.BACKEND_DIR = Path(__file__).resolve().parent.parent
        env_frontend = os.getenv("FRONTEND_DIR", "").strip()
        frontend_candidates = [
            Path(env_frontend) if env_frontend else None,
            self.PROJECT_ROOT / "frontend",
            Path.cwd() / "frontend",
            self.BACKEND_DIR / "frontend",
        ]
        self.FRONTEND_DIR = next(
            (p for p in frontend_candidates if p is not None and (p / "login.html").exists()),
            self.PROJECT_ROOT / "frontend",
        )

        # Environment
        self.APP_ENV = os.getenv("APP_ENV", "development")
        self.HOST = os.getenv("HOST", "127.0.0.1")
        self.PORT = int(os.getenv("PORT", "8000"))
        self.BASE_URL = os.getenv("BASE_URL", f"http://{self.HOST}:{self.PORT}")

        # Database
        default_db_path = self.PROJECT_ROOT / "storage" / "lexflow.db"
        raw_db_url = os.getenv("DATABASE_URL", f"sqlite:///{default_db_path.as_posix()}")
        self.DATABASE_URL = self._normalize_database_url(raw_db_url)

        # Storage
        storage_base = os.getenv("STORAGE_BASE_DIR", str(self.PROJECT_ROOT / "storage"))
        self.STORAGE_BASE_DIR = Path(storage_base).resolve()
        self.UPLOADS_DIR = self.STORAGE_BASE_DIR / "uploads"
        self.SPLIT_DIR = self.STORAGE_BASE_DIR / "split_cases"
        self.TEMP_DIR = self.STORAGE_BASE_DIR / "temp"
        self.MESSAGING_UPLOADS_DIR = self.STORAGE_BASE_DIR / "messaging_uploads"

        # Ensure storage dirs exist
        for d in [self.STORAGE_BASE_DIR, self.UPLOADS_DIR, self.SPLIT_DIR, self.TEMP_DIR, self.MESSAGING_UPLOADS_DIR]:
            d.mkdir(parents=True, exist_ok=True)

        # AWS S3 Storage Configuration (ap-south-2 Hyderabad)
        self.AWS_REGION = os.getenv("AWS_REGION", "ap-south-2")
        self.AWS_S3_BUCKET = os.getenv("AWS_S3_BUCKET", "lexflow-ggs-associates-documents-090369079963-ap-south-2-an")
        self.AWS_PROFILE = os.getenv("AWS_PROFILE") or None
        self.AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID") or None
        self.AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY") or None
        self.AWS_SESSION_TOKEN = os.getenv("AWS_SESSION_TOKEN") or None
        self.S3_PRESIGNED_EXPIRY_SECONDS = int(os.getenv("S3_PRESIGNED_EXPIRY_SECONDS", "3600"))

        # OCR & Detection
        self.TESSERACT_CMD = os.getenv("TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        self.OCR_THRESHOLD_CHARS = int(os.getenv("OCR_THRESHOLD_CHARS", "50"))
        self.OCR_DPI = int(os.getenv("OCR_DPI", "150"))

        # Security & Expiration
        self.SECRET_KEY = os.getenv("SECRET_KEY", "lexflow-dev-secret-key-32-chars-minimum-length-needed")
        self.DEFAULT_TOKEN_EXPIRY_HOURS = int(os.getenv("DEFAULT_TOKEN_EXPIRY_HOURS", "72"))
        self.JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
        self.JWT_EXPIRY_HOURS = int(os.getenv("JWT_EXPIRY_HOURS", "24"))

        # Role-based Account Initialization (Configurable for Production)
        self._admin_username = os.getenv("ADMIN_DEFAULT_USERNAME", "admin")
        self._admin_password = os.getenv("ADMIN_DEFAULT_PASSWORD", "admin123")
        self._bank_username = os.getenv("BANK_DEFAULT_USERNAME", "bank")
        self._bank_password = os.getenv("BANK_DEFAULT_PASSWORD", "bank123")

        # Upload & Processing Limits
        self.MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500"))
        self.MAX_PAGES_LIMIT = int(os.getenv("MAX_PAGES_LIMIT", "5000"))

        # Messaging Providers: Brevo (Email)
        self._brevo_api_key = os.getenv("BREVO_API_KEY", "")
        self._brevo_sender_email = os.getenv("BREVO_SENDER_EMAIL", "notifications@lexflow.legal")
        self._brevo_sender_name = os.getenv("BREVO_SENDER_NAME", "LexFlow Legal Office")
        self._brevo_reply_to_email = os.getenv("BREVO_REPLY_TO_EMAIL", "")
        self._brevo_reply_to_name = os.getenv("BREVO_REPLY_TO_NAME", "")
        self._public_base_url = os.getenv("PUBLIC_BASE_URL", "https://lexflow-backend-m6wt.onrender.com").strip().rstrip("/")
        self.LEGAL_FIRM_NAME = os.getenv("LEGAL_FIRM_NAME", "GGS Associates")
        self.LEGAL_FIRM_ADDRESS = os.getenv("LEGAL_FIRM_ADDRESS", "Chambers of GGS Associates, High Court Complex")
        self.BREVO_WEBHOOK_SECRET = os.getenv("BREVO_WEBHOOK_SECRET", "")
        self.EMAIL_MAX_ATTACHMENT_SIZE_MB = int(os.getenv("EMAIL_MAX_ATTACHMENT_SIZE_MB", "10"))
        self.REQUIRE_CASE_PDF_DELIVERY = os.getenv("REQUIRE_CASE_PDF_DELIVERY", "false").lower() in ("true", "1", "yes")
        self.DISPLAY_TIMEZONE = os.getenv("DISPLAY_TIMEZONE", "Asia/Kolkata")

        # Messaging Providers: Twilio (WhatsApp)
        self.TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
        self.TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
        self.TWILIO_WHATSAPP_FROM = os.getenv("TWILIO_WHATSAPP_FROM", "+14155238886")
        self.DEFAULT_COUNTRY_CODE = os.getenv("DEFAULT_COUNTRY_CODE", "+91")

        # Background Worker Tuning
        self.MESSAGING_BATCH_SIZE = int(os.getenv("MESSAGING_BATCH_SIZE", "25"))
        self.MESSAGING_BATCH_DELAY_SECONDS = float(os.getenv("MESSAGING_BATCH_DELAY_SECONDS", "0.2"))

        # S3 Quota override
        self._s3_quota_override: Optional[int] = None

    def reload_env(self):
        """Forces reloading of .env into os.environ."""
        load_dotenv(self.PROJECT_ROOT / ".env", override=False)
        if "DATABASE_URL" in os.environ:
            self.DATABASE_URL = self._normalize_database_url(os.environ["DATABASE_URL"])
        if "PUBLIC_BASE_URL" in os.environ:
            self._public_base_url = os.environ["PUBLIC_BASE_URL"].strip().rstrip("/")

    @property
    def ADMIN_DEFAULT_USERNAME(self) -> str:
        return os.getenv("ADMIN_DEFAULT_USERNAME", getattr(self, "_admin_username", "admin"))

    @ADMIN_DEFAULT_USERNAME.setter
    def ADMIN_DEFAULT_USERNAME(self, val: str):
        self._admin_username = val

    @property
    def ADMIN_DEFAULT_PASSWORD(self) -> str:
        return os.getenv("ADMIN_DEFAULT_PASSWORD", getattr(self, "_admin_password", "admin123"))

    @ADMIN_DEFAULT_PASSWORD.setter
    def ADMIN_DEFAULT_PASSWORD(self, val: str):
        self._admin_password = val

    @property
    def BANK_DEFAULT_USERNAME(self) -> str:
        return os.getenv("BANK_DEFAULT_USERNAME", getattr(self, "_bank_username", "bank"))

    @BANK_DEFAULT_USERNAME.setter
    def BANK_DEFAULT_USERNAME(self, val: str):
        self._bank_username = val

    @property
    def BANK_DEFAULT_PASSWORD(self) -> str:
        return os.getenv("BANK_DEFAULT_PASSWORD", getattr(self, "_bank_password", "bank123"))

    @BANK_DEFAULT_PASSWORD.setter
    def BANK_DEFAULT_PASSWORD(self, val: str):
        self._bank_password = val

    @property
    def BREVO_API_KEY(self) -> str:
        return os.getenv("BREVO_API_KEY", getattr(self, "_brevo_api_key", ""))

    @BREVO_API_KEY.setter
    def BREVO_API_KEY(self, value: str):
        self._brevo_api_key = value

    @property
    def BREVO_SENDER_EMAIL(self) -> str:
        return os.getenv("BREVO_SENDER_EMAIL", getattr(self, "_brevo_sender_email", "notifications@lexflow.legal"))

    @BREVO_SENDER_EMAIL.setter
    def BREVO_SENDER_EMAIL(self, value: str):
        self._brevo_sender_email = value

    @property
    def BREVO_SENDER_NAME(self) -> str:
        return os.getenv("BREVO_SENDER_NAME", getattr(self, "_brevo_sender_name", "LexFlow Legal Office"))

    @BREVO_SENDER_NAME.setter
    def BREVO_SENDER_NAME(self, value: str):
        self._brevo_sender_name = value

    @property
    def BREVO_REPLY_TO_EMAIL(self) -> str:
        return os.getenv("BREVO_REPLY_TO_EMAIL", getattr(self, "_brevo_reply_to_email", ""))

    @BREVO_REPLY_TO_EMAIL.setter
    def BREVO_REPLY_TO_EMAIL(self, value: str):
        self._brevo_reply_to_email = value

    @property
    def BREVO_REPLY_TO_NAME(self) -> str:
        return os.getenv("BREVO_REPLY_TO_NAME", getattr(self, "_brevo_reply_to_name", ""))

    @BREVO_REPLY_TO_NAME.setter
    def BREVO_REPLY_TO_NAME(self, value: str):
        self._brevo_reply_to_name = value

    @property
    def PUBLIC_BASE_URL(self) -> str:
        raw = os.getenv("PUBLIC_BASE_URL") or getattr(self, "_public_base_url", None) or os.getenv("RENDER_EXTERNAL_URL") or "https://lexflow-backend-m6wt.onrender.com"
        return str(raw).strip().rstrip("/")

    @PUBLIC_BASE_URL.setter
    def PUBLIC_BASE_URL(self, value: str):
        self._public_base_url = (value or "").strip().rstrip("/")

    @property
    def S3_STORAGE_QUOTA_BYTES(self) -> Optional[int]:
        if self._s3_quota_override is not None:
            return self._s3_quota_override
        quota_env = os.getenv("S3_STORAGE_QUOTA_BYTES")
        return int(quota_env) if quota_env and quota_env.isdigit() else None

    @S3_STORAGE_QUOTA_BYTES.setter
    def S3_STORAGE_QUOTA_BYTES(self, value: Optional[int]):
        self._s3_quota_override = value

    @S3_STORAGE_QUOTA_BYTES.deleter
    def S3_STORAGE_QUOTA_BYTES(self):
        self._s3_quota_override = None

settings = Settings()
