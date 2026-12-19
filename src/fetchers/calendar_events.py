from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta

from src.models import CalendarEvent

# Official Federal Reserve FOMC rate-decision meeting final dates (2026–2028)
FOMC_DECISION_DATES: tuple[str, ...] = (
    # 2026
    "2026-01-28",
    "2026-03-18",
    "2026-04-29",
    "2026-06-17",
    "2026-07-29",
    "2026-09-16",
    "2026-10-28",
    "2026-12-09",
    # 2027 (7 rate-decision meetings; Oct 26-27 is strategy-only)
    "2027-01-27",
    "2027-03-17",
    "2027-04-28",
    "2027-06-09",
    "2027-07-28",
    "2027-09-15",
    "2027-11-17",
    # 2028
    "2028-01-26",
)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th occurrence (1-indexed) of weekday (0=Mon..6=Sun) in year-month."""
    first_wd, _ = calendar.monthrange(year, month)
    offset = (weekday - first_wd) % 7
    day = 1 + offset + (n - 1) * 7
    return date(year, month, day)


def _second_last_weekday_of_month(year: int, month: int) -> date:
    """Approximate HK futures/options expiry: 2nd-to-last Mon–Fri business day of month."""
    _, last_day = calendar.monthrange(year, month)
    d = date(year, month, last_day)
    weekdays_found = 0
    while d.month == month:
        if d.weekday() < 5:
            weekdays_found += 1
            if weekdays_found == 2:
                return d
        d -= timedelta(days=1)
    return date(year, month, last_day)


def _next_monthly_date(ref_date: date, compute_fn) -> date:
    """Find the nearest date >= ref_date from a per-(year, month) date function."""
    year, month = ref_date.year, ref_date.month
    candidate = compute_fn(year, month)
    if candidate >= ref_date:
        return candidate
    if month == 12:
        return compute_fn(year + 1, 1)
    return compute_fn(year, month + 1)


def next_us_monthly_opex(ref_date: date) -> date:
    """US monthly equity/index options expiration: 3rd Friday of the month."""
    return _next_monthly_date(ref_date, lambda y, m: _nth_weekday_of_month(y, m, 4, 3))


def next_quad_witching(ref_date: date) -> date:
    """US Quadruple Witching: 3rd Friday of March, June, September, December."""
    for year in (ref_date.year, ref_date.year + 1):
        for month in (3, 6, 9, 12):
            candidate = _nth_weekday_of_month(year, month, 4, 3)
            if candidate >= ref_date:
                return candidate
    return _nth_weekday_of_month(ref_date.year + 1, 3, 4, 3)


def next_cn_futures_expiry(ref_date: date) -> date:
    """China CSI300/SSE50/CSI500 index futures delivery: 3rd Friday of the month."""
    return _next_monthly_date(ref_date, lambda y, m: _nth_weekday_of_month(y, m, 4, 3))


def next_cn_etf_option_expiry(ref_date: date) -> date:
    """China 50/300 ETF options expiration: 4th Wednesday of the month."""
    return _next_monthly_date(ref_date, lambda y, m: _nth_weekday_of_month(y, m, 2, 4))


def next_hk_futures_expiry(ref_date: date) -> date:
    """Hong Kong HSI/HSCEI futures & options expiry (approx 2nd-to-last weekday)."""
    return _next_monthly_date(ref_date, _second_last_weekday_of_month)


def next_fomc_decision(ref_date: date) -> date | None:
    """Return the next scheduled FOMC rate-decision date >= ref_date."""
    for ds in FOMC_DECISION_DATES:
        d = datetime.strptime(ds, "%Y-%m-%d").date()
        if d >= ref_date:
            return d
    return None


def build_macro_calendar_events(report_date_str: str) -> list[CalendarEvent]:
    """Compute upcoming macro & derivatives settlement countdown events."""
    try:
        ref_date = datetime.strptime(report_date_str[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        ref_date = date.today()

    events: list[CalendarEvent] = []

    # 1. US Monthly OpEx (or Quad Witching if the next monthly OpEx is in Mar/Jun/Sep/Dec)
    us_opex = next_us_monthly_opex(ref_date)
    us_days = (us_opex - ref_date).days
    is_quad = us_opex.month in (3, 6, 9, 12)
    events.append(
        CalendarEvent(
            title="美股四巫日（期权/期货共振到期）" if is_quad else "美股月度期权交割日 (OpEx)",
            event_date=us_opex.strftime("%Y-%m-%d"),
            days_until=us_days,
            category="opex",
            is_urgent=us_days <= 3,
            note="股指/个股期货与期权同步到期，注意波动放大" if is_quad else "关注 SPY/QQQ Max Pain 与 Gamma 钉住效应",
        )
    )

    # If next monthly OpEx is NOT quad witching, also show the upcoming Quad Witching date
    if not is_quad:
        qw = next_quad_witching(ref_date)
        qw_days = (qw - ref_date).days
        events.append(
            CalendarEvent(
                title="美股下一次四巫日",
                event_date=qw.strftime("%Y-%m-%d"),
                days_until=qw_days,
                category="opex",
                is_urgent=qw_days <= 5,
                note="季度四重衍生品交割日",
            )
        )

    # 2. FOMC Meeting
    fomc = next_fomc_decision(ref_date)
    if fomc is not None:
        fomc_days = (fomc - ref_date).days
        has_sep = fomc.month in (3, 6, 9, 12)
        events.append(
            CalendarEvent(
                title="美联储 FOMC 议息决议" + ("（含点阵图）" if has_sep else ""),
                event_date=fomc.strftime("%Y-%m-%d"),
                days_until=fomc_days,
                category="fomc",
                is_urgent=fomc_days <= 3,
                note="美东 14:00 公布利率决议（次日凌晨北京时间）",
            )
        )

    # 3. China A-Share ETF Option Expiry (4th Wednesday)
    cn_opt = next_cn_etf_option_expiry(ref_date)
    cn_opt_days = (cn_opt - ref_date).days
    events.append(
        CalendarEvent(
            title="A 股 ETF 期权交割日",
            event_date=cn_opt.strftime("%Y-%m-%d"),
            days_until=cn_opt_days,
            category="cn_opex",
            is_urgent=cn_opt_days <= 2,
            note="上证50 / 沪深300 ETF 期权（每月第4个周三）",
        )
    )

    # 4. HK Index Futures / Options Expiry
    hk_exp = next_hk_futures_expiry(ref_date)
    hk_days = (hk_exp - ref_date).days
    events.append(
        CalendarEvent(
            title="港股期指 / 期权结算日",
            event_date=hk_exp.strftime("%Y-%m-%d"),
            days_until=hk_days,
            category="hk_opex",
            is_urgent=hk_days <= 2,
            note="恒指 / 国指期货期权（月末倒数第2个交易日）",
        )
    )

    events.sort(key=lambda e: (e.days_until, e.event_date))
    return events
