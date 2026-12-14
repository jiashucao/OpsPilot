"""单次诊断共享预算；同一事件循环内先计数再 await，避免并发超额准入。"""

from dataclasses import dataclass


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Budget:
    max_model_calls: int | None = None
    max_tool_calls: int | None = None
    max_tokens: int | None = None
    model_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    usage_complete: bool = True

    def admit_model(self):
        if (self.max_model_calls is not None and self.model_calls >= self.max_model_calls) or (
            self.max_tokens is not None and self.tokens >= self.max_tokens
        ):
            raise BudgetExceeded("model_budget_exhausted")
        self.model_calls += 1

    def admit_tool(self):
        if self.max_tool_calls is not None and self.tool_calls >= self.max_tool_calls:
            raise BudgetExceeded("tool_budget_exhausted")
        self.tool_calls += 1


class BudgetedModel:
    def __init__(self, model, budget: Budget):
        self.model, self.budget = model, budget

    async def chat(self, messages, tools=None):
        self.budget.admit_model()
        try:
            response = await self.model.chat(messages=messages, tools=tools)
        except BaseException:
            self.budget.usage_complete = False
            raise
        if response.usage is None:
            self.budget.usage_complete = False
        else:
            self.budget.tokens += response.usage.total_tokens
        return response
