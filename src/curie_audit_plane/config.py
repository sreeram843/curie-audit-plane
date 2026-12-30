from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CAP_", env_file=".env", extra="ignore")

    data_dir: Path = Path("./data")
    signing_key_path: Path = Path("./data/keys/ed25519.pem")
    verifying_key_path: Path = Path("./data/keys/ed25519.pub")
    host: str = "127.0.0.1"
    port: int = 8080
    llm_provider: str = "stub"
    llm_base_url: str = "http://127.0.0.1:1234/v1"
    llm_model: str = "medgemma-4b-it-mlx"
    llm_api_key: str = ""
    # What the chart chat calls the local model.
    llm_label: str = "Local Mac mini"
    llm_timeout_seconds: float = 120
    # Optional separate model for the chart chat, which only ever holds invented patients.
    # The one setting that may name a hosted service; everything else stays on a local model.
    chat_llm_base_url: str = ""
    chat_llm_model: str = ""
    chat_llm_api_key: str = ""
    mimic_demo_dir: Path | None = None
    admin_token: str = ""
    reviewer_token: str = ""
    investigator_token: str = ""
    # Turns on the public chat routes. Empty keeps them off.
    chat_token: str = ""

    def for_chat(self) -> Settings:
        """These settings with the chat's own model, when one is set."""
        if not self.chat_llm_base_url:
            return self
        return self.model_copy(
            update={
                "llm_provider": "openai_compatible",
                "llm_base_url": self.chat_llm_base_url,
                "llm_model": self.chat_llm_model,
                "llm_api_key": self.chat_llm_api_key,
            }
        )

    # Outside timestamps for all records. Both are needed; nothing is sent while the address is empty.
    timestamp_url: str = ""
    timestamp_ca_file: Path | None = None

    @property
    def checkpoint_dir(self) -> Path:
        return self.data_dir / "checkpoints"

    @property
    def audit_db_path(self) -> Path:
        return self.data_dir / "audit.sqlite"

    @property
    def chat_db_path(self) -> Path:
        return self.data_dir / "chat.sqlite"

    @property
    def model_weights_path(self) -> Path:
        return self.data_dir / "model-weights.json"

    @property
    def protected_dir(self) -> Path:
        return self.data_dir / "protected"


settings = Settings()
