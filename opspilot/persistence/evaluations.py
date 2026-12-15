"""网页执行后评分单独追加；不覆盖历史诊断、评分或实验原始记录。"""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime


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

    def append(self, session_id, report_digest, evaluation):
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
        return value
