"""Collect daily official listed and OTC snapshots; compute only verifiable streaks."""
import datetime as dt
import json
import pathlib
import urllib.request
from collections import defaultdict
ROOT=pathlib.Path(__file__).resolve().parent
TZ=dt.timezone(dt.timedelta(hours=8))
URLS={
 "TWSE":"https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
 "TPEx":"https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
 "listed":"https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
 "otc":"https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
}
def fetch(url):
    req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0","Accept":"application/json","Cache-Control":"no-cache"})
    with urllib.request.urlopen(req,timeout=30) as r: rows=json.load(r)
    if not isinstance(rows,list) or not rows or not isinstance(rows[0],dict): raise ValueError("Unexpected response")
    return rows
def date(v):
    s=str(v or "").replace("/","").replace("-","")
    if len(s)==7: s=str(int(s[:3])+1911)+s[3:]
    return dt.datetime.strptime(s,"%Y%m%d").date().isoformat()
def number(v):
    try:
        x=float(str(v).replace(",",""))
        return x if 0<x<float("inf") else None
    except (ValueError,TypeError): return None
def get(row,*keys):
    for k in keys:
        if k in row and row[k] not in (None,""): return row[k]
def read(path,default):
    try: return json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError): return default
def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
def collect():
    history=read(ROOT/"history.json",{})
    sources={}
    dates={}
    for market,universe in [("TWSE","listed"),("TPEx","otc")]:
        try:
            master=fetch(URLS[universe])
            allowed={str(get(r,"公司代號","SecuritiesCompanyCode","CompanyCode","Code") or "") for r in master}
            allowed={x for x in allowed if len(x)==4 and x.isdigit() and not x.startswith("00")}
            if not allowed: raise ValueError("No verified common-stock universe")
            rows=fetch(URLS[market])
            grouped=defaultdict(dict)
            for r in rows:
                code=str(get(r,"Code","SecuritiesCompanyCode","SecuritiesCode","股票代號","代號") or "")
                if code not in allowed: continue
                close=number(get(r,"ClosingPrice","Close","收盤","收盤價"))
                if close is None: continue
                try: day=date(get(r,"Date","日期","資料日期"))
                except (ValueError,TypeError): continue
                grouped[day][code]={"code":code,"name":str(get(r,"Name","CompanyName","SecuritiesCompanyName","SecuritiesName","股票名稱","名稱") or code),"close":close}
            if len(grouped)!=1: raise ValueError("Missing or mixed market dates")
            day,stocks=next(iter(grouped.items()))
            if not stocks: raise ValueError("No validated quotes")
            history.setdefault(market,{})[day]=stocks
            history[market]={k:history[market][k] for k in sorted(history[market])[-130:]}
            dates[market]=day
            sources[market]={"ok":True,"date":day,"count":len(stocks)}
        except Exception as e: sources[market]={"ok":False,"error":str(e)}
    write(ROOT/"history.json",history)
    out={}
    # Only streak rules in this first version. A missing day is not a flat price.
    for sid,n,up in [("up_2d",2,True),("up_3d",3,True),("down_2d",2,False),("down_3d",3,False)]:
        hits=[];eligible=0
        for market in dates:
            days=sorted(k for k in history[market] if k<=dates[market])[-n-1:]
            if len(days)<n+1: continue
            # Cannot prove exchange trading calendar continuity without calendar data.
            # Restrict to successive weekdays, skipping weekends only; holidays may
            # conservatively suppress a valid sequence, never bridge an unknown weekday.
            expected=dt.date.fromisoformat(days[-1])
            wanted=[expected.isoformat()]
            while len(wanted)<n+1:
                expected-=dt.timedelta(days=1)
                if expected.weekday()<5: wanted.append(expected.isoformat())
            if days!=list(reversed(wanted)): continue
            frames=[history[market][d] for d in days]
            for code,r in frames[-1].items():
                if not all(code in frame for frame in frames): continue
                eligible+=1
                prices=[frame[code]["close"] for frame in frames]
                if all((b>a if up else b<a) for a,b in zip(prices,prices[1:])):
                    hits.append({"code":code,"name":r["name"],"market":market})
        out[sid]={"status":"computed","count":len(hits),"hits":hits[:30],"eligible":eligible} if eligible else {"status":"unavailable","reason":"尚未累積足夠連續交易日快照，未計算"}
    write(ROOT/"signals.json",{"attempted_at":dt.datetime.now(TZ).isoformat(),"date":max(dates.values()) if dates else None,"sources":sources,"signals":out,"message":"初版僅計算連漲／連跌；處置及全額交割排除名單尚未接入，因此暫不發布命中結果。"})
    # Do not publish hits before exclusion data is validated.
    payload=read(ROOT/"signals.json",{})
    payload["signals"]={k:{"status":"unavailable","reason":"尚待驗證交易日與處置／全額交割排除名單；未發布訊號"} if v.get("status")=="computed" else v for k,v in out.items()}
    write(ROOT/"signals.json",payload)
if __name__=="__main__": collect()
