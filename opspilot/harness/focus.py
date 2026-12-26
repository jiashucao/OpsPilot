"""初查只围绕一个服务；跨服务扩展须在Master任务中明确，不能按清单扫库。"""

import re


class QueryFocus:
    def __init__(self, task):
        self.task_text = f"{task.description}\n{task.hypothesis}\n{task.expectation}"
        self.anchor = None

    def target(self, arguments):
        return arguments.get("service_name") or arguments.get("service")

    def allows(self, arguments):
        target = self.target(arguments)
        if (
            not isinstance(target, str)
            or not target
            or self.anchor is None
            or target == self.anchor
        ):
            return True
        # 只认可Master任务显式指定的对象，不把全量资源表/依赖树当作扫描授权。
        return (
            re.search(
                r"(?<![A-Za-z0-9_-])" + re.escape(target) + r"(?![A-Za-z0-9_-])", self.task_text
            )
            is not None
        )

    def observed(self, arguments):
        target = self.target(arguments)
        if self.anchor is None and isinstance(target, str) and target:
            self.anchor = target
