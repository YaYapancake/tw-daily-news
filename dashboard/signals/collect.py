"""Official end-of-day snapshots and four common-stock close streaks."""
import datetime as dt
import json
import pathlib
import re
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent
TZ = dt.timezone(dt.timedelta(hours=8))
TW = "https://www.twse.com.tw/rwd/zh"
TP = "https://www.tpex.org.tw/www/zh-tw"
MARKETS = ("TWSE", "TPEx")
RULES = {"up_2d": 2, "up_3d": 3, "down_2d": 2, "down_3d": 3}
MIN_COVERAGE = 0.90
URLS={
 "TWSE":"https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
 "TPEx":"https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes",
 "listed":"https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
 "otc":"https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as response:
        doc = json.load(response)
    if isinstance(doc, dict):
        require(doc.get("stat", "").lower() == "ok", "官方報表未成功")
    else:
        require(isinstance(doc, list) and doc, "官方清單無資料")
    return doc


def date(value):
    s = str(value).strip().replace("/", "").replace("-", "")
    require(s.isdigit() and len(s) in (7, 8), "日期格式錯誤")
    if len(s) == 7:
        s = str(int(s[:3]) + 1911) + s[3:]
    return dt.datetime.strptime(s, "%Y%m%d").date().isoformat()


def number(value):
    try:
        x = float(str(value).replace(",", ""))
        return x if 0 < x < float("inf") else None
    except (TypeError, ValueError):
        return None


def records(table, *columns):
    fields = [s.strip() for s in table["fields"]]
    rows = table["data"]
    require(rows and all(fields.count(c) == 1 for c in columns), "缺少報表資料或欄位")
    for key in ("total", "totalCount"):
        if key in table:
            require(int(table[key]) == len(rows), "報表筆數不符")
    indexes = [fields.index(c) for c in columns]
    for row in rows:
        require(len(row) == len(fields), "報表欄數不符")
        yield tuple(str(row[i]).strip() for i in indexes)


def calendar(year):
    tw = fetch(f"{TW}/holidaySchedule/holidaySchedule?response=json&date={year}0101")
    require(int(tw["queryYear"]) == year, "上市行事曆年度不符")
    closed, opened = set(), set()
    for raw, label in records(tw, "日期", "名稱"):
        day = dt.date.fromisoformat(date(raw))
        require(day.year == year and label, "無效行事曆")
        (opened if label.endswith(("開始交易日", "最後交易日", "補行交易日")) else closed).add(day)

    # TPEx publishes an HTML table inside JSON. Ignore bond-only rows and
    # include settlement-only dates in the note for the stock trading system.
    html = fetch(f"{TP}/bulletin/tradingDate?date={year}&response=json")["data"]["html"]
    require(f"民國{year-1911}年" in html, "上櫃行事曆年度不符")
    otc = set()
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", html, re.I | re.S):
        cells = [re.sub(r"<[^>]*>|\s+", "", cell) for cell in
                 re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.I | re.S)]
        if not cells or "債券" in cells[0]:
            continue
        if "股票交易系統" in cells[0] and "市場無交易" in cells[-1]:
            raw = cells[-1].split("市場無交易")[0]
        elif "交易日" in cells[0]:
            continue
        else:
            raw = next((c for c in cells if re.fullmatch(r"(?:\d+月\d+日)+", c)), "")
        for month, day in re.findall(r"(\d+)月(\d+)日", raw):
            otc.add(dt.date(year, int(month), int(day)))
    require(closed and opened and closed == otc and not closed & opened, "兩市休市表未吻合")
    return closed, opened


def sessions(today):
    result, calendars = [], {}
    day = today
    while len(result) < 4:
        if day.year not in calendars:
            calendars[day.year] = calendar(day.year)
        closed, opened = calendars[day.year]
        if day in opened or (day.weekday() < 5 and day not in closed):
            result.append(day.isoformat())
        day -= dt.timedelta(days=1)
    return result[::-1]


def universe(market):
    listed = market == "TWSE"
    master = fetch(URLS["listed" if listed else "otc"])
    codes, dr = set(), set()
    for row in master:
        code = row["公司代號" if listed else "SecuritiesCompanyCode"].strip()
        if re.fullmatch(r"[0-9]{4}", code) and not code.startswith("00"):
            codes.add(code)
            if listed and row["產業別"].strip() == "91":
                dr.add(code)  # keep the original snapshots, exclude depositary receipts from hits
    require(codes, "普通股名冊為空")
    return codes, dr


def snapshot(rows, codes):
    stocks = {}
    for code, name, price in rows:
        if code not in codes:
            continue
        close = number(price)
        if close is not None:
            require(code not in stocks, "行情代號重複")
            stocks[code] = {"code": code, "name": name or code, "close": close}
    # A truncated feed must not replace a full market. Individual gaps stay gaps.
    require(len(stocks) >= len(codes) * MIN_COVERAGE, "行情涵蓋率低於名冊九成")
    return stocks


def latest(market, codes, day):
    rows = fetch(URLS[market])
    require({date(r["Date"]) for r in rows} == {day}, "最新行情日期不符")
    keys = (("Code", "Name", "ClosingPrice") if market == "TWSE"
            else ("SecuritiesCompanyCode", "CompanyName", "Close"))
    return snapshot((tuple(r[k] for k in keys) for r in rows), codes)


def historical(market, codes, day):
    if market == "TWSE":
        doc = fetch(f"{TW}/afterTrading/MI_INDEX?date={day.replace('-', '')}&type=ALLBUT0999&response=json")
        table, = (t for t in doc["tables"] if "每日收盤行情" in t.get("title", ""))
        stamp = re.match(r"(\d+)年(\d+)月(\d+)日", table["title"])
        require(stamp and dt.date(int(stamp[1]) + 1911, int(stamp[2]), int(stamp[3])).isoformat() == day,
                "上市表格日期不符")
        rows = records(table, "證券代號", "證券名稱", "收盤價")
    else:
        doc = fetch(f"{TP}/afterTrading/otc?date={day.replace('-', '/')}&type=EW&response=json")
        table, = doc["tables"]
        require(date(table["date"]) == day, "上櫃表格日期不符")
        rows = records(table, "代號", "名稱", "收盤")
    require(date(doc["date"]) == day, "歷史行情日期不符")
    return snapshot(rows, codes)


def exclusions(market, day):
    """Use reports for the quote day, including positions expiring that day."""
    iso = dt.date.fromisoformat(day)
    compact, slash = iso.strftime("%Y%m%d"), iso.strftime("%Y/%m/%d")
    roc = f"{iso.year-1911}/{iso:%m/%d}"
    if market == "TWSE":
        p = fetch(f"{TW}/announcement/punish?startDate={compact}&endDate={compact}&response=json")
        require(f"({roc} 至 {roc})" in p["title"] and "total" in p, "上市處置日期或筆數未驗證")
        period = "處置起迄時間"
        f = fetch(f"{TW}/fullDelivery/TWT85U?date={compact}&response=json")
        require(date(f["date"]) == day and "變更交易" in f["title"] and "total" in f, "上市變更交易表不符")
        full = {c for c, in records(f, "證券代號")}
    else:
        doc = fetch(f"{TP}/bulletin/disposal?startDate={slash}&endDate={slash}&type=all&order=code&response=json")
        require(doc["date"] == f"{compact}~{compact}", "上櫃處置日期不符")
        p, = doc["tables"]
        require(date(p["startDate"]) == date(p["endDate"]) == day
                and p["searchArea"] == "全部上櫃有價證券", "上櫃處置查詢範圍不符")
        total = re.search(r"總累計次數[:：]\s*(\d+)", p["subtitle"])
        require(total and int(total[1]) == len(p["data"]), "上櫃處置筆數不符")
        period = "處置起訖時間"
        doc = fetch(f"{TP}/afterTrading/chtm?date={slash}&response=json")
        f, = doc["tables"]
        require(date(doc["date"]) == date(f["date"]) == day and "totalCount" in f, "上櫃變更交易表不符")
        full = set()
        for code, flag in records(f, "證券代號", "變更交易"):
            require(flag in ("", "Ｙ", "Y"), "未知變更交易註記")
            if flag:
                full.add(code)
    active = set()
    for code, span in records(p, "證券代號", period):
        start, end = re.split("[~～]", span)
        require(date(start) <= day <= date(end), "處置期間未涵蓋行情日")
        active.add(code)
    require(all(re.fullmatch("[A-Za-z0-9]+", c) for c in active | full), "無效排除代號")
    return active | full


def unavailable(reason):
    return {"status": "unavailable", "reason": reason}


def streaks(history, days, blocked):
    out = {}
    for sid, n in RULES.items():
        window = days[-n-1:]
        if len(window) != n+1 or any(not history[m].get(d) for m in MARKETS for d in window):
            out[sid] = unavailable("兩市連續交易日快照不足，未計算")
            continue
        hits = []
        eligible = 0
        for market in MARKETS:
            frames = [history[market][d] for d in window]
            for code, row in frames[-1].items():
                if code in blocked[market]:
                    continue
                prices = [number(frame.get(code, {}).get("close")) for frame in frames]
                if None in prices:
                    continue
                eligible += 1
                if all((b > a if sid.startswith("up_") else b < a) for a, b in zip(prices, prices[1:])):
                    hits.append({"code": code, "name": row["name"], "market": market})
        out[sid] = ({"status": "computed", "count": len(hits), "hits": hits[:30], "eligible": eligible}
                    if eligible else unavailable("無完整且符合資格的普通股，未計算"))
    return out


def write(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False),
                   encoding="utf-8")
    tmp.replace(path)


def collect():
    now = dt.datetime.now(TZ)
    path = ROOT / "history.json"
    sources, blocked = {}, {}
    day = None
    reason = "行事曆或歷史資料未通過驗證，未發布訊號"
    try:
        history = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        days = sessions(now.date())
        day = days[-1]
        for market in MARKETS:
            try:
                codes, dr = universe(market)
                current = latest(market, codes, day)
                frames = history.setdefault(market, {})
                require(not frames or max(frames) <= day, "行情日早於已存快照")
                if frames:
                    require(len(current) >= MIN_COVERAGE * len(frames[max(frames)]), "行情筆數異常縮減")
                frames[day] = current
                sources[market] = {"ok": True, "date": day, "count": len(current)}
                for d in reversed(days[:-1]):
                    try:
                        if d not in frames or len(frames[d]) < MIN_COVERAGE * len(codes):
                            frames[d] = historical(market, codes, d)
                    except Exception as error:
                        print(market, d, error)
                        # Keep old data on disk. Do not count a suspect frame.
                        if d in frames:
                            raise
                history[market] = {d: frames[d] for d in sorted(frames)[-130:]}
                blocked[market] = dr | exclusions(market, day)
            except Exception as error:
                print(market, error)
                sources.setdefault(market, {"ok": False, "error": str(error)})
        write(path, history)
        if len(blocked) == len(MARKETS):
            out = streaks(history, days, blocked)
        else:
            reason = "兩市行情、處置或全額交割名單未通過驗證，未發布訊號"
            out = {sid: unavailable(reason) for sid in RULES}
            if not all(sources[m]["ok"] for m in MARKETS):
                day = None
    except Exception as error:
        print(error)
        day = None
        out = {sid: unavailable(reason) for sid in RULES}
    count = sum(v["status"] == "computed" for v in out.values())
    message = (f"已計算 {count} 項連續漲跌訊號，已排除行情日處置及全額交割股。"
               if count else out["up_2d"]["reason"])
    write(ROOT / "signals.json", {"attempted_at": now.isoformat(), "date": day,
                                  "sources": sources, "signals": out, "message": message})


if __name__ == "__main__":
    collect()
