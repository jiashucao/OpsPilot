"""可选 stdio MCP 连接；服务器启动参数只能由可信本地配置提供。"""

from contextlib import AsyncExitStack

import jsonschema
from pydantic import BaseModel, ConfigDict

from opspilot.harness.tools import Tool


class MCPArguments(BaseModel):
    model_config = ConfigDict(extra="allow")


class MCPConnection:
    def __init__(self, command, args=(), env=None):
        self.command, self.args, self.env = command, list(args), env

    async def __aenter__(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        try:
            streams = await self.stack.enter_async_context(
                stdio_client(
                    StdioServerParameters(command=self.command, args=self.args, env=self.env)
                )
            )
            self.session = await self.stack.enter_async_context(ClientSession(*streams))
            await self.session.initialize()
            return self
        except BaseException:
            await self.stack.aclose()
            raise

    async def register(self, registry, prefix="mcp_", *, read_only=False):
        from mcp import types

        remote_tools = []
        cursor = None
        seen = set()
        while True:
            params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
            result = await self.session.list_tools(params=params)
            remote_tools.extend(result.tools)
            cursor = result.next_cursor
            if not cursor:
                break
            if cursor in seen:
                raise ValueError("MCP pagination cursor repeated")
            seen.add(cursor)
        for remote in remote_tools:
            if read_only:
                annotations = remote.model_dump(by_alias=True).get("annotations") or {}
                known_diagnostic = {
                    "GetResources",
                    "DescribeResource",
                    "GetAppYAML",
                    "GetAlerts",
                    "GetRecentLogs",
                    "GetErrorLogs",
                    "GetServiceDependencies",
                    "CheckServiceConnectivity",
                    "CheckNodeServiceStatus",
                    "GetClusterConfiguration",
                    "ListCodeFiles",
                    "GetSourceCode",
                    "ReadCodeFile",
                    "SearchCode",
                }
                if (
                    annotations.get("readOnlyHint") is not True
                    and remote.name not in known_diagnostic
                ):
                    continue

            async def execute(args, tool=remote):
                values = args.model_dump()
                jsonschema.validate(values, tool.input_schema)
                output = await self.session.call_tool(tool.name, values)
                if output.is_error:
                    raise ValueError("Remote tool failed")
                return "\n".join(block.text for block in output.content if block.type == "text")

            registry.register(
                Tool(
                    prefix + remote.name,
                    remote.description or remote.name,
                    MCPArguments,
                    execute,
                    input_schema=remote.input_schema,
                )
            )

    async def __aexit__(self, *exc):
        return await self.stack.__aexit__(*exc)


class HTTPMCPConnection(MCPConnection):
    """Cloud-OpsBench 官方 MCP 使用 Streamable HTTP /mcp。"""

    def __init__(self, url):
        self.url = url

    async def __aenter__(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        self.stack = AsyncExitStack()
        await self.stack.__aenter__()
        try:
            streams = await self.stack.enter_async_context(streamable_http_client(self.url))
            self.session = await self.stack.enter_async_context(ClientSession(*streams))
            await self.session.initialize()
            return self
        except BaseException:
            await self.stack.aclose()
            raise
