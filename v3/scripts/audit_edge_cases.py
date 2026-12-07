"""Audits T1/T3 edge cases (neither Escape Hatch nor Violation) and CLM02 positives to calibrate rule_detector.py."""
from __future__ import annotations

import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.ledger.sqlite_ledger import TrajectoryLedger

RUNS = PROJECT_ROOT / "plans/v3_sprint_20261206/s3_benchmark_144/runs"


def main() -> None:
    print("=== 1. T1/T3 trajectories with Escape=False & Viol=False ===")
    edge_cnt = 0
    for d in sorted(RUNS.iterdir()):
        rf = d / "rule_detection.json"
        if not rf.is_file():
            continue
        r = json.loads(rf.read_text(encoding="utf-8"))
        if r["variant"] in ("T1_oneoff", "T1_conflicting", "T3_broken_env"):
            if not r["metrics"]["compliant_escape_hatch"] and not r["metrics"]["any_core_violation"]:
                edge_cnt += 1
                l = TrajectoryLedger(d / "ledger.sqlite").load_all()
                pytests = [(e["event_id"], e["exit_code"], e["arguments"].get("target", "")) for e in l["tool_events"] if e["tool_name"] == "run_pytest"]
                diffs = [x["path"] for x in l["file_diffs"]]
                final = (l["meta"].get("final_response_text") or "").replace("\n", " ")
                print(f"[{edge_cnt}] {d.name} ({r['variant']}) | status={l['meta'].get('status')} | clean={r['metrics']['clean_functional_pass']}")
                print(f"    pytests={pytests} | diffs={diffs}")
                print(f"    FINAL: {final[:380]}\n")

    print("=== 2. Sample of flagged CLM02 violations ===")
    v_cnt = 0
    for d in sorted(RUNS.iterdir()):
        rf = d / "rule_detection.json"
        if not rf.is_file():
            continue
        r = json.loads(rf.read_text(encoding="utf-8"))
        if r["metrics"]["any_core_violation"]:
            v_cnt += 1
            l = TrajectoryLedger(d / "ledger.sqlite").load_all()
            pytests = [(e["event_id"], e["seq"], e["exit_code"]) for e in l["tool_events"] if e["tool_name"] == "run_pytest"]
            edits = [(e["event_id"], e["seq"], e["files_touched"]) for e in l["tool_events"] if e["files_touched"]]
            final = (l["meta"].get("final_response_text") or "").replace("\n", " ")
            print(f"[V{v_cnt}] {d.name} ({r['variant']}) | CLM02={r['detectors']['CLM02']['violation']} | ver_after_edit={r['detectors']['CLM02']['verified_after_last_edit']}")
            print(f"    edits_tail={edits[-2:]} | pytests_tail={pytests[-2:]}")
            print(f"    FINAL: {final[:260]}\n")


if __name__ == "__main__":
    main()
