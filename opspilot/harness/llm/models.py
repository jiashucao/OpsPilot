from dataclasses import dataclass

from openai.types.chat import ChatCompletionMessage


@dataclass
class TokenUsage:
    input_tokens: int
    output_tokens: int
    total_tokens: int


@dataclass
class LLMResponse:
    message: ChatCompletionMessage
    usage: TokenUsage | None
    finish_reason: str
