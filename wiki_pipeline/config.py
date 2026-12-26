"""Configuration and environment loading for Community Central FA pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_CREDENTIALS_PATH = PROJECT_ROOT / "credentials.json"
DEFAULT_GLOSSARY_PATH = PROJECT_ROOT / "fandom_ui_glossary.json"
DEFAULT_STATE_DB_PATH = PROJECT_ROOT / "cc_pipeline_state.db"

DEFAULT_SOURCE_APIS: tuple[str, ...] = ("https://community.fandom.com/api.php",)
DEFAULT_TARGET_API = "https://community.fandom.com/fa/api.php"
DEFAULT_GEMINI_MODEL = "gemini-4-helium"
# Ordered Series-4 / Helium fallback chain (excludes gemini-4-carbon which has 0 Free Tier quota)
SERIES_4_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-4-helium",
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)
USER_AGENT = "CommunityCentralFaBot/1.0 (MediaWiki Action API)"

# Localized Persian Community Central namespace mapping
FA_NAMESPACE_NAMES: dict[int, str] = {
    0: "",
    4: "انجمن مرکزی",
    6: "پرونده",
    10: "الگو",
    12: "راهنما",
    14: "رده",
}


@dataclass(slots=True)
class PipelineConfig:
    """Runtime settings loaded from .env / environment and CLI flags."""

    project_root: Path = PROJECT_ROOT
    env_path: Path = DEFAULT_ENV_PATH
    credentials_path: Path = DEFAULT_CREDENTIALS_PATH
    glossary_path: Path = DEFAULT_GLOSSARY_PATH
    state_db_path: Path = DEFAULT_STATE_DB_PATH
    source_apis: tuple[str, ...] = DEFAULT_SOURCE_APIS
    target_api: str = DEFAULT_TARGET_API
    model: str = DEFAULT_GEMINI_MODEL
    request_delay_sec: float = 6.0
    publish_delay_sec: float = 1.8
    max_retries: int = 5
    gemini_api_key: str = field(default="", repr=False)
    bot_username: str = field(default="", repr=False)
    bot_password: str = field(default="", repr=False)

    @classmethod
    def load(cls, env_path: Path | None = None, **overrides: object) -> "PipelineConfig":
        """Load configuration from .env / environment without exposing secrets in repr."""
        resolved_env = env_path or DEFAULT_ENV_PATH
        if resolved_env.exists():
            load_dotenv(resolved_env, override=False)

        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        target_api = (
            os.getenv("WIKI_TARGET_API", "").strip()
            or os.getenv("TARGET_API_URL", "").strip()
            or DEFAULT_TARGET_API
        )
        bot_user = (
            os.getenv("FANDOM_USERNAME", "").strip()
            or os.getenv("FANDOM_BOT_USERNAME", "").strip()
            or os.getenv("WIKI_BOT_USERNAME", "").strip()
            or os.getenv("BOT_USERNAME", "").strip()
        )
        bot_pass = (
            os.getenv("FANDOM_PASSWORD", "").strip()
            or os.getenv("FANDOM_BOT_PASSWORD", "").strip()
            or os.getenv("WIKI_BOT_PASSWORD", "").strip()
            or os.getenv("BOT_PASSWORD", "").strip()
        )
        cfg = cls(
            env_path=resolved_env,
            target_api=target_api,
            gemini_api_key=api_key,
            bot_username=bot_user,
            bot_password=bot_pass,
        )
        for key, value in overrides.items():
            if value is not None and hasattr(cfg, key):
                setattr(cfg, key, value)
        return cfg
