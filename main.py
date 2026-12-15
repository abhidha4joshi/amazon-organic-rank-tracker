"""CLI entry point for the Amazon.in Organic Rank Tracker by PIN code."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

from tracker.amazon_client import (
    BrandMismatchError,
    ProductVerificationError,
    detect_captcha,
    get_displayed_location,
    resolve_and_verify_product,
    search_keyword_for_pin,
    set_delivery_pin,
)
from tracker.config import TrackerConfig, load_config
from tracker.google_sync import (
    GoogleSheetsReporter,
    create_drive_service,
    upload_screenshot,
)
from tracker.storage import (
    append_checkpoint,
    get_latest_result,
    is_completed_result,
    ist_timestamp_parts,
    load_results,
    make_result,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Track organic Amazon.in product rank per keyword and 6-digit PIN code."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to JSON input config (default: inputs.json).",
    )
    parser.add_argument(
        "--mode",
        choices=("fresh", "resume"),
        default=None,
        help="Override tracking_mode ('fresh' runs all pairs; 'resume' skips completed ones).",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=None,
        help="Override pages_to_scan (default: 3).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=None,
        help="Run Chromium headless instead of visible.",
    )
    parser.add_argument(
        "--no-sheets",
        action="store_true",
        help="Disable Google Sheets syncing (local JSON + screenshots only).",
    )
    parser.add_argument(
        "--no-drive",
        action="store_true",
        help="Disable Google Drive screenshot uploads.",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Exit immediately without waiting for Enter at the end.",
    )
    return parser.parse_args(argv)


def _record_and_sync(
    *,
    config: TrackerConfig,
    all_results: list[dict],
    run_results: list[dict],
    result: dict,
    sheets_reporter: GoogleSheetsReporter | None,
) -> None:
    append_checkpoint(config.results_file, all_results, result)
    run_results.append(result)
    print("Checkpoint saved to test_results.json.")

    if sheets_reporter is not None:
        try:
            sheets_reporter.append_result(result)
            print(f"Appended row to Google Sheet tab '{config.worksheet_name}'.")
        except Exception as exc:
            print(f"WARNING: Google Sheets append failed for this row: {exc}")


def run_tracker(config: TrackerConfig) -> int:
    all_results = load_results(config.results_file)
    if all_results:
        print(f"Loaded {len(all_results)} existing checkpoint records.")

    run_results: list[dict] = []
    _, _, run_stamp = ist_timestamp_parts()
    expected_total = len(config.keywords) * len(config.pin_codes)

    print("\nAMAZON.IN ORGANIC RANK TRACKER")
    print("=" * 65)
    print(f"Product link      : {config.product_url}")
    print(f"Expected brand    : {config.brand}")
    print(f"Keywords          : {len(config.keywords)}")
    print(f"PIN codes         : {len(config.pin_codes)}")
    print(f"Pages per search  : {config.pages_to_scan}")
    print(f"Expected searches : {expected_total}")
    print(f"Tracking mode     : {config.tracking_mode}")
    print(f"Google Sheets     : {config.enable_sheets_sync} (tab: {config.worksheet_name})")
    print(f"Drive uploads     : {config.enable_drive_upload}")

    sheets_reporter: GoogleSheetsReporter | None = None
    if config.enable_sheets_sync:
        sheets_reporter = GoogleSheetsReporter(
            credentials_file=config.credentials_file,
            spreadsheet_id=config.spreadsheet_id or "",
            worksheet_name=config.worksheet_name,
        )
        print("Google Sheets connection verified.")

    drive_service = None
    if config.enable_drive_upload:
        try:
            drive_service = create_drive_service(
                config.drive_oauth_file,
                config.drive_token_file,
            )
            print("Google Drive authentication ready.")
        except Exception as exc:
            print(f"WARNING: Google Drive unavailable ({exc}). Screenshots will stay local.")

    upload_fn = (
        (lambda path: upload_screenshot(drive_service, path, config.drive_folder_id))
        if drive_service is not None
        else None
    )

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=config.headless)
            try:
                print("\nVerifying product link, ASIN, and brand on Amazon.in...")
                product = resolve_and_verify_product(
                    browser,
                    config.product_url,
                    config.brand,
                    expected_asin=config.expected_asin,
                )
                print(f"Verified ASIN     : {product.asin}")
                print(f"Verified brand    : {product.observed_brand}")
                print(f"Product title     : {product.title}")
                if product.variant_asins:
                    print(f"Sibling variants  : {len(product.variant_asins)} detected")

                for pin_target in config.pin_codes:
                    print("\n" + "#" * 65)
                    print(f"PIN TARGET: {pin_target.label}")
                    print("#" * 65)

                    pending_keywords: list[str] = []
                    for keyword in config.keywords:
                        previous = get_latest_result(all_results, pin_target.pin, keyword)
                        if config.tracking_mode == "resume" and is_completed_result(previous):
                            print(f"SKIPPING completed search: {keyword}")
                        else:
                            pending_keywords.append(keyword)

                    if not pending_keywords:
                        continue

                    # Fresh browser context per PIN code so delivery location never leaks.
                    context = browser.new_context(
                        viewport={"width": 1365, "height": 768},
                        locale="en-IN",
                    )
                    page = context.new_page()
                    try:
                        page.goto(
                            "https://www.amazon.in",
                            wait_until="domcontentloaded",
                            timeout=60000,
                        )
                        try:
                            page.wait_for_load_state("load", timeout=10000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1500)

                        if detect_captcha(page):
                            pin_ok = False
                            pin_note = "Amazon CAPTCHA/Robot Check detected on homepage."
                        else:
                            pin_ok, pin_note = set_delivery_pin(page, pin_target.pin)

                        if not pin_ok:
                            is_blocked = (
                                "CAPTCHA" in pin_note.upper()
                                or "ROBOT CHECK" in pin_note.upper()
                            )
                            status = "Blocked" if is_blocked else "Error"
                            location_shown = get_displayed_location(page)
                            for keyword in pending_keywords:
                                result = make_result(
                                    city=pin_target.city,
                                    pin=pin_target.pin,
                                    keyword=keyword,
                                    brand=config.brand,
                                    asin=product.asin,
                                    status=status,
                                    location_shown=location_shown,
                                    product_title=product.title,
                                    notes=pin_note,
                                )
                                _record_and_sync(
                                    config=config,
                                    all_results=all_results,
                                    run_results=run_results,
                                    result=result,
                                    sheets_reporter=sheets_reporter,
                                )
                            continue

                        for keyword in pending_keywords:
                            result = search_keyword_for_pin(
                                page,
                                keyword=keyword,
                                city=pin_target.city,
                                pin=pin_target.pin,
                                brand=config.brand,
                                product=product,
                                pages_to_scan=config.pages_to_scan,
                                search_delay_seconds=config.search_delay_seconds,
                                screenshot_dir=config.screenshot_dir,
                                run_stamp=run_stamp,
                                upload_fn=upload_fn,
                            )
                            _record_and_sync(
                                config=config,
                                all_results=all_results,
                                run_results=run_results,
                                result=result,
                                sheets_reporter=sheets_reporter,
                            )
                    finally:
                        context.close()
            finally:
                browser.close()

    except (BrandMismatchError, ProductVerificationError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nRun interrupted by user. Completed searches are saved.")

    print("\n" + "=" * 65)
    print("RUN SUMMARY")
    print("=" * 65)
    status_counts: dict[str, int] = {}
    for item in run_results:
        st = item.get("status", "Error")
        status_counts[st] = status_counts.get(st, 0) + 1

    print(f"Searches recorded : {len(run_results)} / {expected_total}")
    for status_name, count in status_counts.items():
        print(f"  {status_name}: {count}")
    print(f"Local JSON log    : {config.results_file}")
    print(f"Screenshots dir   : {config.screenshot_dir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        config = load_config(
            args.config,
            mode_override=args.mode,
            pages_override=args.pages,
            headless_override=True if args.headless else None,
            disable_sheets=args.no_sheets,
            disable_drive=args.no_drive,
        )
    except Exception as exc:
        print(f"CONFIGURATION ERROR: {exc}", file=sys.stderr)
        return 1

    exit_code = run_tracker(config)
    if not args.non_interactive:
        try:
            input("\nPress Enter to exit...")
        except EOFError:
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
