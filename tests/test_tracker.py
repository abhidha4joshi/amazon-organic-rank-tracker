"""Unit tests for ASIN extraction, brand verification, organic ranking, config, and output formatting."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tracker.amazon_client import (
    brands_match,
    evaluate_search_page_cards,
    extract_asin_from_url,
    normalize_brand,
)
from tracker.config import load_config
from tracker.storage import SHEET_HEADERS, format_sheet_row, ist_timestamp_parts, make_result


class AsinAndBrandTests(unittest.TestCase):
    def test_extract_asin_from_various_amazon_urls(self) -> None:
        self.assertEqual(
            extract_asin_from_url("https://www.amazon.in/gp/product/B0HFG8XJZM?th=1"),
            "B0HFG8XJZM",
        )
        self.assertEqual(
            extract_asin_from_url(
                "https://www.amazon.in/Some-Product-Title/dp/B09X7K2M1Q/ref=sr_1_3?crid=123&keywords=ghee&psc=1"
            ),
            "B09X7K2M1Q",
        )
        self.assertEqual(
            extract_asin_from_url("https://www.amazon.in/gp/aw/d/B08N5WRWNW?ref=ppx_pop_mob_b_asin_title"),
            "B08N5WRWNW",
        )
        self.assertEqual(
            extract_asin_from_url("https://www.amazon.in/s?asin=b012345678"),
            "B012345678",
        )
        self.assertIsNone(extract_asin_from_url("https://amzn.in/d/abc123"))

    def test_brand_normalization_and_matching(self) -> None:
        self.assertEqual(normalize_brand("Visit the SOLARSQUARE Store"), "solarsquare")
        self.assertEqual(normalize_brand("Brand: Village Company"), "village company")
        self.assertTrue(brands_match("SOLARSQUARE", "Visit the SOLARSQUARE Store"))
        self.assertTrue(brands_match("Solar Square", "Visit the SOLARSQUARE Store"))
        self.assertTrue(brands_match("Village Company", "Brand: Village Company"))
        self.assertFalse(brands_match("Village Company", "Visit the OtherBrand Store"))


class OrganicRankCalculationTests(unittest.TestCase):
    def test_worked_example_from_assignment(self) -> None:
        """Matches the worked example: [Sponsored, Org Y, Sponsored, Org W, Org Target] -> rank 3."""
        cards = [
            {"asin": "B0SPON0001", "title": "Brand X", "text": "Sponsored\nBrand X", "sponsored": True},
            {"asin": "B0ORGN0001", "title": "Brand Y", "text": "Brand Y", "sponsored": False},
            {"asin": "B0SPON0002", "title": "Brand Z", "text": "Sponsored\nBrand Z", "sponsored": True},
            {"asin": "B0ORGN0002", "title": "Brand W", "text": "Brand W", "sponsored": False},
            {"asin": "B0TARGET01", "title": "Our Product", "text": "Our Product", "sponsored": False},
        ]
        result = evaluate_search_page_cards(
            cards,
            target_asin="B0TARGET01",
            page_number=1,
            starting_organic_rank=0,
        )
        self.assertEqual(result["target_rank"], 3)
        self.assertEqual(result["target_position"], 3)
        self.assertEqual(result["organic_scanned_on_page"], 3)
        self.assertEqual(result["sponsored_skipped_on_page"], 2)

    def test_continuous_rank_across_pages_and_first_occurrence(self) -> None:
        page2_cards = [
            {"asin": "B0TARGET01", "title": "Our Product First", "text": "", "sponsored": False},
            {"asin": "B0TARGET01", "title": "Our Product Duplicate", "text": "", "sponsored": False},
        ]
        result = evaluate_search_page_cards(
            page2_cards,
            target_asin="B0TARGET01",
            page_number=2,
            starting_organic_rank=40,
        )
        self.assertEqual(result["target_rank"], 41)
        self.assertEqual(result["target_position"], 1)

    def test_variant_match_logged_in_notes(self) -> None:
        cards = [
            {"asin": "B0VAR500ML", "title": "A2 Cow Ghee 500 ml", "text": "", "sponsored": False},
        ]
        result = evaluate_search_page_cards(
            cards,
            target_asin="B0TARGET01",
            page_number=1,
            starting_organic_rank=0,
            variant_asins=frozenset({"B0VAR500ML"}),
        )
        self.assertIsNone(result["target_rank"])
        self.assertEqual(len(result["variant_notes"]), 1)
        self.assertIn("B0VAR500ML", result["variant_notes"][0])


class ConfigAndFormattingTests(unittest.TestCase):
    def test_config_supports_plain_and_object_pins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "inputs.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "product_url": "https://amzn.in/d/example123",
                        "brand": "Village Company",
                        "keywords": ["a2 cow ghee"],
                        "pin_codes": ["250001", {"city": "Mumbai", "pin": "400001"}],
                        "enable_sheets_sync": False,
                        "enable_drive_upload": False,
                    }
                ),
                encoding="utf-8",
            )
            cfg = load_config(cfg_path, base_dir=tmp_path)
            self.assertEqual([p.pin for p in cfg.pin_codes], ["250001", "400001"])
            self.assertEqual(cfg.pin_codes[1].city, "Mumbai")
            self.assertEqual(cfg.pages_to_scan, 3)

    def test_invalid_pin_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_path = tmp_path / "inputs.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "product_url": "https://www.amazon.in/dp/B0HFG8XJZM",
                        "brand": "SOLARSQUARE",
                        "keywords": ["Solar Panel"],
                        "pin_codes": ["12345"],
                        "enable_sheets_sync": False,
                        "enable_drive_upload": False,
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_config(cfg_path, base_dir=tmp_path)

    def test_ist_timestamp_and_sheet_row_schema(self) -> None:
        utc_dt = datetime(2026, 12, 15, 5, 12, tzinfo=timezone.utc)
        run_date, run_time, _ = ist_timestamp_parts(utc_dt)
        self.assertEqual(run_date, "2026-12-15")
        self.assertEqual(run_time, "10:42")

        record = make_result(
            city="Meerut",
            pin="250001",
            keyword="a2 cow ghee",
            brand="Village Company",
            asin="B012345678",
            status="Not in top 3 pages",
            location_shown="Meerut 250001",
            product_title="Village Company A2 Cow Ghee 1L",
            organic_results_scanned=120,
            now=utc_dt,
        )
        row = format_sheet_row(record)
        self.assertEqual(len(row), len(SHEET_HEADERS))
        self.assertEqual(row[0], "2026-12-15")
        self.assertEqual(row[1], "10:42")
        self.assertEqual(row[8], "")
        self.assertEqual(row[12], "Not in top 3 pages")


if __name__ == "__main__":
    unittest.main()
