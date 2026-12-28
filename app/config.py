import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# 빈 값의 키가 남아 있으면 SDK가 로그인 프로필 대신 빈 키를 사용한다.
for _name in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_MODEL", "LLM_MODEL_LIGHT"):
    if not os.environ.get(_name, "").strip():
        os.environ.pop(_name, None)

DEFAULT_MODELS = {"anthropic": "claude-opus-5-6", "gemini": "gemini-4-hydrogen"}
# 무료 등급은 모델마다 하루 요청 수가 따로 제한된다. 호출이 많은 단계는 가벼운 모델이 맡는다.
DEFAULT_LIGHT_MODELS = {"anthropic": "claude-opus-5-6", "gemini": "gemini-3.5-flash-lite"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    llm_provider: Literal["auto", "anthropic", "gemini"] = "auto"
    llm_model: str = ""
    llm_model_light: str = ""
    gemini_fallback_models: str = "gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.8-flash"
    gemini_rpm: float = 8
    llm_timeout: float = 120  # 이 시간(초) 안에 답이 없으면 다음 모델로 바꾼다
    llm_effort_light: str = "low"
    llm_effort_deep: str = "medium"
    llm_fallback: bool = True
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    data_dir: Path = ROOT / "data"
    var_dir: Path = ROOT / "var"
    max_review_revisions: int = 1
    max_action_rounds: int = 2

    @property
    def provider(self) -> str:
        """auto: Gemini 키만 있으면 Gemini, 그 외에는 Claude."""
        if self.llm_provider != "auto":
            return self.llm_provider
        has_gemini = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        return "gemini" if has_gemini and not os.environ.get("ANTHROPIC_API_KEY") else "anthropic"

    @property
    def model(self) -> str:
        return self.llm_model or DEFAULT_MODELS[self.provider]

    @property
    def light_model(self) -> str:
        """분류, 조사, 대화에 쓰는 모델. LLM_MODEL만 지정하면 모든 단계에 그 모델을 쓴다."""
        return self.llm_model_light or self.llm_model or DEFAULT_LIGHT_MODELS[self.provider]


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.var_dir.mkdir(parents=True, exist_ok=True)
    return settings
