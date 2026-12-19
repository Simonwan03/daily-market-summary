from __future__ import annotations

import csv
import io
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from src.fetchers.utils import retry_call, safe_float
from src.models import AssetQuote

logger = logging.getLogger(__name__)

TREASURY_YIELD_CSV_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all"
)
NYFED_EFFR_URL = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/15.json"
NYFED_SOFR_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/15.json"
NYFED_RRP_URL = "https://markets.newyorkfed.org/api/rp/reverserepo/propositions/search.json"
FISCAL_TGA_URL = (
    "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/"
    "v1/accounting/dts/operating_cash_balance"
)

_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "text/csv,application/json,*/*",
}


def _parse_treasury_date(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def parse_treasury_csv(csv_text: str, column_map: dict[str, str]) -> dict[str, list[tuple[str, float]]]:
    """Parse home.treasury.gov daily yield CSV into ascending {series_id: [(YYYY-MM-DD, val)]}.

    ``column_map`` maps canonical series ID -> upper-case CSV column header
    (e.g., ``{"DGS2": "2 YR", "DGS10": "10 YR", "DGS30": "30 YR"}``).
    """
    by_series: dict[str, dict[str, float]] = {sid: {} for sid in column_map}
    if not csv_text or not csv_text.strip():
        return {sid: [] for sid in column_map}

    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        return {sid: [] for sid in column_map}

    # Case-insensitive header lookup
    header_lookup = {h.strip().upper(): h for h in reader.fieldnames if h}
    date_header = header_lookup.get("DATE") or reader.fieldnames[0]

    for row in reader:
        obs_date = _parse_treasury_date(row.get(date_header) or "")
        if not obs_date:
            continue
        for sid, target_col_upper in column_map.items():
            actual_col = header_lookup.get(target_col_upper.upper())
            if not actual_col:
                continue
            val = safe_float((row.get(actual_col) or "").strip())
            if val is not None:
                by_series[sid][obs_date] = val

    return {
        sid: sorted(date_map.items(), key=lambda kv: kv[0])
        for sid, date_map in by_series.items()
    }


def _fetch_treasury_curve_csv(curve_type: str, year: int) -> str:
    url = TREASURY_YIELD_CSV_URL.format(year=year)

    def _call() -> str:
        resp = requests.get(
            url,
            params={
                "type": curve_type,
                "field_tdr_date_value": str(year),
                "_format": "csv",
            },
            headers=_BROWSER_HEADERS,
            timeout=15,
        )
        resp.raise_for_status()
        return resp.text

    return retry_call(_call, retries=2, delay=1.0, label=f"US Treasury {curve_type} ({year})")


def _fetch_treasury_series_with_prev_year(
    curve_type: str,
    column_map: dict[str, str],
    ref_year: int | None = None,
) -> dict[str, list[tuple[str, float]]]:
    """Fetch current year's Treasury curve CSV, merging previous year if early in January."""
    year = ref_year or datetime.now(timezone.utc).year
    merged: dict[str, dict[str, float]] = {sid: {} for sid in column_map}

    try:
        curr_csv = _fetch_treasury_curve_csv(curve_type, year)
        for sid, pts in parse_treasury_csv(curr_csv, column_map).items():
            for d, v in pts:
                merged[sid][d] = v
    except Exception as exc:  # noqa: BLE001
        logger.warning("US Treasury %s (%d) fetch failed: %s", curve_type, year, exc)

    # If fewer than 10 observations (e.g., early January), also pull previous year
    min_len = min((len(m) for m in merged.values()), default=0)
    if min_len < 10:
        try:
            prev_csv = _fetch_treasury_curve_csv(curve_type, year - 1)
            for sid, pts in parse_treasury_csv(prev_csv, column_map).items():
                for d, v in pts:
                    merged[sid].setdefault(d, v)
        except Exception as exc:  # noqa: BLE001
            logger.warning("US Treasury %s (%d) fallback failed: %s", curve_type, year - 1, exc)

    return {
        sid: sorted(date_map.items(), key=lambda kv: kv[0])
        for sid, date_map in merged.items()
    }


def _fetch_nyfed_ref_rate(url: str, label: str) -> list[tuple[str, float]]:
    def _call() -> dict[str, Any]:
        resp = requests.get(url, headers=_BROWSER_HEADERS, timeout=15)
        resp.raise_for_status()
        return resp.json()

    try:
        payload = retry_call(_call, retries=2, delay=1.0, label=label)
    except Exception as exc:  # noqa: BLE001
        logger.warning("%s fetch failed: %s", label, exc)
        return []

    pts: dict[str, float] = {}
    for row in payload.get("refRates") or []:
        d = str(row.get("effectiveDate", ""))[:10]
        v = safe_float(row.get("percentRate"))
        if d and v is not None:
            pts[d] = v
    return sorted(pts.items(), key=lambda kv: kv[0])


def _compute_diff_series(
    series_a: list[tuple[str, float]],
    series_b: list[tuple[str, float]],
) -> list[tuple[str, float]]:
    """Compute (A - B) on matching dates in ascending date order."""
    map_b = dict(series_b)
    return [
        (d, round(val_a - map_b[d], 4))
        for d, val_a in series_a
        if d in map_b
    ]


def _quote_from_series(
    points: list[tuple[str, float]],
    item: dict[str, Any],
    market_key: str,
) -> AssetQuote:
    symbol = item["symbol"]
    name = item.get("name", symbol)
    unit = item.get("unit", "%")
    is_indicator = bool(item.get("is_indicator", True))

    if not points:
        return AssetQuote(
            symbol=symbol,
            name=name,
            market_key=market_key,
            unit=unit,
            is_indicator=is_indicator,
            status="error",
            error="美国财政部 / 纽约联储未返回有效数据",
        )

    as_of_date, price = points[-1]
    prev_close = points[-2][1] if len(points) >= 2 else None
    change = (price - prev_close) if prev_close is not None else None

    # Avoid misleadingly huge percentage swings for spreads/real yields near 0
    if change is not None and prev_close is not None and abs(prev_close) >= 0.05:
        change_pct: float | None = (change / abs(prev_close)) * 100.0
    else:
        change_pct = None

    history_points = [val for _, val in points[-10:]]

    return AssetQuote(
        symbol=symbol,
        name=name,
        market_key=market_key,
        price=price,
        prev_close=prev_close,
        change=change,
        change_pct=change_pct,
        unit=unit,
        as_of_date=as_of_date,
        history_7d=history_points,
        is_indicator=is_indicator,
        status="ok",
    )


def fetch_fred_quotes(
    items: list[dict[str, Any]],
    market_key: str = "rates",
    lookback_days: int = 45,  # kept for backwards compatibility
) -> tuple[list[AssetQuote], list[str]]:
    """Fetch official US Treasury yields, TIPS real yields, breakeven inflation, and NY Fed rates.

    Uses direct US Treasury (home.treasury.gov) and New York Fed (markets.newyorkfed.org)
    official endpoints rather than fredgraph.csv, which is blocked/timed-out by Akamai WAF
    on cloud/GitHub Actions IPs.
    """
    del lookback_days
    if not items:
        return [], []

    warnings: list[str] = []
    wanted_ids = {str(item.get("fred_id") or item["symbol"]).strip().upper() for item in items}

    series_map: dict[str, list[tuple[str, float]]] = {}

    nominal_needed = bool(
        wanted_ids & {"DGS3M", "DGS2", "DGS5", "DGS10", "DGS30", "T10Y2Y", "T10YIE"}
    )
    real_needed = bool(wanted_ids & {"DFII5", "DFII10", "DFII30", "T10YIE"})

    if nominal_needed:
        nominal_map = _fetch_treasury_series_with_prev_year(
            "daily_treasury_yield_curve",
            {
                "DGS3M": "3 MO",
                "DGS2": "2 YR",
                "DGS5": "5 YR",
                "DGS10": "10 YR",
                "DGS30": "30 YR",
            },
        )
        series_map.update(nominal_map)
        if nominal_map.get("DGS10") and nominal_map.get("DGS2"):
            series_map["T10Y2Y"] = _compute_diff_series(
                nominal_map["DGS10"], nominal_map["DGS2"]
            )

    if real_needed:
        real_map = _fetch_treasury_series_with_prev_year(
            "daily_treasury_real_yield_curve",
            {
                "DFII5": "5 YR",
                "DFII10": "10 YR",
                "DFII30": "30 YR",
            },
        )
        series_map.update(real_map)
        if series_map.get("DGS10") and real_map.get("DFII10"):
            series_map["T10YIE"] = _compute_diff_series(
                series_map["DGS10"], real_map["DFII10"]
            )

    if "EFFR" in wanted_ids:
        series_map["EFFR"] = _fetch_nyfed_ref_rate(NYFED_EFFR_URL, "NY Fed EFFR")

    if "SOFR" in wanted_ids:
        series_map["SOFR"] = _fetch_nyfed_ref_rate(NYFED_SOFR_URL, "NY Fed SOFR")

    quotes: list[AssetQuote] = []
    yf_fallback_items: list[dict[str, Any]] = []

    for item in items:
        sid = str(item.get("fred_id") or item["symbol"]).strip().upper()
        quote = _quote_from_series(series_map.get(sid, []), item, market_key)
        if quote.status == "ok":
            quotes.append(quote)
        elif item.get("yf_fallback"):
            yf_fallback_items.append(item)
        else:
            quotes.append(quote)

    if yf_fallback_items:
        from src.fetchers.yf_fetcher import fetch_yf_quotes

        fb_configs = [
            {
                "symbol": item["yf_fallback"],
                "name": item.get("name", item["symbol"]),
                "unit": item.get("unit", "%"),
                "is_indicator": bool(item.get("is_indicator", True)),
                "_orig_symbol": item["symbol"],
            }
            for item in yf_fallback_items
        ]
        fb_quotes = fetch_yf_quotes(fb_configs, market_key=market_key)
        fb_by_sym: dict[str, AssetQuote] = {}
        for cfg, q in zip(fb_configs, fb_quotes):
            q.symbol = cfg["_orig_symbol"]
            fb_by_sym[q.symbol] = q

        fb_names = ", ".join(item.get("name", item["symbol"]) for item in yf_fallback_items)
        warnings.append(f"官方利率接口暂未返回部分指标（{fb_names}），已自动回退 yfinance 兜底。")

        quote_by_sym = {q.symbol: q for q in quotes}
        quote_by_sym.update(fb_by_sym)
        quotes = [quote_by_sym[item["symbol"]] for item in items if item["symbol"] in quote_by_sym]

    return quotes, warnings


def fetch_fed_net_liquidity(lookback_days: int = 30) -> tuple[list[dict[str, str]], str | None]:
    """Fetch daily US Treasury TGA balance and NY Fed ON RRP from official public APIs.

    - TGA Closing Balance: US Treasury Fiscal Data API (native unit: Millions of USD)
    - ON RRP Accepted Amount: NY Fed Markets API (native unit: USD Dollars)
    """
    metrics: list[dict[str, str]] = []
    errors: list[str] = []

    # 1. US Treasury TGA Closing Balance (official Fiscal Data API)
    try:
        def _call_tga() -> dict[str, Any]:
            resp = requests.get(
                FISCAL_TGA_URL,
                params={
                    "filter": "account_type:eq:Treasury General Account (TGA) Closing Balance",
                    "sort": "-record_date",
                    "page[size]": "10",
                },
                headers=_BROWSER_HEADERS,
                timeout=15,
            )
            resp.raise_for_status()
            return resp.json()

        tga_payload = retry_call(_call_tga, retries=2, delay=1.0, label="US Fiscal Data TGA")
        tga_rows = []
        for row in tga_payload.get("data") or []:
            d = str(row.get("record_date", ""))[:10]
            # On the "TGA Closing Balance" row, Fiscal Data stores the figure in open_today_bal (Millions USD)
            val_m = safe_float(row.get("close_today_bal")) or safe_float(row.get("open_today_bal"))
            if d and val_m is not None:
                tga_rows.append((d, val_m / 1000.0))  # convert Millions -> Billions
        if tga_rows:
            latest_d, latest_b = tga_rows[0]
            delta_str = ""
            if len(tga_rows) >= 5:
                delta_b = latest_b - tga_rows[4][1]
                delta_str = f"（5日变动 {delta_b:+.1f}B）"
            metrics.append(
                {
                    "label": "财政部 TGA 账户余额",
                    "value": f"${latest_b:,.1f}B{delta_str}（{latest_d}）",
                }
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Fiscal Data TGA fetch failed: %s", exc)
        errors.append(f"TGA: {exc}")

    # 2. NY Fed Overnight Reverse Repo (ON RRP)
    try:
        start_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

        def _call_rrp() -> dict[str, Any]:
            resp = requests.get(
                NYFED_RRP_URL,
                params={"startDate": start_date},
                headers=_BROWSER_HEADERS,
                timeout=15,
            )
            resp.raise_for_status()
            return resp.json()

        rrp_payload = retry_call(_call_rrp, retries=2, delay=1.0, label="NY Fed ON RRP")
        rrp_rows: list[tuple[str, float]] = []
        for op in (rrp_payload.get("repo") or {}).get("operations") or []:
            if op.get("operationType") != "Reverse Repo":
                continue
            d = str(op.get("operationDate", ""))[:10]
            amt_usd = safe_float(op.get("totalAmtAccepted"))
            if d and amt_usd is not None:
                rrp_rows.append((d, amt_usd / 1e9))  # Dollars -> Billions
        rrp_rows.sort(key=lambda kv: kv[0], reverse=True)
        if rrp_rows:
            latest_d, latest_b = rrp_rows[0]
            delta_str = ""
            if len(rrp_rows) >= 2:
                delta_b = latest_b - rrp_rows[1][1]
                delta_str = f"（日变动 {delta_b:+.1f}B）"
            metrics.append(
                {
                    "label": "美联储隔夜逆回购 (ON RRP)",
                    "value": f"${latest_b:,.2f}B{delta_str}（{latest_d}）",
                }
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("NY Fed ON RRP fetch failed: %s", exc)
        errors.append(f"ON RRP: {exc}")

    warn = f"美元流动性部分指标获取失败（{'; '.join(errors)}）" if (errors and not metrics) else None
    return metrics, warn
