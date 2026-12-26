"""初查只围绕一个服务；跨服务扩展须在Master任务中明确，不能按清单扫库。"""

import re


class QueryFocus:
    def __init__(self, task):
        self.task_text = f"{task.description}\n{task.hypothesis}\n{task.expectation}\n{(task.evidence_request or {}).get('missing_evidence', '')}"
        self.anchor = None
        self.declared = {
            target
            for check in (task.evidence_request or {}).get("checks", [])
            for key, target in check.get("arguments", {}).items()
            if key in {"service", "service_name", "app_name"} and isinstance(target, str)
        }

    def target(self, arguments):
        return (
            arguments.get("service_name") or arguments.get("service") or arguments.get("app_name")
        )

    def allows(self, arguments):
        target = self.target(arguments)
        if not isinstance(target, str) or not target:
            return True
        mentioned = (
            re.search(
                r"(?<![A-Za-z0-9_-])" + re.escape(target) + r"(?![A-Za-z0-9_-])", self.task_text
            )
            is not None
        )
        if self.anchor is None:
            return not self.declared or target in self.declared or mentioned
        return target == self.anchor or target in self.declared or mentioned

    def observed(self, arguments):
        target = self.target(arguments)
        if self.anchor is None and isinstance(target, str) and target:
            self.anchor = target
