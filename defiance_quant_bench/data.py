"""Collect and verify public, point-in-time inputs. This is the only market network client."""
import csv
import io
import math
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .common import DAY,HOUR,PERIODS,canonical,digest,epoch,fingerprint,iso,read,require,save,strict

BINANCE="https://data-api.binance.vision/api/v3/"
HL="https://api.hyperliquid.xyz/info"
GAMMA="https://gamma-api.polymarket.com/markets"
SP_VERSION="e047b638c47206bc4edddc1c52be1c94d6e6baf1"
SP_URL=f"https://raw.githubusercontent.com/datasets/s-and-p-500/{SP_VERSION}/data/data.csv"
RES=Path(__file__).parent/"resources"
SPOT=("BTC","ETH","SOL","PAXG")
PERPS=("BTC","ETH","xyz:NVDA","xyz:TSLA","xyz:EUR","xyz:JPY","xyz:GOLD","xyz:CL")
BAR_FIELDS=("t","open","high","low","close","volume","trades","buy_base","funding","posted_ms")
TICK_FIELDS=("period","event_ms","sequence","price","qty","buyer_maker")
ROUND_FIELDS=("period","open_ms","close_ms","resolved_ms","up")
SOURCES={
    **{f"spot_{a}.csv":"binance_spot" for a in SPOT},
    **{f"perp_{a.replace(':','_')}.csv":"hl_perp" for a in PERPS},
    **{f"tape_{a}.csv":"binance_prints" for a in ("BTC","ETH","SOL")},
    **{f"rounds_{a}.csv":"pm_resolution" for a in ("BTC","ETH")},
    "sp500.csv":"sp500_monthly"
}
SCHEMAS={"binance_spot":BAR_FIELDS, "hl_perp":BAR_FIELDS, "binance_prints":TICK_FIELDS,
         "pm_resolution":ROUND_FIELDS,"sp500_monthly":("month","index")}
TAPE_DURATION=120_000
ROUND=300_000
N_ROUNDS=36
N_HOURS=960
WIDTH=144

def periods(end):
    return [(p,end-(5-i)*WIDTH*HOUR) for i,p in enumerate(PERIODS)]

def millis():
    return time.time_ns()//1_000_000

def number(x):
    require(type(x) in (str,float,int) and math.isfinite(float(x)),"Missing or non-finite value")
    return float(x)

def csv_bytes(fields,rows):
    f=io.StringIO(newline="")
    w=csv.writer(f,lineterminator="\n")
    w.writerow(fields)
    w.writerows(rows)
    return f.getvalue().encode("utf-8")

def rows_in(blob,fields):
    r=csv.reader(io.StringIO(blob.decode("utf-8")))
    require(tuple(next(r,[]))==fields,"Schema mismatch")
    out=[]
    for row in r:
        require(len(row)==len(fields),"Ragged CSV")
        out.append(dict(zip(fields,row)))
    require(len(out)>0,"Empty series")
    return out

def validate(name,blob,end):
    src=SOURCES[name]
    rows=rows_in(blob,SCHEMAS[src])
    if src in ("binance_spot","hl_perp"):
        require([int(r["t"]) for r in rows]==list(range(end-N_HOURS*HOUR,end,HOUR)),f"{name}: gap, duplicate or open candle")
        for r in rows:
            o,h,l,c,v=map(number,[r[k] for k in ("open","high","low","close","volume")])
            require(0<l<=min(o,c)<=max(o,c)<=h and v>=0 and int(r["trades"])>=0,"Invalid bar")
            if src=="binance_spot":
                require(0<=number(r["buy_base"])<=v and r["posted_ms"]==r["funding"]=="","Invalid spot flow")
            else:
                require(r["buy_base"]=="" and -1<number(r["funding"])<1 and
                        0<=int(r["posted_ms"])-int(r["t"])<HOUR,"Invalid funding time or unit")
    elif src=="sp500_monthly":
        ix=[]
        for row in rows:
            m=datetime.strptime(row["month"],"%Y-%m").replace(tzinfo=timezone.utc)
            ix.append(m.year*12+m.month)
            require(number(row["index"])>0 and int(m.timestamp()*1000)+32*DAY<=end,"Unfinished index observation")
        require(len(ix)==480 and ix==list(range(ix[0],ix[0]+480)),"Noncontiguous monthly data")
    else:
        require(set(r["period"] for r in rows)==set(PERIODS),"Missing or unexpected periods")
        for period,stop in periods(end):
            part=[r for r in rows if r["period"]==period]
            if src=="binance_prints":
                times=[int(r["event_ms"]) for r in part]
                seq=[int(r["sequence"]) for r in part]
                require(len(part)>=20 and times==sorted(times) and stop-TAPE_DURATION<=times[0]<times[-1]<stop,
                        f"{name} {period}: insufficient tape")
                require(seq==list(range(seq[0],seq[0]+len(seq))),"Trade ID gap")
                require(all(r["buyer_maker"] in ("0","1") and number(r["price"])>0 and number(r["qty"])>0 for r in part),"Invalid print")
            else:
                require([int(r["open_ms"]) for r in part]==list(range(stop-N_ROUNDS*ROUND,stop,ROUND)),"Incomplete market set")
                for row in part:
                    require(int(row["close_ms"])==int(row["open_ms"])+ROUND,"Bad event boundary")
                    if row["up"]=="":
                        require(row["resolved_ms"]=="","Unknown outcomes must remain unknown")
                    else:
                        require(row["up"] in ("0","1") and int(row["close_ms"])<=int(row["resolved_ms"])<=stop,"Invalid settlement")
                require(sum(r["up"]!="" for r in part)>=N_ROUNDS*0.8,"Insufficient resolved markets")
    return rows

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        raise ValueError("Unexpected data redirect")

class Client:
    def __init__(self):
        self.opener=urllib.request.build_opener(NoRedirect)
        self.requests=[]

    def get(self,endpoint,params=None,body=None,raw=False):
        require(endpoint in (SP_URL, HL, GAMMA,BINANCE+"time",BINANCE+"klines",BINANCE+"aggTrades"),"Unknown endpoint")
        url=endpoint+("?"+urllib.parse.urlencode(params,doseq=True) if params else "")
        headers={"User-Agent":"defiance-quant-bench/0.1 (+https://github.com/defiancelab/defiance-quant-bench)"}
        if body is not None:
            headers["Content-Type"]="application/json"
        req=urllib.request.Request(url,data=canonical(body).encode() if body else None,headers=headers)
        for attempt in range(3):
            try:
                t=millis()
                with self.opener.open(req,timeout=18) as resp:
                    data=resp.read(8_000_001)
                require(0<len(data)<=8_000_000,"Data response size outside limit")
                self.requests.append(dict(url=url,payload=body,requested_ms=t,received_ms=millis(),sha256=digest(data)))
                return data if raw else strict(data)
            except (urllib.error.URLError,TimeoutError) as e:
                if attempt==2 or getattr(e,"code",None) not in (None,429,500,502,503,504):
                    raise
                time.sleep(2**attempt)

def stock_example(client,end):
    rows=list(csv.DictReader(io.StringIO(client.get(SP_URL,raw=True).decode())))
    series=[(r["Date"][:7],r["SP500"]) for r in rows if epoch(r["Date"]+"T00:00:00Z")+32*DAY<=end]
    return series[-480:]

def spot(client,asset,end):
    start=end-N_HOURS*HOUR
    raw=client.get(BINANCE+"klines",dict(symbol=asset+"USDT",interval="1h",startTime=start,endTime=end-1,limit=N_HOURS))
    require(all(len(r)==12 and r[6]==r[0]+HOUR-1 for r in raw),"Partial OHLCV")
    return [(r[0],*r[1:6],r[8],r[9],"","") for r in raw]

def perp(client,coin,end):
    request=dict(coin=coin,startTime=end-N_HOURS*HOUR,endTime=end-1)
    data=client.get(HL,body={"type":"candleSnapshot","req":dict(request,interval="1h")})
    payments={}
    for offset in range(0,N_HOURS,480):
        t=request["startTime"]+offset*HOUR
        f=client.get(HL,body=dict(type="fundingHistory",coin=coin,startTime=t,endTime=min(end,t+480*HOUR)-1))
        for r in f:
            ts=int(r["time"])
            k=ts//HOUR*HOUR
            require(r["coin"]==coin and t<=ts<min(end,t+480*HOUR) and k not in payments,"Duplicate or wrong funding payment")
            payments[k]=(r["fundingRate"],ts)
    require(len(payments)==N_HOURS,"Incomplete hourly funding")
    out=[]
    for r in data:
        require(r["s"]==coin and r["i"]=="1h" and r["T"]==r["t"]+HOUR-1,"Wrong perpetual candle")
        out.append((r["t"],r["o"],r["h"],r["l"],r["c"],r["v"],r["n"],"",*payments[r["t"]]))
    return out

def tape(client,asset,end):
    out=[]
    for period,stop in periods(end):
        start=stop-TAPE_DURATION
        params=dict(startTime=start,endTime=stop-1)
        for _ in range(25):
            rs=client.get(BINANCE+"aggTrades",dict(symbol=asset+"USDT",limit=1000,**params))
            for r in rs:
                if r["T"]>=stop:
                    break
                require(type(r["m"]) is bool and start<=r["T"]<stop,"Unexpected print")
                out.append((period,r["T"],r["a"],r["p"],r["q"],int(r["m"])))
            if len(rs)<1000 or rs[-1]["T"]>=stop: break
            params={"fromId":rs[-1]["a"]+1}
        else:
            raise ValueError("Too many prints to verify this interval")
    return out

def rounds(client,asset,end):
    out=[]
    for period,stop in periods(end):
        grid=range(stop-ROUND*N_ROUNDS,stop,ROUND)
        expected={f"{asset.lower()}-updown-5m-{t//1000}":t for t in grid}
        batch=client.get(GAMMA,dict(slug=list(expected),closed="true",limit=N_ROUNDS))
        labels={}
        for row in batch:
            slug=row["slug"]
            require(slug in expected and slug not in labels,"Wrong or duplicate market")
            t=expected[slug]
            require(epoch(row["endDate"])==t+ROUND and row["closed"] is True,"Unexpected market timing")
            names=strict(row["outcomes"])
            values=[number(n) for n in strict(row["outcomePrices"])]
            resolved=row.get("closedTime")
            if sorted(names)!=["Down","Up"] or sorted(values)!=[0,1] or not resolved:
                continue
            if resolved.endswith("+00"):resolved+=":00"
            reported=epoch(resolved)
            if t+ROUND<=reported<=stop:
                labels[slug]=(reported,int(values[names.index("Up")]))
        for slug,ts in expected.items():
            out.append((period,ts,ts+ROUND,*labels.get(slug,("",""))))
    return out

def collect(target,until=None,example=False):
    """Create a new immutable directory. Never update a snapshot in place."""
    target=Path(target).resolve()
    require(not target.exists(),"Choose a new snapshot directory")
    c=Client()
    if example:
        end=epoch("2026-12-01T00:00:00Z")
    else:
        now=int(c.get(BINANCE+"time")["serverTime"])
        require(abs(millis()-now)<60_000,"Local and exchange clock disagree")
        end=epoch(until) if until else (now//HOUR-1)*HOUR
        require(end%HOUR==0 and end<=now-300_000,"Choose a closed hour with at least five minutes of slack")
    target.parent.mkdir(parents=True,exist_ok=True)
    temp=Path(tempfile.mkdtemp(prefix=".capture-",dir=target.parent))
    try:
        catalog={}
        def append(name,rows):
            blob=csv_bytes(SCHEMAS[SOURCES[name]],rows)
            validate(name,blob,end)
            (temp/name).write_bytes(blob)
            catalog[name]=dict(source=SOURCES[name],sha256=digest(blob),rows=len(rows))
            print(f"{name}  {len(rows):,} rows",flush=True)
        append("sp500.csv",stock_example(c,end))
        if not example:
            for a in SPOT:append(f"spot_{a}.csv",spot(c,a,end))
            for a in PERPS:append(f"perp_{a.replace(':','_')}.csv",perp(c,a,end))
            for a in ("BTC","ETH","SOL"):append(f"tape_{a}.csv",tape(c,a,end))
            for a in ("BTC","ETH"):append(f"rounds_{a}.csv",rounds(c,a,end))
        payload={"schema":1,"cutoff":iso(end),"sources":catalog}
        save(temp/"manifest.json",dict(payload,content_id=fingerprint(payload),requests=c.requests))
        verify(temp)
        require(not target.exists(),"Destination now exists")
        os.rename(temp,target)
    finally:
        if temp.exists():shutil.rmtree(temp)

def verify(root):
    root=Path(root)
    m=read(root/"manifest.json")
    require(m["schema"]==1 and fingerprint({k:m[k] for k in ("schema","cutoff","sources")})==m["content_id"],"Snapshot manifest mismatch")
    end=epoch(m["cutoff"])
    require(end%HOUR==0 and set(m["sources"]) in (set(SOURCES),{"sp500.csv"}),"Wrong snapshot shape")
    tables={}
    for name,item in m["sources"].items():
        path=root/name
        require(not path.is_symlink() and path.is_file() and path.stat().st_size<=30_000_000,"Invalid data file")
        blob=path.read_bytes()
        require(digest(blob)==item["sha256"] and item["source"]==SOURCES[name],f"{name}: content mismatch")
        tables[name]=validate(name,blob,end)
        require(len(tables[name])==item["rows"],"Row count changed")
    return m,tables
