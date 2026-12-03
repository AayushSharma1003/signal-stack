import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _get(name: str, default: str = "") -> str:
    value = os.getenv(name)
    if value is None or value == "":
        try:
            import streamlit as st

            value = st.secrets.get(name, default)
        except Exception:
            value = default
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _get("DATABASE_URL", "sqlite:///signalstack.db"))
    llm_providers: tuple = field(
        default_factory=lambda: tuple(p.strip() for p in _get("LLM_PROVIDERS", "groq,gemini").split(",") if p.strip())
    )
    groq_api_key: str = field(default_factory=lambda: _get("GROQ_API_KEY"))
    groq_model: str = field(default_factory=lambda: _get("GROQ_MODEL", "openai/gpt-oss-120b"))
    groq_fast_model: str = field(default_factory=lambda: _get("GROQ_FAST_MODEL", "openai/gpt-oss-20b"))
    gemini_api_key: str = field(default_factory=lambda: _get("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _get("GEMINI_MODEL", "gemini-flash-latest"))
    gemini_fast_model: str = field(default_factory=lambda: _get("GEMINI_FAST_MODEL", "gemini-flash-lite-latest"))
    user_agent: str = field(
        default_factory=lambda: _get(
            "CRAWLER_USER_AGENT", "SignalStackBot/0.1 (+https://github.com/AayushSharma1003/signal-stack)"
        )
    )
    domain_delay: float = field(default_factory=lambda: float(_get("CRAWL_DOMAIN_DELAY_SECONDS", "2.0")))
    http_timeout: float = field(default_factory=lambda: float(_get("HTTP_TIMEOUT_SECONDS", "15")))


settings = Settings()
