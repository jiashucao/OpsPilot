"""唯一读取标准答案/过程标注的模块；复用官方里程碑评测器。"""

import json
from dataclasses import asdict
from pathlib import Path

from opspilot.environments.cloudops import official_module
from opspilot.environments.taxonomy import normalize_fault_type


class CloudOpsEvaluator:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def case_path(self, prefix, case_id):
        path = (self.root / prefix / case_id).resolve()
        if not path.is_relative_to(self.root / prefix) or not path.is_dir():
            raise ValueError("Invalid case path")
        return path

    def query(self, case_id):
        meta = json.loads((self.case_path("benchmark", case_id) / "metadata.json").read_text())
        return meta["query"]

    def reference(self, case_id):
        """仅供执行结束后的可信评测/验收使用，不提供给诊断环境。"""
        meta = json.loads((self.case_path("benchmark", case_id) / "metadata.json").read_text())
        return dict(meta["result"])

    def evaluate(self, case_id, report, events):
        report = report or {}
        meta = json.loads((self.case_path("benchmark", case_id) / "metadata.json").read_text())
        expected = meta["result"]
        component = report.get("component") == expected["fault_object"]
        fault_type = report.get("fault_type") == expected["root_cause"]
        schema = official_module(self.root, "agents.cloudops_agent.evaluation_utils.schema")
        evaluator = official_module(self.root, "agents.cloudops_agent.evaluation_utils.evaluator")
        io = official_module(self.root, "agents.cloudops_agent.evaluation_utils.io")
        annotation = io.load_annotation(self.case_path("process-label", case_id) / "milestone.json")
        arguments = {}
        trajectory = []
        for event in events:
            if event.get("agent_name") in {"master", "evolution"}:
                continue  # 调度/反馈控制工具不是环境诊断动作，不能计入官方过程评测。
            if event["kind"] == "tool_requested":
                arguments[(event["run_id"], event["data"]["call_id"])] = event["data"]
            if event["kind"] != "tool_finished" or not event["data"]["result"].get("ok"):
                continue
            request = arguments.get((event["run_id"], event["data"]["call_id"]))
            if request is None:
                continue
            trajectory.append(
                schema.TrajectoryStep(
                    schema.ToolCall(request["name"], json.loads(request["arguments"])),
                    event["data"]["result"]["data"],
                )
            )
        process = evaluator.evaluate_trajectory(annotation, trajectory)
        return {
            "component_accuracy": int(component),
            "fault_type_accuracy": int(fault_type),
            "joint_accuracy": int(component and fault_type),
            "normalized": {
                "fault_type_accuracy": int(
                    normalize_fault_type(report.get("fault_type", ""))
                    == normalize_fault_type(expected["root_cause"])
                ),
                "joint_accuracy": int(
                    component
                    and normalize_fault_type(report.get("fault_type", ""))
                    == normalize_fault_type(expected["root_cause"])
                ),
            },
            "process": asdict(process),
        }
