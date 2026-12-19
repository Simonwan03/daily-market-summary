from __future__ import annotations

from unittest.mock import patch

from src.fetchers.fred_fetcher import fetch_fred_quotes, parse_fred_csv
from src.models import AssetQuote

SAMPLE_FRED_CSV = """observation_date,DGS2,DGS10,T10Y2Y,BAMLH0A0HYM2
2026-12-15,4.10,4.20,0.10,3.10
2026-12-16,4.12,4.10,-0.02,3.15
2026-12-17,.,.,.,3.20
2026-12-18,4.05,4.12,0.07,3.25
"""


def test_parse_fred_csv_skips_missing_dots() -> None:
    parsed = parse_fred_csv(SAMPLE_FRED_CSV, ["DGS2", "DGS10", "T10Y2Y", "BAMLH0A0HYM2"])
    assert len(parsed["DGS2"]) == 3
    assert parsed["DGS2"][-1] == ("2026-12-18", 4.05)
    assert len(parsed["BAMLH0A0HYM2"]) == 4
    assert parsed["BAMLH0A0HYM2"][-1] == ("2026-12-18", 3.25)


def test_fetch_fred_quotes_handles_near_zero_spread_and_fallback() -> None:
    items = [
        {"symbol": "DGS2", "fred_id": "DGS2", "name": "美国 2年期国债收益率", "unit": "%", "is_indicator": True},
        {"symbol": "T10Y2Y", "fred_id": "T10Y2Y", "name": "美债 10Y-2Y 利差", "unit": "%", "is_indicator": True},
        {
            "symbol": "DGS30",
            "fred_id": "DGS30",
            "yf_fallback": "^TYX",
            "name": "美国 30年期国债收益率",
            "unit": "%",
            "is_indicator": True,
        },
    ]

    mock_yf_30y = AssetQuote(
        symbol="^TYX",
        name="美国 30年期国债收益率",
        market_key="rates",
        price=4.65,
        prev_close=4.60,
        change=0.05,
        change_pct=1.087,
        unit="%",
        as_of_date="2026-12-18",
        is_indicator=True,
        status="ok",
    )

    with (
        patch("src.fetchers.fred_fetcher._download_fred_csv", return_value=SAMPLE_FRED_CSV),
        patch("src.fetchers.yf_fetcher.fetch_yf_quotes", return_value=[mock_yf_30y]) as mock_yf,
    ):
        quotes, warnings = fetch_fred_quotes(items=items, market_key="rates")

    assert [q.symbol for q in quotes] == ["DGS2", "T10Y2Y", "DGS30"]

    dgs2 = quotes[0]
    assert dgs2.price == 4.05
    assert dgs2.prev_close == 4.12
    assert round(dgs2.change or 0.0, 2) == -0.07
    assert dgs2.change_pct is not None
    assert dgs2.history_7d == [4.10, 4.12, 4.05]

    # T10Y2Y prev_close=-0.02 (near zero) -> change_pct suppressed to None, absolute change preserved
    spread = quotes[1]
    assert spread.price == 0.07
    assert spread.prev_close == -0.02
    assert round(spread.change or 0.0, 2) == 0.09
    assert spread.change_pct is None

    # DGS30 missing from CSV -> fell back cleanly to yfinance and restored original symbol
    dgs30 = quotes[2]
    assert dgs30.symbol == "DGS30"
    assert dgs30.price == 4.65
    assert len(warnings) == 1
    mock_yf.assert_called_once()


def test_macro_sentiment_notes_and_rates_status() -> None:
    from src.config import load_config
    from src.models import MarketSection
    from src.processor import build_daily_report

    config = load_config("config.yaml")
    rates_section = MarketSection(
        key="rates",
        name="利率、通胀与信用利差",
        icon="🏦",
        quotes=[
            AssetQuote(
                symbol="DGS10",
                name="美国 10年期国债收益率",
                market_key="rates",
                price=4.25,
                prev_close=4.20,
                change=0.05,
                change_pct=1.19,
                unit="%",
                as_of_date="2026-12-18",
                is_indicator=True,
            ),
            AssetQuote(
                symbol="T10Y2Y",
                name="美债 10Y-2Y 利差",
                market_key="rates",
                price=-0.12,
                prev_close=-0.08,
                change=-0.04,
                change_pct=None,
                unit="%",
                as_of_date="2026-12-18",
                is_indicator=True,
            ),
            AssetQuote(
                symbol="BAMLH0A0HYM2",
                name="美国高收益债信用利差 (HY OAS)",
                market_key="rates",
                price=3.15,
                prev_close=3.10,
                change=0.05,
                change_pct=1.61,
                unit="%",
                as_of_date="2026-12-18",
                is_indicator=True,
            ),
            AssetQuote(
                symbol="DFII10",
                name="美国 10年期实际利率 (TIPS)",
                market_key="rates",
                price=1.95,
                prev_close=1.92,
                change=0.03,
                change_pct=1.56,
                unit="%",
                as_of_date="2026-12-18",
                is_indicator=True,
            ),
        ],
    )

    report = build_daily_report(
        report_date="2026-12-19",
        generated_at="2026-12-19 07:33",
        config=config,
        sections=[rates_section],
        warnings=[],
    )

    assert rates_section.status_note == "美联储 FRED · 截至 2026-12-18"
    assert rates_section.is_closed_today is False
    # All rate indicators should be excluded from top_gainers / top_losers
    assert report.top_gainers == []
    assert report.top_losers == []
    note_map = {n["label"]: n["value"] for n in report.sentiment_notes}
    assert "倒挂" in note_map["美债 10Y-2Y 利差"]
    assert "信用宽松" in note_map["美国高收益债信用利差"]
    assert "1.95%" in note_map["美国 10年期实际利率"]
    assert "4.25%" in note_map["10年期美债收益率"]
