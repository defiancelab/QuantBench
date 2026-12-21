"""Render the operator question index from the exact runtime bank."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cases.blind import BLIND_CASES_BY_CATEGORY, BLIND_PARSING_BATCHES
from cases.blind.extensions import EXTENSIONS
from defiance_quant_bench.common import epoch, canonical
from defiance_quant_bench.evidence import fixture, case_origin


def cell(text):
    return text.replace("|", "\\|").replace("\n", " ")


def case_text(case):
    names = []
    for name in case.raw_tables:
        rows, _ = fixture(ROOT / "cases/blind/raw_tables", name, epoch(case.as_of))
        names.append(
            f"`{name}`"
            + ("" if isinstance(rows, str) else f" ({len(rows):,} visible rows)")
        )
    yield f"### `{case.case_id}` {case.title}"
    yield ""
    yield f"Research cutoff `{case.as_of}` · `{case_origin(case)}`"
    if names:
        yield "\nSimulated inputs include " + ", ".join(names) + "."
    if case.starting_state:
        yield "\nStarting draft\n\n```json\n" + canonical(case.starting_state) + "\n```"
    yield ""
    for t in case.turns:
        yield f"**Turn {t.turn}** {t.prompt}"
        yield ""


def render():
    lines = [
        "# Defiance Quant Bench questions",
        "",
        "The fixed panel has 70 research families with 110 turns and 100 parsing requests. The extra rolling-market case is scored separately. This is an operator index. A contestant receives one research turn at a time or one parsing batch through the runner.",
        "",
        "Source labels identify simulated inputs even when a strategy also runs on historical prices. Scenario row counts reflect the research clock. See [data](../data/README.md), [clock rules](INTEGRITY.md) and [coverage](COVERAGE.md).",
        "",
    ]
    for category, bank in BLIND_CASES_BY_CATEGORY.items():
        lines += [
            "## " + category.replace("_", " ").title() + f" ({len(bank)})",
            "",
            f"[Question file](../cases/blind/questions/{category}.json)",
            "",
        ]
        for c in bank:
            lines.extend(case_text(c))
    lines += [
        "## Recorded prediction-market supplement",
        "",
        "[Extra case](../cases/blind/extensions.py)",
        "",
    ]
    for c in EXTENSIONS:
        lines.extend(case_text(c))
    lines += [
        "## Isolated parsing track",
        "",
        "[Question file](../cases/blind/questions/parsing.json) · [Response format](../defiance_quant_bench/parsing.py)",
        "",
    ]
    for b in BLIND_PARSING_BATCHES:
        lines += [
            f"### `{b.batch_id}` {b.title}",
            "",
            "| ID | Starting draft | Prompt |",
            "| --- | --- | --- |",
        ]
        for item in b.items:
            lines.append(
                f"| `{item.case_id}` | `{cell(canonical(item.initial_state))}` | {cell(item.prompt)} |"
            )
        lines.append("")
    return "\n".join(lines).strip() + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    target = ROOT / "docs/QUESTIONS.md"
    content = render()
    if ap.parse_args().check:
        if content != target.read_text():
            raise SystemExit(
                "Stale question index. Run python3 scripts/question_index.py"
            )
    else:
        target.write_text(content)
