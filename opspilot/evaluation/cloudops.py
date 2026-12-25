"""唯一读取标准答案/过程标注的模块；复用官方里程碑评测器。"""

import json
from dataclasses import asdict
from pathlib import Path

from opspilot.environments.cloudops import official_module
from opspilot.environments.taxonomy import (
    NORMALIZATION_VERSION,
    normalize_component,
    normalize_fault_type,
    public_components,
)
from opspilot.harness.reports import original_report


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
        report = report if isinstance(report, dict) else {}
        expected = self.reference(case_id)
        candidates = public_components(self.root, official_module, case_id.split("/")[0])
        prediction = {"component": report.get("component"), "fault_type": report.get("fault_type")}
        reference = {"component": expected["fault_object"], "fault_type": expected["root_cause"]}

        def canonical(values):
            return {
                "component": normalize_component(values["component"], candidates),
                "fault_type": normalize_fault_type(values["fault_type"])
                if isinstance(values["fault_type"], str)
                else values["fault_type"],
            }

        normalized_prediction, normalized_reference = canonical(prediction), canonical(reference)
        # 原始拼写来自被接受的提交；未匹配当前报告时不使用其他任务的输出。
        original = original_report(events, report)
        original_source = "report"
        if isinstance(original, dict) and {"component", "fault_type"} <= original.keys():
            candidate = {key: original[key] for key in prediction}
            if canonical(candidate) == normalized_prediction and original.get(
                "summary"
            ) == report.get("summary"):
                prediction = candidate
                original_source = "accepted_report_events" if original != report else "report"

        def match(left, right):
            component = (
                isinstance(left["component"], str)
                and bool(left["component"])
                and left["component"] == right["component"]
            )
            fault_type = (
                isinstance(left["fault_type"], str)
                and bool(left["fault_type"])
                and left["fault_type"] == right["fault_type"]
            )
            return {
                "component_accuracy": int(component),
                "fault_type_accuracy": int(fault_type),
                "joint_accuracy": int(component and fault_type),
            }

        strict = match(prediction, reference)
        normalized = match(normalized_prediction, normalized_reference)
        result = {
            "status": "completed",
            "method": "canonical_exact_match",
            "scoring_version": NORMALIZATION_VERSION,
            "reference": reference,
            "prediction": prediction,
            **normalized,
            "strict": strict,
            "normalized": normalized,
            "normalization": {
                "prediction": normalized_prediction,
                "reference": normalized_reference,
                "changes": [
                    {
                        "field": key,
                        "original": prediction[key],
                        "canonical": normalized_prediction[key],
                    }
                    for key in prediction
                    if prediction[key] != normalized_prediction[key]
                ],
                "component_catalog_source": "global_public_contract"
                if candidates
                else "unavailable_no_scope_inference",
                "original_prediction_source": original_source,
                "format_only_match": bool(
                    normalized["joint_accuracy"] and not strict["joint_accuracy"]
                ),
            },
        }
        try:
            result["process"] = self._evaluate_process(case_id, events)
            result["process_status"] = "completed"
        except (ImportError, OSError, ValueError, KeyError, TypeError):
            # 过程标注/可选依赖缺失不能吞掉已完成的最终答案评分。
            result.update(
                process=None,
                process_status="unavailable",
                process_error="process_evaluation_unavailable",
            )
        return result

    def _evaluate_process(self, case_id, events):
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
        return asdict(process)
