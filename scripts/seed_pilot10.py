"""复制原10例批次中已完成且评分正确的记录，初始化最新版本续跑库；不调用模型。"""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from opspilot.persistence.evaluations import EvaluationStore
from opspilot.persistence.events import SQLiteEventStore
from opspilot.persistence.sessions import Sessions
from scripts import run_pilot10 as pilot


def seed(
    source,
    target,
    plan_path=pilot.batch.DEFAULT_PLAN,
    *,
    allow_previous_version=False,
    execution="real",
    mode="dynamic",
):
    source, target, plan_path = source.resolve(), target.resolve(), plan_path.resolve()
    if mode not in {"dynamic", "feedback"}:
        raise ValueError("批量模式只支持dynamic或feedback")
    if source == target or target.exists():
        raise ValueError("新库必须尚不存在，不覆盖任何已有数据库")
    pilot.require_own_database(source)
    cases = pilot.selected_cases(plan_path)
    wanted = {c["case_id"]: c for c in cases}
    current = pilot.fingerprint(execution)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        src.execute("PRAGMA query_only=ON")
        src.execute("BEGIN")
        saved = json.loads(
            src.execute("SELECT payload FROM baseline_v2_manifest WHERE id=1").fetchone()[0]
        )
        if saved["execution"] != execution:
            raise ValueError("Mock与真实记录不可混用")
        if saved["cases"] != cases:
            raise ValueError("来源不是同一组固定10例或描述/划分已变")
        if src.execute("SELECT 1 FROM sessions WHERE status='running' LIMIT 1").fetchone():
            raise ValueError("来源批次仍在运行，拒绝复制")
        latest = {}
        for row in src.execute("SELECT id,status,payload,created FROM sessions ORDER BY created"):
            payload = json.loads(row[2])
            latest[payload["config"]["case_id"]] = (row, payload)
        imports = []
        for key, (row, payload) in latest.items():
            evaluation = payload.get("evaluation") or {}
            if (
                key not in wanted
                or row[1] != "completed"
                or not payload.get("report")
                or evaluation.get("status") != "completed"
                or evaluation.get("joint_accuracy") != 1
            ):
                continue
            cfg = payload["config"]
            if (
                cfg.get("split") != "accumulation"
                or cfg.get("mode") not in {"dynamic", "feedback"}
                or payload["query"] != wanted[key]["query"]
            ):
                raise ValueError("成功记录的描述/划分/模式不匹配")
            event = src.execute(
                "SELECT data FROM agent_events WHERE kind='baseline_episode_started' AND json_extract(data,'$.session_id')=? LIMIT 1",
                (row[0],),
            ).fetchone()
            provenance = json.loads(event[0]).get("provenance", {}) if event else {}
            if not provenance.get("source_sha256"):
                raise ValueError("成功记录缺少原版本证据")
            same = all(
                provenance.get(k) == current.get(k)
                for k in (
                    "source_sha256",
                    "dependencies",
                    "skill_digests",
                    "model_settings",
                    "python",
                )
            )
            same = same and cfg.get("mode") == mode
            if not same and not allow_previous_version:
                raise ValueError("来源版本/配置不同；只有明确允许复用旧版本时才能导入")
            events = src.execute(
                "SELECT * FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                (row[0],),
            ).fetchall()
            scores = src.execute(
                "SELECT * FROM session_evaluations WHERE session_id=? ORDER BY id", (row[0],)
            ).fetchall()
            origin = {
                "case_id": key,
                "source_database": str(source),
                "source_database_sha256": before,
                "source_session_id": row[0],
                "source_created": row[3],
                "source_provenance": provenance,
                "source_config": cfg,
                "same_current_version_and_config": same,
                "importer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "status": "reused_success",
                "not_reexecuted": True,
                "source_manifest_sha256": hashlib.sha256(
                    json.dumps(saved, sort_keys=True).encode()
                ).hexdigest(),
            }
            imports.append((key, row, events, scores, origin))
        if not imports:
            raise ValueError("来源没有可复用的完整报告且联合评分正确的案例；未创建新库")
        assert hashlib.sha256(source.read_bytes()).hexdigest() == before
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(exist_ok=False)
        Sessions(target)
        SQLiteEventStore(target)
        EvaluationStore(target)
        manifest = {
            "version": "baseline-v2-batch-v1",
            "execution": execution,
            "cases": cases,
            "benchmark_root": saved["benchmark_root"],
            "mode": mode,
            "split": "accumulation",
            "fingerprint": current,
            "batch_metadata": pilot.BATCH_METADATA,
        }
        with closing(sqlite3.connect(target)) as dst, dst:
            dst.execute(
                "CREATE TABLE baseline_v2_manifest(id INTEGER PRIMARY KEY CHECK(id=1),payload TEXT NOT NULL)"
            )
            dst.execute(
                "INSERT INTO baseline_v2_manifest VALUES(1,?)",
                (json.dumps(manifest, ensure_ascii=False, sort_keys=True),),
            )
            dst.execute(
                "CREATE TABLE baseline_v2_attempts(case_id TEXT PRIMARY KEY,state TEXT NOT NULL,return_code INTEGER)"
            )
            dst.execute(
                "CREATE TABLE pilot_reused_successes(case_id TEXT PRIMARY KEY,source_session_id TEXT UNIQUE NOT NULL,payload TEXT NOT NULL)"
            )
            for key, row, events, scores, origin in imports:
                dst.execute("INSERT INTO sessions VALUES(?,?,?,?)", row)
                dst.executemany("INSERT INTO agent_events VALUES(?,?,?,?,?,?,?)", events)
                dst.executemany("INSERT INTO session_evaluations VALUES(?,?,?,?,?)", scores)
                dst.execute(
                    "INSERT INTO baseline_v2_attempts VALUES(?,?,0)", (key, "reused_success")
                )
                dst.execute(
                    "INSERT INTO pilot_reused_successes VALUES(?,?,?)",
                    (key, row[0], json.dumps(origin, ensure_ascii=False)),
                )
        Sessions(target).bind_splits({"accumulation": list(wanted)})
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    return {
        "database": str(target),
        "reused_cases": [r[0] for r in imports],
        "remaining_cases": [
            c["case_id"] for c in cases if c["case_id"] not in {r[0] for r in imports}
        ],
        "source_unchanged": True,
        "real_calls": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--allow-previous-version", action="store_true")
    parser.add_argument("--mode", choices=["dynamic", "feedback"], default="dynamic")
    args = parser.parse_args()
    print(
        json.dumps(
            seed(
                args.source,
                args.db,
                allow_previous_version=args.allow_previous_version,
                mode=args.mode,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
