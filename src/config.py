from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass
class SmtpConfig:
    host: str
    port: int
    user: str
    password: str
    recipients: list[str]
    site_url: str = ""

    @property
    def is_configured(self) -> bool:
        return bool(self.host and self.port and self.user and self.password and self.recipients)


@dataclass
class LongbridgeConfig:
    app_key: str
    app_secret: str
    access_token: str
    enable_overnight: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(self.app_key and self.app_secret and self.access_token)


def load_longbridge_config() -> LongbridgeConfig:
    """Load Longbridge OpenAPI credentials from environment variables.

    Supports both the current LONGBRIDGE_* prefix and the legacy LONGPORT_* prefix.
    """
    app_key = (os.getenv("LONGBRIDGE_APP_KEY") or os.getenv("LONGPORT_APP_KEY") or "").strip()
    app_secret = (
        os.getenv("LONGBRIDGE_APP_SECRET") or os.getenv("LONGPORT_APP_SECRET") or ""
    ).strip()
    access_token = (
        os.getenv("LONGBRIDGE_ACCESS_TOKEN") or os.getenv("LONGPORT_ACCESS_TOKEN") or ""
    ).strip()
    overnight_raw = (
        os.getenv("LONGBRIDGE_ENABLE_OVERNIGHT")
        or os.getenv("LONGPORT_ENABLE_OVERNIGHT")
        or "true"
    ).strip().lower()
    enable_overnight = overnight_raw not in ("0", "false", "no", "off")
    return LongbridgeConfig(
        app_key=app_key,
        app_secret=app_secret,
        access_token=access_token,
        enable_overnight=enable_overnight,
    )


def load_config(config_path: Path | str = "config.yaml") -> dict[str, Any]:
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path.resolve()}")
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if "markets" not in data:
        raise ValueError("config.yaml must contain a 'markets' mapping.")
    return data


def load_smtp_config() -> SmtpConfig:
    host = os.getenv("SMTP_HOST", "").strip()
    port_raw = os.getenv("SMTP_PORT", "465").strip()
    try:
        port = int(port_raw) if port_raw else 465
    except ValueError:
        port = 465
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASS", "").strip()
    mail_to_raw = os.getenv("MAIL_TO", "").strip()
    recipients = [addr.strip() for addr in mail_to_raw.split(",") if addr.strip()]
    site_url = os.getenv("SITE_URL", "").strip().rstrip("/")
    return SmtpConfig(
        host=host,
        port=port,
        user=user,
        password=password,
        recipients=recipients,
        site_url=site_url,
    )
