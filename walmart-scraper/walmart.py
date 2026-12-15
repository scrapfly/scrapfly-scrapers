"""
This is an example web scraper for Walmart.com.

To run this scraper set env variable $SCRAPFLY_KEY with your scrapfly API key:
$ export $SCRAPFLY_KEY="your key from https://scrapfly.io/dashboard"
"""

import os
import json
import math
import asyncio
from typing import Dict, List, Literal, Any
from urllib.parse import urlencode
from loguru import logger as log
from scrapfly import ScrapeConfig, ScrapflyClient, ScrapeApiResponse, ScrapflyError

SCRAPFLY = ScrapflyClient(key=os.environ["SCRAPFLY_KEY"])

BASE_CONFIG = {
    # bypass walmart.com web scraping blocking
    "unblocker": True,
    # set the proxy country to US
    "country": "US",
    "proxy_pool": "public_residential_pool",
}


def parse_product(response: ScrapeApiResponse):
    """parse product data from walmart product pages"""
    sel = response.selector
    data = sel.xpath('//script[@id="__NEXT_DATA__"]/text()').get()
    if not data:
        return None  # Signal failure if __NEXT_DATA__ is not found

    data = json.loads(data)
    try:
        # The key path to the product data
        _product_raw = data["props"]["pageProps"]["initialData"]["data"]["product"]
        reviews_raw = data["props"]["pageProps"]["initialData"]["data"]["reviews"]
    except KeyError:
        return None  # Signal failure if the JSON structure is unexpected

    # There's a lot of product data, so we need to do some filtering:
    wanted_product_keys = [
        "availabilityStatus",
        "averageRating",
        "brand",
        "id",
        "imageInfo",
        "manufacturerName",
        "name",
        "orderLimit",
        "orderMinLimit",
        "priceInfo",
        "shortDescription",
        "type",
    ]
    product = {k: v for k, v in _product_raw.items() if k in wanted_product_keys}
    return {"product": product, "reviews": reviews_raw}


def parse_search(response: ScrapeApiResponse) -> List[Dict]:
    """parse product listing data from search pages"""
    sel = response.selector
    data = sel.xpath('//script[@id="__NEXT_DATA__"]/text()').get()
    data = json.loads(data)
    item_stacks = data["props"]["pageProps"]["initialData"]["searchResult"]["itemStacks"]
    total_results = item_stacks[0]["count"]
    # the first page splits its results into several stacks, with carousels of related items in between:
    # keep the items of every stack of the results list (same stack id as the first one), in page order
    results_stack_id = (item_stacks[0].get("meta") or {}).get("stackId")
    results = list(item_stacks[0]["items"])
    for stack in item_stacks[1:]:
        if results_stack_id is not None and (stack.get("meta") or {}).get("stackId") == results_stack_id:
            results.extend(stack["items"])
    # leave out the ad and banner tiles placed between the products (AdPlaceholder, TileTakeOverProductPlaceholder)
    results = [item for item in results if item.get("__typename") == "Product"]
    # a sponsored tile can repeat a product that is also listed on the same page: keep each product once
    seen = set()
    unique_results = []
    for item in results:
        item_id = item.get("usItemId")
        if item_id and item_id in seen:
            continue
        seen.add(item_id)
        unique_results.append(item)
    return {"results": unique_results, "total_results": total_results}


async def _scrape_product_with_fallback(url: str) -> Dict[str, Any]:
    """helper that scrapes a single URL with a JS rendering fallback."""
    log.info(f"scraping product: {url}")
    response = await SCRAPFLY.async_scrape(ScrapeConfig(url, **BASE_CONFIG))
    parsed_data = parse_product(response)

    if parsed_data is None:
        log.warning(f"retrying with JS rendering: {url}")
        response = await SCRAPFLY.async_scrape(ScrapeConfig(url, render_js=True, **BASE_CONFIG))
        parsed_data = parse_product(response)
        if parsed_data is None:
            log.error(f"failed to scrape product even with JS rendering: {url}")
            return {"url": url, "error": "failed to parse"}

    return parsed_data


async def scrape_products(urls: List[str]) -> List[Dict]:
    """Scrape product data from product pages with a JS rendering fallback."""
    # Create a scraping task for each URL
    to_scrape_tasks = [_scrape_product_with_fallback(url) for url in urls]

    # Run all scraping tasks concurrently; a product page that fails (e.g. one the site answers with 404)
    # is skipped instead of losing the other products of the batch
    results = []
    for url, result in zip(urls, await asyncio.gather(*to_scrape_tasks, return_exceptions=True)):
        if isinstance(result, ScrapflyError):
            log.error(f"skipping {url}: {result}")
            continue
        if isinstance(result, BaseException):
            raise result
        results.append(result)

    log.success(f"scraped {len(results)} product pages")
    return results


async def scrape_search(
    query: str = "",
    sort: Literal["best_seller", "best_match", "price_low", "price_high"] = "best_match",
    max_pages: int = None,
):
    """scrape single walmart search page"""

    def make_search_url(page):
        url = "https://www.walmart.com/search?" + urlencode(
            {
                "q": query,
                "page": page,
                "sort": sort,
                "affinityOverride": "default",
            }
        )
        return url

    # scrape the first search page
    log.info(f"scraping the first search page with the query ({query})")
    first_page = await SCRAPFLY.async_scrape(ScrapeConfig(make_search_url(1), render_js=True, **BASE_CONFIG))
    data = parse_search(first_page)
    search_data = data["results"]
    total_results = data["total_results"]

    # find total page count to scrape
    total_pages = math.ceil(total_results / 40)
    # walmart sets the max search results to 25 pages
    if total_pages > 25:
        total_pages = 25
    if max_pages and max_pages < total_pages:
        total_pages = max_pages

    # then add the remaining pages to a scraping list and scrape them concurrently
    log.info(f"scraping search pagination, remaining ({total_pages - 1}) more pages")
    other_pages = [ScrapeConfig(make_search_url(page), **BASE_CONFIG) for page in range(2, total_pages + 1)]
    async for response in SCRAPFLY.concurrent_scrape(other_pages):
        if isinstance(response, ScrapflyError):  # a failed request comes back as the error object, not raised
            log.error(f"skipping a page that could not be scraped: {response}")
            continue
        search_data.extend(parse_search(response)["results"])
    log.success(f"scraped {len(search_data)} product listings from search pages")
    return search_data
