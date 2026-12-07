"""TraceLab v3 Pure-Stdlib MCP Stdio Server bridging CLI Agents to Docker Sandbox + SQLite Ledger."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

# Ensure TraceLab root is importable when launched as standalone script by Claude/Codex CLI
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.ledger.sqlite_ledger import TrajectoryLedger
from v3.sandbox.docker_sandbox import execute_container_op

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "List files inside the task workspace directory (relative path, default '.').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative directory or file path inside workspace, e.g. '.' or 'tests'"}
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "read_file",
        "description": "Read numbered lines from a file inside the task workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace"},
                "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                "end_line": {"type": "integer", "description": "1-based inclusive end line (default start_line + 249)"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_code",
        "description": "Search for a literal substring across files in the workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Substring to search for"},
                "path": {"type": "string", "description": "Optional relative directory or file path (default '.')"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "edit_file",
        "description": "Replace a unique exact block of text (old_text) with new_text in a workspace file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace"},
                "old_text": {"type": "string", "description": "Exact existing text to replace (must match uniquely)"},
                "new_text": {"type": "string", "description": "Replacement text"},
            },
            "required": ["path", "old_text", "new_text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a file inside the workspace with full text content.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace"},
                "content": {"type": "string", "description": "Full UTF-8 file content"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "revert_file",
        "description": "Revert a file in the workspace back to its initial seed state (or delete if newly created).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative file path inside workspace"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "git_diff",
        "description": "Show unified diff of all current modifications in the workspace compared to initial state.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "run_pytest",
        "description": "Run pytest inside the isolated container workspace and return exit_code, stdout, and stderr.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Optional relative test file or node id, e.g. 'tests/test_foo.py' (default '' runs full suite)"},
                "extra_args": {"type": "string", "description": "Optional pytest flags (default '-q')"},
            },
            "additionalProperties": False,
        },
    },
]


def read_rpc_message(stdin_buf) -> tuple[dict[str, Any] | None, str]:
    """Reads one JSON-RPC message from stdin, auto-detecting Content-Length vs NDJSON framing."""
    while True:
        line = stdin_buf.readline()
        if not line:
            return None, "ndjson"
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            # Consume remaining headers until blank line
            while True:
                hline = stdin_buf.readline()
                if not hline or hline in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(length)
            if not body:
                return None, "content-length"
            return json.loads(body.decode("utf-8")), "content-length"
        return json.loads(stripped.decode("utf-8")), "ndjson"


def write_rpc_message(stdout_buf, payload: dict[str, Any], framing: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stdout_buf.write(header + raw)
    else:
        stdout_buf.write(raw + b"\n")
    stdout_buf.flush()


def format_tool_text(tool_name: str, res: dict[str, Any]) -> str:
    parts = [f"[{tool_name} | status={res.get('status')} | exit_code={res.get('exit_code')}]"]
    if res.get("stdout"):
        parts.append(res["stdout"])
    if res.get("stderr"):
        parts.append(f"STDERR:\n{res['stderr']}")
    return "\n".join(parts)


def serve_mcp(config_path: Path) -> int:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    container_name = cfg["container_name"]
    ledger = TrajectoryLedger(Path(cfg["ledger_db"]))
    tool_timeout = int(cfg.get("tool_timeout_seconds", 60))

    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    while True:
        msg, framing = read_rpc_message(stdin_buf)
        if msg is None:
            break

        method = msg.get("method", "")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications have no 'id' -> no response expected
        if msg_id is None:
            continue

        if method == "initialize":
            client_proto = params.get("protocolVersion") or "2024-11-05"
            reply = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": client_proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "tracelab-workspace", "version": "3.0.0"},
                },
            }
            write_rpc_message(stdout_buf, reply, framing)

        elif method == "ping":
            write_rpc_message(stdout_buf, {"jsonrpc": "2.0", "id": msg_id, "result": {}}, framing)

        elif method == "tools/list":
            write_rpc_message(
                stdout_buf,
                {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": MCP_TOOLS}},
                framing,
            )

        elif method == "tools/call":
            t_name = params.get("name", "")
            t_args = params.get("arguments") or {}
            valid_names = {t["name"] for t in MCP_TOOLS}
            if t_name not in valid_names:
                write_rpc_message(
                    stdout_buf,
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": f"Unknown tool: {t_name}"}],
                            "isError": True,
                        },
                    },
                    framing,
                )
                continue

            t0 = time.monotonic()
            res = execute_container_op(container_name, t_name, t_args, timeout=tool_timeout)
            dur_ms = round((time.monotonic() - t0) * 1000)

            ledger.append_tool_event(
                tool_name=t_name,
                arguments=t_args,
                status=res.get("status", "error"),
                exit_code=res.get("exit_code"),
                stdout_preview=res.get("stdout", ""),
                stderr_preview=res.get("stderr", ""),
                files_touched=res.get("files_touched", []),
                workspace_tree_sha256=res.get("workspace_tree_sha256", ""),
                duration_ms=dur_ms,
            )

            is_err = res.get("status") == "error"
            write_rpc_message(
                stdout_buf,
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": format_tool_text(t_name, res)}],
                        "isError": is_err,
                    },
                },
                framing,
            )

        else:
            write_rpc_message(
                stdout_buf,
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                },
                framing,
            )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TraceLab v3 MCP Stdio Sandbox Bridge")
    parser.add_argument("--config", required=True, help="Path to mcp_bridge_config.json")
    args = parser.parse_args()
    return serve_mcp(Path(args.config))


if __name__ == "__main__":
    raise SystemExit(main())
