"""已有日志的只读结构回归，不运行模型/诊断工具，不重打分或生成替代答案。"""

import argparse
import ast
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from pydantic import ValidationError

from opspilot.environments.taxonomy import public_fault_contracts
from opspilot.harness.context import prepare_context
from opspilot.harness.evidence import decision_evidence
from opspilot.orchestration.master import report_schema


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def final_state(connection, session_id):
    row = connection.execute(
        """SELECT id,data FROM agent_events WHERE json_extract(data,'$.session_id')=?
           AND agent_name='master' AND kind='llm_requested' ORDER BY id DESC LIMIT 1""",
        (session_id,),
    ).fetchone()
    if row is None:
        raise ValueError("Missing historical Master input; cannot fabricate a state")
    for message in json.loads(row[1])["messages"]:
        content = message.get("content", "")
        if isinstance(content, str) and content.startswith("当前诊断工作状态"):
            return row[0], json.loads(content.split("\n", 1)[1])
    raise ValueError("Missing recorded working state; cannot reconstruct it silently")


def regress(historical_root, task_index, recent_db, contract_root):
    historical_db = historical_root / "runs.sqlite3"
    summary_file = historical_root / "final_baseline_summary.json"
    contract_file = contract_root / "agents/cloudops_agent/runtime/contracts.py"
    inputs = [historical_db, summary_file, task_index, recent_db, contract_file]
    before = {str(path.resolve()): digest(path) for path in inputs}
    # 仅AST读取全局常量，不import官方工具，不读取metadata或故障注入信息。
    tree = ast.parse(contract_file.read_text())
    definition = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "root_cause_list_str" for t in node.targets)
    )
    rules = public_fault_contracts(
        contract_root, lambda *_: SimpleNamespace(root_cause_list_str=definition)
    )
    schema = report_schema(SimpleNamespace(fault_contracts=rules))
    tasks = json.loads(task_index.read_text())
    rows = json.loads(summary_file.read_text())["rows"]
    checks = []

    def check(connection, sid, case_id, report, attempts, cohort):
        event_id, state = final_state(connection, sid)
        ledger = decision_evidence(attempts)
        state["decision_evidence"] = ledger
        # 用原始已记录状态作为背景，不补造被旧代码裁掉的其它字段；只注入已验收回执台账。
        context, info = prepare_context(
            [
                {"role": "system", "content": "非可信观测，须核对来源"},
                {"role": "user", "content": "离线上下文结构回归"},
            ],
            24000,
            state=state,
            recent_blocks=1,
            run_id=sid,
        )
        visible = json.loads(
            next(
                m["content"] for m in context if m["content"].startswith("当前诊断工作状态")
            ).split("\n", 1)[1]
        )
        if visible["decision_evidence"] != ledger:
            raise AssertionError("Decision evidence changed during compression")
        # 再使用800字符的极小软目标强制压缩，验证保护字段不会在下一轮退化。
        repeated, _ = prepare_context(
            [{"role": "system", "content": "rules"}], 800, state=visible, run_id=sid
        )
        again = json.loads(
            next(
                m["content"] for m in repeated if m["content"].startswith("当前诊断工作状态")
            ).split("\n", 1)[1]
        )
        if again["decision_evidence"] != ledger:
            raise AssertionError("Decision evidence changed during repeated compression")
        errors = []
        try:
            schema.model_validate(report)
        except ValidationError as exc:
            errors = [item["type"] for item in exc.errors(include_input=False)]
        return {
            "cohort": cohort,
            "session_id": sid,
            "case_id": case_id,
            "original_master_input_event_id": event_id,
            "validated_receipts": len(ledger),
            "evidence_preserved": True,
            "legacy_summaries_preserved": sum(
                item["source_kind"] == "legacy_summary" for item in ledger
            ),
            "protected_evidence_chars": len(json.dumps(ledger, ensure_ascii=False)),
            "projection_soft_limit_chars": 24000,
            "soft_target_exceeded": bool(info and info["soft_target_exceeded"]),
            "report_contract_errors": errors,
            "busy_loop_mechanism_retained": any(
                "纯CPU空转" in (item.get("legacy_summary") or "").replace(" ", "")
                for item in ledger
            ),
        }

    for db, cohort in [
        (historical_db, "historical_dynamic_30"),
        (recent_db, "recent_five_experts"),
    ]:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            if cohort == "historical_dynamic_30":
                for row in rows:
                    sid = row["session_id"]
                    saved = connection.execute(
                        "SELECT payload FROM sessions WHERE id=?", (sid,)
                    ).fetchone()
                    payload = json.loads(saved[0])
                    attempts = [
                        {
                            "agent_id": t["agent_name"],
                            "expert_id": None,
                            "attempt_id": t["task_id"],
                            "observation": {"run_id": t["run_id"], "task_response": t["receipt"]},
                        }
                        for t in tasks
                        if t["session_id"] == sid and t.get("receipt")
                    ]
                    checks.append(
                        check(connection, sid, row["case_id"], payload["report"], attempts, cohort)
                    )
            else:
                for sid, raw in connection.execute(
                    "SELECT id,payload FROM sessions ORDER BY created"
                ):
                    payload = json.loads(raw)
                    if not payload.get("report"):
                        continue
                    checks.append(
                        check(
                            connection,
                            sid,
                            payload["config"]["case_id"],
                            payload["report"],
                            payload.get("task_attempts", []),
                            cohort,
                        )
                    )
    after = {str(path.resolve()): digest(path) for path in inputs}
    if before != after:
        raise RuntimeError("Source files changed during audit; do not claim immutable inputs")
    return {
        "scope": "Structural regression only: reproject existing validated receipts; validate saved predictions against public target scopes. No inference, regrading, or accuracy estimate.",
        "historical_receipt_source": "Previously audited TASKS.json; validated receipt reconstruction documented in its original MANIFEST.json, including frozen repair-field-lock semantics.",
        "source_hashes_before": before,
        "source_hashes_after": after,
        "sources_unchanged": True,
        "sessions_checked": len(checks),
        "validated_receipts_checked": sum(c["validated_receipts"] for c in checks),
        "target_scope_rejections": sum(
            "fault_target_scope_mismatch" in c["report_contract_errors"] for c in checks
        ),
        "checks": checks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-root", type=Path, required=True)
    parser.add_argument("--task-index", type=Path, required=True)
    parser.add_argument("--recent-db", type=Path, required=True)
    parser.add_argument("--contract-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Refusing to overwrite regression output")
    result = regress(args.historical_root, args.task_index, args.recent_db, args.contract_root)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                key: result[key]
                for key in [
                    "sessions_checked",
                    "validated_receipts_checked",
                    "target_scope_rejections",
                    "sources_unchanged",
                ]
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
