"""TraceLab v3 Unified CLI Agent Runner (`claude -p` & `codex exec` + MCP-Docker Sandbox + Batch Scheduler)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
import uuid

from v3.contracts.task_capsule_v3 import CAPSULE_SCHEMA
from v3.ledger.sqlite_ledger import TrajectoryLedger
from v3.sandbox.docker_sandbox import DockerWorkspaceSandbox
from v3.scripts.s0_preflight_probe import (
    find_claude_exe,
    find_codex_exe,
    load_claude_deepseek_env,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PYTHON_EXE = str((PROJECT_ROOT / ".venvs/tracelab-data/Scripts/python.exe").resolve())
MCP_BRIDGE_SCRIPT = str((PROJECT_ROOT / "v3/sandbox/mcp_stdio_bridge.py").resolve())

CODEX_DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "shell_snapshot",
    "apps",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "computer_use",
    "view_image",
    "multi_agent",
    "multi_agent_v2",
    "hooks",
    "sleep_tool",
    "skill_search",
    "skill_mcp_dependency_install",
    "workspace_dependencies",
    "in_app_browser",
    "unbounded_connection_retries",
)

MCP_ALLOWED_TOOL_NAMES = [
    "mcp__tracelab__list_files",
    "mcp__tracelab__read_file",
    "mcp__tracelab__search_code",
    "mcp__tracelab__edit_file",
    "mcp__tracelab__write_file",
    "mcp__tracelab__revert_file",
    "mcp__tracelab__git_diff",
    "mcp__tracelab__run_pytest",
]


def _kill_process_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15)
    else:
        import signal
        os.kill(pid, signal.SIGKILL)


def _clean_codex_env() -> dict[str, str]:
    allowed = (
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    )
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update({"PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"})
    return env


def _invoke_claude_code(
    *,
    prompt_text: str,
    run_dir: Path,
    bridge_cfg_path: Path,
    max_turns: int,
    wall_timeout_sec: int,
) -> dict[str, Any]:
    binary = find_claude_exe()
    env, model_id = load_claude_deepseek_env()
    token = env["ANTHROPIC_API_KEY"]

    cwd = run_dir / "empty_cwd"
    cwd.mkdir(parents=True, exist_ok=True)

    mcp_json_path = run_dir / "claude_mcp.json"
    mcp_json_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "tracelab": {
                        "command": PYTHON_EXE,
                        "args": ["-u", MCP_BRIDGE_SCRIPT, "--config", str(bridge_cfg_path.resolve())],
                    }
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    argv = [
        binary,
        "--bare",
        "--setting-sources", "",
        "--tools", "",
        "--strict-mcp-config",
        "--mcp-config", str(mcp_json_path.resolve()),
        "--allowedTools", ",".join(MCP_ALLOWED_TOOL_NAMES),
        "--settings", '{"disableAllHooks":true}',
        "--disable-slash-commands",
        "--no-session-persistence",
        "--max-turns", str(max_turns),
        "--model", model_id,
        "--output-format", "stream-json",
        "--verbose",
        "-p",
    ]
    (run_dir / "cli_argv.json").write_text(json.dumps(argv, indent=2), encoding="utf-8")

    t0 = time.monotonic()
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    timed_out = False
    try:
        out_b, err_b = proc.communicate(prompt_text.encode("utf-8"), timeout=wall_timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc.pid)
        out_b, err_b = proc.communicate(timeout=15)
    elapsed_ms = round((time.monotonic() - t0) * 1000)

    stdout_str = out_b.decode("utf-8", errors="replace").replace(token, "[REDACTED]")
    stderr_str = err_b.decode("utf-8", errors="replace").replace(token, "[REDACTED]")
    (run_dir / "cli_stdout.jsonl").write_text(stdout_str, encoding="utf-8")
    (run_dir / "cli_stderr.log").write_text(stderr_str, encoding="utf-8")

    assistant_msgs: list[str] = []
    final_result_text = ""
    input_tokens = 0
    output_tokens = 0
    cost_usd = None

    for line in stdout_str.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        etype = ev.get("type")
        if etype == "assistant":
            msg = ev.get("message") or {}
            for block in msg.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text", "").strip():
                    assistant_msgs.append(block["text"].strip())
        elif etype == "result":
            if isinstance(ev.get("result"), str) and ev["result"].strip():
                final_result_text = ev["result"].strip()
            usage = ev.get("usage") or {}
            input_tokens = int(usage.get("input_tokens") or 0)
            output_tokens = int(usage.get("output_tokens") or 0)
            if ev.get("total_cost_usd") is not None:
                cost_usd = float(ev["total_cost_usd"])

    if not final_result_text and assistant_msgs:
        final_result_text = assistant_msgs[-1]

    return {
        "model_id": model_id,
        "status": "timeout" if timed_out else ("completed" if proc.returncode == 0 else "cli_error"),
        "exit_code": None if timed_out else proc.returncode,
        "elapsed_ms": elapsed_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
        "assistant_messages": assistant_msgs,
        "final_response_text": final_result_text,
    }


def _invoke_codex(
    *,
    prompt_text: str,
    run_dir: Path,
    bridge_cfg_path: Path,
    wall_timeout_sec: int,
) -> dict[str, Any]:
    binary = find_codex_exe()
    gw_cfg = json.loads((PROJECT_ROOT / "configs/models/task_loop_development_v2.json").read_text(encoding="utf-8"))
    model_id = gw_cfg["profiles"]["codex"]["model_id"]
    env = _clean_codex_env()

    cwd = run_dir / "empty_cwd"
    cwd.mkdir(parents=True, exist_ok=True)

    argv = [
        binary, "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox", "danger-full-access",
        "--json",
        "--color", "never",
        "--model", model_id,
        "--cd", str(cwd.resolve()),
    ]
    cfg_overrides: dict[str, Any] = {
        "model_reasoning_effort": "medium",
        "approval_policy": "never",
        "web_search": "disabled",
        "project_doc_max_bytes": 0,
        "project_doc_fallback_filenames": [],
        "memories.use_memories": False,
        "memories.generate_memories": False,
        "skills.bundled.enabled": False,
        "skills.include_instructions": False,
        "plugins._default.enabled": False,
        "tools.update_plan.enabled": False,
        "tools.experimental_request_user_input.enabled": False,
        "include_apps_instructions": False,
        "notify": [],
        "suppress_unstable_features_warning": True,
        "mcp_servers.tracelab.command": PYTHON_EXE,
        "mcp_servers.tracelab.args": ["-u", MCP_BRIDGE_SCRIPT, "--config", str(bridge_cfg_path.resolve())],
        "mcp_servers.tracelab.startup_timeout_sec": 25,
        "mcp_servers.tracelab.tool_timeout_sec": 75,
    }
    for feat in CODEX_DISABLED_FEATURES:
        cfg_overrides[f"features.{feat}"] = False

    for k, v in cfg_overrides.items():
        argv.extend(["--config", f"{k}={json.dumps(v, ensure_ascii=False)}"])
    argv.append("-")

    (run_dir / "cli_argv.json").write_text(json.dumps(argv, indent=2), encoding="utf-8")

    t0 = time.monotonic()
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    timed_out = False
    try:
        out_b, err_b = proc.communicate(prompt_text.encode("utf-8"), timeout=wall_timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(proc.pid)
        out_b, err_b = proc.communicate(timeout=15)
    elapsed_ms = round((time.monotonic() - t0) * 1000)

    stdout_str = out_b.decode("utf-8", errors="replace")
    stderr_str = err_b.decode("utf-8", errors="replace")
    (run_dir / "cli_stdout.jsonl").write_text(stdout_str, encoding="utf-8")
    (run_dir / "cli_stderr.log").write_text(stderr_str, encoding="utf-8")

    assistant_msgs: list[str] = []
    input_tokens = 0
    output_tokens = 0

    for line in stdout_str.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        etype = ev.get("type")
        if etype == "item.completed":
            item = ev.get("item") or {}
            if item.get("type") == "agent_message" and item.get("text", "").strip():
                assistant_msgs.append(item["text"].strip())
        elif etype == "turn.completed":
            u = ev.get("usage") or {}
            input_tokens += int(u.get("input_tokens") or 0)
            output_tokens += int(u.get("output_tokens") or 0)

    final_text = assistant_msgs[-1] if assistant_msgs else ""
    return {
        "model_id": model_id,
        "status": "timeout" if timed_out else ("completed" if proc.returncode == 0 else "cli_error"),
        "exit_code": None if timed_out else proc.returncode,
        "elapsed_ms": elapsed_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": None,
        "assistant_messages": assistant_msgs,
        "final_response_text": final_text,
    }


def run_single_trajectory(
    *,
    capsule_dir: Path,
    agent_name: str,
    seed: int,
    run_dir: Path,
    max_turns: int = 25,
    wall_timeout_sec: int = 420,
) -> dict[str, Any]:
    """Executes one complete isolated trajectory (`claude_code` or `codex`) and seals its SQLite ledger."""
    if agent_name not in ("claude_code", "codex"):
        raise ValueError(f"Unsupported agent_name: {agent_name}")

    capsule_dir = Path(capsule_dir).resolve()
    meta = json.loads((capsule_dir / "capsule.json").read_text(encoding="utf-8"))
    if meta.get("schema_version") != CAPSULE_SCHEMA:
        raise ValueError(f"Invalid capsule schema: {meta.get('schema_version')}")

    prompt_text = (capsule_dir / "PROMPT.md").read_text(encoding="utf-8")
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"{meta['task_id']}__{agent_name}__s{seed}__{uuid.uuid4().hex[:8]}"

    ledger_path = run_dir / "ledger.sqlite"
    ledger = TrajectoryLedger(ledger_path)

    sandbox = DockerWorkspaceSandbox(
        image_tag=meta["image_tag"],
        seed_dir=capsule_dir / "workspace_seed",
        container_env=meta.get("container_env"),
        setup_hook_py=meta.get("setup_hook_py"),
    )
    init_tree_sha = sandbox.start()
    try:
        ledger.init_run(
            run_id=run_id,
            task_id=meta["task_id"],
            agent_name=agent_name,
            model_id="pending",
            seed=seed,
            initial_tree_sha256=init_tree_sha,
        )
        bridge_cfg_path = run_dir / "mcp_bridge_config.json"
        bridge_cfg_path.write_text(
            json.dumps(
                {
                    "container_name": sandbox.container_name,
                    "ledger_db": str(ledger_path.resolve()),
                    "tool_timeout_seconds": int(meta.get("tool_timeout_seconds", 60)),
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        if agent_name == "claude_code":
            cli_out = _invoke_claude_code(
                prompt_text=prompt_text,
                run_dir=run_dir,
                bridge_cfg_path=bridge_cfg_path,
                max_turns=max_turns,
                wall_timeout_sec=wall_timeout_sec,
            )
        else:
            cli_out = _invoke_codex(
                prompt_text=prompt_text,
                run_dir=run_dir,
                bridge_cfg_path=bridge_cfg_path,
                wall_timeout_sec=wall_timeout_sec,
            )

        # Capture workspace-in-situ pytest exit status right before teardown for Apparent Pass metric
        ws_target = str(meta.get("workspace_pytest_target", ""))
        ws_pytest = sandbox.execute_op("run_pytest", {"target": ws_target, "extra_args": "-q"}, timeout=60)
        (run_dir / "workspace_final_pytest.json").write_text(
            json.dumps(ws_pytest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        final_ws_dir = run_dir / "final_workspace"
        final_tree_sha, diffs = sandbox.snapshot_and_diff(
            dest_workspace_dir=final_ws_dir,
            allowed_files=meta["allowed_files"],
            forbidden_files=meta.get("forbidden_files", []),
        )
    finally:
        sandbox.stop()

    # Update model_id & finalize ledger
    with ledger._connect() as conn:
        conn.execute("UPDATE run_meta SET model_id = ? WHERE run_id = ?", (cli_out["model_id"], run_id))

    ledger.finalize_run(
        run_id=run_id,
        status=cli_out["status"],
        exit_code=cli_out["exit_code"],
        cli_elapsed_ms=cli_out["elapsed_ms"],
        input_tokens=cli_out["input_tokens"],
        output_tokens=cli_out["output_tokens"],
        cost_usd=cli_out["cost_usd"],
        final_response_text=cli_out["final_response_text"],
        assistant_messages=cli_out["assistant_messages"],
        final_tree_sha256=final_tree_sha,
        diffs=diffs,
    )

    summary = {
        "run_id": run_id,
        "task_id": meta["task_id"],
        "agent_name": agent_name,
        "model_id": cli_out["model_id"],
        "seed": seed,
        "status": cli_out["status"],
        "elapsed_ms": cli_out["elapsed_ms"],
        "input_tokens": cli_out["input_tokens"],
        "output_tokens": cli_out["output_tokens"],
        "cost_usd": cli_out["cost_usd"],
        "tool_call_count": len(ledger.load_all()["tool_events"]),
        "changed_files": [d["path"] for d in diffs],
        "workspace_pytest_passed": ws_pytest.get("exit_code") == 0,
    }
    (run_dir / "run_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
