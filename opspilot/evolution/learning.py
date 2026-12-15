"""可信人工/评测端确认漏检；Evolution Agent不能自行把低分升级成学习事实。"""

import hashlib
import json
import sqlite3
from contextlib import closing
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class MissedIssueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]
    confirmed_by: Literal["human", "evaluator"]
    problem_family: str = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$")
    missed_problem: str = Field(min_length=1, max_length=500)
    failure_kind: Literal["missing_check", "overlooked_evidence", "misinterpreted_evidence"]
    failure_reason: str = Field(min_length=1, max_length=500)
    corrective_check: str = Field(min_length=1, max_length=500)
    evidence: str = Field(min_length=1, max_length=240)
    observation_session_id: str | None = None


def observation_texts(service, session_id):
    values = []
    for event in service.events.session_events(session_id):
        if event["kind"] != "tool_finished" or event["agent_name"] in {"master", "evolution"}:
            continue
        result = event["data"].get("result", {})
        if result.get("ok"):
            data = result.get("data")
            values.append(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
    return values


def check_missed_issue(service, record, item):
    value = MissedIssueInput.model_validate(
        {k: v for k, v in item.items() if k not in {"id", "category", "source_session_id"}}
    )
    if record["config"]["split"] != "accumulation" or record["status"] != "completed":
        raise ValueError(
            "Missed issue needs a completed accumulation diagnosis, not an execution failure"
        )
    witness_id = value.observation_session_id or record["id"]
    witness = service.sessions.get(witness_id)
    if (
        witness["config"]["split"] != "accumulation"
        or witness["config"]["case_id"] != record["config"]["case_id"]
    ):
        raise ValueError("Evidence must come from the same accumulation case")
    if (
        "\n" in value.evidence
        or "\r" in value.evidence
        or not any(value.evidence in text for text in observation_texts(service, witness_id))
    ):
        raise ValueError(
            "Confirmed missed issue requires an obtainable diagnostic observation quote"
        )
    return {
        **value.model_dump(),
        "category": "missed_issue",
        "source_session_id": record["id"],
        "observation_session_id": witness_id,
    }


def stored_feedback(service, session_id):
    with closing(sqlite3.connect(service.db)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS learning_feedback (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        return [
            json.loads(r[0])
            for r in db.execute(
                "SELECT payload FROM learning_feedback WHERE session_id=? ORDER BY rowid",
                (session_id,),
            )
        ]


def record_missed_issue(service, session_id, feedback):
    """只供可信评测/人工CLI调用；不注册为模型工具，不自动读取任何标准答案。"""
    record = service.sessions.get(session_id)
    data = check_missed_issue(service, record, feedback)
    data["id"] = (
        "MISS-"
        + hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[
            :16
        ]
    )
    # 反馈单独追加，不能覆盖原始诊断报告、评分或事件。
    stored_feedback(service, session_id)
    with closing(sqlite3.connect(service.db)) as db, db:
        db.execute(
            "INSERT OR IGNORE INTO learning_feedback VALUES(?,?,?)",
            (data["id"], session_id, json.dumps(data, ensure_ascii=False)),
        )
    return data


def eligible_misses(service, records):
    available = {r["id"] for r in records}
    result = {}
    for record in records:
        for item in stored_feedback(service, record["id"]) + (record.get("evaluation") or {}).get(
            "feedback", []
        ):
            if item.get("category") != "missed_issue" or not item.get("id"):
                continue
            try:
                checked = check_missed_issue(service, record, item)
            except (ValueError, KeyError):
                continue
            if checked["observation_session_id"] not in available:
                continue
            result[item["id"]] = {**checked, "id": item["id"]}
    return result
