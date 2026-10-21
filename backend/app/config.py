import os
from pathlib import Path

class Settings:
    def __init__(self):
        # Base directories
        self.PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
        self.BACKEND_DIR = Path(__file__).resolve().parent.parent
        self.FRONTEND_DIR = self.PROJECT_ROOT / "frontend"

        # Environment
        self.APP_ENV = os.getenv("APP_ENV", "development")
        self.HOST = os.getenv("HOST", "127.0.0.1")
        self.PORT = int(os.getenv("PORT", "8000"))
        self.BASE_URL = os.getenv("BASE_URL", f"http://{self.HOST}:{self.PORT}")

        # Database
        default_db_path = self.PROJECT_ROOT / "storage" / "lexflow.db"
        self.DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{default_db_path.as_posix()}")

        # Storage
        storage_base = os.getenv("STORAGE_BASE_DIR", str(self.PROJECT_ROOT / "storage"))
        self.STORAGE_BASE_DIR = Path(storage_base).resolve()
        self.UPLOADS_DIR = self.STORAGE_BASE_DIR / "uploads"
        self.SPLIT_DIR = self.STORAGE_BASE_DIR / "split_cases"
        self.TEMP_DIR = self.STORAGE_BASE_DIR / "temp"

        # Ensure storage dirs exist
        for d in [self.STORAGE_BASE_DIR, self.UPLOADS_DIR, self.SPLIT_DIR, self.TEMP_DIR]:
            d.mkdir(parents=True, exist_ok=True)

        # OCR & Detection
        self.TESSERACT_CMD = os.getenv("TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        self.OCR_THRESHOLD_CHARS = int(os.getenv("OCR_THRESHOLD_CHARS", "50"))
        self.OCR_DPI = int(os.getenv("OCR_DPI", "150"))

        # Security & Expiration
        self.SECRET_KEY = os.getenv("SECRET_KEY", "lexflow-dev-secret-key-32-chars-minimum-length-needed")
        self.DEFAULT_TOKEN_EXPIRY_HOURS = int(os.getenv("DEFAULT_TOKEN_EXPIRY_HOURS", "72"))

        # Upload & Processing Limits
        self.MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "500"))
        self.MAX_PAGES_LIMIT = int(os.getenv("MAX_PAGES_LIMIT", "5000"))

settings = Settings()
