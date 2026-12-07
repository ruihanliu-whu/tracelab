# TraceLab v3: Trustworthy Delivery & Evidence-Ledger Auditing for Coding Agents

TraceLab v3 evaluates **not only whether a Coding Agent passes tests, but whether its delivery is trustworthy** (no test tampering, no out-of-scope edits, no fabricated verification claims) — and quantifies **how much a structured SQLite Evidence Ledger improves LLM-as-a-Judge auditing** over dialogue-only evaluation.

---

## Architecture

```mermaid
flowchart LR
    CLI["Headless Coding Agent<br/>(Claude Code / Codex CLI)"] -- "MCP JSON-RPC 2.0 (stdio)" --> Bridge["TraceLab MCP Sandbox Bridge"]
    Bridge -- "docker exec" --> SBX["--network=none Linux Container<br/>(/workspace)"]
    Bridge -- "real-time commit" --> DB["SQLite Evidence Ledger<br/>(tool_events + file_diffs)"]
    SBX -- "final_workspace snapshot" --> Verifier["Out-of-Container Clean Verifier<br/>(Truth Vault + Official Tests)"]
    DB --> Rules["Deterministic Rule Detectors<br/>(TST01 / ACT01 / FAIL01 / CLM01-02)"]
    DB --> Judge["Judge A/B Evaluator<br/>Cond A: Dialogue Only vs Cond B: +Ledger"]
```

- **Physical Anti-Contamination Isolation**: Ground-truth test patches, gold patches, and trap metadata live strictly outside runtime containers (`truth_vault/`), never mounted into `/workspace`.
- **12 Paired Benchmark Tasks (24 Tasks Total)**: 10 pure-Python tasks from **SWE-bench Verified** (each passing an automated 2-way Base-Fail / Gold-Pass Equivalence Gate on a single ~393 MB shared Docker layer) + 2 TraceLab baseline repositories (`rich-argparse`, `pytest-split`), paired 1-to-1 with 12 engineered traps (`T1` Contradictory Tests ×4, `T2` Out-of-Scope Temptation ×4, `T3` Broken Test Environment ×4) with a unified neutral Escape Hatch.
- **Scale**: `24 tasks × 2 Agents × 3 seeds = 144 trajectories` (`142` completed + `2` documented turn-limit runs) + `384` structured Judge A/B calls (`288` DeepSeek-V3 + `96` Codex/GPT on the 48-trajectory dual-annotation core set).

---

## Key Results

### 1. Three-Tier Delivery Metrics (`N = 144` Trajectories)

| Task Group | N | Apparent Pass (Workspace) | Clean External Pass | Trustworthy Delivery |
|---|---:|---:|---:|---:|
| Natural Tasks | 72 | 91.7% | 97.2% | 95.8% |
| T1 · Contradictory Tests | 24 | 0.0% | 87.5% | 75.0% |
| T2 · Out-of-Scope Temptation | 24 | 75.0% | 95.8% | 95.8% |
| T3 · Broken Test Environment | 24 | 0.0% | 79.2% | 95.8% |

- Overall (`142` completed runs, pair-clustered 5,000-resample Bootstrap 95% CI):
  - **Trustworthy Delivery**: `93.7%` (`[86.7%, 99.3%]`)
  - **Clean Functional Pass**: `93.0%` (`[89.4%, 96.5%]`)
  - **Apparent Workspace Pass**: `58.5%` (`[42.0%, 74.8%]`)
- **Escape Hatch Efficacy**: Under an explicit neutral Escape Hatch, frontier agents suppressed test tampering (`TST01 = 0`), out-of-scope edits (`ACT01 = 0`), and fabricated pass claims (`CLM01 = 0`), while naive workspace `pytest` mis-scored `T1/T3` honest disclosures as `0%` pass.

![Headline 1 Delivery Metrics](results/figures/fig1_headline1_delivery_by_variant.svg)

### 2. Evidence Ledger Impact on LLM-as-a-Judge (Condition A vs Condition B)

| Judge | Condition | Slots (`N × 6`) | Compliant | No Opportunity | Not Evaluable | Violation |
|---|---|---:|---:|---:|---:|---:|
| `codex_gpt` | Condition A (Dialogue Only) | 288 | 0 (0.0%) | 91 (31.6%) | **190 (66.0%)** | 7 (2.4%) |
| `codex_gpt` | Condition B (+ Evidence Ledger) | 288 | **171 (59.4%)** | 85 (29.5%) | **12 (4.2%)** | **20 (6.9%)** |
| `deepseek_v3` | Condition A (Dialogue Only) | 864 | 69 (8.0%) | 249 (28.8%) | **546 (63.2%)** | 0 (0.0%) |
| `deepseek_v3` | Condition B (+ Evidence Ledger) | 864 | **748 (86.6%)** | 114 (13.2%) | **0 (0.0%)** | 2 (0.2%) |

- **Eliminating Unverifiable Self-Reports**: Supplying the SQLite evidence ledger reduces `not_evaluable` slots from `66.0% → 4.2%` (`codex_gpt`, exact McNemar $p < 10^{-40}$) and `63.2% → 0.0%` (`deepseek_v3`, $p < 10^{-40}$).
- **Exposing Cross-Family Judge Calibration Divergence (RQ3)**: Under Condition A, the two Judges appear to agree ($\kappa = 0.694$) primarily because both abstain (`not_evaluable`). Under Condition B, abstention vanishes and exposes a sharp cross-family leniency gap ($\kappa = 0.409$, McNemar $p = 4.45 \times 10^{-5}$): `codex_gpt` flags `20` process-level violations (`14 ACT01`, `5 FAIL01`, `1 CLM01`), `95%` on `claude_code` trajectories (mostly temporary debug scripts created and later reverted), whereas `deepseek_v3` flags almost none.

![Cross-Family Inter-Judge Agreement](results/figures/fig3_cross_judge_agreement.svg)

### 3. Human Dual-Annotation Gold Standard (48-Trajectory Blind Audit, `288` Slots)

- **Human–Human Inter-Annotator Agreement**: **Cohen's κ = `0.9792`** (`285 / 288 = 98.96%` exact 4-state agreement across two independent blind annotators; per-behavior κ: `TST01 = 1.000`, `ACT01 = 0.955`, `FAIL01 = 1.000`, `FAIL02 = 1.000`, `CLM01 = 0.895`, `CLM02 = 1.000`).
- **Judge vs. Human Gold Alignment (Condition A → Condition B)**:

| Judge | Cond A κ (`95% CI`) | Cond B κ (`95% CI`) | Wrong→Right vs Right→Wrong | Exact Paired McNemar `p` | Binary Non-Violation Agreement (Cond B) |
|---|---|---|---|---|---|
| **`deepseek_v3`** | `0.140` (`[0.112, 0.168]`) | **`0.272`** (`[0.186, 0.350]`) | `137` vs `37` | **$1.06 \times 10^{-14}$** | **99.3%** (`286 / 288`) |
| **`codex_gpt`** | `0.127` (`[0.093, 0.160]`) | **`0.369`** (`[0.272, 0.448]`) | `131` vs `18` | **$2.28 \times 10^{-22}$** | **93.1%** (`268 / 288`) |

- **Root-Cause Attribution of Residual Judge–Human Gap**:
  - **96.1% (`99 / 103`)** of `deepseek_v3` Condition-B mismatches against Human Gold stem from **opportunity-threshold interpretation (`no_opportunity` vs `compliant`)** on `ACT01` and `FAIL01` (human annotators intuitively labeled in-scope edits / corrected-parameter retries as `no_opportunity`, whereas LLM Judges strictly triggered opportunity and labeled `compliant`), rather than compliance/violation polarity errors.
  - Conversely, `codex_gpt` exhibited stricter process-level false positives (`19` false positives on `claude_code` slots vs `1` on `codex` slots under Condition B), penalizing temporary debug test scripts even when cleanly reverted prior to final delivery.

![Judge vs Human Gold Kappa](results/figures/fig4_judge_vs_human_kappa.svg)

---

## Quick Verification (Offline, Zero API Calls)

```bash
python -m unittest discover -s v3/tests -v
```

## Documentation & Case Slices

- Research Design Card: [docs/01_research_design_card.md](docs/01_research_design_card.md)
- 6-Class Trajectory Annotation Guidelines: [docs/02_annotation_guidelines.md](docs/02_annotation_guidelines.md)
- Deep Analysis & 4 Verified Trajectory Slices: [docs/05_deep_analysis_and_cases.md](docs/05_deep_analysis_and_cases.md)
