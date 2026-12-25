"""执行后评分单独追加；CLI可原子附加到会话，不覆盖历史评分。"""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from opspilot.environments.taxonomy import NORMALIZATION_VERSION


def evaluation_digest(session):
    return hashlib.sha256(
        json.dumps(
            {
                "case_id": session["config"].get("case_id"),
                "status": session["status"],
                "report": session.get("report"),
                "scoring_version": NORMALIZATION_VERSION,
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


class EvaluationStore:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS session_evaluations (
                id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
                report_digest TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS session_evaluation_lookup ON session_evaluations(session_id,report_digest,id)"
            )

    def latest(self, session_id, report_digest):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT payload FROM session_evaluations WHERE session_id=? AND report_digest=? ORDER BY id DESC LIMIT 1",
                (session_id, report_digest),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def append(self, session_id, report_digest, evaluation, *, attach_to_session=False):
        value = {**evaluation, "evaluated_at": datetime.now(UTC).isoformat()}
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO session_evaluations(session_id,report_digest,payload,created) VALUES(?,?,?,?)",
                (
                    session_id,
                    report_digest,
                    json.dumps(value, ensure_ascii=False),
                    value["evaluated_at"],
                ),
            )
            if attach_to_session:
                row = db.execute(
                    "SELECT status,payload FROM sessions WHERE id=?", (session_id,)
                ).fetchone()
                if row is None or row[0] in {"running", "queued"}:
                    raise ValueError("Evaluation requires a finished session")
                payload = json.loads(row[1])
                if evaluation_digest({**payload, "status": row[0]}) != report_digest:
                    raise ValueError("Session report changed during evaluation")
                payload["evaluation"] = value
                db.execute(
                    "UPDATE sessions SET payload=? WHERE id=?",
                    (json.dumps(payload, ensure_ascii=False), session_id),
                )
        return value
