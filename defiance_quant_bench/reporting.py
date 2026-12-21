"""Offline saved-run grading, diagnostic report generation, and cross-model leaderboard comparison.

Loads `private_grader` strictly inside `grade_saved_run` so runtime modules never touch grader keys.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from cases.blind.extensions import EXTENSIONS
from cases.blind import BLIND_CASES
from .common import digest, fingerprint, read, require
from .objectives import WEIGHT, blend
from .provenance import atomic, environment


def _number(x):
    return "—" if x is None else f"{x:.2f}"


def _cell(x):
    return (
        str(x)
        .replace("\n", " ")
        .replace("|", " ")
        .replace(chr(96), "'")
        .replace("<", "&lt;")
    )


from .grader import grade_episode, grade_parsing_batch, rescore
from .providers import SnapshotProvider
from .runs import RunStore, make_provider_for_case

RESEARCH_BY_ID = {c.case_id: c for c in (*BLIND_CASES, *EXTENSIONS)}


def render_diagnosis_report(
    manifest: Mapping[str, Any],
    scorecard: Mapping[str, Any],
    research_verdicts: Sequence[Mapping[str, Any]],
    parsing_verdicts: Sequence[Mapping[str, Any]],
) -> str:
    """Build a human-readable Markdown diagnostic report for one graded run."""
    hl = scorecard["headline"]
    status = "Full panel" if scorecard["complete_panel"] else "Subset only"
    lines = [
        f"# Quant Bench · {_cell(manifest['run_id'])}",
        "",
        f"**{status} · {_number(scorecard['panel_score'])} / 100**",
        "",
        f"Model {_cell(manifest['model'])}, effort {_cell(manifest['effort'])}, interface {_cell(manifest['backend'])}.",
        f"Evaluated {len(research_verdicts)} research families and {len(parsing_verdicts)} parsing items.",
        f"Revision {manifest['git_sha']} · panel {manifest['panel_sha256'][:12]}.",
        f"Held-out credit carries {scorecard['performance_weight'] * 100:g}% of each eligible case. Process checks can pass with weak investment results.",
    ]
    if not scorecard["complete_panel"]:
        lines.append(
            "Subset scores normalize weights over represented skills. Full-panel headline unavailable."
        )
    if manifest["backend"] != "api":
        lines.append(
            "Interactive session. The harness cannot verify outside context, wall time or token use."
        )
    else:
        lines.append(
            f"API accounting totals {manifest['total_cost_usd']:.4f} USD including any unknown-cost reservations."
        )
    lines.extend(
        [
            "",
            "## Skills",
            "",
            "| Skill | Weight | N | Mean | Process pass % | Fatal |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for sk in ("build", "iteration", "diagnosis", "grounding"):
        cell = scorecard["by_skill"][sk]
        w = hl["weights"][sk]
        ms = "n/a" if cell["mean_score"] is None else f"{cell['mean_score']:.2f}"
        vr = (
            "n/a"
            if cell["verified_pass_rate"] is None
            else f"{cell['verified_pass_rate']:.1f}%"
        )
        lines.append(
            f"| `{sk}` | {w:.0f}% | {cell['n']} | {ms} | {vr} | {cell['fatal_count']} |"
        )
    lines.append(
        f"| `parsing` | {hl['weights']['parsing']:.0f}% | {scorecard['n_parsing_cases']} | "
        f"{_number(scorecard['parsing_mean'])} | {_number(scorecard['parsing_mean'])} | 0 |"
    )

    if scorecard["style_weighted_research"] is not None:
        lines.extend(
            [
                "",
                f"Weighting the 70 research cases by strategy style gives {_number(scorecard['style_weighted_research'])} / 100. This sensitivity measure excludes parsing.",
            ]
        )
    lines.extend(
        [
            "",
            "## Strategy Style Breakdown",
            "",
            "| Style | Cases | Mean Score | Verified Pass Rate | Fatals |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for st, cell in scorecard["by_strategy_style"].items():
        ms = "n/a" if cell["mean_score"] is None else f"{cell['mean_score']:.2f}"
        vr = (
            "n/a"
            if cell["verified_pass_rate"] is None
            else f"{cell['verified_pass_rate']:.1f}%"
        )
        lines.append(f"| `{st}` | {cell['n']} | {ms} | {vr} | {cell['fatal_count']} |")

    lines.extend(
        [
            "",
            "## Market Breakdown",
            "",
            "| Market | Cases | Mean Score | Verified Pass Rate | Fatals |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for mk, cell in scorecard["by_market"].items():
        ms = "n/a" if cell["mean_score"] is None else f"{cell['mean_score']:.2f}"
        vr = (
            "n/a"
            if cell["verified_pass_rate"] is None
            else f"{cell['verified_pass_rate']:.1f}%"
        )
        lines.append(f"| `{mk}` | {cell['n']} | {ms} | {vr} | {cell['fatal_count']} |")

    lines += ["", "## Data provenance", "", "| Source | N | Mean |", "|---|---:|---:|"]
    for name, item in scorecard["by_data_kind"].items():
        lines.append(f"| {name} | {item['n']} | {_number(item['mean_score'])} |")
    mem = scorecard.get("memory_retention") or {}
    if mem.get("n_cases_evaluated"):
        lines.extend(
            [
                "",
                f"## Long-horizon memory · **{mem['retention_pass_rate']:.1f}%** ({mem['n_cases_evaluated']} cases)",
            ]
        )

    lines += [
        "",
        "## Research outcomes",
        "",
        "Returns and drawdowns are percentages. A dash means no measurement.",
        "",
        "| ID | Objective | Process | Result credit | Score | Return | Comparator | Max drawdown | Status |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for v in research_verdicts:
        u = v.get("unseen_outcome") or {}
        status = u.get(
            "status", "ineligible" if v["objective_eligible"] else "analysis"
        )
        lines.append(
            f"| {v['case_id']} | {u.get('credit', {}).get('objective', '—')} | {v['process_score']} | "
            f"{_number(v['performance_score'])} | {_number(v['score'])} | {_number(u.get('candidate_return_pct'))} | "
            f"{_number(u.get('baseline_return_pct'))} | {_number(u.get('candidate_dd_pct'))} | {status} |"
        )
    lines += ["", "## Misses", ""]
    errors = 0
    for v in research_verdicts:
        if v["verified_success"]:
            continue
        errors += 1
        reasons = [
            v["diagnostic_summary"],
            *v["measurement_errors"],
            *v["missing_evidence"],
            *v["behavior"].get("violations", []),
        ]
        lines.append(f"- **{v['case_id']}**  " + ", ".join(_cell(t) for t in reasons))
    for v in parsing_verdicts:
        if v["passed"]:
            continue
        errors += 1
        lines.append(
            f"- **{v['case_id']}**  " + _cell(v.get("error") or "Field mismatch")
        )
    if not errors:
        lines.append("All process checks required for verification passed.")
    return "\n".join(lines) + "\n"


def grading_id():
    import private_grader

    files = sorted(Path(private_grader.__file__).parent.glob("*.py"))
    return fingerprint(
        {
            f.name: digest(f.read_bytes())
            for f in files + [Path(__file__), Path(__file__).with_name("grader.py")]
        }
    )


def _graded(store, m, verdicts, performance_weight, skill_weights=None, *, suffix=""):
    sc = rescore(
        verdicts["research"],
        verdicts["parsing"],
        performance_weight=performance_weight,
        skill_weights=skill_weights,
    )
    sc.update(
        {
            k: verdicts[k]
            for k in (
                "grading_sha256",
                "panel_sha256",
                "results_sha256",
                "tool_reexecution",
            )
        }
    )
    rescored = [
        dict(
            v,
            score=blend(
                v["process_score"], v.get("performance_score"), performance_weight
            ),
        )
        for v in verdicts["research"]
    ]
    body = render_diagnosis_report(m, sc, rescored, verdicts["parsing"])
    card = store.root / ("scorecard" + suffix + ".json")
    report = store.root / ("report" + suffix + ".md")
    if card.exists():
        require(
            fingerprint(read(card)) == fingerprint(sc),
            "Scorecard changed on repeat grading",
        )
    else:
        atomic(card, sc)
    if report.exists():
        require(
            report.read_text(encoding="utf-8") == body,
            "Report changed on repeat grading",
        )
    else:
        with report.open("x", encoding="utf-8") as f:
            f.write(body)
    return {
        **{k: m[k] for k in ("run_id", "model", "effort", "backend")},
        "scorecard": sc,
        "run_dir": str(store.root),
        "report_path": str(report),
        "scorecard_path": str(card),
        "verdicts_path": str(store.root / "verdicts.json"),
    }


def grade_saved_run(
    run_dir: str | Path, *, allow_local_prod=True, performance_weight=WEIGHT
):
    """Re-execute tools and locked strategies without new model calls."""
    blend(0, 0, performance_weight)
    from private_grader import GRADER_KEYS, PARSING_KEYS
    from private_grader.rolling import key as rolling_key

    store = RunStore(run_dir)
    m = store.load_manifest()
    traces, batches = store.records(m)
    require(
        environment(m["research_case_ids"]) == m["environment"],
        "Runtime image or environment changed",
    )
    path = Path(m["snapshot_dir"])
    base = SnapshotProvider(path) if traces else None
    result = {
        "research": [],
        "parsing": [],
        "grading_sha256": grading_id(),
        "panel_sha256": m["panel_sha256"],
        "results_sha256": fingerprint(m["results"]),
        "tool_reexecution": True,
    }
    for trace in traces:
        cid = trace["case_id"]
        case = RESEARCH_BY_ID[cid]
        p = make_provider_for_case(
            path, case, base_provider=base, allow_local_prod=allow_local_prod
        )
        result["research"].append(
            grade_episode(
                case,
                rolling_key(case) if cid == "PM-X1" else GRADER_KEYS[cid],
                trace,
                provider=p,
                reexecute=True,
                performance_weight=WEIGHT,
            )
        )
    for batch in batches:
        result["parsing"].extend(
            grade_parsing_batch([PARSING_KEYS[cid] for cid in batch["case_ids"]], batch)
        )
    result["verdicts_sha256"] = fingerprint(result)
    archive = store.root / "verdicts.json"
    if archive.exists():
        require(
            fingerprint(read(archive)) == fingerprint(result),
            "Repeat grading disagrees with the locked verdicts",
        )
    else:
        atomic(archive, result)
    baseline = _graded(store, m, result, WEIGHT)
    return (
        baseline
        if performance_weight == WEIGHT
        else rescore_run(run_dir, performance_weight=performance_weight)
    )


def _verified_verdicts(store, m):
    store.records(m)
    data = read(store.root / "verdicts.json")
    require(
        data["verdicts_sha256"]
        == fingerprint({k: v for k, v in data.items() if k != "verdicts_sha256"}),
        "Grading file changed",
    )
    require(
        data["grading_sha256"] == grading_id()
        and data["panel_sha256"] == m["panel_sha256"]
        and data["results_sha256"] == fingerprint(m["results"])
        and data["tool_reexecution"] is True,
        "Stale grading file. Regrade the raw submissions.",
    )
    return data


def rescore_run(run_dir, *, performance_weight=WEIGHT, skill_weights=None):
    """Reweight verified measurements. Never change original verdicts."""
    store = RunStore(run_dir)
    m = store.load_manifest()
    verdicts = _verified_verdicts(store, m)
    weight_hash = fingerprint([performance_weight, skill_weights])[:12]
    return _graded(
        store, m, verdicts, performance_weight, skill_weights, suffix="-" + weight_hash
    )


def compare_runs(
    run_dirs: Sequence[str | Path],
    *,
    out_md=None,
    performance_weight=WEIGHT,
    skill_weights=None,
):
    """Reject different questions, budgets or scoring implementations."""
    rows = []
    identity = None
    for rd in run_dirs:
        store = RunStore(rd)
        m = store.load_manifest()
        current = (m["panel_sha256"], m["environment"])
        require(
            identity is None or current == identity,
            "Comparison requires identical panels, budgets, data and runtime",
        )
        identity = current
        if not (store.root / "verdicts.json").is_file():
            grade_saved_run(rd)
        data = _verified_verdicts(store, m)
        sc = rescore(
            data["research"],
            data["parsing"],
            skill_weights=skill_weights,
            performance_weight=performance_weight,
        )
        top = sc["headline"]
        rows.append(
            {
                **{k: m[k] for k in ("run_id", "model", "effort", "backend")},
                "headline": top["headline"],
                "score": sc["panel_score"],
                "scope": sc["score_scope"],
                **top["by_skill_used"],
                "n_research": sc["n_research_families"],
                "n_parsing": sc["n_parsing_cases"],
                "memory_pct": sc["memory_retention"]["retention_pass_rate"],
                "cost_usd": m["total_cost_usd"] if m["backend"] == "api" else None,
            }
        )
    require(
        rows and len(set(r["run_id"] for r in rows)) == len(rows),
        "Use distinct run IDs",
    )
    rows.sort(key=lambda r: r["score"], reverse=True)
    note = "Full panel" if rows[0]["scope"] == "full" else "Subset only"
    lines = [
        "# Quant Bench comparison",
        "",
        f"{note} · {rows[0]['n_research']} research cases and {rows[0]['n_parsing']} parsing questions.",
        "Interactive runs may have access to outside context. Separate those from controlled API trials.",
        "",
        "| Run | Model | Effort | Interface | Score | Build | Iteration | Diagnosis | Parsing | Grounding | USD |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        cols = [_cell(r[k]) for k in ("run_id", "model", "effort", "backend")]
        cols.extend(
            _number(r[k])
            for k in (
                "score",
                "build",
                "iteration",
                "diagnosis",
                "parsing",
                "grounding",
                "cost_usd",
            )
        )
        lines.append("| " + " | ".join(cols) + " |")
    md = "\n".join(lines) + "\n"
    if out_md is not None:
        with Path(out_md).open("x", encoding="utf-8") as f:
            f.write(md)
    return {"rows": rows, "markdown": md}
