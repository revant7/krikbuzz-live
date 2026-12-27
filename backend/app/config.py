import os


DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./krikbuzz.db"


class Settings:
    def __init__(self) -> None:
        # PostgreSQL example: postgresql+asyncpg://user:password@localhost:5432/krikbuzz
        self.database_url = os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)
        self.jwt_secret = os.getenv("JWT_SECRET", "local-development-secret-change-me")
        self.jwt_algorithm = os.getenv("JWT_ALGORITHM", "HS256")
        self.access_token_minutes = int(os.getenv("ACCESS_TOKEN_MINUTES", "60"))
        self.redis_url = os.getenv("REDIS_URL")
        self.admin_email = os.getenv("ADMIN_EMAIL", "admin@krikbuzz.local").strip().lower()
        self.admin_password = os.getenv("ADMIN_PASSWORD", "AdminPass123!")

    @property
    def llm_api_key(self) -> str | None:
        return os.getenv("LLM_API_KEY", "").strip() or None

    @property
    def llm_base_url(self) -> str | None:
        return os.getenv("LLM_BASE_URL", "").strip().rstrip("/") or None

    @property
    def llm_model(self) -> str | None:
        return os.getenv("LLM_MODEL", "").strip() or None

    @property
    def cors_origins(self) -> list[str]:
        origins = os.getenv(
            "CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173",
        )
        return [origin.strip() for origin in origins.split(",") if origin.strip()]


settings = Settings()
