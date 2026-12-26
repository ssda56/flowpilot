from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from backend.app.config import Settings, settings

TModel = TypeVar("TModel", bound=BaseModel)
AgentKind = Literal["office", "travel"]

# Hard architectural budget limits (AGENTS.md §3.1)
OFFICE_LLM_LIMIT = 2
TRAVEL_LLM_LIMIT = 5
TOTAL_LLM_LIMIT = 7
MCP_CALL_LIMIT = 8
MCP_BATCH_LIMIT = 3
TOOL_RETRY_LIMIT = 1
MAX_ACTIVE_SECONDS = 60.0

PROVIDER_BASE_URLS: dict[str, str] = {
    "deepseek": "https://api.deepseek.com/v1",
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
}


class BudgetExhaustedError(RuntimeError):
    """Raised when a single run exhausts LLM, MCP, batch, retry, or active time budget."""

    code = "budget_exhausted"


class ModelProviderAuthError(RuntimeError):
    """Raised when live LLM provider credentials are missing or rejected (no mock fallback)."""


class ModelTimeoutError(TimeoutError):
    """Raised when a model invocation exceeds its timeout."""


class ModelOutputFormatError(ValueError):
    """Raised when model output remains invalid after at most 1 repair attempt."""


@dataclass
class ExecutionBudget:
    """Per-run execution budget tracker with strict non-continuable caps."""

    office_llm_limit: int = OFFICE_LLM_LIMIT
    travel_llm_limit: int = TRAVEL_LLM_LIMIT
    total_llm_limit: int = TOTAL_LLM_LIMIT
    mcp_call_limit: int = MCP_CALL_LIMIT
    mcp_batch_limit: int = MCP_BATCH_LIMIT
    max_tool_retries: int = TOOL_RETRY_LIMIT
    max_active_seconds: float = MAX_ACTIVE_SECONDS

    office_llm_used: int = 0
    travel_llm_used: int = 0
    mcp_calls_used: int = 0
    tool_retries_used: dict[str, int] = field(default_factory=dict)
    _started_monotonic: float = field(default_factory=time.monotonic)

    @property
    def total_llm_used(self) -> int:
        return self.office_llm_used + self.travel_llm_used

    @property
    def elapsed_seconds(self) -> float:
        return time.monotonic() - self._started_monotonic

    def check_time(self) -> None:
        if self.elapsed_seconds > self.max_active_seconds:
            raise BudgetExhaustedError(
                f"budget_exhausted: active time {self.elapsed_seconds:.1f}s "
                f"exceeded {self.max_active_seconds:.1f}s"
            )

    def consume_llm(self, agent: AgentKind) -> None:
        self.check_time()
        if self.total_llm_used + 1 > self.total_llm_limit:
            raise BudgetExhaustedError(
                f"budget_exhausted: total LLM calls would exceed {self.total_llm_limit}"
            )
        if agent == "office":
            if self.office_llm_used + 1 > self.office_llm_limit:
                raise BudgetExhaustedError(
                    f"budget_exhausted: office LLM calls would exceed {self.office_llm_limit}"
                )
            self.office_llm_used += 1
        else:
            if self.travel_llm_used + 1 > self.travel_llm_limit:
                raise BudgetExhaustedError(
                    f"budget_exhausted: travel LLM calls would exceed {self.travel_llm_limit}"
                )
            self.travel_llm_used += 1

    def consume_mcp_batch(self, batch_size: int) -> None:
        self.check_time()
        if batch_size > self.mcp_batch_limit:
            raise BudgetExhaustedError(
                f"budget_exhausted: MCP batch size {batch_size} exceeds {self.mcp_batch_limit}"
            )
        if self.mcp_calls_used + batch_size > self.mcp_call_limit:
            raise BudgetExhaustedError(
                f"budget_exhausted: MCP calls would exceed {self.mcp_call_limit}"
            )
        self.mcp_calls_used += batch_size

    def consume_tool_retry(self, tool_name: str) -> None:
        self.check_time()
        used = self.tool_retries_used.get(tool_name, 0)
        if used + 1 > self.max_tool_retries:
            raise BudgetExhaustedError(
                f"budget_exhausted: tool {tool_name!r} retry limit ({self.max_tool_retries}) reached"
            )
        self.tool_retries_used[tool_name] = used + 1

    def snapshot(self) -> dict[str, Any]:
        return {
            "office_llm_used": self.office_llm_used,
            "travel_llm_used": self.travel_llm_used,
            "total_llm_used": self.total_llm_used,
            "mcp_calls_used": self.mcp_calls_used,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
        }


MockResponder = Callable[[AgentKind, str, str, int], str]


class ModelGateway:
    """Unified LangChain-based LLM gateway supporting mock, deepseek, and qwen.

    - Never silently falls back to mock on deepseek/qwen auth failures.
    - Repairs invalid structured output at most 1 time (counted against budget).
    """

    def __init__(
        self,
        *,
        app_settings: Settings = settings,
        provider: str | None = None,
        model_name: str | None = None,
        api_key: str | None = None,
        mock_mode: Literal["normal", "timeout", "format_error", "format_error_once"] = "normal",
        mock_responder: MockResponder | None = None,
        request_timeout: float = 20.0,
    ) -> None:
        self._settings = app_settings
        self._provider = (provider or app_settings.llm_provider).strip().lower()
        self._model_name = (model_name or app_settings.llm_model).strip()
        self._api_key = (api_key if api_key is not None else app_settings.llm_api_key).strip()
        self._mock_mode = mock_mode
        self._mock_responder = mock_responder
        self._request_timeout = request_timeout

    @property
    def provider(self) -> str:
        return self._provider

    def _build_live_client(self) -> ChatOpenAI:
        if self._provider not in PROVIDER_BASE_URLS:
            raise ModelProviderAuthError(f"Unsupported live LLM provider: {self._provider!r}")
        if not self._api_key:
            raise ModelProviderAuthError(
                f"LLM_API_KEY is required for provider {self._provider!r} (no fallback to mock)"
            )
        return ChatOpenAI(
            model=self._model_name,
            api_key=self._api_key,
            base_url=PROVIDER_BASE_URLS[self._provider],
            timeout=self._request_timeout,
            max_retries=0,
            temperature=0.0,
        )

    async def _raw_generate(
        self,
        agent: AgentKind,
        system_prompt: str,
        user_prompt: str,
        attempt: int,
    ) -> str:
        if self._provider == "mock":
            if self._mock_mode == "timeout":
                raise ModelTimeoutError("Simulated mock model timeout")
            if self._mock_mode == "format_error":
                return "NOT_VALID_JSON{{{"
            if self._mock_mode == "format_error_once" and attempt == 0:
                return "BROKEN_JSON_ONCE"
            if self._mock_responder is not None:
                return self._mock_responder(agent, system_prompt, user_prompt, attempt)
            return "{}"

        client = self._build_live_client()
        try:
            resp = await asyncio.wait_for(
                client.ainvoke(
                    [
                        SystemMessage(content=system_prompt),
                        HumanMessage(content=user_prompt),
                    ]
                ),
                timeout=self._request_timeout,
            )
            content = resp.content
            return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        except TimeoutError as exc:
            raise ModelTimeoutError(f"LLM provider {self._provider} timed out") from exc
        except Exception as exc:
            msg = str(exc).lower()
            if "401" in msg or "authentication" in msg or "api key" in msg or "unauthorized" in msg:
                raise ModelProviderAuthError(
                    f"Authentication failed for LLM provider {self._provider!r}"
                ) from exc
            raise

    @staticmethod
    def _extract_json_text(raw: str) -> str:
        text = raw.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 2 and lines[-1].strip().startswith("```"):
                text = "\n".join(lines[1:-1]).strip()
        return text

    async def invoke_structured(
        self,
        *,
        agent: AgentKind,
        schema: type[TModel],
        system_prompt: str,
        user_prompt: str,
        budget: ExecutionBudget,
    ) -> TModel:
        """Invoke model and validate against Pydantic v2 schema, with at most 1 repair attempt."""
        current_prompt = user_prompt
        last_error: str = ""

        for attempt in range(2):
            budget.consume_llm(agent)
            raw = await self._raw_generate(agent, system_prompt, current_prompt, attempt)
            cleaned = self._extract_json_text(raw)
            try:
                return schema.model_validate_json(cleaned)
            except ValidationError as exc:
                last_error = str(exc)
                if attempt == 0:
                    current_prompt = (
                        f"{user_prompt}\n\n"
                        f"[FORMAT REPAIR REQUIRED] Your previous output failed schema validation:\n"
                        f"{last_error}\n"
                        f"Return ONLY valid JSON matching schema {schema.__name__}."
                    )
                    continue
                raise ModelOutputFormatError(
                    f"Model output failed {schema.__name__} validation after 1 repair: {last_error}"
                ) from exc

        raise ModelOutputFormatError(f"Model output failed {schema.__name__}: {last_error}")
