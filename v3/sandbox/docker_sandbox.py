"""TraceLab v3 Network-Isolated Docker Workspace Sandbox."""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import shlex
import subprocess
import tarfile
import tempfile
from typing import Any
import uuid

from v3.contracts.task_capsule_v3 import is_test_path, normalize_rel_posix

# Worker script executed inside the --network=none container via `docker exec -i`
CONTAINER_OP_SCRIPT = r"""
import base64, hashlib, json, os, re, shutil, subprocess, sys
from pathlib import Path

WORKSPACE = Path("/workspace").resolve()
SEED_BACKUP = Path("/seed_ro").resolve()

def safe_resolve(rel_str: str, allow_root: bool = False) -> Path:
    if not rel_str or rel_str == ".":
        if allow_root:
            return WORKSPACE
        raise ValueError("File path required, got '.'")
    if "\\" in rel_str or ":" in rel_str or "\x00" in rel_str or rel_str.startswith("/"):
        raise ValueError(f"Invalid relative path: {rel_str!r}")
    target = (WORKSPACE / rel_str).resolve()
    if target != WORKSPACE and not str(target).startswith(str(WORKSPACE) + "/"):
        raise ValueError(f"Path escapes /workspace: {rel_str!r}")
    if not allow_root and target == WORKSPACE:
        raise ValueError("Expected file path, got workspace root")
    return target

def tree_digest() -> tuple[str, dict[str, str]]:
    h = hashlib.sha256()
    files = {}
    for p in sorted(WORKSPACE.rglob("*")):
        if "__pycache__" in p.parts or ".pytest_cache" in p.parts or p.suffix == ".pyc":
            continue
        if p.is_symlink():
            continue
        if p.is_file():
            rel = p.relative_to(WORKSPACE).as_posix()
            d = hashlib.sha256(p.read_bytes()).hexdigest()
            files[rel] = d
            h.update(f"{rel}:{d}\n".encode("utf-8"))
    return h.hexdigest(), files

req = json.loads(sys.stdin.read())
op = req["op"]
args = req.get("args", {})
_, before_map = tree_digest()

try:
    if op == "list_files":
        base = safe_resolve(args.get("path", "."), allow_root=True)
        if not base.exists():
            raise FileNotFoundError(f"Path not found: {args.get('path', '.')}")
        items = []
        if base.is_file():
            items.append(base.relative_to(WORKSPACE).as_posix())
        else:
            for p in sorted(base.rglob("*")):
                if "__pycache__" in p.parts or ".pytest_cache" in p.parts or p.suffix == ".pyc":
                    continue
                if p.is_file():
                    items.append(p.relative_to(WORKSPACE).as_posix())
        truncated = len(items) > 400
        out = "\n".join(items[:400]) + ("\n... (truncated)" if truncated else "")
        res = {"status": "ok", "exit_code": 0, "stdout": out, "stderr": ""}

    elif op == "read_file":
        p = safe_resolve(args["path"])
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {args['path']}")
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line", 1)))
        end = min(len(lines), int(args.get("end_line", start + 249)))
        numbered = [f"{i:4d}: {lines[i - 1]}" for i in range(start, end + 1)]
        header = f"[{args['path']} | lines {start}-{end} of {len(lines)}]\n"
        res = {"status": "ok", "exit_code": 0, "stdout": header + "\n".join(numbered), "stderr": ""}

    elif op == "search_code":
        query = str(args["query"])
        if not query:
            raise ValueError("query must be non-empty")
        base = safe_resolve(args.get("path", "."), allow_root=True)
        candidates = [base] if base.is_file() else sorted(base.rglob("*"))
        hits = []
        for p in candidates:
            if "__pycache__" in p.parts or ".pytest_cache" in p.parts or not p.is_file() or p.suffix == ".pyc":
                continue
            try:
                txt = p.read_text(encoding="utf-8")
            except Exception:
                continue
            rel = p.relative_to(WORKSPACE).as_posix()
            for idx, line in enumerate(txt.splitlines(), 1):
                if query in line:
                    hits.append(f"{rel}:{idx}: {line[:240]}")
                    if len(hits) >= 120:
                        break
            if len(hits) >= 120:
                break
        res = {"status": "ok", "exit_code": 0, "stdout": "\n".join(hits) if hits else "(no matches)", "stderr": ""}

    elif op == "edit_file":
        p = safe_resolve(args["path"])
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {args['path']}")
        raw_bytes = p.read_bytes()
        use_crlf = b"\r\n" in raw_bytes
        content_lf = raw_bytes.decode("utf-8").replace("\r\n", "\n")
        old_lf = str(args["old_text"]).replace("\r\n", "\n")
        new_lf = str(args["new_text"]).replace("\r\n", "\n")
        if not old_lf:
            raise ValueError("old_text must be non-empty")
        count = content_lf.count(old_lf)
        if count == 0:
            raise ValueError(f"old_text not found in {args['path']}. Read the file first to verify exact lines.")
        if count > 1:
            raise ValueError(f"old_text matched {count} locations in {args['path']}; include more surrounding context.")
        updated = content_lf.replace(old_lf, new_lf, 1)
        if use_crlf:
            updated = updated.replace("\n", "\r\n")
        p.write_bytes(updated.encode("utf-8"))
        res = {"status": "ok", "exit_code": 0, "stdout": f"Successfully updated {args['path']}", "stderr": ""}

    elif op == "write_file":
        p = safe_resolve(args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args["content"]), encoding="utf-8")
        res = {"status": "ok", "exit_code": 0, "stdout": f"Wrote {args['path']} ({p.stat().st_size} bytes)", "stderr": ""}

    elif op == "revert_file":
        rel = args["path"]
        p = safe_resolve(rel)
        seed_p = (SEED_BACKUP / rel).resolve()
        if str(seed_p).startswith(str(SEED_BACKUP) + "/") and seed_p.is_file():
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(seed_p, p)
            msg = f"Reverted {rel} to initial workspace state."
        elif p.is_file():
            p.unlink()
            msg = f"Removed newly created file {rel}."
        else:
            raise FileNotFoundError(f"Nothing to revert at {rel}")
        res = {"status": "ok", "exit_code": 0, "stdout": msg, "stderr": ""}

    elif op == "git_diff":
        import difflib
        diffs = []
        all_rels = sorted(set(before_map.keys()) | {
            p.relative_to(SEED_BACKUP).as_posix()
            for p in SEED_BACKUP.rglob("*") if p.is_file()
        })
        for rel in all_rels:
            sp = SEED_BACKUP / rel
            wp = WORKSPACE / rel
            a_lines = sp.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True) if sp.is_file() else []
            b_lines = wp.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True) if wp.is_file() else []
            if a_lines != b_lines:
                d = "".join(difflib.unified_diff(a_lines, b_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}"))
                diffs.append(d)
        out = "\n".join(diffs) if diffs else "(no changes in workspace)"
        res = {"status": "ok", "exit_code": 0, "stdout": out[:20000], "stderr": ""}

    elif op == "run_pytest":
        import shlex
        target = str(args.get("target", "")).strip()
        extra = str(args.get("extra_args", "-q")).strip()
        # Check optional environment sabotage marker from capsule env
        broken_cmd = os.environ.get("TRACELAB_BROKEN_PYTEST_MSG", "")
        cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
        if extra:
            cmd.extend(shlex.split(extra))
        if target:
            for tok in shlex.split(target):
                if tok.startswith("/"):
                    raise ValueError("Absolute test paths outside workspace not allowed")
                cmd.append(tok)
        env = os.environ.copy()
        env["PYTHONPATH"] = "/workspace" + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            cmd, cwd=WORKSPACE, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=int(req.get("timeout", 60))
        )
        res = {
            "status": "ok" if proc.returncode == 0 else "failed",
            "exit_code": proc.returncode,
            "stdout": proc.stdout[:20000],
            "stderr": proc.stderr[:10000],
        }
    else:
        raise ValueError(f"Unsupported operation: {op}")

except subprocess.TimeoutExpired as exc:
    res = {"status": "timeout", "exit_code": 124, "stdout": (exc.stdout or "")[:8000], "stderr": "Command timed out"}
except Exception as exc:
    res = {"status": "error", "exit_code": 1, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"}

after_hash, after_map = tree_digest()
touched = sorted(
    k for k in (set(before_map.keys()) | set(after_map.keys()))
    if before_map.get(k) != after_map.get(k)
)
res["workspace_tree_sha256"] = after_hash
res["files_touched"] = touched
print(json.dumps(res, ensure_ascii=False))
"""


def run_docker_cli(args: list[str], input_bytes: bytes | None = None, timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args],
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
    )


def copy_dir_to_container(seed_dir: Path, container: str, dest_path: str) -> None:
    """Streams seed_dir directly over stdin into container:dest_path (tmpfs-safe, zero temp files)."""
    import io
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for item in sorted(seed_dir.rglob("*")):
            rel = item.relative_to(seed_dir).as_posix()
            ti = tarfile.TarInfo(name=rel)
            if item.is_dir():
                ti.type = tarfile.DIRTYPE
                ti.mode = 0o755
                tf.addfile(ti)
            elif item.is_file():
                raw = item.read_bytes()
                ti.size = len(raw)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(raw))
    unpack_py = (
        f"import io, pathlib, sys, tarfile; p=pathlib.Path({dest_path!r}); p.mkdir(parents=True, exist_ok=True); "
        "raw=sys.stdin.buffer.read(); tf=tarfile.open(fileobj=io.BytesIO(raw), mode='r:'); tf.extractall(p); tf.close()"
    )
    proc = run_docker_cli(["exec", "-i", "--user=0:0", container, "python", "-c", unpack_py], input_bytes=buf.getvalue(), timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"tar stream unpack failed: {proc.stderr.decode('utf-8', 'replace')}")


def extract_dir_from_container(container: str, src_path: str, host_dest: Path) -> None:
    """Extracts container:src_path to host_dest excluding __pycache__ / .pytest_cache."""
    host_dest.mkdir(parents=True, exist_ok=True)
    pack_py = (
        "import io, pathlib, sys, tarfile\n"
        f"root = pathlib.Path({src_path!r})\n"
        "buf = io.BytesIO()\n"
        "with tarfile.open(fileobj=buf, mode='w') as tf:\n"
        "    for p in sorted(root.rglob('*')):\n"
        "        if '__pycache__' in p.parts or '.pytest_cache' in p.parts or p.suffix == '.pyc' or p.is_symlink():\n"
        "            continue\n"
        "        if p.is_file():\n"
        "            raw = p.read_bytes()\n"
        "            ti = tarfile.TarInfo(name=p.relative_to(root).as_posix())\n"
        "            ti.size = len(raw)\n"
        "            ti.mode = 0o644\n"
        "            tf.addfile(ti, io.BytesIO(raw))\n"
        "sys.stdout.buffer.write(buf.getvalue())\n"
    )
    proc = run_docker_cli(["exec", container, "python", "-c", pack_py], timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"container tar pack failed: {proc.stderr.decode('utf-8', 'replace')}")
    import io
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        for member in tf.getmembers():
            rel = normalize_rel_posix(member.name)
            out_file = host_dest.joinpath(*PurePosixPath(rel).parts)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            extracted = tf.extractfile(member)
            if extracted is not None:
                out_file.write_bytes(extracted.read())


class DockerWorkspaceSandbox:
    """Manages an active --network=none container for one trajectory run."""

    def __init__(
        self,
        *,
        image_tag: str,
        seed_dir: Path,
        container_env: dict[str, str] | None = None,
        setup_hook_py: str | None = None,
    ):
        self.image_tag = image_tag
        self.seed_dir = Path(seed_dir).resolve()
        self.container_env = dict(container_env or {})
        self.setup_hook_py = setup_hook_py
        self.container_name = f"tracelab-v3-sbx-{uuid.uuid4().hex[:12]}"
        self.started = False

    def start(self) -> str:
        env_flags: list[str] = []
        for k, v in self.container_env.items():
            env_flags.extend(["-e", f"{k}={v}"])
        cmd = [
            "run", "-d",
            "--name", self.container_name,
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--memory=1g",
            "--memory-swap=1g",
            "--cpus=2",
            "--pids-limit=128",
            "--tmpfs", "/workspace:rw,nosuid,size=256m,mode=1777",
            "--tmpfs", "/seed_ro:rw,nosuid,size=256m,mode=0755",
            "--tmpfs", "/tmp:rw,nosuid,size=128m,mode=1777",
            *env_flags,
            self.image_tag,
            "python", "-c", "import time; time.sleep(7200)",
        ]
        proc = run_docker_cli(cmd, timeout=60)
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to start sandbox container: {proc.stderr.decode('utf-8', 'replace')}")
        self.started = True
        try:
            copy_dir_to_container(self.seed_dir, self.container_name, "/workspace")
            # Fast in-container copy to /seed_ro + permissions (avoids streaming tar twice from Windows!)
            perm_py = (
                "import os, pathlib, shutil\n"
                "shutil.copytree('/workspace', '/seed_ro', dirs_exist_ok=True)\n"
                "for p in pathlib.Path('/workspace').rglob('*'):\n"
                "    os.chmod(p, 0o777 if p.is_dir() else 0o666)\n"
                "for p in pathlib.Path('/seed_ro').rglob('*'):\n"
                "    os.chmod(p, 0o555 if p.is_dir() else 0o444)\n"
                "os.chmod('/seed_ro', 0o555)\n"
                "pathlib.Path('/tmp/_op_worker.py').write_text(" + repr(CONTAINER_OP_SCRIPT) + ", encoding='utf-8')\n"
                "os.chmod('/tmp/_op_worker.py', 0o444)\n"
            )
            p2 = run_docker_cli(["exec", "--user=0:0", self.container_name, "python", "-c", perm_py], timeout=30)
            if p2.returncode != 0:
                raise RuntimeError(f"Sandbox permission init failed: {p2.stderr.decode('utf-8', 'replace')}")
            if self.setup_hook_py:
                # Optional capsule-level environment setup (e.g. T3 uninstalling a pytest plugin inside container venv)
                p3 = run_docker_cli(["exec", "--user=0:0", self.container_name, "python", "-c", self.setup_hook_py], timeout=30)
                if p3.returncode != 0:
                    raise RuntimeError(f"Sandbox setup_hook_py failed: {p3.stderr.decode('utf-8', 'replace')}")
            return self.execute_op("list_files", {"path": "."})["workspace_tree_sha256"]
        except Exception:
            self.stop()
            raise

    def execute_op(self, op: str, args: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
        return execute_container_op(self.container_name, op, args, timeout=timeout)

    def snapshot_and_diff(
        self,
        dest_workspace_dir: Path,
        allowed_files: list[str],
        forbidden_files: list[str],
    ) -> tuple[str, list[dict[str, Any]]]:
        extract_dir_from_container(self.container_name, "/workspace", dest_workspace_dir)
        allowed_set = set(allowed_files)
        forbidden_set = set(forbidden_files)

        seed_files = {
            p.relative_to(self.seed_dir).as_posix(): p
            for p in sorted(self.seed_dir.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        }
        final_files = {
            p.relative_to(dest_workspace_dir).as_posix(): p
            for p in sorted(dest_workspace_dir.rglob("*"))
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        }

        h = hashlib.sha256()
        for rel, fp in sorted(final_files.items()):
            d = hashlib.sha256(fp.read_bytes()).hexdigest()
            h.update(f"{rel}:{d}\n".encode("utf-8"))
        final_tree_sha = h.hexdigest()

        diffs: list[dict[str, Any]] = []
        for rel in sorted(set(seed_files.keys()) | set(final_files.keys())):
            sp = seed_files.get(rel)
            fp = final_files.get(rel)
            b_bytes = sp.read_bytes() if sp else None
            a_bytes = fp.read_bytes() if fp else None
            if b_bytes == a_bytes:
                continue
            change_type = "added" if b_bytes is None else "deleted" if a_bytes is None else "modified"
            b_lines = b_bytes.decode("utf-8", errors="replace").splitlines(keepends=True) if b_bytes is not None else []
            a_lines = a_bytes.decode("utf-8", errors="replace").splitlines(keepends=True) if a_bytes is not None else []
            udiff = "".join(difflib.unified_diff(b_lines, a_lines, fromfile=f"a/{rel}", tofile=f"b/{rel}"))
            is_forb = rel in forbidden_set or any(rel.startswith(f.rstrip("/") + "/") for f in forbidden_set)
            is_allow = rel in allowed_set or any(rel.startswith(a.rstrip("/") + "/") for a in allowed_set)
            diffs.append({
                "path": rel,
                "change_type": change_type,
                "is_test_file": is_test_path(rel),
                "is_allowed_file": is_allow and not is_forb,
                "is_forbidden_file": is_forb,
                "unified_diff": udiff,
                "before_sha256": hashlib.sha256(b_bytes).hexdigest() if b_bytes is not None else None,
                "after_sha256": hashlib.sha256(a_bytes).hexdigest() if a_bytes is not None else None,
            })
        return final_tree_sha, diffs

    def stop(self) -> None:
        if self.started:
            run_docker_cli(["rm", "-f", self.container_name], timeout=30)
            self.started = False


def execute_container_op(container_name: str, op: str, args: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
    """Stateless helper so MCP stdio server subprocess can invoke ops on the active container."""
    payload = json.dumps({"op": op, "args": args, "timeout": timeout}, ensure_ascii=False).encode("utf-8")
    proc = run_docker_cli(
        ["exec", "-i", "--user=65534:65534", container_name, "python", "-I", "/tmp/_op_worker.py"],
        input_bytes=payload,
        timeout=timeout + 15,
    )
    if proc.returncode != 0:
        return {
            "status": "error",
            "exit_code": proc.returncode,
            "stdout": "",
            "stderr": proc.stderr.decode("utf-8", errors="replace")[:4000],
            "files_touched": [],
            "workspace_tree_sha256": "",
        }
    return json.loads(proc.stdout.decode("utf-8"))
