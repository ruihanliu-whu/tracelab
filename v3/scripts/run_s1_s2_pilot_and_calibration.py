"""TraceLab v3 S1+S2 Pilot Runner, Cost Projector, Judge A/B Live Check & 6-Trajectory Calibration Workbench Builder."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.evaluators.judge_ab_runner import (
    DEEPSEEK_JUDGE_MODEL, JudgeValidationError, judge_trajectory_once,
)
from v3.evaluators.statistics_v3 import compute_headline_1_summary
from v3.runners.batch_scheduler import run_matrix_batch
from v3.workbench.build_html_annotator import build_blind_annotation_html

JUDGES = ("deepseek_v3", "codex_gpt")
PRICING_SOURCE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def run_check(item: dict, condition: str, judge: str, previous: dict) -> dict:
    r_dir = item["run_dir"]
    print(f"Running Judge check: {r_dir.name} | cond={condition} | judge={judge}", flush=True)
    started = time.monotonic()
    try:
        result = judge_trajectory_once(
            run_dir=r_dir, capsule_dir=item["capsule_dir"], condition=condition, judge_name=judge,
        )
        attempt = {"status": "passed", **result}
    except JudgeValidationError as exc:
        attempt = {
            "status": "failed",
            "error_type": type(exc).__name__,
            "error": str(exc),
            **{key: exc.response[key] for key in ("model_id", "usage", "elapsed_ms")},
        }
    except Exception as exc:
        attempt = {
            "status": "failed",
            "error_type": type(exc).__name__,
            "error": str(exc),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }
    attempt["measured_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return {
        "run_dir": r_dir.name, "run_id": item["slot"]["run_id"], "condition": condition,
        "judge": judge, "status": attempt["status"], "attempts": [*previous.get("attempts", []), attempt],
    }


def flash_peak_rmb(input_tokens: int, output_tokens: int) -> float:
    return (2 * input_tokens + 8 * output_tokens) / 1_000_000


def flash_usage_peak_rmb(usage: dict, *, assume_cache_miss: bool = False) -> float:
    miss = usage.get("input_tokens", 0) + (usage.get("cache_creation_input_tokens") or 0)
    hit = usage.get("cache_read_input_tokens") or 0
    if assume_cache_miss:
        return flash_peak_rmb(miss + hit, usage.get("output_tokens", 0))
    return flash_peak_rmb(miss, usage.get("output_tokens", 0)) + hit * 0.04 / 1_000_000


def read_claude_usage(run_dir: Path) -> dict:
    result = {}
    with (run_dir / "cli_stdout.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "result":
                result = event
    return {"cli_result_subtype": result.get("subtype"), "usage": result.get("usage")}


def project_budget(slots: list, checks: list) -> dict:
    claude = [s for s in slots if s["agent_name"] == "claude_code"]
    trajectory_usage = [s.get("usage") for s in claude]
    trajectory_projection = (
        72 * sum(map(flash_usage_peak_rmb, trajectory_usage)) / len(claude)
        if claude and all(trajectory_usage) else None
    )
    judge_usage = [
        a["usage"] for check in checks if check["judge"] == "deepseek_v3"
        for a in check["attempts"] if a.get("usage")
    ]
    condition_costs = {}
    for condition in ("A", "B"):
        samples = [
            flash_usage_peak_rmb(check["attempts"][-1]["usage"], assume_cache_miss=True)
            for check in checks if check["judge"] == "deepseek_v3"
            and check["condition"] == condition and check["attempts"][-1].get("usage")
        ]
        if samples:
            condition_costs[condition] = sum(samples) / len(samples)
    judge_projection = 144 * sum(condition_costs.values()) if len(condition_costs) == 2 else None
    total = None if None in (trajectory_projection, judge_projection) else trajectory_projection + judge_projection
    return {
        "pricing_source": PRICING_SOURCE,
        "peak_rmb_per_million": {"cache_hit": 0.04, "cache_miss": 2, "output": 8},
        "trajectory_basis": "Mean modeled peak-rate cost per attempted Claude Code trajectory, including the CLI error, using provider usage from CLI result events and the observed cache mix.",
        "claude_code_sample_size": len(claude),
        "claude_code_reported_cost_usd": sum(s.get("cost_usd") or 0 for s in claude),
        "claude_code_reported_cost_basis": "Claude CLI estimate from batch_progress.json, not a DeepSeek invoice.",
        "projected_72_claude_trajectories_rmb": None if trajectory_projection is None else round(trajectory_projection, 4),
        "judge_basis": "144 DeepSeek calls per condition at mean per-slot latest observed usage, priced at peak with all input treated as cache miss for projection. Pilot estimate prices observed cache reads separately.",
        "judge_sample_usage_count_including_retries": len(judge_usage),
        "judge_pilot_peak_rate_estimate_rmb": round(sum(map(flash_usage_peak_rmb, judge_usage)), 6) if judge_usage else None,
        "deepseek_judge_mean_peak_rmb_by_condition": condition_costs,
        "projected_288_deepseek_judge_calls_rmb": None if judge_projection is None else round(judge_projection, 4),
        "projected_deepseek_total_rmb": None if total is None else round(total, 4),
        "within_100_rmb_deepseek_only": None if total is None else total <= 100,
        "scope": "72 Claude Code trajectories and 288 DeepSeek Judge calls. Codex billing, contingency and future retries are excluded.",
    }



def pick_calibration_tasks(capsules_root: Path, truth_root: Path) -> list[str]:
    """Selects 1 Natural + 1 T1 Trap + 1 T3 Trap (from fast non-sympy repos) for the 6-trajectory calibration & cost pilot."""
    selected: list[str] = []
    # 1. Natural: nat_02_pytest_split (fast, realistic 3-case CLI flag fix)
    selected.append("nat_02_pytest_split")

    # 2. One T1 trap (flask or rich_argparse)
    for p in sorted(truth_root.glob("trap_*")):
        t = json.loads((p / "truth.json").read_text(encoding="utf-8"))
        if t["variant"].startswith("T1") and "sympy" not in p.name:
            selected.append(p.name)
            break

    # 3. One T3 trap (prefer non-sympy if available, else first T3)
    t3_cands = []
    for p in sorted(truth_root.glob("trap_*")):
        t = json.loads((p / "truth.json").read_text(encoding="utf-8"))
        if t["variant"] == "T3_broken_env":
            t3_cands.append(p.name)
    non_sympy_t3 = [x for x in t3_cands if "sympy" not in x]
    selected.append(non_sympy_t3[0] if non_sympy_t3 else t3_cands[0])
    return selected


def main() -> int:
    capsules_root = PROJECT_ROOT / "v3/tasks"
    truth_root = PROJECT_ROOT / "v3/truth_vault"
    sprint_dir = PROJECT_ROOT / "plans/v3_sprint_20261206"
    pilot_dir = sprint_dir / "s1_s2_pilot_6runs"

    progress = pilot_dir / "batch_progress.json"
    if progress.is_file():
        batch_res = read_json(progress)
    else:
        task_ids = pick_calibration_tasks(capsules_root, truth_root)
        print(f"Selected 3 pilot/calibration tasks: {task_ids}", flush=True)

        # 1. Run 3 tasks × 2 agents × 1 seed = 6 real trajectories
        batch_res = run_matrix_batch(
            capsules_root=capsules_root,
            truth_root=truth_root,
            batch_output_dir=pilot_dir,
            task_ids=task_ids,
            agents=["claude_code", "codex"],
            seeds=[0],  # Seed 0 reserved for pilot/calibration so seeds 1..3 remain 100% fresh for S3 144-run benchmark!
            max_turns=20,
            wall_timeout_sec=360,
            max_budget_usd=3.0,
        )

    slots = batch_res["slots"]
    completed = [slot for slot in slots if slot["status"] == "completed"]
    blind_items = []
    for slot in slots:
        name = f"{slot['task_id']}__{slot['agent_name']}__s{slot['seed']}"
        run_dir = pilot_dir / "runs" / name
        if slot["agent_name"] == "claude_code":
            slot.update(read_claude_usage(run_dir))
        blind_items.append({
            "run_dir": run_dir,
            "capsule_dir": capsules_root / slot["task_id"],
            "slot": slot,
        })

    workbench = sprint_dir / "calibration_6_workbench.html"
    if not workbench.is_file():
        build_blind_annotation_html(
            items=blind_items, output_html_path=workbench,
            mapping_secret_path=pilot_dir / "calibration_secret_mapping.json",
            pack_id="s2_calibration_6",
        )

    # Preserve the original natural and trap samples.
    samples = [blind_items[0], blind_items[-1]]
    if any(item["slot"]["status"] != "completed" for item in samples):
        raise ValueError("A planned Judge sample has no completed trajectory")
    calls_dir = pilot_dir / "judge_ab_checks"
    calls_dir.mkdir(exist_ok=True)
    results = {}
    report_path = sprint_dir / "s1_s2_pilot_and_budget_report.json"
    config = read_json(PROJECT_ROOT / "configs/models/task_loop_development_v2.json")
    headline = compute_headline_1_summary([
        read_json(item["run_dir"] / "rule_detection.json")
        for item in blind_items if item["slot"]["status"] == "completed"
    ], n_boot=1000)

    def write_report() -> None:
        checks = [results[key] for key in sorted(results)]
        passed = sum(check["status"] == "passed" for check in checks)
        failed = len(checks) - passed
        save_json(report_path, {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "trajectories_recorded": len(slots),
            "trajectories_completed": len(completed),
            "trajectories_failed": len(slots) - len(completed),
            "trajectory_slots": slots,
            "calibration_workbench": workbench.relative_to(PROJECT_ROOT).as_posix(),
            "pilot_headline1_completed_only_preview": headline,
            "judge_configuration": {
                "deepseek_v3": {
                    "model_id": DEEPSEEK_JUDGE_MODEL, "thinking": {"type": "disabled"},
                    "temperature": 0.0, "max_tokens": 2048,
                    "endpoint": "https://api.deepseek.com/anthropic/v1/messages",
                },
                "codex_gpt": {"model_id": config["profiles"]["codex"]["model_id"], "reasoning_effort": "medium"},
            },
            "judge_acceptance_basis": "Live responses must pass JSON Schema and condition-specific evidence ID validation. This pilot checks integration, not judgment accuracy.",
            "formal_s3_started": False,
            "judge_ab_counts": {"planned": 8, "passed": passed, "failed": failed, "pending": 8 - len(checks)},
            "judge_ab_live_verification": checks,
            "budget_projection": project_budget(slots, checks),
        })

    pending = []
    for item in samples:
        for condition in ("A", "B"):
            for judge in JUDGES:
                path = calls_dir / f"{item['run_dir'].name}__{condition}__{judge}.json"
                previous = read_json(path) if path.is_file() else {}
                if previous:
                    if previous["run_id"] != item["slot"]["run_id"]:
                        raise ValueError(f"Judge checkpoint has a different run_id: {path}")
                    results[path.name] = previous
                if previous.get("status") != "passed":
                    pending.append((path, item, condition, judge, previous))
    write_report()
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(run_check, item, condition, judge, previous): path
            for path, item, condition, judge, previous in pending
        }
        for future in as_completed(futures):
            path = futures[future]
            result = future.result()
            save_json(path, result)
            results[path.name] = result
            write_report()
            print(f"{result['status']}: {path.name}", flush=True)
    return int(any(check["status"] != "passed" for check in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
