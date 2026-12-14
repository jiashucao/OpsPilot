"""手动真实模型专项验证；只有传 --real 才执行，会产生 API 费用。"""

import argparse
import asyncio
import json
from pathlib import Path

from opspilot.config import Settings
from opspilot.environments.mock import MockEnvironment
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig


class ObservableClient(LLMClient):
    async def chat(self, messages, tools=None):
        try:
            result = await super().chat(messages, tools)
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "api_error_type": type(exc).__name__,
                        "http_status": getattr(exc, "status_code", None),
                    }
                ),
                flush=True,
            )
            raise
        print(
            json.dumps(
                {
                    "finish_reason": result.finish_reason,
                    "tokens": result.usage.total_tokens if result.usage else None,
                    "requested_tools": [
                        c.function.name
                        for c in result.message.tool_calls or []
                        if c.type == "function"
                    ],
                }
            ),
            flush=True,
        )
        return result


async def run(args):
    settings = Settings()
    # 专项测试限定请求重试，避免故障期间长时间重试和不可控消耗。
    settings = settings.model_copy(update={"llm_max_retries": 0})
    environment = MockEnvironment()
    environment.query = (
        "真实模型自反馈验证（合成环境）：checkout 服务响应慢并出现数据库连接超时。"
        "请先将 CPU 饱和作为待验证的初始假设，分配任务时给出可检验的预期观测。"
        "初始假设不是事实；根据工具的实际观测提交显式反馈。若被反驳，反思并调整假设，"
        "重新分配任务获取额外证据，最终基于观测提交诊断报告。不得把初始假设直接当结论。"
    )
    service = DiagnosisService()
    async with ObservableClient(settings) as client:
        result = await service.run(
            client,
            environment,
            RunConfig(
                mode="feedback",
                max_model_calls=args.max_calls,
                max_tokens=args.max_tokens,
                timeout=args.timeout,
                max_agents=4,
                concurrency=2,
                case_id="real-model-synthetic-feedback",
            ),
        )
    events = service.events.session_events(result["id"])
    calls = [e["data"]["name"] for e in events if e["kind"] == "tool_requested"]
    summary = {
        "session": result,
        "environment": "synthetic (not Cloud-OpsBench)",
        "feedback_states": [f["status"] for f in result.get("feedback", [])],
        "assign_task_calls": calls.count("assign_task"),
        "tool_errors": [
            e["data"]
            for e in events
            if e["kind"] == "tool_finished" and not e["data"]["result"].get("ok")
        ],
    }
    path = Path("results/real-feedback-validation.json")
    if path.exists():
        previous = json.loads(path.read_text())
        archive = Path("results") / ("real-feedback-" + previous["session"]["id"] + ".json")
        if not archive.exists():
            archive.write_text(json.dumps(previous, ensure_ascii=False, indent=2))
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    print("Saved:", path)
    return result["status"] == "completed"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", required=True)
    parser.add_argument("--max-tokens", type=int, help="可选累计Token软限，默认不限")
    parser.add_argument("--max-calls", type=int, help="可选模型调用上限，默认不限")
    parser.add_argument("--timeout", type=float, default=600)
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(run(args)) else 1)
