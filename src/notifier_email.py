from __future__ import annotations

import logging
import smtplib
import ssl
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

from src.config import SmtpConfig
from src.models import DailyReport
from src.processor import format_pct, format_price

logger = logging.getLogger(__name__)


def build_email_subject(report: DailyReport) -> str:
    """Create a concise, informative subject line with 1-2 headline moves."""
    snippets: list[str] = []
    for q in report.highlights[:2]:
        if q.status == "ok" and q.change_pct is not None:
            snippets.append(f"{q.name} {format_pct(q.change_pct)}")
    suffix = f" | {' / '.join(snippets)}" if snippets else ""
    return f"[{report.report_date}] {report.title}{suffix}"


def build_plain_text_fallback(report: DailyReport, site_url: str = "") -> str:
    lines = [
        f"{report.title} ({report.report_date})",
        f"生成时间：{report.generated_at} ({report.timezone})",
        "",
    ]
    for sec in report.sections:
        lines.append(f"== {sec.name} ({sec.status_note}) ==")
        for q in sec.quotes:
            if q.status == "ok":
                lines.append(
                    f"  - {q.name} ({q.symbol}): {format_price(q.price, q.unit)} ({format_pct(q.change_pct)})"
                )
            else:
                lines.append(f"  - {q.name} ({q.symbol}): 暂不可用")
        lines.append("")

    if site_url:
        lines.append(f"查看网页完整版：{site_url.rstrip('/')}/reports/{report.report_date}.html")
    return "\n".join(lines)


def send_email_report(
    smtp_cfg: SmtpConfig,
    report: DailyReport,
    html_body: str,
) -> None:
    """Send HTML market report via SMTP (supports SSL on 465 or STARTTLS on 587)."""
    if not smtp_cfg.is_configured:
        raise RuntimeError(
            "SMTP 未完整配置，请检查环境变量 SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS / MAIL_TO。"
        )

    subject = build_email_subject(report)
    msg = MIMEMultipart("alternative")
    msg["Subject"] = str(Header(subject, "utf-8"))
    msg["From"] = formataddr((str(Header(report.title, "utf-8")), smtp_cfg.user))
    msg["To"] = ", ".join(smtp_cfg.recipients)

    plain_text = build_plain_text_fallback(report, smtp_cfg.site_url)
    msg.attach(MIMEText(plain_text, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    context = ssl.create_default_context()
    if smtp_cfg.port == 465:
        with smtplib.SMTP_SSL(smtp_cfg.host, smtp_cfg.port, timeout=30, context=context) as server:
            server.login(smtp_cfg.user, smtp_cfg.password)
            server.sendmail(smtp_cfg.user, smtp_cfg.recipients, msg.as_string())
    else:
        with smtplib.SMTP(smtp_cfg.host, smtp_cfg.port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(smtp_cfg.user, smtp_cfg.password)
            server.sendmail(smtp_cfg.user, smtp_cfg.recipients, msg.as_string())

    logger.info("Email sent successfully to %d recipient(s).", len(smtp_cfg.recipients))
