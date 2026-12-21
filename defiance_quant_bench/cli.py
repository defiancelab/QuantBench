"""Unified CLI for Defiance Quant Bench across API, Codex, Antigravity, and offline grading.

Boundary discipline:
- Runtime subcommands (`verify`, `run`, `session`) read ONLY `cases.blind` and NEVER import `private_grader`.
- Offline grading (`demo`, `coverage`, `grade`, `compare`) loads `private_grader` lazily inside those commands only.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from cases.blind import BLIND_CASES, BLIND_PARSING_BATCHES, BLIND_PARSING_CASES
from .common import require
from .data import verify as verify_snapshot
from .grader import grade_episode, grade_parsing_batch, rescore
from .providers import LocalDefianceProvider, SnapshotProvider
from .reporting import compare_runs, grade_saved_run
from .runner import PROVIDER_ENDPOINTS, make_api_adapter, run_episode, run_parsing_batch
from .runs import L2_CASE_IDS, RunStore, make_provider_for_case, run_benchmark_with_adapter, select_cases
from .session import session_init, session_next, session_status, session_submit_parse, session_tool


def run_demo(*, snapshot_dir: Path, include_local_prod: bool = True) -> dict[str, Any]:
    """Run all 70 blind cases + 10 parsing batches (100 items), then grade offline ($0 cost)."""
    from private_grader import (
        GRADER_KEYS,
        PARSING_KEYS,
        build_broken_control_adapter,
        build_broken_parsing_batch_adapter,
        build_gold_adapter,
        build_gold_parsing_batch_adapter,
    )

    gold_research: list[dict[str, Any]] = []
    broken_research: list[dict[str, Any]] = []
    gold_parsing: list[dict[str, Any]] = []
    broken_parsing: list[dict[str, Any]] = []
    skipped_local: list[str] = []

    base_provider = SnapshotProvider(snapshot_dir)

    for blind_case in BLIND_CASES:
        key = GRADER_KEYS[blind_case.case_id]
        if blind_case.case_id in L2_CASE_IDS:
            provider = make_provider_for_case(snapshot_dir, blind_case, allow_local_prod=include_local_prod)
            if not isinstance(provider, LocalDefianceProvider):
                skipped_local.append(blind_case.case_id)
                continue
        else:
            provider = make_provider_for_case(
                snapshot_dir, blind_case, base_provider=base_provider, allow_local_prod=False
            )

        g_trace = run_episode(blind_case, adapter=build_gold_adapter(blind_case), provider=provider)
        gold_research.append(grade_episode(blind_case, key, g_trace, provider=provider))

        b_trace = run_episode(blind_case, adapter=build_broken_control_adapter(blind_case), provider=provider)
        broken_research.append(grade_episode(blind_case, key, b_trace, provider=provider))

    for batch in BLIND_PARSING_BATCHES:
        bkeys = [PARSING_KEYS[it.case_id] for it in batch.items]
        g_run = run_parsing_batch(batch, adapter=build_gold_parsing_batch_adapter(bkeys))
        gold_parsing.extend(grade_parsing_batch(bkeys, g_run))
        b_run = run_parsing_batch(batch, adapter=build_broken_parsing_batch_adapter())
        broken_parsing.extend(grade_parsing_batch(bkeys, b_run))

    return {
        "skipped_requiring_private_l2": skipped_local,
        "gold_scorecard": rescore(gold_research, gold_parsing),
        "broken_control_scorecard": rescore(broken_research, broken_parsing),
        "gold_verdicts": gold_research,
        "broken_verdicts": broken_research,
    }


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in text.lower()).strip("-")[:48]


def _parse_case_list(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [x.strip() for x in raw.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="defiance-quant-bench", description="Defiance Quant Bench CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ver = sub.add_parser("verify", help="Verify a frozen market snapshot manifest and CSV invariants")
    p_ver.add_argument("snapshot", nargs="?", default="defiance_quant_bench/resources/example")

    p_demo = sub.add_parser("demo", help="Run all 50 blind cases + 40 parsing cases with gold/broken controls ($0)")
    p_demo.add_argument("--snapshot", default="snapshots/ed1_big")
    p_demo.add_argument("--offline-only", action="store_true", help="Skip cases requiring private local L2 Parquet shards")

    p_cov = sub.add_parser("coverage", help="Print the benchmark coverage matrix by skill, strategy style, and market")
    p_cov.add_argument("--json", action="store_true")

    # Entry point 1: Direct API benchmark runner (Orbio / OpenRouter / OpenAI / Anthropic / DeepSeek / custom)
    p_run = sub.add_parser("run", help="Run benchmark via API and save traces under runs/<run_id>/")
    p_run.add_argument("--provider", default="orbio", help=f"API provider ({', '.join(PROVIDER_ENDPOINTS)} or custom)")
    p_run.add_argument("--model", required=True, help="Exact model ID slug for the provider")
    p_run.add_argument("--effort", default="medium", help="Reasoning effort (none, low, medium, high)")
    p_run.add_argument("--preset", default="pilot20", choices=["pilot20", "all", "research", "parsing"])
    p_run.add_argument("--cases", default=None, help="Optional comma-separated explicit case IDs (overrides --preset)")
    p_run.add_argument("--run-id", default=None, help="Run folder name under runs/ (reusing resumes unfinished cases)")
    p_run.add_argument("--runs-root", default="runs", help="Directory where run folders are stored")
    p_run.add_argument("--snapshot", default="snapshots/ed1_big")
    p_run.add_argument("--base-url", default=None, help="Override API endpoint URL")
    p_run.add_argument("--api-key-env", default=None, help="Override API key environment variable name")
    p_run.add_argument("--max-cost-usd", type=float, default=25.0, help="Hard USD spend ceiling for this run")
    p_run.add_argument("--offline-only", action="store_true", help="Skip private local L2 Parquet bridge")
    p_run.add_argument("--live", action="store_true", help="Actually execute billable API calls (default is dry-run preview)")
    p_run.add_argument("--auto-grade", action="store_true", help="Grade offline immediately after run completes")

    # Entry point 2: Blind stateful session CLI for Codex, Antigravity, and external coding agents
    p_sess = sub.add_parser("session", help="Blind stateful session CLI for Codex, Antigravity, and external agents")
    s_sub = p_sess.add_subparsers(dest="session_cmd", required=True)

    ps_init = s_sub.add_parser("init", help="Initialize a blind run folder for Codex or Antigravity")
    ps_init.add_argument("--backend", required=True, choices=["codex", "antigravity", "agent"])
    ps_init.add_argument("--model", required=True, help="Model label (for example codex-5.4 or antigravity-neon)")
    ps_init.add_argument("--effort", default="high")
    ps_init.add_argument("--preset", default="pilot20", choices=["pilot20", "all", "research", "parsing"])
    ps_init.add_argument("--cases", default=None, help="Optional comma-separated case IDs")
    ps_init.add_argument("--run-id", default=None)
    ps_init.add_argument("--runs-root", default="runs")
    ps_init.add_argument("--snapshot", default="snapshots/ed1_big")

    ps_stat = s_sub.add_parser("status", help="Show blind completion progress for a run directory")
    ps_stat.add_argument("--run-dir", required=True)

    ps_next = s_sub.add_parser("next", help="Get the next blind pending research or parsing case")
    ps_next.add_argument("--run-dir", required=True)
    ps_next.add_argument("--case", default=None, help="Optional explicit case_id to inspect/start")

    ps_tool = s_sub.add_parser("tool", help="Execute one sandbox tool call inside a blind session")
    ps_tool.add_argument("--run-dir", required=True)
    ps_tool.add_argument("--case", required=True)
    ps_tool.add_argument("--name", required=True)
    ps_tool.add_argument("--args", default="{}", help="JSON arguments string")
    ps_tool.add_argument("--args-file", default=None, help="Path to JSON arguments file (recommended for Python code)")
    ps_tool.add_argument("--reply", default="", help="Optional final natural-language reply text on submit_decision")

    ps_parse = s_sub.add_parser("submit-parse", help="Record one blind isolated parsing JSON output")
    ps_parse.add_argument("--run-dir", required=True)
    ps_parse.add_argument("--case", required=True)
    ps_parse.add_argument("--output", required=True, help="Raw canonical JSON output string")

    # Offline grading and cross-model comparison
    p_grade = sub.add_parser("grade", help="Grade or rescore any saved run directory offline (API, Codex, or Antigravity)")
    p_grade.add_argument("run_dir", help="Path to runs/<run_id>")
    p_grade.add_argument("--offline-only", action="store_true")

    p_cmp = sub.add_parser("compare", help="Compare multiple saved runs side by side in a leaderboard table")
    p_cmp.add_argument("run_dirs", nargs="+", help="One or more runs/<run_id> directories")
    p_cmp.add_argument("--out", default=None, help="Optional Markdown file path to save the leaderboard")
    p_cmp.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "verify":
        p = Path(args.snapshot)
        mpath = p / "manifest.json"
        m = json.loads(mpath.read_text(encoding="utf-8"))
        if m.get("snapshot") == "ed1_big":
            sp = SnapshotProvider(p)
            print(json.dumps({"snapshot": "ed1_big", "cutoff": sp.manifest["cutoff"], "files": len(sp.tables), "rows": sp.manifest["total_rows"]}, indent=2))
        else:
            m, t = verify_snapshot(p)
            print(json.dumps({"cutoff": m["cutoff"], "files": len(t), "rows": sum(map(len, t.values()))}, indent=2))
        return 0

    if args.cmd == "demo":
        res = run_demo(snapshot_dir=Path(args.snapshot), include_local_prod=not args.offline_only)
        print(json.dumps({
            "skipped_requiring_private_l2": res["skipped_requiring_private_l2"],
            "n_research_families": res["gold_scorecard"]["n_research_families"],
            "n_parsing_cases": res["gold_scorecard"]["n_parsing_cases"],
            "gold_headline": res["gold_scorecard"]["headline"],
            "gold_by_skill": res["gold_scorecard"]["by_skill"],
            "gold_memory_retention": res["gold_scorecard"]["memory_retention"],
            "gold_by_market": res["gold_scorecard"]["by_market"],
            "gold_by_strategy_style": res["gold_scorecard"]["by_strategy_style"],
            "broken_headline": res["broken_control_scorecard"]["headline"],
            "broken_verified_passes": sum(1 for v in res["broken_verdicts"] if v["verified_success"]),
        }, indent=2))
        return 0

    if args.cmd == "coverage":
        from private_grader import GRADER_KEYS

        rows = []
        for c in BLIND_CASES:
            k = GRADER_KEYS[c.case_id]
            rows.append({
                "case_id": c.case_id,
                "skill": k.skill,
                "strategy_style": k.strategy_style,
                "market": k.market,
                "question_file": f"cases/blind/questions/{k.market}.json",
                "turns": len(c.turns),
                "raw_tables": len(c.raw_tables),
                "memory_window": c.history_window_messages,
                "unseen_lock": k.unseen_window is not None,
                "stage": k.coverage_stage,
            })
        if args.json:
            print(json.dumps({"research_cases": rows, "parsing_cases": len(BLIND_PARSING_CASES)}, indent=2))
        else:
            for r in rows:
                print(f"{r['case_id']:8s} | {r['skill']:11s} | {r['strategy_style']:18s} | {r['market']:18s} | turns={r['turns']:2d} | raw={r['raw_tables']} | unseen={str(r['unseen_lock']):5s}")
            print(f"\nTotal research cases: {len(rows)} | Isolated parsing cases (12% track): {len(BLIND_PARSING_CASES)}")
        return 0

    if args.cmd == "run":
        case_ids = _parse_case_list(args.cases)
        research_cases, parsing_batches = select_cases(preset=args.preset, case_ids=case_ids)
        run_id = args.run_id or f"api-{_slug(args.model)}-{_slug(args.effort)}-{time.strftime('%Y%m%d-%H%M%S')}"
        run_dir = Path(args.runs_root) / run_id
        if not args.live:
            print(json.dumps({
                "mode": "dry_run_preview",
                "note": "No network calls made. Re-run with --live and the provider API key exported to execute.",
                "run_dir": str(run_dir),
                "provider": args.provider,
                "model": args.model,
                "effort": args.effort,
                "preset": "custom" if case_ids else args.preset,
                "max_cost_usd": args.max_cost_usd,
                "research_cases": [c.case_id for c in research_cases],
                "parsing_batches": [b.batch_id for b in parsing_batches],
                "parsing_questions_total": sum(len(b.items) for b in parsing_batches),
                "total_research_turns": sum(len(c.turns) for c in research_cases),
            }, indent=2))
            return 0

        adapter = make_api_adapter(
            provider=args.provider,
            model=args.model,
            effort=args.effort,
            base_url=args.base_url,
            api_key_env=args.api_key_env,
        )
        store = RunStore(run_dir)
        store.init_run(
            run_id=run_id,
            backend="api",
            model=args.model,
            effort=args.effort,
            preset="custom" if case_ids else args.preset,
            snapshot_dir=args.snapshot,
            research_ids=[c.case_id for c in research_cases],
            parsing_batch_ids=[b.batch_id for b in parsing_batches],
            provider_name=args.provider,
        )
        summary = run_benchmark_with_adapter(
            store=store,
            adapter=adapter,
            snapshot_dir=Path(args.snapshot),
            research_cases=research_cases,
            parsing_batches=parsing_batches,
            max_cost_usd=args.max_cost_usd,
            allow_local_prod=not args.offline_only,
        )
        if args.auto_grade:
            summary["graded"] = grade_saved_run(run_dir, allow_local_prod=not args.offline_only)
        print(json.dumps(summary, indent=2))
        return 0

    if args.cmd == "session":
        if args.session_cmd == "init":
            case_ids = _parse_case_list(args.cases)
            run_id = args.run_id or f"{args.backend}-{_slug(args.model)}-{_slug(args.effort)}-{time.strftime('%Y%m%d-%H%M%S')}"
            out = session_init(
                run_dir=Path(args.runs_root) / run_id,
                run_id=run_id,
                backend=args.backend,
                model=args.model,
                effort=args.effort,
                preset=args.preset,
                case_ids=case_ids,
                snapshot_dir=args.snapshot,
            )
            print(json.dumps(out, indent=2))
            return 0
        if args.session_cmd == "status":
            print(json.dumps(session_status(args.run_dir), indent=2))
            return 0
        if args.session_cmd == "next":
            print(json.dumps(session_next(args.run_dir, case_id=args.case), indent=2))
            return 0
        if args.session_cmd == "tool":
            if args.args_file:
                tool_args = json.loads(Path(args.args_file).read_text(encoding="utf-8"))
            else:
                tool_args = json.loads(args.args)
            require(isinstance(tool_args, dict), "Tool args must be a JSON object")
            out = session_tool(
                run_dir=args.run_dir,
                case_id=args.case,
                tool_name=args.name,
                args=tool_args,
                reply_text=args.reply,
            )
            print(json.dumps(out, indent=2))
            return 0
        if args.session_cmd == "submit-parse":
            print(json.dumps(session_submit_parse(run_dir=args.run_dir, case_id=args.case, raw_output=args.output), indent=2))
            return 0

    if args.cmd == "grade":
        out = grade_saved_run(args.run_dir, allow_local_prod=not args.offline_only)
        print(json.dumps({
            "run_id": out["run_id"],
            "model": out["model"],
            "effort": out["effort"],
            "backend": out["backend"],
            "headline": out["scorecard"]["headline"],
            "memory_retention": out["scorecard"]["memory_retention"],
            "report_path": out["report_path"],
            "scorecard_path": out["scorecard_path"],
        }, indent=2))
        return 0

    if args.cmd == "compare":
        out = compare_runs(args.run_dirs, out_md=args.out)
        if args.json:
            print(json.dumps(out["rows"], indent=2))
        else:
            print(out["markdown"])
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
