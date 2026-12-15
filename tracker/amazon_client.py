"""Amazon.in browser automation, brand verification, and organic rank calculation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Browser, Page, TimeoutError as PlaywrightTimeoutError

from tracker.storage import make_result, not_found_status


MAX_PIN_ATTEMPTS = 3
ASIN_URL_PATTERNS = (
    re.compile(r"/(?:dp|gp/product|gp/aw/d|product)/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE),
    re.compile(r"/([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE),
)
VALID_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")


class BrandMismatchError(ValueError):
    """Raised when the product page brand does not match the configured brand."""


class ProductVerificationError(RuntimeError):
    """Raised when the target product page cannot be verified (e.g., CAPTCHA or invalid link)."""


@dataclass(frozen=True)
class ProductMetadata:
    """Verified metadata extracted from the target product page."""

    asin: str
    resolved_url: str
    title: str
    observed_brand: str
    variant_asins: frozenset[str]


def extract_asin_from_url(url: str) -> str | None:
    """Extract a 10-character Amazon ASIN from long/short product URLs."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    query_params = parse_qs(parsed.query)
    for key in ("asin", "ASIN"):
        for val in query_params.get(key, []):
            candidate = val.strip().upper()
            if VALID_ASIN_RE.fullmatch(candidate):
                return candidate

    for pattern in ASIN_URL_PATTERNS:
        match = pattern.search(parsed.path)
        if match:
            candidate = match.group(1).upper()
            if VALID_ASIN_RE.fullmatch(candidate):
                return candidate
    return None


def normalize_brand(raw_brand: str) -> str:
    """Normalize Amazon byline/detail brand text for reliable comparison."""
    text = (raw_brand or "").strip().lower()
    text = re.sub(r"^visit\s+the\s+", "", text)
    text = re.sub(r"^brand\s*:\s*", "", text)
    text = re.sub(r"\s+store$", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return text


def brands_match(expected_brand: str, observed_brand: str) -> bool:
    """Return True when the configured brand matches the product page brand."""
    expected_norm = normalize_brand(expected_brand)
    observed_norm = normalize_brand(observed_brand)
    if not expected_norm or not observed_norm:
        return False
    return (
        expected_norm == observed_norm
        or expected_norm.replace(" ", "") == observed_norm.replace(" ", "")
    )


def detect_captcha(page: Page) -> bool:
    """Return True when Amazon appears to serve a CAPTCHA or bot-check challenge."""
    try:
        url = (page.url or "").lower()
        if "captcha" in url or "validatecaptcha" in url:
            return True
        body_text = page.locator("body").inner_text(timeout=2500).lower()
        markers = (
            "enter the characters you see below",
            "type the characters you see in this image",
            "robot check",
            "sorry, we just need to make sure you're not a robot",
            "click the button below to continue shopping",
        )
        return any(marker in body_text for marker in markers)
    except Exception:
        return False


def get_displayed_location(page: Page) -> str:
    """Read the delivery location text currently shown in Amazon's header."""
    for selector in ("#glow-ingress-line2", "#glow-ingress-block"):
        try:
            text = page.locator(selector).first.inner_text(timeout=4000).strip()
            if text:
                return re.sub(r"\s+", " ", text)
        except Exception:
            continue
    return ""


def pin_matches(location_text: str, pin: str) -> bool:
    """Return True when the header location text contains the 6-digit PIN."""
    digits = re.sub(r"\D", "", location_text or "")
    return str(pin) in digits


def _get_pin_popup_errors(page: Page) -> str:
    messages: list[str] = []
    selectors = (
        "#GLUXZipError",
        "#GLUXZipUpdateInput-error",
        ".a-form-error",
        "[role='alert']",
    )
    for selector in selectors:
        try:
            locator = page.locator(selector)
            for idx in range(min(locator.count(), 4)):
                item = locator.nth(idx)
                if item.is_visible():
                    msg = item.inner_text(timeout=1000).strip()
                    if msg and msg not in messages:
                        messages.append(msg)
        except Exception:
            continue
    return " | ".join(messages)


def set_delivery_pin(page: Page, pin: str) -> tuple[bool, str]:
    """Set Amazon's 'Deliver to' PIN code and verify the header updates."""
    pin = str(pin).strip()
    if not re.fullmatch(r"\d{6}", pin):
        return False, f"Invalid delivery PIN '{pin}': expected exactly 6 digits."

    print(f"\nSetting delivery PIN: {pin}")
    last_problem = "Amazon did not confirm the requested delivery PIN."

    for attempt in range(1, MAX_PIN_ATTEMPTS + 1):
        print(f"PIN attempt {attempt}/{MAX_PIN_ATTEMPTS}")
        try:
            if detect_captcha(page):
                return False, "Amazon CAPTCHA/Robot Check detected while setting delivery PIN."

            pin_input = page.locator("#GLUXZipUpdateInput")
            if not pin_input.is_visible():
                location_button = page.locator("#nav-global-location-popover-link")
                location_button.wait_for(state="visible", timeout=15000)
                location_button.click(timeout=10000)
                try:
                    pin_input.wait_for(state="visible", timeout=7000)
                except PlaywrightTimeoutError:
                    # Header JS may still be hydrating on initial load; click once more or reload.
                    if detect_captcha(page):
                        return False, "Amazon CAPTCHA/Robot Check appeared while opening PIN dialog."
                    location_button.click(timeout=10000)
                    try:
                        pin_input.wait_for(state="visible", timeout=8000)
                    except PlaywrightTimeoutError:
                        page.goto("https://www.amazon.in", wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(1500)
                        raise

            pin_input.fill(pin, timeout=10000)
            entered = pin_input.input_value(timeout=3000).strip()
            if entered != pin:
                last_problem = f"PIN input mismatch: expected {pin}, got {entered!r}."
                print(last_problem)
                continue

            update_btn = page.locator("#GLUXZipUpdate")
            update_btn.wait_for(state="visible", timeout=10000)
            if not update_btn.is_enabled():
                last_problem = "Amazon's PIN Apply/Update button is disabled."
                popup_error = _get_pin_popup_errors(page)
                if popup_error:
                    last_problem += f" ({popup_error})"
                print(last_problem)
                continue

            update_btn.click(timeout=10000)

            confirm_btn = page.locator("#GLUXConfirmClose")
            confirmation_seen = False
            for _ in range(12):
                page.wait_for_timeout(1000)
                if detect_captcha(page):
                    return False, "Amazon CAPTCHA appeared while applying the delivery PIN."

                displayed = get_displayed_location(page)
                if pin_matches(displayed, pin):
                    print(f"Amazon displays location: {displayed}")
                    print(f"PIN {pin} verified.")
                    return True, ""

                try:
                    if confirm_btn.count() and confirm_btn.is_visible():
                        confirmation_seen = True
                        break
                except Exception:
                    pass

                popup_error = _get_pin_popup_errors(page)
                if popup_error:
                    last_problem = f"Amazon PIN dialog message: {popup_error}"
                    print(last_problem)
                    break

            if confirmation_seen:
                confirm_btn.click(timeout=5000)
                for _ in range(12):
                    page.wait_for_timeout(1000)
                    if detect_captcha(page):
                        return False, "Amazon CAPTCHA appeared during PIN confirmation."
                    displayed = get_displayed_location(page)
                    if pin_matches(displayed, pin):
                        print(f"Amazon displays location: {displayed}")
                        print(f"PIN {pin} verified.")
                        return True, ""
                    popup_error = _get_pin_popup_errors(page)
                    if popup_error:
                        last_problem = f"Amazon PIN dialog message: {popup_error}"
                        break
            else:
                displayed = get_displayed_location(page)
                popup_error = _get_pin_popup_errors(page)
                last_problem = (
                    f"Amazon PIN dialog message: {popup_error}"
                    if popup_error
                    else f"PIN {pin} was not confirmed; header displays {displayed!r}."
                )
            print(last_problem)

        except PlaywrightTimeoutError as exc:
            last_problem = f"PIN attempt {attempt} timed out: {exc}"
            print(last_problem)
        except Exception as exc:
            last_problem = f"PIN attempt {attempt} failed: {type(exc).__name__}: {exc}"
            print(last_problem)

        if attempt < MAX_PIN_ATTEMPTS:
            page.wait_for_timeout(1500)

    return False, (
        f"Could not verify delivery PIN {pin} after {MAX_PIN_ATTEMPTS} attempts. "
        f"Last diagnostic: {last_problem}"
    )


def _extract_product_page_details(page: Page) -> dict[str, Any]:
    """Extract ASIN, title, brand candidates, and sibling variant ASINs from a product page."""
    return page.evaluate(
        """() => {
            const pickText = (selector) => {
                const el = document.querySelector(selector);
                return el ? el.innerText.trim() : '';
            };

            const title = pickText('#productTitle') || pickText('h1 span#productTitle');

            // ASIN from hidden input, canonical link, or data-asin attributes
            let pageAsin = '';
            const asinInput = document.querySelector('input#ASIN, input[name="ASIN"]');
            if (asinInput && asinInput.value) {
                pageAsin = asinInput.value.trim().toUpperCase();
            }
            if (!pageAsin) {
                const canonical = document.querySelector('link[rel="canonical"]');
                if (canonical && canonical.href) {
                    const m = canonical.href.match(/\\/(?:dp|gp\\/product)\\/([A-Z0-9]{10})/i);
                    if (m) pageAsin = m[1].toUpperCase();
                }
            }

            // Collect brand candidates in priority order
            const brandCandidates = [];
            const byline = pickText('#bylineInfo');
            if (byline) brandCandidates.push(byline);

            const poBrand = pickText('tr.po-brand td.a-span9, tr.po-brand .po-break-word');
            if (poBrand) brandCandidates.push(poBrand);

            document.querySelectorAll('#productDetails_techSpec_section_1 tr, #productDetails_detailBullets_sections1 tr').forEach(tr => {
                const th = tr.querySelector('th');
                const td = tr.querySelector('td');
                if (th && td && th.innerText.trim().toLowerCase() === 'brand') {
                    brandCandidates.push(td.innerText.trim());
                }
            });

            document.querySelectorAll('#detailBullets_feature_div li').forEach(li => {
                const txt = li.innerText || '';
                if (txt.toLowerCase().includes('brand')) {
                    const parts = txt.split(':');
                    if (parts.length > 1) brandCandidates.push(parts.slice(1).join(':').trim());
                }
            });

            // Collect sibling variant ASINs from Amazon twister DOM and inline state
            const variantSet = new Set();
            document.querySelectorAll('[data-defaultasin], [data-asin]').forEach(el => {
                if (el.closest('#twister, #twister-plus-inline-twister, #inline-twister-container')) {
                    const a = (el.getAttribute('data-defaultasin') || el.getAttribute('data-asin') || '').trim().toUpperCase();
                    if (/^[A-Z0-9]{10}$/.test(a)) variantSet.add(a);
                }
            });
            document.querySelectorAll('select#native_dropdown_selected_size_name option, select[id^="native_dropdown_"] option').forEach(opt => {
                const val = (opt.value || '').split(',').pop().trim().toUpperCase();
                if (/^[A-Z0-9]{10}$/.test(val)) variantSet.add(val);
            });

            const bodyHtml = document.body ? document.body.innerHTML : '';
            const mapMatch = bodyHtml.match(/"dimensionToAsinMap"\\s*:\\s*(\\{[^}]+\\})/);
            if (mapMatch) {
                try {
                    const parsed = JSON.parse(mapMatch[1]);
                    Object.values(parsed).forEach(v => {
                        const a = String(v || '').trim().toUpperCase();
                        if (/^[A-Z0-9]{10}$/.test(a)) variantSet.add(a);
                    });
                } catch (_) {}
            }

            return {
                title,
                pageAsin,
                brandCandidates: brandCandidates.filter(Boolean),
                variantAsins: Array.from(variantSet),
            };
        }"""
    )


def resolve_and_verify_product(
    browser: Browser,
    product_url: str,
    expected_brand: str,
    expected_asin: str | None = None,
) -> ProductMetadata:
    """Open product_url (following short links), extract ASIN/variants, and verify brand."""
    context = browser.new_context(viewport={"width": 1365, "height": 768}, locale="en-IN")
    page = context.new_page()
    try:
        page.goto(product_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)

        if detect_captcha(page):
            raise ProductVerificationError(
                "Amazon showed a CAPTCHA/Robot Check while verifying the product page. "
                "Cannot confirm ASIN and brand; please retry shortly."
            )

        resolved_url = page.url
        details = _extract_product_page_details(page)

        asin = (
            extract_asin_from_url(resolved_url)
            or extract_asin_from_url(product_url)
            or (details.get("pageAsin") or "").strip().upper()
        )
        if not asin or not VALID_ASIN_RE.fullmatch(asin):
            raise ProductVerificationError(
                f"Could not extract a valid 10-character ASIN from product link {product_url!r} "
                f"(resolved to {resolved_url!r})."
            )

        if expected_asin and asin != expected_asin:
            raise ProductVerificationError(
                f"Configured ASIN '{expected_asin}' does not match ASIN '{asin}' "
                f"extracted from {product_url!r}."
            )

        title = (details.get("title") or "").strip()
        candidates = details.get("brandCandidates") or []
        if not candidates:
            raise ProductVerificationError(
                f"Could not read the brand from product page ({resolved_url}). "
                "Ensure the product link points to a valid Amazon.in product detail page."
            )

        matched_brand = next(
            (cand for cand in candidates if brands_match(expected_brand, cand)),
            None,
        )
        if not matched_brand:
            observed_display = candidates[0]
            raise BrandMismatchError(
                f"Brand mismatch on product page for ASIN {asin}: "
                f"configured brand is {expected_brand!r}, but Amazon product page shows "
                f"{observed_display!r} (candidates checked: {candidates}). Stopping run."
            )

        variant_asins = frozenset(
            a for a in (details.get("variantAsins") or []) if a and a != asin
        )

        return ProductMetadata(
            asin=asin,
            resolved_url=resolved_url,
            title=title,
            observed_brand=matched_brand,
            variant_asins=variant_asins,
        )
    finally:
        context.close()


def is_sponsored_card(card: dict[str, Any]) -> bool:
    """Return True when a search result card represents a sponsored placement."""
    if card.get("sponsored"):
        return True
    lines = [line.strip().lower() for line in str(card.get("text", "")).splitlines()]
    return any(line in ("sponsored", "sponsored ad") for line in lines)


def extract_search_cards(page: Page) -> list[dict[str, Any]]:
    """Extract standard product result cards from Amazon's main search list."""
    return page.locator('div.s-main-slot [data-component-type="s-search-result"]').evaluate_all(
        """elements => elements
            .filter(card => {
                // Exclude carousels and non-standard ad widgets embedded inside s-main-slot
                if (card.closest('.a-carousel-container, [data-component-type="s-carousel"], .s-carousel')) {
                    return false;
                }
                if (card.closest('.s-shopping-ad, .sbv-ad, [data-component-type="s-ads-metrics"]')) {
                    return false;
                }
                // Ignore hidden DOM placeholders
                const style = window.getComputedStyle(card);
                if (style.display === 'none' || style.visibility === 'hidden') {
                    return false;
                }
                return true;
            })
            .map(card => {
                const titleEl = card.querySelector('h2');
                const hasAdHolderClass = card.classList.contains('AdHolder');
                const sponsoredSelectors = [
                    '.puis-sponsored-label-text',
                    '.s-sponsored-label-text',
                    '.s-sponsored-info-icon',
                    '[data-component-type="s-sponsored-label"]',
                    '[aria-label*="Sponsored" i]',
                    'a[href*="/sspa/click"]',
                ];
                const sponsoredBySelector = sponsoredSelectors.some(
                    sel => card.querySelector(sel) !== null
                );
                const text = card.innerText || '';
                const sponsoredByText = text.split('\\n').some(line => {
                    const norm = line.trim().toLowerCase();
                    return norm === 'sponsored' || norm === 'sponsored ad';
                });
                return {
                    asin: (card.getAttribute('data-asin') || '').trim().toUpperCase(),
                    title: titleEl ? titleEl.innerText.trim() : '',
                    text,
                    sponsored: hasAdHolderClass || sponsoredBySelector || sponsoredByText,
                };
            })"""
    )


def evaluate_search_page_cards(
    cards: list[dict[str, Any]],
    *,
    target_asin: str,
    page_number: int,
    starting_organic_rank: int,
    variant_asins: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Classify cards on one search page and calculate organic ranks continuously."""
    organic_rank = starting_organic_rank
    organic_position_on_page = 0
    organic_scanned_on_page = 0
    sponsored_skipped_on_page = 0
    target_rank: int | None = None
    target_position: int | None = None
    target_card_title = ""
    variant_notes: list[str] = []

    target_upper = target_asin.strip().upper()

    for card in cards:
        asin = str(card.get("asin") or "").strip().upper()
        if not VALID_ASIN_RE.fullmatch(asin):
            continue

        if is_sponsored_card(card):
            sponsored_skipped_on_page += 1
            continue

        organic_rank += 1
        organic_position_on_page += 1
        organic_scanned_on_page += 1

        if asin == target_upper and target_rank is None:
            target_rank = organic_rank
            target_position = organic_position_on_page
            target_card_title = str(card.get("title") or "").strip()
        elif asin in variant_asins:
            card_title = str(card.get("title") or "").strip()
            snippet = f"{card_title[:60]}..." if len(card_title) > 60 else card_title
            variant_notes.append(
                f"Variant match: {asin} at organic rank {organic_rank} (page {page_number})"
                + (f" — {snippet}" if snippet else "")
            )

    return {
        "ending_organic_rank": organic_rank,
        "organic_scanned_on_page": organic_scanned_on_page,
        "sponsored_skipped_on_page": sponsored_skipped_on_page,
        "target_rank": target_rank,
        "target_position": target_position,
        "target_card_title": target_card_title,
        "variant_notes": variant_notes,
    }


def _safe_filename(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(value)).strip("_")[:60]


def take_screenshot(
    page: Page,
    screenshot_dir: Path,
    city: str,
    pin: str,
    keyword: str,
    label: str,
    run_stamp: str,
) -> str:
    """Capture a viewport screenshot to the local screenshots directory."""
    loc_tag = _safe_filename(city) if city else "pin"
    path = screenshot_dir / (
        f"{run_stamp}_{loc_tag}_{pin}_{_safe_filename(keyword)}_{_safe_filename(label)}.png"
    )
    try:
        page.screenshot(path=str(path), full_page=False)
        print(f"Screenshot saved: {path}")
        return str(path)
    except Exception as exc:
        print(f"Screenshot failed: {exc}")
        return ""


def _scroll_target_into_view(page: Page, asin: str) -> None:
    try:
        target = page.locator(
            f'div.s-main-slot [data-component-type="s-search-result"][data-asin="{asin}"]'
        ).first
        if target.count():
            target.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(300)
    except Exception:
        pass


def search_keyword_for_pin(
    page: Page,
    *,
    keyword: str,
    city: str,
    pin: str,
    brand: str,
    product: ProductMetadata,
    pages_to_scan: int,
    search_delay_seconds: float,
    screenshot_dir: Path,
    run_stamp: str,
    upload_fn: Callable[[str], tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Submit a keyword through Amazon's search bar and compute its organic rank."""
    print("\n" + "=" * 60)
    print(f"Location: {city or pin} ({pin}) | Keyword: {keyword}")
    print("=" * 60)

    location_shown = get_displayed_location(page)
    if detect_captcha(page):
        shot = take_screenshot(page, screenshot_dir, city, pin, keyword, "blocked", run_stamp)
        links, notes = _maybe_upload(shot, upload_fn)
        return make_result(
            city=city,
            pin=pin,
            keyword=keyword,
            brand=brand,
            asin=product.asin,
            status="Blocked",
            location_shown=location_shown,
            product_title=product.title,
            screenshots=[shot] if shot else [],
            screenshot_links=links,
            notes=" | ".join(["Amazon CAPTCHA/Robot Check detected before search."] + notes),
        )

    organic_rank = 0
    organic_results_scanned = 0
    target_rank: int | None = None
    target_page: int | None = None
    target_position: int | None = None
    pages_scanned = 0
    screenshot_paths: list[str] = []
    screenshot_links: list[str] = []
    notes: list[str] = []
    visited_signatures: set[tuple[str, ...]] = set()
    status = not_found_status(pages_to_scan)

    try:
        # Scroll back to top so the Amazon search bar is inside the viewport after
        # any previous keyword scrolled down to capture a matched product card.
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(300)

        search_box = page.locator("#twotabsearchtextbox")
        if not search_box.is_visible():
            page.goto("https://www.amazon.in", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1200)
            location_shown = get_displayed_location(page)

        try:
            search_box.scroll_into_view_if_needed(timeout=5000)
            search_box.click(timeout=5000)
        except PlaywrightTimeoutError:
            # Recover cleanly via homepage if Amazon's header layout hides the search bar.
            page.goto("https://www.amazon.in", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1200)
            location_shown = get_displayed_location(page)
            search_box = page.locator("#twotabsearchtextbox")
            search_box.wait_for(state="visible", timeout=15000)
            search_box.click(timeout=10000)

        search_box.fill(keyword, timeout=10000)
        search_box.press("Enter")
        try:
            page.wait_for_load_state("domcontentloaded", timeout=20000)
        except PlaywrightTimeoutError:
            pass
        page.wait_for_timeout(int(search_delay_seconds * 1000))

        for page_number in range(1, pages_to_scan + 1):
            if detect_captcha(page):
                status = "Blocked"
                notes.append("Amazon CAPTCHA/Robot Check detected on search results.")
                shot = take_screenshot(
                    page, screenshot_dir, city, pin, keyword, f"blocked_p{page_number}", run_stamp
                )
                if shot:
                    screenshot_paths.append(shot)
                break

            results_locator = page.locator('div.s-main-slot [data-component-type="s-search-result"]')
            try:
                results_locator.first.wait_for(state="visible", timeout=20000)
            except PlaywrightTimeoutError:
                status = "Error"
                notes.append(f"Search results did not load on page {page_number}.")
                shot = take_screenshot(
                    page, screenshot_dir, city, pin, keyword, f"error_p{page_number}", run_stamp
                )
                if shot:
                    screenshot_paths.append(shot)
                break

            cards = extract_search_cards(page)
            if not cards:
                status = "Error"
                notes.append(f"No standard product cards detected on page {page_number}.")
                break

            page_signature = tuple(
                c["asin"] for c in cards if VALID_ASIN_RE.fullmatch(c.get("asin", ""))
            )[:10]
            if not page_signature:
                status = "Error"
                notes.append(f"Search page {page_number} contained no valid ASINs.")
                break
            if page_signature in visited_signatures:
                status = "Error"
                notes.append(
                    f"Pagination returned a duplicate results page at page {page_number}."
                )
                break
            visited_signatures.add(page_signature)

            pages_scanned += 1
            page_eval = evaluate_search_page_cards(
                cards,
                target_asin=product.asin,
                page_number=page_number,
                starting_organic_rank=organic_rank,
                variant_asins=product.variant_asins,
            )
            organic_rank = page_eval["ending_organic_rank"]
            organic_results_scanned += page_eval["organic_scanned_on_page"]
            notes.extend(page_eval["variant_notes"])

            if page_eval["target_rank"] is not None:
                target_rank = page_eval["target_rank"]
                target_page = page_number
                target_position = page_eval["target_position"]
                status = "Found"
                print(
                    f"TARGET FOUND: organic rank {target_rank}, "
                    f"page {target_page}, organic position on page {target_position} "
                    f"(skipped {page_eval['sponsored_skipped_on_page']} sponsored on page)"
                )
                _scroll_target_into_view(page, product.asin)
                shot = take_screenshot(
                    page, screenshot_dir, city, pin, keyword, f"page_{page_number}", run_stamp
                )
                if shot:
                    screenshot_paths.append(shot)
                break

            is_last_requested_page = page_number >= pages_to_scan
            next_button = page.locator("a.s-pagination-next")
            next_missing = next_button.count() == 0
            next_disabled = (
                not next_missing
                and "s-pagination-disabled" in (next_button.first.get_attribute("class") or "")
            )

            if is_last_requested_page or next_missing or next_disabled:
                if next_missing and not is_last_requested_page:
                    notes.append(
                        f"Next-page control absent after page {page_number}; "
                        "Amazon had no further pages."
                    )
                elif next_disabled and not is_last_requested_page:
                    notes.append("Amazon indicated this was the last available results page.")
                shot = take_screenshot(
                    page, screenshot_dir, city, pin, keyword, f"page_{page_number}", run_stamp
                )
                if shot:
                    screenshot_paths.append(shot)
                break

            try:
                next_button.first.click(timeout=10000)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                page.wait_for_timeout(int(search_delay_seconds * 1000))
                page.wait_for_function(
                    """oldSignature => {
                        const current = Array.from(document.querySelectorAll(
                            'div.s-main-slot [data-component-type="s-search-result"][data-asin]'
                        ))
                        .map(card => (card.getAttribute('data-asin') || '').trim().toUpperCase())
                        .filter(Boolean)
                        .slice(0, 10);
                        if (!current.length) return false;
                        return JSON.stringify(current) !== JSON.stringify(oldSignature);
                    }""",
                    arg=list(page_signature),
                    timeout=20000,
                )
            except PlaywrightTimeoutError:
                status = "Error"
                notes.append(f"Pagination did not advance after page {page_number}.")
                shot = take_screenshot(
                    page, screenshot_dir, city, pin, keyword, f"pagination_err_p{page_number}", run_stamp
                )
                if shot:
                    screenshot_paths.append(shot)
                break

    except Exception as exc:
        status = "Error"
        notes.append(f"Unexpected search error: {type(exc).__name__}: {exc}")

    for path in screenshot_paths:
        links, upload_notes = _maybe_upload(path, upload_fn)
        screenshot_links.extend(links)
        notes.extend(upload_notes)

    result = make_result(
        city=city,
        pin=pin,
        keyword=keyword,
        brand=brand,
        asin=product.asin,
        status=status,
        location_shown=location_shown,
        product_title=product.title,
        organic_rank=target_rank,
        page=target_page,
        organic_position_on_page=target_position,
        organic_results_scanned=organic_results_scanned,
        screenshots=screenshot_paths,
        screenshot_links=screenshot_links,
        pages_scanned=pages_scanned,
        notes=" | ".join(dict.fromkeys(n for n in notes if n)),
    )

    print(
        f"Result -> Status: {status} | Organic rank: {target_rank} | "
        f"Page: {target_page} | Pos on page: {target_position} | "
        f"Organic scanned: {organic_results_scanned}"
    )
    if result["notes"]:
        print(f"Notes: {result['notes']}")
    return result


def _maybe_upload(
    local_path: str,
    upload_fn: Callable[[str], tuple[str, str]] | None,
) -> tuple[list[str], list[str]]:
    if not local_path or not upload_fn:
        return [], []
    try:
        link, err = upload_fn(local_path)
        links = [link] if link else []
        notes = [err] if err else []
        return links, notes
    except Exception as exc:
        return [], [f"Drive upload failed for {Path(local_path).name}: {exc}"]
