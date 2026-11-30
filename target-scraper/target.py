"""
This is an example web scraper for Target.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import gzip
import os
import re
import json
from typing import Dict, List, Optional, TypedDict
from urllib.parse import parse_qs, urlencode, urlparse
from uuid import uuid4
from parsel import Selector
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    "unblocker": True,
    # set the proxy country to US
    "country": "US",
    "proxy_pool": "public_residential_pool",
}


class Price(TypedDict):
    current_retail: Optional[float]
    reg_retail: Optional[float]
    formatted_current_price: Optional[str]
    location_id: Optional[int]


class ProductVariant(TypedDict):
    tcin: str
    price: Optional[Price]
    free_shipping: bool
    in_stock: bool


class Product(TypedDict):
    tcin: str
    title: Optional[str]
    rating: Optional[float]
    review_count: Optional[int]
    variants: List[ProductVariant]


MODULE_FULFILLMENT = "ProductDetailWebDatasourceFulfillmentAndVariations"
MODULE_WITH_STORE = "ProductDetailWebDatasourceWithStore"
MODULE_REVIEWS = "ProductDetailReviewsAndQuestions"


def _extract_deferred_modules(response: ScrapeApiResponse) -> Dict[str, Dict]:
    """collect deferred_enrichment module payloads from captured XHR calls"""
    modules = {}
    xhr_calls = response.scrape_result.get("browser_data", {}).get("xhr_call") or []
    for xhr in xhr_calls:
        if "deferred_enrichment/modules" not in xhr.get("url", ""):
            continue
        body = (xhr.get("response") or {}).get("body")
        if not body:
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            continue
        for module in data.get("modules", []):
            if module_type := module.get("module_type"):
                modules[module_type] = module.get("module_data", {})
    return modules


def _extract_redsky_credentials(response: ScrapeApiResponse) -> Dict[str, str]:
    """extract the redsky 'key' and 'visitor_id' from the store_location_v1 XHR captured on the homepage"""
    xhr_calls = response.scrape_result.get("browser_data", {}).get("xhr_call") or []
    for xhr in xhr_calls:
        if "store_location_v1" not in xhr.get("url", ""):
            continue
        params = parse_qs(urlparse(xhr["url"]).query)
        key = params.get("key", [None])[0]
        visitor_id = params.get("visitor_id", [None])[0]
        if key and visitor_id:
            return {"key": key, "visitor_id": visitor_id}
    raise ValueError("missing store_location_v1 XHR with key and visitor_id")


def _is_in_stock(fulfillment: Optional[Dict]) -> bool:
    if not fulfillment or fulfillment.get("sold_out"):
        return False
    if (fulfillment.get("shipping_options") or {}).get("availability_status") == "IN_STOCK":
        return True
    for store in fulfillment.get("store_options") or []:
        statuses = (
            (store.get("order_pickup") or {}).get("availability_status"),
            (store.get("in_store_only") or {}).get("availability_status"),
        )
        if "IN_STOCK" in statuses:
            return True
    return False


def parse_product(response: ScrapeApiResponse) -> Product:
    """parse product data from deferred_enrichment XHR modules captured on the PDP"""
    modules = _extract_deferred_modules(response)
    for name in (MODULE_FULFILLMENT, MODULE_WITH_STORE):
        if name not in modules:
            raise ValueError(f"missing deferred_enrichment module: {name}")

    fulfillment = modules[MODULE_FULFILLMENT]["data"]["product"]
    store = modules[MODULE_WITH_STORE]["data"]["product"]
    fulfillment_by_tcin = {c["tcin"]: c for c in fulfillment.get("children", [])}
    store_by_tcin = {c["tcin"]: c for c in store.get("children", [])}

    variants: List[ProductVariant] = []
    for tcin in sorted(set(fulfillment_by_tcin) | set(store_by_tcin)):
        store_child = store_by_tcin.get(tcin, {})
        fulfillment_child = fulfillment_by_tcin.get(tcin, {})
        price_data = store_child.get("price") or {}
        variants.append({
            "tcin": tcin,
            "price": {
                "current_retail": price_data.get("current_retail"),
                "reg_retail": price_data.get("reg_retail"),
                "formatted_current_price": price_data.get("formatted_current_price"),
                "location_id": price_data.get("location_id"),
            } if price_data else None,
            "free_shipping": (store_child.get("free_shipping") or {}).get("enabled", False),
            "in_stock": _is_in_stock(fulfillment_child.get("fulfillment")),
        })

    ratings = modules.get(MODULE_REVIEWS, {}).get("ratings_and_reviews") or {}
    tcin = fulfillment.get("tcin") or store.get("tcin")
    if not tcin:
        match = re.search(r"/A-(\d+)", response.context["url"])
        tcin = match.group(1) if match else None

    return {
        "tcin": tcin,
        "title": response.selector.css('h1[data-test="product-title"]::text').get(),
        "rating": ratings.get("average"),
        "review_count": ratings.get("count"),
        "variants": variants,
    }


async def scrape_product(url: str) -> Product:
    """scrape a Target product page and return parsed product data"""
    response = await SCRAPFLY.async_scrape(ScrapeConfig(
        url,
        **BASE_CONFIG,
        render_js=True,
        wait_for_selector="xhr:deferred_enrichment/modules",
        rendering_wait=5000,
    ))
    return parse_product(response)


def parse_availability(response: ScrapeApiResponse) -> Dict:
    """parse fulfillment and availability data from a product_summary_with_fulfillment_v1 response"""
    data = json.loads(response.content)
    summaries = data.get("data", {}).get("product_summaries")
    if summaries is None:
        raise ValueError("missing data.product_summaries in availability response")

    availability = {}
    for summary in summaries:
        tcin = summary["tcin"]
        fulfillment = summary.get("fulfillment") or {}
        availability[tcin] = {
            "tcin": tcin,
            "title": summary.get("item", {}).get("product_description", {}).get("title"),
            "price": summary.get("price"),
            "free_shipping": (summary.get("free_shipping") or {}).get("enabled", False),
            "fulfillment": fulfillment,
            "in_stock": _is_in_stock(fulfillment),
        }
    return availability


async def scrape_availability(
    tcins: List[str],
    store_id: str,
    zip_code: str,
) -> Dict:
    """scrape product availability and fulfillment data from product_summary_with_fulfillment_v1"""
    session = str(uuid4()).replace("-", "")
    warm_up = await SCRAPFLY.async_scrape(ScrapeConfig(
        "https://www.target.com/",
        session=session,
        render_js=True,
        wait_for_selector="xhr:store_location_v1",
        rendering_wait=5000,
        **BASE_CONFIG,
    ))
    credentials = _extract_redsky_credentials(warm_up)

    url = "https://redsky.target.com/redsky_aggregations/v1/web/product_summary_with_fulfillment_v1?" + urlencode({
        "key": credentials["key"],
        "visitor_id": credentials["visitor_id"],
        "tcins": ",".join(tcins),
        "store_id": store_id,
        "pricing_store_id": store_id,
        "required_store_id": store_id,
        "scheduled_delivery_store_id": store_id,
        "zip": zip_code,
        "channel": "WEB",
        "page": f"/p/A-{tcins[0]}",
    })

    response = await SCRAPFLY.async_scrape(ScrapeConfig(url, session=session, **BASE_CONFIG))
    return parse_availability(response)

def parse_store_locations_sitemap(response: ScrapeApiResponse) -> List[Dict]:
    """parse store location entries from a sitemap response"""
    content = response.scrape_result["content"]
    bytes_data = content.read() if hasattr(content, "read") else content.encode("latin1")
    if bytes_data.startswith(b"\x1f\x8b"):
        bytes_data = gzip.decompress(bytes_data)
    # sitemaps declare a default xmlns: parse as XML and select url/loc in that namespace
    selector = Selector(text=bytes_data.decode("utf-8"), type="xml")
    namespaces = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}

    locations = []
    for url in selector.xpath("//sm:url/sm:loc/text()", namespaces=namespaces):
        url = url.get()
        slug, store_id = urlparse(url).path.strip("/").split("/")[-2:]
        locations.append({"url": url, "slug": slug, "store_id": store_id})
    return locations


async def scrape_store_locations_sitemap(url: str) -> List[Dict]:
    """scrape store location URLs from the Target store sitemap"""
    response = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    return parse_store_locations_sitemap(response)

def parse_store_locations(response: ScrapeApiResponse) -> Dict:
    """parse store location data from a store_location_v1 response"""
    if not response.content.lstrip().startswith("{"):
        # target.com sometimes answers this request with an HTML "Access to this page has been denied" page (HTTP 435)
        title = response.selector.css("title::text").get()
        raise ValueError(
            f"target.com answered the store location request with HTTP {response.upstream_status_code} "
            f"({title}) instead of JSON: {response.context['url']}"
        )
    data = json.loads(response.content)
    store = data.get("data", {}).get("store")
    if store is None:
        raise ValueError("missing data.store in store location response")

    params = parse_qs(urlparse(response.context["url"]).query)
    page = params.get("page", [""])[0]
    if page.startswith("/sl/"):
        slug, store_id = page.strip("/").split("/")[-2:]
        store["slug"] = slug
        store["url"] = f"https://www.target.com/sl/{slug}/{store_id}"
    return store


async def scrape_store_locations(store_ids: List[str]) -> List[Dict]:
    """scrape store location details from store_location_v1 for a list of store IDs"""
    session = str(uuid4()).replace("-", "")
    warm_up = await SCRAPFLY.async_scrape(ScrapeConfig(
        "https://www.target.com/",
        session=session,
        render_js=True,
        wait_for_selector="xhr:store_location_v1",
        rendering_wait=5000,
        **BASE_CONFIG,
    ))
    credentials = _extract_redsky_credentials(warm_up)

    to_scrape = [
        ScrapeConfig(
            "https://redsky.target.com/redsky_aggregations/v1/web/store_location_v1?" + urlencode({
                "key": credentials["key"],
                "visitor_id": credentials["visitor_id"],
                "store_id": store_id,
                "channel": "WEB",
                "page": "/c/root",
            }),
            session=session,
            **BASE_CONFIG,
        )
        for store_id in store_ids
    ]

    stores = []
    async for response in SCRAPFLY.concurrent_scrape(to_scrape):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        stores.append(parse_store_locations(response))
    return stores



def parse_search(response: ScrapeApiResponse) -> List[Dict]:
    """parse product listing data from a search results page"""
    products = []
    # older layout: ProductCardWrapper cards; current layout: ListingPageProductListing cards
    cards = response.selector.css(
        '[data-test="@web/site-top-of-funnel/ProductCardWrapper"], [data-test="ListingPageProductListing"]'
    )
    for card in cards:
        link = card.css('a[href*="/A-"]::attr(href)').get()
        if not link:
            continue
        match = re.search(r'/A-(\d+)', link)
        if not match:
            continue
        # current layout: the image link's label is the full title (" Sponsored" added on ads), the heading starts
        # with the brand, the first "$" text block is the price, followed by " reg " and the regular price on sale
        heading = card.css('h3[data-test="text-quill"]')
        label = card.css('a[data-test="product-listing-gallery-desktop-image-link"]::attr(aria-label)').get()
        price_block = next(
            (
                block
                for block in card.css('[data-test="text-quill"]')
                if (block.css('[data-test="text-quill-insert-0"]::text').get() or "").startswith("$")
            ),
            None,
        )
        price_parts = price_block.css("span::text").getall() if price_block else []
        product = {
            "tcin": match.group(1),
            "url": "https://www.target.com" + link.split("#")[0],
            "title": (
                card.css('[data-test="@web/ProductCard/title"] ::text').get()
                or card.css('[data-test="@web/ProductCard/title"]::attr(aria-label)').get()
                or (label.removesuffix(" Sponsored") if label else None)
            ),
            "brand": (
                card.css('[data-test="@web/ProductCard/ProductCardBrandAndRibbonMessage/brand"] ::text').get()
                or (heading.css('[data-test="text-quill-insert-0"]::text').get() or "").strip()
                or None
            ),
            "price": (
                card.css('[data-test="current-price"] span ::text').get()
                or (price_parts[0] if price_parts else None)
            ),
            "reg_price": (
                card.css('[data-test="comparison-price"] span ::text').get()
                or (price_parts[2] if len(price_parts) > 2 and price_parts[1].strip() == "reg" else None)
            ),
        }
        # a sponsored card can repeat a product that is also listed on the same page: keep it once
        if product not in products:
            products.append(product)
    return products


async def scrape_search(
    keyword: str,
    max_pages: Optional[int] = None,
) -> List[Dict]:
    """scrape search results and paginate through all result pages"""
    results: List[Dict] = []
    for page in range(max_pages or 1):
        params = {"searchTerm": keyword}
        if page > 0:
            params["Nao"] = page * 24
        url = "https://www.target.com/s?" + urlencode(params)
        response = await SCRAPFLY.async_scrape(
            ScrapeConfig(
                url,
                render_js=True,
                # wait for the product cards (current and older layout); XPath because the old name contains "/"
                wait_for_selector='//*[@data-test="ListingPageProductListing" '
                'or @data-test="@web/site-top-of-funnel/ProductCardWrapper"]',
                **BASE_CONFIG,
            )
        )
        results.extend(parse_search(response))
    return results
