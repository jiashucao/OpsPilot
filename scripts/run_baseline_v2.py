"""原30例积累集的新基线；--real才真实执行，--mock使用独立合成测试库。"""

import argparse
import asyncio
import fcntl
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from opspilot.persistence.baseline import provenance

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN = PROJECT / "results/dynamic-baseline30-20261214-v1/plan.json"


def load_plan(path):
    plan = json.loads(path.read_text())
    cases = plan["cases"]
    ids = [case["case_id"] for case in cases]
    if (
        len(ids) != 30
        or len(set(ids)) != 30
        or any(
            case.get("split") != "accumulation" or not case.get("query", "").strip()
            for case in cases
        )
        or set(ids) != set(plan["splits"]["accumulation"])
    ):
        raise ValueError("计划必须为原30个互不重复的积累集案例，且各有故障描述")
    return plan


def fingerprint():
    value = provenance(None, PROJECT / "skills")
    value.pop("model_settings", None)
    return {**value, "launcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def recorded_sessions(path):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'"
        ).fetchone():
            return []
        return [
            {"id": sid, "status": status, **json.loads(raw)}
            for sid, status, raw in db.execute("SELECT id,status,payload FROM sessions")
        ]


def prepare_database(db, cases, manifest):
    rows = recorded_sessions(db)
    expected = {c["case_id"]: c["query"] for c in cases}
    reused_ids = set()
    if rows:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pilot_reused_successes'"
            ).fetchone():
                reused_ids = {
                    r[0]
                    for r in connection.execute(
                        "SELECT source_session_id FROM pilot_reused_successes"
                    )
                }
    for row in rows:
        cfg = row.get("config", {})
        if (
            cfg.get("case_id") not in expected
            or cfg.get("split") != "accumulation"
            or (cfg.get("mode") != manifest["mode"] and row["id"] not in reused_ids)
        ):
            raise ValueError("目标库含其它案例/模式/划分，拒绝混入；请使用新库")
        if (row.get("environment") == "MockEnvironment") != (manifest["execution"] == "mock"):
            raise ValueError("真实与Mock结果不得混入同一数据库")
    with closing(sqlite3.connect(db)) as connection, connection:
        # 首次接管已有CLI单例记录时核对原运行的源码和Skill摘要；不修改原会话。
        known = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='baseline_v2_manifest'"
        ).fetchone()
        if rows and not known:
            for row in rows:
                event = connection.execute(
                    "SELECT data FROM agent_events WHERE kind='baseline_episode_started' AND json_extract(data,'$.session_id')=? LIMIT 1",
                    (row["id"],),
                ).fetchone()
                saved = json.loads(event[0]).get("provenance", {}) if event else {}
                if any(
                    saved.get(k) != manifest["fingerprint"][k]
                    for k in ("source_sha256", "skill_digests")
                ):
                    raise ValueError("已有会话源码/Skill版本无法核对或已变化，请使用新库")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS baseline_v2_manifest(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL)"
        )
        existing = connection.execute(
            "SELECT payload FROM baseline_v2_manifest WHERE id=1"
        ).fetchone()
        if existing and json.loads(existing[0]) != manifest:
            raise ValueError("案例、源码、依赖、Skill或执行方式已变；拒绝拼接旧批次，请使用新库")
        connection.execute(
            "INSERT OR IGNORE INTO baseline_v2_manifest VALUES(1,?)",
            (json.dumps(manifest, ensure_ascii=False, sort_keys=True),),
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS baseline_v2_attempts(case_id TEXT PRIMARY KEY,state TEXT NOT NULL,return_code INTEGER)"
        )


def attempt_state(db, case_id, state, code=None):
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute(
            "INSERT INTO baseline_v2_attempts VALUES(?,?,?) ON CONFLICT(case_id) DO UPDATE SET state=excluded.state,return_code=excluded.return_code",
            (case_id, state, code),
        )


def real_case(case, db, root, lock_fd, *, mode="dynamic"):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "opspilot.cli",
            "--db",
            str(db),
            "run",
            "--real",
            "--mode",
            mode,
            "--split",
            "accumulation",
            "--benchmark-root",
            str(root),
            "--case-id",
            case["case_id"],
            "--query",
            case["query"],
        ],
        cwd=PROJECT,
        pass_fds=(lock_fd,),
        check=False,
    ).returncode


def mock_case(case, db, _root, _lock_fd, *, mode="dynamic"):
    from opspilot.cli_display import CliProgress, run_summary
    from opspilot.environments.mock import MockEnvironment
    from opspilot.evaluation.session import evaluate_run
    from opspilot.harness.mock_model import MockModel
    from opspilot.orchestration.service import DiagnosisService, RunConfig

    async def execute():
        progress, sid = CliProgress(sys.stdout), uuid4().hex
        progress.start(SimpleNamespace(real=False, case_id="mock", mcp_url=None, mode=mode), sid)
        environment = MockEnvironment()
        environment.query = "合成流程测试（不读取Benchmark数据）：" + case["query"]
        service = DiagnosisService(
            db, skills_dir=PROJECT / "skills", event_listener=progress.on_event
        )
        result = await service.run(
            MockModel(),
            environment,
            RunConfig(mode=mode, split="accumulation", case_id=case["case_id"]),
            session_id=sid,
        )
        result = await evaluate_run(service, result)
        print(run_summary(result), flush=True)
        return 0 if result["status"] == "completed" else 1

    return asyncio.run(execute())


def run_batch(
    plan_path,
    db,
    *,
    execution,
    runner=None,
    case_ids=None,
    metadata=None,
    fingerprint_provider=None,
    mode="dynamic",
):
    plan_path, db = plan_path.resolve(), db.resolve()
    if mode not in {"dynamic", "feedback"}:
        raise ValueError("批量模式只支持dynamic或feedback")
    if db.is_relative_to(DEFAULT_PLAN.parent) or db in {
        plan_path,
        plan_path.parent / "runs.sqlite3",
        PROJECT / "results/five-experts-baseline.sqlite3",
    }:
        raise ValueError("拒绝写入历史计划目录或已有五专家基线库")
    if execution == "mock" and db == PROJECT / "results/baseline-v2.sqlite3":
        raise ValueError("Mock不能写入真实baseline-v2库，请使用独立Mock库")
    plan = load_plan(plan_path)
    cases = plan["cases"]
    if case_ids is not None:
        by_id = {case["case_id"]: case for case in cases}
        if not case_ids or len(set(case_ids)) != len(case_ids) or not set(case_ids) <= by_id.keys():
            raise ValueError("子集必须来自原30例积累集，非空且不重复")
        cases = [by_id[case_id] for case_id in case_ids]
    current_fingerprint = fingerprint_provider or fingerprint
    frozen = current_fingerprint()
    manifest = {
        "version": "baseline-v2-batch-v1",
        "execution": execution,
        "cases": cases,
        "benchmark_root": str(Path(plan["root"]).resolve()),
        "mode": mode,
        "split": "accumulation",
        "fingerprint": frozen,
        **({"batch_metadata": metadata} if metadata is not None else {}),
    }
    db.parent.mkdir(parents=True, exist_ok=True)
    with db.with_suffix(db.suffix + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("该结果库已有批量任务运行，拒绝重复启动") from None
        prepare_database(db, cases, manifest)
        runner = runner or partial(real_case if execution == "real" else mock_case, mode=mode)
        started = skipped = failures = 0
        for index, case in enumerate(cases, 1):
            if current_fingerprint() != frozen:
                raise ValueError("源码/依赖/Skill已变化，停止后续调用；请创建新批次")
            recorded = {row["config"]["case_id"] for row in recorded_sessions(db)}
            with closing(sqlite3.connect(db)) as connection:
                claimed = connection.execute(
                    "SELECT state FROM baseline_v2_attempts WHERE case_id=?", (case["case_id"],)
                ).fetchone()
            if case["case_id"] in recorded or claimed:
                skipped += 1
                print(f"[{index}/{len(cases)}] 跳过已记录/已尝试：{case['case_id']}", flush=True)
                continue
            # 先落盘预留，再启动子进程；即使在API调用后被强制杀进程，也不会自动重跑。
            attempt_state(db, case["case_id"], "reserved")
            started += 1
            print(f"\n[{index}/{len(cases)}] 开始：{case['case_id']}", flush=True)
            try:
                code = runner(case, db, Path(plan["root"]), lock.fileno())
            except KeyboardInterrupt:
                attempt_state(db, case["case_id"], "interrupted", 130)
                print("\n已中断；下次执行同一命令会跳过所有已记录/已尝试案例。", flush=True)
                raise
            except Exception:  # noqa: BLE001 - 启动错误不回显可能含凭据的底层异常。
                attempt_state(db, case["case_id"], "launch_error")
                raise RuntimeError("子任务启动异常；预留记录已保留，不会自动重试") from None
            if code < 0 or code == 130:
                attempt_state(db, case["case_id"], "interrupted", code)
                raise KeyboardInterrupt
            present = case["case_id"] in {r["config"]["case_id"] for r in recorded_sessions(db)}
            attempt_state(db, case["case_id"], "finished" if present else "no_session", code)
            failures += int(code != 0)
            if not present:
                raise RuntimeError(
                    "本次未生成会话，已停止后续调用；尝试记录保留，续跑不会自动重试该例"
                )
        saved_ids = {r["config"]["case_id"] for r in recorded_sessions(db)}
        with closing(sqlite3.connect(db)) as connection:
            no_session = [
                r[0]
                for r in connection.execute("SELECT case_id FROM baseline_v2_attempts")
                if r[0] not in saved_ids
            ]
        result = {
            "started": started,
            "skipped": skipped,
            "nonzero_exits": failures,
            "database": str(db),
            "recorded_cases": len(saved_ids),
            "attempts_without_session": no_session,
        }
        print("\n批量结束：" + json.dumps(result, ensure_ascii=False), flush=True)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--real", action="store_true", help="用户手动启动真实30例；使用已配置模型")
    mode.add_argument("--mock", action="store_true", help="合成流程验收，不读取Benchmark工具或答案")
    mode.add_argument(
        "--dry-run", action="store_true", help="只检查并显示案例清单，不创建库或启动模型"
    )
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--mode", choices=["dynamic", "feedback"], default="dynamic")
    args = parser.parse_args()
    if args.dry_run:
        cases = load_plan(args.plan.resolve())["cases"]
        print(
            json.dumps(
                {"count": len(cases), "case_ids": [c["case_id"] for c in cases]},
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    db = args.db or PROJECT / (
        "results/baseline-v2.sqlite3" if args.real else "results/baseline-v2-mock.sqlite3"
    )
    try:
        run_batch(args.plan, db, execution="real" if args.real else "mock", mode=args.mode)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
