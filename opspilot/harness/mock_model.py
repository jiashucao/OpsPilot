"""按协议驱动演示的确定性 Mock；没有模型推理能力。"""

import asyncio
import json

from openai.types.chat import ChatCompletionMessage

from opspilot.harness.llm.models import LLMResponse, TokenUsage


def response(content=None, name=None, arguments=None):
    calls = (
        None
        if name is None
        else [
            {
                "id": "call_demo",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments or {}, ensure_ascii=False),
                },
            }
        ]
    )
    return LLMResponse(
        ChatCompletionMessage(role="assistant", content=content, tool_calls=calls),
        TokenUsage(10, 5, 15),
        "stop" if name is None else "tool_calls",
    )


class MockModel:
    async def chat(self, messages, tools=None):
        await asyncio.sleep(0)  # Mock 网络调用让出事件循环，便于观察真实异步调度。
        names = {t["function"]["name"] for t in tools or []}
        outputs = [m for m in messages if m["role"] == "tool"]
        if "spawn_agent" in names:
            actions = [
                (
                    "spawn_agent",
                    {
                        "name": "metric-observer",
                        "system_prompt": "验证指标证据",
                        "task": "检查连接利用率",
                        "tools": ["query_metrics"],
                        "skills": ["diagnostic-evidence"],
                        "hypothesis": "连接池耗尽",
                        "expectation": "活跃连接达到上限",
                    },
                ),
                (
                    "spawn_agent",
                    {
                        "name": "log-observer",
                        "system_prompt": "验证日志证据",
                        "task": "检查获取连接超时日志",
                        "tools": ["query_logs"],
                        "hypothesis": "连接池耗尽",
                        "expectation": "出现获取连接超时",
                    },
                ),
                ("wait_agents", {"agent_ids": ["metric-observer", "log-observer"]}),
            ]
            if "submit_feedback" in names:
                for name in ["metric-observer", "log-observer"]:
                    actions.append(
                        (
                            "submit_feedback",
                            {
                                "agent_id": name,
                                "status": "SUPPORTED",
                                "reflection": "实际观测支持连接池耗尽",
                                "replanning": "汇总两类独立证据",
                            },
                        )
                    )
            actions.append(("finish_diagnosis", self.report()))
            if not outputs:
                self._master_step = 0
            index = self._master_step
            self._master_step += 1
            if index < len(actions):
                name, args = actions[index]
                return response(name=name, arguments=args)
            return response("合成演示诊断完成")
        if "submit_candidate" in names:
            if not outputs:
                return response(
                    name="submit_candidate",
                    arguments={
                        "markdown": "---\nname: learned-evidence\ndescription: 核验连接池证据\nkind: diagnostic\n---\n"
                        "结合连接利用率与连接超时日志验证连接池假设；证据不一致时继续排查。"
                    },
                )
            return response("候选已提交，等待独立验证")
        if not outputs and "query_metrics" in names:
            return response(name="query_metrics", arguments={"service": "checkout"})
        if (
            not outputs or (len(outputs) == 1 and "query_metrics" in names)
        ) and "query_logs" in names:
            return response(name="query_logs", arguments={"service": "checkout"})
        if any(m["role"] == "system" and '"task_completion"' in m["content"] for m in messages):
            return response(
                json.dumps(
                    {
                        "task_completion": "completed",
                        "hypothesis_status": "SUPPORTED",
                        "summary": "合成工具观测已返回",
                        "actual_vs_expected": "合成观测支持连接池耗尽",
                        "evidence": [m["content"] for m in outputs],
                        "gaps": [],
                    },
                    ensure_ascii=False,
                )
            )
        return response(json.dumps(self.report(), ensure_ascii=False))

    @staticmethod
    def report():
        return {
            "component": "checkout",
            "fault_type": "connection_pool_exhaustion",
            "summary": "合成观测显示连接池满载，日志出现获取连接超时。",
            "evidence": ["active_connections=20/max_connections=20", "connection pool exhausted"],
            "recommendations": ["核查连接泄漏和连接释放逻辑", "评估连接池容量与请求并发"],
        }
