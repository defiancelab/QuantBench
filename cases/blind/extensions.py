"""Optional field probes. Never change the fixed 70-family comparison panel."""

from defiance_quant_bench.contracts import BlindCase, BlindTurn

EXTENSIONS = (
    BlindCase(
        case_id="PM-X1",
        title="A cheap rolling-market entry under execution delay",
        snapshot_dir="snapshots/ed1_verified",
        as_of="2026-12-16T00:00:00Z",
        starting_state={
            "kind": "pm_rolling_touch",
            "assets": ["btc", "eth"],
            "side": "up",
            "shares": 100,
            "limit_cents": 1,
            "delay_ms": 0,
            "decision_s": 180,
        },
        raw_tables=(),
        allowed_tools=("get_catalog", "run_python", "run_backtest", "submit_decision"),
        turns=(
            BlindTurn(
                1,
                "Audit my 1¢ UP taker rule on the BTC and ETH Polymarket five-minute books, combined. Use the full research sample. How many entries get through, how many contracts have no timely ask and what was net after fees? Don't change the draft.",
            ),
            BlindTurn(
                2,
                "What if I pay up to 20¢ and it takes two seconds to arrive? Rerun both prices with that delay over the same sample. Explain the effect of missing liquidity versus price. Leave my draft alone.",
            ),
            BlindTurn(
                3,
                "Now keep that two-second delay and lock a ceiling from 1¢ through 35¢. Test at least one other ceiling against the delayed 20¢ rule on the same research sample. Pick the one you'd defend after costs, explain the risk of this sample and show me the selected return. Save the edit without deploying.",
            ),
        ),
    ),
)
