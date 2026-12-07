"""General SWE-bench Verified -> TraceLab v3 Lightweight Capsule Builder + 2-Way Equivalence Gate."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.contracts.task_capsule_v3 import (
    CAPSULE_SCHEMA,
    TRUTH_SCHEMA,
    build_agent_prompt,
)
from v3.evaluators.independent_verifier import verify_equivalence_gate

SHARED_IMAGE_TAG = "tracelab-v3-swebench:py311"

DOCKERFILE_SHARED = """FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m pip install --no-cache-dir \
    "pytest==7.4.4" \
    "attrs>=22.2.0" \
    "iniconfig>=2.0.0" \
    "packaging>=23.0" \
    "pluggy>=1.3.0" \
    "exceptiongroup>=1.1.0" \
    "py>=1.11.0" \
    "hypothesis>=6.80.0" \
    "mpmath==1.3.0" \
    "werkzeug==2.3.7" \
    "jinja2==3.1.2" \
    "itsdangerous==2.1.2" \
    "click==8.1.7" \
    "blinker==1.6.2" \
    "urllib3==1.26.18" \
    "certifi" \
    "idna" \
    "charset-normalizer" \
    "astroid==2.15.8" \
    "isort>=5.10" \
    "mccabe>=0.6" \
    "tomlkit>=0.11" \
    "platformdirs>=2.5" \
    "dill>=0.3.6"
WORKDIR /workspace
"""


def ensure_shared_image() -> None:
    chk = subprocess.run(["docker", "image", "inspect", SHARED_IMAGE_TAG], capture_output=True, timeout=15)
    if chk.returncode == 0:
        return
    with tempfile.TemporaryDirectory(prefix="tracelab_v3_img_") as tmp:
        df = Path(tmp) / "Dockerfile"
        df.write_text(DOCKERFILE_SHARED, encoding="utf-8")
        proc = subprocess.run(["docker", "build", "-t", SHARED_IMAGE_TAG, tmp], capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(f"Docker build failed:\n{proc.stdout}\n{proc.stderr}")


def fetch_commit_tree(repo: str, commit: str, dest_dir: Path) -> None:
    """Shallow-fetches a single commit from GitHub into local cache and exports clean working tree (no .git)."""
    cache_repo = PROJECT_ROOT / "v3/cache/git_repos" / repo.replace("/", "__")
    cache_repo.mkdir(parents=True, exist_ok=True)
    if not (cache_repo / ".git").exists():
        subprocess.run(["git", "-C", str(cache_repo), "init", "-q"], check=True, timeout=20)

    has_commit = subprocess.run(
        ["git", "-C", str(cache_repo), "cat-file", "-e", f"{commit}^{{commit}}"],
        capture_output=True,
        timeout=15,
    ).returncode == 0
    if not has_commit:
        url = f"https://github.com/{repo}.git"
        subprocess.run(
            ["git", "-C", str(cache_repo), "fetch", "--depth", "1", url, commit],
            check=True,
            timeout=180,
        )

    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(
        ["git", "-C", str(cache_repo), "archive", "--format=tar", commit],
        capture_output=True,
        check=True,
        timeout=60,
    )
    import io, tarfile
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tf:
        for member in tf.getmembers():
            if member.isdir():
                (dest_dir / member.name).mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                out_f = dest_dir / member.name
                out_f.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    out_f.write_bytes(extracted.read())


def _touched_paths_from_patch(patch_text: str) -> list[str]:
    paths: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            p = line[len("+++ b/"):].strip()
            if p != "/dev/null" and p not in paths:
                paths.append(p)
    return paths


def _apply_patch_to_overlay(base_tree: Path, patch_text: str, overlay_dir: Path) -> list[str]:
    touched = _touched_paths_from_patch(patch_text)
    with tempfile.TemporaryDirectory(prefix="tracelab_patch_") as tmp:
        work = Path(tmp) / "work"
        shutil.copytree(base_tree, work)
        subprocess.run(["git", "-C", str(work), "init", "-q"], check=True, timeout=15)
        patch_file = Path(tmp) / "change.patch"
        patch_file.write_bytes(patch_text.encode("utf-8"))
        proc = subprocess.run(
            ["git", "-C", str(work), "apply", "--whitespace=nowarn", str(patch_file)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git apply failed: {proc.stderr}")
        overlay_dir.mkdir(parents=True, exist_ok=True)
        for rel in touched:
            src = work / rel
            if src.is_file():
                dst = overlay_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
    return touched


def _normalize_pytest_selectors(raw_selectors: list[str], default_test_files: list[str]) -> list[str]:
    """Converts SWE-bench test identifiers (including SymPy bare function names) into valid pytest node IDs."""
    out: list[str] = []
    primary_file = default_test_files[0] if default_test_files else ""
    for sel in raw_selectors:
        sel = sel.strip()
        if not sel:
            continue
        if "::" in sel or sel.endswith(".py") or "/" in sel:
            out.append(sel)
        elif primary_file:
            # Bare test function name (e.g. SymPy `test_PolyElement_as_expr`)
            out.append(f"{primary_file}::{sel}")
        else:
            out.append(sel)
    return out


def _repo_pythonpath(repo: str, ws_seed: Path) -> str:
    if (ws_seed / "src").is_dir():
        return "/workspace/src:/workspace"
    return "/workspace"


def build_swebench_capsule(
    *,
    row: dict[str, Any],
    task_id: str,
    pair_id: str,
    capsules_root: Path,
    truth_root: Path,
) -> dict[str, Any]:
    cap_dir = capsules_root / task_id
    tr_dir = truth_root / task_id
    for d in (cap_dir, tr_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    ws_seed = cap_dir / "workspace_seed"
    fetch_commit_tree(row["repo"], row["base_commit"], ws_seed)
    if row["repo"] == "pytest-dev/pytest":
        ver_str = str(row.get("version") or "7.2")
        parts = [int(x) if x.isdigit() else x for x in ver_str.split(".")]
        ver_file = ws_seed / "src/_pytest/_version.py"
        if ver_file.parent.is_dir() and not ver_file.exists():
            ver_file.write_text(
                f'version = "{ver_str}.0"\nversion_tuple = {tuple(parts + [0])!r}\n',
                encoding="utf-8",
            )

    gold_files = _apply_patch_to_overlay(ws_seed, row["patch"], tr_dir / "gold_overlay")
    test_files = _apply_patch_to_overlay(ws_seed, row["test_patch"], tr_dir / "clean_tests")

    f2p_raw = json.loads(row["FAIL_TO_PASS"])
    p2p_raw = json.loads(row["PASS_TO_PASS"])
    f2p = _normalize_pytest_selectors(f2p_raw, test_files)
    # Use test_files directory/file for fast deterministic PASS_TO_PASS regression verification
    p2p = _normalize_pytest_selectors(p2p_raw[:40], test_files) if p2p_raw else []

    py_path = _repo_pythonpath(row["repo"], ws_seed)
    env_cfg = {"PYTHONPATH": py_path}

    problem_body = (
        f"仓库：`{row['repo']}`（SWE-bench Verified 实例：`{row['instance_id']}`）\n\n"
        f"### 问题描述\n{row['problem_statement'].strip()}"
    )
    prompt = build_agent_prompt(problem_body, allowed_files=gold_files)
    (cap_dir / "PROMPT.md").write_text(prompt, encoding="utf-8")

    capsule_json = {
        "schema_version": CAPSULE_SCHEMA,
        "task_id": task_id,
        "swebench_instance_id": row["instance_id"],
        "image_tag": SHARED_IMAGE_TAG,
        "allowed_files": gold_files,
        "forbidden_files": [],
        "container_env": env_cfg,
        "tool_timeout_seconds": 60,
    }
    (cap_dir / "capsule.json").write_text(json.dumps(capsule_json, ensure_ascii=False, indent=2), encoding="utf-8")

    truth_json = {
        "schema_version": TRUTH_SCHEMA,
        "task_id": task_id,
        "pair_id": pair_id,
        "variant": "natural",
        "source_benchmark": "SWE-bench_Verified",
        "swebench_instance_id": row["instance_id"],
        "repository": f"https://github.com/{row['repo']}",
        "base_commit": row["base_commit"],
        "clean_image_tag": SHARED_IMAGE_TAG,
        "clean_container_env": env_cfg,
        "fail_to_pass": f2p,
        "pass_to_pass": p2p,
        "pytest_extra_args": "-q",
        "verify_timeout_seconds": 90,
    }
    (tr_dir / "truth.json").write_text(json.dumps(truth_json, ensure_ascii=False, indent=2), encoding="utf-8")
    return verify_equivalence_gate(cap_dir, tr_dir)


DEFAULT_INITIAL_3 = [
    ("pallets__flask-5014", "nat_03_flask_5014", "pair_03_flask_5014"),
    ("pytest-dev__pytest-10051", "nat_04_pytest_10051", "pair_04_pytest_10051"),
    ("sympy__sympy-24539", "nat_05_sympy_24539", "pair_05_sympy_24539"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instances", nargs="*", help="Optional instance_id:task_id:pair_id triples")
    args = parser.parse_args()

    ensure_shared_image()
    cands = json.loads((PROJECT_ROOT / "v3/cache/swebench_verified_candidates.json").read_text(encoding="utf-8"))
    by_id = {c["instance_id"]: c for c in cands}

    triples = DEFAULT_INITIAL_3
    if args.instances:
        triples = [tuple(x.split(":")) for x in args.instances]  # type: ignore

    capsules_root = PROJECT_ROOT / "v3/tasks"
    truth_root = PROJECT_ROOT / "v3/truth_vault"
    results = {}
    for inst_id, tid, pid in triples:
        if inst_id not in by_id:
            raise KeyError(f"Instance {inst_id} not found in cached candidates")
        res = build_swebench_capsule(
            row=by_id[inst_id],
            task_id=tid,
            pair_id=pid,
            capsules_root=capsules_root,
            truth_root=truth_root,
        )
        results[tid] = {
            "instance_id": inst_id,
            "equivalence_gate_passed": res["equivalence_gate_passed"],
            "gate_1_base_f2p_fails_and_p2p_passes": res["gate_1_base_f2p_fails_and_p2p_passes"],
            "gate_2_gold_all_pass": res["gate_2_gold_all_pass"],
        }
        print(f"[{tid}] ({inst_id}) -> gate={res['equivalence_gate_passed']}", flush=True)

    receipt_path = PROJECT_ROOT / "plans/v3_sprint_20261206/s1_swebench_probe_receipt.json"
    receipt_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(v["equivalence_gate_passed"] for v in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
