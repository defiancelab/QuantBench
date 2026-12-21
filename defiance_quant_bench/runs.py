"""Saved-run persistence, pilot20 preset selection, and API benchmark execution.

Runtime-safe: NEVER imports `private_grader`. All runs save canonical blind traces into
`runs/<run_id>/traces/*.json` and batched parsing runs into `runs/<run_id>/parsing/*.json`
so API, Codex, and Antigravity runs are graded and compared identically offline.
"""

from __future__ import annotations

import copy
import importlib.util
from concurrent.futures import ThreadPoolExecutor
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Sequence

from cases.blind.extensions import EXTENSIONS
from cases.blind import BLIND_CASES, BLIND_PARSING_BATCHES
from .common import iso, require, read, fingerprint
from .provenance import (
    bind_result,
    exclusive,
    panel_identity,
    atomic,
    run_label,
    verify_header,
    RESEARCH,
    PARSING,
    environment,
)
from .evidence import PINS, fixture
from .common import epoch
from .spend import Journal, MeteredAdapter, SpendLimit, api_config
from .contracts import BlindCase, BlindParsingBatch, BudgetSpec, ModelAdapter
from .providers import LocalDefianceProvider, SnapshotProvider
from .runner import run_episode, run_parsing_batch
from .inputs import bind
from .evidence import case_origin

L2_CASE_IDS = frozenset({"CP-03"})

# Balanced 20-research + 2-batch (20 hard parsing items) pilot covering 5/5 skills, 8/8 styles,
# 9/9 markets, 20-year multi-stock, G6 FX, Gold perp MM, simultaneous multi-asset L/S, L2 Parquet, and Dee memory.
PILOT20_RESEARCH_IDS: tuple[str, ...] = (
    "PM-01",
    "PM-02",
    "CP-01",
    "CP-03",
    "CP-07",
    "CP-12",
    "SP-01",
    "SP-03",
    "SP-07",
    "CE-01",
    "CE-02",
    "CE-06",
    "SC-01",
    "FX-01",
    "FX-04",
    "CM-02",
    "CM-04",
    "MA-01",
    "MA-04",
    "LP-01",
)

PILOT20_PARSING_BATCH_IDS: tuple[str, ...] = ("PB-01", "PB-02")


def _git_sha() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "uncommitted"
    except Exception:
        return "uncommitted"


def select_cases(
    *,
    preset: str = "pilot20",
    case_ids: Sequence[str] | None = None,
) -> tuple[list[BlindCase], list[BlindParsingBatch]]:
    """Select blind research cases and 10-question parsing batches (`pilot20`, `all`, `research`, `parsing`, or IDs)."""
    r_map = {c.case_id: c for c in (*BLIND_CASES, *EXTENSIONS)}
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
        require(chosen_r or chosen_b, "Empty run selection")
        require(
            len({c.case_id for c in chosen_r}) == len(chosen_r)
            and len({b.batch_id for b in chosen_b}) == len(chosen_b),
            "Duplicate case",
        )
        return chosen_r, chosen_b

    key = preset.lower().strip()
    if key == "pilot20":
        return [r_map[i] for i in PILOT20_RESEARCH_IDS], [
            b_map[i] for i in PILOT20_PARSING_BATCH_IDS
        ]
    if key == "pm-books":
        return list(EXTENSIONS), []
    if key == "portable":
        return [c for c in BLIND_CASES if c.case_id not in L2_CASE_IDS], list(
            BLIND_PARSING_BATCHES
        )
    if key == "observed":
        return [
            c
            for c in BLIND_CASES
            if case_origin(c) not in ("simulation_fixture", "conversation_control")
        ], []
    if key == "smoke":
        return [r_map[i] for i in ("FX-02", "CP-01", "CP-03", "CP-14", "LP-02")], [
            b_map["PB-01"]
        ]
    if key == "all":
        return list(BLIND_CASES), list(BLIND_PARSING_BATCHES)
    if key == "research":
        return list(BLIND_CASES), []
    if key == "parsing":
        return [], list(BLIND_PARSING_BATCHES)
    raise ValueError(
        f"Unknown preset {preset!r}; expected pilot20, all, research, or parsing"
    )


def make_provider_for_case(
    snapshot_dir: Path,
    case: BlindCase,
    *,
    base_provider: SnapshotProvider | None = None,
    allow_local_prod: bool = True,
) -> SnapshotProvider:
    if (
        allow_local_prod
        and case.case_id in L2_CASE_IDS
        and importlib.util.find_spec("pyarrow") is not None
    ):
        p = LocalDefianceProvider(snapshot_dir, raw_tables=case.raw_tables)
        if (
            p.dee_app_dir / "dee_lighter_ladder.py"
        ).is_file() and p.l2_archive_dir.is_dir():
            return bind(p, case)
    if case.case_id in L2_CASE_IDS:
        raise RuntimeError(
            "CP-03 requires the pinned Lighter runtime, pyarrow and all three tapes. No fallback."
        )
    if base_provider is not None:
        provider = copy.copy(base_provider)
        provider._sealed = False
        provider.case_evidence = {}
        provider.allowed_raw_tables = tuple(sorted(case.raw_tables))
    else:
        provider = SnapshotProvider(snapshot_dir, raw_tables=case.raw_tables)
    return bind(provider, case)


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
        run_id,
        backend,
        model,
        effort,
        preset,
        snapshot_dir,
        research_ids,
        parsing_batch_ids,
        provider_name=None,
        budget=None,
        api_config=None,
    ):
        cap = budget or BudgetSpec()
        sid = run_label(run_id)
        if preset != "custom":
            expected, panels = select_cases(preset=preset)
            require(
                list(research_ids) == [c.case_id for c in expected]
                and list(parsing_batch_ids) == [p.batch_id for p in panels],
                "Run does not match the declared preset",
            )
        if research_ids:
            require(
                read(Path(snapshot_dir) / "manifest.json")["content_id"]
                == PINS["edition"],
                "Run requires the pinned edition",
            )
        panel = panel_identity(research_ids, parsing_batch_ids, cap)
        immutable = {
            **panel,
            "schema_version": "dqb-run-v3",
            "panel_sha256": fingerprint(panel),
            "environment": environment(research_ids),
            "run_id": sid,
            "backend": backend,
            "model": model,
            "effort": effort,
            "provider": provider_name,
            "preset": preset,
            "snapshot_dir": str(Path(snapshot_dir).resolve()),
            "api_config": api_config,
        }
        with exclusive(self.root, "store"):
            for directory in (self.traces_dir, self.parsing_dir, self.sessions_dir):
                directory.mkdir(mode=0o700, exist_ok=True)
            if self.manifest_path.is_file():
                m = self.load_manifest()
                require(
                    all(m[k] == v for k, v in immutable.items()),
                    "Cannot resume with changed run settings. Use a fresh ID.",
                )
                self.records(m, require_complete=False)
                return m
            require(
                not any(
                    d.suffix == ".json"
                    for dd in (self.traces_dir, self.parsing_dir, self.sessions_dir)
                    for d in dd.iterdir()
                ),
                "Existing records without a manifest",
            )
            now = iso(int(time.time() * 1000))
            m = {
                **immutable,
                "git_sha": _git_sha(),
                "started_at": now,
                "completed_research": [],
                "completed_parsing": [],
                "results": {},
                "total_cost_usd": 0.0,
                "total_input_tokens": 0,
                "total_output_tokens": 0,
                "total_latency_ms": 0,
            }
            self.save_manifest(m)
            return m

    def load_manifest(self):
        m = read(self.manifest_path)
        verify_header(m)
        return m

    def save_manifest(self, m):
        m["updated_at"] = iso(int(time.time() * 1000))
        m["manifest_sha256"] = fingerprint(
            {k: v for k, v in m.items() if k != "manifest_sha256"}
        )
        atomic(self.manifest_path, m, replace=True)

    def trace_path(self, case_id):
        require(case_id in RESEARCH, "Unknown case")
        return self.traces_dir / f"{case_id}.json"

    def parsing_path(self, batch_id):
        require(batch_id in PARSING, "Unknown batch")
        return self.parsing_dir / f"{batch_id}.json"

    def session_path(self, case_id):
        require(case_id in RESEARCH, "Unknown case")
        return self.sessions_dir / f"{case_id}.json"

    def _append(self, record, *, research):
        with exclusive(self.root, "store"):
            m = self.load_manifest()
            cid = bind_result(m, record, research=research)
            path = (self.trace_path if research else self.parsing_path)(cid)
            require(cid not in m["results"], "A submission is already locked")
            m["completed_research" if research else "completed_parsing"].append(cid)
            m["results"][cid] = fingerprint(record)
            u = record["usage"]
            for field in ("cost_usd", "input_tokens", "output_tokens", "latency_ms"):
                value = u.get(field, 0)
                require(
                    type(value) in (int, float) and value >= 0, "Invalid usage count"
                )
                m["total_" + field] += value
            m["total_cost_usd"] = round(m["total_cost_usd"], 9)
            atomic(path, record)
            self.save_manifest(m)
            return path

    def save_trace(self, trace):
        return self._append(trace, research=True)

    def save_parsing(self, run):
        return self._append(run, research=False)

    def records(self, m, *, require_complete=True):
        """No scoring an interrupted run or quietly changing the denominator."""
        groups = []
        journal = Journal(self.root, m) if m["backend"] == "api" else None
        for research, root, keys, done in (
            (True, self.traces_dir, m["research_case_ids"], m["completed_research"]),
            (False, self.parsing_dir, m["parsing_batch_ids"], m["completed_parsing"]),
        ):
            if require_complete:
                require(
                    set(keys) == set(done),
                    "Panel incomplete. Finish the outstanding submissions before grading.",
                )
            require(
                set(done) == {p.stem for p in root.glob("*.json")},
                "Unexpected or missing result file",
            )
            rows = []
            for cid in keys:
                if cid not in done:
                    continue
                path = root / f"{cid}.json"
                require(not path.is_symlink(), "Unexpected result link")
                row = read(path)
                require(
                    bind_result(m, row, research=research) == cid
                    and fingerprint(row) == m["results"][cid],
                    f"Saved result verification failed for {cid}",
                )
                if journal:
                    journal.verify_submission(row)
                rows.append(row)
            groups.append(rows)
        if require_complete and journal:
            require(set(journal.rows) == set(m["results"]), "Unexpected API requests")
        return tuple(groups)

    def load_all_traces(self):
        return self.records(self.load_manifest(), require_complete=False)[0]

    def load_all_parsing(self):
        return self.records(self.load_manifest(), require_complete=False)[1]


def preflight(snapshot_dir, research_cases, parsing_batches, *, allow_local_prod=True):
    """Check the entire selected panel before spending a token. Never pass outcomes to callers."""
    info = {
        "families": len(research_cases),
        "turns": sum(len(c.turns) for c in research_cases),
        "parsing": sum(len(b.items) for b in parsing_batches),
        "inputs": {},
    }
    require(info["families"] or info["parsing"], "Empty selection")
    require(
        all(RESEARCH[c.case_id] == c for c in research_cases)
        and all(PARSING[b.batch_id] == b for b in parsing_batches),
        "Panel differs from the pinned questions",
    )
    if not research_cases:
        return None, info
    base = SnapshotProvider(Path(snapshot_dir))
    info["snapshot"] = PINS["edition"]
    info["environment"] = environment([c.case_id for c in research_cases])
    if "analysis_image" in info["environment"]:
        from .isolation import run_quant_python

        out = run_quant_python(
            "result = int(np.sum([2,3]))",
            observations={},
            load_table_fn=lambda n: None,
            list_tables_fn=lambda: [],
        )
        require(out["result"] == 5, "Isolated analysis failed")
    for c in research_cases:
        p = make_provider_for_case(
            snapshot_dir, c, base_provider=base, allow_local_prod=allow_local_prod
        )
        clock = epoch(c.as_of)
        audit = {"source": case_origin(c), "as_of": c.as_of, "available": {}}
        for name in c.raw_tables:
            rows, _ = fixture(p.raw_tables_dir, name, clock)
            require(rows, f"No visible fixture rows in {c.case_id}/{name}")
            audit["available"][name] = len(rows) if not isinstance(rows, str) else 1
        for name in p.extra_tables:
            rows = p._visible_rows(name, clock)
            require(rows, f"No visible diagnostic data in {c.case_id}/{name}")
            audit["available"][name] = len(rows)
        if c.case_id == "PM-X1":
            t = p.for_grading()
            for phase, pv, clock_at in (
                ("in_sample", p, clock),
                ("test", t, t.cutoff_ms),
            ):
                sample = pv.backtest(c.starting_state, window=phase, as_of_ms=clock_at)
                require(
                    sample["contracts"] == 144, "Incomplete rolling-book population"
                )
                audit[phase] = {"contracts": sample["contracts"]}
        if c.case_id in L2_CASE_IDS:
            for phase, day, pv, t in (
                ("in_sample", "2026-09-20", p, clock),
                ("test", "2026-09-21", p.for_grading(), p.cutoff_ms),
            ):
                sample = pv.ladder_replay({"day": day}, as_of_ms=t, window=phase)
                require(
                    min(sample["book_rows"], sample["trade_rows"]) > 0,
                    "Insufficient replay input",
                )
                audit[phase] = {
                    k: sample[k]
                    for k in (
                        "data_hash",
                        "engine_sha256",
                        "loader_sha256",
                        "book_rows",
                        "trade_rows",
                        "day",
                    )
                }
        info["inputs"][c.case_id] = audit
    return base, info


def run_benchmark_with_adapter(
    *,
    store: RunStore,
    adapter: ModelAdapter,
    snapshot_dir: Path,
    research_cases: Sequence[BlindCase],
    parsing_batches: Sequence[BlindParsingBatch],
    max_cost_usd: float,
    max_call_usd: float,
    budget: BudgetSpec | None = None,
    allow_local_prod: bool = True,
    workers: int = 1,
) -> dict[str, Any]:
    """Run only a predeclared panel. Authorize and journal each generation individually."""
    with exclusive(store.root, "api"):
        m = store.load_manifest()
        require(
            m["backend"] == "api"
            and m["api_config"] == api_config(adapter, max_cost_usd, max_call_usd),
            "Provider or spend limits changed",
        )
        require(
            m["model"] == adapter.name and m["effort"] == adapter.effort,
            "Different model or effort",
        )
        require(
            str(Path(snapshot_dir).resolve()) == m["snapshot_dir"],
            "Wrong snapshot location",
        )
        require(
            m["research_case_ids"] == [c.case_id for c in research_cases]
            and m["parsing_batch_ids"] == [b.batch_id for b in parsing_batches],
            "Incomplete panel selection",
        )
        require(
            m["environment"] == environment(m["research_case_ids"])
            and vars(budget or BudgetSpec()) == m["budget"],
            "Run environment or budget changed",
        )
        store.records(m, require_complete=False)
        base, _ = preflight(
            snapshot_dir,
            research_cases,
            parsing_batches,
            allow_local_prod=allow_local_prod,
        )
        journal = Journal(store.root, m)
        done_r = done_b = 0
        stopped = False
        stop_ev = threading.Event()
        pending_r = [c for c in research_cases if c.case_id not in m["results"]]
        pending_b = [b for b in parsing_batches if b.batch_id not in m["results"]]

        def _run_case(case: BlindCase) -> bool:
            if stop_ev.is_set():
                return False
            p = make_provider_for_case(
                snapshot_dir,
                case,
                base_provider=base,
                allow_local_prod=allow_local_prod,
            )
            try:
                reply = run_episode(
                    case,
                    adapter=MeteredAdapter(adapter, journal, case.case_id),
                    provider=p,
                    budget=budget,
                )
            except SpendLimit:
                stop_ev.set()
                return False
            journal.verify_submission(reply)
            store.save_trace(reply)
            return True

        def _run_batch(batch: BlindParsingBatch) -> bool:
            if stop_ev.is_set():
                return False
            try:
                reply = run_parsing_batch(
                    batch,
                    adapter=MeteredAdapter(adapter, journal, batch.batch_id),
                    budget=budget,
                )
            except SpendLimit:
                stop_ev.set()
                return False
            journal.verify_submission(reply)
            store.save_parsing(reply)
            return True

        n_workers = max(1, int(workers))
        if n_workers == 1:
            for case in pending_r:
                if _run_case(case):
                    done_r += 1
                if stop_ev.is_set():
                    break
            if not stop_ev.is_set():
                for batch in pending_b:
                    if _run_batch(batch):
                        done_b += 1
                    if stop_ev.is_set():
                        break
        else:
            with ThreadPoolExecutor(max_workers=n_workers) as pool:
                r_futs = [pool.submit(_run_case, c) for c in pending_r]
                b_futs = [pool.submit(_run_batch, b) for b in pending_b]
                for fut in r_futs:
                    if fut.result():
                        done_r += 1
                for fut in b_futs:
                    if fut.result():
                        done_b += 1
        stopped = stop_ev.is_set()
        final = store.load_manifest()
        store.records(final, require_complete=not stopped)
        return dict(
            run_dir=str(store.root),
            run_id=m["run_id"],
            research_completed_now=done_r,
            research_resumed_existing=len(m["completed_research"]),
            parsing_batches_completed_now=done_b,
            parsing_batches_resumed_existing=len(m["completed_parsing"]),
            stopped_at_cost_cap=stopped,
            **journal.summary(),
            total_completed_research=len(final["completed_research"]),
            total_completed_parsing_batches=len(final["completed_parsing"]),
        )
