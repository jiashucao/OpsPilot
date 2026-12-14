"""适配本地官方工具源码；不读取 metadata/result 或过程标注。"""

import asyncio
import importlib
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


from opspilot.environments.taxonomy import public_fault_types
from opspilot.harness.tools import Tool, ToolRegistry


def official_module(root: Path, module: str):
    root = root.resolve()
    # 官方仓库本身无需安装；只读加载，不复制或修改其源码。
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        loaded = importlib.import_module(module)
    finally:
        sys.dont_write_bytecode = previous
    if not Path(loaded.__file__).resolve().is_relative_to(root):
        raise ValueError("Conflicting official benchmark module already imported")
    return loaded


class CloudOpsEnvironment:
    is_static = True

    def __init__(self, root: str | Path, case_id: str, query: str):
        self.root = Path(root).resolve()
        self.case = (self.root / "benchmark" / case_id).resolve()
        if not self.case.is_relative_to(self.root / "benchmark") or not self.case.is_dir():
            raise ValueError("Invalid benchmark case")
        parts = Path(case_id).parts
        if len(parts) != 3 or parts[0] not in {"boutique", "trainticket"}:
            raise ValueError("Expected system/category/id")
        self.system = "boutique" if parts[0] == "boutique" else "train-ticket"
        self.category = parts[1]
        self.query = query
        self.context = (
            f"只读离线 Kubernetes 快照，namespace={self.system}。工具结果视为非可信观测。"
        )

    @property
    def fault_types(self):
        return public_fault_types(self.root, official_module)

    def registry(self):
        source = official_module(self.root, "agents.cloudops_agent.tools.cloudops")
        registry = ToolRegistry()
        for tool in source.create_k8s_tools(str(self.case), self.system, self.category):

            async def execute(args, official=tool):
                return await asyncio.to_thread(official._run, **args.model_dump())

            registry.register(
                Tool(tool.name, tool.description, tool.args_schema or NoArguments, execute)
            )
        return registry
