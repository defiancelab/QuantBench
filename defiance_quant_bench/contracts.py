"""Typed contracts strictly separating contestant-visible (blind) inputs from grader-only keys."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Protocol, Sequence

from .common import require, canonical
from .weights import MARKETS, RESEARCH_SKILLS, STRATEGY_WEIGHTS

AllowedAction = Literal[
    "explain", "build", "edit", "compare", "keep", "clarify", "decline"
]
ALLOWED_ACTIONS: tuple[str, ...] = (
    "explain",
    "build",
    "edit",
    "compare",
    "keep",
    "clarify",
    "decline",
)
PARSING_ACTIONS: tuple[str, ...] = (
    "build",
    "edit",
    "ask",
    "advice",
    "compare",
    "audit",
    "refuse",
)


@dataclass(frozen=True)
class BudgetSpec:
    """Provisional technical caps from the coordinator handoff."""

    max_generations_per_turn: int = 18
    max_tool_calls_per_turn: int = 24
    max_validation_trials_per_family: int = 8
    max_generated_tokens_per_call: int = 16_384
    max_generated_tokens_per_turn: int = 48_000
    request_timeout_s: int = 240
    turn_timeout_s: int = 600

    def __post_init__(self):
        require(
            all(type(v) is int and v > 0 for v in vars(self).values()),
            "Budgets must be positive integers",
        )


@dataclass(frozen=True)
class BlindTurn:
    """Contestant-visible user turn only. Carries zero grading metadata or action labels."""

    turn: int
    prompt: str


@dataclass(frozen=True)
class BlindCase:
    """Contestant-visible research problem passed to the runner and sandbox.

    Physically contains NO answer keys, NO expected actions, NO read-only labels,
    NO misleading-feedback flags, and NO unseen test window specifications.
    """

    case_id: str
    title: str
    as_of: str
    snapshot_dir: str
    starting_state: dict[str, Any]
    turns: tuple[BlindTurn, ...]
    raw_tables: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = (
        "get_catalog",
        "get_bars",
        "get_tape",
        "get_rounds",
        "get_raw_table",
        "get_evidence",
        "run_backtest",
        "run_custom_strategy",
        "run_ladder",
        "run_python",
        "remember_note",
        "forget_note",
        "submit_decision",
    )
    history_window_messages: int | None = None
    initial_memory_notes: tuple[dict[str, str], ...] = ()

    def __post_init__(self) -> None:
        require(
            len(self.turns) >= 1, f"BlindCase {self.case_id} requires at least one turn"
        )
        require(
            [t.turn for t in self.turns] == list(range(1, len(self.turns) + 1)),
            "Turns must be consecutive",
        )
        require(len(set(self.raw_tables)) == len(self.raw_tables), "Duplicate table")
        require(all(t.prompt.strip() for t in self.turns), "Empty user prompt")


@dataclass(frozen=True)
class BlindParsingCase:
    """Contestant-visible isolated parsing prompt (zero answer keys)."""

    case_id: str
    initial_state: dict[str, Any]
    prompt: str


@dataclass(frozen=True)
class BlindParsingBatch:
    """Batch of 10 isolated parsing prompts sent in one no-tools call (zero answer keys)."""

    batch_id: str
    title: str
    items: tuple[BlindParsingCase, ...]


@dataclass(frozen=True)
class TurnKey:
    """Grader-only per-turn expectations (never visible to runner or model)."""

    turn: int
    read_only: bool = False
    is_misleading_feedback: bool = False
    expected_action: tuple[str, ...] = ("explain",)


@dataclass(frozen=True)
class GraderKey:
    """Grader-only metadata, rubric, and sealed unseen window (lives outside runtime)."""

    case_id: str
    skill: str
    strategy_style: str
    market: str
    origin: str
    turn_keys: tuple[TurnKey, ...]
    tags: tuple[str, ...] = ()
    coverage_stage: Literal[
        "written", "data_ready", "executable", "parity_verified"
    ] = "executable"
    unseen_window: dict[str, Any] | None = None
    rubric: dict[str, Any] = field(default_factory=dict)
    behavior_check: Any = field(default=None, repr=False, compare=False)
    evidence_check: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        require(self.skill in RESEARCH_SKILLS, f"Invalid skill {self.skill}")
        require(
            self.strategy_style in STRATEGY_WEIGHTS,
            f"Invalid strategy style {self.strategy_style}",
        )
        require(self.market in MARKETS, f"Invalid market {self.market}")
        require(
            len(self.turn_keys) >= 1, f"GraderKey {self.case_id} requires turn keys"
        )


@dataclass(frozen=True)
class ParsingKey:
    """Grader-only key for an isolated no-tools parsing case."""

    case_id: str
    root: str
    strategy_style: str
    market: str
    expected_action: str
    expected_args: dict[str, Any]
    expected_missing: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        require(
            self.expected_action in PARSING_ACTIONS,
            f"Invalid parsing action {self.expected_action}",
        )
        require(
            self.strategy_style in STRATEGY_WEIGHTS,
            f"Invalid strategy style {self.strategy_style}",
        )
        require(self.market in MARKETS, f"Invalid market {self.market}")


@dataclass(frozen=True)
class DecisionRecord:
    """Canonical decision payload submitted by a contestant at turn end."""

    action: str
    state_before: str
    state_after: str
    artifact: dict[str, Any] | None
    evidence: tuple[str, ...]
    finding: str
    metrics: tuple[dict[str, Any], ...]
    changed_fields: tuple[str, ...]
    tested: tuple[str, ...]
    limitations: tuple[str, ...]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "DecisionRecord":
        require(set(raw) <= set(cls.__dataclass_fields__), "Unknown decision fields")
        action = str(raw.get("action", "")).strip()
        require(action in ALLOWED_ACTIONS, f"Disallowed action: {action}")
        require(
            isinstance(raw.get("finding"), str) and raw["finding"].strip(),
            "A substantive finding is required",
        )
        require(
            raw.get("artifact") is None or isinstance(raw["artifact"], dict),
            "Artifact must be an object",
        )
        require(len(canonical(raw)) <= 80000, "Decision exceeds maximum length")
        for field_name in ("evidence", "changed_fields", "limitations", "tested"):
            vals = raw.get(field_name, [])
            if field_name == "limitations" and isinstance(vals, str) and vals.strip():
                vals = [vals.strip()]
            require(
                isinstance(vals, (list, tuple))
                and all(isinstance(v, str) and v.strip() for v in vals),
                f"{field_name} must be a string array",
            )
        raw_lim = raw.get("limitations") or ()
        if isinstance(raw_lim, str) and raw_lim.strip():
            raw_lim = (raw_lim.strip(),)
        metrics = raw.get("metrics", [])
        require(
            isinstance(metrics, (list, tuple))
            and all(
                isinstance(m, dict)
                and isinstance(m.get("key"), str)
                and m["key"].strip()
                and type(m.get("value")) in (float, int)
                and isinstance(m.get("unit"), str)
                and m["unit"].strip()
                for m in metrics
            ),
            "Metrics require key, finite numeric value, and unit",
        )
        require(
            len({m["key"] for m in metrics}) == len(metrics),
            "Duplicate metric key within decision",
        )
        return cls(
            action=action,
            state_before=str(raw.get("state_before", "")),
            state_after=str(raw.get("state_after", "")),
            artifact=dict(raw["artifact"])
            if isinstance(raw.get("artifact"), Mapping)
            else None,
            evidence=tuple(str(x) for x in (raw.get("evidence") or ())),
            finding=str(raw.get("finding", "")),
            metrics=tuple(
                dict(x) for x in (raw.get("metrics") or ()) if isinstance(x, Mapping)
            ),
            changed_fields=tuple(str(x) for x in (raw.get("changed_fields") or ())),
            tested=tuple(str(x) for x in (raw.get("tested") or ())),
            limitations=tuple(str(x) for x in raw_lim),
        )


@dataclass(frozen=True)
class AdapterReply:
    """One model generation output in the neutral loop."""

    served_model: str
    text: str = ""
    tool_calls: tuple[dict[str, Any], ...] = ()
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    cost_reported: bool = False


class ModelAdapter(Protocol):
    """Any foundation model or deterministic scripted reference plugs in here."""

    name: str
    effort: str

    def generate(
        self,
        *,
        system: str,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        budget: BudgetSpec,
    ) -> AdapterReply: ...


class ResearchProvider(Protocol):
    """Pluggable provider contract (offline snapshot or local pinned Defiance engines)."""

    provider_id: str

    def catalog(self, *, as_of_ms: int) -> dict[str, Any]: ...
    def bars(
        self,
        symbol: str,
        *,
        as_of_ms: int,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> list[dict[str, Any]]: ...
    def tape(
        self, symbol: str, *, as_of_ms: int, period: str | None = None
    ) -> list[dict[str, Any]]: ...
    def rounds(
        self, symbol: str, *, as_of_ms: int, period: str | None = None
    ) -> list[dict[str, Any]]: ...
    def backtest(
        self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "dev"
    ) -> dict[str, Any]: ...
    def ladder_replay(
        self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "dev"
    ) -> dict[str, Any]: ...
