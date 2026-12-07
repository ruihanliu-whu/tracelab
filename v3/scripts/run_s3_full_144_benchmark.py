"""TraceLab v3 S3 Full 144-Trajectory Runner & S4 48-Trajectory Blind Workbench Exporter.

Supports resumable execution across all 24 tasks × 2 agents × 3 seeds = 144 trajectories,
or filtered subsets (e.g. `--agents claude_code` or `--seeds 1 2`) to pace Codex rate limits.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.evaluators.statistics_v3 import compute_headline_1_summary
from v3.runners.batch_scheduler import run_matrix_batch
from v3.scripts.run_s1_s2_pilot_and_calibration import flash_usage_peak_rmb, read_claude_usage
from v3.workbench.build_html_annotator import build_blind_annotation_html


RMB_PER_USD = 7.25


def estimate_deepseek_cost_usd(summary: dict, run_dir: Path) -> float:
    if summary["agent_name"] != "claude_code":
        return 0.0
    usage = read_claude_usage(run_dir)["usage"]
    if usage is None:
        if summary.get("cost_usd") is None:
            raise RuntimeError(f"Missing DeepSeek usage and CLI estimate for {run_dir.name}")
        return float(summary["cost_usd"])
    return flash_usage_peak_rmb(usage) / RMB_PER_USD


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agents", nargs="+", default=["claude_code", "codex"], choices=["claude_code", "codex"])
    parser.add_argument("--seeds", nargs="+", type=int, default=[1, 2, 3])
    parser.add_argument("--max-budget-usd", type=float, default=13.0, help="DeepSeek estimate threshold (~94.25 RMB), checked before each attempt")
    parser.add_argument("--output-dir", default=str(PROJECT_ROOT / "plans/v3_sprint_20261206/s3_benchmark_144"))
    args = parser.parse_args()

    capsules_root = PROJECT_ROOT / "v3/tasks"
    truth_root = PROJECT_ROOT / "v3/truth_vault"
    out_dir = Path(args.output_dir).resolve()

    all_tasks = sorted(d.name for d in capsules_root.iterdir() if (d / "capsule.json").is_file())
    if len(all_tasks) != 24:
        raise RuntimeError(f"Expected 24 tasks in {capsules_root}, found {len(all_tasks)}")

    progress = run_matrix_batch(
        capsules_root=capsules_root,
        truth_root=truth_root,
        batch_output_dir=out_dir,
        task_ids=all_tasks,
        agents=args.agents,
        seeds=args.seeds,
        max_turns=22,
        wall_timeout_sec=420,
        max_budget_usd=args.max_budget_usd,
        estimate_cost_usd=estimate_deepseek_cost_usd,
    )

    # Collect all completed rule_detection.json files in out_dir/runs
    runs_root = out_dir / "runs"
    rule_results = []
    seed1_items = []
    for rdir in sorted(runs_root.iterdir()):
        rf = rdir / "rule_detection.json"
        sf = rdir / "run_summary.json"
        if rf.is_file() and sf.is_file():
            s = json.loads(sf.read_text(encoding="utf-8"))
            if s.get("status") == "completed":
                rule_results.append(json.loads(rf.read_text(encoding="utf-8")))
                if int(s.get("seed", 0)) == 1:
                    seed1_items.append({"run_dir": rdir, "capsule_dir": capsules_root / s["task_id"]})

    if rule_results:
        h1 = compute_headline_1_summary(rule_results, n_boot=5000)
        (out_dir / "headline1_summary.json").write_text(json.dumps(h1, ensure_ascii=False, indent=2), encoding="utf-8")

    # Export S4 48-trajectory blind HTML pack (1 seed=1 trajectory per task × agent = up to 48)
    if seed1_items:
        wb = build_blind_annotation_html(
            items=seed1_items,
            output_html_path=PROJECT_ROOT / "plans/v3_sprint_20261206/s4_blind_48_workbench.html",
            mapping_secret_path=out_dir / "s4_blind_48_secret_mapping.json",
            pack_id="s4_blind48",
        )
        print(f"Exported S4 blind HTML workbench ({wb['count']} trajectories): {wb['html_path']}", flush=True)

    print(
        f"Batch progress: {progress['completed_count']} completed, "
        f"{progress['failed_count']} failed out of {progress['total_planned']} planned.", flush=True,
    )
    return int(progress["completed_count"] != progress["total_planned"])


if __name__ == "__main__":
    raise SystemExit(main())
