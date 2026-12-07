"""AutoPack application settings."""
from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AUTOPACK_",
        env_file=".env.local",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Application
    env: str = "development"
    secret_key: str = "dev-secret-change-in-production"
    backend_port: int = 8000
    backend_host: str = "0.0.0.0"
    db_path: str = "./backend/autopack.db"
    demo_mode: bool = False
    clock_multiplier: float = 1.0

    # CORS
    cors_origins_raw: str = "http://127.0.0.1:3000,http://127.0.0.1:3001,http://localhost:3000,http://localhost:3001"

    @property
    def cors_origins(self) -> List[str]:
        return [o.strip() for o in self.cors_origins_raw.split(",") if o.strip()]

    @property
    def host(self) -> str:
        return self.backend_host

    @property
    def port(self) -> int:
        return self.backend_port

    # Saga & Holds
    provisional_hold_timeout_s: float = 120.0
    committing_escalation_s: float = 30.0

    # Firebase
    firebase_use_emulator: bool = False
    firebase_emulator_host: str = "localhost"
    firebase_auth_emulator_port: int = 9099
    firebase_firestore_emulator_port: int = 8080
    firebase_project_id: str = ""

    @model_validator(mode="after")
    def validate_firebase_config(self) -> Settings:
        project_id = self.firebase_project_id.strip() if self.firebase_project_id else ""
        if not project_id:
            raise ValueError(
                "AUTOPACK_FIREBASE_PROJECT_ID is required and must be explicitly configured."
            )
        if not self.firebase_use_emulator:
            if project_id != "autopack-production-scheduling":
                raise ValueError(
                    f"Production mode (AUTOPACK_FIREBASE_USE_EMULATOR=false) requires "
                    f"AUTOPACK_FIREBASE_PROJECT_ID='autopack-production-scheduling', got '{project_id}'."
                )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
