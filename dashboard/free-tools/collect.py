"""Daily public data. A successful HTTP response is only transport evidence."""
import datetime as dt
import json
import math
import os
import pathlib
import re
import tempfile
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent
TZ = dt.timezone(dt.timedelta(hours=8))
URLS = {
    "stock": "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
    "nav": "https://mis.twse.com.tw/stock/data/all_etf.txt",
    "dividend": "https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL",
    "bond": "https://www.tpex.org.tw/openapi/v1/bond_ISSBD5_data",
}
FEEDS = {"etf": ("stock", "nav", "dividend"), "cb": ("bond",)}
DAY = dt.timedelta(days=1)


def parse_date(value):
    """7 digit ROC or 8 digit Gregorian, optionally separated by / or -."""
    m = re.fullmatch(r"([0-9]{3,4})([-/]?)([0-9]{2})\2([0-9]{2})", str(value).strip())
    if m:
        y, _, month, day = m.groups()
        try:
            return dt.date(int(y) + (1911 if len(y) == 3 else 0), int(month), int(day))
        except ValueError:
            pass
    return None


def load_calendar(path=ROOT / "calendar.json"):
    try:
        c = json.loads(path.read_text(encoding="utf-8"))
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", c["cutoff"]):
            raise ValueError("invalid cutoff")
        for y, days in c["closed_weekdays"].items():
            if not isinstance(days, list) or not days or any(not re.fullmatch(r"[0-9]{4}", d) or not parse_date(y + d) for d in days):
                raise ValueError("invalid calendar")
        for name in ("extra_open", "extra_closed"):
            if not isinstance(c[name], list) or any(not parse_date(d) or parse_date(d).isoformat() != d for d in c[name]):
                raise ValueError("invalid exception")
        return c
    except (OSError, AttributeError, TypeError, KeyError, ValueError):
        return None


def is_open(d, c):
    if not c or str(d.year) not in c["closed_weekdays"]:
        return None
    if d.isoformat() in c["extra_closed"]:
        return False
    if d.isoformat() in c["extra_open"]:
        return True
    return d.weekday() < 5 and d.strftime("%m%d") not in c["closed_weekdays"][str(d.year)]


def market(now, c):
    local = now.astimezone(TZ)
    d = local.date()
    opened = is_open(d, c)
    if opened is None:
        return "unknown", None
    if opened and local.time() >= dt.time.fromisoformat(c["cutoff"]):
        return "after_close", d
    phase = "before_close" if opened else "closed"
    for _ in range(31):
        d -= DAY
        active = is_open(d, c)
        if active is None:
            break
        if active:
            return phase, d
    return phase, None


def fetch(pair):
    k, url = pair
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0", "Accept": "application/json",
            "Referer": "https://mis.twse.com.tw/stock/etf_nav.jsp?ex=tse"})
        with urllib.request.urlopen(req, timeout=35) as response:
            data = json.load(response)
        return k, data, {"url": url, "ok": True}
    except Exception as exc:
        error = str(exc) or type(exc).__name__
        timeout = isinstance(exc, TimeoutError) or re.search("timed out|timeout", error, re.I)
        return k, None, {"url": url, "ok": False, "error": error[:300],
                         "reason": "timeout" if timeout else "fetch_error"}


def num(x):
    try:
        value = float(str(x).replace(",", "").strip())
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def objects(raw):
    if not isinstance(raw, list) or not raw or not all(isinstance(x, dict) for x in raw):
        raise ValueError("empty or invalid list")
    return raw


def parse_nav(raw):
    values = {}
    if not isinstance(raw, dict):
        raise ValueError("invalid NAV")
    for group in objects(raw.get("a1")):
        items = group.get("msgArray")
        if items == []:
            continue
        for row in objects(items):
            price = num(row.get("f"))
            if row.get("a") and price is not None and price > 0:
                values[str(row["a"])] = price
    if not values:
        raise ValueError("no usable NAV")
    return values


def parse_dividends(raw, today):
    result = {}
    for r in objects(raw):
        day = parse_date(r.get("Date"))
        if not day or not r.get("Code") or "Exdividend" not in r:
            raise ValueError("invalid dividend record")
        code = str(r["Code"])
        if day >= today and "息" in str(r["Exdividend"]):
            if code not in result or day < parse_date(result[code]["Date"]):
                result[code] = r
    return result


def parse_stocks(raw, nav, dividends):
    rows = []
    for d in objects(raw):
        code = str(d.get("Code") or "").strip()
        if not code:
            raise ValueError("missing stock code")
        if not re.fullmatch(r"00[0-9]{2,4}[A-Z]?", code):
            continue
        close, change = num(d.get("ClosingPrice")), num(d.get("Change"))
        volume = num(d.get("TradeVolume"))
        prev = close - change if close is not None and change is not None else None
        div, n = dividends.get(code, {}), nav.get(code)
        rows.append(dict(code=code, name=d.get("Name", ""), date=d.get("Date"),
                         close=close, change=change, pct=change / prev * 100 if prev and prev > 0 else None,
                         lots=volume / 1000 if volume is not None else None, value=num(d.get("TradeValue")),
                         nav=n, diff=close - n if n is not None and close is not None else None,
                         open=num(d.get("OpeningPrice")), high=num(d.get("HighestPrice")),
                         low=num(d.get("LowestPrice")), trades=num(d.get("Transaction")),
                         dividend_date=div.get("Date"), dividend_cash=num(div.get("CashDividend"))))
    return rows


def transform(data, sources, today):
    """Isolate parser errors, including optional endpoints."""
    def read(k, parser, default):
        if sources[k]["ok"]:
            try:
                return parser(data[k])
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
                sources[k].update(ok=False, reason="invalid_response", error=str(exc)[:300])
        return default

    nav = read("nav", parse_nav, {})
    dividends = read("dividend", lambda raw: parse_dividends(raw, today), {})
    etfs = read("stock", lambda raw: parse_stocks(raw, nav, dividends), [])
    if etfs and sources["nav"]["ok"]:
        count = sum(r["nav"] is not None for r in etfs)
        sources["nav"]["matched"] = count
        if not count:
            sources["nav"].update(ok=False, reason="no_matches", error="no ETF NAV matches")
    return {"etf": etfs, "cb": read("bond", objects, [])}


def inspect_rows(key, rows, today, c):
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return None, {}, "empty"
    field = "date" if key == "etf" else "Date"
    dates = [parse_date(r.get(field)) for r in rows]
    counts = dict(Counter(d.isoformat() if d else "invalid" for d in dates))
    if None in dates:
        return None, counts, "invalid_date"
    if len(counts) != 1:
        return None, counts, "mixed_dates"
    day = dates[0]
    if day > today:
        return None, counts, "future_date"
    if key == "etf":
        if is_open(day, c) is False:
            return None, counts, "non_trading_date"
        codes = {str(r.get("code") or "").strip() for r in rows}
        if "" in codes or len(codes) != len(rows):
            return None, counts, "invalid_codes"
        if any((num(r.get("close")) or 0) <= 0 for r in rows):
            return None, counts, "invalid_close"
    elif any(not {"BondCode", "OutstandingAmount", "Conversion/ExchangePriceAtIssuance"} <= r.keys()
             for r in rows):
        return None, counts, "invalid_bond"
    elif not any(str(r.get("BondCode") or "").strip()
                 and (num(r["OutstandingAmount"]) or 0) > 0
                 and (num(r["Conversion/ExchangePriceAtIssuance"]) or 0) > 0 for r in rows):
        return None, counts, "no_candidates"
    return day, counts, None


def evaluate(key, rows, sources, previous, now, calendar):
    now = now.astimezone(TZ)
    stamp, today = now.isoformat(), now.date()
    phase, expected = market(now, calendar)
    primary, *aux = FEEDS[key]
    source = {k: sources[k].copy() for k in FEEDS[key]}
    required = source[primary]
    failed = [k for k in aux if not source[k].get("ok")]
    old = previous.get("rows", [])
    old_day, _, old_error = inspect_rows(key, old, today, calendar)
    candidate, counts, problem = inspect_rows(key, rows, today, calendar)
    if not required.get("ok"):
        timeout = re.search("timeout|timed out", str(required.get("error")), re.I)
        problem = required.get("reason") or ("timeout" if timeout else "fetch_error")
    elif not problem:
        if old_day and candidate < old_day:
            problem = "regression"
        elif old_day and len(rows) < len(old) * 0.8:
            problem = "count_drop"
        elif old_day == candidate and failed and not previous.get("missing_sources"):
            problem = "same_day_partial"
        elif key == "etf" and phase == "before_close" and candidate == today:
            problem = "unconfirmed_close"

    # Avoid re-stamping the same old session, including new NAV alongside old closes.
    repeat = bool(not problem and candidate == old_day and expected and candidate < expected)
    kept = bool((problem and old_day) or repeat)
    chosen = old if kept else ([] if problem else rows)
    day = old_day if kept else (None if problem else candidate)
    generated = previous.get("generated_at") if kept else (stamp if chosen else None)
    missing = previous.get("missing_sources", []) if kept else failed
    if not day:
        currency = "unavailable"
    elif not expected:
        currency = "unknown"
    elif day < expected:
        currency = "stale"
    elif day == today and phase == "after_close":
        currency = "current"
    elif phase == "closed":
        currency = "closed"
    else:
        currency = "before_close"
    if problem == "same_day_partial":
        state = "partial"
    elif problem:
        state = "fallback" if kept else "unavailable"
    elif failed and currency == "current":
        state = "partial"
    else:
        state = currency
    # Only compare same-session prices. Never carry a failed add-on into a new day.
    if key == "etf" and chosen and not kept and state != "current":
        chosen = [dict(r, diff=None) for r in chosen]
    return dict(schema_version=2, generated_at=generated, attempted_at=stamp,
                data_date=day.isoformat() if day else None,
                expected_date=expected.isoformat() if expected else None,
                market_phase=phase, currency=currency, status=state,
                fresh=state == "current", retained_previous=kept,
                reason="unchanged_stale" if repeat else problem, partial=bool(failed or missing), failed_optional=failed,
                missing_sources=missing, sources=source, received_dates=counts,
                received_count=len(rows), previous_error=old_error if old else None, rows=chosen)


def save(path, payload):
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
            tmp = pathlib.Path(f.name)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        tmp.chmod(0o644)
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def main(root=ROOT, now=None, fetcher=fetch):
    calendar = load_calendar()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(fetcher, URLS.items()))
    now = (now or dt.datetime.now(TZ)).astimezone(TZ)
    sources = {k: s for k, _, s in results}
    datasets = transform({k: d for k, d, _ in results}, sources, now.date())
    for key, rows in datasets.items():
        path = root / (key + ".json")
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(previous, dict):
                raise ValueError("invalid previous JSON")
        except FileNotFoundError:
            previous = {}
        except ValueError as e:
            print(key, "invalid cache:", e)
            previous = {}
        payload = evaluate(key, rows, sources, previous, now, calendar)
        save(path, payload)
        print(key, len(payload["rows"]), payload["status"], "data", payload["data_date"],
              "expected", payload["expected_date"], "reason", payload["reason"],
              "optional errors", payload["failed_optional"])


if __name__ == "__main__":
    main()
