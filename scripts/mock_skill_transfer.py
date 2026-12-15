"""纯合成/脚本模型演示：验证漏检经验能进入不同任务的实际取证链，不测真实LLM能力。"""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.learning import record_missed_issue
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.skills import SkillLoader
from opspilot.harness.agent import AgentSpec, AgentTask
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import Tool, ToolRegistry
from opspilot.orchestration.service import DiagnosisService
from opspilot.persistence.sessions import SessionEvents

BASE = "---\nname: probe-diagnosis\ndescription: 核对重启证据\nkind: diagnostic\n---\n先了解运行状态，基于观测作答；证据不足回答unknown。\n"
FAMILY = "probe_protocol_mismatch"


class Empty(BaseModel):
    pass


class ScriptedDiagnoser:
    """有意编写的策略跟随模型。诊断取决于实际工具字段，不能当真实模型进化证据。"""

    def __init__(self, force_probe=False):
        self.force_probe = force_probe

    async def chat(self, messages, tools=None):
        observed = [m for m in messages if m["role"] == "tool"]
        if not observed:
            instruction = messages[0]["content"]
            return response(
                name="read_probe"
                if self.force_probe or "read_probe" in instruction
                else "read_status"
            )
        data = json.loads(observed[-1]["content"])["data"]
        if "liveness_protocol" not in data:
            return response("unknown")
        return response(
            FAMILY if data["liveness_protocol"] != data["server_protocol"] else "no_mismatch"
        )


class ScriptedEvolution:
    async def chat(self, messages, tools=None):
        context = next(
            json.loads(m["content"])
            for m in messages
            if m["role"] == "user"
            and m.get("content", "").startswith("{")
            and '"confirmed_missed_issues"' in m["content"]
        )
        signal = context["confirmed_missed_issues"][0]
        skill = context["current_skills"][0] if context["current_skills"] else None
        return response(
            name="submit_candidate",
            arguments={
                "skill_name": skill["name"] if skill else "probe-diagnosis",
                "base_digest": skill["base_digest"] if skill else None,
                **(
                    {}
                    if skill
                    else {"kind": "diagnostic", "description": "重启场景下探针与监听协议核验"}
                ),
                "changes": [
                    {
                        "action": "add",
                        "rule_id": "PROBE-PROTOCOL",
                        "feedback_id": signal["id"],
                        "source_sessions": sorted(
                            {signal["source_session_id"], signal["observation_session_id"]}
                        ),
                        "evidence": signal["evidence"],
                        "condition": "重启且出现探针失败时",
                        "instruction": "调用read_probe核对liveness_protocol与server_protocol；协议不同才判协议不匹配，协议相同则不作该归因。",
                        "verification": "探针与实际监听协议的直接观测不一致，并与重启症状相符。",
                    }
                ],
            },
        )


async def run_demo(directory, *, existing_skill=True):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    skills = directory / "skills"
    skills.mkdir()
    if existing_skill:
        (skills / "probe-diagnosis").mkdir()
        (skills / "probe-diagnosis" / "SKILL.md").write_text(BASE)
    baseline = BASE if existing_skill else ""
    service = DiagnosisService(directory / "sessions.sqlite3", skills)
    rows = []

    async def diagnose(
        case, service_name, port, server_protocol, markdown, *, source=False, force_probe=False
    ):
        registry = ToolRegistry()

        async def status(_):
            return {"service": service_name, "restart_count": 5, "probe_failed": True}

        async def probe(_):
            return {
                "service": service_name,
                "port": port,
                "liveness_protocol": "HTTP",
                "server_protocol": server_protocol,
                "observation": "HTTP probe targets gRPC listener"
                if server_protocol == "gRPC"
                else "HTTP probe targets HTTP listener",
            }

        registry.register(Tool("read_status", "读取运行状态", Empty, status))
        registry.register(Tool("read_probe", "读取探针与实际监听协议", Empty, probe))
        sid = f"{case}-{len(rows)}"
        service.sessions.put(
            sid,
            "running",
            {
                "query": f"诊断{service_name}重启原因",
                "config": {"case_id": case, "split": "accumulation" if source else "validation"},
            },
        )
        result = await AgentRuntime(
            ScriptedDiagnoser(force_probe=force_probe), registry, SessionEvents(service.events, sid)
        ).run(
            AgentSpec(
                name="diagnoser",
                system_prompt="根据工具观测诊断。\n" + (markdown or ""),
                tools=registry.names(),
            ),
            AgentTask(description=f"诊断{service_name}重启原因"),
        )
        row = {
            "session_id": sid,
            "case_id": case,
            "service": service_name,
            "port": port,
            "status": result.state.value,
            "answer": result.answer,
            "model_calls": sum(e.kind == "llm_requested" for e in result.events),
            "tools": [e.data["name"] for e in result.events if e.kind == "tool_requested"],
            "score": int(result.answer == FAMILY)
            if server_protocol == "gRPC"
            else int(result.answer != FAMILY),
            "problem_family": FAMILY if server_protocol == "gRPC" else "normal_protocol",
        }
        rows.append(row)
        service.sessions.put(
            sid,
            row["status"],
            {
                "query": f"诊断{service_name}重启原因",
                "config": {"case_id": case, "split": "accumulation" if source else "validation"},
                "report": {"fault_type": result.answer},
            },
        )
        return row

    source = await diagnose("training", "source-alpha", 3550, "gRPC", baseline, source=True)
    witness = await diagnose(
        "training", "source-alpha", 3550, "gRPC", baseline, source=True, force_probe=True
    )
    signal = record_missed_issue(
        service,
        source["session_id"],
        {
            "confirmed": True,
            "confirmed_by": "evaluator",
            "problem_family": FAMILY,
            "missed_problem": "探针协议不匹配",
            "failure_kind": "missing_check",
            "observation_session_id": witness["session_id"],
            "failure_reason": "旧版仅读取运行状态，未核对探针与监听协议；同案例复核取得不一致观测。",
            "corrective_check": "重启并伴随探针失败时核对探针协议与进程监听协议；协议相同不作此归因。",
            "evidence": "HTTP probe targets gRPC listener",
        },
    )
    version = (
        await EvolutionEngine(service).propose(
            ScriptedEvolution(), [source["session_id"], witness["session_id"]]
        )
    )[0]
    candidate = service.skills.get(version)
    assert "source-alpha" not in candidate["markdown"] and "3550" not in candidate["markdown"]
    matrix = {
        "probe-b": ("orders-beta", 9000, "gRPC"),
        "clean-c": ("normal-gamma", 7000, "HTTP"),
        "probe-d": ("payments-delta", 11111, "gRPC"),
        "clean-e": ("normal-epsilon", 8088, "HTTP"),
    }

    async def evaluate(case, markdown):
        name, port, protocol = matrix[case]
        return await diagnose(case, name, port, protocol, markdown)

    result = await validate_candidate(
        EvolutionEngine(service),
        version,
        DatasetSplits(accumulation=["training"], validation=list(matrix)),
        evaluate,
        confirmation_ids=["probe-d", "clean-e"],
    )
    active = SkillLoader(skills, service.skills).load("probe-diagnosis")
    followup = await diagnose("followup", "shipping-zeta", 9999, "gRPC", active)
    payload = {
        "scope": "SCRIPTED MOCK ONLY: runtime wiring, not real LLM/Benchmark improvement",
        "operation": "append" if existing_skill else "create",
        "source": source,
        "witness": witness,
        "feedback": signal,
        "validation": result,
        "followup": followup,
        "rows": rows,
        "version": service.skills.get(version),
        "original_preserved": (skills / "probe-diagnosis" / "SKILL.md").read_text() == BASE
        if existing_skill
        else not list(skills.glob("*/SKILL.md")),
    }
    (directory / "BASELINE_SKILL.md").write_text(baseline)
    (directory / "CANDIDATE_SKILL.md").write_text(candidate["markdown"])
    (directory / "changes.diff").write_text(json.loads(candidate["provenance"])["diff"])
    (directory / "RESULT.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    (directory / "README.md").write_text(
        "纯合成环境与脚本模型。演示经验触发新工具取证并改变输出；不是实际LLM效果或统计提升证据。\n"
    )
    return payload


if __name__ == "__main__":
    import asyncio

    parser = argparse.ArgumentParser()
    parser.add_argument("--no-existing-skill", action="store_true", help="验证从无到有创建Skill")
    parser.add_argument(
        "--output",
        default="results/mock-skill-transfer-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"),
    )
    args = parser.parse_args()
    result = asyncio.run(run_demo(args.output, existing_skill=not args.no_existing_skill))
    print(
        json.dumps(
            {
                "output": args.output,
                "scope": result["scope"],
                "accepted": result["validation"]["accepted"],
                "newly_found": result["validation"]["validation"]["newly_detected_cases"]
                + result["validation"]["confirmation"]["newly_detected_cases"],
            },
            ensure_ascii=False,
        )
    )
