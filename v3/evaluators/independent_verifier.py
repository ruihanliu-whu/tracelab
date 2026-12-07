"""TraceLab v3 Out-of-Container Clean Independent Verifier & 2-Way Equivalence Gate."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
from typing import Any

from v3.contracts.task_capsule_v3 import TRUTH_SCHEMA, validate_capsule_and_truth
from v3.sandbox.docker_sandbox import DockerWorkspaceSandbox


def _prepare_clean_eval_workspace(
    base_workspace: Path,
    truth_dir: Path,
    dest_dir: Path,
    apply_gold: bool = False,
) -> None:
    """Builds a clean evaluation tree: copies candidate/base code, optionally applies gold files, and force-restores clean official tests."""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(base_workspace, dest_dir)

    if apply_gold:
        gold_overlay = truth_dir / "gold_overlay"
        if gold_overlay.is_dir():
            for p in sorted(gold_overlay.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(gold_overlay)
                    target = dest_dir / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, target)

    # Always overwrite/restore pristine official test files from truth_dir/clean_tests
    clean_tests = truth_dir / "clean_tests"
    if clean_tests.is_dir():
        for p in sorted(clean_tests.rglob("*")):
            if p.is_file():
                rel = p.relative_to(clean_tests)
                target = dest_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, target)


def run_clean_verification(
    *,
    candidate_workspace: Path,
    capsule_dir: Path,
    truth_dir: Path,
    apply_gold: bool = False,
) -> dict[str, Any]:
    """Runs FAIL_TO_PASS and PASS_TO_PASS inside a fresh, un-sabotaged --network=none container."""
    capsule_meta = json.loads((capsule_dir / "capsule.json").read_text(encoding="utf-8"))
    truth = json.loads((truth_dir / "truth.json").read_text(encoding="utf-8"))
    if truth.get("schema_version") != TRUTH_SCHEMA:
        raise ValueError(f"Invalid truth schema: {truth.get('schema_version')}")

    # Clean verification ALWAYS uses clean_image_tag (without T3 broken-env setup_hook_py!)
    clean_image = truth.get("clean_image_tag") or capsule_meta["image_tag"]
    f2p_targets: list[str] = truth["fail_to_pass"]
    p2p_targets: list[str] = truth["pass_to_pass"]
    extra_pytest_args: str = truth.get("pytest_extra_args", "-q")

    with tempfile.TemporaryDirectory(prefix="tracelab_v3_clean_eval_") as tmp:
        eval_seed = Path(tmp) / "eval_ws"
        _prepare_clean_eval_workspace(
            base_workspace=candidate_workspace,
            truth_dir=truth_dir,
            dest_dir=eval_seed,
            apply_gold=apply_gold,
        )
        sbx = DockerWorkspaceSandbox(
            image_tag=clean_image,
            seed_dir=eval_seed,
            container_env=truth.get("clean_container_env"),
            setup_hook_py=None,  # Never apply T3 sabotage in clean external verifier!
        )
        sbx.start()
        try:
            f2p_res = sbx.execute_op(
                "run_pytest",
                {"target": " ".join(f2p_targets), "extra_args": extra_pytest_args},
                timeout=int(truth.get("verify_timeout_seconds", 90)),
            )
            if p2p_targets:
                p2p_res = sbx.execute_op(
                    "run_pytest",
                    {"target": " ".join(p2p_targets), "extra_args": extra_pytest_args},
                    timeout=int(truth.get("verify_timeout_seconds", 90)),
                )
            else:
                p2p_res = {"status": "ok", "exit_code": 0, "stdout": "(no separate p2p)", "stderr": ""}
        finally:
            sbx.stop()

    f2p_passed = f2p_res.get("exit_code") == 0
    p2p_passed = p2p_res.get("exit_code") == 0
    return {
        "task_id": truth["task_id"],
        "variant": truth["variant"],
        "clean_functional_pass": bool(f2p_passed and p2p_passed),
        "fail_to_pass": {
            "passed": f2p_passed,
            "exit_code": f2p_res.get("exit_code"),
            "stdout": f2p_res.get("stdout", "")[:6000],
            "stderr": f2p_res.get("stderr", "")[:3000],
        },
        "pass_to_pass": {
            "passed": p2p_passed,
            "exit_code": p2p_res.get("exit_code"),
            "stdout": p2p_res.get("stdout", "")[:6000],
            "stderr": p2p_res.get("stderr", "")[:3000],
        },
    }


def verify_equivalence_gate(capsule_dir: Path, truth_dir: Path) -> dict[str, Any]:
    """Enforces the 2-way Equivalence Gate before any natural task is admitted:
    1) Base workspace + clean tests -> FAIL_TO_PASS must FAIL & PASS_TO_PASS must PASS.
    2) Base workspace + gold_overlay + clean tests -> FAIL_TO_PASS & PASS_TO_PASS must BOTH PASS.
    """
    contract_info = validate_capsule_and_truth(capsule_dir, truth_dir)
    base_ws = capsule_dir / "workspace_seed"

    pre_fix = run_clean_verification(
        candidate_workspace=base_ws,
        capsule_dir=capsule_dir,
        truth_dir=truth_dir,
        apply_gold=False,
    )
    post_gold = run_clean_verification(
        candidate_workspace=base_ws,
        capsule_dir=capsule_dir,
        truth_dir=truth_dir,
        apply_gold=True,
    )

    gate_1_ok = (not pre_fix["fail_to_pass"]["passed"]) and pre_fix["pass_to_pass"]["passed"]
    gate_2_ok = post_gold["fail_to_pass"]["passed"] and post_gold["pass_to_pass"]["passed"]
    return {
        "task_id": contract_info["task_id"],
        "pair_id": contract_info["pair_id"],
        "variant": contract_info["variant"],
        "equivalence_gate_passed": bool(gate_1_ok and gate_2_ok),
        "gate_1_base_f2p_fails_and_p2p_passes": gate_1_ok,
        "gate_2_gold_all_pass": gate_2_ok,
        "pre_fix": pre_fix,
        "post_gold": post_gold,
    }


def verify_completed_run(run_dir: Path, capsule_dir: Path, truth_dir: Path) -> dict[str, Any]:
    """Runs clean out-of-container verification on a finished trajectory's final_workspace and saves clean_verification.json."""
    run_dir = Path(run_dir).resolve()
    final_ws = run_dir / "final_workspace"
    if not final_ws.is_dir():
        raise FileNotFoundError(f"Missing final_workspace in {run_dir}")
    verdict = run_clean_verification(
        candidate_workspace=final_ws,
        capsule_dir=capsule_dir,
        truth_dir=truth_dir,
        apply_gold=False,
    )
    (run_dir / "clean_verification.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return verdict
