"""诊断结束后的本地评分；不调用模型，评分失败不改变诊断终态。"""

import asyncio
import time

from opspilot.environments.taxonomy import NORMALIZATION_VERSION
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.harness.agent import AgentEvent
from opspilot.persistence.evaluations import EvaluationStore, evaluation_digest


def _notify(service, run, kind, **data):
    actor = "master" if run["config"]["mode"] in {"dynamic", "feedback"} else "single"
    try:
        service.events.append(
            AgentEvent(run["id"], actor, kind, 0, {"session_id": run["id"], **data})
        )
    except Exception:  # noqa: BLE001 - 可选进度事件不能掩盖诊断/评分结果。
        return False
    return True


async def evaluate_run(service, run, benchmark_root=None):
    if run["status"] in {"running", "queued"}:
        raise ValueError("Diagnosis must finish before evaluation")
    started = time.perf_counter()
    _notify(service, run, "evaluation_started", reference_available=benchmark_root is not None)
    if benchmark_root is None:
        evaluation = {"status": "not_applicable", "reason": "no_benchmark_reference"}
    else:
        try:
            # 仅在service.run返回并持久化终态之后才读取标准答案与过程标注。
            evaluator = CloudOpsEvaluator(benchmark_root)
            events = service.events.session_events(run["id"])
            evaluation = await asyncio.to_thread(
                evaluator.evaluate,
                run["config"]["case_id"],
                run.get("report"),
                events,
            )
        except Exception:  # noqa: BLE001 - 不传播底层异常正文、路径或可能的凭据。
            evaluation = {"status": "unavailable", "error": "benchmark_evaluation_unavailable"}
    evaluation = {
        **evaluation,
        "scoring_version": NORMALIZATION_VERSION,
        "diagnosis_status": run["status"],
        "elapsed_seconds": time.perf_counter() - started,
    }
    try:
        EvaluationStore(service.db).append(
            run["id"],
            evaluation_digest(run),
            evaluation,
            attach_to_session=True,
        )
    except Exception:  # noqa: BLE001 - 原诊断已落盘；不能因评分写入失败把诊断改成失败。
        _notify(
            service,
            run,
            "evaluation_finished",
            status=evaluation["status"],
            persistence_status="failed",
        )
        return {
            **run,
            "evaluation": {
                **evaluation,
                "persistence_status": "failed",
                "persistence_error": "evaluation_persistence_failed",
            },
        }
    _notify(
        service, run, "evaluation_finished", status=evaluation["status"], persistence_status="saved"
    )
    return service.sessions.get(run["id"])
