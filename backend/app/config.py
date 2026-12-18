from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKER_FIXTURES_DIR = Path("/fixtures")


class Settings(BaseSettings):
    # Read the repo-root .env (where the README tells you to put it) regardless
    # of which directory uvicorn is started from. A missing file is ignored,
    # and real environment variables (e.g. from docker compose) still win.
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    ingestion_mode: Literal["fixture", "live"] = "fixture"

    azure_tenant_id: str = ""
    azure_client_id: str = ""
    azure_client_secret: str = ""

    frontend_origin: str = "http://localhost:5173"

    # Natural-language query parsing (Pivot P6). "none" = deterministic
    # regex parser only; nothing leaves the machine. "anthropic" = BYOK
    # Claude API. "ollama" = a local model; nothing leaves the machine.
    llm_provider: Literal["none", "anthropic", "ollama"] = "none"
    # Optional: the SDK also resolves ANTHROPIC_API_KEY from the process
    # environment or an `ant auth login` profile when this is unset. Set it
    # here when the key lives only in .env (pydantic-settings reads .env into
    # Settings, not into os.environ). SecretStr keeps it out of reprs/logs.
    anthropic_api_key: SecretStr | None = None
    # Provider default when unset (see app/llm/providers.py).
    llm_model: str | None = None
    llm_timeout_seconds: float = 30.0
    ollama_base_url: str = "http://localhost:11434"

    @field_validator("ollama_base_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("OLLAMA_BASE_URL must start with http:// or https://")
        return value.rstrip("/")

    @property
    def fixtures_dir(self) -> Path:
        if DOCKER_FIXTURES_DIR.is_dir():
            return DOCKER_FIXTURES_DIR
        return REPO_ROOT / "fixtures"


settings = Settings()
