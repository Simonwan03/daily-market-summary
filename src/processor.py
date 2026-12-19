from __future__ import annotations

from datetime import date, datetime
from typing import Any

from src.models import AssetQuote, DailyReport, MarketSection

COLOR_PALETTES = {
    "cn": {"up": "#dc2626", "down": "#16a34a", "flat": "#64748b", "up_bg": "#fef2f2", "down_bg": "#f0fdf4"},
    "us": {"up": "#16a34a", "down": "#dc2626", "flat": "#64748b", "up_bg": "#f0fdf4", "down_bg": "#fef2f2"},
}


def get_palette(color_scheme: str = "cn") -> dict[str, str]:
    return COLOR_PALETTES.get(color_scheme, COLOR_PALETTES["cn"])


def change_direction(change_pct: float | None) -> str:
    if change_pct is None or abs(change_pct) < 1e-6:
        return "flat"
    return "up" if change_pct > 0 else "down"


def format_price(price: float | None, unit: str = "") -> str:
    if price is None:
        return "--"
    if unit == "%":
        return f"{price:.2f}%"
    if abs(price) >= 1000:
        formatted = f"{price:,.2f}"
    elif abs(price) >= 1:
        formatted = f"{price:,.2f}"
    else:
        formatted = f"{price:.4f}"
    return f"{unit}{formatted}" if unit else formatted


def format_change(change: float | None, unit: str = "") -> str:
    if change is None:
        return "--"
    if unit == "%":
        return f"{change:+.2f}"
    if abs(change) >= 1:
        return f"{change:+,.2f}"
    return f"{change:+.4f}"


def format_pct(change_pct: float | None) -> str:
    if change_pct is None:
        return "--"
    return f"{change_pct:+.2f}%"


def format_compact(value: float | None, prefix: str = "") -> str:
    if value is None or value <= 0:
        return "--"
    for threshold, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= threshold:
            return f"{prefix}{value / threshold:.2f}{suffix}"
    return f"{prefix}{value:.0f}"


def build_sparkline_svg(
    points: list[float],
    change_pct: float | None,
    color_scheme: str = "cn",
    width: int = 92,
    height: int = 28,
) -> str:
    """Generate a compact self-contained inline SVG sparkline."""
    if not points or len(points) < 2:
        return ""

    palette = get_palette(color_scheme)
    direction = change_direction(change_pct)
    stroke = palette[direction]

    min_v = min(points)
    max_v = max(points)
    span = max_v - min_v
    pad_x = 3.0
    pad_y = 4.0
    usable_w = width - pad_x * 2
    usable_h = height - pad_y * 2

    coords: list[tuple[float, float]] = []
    n = len(points)
    for idx, val in enumerate(points):
        x = pad_x + (idx / (n - 1)) * usable_w
        if span == 0:
            y = height / 2.0
        else:
            y = pad_y + usable_h - ((val - min_v) / span) * usable_h
        coords.append((round(x, 1), round(y, 1)))

    poly_points = " ".join(f"{x},{y}" for x, y in coords)
    last_x, last_y = coords[-1]
    area_points = f"{coords[0][0]},{height - 1} {poly_points} {last_x},{height - 1}"

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" aria-hidden="true" style="display:block;">'
        f'<polygon points="{area_points}" fill="{stroke}" fill-opacity="0.12" />'
        f'<polyline fill="none" stroke="{stroke}" stroke-width="1.8" '
        f'stroke-linecap="round" stroke-linejoin="round" points="{poly_points}" />'
        f'<circle cx="{last_x}" cy="{last_y}" r="2.3" fill="{stroke}" />'
        f"</svg>"
    )


def _parse_iso_date(date_str: str) -> date | None:
    try:
        return datetime.strptime(date_str[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def annotate_section_status(section: MarketSection, report_date_str: str) -> None:
    """Compute latest trade date and closed/holiday status for a market section."""
    valid_dates = [q.as_of_date for q in section.quotes if q.status == "ok" and q.as_of_date]
    if not valid_dates:
        section.latest_trade_date = ""
        section.is_closed_today = True
        section.status_note = "暂无可用行情数据"
        return

    latest_str = max(valid_dates)
    section.latest_trade_date = latest_str

    if section.key == "crypto":
        section.is_closed_today = False
        section.status_note = f"7×24 实时（24h 涨跌 · {latest_str}）"
        return

    report_d = _parse_iso_date(report_date_str)
    latest_d = _parse_iso_date(latest_str)
    if report_d and latest_d:
        gap_days = (report_d - latest_d).days
        if gap_days > 1:
            section.is_closed_today = True
            section.status_note = f"休市 · 最近交易日 {latest_str}"
            return

    section.is_closed_today = False
    section.status_note = f"最近收盘 {latest_str}"


def _build_sentiment_notes(
    all_quotes: dict[str, AssetQuote],
    sections: list[MarketSection],
) -> list[dict[str, str]]:
    notes: list[dict[str, str]] = []

    vix = all_quotes.get("^VIX")
    if vix and vix.status == "ok" and vix.price is not None:
        if vix.price < 15:
            regime = "低波动 · 市场平稳"
        elif vix.price < 25:
            regime = "正常波动区间"
        else:
            regime = "波动偏高 · 避险升温"
        notes.append({"label": "美股 VIX 恐慌指数", "value": f"{vix.price:.2f}（{regime}）"})

    tnx = all_quotes.get("^TNX")
    if tnx and tnx.status == "ok" and tnx.price is not None:
        notes.append(
            {
                "label": "10年期美债收益率",
                "value": f"{tnx.price:.2f}%（{format_pct(tnx.change_pct)}）",
            }
        )

    for sec in sections:
        for metric in sec.extra_metrics:
            notes.append(metric)

    return notes


def build_daily_report(
    report_date: str,
    generated_at: str,
    config: dict[str, Any],
    sections: list[MarketSection],
    warnings: list[str],
) -> DailyReport:
    """Assemble normalized sections into a complete DailyReport with rule-based analytics."""
    report_cfg = config.get("report", {})
    title = report_cfg.get("title", "每日全球市场行情汇总")
    tz = report_cfg.get("timezone", "Asia/Shanghai")
    color_scheme = report_cfg.get("color_scheme", "cn")

    all_quotes: dict[str, AssetQuote] = {}
    rankable_quotes: list[AssetQuote] = []

    for section in sections:
        annotate_section_status(section, report_date)
        for q in section.quotes:
            if q.history_7d and not q.sparkline_svg:
                q.sparkline_svg = build_sparkline_svg(q.history_7d, q.change_pct, color_scheme)
            all_quotes[q.symbol] = q
            if q.status == "ok" and q.change_pct is not None and not q.is_indicator:
                rankable_quotes.append(q)

    highlight_symbols = config.get("highlights", [])
    highlights = [all_quotes[sym] for sym in highlight_symbols if sym in all_quotes]

    gainers = sorted(
        [q for q in rankable_quotes if (q.change_pct or 0) > 0],
        key=lambda x: x.change_pct or 0.0,
        reverse=True,
    )[:3]
    losers = sorted(
        [q for q in rankable_quotes if (q.change_pct or 0) < 0],
        key=lambda x: x.change_pct or 0.0,
    )[:3]

    sentiment_notes = _build_sentiment_notes(all_quotes, sections)

    return DailyReport(
        report_date=report_date,
        generated_at=generated_at,
        title=title,
        timezone=tz,
        color_scheme=color_scheme,
        highlights=highlights,
        sections=sections,
        top_gainers=gainers,
        top_losers=losers,
        sentiment_notes=sentiment_notes,
        warnings=warnings,
    )
