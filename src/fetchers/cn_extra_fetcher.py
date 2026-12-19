from __future__ import annotations

import concurrent.futures
import logging

from src.fetchers.utils import safe_float

logger = logging.getLogger(__name__)


def _query_cn_breadth() -> list[dict[str, str]]:
    import akshare as ak  # lazy import so akshare remains optional

    df = ak.stock_zh_a_spot_em()
    if df is None or df.empty:
        return []

    pct_col = "涨跌幅"
    amt_col = "成交额"
    if pct_col not in df.columns:
        return []

    pct = df[pct_col].apply(safe_float).dropna()
    up_count = int((pct > 0).sum())
    down_count = int((pct < 0).sum())
    flat_count = int((pct == 0).sum())
    limit_up = int((pct >= 9.9).sum())
    limit_down = int((pct <= -9.9).sum())

    metrics: list[dict[str, str]] = [
        {"label": "A股涨跌家数", "value": f"涨 {up_count} / 跌 {down_count} / 平 {flat_count}"},
        {"label": "涨停 / 跌停（近似）", "value": f"{limit_up} / {limit_down}"},
    ]

    if amt_col in df.columns:
        total_amount = df[amt_col].apply(safe_float).dropna().sum()
        if total_amount > 0:
            yi = total_amount / 1e8
            metrics.insert(0, {"label": "全市场成交额", "value": f"{yi:,.0f} 亿元"})

    return metrics


def fetch_cn_extra_metrics(timeout_seconds: int = 20) -> tuple[list[dict[str, str]], str | None]:
    """Fetch optional A-share market breadth via akshare with strict timeout degradation."""
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    future = executor.submit(_query_cn_breadth)
    try:
        metrics = future.result(timeout=timeout_seconds)
        return metrics, None
    except concurrent.futures.TimeoutError:
        msg = f"A股扩展统计（akshare）超时（>{timeout_seconds}s），已自动跳过。"
        logger.warning(msg)
        return [], msg
    except Exception as exc:  # noqa: BLE001
        msg = f"A股扩展统计（akshare）暂不可用，已自动跳过：{exc}"
        logger.warning(msg)
        return [], msg
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
