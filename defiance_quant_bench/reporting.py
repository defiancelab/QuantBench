"""Offline saved-run grading, diagnostic report generation, and cross-model leaderboard comparison.

Loads `private_grader` strictly inside `grade_saved_run` so runtime modules never touch grader keys.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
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
from .picking_grader import grade_picking_run
from .providers import SnapshotProvider
from .runs import RunStore, make_provider_for_case
from .spend import Journal
from .weights import (
    NEXT_EDITION_SKILL_WEIGHTS,
    combine_next_edition_headline,
    summarize_next_edition_groups,
)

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
                f"Weighting the {len(research_verdicts)} research cases by strategy style gives {_number(scorecard['style_weighted_research'])} / 100. This sensitivity measure excludes parsing.",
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
    run_dir: str | Path,
    *,
    allow_local_prod: bool = True,
    performance_weight: float = WEIGHT,
    fast: bool = True,
    workers: int | None = None,
):
    """Evaluate locked strategies and saved traces offline without new model calls.

    By default (`fast=True`), grades all cases in parallel inside Docker using causal
    prefix audits on unseen test windows (~15–20s). Pass `fast=False` (or `--strict-stream`)
    for full dev/val tool re-execution and bar-by-bar `mode="stream"` replay.
    """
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
    if os.environ.get("DQB_STRICT_GRADE") == "1":
        fast = False
    reexec = not fast
    stream = None if not fast else False
    result = {
        "research": [],
        "parsing": [],
        "grading_sha256": grading_id(),
        "panel_sha256": m["panel_sha256"],
        "results_sha256": fingerprint(m["results"]),
        "tool_reexecution": reexec,
        "grading_mode": "fast" if fast else "strict",
    }

    def _grade_one(trace):
        cid = trace["case_id"]
        case = RESEARCH_BY_ID[cid]
        p = make_provider_for_case(
            path, case, base_provider=base, allow_local_prod=allow_local_prod
        )
        return grade_episode(
            case,
            rolling_key(case) if cid == "PM-X1" else GRADER_KEYS[cid],
            trace,
            provider=p,
            reexecute=reexec,
            performance_weight=WEIGHT,
            sealed_stream=stream,
        )

    n_workers = max(1, int(workers if workers is not None else min(8, os.cpu_count() or 1)))
    if len(traces) > 1 and n_workers > 1:
        with ThreadPoolExecutor(max_workers=min(n_workers, len(traces))) as pool:
            result["research"] = list(pool.map(_grade_one, traces))
    else:
        result["research"] = [_grade_one(tr) for tr in traces]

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


def _verified_verdicts(store, m, *, allow_fast: bool = True):
    store.records(m)
    data = read(store.root / "verdicts.json")
    require(
        data["verdicts_sha256"]
        == fingerprint({k: v for k, v in data.items() if k != "verdicts_sha256"}),
        "Grading file changed",
    )
    mode_ok = (data["tool_reexecution"] is True) or (
        allow_fast and data.get("grading_mode") == "fast"
    )
    require(
        data["grading_sha256"] == grading_id()
        and data["panel_sha256"] == m["panel_sha256"]
        and data["results_sha256"] == fingerprint(m["results"])
        and mode_ok,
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
        if not (store.root / "verdicts.json").is_file():
            grade_saved_run(rd)
        data = _verified_verdicts(store, m)
        gmode = data.get("grading_mode", "strict" if data.get("tool_reexecution") else "fast")
        current = (m["panel_sha256"], m["environment"], gmode)
        require(
            identity is None or current == identity,
            "Comparison requires identical panels, budgets, data, grading mode and runtime",
        )
        identity = current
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


def _fmt_score(x: float | None) -> str:
    return "n/a" if x is None else f"{float(x):.2f}"


def _fmt_cost(x: float | None) -> str:
    return "n/a" if x is None else f"${float(x):.2f}"


def _parse_next_edition_spec(spec: str | Path | tuple[str | Path, str | Path | None]) -> tuple[Path, Path | None]:
    """Parse `ed1_dir:picking_dir`, a 2-tuple, or a single run directory."""
    if isinstance(spec, tuple):
        ed1_raw, pick_raw = spec
        return Path(ed1_raw), (Path(pick_raw) if pick_raw is not None else None)
    text = str(spec)
    direct = Path(text)
    if direct.exists():
        pick = direct if (direct / "picking_manifest.json").is_file() else None
        return direct, pick
    if ":" in text:
        left, right = text.split(":", 1)
        return Path(left), (Path(right) if right else None)
    return direct, None


def _picking_cost_usd(pick_root: Path, pick_manifest: Mapping[str, Any]) -> float | None:
    if pick_manifest.get("api_config"):
        return float(Journal(pick_root, pick_manifest).summary()["accounted_usd"])
    if pick_manifest.get("provider") == "offline-control":
        return 0.0
    traces_dir = pick_root / "picking_traces"
    if traces_dir.is_dir():
        costs = []
        for path in sorted(traces_dir.glob("*.json")):
            row = read(path)
            if row.get("total_cost_usd") is not None:
                costs.append(float(row["total_cost_usd"]))
        if costs:
            return round(sum(costs), 6)
    return None


def _display_model_labels(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    base = [
        f"{r['model']} ({r['effort']})"
        if r.get("effort") and str(r["effort"]) != "default"
        else str(r["model"])
        for r in rows
    ]
    counts: dict[str, int] = {}
    for label in base:
        counts[label] = counts.get(label, 0) + 1
    out: list[str] = []
    for label, row in zip(base, rows):
        if counts[label] > 1:
            out.append(f"{label} [{row['run_id']}]")
        else:
            out.append(label)
    return out


def _picking_curves(pv_data: Mapping[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """Build monthly cumulative equity curves (base 100) from picking_verdicts.json for charts."""
    if not pv_data:
        return {}
    markets = pv_data.get("markets") or {}
    out: dict[str, list[dict[str, Any]]] = {}
    for market, mv in markets.items():
        rounds = mv.get("rounds") or []
        if not rounds:
            continue
        f_eq = m_eq = b_eq = 100.0
        pts: list[dict[str, Any]] = []
        for r in rounds:
            fr = 0.0 if r.get("final_picks_return_pct") is None else float(r["final_picks_return_pct"]) / 100.0
            mr = 0.0 if r.get("mechanical_screener_return_pct") is None else float(r["mechanical_screener_return_pct"]) / 100.0
            br = 0.0 if r.get("benchmark_mean_return_pct") is None else float(r["benchmark_mean_return_pct"]) / 100.0
            f_eq = max(0.0, f_eq * (1.0 + fr))
            m_eq = max(0.0, m_eq * (1.0 + mr))
            b_eq = max(0.0, b_eq * (1.0 + br))
            pts.append(
                {
                    "round_id": r["round_id"],
                    "cutoff_utc": r["cutoff_utc"],
                    "exit_utc": r["exit_utc"],
                    "final_equity": round(f_eq, 4),
                    "screener_equity": round(m_eq, 4),
                    "benchmark_equity": round(b_eq, 4),
                    "round_score": r.get("round_score"),
                }
            )
        out[str(market)] = pts
    return out


def compare_next_edition(
    run_specs: Sequence[str | Path | tuple[str | Path, str | Path | None]],
    *,
    out_md: str | Path | None = None,
    out_json: str | Path | None = None,
    performance_weight: float = WEIGHT,
    skill_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Compare saved runs under the 7-skill next-edition scorecard and emit 3 shareable tables.

    Accepts `ed1_dir:picking_dir` strings, `(ed1_dir, picking_dir)` tuples, or single directories.
    Produces clean Markdown with zero middots or em-dashes:
      1. Overall 7-skill leaderboard plus Cost
      2. By strategy kind (5 columns)
      3. By market (4 columns)
    """
    rows: list[dict[str, Any]] = []
    ed1_identity = None
    pick_identity = None
    has_picking_flag: bool | None = None

    for spec in run_specs:
        ed1_dir, pick_dir = _parse_next_edition_spec(spec)
        store = RunStore(ed1_dir)
        m = store.load_manifest()

        if not (store.root / "verdicts.json").is_file():
            grade_saved_run(ed1_dir)
        data = _verified_verdicts(store, m, allow_fast=True)
        gmode = data.get("grading_mode", "strict" if data.get("tool_reexecution") else "fast")
        current_ed1 = (m["panel_sha256"], m["environment"], gmode)
        require(
            ed1_identity is None or current_ed1 == ed1_identity,
            "Comparison requires identical panels, budgets, data, grading mode and runtime",
        )
        ed1_identity = current_ed1
        sc = rescore(
            data["research"],
            data["parsing"],
            performance_weight=performance_weight,
        )
        blended_research = [
            dict(
                r,
                score=blend(
                    r.get("process_score", r["score"]),
                    r.get("performance_score"),
                    performance_weight,
                ),
            )
            for r in data["research"]
        ]

        has_pick = pick_dir is not None
        require(
            has_picking_flag is None or has_pick == has_picking_flag,
            "Either all compared runs must include Long-Term Picking or none may",
        )
        has_picking_flag = has_pick

        pick_card: dict[str, Any] = {}
        pick_verdicts_raw: dict[str, Any] | None = None
        pick_cost: float | None = 0.0
        pick_mode: str | None = None
        pick_model: str | None = None
        if pick_dir is not None:
            pick_root = Path(pick_dir)
            pick_manifest = read(pick_root / "picking_manifest.json")
            current_pick = (
                pick_manifest["protocol"],
                pick_manifest.get("mode", "retrospective"),
                pick_manifest["dataset_manifest_sha256"],
                tuple(pick_manifest.get("markets") or ()),
            )
            require(
                pick_identity is None or current_pick == pick_identity,
                "Long-Term Picking comparison requires identical protocol, mode, dataset and markets",
            )
            pick_identity = current_pick
            if not (pick_root / "picking_scorecard.json").is_file():
                grade_picking_run(pick_root)
            pick_card = read(pick_root / "picking_scorecard.json")
            require(
                pick_card.get("protocol") == pick_manifest["protocol"]
                and pick_card.get("mode") == pick_manifest.get("mode", "retrospective"),
                "Stale or mismatched picking scorecard",
            )
            pv_path = pick_root / "picking_verdicts.json"
            if pv_path.is_file():
                pv_data = read(pv_path)
                require(
                    pv_data.get("dataset_manifest_sha256") == pick_manifest["dataset_manifest_sha256"],
                    "Stale picking verdicts dataset hash",
                )
                pick_verdicts_raw = pv_data
            pick_cost = _picking_cost_usd(pick_root, pick_manifest)
            pick_mode = str(pick_manifest.get("mode", "retrospective"))
            pick_model = str(pick_manifest.get("model", ""))

        comb = combine_next_edition_headline(
            sc,
            pick_card,
            research_verdicts=blended_research,
            skill_weights=skill_weights,
        )
        groups = summarize_next_edition_groups(
            blended_research,
            pick_card if pick_dir is not None else None,
            skill_weights=skill_weights,
        )
        w = comb["weights"]
        by_sk = comb["by_skill_used"]
        present = [(float(v), float(w[k])) for k, v in by_sk.items() if v is not None]
        denom = sum(wt for _, wt in present)
        require(denom > 0.0, "No positive weight for represented next-edition skills")
        display_score = (
            comb["headline"]
            if comb["complete"] and comb["headline"] is not None
            else round(sum(val * wt for val, wt in present) / denom, 4)
        )

        ed1_cost = float(m["total_cost_usd"]) if m["backend"] == "api" else None
        if ed1_cost is not None and pick_cost is not None:
            total_cost: float | None = round(ed1_cost + pick_cost, 6)
        elif ed1_cost is not None and pick_dir is None:
            total_cost = round(ed1_cost, 6)
        else:
            total_cost = None

        rows.append(
            {
                "run_id": m["run_id"],
                "model": m["model"],
                "effort": m["effort"],
                "backend": m["backend"],
                "picking_model": pick_model,
                "picking_mode": pick_mode,
                "complete": comb["complete"],
                "headline": comb["headline"],
                "display_score": display_score,
                "skills": by_sk,
                "weights": w,
                "by_strategy_group": groups["by_strategy_group"],
                "by_market_group": groups["by_market_group"],
                "by_market_skill": groups["by_market_skill"],
                "picking_summary": pick_card.get("by_market") if pick_dir is not None else None,
                "picking_curves": _picking_curves(pick_verdicts_raw),
                "n_research": sc["n_research_families"],
                "n_parsing": sc["n_parsing_cases"],
                "has_picking": pick_dir is not None,
                "cost_usd": total_cost,
            }
        )

    require(
        rows and len(set(r["run_id"] for r in rows)) == len(rows),
        "Use distinct run IDs",
    )
    rows.sort(key=lambda r: (bool(r["complete"]), float(r["display_score"])), reverse=True)
    labels = _display_model_labels(rows)
    for row, label in zip(rows, labels):
        row["label"] = label

    w0 = rows[0]["weights"]
    all_complete = all(r["complete"] for r in rows)
    lines = ["# Defiance Quant Bench leaderboard", ""]
    if all_complete:
        lines.append(
            f"Complete 7-skill panel across {rows[0]['n_research']} research families, "
            f"{rows[0]['n_parsing']} parsing items, and 48 monthly investment rounds."
        )
    else:
        lines.append(
            f"Subset only across {rows[0]['n_research']} research families and "
            f"{rows[0]['n_parsing']} parsing items. Full 7-skill headline unavailable."
        )
    if rows[0]["has_picking"] and rows[0]["picking_mode"]:
        lines.append(
            f"Long-term investment mode is {rows[0]['picking_mode']}. "
            "Report retrospective scores separately from prospective forecasts locked before outcomes exist."
        )
    if any(r["backend"] != "api" for r in rows):
        lines.append(
            "Interactive runs may have access to outside context. Separate those from controlled API trials."
        )

    def _pair_score(sk_map: Mapping[str, float | None], k1: str, k2: str) -> float | None:
        v1, v2 = sk_map.get(k1), sk_map.get(k2)
        if v1 is None and v2 is None:
            return None
        if v1 is None:
            return float(v2)
        if v2 is None:
            return float(v1)
        w1, w2 = float(w0[k1]), float(w0[k2])
        return round((w1 * float(v1) + w2 * float(v2)) / (w1 + w2), 4) if (w1 + w2) > 0 else round(0.5 * (float(v1) + float(v2)), 4)

    tm_wt = w0["diagnosis_grounding"] + w0["memory"]
    if_wt = w0["parsing"] + w0["editing"]
    lines.extend(
        [
            "",
            "## Overall",
            "",
            (
                f"| Model | Overall | Build ({w0['build']:.0f}%) | Optimize ({w0['optimize']:.0f}%) | "
                f"Invest ({w0['long_term_picking']:.0f}%) | Tool Use and Memory ({tm_wt:.0f}%) | "
                f"Instruction Following ({if_wt:.0f}%) | Cost |"
            ),
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in rows:
        sk = r["skills"]
        cols = [
            _cell(r["label"]),
            _fmt_score(r["display_score"]),
            _fmt_score(sk["build"]),
            _fmt_score(sk["optimize"]),
            _fmt_score(sk["long_term_picking"]),
            _fmt_score(_pair_score(sk, "diagnosis_grounding", "memory")),
            _fmt_score(_pair_score(sk, "parsing", "editing")),
            _fmt_cost(r["cost_usd"]),
        ]
        lines.append("| " + " | ".join(cols) + " |")

    lines.extend(
        [
            "",
            "## By strategy",
            "",
            "| Model | Overall | CVD and flow | Simple TA | HFT and latency | Market making | Arb and hedge | Long-term |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in rows:
        sg = r["by_strategy_group"]
        cols = [
            _cell(r["label"]),
            _fmt_score(r["display_score"]),
            _fmt_score(sg["cvd_flow"]["score"]),
            _fmt_score(sg["simple_ta"]["score"]),
            _fmt_score(sg["hft_latency"]["score"]),
            _fmt_score(sg["market_making"]["score"]),
            _fmt_score(sg["arb_hedge"]["score"]),
            _fmt_score(sg["long_term"]["score"]),
        ]
        lines.append("| " + " | ".join(cols) + " |")

    lines.extend(
        [
            "",
            "## By market",
            "",
            "| Model | Overall | Prediction Markets | Stocks | Crypto | Forex | Multi-Asset |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for r in rows:
        mg = r["by_market_group"]
        cols = [
            _cell(r["label"]),
            _fmt_score(r["display_score"]),
            _fmt_score(mg["prediction_markets"]["score"]),
            _fmt_score(mg["stocks"]["score"]),
            _fmt_score(mg["crypto"]["score"]),
            _fmt_score(mg["forex"]["score"]),
            _fmt_score(mg["multi_asset"]["score"]),
        ]
        lines.append("| " + " | ".join(cols) + " |")

    charts = {
        "schema": "quant-bench-charts-v1",
        "complete": all_complete,
        "picking_mode": rows[0]["picking_mode"],
        "weights": w0,
        "overall": [
            {
                "label": r["label"],
                "model": r["model"],
                "effort": r["effort"],
                "overall": r["display_score"],
                "headline": r["headline"],
                "cost_usd": r["cost_usd"],
                **r["skills"],
            }
            for r in rows
        ],
        "by_strategy_kind": [
            {
                "label": r["label"],
                "overall": r["display_score"],
                **{k: v["score"] for k, v in r["by_strategy_group"].items()},
            }
            for r in rows
        ],
        "by_market": [
            {
                "label": r["label"],
                "overall": r["display_score"],
                **{k: v["score"] for k, v in r["by_market_group"].items()},
            }
            for r in rows
        ],
        "by_market_skill": {r["label"]: r["by_market_skill"] for r in rows},
        "long_term_picking": {
            r["label"]: {
                "overall_score": r["skills"]["long_term_picking"],
                "by_market": r["picking_summary"],
                "curves": r["picking_curves"],
            }
            for r in rows
        },
    }

    md = "\n".join(lines) + "\n"
    if out_md is not None:
        with Path(out_md).open("x", encoding="utf-8") as f:
            f.write(md)
    if out_json is not None:
        atomic(Path(out_json), {"rows": rows, "charts": charts})
    return {"rows": rows, "charts": charts, "markdown": md}
