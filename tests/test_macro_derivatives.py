from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import patch

from src.config import load_config
from src.fetchers.calendar_events import (
    build_macro_calendar_events,
    next_cn_etf_option_expiry,
    next_fomc_decision,
    next_hk_futures_expiry,
    next_quad_witching,
    next_us_monthly_opex,
)
from src.fetchers.cot_fetcher import parse_cot_rows
from src.fetchers.fred_fetcher import fetch_fed_net_liquidity
from src.fetchers.options_fetcher import _select_target_expiry, compute_option_metrics
from src.models import AssetQuote, DailyReport, MarketSection, OptionStructure
from src.processor import build_daily_report
from src.renderer import build_static_site, render_email_html

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_calendar_events_calculations() -> None:
    # Dec 2026: 3rd Friday is Dec 18 (Quad Witching); on Dec 19 next OpEx is Jan 15, 2027
    assert next_us_monthly_opex(date(2026, 12, 16)) == date(2026, 12, 18)
    assert next_quad_witching(date(2026, 12, 16)) == date(2026, 12, 18)
    assert next_us_monthly_opex(date(2026, 12, 19)) == date(2027, 1, 15)
    assert next_quad_witching(date(2026, 12, 19)) == date(2027, 3, 19)

    # Dec 2026: 4th Wednesday is Dec 23
    assert next_cn_etf_option_expiry(date(2026, 12, 19)) == date(2026, 12, 23)
    # Dec 2026: 31st is Thu, 30th is Wed -> 2nd-to-last weekday is Dec 30
    assert next_hk_futures_expiry(date(2026, 12, 19)) == date(2026, 12, 30)
    # Next FOMC after Dec 19, 2026 is Jan 27, 2027
    assert next_fomc_decision(date(2026, 12, 19)) == date(2027, 1, 27)

    events = build_macro_calendar_events("2026-12-16")
    assert events[0].event_date == "2026-12-18"
    assert events[0].days_until == 2
    assert events[0].is_urgent is True
    assert "四巫日" in events[0].title


def test_option_metrics_and_expiry_selection() -> None:
    calls = [
        {"strike": 590.0, "openInterest": 1000, "volume": 300},
        {"strike": 600.0, "openInterest": 5000, "volume": 1200},
        {"strike": 610.0, "openInterest": 8000, "volume": 900},
        {"strike": 620.0, "openInterest": float("nan"), "volume": 100},
    ]
    puts = [
        {"strike": 580.0, "openInterest": 9000, "volume": 1000},
        {"strike": 590.0, "openInterest": 4000, "volume": 600},
        {"strike": 600.0, "openInterest": 6000, "volume": 1400},
    ]
    metrics = compute_option_metrics(calls, puts, underlying_price=595.0)
    assert metrics["call_oi"] == 14000
    assert metrics["put_oi"] == 19000
    assert round(metrics["put_call_oi_ratio"], 2) == 1.36
    assert metrics["call_wall"] == 610.0
    assert metrics["put_wall"] == 580.0
    # At strike 600: call pain = (600-590)*1000 = 10k; put pain = 0 -> total 10k (minimum)
    assert metrics["max_pain"] == 600.0
    assert round(metrics["max_pain_diff_pct"], 2) == 0.84

    chosen = _select_target_expiry(["2026-12-21", "2027-01-08", "2027-01-15"], date(2026, 12, 19))
    assert chosen == "2027-01-15"


def test_parse_cot_rows() -> None:
    rows = [
        {
            "cftc_contract_market_code": "088691",
            "report_date_as_yyyy_mm_dd": "2026-12-15T00:00:00.000",
            "noncomm_positions_long_all": "300000",
            "noncomm_positions_short_all": "80000",
            "open_interest_all": "520000",
        },
        {
            "cftc_contract_market_code": "088691",
            "report_date_as_yyyy_mm_dd": "2026-12-08T00:00:00.000",
            "noncomm_positions_long_all": "290000",
            "noncomm_positions_short_all": "85000",
            "open_interest_all": "510000",
        },
    ]
    items = [
        {"code": "088691", "name": "COMEX 黄金期货"},
        {"code": "13874A", "name": "标普 500 期货"},
    ]
    positions = parse_cot_rows(rows, items)
    assert len(positions) == 2

    gold = positions[0]
    assert gold.status == "ok"
    assert gold.report_date == "2026-12-15"
    assert gold.long_positions == 300000
    assert gold.short_positions == 80000
    assert gold.net_positions == 220000
    assert gold.net_change == 15000
    assert gold.bias == "投机偏多"

    sp = positions[1]
    assert sp.status == "error"


def test_fed_net_liquidity_unit_scaling() -> None:
    tga_resp = {
        "data": [
            {"record_date": "2026-12-17", "open_today_bal": "902930", "close_today_bal": "null"},
            {"record_date": "2026-12-16", "open_today_bal": "924399", "close_today_bal": "null"},
            {"record_date": "2026-12-15", "open_today_bal": "935705", "close_today_bal": "null"},
            {"record_date": "2026-12-14", "open_today_bal": "847773", "close_today_bal": "null"},
            {"record_date": "2026-12-11", "open_today_bal": "811439", "close_today_bal": "null"},
        ]
    }
    rrp_resp = {
        "repo": {
            "operations": [
                {"operationDate": "2026-12-18", "operationType": "Reverse Repo", "totalAmtAccepted": 468000000},
                {"operationDate": "2026-12-17", "operationType": "Reverse Repo", "totalAmtAccepted": 19502000000},
            ]
        }
    }

    class _Resp:
        def __init__(self, data):
            self._data = data
        def raise_for_status(self):
            pass
        def json(self):
            return self._data

    def _fake_get(url, **kwargs):
        if "fiscaldata" in url:
            return _Resp(tga_resp)
        return _Resp(rrp_resp)

    with patch("src.fetchers.fred_fetcher.requests.get", side_effect=_fake_get):
        metrics, warn = fetch_fed_net_liquidity()

    assert warn is None
    assert len(metrics) == 2
    assert "$902.9B" in metrics[0]["value"]
    assert "+91.5B" in metrics[0]["value"]
    assert "$0.47B" in metrics[1]["value"]


def test_full_macro_report_with_derivatives_render_and_roundtrip(tmp_path: Path) -> None:
    config = load_config(ROOT_DIR / "config.yaml")
    sections = [
        MarketSection(
            key="commodities",
            name="大宗商品与能源",
            icon="🛢️",
            quotes=[
                AssetQuote(symbol="GC=F", name="COMEX 黄金", market_key="commodities", price=2700.0, prev_close=2680.0, change=20.0, change_pct=0.75, unit="$", as_of_date="2026-12-18"),
                AssetQuote(symbol="SI=F", name="COMEX 白银", market_key="commodities", price=30.0, prev_close=30.5, change=-0.5, change_pct=-1.64, unit="$", as_of_date="2026-12-18"),
                AssetQuote(symbol="HG=F", name="COMEX 铜", market_key="commodities", price=4.5, prev_close=4.4, change=0.1, change_pct=2.27, unit="$", as_of_date="2026-12-18"),
            ],
        ),
        MarketSection(
            key="indices",
            name="全球核心股指与波动率",
            icon="🌐",
            quotes=[
                AssetQuote(symbol="^VIX", name="VIX 恐慌指数", market_key="indices", price=26.0, prev_close=20.0, change=6.0, change_pct=30.0, as_of_date="2026-12-18", is_indicator=True),
                AssetQuote(symbol="^VIX3M", name="VIX3M", market_key="indices", price=24.0, prev_close=22.0, change=2.0, change_pct=9.09, as_of_date="2026-12-18", is_indicator=True),
            ],
        ),
    ]
    events = build_macro_calendar_events("2026-12-19")
    opts = [
        OptionStructure(
            symbol="SPY",
            name="标普 500 ETF (SPY)",
            expiry="2027-01-15",
            underlying_price=595.0,
            call_oi=1400000,
            put_oi=1900000,
            put_call_oi_ratio=1.36,
            call_volume=300000,
            put_volume=350000,
            put_call_vol_ratio=1.17,
            max_pain=600.0,
            max_pain_diff_pct=0.84,
            call_wall=610.0,
            put_wall=580.0,
        )
    ]
    cots = parse_cot_rows(
        [
            {
                "cftc_contract_market_code": "088691",
                "report_date_as_yyyy_mm_dd": "2026-12-15T00:00:00.000",
                "noncomm_positions_long_all": "300000",
                "noncomm_positions_short_all": "80000",
                "open_interest_all": "520000",
            }
        ],
        [{"code": "088691", "name": "COMEX 黄金期货"}],
    )

    report = build_daily_report(
        report_date="2026-12-19",
        generated_at="2026-12-19 07:33",
        config=config,
        sections=sections,
        warnings=[],
        calendar_events=events,
        option_structures=opts,
        cot_positions=cots,
    )

    # Check derived ratios in sentiment_notes
    note_map = {n["label"]: n["value"] for n in report.sentiment_notes}
    assert "倒挂" in note_map["VIX / VIX3M 期限结构"]
    assert "600.0" in note_map["金铜比 (黄金/铜)"]
    assert "90.0" in note_map["金银比 (黄金/白银)"]

    # JSON roundtrip preserves all new fields
    restored = DailyReport.from_dict(report.to_dict())
    assert len(restored.calendar_events) == len(events)
    assert len(restored.option_structures) == 1
    assert restored.option_structures[0].max_pain == 600.0
    assert len(restored.cot_positions) == 1
    assert restored.cot_positions[0].net_positions == 220000

    # Render web + email HTML
    outputs = build_static_site(
        latest_report=restored,
        data_dir=tmp_path / "data",
        templates_dir=ROOT_DIR / "templates",
        dist_dir=tmp_path / "dist",
    )
    web_html = outputs["index"].read_text(encoding="utf-8")
    assert "美股月度期权交割日" in web_html
    assert "美股核心 ETF 期权持仓结构" in web_html
    assert "Max Pain" in web_html
    assert "CFTC COT 机构期货多空持仓" in web_html
    assert "COMEX 黄金期货" in web_html

    email_html = render_email_html(
        restored,
        templates_dir=ROOT_DIR / "templates",
        site_url="https://example.github.io/daily-market-summary",
    )
    assert "近期交割日与宏观日历" in email_html
    assert "美股核心 ETF 期权持仓结构" in email_html
    assert "CFTC COT 机构期货多空持仓" in email_html


def test_heatmap_fetcher_and_template_rendering(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from decimal import Decimal
    from types import SimpleNamespace

    from src.fetchers.heatmap_fetcher import fetch_heatmaps

    class _FakeLbCtx:
        def __init__(self) -> None:
            self.calls: list[list[str]] = []

        def quote(self, symbols: list[str]) -> list[SimpleNamespace]:
            self.calls.append(list(symbols))
            ts = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
            out = []
            for idx, sym in enumerate(symbols):
                # Alternate up and down moves
                prev = Decimal("100.00")
                last = Decimal("102.50") if idx % 2 == 0 else Decimal("98.50")
                out.append(
                    SimpleNamespace(
                        symbol=sym,
                        last_done=last,
                        prev_close=prev,
                        volume=1000000,
                        timestamp=ts,
                    )
                )
            return out

    fake_ctx = _FakeLbCtx()
    heatmaps, warnings = fetch_heatmaps(preset_keys=["SPY", "QQQ"], lb_ctx=fake_ctx)

    assert warnings == []
    # Deduplicated single batch quote call across both SPY and QQQ
    assert len(fake_ctx.calls) == 1
    assert [h.key for h in heatmaps] == ["SPY", "QQQ"]
    assert heatmaps[0].up_count + heatmaps[0].down_count == len(heatmaps[0].tiles)
    assert heatmaps[1].up_count + heatmaps[1].down_count == len(heatmaps[1].tiles)
    assert any(t.symbol == "AAPL" and t.change_pct == 2.5 for t in heatmaps[0].tiles)
    assert any(t.symbol == "BRK.B" for t in heatmaps[0].tiles)

    # Full report JSON roundtrip + HTML render with heatmaps
    config = load_config(ROOT_DIR / "config.yaml")
    report = build_daily_report(
        report_date="2026-12-19",
        generated_at="2026-12-19 17:55",
        config=config,
        sections=[],
        warnings=[],
        heatmaps=heatmaps,
    )
    restored = DailyReport.from_dict(report.to_dict())
    assert len(restored.heatmaps) == 2

    outputs = build_static_site(
        latest_report=restored,
        data_dir=tmp_path / "data",
        templates_dir=ROOT_DIR / "templates",
        dist_dir=tmp_path / "dist",
    )
    web_html = outputs["index"].read_text(encoding="utf-8")
    assert "美股权重涨跌热力图" in web_html
    assert "全屏放大" in web_html
    assert "按板块分组" in web_html
    assert '"symbol": "AAPL"' in web_html
    assert "涨幅前列（Top 3）" not in web_html

    email_html = render_email_html(
        restored,
        templates_dir=ROOT_DIR / "templates",
        site_url="https://example.github.io/daily-market-summary",
    )
    assert "美股权重股热力图宽度" in email_html
    assert "查看可放大热力图" in email_html
