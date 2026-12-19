from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from src.config import load_longbridge_config
from src.fetchers.longbridge_fetcher import (
    fetch_longbridge_quotes,
    resolve_longbridge_symbol,
)
from src.models import AssetQuote


class _FakeQuoteContext:
    def __init__(self, quotes_by_sym: dict[str, SimpleNamespace], bars_by_sym: dict[str, list[SimpleNamespace]]):
        self._quotes = quotes_by_sym
        self._bars = bars_by_sym
        self.quote_calls: list[list[str]] = []

    def quote(self, symbols: list[str]) -> list[SimpleNamespace]:
        self.quote_calls.append(list(symbols))
        return [self._quotes[s] for s in symbols if s in self._quotes]

    def candlesticks(self, symbol: str, period: object, count: int, adjust_type: object) -> list[SimpleNamespace]:
        return list(self._bars.get(symbol, []))[-count:]


def test_resolve_longbridge_symbol() -> None:
    assert resolve_longbridge_symbol({"symbol": "000001.SS"}) == "000001.SH"
    assert resolve_longbridge_symbol({"symbol": "399006.SZ"}) == "399006.SZ"
    assert resolve_longbridge_symbol({"symbol": "0700.HK"}) == "700.HK"
    assert resolve_longbridge_symbol({"symbol": "00700.HK"}) == "700.HK"
    assert resolve_longbridge_symbol({"symbol": "3033.HK"}) == "3033.HK"
    assert resolve_longbridge_symbol({"symbol": "^HSI"}) == "HSI.HK"
    assert resolve_longbridge_symbol({"symbol": "^HSCE"}) == "HSCEI.HK"
    assert resolve_longbridge_symbol({"symbol": "^GSPC"}) == ".SPX.US"
    assert resolve_longbridge_symbol({"symbol": "^VIX"}) == ".VIX.US"
    assert resolve_longbridge_symbol({"symbol": "NVDA"}) == "NVDA.US"
    assert resolve_longbridge_symbol({"symbol": "BRK-B"}) == "BRK.B.US"
    # Explicit lb_symbol takes precedence
    assert resolve_longbridge_symbol({"symbol": "0700.HK", "lb_symbol": "CUSTOM.HK"}) == "CUSTOM.HK"


def test_load_longbridge_config_env(monkeypatch) -> None:
    monkeypatch.delenv("LONGBRIDGE_APP_KEY", raising=False)
    monkeypatch.delenv("LONGPORT_APP_KEY", raising=False)
    monkeypatch.setenv("LONGBRIDGE_APP_KEY", "ak")
    monkeypatch.setenv("LONGBRIDGE_APP_SECRET", "as")
    monkeypatch.setenv("LONGBRIDGE_ACCESS_TOKEN", "at")
    monkeypatch.setenv("LONGBRIDGE_ENABLE_OVERNIGHT", "false")

    cfg = load_longbridge_config()
    assert cfg.is_configured is True
    assert cfg.app_key == "ak"
    assert cfg.app_secret == "as"
    assert cfg.access_token == "at"
    assert cfg.enable_overnight is False


def test_fetch_longbridge_quotes_realtime_and_extended_hours() -> None:
    reg_ts = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
    post_ts = datetime(2026, 12, 18, 22, 30, tzinfo=timezone.utc)

    fake_ctx = _FakeQuoteContext(
        quotes_by_sym={
            "NVDA.US": SimpleNamespace(
                symbol="NVDA.US",
                last_done=Decimal("140.00"),
                prev_close=Decimal("135.00"),
                volume=50000000,
                timestamp=reg_ts,
                post_market_quote=SimpleNamespace(
                    last_done=Decimal("142.80"),
                    prev_close=Decimal("140.00"),
                    volume=2500000,
                    timestamp=post_ts,
                ),
            ),
            "700.HK": SimpleNamespace(
                symbol="700.HK",
                last_done=Decimal("350.00"),
                prev_close=Decimal("340.00"),
                volume=18000000,
                timestamp=int(datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc).timestamp()),
            ),
        },
        bars_by_sym={
            "NVDA.US": [
                SimpleNamespace(close=Decimal("132.0"), timestamp=datetime(2026, 12, 16, 21, 0, tzinfo=timezone.utc), volume=100),
                SimpleNamespace(close=Decimal("135.0"), timestamp=datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc), volume=100),
                SimpleNamespace(close=Decimal("140.0"), timestamp=reg_ts, volume=100),
            ],
            "700.HK": [
                SimpleNamespace(close=Decimal("336.0"), timestamp=datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc), volume=100),
                SimpleNamespace(close=Decimal("340.0"), timestamp=datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc), volume=100),
            ],
        },
    )

    items = [
        {"symbol": "NVDA", "lb_symbol": "NVDA.US", "name": "英伟达", "unit": "$"},
        {"symbol": "0700.HK", "lb_symbol": "700.HK", "name": "腾讯控股", "unit": "HK$"},
    ]

    quotes, warnings = fetch_longbridge_quotes(
        items=items,
        market_key="us",
        ctx=fake_ctx,
        include_extended_hours=True,
        candle_delay_seconds=0.0,
        period_enum="Day",
        adjust_enum="NoAdjust",
    )

    assert warnings == []
    assert len(quotes) == 2

    nvda = quotes[0]
    assert nvda.symbol == "NVDA"
    assert nvda.status == "ok"
    assert nvda.price == 142.8
    assert nvda.prev_close == 140.0
    assert round(nvda.change_pct or 0.0, 2) == 2.0
    assert nvda.history_7d[-1] == 142.8

    tencent = quotes[1]
    assert tencent.symbol == "0700.HK"
    assert tencent.price == 350.0
    assert tencent.prev_close == 340.0
    assert tencent.as_of_date == "2026-12-18"
    assert tencent.history_7d[-1] == 350.0


def test_fetch_longbridge_partial_fallback_to_yf() -> None:
    fake_ctx = _FakeQuoteContext(
        quotes_by_sym={
            "AAPL.US": SimpleNamespace(
                symbol="AAPL.US",
                last_done=Decimal("250.00"),
                prev_close=Decimal("245.00"),
                volume=1000000,
                timestamp=datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc),
            ),
        },
        bars_by_sym={
            "AAPL.US": [
                SimpleNamespace(close=Decimal("245.0"), timestamp=datetime(2026, 12, 17, 21, 0, tzinfo=timezone.utc), volume=100),
                SimpleNamespace(close=Decimal("250.0"), timestamp=datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc), volume=100),
            ],
        },
    )

    items = [
        {"symbol": "^VIX", "lb_symbol": ".VIX.US", "name": "VIX 恐慌指数", "unit": "", "is_indicator": True},
        {"symbol": "AAPL", "lb_symbol": "AAPL.US", "name": "苹果", "unit": "$"},
    ]

    mock_yf_quote = AssetQuote(
        symbol="^VIX",
        name="VIX 恐慌指数",
        market_key="us",
        price=16.5,
        prev_close=17.0,
        change=-0.5,
        change_pct=-2.94,
        as_of_date="2026-12-18",
        is_indicator=True,
        status="ok",
    )

    with patch("src.fetchers.longbridge_fetcher.fetch_yf_quotes", return_value=[mock_yf_quote]) as mock_yf:
        quotes, warnings = fetch_longbridge_quotes(
            items=items,
            market_key="us",
            ctx=fake_ctx,
            candle_delay_seconds=0.0,
            period_enum="Day",
            adjust_enum="NoAdjust",
        )

    assert len(quotes) == 2
    assert [q.symbol for q in quotes] == ["^VIX", "AAPL"]
    assert quotes[0].price == 16.5
    assert quotes[1].price == 250.0
    assert len(warnings) == 1
    assert "VIX" in warnings[0]
    mock_yf.assert_called_once()


def test_collect_market_sections_falls_back_once_when_unconfigured(monkeypatch) -> None:
    from src.config import load_config
    from src.main import collect_market_sections

    for var in (
        "LONGBRIDGE_APP_KEY",
        "LONGBRIDGE_APP_SECRET",
        "LONGBRIDGE_ACCESS_TOKEN",
        "LONGPORT_APP_KEY",
        "LONGPORT_APP_SECRET",
        "LONGPORT_ACCESS_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)

    config = load_config("config.yaml")
    config["report"]["enable_cn_extra"] = False
    config["report"]["enable_fed_liquidity"] = False

    def _fake_yf(items: list[dict], market_key: str) -> list[AssetQuote]:
        return [
            AssetQuote(
                symbol=it["symbol"],
                name=it.get("name", it["symbol"]),
                market_key=market_key,
                price=100.0,
                prev_close=99.0,
                change=1.0,
                change_pct=1.01,
                as_of_date="2026-12-18",
            )
            for it in items
        ]

    with (
        patch("src.main.fetch_yf_quotes", side_effect=_fake_yf) as mock_yf,
        patch("src.main.fetch_fred_quotes", return_value=([], [])) as mock_fred,
        patch("src.main.fetch_crypto_quotes", return_value=([], [], [])),
    ):
        sections, warnings = collect_market_sections(config, report_date="2026-12-19")

    assert [s.key for s in sections] == ["rates", "fx", "commodities", "indices", "crypto"]
    # fx, commodities, and indices (fallback) used yfinance; rates used FRED
    assert mock_yf.call_count == 3
    mock_fred.assert_called_once()
    # Missing Longbridge credentials should only emit a single shared warning
    lb_warnings = [w for w in warnings if "长桥 OpenAPI" in w]
    assert len(lb_warnings) == 1
