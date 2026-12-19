from __future__ import annotations

import logging
from typing import Any

import pandas as pd
import yfinance as yf

from src.fetchers.utils import retry_call, safe_float
from src.models import AssetQuote

logger = logging.getLogger(__name__)


def _extract_ticker_df(raw_df: pd.DataFrame, symbol: str, total_symbols: int) -> pd.DataFrame:
    """Extract a single-ticker DataFrame from yf.download output."""
    if raw_df is None or raw_df.empty:
        return pd.DataFrame()

    if isinstance(raw_df.columns, pd.MultiIndex):
        level0 = raw_df.columns.get_level_values(0)
        if symbol in level0:
            return raw_df[symbol].copy()
        level1 = raw_df.columns.get_level_values(1)
        if symbol in level1:
            return raw_df.xs(symbol, axis=1, level=1).copy()
        return pd.DataFrame()

    if total_symbols == 1:
        return raw_df.copy()

    return pd.DataFrame()


def _quote_from_history(
    df: pd.DataFrame,
    item: dict[str, Any],
    market_key: str,
) -> AssetQuote:
    symbol = item["symbol"]
    name = item.get("name", symbol)
    unit = item.get("unit", "")
    is_indicator = bool(item.get("is_indicator", False))

    if df is None or df.empty or "Close" not in df.columns:
        return AssetQuote(
            symbol=symbol,
            name=name,
            market_key=market_key,
            unit=unit,
            is_indicator=is_indicator,
            status="error",
            error="未获取到有效历史收盘数据",
        )

    valid_close = df["Close"].dropna()
    if valid_close.empty:
        return AssetQuote(
            symbol=symbol,
            name=name,
            market_key=market_key,
            unit=unit,
            is_indicator=is_indicator,
            status="error",
            error="收盘价序列为空",
        )

    price = safe_float(valid_close.iloc[-1])
    prev_close = safe_float(valid_close.iloc[-2]) if len(valid_close) >= 2 else None
    change = (price - prev_close) if (price is not None and prev_close is not None) else None
    change_pct = (
        (change / prev_close) * 100.0
        if (change is not None and prev_close not in (None, 0.0))
        else None
    )

    last_ts = valid_close.index[-1]
    as_of_date = last_ts.strftime("%Y-%m-%d") if hasattr(last_ts, "strftime") else str(last_ts)[:10]

    volume: float | None = None
    if "Volume" in df.columns:
        vol_series = df.loc[valid_close.index, "Volume"].dropna()
        if not vol_series.empty:
            v = safe_float(vol_series.iloc[-1])
            if v is not None and v > 0:
                volume = v

    history_points = [
        p for p in (safe_float(v) for v in valid_close.tail(10).tolist()) if p is not None
    ]

    return AssetQuote(
        symbol=symbol,
        name=name,
        market_key=market_key,
        price=price,
        prev_close=prev_close,
        change=change,
        change_pct=change_pct,
        unit=unit,
        volume=volume,
        as_of_date=as_of_date,
        history_7d=history_points,
        is_indicator=is_indicator,
        status="ok",
    )


def _fetch_single_ticker(symbol: str) -> pd.DataFrame:
    ticker = yf.Ticker(symbol)
    return ticker.history(period="1mo", interval="1d", auto_adjust=False)


def fetch_yf_quotes(items: list[dict[str, Any]], market_key: str) -> list[AssetQuote]:
    """Fetch quotes for a list of configured Yahoo Finance symbols."""
    if not items:
        return []

    symbols = [item["symbol"] for item in items]
    batch_df = pd.DataFrame()
    try:
        batch_df = retry_call(
            lambda: yf.download(
                tickers=symbols,
                period="1mo",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            ),
            retries=2,
            delay=2.0,
            label=f"yfinance batch [{market_key}]",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Batch download failed for %s: %s. Falling back to per-symbol.", market_key, exc)

    quotes: list[AssetQuote] = []
    for item in items:
        symbol = item["symbol"]
        df = _extract_ticker_df(batch_df, symbol, len(symbols))
        quote = _quote_from_history(df, item, market_key)

        if quote.status != "ok":
            try:
                single_df = retry_call(
                    lambda s=symbol: _fetch_single_ticker(s),
                    retries=2,
                    delay=1.5,
                    label=f"yfinance single [{symbol}]",
                )
                quote = _quote_from_history(single_df, item, market_key)
            except Exception as exc:  # noqa: BLE001
                quote = AssetQuote(
                    symbol=symbol,
                    name=item.get("name", symbol),
                    market_key=market_key,
                    unit=item.get("unit", ""),
                    is_indicator=bool(item.get("is_indicator", False)),
                    status="error",
                    error=str(exc),
                )

        quotes.append(quote)

    return quotes
