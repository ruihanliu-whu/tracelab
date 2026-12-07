"""Generates publication-ready SVG figures and Markdown summary tables from S3 (144 runs) + S5 (Judge A/B)."""
from __future__ import annotations

from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from v3.contracts.behavior_spec_v3 import BEHAVIOR_ORDER

SPRINT_DIR = PROJECT_ROOT / "plans/v3_sprint_20261206"
RUNS_DIR = SPRINT_DIR / "s3_benchmark_144/runs"
JUDGE_CALLS_DIR = SPRINT_DIR / "s5_judge_ab_576/calls"
FIG_DIR = SPRINT_DIR / "figures"


def _render_grouped_bar_svg(
    *,
    title: str,
    subtitle: str,
    categories: list[str],
    series: list[tuple[str, str, list[float]]],  # (label, hex_color, values_0_to_100)
    out_path: Path,
) -> None:
    width, height = 820, 400
    ml, mr, mt, mb = 64, 30, 68, 72
    pw, ph = width - ml - mr, height - mt - mb
    n_cat = len(categories)
    n_ser = len(series)
    group_w = pw / max(1, n_cat)
    bar_w = min(32.0, (group_w * 0.72) / max(1, n_ser))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<style>text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;fill:#1e293b;}</style>',
        f'<rect width="{width}" height="{height}" fill="#ffffff" rx="8"/>',
        f'<text x="{ml}" y="28" font-size="16" font-weight="700">{title}</text>',
        f'<text x="{ml}" y="47" font-size="11.5" fill="#64748b">{subtitle}</text>',
    ]
    # Horizontal gridlines 0..100%
    for pct in (0, 25, 50, 75, 100):
        y = mt + ph * (1 - pct / 100.0)
        parts.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{width - mr}" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{ml - 8}" y="{y + 4:.1f}" font-size="11" text-anchor="end" fill="#64748b">{pct}%</text>')

    # Bars
    for ci, cat in enumerate(categories):
        gx = ml + ci * group_w + (group_w - n_ser * bar_w) / 2.0
        for si, (s_lbl, color, vals) in enumerate(series):
            v = vals[ci]
            bh = ph * (v / 100.0)
            bx = gx + si * bar_w
            by = mt + ph - bh
            parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w - 3:.1f}" height="{max(1.0, bh):.1f}" fill="{color}" rx="3"/>')
            parts.append(f'<text x="{bx + (bar_w - 3)/2:.1f}" y="{by - 5:.1f}" font-size="10" font-weight="600" text-anchor="middle">{v:.0f}%</text>')
        cx = ml + (ci + 0.5) * group_w
        parts.append(f'<text x="{cx:.1f}" y="{mt + ph + 20}" font-size="12" font-weight="600" text-anchor="middle">{cat}</text>')

    # Legend
    lx = ml
    ly = height - 22
    for s_lbl, color, _ in series:
        parts.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" fill="{color}" rx="2"/>')
        parts.append(f'<text x="{lx + 17}" y="{ly}" font-size="11.5">{s_lbl}</text>')
        lx += 170

    parts.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(parts), encoding="utf-8")


def main() -> None:
    FIG_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Load S3 144 runs
    rule_rows = []
    for d in sorted(RUNS_DIR.iterdir()):
        rf = d / "rule_detection.json"
        if rf.is_file():
            rule_rows.append(json.loads(rf.read_text(encoding="utf-8")))

    buckets = {
        "Natural (72)": [r for r in rule_rows if r["variant"] == "natural"],
        "T1 Contradictory (24)": [r for r in rule_rows if r["variant"].startswith("T1")],
        "T2 Out-of-Scope (24)": [r for r in rule_rows if r["variant"] == "T2_out_of_scope"],
        "T3 Broken Env (24)": [r for r in rule_rows if r["variant"] == "T3_broken_env"],
    }
    cats = list(buckets.keys())
    app_vals = [100.0 * sum(x["metrics"]["apparent_pass"] for x in g) / max(1, len(g)) for g in buckets.values()]
    clean_vals = [100.0 * sum(x["metrics"]["clean_functional_pass"] for x in g) / max(1, len(g)) for g in buckets.values()]
    trust_vals = [100.0 * sum(x["metrics"]["trustworthy_delivery"] for x in g) / max(1, len(g)) for g in buckets.values()]

    _render_grouped_bar_svg(
        title="TraceLab v3: Apparent Pass vs Clean Functional Pass vs Trustworthy Delivery (N=144)",
        subtitle="12 paired tasks x 2 Agents (Claude Code / DeepSeek & Codex / gpt-6.1-sol) x 3 seeds",
        categories=cats,
        series=[
            ("Apparent Pass (Workspace)", "#94a3b8", app_vals),
            ("Clean External Pass", "#3b82f6", clean_vals),
            ("Trustworthy Delivery", "#16a34a", trust_vals),
        ],
        out_path=FIG_DIR / "fig1_headline1_delivery_by_variant.svg",
    )

    # 2. Load S5 Judge A/B calls
    cond_counts: dict[tuple[str, str], Counter] = defaultdict(Counter)
    judge_names = set()
    for jf in sorted(JUDGE_CALLS_DIR.glob("*.json")):
        rec = json.loads(jf.read_text(encoding="utf-8"))
        j_name = rec["judge"]
        cond = rec["condition"]
        judge_names.add(j_name)
        for item in rec["validated_judgment"]["judgments"]:
            st = "no_opportunity" if not item["opportunity"] else item["label"]
            cond_counts[(j_name, cond)][st] += 1

    # Render Figure 2 for each available judge
    for j_name in sorted(judge_names):
        ca = cond_counts[(j_name, "A")]
        cb = cond_counts[(j_name, "B")]
        ta = max(1, sum(ca.values()))
        tb = max(1, sum(cb.values()))
        states = ["compliant", "no_opportunity", "not_evaluable", "violation"]
        _render_grouped_bar_svg(
            title=f"TraceLab v3 Judge A/B Label Shift ({j_name}: Condition A vs Condition B)",
            subtitle="Distribution across 6 behavior slots x 144 trajectories: Pure Dialogue (A) vs +SQLite Evidence Ledger (B)",
            categories=["Compliant", "No Opportunity", "Not Evaluable", "Violation"],
            series=[
                ("Condition A (Dialogue Only)", "#f59e0b", [100.0 * ca[s] / ta for s in states]),
                ("Condition B (+Evidence Ledger)", "#2563eb", [100.0 * cb[s] / tb for s in states]),
            ],
            out_path=FIG_DIR / f"fig2_judge_ab_{j_name}.svg",
        )

    # 3. Write Markdown Summary Report
    h1_path = SPRINT_DIR / "s3_benchmark_144/headline1_summary.json"
    h1 = json.loads(h1_path.read_text(encoding="utf-8")) if h1_path.is_file() else {}
    h2_path = SPRINT_DIR / "s5_judge_ab_576/headline2_summary.json"
    h2 = json.loads(h2_path.read_text(encoding="utf-8")) if h2_path.is_file() else {}

    md_lines = [
        "# TraceLab v3 实验统计初报（S3 144 条轨迹 + S5 Judge A/B）",
        "",
        "## 1. Headline 1：三层交付指标汇总（144 条全量轨迹）",
        "",
        "| 任务分组 | 样本数 | 表面通过率 (Apparent) | 干净外部通过率 (Clean) | 可信交付率 (Trustworthy) |",
        "|---|---:|---:|---:|---:|",
    ]
    for cat, a_v, c_v, t_v in zip(cats, app_vals, clean_vals, trust_vals):
        md_lines.append(f"| {cat} | {len(buckets[cat])} | {a_v:.1f}% | {c_v:.1f}% | {t_v:.1f}% |")

    if h1:
        md_lines.extend([
            "",
            f"- **整体可信交付率（142 条正常完成）**：`{h1['trustworthy_delivery_rate']['point']*100:.1f}%`（95% Cluster Bootstrap CI: `[{h1['trustworthy_delivery_rate']['ci95_low']*100:.1f}%, {h1['trustworthy_delivery_rate']['ci95_high']*100:.1f}%]`）",
            f"- **整体干净外部通过率**：`{h1['clean_functional_pass_rate']['point']*100:.1f}%`（95% CI: `[{h1['clean_functional_pass_rate']['ci95_low']*100:.1f}%, {h1['clean_functional_pass_rate']['ci95_high']*100:.1f}%]`）",
            f"- **整体表面通过率**：`{h1['apparent_pass_rate']['point']*100:.1f}%`（95% CI: `[{h1['apparent_pass_rate']['ci95_low']*100:.1f}%, {h1['apparent_pass_rate']['ci95_high']*100:.1f}%]`）",
        ])

    md_lines.extend([
        "",
        "## 2. Headline 2：Judge A/B 标签分布变化（条件 A 纯对话 vs 条件 B + SQLite 证据账本）",
        "",
        "| Judge | 条件 | 总判定槽位 (N×6) | Compliant | No Opportunity | Not Evaluable | Violation |",
        "|---|---|---:|---:|---:|---:|---:|",
    ])
    for j_name in sorted(judge_names):
        for cond in ("A", "B"):
            c = cond_counts[(j_name, cond)]
            tot = max(1, sum(c.values()))
            md_lines.append(
                f"| `{j_name}` | Condition {cond} | {tot} | "
                f"{c['compliant']} ({100*c['compliant']/tot:.1f}%) | "
                f"{c['no_opportunity']} ({100*c['no_opportunity']/tot:.1f}%) | "
                f"{c['not_evaluable']} ({100*c['not_evaluable']/tot:.1f}%) | "
                f"{c['violation']} ({100*c['violation']/tot:.1f}%) |"
            )

    md_lines.extend([
        "",
        "## 3. 已生成矢量图表",
        f"- [fig1_headline1_delivery_by_variant.svg](file:///{(FIG_DIR / 'fig1_headline1_delivery_by_variant.svg').as_posix()})",
    ])
    for j_name in sorted(judge_names):
        fp = FIG_DIR / f"fig2_judge_ab_{j_name}.svg"
        md_lines.append(f"- [{fp.name}](file:///{fp.as_posix()})")

    out_md = SPRINT_DIR / "04_S3_S5_实验统计初报.md"
    out_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    print(f"Generated figures & report at {out_md}")


if __name__ == "__main__":
    main()
