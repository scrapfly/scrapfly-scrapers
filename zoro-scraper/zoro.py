"""
This is an example web scraper for zoro.com using Scrapfly
https://scrapfly.io/blog/posts/how-to-scrape-zoro-dot-com

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard
"""

import asyncio
import os
import json
import re
from datetime import UTC, datetime
from html import unescape
import urllib.parse
from pathlib import Path
from loguru import logger as log
from typing import List, Dict, TypedDict, Optional, Any, Union
from scrapfly import (
    ScrapeConfig,
    ScrapflyClient,
    ScrapeApiResponse,
    ScrapflyError,
)


SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    # requires Anti Scraping Protection bypass feature.
    "unblocker": True,
    "render_js": True,
    "proxy_pool": "public_residential_pool"
}


output = Path(__file__).parent / "results"
output.mkdir(exist_ok=True)


class ZoroReview(TypedDict):
    review_id: Optional[int]
    rating: Optional[int]
    headline: str
    comments: str
    nickname: str
    location: str
    created_date: str
    is_verified_buyer: bool
    helpful_votes: int
    media_count: int


class ZoroProduct(TypedDict):
    sku: str
    mpn: str
    name: str
    brand: str
    description: str
    price: str
    currency: str
    availability: str
    url: str
    specifications: Dict[str, str]
    images: List[str]
    rating: Optional[float]
    review_count: int
    reviews: List[ZoroReview]


class ZoroSearchListing(TypedDict):
    total_pages: int
    total_results: int
    products: List[Dict[str, Any]]


def _timestamp_to_iso(timestamp_ms: int) -> str:
    """Convert millisecond timestamp to ISO format string."""
    if not timestamp_ms:
        return ""
    # the timestamp is UTC (the page shows it as data-datetime="...Z"), keep it in UTC whatever the
    # time zone of the computer running the scraper
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).replace(tzinfo=None).isoformat()


def parse_reviews(xhr_calls: List[Dict]) -> List[ZoroReview]:
    reviews = []
    seen_review_ids = set()  # Track review IDs to avoid duplicates

    for xhr in xhr_calls:
        url = xhr.get("url", "")
        if url.startswith("https://display.powerreviews.com"):
            try:
                response = xhr.get("response", {})
                body = response.get("body", "")
                if not body:
                    log.warning(f"Empty response body for URL: {url}")
                    continue
                data = json.loads(body)
                # PowerReviews API structure: results[0].reviews
                results = data.get("results", [])
                if not results:
                    log.debug(f"No results in data for URL: {url}")
                    continue

                review_list = results[0].get("reviews", [])
                if review_list:
                    for review in review_list:
                        review_id = review.get("review_id") or review.get("ugc_id")
                        # Skip duplicates
                        if review_id and review_id in seen_review_ids:
                            continue
                        if review_id:
                            seen_review_ids.add(review_id)

                        # Extract only useful information
                        details = review.get("details", {})
                        metrics = review.get("metrics", {})
                        badges = review.get("badges", {})
                        media = review.get("media", [])

                        parsed_review = {
                            "review_id": review_id,
                            "rating": metrics.get("rating"),
                            "headline": details.get("headline", ""),
                            "comments": details.get("comments", ""),
                            "nickname": details.get("nickname", ""),
                            "location": details.get("location", ""),
                            "created_date": _timestamp_to_iso(
                                details.get("created_date")
                            ),
                            "is_verified_buyer": badges.get("is_verified_buyer", False),
                            "helpful_votes": metrics.get("helpful_votes", 0),
                            "media_count": len(media),
                        }
                        reviews.append(parsed_review)
                else:
                    log.debug(f"No reviews in results for URL: {url}")
            except Exception as e:
                log.error(f"Error processing XHR call {url}: {e}")

    log.info(f"Total reviews parsed: {len(reviews)}")
    return reviews


def parse_review_summary(xhr_calls: list[dict]) -> dict:
    """find the rating summary ("rollup") that the reviews widget receives with its first page of reviews"""
    for xhr in xhr_calls:
        if not xhr.get("url", "").startswith("https://display.powerreviews.com"):
            continue
        try:
            results = json.loads((xhr.get("response") or {}).get("body") or "").get("results") or []
        except (json.JSONDecodeError, AttributeError):
            continue
        if results and results[0].get("rollup"):
            return results[0]["rollup"]
    return {}


def parse_product(response: ScrapeApiResponse) -> ZoroProduct:
    sel = response.selector

    json_ld = sel.xpath('//script[@type="application/ld+json"][@data-za="product-microdata"]/text()').get()
    if not json_ld:
        log.error(f"Could not find JSON-LD data on {response.context['url']}")
        raise ValueError("No product data found")

    data = json.loads(json_ld)

    # Extract basic product info from JSON-LD data
    sku = data.get("sku", "")
    mpn = data.get("mpn", "")
    name = data.get("name", "")
    brand = data.get("brand", {}).get("name", "") if data.get("brand") else ""
    description_html = data.get("description", "")
    # the JSON-LD text keeps HTML entities ("ISO 13485 &amp; ASTM"), decode them after removing the tags;
    # a tag becomes one space so paragraphs and list items do not run together
    description = unescape(re.sub(r"\s*(?:<[^>]+>\s*)+", " ", description_html)).strip()

    # Extract pricing and availability from JSON-LD data
    offers = data.get("offers", {})
    price = offers.get("price", "")
    currency = offers.get("priceCurrency", "USD")
    availability = offers.get("availability", "").replace("http://schema.org/", "")
    url = offers.get("url", response.context.get("url", ""))

    # Extract image urls from JSON-LD data
    images = []
    for img in data.get("image", []):
        if isinstance(img, dict):
            images.append(img.get("contentUrl", ""))
        else:
            images.append(img)

    # Extract rating and review count from JSON-LD data
    rating_data = data.get("aggregateRating", {})
    rating = rating_data.get("ratingValue") if rating_data else None
    review_count = rating_data.get("reviewCount", 0) if rating_data else 0

    # Extract specifications from product-specifications div (attribute-group elements:
    # a <dt class="attribute-name"> + <dd> pair; earlier pages used two <div>s)
    specifications = {}
    for group in sel.css("div.product-specifications div.attribute-group"):
        label_nodes = group.xpath('./*[contains(@class, "attribute-name")]')
        value_nodes = group.xpath('./*[not(contains(@class, "attribute-name"))]')
        if not label_nodes or not value_nodes:
            continue
        label = " ".join(label_nodes[0].xpath(".//text()").getall()).strip()
        value = " ".join(t.strip() for t in value_nodes[0].xpath(".//text()").getall() if t.strip())
        if label and value and value != "-":
            specifications[label] = value

    # Extract reviews from XHR calls
    reviews = []
    if "browser_data" in response.scrape_result:
        browser_data = response.scrape_result["browser_data"]
        xhr_calls = browser_data.get("xhr_call", [])
        reviews = parse_reviews(xhr_calls)
        # some page loads come without "aggregateRating" in the JSON-LD data: the reviews widget's own summary
        # ("rollup") carries the same two numbers. Its average_rating is the JSON-LD's ratingValue (all star
        # ratings) and its review_count the JSON-LD's reviewCount (written reviews only: 142 against 168 star
        # ratings on G0067277), so review_count is the field to keep, not rating_count
        summary = parse_review_summary(xhr_calls)
        if rating is None and summary.get("review_count"):
            rating = float(summary["average_rating"]) if summary.get("average_rating") is not None else None
            review_count = int(summary["review_count"])

    return {
        "sku": sku,
        "mpn": mpn,
        "name": name,
        "brand": brand,
        "description": description,
        "price": price,
        "currency": currency,
        "availability": availability,
        "url": url,
        "specifications": specifications,
        "images": images,
        "rating": rating,
        "review_count": review_count,
        "reviews": reviews,
    }

_EXPAND_REVIEWS_JS = """
async function expandReviews() {
    const selector = 'button.pr-rd-show-more:not([disabled])';
    const deadline = Date.now() + 15000;
    let clicks = 0;
    while (Date.now() < deadline && !document.querySelector(selector)) {
        await new Promise(r => setTimeout(r, 500));
    }
    while (clicks < 5 && Date.now() < deadline) {
        const btn = document.querySelector(selector);
        if (!btn || !btn.offsetParent) break;
        btn.click();
        clicks++;
        await new Promise(r => setTimeout(r, 1000));
    }
    return clicks;
}
try {
    return await expandReviews();
} catch (e) {
    return 0;
}
"""

REVIEW_SCENARIO = [
    # let the page settle before injecting anything: a navigation while the script is mid-flight
    # kills its execution context and the API reports that as a failed scenario
    {"wait": 2000},
    {"execute": {"script": _EXPAND_REVIEWS_JS, "timeout": 20000}},
]


async def _scrape_product_page(url: str) -> ScrapeApiResponse:
    """scrape a single product page, falling back to a plain render if review expansion fails"""
    try:
        return await SCRAPFLY.async_scrape(
            ScrapeConfig(url, **BASE_CONFIG, js_scenario=REVIEW_SCENARIO)
        )
    except ScrapflyError as e:
        if e.code != "ERR::SCRAPE::SCENARIO_EXECUTION":
            raise
        # a failed scenario throws away the whole page, including the product data that never
        # needed the scenario at all, so retry without it and keep whatever reviews the widget
        # loaded on its own instead of dropping the product entirely
        log.warning(f"Review expansion failed on {url}, retrying without the scenario: {e.message}")
        return await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))


async def scrape_product(urls: List[str]) -> List[ZoroProduct]:
    """
    Scrape Zoro product pages for product data

    Args:
        urls: List of product URLs to scrape

    Returns:
        List of ZoroProduct dictionaries
    """
    log.info(f"Scraping {len(urls)} product pages")
    limit = asyncio.Semaphore(max(1, SCRAPFLY.max_concurrency))

    async def scrape_one(url: str) -> ScrapeApiResponse:
        async with limit:
            return await _scrape_product_page(url)

    responses = await asyncio.gather(
        *[scrape_one(url) for url in urls], return_exceptions=True
    )
    products = []
    for url, response in zip(urls, responses):
        if isinstance(response, Exception):
            log.error(f"Error scraping product page {url}: {response}")
            continue
        try:
            products.append(parse_product(response))
        except Exception as e:
            log.error(f"Error parsing product page {url}: {e}")
    log.info(f"Scraped {len(products)} product pages")

    return products


def parse_search_listing(response: ScrapeApiResponse) -> ZoroSearchListing:
    sel = response.selector
    # Extract total pages from pagination info from html
    total_pages = 0
    page_text = (
        sel.css('span[data-za="pagination-label"]::text').get()
        or sel.css("#pagination-label-info::text").get()
    )
    if page_text:
        pages_match = re.search(r"of\s+(\d+)\s+pages", page_text.strip())
        if pages_match:
            total_pages = int(pages_match.group(1))

    total_results = 0
    results_text = sel.css("span.result-count::text").get()
    if results_text:
        results_match = re.search(r"\(([\d,]+)\+?\s+items?\)", results_text)
        if results_match:
            # Remove commas and convert to int
            total_results = int(results_match.group(1).replace(",", ""))

    products = []
    for card in sel.css('[data-za="search-product-card"]'):
        href = card.css('a[data-za="product-title"]::attr(href)').get() or ""
        slug_match = re.search(r"^/([^/]+)/i/(G\d+)/?$", href)
        slug = slug_match.group(1) if slug_match else ""
        zoro_no = slug_match.group(2) if slug_match else ""
        if not zoro_no:
            zoro_no = (card.css("span.zoro-no::text").get() or "").strip()

        title = (
            card.css('a[data-za="product-title"] h2::text').get()
            or card.css('a[data-za="product-title"]::attr(title)').get()
            or ""
        ).strip()

        brand = " ".join(
            t.strip()
            for t in card.css('[data-za="product-brand"] ::text').getall()
            if t.strip()
        )

        price = None
        price_text = " ".join(
            t.strip()
            for t in card.css('[data-za="product-price"] ::text').getall()
            if t.strip()
        )
        price_match = re.search(r"\$([\d,]+(?:\.\d{1,2})?)", price_text)
        if price_match:
            try:
                price = float(price_match.group(1).replace(",", ""))
            except ValueError:
                price = None

        mfr_no = (card.css("span.mfr-no::text").get() or "").strip() or None

        rating = None
        rating_text = card.css(
            '[data-za="product-review-snippet"] .sr-only span::text'
        ).get() or ""
        rating_match = re.search(r"Rated\s+([\d.]+)\s+stars", rating_text)
        if rating_match:
            try:
                rating = float(rating_match.group(1))
            except ValueError:
                rating = None

        review_count = 0
        rc_text = (card.css('[data-za="review-count"] ::text').get() or "").strip()
        rc_match = re.search(r"([\d,]+)", rc_text)
        if rc_match:
            try:
                review_count = int(rc_match.group(1).replace(",", ""))
            except ValueError:
                review_count = 0

        img_src = card.css('img[data-za="product-image"]::attr(src)').get() or ""
        img_alt = card.css('img[data-za="product-image"]::attr(alt)').get() or ""

        sales_status = (
            card.css('[data-za="stock-status-badge"]::text').get() or ""
        ).strip() or None

        url = f"https://www.zoro.com{href}" if href.startswith("/") else href

        products.append({
            "title": title,
            "brand": brand or None,
            "price": price,
            "zoroNo": zoro_no,
            "mfrNo": mfr_no,
            "slug": slug,
            "url": url,
            "image": img_src,
            "imageAlt": img_alt,
            "rating": rating,
            "review_count": review_count,
            "salesStatus": sales_status,
        })

    log.info(f"Scraped {len(products)} products from search listing")
    return {
        "total_pages": total_pages,
        "total_results": total_results,
        "products": products,
    }


def build_search_url(
    query: str,
    sort_by: Optional[str] = None,
    sort_order: str = "asc",
    filters: Optional[Dict[str, Union[str, List[str]]]] = None,
) -> str:
    """Build a Zoro search URL with optional sorting and facet filters"""
    params: List[tuple] = [("q", query)]
    if sort_by:
        params.append(("sort", f"{sort_order}|{sort_by}"))
    if filters:
        for key, value in filters.items():
            values = value if isinstance(value, list) else [value]
            for v in values:
                params.append((key, v))
    return f"https://www.zoro.com/search?{urllib.parse.urlencode(params)}"


async def scrape_search_listing(
    query: str,
    max_pages: int = 3,
    scrape_all_pages: bool = False,
    sort_by: Optional[str] = None,
    sort_order: str = "asc",
    filters: Optional[Dict[str, Union[str, List[str]]]] = None,
) -> ZoroSearchListing:
    """
    Scrape Zoro search pages for product listings

    Args:
        query: Search query string
        max_pages: Maximum number of pages to scrape (default: 3)
        scrape_all_pages: Whether to scrape all pages (default: False)
        sort_by: Field to sort by, e.g. "price" or "averageRating" (default: relevance)
        sort_order: Sort direction, "asc" or "desc" (default: "asc")
        filters: Extra facet filters to apply to the search, e.g. {"fqv:Color": "Green"}.
            Pass a list of values to apply multiple values for the same facet.
    Returns:
        ZoroSearchListing dictionary with products and metadata
    """
    log.info(f"Scraping Zoro search page for query: {query}")
    base_url = build_search_url(query, sort_by=sort_by, sort_order=sort_order, filters=filters)
    log.info(f"Scraping first page of search listing: {base_url}")
    first_page = await SCRAPFLY.async_scrape(
        ScrapeConfig(base_url, auto_scroll=True, **BASE_CONFIG, rendering_wait=5000)
    )

    # first page data
    first_page_data = parse_search_listing(first_page)
    total_pages = first_page_data["total_pages"]
    total_results = first_page_data["total_results"]
    products = first_page_data["products"]

    if scrape_all_pages:
        pages_to_scrape = total_pages
    else:
        pages_to_scrape = min(max_pages, total_pages)

    log.info(
        f"Scraping {pages_to_scrape - 1} additional pages (total: {pages_to_scrape})"
    )
    scraped_pages = 1
    if pages_to_scrape > 1:
        other_pages = [
            ScrapeConfig(f"{base_url}&page={page}", auto_scroll=True, **BASE_CONFIG, rendering_wait=5000)
            for page in range(2, pages_to_scrape + 1)
        ]
        async for response in SCRAPFLY.concurrent_scrape(other_pages):
            scraped_pages += 1
            if isinstance(response, Exception):
                url = getattr(getattr(response, "request", None), "url", "unknown url")
                log.error(f"Error scraping page {scraped_pages} ({url}): {response}")
                continue
            log.info(f"Scraped page {scraped_pages} of {pages_to_scrape}")
            page_data = parse_search_listing(response)
            products.extend(page_data["products"])
    log.info(f"Scraped {len(products)} products from {pages_to_scrape} pages")

    data = {
        "total_pages": total_pages,
        "total_results": total_results,
        "products": products,
    }
    return data
