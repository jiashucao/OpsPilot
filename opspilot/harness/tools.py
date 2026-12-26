"""本地异步工具注册与执行；权限按每个 Agent 的白名单检查。"""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

import jsonschema
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langsmith import tracing_context
from pydantic import BaseModel, ValidationError


class ToolRejected(ValueError):
    def __init__(self, code: str, **details):
        self.code, self.details = code, details
        super().__init__(code)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[BaseModel]
    handler: Callable[[BaseModel], Awaitable[Any]]
    input_schema: dict | None = None
    terminal: bool = False

    def schema(self) -> dict:
        return convert_to_openai_tool(self.as_langchain())

    def as_langchain(self) -> StructuredTool:
        async def invoke(**values):
            return await self.handler(self.arguments.model_validate(values))

        return StructuredTool.from_function(
            coroutine=invoke,
            name=self.name,
            description=self.description,
            args_schema=self.input_schema or self.arguments,
            infer_schema=False,
            return_direct=self.terminal,
        )


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self.budget = None
        self.cache_enabled = False  # 只有明确声明为不可变快照的诊断环境可开启。
        self._cache = {}
        self._cache_locks = {}
        self.cache_hits = 0
        self.executed_calls = 0
        self.on_execute = None

    def names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool: {tool.name}")
        self._tools[tool.name] = tool

    def is_terminal(self, name: str) -> bool:
        return self._tools[name].terminal

    def schemas(self, allowed: tuple[str, ...]) -> list[dict]:
        unknown = set(allowed) - self._tools.keys()
        if unknown:
            raise ValueError(f"Unregistered tools: {sorted(unknown)}")
        return [self._tools[name].schema() for name in dict.fromkeys(allowed)]

    async def execute(
        self,
        name: str,
        arguments: str,
        allowed: tuple[str, ...],
        timeout: float | None,
        source: dict | None = None,
    ) -> dict:
        if self.budget is not None:
            self.budget.admit_tool()
        if name not in allowed:
            return {"ok": False, "error": "tool_not_allowed"}
        tool = self._tools.get(name)
        if tool is None:
            return {"ok": False, "error": "unknown_tool"}
        try:
            if tool.input_schema is not None:
                jsonschema.validate(json.loads(arguments), tool.input_schema)
            args = tool.arguments.model_validate_json(arguments)
        except ValidationError as exc:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "details": [
                    {"field": ".".join(str(part) for part in error["loc"]), "type": error["type"]}
                    for error in exc.errors(
                        include_input=False, include_context=False, include_url=False
                    )[:8]
                ],
                "allowed_fields": list(tool.arguments.model_fields),
            }
        except json.JSONDecodeError:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "details": [{"type": "invalid_json"}],
            }
        except jsonschema.ValidationError as exc:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "details": [
                    {
                        "field": ".".join(str(part) for part in exc.absolute_path),
                        "type": exc.validator,
                    }
                ],
            }
        key = hashlib.sha256(
            (
                name
                + ":"
                + json.dumps(args.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
            ).encode()
        ).hexdigest()

        async def invoke():
            if self.cache_enabled and key in self._cache:
                self.cache_hits += 1
                return {
                    "ok": True,
                    "data": deepcopy(self._cache[key]["data"]),
                    "cache": {
                        "hit": True,
                        "observation_id": key,
                        "new_observation": False,
                        "independent_evidence": False,
                        "source": deepcopy(self._cache[key]["source"]),
                    },
                }
            self.executed_calls += 1
            if self.on_execute is not None:
                self.on_execute(name, source)
            with tracing_context(enabled=False):
                value = await tool.as_langchain().ainvoke(
                    args.model_dump(), config={"callbacks": []}
                )
            json.dumps(value, ensure_ascii=False, allow_nan=False)
            result = {"ok": True, "data": value}
            if self.cache_enabled:
                self._cache[key] = {"data": deepcopy(value), "source": deepcopy(source)}
                result["cache"] = {
                    "hit": False,
                    "observation_id": key,
                    "new_observation": True,
                    "independent_evidence": False,
                    "source": deepcopy(source),
                }
            return result

        try:
            async with asyncio.timeout(timeout):
                if self.cache_enabled:
                    # 同一快照的相同请求并发合并，失败不缓存，等待者取消不取消执行者。
                    lock = self._cache_locks.setdefault(key, asyncio.Lock())
                    async with lock:
                        return await invoke()
                return await invoke()
        except ToolRejected as exc:
            return {"ok": False, "error": exc.code, "details": exc.details}
        except TimeoutError:
            return {"ok": False, "error": "tool_timeout"}
        except Exception:  # noqa: BLE001 - 工具边界隔离；不输出异常原文。
            return {"ok": False, "error": "tool_execution_failed"}
