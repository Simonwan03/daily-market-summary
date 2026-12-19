from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from src.fetchers.calendar_events import next_us_monthly_opex
from src.fetchers.utils import retry_call, safe_float
from src.models import OptionStructure

logger = logging.getLogger(__name__)


def compute_option_metrics(
    calls_rows: list[dict[str, Any]],
    puts_rows: list[dict[str, Any]],
    underlying_price: float | None = None,
) -> dict[str, Any]:
    """Compute OI, Put/Call ratios, Max Pain, Call Wall, and Put Wall from option chain rows."""
    call_oi_by_strike: dict[float, int] = {}
    put_oi_by_strike: dict[float, int] = {}
    total_call_oi = 0
    total_put_oi = 0
    total_call_vol = 0
    total_put_vol = 0

    for row in calls_rows:
        strike = safe_float(row.get("strike"))
        oi = safe_float(row.get("openInterest")) or 0.0
        vol = safe_float(row.get("volume")) or 0.0
        oi_int = max(0, int(round(oi)))
        vol_int = max(0, int(round(vol)))
        total_call_oi += oi_int
        total_call_vol += vol_int
        if strike is not None and oi_int > 0:
            call_oi_by_strike[strike] = call_oi_by_strike.get(strike, 0) + oi_int

    for row in puts_rows:
        strike = safe_float(row.get("strike"))
        oi = safe_float(row.get("openInterest")) or 0.0
        vol = safe_float(row.get("volume")) or 0.0
        oi_int = max(0, int(round(oi)))
        vol_int = max(0, int(round(vol)))
        total_put_oi += oi_int
        total_put_vol += vol_int
        if strike is not None and oi_int > 0:
            put_oi_by_strike[strike] = put_oi_by_strike.get(strike, 0) + oi_int

    pcr_oi = (total_put_oi / total_call_oi) if total_call_oi > 0 else None
    pcr_vol = (total_put_vol / total_call_vol) if total_call_vol > 0 else None

    call_wall = max(call_oi_by_strike, key=lambda k: call_oi_by_strike[k]) if call_oi_by_strike else None
    put_wall = max(put_oi_by_strike, key=lambda k: put_oi_by_strike[k]) if put_oi_by_strike else None

    all_strikes = sorted(set(call_oi_by_strike.keys()) | set(put_oi_by_strike.keys()))
    max_pain: float | None = None
    if all_strikes:
        best_pain: float | None = None
        for candidate in all_strikes:
            call_pain = sum(
                (candidate - k) * oi for k, oi in call_oi_by_strike.items() if candidate > k
            )
            put_pain = sum(
                (k - candidate) * oi for k, oi in put_oi_by_strike.items() if candidate < k
            )
            total_pain = call_pain + put_pain
            if best_pain is None or total_pain < best_pain:
                best_pain = total_pain
                max_pain = candidate

    max_pain_diff_pct: float | None = None
    if max_pain is not None and underlying_price not in (None, 0.0):
        max_pain_diff_pct = ((max_pain - underlying_price) / underlying_price) * 100.0

    return {
        "call_oi": total_call_oi,
        "put_oi": total_put_oi,
        "put_call_oi_ratio": pcr_oi,
        "call_volume": total_call_vol,
        "put_volume": total_put_vol,
        "put_call_vol_ratio": pcr_vol,
        "max_pain": max_pain,
        "max_pain_diff_pct": max_pain_diff_pct,
        "call_wall": call_wall,
        "put_wall": put_wall,
    }


def _select_target_expiry(expiries: list[str], ref_date: date) -> str | None:
    """Prefer the nearest upcoming US monthly OpEx (3rd Friday); fallback to nearest expiry >= 2d."""
    if not expiries:
        return None

    target_monthly = next_us_monthly_opex(ref_date).strftime("%Y-%m-%d")
    if target_monthly in expiries:
        return target_monthly

    # If the monthly OpEx is a holiday (e.g., Good Friday -> Thursday), match within +-1 day
    monthly_dt = datetime.strptime(target_monthly, "%Y-%m-%d").date()
    for exp in expiries:
        try:
            exp_dt = datetime.strptime(exp[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if abs((exp_dt - monthly_dt).days) <= 1 and exp_dt >= ref_date:
            return exp

    # Fallback: pick nearest expiration at least 2 days away so OI is meaningful
    for exp in expiries:
        try:
            exp_dt = datetime.strptime(exp[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if (exp_dt - ref_date).days >= 2:
            return exp

    return expiries[0]


def fetch_option_structures(
    items: list[dict[str, Any]],
    report_date_str: str = "",
) -> tuple[list[OptionStructure], list[str]]:
    """Fetch SPY/QQQ option chain OI, Put/Call ratio, Max Pain, and Call/Put Walls via yfinance."""
    if not items:
        return [], []

    try:
        import yfinance as yf
    except ImportError as exc:
        return [], [f"未安装 yfinance，跳过期权持仓结构：{exc}"]

    try:
        ref_date = datetime.strptime(report_date_str[:10], "%Y-%m-%d").date() if report_date_str else date.today()
    except ValueError:
        ref_date = date.today()

    results: list[OptionStructure] = []
    warnings: list[str] = []

    for item in items:
        symbol = item["symbol"]
        name = item.get("name", symbol)
        try:
            def _load_chain(sym: str = symbol):
                tk = yf.Ticker(sym)
                expiries = list(tk.options or [])
                if not expiries:
                    raise ValueError(f"{sym} 无可用期权到期日")
                expiry = _select_target_expiry(expiries, ref_date)
                if not expiry:
                    raise ValueError(f"{sym} 未匹配到目标期权到期日")

                chain = tk.option_chain(expiry)
                hist = tk.history(period="5d", interval="1d", auto_adjust=False)
                spot: float | None = None
                if hist is not None and not hist.empty and "Close" in hist.columns:
                    valid_c = hist["Close"].dropna()
                    if not valid_c.empty:
                        spot = safe_float(valid_c.iloc[-1])

                calls_rows = chain.calls.to_dict("records") if chain.calls is not None else []
                puts_rows = chain.puts.to_dict("records") if chain.puts is not None else []
                return expiry, spot, calls_rows, puts_rows

            expiry, spot, calls_rows, puts_rows = retry_call(
                _load_chain,
                retries=2,
                delay=1.5,
                label=f"yfinance options [{symbol}]",
            )
            metrics = compute_option_metrics(calls_rows, puts_rows, underlying_price=spot)
            results.append(
                OptionStructure(
                    symbol=symbol,
                    name=name,
                    expiry=expiry,
                    underlying_price=spot,
                    call_oi=metrics["call_oi"],
                    put_oi=metrics["put_oi"],
                    put_call_oi_ratio=metrics["put_call_oi_ratio"],
                    call_volume=metrics["call_volume"],
                    put_volume=metrics["put_volume"],
                    put_call_vol_ratio=metrics["put_call_vol_ratio"],
                    max_pain=metrics["max_pain"],
                    max_pain_diff_pct=metrics["max_pain_diff_pct"],
                    call_wall=metrics["call_wall"],
                    put_wall=metrics["put_wall"],
                    status="ok",
                )
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"美股期权结构 [{symbol}] 获取失败，已跳过：{exc}"
            logger.warning(msg)
            warnings.append(msg)
            results.append(
                OptionStructure(
                    symbol=symbol,
                    name=name,
                    status="error",
                    error=str(exc),
                )
            )

    return results, warnings
