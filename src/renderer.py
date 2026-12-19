from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.models import DailyReport
from src.processor import (
    build_sparkline_svg,
    change_direction,
    format_change,
    format_compact,
    format_int,
    format_pct,
    format_price,
    format_signed_int,
    get_palette,
)


def _create_jinja_env(templates_dir: Path) -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.filters["fmt_price"] = format_price
    env.filters["fmt_change"] = format_change
    env.filters["fmt_pct"] = format_pct
    env.filters["fmt_compact"] = format_compact
    env.filters["fmt_int"] = format_int
    env.filters["fmt_signed_int"] = format_signed_int
    env.filters["direction"] = change_direction
    env.globals["sparkline"] = build_sparkline_svg
    return env


def save_report_json(report: DailyReport, data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    report_path = data_dir / f"{report.report_date}.json"
    with report_path.open("w", encoding="utf-8") as f:
        json.dump(report.to_dict(), f, ensure_ascii=False, indent=2)
    return report_path


def load_archived_reports(data_dir: Path, limit: int = 90) -> list[DailyReport]:
    if not data_dir.exists():
        return []
    files = sorted(
        [p for p in data_dir.glob("????-??-??.json") if p.is_file()],
        key=lambda p: p.stem,
        reverse=True,
    )
    if limit > 0:
        files = files[:limit]

    reports: list[DailyReport] = []
    for path in files:
        try:
            with path.open("r", encoding="utf-8") as f:
                raw = json.load(f)
            rep = DailyReport.from_dict(raw)
            # Rehydrate sparkline SVGs if missing in older archives
            for sec in rep.sections:
                for q in sec.quotes:
                    if q.history_7d and not q.sparkline_svg:
                        q.sparkline_svg = build_sparkline_svg(
                            q.history_7d, q.change_pct, rep.color_scheme
                        )
            reports.append(rep)
        except Exception:  # noqa: BLE001
            continue
    return reports


def write_archive_index(reports: list[DailyReport], data_dir: Path) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    index_items: list[dict[str, Any]] = []
    for rep in reports:
        summary_pairs = [
            {
                "symbol": q.symbol,
                "name": q.name,
                "price": format_price(q.price, q.unit),
                "change_pct": format_pct(q.change_pct),
                "direction": change_direction(q.change_pct),
            }
            for q in rep.highlights[:4]
        ]
        index_items.append(
            {
                "date": rep.report_date,
                "generated_at": rep.generated_at,
                "highlights": summary_pairs,
            }
        )

    index_path = data_dir / "index.json"
    with index_path.open("w", encoding="utf-8") as f:
        json.dump(index_items, f, ensure_ascii=False, indent=2)
    return index_path


def render_email_html(
    report: DailyReport,
    templates_dir: Path,
    site_url: str = "",
) -> str:
    env = _create_jinja_env(templates_dir)
    template = env.get_template("email_report.html")
    palette = get_palette(report.color_scheme)
    return template.render(
        report=report,
        palette=palette,
        site_url=site_url.rstrip("/"),
    )


def _serialize_heatmaps(report: DailyReport) -> str:
    raw = json.dumps([h.to_dict() for h in report.heatmaps], ensure_ascii=False)
    return raw.replace("</", "<\\/")


def build_static_site(
    latest_report: DailyReport,
    data_dir: Path,
    templates_dir: Path,
    dist_dir: Path,
    archive_days: int = 90,
) -> dict[str, Path]:
    """Render latest page, per-day archive pages, and archive index into dist/."""
    env = _create_jinja_env(templates_dir)
    report_tpl = env.get_template("web_report.html")
    archive_tpl = env.get_template("web_archive.html")

    reports = load_archived_reports(data_dir, limit=archive_days)
    if not any(r.report_date == latest_report.report_date for r in reports):
        reports.insert(0, latest_report)
    reports.sort(key=lambda r: r.report_date, reverse=True)

    write_archive_index(reports, data_dir)

    dist_dir.mkdir(parents=True, exist_ok=True)
    reports_out_dir = dist_dir / "reports"
    reports_out_dir.mkdir(parents=True, exist_ok=True)

    # Create .nojekyll so GitHub Pages serves files directly without Jekyll processing
    (dist_dir / ".nojekyll").write_text("", encoding="utf-8")

    all_dates = [r.report_date for r in reports]

    # Render latest index.html
    latest_palette = get_palette(latest_report.color_scheme)
    index_html = report_tpl.render(
        report=latest_report,
        palette=latest_palette,
        all_dates=all_dates,
        is_latest=True,
        base_path="",
        heatmaps_json=_serialize_heatmaps(latest_report),
    )
    index_path = dist_dir / "index.html"
    index_path.write_text(index_html, encoding="utf-8")

    # Render each historical date page
    for rep in reports:
        rep_palette = get_palette(rep.color_scheme)
        page_html = report_tpl.render(
            report=rep,
            palette=rep_palette,
            all_dates=all_dates,
            is_latest=(rep.report_date == latest_report.report_date),
            base_path="../",
            heatmaps_json=_serialize_heatmaps(rep),
        )
        (reports_out_dir / f"{rep.report_date}.html").write_text(page_html, encoding="utf-8")

    # Render archive directory page
    archive_html = archive_tpl.render(
        title=latest_report.title,
        reports=reports,
        palette=latest_palette,
        latest_date=latest_report.report_date,
    )
    archive_path = dist_dir / "archive.html"
    archive_path.write_text(archive_html, encoding="utf-8")

    return {
        "index": index_path,
        "archive": archive_path,
        "latest_dated": reports_out_dir / f"{latest_report.report_date}.html",
    }
