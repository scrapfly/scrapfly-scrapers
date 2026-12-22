"""
This is an example web scraper for StockX.com used in scrapfly blog article:
https://scrapfly.io/blog/how-to-scrape-stockx/

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""
import asyncio
import json
import math
import os
from nested_lookup import nested_lookup
from typing import Dict, List
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

from loguru import logger as log
from scrapfly import ScrapeApiResponse, ScrapeConfig, ScrapflyClient, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])
BASE_CONFIG = {
    # StockX.com requires Anti Scraping Protection bypass feature.
    # for more: https://scrapfly.io/docs/scrape-api/anti-scraping-protection
    "unblocker": True,
    "render_js": True,
    "proxy_pool": "public_residential_pool",
    "auto_scroll": True,
    "country": "US"
}


def parse_nextjs(result: ScrapeApiResponse) -> Dict:
    """extract nextjs cache from page"""
    data = result.selector.css("script#__NEXT_DATA__::text").get()
    if not data:
        data = result.selector.css("script[data-name=query]::text").get()
        data = data.split("=", 1)[-1].strip().strip(";")
    data = json.loads(data)
    return data


def parse_pricing(result: ScrapeApiResponse, sku: str = None) -> Dict:
    """extractproduct data from xhr responses"""
    _xhr_calls = result.scrape_result["browser_data"]["xhr_call"]
    json_calls = []
    for xhr in _xhr_calls:
        if xhr["response"]["body"] is None:
            continue
        try:
            data = json.loads(xhr["response"]["body"])
        except json.JSONDecodeError:
            continue
        json_calls.append(data)

    for xhr in json_calls:
        if "data" not in xhr or "product" not in xhr["data"] or "uuid" not in xhr["data"]["product"]:
            continue
        if sku == xhr["data"]["product"]["uuid"]:
            data = xhr["data"]["product"]
            return {
                "minimumBid": data["minimumBid"],
                "market": data["market"],
                "variants": data["variants"],
            }
    return None



async def scrape_product(url: str) -> Dict:
    """scrape a single stockx product page for product data"""
    log.info("scraping product {}", url)
    result = await SCRAPFLY.async_scrape(ScrapeConfig(
        url, **BASE_CONFIG, rendering_wait=5000, wait_for_selector="//h2[@data-testid='trade-box-buy-amount']"
    ))
    data = parse_nextjs(result)
    # extract all products datasets from page cache
    products = nested_lookup("product", data)
    # find the current product dataset
    try:
        # the page cache also holds partial copies of the product without a urlKey: skip those
        product = next(p for p in products if p.get("urlKey") and p["urlKey"] in result.context["url"])
        product["pricing"] = parse_pricing(result, product["id"])
    except StopIteration:
        raise ValueError("Could not find product dataset in page cache", result.context)
    return product


def page_url(url: str, page: int) -> str:
    """url with its page parameter set to page, the other parameters kept"""
    parsed = urlparse(url)
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "page"]
    return urlunparse(parsed._replace(query=urlencode(query + [("page", page)])))


DETAIL_FIELDS = [
    "name", "gender", "description", "model", "condition", "primaryCategory",
    "browseVerticals", "categories", "variants", "primaryTitle", "secondaryTitle",
]
# product pages are plain HTML with the cache embedded: no JavaScript rendering needed
DETAIL_CONFIG = {**BASE_CONFIG, "render_js": False, "auto_scroll": False}


def parse_product_details(result: ScrapeApiResponse, url_key: str) -> Dict:
    """extract the product details the search listing no longer carries from a product page"""
    data = parse_nextjs(result)
    candidates = [
        product for product in nested_lookup("product", data)
        if isinstance(product, dict) and product.get("urlKey") == url_key
    ]
    # the cache can also hold partial copies of the product: take the most complete one
    return max(candidates, key=len) if candidates else {}


async def fetch_product_details(key: str) -> Dict:
    """details of one product page, {} when it could not be scraped or read"""
    try:
        result = await SCRAPFLY.async_scrape(ScrapeConfig(f"https://stockx.com/{key}", **DETAIL_CONFIG))
        details = parse_product_details(result, key)
    except Exception as e:  # ScrapflyError, or a page without a readable cache: retried by the caller
        log.error(f"could not get product details of {key}: {e}")
        return {}
    if "name" not in details and not details.get("secondaryTitle"):
        log.error(f"no product details found in the page of {key}")
        return {}
    return details


def merge_product_details(preview: Dict, details: Dict) -> None:
    for field in DETAIL_FIELDS:
        if field in details:
            preview[field] = details[field]
    if "name" not in details and details.get("secondaryTitle"):
        # the name has always been the colorway, published as the secondary title
        preview["name"] = details["secondaryTitle"]
    for field in ("conditions", "media"):  # complete nested preview objects
        if isinstance(details.get(field), dict) and isinstance(preview.get(field), dict):
            for k, v in details[field].items():
                preview[field].setdefault(k, v)
                if isinstance(v, dict) and isinstance(preview[field].get(k), dict):
                    for kk, vv in v.items():
                        preview[field][k].setdefault(kk, vv)


async def add_product_details(products: List[Dict], max_details: int = None) -> None:
    """the search listing only holds a product preview: complete it from the product pages
    (at most max_details of them when set). Failed pages are retried once."""
    by_url = {p["urlKey"]: p for p in products if p.get("urlKey")}
    keys = list(by_url)
    if max_details is not None and len(keys) > max_details:
        log.warning("product details limited to {} of {} products", max_details, len(keys))
        keys = keys[:max_details]
    semaphore = asyncio.Semaphore(SCRAPFLY.max_concurrency)

    async def fetch(key: str):
        async with semaphore:
            return key, await fetch_product_details(key)

    pending = keys
    for _ in range(2):  # first pass, then one retry of the failures
        if not pending:
            break
        failed = []
        for key, details in await asyncio.gather(*(fetch(key) for key in pending)):
            if details:
                merge_product_details(by_url[key], details)
            else:
                failed.append(key)
        pending = failed
    if pending:
        log.error("{} products without details after retry: {}", len(pending), pending)


async def scrape_search(url: str, max_pages: int = 25, with_details: bool = True, max_details: int = None) -> List[Dict]:
    """Scrape StockX search. with_details adds one product page scrape per result (capped by max_details when set)"""
    log.info("scraping search {}", url)
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    # parse first page for product search data and total amount of pages:
    data = parse_nextjs(first_page)
    _first_page_results = nested_lookup("results", data)[0]
    _paging_info = _first_page_results["pageInfo"]
    total_pages = _paging_info["pageCount"] or math.ceil(_paging_info["total"] / _paging_info["limit"])
    if max_pages < total_pages:
        total_pages = max_pages

    # sponsored tiles (isAd) are ads in another shape, not search results: leave them out
    product_previews = [edge["node"] for edge in _first_page_results["edges"] if not edge.get("isAd")]

    # then scrape other pages concurrently:
    log.info("scraping search {} pagination ({} more pages)", url, total_pages - 1)
    _other_pages = [
        ScrapeConfig(page_url(first_page.context['url'], page), **BASE_CONFIG)
        for page in range(2, total_pages + 1)
    ]
    async for result in SCRAPFLY.concurrent_scrape(_other_pages):
        if isinstance(result, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {result}")
            continue
        data = parse_nextjs(result)
        _page_results = nested_lookup("results", data)[0]
        # a later page can list a product of an earlier page again: keep each product once
        seen = {product.get("id") for product in product_previews}
        page_products = [edge["node"] for edge in _page_results["edges"] if not edge.get("isAd")]
        product_previews.extend(product for product in page_products if product.get("id") not in seen)
    if with_details:
        await add_product_details(product_previews, max_details)
    log.info("scraped {} products from {}", len(product_previews), url)
    return product_previews
