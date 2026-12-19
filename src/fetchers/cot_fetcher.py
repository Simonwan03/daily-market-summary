from __future__ import annotations

import logging
from typing import Any

import requests

from src.fetchers.utils import retry_call, safe_float
from src.models import CotPosition

logger = logging.getLogger(__name__)

# CFTC Legacy Futures-Only Commitments of Traders (public Socrata JSON API, no key required)
CFTC_LEGACY_COT_URL = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"


def _safe_int(val: Any) -> int:
    num = safe_float(val)
    return int(round(num)) if num is not None else 0


def parse_cot_rows(
    rows: list[dict[str, Any]],
    items: list[dict[str, Any]],
) -> list[CotPosition]:
    """Parse raw CFTC JSON rows into CotPosition summaries (latest week + WoW net change)."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        code = str(row.get("cftc_contract_market_code", "")).strip().upper()
        if not code:
            continue
        grouped.setdefault(code, []).append(row)

    # Ensure descending date order per contract
    for code, code_rows in grouped.items():
        code_rows.sort(
            key=lambda r: str(r.get("report_date_as_yyyy_mm_dd", ""))[:10],
            reverse=True,
        )

    positions: list[CotPosition] = []
    for item in items:
        code = str(item["code"]).strip().upper()
        name = item.get("name", code)
        code_rows = grouped.get(code, [])
        if not code_rows:
            positions.append(
                CotPosition(
                    code=code,
                    name=name,
                    status="error",
                    error="CFTC 未返回该合约持仓数据",
                )
            )
            continue

        latest = code_rows[0]
        report_date = str(latest.get("report_date_as_yyyy_mm_dd", ""))[:10]
        long_pos = _safe_int(latest.get("noncomm_positions_long_all"))
        short_pos = _safe_int(latest.get("noncomm_positions_short_all"))
        net_pos = long_pos - short_pos
        oi = _safe_int(latest.get("open_interest_all"))

        net_change: int | None = None
        if len(code_rows) >= 2:
            prev = code_rows[1]
            prev_long = _safe_int(prev.get("noncomm_positions_long_all"))
            prev_short = _safe_int(prev.get("noncomm_positions_short_all"))
            net_change = net_pos - (prev_long - prev_short)

        total_spec = long_pos + short_pos
        long_pct = (long_pos / total_spec) * 100.0 if total_spec > 0 else None

        if long_pct is None:
            bias = "中性"
        elif long_pct >= 58.0:
            bias = "投机偏多"
        elif long_pct <= 42.0:
            bias = "投机偏空"
        else:
            bias = "多空均衡"

        positions.append(
            CotPosition(
                code=code,
                name=name,
                report_date=report_date,
                long_positions=long_pos,
                short_positions=short_pos,
                net_positions=net_pos,
                net_change=net_change,
                open_interest=oi,
                long_pct=long_pct,
                bias=bias,
                status="ok",
            )
        )

    return positions


def fetch_cot_positions(items: list[dict[str, Any]]) -> tuple[list[CotPosition], list[str]]:
    """Fetch weekly CFTC COT speculative long/short positions (free, no API key)."""
    if not items:
        return [], []

    codes = [str(item["code"]).strip().upper() for item in items]
    quoted_codes = ",".join(f"'{c}'" for c in codes)
    params = {
        "$where": f"cftc_contract_market_code in ({quoted_codes})",
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": str(max(20, len(codes) * 4)),
    }

    try:
        def _call() -> list[dict[str, Any]]:
            resp = requests.get(
                CFTC_LEGACY_COT_URL,
                params=params,
                headers={"Accept": "application/json", "User-Agent": "daily-market-summary/1.0"},
                timeout=20,
            )
            resp.raise_for_status()
            payload = resp.json()
            return payload if isinstance(payload, list) else []

        rows = retry_call(_call, retries=2, delay=1.5, label="CFTC COT API")
        return parse_cot_rows(rows, items), []
    except Exception as exc:  # noqa: BLE001
        msg = f"CFTC COT 机构持仓报告暂不可用，已自动跳过：{exc}"
        logger.warning(msg)
        return [], [msg]
