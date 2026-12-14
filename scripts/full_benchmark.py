"""全量评测采集；先prepare再显式run --real --total-token-limit；可恢复已完成案例。"""

import argparse
import asyncio
import fcntl
import json
import os
from pathlib import Path
from uuid import uuid4

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.batch import (
    atomic_json,
    deviation_flags,
    expectation_records,
    prepare,
    source_hash,
)
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.harness.budget import BudgetExceeded
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig


class BatchModel:
    """记录累计用量；只按Token停止线准入，不做人民币计费或费用预留。"""

    def __init__(self, client, ledger, path, limit):
        self.client, self.ledger, self.path, self.limit = client, ledger, path, limit
        self.model = client.model
        ledger.setdefault("in_flight", 0)

    async def chat(self, messages, tools=None):
        if self.limit is not None and self.ledger["tokens"] >= self.limit:
            raise BudgetExceeded("batch_token_stop_line")
        self.ledger["in_flight"] += 1
        self.ledger["requests"] += 1
        atomic_json(self.path, self.ledger)
        try:
            result = await self.client.chat(messages=messages, tools=tools)
            if result.usage is None:
                self.ledger["unknown_usage"] = True
            else:
                self.ledger["tokens"] += result.usage.total_tokens
            return result
        except BaseException:
            # 保留用量不完整的事实，不因未知费用阻断其他模型请求。
            self.ledger["unknown_usage"] = True
            raise
        finally:
            self.ledger["in_flight"] -= 1
            atomic_json(self.path, self.ledger)


def write_review_index(directory):
    ranked = []
    for path in (directory / "accumulation").glob("*.json"):
        flags = deviation_flags(json.loads(path.read_text()))
        if flags and flags["review_priority"] > 0:
            ranked.append(flags)
    ranked.sort(key=lambda row: (-row["review_priority"], row["case_id"]))
    atomic_json(directory / "review_ranked.json", ranked)


async def run(directory, limit):
    directory = Path(directory).resolve()
    plan = json.loads((directory / "plan.json").read_text())
    if source_hash() != plan["source_hash"]:
        raise RuntimeError(
            "Core/skills changed since plan; create a new batch instead of mixing versions"
        )
    lock = (directory / "runner.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    lock.write(str(os.getpid()) + "\n")
    lock.flush()
    service = DiagnosisService(directory / "runs.sqlite3")
    service.sessions.bind_splits(plan["splits"])
    for split in ["accumulation", "validation", "test"]:
        (directory / split).mkdir(exist_ok=True)
    state_path = directory / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    ledger_path = directory / "usage.json"
    ledger = (
        json.loads(ledger_path.read_text())
        if ledger_path.exists()
        else {"tokens": 0, "requests": 0, "unknown_usage": False}
    )
    if ledger.get("in_flight", 0):
        ledger["unknown_usage"] = True
        ledger["unresolved_requests"] = ledger.get("unresolved_requests", 0) + ledger["in_flight"]
        ledger["in_flight"] = 0
    settings = Settings().model_copy(update={"llm_max_retries": 0, "llm_max_output_tokens": 8192})
    if state.get("_model") not in {None, settings.llm_model}:
        raise RuntimeError("Model differs from previous batch execution")
    state["_model"] = settings.llm_model
    rows = [value for key, value in state.items() if not key.startswith("_")]
    # 上次中途退出的案例不自动重付费重跑；留下interrupted及对应原始轨迹。
    for row in rows:
        if row["status"] == "running":
            row["status"] = "interrupted"
            row["error"] = "runner_interrupted_no_automatic_retry"
    atomic_json(state_path, state)

    def progress(status, current=None):
        if status != "running":
            write_review_index(directory)
        completed = [
            v for k, v in state.items() if not k.startswith("_") and v["status"] != "running"
        ]
        atomic_json(
            directory / "progress.json",
            {
                "state": status,
                "current": current,
                "completed": len(completed),
                "total": len(plan["cases"]),
                "tokens": ledger["tokens"],
                "requests": ledger["requests"],
                "total_token_stop_line": limit,
                "model": settings.llm_model,
                "usage_complete": not ledger.get("unknown_usage", False),
            },
        )

    evaluator = CloudOpsEvaluator(plan["root"])
    async with LLMClient(settings) as client:
        model = BatchModel(client, ledger, ledger_path, limit)
        for case in plan["cases"]:
            case_id = case["case_id"]
            if case_id in state:
                continue
            if limit is not None and ledger["tokens"] >= limit:
                progress("token_stop_line")
                return
            if source_hash() != plan["source_hash"]:
                progress("source_changed")
                return
            sid = uuid4().hex
            state[case_id] = {
                "case_id": case_id,
                "split": case["split"],
                "session_id": sid,
                "status": "running",
            }
            atomic_json(state_path, state)
            progress("running", case_id)
            print("START " + case_id + " " + case["split"], flush=True)
            config = RunConfig.model_validate(
                {**plan["config"], "case_id": case_id, "split": case["split"]}
            )
            environment = CloudOpsEnvironment(plan["root"], case_id, case["query"])
            record = await service.run(model, environment, config, session_id=sid)
            events = service.events.session_events(sid)
            try:
                score = evaluator.evaluate(case_id, record.get("report"), events)
                evaluation_error = None
                constraints = {
                    "expected_type_in_catalog": evaluator.reference(case_id)["root_cause"]
                    in environment.fault_types
                }
            except Exception:  # noqa: BLE001 - 单例评测异常单列，不伪造分数也不丢弃该例。
                score = None
                evaluation_error = "evaluation_failed"
                constraints = {}
            row = {
                "case_id": case_id,
                "split": case["split"],
                "session_id": sid,
                "status": record["status"],
                "error": record["error"],
                "metrics": record["metrics"],
                "evaluation": score,
                "evaluation_error": evaluation_error,
                "evaluation_constraints": constraints,
                "expectations": expectation_records(events),
                "feedback": record.get("feedback", []),
                "report": record.get("report"),
            }
            atomic_json(directory / case["split"] / (case_id.replace("/", "__") + ".json"), row)
            state[case_id] = {
                k: row[k] for k in ["case_id", "split", "session_id", "status", "error", "metrics"]
            }
            atomic_json(state_path, state)
            service.sessions.put(sid, record["status"], {**record, "evaluation": score})
            # 只对积累集生成供后续调整使用的审查清单。测试结果不混入排序。
            flags = deviation_flags(row)
            if flags and flags["review_priority"] > 0:
                with (directory / "review_candidates.jsonl").open("a") as output:
                    output.write(json.dumps(flags, ensure_ascii=False) + "\n")
            progress("running", case_id)
            print("DONE " + case_id + " " + record["status"], flush=True)
        progress("completed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--root", required=True)
    prep.add_argument("--output", required=True)
    execute = commands.add_parser("run")
    execute.add_argument("--directory", required=True)
    execute.add_argument("--real", action="store_true", required=True)
    execute.add_argument("--total-token-limit", type=int, help="累计Token软限；省略则不限")
    args = parser.parse_args()
    if args.command == "prepare":
        plan = prepare(args.root, args.output)
        print(
            json.dumps(
                {
                    "cases": len(plan["cases"]),
                    "splits": {k: len(v) for k, v in plan["splits"].items()},
                    "nominal_tokens": plan["nominal_tokens"],
                },
                ensure_ascii=False,
            )
        )
    else:
        if args.total_token_limit is not None and args.total_token_limit <= 0:
            raise ValueError("Positive cumulative stop line required")
        asyncio.run(run(args.directory, args.total_token_limit))
