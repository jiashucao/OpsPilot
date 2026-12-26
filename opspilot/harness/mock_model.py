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


def mock_evidence_review(messages, arguments):
    """仅用于合成脚本的协议回执；不宣称模型自动完成语义复核。"""
    state = {}
    for message in messages:
        text = message.get("content") or ""
        if text.startswith("当前诊断工作状态"):
            state = json.loads(text.split("\n", 1)[1])
    target = next(
        (r for r in state.get("review_requirements", []) if r["agent_id"] == arguments["agent_id"]),
        {},
    )
    audit = target.get("audit", {})
    sources = audit.get("tool_evidence", [])
    citations = [
        {
            "evidence_ref": c["evidence_ref"],
            "quote": "",
            "claim": "合成脚本读取的实际工具返回，候选比较由测试脚本预设",
            "kind": "observation",
        }
        for c in sources[:12]
        if c.get("quality") not in {"unfinished", "failed"}
    ]
    refs = {c["evidence_ref"]: c for c in sources}
    checks = []
    for check in audit.get("checks", []):
        matched = [refs[r] for r in check["matched_refs"] if r in refs]
        usable = [
            c["evidence_ref"]
            for c in matched
            if c["quality"] in {"available", "empty_result", "object_absent"}
        ]
        checks.append(
            {
                "check_index": check["check_index"],
                "status": "answered" if usable else "inconclusive" if matched else "not_performed",
                "evidence_refs": usable[:1],
                "reason": "按实际合成执行记录核对查询覆盖，语义不作为真实模型评测",
            }
        )
    desired = arguments.get("disposition") or (
        "evidence_sufficient" if arguments["status"] == "SUPPORTED" else "followup"
    )
    gap = {
        "evidence_sufficient": "answered",
        "followup": "needs_followup",
        "unverifiable": "unverifiable",
        "execution_blocked": "execution_blocked",
    }[desired]
    if target.get("state") != "completed":
        gap = "execution_blocked"
    elif any(c["status"] != "answered" for c in checks) and gap == "answered":
        gap = "unverifiable"
    return {
        "citations": citations,
        "checks": checks,
        "candidate_comparison": "比较合成脚本中的预期与实际返回；这不是实际模型的语义诊断效果。",
        "gap_status": gap,
        "resolved_uncertainties": [
            {
                "uncertainty": u,
                "evidence_refs": [citations[0]["evidence_ref"]],
                "reason": "合成脚本的新查询提供原缺口观测；不代表真实模型语义评测",
            }
            for u in [item["uncertainty_id"] for item in target.get("prior_uncertainty_ids", [])]
        ]
        if gap == "answered" and citations
        else [],
        "remaining_uncertainties": []
        if gap == "answered"
        else ["仍需判别证据，或当前工具无法验证"],
    }


class MockModel:
    async def chat(self, messages, tools=None):
        await asyncio.sleep(0)  # Mock 网络调用让出事件循环，便于观察真实异步调度。
        names = {t["function"]["name"] for t in tools or []}
        outputs = [m for m in messages if m["role"] == "tool"]
        if any(
            "你是微服务诊断 Master" in m.get("content", "")
            for m in messages
            if m["role"] == "system"
        ):
            actions = [
                (
                    "spawn_agent",
                    {
                        "name": "metric-observer",
                        "expert_id": "workload_config",
                        "task": "检查连接利用率",
                        "skills": ["diagnostic-evidence"],
                        "hypothesis": "连接池耗尽",
                        "expectation": "活跃连接达到上限",
                    },
                ),
                (
                    "spawn_agent",
                    {
                        "name": "log-observer",
                        "expert_id": "application_logs",
                        "task": "检查获取连接超时日志",
                        "skills": ["diagnostic-evidence"],
                        "hypothesis": "连接池耗尽",
                        "expectation": "出现获取连接超时",
                    },
                ),
                ("wait_agents", {"agent_ids": ["metric-observer", "log-observer"]}),
            ]
            if any(
                "自反馈执行协议" in m.get("content", "") for m in messages if m["role"] == "system"
            ):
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
                if name == "submit_feedback":
                    args = {**args, "review": mock_evidence_review(messages, args)}
                return response(name=name, arguments=args)
            return response("合成演示诊断完成")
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
