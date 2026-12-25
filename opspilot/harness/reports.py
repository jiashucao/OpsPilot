"""报告格式与原始提交提取；不读取标准答案，不执行诊断或语义改写。"""

import json
import re
from copy import deepcopy


def report_json_text(text):
    """仅剥离完整包裹JSON的Markdown围栏，不从解释段落中猜答案。"""
    match = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n\s*```\s*", text, re.DOTALL | re.IGNORECASE)
    return match[1].strip() if match else text


def original_report(events, fallback=None):
    """从被接受的提交读取原始参数，避开工具框架二次校验后的规范化值。"""
    result = fallback
    requests = {}
    for event in events:
        data = event.get("data", {})
        key = (event.get("run_id"), data.get("call_id"))
        raw = None
        if event.get("kind") == "tool_requested" and data.get("name") == "finish_diagnosis":
            requests[key] = data.get("arguments")
        elif (
            event.get("kind") == "tool_finished"
            and data.get("name") == "finish_diagnosis"
            and data.get("result", {}).get("ok")
        ):
            raw = requests.get(key)
        elif event.get("kind") == "llm_responded" and event.get("agent_name") == "single":
            message = data.get("message", {})
            if not message.get("tool_calls"):
                raw = message.get("content")
        if not isinstance(raw, str):
            continue
        try:
            candidate = json.loads(report_json_text(raw))
        except ValueError:
            continue
        if (
            isinstance(candidate, dict)
            and {"component", "fault_type", "summary"} <= candidate.keys()
        ):
            result = candidate
    return deepcopy(result)
