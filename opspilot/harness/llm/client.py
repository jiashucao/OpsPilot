"""LangChain ChatOpenAI 适配；对外保留本地事件和用量协议。"""

from typing import Self
from urllib.parse import urlsplit

from langchain_core.messages import AIMessage, convert_to_messages, convert_to_openai_messages
from langchain_openai import ChatOpenAI
from langsmith import tracing_context
from openai.types.chat import ChatCompletionMessage

from opspilot.config import Settings
from opspilot.harness.llm.models import LLMResponse, TokenUsage


class LLMResponseError(ValueError):
    """提供方返回了无法用于诊断的响应。"""


class LLMClient:
    def __init__(self, settings: Settings, *, http_client=None):
        self.model = settings.llm_model
        self.provenance = {
            "model": self.model,
            "endpoint_host": urlsplit(settings.llm_base_url or "https://api.openai.com").hostname,
            "request_timeout": settings.llm_timeout,
            "sdk_retries": settings.llm_max_retries,
            "max_output_tokens": settings.llm_max_output_tokens,
            "provider_revision": None,
        }
        self.chat_model = ChatOpenAI(
            model=self.model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout,
            max_retries=settings.llm_max_retries,
            # OpenAI兼容服务沿用max_tokens，避免框架改写为max_completion_tokens。
            extra_body={"max_tokens": settings.llm_max_output_tokens}
            if settings.llm_max_output_tokens is not None
            else None,
            http_async_client=http_client,
            temperature=None,
            stream_usage=False,
            use_responses_api=False,
        )
        # 兼容底层传输层的 Mock 注入；实际消息与工具绑定由 LangChain 处理。
        self.client = self.chat_model.root_async_client

    async def chat(self, messages: list, tools: list | None = None) -> LLMResponse:
        if not messages:
            raise ValueError("messages must not be empty")
        model = self.chat_model.bind_tools(tools) if tools else self.chat_model
        # 旧轨迹省略空content；AIMessage还能保留无效参数，供下一轮工具错误反馈。
        normalized = [
            AIMessage(
                content=m.get("content") or "", additional_kwargs={"tool_calls": m["tool_calls"]}
            )
            if m.get("role") == "assistant" and m.get("tool_calls")
            else {**m, "content": m.get("content") or ""}
            for m in messages
        ]
        with tracing_context(enabled=False):
            try:
                message = await model.ainvoke(
                    convert_to_messages(normalized), config={"callbacks": []}
                )
            except IndexError:
                raise LLMResponseError("LLM response contains no choices") from None
        data = convert_to_openai_messages(message)
        # LangChain统一消息；转换回本地轨迹协议，含未能解析的工具参数。
        if message.invalid_tool_calls:
            data.setdefault("tool_calls", []).extend(
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {"name": call["name"], "arguments": call["args"]},
                }
                for call in message.invalid_tool_calls
            )
        if data.get("tool_calls") and not data.get("content"):
            data["content"] = None
        raw_usage = message.usage_metadata
        usage = (
            TokenUsage(
                raw_usage["input_tokens"], raw_usage["output_tokens"], raw_usage["total_tokens"]
            )
            if raw_usage is not None
            else None
        )
        return LLMResponse(
            message=ChatCompletionMessage.model_validate(data),
            usage=usage,
            finish_reason=message.response_metadata.get("finish_reason", "stop"),
        )

    async def close(self) -> None:
        await self.client.close()
        self.chat_model.root_client.close()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        await self.close()
