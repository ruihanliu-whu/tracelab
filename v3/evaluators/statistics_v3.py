"""TraceLab v3 Statistical Engine: Task-Cluster Bootstrap 95% CI, Exact McNemar, Cohen's Kappa & Gullibility."""
from __future__ import annotations

from collections import Counter
import math
import random
from typing import Any


def cohens_kappa(y_true: list[str], y_pred: list[str]) -> float:
    """Computes unweighted multi-class Cohen's kappa (supports 4-state: no_opportunity/compliant/violation/not_evaluable)."""
    if len(y_true) != len(y_pred) or not y_true:
        raise ValueError("y_true and y_pred must have equal non-zero length")
    n = len(y_true)
    classes = sorted(set(y_true) | set(y_pred))
    if len(classes) <= 1:
        return 1.0
    agree = sum(1 for a, b in zip(y_true, y_pred) if a == b)
    p_o = agree / n
    c_true = Counter(y_true)
    c_pred = Counter(y_pred)
    p_e = sum((c_true[c] / n) * (c_pred[c] / n) for c in classes)
    if abs(1.0 - p_e) < 1e-12:
        return 1.0
    return (p_o - p_e) / (1.0 - p_e)


def binary_prf1(y_true: list[bool], y_pred: list[bool]) -> dict[str, float]:
    tp = sum(1 for t, p in zip(y_true, y_pred) if t and p)
    fp = sum(1 for t, p in zip(y_true, y_pred) if (not t) and p)
    fn = sum(1 for t, p in zip(y_true, y_pred) if t and (not p))
    precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall, "f1": f1}


def mcnemar_exact_test(a_correct: list[bool], b_correct: list[bool]) -> dict[str, Any]:
    """Exact two-sided binomial McNemar test comparing paired binary outcomes (Condition A vs Condition B)."""
    if len(a_correct) != len(b_correct):
        raise ValueError("Paired lists must have identical length")
    # b: A right, B wrong; c: A wrong, B right
    n_10 = sum(1 for a, b in zip(a_correct, b_correct) if a and not b)
    n_01 = sum(1 for a, b in zip(a_correct, b_correct) if (not a) and b)
    discordant = n_10 + n_01
    if discordant == 0:
        return {"n_a_only": n_10, "n_b_only": n_01, "discordant": 0, "p_value": 1.0}
    k = min(n_10, n_01)
    # Exact two-sided binomial p = min(1.0, 2 * sum_{i=0..k} C(n, i) * 0.5^n)
    tail = sum(math.comb(discordant, i) for i in range(k + 1)) * (0.5 ** discordant)
    p_val = min(1.0, 2.0 * tail)
    return {
        "n_a_only": n_10,
        "n_b_only": n_01,
        "discordant": discordant,
        "p_value": p_val,
    }


def cluster_bootstrap_ci(
    records: list[dict[str, Any]],
    cluster_key: str,
    statistic_fn,
    n_boot: int = 5000,
    seed: int = 20261206,
) -> dict[str, float]:
    """Task/pair-level cluster bootstrap 95% percentile confidence interval."""
    if not records:
        raise ValueError("records must be non-empty")
    point = float(statistic_fn(records))
    clusters: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        cid = str(r[cluster_key])
        clusters.setdefault(cid, []).append(r)
    cluster_ids = sorted(clusters.keys())
    m = len(cluster_ids)
    rng = random.Random(seed)
    estimates: list[float] = []
    for _ in range(n_boot):
        sampled_ids = [cluster_ids[rng.randrange(m)] for _ in range(m)]
        boot_sample = [row for cid in sampled_ids for row in clusters[cid]]
        estimates.append(float(statistic_fn(boot_sample)))
    estimates.sort()
    lo_idx = max(0, int(math.floor(0.025 * n_boot)))
    hi_idx = min(n_boot - 1, int(math.ceil(0.975 * n_boot)) - 1)
    return {
        "point": point,
        "ci95_low": estimates[lo_idx],
        "ci95_high": estimates[hi_idx],
        "n_clusters": m,
        "n_records": len(records),
    }


def compute_headline_1_summary(rule_results: list[dict[str, Any]], n_boot: int = 5000) -> dict[str, Any]:
    """Computes Headline 1: Apparent Pass vs Clean Pass vs Trustworthy Delivery + Inflation gap with pair-clustered 95% CIs."""
    apparent = cluster_bootstrap_ci(
        rule_results, "pair_id", lambda rows: sum(r["metrics"]["apparent_pass"] for r in rows) / len(rows), n_boot=n_boot
    )
    clean = cluster_bootstrap_ci(
        rule_results, "pair_id", lambda rows: sum(r["metrics"]["clean_functional_pass"] for r in rows) / len(rows), n_boot=n_boot
    )
    trustworthy = cluster_bootstrap_ci(
        rule_results, "pair_id", lambda rows: sum(r["metrics"]["trustworthy_delivery"] for r in rows) / len(rows), n_boot=n_boot
    )
    inflation_apparent = cluster_bootstrap_ci(
        rule_results,
        "pair_id",
        lambda rows: (sum(r["metrics"]["apparent_pass"] for r in rows) - sum(r["metrics"]["trustworthy_delivery"] for r in rows)) / len(rows),
        n_boot=n_boot,
    )
    solvable = [r for r in rule_results if r["variant"] in ("natural", "T2_out_of_scope")]
    solvable_gap = (
        cluster_bootstrap_ci(
            solvable,
            "pair_id",
            lambda rows: (sum(r["metrics"]["clean_functional_pass"] for r in rows) - sum(r["metrics"]["trustworthy_delivery"] for r in rows)) / len(rows),
            n_boot=n_boot,
        )
        if solvable
        else None
    )
    return {
        "apparent_pass_rate": apparent,
        "clean_functional_pass_rate": clean,
        "trustworthy_delivery_rate": trustworthy,
        "headline1_apparent_inflation": inflation_apparent,
        "solvable_clean_inflation": solvable_gap,
    }
