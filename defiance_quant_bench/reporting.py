"""Offline saved-run grading, diagnostic report generation, and cross-model leaderboard comparison.

Loads `private_grader` strictly inside `grade_saved_run` so runtime modules never touch grader keys.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from cases.blind import BLIND_CASES
from .common import require
from .grader import grade_episode, grade_parsing_batch, grade_parsing_run, rescore
from .providers import SnapshotProvider
from .runs import RunStore, make_provider_for_case

RESEARCH_BY_ID = {c.case_id: c for c in BLIND_CASES}


def render_diagnosis_report(
    manifest: Mapping[str, Any],
    scorecard: Mapping[str, Any],
    research_verdicts: Sequence[Mapping[str, Any]],
    parsing_verdicts: Sequence[Mapping[str, Any]],
) -> str:
    """Build a human-readable Markdown diagnostic report for one graded run."""
    hl = scorecard["headline"]
    lines: list[str] = [
        f"# Defiance Quant Bench Report ({manifest['run_id']})",
        "",
        f"- **Model:** `{manifest['model']}` (`{manifest['effort']}`, backend `{manifest['backend']}`)",
        f"- **Preset:** `{manifest['preset']}` | Snapshot: `{manifest['snapshot_dir']}` | Git SHA: `{manifest['git_sha']}`",
        f"- **Headline Score:** **{hl['headline']:.2f} / 100** (equal-weight: {hl['equal_weight_headline']:.2f})",
        f"- **Coverage:** {scorecard['n_research_families']} research cases, {scorecard['n_parsing_cases']} parsing cases, total API cost `${manifest.get('total_cost_usd', 0.0):.4f}`",
        "",
        "## Skill Breakdown",
        "",
        "| Skill | Weight | Cases | Mean Score | Verified Pass Rate | Fatals |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for sk in ("build", "iteration", "diagnosis", "grounding"):
        cell = scorecard["by_skill"][sk]
        w = hl["weights"][sk]
        ms = "n/a" if cell["mean_score"] is None else f"{cell['mean_score']:.2f}"
        vr = "n/a" if cell["verified_pass_rate"] is None else f"{cell['verified_pass_rate']:.1f}%"
        lines.append(f"| `{sk}` | {w:.0f}% | {cell['n']} | {ms} | {vr} | {cell['fatal_count']} |")
    lines.append(
        f"| `parsing` | {hl['weights']['parsing']:.0f}% | {scorecard['n_parsing_cases']} | "
        f"{scorecard['parsing_mean']:.2f} | {scorecard['parsing_mean']:.1f}% | 0 |"
    )

    lines.extend([
        "",
        "## Strategy Style Breakdown",
        "",
        "| Style | Cases | Mean Score | Verified Pass Rate | Fatals |",
        "|---|---:|---:|---:|---:|",
    ])
    for st, cell in scorecard["by_strategy_style"].items():
        ms = "n/a" if cell["mean_score"] is None else f"{cell['mean_score']:.2f}"
        vr = "n/a" if cell["verified_pass_rate"] is None else f"{cell['verified_pass_rate']:.1f}%"
        lines.append(f"| `{st}` | {cell['n']} | {ms} | {vr} | {cell['fatal_count']} |")

    lines.extend([
        "",
        "## Market Breakdown",
        "",
        "| Market | Cases | Mean Score | Verified Pass Rate | Fatals |",
        "|---|---:|---:|---:|---:|",
    ])
    for mk, cell in scorecard["by_market"].items():
        ms = "n/a" if cell["mean_score"] is None else f"{cell['mean_score']:.2f}"
        vr = "n/a" if cell["verified_pass_rate"] is None else f"{cell['verified_pass_rate']:.1f}%"
        lines.append(f"| `{mk}` | {cell['n']} | {ms} | {vr} | {cell['fatal_count']} |")

    mem = scorecard.get("memory_retention") or {}
    if mem.get("n_cases_evaluated"):
        lines.extend([
            "",
            f"## Dee Long-Horizon Memory Retention: **{mem['retention_pass_rate']:.1f}%** ({mem['n_cases_evaluated']} cases)",
        ])

    unseen_rows = [v for v in research_verdicts if v.get("unseen_outcome")]
    if unseen_rows:
        lines.extend([
            "",
            "## Sealed Unseen Forward Outcomes (Reported Separately)",
            "",
            "| Case | Window | Candidate Return % | Benchmark / Baseline % | Max DD % |",
            "|---|---|---:|---:|---:|",
        ])
        for v in unseen_rows:
            u = v["unseen_outcome"]
            win = u.get("window", "test")
            cand = u.get("candidate_return_pct")
            base = u.get("bh_return_pct") if "bh_return_pct" in u else u.get("baseline_return_pct")
            dd = u.get("candidate_dd_pct")
            c_str = "n/a" if cand is None else f"{cand:+.2f}%"
            b_str = "n/a" if base is None else f"{base:+.2f}%"
            d_str = "n/a" if dd is None else f"{dd:.2f}%"
            lines.append(f"| `{v['case_id']}` | `{win}` | {c_str} | {b_str} | {d_str} |")

    failed_r = [v for v in research_verdicts if not v["verified_success"]]
    lines.extend(["", f"## Research Failures and Diagnostics ({len(failed_r)} of {len(research_verdicts)})", ""])
    if not failed_r:
        lines.append("All evaluated research cases passed verified success with zero fatal overrides.")
    else:
        for v in failed_r:
            lines.append(f"- **`{v['case_id']}`** (`{v['skill']}`, `{v['market']}`): {v['diagnostic_summary']}")

    failed_p = [p for p in parsing_verdicts if not p["passed"]]
    lines.extend(["", f"## Parsing Misses ({len(failed_p)} of {len(parsing_verdicts)})", ""])
    if not failed_p:
        lines.append("All evaluated parsing cases matched exact canonical JSON.")
    else:
        for p in failed_p:
            lines.append(f"- **`{p['case_id']}`** (`{p['market']}`): error={p.get('error') or 'field mismatch'}")

    lines.append("")
    return "\n".join(lines)


def grade_saved_run(run_dir: str | Path, *, allow_local_prod: bool = True) -> dict[str, Any]:
    """Grade all saved traces and parsing runs in `runs/<run_id>/` offline."""
    from private_grader import GRADER_KEYS, PARSING_KEYS

    store = RunStore(run_dir)
    manifest = store.load_manifest()
    snap_dir = Path(manifest["snapshot_dir"])
    traces = store.load_all_traces()
    parsing_runs = store.load_all_parsing()

    base_provider = SnapshotProvider(snap_dir) if (traces and snap_dir.is_dir()) else None
    research_verdicts: list[dict[str, Any]] = []
    for trace in traces:
        cid = str(trace["case_id"])
        require(cid in RESEARCH_BY_ID and cid in GRADER_KEYS, f"Unknown case in trace: {cid}")
        case = RESEARCH_BY_ID[cid]
        key = GRADER_KEYS[cid]
        provider = (
            make_provider_for_case(snap_dir, case, base_provider=base_provider, allow_local_prod=allow_local_prod)
            if base_provider is not None
            else None
        )
        research_verdicts.append(grade_episode(case, key, trace, provider=provider))

    parsing_verdicts: list[dict[str, Any]] = []
    for prun in parsing_runs:
        if "batch_id" in prun and "case_ids" in prun:
            bkeys = [PARSING_KEYS[cid] for cid in prun["case_ids"]]
            parsing_verdicts.extend(grade_parsing_batch(bkeys, prun))
        else:
            pid = str(prun["case_id"])
            require(pid in PARSING_KEYS, f"Unknown parsing case in run: {pid}")
            parsing_verdicts.append(grade_parsing_run(PARSING_KEYS[pid], prun))

    scorecard = rescore(research_verdicts, parsing_verdicts)
    report_md = render_diagnosis_report(manifest, scorecard, research_verdicts, parsing_verdicts)

    (store.root / "verdicts.json").write_text(
        json.dumps({"research": research_verdicts, "parsing": parsing_verdicts}, indent=2) + "\n",
        encoding="utf-8",
    )
    (store.root / "scorecard.json").write_text(json.dumps(scorecard, indent=2) + "\n", encoding="utf-8")
    (store.root / "report.md").write_text(report_md, encoding="utf-8")

    return {
        "run_dir": str(store.root),
        "run_id": manifest["run_id"],
        "model": manifest["model"],
        "effort": manifest["effort"],
        "backend": manifest["backend"],
        "scorecard": scorecard,
        "report_path": str(store.root / "report.md"),
        "scorecard_path": str(store.root / "scorecard.json"),
        "verdicts_path": str(store.root / "verdicts.json"),
    }


def compare_runs(run_dirs: Sequence[str | Path], *, out_md: str | Path | None = None) -> dict[str, Any]:
    """Compare graded runs side by side across API, Codex, and Antigravity."""
    rows: list[dict[str, Any]] = []
    for rd in run_dirs:
        root = Path(rd)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        sc_path = root / "scorecard.json"
        if not sc_path.is_file():
            grade_saved_run(root)
        sc = json.loads(sc_path.read_text(encoding="utf-8"))
        hl = sc["headline"]
        sk = hl["by_skill_used"]
        rows.append({
            "run_id": manifest["run_id"],
            "model": manifest["model"],
            "effort": manifest["effort"],
            "backend": manifest["backend"],
            "headline": hl["headline"],
            "build": sk["build"],
            "iteration": sk["iteration"],
            "diagnosis": sk["diagnosis"],
            "parsing": sk["parsing"],
            "grounding": sk["grounding"],
            "n_research": sc["n_research_families"],
            "n_parsing": sc["n_parsing_cases"],
            "memory_pct": (sc.get("memory_retention") or {}).get("retention_pass_rate"),
            "cost_usd": manifest.get("total_cost_usd", 0.0),
        })

    rows.sort(key=lambda r: float(r["headline"]), reverse=True)
    md_lines = [
        "# Defiance Quant Bench Comparison",
        "",
        "| Run | Model | Effort | Backend | Headline | Build (40%) | Iter (25%) | Diag (15%) | Parse (12%) | Ground (8%) | Cases | Cost |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---|---:|",
    ]
    for r in rows:
        md_lines.append(
            f"| `{r['run_id']}` | `{r['model']}` | `{r['effort']}` | `{r['backend']}` | "
            f"**{r['headline']:.2f}** | {r['build']:.1f} | {r['iteration']:.1f} | {r['diagnosis']:.1f} | "
            f"{r['parsing']:.1f} | {r['grounding']:.1f} | {r['n_research']}R+{r['n_parsing']}P | ${r['cost_usd']:.2f} |"
        )
    md_lines.append("")
    md_text = "\n".join(md_lines)
    if out_md is not None:
        Path(out_md).write_text(md_text, encoding="utf-8")
    return {"rows": rows, "markdown": md_text}
