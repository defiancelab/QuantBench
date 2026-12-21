# Defiance Quant Bench

Give foundation models the same trader requests, research tools, dated evidence and opportunity to revise a strategy. Score what they actually tested, which constraints survived the edits and how the locked strategy performed on later history.

**Edition 1 is an operator pilot.** The [dataset](https://github.com/defiancelab/quant-bench/releases/tag/ed1-pilot.1) and evaluator live in a private repository. Run the benchmark here with an independent controller. Keep the archive, source checkout, reference answers and scores out of the contestant's workspace.

| Panel | Coverage | Evaluation |
| --- | --- | --- |
| Research | 70 families, 110 turns, nine markets | Ten checks per family. 39 families also have a held-out performance objective. |
| Parsing | 100 requests in ten independent batches | Exact action, arguments and missing information under the stated schema |
| Supplement | One three-turn Polymarket task, 288 BTC and ETH five-minute markets | Recorded quotes, settlement-aware accounting, execution delay and a sealed comparison. Scored separately. |

Of the 70 families, 39 use market observations without scenario inputs, 29 use simulated scenarios in whole or part, and two test conversational memory. The 39 forward evaluations overlap those groups. Nine include some simulated inputs. [Coverage](docs/COVERAGE.md) identifies the groups. Controls test the measuring system. They do not establish a model ranking.

## Run the full panel from a clone

A checkout of `main` includes the [market files](snapshots/ed1_verified/), [recorded books](snapshots/rolling-books/), [Lighter and Binance tapes](snapshots/replay-v2/flow/) and the [two pinned replay modules](snapshots/replay-v2/engines/). It needs no sibling repository, extra data download, Git LFS or exchange credentials. The separate archive below is an alternative for data-only use.

[Download the 57 MiB archive](https://github.com/defiancelab/quant-bench/releases/download/ed1-pilot.1/quant-bench-ed1-data.tar.gz) · [Checksums](data/SHA256SUMS) · [Data inventory](data/README.md) · [Provenance and limitations](docs/INTEGRITY.md)

For an authenticated checkout use the GitHub CLI, Python 3.12 and a local Docker daemon. Run these commands at the repository root. They make no paid model calls.

```sh
gh repo clone defiancelab/quant-bench
cd quant-bench
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --no-deps --require-hashes --only-binary=:all: -r requirements-operator.lock
python3 scripts/edition.py verify
docker build -t defiance-quant-bench-python:local-v2 sandbox
python3 scripts/edition.py engines
python3 -B -m defiance_quant_bench.cli preflight --preset all
```

After installing the operator dependencies and building the Docker image, run the full offline checks. No Dee service plans, repairs or judges a submission. The optional `portable` subset excludes one native-replay case. Only the full panel can receive a headline.

```sh
python3 scripts/audit_inputs.py
DQB_STRICT_CONTROLS=1 python3 -B -m unittest discover -s tests -v
```

For a [complete offline rehearsal](docs/RUNNING.md#rehearse-the-full-controller-offline), run `python3 scripts/verify_operator.py runs/controls-1` in a fresh output directory. It verifies the saved submissions, resume behavior, scoring and model comparison without a provider key.

## Run a pilot

A dry run lists the panel and does not contact the provider. See [Running](docs/RUNNING.md) before enabling any model calls. The parsing-only panel works without a market download. Use `pm-books` to test the extra prediction-market task.

```sh
python3 -B -m defiance_quant_bench.cli run --provider openrouter --model "$MODEL_ID" --preset pilot20
```

The default headline assigns 40% to building, 25% to iteration, 15% to diagnosis, 12% to parsing and 8% to grounding. Eligible research tasks combine 75% process and 25% measured performance. Reference returns, risk, costs, execution evidence, decisions and raw grades are retained for offline analysis. [Methodology](docs/METHODOLOGY.md) explains score eligibility, exposure constraints, alternatives and caveats.

## Operator references

- [Exact questions](docs/QUESTIONS.md) and [coverage matrix](docs/COVERAGE.md)
- [CLI, budgets, isolation and reweighting](docs/RUNNING.md)
- [Paired model comparisons and market sensitivity](docs/RUNNING.md#check-whether-a-lead-depends-on-the-question-mix)
- [Integrity checks, capture procedure and known limitations](docs/INTEGRITY.md)
- [Scoring and methodology](docs/METHODOLOGY.md)
- [Code license](LICENSE). Market data and the private native replay modules have separate terms. No public redistribution rights are granted by this repository.
