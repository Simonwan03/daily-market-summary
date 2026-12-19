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

FRED_GRAPH_CSV_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"


def _download_fred_csv(series_ids: list[str], lookback_days: int = 45) -> str:
    start_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    def _call() -> str:
        resp = requests.get(
            FRED_GRAPH_CSV_URL,
            params={"id": ",".join(series_ids), "cosd": start_date},
            headers={"Accept": "text/csv", "User-Agent": "daily-market-summary/1.0"},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.text

    return retry_call(
        _call,
        retries=2,
        delay=1.5,
        label=f"FRED CSV [{','.join(series_ids)}]",
    )


def parse_fred_csv(csv_text: str, series_ids: list[str]) -> dict[str, list[tuple[str, float]]]:
    """Parse FRED fredgraph.csv text into {series_id: [(YYYY-MM-DD, value), ...]}."""
    result: dict[str, list[tuple[str, float]]] = {sid: [] for sid in series_ids}
    if not csv_text or not csv_text.strip():
        return result

    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        return result

    date_col = None
    for candidate in ("observation_date", "DATE", reader.fieldnames[0]):
        if candidate in reader.fieldnames:
            date_col = candidate
            break
    if not date_col:
        return result

    for row in reader:
        obs_date = (row.get(date_col) or "").strip()[:10]
        if not obs_date:
            continue
        for sid in series_ids:
            raw_val = (row.get(sid) or "").strip()
            if not raw_val or raw_val == ".":
                continue
            val = safe_float(raw_val)
            if val is not None:
                result[sid].append((obs_date, val))

    return result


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
            error="FRED 未返回有效宏观数据",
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
    lookback_days: int = 45,
) -> tuple[list[AssetQuote], list[str]]:
    """Fetch daily macro series directly from FRED public CSV (no API key required)."""
    if not items:
        return [], []

    warnings: list[str] = []
    series_ids = [str(item.get("fred_id") or item["symbol"]).strip() for item in items]

    series_map: dict[str, list[tuple[str, float]]] = {sid: [] for sid in series_ids}
    try:
        csv_text = _download_fred_csv(series_ids, lookback_days=lookback_days)
        series_map = parse_fred_csv(csv_text, series_ids)
    except Exception as exc:  # noqa: BLE001
        logger.warning("FRED batch CSV fetch failed (%s); retrying per series.", exc)
        for sid in series_ids:
            try:
                single_csv = _download_fred_csv([sid], lookback_days=lookback_days)
                parsed = parse_fred_csv(single_csv, [sid])
                series_map[sid] = parsed.get(sid, [])
            except Exception as inner_exc:  # noqa: BLE001
                logger.warning("FRED fetch failed for %s: %s", sid, inner_exc)

    quotes: list[AssetQuote] = []
    yf_fallback_items: list[dict[str, Any]] = []

    for item, sid in zip(items, series_ids):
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
        warnings.append(f"FRED 暂未返回部分指标（{fb_names}），已自动回退 yfinance 兜底。")

        quote_by_sym = {q.symbol: q for q in quotes}
        quote_by_sym.update(fb_by_sym)
        quotes = [quote_by_sym[item["symbol"]] for item in items if item["symbol"] in quote_by_sym]

    return quotes, warnings


def fetch_fed_net_liquidity(lookback_days: int = 60) -> tuple[list[dict[str, str]], str | None]:
    """Compute Fed Net Liquidity = WALCL/1000 - WTREGEN/1000 - RRPONTSYD (in USD Billions).

    FRED native units:
    - WALCL (Fed Total Assets): Millions of USD
    - WTREGEN (Treasury General Account): Millions of USD
    - RRPONTSYD (Overnight Reverse Repo): Billions of USD
    """
    series_ids = ["WALCL", "WTREGEN", "RRPONTSYD"]
    try:
        csv_text = _download_fred_csv(series_ids, lookback_days=lookback_days)
        parsed = parse_fred_csv(csv_text, series_ids)
    except Exception as exc:  # noqa: BLE001
        msg = f"美联储净流动性（FRED）获取失败，已跳过：{exc}"
        logger.warning(msg)
        return [], msg

    walcl = parsed.get("WALCL", [])
    tga = parsed.get("WTREGEN", [])
    rrp = parsed.get("RRPONTSYD", [])
    if not walcl or not tga or not rrp:
        return [], None

    def _net_liq_bn(w_m: float, t_m: float, r_b: float) -> float:
        return (w_m / 1000.0) - (t_m / 1000.0) - r_b

    latest_date = max(walcl[-1][0], tga[-1][0], rrp[-1][0])
    latest_bn = _net_liq_bn(walcl[-1][1], tga[-1][1], rrp[-1][1])

    delta_str = ""
    if len(walcl) >= 2 and len(tga) >= 2 and len(rrp) >= 2:
        prev_w_date = walcl[-2][0]
        # Pick the RRP observation on or immediately before the previous WALCL date
        prev_rrp_val = rrp[0][1]
        for r_date, r_val in rrp:
            if r_date <= prev_w_date:
                prev_rrp_val = r_val
        prev_bn = _net_liq_bn(walcl[-2][1], tga[-2][1], prev_rrp_val)
        delta_bn = latest_bn - prev_bn
        delta_str = f"（周变动 {delta_bn:+.1f}B）"

    metrics = [
        {
            "label": "美联储净流动性",
            "value": f"${latest_bn / 1000.0:.2f}T{delta_str}",
        },
        {
            "label": "美联储总资产 / TGA / ON RRP",
            "value": (
                f"${walcl[-1][1] / 1e6:.2f}T / "
                f"${tga[-1][1] / 1000.0:.0f}B / "
                f"${rrp[-1][1]:.0f}B（{latest_date}）"
            ),
        },
    ]
    return metrics, None
