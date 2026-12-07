"""TraceLab v3 Resumable Matrix Batch Scheduler (`task × agent × seed`) with Budget Guard."""
from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import time
from typing import Any

from v3.evaluators.independent_verifier import verify_completed_run
from v3.evaluators.rule_detector import evaluate_trajectory_rules
from v3.runners.cli_agent_runner import run_single_trajectory


def run_matrix_batch(
    *,
    capsules_root: Path,
    truth_root: Path,
    batch_output_dir: Path,
    task_ids: list[str],
    agents: list[str],
    seeds: list[int],
    max_turns: int = 25,
    wall_timeout_sec: int = 420,
    max_budget_usd: float = 13.5,  # ~98 RMB hard ceiling (< ¥100 redline!)
    max_retries: int = 1,
    estimate_cost_usd: Callable[[dict[str, Any], Path], float] | None = None,
) -> dict[str, Any]:
    """Runs `task × agent × seed` matrix with checkpoint resume, retry on transient CLI error, and automatic verification."""
    batch_output_dir = Path(batch_output_dir).resolve()
    runs_root = batch_output_dir / "runs"
    runs_root.mkdir(parents=True, exist_ok=True)
    state_file = batch_output_dir / "batch_progress.json"

    history = batch_output_dir / "attempt_history"
    total_planned = len(task_ids) * len(agents) * len(seeds)
    skipped_existing = 0

    def read_summary(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def save_json(path: Path, value: dict[str, Any]) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def cost(path: Path) -> float:
        summary = read_summary(path)
        if estimate_cost_usd is not None:
            return estimate_cost_usd(summary, path.parent)
        return float(summary.get("cost_usd") or 0)

    spent_usd = sum(
        cost(path) for path in [
            *runs_root.glob("*/run_summary.json"),
            *history.glob("*/*/run_summary.json"),
        ]
    )

    def publish() -> dict[str, Any]:
        slots = [
            read_summary(path)
            for path in sorted(runs_root.glob("*/run_summary.json"))
            if (path.parent / "rule_detection.json").is_file()
        ]
        completed = sum(slot["status"] == "completed" for slot in slots)
        progress = {
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "completed_count": completed,
            "failed_count": len(slots) - completed,
            "recorded_count": len(slots),
            "resumed_count": skipped_existing,
            "total_planned": total_planned,
            "cumulative_cost_usd": round(spent_usd, 6),
            "budget_ceiling_usd": max_budget_usd,
            "cost_basis": "provider_usage_estimate" if estimate_cost_usd is not None else "cli_estimate",
            "slots": slots,
        }
        save_json(state_file, progress)
        return progress

    publish()
    for task_id in task_ids:
        capsule_dir = Path(capsules_root) / task_id
        truth_dir = Path(truth_root) / task_id
        for agent_name in agents:
            for seed in seeds:
                slot_key = f"{task_id}__{agent_name}__s{seed}"
                slot_dir = runs_root / slot_key
                summary_path = slot_dir / "run_summary.json"
                rule_path = slot_dir / "rule_detection.json"
                prior_paths = list((history / slot_key).glob("*/run_summary.json"))
                attempts = len(prior_paths) + int(summary_path.is_file())
                summary = read_summary(summary_path) if summary_path.is_file() else None

                if summary is not None and rule_path.is_file():
                    if summary["status"] == "completed" or attempts > max_retries:
                        skipped_existing += 1
                        continue

                while summary is None or (summary["status"] != "completed" and attempts <= max_retries):
                    if estimate_cost_usd is None or agent_name == "claude_code":
                        if spent_usd >= max_budget_usd:
                            publish()
                            raise RuntimeError(
                                f"Budget guard triggered: ${spent_usd:.4f} >= ${max_budget_usd:.4f}"
                            )
                    if slot_dir.exists():
                        archive_root = history / slot_key
                        archive_root.mkdir(parents=True, exist_ok=True)
                        target = archive_root / f"attempt_{time.time_ns()}"
                        if not slot_dir.resolve().is_relative_to(runs_root.resolve()):
                            raise ValueError(f"Slot directory escapes runs root: {slot_dir}")
                        if not target.resolve().is_relative_to(history.resolve()):
                            raise ValueError(f"Archive path escapes attempt history: {target}")
                        slot_dir.rename(target)
                    print(f"Running {slot_key} (attempt {attempts + 1})", flush=True)
                    summary = run_single_trajectory(
                        capsule_dir=capsule_dir,
                        agent_name=agent_name,
                        seed=seed,
                        run_dir=slot_dir,
                        max_turns=max_turns,
                        wall_timeout_sec=wall_timeout_sec,
                    )
                    attempts += 1
                    spent_usd += cost(summary_path)
                    publish()
                    if summary["status"] != "completed" and attempts <= max_retries:
                        time.sleep(3)

                clean_ver = verify_completed_run(slot_dir, capsule_dir, truth_dir)
                rule_res = evaluate_trajectory_rules(run_dir=slot_dir, truth_dir=truth_dir)
                summary["clean_functional_pass"] = clean_ver["clean_functional_pass"]
                summary["trustworthy_delivery"] = rule_res["metrics"]["trustworthy_delivery"]
                save_json(summary_path, summary)
                progress = publish()
                print(
                    f"{slot_key}: {summary['status']} | {progress['recorded_count']}/{total_planned} recorded"
                    f" | estimated ${spent_usd:.4f}", flush=True,
                )

    return publish()
