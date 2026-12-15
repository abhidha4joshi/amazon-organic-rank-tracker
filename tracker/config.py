"""Configuration loading and validation for the Amazon organic rank tracker."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


PIN_REGEX = re.compile(r"^\d{6}$")
ASIN_REGEX = re.compile(r"^[A-Z0-9]{10}$")


@dataclass(frozen=True)
class PinTarget:
    """Represents a single 6-digit Indian PIN code target."""

    pin: str
    city: str = ""

    @property
    def label(self) -> str:
        return f"{self.city} ({self.pin})" if self.city else self.pin


@dataclass(frozen=True)
class TrackerConfig:
    """Validated runtime configuration for a rank-tracking run."""

    base_dir: Path
    config_file: Path
    results_file: Path
    credentials_file: Path
    drive_oauth_file: Path
    drive_token_file: Path
    screenshot_dir: Path
    product_url: str
    expected_asin: str | None
    brand: str
    keywords: list[str]
    pin_codes: list[PinTarget]
    pages_to_scan: int
    search_delay_seconds: float
    tracking_mode: str
    headless: bool
    spreadsheet_id: str | None
    worksheet_name: str
    drive_folder_id: str | None
    enable_sheets_sync: bool
    enable_drive_upload: bool


def _parse_pin_targets(raw_pins: object) -> list[PinTarget]:
    if not isinstance(raw_pins, list) or not raw_pins:
        raise ValueError("'pin_codes' must be a non-empty list of 6-digit Indian PIN codes.")

    targets: list[PinTarget] = []
    seen_pins: set[str] = set()

    for entry in raw_pins:
        if isinstance(entry, dict):
            pin = str(entry.get("pin", "")).strip()
            city = str(entry.get("city", "")).strip()
        elif isinstance(entry, (str, int)):
            pin = str(entry).strip()
            city = ""
        else:
            raise ValueError(
                "Each entry in 'pin_codes' must be a 6-digit string/number or "
                '{"city": "...", "pin": "123456"}.'
            )

        if not PIN_REGEX.fullmatch(pin):
            label = f" for '{city}'" if city else ""
            raise ValueError(f"Invalid Indian PIN code '{pin}'{label}: expected exactly 6 digits.")

        if pin in seen_pins:
            continue
        seen_pins.add(pin)
        targets.append(PinTarget(pin=pin, city=city))

    return targets


def _parse_keywords(raw_keywords: object) -> list[str]:
    if not isinstance(raw_keywords, list) or not raw_keywords:
        raise ValueError("'keywords' must be a non-empty list of search keywords.")

    keywords: list[str] = []
    for item in raw_keywords:
        keyword = str(item).strip()
        if not keyword:
            raise ValueError("'keywords' cannot contain blank entries.")
        if keyword not in keywords:
            keywords.append(keyword)
    return keywords


def _validate_product_url(raw_url: object) -> str:
    url = str(raw_url or "").strip()
    if not url:
        raise ValueError("'product_url' is required.")

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid 'product_url': {url!r}. Expected a full http(s) URL.")

    host = parsed.netloc.lower()
    allowed_hosts = ("amazon.in", "amzn.in", "amzn.to", "a.co")
    if not any(host == h or host.endswith(f".{h}") for h in allowed_hosts):
        raise ValueError(
            f"Unsupported product URL host '{parsed.netloc}'. "
            "Expected an amazon.in or amzn.in link."
        )
    return url


def load_config(
    config_path: Path | None = None,
    *,
    base_dir: Path | None = None,
    mode_override: str | None = None,
    pages_override: int | None = None,
    headless_override: bool | None = None,
    disable_sheets: bool = False,
    disable_drive: bool = False,
) -> TrackerConfig:
    """Load and validate configuration from inputs.json and optional overrides."""
    resolved_base = (base_dir or Path(__file__).resolve().parent.parent).resolve()
    resolved_config = (config_path or (resolved_base / "inputs.json")).resolve()

    if not resolved_config.exists():
        raise FileNotFoundError(
            f"Configuration file not found: {resolved_config}. "
            "Copy inputs.example.json to inputs.json and fill in your inputs."
        )

    with resolved_config.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)

    if not isinstance(raw, dict):
        raise ValueError("Configuration file must contain a JSON object.")

    product_url = _validate_product_url(raw.get("product_url") or raw.get("product_link"))

    raw_asin = raw.get("asin")
    expected_asin: str | None = None
    if raw_asin is not None and str(raw_asin).strip():
        expected_asin = str(raw_asin).strip().upper()
        if not ASIN_REGEX.fullmatch(expected_asin):
            raise ValueError(f"Invalid optional 'asin' in config: {expected_asin!r}.")

    brand = str(raw.get("brand", "")).strip()
    if not brand:
        raise ValueError("'brand' is required and cannot be blank.")

    keywords = _parse_keywords(raw.get("keywords"))
    pin_codes = _parse_pin_targets(raw.get("pin_codes"))

    pages_to_scan = int(pages_override if pages_override is not None else raw.get("pages_to_scan", 3))
    if pages_to_scan < 1:
        raise ValueError("'pages_to_scan' must be at least 1.")

    delay_raw = raw.get("search_delay_seconds", raw.get("search_delay", 2.5))
    search_delay_seconds = float(delay_raw)
    if search_delay_seconds < 0:
        raise ValueError("'search_delay_seconds' cannot be negative.")

    tracking_mode = str(mode_override or raw.get("tracking_mode", "fresh")).strip().lower()
    if tracking_mode not in ("fresh", "resume"):
        raise ValueError("'tracking_mode' must be 'fresh' or 'resume'.")

    headless = bool(headless_override if headless_override is not None else raw.get("headless", False))

    spreadsheet_id = (
        os.getenv("SPREADSHEET_ID")
        or str(raw.get("spreadsheet_id") or "").strip()
        or None
    )
    if spreadsheet_id == "YOUR_GOOGLE_SHEET_ID":
        spreadsheet_id = None

    worksheet_name = str(raw.get("worksheet_name") or "Results").strip() or "Results"

    drive_folder_id = (
        os.getenv("DRIVE_FOLDER_ID")
        or str(raw.get("drive_folder_id") or "").strip()
        or None
    )
    if drive_folder_id == "YOUR_GOOGLE_DRIVE_FOLDER_ID":
        drive_folder_id = None

    enable_sheets_sync = False if disable_sheets else bool(raw.get("enable_sheets_sync", bool(spreadsheet_id)))
    enable_drive_upload = False if disable_drive else bool(raw.get("enable_drive_upload", bool(drive_folder_id)))

    if enable_sheets_sync and not spreadsheet_id:
        raise ValueError("enable_sheets_sync is true, but 'spreadsheet_id' is not configured.")
    if enable_drive_upload and not drive_folder_id:
        raise ValueError("enable_drive_upload is true, but 'drive_folder_id' is not configured.")

    screenshot_dir = resolved_base / "screenshots"
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    return TrackerConfig(
        base_dir=resolved_base,
        config_file=resolved_config,
        results_file=resolved_base / "test_results.json",
        credentials_file=resolved_base / "credentials.json",
        drive_oauth_file=resolved_base / "drive_oauth_credentials.json",
        drive_token_file=resolved_base / "drive_token.json",
        screenshot_dir=screenshot_dir,
        product_url=product_url,
        expected_asin=expected_asin,
        brand=brand,
        keywords=keywords,
        pin_codes=pin_codes,
        pages_to_scan=pages_to_scan,
        search_delay_seconds=search_delay_seconds,
        tracking_mode=tracking_mode,
        headless=headless,
        spreadsheet_id=spreadsheet_id,
        worksheet_name=worksheet_name,
        drive_folder_id=drive_folder_id,
        enable_sheets_sync=enable_sheets_sync,
        enable_drive_upload=enable_drive_upload,
    )
