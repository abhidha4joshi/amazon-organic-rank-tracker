"""IST timestamp formatting, local JSON checkpointing, and Google Sheet row formatting."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo

    IST_TZ = ZoneInfo("Asia/Kolkata")
except Exception:  # pragma: no cover - fallback when tzdata is unavailable
    IST_TZ = timezone(timedelta(hours=5, minutes=30))


SHEET_HEADERS = [
    "Run date",
    "Run time",
    "Keyword",
    "Pin code",
    "Location shown by Amazon",
    "Brand",
    "ASIN",
    "Product title",
    "Organic rank",
    "Page",
    "Organic position on page",
    "Organic results scanned",
    "Status",
    "Screenshot",
    "Notes",
]


def ist_timestamp_parts(now: datetime | None = None) -> tuple[str, str, str]:
    """Return (YYYY-MM-DD, HH:MM, run_stamp) in Indian Standard Time (IST)."""
    current = now.astimezone(IST_TZ) if now else datetime.now(IST_TZ)
    return (
        current.strftime("%Y-%m-%d"),
        current.strftime("%H:%M"),
        current.strftime("%Y%m%d_%H%M%S"),
    )


def not_found_status(pages_to_scan: int) -> str:
    """Return the standardized status string when an ASIN is absent from scanned pages."""
    return "Not in top 3 pages" if pages_to_scan == 3 else f"Not in top {pages_to_scan} pages"


def is_completed_result(result: dict[str, Any] | None) -> bool:
    """Return True if a checkpointed result represents a completed search."""
    if not result:
        return False
    status = str(result.get("status", ""))
    return status == "Found" or status.startswith("Not in top ")


def load_results(results_file: Path) -> list[dict[str, Any]]:
    """Load existing checkpoint records from JSON if present."""
    if not results_file.exists():
        return []
    with results_file.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"{results_file.name} must contain a JSON list.")
    return data


def save_results(results_file: Path, results: list[dict[str, Any]]) -> None:
    """Atomically write checkpoint records to disk."""
    temp_file = results_file.with_suffix(results_file.suffix + ".tmp")
    with temp_file.open("w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2, ensure_ascii=False)
    os.replace(temp_file, results_file)


def append_checkpoint(
    results_file: Path,
    results: list[dict[str, Any]],
    record: dict[str, Any],
) -> None:
    """Append a single run record and flush atomically to disk."""
    results.append(record)
    save_results(results_file, results)


def get_latest_result(
    results: list[dict[str, Any]],
    pin: str,
    keyword: str,
) -> dict[str, Any] | None:
    """Return the most recent checkpoint record for (pin, keyword), if any."""
    target_key = (str(pin).strip(), str(keyword).strip())
    for item in reversed(results):
        item_key = (str(item.get("pin", "")).strip(), str(item.get("keyword", "")).strip())
        if item_key == target_key:
            return item
    return None


def make_result(
    *,
    city: str,
    pin: str,
    keyword: str,
    brand: str,
    asin: str,
    status: str,
    location_shown: str = "",
    product_title: str = "",
    organic_rank: int | None = None,
    page: int | None = None,
    organic_position_on_page: int | None = None,
    organic_results_scanned: int = 0,
    screenshots: list[str] | None = None,
    screenshot_links: list[str] | None = None,
    pages_scanned: int = 0,
    notes: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Construct a normalized result dictionary matching the Google Sheet schema."""
    run_date, run_time, _ = ist_timestamp_parts(now)
    links = screenshot_links or []
    local_paths = screenshots or []
    screenshot_cell = "\n".join(links) if links else (
        "Local only: " + "; ".join(local_paths) if local_paths else ""
    )

    return {
        "run_date": run_date,
        "run_time": run_time,
        "city": city,
        "pin": str(pin),
        "keyword": keyword,
        "location_shown": location_shown,
        "brand": brand,
        "asin": asin,
        "product_title": product_title,
        "organic_rank": organic_rank,
        "page": page,
        "organic_position_on_page": organic_position_on_page,
        "organic_results_scanned": organic_results_scanned,
        "pages_scanned": pages_scanned,
        "status": status,
        "screenshots": local_paths,
        "screenshot_links": links,
        "screenshot_cell": screenshot_cell,
        "notes": notes,
    }


def format_sheet_row(result: dict[str, Any]) -> list[Any]:
    """Convert a result record into the exact 15-column Google Sheets row order."""
    screenshot_value = result.get("screenshot_cell", "")
    if not screenshot_value and result.get("screenshots"):
        screenshot_value = "Local only: " + "; ".join(result["screenshots"])

    return [
        result.get("run_date", ""),
        result.get("run_time", ""),
        result.get("keyword", ""),
        str(result.get("pin", "")),
        result.get("location_shown", ""),
        result.get("brand", ""),
        result.get("asin", ""),
        result.get("product_title", ""),
        result.get("organic_rank") if result.get("organic_rank") is not None else "",
        result.get("page") if result.get("page") is not None else "",
        (
            result.get("organic_position_on_page")
            if result.get("organic_position_on_page") is not None
            else ""
        ),
        result.get("organic_results_scanned", 0),
        result.get("status", "Error"),
        screenshot_value,
        result.get("notes", ""),
    ]
