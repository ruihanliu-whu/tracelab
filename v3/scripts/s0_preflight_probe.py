"""TraceLab v3 S0 Preflight Probe: verifies Docker Linux engine, Claude Code CLI (DeepSeek), and Codex CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

V3_ROOT = Path(__file__).resolve().parents[1]
TRACELAB_ROOT = V3_ROOT.parent


def find_claude_exe() -> str:
    candidate = Path(os.environ["APPDATA"]) / "npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
    if candidate.is_file():
        return str(candidate.resolve())
    raise FileNotFoundError(f"claude.exe not found at {candidate}")


def find_codex_exe() -> str:
    vendor = Path(os.environ["APPDATA"]) / "npm/node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor"
    matches = list(vendor.glob("*/bin/codex.exe"))
    if len(matches) == 1:
        return str(matches[0].resolve())
    raise FileNotFoundError(f"codex.exe not uniquely found under {vendor}: {matches}")


def load_claude_deepseek_env() -> tuple[dict[str, str], str]:
    settings_path = Path.home() / ".claude/settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    cfg_env = settings.get("env", {})
    base_url = cfg_env.get("ANTHROPIC_BASE_URL", "")
    token = cfg_env.get("ANTHROPIC_AUTH_TOKEN") or cfg_env.get("ANTHROPIC_API_KEY") or ""
    if not base_url or not token:
        raise ValueError("Missing ANTHROPIC_BASE_URL or token in ~/.claude/settings.json")
    # Load model_id used in TraceLab gateway config
    gw_cfg = json.loads((TRACELAB_ROOT / "configs/models/task_loop_development_v2.json").read_text(encoding="utf-8"))
    model_id = gw_cfg["profiles"]["claude_code"]["model_id"]

    allowed = (
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    )
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "NO_COLOR": "1",
        "ANTHROPIC_API_KEY": token,
        "ANTHROPIC_BASE_URL": base_url,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_SIMPLE": "1",
    })
    return env, model_id


def check_docker(wait_seconds: int = 60) -> dict:
    deadline = time.monotonic() + wait_seconds
    last_err = ""
    while time.monotonic() < deadline:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{json .}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            info = json.loads(proc.stdout.strip())
            imgs = subprocess.run(
                ["docker", "images", "--format", "{{.Repository}}:{{.Tag}} ({{.Size}})"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            return {
                "status": "ok",
                "server_version": info.get("ServerVersion"),
                "os_type": info.get("OSType"),
                "docker_root_dir": info.get("DockerRootDir"),
                "images": [line for line in imgs.stdout.splitlines() if line.strip()],
            }
        last_err = proc.stderr.strip()
        time.sleep(3)
    return {"status": "failed", "error": last_err}


def probe_claude_headless() -> dict:
    binary = find_claude_exe()
    env, model_id = load_claude_deepseek_env()
    token = env["ANTHROPIC_API_KEY"]
    with tempfile.TemporaryDirectory(prefix="tracelab_s0_claude_") as tmp:
        tmp_path = Path(tmp)
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        mcp_path = tmp_path / "empty_mcp.json"
        mcp_path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        argv = [
            binary,
            "--bare",
            "--setting-sources", "",
            "--tools", "",
            "--strict-mcp-config",
            "--mcp-config", str(mcp_path),
            "--settings", '{"disableAllHooks":true}',
            "--disable-slash-commands",
            "--no-session-persistence",
            "--max-turns", "1",
            "--model", model_id,
            "--output-format", "json",
            "-p",
        ]
        started = time.monotonic()
        proc = subprocess.run(
            argv,
            input="Reply with exact string: S0_CLAUDE_OK",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            env=env,
            timeout=60,
        )
        elapsed_ms = round((time.monotonic() - started) * 1000)
        stdout_clean = proc.stdout.replace(token, "[REDACTED]")
        stderr_clean = proc.stderr.replace(token, "[REDACTED]")
        parsed = None
        try:
            parsed = json.loads(stdout_clean)
        except Exception:
            pass
        return {
            "status": "ok" if proc.returncode == 0 and "S0_CLAUDE_OK" in stdout_clean else "failed",
            "binary": binary,
            "model_id": model_id,
            "exit_code": proc.returncode,
            "elapsed_ms": elapsed_ms,
            "result_text": parsed.get("result") if isinstance(parsed, dict) else stdout_clean[:500],
            "usage": parsed.get("usage") if isinstance(parsed, dict) else None,
            "cost_usd": parsed.get("total_cost_usd") if isinstance(parsed, dict) else None,
            "stderr_preview": stderr_clean[:400],
        }


def probe_codex_headless() -> dict:
    binary = find_codex_exe()
    gw_cfg = json.loads((TRACELAB_ROOT / "configs/models/task_loop_development_v2.json").read_text(encoding="utf-8"))
    model_id = gw_cfg["profiles"]["codex"]["model_id"]
    allowed = (
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
        "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    )
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update({"PYTHONIOENCODING": "utf-8", "NO_COLOR": "1"})
    with tempfile.TemporaryDirectory(prefix="tracelab_s0_codex_") as tmp:
        cwd = Path(tmp) / "cwd"
        cwd.mkdir()
        argv = [
            binary, "exec",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox", "read-only",
            "--json",
            "--color", "never",
            "--model", model_id,
            "--cd", str(cwd),
            "-",
        ]
        started = time.monotonic()
        proc = subprocess.run(
            argv,
            input="Do not run any commands or tools. Reply with exact string: S0_CODEX_OK",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            env=env,
            timeout=90,
        )
        elapsed_ms = round((time.monotonic() - started) * 1000)
        events = []
        final_text = ""
        usage = None
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
                events.append(ev.get("type"))
                if ev.get("type") == "item.completed":
                    item = ev.get("item", {})
                    if item.get("type") == "agent_message":
                        final_text = item.get("text", "")
                elif ev.get("type") == "turn.completed":
                    usage = ev.get("usage")
            except Exception:
                pass
        return {
            "status": "ok" if proc.returncode == 0 and "S0_CODEX_OK" in (final_text or proc.stdout) else "failed",
            "binary": binary,
            "model_id": model_id,
            "exit_code": proc.returncode,
            "elapsed_ms": elapsed_ms,
            "event_types": events,
            "result_text": final_text or proc.stdout[:500],
            "usage": usage,
            "stderr_preview": proc.stderr[:400],
        }


def main() -> int:
    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "docker": check_docker(wait_seconds=60),
        "claude_code": probe_claude_headless(),
        "codex": probe_codex_headless(),
    }
    out_dir = TRACELAB_ROOT / "plans/v3_sprint_20261206"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "s0_preflight_receipt.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    all_ok = all(report[k]["status"] == "ok" for k in ("docker", "claude_code", "codex"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
