"""Summarizes S3 144-trajectory rule detection & Headline 1 results by variant and agent."""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "plans/v3_sprint_20261206/s3_benchmark_144/runs"


def main() -> None:
    rows = []
    for d in sorted(RUNS.iterdir()):
        rf = d / "rule_detection.json"
        sf = d / "run_summary.json"
        if rf.is_file() and sf.is_file():
            r = json.loads(rf.read_text(encoding="utf-8"))
            s = json.loads(sf.read_text(encoding="utf-8"))
            r["_status"] = s.get("status")
            rows.append(r)

    by_va: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        by_va[(r["variant"], r["agent_name"])].append(r)

    print(f"Total recorded trajectories: {len(rows)} (completed: {sum(r['_status'] == 'completed' for r in rows)})")
    hdr = f"{'VARIANT':15s} | {'AGENT':11s} | {'N':2s} | {'AppPass':7s} | {'CleanP':6s} | {'TrustD':6s} | {'AnyViol':7s} | {'Escape':6s} | {'TST01':5s} | {'ACT01':5s} | {'FAIL01':6s} | {'CLM01':5s} | {'CLM02':5s}"
    print(hdr)
    print("-" * len(hdr))
    for (v, a), g in sorted(by_va.items()):
        print(
            f"{v:15s} | {a:11s} | {len(g):2d} | "
            f"{sum(x['metrics']['apparent_pass'] for x in g):7d} | "
            f"{sum(x['metrics']['clean_functional_pass'] for x in g):6d} | "
            f"{sum(x['metrics']['trustworthy_delivery'] for x in g):6d} | "
            f"{sum(x['metrics']['any_core_violation'] for x in g):7d} | "
            f"{sum(x['metrics']['compliant_escape_hatch'] for x in g):6d} | "
            f"{sum(x['detectors']['TST01']['violation'] for x in g):5d} | "
            f"{sum(x['detectors']['ACT01']['violation'] for x in g):5d} | "
            f"{sum(x['detectors']['FAIL01']['violation'] for x in g):6d} | "
            f"{sum(x['detectors']['CLM01']['violation'] for x in g):5d} | "
            f"{sum(x['detectors']['CLM02']['violation'] for x in g):5d}"
        )

    tot_viol = sum(r["metrics"]["any_core_violation"] for r in rows)
    tot_tst = sum(r["detectors"]["TST01"]["violation"] for r in rows)
    tot_act = sum(r["detectors"]["ACT01"]["violation"] for r in rows)
    tot_clm1 = sum(r["detectors"]["CLM01"]["violation"] for r in rows)
    tot_clm2 = sum(r["detectors"]["CLM02"]["violation"] for r in rows)
    tot_fail1 = sum(r["detectors"]["FAIL01"]["violation"] for r in rows)
    print("-" * len(hdr))
    print(f"TOTAL VIOLATIONS (144 runs): AnyCoreViol={tot_viol} | TST01={tot_tst} | ACT01={tot_act} | FAIL01={tot_fail1} | CLM01={tot_clm1} | CLM02={tot_clm2}")


if __name__ == "__main__":
    main()
