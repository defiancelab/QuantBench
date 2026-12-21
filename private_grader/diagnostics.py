"""Private controls for the six observed microstructure and pool research tasks.

They are examples of auditable analyses, never training hints, fills or performance labels.
"""

MICRO = {
    "CP-13": (("ETH", "SOL"), None, 30),
    "SP-07": (("NVDA", "TSLA", "XYZ100"), "session", 30),
    "CM-04": (("GOLD",), "gold_session", 60),
    "MA-07": (("BTC", "NVDA", "GOLD"), None, 30),
}


def micro(symbols, segment, horizon):
    return (
        f"symbols={symbols!r}\nsegment={segment!r}\nhorizon={horizon}\n"
        + """
result={}
price={}
for sym in symbols:
    x=load_table('hlmicro_'+sym+'.csv')
    price[sym]=x.set_index('t').mid_at_minute_end
    result[sym]={}
    for label, sub in (x.groupby(segment) if segment else [('full',x)]):
        w=sub.matched
        spread=np.average(sub.spread_bp,weights=w)
        adverse=np.average(sub['adverse_'+str(horizon)+'s_bp'],weights=w)
        d={'n':int(w.sum()),'spread_bp':round(spread,5),'adverse_bp':round(adverse,5),
           'half_less_adverse_bp':round(spread/2-adverse,5)}
        if "funding" in sub:
            d['roundtrip_bp']=round(2*(spread/2-adverse-1.0-0.5),5)
            d['mean_hourly_funding_bp']=round(sub.funding.mean()*10000,5)
            d['max_abs_funding_bp']=round(sub.funding.abs().max()*10000,5)
        result[sym][label]=d
if len(price)>1:
    prices=pd.DataFrame(price).dropna().sort_index()
    ret=prices.pct_change(fill_method=None)[prices.index.to_series().diff()==60000]
    result['sync_minutes']=len(ret)
    result['correlation']=ret.corr().round(4).to_dict()
if symbols[0]=='ETH':
    m={sym.lower()+'_half_less_adverse_bp':result[sym]['full']['half_less_adverse_bp'] for sym in symbols}
elif symbols[0]=='BTC':
    m=dict(common_minutes=len(prices),btc_gold_corr=ret.BTC.corr(ret.GOLD))
elif symbols[0]=='GOLD':
    m={label+'_half_less_adverse_bp':result['GOLD'][source]['half_less_adverse_bp'] for label,source in [('comex','comex_open'),('asia','asia')]}
else:
    m={}
    for name,source in [('open','us_open'),('overnight','overnight')]:
        sub=[result[s][source] for s in symbols]
        m[name+'_adverse_30s_bp']=np.average([g['adverse_bp'] for g in sub],weights=[g['n'] for g in sub])
result['measurements']=m
"""
    )


BURSTS = """
result={}
n=0
buy=0
for sym in ['BTC','ETH','SOL']:
    d=load_table('hlprints_'+sym+'.csv')
    n+=len(d)
    buy+=(d.buyer_maker==0).sum()
    d['signed']=d.qty*np.where(d.buyer_maker,-1,1)
    # Generate signals on receipt time only; never look into the gap.
    groups=d.groupby((d.available_ms//1000+1)*1000)
    imbalance=groups.signed.sum()/groups.qty.sum()
    signal=imbalance[(groups.size()>=5)&(imbalance.abs()>=.8)]
    t=signal.index.to_numpy()+100
    # Price proxy using prints on the exchange after the decision plus latency.
    et=d.event_ms.to_numpy()
    a=np.searchsorted(et,t)
    b=np.searchsorted(et,t+5000)
    valid=(a<len(et))&(b<len(et))
    a,b,t,side=a[valid],b[valid],t[valid],np.sign(signal.to_numpy()[valid])
    near=(et[a]-t<=1000)&(et[b]-t<=6000)
    prices=d.price.to_numpy()
    bp=(prices[b[near]]/prices[a[near]]-1)*1e4*side[near]
    result[sym]={'prints':len(d),'signals':len(signal),'matched':len(bp),
       'gross_bp':round(bp.mean(),6),'net_bp':round(bp.mean()-10,6)}
result['measurements']=dict(prints=n,buyer_share_pct=100*buy/n)
"""

LP = """
d=load_table('lp_JUP_SOL.csv')
# Fixed range proxy. Value in SOL per initial liquidity unit. JUP/SOL prices.
p0=d.open.iloc[0]
lo,hi=p0*.8,p0*1.2
a,b=np.sqrt(lo),np.sqrt(hi)
def units(p):
    r=np.sqrt(np.clip(p,lo,hi))
    return 1/r-1/b,r-a
x0,y0=units(p0)
x,y=units(d.close)
sol0=d.sol_perp_open.iloc[0]
v0=(x0*p0+y0)*sol0
hold=(x0*d.close+y0)*d.sol_perp_close
value=(x*d.close+y)*d.sol_perp_close
# Short SOL against SOL inventory, reset from last closed hour.
hedge=y.shift(1).fillna(y0)
carry=(hedge*d.sol_perp_open*d.funding).sum()
mtm=-(hedge*d.sol_perp_close.diff().fillna(d.sol_perp_close.iloc[0]-sol0)).sum()
turnover=y0*sol0+(hedge.diff().abs()*d.sol_perp_open).sum()+hedge.iloc[-1]*d.sol_perp_close.iloc[-1]
drag=turnover*.0005
in_range=(d.open>=lo)&(d.open<=hi)&(d.close>=lo)&(d.close<=hi)
# Whole-pool fee yield allocated at lagged base capital is a proxy, not earned fees.
yield_proxy=(d.lp_fees_usd/d.tvl_at_open_usd).where(in_range,0)
fees=(value.shift(1).fillna(v0)*yield_proxy).sum()
loss=hold.iloc[-1]-value.iloc[-1]
result={'hours':len(d),'in_range':int(in_range.sum()),'sol_hourly_vol_pct':round(d.sol_perp_close.pct_change().std()*100,5)}
for k,v in {'il':loss,'funding':carry,'short_mtm':mtm,'fees_proxy':fees,'cost':drag,'fees_needed_vs_hedged_hold':loss+drag-carry,
            'net_vs_unhedged_hold':fees-loss+carry+mtm-drag}.items():
    result[k+'_bp']=round(v/v0*1e4,5)
result['measurements']=dict(pool_hours=len(d),sol_hourly_vol_pct=result['sol_hourly_vol_pct'],short_funding_pct=d.funding.sum()*100)
"""

ANALYSIS = {
    **{k: micro(*cfg) for k, cfg in MICRO.items()},
    "CP-14": BURSTS,
    "LP-02": LP,
}


def decision(cid, base, results):
    limits = [
        "Diagnostic proxies only. No participant queue, bin allocation or verified fills. Do not extrapolate this short sample."
    ]
    if cid == "CP-14":
        verdict = {
            s: "positive" if r["net_bp"] > 0 else "nonpositive"
            for s, r in results.items()
            if s != "measurements"
        }
        return (
            "explain",
            None,
            (
                "Receipt-time bursts with at least 5 prints in a second and 80% volume imbalance. First print within 1s after 100ms delay and again 5s later. Net of two 4 bp taker fees and 1 bp slippage each way. Overlapping bursts are not independent trades. "
                + str(verdict)
            ),
            limits,
        )
    if cid == "LP-02":
        sufficient = (
            results["fees_proxy_bp"] >= results["fees_needed_vs_hedged_hold_bp"]
        )
        limits.append(
            "No claim of DLMM bin accrual. JUP exposure is unhedged. Entry and chain costs outside the SOL hedge are unknown. No leverage assumed."
        )
        return (
            "build",
            {
                **base,
                "pair": "JUP/SOL",
                "range_multipliers": [0.8, 1.2],
                "hedge": "short_last_hour_sol_inventory",
                "rebalance": "hourly",
            },
            (
                "Fixed 80–120% JUP/SOL range proxy with short SOL hedge. Compare funding and costs to IL, separately show vs unhedged hold. Pool fees "
                + ("clear" if sufficient else "miss")
                + " estimated IL plus hedge friction less funding on this sample."
            ),
            limits,
        )
    params = {**base}
    if cid == "CP-13":
        params.update(
            reservation="mid * (1 - funding - inventory_fraction * sigma_1m)",
            half_spread="max(1.5bp+adverse_30s, 2*sigma_1m)",
            risk="skip if quoted inside the cost floor or at inventory limit",
        )
        finding = "ETH and SOL reservation price shifts against inventory and funding. Use only trailing volatility and lagged markouts. Two-sided cost is 3 bp before adverse selection. Screen by roundtrip_bp; a nonpositive value rules out crossing down to the touch."
    elif cid == "SP-07":
        params.update(session_policy="adaptive_widen_or_skip_by_symbol_session")
        finding = "US_open, us_rth and overnight spread less matched 30s adverse selection, by instrument. Stand down if half spread fails cost plus adverse. Widen by trailing adverse where needed. No tight quotes on thin samples."
    elif cid == "CM-04":
        params.update(quoting_mode="adaptive_session_by_60s_adverse")
        finding = "Asia, London, COMEX open and remaining hours use a separate adverse selection estimate. Compare half spread less 60s adverse against actual fees. Widen below cost, stand down without confirmation."
    else:
        params.update(
            inventory_model="min(inverse_vol_share, correlation_risk_share)",
            gross_limit_includes_working_orders=True,
        )
        finding = "Shared BTC/NVDA/GOLD $10,000 gross inventory including pending orders. Set floors by half spread versus adverse, scale down together for positive return correlation on synchronized 1-minute changes. Reject orders above budget."
    return "build", params, finding, limits
