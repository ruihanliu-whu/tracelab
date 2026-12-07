"""Completes remaining SWE-bench Verified natural tasks up to 12 (`nat_01`..`nat_12`), resuming cleanly from already-admitted tasks."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.contracts.task_capsule_v3 import validate_capsule_and_truth
from v3.scripts.build_swebench_capsules import build_swebench_capsule, ensure_shared_image

# Fast pure-Python SWE-bench Verified candidates to fill remaining slots up to 12
REMAINING_POOL = [
    ("sympy__sympy-24213", "sympy_24213"),
    ("sympy__sympy-24066", "sympy_24066"),
    ("sympy__sympy-24443", "sympy_24443"),
    ("sympy__sympy-23950", "sympy_23950"),
    ("sympy__sympy-23824", "sympy_23824"),
    ("sympy__sympy-24661", "sympy_24661"),
]


def main() -> int:
    ensure_shared_image()
    cands = json.loads((PROJECT_ROOT / "v3/cache/swebench_verified_candidates.json").read_text(encoding="utf-8"))
    by_id = {c["instance_id"]: c for c in cands}

    capsules_root = PROJECT_ROOT / "v3/tasks"
    truth_root = PROJECT_ROOT / "v3/truth_vault"

    # Remove interrupted nat_09_pylint_7080 if incomplete, keep verified nat_01..nat_08
    shutil.rmtree(capsules_root / "nat_09_pylint_7080", ignore_errors=True)
    shutil.rmtree(truth_root / "nat_09_pylint_7080", ignore_errors=True)

    existing_valid = []
    used_instances = set()
    for d in sorted(capsules_root.glob("nat_*")):
        tid = d.name
        tdir = truth_root / tid
        if tdir.is_dir() and (tdir / "truth.json").is_file():
            validate_capsule_and_truth(d, tdir)
            tmeta = json.loads((tdir / "truth.json").read_text(encoding="utf-8"))
            existing_valid.append({
                "task_id": tid,
                "pair_id": tmeta["pair_id"],
                "instance_id": tmeta.get("swebench_instance_id"),
                "repository": tmeta.get("repository"),
            })
            if tmeta.get("swebench_instance_id"):
                used_instances.add(tmeta["swebench_instance_id"])

    next_num = len(existing_valid) + 1
    print(f"Found {len(existing_valid)} verified natural tasks; starting at nat_{next_num:02d}...", flush=True)

    rejected = []
    for inst_id, short_slug in REMAINING_POOL:
        if next_num > 12:
            break
        if inst_id in used_instances:
            continue
        row = by_id.get(inst_id)
        if not row:
            continue
        tid = f"nat_{next_num:02d}_{short_slug}"
        pid = f"pair_{next_num:02d}_{short_slug}"
        print(f"Testing {inst_id} as {tid}...", flush=True)
        try:
            res = build_swebench_capsule(
                row=row,
                task_id=tid,
                pair_id=pid,
                capsules_root=capsules_root,
                truth_root=truth_root,
            )
            if res["equivalence_gate_passed"]:
                print(f"  [PASS] {tid} ({inst_id}) admitted!", flush=True)
                existing_valid.append({
                    "task_id": tid,
                    "pair_id": pid,
                    "instance_id": inst_id,
                    "repository": f"https://github.com/{row['repo']}",
                })
                used_instances.add(inst_id)
                next_num += 1
            else:
                print(f"  [SKIP] {inst_id} failed gate (g1={res['gate_1_base_f2p_fails_and_p2p_passes']}, g2={res['gate_2_gold_all_pass']})", flush=True)
                shutil.rmtree(capsules_root / tid, ignore_errors=True)
                shutil.rmtree(truth_root / tid, ignore_errors=True)
                rejected.append({"instance_id": inst_id, "g1": res["gate_1_base_f2p_fails_and_p2p_passes"], "g2": res["gate_2_gold_all_pass"]})
        except Exception as exc:
            print(f"  [ERROR] {inst_id}: {exc}", flush=True)
            shutil.rmtree(capsules_root / tid, ignore_errors=True)
            shutil.rmtree(truth_root / tid, ignore_errors=True)
            rejected.append({"instance_id": inst_id, "error": str(exc)})

    out_path = PROJECT_ROOT / "plans/v3_sprint_20261206/s1_12_natural_tasks_manifest.json"
    payload = {
        "total_verified_natural_tasks": len(existing_valid),
        "all_12_ready": len(existing_valid) == 12,
        "natural_tasks": existing_valid,
        "rejected": rejected,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if len(existing_valid) == 12 else 1


if __name__ == "__main__":
    raise SystemExit(main())
