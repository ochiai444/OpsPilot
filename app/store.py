"""장애 목록, 진행 이벤트, 대화 기록 저장소(SQLite)."""
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents(
  id TEXT PRIMARY KEY, title TEXT, status TEXT, error TEXT DEFAULT '', severity TEXT DEFAULT '',
  published INTEGER DEFAULT 0, context_hash TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, incident_id TEXT, at TEXT, agent TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, incident_id TEXT, at TEXT, role TEXT, text TEXT, tools TEXT);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._conn.executescript(SCHEMA)

    def _write(self, sql: str, args: tuple) -> None:
        with self._lock, self._conn:
            self._conn.execute(sql, args)

    def _read(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def create(self, incident_id: str, title: str) -> None:
        self._write("INSERT INTO incidents(id,title,status,created_at,updated_at) VALUES(?,?,'running',?,?)", (incident_id, title, now(), now()))

    def update(self, incident_id: str, **fields) -> None:
        columns = ", ".join(f"{k}=?" for k in fields)
        self._write(f"UPDATE incidents SET {columns}, updated_at=? WHERE id=?", (*fields.values(), now(), incident_id))

    def get(self, incident_id: str) -> dict | None:
        rows = self._read("SELECT * FROM incidents WHERE id=?", (incident_id,))
        return rows[0] if rows else None

    def recent(self) -> list[dict]:
        return self._read("SELECT * FROM incidents ORDER BY created_at DESC, rowid DESC LIMIT 100")

    def add_event(self, incident_id: str, agent: str, kind: str, text: str) -> None:
        self._write("INSERT INTO events(incident_id,at,agent,kind,text) VALUES(?,?,?,?,?)", (incident_id, now(), agent, kind, text))

    def events(self, incident_id: str) -> list[dict]:
        return self._read("SELECT at,agent,kind,text FROM events WHERE incident_id=? ORDER BY id", (incident_id,))

    def add_chat(self, incident_id: str, role: str, text: str, tools: list[str] | None = None) -> None:
        self._write("INSERT INTO chats(incident_id,at,role,text,tools) VALUES(?,?,?,?,?)", (incident_id, now(), role, text, json.dumps(tools or [], ensure_ascii=False)))

    def chats(self, incident_id: str) -> list[dict]:
        rows = self._read("SELECT at,role,text,tools FROM chats WHERE incident_id=? ORDER BY id", (incident_id,))
        return [r | {"tools": json.loads(r["tools"])} for r in rows]

    def recover_interrupted(self) -> None:
        """서버가 꺼질 때 실행 중이던 작업을 다시 시도할 수 있는 상태로 바꾼다."""
        self._write("UPDATE incidents SET status='failed', error=? WHERE status='running'", ("서버가 재시작되어 중단됐습니다. '다시 시도'를 누르면 이어서 진행합니다.",))

    def close(self) -> None:
        self._conn.close()
