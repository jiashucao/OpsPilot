"""逐事件提交的 SQLite 存储；连接在每次操作结束时关闭。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from opspilot.harness.agent import AgentEvent


class SQLiteEventStore:
    def __init__(self, path: str | Path, *, listener=None) -> None:
        self.path = Path(path)
        self.listener = listener
        self.listener_failed = False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS agent_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    step INTEGER NOT NULL,
                    data TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                )
            """)
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_events_run ON agent_events(run_id, id)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=0.2)

    def append(self, event: AgentEvent) -> None:
        data = json.dumps(event.data, ensure_ascii=False, allow_nan=False)
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """INSERT INTO agent_events
                   (run_id, agent_name, kind, step, data, timestamp) VALUES (?, ?, ?, ?, ?, ?)""",
                (event.run_id, event.agent_name, event.kind, event.step, data, event.timestamp),
            )
            event_id = cursor.lastrowid
        if self.listener is not None:
            try:
                self.listener(event)
            except Exception:  # noqa: BLE001 - 展示故障不能中断已落盘的诊断事件。
                self.listener_failed = True
                self.listener = None
        return event_id

    def get_events(self, run_id: str) -> list[AgentEvent]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT run_id, agent_name, kind, step, data, timestamp
                   FROM agent_events WHERE run_id = ? ORDER BY id""",
                (run_id,),
            ).fetchall()
        return [
            AgentEvent(run, name, kind, step, json.loads(data), timestamp)
            for run, name, kind, step, data, timestamp in rows
        ]

    def list_runs(self) -> list[str]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT run_id FROM agent_events GROUP BY run_id ORDER BY MIN(id)"
            ).fetchall()
        return [row[0] for row in rows]

    def session_events(self, session_id: str) -> list[dict]:
        from dataclasses import asdict

        with closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT id,run_id,agent_name,kind,step,data,timestamp FROM agent_events
                   WHERE json_extract(data, '$.session_id')=? ORDER BY id""",
                (session_id,),
            ).fetchall()
        return [
            {"id": r[0], **asdict(AgentEvent(r[1], r[2], r[3], r[4], json.loads(r[5]), r[6]))}
            for r in rows
        ]
