"""固定10例积累集验证；显式--real才付费运行，支持中断续跑。"""

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from scripts import run_baseline_v2 as batch

PROJECT = batch.PROJECT
BATCH_ID = "protocol-fix-pilot10-v1"
BATCH_METADATA = {"batch_id": BATCH_ID, "sampling": "原30例中的固定目的抽样，非随机代表性样本"}
DEFAULT_DB = PROJECT / "results/baseline-v3-pilot10.sqlite3"
MOCK_DB = PROJECT / "results/baseline-v3-pilot10-mock.sqlite3"
# 原30例内固定选择，前6例为暂停的v2运行对象；不使用验证集/最终测试集。
CASE_IDS = (
    "boutique/codedefect/7",
    "boutique/scheduling/150",
    "boutique/startup/61",
    "boutique/service/3",
    "boutique/performance/28",
    "trainticket/service/31",
    "boutique/admission/54",
    "boutique/runtime/26",
    "boutique/infrastructure/23",
    "trainticket/performance/42",
)


def selected_cases(plan_path):
    plan = batch.load_plan(plan_path.resolve())
    by_id = {c["case_id"]: c for c in plan["cases"]}
    held_out = set(plan["splits"].get("validation", [])) | set(plan["splits"].get("test", []))
    if set(CASE_IDS) & held_out:
        raise ValueError("10例清单与验证/最终测试集重叠，拒绝运行")
    if len(CASE_IDS) != 10 or len(set(CASE_IDS)) != 10 or not set(CASE_IDS) <= by_id.keys():
        raise ValueError("10例清单必须全部属于原30例积累集，且不可重复")
    return [by_id[key] for key in CASE_IDS]


def fingerprint(execution):
    model = {"model": "MockModel"}
    if execution == "real":
        from opspilot.config import Settings

        try:
            settings = Settings()
            model = {
                "model": settings.llm_model,
                "endpoint_host": urlsplit(
                    settings.llm_base_url or "https://api.openai.com"
                ).hostname,
                "request_timeout": None,  # 子进程CLI默认不限，覆盖旧LLM_TIMEOUT
                "sdk_retries": settings.llm_max_retries,
                "max_output_tokens": settings.llm_max_output_tokens,
            }
        except ValueError:
            # 不回显Settings校验异常中的配置值，更不记录密钥/完整URL。
            raise ValueError("模型配置缺失或无效，请检查本地模型配置") from None
    return {
        **batch.fingerprint(),
        "pilot_launcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "model_settings": model,
    }


def require_own_database(db):
    if not db.exists():
        return
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            row = connection.execute(
                "SELECT payload FROM baseline_v2_manifest WHERE id=1"
            ).fetchone()
            owned = row and json.loads(row[0]).get("batch_metadata", {}).get("batch_id") == BATCH_ID
    except (sqlite3.Error, ValueError):
        owned = False
    if not owned:
        raise ValueError("目标库不是本轮10例批次，拒绝混入历史数据；请选择不存在的新库")


def run(plan_path, db, *, execution, runner=None, mode="dynamic"):
    plan_path, db = plan_path.resolve(), db.resolve()
    selected_cases(plan_path)
    if execution == "mock" and db == DEFAULT_DB:
        raise ValueError("Mock不能写入本轮真实库，请使用独立Mock库")
    require_own_database(db)
    return batch.run_batch(
        plan_path,
        db,
        execution=execution,
        runner=runner,
        case_ids=CASE_IDS,
        metadata=BATCH_METADATA,
        mode=mode,
        fingerprint_provider=lambda: fingerprint(execution),
    )


def summary(db):
    db = db.resolve()
    require_own_database(db)
    if not db.exists():
        raise ValueError("结果库尚不存在")
    all_rows = batch.recorded_sessions(db)
    ids = [r["config"]["case_id"] for r in all_rows]
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        has_imports = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pilot_reused_successes'"
        ).fetchone()
        reused = (
            [
                json.loads(r[0])
                for r in connection.execute(
                    "SELECT payload FROM pilot_reused_successes ORDER BY case_id"
                )
            ]
            if has_imports
            else []
        )
    reused_ids = {r["source_session_id"] for r in reused}
    rows = [r for r in all_rows if r["id"] not in reused_ids]
    scored = [r for r in rows if (r.get("evaluation") or {}).get("status") == "completed"]
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        counters = Counter()
        has_events = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_events'"
        ).fetchone()
        events = (
            connection.execute(
                "SELECT kind,data FROM agent_events WHERE kind IN "
                "('text_tool_calls_recovered','receipt_validation_failed','tool_finished')"
            )
            if has_events
            else []
        )
        for kind, raw in events:
            data = json.loads(raw)
            if data.get("session_id") in reused_ids:
                continue
            if kind != "tool_finished":
                counters[kind] += 1
            elif data.get("name") == "read_observation":
                counters["read_requests"] += 1
                value = (data.get("result") or {}).get("data") or {}
                counters["duplicate_read_replies"] += bool(value.get("already_delivered"))
                counters["paused_reads"] += bool(value.get("read_paused"))
        claimed = connection.execute("SELECT count(*) FROM baseline_v2_attempts").fetchone()[0]
    return {
        "database": str(db),
        "planned": 10,
        "recorded_cases": len(set(ids)),
        "recorded_sessions": len(all_rows),
        "current_version_sessions": len(rows),
        "reused_success_count": len(reused),
        "reused_successes": [
            {
                k: r[k]
                for k in (
                    "case_id",
                    "source_session_id",
                    "source_database",
                    "same_current_version_and_config",
                    "not_reexecuted",
                )
            }
            for r in reused
        ],
        "reused_recorded_tokens": sum(
            (r.get("metrics") or {}).get("tokens", 0) for r in all_rows if r["id"] in reused_ids
        ),
        "attempted_cases": claimed,
        "attempts_without_session": claimed - len(set(ids)),
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "reports": sum(bool(r.get("report")) for r in rows),
        "scored_sessions": len(scored),
        "component_correct": sum((r["evaluation"].get("component_accuracy") or 0) for r in scored),
        "type_correct": sum((r["evaluation"].get("fault_type_accuracy") or 0) for r in scored),
        "joint_correct": sum((r["evaluation"].get("joint_accuracy") or 0) for r in scored),
        "recorded_tokens": sum((r.get("metrics") or {}).get("tokens", 0) for r in rows),
        "usage_complete": bool(rows)
        and all((r.get("metrics") or {}).get("usage_complete", False) for r in rows),
        "elapsed_seconds_sum": sum(
            (r.get("metrics") or {}).get("elapsed_seconds", 0) for r in rows
        ),
        **counters,
        "note": "报告/评分/Token/协议计数只统计本批新运行；复用旧成功记录单列，不算最新版本重测或新增费用。未运行/无会话/未评分分开，不缩小分母。Mock不代表真实诊断效果。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--real", action="store_true", help="用户手动启动真实10例（产生费用）")
    mode.add_argument("--mock", action="store_true", help="独立Mock流程验收，不读取真实工具/答案")
    mode.add_argument("--dry-run", action="store_true", help="只显示固定10例，不建库、不调用模型")
    mode.add_argument("--summary", action="store_true", help="只读汇总本轮库，不启动诊断")
    parser.add_argument("--db", type=Path)
    parser.add_argument("--plan", type=Path, default=batch.DEFAULT_PLAN)
    parser.add_argument(
        "--mode",
        choices=["dynamic", "feedback"],
        default="dynamic",
        help="默认dynamic不启用显式自反馈；feedback显式开启",
    )
    args = parser.parse_args()
    try:
        if args.dry_run:
            print(
                json.dumps(
                    {
                        "count": 10,
                        "cases": selected_cases(args.plan),
                        "real_database": str(DEFAULT_DB),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        if args.summary:
            print(json.dumps(summary(args.db or DEFAULT_DB), ensure_ascii=False, indent=2))
            return
        execution = "real" if args.real else "mock"
        db = args.db or (DEFAULT_DB if args.real else MOCK_DB)
        print(
            f"固定10例 · {'真实模型（产生费用）' if args.real else 'Mock'} · {args.mode} · 串行执行\n结果库：{db.resolve()}",
            flush=True,
        )
        run(args.plan, db, execution=execution, mode=args.mode)
        print("本轮汇总：" + json.dumps(summary(db), ensure_ascii=False), flush=True)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
