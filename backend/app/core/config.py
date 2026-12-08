"""
OpsPilot Enterprise Configuration Settings
"""

import os
from typing import Optional
from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Automatically load .env file from project root
load_dotenv()

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=True, extra="allow")
    
    PROJECT_NAME: str = "OpsPilot Enterprise AI Platform"
    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    
    # Security & Encryption
    SECRET_KEY: str = "opspilot_super_secret_enterprise_jwt_key_change_in_production_32chars"
    APPROVAL_SECRET: str = "opspilot_trusted_approval_boundary_secret_key_32chars"
    ENCRYPTION_KEY: Optional[str] = ""
    ENCRYPTION_PREVIOUS_KEYS: Optional[str] = ""
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60  # Short-lived 60-minute access tokens
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    INVITATION_EXPIRE_HOURS: int = 24
    ALLOW_PUBLIC_INDIVIDUAL_REGISTRATION: bool = False
    APPROVAL_EXPIRE_MINUTES: int = 15  # 15 minutes window
    ALLOWED_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Database
    DATABASE_URL: str = "sqlite+aiosqlite:///./opspilot_system.db"
    OPS_DATABASE_URL: str = "sqlite+aiosqlite:///./operational_data.db"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_SSL_MODE: str = "prefer"

    # GitHub
    GITHUB_TOKEN: Optional[str] = ""
    GITHUB_DEFAULT_OWNER: Optional[str] = ""
    GITHUB_DEFAULT_REPO: Optional[str] = ""
    GITHUB_WEBHOOK_SECRET: Optional[str] = "opspilot_github_webhook_secret_dev"

    # LLM Settings
    LLM_PROVIDER: str = "openai"  # openai, anthropic, mock, ollama
    LLM_MODEL: str = "gpt-4o"
    OPENAI_API_KEY: Optional[str] = ""
    ANTHROPIC_API_KEY: Optional[str] = ""
    OPENROUTER_API_KEY: Optional[str] = ""
    GEMINI_API_KEY: Optional[str] = ""
    GROQ_API_KEY: Optional[str] = ""

    @property
    def is_production(self) -> bool:
        return (self.ENVIRONMENT or "").strip().lower() == "production"

    @property
    def allowed_origins_list(self) -> list[str]:
        origins = [o.strip() for o in (self.ALLOWED_ORIGINS or "").split(",") if o.strip()]
        if self.is_production:
            origins = [o for o in origins if o != "*"]
        return origins or ["http://localhost:5173"]

    def validate_production_security(self) -> None:
        """Fail fast in production if insecure default or weak secrets are configured."""
        if not self.is_production:
            return
        insecure_defaults = {
            "opspilot_super_secret_enterprise_jwt_key_change_in_production_32chars",
            "opspilot_super_secret_enterprise_jwt_key_32chars",
            "opspilot_trusted_approval_boundary_secret_key_32chars",
            "opspilot_github_webhook_secret_dev",
            "changeme",
        }
        for name, val in [
            ("SECRET_KEY", self.SECRET_KEY),
            ("APPROVAL_SECRET", self.APPROVAL_SECRET),
            ("GITHUB_WEBHOOK_SECRET", self.GITHUB_WEBHOOK_SECRET or ""),
            ("ENCRYPTION_KEY", self.ENCRYPTION_KEY or ""),
        ]:
            clean = (val or "").strip()
            if not clean or len(clean) < 32 or clean in insecure_defaults or "change_in_production" in clean or "your_" in clean:
                raise RuntimeError(
                    f"SECURITY_MISCONFIGURATION: {name} must be a unique high-entropy secret (>= 32 chars) in production."
                )

settings = Settings()

