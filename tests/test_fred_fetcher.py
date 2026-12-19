from __future__ import annotations

from unittest.mock import patch

from src.fetchers.fred_fetcher import fetch_fred_quotes, parse_treasury_csv
from src.models import AssetQuote

SAMPLE_NOMINAL_CSV = """Date,"3 Mo","2 Yr","10 Yr","30 Yr"
12/18/2026,4.42,4.81,4.98,5.37
12/17/2026,4.41,4.83,4.81,5.35
12/16/2026,4.40,4.80,4.90,5.32
"""

SAMPLE_REAL_CSV = """Date,"5 YR","10 YR","30 YR"
12/18/2026,2.69,2.84,3.22
12/17/2026,2.71,2.86,3.24
12/16/2026,2.66,2.81,3.19
"""


def test_parse_treasury_csv_sorts_ascending() -> None:
    parsed = parse_treasury_csv(SAMPLE_NOMINAL_CSV, {"DGS2": "2 YR", "DGS10": "10 YR"})
    assert [d for d, _ in parsed["DGS2"]] == ["2026-12-16", "2026-12-17", "2026-12-18"]
    assert parsed["DGS10"][-1] == ("2026-12-18", 4.98)


def test_fetch_rates_computes_spread_breakeven_and_nyfed() -> None:
    items = [
        {"symbol": "DGS2", "fred_id": "DGS2", "name": "美国 2年期国债收益率", "unit": "%", "is_indicator": True},
        {"symbol": "DGS10", "fred_id": "DGS10", "name": "美国 10年期国债收益率", "unit": "%", "is_indicator": True},
        {"symbol": "T10Y2Y", "fred_id": "T10Y2Y", "name": "美债 10Y-2Y 利差", "unit": "%", "is_indicator": True},
        {"symbol": "DFII10", "fred_id": "DFII10", "name": "美国 10年期实际利率 (TIPS)", "unit": "%", "is_indicator": True},
        {"symbol": "T10YIE", "fred_id": "T10YIE", "name": "美国 10年期通胀预期", "unit": "%", "is_indicator": True},
        {"symbol": "EFFR", "fred_id": "EFFR", "name": "EFFR", "unit": "%", "is_indicator": True},
        {"symbol": "SOFR", "fred_id": "SOFR", "name": "SOFR", "unit": "%", "is_indicator": True},
    ]

    def _fake_treasury(curve_type: str, year: int) -> str:
        if curve_type == "daily_treasury_yield_curve":
            return SAMPLE_NOMINAL_CSV
        return SAMPLE_REAL_CSV

    def _fake_nyfed(url: str, label: str):
        if "effr" in url:
            return [("2026-12-16", 4.14), ("2026-12-17", 4.14)]
        return [("2026-12-16", 4.15), ("2026-12-17", 4.17)]

    with (
        patch("src.fetchers.fred_fetcher._fetch_treasury_curve_csv", side_effect=_fake_treasury),
        patch("src.fetchers.fred_fetcher._fetch_nyfed_ref_rate", side_effect=_fake_nyfed),
    ):
        quotes, warnings = fetch_fred_quotes(items=items, market_key="rates")

    assert warnings == []
    by_sym = {q.symbol: q for q in quotes}
    assert by_sym["DGS10"].price == 4.98
    assert by_sym["DGS2"].price == 4.81
    # 10Y-2Y spread: Dec 17 was -0.02 (near zero -> change_pct suppressed), Dec 18 is +0.17
    assert by_sym["T10Y2Y"].price == 0.17
    assert by_sym["T10Y2Y"].prev_close == -0.02
    assert round(by_sym["T10Y2Y"].change or 0.0, 2) == 0.19
    assert by_sym["T10Y2Y"].change_pct is None
    # Breakeven inflation = 4.98 - 2.84 = 2.14
    assert by_sym["DFII10"].price == 2.84
    assert by_sym["T10YIE"].price == 2.14
    assert by_sym["EFFR"].price == 4.14
    assert by_sym["SOFR"].price == 4.17


def test_macro_sentiment_notes_and_rates_status() -> None:
    from src.config import load_config
    from src.models import MarketSection
    from src.processor import build_daily_report

    config = load_config("config.yaml")
    rates_section = MarketSection(
        key="rates",
        name="利率、通胀与美元资金面",
        icon="🏦",
        quotes=[
            AssetQuote(symbol="DGS10", name="美国 10年期国债收益率", market_key="rates", price=4.98, prev_close=4.95, change=0.03, change_pct=0.61, unit="%", as_of_date="2026-12-18", is_indicator=True),
            AssetQuote(symbol="T10Y2Y", name="美债 10Y-2Y 利差", market_key="rates", price=-0.12, prev_close=-0.08, change=-0.04, change_pct=None, unit="%", as_of_date="2026-12-18", is_indicator=True),
            AssetQuote(symbol="DFII10", name="美国 10年期实际利率 (TIPS)", market_key="rates", price=2.84, prev_close=2.86, change=-0.02, change_pct=-0.70, unit="%", as_of_date="2026-12-18", is_indicator=True),
            AssetQuote(symbol="EFFR", name="EFFR", market_key="rates", price=4.14, prev_close=4.14, change=0.0, change_pct=0.0, unit="%", as_of_date="2026-12-17", is_indicator=True),
            AssetQuote(symbol="SOFR", name="SOFR", market_key="rates", price=4.17, prev_close=4.15, change=0.02, change_pct=0.48, unit="%", as_of_date="2026-12-17", is_indicator=True),
        ],
    )

    report = build_daily_report(
        report_date="2026-12-19",
        generated_at="2026-12-19 07:33",
        config=config,
        sections=[rates_section],
        warnings=[],
    )

    assert rates_section.status_note == "美国财政部 & 纽约联储 · 截至 2026-12-18"
    assert rates_section.is_closed_today is False
    assert report.top_gainers == []
    assert report.top_losers == []
    note_map = {n["label"]: n["value"] for n in report.sentiment_notes}
    assert "倒挂" in note_map["美债 10Y-2Y 利差"]
    assert "+3 bp" in note_map["SOFR − EFFR 资金利差"]
    assert "2.84%" in note_map["美国 10年期实际利率"]
    assert "4.98%" in note_map["10年期美债收益率"]
