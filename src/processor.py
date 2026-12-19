from __future__ import annotations

from datetime import date, datetime
from typing import Any

from src.models import (
    AssetQuote,
    CalendarEvent,
    CotPosition,
    DailyReport,
    HeatmapDataset,
    MarketSection,
    OptionStructure,
)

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


def format_int(value: int | float | None) -> str:
    if value is None:
        return "--"
    return f"{int(round(value)):,}"


def format_signed_int(value: int | float | None) -> str:
    if value is None:
        return "--"
    return f"{int(round(value)):+,}"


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

    if section.key == "rates":
        section.is_closed_today = False
        section.status_note = f"美国财政部 & 纽约联储 · 截至 {latest_str}"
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
    vix3m = all_quotes.get("^VIX3M")
    if vix and vix.status == "ok" and vix.price is not None:
        if vix.price < 15:
            regime = "低波动 · 市场平稳"
        elif vix.price < 25:
            regime = "正常波动区间"
        else:
            regime = "波动偏高 · 避险升温"
        notes.append({"label": "美股 VIX 恐慌指数", "value": f"{vix.price:.2f}（{regime}）"})

        if vix3m and vix3m.status == "ok" and vix3m.price not in (None, 0.0):
            ratio = vix.price / vix3m.price
            if ratio >= 1.0:
                term_label = "倒挂 · 短期极度恐慌"
            elif ratio >= 0.9:
                term_label = "趋平 · 波动升温"
            else:
                term_label = "升水 · 结构平稳"
            notes.append({"label": "VIX / VIX3M 期限结构", "value": f"{ratio:.2f}（{term_label}）"})

    spread = all_quotes.get("T10Y2Y")
    if spread and spread.status == "ok" and spread.price is not None:
        if spread.price < 0:
            curve = "倒挂 · 衰退预警"
        elif spread.price < 0.5:
            curve = "曲线偏平"
        else:
            curve = "正常陡峭"
        notes.append({"label": "美债 10Y-2Y 利差", "value": f"{spread.price:+.2f}%（{curve}）"})

    hy = all_quotes.get("BAMLH0A0HYM2")
    if hy and hy.status == "ok" and hy.price is not None:
        if hy.price < 3.5:
            credit = "信用宽松 · 风险低"
        elif hy.price < 5.0:
            credit = "信用压力中性"
        else:
            credit = "信用收紧 · 警惕违约风险"
        notes.append({"label": "美国高收益债信用利差", "value": f"{hy.price:.2f}%（{credit}）"})

    sofr = all_quotes.get("SOFR")
    effr = all_quotes.get("EFFR")
    if (
        sofr and sofr.status == "ok" and sofr.price is not None
        and effr and effr.status == "ok" and effr.price is not None
    ):
        funding_bps = (sofr.price - effr.price) * 100.0
        funding_hint = "美元资金面偏紧" if funding_bps >= 15 else "隔夜资金面平稳"
        notes.append({"label": "SOFR − EFFR 资金利差", "value": f"{funding_bps:+.0f} bp（{funding_hint}）"})

    real_rate = all_quotes.get("DFII10")
    if real_rate and real_rate.status == "ok" and real_rate.price is not None:
        notes.append({"label": "美国 10年期实际利率", "value": f"{real_rate.price:.2f}%"})

    tnx = all_quotes.get("DGS10") or all_quotes.get("^TNX")
    if tnx and tnx.status == "ok" and tnx.price is not None:
        delta = f"{tnx.change:+.2f}" if tnx.change is not None else format_pct(tnx.change_pct)
        notes.append(
            {
                "label": "10年期美债收益率",
                "value": f"{tnx.price:.2f}%（{delta}）",
            }
        )

    gold = all_quotes.get("GC=F")
    copper = all_quotes.get("HG=F")
    if (
        gold and gold.status == "ok" and gold.price is not None
        and copper and copper.status == "ok" and copper.price not in (None, 0.0)
    ):
        gc_ratio = gold.price / copper.price
        notes.append({"label": "金铜比 (黄金/铜)", "value": f"{gc_ratio:.1f}（避险 vs 经济景气）"})

    silver = all_quotes.get("SI=F")
    if (
        gold and gold.status == "ok" and gold.price is not None
        and silver and silver.status == "ok" and silver.price not in (None, 0.0)
    ):
        gs_ratio = gold.price / silver.price
        gs_hint = "偏高 · 避险占优" if gs_ratio >= 85 else ("偏低 · 工业/风险偏好强" if gs_ratio <= 65 else "中性区间")
        notes.append({"label": "金银比 (黄金/白银)", "value": f"{gs_ratio:.1f}（{gs_hint}）"})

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
    calendar_events: list[CalendarEvent] | None = None,
    option_structures: list[OptionStructure] | None = None,
    cot_positions: list[CotPosition] | None = None,
    heatmaps: list[HeatmapDataset] | None = None,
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
        calendar_events=calendar_events or [],
        option_structures=option_structures or [],
        cot_positions=cot_positions or [],
        heatmaps=heatmaps or [],
        warnings=warnings,
    )
