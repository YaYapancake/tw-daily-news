import json, urllib.request, pathlib, datetime, re
from concurrent.futures import ThreadPoolExecutor
ROOT=pathlib.Path(__file__).resolve().parent
TZ=datetime.timezone(datetime.timedelta(hours=8))
URLS={"stock":"https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL","nav":"https://mis.twse.com.tw/stock/data/all_etf.txt","dividend":"https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL","bond":"https://www.tpex.org.tw/openapi/v1/bond_ISSBD5_data"}
def fetch(pair):
    k,u=pair
    try:
        req=urllib.request.Request(u,headers={"User-Agent":"Mozilla/5.0","Accept":"application/json","Referer":"https://mis.twse.com.tw/stock/etf_nav.jsp?ex=tse"})
        with urllib.request.urlopen(req,timeout=35) as r: data=json.load(r)
        if not isinstance(data,dict if k=="nav" else list): raise ValueError("Unexpected data shape")
        if k!="nav" and (not data or not isinstance(data[0],dict)): raise ValueError("Empty or invalid list")
        return k,data,{"ok":True,"url":u}
    except Exception as e: return k,None,{"ok":False,"url":u,"error":str(e)}
def num(x):
    try:
        n=float(str(x).replace(",","").strip())
        return n if abs(n)<float("inf") else None
    except (ValueError,TypeError): return None
def main():
    with ThreadPoolExecutor(max_workers=4) as p: results=list(p.map(fetch,URLS.items()))
    data={k:d for k,d,s in results}; status={k:s for k,d,s in results}
    nav={}
    for g in (data["nav"] or {}).get("a1",[]):
        for r in g.get("msgArray",[]):
            if r.get("a"): nav[r["a"]]=num(r.get("f"))
    dividends={}
    today=datetime.datetime.now(TZ).date()
    def future_date(value):
        try:
            v=str(value)
            return len(v)==7 and datetime.date(int(v[:3])+1911,int(v[3:5]),int(v[5:]))>=today
        except (ValueError,TypeError): return False
    for d in data["dividend"] or []:
        if future_date(d.get("Date")) and "息" in str(d.get("Exdividend","")):
            dividends.setdefault(str(d.get("Code","")),[]).append(d)
    etfs=[]
    for d in data["stock"] or []:
        code=str(d.get("Code",""))
        if not re.fullmatch(r"00\d{2,4}[A-Z]?",code): continue
        close=num(d.get("ClosingPrice")); change=num(d.get("Change")); volume=num(d.get("TradeVolume")); value=num(d.get("TradeValue"))
        if close is None: continue
        prev=close-change if change is not None else None
        next_div=sorted(dividends.get(code,[]),key=lambda x:str(x.get("Date","")) )
        n=nav.get(code)
        etfs.append(dict(code=code,name=d.get("Name",""),date=d.get("Date"),close=close,change=change,pct=change/prev*100 if prev and prev>0 else None,lots=volume/1000 if volume is not None else None,value=value,nav=n,diff=close-n if n is not None else None,open=num(d.get("OpeningPrice")),high=num(d.get("HighestPrice")),low=num(d.get("LowestPrice")),trades=num(d.get("Transaction")),dividend_date=next_div[0].get("Date") if next_div else None,dividend_cash=num(next_div[0].get("CashDividend")) if next_div else None))
    stamp=datetime.datetime.now(TZ).isoformat()
    for key,rows,required in [("etf",etfs,"stock"),("cb",data["bond"] or [],"bond")]:
        path=ROOT/(key+".json")
        previous={}
        if path.exists():
            try: previous=json.loads(path.read_text(encoding="utf-8"))
            except Exception: pass
        fresh=bool(rows) and status[required]["ok"]
        payload={"generated_at":stamp if fresh else previous.get("generated_at"),"attempted_at":stamp,"fresh":fresh,"sources":status,"rows":rows if fresh else previous.get("rows",[])}
        path.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8")
        print(key,len(payload["rows"]),"fresh",fresh,"status",status[required])
if __name__=="__main__": main()
