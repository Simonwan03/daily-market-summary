from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import requests

from src.fetchers.utils import retry_call, safe_float
from src.fetchers.yf_fetcher import fetch_yf_quotes
from src.models import AssetQuote

logger = logging.getLogger(__name__)

COINGECKO_MARKETS_URL = "https://api.coingecko.com/api/v3/coins/markets"
FEAR_GREED_URL = "https://api.alternative.me/fng/?limit=1"

FNG_LABEL_MAP = {
    "Extreme Fear": "极度恐惧",
    "Fear": "恐惧",
    "Neutral": "中性",
    "Greed": "贪婪",
    "Extreme Greed": "极度贪婪",
}


def _downsample(points: list[float], target_len: int = 12) -> list[float]:
    if len(points) <= target_len:
        return points
    step = (len(points) - 1) / (target_len - 1)
    return [points[round(i * step)] for i in range(target_len)]


def fetch_fear_and_greed() -> dict[str, str] | None:
    """Fetch Crypto Fear & Greed Index from alternative.me (free, no key)."""
    try:
        def _call() -> dict[str, Any]:
            resp = requests.get(FEAR_GREED_URL, timeout=12)
            resp.raise_for_status()
            return resp.json()

        payload = retry_call(_call, retries=2, delay=1.5, label="alternative.me FNG")
        rows = payload.get("data") or []
        if not rows:
            return None
        row = rows[0]
        val = row.get("value", "")
        raw_cls = row.get("value_classification", "")
        cn_cls = FNG_LABEL_MAP.get(raw_cls, raw_cls)
        return {
            "label": "加密恐惧与贪婪指数",
            "value": f"{val} / 100（{cn_cls}）",
            "raw_value": str(val),
            "classification": cn_cls,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to fetch Fear & Greed index: %s", exc)
        return None


def fetch_crypto_quotes(
    items: list[dict[str, Any]],
    market_key: str = "crypto",
    today_str: str | None = None,
) -> tuple[list[AssetQuote], list[dict[str, str]], list[str]]:
    """Fetch crypto quotes via CoinGecko with automatic yfinance fallback."""
    if not items:
        return [], [], []

    as_of = today_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    warnings: list[str] = []
    extra_metrics: list[dict[str, str]] = []

    fng = fetch_fear_and_greed()
    if fng:
        extra_metrics.append({"label": fng["label"], "value": fng["value"]})

    cg_ids = [item["coingecko_id"] for item in items if item.get("coingecko_id")]
    cg_by_id: dict[str, dict[str, Any]] = {}

    if cg_ids:
        try:
            def _call_cg() -> list[dict[str, Any]]:
                resp = requests.get(
                    COINGECKO_MARKETS_URL,
                    params={
                        "vs_currency": "usd",
                        "ids": ",".join(cg_ids),
                        "order": "market_cap_desc",
                        "sparkline": "true",
                        "price_change_percentage": "24h",
                    },
                    headers={"Accept": "application/json", "User-Agent": "daily-market-summary/1.0"},
                    timeout=15,
                )
                resp.raise_for_status()
                return resp.json()

            rows = retry_call(_call_cg, retries=2, delay=2.0, label="CoinGecko markets")
            for row in rows:
                if isinstance(row, dict) and row.get("id"):
                    cg_by_id[row["id"]] = row
        except Exception as exc:  # noqa: BLE001
            msg = f"CoinGecko 接口请求受限，加密货币已自动切换 yfinance 兜底：{exc}"
            logger.warning(msg)
            warnings.append(msg)

    quotes: list[AssetQuote] = []
    missing_items: list[dict[str, Any]] = []

    for item in items:
        cg_id = item.get("coingecko_id", "")
        row = cg_by_id.get(cg_id)
        if row:
            price = safe_float(row.get("current_price"))
            change = safe_float(row.get("price_change_24h"))
            change_pct = safe_float(row.get("price_change_percentage_24h"))
            prev_close = (price - change) if (price is not None and change is not None) else None
            spark_raw = (row.get("sparkline_in_7d") or {}).get("price") or []
            spark_clean = [p for p in (safe_float(x) for x in spark_raw) if p is not None]
            quotes.append(
                AssetQuote(
                    symbol=item["symbol"],
                    name=item.get("name", item["symbol"]),
                    market_key=market_key,
                    price=price,
                    prev_close=prev_close,
                    change=change,
                    change_pct=change_pct,
                    unit=item.get("unit", "$"),
                    volume=safe_float(row.get("total_volume")),
                    market_cap=safe_float(row.get("market_cap")),
                    as_of_date=as_of,
                    history_7d=_downsample(spark_clean, 12),
                    is_indicator=bool(item.get("is_indicator", False)),
                    status="ok" if price is not None else "error",
                    error="" if price is not None else "CoinGecko 返回价格为空",
                )
            )
        else:
            missing_items.append(item)

    if missing_items:
        fallback_configs = [
            {
                "symbol": item.get("yf_fallback") or f"{item['symbol']}-USD",
                "name": item.get("name", item["symbol"]),
                "unit": item.get("unit", "$"),
                "is_indicator": item.get("is_indicator", False),
                "_orig_symbol": item["symbol"],
            }
            for item in missing_items
        ]
        fb_quotes = fetch_yf_quotes(fallback_configs, market_key=market_key)
        fb_map = {}
        for cfg, q in zip(fallback_configs, fb_quotes):
            q.symbol = cfg["_orig_symbol"]
            fb_map[q.symbol] = q

        # Preserve configured ordering
        quote_by_sym = {q.symbol: q for q in quotes}
        quote_by_sym.update(fb_map)
        quotes = [quote_by_sym[item["symbol"]] for item in items if item["symbol"] in quote_by_sym]

    return quotes, extra_metrics, warnings
