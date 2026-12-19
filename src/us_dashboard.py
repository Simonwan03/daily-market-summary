"""US close-to-close analytics. SPY sessions are the common observation calendar."""
from datetime import time, timedelta
import json
import logging
from math import isfinite
from pathlib import Path
from statistics import median, mean
from zoneinfo import ZoneInfo

SECTORS = dict(zip("XLK XLC XLY XLP XLF XLV XLI XLE XLB XLU XLRE".split(),
                   "信息技术 通信服务 可选消费 必需消费 金融 医疗保健 工业 能源 原材料 公用事业 房地产".split()))
STYLES = {"QQQ": "纳指100", "IWM": "小盘", "RSP": "等权", "SMH": "半导体"}
PERIODS = {"1D": 1, "5D": 5, "1M": 21, "3M": 63}


def close_cutoff(now):
    ny = now.astimezone(ZoneInfo("America/New_York"))
    day = ny.date() - timedelta(days=ny.time() < time(16, 15))
    while day.weekday() > 4:
        day -= timedelta(days=1)
    return day.isoformat()


def history(symbols, cutoff, cache: Path):
    """Reuse a daily snapshot. Refresh full series together to handle splits."""
    import yfinance as yf

    try:
        saved = json.loads(cache.read_text())
    except (OSError, ValueError):
        saved = {}
    previous = saved.get("bars", {})
    bars = {}
    if saved.get("cutoff") == cutoff:
        bars = {s: rows for s, rows in previous.items()
                if s in symbols and rows and max(rows) == cutoff}
    needed = sorted(symbols - bars.keys())
    if not needed:
        return bars
    for i in range(0, len(needed), 40):
        batch = needed[i:i+40]
        try:
            frame = yf.download(batch, period="2y", group_by="ticker", threads=5,
                                auto_adjust=False, progress=False, timeout=10)
        except Exception:
            logging.exception("US daily batch unavailable")
            continue
        for ticker in batch:
            if ticker not in frame:
                continue
            rows = {}
            for stamp, row in frame[ticker][["Close", "Volume"]].dropna(subset=["Close"]).iterrows():
                day = stamp.date().isoformat()
                price, volume = row
                if day <= cutoff and isfinite(price) and price > 0:
                    rows[day] = [float(price), int(volume) if isfinite(volume) and volume >= 0 else None]
            if rows:
                bars[ticker] = rows
    for ticker, rows in previous.items():
        if ticker in symbols and rows and max(rows) <= cutoff and (not bars.get(ticker) or max(rows) > max(bars[ticker])):
            bars[ticker] = rows
    if bars.get("SPY"):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"cutoff": cutoff, "bars": bars}, allow_nan=False))
    return bars


def pct(a, b):
    return round((a / b - 1) * 100, 4) if a and b else None


def analyze(bars, maps):
    days = sorted(bars.get("SPY", {}))
    if len(days) < 2:
        return {}
    day = days[-1]
    prior_year = next((d for d in reversed(days) if d[:4] < day[:4]), None)
    starts = {key: days[-n-1] if len(days) > n else None for key, n in PERIODS.items()}
    starts["YTD"] = prior_year

    def close(symbol, date):
        return bars.get(symbol, {}).get(date, [None])[0]

    def returns(symbol):
        return {key: pct(close(symbol, day), close(symbol, start)) for key, start in starts.items()}

    spy = returns("SPY")
    sectors = []
    for symbol, name in SECTORS.items():
        values = returns(symbol)
        edge = values["1M"] - spy["1M"] if None not in (values["1M"], spy["1M"]) else None
        sectors.append(dict(symbol=symbol, name=name, changes=values, edge=edge))
    sectors.sort(key=lambda s: s["changes"]["1D"] if s["changes"]["1D"] is not None else -999, reverse=True)
    styles = []
    for symbol, label in STYLES.items():
        points = [close(symbol, d) / close("SPY", d) for d in days[-64:] if close(symbol, d)]
        if len(points) == 64:
            styles.append(dict(symbol=symbol, label=label, points=points,
                               month=pct(points[-1], points[-22]), quarter=pct(points[-1], points[0])))

    breadth, stocks, movers = [], {}, []
    for dataset in maps:
        rows = []
        for tile in dataset.tiles:
            symbol = tile.symbol.replace(".", "-")
            changes = returns(symbol)
            if changes["1D"] is None:
                continue
            rows.append(changes["1D"])
            if tile.symbol in stocks:
                continue
            series = bars[symbol]
            prices = [close(symbol, d) for d in days[-252:]]
            last = prices[-1]
            flags = {}
            for n in (20, 50, 200):
                if len(prices) >= n and all(prices[-n:]):
                    flags[f"MA{n}"] = last > mean(prices[-n:])
            if len(prices) == 252 and all(prices):
                flags["high"] = last >= max(prices)
                flags["low"] = last <= min(prices)
            stocks[tile.symbol] = dict(changes=changes, price=last, flags=flags)
            volumes = [series.get(d, [None, None])[1] for d in days[-21:]]
            rvol = None
            if len(volumes) == 21 and None not in volumes and sum(volumes[:-1]):
                rvol = volumes[-1] / mean(volumes[:-1])
            breakout = len(prices) >= 21 and all(prices[-21:]) and last > max(prices[-21:-1])
            if breakout or (rvol is not None and rvol >= 2):
                movers.append(dict(symbol=tile.symbol, sector=tile.sector, price=last,
                                   change=changes["1D"], rvol=rvol, breakout=breakout))
        flags = [stocks[t.symbol]["flags"] for t in dataset.tiles if t.symbol in stocks]
        metrics = {}
        for key in ("MA20", "MA50", "MA200", "high", "low"):
            valid = [item[key] for item in flags if key in item]
            metrics[key] = [sum(valid), len(valid)]
        breadth.append(dict(key=dataset.key, total=len(dataset.tiles), valid=len(rows),
                            up=sum(v > 0 for v in rows), down=sum(v < 0 for v in rows),
                            median=median(rows) if rows else None, metrics=metrics))
    core = [dict(symbol=s, price=close(s, day), change=returns(s)["1D"])
            for s in ("SPY", "QQQ", "IWM", "RSP", "^VIX", "^TNX")]
    return dict(day=day, core=core, sectors=sectors, styles=styles, stocks=stocks,
                breadth=breadth, movers=sorted(movers, key=lambda x: x["rvol"] or 0, reverse=True))


def build_dashboard(maps, now):
    symbols = {t.symbol.replace(".", "-") for m in maps for t in m.tiles}
    symbols.update(SECTORS, STYLES, ["SPY", "^VIX", "^TNX"])
    return analyze(history(symbols, close_cutoff(now), Path(".cache/us/bars.json")), maps)
