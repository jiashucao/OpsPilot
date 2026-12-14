"""手动真实 Cloud-OpsBench 诊断；--real 必填，答案仅在执行结束后评测。"""

import argparse
import asyncio
import json
from pathlib import Path

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.validate_real_feedback import ObservableClient


async def run(args):
    evaluator = CloudOpsEvaluator(args.root)
    environment = CloudOpsEnvironment(args.root, args.case, evaluator.query(args.case))
    service = DiagnosisService("results/manual-console.sqlite3")
    settings = Settings().model_copy(update={"llm_max_retries": 0})
    async with ObservableClient(settings) as model:
        row = await service.run(
            model,
            environment,
            RunConfig(
                mode="feedback",
                case_id=args.case,
            ),
        )
    score = evaluator.evaluate(
        args.case, row.get("report"), service.events.session_events(row["id"])
    )
    service.sessions.put(row["id"], row["status"], {**row, "evaluation": score})
    result = {
        "session": row,
        "evaluation": score,
        "reference_after_execution": evaluator.reference(args.case),
    }
    path = Path("results") / ("cloudops-validation-" + row["id"] + ".json")
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(
        json.dumps(
            {
                "id": row["id"],
                "status": row["status"],
                "error": row["error"],
                "metrics": row["metrics"],
                "report": row["report"],
                "evaluation": score,
                "saved": str(path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return (
        row["status"] == "completed"
        and score["joint_accuracy"] == 1
        and score["process"]["process_complete"]
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", required=True)
    parser.add_argument("--root", default="/Users/jiashucao/code/Cloud-OpsBench")
    parser.add_argument("--case", default="boutique/admission/8")
    args = parser.parse_args()
    raise SystemExit(0 if asyncio.run(run(args)) else 1)
