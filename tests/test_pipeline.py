from __future__ import annotations

import json
from pathlib import Path

from src.config import load_config
from src.models import AssetQuote, MarketSection
from src.notifier_email import build_email_subject, build_plain_text_fallback
from src.processor import (
    annotate_section_status,
    build_daily_report,
    build_sparkline_svg,
    format_pct,
    format_price,
)
from src.renderer import build_static_site, render_email_html, save_report_json

ROOT_DIR = Path(__file__).resolve().parent.parent


def _sample_sections() -> list[MarketSection]:
    return [
        MarketSection(
            key="cn",
            name="A 股市场",
            icon="🇨🇳",
            quotes=[
                AssetQuote(
                    symbol="000001.SS",
                    name="上证指数",
                    market_key="cn",
                    price=3380.25,
                    prev_close=3350.00,
                    change=30.25,
                    change_pct=0.903,
                    as_of_date="2026-12-18",
                    history_7d=[3310.0, 3325.0, 3340.0, 3350.0, 3380.25],
                ),
            ],
            extra_metrics=[{"label": "全市场成交额", "value": "15,200 亿元"}],
        ),
        MarketSection(
            key="us",
            name="美股市场",
            icon="🇺🇸",
            quotes=[
                AssetQuote(
                    symbol="^GSPC",
                    name="标普 500",
                    market_key="us",
                    price=6050.5,
                    prev_close=6080.0,
                    change=-29.5,
                    change_pct=-0.485,
                    as_of_date="2026-12-18",
                    history_7d=[6020.0, 6040.0, 6070.0, 6080.0, 6050.5],
                ),
                AssetQuote(
                    symbol="^VIX",
                    name="VIX 恐慌指数",
                    market_key="us",
                    price=14.2,
                    prev_close=15.0,
                    change=-0.8,
                    change_pct=-5.33,
                    as_of_date="2026-12-18",
                    is_indicator=True,
                ),
            ],
        ),
        MarketSection(
            key="crypto",
            name="加密货币",
            icon="🪙",
            quotes=[
                AssetQuote(
                    symbol="BTC",
                    name="比特币 (BTC)",
                    market_key="crypto",
                    price=98500.0,
                    prev_close=96000.0,
                    change=2500.0,
                    change_pct=2.604,
                    unit="$",
                    as_of_date="2026-12-19",
                    history_7d=[94000.0, 95200.0, 96000.0, 97800.0, 98500.0],
                ),
            ],
            extra_metrics=[{"label": "加密恐惧与贪婪指数", "value": "68 / 100（贪婪）"}],
        ),
    ]


def test_formatting_and_sparkline() -> None:
    assert format_price(3380.25, "") == "3,380.25"
    assert format_price(4.25, "%") == "4.25%"
    assert format_price(0.12345, "$") == "$0.1235"
    assert format_pct(1.5) == "+1.50%"
    assert format_pct(-0.25) == "-0.25%"

    svg = build_sparkline_svg([10.0, 11.0, 12.0], change_pct=2.5, color_scheme="cn")
    assert "<svg" in svg
    assert "#dc2626" in svg  # cn scheme: up is red

    svg_us = build_sparkline_svg([10.0, 11.0, 12.0], change_pct=2.5, color_scheme="us")
    assert "#16a34a" in svg_us  # us scheme: up is green


def test_section_closure_annotation() -> None:
    sec = MarketSection(
        key="hk",
        name="港股市场",
        icon="🇭🇰",
        quotes=[AssetQuote(symbol="^HSI", name="恒生指数", market_key="hk", price=20000.0, as_of_date="2026-12-15")],
    )
    annotate_section_status(sec, "2026-12-19")
    assert sec.is_closed_today is True
    assert "休市" in sec.status_note


def test_full_report_render_and_archive(tmp_path: Path) -> None:
    config = load_config(ROOT_DIR / "config.yaml")
    sections = _sample_sections()
    report = build_daily_report(
        report_date="2026-12-19",
        generated_at="2026-12-19 07:33",
        config=config,
        sections=sections,
        warnings=["测试降级提示"],
    )

    # Indicators (^VIX) should not appear in top gainers/losers
    loser_symbols = [q.symbol for q in report.top_losers]
    assert "^VIX" not in loser_symbols
    assert "^GSPC" in loser_symbols
    assert report.top_gainers[0].symbol == "BTC"
    assert any("VIX" in n["label"] for n in report.sentiment_notes)

    data_dir = tmp_path / "data"
    dist_dir = tmp_path / "dist"
    templates_dir = ROOT_DIR / "templates"

    json_path = save_report_json(report, data_dir)
    assert json_path.exists()
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["report_date"] == "2026-12-19"

    outputs = build_static_site(
        latest_report=report,
        data_dir=data_dir,
        templates_dir=templates_dir,
        dist_dir=dist_dir,
    )
    index_html = outputs["index"].read_text(encoding="utf-8")
    archive_html = outputs["archive"].read_text(encoding="utf-8")
    dated_html = outputs["latest_dated"].read_text(encoding="utf-8")

    assert "每日全球市场行情汇总" in index_html
    assert "上证指数" in index_html
    assert "比特币 (BTC)" in index_html
    assert "<svg" in index_html
    assert (dist_dir / ".nojekyll").exists()
    assert "2026-12-19" in archive_html
    assert "返回最新" not in index_html
    assert "2026-12-19" in dated_html

    email_html = render_email_html(
        report,
        templates_dir=templates_dir,
        site_url="https://example.github.io/daily-market-summary",
    )
    assert "在网页端查看完整版" in email_html
    assert "https://example.github.io/daily-market-summary/reports/2026-12-19.html" in email_html

    subject = build_email_subject(report)
    assert "[2026-12-19]" in subject
    plain = build_plain_text_fallback(report, "https://example.github.io/daily-market-summary")
    assert "比特币 (BTC)" in plain
