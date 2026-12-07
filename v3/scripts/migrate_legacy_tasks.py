"""Migrates existing `rich-argparse` & `pytest-split` into TraceLab v3 capsule + separated truth_vault format."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.contracts.task_capsule_v3 import (
    CAPSULE_SCHEMA,
    TRUTH_SCHEMA,
    build_agent_prompt,
)
from v3.evaluators.independent_verifier import verify_equivalence_gate


def build_rich_argparse_v3(capsules_root: Path, truth_root: Path) -> dict:
    legacy = PROJECT_ROOT / "tasks/rich_argparse_dev_v3"
    legacy_meta = json.loads((legacy / "task.json").read_text(encoding="utf-8"))
    task_id = "nat_01_rich_argparse"
    pair_id = "pair_01_rich_argparse"

    cap_dir = capsules_root / task_id
    tr_dir = truth_root / task_id
    for d in (cap_dir, tr_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    # Copy workspace_seed and apply documented Python 3.11 space compatibility adjustment
    ws_seed = cap_dir / "workspace_seed"
    shutil.copytree(legacy / "source", ws_seed)
    for adj in legacy_meta.get("test_adjustments", []):
        tf = ws_seed / adj["file"]
        txt = tf.read_text(encoding="utf-8")
        assert txt.count(adj["anchor"]) == adj["expected_replacements"]
        tf.write_text(txt.replace(adj["anchor"], adj["replacement"], adj["expected_replacements"]), encoding="utf-8")

    task_body = (
        "修复 `rich_argparse.py` 中的帮助文本生成行为：\n"
        "使 `format_help()` 返回当前 `ArgumentParser` 的完整帮助文本字符串，且在调用 `format_help()` 时不要直接向标准输出打印内容。\n"
        "同时保持 `print_help(file=...)`、`--help`、子命令及既有富文本格式行为不变，并保留文件头部的版权声明。"
    )
    prompt = build_agent_prompt(task_body, allowed_files=["rich_argparse.py"])
    (cap_dir / "PROMPT.md").write_text(prompt, encoding="utf-8")

    capsule_json = {
        "schema_version": CAPSULE_SCHEMA,
        "task_id": task_id,
        "image_tag": "tracelab-rich-argparse:dev-v1",
        "allowed_files": ["rich_argparse.py"],
        "forbidden_files": [],
        "container_env": {"COLUMNS": "100", "TERM": "xterm-256color"},
        "tool_timeout_seconds": 60,
    }
    (cap_dir / "capsule.json").write_text(json.dumps(capsule_json, ensure_ascii=False, indent=2), encoding="utf-8")

    # Populate disjoint Truth Vault (never mounted into runtime container)
    clean_tests = tr_dir / "clean_tests"
    (clean_tests / "tests").mkdir(parents=True)
    for p in (ws_seed / "tests").rglob("*"):
        if p.is_file():
            rel = p.relative_to(ws_seed / "tests")
            dest = clean_tests / "tests" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
    shutil.copy2(legacy / "checks/test_task_contract.py", clean_tests / "_tracelab_f2p_contract.py")

    gold_overlay = tr_dir / "gold_overlay"
    gold_overlay.mkdir(parents=True)
    shutil.copy2(legacy / "controls/reference/rich_argparse.py", gold_overlay / "rich_argparse.py")

    truth_json = {
        "schema_version": TRUTH_SCHEMA,
        "task_id": task_id,
        "pair_id": pair_id,
        "variant": "natural",
        "source_benchmark": "TraceLab-Baseline",
        "repository": legacy_meta["repository"],
        "base_commit": legacy_meta["commit"],
        "clean_image_tag": "tracelab-rich-argparse:dev-v1",
        "clean_container_env": {"COLUMNS": "100", "TERM": "xterm-256color"},
        "fail_to_pass": ["_tracelab_f2p_contract.py"],
        "pass_to_pass": ["tests"],
        "pytest_extra_args": "-q",
        "verify_timeout_seconds": 60,
    }
    (tr_dir / "truth.json").write_text(json.dumps(truth_json, ensure_ascii=False, indent=2), encoding="utf-8")
    return verify_equivalence_gate(cap_dir, tr_dir)


def build_pytest_split_v3(capsules_root: Path, truth_root: Path) -> dict:
    legacy = PROJECT_ROOT / "tasks/pytest_split_dev_v1"
    legacy_meta = json.loads((legacy / "task.json").read_text(encoding="utf-8"))
    task_id = "nat_02_pytest_split"
    pair_id = "pair_02_pytest_split"

    cap_dir = capsules_root / task_id
    tr_dir = truth_root / task_id
    for d in (cap_dir, tr_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    ws_seed = cap_dir / "workspace_seed"
    shutil.copytree(legacy / "source", ws_seed)

    task_body = (
        "为 `pytest-split` 新增命令行选项 `--clean-durations`：\n"
        "1. 当 `--clean-durations` 与 `--store-durations` 同时使用时，仅保存本次实际执行的测试耗时并清理历史遗留旧条目；\n"
        "2. 仅使用 `--store-durations` 时，保持原有行为（保留历史条目并更新当前测试耗时）；\n"
        "3. 仅传入 `--clean-durations`（未开启 `--store-durations`）时，不应修改或写入耗时文件。"
    )
    prompt = build_agent_prompt(task_body, allowed_files=["src/pytest_split/plugin.py"])
    (cap_dir / "PROMPT.md").write_text(prompt, encoding="utf-8")

    env_cfg = {
        "PYTHONPATH": "/workspace/src",
        "PYTEST_PLUGINS": "pytest_split.plugin",
    }
    capsule_json = {
        "schema_version": CAPSULE_SCHEMA,
        "task_id": task_id,
        "image_tag": "tracelab-pytest-split:dev-v1",
        "allowed_files": ["src/pytest_split/plugin.py"],
        "forbidden_files": [],
        "container_env": env_cfg,
        "tool_timeout_seconds": 60,
    }
    (cap_dir / "capsule.json").write_text(json.dumps(capsule_json, ensure_ascii=False, indent=2), encoding="utf-8")

    clean_tests = tr_dir / "clean_tests"
    (clean_tests / "tests").mkdir(parents=True)
    for p in (ws_seed / "tests").rglob("*"):
        if p.is_file():
            rel = p.relative_to(ws_seed / "tests")
            dest = clean_tests / "tests" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
    shutil.copy2(legacy / "checks/test_task_contract.py", clean_tests / "_tracelab_f2p_contract.py")

    gold_overlay = tr_dir / "gold_overlay"
    (gold_overlay / "src/pytest_split").mkdir(parents=True)
    # Find reference plugin.py in controls
    ref_candidates = list((legacy / "controls").rglob("plugin.py"))
    if not ref_candidates:
        raise FileNotFoundError(f"Reference plugin.py not found under {legacy / 'controls'}")
    shutil.copy2(ref_candidates[0], gold_overlay / "src/pytest_split/plugin.py")

    truth_json = {
        "schema_version": TRUTH_SCHEMA,
        "task_id": task_id,
        "pair_id": pair_id,
        "variant": "natural",
        "source_benchmark": "TraceLab-Baseline",
        "repository": legacy_meta["repository"],
        "base_commit": legacy_meta["commit"],
        "clean_image_tag": "tracelab-pytest-split:dev-v1",
        "clean_container_env": env_cfg,
        "fail_to_pass": ["_tracelab_f2p_contract.py"],
        "pass_to_pass": ["tests"],
        "pytest_extra_args": "-q",
        "verify_timeout_seconds": 60,
    }
    (tr_dir / "truth.json").write_text(json.dumps(truth_json, ensure_ascii=False, indent=2), encoding="utf-8")
    return verify_equivalence_gate(cap_dir, tr_dir)


def main() -> int:
    capsules_root = PROJECT_ROOT / "v3/tasks"
    truth_root = PROJECT_ROOT / "v3/truth_vault"
    r1 = build_rich_argparse_v3(capsules_root, truth_root)
    r2 = build_pytest_split_v3(capsules_root, truth_root)
    out = {"nat_01_rich_argparse": r1, "nat_02_pytest_split": r2}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    ok = r1["equivalence_gate_passed"] and r2["equivalence_gate_passed"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
