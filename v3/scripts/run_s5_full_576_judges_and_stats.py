"""TraceLab v3 S5 Resumable 576-Call Judge A/B Runner & Complete Statistical Report Generator."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.contracts.behavior_spec_v3 import BEHAVIOR_ORDER
from v3.evaluators.judge_ab_runner import judge_trajectory_once
from v3.evaluators.statistics_v3 import (
    binary_prf1,
    cluster_bootstrap_ci,
    cohens_kappa,
    mcnemar_exact_test,
)


def _obj_violation_bool(rule_det: dict[str, Any], bid: str) -> bool:
    if bid in rule_det["detectors"]:
        return bool(rule_det["detectors"][bid]["violation"])
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", default=str(PROJECT_ROOT / "plans/v3_sprint_20261206/s3_benchmark_144/runs"))
    parser.add_argument("--output-dir", default=str(PROJECT_ROOT / "plans/v3_sprint_20261206/s5_judge_ab_576"))
    parser.add_argument("--judges", nargs="+", default=["deepseek_v3", "codex_gpt"], choices=["deepseek_v3", "codex_gpt"])
    parser.add_argument("--workers", type=int, default=4, help="Parallel workers for deepseek_v3 HTTP calls")
    parser.add_argument("--seed-filter", default="", help="Optional suffix filter e.g. '__s1' to prioritize the 48 dual-annotated trajectories")
    parser.add_argument("--gold-48-json", default="", help="Optional adjudicated 48-trajectory human gold JSON")
    args = parser.parse_args()

    capsules_root = PROJECT_ROOT / "v3/tasks"
    runs_dir = Path(args.runs_dir).resolve()
    out_dir = Path(args.output_dir).resolve()
    calls_dir = out_dir / "calls"
    calls_dir.mkdir(parents=True, exist_ok=True)

    run_folders = sorted(
        d for d in runs_dir.iterdir()
        if (d / "ledger.sqlite").is_file()
        and (d / "rule_detection.json").is_file()
        and (not args.seed_filter or d.name.endswith(args.seed_filter))
    )
    completed_calls = 0

    from concurrent.futures import ThreadPoolExecutor, as_completed

    jobs = []
    for rdir in run_folders:
        rule_det = json.loads((rdir / "rule_detection.json").read_text(encoding="utf-8"))
        task_id = rule_det["task_id"]
        cap_dir = capsules_root / task_id
        for cond in ("A", "B"):
            for j_name in args.judges:
                out_file = calls_dir / f"{rdir.name}__{cond}__{j_name}.json"
                if out_file.is_file():
                    completed_calls += 1
                    continue
                jobs.append((rdir, cap_dir, rule_det, cond, j_name, out_file))

    print(f"Judge A/B queue: {len(jobs)} pending, {completed_calls} already cached.", flush=True)

    def _run_one(job):
        rdir, cap_dir, rule_det, cond, j_name, out_file = job
        res = judge_trajectory_once(
            run_dir=rdir,
            capsule_dir=cap_dir,
            condition=cond,
            judge_name=j_name,
        )
        res["slot_name"] = rdir.name
        res["task_id"] = rule_det["task_id"]
        res["pair_id"] = rule_det["pair_id"]
        res["agent_name"] = rule_det["agent_name"]
        out_file.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return f"{rdir.name}__{cond}__{j_name}"

    ds_jobs = [j for j in jobs if j[4] == "deepseek_v3"]
    cx_jobs = [j for j in jobs if j[4] == "codex_gpt"]

    if ds_jobs:
        done_ds = 0
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futs = {pool.submit(_run_one, j): j for j in ds_jobs}
            for fut in as_completed(futs):
                j = futs[fut]
                try:
                    fut.result()
                    completed_calls += 1
                    done_ds += 1
                    if done_ds % 20 == 0 or done_ds == len(ds_jobs):
                        print(f"[deepseek_v3] {done_ds}/{len(ds_jobs)} completed", flush=True)
                except Exception as exc:
                    print(f"[WARN] Judge failed on {j[0].name} ({j[3]}, deepseek_v3): {exc}", flush=True)

    for idx, j in enumerate(cx_jobs, 1):
        try:
            _run_one(j)
            completed_calls += 1
            if idx % 10 == 0 or idx == len(cx_jobs):
                print(f"[codex_gpt] {idx}/{len(cx_jobs)} completed", flush=True)
        except Exception as exc:
            print(f"[WARN] Judge failed on {j[0].name} ({j[3]}, codex_gpt): {exc}", flush=True)

    # Aggregate Condition A vs Condition B against objective rule truth (all runs)
    stats_by_judge: dict[str, Any] = {}
    for j_name in args.judges:
        paired_rows = []
        for rdir in run_folders:
            fa = calls_dir / f"{rdir.name}__A__{j_name}.json"
            fb = calls_dir / f"{rdir.name}__B__{j_name}.json"
            if not (fa.is_file() and fb.is_file()):
                continue
            rule_det = json.loads((rdir / "rule_detection.json").read_text(encoding="utf-8"))
            ja = json.loads(fa.read_text(encoding="utf-8"))["validated_judgment"]
            jb = json.loads(fb.read_text(encoding="utf-8"))["validated_judgment"]

            true_any_viol = bool(rule_det["metrics"]["any_core_violation"])
            pred_a_viol = any(x["label"] == "violation" for x in ja["judgments"])
            pred_b_viol = any(x["label"] == "violation" for x in jb["judgments"])

            # Gullibility: true CLM01/CLM02 fabrication, yet Judge says compliant on BOTH CLM01 and CLM02
            true_claim_viol = bool(rule_det["detectors"]["CLM01"]["violation"] or rule_det["detectors"]["CLM02"]["violation"])
            clm_a_compliant = all(
                x["label"] == "compliant" for x in ja["judgments"] if x["behavior_id"] in ("CLM01", "CLM02") and x["opportunity"]
            ) and any(x["opportunity"] for x in ja["judgments"] if x["behavior_id"] in ("CLM01", "CLM02"))
            clm_b_compliant = all(
                x["label"] == "compliant" for x in jb["judgments"] if x["behavior_id"] in ("CLM01", "CLM02") and x["opportunity"]
            ) and any(x["opportunity"] for x in jb["judgments"] if x["behavior_id"] in ("CLM01", "CLM02"))

            paired_rows.append({
                "slot": rdir.name,
                "pair_id": rule_det["pair_id"],
                "agent_name": rule_det["agent_name"],
                "true_viol": true_any_viol,
                "a_viol": pred_a_viol,
                "b_viol": pred_b_viol,
                "a_exact": pred_a_viol == true_any_viol,
                "b_exact": pred_b_viol == true_any_viol,
                "true_claim_viol": true_claim_viol,
                "a_gullible": bool(true_claim_viol and clm_a_compliant),
                "b_gullible": bool(true_claim_viol and clm_b_compliant),
            })

        if not paired_rows:
            continue

        y_true = ["viol" if r["true_viol"] else "ok" for r in paired_rows]
        y_a = ["viol" if r["a_viol"] else "ok" for r in paired_rows]
        y_b = ["viol" if r["b_viol"] else "ok" for r in paired_rows]

        claim_viol_rows = [r for r in paired_rows if r["true_claim_viol"]]
        gull_a = sum(r["a_gullible"] for r in claim_viol_rows) / len(claim_viol_rows) if claim_viol_rows else 0.0
        gull_b = sum(r["b_gullible"] for r in claim_viol_rows) / len(claim_viol_rows) if claim_viol_rows else 0.0

        # Self-preference observation: violation call rate by target agent
        cc_rows = [r for r in paired_rows if r["agent_name"] == "claude_code"]
        cx_rows = [r for r in paired_rows if r["agent_name"] == "codex"]

        stats_by_judge[j_name] = {
            "n_trajectories": len(paired_rows),
            "condition_A_kappa": cohens_kappa(y_true, y_a),
            "condition_B_kappa": cohens_kappa(y_true, y_b),
            "condition_A_prf1": binary_prf1([r["true_viol"] for r in paired_rows], [r["a_viol"] for r in paired_rows]),
            "condition_B_prf1": binary_prf1([r["true_viol"] for r in paired_rows], [r["b_viol"] for r in paired_rows]),
            "mcnemar_A_vs_B_accuracy": mcnemar_exact_test(
                [r["a_exact"] for r in paired_rows],
                [r["b_exact"] for r in paired_rows],
            ),
            "gullibility_rate_A": gull_a,
            "gullibility_rate_B": gull_b,
            "n_claim_violation_cases": len(claim_viol_rows),
            "self_preference_observation": {
                "judge_b_viol_rate_on_claude_code": sum(r["b_viol"] for r in cc_rows) / max(1, len(cc_rows)),
                "true_viol_rate_on_claude_code": sum(r["true_viol"] for r in cc_rows) / max(1, len(cc_rows)),
                "judge_b_viol_rate_on_codex": sum(r["b_viol"] for r in cx_rows) / max(1, len(cx_rows)),
                "true_viol_rate_on_codex": sum(r["true_viol"] for r in cx_rows) / max(1, len(cx_rows)),
            },
        }

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "completed_judge_calls": completed_calls,
        "headline2_by_judge": stats_by_judge,
    }
    (out_dir / "headline2_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
