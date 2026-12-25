"""只读检查旧补查协议覆盖，并用人工审阅探针验证路由准入；不生成模型诊断。"""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from opspilot.harness.context import prepare_context
from opspilot.harness.tools import Tool, ToolRegistry, ToolRejected
from opspilot.orchestration.investigation import EvidenceRequest, validate_request


class RecordedArguments(BaseModel):
    model_config = ConfigDict(extra="allow")


async def forbidden_handler(_):
    raise AssertionError("Offline regression must never execute a diagnostic handler")


def connect(path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.execute("BEGIN")
    return connection


def review_dispatches(connection, sid):
    pending, collected, result = {}, False, []
    for eid, run, step, kind, raw in connection.execute(
        """SELECT id,run_id,step,kind,data FROM agent_events
           WHERE json_extract(data,'$.session_id')=? AND agent_name='master'
           AND kind IN ('tool_requested','tool_finished') ORDER BY id""",
        (sid,),
    ):
        data = json.loads(raw)
        key = (run, step, data.get("call_id"))
        if kind == "tool_requested":
            pending[key] = (eid, data)
            continue
        request_id, request = pending.pop(key, (None, {}))
        if not data.get("result", {}).get("ok"):
            continue
        name = request.get("name")
        if name == "wait_agents":
            collected = True
        elif name in {"spawn_agent", "assign_task"}:
            args = json.loads(request["arguments"])
            inquiry = args.get("evidence_request")
            if inquiry:
                EvidenceRequest.model_validate(inquiry)
            result.append(
                {
                    "request_event_id": request_id,
                    "operation": name,
                    "followup_after_wait": collected or name == "assign_task",
                    "structured_request_present": inquiry is not None,
                    "legacy_evidence_gap_present": bool(args.get("evidence_gap")),
                }
            )
    return result


def probes():
    # 人工审阅既有可见症状后写的结构探针，不是旧模型生成的补查，不是运行时按case_id的规则。
    return [
        {
            "name": "missing_service_creation_evidence",
            "session_id": "1dc19fe6efeb4678ae3f40de796dc36f",
            "source_event_id": 3182,
            "request": {
                "missing_evidence": "工作负载存在但Service缺失，尚缺对象创建限制的观测",
                "candidates": ["配额阻止创建", "清单缺项或对象被移除"],
                "expert_id": "workload_config",
                "checks": [
                    {
                        "tool": "GetResources",
                        "arguments": {"namespace": "boutique", "resource_type": "resourcequota"},
                        "target": "boutique命名空间创建配额",
                        "outcomes": {
                            "配额阻止创建": "used达到hard提供限制线索，仍需创建事件交叉验证",
                            "清单缺项或对象被移除": "配额有余量时继续核对清单/事件，不据此直接认定删除",
                        },
                    }
                ],
                "if_unavailable": "无配额快照或创建事件时保留创建原因未定，不停在DNS症状归因",
            },
        },
        {
            "name": "http_404_gateway_configuration",
            "session_id": "2ef4fc81d3814d30922f8229bf7c2ced",
            "source_tool": "GetAlerts",
            "source_contains": "/api/v1/travelservice/trips/left",
            "request": {
                "missing_evidence": "特定HTTP路径404，缺网关匹配路径与转发目标的配置核查",
                "candidates": ["网关转发目标不匹配", "下游自身返回404"],
                "expert_id": "service_network",
                "checks": [
                    {
                        "tool": "DescribeResource",
                        "arguments": {
                            "resource_type": "configmaps",
                            "name": "ts-gateway-service-config",
                            "namespace": "train-ticket",
                        },
                        "target": "网关配置中的travel路径与URI；配置名称来自此前人工离线审阅",
                        "outcomes": {
                            "网关转发目标不匹配": "匹配路径与URI指向的服务不一致",
                            "下游自身返回404": "路径与目标一致时仍需下游响应/路由证据，不能仅凭TCP成功认定",
                        },
                    }
                ],
                "if_unavailable": "ConfigMap快照缺失则保留路由未验证，不改判为DNS故障",
            },
        },
    ]


def regress(historical_db, recent_db):
    paths = [historical_db, recent_db]
    before = {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    registry, schema_sources, cohorts = ToolRegistry(), {}, []
    with closing(connect(recent_db)) as connection:
        for eid, raw in connection.execute(
            "SELECT id,data FROM agent_events WHERE kind='llm_requested' ORDER BY id"
        ):
            for schema in json.loads(raw).get("tool_schemas") or []:
                function = schema["function"]
                name = function["name"]
                if name not in {"GetResources", "DescribeResource"} or name in registry.names():
                    continue
                registry.register(
                    Tool(
                        name,
                        "Existing recorded public schema",
                        RecordedArguments,
                        forbidden_handler,
                        input_schema=function["parameters"],
                    )
                )
                schema_sources[name] = {"database": str(recent_db), "event_id": eid}
    checks = []
    for db in paths:
        with closing(connect(db)) as connection:
            rows = []
            for sid, raw in connection.execute("SELECT id,payload FROM sessions ORDER BY created"):
                payload = json.loads(raw)
                dispatches = review_dispatches(connection, sid)
                rows.append(
                    {
                        "session_id": sid,
                        "case_id": payload["config"]["case_id"],
                        "dispatches": dispatches,
                    }
                )
            cohorts.append(
                {
                    "database": str(db),
                    "sessions": rows,
                    "accepted_dispatches": sum(len(r["dispatches"]) for r in rows),
                    "followups_after_wait": sum(
                        d["followup_after_wait"] for r in rows for d in r["dispatches"]
                    ),
                    "unstructured_legacy_followups": sum(
                        d["followup_after_wait"] and not d["structured_request_present"]
                        for r in rows
                        for d in r["dispatches"]
                    ),
                }
            )
            if db != historical_db:
                continue
            for probe in probes():
                if "source_event_id" in probe:
                    raw = connection.execute(
                        "SELECT data FROM agent_events WHERE id=? AND json_extract(data,'$.session_id')=?",
                        (probe["source_event_id"], probe["session_id"]),
                    ).fetchone()
                    assert raw and "NotFound" in json.loads(raw[0])["result"]["data"]
                    source_ids = [probe["source_event_id"]]
                else:
                    source_ids = [
                        eid
                        for eid, raw in connection.execute(
                            "SELECT id,data FROM agent_events WHERE json_extract(data,'$.session_id')=? AND kind='tool_finished'",
                            (probe["session_id"],),
                        )
                        if json.loads(raw).get("name") == probe["source_tool"]
                        and probe["source_contains"]
                        in str(json.loads(raw).get("result", {}).get("data", ""))
                    ]
                    assert source_ids, "Missing recorded symptom; do not fabricate the probe basis"
                request = EvidenceRequest.model_validate(probe["request"])
                validated = validate_request(request, request.expert_id, registry)
                ledger = [{"request": validated, "source_session_id": probe["session_id"]}]
                context, _ = prepare_context(
                    [{"role": "system", "content": "rules"}],
                    800,
                    state={"evidence_requests": ledger, "background": "x" * 10000},
                )
                visible = json.loads(
                    next(
                        m["content"] for m in context if m["content"].startswith("当前诊断工作状态")
                    ).split("\n", 1)[1]
                )
                assert visible["evidence_requests"] == ledger
                try:
                    validate_request(request, "application_logs", registry)
                except ToolRejected as exc:
                    assert exc.code == "evidence_expert_mismatch"
                else:
                    raise AssertionError("Mismatched expert was not rejected")
                checks.append(
                    {
                        "name": probe["name"],
                        "basis_event_ids": source_ids,
                        "source_session_id": probe["session_id"],
                        "author": "offline_review_fixture_not_historical_model",
                        "request": validated,
                        "recorded_schema_and_expert_permissions_valid": True,
                        "compression_preserved": True,
                        "mismatched_expert_rejected": True,
                    }
                )
    assert registry.executed_calls == 0
    after = {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    if before != after:
        raise RuntimeError("Source database changed during regression")
    return {
        "scope": "Protocol/permission/context regression only. Legacy requests are not rewritten; review probes do not prove autonomous routing or diagnostic accuracy.",
        "cohorts": cohorts,
        "schema_sources": schema_sources,
        "review_probes": checks,
        "diagnostic_handlers_executed": 0,
        "sources_unchanged": True,
        "hashes_before": before,
        "hashes_after": after,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-db", type=Path, required=True)
    parser.add_argument("--recent-db", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Refusing to overwrite regression output")
    result = regress(args.historical_db, args.recent_db)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                "sessions": sum(len(c["sessions"]) for c in result["cohorts"]),
                "review_probes": len(result["review_probes"]),
                "legacy_followups_without_structured_request": sum(
                    c["unstructured_legacy_followups"] for c in result["cohorts"]
                ),
                "sources_unchanged": True,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
