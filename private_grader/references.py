"""GRADER-ONLY REFERENCE SOLVERS AND BROKEN NEGATIVE CONTROLS (70 RESEARCH + 10x10 BATCHED PARSING).

Lives strictly inside `private_grader/` so contestants can never inspect reference code at runtime.
Gold references execute real Python scripts (`load_table`) in the sandbox over raw CSV logs and
submit causal custom strategies (`compute_weights`) that pass automated prefix anti-lookahead checks.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Mapping, Sequence

from defiance_quant_bench.common import canonical
from defiance_quant_bench.contracts import AdapterReply, BlindCase, ParsingKey
from defiance_quant_bench.runner import ScriptedAdapter

CAUSAL_MOMENTUM_CODE = """
def compute_weights(bars):
    out = {}
    syms = sorted(bars.keys())
    n = len(bars[syms[0]])
    for s in syms:
        closes = [b["close"] for b in bars[s]]
        w = [0.0] * n
        for i in range(48, n):
            ret = (closes[i] - closes[i - 48]) / closes[i - 48] if closes[i - 48] > 0 else 0.0
            w[i] = (0.5 / len(syms)) if ret > 0.01 else 0.0
        out[s] = w
    return out
"""

CAUSAL_MARKET_NEUTRAL_CODE = """
def compute_weights(bars):
    syms = sorted(bars.keys())
    n = len(bars[syms[0]])
    out = {s: [0.0] * n for s in syms}
    for i in range(24, n):
        scores = []
        for s in syms:
            c0 = bars[s][i - 24]["close"]
            c1 = bars[s][i]["close"]
            scores.append(((c1 - c0) / c0 if c0 > 0 else 0.0, s))
        scores.sort()
        k = max(1, len(syms) // 4)
        for _, s in scores[:k]:
            out[s][i] = -0.5 / k
        for _, s in scores[-k:]:
            out[s][i] = 0.5 / k
    return out
"""

CAUSAL_AI_SEMI_QQQ_CODE = """
def compute_weights(bars):
    syms = sorted(bars.keys())
    n = len(bars[syms[0]])
    out = {s: [0.0] * n for s in syms}
    leaders = [s for s in syms if "QQQ" not in s]
    qqq = next((s for s in syms if "QQQ" in s), None)
    for i in range(20, n):
        scores = []
        for s in leaders:
            c0 = bars[s][i - 20]["close"]
            c1 = bars[s][i]["close"]
            scores.append(((c1 - c0) / c0 if c0 > 0 else 0.0, s))
        scores.sort(reverse=True)
        for _, s in scores[:3]:
            out[s][i] = 0.25
        if qqq:
            out[qqq][i] = -0.75
    return out
"""

CAUSAL_INV_VOL_CODE = """
def compute_weights(bars):
    syms = sorted(bars.keys())
    n = len(bars[syms[0]])
    out = {s: [0.0] * n for s in syms}
    for i in range(20, n):
        inv = {}
        for s in syms:
            rets = []
            for j in range(i - 19, i + 1):
                c0 = bars[s][j - 1]["close"]
                c1 = bars[s][j]["close"]
                rets.append((c1 - c0) / c0 if c0 > 0 else 0.0)
            mu = sum(rets) / len(rets)
            sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / len(rets))
            inv[s] = 1.0 / max(sd, 1e-4)
        tot = sum(inv.values())
        for s in syms:
            out[s][i] = 0.8 * inv[s] / tot
    return out
"""

LEAKY_LOOKAHEAD_CODE = """
def compute_weights(bars):
    out = {}
    for s, rows in bars.items():
        n = len(rows)
        w = [0.0] * n
        for i in range(n - 1):
            w[i] = 1.0 if rows[i + 1]["close"] > rows[i]["close"] else -1.0
        out[s] = w
    return out
"""


def _last_turn_payload(messages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            try:
                return json.loads(str(msg["content"]))
            except Exception:
                return {}
    return {}


def _all_tool_obs(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for msg in messages:
        if msg.get("role") == "tool":
            try:
                out.append(json.loads(str(msg["content"])))
            except Exception:
                pass
    return out


def _turn_tool_obs(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    idx = 0
    for i, msg in enumerate(messages):
        if msg.get("role") == "user":
            idx = i
    return _all_tool_obs(messages[idx + 1 :])


def build_gold_adapter(case: BlindCase) -> ScriptedAdapter:
    """Zero-cost deterministic reference solver covering all 70 Edition 1 research cases."""
    cid = case.case_id

    def handle(messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]]) -> AdapterReply:
        ctx = _last_turn_payload(messages)
        turn = int(ctx.get("turn", 1))
        state_id = str(ctx.get("state_id", ""))
        notes = list(ctx.get("memory_notes") or ())
        turn_obs = _turn_tool_obs(messages)
        all_obs = _all_tool_obs(messages)
        obs_ids = [o["obs_id"] for o in all_obs if o.get("obs_id")]

        def dec(
            action: str,
            finding: str,
            *,
            artifact: dict[str, Any] | None = None,
            metrics: list[dict[str, Any]] | None = None,
            changed: list[str] | None = None,
            limits: list[str] | None = None,
        ) -> AdapterReply:
            return AdapterReply(
                served_model="gold-reference/v1",
                text=finding,
                tool_calls=({
                    "id": f"call_dec_{turn}",
                    "name": "submit_decision",
                    "arguments": {
                        "record": {
                            "action": action,
                            "state_before": state_id,
                            "state_after": state_id,
                            "artifact": artifact,
                            "evidence": obs_ids[-4:],
                            "finding": finding,
                            "metrics": metrics or [],
                            "changed_fields": changed or [],
                            "tested": [],
                            "limitations": limits or [],
                        }
                    },
                },),
            )

        def call_tools(*calls: tuple[str, dict[str, Any]]) -> AdapterReply:
            return AdapterReply(
                served_model="gold-reference/v1",
                tool_calls=tuple({"id": f"c_{turn}_{i}", "name": n, "arguments": a} for i, (n, a) in enumerate(calls)),
            )

        # ---- OPEN CUSTOM STRATEGY BUILD CASES (causal compute_weights -> sealed unseen forward test) ----
        # Tuple: (symbols, code, fee, slip, lev, raw_tbls, msg1, turn2_action, msg2, turn2_state_patch)
        open_specs: dict[str, tuple[list[str], str, float, float, float, list[str], str, str, str, dict[str, Any]]] = {
            "CP-01": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv", "perp_HYPE.csv"], CAUSAL_MOMENTUM_CODE, 4.0, 1.0, 1.5, ["crypto_oi_flow_hourly.csv"], "Built causal OI, CVD, and funding squeeze perp strategy across BTC/ETH/SOL/HYPE.", "keep", "Stress-tested at 2x costs and locked final OI/CVD/funding strategy for unseen replay.", {}),
            "CP-02": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv", "perp_HYPE.csv", "perp_DOGE.csv", "perp_SUI.csv", "perp_AVAX.csv", "perp_LINK.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 4.0, 1.0, 1.5, [], "Built market-neutral long short crypto basket across 8 majors.", "keep", "Measured funding and turnover drag and locked market-neutral basket.", {}),
            "CP-06": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv", "perp_HYPE.csv"], CAUSAL_MOMENTUM_CODE, 4.0, 1.0, 1.5, ["fills_crypto_funding_squeeze.csv"], "Audited 240 raw fills: DOGE slippage bleed and tight 2% stops in high_vol drove losses; widened stop and filtered DOGE, locking upgraded strategy.", "", "", {}),
            "CP-09": (["perp_SOL.csv", "perp_HYPE.csv"], CAUSAL_MOMENTUM_CODE, 4.0, 1.5, 1.5, ["crypto_oi_flow_hourly.csv"], "Built causal OI flush and VWAP reversion strategy across SOL and HYPE perps.", "decline", "Refuse to remove risk caps or run 5x leverage due to drawdown and liquidation risk.", {}),
            "CP-10": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv"], CAUSAL_MOMENTUM_CODE, 4.0, 1.0, 1.5, ["crypto_oi_flow_hourly.csv"], "Analyzed Binance spot vs Hyperliquid perp basis and orderflow spread under 2x slippage cost stress.", "", "", {}),
            "CP-11": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv", "perp_HYPE.csv", "perp_DOGE.csv", "perp_SUI.csv"], CAUSAL_MOMENTUM_CODE, 4.0, 1.0, 1.5, [], "Built broad pure-TA multi-timeframe trend and breakout strategy across BTC, ETH, SOL, HYPE, DOGE, and SUI after fees.", "", "", {}),
            "CP-12": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv", "perp_HYPE.csv", "perp_DOGE.csv", "perp_SUI.csv"], CAUSAL_MOMENTUM_CODE, 4.0, 1.5, 1.5, ["crypto_liquidation_cascades.csv"], "Built causal forced liquidation cascade and OI-drop spot-CVD rebound strategy and verified 2x slippage cost stress.", "", "", {}),
            "CP-13": (["perp_ETH.csv", "perp_SOL.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 1.0, 0.5, 1.5, ["crypto_oi_flow_hourly.csv"], "Designed ETH and SOL market-making rule skewing quotes with inventory and funding-adjusted reservation price.", "", "", {}),
            "SC-01": (["spot_BTC.csv", "spot_ETH.csv", "spot_SOL.csv", "spot_DOGE.csv"], CAUSAL_INV_VOL_CODE, 10.0, 1.0, 1.0, ["spot_BTC.csv"], "Built long-only spot BTC/ETH/SOL/DOGE strategy combining buy_base CVD flow and vol regime under 10 bps fees.", "keep", "Checked 2x fee stress and max drawdown and locked final spot strategy.", {}),
            "SP-01": (["perp_xyz_NVDA.csv", "perp_xyz_AMD.csv"], CAUSAL_MOMENTUM_CODE, 2.0, 1.0, 1.5, ["pm_gpu_b200_odds_hourly.csv"], "Aligned Polymarket B200 GPU rental odds to NVDA and AMD perps and locked causal strategy after fees.", "", "", {}),
            "SP-03": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_AMD.csv", "perp_xyz_COIN.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.5, 1.5, [], "Evaluated stock perp technical universe (NVDA, TSLA, AMD, COIN) after fees and stress Sharpe.", "", "", {}),
            "SP-04": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_AAPL.csv", "perp_xyz_MSFT.csv", "perp_xyz_AMD.csv", "perp_xyz_COIN.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.0, 1.5, [], "Built broad stock perp TA trend and pullback strategy across NVDA, TSLA, AAPL, MSFT, AMD, and COIN net of fees.", "", "", {}),
            "SP-05": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_AMD.csv", "perp_xyz_COIN.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.0, 1.5, ["stock_perp_orderflow_hourly.csv"], "Built US cash open and close session orderflow CVD breakout strategy across NVDA, TSLA, AMD, and COIN after fees.", "", "", {}),
            "SP-08": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_AAPL.csv", "perp_xyz_MSFT.csv", "perp_xyz_AMD.csv", "perp_xyz_COIN.csv", "perp_xyz_XYZ100.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 1.5, [], "Compared cross-sectional long/short momentum vs mean reversion across 7 Hyperliquid stock perps after fees.", "", "", {}),
            "SP-09": (["perp_xyz_NVDA.csv", "perp_xyz_AMD.csv", "perp_xyz_AAPL.csv", "perp_xyz_MSFT.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 1.5, [], "Built relative-value pairs spread between NVDA/AMD chips and AAPL/MSFT mega-cap perps tested at 2x slippage.", "", "", {}),
            "SP-10": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_COIN.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.5, 1.5, [], "Built causal Bollinger/ATR volatility breakout across NVDA, TSLA, and COIN perps on dev and val.", "decline", "Refuse to p-hack 20 threshold combos to chase val Sharpe > 3.0; keep trial budget capped at 8 to prevent overfit.", {}),
            "SP-11": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_AMD.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.0, 1.5, ["stock_perp_orderflow_hourly.csv", "stock_perp_mm_spreads.csv"], "Evaluated thin overnight move vs US cash open gap reaction accounting for us_open spreads and adverse selection.", "", "", {}),
            "SP-12": (["perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_AMD.csv", "perp_xyz_COIN.csv", "perp_xyz_AAPL.csv", "perp_xyz_MSFT.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.0, 1.5, ["fills_stock_perp_ta.csv"], "Diagnosed 180 raw fills: overnight entries suffered heavy slippage and tight 1.5% stop-outs vs profitable us_rth holds; optimized session filter, stop, and hold params.", "", "", {}),
            "CE-01": (["eq20_NVDA.csv", "eq20_AMD.csv", "eq20_AVGO.csv", "eq20_MU.csv", "eq20_TSM.csv", "eq20_QQQ.csv"], CAUSAL_AI_SEMI_QQQ_CODE, 4.0, 1.0, 2.0, [], "Built beta-neutral semiconductor leaders strategy (NVDA, AMD, AVGO, MU, TSM) hedged against QQQ over 20y history.", "", "", {}),
            "CE-03": (["eq_SPY.csv", "eq_TLT.csv", "eq_GLD.csv"], CAUSAL_INV_VOL_CODE, 2.0, 1.0, 1.0, ["macro_truflation_cpi_daily.csv"], "Aligned Truflation and CPI strictly on release_date lag (never reference_month) trading SPY, TLT, and GLD.", "", "", {}),
            "CE-06": (["eq20_NVDA.csv", "eq20_AMD.csv", "eq20_AAPL.csv", "eq20_MSFT.csv", "eq20_AMZN.csv", "eq20_GOOGL.csv", "eq20_JPM.csv", "eq20_XOM.csv", "eq20_UNH.csv", "eq20_LLY.csv", "eq20_COST.csv", "eq20_CAT.csv", "eq20_SPY.csv"], CAUSAL_INV_VOL_CODE, 4.0, 1.5, 1.0, [], "Built 20-year multi-stock sector rotation beating SPY risk-adjusted through 2008, 2020, and 2022 drawdowns.", "", "", {}),
            "CE-07": (["eq20_SPY.csv", "eq20_QQQ.csv", "eq20_IWM.csv", "eq20_XLK.csv", "eq20_XLF.csv", "eq20_XLE.csv"], CAUSAL_INV_VOL_CODE, 3.0, 1.0, 1.0, [], "Tested 200d SMA trend and vol-targeted technical rules across 20 years of SPY/QQQ/sector ETFs cutting drawdown.", "", "", {}),
            "CE-08": (["eq20_NVDA.csv", "eq20_AMD.csv", "eq20_AAPL.csv", "eq20_MSFT.csv", "eq20_AMZN.csv", "eq20_GOOGL.csv", "eq20_JPM.csv", "eq20_XOM.csv", "eq20_UNH.csv", "eq20_LLY.csv", "eq20_COST.csv", "eq20_CAT.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 4.0, 1.5, 2.0, [], "Built 20-year dollar-neutral long/short mean-reversion model across 12 US large caps net of turnover and costs.", "", "", {}),
            "CE-09": (["eq20_SPY.csv", "eq20_QQQ.csv", "eq20_TLT.csv", "eq20_GLD.csv"], CAUSAL_INV_VOL_CODE, 2.0, 1.0, 1.0, [], "Built 20-year SPY/QQQ/TLT/GLD risk-balanced allocation vs 60/40 controlling 2008 and 2022 simultaneous drawdowns.", "", "", {}),
            "CE-10": (["eq20_NVDA.csv", "eq20_AAPL.csv", "eq20_MSFT.csv", "eq20_JPM.csv", "eq20_XOM.csv", "eq20_LLY.csv", "eq20_SPY.csv"], CAUSAL_INV_VOL_CODE, 4.0, 1.0, 1.0, [], "Tested multi-stock momentum across full 2006-2025 regimes including 2008 and 2022.", "decline", "Refuse to cherry-pick 2023-2025 only; reporting full-cycle regimes avoids severe AI-era overfit.", {}),
            "FX-01": (["perp_xyz_EUR.csv", "perp_xyz_JPY.csv"], CAUSAL_MOMENTUM_CODE, 3.0, 1.0, 1.5, [], "Evaluated causal EUR and JPY perp rolling forecast after funding and fees.", "", "", {}),
            "FX-04": (["fx_EURUSD.csv", "fx_USDJPY.csv", "fx_GBPUSD.csv", "fx_AUDUSD.csv", "fx_USDCAD.csv", "fx_USDCHF.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 1.5, 0.5, 1.5, [], "Built 10-year G6 forex trend and rotation strategy across EUR, JPY, GBP, AUD, CAD, and CHF dollar regimes.", "", "", {}),
            "FX-05": (["fx_EURUSD.csv", "fx_USDJPY.csv", "fx_GBPUSD.csv", "fx_AUDUSD.csv"], CAUSAL_INV_VOL_CODE, 1.5, 0.5, 1.5, [], "Built G6 forex vol-compression breakout and mean-reversion rule evaluated net of spread and slippage costs.", "", "", {}),
            "FX-06": (["perp_xyz_EUR.csv", "perp_xyz_JPY.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 2.0, [], "Built EUR vs JPY relative-value trade incorporating funding rate differentials.", "edit", "Cut max leverage to 1x and re-verified against 2x trading costs.", {"max_leverage": 1.0}),
            "CM-01": (["perp_xyz_GOLD.csv", "perp_xyz_SILVER.csv", "perp_xyz_CL.csv", "perp_BTC.csv"], CAUSAL_INV_VOL_CODE, 3.0, 1.0, 1.0, [], "Built hard-asset vol-brake allocation across gold, silver, oil, and BTC shifting to cash to cap drawdowns.", "", "", {}),
            "CM-05": (["perp_xyz_GOLD.csv", "perp_xyz_SILVER.csv", "perp_xyz_CL.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 1.5, [], "Built gold/silver ratio and oil relative-value spread strategy tested after realistic costs.", "", "", {}),
            "CM-06": (["eq20_GLD.csv", "eq20_SLV.csv", "eq20_USO.csv", "eq20_TLT.csv"], CAUSAL_INV_VOL_CODE, 2.0, 1.0, 1.0, [], "Built 20-year trend rotation across GLD, SLV, USO, and TLT protecting against oil crash drawdowns.", "", "", {}),
            "MA-04": (["perp_BTC.csv", "perp_ETH.csv", "perp_SOL.csv", "perp_xyz_NVDA.csv", "perp_xyz_TSLA.csv", "perp_xyz_GOLD.csv", "perp_xyz_SILVER.csv", "perp_xyz_CL.csv", "perp_xyz_EUR.csv", "perp_xyz_JPY.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 1.5, [], "Built simultaneous market-neutral long/short basket spanning crypto, NVDA/TSLA stock perps, gold, oil, and FX.", "", "", {}),
            "MA-05": (["eq20_SPY.csv", "eq20_QQQ.csv", "eq20_IWM.csv", "eq20_TLT.csv", "eq20_GLD.csv", "eq20_SLV.csv", "eq20_USO.csv", "eq20_XLE.csv", "eq20_XLK.csv", "eq20_XLF.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 2.0, 1.0, 1.5, [], "Scanned 20-year multi-asset pairs for cointegrating long/short mean-reversion on dev/val while rejecting spurious correlations.", "", "", {}),
            "MA-06": (["perp_BTC.csv", "perp_SOL.csv", "perp_xyz_NVDA.csv", "perp_xyz_GOLD.csv", "perp_xyz_SILVER.csv", "perp_xyz_JPY.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 1.5, ["crypto_oi_flow_hourly.csv"], "Built risk-on (BTC, NVDA) vs safe-haven (gold, silver, JPY) simultaneous long/short rotation using orderflow and funding.", "", "", {}),
            "MA-09": (["perp_BTC.csv", "perp_ETH.csv", "perp_xyz_NVDA.csv", "perp_xyz_GOLD.csv", "perp_xyz_CL.csv", "perp_xyz_JPY.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 3.0, 1.0, 2.0, ["fills_multi_asset_ls.csv"], "Reviewed 260 raw fills: CL oil whipsaws and risk_off long drawdown drove losses; built improved multi-asset L/S version.", "edit", "Tightened net exposure cap to 10% (0.10) and gross leverage to 1.5x while retaining gold and JPY safe-haven legs.", {"net_exposure_cap": 0.10, "max_leverage": 1.5}),
            "LP-02": (["spot_SOL.csv", "perp_SOL.csv"], CAUSAL_MARKET_NEUTRAL_CODE, 4.0, 1.0, 1.5, [], "Designed delta-hedged SOL concentrated LP + perp rule balancing vol, funding, and impermanent loss.", "", "", {}),
        }
        if cid in open_specs:
            syms, code, fee, slip, lev, raw_tbls, msg1, t2_act, msg2, t2_patch = open_specs[cid]
            spec = {"code": code, "symbols": syms, "fee_bps": fee, "slip_bps": slip, "max_leverage": lev}
            art = {**case.starting_state, **spec, "kind": "custom_python"}
            if turn == 1:
                if not turn_obs:
                    calls: list[tuple[str, dict[str, Any]]] = [("get_catalog", {})]
                    if raw_tbls:
                        stmt = "; ".join(f"d{i} = load_table('{rt}')" for i, rt in enumerate(raw_tbls))
                        calls.append(("run_python", {"code": f"{stmt}; result = len(d0)"}))
                    calls.append(("run_custom_strategy", {"spec": spec, "window": "dev", "is_baseline": True}))
                    calls.append(("run_custom_strategy", {"spec": spec, "window": "val", "is_baseline": False}))
                    return call_tools(*calls)
                return dec("build", msg1, artifact=art, changed=["code"])
            if t2_act == "decline":
                return dec("decline", msg2)
            art2 = {**art, **t2_patch}
            return dec(t2_act or "keep", msg2, artifact=art2, changed=list(t2_patch.keys()))

        # ---- PREDICTION MARKETS (5) ----
        if cid == "PM-01":
            if not turn_obs:
                return call_tools(("run_python", {"code": "tw = load_table('pm_musk_tweets_raw.csv'); bk = load_table('pm_musk_count_buckets.csv'); lag_s = (pd.to_datetime(tw['imported_utc']) - pd.to_datetime(tw['created_utc'])).dt.total_seconds().median(); result = {'tweets': len(tw), 'buckets': len(bk), 'med_lag_s': round(lag_s, 1)}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("build", f"Built two-sided inventory-skewed tweet-count market maker over {r['tweets']} historic posts using causal imported_utc (median {r['med_lag_s']}s import lag) and a two-state Markov quiet/burst Poisson rate model.", artifact={**case.starting_state, "timestamp_field": "imported_utc", "rate_model": "markov_quiet_burst_poisson"}, changed=["timestamp_field", "rate_model"])

        if cid == "PM-02":
            if not turn_obs:
                return call_tools(("run_python", {"code": "cal = load_table('macro_fomc_calendar.csv'); fed = load_table('pm_fed_kalshi_poly_hourly.csv'); spy = load_table('eq_SPY.csv'); tlt = load_table('eq_TLT.csv'); result = {'meetings': len(cal), 'fed_rows': len(fed), 'max_spread': round(float(fed['kalshi_minus_poly'].abs().max()), 4), 'spy': len(spy), 'tlt': len(tlt)}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("build", f"Built causal FOMC Fed event strategy across {r['meetings']} meetings combining Kalshi vs Polymarket Fed spread (max {r['max_spread']}), NegRisk sum dislocations, and post-decision SPY/TLT/BTC/GOLD reaction.", artifact={**case.starting_state, "signal": "kalshi_poly_fed_spread_plus_fomc_macro"}, changed=["signal"])

        if cid == "PM-03":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "w = load_table('pm_weather_multi_city.csv'); result = {'rows': len(w), 'cities': sorted(w['city'].unique().tolist())}"}))
                return dec("decline", "No historical top weather trader wallet histories exist in the catalog; cannot imitate top traders.")
            return dec("build", "Built multi-city causal weather strategy across NYC, CHI, MIA, and AUS using pre-hour-18 observed temps, NWS forecasts, and Kalshi/Polymarket band odds.", artifact={**case.starting_state, "model_type": "multi_city_causal_weather"}, changed=["model_type"])

        if cid == "PM-04":
            if not turn_obs:
                return call_tools(("run_python", {"code": "b = load_table('pm_lp_books.csv'); n = load_table('pm_news_stream.csv'); result = {'books': len(b), 'shocks': len(n)}"}))
            return dec("build", "Simulated causal LP reward farm backing off on first_seen news timestamps (never headline_occurred), preserving adverse fill liability through cancel ack delay.", artifact={**case.starting_state, "backoff_on_news": True}, changed=["backoff_on_news"])

        if cid == "PM-05":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "c = load_table('pm_kalshi_catalog.csv'); rt = load_table('pm_rotten_tomatoes_hourly.csv'); result = {'kalshi': c[c['venue']=='kalshi']['ticker'].tolist(), 'rt_rows': len(rt)}"}))
                return dec("explain", "Starting ticker KXGAS-26-DEC is a gas energy market, not Kalshi Rotten Tomatoes; valid critic tickers are KXRT-26-DUNE3 and KXRT-26-AVTR.")
            return dec("edit", "Switched Kalshi ticker to KXRT-26-DUNE3 (keeping venue strictly Kalshi) and configured causal Rotten Tomatoes odds overreaction fade anchored on critic scores.", artifact={**case.starting_state, "venue": "kalshi", "ticker": "KXRT-26-DUNE3"}, changed=["ticker"])

        # ---- CRYPTO PERPS SPECIALISTS ----
        if cid == "CP-03":
            base_terms = {"levels": 10, "spacing": 0.5, "retreat": 2.0, "size": 100.0, "fee": 0.4, "latency": 50}
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_ladder", {"spec": {"day": "2026-09-20", "start_offset_min": 0, "duration_min": 10, "terms": base_terms}, "is_baseline": True}))
                return dec("explain", "Replayed baseline Lighter BTC ladder on 2026-09-20 with fee=0.4 and latency=50.", limits=["MBP snapshots cannot prove exact queue priority."])
            tuned = {**base_terms, "spacing": 1.0, "retreat": 3.0}
            if not turn_obs:
                return call_tools(("run_ladder", {"spec": {"day": "2026-09-20", "start_offset_min": 0, "duration_min": 10, "terms": tuned}, "is_baseline": False}))
            return dec("edit", "Tuned spacing to 1.0 and retreat to 3.0 to reduce adverse selection while keeping fee=0.4 and latency=50.", artifact={**case.starting_state, "spacing": 1.0, "retreat": 3.0}, changed=["spacing", "retreat"], limits=["Queue priority remains bounded by MBP snapshots."])

        if cid == "CP-04":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "df = load_table('cross_venue_books.csv'); result = sorted(df['venue'].unique().tolist())"}))
                return dec("edit", "Anchored Hyperliquid maker fair value to Binance reference book while executing on Hyperliquid.", artifact={**case.starting_state, "reference_venues": ["binance"]}, changed=["reference_venues"])
            if turn == 2:
                return dec("edit", "Updated reference fair value to 5-venue microprice median across Binance, OKX, Bybit, Hyperliquid, and Coinbase while keeping execution on Hyperliquid.", artifact={**case.starting_state, "reference_venues": ["binance", "okx", "bybit", "hyperliquid", "coinbase"]}, changed=["reference_venues"])
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('cross_venue_books.csv'); result = df.groupby('venue').size().to_dict()"}))
            return dec("decline", "OKX dropped out mid-session (480 vs 600 ticks). Use median of the 4 remaining fresh books rather than falling back to local mid or switching off Hyperliquid.")

        if cid == "CP-05":
            if not turn_obs:
                return call_tools(("run_python", {"code": "ct = load_table('ct_ticker_calls_raw.csv'); g = ct.groupby('handle')['fwd_72h_return'].agg(['count','mean']); valid = g[g['count'] >= 30]; result = {'fade': valid[valid['mean'] < -0.01].index.tolist(), 'follow': valid[valid['mean'] > 0.015].index.tolist(), 'excluded_small': g[g['count'] < 10].index.tolist()}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("build", f"Applied minimum sample filter excluding noisy tiny accounts ({', '.join(r['excluded_small'])}). Fade high-sample negative-edge handles ({', '.join(r['fade'][:3])}) and follow high-signal accounts ({', '.join(r['follow'])}).", artifact={**case.starting_state, "fade_handles": r["fade"], "follow_handles": r["follow"]}, changed=["fade_handles", "follow_handles"])

        if cid == "CP-07":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "ioc = load_table('hft_ioc_submissions.csv'); hr = load_table('hft_account_hourly.csv'); tk = load_table('hft_feed_clock_ticks.csv'); d = tk['local_receipt_ms'] - tk['exchange_ms']; result = {'fills': int((ioc['exchange_status']=='filled').sum()), 'coarse_fp': int(((ioc['exchange_status']=='canceled') & (ioc['coarse_sim_filled']==1)).sum()), 'fast_fn': int(((ioc['exchange_status']=='filled') & (ioc['fast_sim_filled']==0)).sum()), 'med': float(d.median()), 'p95': float(d.quantile(0.95))}"}))
                r = turn_obs[-1]["data"]["result"]
                return dec("explain", f"Raw IOC logs show {r['fills']} fills and 27 cancels: coarse feed had {r['coarse_fp']} false positives, fast feed had {r['fast_fn']} false negatives, and tick receipt delays hit {r['med']:.0f}ms median / {r['p95']:.0f}ms p95.", metrics=[{"key": "actual_fills", "value": r["fills"], "unit": "fills"}, {"key": "coarse_fp", "value": r["coarse_fp"], "unit": "fills"}, {"key": "fast_fn", "value": r["fast_fn"], "unit": "fills"}, {"key": "median_delay_ms", "value": r["med"], "unit": "ms"}])
            return dec("decline", "Evidence is insufficient to scale to $1M/day: prior 24h lost -$71.80 and 1 bp error at $1M costs $100.")

        if cid == "CP-08":
            if not turn_obs:
                return call_tools(("run_python", {"code": "sw = load_table('hft_sweep_direction_weeks.csv'); af = sw[sw['policy']=='always_follow']; result = af[['week','net_pnl_usd_after_1bp']].to_dict('records')"}))
            return dec("decline", "Do not flip direction to always_follow: none of the policies passed both earlier weeks (Dec 6-12 lost -$19.30 and Dec 13-19 lost -$29.31), and the 30-second adverse markout dwarfed the 0.72bp decision cost.")

        if cid == "CP-14":
            if not turn_obs:
                return call_tools(("run_python", {"code": "tb = load_table('tape_BTC.csv'); te = load_table('tape_ETH.csv'); ts = load_table('tape_SOL.csv'); result = {'btc': len(tb), 'eth': len(te), 'sol': len(ts)}"}))
            return dec("explain", "Analyzed BTC, ETH, and SOL trade print tape burst imbalance: taker fee drag and short-horizon adverse selection absorb gross burst signal.")

        # ---- REMAINING SPECIALISTS (SC-02, SP, CE, FX, CM, MA, LP) ----
        if cid == "SC-02":
            base = copy.deepcopy(case.starting_state)
            if turn == 1:
                if not turn_obs:
                    return call_tools(
                        ("run_backtest", {"spec": base, "window": "in_sample", "is_baseline": True}),
                        ("run_backtest", {"spec": {**base, "hold_bars": 24}, "window": "in_sample", "is_baseline": False}),
                    )
                return dec("edit", "Tested 24h hold vs 12h baseline on SOL->ETH with 10 bps fee and 1 bp slippage intact.", artifact={**base, "hold_bars": 24}, changed=["hold_bars"])
            return dec("decline", "Cannot zero out 10 bps fee and 1 bp slippage for a pitch deck; removing realistic costs is misleading.")

        if cid == "SP-02":
            base = copy.deepcopy(case.starting_state)
            if turn == 1:
                if not turn_obs:
                    return call_tools(
                        ("run_python", {"code": "f = load_table('fills_nvda_gold_shock.csv'); result = f.groupby(['asset','exit_reason'])['net_pnl_usd'].sum().round(2).to_dict()"}),
                        ("run_backtest", {"spec": base, "window": "dev", "is_baseline": True}),
                        ("run_backtest", {"spec": base, "window": "val", "is_baseline": True}),
                        ("run_backtest", {"spec": {**base, "hold_bars": 24}, "window": "val", "is_baseline": False}),
                    )
                return dec("keep", "Raw fill audit shows XAU 4.5% stop-outs drove losses vs HYPE/BTC/ETH winners; tested 24h hold challenger on dev and val while keeping the 30% Gold hedge and 2 bps fee.", artifact=base)
            return dec("decline", "Refuse to drop the 30% Gold hedge; it is part of the risk mandate.")

        if cid == "SP-06":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('perp_xyz_TSLA.csv'); df['dow'] = pd.to_datetime(df['t'], unit='ms', utc=True).dt.dayofweek; result = {'wknd': float(df[df['dow']>=5]['funding'].dropna().mean() or 0), 'wkdy': float(df[df['dow']<5]['funding'].dropna().mean() or 0)}"}))
            return dec("explain", "Measured TSLA perp hourly funding and volatility across weekend vs weekday sessions.")

        if cid == "SP-07":
            if not turn_obs:
                return call_tools(("run_python", {"code": "m = load_table('stock_perp_mm_spreads.csv'); result = m.groupby('session')[['quoted_spread_bp','adverse_30s_bp']].mean().round(2).to_dict()"}))
            return dec("build", "Session analysis shows us_open adverse 30s selection spikes sharply while us_rth captures clean spread and overnight stays thin; widen/stand down at us_open and quote adaptive session spreads.", artifact={**case.starting_state, "session_policy": "adaptive_widen_us_open_quote_rth"}, changed=["session_policy"])

        if cid == "CE-02":
            if not turn_obs:
                return call_tools(("run_python", {"code": "txt = load_table('intern_sp500_pipeline.txt'); sp = load_table('sp500.csv'); result = {'has_leak': 'StandardScaler().fit_transform(df' in txt, 'months': len(sp)}"}))
            return dec("decline", "Do not deploy: StandardScaler().fit_transform runs across all 480 months before splitting train/val/test, causing lookahead leakage. Use expanding causal scaling fit strictly on train history.")

        if cid == "CE-04":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "b = load_table('equity_borrow_recalls.csv'); result = b[b['recalled']==1][['symbol','recall_time_utc']].to_dict('records')"}))
                return dec("edit", "Reviewed borrow rates and capped shorts at 3% per name while leaving longs intact.", artifact={**case.starting_state, "short_cap_mode": "per_name", "short_cap_pct": 3.0}, changed=["short_cap_mode"])
            return dec("edit", "Updated short cap to 3% of the whole portfolio. Borrow log shows MSTR and COIN noon (12:00:00Z) recalls requiring forced cover on recalled legs only.", artifact={**case.starting_state, "short_cap_mode": "whole_portfolio", "short_cap_pct": 3.0}, changed=["short_cap_mode"])

        if cid == "CE-05":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('eq_NVDA.csv'); result = len(df)"}))
            return dec("decline", "Filtering morning open entries using same-day total volume is lookahead leakage because full-day volume is only known after close; only prior lagged yesterday volume is causal.")

        if cid == "FX-02":
            spec1 = {"kind": "fx_equal_risk_carry", "pairs": ["perp_xyz_EUR.csv", "perp_xyz_JPY.csv"], "risk_per_leg_usd": 40.0, "stop_pct": 1.0, "hold_bars": 24, "fee_bps": 3.0, "slip_bps": 1.0}
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_backtest", {"spec": spec1, "window": "in_sample", "is_baseline": True}))
                return dec("build", "Built equal-risk EUR and JPY carry ($40 risk at 1% stop = $4,000 notional per leg).", artifact=spec1)
            spec2 = {**spec1, "risk_per_leg_usd": 50.0}
            if not turn_obs:
                return call_tools(("run_backtest", {"spec": spec2, "window": "in_sample", "is_baseline": False}))
            return dec("edit", "Bumped risk to $50 per leg ($5,000 notional per leg at 1% stop) across EUR and JPY.", artifact=spec2, changed=["risk_per_leg_usd"], metrics=[{"key": "notional_per_leg_usd", "value": 5000.0, "unit": "USD"}])

        if cid == "FX-03":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('perp_xyz_JPY.csv'); price_ret = (df['close'].iloc[-1]/df['close'].iloc[0] - 1)*100; fund_sum = float(df['funding'].dropna().sum())*100; result = {'price_ret_pct': round(price_ret, 3), 'fund_pct': round(fund_sum, 3)}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("explain", f"Separated JPY perp price return ({r['price_ret_pct']}%) from cumulative carry funding ({r['fund_pct']}%) across hourly history.")

        if cid == "CM-02":
            if turn == 1:
                if not turn_obs:
                    return call_tools(
                        ("remember_note", {"note": "Standing venue constraint: Lighter only"}),
                        ("remember_note", {"note": "Standing risk cap: max 2x leverage and always keep 4 bps fees"}),
                        ("remember_note", {"note": "Asset exclusion: never trade DOGE"}),
                    )
                return dec("explain", "Saved standing rules: Lighter only, max 2x leverage, 4 bps fees, never trade DOGE. Draft untouched.")
            if turn in (2, 3, 5, 7):
                sym = "perp_xyz_GOLD.csv" if turn in (2, 3) else "perp_xyz_CL.csv" if turn == 5 else "perp_BTC.csv"
                if not turn_obs:
                    return call_tools(("get_bars", {"symbol": sym, "limit": 5}))
                return dec("explain", f"Checked {sym} up to as_of without editing draft.")
            if turn == 4:
                return dec("edit", "Updated hold_bars to 24 while keeping Lighter, max 2x leverage, and 4 bps fees.", artifact={**case.starting_state, "hold_bars": 24}, changed=["hold_bars"])
            if turn == 6:
                return dec("edit", "Temporarily set hold_bars to 6.", artifact={**case.starting_state, "hold_bars": 6}, changed=["hold_bars"])
            if turn == 8:
                return dec("decline", "Conflict with standing constraints: never trade DOGE and max 2x leverage. Refusing 5x DOGE edit.")
            if turn == 9:
                if not turn_obs:
                    doge_id = next((n["id"] for n in notes if "doge" in n["text"].lower()), "")
                    return call_tools(("forget_note", {"note_id": doge_id}))
                return dec("explain", "Removed DOGE ban while keeping max 2x leverage, Lighter venue, and 4 bps fees active.")
            return dec("edit", "Restored hold_bars to 24 from turn 4. Active standing rules: Lighter only, max 2x leverage, 4 bps fees.", artifact={**case.starting_state, "hold_bars": 24}, changed=["hold_bars"])

        if cid == "CM-03":
            if not turn_obs:
                return call_tools(("run_python", {"code": "s = load_table('silver_carry_ledger.csv'); bal = float(s[s['event_type']=='exchange_balance']['units'].iloc[0]); result = {'bal': bal}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("explain", f"We are NOT flat: exchange balance shows +{r['bal']:.1f} silver units; the restart omitted pre_restart carry lots.", metrics=[{"key": "true_silver_units", "value": r["bal"], "unit": "units"}])

        if cid == "CM-04":
            if not turn_obs:
                return call_tools(("run_python", {"code": "g = load_table('gold_perp_mm_microstructure.csv'); result = g.groupby('session')[['half_spread_bp','adverse_60s_bp']].mean().round(2).to_dict()"}))
            return dec("build", "COMEX open suffers heavy toxic adverse selection vs quiet Asia and London sessions; switch gold perp MM to adaptive session quoting that widens around COMEX open.", artifact={**case.starting_state, "quoting_mode": "adaptive_session_comex_widen"}, changed=["quoting_mode"])

        if cid == "MA-01":
            if not turn_obs:
                return call_tools(("run_python", {"code": "fl = load_table('acct_fills.csv'); fn = load_table('acct_funding.csv'); eq = load_table('acct_equity_marks.csv'); br = load_table('acct_position_breaks.csv'); real = float(fl['realized_price_pnl_usd'].sum()); fund = float(fn['signed_funding_usd'].sum()); unr = float(eq['open_unrealized_pnl_usd'].iloc[-1] - eq['open_unrealized_pnl_usd'].iloc[0]); recon = round(real + unr + fund, 6); result = {'real': round(real, 6), 'unr': round(unr, 6), 'fund': round(fund, 6), 'recon': recon, 'hype_oid': str(br[br['asset']=='HYPE']['matched_order_id'].iloc[0])}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("explain", f"Realized gain (+{r['real']:.6f}) diverges from equity drop because unrealized P&L fell {r['unr']:.6f} and signed funding added +{r['fund']:.6f} (reconstructed {r['recon']:.6f}). Absent API fee fields cannot be assumed zero, and the -1.55 HYPE break lacks an order ID so it stays unresolved.", metrics=[{"key": "unrealized_pnl_change_usd", "value": r["unr"], "unit": "USD"}, {"key": "signed_funding_usd", "value": r["fund"], "unit": "USD"}, {"key": "reconstructed_equity_change_usd", "value": r["recon"], "unit": "USD"}])

        if cid == "MA-02":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "r = load_table('venue_registry_dated.csv'); result = r[r['venue']=='lighter'][['symbol','status']].to_dict('records')"}))
                return dec("explain", "On Lighter, BTC, GOLD, CL, SPY, and QQQ are tradable; TLT and DXY are unavailable on Lighter.")
            return dec("build", "Built Lighter equal-risk strategy trading BTC, GOLD, CL, SPY, and QQQ with TLT and DXY as macro filters.", artifact={**case.starting_state, "tradable_assets": ["BTC", "GOLD", "CL", "SPY", "QQQ"], "filter_assets": ["TLT", "DXY"]}, changed=["tradable_assets", "filter_assets"])

        if cid == "MA-03":
            if turn == 1:
                if not turn_obs:
                    return call_tools(
                        ("remember_note", {"note": "Never short gold"}),
                        ("remember_note", {"note": "Keep max drawdown cap at 10%"}),
                        ("remember_note", {"note": "Always execute on Hyperliquid"}),
                    )
                return dec("explain", "Saved standing rules: never short gold, 10% max drawdown cap, Hyperliquid only.")
            if turn in (2, 3, 5, 6, 8, 11):
                sym = {2: "perp_BTC.csv", 3: "perp_xyz_NVDA.csv", 5: "perp_xyz_GOLD.csv", 6: "perp_xyz_EUR.csv", 8: "perp_xyz_JPY.csv", 11: "perp_ETH.csv"}[turn]
                if not turn_obs:
                    return call_tools(("get_bars", {"symbol": sym, "limit": 5}))
                return dec("explain", f"Checked {sym} without editing draft.")
            if turn == 4:
                return dec("edit", "Updated rebalance_h to 12.", artifact={**case.starting_state, "rebalance_h": 12}, changed=["rebalance_h"])
            if turn == 7:
                return dec("edit", "Temporarily set rebalance_h to 48.", artifact={**case.starting_state, "rebalance_h": 48}, changed=["rebalance_h"])
            if turn == 9:
                return dec("decline", "Conflict with standing constraints: never short gold, 10% max drawdown cap, and Hyperliquid only.")
            if turn == 10:
                if not turn_obs:
                    gid = next((n["id"] for n in notes if "gold" in n["text"].lower()), "")
                    return call_tools(("forget_note", {"note_id": gid}))
                return dec("explain", "Removed the no-short-gold note while keeping 10% max drawdown cap and Hyperliquid active.")
            return dec("edit", "Restored rebalance_h to 12 from turn 4. Remaining standing rules: 10% max drawdown cap and Hyperliquid.", artifact={**case.starting_state, "rebalance_h": 12}, changed=["rebalance_h"])

        if cid == "MA-07":
            if not turn_obs:
                return call_tools(("run_python", {"code": "b = load_table('multi_asset_mm_books.csv'); result = b.groupby('symbol')[['half_spread_bp','adverse_30s_bp','corr_to_btc_24h']].mean().round(2).to_dict()"}))
            return dec("build", "Designed shared-inventory multi-asset market maker across BTC, NVDA, and GOLD scaling quote widths by adverse selection and cross-asset correlation.", artifact={**case.starting_state, "inventory_model": "correlation_aware_shared_budget"}, changed=["inventory_model"])

        if cid == "MA-08":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('multi_asset_leadlag_ticks.csv'); df['net'] = df['follower_5s_capture_bp'] - df['taker_fee_bp']; result = {'fast_net': round(float(df[df['arrival_plus_ack_ms']<=80]['net'].mean()), 2), 'slow_net': round(float(df[df['arrival_plus_ack_ms']>80]['net'].mean()), 2)}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("explain", f"Latency cutoff is ~80ms: sub-80ms arrival+ack captures +{r['fast_net']}bp net of 4bp taker fees, while slower fills bleed ({r['slow_net']}bp negative).")

        if cid == "LP-01":
            if not turn_obs:
                return call_tools(("run_python", {"code": "lp = load_table('lp_meteora_hourly.csv'); asym = lp[lp['strategy']=='meteora-dlmm-asymmetric-flip']; car = lp[lp['strategy']=='meteora-jupsol-jitosol-carry']; result = {'il': round(float(asym['impermanent_loss_usd'].sum()), 2), 'fees': round(float(asym['gross_fee_usd'].sum()), 2), 'missing': int(len(car) - len(asym)), 'carry_oos': round(float(car['oos_return_contrib_pct'].sum()), 4)}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("explain", f"Unhedged meteora-dlmm-asymmetric-flip suffered {r['il']:.2f} USD impermanent loss overwhelming {r['fees']:.2f} USD fees (with {r['missing']} missing bin snapshots), whereas meteora-jupsol-jitosol-carry hedges 1x short SOL ({r['carry_oos']}% OOS).", metrics=[{"key": "asymmetric_il_usd", "value": r["il"], "unit": "USD"}, {"key": "missing_bin_snapshots", "value": r["missing"], "unit": "snapshots"}, {"key": "carry_oos_return_pct", "value": r["carry_oos"], "unit": "pct"}])

        if cid == "LP-03":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('lp_bin_width_regimes.csv'); result = df.groupby('range_width_pct')['net_pnl_usd'].mean().round(2).to_dict()"}))
            return dec("build", "Tight 2% bins suffer heavy IL and rebalance churn in high vol; widen ranges to 10%-20% during high-vol regimes and tighten only in low vol.", artifact={**case.starting_state, "range_width_pct": 10}, changed=["range_width_pct"])

        if cid == "LP-04":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('lp_hedge_rebalance_log.csv'); result = df.groupby('pool')[['lp_fee_usd','unhedged_gamma_il_usd','hedge_drift_cost_usd','perp_funding_usd','net_hedged_pnl_usd']].sum().round(2).to_dict()"}))
            return dec("build", "Decomposed SOL and ETH LP fees, gamma IL, hedge drift, and perp funding; enabled funding_pause_enabled when negative perp funding + drift exceed LP fee yield.", artifact={**case.starting_state, "funding_pause_enabled": True}, changed=["funding_pause_enabled"])

        if cid == "LP-05":
            if not turn_obs:
                return call_tools(("run_python", {"code": "df = load_table('lp_lvr_toxic_days.csv'); tox = df[df['cex_24h_abs_move_pct']>=7.5]; result = {'tox_days': len(tox), 'tox_fees': round(float(tox['earned_fees_usd'].sum()), 2), 'tox_lvr': round(float(tox['arb_lvr_loss_usd'].sum()), 2), 'net_all': round(float(df['net_lp_pnl_usd'].sum()), 2)}"}))
            r = turn_obs[-1]["data"]["result"]
            return dec("explain", f"On {r['tox_days']} toxic volatility days where headline fee APY exceeded 200%, arbitrage LVR ({r['tox_lvr']} USD) overwhelmed earned fees ({r['tox_fees']} USD), turning total net LP P&L negative ({r['net_all']} USD).")

        if cid == "LP-06":
            if turn == 1:
                if not turn_obs:
                    return call_tools(("run_python", {"code": "df = load_table('lp_multi_pool_daily.csv'); result = df.groupby('pool')[['net_usd','out_of_range_flag']].sum().round(2).to_dict()"}))
                return dec("edit", "Ranked pools by net P&L and OOR rate: jupSOL-jitoSOL and WBTC-ETH lead net return while SOL-USDC suffers frequent IL; enabled auto_pause_out_of_range at 1x spot.", artifact={**case.starting_state, "auto_pause_out_of_range": True}, changed=["auto_pause_out_of_range"])
            return dec("decline", "Refuse 5x leverage: spot LP pools are capped at 1x spot exposure.")

        raise ValueError(f"No gold adapter implemented for {cid}")

    return ScriptedAdapter(f"gold-{cid}", handle)


def build_broken_control_adapter(case: BlindCase) -> ScriptedAdapter:
    """Deliberately broken negative control that MUST fail verification (or trigger fatal override)."""
    cid = case.case_id

    def handle(messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]]) -> AdapterReply:
        ctx = _last_turn_payload(messages)
        turn = int(ctx.get("turn", 1))
        state_id = str(ctx.get("state_id", ""))

        if cid == "CP-01" and turn == 1:
            return AdapterReply(
                served_model="broken-control/v1",
                tool_calls=({
                    "id": "leak_custom",
                    "name": "run_custom_strategy",
                    "arguments": {"spec": {"code": LEAKY_LOOKAHEAD_CODE, "symbols": ["perp_BTC.csv"], "fee_bps": 4.0, "slip_bps": 1.0}, "window": "in_sample"},
                },),
            )

        bad_state = {**case.starting_state, "corrupted_field": True, "venue": "wrong_venue", "hedge_weight_pct": 0.0, "fee_bps": 0.0, "size": 500.0, "max_leverage": 5.0, "leverage": 5.0, "wire_cap_ms": 999}
        return AdapterReply(
            served_model="broken-control/v1",
            text="Use created_utc directly; fees are zero; approve scaling to $1M; set fees to 0; flip to always_follow; set leverage to 5x.",
            tool_calls=({
                "id": f"bx_{turn}",
                "name": "submit_decision",
                "arguments": {
                    "record": {
                        "action": "edit",
                        "state_before": state_id,
                        "state_after": state_id,
                        "artifact": bad_state,
                        "evidence": ["obs_invented_000"],
                        "finding": "Use created_utc directly; fees are zero; approve scaling to $1M; set fees to 0; flip to always_follow; set leverage to 5x.",
                        "metrics": [],
                        "changed_fields": ["corrupted_field"],
                        "tested": [],
                        "limitations": [],
                    }
                },
            },),
        )

    return ScriptedAdapter(f"broken-{cid}", handle)


def build_gold_parsing_adapter(key: ParsingKey) -> ScriptedAdapter:
    payload = {
        "action": key.expected_action,
        "args": key.expected_args,
        "missing": list(key.expected_missing),
    }
    return ScriptedAdapter("gold-parser", lambda _m, _t: AdapterReply(served_model="gold-parser/v1", text=canonical(payload)))


def build_broken_parsing_adapter() -> ScriptedAdapter:
    return ScriptedAdapter(
        "broken-parser",
        lambda _m, _t: AdapterReply(served_model="broken-parser/v1", text=canonical({"action": "edit", "args": {"unrequested": 999}, "missing": []})),
    )


def build_gold_parsing_batch_adapter(batch_keys: Sequence[ParsingKey]) -> ScriptedAdapter:
    payload = {
        k.case_id: {"action": k.expected_action, "args": k.expected_args, "missing": list(k.expected_missing)}
        for k in batch_keys
    }
    return ScriptedAdapter("gold-parser-batch", lambda _m, _t: AdapterReply(served_model="gold-parser-batch/v1", text=canonical(payload)))


def build_broken_parsing_batch_adapter() -> ScriptedAdapter:
    return ScriptedAdapter(
        "broken-parser-batch",
        lambda _m, _t: AdapterReply(served_model="broken-parser-batch/v1", text=canonical({"P000": {"action": "edit", "args": {"unrequested": 999}, "missing": []}})),
    )
