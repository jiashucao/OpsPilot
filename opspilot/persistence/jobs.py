"""本机手动触发的批量实验任务；兼容读取历史作业，不自动重试付费调用。"""

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime


class JobStore:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS console_jobs(id TEXT PRIMARY KEY,status TEXT NOT NULL,payload TEXT NOT NULL,created TEXT NOT NULL)"
            )

    def put(self, job_id, status, payload):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO console_jobs VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,payload=excluded.payload",
                (
                    job_id,
                    status,
                    json.dumps(payload, ensure_ascii=False),
                    datetime.now(UTC).isoformat(),
                ),
            )

    def get(self, job_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT id,status,payload,created FROM console_jobs WHERE id=?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return {"id": row[0], "status": row[1], **json.loads(row[2]), "created": row[3]}

    def list(self):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT id FROM console_jobs ORDER BY created DESC").fetchall()
        return [self.get(row[0]) for row in rows]

    def interrupt_pending(self):
        for row in self.list():
            if row["status"] in {"queued", "running"}:
                self.put(
                    row["id"],
                    "interrupted",
                    {
                        k: v
                        for k, v in {**row, "error": "server_restarted"}.items()
                        if k not in {"id", "status", "created"}
                    },
                )
