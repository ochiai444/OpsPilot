"""LLM 호출 계층(Claude, Gemini). 구조화 출력, ReAct Agent, 오류 처리를 한곳에서 담당한다."""
import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import ClassVar, TypeVar

import aiohttp
from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.middleware import AnthropicPromptCachingMiddleware
from langchain_core.exceptions import (
    ModelAPIError, ModelAuthenticationError, ModelConnectionError, ModelInvalidRequestError, ModelNotFoundError,
    ModelPermissionDeniedError, ModelRateLimitError, ModelTimeoutError,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel

from app.config import Settings

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
NETWORK_ERRORS = (OSError, aiohttp.ClientConnectionError)  # TimeoutError는 OSError에 포함된다


class AgentError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 오류."""


def friendly_error(exc: Exception) -> str:
    if isinstance(exc, AgentError):
        return str(exc)
    text = str(exc).lower()
    if "credit balance" in text:
        return "Anthropic API 크레딧이 부족합니다. .env에 무료 GEMINI_API_KEY를 입력하고 서버를 다시 시작하거나, Anthropic Console에서 크레딧을 준비하세요."
    if isinstance(exc, (ModelAuthenticationError, ModelPermissionDeniedError)) or any(k in text for k in ("api key", "api_key", "authentication")):
        return "LLM 인증에 실패했습니다. .env의 GEMINI_API_KEY 또는 ANTHROPIC_API_KEY를 확인하고 서버를 다시 시작하세요."
    if isinstance(exc, ModelRateLimitError):
        return "LLM 사용량 한도에 도달했습니다. 잠시 후 '다시 시도'를 눌러 주세요. 계속되면 하루 무료 한도를 다 쓴 것입니다(한국 시간 오후 4~5시경 초기화)."
    if isinstance(exc, ModelNotFoundError):
        return "LLM 모델을 찾을 수 없습니다. .env의 LLM_MODEL을 확인하세요."
    if isinstance(exc, (ModelConnectionError, ModelTimeoutError, *NETWORK_ERRORS)):
        return "LLM 서버에 연결할 수 없습니다. 네트워크를 확인한 뒤 '다시 시도'를 눌러 주세요."
    if isinstance(exc, (ModelAPIError, ModelInvalidRequestError)):
        return "LLM API에서 오류가 발생했습니다. '다시 시도'를 누르고, 반복되면 서버 로그를 확인하세요."
    return "처리 중 예기치 않은 오류가 발생했습니다. 서버 로그를 확인하세요."


def check_stop(message: AIMessage) -> None:
    meta = message.response_metadata
    reasons = {meta.get("stop_reason"), meta.get("normalized_finish_reason")}
    if reasons & {"refusal", "content_filter"}:
        raise AgentError("안전 정책에 따라 모델이 이 요청의 처리를 거절했습니다. 입력 내용을 확인해 주세요.")
    if reasons & {"max_tokens", "length"}:
        raise AgentError("응답이 최대 길이를 넘어 중단됐습니다. 첨부 로그를 줄여서 다시 시도해 주세요.")


class RetryingGemini(ChatGoogleGenerativeAI):
    """한도를 다 썼거나 응답이 늦거나 서버 오류가 난 모델은 잠시 쉬게 하고 바로 다음 모델로 바꾼다."""

    fallback_models: list[str] = []
    _paused: ClassVar[dict[str, float]] = {}  # 모델 이름 → 다시 쓸 수 있는 시각

    async def _agenerate(self, *args, **kwargs):
        models = list(dict.fromkeys([self.model, *self.fallback_models]))
        for turn in (1, 2):
            ready = [m for m in models if self._paused.get(m, 0) <= time.time()]
            for name in ready or [min(models, key=lambda m: self._paused[m])]:
                client = self if name == self.model else self.model_copy(update={"model": name})
                try:
                    return await client._generate_with_retry(*args, **kwargs)
                except (ModelRateLimitError, ModelAPIError, ModelTimeoutError, TimeoutError) as exc:
                    error, (reason, seconds) = exc, pause_for(exc)
                    self._paused[name] = time.time() + seconds
                    log.warning("%s: %s. %d초 동안 다른 모델을 먼저 씁니다", name, reason, seconds)
            # 모든 모델이 실패했을 때, 곧 풀리는 문제(분당 한도, 일시 오류)면 기다렸다가 한 번 더 시도한다.
            wait = min(self._paused.get(m, 0) for m in models) - time.time()
            if turn == 2 or wait > 60:
                raise error
            await asyncio.sleep(max(wait, 0))

    async def _generate_with_retry(self, *args, **kwargs):
        """연결이 끊기면 같은 모델로 두 번까지 다시 시도한다."""
        for attempt in (1, 2, 3):
            try:
                return await super()._agenerate(*args, **kwargs)
            except TimeoutError:
                raise
            except NETWORK_ERRORS as exc:
                log.warning("%s 연결 문제(시도 %d/3): %r", self.model, attempt, exc)
                if attempt == 3:
                    raise
                await asyncio.sleep(attempt)


def pause_for(exc: Exception) -> tuple[str, int]:
    """실패 이유와 그 모델을 쉬게 할 시간(초)."""
    text = str(exc)
    if isinstance(exc, ModelRateLimitError):
        daily = "PerDay" in text
        delay = re.search(r"retryDelay\W+(\d+)", text)
        return ("하루 무료 한도를 다 썼습니다" if daily else "분당 한도에 걸렸습니다"), int(delay[1]) + 1 if delay else 3600 if daily else 30
    if isinstance(exc, (ModelTimeoutError, TimeoutError)) or "504" in text:
        return "응답이 늦습니다", 300
    return "서버 오류가 났습니다", 20


class LLM:
    """Claude와 Gemini를 같은 방식으로 호출한다. 제공사는 .env로 바꾼다."""

    def __init__(self, settings: Settings):
        self.settings = settings
        # 무료 등급은 분당 요청 수가 적다. 병렬 Agent가 한도를 함께 지키도록 하나를 공유한다.
        self._limiter = InMemoryRateLimiter(requests_per_second=settings.gemini_rpm / 60, max_bucket_size=2)

    def _model(self, deep: bool) -> BaseChatModel:
        settings = self.settings
        model = settings.model if deep else settings.light_model
        effort = settings.llm_effort_deep if deep else settings.llm_effort_light
        if settings.provider == "gemini":
            return RetryingGemini(
                model=model, thinking_level=effort, max_output_tokens=32000, max_retries=1, timeout=settings.llm_timeout,
                rate_limiter=self._limiter,
                fallback_models=[m.strip() for m in settings.gemini_fallback_models.split(",") if m.strip()],
            )
        extra = {}
        if settings.llm_fallback:
            extra = {"betas": ["server-side-fallback-2026-07-01"], "model_kwargs": {"fallbacks": "default"}}
        return ChatAnthropic(model=model, max_tokens=32000, effort=effort, streaming=True, max_retries=3, timeout=settings.llm_timeout, **extra)

    async def structured(self, schema: type[T], system: str, user: str, *, deep: bool = False) -> T:
        # Opus 5.6은 도구 강제 호출을 지원하지 않는다. 두 제공사 모두 지원하는 JSON Schema 방식을 쓴다.
        runnable = self._model(deep).with_structured_output(schema, method="json_schema", include_raw=True)
        for attempt in (1, 2):
            result = await runnable.ainvoke([SystemMessage(system), HumanMessage(user)])
            check_stop(result["raw"])
            if isinstance(result["parsed"], schema):
                return result["parsed"]
            log.warning("%s 스키마 불일치(시도 %d): %s", schema.__name__, attempt, result["parsing_error"])
        raise AgentError("모델 응답이 정해진 형식과 맞지 않습니다. '다시 시도'를 눌러 주세요.")

    async def text(self, system: str, user: str) -> str:
        message = await self._model(deep=True).ainvoke([SystemMessage(system), HumanMessage(user)])
        check_stop(message)
        return message.text

    def agent(self, system: str, tools: list, checkpointer=None):
        return create_agent(
            self._model(deep=False),
            tools,
            system_prompt=system,
            middleware=[ToolCallLimitMiddleware(run_limit=14), AnthropicPromptCachingMiddleware(unsupported_model_behavior="ignore")],
            checkpointer=checkpointer,
        )

    async def investigate(
        self, system: str, user: str, tools: list, on_tool: Callable[[str, dict], None], *, checkpointer=None, thread_id: str = ""
    ) -> tuple[str, list[str]]:
        """ReAct 루프를 실행하고 (최종 답변, 도구 결과 원문 목록)을 반환한다."""
        agent = self.agent(system, tools, checkpointer)
        config = {"configurable": {"thread_id": thread_id}} if checkpointer else {}
        config["recursion_limit"] = 80
        final, outputs = "", []
        async for update in agent.astream({"messages": [HumanMessage(user)]}, config, stream_mode="updates"):
            for change in update.values():
                for message in (change or {}).get("messages", []):
                    if isinstance(message, AIMessage):
                        check_stop(message)
                        for call in message.tool_calls:
                            on_tool(call["name"], call["args"])
                        if not message.tool_calls:
                            final = message.text
                    elif isinstance(message, ToolMessage):
                        outputs.append(message.text)
        if not final:
            raise AgentError("Agent가 최종 답변을 만들지 못했습니다. '다시 시도'를 눌러 주세요.")
        return final, outputs
