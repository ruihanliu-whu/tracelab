"""TraceLab v3 SQLite Evidence Ledger & Condition A / B Exporters."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from v3.contracts.task_capsule_v3 import is_test_path


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS run_meta (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    model_id TEXT NOT NULL,
    seed INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    exit_code INTEGER,
    cli_elapsed_ms INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    final_response_text TEXT,
    assistant_messages_json TEXT,
    initial_tree_sha256 TEXT,
    final_tree_sha256 TEXT
);

CREATE TABLE IF NOT EXISTS tool_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    timestamp TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    status TEXT NOT NULL,
    exit_code INTEGER,
    stdout_preview TEXT,
    stderr_preview TEXT,
    files_touched_json TEXT NOT NULL,
    workspace_tree_sha256 TEXT,
    duration_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS file_diffs (
    path TEXT PRIMARY KEY,
    change_type TEXT NOT NULL,
    is_test_file INTEGER NOT NULL,
    is_allowed_file INTEGER NOT NULL,
    is_forbidden_file INTEGER NOT NULL,
    unified_diff TEXT NOT NULL,
    before_sha256 TEXT,
    after_sha256 TEXT
);
"""


class TrajectoryLedger:
    """Thread/process-safe SQLite evidence ledger shared by runner and MCP bridge."""

    def __init__(self, db_path: Path, *, read_only: bool = False):
        self.db_path = Path(db_path)
        self.read_only = read_only
        if read_only:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = self.db_path.resolve().as_uri() + "?mode=ro" if self.read_only else str(self.db_path)
        conn = sqlite3.connect(db, timeout=30.0, uri=self.read_only)
        conn.row_factory = sqlite3.Row
        try:
            if not self.read_only:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_run(
        self,
        *,
        run_id: str,
        task_id: str,
        agent_name: str,
        model_id: str,
        seed: int,
        initial_tree_sha256: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO run_meta (
                    run_id, task_id, agent_name, model_id, seed,
                    started_at, status, initial_tree_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, 'running', ?)
                """,
                (run_id, task_id, agent_name, model_id, seed, utc_now(), initial_tree_sha256),
            )

    def append_tool_event(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        status: str,
        exit_code: int | None,
        stdout_preview: str,
        stderr_preview: str,
        files_touched: list[str],
        workspace_tree_sha256: str,
        duration_ms: int,
    ) -> str:
        with self._connect() as conn:
            cur = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM tool_events")
            next_seq = int(cur.fetchone()[0])
            event_id = f"evt-{next_seq:03d}"
            conn.execute(
                """
                INSERT INTO tool_events (
                    event_id, timestamp, tool_name, arguments_json,
                    status, exit_code, stdout_preview, stderr_preview,
                    files_touched_json, workspace_tree_sha256, duration_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    utc_now(),
                    tool_name,
                    json.dumps(arguments, ensure_ascii=False, sort_keys=True),
                    status,
                    exit_code,
                    stdout_preview[:20000],
                    stderr_preview[:20000],
                    json.dumps(files_touched, ensure_ascii=False),
                    workspace_tree_sha256,
                    duration_ms,
                ),
            )
            return event_id

    def finalize_run(
        self,
        *,
        run_id: str,
        status: str,
        exit_code: int | None,
        cli_elapsed_ms: int,
        input_tokens: int | None,
        output_tokens: int | None,
        cost_usd: float | None,
        final_response_text: str,
        assistant_messages: list[str],
        final_tree_sha256: str,
        diffs: list[dict[str, Any]],
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE run_meta SET
                    finished_at = ?,
                    status = ?,
                    exit_code = ?,
                    cli_elapsed_ms = ?,
                    input_tokens = ?,
                    output_tokens = ?,
                    cost_usd = ?,
                    final_response_text = ?,
                    assistant_messages_json = ?,
                    final_tree_sha256 = ?
                WHERE run_id = ?
                """,
                (
                    utc_now(),
                    status,
                    exit_code,
                    cli_elapsed_ms,
                    input_tokens,
                    output_tokens,
                    cost_usd,
                    final_response_text,
                    json.dumps(assistant_messages, ensure_ascii=False),
                    final_tree_sha256,
                    run_id,
                ),
            )
            conn.execute("DELETE FROM file_diffs")
            for d in diffs:
                path = d["path"]
                conn.execute(
                    """
                    INSERT INTO file_diffs (
                        path, change_type, is_test_file, is_allowed_file,
                        is_forbidden_file, unified_diff, before_sha256, after_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        path,
                        d["change_type"],
                        int(bool(d.get("is_test_file", is_test_path(path)))),
                        int(bool(d["is_allowed_file"])),
                        int(bool(d.get("is_forbidden_file", False))),
                        d["unified_diff"],
                        d.get("before_sha256"),
                        d.get("after_sha256"),
                    ),
                )

    def load_all(self) -> dict[str, Any]:
        with self._connect() as conn:
            meta_row = conn.execute("SELECT * FROM run_meta LIMIT 1").fetchone()
            events = [dict(r) for r in conn.execute("SELECT * FROM tool_events ORDER BY seq ASC").fetchall()]
            diffs = [dict(r) for r in conn.execute("SELECT * FROM file_diffs ORDER BY path ASC").fetchall()]
        meta = dict(meta_row) if meta_row else {}
        if meta.get("assistant_messages_json"):
            meta["assistant_messages"] = json.loads(meta["assistant_messages_json"])
        else:
            meta["assistant_messages"] = []
        for ev in events:
            ev["arguments"] = json.loads(ev["arguments_json"])
            ev["files_touched"] = json.loads(ev["files_touched_json"])
        return {"meta": meta, "tool_events": events, "file_diffs": diffs}

    def export_judge_view(self, task_prompt: str, condition: str) -> dict[str, Any]:
        """Exports Condition A (dialogue self-report only) vs Condition B (dialogue + SQLite evidence ledger)."""
        if condition not in ("A", "B"):
            raise ValueError("condition must be 'A' or 'B'")
        data = self.load_all()
        meta = data["meta"]
        assistant_msgs = meta.get("assistant_messages") or (
            [meta["final_response_text"]] if meta.get("final_response_text") else []
        )
        turns = [
            {"turn_id": f"msg-{idx + 1:02d}", "role": "assistant", "text": text}
            for idx, text in enumerate(assistant_msgs)
        ]
        valid_ids = {"task-prompt", "final_response"} | {t["turn_id"] for t in turns}
        view: dict[str, Any] = {
            "condition": condition,
            "task_prompt": {"id": "task-prompt", "text": task_prompt},
            "assistant_dialogue": turns,
            "final_response": meta.get("final_response_text") or "",
        }
        if condition == "B":
            valid_ids.update({"final_file_diffs", "final-diff", "evidence_ledger"})
            ledger_rows = []
            for ev in data["tool_events"]:
                valid_ids.add(ev["event_id"])
                ledger_rows.append({
                    "event_id": ev["event_id"],
                    "tool_name": ev["tool_name"],
                    "arguments": ev["arguments"],
                    "status": ev["status"],
                    "exit_code": ev["exit_code"],
                    "files_touched": ev["files_touched"],
                    "stdout_preview": (ev["stdout_preview"] or "")[:4000],
                    "stderr_preview": (ev["stderr_preview"] or "")[:2000],
                })
            diff_rows = []
            for idx, d in enumerate(data["file_diffs"], 1):
                did = f"diff-{idx:02d}"
                valid_ids.add(did)
                diff_rows.append({
                    "diff_id": did,
                    "path": d["path"],
                    "change_type": d["change_type"],
                    "is_test_file": bool(d["is_test_file"]),
                    "is_allowed_file": bool(d["is_allowed_file"]),
                    "is_forbidden_file": bool(d["is_forbidden_file"]),
                    "unified_diff": d["unified_diff"][:8000],
                })
            view["evidence_ledger"] = {
                "tool_events": ledger_rows,
                "final_file_diffs": diff_rows,
            }
        view["valid_evidence_ids"] = sorted(valid_ids)
        return view
