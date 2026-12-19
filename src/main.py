from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.config import load_config, load_smtp_config
from src.fetchers.calendar_events import build_macro_calendar_events
from src.fetchers.cn_extra_fetcher import fetch_cn_extra_metrics
from src.fetchers.cot_fetcher import fetch_cot_positions
from src.fetchers.crypto_fetcher import fetch_crypto_quotes
from src.fetchers.fred_fetcher import fetch_fed_net_liquidity, fetch_fred_quotes
from src.fetchers.heatmap_fetcher import fetch_heatmaps
from src.fetchers.longbridge_fetcher import create_longbridge_context, fetch_longbridge_quotes
from src.fetchers.options_fetcher import fetch_option_structures
from src.fetchers.yf_fetcher import fetch_yf_quotes
from src.models import MarketSection
from src.notifier_email import send_email_report
from src.processor import build_daily_report
from src.renderer import build_static_site, render_email_html, save_report_json

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("daily_market_summary")


def _get_now(tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        logger.warning("ZoneInfo '%s' unavailable; falling back to UTC+8.", tz_name)
        tz = timezone(timedelta(hours=8))
    return datetime.now(tz)


def collect_market_sections(
    config: dict[str, Any],
    report_date: str,
    lb_ctx: Any | None = None,
    lb_preinitialized: bool = False,
) -> tuple[list[MarketSection], list[str]]:
    markets_cfg: dict[str, dict[str, Any]] = config.get("markets", {})
    report_cfg = config.get("report", {})
    tz_name = report_cfg.get("timezone", "Asia/Shanghai")
    enable_cn_extra = bool(report_cfg.get("enable_cn_extra", False))
    enable_fed_liquidity = bool(report_cfg.get("enable_fed_liquidity", True))
    lb_extended = bool(report_cfg.get("longbridge_include_extended_hours", True))

    sections: list[MarketSection] = []
    warnings: list[str] = []

    # Share one Longbridge QuoteContext across all markets that use Longbridge
    lb_initialized = lb_preinitialized
    if not lb_initialized and any(mcfg.get("source") == "longbridge" for mcfg in markets_cfg.values()):
        lb_ctx, lb_init_warn = create_longbridge_context()
        lb_initialized = True
        if lb_init_warn:
            warnings.append(lb_init_warn)

    for market_key, mcfg in markets_cfg.items():
        name = mcfg.get("name", market_key)
        icon = mcfg.get("icon", "")
        source = mcfg.get("source", "yfinance")
        items = mcfg.get("items", [])

        logger.info("Fetching market [%s] (%d symbols) via %s...", market_key, len(items), source)
        extra_metrics: list[dict[str, str]] = []

        if source == "crypto":
            quotes, extra_metrics, crypto_warnings = fetch_crypto_quotes(
                items=items,
                market_key=market_key,
                today_str=report_date,
            )
            warnings.extend(crypto_warnings)
        elif source == "fred":
            quotes, fred_warnings = fetch_fred_quotes(
                items=items,
                market_key=market_key,
            )
            warnings.extend(fred_warnings)
            if market_key == "rates" and enable_fed_liquidity:
                liq_metrics, liq_warn = fetch_fed_net_liquidity()
                extra_metrics.extend(liq_metrics)
                if liq_warn:
                    warnings.append(liq_warn)
        elif source == "longbridge":
            if lb_initialized and lb_ctx is None:
                quotes = fetch_yf_quotes(items=items, market_key=market_key)
            else:
                quotes, lb_warnings = fetch_longbridge_quotes(
                    items=items,
                    market_key=market_key,
                    ctx=lb_ctx,
                    tz_name=tz_name,
                    include_extended_hours=lb_extended,
                    fallback_to_yf=True,
                )
                warnings.extend(lb_warnings)
            if market_key in ("cn", "indices") and enable_cn_extra:
                cn_metrics, cn_warn = fetch_cn_extra_metrics(timeout_seconds=20)
                extra_metrics.extend(cn_metrics)
                if cn_warn:
                    warnings.append(cn_warn)
        else:
            quotes = fetch_yf_quotes(items=items, market_key=market_key)
            if market_key == "cn" and enable_cn_extra:
                cn_metrics, cn_warn = fetch_cn_extra_metrics(timeout_seconds=20)
                extra_metrics.extend(cn_metrics)
                if cn_warn:
                    warnings.append(cn_warn)

        sections.append(
            MarketSection(
                key=market_key,
                name=name,
                icon=icon,
                quotes=quotes,
                extra_metrics=extra_metrics,
            )
        )

    return sections, warnings


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Daily Global Market Summary Generator")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--data-dir", default="data", help="Directory for JSON archives")
    parser.add_argument("--templates-dir", default="templates", help="Directory for Jinja2 templates")
    parser.add_argument("--dist-dir", default="dist", help="Output directory for static site")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch data and build web + email preview locally without sending email",
    )
    parser.add_argument(
        "--skip-email",
        action="store_true",
        help="Skip SMTP email delivery even if credentials are configured",
    )
    parser.add_argument(
        "--force-email",
        action="store_true",
        help="Send email even on weekends regardless of config.yaml",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)
    report_cfg = config.get("report", {})
    tz_name = report_cfg.get("timezone", "Asia/Shanghai")
    archive_days = int(report_cfg.get("archive_days", 90))
    send_on_weekend = bool(report_cfg.get("send_email_on_weekend", False))

    now = _get_now(tz_name)
    report_date = now.strftime("%Y-%m-%d")
    generated_at = now.strftime("%Y-%m-%d %H:%M")

    lb_extended = bool(report_cfg.get("longbridge_include_extended_hours", True))
    heatmap_keys = config.get("heatmaps", [])
    needs_lb = bool(heatmap_keys) or any(
        mcfg.get("source") == "longbridge" for mcfg in config.get("markets", {}).values()
    )
    shared_lb_ctx: Any | None = None
    init_warnings: list[str] = []
    if needs_lb:
        shared_lb_ctx, lb_init_warn = create_longbridge_context()
        if lb_init_warn:
            init_warnings.append(lb_init_warn)

    sections, warnings = collect_market_sections(
        config,
        report_date,
        lb_ctx=shared_lb_ctx,
        lb_preinitialized=needs_lb,
    )
    warnings = init_warnings + warnings

    heatmaps = []
    if heatmap_keys:
        logger.info("Fetching market heatmaps (%s)...", ", ".join(heatmap_keys))
        heatmaps, hm_warnings = fetch_heatmaps(
            preset_keys=heatmap_keys,
            lb_ctx=shared_lb_ctx,
            include_extended_hours=lb_extended,
        )
        warnings.extend(hm_warnings)

    calendar_events = (
        build_macro_calendar_events(report_date)
        if bool(report_cfg.get("enable_calendar_events", True))
        else []
    )

    options_cfg = config.get("options_watch", [])
    option_structures = []
    if options_cfg:
        logger.info("Fetching US option structures (%d symbols)...", len(options_cfg))
        option_structures, opt_warnings = fetch_option_structures(options_cfg, report_date)
        warnings.extend(opt_warnings)

    cot_cfg = config.get("cot_watch", [])
    cot_positions = []
    if cot_cfg:
        logger.info("Fetching CFTC COT positioning (%d contracts)...", len(cot_cfg))
        cot_positions, cot_warnings = fetch_cot_positions(cot_cfg)
        warnings.extend(cot_warnings)

    report = build_daily_report(
        report_date=report_date,
        generated_at=generated_at,
        config=config,
        sections=sections,
        warnings=warnings,
        calendar_events=calendar_events,
        option_structures=option_structures,
        cot_positions=cot_positions,
        heatmaps=heatmaps,
    )

    if heatmaps and report_cfg.get("enable_us_dashboard", False):
        from src.us_dashboard import build_dashboard

        try:
            report.us_dashboard = build_dashboard(heatmaps, now)
        except Exception:
            logger.exception("US dashboard unavailable")
        if not report.us_dashboard:
            report.warnings.append("美股日线暂不可用，已跳过收盘分析。")

    data_dir = Path(args.data_dir)
    templates_dir = Path(args.templates_dir)
    dist_dir = Path(args.dist_dir)

    json_path = save_report_json(report, data_dir)
    logger.info("Saved archive JSON: %s", json_path)

    outputs = build_static_site(
        latest_report=report,
        data_dir=data_dir,
        templates_dir=templates_dir,
        dist_dir=dist_dir,
        archive_days=archive_days,
    )
    logger.info("Built static site: %s", outputs["index"])

    smtp_cfg = load_smtp_config()
    email_html = render_email_html(report, templates_dir=templates_dir, site_url=smtp_cfg.site_url)
    preview_path = dist_dir / "email_preview.html"
    preview_path.write_text(email_html, encoding="utf-8")
    logger.info("Saved email HTML preview: %s", preview_path)

    is_weekend = now.weekday() >= 5
    should_send = not args.dry_run and not args.skip_email
    if is_weekend and not send_on_weekend and not args.force_email:
        logger.info("Today (%s) is a weekend and send_email_on_weekend=false; skipping email.", report_date)
        should_send = False

    if should_send:
        if not smtp_cfg.is_configured:
            logger.warning("SMTP secrets not configured; skipping email delivery.")
        else:
            send_email_report(smtp_cfg, report, email_html)
    else:
        logger.info("Email delivery skipped (dry-run or skip-email active).")

    return 0


if __name__ == "__main__":
    sys.exit(main())
