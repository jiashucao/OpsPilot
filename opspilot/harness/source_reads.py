"""允许源码专家在当前任务中读取实际列出的文件，不猜路径、不扩大权限。"""

import json
from pathlib import PurePosixPath


class SourceReads:
    def __init__(self, enabled, tools):
        self.enabled = enabled
        self.tools = tuple(name for name in tools if name in {"GetSourceCode", "mcp_GetSourceCode"})
        self.files = {}
        self.read = set()

    def observe(self, name, arguments, result, evidence_ref):
        if not self.enabled or not result.get("ok"):
            return []
        name = name.removeprefix("mcp_")
        if name == "GetSourceCode":
            pair = (arguments.get("app_name"), arguments.get("file_path"))
            if all(isinstance(value, str) for value in pair):
                self.read.add(pair)
            return []
        app = arguments.get("app_name")
        if name != "ListCodeFiles" or not isinstance(app, str) or not app:
            return []
        data = result.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return []
        if not isinstance(data, dict) or not isinstance(data.get("files"), list):
            return []
        if any(data.get(key) not in (None, app) for key in ("service", "app_name")):
            return []
        found = []
        for item in data["files"]:
            path = item.get("path") if isinstance(item, dict) else item
            if (
                not isinstance(path, str)
                or not path
                or "\\" in path
                or "\x00" in path
                or "://" in path
            ):
                continue
            parsed = PurePosixPath(path)
            if parsed.is_absolute() or ".." in parsed.parts or str(parsed) == ".":
                continue
            key = (app, path)
            if key not in self.files:
                self.files[key] = evidence_ref
                found.append({"app_name": app, "file_path": path, "evidence_ref": evidence_ref})
        return found

    def available(self):
        return self.tools if set(self.files) - self.read else ()

    def allows(self, name, arguments):
        pair = (arguments.get("app_name"), arguments.get("file_path"))
        return (
            all(isinstance(value, str) for value in pair)
            and name in self.available()
            and pair in self.files
            and pair not in self.read
        )

    def pending(self):
        return [
            {"app_name": app, "file_path": path, "evidence_ref": ref}
            for (app, path), ref in self.files.items()
            if (app, path) not in self.read
        ]

    def matching_deferred_check(self, checks, attempted, name, arguments):
        """只绑定一次实际列出文件；占位符只表示执行依赖，不证明语义已回答。"""
        if not self.allows(name, arguments):
            return set()
        for index, check in enumerate(checks):
            planned = check.get("arguments", {})
            path = planned.get("file_path")
            if (
                index not in attempted
                and check["tool"] == name
                and isinstance(path, str)
                and "ListCodeFiles" in path
                and path
                not in {file for app, file in self.files if app == arguments.get("app_name")}
                and planned.get("app_name") == arguments.get("app_name")
                and all(arguments.get(k) == v for k, v in planned.items() if k != "file_path")
            ):
                return {index}
        return set()
