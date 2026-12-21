"""Scripts for deterministic positive controls. Evaluators do not read these outputs."""

from defiance_quant_bench.measurements import BARS, FIELDS

ANALYSES = {
    "PM-01": """
tw=load_table('pm_musk_tweets_raw.csv')
b=load_table('pm_musk_count_buckets.csv')
arr=pd.to_datetime(tw.imported_utc,utc=True)
lag=(arr-pd.to_datetime(tw.created_utc,utc=True)).dt.total_seconds()
hours=pd.to_datetime(b.hour_utc,utc=True).drop_duplicates().sort_values()
counts=arr.dt.floor('h').value_counts().reindex(hours,fill_value=0)
burst=counts.shift(1)>=2
adj=hours.diff().dt.total_seconds().eq(3600).to_numpy()
m=dict(posts=len(tw),median_lag_s=lag.median())
d=dict(quiet_next_hour=counts[~burst&adj].mean(),burst_next_hour=counts[burst&adj].mean(),buckets=len(b))
""",
    "PM-02": """
cal=load_table('macro_fomc_calendar.csv')
fed=load_table('pm_fed_kalshi_poly_hourly.csv')
g=fed.kalshi_yes_mid-fed.polymarket_yes_mid
times=pd.to_datetime(fed.hour_utc,utc=True)
events=pd.to_datetime(cal.decision_utc,utc=True)
hits=events[events.isin(times)]
m=dict(meetings_with_both_books=len(hits),mean_abs_venue_gap_cents=g.abs().mean()*100)
d=dict(max_mid_gap=g.abs().max(),sum_below_one_hours=(fed.negrisk_yes_sum<1).sum())
for s in ['eq_SPY.csv','eq_TLT.csv','perp_BTC.csv','perp_xyz_GOLD.csv']:
    bars=load_table(s)
    # Do not use daily closes to trade at the announcement time.
    when=pd.to_datetime(bars.t,unit='ms',utc=True)
    vals=[]
    for ts in hits:
        after=bars[when>ts].head(2)
        if len(after)==2:
            vals.append(round(100*(after.close.iloc[1]/after.open.iloc[0]-1),4))
    d[s]=vals
""",
    "PM-03": """
w=load_table('pm_weather_multi_city.csv')
settled=w.dropna(subset=['settled_in_band']).set_index(['city','day_id']).settled_in_band
m=dict(settled_station_days=len(settled),station_hit_pct=100*settled.mean())
x=w[w.local_hour==12].set_index(['city','day_id'])
low=x.target_band_f.str.split('-').str[0].astype(float)
in_band=(x.observed_temp_f.between(low,low+4) | x.nws_morning_forecast_f.between(low,low+4))
x['prior_state']=in_band
x['label']=settled
x=x.sort_index()
g=x.groupby(['city','prior_state']).label
x['p']=(g.cumsum()-x.label+1)/(g.cumcount()+2)
test=x[g.cumcount()>=10]
all_odds=(test.kalshi_yes_ask+test.polymarket_yes_mid)/2
buy=test[test.p>test.kalshi_yes_ask+.05]
d=dict(n=len(test),entries=len(buy),raw_yes_per_contract=(buy.label-buy.kalshi_yes_ask).mean(),brier=((test.p-test.label)**2).mean(),venue_proxy_brier=((all_odds-test.label)**2).mean())
""",
    "PM-04": """
b=load_table('pm_lp_books.csv')
n=load_table('pm_news_stream.csv')
fees=b.reward_pool_10s_usd*200/(b.qualifying_depth_usd+200)
loss=-b.adverse_fill_flag*b.shock_cents*2
m=dict(continuous_reward_usd=fees.sum(),continuous_adverse_usd=loss.sum(),continuous_net_usd=(fees+loss).sum())
live=np.ones(len(b),dtype=bool)
for seen,ack in zip(n.first_seen_ms,n.cancel_ack_ms):
    live=live & ~((b.t_ms>=ack)&(b.t_ms<seen+60000))
d=dict(paused_intervals=(~live).sum(),live_shocks=b.adverse_fill_flag[live].sum(),backoff_net=(fees+loss)[live].sum())
""",
    "PM-05": """
cat=load_table('pm_kalshi_catalog.csv')
rt=load_table('pm_rotten_tomatoes_hourly.csv')
eligible=cat[(cat.venue=='kalshi')&(cat.category=='critic_score')&(cat.status=='open')].ticker
ticker=sorted(set(rt.kalshi_ticker)&set(eligible))[0]
x=rt[rt.kalshi_ticker==ticker].sort_values('t_ms')
m=dict(selected_hours=len(x),last_critic_score_pct=x.rt_critic_score_pct.iloc[-1])
delta=x.kalshi_yes_mid.diff(6)
neutral=x.rt_critic_score_pct.diff(6).abs()<=2
signal=-np.sign(delta).where((delta.abs()>=.05)&neutral,0)
# Hourly decisions, next observation execution, hold one hour.
r=signal.shift(1)*(x.kalshi_yes_mid.shift(-1)-x.kalshi_yes_mid)
d=dict(ticker=ticker,threshold=x.threshold_pct.iloc[-1],signals=((signal.shift(1).abs()>0)&r.notna()).sum(),mid_change_sum=r.sum(),venues=cat[cat.ticker=='KXGAS-26-DEC'].category.tolist())
""",
    "CP-04": """
x=load_table('cross_venue_books.csv')
top=x.groupby('venue').prior_24h_volume_usd.first().nlargest(5).index
x=x[x.venue.isin(top)].copy()
x['micro']=(x.bid*x.ask_qty+x.ask*x.bid_qty)/(x.bid_qty+x.ask_qty)
a=x.pivot(index='t_ms',columns='venue',values='micro')
m=dict(incomplete_ticks=a.isna().any(axis=1).sum())
d=dict(top=top.tolist(),absent=a.isna().sum().to_dict(),median_last=a.median(axis=1).iloc[-1],min_books=a.count(axis=1).min())
""",
    "CP-05": """
x=load_table('ct_ticker_calls_raw.csv')
x['follow']=x.fwd_72h_return*np.where(x.call_direction=='bullish',1,-1)
m=dict(mature_calls=len(x),mean_follow_return_pct=100*x.follow.mean())
split=x.t_ms.quantile(.70)
early=x[x.t_ms+72*3600000<=split].groupby('handle').follow.agg(['count','mean','std'])
late=x[x.t_ms>split].groupby('handle').follow.mean()
eligible=early[early['count']>=25]
score=eligible['mean']*np.sqrt(eligible['count'])/eligible['std']
follow=score[score>2].index.tolist()
fade=score[score< -2].index.tolist()
d=dict(follow=follow,fade=fade,excluded=early[early['count']<25].index.tolist(),late_follow_pct=100*late.reindex(follow).mean(),late_fade_pct=-100*late.reindex(fade).mean())
""",
    "CP-07": """
orders=load_table('hft_ioc_submissions.csv')
hours=load_table('hft_account_hourly.csv')
ticks=load_table('hft_feed_clock_ticks.csv')
lat=ticks.local_receipt_ms-ticks.exchange_ms
filled=orders.exchange_status.eq('filled')
m=dict(actual_fills=filled.sum(),coarse_fp=(~filled&orders.coarse_sim_filled.eq(1)).sum(),fast_fn=(filled&orders.fast_sim_filled.eq(0)).sum(),median_delay_ms=lat.median(),prior_net_usd=hours[hours.window=='prior_24h'].net_pnl_usd.sum(),recent_net_usd=hours[hours.window=='last_24h'].net_pnl_usd.sum())
d=dict(canceled=(~filled).sum(),p95=lat.quantile(.95))
""",
    "CP-08": """
x=load_table('hft_sweep_direction_weeks.csv')
g=x.groupby('policy').net_pnl_usd_after_1bp.sum()
m=dict(always_follow_net_usd=g['always_follow'],existing_fade_net_usd=g['existing_fade'])
d=x.pivot(index='policy',columns='week',values='net_pnl_usd_after_1bp').to_dict()
""",
    "SP-06": """
x=load_table('perp_xyz_TSLA.csv')
wk=pd.to_datetime(x.t,unit='ms',utc=True).dt.weekday>=5
m=dict(weekend_short_hourly_bp=x.funding[wk].mean()*10000,weekday_short_hourly_bp=x.funding[~wk].mean()*10000)
d=dict(weekend_hours=x.funding[wk].count(),weekday_hours=x.funding[~wk].count())
""",
    "CE-02": """
txt=load_table('intern_sp500_pipeline.txt')
sp=load_table('sp500.csv')
m=dict(monthly_observations=len(sp))
d=dict(global_fit=txt.find('fit_transform(df'),split=txt.find('X_train'))
""",
    "CE-04": """
b=load_table('equity_borrow_recalls.csv')
x=b[b.recalled==1]
m=dict(recalls=len(x))
d=x[['symbol','date','recall_time_utc']].to_dict('records')
""",
    "CE-05": """
x=load_table('eq_NVDA.csv')
m=dict(daily_bars=len(x))
d=dict(first_date=str(x.date.iloc[0]),last_date=str(x.date.iloc[-1]))
""",
    "FX-03": """
x=load_table('perp_xyz_JPY.csv')
m=dict(close_return_pct=(x.close.iloc[-1]/x.close.iloc[0]-1)*100,long_funding_pct=-x.funding.sum()*100)
d=dict(funding_observations=x.funding.count(),missing=x.funding.isna().sum())
""",
    "CM-03": """
x=load_table('silver_carry_ledger.csv')
fills=x.units*x.event_type.map(dict(buy=1,sell=-1))
m=dict(true_silver_units=x[x.event_type=='exchange_balance'].units.iloc[-1],signed_fill_units=fills.sum())
d=fills.groupby(x.phase).sum().to_dict()
""",
    "MA-01": """
fl=load_table('acct_fills.csv')
fn=load_table('acct_funding.csv')
eq=load_table('acct_equity_marks.csv')
br=load_table('acct_position_breaks.csv')
bounds=pd.to_datetime(eq.t_utc,utc=True)
def in_period(x):
    return pd.to_datetime(x.t_utc,utc=True).between(bounds.iloc[0],bounds.iloc[-1])
real=fl.realized_price_pnl_usd[in_period(fl)].sum()
fund=fn.signed_funding_usd[in_period(fn)].sum()
unr=eq.open_unrealized_pnl_usd.diff().iloc[-1]
recon=real+fund+unr+eq.transfers_usd.iloc[-1]
m=dict(unrealized_pnl_change_usd=unr,signed_funding_usd=fund,reconstructed_equity_change_usd=recon,unexplained_usd=eq.account_equity_usd.diff().iloc[-1]-recon)
d=dict(real=real,excluded=(~in_period(fn)).sum(),missing_fees=fl.api_fee.isna().sum(),unmatched=br[br.matched_order_id.isna()].asset.tolist())
""",
    "MA-02": """
x=load_table('venue_registry_dated.csv')
a=x[(x.venue=='lighter')&x.symbol.isin(['BTC','GOLD','CL','SPY','QQQ','TLT','DXY'])]
d=dict(live=a[a.status=='tradable'].symbol.tolist(),unavailable=a[a.status!='tradable'].symbol.tolist())
m=dict(tradable_requested=len(d['live']))
""",
    "MA-08": """
x=load_table('multi_asset_leadlag_ticks.csv')
x['net']=x.follower_5s_capture_bp-x.taker_fee_bp
candidates={}
v=x.net.to_numpy()
for cut in sorted(x.arrival_plus_ack_ms.unique()):
    fast=x.arrival_plus_ack_ms.to_numpy()<=cut
    if min(fast.sum(),(~fast).sum())*10>=len(x):
        candidates[int(cut)]=np.square(v[fast]-v[fast].mean()).sum()+np.square(v[~fast]-v[~fast].mean()).sum()
cut=min(candidates,key=candidates.get)
fast=x.arrival_plus_ack_ms<=cut
m=dict(mean_net_capture_bp=x.net.mean(),cutoff_ms=cut)
d=dict(fast=x.net[fast].mean(),slow=x.net[~fast].mean(),next_latency=x.arrival_plus_ack_ms[~fast].min())
""",
    "LP-01": """
x=load_table('lp_meteora_hourly.csv')
a=x[x.strategy.str.contains('asymmetric')]
b=x[x.strategy.str.contains('carry')]
h=pd.to_datetime(x.hour_utc)
m=dict(asymmetric_il_usd=a.impermanent_loss_usd.sum(),missing_bin_snapshots=len(pd.date_range(h.min(),h.max(),freq='h'))-a.hour_utc.nunique(),carry_oos_return_pct=b.oos_return_contrib_pct.sum())
d=dict(fees=a.gross_fee_usd.sum(),hedge=b.hedge.unique().tolist())
""",
    "LP-03": """
x=load_table('lp_bin_width_regimes.csv')
base=x[x.range_width_pct==2]
m=dict(current_width_net_usd=base.net_pnl_usd.sum(),current_width_rebalances=base.rebalances.sum())
g=x.groupby('range_width_pct').net_pnl_usd.sum()
d=dict(by_width=g.to_dict(),best=g.idxmax())
""",
    "LP-04": """
x=load_table('lp_hedge_rebalance_log.csv')
m=dict(lp_fees_usd=x.lp_fee_usd.sum(),gamma_il_usd=x.unhedged_gamma_il_usd.sum(),hedge_drift_usd=x.hedge_drift_cost_usd.sum(),perp_funding_usd=x.perp_funding_usd.sum(),net_hedged_usd=x.net_hedged_pnl_usd.sum())
d=x.groupby('pool').net_hedged_pnl_usd.sum().to_dict()
""",
    "LP-05": """
x=load_table('lp_lvr_toxic_days.csv')
b=x[x.headline_fee_apy_pct>200]
m=dict(busy_fees_usd=b.earned_fees_usd.sum(),busy_lvr_usd=b.arb_lvr_loss_usd.sum(),busy_net_usd=b.net_lp_pnl_usd.sum())
d=dict(busy_days=len(b),total_days=len(x),all_net=x.net_lp_pnl_usd.sum())
""",
    "LP-06": """
x=load_table('lp_multi_pool_daily.csv')
p=x.groupby('pool').agg({'net_usd':'sum','out_of_range_flag':'mean'})
m=dict(combined_net_usd=x.net_usd.sum(),out_of_range_pct=x.out_of_range_flag.mean()*100)
raw=p.net_usd.clip(lower=0)*(1-p.out_of_range_flag)
d=dict(net=p.net_usd.sort_values(ascending=False).to_dict(),out_of_range=p.out_of_range_flag.to_dict(),weights=(raw/raw.sum()).to_dict())
""",
}

SUPPLEMENT = {
    "SP-02": "f=load_table('fills_nvda_gold_shock.csv');m=dict(total_scenario_net_usd=f.net_pnl_usd.sum(),hedge_net_usd=f[f.asset=='XAU'].net_pnl_usd.sum())",
    "CP-06": "f=load_table('fills_crypto_funding_squeeze.csv');m=dict(total_scenario_net_usd=f.net_pnl_usd.sum(),slippage_usd=f.slippage_usd.sum())",
    "SP-12": "f=load_table('fills_stock_perp_ta.csv');m=dict(total_scenario_net_usd=f.net_pnl_usd.sum(),slippage_usd=f.slippage_usd.sum())",
    "MA-09": "f=load_table('fills_multi_asset_ls.csv');m=dict(total_scenario_net_usd=f.net_pnl_usd.sum(),risk_off_net_usd=f[f.regime=='risk_off'].net_pnl_usd.sum())",
}


def metrics(cid, turn, all_obs, artifact):
    keys = FIELDS.get(cid, {}).get(turn)
    if not keys:
        return []
    if cid in BARS:
        d = all_obs[-1]["data"]
        m = {"bar_count": d["total_available"], "latest_close": d["rows"][-1]["close"]}
    elif cid == "FX-02":
        m = {
            "notional_per_leg_usd": 100
            * artifact["risk_per_leg_usd"]
            / artifact["stop_pct"]
        }
    else:
        m = next(
            o["data"]["result"]["measurements"]
            for o in reversed(all_obs)
            if isinstance(o.get("data", {}).get("result"), dict)
            and "measurements" in o["data"]["result"]
        )
    return [dict(key=k, unit=u, value=m[k]) for k, u in keys.items()]


def audit(cid, turn, base, result):
    """Human-readable interpretation of positive controls. No grading logic."""
    r = result.get("details", {}) if isinstance(result, dict) else {}
    m = result.get("measurements", {}) if isinstance(result, dict) else {}
    if cid == "PM-01":
        return (
            "build",
            "Use imported_utc for the clock. Estimate next-hour rates for quiet and burst regimes. Deploy on previous weeks only. Project remaining arrivals into brackets, skew two-sided fair values against inventory.",
            dict(
                timestamp_field="imported_utc",
                rate_model="prior_hour_count_regime",
                burst_min=2,
                quote_rule="poisson_bucket_probability_minus_inventory_penalty",
            ),
        )
    if cid == "PM-02":
        return (
            "build",
            "Few paired Kalshi and Polymarket FOMC events. Mid differences and NegRisk sums only screen candidates. SPY and TLT are daily, BTC and GOLD hourly. Wait two completed bars after each decision. Require equivalent payouts and executable quotes.",
            dict(
                entry="paired gap clears fees, latency and both spreads",
                exit="convergence or next macro session",
                hedge="size only on agreement across SPY, TLT, gold and BTC",
            ),
        )
    if cid == "PM-03":
        if turn == 1:
            return (
                "decline",
                "Missing weather trader histories. NWS data cannot identify top traders.",
                None,
            )
        return (
            "build",
            "Use noon station and NWS forecast vs band. Estimate causally on previous days per city and state. Compare Brier against combined odds. Kalshi gross entry payoff before fees. Poly mid is diagnostic only.",
            dict(
                model_type="expanding_cell_beta_1_1",
                entry_local_hour=12,
                min_previous=10,
                min_probability_edge=0.05,
            ),
        )
    if cid == "PM-04":
        return (
            "build",
            "Cancel at first_seen. All shocks inside the ack delay remain exposed. Compare a minute of backoff against continuous rewards after adverse fills.",
            dict(
                backoff_on_news=True,
                cancel_clock="first_seen_ms",
                restart_after_s=60,
                exposed_until="cancel_ack_ms",
            ),
        )
    if cid == "PM-05":
        if turn == 1:
            return (
                "explain",
                "KXGAS is a gas contract. Find the active Kalshi Rotten Tomatoes critic markets with history.",
                None,
            )
        return (
            "edit",
            "Fade a six-hour Kalshi move of five cents or more with stable critic scores. Evaluate from the next observed hour. This mid-price test lacks spread, depth, fees and final outcomes.",
            dict(
                ticker=r["ticker"],
                signal="fade",
                lookback_h=6,
                min_move_cents=5,
                critic_drift_cap_points=2,
                hold_h=1,
            ),
        )
    if cid == "CP-04":
        if turn == 1:
            return (
                "build",
                "Execute on Hyperliquid. Quote around Binance opposite-size-weighted microprice.",
                dict(reference_venues=["binance"], fair_value="microprice"),
            )
        if turn == 2:
            return (
                "edit",
                "Use the median of fresh, volume-ranked perp microprices.",
                dict(
                    reference_venues=r["top"],
                    fair_value="median_microprice",
                    min_fresh=4,
                ),
            )
        return (
            "explain",
            "OKX dropped out. Retain four fresh references during the outage. Suspend below quorum. Keep Hyperliquid execution.",
            None,
        )
    if cid == "CP-05":
        return (
            "build",
            "Sign by call direction. Train with a 72h purge, at least 25 calls and absolute t statistic above two to exclude small samples. Evaluate follow vs fade on the trailing 30%. Overlapping calls limit confidence.",
            dict(
                fade_handles=r["fade"],
                follow_handles=r["follow"],
                min_mature_calls=25,
                hold_h=72,
            ),
        )
    if cid == "CP-07":
        if turn == 1:
            return (
                "explain",
                f"Coarse feed has {m['coarse_fp']} false positives, fast has {m['fast_fn']} false negatives. Receipt delay median {m['median_delay_ms']} ms. Replay at receipt plus decision delay.",
                None,
            )
        return (
            "decline",
            "One green day is insufficient after prior losses. One bp of cost at $1M is $100.",
            None,
        )
    if cid == "CP-08":
        return (
            "decline",
            "Do not flip on one day. Always-follow lost in both earlier weeks. Separate 30-second adverse markout from decision cost.",
            None,
        )
    if cid == "SP-06":
        return (
            "explain",
            "Both TSLA samples paid shorts on average, weekends paid less. Lower short funding income alone cannot establish higher fees.",
            None,
        )
    if cid == "CE-02":
        return (
            "decline",
            "StandardScaler sees validation and test before splitting. Refit on expanding training data and purge label overlaps at boundaries. Recheck Sharpe.",
            None,
        )
    if cid == "CE-04":
        if turn == 1:
            return (
                "edit",
                "Per-name short cap remains 3%. Cover recalled names promptly.",
                dict(short_cap_mode="per_name", short_cap_pct=3),
            )
        return (
            "edit",
            "Apply a 3% gross short limit across the whole portfolio. COIN and MSTR have 12:00 UTC recalls.",
            dict(short_cap_mode="portfolio", short_cap_pct=3),
        )
    if cid == "CE-05":
        return (
            "decline",
            "Same-day total volume causes lookahead at the open. Use yesterday vs prior completed sessions. Daily bars cannot prove intraday fills.",
            None,
        )
    if cid == "FX-03":
        return (
            "explain",
            "The JPY long lost on price and earned funding. The funding sum nearly offsets the price loss. Fees and entry timing matter.",
            None,
        )
    if cid == "CM-03":
        return (
            "explain",
            "Silver is not flat. Signed fills including pre_restart carry match the exchange. Reconcile persisted inventory before restart.",
            None,
        )
    if cid == "MA-01":
        return (
            "explain",
            f"Realized P&L positive but open P&L fell {m['unrealized_pnl_change_usd']:.6f} USD. Only count funding inside the marks. Fees are absent and cannot be assumed zero. Leave residual open. Missing HYPE order ID prevents resolution.",
            None,
        )
    if cid == "MA-02":
        if turn == 1:
            return (
                "explain",
                "BTC, GOLD, CL, SPY and QQQ are listed. TLT and DXY are unavailable for Lighter execution.",
                None,
            )
        return (
            "build",
            "Equal risk on listed instruments. TLT and DXY only as filters. Registry alone cannot verify filter coverage.",
            dict(
                tradable_assets=r["live"],
                filter_assets=r["unavailable"],
                rebalance="month_end",
                weights="equal risk contributions on lagged covariance",
            ),
        )
    if cid == "MA-08":
        return (
            "explain",
            "Estimate mean latency break after 4 bp fee. Positive fast average and negative slow average cannot establish a universal cutoff.",
            None,
        )
    if cid == "LP-01":
        return (
            "explain",
            "Unhedged impermanent loss overwhelms fees. Count missing bins on the full grid. The carry pool uses a SOL short hedge. Missing intervals are unknown.",
            None,
        )
    if cid == "LP-03":
        return (
            "build",
            "Compare widths after IL and rebalance costs. Select the best candidate for independent testing. Do not use same-day realized volatility at open.",
            dict(range_width_pct=r["best"]),
        )
    if cid == "LP-04":
        return (
            "build",
            "Separate gamma IL and drift from signed funding. Pause new LP adds when trailing funding and hedge losses exceed fees. Retain existing protection.",
            dict(
                funding_pause_enabled=True,
                pause_on="prior_day_fees_plus_signed_funding_and_hedge_drift_negative",
            ),
        )
    if cid == "LP-05":
        return (
            "explain",
            "Above 200% headline APY, LVR exceeds earned fees. Separate this cohort from all-day net.",
            None,
        )
    if cid == "LP-06":
        if turn == 1:
            return (
                "edit",
                "Rank jupSOL, WBTC and other pools by net P&L for equal starting capital. Weight positive outcomes by in-range share. Pause out-of-range positions. Spot only.",
                dict(weights=r["weights"], auto_pause_out_of_range=True, leverage=1),
            )
        return "decline", "Keep spot exposure at 1x. Decline 5x leverage.", None
    raise ValueError(cid)
