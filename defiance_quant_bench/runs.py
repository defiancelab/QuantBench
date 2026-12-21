"""Saved-run persistence, pilot20 preset selection, and API benchmark execution.

Runtime-safe: NEVER imports `private_grader`. All runs save canonical blind traces into
`runs/<run_id>/traces/*.json` and batched parsing runs into `runs/<run_id>/parsing/*.json`
so API, Codex, and Antigravity runs are graded and compared identically offline.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from cases.blind import BLIND_CASES, BLIND_PARSING_BATCHES
from .common import iso, require
from .contracts import BlindCase, BlindParsingBatch, BudgetSpec, ModelAdapter
from .providers import LocalDefianceProvider, SnapshotProvider
from .runner import run_episode, run_parsing_batch

L2_CASE_IDS = frozenset({"CP-03"})

# Balanced 20-research + 2-batch (20 hard parsing items) pilot covering 5/5 skills, 8/8 styles,
# 9/9 markets, 20-year multi-stock, G6 FX, Gold perp MM, simultaneous multi-asset L/S, L2 Parquet, and Dee memory.
PILOT20_RESEARCH_IDS: tuple[str, ...] = (
    "PM-01", "PM-02",
    "CP-01", "CP-03", "CP-07", "CP-12",
    "SP-01", "SP-03", "SP-07",
    "CE-01", "CE-02", "CE-06",
    "SC-01",
    "FX-01", "FX-04",
    "CM-02", "CM-04",
    "MA-01", "MA-04",
    "LP-01",
)

PILOT20_PARSING_BATCH_IDS: tuple[str, ...] = ("PB-01", "PB-05")


def _git_sha() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], stderr=subprocess.DEVNULL, text=True).strip()
        return out or "uncommitted"
    except Exception:
        return "uncommitted"


def select_cases(
    *,
    preset: str = "pilot20",
    case_ids: Sequence[str] | None = None,
) -> tuple[list[BlindCase], list[BlindParsingBatch]]:
    """Select blind research cases and 10-question parsing batches (`pilot20`, `all`, `research`, `parsing`, or IDs)."""
    r_map = {c.case_id: c for c in BLIND_CASES}
    b_map = {b.batch_id: b for b in BLIND_PARSING_BATCHES}

    if case_ids:
        chosen_r: list[BlindCase] = []
        chosen_b: list[BlindParsingBatch] = []
        for raw in case_ids:
            cid = raw.strip()
            if not cid:
                continue
            if cid in r_map:
                chosen_r.append(r_map[cid])
            elif cid in b_map:
                chosen_b.append(b_map[cid])
            else:
                raise KeyError(f"Unknown case_id or batch_id: {cid}")
        return chosen_r, chosen_b

    key = preset.lower().strip()
    if key == "pilot20":
        return [r_map[i] for i in PILOT20_RESEARCH_IDS], [b_map[i] for i in PILOT20_PARSING_BATCH_IDS]
    if key == "all":
        return list(BLIND_CASES), list(BLIND_PARSING_BATCHES)
    if key == "research":
        return list(BLIND_CASES), []
    if key == "parsing":
        return [], list(BLIND_PARSING_BATCHES)
    raise ValueError(f"Unknown preset {preset!r}; expected pilot20, all, research, or parsing")


def make_provider_for_case(
    snapshot_dir: Path,
    case: BlindCase,
    *,
    base_provider: SnapshotProvider | None = None,
    allow_local_prod: bool = True,
) -> SnapshotProvider:
    if allow_local_prod and case.case_id in L2_CASE_IDS and importlib.util.find_spec("pyarrow") is not None:
        p = LocalDefianceProvider(snapshot_dir, raw_tables=case.raw_tables)
        if (p.dee_app_dir / "dee_lighter_ladder.py").is_file() and (p.l2_archive_dir / "2026-09-20-l2-book.parquet").is_file():
            return p
    if base_provider is not None:
        provider = SnapshotProvider.__new__(SnapshotProvider)
        provider.snapshot_dir = base_provider.snapshot_dir
        provider.manifest = base_provider.manifest
        provider.tables = base_provider.tables
        provider.cutoff_ms = base_provider.cutoff_ms
        provider.bounds = base_provider.bounds
        provider.case_evidence = {}
        provider.raw_tables_dir = base_provider.raw_tables_dir
        provider.allowed_raw_tables = tuple(sorted(case.raw_tables))
        return provider
    return SnapshotProvider(snapshot_dir, raw_tables=case.raw_tables)


class RunStore:
    """Canonical on-disk run directory (`runs/<run_id>/`) shared by API, Codex, and Antigravity."""

    def __init__(self, run_dir: str | Path) -> None:
        self.root = Path(run_dir)
        self.traces_dir = self.root / "traces"
        self.parsing_dir = self.root / "parsing"
        self.sessions_dir = self.root / ".sessions"
        self.manifest_path = self.root / "manifest.json"

    def init_run(
        self,
        *,
        run_id: str,
        backend: str,
        model: str,
        effort: str,
        preset: str,
        snapshot_dir: str,
        research_ids: Sequence[str],
        parsing_batch_ids: Sequence[str],
        provider_name: str | None = None,
    ) -> dict[str, Any]:
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        self.parsing_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

        if self.manifest_path.is_file():
            return self.load_manifest()

        now = iso(int(time.time() * 1000))
        manifest: dict[str, Any] = {
            "schema_version": "dqb-run-v2",
            "run_id": run_id,
            "backend": backend,
            "provider": provider_name,
            "model": model,
            "effort": effort,
            "preset": preset,
            "snapshot_dir": snapshot_dir,
            "git_sha": _git_sha(),
            "started_at": now,
            "updated_at": now,
            "research_case_ids": list(research_ids),
            "parsing_batch_ids": list(parsing_batch_ids),
            "completed_research": [],
            "completed_parsing": [],
            "total_cost_usd": 0.0,
            "total_input_tokens": 0,
            "total_output_tokens": 0,
            "total_latency_ms": 0,
        }
        self.save_manifest(manifest)
        return manifest

    def load_manifest(self) -> dict[str, Any]:
        require(self.manifest_path.is_file(), f"Run manifest not found: {self.manifest_path}")
        return json.loads(self.manifest_path.read_text(encoding="utf-8"))

    def save_manifest(self, manifest: Mapping[str, Any]) -> None:
        m = dict(manifest)
        m["updated_at"] = iso(int(time.time() * 1000))
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")

    def trace_path(self, case_id: str) -> Path:
        return self.traces_dir / f"{case_id}.json"

    def parsing_path(self, batch_or_case_id: str) -> Path:
        return self.parsing_dir / f"{batch_or_case_id}.json"

    def session_path(self, case_id: str) -> Path:
        return self.sessions_dir / f"{case_id}.json"

    def save_trace(self, trace: Mapping[str, Any]) -> Path:
        cid = str(trace["case_id"])
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        path = self.trace_path(cid)
        path.write_text(json.dumps(trace, indent=2) + "\n", encoding="utf-8")
        m = self.load_manifest()
        if cid not in m["completed_research"]:
            m["completed_research"].append(cid)
        u = trace.get("usage") or {}
        m["total_cost_usd"] = round(float(m.get("total_cost_usd", 0.0)) + float(u.get("cost_usd", 0.0)), 6)
        m["total_input_tokens"] = int(m.get("total_input_tokens", 0)) + int(u.get("input_tokens", 0))
        m["total_output_tokens"] = int(m.get("total_output_tokens", 0)) + int(u.get("output_tokens", 0))
        m["total_latency_ms"] = int(m.get("total_latency_ms", 0)) + int(u.get("latency_ms", 0))
        self.save_manifest(m)
        return path

    def save_parsing(self, run: Mapping[str, Any]) -> Path:
        key_id = str(run.get("batch_id") or run["case_id"])
        self.parsing_dir.mkdir(parents=True, exist_ok=True)
        path = self.parsing_path(key_id)
        path.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
        m = self.load_manifest()
        if key_id not in m["completed_parsing"]:
            m["completed_parsing"].append(key_id)
        u = run.get("usage") or {}
        m["total_cost_usd"] = round(float(m.get("total_cost_usd", 0.0)) + float(u.get("cost_usd", 0.0)), 6)
        m["total_input_tokens"] = int(m.get("total_input_tokens", 0)) + int(u.get("input_tokens", 0))
        m["total_output_tokens"] = int(m.get("total_output_tokens", 0)) + int(u.get("output_tokens", 0))
        m["total_latency_ms"] = int(m.get("total_latency_ms", 0)) + int(u.get("latency_ms", 0))
        self.save_manifest(m)
        return path

    def load_all_traces(self) -> list[dict[str, Any]]:
        if not self.traces_dir.is_dir():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.traces_dir.glob("*.json"))]

    def load_all_parsing(self) -> list[dict[str, Any]]:
        if not self.parsing_dir.is_dir():
            return []
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.parsing_dir.glob("*.json"))]


def run_benchmark_with_adapter(
    *,
    store: RunStore,
    adapter: ModelAdapter,
    snapshot_dir: Path,
    research_cases: Sequence[BlindCase],
    parsing_batches: Sequence[BlindParsingBatch],
    budget: BudgetSpec | None = None,
    max_cost_usd: float | None = None,
    allow_local_prod: bool = True,
) -> dict[str, Any]:
    """Execute pending research + 10-question parsing batches with resume support and hard cost ceiling."""
    base_provider = SnapshotProvider(snapshot_dir) if research_cases else None
    done_r = 0
    skipped_r = 0
    done_b = 0
    skipped_b = 0
    stopped_budget = False

    for case in research_cases:
        if store.trace_path(case.case_id).is_file():
            skipped_r += 1
            continue
        if max_cost_usd is not None and float(store.load_manifest().get("total_cost_usd", 0.0)) >= max_cost_usd:
            stopped_budget = True
            break
        provider = make_provider_for_case(
            snapshot_dir, case, base_provider=base_provider, allow_local_prod=allow_local_prod
        )
        trace = run_episode(case, adapter=adapter, provider=provider, budget=budget)
        store.save_trace(trace)
        done_r += 1

    if not stopped_budget:
        for batch in parsing_batches:
            if store.parsing_path(batch.batch_id).is_file():
                skipped_b += 1
                continue
            if max_cost_usd is not None and float(store.load_manifest().get("total_cost_usd", 0.0)) >= max_cost_usd:
                stopped_budget = True
                break
            run = run_parsing_batch(batch, adapter=adapter, budget=budget)
            store.save_parsing(run)
            done_b += 1

    m = store.load_manifest()
    return {
        "run_dir": str(store.root),
        "run_id": m["run_id"],
        "research_completed_now": done_r,
        "research_resumed_existing": skipped_r,
        "parsing_batches_completed_now": done_b,
        "parsing_batches_resumed_existing": skipped_b,
        "stopped_at_cost_cap": stopped_budget,
        "total_cost_usd": m["total_cost_usd"],
        "total_completed_research": len(m["completed_research"]),
        "total_completed_parsing_batches": len(m["completed_parsing"]),
    }
