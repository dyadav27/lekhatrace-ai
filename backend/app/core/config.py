"""Application configuration via environment variables and .env files."""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_PRODUCTION_SECRETS = {
    "",
    "CHANGE_ME",
    "dev-secret-change-in-production",
    "change-me-to-a-long-random-secret",
}


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    app_name: str = Field(default="LEKHATRACE AI", validation_alias="APP_NAME")
    app_env: str = Field(default="development", validation_alias="APP_ENV")
    database_url: str = Field(default="sqlite:///./lekhat_trace.db", validation_alias="DATABASE_URL")
    jwt_secret_key: str = Field(
        default="dev-secret-change-in-production",
        validation_alias=AliasChoices("JWT_SECRET_KEY", "SECRET_KEY"),
    )
    access_token_expire_minutes: int = Field(default=30, validation_alias="ACCESS_TOKEN_EXPIRE_MINUTES")
    ai_mode: Literal["demo", "auto", "gemini"] = Field(default="demo", validation_alias="AI_MODE")
    gemini_api_key: str = Field(default="", validation_alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-2.5-flash", validation_alias="GEMINI_MODEL")
    gemini_input_mode: Literal["text", "vision"] = Field(default="text", validation_alias="GEMINI_INPUT_MODE")
    gemini_max_vision_pages: int = Field(default=5, ge=1, le=10, validation_alias="GEMINI_MAX_VISION_PAGES")
    ocr_engine: Literal["tesseract", "disabled"] = Field(default="tesseract", validation_alias="OCR_ENGINE")
    tesseract_cmd: str = Field(default="tesseract", validation_alias="TESSERACT_CMD")
    invoice_processing_timeout_seconds: int = Field(default=90, ge=1, le=600, validation_alias="INVOICE_PROCESSING_TIMEOUT_SECONDS")
    upload_dir: str = Field(default="./uploads", validation_alias="UPLOAD_DIR")
    max_upload_file_size_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1,
        le=100 * 1024 * 1024,
        validation_alias="MAX_UPLOAD_FILE_SIZE_BYTES",
    )
    max_bank_statement_size_bytes: int = Field(default=10 * 1024 * 1024, ge=1, le=100 * 1024 * 1024, validation_alias="MAX_BANK_STATEMENT_SIZE_BYTES")
    max_bank_statement_rows: int = Field(default=10_000, ge=1, le=100_000, validation_alias="MAX_BANK_STATEMENT_ROWS")
    max_bank_statement_field_bytes: int = Field(default=8_192, ge=128, le=65_536, validation_alias="MAX_BANK_STATEMENT_FIELD_BYTES")
    max_pdf_pages: int = Field(default=500, ge=1, le=5000, validation_alias="MAX_PDF_PAGES")
    pdf_parse_timeout_seconds: float = Field(default=10.0, gt=0, le=120, validation_alias="PDF_PARSE_TIMEOUT_SECONDS")
    parser_cpu_limit_seconds: int = Field(default=5, ge=1, le=120, validation_alias="PARSER_CPU_LIMIT_SECONDS")
    parser_memory_limit_bytes: int = Field(default=512 * 1024 * 1024, ge=64 * 1024 * 1024, le=4 * 1024 * 1024 * 1024, validation_alias="PARSER_MEMORY_LIMIT_BYTES")
    max_concurrent_parsers: int = Field(default=2, ge=1, le=32, validation_alias="MAX_CONCURRENT_PARSERS")
    max_concurrent_uploads: int = Field(default=4, ge=1, le=64, validation_alias="MAX_CONCURRENT_UPLOADS")
    company_storage_quota_bytes: int = Field(default=1024 * 1024 * 1024, ge=1, validation_alias="COMPANY_STORAGE_QUOTA_BYTES")
    max_image_width: int = Field(default=12000, ge=1, le=50000, validation_alias="MAX_IMAGE_WIDTH")
    max_image_height: int = Field(default=12000, ge=1, le=50000, validation_alias="MAX_IMAGE_HEIGHT")
    enable_demo_seed: bool = Field(
        default=True,
        validation_alias=AliasChoices("ENABLE_DEMO_SEED", "SEED_DEMO_DATA"),
    )
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        validation_alias="CORS_ORIGINS",
    )

    @field_validator("database_url", mode="before")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        """Normalize postgres:// and postgresql:// URLs to use psycopg3 driver."""
        if not isinstance(value, str):
            return value
        url = value.strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url

    @field_validator("ai_mode", mode="before")
    @classmethod
    def normalize_ai_mode(cls, value: str) -> str:
        """Normalize AI mode string to lowercase."""
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @model_validator(mode="after")
    def validate_production_secret(self) -> "Settings":
        """Reject empty, short, or placeholder JWT secrets when running in production."""
        if self.app_env.strip().lower() == "production":
            secret = self.jwt_secret_key.strip()
            if not secret or len(secret) < 32 or secret in INSECURE_PRODUCTION_SECRETS:
                raise ValueError(
                    "JWT_SECRET_KEY must be at least 32 characters and not a placeholder value in production."
                )
        return self

    @property
    def secret_key(self) -> str:
        """Compatibility alias for jwt_secret_key."""
        return self.jwt_secret_key

    @property
    def seed_demo_data(self) -> bool:
        """Compatibility alias for enable_demo_seed."""
        return self.enable_demo_seed

    @property
    def effective_ai_mode(self) -> Literal["gemini", "deterministic_demo"]:
        """Return 'gemini' only when explicitly enabled or auto with an API key."""
        if self.ai_mode == "gemini" or (self.ai_mode == "auto" and bool(self.gemini_api_key.strip())):
            return "gemini"
        return "deterministic_demo"

    @property
    def cors_origins_list(self) -> list[str]:
        """Return parsed list of allowed CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_sqlite(self) -> bool:
        """Return True if configured database uses SQLite."""
        return self.database_url.startswith("sqlite")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


settings = get_settings()
