from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class AssetQuote:
    """Normalized market quote for a single asset."""

    symbol: str
    name: str
    market_key: str
    price: float | None = None
    prev_close: float | None = None
    change: float | None = None
    change_pct: float | None = None
    unit: str = ""
    volume: float | None = None
    market_cap: float | None = None
    as_of_date: str = ""
    history_7d: list[float] = field(default_factory=list)
    is_indicator: bool = False
    status: str = "ok"  # ok | error
    error: str = ""
    sparkline_svg: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AssetQuote:
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class MarketSection:
    """A grouped market section (e.g., A-Shares, HK, US, Commodities, Crypto)."""

    key: str
    name: str
    icon: str
    quotes: list[AssetQuote] = field(default_factory=list)
    latest_trade_date: str = ""
    is_closed_today: bool = False
    status_note: str = ""
    extra_metrics: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "icon": self.icon,
            "quotes": [q.to_dict() for q in self.quotes],
            "latest_trade_date": self.latest_trade_date,
            "is_closed_today": self.is_closed_today,
            "status_note": self.status_note,
            "extra_metrics": self.extra_metrics,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MarketSection:
        return cls(
            key=data["key"],
            name=data["name"],
            icon=data["icon"],
            quotes=[AssetQuote.from_dict(q) for q in data.get("quotes", [])],
            latest_trade_date=data.get("latest_trade_date", ""),
            is_closed_today=data.get("is_closed_today", False),
            status_note=data.get("status_note", ""),
            extra_metrics=data.get("extra_metrics", []),
        )


@dataclass
class CalendarEvent:
    """Upcoming macro or derivatives settlement countdown event."""

    title: str
    event_date: str  # YYYY-MM-DD
    days_until: int
    category: str = "opex"  # opex | fomc | cn_opex | hk_opex
    is_urgent: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CalendarEvent:
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid_fields})


@dataclass
class OptionStructure:
    """US index ETF option chain positioning summary (OI, P/C ratio, Max Pain, Walls)."""

    symbol: str
    name: str
    expiry: str = ""
    underlying_price: float | None = None
    call_oi: int = 0
    put_oi: int = 0
    put_call_oi_ratio: float | None = None
    call_volume: int = 0
    put_volume: int = 0
    put_call_vol_ratio: float | None = None
    max_pain: float | None = None
    max_pain_diff_pct: float | None = None
    call_wall: float | None = None
    put_wall: float | None = None
    status: str = "ok"
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OptionStructure:
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid_fields})


@dataclass
class CotPosition:
    """CFTC COT weekly speculative (non-commercial) futures positioning."""

    code: str
    name: str
    report_date: str = ""
    long_positions: int = 0
    short_positions: int = 0
    net_positions: int = 0
    net_change: int | None = None
    open_interest: int = 0
    long_pct: float | None = None
    bias: str = ""
    status: str = "ok"
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CotPosition:
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid_fields})


@dataclass
class HeatmapTile:
    """Single constituent tile in an index heatmap (SPY / QQQ)."""

    symbol: str
    name: str
    sector: str
    weight: float
    price: float | None = None
    change_pct: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HeatmapTile:
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid_fields})


@dataclass
class HeatmapDataset:
    """Index constituent treemap dataset (e.g., SPY, QQQ)."""

    key: str
    title: str
    up_count: int = 0
    down_count: int = 0
    flat_count: int = 0
    tiles: list[HeatmapTile] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "up_count": self.up_count,
            "down_count": self.down_count,
            "flat_count": self.flat_count,
            "tiles": [t.to_dict() for t in self.tiles],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HeatmapDataset:
        return cls(
            key=data["key"],
            title=data.get("title", data["key"]),
            up_count=int(data.get("up_count", 0)),
            down_count=int(data.get("down_count", 0)),
            flat_count=int(data.get("flat_count", 0)),
            tiles=[HeatmapTile.from_dict(t) for t in data.get("tiles", [])],
        )


@dataclass
class DailyReport:
    """Complete daily market report ready for JSON persistence and rendering."""

    report_date: str  # YYYY-MM-DD in configured timezone
    generated_at: str  # ISO or formatted string in configured timezone
    title: str
    timezone: str
    color_scheme: str
    highlights: list[AssetQuote] = field(default_factory=list)
    sections: list[MarketSection] = field(default_factory=list)
    top_gainers: list[AssetQuote] = field(default_factory=list)
    top_losers: list[AssetQuote] = field(default_factory=list)
    sentiment_notes: list[dict[str, str]] = field(default_factory=list)
    calendar_events: list[CalendarEvent] = field(default_factory=list)
    option_structures: list[OptionStructure] = field(default_factory=list)
    cot_positions: list[CotPosition] = field(default_factory=list)
    us_dashboard: dict[str, Any] = field(default_factory=dict)
    heatmaps: list[HeatmapDataset] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_date": self.report_date,
            "generated_at": self.generated_at,
            "title": self.title,
            "timezone": self.timezone,
            "color_scheme": self.color_scheme,
            "highlights": [q.to_dict() for q in self.highlights],
            "sections": [s.to_dict() for s in self.sections],
            "top_gainers": [q.to_dict() for q in self.top_gainers],
            "top_losers": [q.to_dict() for q in self.top_losers],
            "sentiment_notes": self.sentiment_notes,
            "calendar_events": [e.to_dict() for e in self.calendar_events],
            "option_structures": [o.to_dict() for o in self.option_structures],
            "cot_positions": [c.to_dict() for c in self.cot_positions],
            "us_dashboard": self.us_dashboard,
            "heatmaps": [h.to_dict() for h in self.heatmaps],
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DailyReport:
        return cls(
            report_date=data["report_date"],
            generated_at=data.get("generated_at", ""),
            title=data.get("title", "每日全球市场行情汇总"),
            timezone=data.get("timezone", "Asia/Shanghai"),
            color_scheme=data.get("color_scheme", "cn"),
            highlights=[AssetQuote.from_dict(q) for q in data.get("highlights", [])],
            sections=[MarketSection.from_dict(s) for s in data.get("sections", [])],
            top_gainers=[AssetQuote.from_dict(q) for q in data.get("top_gainers", [])],
            top_losers=[AssetQuote.from_dict(q) for q in data.get("top_losers", [])],
            sentiment_notes=data.get("sentiment_notes", []),
            calendar_events=[CalendarEvent.from_dict(e) for e in data.get("calendar_events", [])],
            option_structures=[OptionStructure.from_dict(o) for o in data.get("option_structures", [])],
            cot_positions=[CotPosition.from_dict(c) for c in data.get("cot_positions", [])],
            us_dashboard=data.get("us_dashboard", {}),
            heatmaps=[HeatmapDataset.from_dict(h) for h in data.get("heatmaps", [])],
            warnings=data.get("warnings", []),
        )
