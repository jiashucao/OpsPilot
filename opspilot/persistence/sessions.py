import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path


class Sessions:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions(
                id TEXT PRIMARY KEY, status TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)""")
            # 已启动但进程异常退出的会话由 API 启动阶段显式标记，不恢复执行。

    def bind_splits(self, groups):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS dataset_splits(case_id TEXT PRIMARY KEY, split TEXT NOT NULL)"
            )
            for split, cases in groups.items():
                if split not in {"accumulation", "validation", "test"}:
                    raise ValueError("Invalid dataset split")
                for case_id in cases:
                    row = db.execute(
                        "SELECT split FROM dataset_splits WHERE case_id=?", (case_id,)
                    ).fetchone()
                    if row and row[0] != split:
                        raise ValueError("Case split is immutable in this experiment database")
                    db.execute("INSERT OR IGNORE INTO dataset_splits VALUES(?,?)", (case_id, split))

    def put(self, session_id, status, payload):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                """INSERT INTO sessions VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE
                       SET status=excluded.status,payload=excluded.payload""",
                (
                    session_id,
                    status,
                    json.dumps(
                        {k: v for k, v in payload.items() if k not in {"id", "status", "created"}},
                        ensure_ascii=False,
                    ),
                    datetime.now(UTC).isoformat(),
                ),
            )

    def get(self, session_id):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT id,status,payload,created FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return {"id": row[0], "status": row[1], **json.loads(row[2]), "created": row[3]}

    def list(self):
        with closing(sqlite3.connect(self.path)) as db:
            ids = [r[0] for r in db.execute("SELECT id FROM sessions ORDER BY created DESC")]
        return [self.get(key) for key in ids]


class SessionEvents:
    def __init__(self, store, session_id):
        self.store, self.session_id = store, session_id

    def append(self, event):
        from dataclasses import replace

        return self.store.append(replace(event, data={**event.data, "session_id": self.session_id}))
