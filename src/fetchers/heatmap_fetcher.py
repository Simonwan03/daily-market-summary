from __future__ import annotations

import logging
from typing import Any

from src.fetchers.longbridge_fetcher import (
    _extract_realtime_fields,
    _fetch_raw_quotes,
    resolve_longbridge_symbol,
)
from src.fetchers.utils import retry_call, safe_float
from src.models import HeatmapDataset, HeatmapTile

logger = logging.getLogger(__name__)

# Curated top SPY (S&P 500) constituents (~65 stocks covering >65% of index weight across all 11 GICS sectors)
# Tuple format: (symbol, display_name, sector, relative_weight_pct)
SPY_CONSTITUENTS: list[tuple[str, str, str, float]] = [
    # 信息技术 (Information Technology)
    ("AAPL", "苹果", "信息技术", 7.1),
    ("NVDA", "英伟达", "信息技术", 6.8),
    ("MSFT", "微软", "信息技术", 6.4),
    ("AVGO", "博通", "信息技术", 2.1),
    ("ORCL", "甲骨文", "信息技术", 0.95),
    ("CRM", "赛富时", "信息技术", 0.72),
    ("AMD", "超威半导体", "信息技术", 0.62),
    ("CSCO", "思科", "信息技术", 0.58),
    ("IBM", "IBM", "信息技术", 0.52),
    ("ACN", "埃森哲", "信息技术", 0.50),
    ("NOW", "ServiceNow", "信息技术", 0.48),
    ("ADBE", "Adobe", "信息技术", 0.46),
    ("PLTR", "Palantir", "信息技术", 0.45),
    ("TXN", "德州仪器", "信息技术", 0.44),
    ("QCOM", "高通", "信息技术", 0.43),
    ("INTU", "Intuit", "信息技术", 0.42),
    ("AMAT", "应用材料", "信息技术", 0.36),
    ("PANW", "Palo Alto", "信息技术", 0.32),
    ("MU", "美光科技", "信息技术", 0.30),
    ("LRCX", "泛林集团", "信息技术", 0.28),
    ("INTC", "英特尔", "信息技术", 0.25),
    # 通信服务 (Communication Services)
    ("GOOGL", "谷歌 A", "通信服务", 4.1),
    ("META", "Meta", "通信服务", 2.7),
    ("NFLX", "奈飞", "通信服务", 0.85),
    ("TMUS", "T-Mobile", "通信服务", 0.52),
    ("DIS", "迪士尼", "通信服务", 0.48),
    ("VZ", "威瑞森", "通信服务", 0.42),
    ("T", "AT&T", "通信服务", 0.40),
    ("CMCSA", "康卡斯特", "通信服务", 0.38),
    # 可选消费 (Consumer Discretionary)
    ("AMZN", "亚马逊", "可选消费", 4.0),
    ("TSLA", "特斯拉", "可选消费", 2.0),
    ("HD", "家得宝", "可选消费", 0.95),
    ("MCD", "麦当劳", "可选消费", 0.54),
    ("LOW", "劳氏", "可选消费", 0.38),
    ("BKNG", "Booking", "可选消费", 0.36),
    ("SBUX", "星巴克", "可选消费", 0.28),
    # 金融 (Financials)
    ("BRK-B", "伯克希尔 B", "金融", 1.75),
    ("JPM", "摩根大通", "金融", 1.48),
    ("V", "Visa", "金融", 1.15),
    ("MA", "万事达", "金融", 0.95),
    ("BAC", "美国银行", "金融", 0.72),
    ("WFC", "富国银行", "金融", 0.56),
    ("GS", "高盛", "金融", 0.46),
    ("MS", "摩根士丹利", "金融", 0.42),
    ("BLK", "贝莱德", "金融", 0.38),
    ("SPGI", "标普全球", "金融", 0.38),
    ("SCHW", "嘉信理财", "金融", 0.34),
    # 医疗保健 (Health Care)
    ("LLY", "礼来", "医疗保健", 1.60),
    ("UNH", "联合健康", "医疗保健", 1.12),
    ("JNJ", "强生", "医疗保健", 0.85),
    ("ABBV", "艾伯维", "医疗保健", 0.76),
    ("MRK", "默沙东", "医疗保健", 0.62),
    ("TMO", "赛默飞", "医疗保健", 0.52),
    ("ABT", "雅培", "医疗保健", 0.50),
    ("ISRG", "直觉外科", "医疗保健", 0.44),
    ("AMGN", "安进", "医疗保健", 0.40),
    ("PFE", "辉瑞", "医疗保健", 0.36),
    # 必需消费 (Consumer Staples)
    ("WMT", "沃尔玛", "必需消费", 1.05),
    ("COST", "开市客", "必需消费", 0.92),
    ("PG", "宝洁", "必需消费", 0.88),
    ("KO", "可口可乐", "必需消费", 0.60),
    ("PEP", "百事可乐", "必需消费", 0.52),
    ("PM", "菲利普莫里斯", "必需消费", 0.46),
    # 能源 (Energy)
    ("XOM", "埃克森美孚", "能源", 1.15),
    ("CVX", "雪佛龙", "能源", 0.65),
    # 工业 (Industrials)
    ("GE", "GE 航空", "工业", 0.52),
    ("CAT", "卡特彼勒", "工业", 0.46),
    ("RTX", "雷神技术", "工业", 0.42),
    ("UBER", "优步", "工业", 0.40),
    ("UNP", "联合太平洋", "工业", 0.38),
    ("HON", "霍尼韦尔", "工业", 0.36),
    ("GEV", "GE Vernova", "工业", 0.28),
    # 材料 / 公用事业 / 房地产
    ("LIN", "林德气体", "材料", 0.52),
    ("NEE", "新纪元能源", "公用事业", 0.40),
    ("WELL", "Welltower", "房地产", 0.28),
]

# Curated top QQQ (Nasdaq-100) constituents (~45 stocks covering ~85% of QQQ weight)
QQQ_CONSTITUENTS: list[tuple[str, str, str, float]] = [
    ("AAPL", "苹果", "信息技术", 9.2),
    ("NVDA", "英伟达", "信息技术", 8.6),
    ("MSFT", "微软", "信息技术", 8.1),
    ("AMZN", "亚马逊", "可选消费", 5.6),
    ("AVGO", "博通", "信息技术", 4.5),
    ("META", "Meta", "通信服务", 4.1),
    ("GOOGL", "谷歌 A", "通信服务", 3.9),
    ("TSLA", "特斯拉", "可选消费", 3.6),
    ("COST", "开市客", "必需消费", 2.7),
    ("NFLX", "奈飞", "通信服务", 2.5),
    ("TMUS", "T-Mobile", "通信服务", 1.8),
    ("AMD", "超威半导体", "信息技术", 1.6),
    ("PEP", "百事可乐", "必需消费", 1.5),
    ("LIN", "林德气体", "材料", 1.45),
    ("CSCO", "思科", "信息技术", 1.45),
    ("ADBE", "Adobe", "信息技术", 1.35),
    ("PLTR", "Palantir", "信息技术", 1.35),
    ("QCOM", "高通", "信息技术", 1.25),
    ("TXN", "德州仪器", "信息技术", 1.25),
    ("ISRG", "直觉外科", "医疗保健", 1.25),
    ("INTU", "Intuit", "信息技术", 1.20),
    ("AMGN", "安进", "医疗保健", 1.15),
    ("BKNG", "Booking", "可选消费", 1.10),
    ("CMCSA", "康卡斯特", "通信服务", 1.05),
    ("AMAT", "应用材料", "信息技术", 1.00),
    ("HON", "霍尼韦尔", "工业", 1.00),
    ("PANW", "Palo Alto", "信息技术", 0.95),
    ("APP", "AppLovin", "信息技术", 0.90),
    ("VRTX", "福泰制药", "医疗保健", 0.85),
    ("ADP", "ADP", "工业", 0.85),
    ("GILD", "吉利德", "医疗保健", 0.82),
    ("MU", "美光科技", "信息技术", 0.82),
    ("SBUX", "星巴克", "可选消费", 0.80),
    ("ADI", "亚德诺", "信息技术", 0.80),
    ("LRCX", "泛林集团", "信息技术", 0.78),
    ("KLAC", "科磊", "信息技术", 0.76),
    ("CRWD", "CrowdStrike", "信息技术", 0.74),
    ("MELI", "美客多", "可选消费", 0.72),
    ("MDLZ", "亿滋国际", "必需消费", 0.70),
    ("INTC", "英特尔", "信息技术", 0.68),
    ("REGN", "再生元", "医疗保健", 0.66),
    ("SNPS", "新思科技", "信息技术", 0.65),
    ("CDNS", "铿腾电子", "信息技术", 0.64),
    ("ASML", "阿斯麦", "信息技术", 0.62),
    ("SHOP", "Shopify", "信息技术", 0.60),
    ("PYPL", "PayPal", "金融", 0.58),
    ("PDD", "拼多多", "可选消费", 0.56),
    ("CEG", "Constellation", "公用事业", 0.54),
]

HEATMAP_PRESETS: dict[str, tuple[str, list[tuple[str, str, str, float]]]] = {
    "SPY": ("标普 500 权重热力图 (SPY)", SPY_CONSTITUENTS),
    "QQQ": ("纳指 100 权重热力图 (QQQ)", QQQ_CONSTITUENTS),
}


def _fetch_prices_via_longbridge(
    ctx: Any,
    symbols: list[str],
    include_extended_hours: bool = True,
) -> dict[str, tuple[float | None, float | None]]:
    """Batch-fetch (price, change_pct) for US heatmap symbols in one Longbridge quote call."""
    if ctx is None or not symbols:
        return {}

    lb_to_orig: dict[str, str] = {}
    lb_symbols: list[str] = []
    for sym in symbols:
        lb_sym = resolve_longbridge_symbol({"symbol": sym})
        if lb_sym:
            lb_to_orig[lb_sym.upper()] = sym
            lb_symbols.append(lb_sym)

    raw_map = _fetch_raw_quotes(ctx, lb_symbols, market_key="heatmap")
    result: dict[str, tuple[float | None, float | None]] = {}

    for lb_upper, raw_q in raw_map.items():
        orig = lb_to_orig.get(lb_upper)
        if not orig:
            continue
        price, prev_close, _, _ = _extract_realtime_fields(
            raw_q, include_extended_hours=include_extended_hours
        )
        if price is not None and prev_close not in (None, 0.0):
            chg_pct = ((price - prev_close) / prev_close) * 100.0
            result[orig] = (price, chg_pct)

    return result


def _fetch_prices_via_yfinance(symbols: list[str]) -> dict[str, tuple[float | None, float | None]]:
    """Batch-fetch (price, change_pct) for US heatmap symbols via yfinance."""
    if not symbols:
        return {}

    try:
        import pandas as pd
        import yfinance as yf
    except ImportError:
        return {}

    try:
        df = retry_call(
            lambda: yf.download(
                tickers=symbols,
                period="5d",
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=True,
            ),
            retries=2,
            delay=1.5,
            label="yfinance heatmap batch",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("yfinance heatmap batch download failed: %s", exc)
        return {}

    if df is None or df.empty:
        return {}

    result: dict[str, tuple[float | None, float | None]] = {}
    is_multi = isinstance(df.columns, pd.MultiIndex)

    for sym in symbols:
        try:
            if is_multi:
                level0 = df.columns.get_level_values(0)
                if sym in level0:
                    sub = df[sym]
                elif sym in df.columns.get_level_values(1):
                    sub = df.xs(sym, axis=1, level=1)
                else:
                    continue
            elif len(symbols) == 1:
                sub = df
            else:
                continue

            if "Close" not in sub.columns:
                continue
            closes = sub["Close"].dropna()
            if len(closes) < 2:
                continue
            price = safe_float(closes.iloc[-1])
            prev_close = safe_float(closes.iloc[-2])
            if price is not None and prev_close not in (None, 0.0):
                result[sym] = (price, ((price - prev_close) / prev_close) * 100.0)
        except Exception:  # noqa: BLE001
            continue

    return result


def fetch_heatmaps(
    preset_keys: list[str] | None = None,
    lb_ctx: Any | None = None,
    include_extended_hours: bool = True,
) -> tuple[list[HeatmapDataset], list[str]]:
    """Fetch real-time constituent change_pct for SPY and QQQ heatmaps.

    Uses a single Longbridge batch quote call for all unique constituents when
    available, and automatically falls back to a single yfinance batch download
    for any missing tickers.
    """
    keys = [k.upper() for k in (preset_keys or ["SPY", "QQQ"]) if k.upper() in HEATMAP_PRESETS]
    if not keys:
        return [], []

    warnings: list[str] = []

    # Deduplicate all tickers across SPY + QQQ so we only query each stock once
    all_symbols: list[str] = []
    seen: set[str] = set()
    for key in keys:
        _, constituents = HEATMAP_PRESETS[key]
        for sym, _, _, _ in constituents:
            if sym not in seen:
                seen.add(sym)
                all_symbols.append(sym)

    price_map: dict[str, tuple[float | None, float | None]] = {}
    if lb_ctx is not None:
        price_map.update(
            _fetch_prices_via_longbridge(
                lb_ctx, all_symbols, include_extended_hours=include_extended_hours
            )
        )

    missing_syms = [s for s in all_symbols if s not in price_map]
    if missing_syms:
        yf_prices = _fetch_prices_via_yfinance(missing_syms)
        price_map.update(yf_prices)

    datasets: list[HeatmapDataset] = []
    for key in keys:
        title, constituents = HEATMAP_PRESETS[key]
        tiles: list[HeatmapTile] = []
        up_count = 0
        down_count = 0
        flat_count = 0

        for sym, name, sector, weight in constituents:
            price, chg_pct = price_map.get(sym, (None, None))
            if chg_pct is not None:
                if chg_pct > 1e-4:
                    up_count += 1
                elif chg_pct < -1e-4:
                    down_count += 1
                else:
                    flat_count += 1
            tiles.append(
                HeatmapTile(
                    symbol=sym.replace("-", "."),
                    name=name,
                    sector=sector,
                    weight=weight,
                    price=round(price, 2) if price is not None else None,
                    change_pct=round(chg_pct, 2) if chg_pct is not None else None,
                )
            )

        if up_count + down_count + flat_count == 0:
            warnings.append(f"{key} 热力图成分股暂未获取到有效涨跌数据。")

        datasets.append(
            HeatmapDataset(
                key=key,
                title=title,
                up_count=up_count,
                down_count=down_count,
                flat_count=flat_count,
                tiles=tiles,
            )
        )

    return datasets, warnings
