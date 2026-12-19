from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.config import LongbridgeConfig, load_longbridge_config
from src.fetchers.utils import retry_call, safe_float
from src.fetchers.yf_fetcher import fetch_yf_quotes
from src.models import AssetQuote

logger = logging.getLogger(__name__)

# Common Yahoo Finance index symbols -> Longbridge OpenAPI symbols
INDEX_SYMBOL_MAP: dict[str, str] = {
    "^HSI": "HSI.HK",
    "^HSCE": "HSCEI.HK",
    "^HSTECH": "HSTECH.HK",
    "^GSPC": ".SPX.US",
    "^IXIC": ".IXIC.US",
    "^DJI": ".DJI.US",
    "^VIX": ".VIX.US",
}

_HK_NUMERIC_RE = re.compile(r"^0*(\d+)\.HK$", re.IGNORECASE)
_PLAIN_US_RE = re.compile(r"^[A-Za-z][A-Za-z0-9.\-]*$")


def resolve_longbridge_symbol(item: dict[str, Any]) -> str | None:
    """Resolve an item's Longbridge OpenAPI symbol (ticker.region).

    Priority:
    1. Explicit ``lb_symbol`` in config.yaml.
    2. Automatic conversion from Yahoo Finance ``symbol`` format.
    """
    explicit = str(item.get("lb_symbol", "")).strip()
    if explicit:
        return explicit

    symbol = str(item.get("symbol", "")).strip()
    if not symbol:
        return None

    upper = symbol.upper()
    if upper in INDEX_SYMBOL_MAP:
        return INDEX_SYMBOL_MAP[upper]

    # Shanghai A-shares: Yahoo uses .SS, Longbridge uses .SH
    if upper.endswith(".SS"):
        return f"{upper[:-3]}.SH"

    # Already standard SH / SZ / US symbols
    if upper.endswith((".SH", ".SZ", ".US")):
        return upper

    # Hong Kong stocks/ETFs: strip leading zeros (e.g., 0700.HK -> 700.HK)
    hk_match = _HK_NUMERIC_RE.match(upper)
    if hk_match:
        return f"{hk_match.group(1)}.HK"
    if upper.endswith(".HK"):
        return upper

    # Plain US tickers (e.g., NVDA -> NVDA.US, BRK-B -> BRK.B.US)
    if _PLAIN_US_RE.match(symbol):
        return f"{upper.replace('-', '.')}.US"

    return None


def _get_tz(tz_name: str) -> timezone | ZoneInfo:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=8))


def _timestamp_to_epoch(ts: Any) -> float | None:
    if ts is None:
        return None
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc).timestamp()
        return ts.timestamp()
    num = safe_float(ts)
    if num is None or num <= 0:
        return None
    # Handle millisecond timestamps defensively
    if num > 1e12:
        num /= 1000.0
    return num


def _timestamp_to_date_str(ts: Any, tz_name: str = "Asia/Shanghai") -> str:
    if ts is None:
        return ""
    tz = _get_tz(tz_name)
    if isinstance(ts, datetime):
        dt = ts.astimezone(tz) if ts.tzinfo is not None else ts
        return dt.strftime("%Y-%m-%d")
    epoch = _timestamp_to_epoch(ts)
    if epoch is None:
        return ""
    return datetime.fromtimestamp(epoch, tz=tz).strftime("%Y-%m-%d")


def create_longbridge_context(
    lb_cfg: LongbridgeConfig | None = None,
) -> tuple[Any | None, str | None]:
    """Create a shared Longbridge QuoteContext from API key credentials.

    Returns ``(ctx, warning_message)``. If credentials are missing or the SDK is
    unavailable/fails to connect, returns ``(None, reason)`` so callers can fall
    back cleanly.
    """
    cfg = lb_cfg or load_longbridge_config()
    if not cfg.is_configured:
        msg = (
            "未配置长桥 OpenAPI 凭证（LONGBRIDGE_APP_KEY / LONGBRIDGE_APP_SECRET / "
            "LONGBRIDGE_ACCESS_TOKEN），已自动回退 yfinance 获取行情。"
        )
        logger.warning(msg)
        return None, msg

    try:
        from longbridge.openapi import Config, QuoteContext
    except ImportError as exc:
        msg = f"未安装 longbridge Python SDK（pip install longbridge），已自动回退 yfinance：{exc}"
        logger.warning(msg)
        return None, msg

    try:
        if hasattr(Config, "from_apikey"):
            sdk_config = Config.from_apikey(
                app_key=cfg.app_key,
                app_secret=cfg.app_secret,
                access_token=cfg.access_token,
                enable_overnight=cfg.enable_overnight,
            )
        else:
            sdk_config = Config(
                app_key=cfg.app_key,
                app_secret=cfg.app_secret,
                access_token=cfg.access_token,
                enable_overnight=cfg.enable_overnight,
            )
        ctx = QuoteContext(sdk_config)
        return ctx, None
    except Exception as exc:  # noqa: BLE001
        msg = f"长桥 OpenAPI 初始化失败，已自动回退 yfinance：{exc}"
        logger.warning(msg)
        return None, msg


def _extract_realtime_fields(
    raw_quote: Any,
    include_extended_hours: bool = True,
) -> tuple[float | None, float | None, float | None, Any]:
    """Extract (price, prev_close, volume, timestamp) from a Longbridge SecurityQuote.

    When ``include_extended_hours`` is enabled and a newer US pre-market,
    post-market, or overnight trade exists, returns that real-time price.
    """
    price = safe_float(getattr(raw_quote, "last_done", None))
    if price is not None and price <= 0:
        price = None

    prev_close = safe_float(getattr(raw_quote, "prev_close", None))
    if prev_close is not None and prev_close <= 0:
        prev_close = None

    volume = safe_float(getattr(raw_quote, "volume", None))
    if volume is not None and volume <= 0:
        volume = None

    best_ts = getattr(raw_quote, "timestamp", None)
    best_epoch = _timestamp_to_epoch(best_ts) or 0.0

    if include_extended_hours:
        for attr in ("pre_market_quote", "post_market_quote", "overnight_quote", "over_night_quote"):
            ext = getattr(raw_quote, attr, None)
            if ext is None:
                continue
            ext_price = safe_float(getattr(ext, "last_done", None))
            ext_ts = getattr(ext, "timestamp", None)
            ext_epoch = _timestamp_to_epoch(ext_ts) or 0.0
            if ext_price is not None and ext_price > 0 and ext_epoch > best_epoch:
                best_epoch = ext_epoch
                best_ts = ext_ts
                price = ext_price
                ext_prev = safe_float(getattr(ext, "prev_close", None))
                if ext_prev is not None and ext_prev > 0:
                    prev_close = ext_prev
                ext_vol = safe_float(getattr(ext, "volume", None))
                if ext_vol is not None and ext_vol > 0:
                    volume = ext_vol

    return price, prev_close, volume, best_ts


def _fetch_raw_quotes(ctx: Any, lb_symbols: list[str], market_key: str) -> dict[str, Any]:
    """Batch-fetch real-time quotes, falling back to per-symbol calls if batch rejects one."""
    if not lb_symbols:
        return {}

    try:
        rows = retry_call(
            lambda: ctx.quote(lb_symbols),
            retries=2,
            delay=1.0,
            label=f"longbridge quote batch [{market_key}]",
        )
        return {
            str(getattr(r, "symbol", "")).upper(): r
            for r in (rows or [])
            if getattr(r, "symbol", None)
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Longbridge batch quote failed for [%s] (%s); retrying per symbol.",
            market_key,
            exc,
        )

    result: dict[str, Any] = {}
    for sym in lb_symbols:
        try:
            rows = retry_call(
                lambda s=sym: ctx.quote([s]),
                retries=2,
                delay=0.8,
                label=f"longbridge quote [{sym}]",
            )
            for r in rows or []:
                r_sym = str(getattr(r, "symbol", "")).upper()
                if r_sym:
                    result[r_sym] = r
        except Exception as exc:  # noqa: BLE001
            logger.warning("Longbridge quote failed for %s: %s", sym, exc)
    return result


def _fetch_candlesticks(
    ctx: Any,
    lb_symbol: str,
    count: int = 10,
    period_enum: Any = None,
    adjust_enum: Any = None,
) -> list[Any]:
    """Fetch recent daily candlesticks for sparklines and price fallback."""
    if period_enum is None or adjust_enum is None:
        try:
            from longbridge.openapi import AdjustType, Period

            period_enum = period_enum or Period.Day
            adjust_enum = adjust_enum or AdjustType.NoAdjust
        except ImportError:
            return []

    try:
        bars = retry_call(
            lambda: ctx.candlesticks(lb_symbol, period_enum, count, adjust_enum),
            retries=2,
            delay=1.0,
            label=f"longbridge candlesticks [{lb_symbol}]",
        )
        return list(bars or [])
    except Exception as exc:  # noqa: BLE001
        logger.warning("Longbridge candlesticks failed for %s: %s", lb_symbol, exc)
        return []


def _build_quote_from_lb(
    item: dict[str, Any],
    market_key: str,
    raw_quote: Any | None,
    bars: list[Any],
    tz_name: str = "Asia/Shanghai",
    include_extended_hours: bool = True,
) -> AssetQuote:
    symbol = item["symbol"]
    name = item.get("name", symbol)
    unit = item.get("unit", "")
    is_indicator = bool(item.get("is_indicator", False))

    price: float | None = None
    prev_close: float | None = None
    volume: float | None = None
    as_of_date = ""

    if raw_quote is not None:
        price, prev_close, volume, raw_ts = _extract_realtime_fields(
            raw_quote,
            include_extended_hours=include_extended_hours,
        )
        as_of_date = _timestamp_to_date_str(raw_ts, tz_name=tz_name)

    candle_closes: list[float] = []
    last_candle_date = ""
    for bar in bars:
        close_v = safe_float(getattr(bar, "close", None))
        if close_v is not None and close_v > 0:
            candle_closes.append(close_v)
            bar_date = _timestamp_to_date_str(getattr(bar, "timestamp", None), tz_name=tz_name)
            if bar_date:
                last_candle_date = bar_date

    # Fill missing price / prev_close / volume / date from daily candlesticks
    if price is None and candle_closes:
        price = candle_closes[-1]
    if prev_close is None and len(candle_closes) >= 2:
        prev_close = candle_closes[-2]
    if not as_of_date and last_candle_date:
        as_of_date = last_candle_date
    if volume is None and bars:
        last_bar_vol = safe_float(getattr(bars[-1], "volume", None))
        if last_bar_vol is not None and last_bar_vol > 0:
            volume = last_bar_vol

    if price is None:
        return AssetQuote(
            symbol=symbol,
            name=name,
            market_key=market_key,
            unit=unit,
            is_indicator=is_indicator,
            status="error",
            error="长桥 OpenAPI 未返回有效实时价格",
        )

    # Keep sparkline aligned with the latest real-time quote
    history_points = candle_closes[-10:]
    if history_points:
        if as_of_date and last_candle_date and as_of_date > last_candle_date:
            history_points = (history_points + [price])[-10:]
        elif not last_candle_date or as_of_date == last_candle_date:
            history_points[-1] = price

    change = (price - prev_close) if prev_close is not None else None
    change_pct = (
        (change / prev_close) * 100.0
        if (change is not None and prev_close not in (None, 0.0))
        else None
    )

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


def fetch_longbridge_quotes(
    items: list[dict[str, Any]],
    market_key: str,
    ctx: Any | None = None,
    tz_name: str = "Asia/Shanghai",
    include_extended_hours: bool = True,
    fallback_to_yf: bool = True,
    candle_delay_seconds: float = 0.12,
    period_enum: Any = None,
    adjust_enum: Any = None,
) -> tuple[list[AssetQuote], list[str]]:
    """Fetch real-time quotes + 10-day sparkline candlesticks via Longbridge OpenAPI.

    Any symbols that Longbridge cannot serve (e.g., missing index permissions or
    temporary errors) automatically fall back to yfinance when ``fallback_to_yf``
    is enabled.
    """
    if not items:
        return [], []

    warnings: list[str] = []
    if ctx is None:
        ctx, init_warn = create_longbridge_context()
        if init_warn:
            warnings.append(init_warn)
        if ctx is None:
            if fallback_to_yf:
                return fetch_yf_quotes(items=items, market_key=market_key), warnings
            return [
                AssetQuote(
                    symbol=item["symbol"],
                    name=item.get("name", item["symbol"]),
                    market_key=market_key,
                    unit=item.get("unit", ""),
                    is_indicator=bool(item.get("is_indicator", False)),
                    status="error",
                    error=init_warn or "长桥 OpenAPI 不可用",
                )
                for item in items
            ], warnings

    # Items explicitly configured to use yfinance (e.g., Nikkei/EuroStoxx/Russell)
    direct_yf_items: list[dict[str, Any]] = []
    lb_target_items: list[dict[str, Any]] = []
    for item in items:
        if str(item.get("source", "")).strip().lower() == "yfinance":
            direct_yf_items.append(item)
        else:
            lb_target_items.append(item)

    item_lb_pairs: list[tuple[dict[str, Any], str | None]] = [
        (item, resolve_longbridge_symbol(item)) for item in lb_target_items
    ]
    lb_symbols = [lb_sym for _, lb_sym in item_lb_pairs if lb_sym]
    raw_quote_map = _fetch_raw_quotes(ctx, lb_symbols, market_key=market_key)

    quote_by_symbol: dict[str, AssetQuote] = {}
    fallback_items: list[dict[str, Any]] = []

    if direct_yf_items:
        for q in fetch_yf_quotes(items=direct_yf_items, market_key=market_key):
            quote_by_symbol[q.symbol] = q

    for idx, (item, lb_sym) in enumerate(item_lb_pairs):
        orig_symbol = item["symbol"]
        if not lb_sym:
            fallback_items.append(item)
            continue

        raw_quote = raw_quote_map.get(lb_sym.upper())
        bars: list[Any] = []
        if raw_quote is not None:
            if idx > 0 and candle_delay_seconds > 0:
                time.sleep(candle_delay_seconds)
            bars = _fetch_candlesticks(
                ctx,
                lb_sym,
                count=10,
                period_enum=period_enum,
                adjust_enum=adjust_enum,
            )

        quote = _build_quote_from_lb(
            item=item,
            market_key=market_key,
            raw_quote=raw_quote,
            bars=bars,
            tz_name=tz_name,
            include_extended_hours=include_extended_hours,
        )

        if quote.status == "ok":
            quote_by_symbol[orig_symbol] = quote
        else:
            fallback_items.append(item)

    if fallback_items:
        if fallback_to_yf:
            fb_names = ", ".join(item.get("name", item["symbol"]) for item in fallback_items)
            msg = f"长桥 OpenAPI 未返回 [{market_key}] 部分标的（{fb_names}），已自动回退 yfinance 兜底。"
            logger.warning(msg)
            warnings.append(msg)
            fb_quotes = fetch_yf_quotes(items=fallback_items, market_key=market_key)
            for q in fb_quotes:
                quote_by_symbol[q.symbol] = q
        else:
            for item in fallback_items:
                quote_by_symbol[item["symbol"]] = AssetQuote(
                    symbol=item["symbol"],
                    name=item.get("name", item["symbol"]),
                    market_key=market_key,
                    unit=item.get("unit", ""),
                    is_indicator=bool(item.get("is_indicator", False)),
                    status="error",
                    error="长桥 OpenAPI 未返回有效实时价格",
                )

    ordered_quotes = [quote_by_symbol[item["symbol"]] for item in items if item["symbol"] in quote_by_symbol]
    return ordered_quotes, warnings
