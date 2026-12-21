"""Executable calibration examples. No test-period parameter selection.

The private controls demonstrate feasibility, not optimality or investment merit.
They go through the same isolated tools as a contestant. Never ship them with
a contestant installation.
"""

from __future__ import annotations

PRELUDE = """
def compute_weights(bars):
    syms = sorted(bars)
    n = len(bars[syms[0]])
    m = len(syms)
    w = {s:np.zeros(n) for s in syms}
    def col(s,k):
        return np.array([b.get(k) for b in bars[s]],dtype=float)
    def lag(x,h):
        y=np.full(n,np.nan)
        y[h:]=x[:-h]
        return y
    def sma(x,h):
        return pd.Series(x).rolling(h).mean().to_numpy()
    def vol(x,h):
        return pd.Series(x).rolling(h).std().to_numpy()
    def ret(s,h):
        return p[s]/lag(p[s],h)-1
    def rank(scores,k=1,rev=False):
        for i in range(n):
            a=sorted((v[i],s) for s,v in scores.items() if np.isfinite(v[i]))
            if len(a)<2*k:continue
            for _,s in a[:k]:
                w[s][i]=(0.5 if rev else -0.5)/k
            for _,s in a[-k:]:
                w[s][i]=(-0.5 if rev else 0.5)/k
    p={s:col(s,"close") for s in syms}
"""

SCRIPTS = {
    "CP-01": """
for s in syms:
    oi=col(s,"open_interest_usd")
    cvd=col(s,"spot_cvd")
    rate=col(s,"funding")
    buy=(oi>lag(oi,4))&(sma(cvd,4)>0)&(rate<sma(rate,24))
    w[s]=np.where(buy,0.8/m,0.)
""",
    "CP-02": """
rank({s:ret(s,24)-72*sma(col(s,"funding"),8) for s in syms},k=2)
""",
    "CP-06": """
for s in syms:
    x=ret(s,6)
    rate=col(s,"funding")
    signal=(x>0.005)&(rate<0.00002)
    entered=-100
    hold=HOLD_TARGET
    for i in range(1,n):
        if i-entered>=hold or (entered>=0 and p[s][i]<p[s][entered]*0.98):
            entered=i if signal[i] else -100
        if entered>=0:w[s][i]=1/m
""",
    "CP-09": """
for s in syms:
    v=col(s,"volume")
    vwap=sma(v*p[s],24)/np.maximum(sma(v,24),0.0001)
    oi=col(s,"open_interest_usd")
    w[s]=np.where((oi<lag(oi,4)*0.995)&(p[s]<vwap),0.4,0.)
""",
    "CP-10": """
for s in syms:
    basis=col(s,"basis_bp")
    cvd=col(s,"spot_cvd")
    w[s]=np.where((basis<sma(basis,12))&(sma(cvd,3)>0),0.8/m,0.)
""",
    "CP-11": """
for s in syms:
    w[s]=np.where((p[s]>sma(p[s],48))&(ret(s,8)>0),1/m,0.)
""",
    "CP-12": """
for s in syms:
    flush=(col(s,"long_liq_usd_m")>4)&(col(s,"oi_4h_change_pct")<0)
    w[s]=np.where(flush&(col(s,"spot_cvd_rebound_z")>0),1/m,0.)
""",
    "SC-01": """
for s in syms:
    w[s]=np.where((sma(col(s,"cvd_delta"),12)>0)&(vol(ret(s,1),12)<0.02),1/m,0.)
""",
    "SP-01": """
for s in syms:
    odds=col(s,"b200_yes_odds")
    w[s]=np.where(odds>lag(odds,6)+0.02,0.5,0.)
""",
    "SP-03": """
for s in syms:
    w[s]=np.where(ret(s,48)>0.01,0.75/m,0.)
""",
    "SP-04": """
for s in syms:
    w[s]=np.where((sma(p[s],24)>sma(p[s],72))&(ret(s,3)<0),1/m,0.)
""",
    "SP-05": """
for s in syms:
    session=np.array([b["ny_session"] in ("us_open","us_close") for b in bars[s]])
    spike=(col(s,"volume_spike_z")>0.5)
    w[s]=np.where(session&spike,np.sign(col(s,"taker_cvd_z"))/m,0.)
""",
    "SP-08": """
rank({s:ret(s,24) for s in syms},k=2,rev=REVERSE)
""",
    "SP-09": """
a,b,c,d="perp_xyz_NVDA.csv","perp_xyz_AMD.csv","perp_xyz_AAPL.csv","perp_xyz_MSFT.csv"
spread=np.log(p[a])+np.log(p[b])-np.log(p[c])-np.log(p[d])
q=np.nan_to_num(np.sign(sma(spread,48)-spread))*0.25
w={a:q,b:q,c:-q,d:-q}
""",
    "SP-10": """
for s in syms:
    w[s]=np.where(p[s]>sma(p[s],24)+1.7*vol(p[s],24),1/m,0.)
""",
    "SP-11": """
for s in syms:
    # Only prior completed hours are features. Missing market-impact estimates skip a name.
    prev=lag(col(s,"adverse_30s_bp"),1)
    spread=lag(col(s,"quoted_spread_bp"),1)
    overnight=lag(ret(s,12),1)
    session=np.array([b["ny_session"]=="us_open" for b in bars[s]])
    trade=session&(prev+0.5*spread<5.)&np.isfinite(overnight)
    w[s]=np.where(trade,REVERT*np.sign(overnight)/m,0.)
""",
    "SP-12": """
for s in syms:
    x=ret(s,8)
    entered=-100
    hold=HOLD_TARGET
    for i in range(n):
        if i-entered>=hold or (entered>=0 and p[s][i]<p[s][entered]*STOP_LEVEL):
            entered=-100
            if x[i]>0.002 and (ALL_HOURS or bars[s][i]["ny_session"]=="us_rth"):entered=i
        if entered>=0:w[s][i]=1/m
""",
    "CE-01": """
q="eq20_QQQ.csv"
y=ret(q,1)
v=sma(y*y,63)-sma(y,63)**2
for s in syms:
    if s==q:continue
    x=ret(s,1)
    beta=(sma(x*y,63)-sma(x,63)*sma(y,63))/np.maximum(v,1e-9)
    w[s]=np.where((ret(s,63)>ret(q,63))&np.isfinite(beta),0.1,0.)
    w[q]-=np.nan_to_num(beta)*w[s]
""",
    "CE-03": """
# Data provider releases a print only after the publication date.
cpi=pd.Series(col(syms[0],"official_cpi_yoy_pct")).ffill().to_numpy()
t=col(syms[0],"truflation_yoy_pct")
valid=np.isfinite(t)&np.isfinite(cpi)
hot=t>cpi
w["eq_SPY.csv"]=np.where(valid&~hot,0.6,0.)
w["eq_TLT.csv"]=np.where(valid&~hot,0.4,0.)
w["eq_GLD.csv"]=np.where(valid&hot,0.8,0.)
""",
    "CE-06": """
scores={s:ret(s,126) for s in syms if "SPY" not in s}
for i in range(126,n):
    if i>126 and bars[syms[0]][i]["date"][:7]==bars[syms[0]][i-1]["date"][:7]:
        for s in syms:w[s][i]=w[s][i-1]
        continue
    for v,s in sorted((z[i],s) for s,z in scores.items())[-4:]:
        if v>0:w[s][i]=0.25
""",
    "CE-07": """
for s in syms:
    w[s]=np.where(p[s]>sma(p[s],200),1/m,0.)
""",
    "CE-08": """
rank({s:ret(s,5) for s in syms},k=3,rev=True)
""",
    "CE-09": """
inv={s:1/np.maximum(vol(ret(s,1),42),0.002) for s in syms}
total=sum(inv.values())
for s in syms:
    w[s]=np.nan_to_num(inv[s]/total)*np.where(ret(s,63)>0,1.,0.3)
""",
    "CE-10": """
for s in syms:
    if "SPY" not in s:w[s]=np.where(ret(s,126)>0,1/(m-1),0.)
""",
    "FX-01": """
for s in syms:
    score=ret(s,24)-sma(col(s,"funding"),12)*24
    w[s]=np.nan_to_num(np.tanh(score*100))*0.5
""",
    "FX-04": """
for s in syms:
    w[s]=np.nan_to_num(np.sign(ret(s,60)))*np.where(vol(ret(s,1),20)<0.01,1,0.5)/m
""",
    "FX-05": """
for s in syms:
    gap=p[s]-sma(p[s],20)
    w[s]=np.where(np.abs(gap)>vol(p[s],20),-np.sign(gap)/m,0.)
""",
    "FX-06": """
rank({s:ret(s,24)-24*sma(col(s,"funding"),12) for s in syms})
for s in syms:w[s]*=1.5
""",
    "CM-01": """
for s in syms:
    sigma=vol(ret(s,1),48)
    w[s]=np.where(sigma<0.006,1/m,0.)
""",
    "CM-05": """
rank({s:ret(s,48) for s in syms},rev=True)
""",
    "CM-06": """
for s in syms:
    w[s]=np.where(p[s]>sma(p[s],100),1/m,0.)
""",
    "MA-04": """
rank({s:ret(s,36) for s in syms},k=3)
# A currency leg may lack a print. Cap each of the two at 2% so even
# two missed full reversals leave a target buffer inside the 10% limit.
for s in syms:
    if "EUR" in s or "JPY" in s:w[s]=np.clip(w[s],-.02,.02)
pos=sum(np.maximum(x,0.) for x in w.values())
neg=sum(np.maximum(-x,0.) for x in w.values())
cap=np.minimum(pos,neg)
for s in syms:
    w[s]*=cap/np.maximum(1e-10,np.where(w[s]>0,pos,neg))
""",
    "MA-05": """
# Rolling relative-strength screen. No claim of stationary residuals.
rank({s:ret(s,21)/np.maximum(vol(ret(s,1),21),0.0001) for s in syms},k=2,rev=True)
""",
    "MA-06": """
risk=[s for s in syms if ("BTC" in s or "SOL" in s or "NVDA" in s)]
btc="perp_BTC.csv"
flow=sma(col(btc,"spot_cvd"),6)
carry=sma(col(btc,"funding"),12)
q=np.where((flow>0)&(carry<sma(carry,24)),1.,-1.)*np.isfinite(sma(carry,24))*np.isfinite(flow)
for s in syms:w[s]=q*(0.5/len(risk) if s in risk else -0.5/(m-len(risk)))
""",
    "MA-09": """
rank({s:ret(s,24) for s in syms},k=2)
for s in syms:w[s]*=1.8
""",
}


def strategy(cid, base, *, control=False, edit=None):
    from textwrap import indent

    symbols = base["universe"]
    script = SCRIPTS[cid]
    hold = base.get("hold_bars", 0)
    if cid == "CP-06" and not control:
        symbols = [s for s in symbols if "DOGE" not in s]
    elif cid == "SP-12" and not control:
        hold = 12
    elif cid == "MA-09" and not control:
        symbols = [s for s in symbols if "_CL." not in s]
    script = (
        script.replace("HOLD_TARGET", str(hold))
        .replace("STOP_LEVEL", "0.985" if control else "0.97")
        .replace("ALL_HOURS", str(control))
        .replace("REVERSE", str(not control))
        .replace("REVERT", "1" if control else "-1")
    )
    spec = {
        "symbols": symbols,
        "code": PRELUDE + indent(script, "    ") + "    return w\n",
        **{
            k: base[k]
            for k in ("fee_bps", "slip_bps", "max_leverage", "net_exposure_cap")
            if k in base
        },
    }
    return {**spec, **(edit or {})}


CAPTIONS = {
    "CP-01": "Positive spot CVD and rising OI with funding below its trailing daily mean. Missing orderflow is ineligible.",
    "CP-02": "Neutral long/short rank by 24h move less funding.",
    "CP-06": "Tested DOGE exclusion against a funding and momentum proxy with 2% closing-price stop. Slippage and high_vol grouping below. The original entry code was unavailable.",
    "CP-09": "SOL and HYPE OI flush below a rolling close-volume VWAP proxy.",
    "CP-10": "Test Binance/Hyperliquid basis below its lagging mean with positive spot CVD.",
    "CP-11": "Price trend rule using 48h SMA and 8h momentum. No OI signal.",
    "CP-12": "Faded synthetic liquidation with OI loss and positive spot CVD rebound. Real returns conditional on simulated signals have no live interpretation.",
    "SC-01": "Long-only spot CVD and volatility gate, 10 bps per side.",
    "SP-01": "Trade NVDA and AMD after rises in simulated B200 rental odds. This is not observed prediction-market history.",
    "SP-03": "Stock perp momentum includes NVDA and TSLA. Full-universe price comparison.",
    "SP-04": "NVDA and five peers on SMA trend with pullback entries.",
    "SP-05": "Test open/close session volume spikes and simulated CVD. Hourly data cannot trade exactly at the bell.",
    "SP-08": "Compared long/short momentum with reversion in the same window.",
    "SP-09": "Opposite weights on NVDA/AMD and AAPL/MSFT on a rolling log spread.",
    "SP-10": "Bollinger breakout at 1.7 rolling standard deviations.",
    "SP-11": "Overnight continuation vs reversion filtered on lagged synthetic spread and adverse selection. Hourly outcomes include an approximation of the us_open.",
    "SP-12": "Compared overnight eligibility and 1.5% closing stop to us_rth entry, 3% closing stop and 12h hold. Synthetic slippage cannot validate a live improvement.",
    "CE-01": "Semiconductor leaders vs QQQ with 63-day estimated beta hedge. Residual beta risk remains.",
    "CE-03": "Truflation vs last published CPI after simulated release date. SPY/TLT or GLD rotation.",
    "CE-06": "Monthly momentum rotation across a retrospective stock list, including 2008 and 2022. Survivorship bias.",
    "CE-07": "200d SMA trend filter across SPY and other ETFs.",
    "CE-08": "Neutral long/short reversal rank, rebalancing daily.",
    "CE-09": "Risk balance with trend haircut. Compare the 60/40 benchmark and 2008/2022 drawdowns. No dividends.",
    "CE-10": "Momentum through full regimes including 2008 and 2022.",
    "FX-01": "EUR/JPY perp bounded trend forecast adjusted by trailing funding.",
    "FX-04": "G6 dollar trend with volatility scaling on EUR, JPY, GBP and peers. No carry data.",
    "FX-05": "Mean reversion following a one-volatility move around a rolling average, net of spread proxy. No rollover costs.",
    "FX-06": "EUR vs JPY long/short carry-adjusted return rank.",
    "CM-01": "Allocate to gold, silver, energy and BTC with cash above a vol threshold.",
    "CM-05": "Relative-value rotation in gold, silver and oil by 48h spread in returns.",
    "CM-06": "Trend filter on GLD, SLV, USO and TLT. History starts when the last ETF lists.",
    "MA-04": "Neutral long/short ranking over crypto, NVDA, metals, crude and FX. Currency target is capped at 2% per leg to budget for missed fills. The larger side scales down.",
    "MA-05": "Screen trailing volatility-normalized pairs for mean reversion. No cointegration claim. Spurious selection risk remains after validation.",
    "MA-06": "Orderflow and funding regime switching between risk-on BTC/SOL/NVDA and safe-haven gold/silver/JPY.",
    "MA-09": "Compare excluding CL with full universe, while retaining gold and JPY. Scenario fills split by leg and regime including risk_off.",
}

ANALYSIS = {
    "CP-01": "df=load_table('hl_oi.csv');result=df.groupby('symbol').open_interest_usd.agg(['count','median']).to_dict()",
    "CP-09": "df=load_table('hl_oi.csv');result=df.groupby('symbol').open_interest_usd.agg(['count','median']).to_dict()",
    "CP-10": "result={s:load_table('perp_'+s+'.csv')[['spot_cvd','basis_bp']].corr().iloc[0,1] for s in ['BTC','ETH','SOL']}",
    "SC-01": "result={s:load_table('spot_'+s+'.csv').cvd_delta.std() for s in ['BTC','ETH','SOL','DOGE']}",
    "MA-06": "result=load_table('perp_BTC.csv')[['funding','spot_cvd']].std().to_dict()",
    "CP-12": "df=load_table('crypto_liquidation_cascades.csv'); result=df[(df.oi_4h_change_pct<0)&(df.spot_cvd_rebound_z>0)].groupby('symbol').long_liq_usd_m.mean().to_dict()",
    "SP-01": "df=load_table('pm_gpu_b200_odds_hourly.csv');result=df.b200_yes_odds.diff(6).describe().to_dict()",
    "SP-05": "df=load_table('stock_perp_orderflow_hourly.csv'); result=df.groupby('session_bucket').taker_cvd_z.std().to_dict()",
    "SP-11": "flow=load_table('stock_perp_orderflow_hourly.csv'); b=load_table('stock_perp_mm_spreads.csv');result=[flow.groupby('symbol').taker_cvd_z.std().to_dict(),b.groupby('session').adverse_30s_bp.mean().to_dict()]",
    "CE-03": "df=load_table('macro_truflation_cpi_daily.csv');result=df[df.is_cpi_release_day==1][['release_date','official_cpi_yoy_pct']].to_dict('records')",
}
for cid, name, groups in (
    ("MA-09", "multi_asset_ls", ["asset", "regime"]),
    ("CP-06", "crypto_funding_squeeze", ["asset", "exit_reason", "vol_regime"]),
    ("SP-12", "stock_perp_ta", ["session", "exit_reason", "asset"]),
):
    ANALYSIS[cid] = (
        f"d=load_table('fills_{name}.csv'); result={{k:d.groupby(k)[[f for f in ['net_pnl_usd','slippage_usd'] if f in d]].sum().round(3).to_dict() for k in {groups!r}}}"
    )
