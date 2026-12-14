from typing import Self

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolUnionParam

from opspilot.config import Settings
from opspilot.harness.llm.models import LLMResponse, TokenUsage


class LLMResponseError(ValueError):
    """提供方返回了无法用于 ReAct 的响应。"""


class LLMClient:
    """异步 Chat Completions 适配层；超时和重试由 SDK 统一处理。

    只返回工具调用，不执行工具；执行权限由后续 Tool Registry 管理。
    """

    def __init__(self, settings: Settings):
        self.model = settings.llm_model
        self.request_options = (
            {"max_tokens": settings.llm_max_output_tokens}
            if settings.llm_max_output_tokens is not None
            else {}
        )
        self.client = AsyncOpenAI(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout,
            max_retries=settings.llm_max_retries,
        )

    async def chat(
        self,
        messages: list[ChatCompletionMessageParam],
        tools: list[ChatCompletionToolUnionParam] | None = None,
    ) -> LLMResponse:
        if not messages:
            raise ValueError("messages must not be empty")
        # 无工具时省略 tools，兼容不接受空工具数组的服务。
        if tools:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                **self.request_options,
                tools=tools,
            )
        else:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                **self.request_options,
            )
        if not response.choices:
            raise LLMResponseError("LLM response contains no choices")
        choice = response.choices[0]
        usage = None
        if response.usage is not None:
            usage = TokenUsage(
                input_tokens=response.usage.prompt_tokens,
                output_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
            )
        return LLMResponse(
            message=choice.message,
            usage=usage,
            finish_reason=choice.finish_reason,
        )

    async def close(self) -> None:
        await self.client.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.close()
